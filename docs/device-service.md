# Device service

Structure, build and options of the native service that owns the board's hardware and serves the UI.

The HTTP and WebSocket contract is in [`api.md`](api.md).  Its place in the
system is in [`project-definition.md`](project-definition.md).

## Status

API 1.7, after release `1ed4d8d`: the service runs on the build host with a fake
hardware layer and on the board with the real one, where the root filesystem
starts it at boot on port 80.  It serves status, profiles and the UI bundle
([`ui.md`](ui.md)), sets the radio, loads modules into the partition, starts and
stops the loaded module's stream, runs the static spectrum, records raw IQ
as a download, runs the service side of `fm-v1`, and sends frames and JSON
events over the WebSocket.

## Layers

| Layer | Files in `sw/service/` | Role |
|---|---|---|
| Entry point | `main.c` | options, start-up order, shutdown on `SIGINT` or `SIGTERM` |
| Web | `api.c`, `ws.c` | routes under `/api/v1`, JSON replies, the common error body; the WebSocket fan-out |
| Core | `status.c`, `radio.c`, `stream.c`, `spectrum.c`, `mode.c`, `capture.c`, `fm.c`, `profiles.c`, `manifest.c`, `resume.c`, `sha256.c`, `api_error.c` | builds replies, applies radio requests, runs the stream and its parameters, runs the static spectrum, switches modules, runs the recorder, runs `fm-v1`'s service side, holds the profile table, reads the DFX manifest, keeps the loaded module on file for after a crash, hashes module files |
| Hardware thread | `hwthread.c` | the one thread that may call the hardware layer |
| Hardware | `hw.h`, `hw_board.c`, `hw_board_radio.c`, `hw_board_stream.c`, `hw_board_spectrum.c`, `hw_board_module.c`, `hw_board_capture.c`, `hw_fake.c` | the interface to the board, its board implementation, and its fake for the build host |

Rules:

- the web and core layers compile unchanged for the board and the build host;
  only the hardware implementation differs
- nothing above `hw.h` opens a device, a sysfs file or a register
- every hardware call runs on the hardware thread.  A web handler hands it a
  job with `hwthread_call` and waits.  Jobs run one at a time in arrival
  order, so hardware access needs no further locking.  A module switch is
  queued with `hwthread_post`, which does not wait
- the one exception is the capture path, `hw_capture_*`: it uses no device the
  other calls use, and the recorder calls it from its own threads so a module
  switch never holds up a recording ([`recorder.md`](recorder.md#data-path),
  "Data path")
- web handlers may block: CivetWeb runs each connection on its own thread.
  A recording's download holds one of the 8 worker threads for as long as
  it runs
- the audio path runs at real-time priority, `SCHED_FIFO` 40: the hardware
  thread, which takes the module's frames, and each WebSocket sender
  thread.  The recorder's capture thread is above it at 50.  Without the
  privilege, as on the build host, the service warns once and runs on.  A
  slow job on the hardware thread still holds the frames back: the egress
  ring keeps 16, and `counters.frame_wait_max_ms` shows the longest wait
- the audio path's threads are kept on CPU 1.  The USB interrupt and its
  network work run on CPU 0, and Linux lets a thread that sends from there do
  the waiting network work first: during a full-rate download one 8 KB write
  took up to 71 ms
- `tcp_nodelay` is on.  CivetWeb sends a WebSocket frame as two writes, and
  without it TCP holds the end of the frame until the client has confirmed
  the rest

## Hardware layer

`sw/service/hw.h` declares it.  All calls return 0 or a negative `errno`.

| Call | Returns |
|---|---|
| `hw_open`, `hw_close` | set up and release the backend |
| `hw_backend_name` | `board` or `mock`, reported in the status reply |
| `hw_read_kernel_release` | kernel release string |
| `hw_read_static_id` | commit, clean flag and commit time of the booted static design |
| `hw_read_module_id` | loaded module's ID, version, ABI version and frame size; `-ENODEV` when no module answers, which the status reply shows as `"module": null` |
| `hw_read_fpga_manager` | FPGA manager state and flags |
| `hw_read_radio`, `hw_read_radio_limits` | current radio settings, and the driver's limits and choices |
| `hw_write_radio_center_frequency`, `_sample_rate`, `_rf_bandwidth`, `_gain_mode`, `_gain` | write one receive setting each; no range check and no read-back, which belong to `radio.c` |
| `hw_write_module_extension` | write one register of the module's extension window |
| `hw_module_remove` | hold the module in reset and remove its register device |
| `hw_module_load` | program the partition with a partial bitstream and add the module's register device from its overlay |
| `hw_module_release`, `hw_module_self_test` | take the module out of reset; check its register path and run its self-test |
| `hw_stream_start` | reset the module, write its parameters, arm the DMA, open both gates; returns the frame size |
| `hw_stream_stop` | close the ingress gate, quiesce the module, close the egress gate, stop the DMA |
| `hw_stream_next_frame` | the next finished frame, if one is ready |
| `hw_read_counters` | module and static shell counters |
| `hw_read_module_extension` | one register of the loaded module's extension window |
| `hw_spectrum_prepare` | take the static spectrum through reset, read its identity, run its self-test; `-ENODEV` when the static design has none |
| `hw_spectrum_start`, `hw_spectrum_stop`, `hw_spectrum_next_frame` | the three stream calls, for the spectrum's own shell and output path |
| `hw_spectrum_read_counters` | the spectrum's counters and those of its shell |
| `hw_capture_available` | whether the static design has the capture counters and the capture device |
| `hw_capture_open_ring`, `hw_capture_close_ring` | set the capture device to RX1 and allocate and map the recorder's ring of DMA blocks; free it |
| `hw_capture_start`, `hw_capture_stop` | queue every block, open the counters' window and start the DMA; freeze the window, then stop the DMA |
| `hw_capture_next_block`, `hw_capture_release_block` | the oldest filled block, waiting up to a timeout; hand a block back to the DMA |
| `hw_capture_read_counters` | a snapshot of the capture counters' window, in samples |

The fake (`hw_fake.c`) imitates a board booted with the static design named
in the DFX manifest.  A loaded `spectrum-v1` produces a synthetic spectrum,
`fm-v1` a tone with its marks and readouts; any other module behaves as
`null-v1`.  Its radio imitates what the
board's driver was seen to do: the same limits, a gain range that moves with
the frequency band, a gain clamped by a frequency move, a gain write refused
outside manual mode, and a frequency read back slightly off the request.

The fake starts with no module in the partition, as the board does.  A load
takes `PLUTOSKY_FAKE_LOAD_MS` milliseconds, 60 by default.
`PLUTOSKY_FAKE_FAULTS` is a comma-separated list of `<fault>:<n>`, which
makes the nth call of that kind since the service started fail:

| Fault | Effect |
|---|---|
| `remove` | the old module cannot be removed |
| `load` | the load fails and can be retried |
| `overlay` | the load fails as a refused overlay does: the FPGA manager reports no error, but no register device appears |
| `stuck_load` | the load fails and every later load or removal is refused, as after a failed overlay on the board |
| `slow_load` | the load takes 6.5 s |
| `identity` | the loaded module reports a wrong build ID |
| `self_test` | the self-test fails |
| `quiesce` | the module does not go idle when its stream stops |
| `start` | the module refuses its configuration at stream start |

`PLUTOSKY_FAKE_STATIC_COMMIT` replaces the static design the fake reports,
so the manifest no longer matches it.

Setting `PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ` to a bandwidth makes the fake
refuse that one value, which is how the contract test reaches the restore
path.

The fake's stream produces `null-v1` frames on a timer, with the same header
and `TEST_U64` payload the real module emits, so one test checks payloads on
both.  It skips frames when they are not collected, as the module does.

With `spectrum-v1` loaded the fake has the module's three registers, their
reset values and ranges, and `FRAME_BYTES` = 32 + 4 x N.  Its
`SPEC_AVG_PEAK_U16` rows are made up, not computed from samples:

| Part | Shape |
|---|---|
| Noise floor | -80 dBFS per bin at N = 1024, 3 dB lower for each doubling of N; the bin-to-bin spread is 4.3 dB with no averaging and shrinks with the square root of the average count |
| Tone | bin N/8 (one eighth of the sample rate above the center) at -12.04 dBFS, value 10239, with both neighbors 6.02 dB lower as under a Hann window.  Same place and level as the tone of `make spectrum-test` |
| Hump | peak -40 dBFS, 30 dB down at N/64 bins from its center; the center moves between -5/16 and -3/16 of the sample rate and back every 20 s, so a waterfall shows movement |
| Peak of the noise | above the average floor by 10 log10 of the harmonic number of the block count, what the largest of that many noise powers comes to on average: 5.3 dB at 16 blocks; never below the average of its bin |
| Burst | bin 3N/8, as if present in one block of each row: -30 dBFS, value 8712, in the peak, and 3.01 dB lower per doubling of the block count in the average |

- The tone and its neighbors carry no noise, so a test can compare them
  exactly
- Rows come every `row_period_us`, or slower when the blocks of one row take
  longer, with the block time of the real module: the longer of collecting
  a block and transforming one
- The static spectrum's `samples_used` is the rows sent times N times the
  block count
- The radio settings do not move the signals: they sit at fixed fractions of
  the sample rate

The fake's static spectrum is always present and makes the same rows, from
its own state, whatever module is loaded.  The fault `spectrum_test` makes
its self-test fail.

With `fm-v1` loaded the fake has the module's extension registers, their
reset values and the start checks on `DECIMATION`, `WIDTH` and
`FRAME_SAMPLES`.  It sends a frame of `AUDIO_S32` once its last sample
exists, every `FRAME_SAMPLES` / 48000 s:

| Part | Shape |
|---|---|
| Audio | a 1 kHz tone at full modulation, 20480 counts of 2^16: -4.1 dBFS peak, -7.1 dBFS RMS |
| `SETTLING` | the first 192 samples after `RUN`; 432 samples from a `TUNE_STEP` write; every sample while `SETTLING_HOLD` is 1 and 192 after it ends |
| `SQUELCHED` | from `SQUELCH_THRESHOLD` and `SQUELCH_HYSTERESIS` against the channel power, decided per frame |
| Band | the tuned frequency is the center plus `TUNE_STEP`.  Stations at 99.9 MHz (-20 dBFS), 101.1 MHz (-35) and 95.1 MHz (-48) fill 100 kHz either side; the radio's own bump reads -52 dBFS within 150 kHz of the center; elsewhere a floor of -70 to -80 dBFS per 100 kHz spot, and -90 at 97.4 MHz, the quietest spot near 98.0 MHz |
| `CHANNEL_POWER` | the band's level in the module's units for the R set; 0 before the first window |
| `FREQ_TOTAL`, `MEASUREMENTS` | windows of 8192 samples at 240 kHz since `RUN`; a station's carrier sits 250 Hz above its frequency |
| `SWING_PEAK` | the carrier's offset plus and minus 75 kHz on a station, 69.6 kHz of noise elsewhere |

## Board hardware layer

`hw_board.c` and `hw_board_radio.c`.  Devices are found by name, never by
number or address.

| State | Source |
|---|---|
| Static shell registers and counters | UIO device `shell-ctrl` ([`static-shell.md`](static-shell.md)) |
| Static build ID | UIO device `sysid`: commit, clean flag and commit time from the `axi_sysid` ROM, read once at start |
| Module registers | UIO device `rm` ([`rm-interface.md`](rm-interface.md)) |
| FPGA manager | `state` and `flags` under `/sys/class/fpga_manager/` |
| Radio settings and limits | the `ad9361-phy` folder under `/sys/bus/iio/devices/` |
| Recorder ring | the `cf-ad9361-lpc` IIO device: its `scan_elements` and `buffer` sysfs files, and the IIO DMA buffer's block ioctls on its `/dev` node (`hw_board_capture.c`) |
| Capture counters | UIO device `capture-counters` ([`recorder.md`](recorder.md)) |
| Kernel release | `uname` |

Start: the service checks the shell's `MAGIC` and `VERSION`, then writes
`CONTROL` = 0 if a module device exists.  That releases `RM_RESET` so the
module answers; both gates stay closed and nothing streams.
Exit: it sets `RM_RESET` again, the state the Phase 1 tools leave.

The module device exists only after a module's overlay was applied
([`boot-chain.md`](boot-chain.md)).  After a boot with no load there is none,
and the service reports no module.  The service looks the device up again on
each read, so a load by `make load-rm` is picked up; that tool leaves the module
in reset, so the module shows as absent until the service restarts.

Before each module read the service checks the shell's `STATUS.DECOUPLED`.
A decoupled window would return 0xFFFFFFFF and count in `DECOUPLED_ACCESSES`.

`overruns` and `framing_errors` are the shell's counters minus their value at
service start.  `dma_errors` stays 0 until the service drives the DMA.

The radio's receive port list is the driver's list cut down to the pairs
this board wires to a connector, a table in `hw_board_radio.c`.

## Stream

`stream.c` owns the stream state: stopped (`IDLE`) or running (`ACTIVE`), the
epoch number and the module's parameters.  Every change runs on the hardware
thread.

| Event | What happens |
|---|---|
| Start | find the loaded module in the manifest and profile table; `hw_stream_start` with the stored parameters; epoch + 1; `epoch` event |
| Stop | `hw_stream_stop`; `stream_end` event with the reason |
| Parameter change | check against the schema.  A change of `live` parameters only goes to the running module (`fm.c`), same epoch; any other change stops the stream if running, stores and writes the values, and starts it again |
| Sample-rate change | `radio.c` stops the stream before the write and starts it after, reason `radio_change` |
| Egress fault | the stream is stopped with reason `fault` and `dma_errors` counts it.  Restarting is left to the client until the service has a recovery path |

Frames: between jobs the hardware thread calls `stream_poll`, every 2 ms while a
stream runs and not at all otherwise.  Each finished frame is checked (`magic`,
header size, payload length), given the WebSocket header from
[`api.md`](api.md), and handed to `ws.c` without its padding.  A frame that
fails the check is dropped and counted in `dma_errors`.  `stream_poll` keeps the
longest gap between two of its calls in the epoch, `frame_wait_max_ms`.

Parameters are held by the service, because a module reset returns the
registers to their defaults.  They are read from the module once, then
written back at every start.  For most profiles each parameter is one
register; `fm-v1`'s values are turned into registers by `fm.c`.

`fm.c`, for `fm-v1` ([`fm-v1.md`](fm-v1.md#service-and-browser), "Service and
browser"):

| Part | Design |
|---|---|
| Start | `DECIMATION` from the rate, `TUNE_STEP` from the station and the center the radio reports, `DEEMPH_ALPHA` from the enum, the squelch dB values in `CHANNEL_POWER` units for that R |
| Each frame | read `CHANNEL_POWER` and `SWING_PEAK` once, write them after the 32-byte header, mute the marked samples with a gain that moves by 1/240 per sample: down while marked, up while not |
| Once a second | read `FREQ_TOTAL` and `MEASUREMENTS` together; average over the last 5 s; restart after any retune, from the second window after it |
| Radio rules | `radio.c` asks `fm.c` to fit a rate to a whole R and to refuse a setting the station cannot follow; before the writes it sets `SETTLING_HOLD` and waits 5 ms for the audio to fade out, and after them rewrites `TUNE_STEP` from the new center before clearing it |
| Park | a job on the hardware thread that calls `stream_poll` and `spectrum_poll` while it waits on each window, so frames keep flowing |

Board specifics, in `hw_board_stream.c`:

- Frame memory: the egress DMA device's second region, 1 MiB, used as 16
  slots of 64 KiB.  The DMA's destination is the region's physical address
  from sysfs plus the slot offset
- Two transfers are kept queued in the DMA, so the module is not held up
  while a finished frame waits to be read.  Completion is read from
  `TRANSFER_DONE` by transfer ID.  The DMA interrupt is not used
- Start order: frame size, DMA, egress gate, module `RUN`, ingress gate.  Stop
  order: ingress gate, `RUN` off, wait for `IDLE` while the DMA keeps taking
  frames, egress gate, DMA.  Both follow [`static-shell.md`](static-shell.md)
- A module that is not idle 1 s after `RUN` is cleared is put into reset,
  which closes both gates; `recoverable_errors` counts it (DFX-03)
- Both receive channels are enabled

## Static spectrum

`spectrum.c` owns the always-on spectrum of the static design
([`static-spectrum.md`](static-spectrum.md)): its state, its epoch number and
its parameters.  Every change runs on the hardware thread.

| Event | What happens |
|---|---|
| Service start | `hw_spectrum_prepare`; the module ID must be 3 and the build ID the first eight digits of the booted static commit; then start with the default parameters |
| Proof fails | state `FAILED` with the reason; nothing else is tried until the service restarts, and modules work as before |
| Start | with `avg_auto` true, `avg_count` set by the rule below; `hw_spectrum_start` with the stored parameters; spectrum epoch + 1; `spectrum_epoch` event |
| Stop | `hw_spectrum_stop`; `spectrum_end` event with the reason |
| `PUT /api/v1/spectrum` | check against the schema, and `avg_count` and `avg_log2` against `avg_auto`; `avg_log2` named alone sets `avg_count` to 0; with `avg_auto` choose `avg_count`; stop if running and something changes; store the values; start again if it is to run |
| Sample-rate or center-frequency change | `radio.c` stops it before the write and starts it after, reason `radio_change` |
| Module switch | nothing: the spectrum is not stopped.  The switch holds the hardware thread, so rows wait in the two queued DMA transfers and are collected when it ends |
| Output fault | stopped with reason `fault`; its `dma_errors` counts it |

- The parameter schema is the profile table's entry for module 3, the same
  one `spectrum-v1` uses as a module, with `avg_auto` added before
  `avg_log2`.  `avg_auto` has no register: the service keeps it, and
  `avg_count` and `avg_log2` reach the hardware
- The rule, in `automatic_avg_count`: one block takes the longer of
  collecting N samples at the radio's sample rate and the engine time of
  `spectrum_v1` 1.2, 1 + log2(N) x (N/2 + 21) + N + 21 cycles of 10 ns, and
  sending the row takes N + 3 cycles.  `avg_count` is the most blocks, from
  1 to 65535, that fit in `row_period_us` with the sending.  A core with
  other timing needs its own rule
- Rows: the hardware thread's poll calls `stream_poll` and then
  `spectrum_poll`, every 2 ms while either stream runs.  A row gets the same
  checks and WebSocket header as a module frame, with frame type 2 and the
  spectrum epoch
- On the board the spectrum is a second slot (`struct board_slot` in
  `hw_board.h`): the UIO devices `spectrum-shell`, `spectrum-window` and
  `spectrum-dma`, driven by the same code as the partition's slot in
  `hw_board_stream.c`.  Its ingress gate is opened with RX1 only
- A static design without those devices is not an error at start: the
  spectrum is reported `FAILED` and the service runs as before
- At exit the spectrum is stopped and left in reset

## WebSocket fan-out

`ws.c`.  The hardware thread never writes to a socket.

| Part | Design |
|---|---|
| Frame buffers | a fixed pool of 64, each large enough for the largest frame; allocated once, about 4 MB |
| Per client | a queue of at most 32 frames and 16 events, and a sender thread that does the blocking socket writes |
| Publishing a frame | under one lock, for each client: skip if its next 50 ms slot for that frame type has not come, drop and count if its queue is full, otherwise queue a reference.  Module frames and spectrum rows have a slot schedule each.  Slots are paced from a schedule, not from the last frame's arrival, so a module producing exactly 20 frames per second has all of them forwarded despite timing jitter.  Audio frames are not paced: every one goes to every client |
| Events | copied to each client's queue; a client with no room for one is marked failed and closed |
| Late joiner | the latest `epoch` event and the latest `spectrum_epoch` event are kept and queued after `hello`, in that order |
| Status event | a ticker thread builds it once a second while any client is connected |
| Client limit | 4.  Each open WebSocket holds one of the web server's 8 worker threads, so the limit keeps threads free for requests.  A slot is reserved when the upgrade request arrives |

So memory is bounded by construction: the pool, plus 16 short strings per
client.

## Radio requests

`radio.c` handles `PUT /api/v1/radio` in one job on the hardware thread, so
no other request sees a half-applied change.

| Step | Action |
|---|---|
| 1 | parse the body: field names and types.  Nothing has touched the hardware yet |
| 2 | read the driver's limits and the current settings; check every value against them |
| 3 | write what differs from the current value, in the order sample rate, bandwidth, frequency, gain mode, gain |
| 4 | if the driver refuses a write: write the earlier values back and answer `hardware_error` |
| 5 | read every setting back and return it |

- The service checks ranges itself because the driver cannot be relied on to:
  it clamps an out-of-range bandwidth silently instead of refusing it
- The receive port is checked but never written: the board connects one
- A rate sent alone takes the RF bandwidth with it.  The bandwidth held before
  a rate narrowed it is kept in memory until a request sets one; see
  [PUT /api/v1/radio](api.md#put-apiv1radio)
- The gain range depends on the frequency band.  After a frequency move the
  limits are read again and a manual gain is fitted to them; see
  [`api.md`](api.md)

Board specifics, in `hw_board_radio.c`:

- At start the transmit oscillator is powered down and both transmit
  attenuators are set to their maximum, 89.75 dB.  The service does not
  start if the oscillator does not read back as powered down (RAD-05).
  It stays down when the service exits
- The driver advertises 2083333 as the lowest sample rate and refuses that
  exact value.  The cause is integer rounding: the limit is an ADC clock of
  25 MHz divided by 12, which is 2083333.33.  A request for the advertised
  minimum is written as one hertz more, which the driver accepts and reads
  back as 2083333

## Module switching

`mode.c` runs the switch behind `POST /api/v1/mode`; the stages and failure
codes are in [`api.md`](api.md).

| Part | Where it runs | Why |
|---|---|---|
| Request checks: profile, parameters, static design, file hashes | the web thread that took the request | a refused request never touches the hardware or a running stream |
| The switch: stop the stream, remove, load, release, identity, self-test, configure, start | one job on the hardware thread | every other hardware request waits behind it, in arrival order |
| Status during a switch | the web thread, from the last snapshot read | the hardware thread is busy, and the partition must not be read while it is replaced |

- The mode request returns once the job is queued; it does not wait for it
- A radio, stream or parameter request waits for the hardware thread for at
  most 5 s (`HWTHREAD_QUEUE_LIMIT_MS`), then is taken out of the queue unrun
  and answered `busy`
- File hashes are computed by `sha256.c` over the files in the manifest's
  directory
- The service starts with one switch: to the module kept in `--resume-file`
  when there is one it can load, otherwise to `--default-profile`
- After every switch and every parameter change the job writes the loaded
  module and its parameters to that file (`resume.c`), in the form of a mode
  request
- A module loaded from the file runs with the radio as it is: the radio chip
  keeps its settings when the service dies.  `fm-v1` sets the radio as for a
  normal load only when it cannot run with them
- A switch that runs for over 20 s will not end (`STUCK_SECONDS`).  The status
  is then answered with an error instead of the last snapshot, so that a
  watcher sees it
- Before the stream is stopped the job notes the loaded module and its
  parameters.  After a failure it loads, verifies and starts that module
  again, then `null-v1` with its defaults if that fails
  (`MODE_ROLLBACK_PROFILE`); with neither restored the partition stays in
  reset and the state is `DEGRADED`
- No restore is tried after a load that returned `-ENOTRECOVERABLE`.  Any
  other load error leaves the slot free, and the restore runs
- Measured on the board: a `null-v1` to `null-v1` switch takes about 0.16 s
  from the request to `ACTIVE`

Hardware layer calls for a switch, in `hw_board_module.c` on the board:

| Call | On the board |
|---|---|
| `hw_module_remove` | set `RM_RESET`, unmap the module window, remove the overlay slot in configfs |
| `hw_module_load` | copy the partial bitstream to `/lib/firmware`, set the FPGA manager's `flags` to 1 and read it back, create the overlay slot and write the overlay, which programs the partition; set `flags` back to 0; after a failed write, remove the slot if the kernel reverted the overlay; require the manager in `operating` and the module's UIO device present |
| `hw_module_release` | clear `RM_RESET`, wait for the decoupler, check the module `MAGIC` |
| `hw_module_self_test` | write and read back `SCRATCH`, start the self-test, wait for pass or fail |
| `hw_log_reference` | the kernel uptime, for the error report |

Two kernel hazards shape `hw_module_load`:

- With `flags` at 0 ADI's kernel loads a partial bitstream as a full one and
  erases the PL, so the load is refused unless `flags` reads back 1.  Kernel
  patch 0002 ([`boot-chain.md`](boot-chain.md)) honors the overlay's own flag;
  the write and read-back stay, so the service is also safe on a kernel without
  the patch
- On ADI's kernel an overlay whose apply failed must not be removed: the
  removal faults the kernel.  With kernel patch 0001 the kernel reverts a
  failed apply itself and the slot's `status` reads `unapplied`.  configfs
  does not pass the apply error to the writer, so the service sees the
  failure as a missing module device.  It removes a failed slot only when
  `status` reads `unapplied`; the load then returns an error that can be
  retried.  When `status` reads
  `applied` after a failure, the load returns `-ENOTRECOVERABLE`, the slot
  is left in place, and no further load is tried until the board is reset

## Profiles

A profile is a loadable module as the API presents it.

| Part | Source |
|---|---|
| Which modules exist, their names, versions and hashes | the DFX manifest; a module not in it cannot be named |
| Title, payload format and parameter schema | the table in `sw/service/profiles.c`, keyed by module ID |

Adding a module's parameters to the UI means adding one entry to that table.
Each parameter names the extension register it maps to, or none when the
module's own code in the service turns its values into registers, as
`fm.c` does.  A parameter has a type (integer, number, boolean, enum),
and may be required (no default) or live (written while running).

## Build and test

| Command | Result |
|---|---|
| `make svc-host` | `build/svc/host/plutosky-service`, with sanitizers |
| `make svc-test` | runs the contract test against it; see [`verification.md`](verification.md) |
| `make svc` | `build/svc/target/plutosky-service`, cross-built for the board |
| `make deploy` | copies it to the board with the UI bundle and the DFX files and starts it |
| `make svc-mock` | runs the host build on `SVC_PORT`, serving the UI bundle: the offline development backend |
| `make svc-board-test` | runs the contract test against the board |

CivetWeb and cJSON are pinned submodules, compiled into the binary; see
[`build.md`](build.md).  The service's build ID is the repository revision at
build time.

## Start at boot

The root filesystem (`sw/rootfs/`, see [`boot-chain.md`](boot-chain.md)) holds
the service in `/opt/plutosky/bin` and the UI in `/opt/plutosky/ui`.  Its start
script `S60plutosky`:

| Step | Action |
|---|---|
| 1 | wait up to 5 s for the SD card, mount it read-only |
| 2 | copy `dfx-manifest.json`, every `*.bit.bin` and `*.dtbo`, and the bundle's `manifest.json` into `/opt/plutosky`, then unmount the card |
| 3 | start the service with `--default-profile`, `--resume-file`, `--bundle-manifest`, and `--listen` on the USB address and loopback |
| 4 | stay as its keeper: when the service ends with any status but 0, log it to syslog and start it again after 1 s, or after 10 s when it ran for less than a minute |
| 5 | meanwhile ask it for its status every 5 s over loopback; after 30 s without an answer log it and end it with `SIGKILL`, which leads to step 4 |

- Settings come from `/etc/plutosky.conf` in the root filesystem: the USB
  address, `SERVICE_PORT` (80) and `DEFAULT_PROFILE` (`null-v1`)
- The module files are RAM copies; the service checks their hashes against
  the manifest before every switch, as after a deploy
- `/etc/init.d/S60plutosky stop`, `start` and `restart` control it.  The
  service ends with status 0 only when asked to stop, and the keeper then ends
  too.  `stop` returns once the service is gone, after at most 5 s
- After a crash or a hang the service loads the module that ran before, with
  its parameters, from `/var/run/plutosky-resume.json`.  A recording in
  progress is cut; the page's sound goes on by itself
- The keeper removes that file when the service had run for less than a
  minute, in case the module is the cause: `DEFAULT_PROFILE` is loaded then.
  The time a hung service was silent does not count
- The file is in RAM and is removed when the script starts, so a reboot, a
  power cut or `restart` begins with `DEFAULT_PROFILE`
- The status request passes through the web server and the hardware thread, so
  it goes unanswered when either hangs.  A service stuck inside the kernel
  cannot be ended this way, and needs a restart of the board
- The kernel does not stop a recording whose service died: its DMA would fill
  every queued block first, and the ring would stay taken that long.  The
  restarted service switches the capture buffer off, which frees the ring
- A file missing on the card, or damaged, does not stop the start.  Without a
  usable manifest the service runs with an empty module list in `DEGRADED`, and
  `dfx.last_error` says why; the page, the radio and the spectrum still work
- `make svc-attach` records its URL in `build/svc/board-url`, so
  `make svc-board-test`, `make ui-board-test` and `make exit-test` run with
  nothing deployed
- Log: `/var/log/plutosky-service.log`, as for a deployed service

## Deployment

`make deploy` is the development path: it replaces the copy in RAM, on the
new root filesystem and on the vendor one alike.  It runs `tools/deploy-service.py` over SSH to `PLUTO_HOST`:

| Step | Action |
|---|---|
| 1 | refuse if a partial bitstream or overlay differs from its hash in the DFX manifest |
| 2 | stop the boot script's keeper, then a running service with `SIGTERM`, and wait for it to exit |
| 3 | replace `/opt/plutosky` on the board: `bin/plutosky-service`, `dfx/manifest.json` with the files it names, and `ui/` when `--ui-dir` is given, which `make deploy` always does |
| 4 | compare the hash of every installed file on the board |
| 5 | start the service, wait for its status reply, write its URL to `build/svc/board-url` |

- The service listens on the board address the SSH session reached, and on
  the board's loopback.  It does not listen on the board's other interfaces
- Port: `SVC_PORT`, default 8080.  The service started at boot is stopped
  first; it comes back at the next boot.  On the vendor ramdisk the vendor
  web server holds port 80
- `/opt/plutosky` is in RAM: a reboot brings back what the root filesystem
  holds, or nothing on the vendor ramdisk
- Log: `/var/log/plutosky-service.log` on the board
- A deployed service has no keeper: a crash or a hang stays visible
- `make deploy DEPLOY_ARGS=--stop` stops the service and does nothing else
- The firmware revision (`bundle_repo`) is `null` for a deployed service:
  only the start script passes `--bundle-manifest`
- Stop the service before `make shell-test`, `make load-rm` or
  `make exit-test EXIT_TEST_DIRECT=1`: those tools drive the shell registers
  themselves.  Plain `make exit-test` goes through the service, and
  `make board-test` stops and starts it by itself
- `make deploy` waits for the default profile to load and fails if it did
  not

## Options

```
plutosky-service --dfx-manifest <file> [--listen <address:port>]
                 [--ui-dir <dir>] [--bundle-manifest <file>]
                 [--default-profile <name>] [--resume-file <file>]
```

| Option | Meaning | Default |
|---|---|---|
| `--dfx-manifest` | DFX manifest listing the loadable modules | required |
| `--listen` | address and port to serve on | `127.0.0.1:8080` |
| `--ui-dir` | directory holding the UI bundle | none: only the API is served |
| `--bundle-manifest` | SD bundle manifest, for the firmware revision in status | none: reported as `null` |
| `--default-profile` | profile loaded and started when the service starts | `null-v1` |
| `--resume-file` | file that keeps the loaded module; when it is there at the start, that module is loaded instead | none: nothing is kept |

To try it on the build host:

```
make svc-host
build/svc/host/plutosky-service --dfx-manifest build/dfx/manifest.json
curl http://127.0.0.1:8080/api/v1/status
```
