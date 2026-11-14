/*
 * Hardware layer interface of the device service
 * Everything the service knows about the board goes through these calls
 * Two implementations exist: the board and a fake for the build host
 */
#ifndef HW_H
#define HW_H

#include <stdbool.h>
#include <stdint.h>

#define HW_TEXT_MAX 32
#define HW_CHOICE_MAX 4

struct hw_options {
	const char *dfx_manifest_path;
};

struct hw_static_id {
	char commit[41];
	bool clean;
	int64_t commit_time;
};

struct hw_module_id {
	unsigned module_id;
	unsigned version_major, version_minor, version_patch;
	unsigned abi_major, abi_minor;
	unsigned frame_bytes;
};

struct hw_fpga_manager {
	char state[HW_TEXT_MAX];
	unsigned flags;
};

struct hw_radio {
	int64_t center_frequency_hz;
	int64_t sample_rate_sps;
	int64_t rf_bandwidth_hz;
	char gain_mode[HW_TEXT_MAX];
	int gain_db;
	char rf_port[HW_TEXT_MAX];
	bool tx_lo_enabled;
};

struct hw_range {
	int64_t min, max;
};

struct hw_radio_limits {
	struct hw_range center_frequency_hz;
	struct hw_range sample_rate_sps;
	struct hw_range rf_bandwidth_hz;
	struct hw_range gain_db;
	int gain_step_db;
	int gain_mode_count;
	char gain_modes[HW_CHOICE_MAX][HW_TEXT_MAX];
	int rf_port_count;
	char rf_ports[HW_CHOICE_MAX][HW_TEXT_MAX];
};

struct hw_counters {
	uint64_t input_samples;
	uint64_t output_frames;
	uint64_t dropped_frames;
	uint64_t saturated_frames;
	uint64_t overruns;
	uint64_t dma_errors;
	uint64_t framing_errors;
};

/*
 * All calls return 0 or a negative errno value
 * Every call except hw_open, hw_close and hw_backend_name must be made from the hardware thread
 */
const char *hw_backend_name(void);
int hw_open(const struct hw_options *options);
void hw_close(void);

int hw_read_kernel_release(char *text, unsigned size);
int hw_read_static_id(struct hw_static_id *id);
/* -ENODEV when no module is loaded or the loaded one is held in reset; not an error for the caller */
int hw_read_module_id(struct hw_module_id *id);
int hw_read_fpga_manager(struct hw_fpga_manager *manager);
int hw_read_radio(struct hw_radio *radio);
int hw_read_radio_limits(struct hw_radio_limits *limits);
int hw_read_counters(struct hw_counters *counters);

/*
 * Radio writes: one setting each, no range check and no read-back, which are the caller's job
 * The driver may round or clamp the value it is given
 */
int hw_write_radio_center_frequency(int64_t hz);
int hw_write_radio_sample_rate(int64_t sps);
int hw_write_radio_rf_bandwidth(int64_t hz);
int hw_write_radio_gain_mode(const char *mode);
/* Refused unless the gain mode is manual */
int hw_write_radio_gain(int db);

/*
 * Read one register of the loaded module's extension window, by its offset in the module register map
 * -ENODEV as for hw_read_module_id
 */
int hw_read_module_extension(uint32_t offset, uint32_t *value);

#endif
