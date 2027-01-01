/*
 * DFX manifest reader: parses the JSON file into fixed-size records and rejects incomplete entries
 */
#include "manifest.h"

#include <libgen.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"

#define TEXT_FILE_MAX (1024 * 1024)

char *read_text_file(const char *path)
{
	FILE *file = fopen(path, "rb");
	char *text = NULL;
	long size;

	if (!file)
		return NULL;
	if (fseek(file, 0, SEEK_END) == 0 && (size = ftell(file)) >= 0 && size <= TEXT_FILE_MAX &&
	    fseek(file, 0, SEEK_SET) == 0) {
		text = malloc((size_t)size + 1);
		if (text && fread(text, 1, (size_t)size, file) == (size_t)size) {
			text[size] = '\0';
		} else {
			free(text);
			text = NULL;
		}
	}
	fclose(file);
	return text;
}

/* Copy a required string member; fails if it is missing, not a string, empty or too long */
static int copy_string(const cJSON *object, const char *key, char *out, size_t size)
{
	const cJSON *item = cJSON_GetObjectItemCaseSensitive(object, key);

	if (!cJSON_IsString(item) || item->valuestring[0] == '\0' || strlen(item->valuestring) >= size)
		return -1;
	memcpy(out, item->valuestring, strlen(item->valuestring) + 1);
	return 0;
}

static int parse_module(const cJSON *entry, struct manifest_module *module)
{
	const cJSON *module_id = cJSON_GetObjectItemCaseSensitive(entry, "module_id");
	const cJSON *clean = cJSON_GetObjectItemCaseSensitive(entry, "clean");

	if (!cJSON_IsNumber(module_id) || module_id->valuedouble < 1 || module_id->valuedouble > 0xFFFF ||
	    !cJSON_IsBool(clean))
		return -1;
	module->module_id = (unsigned)module_id->valuedouble;
	module->clean = cJSON_IsTrue(clean);
	if (copy_string(entry, "name", module->name, sizeof(module->name)) ||
	    copy_string(entry, "module_version", module->version, sizeof(module->version)) ||
	    copy_string(entry, "rm_abi", module->rm_abi, sizeof(module->rm_abi)) ||
	    copy_string(entry, "build_id", module->build_id, sizeof(module->build_id)) ||
	    copy_string(entry, "partial", module->partial, sizeof(module->partial)) ||
	    copy_string(entry, "partial_sha256", module->partial_sha256, sizeof(module->partial_sha256)) ||
	    copy_string(entry, "overlay", module->overlay, sizeof(module->overlay)) ||
	    copy_string(entry, "overlay_sha256", module->overlay_sha256, sizeof(module->overlay_sha256)))
		return -1;
	return 0;
}

static int parse_manifest(const cJSON *root, struct manifest *manifest, char *error, size_t error_size)
{
	const cJSON *static_design = cJSON_GetObjectItemCaseSensitive(root, "static");
	const cJSON *modules = cJSON_GetObjectItemCaseSensitive(root, "modules");
	const cJSON *clean = cJSON_GetObjectItemCaseSensitive(static_design, "clean");
	const cJSON *commit_time = cJSON_GetObjectItemCaseSensitive(static_design, "commit_time");
	const cJSON *entry;

	if (!cJSON_IsObject(static_design) || !cJSON_IsBool(clean) || !cJSON_IsNumber(commit_time) ||
	    copy_string(static_design, "commit", manifest->static_commit, sizeof(manifest->static_commit))) {
		snprintf(error, error_size, "manifest has no valid static section");
		return -1;
	}
	manifest->static_clean = cJSON_IsTrue(clean);
	manifest->static_commit_time = (int64_t)commit_time->valuedouble;

	if (!cJSON_IsObject(modules)) {
		snprintf(error, error_size, "manifest has no modules section");
		return -1;
	}
	cJSON_ArrayForEach(entry, modules) {
		if (manifest->module_count == MANIFEST_MODULE_MAX) {
			snprintf(error, error_size, "manifest lists more than %d modules", MANIFEST_MODULE_MAX);
			return -1;
		}
		if (parse_module(entry, &manifest->modules[manifest->module_count]) != 0) {
			snprintf(error, error_size, "manifest module %s is incomplete", entry->string);
			return -1;
		}
		manifest->module_count++;
	}
	return 0;
}

int manifest_load(const char *path, struct manifest *manifest, char *error, size_t error_size)
{
	char path_copy[sizeof(manifest->directory)];
	char *text;
	cJSON *root;
	int result;

	memset(manifest, 0, sizeof(*manifest));
	if (!path || strlen(path) >= sizeof(path_copy)) {
		snprintf(error, error_size, "manifest path is missing or too long");
		return -1;
	}
	text = read_text_file(path);
	if (!text) {
		snprintf(error, error_size, "cannot read manifest %s", path);
		return -1;
	}
	root = cJSON_Parse(text);
	free(text);
	if (!root) {
		snprintf(error, error_size, "manifest %s is not valid JSON", path);
		return -1;
	}
	result = parse_manifest(root, manifest, error, error_size);
	cJSON_Delete(root);
	// a rejected manifest allows nothing, not even the entries read before the bad one
	if (result != 0)
		memset(manifest, 0, sizeof(*manifest));

	// dirname may modify its argument, so it works on a copy
	strcpy(path_copy, path);
	snprintf(manifest->directory, sizeof(manifest->directory), "%s", dirname(path_copy));
	return result;
}

const struct manifest_module *manifest_find_by_id(const struct manifest *manifest, unsigned module_id)
{
	for (int i = 0; i < manifest->module_count; i++)
		if (manifest->modules[i].module_id == module_id)
			return &manifest->modules[i];
	return NULL;
}

const struct manifest_module *manifest_find_by_name(const struct manifest *manifest, const char *name)
{
	for (int i = 0; i < manifest->module_count; i++)
		if (strcmp(manifest->modules[i].name, name) == 0)
			return &manifest->modules[i];
	return NULL;
}
