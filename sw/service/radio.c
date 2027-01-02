/*
 * Core logic for the radio: validates a request against the driver's limits, applies it on the
 * hardware thread, restores the earlier settings if the driver refuses, and reports the read-back
 */
#include "radio.h"

#include <stdio.h>
#include <string.h>

#include "capture.h"
#include "fm.h"
#include "hwthread.h"
#include "spectrum.h"
#include "stream.h"

#define MANUAL_GAIN_MODE "manual"
// a rate reads back a few samples per second off the one asked for
#define RATE_ROUNDING_SPS 10

enum {
	WROTE_RATE = 1 << 0,
	WROTE_BANDWIDTH = 1 << 1,
	WROTE_FREQUENCY = 1 << 2,
	WROTE_GAIN_MODE = 1 << 3,
};

struct radio_request {
	bool has_frequency, has_rate, has_bandwidth, has_gain_mode, has_gain, has_rf_port;
	int64_t frequency, rate, bandwidth;
	int gain;
	char gain_mode[HW_TEXT_MAX];
	char rf_port[HW_TEXT_MAX];
};

struct radio_job {
	const struct radio_request *request;
	struct api_error *error;
	bool failed;
	struct hw_radio result;
	bool stream_paused, spectrum_paused;
	// fm-v1 marks its audio SETTLING from the first write to the retune after the last
	bool held;
	// set when a frequency move left a manual gain different from the one asked for or held
	bool gain_adjusted;
	// the center was moved to keep fm-v1's station in range, and its quietest spot is still to be found
	bool center_moved;
	// the bandwidth followed a new rate: below 0 narrowed, above 0 widened again
	int bandwidth_followed;
};

// the RF bandwidth to go back to once the rate allows it, or 0 while no rate has narrowed it; hardware thread only
static int64_t full_bandwidth_hz;

static void add_warning(cJSON *warnings, const char *field, const char *code, const char *message)
{
	cJSON *warning = cJSON_CreateObject();

	cJSON_AddStringToObject(warning, "field", field);
	cJSON_AddStringToObject(warning, "code", code);
	cJSON_AddStringToObject(warning, "message", message);
	cJSON_AddItemToArray(warnings, warning);
}

cJSON *radio_to_json(const struct hw_radio *radio)
{
	cJSON *object = cJSON_CreateObject();
	cJSON *warnings = cJSON_CreateArray();

	cJSON_AddNumberToObject(object, "center_frequency_hz", (double)radio->center_frequency_hz);
	cJSON_AddNumberToObject(object, "sample_rate_sps", (double)radio->sample_rate_sps);
	cJSON_AddNumberToObject(object, "rf_bandwidth_hz", (double)radio->rf_bandwidth_hz);
	cJSON_AddStringToObject(object, "gain_mode", radio->gain_mode);
	cJSON_AddNumberToObject(object, "gain_db", radio->gain_db);
	cJSON_AddStringToObject(object, "rf_port", radio->rf_port);

	if (radio->center_frequency_hz < GUARANTEED_FREQUENCY_MIN_HZ ||
	    radio->center_frequency_hz > GUARANTEED_FREQUENCY_MAX_HZ)
		add_warning(warnings, "center_frequency_hz", "unguaranteed", "outside 325 MHz to 3.8 GHz");
	if (radio->sample_rate_sps > GUARANTEED_SAMPLE_RATE_MAX_SPS)
		add_warning(warnings, "sample_rate_sps", "unguaranteed", "above 30.72 MSPS");
	if (radio->rf_bandwidth_hz > GUARANTEED_BANDWIDTH_MAX_HZ)
		add_warning(warnings, "rf_bandwidth_hz", "unguaranteed", "above 20 MHz");
	if (radio->rf_bandwidth_hz > radio->sample_rate_sps + RATE_ROUNDING_SPS)
		add_warning(warnings, "rf_bandwidth_hz", "aliasing", "wider than the sample rate");
	if (radio->tx_lo_enabled)
		add_warning(warnings, "tx", "tx_enabled", "the transmit oscillator is powered up");
	cJSON_AddItemToObject(object, "warnings", warnings);
	return object;
}

static bool in_range(int64_t value, struct hw_range range)
{
	return value >= range.min && value <= range.max;
}

static bool in_choices(const char *value, char choices[][HW_TEXT_MAX], int count)
{
	for (int i = 0; i < count; i++) {
		if (strcmp(value, choices[i]) == 0)
			return true;
	}
	return false;
}

/* Check one numeric setting against its hard limits; returns false with the error filled in */
static bool check_range(bool present, int64_t value, struct hw_range range, const char *field, struct api_error *error)
{
	if (!present || in_range(value, range))
		return true;
	api_error_set(error, 400, "out_of_range", field, "%s must be %lld to %lld", field, (long long)range.min,
		  (long long)range.max);
	return false;
}

/* Put back the settings a failed request had already changed */
static void restore(const struct hw_radio *previous, unsigned written)
{
	int result = 0;

	if (written & WROTE_RATE)
		result |= hw_write_radio_sample_rate(previous->sample_rate_sps);
	if (written & WROTE_BANDWIDTH)
		result |= hw_write_radio_rf_bandwidth(previous->rf_bandwidth_hz);
	if (written & WROTE_FREQUENCY)
		result |= hw_write_radio_center_frequency(previous->center_frequency_hz);
	if (written & WROTE_GAIN_MODE)
		result |= hw_write_radio_gain_mode(previous->gain_mode);
	// a frequency move can clamp a manual gain, so the gain is rewritten whenever anything was
	if (written && strcmp(previous->gain_mode, MANUAL_GAIN_MODE) == 0)
		result |= hw_write_radio_gain(previous->gain_db);
	if (result != 0)
		fprintf(stderr, "radio: could not restore every earlier setting\n");
}

static void refused(struct radio_job *job, const struct hw_radio *previous, unsigned written, const char *field,
		    int result)
{
	restore(previous, written);
	api_error_set(job->error, 500, "hardware_error", field, "the driver refused %s: %s", field, strerror(-result));
	job->failed = true;
}

bool radio_is_free(struct api_error *error)
{
	if (!capture_holds_radio())
		return true;
	api_error_set(error, 409, "wrong_state", NULL,
		      "a recording is running");
	return false;
}

static void apply_request(void *argument)
{
	struct radio_job *job = argument;
	struct radio_request fitted = *job->request;
	const struct radio_request *request = &fitted;
	struct api_error *error = job->error;
	struct hw_radio_limits limits;
	struct hw_radio previous;
	const char *gain_mode;
	int64_t rate, bandwidth, full_bandwidth;
	unsigned written = 0;
	bool frequency_moves, gain_known;
	int result, gain, gain_wanted;

	job->failed = true;
	// checked here, on the hardware thread: a recording reads its settings there after it holds the radio
	if (!radio_is_free(error))
		return;
	if (hw_read_radio_limits(&limits) != 0 || hw_read_radio(&previous) != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio");
		return;
	}
	if (!check_range(request->has_frequency, request->frequency, limits.center_frequency_hz, "center_frequency_hz",
			 error) ||
	    !check_range(request->has_rate, request->rate, limits.sample_rate_sps, "sample_rate_sps", error) ||
	    !check_range(request->has_bandwidth, request->bandwidth, limits.rf_bandwidth_hz, "rf_bandwidth_hz", error))
		return;
	// while fm-v1 runs a rate moves to a whole multiple of 480 kHz, and the reply gives the rate set
	if (fitted.has_rate)
		fitted.rate = fm_fit_sample_rate(fitted.rate);
	rate = request->has_rate ? request->rate : previous.sample_rate_sps;
	full_bandwidth = request->has_bandwidth ? 0 : full_bandwidth_hz;
	if (request->has_rate && !request->has_bandwidth) {
		int64_t full = full_bandwidth ? full_bandwidth : previous.rf_bandwidth_hz;

		fitted.bandwidth = full < rate ? full : rate;
		fitted.has_bandwidth = true;
		full_bandwidth = full > rate ? full : 0;
		job->bandwidth_followed = (fitted.bandwidth > previous.rf_bandwidth_hz) -
					  (fitted.bandwidth < previous.rf_bandwidth_hz);
	}
	bandwidth = request->has_bandwidth ? request->bandwidth : previous.rf_bandwidth_hz;
	if (request->has_frequency) {
		if (!fm_radio_allows(request->frequency, rate, bandwidth, error))
			return;
	} else {
		fitted.frequency = fm_fit_center(previous.center_frequency_hz, rate, bandwidth);
		fitted.has_frequency = job->center_moved = fitted.frequency != previous.center_frequency_hz;
	}
	if (request->has_gain_mode && !in_choices(request->gain_mode, limits.gain_modes, limits.gain_mode_count)) {
		api_error_set(error, 400, "invalid_value", "gain_mode", "gain_mode is not one of the supported modes");
		return;
	}
	if (request->has_rf_port && !in_choices(request->rf_port, limits.rf_ports, limits.rf_port_count)) {
		api_error_set(error, 400, "invalid_value", "rf_port", "rf_port is not a port this board connects");
		return;
	}
	gain_mode = request->has_gain_mode ? request->gain_mode : previous.gain_mode;
	if (request->has_gain && strcmp(gain_mode, MANUAL_GAIN_MODE) != 0) {
		api_error_set(error, 400, "invalid_value", "gain_db", "gain_db can only be set when gain_mode is manual");
		return;
	}
	// the gain range belongs to a frequency band, so with a move the gain is fitted to it afterwards
	frequency_moves = request->has_frequency && request->frequency != previous.center_frequency_hz;
	if (!frequency_moves && !check_range(request->has_gain, request->gain, limits.gain_db, "gain_db", error))
		return;

	job->failed = false;
	fm_radio_begin();
	job->held = true;
	if (request->has_rate && request->rate != previous.sample_rate_sps) {
		// frame timing follows the sample rate, so a running stream ends here and a new one starts after
		job->stream_paused = stream_pause("radio_change");
		job->spectrum_paused = spectrum_pause("radio_change");
		written |= WROTE_RATE;
		if ((result = hw_write_radio_sample_rate(request->rate)) != 0)
			return refused(job, &previous, written, "sample_rate_sps", result);
	}
	if (request->has_bandwidth && request->bandwidth != previous.rf_bandwidth_hz) {
		written |= WROTE_BANDWIDTH;
		if ((result = hw_write_radio_rf_bandwidth(request->bandwidth)) != 0)
			return refused(job, &previous, written, "rf_bandwidth_hz", result);
	}
	if (frequency_moves) {
		// the spectrum's rows name the center of their epoch, so rows of two tunings must not share one
		if (!job->spectrum_paused)
			job->spectrum_paused = spectrum_pause("radio_change");
		written |= WROTE_FREQUENCY;
		if ((result = hw_write_radio_center_frequency(request->frequency)) != 0)
			return refused(job, &previous, written, "center_frequency_hz", result);
		if ((result = hw_read_radio_limits(&limits)) != 0)
			return refused(job, &previous, written, "gain_db", result);
	}
	gain = request->gain;
	if (gain < limits.gain_db.min)
		gain = (int)limits.gain_db.min;
	if (gain > limits.gain_db.max)
		gain = (int)limits.gain_db.max;
	if (request->has_gain_mode && strcmp(request->gain_mode, previous.gain_mode) != 0) {
		written |= WROTE_GAIN_MODE;
		if ((result = hw_write_radio_gain_mode(request->gain_mode)) != 0)
			return refused(job, &previous, written, "gain_mode", result);
	}
	if (request->has_gain && (result = hw_write_radio_gain(gain)) != 0)
		return refused(job, &previous, written, "gain_db", result);

	full_bandwidth_hz = full_bandwidth;
	if (hw_read_radio(&job->result) != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio back");
		job->failed = true;
		return;
	}
	// a held gain is only known when the radio was already in manual mode
	gain_known = request->has_gain || strcmp(previous.gain_mode, MANUAL_GAIN_MODE) == 0;
	gain_wanted = request->has_gain ? request->gain : previous.gain_db;
	job->gain_adjusted = frequency_moves && gain_known && strcmp(job->result.gain_mode, MANUAL_GAIN_MODE) == 0 &&
			     job->result.gain_db != gain_wanted;
}

/* Park a center that was moved for the station; on a failure the station still plays from where the center is */
static void find_quiet_center(struct radio_job *job)
{
	struct api_error error;
	cJSON *park = NULL;

	if (!fm_park(&park, &error))
		fprintf(stderr, "radio: no quiet center found: %s\n", error.message);
	cJSON_Delete(park);
	if (hw_read_radio(&job->result) != 0) {
		api_error_set(job->error, 500, "hardware_error", NULL, "could not read the radio back");
		job->failed = true;
	}
}

static void apply_and_resume(void *argument)
{
	struct radio_job *job = argument;

	apply_request(job);
	// a new rate restarts fm-v1, which drops the hold; fm_radio_end then does nothing
	if (job->stream_paused)
		stream_resume();
	if (job->center_moved && !job->failed)
		find_quiet_center(job);
	if (job->held)
		fm_radio_end();
	if (job->spectrum_paused)
		spectrum_resume();
}

static bool parse_text(const cJSON *item, char *text, struct api_error *error)
{
	if (!cJSON_IsString(item) || strlen(item->valuestring) >= HW_TEXT_MAX) {
		api_error_set(error, 400, "invalid_value", item->string, "%s must be a short string", item->string);
		return false;
	}
	snprintf(text, HW_TEXT_MAX, "%s", item->valuestring);
	return true;
}

static bool parse_request(const cJSON *body, struct radio_request *request, struct api_error *error)
{
	const cJSON *item;
	int64_t gain = 0;

	memset(request, 0, sizeof(*request));
	cJSON_ArrayForEach(item, body) {
		bool ok;

		if (strcmp(item->string, "center_frequency_hz") == 0) {
			ok = request->has_frequency = api_parse_integer(item, &request->frequency, error);
		} else if (strcmp(item->string, "sample_rate_sps") == 0) {
			ok = request->has_rate = api_parse_integer(item, &request->rate, error);
		} else if (strcmp(item->string, "rf_bandwidth_hz") == 0) {
			ok = request->has_bandwidth = api_parse_integer(item, &request->bandwidth, error);
		} else if (strcmp(item->string, "gain_db") == 0) {
			ok = request->has_gain = api_parse_integer(item, &gain, error);
			if (ok && (gain < -1000 || gain > 1000)) {
				api_error_set(error, 400, "out_of_range", "gain_db", "gain_db is far outside any gain range");
				ok = false;
			}
			request->gain = (int)gain;
		} else if (strcmp(item->string, "gain_mode") == 0) {
			ok = request->has_gain_mode = parse_text(item, request->gain_mode, error);
		} else if (strcmp(item->string, "rf_port") == 0) {
			ok = request->has_rf_port = parse_text(item, request->rf_port, error);
		} else {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a radio setting", item->string);
			ok = false;
		}
		if (!ok)
			return false;
	}
	return true;
}

cJSON *radio_update(const cJSON *body, struct api_error *error)
{
	struct radio_request request;
	struct radio_job job = {.request = &request, .error = error};
	cJSON *reply, *radio;
	char message[96];

	if (!parse_request(body, &request, error))
		return NULL;
	if (!hwthread_call_within(apply_and_resume, &job, HWTHREAD_QUEUE_LIMIT_MS)) {
		api_error_set(error, 409, "busy", NULL, "busy with a decoder switch, try again");
		return NULL;
	}
	if (job.failed)
		return NULL;
	reply = cJSON_CreateObject();
	radio = radio_to_json(&job.result);
	if (job.gain_adjusted) {
		snprintf(message, sizeof(message), "Gain set to %d dB, the limit at this frequency", job.result.gain_db);
		add_warning(cJSON_GetObjectItemCaseSensitive(radio, "warnings"), "gain_db", "adjusted", message);
	}
	if (job.bandwidth_followed) {
		snprintf(message, sizeof(message),
			 job.bandwidth_followed < 0 ? "RF bandwidth narrowed to %.7g MHz"
						    : "RF bandwidth widened to %.7g MHz",
			 (double)job.result.rf_bandwidth_hz / 1e6);
		add_warning(cJSON_GetObjectItemCaseSensitive(radio, "warnings"), "rf_bandwidth_hz", "adjusted", message);
	}
	if (job.center_moved) {
		snprintf(message, sizeof(message), "Center moved to %.7g MHz",
			 (double)job.result.center_frequency_hz / 1e6);
		add_warning(cJSON_GetObjectItemCaseSensitive(radio, "warnings"), "center_frequency_hz", "adjusted", message);
	}
	cJSON_AddItemToObject(reply, "radio", radio);
	return reply;
}

bool radio_set(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz, struct hw_radio *result,
	       struct api_error *error)
{
	struct radio_request request = {
		.has_frequency = center_hz != 0, .frequency = center_hz,
		.has_rate = rate_sps != 0, .rate = rate_sps,
		.has_bandwidth = bandwidth_hz != 0, .bandwidth = bandwidth_hz,
	};
	struct radio_job job = {.request = &request, .error = error};

	apply_and_resume(&job);
	if (job.failed)
		return false;
	*result = job.result;
	return true;
}

