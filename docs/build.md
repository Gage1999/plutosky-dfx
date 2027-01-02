# PlutoSky build system

How every SD card artifact is built from this repository, what is pinned, and
how reproducibility was verified.

## Inputs

| Input | Pinned by | Notes |
|---|---|---|
| ADI HDL | submodule `third_party/adi-hdl` at `065c8f186` | IP library builds inside it; ADI's `.gitignore` covers the output |
| ADI Linux | submodule `third_party/adi-linux` at `v6.1-23073-gf3da30df6004` | exported to `build/linux-src`, patched from `sw/linux/patches/`, built out of tree into `build/linux` |
| ADI Buildroot | submodule `third_party/adi-buildroot` at `e783aadcce` (2023.02.5) | builds the root filesystem into `build/buildroot`.  It downloads its package sources into `build/downloads/buildroot` and checks each against the hash files in its own tree |
| Vendor `BOOT.bin`, `uramdisk.image.gz`, `uEnv.txt`, `devicetree.dtb` | SHA-256 in `third_party/downloads.lock` | OpenSourceSDRLab repository at a pinned commit |
| Arm GNU Toolchain 13.3.rel1 | SHA-256 in `third_party/downloads.lock` | kernel and `BOOT.bin` packaging (`objcopy`, `ld`); hash matches Arm's published `.sha256asc` |
| Linaro GCC 7.3.1 2018.05 | SHA-256 in `third_party/downloads.lock` | cross-compiles the device service (`make svc`) and is the external toolchain of the Buildroot build, so the service and the root filesystem share one C library (glibc 2.25).  Same tarball and hash ADI's buildroot uses; fetched from Arm, which hosts Linaro's legacy toolchains since `releases.linaro.org` was retired |
| CivetWeb, cJSON | submodules `third_party/civetweb` at `v1.16` and `third_party/cjson` at `v1.7.19` | the device service's HTTP and JSON libraries, both MIT; compiled into the service binary |
| Vite, TypeScript, `playwright-core` | exact versions and integrity hashes in `sw/ui/package-lock.json` | build-time packages for the UI and its browser test, installed by `npm ci` into `sw/ui/node_modules/`; none ships in the bundle |
| Node.js, npm | host packages, Node.js 22 | builds the UI; nothing from Node runs on the board |
| Vivado | 2023.2, required by ADI's `adi_env.tcl` | a different version prompts IP upgrades |
| `dtc`, `mkimage` and the other build tools | host packages, listed in the README | `mkimage` path overridable with `MKIMAGE` |

`tools/fetch.sh` downloads into `build/downloads/` and refuses any file whose
hash does not match.  `FETCH_MIRROR` names a local directory checked by
basename before the network, for offline builds.

## Configuration

Machine-specific settings live in `.env`, which is gitignored; `.env.example`
lists them.

| Variable | Meaning |
|---|---|
| `VIVADO_SETTINGS` | path to Vivado's `settings64.sh`; empty if `vivado` is on `PATH` |
| `MKIMAGE` | `mkimage` binary |
| `PLUTO_HOST` | SSH login or alias for the board, for `make backup`, `make flash`, `make smoke`, `make shell-test`, `make load-rm`, `make exit-test`, `make capture-test`, `make radio-limits`, `make recorder-test`, `make recorder-gap-test`, `make crash-test` and `make board-test` |
| `SSH_PUBLIC_KEY` | path to your existing SSH public key, the `.pub` file, or several separated by spaces; empty for no SSH login |
| `BACKUP_DIR` | where `make backup` and `make flash` write SD snapshots |
| `ROOTFS_ROOT_PASSWORD` | root password built into the root filesystem, for the serial console; empty locks the account |

## Targets

| Target | Output | Notes |
|---|---|---|
| `make fetch` | `build/downloads/` | hash-verified downloads |
| `make bitstream` | `build/hw/system_top.bit`, `build/hw/system_top.xsa`, `build/dfx/` | ADI's project make in `hw/plutosky/` builds the IP and synthesizes the static design; the DFX flow then implements it with `null-v1`; see "DFX build" |
| `make rm RM=<name>` | `build/dfx/rm/<name>/` | one more module's partial bitstream, built against the locked static design, and its overlay |
| `make dfx-check` | `build/dfx/check/` | implements `null-v1` a second time against the locked static design and runs `pr_verify`, see [`verification.md`](verification.md) |
| `make release` | `build/dfx/`, `build/sd/` | a build whose IDs all name the current commit; see "Release build" |
| `make boot` | `build/boot/BOOT.bin` | `tools/make-boot.sh`: vendor FSBL and U-Boot plus the bitstream |
| `make kernel` | `build/kernel/uImage-plutosky` | from `sw/linux/plutosky_dfx_defconfig`, with `sw/linux/patches/` applied to an export of the pinned source |
| `make rootfs` | `build/rootfs/uramdisk-plutosky.image.gz` | Buildroot with `sw/rootfs/`; builds `make svc` and `make ui` first and packs their output in; see [`boot-chain.md`](boot-chain.md).  The first run downloads and builds every package: about 4 minutes on a 16-thread desktop, half an hour on an older machine |
| `make dtb` | `build/dt/devicetree-plutosky.dtb` | from `sw/devicetree/plutosky.dts` |
| `make uenv` | `build/uenv/uEnv.txt` | vendor `uEnv.txt` with `kernel_image`, `devicetree_image` and `ramdisk_image` set from `KERNEL_IMAGE`, `DTB_IMAGE` and `RAMDISK_IMAGE`, `bootargs` from `KERNEL_BOOTARGS`, and the `stockboot` fallback command (see [`boot-chain.md`](boot-chain.md)) |
| `make bundle` | `build/sd/` | `BOOT.bin`, kernel, device tree, both ramdisks, `uEnv.txt`, the module files staged by `tools/stage-dfx.py`, `manifest.json`, and the SSH files if `SSH_PUBLIC_KEY` is set; the directory is emptied first |
| `make check` | none | `check-dts` and `check-defconfig`, see [`verification.md`](verification.md) |
| `make sim` | `build/sim/` | lint and simulation of the custom RTL in `hw/ip/`, see [`verification.md`](verification.md); needs `verilator`, `iverilog`, Python 3 with numpy and Vivado's xsim |
| `make reports` | none | lists the reports in `build/dfx/static/reports/`, written by the implementation run |
| `make ssh-setup` | `build/sd/` | adds the SSH files without a rebuild; see [`boot-chain.md`](boot-chain.md#ssh-access), "SSH access" |
| `make backup` | `$BACKUP_DIR/pluto-sd/<stamp>/` | read-only SD snapshot over SSH; mounts the card read-only for the run if it is not mounted |
| `make flash` | the board's SD card | backs up, then replaces everything on the card with `build/sd`; see below |
| `make smoke` | none | on-board checks over SSH, see [`verification.md`](verification.md) |
| `make shell-test` | none | static shell, `null-v1` and egress DMA checks over SSH, see [`verification.md`](verification.md) |
| `make load-rm RM=<name>` | none | loads a module from the DFX manifest onto the board and checks its identity, see [`boot-chain.md`](boot-chain.md) |
| `make svc-host` | `build/svc/host/plutosky-service` | the device service built for the build host with the fake hardware layer and sanitizers, see [`device-service.md`](device-service.md); needs a host C compiler, `HOST_CC` overrides `cc` |
| `make svc-test` | none | starts the host service on a free local port and runs `tools/svc-contract-test.py` against it, see [`verification.md`](verification.md) |
| `make svc` | `build/svc/target/plutosky-service` | the device service cross-built with Linaro GCC 7.3 and the board hardware layer.  The toolchain is extracted into `build/toolchain-linaro/` on first use |
| `make deploy` | `build/svc/board-url` | builds `make svc`, then installs and starts the service on the board over SSH; see [`device-service.md`](device-service.md).  `SVC_PORT` sets the port, default 8080 |
| `make svc-attach` | `build/svc/board-url` | records the URL of the service the board's root filesystem started at boot, so the board tests run with nothing deployed |
| `make svc-board-test` | none | runs `tools/svc-contract-test.py` against the URL `make deploy` or `make svc-attach` recorded |
| `make ui` | `build/ui/` | type-checks and bundles the browser UI; see [`ui.md`](ui.md) |
| `make svc-mock`, `make ui-dev` | none | run the mock backend and the UI dev server; see [`ui.md`](ui.md) |
| `make ui-test`, `make ui-board-test` | none | the browser test against the mock and the board; see [`verification.md`](verification.md) |
| `make spectrum-test` | none | loads `spectrum-v1` through the deployed service and checks a loopback tone at every FFT size, then the same tone from the static spectrum; see [`spectrum-v1.md`](spectrum-v1.md) and [`static-spectrum.md`](static-spectrum.md) |
| `make fm-test` | none | loads `fm-v1` through the deployed service and checks its readouts, squelch, retune marks and audio against loopback tones; see [`fm-v1.md`](fm-v1.md) |
| `make fm-audio-test` | none | plays `fm-v1` at 99.9 MHz while a 30.72 MSPS recording downloads at the link's full rate: every audio frame arrives, in time for the browser's 100 ms queue |
| `make long-run` | `LONG_RUN_MINUTES` (60) | plays `fm-v1` in headless Chromium with the spectrum view open and checks the acceptance limits over the run (PRF-03); see [`verification.md`](verification.md#long-runs), "Long runs" |
| `make recorder-long-run` | `LONG_RUN_MINUTES` (60) | one recording of the loopback count at 4 MSPS for the run, every sample checked (PRF-03) |
| `make failed-switch-test` | `FAILED_SWITCH_ARGS` | deploys the service with modules that cannot load, checks each switch to them rolls back cleanly, then deploys the normal manifest; `--partial` for the bitstreams the FPGA itself refuses, with someone at the board |
| `make phase3-test` | none | the Phase 3 exit test (DFX-14): 100 switches between `null-v1` and `spectrum-v1` through the deployed service, with switch times and the service's CPU and memory use; see [`verification.md`](verification.md).  `PHASE3_TEST_ARGS="--switches N"` changes the count |
| `make ui-perf` | none | browser measurements against the deployed service: frame rate and waterfall latency in headless Chromium; no pass condition, see [`verification.md`](verification.md).  `UI_PERF_ARGS` passes options |
| `make capture-probe` | `build/capture/capture-probe` | the capture path probe for the board, linked against the root filesystem's libiio |
| `make capture-test` | `build/capture/` | measures the raw IQ capture path stage by stage through the service `make svc-attach` or `make deploy` found, and saves an FM band recording; see [`verification.md`](verification.md).  `CAPTURE_TEST_ARGS` passes options |
| `make radio-limits` | `build/radio-limits/` | measures the radio beyond the AD9363 datasheet through the service `make svc-attach` or `make deploy` found: LVDS timing and PN9 per sample rate, tuning from 70 MHz to 6 GHz, a 61.44 MSPS heat soak, and the passband with the antenna disconnected; see [`verification.md`](verification.md).  `RADIO_LIMITS_ARGS` passes options, `--antenna-off` enables the passband part |
| `make recorder-test` | none | records the loopback count through the service `make deploy` installed and checks every sample on the host: a recording at each rate to 61.44 MSPS, decoder switches during recordings, ring setup times, CPU and memory; see [`verification.md`](verification.md).  `RECORDER_TEST_ARGS` passes options |
| `make recorder-gap-test` | none | deploys a test build of the service whose recordings run past the reserve until the ring runs out, checks the gap against the loopback count, then deploys `make svc`'s build again; see [`verification.md`](verification.md) |
| `make phase2-test` | none | the Phase 2 exit test: mock, board and dev server checks against the service the board booted; see [`verification.md`](verification.md) |
| `make crash-test` | none | kills the service the board started at boot and checks that it comes back with nothing left over; see [`verification.md`](verification.md#crash-test) |
| `make lost-client-test` | none | cuts requests short and kills the browser during playing, recording and a module load; see [`verification.md`](verification.md#lost-client-test) |
| `make board-test` | `build/board-test/<start time>/` | every on-board check in one go, one line each, on the release the board booted; see [`verification.md`](verification.md#board-test).  `BOARD_TEST_ARGS=--deploy` adds the checks that replace the service, then reboots the board |
| `make exit-test` | none | DFX exit test (DFX-13): repeated partial loads of `null-v1` through the device service, then the board checks, see [`verification.md`](verification.md).  `EXIT_TEST_DIRECT=1` loads with `load-rm` instead, with the service stopped |

Vivado writes its project output in place under `hw/plutosky/`, as ADI's flow
expects; all of it is gitignored.  `make bitstream` always defers to ADI's
make, which decides what to rebuild.  Other targets rebuild only when their
inputs change:

- `boot` and `bundle` re-run `make bitstream` when a file in `hw/plutosky/`
  or `hw/dfx/`, a Verilog file in `hw/ip/` or the `third_party/adi-hdl` pin
  is newer than `build/hw/system_top.bit`
- inside `make bitstream`, the static design is synthesized again only when
  the block design or the shell RTL changes, and a module only when its own
  sources change.  A change to `null-v1` alone re-runs the implementation,
  which gives a new static build
- ADI's project script keeps synthesized IP in a shared cache,
  `third_party/adi-hdl/ipcache`.  Vivado keys our own RTL modules in the
  block design (the shells, the CDC FIFO wrapper, the partition placeholder,
  the static spectrum) by their parameters only, so `make bitstream`
  removes their entries before each build and they are always synthesized
  from their sources; ADI's IP still comes from the cache
- `kernel` rebuilds when the defconfig, the patches in `sw/linux/patches/` or
  the `third_party/adi-linux` pin change; a patch added, changed or removed, or
  a new pin, exports the source again and rebuilds everything
- `rootfs` rebuilds when the service, the UI, a file in `sw/rootfs/` or the
  `third_party/adi-buildroot` pin changes.  The ramdisk is not byte
  reproducible: file times in the archive follow the build
- `uenv` regenerates on every run, so `KERNEL_IMAGE` and `DTB_IMAGE` given on
  the command line take effect, but the file is replaced only when its content
  changes

`build/sd/manifest.json` records the SHA-256 of each bundle file and of the
bitstream, plus the repo and submodule revisions, so a card traces back to its
sources.

## Flashing the SD card

`make flash` (`tools/flash-pluto-sd.py`) writes the last `make bundle` output
to the card over SSH.  It does not rebuild and does not reboot.

1. Refuse unless `build/sd` matches its manifest, the SSH files aside,
   `uEnv.txt` selects only bundle files, and the manifest names the current
   clean revision
2. Take a verified snapshot, as `make backup`
3. List what will be deleted, replaced and added; continue only on `yes`
4. Mount the card read-write, upload every file as `<name>.new`, then re-read
   each from the card with the page cache dropped and compare hashes
5. Rename the staged files into place, `uEnv.txt` then `BOOT.bin` last, and
   delete everything else on the card.  An SSH file that `build/sd` lacks
   stays ([`boot-chain.md`](boot-chain.md#ssh-access), "SSH access")
6. Remount read-only and require the card to hold exactly those files

The card must not already be mounted.  `--yes` (`FLASH_ARGS=--yes`) skips the
prompt.

If a flash is interrupted:

- Do not reboot; run `make flash` again, or restore the snapshot
- During step 4 the old files are untouched and still start the board.  During
  step 5 the card can pair the new kernel and tree with the old bitstream
  until the rename finishes
- If the power was cut in step 5, the board starts and the page may say that no
  decoder could be loaded: run `make flash` again
- The next `make flash` unmounts the card if the interrupted one left it
  mounted, leaves the half-written `.new` files out of the snapshot, and
  deletes them before it writes
- Tested on the board:
  [`measurements.md`](measurements.md#interrupted-flash-measurements)

## Reproducibility

The restructured build was checked against the artifacts deployed on the board
on 2026-09-07, which were built by hand in the earlier workspace.

| Artifact | Result |
|---|---|
| Bitstream | Configuration data identical.  7 bytes differ, all in the `.bit` header's build date and time.  Same timing (WNS +0.292 ns, WHS +0.045 ns) and utilization |
| `BOOT.bin` | Byte identical to the deployed image, SHA-256 `e66c18d8...`: bootgen drops the `.bit` header |
| Device tree | Byte identical, SHA-256 `980cd378...` |
| `uEnv.txt` | Byte identical, SHA-256 `277b11ce...`, when generated with the deployed kernel filename (`make uenv KERNEL_IMAGE=uImage-6.1-dfx2`) |
| Kernel config | Identical `.config` |
| Kernel image | Identical symbol map; all 55 differing bytes of the 13 MB image trace to the build date (banner, build-id note, initramfs cpio mtimes), when built from the same checkout path |
| Ramdisk | Vendor file, hash pinned |

The kernel comparison needed two controls.  The deployed kernel was built
without `KBUILD_BUILD_VERSION` or `KBUILD_BUILD_TIMESTAMP`, and Linux 6.1 then
builds `init/version.o` with an empty temporary banner; setting either variable
changes that banner's length and shifts every later symbol.  The comparison
build therefore left both unset, like the original.

`make kernel` itself pins the stamps to the kernel source commit, so repeated
builds are identical: a forced relink reproduced `uImage-plutosky` SHA-256
`71d150ec...` exactly.

### Second build host

`make bitstream` at commit `8dddcbd` on a second build host (2026-12-10),
against the release built from the same commit on the first:

| Artifact | Result |
|---|---|
| `null-v1` partial bitstream | Byte identical to the copy on the board, SHA-256 `abb72eb0...` |
| `fm-v1`, `spectrum-v1` partial bitstreams | Byte identical, SHA-256 `152f4bf6...` and `00edac2b...`; built 2026-12-21 with the same `BUILD_ID` |
| Static bitstream | Configuration data identical.  7 bytes differ, all in the `.bit` header's build date and time.  Same timing (WNS +0.407 ns, WHS +0.016 ns) and 16943 LUTs |

The kernel, built there on 2026-12-21, is byte identical to the one on the
card, SHA-256 `f453ce25...`.  `build` is a link to another disk on that host, so
the compiler sees a path outside the checkout; `make kernel` maps that path
too.  Without it, 0 checkout paths are left but the embedded source names are
shorter and the image differs.

### Kernel toolchain: Linaro GCC 7.3 -> Arm GCC 13.3

The results above were measured with Linaro GCC 7.3.  That compiler lacks
`-fmacro-prefix-map`, which the kernel adds only when the compiler supports it
(`third_party/adi-linux/Makefile`, `cc-option`), so absolute source paths from
`__FILE__` ended up in the image:

- the kernel reproduced byte for byte only from the same checkout path
- the build machine's checkout path shipped inside the kernel

The kernel now builds with Arm GNU Toolchain 13.3.rel1, which supports the
flag.  `make kernel` also passes `-ffile-prefix-map=<repo>/=` through
`KCFLAGS` and `KAFLAGS`: without it the absolute paths in `vmlinux` debug info
change the 20-byte ELF build-ID note, which is copied into `zImage`, so two
checkouts differed in exactly those bytes.  A second map covers the real
location of `build/` when it is a link.

Checked on 2026-10-09 with a clean `make fetch kernel`:

| Check | Result |
|---|---|
| Version banner | `arm-none-linux-gnueabihf-gcc (Arm GNU Toolchain 13.3.Rel1 (Build arm-13.24)) 13.3.1 20240614` |
| Checkout path in `Image` and `vmlinux` | 0 occurrences; `Image` had 486 with Linaro 7.3 |
| `uImage-plutosky` | SHA-256 `f88d7832...` (`zImage` `875dd208...`), replacing `71d150ec...` |
| Second checkout at another path | byte identical `zImage` and `uImage-plutosky` |
| `BOOT.bin` | still `e66c18d8...`: the new `objcopy` and `ld` wrap the FSBL identically |
| `make check-defconfig` | passes, defconfig unchanged |

New compiler warnings, none in this board's data path:

| Location | Warning | Assessment |
|---|---|---|
| `arch/arm/include/asm/memory.h`, inlined into `setup_arch` | `-Warray-bounds` on `virt_to_phys(__init_begin - 1)` (`arch/arm/kernel/setup.c`) | false positive: GCC 12+ treats a linker symbol as a sized array, so `- 1` reads as out of bounds |
| `kernel/workqueue.c`, 3 sites | `-Wint-to-pointer-cast` | GCC 13 gives the `WORK_STRUCT_*` enum a 64-bit type; the cast keeps the correct low 32 bits on ARM.  Upstream later reworked these constants |
| `drivers/staging/rtl8712/rtl871x_xmit.c` | `-Warray-bounds` | staging Wi-Fi driver, not used on this board |

Modules built later must use the same compiler and flags as the kernel.

Deployed 2026-10-10; passed the ten PLT-04 cold boots on 2026-10-13, with the
USB PHY reset fix.  See [`bring-up-log.md`](bring-up-log.md).

## DFX build

The design has one reconfigurable partition, the block design cell `rm`.
`make bitstream` builds it in three stages:

| Stage | Script | What it does |
|---|---|---|
| Static synthesis | `hw/plutosky/system_project.tcl` | ADI's project flow up to synthesis.  The `rm` cell holds `hw/ip/shell/rm_slot.v`, an empty module with the RM ports, so the static netlist does not depend on any module |
| Module synthesis | `hw/dfx/rm_synth.tcl` | one module, out of context, with `BUILD_ID` set to the first 8 hex digits of the commit |
| Static implementation | `hw/dfx/static_impl.tcl` | empties the `rm` cell, reads `null-v1` into it, applies `hw/dfx/pblock_rm.xdc`, places and routes, writes the full bitstream and the `null-v1` partial bitstream, then locks placement and routing of the static part and saves it |

Every other module is implemented by `hw/dfx/rm_impl.tcl` against the saved
static checkpoint (`make rm RM=<name>`), checked with `pr_verify` against
the static build's own configuration, and its partial bitstream is deleted
if that check fails.  Both implementation scripts stop with an error when a
net is unrouted or timing is not met.

Outputs in `build/dfx/`:

| File | Contents |
|---|---|
| `static/system_top.bit` | full bitstream: static design with `null-v1`; copied to `build/hw/` for `BOOT.bin` |
| `static/config_routed.dcp` | routed static design with `null-v1` |
| `static/static_locked.dcp` | locked static design with an empty partition: what modules are built against |
| `static/reports/` | timing, utilization (whole design and partition), routing status, DRC |
| `rm/<name>/synth.dcp`, `build_id.txt` | module netlist and the commit it was built from |
| `rm/<name>/<name>_partial.bit` | partial bitstream as Vivado writes it |
| `rm/<name>/<name>_partial.bit.bin` | the same converted by `bootgen` to the form the Linux FPGA manager loads on Zynq |
| `rm/<name>/<name>.dtbo` | the module's overlay, compiled from `sw/devicetree/overlays/<name>.dtso` |
| `manifest.json` | pairs the static build with its modules, below |

A partial bitstream is valid only on the exact static build it was
implemented against.  Building a module never rebuilds the static design by
itself, but anything that does (`make bitstream` after a shell change, or
`make clean`) makes every earlier partial bitstream unusable.

`build/dfx/manifest.json` (`tools/write-dfx-manifest.py`, BLD-05):

| Field | Source |
|---|---|
| `board`, `part` | fixed |
| `static.commit`, `clean`, `commit_time` | written by the static synthesis run; the same values the board reports through `axi_sysid` |
| `static.bitstream_sha256` | the full bitstream |
| `modules.<name>.name` | profile name used by the device service API: the build name with hyphens for underscores, such as `null-v1` |
| `modules.<name>.module_id`, `module_version`, `rm_abi` | the `MODULE_ID`, `MODULE_VERSION`, `ABI_MAJOR` and `ABI_MINOR` localparams of the module's top source |
| `modules.<name>.build_id`, `clean` | commit at module synthesis; `build_id` is what the module's `BUILD_ID` register reads |
| `modules.<name>.partial_sha256` | the `.bit.bin` file |
| `modules.<name>.overlay`, `overlay_sha256` | the `.dtbo` file |

`RMS="null_v1 <name>..."` selects the modules listed, on the command line
or in the environment.  The default is `null_v1` alone, except for
`make release`, which takes every module in `hw/dfx/rms.mk`.

Adding a module: put its RTL under `hw/ip/<name>/` with a top module named
`<name>` that has exactly the ports of `rm_slot.v`, a `BUILD_ID` parameter
and the four localparams above, then list its sources in `hw/dfx/rms.mk`.
Write its overlay as `sw/devicetree/overlays/<name>.dtso`, following
`null_v1.dtso`: `firmware-name` is `<name>_partial.bit.bin`.

### Release build

The static build ID and each module's `BUILD_ID` are the commit that was
checked out when that part was synthesized.  Make rebuilds when files
change, not when a commit is made, so after a commit a plain
`make bitstream` keeps the earlier IDs, and a build from a tree with
uncommitted changes carries the "not clean" flag.

`make release` produces a build whose IDs all name `HEAD`:

1. stops if the working tree has uncommitted changes
2. if the DFX manifest does not already name `HEAD` with every clean flag
   set and list every module in `RMS`, removes the Vivado project output
   and the module netlists, which forces synthesis of the static design
   and of every module in `RMS`
3. runs `make bitstream`, `make dfx-check` and `make bundle`
4. stops with an error unless the manifest now names `HEAD`

On a 16-thread desktop the first run takes about 27 minutes, kernel and root
filesystem included, and later ones about 17.

It does not flash.  Because step 2 gives a new static build, partial
bitstreams from before it no longer fit.  That is why `RMS` defaults to
every module here: a module left out would be missing from the card.

## Adding sources and IP

- top-level Verilog: add the file to the `adi_project_files` list in
  `hw/plutosky/system_project.tcl`
- module inside the block design: `add_files` in the block design script,
  then `create_bd_cell -type module -reference <mod>`.  The file must be in
  the project before the cell is created, and `adi_project_files` runs too
  late for that; `hw/plutosky/system_shell_bd.tcl` shows the pattern
- a second AXI4-Lite port on one cell: `shell_cpu_interconnect` in
  `system_shell_bd.tcl`.  `ad_cpu_interconnect` names the address segment
  after the cell, so it can map only one port per cell
- port names in a module used this way: avoid `data`, `valid`, `en` and
  `overflow` outside real AXI interfaces.  ADI's FIFO interface definitions
  claim such ports and Vivado then builds interfaces that do not exist
- packaged IP with registers: `ad_ip_instance`, `ad_connect`, then
  `ad_cpu_interconnect <addr> <name>` to place it in the PS address map, and
  `ad_cpu_interrupt ps-<n> mb-<n> <name>/irq` if it raises one

Custom IP belongs in `hw/ip/`, so the ADI submodule stays at its pinned commit.

## Checking a running Vivado build

Match the Vivado invocation, not the project name: `pgrep -f plutosky` matches
its own command line.

    pgrep -af "vivado.*system_project" | grep -v grep
    grep -E "^ERROR" hw/plutosky/plutosky_vivado.log
