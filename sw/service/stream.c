/*
 * Core logic for the stream
 * All changes run on the hardware thread; other threads read a copy of the state under a lock
 */
#include "stream.h"

#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "fm.h"
#include "hw.h"
#include "hwthread.h"
#include "mode.h"
#include "profiles.h"
#include "resume.h"
#include "ws.h"

#define FRAME_MAGIC 0x594B5350u
#define MODULE_HEADER_BYTES 32u
#define WS_FRAME_VERSION 1
// frames taken per poll, so a burst cannot keep queued jobs waiting
#define FRAMES_PER_POLL 8

struct job {
	const cJSON *request;
	struct api_error *error;
	cJSON *reply;
	bool run;
};

static const struct manifest *manifest;
static pthread_mutex_t view_lock = PTHREAD_MUTEX_INITIALIZER;
static struct stream_view view;

// hardware thread only
static struct {
	unsigned frame_bytes;
	unsigned module_id;
	bool parameters_known;
	unsigned parameters_module;
	int64_t parameters[PROFILE_PARAMETER_MAX];
	// when the poll last looked for frames, for the longest wait a finished frame can have had
	int64_t last_poll_ns;
} stream;

static uint32_t get_le32(const uint8_t *bytes)
{
	return bytes[0] | (uint32_t)bytes[1] << 8 | (uint32_t)bytes[2] << 16 | (uint32_t)bytes[3] << 24;
}

static void put_le32(uint8_t *bytes, uint32_t value)
{
	for (int i = 0; i < 4; i++)
		bytes[i] = (uint8_t)(value >> (8 * i));
}

static int64_t now_ns(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec;
}

void stream_init(const struct manifest *service_manifest)
{
	manifest = service_manifest;
}

void stream_get_view(struct stream_view *copy)
{
	pthread_mutex_lock(&view_lock);
	*copy = view;
	pthread_mutex_unlock(&view_lock);
}

static void count_error(bool dma)
{
	pthread_mutex_lock(&view_lock);
	if (dma)
		view.dma_errors++;
	else
		view.recoverable_errors++;
	pthread_mutex_unlock(&view_lock);
}

/* Make the stored parameters those of the given module: read back from its registers, or the defaults if unreadable */
static void load_parameters(const struct profile_info *info)
{
	if (stream.parameters_known && stream.parameters_module == info->module_id)
		return;
	if (info->module_id == FM_MODULE_ID) {
		fm_read_values(stream.parameters);
	} else {
		for (int i = 0; i < info->parameter_count; i++) {
			uint32_t value;

			stream.parameters[i] = hw_read_module_extension(info->parameters[i].extension_offset, &value) == 0
						       ? value
						       : info->parameters[i].default_value;
		}
	}
	stream.parameters_known = true;
	stream.parameters_module = info->module_id;
}

/* Find the loaded module's profile; returns NULL with the error filled in when there is none to work with */
static const struct profile_info *loaded_profile(const struct manifest_module **entry, struct api_error *error)
{
	struct hw_module_id module;
	const struct profile_info *info;
	int result = hw_read_module_id(&module);

	if (result == -ENODEV) {
		api_error_set(error, 409, "wrong_state", NULL, "no module is loaded");
		return NULL;
	}
	if (result != 0) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the module identity");
		return NULL;
	}
	*entry = manifest_find_by_id(manifest, module.module_id);
	info = profile_info_find(module.module_id);
	if (!*entry || !info) {
		// the DMA never runs against a module the manifest does not describe
		api_error_set(error, 409, "wrong_state", NULL, "the loaded module is not a known profile");
		return NULL;
	}
	return info;
}

bool stream_start(struct api_error *error)
{
	const struct manifest_module *entry;
	const struct profile_info *info = loaded_profile(&entry, error);
	struct hw_stream_setup setup = {0};
	struct hw_radio radio = {0};
	bool center_moved = false;
	unsigned epoch;
	cJSON *event, *park = NULL;
	int result;

	if (!info)
		return false;
	load_parameters(info);
	if (info->module_id == FM_MODULE_ID && !fm_prepare_radio(stream.parameters, &center_moved, error))
		return false;
	// only fm-v1 needs the radio to start; for the others it only describes the epoch
	if (hw_read_radio(&radio) != 0 && info->module_id == FM_MODULE_ID) {
		api_error_set(error, 500, "hardware_error", NULL, "could not read the radio");
		return false;
	}
	if (info->module_id == FM_MODULE_ID) {
		if (!fm_setup(stream.parameters, &radio, &setup, error))
			return false;
	} else {
		setup.parameter_count = info->parameter_count;
		for (int i = 0; i < info->parameter_count; i++) {
			setup.offsets[i] = info->parameters[i].extension_offset;
			setup.values[i] = (uint32_t)stream.parameters[i];
		}
	}
	result = hw_stream_start(&setup, &stream.frame_bytes);
	if (result != 0) {
		api_error_set(error, 500, "hardware_error", NULL,
			      result == -EINVAL ? "the module refused its configuration" : "could not start the stream: %s",
			      strerror(-result));
		return false;
	}
	stream.module_id = info->module_id;
	if (info->module_id == FM_MODULE_ID)
		fm_started(stream.parameters, &radio);
	stream.last_poll_ns = now_ns();
	pthread_mutex_lock(&view_lock);
	view.running = true;
	view.poll_gap_max_us = 0;
	epoch = ++view.epoch;
	pthread_mutex_unlock(&view_lock);

	event = cJSON_CreateObject();
	cJSON_AddStringToObject(event, "type", "epoch");
	cJSON_AddNumberToObject(event, "stream_epoch", epoch);
	cJSON_AddStringToObject(event, "profile", entry->name);
	cJSON_AddNumberToObject(event, "module_id", info->module_id);
	cJSON_AddStringToObject(event, "payload_format", info->payload_format);
	cJSON_AddNumberToObject(event, "frame_bytes", stream.frame_bytes);
	cJSON_AddNumberToObject(event, "input_samples_per_frame",
				info->module_id == FM_MODULE_ID ? fm_input_samples_per_frame(stream.parameters, &radio)
								: info->input_samples_per_frame);
	cJSON_AddNumberToObject(event, "sample_rate_sps", (double)radio.sample_rate_sps);
	cJSON_AddNumberToObject(event, "center_frequency_hz", (double)radio.center_frequency_hz);
	cJSON_AddItemToObject(event, "parameters", profile_parameters_json(info, stream.parameters));
	ws_begin_epoch(event);
	// without the quietest spot the station still plays, so a failure here does not undo the start
	if (center_moved && !fm_park(&park, error))
		fprintf(stderr, "stream: no quiet center found: %s\n", error->message);
	cJSON_Delete(park);
	return true;
}

static void stop(const char *reason)
{
	unsigned epoch;
	bool running;
	cJSON *event;

	pthread_mutex_lock(&view_lock);
	running = view.running;
	epoch = view.epoch;
	view.running = false;
	pthread_mutex_unlock(&view_lock);
	if (!running)
		return;
	if (stream.module_id == FM_MODULE_ID)
		fm_stopped();
	if (hw_stream_stop() != 0) {
		fprintf(stderr, "stream: the module did not go idle and was reset\n");
		count_error(false);
	}
	event = cJSON_CreateObject();
	cJSON_AddStringToObject(event, "type", "stream_end");
	cJSON_AddNumberToObject(event, "stream_epoch", epoch);
	cJSON_AddStringToObject(event, "reason", reason);
	ws_end_epoch(event);
}

static void stop_job(void *unused)
{
	(void)unused;
	stop("stopped");
}

void stream_shutdown(void)
{
	hwthread_call(stop_job, NULL);
}

bool stream_pause(const char *reason)
{
	struct stream_view current;

	stream_get_view(&current);
	if (current.running)
		stop(reason);
	return current.running;
}

void stream_resume(void)
{
	struct api_error error;

	if (!stream_start(&error)) {
		fprintf(stderr, "stream: could not restart: %s\n", error.message);
		count_error(false);
	}
}

bool stream_forward_frame(const uint8_t *module_frame, unsigned frame_bytes, unsigned frame_type, unsigned epoch)
{
	uint8_t header[MODULE_HEADER_BYTES], *data;
	uint32_t payload_bytes;
	struct ws_frame *frame;
	// an fm-v1 frame carries its readouts after the header, and every one is sent: audio is not paced
	bool audio = frame_type == WS_FRAME_TYPE_MODULE && stream.module_id == FM_MODULE_ID;
	unsigned header_bytes = audio ? WS_HEADER_BYTES + FM_READOUT_BYTES : WS_HEADER_BYTES;

	// the frame memory is uncached and slow to read, so the header is taken once
	memcpy(header, module_frame, sizeof(header));
	payload_bytes = get_le32(header + 24);
	if (get_le32(header) != FRAME_MAGIC || header[6] != MODULE_HEADER_BYTES ||
	    payload_bytes > frame_bytes - MODULE_HEADER_BYTES)
		return false;
	frame = ws_frame_alloc(&data);
	if (!frame)
		return true;
	memset(data, 0, header_bytes);
	data[0] = WS_FRAME_VERSION;
	data[1] = (uint8_t)header_bytes;
	data[2] = (uint8_t)frame_type;
	memcpy(data + 4, header + 8, 4);
	put_le32(data + 8, epoch);
	memcpy(data + 12, header + 12, 12);
	put_le32(data + 24, payload_bytes);
	data[28] = header[7];
	memcpy(data + header_bytes, module_frame + MODULE_HEADER_BYTES, payload_bytes);
	if (audio)
		fm_process_frame(data + header_bytes, payload_bytes, data + WS_HEADER_BYTES);
	ws_frame_publish(frame, header_bytes + payload_bytes, !audio);
	return true;
}

int stream_poll(void)
{
	struct stream_view current;
	int64_t now = now_ns(), gap_us;

	stream_get_view(&current);
	if (!current.running)
		return 0;
	gap_us = (now - stream.last_poll_ns) / 1000;
	stream.last_poll_ns = now;
	if (gap_us > current.poll_gap_max_us) {
		pthread_mutex_lock(&view_lock);
		view.poll_gap_max_us = gap_us;
		pthread_mutex_unlock(&view_lock);
	}
	if (stream.module_id == FM_MODULE_ID)
		fm_poll();
	for (int i = 0; i < FRAMES_PER_POLL; i++) {
		const uint8_t *module_frame;
		int result = hw_stream_next_frame(&module_frame);

		if (result < 0) {
			fprintf(stderr, "stream: the egress path faulted, stream stopped\n");
			count_error(true);
			stop("fault");
			return 0;
		}
		if (result == 0)
			break;
		if (!stream_forward_frame(module_frame, stream.frame_bytes, WS_FRAME_TYPE_MODULE, current.epoch))
			count_error(true);
	}
	return 1;
}

static void run_job(void *argument)
{
	struct job *job = argument;
	struct stream_view current;

	stream_get_view(&current);
	if (job->run && !current.running) {
		if (!stream_start(job->error))
			return;
	} else if (!job->run && current.running) {
		stop("stopped");
	}
	stream_get_view(&current);
	job->reply = cJSON_CreateObject();
	cJSON_AddBoolToObject(job->reply, "run", current.running);
	cJSON_AddStringToObject(job->reply, "state", mode_state_name());
	cJSON_AddNumberToObject(job->reply, "stream_epoch", current.epoch);
}

cJSON *stream_update(const cJSON *request, struct api_error *error)
{
	struct job job = {.request = request, .error = error};
	const cJSON *item, *run = NULL;

	cJSON_ArrayForEach(item, request) {
		if (strcmp(item->string, "run") != 0) {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a stream setting", item->string);
			return NULL;
		}
		run = item;
	}
	if (!cJSON_IsBool(run)) {
		api_error_set(error, 400, "invalid_value", "run", "run must be true or false");
		return NULL;
	}
	job.run = cJSON_IsTrue(run);
	if (!hwthread_call_within(run_job, &job, HWTHREAD_QUEUE_LIMIT_MS)) {
		api_error_set(error, 409, "busy", NULL, "busy with a decoder switch, try again");
		return NULL;
	}
	return job.reply;
}

/* Read one value of a parameter's type into its kept form; false with error filled in */
static bool parse_value(const struct profile_parameter *parameter, const cJSON *item, int64_t *value,
			struct api_error *error)
{
	switch (parameter->type) {
	case PROFILE_BOOLEAN:
		if (!cJSON_IsBool(item)) {
			api_error_set(error, 400, "invalid_value", parameter->name, "%s must be true or false", parameter->name);
			return false;
		}
		*value = cJSON_IsTrue(item);
		return true;
	case PROFILE_ENUM:
		for (int64_t i = 0; cJSON_IsString(item) && i <= parameter->max; i++) {
			if (strcmp(item->valuestring, parameter->choices[i]) == 0) {
				*value = i;
				return true;
			}
		}
		api_error_set(error, 400, "invalid_value", parameter->name, "%s is not one of its listed values",
			      parameter->name);
		return false;
	case PROFILE_NUMBER:
		if (parameter->off_allowed && cJSON_IsString(item) && strcmp(item->valuestring, "off") == 0) {
			*value = PROFILE_VALUE_OFF;
			return true;
		}
		if (!cJSON_IsNumber(item)) {
			api_error_set(error, 400, "invalid_value", parameter->name, "%s must be a number%s", parameter->name,
				      parameter->off_allowed ? " or \"off\"" : "");
			return false;
		}
		if (item->valuedouble * PROFILE_NUMBER_SCALE < (double)parameter->min - 0.5 ||
		    item->valuedouble * PROFILE_NUMBER_SCALE > (double)parameter->max + 0.5) {
			api_error_set(error, 400, "out_of_range", parameter->name, "%s must be %g to %g", parameter->name,
				      (double)parameter->min / PROFILE_NUMBER_SCALE, (double)parameter->max / PROFILE_NUMBER_SCALE);
			return false;
		}
		*value = llround(item->valuedouble * PROFILE_NUMBER_SCALE);
		return true;
	case PROFILE_INTEGER:
	default:
		if (!api_parse_integer(item, value, error))
			return false;
		if (*value < parameter->min || *value > parameter->max) {
			api_error_set(error, 400, "out_of_range", parameter->name, "%s must be %lld to %lld", parameter->name,
				      (long long)parameter->min, (long long)parameter->max);
			return false;
		}
		if (parameter->step && (*value - parameter->min) % parameter->step != 0) {
			api_error_set(error, 400, "out_of_range", parameter->name, "%s must be a multiple of %lld",
				      parameter->name, (long long)parameter->step);
			return false;
		}
		return true;
	}
}

bool stream_parse_parameters(const struct profile_info *info, const char *profile_name, const cJSON *values,
			     int64_t *parameters, unsigned *given, struct api_error *error)
{
	const cJSON *item;

	if (given)
		*given = 0;
	cJSON_ArrayForEach(item, values) {
		int index = 0;

		while (index < info->parameter_count && strcmp(item->string, info->parameters[index].name) != 0)
			index++;
		if (index == info->parameter_count) {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a parameter of %s",
				      item->string, profile_name);
			return false;
		}
		if (!parse_value(&info->parameters[index], item, &parameters[index], error))
			return false;
		if (given)
			*given |= 1u << index;
	}
	return true;
}

void stream_get_parameters(const struct profile_info *info, int64_t *parameters)
{
	load_parameters(info);
	memcpy(parameters, stream.parameters, sizeof(stream.parameters));
}

void stream_set_parameters(const struct profile_info *info, const int64_t *parameters)
{
	memcpy(stream.parameters, parameters, sizeof(stream.parameters));
	stream.parameters_known = true;
	stream.parameters_module = info->module_id;
}

static void parameters_job(void *argument)
{
	struct job *job = argument;
	const cJSON *values = cJSON_GetObjectItemCaseSensitive(job->request, "parameters");
	const struct manifest_module *entry;
	const struct profile_info *info = loaded_profile(&entry, job->error);
	int64_t updated[PROFILE_PARAMETER_MAX];
	bool was_running, restart = false;

	if (!info)
		return;
	load_parameters(info);
	memcpy(updated, stream.parameters, sizeof(updated));
	if (!stream_parse_parameters(info, entry->name, values, updated, NULL, job->error))
		return;
	for (int i = 0; i < info->parameter_count; i++)
		restart |= updated[i] != stream.parameters[i] && !info->parameters[i].live;

	// live values go straight to the running fm-v1, also before a restart: refused here, the stream goes on
	if (info->module_id == FM_MODULE_ID && !fm_apply_live(updated, job->error))
		return;
	if (info->module_id == FM_MODULE_ID && !restart) {
		memcpy(stream.parameters, updated, sizeof(updated));
	} else {
		// the module samples its other parameters when it starts, so a running stream ends and a new one begins
		was_running = stream_pause("parameter_change");
		memcpy(stream.parameters, updated, sizeof(updated));
		for (int i = 0; info->module_id != FM_MODULE_ID && i < info->parameter_count; i++)
			hw_write_module_extension(info->parameters[i].extension_offset, (uint32_t)stream.parameters[i]);
		if (was_running && !stream_start(job->error))
			return;
	}
	resume_save(entry->name, info, stream.parameters);
	job->reply = cJSON_CreateObject();
	cJSON_AddItemToObject(job->reply, "parameters", profile_parameters_json(info, stream.parameters));
}

cJSON *stream_parameters_update(const cJSON *request, struct api_error *error)
{
	struct job job = {.request = request, .error = error};
	const cJSON *item, *values = NULL;

	cJSON_ArrayForEach(item, request) {
		if (strcmp(item->string, "parameters") != 0) {
			api_error_set(error, 400, "unknown_field", item->string, "only parameters is accepted here");
			return NULL;
		}
		values = item;
	}
	if (!cJSON_IsObject(values)) {
		api_error_set(error, 400, "invalid_value", "parameters", "parameters must be an object");
		return NULL;
	}
	if (!hwthread_call_within(parameters_job, &job, HWTHREAD_QUEUE_LIMIT_MS)) {
		api_error_set(error, 409, "busy", NULL, "busy with a decoder switch, try again");
		return NULL;
	}
	return job.reply;
}
