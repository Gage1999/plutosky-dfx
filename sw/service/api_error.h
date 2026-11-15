/*
 * The error a core function hands back to the web layer for the common error body,
 * and the request field checks the core files share
 */
#ifndef API_ERROR_H
#define API_ERROR_H

#include <stdbool.h>
#include <stdint.h>

#include "cJSON.h"

struct api_error {
	int http_status;
	const char *code;
	char message[160];
	char field[40];
};

/* Fill in an error; field may be NULL when no single request field is at fault */
void api_error_set(struct api_error *error, int http_status, const char *code, const char *field,
		   const char *format, ...) __attribute__((format(printf, 5, 6)));

/* Read a whole-number JSON field; returns false with the error filled in when it is not one */
bool api_parse_integer(const cJSON *item, int64_t *value, struct api_error *error);

#endif
