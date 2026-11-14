/*
 * Core logic for the radio: the JSON form of the receive settings and PUT /api/v1/radio
 */
#ifndef RADIO_H
#define RADIO_H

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

#endif
