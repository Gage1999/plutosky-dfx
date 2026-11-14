/*
 * Fake hardware layer for the build host
 * Imitates a board booted with the static design and null-v1 module named in the DFX manifest
 */
#include "hw.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "manifest.h"

#define EXTENSION_BASE 0x100u
#define EXTENSION_WORDS 64u
#define NULL_V1_MODULE_ID 1u
#define NULL_V1_FRAME_PERIOD_US 0x104u
#define NULL_V1_PAYLOAD_WORDS 0x108u
#define FRAME_HEADER_BYTES 32u

static struct {
	struct hw_static_id static_id;
	struct hw_radio radio;
	uint32_t extension[EXTENSION_WORDS];
} fake;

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
	id->loaded_from_partial = false;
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
	limits->gain_db = (struct hw_range){-3, 71};
	limits->gain_step_db = 1;
	limits->gain_mode_count = 4;
	snprintf(limits->gain_modes[0], HW_TEXT_MAX, "manual");
	snprintf(limits->gain_modes[1], HW_TEXT_MAX, "fast_attack");
	snprintf(limits->gain_modes[2], HW_TEXT_MAX, "slow_attack");
	snprintf(limits->gain_modes[3], HW_TEXT_MAX, "hybrid");
	limits->rf_port_count = 1;
	snprintf(limits->rf_ports[0], HW_TEXT_MAX, "A_BALANCED");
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
