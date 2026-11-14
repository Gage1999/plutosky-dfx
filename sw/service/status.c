/*
 * Core logic for the read-only endpoints
 * Reads hardware state on the hardware thread, then turns the snapshot into JSON on the caller's thread
 */
#include "status.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "hw.h"
#include "hwthread.h"
#include "profiles.h"

#define API_VERSION "1.0"
#define SERVICE_VERSION "0.1.0"

#define GUARANTEED_FREQUENCY_MIN_HZ 325000000LL
#define GUARANTEED_FREQUENCY_MAX_HZ 3800000000LL
#define GUARANTEED_SAMPLE_RATE_MAX_SPS 30720000LL
#define GUARANTEED_BANDWIDTH_MAX_HZ 20000000LL

struct snapshot {
	int result;
	char kernel[64];
	struct hw_static_id static_id;
	bool module_present;
	struct hw_module_id module;
	struct hw_fpga_manager fpga_manager;
	struct hw_radio radio;
	struct hw_radio_limits limits;
	struct hw_counters counters;
	uint32_t parameters[PROFILE_PARAMETER_MAX];
};

static struct service_config config;
static struct timespec start_time;

void status_init(const struct service_config *service_config)
{
	config = *service_config;
	clock_gettime(CLOCK_MONOTONIC, &start_time);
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

static void collect_static_id(void *argument)
{
	struct hw_static_id *id = argument;

	if (hw_read_static_id(id) != 0)
		memset(id, 0, sizeof(*id));
}

static bool static_matches(const struct hw_static_id *booted)
{
	return strcmp(booted->commit, config.manifest->static_commit) == 0 &&
	       booted->clean == config.manifest->static_clean;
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

static void add_warning(cJSON *warnings, const char *field, const char *message)
{
	cJSON *warning = cJSON_CreateObject();

	cJSON_AddStringToObject(warning, "field", field);
	cJSON_AddStringToObject(warning, "code", "unguaranteed");
	cJSON_AddStringToObject(warning, "message", message);
	cJSON_AddItemToArray(warnings, warning);
}

static cJSON *radio_json(const struct hw_radio *radio)
{
	cJSON *object = cJSON_CreateObject();
	cJSON *warnings = cJSON_CreateArray();

	cJSON_AddNumberToObject(object, "center_frequency_hz", (double)radio->center_frequency_hz);
	cJSON_AddNumberToObject(object, "sample_rate_sps", (double)radio->sample_rate_sps);
	cJSON_AddNumberToObject(object, "rf_bandwidth_hz", (double)radio->rf_bandwidth_hz);
	cJSON_AddStringToObject(object, "gain_mode", radio->gain_mode);
	cJSON_AddNumberToObject(object, "gain_db", radio->gain_db);
	cJSON_AddStringToObject(object, "rf_port", radio->rf_port);

	if (radio->center_frequency_hz < GUARANTEED_FREQUENCY_MIN_HZ ||
	    radio->center_frequency_hz > GUARANTEED_FREQUENCY_MAX_HZ)
		add_warning(warnings, "center_frequency_hz", "outside 325 MHz to 3.8 GHz");
	if (radio->sample_rate_sps > GUARANTEED_SAMPLE_RATE_MAX_SPS)
		add_warning(warnings, "sample_rate_sps", "above 30.72 MSPS");
	if (radio->rf_bandwidth_hz > GUARANTEED_BANDWIDTH_MAX_HZ)
		add_warning(warnings, "rf_bandwidth_hz", "above 20 MHz");
	cJSON_AddItemToObject(object, "warnings", warnings);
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
	cJSON_AddBoolToObject(object, "captures", false);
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

static cJSON *counters_json(const struct hw_counters *counters)
{
	cJSON *object = cJSON_CreateObject();

	cJSON_AddNumberToObject(object, "input_samples", (double)counters->input_samples);
	cJSON_AddNumberToObject(object, "output_frames", (double)counters->output_frames);
	cJSON_AddNumberToObject(object, "dropped_frames", (double)counters->dropped_frames);
	cJSON_AddNumberToObject(object, "saturated_frames", (double)counters->saturated_frames);
	cJSON_AddNumberToObject(object, "overruns", (double)counters->overruns);
	cJSON_AddNumberToObject(object, "dma_errors", (double)counters->dma_errors);
	cJSON_AddNumberToObject(object, "framing_errors", (double)counters->framing_errors);
	cJSON_AddNumberToObject(object, "switch_failures", 0);
	cJSON_AddNumberToObject(object, "recoverable_errors", 0);
	cJSON_AddNumberToObject(object, "ws_clients", 0);
	cJSON_AddNumberToObject(object, "ws_frames_sent", 0);
	cJSON_AddNumberToObject(object, "ws_frames_dropped", 0);
	return object;
}

cJSON *status_build(void)
{
	struct snapshot snapshot = {0};
	struct timespec now;
	cJSON *root, *service, *firmware, *dfx, *fpga_manager;

	hwthread_call(collect_snapshot, &snapshot);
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
	cJSON_AddBoolToObject(firmware, "manifest_static_match", static_matches(&snapshot.static_id));

	cJSON_AddItemToObject(root, "module", module_json(&snapshot));

	dfx = cJSON_AddObjectToObject(root, "dfx");
	cJSON_AddStringToObject(dfx, "state", "IDLE");
	cJSON_AddNullToObject(dfx, "stage");
	cJSON_AddNumberToObject(dfx, "transition_id", 0);
	cJSON_AddNumberToObject(dfx, "stream_epoch", 0);
	cJSON_AddNullToObject(dfx, "last_error");

	fpga_manager = cJSON_AddObjectToObject(root, "fpga_manager");
	cJSON_AddStringToObject(fpga_manager, "state", snapshot.fpga_manager.state);
	cJSON_AddNumberToObject(fpga_manager, "flags", snapshot.fpga_manager.flags);

	cJSON_AddItemToObject(root, "radio", radio_json(&snapshot.radio));
	cJSON_AddItemToObject(root, "capabilities", capabilities_json(&snapshot.limits));
	cJSON_AddItemToObject(root, "counters", counters_json(&snapshot.counters));
	return root;
}

static cJSON *parameter_schema_json(const struct profile_parameter *parameter)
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
	struct hw_static_id booted;
	cJSON *root = cJSON_CreateObject();
	cJSON *profiles = cJSON_AddArrayToObject(root, "profiles");
	bool static_match;

	hwthread_call(collect_static_id, &booted);
	static_match = static_matches(&booted);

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
		for (int j = 0; info && j < info->parameter_count; j++)
			cJSON_AddItemToArray(parameters, parameter_schema_json(&info->parameters[j]));
		cJSON_AddItemToObject(profile, "parameters", parameters);
		cJSON_AddItemToArray(profiles, profile);
	}
	return root;
}
