# PlutoSky boot chain

How the board boots from SD, what each boot artifact is, where it comes from,
and the rules that keep kernel, device tree and bitstream consistent.

## Stages

| Stage | File on the SD FAT partition | Selected by | Source |
|---|---|---|---|
| FSBL and U-Boot | `BOOT.bin` | boot mode pins | vendor binaries, repackaged by `tools/make-boot.sh` |
| PL bitstream | inside `BOOT.bin` | FSBL loads it before U-Boot starts | `hw/plutosky/` |
| Kernel | `uImage-plutosky` | `kernel_image` in `uEnv.txt` | ADI Linux 6.1 + `sw/linux/patches/` + `sw/linux/plutosky_dfx_defconfig` |
| Device tree | `devicetree-plutosky.dtb` | `devicetree_image` | `sw/devicetree/plutosky.dts` |
| Root filesystem | `uramdisk-plutosky.image.gz` | `ramdisk_image` | ADI Buildroot + `sw/rootfs/`, holding the device service and the UI |
| Fallback root filesystem | `uramdisk.image.gz` | `run stockboot` at the U-Boot prompt | vendor binary, unmodified |
| Module files | `dfx-manifest.json`, `<name>_partial.bit.bin`, `<name>.dtbo` | read by the root filesystem at boot | the DFX build, see [`build.md`](build.md) |
| U-Boot environment | `uEnv.txt` | imported by U-Boot | vendor file with the three selectors above and the load limits `initrd_high` and `fdt_high` rewritten, and a `bootargs` and a `stockboot` line added |

`make bundle` produces this whole set in `build/sd/`.  Only the FSBL and U-Boot
are still vendor code on the normal boot path.

This differs from ADI's plutosdr-fw flow, which puts the kernel and bitstream
into a FIT image and keeps `boot.bin` to the FSBL and U-Boot.  The PlutoSky
vendor firmware boots from SD with separate files, and this project keeps that
layout.

U-Boot environment on this board: `bootcmd=run $modeboot`, `modeboot=sdboot`.
A QSPI fallback exists (`run qspiboot_verbose` reads a FIT image at offset
0x200000 of a 16 MiB W25Q128BV), but nothing in this project writes QSPI.

U-Boot only reads the card: it imports `uEnv.txt` and saves no environment
there.  No snapshot has held a `uboot.env`, and 19 logged boots show `Importing
environment from SD` with no save.  The vendor ramdisk's `fw_env.config` places
the environment in QSPI `mtd1`.  The card is written only by `make flash`.  The
one wedged SD controller followed hard resets during recovery (see
[`hardware-design.md`](hardware-design.md)); an interrupted U-Boot write, once
suspected, does not fit this evidence.

## BOOT.bin

Contains the FSBL, the PL bitstream and U-Boot, in that partition order.  The
FSBL and U-Boot are carved from the vendor `BOOT.bin`, whose SHA-256 is pinned
in `third_party/downloads.lock`:

| Payload | Source offset | Bytes | Load / entry |
|---|---|---|---|
| FSBL | `0x1700` | 98312 | `0x00000000` / `0x00000000` |
| U-Boot | `0x26af00` | 416660 | `0x04000000` / `0x04000000` |

Two packaging traps, both handled in `tools/make-boot.sh`:

- Given the raw FSBL binary as `[bootloader]`, bootgen reports success but
  writes `fsbl_length=0` into the boot header, which will not boot.  The FSBL
  is wrapped in an ARM ELF with one LOAD segment at address zero instead.  This
  adds only metadata; the FSBL code is unchanged.  The script checks the
  header field after packaging, because a successful bootgen run is not
  sufficient evidence.
- bootgen records partition file basenames in the image header, so the
  bitstream is staged as `system_top.bit` to keep the output reproducible.

A bad `BOOT.bin` leaves no U-Boot prompt, but the card stays rewritable from
another machine.  Keep the previous `BOOT.bin` available before replacing it.

## Kernel

Source: ADI Linux at `v6.1-23073-gf3da30df6004`, pinned as
`third_party/adi-linux`, with the patches in `sw/linux/patches/` applied.
The build exports the pinned commit into `build/linux-src`, applies the
patches there and builds out of tree, so the submodule stays clean.  The
release string is ADI's plus `-plutosky`.

| Patch | Change |
|---|---|
| `0001-of-remove-an-overlay-whose-apply-failed.patch` | `drivers/of/overlay.c`: the changeset list is set up before the apply, so removing an overlay whose phandle fixup failed no longer dereferences a null pointer.  `drivers/of/configfs.c`: a failed apply is reverted at once and the slot's `status` reads `unapplied` |
| `0002-fpga-mgr-keep-the-partial-flag-from-the-overlay.patch` | `drivers/fpga/fpga-mgr.c`: the manager's `flags` file is combined with the flags parsed from the overlay instead of replacing them, so `partial-fpga-config` in an overlay is honored |
| `0003-usb-chipidea-clean-up-when-the-phy-does-not-answer.patch` | `drivers/usb/chipidea/core.c`: a probe that fails because the PHY does not answer removes its ULPI device again, so the driver can be started a second time |

Toolchain: Arm GNU Toolchain 13.3.rel1 (GCC 13.3), chosen so no checkout path
is compiled into the image (see [`build.md`](build.md)).

The complete configuration is `sw/linux/plutosky_dfx_defconfig`, a
`savedefconfig` output.  A savedefconfig file is itself a valid minimal
`.config`, which is why the build copies it and runs `olddefconfig` rather than
adding a file to `arch/arm/configs`.  `make check-defconfig` confirms it is
stable.

Build stamps (`KBUILD_BUILD_TIMESTAMP`, user, host, version) and the uImage
header time are pinned to the kernel source commit, so rebuilding the same
inputs gives the same image.

`mkimage -C none` is correct: `zImage` is already self-decompressing.  Load and
entry are both `0x8000`.

### Options relative to ADI's zynq_pluto_defconfig

Platform options, needed by any PlutoSky kernel:

| Option | Why |
|---|---|
| `CONFIG_MMC`, `MMC_SDHCI`, `MMC_SDHCI_PLTFM`, `MMC_SDHCI_OF_ARASAN` | SD card support.  ADI's Pluto boots from QSPI and has no SD slot; without these the board cannot read its own boot medium |
| `CONFIG_MACB`, `CONFIG_REALTEK_PHY` | Ethernet: Cadence GEM plus the RTL8211F PHY |
| `# CONFIG_IPV6 is not set` | deliberately removed |
| `# CONFIG_RANDOM_TRUST_BOOTLOADER is not set` | deliberately removed |

DFX options:

| Option | Purpose |
|---|---|
| `CONFIG_FPGA_BRIDGE` | bridge abstraction |
| `CONFIG_FPGA_REGION` | region core |
| `CONFIG_OF_FPGA_REGION` | binds a region to a DT node, gives `fpga-full` |
| `CONFIG_OF_OVERLAY` | apply DT overlays at runtime |
| `CONFIG_OF_DYNAMIC` | add and remove DT nodes at runtime |
| `CONFIG_OF_RESOLVE` | resolve overlay phandles |
| `CONFIG_OF_CONFIGFS` | the `/sys/kernel/config` overlay interface |
| `CONFIG_XILINX_PR_DECOUPLER` | isolates a PR region during reconfiguration |
| `CONFIG_SPI_DYNAMIC` | pulled in by `OF_DYNAMIC` |
| `CONFIG_FPGA_MGR_DEBUG_FS` | `/sys/kernel/debug/fpga/fpga0/`: configuration readback through PCAP, so what landed in the fabric can be verified rather than inferred |

The FPGA manager itself was already in the platform configuration; the DFX
options add about 14 KB.

Memory options, for the recorder's ring ([`recorder.md`](recorder.md)):

| Option | Why |
|---|---|
| `CONFIG_VMSPLIT_2G` | 2 GB of addresses for the kernel, so all 1 GiB of RAM is low memory.  With the default 3 GB / 1 GB split the top 256 MiB is high memory, and a DMA pool may not span the two |
| `CONFIG_CMA_SIZE_MBYTES=640` | the DMA pool: the recorder's 512 MiB ring and 128 MiB for the pool's other users.  Was 256 |

### Memory layout

Since 2026-11-30.  The kernel places the pool at the top of memory; the
rest of the layout keeps that space free for it.

| Physical range | Size | Use | Set by |
|---|---|---|---|
| 0x00000000 to 0x17DFFFFF | 382 MiB | the kernel and its own memory; U-Boot leaves the ramdisk and device tree below 0x17E00000 | `UBOOT_LOAD_LIMIT` in the `Makefile`, written to `initrd_high` and `fdt_high` |
| 0x17E00000 to 0x17EFFFFF | 1 MiB | static spectrum rows, `no-map` | `plutosky.dts` |
| 0x17F00000 to 0x17FFFFFF | 1 MiB | module test frames for `make shell-test`, `no-map` | `plutosky.dts` |
| 0x18000000 to 0x3FFFFFFF | 640 MiB | DMA pool, lent to programs while no DMA buffer holds it | kernel config |

Before: the two regions at 0x2FE00000 and 0x2FF00000, a 256 MiB pool at
0x30000000, and U-Boot's limit at 0x20000000.  The service and
`make shell-test` read the regions' addresses from the running system, so
moving them changed only the device tree.

On the board, 2026-11-30, bundle `07ee19d`: the kernel log reads
`cma: Reserved 640 MiB at 0x18000000` and `HighMem empty`; `/proc/meminfo`
shows 1 GiB of low memory and no high memory; `make smoke`,
`make spectrum-test`, `make exit-test`, `make shell-test` and
`make capture-test` pass.

## Device tree

`sw/devicetree/plutosky.dts` is the vendor `devicetree.dtb` decompiled, plus
five edited lines.  No vendor DTS source exists.

| File | Role |
|---|---|
| `vendor-decompiled.dts` | pristine decompilation, reference only, never edited |
| `plutosky.dts` | working source |

`make check-dts` recompiles the pristine file and requires it to match the
vendor DTB byte for byte, so any difference in the output is attributable to
the edits alone.  The edits:

| Edit | Why |
|---|---|
| `en_agc-gpios` 66 -> 98 | match the fmcomms2 EMIO layout this design uses; inert in this kernel, fixed for consistency |
| `reset-gpios` 67 -> 100 | the AD9363 hardware reset; the wrong line leaves the chip unreset and calibration times out |
| `i2c@41600000` disabled | not implemented in this design |
| `mwipcore@43c00000` disabled | not implemented in this design |
| `adi,tx-attenuation-mdB` 10000 -> 89750 | both TX outputs start at the driver maximum of 89.75 dB; FDD mode keeps the TX chain powered, so 10 dB leaked the 2.4 GHz LO and any DDS output (RAD-05) |
| `adi,rx-synthesizer-frequency-hz` 2400 MHz -> 98 MHz, `adi,rf-rx-bandwidth-hz` 18 -> 22 MHz | the receiver starts on the whole FM band, with the center and bandwidth `fm-v1` sets (RAD-06).  The sample rate, 30.72 MSPS, and the automatic gain, `slow_attack`, are the vendor's |
| `usb-phy` removed from `usb@e0002000`, `phy0` disabled | the ChipIdea driver then creates the ULPI PHY itself and first pulses the PHY reset on `xlnx,phy-reset-gpio` (MIO 46); through `phy0` the PHY was never reset, and one cold boot came up with it misreporting ID and VBUS.  Needs `CONFIG_USB_ULPI`.  `dr_mode` stays `otg` |
| `reserved-memory/rm-egress-test@17f00000` added | 1 MiB at 0x17F00000 kept out of the kernel with `no-map`: the egress DMA writes frames there for `make shell-test`, before a driver owns that DMA.  See "Memory layout" |
| `reserved-memory/spectrum-frames@17e00000` added | 1 MiB at 0x17E00000, `no-map`: the static spectrum's DMA writes its rows there ([`static-spectrum.md`](static-spectrum.md)); the `spectrum-dma` node's second `reg` region |
| `fpga-full/rm-region` added | child FPGA region for the reconfigurable partition; `fpga-bridges` names the RM bridge.  RM overlays target it by path |
| `rm-bridge@44a10000` added, phandle 0x41 | the shell's bridge register for the `xlnx,pr-decoupler` driver, which decouples the RM around every load.  Clock `aclk` is FCLK0; `fclk-enable` keeps it running whatever the driver does |
| `shell-ctrl@44a00000`, `sysid@45000000`, `rm-egress-dma@7c440000` added | `generic-uio` devices for the service; the DMA node's second `reg` region is the frame memory above.  Interrupts SPI 54 and 55 (ps-10, ps-11) |

Nodes are disabled rather than deleted, so phandles keep their values and
re-enabling is a one-word edit.

New phandles continue after the highest vendor value, 0x40.

Compile without `-@`.  Decompiling discards labels, and `-@` builds
`__symbols__` from labels, so it would emit an empty node and silently break
overlays.  The vendor `__symbols__` node is carried through as literal data.

The tree declares `model = "FISH Ball PlutoSDR Rev.A (Z7020/AD9361)"`.  Deploy
it under its own filename and point `devicetree_image` at it; never overwrite
the vendor `devicetree.dtb` name.

## Root filesystem

`uramdisk-plutosky.image.gz`, built by `make rootfs` from ADI's Buildroot
(`third_party/adi-buildroot`, version 2023.02.5) and the external tree in
`sw/rootfs/`.  It is a RAM root: runtime changes do not persist.

| File in `sw/rootfs/` | Role |
|---|---|
| `configs/plutosky_defconfig` | package selection: busybox with ADI's configuration, dropbear, avahi, libiio with the local backend and its tools |
| `board/plutosky/post-build.sh` | installs the service and the UI into `/opt/plutosky`, sets the root login |
| `board/plutosky/rootfs-overlay/etc/plutosky.conf` | every appliance setting: link addresses, USB identity, service port, default profile |
| `board/plutosky/rootfs-overlay/etc/init.d/` | the start-up scripts below |

Start-up order, after Buildroot's own logging and device scripts:

| Script | Action |
|---|---|
| `S15watchdog` | feeds the hardware watchdog, so a stalled CPU resets the board |
| `S23usbgadget` | creates the USB gadget with one RNDIS network function |
| `S24usbrecover` | starts the USB driver again, which resets the PHY, when for 3 s the board has no USB device controller, acts as a host, or has a live link whose frame counter stands still ([`bring-up-log.md`](bring-up-log.md#2027-01-01-no-usb-network-after-a-bad-start-automatic-recovery)) |
| `S40network` | Buildroot's script: loopback |
| `S41usbnet` | gives `usb0` its fixed address and starts `udhcpd`, which hands the host one address |
| `S45sshkeys` | copies the SSH login keys and the host key from the SD card or the QSPI key store; see "SSH access" |
| `S50avahi-daemon`, `S50dropbear` | mDNS name and SSH |
| `S60plutosky` | mounts the SD card read-only, copies the module files and `manifest.json` to `/opt/plutosky`, unmounts, starts the device service on port 80 of the USB address and loopback, and starts it again if it dies or stops answering |

Not started, unlike the vendor ramdisk: `iiod`, the vendor web server, the
USB drive and serial functions, the firmware updater, Ethernet and Wi-Fi
configuration, and scripts from QSPI or from a USB stick.  Nothing mounts
QSPI read-write.

The root account takes its password from `ROOTFS_ROOT_PASSWORD` in `.env`;
with none the account is locked and only SSH key login works.

### SSH access

The web page needs no SSH; `make deploy`, `make flash` and the board tests do.
To set it up:

1. Set `SSH_PUBLIC_KEY` in `.env` to the path of your existing public key, or
   of several, one for each PC that should log in
2. Run `make release`, or `make ssh-setup` if `build/sd` is already built
3. Copy everything in `build/sd` to the SD card
4. Start the board, run `ssh root@192.168.2.1` and answer yes once

Two files in `build/sd` do this.  At each boot `S45sshkeys` reads them from
the card, and for one that is missing it tries the board's QSPI key store
(`mtd2`, jffs2).  Both are mounted read-only.

| Key | File on the SD card | Folder in the key store |
|---|---|---|
| Login keys, one per line | `authorized_keys` | `ssh/authorized_keys` |
| The board's host key | `ssh_host_key`, in OpenSSH format | `ssh/host_keys/`, in dropbear format |

- The board's host key is made once and kept in `.board_host_key` in the
  repository folder, which Git ignores, so deleting `build/` does not change it.
  In a new clone, first copy `ssh_host_key` from the card to `.board_host_key`
- `ssh_host_key` is a private key.  Give each board its own, and remove it
  before sharing `build/sd` or a card image
- `make flash` writes both files; one that `build/sd` lacks stays as it is on
  the card.  `make backup` copies them, so keep snapshots private
- With no host key in either place the board makes a new one at every boot, and
  SSH reports a changed host

To add a login key without a card reader, log in as `root` on the serial
console, which needs `ROOTFS_ROOT_PASSWORD`:

```sh
. /etc/plutosky.conf
mkdir -p /mnt/sd
mount -t vfat $SD_DEVICE /mnt/sd
echo '<public key>' >> /mnt/sd/authorized_keys
umount /mnt/sd
/etc/init.d/S45sshkeys start
```

### Fallback boot

The vendor ramdisk stays on the card.  At the U-Boot prompt on the serial
console (interrupt the 3 s countdown):

```text
run stockboot
```

This boots the same kernel and device tree with `uramdisk.image.gz`.  The
device service is then not started at boot; `make deploy` installs it as
before.

## Runtime DFX interfaces

Verified on hardware 2026-09-07:

| Interface | State |
|---|---|
| `/sys/class/fpga_manager/fpga0/` | present, exposes `firmware`, `flags`, `state` |
| `/sys/kernel/config/device-tree/overlays/` | present and empty, the idle state |
| `/sys/firmware/devicetree/base/__symbols__` | present, so overlays can resolve phandles |
| `/sys/class/fpga_region/region0` | bound to the `fpga-full` node |

Overlay use: `mkdir` a directory under `overlays/` to create a slot, write the
compiled `.dtbo` into its `dtbo` file to apply it, `rmdir` to remove it.  When
the overlay targets an FPGA region, that write also loads the bitstream,
unbinds departing drivers and probes new ones in order.

`generic-uio` nodes bind to `uio_pdrv_genirq` only when the kernel command
line names them: `uio_pdrv_genirq.of_id=generic-uio`.  U-Boot's built-in
`bootargs` lacks it, so the generated `uEnv.txt` sets `bootargs` to the
built-in value plus that option (`KERNEL_BOOTARGS` in the `Makefile`).

Loading a module (`make load-rm RM=<name>`, `tools/load-rm.py`):

| Step | Action |
|---|---|
| 1 | refuse unless the local partial and overlay match the DFX manifest and the board's `axi_sysid` commit and clean flag equal the manifest's static build |
| 2 | copy both files to `/lib/firmware` and compare hashes on the board |
| 3 | remove the overlay of the module loaded before, after setting `RM_RESET`.  A slot whose apply failed has no RM device; the tool refuses it, since `rmdir` of it faults a kernel without patch 0001 |
| 4 | set the manager's `flags` to 1 and check it, apply the overlay in slot `rm`, set `flags` back to 0 (see "Partial loads and the manager's `flags`" in [`hardware-design.md`](hardware-design.md#partial-loads-and-the-managers-flags)) |
| 5 | require manager state `operating` and the RM device `44a20000.rm` |
| 6 | release `RM_RESET`, compare `MAGIC`, `ABI_VERSION`, `MODULE_ID` and `BUILD_ID` with the manifest, put the RM back in reset |

`/lib/firmware` is in RAM, so files are copied for every load.  The overlay
also adds the RM window as a `generic-uio` device, interrupt SPI 53 (ps-9).
