/*
 * The error a core function hands back to the web layer for the common error body
 */
#ifndef API_ERROR_H
#define API_ERROR_H

struct api_error {
	int http_status;
	const char *code;
	char message[160];
	char field[40];
};

#endif
