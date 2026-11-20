/*
 * Core logic for the static spectrum
 * All changes run on the hardware thread; other threads read a copy of the state under a lock
 */
#include "spectrum.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hwthread.h"
#include "profiles.h"
#include "status.h"
#include "stream.h"
#include "ws.h"

#define SPECTRUM_MODULE_ID 3u
// rows taken per poll, so a burst cannot keep queued jobs waiting
#define FRAMES_PER_POLL 8

enum spectrum_state { SPECTRUM_FAILED, SPECTRUM_STOPPED, SPECTRUM_RUNNING };

struct spectrum_view {
	enum spectrum_state state;
	unsigned epoch, frame_bytes;
	bool identified;
	struct hw_module_id id;
	uint32_t parameters[PROFILE_PARAMETER_MAX];
	// why the state is FAILED, or why the last start or run ended; empty when nothing went wrong
	char error[120];
	uint64_t dma_errors;
};

struct job {
	const cJSON *request;
	struct api_error *error;
	cJSON *reply;
};

static const struct profile_info *info;
static pthread_mutex_t view_lock = PTHREAD_MUTEX_INITIALIZER;
static struct spectrum_view view = {.error = "not started"};

static void get_view(struct spectrum_view *copy)
{
	pthread_mutex_lock(&view_lock);
	*copy = view;
	pthread_mutex_unlock(&view_lock);
}

static void set_error(const char *message)
{
	pthread_mutex_lock(&view_lock);
	snprintf(view.error, sizeof(view.error), "%s", message);
	pthread_mutex_unlock(&view_lock);
}

static cJSON *parameters_json(const uint32_t *parameters)
{
	cJSON *object = cJSON_CreateObject();

	for (int i = 0; i < info->parameter_count; i++)
		cJSON_AddNumberToObject(object, info->parameters[i].name, parameters[i]);
	return object;
}

/* Release the spectrum and check that it is the one built with the booted static design; the reason in the view on failure */
static void prove(void)
{
	struct hw_module_id id = {0};
	struct hw_static_id booted = {0};
	char digits[9], message[120] = "";
	int result = hw_spectrum_prepare(&id);
	bool identified = result == 0 || result == -EIO || result == -ETIMEDOUT;

	hw_read_static_id(&booted);
	snprintf(digits, sizeof(digits), "%.8s", booted.commit);
	if (result == -ENODEV)
		snprintf(message, sizeof(message), "the static design has no spectrum that answers");
	else if (result == -EIO || result == -ETIMEDOUT)
		snprintf(message, sizeof(message), "the spectrum failed its self-test");
	else if (result != 0)
		snprintf(message, sizeof(message), "the spectrum could not be released: %s", strerror(-result));
	else if (id.module_id != SPECTRUM_MODULE_ID)
		snprintf(message, sizeof(message), "the spectrum slot answers as module %u", id.module_id);
	else if (id.build_id != (uint32_t)strtoul(digits, NULL, 16))
		snprintf(message, sizeof(message), "the spectrum's build ID %08x is not the static design's", id.build_id);

	pthread_mutex_lock(&view_lock);
	view.identified = identified;
	view.id = id;
	view.state = message[0] ? SPECTRUM_FAILED : SPECTRUM_STOPPED;
	snprintf(view.error, sizeof(view.error), "%s", message);
	pthread_mutex_unlock(&view_lock);
	if (message[0])
		fprintf(stderr, "spectrum: %s\n", message);
}

/* Start the spectrum with the stored parameters under a new epoch; false with the reason in the view */
static bool start(void)
{
	struct hw_stream_setup setup = {.parameter_count = info->parameter_count};
	struct hw_radio radio = {0};
	struct spectrum_view current;
	unsigned frame_bytes = 0;
	cJSON *event;
	int result;

	get_view(&current);
	for (int i = 0; i < info->parameter_count; i++) {
		setup.offsets[i] = info->parameters[i].extension_offset;
		setup.values[i] = current.parameters[i];
	}
	result = hw_spectrum_start(&setup, &frame_bytes);
	if (result != 0) {
		char message[120];

		snprintf(message, sizeof(message),
			 result == -EINVAL ? "the spectrum refused its configuration" : "could not start the spectrum: %s",
			 strerror(-result));
		set_error(message);
		fprintf(stderr, "spectrum: %s\n", message);
		return false;
	}
	pthread_mutex_lock(&view_lock);
	view.state = SPECTRUM_RUNNING;
	view.frame_bytes = frame_bytes;
	view.error[0] = '\0';
	current.epoch = ++view.epoch;
	pthread_mutex_unlock(&view_lock);

	hw_read_radio(&radio);
	event = cJSON_CreateObject();
	cJSON_AddStringToObject(event, "type", "spectrum_epoch");
	cJSON_AddNumberToObject(event, "spectrum_epoch", current.epoch);
	cJSON_AddNumberToObject(event, "module_id", info->module_id);
	cJSON_AddStringToObject(event, "payload_format", info->payload_format);
	cJSON_AddNumberToObject(event, "frame_bytes", frame_bytes);
	cJSON_AddNumberToObject(event, "sample_rate_sps", (double)radio.sample_rate_sps);
	cJSON_AddNumberToObject(event, "center_frequency_hz", (double)radio.center_frequency_hz);
	cJSON_AddItemToObject(event, "parameters", parameters_json(current.parameters));
	ws_begin_spectrum_epoch(event);
	return true;
}

static void stop(const char *reason)
{
	struct spectrum_view current;
	cJSON *event;

	get_view(&current);
	if (current.state != SPECTRUM_RUNNING)
		return;
	pthread_mutex_lock(&view_lock);
	view.state = SPECTRUM_STOPPED;
	pthread_mutex_unlock(&view_lock);
	if (hw_spectrum_stop() != 0)
		fprintf(stderr, "spectrum: it did not go idle and was reset\n");
	event = cJSON_CreateObject();
	cJSON_AddStringToObject(event, "type", "spectrum_end");
	cJSON_AddNumberToObject(event, "spectrum_epoch", current.epoch);
	cJSON_AddStringToObject(event, "reason", reason);
	ws_end_spectrum_epoch(event);
}

static void init_job(void *unused)
{
	(void)unused;
	pthread_mutex_lock(&view_lock);
	for (int i = 0; i < info->parameter_count; i++)
		view.parameters[i] = (uint32_t)info->parameters[i].default_value;
	pthread_mutex_unlock(&view_lock);
	prove();
	if (view.state == SPECTRUM_STOPPED)
		start();
}

void spectrum_init(void)
{
	info = profile_info_find(SPECTRUM_MODULE_ID);
	hwthread_call(init_job, NULL);
}

static void stop_job(void *unused)
{
	(void)unused;
	stop("stopped");
}

void spectrum_shutdown(void)
{
	hwthread_call(stop_job, NULL);
}

bool spectrum_pause(const char *reason)
{
	struct spectrum_view current;

	get_view(&current);
	if (current.state == SPECTRUM_RUNNING)
		stop(reason);
	return current.state == SPECTRUM_RUNNING;
}

void spectrum_resume(void)
{
	start();
}

int spectrum_poll(void)
{
	struct spectrum_view current;

	get_view(&current);
	if (current.state != SPECTRUM_RUNNING)
		return 0;
	for (int i = 0; i < FRAMES_PER_POLL; i++) {
		const uint8_t *frame;
		int result = hw_spectrum_next_frame(&frame);
		bool bad = result < 0 || (result > 0 && !stream_forward_frame(frame, current.frame_bytes,
									      WS_FRAME_TYPE_SPECTRUM, current.epoch));

		if (bad) {
			pthread_mutex_lock(&view_lock);
			view.dma_errors++;
			pthread_mutex_unlock(&view_lock);
		}
		if (result < 0) {
			fprintf(stderr, "spectrum: its output path faulted, spectrum stopped\n");
			stop("fault");
			set_error("the spectrum's output path faulted");
			return 0;
		}
		if (result == 0)
			break;
	}
	return 1;
}

static const char *state_name(enum spectrum_state state)
{
	return state == SPECTRUM_RUNNING ? "RUNNING" : state == SPECTRUM_STOPPED ? "STOPPED" : "FAILED";
}

cJSON *spectrum_to_json(const struct hw_counters *hardware)
{
	struct spectrum_view current;
	cJSON *object = cJSON_CreateObject(), *counters;
	char text[32];

	get_view(&current);
	cJSON_AddStringToObject(object, "state", state_name(current.state));
	cJSON_AddNumberToObject(object, "spectrum_epoch", current.epoch);
	if (current.identified) {
		cJSON_AddNumberToObject(object, "module_id", current.id.module_id);
		snprintf(text, sizeof(text), "%u.%u.%u", current.id.version_major, current.id.version_minor,
			 current.id.version_patch);
		cJSON_AddStringToObject(object, "version", text);
		snprintf(text, sizeof(text), "%u.%u", current.id.abi_major, current.id.abi_minor);
		cJSON_AddStringToObject(object, "rm_abi", text);
		snprintf(text, sizeof(text), "%08x", current.id.build_id);
		cJSON_AddStringToObject(object, "build_id", text);
	} else {
		cJSON_AddNullToObject(object, "module_id");
		cJSON_AddNullToObject(object, "version");
		cJSON_AddNullToObject(object, "rm_abi");
		cJSON_AddNullToObject(object, "build_id");
	}
	cJSON_AddStringToObject(object, "payload_format", info->payload_format);
	cJSON_AddNumberToObject(object, "frame_bytes", current.frame_bytes);
	cJSON_AddItemToObject(object, "parameters", parameters_json(current.parameters));
	if (current.error[0])
		cJSON_AddStringToObject(object, "error", current.error);
	else
		cJSON_AddNullToObject(object, "error");
	counters = cJSON_AddObjectToObject(object, "counters");
	cJSON_AddNumberToObject(counters, "input_samples", (double)hardware->input_samples);
	cJSON_AddNumberToObject(counters, "output_frames", (double)hardware->output_frames);
	cJSON_AddNumberToObject(counters, "dropped_frames", (double)hardware->dropped_frames);
	cJSON_AddNumberToObject(counters, "saturated_frames", (double)hardware->saturated_frames);
	cJSON_AddNumberToObject(counters, "overruns", (double)hardware->overruns);
	cJSON_AddNumberToObject(counters, "dma_errors", (double)current.dma_errors);
	cJSON_AddNumberToObject(counters, "framing_errors", (double)hardware->framing_errors);
	cJSON_AddNumberToObject(counters, "samples_used", (double)hardware->samples_used);
	return object;
}

cJSON *spectrum_schema_json(void)
{
	cJSON *object = cJSON_CreateObject();
	cJSON *parameters = cJSON_AddArrayToObject(object, "parameters");

	cJSON_AddStringToObject(object, "title", info->title);
	cJSON_AddStringToObject(object, "payload_format", info->payload_format);
	for (int i = 0; i < info->parameter_count; i++)
		cJSON_AddItemToArray(parameters, status_parameter_schema_json(&info->parameters[i]));
	return object;
}

static void update_job(void *argument)
{
	struct job *job = argument;
	const cJSON *run = cJSON_GetObjectItemCaseSensitive(job->request, "run");
	const cJSON *values = cJSON_GetObjectItemCaseSensitive(job->request, "parameters");
	uint32_t updated[PROFILE_PARAMETER_MAX];
	struct spectrum_view current;
	struct hw_counters counters;
	bool want_run, changed;

	get_view(&current);
	if (current.state == SPECTRUM_FAILED) {
		api_error_set(job->error, 409, "wrong_state", NULL, "the spectrum is not available: %.80s", current.error);
		return;
	}
	memcpy(updated, current.parameters, sizeof(updated));
	if (values && !stream_parse_parameters(info, "the spectrum", values, updated, job->error))
		return;
	changed = memcmp(updated, current.parameters, sizeof(updated)) != 0;
	want_run = run ? cJSON_IsTrue(run) : current.state == SPECTRUM_RUNNING;

	// the spectrum samples its parameters when it starts, so a running one ends and a new epoch begins
	if (current.state == SPECTRUM_RUNNING && (changed || !want_run))
		stop(want_run ? "parameter_change" : "stopped");
	pthread_mutex_lock(&view_lock);
	memcpy(view.parameters, updated, sizeof(updated));
	pthread_mutex_unlock(&view_lock);
	if (want_run && (changed || current.state != SPECTRUM_RUNNING) && !start()) {
		get_view(&current);
		api_error_set(job->error, 500, "hardware_error", NULL, "%.100s", current.error);
		return;
	}
	if (hw_spectrum_read_counters(&counters) != 0)
		memset(&counters, 0, sizeof(counters));
	job->reply = cJSON_CreateObject();
	cJSON_AddItemToObject(job->reply, "spectrum", spectrum_to_json(&counters));
}

cJSON *spectrum_update(const cJSON *request, struct api_error *error)
{
	struct job job = {.request = request, .error = error};
	const cJSON *item;

	cJSON_ArrayForEach(item, request) {
		if (strcmp(item->string, "run") == 0) {
			if (!cJSON_IsBool(item)) {
				api_error_set(error, 400, "invalid_value", "run", "run must be true or false");
				return NULL;
			}
		} else if (strcmp(item->string, "parameters") == 0) {
			if (!cJSON_IsObject(item)) {
				api_error_set(error, 400, "invalid_value", "parameters", "parameters must be an object");
				return NULL;
			}
		} else {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a spectrum setting", item->string);
			return NULL;
		}
	}
	if (!hwthread_call_within(update_job, &job, HWTHREAD_QUEUE_LIMIT_MS)) {
		api_error_set(error, 409, "busy", NULL, "the request waited too long behind a module switch");
		return NULL;
	}
	return job.reply;
}
