/*
 * Board hardware layer, capture part: the recorder's ring of DMA blocks on the radio's capture device,
 * driven through the IIO DMA buffer's block calls, and the capture counters beside the DMA through UIO
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include "hw.h"
#include "hw_board.h"

#define IIO_DEVICES "/sys/bus/iio/devices"
#define CAPTURE_DEVICE_NAME "cf-ad9361-lpc"

// the ADI kernel's block calls for IIO DMA buffers, from include/linux/iio/buffer_impl.h, which it does not export
struct iio_block_request {
	uint32_t type, size, count, id;
};

struct iio_block {
	uint32_t id, size, bytes_used, type, flags, offset;
	uint64_t timestamp;
};

_Static_assert(sizeof(struct iio_block) == 32, "the ioctl numbers encode the kernel's struct size");

#define IIO_BLOCK_ALLOC_IOCTL _IOWR('i', 0xa0, struct iio_block_request)
#define IIO_BLOCK_FREE_IOCTL _IO('i', 0xa1)
#define IIO_BLOCK_QUERY_IOCTL _IOWR('i', 0xa2, struct iio_block)
#define IIO_BLOCK_ENQUEUE_IOCTL _IOWR('i', 0xa3, struct iio_block)
#define IIO_BLOCK_DEQUEUE_IOCTL _IOWR('i', 0xa4, struct iio_block)

#define COUNTERS_MAGIC 0x00u
#define COUNTERS_VERSION 0x04u
#define COUNTERS_CONTROL 0x08u
#define COUNTERS_STATUS 0x0Cu
#define COUNTERS_WIN_ACCEPTED 0x28u
#define COUNTERS_WIN_REFUSED_NO_BLOCK 0x30u
#define COUNTERS_WIN_REFUSED_MEMORY 0x38u
#define COUNTERS_WIN_GAP_AT 0x40u
#define COUNTERS_MAGIC_VALUE 0x544E4350u
#define COUNTERS_VERSION_MAJOR 1u
#define COUNTERS_SNAPSHOT (1u << 0)
#define COUNTERS_ARM (1u << 1)
#define COUNTERS_DISARM (1u << 2)
#define COUNTERS_STATUS_BUSY (1u << 0)
#define COUNTERS_STATUS_STARTED (1u << 9)
#define COUNTERS_STATUS_GAP_SEEN (1u << 10)
#define COUNTERS_STATUS_GAP_MEMORY (1u << 11)
// a counted beat is one 64-bit DMA word: two RX1 samples of 16-bit I and Q
#define SAMPLES_PER_BEAT 2u
// a command's handshake takes a few clock cycles: polled this many times before the waits sleep
#define COMMAND_SPINS 1000
#define COMMAND_TIMEOUT_MS 10

static struct uio_map counters = {.fd = -1};
static bool available;
static char device_dir[288], device_node[288];

static struct {
	int fd;
	unsigned block_count;
	uint32_t block_bytes;
	void *maps[HW_CAPTURE_BLOCKS_MAX];
	bool running;
} ring = {.fd = -1};

/* Find the capture device's sysfs directory and device node; -ENOENT if the kernel has none */
static int find_device(void)
{
	DIR *directory = opendir(IIO_DEVICES);
	struct dirent *entry;
	char path[320], name[64];
	int result = -ENOENT;

	if (!directory)
		return -errno;
	while ((entry = readdir(directory)) != NULL) {
		if (strncmp(entry->d_name, "iio:device", 10) != 0 || strlen(entry->d_name) > 32)
			continue;
		snprintf(path, sizeof(path), IIO_DEVICES "/%s/name", entry->d_name);
		if (board_read_text(path, name, sizeof(name)) != 0 || strcmp(name, CAPTURE_DEVICE_NAME) != 0)
			continue;
		snprintf(device_dir, sizeof(device_dir), IIO_DEVICES "/%s", entry->d_name);
		snprintf(device_node, sizeof(device_node), "/dev/%s", entry->d_name);
		result = 0;
		break;
	}
	closedir(directory);
	return result;
}

static int device_write(const char *file, const char *text)
{
	char path[352];

	snprintf(path, sizeof(path), "%s/%s", device_dir, file);
	return board_write_text(path, text);
}

void board_capture_open(void)
{
	if (find_device() != 0 || board_uio_open("capture-counters", 0, true, &counters) != 0) {
		fprintf(stderr, "board: the static design has no capture counters or capture device\n");
		board_uio_close(&counters);
		return;
	}
	if (board_reg_read(&counters, COUNTERS_MAGIC) != COUNTERS_MAGIC_VALUE ||
	    (board_reg_read(&counters, COUNTERS_VERSION) >> 8 & 0xFF) != COUNTERS_VERSION_MAJOR) {
		fprintf(stderr, "board: the capture counters do not answer with the expected magic and version\n");
		board_uio_close(&counters);
		return;
	}
	// a service that died recording left the buffer on: it would fill, and hold, every queued block
	if (device_write("buffer/enable", "0") != 0)
		fprintf(stderr, "board: cannot switch the capture buffer off\n");
	available = true;
}

void board_capture_close(void)
{
	hw_capture_close_ring();
	available = false;
	board_uio_close(&counters);
}

bool hw_capture_available(void)
{
	return available;
}

/* Enable RX1's I and Q, voltage0 and voltage1, and no other channel */
static int select_rx1(void)
{
	char path[352];
	DIR *directory;
	struct dirent *entry;
	int result = 0;

	snprintf(path, sizeof(path), "%s/scan_elements", device_dir);
	if (!(directory = opendir(path)))
		return -errno;
	while (result == 0 && (entry = readdir(directory)) != NULL) {
		size_t length = strlen(entry->d_name);
		char file[300];

		if (length < 4 || strcmp(entry->d_name + length - 3, "_en") != 0)
			continue;
		snprintf(file, sizeof(file), "scan_elements/%s", entry->d_name);
		result = device_write(file, "0");
	}
	closedir(directory);
	if (result == 0)
		result = device_write("scan_elements/in_voltage0_en", "1");
	if (result == 0)
		result = device_write("scan_elements/in_voltage1_en", "1");
	return result;
}

int hw_capture_open_ring(unsigned block_count, uint32_t block_bytes, struct hw_capture_ring *out)
{
	struct iio_block_request request;
	char text[32];
	int result;

	if (!available)
		return -ENODEV;
	if (ring.fd >= 0)
		return -EBUSY;
	block_bytes -= block_bytes % (HW_CAPTURE_BYTES_PER_SAMPLE * SAMPLES_PER_BEAT);
	if (block_count == 0 || block_count > HW_CAPTURE_BLOCKS_MAX || block_bytes == 0)
		return -EINVAL;
	// channels and length can change only while the buffer is off
	snprintf(text, sizeof(text), "%u", block_bytes / HW_CAPTURE_BYTES_PER_SAMPLE);
	if ((result = device_write("buffer/enable", "0")) != 0 || (result = select_rx1()) != 0 ||
	    (result = device_write("buffer/length", text)) != 0)
		return result;

	ring.fd = open(device_node, O_RDWR | O_NONBLOCK | O_CLOEXEC);
	if (ring.fd < 0)
		return -errno;
	request = (struct iio_block_request){.size = block_bytes, .count = block_count};
	if (ioctl(ring.fd, IIO_BLOCK_ALLOC_IOCTL, &request) != 0) {
		result = -errno;
		hw_capture_close_ring();
		return result;
	}
	// the kernel allocates what the pool can supply and reports how many it made
	ring.block_count = request.count;
	if (request.count != block_count || request.size != block_bytes) {
		hw_capture_close_ring();
		return -ENOMEM;
	}
	ring.block_bytes = block_bytes;
	for (unsigned i = 0; i < block_count; i++) {
		struct iio_block block = {.id = i};

		if (ioctl(ring.fd, IIO_BLOCK_QUERY_IOCTL, &block) != 0) {
			result = -errno;
			hw_capture_close_ring();
			return result;
		}
		ring.maps[i] = mmap(NULL, block.size, PROT_READ, MAP_SHARED, ring.fd, block.offset);
		if (ring.maps[i] == MAP_FAILED) {
			result = -errno;
			ring.maps[i] = NULL;
			hw_capture_close_ring();
			return result;
		}
	}
	memset(out, 0, sizeof(*out));
	out->block_count = block_count;
	out->block_bytes = block_bytes;
	for (unsigned i = 0; i < block_count; i++)
		out->blocks[i] = ring.maps[i];
	return 0;
}

void hw_capture_close_ring(void)
{
	if (ring.fd < 0)
		return;
	hw_capture_stop();
	for (unsigned i = 0; i < HW_CAPTURE_BLOCKS_MAX; i++) {
		if (ring.maps[i])
			munmap(ring.maps[i], ring.block_bytes);
		ring.maps[i] = NULL;
	}
	ioctl(ring.fd, IIO_BLOCK_FREE_IOCTL);
	close(ring.fd);
	ring.fd = -1;
	ring.block_count = 0;
}

/* Send one command to the counters and wait for the snapshot it takes; -ETIMEDOUT if it never comes */
static int counters_command(uint32_t command)
{
	uint32_t status, count;

	for (int spin = 0, waited = 0; board_reg_read(&counters, COUNTERS_STATUS) & COUNTERS_STATUS_BUSY; spin++) {
		if (spin < COMMAND_SPINS)
			continue;
		if (++waited > COMMAND_TIMEOUT_MS)
			return -ETIMEDOUT;
		board_sleep_ms();
	}
	count = board_reg_read(&counters, COUNTERS_STATUS) >> 16;
	// a command written while BUSY is dropped by the counters, so BUSY must be clear here
	board_reg_write(&counters, COUNTERS_CONTROL, command);
	for (int spin = 0, waited = 0;; spin++) {
		status = board_reg_read(&counters, COUNTERS_STATUS);
		if (!(status & COUNTERS_STATUS_BUSY) && status >> 16 != count)
			return 0;
		if (spin < COMMAND_SPINS)
			continue;
		if (++waited > COMMAND_TIMEOUT_MS)
			return -ETIMEDOUT;
		board_sleep_ms();
	}
}

int hw_capture_start(void)
{
	int result;

	if (ring.fd < 0)
		return -ENODEV;
	if (ring.running)
		return -EBUSY;
	for (unsigned i = 0; i < ring.block_count; i++) {
		struct iio_block block = {.id = i};

		if (ioctl(ring.fd, IIO_BLOCK_ENQUEUE_IOCTL, &block) != 0)
			return -errno;
	}
	if ((result = counters_command(COUNTERS_ARM)) != 0 || (result = device_write("buffer/enable", "1")) != 0)
		return result;
	ring.running = true;
	return 0;
}

int hw_capture_stop(void)
{
	int frozen, stopped;

	if (!ring.running)
		return 0;
	// frozen first: refusals after the DMA stops would otherwise count as a gap
	frozen = counters_command(COUNTERS_DISARM);
	stopped = device_write("buffer/enable", "0");
	ring.running = false;
	return frozen != 0 ? frozen : stopped;
}

int hw_capture_next_block(unsigned timeout_ms, unsigned *index, uint32_t *bytes)
{
	struct iio_block block = {0};
	struct pollfd wait = {.fd = ring.fd, .events = POLLIN};

	if (ring.fd < 0)
		return -ENODEV;
	if (ioctl(ring.fd, IIO_BLOCK_DEQUEUE_IOCTL, &block) != 0) {
		if (errno != EAGAIN)
			return -errno;
		if (timeout_ms == 0)
			return 0;
		if (poll(&wait, 1, (int)timeout_ms) < 0)
			return errno == EINTR ? 0 : -errno;
		if (ioctl(ring.fd, IIO_BLOCK_DEQUEUE_IOCTL, &block) != 0)
			return errno == EAGAIN ? 0 : -errno;
	}
	if (block.id >= ring.block_count)
		return -EIO;
	*index = block.id;
	*bytes = block.bytes_used;
	return 1;
}

int hw_capture_release_block(unsigned index)
{
	struct iio_block block = {.id = index};

	if (ring.fd < 0 || index >= ring.block_count)
		return -EINVAL;
	return ioctl(ring.fd, IIO_BLOCK_ENQUEUE_IOCTL, &block) == 0 ? 0 : -errno;
}

static uint64_t snapshot64(uint32_t offset)
{
	return (uint64_t)board_reg_read(&counters, offset + 4) << 32 | board_reg_read(&counters, offset);
}

int hw_capture_read_counters(struct hw_capture_counters *out)
{
	uint32_t status;
	int result;

	memset(out, 0, sizeof(*out));
	if (!available)
		return -ENODEV;
	if ((result = counters_command(COUNTERS_SNAPSHOT)) != 0)
		return result;
	status = board_reg_read(&counters, COUNTERS_STATUS);
	out->started = status & COUNTERS_STATUS_STARTED;
	out->gap_seen = status & COUNTERS_STATUS_GAP_SEEN;
	out->gap_memory = status & COUNTERS_STATUS_GAP_MEMORY;
	out->accepted = snapshot64(COUNTERS_WIN_ACCEPTED) * SAMPLES_PER_BEAT;
	out->refused_no_block = snapshot64(COUNTERS_WIN_REFUSED_NO_BLOCK) * SAMPLES_PER_BEAT;
	out->refused_memory = snapshot64(COUNTERS_WIN_REFUSED_MEMORY) * SAMPLES_PER_BEAT;
	out->gap_at = snapshot64(COUNTERS_WIN_GAP_AT) * SAMPLES_PER_BEAT;
	return 0;
}
