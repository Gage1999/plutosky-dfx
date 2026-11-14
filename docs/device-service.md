# Device service

Structure, build and options of the native service that owns the board's hardware and serves the UI.

The HTTP and WebSocket contract is in `api.md`.  Its place in the system is in
`project-definition.md`.

## Status

Phase 2, step 2: a skeleton that runs on the build host only.  It serves
status, profiles and static files from a fake hardware layer.  The board
implementation of the hardware layer does not exist yet.

## Layers

| Layer | Files in `sw/service/` | Role |
|---|---|---|
| Entry point | `main.c` | options, start-up order, shutdown on `SIGINT` or `SIGTERM` |
| Web | `api.c` | routes under `/api/v1` and `/ws`, JSON replies, the common error body |
| Core | `status.c`, `profiles.c`, `manifest.c` | builds replies, holds the profile table, reads the DFX manifest |
| Hardware thread | `hwthread.c` | the one thread that may call the hardware layer |
| Hardware | `hw.h`, `hw_fake.c` | the interface to the board, and its fake for the build host |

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
| `hw_read_module_id` | loaded module's ID, version, ABI version and frame size |
| `hw_read_fpga_manager` | FPGA manager state and flags |
| `hw_read_radio`, `hw_read_radio_limits` | current radio settings, and the driver's limits and choices |
| `hw_read_counters` | module and static shell counters |
| `hw_read_module_extension` | one register of the loaded module's extension window |

Write calls (radio, gates, DMA, module load) are added by the steps that need
them.

The fake (`hw_fake.c`) imitates a board booted with the static design named
in the DFX manifest and `null-v1` loaded.  Its radio limits mirror what the
board's driver reports.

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

CivetWeb and cJSON are fetched at pinned hashes and compiled into the binary;
see `build.md`.  The service's build ID is the repository revision at build
time.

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
