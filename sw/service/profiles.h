/*
 * Profile table: what the service knows about each module beyond the manifest
 * Titles, payload format and the parameter schema the UI builds its controls from
 */
#ifndef PROFILES_H
#define PROFILES_H

#include <stdbool.h>
#include <stdint.h>

#define PROFILE_PARAMETER_MAX 8

struct profile_parameter {
	const char *name;
	const char *title;
	const char *unit;
	int64_t min, max, default_value;
	uint32_t extension_offset;
};

struct profile_info {
	unsigned module_id;
	const char *title;
	const char *payload_format;
	// kept for tests: listed with offered false, so the UI does not show it as a choice
	bool test_only;
	unsigned input_samples_per_frame;
	int parameter_count;
	struct profile_parameter parameters[PROFILE_PARAMETER_MAX];
};

/* Table entry for a module ID, or NULL if the service has no description of that module */
const struct profile_info *profile_info_find(unsigned module_id);

#endif
