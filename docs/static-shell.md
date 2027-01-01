# Static shell control

Register block and behavior for the static side of the
reconfigurable partition: stream gates, RM reset, decoupler and counters.

Status: accepted 2026-11-12; implemented in `hw/ip/shell/`, simulated
([`verification.md`](verification.md)) and wired into the block design around
the reconfigurable partition.  Run on the board with `make shell-test` on
2026-11-12, first with `null-v1` instantiated directly and then on the DFX-built
bitstream: registers, frames through the egress DMA, counters and a framing
error pass.  Interrupts and a forced close inside a frame are not yet tested on
the board.  The decisions are listed at the end.  The RM's own registers are in
[`rm-interface.md`](rm-interface.md); this document covers everything that file
calls "static".

## Terms

| Term | Meaning |
|---|---|
| Shell | the static design: everything that is not replaced by a partial bitstream |
| Gate | static logic on a stream that software can open or close |
| Decoupler | static logic that cuts the control port and interrupt off from the partition and answers in its place |
| Bridge | the Linux name for a decoupler: an FPGA region closes its bridges before programming and reopens them afterwards |
| Coupled | the decoupler passes traffic through to the RM |

## Facts this design rests on

| Fact | Source |
|---|---|
| The kernel has `CONFIG_FPGA_BRIDGE` and `CONFIG_XILINX_PR_DECOUPLER` | `sw/linux/plutosky_dfx_defconfig` |
| That bridge driver uses one register: offset 0, write 1 to decouple, write 0 to couple; a nonzero read means decoupled.  It needs a clock named `aclk` | `drivers/fpga/xilinx-pr-decoupler.c` in the pinned kernel |
| An FPGA region decouples its bridges, programs, then couples them again without asking anyone | Linux FPGA region framework |
| Xilinx's DFX AXI Shutdown Manager can answer a blocked access with SLVERR, DECERR, OKAY or backpressure.  It has no parameter for the read data value and no access counter | its `component.xml` in Vivado 2023.2 |
| That IP's source is encrypted, so it cannot run in `make sim` | its `hdl/` directory |
| `axi_dmac` with a stream source treats the programmed length as an upper limit: `TLAST` ends a transfer early, and it then stops accepting until the next transfer is queued | ADI `axi_dmac` documentation in the pinned HDL |
| Used addresses: 0x79020000, 0x7C400000, 0x7C420000.  The vendor device tree also names 0x41600000 and 0x43C00000 (disabled) | [`hardware-design.md`](hardware-design.md) |
| Used PL interrupts: ps-12 and ps-13 of 16 | `system_datapath_bd.tcl` |
| The PS7 init code holds no writes for the HP ports already in use (HP1, HP2), so enabling HP0 needs nothing from the vendor FSBL | `ps7_init.c` generated for this design: its AFI sections are empty |
| ADI's `axi_sysid` ROM generator stamps the wall-clock build time into the ROM | `sysid_gen_sys_init_file` in the pinned ADI HDL, `projects/scripts/adi_pd.tcl` |
| ADI's `util_axis_fifo` ships no timing constraints of its own and accepts only power-of-two data widths | its `util_axis_fifo_ip.tcl` in the pinned ADI HDL |

Not checked: what the Shutdown Manager returns as read data.  The design
does not use that IP, so nothing depends on it.

## Blocks

```mermaid
flowchart LR
    PS[PS, AXI GP0] --> SC[shell_ctrl registers]
    PS --> BR[bridge register]
    PS --> DC[decoupler] -->|s_axil| RM[reconfigurable partition]
    FIFO[CDC FIFO] --> IG[ingress gate] -->|s_axis| RM
    RM -->|m_axis| EG[egress gate] --> DMA[egress DMA]
    RM -->|irq| DC
    SC --> IG
    SC --> EG
    SC --> DC
    BR --> DC
```

| Block | Role |
|---|---|
| `ingress_cdc` | the CDC FIFO: carries each sample instant from the ADC sample clock to `rm_clk` |
| `shell_ctrl` | the register block below; the service is its only user |
| Bridge register | one register for the kernel's FPGA bridge driver; the kernel is its only user |
| Decoupler | passes `s_axil` and `irq` when coupled; answers by itself when decoupled |
| Ingress gate | builds `s_axis_tuser`, drops instead of stalling, counts |
| Egress gate | checks framing, pads a broken frame, drives its own `tlast` to the DMA |

`shell_ctrl`, the decoupler and both gates are wrapped in one module,
`shell_top`.  All of it runs on `rm_clk` (100 MHz), the same clock as the
AXI bus; only the write side of `ingress_cdc` runs on the ADC sample clock.

## Address map and interrupts

Additions to the map in [`hardware-design.md`](hardware-design.md):

| Address | Size | Block | Linux user |
|---|---|---|---|
| 0x44A00000 | 64 KiB reserved, 4 KiB used | `shell_ctrl` | service, through `uio_pdrv_genirq` |
| 0x44A10000 | 4 KiB | bridge register | kernel FPGA bridge driver |
| 0x44A20000 | 64 KiB | RM window ([`rm-interface.md`](rm-interface.md)) | service, through `uio_pdrv_genirq` |
| 0x45000000 | 64 KiB | `axi_sysid`, the address ADI projects use | service, through `uio_pdrv_genirq` |
| 0x7C440000 | 4 KiB | egress DMA, next to the two existing DMAs | service, through `uio_pdrv_genirq`, with the frame memory as a second map |

| PL interrupt | Source |
|---|---|
| ps-11 | egress DMA |
| ps-10 | `shell_ctrl` |
| ps-9 | RM, through the decoupler |

The bridge register has its own 4 KiB page because the kernel and the
service must never share a page: Linux maps whole pages, so a shared page
would let either one reach the other's registers.

## How decoupling works

The RM is decoupled whenever either of these is true:

| Cause | Set by | Cleared by |
|---|---|---|
| bridge register bit 0 | the kernel, around every partial load | the kernel, when the load finishes |
| `CONTROL.RM_RESET` | the service; also set by the shell whenever the bridge decouples | the service only |

The second row is the point of the design.  The kernel couples the bridge
again as soon as programming ends, before anyone has checked the new module.
Because the bridge also sets `RM_RESET`, the RM stays in reset and decoupled
until the service releases it.  Worked sequence:

| Step | Bridge bit | `RM_RESET` | Decoupled |
|---|---|---|---|
| service asserts reset | 0 | 1 | yes |
| kernel starts the load | 1 | 1 | yes |
| kernel finishes, couples | 0 | 1 | yes |
| service releases reset | 0 | 0 | no, after 16 cycles |

While decoupled:

| Path | Behavior |
|---|---|
| `s_axil` | answered by the shell: OKAY, reads 0xFFFFFFFF, writes dropped, `DECOUPLED_ACCESSES` incremented.  Nothing reaches the partition |
| `irq` | held at 0 |
| `rm_resetn` | low |
| Ingress gate | closed; `s_axis_tvalid` to the RM is 0 |
| Egress gate | closed; signals from the RM are ignored |

Timing rules:

- `rm_resetn` stays low for at least 16 `rm_clk` cycles (160 ns), however
  short the request
- on release, `rm_resetn` rises first and the decoupler couples 16 cycles
  later, so the RM is out of reset before any access can reach it
- coupling happens only in a gap between AXI accesses, never inside one
- decoupling is immediate.  An access already sent to the RM is answered by
  the decoupler like any other decoupled access, and counted: the RM it was
  sent to is in reset and will never answer
- `RM_RESET` cannot be cleared while the bridge bit is 1; the write is ignored

### Access timeout

A coupled RM is supposed to answer every access within 16 cycles
([`rm-interface.md`](rm-interface.md)).  One that never answers would stall the
CPU, and a stalled CPU cannot reset it.  So the decoupler gives up on an access
256 `rm_clk` cycles (2.56 us) after forwarding it:

| Step | Behavior |
|---|---|
| Answer | the decoupler completes the access as a decoupled one: OKAY, reads 0xFFFFFFFF, counted in `DECOUPLED_ACCESSES` |
| Afterwards | the RM stays decoupled, with `STATUS.RM_TIMEOUT` and `STATUS.DECOUPLED` set, although it is not in reset |
| Recovery | only `RM_RESET` clears it, through the normal release sequence |
| Gates | not closed by the timeout; the service closes them as part of the reset |

It stays decoupled because a late answer from the RM would otherwise be
taken as the response to the next access.  The service treats a timeout like
a failed switch (scenario S7).
- the service waits for `STATUS.DECOUPLED` = 0 before it touches the RM window

## Bridge register

The kernel's side of the decoupler.  One register at offset 0 of its page:

| Access | Effect |
|---|---|
| write, bit 0 = 1 | decouple, and set `CONTROL.RM_RESET` |
| write, bit 0 = 0 | couple, as far as the bridge is concerned; `RM_RESET` still holds the RM decoupled |
| read | bit 0 as last written; nonzero means decoupled |

Reset value 0.  Bits 31:1 read 0 and ignore writes; the rest of the page
reads 0.

This is the register contract of Xilinx's PR Decoupler, which is what the
kernel driver `xilinx-pr-decoupler.c` expects.  The block must keep it
exactly, and its test bench checks it.

Device tree node, with both names, most specific first:

    compatible = "plutosky,rm-bridge-1.0", "xlnx,pr-decoupler-1.00";

- the first name says what the block is: a PlutoSky block, not Xilinx IP
- the second says it is register-compatible with the Xilinx decoupler; the
  kernel finds no driver for the first name and binds the Xilinx driver on
  the second
- the node also needs a clock named `aclk`, and the partition's FPGA region
  lists the node under `fpga-bridges`
- a dedicated driver could later match the first name with no device tree
  change

## shell_ctrl registers

Same access rules as the RM common block: 32-bit word accesses, OKAY on every
address, reserved registers and bits read 0 and ignore writes, offsets above
0xFFF read 0.

| Offset | Name | Access | Reset | Contents |
|---|---|---|---|---|
| 0x000 | `MAGIC` | RO | 0x4C485350 | the bytes `P S H L`; proves the shell block is answering |
| 0x004 | `VERSION` | RO | 0x00000100 | this register layout: bits 15:8 major, 7:0 minor |
| 0x008 | `RM_ABI` | RO | 0x00000100 | the RM ABI the shell implements, same layout as the RM's `ABI_VERSION` |
| 0x00C | `SCRATCH` | RW | 0 | no function: tests the register path |
| 0x010 | `CONTROL` | RW | 0x00000004 | below |
| 0x014 | `STATUS` | RO | 0x00000014 | below |
| 0x018 | `EGRESS_FRAME_BYTES` | RW | 0 | bits 16:0: frame size the egress gate enforces |
| 0x01C | reserved | | 0 | |
| 0x020 | `IRQ_STATUS` | RW1C | 0 | below |
| 0x024 | `IRQ_ENABLE` | RW | 0 | same layout; 1 = cause may raise the interrupt |
| 0x028 to 0x03C | reserved | | 0 | |
| 0x040 | `INGRESS_BEATS` | RO | 0 | 64-bit: beats delivered to the RM |
| 0x048 | `INGRESS_DROPPED` | RO | 0 | 64-bit: beats dropped because the RM was not ready |
| 0x050 | `EGRESS_FRAMES` | RO | 0 | 64-bit: complete frames passed to the DMA |
| 0x058 to 0x05C | reserved | | 0 | |
| 0x060 | `DECOUPLED_ACCESSES` | RO | 0 | 32-bit: accesses to the RM window answered by the decoupler |
| 0x064 | `EGRESS_FRAMING_ERRORS` | RO | 0 | 32-bit: framing errors |
| 0x068 | `CDC_OVERFLOWS` | RO | 0 | 32-bit: overflow events ahead of the ingress gate; one event is a run of one or more lost sample instants |
| 0x06C to 0xFFC | reserved | | 0 | |

Counters count from power-on and are never cleared.  The service works with
differences, and reads the 64-bit ones by the high, low, high rule in
[`rm-interface.md`](rm-interface.md).  The 32-bit ones count rare events; a
single read is enough.

`CONTROL`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `INGRESS_OPEN` | 1: deliver samples to the RM |
| 1 | `EGRESS_OPEN` | 1: pass frames to the DMA |
| 2 | `RM_RESET` | 1: hold `rm_resetn` low and decouple.  Reset value 1 |
| 3 | reserved | 0 |
| 5:4 | `CHANNEL_ENABLE` | becomes `channel_valid`: bit 4 = RX1, bit 5 = RX2.  Sampled when the ingress gate opens |
| 31:6 | reserved | 0 |

Rules for the open bits:

- the shell clears both whenever the RM is decoupled, so a gate never
  reopens on its own after a reset or a load
- a write of 1 to either is ignored while decoupled
- the shell clears `EGRESS_OPEN` on a framing error
- reading `CONTROL` shows the bits as the shell holds them, so the service
  sees a forced close

`STATUS`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `INGRESS_ACTIVE` | the ingress gate is delivering beats |
| 1 | `EGRESS_ACTIVE` | the egress gate is passing beats; stays 1 while a close waits for the frame to end |
| 2 | `DECOUPLED` | the decoupler is answering in place of the RM |
| 3 | `BRIDGE_DECOUPLED` | the kernel's bridge bit is 1 |
| 4 | `RM_IN_RESET` | `rm_resetn` is low |
| 5 | `EGRESS_FAULT` | a framing error closed the egress gate; cleared by the next `EGRESS_OPEN` 0 -> 1 |
| 6 | `EGRESS_MID_FRAME` | the egress gate is inside a frame |
| 7 | `EGRESS_BAD_SIZE` | the last attempt to open the egress gate was refused: `EGRESS_FRAME_BYTES` not a multiple of 8, below 40 or above 65536 |
| 8 | `RM_TIMEOUT` | the RM left an access unanswered and is held decoupled; cleared by `RM_RESET` |
| 31:9 | reserved | 0 |

`IRQ_STATUS` and `IRQ_ENABLE`:

| Bit | Cause | Set when |
|---|---|---|
| 0 | `EGRESS_FRAMING_ERROR` | the egress gate detects a framing error |
| 1 | `INGRESS_DROPPED` | the ingress gate drops a beat |
| 2 | `DECOUPLED_ACCESS` | the decoupler answers an access |
| 3 | `CDC_OVERFLOW` | sample instants are lost ahead of the gate |
| 4 | `RM_TIMEOUT` | the decoupler times out an access |
| 31:5 | reserved | 0 |

One active-high level line, `irq = 1` while any enabled cause is set, as for
the RM.  The v1 service leaves `IRQ_ENABLE` at 0 and polls.

## Ingress gate

Follows RM-01 in [`rm-interface.md`](rm-interface.md).  What the shell adds:

| Event | Behavior |
|---|---|
| Open | takes effect on the next sample instant.  `sample_index` restarts at 0, the first beat carries `discontinuity`, `CHANNEL_ENABLE` is sampled |
| Offer | each beat is offered for exactly one `rm_clk` cycle: `s_axis_tvalid` is high for that cycle whatever `s_axis_tready` does |
| Close | takes effect at once.  The input has no frames, so there is nothing to finish |
| RM not ready in that cycle | the beat is dropped and counted in `INGRESS_DROPPED`; `sample_index` still advances |
| Closed | samples are discarded and not counted as dropped |
| Disabled channel | its lanes carry 0 |

The one-cycle offer is the only place the shell departs from plain
AXI4-Stream, where a source holds `tvalid` until `tready`.  Holding is not
possible here: at 61.44 MSPS the next sample is 1.6 cycles away.

A beat offered in the cycle before a decouple request is still on the wire
for one more cycle.  The RM goes into reset in that same cycle, so it has no
effect.

The CDC FIFO in front of the gate cannot fill in normal operation: the gate
takes one beat per 10 ns cycle whether open or closed, and samples arrive at
most every 16.3 ns (61.44 MSPS).  If it ever does overflow, `CDC_OVERFLOWS`
counts it and the next delivered beat carries `discontinuity`.  Those lost
instants are not in `sample_index`, the one case where the index is wrong.

## CDC FIFO

`ingress_cdc` is a second reader on the output of `util_ad9361_adc_fifo`,
beside the IIO packer, so the IIO capture path is untouched.

| Item | Value |
|---|---|
| Write clock | the ADC sample clock from `util_ad9361_divclk`: one cycle per sample instant, 2.083 to 61.44 MHz |
| Read clock | `rm_clk`, 100 MHz |
| FIFO | Xilinx `xpm_fifo_async`, 16 entries of 65 bits in distributed RAM, first word fall through |
| Word | `{lost, Q1, I1, Q0, I0}` |
| Write side | never waits.  An instant that finds the FIFO full is discarded and remembered |
| `lost` | set on the first instant written after one or more were discarded; it travels through the FIFO with that instant |
| Read side | takes a word in every cycle one is available; `lost` becomes the gate's overflow input in the same cycle |
| Reset | the ADC-clock reset.  Instants arriving while the FIFO leaves reset are discarded without a mark |

Why the mark rides in the data: an overflow flag would otherwise need its own
crossing from the ADC clock to `rm_clk`, and would arrive at a different time
than the samples it describes.  Inside the FIFO word it reaches the gate
exactly with the first sample after the gap.

Worked numbers: the reader takes up to 100 M words per second and the writer
offers at most 61.44 M, so the FIFO holds no more than a few words in normal
operation.  Sixteen entries is the smallest size the XPM macro allows.

## Egress gate

Follows RM-02.  What the shell adds:

| Event | Behavior |
|---|---|
| Open | allowed only when coupled and `EGRESS_FRAME_BYTES` is valid; the size is latched, `EGRESS_FAULT` is cleared |
| Closed | `m_axis_tready` to the RM is low: the RM waits, and skips whole frames as its own rules say |
| Close request between frames | closes at once |
| Close request inside a frame | keeps passing beats until the frame ends, then closes.  `EGRESS_ACTIVE` stays 1 until then |
| Decouple or `RM_RESET` inside a frame | forced close: the gate pads the frame with zero beats to the latched size, so the DMA transfer ends |
| Framing error | as in [`rm-interface.md`](rm-interface.md): stop accepting, pad with zeros, count, set `EGRESS_FAULT`, clear `EGRESS_OPEN` |
| `tlast` to the DMA | generated by the gate on the last beat of every frame, never copied from the RM |
| Open request while padding | the padding and any beat still waiting for the DMA are abandoned, and the gate starts a new frame |

Because the gate drives `tlast` itself, the DMA only ever sees frames of
exactly the latched size.

Padding needs the DMA to keep accepting, so the service keeps the DMA armed
until `EGRESS_ACTIVE` is 0.  If the DMA was stopped first, or the service
died inside a frame, the padding waits until a DMA is armed again and would
arrive as the first frame.  So when the service arms the DMA and finds
`EGRESS_ACTIVE` at 1, it takes the padding, resets the DMA and arms it again.
An open request also abandons padding, the fallback if it never drains.

A padded frame is not reliably marked invalid.  If the cut falls after the
header, the buffer starts with a valid `magic` and ends in zeros.  The
service therefore discards every egress buffer still in flight when it
sees `EGRESS_FAULT`, or when it forced the close itself.

## Service sequences

Service start after boot:

1. Check `MAGIC`, `VERSION` and `RM_ABI`; read the build ID from `axi_sysid`
2. Write `CONTROL` = 0: releases `RM_RESET`
3. Wait for `STATUS.DECOUPLED` = 0
4. Run the DFX-15 checks on the RM: identity, `SCRATCH`, self-test
5. Read the RM's `FRAME_BYTES`, write it to `EGRESS_FRAME_BYTES`
6. Arm the DMA.  If `EGRESS_ACTIVE` is 1, a frame was cut off before: wait for
   0, reset the DMA and arm it again.  Then set `EGRESS_OPEN`
7. Set the RM's `RUN`
8. Set `INGRESS_OPEN` with `CHANNEL_ENABLE`

`RUN` comes before `INGRESS_OPEN`: an idle RM is not ready, so beats
arriving before `RUN` would be dropped and counted as overruns.

Switch (scenario S3):

1. Clear `INGRESS_OPEN`
2. Clear the RM's `RUN`; wait for the RM's `IDLE`, at most the DFX-03 timeout
3. Clear `EGRESS_OPEN`; wait for `EGRESS_ACTIVE` = 0; stop the DMA
4. Set `RM_RESET`
5. Load the partial bitstream through the FPGA region.  The kernel decouples
   and couples the bridge around it
6. Continue from step 2 of the start sequence
7. Read `DECOUPLED_ACCESSES`; a change since step 4 is a service bug to log

If step 2 times out the RM is wedged: skip to step 4.  The forced close pads
the frame in progress.

Framing error:

1. Clear `INGRESS_OPEN`
2. Set `RM_RESET`, stop the DMA, discard buffers in flight
3. Either continue from step 2 of the start sequence, or switch to `null-v1`

## Source

| File | Block |
|---|---|
| `hw/ip/shell/shell_top.v` | wrapper: the four blocks below as one module; its RM-facing ports are the partition boundary |
| `hw/ip/shell/ingress_cdc.v` | CDC FIFO |
| `hw/ip/shell/shell_ctrl.v` | `shell_ctrl` registers and the bridge register |
| `hw/ip/shell/rm_decoupler.v` | decoupler |
| `hw/ip/shell/ingress_gate.v` | ingress gate |
| `hw/ip/shell/egress_gate.v` | egress gate |
| `hw/ip/common/axil_slave_if.v` | AXI4-Lite front end shared with the RM control block |
| `hw/ip/shell/tb/shell_tb.sv` | test bench: `shell_top` around a real `null_v1` |
| `hw/ip/shell/tb/ingress_cdc_tb.sv` | test bench: `ingress_cdc` with the real XPM FIFO |
| `hw/ip/shell/rm_slot.v` | placeholder for the partition: the RM ports and nothing else |
| `hw/plutosky/system_shell_bd.tcl` | block design: the cells below, their addresses and interrupts |
| `hw/dfx/` | DFX build: floorplan, module synthesis, static and module implementation; see [`build.md`](build.md) |

## Block design

`hw/plutosky/system_shell_bd.tcl` adds these cells to the design in
[`hardware-design.md`](hardware-design.md):

| Cell | What it is | Connects to |
|---|---|---|
| `rm_ingress_cdc` | `ingress_cdc` | `util_ad9361_adc_fifo` outputs, `rm_shell` |
| `rm_shell` | `shell_top` | GP0 interconnect (three ports), `rm`, `axi_rm_egress_dma`, interrupts ps-10 and ps-9 |
| `rm` | the reconfigurable partition: `rm_slot`, an empty placeholder with the RM ports, replaced by a real module in the DFX flow | `rm_shell` only, plus `rm_clk` |
| `axi_rm_egress_dma` | ADI `axi_dmac`: AXI4-Stream in, memory-mapped out, 64 bits both sides, no scatter-gather, not cyclic | `rm_shell`, HP0, interrupt ps-11 |
| `axi_hp0_interconnect` | memory path for the egress DMA | PS `S_AXI_HP0` |
| `axi_sysid_0`, `rom_sys_0` | ADI system ID and its ROM | GP0 interconnect |

Partition boundary: every signal of the `rm` cell comes from `rm_shell`,
except `rm_clk`, which is `FCLK_CLK0` directly (RM-05).  The DFX flow turns
exactly that cell into the reconfigurable partition.

Floorplan (`hw/dfx/pblock_rm.xdc`): the partition is the top row of the
device, clock regions X0Y2 and X1Y2.

| Resource | In the partition | Whole device |
|---|---|---|
| LUTs | 14000 | 53200 |
| Flip-flops | 28000 | 106400 |
| Block RAM (36 Kb) | 40 | 140 |
| DSP blocks | 60 | 220 |

- Slice columns X68 to X79 of that row are not part of it: Vivado snaps the
  range around them, and static logic may use them
- No static logic is placed inside the partition; static wires cross it, to
  the processor's bus pins and to nine AD9363 GPIO pins on its edge
- `RESET_AFTER_RECONFIG` is set: after a partial load the module's
  flip-flops take their initial values before `rm_resetn` is released.  It
  needs a partition of full clock-region height, which this is
- Changing the floorplan or any partition pin gives a new static design, and
  every module must be rebuilt against it

Egress DMA memory port: HP1 and HP2 already carry the IIO capture and
transmit DMAs.  The egress DMA gets HP0 to itself, so an RM's frames never
wait behind an IIO capture.  Worked numbers: IIO capture at 30.72 MSPS with
both channels moves 30.72 M x 8 bytes = 246 MB/s through HP1 alone.

Build ID: the `axi_sysid` ROM holds the commit the bitstream was built from,
a flag telling whether the working tree had uncommitted changes, the branch
and a build time.  ADI's generator writes the wall-clock time; this design
passes it the commit time instead, so two builds of one commit give the same
ROM and the bitstream stays a function of the source.  A build from a tree
with uncommitted changes carries the last commit and the "not clean" flag.

## Decisions

Settled 2026-11-12.

| Decision | Choice | Alternative rejected, and why |
|---|---|---|
| Who decouples during a load | the kernel bridge, with the shell also forcing `RM_RESET` | service only: a load started by anything other than the service would run with the RM coupled |
| Decoupler | small custom block | Xilinx Shutdown Manager: no 0xFFFFFFFF read value parameter, no access counter, not simulable with the open tools, and no cover for an RM held in reset |
| `RM_RESET` after power-on | 1: `null-v1` waits in reset until the service starts | 0: the module would run from boot with nothing having checked it |
| Egress close inside a frame | finish the frame; force only on reset or decouple | always cut at once: every normal switch would leave a padded frame to discard |
| Open bits across a reset | the shell clears them | keep them: a gate could reopen onto an unchecked module |
| Egress frame size | `EGRESS_FRAME_BYTES`, written by the service | a side wire from the RM: one more partition pin, and a faulty RM would set its own limit |
| Counter lifetime | count from power-on, never cleared | clear on gate open: loses history across a switch |
| `channel_valid` source | `CHANNEL_ENABLE`, written by the service | the IIO channel enables: those describe the IIO capture path, which is independent |
| Addresses and interrupt lines | as in "Address map and interrupts" | none: any free 64 KiB aligned block works, and the choice is fixed for the life of the shell either way |
| Unanswered access | the decoupler times out after 256 cycles and stays decoupled until `RM_RESET` (added 2026-11-12) | no timeout: a module that stops answering hangs the CPU, which then cannot reset it.  Recoupling after the timeout: a late answer would be mistaken for the next response |
| CDC FIFO (added 2026-11-12) | Xilinx `xpm_fifo_async`, with the overflow mark carried in the FIFO word | ADI `util_axis_fifo`: no constraints of its own and no 65-bit width.  A hand-written gray-code FIFO: simulates under Icarus, but simulation cannot show metastability, so its safety would rest on constraints written and reviewed by hand |
| Egress DMA memory port (added 2026-11-12) | HP0, not shared | sharing HP1 with the IIO capture DMA: one interconnect less, but frames would queue behind capture bursts |
| Build time in the ID ROM (added 2026-11-12) | the commit time | the wall clock, as ADI does: every build would give a different bitstream |
| Bridge device tree name | `"plutosky,rm-bridge-1.0", "xlnx,pr-decoupler-1.00"` | the Xilinx name alone: claims an IP that is not in the design.  A new name alone: needs a kernel patch, and the build has no patch step |

## Open items outside this block

- Settled 2026-11-13: the egress DMA and `axi_sysid` are UIO devices, and
  partial loads go through a device tree overlay on an FPGA region; see "Device
  tree" and "Runtime DFX interfaces" in
  [`boot-chain.md`](boot-chain.md#device-tree)
