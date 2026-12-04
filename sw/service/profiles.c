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
	{
		.module_id = 4,
		.title = "FM broadcast",
		.payload_format = "AUDIO_S32",
		.test_only = true,
		.parameter_count = 6,
		.parameters = {
			{"decimation", "Input samples per 480 kHz sample", NULL, 5, 128, 64, 0x104},
			{"tune_step", "Tuner phase step per input sample, 2^32 per turn", NULL, 0, 4294967295LL, 0, 0x108},
			{"deemph_alpha", "De-emphasis alpha x 65536, 0 for off", NULL, 0, 65535, 3542, 0x110},
			{"frame_samples", "Audio samples per frame, a multiple of 4", NULL, 48, 2048, 1920, 0x114},
			{"squelch_threshold", "Squelch threshold in channel power units, 0 for off", NULL, 0, 65535, 0, 0x128},
			{"squelch_hysteresis", "Squelch hysteresis in channel power units", NULL, 0, 65535, 255, 0x12C},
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
