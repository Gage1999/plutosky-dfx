# PlutoSky build system

How every SD card artifact is built from this repository, what is pinned, and
how reproducibility was verified.

## Inputs

| Input | Pinned by | Notes |
|---|---|---|
| ADI HDL | submodule `third_party/adi-hdl` at `065c8f186` | IP library builds inside it; ADI's `.gitignore` covers the output |
| ADI Linux | submodule `third_party/adi-linux` at `v6.1-23073-gf3da30df6004` | built out of tree into `build/linux` |
| Vendor `BOOT.bin`, `uramdisk.image.gz`, `uEnv.txt`, `devicetree.dtb` | SHA-256 in `third_party/downloads.lock` | OpenSourceSDRLab repository at a pinned commit |
| Linaro GCC 7.3.1 2018.05 | SHA-256 in `third_party/downloads.lock` | same tarball and hash ADI's buildroot uses; fetched from Arm, which hosts Linaro's legacy toolchains since `releases.linaro.org` was retired |
| Vivado | 2023.2, required by ADI's `adi_env.tcl` | a different version prompts IP upgrades |
| `dtc`, `mkimage` | host packages | `mkimage` path overridable with `MKIMAGE` |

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
| `PLUTO_HOST` | SSH host or alias for the board, for `make backup`, `make flash` and `make smoke` |
| `BACKUP_DIR` | where `make backup` and `make flash` write SD snapshots |

## Targets

| Target | Output | Notes |
|---|---|---|
| `make fetch` | `build/downloads/` | hash-verified downloads |
| `make bitstream` | `build/hw/system_top.bit`, `build/hw/system_top.xsa` | runs ADI's project make in `hw/plutosky/`, which builds the needed IP first |
| `make boot` | `build/boot/BOOT.bin` | `tools/make-boot.sh`: vendor FSBL and U-Boot plus the bitstream |
| `make kernel` | `build/kernel/uImage-plutosky` | from `sw/linux/plutosky_dfx_defconfig` |
| `make dtb` | `build/dt/devicetree-plutosky.dtb` | from `sw/devicetree/plutosky.dts` |
| `make uenv` | `build/uenv/uEnv.txt` | vendor `uEnv.txt` with `kernel_image` and `devicetree_image` set from `KERNEL_IMAGE` and `DTB_IMAGE` |
| `make bundle` | `build/sd/` | `BOOT.bin`, kernel, device tree, ramdisk, `uEnv.txt` and `manifest.json`; the directory is emptied first |
| `make check` | none | `check-dts` and `check-defconfig`, see `verification.md` |
| `make reports` | `build/hw/reports/` | utilization and timing from the built project |
| `make backup` | `$BACKUP_DIR/pluto-sd/<stamp>/` | read-only SD snapshot over SSH; mounts the card read-only for the run if it is not mounted |
| `make flash` | the board's SD card | backs up, then replaces the whole card with `build/sd`; see below |
| `make smoke` | none | on-board checks over SSH, see `verification.md` |

Vivado writes its project output in place under `hw/plutosky/`, as ADI's flow
expects; all of it is gitignored.  `make bitstream` always defers to ADI's
make, which decides what to rebuild.  Other targets rebuild only when their
inputs change:

- `boot` and `bundle` re-run ADI's make when a file in `hw/plutosky/` or the
  `third_party/adi-hdl` pin is newer than `build/hw/system_top.bit`
- `kernel` rebuilds when the defconfig or the `third_party/adi-linux` pin
  changes
- `uenv` regenerates on every run, so `KERNEL_IMAGE` and `DTB_IMAGE` given on
  the command line take effect, but the file is replaced only when its content
  changes

`build/sd/manifest.json` records the SHA-256 of each bundle file and of the
bitstream, plus the repo and submodule revisions, so a card traces back to its
sources.

## Flashing the SD card

`make flash` (`tools/flash-pluto-sd.py`) writes the last `make bundle` output
to the card over SSH.  It does not rebuild and does not reboot.

1. Refuse unless `build/sd` matches its manifest, `uEnv.txt` selects only
   bundle files, and the manifest names the current clean revision
2. Take a verified snapshot, as `make backup`
3. List what will be deleted, replaced and added; continue only on `yes`
4. Mount the card read-write, upload every file as `<name>.new`, then re-read
   each from the card with the page cache dropped and compare hashes
5. Rename the staged files into place, `uEnv.txt` then `BOOT.bin` last, and
   delete everything else on the card
6. Remount read-only and require the card to hold exactly the bundle plus
   `manifest.json`

The card must not already be mounted.  `--yes` (`FLASH_ARGS=--yes`) skips the
prompt.  A cut between steps 4 and 5 leaves the old files bootable; a cut
during step 5 can pair the new kernel and tree with the old bitstream until
the rename finishes.  After a failure, do not reboot: rerun `make flash` or
restore the snapshot.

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

### Known limitation: checkout path in the kernel

Linaro GCC 7.3 lacks `-fmacro-prefix-map`, which the kernel adds only when the
compiler supports it (`third_party/adi-linux/Makefile`, `cc-option`).  Absolute
source paths from `__FILE__` therefore end up in the image.  Consequences:

- the kernel reproduces byte for byte only from the same checkout path
- the build machine's checkout path ships inside the kernel

A GCC 8 or newer toolchain removes both.  It is deferred so the current kernel
stays equivalent to the one verified on hardware; switching needs a new
hardware verification pass.

## Adding sources and IP

- top-level Verilog: add the file to the `adi_project_files` list in
  `hw/plutosky/system_project.tcl`
- module inside the block design: `create_bd_cell -type module -reference <mod>`,
  with the file still in the project list
- packaged IP with registers: `ad_ip_instance`, `ad_connect`, then
  `ad_cpu_interconnect <addr> <name>` to place it in the PS address map, and
  `ad_cpu_interrupt ps-<n> mb-<n> <name>/irq` if it raises one

Custom IP belongs in `hw/ip/`, so the ADI submodule stays at its pinned commit.

## Checking a running Vivado build

Match the Vivado invocation, not the project name: `pgrep -f plutosky` matches
its own command line.

    pgrep -af "vivado.*system_project" | grep -v grep
    grep -E "^ERROR" hw/plutosky/plutosky_vivado.log
