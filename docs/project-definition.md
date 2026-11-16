# PlutoSky DFX Web SDR: project definition

Goal, scope, architecture outline and phased plan for a browser-controlled SDR
appliance on the PlutoSky Zynq-7020 board that swaps FPGA processing modules at
runtime.

## Purpose

Build a self-contained web SDR served by a PlutoSky (Fishball) Zynq-7020 board.
A nearby laptop connects over the board's USB RNDIS network link and uses
a browser to configure the AD9363, select a signal-processing personality, and
view live results.

The project has two equally important outcomes:

1. a useful, incremental SDR application
2. hands-on practice with Zynq-7000 Dynamic Function eXchange (DFX): swap one
   FPGA processing module while Linux, the web server and the radio-control
   service keep running

It is not a goal to recreate a desktop SDR application on the board.  The target
is a reliable embedded appliance with a small set of solid built-in modes that
can grow over time.

## Constraints and assumptions

| Area | Decision or constraint |
|---|---|
| Board | PlutoSky (Fishball) with `xc7z020clg400-2` and AD9363, 1 GB DDR3.  Part identification evidence is in `hardware-design.md` |
| RF range | AD9363 guarantees 325 MHz to 3.8 GHz and 20 MHz channel bandwidth; settings outside that are allowed but flagged as unguaranteed |
| Platform baseline | Locally built PL design, Linux 6.1 ADI kernel with DFX support, locally edited device tree, root filesystem built from ADI Buildroot.  Vendor FSBL and U-Boot.  See `boot-chain.md` |
| Network UX, deployed | The board serves the application; the laptop (Ubuntu Linux primarily) needs only a modern browser, over the USB RNDIS link only |
| Network UX, development | The board stays attached to a build host; a remote laptop reaches the application through that host.  See `concept-of-operations.md` |
| DFX scope | Reconfigure PL only.  The PS, Linux, networking, web service, AD9363 control and static FPGA shell stay alive |
| Trust boundary | Single-user appliance on a point-to-point USB link, so the API has no authentication and is never bridged onto another network.  In development the only remote path is SSH to the build host over an authenticated private VPN, with the UI reached through an SSH port forward; the board is never placed on the LAN or the VPN directly |
| Baseline hygiene | No dependence on third-party PL additions (Maia SDR, UARTLite, expansion-header SPI).  Earlier custom firmware showed bitstream and device tree mismatches around them |

## Version 1 scope

Receive-only operation with one active DFX personality:

- set center frequency, sample rate, RF bandwidth, gain mode and gain, and
  antenna port through the AD9363 IIO interface
- choose Spectrum, Narrowband FM or IQ recorder from the browser
- view a live spectrum and waterfall in Spectrum mode
- view demodulated audio level and optionally play low-rate audio in NBFM mode
- start and stop bounded IQ captures and download them with metadata in
  Recorder mode
- display the loaded personality, its version and hash, FPGA manager state,
  capture counters, overruns and recoverable errors

Out of scope for version 1: transmit, full duplex, arbitrary protocol decoding,
multiple users, internet access and desktop SDR plug-in compatibility.

## Architecture outline

![PlutoSky DFX architecture](img/architecture.svg)

The AD9363 interface, ADI ADC core, clocks and resets, AXI interconnect,
interrupt controller, DMA engines, memory interfaces and a small stream gate
stay in the static design.  Only the algorithm between the two stream gates
lives in the single reconfigurable partition (RP).  This confines the
highest-risk work to a small interface and keeps a bad reconfigurable module
(RM) from disturbing the known-good radio plumbing.

Every RM implements the same contract:

| Interface | Contract |
|---|---|
| Input | AXI4-Stream complex samples from the static capture path.  I/Q width, signedness, channel order, `tvalid`/`tready` and `tlast` policy are defined and versioned |
| Output | AXI4-Stream frames to the static output DMA, with a compact header or metadata channel carrying mode, sequence, timestamp, rate and payload shape |
| Control | One fixed AXI4-Lite register map for identity, capability flags, reset and idle, configuration, counters and interrupt status.  Mode-specific controls sit in a versioned extension window |
| Clock and reset | Static clocks and reset enter the RP through declared partition pins.  No RM creates a clock or changes static timing constraints |
| Safe state | On reset or quiesce: stop accepting frames, drain or abort output deterministically, assert `idle`, keep all outputs validly driven |

One RP for the first project.  Several independent RPs multiply floorplanning,
timing, interface and rollback complexity without improving the first user
experience.

## Initial personalities

| Personality | FPGA work | Browser result | Why it is a good DFX step |
|---|---|---|---|
| `null-v1` | counters and test pattern only | health and transport test | Mandatory recovery and diagnostic module; proves DFX independently of RF DSP |
| `spectrum-v1` | window, FFT, magnitude and log scaling, frame decimation | spectrum and waterfall rows | First useful mode; bounded output rate, no audio latency requirement |
| `iq-record-v1` | selectable decimation, framing, pass-through | bounded IQ file download | Validates data integrity and throughput with little algorithm risk |
| `nbfm-v1` | channel filter and decimator, FM discriminator, audio decimator | audio frames and level | Exercises a continuous real-time stream and parameter updates |

Start with `null-v1`, then `spectrum-v1`.  Do not begin with NBFM: it combines
DFX, filter design, audio timing, browser playback and RF debugging in one
failure surface.

## Runtime DFX transaction

The API service, not browser JavaScript, owns partial bitstream loading.  A
mode switch gates the streams, quiesces and unloads the old module, loads an
allow-listed partial image over PCAP, verifies identity and self-test, then
reopens the streams.  Any failure rolls back to `null-v1` or the prior module.
The full sequence and state machine are in `concept-of-operations.md`
(scenario S3).

## Web application and device service

A small native service in C is the single hardware authority.  It serves the
bundled UI, sets the AD9363 through the kernel's IIO sysfs files, talks to
`/dev` interfaces, owns DMA buffers and capture files, runs the DFX
transaction and streams already-decimated results.

The UI is a static bundle with no server-side rendering, so the same files work
in the deployed, development and offline development setups described in
`concept-of-operations.md`.  A mock backend implements the same endpoints with
synthetic data and doubles as an API contract test.

| Endpoint | Meaning |
|---|---|
| `GET /api/v1/status` | firmware and build IDs, loaded RM, DFX state, radio state, counters, capabilities |
| `GET /api/v1/profiles` | supported personalities and parameter schemas |
| `PUT /api/v1/radio` | validate and apply AD9363 receive settings |
| `POST /api/v1/mode` | request a personality change; returns transition ID and state |
| `PUT /api/v1/mode/parameters` | validate and apply parameters for the active RM |
| `PUT /api/v1/stream` | stop or restart the active RM's stream without a reload |
| `POST /api/v1/captures`, `DELETE /api/v1/captures/{id}` | start or stop a bounded recording |
| `GET /api/v1/captures/{id}` | download IQ plus JSON metadata |
| `GET /ws` | binary result frames plus JSON status and events |

JSON on the control plane, binary WebSocket payloads for sample-derived data.
The browser receives FFT rows, audio or bounded IQ captures, never raw
AD936x-rate samples, which protects DDR, the ARM CPU and network bandwidth.
The service validates RF settings, RM parameters, capture limits and profile
names; the browser never supplies a filesystem path to a partial bitstream.

## Device service build and deployment

- cross-compiled on the build host with the pinned Linaro GCC 7.3 toolchain,
  which matches the vendor ramdisk's C library
- the kernel uses Arm GCC 13.3 instead (see `build.md`); the service
  follows the root filesystem's toolchain, not the kernel's
- deployed with a script over SSH, which also installs the UI bundle so the
  board-served path is exercised through the build host

The development topology, links and browser access are in
`concept-of-operations.md`.

## Artifact traceability

Every runtime artifact traces to one Vivado implementation.  A build emits a
manifest pairing board and part, static design build ID, static full bitstream
hash, RM ID and version, partial bitstream hash, overlay hash and ABI version.
The static shell reports its build ID through `axi_sysid`.  The service loads
only a bundle whose static build ID matches the booted static shell, which
prevents the bitstream and device tree mismatch class already seen on this
board.  `make bundle` already writes a first manifest for the static
image (see `build.md`).

## Phased plan

| Phase | Deliverable | Exit criterion | Status |
|---|---|---|---|
| Pre-1. DFX kernel | Linux 6.1 with FPGA manager, ConfigFS overlays, bridge, PR decoupler, FPGA region | Boots with radio, SD and USB network working; overlay and region interfaces present | Done 2026-07-29 |
| 0. Owned baseline | Locally built PL design in `BOOT.bin`, matching device tree, reproducible build | Radio probes, PRBS bit exact, DDS loopback tone through DMA; ten cold boots | Done 2026-10-04 |
| 1. Static shell | Radio path plus stream gates, `axi_sysid` build ID register, fixed RM ABI, `null-v1` | `null-v1` partial load leaves SSH, network and IIO alive; counters and DMA test pass | Done 2026-11-14: `make exit-test` |
| 2. Control plane | Service, API, static browser page, radio controls, status telemetry, mock backend, deploy script | Laptop configures RX and receives live status both through the build host and directly over USB RNDIS | In progress: the service starts at boot from the source-built root filesystem and `make phase2-test` passes (2026-11-15); the laptop run, through the build host and directly over USB, remains |
| 3. First DFX UI | `spectrum-v1`, partial image and overlay manifest, waterfall | Switch null and spectrum 100 times with no kernel fault or DMA hang | Exit criterion met 2026-11-16: `make phase3-test`, 100 of 100 switches |
| 4. Streaming modes | `nbfm-v1`, `iq-record-v1`, bounded storage and downloads | Long-duration tests meet chosen drop and latency limits; clean recovery from a failed switch | Not started |
| 5. Hardening | Rollback, compatibility gate, RF safety defaults, regression suite | Power-cycle, invalid-artifact and interrupted-client tests fail safely and recover | Not started |

## Measurements

Record per phase, with a baseline before any optimization:

- RF configuration and actual IIO sample rate and bandwidth
- FPGA utilization, timing slack, RP Pblock utilization, partial bitstream size
  and load time
- input samples, output frames, dropped frames, DMA errors, switch failures
- browser frame rate, waterfall latency, audio underruns, CPU and memory use
- capture duration and size, free storage, file checksum
- static, RM and overlay manifest hashes and kernel build identifier

Acceptance targets are set after the first stable data path is measured, not
before.

## Risks

| Risk | Mitigation |
|---|---|
| Static and RM incompatibility | Fixed ABI, DFX checkpoints, floorplanning, manifest compatibility check, `null-v1` rollback module |
| AXI or DMA access during reconfiguration | Static stream gates, explicit quiesce sequence, the service alone owns transitions |
| PS hang from an unanswered AXI access | The Zynq PS-PL interface has no bus timeout; always unbind PL drivers before reprogramming (see `hardware-design.md`) |
| 7020 resource and timing pressure | One small RP, streaming fixed-point DSP, output decimation, utilization budgets before adding modes |
| Speed grade unverified | Timing closes with 0.29 ns margin on the `-2` assumption; see `hardware-design.md` open items |
| Browser or network overload | Send derived frames, bound recordings, backpressure and drop counters |
| Regulatory or RF harm | RX-only default, conservative gain and bandwidth controls, no transmit in version 1 |
| Bitstream and device tree mismatch | Build bitstream, overlay, manifest and software together; reject unmatched artifacts at runtime |
| RAM root filesystem loses the deployed service on every reboot | Scripted redeploy over SSH at first; a root filesystem built from source that packages the service before Phase 2 exits |
| Development path differs from the deployed path | Same UI bundle and API in both setups; the Phase 2 exit criterion also requires a direct laptop-to-board run |

## References

- AMD, Vivado Dynamic Function eXchange User Guide (UG909)
- AMD, Zynq PL programming with FPGA Manager, Xilinx wiki
- ADI HDL and Linux repositories, pinned under `third_party/`
