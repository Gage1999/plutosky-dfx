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
#include "profiles.h"

struct stream_view {
	bool running;
	unsigned epoch;
	uint64_t dma_errors;
	uint64_t recoverable_errors;
	// the longest time between two looks for frames in this epoch: the most a finished frame can have waited
	int64_t poll_gap_max_us;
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

/*
 * Check the values of a request against a profile's parameter schema and write the accepted ones
 * over parameters, which holds one value per schema entry in its kept form; false with error filled in on a bad one
 * given, when not NULL, returns a bit per schema entry the request named. Touches no hardware, so any thread may call it
 */
bool stream_parse_parameters(const struct profile_info *info, const char *profile_name, const cJSON *values,
			     int64_t *parameters, unsigned *given, struct api_error *error);

/* Hardware thread only: copy out the values the loaded module of this profile runs with */
void stream_get_parameters(const struct profile_info *info, int64_t *parameters);

/* Hardware thread only: make these the values the next start of this profile's module writes */
void stream_set_parameters(const struct profile_info *info, const int64_t *parameters);

/* Hardware thread only: start the loaded module's stream under a new epoch; false with error filled in */
bool stream_start(struct api_error *error);

/*
 * Check a frame as a module wrote it, frame_bytes long, and send it on as a WebSocket frame of the given
 * type and epoch: a new header, then the payload without its padding. False when the frame is malformed
 */
bool stream_forward_frame(const uint8_t *module_frame, unsigned frame_bytes, unsigned frame_type, unsigned epoch);

#endif
