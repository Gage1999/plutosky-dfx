/*
 * fm-v1 in the service: its registers from the profile's values and the radio, live changes while it runs,
 * the mute and readouts of each audio frame, the radio rules while it runs, and the park of the center
 */
#ifndef FM_H
#define FM_H

#include <stdbool.h>
#include <stdint.h>

#include "api_error.h"
#include "cJSON.h"
#include "hw.h"

#define FM_MODULE_ID 4
// channel power and peak swing, after the 32-byte header of each fm-v1 frame on the WebSocket
#define FM_READOUT_BYTES 8

// parameter indexes of the fm-v1 profile, in the order of its table entry
enum {
	FM_STATION_HZ,
	FM_WIDTH,
	FM_DEEMPHASIS,
	FM_FRAME_SAMPLES,
	FM_SQUELCH_DBFS,
	FM_SQUELCH_HYSTERESIS_DB,
	FM_MONITOR,
};

/* Everything below runs on the hardware thread, except fm_park_request and fm_readouts_json */

/* Set the radio a load of fm-v1 starts from; false with error filled in */
bool fm_set_radio_for_load(struct api_error *error);

/* Whether the module can run these parameters with the radio as it is now */
bool fm_radio_ready(const int64_t *parameters);

/*
 * Before a start: move a radio the module cannot run these values with to the nearest rate it takes and to a
 * center that reaches the station; center_moved asks for fm_park once the stream runs
 */
bool fm_prepare_radio(const int64_t *values, bool *center_moved, struct api_error *error);

/* The module's start registers from the profile's values and the radio; false with error filled in */
bool fm_setup(const int64_t *values, const struct hw_radio *radio, struct hw_stream_setup *setup,
	      struct api_error *error);

/* Input samples behind one frame for these values at this radio rate */
unsigned fm_input_samples_per_frame(const int64_t *values, const struct hw_radio *radio);

/* The values of the module as it stands, for a service that did not start it: the station from its tuner */
void fm_read_values(int64_t *values);

/* The stream has started with these values, or has stopped */
void fm_started(const int64_t *values, const struct hw_radio *radio);
void fm_stopped(void);

/*
 * Write the live values that differ from the running ones; false with error filled in and nothing changed
 * A station out of reach moves the center too, which takes about 1 s
 */
bool fm_apply_live(const int64_t *values, struct api_error *error);

/* Mute the marked samples of a frame's payload in place, with fades, and write its readouts */
void fm_process_frame(uint8_t *payload, unsigned payload_bytes, uint8_t *readouts);

/* Every poll while the stream runs: the frequency offset average, read once a second */
void fm_poll(void);

/*
 * Radio rules while fm-v1 runs, called from radio.c; each does nothing while it does not
 * fm_fit_sample_rate moves a rate to the nearest whole R from 5 to 128; fm_fit_center returns the center, or one
 * that reaches the station at these settings if it does not, for fm_park to improve on; fm_radio_allows refuses a
 * center that puts the station outside the usable band; fm_radio_begin marks the audio SETTLING before a radio write
 * and returns once it has faded out, 5 ms; fm_radio_end retunes to the station from the new center and ends the mark
 */
int64_t fm_fit_sample_rate(int64_t rate_sps);
int64_t fm_fit_center(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz);
bool fm_radio_allows(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz, struct api_error *error);
void fm_radio_begin(void);
void fm_radio_end(void);

/*
 * Move the center to the quietest spot within 1 MHz of 98.0 MHz, or of the station when it is not in reach from
 * there; result describes the spots read
 */
bool fm_park(cJSON **result, struct api_error *error);

/* POST /api/v1/mode/park; returns the reply body, or NULL with error filled in */
cJSON *fm_park_request(const cJSON *request, struct api_error *error);

/* The readouts for the status, or JSON null while fm-v1 is not running; any thread */
cJSON *fm_readouts_json(void);

#endif
