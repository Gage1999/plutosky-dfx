/*
 * Error filling and request field checks shared by the core files
 */
#include "api_error.h"

#include <stdarg.h>
#include <stdio.h>

void api_error_set(struct api_error *error, int http_status, const char *code, const char *field,
		   const char *format, ...)
{
	va_list arguments;

	error->http_status = http_status;
	error->code = code;
	snprintf(error->field, sizeof(error->field), "%s", field ? field : "");
	va_start(arguments, format);
	vsnprintf(error->message, sizeof(error->message), format, arguments);
	va_end(arguments);
}

bool api_parse_integer(const cJSON *item, int64_t *value, struct api_error *error)
{
	// 2^53: above it a JSON number no longer holds every integer
	if (!cJSON_IsNumber(item) || item->valuedouble < -9007199254740992.0 || item->valuedouble > 9007199254740992.0 ||
	    (double)(int64_t)item->valuedouble != item->valuedouble) {
		api_error_set(error, 400, "invalid_value", item->string, "%.40s must be a whole number", item->string);
		return false;
	}
	*value = (int64_t)item->valuedouble;
	return true;
}
