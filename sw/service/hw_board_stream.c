/*
 * Board hardware layer, stream part: starts and stops the stream of one slot and collects its frames
 * from the slot's DMA, which writes them into reserved frame memory
 * The partition's slot lives here; the static spectrum's is in hw_board_spectrum.c
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "hw.h"
#include "hw_board.h"

#define DMA_IDENTIFICATION 0x00Cu
#define DMA_CONTROL 0x400u
#define DMA_TRANSFER_ID 0x404u
#define DMA_TRANSFER_SUBMIT 0x408u
#define DMA_FLAGS 0x40Cu
#define DMA_DEST_ADDRESS 0x410u
#define DMA_X_LENGTH 0x418u
#define DMA_TRANSFER_DONE 0x428u
#define DMA_IDENTIFICATION_VALUE 0x444D4143u
#define DMA_CONTROL_ENABLE (1u << 0)
#define DMA_FLAG_TLAST (1u << 1)
#define DMA_TRANSFER_ID_MASK 3u

#define FRAME_BYTES_MIN 40u
#define QUIESCE_TIMEOUT_MS 1000
#define EGRESS_CLOSE_TIMEOUT_MS 100
#define SUBMIT_TIMEOUT_MS 10

static struct board_slot partition = {
	.shell = &board_shell,
	.window = &board_module,
	.channels = SHELL_CONTROL_BOTH_CHANNELS,
	.ready = board_module_ready,
	.dma = {.fd = -1},
	.memory = {.fd = -1},
};

int board_slot_open(struct board_slot *slot, const char *dma_name)
{
	int result;

	if ((result = board_uio_open(dma_name, 0, true, &slot->dma)) != 0)
		return result;
	if ((result = board_uio_open(dma_name, 1, false, &slot->memory)) != 0) {
		board_uio_close(&slot->dma);
		return result;
	}
	slot->slot_count = slot->memory.size / HW_FRAME_BYTES_MAX;
	if (board_reg_read(&slot->dma, DMA_IDENTIFICATION) != DMA_IDENTIFICATION_VALUE ||
	    slot->slot_count <= BOARD_TRANSFERS_AHEAD + 1) {
		board_slot_close(slot);
		return -ENODEV;
	}
	return 0;
}

void board_slot_close(struct board_slot *slot)
{
	board_uio_close(&slot->dma);
	board_uio_close(&slot->memory);
}

int board_stream_open(void)
{
	return board_slot_open(&partition, "rm-egress-dma");
}

void board_stream_close(void)
{
	board_slot_close(&partition);
}

/* Queue transfers into free frame slots until BOARD_TRANSFERS_AHEAD are waiting or the DMA takes no more */
static void queue_transfers(struct board_slot *slot)
{
	while (slot->queued_count < BOARD_TRANSFERS_AHEAD) {
		struct board_transfer *transfer = &slot->queued[slot->queued_count];
		int waited = 0;

		// the ID register is valid only while no submit is pending
		while (board_reg_read(&slot->dma, DMA_TRANSFER_SUBMIT) & 1) {
			if (++waited > SUBMIT_TIMEOUT_MS)
				return;
			board_sleep_ms();
		}
		transfer->id = board_reg_read(&slot->dma, DMA_TRANSFER_ID) & DMA_TRANSFER_ID_MASK;
		transfer->slot = slot->next_slot;
		board_reg_write(&slot->dma, DMA_DEST_ADDRESS, slot->memory.address + transfer->slot * HW_FRAME_BYTES_MAX);
		board_reg_write(&slot->dma, DMA_X_LENGTH, slot->frame_bytes - 1);
		board_reg_write(&slot->dma, DMA_FLAGS, DMA_FLAG_TLAST);
		board_reg_write(&slot->dma, DMA_TRANSFER_SUBMIT, 1);
		slot->next_slot = (slot->next_slot + 1) % slot->slot_count;
		slot->queued_count++;
	}
}

/* Take the oldest queued transfer if the DMA has finished it; returns its slot or -1 */
static int finished_slot(struct board_slot *slot)
{
	int index;

	if (slot->queued_count == 0 ||
	    !(board_reg_read(&slot->dma, DMA_TRANSFER_DONE) & (1u << slot->queued[0].id)))
		return -1;
	index = (int)slot->queued[0].slot;
	slot->queued[0] = slot->queued[1];
	slot->queued_count--;
	return index;
}

static void stop_dma(struct board_slot *slot)
{
	board_reg_write(&slot->dma, DMA_CONTROL, 0);
	slot->queued_count = 0;
	slot->running = false;
}

/* Reset the DMA, which drops its old transfers, and queue new ones */
static void arm_dma(struct board_slot *slot)
{
	board_reg_write(&slot->dma, DMA_CONTROL, 0);
	board_reg_write(&slot->dma, DMA_CONTROL, DMA_CONTROL_ENABLE);
	slot->queued_count = 0;
	slot->next_slot = 0;
	queue_transfers(slot);
}

/* Take the rest of a frame cut off in the gate, of any size, until the gate has closed */
static void drain_gate(struct board_slot *slot)
{
	for (int waited = 0; waited < EGRESS_CLOSE_TIMEOUT_MS; waited++) {
		if (!(board_reg_read(slot->shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_ACTIVE))
			return;
		if (finished_slot(slot) >= 0)
			queue_transfers(slot);
		board_sleep_ms();
	}
}

int board_slot_start(struct board_slot *slot, const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	const uint32_t open_egress = SHELL_CONTROL_EGRESS_OPEN | slot->channels;
	int result;

	if (slot->running)
		return -EBUSY;
	// through reset first: the module's counters and sequence then start from zero
	board_reg_write(slot->shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	if ((result = board_shell_release(slot->shell)) != 0 || (result = slot->ready()) != 0)
		return result;
	if (board_reg_read(slot->window, RM_MAGIC) != RM_MAGIC_VALUE)
		return -ENODEV;
	for (int i = 0; i < setup->parameter_count; i++)
		board_reg_write(slot->window, setup->offsets[i], setup->values[i]);

	slot->frame_bytes = board_reg_read(slot->window, RM_FRAME_BYTES);
	if (slot->frame_bytes < FRAME_BYTES_MIN || slot->frame_bytes > HW_FRAME_BYTES_MAX || slot->frame_bytes % 8)
		return -EINVAL;
	board_reg_write(slot->shell, SHELL_EGRESS_FRAME_BYTES, slot->frame_bytes);
	arm_dma(slot);
	// a service that died left a frame half sent: its rest would arrive as the first frame
	if (board_reg_read(slot->shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_ACTIVE) {
		drain_gate(slot);
		arm_dma(slot);
	}
	if (slot->queued_count == 0) {
		stop_dma(slot);
		return -EIO;
	}

	// start order: egress gate, module, then ingress gate, so no input beat arrives at an idle module
	board_reg_write(slot->shell, SHELL_CONTROL, open_egress);
	if (board_reg_read(slot->shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_BAD_SIZE) {
		board_reg_write(slot->shell, SHELL_CONTROL, 0);
		stop_dma(slot);
		return -EINVAL;
	}
	board_reg_write(slot->window, RM_CONTROL, RM_CONTROL_RUN);
	if (board_reg_read(slot->window, RM_STATUS) & RM_STATUS_ERROR) {
		board_reg_write(slot->shell, SHELL_CONTROL, 0);
		stop_dma(slot);
		return -EINVAL;
	}
	board_reg_write(slot->shell, SHELL_CONTROL, open_egress | SHELL_CONTROL_INGRESS_OPEN);
	slot->running = true;
	*frame_bytes = slot->frame_bytes;
	return 0;
}

int board_slot_stop(struct board_slot *slot)
{
	const uint32_t open_egress = SHELL_CONTROL_EGRESS_OPEN | slot->channels;
	bool idle = false;
	int waited;

	if (!slot->running)
		return 0;
	board_reg_write(slot->shell, SHELL_CONTROL, open_egress);
	if (slot->ready() == 0) {
		board_reg_write(slot->window, RM_CONTROL, 0);
		// the DMA keeps taking frames meanwhile: a frame waiting at the gate must leave before the module can idle
		for (waited = 0; waited < QUIESCE_TIMEOUT_MS && !idle; waited++) {
			if (slot->ready() != 0)
				break;
			idle = board_reg_read(slot->window, RM_STATUS) & RM_STATUS_IDLE;
			if (finished_slot(slot) >= 0)
				queue_transfers(slot);
			if (!idle)
				board_sleep_ms();
		}
	}
	if (!idle) {
		// a module that will not idle is cut off: reset also decouples it and closes both gates
		board_reg_write(slot->shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
		stop_dma(slot);
		board_shell_release(slot->shell);
		return -ETIMEDOUT;
	}
	board_reg_write(slot->shell, SHELL_CONTROL, 0);
	for (waited = 0; waited < EGRESS_CLOSE_TIMEOUT_MS; waited++) {
		if (!(board_reg_read(slot->shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_ACTIVE))
			break;
		board_sleep_ms();
	}
	// the DMA goes last: stopped earlier, a frame still closing at the gate would wait forever
	stop_dma(slot);
	return 0;
}

int board_slot_next_frame(struct board_slot *slot, const uint8_t **frame)
{
	int index;

	if (!slot->running)
		return 0;
	if (board_reg_read(slot->shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_FAULT)
		return -EIO;
	index = finished_slot(slot);
	if (index < 0)
		return 0;
	queue_transfers(slot);
	*frame = (const uint8_t *)slot->memory.words + (size_t)index * HW_FRAME_BYTES_MAX;
	return 1;
}

int hw_stream_start(const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	return board_slot_start(&partition, setup, frame_bytes);
}

int hw_stream_stop(void)
{
	return board_slot_stop(&partition);
}

int hw_stream_next_frame(const uint8_t **frame)
{
	return board_slot_next_frame(&partition, frame);
}
