/*
 * Profile table contents, one entry per module the service can describe
 */
#include "profiles.h"

#include <stddef.h>

static const struct profile_info profile_table[] = {
	{
		.module_id = 1,
		.title = "No decoder",
		.payload_format = "TEST_U64",
		.parameter_count = 2,
		.parameters = {
			{.name = "frame_period_us", .title = "Frame period", .unit = "us", .type = PROFILE_INTEGER,
			 .min = 1, .max = 4294967295LL, .default_value = 100000, .extension_offset = 0x104},
			{.name = "payload_words", .title = "Payload words per frame", .type = PROFILE_INTEGER,
			 .min = 1, .max = 8188, .default_value = 508, .extension_offset = 0x108},
		},
	},
	{
		.module_id = 3,
		.title = "Spectrum",
		.payload_format = "SPEC_AVG_PEAK_U16",
		.test_only = true,
		.parameter_count = 4,
		.parameters = {
			{.name = "fft_log2", .title = "FFT size, log2", .type = PROFILE_INTEGER,
			 .min = 8, .max = 12, .default_value = 10, .extension_offset = 0x104},
			{.name = "avg_log2", .title = "FFTs averaged per row, log2, used while avg_count is 0",
			 .type = PROFILE_INTEGER, .min = 0, .max = 13, .default_value = 4, .extension_offset = 0x108},
			{.name = "row_period_us", .title = "Row period", .unit = "us", .type = PROFILE_INTEGER,
			 .min = 1000, .max = 4294967295LL, .default_value = 100000, .extension_offset = 0x10C},
			{.name = "avg_count", .title = "FFTs averaged per row, 0 for 2^avg_log2", .type = PROFILE_INTEGER,
			 .min = 0, .max = 65535, .default_value = 0, .extension_offset = 0x118},
		},
	},
	{
		// the order is the FM_* index order in fm.h; fm.c turns the values into registers
		.module_id = 4,
		.title = "FM broadcast",
		.payload_format = "AUDIO_S32",
		.parameter_count = 7,
		.parameters = {
			{.name = "station_hz", .title = "Station", .unit = "Hz", .type = PROFILE_INTEGER,
			 .min = 88100000, .max = 107900000, .required = true, .live = true},
			{.name = "width", .title = "Channel width", .type = PROFILE_ENUM, .min = 0, .max = 0,
			 .choices = {"broadcast"}},
			{.name = "deemphasis", .title = "De-emphasis", .type = PROFILE_ENUM, .min = 0, .max = 2,
			 .choices = {"75us", "50us", "off"}, .live = true},
			{.name = "frame_samples", .title = "Audio samples per frame", .type = PROFILE_INTEGER,
			 .min = 48, .max = 2048, .step = 4, .default_value = 1920},
			{.name = "squelch_dbfs", .title = "Squelch opens at", .unit = "dBFS", .type = PROFILE_NUMBER,
			 .min = -13000, .max = 0, .default_value = PROFILE_VALUE_OFF, .off_allowed = true, .live = true},
			{.name = "squelch_hysteresis_db", .title = "Squelch closes this much lower", .unit = "dB",
			 .type = PROFILE_NUMBER, .min = 0, .max = 3000, .default_value = 300, .live = true},
			{.name = "monitor", .title = "Play the audio under the squelch", .type = PROFILE_BOOLEAN,
			 .min = 0, .max = 1, .live = true},
		},
	},
};

const struct profile_info *profile_info_find(unsigned module_id)
{
	for (size_t i = 0; i < sizeof(profile_table) / sizeof(profile_table[0]); i++)
		if (profile_table[i].module_id == module_id)
			return &profile_table[i];
	return NULL;
}

void profile_defaults(const struct profile_info *info, int64_t *values)
{
	for (int i = 0; i < info->parameter_count; i++)
		values[i] = info->parameters[i].required ? 0 : info->parameters[i].default_value;
}

cJSON *profile_value_json(const struct profile_parameter *parameter, int64_t value)
{
	switch (parameter->type) {
	case PROFILE_NUMBER:
		if (value == PROFILE_VALUE_OFF)
			return cJSON_CreateString("off");
		return cJSON_CreateNumber((double)value / PROFILE_NUMBER_SCALE);
	case PROFILE_BOOLEAN:
		return cJSON_CreateBool(value != 0);
	case PROFILE_ENUM:
		if (value >= 0 && value < PROFILE_CHOICE_MAX && parameter->choices[value])
			return cJSON_CreateString(parameter->choices[value]);
		return cJSON_CreateNull();
	case PROFILE_INTEGER:
	default:
		return cJSON_CreateNumber((double)value);
	}
}

cJSON *profile_parameters_json(const struct profile_info *info, const int64_t *values)
{
	cJSON *object = cJSON_CreateObject();

	for (int i = 0; i < info->parameter_count; i++)
		cJSON_AddItemToObject(object, info->parameters[i].name, profile_value_json(&info->parameters[i], values[i]));
	return object;
}

cJSON *profile_schema_json(const struct profile_parameter *parameter)
{
	static const char *const type_names[] = {"integer", "number", "boolean", "enum"};
	cJSON *object = cJSON_CreateObject();

	cJSON_AddStringToObject(object, "name", parameter->name);
	cJSON_AddStringToObject(object, "title", parameter->title);
	cJSON_AddStringToObject(object, "type", type_names[parameter->type]);
	if (parameter->unit)
		cJSON_AddStringToObject(object, "unit", parameter->unit);
	if (parameter->type == PROFILE_INTEGER || parameter->type == PROFILE_NUMBER) {
		cJSON_AddItemToObject(object, "min", profile_value_json(parameter, parameter->min));
		cJSON_AddItemToObject(object, "max", profile_value_json(parameter, parameter->max));
	}
	if (parameter->step)
		cJSON_AddItemToObject(object, "step", profile_value_json(parameter, parameter->step));
	if (parameter->type == PROFILE_ENUM) {
		cJSON *values = cJSON_AddArrayToObject(object, "values");

		for (int i = 0; i <= parameter->max; i++)
			cJSON_AddItemToArray(values, cJSON_CreateString(parameter->choices[i]));
	}
	if (parameter->off_allowed)
		cJSON_AddBoolToObject(object, "accepts_off", true);
	if (parameter->required)
		cJSON_AddNullToObject(object, "default");
	else
		cJSON_AddItemToObject(object, "default", profile_value_json(parameter, parameter->default_value));
	cJSON_AddBoolToObject(object, "required", parameter->required);
	cJSON_AddBoolToObject(object, "live", parameter->live);
	return object;
}
