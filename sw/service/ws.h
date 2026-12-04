/*
 * WebSocket fan-out: delivers JSON events and binary frames to every connected client,
 * each through its own bounded queue so a slow client delays nothing else
 */
#ifndef WS_H
#define WS_H

#include <stdbool.h>
#include <stdint.h>

#include "cJSON.h"
#include "civetweb.h"

#define WS_HEADER_BYTES 32
// frame_type values of the binary frame header; the per-client rate limit is kept per type
#define WS_FRAME_TYPE_MODULE 1
#define WS_FRAME_TYPE_SPECTRUM 2

struct ws_frame;

struct ws_counters {
	unsigned clients;
	uint64_t frames_sent;
	uint64_t frames_dropped;
};

void ws_start(struct mg_context *context);
void ws_stop(void);

/* Send an event to every client; the event is consumed */
void ws_broadcast_event(cJSON *event);

/* Send an epoch event to every client and keep it for clients that connect later; the event is consumed */
void ws_begin_epoch(cJSON *epoch_event);

/* Send a stream_end event to every client and forget the kept epoch event; the event is consumed */
void ws_end_epoch(cJSON *end_event);

/* The same pair for the static spectrum's stream, whose epoch event is kept apart from the module's */
void ws_begin_spectrum_epoch(cJSON *epoch_event);
void ws_end_spectrum_epoch(cJSON *end_event);

/*
 * Take a frame buffer from the fixed pool; data returns room for a header and the largest payload
 * NULL when the pool is empty, which is counted as a dropped frame
 */
struct ws_frame *ws_frame_alloc(uint8_t **data);

/*
 * Queue a filled frame of the given length for every client that can take it, and give the buffer back
 * The frame's header must hold one of the WS_FRAME_TYPE values. An unpaced frame goes to every client,
 * outside the per-client frame rate limit: the audio stream's frames
 */
void ws_frame_publish(struct ws_frame *frame, unsigned bytes, bool paced);

void ws_get_counters(struct ws_counters *counters);

#endif
