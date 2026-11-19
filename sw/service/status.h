/*
 * Core logic for the read-only endpoints: builds the status and profile replies
 */
#ifndef STATUS_H
#define STATUS_H

#include "cJSON.h"
#include "manifest.h"
#include "profiles.h"

struct service_config {
	const struct manifest *manifest;
	const char *bundle_manifest_path;
};

void status_init(const struct service_config *config);

/* Build the reply body for GET /api/v1/status; NULL if the hardware could not be read. Caller frees */
cJSON *status_build(void);

/* Build the periodic WebSocket status event: the changing parts of the status reply. NULL as above. Caller frees */
cJSON *status_event_build(void);

/* One entry of a parameter schema, as the profile list carries it. Caller frees */
cJSON *status_parameter_schema_json(const struct profile_parameter *parameter);

/* Build the reply body for GET /api/v1/profiles. Caller frees */
cJSON *profiles_build(void);

#endif
