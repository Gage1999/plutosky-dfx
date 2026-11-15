# Device service

Structure, build and options of the native service that owns the board's hardware and serves the UI.

The HTTP and WebSocket contract is in `api.md`.  Its place in the system is in
`project-definition.md`.

## Status

Phase 2, step 6: the service runs on the build host with a fake hardware
layer and on the board with the real one.  It serves status, profiles and
the UI bundle (`ui.md`), sets the radio, starts and stops the loaded
module's stream, and sends its frames and JSON events over the WebSocket.

## Layers

| Layer | Files in `sw/service/` | Role |
|---|---|---|
| Entry point | `main.c` | options, start-up order, shutdown on `SIGINT` or `SIGTERM` |
| Web | `api.c`, `ws.c` | routes under `/api/v1`, JSON replies, the common error body; the WebSocket fan-out |
| Core | `status.c`, `radio.c`, `stream.c`, `profiles.c`, `manifest.c`, `api_error.c` | builds replies, applies radio requests, runs the stream and its parameters, holds the profile table, reads the DFX manifest |
| Hardware thread | `hwthread.c` | the one thread that may call the hardware layer |
| Hardware | `hw.h`, `hw_board.c`, `hw_board_radio.c`, `hw_board_stream.c`, `hw_fake.c` | the interface to the board, its board implementation, and its fake for the build host |

Rules:

- the web and core layers compile unchanged for the board and the build host;
  only the hardware implementation differs
- nothing above `hw.h` opens a device, a sysfs file or a register
- every hardware call runs on the hardware thread.  A web handler hands it a
  job with `hwthread_call` and waits.  Jobs run one at a time in arrival
  order, so hardware access needs no further locking
- web handlers may block: CivetWeb runs each connection on its own thread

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
| `hw_stream_start` | reset the module, write its parameters, arm the DMA, open both gates; returns the frame size |
| `hw_stream_stop` | close the ingress gate, quiesce the module, close the egress gate, stop the DMA |
| `hw_stream_next_frame` | the next finished frame, if one is ready |
| `hw_read_counters` | module and static shell counters |
| `hw_read_module_extension` | one register of the loaded module's extension window |

Module loads are added by the step that needs them.

The fake (`hw_fake.c`) imitates a board booted with the static design named
in the DFX manifest and `null-v1` loaded.  Its radio imitates what the
board's driver was seen to do: the same limits, a gain range that moves with
the frequency band, a gain clamped by a frequency move, a gain write refused
outside manual mode, and a frequency read back slightly off the request.

Setting `PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ` to a bandwidth makes the fake
refuse that one value, which is how the contract test reaches the restore
path.

The fake's stream produces `null-v1` frames on a timer, with the same header
and `TEST_U64` payload the real module emits, so one test checks payloads on
both.  It skips frames when they are not collected, as the module does.

## Board hardware layer

`hw_board.c` and `hw_board_radio.c`.  Devices are found by name, never by
number or address.

| State | Source |
|---|---|
| Static shell registers and counters | UIO device `shell-ctrl` (`static-shell.md`) |
| Static build ID | UIO device `sysid`: commit, clean flag and commit time from the `axi_sysid` ROM, read once at start |
| Module registers | UIO device `rm` (`rm-interface.md`) |
| FPGA manager | `state` and `flags` under `/sys/class/fpga_manager/` |
| Radio settings and limits | the `ad9361-phy` folder under `/sys/bus/iio/devices/` |
| Kernel release | `uname` |

Start: the service checks the shell's `MAGIC` and `VERSION`, then writes
`CONTROL` = 0 if a module device exists.  That releases `RM_RESET` so the
module answers; both gates stay closed and nothing streams.
Exit: it sets `RM_RESET` again, the state the Phase 1 tools leave.

The module device exists only after a module's overlay was applied
(`boot-chain.md`).  After a boot with no load there is none, and the service
reports no module.  The service looks the device up again on each read, so a
load by `make load-rm` is picked up; that tool leaves the module in reset, so
the module shows as absent until the service restarts.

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
| Parameter change | check against the schema; stop if running; store and write the values; start again if it was running |
| Sample-rate change | `radio.c` stops the stream before the write and starts it after, reason `radio_change` |
| Egress fault | the stream is stopped with reason `fault` and `dma_errors` counts it.  Restarting is left to the client until the service has a recovery path |

Frames: between jobs the hardware thread calls `stream_poll`, every 2 ms
while a stream runs and not at all otherwise.  Each finished frame is
checked (`magic`, header size, payload length), given the WebSocket header
from `api.md`, and handed to `ws.c` without its padding.  A frame that fails
the check is dropped and counted in `dma_errors`.

Parameters are held by the service, because a module reset returns the
registers to their defaults.  They are read from the module once, then
written back at every start.

Board specifics, in `hw_board_stream.c`:

- Frame memory: the egress DMA device's second region, 1 MiB, used as 16
  slots of 64 KiB.  The DMA's destination is the region's physical address
  from sysfs plus the slot offset
- Two transfers are kept queued in the DMA, so the module is not held up
  while a finished frame waits to be read.  Completion is read from
  `TRANSFER_DONE` by transfer ID.  The DMA interrupt is not used
- Start order: frame size, DMA, egress gate, module `RUN`, ingress gate.
  Stop order: ingress gate, `RUN` off, wait for `IDLE` while the DMA keeps
  taking frames, egress gate, DMA.  Both follow `static-shell.md`
- A module that is not idle 1 s after `RUN` is cleared is put into reset,
  which closes both gates; `recoverable_errors` counts it (DFX-03)
- Both receive channels are enabled

## WebSocket fan-out

`ws.c`.  The hardware thread never writes to a socket.

| Part | Design |
|---|---|
| Frame buffers | a fixed pool of 64, each large enough for the largest frame; allocated once, about 4 MB |
| Per client | a queue of at most 32 frames and 16 events, and a sender thread that does the blocking socket writes |
| Publishing a frame | under one lock, for each client: skip if its next 50 ms slot has not come, drop and count if its queue is full, otherwise queue a reference.  Slots are paced from a schedule, not from the last frame's arrival, so a module producing exactly 20 frames per second has all of them forwarded despite timing jitter |
| Events | copied to each client's queue; a client with no room for one is marked failed and closed |
| Late joiner | the latest `epoch` event is kept and queued after `hello` |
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
- The gain range depends on the frequency band.  After a frequency move the
  limits are read again and a manual gain is fitted to them; see `api.md`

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

## Profiles

A profile is a loadable module as the API presents it.

| Part | Source |
|---|---|
| Which modules exist, their names, versions and hashes | the DFX manifest; a module not in it cannot be named |
| Title, payload format and parameter schema | the table in `sw/service/profiles.c`, keyed by module ID |

Adding a module's parameters to the UI means adding one entry to that table.
Each parameter names the extension register it maps to.

## Build and test

| Command | Result |
|---|---|
| `make svc-host` | `build/svc/host/plutosky-service`, with sanitizers |
| `make svc-test` | runs the contract test against it; see `verification.md` |
| `make svc` | `build/svc/target/plutosky-service`, cross-built for the board |
| `make deploy` | copies it to the board with the UI bundle and the DFX files and starts it |
| `make svc-mock` | runs the host build on `SVC_PORT`, serving the UI bundle: the offline development backend |
| `make svc-board-test` | runs the contract test against the board |

CivetWeb and cJSON are pinned submodules, compiled into the binary;
see `build.md`.  The service's build ID is the repository revision at build
time.

## Deployment

`make deploy` runs `tools/deploy-service.py` over SSH to `PLUTO_HOST`:

| Step | Action |
|---|---|
| 1 | refuse if a partial bitstream or overlay differs from its hash in the DFX manifest |
| 2 | stop a running service with `SIGTERM` and wait for it to exit |
| 3 | replace `/opt/plutosky` on the board: `bin/plutosky-service`, `dfx/manifest.json` with the files it names, and `ui/` when `--ui-dir` is given, which `make deploy` always does |
| 4 | compare the hash of every installed file on the board |
| 5 | start the service, wait for its status reply, write its URL to `build/svc/board-url` |

- The service listens on the board address the SSH session reached, and on
  the board's loopback.  It does not listen on the board's other interfaces
- Port: `SVC_PORT`, default 8080.  The vendor web server holds port 80 on
  the stock ramdisk
- `/opt/plutosky` is in RAM: a reboot removes it, and `make deploy` puts it
  back
- Log: `/var/log/plutosky-service.log` on the board
- `make deploy DEPLOY_ARGS=--stop` stops the service and does nothing else
- The firmware revision (`bundle_repo`) is `null`: the SD card is not
  mounted on the stock ramdisk, so the bundle manifest is not readable
- Stop the service before `make shell-test` or `make exit-test`: those tools
  drive the shell registers themselves

## Options

```
plutosky-service --dfx-manifest <file> [--listen <address:port>]
                 [--ui-dir <dir>] [--bundle-manifest <file>]
```

| Option | Meaning | Default |
|---|---|---|
| `--dfx-manifest` | DFX manifest listing the loadable modules | required |
| `--listen` | address and port to serve on | `127.0.0.1:8080` |
| `--ui-dir` | directory holding the UI bundle | none: only the API is served |
| `--bundle-manifest` | SD bundle manifest, for the firmware revision in status | none: reported as `null` |

To try it on the build host:

```
make svc-host
build/svc/host/plutosky-service --dfx-manifest build/dfx/manifest.json
curl http://127.0.0.1:8080/api/v1/status
```
