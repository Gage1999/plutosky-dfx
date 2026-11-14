/*
 * Web layer: routing for /api/v1 and /ws, JSON replies and the common error body
 */
#include "api.h"

#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "status.h"

#define API_PREFIX "/api/v1/"

enum route_state { ROUTE_READY, ROUTE_LATER };

struct route {
	const char *method;
	const char *path;
	bool prefix;
	enum route_state state;
	cJSON *(*build)(void);
};

// a path with prefix set matches itself and anything below it
static const struct route routes[] = {
	{"GET", "status", false, ROUTE_READY, status_build},
	{"GET", "profiles", false, ROUTE_READY, profiles_build},
	{"PUT", "radio", false, ROUTE_LATER, NULL},
	{"POST", "mode", false, ROUTE_LATER, NULL},
	{"PUT", "mode/parameters", false, ROUTE_LATER, NULL},
	{"PUT", "stream", false, ROUTE_LATER, NULL},
	{"POST", "captures", false, ROUTE_LATER, NULL},
	{"GET", "captures/", true, ROUTE_LATER, NULL},
	{"DELETE", "captures/", true, ROUTE_LATER, NULL},
};

static const char *status_text(int status)
{
	switch (status) {
	case 200: return "OK";
	case 404: return "Not Found";
	case 405: return "Method Not Allowed";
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

static int send_error(struct mg_connection *connection, int status, const char *code, const char *message)
{
	cJSON *body = cJSON_CreateObject();
	cJSON *error = cJSON_AddObjectToObject(body, "error");

	cJSON_AddStringToObject(error, "code", code);
	cJSON_AddStringToObject(error, "message", message);
	return send_json(connection, status, body);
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
		return send_error(connection, 404, "not_found", "no such endpoint");
	path += strlen(API_PREFIX);

	for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); i++) {
		const struct route *route = &routes[i];

		if (!route_matches_path(route, path))
			continue;
		path_known = true;
		if (strcmp(request->request_method, route->method) != 0)
			continue;
		if (route->state == ROUTE_LATER)
			return send_error(connection, 501, "not_implemented", "this endpoint is not implemented yet");
		cJSON *body = route->build();
		if (!body)
			return send_error(connection, 500, "hardware_error", "could not read the hardware state");
		return send_json(connection, 200, body);
	}
	if (path_known)
		return send_error(connection, 405, "method_not_allowed", "the endpoint does not support this method");
	return send_error(connection, 404, "not_found", "no such endpoint");
}

static int handle_ws(struct mg_connection *connection, void *unused)
{
	(void)unused;
	return send_error(connection, 501, "not_implemented", "the WebSocket is not implemented yet");
}

void api_register(struct mg_context *context)
{
	mg_set_request_handler(context, "/api", handle_api, NULL);
	mg_set_request_handler(context, "/ws", handle_ws, NULL);
}
