/*
 * Board hardware layer, static spectrum part: the fixed slot beside the partition, with its own
 * shell, register window, DMA and frame memory
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "hw.h"
#include "hw_board.h"

#define SPECTRUM_SAMPLES_USED 0x110u

static int spectrum_ready(void);

static struct uio_map spectrum_shell = {.fd = -1}, spectrum_window = {.fd = -1};
static struct board_slot spectrum = {
	.shell = &spectrum_shell,
	.window = &spectrum_window,
	.channels = SHELL_CONTROL_RX1_ONLY,
	.ready = spectrum_ready,
	.dma = {.fd = -1},
	.memory = {.fd = -1},
};
static bool present;
static uint64_t overruns_at_open;
static uint32_t framing_errors_at_open;

static int spectrum_ready(void)
{
	if (!present)
		return -ENODEV;
	// a decoupled window reads 0xFFFFFFFF and counts the access as a service bug
	return board_reg_read(&spectrum_shell, SHELL_STATUS) & SHELL_STATUS_DECOUPLED ? -ENODEV : 0;
}

void board_spectrum_open(void)
{
	if (board_uio_open("spectrum-shell", 0, true, &spectrum_shell) != 0 ||
	    board_uio_open("spectrum-window", 0, true, &spectrum_window) != 0 ||
	    board_slot_open(&spectrum, "spectrum-dma") != 0) {
		fprintf(stderr, "board: the static design has no spectrum devices\n");
		board_spectrum_close();
		return;
	}
	if (board_reg_read(&spectrum_shell, SHELL_MAGIC) != SHELL_MAGIC_VALUE ||
	    (board_reg_read(&spectrum_shell, SHELL_VERSION) >> 8 & 0xFF) != SHELL_VERSION_MAJOR) {
		fprintf(stderr, "board: the spectrum shell does not answer with the expected magic and version\n");
		board_spectrum_close();
		return;
	}
	overruns_at_open = board_reg_read64(&spectrum_shell, SHELL_INGRESS_DROPPED);
	framing_errors_at_open = board_reg_read(&spectrum_shell, SHELL_EGRESS_FRAMING_ERRORS);
	present = true;
}

void board_spectrum_close(void)
{
	if (present) {
		board_slot_stop(&spectrum);
		board_reg_write(&spectrum_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	}
	present = false;
	board_slot_close(&spectrum);
	board_uio_close(&spectrum_window);
	board_uio_close(&spectrum_shell);
}

int hw_spectrum_prepare(struct hw_module_id *id)
{
	int result;

	if (!present)
		return -ENODEV;
	if (spectrum.running)
		return -EBUSY;
	board_reg_write(&spectrum_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	if ((result = board_shell_release(&spectrum_shell)) != 0)
		return result;
	if (board_reg_read(&spectrum_window, RM_MAGIC) != RM_MAGIC_VALUE)
		return -ENODEV;
	board_read_module_id(&spectrum_window, id);
	return board_self_test(&spectrum_window);
}

int hw_spectrum_start(const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	return present ? board_slot_start(&spectrum, setup, frame_bytes) : -ENODEV;
}

int hw_spectrum_stop(void)
{
	return present ? board_slot_stop(&spectrum) : 0;
}

int hw_spectrum_next_frame(const uint8_t **frame)
{
	return present ? board_slot_next_frame(&spectrum, frame) : 0;
}

int hw_spectrum_read_counters(struct hw_counters *counters)
{
	memset(counters, 0, sizeof(*counters));
	if (!present)
		return 0;
	counters->overruns = board_reg_read64(&spectrum_shell, SHELL_INGRESS_DROPPED) - overruns_at_open;
	counters->framing_errors = board_reg_read(&spectrum_shell, SHELL_EGRESS_FRAMING_ERRORS) - framing_errors_at_open;
	if (spectrum_ready() == 0) {
		counters->input_samples = board_reg_read64(&spectrum_window, RM_INPUT_BEATS);
		counters->output_frames = board_reg_read64(&spectrum_window, RM_FRAMES_OUT);
		counters->dropped_frames = board_reg_read64(&spectrum_window, RM_FRAMES_DROPPED);
		counters->saturated_frames = board_reg_read64(&spectrum_window, RM_SATURATED_FRAMES);
		counters->samples_used = board_reg_read64(&spectrum_window, SPECTRUM_SAMPLES_USED);
	}
	return 0;
}
