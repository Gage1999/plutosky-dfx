/*
 * Shared pieces of the board hardware layer
 * Used only by the hw_board files, never by the layers above hw.h
 */
#ifndef HW_BOARD_H
#define HW_BOARD_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define SHELL_CONTROL 0x010u
#define SHELL_STATUS 0x014u
#define SHELL_EGRESS_FRAME_BYTES 0x018u
#define SHELL_CONTROL_INGRESS_OPEN (1u << 0)
#define SHELL_CONTROL_EGRESS_OPEN (1u << 1)
#define SHELL_CONTROL_RM_RESET (1u << 2)
#define SHELL_CONTROL_BOTH_CHANNELS (3u << 4)
#define SHELL_STATUS_EGRESS_ACTIVE (1u << 1)
#define SHELL_STATUS_DECOUPLED (1u << 2)
#define SHELL_STATUS_EGRESS_FAULT (1u << 5)
#define SHELL_STATUS_EGRESS_BAD_SIZE (1u << 7)

#define RM_MAGIC 0x000u
#define RM_BUILD_ID 0x010u
#define RM_CONTROL 0x020u
#define RM_STATUS 0x024u
#define RM_FRAME_BYTES 0x028u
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

/* Read a sysfs text file into text without its trailing newline; returns 0 or a negative errno */
int board_read_text(const char *path, char *text, size_t size);

/* Write a short text to a sysfs file; returns 0 or a negative errno */
int board_write_text(const char *path, const char *text);

/* Map region map_index of the UIO device with the given name; -ENOENT if no such device exists */
int board_uio_open(const char *name, int map_index, bool writable, struct uio_map *map);
void board_uio_close(struct uio_map *map);

uint32_t board_reg_read(const struct uio_map *map, uint32_t offset);
void board_reg_write(const struct uio_map *map, uint32_t offset, uint32_t value);

/* 0 when a module answers its registers; -ENODEV when none is loaded or the shell is answering for it */
int board_module_ready(void);

/* Take the module out of reset and wait for the shell to couple it; -ENODEV if it stays decoupled */
int board_module_release(void);

/* Directory of the FPGA manager's sysfs files */
const char *board_manager_dir(void);

/* Sleep for one millisecond, the step of the register wait loops */
void board_sleep_ms(void);

/* Find the AD936x control device and shut the transmit path down; returns 0 or a negative errno */
int board_radio_open(void);

/* Map the egress DMA and its frame memory; returns 0 or a negative errno */
int board_stream_open(void);
void board_stream_close(void);

#endif
