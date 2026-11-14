/*
 * Board hardware layer, radio part: reads AD936x receive settings from the kernel's IIO sysfs files
 */
#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hw.h"
#include "hw_board.h"

#define IIO_DEVICES "/sys/bus/iio/devices"
#define RADIO_DEVICE_NAME "ad9361-phy"

// receive input pairs this board wires to a connector; the driver lists more than exist on the board
static const char *const wired_rf_ports[] = {"A_BALANCED"};

#define TX_LO_POWERDOWN "out_altvoltage1_TX_LO_powerdown"
// the largest attenuation the transmit attenuators take, in the form the driver's gain file uses
#define TX_MAX_ATTENUATION "-89.75"

static char radio_dir[288];

static int radio_text(const char *file, char *text, size_t size);
static int radio_write(const char *file, const char *text);

/* Power down the transmit oscillator and set both transmit attenuators to their maximum */
static int disable_tx(void)
{
	char text[16];
	int result;

	if ((result = radio_write(TX_LO_POWERDOWN, "1")) != 0 ||
	    (result = radio_write("out_voltage0_hardwaregain", TX_MAX_ATTENUATION)) != 0 ||
	    (result = radio_write("out_voltage1_hardwaregain", TX_MAX_ATTENUATION)) != 0 ||
	    (result = radio_text(TX_LO_POWERDOWN, text, sizeof(text))) != 0)
		return result;
	return strcmp(text, "1") == 0 ? 0 : -EIO;
}

int board_radio_open(void)
{
	DIR *directory = opendir(IIO_DEVICES);
	struct dirent *entry;
	char path[320], name[64];
	int result = -ENOENT;

	if (!directory)
		return -errno;
	while ((entry = readdir(directory)) != NULL) {
		if (strncmp(entry->d_name, "iio:device", 10) != 0 || strlen(entry->d_name) > 32)
			continue;
		snprintf(path, sizeof(path), IIO_DEVICES "/%s/name", entry->d_name);
		if (board_read_text(path, name, sizeof(name)) != 0 || strcmp(name, RADIO_DEVICE_NAME) != 0)
			continue;
		snprintf(radio_dir, sizeof(radio_dir), IIO_DEVICES "/%s", entry->d_name);
		result = 0;
		break;
	}
	closedir(directory);
	return result == 0 ? disable_tx() : result;
}

static int radio_write(const char *file, const char *text)
{
	char path[352];

	snprintf(path, sizeof(path), "%s/%s", radio_dir, file);
	return board_write_text(path, text);
}

static int radio_write_integer(const char *file, int64_t value)
{
	char text[32];

	snprintf(text, sizeof(text), "%lld", (long long)value);
	return radio_write(file, text);
}

static int radio_text(const char *file, char *text, size_t size)
{
	char path[352];

	snprintf(path, sizeof(path), "%s/%s", radio_dir, file);
	return board_read_text(path, text, size);
}

static int radio_integer(const char *file, int64_t *value)
{
	char text[64], *end;
	int result = radio_text(file, text, sizeof(text));

	if (result != 0)
		return result;
	*value = strtoll(text, &end, 10);
	return end == text ? -EIO : 0;
}

/* Parse a range file of the form "[min step max]" */
static int radio_range(const char *file, struct hw_range *range, int *step)
{
	char text[96];
	long long min, increment, max;
	int result = radio_text(file, text, sizeof(text));

	if (result != 0)
		return result;
	if (sscanf(text, "[%lld %lld %lld]", &min, &increment, &max) != 3)
		return -EIO;
	range->min = min;
	range->max = max;
	if (step)
		*step = (int)increment;
	return 0;
}

static bool list_has_word(const char *list, const char *word)
{
	size_t length = strlen(word);

	for (const char *found = strstr(list, word); found; found = strstr(found + 1, word)) {
		if ((found == list || found[-1] == ' ') && (found[length] == ' ' || found[length] == '\0'))
			return true;
	}
	return false;
}

int hw_read_radio(struct hw_radio *radio)
{
	char text[64], *end;
	double gain;
	int result;

	memset(radio, 0, sizeof(*radio));
	if ((result = radio_integer("out_altvoltage0_RX_LO_frequency", &radio->center_frequency_hz)) != 0 ||
	    (result = radio_integer("in_voltage_sampling_frequency", &radio->sample_rate_sps)) != 0 ||
	    (result = radio_integer("in_voltage_rf_bandwidth", &radio->rf_bandwidth_hz)) != 0 ||
	    (result = radio_text("in_voltage0_gain_control_mode", radio->gain_mode, sizeof(radio->gain_mode))) != 0 ||
	    (result = radio_text("in_voltage0_rf_port_select", radio->rf_port, sizeof(radio->rf_port))) != 0 ||
	    (result = radio_text("in_voltage0_hardwaregain", text, sizeof(text))) != 0)
		return result;
	gain = strtod(text, &end);
	if (end == text)
		return -EIO;
	radio->gain_db = (int)(gain < 0 ? gain - 0.5 : gain + 0.5);
	// an unreadable state counts as enabled, so a fault here is never reported as safe
	radio->tx_lo_enabled = radio_text(TX_LO_POWERDOWN, text, sizeof(text)) != 0 || strcmp(text, "1") != 0;
	return 0;
}

int hw_write_radio_center_frequency(int64_t hz)
{
	return radio_write_integer("out_altvoltage0_RX_LO_frequency", hz);
}

int hw_write_radio_sample_rate(int64_t sps)
{
	struct hw_range range;

	// the driver rounds its advertised minimum down and then refuses that exact value;
	// one hertz more is accepted and reads back as the minimum
	if (radio_range("in_voltage_sampling_frequency_available", &range, NULL) == 0 && sps == range.min)
		sps++;
	return radio_write_integer("in_voltage_sampling_frequency", sps);
}

int hw_write_radio_rf_bandwidth(int64_t hz)
{
	return radio_write_integer("in_voltage_rf_bandwidth", hz);
}

int hw_write_radio_gain_mode(const char *mode)
{
	return radio_write("in_voltage0_gain_control_mode", mode);
}

int hw_write_radio_gain(int db)
{
	return radio_write_integer("in_voltage0_hardwaregain", db);
}

int hw_read_radio_limits(struct hw_radio_limits *limits)
{
	char text[256], *word, *state;
	int result;

	memset(limits, 0, sizeof(*limits));
	if ((result = radio_range("out_altvoltage0_RX_LO_frequency_available", &limits->center_frequency_hz, NULL)) != 0 ||
	    (result = radio_range("in_voltage_sampling_frequency_available", &limits->sample_rate_sps, NULL)) != 0 ||
	    (result = radio_range("in_voltage_rf_bandwidth_available", &limits->rf_bandwidth_hz, NULL)) != 0 ||
	    (result = radio_range("in_voltage0_hardwaregain_available", &limits->gain_db, &limits->gain_step_db)) != 0 ||
	    (result = radio_text("in_voltage_rf_port_select_available", text, sizeof(text))) != 0)
		return result;
	for (size_t i = 0; i < sizeof(wired_rf_ports) / sizeof(wired_rf_ports[0]); i++) {
		if (list_has_word(text, wired_rf_ports[i]) && limits->rf_port_count < HW_CHOICE_MAX)
			snprintf(limits->rf_ports[limits->rf_port_count++], HW_TEXT_MAX, "%s", wired_rf_ports[i]);
	}
	if ((result = radio_text("in_voltage_gain_control_mode_available", text, sizeof(text))) != 0)
		return result;
	for (word = strtok_r(text, " ", &state); word && limits->gain_mode_count < HW_CHOICE_MAX;
	     word = strtok_r(NULL, " ", &state))
		snprintf(limits->gain_modes[limits->gain_mode_count++], HW_TEXT_MAX, "%s", word);
	return 0;
}
