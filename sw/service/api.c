/*
 * Web layer: routing for /api/v1 and /ws, JSON replies and the common error body
 */
#include "api.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "api_error.h"
#include "cJSON.h"
#include "mode.h"
#include "radio.h"
#include "spectrum.h"
#include "status.h"
#include "stream.h"

#define API_PREFIX "/api/v1/"
#define BODY_MAX_BYTES 4096

enum route_state { ROUTE_READY, ROUTE_LATER };

struct route {
	const char *method;
	const char *path;
	bool prefix;
	enum route_state state;
	cJSON *(*build)(void);
	cJSON *(*update)(const cJSON *request, struct api_error *error);
	// HTTP status of a successful update; 0 means 200
	int accepted_status;
};

// a path with prefix set matches itself and anything below it
static const struct route routes[] = {
	{"GET", "status", false, ROUTE_READY, status_build, NULL, 0},
	{"GET", "profiles", false, ROUTE_READY, profiles_build, NULL, 0},
	{"PUT", "radio", false, ROUTE_READY, NULL, radio_update, 0},
	{"POST", "mode", false, ROUTE_READY, NULL, mode_request, 202},
	{"PUT", "mode/parameters", false, ROUTE_READY, NULL, stream_parameters_update, 0},
	{"PUT", "stream", false, ROUTE_READY, NULL, stream_update, 0},
	{"PUT", "spectrum", false, ROUTE_READY, NULL, spectrum_update, 0},
	{"POST", "captures", false, ROUTE_LATER, NULL, NULL, 0},
	{"GET", "captures/", true, ROUTE_LATER, NULL, NULL, 0},
	{"DELETE", "captures/", true, ROUTE_LATER, NULL, NULL, 0},
};

static const char *status_text(int status)
{
	switch (status) {
	case 200: return "OK";
	case 202: return "Accepted";
	case 400: return "Bad Request";
	case 404: return "Not Found";
	case 405: return "Method Not Allowed";
	case 409: return "Conflict";
	case 501: return "Not Implemented";
	default: return "Internal Server Error";
	}
}

/* Send a JSON body with the given HTTP status and free the object */
static int send_json(struct mg_connection *connection, int status, cJSON *body)
{
	char *text = cJSON_PrintUnformatted(body);

	cJSON_Delete(body);
	if (!text) {
		mg_send_http_error(connection, 500, "%s", "out of memory");
		return 500;
	}
	mg_printf(connection,
		  "HTTP/1.1 %d %s\r\n"
		  "Content-Type: application/json\r\n"
		  "Content-Length: %zu\r\n"
		  "Cache-Control: no-store\r\n"
		  "Connection: close\r\n\r\n",
		  status, status_text(status), strlen(text));
	mg_write(connection, text, strlen(text));
	free(text);
	return status;
}

static int send_api_error(struct mg_connection *connection, const struct api_error *api_error)
{
	cJSON *body = cJSON_CreateObject();
	cJSON *error = cJSON_AddObjectToObject(body, "error");

	cJSON_AddStringToObject(error, "code", api_error->code);
	cJSON_AddStringToObject(error, "message", api_error->message);
	if (api_error->field[0])
		cJSON_AddStringToObject(error, "field", api_error->field);
	return send_json(connection, api_error->http_status, body);
}

int api_send_error(struct mg_connection *connection, int status, const char *code, const char *message)
{
	struct api_error error = {.http_status = status, .code = code};

	snprintf(error.message, sizeof(error.message), "%s", message);
	return send_api_error(connection, &error);
}

/* Read the request body as a JSON object; NULL when it is missing, too large or not an object. Caller frees */
static cJSON *read_json_object(struct mg_connection *connection, const struct mg_request_info *request)
{
	char text[BODY_MAX_BYTES];
	long long length = request->content_length, done = 0;
	cJSON *body;

	if (length <= 0 || length > BODY_MAX_BYTES)
		return NULL;
	while (done < length) {
		int count = mg_read(connection, text + done, (size_t)(length - done));

		if (count <= 0)
			return NULL;
		done += count;
	}
	body = cJSON_ParseWithLength(text, (size_t)length);
	if (!cJSON_IsObject(body)) {
		cJSON_Delete(body);
		return NULL;
	}
	return body;
}

static int handle_update(struct mg_connection *connection, const struct mg_request_info *request,
			 const struct route *route)
{
	struct api_error error = {0};
	cJSON *body = read_json_object(connection, request);
	cJSON *reply;

	if (!body)
		return api_send_error(connection, 400, "invalid_json", "the body must be a JSON object of at most 4096 bytes");
	reply = route->update(body, &error);
	cJSON_Delete(body);
	if (!reply)
		return send_api_error(connection, &error);
	return send_json(connection, route->accepted_status ? route->accepted_status : 200, reply);
}

static bool route_matches_path(const struct route *route, const char *path)
{
	if (route->prefix)
		return strncmp(path, route->path, strlen(route->path)) == 0 && path[strlen(route->path)] != '\0';
	return strcmp(path, route->path) == 0;
}

static int handle_api(struct mg_connection *connection, void *unused)
{
	const struct mg_request_info *request = mg_get_request_info(connection);
	const char *path = request->local_uri;
	bool path_known = false;

	(void)unused;
	if (strncmp(path, API_PREFIX, strlen(API_PREFIX)) != 0)
		return api_send_error(connection, 404, "not_found", "no such endpoint");
	path += strlen(API_PREFIX);

	for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); i++) {
		const struct route *route = &routes[i];

		if (!route_matches_path(route, path))
			continue;
		path_known = true;
		if (strcmp(request->request_method, route->method) != 0)
			continue;
		if (route->state == ROUTE_LATER)
			return api_send_error(connection, 501, "not_implemented", "this endpoint is not implemented yet");
		if (route->update)
			return handle_update(connection, request, route);
		cJSON *body = route->build();
		if (!body)
			return api_send_error(connection, 500, "hardware_error", "could not read the hardware state");
		return send_json(connection, 200, body);
	}
	if (path_known)
		return api_send_error(connection, 405, "method_not_allowed", "the endpoint does not support this method");
	return api_send_error(connection, 404, "not_found", "no such endpoint");
}

static int handle_ws(struct mg_connection *connection, void *unused)
{
	(void)unused;
	return api_send_error(connection, 400, "invalid_value", "this path only accepts a WebSocket upgrade");
}

void api_register(struct mg_context *context)
{
	mg_set_request_handler(context, "/api", handle_api, NULL);
	mg_set_request_handler(context, "/ws", handle_ws, NULL);
}
