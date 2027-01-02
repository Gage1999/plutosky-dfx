/*
 * Core logic for the recorder
 * A web thread creates a recording and allocates its ring. The recording's own thread starts the
 * capture when the download begins, collects filled blocks at real-time priority, finds gaps in the
 * capture counters and decides when the recording ends. The download's web thread sends each block
 * and hands it back to the DMA. All three share one lock; the ring's blocks are never copied
 */
#include "capture.h"

#include <ctype.h>
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "hw.h"
#include "hwthread.h"
#include "mode.h"
#include "ws.h"

#define BLOCK_COUNT 64u
#define BLOCK_BYTES (8u << 20)
// free blocks kept for the DMA: at 61.44 MSPS four give the capture thread 136 ms to stop it
#define RESERVE_BLOCKS 4u
#define ARMED_TIMEOUT_MS 10000
// how long the capture thread waits for a block before it reads the counters and its requests again
#define WAIT_MS 20
// how long a gap may take to end, and its block to fill, before the capture stops anyway
#define GAP_SETTLE_MS 2500
#define DESCRIPTION_MAX 200
#define FILE_NAME_MAX 120
#define REALTIME_PRIORITY 50
// times of the latest block releases, for the free blocks at a gap: a gap is found within a block of it
#define RELEASE_HISTORY 256
#define FULL_SCALE 2048
#define NOT_KNOWN UINT64_MAX

#ifdef CAPTURE_FORCE_GAP
// a test build: a recording runs on past the reserve until the ring runs out, so its gap can be checked
static const bool force_gap = true;
#else
static const bool force_gap = false;
#endif

enum state { STATE_ARMED, STATE_RECORDING, STATE_DRAINING, STATE_DONE };
enum end_reason { END_NONE, END_STOPPED, END_LIMIT, END_BUFFER_FULL, END_SAMPLES_LOST, END_CLIENT_CLOSED,
		  END_NOT_DOWNLOADED, END_FAULT };
enum loss_cause { LOSS_NONE, LOSS_RING_EXHAUSTED, LOSS_REFILL_LATE, LOSS_MEMORY_SLOW };

static const char *const state_names[] = {"armed", "recording", "draining", "done"};
static const char *const end_names[] = {NULL, "stopped", "limit", "buffer_full", "samples_lost", "client_closed",
					"not_downloaded", "fault"};
static const char *const loss_names[] = {NULL, "ring_exhausted", "refill_late", "memory_slow"};

struct filled_block {
	unsigned index;
	uint32_t bytes;
};

/* The radio, the loaded module and the switch count at one moment, read on the hardware thread */
struct moment {
	bool radio_read;
	struct hw_radio radio;
	struct hw_static_id static_id;
	char module[32];
	unsigned transition_id;
};

struct recording {
	unsigned id;
	enum state state;
	enum end_reason end_reason;
	enum loss_cause loss_cause;
	bool has_client_time;
	int64_t client_time_ms;
	uint64_t max_samples;
	char description[DESCRIPTION_MAX + 1];
	char file_name[FILE_NAME_MAX + 1];
	struct moment created, started, ended;
	struct hw_capture_ring ring;
	uint32_t ring_setup_ms;
	uint64_t created_ns, started_ns;
	// blocks filled and checked against the counters but not yet sent, oldest first
	struct filled_block filled[HW_CAPTURE_BLOCKS_MAX];
	unsigned filled_first, filled_count;
	// samples in published blocks, the sample the file ends at once known, and bytes sent
	uint64_t samples, end_sample, sent_bytes;
	// blocks handed to the DMA and taken from it, with the times of the latest releases and takes
	uint64_t enqueued, dequeued, releases;
	uint64_t release_ns[RELEASE_HISTORY];
	uint64_t dequeue_ns[HW_CAPTURE_BLOCKS_MAX];
	uint64_t lost_samples, lost_at, dropped_no_block, dropped_memory;
	// the gap's length is final: a reading showed the capture taking samples again
	bool gap_counted;
	bool sender_attached, sender_done, client_closed, stop_requested;
	char *metadata;
	pthread_t thread;
	bool thread_started;
};

static const struct manifest *manifest;
static bool supported;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed;
// two records: the latest recording, and the one a new request fills before it replaces it
static struct recording slots[2];
static struct recording *latest;
static unsigned next_id = 1;
static bool creating, shutting_down;

static uint64_t now_ns(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint64_t)now.tv_sec * 1000000000u + (uint64_t)now.tv_nsec;
}

void capture_init(const struct manifest *dfx_manifest)
{
	pthread_condattr_t attributes;

	manifest = dfx_manifest;
	pthread_condattr_init(&attributes);
	pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
	pthread_cond_init(&changed, &attributes);
	pthread_condattr_destroy(&attributes);
	supported = hw_capture_available();
}

bool capture_supported(void)
{
	return supported;
}

bool capture_holds_radio(void)
{
	bool holds;

	pthread_mutex_lock(&lock);
	holds = creating || (latest && latest->state != STATE_DONE);
	pthread_mutex_unlock(&lock);
	return holds;
}

static void read_moment_job(void *argument)
{
	struct moment *moment = argument;
	struct hw_module_id id;
	struct mode_view mode;

	moment->radio_read = hw_read_radio(&moment->radio) == 0;
	hw_read_static_id(&moment->static_id);
	snprintf(moment->module, sizeof(moment->module), "none");
	if (hw_read_module_id(&id) == 0) {
		const struct manifest_module *entry = manifest_find_by_id(manifest, id.module_id);

		snprintf(moment->module, sizeof(moment->module), "%s", entry ? entry->name : "unknown");
	}
	mode_get_view(&mode);
	moment->transition_id = mode.transition_id;
}

/* Read a moment; false when the hardware thread stayed busy too long and nothing was read */
static bool read_moment(struct moment *moment)
{
	memset(moment, 0, sizeof(*moment));
	snprintf(moment->module, sizeof(moment->module), "unknown");
	return hwthread_call_within(read_moment_job, moment, HWTHREAD_QUEUE_LIMIT_MS);
}

/* A value in millions with up to three decimals and no trailing zeros, as file names show rates */
static void format_millions(char *text, size_t size, int64_t value)
{
	char *end;

	snprintf(text, size, "%.3f", (double)value / 1e6);
	end = text + strlen(text) - 1;
	while (*end == '0')
		*end-- = '\0';
	if (*end == '.')
		*end = '\0';
}

static void format_utc(char *text, size_t size, int64_t ms, bool compact)
{
	time_t seconds = (time_t)(ms / 1000);
	struct tm utc;
	char whole[32];

	gmtime_r(&seconds, &utc);
	strftime(whole, sizeof(whole), compact ? "%Y%m%dT%H%M%SZ" : "%Y-%m-%dT%H:%M:%S", &utc);
	if (compact)
		snprintf(text, size, "%s", whole);
	else
		snprintf(text, size, "%s.%03dZ", whole, (int)(ms % 1000));
}

/* Parse an ISO 8601 UTC time such as 2026-11-30T21:20:05.123Z into milliseconds since 1970 */
static bool parse_client_time(const char *text, int64_t *ms)
{
	int year, month, day, hour, minute, second, used = 0, fraction = 0, digits = 0;
	const char *rest;
	struct tm utc = {0};
	time_t seconds;

	if (sscanf(text, "%4d-%2d-%2dT%2d:%2d:%2d%n", &year, &month, &day, &hour, &minute, &second, &used) != 6 ||
	    used != 19)
		return false;
	rest = text + used;
	if (*rest == '.') {
		for (rest++; isdigit((unsigned char)*rest); rest++) {
			if (digits < 3) {
				fraction = fraction * 10 + (*rest - '0');
				digits++;
			}
		}
		if (digits == 0)
			return false;
		for (; digits < 3; digits++)
			fraction *= 10;
	}
	if (strcmp(rest, "Z") != 0 || year < 1970 || month < 1 || month > 12 || day < 1 || hour > 23 || minute > 59 ||
	    second > 59)
		return false;
	utc.tm_year = year - 1900;
	utc.tm_mon = month - 1;
	utc.tm_mday = day;
	utc.tm_hour = hour;
	utc.tm_min = minute;
	utc.tm_sec = second;
	seconds = timegm(&utc);
	// timegm moves a day past the month's end into the next month, which marks it as not a date
	if (seconds == (time_t)-1 || utc.tm_mday != day || utc.tm_mon != month - 1)
		return false;
	*ms = (int64_t)seconds * 1000 + fraction;
	return true;
}

/* A name every laptop's file system takes, and never a path; it goes in a quoted header field as it is */
static bool valid_file_name(const char *name)
{
	size_t length = strlen(name);

	if (length == 0 || length > FILE_NAME_MAX || name[0] == '.' || name[0] == ' ')
		return false;
	for (const char *at = name; *at; at++) {
		if (*at < 0x20 || *at > 0x7E || strchr("\\/:*?\"<>|", *at))
			return false;
	}
	return true;
}

static bool parse_request(const cJSON *body, struct recording *recording, struct api_error *error)
{
	const cJSON *item;

	cJSON_ArrayForEach(item, body) {
		if (strcmp(item->string, "client_time") == 0) {
			if (!cJSON_IsString(item) || !parse_client_time(item->valuestring, &recording->client_time_ms)) {
				api_error_set(error, 400, "invalid_value", "client_time",
					      "client_time must be a UTC time such as 2026-11-30T21:20:05.123Z");
				return false;
			}
			recording->has_client_time = true;
		} else if (strcmp(item->string, "max_samples") == 0) {
			int64_t value;

			if (!api_parse_integer(item, &value, error))
				return false;
			if (value < 0) {
				api_error_set(error, 400, "out_of_range", "max_samples", "max_samples must be 0 or more");
				return false;
			}
			recording->max_samples = (uint64_t)value;
		} else if (strcmp(item->string, "description") == 0) {
			bool printable = cJSON_IsString(item) && strlen(item->valuestring) <= DESCRIPTION_MAX;

			for (const char *at = printable ? item->valuestring : ""; *at; at++)
				printable = printable && *at >= 0x20 && *at <= 0x7E;
			if (!printable) {
				api_error_set(error, 400, "invalid_value", "description",
					      "description must be at most 200 printable characters");
				return false;
			}
			snprintf(recording->description, sizeof(recording->description), "%s", item->valuestring);
		} else if (strcmp(item->string, "file_name") == 0) {
			if (!cJSON_IsString(item) || !valid_file_name(item->valuestring)) {
				api_error_set(error, 400, "invalid_value", "file_name",
					      "file_name must be a plain name of at most 120 characters");
				return false;
			}
			snprintf(recording->file_name, sizeof(recording->file_name), "%s", item->valuestring);
		} else {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a capture setting", item->string);
			return false;
		}
	}
	return true;
}

/* Name the recording by its date, frequency and rate, unless the request named it */
static void name_file(struct recording *recording)
{
	char time_text[24], frequency[24], rate[24];

	if (recording->file_name[0])
		return;
	if (!recording->has_client_time) {
		snprintf(recording->file_name, sizeof(recording->file_name), "plutosky-capture-%u", recording->id);
		return;
	}
	format_utc(time_text, sizeof(time_text), recording->client_time_ms, true);
	format_millions(frequency, sizeof(frequency), recording->created.radio.center_frequency_hz);
	format_millions(rate, sizeof(rate), recording->created.radio.sample_rate_sps);
	snprintf(recording->file_name, sizeof(recording->file_name), "plutosky-%s-%sMHz-%sMsps", time_text, frequency,
		 rate);
}

/* The samples the file holds or will hold, as far as known now; call under the lock */
static uint64_t file_samples(const struct recording *recording)
{
	return recording->end_sample < recording->samples ? recording->end_sample : recording->samples;
}

/* The capture object of a recording; call under the lock */
static cJSON *recording_json(const struct recording *recording)
{
	cJSON *object = cJSON_CreateObject();
	uint64_t captured_bytes = file_samples(recording) * HW_CAPTURE_BYTES_PER_SAMPLE;
	bool sending = recording->state == STATE_RECORDING || recording->state == STATE_DRAINING;
	char url[64];

	cJSON_AddNumberToObject(object, "capture_id", recording->id);
	cJSON_AddStringToObject(object, "state", state_names[recording->state]);
	cJSON_AddStringToObject(object, "file_name", recording->file_name);
	snprintf(url, sizeof(url), "/api/v1/captures/%u/data", recording->id);
	cJSON_AddStringToObject(object, "data_url", url);
	snprintf(url, sizeof(url), "/api/v1/captures/%u/meta", recording->id);
	cJSON_AddStringToObject(object, "meta_url", url);
	cJSON_AddNumberToObject(object, "center_frequency_hz", (double)recording->created.radio.center_frequency_hz);
	cJSON_AddNumberToObject(object, "sample_rate_sps", (double)recording->created.radio.sample_rate_sps);
	cJSON_AddNumberToObject(object, "max_samples", (double)recording->max_samples);
	cJSON_AddNumberToObject(object, "samples", (double)file_samples(recording));
	cJSON_AddNumberToObject(object, "sent_bytes", (double)recording->sent_bytes);
	cJSON_AddNumberToObject(object, "ring_bytes", (double)recording->ring.block_count * recording->ring.block_bytes);
	cJSON_AddNumberToObject(object, "ring_used_bytes",
				sending && captured_bytes > recording->sent_bytes ? (double)(captured_bytes - recording->sent_bytes) : 0);
	cJSON_AddNumberToObject(object, "ring_setup_ms", recording->ring_setup_ms);
	cJSON_AddNumberToObject(object, "lost_samples", (double)recording->lost_samples);
	if (recording->loss_cause != LOSS_NONE)
		cJSON_AddStringToObject(object, "loss_cause", loss_names[recording->loss_cause]);
	else
		cJSON_AddNullToObject(object, "loss_cause");
	cJSON_AddBoolToObject(object, "ended_early",
			      recording->end_reason == END_BUFFER_FULL || recording->end_reason == END_SAMPLES_LOST ||
				      recording->end_reason == END_CLIENT_CLOSED || recording->end_reason == END_FAULT);
	if (recording->state == STATE_DONE && recording->end_reason != END_NONE)
		cJSON_AddStringToObject(object, "end_reason", end_names[recording->end_reason]);
	else
		cJSON_AddNullToObject(object, "end_reason");
	return object;
}

cJSON *capture_to_json(void)
{
	cJSON *object;

	pthread_mutex_lock(&lock);
	object = latest ? recording_json(latest) : cJSON_CreateNull();
	pthread_mutex_unlock(&lock);
	return object;
}

/* Send a capture event with the recording's present state */
static void publish(void)
{
	cJSON *event = cJSON_CreateObject();

	cJSON_AddStringToObject(event, "type", "capture");
	cJSON_AddItemToObject(event, "capture", capture_to_json());
	ws_broadcast_event(event);
}

static cJSON *metadata_json(const struct recording *recording)
{
	cJSON *root = cJSON_CreateObject();
	cJSON *global = cJSON_AddObjectToObject(root, "global");
	cJSON *extensions = cJSON_AddArrayToObject(global, "core:extensions");
	cJSON *extension = cJSON_CreateObject();
	cJSON *captures = cJSON_AddArrayToObject(root, "captures");
	cJSON *segment = cJSON_CreateObject();
	const struct hw_radio *radio = &recording->created.radio;
	char text[48];

	cJSON_AddStringToObject(global, "core:datatype", "ci16_le");
	cJSON_AddNumberToObject(global, "core:sample_rate", (double)radio->sample_rate_sps);
	cJSON_AddStringToObject(global, "core:version", "1.0.0");
	cJSON_AddNumberToObject(global, "core:num_channels", 1);
	cJSON_AddStringToObject(global, "core:hw", "PlutoSky: AD9363 RX1, xc7z020");
	cJSON_AddStringToObject(global, "core:recorder", "plutosky-service " SERVICE_BUILD_ID);
	if (recording->description[0])
		cJSON_AddStringToObject(global, "core:description", recording->description);
	cJSON_AddStringToObject(extension, "name", "plutosky");
	cJSON_AddStringToObject(extension, "version", "1.0.0");
	cJSON_AddBoolToObject(extension, "optional", true);
	cJSON_AddItemToArray(extensions, extension);
	cJSON_AddNumberToObject(global, "plutosky:full_scale", FULL_SCALE);
	cJSON_AddNumberToObject(global, "plutosky:rf_bandwidth_hz", (double)radio->rf_bandwidth_hz);
	cJSON_AddStringToObject(global, "plutosky:gain_mode", radio->gain_mode);
	cJSON_AddNumberToObject(global, "plutosky:gain_db_start", recording->started.radio.gain_db);
	cJSON_AddNumberToObject(global, "plutosky:gain_db_end", recording->ended.radio.gain_db);
	snprintf(text, sizeof(text), "%.8s", recording->created.static_id.commit);
	cJSON_AddStringToObject(global, "plutosky:static_commit", text);
	cJSON_AddStringToObject(global, "plutosky:module_start", recording->started.module);
	cJSON_AddStringToObject(global, "plutosky:module_end", recording->ended.module);
	cJSON_AddNumberToObject(global, "plutosky:module_switches",
				recording->ended.transition_id - recording->started.transition_id);
	cJSON_AddNumberToObject(global, "plutosky:samples", (double)(recording->sent_bytes / HW_CAPTURE_BYTES_PER_SAMPLE));
	cJSON_AddNumberToObject(global, "plutosky:lost_samples", (double)recording->lost_samples);
	if (recording->loss_cause != LOSS_NONE) {
		cJSON_AddStringToObject(global, "plutosky:loss_cause", loss_names[recording->loss_cause]);
		cJSON_AddNumberToObject(global, "plutosky:lost_at_sample", (double)recording->lost_at);
	} else {
		cJSON_AddNullToObject(global, "plutosky:loss_cause");
		cJSON_AddNullToObject(global, "plutosky:lost_at_sample");
	}
	cJSON_AddNumberToObject(global, "plutosky:dropped_no_block", (double)recording->dropped_no_block);
	cJSON_AddNumberToObject(global, "plutosky:dropped_block_in_progress", (double)recording->dropped_memory);
	cJSON_AddBoolToObject(global, "plutosky:ended_early",
			      recording->end_reason == END_BUFFER_FULL || recording->end_reason == END_SAMPLES_LOST ||
				      recording->end_reason == END_CLIENT_CLOSED || recording->end_reason == END_FAULT);
	cJSON_AddStringToObject(global, "plutosky:end_reason", end_names[recording->end_reason]);
	cJSON_AddStringToObject(global, "plutosky:time_source",
				recording->has_client_time ? "laptop clock at POST, plus the time to the first sample"
							   : "none: no client_time was sent");

	cJSON_AddNumberToObject(segment, "core:sample_start", 0);
	cJSON_AddNumberToObject(segment, "core:frequency", (double)radio->center_frequency_hz);
	if (recording->has_client_time) {
		int64_t elapsed_ms = recording->started_ns > recording->created_ns
					     ? (int64_t)((recording->started_ns - recording->created_ns) / 1000000u)
					     : 0;

		format_utc(text, sizeof(text), recording->client_time_ms + elapsed_ms, false);
		cJSON_AddStringToObject(segment, "core:datetime", text);
	}
	cJSON_AddItemToArray(captures, segment);
	cJSON_AddArrayToObject(root, "annotations");
	return root;
}

static void set_realtime(bool on)
{
	struct sched_param priority = {.sched_priority = on ? REALTIME_PRIORITY : 0};
	static bool warned;
	int result = pthread_setschedparam(pthread_self(), on ? SCHED_FIFO : SCHED_OTHER, &priority);

	if (result != 0 && on && !warned) {
		warned = true;
		fprintf(stderr, "capture: running without real-time priority: %s\n", strerror(result));
	}
}

/*
 * Blocks the DMA had queued when a gap that fell on a block boundary began, from the time the last
 * block before it was taken and the times blocks were handed back; call under the lock
 */
static uint64_t queued_at_gap(const struct recording *recording, uint64_t gap_at)
{
	uint64_t block_samples = recording->ring.block_bytes / HW_CAPTURE_BYTES_PER_SAMPLE;
	uint64_t blocks_before = gap_at / block_samples;
	uint64_t gap_ns, released = recording->releases, enqueued;

	if (blocks_before == 0 || blocks_before > recording->dequeued ||
	    blocks_before + HW_CAPTURE_BLOCKS_MAX <= recording->dequeued)
		return 0;
	gap_ns = recording->dequeue_ns[(blocks_before - 1) % HW_CAPTURE_BLOCKS_MAX];
	for (uint64_t i = recording->releases; i > 0 && recording->releases - i < RELEASE_HISTORY; i--) {
		if (recording->release_ns[(i - 1) % RELEASE_HISTORY] <= gap_ns)
			break;
		released--;
	}
	enqueued = recording->ring.block_count + released;
	return enqueued > blocks_before ? enqueued - blocks_before : 0;
}

/* Record a gap's position, size and cause, and end the file at the last sample before it; call under the lock */
static void note_gap(struct recording *recording, const struct hw_capture_counters *counters)
{
	recording->lost_at = counters->gap_at;
	// the refused counts run on through any later gap, so the first reading after the capture resumed is kept
	if (!recording->gap_counted) {
		recording->dropped_no_block = counters->refused_no_block;
		recording->dropped_memory = counters->refused_memory;
		recording->lost_samples = counters->refused_no_block + counters->refused_memory;
		recording->gap_counted = counters->accepted > counters->gap_at;
	}
	if (recording->dropped_memory > recording->dropped_no_block)
		recording->loss_cause = LOSS_MEMORY_SLOW;
	else
		recording->loss_cause = queued_at_gap(recording, counters->gap_at) > 0 ? LOSS_REFILL_LATE : LOSS_RING_EXHAUSTED;
	if (recording->end_sample > counters->gap_at)
		recording->end_sample = counters->gap_at;
}

/*
 * The capture loop, at real-time priority: take filled blocks, check them against the counters,
 * publish them to the sender and decide when the recording ends. No allocation and no hardware thread
 */
static enum end_reason collect(struct recording *recording)
{
	const uint64_t block_samples = recording->ring.block_bytes / HW_CAPTURE_BYTES_PER_SAMPLE;
	struct filled_block taken[HW_CAPTURE_BLOCKS_MAX];
	uint64_t taken_ns[HW_CAPTURE_BLOCKS_MAX];
	struct hw_capture_counters counters = {0};
	uint64_t blocks = 0, stop_after = 0, gap_deadline = 0;
	enum end_reason reason = END_NONE;

	while (reason == END_NONE) {
		unsigned count = 0, index;
		uint32_t bytes;
		int result = hw_capture_next_block(WAIT_MS, &index, &bytes);
		bool gap;

		// every filled block is taken before the free count below is trusted
		while (result == 1) {
			if (bytes != recording->ring.block_bytes || count == HW_CAPTURE_BLOCKS_MAX) {
				result = -EIO;
				break;
			}
			taken[count] = (struct filled_block){index, bytes};
			taken_ns[count++] = now_ns();
			result = hw_capture_next_block(0, &index, &bytes);
		}
		// a block is published only after a snapshot taken once it was full: a gap inside it shows there
		if (result >= 0 && hw_capture_read_counters(&counters) != 0)
			result = -EIO;

		// the sender reads end_sample under this lock, so a cut set here holds before it sees the blocks
		pthread_mutex_lock(&lock);
		for (unsigned i = 0; i < count; i++) {
			recording->filled[(recording->filled_first + recording->filled_count) % HW_CAPTURE_BLOCKS_MAX] = taken[i];
			recording->filled_count++;
			recording->dequeue_ns[recording->dequeued % HW_CAPTURE_BLOCKS_MAX] = taken_ns[i];
			recording->dequeued++;
			recording->samples += block_samples;
		}
		blocks += count;
		gap = result >= 0 && counters.gap_seen;
		if (gap)
			note_gap(recording, &counters);
		if (result < 0) {
			reason = END_FAULT;
		} else if (gap) {
			if (gap_deadline == 0)
				gap_deadline = now_ns() + (uint64_t)GAP_SETTLE_MS * 1000000u;
			// ended when the DMA takes samples again and the block holding the gap is full; the test
			// build also waits for the block after it, whose first sample it logs
			if ((counters.accepted > counters.gap_at &&
			     recording->samples >= counters.gap_at + (force_gap ? 1u : 0u)) ||
			    now_ns() >= gap_deadline)
				reason = END_SAMPLES_LOST;
		} else if (recording->client_closed) {
			reason = END_CLIENT_CLOSED;
		} else if (shutting_down) {
			reason = END_STOPPED;
		} else if (recording->max_samples && recording->samples >= recording->max_samples) {
			reason = END_LIMIT;
			recording->end_sample = recording->max_samples;
		} else if (recording->stop_requested) {
			// the block being filled when the stop came is the last
			if (stop_after == 0)
				stop_after = blocks + 1;
			if (blocks >= stop_after)
				reason = END_STOPPED;
		} else if (!force_gap && recording->enqueued - recording->dequeued <= RESERVE_BLOCKS + 1) {
			// the DMA holds the block it fills and the free ones: at the reserve the one being filled is dropped
			reason = END_BUFFER_FULL;
		}
		if (count)
			pthread_cond_broadcast(&changed);
		pthread_mutex_unlock(&lock);
	}
	return reason;
}

/* Test build: log the first sample after a gap that fell on a block boundary, for a check against the loopback count */
static void log_sample_after_gap(const struct recording *recording)
{
	const uint64_t block_samples = recording->ring.block_bytes / HW_CAPTURE_BYTES_PER_SAMPLE;
	uint64_t first_held, block;
	const int16_t *sample = NULL;

	pthread_mutex_lock(&lock);
	first_held = recording->dequeued - recording->filled_count;
	block = recording->lost_at / block_samples;
	// a held block is not back with the DMA, so its samples stay as they were filled
	if (recording->lost_samples && recording->lost_at % block_samples == 0 && block >= first_held &&
	    block < recording->dequeued) {
		unsigned slot = (recording->filled_first + (unsigned)(block - first_held)) % HW_CAPTURE_BLOCKS_MAX;

		sample = (const int16_t *)recording->ring.blocks[recording->filled[slot].index];
	}
	if (sample)
		printf("capture test: gap at sample %llu, %llu lost, first sample after it I %d Q %d\n",
		       (unsigned long long)recording->lost_at, (unsigned long long)recording->lost_samples, sample[0],
		       sample[1]);
	else
		printf("capture test: no block after a gap is held\n");
	pthread_mutex_unlock(&lock);
	fflush(stdout);
}

static void end_without_data(struct recording *recording, enum end_reason reason)
{
	pthread_mutex_lock(&lock);
	recording->end_reason = reason;
	recording->end_sample = 0;
	pthread_mutex_unlock(&lock);
}

/* Start the capture once the download has begun, collect it, stop it; the reason it ended in the recording */
static void record(struct recording *recording)
{
	enum end_reason reason;
	int result;

	if (!read_moment(&recording->started))
		recording->started.radio = recording->created.radio;
	result = hw_capture_start();
	pthread_mutex_lock(&lock);
	recording->started_ns = now_ns();
	if (result == 0)
		recording->state = STATE_RECORDING;
	pthread_mutex_unlock(&lock);
	if (result != 0) {
		fprintf(stderr, "capture: the capture did not start: %s\n", strerror(-result));
		end_without_data(recording, END_FAULT);
		return;
	}
	publish();

	set_realtime(true);
	reason = collect(recording);
	set_realtime(false);
	if (force_gap)
		log_sample_after_gap(recording);
	result = hw_capture_stop();

	pthread_mutex_lock(&lock);
	recording->end_reason = reason;
	if (recording->end_sample > recording->samples)
		recording->end_sample = recording->samples;
	pthread_mutex_unlock(&lock);
	if (result != 0)
		fprintf(stderr, "capture: the capture did not stop cleanly: %s\n", strerror(-result));
}

static void *recording_thread(void *argument)
{
	struct recording *recording = argument;
	struct timespec deadline;
	cJSON *metadata;
	bool attached;

	clock_gettime(CLOCK_MONOTONIC, &deadline);
	deadline.tv_sec += ARMED_TIMEOUT_MS / 1000;
	pthread_mutex_lock(&lock);
	while (!recording->sender_attached && !recording->stop_requested && !shutting_down &&
	       pthread_cond_timedwait(&changed, &lock, &deadline) != ETIMEDOUT)
		;
	attached = recording->sender_attached && !recording->stop_requested && !shutting_down;
	pthread_mutex_unlock(&lock);

	if (attached)
		record(recording);
	else
		end_without_data(recording, recording->sender_attached || recording->stop_requested || shutting_down
						    ? END_STOPPED
						    : END_NOT_DOWNLOADED);

	pthread_mutex_lock(&lock);
	recording->state = STATE_DRAINING;
	pthread_cond_broadcast(&changed);
	pthread_mutex_unlock(&lock);
	if (attached)
		publish();

	// the download sends what the ring holds, and only then is the ring freed
	pthread_mutex_lock(&lock);
	while (recording->sender_attached && !recording->sender_done && !recording->client_closed)
		pthread_cond_wait(&changed, &lock);
	pthread_mutex_unlock(&lock);
	if (!read_moment(&recording->ended))
		recording->ended.radio = recording->started.radio;
	hw_capture_close_ring();

	pthread_mutex_lock(&lock);
	// a download that did not take the whole file ends as closed, whatever stopped the capture
	if (recording->client_closed &&
	    recording->sent_bytes < recording->end_sample * HW_CAPTURE_BYTES_PER_SAMPLE) {
		recording->end_reason = END_CLIENT_CLOSED;
	}
	if (recording->end_reason == END_NONE)
		recording->end_reason = END_FAULT;
	recording->filled_count = 0;
	metadata = metadata_json(recording);
	recording->metadata = cJSON_Print(metadata);
	cJSON_Delete(metadata);
	recording->state = STATE_DONE;
	pthread_cond_broadcast(&changed);
	pthread_mutex_unlock(&lock);
	publish();
	return NULL;
}

/* Wait for a finished recording's thread and drop its metadata, so its record can be filled again */
static void release_record(struct recording *recording)
{
	if (recording->thread_started)
		pthread_join(recording->thread, NULL);
	recording->thread_started = false;
	free(recording->metadata);
	recording->metadata = NULL;
}

cJSON *capture_create(const cJSON *request, struct api_error *error)
{
	struct recording *recording;
	uint64_t setup_started;
	cJSON *reply;
	int result;

	if (!supported) {
		api_error_set(error, 501, "not_implemented", NULL, "this static design has no capture path");
		return NULL;
	}
	pthread_mutex_lock(&lock);
	if (creating || shutting_down || (latest && latest->state != STATE_DONE)) {
		pthread_mutex_unlock(&lock);
		api_error_set(error, 409, "busy", NULL, "a recording is already running");
		return NULL;
	}
	// from here the radio is held: a radio change queued after this point is refused
	creating = true;
	recording = latest == &slots[0] ? &slots[1] : &slots[0];
	pthread_mutex_unlock(&lock);

	// the latest record stays readable, so only its thread is joined; the other record is not reachable
	if (latest && latest->thread_started) {
		pthread_join(latest->thread, NULL);
		latest->thread_started = false;
	}
	release_record(recording);
	memset(recording, 0, sizeof(*recording));
	recording->end_sample = NOT_KNOWN;
	if (!parse_request(request, recording, error))
		goto refused;
	if (!read_moment(&recording->created) || !recording->created.radio_read) {
		api_error_set(error, 409, "busy", NULL, "busy with a decoder switch, try again");
		goto refused;
	}
	recording->started = recording->created;
	setup_started = now_ns();
	result = hw_capture_open_ring(BLOCK_COUNT, BLOCK_BYTES, &recording->ring);
	if (result != 0) {
		api_error_set(error, result == -EBUSY ? 409 : 500, result == -EBUSY ? "busy" : "hardware_error", NULL,
			      "the capture ring could not be set up: %s", strerror(-result));
		goto refused;
	}
	recording->ring_setup_ms = (uint32_t)((now_ns() - setup_started) / 1000000u);
	recording->enqueued = recording->ring.block_count;
	printf("capture: ring of %u x %u bytes set up in %u ms\n", recording->ring.block_count,
	       recording->ring.block_bytes, recording->ring_setup_ms);
	fflush(stdout);

	pthread_mutex_lock(&lock);
	recording->id = next_id++;
	recording->state = STATE_ARMED;
	recording->created_ns = now_ns();
	name_file(recording);
	if (pthread_create(&recording->thread, NULL, recording_thread, recording) != 0) {
		pthread_mutex_unlock(&lock);
		hw_capture_close_ring();
		api_error_set(error, 500, "internal", NULL, "could not start the recording's thread");
		goto refused;
	}
	recording->thread_started = true;
	latest = recording;
	creating = false;
	pthread_cond_broadcast(&changed);
	reply = cJSON_CreateObject();
	cJSON_AddItemToObject(reply, "capture", recording_json(recording));
	pthread_mutex_unlock(&lock);
	publish();
	return reply;

refused:
	pthread_mutex_lock(&lock);
	creating = false;
	pthread_cond_broadcast(&changed);
	pthread_mutex_unlock(&lock);
	return NULL;
}

/* The latest recording if it has this ID; call under the lock */
static struct recording *find(unsigned id, struct api_error *error)
{
	if (!latest || latest->id != id) {
		api_error_set(error, 404, "not_found", NULL, "no capture %u: only the latest is kept", id);
		return NULL;
	}
	return latest;
}

cJSON *capture_get(unsigned id, struct api_error *error)
{
	struct recording *recording;
	cJSON *reply = NULL;

	pthread_mutex_lock(&lock);
	if ((recording = find(id, error)) != NULL) {
		reply = cJSON_CreateObject();
		cJSON_AddItemToObject(reply, "capture", recording_json(recording));
	}
	pthread_mutex_unlock(&lock);
	return reply;
}

cJSON *capture_stop(unsigned id, struct api_error *error)
{
	struct recording *recording;
	cJSON *reply = NULL;

	pthread_mutex_lock(&lock);
	if ((recording = find(id, error)) != NULL) {
		if (recording->state == STATE_ARMED || recording->state == STATE_RECORDING) {
			recording->stop_requested = true;
			pthread_cond_broadcast(&changed);
		}
		reply = cJSON_CreateObject();
		cJSON_AddItemToObject(reply, "capture", recording_json(recording));
	}
	pthread_mutex_unlock(&lock);
	return reply;
}

/* Hand a sent block back to the DMA while the capture runs, and note when, for the cause of a later gap */
static void give_back(struct recording *recording, unsigned index)
{
	bool running;

	pthread_mutex_lock(&lock);
	running = recording->state == STATE_RECORDING;
	pthread_mutex_unlock(&lock);
	if (!running || hw_capture_release_block(index) != 0)
		return;
	pthread_mutex_lock(&lock);
	recording->enqueued++;
	recording->release_ns[recording->releases % RELEASE_HISTORY] = now_ns();
	recording->releases++;
	pthread_mutex_unlock(&lock);
}

bool capture_send_data(struct mg_connection *connection, unsigned id, struct api_error *error)
{
	struct recording *recording;
	char file_name[FILE_NAME_MAX + 1];
	bool sent_all = true;

	pthread_mutex_lock(&lock);
	if ((recording = find(id, error)) == NULL) {
		pthread_mutex_unlock(&lock);
		return false;
	}
	if (recording->sender_attached) {
		pthread_mutex_unlock(&lock);
		api_error_set(error, 409, "busy", NULL, "the recording is already being downloaded");
		return false;
	}
	if (recording->state != STATE_ARMED || recording->stop_requested) {
		pthread_mutex_unlock(&lock);
		api_error_set(error, 409, "wrong_state", NULL, "a recording's download can only start while it is armed");
		return false;
	}
	recording->sender_attached = true;
	snprintf(file_name, sizeof(file_name), "%s", recording->file_name);
	pthread_cond_broadcast(&changed);
	pthread_mutex_unlock(&lock);

	mg_printf(connection,
		  "HTTP/1.1 200 OK\r\n"
		  "Content-Type: application/octet-stream\r\n"
		  "Content-Disposition: attachment; filename=\"%s.sigmf-data\"\r\n"
		  "Transfer-Encoding: chunked\r\n"
		  "Cache-Control: no-store\r\n"
		  "Connection: close\r\n\r\n",
		  file_name);
	for (;;) {
		struct filled_block block;
		uint64_t limit, bytes;

		pthread_mutex_lock(&lock);
		while (recording->filled_count == 0 && recording->state <= STATE_RECORDING && !shutting_down)
			pthread_cond_wait(&changed, &lock);
		if (shutting_down || recording->filled_count == 0) {
			sent_all = !shutting_down;
			pthread_mutex_unlock(&lock);
			break;
		}
		block = recording->filled[recording->filled_first];
		// the end may still be unknown: then only a sample limit can cut the block
		limit = recording->end_sample != NOT_KNOWN ? recording->end_sample
			: recording->max_samples ? recording->max_samples : NOT_KNOWN;
		limit = limit == NOT_KNOWN ? NOT_KNOWN : limit * HW_CAPTURE_BYTES_PER_SAMPLE;
		bytes = limit <= recording->sent_bytes ? 0 : limit - recording->sent_bytes;
		bytes = bytes < block.bytes ? bytes : block.bytes;
		pthread_mutex_unlock(&lock);

		if (bytes > 0 && mg_send_chunk(connection, (const char *)recording->ring.blocks[block.index],
					       (unsigned)bytes) < 0) {
			sent_all = false;
			break;
		}
		pthread_mutex_lock(&lock);
		recording->filled_first = (recording->filled_first + 1) % HW_CAPTURE_BLOCKS_MAX;
		recording->filled_count--;
		recording->sent_bytes += bytes;
		pthread_mutex_unlock(&lock);
		give_back(recording, block.index);
	}
	if (sent_all && mg_send_chunk(connection, "", 0) < 0)
		sent_all = false;

	pthread_mutex_lock(&lock);
	if (sent_all)
		recording->sender_done = true;
	else
		recording->client_closed = true;
	pthread_cond_broadcast(&changed);
	pthread_mutex_unlock(&lock);
	return true;
}

char *capture_metadata(unsigned id, char *file_name, size_t size, struct api_error *error)
{
	struct recording *recording;
	char *text = NULL;

	pthread_mutex_lock(&lock);
	if ((recording = find(id, error)) != NULL) {
		if (recording->state != STATE_DONE || !recording->metadata) {
			api_error_set(error, 409, "wrong_state", NULL, "the metadata is ready once the recording is done");
		} else {
			text = strdup(recording->metadata);
			snprintf(file_name, size, "%s", recording->file_name);
			if (!text)
				api_error_set(error, 500, "internal", NULL, "out of memory");
		}
	}
	pthread_mutex_unlock(&lock);
	return text;
}

void capture_shutdown(void)
{
	struct recording *recording;

	pthread_mutex_lock(&lock);
	shutting_down = true;
	pthread_cond_broadcast(&changed);
	while (creating)
		pthread_cond_wait(&changed, &lock);
	recording = latest;
	pthread_mutex_unlock(&lock);
	// joined only: web threads may still read the record until the server stops
	if (recording && recording->thread_started)
		pthread_join(recording->thread, NULL);
}
