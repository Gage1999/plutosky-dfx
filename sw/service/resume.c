/*
 * Core logic for picking up after a crash: writes and reads the file that names the loaded module
 */
#include "resume.h"

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define RESUME_MAX_BYTES 2048

static const char *resume_path;

void resume_init(const char *path)
{
	resume_path = path;
}

void resume_save(const char *profile, const struct profile_info *info, const int64_t *parameters)
{
	char partial_path[256];
	cJSON *request;
	char *text;
	FILE *file;
	bool written;

	if (!resume_path)
		return;
	request = cJSON_CreateObject();
	cJSON_AddStringToObject(request, "profile", profile);
	cJSON_AddItemToObject(request, "parameters", profile_parameters_json(info, parameters));
	text = cJSON_PrintUnformatted(request);
	cJSON_Delete(request);
	// renamed into place, so a crash while writing leaves the old file or the new one, never half of one
	snprintf(partial_path, sizeof(partial_path), "%s.new", resume_path);
	file = text ? fopen(partial_path, "w") : NULL;
	written = file && fputs(text, file) >= 0;
	if (file && fclose(file) != 0)
		written = false;
	free(text);
	if (!written || rename(partial_path, resume_path) != 0) {
		fprintf(stderr, "resume: cannot write %s\n", resume_path);
		resume_clear();
	}
}

void resume_clear(void)
{
	if (resume_path)
		unlink(resume_path);
}

cJSON *resume_read(void)
{
	char text[RESUME_MAX_BYTES];
	FILE *file = resume_path ? fopen(resume_path, "r") : NULL;
	size_t length;

	if (!file)
		return NULL;
	length = fread(text, 1, sizeof(text), file);
	fclose(file);
	return cJSON_ParseWithLength(text, length);
}
