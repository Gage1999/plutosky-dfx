# Device service

Structure, build and options of the native service that owns the board's hardware and serves the UI.

The HTTP and WebSocket contract is in `api.md`.  Its place in the system is in
`project-definition.md`.

## Status

Phase 2, step 3: the service runs on the build host with a fake hardware
layer and on the board with the real one.  It serves status, profiles and
static files.  It reads hardware state and changes none of it, except for
releasing the module's reset as described under "Board hardware layer".

## Layers

| Layer | Files in `sw/service/` | Role |
|---|---|---|
| Entry point | `main.c` | options, start-up order, shutdown on `SIGINT` or `SIGTERM` |
| Web | `api.c` | routes under `/api/v1` and `/ws`, JSON replies, the common error body |
| Core | `status.c`, `profiles.c`, `manifest.c` | builds replies, holds the profile table, reads the DFX manifest |
| Hardware thread | `hwthread.c` | the one thread that may call the hardware layer |
| Hardware | `hw.h`, `hw_board.c`, `hw_board_radio.c`, `hw_fake.c` | the interface to the board, its board implementation, and its fake for the build host |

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
| `hw_read_counters` | module and static shell counters |
| `hw_read_module_extension` | one register of the loaded module's extension window |

Write calls (radio, gates, DMA, module load) are added by the steps that need
them.

The fake (`hw_fake.c`) imitates a board booted with the static design named
in the DFX manifest and `null-v1` loaded.  Its radio limits mirror what the
board's driver reports.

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
| `make deploy` | copies it to the board with the DFX files and starts it |
| `make svc-board-test` | runs the contract test against the board |

CivetWeb and cJSON are fetched at pinned hashes and compiled into the binary;
see `build.md`.  The service's build ID is the repository revision at build
time.

## Deployment

`make deploy` runs `tools/deploy-service.py` over SSH to `PLUTO_HOST`:

| Step | Action |
|---|---|
| 1 | refuse if a partial bitstream or overlay differs from its hash in the DFX manifest |
| 2 | stop a running service with `SIGTERM` and wait for it to exit |
| 3 | replace `/opt/plutosky` on the board: `bin/plutosky-service`, `dfx/manifest.json` with the files it names, and `ui/` when `--ui-dir` is given |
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
