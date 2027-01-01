# PlutoSky bring-up log

Dated engineering record of board bring-up: what changed, what failed, the root
cause and how each result was verified.  Newest first.

## 2027-01-01: no USB network after a bad start, automatic recovery

### Failure: the USB driver gives up after one try

The start without a USB network on 2026-12-31 looked like the fault of
[2026-10-13](#2026-10-13-usb-phy-reset-fix-ten-cold-boots-on-the-gcc-133-kernel).
The registers and the driver say it was another one:

| | 2026-10-13 | 2026-12-31 |
|---|---|---|
| `OTGSC` | `0x01001020` | `0x00001020` |
| ID interrupt (`OTGSC` bit 24) | on: the driver runs, as a host | off |
| Controller in `/sys/class/udc` | yes, `not attached` | none |

With no controller listed, the ChipIdea driver had not started.  It allows the
PHY 2 ms for each ULPI access, and when one is missed its probe fails and is
not tried again.  The kernel log of that start was not saved, so this is
inferred.

Taking a PHY signal away before Linux starts, with the pin's multiplexer set
from U-Boot, gives the same picture:

| Start | Driver | Controller | `PORTSC` | `OTGSC` |
|---|---|---|---|---|
| 2026-12-31 | not started | none | `0x8C000004` | `0x00001020` |
| clock (MIO 36) away | `unable to init phy: -110` | none | `0x8C000004` | `0x002D0F20` |
| `DIR` (MIO 29) away | `failed to register ULPI interface`, -110 | none | `0x8C000004` | `0x002D2F20` |

`OTGSC` differs, so the cause on 2026-12-31 is not one of these two exactly.

### Fix: start the driver again

Starting the driver again repeats the PHY reset.  Three parts were needed:

| Part | Why |
|---|---|
| `S24usbrecover` | starts the driver again when the board has no controller, acts as a host, has no gadget bound, or when a live link stops |
| kernel patch 0003 | a failed probe left its ULPI device registered: the second try failed with -17 and the kernel then crashed |
| `S23usbgadget stop` removes `usb0` | `usb0` kept a pointer to the removed controller, and the next `ifconfig usb0` crashed the kernel |

The frozen link of 2026-12-31 is repaired the same way now.  Unbinding and
binding the gadget alone did not help when the clock was away during the
repair: the host saw no disconnect and did not ask for the device again.

Kernel and root filesystem started from the board's memory, faults made on
purpose:

| Fault | Result |
|---|---|
| clock away from before Linux starts until 27 s after | 7 clean failures, then the network is back; the page answers 9 s after the clock |
| `DIR` away, the same, until 13 s after | back; the page answers 3 s after the signal |
| PHY told to ground its ID pin: the controller starts as `EHCI Host Controller`, as on 2026-10-13 | back after 4 s |
| clock away for 6 s and 11 s on a live link | back within 4 s after the clock |
| driver unbound | back after 4 s |
| controller frozen by clock glitches of a few ms | 2 of 2 back, network away 5.6 and 6.7 s |
| front-panel port, OTG cable alone for 90 s | 17 freezes, the first 16 repaired; each time the link froze again within about 2 s |

The 17th repair was cut off: the DEBUG cable went in and the board lost power,
as twice on 2026-12-31.  This time the host logged `over-current condition` on
the front-panel port in that moment.  It agrees with the supply being at fault
there, and the board should not be used on that port.  The start after it was
good.

Release `38f11e5` on the SD card, the same day:

- `make board-test` with `--deploy`: 13 of 13
- The release started from the card with the clock away: 7 clean failures, then
  the page answers 7 s after the clock
- Live link without the clock for 6 s and 11 s, driver unbound, host mode, PHY
  silent for 8 s: all repaired

When the controller goes away by itself, removing `usb0` afterwards logs three
kernel warnings (`sysfs group ... not found for kobject 'usb0'`).  The network
works after them.

Limits:

- The real fault was seen once and was not reproduced: that its PHY answers
  after a reset is likely, not shown
- A PHY that never answers leaves the board without a USB network.  The driver
  is then started again about every 4 s, and the DEBUG console works
- A board on the DEBUG cable alone reads ID 1, so it is left alone

## 2026-12-31: USB network frozen after a cold boot, automatic recovery

### Failure: the link stops while Linux reports it up

One cold boot on release `1ed4d8d`: the OTG cable went in first, the DEBUG
cable about 6 s after the build host had found the USB device.  The host got
its DHCP lease and 3 packets, then only receive errors, about 330 per second.
Over the serial console Linux, the service and `usb0` were up, the gadget read
`configured` and the kernel log had no USB error.

| State | `PORTSC` (`0xE0002184`) | `USBSTS` | Controller interrupts |
|---|---|---|---|
| frozen | `0x88000A05` | `0x00000080` | count stopped at 97 |
| good boot | `0x88000205` | `0x00000080` | count rises |

The controller did not notice the OTG cable being unplugged either.  This is
not the fault of 2026-10-13: there the controller started in host mode.

Unbinding the gadget from the controller and binding it again, over the serial
console, brought the network back with no reboot.

### Reproduction: a short loss of the PHY's clock

The USB3320 PHY gives the controller its 60 MHz clock on MIO 36.  Switching
that pin's multiplexer away from USB and back within a few milliseconds, with
traffic on the link, 31 times:

| Outcome | Times |
|---|---|
| controller stuck for good | 2 |
| 44 or 45 receive errors on the host, then the link runs on | 26 |
| the host sees a disconnect and connects again | 3 |

- A stuck controller has the register values of the failed boot, the gadget
  reads `configured`, and unbinding and binding it is the cure.  Its frame
  counter, `FRINDEX`, stands still; it was not read during the failed boot
- One difference: in both stuck cases the host saw a disconnect at the cut.
  At the failed boot it saw errors and no disconnect until the cable was pulled
- Did not give this state: the clock away for 6 s, which recovers when it
  returns; a PHY reset pulse; the PHY put in low power mode; short cuts of the
  `DIR` and `NXT` lines, 7 each

### Cause: the host port the board was powered from

A short disturbance of the PHY's clock is enough to stop the controller.  At
first nothing tried would trigger it:

- 23 warm reboots and 10 cold boots
- 77 module loads, 30 gain changes and 9 service restarts on the OTG cable's
  power alone
- moving the plug and the board by hand, and connecting the DEBUG cable five
  times while the board ran

Later the same day it came back by itself on the same front-panel USB-A port of
the build host, and repeated about every 5 s.  All on release `467f2a1`:

| Host port | Cables | Freezes |
|---|---|---|
| front panel USB-A | OTG and DEBUG | none in over 80 min |
| front panel USB-A | OTG alone | 6 in 30 s, the first 4.4 s after the count began |
| back USB-A | the same OTG cable alone | none in 30 s, nor in 4 power cuts and starts after it |
| back USB-C | a USB-C cable alone | none in 42 s |

- The DEBUG cable also powers the board.  Connecting it stopped the freezes at
  once, and taking it out brought them back within 0.3 s, so the port's
  supply is the likely cause and not its data lines.  The port's voltage was
  not measured
- A lower sample rate (2.5 MSPS for 30.72 MSPS) and a device charging on the
  port beside it made no difference
- The failed boot used the same port with the OTG cable alone, so the same
  cause is likely there
- Twice the board lost power as the DEBUG cable went in.  After one of those
  starts there was no USB network at all, and `OTGSC` read `0x00001020`.
  Cutting the power cured it.  See
  [2027-01-01](#2027-01-01-no-usb-network-after-a-bad-start-automatic-recovery)

Use a port on the back of a desktop, or connect both cables.

### Fix: the board restarts the link itself

`S24usbrecover` (`42de33c`) reads the gadget state and `FRINDEX` once a second.
On a live link the host advances `FRINDEX` 8000 times a second, even with no
traffic.  When the state is `configured` and the counter has not moved for 3 s,
it logs the event to syslog, then unbinds and binds the gadget.  Since
[2027-01-01](#2027-01-01-no-usb-network-after-a-bad-start-automatic-recovery) it
starts the USB driver again instead.

| Check | Result |
|---|---|
| controller stuck on purpose with the clock cut | 6 of 6 recovered, 2 of them on the release; network away 5.6 to 8.9 s |
| clock away for 15 s | the board runs on; link back 0.5 s after the clock |
| OTG cable unplugged for 25 s, DEBUG cable in | no restart: the state reads `suspended` |
| module loads, gain changes, service restarts | no restart |

Limits:

- A stream or recording in progress is cut
- A controller that stops before the link reaches `configured` is not seen
- On a port that keeps causing the freeze the link is restarted over and over

## 2026-10-13: USB PHY reset fix, ten cold boots on the GCC 13.3 kernel

### Failure: no network after a cold boot

First PLT-04 run on the GCC 13.3 kernel (`1025e23`): boots 1 to 7 passed,
boot 8 failed.  Linux booted to the login prompt, but the build host never saw
the board's USB device, so SSH timed out.  The console showed the ChipIdea
controller starting as `EHCI Host Controller`, which no earlier boot had done
(0 in the 2026-10-04 and 2026-10-10 console logs).

`OTGSC` (`0xE00021A4`) read over the console, compared with later boots:

| State | `OTGSC` | `ID` | VBUS valid (`AVV`, `ASV`, `BSV`) | UDC |
|---|---|---|---|---|
| boot 8, OTG cable in | `0x01001020` | 0 | 0, 0, 0 (`BSE` = 1) | `not attached` |
| good boot, OTG cable in | `0x09200F20` | 1 | 1, 1, 1 | `configured` |
| DEBUG cable only, no OTG cable | `0x09200F20` | 1 | 1, 1, 1 | `suspended` |

The board feeds its own 5 V onto the OTG port's VBUS, so a running board always
sees VBUS, and ID reads 1 with no cable.  Boot 8's reading of no VBUS and ID 0
was therefore wrong: the USB3320 PHY came up misreporting, and the driver chose
host mode from it.  Ruled out:

- a late or loose OTG cable: the cable was confirmed seated, and an OTG cable
  plugged in 90 s after boot gave a normal link
- the toolchain change: the cause below is the same in the Linaro kernel and
  in ADI's `zynq_pluto_defconfig`

### Cause: the PHY was never reset

The ChipIdea driver pulses the PHY reset on `xlnx,phy-reset-gpio` (MIO 46)
only in `ci_hdrc_create_ulpi_phy` (`drivers/usb/chipidea/core.c`).  That code
needs `CONFIG_USB_ULPI`, which was off, and runs only when the device tree
gives no `usb-phy`.  U-Boot does not touch USB either, so the PHY relied on
its own power-on state.

### Fix

| Commit | Change |
|---|---|
| `46fa35d` | `CONFIG_NOP_USB_XCEIV` and `CONFIG_USB_ULPI`, as in `xilinx_zynq_defconfig`.  This alone bound the `ulpi-phy` driver, which initialises the PHY over ULPI but does not reset it |
| `034baf3` | `usb-phy` removed from `usb@e0002000` and `phy0` disabled, so the ChipIdea driver creates the PHY and pulses the reset first.  `dr_mode` stays `otg` |

On boot, `/sys/kernel/debug/gpio` shows `gpio-952 (ulpi resetb) out hi` and
dmesg shows `Found SMSC USB3320 ULPI transceiver` and `ULPI integrity check:
passed`.

### Ten cold boots

Bundle `034baf3`, pre-flash snapshot `20261013T023142Z-s2vwjbi7`.  Each cycle
unplugged both USB-C cables for about 10 s, then plugged in DEBUG, then OTG.

| Check | Result |
|---|---|
| `make smoke` records | 10 of 10 pass, 02:51 to 03:00 UTC, `build/cold-boot-ulpi.jsonl` |
| Fresh boot | `uptime_s` 10 at every run |
| PHY reset | `ulpi resetb` claimed every boot; `OTGSC` `0x09200F20` or `0x09202F20` (ID 1, VBUS valid; bit 13 is a timer status bit) |
| Console log | `ULPI integrity check: passed` and `AD936x Rev 0 successfully initialized` every boot; no `EHCI Host`, oops, panic, calibration timeout or deferred probe |
| TX attenuation | -89.75 dB on both channels every boot |

PLT-04 is met on this kernel.  The evidence for the PHY fault is weak at this
sample size: it was seen once in about 18 cold boots, and a board with no fix
would pass ten in a row about 56% of the time.  The build host's USB hub
reports per-port power switching but does not cut VBUS (`uhubctl` turned the
ports off and the board stayed up), so a long unattended run needs a hub that
really switches power, or a relay.

## 2026-10-10: GCC 13.3 kernel deployed, warm boot verified

`make flash` wrote the bundle from `1025e23`, the first kernel built with Arm
GNU Toolchain 13.3.rel1 (see [`build.md`](build.md)).  Pre-flash snapshot
`20261010T024249Z-jru93tjx` verified.  Only `uImage-plutosky` (`f88d7832...`)
and `manifest.json` changed; `BOOT.bin`, device tree, `uEnv.txt` and ramdisk
were byte identical.

Warm `reboot` over SSH with the console logged from the build host:

| Check | Result |
|---|---|
| `/proc/version` | `arm-none-linux-gnueabihf-gcc (Arm GNU Toolchain 13.3.Rel1 ...) 13.3.1` |
| `make smoke` at 19 s uptime | PASS: 4 IIO devices, PRBS 4/4, loopback 2000156 Hz SNR 58.2 dB, DFX 3/3 |
| DFX interfaces | `fpga0`, `region0`, ConfigFS overlays directory present |
| TX attenuation | -89.75 dB on both channels |
| Console and dmesg | `AD936x Rev 0 successfully initialized`, both `cf_axi` cores; no oops, panic, warning or deferred probe |

`uname -v` matches the Linaro kernel because the build stamp is pinned to the
source commit; only `/proc/version` names the compiler.

Not yet done: ten cold boots for PLT-04 on this kernel binary.  PLT-04 stays
met on the Linaro 7.3 kernel until they pass.

## 2026-10-05: first make flash deployment

`make bundle` at `c0b25f9` re-ran Vivado because `system_bd.tcl` and
`system_ps_bd.tcl` were newer than the bitstream; both differ from the
deployed sources only in comments.

| Artifact | Result |
|---|---|
| Timing | WNS +0.292 ns, WHS +0.045 ns, as before |
| `system_top.bit` | SHA-256 `cf0be800...` against `875c538d...`; only the `.bit` header date differs, which bootgen drops |
| Bundle files | all byte identical to the `fc794f6` deployment: `BOOT.bin` `e66c18d8...`, kernel `71d150ec...`, device tree `9109b807...`, `uEnv.txt` `b8ba4a0a...` |

`make flash` then replaced the card contents, its first use on hardware.  The
pre-flash snapshot `20261005T035616Z` verified.  Every boot file was unchanged;
the flash deleted `uImage-6.1-dfx2` and a `System Volume Information`
directory and added `manifest.json`.  The final read-only check found exactly
the bundle on the card.

Verified after a warm `reboot`: `make smoke` passes all four steps.  A warm
reboot does not reset the AD9363, so this adds no cold boot to PLT-04; the boot
files are the ones that passed the ten cold boots.

This is the Linaro GCC 7.3 baseline ahead of the kernel toolchain change.

## 2026-10-04: ten cold boots, Phase 0 complete

PLT-04 run on the 2026-10-04 bundle (`fc794f6`): ten consecutive power
cycles, each by unplugging the DEBUG USB-C, which powers the board, for about
10 s.

| Check | Result |
|---|---|
| `make smoke` records | 10 of 10 pass on all four steps, 23:12 to 23:22 UTC |
| Fresh boot | `uptime_s` 10 to 19 s at each run |
| Kernel | `6.1.0-23073-gf3da30df6004 #1` every run |
| Console log | 10 `Linux version` banners, 10 `AD936x Rev 0 successfully initialized`, both `cf_axi` cores every boot; no calibration timeout, deferred probe, oops or panic |
| TX attenuation | printed after each run by the run loop; -89.750000 dB on both channels confirmed on the final boot |

The console port reappears about a second after power returns, so the U-Boot
banner is missing from one or two boots in the log; every kernel boot was
captured in full.  The earlier warm `reboot` is kept apart and not counted.

With this, every Phase 0 exit criterion is met.

## 2026-10-04: TX left active

Found while writing the smoke test: the board had transmitted since the
2026-09-07 loopback check.

| Item | State found |
|---|---|
| ENSM | `fdd`, so the TX chain is always powered |
| TX LO | 2400 MHz, not powered down |
| TX attenuation | 10 dB on both channels, from `adi,tx-attenuation-mdB` |
| TX1 DDS | 2.000186 MHz complex tone at 0.25 FS, left on by the manual loopback check |

At a fresh boot the DDS is silent (`adi,axi-dds-default-scale = <0x00>`), but
the 2.4 GHz LO still leaks at 10 dB attenuation.  Output power was not
measured.

Changes:

- the TX1 tone was zeroed and both TX outputs set to 89.75 dB live; a reboot
  undoes the live attenuation until the new tree is deployed
- `adi,tx-attenuation-mdB` 10000 -> 89750 in `sw/devicetree/plutosky.dts`;
  built DTB SHA-256 `9109b807...`, not yet deployed
- `tools/smoke-test.py` mutes TX during the loopback step and always leaves
  the DDS scales at 0

Deployed the same day as the full `make bundle` set from `fc794f6`: new
device tree, and `uImage-plutosky` replacing `uImage-6.1-dfx2`.  The two
kernels share source, config and compiler; they differ in build stamps and
embedded source paths, so this was the reproducible kernel's first boot.

Verified after a warm `reboot` with the console attached:

- U-Boot read `uImage-plutosky` and `devicetree-plutosky.dtb`; the banner
  reads `plutosky@build` `#1`
- `AD936x Rev 0 successfully initialized`, both `cf_axi` cores probed, no
  calibration timeout or deferred probe
- `make smoke`: all four steps pass, tone 2000157 Hz, 0.250 FS, SNR 57.0 dB
- `out_voltage0_hardwaregain` and `out_voltage1_hardwaregain` read
  -89.750000 dB with no manual setup

A warm reboot resets the PS but not the AD9363, so it does not count toward
the ten cold boots of PLT-04.

Remaining for RAD-05: TX LO powerdown needs a boot-time writer, which the
vendor ramdisk only offers from QSPI (forbidden by PLT-07), so it waits for
the Phase 2 service or a source-built root filesystem.

## 2026-09-27: repository restructure

The work below was done in a scratch workspace inside ADI's plutosdr-fw tree
with prose build recipes.  It moved into this repository with pinned
submodules, hash-locked downloads and `make` targets.  Reproduction results are
in [`build.md`](build.md).

## 2026-09-07: first locally built PL design deployed

`BOOT.bin` repackaged with the vendor FSBL and U-Boot plus the bitstream from
`hw/plutosky/`, and booted from SD.  First persistent PL change on this board.
No QSPI write at any point; the vendor image was kept for rollback.

Residual risks flagged before deployment, and how each resolved on hardware:

| Risk | Result |
|---|---|
| Linux hangs on PL addresses | No hang.  Earlier hangs happened with an empty PL, where AXI transactions never return; a configured PL returns a decode error.  The prediction held |
| Interrupt numbering (`IRQ_F2P_MODE DIRECT`, DMAs on `ps-13` and `ps-12`) | Correct: both `axi_dmac` instances bind and transfers complete; a mismatch would stall them |
| IP versions differ from the vendor bitstream | Accepted: `ADI AIM (10.03. )` and `CF_AXI_DDS_DDS MASTER (9.02.b)` against the vendor `9.01.b`; both drivers probed |

A hazard not on that list did bite: the AD9363 control GPIOs, below.

Verified end to end (procedures in [`verification.md`](verification.md)):

- AD9363 internal digital loopback: a 2 MHz DDS tone returned at +1.9997 MHz,
  108.3 dB over the noise floor, at exactly the requested 0.25 of full scale.
  This covers `util_upack2`, `axi_ad9361` in both directions, `util_cpack2`,
  `axi_dmac` and the HP ports into DDR
- PN checker `In Sync : OK` on all four channels with RX PRBS injection, which
  validates the LVDS interface and `ADC_INIT_DELAY 23` bit for bit

### Packaging failure caught by verification

The first `BOOT.bin` candidate passed the raw FSBL binary to bootgen.  Bootgen
reported success and emitted a correctly sized FSBL partition, but the boot
header held `fsbl_length=0` and `fsbl_total_length=0`.  It was never installed.
The fix wraps the FSBL bytes in an ELF (see [`boot-chain.md`](boot-chain.md)),
and `tools/make-boot.sh` now checks the header field on every build.  Lesson: a
successful tool exit is not verification.

## 2026-09-07: AD9363 reset GPIO fix

Symptom with the new bitstream and the vendor device tree:

    ad9361 spi0.0: Calibration TIMEOUT (0x244, 0x80)
    ad9361: probe of spi0.0 failed with error -110
    platform 79020000.cf-ad9361-lpc: deferred probe pending
    platform 79024000.cf-ad9361-dds-core-lpc: deferred probe pending

`0x244` is `REG_RX_CAL_STATUS` and `0x80` is `CP_CAL_VALID`: RX charge-pump
calibration.  The vendor device tree carried Pluto's EMIO assignment while this
design uses ADI's fmcomms2 assignment:

| Signal | Pluto | fmcomms2 and this design | EMIO bit |
|---|---|---|---|
| `en_agc` | 66 | 98 | 44 |
| `sync` | not declared | 99 | 45 |
| `reset` | 67 | 100 | 46 |
| `enable` | not declared | 101 | 47 |
| `txnrx` | not declared | 102 | 48 |

Root cause: `ad9361_reset` drives whatever GPIO the device tree names and
returns success without checking anything is connected, so the chip was never
reset and calibration ran from an unknown power-on state.  SPI worked
throughout, which is why probe reached calibration and why the failure did not
look like a wiring problem.

Fix: `reset-gpios` 67 -> 100 and `en_agc-gpios` 66 -> 98 in
`sw/devicetree/plutosky.dts`.  Removing `reset-gpios` is not a fix: the SPI
soft-reset fallback returns `-ENODEV` on purpose, and its comment states a
hardware reset GPIO is required.  `en_agc-gpios` is inert in this kernel (no
lookup exists in `drivers/iio/adc/ad9361*.c`) and was corrected for
consistency.

Verified after reboot:

- clean probe, no calibration timeout and no deferred probes
- `gpioinfo gpiochip0` shows line 100 as `"reset" output [used]`, lines 66 and
  67 back to unused inputs
- all four IIO devices enumerate: `ad9361-phy`, `xadc`, `cf-ad9361-lpc`,
  `cf-ad9361-dds-core-lpc`

## 2026-09-07: device tree nodes for absent PL disabled

`i2c@41600000` and `mwipcore@43c00000` set to `status = "disabled"` so no driver
probes addresses this design does not implement.  Verified: neither address
appears in `/sys/bus/platform/devices/`, no `xiic-i2c` probe in dmesg, and the
rest of the system boots unchanged including the `axi_ad9361` cores and the DFX
stack.  This removed the address-map hazard blocking a Linux boot against the
new bitstream.

## 2026-09-07: FPGA manager debugfs kernel

One option added to the DFX kernel: `CONFIG_FPGA_MGR_DEBUG_FS=y`.  The
savedefconfig diff was exactly one line, since `CONFIG_FPGA` and
`CONFIG_DEBUG_FS` were already set.  Gives `/sys/kernel/debug/fpga/fpga0/` with
configuration readback through PCAP.  The path is `fpga`, not `fpga_manager`.
Readback can be refused if the bitstream disabled it.  Verified: boots, debugfs
entry present.

## 2026-09-06: PL design reproduced from source

Scripted Vivado project built from ADI's fmcomms2 datapath plus a PS7 carrier
extracted from the vendor hand-off.  0 errors, timing met at WNS +0.293 ns.
Module comparison against the vendor example XSA: all 14 functional modules
match; the only difference is `axi_interconnect` in place of `smartconnect`.

## 2026-07-29: Linux 6.1 DFX kernel

The vendor Linux 5.15 kernel has no available source or config.  A Linux 6.1
kernel was built from ADI's tree starting from the running PlutoSky
configuration, and booted with the vendor `BOOT.bin`, device tree and ramdisk.

A control build with no DFX options was kept, so the DFX delta could be stated
exactly: the FPGA region, bridge, overlay and PR decoupler options listed in
[`boot-chain.md`](boot-chain.md), costing about 14 KB.

Verified: AD9363 and IIO, ADI DMA, SD storage and USB RNDIS operational;
`/sys/kernel/config/device-tree/overlays` present; the vendor `fpga-full` node
binds as `/sys/class/fpga_region/region0`.

Kernel identity is by checksum, not size: two different builds in this series
came out byte-identical in size.

## 2026-07-26: vendor firmware baseline

The original vendor SD firmware booted by loading its files manually in U-Boot:
Linux 5.15.0, Buildroot 2023.02.5, `AD936x Rev 0 successfully initialized`,
ADI ADC and DDS cores at `0x79020000` and `0x79024000`, USB network up.  The
vendor `uEnv.txt` sets `bootcmd=run $modeboot` without defining `modeboot`, so
the bundle depends on U-Boot's built-in default for automatic boot.
