/*
 * Board hardware layer, module part: replaces the module in the partition through the FPGA manager
 * and a device tree overlay, then releases and self-tests it
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "hw.h"
#include "hw_board.h"

#define FIRMWARE_DIR "/lib/firmware"
#define OVERLAY_SLOT "/sys/kernel/config/device-tree/overlays/rm"
#define MODULE_DEVICE_NAME "rm"
#define OVERLAY_BYTES_MAX 65536
#define COPY_BYTES 65536

#define RM_SCRATCH 0x01Cu
#define RM_CONTROL_SELFTEST_START (1u << 1)
#define RM_STATUS_SELFTEST_BUSY (1u << 1)
#define RM_STATUS_SELFTEST_PASS (1u << 2)
#define RM_STATUS_SELFTEST_FAIL (1u << 3)
#define SCRATCH_PATTERN 0x5A5AC3C3u
#define SELFTEST_TIMEOUT_MS 20

static bool module_device_exists(void)
{
	struct uio_map probe = {.fd = -1};
	int result = board_uio_open(MODULE_DEVICE_NAME, 0, false, &probe);

	board_uio_close(&probe);
	return result == 0;
}

static int write_all(int fd, const char *data, size_t bytes)
{
	while (bytes > 0) {
		ssize_t count = write(fd, data, bytes);

		if (count < 0)
			return -errno;
		data += count;
		bytes -= (size_t)count;
	}
	return 0;
}

/* Copy a file into the firmware directory under its own name, replacing an older copy only when complete */
/*
 * Remove an overlay slot whose apply failed, when the kernel says it reverted the overlay itself
 * Returns 0 when the slot is gone, -ENOTRECOVERABLE when it must be left alone
 */
static int discard_failed_slot(void)
{
	char status[32];

	// "applied" after a failed apply is a kernel without the fix: removing that slot faults it
	if (board_read_text(OVERLAY_SLOT "/status", status, sizeof(status)) != 0 ||
	    strncmp(status, "unapplied", 9) != 0)
		return -ENOTRECOVERABLE;
	return rmdir(OVERLAY_SLOT) == 0 ? 0 : -ENOTRECOVERABLE;
}

static int copy_to_firmware(const char *source_path)
{
	static char data[COPY_BYTES];
	const char *name = strrchr(source_path, '/');
	char target[320], partial[336];
	int source, destination, result = 0;
	ssize_t count;

	name = name ? name + 1 : source_path;
	snprintf(target, sizeof(target), FIRMWARE_DIR "/%.200s", name);
	snprintf(partial, sizeof(partial), "%s.partial", target);
	if ((source = open(source_path, O_RDONLY | O_CLOEXEC)) < 0)
		return -errno;
	if ((destination = open(partial, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644)) < 0) {
		result = -errno;
		close(source);
		return result;
	}
	while (result == 0 && (count = read(source, data, sizeof(data))) != 0)
		result = count < 0 ? -errno : write_all(destination, data, (size_t)count);
	close(source);
	if (close(destination) != 0 && result == 0)
		result = -errno;
	if (result == 0 && rename(partial, target) != 0)
		result = -errno;
	if (result != 0)
		unlink(partial);
	return result;
}

static int read_file(const char *path, char *data, size_t size, size_t *bytes)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t count;

	if (fd < 0)
		return -errno;
	*bytes = 0;
	while ((count = read(fd, data + *bytes, size - *bytes)) > 0)
		*bytes += (size_t)count;
	close(fd);
	if (count < 0)
		return -EIO;
	// a file that fills the buffer may have been cut short
	return *bytes == size ? -EFBIG : 0;
}

static int set_partial_flag(bool partial)
{
	struct hw_fpga_manager manager;
	char path[320];
	int result;

	snprintf(path, sizeof(path), "%s/flags", board_manager_dir());
	if ((result = board_write_text(path, partial ? "1" : "0")) != 0)
		return result;
	if ((result = hw_read_fpga_manager(&manager)) != 0)
		return result;
	return manager.flags == (partial ? 1u : 0u) ? 0 : -EIO;
}

int hw_module_remove(void)
{
	board_reg_write(&board_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	board_uio_close(&board_module);
	if (access(OVERLAY_SLOT, F_OK) != 0)
		return errno == ENOENT ? 0 : -errno;
	// a slot with no device is one whose apply failed
	if (!module_device_exists())
		return discard_failed_slot();
	return rmdir(OVERLAY_SLOT) == 0 ? 0 : -errno;
}

int hw_module_load(const char *partial_path, const char *overlay_path)
{
	static char overlay[OVERLAY_BYTES_MAX];
	struct hw_fpga_manager manager;
	size_t overlay_bytes = 0;
	int result, fd;

	board_reg_write(&board_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	board_uio_close(&board_module);
	if (access(OVERLAY_SLOT, F_OK) == 0) {
		if (module_device_exists())
			return -EBUSY;
		if ((result = discard_failed_slot()) != 0)
			return result;
	}
	if ((result = read_file(overlay_path, overlay, sizeof(overlay), &overlay_bytes)) != 0 ||
	    (result = copy_to_firmware(partial_path)) != 0)
		return result;

	// must read back 1 before the apply: with the flag at 0 this kernel erases the whole PL
	if ((result = set_partial_flag(true)) != 0) {
		set_partial_flag(false);
		return result;
	}
	if (mkdir(OVERLAY_SLOT, 0755) != 0) {
		result = -errno;
		set_partial_flag(false);
		return result;
	}
	// the kernel applies the overlay, and so programs the partition, when the file is closed
	if ((fd = open(OVERLAY_SLOT "/dtbo", O_WRONLY | O_CLOEXEC)) < 0) {
		result = -errno;
	} else {
		result = write_all(fd, overlay, overlay_bytes);
		if (close(fd) != 0 && result == 0)
			result = -errno;
	}
	set_partial_flag(false);

	if (result == 0 && (hw_read_fpga_manager(&manager) != 0 || strcmp(manager.state, "operating") != 0))
		result = -EIO;
	if (result == 0 && !module_device_exists())
		result = -ENODEV;
	// configfs does not pass an apply error to the writer, so a failed apply shows up in the checks above
	if (result != 0 && discard_failed_slot() == 0) {
		fprintf(stderr, "board: the module load failed (%s); the kernel reverted the overlay\n", strerror(-result));
		return result;
	}
	if (result != 0) {
		fprintf(stderr, "board: the module load failed (%s); the overlay slot is left in place\n", strerror(-result));
		return -ENOTRECOVERABLE;
	}
	return 0;
}

int hw_module_release(void)
{
	int result;

	if ((result = board_module_release()) != 0 || (result = board_module_ready()) != 0)
		return result;
	return board_reg_read(&board_module, RM_MAGIC) == RM_MAGIC_VALUE ? 0 : -ENODEV;
}

int hw_module_self_test(void)
{
	int result = board_module_ready();

	return result != 0 ? result : board_self_test(&board_module);
}

int board_self_test(const struct uio_map *window)
{
	uint32_t status = 0;

	board_reg_write(window, RM_SCRATCH, SCRATCH_PATTERN);
	if (board_reg_read(window, RM_SCRATCH) != SCRATCH_PATTERN)
		return -EIO;
	board_reg_write(window, RM_SCRATCH, 0);
	board_reg_write(window, RM_CONTROL, RM_CONTROL_SELFTEST_START);
	for (int waited = 0; waited < SELFTEST_TIMEOUT_MS; waited++) {
		status = board_reg_read(window, RM_STATUS);
		if (!(status & RM_STATUS_SELFTEST_BUSY) && (status & (RM_STATUS_SELFTEST_PASS | RM_STATUS_SELFTEST_FAIL)))
			break;
		board_sleep_ms();
	}
	if (status & RM_STATUS_SELFTEST_FAIL)
		return -EIO;
	return status & RM_STATUS_SELFTEST_PASS ? 0 : -ETIMEDOUT;
}

void hw_log_reference(char *text, unsigned size)
{
	char uptime[64];

	if (board_read_text("/proc/uptime", uptime, sizeof(uptime)) != 0) {
		snprintf(text, size, "kernel log");
		return;
	}
	uptime[strcspn(uptime, " ")] = '\0';
	snprintf(text, size, "kernel log (dmesg) from %s s", uptime);
}
