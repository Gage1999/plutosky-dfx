# Device service API

The HTTP and WebSocket contract between the device service and the browser UI.

Status: agreed 2026-11-14.  Every endpoint here is implemented, on the build
host and on the board: `GET /api/v1/status`, `GET /api/v1/profiles`, `PUT
/api/v1/radio`, `PUT /api/v1/stream`, `POST /api/v1/mode`, `PUT
/api/v1/mode/parameters`, `POST /api/v1/mode/park`, `PUT /api/v1/spectrum`, the
capture endpoints, the WebSocket and static files.  Version 1.1 (2026-11-16)
added the static spectrum: the `spectrum` object, `PUT /api/v1/spectrum`, binary
frame type 2 and the `spectrum_epoch` and `spectrum_end` events.  Nothing of 1.0
was removed or renamed.  Version 1.2 (2026-11-19) added
`spectrum.counters.samples_used`.  With it came `spectrum-v1` 1.1.0, whose rows
carry the average and the peak of each bin as payload format `SPEC_AVG_PEAK_U16`
and whose `avg_log2` goes to 13; the API passes payloads and parameter schemas
through, so only their values changed.  Version 1.3 (2026-11-26) added
`avg_auto` to the static spectrum, so the service chooses its FFTs per row, and
`offered` to each profile.  `null-v1` is titled "No decoder", and a
center-frequency change restarts the static spectrum under a new spectrum epoch.
Nothing was removed or renamed.  Version 1.4 (2026-11-30) added `avg_count`, any
number of FFTs per row from 1 to 65535, with `spectrum-v1` 1.2.0.  With
`avg_auto` the service now sets `avg_count`, so the rows come on time;
`avg_log2` is used only while `avg_count` is 0.  A client of 1.3 that read
`avg_log2` as the count in use reads `avg_count` instead.  Nothing was removed
or renamed.  Version 1.5 (2026-12-01) added the recorder: the capture endpoints,
`capture` in the status object and the `capture` event, specified in
[`recorder.md`](recorder.md).  `capabilities.captures` is true where the static
design has the capture path.  A radio change is refused while a recording holds
the radio.  Nothing was removed or renamed.  Version 1.6 (2026-12-04) added what
`fm-v1` needs ([`fm-v1.md`](fm-v1.md#service-and-browser), "Service and
browser"): parameter schemas with `required`, `live` and `accepts_off`; live
parameters, written without a new epoch; the `PARK` switch stage and `POST
/api/v1/mode/park`; the radio rules while `fm-v1` runs; `module.readouts`;
`counters.frame_wait_max_ms`; `module` in the `status` event; and audio frames
with a 40-byte header, sent outside the frame rate limit.  Nothing was removed
or renamed.  Version 1.7 (2027-01-01) added `file_name` to `POST
/api/v1/captures`, the RF bandwidth that follows a new sample rate and the center
that follows the FM station, each reported in an `adjusted` warning.  Nothing was
removed or renamed.  The scenarios are in
[`concept-of-operations.md`](concept-of-operations.md).  The mock backend and
the board must both pass the same contract test against this file.

## Conventions

| Item | Rule |
|---|---|
| Base path | `/api/v1` for requests, `/ws` for the WebSocket |
| Body format | JSON, UTF-8, `Content-Type: application/json` |
| Field names | `snake_case`, with the unit as a suffix: `_hz`, `_sps`, `_db`, `_s`, `_us`, `_bytes` |
| Frequencies and rates | integers, in Hz or samples per second, never MHz |
| Counters | JSON integers; exact up to 2^53, which a 61.44 MSPS sample counter reaches after about 4.6 years |
| Hashes | lower-case hex strings |
| Unknown request fields | rejected with `unknown_field`, so a typo never passes silently |
| Unknown response fields | clients ignore them, so the service can add fields without a version change |
| Version | `api` in the status reply is `major.minor`; a removed or renamed field bumps the major and the URL prefix |
| Authentication | none: the USB cable is the trust boundary (NET-02) |

No request body ever carries a filesystem path (SVC-06).

## Errors

Every failed request returns an HTTP error status and this body:

```json
{
  "error": {
    "code": "out_of_range",
    "message": "sample_rate_sps must be 2083333 to 61440000",
    "field": "sample_rate_sps"
  }
}
```

`field` is present only when one request field is at fault.

| HTTP status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_json` | the body is not valid JSON or not an object |
| 400 | `unknown_field` | a field the endpoint does not define |
| 400 | `invalid_value` | wrong type, or a value not in the allowed set |
| 400 | `out_of_range` | a number outside the hard limits |
| 404 | `not_found` | no such endpoint, profile or capture |
| 405 | `method_not_allowed` | the endpoint exists but not with this method |
| 409 | `busy` | a mode request while another transition is active (DFX-02), or a queued request that waited past the limit |
| 409 | `wrong_state` | the request is not valid in the current DFX or capture state |
| 500 | `hardware_error` | the kernel or the PL refused; the previous settings were restored |
| 500 | `internal` | a service fault |
| 501 | `not_implemented` | `POST /api/v1/captures` on a static design without the capture path |

A validation error (any 400) means nothing was changed (RAD-02).

## GET /api/v1/status

Returns the whole system state (SVC-07, SVC-08).  No parameters.

```json
{
  "api": "1.7",
  "service": {
    "version": "0.1.0",
    "build_id": "829ce10",
    "clean": true,
    "backend": "board",
    "uptime_s": 1234
  },
  "firmware": {
    "bundle_repo": "a67af28",
    "kernel": "6.1.0-23073-gf3da30df6004",
    "static_commit": "085d63bfa5f7e83d86b627fba493a7663cc6e4a2",
    "static_clean": true,
    "static_commit_time": 1794512069,
    "manifest_static_match": true
  },
  "module": {
    "profile": "null-v1",
    "module_id": 1,
    "version": "1.0.0",
    "rm_abi": "1.0",
    "build_id": "085d63bf",
    "partial_sha256": "1d157f9d9ee83416794f3d2f8a7a72af3e339834003c857007e19fcc32eb0771",
    "frame_bytes": 4096,
    "parameters": {"frame_period_us": 100000, "payload_words": 508}
  },
  "dfx": {
    "state": "IDLE",
    "stage": null,
    "transition_id": 0,
    "stream_epoch": 0,
    "last_error": null
  },
  "fpga_manager": {"state": "operating", "flags": 0},
  "radio": {
    "center_frequency_hz": 2400000000,
    "sample_rate_sps": 30720000,
    "rf_bandwidth_hz": 18000000,
    "gain_mode": "slow_attack",
    "gain_db": 71,
    "rf_port": "A_BALANCED",
    "warnings": []
  },
  "capabilities": {
    "center_frequency_hz": {"min": 70000000, "max": 6000000000, "guaranteed_min": 325000000, "guaranteed_max": 3800000000},
    "sample_rate_sps": {"min": 2083333, "max": 61440000, "guaranteed_max": 30720000},
    "rf_bandwidth_hz": {"min": 200000, "max": 56000000, "guaranteed_max": 20000000},
    "gain_db": {"min": -3, "max": 71, "step": 1},
    "gain_modes": ["manual", "fast_attack", "slow_attack", "hybrid"],
    "rf_ports": ["A_BALANCED"],
    "tx": false,
    "captures": true
  },
  "counters": {
    "input_samples": 0,
    "output_frames": 0,
    "dropped_frames": 0,
    "saturated_frames": 0,
    "overruns": 0,
    "dma_errors": 0,
    "framing_errors": 0,
    "switch_failures": 0,
    "recoverable_errors": 0,
    "ws_clients": 1,
    "ws_frames_sent": 0,
    "ws_frames_dropped": 0
  },
  "spectrum": {
    "state": "RUNNING",
    "spectrum_epoch": 1,
    "module_id": 3,
    "version": "1.1.0",
    "rm_abi": "1.1",
    "build_id": "39920693",
    "payload_format": "SPEC_AVG_PEAK_U16",
    "frame_bytes": 4128,
    "parameters": {"fft_log2": 10, "avg_auto": true, "avg_log2": 4, "row_period_us": 100000, "avg_count": 1568},
    "error": null,
    "counters": {
      "input_samples": 0,
      "output_frames": 0,
      "dropped_frames": 0,
      "saturated_frames": 0,
      "overruns": 0,
      "dma_errors": 0,
      "framing_errors": 0,
      "samples_used": 0
    }
  },
  "capture": null
}
```

Field notes:

| Field | Source and meaning |
|---|---|
| `service.backend` | `board` or `mock`; the UI shows a banner for `mock` |
| `firmware.bundle_repo` | repository revision from the SD bundle manifest; `null` when the service was started without one |
| `firmware.static_*` | read from the shell's `axi_sysid` (STA-04) |
| `firmware.manifest_static_match` | whether the DFX manifest was built against the booted static design (DFX-06); when false, every mode request is refused |
| `module` | the module answering in the partition; `null` when none is.  That is the case during every switch, including the load of the default profile right after the service starts, and after a failed switch where no module could be restored |
| `module.profile` | profile name; `null` with `module_id` still reported if the identity registers match no manifest entry |
| `module.build_id`, `partial_sha256` | from the manifest entry for the loaded module |
| `module.frame_bytes` | read from the module's control registers |
| `module.parameters` | the values the module runs with, in the forms of its schema |
| `module.readouts` | `fm-v1` only, `null` while its stream is stopped: `channel_power_dbfs` and `swing_hz` from the latest frame, `frequency_offset_hz` averaged over up to the last 5 s of `FREQ_TOTAL` and `offset_seconds`, the span averaged.  The average restarts after a retune; each value is `null` until it has a reading |
| `dfx.state` | `IDLE`, `ACTIVE`, `SWITCHING` or `DEGRADED`; the system states in [`concept-of-operations.md`](concept-of-operations.md) |
| `dfx.stage` | during `SWITCHING`, the stage from scenario S3: `STOP_INGRESS`, `DRAIN`, `QUIESCED`, `LOAD_RM`, `APPLY_OVERLAY`, `PROBE_AND_SELF_TEST`, `CONFIGURE`, `PARK` or `ROLLBACK`; otherwise `null` |
| `dfx.transition_id` | ID of the latest transition; 0 before the first |
| `dfx.stream_epoch` | counts up each time the stream restarts; see "Stream epochs" |
| `dfx.last_error` | `null`, or `{"transition_id", "stage", "code", "message", "log_reference", "profile", "restored"}` for the latest failed transition.  It stays after a later switch succeeds.  `log_reference` says where in the kernel log to look: the kernel uptime when the switch began.  `profile` is the profile that was asked for; `restored` is the profile running after the rollback, or `null` when no module could be restored |
| `fpga_manager` | the kernel FPGA manager's `state` and `flags` files |
| `radio` | read back from the device at the time of the request, never a cached request |
| `capabilities.*.min`, `max` | hard limits, read from the driver's `_available` files |
| `capabilities.gain_db` | the gain range at the current frequency.  The AD936x has three gain tables, so the range moves with `center_frequency_hz`: -1 to 73 up to 1.3 GHz, -3 to 71 up to 4 GHz, -10 to 62 above |
| `capabilities.*.guaranteed_*` | the supported range; values outside it are accepted and flagged (RAD-03, RAD-07) |
| `capabilities.rf_ports` | the AD9363 input pin pairs this board wires to a connector, a subset of what the driver lists.  Only the A pair is wired on this board, so the setting has one value |
| `capabilities.tx` | always false in version 1 (RAD-05) |
| `capabilities.captures` | true when the static design has the capture counters and the radio's capture device ([`recorder.md`](recorder.md)) |
| `capture` | the latest recording's capture object ([`recorder.md`](recorder.md)), or `null` before the first |
| `spectrum` | the static spectrum ([`static-spectrum.md`](static-spectrum.md)), which runs beside whatever module is loaded; see `PUT /api/v1/spectrum` |
| `spectrum.state` | `RUNNING`, `STOPPED`, or `FAILED` when the spectrum could not be proven at service start |
| `spectrum.spectrum_epoch` | counts up each time the spectrum's stream starts; 0 before the first.  It is separate from `dfx.stream_epoch` |
| `spectrum.module_id`, `version`, `rm_abi`, `build_id` | read from the spectrum's identity registers; `null` when it did not answer |
| `spectrum.frame_bytes` | frame size of the running or last stream; 0 before the first |
| `spectrum.parameters` | the settings in use; `avg_count` is the count in use, also while `avg_auto` chooses it.  See `PUT /api/v1/spectrum` |
| `spectrum.error` | `null`, or why the state is `FAILED`, or why the last start or run ended |
| `spectrum.counters` | the first seven counters of the table below, read from the spectrum and its own shell and output path, and `samples_used`; the first four and `samples_used` restart at each spectrum epoch |
| `spectrum.counters.samples_used` | spectrum `SAMPLES_USED`: samples that went into an FFT.  Its difference over a time divided by that of `input_samples` is the share of the signal the spectrum saw ([`spectrum-v1.md`](spectrum-v1.md)) |

Counters:

| Counter | Source | Restarts at |
|---|---|---|
| `input_samples` | module `INPUT_BEATS` | each stream epoch |
| `output_frames` | module `FRAMES_OUT` | each stream epoch |
| `dropped_frames` | module `FRAMES_DROPPED` | each stream epoch |
| `saturated_frames` | module `SATURATED_FRAMES` | each stream epoch |
| `overruns` | static `INGRESS_DROPPED` | service start |
| `dma_errors` | egress DMA errors seen by the service | service start |
| `framing_errors` | static `EGRESS_FRAMING_ERRORS` | service start |
| `switch_failures` | transitions that ended in rollback | service start |
| `recoverable_errors` | faults the service recovered from without a rollback | service start |
| `frame_wait_max_ms` | the longest time between two looks for the module's frames: the most a finished frame can have waited.  A gauge, 0.1 ms steps | stream start |
| `ws_clients` | connected WebSocket clients; a gauge, not a counter | n/a |
| `ws_frames_sent` | binary frames sent, summed over clients | service start |
| `ws_frames_dropped` | binary frames dropped for slow clients (SVC-09) | service start |

Nothing is read from the hardware while `dfx.state` is `SWITCHING`: the
status reply then repeats the radio settings and counters last read, with
`module` as `null`.  That holds for `spectrum.counters` too; the spectrum's
state and epoch are always current.

A switch that has run for over 20 s will not end.  The status is then
answered with 500 `hardware_error`.

## GET /api/v1/profiles

Lists the modules the service may load and the parameters each accepts.
The list is the DFX manifest's module list; nothing else can be loaded
(DFX-05).  It is empty when the service could not use the manifest;
`dfx.last_error` in the status reply then says why.

```json
{
  "profiles": [
    {
      "name": "null-v1",
      "title": "No decoder",
      "module_id": 1,
      "version": "1.0.0",
      "rm_abi": "1.0",
      "payload_format": "TEST_U64",
      "loadable": true,
      "offered": true,
      "parameters": [
        {
          "name": "frame_period_us",
          "title": "Frame period",
          "type": "integer",
          "unit": "us",
          "min": 1,
          "max": 4294967295,
          "default": 100000
        },
        {
          "name": "payload_words",
          "title": "Payload words per frame",
          "type": "integer",
          "min": 1,
          "max": 8188,
          "default": 508
        }
      ]
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `spectrum` | beside `profiles`: `title`, `payload_format` and `parameters` of the static spectrum, in the same schema.  It is not a profile and cannot be named in a mode request |
| `name` | what a mode request names; lower case, digits and hyphens only.  It is the `name` field of the module's DFX manifest entry |
| `loadable` | false when the manifest entry's files are missing or the static build ID does not match |
| `offered` | false for a module kept for tests, which the UI does not list as a choice; it can still be named in a mode request.  `spectrum-v1` is one |
| `payload_format` | name from the payload format registry in [`rm-interface.md`](rm-interface.md) |
| `parameters` | ordered list; the UI builds the mode's controls from it |

Parameter schema entry:

| Key | Present for | Meaning |
|---|---|---|
| `name` | all | key used in `PUT /api/v1/mode/parameters` |
| `title` | all | label for the control |
| `type` | all | `integer`, `number`, `boolean` or `enum` |
| `unit` | optional | display unit |
| `min`, `max` | `integer`, `number` | inclusive limits |
| `step` | optional | control step size; an `integer` must be `min` plus a whole number of steps |
| `values` | `enum` | list of allowed strings |
| `accepts_off` | optional | true when the string `"off"` is accepted in place of a number |
| `default` | all | value after a load; `null` for a required parameter |
| `required` | all | true when a load must give the value: it has no default |
| `live` | all | true when a change is written to the running module with no new epoch |

- A `number` is kept to 0.01 of its unit

## PUT /api/v1/radio

Validates and applies AD9363 receive settings (RAD-01 to RAD-04), then reads
them back.

Request: any subset of the six settings.  Fields left out keep their value,
except where a rule below moves one to fit another.

```json
{
  "center_frequency_hz": 1090000000,
  "sample_rate_sps": 4000000,
  "rf_bandwidth_hz": 2000000,
  "gain_mode": "manual",
  "gain_db": 40,
  "rf_port": "A_BALANCED"
}
```

Reply, 200:

```json
{
  "radio": {
    "center_frequency_hz": 1089999998,
    "sample_rate_sps": 4000000,
    "rf_bandwidth_hz": 2000000,
    "gain_mode": "manual",
    "gain_db": 40,
    "rf_port": "A_BALANCED",
    "warnings": []
  }
}
```

Rules:

- All fields are validated before any is written.  A 400 means the radio was
  not touched
- If the driver rejects a write partway, the service restores the previous
  values and returns `hardware_error`
- `radio` in the reply is the read-back, which can differ from the request:
  the driver rounds frequency and bandwidth to what the chip can produce
- `gain_db` is accepted only when the resulting `gain_mode` is `manual`;
  otherwise it is `invalid_value`.  In the automatic modes the reported
  `gain_db` is the gain the chip has chosen at that moment
- The gain range moves with the frequency, so a frequency change in manual
  mode can leave the gain outside the new range.  The gain is then set to
  the nearest allowed value and the reply carries a warning, `code`
  `adjusted`.  This holds for a `gain_db` sent with the new frequency and
  for the gain the radio already held
- `gain_db` outside the range with no frequency change is `out_of_range`:
  that range is the one in `capabilities.gain_db`
- A `sample_rate_sps` sent without `rf_bandwidth_hz` takes the bandwidth with
  it: one wider than the new rate is narrowed to the rate.  A higher rate later
  widens it again, up to the bandwidth held before; a service restart forgets
  that one.  The reply has an `adjusted` warning for `rf_bandwidth_hz`
- An `rf_bandwidth_hz` in the request is used as sent, and later rates start
  from it.  Above `sample_rate_sps` it is accepted with a warning, `code`
  `aliasing`: the analog filter then passes signals from outside the sampled
  band, which can fold into it
- The body is at most 4096 bytes; a larger one is `invalid_json`
- During `SWITCHING` the request waits; see "Requests during a switch"
- A sample-rate change while a stream runs restarts the stream with a new
  epoch, since frame timing changes.  A running static spectrum restarts
  the same way, under a new spectrum epoch
- A center-frequency change restarts a running static spectrum under a new
  spectrum epoch, so rows of two tunings never share one.  The module's
  stream is not restarted for it
- While a recording is being created, armed, recording or draining, any
  request is refused with 409 `wrong_state`: the recording's metadata holds
  one set of settings for the whole file ([`recorder.md`](recorder.md))

While `fm-v1` runs ([`fm-v1.md`](fm-v1.md#service-and-browser), "Service and
browser"):

- A sample rate moves to the nearest whole multiple of 480 kHz from 2.4 to
  61.44 MSPS: 20 MSPS gives 20.16 MSPS.  The reply gives the rate set, and
  the stream restarts with a new epoch as for any rate change
- The station stays in range: at most the smaller of half `rf_bandwidth_hz`
  and half `sample_rate_sps`, less 100 kHz, from the center.  When a new rate
  or bandwidth would leave it out, the center moves to the quietest spot in
  range of the station, as the park does.  The reply takes about 1 s longer and
  has an `adjusted` warning for `center_frequency_hz`
- A `center_frequency_hz` that would leave the station out of range is refused
  with 409 `wrong_state` and changes nothing.  Tune to a station near the new
  center instead: the center follows
- Every other change is taken with the audio marked `SETTLING` from the
  first write; a new center rewrites the tuner, so the station stays where
  it was, with no new epoch
- Unloading `fm-v1` leaves the radio as it is

`warnings` lists every setting outside its guaranteed range (RAD-03, RAD-07).
It stays in the status reply for as long as the setting holds.

```json
{"field": "center_frequency_hz", "code": "unguaranteed", "message": "outside 325 MHz to 3.8 GHz"}
```

An `adjusted` warning is different: it reports what one request did, so it
appears in that request's reply only and not in later status replies.

```json
{"field": "gain_db", "code": "adjusted", "message": "Gain set to 71 dB, the limit at this frequency"}
```

One more warning can appear, with `field` `tx` and `code` `tx_enabled`: the
transmit oscillator was found powered up.  The service powers it down at
start, so this means something else on the board turned it on (RAD-05).

| Setting | Rejected | Accepted and flagged |
|---|---|---|
| `center_frequency_hz` | below 70 MHz or above 6 GHz | outside 325 MHz to 3.8 GHz |
| `sample_rate_sps` | below 2083333 or above 61440000 | above 30720000 |
| `rf_bandwidth_hz` | below 200 kHz or above 56 MHz | above 20 MHz |
| `gain_db` | outside `capabilities.gain_db` with the frequency unchanged, or not a whole number | none; adjusted with a warning when a frequency change moves the range |
| `gain_mode` | not in `capabilities.gain_modes` | none |
| `rf_port` | not in `capabilities.rf_ports` | none |

The rejection limits are the driver's own, read at start-up, not constants in
the service.  There is no transmit setting and no way to enable TX (RAD-05).

## POST /api/v1/mode

Requests a switch to a profile (scenario S3).  The switch runs in the
background; the reply comes back at once.

Request: `profile` is required.  `parameters` is optional and takes the same
names as `PUT /api/v1/mode/parameters`; anything left out starts at its
default.

```json
{"profile": "null-v1", "parameters": {"frame_period_us": 50000}}
```

Reply, 202:

```json
{"transition_id": 7, "state": "SWITCHING"}
```

| Case | Reply |
|---|---|
| `profile` not in the profile list | 404 `not_found` |
| a parameter fails the profile's schema | 400, nothing is changed |
| a required parameter left out | 400 `invalid_value`, nothing is changed |
| profile listed but `loadable` is false | 409 `wrong_state` |
| `fm-v1` while a recording holds the radio | 409 `wrong_state`: its load sets the radio |
| the partial bitstream or the overlay does not match its hash in the manifest | 409 `wrong_state`, nothing is changed and a running stream keeps running (DFX-07) |
| the modules were built for another static design | 409 `wrong_state` (DFX-06) |
| another transition is active | 409 `busy` (DFX-02) |
| the named profile is already loaded | accepted: the module is reloaded and verified |

The hashes are checked when the request arrives, before the switch is
accepted, so a file that fails never starts a transition.

Progress and the outcome arrive as `transition` events on the WebSocket and in
`dfx` in the status reply.  A client that has no WebSocket polls status until
`dfx.transition_id` matches and `dfx.state` is no longer `SWITCHING`.

Outcomes:

| Outcome | `dfx.state` after | Meaning |
|---|---|---|
| `ok` | `ACTIVE` | new module loaded and verified, parameters applied, stream running under a new epoch (DFX-08) |
| `rolled_back` | `ACTIVE` | a stage failed; the module that ran before is loaded and verified again and streams under a new epoch; `dfx.last_error` names the stage and the restored profile |
| `rolled_back` | `DEGRADED` | a stage failed and no module could be restored; none is loaded and the stream is stopped |

Stages and what can fail in each:

| `stage` | Work | `code` on failure |
|---|---|---|
| `STOP_INGRESS`, `DRAIN`, `QUIESCED` | the running stream is stopped; a module that does not go idle within 1 s is reset, counted in `recoverable_errors`, and the switch goes on (DFX-03) | none |
| `LOAD_RM` | the old module is held in reset and its register device removed (DFX-04) | `remove_failed`; `not_loadable` when the service starts and the default profile's files are missing, damaged or for another static design |
| `APPLY_OVERLAY` | the partial bitstream is programmed and the new module's register device added | `load_failed`.  The message says whether the FPGA manager failed or the kernel did not apply the overlay |
| `PROBE_AND_SELF_TEST` | the module is released; its ID, interface version and build ID are compared with the manifest; its self-test runs (DFX-15) | `no_answer`, `identity_mismatch`, `self_test_failed` |
| `CONFIGURE` | parameters are written and the stream starts.  For `fm-v1` the radio is set first: 30.72 MSPS, `rf_bandwidth_hz` 22 MHz, center 98.0 MHz | `configure_failed` |
| `PARK` | `fm-v1` only: the center moves to the quietest spot within 1 MHz of 98.0 MHz, as `POST /api/v1/mode/park` does | `park_failed` |
| `ROLLBACK` | after any failure: a module is restored, verified the same way and its stream started; see "After a failed switch" | none of its own |

### After a failed switch

The rollback tries two modules in order and stops at the first that loads,
passes its checks and starts its stream:

| Order | Module | Started with |
|---|---|---|
| 1 | the module that ran before the switch | the parameters it had |
| 2 | `null-v1` | its default parameters |

- The first is skipped when no known profile was loaded before the switch,
  as at service start
- A restored module streams under a new epoch, whether or not the stream was
  running before the switch.  The state is `ACTIVE`, and
  `dfx.last_error.restored` names the module
- A restore that fails is added to the message in `dfx.last_error`, once per
  module
- `switch_failures` goes up by one for every `rolled_back` outcome

Rules for `DEGRADED`:

- It means only that nothing could be restored: no module is loaded and
  `module` is `null`
- A failed load can leave the kernel unable to load or remove a module until
  the board is reset.  No restore is tried then; the message says so, and
  every later mode request fails at `LOAD_RM`
- `PUT /api/v1/stream` with `run` true is refused with 409 `wrong_state`,
  since no module is loaded (DFX-10)
- Any successful mode request leaves `DEGRADED`

At start the service runs one such switch to its default profile, or after a
crash to the module that ran before
([`device-service.md`](device-service.md#start-at-boot)).  If that profile
cannot be loaded, the outcome is the same as a failed switch with no
module before it: `null-v1` is loaded and streaming, and the reason is in
`dfx.last_error`.

## PUT /api/v1/mode/parameters

Validates and applies parameters of the loaded module.

Request: any subset of the profile's parameters.

```json
{"parameters": {"frame_period_us": 50000}}
```

Reply, 200: all current values.

```json
{"parameters": {"frame_period_us": 50000, "payload_words": 508}}
```

- Names and limits are checked against the profile's schema (SVC-06); a
  failed check changes nothing
- A parameter the module samples only at start is applied by stopping and
  restarting the stream, which publishes a new epoch.  The stream ends with
  reason `parameter_change`
- A request that changes only `live` parameters writes them to the running
  module: same epoch, no gap.  A `station_hz` out of range from the center
  moves the center too, as in [PUT /api/v1/radio](#put-apiv1radio), with about
  1 s of silence.  While a recording holds the radio such a station is refused
  with 409 `wrong_state`, and nothing is changed
- With the stream stopped the values are written and take effect at the next
  start
- With no module loaded the reply is 409 `wrong_state`
- During `SWITCHING` the request waits; see "Requests during a switch"

## POST /api/v1/mode/park

Moves the center to a quiet spot near 98.0 MHz, or near the station, while
`fm-v1` runs.
The load of `fm-v1` does the same in its `PARK` stage.

Request: an empty object.

```json
{}
```

The service sets the center to 98.0 MHz, steps the tuner across the 21
spots 100 kHz apart from 97.0 to 99.0 MHz, reads `CHANNEL_POWER` over one
whole window at each, and sets the center to the spot that reads lowest; on
a tie the one nearer 98.0 MHz.  If the station is not in range from all of
them, at a low sample rate, the spots lie within 1 MHz of the station instead.
Spots within 150 kHz of the station or out of its range are left out, so
`spots` can have fewer than 21 entries; in a band too narrow for any, the
center goes as far from the station as it can.  The audio is marked `SETTLING` throughout,
and frames keep flowing.  About 1.5 s; the reply comes when it is done.

Reply, 200: the radio as read back, and the spots.

```json
{
  "radio": {"center_frequency_hz": 98599998, "sample_rate_sps": 30720000, "...": "..."},
  "park": {
    "center_frequency_hz": 98600000,
    "spots": [{"frequency_hz": 97000000, "channel_power_dbfs": -46.99}, "..."]
  }
}
```

| Case | Reply |
|---|---|
| any field in the request | 400 `unknown_field` |
| `fm-v1` is not running | 409 `wrong_state` |
| a recording holds the radio | 409 `wrong_state` |

## PUT /api/v1/stream

Stops or restarts the loaded module's stream without reloading it.  A
completed switch starts the stream by itself, so this is needed only to stop
a stream, or to start one again after a stop or after boot.

Request:

```json
{"run": true}
```

Reply, 200:

```json
{"run": true, "state": "ACTIVE", "stream_epoch": 3}
```

- `run` true: reset the module, arm DMA, open both gates, publish a new
  epoch; `dfx.state` becomes `ACTIVE`
- `run` false: close the ingress gate, quiesce, close the egress gate;
  `dfx.state` becomes `IDLE`
- Setting the value it already has is not an error and changes nothing
- `run` true with no module loaded, or with a module that is not a known
  profile, is 409 `wrong_state`: the DMA never runs against an unknown module
  (DFX-10)
- After the service starts the stream runs, started by the load of the
  default profile
- During `SWITCHING` the request waits; see "Requests during a switch"

## PUT /api/v1/spectrum

Starts, stops and configures the static spectrum.  It runs from service
start with its default parameters, so this is needed only to change them or
to stop it.

Request: `run`, `parameters`, both or neither.  `parameters` takes any
subset of the names in `spectrum.parameters` of the profile list.

```json
{"run": true, "parameters": {"fft_log2": 12, "row_period_us": 200000}}
```

Parameters:

| Name | Type | Default | Meaning |
|---|---|---|---|
| `fft_log2` | integer, 8 to 12 | 10 | log2 of the FFT size |
| `avg_auto` | boolean | true | the service chooses `avg_count` |
| `avg_log2` | integer, 0 to 13 | 4 | log2 of the FFTs per row, used only while `avg_count` is 0; set only with `avg_auto` false |
| `row_period_us` | integer, 1000 to 2^32 - 1 | 100000 | shortest time between row starts, in microseconds |
| `avg_count` | integer, 0 to 65535 | 0 | FFTs per row; 0 for 2^`avg_log2`; set only with `avg_auto` false |

Automatic averaging, `avg_auto` true:

- At every start the service sets `avg_count` to the most FFTs whose blocks, and
  the sending of the row after them, fit in `row_period_us`, from 1 to 65535.
  It works from the FFT size, the radio's sample rate and the engine time in
  [`spectrum-v1.md`](spectrum-v1.md).  Rows then come on time and the spectrum
  uses as much of the signal as it can
- One FFT takes the longer of collecting its N samples and transforming
  them: at N = 1024 and 30.72 MSPS, 63.76 us.  Sending a row takes N + 3
  cycles, 10.27 us.  So 1568 FFTs fit in 100 ms: a row every 100 ms, 52.3 %
  of the samples
- `avg_log2` keeps its value and is not used
- A sample-rate change starts the spectrum again, and the averaging is
  chosen again for the new rate
- Naming `avg_count` or `avg_log2` needs `avg_auto` false, already or in
  the same request; otherwise the request is 400 `invalid_value` with the
  field named.  With `avg_auto` set false alone, the values in use stay
- `avg_log2` named without `avg_count` sets `avg_count` to 0, so a request
  written for 1.3 gets 2^`avg_log2` FFTs per row as before

```json
{"parameters": {"avg_auto": false, "avg_count": 1000}}
```

Reply, 200: the `spectrum` object of the status reply, after the change.

```json
{"spectrum": {"state": "RUNNING", "spectrum_epoch": 2, "frame_bytes": 16416}}
```

The example is cut short: the reply carries every field.

- Names and limits are checked against the schema before anything changes;
  a 400 means nothing was changed
- The spectrum samples its parameters when it starts.  New values for a
  running spectrum end its stream with reason `parameter_change` and start
  it again under the next spectrum epoch
- Values equal to the ones it has, and `run` equal to its state, change
  nothing and start no epoch
- With the spectrum stopped the values are stored and used at the next start
- `run` false stops it, with reason `stopped`.  The module's stream is not
  touched, in either direction
- The parameters are kept by the service, through stops, radio changes and
  module switches, until the service restarts
- In state `FAILED` every request is 409 `wrong_state`; `spectrum.error`
  says why.  Modules still load and stream
- The spectrum is not part of a module switch: its stream and epoch continue
  through one.  The service does not collect rows during the partial load,
  about 0.1 s, so a row may arrive late
- During `SWITCHING` the request waits; see "Requests during a switch"

## Requests during a switch

A switch takes on the order of a second.  What a request does in that time:

| Request | During `SWITCHING` |
|---|---|
| `GET /api/v1/status`, `GET /api/v1/profiles` | answered at once |
| `POST /api/v1/mode` | refused at once with `busy` (DFX-02) |
| `PUT /api/v1/radio`, `PUT /api/v1/mode/parameters`, `PUT /api/v1/stream`, `PUT /api/v1/spectrum` | queued, applied in arrival order when the switch ends, then answered |

- A queued request that has waited 5 s (provisional) is dropped unapplied and
  answered with `busy`.  A switch takes about 0.2 s on the board, so this
  only happens if a load hangs
- A queued parameter request is checked against the profile loaded when it
  runs, not the one loaded when it arrived
- Only the reply to that one request is late.  Status requests and the
  WebSocket keep running, so the UI stays live and can show the setting as
  pending

## Captures

Version 1.5.  The requests, the capture object, the downloads and the
metadata are specified in [`recorder.md`](recorder.md#api), "API".

| Request | Does |
|---|---|
| `POST /api/v1/captures` | creates a recording and allocates its ring; 201 with `{"capture": ...}` |
| `GET /api/v1/captures/{id}/data` | the samples as a streamed download; starting it starts the recording |
| `DELETE /api/v1/captures/{id}` | stops the recording; the download goes on until the ring is sent |
| `GET /api/v1/captures/{id}` | `{"capture": ...}` |
| `GET /api/v1/captures/{id}/meta` | the SigMF metadata once the recording is done |

Only the latest recording is kept: any other ID is 404 `not_found`.

## GET /ws

One WebSocket carries JSON events as text messages and sample-derived data as
binary messages (SVC-04).  Every client receives everything; there is no
subscription message in version 1.  Messages from the client are ignored.

- At most 4 clients at once (provisional).  A further upgrade request is
  refused with 409 `busy`
- A plain `GET /ws` with no upgrade is 400 `invalid_value`
- The service sends a WebSocket ping every 10 s; browsers answer by
  themselves.  A client that stops answering is closed after about 70 s, and
  keeps its place among the 4 until then

### JSON events

Every event has a `type`.

| `type` | Sent | Contents |
|---|---|---|
| `hello` | once, on connect | the full status object under `status`, so the UI needs no separate first request |
| `status` | once per second (provisional) | `dfx`, `radio`, `counters`, `fpga_manager`, `spectrum` and `capture` from the status object |
| `transition` | at each stage change of a switch | `transition_id`, `state`, `stage`; the last one has `stage` `null`, `outcome`, and for `rolled_back` an `error` with `stage`, `code`, `message`, `log_reference`, `profile` and `restored`, as in `dfx.last_error` |
| `epoch` | when a stream starts, and after `hello` to a client that connects while one runs | the stream description below |
| `stream_end` | when a stream stops | `stream_epoch` and `reason`: `stopped`, `switch`, `radio_change`, `parameter_change` or `fault` |
| `spectrum_epoch` | when the static spectrum starts, and after `hello` and `epoch` to a client that connects while it runs | the description below |
| `spectrum_end` | when the static spectrum stops | `spectrum_epoch` and `reason`: `stopped`, `radio_change`, `parameter_change` or `fault` |
| `capture` | when a recording is created and at each change of its state | the capture object under `capture` ([`recorder.md`](recorder.md)) |

```json
{
  "type": "epoch",
  "stream_epoch": 3,
  "profile": "null-v1",
  "module_id": 1,
  "payload_format": "TEST_U64",
  "frame_bytes": 4096,
  "input_samples_per_frame": 0,
  "sample_rate_sps": 4000000,
  "center_frequency_hz": 1089999998,
  "parameters": {"frame_period_us": 100000, "payload_words": 508}
}
```

```json
{
  "type": "spectrum_epoch",
  "spectrum_epoch": 2,
  "module_id": 3,
  "payload_format": "SPEC_AVG_PEAK_U16",
  "frame_bytes": 16416,
  "sample_rate_sps": 4000000,
  "center_frequency_hz": 1089999998,
  "parameters": {"fft_log2": 12, "avg_auto": true, "avg_log2": 4, "row_period_us": 100000, "avg_count": 97}
}
```

```json
{
  "type": "transition",
  "transition_id": 7,
  "state": "SWITCHING",
  "stage": "LOAD_RM"
}
```

### Stream epochs

A stream epoch is one unbroken run of frames from one module with one
configuration.  The number goes up by one each time a stream starts, for any
reason: a start request, a completed switch, a radio or parameter change that
restarts the stream, or recovery from a fault.

- Frames with different epochs must never be mixed.  On a new `epoch` event
  the UI clears its waterfall and audio buffers (UI-05)
- A binary frame whose header `epoch` is older than the latest `epoch` event
  is discarded by the client
- Within an epoch, `sequence` counts frames from 0; a gap means lost frames
- The static spectrum has its own epochs, counted in `spectrum_epoch`, under
  the same rules.  The two counters are independent: a module switch starts
  a stream epoch and leaves the spectrum epoch alone

### Binary frames

Each binary message is a 32-byte header followed by the payload.  Little
endian.

| Offset | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `version` | 1 |
| 1 | u8 | `header_bytes` | 32; lets a later version grow the header |
| 2 | u8 | `frame_type` | 1 = module result frame; 2 = static spectrum row; other values reserved |
| 3 | u8 | `service_flags` | below |
| 4 | u16 | `module_id` | from the module's frame header |
| 6 | u16 | `payload_format` | code from the registry in [`rm-interface.md`](rm-interface.md) |
| 8 | u32 | `epoch` | epoch this frame belongs to: the stream epoch for type 1, the spectrum epoch for type 2 |
| 12 | u32 | `sequence` | from the module's frame header |
| 16 | u64 | `first_sample_index` | from the module's frame header |
| 24 | u32 | `payload_bytes` | payload length; equals the message length minus `header_bytes` |
| 28 | u8 | `module_flags` | `flags` from the module's frame header, unchanged |
| 29 | u8[3] | reserved | 0 |

`service_flags`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `CLIENT_DROPPED` | the service dropped one or more frames for this client before this one |
| 1 | `RATE_LIMITED` | the service is forwarding only some of the module's frames |
| 7:2 | reserved | 0 |

- The payload is the module's payload with the padding removed
- The header is 32 bytes so the payload starts on an 8-byte boundary; a
  browser can then view it as a typed array of any element size without
  copying
- A frame of `fm-v1` has a 40-byte header, `header_bytes` 40, with its
  readouts after the first 32 bytes, read once per frame.  The
  payload starts at `header_bytes`

| Offset | Type | Field | Meaning |
|---|---|---|---|
| 32 | i32 | `channel_power_cdbfs` | `CHANNEL_POWER` in 0.01 dBFS; -2^31 before the first window |
| 36 | u32 | `swing_hz` | the peak swing in Hz over the last 1.09 s, measured from the carrier; 2^32 - 1 before the first window |

- The service mutes the `fm-v1` audio marked `SETTLING`, and marked
  `SQUELCHED` unless `monitor` is on.  The mute fades out over the first
  240 samples (5 ms) of a marked run and back in over the 240 after it; the
  flag bits stay as the module set them
- A client ignores a frame whose `version` or `frame_type` it does not know
- A type 2 frame has the same layout.  Its `module_id` is 3, its
  `payload_format` `SPEC_AVG_PEAK_U16`, and `sequence` and `first_sample_index` count
  within the spectrum epoch.  Sample indexes of the two frame types are not
  comparable: each path counts from the moment its own gate opened

### Rate and overload

| Limit | Value |
|---|---|
| Binary frames forwarded per client | 20 per second of each frame type; every audio frame of `fm-v1` |
| Queue per client | 32 frames, plus 16 JSON events |
| `status` event rate | 1 per second |
| Clients | 4 |
| Frame buffers in the service | 64, shared by all clients |

- The service forwards whole frames or nothing; it never sends raw
  AD936x-rate samples (SVC-05)
- When a client's queue is full, new binary frames for that client are
  dropped and counted, and the next frame it does receive carries
  `CLIENT_DROPPED` (SVC-09)
- `RATE_LIMITED` is set on a frame when the service skipped one or more
  frames of the same type for this client since the last one it sent, to
  hold the rate.  The two frame types are paced apart, so a fast decoder
  never costs a client its spectrum rows
- If every frame buffer is in use the frame is dropped for all clients and
  counted
- JSON events are never dropped.  A client too slow to take them is
  disconnected and reconnects to a fresh `hello`
- One slow client never delays another client or the hardware

## Static files

Any path outside `/api` and `/ws` serves the UI bundle (SVC-02).  `/` serves
`index.html`.  The service never serves a file outside the bundle directory.
