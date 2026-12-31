# spectrum-v1

Power spectrum module: registers, arithmetic, payload scale and timing.

Status: version 1.2.0, RTL simulated bit-exact against its model, average
and peak, at paced and at full input rate, with any count of FFTs per row
from 1 to 65535; implemented in the partition and as the static spectrum
(release `d9b93444`), and run on the board, where a loopback tone reads
correctly at every FFT size, the share of samples used matches the cycle
count and the rows come on time (`make spectrum-test`).  Version 1.1.0
took a power-of-two count only.
Version 1.0.0 sent the average only and used no sample that arrived during
an FFT.  The UI draws both values as lines and either one as a waterfall;
see [`ui.md`](ui.md).

Source: `hw/ip/spectrum_v1/spectrum_v1.v`, ROM `spectrum_v1_rom.v`, memories
`hw/ip/common/sdp_ram.v`, model `tb/spectrum_model.py`, test bench
`tb/spectrum_v1_tb.sv`.  The common registers, streams and frame header are in
[`rm-interface.md`](rm-interface.md).

## What it does

For each output row:

1. collect N samples of RX1, weighting each with a Hann window
2. FFT of N points
3. power of each bin: real squared plus imaginary squared
4. repeat 1 to 3 for `AVG_COUNT` blocks, or `2^AVG_LOG2` while `AVG_COUNT`
   is 0, adding the power per bin and keeping the largest power per bin
5. take log2 of the sum and subtract log2 of the block count, which divides
   by the count; take log2 of the largest; send one frame of N average
   values and N peak values

Two parts run at the same time:

| Part | Job |
|---|---|
| Collector | windows the incoming samples into a free data memory, block after block |
| Engine | transforms a full data memory, adds it into the sums and peaks, frees it, and sends the row after its last block |

- There are two data memories.  While the engine works on one, the
  collector fills the other, so samples are lost only when the collector has
  filled its memory before the engine has freed the other one
- Each data memory is split in two banks by the parity of the address (an
  even or odd count of 1 bits).  The two points of a butterfly differ in one
  address bit, so they are always in different banks: the engine reads both
  in one cycle and writes both in one cycle, one butterfly per cycle
- `SAMPLES_USED` counts the samples that went into an FFT.  Over the same
  time, `SAMPLES_USED` / `INPUT_BEATS` is the share of the signal the
  spectrum saw

| Item | Value |
|---|---|
| `MODULE_ID` | 0x0003 |
| `MODULE_VERSION` | 0x010200 (1.2.0) |
| `ABI_VERSION` | 0x00000101 (1.1): it sends a payload code added in ABI 1.1 |
| `CAPABILITIES` | `channels_supported` = 1 (RX1), `TIMER_FLUSH` = 0, `EXTENSION` = 1 |
| `EXT_VERSION` | 0x0102 (1.2): adds `AVG_COUNT` |
| Payload format | `SPEC_AVG_PEAK_U16`, 0x0005 |
| Input used | `I0` and `Q0`, low 12 bits; RX2 is ignored |

## Extension registers

| Offset | Name | Access | Reset | Valid | Contents |
|---|---|---|---|---|---|
| 0x104 | `FFT_LOG2` | RW | 10 | 8 to 12 | bits 3:0: log2 of the FFT size N, so N is 256 to 4096 |
| 0x108 | `AVG_LOG2` | RW | 4 | 0 to 13 | bits 3:0: log2 of the FFTs per row, so 1 to 8192 |
| 0x10C | `ROW_PERIOD_US` | RW | 100000 | 1000 to 2^32 - 1 | shortest time between row starts, in microseconds |
| 0x110 | `SAMPLES_USED_LO` | RO | 0 | | bits 31:0 of the count of samples that went into an FFT |
| 0x114 | `SAMPLES_USED_HI` | RO | 0 | | bits 63:32 |
| 0x118 | `AVG_COUNT` | RW | 0 | 0 to 65535 | FFTs per row; 0 takes `2^AVG_LOG2`, as in version 1.1 |

- `FFT_LOG2`, `AVG_LOG2`, `ROW_PERIOD_US` and `AVG_COUNT` are sampled at
  `RUN` 0 -> 1.  A value outside its range gives `ERROR_CODE` 0x0001 and the
  module stays idle; `AVG_LOG2` is checked even while `AVG_COUNT` is not 0
- `SAMPLES_USED` counts from reset, like the common counters; the self-test
  does not move it
- `FRAME_BYTES` = 32 + 4 x N, from `FFT_LOG2` as written
- A row starts at `RUN` 0 -> 1 and then every `ROW_PERIOD_US`.  A row that
  takes longer than the period delays the next one, which then starts as
  soon as the row before it has its last block; no row is skipped for it
- Rows keep to the period when the row's blocks and the N + 3 cycles of
  sending it fit in `ROW_PERIOD_US`.  One block takes the longer of
  collecting N samples and the engine time in "What the FFT size changes"

## What the FFT size changes

| N | Bin width at 30.72 MSPS | Bin width at 2.083 MSPS | `FRAME_BYTES` | Engine time per block | Samples for one FFT at 30.72 MSPS |
|---|---|---|---|---|---|
| 256 | 120 kHz | 8.14 kHz | 1056 | 14.7 us | 8.3 us |
| 512 | 60 kHz | 4.07 kHz | 2080 | 30.3 us | 16.7 us |
| 1024 | 30 kHz | 2.03 kHz | 4128 | 63.8 us | 33.3 us |
| 2048 | 15 kHz | 1.02 kHz | 8224 | 135.7 us | 66.7 us |
| 4096 | 7.5 kHz | 0.51 kHz | 16416 | 289.5 us | 133.3 us |

- Bin width is the sample rate divided by N: a larger N separates signals
  that are closer together
- A tone keeps its level at every N.  The noise floor per bin drops by 3 dB
  for each doubling of N, because the same noise is spread over twice as
  many bins
- Engine time is 1 + log2(N) x (N/2 + 21) + N + 21 clock cycles: one
  butterfly per cycle in each of the log2(N) stages, a drain of 21 cycles
  after each, then the power pass of N cycles and its drain
- The logic is the same for every N: the memories are sized for 4096 and a
  smaller N uses part of them

### How much of the signal a row sees

A block is used whole or not at all.  When collecting a block takes longer
than the engine needs for one, every sample is used.  When it takes less,
the collector waits for a free memory and the samples arriving meanwhile
are not used.  With rows back to back, the share used is

    collect time / engine time = (N / sample rate) / (engine cycles / 100 MHz)

| N | Share used at 30.72 MSPS | Highest sample rate with every sample used |
|---|---|---|
| 256 | 56.7 % | 17.4 MSPS |
| 512 | 55.1 % | 16.9 MSPS |
| 1024 | 52.3 % | 16.1 MSPS |
| 2048 | 49.1 % | 15.1 MSPS |
| 4096 | 46.1 % | 14.2 MSPS |

With fewer FFTs than fill the period, the collector waits for the next row
to start, and the share is the count x N samples out of a row period's
worth.  Example at N = 1024 and 30.72 MSPS, 100 ms rows:

| FFTs per row | Row every | Share used |
|---|---|---|
| 16 | 100 ms | 0.53 % |
| 1568, the most that fit | 100 ms | 52.3 % |
| 2048, `AVG_LOG2` 11, the most signal version 1.1 could take | 130.6 ms | 52.3 % |

The most that fit leave less than one block of the period unused, so at
14 MSPS and below a row uses every sample of its blocks but not quite every
sample of the period: 99.87 % at 7.68 MSPS for N = 1024, 98.3 % at
2.083 MSPS for N = 4096, where one block is 2 ms.

Version 1.0.0 needed 2 cycles per butterfly and used no sample that arrived
during an FFT: at most 23 % at N = 1024 and 30.72 MSPS.

## Arithmetic

Every step is integer arithmetic, mirrored exactly by the model.

| Step | Operation | Width |
|---|---|---|
| Window | sample x (131071 - cos), rounded to 12 fraction bits | 25 bits signed |
| Butterfly | `t = b x twiddle` rounded; `a' = (a + t) / 2`, `b' = (a - t) / 2`, both rounded | 25 bits signed, 18-bit twiddles |
| Power | `re^2 + im^2` | 50 bits |
| Sum | over the blocks of a row | 63 bits |
| Log | 256 x log2: position of the leading one, plus a 1024-entry table on the next 10 bits | 16 bits |
| Average | log of the sum minus log of the block count, kept between 0 and the peak of the bin | 16 bits |
| Peak | the largest log of the power of each block | 16 bits |

- The peak is kept as a log value.  log2 never decreases as its input
  grows, so the largest log is the log of the largest power; 16 bits per
  bin need 2 block RAM tiles where 50 would need 6
- log2(sum / count) = log2(sum) - log2(count), so the divide is a
  subtraction.  The module takes the log of the count once at each start,
  through the same table.  The two lookups put the average within 1.6 steps
  (0.019 dB) of the exact log of the sum over the count, in the model over
  random signals and counts up to 1568.  A rounding step can put it just
  above the peak or below 0, so it is kept between them
- For a power-of-two count this is the 1.1.0 average wherever that average
  is 2^10 or more; below, 1.1.0 dropped the low bits of the sum before the
  log, and 1.2.0 keeps them
- No bin's power reaches 2^46: the Hann window halves the mean input, and a
  12-bit complex sample has a magnitude under 2^11.5, so with 12 fraction
  bits the magnitude stays under 2^22.5.  65535 blocks therefore sum to
  under 2^62, and the 63-bit sum memory of version 1.1 holds them.  The
  model checks the bound on every block it computes

- The window is `0.5 - 0.5 cos(2 pi n / N)`, taken from the FFT's own cosine
  table through its second read port, so there is no separate window ROM
- Halving at every stage makes the result `X[k] / N`.  No stage can
  overflow, so the `SATURATED` flag is never set
- Twiddles are 18 bits: with 16 bits their rounding put a floor about 90 dB
  under a full-scale tone, above the noise of the 12-bit samples at N = 4096

## Payload

`SPEC_AVG_PEAK_U16`: N average values, then N peak values, 16 bits each,
four per beat, the lowest bin in bits 15:0.

- Value = 256 x log2(power): the average power of the row's blocks in the
  first half, the largest power any of them had in the second.  0 means the
  power was 0.  The largest possible value is 12799
- A peak value is never below the average value of its bin.  A steady tone
  reads the same in both; a burst in one of M blocks reads its full level in
  the peak and 10 log10(M) dB less in the average
- Bin order is the same in both halves
- Bin 0 is the center frequency.  Bins 1 to N/2 - 1 are above it, bins N/2
  to N - 1 below it, so a display swaps the two halves
- One step is 3.0103 / 256 = 0.0118 dB
- A full-scale tone at a bin center reads 11263 (43.996 x 256).
  dB relative to full scale = (value - 11263) x 0.0118

Frame header fields:

| Field | Value |
|---|---|
| `payload_bytes` | 4 x N |
| `first_sample_index` | `sample_index` of the first sample of the row's first block |
| `input_samples_per_frame` | 0: rows are started by a timer |
| `payload_channels` | 1 (RX1) |
| `DISCONTINUITY` | an input beat since the previous frame carried `discontinuity` |
| `FRAMES_DROPPED` | a whole row period passed while one frame was waiting on the output: two row period ticks during one frame |

## Size

Version 1.2.0 implemented in the partition against release `d9b93444`:
2134 LUTs (15.2 %), 27.5 block RAM tiles (68.8 %) and 10 DSP blocks (16.7 %).
45 LUTs more than 1.1.0 for the count, the wider leading-one search and the
subtraction; no more block RAM.  Timing met at 100 MHz, worst setup slack
+0.458 ns in the static part; `pr_verify` passes.  Partial bitstream
1080160 bytes.

Version 1.1.0 implemented in the partition against static build
`f2c0d908`, module build `f2c0d908`:

| Resource | Used | Partition | Share | `null-v1` |
|---|---|---|---|---|
| LUTs | 2089 | 14000 | 14.9 % | 573 |
| Block RAM (36 kbit tiles) | 27.5 | 40 | 68.8 % | 0 |
| DSP blocks | 10 | 60 | 16.7 % | 0 |

- Timing is met at 100 MHz; the worst path of the whole design, +0.332 ns
  of slack, is in the static part.  `pr_verify` passes against the static
  build.  Partial bitstream 1059616 bytes

- Block RAM: 12 tiles for the two data memories, 7 for the power sums, 2
  for the peaks, 4 for the two output rows, 2 for the twiddle table, half a
  tile for the log2 table
- The partition budget is 70 % of each resource (STA-09); block RAM is
  the one close to it
- The size is set by the largest FFT.  A module limited to 1024 points would
  need about a quarter of the block RAM
- Each ROM port must be read whole into one register.  Read into two
  outputs joined in one assignment, the twiddle table was built from LUTs
  (until module build `41f8adad`, 2192 LUTs).  With only the cosine half of
  the window port connected, synthesis trimmed the other half and built
  that port as a ROM of its own, one tile more

Version 1.0.0 in the partition, against static build `39920693`: 1464
LUTs, 17.5 tiles, 10 DSP blocks; timing met, `pr_verify` passed.

## Quiesce and self-test

- `RUN` 1 -> 0 drops `s_axis_tready` at once.  A frame already on the output
  is sent complete; a row still being collected or computed is abandoned.
  `IDLE` follows within 25 cycles, or at the end of the frame
- The self-test feeds 8192 values from an internal shift-register sequence
  through the whole path at N = 4096 with 2 FFTs per row, so the average and
  the peak differ, and folds the 2048 output words into the same 32-bit
  signature register as `null-v1`
- Expected `SELFTEST_SIGNATURE` 0x2F31FBDD, the same as 1.1.0: the
  self-test row is 1.1.0's bit for bit, since its weakest average, 6319, is
  far above 2^10 (2560); it takes about 62000 cycles, 0.62 ms

## Verification

`make sim` runs, for this module:

| Check | Pass condition |
|---|---|
| model against floating point | 4 and 3 FFTs per row: a full-scale tone reads within 0.06 dB at every N in the average and the peak; strong bins agree within 0.06 dB; no peak below its average.  4 FFTs, the signals 1.1.0 was checked on: bins near the rounding floor within 1.05 dB in the average and 2.26 dB in the peak |
| division by the count | 4 and 3 FFTs per row: every average within 0.01 log2 units (0.03 dB) of log2(sum / count) of the model's own integer sums |
| model against 1.1.0 | 1, 2, 4 and 16 FFTs per row: no bin differs from 1.1.0 where its average is 2^10 or more; the sum bound holds for 65535 blocks |
| ROM | the committed `spectrum_v1_rom.v` equals what the model generates |
| paced input | a beat every 8 cycles or more, which the engine always keeps up with: every output word of 17 rows equal to the model, average and peak, over all five sizes, 1 to 16 FFTs per row by `AVG_LOG2` and 3, 5 and 7 by `AVG_COUNT`, one of them with `AVG_LOG2` 3 to show `AVG_COUNT` wins, random output stalls and random gaps; `SAMPLES_USED` counts every beat sent |
| full-rate input | a beat every 1, 2 or 3 cycles, faster than the engine, with 1, 2, 3 and 16 FFTs per row: the test bench logs the input offset of every block the module starts and checks each block takes consecutive beats; after the run the model recomputes each logged row from those blocks and every word must match.  Recorded: 53 % of the beats used at N = 1024 and a beat every 3 cycles |
| log of the count | for 1, 2, 3, 784, 1568, 2048, 7841, 8192, 15683 and 65535 FFTs per row, the module's 256 x log2 of the count, read a few cycles after the start, equals the model's |
| frame header | sequence, first sample index, flags, payload length |
| quiesce | inside the FFT: idle, no frame, clean next run; inside a frame: frame completed |
| stalled output | the next frame carries `FRAMES_DROPPED` and the counter moves |
| invalid configuration | each register out of range gives `ERROR_CODE` 1; `AVG_LOG2` 14 and `AVG_COUNT` 65536 are out of range |
| self-test | passes with the model's signature in under 10 ms |

On the board, `make spectrum-test` (`tools/spectrum-test.py`) loads the
module through the service at each FFT size while the TX1 DDS tone runs
through the AD9363 digital loopback.  Nothing is transmitted.

| Check | Pass condition |
|---|---|
| `N = <size>` | the switch ends in `ACTIVE`; the strongest bin, in the average and the peak, is the bin of the tone; its level is within +1.0 and -2.5 dB of the DDS amplitude; its peak within 0.2 dB of its average; it stands 40 dB above the median bin; no peak below its average; 8 to 11 rows per second |
| `negative tone` | a tone below the center frequency peaks in the upper half of the bins |
| `tone off` | no bin above -60 dBFS |
| `static <size>`, `coverage <size>`, `gap-free <size>` | the static spectrum, see [`static-spectrum.md`](static-spectrum.md) |
| `restore` | `null-v1` is loaded again and `ACTIVE` |

Version 1.2.0, run on 2026-11-30 at 30.72 MSPS, the same tone, 16 FFTs per
row:

| N | Strongest bin | Average | Peak | Median bin | Rows/s | Switch |
|---|---|---|---|---|---|---|
| 256 | 32 | -12.05 dBFS | -12.05 dBFS | -96.3 dBFS | 10.0 | 0.31 s |
| 512 | 64 | -12.05 dBFS | -12.05 dBFS | -99.8 dBFS | 10.0 | 0.31 s |
| 1024 | 128 | -12.05 dBFS | -12.05 dBFS | -102.8 dBFS | 10.0 | 0.31 s |
| 2048 | 256 | -12.06 dBFS | -12.06 dBFS | -106.3 dBFS | 10.0 | 0.26 s |
| 4096 | 512 | -12.07 dBFS | -12.07 dBFS | -109.1 dBFS | 10.0 | 0.31 s |

- Negative tone at -6.144 MHz, N = 1024: bin 819, -12.28 dBFS in both; tone
  off: highest bin -132.4 dBFS

Version 1.1.0, run on 2026-11-20 at 30.72 MSPS, tone at 3.84 MHz and 0.25
of full scale (-12.04 dBFS):

| N | Strongest bin | Average | Peak | Median bin | Rows/s | Switch |
|---|---|---|---|---|---|---|
| 256 | 32 | -12.05 dBFS | -12.05 dBFS | -96.5 dBFS | 10.0 | 0.26 s |
| 512 | 64 | -12.05 dBFS | -12.05 dBFS | -99.5 dBFS | 9.5 | 0.25 s |
| 1024 | 128 | -12.05 dBFS | -12.05 dBFS | -102.5 dBFS | 10.0 | 0.31 s |
| 2048 | 256 | -12.06 dBFS | -12.06 dBFS | -105.9 dBFS | 10.0 | 0.26 s |
| 4096 | 512 | -12.07 dBFS | -12.07 dBFS | -109.1 dBFS | 10.0 | 0.25 s |

- Negative tone at -6.144 MHz, N = 1024: bin 819, -12.28 dBFS in both; tone
  off: highest bin -132.4 dBFS
- The share of samples used, measured on the static spectrum, is in
  [`static-spectrum.md`](static-spectrum.md)

Version 1.0.0, run on 2026-11-15, same settings:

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
