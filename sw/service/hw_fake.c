/*
 * Fake hardware layer for the build host
 * Imitates a board booted with the static design named in the DFX manifest and no module loaded;
 * a loaded spectrum-v1 produces a synthetic spectrum, any other module behaves as null-v1
 * The static spectrum is always present and produces the same synthetic spectrum
 * Faults can be injected through the environment
 */
#include "hw.h"

#include <errno.h>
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
#define MANUAL_GAIN_MODE "manual"
// set to a bandwidth in Hz to make the fake driver refuse that one value, for the restore path
#define REJECT_BANDWIDTH_VARIABLE "PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ"
// a comma-separated list of <fault>:<n>: the nth call of that kind since the service started fails
// faults: remove, load, stuck_load, slow_load, identity, self_test, quiesce, start, spectrum_test
#define FAULTS_VARIABLE "PLUTOSKY_FAKE_FAULTS"
// milliseconds a module load takes
#define LOAD_MS_VARIABLE "PLUTOSKY_FAKE_LOAD_MS"
// a 40-digit commit the fake reports as its booted static design, in place of the manifest's
#define STATIC_COMMIT_VARIABLE "PLUTOSKY_FAKE_STATIC_COMMIT"
#define LOAD_MS_DEFAULT 60
#define SLOW_LOAD_MS 6500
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
#define SPECTRUM_ABI_MINOR 1u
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

static void reset_extension(void)
{
	memset(fake.extension, 0, sizeof(fake.extension));
	if (is_spectrum()) {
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
	if (is_spectrum())
		return FRAME_HEADER_BYTES + (4u << (*extension(SPECTRUM_V1_FFT_LOG2) & 0xF));
	return FRAME_HEADER_BYTES + 8 * (*extension(NULL_V1_PAYLOAD_WORDS) & 0xFFFF);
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

	if (manifest_load(options->dfx_manifest_path, &manifest, error, sizeof(error)) != 0) {
		fprintf(stderr, "fake hardware: %s\n", error);
		return -EINVAL;
	}
	memset(&fake, 0, sizeof(fake));
	memset(&static_spectrum, 0, sizeof(static_spectrum));
	snprintf(fake.static_id.commit, sizeof(fake.static_id.commit), "%s", manifest.static_commit);
	if (getenv(STATIC_COMMIT_VARIABLE))
		snprintf(fake.static_id.commit, sizeof(fake.static_id.commit), "%s", getenv(STATIC_COMMIT_VARIABLE));
	fake.static_id.clean = manifest.static_clean;
	fake.static_id.commit_time = manifest.static_commit_time;

	fake.radio.center_frequency_hz = 2400000000LL;
	fake.radio.sample_rate_sps = 30720000;
	fake.radio.rf_bandwidth_hz = 18000000;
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
	return 0;
}

int hw_write_radio_gain_mode(const char *mode)
{
	for (int i = 0; i < 4; i++) {
		if (strcmp(mode, gain_modes[i]) == 0) {
			snprintf(fake.radio.gain_mode, sizeof(fake.radio.gain_mode), "%s", mode);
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
	*value = fake.extension[(offset - EXTENSION_BASE) / 4];
	return 0;
}

int hw_write_module_extension(uint32_t offset, uint32_t value)
{
	if (!fake.module || !fake.released)
		return -ENODEV;
	if (offset < EXTENSION_BASE || offset % 4 != 0 || (offset - EXTENSION_BASE) / 4 >= EXTENSION_WORDS)
		return -EINVAL;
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
	frame[5] = payload_format == PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 ? SPECTRUM_ABI_MINOR : 0;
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
	if (is_spectrum()) {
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
	sleep_ms(fault("slow_load") ? SLOW_LOAD_MS : fake.load_ms);
	if (fault("stuck_load")) {
		fake.stuck = true;
		return -ENOTRECOVERABLE;
	}
	if (fault("load"))
		return -EIO;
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
