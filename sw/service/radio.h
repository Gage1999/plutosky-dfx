/*
 * Core logic for the radio: the JSON form of the receive settings and PUT /api/v1/radio
 */
#ifndef RADIO_H
#define RADIO_H

#include <stdbool.h>
#include <stdint.h>

#include "api_error.h"
#include "cJSON.h"
#include "hw.h"

#define GUARANTEED_FREQUENCY_MIN_HZ 325000000LL
#define GUARANTEED_FREQUENCY_MAX_HZ 3800000000LL
#define GUARANTEED_SAMPLE_RATE_MAX_SPS 30720000LL
#define GUARANTEED_BANDWIDTH_MAX_HZ 20000000LL

/* The settings as the API reports them, with a warning for each one outside its guaranteed range. Caller frees */
cJSON *radio_to_json(const struct hw_radio *radio);

/*
 * Validate and apply a radio request, then read the settings back
 * Returns the reply body, or NULL with error filled in; a 400 error means the radio holds its earlier settings
 */
cJSON *radio_update(const cJSON *request, struct api_error *error);

/* Whether the radio may change now; false with error filled in while a recording holds it */
bool radio_is_free(struct api_error *error);

/*
 * Hardware thread only: set the center, sample rate and RF bandwidth as a PUT would, each left as it is when 0
 * result holds the settings read back; false with error filled in
 */
bool radio_set(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz, struct hw_radio *result,
	       struct api_error *error);

#endif
