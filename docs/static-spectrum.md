# Static spectrum

The spectrum as part of the static design: always running, beside whatever
module the partition holds.

Status: simulated (`make sim`), in the block design and device tree, and
implemented with timing met, 2026-11-16.  Not yet on the board, and the
service does not use it yet: the spectrum the user sees is still the
module `spectrum-v1`, loaded into the partition.

## Why

- The spectrum is wanted on every band, whatever is being decoded
- The static design keeps running during a partial load, so the waterfall
  continues through a change of decoder
- The partition is left whole for signal-specific decoders

## What it is

A second, fixed slot in the static design, built from parts that exist:

- the module `spectrum_v1`, unchanged, inside the wrapper
  `spectrum_static`.  Registers, arithmetic, payload and self-test are as
  in `spectrum-v1.md`
- a second instance of the shell, `shell_top`, exactly as the partition
  has one: register block, decoupler, ingress gate, egress gate
- a second egress DMA

```mermaid
flowchart LR
    FIFO[CDC FIFO] --> S1[shell: partition] --> RM[partition: decoder]
    RM --> S1 --> D1[egress DMA] --> HP0[HP0]
    FIFO --> S2[shell: spectrum] --> SP[spectrum_static]
    SP --> S2 --> D2[spectrum DMA] --> HP3[HP3]
```

| Block | What it is | New logic |
|---|---|---|
| `spectrum_static` | `spectrum_v1` behind the port names and attributes the block design needs | wrapper only, `hw/ip/shell/spectrum_static.v` |
| Spectrum shell | a second `shell_top` | none |
| Spectrum DMA | a second ADI `axi_dmac`, configured as the egress DMA | none |

Why a whole second shell, and not a few added gates:

| Part of the shell | What it gives the fixed slot |
|---|---|
| Decoupler | the spectrum can be reset without hanging the processor bus: while it is in reset the shell answers for it.  An access the spectrum leaves unanswered is timed out |
| Egress gate | a reset in the middle of a frame still gives the DMA a frame of the right length |
| Register block | the same counters, the same control sequence, so the service drives both slots with one piece of code |

- The kernel's bridge register of the second shell has no user: nothing
  reconfigures this slot.  Its bus port is tied off
- No shell logic changes, so `shell_ctrl` keeps `VERSION` 0x00000100

## The sample stream

- The CDC FIFO's read side takes a word in every cycle one is available and
  never waits.  Both shells read the same words, and neither can hold the
  other up
- Each ingress gate offers a beat for one cycle and drops it if its module
  is not ready.  The spectrum is ready whenever it runs; samples that
  arrive during an FFT are taken and not used.  Its gate drops only when
  the spectrum is idle
- Each gate counts its own sample index from the moment it opens.  The two
  indexes are therefore not comparable
- The service opens the spectrum's gate with RX1 only

## Address map and interrupts

Additions to the maps in `static-shell.md`, in
`hw/plutosky/system_shell_bd.tcl` and `sw/devicetree/plutosky.dts`.

| Address | Size | Block | Linux user |
|---|---|---|---|
| 0x44A30000 | 64 KiB reserved, 4 KiB used | spectrum shell registers | service, through `uio_pdrv_genirq` |
| 0x44A40000 | 64 KiB | spectrum window: the registers of `spectrum_v1` | service, through `uio_pdrv_genirq` |
| 0x7C460000 | 4 KiB | spectrum DMA | service, through `uio_pdrv_genirq`, with its frame memory as a second map |

| PL interrupt | Source |
|---|---|
| ps-8 | spectrum DMA |

- Memory port: HP3, which nothing uses today.  HP0 stays the decoder's
  alone, HP1 and HP2 the IIO paths'
- Frame memory: a second reserved region of 1 MiB below the existing one,
  at 0x2FE00000: 16 frames of 65536 bytes.  The largest spectrum frame is
  8224 bytes
- Device tree: the nodes are in the base tree, not in an overlay, since
  the logic is always present
- The shell and module interrupts of the fixed slot are not connected: the
  service polls

## Service view

The service drives the static spectrum with the register sequences of
`static-shell.md`, at the second shell's address:

1. at start: clear `RM_RESET`, wait for coupling, compare `MODULE_ID` 3 and
   the build ID with the static build, run the self-test
2. write the parameters, write `EGRESS_FRAME_BYTES`, open the egress gate,
   set `RUN`, open the ingress gate with RX1
3. on a parameter or sample-rate change: clear `RUN`, wait for `IDLE`,
   close the gates, then step 2 again

- The spectrum is not part of a mode switch: no stage of a switch stops it
- The hardware thread is busy for about 90 ms during a partial load.  Two
  DMA transfers are queued ahead, and rows come every 100 ms by default, so
  no row is lost; one may arrive late
- A failed self-test at start is reported in the status and the spectrum
  stays off; modules still work

The API for two streams (spectrum rows and decoder frames side by side) is
specified with the service change, not here.  WebSocket frames already
carry the module ID, so a client can tell the two apart.

## Size and timing

Whole design with `null-v1` in the partition, trial build of 2026-11-16
from a tree with uncommitted changes:

| Resource | Before | With the static spectrum | Added | Device |
|---|---|---|---|---|
| LUTs | 13567 | 15968 | 2401 | 53200 |
| Block RAM tiles | 9.5 | 28 | 18.5 | 140 |
| DSP blocks | 28 | 38 | 10 | 220 |

- Timing met at 100 MHz: worst setup slack +0.337 ns, worst hold slack
  +0.030 ns.  Before the change they were +0.343 and +0.029 ns
- The worst path is in the AD9361 interface core, not in the spectrum
- Every net routed; `pr_verify` passes for `spectrum-v1` against the new
  static design
- The block design ties the spectrum shell's unused bridge inputs to 0 and
  reports that as critical warning BD 41-759: expected.  No other pin may
  appear in that warning
- Both shells are wired to the sample FIFO pin by pin.  A stream interface
  in the block design takes one reader; tapping pins off a connected
  interface makes Vivado cut them from it and tie the first reader's
  inputs to 0.  `make bitstream` stops if the generated netlist shows a
  shell's sample input tied to 0
- A change to the static design means every module is rebuilt against it

## What happens to spectrum-v1

`spectrum-v1` stays buildable as a module from the same source.  Until a
second real decoder exists, it is the second module for the switch test
(`make phase3-test`).  It is no longer offered to the user as a mode.

## Verification

`make sim` runs `hw/ip/shell/tb/spectrum_static_tb.sv`: two shells on one
sample stream, one around `spectrum_static`, one standing for the
partition with a module that takes every beat.

| Check | Pass condition |
|---|---|
| held in reset | the spectrum shell reports reset and decoupled; a read of the spectrum returns all ones and does not hang |
| rows against the model | every output word of 12 rows equal to the integer model's, over all five FFT sizes, driven through the shell in the service's order |
| frame header | sequence, first sample index as the gate counts it, flags, payload length, frame length |
| shell counters | beats delivered equal the sample instants sent; none dropped while the spectrum runs; one egress frame per row; no framing error |
| self-test | passes through the shell with the model's signature |
| idle spectrum | with its gate open and `RUN` clear, every beat is counted as dropped |
| reset inside a frame | the shell completes the frame at full length, answers for the spectrum, closes the gate; after release the registers are at reset values and a case passes again |
| partition stream | over the whole run every sample instant reaches the partition one cycle later, unchanged, with a sample index that never skips: 183924 beats |

Changing the RX channel of the spectrum's gate, the delay in the partition
check, or an expected count makes the bench fail, checked by hand.

Still to come:

| Check | Where |
|---|---|
| smoke, shell, DFX exit and Phase 3 exit tests still pass | board |
| a loopback tone reads in the right bin at every FFT size, from the static spectrum | board, `make spectrum-test` adapted |
| rows keep arriving across 100 decoder switches | board |

## Decisions

| Decision | Choice | Alternative |
|---|---|---|
| Spectrum logic | `spectrum_v1` reused whole | a slimmer core: about 500 LUTs smaller, with a second register layout, no self-test, and new service code |
| Shell for the fixed slot | a second whole `shell_top` | a few gates added to the first shell: smaller, but a reset of the spectrum could then hang the bus or leave the DMA inside a frame |
| Output path | its own DMA on HP3 | rows merged into the decoder's DMA: no second DMA, but a busy decoder delays rows |
| `spectrum-v1` as a module | kept for tests | removed |
