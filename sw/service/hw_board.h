/*
 * Shared pieces of the board hardware layer
 * Used only by the hw_board files, never by the layers above hw.h
 */
#ifndef HW_BOARD_H
#define HW_BOARD_H

#include <stddef.h>

/* Read a sysfs text file into text without its trailing newline; returns 0 or a negative errno */
int board_read_text(const char *path, char *text, size_t size);

/* Write a short text to a sysfs file; returns 0 or a negative errno */
int board_write_text(const char *path, const char *text);

/* Find the AD936x control device and shut the transmit path down; returns 0 or a negative errno */
int board_radio_open(void);

#endif
