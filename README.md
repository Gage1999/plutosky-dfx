# PlutoSky DFX

A browser-controlled software-defined radio on a Zynq-7020 + AD9363 board
(PlutoSky / Fishball).  A spectrum runs at all times in the static FPGA
design; signal decoders are swapped into one reconfigurable partition at
runtime with Dynamic Function eXchange while Linux, the radio and the
spectrum keep running.

The project owns the whole platform: a PL design reproduced from ADI's HDL and
retargeted to this board, the boot image, a Linux 6.1 kernel with FPGA region
and overlay support, and the device tree that ties them together.  Every
artifact on the SD card is rebuilt from this repository, pinned upstream
sources and hash-checked vendor binaries.

## Status

| Phase | State |
|---|---|
| Linux 6.1 kernel with DFX support | done, verified on hardware |
| Locally built PL design booted from SD | done: radio probes, PRBS bit exact on all four channels, DDS loopback tone through DMA, ten consecutive cold boots |
| Reproducible build from this repo | done, see `docs/build.md` |
| Static shell with stream gates and `null-v1` partial module | done: `null-v1` partial loads on the board in 0.05 to 0.06 s with SSH, network and IIO alive (`make exit-test`) |
| Device service, API and browser UI | in progress: status, radio control, WebSocket stream and module switching with rollback work on the board; the root filesystem is built from source and starts the service at boot; `make phase2-test` passes; the laptop run of the exit criterion remains |
| First DFX UI: `spectrum-v1` as a module, waterfall | done: 100 of 100 switches between `null-v1` and `spectrum-v1` with no kernel fault or DMA hang (`make phase3-test`) |
| Always-on spectrum in the static design | done: on the page whatever decoder is loaded, with average and peak per bin and about half of the signal used at 30.72 MSPS, all of each row's FFTs at 14 MSPS and below.  Any number of FFTs per row, so rows keep the row time chosen |
| Streamed IQ recorder | done: raw IQ of the whole band, at every rate to 61.44 MSPS, saved by the browser as it arrives; one hour at 4 MSPS with every sample checked and none lost (`make recorder-long-run`) |
| FM decoder `fm-v1` | done: broadcast FM plays in the page with meters and presets; one hour with no audio underrun (`make long-run`).  8 hour runs of the decoder and the recorder remain |
| Hardening: power-cycle, invalid-artifact and interrupted-client tests | not started; failed module switches already roll back on the board (`make failed-switch-test`) |

The full plan and exit criteria are in `docs/project-definition.md`.

## Architecture

![PlutoSky DFX architecture](docs/img/architecture.svg)

## Repository layout

| Path | Contents |
|---|---|
| `hw/plutosky/` | Vivado project: PS7 carrier, ADI AD936x datapath, static shell wiring, top level, constraints |
| `hw/dfx/` | DFX build: partition floorplan, module synthesis, static and module implementation scripts |
| `hw/ip/` | custom RTL with test benches: common RM control block, `null-v1`, `spectrum-v1`, `fm-v1`, the capture counters, and the static shell's control block, decoupler, stream gates and clock-crossing FIFO |
| `sw/linux/` | kernel configuration and patches |
| `sw/devicetree/` | device tree source, its pristine vendor decompilation, and one overlay per module |
| `sw/rootfs/` | Buildroot configuration of the root filesystem |
| `sw/service/` | the device service: HTTP API, WebSocket, radio, stream, spectrum, recorder and module control |
| `sw/ui/` | the browser UI the service serves |
| `tools/` | fetch, boot packaging, manifest, SD backup and flash, the board test scripts and the capture probe |
| `third_party/` | ADI HDL, ADI Linux, ADI Buildroot, CivetWeb and cJSON submodules, `downloads.lock` for pinned binaries |
| `docs/` | project definition, concept of operations, requirements, hardware design, RM interface, static shell, boot chain, build, verification, bring-up log |

## Building

Requirements: Linux x86-64, Vivado 2023.2, `dtc`, `mkimage` (`u-boot-tools`),
`curl`, Python 3 with numpy, and Node.js 22 with npm for the UI.  `make sim`
also needs Verilator 5 and Icarus Verilog 11 or later (`docs/verification.md`,
"RTL simulation").

    git clone --recurse-submodules <repo-url>
    cd plutosky-dfx
    cp .env.example .env        # set VIVADO_SETTINGS, MKIMAGE, PLUTO_HOST, BACKUP_DIR
    make fetch                  # pinned vendor files and toolchain, hash checked
    make bitstream              # about 30 minutes on a 4-core host
    make bundle                 # BOOT.bin, kernel, DTB, uEnv.txt, manifest in build/sd
    make check                  # device tree and kernel config checks
    make sim                    # lint and simulate the custom RTL (verilator, iverilog, xsim)

Details, individual targets and reproducibility results are in `docs/build.md`.

## Documentation

- `docs/project-definition.md`: goal, scope, architecture outline, phased plan
- `docs/concept-of-operations.md`: users, environments, system states, operational scenarios
- `docs/requirements.md`: numbered requirements with phase, verification method, status and traceability
- `docs/hardware-design.md`: part identification, PL design, address map, GPIO contract, safety rules
- `docs/rm-interface.md`: stream and control register ABI for reconfigurable modules
- `docs/static-shell.md`: static shell registers, stream gates and decoupler
- `docs/spectrum-v1.md`: spectrum module registers, arithmetic, payload scale and size
- `docs/static-spectrum.md`: the always-on spectrum in the static design
- `docs/fm-v1.md`: FM decoder registers, arithmetic, audio frames and browser playback
- `docs/recorder.md`: the streamed IQ recorder: buffer, capture counters, file format
- `docs/api.md`: the HTTP and WebSocket API of the device service
- `docs/device-service.md`: the device service's structure and hardware layer
- `docs/ui.md`: the browser UI
- `docs/boot-chain.md`: boot stages, BOOT.bin packaging, kernel and device tree
- `docs/build.md`: build system and reproducibility
- `docs/verification.md`: build-time and on-board checks
- `docs/bring-up-log.md`: dated record of failures, root causes and fixes

## License

Original work is MIT licensed (`LICENSE`).  These files come from other
projects or modify them, and keep their licenses (texts in `LICENSES/`):

| File | Origin | License |
|---|---|---|
| `hw/plutosky/system_datapath_bd.tcl` | ADI HDL | ADI BSD |
| `hw/plutosky/system_top.v` | ADI HDL, through the vendor's Vivado project | GPL-2.0 or ADI BSD |
| `hw/plutosky/system_constr.xdc` | the vendor's Vivado project, linked from its repository | Apache-2.0, as the repository |
| `sw/devicetree/vendor-decompiled.dts`, `plutosky.dts` | the vendor's `devicetree.dtb`, decompiled; the second is modified | Apache-2.0 as published by the vendor; built on Linux device trees, which are GPL-2.0 |
| `sw/linux/` | patches and configuration for ADI's Linux kernel | GPL-2.0 |

- The vendor is OpenSourceSDRLab, repository `PlutoSky_7020_AD936X_SDR`
- The ADI BSD license requires use on or with an Analog Devices part, here
  the AD9363
- Submodules in `third_party/` keep their own licenses
- Vendor firmware binaries are fetched at a pinned commit, not redistributed
