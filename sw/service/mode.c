/*
 * Core logic for module switching
 * A request is checked on the caller's thread, then the switch runs as one job on the hardware
 * thread, so every other hardware request waits behind it. Other threads read a copy of the state
 */
#include "mode.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "capture.h"
#include "fm.h"
#include "hw.h"
#include "hwthread.h"
#include "profiles.h"
#include "sha256.h"
#include "stream.h"
#include "ws.h"

struct failure {
	const char *stage;
	const char *code;
	char message[200];
	// a failed load the kernel cannot undo: nothing more can be loaded until the board is reset
	bool unrecoverable;
};

// written by the thread that claims the switch, read by the hardware thread once the job runs
static struct {
	const struct manifest_module *target;
	const struct profile_info *info;
	int64_t parameters[PROFILE_PARAMETER_MAX];
	char profile[32];
	bool refused;
	struct failure refusal;
} pending;

static const struct manifest *manifest;
static struct hw_static_id booted_static;
static pthread_mutex_t view_lock = PTHREAD_MUTEX_INITIALIZER;
static struct mode_view view;

static void read_static_id(void *unused)
{
	(void)unused;
	if (hw_read_static_id(&booted_static) != 0)
		memset(&booted_static, 0, sizeof(booted_static));
}

void mode_init(const struct manifest *service_manifest)
{
	manifest = service_manifest;
	hwthread_call(read_static_id, NULL);
}

void mode_get_view(struct mode_view *copy)
{
	pthread_mutex_lock(&view_lock);
	*copy = view;
	pthread_mutex_unlock(&view_lock);
}

bool mode_switching(void)
{
	struct mode_view current;

	mode_get_view(&current);
	return current.switching;
}

const char *mode_state_name(void)
{
	struct mode_view current;
	struct stream_view stream;

	mode_get_view(&current);
	stream_get_view(&stream);
	if (current.switching)
		return "SWITCHING";
	if (current.degraded)
		return "DEGRADED";
	return stream.running ? "ACTIVE" : "IDLE";
}

bool mode_static_matches(void)
{
	return manifest->static_commit[0] != '\0' && strcmp(booted_static.commit, manifest->static_commit) == 0 &&
	       booted_static.clean == manifest->static_clean;
}

static void module_path(char *path, size_t size, const char *file)
{
	snprintf(path, size, "%s/%s", manifest->directory, file);
}

/* Compare a module file with its hash in the manifest; false with the reason in message */
static bool file_matches(const char *file, const char *expected, char *message, size_t size)
{
	char path[512], hex[SHA256_HEX_BYTES];
	int result;

	module_path(path, sizeof(path), file);
	if ((result = sha256_file_hex(path, hex)) != 0) {
		snprintf(message, size, "%.80s cannot be read: %s", file, strerror(-result));
		return false;
	}
	if (strcmp(hex, expected) != 0) {
		snprintf(message, size, "%.80s does not match its hash in the manifest", file);
		return false;
	}
	return true;
}

/* Everything that can be checked without touching the PL: the static design and both file hashes */
static bool loadable(const struct manifest_module *module, char *message, size_t size)
{
	if (!mode_static_matches()) {
		snprintf(message, size, "the modules were built for static design %.8s, not the booted %.8s",
			 manifest->static_commit, booted_static.commit);
		return false;
	}
	if (!profile_info_find(module->module_id)) {
		snprintf(message, size, "the service has no profile for module %u", module->module_id);
		return false;
	}
	return file_matches(module->partial, module->partial_sha256, message, size) &&
	       file_matches(module->overlay, module->overlay_sha256, message, size);
}

static cJSON *transition_event(unsigned id, const char *state, const char *stage)
{
	cJSON *event = cJSON_CreateObject();

	cJSON_AddStringToObject(event, "type", "transition");
	cJSON_AddNumberToObject(event, "transition_id", id);
	cJSON_AddStringToObject(event, "state", state);
	if (stage)
		cJSON_AddStringToObject(event, "stage", stage);
	else
		cJSON_AddNullToObject(event, "stage");
	return event;
}

static void enter_stage(const char *stage)
{
	unsigned id;

	pthread_mutex_lock(&view_lock);
	view.stage = stage;
	id = view.transition_id;
	pthread_mutex_unlock(&view_lock);
	ws_broadcast_event(transition_event(id, "SWITCHING", stage));
}

static bool fail(struct failure *failure, const char *stage, const char *code, int result, const char *what)
{
	failure->stage = stage;
	failure->code = code;
	failure->unrecoverable = result == -ENOTRECOVERABLE;
	if (failure->unrecoverable)
		snprintf(failure->message, sizeof(failure->message), "%s; the board must be reset before another load", what);
	else if (result != 0)
		snprintf(failure->message, sizeof(failure->message), "%s: %s", what, strerror(-result));
	else
		snprintf(failure->message, sizeof(failure->message), "%s", what);
	return false;
}

/* Compare the identity registers of the module that answers with its manifest entry */
static bool identity_matches(const struct manifest_module *module, struct failure *failure)
{
	struct hw_module_id id;
	unsigned major = 0, minor = 0;
	uint32_t build = (uint32_t)strtoul(module->build_id, NULL, 16);
	char text[160];
	int result = hw_read_module_id(&id);

	if (result != 0)
		return fail(failure, "PROBE_AND_SELF_TEST", "no_answer", result, "the module's identity cannot be read");
	sscanf(module->rm_abi, "%u.%u", &major, &minor);
	if (id.module_id == module->module_id && id.abi_major == major && id.abi_minor == minor && id.build_id == build)
		return true;
	snprintf(text, sizeof(text), "the module reports ID %u, interface %u.%u, build %08x; the manifest has %u, %s, %s",
		 id.module_id, id.abi_major, id.abi_minor, id.build_id, module->module_id, module->rm_abi,
		 module->build_id);
	return fail(failure, "PROBE_AND_SELF_TEST", "identity_mismatch", 0, text);
}

/*
 * Replace whatever is in the partition with the given module and prove it: remove, load, release,
 * identity, self-test. The stream must be stopped. announce publishes each stage to clients
 */
static bool replace_module(const struct manifest_module *module, bool announce, struct failure *failure)
{
	char partial[512], overlay[512];
	int result;

	module_path(partial, sizeof(partial), module->partial);
	module_path(overlay, sizeof(overlay), module->overlay);
	if (announce)
		enter_stage("LOAD_RM");
	if ((result = hw_module_remove()) != 0)
		return fail(failure, "LOAD_RM", "remove_failed", result, "the previous module could not be removed");
	if (announce)
		enter_stage("APPLY_OVERLAY");
	if ((result = hw_module_load(partial, overlay)) == -ENODEV)
		return fail(failure, "APPLY_OVERLAY", "load_failed", 0,
			    "the kernel did not apply the module's overlay; the FPGA manager reports no error");
	if (result != 0)
		return fail(failure, "APPLY_OVERLAY", "load_failed", result, "the partial bitstream could not be loaded");
	if (announce)
		enter_stage("PROBE_AND_SELF_TEST");
	if ((result = hw_module_release()) != 0)
		return fail(failure, "PROBE_AND_SELF_TEST", "no_answer", result, "the module does not answer after the load");
	if (!identity_matches(module, failure))
		return false;
	if ((result = hw_module_self_test()) != 0)
		return fail(failure, "PROBE_AND_SELF_TEST", "self_test_failed", result, "the module failed its self-test");
	return true;
}


/* A module to go back to after a failed switch, with the parameters to start it with */
struct restore_point {
	const struct manifest_module *module;
	const struct profile_info *info;
	int64_t parameters[PROFILE_PARAMETER_MAX];
};

/* Note the module that is running now and its parameters; module stays NULL when none is, or it is not a known profile */
static void capture_restore_point(struct restore_point *point)
{
	struct hw_module_id id;

	memset(point, 0, sizeof(*point));
	if (hw_read_module_id(&id) != 0)
		return;
	point->module = manifest_find_by_id(manifest, id.module_id);
	point->info = profile_info_find(id.module_id);
	if (!point->module || !point->info) {
		point->module = NULL;
		return;
	}
	stream_get_parameters(point->info, point->parameters);
}

/* Load, prove and start one module; false with the reason in message */
static bool restore(const struct restore_point *point, char *message, size_t size)
{
	struct failure failure = {0};
	struct api_error error = {0};

	if (!loadable(point->module, message, size))
		return false;
	if (!replace_module(point->module, false, &failure)) {
		snprintf(message, size, "%s", failure.message);
		return false;
	}
	stream_set_parameters(point->info, point->parameters);
	if (!stream_start(&error)) {
		snprintf(message, size, "%s", error.message);
		return false;
	}
	return true;
}

/* Add a failed restore to the message: once per module, and without repeating a reason already given */
static void note_failed_restore(struct mode_error *error, const char *name, const char *reason)
{
	size_t used = strlen(error->message);
	char note[64];

	snprintf(note, sizeof(note), "restoring %s failed", name);
	if (strstr(error->message, note))
		return;
	if (strstr(error->message, reason))
		snprintf(error->message + used, sizeof(error->message) - used, "; %s too", note);
	else
		snprintf(error->message + used, sizeof(error->message) - used, "; %s: %s", note, reason);
}

/*
 * Record the failure, then bring back a working stream: the module that ran before the switch with
 * its parameters, or failing that the rollback profile with its defaults
 * With nothing restored the partition is left in reset and the state is DEGRADED
 */
static void roll_back(const struct failure *failure, const struct restore_point *before, const char *log_reference)
{
	struct restore_point fallback = {.module = manifest_find_by_name(manifest, MODE_ROLLBACK_PROFILE)};
	const struct restore_point *candidates[] = {before, &fallback};
	const struct manifest_module *restored = NULL;
	struct mode_error error = {0};
	char reason[200];
	cJSON *event, *detail;

	enter_stage("ROLLBACK");
	snprintf(error.stage, sizeof(error.stage), "%s", failure->stage);
	snprintf(error.code, sizeof(error.code), "%s", failure->code);
	snprintf(error.message, sizeof(error.message), "%s", failure->message);
	snprintf(error.log_reference, sizeof(error.log_reference), "%s", log_reference);
	snprintf(error.profile, sizeof(error.profile), "%s", pending.profile);
	fprintf(stderr, "mode: switch to %s failed at %s: %s\n", pending.profile, failure->stage, failure->message);

	if (fallback.module && (fallback.info = profile_info_find(fallback.module->module_id)) != NULL)
		profile_defaults(fallback.info, fallback.parameters);
	else
		fallback.module = NULL;
	for (size_t i = 0; i < sizeof(candidates) / sizeof(candidates[0]) && !restored && !failure->unrecoverable; i++) {
		if (!candidates[i]->module)
			continue;
		if (restore(candidates[i], reason, sizeof(reason))) {
			restored = candidates[i]->module;
		} else {
			note_failed_restore(&error, candidates[i]->module->name, reason);
			fprintf(stderr, "mode: restoring %s failed: %s\n", candidates[i]->module->name, reason);
		}
	}
	if (restored)
		snprintf(error.restored, sizeof(error.restored), "%s", restored->name);
	else
		// nothing proven is in the partition, so it stays in reset and no module is reported
		hw_module_remove();

	pthread_mutex_lock(&view_lock);
	error.transition_id = view.transition_id;
	view.last_error = error;
	view.has_error = true;
	view.switch_failures++;
	view.switching = false;
	view.degraded = !restored;
	view.stage = NULL;
	pthread_mutex_unlock(&view_lock);

	event = transition_event(error.transition_id, restored ? "ACTIVE" : "DEGRADED", NULL);
	cJSON_AddStringToObject(event, "outcome", "rolled_back");
	detail = cJSON_AddObjectToObject(event, "error");
	cJSON_AddStringToObject(detail, "stage", error.stage);
	cJSON_AddStringToObject(detail, "code", error.code);
	cJSON_AddStringToObject(detail, "message", error.message);
	cJSON_AddStringToObject(detail, "log_reference", error.log_reference);
	cJSON_AddStringToObject(detail, "profile", error.profile);
	if (restored)
		cJSON_AddStringToObject(detail, "restored", error.restored);
	else
		cJSON_AddNullToObject(detail, "restored");
	ws_broadcast_event(event);
}

static void run_transition(void *unused)
{
	struct failure failure = {0};
	struct api_error error = {0};
	struct restore_point before;
	char log_reference[64];
	unsigned id;
	cJSON *event;

	(void)unused;
	hw_log_reference(log_reference, sizeof(log_reference));
	capture_restore_point(&before);
	enter_stage("STOP_INGRESS");
	enter_stage("DRAIN");
	stream_pause("switch");
	enter_stage("QUIESCED");

	if (pending.refused) {
		roll_back(&pending.refusal, &before, log_reference);
		return;
	}
	if (replace_module(pending.target, true, &failure)) {
		bool fm = pending.info->module_id == FM_MODULE_ID;
		cJSON *park = NULL;

		enter_stage("CONFIGURE");
		stream_set_parameters(pending.info, pending.parameters);
		if (fm && !fm_set_radio_for_load(&error))
			fail(&failure, "CONFIGURE", "configure_failed", 0, error.message);
		else if (!stream_start(&error))
			fail(&failure, "CONFIGURE", "configure_failed", 0, error.message);
		else if (fm) {
			enter_stage("PARK");
			if (!fm_park(&park, &error))
				fail(&failure, "PARK", "park_failed", 0, error.message);
			cJSON_Delete(park);
		}
	}
	if (failure.stage) {
		roll_back(&failure, &before, log_reference);
		return;
	}

	pthread_mutex_lock(&view_lock);
	view.switching = false;
	view.degraded = false;
	view.stage = NULL;
	id = view.transition_id;
	pthread_mutex_unlock(&view_lock);
	event = transition_event(id, "ACTIVE", NULL);
	cJSON_AddStringToObject(event, "outcome", "ok");
	ws_broadcast_event(event);
}

/* Take the one switching slot; returns the new transition's ID, or 0 when a switch is already running */
static unsigned claim(void)
{
	unsigned id = 0;

	pthread_mutex_lock(&view_lock);
	if (!view.switching) {
		view.switching = true;
		view.stage = "STOP_INGRESS";
		id = ++view.transition_id;
	}
	pthread_mutex_unlock(&view_lock);
	return id;
}

cJSON *mode_request(const cJSON *request, struct api_error *error)
{
	const cJSON *item, *profile = NULL, *values = NULL;
	const struct manifest_module *module;
	const struct profile_info *info;
	int64_t parameters[PROFILE_PARAMETER_MAX] = {0};
	unsigned given = 0;
	char reason[200];
	unsigned id;
	cJSON *reply;

	cJSON_ArrayForEach(item, request) {
		if (strcmp(item->string, "profile") == 0) {
			profile = item;
		} else if (strcmp(item->string, "parameters") == 0) {
			values = item;
		} else {
			api_error_set(error, 400, "unknown_field", item->string, "%.40s is not a mode setting", item->string);
			return NULL;
		}
	}
	if (!cJSON_IsString(profile)) {
		api_error_set(error, 400, "invalid_value", "profile", "profile must be a profile name");
		return NULL;
	}
	if (values && !cJSON_IsObject(values)) {
		api_error_set(error, 400, "invalid_value", "parameters", "parameters must be an object");
		return NULL;
	}
	module = manifest_find_by_name(manifest, profile->valuestring);
	if (!module) {
		api_error_set(error, 404, "not_found", "profile", "there is no profile named %.40s", profile->valuestring);
		return NULL;
	}
	info = profile_info_find(module->module_id);
	if (info) {
		profile_defaults(info, parameters);
		if (values && !stream_parse_parameters(info, module->name, values, parameters, &given, error))
			return NULL;
		for (int i = 0; i < info->parameter_count; i++) {
			if (info->parameters[i].required && !(given & 1u << i)) {
				api_error_set(error, 400, "invalid_value", info->parameters[i].name, "%s is required: it has no default",
					      info->parameters[i].name);
				return NULL;
			}
		}
		// loading fm-v1 sets the radio, which a recording holds
		if (info->module_id == FM_MODULE_ID && capture_holds_radio()) {
			api_error_set(error, 409, "wrong_state", NULL, "%s sets the radio, which a recording holds", module->name);
			return NULL;
		}
	}
	// answered before the file hashes are computed, so a second request is refused at once
	if (mode_switching()) {
		api_error_set(error, 409, "busy", NULL, "a module switch is already running");
		return NULL;
	}
	if (!loadable(module, reason, sizeof(reason))) {
		api_error_set(error, 409, "wrong_state", NULL, "%s cannot be loaded: %.110s", module->name, reason);
		return NULL;
	}
	if ((id = claim()) == 0) {
		api_error_set(error, 409, "busy", NULL, "a module switch is already running");
		return NULL;
	}
	pending.target = module;
	pending.info = info;
	memcpy(pending.parameters, parameters, sizeof(parameters));
	snprintf(pending.profile, sizeof(pending.profile), "%s", module->name);
	pending.refused = false;
	if (hwthread_post(run_transition, NULL) != 0) {
		pthread_mutex_lock(&view_lock);
		view.switching = false;
		view.stage = NULL;
		pthread_mutex_unlock(&view_lock);
		api_error_set(error, 500, "internal", NULL, "out of memory");
		return NULL;
	}
	reply = cJSON_CreateObject();
	cJSON_AddNumberToObject(reply, "transition_id", id);
	cJSON_AddStringToObject(reply, "state", "SWITCHING");
	return reply;
}

void mode_load_default(const char *profile)
{
	const struct manifest_module *module = manifest_find_by_name(manifest, profile);
	char reason[200];

	if (claim() == 0)
		return;
	snprintf(reason, sizeof(reason), "%s", manifest->problem[0] ? manifest->problem : "it is not in the manifest");
	memset(&pending, 0, sizeof(pending));
	snprintf(pending.profile, sizeof(pending.profile), "%.31s", profile);
	if (module && loadable(module, reason, sizeof(reason))) {
		pending.target = module;
		pending.info = profile_info_find(module->module_id);
		profile_defaults(pending.info, pending.parameters);
	} else {
		pending.refused = true;
		pending.refusal.stage = "LOAD_RM";
		pending.refusal.code = "not_loadable";
		snprintf(pending.refusal.message, sizeof(pending.refusal.message), "default profile %.40s cannot be loaded: %.110s",
			 profile, reason);
	}
	if (hwthread_post(run_transition, NULL) != 0) {
		fprintf(stderr, "mode: cannot start the default profile load\n");
		pthread_mutex_lock(&view_lock);
		view.switching = false;
		view.stage = NULL;
		pthread_mutex_unlock(&view_lock);
	}
}
