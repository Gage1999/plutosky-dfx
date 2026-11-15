/*
 * Web layer: maps HTTP routes to the core logic and formats replies and errors
 */
#ifndef API_H
#define API_H

#include "civetweb.h"

void api_register(struct mg_context *context);

/* Send the common error body with the given HTTP status; returns the status */
int api_send_error(struct mg_connection *connection, int status, const char *code, const char *message);

#endif
