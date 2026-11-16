# spectrum-v1

Power spectrum module: registers, arithmetic, payload scale and timing.

Status: RTL simulated bit-exact against its model, implemented in the
partition, and loaded on the board through the device service, where a
loopback tone reads correctly at every FFT size (`make spectrum-test`).
The UI draws it as a line and a waterfall; see `ui.md`.

Source: `hw/ip/spectrum_v1/spectrum_v1.v`, ROM `spectrum_v1_rom.v`,
memories `hw/ip/common/sdp_ram.v`,
model `tb/spectrum_model.py`, test bench `tb/spectrum_v1_tb.sv`.
The common registers, streams and frame header are in `rm-interface.md`.

## What it does

For each output row:

1. collect N samples of RX1, weighting each with a Hann window
2. FFT of N points
3. power of each bin: real squared plus imaginary squared
4. repeat 1 to 3 for `2^AVG_LOG2` blocks, adding the power per bin
5. divide by the block count, take log2, send one frame of N values

| Item | Value |
|---|---|
| `MODULE_ID` | 0x0003 |
| `MODULE_VERSION` | 0x010000 (1.0.0) |
| `CAPABILITIES` | `channels_supported` = 1 (RX1), `TIMER_FLUSH` = 0, `EXTENSION` = 1 |
| `EXT_VERSION` | 0x0100 (1.0) |
| Payload format | `SPEC_U16`, 0x0003 |
| Input used | `I0` and `Q0`, low 12 bits; RX2 is ignored |

## Extension registers

| Offset | Name | Access | Reset | Valid | Contents |
|---|---|---|---|---|---|
| 0x104 | `FFT_LOG2` | RW | 10 | 8 to 12 | bits 3:0: log2 of the FFT size N, so N is 256 to 4096 |
| 0x108 | `AVG_LOG2` | RW | 4 | 0 to 10 | bits 3:0: log2 of the FFTs averaged per row, so 1 to 1024 |
| 0x10C | `ROW_PERIOD_US` | RW | 100000 | 1000 to 2^32 - 1 | shortest time between row starts, in microseconds |

- All three are sampled at `RUN` 0 -> 1.  A value outside its range gives
  `ERROR_CODE` 0x0001 and the module stays idle
- `FRAME_BYTES` = 32 + 2 x N, from `FFT_LOG2` as written
- A row starts at `RUN` 0 -> 1 and then every `ROW_PERIOD_US`.  A row that
  takes longer than the period delays the next one; no row is skipped for it

## What the FFT size changes

| N | Bin width at 30.72 MSPS | Bin width at 2.083 MSPS | `FRAME_BYTES` | FFT time | Samples for one FFT at 30.72 MSPS |
|---|---|---|---|---|---|
| 256 | 120 kHz | 8.14 kHz | 544 | 0.02 ms | 0.008 ms |
| 512 | 60 kHz | 4.07 kHz | 1056 | 0.05 ms | 0.017 ms |
| 1024 | 30 kHz | 2.03 kHz | 2080 | 0.10 ms | 0.033 ms |
| 2048 | 15 kHz | 1.02 kHz | 4128 | 0.23 ms | 0.067 ms |
| 4096 | 7.5 kHz | 0.51 kHz | 8224 | 0.49 ms | 0.133 ms |

- Bin width is the sample rate divided by N: a larger N separates signals
  that are closer together
- A tone keeps its level at every N.  The noise floor per bin drops by 3 dB
  for each doubling of N, because the same noise is spread over twice as
  many bins
- FFT time is N/2 x log2(N) butterflies at two clock cycles each.  The
  module does not use the samples that arrive while it computes, so a row is
  built from blocks with gaps between them
- The logic is the same for every N: the memories are sized for 4096 and a
  smaller N uses part of them

Time for one block is the collect time, the FFT time and a power pass of N
cycles.  Rows per second are then limited by `2^AVG_LOG2` blocks per row:

| N | Sample rate | One block | Largest average that still gives 10 rows/s |
|---|---|---|---|
| 1024 | 30.72 MSPS | 0.15 ms | 512 |
| 4096 | 30.72 MSPS | 0.67 ms | 128 |
| 1024 | 2.083 MSPS | 0.61 ms | 128 |
| 4096 | 2.083 MSPS | 2.50 ms | 32 |

## Arithmetic

Every step is integer arithmetic, mirrored exactly by the model.

| Step | Operation | Width |
|---|---|---|
| Window | sample x (131071 - cos), rounded to 12 fraction bits | 25 bits signed |
| Butterfly | `t = b x twiddle` rounded; `a' = (a + t) / 2`, `b' = (a - t) / 2`, both rounded | 25 bits signed, 18-bit twiddles |
| Power | `re^2 + im^2` | 50 bits |
| Sum | over the blocks of a row | 60 bits |
| Average | sum shifted right by `AVG_LOG2` | 50 bits |
| Log | 256 x log2: position of the leading one, plus a 1024-entry table on the next 10 bits | 16 bits |

- The window is `0.5 - 0.5 cos(2 pi n / N)`, taken from the FFT's own cosine
  table, so there is no separate window ROM
- Halving at every stage makes the result `X[k] / N`.  No stage can
  overflow, so the `SATURATED` flag is never set
- Twiddles are 18 bits: with 16 bits their rounding put a floor about 90 dB
  under a full-scale tone, above the noise of the 12-bit samples at N = 4096

## Payload

`SPEC_U16`: N values of 16 bits, four per beat, the lowest bin in bits 15:0.

- Value = 256 x log2(average power); 0 means the power was 0.  The largest
  possible value is 12799
- Bin 0 is the center frequency.  Bins 1 to N/2 - 1 are above it, bins N/2
  to N - 1 below it, so a display swaps the two halves
- One step is 3.0103 / 256 = 0.0118 dB
- A full-scale tone at a bin center reads 11263 (43.996 x 256).
  dB relative to full scale = (value - 11263) x 0.0118

Frame header fields:

| Field | Value |
|---|---|
| `payload_bytes` | 2 x N |
| `first_sample_index` | `sample_index` of the first sample of the row's first block |
| `input_samples_per_frame` | 0: rows are started by a timer |
| `payload_channels` | 1 (RX1) |
| `DISCONTINUITY` | an input beat since the previous frame carried `discontinuity` |
| `FRAMES_DROPPED` | a whole row period passed while one frame was waiting on the output |

## Size in the partition

Implemented against static build `085d63bf` on 2026-11-15, module build
`41f8adad`.

| Resource | Used | Partition | Share | `null-v1` |
|---|---|---|---|---|
| LUTs | 2192 | 14000 | 15.7 % | 572 |
| Block RAM (36 kbit tiles) | 15.5 | 40 | 38.8 % | 0 |
| DSP blocks | 10 | 60 | 16.7 % | 0 |

- Timing is met at 100 MHz.  The worst path of the whole design, 1.53 ns of
  slack, is in the static part, not in the module
- `pr_verify` passes against the static build
- Block RAM: 6 tiles for the FFT memory, 7 for the power sums, 2 for the
  output row, half a tile for the log2 table
- The size is set by the largest FFT.  A module limited to 1024 points would
  need about a quarter of the block RAM
- In that build the twiddle table (2048 x 36 bits) was made of LUTs.  The
  table was read into two outputs joined in one assignment, a form the
  synthesis tool does not take as a memory.  Since 2026-11-16 it is read
  into one 36-bit register and becomes 2 block RAM tiles
- Synthesis of the module alone after that change: 1481 LUTs, 17.5 block
  RAM tiles, 10 DSP blocks; before it 2230 LUTs and 15.5 tiles.  The table
  above is replaced at the next implementation

## Quiesce and self-test

- `RUN` 1 -> 0 drops `s_axis_tready` at once.  A frame already on the output
  is sent complete; a row still being computed is abandoned.  `IDLE` follows
  within 25 cycles, or at the end of the frame
- The self-test feeds 4096 values from an internal shift-register sequence
  through the whole path at N = 4096 with no averaging, and folds the 1024
  output words into the same 32-bit signature register as `null-v1`
- Expected `SELFTEST_SIGNATURE` 0x110AD392; it takes about 57000 cycles,
  0.57 ms

## Verification

`make sim` runs, for this module:

| Check | Pass condition |
|---|---|
| model against floating point | a full-scale tone reads within 0.06 dB at every N; strong bins agree within 0.06 dB, bins near the rounding floor within 1.05 dB |
| ROM | the committed `spectrum_v1_rom.v` equals what the model generates |
| RTL against the model | every output word of 12 rows equal, over all five sizes, averages of 1 to 4, random output stalls and random gaps between input beats |
| frame header | sequence, first sample index, flags, payload length |
| ignored input | beats sent during the FFT do not change the row |
| quiesce | inside the FFT: idle, no frame, clean next run; inside a frame: frame completed |
| stalled output | the next frame carries `FRAMES_DROPPED` and the counter moves |
| invalid configuration | each register out of range gives `ERROR_CODE` 1 |
| self-test | passes with the model's signature in under 10 ms |

On the board, `make spectrum-test` (`tools/spectrum-test.py`) loads the
module through the service at each FFT size while the TX1 DDS tone runs
through the AD9363 digital loopback.  Nothing is transmitted.

| Check | Pass condition |
|---|---|
| `N = <size>` | the switch ends in `ACTIVE`; the peak is in the bin of the tone; its level is within +1.0 and -2.5 dB of the DDS amplitude; it stands 40 dB above the median bin; 8 to 11 rows per second |
| `negative tone` | a tone below the center frequency peaks in the upper half of the bins |
| `tone off` | no bin above -60 dBFS |
| `restore` | `null-v1` is loaded again and `ACTIVE` |

Run on 2026-11-15 at 30.72 MSPS, tone at 3.84 MHz and 0.25 of full scale
(-12.04 dBFS):

| N | Peak bin | Level | Median bin | Rows/s | Switch |
|---|---|---|---|---|---|
| 256 | 32 | -12.05 dBFS | -96.1 dBFS | 10.0 | 0.22 s |
| 512 | 64 | -12.05 dBFS | -99.1 dBFS | 10.0 | 0.22 s |
| 1024 | 128 | -12.05 dBFS | -102.8 dBFS | 10.0 | 0.22 s |
| 2048 | 256 | -12.06 dBFS | -105.8 dBFS | 10.0 | 0.22 s |
| 4096 | 512 | -12.07 dBFS | -109.6 dBFS | 10.0 | 0.22 s |

- The tone at -6.144 MHz, N = 1024, peaked in bin 819 at -12.28 dBFS: it
  falls between two bins, so it reads lower
- With the tone off the highest bin was at -132.4 dBFS
- The loopback is digital, so the floor here is the arithmetic of the DDS
  and the module, not receiver noise
- Afterwards the contract test and `make exit-test` passed, with no kernel
  fault
