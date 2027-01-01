/*
 * Fake hardware layer for the build host
 * Imitates a board booted with the static design named in the DFX manifest and no module loaded;
 * a loaded spectrum-v1 produces a synthetic spectrum, fm-v1 a 1 kHz tone at full modulation with its
 * marks and readouts over a small fake band, any other module behaves as null-v1
 * The static spectrum is always present and produces the same synthetic spectrum
 * The capture path fills its ring in real time with the counting pattern of the board's loopback test
 * Faults can be injected through the environment
 */
#include "hw.h"

#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "manifest.h"

#define EXTENSION_BASE 0x100u
#define EXTENSION_WORDS 64u
#define NULL_V1_FRAME_PERIOD_US 0x104u
#define NULL_V1_PAYLOAD_WORDS 0x108u
#define SPECTRUM_V1_MODULE_ID 3u
#define SPECTRUM_V1_FFT_LOG2 0x104u
#define SPECTRUM_V1_AVG_LOG2 0x108u
#define SPECTRUM_V1_ROW_PERIOD_US 0x10Cu
#define SPECTRUM_V1_AVG_COUNT 0x118u
#define FRAME_HEADER_BYTES 32u
#define FM_V1_MODULE_ID 4u
#define FM_DECIMATION 0x104u
#define FM_TUNE_STEP 0x108u
#define FM_WIDTH 0x10Cu
#define FM_DEEMPH_ALPHA 0x110u
#define FM_FRAME_SAMPLES 0x114u
#define FM_CHANNEL_POWER 0x118u
#define FM_FREQ_TOTAL_LO 0x11Cu
#define FM_FREQ_TOTAL_HI 0x120u
#define FM_MEASUREMENTS 0x124u
#define FM_SQUELCH_THRESHOLD 0x128u
#define FM_SQUELCH_HYSTERESIS 0x12Cu
#define FM_SETTLING_HOLD 0x130u
#define FM_SWING_PEAK 0x134u
#define MANUAL_GAIN_MODE "manual"
// set to a bandwidth in Hz to make the fake driver refuse that one value, for the restore path
#define REJECT_BANDWIDTH_VARIABLE "PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ"
// a comma-separated list of <fault>:<n>: the nth call of that kind since the service started fails
// faults: remove, load, stuck_load, slow_load, hang_load, identity, self_test, quiesce, start, spectrum_test,
// capture_alloc (a ring the pool cannot supply), and per capture block the DMA starts: capture_gap
// (no block for a while before it) and capture_memory (memory too slow in its middle)
#define FAULTS_VARIABLE "PLUTOSKY_FAKE_FAULTS"
// bytes per capture block the fake allocates in place of the size asked for, so a test fills its ring quickly
#define CAPTURE_BLOCK_BYTES_VARIABLE "PLUTOSKY_FAKE_CAPTURE_BLOCK_BYTES"
// milliseconds a module load takes
#define LOAD_MS_VARIABLE "PLUTOSKY_FAKE_LOAD_MS"
// a 40-digit commit the fake reports as its booted static design, in place of the manifest's
#define STATIC_COMMIT_VARIABLE "PLUTOSKY_FAKE_STATIC_COMMIT"
#define LOAD_MS_DEFAULT 60
#define SLOW_LOAD_MS 6500
// past the time after which the service calls a switch stuck, but not for good, so a test can stop it cleanly
#define HANG_LOAD_MS 24000
#define FAULT_MAX 8
#define WRONG_BUILD_ID 0xBAD0BAD0u

struct fault {
	char name[16];
	unsigned occurrence, calls;
};

static struct manifest manifest;

static struct {
	struct fault faults[FAULT_MAX];
	int fault_count;
	unsigned load_ms;
	// the module in the partition: NULL until a load, and after a failed one
	const struct manifest_module *module;
	bool released, wrong_identity, stuck;
	struct hw_static_id static_id;
	struct hw_radio radio;
	uint32_t extension[EXTENSION_WORDS];
	int64_t rejected_bandwidth_hz;
	bool running;
	unsigned frame_bytes;
	uint64_t period_ns, started_ns, next_frame_ns;
	uint32_t sequence;
	// avg_count: the FFTs per row in use
	unsigned fft_log2, avg_count;
	uint32_t noise_state;
	uint64_t frames_out, frames_dropped, samples_at_stop;
	uint8_t frame[HW_FRAME_BYTES_MAX];
} fake;

#define SPECTRUM_FFT_LOG2_MAX 12u

// the static spectrum: its own stream state, apart from the module in the partition
static struct {
	bool running;
	unsigned frame_bytes;
	uint64_t period_ns, started_ns, next_frame_ns;
	uint32_t sequence;
	unsigned fft_log2, avg_count;
	uint64_t frames_out, frames_dropped, samples_at_stop;
	uint8_t frame[32 + (4u << SPECTRUM_FFT_LOG2_MAX)];
} static_spectrum;

#define FRAME_MAGIC 0x594B5350u
#define PAYLOAD_FORMAT_TEST_U64 1u
#define PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 5u
#define PAYLOAD_FORMAT_AUDIO_S32 6u
#define SPECTRUM_ABI_MINOR 1u
#define FM_ABI_MINOR 2u
#define SPECTRUM_AVG_LOG2_MAX 13u
#define SPECTRUM_AVG_COUNT_MAX 65535u
#define PAYLOAD_WORDS_MAX 8188u
// frames the fake lets pile up before it skips them, as the module does when its output is not taken
#define FRAMES_BEHIND_MAX 2u

// spectrum values: 256 per factor of two in power, so 256 is 3.01 dB
#define SPEC_FULL_SCALE 11263
#define SPEC_VALUE_MAX 12799
#define SPEC_STEPS_PER_DB 85.04
// noise floor per bin at N = 1024, -80 dBFS; it moves 256 per doubling of N
#define SPEC_FLOOR_AT_1024 4460
// spread of one unaveraged power value, 4.34 dB
#define SPEC_NOISE_SPREAD 369
// spread of the sum of four random bytes
#define SPEC_NOISE_UNIT 148
// tone at a quarter of full scale in bin N/8; a Hann window puts half its amplitude in each neighbor
#define SPEC_TONE_VALUE (SPEC_FULL_SCALE - 1024)
#define SPEC_TONE_NEIGHBOR_VALUE (SPEC_TONE_VALUE - 512)
// hump at -40 dBFS, 30 dB down at N/64 bins from its center, which moves between -5/16 and -3/16 of the sample rate
#define SPEC_HUMP_VALUE (SPEC_FULL_SCALE - (int)(40 * SPEC_STEPS_PER_DB))
#define SPEC_HUMP_SLOPE (30 * SPEC_STEPS_PER_DB)
#define SPEC_HUMP_PERIOD_NS 20000000000ull
// burst at -30 dBFS in bin 3N/8, present in one block of each row, so only the peak shows its full level
#define SPEC_BURST_VALUE (SPEC_FULL_SCALE - (int)(30 * SPEC_STEPS_PER_DB))
// module clock cycle, for the time one FFT block takes
#define SPEC_CLOCK_NS 10u
#define SPEC_DRAIN_CYCLES 21u
// cycles the engine spends sending a row after its last block, beyond the N it needs
#define SPEC_EMIT_EXTRA_CYCLES 3u

// fm-v1: audio at 48 kHz, readout windows of 8192 samples at 240 kHz, 10 R input samples per audio sample
#define FM_AUDIO_RATE 48000u
#define FM_AUDIO_PER_DECIMATION 10u
#define FM_WINDOW_SAMPLES 8192
#define FM_HZ_PER_COUNT (240000.0 / 65536.0)
#define FM_FULL_SCALE_POWER 11264.0
#define FM_DB_PER_POWER_STEP 0.011758984205624
// SETTLING marks: after RUN, after a TUNE_STEP write (5 ms held, 4 ms settling) and after a hold ends
#define FM_START_MARK 192u
#define FM_RETUNE_MARK 432u
#define FM_HOLD_TAIL 192u
#define FM_SAMPLE_SQUELCHED 1u
#define FM_SAMPLE_SETTLING 2u
#define FM_SWING_EMPTY 0x7FFF8000u
// a 1 kHz tone at full modulation, 75 kHz: 20480 counts of 2^16, 48 samples a cycle
#define FM_TONE_PEAK 20480.0
#define FM_TONE_PERIOD 48u
#define FM_MARK_SPANS 16
// a radio write disturbs the audio at full scale for 1 ms, as a gain step does on the board
#define FM_BURST_SAMPLES 48u
#define FM_BURST_LEVEL 0x7FFFFF00u
// the fake band: a station's channel reaches 100 kHz either side, the radio's own bump 150 kHz from its center
#define FM_CHANNEL_HALF_WIDTH_HZ 100000LL
#define FM_BUMP_HALF_WIDTH_HZ 150000LL
#define FM_BUMP_DBFS -52.0
#define FM_QUIET_HZ 97400000LL
#define FM_QUIET_DBFS -90.0
#define FM_CRYSTAL_ERROR_HZ 250.0
// swing of noise, where no station is tuned
#define FM_NOISE_SWING 19000

static const struct {
	int64_t hz;
	double dbfs;
} fm_stations[] = {{99900000LL, -20.0}, {95100000LL, -48.0}, {101100000LL, -35.0}};

// the board's loopback count: twice the prime 2^19 - 1, I in the low 12 bits and Q in the next 12
#define CAPTURE_PATTERN_PERIOD 1048574u
#define CAPTURE_SAMPLE_MASK 0xFFFu
// samples an injected capture fault refuses
#define CAPTURE_FAULT_SAMPLES 4096u

// the capture path: blocks move from queued to filling to done, and back to queued when released
static struct {
	pthread_mutex_t lock;
	bool open, running;
	unsigned block_count;
	uint32_t block_bytes;
	int16_t *blocks[HW_CAPTURE_BLOCKS_MAX];
	uint32_t bytes_used[HW_CAPTURE_BLOCKS_MAX];
	unsigned queued[HW_CAPTURE_BLOCKS_MAX], queued_first, queued_count;
	unsigned done[HW_CAPTURE_BLOCKS_MAX], done_first, done_count;
	// the block being filled, or -1, and the samples in it
	int filling;
	uint64_t filled;
	int64_t sample_rate_sps;
	uint64_t started_ns, offered;
	// samples an injected fault still refuses, whether memory is the cause, and a memory fault due in this block
	uint64_t refusing;
	bool refusing_memory, memory_fault_due;
	struct hw_capture_counters window;
} capture = {.lock = PTHREAD_MUTEX_INITIALIZER, .filling = -1};

// how far the peak of noise stands above its average: 256 log2 of the harmonic number of the block count
// indexed by log2 of the FFTs per row, rounded down
static const int spec_peak_offset[17] = {0, 150, 271, 369, 450, 517, 575, 625, 669, 709, 745, 777, 807, 835, 861, 885,
					 908};

static uint64_t now_ns(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint64_t)now.tv_sec * 1000000000u + (uint64_t)now.tv_nsec;
}

static void put_le(uint8_t *bytes, uint64_t value, int count)
{
	for (int i = 0; i < count; i++)
		bytes[i] = (uint8_t)(value >> (8 * i));
}

static uint64_t samples_since(uint64_t start_ns, uint64_t end_ns)
{
	return (end_ns - start_ns) / 1000u * (uint64_t)fake.radio.sample_rate_sps / 1000000u;
}

static uint32_t *extension(uint32_t offset)
{
	return &fake.extension[(offset - EXTENSION_BASE) / 4];
}

static bool is_spectrum(void)
{
	return fake.module && fake.module->module_id == SPECTRUM_V1_MODULE_ID;
}

static bool is_fm(void)
{
	return fake.module && fake.module->module_id == FM_V1_MODULE_ID;
}

// fm-v1's state while its stream runs
static struct {
	// audio sample spans marked SETTLING; end is UINT64_MAX while a hold lasts
	struct {
		uint64_t start, end;
	} marks[FM_MARK_SPANS];
	int mark_count;
	// audio sample where each of the last radio writes fell
	uint64_t bursts[FM_MARK_SPANS];
	unsigned burst_count;
	bool hold, squelch_open;
	// FREQ_TOTAL up to the end of window windows_counted, and the carrier's offset in counts since then
	int64_t total;
	uint64_t windows_counted;
	double offset_counts;
	int32_t tone[FM_TONE_PERIOD];
} fm_fake;

static void reset_extension(void)
{
	memset(fake.extension, 0, sizeof(fake.extension));
	if (is_fm()) {
		*extension(FM_DECIMATION) = 64;
		*extension(FM_DEEMPH_ALPHA) = 3542;
		*extension(FM_FRAME_SAMPLES) = 1920;
		*extension(FM_SQUELCH_HYSTERESIS) = 255;
		*extension(FM_SWING_PEAK) = FM_SWING_EMPTY;
	} else if (is_spectrum()) {
		*extension(SPECTRUM_V1_FFT_LOG2) = 10;
		*extension(SPECTRUM_V1_AVG_LOG2) = 4;
		*extension(SPECTRUM_V1_ROW_PERIOD_US) = 100000;
	} else {
		*extension(NULL_V1_FRAME_PERIOD_US) = 100000;
		*extension(NULL_V1_PAYLOAD_WORDS) = 508;
	}
}

/* The loaded module's FRAME_BYTES register, from its extension registers as written */
static unsigned module_frame_bytes(void)
{
	if (is_fm())
		return FRAME_HEADER_BYTES + 4 * (*extension(FM_FRAME_SAMPLES) & 0xFFF);
	if (is_spectrum())
		return FRAME_HEADER_BYTES + (4u << (*extension(SPECTRUM_V1_FFT_LOG2) & 0xF));
	return FRAME_HEADER_BYTES + 8 * (*extension(NULL_V1_PAYLOAD_WORDS) & 0xFFFF);
}

static uint64_t fm_audio_index(uint64_t at_ns)
{
	return (at_ns - fake.started_ns) * 6u / 125000u;
}

/* Readout windows ended since RUN: 240000 / 8192 a second */
static uint64_t fm_windows(uint64_t at_ns)
{
	return (at_ns - fake.started_ns) * 15u / 512000000u;
}

static int64_t fm_tuned_hz(void)
{
	return fake.radio.center_frequency_hz +
	       llround((double)(int32_t)*extension(FM_TUNE_STEP) * (double)fake.radio.sample_rate_sps / 4294967296.0);
}

/* The fake band's power in the channel tuned: a station, the radio's bump near its center, or a floor per spot */
static double fm_band_dbfs(int64_t tuned_hz)
{
	int64_t spot = (tuned_hz + 50000) / 100000;

	for (size_t i = 0; i < sizeof(fm_stations) / sizeof(fm_stations[0]); i++)
		if (llabs(tuned_hz - fm_stations[i].hz) <= FM_CHANNEL_HALF_WIDTH_HZ)
			return fm_stations[i].dbfs;
	if (llabs(tuned_hz - fake.radio.center_frequency_hz) < FM_BUMP_HALF_WIDTH_HZ)
		return FM_BUMP_DBFS;
	if (spot * 100000 == FM_QUIET_HZ)
		return FM_QUIET_DBFS;
	return -70.0 - (double)(spot * 37 % 11);
}

static uint32_t fm_channel_power(void)
{
	unsigned decimation = *extension(FM_DECIMATION);
	uint64_t gain = (uint64_t)decimation * decimation * decimation * decimation * decimation;
	int shift = 0;
	double value;

	while ((UINT64_C(1) << shift) < gain)
		shift++;
	value = FM_FULL_SCALE_POWER + 512.0 * (log2((double)gain) - shift) + fm_band_dbfs(fm_tuned_hz()) / FM_DB_PER_POWER_STEP;
	return value < 1 ? 1 : (uint32_t)lround(value);
}

/* Offset of the station's carrier from the tuned frequency, in counts per 240 kHz sample; 0 with no station */
static double fm_offset_counts(void)
{
	int64_t tuned = fm_tuned_hz();

	for (size_t i = 0; i < sizeof(fm_stations) / sizeof(fm_stations[0]); i++)
		if (llabs(tuned - fm_stations[i].hz) <= FM_CHANNEL_HALF_WIDTH_HZ)
			return ((double)(fm_stations[i].hz - tuned) + FM_CRYSTAL_ERROR_HZ) / FM_HZ_PER_COUNT;
	return 0.0;
}

/* Bring FREQ_TOTAL up to the last window ended, at the offset tuned since the one before */
static void fm_advance_total(uint64_t at_ns)
{
	uint64_t windows = fm_windows(at_ns);

	fm_fake.total += llround((double)(windows - fm_fake.windows_counted) * FM_WINDOW_SAMPLES * fm_fake.offset_counts);
	fm_fake.windows_counted = windows;
}

static void fm_add_mark(uint64_t start, uint64_t end)
{
	if (fm_fake.mark_count == FM_MARK_SPANS) {
		memmove(fm_fake.marks, fm_fake.marks + 1, sizeof(fm_fake.marks[0]) * (FM_MARK_SPANS - 1));
		fm_fake.mark_count--;
	}
	fm_fake.marks[fm_fake.mark_count].start = start;
	fm_fake.marks[fm_fake.mark_count++].end = end;
}

static bool fm_settling(uint64_t index)
{
	if (index < FM_START_MARK)
		return true;
	for (int i = 0; i < fm_fake.mark_count; i++)
		if (index >= fm_fake.marks[i].start && index < fm_fake.marks[i].end)
			return true;
	return false;
}

static void fm_radio_written(void)
{
	if (is_fm() && fake.running)
		fm_fake.bursts[fm_fake.burst_count++ % FM_MARK_SPANS] = fm_audio_index(now_ns());
}

static bool fm_in_burst(uint64_t index)
{
	for (unsigned i = 0; i < fm_fake.burst_count && i < FM_MARK_SPANS; i++)
		if (index >= fm_fake.bursts[i] && index < fm_fake.bursts[i] + FM_BURST_SAMPLES)
			return true;
	return false;
}

static void fm_start(void)
{
	memset(&fm_fake, 0, sizeof(fm_fake));
	fm_fake.offset_counts = fm_offset_counts();
	for (unsigned i = 0; i < FM_TONE_PERIOD; i++)
		fm_fake.tone[i] = (int32_t)((uint32_t)(int32_t)lround(FM_TONE_PEAK * 65536.0 * sin(2 * M_PI * i / FM_TONE_PERIOD)) &
					    ~0xFFu);
}

/* A register write while fm-v1 runs: a retune marks SETTLING and moves the carrier; the hold marks while it lasts */
static void fm_write(uint32_t offset, uint32_t value)
{
	uint64_t now = now_ns(), index = fm_audio_index(now);

	if (offset == FM_TUNE_STEP) {
		fm_advance_total(now);
		*extension(FM_TUNE_STEP) = value;
		fm_fake.offset_counts = fm_offset_counts();
		if (!fm_fake.hold)
			fm_add_mark(index, index + FM_RETUNE_MARK);
	} else if (offset == FM_SETTLING_HOLD) {
		if ((value & 1) && !fm_fake.hold)
			fm_add_mark(index, UINT64_MAX);
		else if (!(value & 1) && fm_fake.hold && fm_fake.mark_count)
			fm_fake.marks[fm_fake.mark_count - 1].end = index + FM_HOLD_TAIL;
		fm_fake.hold = value & 1;
	}
}

/* The readout registers, as the module would show them now */
static bool fm_read(uint32_t offset, uint32_t *value)
{
	uint64_t now = now_ns(), windows = fm_windows(now);

	switch (offset) {
	case FM_MEASUREMENTS:
		*value = (uint32_t)windows;
		return true;
	case FM_CHANNEL_POWER:
		*value = windows ? fm_channel_power() : 0;
		return true;
	case FM_FREQ_TOTAL_LO:
	case FM_FREQ_TOTAL_HI:
		fm_advance_total(now);
		*value = (uint32_t)((uint64_t)fm_fake.total >> (offset == FM_FREQ_TOTAL_HI ? 32 : 0));
		return true;
	case FM_SWING_PEAK: {
		int centre = (int)lround(fm_fake.offset_counts);
		int swing = fm_offset_counts() == 0.0 ? FM_NOISE_SWING : (int)FM_TONE_PEAK;
		int highest = centre + swing > 32767 ? 32767 : centre + swing;
		int lowest = centre - swing < -32768 ? -32768 : centre - swing;

		*value = windows ? (uint32_t)(uint16_t)lowest << 16 | (uint16_t)highest : FM_SWING_EMPTY;
		return true;
	}
	default:
		return false;
	}
}

/* Fill one AUDIO_S32 payload of frame number sequence, with its SETTLING and SQUELCHED bits */
static void fill_audio(uint8_t *payload, uint32_t sequence, unsigned samples)
{
	uint64_t first = (uint64_t)sequence * samples;
	uint32_t threshold = *extension(FM_SQUELCH_THRESHOLD), power = fm_channel_power();
	uint32_t hysteresis = *extension(FM_SQUELCH_HYSTERESIS);

	if (threshold == 0 || power >= threshold)
		fm_fake.squelch_open = true;
	else if ((int64_t)power < (int64_t)threshold - hysteresis)
		fm_fake.squelch_open = false;
	for (unsigned k = 0; k < samples; k++) {
		uint64_t index = first + k;
		uint32_t word = fm_in_burst(index) ? FM_BURST_LEVEL : (uint32_t)fm_fake.tone[index % FM_TONE_PERIOD];

		if (fm_settling(index))
			word |= FM_SAMPLE_SETTLING;
		if (!fm_fake.squelch_open)
			word |= FM_SAMPLE_SQUELCHED;
		put_le(payload + 4 * k, word, 4);
	}
}

/* A random value with zero mean and a spread of SPEC_NOISE_UNIT, close to normal */
static int noise(void)
{
	uint32_t state = fake.noise_state;

	state ^= state << 13;
	state ^= state >> 17;
	state ^= state << 5;
	fake.noise_state = state;
	return (int)((state & 0xFF) + (state >> 8 & 0xFF) + (state >> 16 & 0xFF) + (state >> 24)) - 510;
}

static void put_spectrum_value(uint8_t *at, int value)
{
	put_le(at, (uint64_t)(value < 0 ? 0 : value > SPEC_VALUE_MAX ? SPEC_VALUE_MAX : value), 2);
}

/* log2 of a count rounded down */
static unsigned floor_log2(unsigned count)
{
	unsigned k = 0;

	while (count >> (k + 1))
		k++;
	return k;
}

/*
 * Fill one SPEC_AVG_PEAK_U16 row, N average values then N peak values: a noise floor, a fixed tone above the
 * center, a slowly moving hump below it and a burst that only the peak shows at its full level
 */
static void fill_spectrum(uint8_t *payload, uint64_t frame_ns, unsigned fft_log2, unsigned avg_count)
{
	int size = 1 << fft_log2;
	int floor = SPEC_FLOOR_AT_1024 - 256 * ((int)fft_log2 - 10);
	unsigned avg_log2 = floor_log2(avg_count);
	// 256 x log2 of the count, the fraction taken as linear: close enough for a stand-in
	int count_steps = (int)(256 * avg_log2 + 256 * (avg_count - (1u << avg_log2)) / (1u << avg_log2));
	double spread = (double)(SPEC_NOISE_SPREAD >> (avg_log2 / 2)) * (avg_log2 % 2 ? 0.7071 : 1.0);
	double peak_spread = avg_log2 == 0 ? spread : SPEC_NOISE_SPREAD / 3.0;
	double phase = (double)(frame_ns % SPEC_HUMP_PERIOD_NS) / (double)SPEC_HUMP_PERIOD_NS;
	double swing = phase < 0.5 ? 4 * phase - 1 : 3 - 4 * phase;
	double hump_center = (-0.25 + 0.0625 * swing) * size, hump_width = size / 64.0;

	for (int bin = 0; bin < size; bin++) {
		double offset = ((bin < size / 2 ? bin : bin - size) - hump_center) / hump_width;
		int average = floor + (int)(noise() * spread / SPEC_NOISE_UNIT);
		int peak = floor + spec_peak_offset[avg_log2] + (int)(noise() * peak_spread / SPEC_NOISE_UNIT);
		int hump = SPEC_HUMP_VALUE - (int)(SPEC_HUMP_SLOPE * offset * offset);
		int burst = SPEC_BURST_VALUE - count_steps;

		if (hump > average)
			average = hump;
		if (hump > peak)
			peak = hump;
		if (bin == size / 8) {
			average = peak = SPEC_TONE_VALUE;
		} else if (bin == size / 8 - 1 || bin == size / 8 + 1) {
			if (average < SPEC_TONE_NEIGHBOR_VALUE)
				average = SPEC_TONE_NEIGHBOR_VALUE;
			if (peak < SPEC_TONE_NEIGHBOR_VALUE)
				peak = SPEC_TONE_NEIGHBOR_VALUE;
		} else if (bin == 3 * size / 8) {
			if (burst > average)
				average = burst;
			peak = SPEC_BURST_VALUE;
		}
		// the largest power of a row is never below its mean
		if (peak < average)
			peak = average;
		put_spectrum_value(payload + 2 * bin, average);
		put_spectrum_value(payload + 2 * (size + bin), peak);
	}
}

/* Count one call of the named kind; true when it is the call a configured fault picks */
static bool fault(const char *name)
{
	bool hit = false;

	for (int i = 0; i < fake.fault_count; i++) {
		if (strcmp(fake.faults[i].name, name) == 0 && ++fake.faults[i].calls == fake.faults[i].occurrence)
			hit = true;
	}
	return hit;
}

static void parse_faults(const char *list)
{
	while (list && *list && fake.fault_count < FAULT_MAX) {
		struct fault *entry = &fake.faults[fake.fault_count];

		if (sscanf(list, "%15[a-z_]:%u", entry->name, &entry->occurrence) == 2)
			fake.fault_count++;
		list = strchr(list, ',');
		if (list)
			list++;
	}
}

static void sleep_ms(unsigned ms)
{
	struct timespec duration = {.tv_sec = ms / 1000, .tv_nsec = (long)(ms % 1000) * 1000000L};

	nanosleep(&duration, NULL);
}

static const char *const gain_modes[] = {"manual", "fast_attack", "slow_attack", "hybrid"};

/* Gain range of the band a frequency falls in, as the AD936x driver's three gain tables give it */
static struct hw_range gain_range(int64_t frequency_hz)
{
	if (frequency_hz <= 1300000000LL)
		return (struct hw_range){-1, 73};
	if (frequency_hz <= 4000000000LL)
		return (struct hw_range){-3, 71};
	return (struct hw_range){-10, 62};
}

static int clamp(int64_t value, struct hw_range range)
{
	return (int)(value < range.min ? range.min : value > range.max ? range.max : value);
}

const char *hw_backend_name(void)
{
	return "mock";
}

int hw_open(const struct hw_options *options)
{
	char error[128];

	// the board needs no manifest to open, so neither does the fake
	if (manifest_load(options->dfx_manifest_path, &manifest, error, sizeof(error)) != 0)
		fprintf(stderr, "fake hardware: %s\n", error);
	memset(&fake, 0, sizeof(fake));
	memset(&static_spectrum, 0, sizeof(static_spectrum));
	snprintf(fake.static_id.commit, sizeof(fake.static_id.commit), "%s", manifest.static_commit);
	if (getenv(STATIC_COMMIT_VARIABLE))
		snprintf(fake.static_id.commit, sizeof(fake.static_id.commit), "%s", getenv(STATIC_COMMIT_VARIABLE));
	fake.static_id.clean = manifest.static_clean;
	fake.static_id.commit_time = manifest.static_commit_time;

	fake.radio.center_frequency_hz = 98000000LL;
	fake.radio.sample_rate_sps = 30720000;
	fake.radio.rf_bandwidth_hz = 22000000;
	snprintf(fake.radio.gain_mode, sizeof(fake.radio.gain_mode), "slow_attack");
	fake.radio.gain_db = 71;
	snprintf(fake.radio.rf_port, sizeof(fake.radio.rf_port), "A_BALANCED");

	if (getenv(REJECT_BANDWIDTH_VARIABLE))
		fake.rejected_bandwidth_hz = strtoll(getenv(REJECT_BANDWIDTH_VARIABLE), NULL, 10);
	fake.noise_state = 0x2545F491u;
	parse_faults(getenv(FAULTS_VARIABLE));
	fake.load_ms = getenv(LOAD_MS_VARIABLE) ? (unsigned)strtoul(getenv(LOAD_MS_VARIABLE), NULL, 10) : LOAD_MS_DEFAULT;

	reset_extension();
	return 0;
}

void hw_close(void)
{
	hw_capture_close_ring();
}

int hw_read_kernel_release(char *text, unsigned size)
{
	snprintf(text, size, "mock");
	return 0;
}

int hw_read_static_id(struct hw_static_id *id)
{
	*id = fake.static_id;
	return 0;
}

int hw_read_module_id(struct hw_module_id *id)
{
	unsigned major = 0, minor = 0, patch = 0;

	if (!fake.module || !fake.released)
		return -ENODEV;
	memset(id, 0, sizeof(*id));
	id->module_id = fake.module->module_id;
	sscanf(fake.module->version, "%u.%u.%u", &major, &minor, &patch);
	id->version_major = major;
	id->version_minor = minor;
	id->version_patch = patch;
	sscanf(fake.module->rm_abi, "%u.%u", &id->abi_major, &id->abi_minor);
	id->build_id = fake.wrong_identity ? WRONG_BUILD_ID : (uint32_t)strtoul(fake.module->build_id, NULL, 16);
	id->frame_bytes = module_frame_bytes();
	return 0;
}

int hw_read_fpga_manager(struct hw_fpga_manager *manager)
{
	snprintf(manager->state, sizeof(manager->state), "operating");
	manager->flags = 0;
	return 0;
}

int hw_read_radio(struct hw_radio *radio)
{
	*radio = fake.radio;
	return 0;
}

int hw_read_radio_limits(struct hw_radio_limits *limits)
{
	memset(limits, 0, sizeof(*limits));
	limits->center_frequency_hz = (struct hw_range){70000000, 6000000000LL};
	limits->sample_rate_sps = (struct hw_range){2083333, 61440000};
	limits->rf_bandwidth_hz = (struct hw_range){200000, 56000000};
	limits->gain_db = gain_range(fake.radio.center_frequency_hz);
	limits->gain_step_db = 1;
	limits->gain_mode_count = 4;
	for (int i = 0; i < 4; i++)
		snprintf(limits->gain_modes[i], HW_TEXT_MAX, "%s", gain_modes[i]);
	limits->rf_port_count = 1;
	snprintf(limits->rf_ports[0], HW_TEXT_MAX, "A_BALANCED");
	return 0;
}

int hw_write_radio_center_frequency(int64_t hz)
{
	// the driver reports the frequency its synthesizer reached, imitated here by dropping the odd hertz
	fake.radio.center_frequency_hz = hz & ~1LL;
	fake.radio.gain_db = clamp(fake.radio.gain_db, gain_range(fake.radio.center_frequency_hz));
	fm_radio_written();
	return 0;
}

int hw_write_radio_sample_rate(int64_t sps)
{
	fake.radio.sample_rate_sps = sps;
	return 0;
}

int hw_write_radio_rf_bandwidth(int64_t hz)
{
	if (fake.rejected_bandwidth_hz && hz == fake.rejected_bandwidth_hz)
		return -EIO;
	fake.radio.rf_bandwidth_hz = hz;
	fm_radio_written();
	return 0;
}

int hw_write_radio_gain_mode(const char *mode)
{
	for (int i = 0; i < 4; i++) {
		if (strcmp(mode, gain_modes[i]) == 0) {
			snprintf(fake.radio.gain_mode, sizeof(fake.radio.gain_mode), "%s", mode);
			fm_radio_written();
			return 0;
		}
	}
	return -EINVAL;
}

int hw_write_radio_gain(int db)
{
	struct hw_range range = gain_range(fake.radio.center_frequency_hz);

	if (strcmp(fake.radio.gain_mode, MANUAL_GAIN_MODE) != 0)
		return -EOPNOTSUPP;
	if (db > range.max)
		return -EINVAL;
	fake.radio.gain_db = clamp(db, range);
	fm_radio_written();
	return 0;
}

int hw_read_counters(struct hw_counters *counters)
{
	memset(counters, 0, sizeof(*counters));
	if (!fake.module || !fake.released)
		return 0;
	counters->input_samples = fake.running ? samples_since(fake.started_ns, now_ns()) : fake.samples_at_stop;
	counters->output_frames = fake.frames_out;
	counters->dropped_frames = fake.frames_dropped;
	return 0;
}

int hw_read_module_extension(uint32_t offset, uint32_t *value)
{
	if (!fake.module || !fake.released)
		return -ENODEV;
	if (offset < EXTENSION_BASE || offset % 4 != 0 || (offset - EXTENSION_BASE) / 4 >= EXTENSION_WORDS)
		return -EINVAL;
	if (is_fm() && fake.running && fm_read(offset, value))
		return 0;
	*value = fake.extension[(offset - EXTENSION_BASE) / 4];
	return 0;
}

int hw_write_module_extension(uint32_t offset, uint32_t value)
{
	if (!fake.module || !fake.released)
		return -ENODEV;
	if (offset < EXTENSION_BASE || offset % 4 != 0 || (offset - EXTENSION_BASE) / 4 >= EXTENSION_WORDS)
		return -EINVAL;
	if (is_fm() && fake.running)
		fm_write(offset, value);
	fake.extension[(offset - EXTENSION_BASE) / 4] = value;
	return 0;
}

/* FFTs per row for these register values, as the module takes them, or 0 when it refuses them */
static unsigned spectrum_count(uint32_t avg_log2, uint32_t avg_count)
{
	if (avg_log2 > SPECTRUM_AVG_LOG2_MAX || avg_count > SPECTRUM_AVG_COUNT_MAX)
		return 0;
	return avg_count ? avg_count : 1u << avg_log2;
}

/* Row period of a spectrum with these values, or 0 when the spectrum refuses them */
static uint64_t spectrum_period_ns(unsigned fft_log2, unsigned avg_count, uint32_t period_us)
{
	uint64_t size, block_ns, work_ns, period_ns;

	if (fft_log2 < 8 || fft_log2 > SPECTRUM_FFT_LOG2_MAX || avg_count == 0 || period_us < 1000)
		return 0;
	// one block collects while the one before it is transformed: log2(N) stages of N/2 cycles and N of power,
	// each pass followed by a drain of SPEC_DRAIN_CYCLES; the row is sent after its last block
	size = 1u << fft_log2;
	block_ns = size * 1000000000u / (uint64_t)fake.radio.sample_rate_sps;
	if (block_ns < (1 + fft_log2 * (size / 2 + SPEC_DRAIN_CYCLES) + size + SPEC_DRAIN_CYCLES) * SPEC_CLOCK_NS)
		block_ns = (1 + fft_log2 * (size / 2 + SPEC_DRAIN_CYCLES) + size + SPEC_DRAIN_CYCLES) * SPEC_CLOCK_NS;
	work_ns = block_ns * avg_count + (size + SPEC_EMIT_EXTRA_CYCLES) * SPEC_CLOCK_NS;
	period_ns = (uint64_t)period_us * 1000u;
	return period_ns < work_ns ? work_ns : period_ns;
}

static void put_frame_header(uint8_t *frame, unsigned module_id, unsigned payload_format, uint32_t sequence,
			     uint64_t first_sample_index, unsigned payload_bytes)
{
	put_le(frame + 0, FRAME_MAGIC, 4);
	frame[4] = 1;
	frame[5] = payload_format == PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 ? SPECTRUM_ABI_MINOR
		   : payload_format == PAYLOAD_FORMAT_AUDIO_S32	  ? FM_ABI_MINOR
								  : 0;
	frame[6] = FRAME_HEADER_BYTES;
	frame[7] = 0;
	put_le(frame + 8, module_id, 2);
	put_le(frame + 10, payload_format, 2);
	put_le(frame + 12, sequence, 4);
	put_le(frame + 16, first_sample_index, 8);
	put_le(frame + 24, payload_bytes, 4);
	put_le(frame + 28, 0, 4);
}

int hw_stream_start(const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	uint32_t period_us, payload_words;

	if (fake.running)
		return -EBUSY;
	if (!fake.module)
		return -ENODEV;
	if (fault("start"))
		return -EINVAL;
	fake.released = true;
	reset_extension();
	for (int i = 0; i < setup->parameter_count; i++)
		hw_write_module_extension(setup->offsets[i], setup->values[i]);
	if (is_fm()) {
		uint32_t decimation = *extension(FM_DECIMATION), samples = *extension(FM_FRAME_SAMPLES);

		if (decimation < 5 || decimation > 128 || samples < 48 || samples > 2048 || samples % 4 || *extension(FM_WIDTH))
			return -EINVAL;
		fake.period_ns = (uint64_t)samples * 1000000000u / FM_AUDIO_RATE;
	} else if (is_spectrum()) {
		fake.fft_log2 = *extension(SPECTRUM_V1_FFT_LOG2) & 0xF;
		fake.avg_count = spectrum_count(*extension(SPECTRUM_V1_AVG_LOG2) & 0xF, *extension(SPECTRUM_V1_AVG_COUNT));
		fake.period_ns = spectrum_period_ns(fake.fft_log2, fake.avg_count, *extension(SPECTRUM_V1_ROW_PERIOD_US));
		if (fake.period_ns == 0)
			return -EINVAL;
	} else {
		period_us = *extension(NULL_V1_FRAME_PERIOD_US);
		payload_words = *extension(NULL_V1_PAYLOAD_WORDS) & 0xFFFF;
		if (period_us == 0 || payload_words == 0 || payload_words > PAYLOAD_WORDS_MAX)
			return -EINVAL;
		fake.period_ns = (uint64_t)period_us * 1000u;
	}

	fake.frame_bytes = module_frame_bytes();
	fake.started_ns = now_ns();
	fake.next_frame_ns = fake.started_ns;
	fake.sequence = 0;
	fake.frames_out = 0;
	fake.frames_dropped = 0;
	// an audio frame is sent once its last sample exists, so a mark written during it is in it
	if (is_fm()) {
		fm_start();
		fake.next_frame_ns += fake.period_ns;
	}
	fake.running = true;
	*frame_bytes = fake.frame_bytes;
	return 0;
}

int hw_stream_stop(void)
{
	bool was_running = fake.running;

	if (fake.running)
		fake.samples_at_stop = samples_since(fake.started_ns, now_ns());
	fake.running = false;
	return was_running && fault("quiesce") ? -ETIMEDOUT : 0;
}

int hw_module_remove(void)
{
	if (fake.stuck)
		return -ENOTRECOVERABLE;
	fake.released = false;
	if (fault("remove"))
		return -EIO;
	fake.module = NULL;
	return 0;
}

int hw_module_load(const char *partial_path, const char *overlay_path)
{
	const char *name = strrchr(partial_path, '/');

	name = name ? name + 1 : partial_path;
	if (fake.stuck)
		return -ENOTRECOVERABLE;
	if (access(partial_path, R_OK) != 0 || access(overlay_path, R_OK) != 0)
		return -ENOENT;
	fake.module = NULL;
	fake.released = false;
	sleep_ms(fault("hang_load") ? HANG_LOAD_MS : fault("slow_load") ? SLOW_LOAD_MS : fake.load_ms);
	if (fault("stuck_load")) {
		fake.stuck = true;
		return -ENOTRECOVERABLE;
	}
	if (fault("load"))
		return -EIO;
	if (fault("overlay"))
		return -ENODEV;
	for (int i = 0; i < manifest.module_count; i++) {
		const char *partial = strrchr(manifest.modules[i].partial, '/');

		if (strcmp(partial ? partial + 1 : manifest.modules[i].partial, name) == 0)
			fake.module = &manifest.modules[i];
	}
	if (!fake.module)
		return -EINVAL;
	fake.wrong_identity = fault("identity");
	reset_extension();
	return 0;
}

int hw_module_release(void)
{
	if (!fake.module)
		return -ENODEV;
	fake.released = true;
	return 0;
}

int hw_module_self_test(void)
{
	if (!fake.module || !fake.released)
		return -ENODEV;
	return fault("self_test") ? -EIO : 0;
}

void hw_log_reference(char *text, unsigned size)
{
	snprintf(text, size, "mock: no kernel log");
}

int hw_stream_next_frame(const uint8_t **frame)
{
	uint64_t now = now_ns(), behind;
	unsigned payload_bytes;

	if (!fake.running || now < fake.next_frame_ns)
		return 0;
	behind = (now - fake.next_frame_ns) / fake.period_ns;
	if (behind > FRAMES_BEHIND_MAX) {
		fake.frames_dropped += behind - FRAMES_BEHIND_MAX;
		fake.next_frame_ns += (behind - FRAMES_BEHIND_MAX) * fake.period_ns;
	}
	payload_bytes = fake.frame_bytes - FRAME_HEADER_BYTES;
	if (is_fm()) {
		uint64_t per_audio = FM_AUDIO_PER_DECIMATION * *extension(FM_DECIMATION);

		put_frame_header(fake.frame, fake.module->module_id, PAYLOAD_FORMAT_AUDIO_S32, fake.sequence,
				 (uint64_t)fake.sequence * (payload_bytes / 4) * per_audio + per_audio - 1, payload_bytes);
		fill_audio(fake.frame + FRAME_HEADER_BYTES, fake.sequence, payload_bytes / 4);
		fake.sequence++;
		fake.frames_out++;
		fake.next_frame_ns += fake.period_ns;
		*frame = fake.frame;
		return 1;
	}
	put_frame_header(fake.frame, fake.module->module_id, is_spectrum() ? PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 : PAYLOAD_FORMAT_TEST_U64,
			 fake.sequence, samples_since(fake.started_ns, fake.next_frame_ns), payload_bytes);
	if (is_spectrum()) {
		fill_spectrum(fake.frame + FRAME_HEADER_BYTES, fake.next_frame_ns, fake.fft_log2, fake.avg_count);
	} else {
		for (unsigned word = 0; word < payload_bytes / 8; word++)
			put_le(fake.frame + FRAME_HEADER_BYTES + 8 * word, (uint64_t)fake.sequence << 32 | word, 8);
	}
	fake.sequence++;
	fake.frames_out++;
	fake.next_frame_ns += fake.period_ns;
	*frame = fake.frame;
	return 1;
}

int hw_spectrum_prepare(struct hw_module_id *id)
{
	char digits[9];

	if (static_spectrum.running)
		return -EBUSY;
	memset(id, 0, sizeof(*id));
	id->module_id = SPECTRUM_V1_MODULE_ID;
	id->version_major = 1;
	id->version_minor = 2;
	id->abi_major = 1;
	id->abi_minor = SPECTRUM_ABI_MINOR;
	// the static spectrum's build ID is the first eight digits of the static design's commit
	snprintf(digits, sizeof(digits), "%.8s", fake.static_id.commit);
	id->build_id = (uint32_t)strtoul(digits, NULL, 16);
	id->frame_bytes = FRAME_HEADER_BYTES + (4u << 10);
	return fault("spectrum_test") ? -EIO : 0;
}

int hw_spectrum_start(const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	uint32_t fft_log2 = 10, avg_log2 = 4, avg_count = 0, period_us = 100000;
	unsigned count;

	if (static_spectrum.running)
		return -EBUSY;
	for (int i = 0; i < setup->parameter_count; i++) {
		if (setup->offsets[i] == SPECTRUM_V1_FFT_LOG2)
			fft_log2 = setup->values[i] & 0xF;
		else if (setup->offsets[i] == SPECTRUM_V1_AVG_LOG2)
			avg_log2 = setup->values[i] & 0xF;
		else if (setup->offsets[i] == SPECTRUM_V1_ROW_PERIOD_US)
			period_us = setup->values[i];
		else if (setup->offsets[i] == SPECTRUM_V1_AVG_COUNT)
			avg_count = setup->values[i];
	}
	count = spectrum_count(avg_log2, avg_count);
	static_spectrum.period_ns = spectrum_period_ns(fft_log2, count, period_us);
	if (static_spectrum.period_ns == 0)
		return -EINVAL;
	static_spectrum.fft_log2 = fft_log2;
	static_spectrum.avg_count = count;
	static_spectrum.frame_bytes = FRAME_HEADER_BYTES + (4u << fft_log2);
	static_spectrum.started_ns = now_ns();
	static_spectrum.next_frame_ns = static_spectrum.started_ns;
	static_spectrum.sequence = 0;
	static_spectrum.frames_out = 0;
	static_spectrum.frames_dropped = 0;
	static_spectrum.running = true;
	*frame_bytes = static_spectrum.frame_bytes;
	return 0;
}

int hw_spectrum_stop(void)
{
	if (static_spectrum.running)
		static_spectrum.samples_at_stop = samples_since(static_spectrum.started_ns, now_ns());
	static_spectrum.running = false;
	return 0;
}

int hw_spectrum_next_frame(const uint8_t **frame)
{
	uint64_t now = now_ns(), behind;

	if (!static_spectrum.running || now < static_spectrum.next_frame_ns)
		return 0;
	behind = (now - static_spectrum.next_frame_ns) / static_spectrum.period_ns;
	if (behind > FRAMES_BEHIND_MAX) {
		static_spectrum.frames_dropped += behind - FRAMES_BEHIND_MAX;
		static_spectrum.next_frame_ns += (behind - FRAMES_BEHIND_MAX) * static_spectrum.period_ns;
	}
	put_frame_header(static_spectrum.frame, SPECTRUM_V1_MODULE_ID, PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16, static_spectrum.sequence,
			 samples_since(static_spectrum.started_ns, static_spectrum.next_frame_ns),
			 static_spectrum.frame_bytes - FRAME_HEADER_BYTES);
	fill_spectrum(static_spectrum.frame + FRAME_HEADER_BYTES, static_spectrum.next_frame_ns, static_spectrum.fft_log2,
		      static_spectrum.avg_count);
	static_spectrum.sequence++;
	static_spectrum.frames_out++;
	static_spectrum.next_frame_ns += static_spectrum.period_ns;
	*frame = static_spectrum.frame;
	return 1;
}

int hw_spectrum_read_counters(struct hw_counters *counters)
{
	memset(counters, 0, sizeof(*counters));
	counters->input_samples = static_spectrum.running ? samples_since(static_spectrum.started_ns, now_ns())
							  : static_spectrum.samples_at_stop;
	counters->output_frames = static_spectrum.frames_out;
	counters->dropped_frames = static_spectrum.frames_dropped;
	counters->samples_used = (static_spectrum.frames_out * static_spectrum.avg_count) << static_spectrum.fft_log2;
	return 0;
}

bool hw_capture_available(void)
{
	return true;
}

int hw_capture_open_ring(unsigned block_count, uint32_t block_bytes, struct hw_capture_ring *ring)
{
	const char *override = getenv(CAPTURE_BLOCK_BYTES_VARIABLE);
	int result = 0;

	if (override)
		block_bytes = (uint32_t)strtoul(override, NULL, 10);
	block_bytes -= block_bytes % (2 * HW_CAPTURE_BYTES_PER_SAMPLE);
	if (block_count == 0 || block_count > HW_CAPTURE_BLOCKS_MAX || block_bytes == 0)
		return -EINVAL;
	pthread_mutex_lock(&capture.lock);
	if (capture.open) {
		result = -EBUSY;
	} else if (fault("capture_alloc")) {
		result = -ENOMEM;
	} else {
		capture.block_count = block_count;
		capture.block_bytes = block_bytes;
		for (unsigned i = 0; i < block_count && result == 0; i++) {
			capture.blocks[i] = malloc(block_bytes);
			if (!capture.blocks[i])
				result = -ENOMEM;
		}
		for (unsigned i = 0; i < block_count && result != 0; i++) {
			free(capture.blocks[i]);
			capture.blocks[i] = NULL;
		}
		capture.open = result == 0;
	}
	pthread_mutex_unlock(&capture.lock);
	if (result != 0)
		return result;
	memset(ring, 0, sizeof(*ring));
	ring->block_count = block_count;
	ring->block_bytes = block_bytes;
	for (unsigned i = 0; i < block_count; i++)
		ring->blocks[i] = (const uint8_t *)capture.blocks[i];
	return 0;
}

void hw_capture_close_ring(void)
{
	pthread_mutex_lock(&capture.lock);
	for (unsigned i = 0; i < HW_CAPTURE_BLOCKS_MAX; i++) {
		free(capture.blocks[i]);
		capture.blocks[i] = NULL;
	}
	capture.open = false;
	capture.running = false;
	pthread_mutex_unlock(&capture.lock);
}

static void capture_push(unsigned *queue, unsigned first, unsigned *count, unsigned block)
{
	queue[(first + *count) % HW_CAPTURE_BLOCKS_MAX] = block;
	(*count)++;
}

static unsigned capture_pop(unsigned *queue, unsigned *first, unsigned *count)
{
	unsigned block = queue[*first];

	*first = (*first + 1) % HW_CAPTURE_BLOCKS_MAX;
	(*count)--;
	return block;
}

/* Count samples the DMA could not take; before its first sample they are only the DMA waiting to begin */
static void capture_refuse(uint64_t samples, bool memory)
{
	capture.offered += samples;
	if (!capture.window.started)
		return;
	if (!capture.window.gap_seen) {
		capture.window.gap_seen = true;
		capture.window.gap_at = capture.window.accepted;
		capture.window.gap_memory = memory;
	}
	if (memory)
		capture.window.refused_memory += samples;
	else
		capture.window.refused_no_block += samples;
}

/* Write the count into the block being filled; the source counts every sample it offers, taken or not */
static void capture_write(uint64_t samples)
{
	int16_t *at = capture.blocks[capture.filling] + 2 * capture.filled;

	for (uint64_t i = 0; i < samples; i++) {
		uint32_t value = (uint32_t)((capture.offered + i) % CAPTURE_PATTERN_PERIOD);

		// the ADC's 12 bits arrive sign-extended to 16
		at[2 * i] = (int16_t)((int32_t)((value & CAPTURE_SAMPLE_MASK) << 20) >> 20);
		at[2 * i + 1] = (int16_t)((int32_t)((value >> 12 & CAPTURE_SAMPLE_MASK) << 20) >> 20);
	}
	capture.offered += samples;
	capture.filled += samples;
	capture.window.accepted += samples;
	capture.window.started = true;
}

/* Run the imitated DMA up to the present: fill queued blocks at the sample rate, refuse when it has none */
static void capture_advance(void)
{
	uint64_t block_samples = capture.block_bytes / HW_CAPTURE_BYTES_PER_SAMPLE;
	uint64_t target;

	if (!capture.running)
		return;
	target = (now_ns() - capture.started_ns) / 1000u * (uint64_t)capture.sample_rate_sps / 1000000u;
	while (capture.offered < target) {
		uint64_t samples = target - capture.offered;

		if (capture.refusing) {
			samples = samples < capture.refusing ? samples : capture.refusing;
			capture.refusing -= samples;
			capture_refuse(samples, capture.refusing_memory);
			continue;
		}
		if (capture.filling < 0) {
			if (capture.queued_count == 0) {
				capture_refuse(samples, false);
				break;
			}
			capture.filling = (int)capture_pop(capture.queued, &capture.queued_first, &capture.queued_count);
			capture.filled = 0;
			capture.memory_fault_due = fault("capture_memory");
			if (fault("capture_gap")) {
				capture.refusing = CAPTURE_FAULT_SAMPLES;
				capture.refusing_memory = false;
				continue;
			}
		}
		if (capture.memory_fault_due && capture.filled >= block_samples / 2) {
			capture.memory_fault_due = false;
			capture.refusing = CAPTURE_FAULT_SAMPLES;
			capture.refusing_memory = true;
			continue;
		}
		if (capture.memory_fault_due && samples > block_samples / 2 - capture.filled)
			samples = block_samples / 2 - capture.filled;
		if (samples > block_samples - capture.filled)
			samples = block_samples - capture.filled;
		capture_write(samples);
		if (capture.filled == block_samples) {
			capture.bytes_used[capture.filling] = capture.block_bytes;
			capture_push(capture.done, capture.done_first, &capture.done_count, (unsigned)capture.filling);
			capture.filling = -1;
		}
	}
}

int hw_capture_start(void)
{
	int result = 0;

	pthread_mutex_lock(&capture.lock);
	if (!capture.open) {
		result = -ENODEV;
	} else if (capture.running) {
		result = -EBUSY;
	} else {
		capture.queued_first = capture.queued_count = 0;
		capture.done_first = capture.done_count = 0;
		for (unsigned i = 0; i < capture.block_count; i++)
			capture_push(capture.queued, capture.queued_first, &capture.queued_count, i);
		capture.filling = -1;
		capture.filled = capture.offered = capture.refusing = 0;
		capture.memory_fault_due = false;
		memset(&capture.window, 0, sizeof(capture.window));
		capture.sample_rate_sps = fake.radio.sample_rate_sps;
		capture.started_ns = now_ns();
		capture.running = true;
	}
	pthread_mutex_unlock(&capture.lock);
	return result;
}

int hw_capture_stop(void)
{
	pthread_mutex_lock(&capture.lock);
	if (capture.running) {
		capture_advance();
		capture.running = false;
		// a stopped DMA hands back the block it was filling and every queued one, all empty
		if (capture.filling >= 0) {
			capture.bytes_used[capture.filling] = 0;
			capture_push(capture.done, capture.done_first, &capture.done_count, (unsigned)capture.filling);
			capture.filling = -1;
		}
		while (capture.queued_count) {
			unsigned block = capture_pop(capture.queued, &capture.queued_first, &capture.queued_count);

			capture.bytes_used[block] = 0;
			capture_push(capture.done, capture.done_first, &capture.done_count, block);
		}
	}
	pthread_mutex_unlock(&capture.lock);
	return 0;
}

int hw_capture_next_block(unsigned timeout_ms, unsigned *index, uint32_t *bytes)
{
	uint64_t deadline = now_ns() + (uint64_t)timeout_ms * 1000000u;

	for (;;) {
		pthread_mutex_lock(&capture.lock);
		if (!capture.open) {
			pthread_mutex_unlock(&capture.lock);
			return -ENODEV;
		}
		capture_advance();
		if (capture.done_count) {
			*index = capture_pop(capture.done, &capture.done_first, &capture.done_count);
			*bytes = capture.bytes_used[*index];
			pthread_mutex_unlock(&capture.lock);
			return 1;
		}
		pthread_mutex_unlock(&capture.lock);
		if (now_ns() >= deadline)
			return 0;
		sleep_ms(1);
	}
}

int hw_capture_release_block(unsigned index)
{
	int result = 0;

	pthread_mutex_lock(&capture.lock);
	if (!capture.open || index >= capture.block_count) {
		result = -EINVAL;
	} else {
		capture_advance();
		capture_push(capture.queued, capture.queued_first, &capture.queued_count, index);
	}
	pthread_mutex_unlock(&capture.lock);
	return result;
}

int hw_capture_read_counters(struct hw_capture_counters *counters)
{
	pthread_mutex_lock(&capture.lock);
	capture_advance();
	*counters = capture.window;
	pthread_mutex_unlock(&capture.lock);
	return 0;
}
