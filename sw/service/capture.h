/*
 * Core logic for the recorder: one raw IQ recording at a time, from POST /api/v1/captures through
 * its streamed download to its SigMF metadata
 */
#ifndef CAPTURE_H
#define CAPTURE_H

#include <stdbool.h>
#include <stddef.h>

#include "api_error.h"
#include "cJSON.h"
#include "civetweb.h"
#include "manifest.h"

/* Call after the hardware thread has started */
void capture_init(const struct manifest *manifest);

/* End any recording at once and wait for its thread; call before the web server stops */
void capture_shutdown(void);

/* Whether the board can record: the static design has the capture path */
bool capture_supported(void);

/* Whether a recording holds the radio settings: one is being created, armed, recording or draining */
bool capture_holds_radio(void);

/* POST /api/v1/captures: returns the reply body, or NULL with error filled in */
cJSON *capture_create(const cJSON *request, struct api_error *error);

/* The latest recording's capture object, or JSON null before the first. Caller frees */
cJSON *capture_to_json(void);

/* GET and DELETE /api/v1/captures/{id}: the reply body, or NULL with error filled in */
cJSON *capture_get(unsigned id, struct api_error *error);
cJSON *capture_stop(unsigned id, struct api_error *error);

/*
 * GET /api/v1/captures/{id}/data: starts the recording and streams it until it ends
 * Returns false with error filled in when the request is refused and nothing was sent
 */
bool capture_send_data(struct mg_connection *connection, unsigned id, struct api_error *error);

/*
 * GET /api/v1/captures/{id}/meta: the metadata text, with the file name the recording was given
 * NULL with error filled in until the recording is done. Caller frees
 */
char *capture_metadata(unsigned id, char *file_name, size_t size, struct api_error *error);

#endif
