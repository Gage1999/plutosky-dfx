/*
 * Fake hardware layer for the build host
 * Imitates a board booted with the static design and null-v1 module named in the DFX manifest
 */
#include "hw.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "manifest.h"

#define EXTENSION_BASE 0x100u
#define EXTENSION_WORDS 64u
#define NULL_V1_MODULE_ID 1u
#define NULL_V1_FRAME_PERIOD_US 0x104u
#define NULL_V1_PAYLOAD_WORDS 0x108u
#define FRAME_HEADER_BYTES 32u
#define MANUAL_GAIN_MODE "manual"
// set to a bandwidth in Hz to make the fake driver refuse that one value, for the restore path
#define REJECT_BANDWIDTH_VARIABLE "PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ"

static struct {
	struct hw_static_id static_id;
	struct hw_radio radio;
	uint32_t extension[EXTENSION_WORDS];
	int64_t rejected_bandwidth_hz;
} fake;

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
	static struct manifest manifest;
	char error[128];

	if (manifest_load(options->dfx_manifest_path, &manifest, error, sizeof(error)) != 0) {
		fprintf(stderr, "fake hardware: %s\n", error);
		return -EINVAL;
	}
	memset(&fake, 0, sizeof(fake));
	snprintf(fake.static_id.commit, sizeof(fake.static_id.commit), "%s", manifest.static_commit);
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

	fake.extension[(NULL_V1_FRAME_PERIOD_US - EXTENSION_BASE) / 4] = 100000;
	fake.extension[(NULL_V1_PAYLOAD_WORDS - EXTENSION_BASE) / 4] = 508;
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
	memset(id, 0, sizeof(*id));
	id->module_id = NULL_V1_MODULE_ID;
	id->version_major = 1;
	id->abi_major = 1;
	id->frame_bytes = FRAME_HEADER_BYTES + 8 * fake.extension[(NULL_V1_PAYLOAD_WORDS - EXTENSION_BASE) / 4];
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
	return 0;
}

int hw_read_module_extension(uint32_t offset, uint32_t *value)
{
	if (offset < EXTENSION_BASE || offset % 4 != 0 || (offset - EXTENSION_BASE) / 4 >= EXTENSION_WORDS)
		return -EINVAL;
	*value = fake.extension[(offset - EXTENSION_BASE) / 4];
	return 0;
}
