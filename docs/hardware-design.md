# PlutoSky hardware design

The PL design in `hw/plutosky/`: target part, structure, board-specific
configuration, address map, GPIO contract and hardware safety rules.

Build commands are in [`build.md`](build.md); the boot chain and device tree are
in [`boot-chain.md`](boot-chain.md).

## Target part

The board fits an `xc7z020clg400-2`.  Evidence, strongest first:

| Evidence | Source |
|---|---|
| The vendor XDC constrains pins U18, U19, V18, N18 | clg225 is a 15x15 grid (rows A-R, columns 1-15) so those pins cannot exist; clg400 is 20x20 |
| Vivado reports 53200 LUTs, 106400 FF, 140 BRAM, 125 IOB | 7z020 values; a 7z010 would be 17600 / 35200 / 60 |
| JTAG `get_hw_devices` returns `xc7z020_1` | IDCODE 0x23727093 |
| Package top marking `XC7Z020` over `CLG400ABX2529` | read 2026-10-05; device and package as above, date code 2025 week 29 |
| `PART="xc7z020clg400-2"` | `sysdef.xml` inside the vendor `system_top.xsa` |
| Vendor block diagram names `XC7Z020-2CLG400I` | "Functional framework" image on the vendor product page |
| The vendor bitstream programs successfully | configuration logic rejects an IDCODE mismatch |

Package geometry was checked against the BSDL files shipped with Vivado.

The `-2` speed grade is the weakest link.  Both sources for it are vendor
statements, and the same product page also names the wrong RF chip (AD9361).
The fitted part cannot confirm it:

- speed grade is a binning attribute; `-1` and `-2` share one JTAG IDCODE
- AMD dropped the speed and temperature line from the Zynq-7000 top marking
  in 2017 (XCN16014); it is now readable only through the 2D barcode lookup
- the `I` suffix is the industrial temperature range; Vivado uses the same
  `-2` timing models for every temperature grade

If the fitted part were `-1`, timing analysis would be optimistic.  Re-timing
the deployed routed design with `-1` models on 2026-10-05:

| Clock | WNS at `-2` | WNS at `-1` | Failing endpoints at `-1` |
|---|---|---|---|
| `clk_fpga_0`, 100 MHz | +0.841 ns | -1.013 ns | 26 |
| `rx_clk`, 4 ns constraint | +0.292 ns | -0.475 ns | 85 |

The `clk_fpga_0` failures are one `axi_ad9361` path, `up_wdata` to the DAC
`up_timer`, with 85 % of its delay in routing.  `rx_clk` is constrained at the
interface maximum; at 30.72 MSPS in 2R2T the interface clock is about 123 MHz.

Do not copy the part from ADI upstream: `projects/pluto/system_project.tcl`
targets `xc7z010clg225-1`, a different die, package and speed grade.

## RF transceiver

The fitted RFIC is an AD9363, identified from the package marking on
2026-07-26.  Device tree model strings (`Z7020/AD9361`), the `adi,ad9361`
compatible, the `ad9361-phy` IIO device and ADI's `axi_ad9361` core all name
the AD936x family, not the fitted part: one driver and one HDL core serve the
AD9361, AD9363 and AD9364.  The vendor sells SKUs with either chip.

| Parameter | AD9363, datasheet guaranteed |
|---|---|
| Tuning range | 325 MHz to 3.8 GHz |
| Channel bandwidth | up to 20 MHz |
| Channels | 2 RX, 2 TX |

The driver can tune outside that range.  FM broadcast reception at 88 to 108
MHz has worked on this board, which shows useful operation there but not
datasheet-grade performance.

The device tree names the chip `adi,ad9361`, so the driver applies the AD9361's
limits, not the AD9363's: `adi,ad9363a` would clamp the analog bandwidth to 20
MHz.  Measured on this board with `make radio-limits`
([`measurements.md`](measurements.md#radio-limits-measurements), "Radio limits
measurements"):

| Parameter | Measured, this board |
|---|---|
| Tuning | 70 MHz to 6 GHz: every point locked, no calibration errors |
| Sample rate | 61.44 MSPS in 2R2T: PN9 bit exact on the LVDS pins for 15 minutes, one delay step of margin |
| Analog bandwidth | 56 MHz setting: 39 MHz within 1 dB, 49 MHz within 3 dB |
| Temperature at 61.44 MSPS | AD9363 about 31 C, Zynq about 56 C, flat after 15 minutes |

Not yet measured: sensitivity, image rejection and spurs across the wide
band, which need a tone from TX to RX through a cable; see "Planned" in
[`verification.md`](verification.md#planned).

### TX state at boot

Version 1 is receive only, but the TX chain is not off when the kernel comes
up.  State after a cold boot, and once the device service has started:

| Item | State | Set by |
|---|---|---|
| ENSM | `fdd`, so the TX chain stays powered | `adi,frequency-division-duplex-mode-enable` |
| TX LO | 2400 MHz, powered by the driver default, then powered down | the device service at start (`sw/service/hw_board_radio.c`), which refuses to start if it does not read back as down |
| TX attenuation | 89.75 dB on both outputs, the driver maximum | `adi,tx-attenuation-mdB` |
| TX1 DDS | silent | `adi,axi-dds-default-scale = <0x00>` |

Until the service starts, the LO leaks at that attenuation; output power has not
been measured.  RAD-05 is met by the service.  See
[`bring-up-log.md`](bring-up-log.md#2026-10-04-tx-left-active), 2026-10-04.

### TX power amplifier variant

The vendor sells the board with and without a TX power amplifier.  Its block
diagram places a PA after the balun on TX1 and TX2, none on RX.  This board is
believed to be the variant without the PA; not yet confirmed.  A PA board has
extra parts between the RFIC and the TX SMA connectors that the RX paths lack.

| Vendor measurement at 2.4 GHz | Maximum output |
|---|---|
| With PA | 18 dBm |
| PA bypassed | 7.1 dBm |
| ADALM-PLUTO, for reference | 4.9 dBm |

On a PA board the LO leakage above sees about 11 dB more gain.  How the PA is
enabled or bypassed is not documented; the header's `PTT OUT (5V)` pin is a
likely related control.

Linux cannot tell whether a PA is fitted.  Read-only checks on 2026-10-05
found nothing configured to control one:

| Possible control | State |
|---|---|
| Device tree | no PA, PTT or GPO entries |
| Linux GPIO | only `led0` and the AD9363 `reset` claimed |
| Vendor init scripts | nothing PA related |
| AD9363 GPO pins | unconfigured: no manual mode, none slaved to TX |
| AD9363 AuxDACs | both disabled; the 306 mV readback is the driver floor, not an output |

A PA wired to a fixed supply with no enable would look the same, so only
inspecting the TX paths settles it.  An over-the-air or cabled TX-to-RX
comparison cannot resolve 11 dB against RX gain calibration error, and a
cabled test needs at least 30 dB of attenuation.

## Lineage

The design is based on ADI's `fmcomms2/zc702`, not on `pluto`.  Two independent
signals place the vendor design in the fmcomms2 lineage:

- `fmcomms2/zc702/system_bd.tcl` sets `ADC_INIT_DELAY 23`, the exact value in
  the vendor XSA
- the vendor design instantiates `util_rfifo`, `util_wfifo`, `util_clkdiv` and
  `util_tdd_sync`, which fmcomms2 uses and `pluto` does not

`pluto` also uses the wrong interface mode.  In `library/axi_ad9361/axi_ad9361.v`,
`CMOS_OR_LVDS_N == 1` selects the CMOS interface and `0` selects LVDS.  `pluto`
sets 1; this board is LVDS.

## Source files

| File | Origin | Role |
|---|---|---|
| `system_ps_bd.tcl` | authored | carrier: PS7 configuration, clocks, resets, interrupt concat, SPI and GPIO wiring |
| `system_datapath_bd.tcl` | ADI `fmcomms2_bd.tcl`, verbatim under a provenance header | AD936x receive and transmit datapath |
| `system_shell_bd.tcl` | authored | static shell: sample tee, CDC FIFO, gates, decoupler, egress DMA, `axi_sysid` and the placeholder for the reconfigurable partition; see [`static-shell.md`](static-shell.md) |
| `system_bd.tcl` | authored | sources the three above and applies three `axi_ad9361` overrides |
| `system_project.tcl` | authored | creates the project, fixes the part, lists source files, runs synthesis only; implementation is the DFX flow in `hw/dfx/`, see [`build.md`](build.md) |
| `system_top.v` | vendor, unmodified | synthesis top level, instantiates the BD wrapper and `ad_iobuf` |
| `system_constr.xdc` | authored | 53 package pins and `rx_clk` timing; see "Pin constraints" |
| `Makefile` | authored | IP library dependencies and rebuild triggers for ADI's project make |

The carrier and datapath split is the load-bearing idea: everything that knows
about this PCB lives in `system_ps_bd.tcl`, so the datapath stays identical to
upstream and can be diffed against it.

The project lives outside the ADI tree and finds it through `ADI_HDL_DIR`,
which ADI's `adi_env.tcl` honors.  Custom IP goes in `hw/ip/`, so the pinned
upstream checkout stays clean.

### The three overrides in system_bd.tcl

    ad_ip_parameter axi_ad9361 CONFIG.CMOS_OR_LVDS_N 0   ;# LVDS, not CMOS
    ad_ip_parameter axi_ad9361 CONFIG.MODE_1R1T 0        ;# 2R2T, full AD9363
    ad_ip_parameter axi_ad9361 CONFIG.ADC_INIT_DELAY 23  ;# this board's traces

## Pin constraints

The pins in `system_constr.xdc` come from the board schematic, sheets 3 and 7
of `doc/schematics/fishball7020.pdf` in the `F5OEO/tezuka_fw` repository.  The
I/O standards and the 4 ns `rx_clk` follow ADI's fmcomms2 projects, which use
the same LVDS interface.

- All pins match the vendor's Vivado project except one: `CTRL_IN2` is on R14,
  where the vendor's constraints name L17, a pin the schematic leaves
  unconnected.  Nothing uses `CTRL_IN2`, so this has no effect today and is
  not tested on hardware
- The vendor's `CLOCK_DEDICATED_ROUTE FALSE` on the receive clock is not
  needed: U18 is a clock-capable pin and the clock takes the dedicated route

## PS7 configuration provenance

Every `PCW_` value in `system_ps_bd.tcl` was extracted from the vendor
hand-off: `system.hwh` inside `system_top.xsa`, instance `sys_ps7`, 937
parameters.

Differences from ADI's pluto project that would break this board if copied:

| Setting | ADI pluto | PlutoSky |
|---|---|---|
| Package | clg225 | clg400 |
| Bank 0 voltage | LVCMOS 1.8V | LVCMOS 3.3V |
| DDR bus width | 16 bit (512 MB) | 32 bit (1 GB) |
| DDR board delays | 0.241, 0.240 | 0.537, 0.442, 0.464, 0.521 |
| DQS to clock delays | 0.048, 0.050 | 0.217, 0.133, 0.089, 0.248 |
| UART1 | MIO 12..13 | MIO 8..9 |
| USB0 reset | MIO 52 | MIO 46 |
| EMIO GPIO width | 18 | 64 |
| IRQ_F2P_MODE | REVERSE | DIRECT |

Both boards use the same DDR chip (MT41K256M16 RE-125) but in different counts.
The board delays are PCB trace properties, not tunables: another board's
values give DDR that may pass a quick test and corrupt data under load.
`IRQ_F2P_MODE` silently remaps which PL interrupt reaches which PS IRQ.

`FCLK_CLK1` must stay at 200 MHz: `IDELAYCTRL` needs a precise 200 MHz
reference to calibrate the taps that align the LVDS receive data.

## Address map

| Address | Peripheral | Linux driver |
|---|---|---|
| 0x79020000 | `axi_ad9361` ADC half | `cf_axi_adc` |
| 0x79024000 | `axi_ad9361` DDS half | `cf_axi_dds` |
| 0x7C400000 | `axi_ad9361_adc_dma` | `dma-axi-dmac` |
| 0x7C420000 | `axi_ad9361_dac_dma` | `dma-axi-dmac` |
| 0x44A00000 | `shell_ctrl` | UIO, `shell-ctrl` |
| 0x44A10000 | bridge register | `xlnx,pr-decoupler` FPGA bridge |
| 0x44A20000 | RM window | UIO, from the loaded module's overlay |
| 0x45000000 | `axi_sysid` | UIO, `sysid` |
| 0x7C440000 | `axi_rm_egress_dma` | UIO, `rm-egress-dma`, with the frame memory |
| 0x44A30000 | spectrum shell registers | UIO, `spectrum-shell` |
| 0x44A40000 | spectrum window | UIO, `spectrum-window` |
| 0x7C460000 | spectrum DMA | UIO, `spectrum-dma`, with its frame memory |
| 0x44A50000 | `capture_counters` ([`recorder.md`](recorder.md)) | UIO, `capture-counters` |

The first four match the radio addresses the vendor firmware used.  The rest
belong to the static shell ([`static-shell.md`](static-shell.md)), the always-on
spectrum ([`static-spectrum.md`](static-spectrum.md)) and the recorder.

PL interrupts: ps-13 ADC DMA, ps-12 DAC DMA, ps-11 egress DMA, ps-10
`shell_ctrl`, ps-9 RM, ps-8 spectrum DMA.

Memory ports: HP1 ADC DMA, HP2 DAC DMA, HP0 egress DMA, HP3 spectrum DMA.

The vendor device tree also declared two nodes this design does not implement;
see "Three different PL designs" below.

## AD9363 control GPIOs

Not memory mapped.  These reach the AD9363 through the PS EMIO GPIO block, and
the bit assignment is part of the interface contract between this design and
the device tree.  `system_top.v` inherits ADI's fmcomms2 layout, not Pluto's.

| Signal | EMIO bit | Linux line | Package pin |
|---|---|---|---|
| `gpio_status[7:0]` | 32 to 39 | 86 to 93 | L20 L19 K19 T14 P15 M20 M19 N20 |
| `gpio_ctl[3:0]` | 40 to 43 | 94 to 97 | J19 K14 R14 J20 |
| `gpio_en_agc` | 44 | 98 | P20 |
| `gpio_sync` | 45 | 99 | T19 |
| `gpio_resetb` | 46 | 100 | R19 |
| `enable` | 47 | 101 | T15 |
| `txnrx` | 48 | 102 | P18 |

EMIO starts at Linux GPIO 54, so EMIO bit 46 is line 100.  `gpiochip0` has base
906, so sysfs paths need 906 plus the line number while libgpiod takes the line
number directly.

`enable` and `txnrx` are not in the `ad_iobuf`; they come from `gpio_o[47]` and
`gpio_o[48]` into `axi_ad9361` as `up_enable` and `up_txnrx`, with
`gpio_i[48:47]` looped back.  With SPI ENSM control the driver forces the state
over SPI, so the device tree does not need to claim them.

EMIO bits 0 to 31 go to `gpio_bd`, an internal wire with no ports, so they are
optimized away.  Bits 49 and 50 carry `gpio_muxout_rx` and `gpio_muxout_tx`,
also unported.

A device tree naming the wrong lines does not fail loudly: `ad9361_reset` drives
whatever GPIO it is given and returns success without checking, so the radio
reaches charge-pump calibration and times out there.  See
[`bring-up-log.md`](bring-up-log.md#2026-09-07-ad9363-reset-gpio-fix),
2026-09-07.

## Dropped from the ZC702 carrier

| Block | Why |
|---|---|
| HDMI, SPDIF audio | ZC702 carrier peripherals with no counterpart on this board |
| `axi_iic` | The vendor example top level exposes no IIC ports.  The shipped vendor bitstream did contain one; its device tree node is disabled instead (see below) |

## Three different PL designs

| Design | Source | Contains |
|---|---|---|
| Shipped vendor firmware | bitstream inside the vendor `BOOT.bin`, no source available | AD936x datapath plus `axi_iic` and a MathWorks HDL Coder core |
| Vendor example | vendor `AD936X_PS/system_top.xsa` | AD936x datapath only |
| This project | `hw/plutosky/` | the same datapath, plus the static shell with its reconfigurable partition, the always-on spectrum and the capture counters |

In the datapath, the vendor example and this project differ by one module type:
the vendor uses `smartconnect`, this project uses `axi_interconnect` (ADI's
default on Zynq-7000 for resource and timing reasons).  All 14 functional
modules match.

The vendor device tree describes the shipped firmware, not the example design:

| Address | Node | Shipped bitstream | This project | Now |
|---|---|---|---|---|
| 0x41600000 | i2c | yes, probe succeeded | no | disabled in the device tree |
| 0x43c00000 | mwipcore | unknown | no | disabled in the device tree |
| 0x79020000 | cf-ad9361-lpc | yes | yes | `cf_axi_adc` bound |
| 0x79024000 | cf-ad9361-dds-core-lpc | yes | yes | `cf_axi_dds` bound |
| 0x7c400000 | dma | yes | yes | `dma-axi-dmac` bound |
| 0x7c420000 | dma | yes | yes | `dma-axi-dmac` bound |

`mwipcore` reports compatible `mathworks,mwipcore-axi4lite-v1.00`, which needs
MathWorks' own kernel driver; nothing binds to it.  Adding `axi_iic` back would
not resolve the mismatch, because the MathWorks core cannot be reproduced.

A bound driver proves the hardware exists, because probe reads registers.  An
unbound node proves nothing either way: a device tree describes, it does not
detect.

## Resource use and timing

Whole design, Vivado 2023.2.  The current build has `null-v1` in the partition:

| Metric | First build, 2026-09-07 | Release `1ed4d8d`, 2026-12-26 |
|---|---|---|
| Contents | radio datapath only | datapath, static shell, always-on spectrum, capture counters |
| Setup slack (WNS) | +0.292 ns | +0.404 ns |
| Hold slack (WHS) | +0.045 ns | +0.011 ns |
| Slice LUTs, of 53200 | 11658 (21.9%) | 16950 (31.9%) |
| Slice registers, of 106400 | 19908 (18.7%) | 29757 (28.0%) |
| Block RAM, of 140 | 8.5 (6.1%) | 38 (27.1%) |
| DSPs, of 220 | 28 (12.7%) | 38 (17.3%) |
| Bonded IOB, of 125 | 53 | 53 |

Compressed bitstreams of that release:

| Bitstream | Size |
|---|---|
| Full | 2.23 MB |
| `null-v1` partial | 0.50 MB |
| `spectrum-v1` partial | 1.06 MB |
| `fm-v1` partial | 1.03 MB |

What the static shell added, from the placed design of 2026-11-12:

| Cell | LUTs | Registers | Block RAM |
|---|---|---|---|
| `rm_shell` | 484 | 866 | 0 |
| `rm` (`null-v1`) | 500 | 785 | 0 |
| `rm_ingress_cdc` | 56 | 78 | 0 |
| `axi_rm_egress_dma` | 462 | 653 | 1 |
| `axi_sysid_0` and `rom_sys_0` | 159 | 235 | 0 |

Slack differs from run to run with placement; hold slack is thin in every build
so far.  The partition's floorplan is in [`static-shell.md`](static-shell.md).

## Loading bitstreams safely

PL configuration is volatile.  The FSBL reloads the bitstream from `BOOT.bin` on
every reset, so a power cycle always restores whichever design is packaged
there.

| Path | When it is safe |
|---|---|
| JTAG from Vivado Hardware Manager | Only at a U-Boot prompt, before any driver binds to a PL address |
| Linux FPGA manager over PCAP | After unbinding every driver on a PL address (the address map table above, not only the obvious two) |
| Repackaging `BOOT.bin` | Always; this is the persistent route and the one in use |

Never program over JTAG under running Linux.  The Zynq PS-PL interface has no
bus timeout, so a driver read to a PL address with no responder stalls the CPU
forever.  This hung the board twice during bring-up, and reprogramming a good
bitstream afterwards does not rescue it because the stalled transaction never
retires.  A configured PL with an interconnect returns a decode error instead.

The FPGA manager path is the one DFX needs, since partial bitstreams load only
over PCAP.  Convert a `.bit` with
`bootgen -image x.bif -arch zynq -process_bitstream bin`.

### Partial loads and the manager's `flags`

ADI's unpatched kernel ignores an overlay's `partial-fpga-config` property:
`fpga_mgr_firmware_load` in `drivers/fpga/fpga-mgr.c` replaces the flags parsed
from the overlay with the manager's sysfs `flags` value, which is 0 after boot.
The partial image is then loaded as a full one:

- `zynq-fpga` pulses `PROG_B`, which erases the whole PL, static shell included
- the partial image cannot restart the PL, so the driver times out waiting for
  `PCFG_DONE` and the overlay fails with `-110`
- the next access to any PL address stalls the CPU (see above)

Patch 0002 in `sw/linux/patches/` combines the two values, so the kernel built
here honors the overlay.  The device service and `make load-rm` still set the
flag, which keeps a load safe on an unpatched kernel:

| Step | Action |
|---|---|
| 1 | `echo 1 > /sys/class/fpga_manager/fpga0/flags` (`FPGA_MGR_PARTIAL_RECONFIG`) |
| 2 | read `flags` back; refuse to load unless it reads `1` |
| 3 | apply the RM overlay; this loads the partial image |
| 4 | `echo 0 > /sys/class/fpga_manager/fpga0/flags`, also when step 3 fails |

Checked on the board with `null-v1`:

| Kernel | `flags` | Result |
|---|---|---|
| unpatched, 2026-11-13 | 0 | overlay fails with `-110`, `PCFG_DONE` cleared, the static shell no longer answers |
| unpatched, 2026-11-13 | 1 | loads; `make smoke` and `make shell-test` pass |
| patched, 2026-11-15 | 0 | loads as a partial image, static design untouched |

`PCFG_DONE` (devcfg `INT_STS`, 0xF800700C bit 2) cannot be cleared while the PL
is configured: a write of 1 leaves it set.  A `PCFG_DONE` timeout therefore
means that the PL lost its configuration, or that a partial image failed its
checksum (next section).

Patch 0001 reverts an overlay whose apply failed.  Without it, `rmdir` of that
overlay's directory faults the kernel.  Reset the PS instead, for example with
the kernel's own restart sequence through `devmem`, while an SSH session still
responds:

    devmem 0xF8000008 32 0xDF0D    # unlock SLCR
    # clear bits 27:24 of 0xF8000258, then:
    devmem 0xF8000200 32 1         # PS software reset

### Errors during a partial load

What the PS sees when the configuration logic refuses a partial image, read from
devcfg every few milliseconds on the board, 2027-01-01:

| Partial image | `PCFG_INIT` (`STATUS`, 0xF8007014 bit 4) | `PCFG_DONE` | Kernel |
|---|---|---|---|
| good | 1 | 1 | loaded |
| another device's IDCODE | 0 until the next load | 1 | reports it as loaded |
| wrong last checksum | 0 until the next load | 0 until the next load | `PCFG_DONE` timeout after 2.5 s, the overlay fails with `-110` and is reverted |

- After a wrong checksum the static design and Linux run on, and the next
  partial image loads: no reset is needed
- `STATUS` bit 8 (`PSS_GTS_CFG_B`) is low for the same time, which by its name
  puts the PL's outputs in high impedance.  Reception does not suffer
  ([`measurements.md`](measurements.md#failed-switch-measurements)); changing the
  radio's settings in that time is not tested
- Our partial images are compressed and carry the last checksum after all frame
  data, so frames are already active when an error is found.  A checksum per
  frame cannot be combined with compression (UG909, "Partial BIT File
  Integrity")
- UG909 calls a full bitstream the only completely safe recovery from damaged
  frames.  The service loads a partial one, and checks the file's hash before
  every load, so only damage between the file and the FPGA is left

## Recovering a hung board

1. Symptom: no ping, no serial console, the board absent from `lsusb`.  The PS
   is hung.  The FT2232 stays enumerated because the DEBUG cable powers it, so
   JTAG and the console UART still exist.
2. Vivado Hardware Manager cannot reset the PS; it only drives PL
   configuration.  Use `xsdb` from Vivado's `bin`:

       connect
       targets
       targets 1
       rst -system

   `rst` acts on a selected target, hence the second `targets`.  Close the
   target in Vivado first, since only one client can own the cable.
3. From a live U-Boot prompt, `reset` does the same.
4. A power cycle always works and loses nothing, since no flash is written.

Hard resets during recovery once left the SD host controller wedged
(`sdhci_set_clock: Timeout to wait cmd & data inhibit`, `MMC: 0 busy timeout`),
preceded by `bad MBR sector signature` values that changed between reads.
Values that change between reads mean unstable reads, not a corrupt partition
table.  A PS reset cleared the controller and the card was undamaged.

## Debug interface

The DEBUG USB-C port carries JTAG and the PS console on one FT2232HL: channel A
is JTAG, channel B is UART1 at 115200 8N1.  The other USB-C port is the PS USB
OTG gadget providing the RNDIS network.

Either USB-C port powers the board on its own.  On one front-panel port of a
desktop that was not enough, and the USB network froze every few seconds; see
[`bring-up-log.md`](bring-up-log.md#2026-12-31-usb-network-frozen-after-a-cold-boot-automatic-recovery),
2026-12-31.  The vendor diagram also shows a
`5V IN/OUT` pin on the expansion header; it has not been tried as an input.

### OTG port and USB PHY

| Item | Fact |
|---|---|
| PHY | SMSC USB3320 over ULPI, ID `0x0424/0x0007` |
| PHY reset | MIO 46, active low; pulsed by the ChipIdea driver (`xlnx,phy-reset-gpio`) |
| VBUS | the board's own 5 V appears on the OTG port's VBUS, so a running board always sees VBUS valid, cable or not |
| ID | reads 1 with no cable; whether a device attached through a USB-C cable pulls it low is untested |
| Role | `dr_mode = "otg"`; device mode is chosen on every boot so far |

Without the reset pulse the PHY once came up reporting ID 0 and no VBUS, and the
controller started in host mode with no network.  See
[`bring-up-log.md`](bring-up-log.md#2026-10-13-usb-phy-reset-fix-ten-cold-boots-on-the-gcc-133-kernel),
2026-10-13.  Host mode on this port is untested.

A short loss of the PHY's 60 MHz clock (MIO 36) can stop the controller while
Linux still reads `configured`.  A PHY that does not answer as the ChipIdea driver
starts leaves no controller at all.  `S24usbrecover` detects both, and host
mode, and starts the driver again.  See
[`bring-up-log.md`](bring-up-log.md#2027-01-01-no-usb-network-after-a-bad-start-automatic-recovery),
2027-01-01.

The FT2232HL reports `Manufacturer: Digilent`, so Vivado's shipped cable udev
rules match with no custom rule.  Install the cable drivers before plugging in,
since udev rules apply only at device-add time.  When `hw_server` opens the
target it detaches `ftdi_sio` from interface `.0`; the resulting
`device disconnected` line in dmesg is expected.

Select `xc7z020_1` before programming.  The chain also lists `arm_dap_0`, the
ARM debug port, which cannot accept a bitstream.

## Open items

- Speed grade `-2` is vendor stated, not verified, and the routing tested at
  `-1` on 2026-10-05 fails (see "Target part").  Implementing for `-1` would
  hold on either grade.  The design has run on hardware at 61.44 MSPS
  with a bit-exact PN check for 15 minutes, which is evidence but not a
  temperature or voltage margin test.
- PA variant of this board not confirmed; see "TX power amplifier variant".
- `Performance_Explore` has no effect: `system_project.tcl` sets it after
  `adi_project_run` has already launched the runs.  Moving the line before
  `adi_project_run` changes the bitstream, so it is a separate, verified change.
- The schematic supplies FPGA banks 34 and 35 and the radio's interface with
  1.8 V.  The radio allows that, but UG471 requires 2.5 V for `LVDS_25`
  outputs and for the internal termination of its inputs, and these banks have
  no 1.8 V LVDS.  The board has no termination resistors to use instead.
  Measured 2026-12-26 at 61.44 MSPS, both directions pass over a similar
  window, 4 to 5 of the radio's delay steps, and raising the radio's LVDS level
  from 150 to 450 mV does not widen it.  Margin over temperature is unknown.
- No device tree is generated from this project's XSA.  The hand-edited vendor
  tree works; a generated one would carry node coverage and interrupt numbering
  by construction.
- TX LO is powered from kernel start until the device service powers it down;
  see "TX state at boot".
