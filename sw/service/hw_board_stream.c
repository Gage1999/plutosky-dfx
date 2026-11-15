/*
 * Board hardware layer, stream part: starts and stops the module's stream and collects its frames
 * from the egress DMA, which writes them into the reserved frame memory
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

// transfers kept queued in the DMA, so the module is not held up while a finished frame waits to be read
#define TRANSFERS_AHEAD 2
#define FRAME_BYTES_MIN 40u
#define QUIESCE_TIMEOUT_MS 1000
#define EGRESS_CLOSE_TIMEOUT_MS 100
#define SUBMIT_TIMEOUT_MS 10

struct transfer {
	unsigned id;
	unsigned slot;
};

static struct {
	struct uio_map dma, memory;
	bool running;
	unsigned frame_bytes;
	unsigned slot_count, next_slot;
	struct transfer queued[TRANSFERS_AHEAD];
	int queued_count;
} stream = {.dma = {.fd = -1}, .memory = {.fd = -1}};

int board_stream_open(void)
{
	int result;

	if ((result = board_uio_open("rm-egress-dma", 0, true, &stream.dma)) != 0)
		return result;
	if ((result = board_uio_open("rm-egress-dma", 1, false, &stream.memory)) != 0) {
		board_uio_close(&stream.dma);
		return result;
	}
	stream.slot_count = stream.memory.size / HW_FRAME_BYTES_MAX;
	if (board_reg_read(&stream.dma, DMA_IDENTIFICATION) != DMA_IDENTIFICATION_VALUE ||
	    stream.slot_count <= TRANSFERS_AHEAD + 1) {
		board_stream_close();
		return -ENODEV;
	}
	return 0;
}

void board_stream_close(void)
{
	board_uio_close(&stream.dma);
	board_uio_close(&stream.memory);
}

/* Queue transfers into free frame slots until TRANSFERS_AHEAD are waiting or the DMA takes no more */
static void queue_transfers(void)
{
	while (stream.queued_count < TRANSFERS_AHEAD) {
		struct transfer *transfer = &stream.queued[stream.queued_count];
		int waited = 0;

		// the ID register is valid only while no submit is pending
		while (board_reg_read(&stream.dma, DMA_TRANSFER_SUBMIT) & 1) {
			if (++waited > SUBMIT_TIMEOUT_MS)
				return;
			board_sleep_ms();
		}
		transfer->id = board_reg_read(&stream.dma, DMA_TRANSFER_ID) & DMA_TRANSFER_ID_MASK;
		transfer->slot = stream.next_slot;
		board_reg_write(&stream.dma, DMA_DEST_ADDRESS, stream.memory.address + transfer->slot * HW_FRAME_BYTES_MAX);
		board_reg_write(&stream.dma, DMA_X_LENGTH, stream.frame_bytes - 1);
		board_reg_write(&stream.dma, DMA_FLAGS, DMA_FLAG_TLAST);
		board_reg_write(&stream.dma, DMA_TRANSFER_SUBMIT, 1);
		stream.next_slot = (stream.next_slot + 1) % stream.slot_count;
		stream.queued_count++;
	}
}

/* Take the oldest queued transfer if the DMA has finished it; returns its slot or -1 */
static int finished_slot(void)
{
	int slot;

	if (stream.queued_count == 0 ||
	    !(board_reg_read(&stream.dma, DMA_TRANSFER_DONE) & (1u << stream.queued[0].id)))
		return -1;
	slot = (int)stream.queued[0].slot;
	stream.queued[0] = stream.queued[1];
	stream.queued_count--;
	return slot;
}

static void stop_dma(void)
{
	board_reg_write(&stream.dma, DMA_CONTROL, 0);
	stream.queued_count = 0;
	stream.running = false;
}

int hw_stream_start(const struct hw_stream_setup *setup, unsigned *frame_bytes)
{
	const uint32_t open_egress = SHELL_CONTROL_EGRESS_OPEN | SHELL_CONTROL_BOTH_CHANNELS;
	int result;

	if (stream.running)
		return -EBUSY;
	// through reset first: the module's counters and sequence then start from zero
	board_reg_write(&board_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	if ((result = board_module_release()) != 0 || (result = board_module_ready()) != 0)
		return result;
	if (board_reg_read(&board_module, RM_MAGIC) != RM_MAGIC_VALUE)
		return -ENODEV;
	for (int i = 0; i < setup->parameter_count; i++)
		board_reg_write(&board_module, setup->offsets[i], setup->values[i]);

	stream.frame_bytes = board_reg_read(&board_module, RM_FRAME_BYTES);
	if (stream.frame_bytes < FRAME_BYTES_MIN || stream.frame_bytes > HW_FRAME_BYTES_MAX || stream.frame_bytes % 8)
		return -EINVAL;
	board_reg_write(&board_shell, SHELL_EGRESS_FRAME_BYTES, stream.frame_bytes);
	board_reg_write(&stream.dma, DMA_CONTROL, 0);
	board_reg_write(&stream.dma, DMA_CONTROL, DMA_CONTROL_ENABLE);
	stream.queued_count = 0;
	stream.next_slot = 0;
	queue_transfers();
	if (stream.queued_count == 0) {
		stop_dma();
		return -EIO;
	}

	// start order: egress gate, module, then ingress gate, so no input beat arrives at an idle module
	board_reg_write(&board_shell, SHELL_CONTROL, open_egress);
	if (board_reg_read(&board_shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_BAD_SIZE) {
		board_reg_write(&board_shell, SHELL_CONTROL, 0);
		stop_dma();
		return -EINVAL;
	}
	board_reg_write(&board_module, RM_CONTROL, RM_CONTROL_RUN);
	if (board_reg_read(&board_module, RM_STATUS) & RM_STATUS_ERROR) {
		board_reg_write(&board_shell, SHELL_CONTROL, 0);
		stop_dma();
		return -EINVAL;
	}
	board_reg_write(&board_shell, SHELL_CONTROL, open_egress | SHELL_CONTROL_INGRESS_OPEN);
	stream.running = true;
	*frame_bytes = stream.frame_bytes;
	return 0;
}

int hw_stream_stop(void)
{
	const uint32_t open_egress = SHELL_CONTROL_EGRESS_OPEN | SHELL_CONTROL_BOTH_CHANNELS;
	bool idle = false;
	int waited;

	if (!stream.running)
		return 0;
	board_reg_write(&board_shell, SHELL_CONTROL, open_egress);
	if (board_module_ready() == 0) {
		board_reg_write(&board_module, RM_CONTROL, 0);
		// the DMA keeps taking frames meanwhile: a frame waiting at the gate must leave before the module can idle
		for (waited = 0; waited < QUIESCE_TIMEOUT_MS && !idle; waited++) {
			if (board_module_ready() != 0)
				break;
			idle = board_reg_read(&board_module, RM_STATUS) & RM_STATUS_IDLE;
			if (finished_slot() >= 0)
				queue_transfers();
			if (!idle)
				board_sleep_ms();
		}
	}
	if (!idle) {
		// a module that will not idle is cut off: reset also decouples it and closes both gates
		board_reg_write(&board_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
		stop_dma();
		board_module_release();
		return -ETIMEDOUT;
	}
	board_reg_write(&board_shell, SHELL_CONTROL, 0);
	for (waited = 0; waited < EGRESS_CLOSE_TIMEOUT_MS; waited++) {
		if (!(board_reg_read(&board_shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_ACTIVE))
			break;
		board_sleep_ms();
	}
	// the DMA goes last: stopped earlier, a frame still closing at the gate would wait forever
	stop_dma();
	return 0;
}

int hw_stream_next_frame(const uint8_t **frame)
{
	int slot;

	if (!stream.running)
		return 0;
	if (board_reg_read(&board_shell, SHELL_STATUS) & SHELL_STATUS_EGRESS_FAULT)
		return -EIO;
	slot = finished_slot();
	if (slot < 0)
		return 0;
	queue_transfers();
	*frame = (const uint8_t *)stream.memory.words + (size_t)slot * HW_FRAME_BYTES_MAX;
	return 1;
}
