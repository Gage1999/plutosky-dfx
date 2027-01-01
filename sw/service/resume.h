/*
 * Core logic for picking up after a crash: a small file that names the loaded module and its parameters,
 * in the form a mode request has. Whoever starts the service decides whether the file is still there
 */
#ifndef RESUME_H
#define RESUME_H

#include <stdint.h>

#include "cJSON.h"
#include "profiles.h"

/* Keep the file at this path; without this call nothing is saved or read */
void resume_init(const char *path);

/* Hardware thread only: replace the file with this module and its parameters */
void resume_save(const char *profile, const struct profile_info *info, const int64_t *parameters);

/* Hardware thread only: remove the file, for when no module is loaded */
void resume_clear(void);

/* The saved mode request, or NULL when there is none that can be read. Caller frees */
cJSON *resume_read(void);

#endif
