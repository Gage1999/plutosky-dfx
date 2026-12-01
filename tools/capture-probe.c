/*
 * Capture probe: measures the board's raw IQ capture path, one stage at a time
 * Reads RX1 from cf-ad9361-lpc through libiio for a set time; the copy stage also copies every block into a
 * RAM ring, and the send stage sends that ring over TCP to one client.  The soak stage keeps both going
 * without end: the ring wraps and the sender skips ahead to the newest data when it falls behind.  Prints one JSON line with the
 * throughput, the core's overflow flag, pattern errors, the longest time a block was held and CPU use
 * With --pattern the ADI core loops a counting pattern from its TX DMA back into RX1 inside the FPGA, so
 * each block is checked against the count; it refuses to run unless TX is powered down and fully attenuated
 * The pattern stage only runs that loopback, reading nothing, while another program such as the device
 * service captures RX1; it ends on SIGINT or SIGTERM, or after --seconds
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <getopt.h>
#include <iio.h>
#include <inttypes.h>
#include <netinet/in.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define RX_DEVICE "cf-ad9361-lpc"
#define TX_DEVICE "cf-ad9361-dds-core-lpc"
#define PHY_DEVICE "ad9361-phy"
// direct_reg_access reaches the FPGA core, not the AD9363, only with this bit set
#define CORE_REGISTER 0x80000000u
#define REG_STATUS 0x88u
#define STATUS_OVERFLOW 0x4u
#define STATUS_UNDERFLOW 0x1u
#define REG_CHAN_CNTRL_3(channel) (0x418u + 0x40u * (channel))
#define DATA_SEL_MASK 0xFu
#define DATA_SEL_LOOPBACK 0x1u
// twice the prime 2^19 - 1: a skip of any number of power-of-two blocks moves the count, so it shows
#define PATTERN_PERIOD 1048574u
#define SAMPLE_MASK 0xFFFu
#define TX_ATTENUATION_MIN_DB -89.0
#define BYTES_PER_SAMPLE 4u
#define SEND_CHUNK_BYTES (1u << 20)
#define OVERFLOW_POLL_NS 250000000ull

enum stage { STAGE_DMA, STAGE_COPY, STAGE_SEND, STAGE_SOAK, STAGE_PATTERN };

// what a full ring does: end the capture, drop everything unsent, or drop the oldest half
enum ring_full { RING_STOP, RING_OVERWRITE, RING_SKIP };

struct options {
	enum stage stage;
	double seconds;
	unsigned block_samples, kernel_blocks, ring_mib, port;
	const char *bind_address;
	bool pattern, check_all, realtime;
};

struct pattern_check {
	bool started;
	uint32_t expected;
	uint64_t errors, first_block, first_offset;
	uint32_t first_got, first_expected;
};

// the RAM ring between capture and send: head and tail count bytes since the start
struct ring {
	uint8_t *data;
	uint64_t size, head, tail, peak;
	bool capture_done, send_failed;
	int socket;
	uint64_t sent, skipped;
	double send_started, send_ended;
	pthread_mutex_t lock;
	pthread_cond_t changed;
};

static volatile sig_atomic_t stop_requested;

static void on_signal(int number)
{
	(void)number;
	stop_requested = 1;
}

static double now_seconds(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

static void fail(const char *message)
{
	fprintf(stderr, "capture-probe: %s\n", message);
	exit(2);
}

/* Busy and total jiffies of all cores, from the first line of /proc/stat */
static void read_cpu(uint64_t *busy, uint64_t *total)
{
	unsigned long long user, nice, system, idle, iowait, irq, softirq, steal;
	FILE *file = fopen("/proc/stat", "r");

	*busy = *total = 0;
	if (!file)
		return;
	if (fscanf(file, "cpu %llu %llu %llu %llu %llu %llu %llu %llu", &user, &nice, &system, &idle, &iowait, &irq,
		   &softirq, &steal) == 8) {
		*busy = user + nice + system + irq + softirq + steal;
		*total = *busy + idle + iowait;
	}
	fclose(file);
}

static double process_cpu_seconds(void)
{
	struct rusage usage;

	getrusage(RUSAGE_SELF, &usage);
	return (double)usage.ru_utime.tv_sec + (double)usage.ru_utime.tv_usec / 1e6 + (double)usage.ru_stime.tv_sec +
	       (double)usage.ru_stime.tv_usec / 1e6;
}

/* True when a buffer of this process is mapped from an IIO device, which is libiio's zero-copy path */
static bool iio_mapped(void)
{
	char line[512];
	bool found = false;
	FILE *file = fopen("/proc/self/maps", "r");

	if (!file)
		return false;
	while (!found && fgets(line, sizeof(line), file))
		found = strstr(line, "iio:device") != NULL;
	fclose(file);
	return found;
}

static uint32_t pattern_value(const int16_t *sample)
{
	return ((uint32_t)sample[1] & SAMPLE_MASK) << 12 | ((uint32_t)sample[0] & SAMPLE_MASK);
}

/* Compare one sample with the count; a mismatch is counted and the count follows the data from there */
static void check_sample(struct pattern_check *check, const int16_t *sample, uint64_t block, uint64_t offset)
{
	uint32_t got = pattern_value(sample);

	if (check->started && got != check->expected) {
		if (check->errors++ == 0) {
			check->first_block = block;
			check->first_offset = offset;
			check->first_got = got;
			check->first_expected = check->expected;
		}
	}
	check->started = true;
	check->expected = (got + 1) % PATTERN_PERIOD;
}

/* Check a block: every sample, or only its first and last, which a lost, repeated or shifted block breaks */
static void check_block(struct pattern_check *check, const uint8_t *start, uint64_t samples, uint64_t block,
			bool all)
{
	const int16_t *first = (const int16_t *)start;

	if (all) {
		for (uint64_t i = 0; i < samples; i++)
			check_sample(check, first + 2 * i, block, i);
		return;
	}
	check_sample(check, first, block, 0);
	if (samples > 1) {
		check->expected = (check->expected + (uint32_t)(samples - 2)) % PATTERN_PERIOD;
		check_sample(check, first + 2 * (samples - 1), block, samples - 1);
	}
}

static void *send_thread(void *argument)
{
	struct ring *ring = argument;

	pthread_mutex_lock(&ring->lock);
	ring->send_started = now_seconds();
	for (;;) {
		uint64_t offset, length, from;
		ssize_t sent;

		while (ring->head == ring->tail && !ring->capture_done)
			pthread_cond_wait(&ring->changed, &ring->lock);
		if (ring->head == ring->tail)
			break;
		from = ring->tail;
		offset = from % ring->size;
		length = ring->head - from;
		if (length > ring->size - offset)
			length = ring->size - offset;
		if (length > SEND_CHUNK_BYTES)
			length = SEND_CHUNK_BYTES;
		pthread_mutex_unlock(&ring->lock);
		sent = send(ring->socket, ring->data + offset, length, 0);
		pthread_mutex_lock(&ring->lock);
		if (sent <= 0) {
			ring->send_failed = true;
			break;
		}
		// a skip moved the tail while this chunk was sent, and the new tail stands
		if (ring->tail == from)
			ring->tail += (uint64_t)sent;
		ring->sent += (uint64_t)sent;
		pthread_cond_broadcast(&ring->changed);
	}
	ring->send_ended = now_seconds();
	pthread_mutex_unlock(&ring->lock);
	shutdown(ring->socket, SHUT_WR);
	return NULL;
}

/* Copy a block into the ring; false when it does not fit and full means stop, as a full buffer would */
static bool ring_put(struct ring *ring, const uint8_t *data, uint64_t length, enum ring_full full)
{
	uint64_t offset, first;

	pthread_mutex_lock(&ring->lock);
	if (full == RING_STOP && ring->size - (ring->head - ring->tail) < length) {
		pthread_mutex_unlock(&ring->lock);
		return false;
	}
	pthread_mutex_unlock(&ring->lock);
	offset = ring->head % ring->size;
	first = length < ring->size - offset ? length : ring->size - offset;
	memcpy(ring->data + offset, data, first);
	memcpy(ring->data, data + first, length - first);
	pthread_mutex_lock(&ring->lock);
	ring->head += length;
	if (full == RING_OVERWRITE)
		ring->tail = ring->head;
	if (full == RING_SKIP && ring->head - ring->tail > ring->size / 2) {
		ring->skipped += ring->head - ring->size / 4 - ring->tail;
		ring->tail = ring->head - ring->size / 4;
	}
	if (ring->head - ring->tail > ring->peak)
		ring->peak = ring->head - ring->tail;
	pthread_cond_broadcast(&ring->changed);
	pthread_mutex_unlock(&ring->lock);
	return true;
}

static int accept_client(const char *address, unsigned port)
{
	struct sockaddr_in local;
	int listener = socket(AF_INET, SOCK_STREAM, 0), client, one = 1, buffer = 4 << 20;

	memset(&local, 0, sizeof(local));
	local.sin_family = AF_INET;
	local.sin_port = htons((uint16_t)port);
	if (listener < 0 || inet_pton(AF_INET, address, &local.sin_addr) != 1)
		fail("cannot make the listening socket");
	setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	if (bind(listener, (struct sockaddr *)&local, sizeof(local)) != 0 || listen(listener, 1) != 0)
		fail("cannot listen on the given address and port");
	fprintf(stderr, "capture-probe: listening on %s:%u\n", address, port);
	client = accept(listener, NULL, NULL);
	close(listener);
	if (client < 0)
		fail("no client connected");
	setsockopt(client, SOL_SOCKET, SO_SNDBUF, &buffer, sizeof(buffer));
	return client;
}

/* TX must be powered down and fully attenuated before the loopback pattern runs: the DAC sends it too */
static void require_quiet_tx(struct iio_device *phy)
{
	struct iio_channel *lo = iio_device_find_channel(phy, "altvoltage1", true);
	struct iio_channel *tx0 = iio_device_find_channel(phy, "voltage0", true);
	struct iio_channel *tx1 = iio_device_find_channel(phy, "voltage1", true);
	long long powerdown = 0;
	double gain0 = 0, gain1 = 0;

	if (!lo || !tx0 || !tx1 || iio_channel_attr_read_longlong(lo, "powerdown", &powerdown) != 0 ||
	    iio_channel_attr_read_double(tx0, "hardwaregain", &gain0) != 0 ||
	    iio_channel_attr_read_double(tx1, "hardwaregain", &gain1) != 0)
		fail("cannot read the TX state");
	if (powerdown != 1 || gain0 > TX_ATTENUATION_MIN_DB || gain1 > TX_ATTENUATION_MIN_DB)
		fail("TX is not powered down and fully attenuated; the pattern would be transmitted");
}

/* A cyclic TX buffer holding the count, I in the low 12 bits and Q in the next 12 */
static struct iio_buffer *start_pattern(struct iio_device *tx)
{
	struct iio_channel *i = iio_device_find_channel(tx, "voltage0", true);
	struct iio_channel *q = iio_device_find_channel(tx, "voltage1", true);
	struct iio_buffer *buffer;
	ptrdiff_t step;
	uint8_t *first_i, *first_q;

	if (!i || !q)
		fail("the TX device has no voltage0 and voltage1");
	iio_channel_enable(i);
	iio_channel_enable(q);
	buffer = iio_device_create_buffer(tx, PATTERN_PERIOD, true);
	if (!buffer)
		fail("cannot create the TX pattern buffer");
	step = iio_buffer_step(buffer);
	first_i = iio_buffer_first(buffer, i);
	first_q = iio_buffer_first(buffer, q);
	// the DAC takes bits 15:4 of each word
	for (uint32_t n = 0; n < PATTERN_PERIOD; n++) {
		*(int16_t *)(first_i + n * step) = (int16_t)((n & SAMPLE_MASK) << 4);
		*(int16_t *)(first_q + n * step) = (int16_t)(((n >> 12) & SAMPLE_MASK) << 4);
	}
	if (iio_buffer_push(buffer) < 0)
		fail("cannot push the TX pattern buffer");
	return buffer;
}

static void set_loopback(struct iio_device *rx, const uint32_t *saved, bool on)
{
	for (unsigned channel = 0; channel < 2; channel++) {
		uint32_t value = on ? (saved[channel] & ~DATA_SEL_MASK) | DATA_SEL_LOOPBACK : saved[channel];

		if (iio_device_reg_write(rx, CORE_REGISTER | REG_CHAN_CNTRL_3(channel), value) != 0)
			fprintf(stderr, "capture-probe: cannot write the data select of channel %u\n", channel);
	}
}

static bool overflow_set(struct iio_device *rx)
{
	uint32_t status = 0;

	return iio_device_reg_read(rx, CORE_REGISTER | REG_STATUS, &status) == 0 && (status & STATUS_OVERFLOW);
}

static void usage(void)
{
	fprintf(stderr,
		"usage: capture-probe --stage dma|copy|send|soak|pattern [--seconds S] [--pattern] [--check-all]\n"
		"                     [--block-samples N] [--kernel-blocks K] [--ring-mib M] [--realtime]\n"
		"                     [--bind ADDRESS --port P]   (send and soak stages)\n");
	exit(2);
}

static void parse(int argc, char **argv, struct options *options)
{
	static const struct option long_options[] = {
		{"stage", required_argument, NULL, 's'},	 {"seconds", required_argument, NULL, 't'},
		{"pattern", no_argument, NULL, 'p'},		 {"check-all", no_argument, NULL, 'a'},
		{"block-samples", required_argument, NULL, 'b'}, {"kernel-blocks", required_argument, NULL, 'k'},
		{"ring-mib", required_argument, NULL, 'r'},	 {"bind", required_argument, NULL, 'i'},
		{"port", required_argument, NULL, 'o'},		 {"realtime", no_argument, NULL, 'f'},
		{NULL, 0, NULL, 0},
	};
	int option;

	// blocks of 4 MiB: the DMA engine holds only a few transfers, so its slack is a few blocks' time
	*options = (struct options){.stage = STAGE_DMA, .seconds = 10, .block_samples = 1048576, .kernel_blocks = 8,
				    .ring_mib = 512};
	while ((option = getopt_long(argc, argv, "", long_options, NULL)) != -1) {
		switch (option) {
		case 's':
			if (strcmp(optarg, "dma") == 0)
				options->stage = STAGE_DMA;
			else if (strcmp(optarg, "copy") == 0)
				options->stage = STAGE_COPY;
			else if (strcmp(optarg, "send") == 0)
				options->stage = STAGE_SEND;
			else if (strcmp(optarg, "soak") == 0)
				options->stage = STAGE_SOAK;
			else if (strcmp(optarg, "pattern") == 0)
				options->stage = STAGE_PATTERN;
			else
				usage();
			break;
		case 't':
			options->seconds = atof(optarg);
			break;
		case 'p':
			options->pattern = true;
			break;
		case 'a':
			options->check_all = true;
			break;
		case 'b':
			options->block_samples = (unsigned)strtoul(optarg, NULL, 0);
			break;
		case 'k':
			options->kernel_blocks = (unsigned)strtoul(optarg, NULL, 0);
			break;
		case 'r':
			options->ring_mib = (unsigned)strtoul(optarg, NULL, 0);
			break;
		case 'i':
			options->bind_address = optarg;
			break;
		case 'o':
			options->port = (unsigned)strtoul(optarg, NULL, 0);
			break;
		case 'f':
			options->realtime = true;
			break;
		default:
			usage();
		}
	}
	if (options->seconds <= 0 || options->block_samples == 0 || options->kernel_blocks == 0 ||
	    ((options->stage == STAGE_SEND || options->stage == STAGE_SOAK) && (!options->bind_address || options->port == 0)))
		usage();
	if (options->stage == STAGE_PATTERN)
		options->pattern = true;
}

/*
 * The pattern stage: loop the count into RX1 until a signal or the time is up, then put the data select
 * back. Leaves the RX device alone, so another program can capture meanwhile
 */
static int run_pattern(const struct options *options, struct iio_device *rx, struct iio_device *tx,
		       struct iio_device *phy, long long sample_rate)
{
	struct iio_buffer *tx_buffer;
	uint32_t saved_select[2] = {0, 0}, tx_status = 0;
	double started;
	bool tx_underflow = false;

	require_quiet_tx(phy);
	for (unsigned channel = 0; channel < 2; channel++)
		if (iio_device_reg_read(rx, CORE_REGISTER | REG_CHAN_CNTRL_3(channel), &saved_select[channel]) != 0)
			fail("cannot read the RX data select");
	tx_buffer = start_pattern(tx);
	iio_device_reg_write(tx, CORE_REGISTER | REG_STATUS, STATUS_UNDERFLOW);
	set_loopback(rx, saved_select, true);
	fprintf(stderr, "capture-probe: pattern running\n");
	started = now_seconds();
	while (!stop_requested && now_seconds() - started < options->seconds)
		usleep(100000);
	if (iio_device_reg_read(tx, CORE_REGISTER | REG_STATUS, &tx_status) == 0)
		tx_underflow = tx_status & STATUS_UNDERFLOW;
	set_loopback(rx, saved_select, false);
	iio_buffer_destroy(tx_buffer);
	printf("{\"stage\": \"pattern\", \"sample_rate\": %lld, \"seconds\": %.3f, \"tx_underflow\": %s}\n", sample_rate,
	       now_seconds() - started, tx_underflow ? "true" : "false");
	return 0;
}

int main(int argc, char **argv)
{
	static const char *stage_names[] = {"dma", "copy", "send", "soak", "pattern"};
	static const enum ring_full ring_full_of[] = {RING_STOP, RING_OVERWRITE, RING_STOP, RING_SKIP, RING_STOP};
	struct options options;
	struct iio_context *context;
	struct iio_device *rx, *tx, *phy;
	struct iio_channel *rx_i, *rx_q, *rate_channel;
	struct iio_buffer *rx_buffer, *tx_buffer = NULL;
	struct pattern_check check = {0};
	struct ring ring = {.socket = -1, .lock = PTHREAD_MUTEX_INITIALIZER, .changed = PTHREAD_COND_INITIALIZER};
	pthread_t sender;
	uint32_t saved_select[2] = {0, 0};
	long long sample_rate = 0;
	uint64_t blocks = 0, samples = 0, samples_timed = 0, busy_before, total_before, busy_after, total_after;
	double started, first_block_at = 0, last_block_at = 0, cpu_before, full_after = -1, overflow_after = -1;
	double next_poll, refill_called, max_hold = 0;
	bool mapped = false, ended_early = false, overflow, tx_underflow = false;
	uint32_t tx_status = 0;
	ssize_t got;

	parse(argc, argv, &options);
	signal(SIGINT, on_signal);
	signal(SIGTERM, on_signal);
	signal(SIGPIPE, SIG_IGN);

	context = iio_create_local_context();
	if (!context)
		fail("cannot open the local IIO context");
	if (iio_context_set_timeout(context, 3000) != 0)
		fail("cannot set the IIO timeout");
	rx = iio_context_find_device(context, RX_DEVICE);
	tx = iio_context_find_device(context, TX_DEVICE);
	phy = iio_context_find_device(context, PHY_DEVICE);
	if (!rx || !tx || !phy)
		fail("the AD9361 IIO devices are missing");
	rate_channel = iio_device_find_channel(phy, "voltage0", false);
	if (!rate_channel || iio_channel_attr_read_longlong(rate_channel, "sampling_frequency", &sample_rate) != 0)
		fail("cannot read the sample rate");
	if (options.stage == STAGE_PATTERN) {
		int status = run_pattern(&options, rx, tx, phy, sample_rate);

		iio_context_destroy(context);
		return status;
	}

	if (options.stage != STAGE_DMA) {
		ring.size = (uint64_t)options.ring_mib << 20;
		ring.data = mmap(NULL, ring.size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1,
				 0);
		if (ring.data == MAP_FAILED)
			fail("cannot map the ring");
		memset(ring.data, 0, ring.size);
	}
	if (options.stage >= STAGE_SEND)
		ring.socket = accept_client(options.bind_address, options.port);

	if (options.pattern) {
		require_quiet_tx(phy);
		for (unsigned channel = 0; channel < 2; channel++)
			if (iio_device_reg_read(rx, CORE_REGISTER | REG_CHAN_CNTRL_3(channel), &saved_select[channel]) != 0)
				fail("cannot read the RX data select");
		tx_buffer = start_pattern(tx);
		// the DDS driver clears the TX flag only when its buffer starts, so it holds for the whole run
		iio_device_reg_write(tx, CORE_REGISTER | REG_STATUS, STATUS_UNDERFLOW);
		set_loopback(rx, saved_select, true);
	}

	for (unsigned i = 0; i < iio_device_get_channels_count(rx); i++)
		iio_channel_disable(iio_device_get_channel(rx, i));
	rx_i = iio_device_find_channel(rx, "voltage0", false);
	rx_q = iio_device_find_channel(rx, "voltage1", false);
	if (!rx_i || !rx_q)
		fail("the RX device has no voltage0 and voltage1");
	iio_channel_enable(rx_i);
	iio_channel_enable(rx_q);
	if (iio_device_set_kernel_buffers_count(rx, options.kernel_blocks) != 0)
		fail("cannot set the kernel block count");
	if (options.stage >= STAGE_SEND && pthread_create(&sender, NULL, send_thread, &ring) != 0)
		fail("cannot start the send thread");
	// after the sender starts, so only the capture loop runs ahead of the network stack, and before the
	// DMA starts: locking the ring takes long enough to lose blocks
	if (options.realtime) {
		struct sched_param priority = {.sched_priority = 50};

		if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0 || sched_setscheduler(0, SCHED_FIFO, &priority) != 0)
			fail("cannot make the capture loop real-time");
	}
	rx_buffer = iio_device_create_buffer(rx, options.block_samples, false);
	if (!rx_buffer)
		fail("cannot create the RX buffer");

	read_cpu(&busy_before, &total_before);
	cpu_before = process_cpu_seconds();
	started = now_seconds();
	next_poll = started;
	while (!stop_requested) {
		uint64_t block_samples;
		const uint8_t *start;
		double now;

		refill_called = now_seconds();
		if (blocks > 0 && refill_called - last_block_at > max_hold)
			max_hold = refill_called - last_block_at;
		got = iio_buffer_refill(rx_buffer);
		now = now_seconds();
		if (got < 0) {
			fprintf(stderr, "capture-probe: refill failed: %s\n", strerror((int)-got));
			break;
		}
		start = iio_buffer_start(rx_buffer);
		block_samples = (uint64_t)got / BYTES_PER_SAMPLE;
		if (blocks == 0) {
			// the flag is set while no transfer is queued, so it is cleared once the DMA runs
			first_block_at = last_block_at = now;
			mapped = iio_mapped();
			iio_device_reg_write(rx, CORE_REGISTER | REG_STATUS, STATUS_OVERFLOW);
		} else {
			samples_timed += block_samples;
			last_block_at = now;
		}
		if (options.pattern)
			check_block(&check, start, block_samples, blocks, options.check_all);
		if (options.stage != STAGE_DMA && !ring_put(&ring, start, (uint64_t)got, ring_full_of[options.stage])) {
			ended_early = true;
			full_after = now - first_block_at;
			break;
		}
		blocks++;
		samples += block_samples;
		if (overflow_after < 0 && blocks > 1 && now >= next_poll) {
			next_poll = now + OVERFLOW_POLL_NS / 1e9;
			if (overflow_set(rx))
				overflow_after = now - first_block_at;
		}
		if (now - started >= options.seconds)
			break;
	}
	overflow = overflow_set(rx);
	if (options.pattern && iio_device_reg_read(tx, CORE_REGISTER | REG_STATUS, &tx_status) == 0)
		tx_underflow = tx_status & STATUS_UNDERFLOW;
	if (overflow && overflow_after < 0)
		overflow_after = last_block_at - first_block_at;
	read_cpu(&busy_after, &total_after);

	if (options.stage >= STAGE_SEND) {
		pthread_mutex_lock(&ring.lock);
		// a soak sends nothing more once the capture ends
		if (options.stage == STAGE_SOAK)
			ring.tail = ring.head;
		ring.capture_done = true;
		pthread_cond_broadcast(&ring.changed);
		pthread_mutex_unlock(&ring.lock);
		pthread_join(sender, NULL);
		close(ring.socket);
	}
	iio_buffer_destroy(rx_buffer);
	if (options.pattern) {
		set_loopback(rx, saved_select, false);
		iio_buffer_destroy(tx_buffer);
	}
	iio_context_destroy(context);

	{
		double timed = last_block_at - first_block_at;
		double cpu = process_cpu_seconds() - cpu_before;
		double span = now_seconds() - started;

		printf("{\"stage\": \"%s\", \"sample_rate\": %lld, \"pattern\": %s, \"check_all\": %s, \"mmap\": %s, "
		       "\"realtime\": %s, "
		       "\"block_samples\": %u, \"kernel_blocks\": %u, \"ring_mib\": %u, "
		       "\"blocks\": %" PRIu64 ", \"samples\": %" PRIu64 ", \"seconds\": %.3f, \"measured_sps\": %.0f, "
		       "\"mb_per_s\": %.2f, \"overflow\": %s, \"overflow_after_s\": %.3f, \"tx_underflow\": %s, "
		       "\"pattern_errors\": %" PRIu64 ", \"first_error_block\": %" PRIu64 ", \"first_error_offset\": %" PRIu64
		       ", \"first_error_got\": %u, \"first_error_expected\": %u, "
		       "\"ended_early\": %s, \"full_after_s\": %.3f, \"ring_peak_mib\": %.1f, "
		       "\"sent_bytes\": %" PRIu64 ", \"skipped_bytes\": %" PRIu64 ", \"send_seconds\": %.3f, \"send_mb_per_s\": %.2f, \"send_failed\": %s, "
		       "\"max_hold_ms\": %.2f, \"queue_ms\": %.2f, "
		       "\"probe_cpu_percent\": %.1f, \"board_cpu_percent\": %.1f}\n",
		       stage_names[options.stage], sample_rate, options.pattern ? "true" : "false",
		       options.check_all ? "true" : "false", mapped ? "true" : "false",
		       options.realtime ? "true" : "false", options.block_samples,
		       options.kernel_blocks, options.ring_mib, blocks, samples, timed,
		       timed > 0 ? (double)samples_timed / timed : 0.0,
		       timed > 0 ? (double)samples_timed * BYTES_PER_SAMPLE / timed / 1e6 : 0.0, overflow ? "true" : "false",
		       overflow_after, tx_underflow ? "true" : "false", check.errors, check.first_block, check.first_offset, check.first_got,
		       check.first_expected, ended_early ? "true" : "false", full_after, (double)ring.peak / (1 << 20),
		       ring.sent, ring.skipped, ring.send_ended - ring.send_started,
		       ring.send_ended > ring.send_started ? (double)ring.sent / (ring.send_ended - ring.send_started) / 1e6
							   : 0.0,
		       ring.send_failed ? "true" : "false", 1e3 * max_hold,
		       sample_rate > 0 ? 1e3 * (options.kernel_blocks - 1) * options.block_samples / (double)sample_rate : 0.0,
		       span > 0 ? 100.0 * cpu / span : 0.0,
		       total_after > total_before ? 100.0 * (double)(busy_after - busy_before) /
							(double)(total_after - total_before)
						  : 0.0);
	}
	return 0;
}
