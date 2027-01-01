# PlutoSky DFX

A software-defined radio you use from a browser, on a Zynq-7020 FPGA board with
an AD9363 radio (PlutoSky, also sold as Fishball).  Signal decoders are swapped
into the FPGA while it runs, using Dynamic Function eXchange (DFX): Linux, the
network, the radio and the live spectrum carry on during a swap.

![The browser UI playing an FM station](docs/img/ui.png)

*The UI in a browser, with the board receiving and playing a broadcast FM
station.*

## What it does

- Shows a live spectrum and waterfall at all times, computed in the FPGA
- Plays broadcast FM in the browser, demodulated in the FPGA
- Records raw IQ of the whole band, up to 61.44 MSPS, as a SigMF download
- Swaps the decoder on request, and restores the previous one if a load fails
- Needs only a USB cable and a browser: the board serves the page itself

The project covers the whole stack: custom RTL, the DFX build flow, a patched
Linux 6.1 kernel, the root filesystem, a C device service and a TypeScript UI.

## Results

Measured on the board.  Full tables are in
[`docs/measurements.md`](docs/measurements.md), methods in
[`docs/verification.md`](docs/verification.md).

| Test | Result |
|---|---|
| 100 decoder swaps during a live 4 MSPS recording | no sample lost, 0.26 s per swap (median) |
| 8 hours of FM playback with the spectrum open | no audio underrun, no frame lost on the board |
| 8 hour recording at 4 MSPS | 115.2 billion samples checked, none lost |
| Recording at 61.44 MSPS | no loss until the 512 MiB buffer fills, after about 2 s |
| FPGA use with the static design and `null-v1` | 32% of LUTs, 27% of block RAM, 17% of DSPs, timing met |
| Same commit built on two machines | kernel and partial bitstreams byte identical |

## How it works

![PlutoSky DFX architecture](docs/img/architecture.svg)

- The static design holds the radio interface, the spectrum and the recording
  path.  It is never reconfigured while running
- One reconfigurable partition holds the decoder: `fm-v1` for FM, or `null-v1`,
  a test module that is also the fallback
- Stream gates and a decoupler isolate the partition during a swap, so the
  rest of the design keeps running
- The device service checks each module's hash, ID and self-test before it opens
  the stream, and rolls back on any failure

## Try it without hardware

The device service also builds for a PC with a simulated board behind it.  This
needs Linux, a C compiler, `make`, and Node.js 22 or later with npm:

    git clone https://github.com/Gage1999/plutosky-dfx.git
    cd plutosky-dfx
    git submodule update --init third_party/civetweb third_party/cjson
    make svc-mock

Open `http://127.0.0.1:8080`, choose "FM broadcast" under Decoder, enter a
station such as 99.9 and press Switch.  If port 8080 is taken, use
`make svc-mock SVC_PORT=<port>`.

## Build it for the board

Needs Linux x86-64, Vivado 2023.2, Node.js 22 or later with npm, and these
packages (Ubuntu names):

    sudo apt install git build-essential bc bison flex cpio file rsync unzip \
        wget curl device-tree-compiler u-boot-tools python3-numpy \
        openssh-client libssl-dev

Then:

    git submodule update --init   # about 3.6 GB, mostly the Linux kernel
    cp .env.example .env          # then set the paths for your machine
    make fetch                    # pinned downloads, hash checked
    make release                  # bitstreams, kernel, root filesystem

Save a copy of the SD card's original files, then copy everything in `build/sd`
to the card.  With the board connected by USB, its page is at
`http://192.168.2.1/`.  Tested from Ubuntu.

To develop on the board, set `SSH_PUBLIC_KEY` in `.env` before `make release`.
`make deploy` and `make flash` then update the board over USB; see "SSH access"
in [`docs/boot-chain.md`](docs/boot-chain.md#ssh-access).

Every target and setting is in [`docs/build.md`](docs/build.md); checks are in
[`docs/verification.md`](docs/verification.md).

## Status

Version 1 is receive only and works on the board.  Still to do:

- the last hardening tests: damaged files on the SD card, a power cut while the
  card is written, and a module damaged on its way into the FPGA

Planned next, each as a module for the same partition: ADS-B, GOES HRIT and GPS
L1.  The full plan is in
[`docs/project-definition.md`](docs/project-definition.md), and the status of
each phase and requirement in [`docs/requirements.md`](docs/requirements.md).

## Problems worth reading about

- ADI's kernel treated a partial bitstream as a full one and erased the running
  FPGA design:
  [`docs/hardware-design.md`](docs/hardware-design.md#partial-loads-and-the-managers-flags),
  "Partial loads and the manager's `flags`"
- The network was missing after one of about 18 cold boots, because nothing
  reset the USB PHY:
  [`docs/bring-up-log.md`](docs/bring-up-log.md#2026-10-13-usb-phy-reset-fix-ten-cold-boots-on-the-gcc-133-kernel),
  2026-10-13
- The network froze just after a cold boot while Linux still reported the link
  as up.  Cutting the USB PHY's clock for a few milliseconds reproduces the
  stuck controller, and the board now recovers by itself.  The likely cause is a
  weak front-panel USB port on the host; ports on the back do not freeze it:
  [`docs/bring-up-log.md`](docs/bring-up-log.md#2026-12-31-usb-network-frozen-after-a-cold-boot-automatic-recovery),
  2026-12-31
- The radio failed calibration, because the vendor device tree named a reset
  line this design does not use:
  [`docs/bring-up-log.md`](docs/bring-up-log.md#2026-09-07-ad9363-reset-gpio-fix),
  2026-09-07

## Repository layout

| Path | Contents |
|---|---|
| `hw/ip/` | custom RTL and test benches: decoders, static shell, capture counters |
| `hw/plutosky/`, `hw/dfx/` | Vivado project and the DFX build flow |
| `sw/service/`, `sw/ui/` | device service and browser UI |
| `sw/linux/`, `sw/devicetree/`, `sw/rootfs/` | kernel configuration and patches, device tree, root filesystem |
| `tools/` | build, flash and board test scripts |
| `third_party/` | pinned upstream sources and download hashes |

## Documentation

| Topic | Files in `docs/` |
|---|---|
| Goals and design | [`project-definition.md`](docs/project-definition.md), [`concept-of-operations.md`](docs/concept-of-operations.md), [`requirements.md`](docs/requirements.md) |
| FPGA | [`hardware-design.md`](docs/hardware-design.md), [`static-shell.md`](docs/static-shell.md), [`static-spectrum.md`](docs/static-spectrum.md), [`rm-interface.md`](docs/rm-interface.md) |
| Decoder modules | [`fm-v1.md`](docs/fm-v1.md), [`spectrum-v1.md`](docs/spectrum-v1.md) |
| Software | [`device-service.md`](docs/device-service.md), [`api.md`](docs/api.md), [`ui.md`](docs/ui.md), [`recorder.md`](docs/recorder.md) |
| Build and test | [`build.md`](docs/build.md), [`boot-chain.md`](docs/boot-chain.md), [`verification.md`](docs/verification.md), [`measurements.md`](docs/measurements.md) |
| History | [`bring-up-log.md`](docs/bring-up-log.md) |

To add a decoder, start with [`rm-interface.md`](docs/rm-interface.md) and "DFX
build" in [`build.md`](docs/build.md#dfx-build).

## License

Original work is MIT licensed (`LICENSE`).  These files come from other
projects or modify them, and keep their licenses (texts in `LICENSES/`):

| File | Origin | License |
|---|---|---|
| `hw/plutosky/system_datapath_bd.tcl` | ADI HDL | ADI BSD |
| `hw/plutosky/system_top.v` | ADI HDL, through the vendor's Vivado project | GPL-2.0 or ADI BSD |
| `sw/devicetree/vendor-decompiled.dts`, `plutosky.dts` | the vendor's `devicetree.dtb`, decompiled; the second is modified | Apache-2.0 as published by the vendor; built on Linux device trees, which are GPL-2.0 |
| `sw/linux/` | patches and configuration for ADI's Linux kernel | GPL-2.0 |

- The vendor is OpenSourceSDRLab, repository `PlutoSky_7020_AD936X_SDR`
- The ADI BSD license requires use on or with an Analog Devices part, here
  the AD9363
- Submodules in `third_party/` keep their own licenses
- Vendor firmware binaries are fetched at a pinned commit, not redistributed
