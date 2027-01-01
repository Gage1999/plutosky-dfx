/*
 * DFX manifest reader
 * The manifest pairs one static build with the modules built against it and is the allow list of loadable modules
 */
#ifndef MANIFEST_H
#define MANIFEST_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MANIFEST_MODULE_MAX 16

struct manifest_module {
	char name[32];
	unsigned module_id;
	char version[16];
	char rm_abi[8];
	char build_id[48];
	bool clean;
	char partial[160];
	char partial_sha256[65];
	char overlay[160];
	char overlay_sha256[65];
};

struct manifest {
	char directory[256];
	// why the file could not be used, empty when it was; the list then holds no module
	char problem[160];
	char static_commit[41];
	bool static_clean;
	int64_t static_commit_time;
	int module_count;
	struct manifest_module modules[MANIFEST_MODULE_MAX];
};

/* Load and check a manifest file; on failure returns -1 with a reason in error and lists no module */
int manifest_load(const char *path, struct manifest *manifest, char *error, size_t error_size);

const struct manifest_module *manifest_find_by_id(const struct manifest *manifest, unsigned module_id);
const struct manifest_module *manifest_find_by_name(const struct manifest *manifest, const char *name);

/* Read a whole text file into a malloc'd, NUL-terminated buffer; NULL if missing or over 1 MiB */
char *read_text_file(const char *path);

#endif
