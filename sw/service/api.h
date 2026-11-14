/*
 * Web layer: maps HTTP routes to the core logic and formats replies and errors
 */
#ifndef API_H
#define API_H

#include "civetweb.h"

void api_register(struct mg_context *context);

#endif
