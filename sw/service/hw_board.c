/*
 * Board hardware layer: the static shell, build ID ROM and module window through UIO devices,
 * and the FPGA manager through sysfs
 * Radio access is in hw_board_radio.c, the stream in hw_board_stream.c, module loads in hw_board_module.c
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
#define SHELL_INGRESS_DROPPED 0x048u
#define SHELL_EGRESS_FRAMING_ERRORS 0x064u
#define SHELL_MAGIC_VALUE 0x4C485350u
#define SHELL_VERSION_MAJOR 1u

#define SYSID_COMMIT 0x85Cu
#define SYSID_COMMIT_BYTES 40u
#define SYSID_CLEAN 0x888u
#define SYSID_TIME 0x890u
#define SYSID_TIME_BYTES 12u

#define RM_ABI_VERSION 0x004u
#define RM_MODULE_ID 0x008u
#define RM_MODULE_VERSION 0x00Cu
#define RM_INPUT_BEATS 0x040u
#define RM_FRAMES_OUT 0x048u
#define RM_FRAMES_DROPPED 0x050u
#define RM_SATURATED_FRAMES 0x058u
#define RM_EXTENSION_FIRST 0x100u
#define RM_EXTENSION_LAST 0xFFCu

#define COUPLE_TIMEOUT_MS 100

struct uio_map board_shell = {.fd = -1}, board_module = {.fd = -1};

static struct {
	struct hw_static_id static_id;
	uint64_t overruns_at_open;
	uint32_t framing_errors_at_open;
	char manager_dir[288];
} board;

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

void board_uio_close(struct uio_map *map)
{
	if (map->words)
		munmap((void *)map->words, map->size);
	if (map->fd >= 0)
		close(map->fd);
	map->words = NULL;
	map->fd = -1;
}

int board_uio_open(const char *name, int map_index, bool writable, struct uio_map *map)
{
	DIR *directory = opendir(UIO_CLASS);
	struct dirent *entry;
	char path[352], text[64];
	int result = -ENOENT;

	if (!directory)
		return -errno;
	while ((entry = readdir(directory)) != NULL) {
		if (strncmp(entry->d_name, "uio", 3) != 0)
			continue;
		snprintf(path, sizeof(path), UIO_CLASS "/%s/name", entry->d_name);
		if (board_read_text(path, text, sizeof(text)) != 0 || strcmp(text, name) != 0)
			continue;
		snprintf(path, sizeof(path), UIO_CLASS "/%s/maps/map%d/size", entry->d_name, map_index);
		if ((result = board_read_text(path, text, sizeof(text))) != 0)
			break;
		map->size = strtoul(text, NULL, 0);
		snprintf(path, sizeof(path), UIO_CLASS "/%s/maps/map%d/addr", entry->d_name, map_index);
		if ((result = board_read_text(path, text, sizeof(text))) != 0)
			break;
		map->address = (uint32_t)strtoul(text, NULL, 0);
		snprintf(map->sysfs_dir, sizeof(map->sysfs_dir), UIO_CLASS "/%s", entry->d_name);
		snprintf(path, sizeof(path), "/dev/%s", entry->d_name);
		map->fd = open(path, (writable ? O_RDWR : O_RDONLY) | O_SYNC | O_CLOEXEC);
		if (map->fd < 0) {
			result = -errno;
			break;
		}
		// UIO selects the region by the mmap offset: region N is at N pages
		map->words = mmap(NULL, map->size, PROT_READ | (writable ? PROT_WRITE : 0), MAP_SHARED, map->fd,
				  (off_t)map_index * sysconf(_SC_PAGESIZE));
		if (map->words == MAP_FAILED) {
			result = -errno;
			map->words = NULL;
			board_uio_close(map);
			break;
		}
		result = 0;
		break;
	}
	closedir(directory);
	return result;
}

uint32_t board_reg_read(const struct uio_map *map, uint32_t offset)
{
	return map->words[offset / 4];
}

void board_reg_write(const struct uio_map *map, uint32_t offset, uint32_t value)
{
	map->words[offset / 4] = value;
}

/* Read a live 64-bit counter, low word at the lower offset, without tearing */
static uint64_t reg_read64(const struct uio_map *map, uint32_t offset)
{
	uint32_t high, low, again = board_reg_read(map, offset + 4);

	do {
		high = again;
		low = board_reg_read(map, offset);
		again = board_reg_read(map, offset + 4);
	} while (again != high);
	return (uint64_t)high << 32 | low;
}

/* Copy ROM bytes out of the build ID device: each word holds four characters, first character lowest */
static void sysid_text(const struct uio_map *sysid, uint32_t offset, char *text, unsigned bytes)
{
	for (unsigned i = 0; i < bytes; i += 4) {
		uint32_t word = board_reg_read(sysid, offset + i);

		for (unsigned j = 0; j < 4 && i + j < bytes; j++)
			text[i + j] = (char)(word >> (8 * j));
	}
	text[bytes] = '\0';
}

static int read_static_id_once(void)
{
	struct uio_map sysid = {.fd = -1};
	char time_text[SYSID_TIME_BYTES + 1], clean[5];
	int result = board_uio_open("sysid", 0, false, &sysid);

	if (result != 0)
		return result;
	sysid_text(&sysid, SYSID_COMMIT, board.static_id.commit, SYSID_COMMIT_BYTES);
	sysid_text(&sysid, SYSID_CLEAN, clean, 4);
	sysid_text(&sysid, SYSID_TIME, time_text, SYSID_TIME_BYTES);
	board_uio_close(&sysid);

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
	if (board_module.words && access(board_module.sysfs_dir, F_OK) == 0)
		return 0;
	board_uio_close(&board_module);
	int result = board_uio_open("rm", 0, true, &board_module);

	return result == -ENOENT ? -ENODEV : result;
}

int board_module_ready(void)
{
	int result = module_map();

	if (result != 0)
		return result;
	// a decoupled window reads 0xFFFFFFFF and counts the access as a service bug
	if (board_reg_read(&board_shell, SHELL_STATUS) & SHELL_STATUS_DECOUPLED)
		return -ENODEV;
	return 0;
}

const char *board_manager_dir(void)
{
	return board.manager_dir;
}

void board_sleep_ms(void)
{
	const struct timespec step = {.tv_nsec = 1000000};

	nanosleep(&step, NULL);
}

int board_module_release(void)
{
	board_reg_write(&board_shell, SHELL_CONTROL, 0);
	for (int i = 0; i < COUPLE_TIMEOUT_MS; i++) {
		if (!(board_reg_read(&board_shell, SHELL_STATUS) & SHELL_STATUS_DECOUPLED))
			return 0;
		board_sleep_ms();
	}
	return -ENODEV;
}

const char *hw_backend_name(void)
{
	return "board";
}

int hw_open(const struct hw_options *options)
{
	int result;

	(void)options;
	if ((result = board_uio_open("shell-ctrl", 0, true, &board_shell)) != 0) {
		fprintf(stderr, "board: no shell-ctrl UIO device: %s\n", strerror(-result));
		return result;
	}
	if (board_reg_read(&board_shell, SHELL_MAGIC) != SHELL_MAGIC_VALUE ||
	    (board_reg_read(&board_shell, SHELL_VERSION) >> 8 & 0xFF) != SHELL_VERSION_MAJOR) {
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
		board_uio_close(&board_shell);
		return result;
	}
	board.overruns_at_open = reg_read64(&board_shell, SHELL_INGRESS_DROPPED);
	board.framing_errors_at_open = board_reg_read(&board_shell, SHELL_EGRESS_FRAMING_ERRORS);
	if ((result = board_stream_open()) != 0) {
		fprintf(stderr, "board: cannot map the egress DMA: %s\n", strerror(-result));
		board_uio_close(&board_shell);
		return result;
	}
	if (module_map() == 0 && board_module_release() != 0)
		fprintf(stderr, "board: the module stayed decoupled after its reset was released\n");
	return 0;
}

void hw_close(void)
{
	hw_stream_stop();
	board_stream_close();
	if (board_shell.words)
		board_reg_write(&board_shell, SHELL_CONTROL, SHELL_CONTROL_RM_RESET);
	board_uio_close(&board_module);
	board_uio_close(&board_shell);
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
	int result = board_module_ready();

	if (result != 0)
		return result;
	if (board_reg_read(&board_module, RM_MAGIC) != RM_MAGIC_VALUE)
		return -ENODEV;
	abi = board_reg_read(&board_module, RM_ABI_VERSION);
	version = board_reg_read(&board_module, RM_MODULE_VERSION);
	memset(id, 0, sizeof(*id));
	id->module_id = board_reg_read(&board_module, RM_MODULE_ID) & 0xFFFF;
	id->version_major = version >> 16 & 0xFF;
	id->version_minor = version >> 8 & 0xFF;
	id->version_patch = version & 0xFF;
	id->abi_major = abi >> 8 & 0xFF;
	id->abi_minor = abi & 0xFF;
	id->build_id = board_reg_read(&board_module, RM_BUILD_ID);
	id->frame_bytes = board_reg_read(&board_module, RM_FRAME_BYTES);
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
	counters->overruns = reg_read64(&board_shell, SHELL_INGRESS_DROPPED) - board.overruns_at_open;
	counters->framing_errors = board_reg_read(&board_shell, SHELL_EGRESS_FRAMING_ERRORS) - board.framing_errors_at_open;
	if (board_module_ready() == 0) {
		counters->input_samples = reg_read64(&board_module, RM_INPUT_BEATS);
		counters->output_frames = reg_read64(&board_module, RM_FRAMES_OUT);
		counters->dropped_frames = reg_read64(&board_module, RM_FRAMES_DROPPED);
		counters->saturated_frames = reg_read64(&board_module, RM_SATURATED_FRAMES);
	}
	return 0;
}

int hw_read_module_extension(uint32_t offset, uint32_t *value)
{
	int result;

	if (offset < RM_EXTENSION_FIRST || offset > RM_EXTENSION_LAST || offset % 4 != 0)
		return -EINVAL;
	if ((result = board_module_ready()) != 0)
		return result;
	*value = board_reg_read(&board_module, offset);
	return 0;
}

int hw_write_module_extension(uint32_t offset, uint32_t value)
{
	int result;

	if (offset < RM_EXTENSION_FIRST || offset > RM_EXTENSION_LAST || offset % 4 != 0)
		return -EINVAL;
	if ((result = board_module_ready()) != 0)
		return result;
	board_reg_write(&board_module, offset, value);
	return 0;
}
