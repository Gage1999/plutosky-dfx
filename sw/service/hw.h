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
#define HW_STREAM_PARAMETER_MAX 8
#define HW_FRAME_BYTES_MAX 65536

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
	uint32_t build_id;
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

/* Extension registers written between the module's reset and its start */
struct hw_stream_setup {
	int parameter_count;
	uint32_t offsets[HW_STREAM_PARAMETER_MAX];
	uint32_t values[HW_STREAM_PARAMETER_MAX];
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
	// samples the static spectrum put into an FFT; always 0 for a module
	uint64_t samples_used;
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

/* Write one register of the loaded module's extension window; -ENODEV as for hw_read_module_id */
int hw_write_module_extension(uint32_t offset, uint32_t value);

/*
 * Replacing the module in the partition; the stream must be stopped first
 * -ENOTRECOVERABLE from either call: a failed load has left the kernel unable to load or remove
 * a module until the board is reset. After any other error from a load another load may be tried
 */

/* Hold the module in reset and remove its register device; 0 also when no module was loaded */
int hw_module_remove(void);

/*
 * Program the partition with the partial bitstream and add the module's register device from its overlay
 * The module is left in reset. After any failure the partition's contents are unknown
 * -ENODEV when the FPGA manager reports no error but the register device did not appear: the overlay was not applied
 */
int hw_module_load(const char *partial_path, const char *overlay_path);

/* Take the loaded module out of reset; -ENODEV when nothing answers with the module magic */
int hw_module_release(void);

/* Check the module's register path and run its built-in self-test; -EIO on a failure, -ETIMEDOUT if it never ends */
int hw_module_self_test(void);

/* Write a short text that locates the present moment in the kernel log, for an error report */
void hw_log_reference(char *text, unsigned size);

/*
 * Start the loaded module's stream: reset it, write the setup, arm the DMA, open both gates
 * frame_bytes returns the module's frame size; -ENODEV when no module answers, -EINVAL when the
 * module refuses the setup. After a failure nothing is left running
 */
int hw_stream_start(const struct hw_stream_setup *setup, unsigned *frame_bytes);

/*
 * Stop the stream: close the ingress gate, let the module finish its frame, close the egress gate, stop the DMA
 * -ETIMEDOUT when the module did not go idle in time and was forced into reset; the stream is stopped either way
 */
int hw_stream_stop(void);

/*
 * Fetch the next finished frame of the running stream
 * Returns 1 with frame pointing at frame_bytes bytes that stay valid until the next hw_stream call,
 * 0 when none is ready, or a negative errno when the stream has faulted and must be stopped
 */
int hw_stream_next_frame(const uint8_t **frame);

/*
 * The static spectrum: a fixed slot of the static design beside the partition
 * Its stream is driven like a module's, but it is never loaded or removed
 */

/*
 * Take the spectrum through reset, read its identity and run its self-test; its stream must be stopped
 * -ENODEV when the static design has no spectrum or it does not answer, -EIO on a failed self-test
 */
int hw_spectrum_prepare(struct hw_module_id *id);

/* As hw_stream_start, hw_stream_stop and hw_stream_next_frame, for the spectrum's own output path */
int hw_spectrum_start(const struct hw_stream_setup *setup, unsigned *frame_bytes);
int hw_spectrum_stop(void);
int hw_spectrum_next_frame(const uint8_t **frame);

/* Counters of the spectrum and its shell; all zero when the static design has no spectrum */
int hw_spectrum_read_counters(struct hw_counters *counters);

/*
 * The recorder's capture path: RX1 written by the radio's DMA into a ring of blocks, and the capture
 * counters beside that DMA. These calls use no device the calls above use, so they are made outside
 * the hardware thread: hw_capture_release_block from the thread that sends the blocks, the others
 * from one thread at a time
 */

#define HW_CAPTURE_BLOCKS_MAX 64
#define HW_CAPTURE_BYTES_PER_SAMPLE 4u

/* A ring of mapped blocks; block_bytes may be smaller than asked for, and is a whole number of samples */
struct hw_capture_ring {
	unsigned block_count;
	uint32_t block_bytes;
	const uint8_t *blocks[HW_CAPTURE_BLOCKS_MAX];
};

/*
 * A snapshot of the capture counters' window, in samples. The window opens at hw_capture_start and
 * starts counting at the first sample the DMA takes; gap_at is how many it took before its first refusal
 */
struct hw_capture_counters {
	bool started, gap_seen, gap_memory;
	uint64_t accepted, refused_no_block, refused_memory;
	uint64_t gap_at;
};

/* Whether the static design has the capture counters and the radio's capture device */
bool hw_capture_available(void);

/*
 * Set the capture device to RX1 and allocate and map a ring of block_count blocks of block_bytes
 * -ENOMEM when the DMA pool cannot supply them all, -ENODEV without a capture path, -EBUSY while
 * another program holds the capture device. After a failure nothing is held
 */
int hw_capture_open_ring(unsigned block_count, uint32_t block_bytes, struct hw_capture_ring *ring);

/* Stop the capture if it runs and free the ring; its blocks are no longer mapped afterwards */
void hw_capture_close_ring(void);

/* Hand every block to the DMA, open the counters' window and start the DMA */
int hw_capture_start(void);

/* Freeze the counters' window, then stop the DMA: the blocks it still held come back with 0 bytes */
int hw_capture_stop(void);

/*
 * Wait up to timeout_ms for the oldest filled block: 1 with its index and the bytes in it, 0 when
 * none came, or a negative errno when the capture device has failed
 */
int hw_capture_next_block(unsigned timeout_ms, unsigned *index, uint32_t *bytes);

/* Give a block back to the DMA to fill again */
int hw_capture_release_block(unsigned index);

/* Take a snapshot of the counters' window */
int hw_capture_read_counters(struct hw_capture_counters *counters);

#endif
