# PlutoSky DFX requirements

Numbered, verifiable requirements for the PlutoSky DFX web SDR, derived from
the project definition and the concept of operations, with phase, verification
method, status and traceability.

Sources: [`project-definition.md`](project-definition.md) (goal, scope,
architecture), [`concept-of-operations.md`](concept-of-operations.md) (users,
states, scenarios S1 to S10), [`hardware-design.md`](hardware-design.md) and
[`boot-chain.md`](boot-chain.md) (hardware facts and safety rules).  Where this
document and a source disagree, fix the source or this document in the same
commit.

## Conventions

| Term | Meaning |
|---|---|
| shall | mandatory for the phase listed |
| should | goal; a shortfall is recorded, not a failure |
| Phase | the phase whose exit depends on the requirement: Pre-1, 0 to 5, as in the phased plan in [`project-definition.md`](project-definition.md) |
| Status | `met` (verified, evidence in the last column or [`bring-up-log.md`](bring-up-log.md)), `open` (not yet verified), `TBD` (value not yet chosen) |

Verification methods:

| Code | Method | Example |
|---|---|---|
| T | Test | run a check with a pass condition, on the board or in the build |
| D | Demonstration | operate the system through a scenario and observe the outcome |
| I | Inspection | read source, config, manifest or a log |
| A | Analysis | compute from reports, measurements or design data |

IDs are stable: a removed requirement keeps its number, marked `deleted`.
New requirements take the next free number in their group.

## Scope

Version 1 is receive only and single user, with an always-on spectrum in the
static design and one decoder at a time in the reconfigurable partition.

Out of scope for version 1:

- transmit and full duplex
- arbitrary protocol decoding
- multiple simultaneous users
- internet access, or any network other than the point-to-point USB link
- desktop SDR plug-in compatibility
- laptop platforms other than Ubuntu Linux (Windows is not planned)
- reconfiguring the PS, or more than one reconfigurable partition

## Status

Updated 2026-12-31.  The state of each requirement is in the tables below.

| Phase | Status |
|---|---|
| Pre-1. DFX kernel | Done 2026-07-29 |
| 0. Owned baseline | Done 2026-10-04 |
| 1. Static shell | Done 2026-11-14: `make exit-test` |
| 2. Control plane | Done 2026-12-31: the service starts at boot from the source-built root filesystem and `make phase2-test` passes (2026-11-15); a laptop used the page through the build host and directly over USB ("Laptop run" in [`measurements.md`](measurements.md#laptop-run)) |
| 3. First DFX UI | Exit criterion met 2026-11-16: `make phase3-test`, 100 of 100 switches |
| 4. Streaming modes | Exit criterion met for the 1 hour runs, 2026-12-04: every acceptance limit met for FM with the spectrum and for the recorder (`make long-run`, `make recorder-long-run`), and failed switches roll back on the board (`make failed-switch-test`).  8 hours of each met them too: FM with the spectrum 2026-12-31, the recorder 2027-01-01 |
| 5. Hardening | Done 2027-01-01: power cuts, damaged modules and lost clients fail safely and recover (OPS-07, DFX-09) |

| Scenario | Phase | Status |
|---|---|---|
| S1 power up and connect | 0 | works, with a laptop directly on the board's USB cable or through the build host: the service and UI start at boot |
| S2 configure the radio | 2 | works: API and UI |
| S3 switch decoder | 1 | works: 100 of 100 switches between `null-v1` and `spectrum-v1` through the API; the page offers "No decoder" and "FM broadcast" |
| S4 watch the spectrum | 4 | works: the static spectrum on the page |
| S5 listen to FM | 4 | works, with a laptop directly on the board's USB cable or through the build host: `fm-v1` plays in the page with its meters and presets, 8 hours with no underrun on the build host and 30 minutes on a laptop |
| S6 record IQ | 4 | works through the build host: the recorder card saves the raw IQ and its metadata as it arrives, at every rate to 61.44 MSPS ([`recorder.md`](recorder.md)).  Saving one on a laptop is not tried yet |
| S7 failed switch recovery | 5 | rollback and the failure message work, tested with injected faults on the build host, and on the board with a partial image that fails its hash, a refused overlay, a partial image for another device and one with a wrong checksum (`make failed-switch-test`) |
| S8 recover a hung board | Pre-1 | works |
| S9 develop and deploy a change | 2 | works: `make deploy`, `make ui-dev` |
| S10 update or roll back boot files | 0 | works: `make release`, `make flash` |

## Platform and boot (PLT)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| PLT-01 | The system shall run on the PlutoSky (Fishball) board with an `xc7z020clg400-2`, an AD9363 and 1 GB DDR3 | 0 | I | met: part evidence in [`hardware-design.md`](hardware-design.md) |
| PLT-02 | The kernel shall be ADI Linux 6.1 built with FPGA manager, FPGA region, FPGA bridge, PR decoupler, runtime DT overlay and ConfigFS overlay support | Pre-1 | I, T | met 2026-07-29 |
| PLT-03 | The board shall boot unattended from its SD card into Linux with the AD9363, SD storage and USB RNDIS network working | Pre-1 | T | met 2026-07-29 |
| PLT-04 | The board shall complete ten consecutive cold boots, each passing on-board checks 1 to 3 in [`verification.md`](verification.md#on-board-checks-weakest-to-strongest) | 0 | T | met 2026-10-13 on the GCC 13.3 kernel with the USB PHY reset; first met 2026-10-04 |
| PLT-05 | The FSBL shall load the static design with `null-v1` in the reconfigurable partition from `BOOT.bin` on every reset | 1 | T | met 2026-11-14: after a warm reboot with no overlay applied, `make shell-test` passes on the `BOOT.bin` design.  A cold boot of this build has not been run |
| PLT-06 | A power cycle shall return the board to BOOTING with the boot design restored and no repair step | 0 | T | met: PL configuration is volatile |
| PLT-07 | No part of the system shall write the QSPI flash | 0 | I | met |
| PLT-08 | The PL baseline shall not depend on third-party PL additions (Maia SDR, UARTLite, expansion-header SPI) | 0 | I | met |
| PLT-09 | The root filesystem shall package the device service and UI bundle so they survive a reboot without redeployment | 2 | T | met 2026-11-15: after a power cycle and after warm reboots the service and UI run from the ramdisk; `make phase2-test` passes with nothing deployed |

## Build and artifact traceability (BLD)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| BLD-01 | Every artifact on the SD card shall be built from this repository, pinned submodules and hash-checked vendor binaries | 0 | I | met: [`build.md`](build.md) |
| BLD-02 | The fetch step shall reject any download whose SHA-256 does not match `third_party/downloads.lock` | 0 | T | met: `make fetch` |
| BLD-03 | Rebuilding the same inputs from the same checkout path shall produce byte-identical `BOOT.bin`, device tree, `uEnv.txt` and kernel image | 0 | T | met: [`build.md`](build.md), Reproducibility |
| BLD-04 | `make bundle` shall write a manifest with the SHA-256 of every bundle file and the bitstream, plus the repository and submodule revisions | 0 | I | met |
| BLD-05 | The build shall write a manifest pairing board and part, static build ID, static full bitstream hash, RM ID and version, partial bitstream hash, overlay hash and RM ABI version | 1 | I | met 2026-11-13: `build/dfx/manifest.json` |
| BLD-06 | The build shall fail if the packaged `BOOT.bin` header does not carry the expected `fsbl_length` | 0 | T | met: `tools/make-boot.sh` |
| BLD-07 | The pristine vendor device tree decompilation shall recompile to the vendor DTB byte for byte | 0 | T | met: `make check-dts` |
| BLD-08 | The committed kernel defconfig shall be stable under `olddefconfig` plus `savedefconfig` | 0 | T | met: `make check-defconfig` |
| BLD-09 | A bitstream shall be deployed only if implementation reports no errors and all timing constraints met | 0 | T, A | met: WNS +0.404 ns at release `1ed4d8d` |
| BLD-10 | Machine-specific paths and hosts shall come from `.env`, which is not committed | 0 | I | met |
| BLD-11 | The device service shall be cross-compiled with the toolchain matching the root filesystem's C library, independent of the kernel toolchain | 2 | I | met 2026-11-15: `make svc` and the Buildroot build both use Linaro GCC 7.3 (glibc 2.25); the kernel is built with Arm GCC 13.3 |

## Static shell (STA)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| STA-01 | The static design shall contain the AD9363 interface, ADI ADC core, clocks and resets, AXI interconnect, interrupt controller, DMA engines, memory interfaces and the stream gates | 1 | I | met 2026-11-12: block design in `hw/plutosky/`, cells listed in [`static-shell.md`](static-shell.md); `make smoke` and `make shell-test` pass |
| STA-02 | The design shall have exactly one reconfigurable partition, located between an ingress and an egress stream gate | 1 | I | met 2026-11-12: one `HD.RECONFIGURABLE` cell in `hw/dfx/static_impl.tcl`, between `ingress_gate` and `egress_gate`; `pr_verify` in [`verification.md`](verification.md) |
| STA-03 | Software shall be able to close each stream gate, isolating the RP from the static capture and output paths | 1 | T | met 2026-11-12: `make shell-test` opens and closes both gates on the board; isolation with random RM outputs in `shell_tb` |
| STA-04 | The static shell shall report its build ID through an `axi_sysid` register readable from Linux | 1 | T | met 2026-11-13: `tools/load-rm.py` reads the commit and clean flag from `axi_sysid` and compares them with the manifest |
| STA-05 | PS7 configuration values (DDR delays, MIO, bank voltages, IRQ mode) shall come from the vendor hand-off for this board, not from ADI's pluto project | 0 | I | met |
| STA-06 | `FCLK_CLK1` shall be 200 MHz, as the `IDELAYCTRL` reference | 0 | I | met |
| STA-07 | The AD9363 control GPIO EMIO assignment shall match the contract in [`hardware-design.md`](hardware-design.md), and the device tree shall name the same lines | 0 | I, T | met 2026-09-07 |
| STA-08 | Every enabled device tree node at a PL address shall correspond to a peripheral in the booted design | 0 | I, T | met 2026-09-07 |
| STA-09 | A utilization budget for the RP Pblock shall be set before a second processing personality is added | 3 | A | met 2026-11-16: an RM may use at most 70 % of the partition's LUTs, block RAM and DSP blocks, see "Limits".  `spectrum-v1` uses 15.7 %, 38.8 % and 16.7 % |
| STA-10 | The static design shall hold an always-on spectrum in a second fixed slot, with its own shell, stream gates and output DMA, fed with RX1 beside the partition | 4 | T | met 2026-11-20, static build `f2c0d908`: `spectrum_static_tb` in `make sim`; on the board the service proves it at start (module 3, the static design's build ID, self-test) and `make spectrum-test` reads the loopback tone from it at all five FFT sizes |

## Reconfigurable module contract (RM)

Every reconfigurable module (RM) shall satisfy all of these.

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| RM-01 | Input shall be AXI4-Stream complex samples from the static capture path, with I/Q width, signedness, channel order, `tvalid`/`tready` and `tlast` policy defined and versioned | 1 | I | met 2026-11-12: ABI 1.0 in [`rm-interface.md`](rm-interface.md) |
| RM-02 | Output shall be AXI4-Stream frames to the static output DMA, with a header or metadata channel carrying mode, sequence, timestamp, rate and payload shape | 1 | I | met 2026-11-12: ABI 1.0 in [`rm-interface.md`](rm-interface.md); header fields checked by `make shell-test` |
| RM-03 | Control shall be one fixed AXI4-Lite register map for identity, capability flags, reset and idle, configuration, counters and interrupt status; mode-specific controls shall sit in a versioned extension window | 1 | I, T | met 2026-11-12: ABI 1.0 in [`rm-interface.md`](rm-interface.md); `null_v1_tb` and the `identity` step of `make shell-test` |
| RM-04 | The identity registers shall report module ID and ABI version | 1 | T | met 2026-11-13: `make load-rm` compares both with the manifest |
| RM-05 | Clocks and resets shall enter the RP only through declared partition pins; no RM shall create a clock or change static timing constraints | 1 | I | met for `null-v1` 2026-11-12: its only clock and reset are the `rm_clk` and `rm_resetn` ports, and it has no clock primitive or constraint; `pr_verify` shows static unchanged |
| RM-06 | On reset or quiesce an RM shall stop accepting input, drain or abort output deterministically, assert `idle`, and keep all outputs validly driven | 1 | T | met for `null-v1` 2026-11-12: `null_v1_tb` quiesce and reset checks; `IDLE` reached in the stop order of `make shell-test` |
| RM-07 | An RM shall support a short self-test with a known pattern that the service can run after load | 1 | T | met for `null-v1` 2026-11-12: `null_v1_tb`; signature checked on the board by `make shell-test` |

## DFX transaction (DFX)

Scenario S3 in [`concept-of-operations.md`](concept-of-operations.md).

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| DFX-01 | Only the device service shall load partial bitstreams; browser code shall have no path to do so | 1 | I | met 2026-11-15: the API takes a profile name and the service makes the load; the browser has no other path.  `tools/load-rm.py` remains a development tool, run over SSH with the service stopped |
| DFX-02 | The service shall reject a mode request while another transition is active.  A running recording does not block a switch: IQ-07 | 2 | T | met 2026-11-15: a second mode request during a switch is refused with 409 `busy` (contract test, board) |
| DFX-03 | A switch shall close the ingress gate and request RM quiesce with an explicit timeout (1 s) | 1 | T | met 2026-11-15: the service closes the ingress gate and waits up to 1 s for the module to go idle (`sw/service/hw_board_stream.c`).  A module that does not go idle is tested on the build host only |
| DFX-04 | A switch shall stop the affected DMA stream and remove the old RM's overlay and driver before programming the new partial bitstream | 1 | T | met 2026-11-15: the service stops the stream and the DMA, then removes the old overlay before the load; the stage order is checked over the WebSocket on the board |
| DFX-05 | The service shall load only allow-listed partial images, through the Linux FPGA manager over PCAP | 1 | I, T | met 2026-11-15: the service loads only profiles in its manifest, through the FPGA manager; an unknown profile and a path as a name are refused (contract test, board) |
| DFX-06 | The service shall load a bundle only if its static build ID equals the ID reported by the booted shell's `axi_sysid` | 1 | T | met 2026-11-15: the service compares the manifest's static build ID with `axi_sysid` before every load.  The refusal is tested on the build host only |
| DFX-07 | Before programming, the service shall check the partial image and overlay hashes against the manifest and refuse a mismatch with the PL unchanged | 1 | T | met 2026-11-15: both hashes are checked before the load; a damaged partial bitstream is refused on the board with the state unchanged (`make exit-test`).  A damaged overlay file has not been tested |
| DFX-08 | A completed switch shall apply user settings, re-arm DMA, open the ingress gate and publish a new stream epoch; the previous stream shall be marked discontinuous | 2 | T | met 2026-11-15: contract test on the board: the old stream ends with reason `switch`, the request's parameters are applied, a new epoch follows |
| DFX-09 | On any failure the service shall gate the stream, report the failing stage and a kernel log reference, and load `null-v1` or the prior known-good module | 5 | T | met 2027-01-01: a refused overlay rolls back to the prior module from `null-v1`, `spectrum-v1`, `fm-v1` and during a recording on the board, 2026-12-04 (`make failed-switch-test`); so does a partial bitstream for another device, which the kernel reports as loaded and the identity check refuses, and one that fails the FPGA's checksum, from `null-v1`, `fm-v1` and during a recording, 2027-01-01 ([`measurements.md`](measurements.md#failed-switch-measurements)) |
| DFX-10 | DMA shall never run against an unknown PL configuration | 1 | T, I | met 2026-11-15: the stream is stopped before a load and restarts only after the identity check and self-test.  That the stream cannot start in `DEGRADED` is tested on the build host only |
| DFX-11 | Linux, networking, the web service, AD9363 control and the static shell shall stay operational through a switch | 1 | T | met 2026-11-15: `make exit-test` through the service: no ping lost in any switch, status answered during the switch, smoke and contract tests pass afterwards |
| DFX-12 | Before the PL is reprogrammed, every driver bound to an address in the logic being replaced shall be unbound: every PL driver for a full load, the RM's drivers for a partial load.  The PL shall never be programmed over JTAG while Linux runs | 1 | I | met 2026-11-14: `tools/load-rm.py` removes the RM overlay, and with it the RM device, before each partial load; full loads and JTAG follow [`hardware-design.md`](hardware-design.md) |
| DFX-13 | Loading `null-v1` as a partial image shall leave SSH, the network and IIO alive, with RM counters and a DMA test passing | 1 | T | met 2026-11-14: `make exit-test`, see [`verification.md`](verification.md) |
| DFX-14 | 100 consecutive switches between `null-v1` and `spectrum-v1` shall complete with no kernel fault and no DMA hang | 3 | T | met 2026-11-16: `make phase3-test`, 100 of 100, see [`verification.md`](verification.md) |
| DFX-15 | After loading and before reopening streams, the service shall compare module ID and ABI version from the identity registers with the manifest, and pass the RM self-test | 1 | T | met 2026-11-15: stage `PROBE_AND_SELF_TEST` compares the build ID and runs the self-test before the stream reopens (contract test, board).  A mismatch and a failed self-test are tested on the build host only |

## Radio control (RAD)

Scenario S2.

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| RAD-01 | The operator shall be able to set center frequency, sample rate, RF bandwidth, gain mode and gain, and antenna port, applied through the AD9363 IIO interface | 2 | D | met 2026-11-15: all six settings are set through the API on the board (contract test); the UI form is tested for the frequency in headless Chromium |
| RAD-02 | The service shall reject an invalid radio setting with a reason, without changing the radio | 2 | T | met 2026-11-15: contract test on the board: each rejected request names its reason and leaves the radio unchanged |
| RAD-03 | Settings outside 325 MHz to 3.8 GHz, or above 20 MHz RF bandwidth, shall be accepted but flagged as unguaranteed | 2 | T | met 2026-11-15: contract test on the board |
| RAD-04 | After applying settings the service shall report the actual values read back from the device | 2 | T | met 2026-11-15: contract test on the board: the reply and the next status reply show the read-back |
| RAD-05 | Version 1 shall expose no transmit control, and the TX path shall stay disabled | 2 | I, T | met 2026-11-15: the API has no transmit setting and refuses one; the service powers down the TX oscillator and sets full attenuation at start; status reports no transmit capability (contract test, board) |
| RAD-06 | Gain and bandwidth shall start from conservative defaults after boot | 5 | I | met 2026-12-31: read after a boot of release `467f2a1`, before any request: 98 MHz, 22 MHz of bandwidth, 30.72 MSPS, automatic gain, TX oscillator off.  The device tree sets them for the whole FM band ([`boot-chain.md`](boot-chain.md#device-tree)); 22 MHz is flagged as unguaranteed (RAD-03).  Later decoders may change the choice |
| RAD-07 | Sample rates from 2.083 to 30.72 MSPS shall be supported; rates above 30.72 MSPS, up to 61.44 MSPS, shall be accepted but flagged as unguaranteed | 2 | T | met 2026-11-15: contract test on the board: the lowest rate accepted, a rate above 30.72 MSPS flagged |

## Device service and API (SVC)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| SVC-01 | A single native C service shall be the only hardware authority: IIO, `/dev` interfaces, DMA buffers, the recording buffer and DFX transactions | 2 | I | met 2026-11-15: one C service in `sw/service/`; the root filesystem ships no `iiod`.  The smoke test, shell test and `load-rm` remain development tools that reach the hardware over SSH.  No recorder yet |
| SVC-02 | The service shall serve the UI as a static bundle with no server-side rendering | 2 | I | met 2026-11-15: the service serves the files of `build/ui` as they are |
| SVC-03 | The service shall implement the `/api/v1` endpoints and `/ws` defined in [`api.md`](api.md) | 2 | T | met 2026-11-15 for status, profiles, radio, stream, mode and `/ws`, 2026-11-16 for spectrum, and 2026-12-01 for the capture endpoints (contract test, mock and board) |
| SVC-04 | The control plane shall use JSON; sample-derived data shall use binary WebSocket payloads | 2 | I | met 2026-11-15: JSON requests and events, binary WebSocket frames (contract test, board) |
| SVC-05 | The live page shall receive only derived data (spectrum rows, decoder output), never raw AD936x-rate samples; raw samples shall leave the board only in a recording the operator starts | 2 | I, T | met 2026-11-15 for `null-v1`: the only sample-derived data is the module's test frames, forwarded at no more than 20 frames/s.  Since 2026-11-16 also spectrum rows, paced apart at no more than 20 per second.  No recorder yet |
| SVC-06 | The service shall validate RF settings, RM parameters, capture limits and personality names, and shall never accept a filesystem path from a client | 2 | T | met 2026-11-15 for radio settings, module parameters and profile names (contract test, board).  Capture limits wait for Phase 4 |
| SVC-07 | Status shall report firmware and build IDs, loaded RM with version and hash, DFX state, FPGA manager state, radio state, capabilities and counters | 2 | T | met 2026-11-15: contract test on the board; values checked by hand against `devmem` and sysfs on 2026-11-14 |
| SVC-08 | Counters shall include input samples, output frames, dropped frames, overruns, DMA errors, switch failures and recoverable errors | 2 | T | met 2026-11-15: contract test on the board |
| SVC-09 | Under overload the service shall apply backpressure or drop and count frames, never buffer without bound | 2 | T | met 2026-11-15: contract test on the board: frames for a stalled client are dropped and counted.  Memory stayed flat in a 90 s run measured by hand on 2026-11-14 |
| SVC-10 | A mock backend shall implement the same endpoints with synthetic data and serve as an API contract test | 2 | T | met 2026-11-15: `make svc-test` and `make ui-test` run against the mock |
| SVC-11 | A script shall deploy the service and UI bundle to the board over SSH | 2 | D | met 2026-11-15: `make deploy` |

## Browser UI (UI)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| UI-01 | The UI shall work in a current browser on Ubuntu Linux with nothing else installed on the laptop | 2 | D | met 2026-12-31: used from Chrome on an Ubuntu 26.04 laptop with nothing else installed ("Laptop run" in [`measurements.md`](measurements.md#laptop-run)); all checks pass in headless Chromium on the build host (`make ui-board-test`) |
| UI-02 | The same UI bundle shall run unchanged in the deployed, development and offline development environments | 2 | D | met 2026-11-15: `make phase2-test` runs the browser test with one bundle served by the mock, by the board, and by the dev server |
| UI-03 | The UI shall show the status fields in SVC-07 and the counters in SVC-08 | 2 | D | met 2026-11-15: `make ui-board-test` compares the page with the status reply |
| UI-04 | deleted 2026-11-26: offered Spectrum, Narrowband FM and IQ recorder as modes.  Replaced by UI-07 to UI-10 with the Phase 4 layout | | | deleted |
| UI-05 | During a switch the UI shall show a switching state.  On a new stream epoch it shall reset the decoder's buffers, such as audio; on a new spectrum epoch, the spectrum line and waterfall | 3 | D | met 2026-12-04: the switching state and the waterfall reset on a new spectrum epoch (2026-11-26), and the FM audio queue emptied on a new stream epoch with no underrun counted, are tested on the mock and the board (`make ui-test`, `make ui-board-test`) |
| UI-06 | In DEGRADED the UI shall show the failing stage and the kernel log reference | 5 | D | met 2026-12-31, in the details of the failure message: shown on the board with a default module the kernel refuses, and a decoder chosen on the page loads again; on the mock also with an unusable manifest (`make ui-test`; [`ui.md`](ui.md#what-the-page-shows)).  In the release since `12d1aa3` |
| UI-07 | The UI shall show the spectrum and waterfall at all times, whatever decoder is loaded, and keep them through a decoder switch | 4 | D | met 2026-11-26: `make ui-test` and `make ui-board-test` |
| UI-08 | The UI shall offer the installed decoders as a choice, with `null-v1` as "No decoder", and shall not offer a module kept for tests | 4 | D | met 2026-12-04: the decoder card offers "No decoder" (`null-v1`) and "FM broadcast" (`fm-v1`); `spectrum-v1`, kept as a second module for tests, is not offered (`make ui-test`, `make ui-board-test`) |
| UI-09 | The UI shall offer presets for the decoders; their contents are set in each decoder's spec | 4 | D | met 2026-12-04: `fm-v1`'s presets are stations the user saves, kept in the browser ([`fm-v1.md`](fm-v1.md#service-and-browser), "Service and browser"); saving, tuning to and removing one are tested (`make ui-test`, `make ui-board-test`) |
| UI-10 | The UI shall start and stop a recording and show its progress and whether it ended early | 4 | D | met 2026-12-01: Record, Stop, progress and how the recording ended, lost samples included (`make ui-test`, `make ui-board-test`, headless Chromium on the build host) |
| UI-11 | The UI shall hold the highest level seen of each spectrum bin, pause the picture while the radio goes on, and save it as an image file | 4 | D | met 2027-01-02: Max hold, Pause and Save picture on the spectrum card (`make ui-test`, `make ui-board-test`; [`ui.md`](ui.md#spectrum-view)) |

## Personalities (NULL, SPEC, NBFM, IQ)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| NULL-01 | `null-v1` shall provide counters and a test pattern for a health and transport test, with no RF processing | 1 | T | met 2026-11-12: `null_v1_tb` and `make shell-test` |
| NULL-02 | `null-v1` shall be available both in the boot bitstream and as a partial image, as the rollback target | 1 | I, T | met 2026-11-14: boot bitstream checked after a reboot with no overlay, partial image by `make exit-test` |
| SPEC-01 | The spectrum (`spectrum_v1`, as a module and in the static slot) shall window, FFT and compute the power of each bin, and send per row the average and the peak of each bin on a log scale | 3 | T | met 2026-11-20 for version 1.1.0: bit-exact against its model in `make sim`; on the board a loopback tone reads in the right bin at -12.05 to -12.07 dBFS in the average and the peak at every FFT size, from the module and from the static slot (`make spectrum-test`), see [`spectrum-v1.md`](spectrum-v1.md) |
| SPEC-02 | The spectrum shall deliver live spectrum and waterfall rows at a bounded rate (row time 100 ms by default; at most 20 rows per second to a client) | 3 | T | met 2026-11-26: the row time is a setting.  Since API 1.4 and `spectrum-v1` 1.2.0 automatic averaging keeps it: 1568 FFTs per 100 ms row at N = 1024 and 30.72 MSPS.  Rows on time with the mock and on the board, release `d9b93444`: 9.98 rows per second counted against the input samples at every FFT size (`make spectrum-test`), 10 on the page (`make ui-board-test`).  With fixed averaging 10.0 and 20.0 rows per second arrive in the browser (`make ui-perf`).  The service sends a client at most 20 rows per second |
| SPEC-03 | The spectrum shall count the samples it uses, and with automatic averaging, the default, use the share its engine allows: 46 to 57 % at 30.72 MSPS, and at 14 MSPS and below every sample of a row's blocks.  The UI shall show the share | 4 | T | met 2026-11-30 with `spectrum-v1` 1.2.0: `make spectrum-test`, the service's choice uses 56.7, 52.3 and 46.0 % at N = 256, 1024 and 4096 at 30.72 MSPS, and at 7.68 MSPS 99.87 and 99.73 % for N = 1024 and 4096, every sample of each row's blocks.  The page's figure matches the counters (`make ui-test`, `make ui-board-test`) |
| SPEC-04 | A change of FFT size, row time, sample rate or center frequency shall start a new spectrum epoch, so rows of two settings or tunings never share one | 4 | T | met 2026-11-26: contract test, mock and board |
| NBFM-01 | The FM decoder shall apply a channel filter and decimator, an FM discriminator and an audio decimator, with the channel width as a setting: broadcast (200 kHz) first, narrowband widths later | 4 | T | met 2026-12-04: `fm-v1`, broadcast width only ([`fm-v1.md`](fm-v1.md)); the RTL equals the model bit for bit (`make sim`) and a loopback carrier gives the predicted offset, power, swing and audio on the board (`make fm-test`) |
| NBFM-02 | With the FM decoder the UI shall show an audio level and optionally play audio in the browser (48 kHz, mono, 24 bit; stereo and RDS in a later version) | 4 | D | met 2026-12-04: the FM card plays the audio and shows the level, signal and swing meters, in headless Chromium against the mock and the board (`make ui-test`, `make ui-board-test`) and for an hour (`make long-run`).  Listening on the laptop is not done yet |
| NBFM-03 | Audio underruns shall be counted and shown | 4 | T | met 2026-12-04: a stalled page counts one underrun and raises the queue target (`make ui-test`, `make ui-board-test`); none in the 1 hour run (`make long-run`) |
| NBFM-04 | The UI shall record the FM decoder's audio to a file on the laptop, whether or not it is played, and say when audio is missing from it | 4 | T | met 2027-01-01: "Record audio" on the FM card saves a WAV file, with lost frames silent and named on the card (`make ui-test`, `make ui-board-test`, headless Chromium on the build host; [`ui.md`](ui.md#recording-the-sound)).  10 s of 99.9 MHz from the board sound clean when played.  Saved on a laptop the same day |
| IQ-01 | deleted 2026-11-26: a recorder module, `iq-record-v1`, with decimation and framing.  Replaced by IQ-06: the recorder takes raw IQ from the static capture path.  Recording a narrow slice through a tuner and decimator is a later step | | | deleted |
| IQ-02 | The operator shall be able to start a recording, stop it, and receive it on the laptop as a download streamed while it runs | 4 | D | met 2026-12-01: from the recorder card, the browser saves the data as it arrives (`make ui-board-test`, headless Chromium on the build host).  Saved on a laptop 2027-01-01: 30.0 s and 11.5 s at 3.84 MSPS, both files of each, the data exactly as long as the metadata says |
| IQ-03 | A recording shall download as an IQ file plus metadata with frequency, rate, gain, the static design and service builds, the modules running by name, and the loss counters.  Reworded 2026-12-01: raw IQ never passes through a module, so a module's build does not describe it ([`recorder.md`](recorder.md#metadata), "Metadata") | 4 | I | met 2026-12-01: `plutosky:static_commit`, `core:recorder`, the radio fields, `plutosky:module_start`, `module_end` and `module_switches`, and the loss fields, saved by the recorder card (`make ui-test`, `make ui-board-test`) |
| IQ-04 | While the link is slower than the radio, the board shall buffer the difference, up to the recording buffer in "Limits"; when the buffer is full the recording shall end, marked as ended early, and never continue with a gap | 4 | T | met 2026-12-01: recordings at 23.04, 30.72 and 61.44 MSPS fill the ring and end `buffer_full`, ended early, with every sample sent following the loopback count and none lost (`make recorder-test`) |
| IQ-05 | The board shall hold a recording only in its buffer while it streams; permanent storage is the laptop's.  One recording at a time | 4 | I | met 2026-12-01: the ring is board memory allocated per recording and freed after it is sent; a second `POST` while one is held is refused, 409 `busy` (contract test) |
| IQ-06 | The recorder shall take raw IQ of the whole band from the static capture path, as 16-bit samples at the radio's sample rate, whatever decoder is loaded | 4 | T | met 2026-12-01: the loopback count recorded from the static capture path at every rate from 2.083 to 61.44 MSPS, 16-bit, every sample exact, with `null-v1` and through switches to `spectrum-v1` (`make recorder-test`) |
| IQ-07 | A recording shall continue through a decoder switch with no lost samples | 4 | T | met 2026-12-01: 100 switches during a 4 MSPS recording and 16 during a 30.72 MSPS one, no sample lost or out of order (`make recorder-test`) |
| IQ-08 | A recording that loses samples shall end at the last sample before the loss, and report where the loss began, how many samples were lost and the cause | 4 | T | met 2026-12-01: a forced gap on the board ends the file at the sample the counters place it, with the lost count matching the loopback count's jump and the cause `ring_exhausted` (`make recorder-gap-test`); `refill_late` in the mock only, `memory_slow` in simulation |

## Network and trust (NET)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| NET-01 | In deployment the laptop shall connect over USB RNDIS only; the board's Ethernet port shall not be used | 2 | I | met 2026-12-31: the USB gadget has the RNDIS function only and the Ethernet port is not configured; a laptop on the OTG cable alone got its address by DHCP and used the page ("Laptop run" in [`measurements.md`](measurements.md#laptop-run)) |
| NET-02 | The deployed API shall need no login or pairing step | 2 | D | met 2026-11-15: every test request is made over the RNDIS link with no credentials |
| NET-03 | The board shall never be bridged or routed onto another network, including the LAN and the development VPN | 2 | I | met 2026-11-15: the board has one route, to the RNDIS subnet, no gateway, and forwarding off; the build host does not bridge the link or advertise a route to it |
| NET-04 | In development the only remote path shall be SSH to the build host over an authenticated private VPN | 2 | I | met 2026-11-15: nothing on the build host publishes the board or the dev server; the board is reached through SSH to the build host |
| NET-05 | The build host shall serve the UI dev server on its loopback interface only, proxying `/api` and `/ws` to the board; another machine reaches it through an SSH port forward | 2 | D | met 2026-12-31: the dev server listens on loopback only and proxies to the board (`make phase2-test`); a laptop used it through an SSH port forward ("Laptop run" in [`measurements.md`](measurements.md#laptop-run)) |
| NET-06 | The board shall stay reachable at a fixed address on the RNDIS link | 2 | T | met 2026-11-15: the address is set in `/etc/plutosky.conf` in the root filesystem; the board answered there after a power cycle and after warm reboots |
| NET-07 | The board should be reachable as `<board-name>.local` over mDNS with no laptop configuration | 5 | D | met 2026-10-05 as `pluto.local` with the vendor ramdisk; resolves from the build host with the source-built root filesystem 2026-11-15 |
| NET-08 | No link speed shall be built into the service, the UI or the API, so a faster link (Ethernet, faster USB) needs only a change of configuration and of NET-01 | 4 | I | met 2026-12-01: the service and API carry no link speed; the recorder card uses only send rates it measured ([`ui.md`](ui.md#recorder-card), "Recorder card") |

## Operations and maintenance (OPS)

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| OPS-01 | Boot files (`BOOT.bin`, kernel, device tree, `uEnv.txt`) shall be replaced together as one bundle, never one file alone | 0 | I | met: procedure S10, `make flash` |
| OPS-02 | A boot-file change shall be preceded by a read-only SD snapshot and made with the console attached | 0 | I | met: `make flash` snapshots first; console per S10 |
| OPS-03 | The project device tree shall deploy under its own filename and never overwrite the vendor `devicetree.dtb` | 0 | I | met |
| OPS-04 | A hung PS shall be recoverable from the build host over the DEBUG USB cable, or by power cycle, with no data loss | Pre-1 | D | met: S8 |
| OPS-05 | UI, device service and RM changes shall deploy and take effect without the console attached | 2 | D | met 2026-11-15: `make deploy` replaces the running service, UI and module files over SSH.  A change to what starts at boot needs a new bundle and `make flash` |
| OPS-06 | A smoke test shall run the on-board checks in [`verification.md`](verification.md#on-board-checks-weakest-to-strongest) over SSH and report pass or fail per step | 1 | T | met: `make smoke` |
| OPS-07 | Power-cycle, invalid-artifact and interrupted-client tests shall fail safely and recover | 5 | T | met 2027-01-01: missing and damaged module files pass in the contract test, and the service comes back after a crash or a hang on the board, with the module that ran, 2027-01-01 ([`measurements.md`](measurements.md#service-crash-measurements)).  Power cuts, pulled cables and killed browsers pass on the board, 2026-12-31 ([`measurements.md`](measurements.md#power-cut-and-lost-client-measurements)).  An interrupted `make flash` leaves a card that starts, and running it again repairs it, 2026-12-31 ([`measurements.md`](measurements.md#interrupted-flash-measurements)).  Damaged and unreadable module files on the card leave the page, the radio, the spectrum and every intact module working, 2027-01-01 ([`measurements.md`](measurements.md#damaged-file-measurements)).  A real power cut during a flash leaves a card that starts as well, 2027-01-01 |

## Performance and measurement (PRF)

Acceptance targets were set after the first stable data path was measured; they
are under "Acceptance limits".

| ID | Requirement | Phase | Ver | Status |
|---|---|---|---|---|
| PRF-01 | Each phase shall record the measurements listed in [`measurements.md`](measurements.md), with a baseline before any optimization | 1 | I | met for Phase 1, 2026-11-14: "Phase 1 measurements" in [`measurements.md`](measurements.md#phase-1-measurements) |
| PRF-02 | Dropped-frame and latency limits shall be chosen from Phase 3 measurements and recorded here | 3 | A | met 2026-11-16: "Acceptance limits" below.  The two FM limits were set 2026-12-04 from the FM decoder's first long runs |
| PRF-03 | Long-duration runs of the spectrum, the FM decoder and the recorder shall meet the PRF-02 limits | 4 | T | met 2027-01-01: 8 hours of the FM decoder with the spectrum, 2026-12-31, and 8 hours of the recorder met every limit, as the 1 hour runs did on 2026-12-04 ("Long run measurements" in [`measurements.md`](measurements.md#long-run-measurements)) |
| PRF-04 | Partial bitstream load time and switch time shall be measured and recorded per RM | 3 | T | met 2026-11-16 for `null-v1` and `spectrum-v1`: "Phase 3 measurements" in [`measurements.md`](measurements.md#phase-3-measurements) |
| PRF-05 | Device service CPU and memory use shall be measured in each mode | 3 | T | met 2026-11-16 for `null-v1` and `spectrum-v1`, at 10 frames per second with one client: "Phase 3 measurements" in [`measurements.md`](measurements.md#phase-3-measurements); while recording at every rate, 2026-12-01: "Recorder measurements" |

### Acceptance limits

Chosen 2026-11-16 from "Phase 3 measurements" and "Browser measurements" in
[`measurements.md`](measurements.md#phase-3-measurements) (PRF-02).  They apply
to one client on the USB link, over the long runs below.

| What | Limit | Basis |
|---|---|---|
| Loss on the board, every mode: input overruns, module frames dropped, DMA errors, framing errors | 0 over the whole run | none seen so far; the service uses under 2 % of one core, so a loss is a fault |
| Recorder: samples lost inside a recording | 0; a recording that ends early is marked as such | a recording must be a true record |
| Spectrum rows dropped between the service and the browser | at most 0.1 % of the rows of a run: 36 of the 36000 of an hour at 10 rows per second | a missing row is not visible |
| FM audio underruns in the browser | at most 1 per hour, after the first second | measured 2026-12-04: 0 in 1 hour and in two 10 minute runs |
| Spectrum latency, radio to screen, at 10 rows per second and 16 FFTs per row | median 100 ms, worst 250 ms | measured: median 70 ms, worst 131 ms |
| Spectrum latency at the default automatic averaging, the view a user sees | worst 250 ms; the median is not judged | added 2026-12-04: a step down waits for a full row, so the readings fall in two groups by direction |
| FM audio latency, request to the speaker | median 200 ms, worst 250 ms, without the audio device's own latency | measured 2026-12-04 from a squelch request to the page showing it: medians 129 and 158 ms, worst 178 ms.  The worst limit leaves room for one underrun, which raises the browser's queue by 40 ms |

| Long run | Duration | When |
|---|---|---|
| Standard | 1 hour per mode | during development |
| Overnight | 8 hours per mode, once | at the Phase 4 exit |

- The latency measurements are from headless Chromium on the build host,
  not from a laptop
- Spectrum latency is measured as `make ui-perf` does: from a gain step to
  the animation frame that shows it, the steps at random points of the row
  period
- 16 FFTs per row makes a row 0.53 ms of signal, so its latency is the
  command and the delivery, where faults show; the page itself always
  uses automatic averaging, where a row spans its whole 100 ms

## Limits

The recording buffer is in the board's RAM, so a reboot ends a recording.

| Limit | Value | Requirements |
|---|---|---|
| Recording buffer | 512 MiB of board memory; no length limit while the link keeps up | IQ-04 |
| Board memory kept free while recording | 128 MiB | IQ-04 |
| Recordings at a time | 1 | IQ-05 |
| Recording sample width | 16 bit | IQ-06 |
| Spectrum row time | 100 ms by default, kept by automatic averaging; at most 20 rows per second to a client | SPEC-02 |
| RM share of the partition | 70 % of LUTs (9800), of block RAM tiles (28) and of DSP blocks (42) | STA-09 |
| Audio format | 48 kHz, mono, 24 bit in a 32-bit word | NBFM-02 |
| Quiesce timeout | 1 s | DFX-03 |
| Supported sample rate | 2.083 to 30.72 MSPS; higher rates up to 61.44 MSPS are accepted but flagged | RAD-07 |

## Open items

| Item | Blocks | Resolve by |
|---|---|---|
| Custom board name in place of `pluto` | NET-07 | optional; one line in `sw/rootfs/configs/plutosky_defconfig` |
| Speed grade `-2` unverified, 0.40 ns timing margin | BLD-09 | see [`hardware-design.md`](hardware-design.md#open-items) open items |
| TX power amplifier fitted or not on this board | RAD-05 | inspect the TX paths; see [`hardware-design.md`](hardware-design.md) |

## Traceability: scenarios

| Scenario | Requirements |
|---|---|
| S1 power up and connect | PLT-03, PLT-05, NET-01, NET-02, NET-06, NET-07, UI-01, UI-03, SVC-07 |
| S2 configure the radio | RAD-01 to RAD-07, SVC-06 |
| S3 switch decoder | DFX-01 to DFX-15, RM-01 to RM-07, STA-02 to STA-04, UI-05, UI-08 |
| S4 watch the spectrum | SPEC-01 to SPEC-04, STA-10, UI-07, UI-11, SVC-05, SVC-09 |
| S5 listen to FM | NBFM-01 to NBFM-04, UI-09 |
| S6 record IQ | IQ-02 to IQ-08, UI-10, NET-08 |
| S7 recover from a failed switch | DFX-09, NULL-02, UI-06, OPS-07 |
| S8 recover a hung board | OPS-04, PLT-06, DFX-12 |
| S9 develop and deploy a change | SVC-10, SVC-11, OPS-05, BLD-11, NET-04, NET-05, UI-02 |
| S10 update or roll back boot files | OPS-01 to OPS-03, BLD-04 |

## Traceability: existing checks

Checks defined in [`verification.md`](verification.md), with the main
requirements each covers.  A requirement's own row above holds its evidence.

| Check | Requirements |
|---|---|
| `make fetch` | BLD-02 |
| `make check-dts` | BLD-07 |
| `make check-defconfig` | BLD-08 |
| `make boot` header check | BLD-06 |
| `make bitstream` error and timing check | BLD-09 |
| On-board check 1: everything probed | PLT-03, STA-07, STA-08 |
| On-board check 2: PRBS bit exact | PLT-03, STA-06 |
| On-board check 3: DDS loopback through DMA | PLT-03 |
| DFX kernel checks | PLT-02 |
| `make sim` | RM-01 to RM-04, RM-06, RM-07, NULL-01, STA-03, SPEC-01 and STA-10, in simulation only; each stays open until checked on the board |
| `make smoke` | OPS-06; runs on-board checks 1 to 3 and the DFX kernel checks |
| `make shell-test` | STA-03, RM-02, RM-03, RM-06, RM-07, NULL-01 |
| `make exit-test` | DFX-07, DFX-11, DFX-13 |
| `make svc-test`, `make svc-board-test` | SVC-03 to SVC-10, RAD-01 to RAD-05, RAD-07, DFX-02, DFX-05, DFX-08 to DFX-10, DFX-15, SPEC-04; failed loads on the mock only |
| `make ui-test`, `make ui-board-test` | UI-02, UI-03, UI-05 to UI-11, SPEC-03, NBFM-02 to NBFM-04, IQ-02, IQ-03, NET-08 |
| `make spectrum-test` | SPEC-01 to SPEC-03, STA-10 |
| `make phase2-test` | PLT-09, UI-02; runs the contract, browser and exit tests |
| `make phase3-test` | DFX-14, PRF-04, PRF-05 |
| `make failed-switch-test` | DFX-09 |
| `make recorder-test`, `make recorder-gap-test` | IQ-04, IQ-06 to IQ-08, PRF-05 |
| `make fm-test` | NBFM-01 |
| `make long-run`, `make recorder-long-run` | PRF-03, NBFM-02, NBFM-03 |
| `make crash-test`, `make lost-client-test` | OPS-07 |
| `make board-test` | the on-board checks above in one run, without the long runs; `make failed-switch-test` and `make recorder-gap-test` only with `--deploy` |
