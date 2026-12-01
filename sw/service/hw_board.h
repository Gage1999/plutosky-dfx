/*
 * Shared pieces of the board hardware layer
 * Used only by the hw_board files, never by the layers above hw.h
 */
#ifndef HW_BOARD_H
#define HW_BOARD_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "hw.h"

#define SHELL_MAGIC 0x000u
#define SHELL_VERSION 0x004u
#define SHELL_CONTROL 0x010u
#define SHELL_STATUS 0x014u
#define SHELL_EGRESS_FRAME_BYTES 0x018u
#define SHELL_CONTROL_INGRESS_OPEN (1u << 0)
#define SHELL_CONTROL_EGRESS_OPEN (1u << 1)
#define SHELL_CONTROL_RM_RESET (1u << 2)
#define SHELL_CONTROL_RX1_ONLY (1u << 4)
#define SHELL_CONTROL_BOTH_CHANNELS (3u << 4)
#define SHELL_INGRESS_DROPPED 0x048u
#define SHELL_EGRESS_FRAMING_ERRORS 0x064u
#define SHELL_MAGIC_VALUE 0x4C485350u
#define SHELL_VERSION_MAJOR 1u
#define SHELL_STATUS_EGRESS_ACTIVE (1u << 1)
#define SHELL_STATUS_DECOUPLED (1u << 2)
#define SHELL_STATUS_EGRESS_FAULT (1u << 5)
#define SHELL_STATUS_EGRESS_BAD_SIZE (1u << 7)

#define RM_MAGIC 0x000u
#define RM_ABI_VERSION 0x004u
#define RM_MODULE_ID 0x008u
#define RM_MODULE_VERSION 0x00Cu
#define RM_BUILD_ID 0x010u
#define RM_CONTROL 0x020u
#define RM_STATUS 0x024u
#define RM_FRAME_BYTES 0x028u
#define RM_INPUT_BEATS 0x040u
#define RM_FRAMES_OUT 0x048u
#define RM_FRAMES_DROPPED 0x050u
#define RM_SATURATED_FRAMES 0x058u
#define RM_MAGIC_VALUE 0x594B5350u
#define RM_CONTROL_RUN (1u << 0)
#define RM_STATUS_IDLE (1u << 0)
#define RM_STATUS_ERROR (1u << 4)

/* One memory region of a UIO device, mapped into the service */
struct uio_map {
	int fd;
	volatile uint32_t *words;
	size_t size;
	uint32_t address;
	char sysfs_dir[288];
};

extern struct uio_map board_shell, board_module;

// transfers kept queued in a DMA, so the module is not held up while a finished frame waits to be read
#define BOARD_TRANSFERS_AHEAD 2

struct board_transfer {
	unsigned id;
	unsigned slot;
};

/* One stream path: a shell, the module window behind it, its DMA and the frame memory the DMA writes */
struct board_slot {
	const struct uio_map *shell, *window;
	// CHANNEL_ENABLE bits the ingress gate is opened with
	uint32_t channels;
	// 0 when the module behind the shell answers its registers, -ENODEV otherwise
	int (*ready)(void);
	struct uio_map dma, memory;
	bool running;
	unsigned frame_bytes;
	unsigned slot_count, next_slot;
	struct board_transfer queued[BOARD_TRANSFERS_AHEAD];
	int queued_count;
};

/* Read a sysfs text file into text without its trailing newline; returns 0 or a negative errno */
int board_read_text(const char *path, char *text, size_t size);

/* Write a short text to a sysfs file; returns 0 or a negative errno */
int board_write_text(const char *path, const char *text);

/* Map region map_index of the UIO device with the given name; -ENOENT if no such device exists */
int board_uio_open(const char *name, int map_index, bool writable, struct uio_map *map);
void board_uio_close(struct uio_map *map);

uint32_t board_reg_read(const struct uio_map *map, uint32_t offset);

/* Read a live 64-bit counter, low word at the lower offset, without tearing */
uint64_t board_reg_read64(const struct uio_map *map, uint32_t offset);
void board_reg_write(const struct uio_map *map, uint32_t offset, uint32_t value);

/* 0 when a module answers its registers; -ENODEV when none is loaded or the shell is answering for it */
int board_module_ready(void);

/* Clear a shell's control register, which releases its module's reset, and wait for it to couple; -ENODEV if it stays decoupled */
int board_shell_release(const struct uio_map *shell);

/* board_shell_release for the partition's shell */
int board_module_release(void);

/* Fill id from the identity registers behind a window that answers */
void board_read_module_id(const struct uio_map *window, struct hw_module_id *id);

/* Run the scratch register check and the built-in self-test behind a window that answers; -EIO or -ETIMEDOUT */
int board_self_test(const struct uio_map *window);

/* Directory of the FPGA manager's sysfs files */
const char *board_manager_dir(void);

/* Sleep for one millisecond, the step of the register wait loops */
void board_sleep_ms(void);

/* Find the AD936x control device and shut the transmit path down; returns 0 or a negative errno */
int board_radio_open(void);

/* Map the egress DMA and its frame memory; returns 0 or a negative errno */
int board_stream_open(void);
void board_stream_close(void);

/* Map the DMA of the given UIO name and its frame memory into a slot; returns 0 or a negative errno */
int board_slot_open(struct board_slot *slot, const char *dma_name);
void board_slot_close(struct board_slot *slot);

/* The stream calls of hw.h, for one slot */
int board_slot_start(struct board_slot *slot, const struct hw_stream_setup *setup, unsigned *frame_bytes);
int board_slot_stop(struct board_slot *slot);
int board_slot_next_frame(struct board_slot *slot, const uint8_t **frame);

/* Map the static spectrum's devices if the static design has them; a design without them is not an error */
void board_spectrum_open(void);
void board_spectrum_close(void);

/* Map the capture counters and find the capture device if the static design has them; their absence is not an error */
void board_capture_open(void);
void board_capture_close(void);

#endif
