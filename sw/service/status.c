/*
 * Core logic for the read-only endpoints
 * Reads hardware state on the hardware thread, then turns the snapshot into JSON on the caller's thread
 */
#include "status.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "capture.h"
#include "hw.h"
#include "hwthread.h"
#include "mode.h"
#include "profiles.h"
#include "radio.h"
#include "spectrum.h"
#include "stream.h"
#include "ws.h"

#define API_VERSION "1.5"
#define SERVICE_VERSION "0.1.0"

struct snapshot {
	int result;
	char kernel[64];
	struct hw_static_id static_id;
	bool module_present;
	struct hw_module_id module;
	struct hw_fpga_manager fpga_manager;
	struct hw_radio radio;
	struct hw_radio_limits limits;
	struct hw_counters counters, spectrum_counters;
	uint32_t parameters[PROFILE_PARAMETER_MAX];
};

static struct service_config config;
static struct timespec start_time;
// the last snapshot read, repeated while a module switch holds the hardware thread
static pthread_mutex_t cache_lock = PTHREAD_MUTEX_INITIALIZER;
static struct snapshot cached;

static void collect_snapshot(void *argument);

void status_init(const struct service_config *service_config)
{
	config = *service_config;
	clock_gettime(CLOCK_MONOTONIC, &start_time);
	hwthread_call(collect_snapshot, &cached);
}

static void collect_snapshot(void *argument)
{
	struct snapshot *snapshot = argument;
	const struct profile_info *info = NULL;
	int result;

	if ((result = hw_read_kernel_release(snapshot->kernel, sizeof(snapshot->kernel))) == 0 &&
	    (result = hw_read_static_id(&snapshot->static_id)) == 0 &&
	    (result = hw_read_fpga_manager(&snapshot->fpga_manager)) == 0 &&
	    (result = hw_read_radio(&snapshot->radio)) == 0 &&
	    (result = hw_read_radio_limits(&snapshot->limits)) == 0)
		result = hw_read_counters(&snapshot->counters);
	if (result == 0)
		result = hw_spectrum_read_counters(&snapshot->spectrum_counters);

	if (result == 0) {
		result = hw_read_module_id(&snapshot->module);
		snapshot->module_present = result == 0;
		if (result == -ENODEV)
			result = 0;
	}
	if (snapshot->module_present)
		info = profile_info_find(snapshot->module.module_id);
	for (int i = 0; result == 0 && info && i < info->parameter_count; i++)
		result = hw_read_module_extension(info->parameters[i].extension_offset, &snapshot->parameters[i]);
	// the module can go into reset between two reads: report it as absent, not as a failure
	if (result == -ENODEV) {
		snapshot->module_present = false;
		result = 0;
	}
	snapshot->result = result;
}

/*
 * Read the hardware state, or during a module switch repeat the last state read with no module:
 * the switch holds the hardware thread, and the partition must not be touched while it is replaced
 */
static void take_snapshot(struct snapshot *snapshot, const struct mode_view *mode)
{
	if (mode->switching) {
		pthread_mutex_lock(&cache_lock);
		*snapshot = cached;
		pthread_mutex_unlock(&cache_lock);
		snapshot->module_present = false;
		return;
	}
	hwthread_call(collect_snapshot, snapshot);
	if (snapshot->result == 0) {
		pthread_mutex_lock(&cache_lock);
		cached = *snapshot;
		pthread_mutex_unlock(&cache_lock);
	}
}

static bool module_files_readable(const struct manifest_module *module)
{
	char path[512];

	snprintf(path, sizeof(path), "%s/%s", config.manifest->directory, module->partial);
	if (access(path, R_OK) != 0)
		return false;
	snprintf(path, sizeof(path), "%s/%s", config.manifest->directory, module->overlay);
	return access(path, R_OK) == 0;
}

/* Repository revision recorded in the SD bundle manifest, or JSON null when no bundle manifest is readable */
static cJSON *bundle_repo(void)
{
	char *text = config.bundle_manifest_path ? read_text_file(config.bundle_manifest_path) : NULL;
	cJSON *root = text ? cJSON_Parse(text) : NULL;
	const cJSON *repo = cJSON_GetObjectItemCaseSensitive(root, "repo");
	cJSON *value = cJSON_IsString(repo) ? cJSON_CreateString(repo->valuestring) : cJSON_CreateNull();

	cJSON_Delete(root);
	free(text);
	return value;
}

static cJSON *range_json(struct hw_range range, const int64_t *guaranteed_min, const int64_t *guaranteed_max)
{
	cJSON *object = cJSON_CreateObject();

	cJSON_AddNumberToObject(object, "min", (double)range.min);
	cJSON_AddNumberToObject(object, "max", (double)range.max);
	if (guaranteed_min)
		cJSON_AddNumberToObject(object, "guaranteed_min", (double)*guaranteed_min);
	if (guaranteed_max)
		cJSON_AddNumberToObject(object, "guaranteed_max", (double)*guaranteed_max);
	return object;
}

static cJSON *capabilities_json(const struct hw_radio_limits *limits)
{
	static const int64_t frequency_min = GUARANTEED_FREQUENCY_MIN_HZ, frequency_max = GUARANTEED_FREQUENCY_MAX_HZ;
	static const int64_t rate_max = GUARANTEED_SAMPLE_RATE_MAX_SPS, bandwidth_max = GUARANTEED_BANDWIDTH_MAX_HZ;
	cJSON *object = cJSON_CreateObject();
	cJSON *gain = range_json(limits->gain_db, NULL, NULL);
	cJSON *modes = cJSON_CreateArray();
	cJSON *ports = cJSON_CreateArray();

	cJSON_AddItemToObject(object, "center_frequency_hz",
			      range_json(limits->center_frequency_hz, &frequency_min, &frequency_max));
	cJSON_AddItemToObject(object, "sample_rate_sps", range_json(limits->sample_rate_sps, NULL, &rate_max));
	cJSON_AddItemToObject(object, "rf_bandwidth_hz", range_json(limits->rf_bandwidth_hz, NULL, &bandwidth_max));
	cJSON_AddNumberToObject(gain, "step", limits->gain_step_db);
	cJSON_AddItemToObject(object, "gain_db", gain);
	for (int i = 0; i < limits->gain_mode_count; i++)
		cJSON_AddItemToArray(modes, cJSON_CreateString(limits->gain_modes[i]));
	cJSON_AddItemToObject(object, "gain_modes", modes);
	for (int i = 0; i < limits->rf_port_count; i++)
		cJSON_AddItemToArray(ports, cJSON_CreateString(limits->rf_ports[i]));
	cJSON_AddItemToObject(object, "rf_ports", ports);
	cJSON_AddBoolToObject(object, "tx", false);
	cJSON_AddBoolToObject(object, "captures", capture_supported());
	return object;
}

/* The loaded module, or JSON null when none is answering */
static cJSON *module_json(const struct snapshot *snapshot)
{
	if (!snapshot->module_present)
		return cJSON_CreateNull();

	const struct manifest_module *entry = manifest_find_by_id(config.manifest, snapshot->module.module_id);
	const struct profile_info *info = profile_info_find(snapshot->module.module_id);
	const struct hw_module_id *module = &snapshot->module;
	cJSON *object = cJSON_CreateObject();
	cJSON *parameters = cJSON_CreateObject();
	char text[32];

	if (entry)
		cJSON_AddStringToObject(object, "profile", entry->name);
	else
		cJSON_AddNullToObject(object, "profile");
	cJSON_AddNumberToObject(object, "module_id", module->module_id);
	snprintf(text, sizeof(text), "%u.%u.%u", module->version_major, module->version_minor, module->version_patch);
	cJSON_AddStringToObject(object, "version", text);
	snprintf(text, sizeof(text), "%u.%u", module->abi_major, module->abi_minor);
	cJSON_AddStringToObject(object, "rm_abi", text);
	if (entry) {
		cJSON_AddStringToObject(object, "build_id", entry->build_id);
		cJSON_AddStringToObject(object, "partial_sha256", entry->partial_sha256);
	} else {
		cJSON_AddNullToObject(object, "build_id");
		cJSON_AddNullToObject(object, "partial_sha256");
	}
	cJSON_AddNumberToObject(object, "frame_bytes", module->frame_bytes);
	for (int i = 0; info && i < info->parameter_count; i++)
		cJSON_AddNumberToObject(parameters, info->parameters[i].name, snapshot->parameters[i]);
	cJSON_AddItemToObject(object, "parameters", parameters);
	return object;
}

/* The latest failed transition, or JSON null when none has failed */
static cJSON *last_error_json(const struct mode_view *mode)
{
	cJSON *object;

	if (!mode->has_error)
		return cJSON_CreateNull();
	object = cJSON_CreateObject();
	cJSON_AddNumberToObject(object, "transition_id", mode->last_error.transition_id);
	cJSON_AddStringToObject(object, "stage", mode->last_error.stage);
	cJSON_AddStringToObject(object, "code", mode->last_error.code);
	cJSON_AddStringToObject(object, "message", mode->last_error.message);
	cJSON_AddStringToObject(object, "log_reference", mode->last_error.log_reference);
	cJSON_AddStringToObject(object, "profile", mode->last_error.profile);
	if (mode->last_error.restored[0])
		cJSON_AddStringToObject(object, "restored", mode->last_error.restored);
	else
		cJSON_AddNullToObject(object, "restored");
	return object;
}

static cJSON *counters_json(const struct hw_counters *counters, const struct stream_view *stream,
			    const struct mode_view *mode)
{
	cJSON *object = cJSON_CreateObject();
	struct ws_counters sockets;

	ws_get_counters(&sockets);

	cJSON_AddNumberToObject(object, "input_samples", (double)counters->input_samples);
	cJSON_AddNumberToObject(object, "output_frames", (double)counters->output_frames);
	cJSON_AddNumberToObject(object, "dropped_frames", (double)counters->dropped_frames);
	cJSON_AddNumberToObject(object, "saturated_frames", (double)counters->saturated_frames);
	cJSON_AddNumberToObject(object, "overruns", (double)counters->overruns);
	cJSON_AddNumberToObject(object, "dma_errors", (double)stream->dma_errors);
	cJSON_AddNumberToObject(object, "framing_errors", (double)counters->framing_errors);
	cJSON_AddNumberToObject(object, "switch_failures", (double)mode->switch_failures);
	cJSON_AddNumberToObject(object, "recoverable_errors", (double)stream->recoverable_errors);
	cJSON_AddNumberToObject(object, "ws_clients", sockets.clients);
	cJSON_AddNumberToObject(object, "ws_frames_sent", (double)sockets.frames_sent);
	cJSON_AddNumberToObject(object, "ws_frames_dropped", (double)sockets.frames_dropped);
	return object;
}

cJSON *status_build(void)
{
	struct snapshot snapshot = {0};
	struct stream_view stream;
	struct mode_view mode;
	struct timespec now;
	cJSON *root, *service, *firmware, *dfx, *fpga_manager;

	mode_get_view(&mode);
	take_snapshot(&snapshot, &mode);
	stream_get_view(&stream);
	if (snapshot.result != 0)
		return NULL;
	clock_gettime(CLOCK_MONOTONIC, &now);

	root = cJSON_CreateObject();
	cJSON_AddStringToObject(root, "api", API_VERSION);

	service = cJSON_AddObjectToObject(root, "service");
	cJSON_AddStringToObject(service, "version", SERVICE_VERSION);
	cJSON_AddStringToObject(service, "build_id", SERVICE_BUILD_ID);
	cJSON_AddBoolToObject(service, "clean", SERVICE_BUILD_CLEAN);
	cJSON_AddStringToObject(service, "backend", hw_backend_name());
	cJSON_AddNumberToObject(service, "uptime_s", (double)(now.tv_sec - start_time.tv_sec));

	firmware = cJSON_AddObjectToObject(root, "firmware");
	cJSON_AddItemToObject(firmware, "bundle_repo", bundle_repo());
	cJSON_AddStringToObject(firmware, "kernel", snapshot.kernel);
	cJSON_AddStringToObject(firmware, "static_commit", snapshot.static_id.commit);
	cJSON_AddBoolToObject(firmware, "static_clean", snapshot.static_id.clean);
	cJSON_AddNumberToObject(firmware, "static_commit_time", (double)snapshot.static_id.commit_time);
	cJSON_AddBoolToObject(firmware, "manifest_static_match", mode_static_matches());

	cJSON_AddItemToObject(root, "module", module_json(&snapshot));

	dfx = cJSON_AddObjectToObject(root, "dfx");
	cJSON_AddStringToObject(dfx, "state", mode.switching ? "SWITCHING" : mode.degraded ? "DEGRADED" :
				stream.running ? "ACTIVE" : "IDLE");
	if (mode.switching && mode.stage)
		cJSON_AddStringToObject(dfx, "stage", mode.stage);
	else
		cJSON_AddNullToObject(dfx, "stage");
	cJSON_AddNumberToObject(dfx, "transition_id", mode.transition_id);
	cJSON_AddNumberToObject(dfx, "stream_epoch", stream.epoch);
	cJSON_AddItemToObject(dfx, "last_error", last_error_json(&mode));

	fpga_manager = cJSON_AddObjectToObject(root, "fpga_manager");
	cJSON_AddStringToObject(fpga_manager, "state", snapshot.fpga_manager.state);
	cJSON_AddNumberToObject(fpga_manager, "flags", snapshot.fpga_manager.flags);

	cJSON_AddItemToObject(root, "radio", radio_to_json(&snapshot.radio));
	cJSON_AddItemToObject(root, "capabilities", capabilities_json(&snapshot.limits));
	cJSON_AddItemToObject(root, "counters", counters_json(&snapshot.counters, &stream, &mode));
	cJSON_AddItemToObject(root, "spectrum", spectrum_to_json(&snapshot.spectrum_counters));
	cJSON_AddItemToObject(root, "capture", capture_to_json());
	return root;
}

cJSON *status_event_build(void)
{
	static const char *const parts[] = {"dfx", "radio", "counters", "fpga_manager", "spectrum", "capture"};
	cJSON *status = status_build();
	cJSON *event;

	if (!status)
		return NULL;
	event = cJSON_CreateObject();
	cJSON_AddStringToObject(event, "type", "status");
	for (size_t i = 0; i < sizeof(parts) / sizeof(parts[0]); i++)
		cJSON_AddItemToObject(event, parts[i], cJSON_DetachItemFromObjectCaseSensitive(status, parts[i]));
	cJSON_Delete(status);
	return event;
}

cJSON *status_parameter_schema_json(const struct profile_parameter *parameter)
{
	cJSON *object = cJSON_CreateObject();

	cJSON_AddStringToObject(object, "name", parameter->name);
	cJSON_AddStringToObject(object, "title", parameter->title);
	cJSON_AddStringToObject(object, "type", "integer");
	if (parameter->unit)
		cJSON_AddStringToObject(object, "unit", parameter->unit);
	cJSON_AddNumberToObject(object, "min", (double)parameter->min);
	cJSON_AddNumberToObject(object, "max", (double)parameter->max);
	cJSON_AddNumberToObject(object, "default", (double)parameter->default_value);
	return object;
}

cJSON *profiles_build(void)
{
	cJSON *root = cJSON_CreateObject();
	cJSON *profiles = cJSON_AddArrayToObject(root, "profiles");
	bool static_match = mode_static_matches();

	for (int i = 0; i < config.manifest->module_count; i++) {
		const struct manifest_module *module = &config.manifest->modules[i];
		const struct profile_info *info = profile_info_find(module->module_id);
		cJSON *profile = cJSON_CreateObject();
		cJSON *parameters = cJSON_CreateArray();

		cJSON_AddStringToObject(profile, "name", module->name);
		cJSON_AddStringToObject(profile, "title", info ? info->title : module->name);
		cJSON_AddNumberToObject(profile, "module_id", module->module_id);
		cJSON_AddStringToObject(profile, "version", module->version);
		cJSON_AddStringToObject(profile, "rm_abi", module->rm_abi);
		if (info)
			cJSON_AddStringToObject(profile, "payload_format", info->payload_format);
		else
			cJSON_AddNullToObject(profile, "payload_format");
		cJSON_AddBoolToObject(profile, "loadable", static_match && info && module_files_readable(module));
		cJSON_AddBoolToObject(profile, "offered", !(info && info->test_only));
		for (int j = 0; info && j < info->parameter_count; j++)
			cJSON_AddItemToArray(parameters, status_parameter_schema_json(&info->parameters[j]));
		cJSON_AddItemToObject(profile, "parameters", parameters);
		cJSON_AddItemToArray(profiles, profile);
	}
	cJSON_AddItemToObject(root, "spectrum", spectrum_schema_json());
	return root;
}
