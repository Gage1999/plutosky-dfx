/*
 * Core logic for the static spectrum: the always-on spectrum of the static design, its stream
 * beside the module's, its epochs and its parameters
 */
#ifndef SPECTRUM_H
#define SPECTRUM_H

#include <stdbool.h>

#include "api_error.h"
#include "cJSON.h"
#include "hw.h"

/* Prove the spectrum and start its stream; call after the hardware thread has started */
void spectrum_init(void);

/* Stop a running spectrum at service exit */
void spectrum_shutdown(void);

/* Hardware thread poll: forwards finished rows; returns nonzero while the spectrum runs */
int spectrum_poll(void);

/* PUT /api/v1/spectrum; returns the reply body, or NULL with error filled in */
cJSON *spectrum_update(const cJSON *request, struct api_error *error);

/*
 * Hardware thread only: end a running spectrum for a change that alters its timing, and start it again after
 * spectrum_pause returns whether it was running, which is when spectrum_resume must follow
 */
bool spectrum_pause(const char *reason);
void spectrum_resume(void);

/* The spectrum object of the status reply, from its state and the counters given; any thread. Caller frees */
cJSON *spectrum_to_json(const struct hw_counters *counters);

/* The spectrum entry of the profile list: its title, payload format and parameter schema. Caller frees */
cJSON *spectrum_schema_json(void);

#endif
