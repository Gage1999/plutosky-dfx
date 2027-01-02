/*
 * fm-v1 in the service: its registers from the profile's values and the radio, live changes while it runs,
 * the mute and readouts of each audio frame, the radio rules while it runs, and the park of the center
 */
#include "fm.h"

#include <math.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "hwthread.h"
#include "profiles.h"
#include "radio.h"
#include "spectrum.h"
#include "stream.h"

#define REG_DECIMATION 0x104u
#define REG_TUNE_STEP 0x108u
#define REG_WIDTH 0x10Cu
#define REG_DEEMPH_ALPHA 0x110u
#define REG_FRAME_SAMPLES 0x114u
#define REG_CHANNEL_POWER 0x118u
#define REG_FREQ_TOTAL_LO 0x11Cu
#define REG_FREQ_TOTAL_HI 0x120u
#define REG_MEASUREMENTS 0x124u
#define REG_SQUELCH_THRESHOLD 0x128u
#define REG_SQUELCH_HYSTERESIS 0x12Cu
#define REG_SETTLING_HOLD 0x130u
#define REG_SWING_PEAK 0x134u

#define LOAD_CENTER_HZ 98000000LL
#define LOAD_SAMPLE_RATE_SPS 30720000LL
#define LOAD_RF_BANDWIDTH_HZ 22000000LL

#define RATE_PER_DECIMATION 480000LL
#define DECIMATION_MIN 5
#define DECIMATION_MAX 128
#define AUDIO_PER_DECIMATION 10u
#define DISCRIMINATOR_RATE 240000.0
#define COUNTS_PER_TURN 65536.0
#define WINDOW_SAMPLES 8192
#define CHANNEL_HALF_WIDTH_HZ 100000LL
// the radio leaves a bump at its center; from here on the channel filter removes it
#define CENTER_CLEARANCE_HZ 150000LL
// a center reads back a few Hz off the one asked for
#define CENTER_STEP_HZ 10
// CHANNEL_POWER of a full-scale tone when R is a power of two; one step is 10 log10(2) / 256 dB
#define FULL_SCALE_POWER 11264.0
#define DB_PER_POWER_STEP 0.011758984205624
#define REGISTER_MAX 65535.0
// SWING_PEAK before any window has ended: the lowest above the highest
#define SWING_EMPTY 0x7FFF8000u
#define SAMPLE_FLAG_BITS 0xFFu
#define SAMPLE_SQUELCHED 1u
#define SAMPLE_SETTLING 2u
// 5 ms at 48 kHz
#define FADE_SAMPLES 240u
#define FADE_NS 5000000LL
#define OFFSET_INTERVAL_NS 1000000000LL
// readings kept for the offset average: the oldest is 5 s before the newest
#define OFFSET_READINGS 6
#define PARK_SPOT_HZ 100000LL
#define PARK_SPOTS_EACH_SIDE 10
#define PARK_SPOTS (2 * PARK_SPOTS_EACH_SIDE + 1)
#define PARK_REACH_HZ (PARK_SPOTS_EACH_SIDE * PARK_SPOT_HZ)
// two windows of 34 ms are needed per spot; a stalled module must not hold the hardware thread
#define PARK_WINDOW_TIMEOUT_NS 500000000LL
#define WAIT_POLL_NS 2000000L

static const uint32_t deemphasis_alpha[] = {3542, 5240, 0};

static struct {
	bool running;
	int64_t values[PROFILE_PARAMETER_MAX];
	int64_t center_hz, rate_sps;
	unsigned decimation;
	double full_scale;
	// gain of the mute in steps of 1 / FADE_SAMPLES
	unsigned fade;
	// nested radio writes under one SETTLING_HOLD
	int hold_depth;
	struct {
		uint32_t measurements;
		int64_t total;
	} readings[OFFSET_READINGS];
	int reading_count;
	// after a retune, readings count from this MEASUREMENTS on: the windows before hold the old station
	uint32_t accept_from;
	int64_t next_reading_ns;
	bool offset_known;
	double offset_counts;
} fm;

// what the status shows, for any thread
static pthread_mutex_t view_lock = PTHREAD_MUTEX_INITIALIZER;
static struct {
	bool running;
	bool power_known, swing_known, offset_known;
	double power_dbfs, swing_hz, offset_hz, offset_seconds;
} view;

static int64_t now_ns(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec;
}

static uint32_t get_le32(const uint8_t *bytes)
{
	return bytes[0] | (uint32_t)bytes[1] << 8 | (uint32_t)bytes[2] << 16 | (uint32_t)bytes[3] << 24;
}

static void put_le32(uint8_t *bytes, uint32_t value)
{
	for (int i = 0; i < 4; i++)
		bytes[i] = (uint8_t)(value >> (8 * i));
}

/* TUNE_STEP for an offset: round(offset x 2^32 / rate), modulo 2^32 */
static uint32_t tune_step(int64_t offset_hz, int64_t rate_sps)
{
	int64_t scaled = offset_hz * (INT64_C(1) << 32);
	int64_t step = scaled >= 0 ? (scaled + rate_sps / 2) / rate_sps : -((-scaled + rate_sps / 2) / rate_sps);

	return (uint32_t)step;
}

/* R for a radio rate, or 0 when the rate is not within 0.01 % of a whole multiple of 480 kHz from 5 to 128 */
static unsigned decimation_of(int64_t rate_sps)
{
	int64_t r = (rate_sps + RATE_PER_DECIMATION / 2) / RATE_PER_DECIMATION;

	if (r < DECIMATION_MIN || r > DECIMATION_MAX)
		return 0;
	if (llabs(rate_sps - r * RATE_PER_DECIMATION) * 10000 > r * RATE_PER_DECIMATION)
		return 0;
	return (unsigned)r;
}

/* CHANNEL_POWER of a full-scale tone at this R: the CIC's gain is R^5 over the next power of two */
static double full_scale_power(unsigned decimation)
{
	uint64_t gain = (uint64_t)decimation * decimation * decimation * decimation * decimation;
	int shift = 0;

	while ((UINT64_C(1) << shift) < gain)
		shift++;
	return FULL_SCALE_POWER + 512.0 * (log2((double)gain) - shift);
}

/* How far from the center a station may sit: its channel inside the analog bandwidth and below Nyquist */
static int64_t usable_offset_hz(int64_t rate_sps, int64_t bandwidth_hz)
{
	int64_t half = bandwidth_hz < rate_sps ? bandwidth_hz / 2 : rate_sps / 2;

	return half - CHANNEL_HALF_WIDTH_HZ;
}

static bool station_reachable(int64_t station_hz, int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz)
{
	return llabs(station_hz - center_hz) <= usable_offset_hz(rate_sps, bandwidth_hz) + CENTER_STEP_HZ;
}

/*
 * The centers a park may choose from at these settings, all in reach of the station and clear of its channel, and the
 * center to read them from; with none, in a band too narrow for that, middle is the best center there is
 */
static int park_spots(int64_t station_hz, int64_t rate_sps, int64_t bandwidth_hz, int64_t *middle, int64_t *spots)
{
	int64_t usable = usable_offset_hz(rate_sps, bandwidth_hz);
	int count = 0;

	*middle = LOAD_CENTER_HZ;
	if (llabs(station_hz - LOAD_CENTER_HZ) + PARK_REACH_HZ > usable)
		*middle = (station_hz + PARK_SPOT_HZ / 2) / PARK_SPOT_HZ * PARK_SPOT_HZ;
	for (int i = -PARK_SPOTS_EACH_SIDE; i <= PARK_SPOTS_EACH_SIDE; i++) {
		int64_t spot = *middle + i * PARK_SPOT_HZ, offset = llabs(station_hz - spot);

		if (offset >= CENTER_CLEARANCE_HZ && offset <= usable && llabs(spot - *middle) <= usable)
			spots[count++] = spot;
	}
	if (count == 0)
		*middle = station_hz + (usable > 0 ? usable : 0);
	return count;
}

static uint32_t clamp_register(double value, double low)
{
	value = round(value);
	if (value < low)
		return (uint32_t)low;
	return value > REGISTER_MAX ? (uint32_t)REGISTER_MAX : (uint32_t)value;
}

static uint32_t squelch_threshold(int64_t dbfs_hundredths, double full_scale)
{
	if (dbfs_hundredths == PROFILE_VALUE_OFF)
		return 0;
	// 0 turns the squelch off, so the lowest threshold is 1
	return clamp_register(full_scale + (double)dbfs_hundredths / PROFILE_NUMBER_SCALE / DB_PER_POWER_STEP, 1);
}

static uint32_t squelch_hysteresis(int64_t db_hundredths)
{
	return clamp_register((double)db_hundredths / PROFILE_NUMBER_SCALE / DB_PER_POWER_STEP, 0);
}

static void publish_view(void)
{
	pthread_mutex_lock(&view_lock);
	view.running = fm.running;
	if (!fm.running)
		view.power_known = view.swing_known = view.offset_known = false;
	pthread_mutex_unlock(&view_lock);
}

/* Start the offset average again: windows before this moment may hold another station */
static void restart_average(void)
{
	uint32_t measurements = 0;

	hw_read_module_extension(REG_MEASUREMENTS, &measurements);
	fm.accept_from = measurements + 2;
	fm.reading_count = 0;
	fm.offset_known = false;
	fm.next_reading_ns = now_ns();
	pthread_mutex_lock(&view_lock);
	view.offset_known = false;
	pthread_mutex_unlock(&view_lock);
}

bool fm_set_radio_for_load(struct api_error *error)
{
	struct hw_radio radio;

	return radio_set(LOAD_CENTER_HZ, LOAD_SAMPLE_RATE_SPS, LOAD_RF_BANDWIDTH_HZ, &radio, error);
}

bool fm_setup(const int64_t *values, const struct hw_radio *radio, struct hw_stream_setup *setup,
	      struct api_error *error)
{
	unsigned decimation = decimation_of(radio->sample_rate_sps);
	double full_scale;

	if (!decimation) {
		api_error_set(error, 409, "wrong_state", NULL,
			      "the sample rate must be a multiple of 480 kHz");
		return false;
	}
	if (!station_reachable(values[FM_STATION_HZ], radio->center_frequency_hz, radio->sample_rate_sps,
			       radio->rf_bandwidth_hz)) {
		api_error_set(error, 409, "wrong_state", "station_hz", "the station is out of range");
		return false;
	}
	full_scale = full_scale_power(decimation);
	{
		const uint32_t registers[][2] = {
			{REG_DECIMATION, decimation},
			{REG_TUNE_STEP, tune_step(values[FM_STATION_HZ] - radio->center_frequency_hz, radio->sample_rate_sps)},
			{REG_WIDTH, (uint32_t)values[FM_WIDTH]},
			{REG_DEEMPH_ALPHA, deemphasis_alpha[values[FM_DEEMPHASIS]]},
			{REG_FRAME_SAMPLES, (uint32_t)values[FM_FRAME_SAMPLES]},
			{REG_SQUELCH_THRESHOLD, squelch_threshold(values[FM_SQUELCH_DBFS], full_scale)},
			{REG_SQUELCH_HYSTERESIS, squelch_hysteresis(values[FM_SQUELCH_HYSTERESIS_DB])},
			{REG_SETTLING_HOLD, 0},
		};

		setup->parameter_count = 0;
		for (size_t i = 0; i < sizeof(registers) / sizeof(registers[0]); i++) {
			setup->offsets[setup->parameter_count] = registers[i][0];
			setup->values[setup->parameter_count++] = registers[i][1];
		}
	}
	return true;
}

bool fm_radio_ready(const int64_t *parameters)
{
	struct hw_stream_setup unused_setup;
	struct api_error unused_error;
	struct hw_radio radio;

	return hw_read_radio(&radio) == 0 && fm_setup(parameters, &radio, &unused_setup, &unused_error);
}

/* The nearest rate that is a whole multiple of 480 kHz from 2.4 to 61.44 MSPS */
static int64_t nearest_rate(int64_t rate_sps)
{
	int64_t r = (rate_sps + RATE_PER_DECIMATION / 2) / RATE_PER_DECIMATION;

	if (r < DECIMATION_MIN)
		r = DECIMATION_MIN;
	if (r > DECIMATION_MAX)
		r = DECIMATION_MAX;
	return r * RATE_PER_DECIMATION;
}

bool fm_prepare_radio(const int64_t *values, bool *center_moved, struct api_error *error)
{
	int64_t spots[PARK_SPOTS], center = 0, rate = 0;
	struct hw_radio radio;

	*center_moved = false;
	if (hw_read_radio(&radio) != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio");
		return false;
	}
	if (!decimation_of(radio.sample_rate_sps))
		radio.sample_rate_sps = rate = nearest_rate(radio.sample_rate_sps);
	if (!station_reachable(values[FM_STATION_HZ], radio.center_frequency_hz, radio.sample_rate_sps,
			       radio.rf_bandwidth_hz)) {
		park_spots(values[FM_STATION_HZ], radio.sample_rate_sps, radio.rf_bandwidth_hz, &center, spots);
		*center_moved = true;
	}
	return (!center && !rate) || radio_set(center, rate, 0, &radio, error);
}

unsigned fm_input_samples_per_frame(const int64_t *values, const struct hw_radio *radio)
{
	return AUDIO_PER_DECIMATION * decimation_of(radio->sample_rate_sps) * (unsigned)values[FM_FRAME_SAMPLES];
}

void fm_read_values(int64_t *values)
{
	const struct profile_info *info = profile_info_find(FM_MODULE_ID);
	struct hw_radio radio;
	uint32_t step, alpha, samples;

	profile_defaults(info, values);
	if (hw_read_radio(&radio) == 0 && hw_read_module_extension(REG_TUNE_STEP, &step) == 0)
		values[FM_STATION_HZ] = radio.center_frequency_hz +
					llround((double)(int32_t)step * (double)radio.sample_rate_sps / 4294967296.0);
	if (hw_read_module_extension(REG_DEEMPH_ALPHA, &alpha) == 0) {
		for (int i = 0; i < (int)(sizeof(deemphasis_alpha) / sizeof(deemphasis_alpha[0])); i++)
			if (deemphasis_alpha[i] == alpha)
				values[FM_DEEMPHASIS] = i;
	}
	if (hw_read_module_extension(REG_FRAME_SAMPLES, &samples) == 0 &&
	    samples >= info->parameters[FM_FRAME_SAMPLES].min && samples <= info->parameters[FM_FRAME_SAMPLES].max)
		values[FM_FRAME_SAMPLES] = samples;
}

void fm_started(const int64_t *values, const struct hw_radio *radio)
{
	memcpy(fm.values, values, sizeof(fm.values));
	fm.center_hz = radio->center_frequency_hz;
	fm.rate_sps = radio->sample_rate_sps;
	fm.decimation = decimation_of(radio->sample_rate_sps);
	fm.full_scale = full_scale_power(fm.decimation);
	// the module marks its first samples SETTLING, so the audio fades in from silence
	fm.fade = 0;
	fm.hold_depth = 0;
	fm.running = true;
	restart_average();
	publish_view();
}

void fm_stopped(void)
{
	fm.running = false;
	fm.hold_depth = 0;
	publish_view();
}

/* Tune to another station, with a new center if the one set does not reach it; false with the old station kept */
static bool tune(int64_t station_hz, struct api_error *error)
{
	int64_t station_before = fm.values[FM_STATION_HZ];
	struct api_error unused_error;
	struct hw_radio radio;
	cJSON *park = NULL;
	bool parked;

	if (hw_read_radio(&radio) != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio");
		return false;
	}
	if (station_reachable(station_hz, radio.center_frequency_hz, radio.sample_rate_sps, radio.rf_bandwidth_hz)) {
		// the module marks a retune SETTLING by itself
		hw_write_module_extension(REG_TUNE_STEP,
					  tune_step(station_hz - radio.center_frequency_hz, radio.sample_rate_sps));
		restart_average();
		return true;
	}
	if (!radio_is_free(error))
		return false;
	// held until the station and the center belong together again, also after a failed park
	fm_radio_begin();
	fm.values[FM_STATION_HZ] = station_hz;
	parked = fm_park(&park, error);
	cJSON_Delete(park);
	if (!parked) {
		fm.values[FM_STATION_HZ] = station_before;
		radio_set(radio.center_frequency_hz, 0, 0, &radio, &unused_error);
	}
	fm_radio_end();
	return parked;
}

bool fm_apply_live(const int64_t *values, struct api_error *error)
{
	if (!fm.running)
		return true;
	if (values[FM_STATION_HZ] != fm.values[FM_STATION_HZ] && !tune(values[FM_STATION_HZ], error))
		return false;
	if (values[FM_DEEMPHASIS] != fm.values[FM_DEEMPHASIS])
		hw_write_module_extension(REG_DEEMPH_ALPHA, deemphasis_alpha[values[FM_DEEMPHASIS]]);
	if (values[FM_SQUELCH_DBFS] != fm.values[FM_SQUELCH_DBFS])
		hw_write_module_extension(REG_SQUELCH_THRESHOLD, squelch_threshold(values[FM_SQUELCH_DBFS], fm.full_scale));
	if (values[FM_SQUELCH_HYSTERESIS_DB] != fm.values[FM_SQUELCH_HYSTERESIS_DB])
		hw_write_module_extension(REG_SQUELCH_HYSTERESIS, squelch_hysteresis(values[FM_SQUELCH_HYSTERESIS_DB]));
	memcpy(fm.values, values, sizeof(fm.values));
	return true;
}

void fm_process_frame(uint8_t *payload, unsigned payload_bytes, uint8_t *readouts)
{
	uint32_t power = 0, swing = SWING_EMPTY;
	int32_t power_centi_db = INT32_MIN;
	uint32_t swing_hz = UINT32_MAX;
	bool monitor = fm.values[FM_MONITOR] != 0;

	hw_read_module_extension(REG_CHANNEL_POWER, &power);
	hw_read_module_extension(REG_SWING_PEAK, &swing);
	// 0 is the reset value: no window has ended since RUN
	if (power)
		power_centi_db = (int32_t)lround((power - fm.full_scale) * DB_PER_POWER_STEP * 100.0);
	if (swing != SWING_EMPTY) {
		int16_t highest = (int16_t)(swing & 0xFFFF), lowest = (int16_t)(swing >> 16);
		// the swing is measured from the carrier: the offset average, or the middle of the two until there is one
		double carrier = fm.offset_known ? fm.offset_counts : (highest + lowest) / 2.0;
		double counts = fmax(fmax(highest - carrier, carrier - lowest), 0.0);

		swing_hz = (uint32_t)lround(counts * DISCRIMINATOR_RATE / COUNTS_PER_TURN);
	}
	put_le32(readouts, (uint32_t)power_centi_db);
	put_le32(readouts + 4, swing_hz);

	for (unsigned at = 0; at + 4 <= payload_bytes; at += 4) {
		uint32_t word = get_le32(payload + at);
		bool marked = (word & SAMPLE_SETTLING) || ((word & SAMPLE_SQUELCHED) && !monitor);

		if (marked)
			fm.fade = fm.fade ? fm.fade - 1 : 0;
		else if (fm.fade < FADE_SAMPLES)
			fm.fade++;
		if (fm.fade < FADE_SAMPLES) {
			int64_t audio = (int32_t)(word & ~SAMPLE_FLAG_BITS);
			uint32_t scaled = (uint32_t)(int32_t)(audio * fm.fade / FADE_SAMPLES);

			put_le32(payload + at, (scaled & ~SAMPLE_FLAG_BITS) | (word & SAMPLE_FLAG_BITS));
		}
	}

	pthread_mutex_lock(&view_lock);
	view.power_known = power_centi_db != INT32_MIN;
	view.power_dbfs = power_centi_db / 100.0;
	view.swing_known = swing_hz != UINT32_MAX;
	view.swing_hz = swing_hz;
	pthread_mutex_unlock(&view_lock);
}

/* MEASUREMENTS and FREQ_TOTAL from one window; false when a window ended between the reads */
static bool read_total(uint32_t *measurements, int64_t *total)
{
	uint32_t before = 0, low = 0, high = 0, after = 1;

	hw_read_module_extension(REG_MEASUREMENTS, &before);
	hw_read_module_extension(REG_FREQ_TOTAL_LO, &low);
	hw_read_module_extension(REG_FREQ_TOTAL_HI, &high);
	hw_read_module_extension(REG_MEASUREMENTS, &after);
	*measurements = after;
	*total = (int64_t)((uint64_t)high << 32 | low);
	return before == after;
}

void fm_poll(void)
{
	int64_t now = now_ns();
	uint32_t measurements, windows;
	int64_t total;

	if (!fm.running || now < fm.next_reading_ns)
		return;
	fm.next_reading_ns = now + OFFSET_INTERVAL_NS;
	if (!read_total(&measurements, &total) || measurements < fm.accept_from)
		return;
	if (fm.reading_count == OFFSET_READINGS) {
		memmove(fm.readings, fm.readings + 1, sizeof(fm.readings[0]) * (OFFSET_READINGS - 1));
		fm.reading_count--;
	}
	fm.readings[fm.reading_count].measurements = measurements;
	fm.readings[fm.reading_count++].total = total;
	windows = measurements - fm.readings[0].measurements;
	if (fm.reading_count < 2 || windows == 0)
		return;
	fm.offset_counts = (double)(total - fm.readings[0].total) / ((double)windows * WINDOW_SAMPLES);
	fm.offset_known = true;
	pthread_mutex_lock(&view_lock);
	view.offset_known = true;
	view.offset_hz = fm.offset_counts * DISCRIMINATOR_RATE / COUNTS_PER_TURN;
	view.offset_seconds = windows * WINDOW_SAMPLES / DISCRIMINATOR_RATE;
	pthread_mutex_unlock(&view_lock);
}

int64_t fm_fit_sample_rate(int64_t rate_sps)
{
	return fm.running ? nearest_rate(rate_sps) : rate_sps;
}

int64_t fm_fit_center(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz)
{
	int64_t spots[PARK_SPOTS], middle;

	if (!fm.running || station_reachable(fm.values[FM_STATION_HZ], center_hz, rate_sps, bandwidth_hz))
		return center_hz;
	park_spots(fm.values[FM_STATION_HZ], rate_sps, bandwidth_hz, &middle, spots);
	return middle;
}

bool fm_radio_allows(int64_t center_hz, int64_t rate_sps, int64_t bandwidth_hz, struct api_error *error)
{
	if (!fm.running || station_reachable(fm.values[FM_STATION_HZ], center_hz, rate_sps, bandwidth_hz))
		return true;
	api_error_set(error, 409, "wrong_state", NULL,
		      "%.7g MHz would be out of range",
		      (double)fm.values[FM_STATION_HZ] / 1e6);
	return false;
}

/* Keep both streams moving while a job waits on the module, as the hardware thread's poll would */
static void poll_while_waiting(void)
{
	struct timespec pause = {.tv_nsec = WAIT_POLL_NS};

	stream_poll();
	spectrum_poll();
	nanosleep(&pause, NULL);
}

void fm_radio_begin(void)
{
	int64_t faded;

	if (!fm.running || fm.hold_depth++ > 0)
		return;
	hw_write_module_extension(REG_SETTLING_HOLD, 1);
	// a radio write during the fade is heard: a gain step is a burst of noise
	faded = now_ns() + FADE_NS;
	while (now_ns() < faded)
		poll_while_waiting();
}

void fm_radio_end(void)
{
	struct hw_radio radio;

	if (!fm.running || fm.hold_depth == 0 || --fm.hold_depth > 0)
		return;
	if (hw_read_radio(&radio) == 0) {
		// while the hold is set the module takes a TUNE_STEP write at once
		hw_write_module_extension(REG_TUNE_STEP, tune_step(fm.values[FM_STATION_HZ] - radio.center_frequency_hz,
								   radio.sample_rate_sps));
		fm.center_hz = radio.center_frequency_hz;
	}
	restart_average();
	hw_write_module_extension(REG_SETTLING_HOLD, 0);
}

/* CHANNEL_POWER of the first whole window after now; false when the module stops ending windows */
static bool next_window_power(uint32_t *power)
{
	uint32_t start = 0, measurements = 0;
	int64_t deadline = now_ns() + PARK_WINDOW_TIMEOUT_NS;

	hw_read_module_extension(REG_MEASUREMENTS, &start);
	// the window in progress holds the spot before; the one after it is whole
	do {
		if (!fm.running || now_ns() > deadline)
			return false;
		poll_while_waiting();
		hw_read_module_extension(REG_MEASUREMENTS, &measurements);
	} while (measurements < start + 2);
	return hw_read_module_extension(REG_CHANNEL_POWER, power) == 0;
}

bool fm_park(cJSON **result, struct api_error *error)
{
	struct hw_radio radio;
	uint32_t powers[PARK_SPOTS];
	int64_t spot_hz[PARK_SPOTS], middle, chosen;
	int count, quietest = 0;
	cJSON *spots;

	if (!fm.running) {
		api_error_set(error, 409, "wrong_state", NULL, "the park needs fm-v1 running");
		return false;
	}
	if (!radio_is_free(error))
		return false;
	if (hw_read_radio(&radio) != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio");
		return false;
	}
	count = park_spots(fm.values[FM_STATION_HZ], radio.sample_rate_sps, radio.rf_bandwidth_hz, &middle, spot_hz);
	fm_radio_begin();
	if (!radio_set(middle, 0, 0, &radio, error)) {
		fm_radio_end();
		return false;
	}
	for (int i = 0; i < count; i++) {
		hw_write_module_extension(REG_TUNE_STEP, tune_step(spot_hz[i] - radio.center_frequency_hz,
								   radio.sample_rate_sps));
		if (!next_window_power(&powers[i])) {
			fm_radio_end();
			api_error_set(error, 500, "hardware_error", NULL, "the decoder stopped responding");
			return false;
		}
	}
	// on a tie the spot nearer the middle wins
	for (int i = 1; i < count; i++) {
		if (powers[i] < powers[quietest] ||
		    (powers[i] == powers[quietest] && llabs(spot_hz[i] - middle) < llabs(spot_hz[quietest] - middle)))
			quietest = i;
	}
	chosen = count ? spot_hz[quietest] : middle;
	if (!radio_set(chosen, 0, 0, &radio, error)) {
		fm_radio_end();
		return false;
	}
	fm_radio_end();

	*result = cJSON_CreateObject();
	cJSON_AddNumberToObject(*result, "center_frequency_hz", (double)chosen);
	spots = cJSON_AddArrayToObject(*result, "spots");
	for (int i = 0; i < count; i++) {
		cJSON *spot = cJSON_CreateObject();

		cJSON_AddNumberToObject(spot, "frequency_hz", (double)spot_hz[i]);
		cJSON_AddNumberToObject(spot, "channel_power_dbfs",
					round((powers[i] - fm.full_scale) * DB_PER_POWER_STEP * 100.0) / 100.0);
		cJSON_AddItemToArray(spots, spot);
	}
	return true;
}

struct park_job {
	struct api_error *error;
	cJSON *reply;
};

static void park_job(void *argument)
{
	struct park_job *job = argument;
	struct hw_radio radio;
	cJSON *park = NULL;

	if (!fm_park(&park, job->error))
		return;
	job->reply = cJSON_CreateObject();
	if (hw_read_radio(&radio) == 0)
		cJSON_AddItemToObject(job->reply, "radio", radio_to_json(&radio));
	cJSON_AddItemToObject(job->reply, "park", park);
}

cJSON *fm_park_request(const cJSON *request, struct api_error *error)
{
	struct park_job job = {.error = error};

	if (cJSON_GetArraySize(request) != 0) {
		api_error_set(error, 400, "unknown_field", request->child->string, "the park takes no settings");
		return NULL;
	}
	if (!hwthread_call_within(park_job, &job, HWTHREAD_QUEUE_LIMIT_MS)) {
		api_error_set(error, 409, "busy", NULL, "busy with a decoder switch, try again");
		return NULL;
	}
	return job.reply;
}

cJSON *fm_readouts_json(void)
{
	cJSON *object;

	pthread_mutex_lock(&view_lock);
	if (!view.running) {
		pthread_mutex_unlock(&view_lock);
		return cJSON_CreateNull();
	}
	object = cJSON_CreateObject();
	if (view.power_known)
		cJSON_AddNumberToObject(object, "channel_power_dbfs", view.power_dbfs);
	else
		cJSON_AddNullToObject(object, "channel_power_dbfs");
	if (view.swing_known)
		cJSON_AddNumberToObject(object, "swing_hz", view.swing_hz);
	else
		cJSON_AddNullToObject(object, "swing_hz");
	if (view.offset_known) {
		cJSON_AddNumberToObject(object, "frequency_offset_hz", round(view.offset_hz * 10.0) / 10.0);
		cJSON_AddNumberToObject(object, "offset_seconds", round(view.offset_seconds * 10.0) / 10.0);
	} else {
		cJSON_AddNullToObject(object, "frequency_offset_hz");
		cJSON_AddNullToObject(object, "offset_seconds");
	}
	pthread_mutex_unlock(&view_lock);
	return object;
}
