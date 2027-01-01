/*
 * Profile table: what the service knows about each module beyond the manifest
 * Titles, payload format and the parameter schema the UI builds its controls from
 */
#ifndef PROFILES_H
#define PROFILES_H

#include <stdbool.h>
#include <stdint.h>

#include "cJSON.h"

#define PROFILE_PARAMETER_MAX 8
#define PROFILE_CHOICE_MAX 4
// a number parameter is kept as a whole count of hundredths
#define PROFILE_NUMBER_SCALE 100
// kept for a number parameter whose value is the string "off"
#define PROFILE_VALUE_OFF INT64_MIN

enum profile_type {
	PROFILE_INTEGER,
	PROFILE_NUMBER,
	PROFILE_BOOLEAN,
	PROFILE_ENUM,
};

struct profile_parameter {
	const char *name;
	const char *title;
	const char *unit;
	enum profile_type type;
	// in the kept form: hundredths for a number, the choice's index for an enum, 0 or 1 for a boolean
	int64_t min, max, default_value;
	// accepted values are min plus a whole number of steps; 0 for any
	int64_t step;
	const char *choices[PROFILE_CHOICE_MAX];
	// no default: a load must give it
	bool required;
	// applied while the stream runs, with no new epoch
	bool live;
	// a number that also takes the string "off"
	bool off_allowed;
	// the extension register the value is written to at start; 0 when the profile's own code writes the registers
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

/* Fill values with each parameter's default; a required parameter gets 0 */
void profile_defaults(const struct profile_info *info, int64_t *values);

/* A kept value as the API shows it: a number, a string, a boolean, or "off" */
cJSON *profile_value_json(const struct profile_parameter *parameter, int64_t value);

/* Every kept value of a profile under its parameter's name, as the API shows them */
cJSON *profile_parameters_json(const struct profile_info *info, const int64_t *values);

/* The schema entry of one parameter, as GET /api/v1/profiles lists it */
cJSON *profile_schema_json(const struct profile_parameter *parameter);

#endif
