/*
 * Core logic for module switching: the DFX transaction behind POST /api/v1/mode and the
 * default profile loaded at start. A failed switch restores the module that ran before,
 * or null-v1 when that cannot be restored, and restarts its stream
 */
#ifndef MODE_H
#define MODE_H

#include <stdbool.h>
#include <stdint.h>

#include "api_error.h"
#include "cJSON.h"
#include "manifest.h"

#define MODE_ROLLBACK_PROFILE "null-v1"

struct mode_error {
	unsigned transition_id;
	char stage[24];
	char code[24];
	/* room for the failure and the reasons of two failed restores */
	char message[720];
	char log_reference[64];
	/* the profile that was asked for, and the one running after the rollback; empty when none is */
	char profile[32];
	char restored[32];
};

struct mode_view {
	/* degraded: the last switch failed and no module could be restored */
	bool switching, degraded;
	/* the switch has run for longer than any switch takes, so it will not end */
	bool stuck;
	/* stage name while switching, otherwise NULL */
	const char *stage;
	unsigned transition_id;
	bool has_error;
	struct mode_error last_error;
	uint64_t switch_failures;
};

/* Call after the hardware thread has started */
void mode_init(const struct manifest *manifest);

/* A consistent copy of the switching state, for any thread */
void mode_get_view(struct mode_view *view);

bool mode_switching(void);

/* The system state as the API reports it: SWITCHING, DEGRADED, ACTIVE or IDLE */
const char *mode_state_name(void);

/* Whether the booted static design is the one the manifest's modules were built against */
bool mode_static_matches(void);

/* POST /api/v1/mode: check the request and start the switch; returns the reply body, or NULL with error filled in */
cJSON *mode_request(const cJSON *request, struct api_error *error);

/*
 * Start the service's first switch without waiting for it: to the module and parameters a crashed service saved, with the
 * radio as it is when the module can run with it, or to the default profile when nothing that can be loaded was saved
 * If that fails the rollback profile is loaded and started in its place
 */
void mode_load_first(const char *default_profile);

#endif
