# Static spectrum

The spectrum as part of the static design: always running, beside whatever
module the partition holds.

Status: with `spectrum_v1` 1.2.0 (average and peak, two data memories, one
butterfly per cycle, any count of FFTs per row): simulated (`make sim`),
implemented with timing met, and on the board since 2026-11-30, now in
static build `8dddcbd5`.  Before it, 1.1.0 was on the board from 2026-11-20
(static build `f2c0d908`) and 1.0.0 from 2026-11-16 (`39920693`).  The
service proves it at start and streams its rows beside the loaded module's
frames; the API is in `api.md`.  Since step A6 (2026-11-26) the UI
shows it at all times, with its settings (`ui.md`, "Spectrum view"), and
no longer offers the module `spectrum-v1` as a mode.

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
  at 0x17E00000 since 2026-11-30 (0x2FE00000 before; `boot-chain.md`,
  "Memory layout"): 16 frames of 65536 bytes.  The largest spectrum frame is
  16416 bytes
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
3. on a parameter, sample-rate or center-frequency change: clear `RUN`,
   wait for `IDLE`, close the gates, then step 2 again

- With `avg_auto` true, the default, the service chooses `AVG_COUNT` before
  every start: the most FFTs per row that fit in the row period, so rows
  come on time (`api.md`, `PUT /api/v1/spectrum`).  The rule uses the engine
  time of `spectrum_v1` 1.2, in `spectrum-v1.md`

- The spectrum is not part of a mode switch: no stage of a switch stops it
- The hardware thread is busy for about 90 ms during a partial load.  Two
  DMA transfers are queued ahead, and rows come every 100 ms or more by
  default, so no row is lost; one may arrive late.  With a row period under about 45 ms
  the two queued transfers last less than the load, and a row can be lost.
  The browser takes at most 20 rows per second (50 ms) anyway
- A failed self-test at start is reported in the status and the spectrum
  stays off; modules still work

The API for the two streams is in `api.md`: the `spectrum` object of the
status reply, `PUT /api/v1/spectrum`, binary frame type 2 and the
`spectrum_epoch` and `spectrum_end` events.  The service side is in
`device-service.md`, "Static spectrum".

## How much of the signal it sees

The collector fills one data memory while the engine transforms the other,
so the share of samples used is set by the engine's cycle count once a row
holds as many FFTs as fit: 52.3 % at N = 1024 and 30.72 MSPS.  At 14 MSPS
and below a row uses every sample of its blocks, and less than one block
of each period goes unused: 99.87 % at 7.68 MSPS for N = 1024.  The table
and the formula are in
`spectrum-v1.md`, "How much of the signal a row sees".  The service reports
the count as `spectrum.counters.samples_used`, so the share is measured:

    samples_used / input_samples, both differences over the same time

`make spectrum-test` measures it on the board:

| Check | Pass condition |
|---|---|
| `coverage <size>` | at the radio's sample rate, N = 256, 1024 and 4096 with the FFTs per row the service chooses for 100 ms rows: it chose what the rule gives, the share used is within 2 percentage points of the formula, and the rows come at 10 per second within 2 %, counted against the input sample count |
| `gap-free <size>` | at 7.68 MSPS, N = 1024 and 4096, with the FFTs per row the service chooses: it chose what the rule gives, every sample of the row's blocks is used (within 0.2 percentage points of the count x N samples per period), and the rows come at 10 per second within 2 % |

Run on 2026-11-30, release `d9b93444`, `spectrum_v1` 1.2.0 with the rule
of API 1.4, over 3 s each.  Rows per second are counted against the input
sample count; 9.98 is a whole number of rows over a span a few
milliseconds longer than 3 s:

| N | FFTs per row | Sample rate | Used | Predicted | Rows/s |
|---|---|---|---|---|---|
| 256 | 6802 | 30.72 MSPS | 56.7 % | 56.7 % | 9.98 |
| 1024 | 1568 | 30.72 MSPS | 52.3 % | 52.3 % | 9.98 |
| 4096 | 345 | 30.72 MSPS | 46.0 % | 46.0 % | 9.98 |
| 1024 | 749 | 7.68 MSPS | 99.87 % | 99.87 % | 9.98 |
| 4096 | 187 | 7.68 MSPS | 99.73 % | 99.73 % | 9.98 |

Run on 2026-11-20, static build `f2c0d908`, `spectrum_v1` 1.1.0 with the
power-of-two rule of API 1.3, over 3 s each:

| N | FFTs per row | Sample rate | Used | Predicted |
|---|---|---|---|---|
| 256 | 8192 | 30.72 MSPS | 56.7 % | 56.7 % |
| 1024 | 2048 | 30.72 MSPS | 52.3 % | 52.3 % |
| 4096 | 512 | 30.72 MSPS | 46.0 % | 46.1 % |
| 1024 | 1024 | 7.68 MSPS | 100.00 % | 100 % |
| 4096 | 256 | 7.68 MSPS | 100.00 % | 100 % |

At the defaults before API 1.3 (N = 1024, 16 FFTs, 100 ms rows) the
counters read 1039 rows and 17022976 samples used, exactly 1039 x 16384:
0.53 % of the input.  API 1.3 made automatic averaging the default, with a
power of two FFTs per row: 52.3 % at N = 1024 and 30.72 MSPS, but a row
every 130.6 ms.  API 1.4, with `spectrum_v1` 1.2.0, takes 1568 FFTs for the
same share and a row every 100 ms.

## Size and timing

Whole design with `null-v1` in the partition, release `d9b93444`,
`spectrum_v1` 1.2.0: 16722 LUTs, 38 block RAM tiles, 38 DSP blocks; worst
setup slack +0.458 ns, worst hold slack +0.036 ns: 43 LUTs more than with
1.1.0 and no more block RAM.

Whole design with `null-v1` in the partition, static build `f2c0d908`,
`spectrum_v1` 1.1.0: 16679 LUTs, 38 block RAM tiles, 38 DSP blocks; worst
setup slack +0.332 ns, worst hold slack +0.033 ns: 618 LUTs and 10 tiles
more than with 1.0.0.  As a partition module 1.1.0 takes 2089 LUTs and 27.5
tiles, where 1.0.0 took 1464 and 17.5.

Static build `39920693`, `spectrum_v1` 1.0.0:

| Resource | Before | With the static spectrum | Added | Device |
|---|---|---|---|---|
| LUTs | 13567 | 16061 | 2494 | 53200 |
| Block RAM tiles | 9.5 | 28 | 18.5 | 140 |
| DSP blocks | 28 | 38 | 10 | 220 |

- Timing met at 100 MHz: worst setup slack +0.176 ns, worst hold slack
  +0.024 ns.  Before the change they were +0.343 and +0.029 ns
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

On the board, static build `39920693`, 2026-11-16, by hand with `devmem`:

| Check | Result |
|---|---|
| spectrum shell `MAGIC`, `VERSION` | 0x4C485350, 0x00000100 |
| read of the spectrum window while in reset | 0xFFFFFFFF at once, no hang |
| after release: `MODULE_ID`, `BUILD_ID` | 3, 0x39920693 |
| self-test | passes, signature 0x110AD392 (1.0.0) |
| spectrum gate open onto the idle module | its dropped-beat counter runs: samples arrive |
| spectrum DMA identification register | 0x444D4143 |

With the spectrum left in reset, `make smoke`, `make phase2-test`,
`make spectrum-test`, `make exit-test` and `make phase3-test` (100 of 100
switches) pass on this build.

Through the service, same build, 2026-11-16, with the service of the
working tree deployed by `make deploy`:

| Check | Result |
|---|---|
| service start | the spectrum is proven and streams: `RUNNING`, module 3, build ID `39920693`, no error |
| `make svc-board-test` | passes, with the static spectrum checks of `verification.md` |
| rows through one module switch (contract test) | 30 rows in 3.0 s, none lost, largest sequence step 1 |
| `make spectrum-test`, static part | the loopback tone in bin N/8 at -12.05 to -12.07 dBFS at all five FFT sizes, 10.0 rows per second |
| `make exit-test`, `make phase3-test` | pass; 100 of 100 switches |
| the spectrum over the 100 switches | one spectrum epoch throughout, 760 rows, `dropped_frames` 0, no overrun, DMA or framing error |
| `make ui-board-test` | passes: the UI ignores frame type 2 until it is taught to draw it |

Step A6, 2026-11-26: API 1.3 and the UI that shows the static spectrum,
service of the working tree deployed by `make deploy` on static build
`f2c0d908`:

| Check | Result |
|---|---|
| `make svc-board-test` | passes, with the automatic averaging, retune and `offered` checks |
| rows through one module switch (contract test) | 30 rows in 3.0 s, none lost, largest sequence step 1 |
| `make spectrum-test`, static part | the tone at -12.05 to -12.07 dBFS at all five FFT sizes; the service chose 8192, 2048 and 512 FFTs for N = 256, 1024 and 4096 at 30.72 MSPS, using 56.7 %, 52.3 % and 46.1 %, and 1024 and 256 for N = 1024 and 4096 at 7.68 MSPS, using 100.00 % |
| `make phase3-test` | passes; 100 of 100 switches, ping 228 of 228 |
| `make ui-board-test` | passes: the spectrum card shows the static spectrum with `null-v1` loaded, and it keeps its epoch and waterfall through a decoder switch |

Step A8, 2026-11-30: `spectrum_v1` 1.2.0 and API 1.4, release `d9b93444`
flashed and booted, boot service `d9b9344`:

| Check | Result |
|---|---|
| service start | the spectrum is proven and streams: `RUNNING`, version 1.2.0, build ID `d9b93444`, 1568 FFTs per row chosen |
| `make smoke` | passes |
| `make spectrum-test` | passes; the tone at -12.05 to -12.07 dBFS at all five FFT sizes, as module and as static spectrum; coverage and rows per second in the table above |
| `make svc-board-test` | passes, 155 checks, with the `avg_count` and on-time checks |
| rows through one module switch (contract test) | 30 rows in 3.0 s, none lost, largest sequence step 1 |
| `make phase2-test` | 7 of 7 steps, with the exit test |
| `make phase3-test` | passes; 100 of 100 switches, ping 227 of 227, service memory flat at 2832 kB |
| `make ui-board-test` | passes: the page shows the count the service chose and 10 rows per second |
| `make ui-perf` | 60 frames per second; 10.0 and 20.0 rows per second arrive; every gain step seen; at 10 rows per second, gain step to animation frame median 60 ms, worst 115 ms |
| `make shell-test`, service stopped | passes; rebooted after to restore the boot service |

## Decisions

| Decision | Choice | Alternative |
|---|---|---|
| Spectrum logic | `spectrum_v1` reused whole | a slimmer core: about 500 LUTs smaller, with a second register layout, no self-test, and new service code |
| Shell for the fixed slot | a second whole `shell_top` | a few gates added to the first shell: smaller, but a reset of the spectrum could then hang the bus or leave the DMA inside a frame |
| Output path | its own DMA on HP3 | rows merged into the decoder's DMA: no second DMA, but a busy decoder delays rows |
| Share of the signal used | two data memories and one butterfly per cycle in the same core: about half at 30.72 MSPS, all at 14 MSPS and below | a streaming FFT taking a sample every cycle: all at every rate, a new core |
| Average and peak | both in every row | one chosen by a setting: half the row size, no peak memory |
| FFTs per row | any count from 1 to 65535, chosen by the service: the most that fit in the row period, so rows come on time with the most signal | a power of two (version 1.1): the next one up gives the most signal but rows up to twice the period, the one below gives rows on time but 34.1 % used at 30.72 MSPS; or fixed, 16: 0.53 % used |
| Divide by the count | subtract log2 of the count from log2 of the sum, through the existing log table | a divider, or a multiply by the reciprocal: more logic for the same result |
| Largest count | 65535, in the existing 63-bit sum, since no bin's power reaches 2^46 | 8192 as before: 1 s rows at N = 1024 would use 27.3 % |
| `spectrum-v1` as a module | kept for tests | removed |
