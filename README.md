# PlutoSky DFX

A browser-controlled software-defined radio on a Zynq-7020 + AD9363 board
(PlutoSky / Fishball), built to swap FPGA signal-processing modules at runtime
with Dynamic Function eXchange while Linux and the radio keep running.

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
| Static shell with stream gates and `null-v1` partial module | in progress: shell RTL simulated; registers, frames through the egress DMA and counters pass on the board in a build with `null-v1` instantiated directly (`make shell-test`); the DFX build produces the static design, a `null-v1` partial bitstream and a manifest, timing met, and its full bitstream passes the same board tests; no partial bitstream loaded on the board yet |
| Web control plane, spectrum, NBFM and IQ recorder modes | planned |

The full plan and exit criteria are in `docs/project-definition.md`.

## Architecture

![PlutoSky DFX architecture](docs/img/architecture.svg)

## Repository layout

| Path | Contents |
|---|---|
| `hw/plutosky/` | Vivado project: PS7 carrier, ADI AD936x datapath, static shell wiring, top level, constraints |
| `hw/dfx/` | DFX build: partition floorplan, module synthesis, static and module implementation scripts |
| `hw/ip/` | custom RTL with test benches: common RM control block, `null-v1`, and the static shell's control block, decoupler, stream gates and clock-crossing FIFO |
| `sw/linux/` | kernel configuration |
| `sw/devicetree/` | device tree source and its pristine vendor decompilation |
| `sw/service/` | the device service: HTTP API, WebSocket, radio and stream control |
| `sw/ui/` | the browser UI the service serves |
| `tools/` | fetch, boot packaging, manifest, SD backup and flash, smoke test and shell test scripts |
| `third_party/` | ADI HDL, ADI Linux, CivetWeb and cJSON submodules, `downloads.lock` for pinned binaries |
| `docs/` | project definition, concept of operations, requirements, hardware design, RM interface, static shell, boot chain, build, verification, bring-up log |

## Building

Requirements: Linux x86-64, Vivado 2023.2, `dtc`, `mkimage` (`u-boot-tools`),
`curl`, Python 3, and Node.js 22 with npm for the UI.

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
- `docs/boot-chain.md`: boot stages, BOOT.bin packaging, kernel and device tree
- `docs/build.md`: build system and reproducibility
- `docs/verification.md`: build-time and on-board checks
- `docs/bring-up-log.md`: dated record of failures, root causes and fixes

## License

Original work in this repository is MIT licensed (`LICENSE`).  Files derived
from ADI sources keep their ADI license:
`hw/plutosky/system_datapath_bd.tcl` (ADI BSD, stated in its header) and
`hw/plutosky/system_top.v` (GPL-2.0 or ADI BSD, stated in its header).
`hw/plutosky/system_constr.xdc` is the vendor's constraint file from
OpenSourceSDRLab's Apache-2.0 repository.  Vendor firmware binaries are fetched
from that repository at a pinned commit and are not redistributed here.
