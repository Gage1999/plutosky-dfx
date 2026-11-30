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
			{"frame_period_us", "Frame period", "us", 1, 4294967295LL, 100000, 0x104},
			{"payload_words", "Payload words per frame", NULL, 1, 8188, 508, 0x108},
		},
	},
	{
		.module_id = 3,
		.title = "Spectrum",
		.payload_format = "SPEC_AVG_PEAK_U16",
		.test_only = true,
		.parameter_count = 4,
		.parameters = {
			{"fft_log2", "FFT size, log2", NULL, 8, 12, 10, 0x104},
			{"avg_log2", "FFTs averaged per row, log2, used while avg_count is 0", NULL, 0, 13, 4, 0x108},
			{"row_period_us", "Row period", "us", 1000, 4294967295LL, 100000, 0x10C},
			{"avg_count", "FFTs averaged per row, 0 for 2^avg_log2", NULL, 0, 65535, 0, 0x118},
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
