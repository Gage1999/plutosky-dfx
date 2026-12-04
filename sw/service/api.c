/*
 * Web layer: routing for /api/v1 and /ws, JSON replies and the common error body
 */
#include "api.h"

#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "api_error.h"
#include "cJSON.h"
#include "capture.h"
#include "fm.h"
#include "mode.h"
#include "radio.h"
#include "spectrum.h"
#include "status.h"
#include "stream.h"

#define API_PREFIX "/api/v1/"
#define CAPTURES_PREFIX "captures/"
#define BODY_MAX_BYTES 4096

struct route {
	const char *method;
	const char *path;
	cJSON *(*build)(void);
	cJSON *(*update)(const cJSON *request, struct api_error *error);
	// HTTP status of a successful update; 0 means 200
	int accepted_status;
};

// paths under captures/ carry an ID and are routed by handle_capture
static const struct route routes[] = {
	{"GET", "status", status_build, NULL, 0},
	{"GET", "profiles", profiles_build, NULL, 0},
	{"PUT", "radio", NULL, radio_update, 0},
	{"POST", "mode", NULL, mode_request, 202},
	{"PUT", "mode/parameters", NULL, stream_parameters_update, 0},
	{"POST", "mode/park", NULL, fm_park_request, 0},
	{"PUT", "stream", NULL, stream_update, 0},
	{"PUT", "spectrum", NULL, spectrum_update, 0},
	{"POST", "captures", NULL, capture_create, 201},
};

static const char *status_text(int status)
{
	switch (status) {
	case 200: return "OK";
	case 201: return "Created";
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

/* Send the metadata download of a finished recording */
static int send_metadata(struct mg_connection *connection, unsigned id)
{
	struct api_error error = {0};
	char file_name[128];
	char *text = capture_metadata(id, file_name, sizeof(file_name), &error);

	if (!text)
		return send_api_error(connection, &error);
	mg_printf(connection,
		  "HTTP/1.1 200 OK\r\n"
		  "Content-Type: application/json\r\n"
		  "Content-Length: %zu\r\n"
		  "Content-Disposition: attachment; filename=\"%s.sigmf-meta\"\r\n"
		  "Cache-Control: no-store\r\n"
		  "Connection: close\r\n\r\n",
		  strlen(text), file_name);
	mg_write(connection, text, strlen(text));
	free(text);
	return 200;
}

/* Route captures/{id}, captures/{id}/data and captures/{id}/meta */
static int handle_capture(struct mg_connection *connection, const char *method, const char *path)
{
	struct api_error error = {0};
	bool get = strcmp(method, "GET") == 0;
	unsigned long id;
	char *rest;
	cJSON *reply;

	id = strtoul(path, &rest, 10);
	if (rest == path || !isdigit((unsigned char)path[0]) || id == 0 || id > UINT32_MAX ||
	    (*rest && strcmp(rest, "/data") != 0 && strcmp(rest, "/meta") != 0))
		return api_send_error(connection, 404, "not_found", "no such endpoint");
	if (!get && (*rest || strcmp(method, "DELETE") != 0))
		return api_send_error(connection, 405, "method_not_allowed", "the endpoint does not support this method");
	if (strcmp(rest, "/data") == 0) {
		if (capture_send_data(connection, (unsigned)id, &error))
			return 200;
		return send_api_error(connection, &error);
	}
	if (strcmp(rest, "/meta") == 0)
		return send_metadata(connection, (unsigned)id);
	reply = get ? capture_get((unsigned)id, &error) : capture_stop((unsigned)id, &error);
	if (!reply)
		return send_api_error(connection, &error);
	return send_json(connection, 200, reply);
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
	if (strncmp(path, CAPTURES_PREFIX, strlen(CAPTURES_PREFIX)) == 0)
		return handle_capture(connection, request->request_method, path + strlen(CAPTURES_PREFIX));

	for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); i++) {
		const struct route *route = &routes[i];

		if (strcmp(path, route->path) != 0)
			continue;
		path_known = true;
		if (strcmp(request->request_method, route->method) != 0)
			continue;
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
