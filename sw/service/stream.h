/*
 * Core logic for the stream: starting and stopping the loaded module's stream, its epochs and
 * parameters, and turning module frames into WebSocket frames
 */
#ifndef STREAM_H
#define STREAM_H

#include <stdbool.h>
#include <stdint.h>

#include "api_error.h"
#include "cJSON.h"
#include "manifest.h"

struct stream_view {
	bool running;
	unsigned epoch;
	uint64_t dma_errors;
	uint64_t recoverable_errors;
};

void stream_init(const struct manifest *manifest);

/* Stop a running stream at service exit */
void stream_shutdown(void);

/* Hardware thread poll: forwards finished frames; returns nonzero while a stream runs */
int stream_poll(void);

/* A consistent copy of the stream state, for any thread */
void stream_get_view(struct stream_view *view);

/* PUT /api/v1/stream; returns the reply body, or NULL with error filled in */
cJSON *stream_update(const cJSON *request, struct api_error *error);

/* PUT /api/v1/mode/parameters; returns the reply body, or NULL with error filled in */
cJSON *stream_parameters_update(const cJSON *request, struct api_error *error);

/*
 * Hardware thread only: end a running stream for a change that alters its timing, and start it again after
 * stream_pause returns whether a stream was running, which is when stream_resume must follow
 */
bool stream_pause(const char *reason);
void stream_resume(void);

#endif
