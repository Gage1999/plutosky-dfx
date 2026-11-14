/*
 * Board hardware layer: the static shell, build ID ROM and module window through UIO devices,
 * and the FPGA manager through sysfs
 * Radio access is in hw_board_radio.c
 */
#include "hw.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

#include "hw_board.h"

#define UIO_CLASS "/sys/class/uio"
#define FPGA_MANAGER_CLASS "/sys/class/fpga_manager"

#define SHELL_MAGIC 0x000u
#define SHELL_VERSION 0x004u
#define SHELL_CONTROL 0x010u
#define SHELL_STATUS 0x014u
#define SHELL_INGRESS_DROPPED 0x048u
#define SHELL_EGRESS_FRAMING_ERRORS 0x064u
#define SHELL_MAGIC_VALUE 0x4C485350u
#define SHELL_VERSION_MAJOR 1u
#define SHELL_CONTROL_RM_RESET (1u << 2)
#define SHELL_STATUS_DECOUPLED (1u << 2)

#define SYSID_COMMIT 0x85Cu
#define SYSID_COMMIT_BYTES 40u
#define SYSID_CLEAN 0x888u
#define SYSID_TIME 0x890u
#define SYSID_TIME_BYTES 12u

#define RM_MAGIC 0x000u
#define RM_ABI_VERSION 0x004u
#define RM_MODULE_ID 0x008u
#define RM_MODULE_VERSION 0x00Cu
#define RM_FRAME_BYTES 0x028u
#define RM_INPUT_BEATS 0x040u
#define RM_FRAMES_OUT 0x048u
#define RM_FRAMES_DROPPED 0x050u
#define RM_SATURATED_FRAMES 0x058u
#define RM_EXTENSION_FIRST 0x100u
#define RM_EXTENSION_LAST 0xFFCu
#define RM_MAGIC_VALUE 0x594B5350u

#define COUPLE_TIMEOUT_MS 100

struct uio_map {
	int fd;
	volatile uint32_t *words;
	size_t size;
	char sysfs_dir[288];
};

static struct {
	struct uio_map shell, module;
	struct hw_static_id static_id;
	uint64_t overruns_at_open;
	uint32_t framing_errors_at_open;
	char manager_dir[288];
} board = {.shell = {.fd = -1}, .module = {.fd = -1}};

int board_read_text(const char *path, char *text, size_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t count;

	if (fd < 0)
		return -errno;
	count = read(fd, text, size - 1);
	if (count < 0) {
		int error = errno;

		close(fd);
		return -error;
	}
	close(fd);
	while (count > 0 && (text[count - 1] == '\n' || text[count - 1] == ' '))
		count--;
	text[count] = '\0';
	return 0;
}

int board_write_text(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	ssize_t count;
	int error;

	if (fd < 0)
		return -errno;
	count = write(fd, text, strlen(text));
	error = errno;
	close(fd);
	if (count < 0)
		return -error;
	return (size_t)count == strlen(text) ? 0 : -EIO;
}

static void uio_close(struct uio_map *map)
{
	if (map->words)
		munmap((void *)map->words, map->size);
	if (map->fd >= 0)
		close(map->fd);
	map->words = NULL;
	map->fd = -1;
}

/* Map the first region of the UIO device with the given name; -ENOENT if no such device exists */
static int uio_open(const char *name, bool writable, struct uio_map *map)
{
	DIR *directory = opendir(UIO_CLASS);
	struct dirent *entry;
	char path[320], text[64];
	int result = -ENOENT;

	if (!directory)
		return -errno;
	while ((entry = readdir(directory)) != NULL) {
		if (strncmp(entry->d_name, "uio", 3) != 0 || strlen(entry->d_name) > 16)
			continue;
		snprintf(path, sizeof(path), UIO_CLASS "/%s/name", entry->d_name);
		if (board_read_text(path, text, sizeof(text)) != 0 || strcmp(text, name) != 0)
			continue;
		snprintf(path, sizeof(path), UIO_CLASS "/%s/maps/map0/size", entry->d_name);
		if ((result = board_read_text(path, text, sizeof(text))) != 0)
			break;
		map->size = strtoul(text, NULL, 0);
		snprintf(map->sysfs_dir, sizeof(map->sysfs_dir), UIO_CLASS "/%s", entry->d_name);
		snprintf(path, sizeof(path), "/dev/%s", entry->d_name);
		map->fd = open(path, (writable ? O_RDWR : O_RDONLY) | O_SYNC | O_CLOEXEC);
		if (map->fd < 0) {
			result = -errno;
			break;
		}
		map->words = mmap(NULL, map->size, PROT_READ | (writable ? PROT_WRITE : 0), MAP_SHARED, map->fd, 0);
		if (map->words == MAP_FAILED) {
			result = -errno;
			map->words = NULL;
			uio_close(map);
			break;
		}
		result = 0;
		break;
	}
	closedir(directory);
	return result;
}

static uint32_t reg_read(const struct uio_map *map, uint32_t offset)
{
	return map->words[offset / 4];
}

static void reg_write(const struct uio_map *map, uint32_t offset, uint32_t value)
{
	map->words[offset / 4] = value;
}

/* Read a live 64-bit counter, low word at the lower offset, without tearing */
static uint64_t reg_read64(const struct uio_map *map, uint32_t offset)
{
	uint32_t high, low, again = reg_read(map, offset + 4);

	do {
		high = again;
		low = reg_read(map, offset);
		again = reg_read(map, offset + 4);
	} while (again != high);
	return (uint64_t)high << 32 | low;
}

/* Copy ROM bytes out of the build ID device: each word holds four characters, first character lowest */
static void sysid_text(const struct uio_map *sysid, uint32_t offset, char *text, unsigned bytes)
{
	for (unsigned i = 0; i < bytes; i += 4) {
		uint32_t word = reg_read(sysid, offset + i);

		for (unsigned j = 0; j < 4 && i + j < bytes; j++)
			text[i + j] = (char)(word >> (8 * j));
	}
	text[bytes] = '\0';
}

static int read_static_id_once(void)
{
	struct uio_map sysid = {.fd = -1};
	char time_text[SYSID_TIME_BYTES + 1], clean[5];
	int result = uio_open("sysid", false, &sysid);

	if (result != 0)
		return result;
	sysid_text(&sysid, SYSID_COMMIT, board.static_id.commit, SYSID_COMMIT_BYTES);
	sysid_text(&sysid, SYSID_CLEAN, clean, 4);
	sysid_text(&sysid, SYSID_TIME, time_text, SYSID_TIME_BYTES);
	uio_close(&sysid);

	if (strspn(board.static_id.commit, "0123456789abcdef") != SYSID_COMMIT_BYTES)
		return -EIO;
	board.static_id.clean = clean[0] == 't';
	board.static_id.commit_time = strtoll(time_text, NULL, 10);
	return 0;
}

static int find_fpga_manager(void)
{
	DIR *directory = opendir(FPGA_MANAGER_CLASS);
	struct dirent *entry;
	int result = -ENOENT;

	if (!directory)
		return -errno;
	while ((entry = readdir(directory)) != NULL) {
		if (entry->d_name[0] == '.' || strlen(entry->d_name) > 32)
			continue;
		snprintf(board.manager_dir, sizeof(board.manager_dir), FPGA_MANAGER_CLASS "/%s", entry->d_name);
		result = 0;
		break;
	}
	closedir(directory);
	return result;
}

/*
 * Make sure the module window is mapped if its device exists
 * The device comes and goes with the module's overlay, so a stale mapping is dropped and looked up again
 */
static int module_map(void)
{
	if (board.module.words && access(board.module.sysfs_dir, F_OK) == 0)
		return 0;
	uio_close(&board.module);
	int result = uio_open("rm", true, &board.module);

	return result == -ENOENT ? -ENODEV : result;
}

/* 0 when a module answers its registers; -ENODEV when none is loaded or the shell is answering for it */
static int module_ready(void)
{
	int result = module_map();

	if (result != 0)
		return result;
	// a decoupled window reads 0xFFFFFFFF and counts the access as a service bug
	if (reg_read(&board.shell, SHELL_STATUS) & SHELL_STATUS_DECOUPLED)
		return -ENODEV;
	return 0;
}

/* Take the module out of reset and wait for the shell to couple it */
static void release_module(void)
{
	const struct timespec step = {.tv_nsec = 1000000};

	reg_write(&board.shell, SHELL_CONTROL, 0);
	for (int i = 0; i < COUPLE_TIMEOUT_MS; i++) {
		if (!(reg_read(&board.shell, SHELL_STATUS) & SHELL_STATUS_DECOUPLED))
			return;
		nanosleep(&step, NULL);
	}
	fprintf(stderr, "board: the module stayed decoupled after its reset was released\n");
}

const char *hw_backend_name(void)
{
	return "board";
}

int hw_open(const struct hw_options *options)
{
	int result;

	(void)options;
	if ((result = uio_open("shell-ctrl", true, &board.shell)) != 0) {
		fprintf(stderr, "board: no shell-ctrl UIO device: %s\n", strerror(-result));
		return result;
	}
	if (reg_read(&board.shell, SHELL_MAGIC) != SHELL_MAGIC_VALUE ||
	    (reg_read(&board.shell, SHELL_VERSION) >> 8 & 0xFF) != SHELL_VERSION_MAJOR) {
		fprintf(stderr, "board: the static shell does not answer with the expected magic and version\n");
		result = -ENODEV;
	} else if ((result = read_static_id_once()) != 0) {
		fprintf(stderr, "board: cannot read the build ID ROM: %s\n", strerror(-result));
	} else if ((result = find_fpga_manager()) != 0) {
		fprintf(stderr, "board: no FPGA manager: %s\n", strerror(-result));
	} else if ((result = board_radio_open()) != 0) {
		fprintf(stderr, "board: cannot set up the AD936x: %s\n", strerror(-result));
	}
	if (result != 0) {
		uio_close(&board.shell);
		return result;
	}
	board.overruns_at_open = reg_read64(&board.shell, SHELL_INGRESS_DROPPED);
	board.framing_errors_at_open = reg_read(&board.shell, SHELL_EGRESS_FRAMING_ERRORS);
	if (module_map() == 0)
		release_module();
	return 0;
}

void hw_close(void)
{
	if (board.shell.words)
		reg_write(&board.shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	uio_close(&board.module);
	uio_close(&board.shell);
}

int hw_read_kernel_release(char *text, unsigned size)
{
	struct utsname name;

	if (uname(&name) != 0)
		return -errno;
	snprintf(text, size, "%s", name.release);
	return 0;
}

int hw_read_static_id(struct hw_static_id *id)
{
	*id = board.static_id;
	return 0;
}

int hw_read_module_id(struct hw_module_id *id)
{
	uint32_t abi, version;
	int result = module_ready();

	if (result != 0)
		return result;
	if (reg_read(&board.module, RM_MAGIC) != RM_MAGIC_VALUE)
		return -ENODEV;
	abi = reg_read(&board.module, RM_ABI_VERSION);
	version = reg_read(&board.module, RM_MODULE_VERSION);
	memset(id, 0, sizeof(*id));
	id->module_id = reg_read(&board.module, RM_MODULE_ID) & 0xFFFF;
	id->version_major = version >> 16 & 0xFF;
	id->version_minor = version >> 8 & 0xFF;
	id->version_patch = version & 0xFF;
	id->abi_major = abi >> 8 & 0xFF;
	id->abi_minor = abi & 0xFF;
	id->frame_bytes = reg_read(&board.module, RM_FRAME_BYTES);
	return 0;
}

int hw_read_fpga_manager(struct hw_fpga_manager *manager)
{
	char path[320], text[32];
	int result;

	snprintf(path, sizeof(path), "%s/state", board.manager_dir);
	if ((result = board_read_text(path, manager->state, sizeof(manager->state))) != 0)
		return result;
	snprintf(path, sizeof(path), "%s/flags", board.manager_dir);
	if ((result = board_read_text(path, text, sizeof(text))) != 0)
		return result;
	manager->flags = (unsigned)strtoul(text, NULL, 16);
	return 0;
}

int hw_read_counters(struct hw_counters *counters)
{
	memset(counters, 0, sizeof(*counters));
	counters->overruns = reg_read64(&board.shell, SHELL_INGRESS_DROPPED) - board.overruns_at_open;
	counters->framing_errors = reg_read(&board.shell, SHELL_EGRESS_FRAMING_ERRORS) - board.framing_errors_at_open;
	if (module_ready() == 0) {
		counters->input_samples = reg_read64(&board.module, RM_INPUT_BEATS);
		counters->output_frames = reg_read64(&board.module, RM_FRAMES_OUT);
		counters->dropped_frames = reg_read64(&board.module, RM_FRAMES_DROPPED);
		counters->saturated_frames = reg_read64(&board.module, RM_SATURATED_FRAMES);
	}
	return 0;
}

int hw_read_module_extension(uint32_t offset, uint32_t *value)
{
	int result;

	if (offset < RM_EXTENSION_FIRST || offset > RM_EXTENSION_LAST || offset % 4 != 0)
		return -EINVAL;
	if ((result = module_ready()) != 0)
		return result;
	*value = reg_read(&board.module, offset);
	return 0;
}
