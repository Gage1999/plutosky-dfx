# fm-v1

FM broadcast receiver module: tuner, filters, discriminator and audio; registers, scales, payload and timing.

Status: reviewed in step C1 (drafted 2026-12-01, every call decided by
2026-12-03).  Step C2, the integer model, done 2026-12-03.  Step C3, RTL
and test bench, done 2026-12-04: equal to the model word for word in
`make sim`.  Step C4, built and checked on the board 2026-12-04
(`make fm-test`).  Step C5, the service and the mock, done 2026-12-04: the
contract test passes on both.  Step C6, the browser side, done 2026-12-04:
the FM card plays the audio (`ui.md`, "FM card"), and the profile is
offered.  Left for the user and the long runs: listening to an underrun's
fades and a center change, and 30 minutes of drift.
The text follows the decisions in "Decided at review"; "Calls" keeps the
options as first put.  Widths, rounding and
coefficients are fixed by the model, `hw/ip/fm_v1/tb/fm_model.py`:
"Arithmetic" lists them and "Changed by the model" what C2 changed.

The common registers, streams and frame header are in `rm-interface.md`.
Decided before this draft (2026-11-30): the name `fm-v1`, module ID 4,
payload `AUDIO_S16`, mono audio at 48 kHz in 16 bits (this review moved
the audio to 24 bits in a 32-bit word, `AUDIO_S32`), broadcast (200 kHz)
first with the width a setting, stereo and RDS in a later version
(`project-definition.md`, NBFM-01 to NBFM-03).

## What it does

```mermaid
flowchart LR
    IN[RX1 at the radio rate] --> TUNE[tuner: oscillator and mixer]
    TUNE --> CIC[CIC filter, divide by R]
    CIC -->|480 kHz| HB[channel filter, divide by 2]
    HB -->|240 kHz| DISC[discriminator: angle, then difference]
    DISC --> DE[de-emphasis]
    DE --> AF[audio filter, divide by 5]
    AF -->|48 kHz| DC[DC removal] --> OUT[AUDIO_S32 frames]
    HB --> PWR[channel power]
    HB --> SQ[squelch decision] -->|bit 0| OUT
    DISC --> OFS[frequency total]
    DISC --> SWP[peak swing]
```

At the default radio rate, 30.72 MSPS:

| Stage | Rate in | Rate out | Job |
|---|---|---|---|
| Tuner | 30.72 MHz | 30.72 MHz | moves the chosen station to 0 Hz |
| CIC filter | 30.72 MHz | 480 kHz | first, coarse rate drop, by R = 64, with adders only |
| Channel filter | 480 kHz | 240 kHz | passes +-100 kHz flat, undoing the CIC's droop; removes from +-140 kHz |
| Discriminator | 240 kHz | 240 kHz | the turn of the signal's phase from one sample to the next is the audio |
| De-emphasis | 240 kHz | 240 kHz | undoes the treble boost every broadcast transmitter adds |
| Audio filter | 240 kHz | 48 kHz | keeps 0 to 15 kHz; removes the 19 kHz pilot, the stereo part and RDS |
| DC removal | 48 kHz | 48 kHz | removes the steady level a tuning error leaves |

- 30720000 / 64 = 480000, / 2 = 240000, / 5 = 48000: 640 input samples
  make one audio sample, all by whole numbers
- A broadcast station swings its carrier by up to 75 kHz.  With the audio
  on top, the signal fills about +-90 kHz for mono and +-130 kHz with
  stereo and RDS; stations in one area are usually 400 kHz or more apart
- The discriminator's output at 240 kHz holds every part of the broadcast
  signal up to 120 kHz: mono audio 0 to 15 kHz, pilot 19 kHz, stereo
  23 to 53 kHz, RDS 57 kHz.  A later stereo or RDS version taps this point

| Item | Value |
|---|---|
| `MODULE_ID` | 0x0004 |
| `MODULE_VERSION` | 0x010000 (1.0.0) |
| `ABI_VERSION` | 0x00000102 (1.2): `AUDIO_S32` is an ABI 1.2 code |
| `CAPABILITIES` | `channels_supported` = 1 (RX1), `TIMER_FLUSH` = 0, `EXTENSION` = 1 |
| `EXT_VERSION` | 0x0100 (1.0) |
| Payload format | `AUDIO_S32`, 0x0006 |
| Input used | `I0` and `Q0`, low 12 bits; RX2 is ignored |

## Sample rates it accepts

R = radio rate / 480 kHz must be a whole number from 5 to 128 (F1,
decided).  There is no fractional resampler.

| Radio rate | R | Works |
|---|---|---|
| 61.44 MSPS | 128 | yes; above 30.72 MSPS the radio flags the rate as unguaranteed (RAD-07) |
| 30.72 MSPS, the default | 64 | yes |
| 23.04, 15.36, 12, 7.68, 3.84 MSPS | 48, 32, 25, 16, 8 | yes |
| 2.4 MSPS | 5 | yes, the lowest |
| 2.083, 4, 6, 10, 20 MSPS | 4.34, 8.33, 12.5, 20.8, 41.7 | no: not a whole number |

- The service writes R; the module does not know the radio rate
- Loading `fm-v1` sets the radio to 30.72 MSPS, so the user never picks a
  rate to listen
- A rate written while `fm-v1` runs moves to the nearest whole R from 5 to
  128: 20 MSPS gives 20.16 MSPS (R = 42), 4 MSPS gives 3.84 MSPS (R = 8).
  The reply gives the rate set
- At 30.72 MSPS the radio sees 30 MHz at once, more than the whole FM
  band (88 to 108 MHz), so any station can be chosen without retuning the
  radio, limited by the radio's analog bandwidth (`rf_bandwidth_hz`)

## Tuning

The tuner multiplies each input sample by a turning phasor that moves the
station's frequency to 0 Hz.  Its phase advances by `TUNE_STEP` per input
sample, a 32-bit number where 2^32 is one full turn:

    TUNE_STEP = round(offset x 2^32 / radio rate), modulo 2^32
    offset = station frequency - radio center frequency

The center frequency is the one the radio reports, not the one asked for:
asked for 98 MHz, the radio tuned 97999998 Hz, and the asked-for value
would leave every station 2 Hz off.

Example: radio at 98.0 MHz and 30.72 MSPS, station 99.9 MHz.  The offset is
+1.9 MHz, so `TUNE_STEP` = round(1900000 x 4294967296 / 30720000) =
265639253 (0x0FD55555).  A station 0.5 MHz below the center gives
-69905067, written as 4225062229 (0xFBD55555).

- One step of `TUNE_STEP` is 7.2 mHz at 30.72 MSPS: any station frequency
  is reached exactly enough
- The phase is 32 bits; its top 12 bits address a quarter-wave sine table
  of 1024 entries of 18 bits, taken at the middle of each step.  The 20
  bits below them, the leftover angle d from that middle, correct the
  table's values by one Taylor step (F3): sin(a + d) = sin(a) + d x
  cos(a), cos(a + d) = cos(a) - d x sin(a).  Three multipliers: one turns
  d into radians, two form the corrections
- Spurs: the worst over 65 tuning steps, 17 on the US grid and 48 at
  random, is 123 dB under the signal; the table alone would leave 70 dB.
  A spur is a faint copy of every signal in view at another frequency, so
  a strong station 70 dB down could land on a weak one
- The mixer and the Taylor step take every input beat, up to 61.44 MSPS,
  so their multipliers are not shared: 7 DSP blocks
- Usable offsets: the station's +-100 kHz must sit inside the radio's
  analog bandwidth, so |offset| <= `rf_bandwidth_hz` / 2 - 100 kHz:
  +-10.9 MHz at the 22 MHz `fm-v1` sets
- The radio leaves a small bump at its center frequency, from the chip's
  own DC offset and oscillator leakage: about -52 dBFS at gain 71.  With
  the station 150 kHz or more from the center, the channel filter removes
  it completely.  Closer, it lands in the channel.  The UI warns below
  150 kHz

Distortion and noise the bump adds to a 1 kHz tone at 25 kHz swing (none
at all: -121 dB):

| Bump under the station | On the station | 100 kHz away | 150 kHz or more away |
|---|---|---|---|
| 12 dB | -24 dB | -56 dB | no change |
| 22 dB | -34 dB | -77 dB | no change |
| 32 dB | -44 dB | -97 dB | no change |
| 42 dB | -54 dB | -116 dB | no change |

- Stations on the US grid are 200 kHz apart, so every center frequency is
  within 100 kHz of some channel.  The service parks the center on a quiet
  spot instead (call F10, "Service and browser")

## Filters

### CIC filter

Five integrators at the input rate, a rate drop by R, then five combs at
480 kHz.  It needs no multiplier, which matters at up to 61.44 M samples
per second.

| Effect | Value |
|---|---|
| Level at 75 kHz from the station, relative to 0 Hz | -1.76 dB |
| Level at 100 kHz, the channel edge | -3.15 dB |
| Signals that fold onto the channel (380 kHz and more from the station) | at least 61 dB down at R = 64 and above; 60.9 dB at R = 16, 59.3 dB at R = 5 |
| A station 400 kHz away, at its center | 71.9 dB down |

- The channel filter after it undoes the droop (F2, decided), so a
  station's level and power read the same anywhere in the channel
- The CIC multiplies the level by R^5: 2^30 at R = 64.  The module divides
  by the next power of two up, 2^ceil(5 log2 R), which is exact when R is a
  power of two.  Other R lose a little level: 0.45 dB at R = 48, 2.35 dB
  at R = 5.  The service corrects the power readout for it
- Inside widths: 16-bit mixer output plus 5 log2(128) = 35 bits of growth,
  51 bits

### Channel filter

63 taps at 480 kHz, symmetric: 32 different coefficients.  Only every
second output is computed.  Its response rises toward the channel edges by
what the CIC loses there, so the two together are flat (F2).

| Item | Value |
|---|---|
| CIC and channel filter together, over +-100 kHz | within 0.002 dB at R = 64 and 128, 0.003 dB at R = 32; up to 0.012 dB high at R = 16, 0.047 dB at R = 8, 0.12 dB at R = 5 |
| Stopband | from +-140 kHz, 74 dB down |

- The coefficients suit R = 64.  The CIC's droop changes a little at small
  R, which is the rise in the table
- It is not a half-band filter.  A half-band lets every other tap be zero
  only when its response is symmetric about 120 kHz, a quarter of
  480 kHz, and the rise toward the edges breaks that symmetry.  32
  multiplies per output instead of 14 still fit the one shared multiplier
- Together with the CIC, a signal more than 140 kHz from the station
  reaches the discriminator at least 61 dB down.  The CIC sets that limit,
  for signals 380 kHz and more away (table above)
- Designed by least squares with equal weight on both bands, rounded to
  18 bits; the taps are `CHANNEL_HALF` in the model

### Discriminator

FM puts the audio in the frequency, and frequency is how fast the phase
turns.  The module takes the angle of each 240 kHz sample by CORDIC (a
series of fixed small rotations, adders and shifts only) and subtracts the
angle before it (call F4).

- Angles are 16-bit numbers where 65536 is one full turn.  The difference
  of two angles, kept to 16 bits, wraps by itself: +-32768 is half a turn,
  +-120 kHz at 240 kHz
- One count is 240000 / 65536 = 3.66 Hz of frequency
- 16 bits are enough: rounding an angle leaves a small error in each
  sample, and the difference moves that error above 15 kHz, where the
  audio filter removes it.  At 60 dB carrier-to-noise the 16-bit angle
  adds no measurable audio noise over floating point
- A station swinging 75 kHz turns 75 / 240 of a turn per sample at most,
  112.5 degrees, well inside the half turn that can be told apart
- The size of the signal does not enter: a weak station gives the same
  audio level as a strong one, only noisier
- The first output after `RUN` 0 -> 1 is 0: no angle comes before it

### De-emphasis

Transmitters boost the treble before sending (pre-emphasis), and the
receiver cuts it back with a gentle low-pass, which also cuts the hiss FM
adds at high frequencies.  The corner is set by a time constant: 75 us in
the Americas and South Korea, 50 us almost everywhere else (call F5).

    y = y + alpha x (x - y),  alpha = 1 - exp(-1 / (240000 x tau))

| Setting | `DEEMPH_ALPHA` (alpha x 65536) | Level at 1 kHz | at 15 kHz | Analog curve at 15 kHz |
|---|---|---|---|---|
| 75 us | 3542 | -0.87 dB | -17.02 dB | -17.07 dB |
| 50 us | 5240 | -0.41 dB | -13.60 dB | -13.66 dB |
| off | 0 | 0 dB | 0 dB | |

- Done at 240 kHz, the digital filter stays within 0.05 dB of the analog
  curve up to 15 kHz.  The same filter at 48 kHz would be 1.4 dB off at
  15 kHz
- It also lowers the pilot by 19 dB and the stereo part by more before
  the audio filter sees them

### Audio filter

255 taps at 240 kHz, symmetric: 128 different coefficients.  Only every
fifth output is computed, which is the drop to 48 kHz.

| Item | Value |
|---|---|
| Passband | 0 to 15 kHz, within +-0.003 dB |
| Stopband | from 19 kHz, 77 dB down |
| Delay | 127 samples, 0.53 ms |

- Broadcast audio ends at 15 kHz.  The 19 kHz pilot, sent at a tenth of
  the full swing, ends up about 100 dB under full modulation after the
  de-emphasis and this filter
- Anything left above 24 kHz would fold into the audio at 48 kHz; the
  filter removes it by more than 60 dB
- Designed by least squares, stopband weighted 3, with 60 Lawson
  reweightings toward equal ripple, rounded to 18 bits; the taps are
  `AUDIO_HALF` in the model

### DC removal

    y = x - x_previous + (1 - 2^-11) x y_previous

A tuning error, or the radio's crystal being a few parts per million off,
leaves a steady level in the audio: 2 kHz off reads 546 counts.  This
one-pole high-pass removes it: corner 3.7 Hz, 0.07 dB lost at 30 Hz,
settles in about 43 ms.  The error itself is reported in `FREQ_TOTAL`.

### Squelch

With no station the discriminator turns pure noise into loud hiss: about
-21 dBFS RMS with peaks at -10 dBFS, against -8 dBFS RMS for a full-swing
tone.  The module decides when there is no usable station and marks those
samples; it never changes them (call F6).  The service does the muting.

- Every 256 samples at 240 kHz, 1.07 ms, the module takes the mean of
  I^2 + Q^2 after the channel filter, in the units of `CHANNEL_POWER`
- The squelch opens when that power reaches `SQUELCH_THRESHOLD` and closes
  when it falls below `SQUELCH_THRESHOLD` - `SQUELCH_HYSTERESIS`
- While closed, bit 0 of each audio sample, `SQUELCHED`, is 1.  The audio
  itself is kept, for tests and for listening under the squelch
- `SQUELCH_THRESHOLD` 0 turns it off, the reset value: bit 0 is then
  always 0
- On noise alone the 1.07 ms power varies by 0.28 dB RMS, and one window
  in 10000 strays 1 dB.  The 3 dB hysteresis is far outside that, so the
  squelch does not chatter
- Power, not the noise above the audio, decides: stations in the US may
  carry subcarriers at 67 and 92 kHz, which a noise squelch reads as noise
- The narrowband version uses the same squelch, where it matters more:
  voice channels are silent most of the time

## Arithmetic

Fixed by the model in C2.  "Round" is add half, then shift right.

| Stage | Widths and rounding |
|---|---|
| Input | `I0` and `Q0`, low 12 bits, signed |
| Oscillator table | 1024 entries of round((2^17 - 1) x sin(2 pi (m + 0.5) / 4096)), 18 bits; the phase's top 2 bits pick the quadrant, the next 10 the entry or its mirror |
| Taylor step | d = the phase's low 20 bits - 2^19, signed.  delta = round(d x 102944 / 2^12), radians x 2^34 (102944 = 2 pi x 2^14).  sin = 4 sin_a + round(delta x cos_a / 2^32), cos = 4 cos_a - round(delta x sin_a / 2^32): 20 bits |
| Mixer | round((I cos + Q sin) / 2^16) and round((Q cos - I sin) / 2^16): 16 bits, 8 times the input |
| CIC | 51-bit integrators and combs, wrapping.  Output round(x / 2^(ceil(5 log2 R) - 8)): 24 bits, 2^11 times the input at a power-of-two R |
| Channel filter | 63 taps of 18 bits, 2^17 = 1; the sum rounded by 2^17 and saturated to 24 bits; every second output |
| CORDIC | I and Q times 2^6 into 32-bit x and y; a quarter turn first when x < 0; 16 rotations by atan(2^-k); the angle in 22 bits (6 fraction), rounded to 16.  Worst error 0.88 counts for inputs of 2^12 and up |
| Discriminator | 16-bit difference of angles, wrapping; 0 for the first after `RUN` |
| De-emphasis | 25-bit state, 8 fraction bits: y += round(alpha x (x x 2^8 - y) / 2^16); alpha 0 passes x x 2^8 |
| Audio filter | 255 taps of 18 bits, 2^19 = 1; the sum rounded by 2^19; every fifth output |
| DC removal | state with 12 more fraction bits: s += (x - x_prev) x 2^12 - round(s / 2^11); out = round(s / 2^12) |
| Audio word | saturated to 24 bits, in bits 31:8 |
| Power | exact I^2 + Q^2 of the channel filter's output; summed over 256 and 8192 samples; 256 x log2 from the leading one and the 10 bits below it, the table of `spectrum-v1`, less 256 x 8 or 256 x 13, kept from 0 to 65535 |

- The squelch starts closed at `RUN` 0 -> 1, until its first decision;
  it marks nothing while `SQUELCH_THRESHOLD` is 0
- Checked against floating point (`--check`): at every R from 5 to 128 the
  audio differs by 122 dB under a full-swing tone, and nothing saturates
- Coefficients and tables are kept in the model as integers, so the ROMs
  do not depend on the host's floating point; `--check` confirms a fresh
  design rounds to the same values

## Audio scale

An audio sample is the frequency swing at that moment over 120 kHz, as a
fraction of full scale (2^31), below the de-emphasis corner.  The counts
below are in units of 2^16, the top 16 bits of the word:

| Swing | Counts of 2^16 | Level |
|---|---|---|
| 75 kHz, full modulation | 20480 | -4.1 dBFS |
| 67.5 kHz, full audio with a 10 % pilot | 18432 | -5.0 dBFS |
| 7.5 kHz | 2048 | -24.1 dBFS |
| 2 kHz | 546 | -35.6 dBFS |

- 24 bits carry signal, bits 31:8 (C2); bits 7:2 are 0 and bits 1:0 are
  `SETTLING` and `SQUELCHED`.  Each bit is about 6 dB: 16 bits would
  leave a floor 93 dB under a full-swing tone after de-emphasis, which a
  strong station reaches (1.4 dB more noise at 50 dB carrier-to-noise,
  8 dB at 60 dB); 24 bits leave 141 dB, never the limit in real
  reception.  The module's rounding, this word included, adds 0.015 dB
  of audio noise at 60 dB carrier-to-noise and 0.08 dB at 70 dB
- More than about 24 bits would carry nothing: the browser turns each
  sample into a 32-bit float, which keeps 24 bits
- Bits 1:0 are at most 3 x 2^-31 of full scale, 177 dB down: a reader
  that does not clear them hears no difference

- No gain stage: a loud station peaks near -5 dBFS, and the browser sets
  the volume
- A sample beyond full scale is clipped and the frame carries `SATURATED`.
  Only noise with no station can come close

## Readouts

All are updated at the end of each window of 8192 samples at 240 kHz,
34.1 ms, back to back (calls F7 and F12):

| Register | Contents | Use |
|---|---|---|
| `CHANNEL_POWER` | 256 x log2 of the mean of I^2 + Q^2 after the channel filter, over the last window | signal strength in the channel, for tuning and for setting the squelch, which takes the same measure over 1.07 ms |
| `FREQ_TOTAL` | signed 64-bit running total of the discriminator output since `RUN` 0 -> 1, as it stood at the end of the last window | how far the station is from the tuned frequency, over any span of windows |
| `MEASUREMENTS` | count of windows finished | tells a new reading from an old one, and how many windows lie between two |
| `SWING_PEAK` | the highest and the lowest discriminator output over the last 32 windows, 1.09 s | the station's whole modulation, before de-emphasis: audio, pilot, stereo, RDS and subcarriers together |

- Offset in Hz between two readings: (T2 - T1) / ((M2 - M1) x 8192) x
  3.66, with T the total and M the window count.  Two readings in a row
  give one window; readings 293 windows apart give 10 s.  None is lost,
  however slowly or unevenly the service reads
- Example: a station 1.2 kHz above the tuned frequency averages 327.7
  counts, so the total grows by about 2684000 per window
- The music moves the carrier: on a recording of 99.9 MHz single windows
  read -5.3 to +3.6 kHz, 1 s averages +7 to +365 Hz, the whole 2 s +87 Hz.
  The spread shrinks about as the span grows, so the service averages
  several seconds, restarting after a retune.  A test tone reads exact
- The reading is the radio's crystal error plus the station's own: US
  rules allow a broadcast station 2 kHz, though most are within a few Hz
- At the largest possible swing the total takes 37 years to overflow
- Channel power needs no long average: an FM signal's strength does not
  move with the music, only with noise and fading
- One step of `CHANNEL_POWER` is 0.0118 dB, as in `spectrum-v1`.  A
  full-scale tone, 2048 at the input, reads 11264 (256 x 44) when R is a
  power of two.  At other R the CIC's level adds 512 x log2(R^5 /
  2^ceil(5 log2 R)) steps: -200 (-2.35 dB) at R = 5.  The service turns
  the reading into dBFS
- Reading: `MEASUREMENTS`, then `CHANNEL_POWER` and both words of
  `FREQ_TOTAL`, then `MEASUREMENTS` again; if it moved, read again.
  `CHANNEL_POWER` or `SWING_PEAK` alone is one word and needs no check

Peak swing:

- `SWING_PEAK` bits 15:0 are the highest, bits 31:16 the lowest, signed,
  in the counts of the audio scale: 3.66 Hz each, 75 kHz is 20480.  One
  word holds both, so one read gives a matching pair
- It covers 32 windows, not one, so a reader at any pace from every
  frame down to once a second sees every peak.  Single 34.1 ms windows
  read once per 40 ms frame would leave about one in seven unread
- The module keeps each window's highest and lowest in a 32-entry ring;
  at each window end it takes the extremes of the ring, 32 cycles
- Swing = max(highest - offset, offset - lowest) x 3.66 Hz, with the
  offset from `FREQ_TOTAL` in counts.  Without it a station 2 kHz off
  would read 2 kHz high on one side
- Samples while `SETTLING` is marked are left out, so a retune's burst
  does not read as swing.  A window with no samples left holds nothing.
  Until the first window after `RUN` 0 -> 1 ends, the register reads
  0x7FFF8000, the lowest above the highest: no reading yet
- It sees the discriminator's whole band, to 120 kHz, not only the audio:
  whatever the channel filter's edge lets through, 100 to 140 kHz from
  the station, shows in it and not in the audio.  On the loopback a DDS
  spur pair 78 dB under the tone, 127.5 kHz either side of it, moves a
  steady tone's reading +-4 counts (15 Hz) while its audio holds within
  0.3 counts
- On the recordings: 99.9 MHz, about 36 dB above the noise, read 75.8 kHz
  in the median window and 78.8 to 82.8 kHz in `SWING_PEAK` (the model,
  2 s).  With noise
  added, the median window rose 0.6 kHz at 30 dB carrier-to-noise, 5 kHz
  at 20 dB and 19 kHz at 12 dB
- 95.1 MHz, about 6 to 8 dB above the noise, reads the 120 kHz limit.
  Below about 12 dB the noise now and then slips the phase a whole turn,
  a click, and each click is a spike to the limit.  So the reading means
  something only on a station well above the noise, which the signal
  meter beside it shows
- Multipath shows too.  Over 60 s of 99.9 MHz (2026-12-03) the median
  window read 75.8 kHz and 99 % of windows at most 81.8 kHz, but 6 of
  1757 windows held one sample of 93 to 107 kHz, each where the signal's
  size dipped for a moment, so 11 % of the 1.09 s readings showed over
  90 kHz.  Kept as it is (C2 review): a median of 3 samples before the
  peak, or the second highest sample per window, would reject most of
  them (0.1 % and 1.9 % of readings) but read real peaks low (2.5 and
  1.2 kHz at the median)

## Extension registers

| Offset | Name | Access | Reset | Valid | Contents |
|---|---|---|---|---|---|
| 0x104 | `DECIMATION` | RW | 64 | 5 to 128 | R: input samples per 480 kHz sample |
| 0x108 | `TUNE_STEP` | RW, live | 0 | any | phase step per input sample; 2^32 is one turn |
| 0x10C | `WIDTH` | RW | 0 | 0 | channel width: 0 is broadcast, 200 kHz.  Narrow widths take the next codes in a later version |
| 0x110 | `DEEMPH_ALPHA` | RW, live | 3542 | 0 to 65535 | de-emphasis alpha x 65536; 0 turns it off |
| 0x114 | `FRAME_SAMPLES` | RW | 1920 | 48 to 2048, a multiple of 4 | audio samples per frame |
| 0x118 | `CHANNEL_POWER` | RO | 0 | | see "Readouts" |
| 0x11C | `FREQ_TOTAL_LO` | RO | 0 | | bits 31:0 of `FREQ_TOTAL`; see "Readouts" |
| 0x120 | `FREQ_TOTAL_HI` | RO | 0 | | bits 63:32, signed |
| 0x124 | `MEASUREMENTS` | RO | 0 | | windows finished since `RUN` 0 -> 1 |
| 0x128 | `SQUELCH_THRESHOLD` | RW, live | 0 | 0 to 65535 | power that opens the squelch, in `CHANNEL_POWER` units; 0 turns it off |
| 0x12C | `SQUELCH_HYSTERESIS` | RW, live | 255 | 0 to 65535 | how far below the threshold it closes, in the same units: 255 is 3.0 dB |
| 0x130 | `SETTLING_HOLD` | RW, live | 0 | 0 or 1 | bit 0, 1: every audio sample is marked `SETTLING` and a `TUNE_STEP` write is taken at once.  1 -> 0: marking goes on 4 ms more |
| 0x134 | `SWING_PEAK` | RO | 0x7FFF8000 | | bits 15:0 highest, bits 31:16 lowest discriminator output over the last 32 windows, signed; see "Readouts" |

- `DECIMATION`, `WIDTH` and `FRAME_SAMPLES` are sampled at `RUN` 0 -> 1.  A
  value outside its range gives `ERROR_CODE` 0x0001 and the module stays
  idle.  `ERROR_CODE` 0x0002 is an internal overflow, see "Implementation"
- Live registers (F8, decided) may be written while the module runs.
  Every live write takes effect at the next audio-sample boundary, every
  10 x R input beats (C2), so the module and the model agree sample for
  sample.  The filters keep their state, so nothing restarts and none of
  these is heard as a click
- A `TUNE_STEP` write is a retune.  For about 0.13 ms the channel filter
  holds both stations, and the discriminator turns that into a burst: on
  the recordings, three retunes from 99.9 MHz to 95.1 and 99.1 MHz, a
  peak of -7.5 to -13 dBFS, above -60 dBFS for at most 1 ms (48 samples)
  from the new step (C2; the first estimate said 3.6 ms)
- To hide it, the module sets `SETTLING`, bit 1 of each audio sample, from
  the write on, and keeps the old step for 240 audio samples (5 ms) while
  the service fades out.  Then it takes the new step and keeps `SETTLING`
  for 192 samples (4 ms) after the first sample with new input in it:
  432 samples, 9 ms, marked in all, with four times the burst's length
- A `TUNE_STEP` write while `SETTLING` is set replaces the step waiting to
  be taken and starts the 5 ms hold again, so a run of writes stays muted
  until it ends
- `SETTLING_HOLD` covers changes the module cannot see, such as the radio
  moving its center: the service sets it, waits 5 ms for its fade, changes
  the radio and `TUNE_STEP`, then clears it.  However long the radio takes
  to settle, everything between is marked
- The first 192 audio samples after `RUN` 0 -> 1 are marked `SETTLING`
  too (C2): the filters fill from zero, and while the channel filter
  fills, its outer taps' signs turn the angle by half a turn, spikes of
  up to 120 kHz in the discriminator
- The DC removal carries the old station's slowest content across a
  retune and takes it out over about 43 ms.  For stations above the FM
  threshold that is the difference of their tuning errors: 674 Hz is 184
  counts, -45 dBFS; 50 Hz is -67 dBFS.  Such stations share the radio's
  crystal error, so only their own errors count.  It lies below 4 Hz and
  is not marked
- `FRAME_BYTES` = 32 + 4 x `FRAME_SAMPLES`: 7712 at reset

## Timing

The module takes one input beat per cycle at most; at 30.72 MSPS a beat
comes every 3.3 cycles of the 100 MHz clock.

| Stage | Runs at | Cycles per sample at 100 MHz | How |
|---|---|---|---|
| Tuner, CIC integrators | the input rate | 1.6 at 61.44 MSPS | every beat as it arrives |
| CIC combs, channel filter | 480 kHz | 208 | one multiplier, shared by all taps, I and Q: 64 multiplies per 240 kHz output, which has 417 cycles |
| Discriminator, de-emphasis | 240 kHz | 417 | CORDIC one rotation per cycle, about 18 cycles |
| Audio filter, DC removal | 48 kHz | 2083 | one multiplier, 255 taps |

Everything after the CIC runs at fixed rates whatever the radio rate, so
the shared stages have the same time at every rate.

Latency, radio to speaker, as designed.  The limit, from the first long
runs, is median 200 ms and worst 250 ms without the laptop's own output:

| Part | Time |
|---|---|
| Filters | 0.6 ms |
| Filling a 40 ms frame | 40 ms |
| Board to browser | about 20 ms |
| Browser buffer (F11) | 100 ms; up to 200 ms after underruns |
| Laptop audio output | about 10 to 40 ms |
| Total | about 170 to 200 ms; up to about 300 ms at the 200 ms buffer |

## Payload

`AUDIO_S32`: `FRAME_SAMPLES` mono samples, signed 32 bits, oldest first,
two per beat, the oldest in bits 31:0.  Bit 0 of each sample is
`SQUELCHED` ("Squelch"), bit 1 `SETTLING` ("Extension registers").

Frame header fields:

| Field | Value |
|---|---|
| `payload_bytes` | 4 x `FRAME_SAMPLES` |
| `first_sample_index` | `sample_index` of the last input beat that went into the frame's first audio sample |
| `input_samples_per_frame` | 10 x R x `FRAME_SAMPLES`: 1228800 at 30.72 MSPS.  Frames with no gap between them differ by this much in `first_sample_index` |
| `payload_channels` | 1 (RX1) |
| `DISCONTINUITY` | an input beat in the frame carried `discontinuity` |
| `FRAMES_DROPPED` | a frame was skipped: a whole frame finished while the one before it still waited on the output |
| `SATURATED` | a sample in the payload was clipped |

- 25 frames per second at 1920 samples: 192.8 kB/s
- Frames are always full, except one cut short by a quiesce

## Implementation

Step C3.  Source `hw/ip/fm_v1/fm_v1.v`.  Its tables are in
`hw/ip/fm_v1/fm_v1_rom.v`, written by the model (`--write-rom`); `make
sim` fails if the committed file differs.  Test bench
`hw/ip/fm_v1/tb/fm_v1_tb.sv`.

| Unit | Runs | Cycles at 100 MHz |
|---|---|---|
| Input stage: live settings, oscillator, mixer, integrators | each input beat, pipelined, up to one per cycle | 13 stages |
| Combs and shift | each 480 kHz sample | 8 stages |
| Channel filter | every second 480 kHz sample: 32 steps, each two samples added, then times a coefficient, I and Q together | about 38 |
| 240 kHz unit | each 240 kHz sample: squares, CORDIC, discriminator, total and swing, squelch and readouts at window ends, de-emphasis | about 24; 29 at a squelch window's end, 68 at a readout window's |
| Audio filter and DC removal | every fifth 240 kHz sample: 128 steps, then the DC removal | about 136 |
| Output | frames from two buffers in one block RAM | 2 per payload beat |

- The input stage takes `TUNE_STEP`, `SETTLING_HOLD`, `DEEMPH_ALPHA` and
  the squelch registers at the first beat of each audio sample.  Each
  audio sample's settings and `SETTLING` mark travel with it in a
  4-entry queue, so a write never reaches a sample already in the
  pipeline, and the module agrees with the model word for word
- Each filter job keeps the count of samples written since `RUN` as it
  stood when the job started, and reads older history as 0, as the
  model's empty history: the next sample can arrive while a job runs
- A sample that reaches a unit still busy with the one before sets
  `ERROR_CODE` 0x0002, internal overflow.  Each unit needs well under
  its sample period, 417 cycles at 240 kHz, so this marks a fault, not
  load
- The test bench feeds beats faster than the radio, R = 64 at one beat
  per cycle, so every unit runs near its budget

## Size

Measured in the C4 build (2026-12-04, `make rm RM=fm_v1`, placed and
routed in the partition), against the estimate made before the RTL:

| Resource | Estimate | Built | Partition | Share | Budget (STA-09) |
|---|---|---|---|---|---|
| LUTs | about 3000 | 4157 | 14000 | 29.7 % | 70 % |
| Flip-flops | | 4470 | 28000 | 16.0 % | 70 % |
| Block RAM tiles | 5 to 6 | 8 | 40 | 20.0 % | 70 % |
| DSP blocks | about 13 | 19 | 60 | 31.7 % | 70 % |

- Timing is met at 100 MHz: 0.291 ns setup slack in the whole design,
  0.412 ns on the worst path inside the module
- The estimate counted one DSP block per product.  A product wider than
  one block's 25 x 18 bits takes two, chained
- The estimate below is kept for its reasons; the build is the record

- The CIC's 51-bit adders are most of the LUTs.  The block RAM holds the
  two frame buffers, the audio filter's samples and coefficients, and the
  sine and log tables
- Far less block RAM than `spectrum-v1` (27.5 tiles): no filter holds
  more than 255 samples
- The oscillator's Taylor step (F3) costs 3 DSP blocks
- The power sums square 24-bit samples: two DSP blocks, or two passes of
  a shared one
- 32-bit audio words double the two frame buffers, each up to 2048
  samples: from about 2 tiles to 4
- The droop correction (F2) costs 18 more coefficients and 12 more
  samples than a half-band would, and no extra multiplier
- The squelch (F6) costs about 100 LUTs: a second sum of the readout's
  I^2 + Q^2 and a compare, sharing its log table
- `SETTLING` (F8, F10) costs about 50 LUTs: the step held back, a counter
  and the hold bit
- The 64-bit frequency total (F7) costs about 32 flip-flops more than a
  32-bit window sum
- The peak swing (F12) costs about 100 LUTs: two compares at 240 kHz, the
  32-entry ring in LUT memory and its scan

## Quiesce and self-test

- `RUN` 1 -> 0 drops `s_axis_tready` at once.  A frame already on the
  output is sent complete; the frame being filled is abandoned.  `IDLE`
  follows within about 30 cycles, or at the end of the frame
- The self-test feeds the shift-register sequence of `spectrum-v1` into
  the tuner (`I` from bits 11:0, `Q` from bits 27:16), a beat every 3
  cycles, with R = 64, `TUNE_STEP` 0x0FD55555, 75 us de-emphasis and 256
  audio samples.  Each 64-bit beat of two words folds into the same
  32-bit signature register as `null-v1`.  About 491520 cycles, 4.9 ms.
  Expected `SELFTEST_SIGNATURE` 0xADBABD9E, from the model

## Service and browser

Built in steps C5 and C6; listed here so the module's registers fit them.
The service side is in `sw/service/fm.c` and `api.md`, the browser side in
`sw/ui/src/fm.ts` and `player.ts` (`ui.md`, "FM card").

Parameters of the profile:

| Name | Type | Default | Written | Contents |
|---|---|---|---|---|
| `station_hz` | integer, Hz, 88.1 to 107.9 MHz | none: required at load; the UI fills in the last one used | live | the station's frequency (F10); the service derives `TUNE_STEP` |
| `width` | enum | `broadcast` | at start | only `broadcast` in version 1 |
| `deemphasis` | enum: `75us`, `50us`, `off` | `75us` | live | sets `DEEMPH_ALPHA` |
| `frame_samples` | integer, 48 to 2048 | 1920 | at start | audio per frame; 1920 is 40 ms |
| `squelch_dbfs` | number, or `off` | `off` | live | channel power that opens the squelch; sets `SQUELCH_THRESHOLD` |
| `squelch_hysteresis_db` | number | 3 | live | sets `SQUELCH_HYSTERESIS` |
| `monitor` | boolean | false | live | plays the audio under the squelch |

Rules:

- Loading `fm-v1` sets the radio: 30.72 MSPS, `rf_bandwidth_hz` 22 MHz
  and the center at 98.0 MHz.  22 MHz is above the 20 MHz the AD9363 is
  guaranteed for, so the radio card shows its "unguaranteed" note; the
  20 MHz setting measured 21 MHz wide.  The radio card shows the new
  values.  Unloading `fm-v1` leaves the radio as it is
- Then it parks the center (F10): it steps the tuner across the spots
  100 kHz apart within 1 MHz of 98.0 MHz, reads `CHANNEL_POWER` at each,
  and moves the center to the quietest, under `SETTLING_HOLD` so none of
  it is heard.  About 1.5 s.  The band, 88.1 to 107.9 MHz, stays inside
  the usable +-10.9 MHz from any center within 1 MHz of 98.0
- After that the service never moves the center by itself.  The user may
  set it by hand on the radio card, and a Reduce interference control on the FM
  card runs the park again
- A radio rate written while `fm-v1` runs moves to the nearest whole R
  from 5 to 128, and the reply gives the rate set
- A radio change while `fm-v1` runs that would put the station outside the
  usable band is refused (409); change the station first.  Other radio
  changes are taken: for a new center frequency the service rewrites
  `TUNE_STEP` under `SETTLING_HOLD`, and for a new rate it restarts the
  stream (a new epoch)
- The frequency offset in Hz goes in the status once a second, averaged
  over several seconds of `FREQ_TOTAL` and restarted after a retune
- With each audio frame the service reads `CHANNEL_POWER` and
  `SWING_PEAK`, one read each in the real-time audio thread, and sends
  channel power in dBFS and the swing in Hz with that frame (F12).  25
  readings a second feels live while turning an antenna, needs no extra
  messages, and goes on while the audio is squelched, as setting the
  squelch needs
- The service mutes samples marked `SQUELCHED` or `SETTLING` before the
  audio goes to the browser: it fades out over the first 5 ms (240
  samples) of a marked run and back in over the 5 ms after it, so the
  mute does not click.  With `monitor` on it leaves `SQUELCHED` samples as
  they are
- The fade looks at each sample as it comes, never ahead: looking ahead
  across the end of a 40 ms frame would hold back a whole frame
- The threshold is an absolute power, so a gain change moves the noise
  floor under it; the service may later set it from the band's noise
  floor instead
- The service's audio path, from the module's frame to the clients'
  sockets, runs at real-time priority, as the recorder's capture thread
  does.  While a recording downloaded at the link's full rate, a normal
  thread was held off for up to 240 ms, more than the browser's buffer; a
  real-time one for 36 ms
- Every audio frame goes to every client: 25 frames per second, exempt
  from the 20 per second limit that paces the other streams (call F9)
- As built (C5 review): the readouts travel in a 40-byte frame header,
  channel power in 0.01 dBFS and the swing in Hz.  The park is the load's
  `PARK` stage, so `ACTIVE` means parked, and `POST /api/v1/mode/park` runs
  it again.  The hardware thread, which takes the frames, and the
  WebSocket senders run at real-time priority, below the recorder's
  capture thread
- On the board through the service (2026-12-04): the load with its park
  takes 1.7 s; 99.9 MHz reads -15.6 dBFS at the automatic gain of 73 dB,
  a peak swing of 77.2 kHz and an offset of +387 Hz over 5 s.  The longest
  a frame waited, through a gain change and a park, was 11.6 ms

Browser:

- Playback starts from a button; browsers refuse sound before a click
- Each frame is played as a scheduled audio buffer at 48 kHz (F11), each
  starting where the one before ends; the browser converts to the
  laptop's own rate.  An AudioWorklet would need HTTPS or localhost, and
  the board serves plain HTTP
- The player is one small part of the UI behind a narrow interface, so a
  worklet could replace it later without touching the module, the service
  or the API
- The buffer is the audio scheduled ahead of the speaker; its target
  starts at 100 ms.  An underrun is the speaker running out before the
  next frame arrives.  Playback then resumes with the target 40 ms
  higher, up to 200 ms: past that the total latency would pass 300 ms.
  After a calm stretch the target eases back toward 100 ms
- Underruns are counted from 1 s after Play and shown (NBFM-03)
- The board's and the laptop's clocks differ by up to about 100 parts per
  million: 4.8 samples a second, which would empty or overflow a 100 ms
  buffer in about 17 minutes
- The page resamples each frame, playing slightly fast or slow as the
  buffer level steers it, within 0.1 % of 48 kHz.  100 ppm of drift is
  0.17 cents of pitch; the 0.1 % that eases the target back is 1.7 cents
  and sheds 40 ms in 40 s.  People notice about 5 cents.  Dropping or
  repeating a sample instead would jump a 10 kHz tone by 75 degrees, a
  tick
- Steering sheds only 60 ms a minute, so a backlog is dropped instead: once
  the queue is more than 150 ms over its target, the page fades out what is
  playing and starts again at the target, with about 45 ms of silence at the
  100 ms target.  It happens when the audio device stalls after Play while
  frames keep coming, or when frames held up by the network arrive at once.
  The audio dropped since Play is shown beside the queue; it is not an
  underrun.  Added 2026-12-21
- The page does its own interpolation, 32 taps, about 1.5 million
  multiplies a second, not the browser's playback rate: Chrome's
  interpolates linearly, which can dull 15 kHz by up to 5 dB
- Each time a frame is scheduled, the page also schedules the volume to
  ramp to 0 over the last 5 ms of the audio queued so far, replacing the
  ramp before.  A frame in time moves the ramp on; if none comes the ramp
  runs, so a gap starts with a fade, not a click.  The first frame after
  an underrun fades in over 5 ms
- Three meters (F12), each shown when the audio it describes plays, not
  when its frame arrives 100 to 200 ms earlier; the page knows each
  frame's play time:
  - Signal: channel power in dBFS, from the frame
  - Swing: the peak swing in kHz and as a share of 75 kHz, from the
    frame.  It covers the last 1.09 s, so it holds its peaks by itself
  - Level: computed in the browser from the samples as received, after
    the service's mute and before the volume control.  RMS over the last
    300 ms and the highest peak of the last second, in dBFS.  A 1 kHz
    tone at full modulation reads -4.1 dBFS peak and -7.1 dBFS RMS
- A new epoch empties the buffer (UI-05)
- Presets (UI-09): stations the user saves with "Save as preset", kept in
  the browser; none are built in
- As built (C6): the interpolator blends the two nearest of 512 phases of
  its 32 taps, about 3 million multiplies a second.  The target eases back
  10 ms every 10 s after 30 s without an underrun.  The queue shown is the
  audio ahead when a frame comes, before it is added, which the steering
  holds at the target

## Later versions

The structure takes these as additions, not rework:

| Version | Adds |
|---|---|
| Narrowband widths, 25 and 12.5 kHz | a channel filter dividing by 5 after this one, so the discriminator runs at 48 kHz; a voice audio filter with a 300 Hz high-pass; 750 us de-emphasis; the squelch from this version.  New `WIDTH` codes |
| Stereo | a pilot lock on the 19 kHz tone at the discriminator output, before de-emphasis; a stereo payload format (an ABI minor bump) |
| RDS | the 57 kHz data decoded in the module, sent as records the service parses |

## Verification

| Step | Check |
|---|---|
| C2, model | the integer model against floating point; the filter responses against the tables above, the CIC and channel filter flat as listed at R = 5, 16, 64 and 128; the oscillator's worst spur at least 120 dB down over many tuning steps; with the same 12-bit samples in, carrying a station at 60 dB carrier-to-noise, the module's rounding, the output word included, raises the audio noise by at most 0.1 dB over floating point; a retune between two stations of the recording leaves nothing above -60 dBFS outside the samples marked `SETTLING`; WAV files from recordings of 99.9 and 95.1 MHz, listened to by the user; `SWING_PEAK` on the same recordings as under "Readouts".  Passed 2026-12-03, and the user listened to both: `hw/ip/fm_v1/tb/fm_model.py --check`; `--decode FILE --station HZ` writes the WAV files and readouts; `--retune FILE --station HZ --station HZ` |
| C3, test bench | every output word equal to the model, at several R, with live writes at audio-sample boundaries, quiesce, invalid settings and self-test, in the manner of `spectrum-v1`.  Passed 2026-12-04 in `make sim`: five cases at R = 5, 8, 16, 64 and 128, all 5184 audio words of 91 frames equal to the model, every header field, with retunes, a retune under `SETTLING_HOLD`, de-emphasis changes, the squelch opening and closing, readouts at two window ends, random output back-pressure, frames dropped while the output stalled, quiesce with a frame held, clipping and `SATURATED`, seven invalid settings, and the self-test signature |
| C4, board | through the AD9363 digital loopback, nothing transmitted: one DDS tone at a known offset reads that offset from two `FREQ_TOTAL` readings in a row and its level in `CHANNEL_POWER`; the tone stepped in level opens the squelch at `SQUELCH_THRESHOLD` and closes it 3 dB lower; a `TUNE_STEP` write marks about 10 ms `SETTLING`.  Two tones, the second at r times the first's size and df away, make an audio tone at df swinging exactly r x df: 1.5 kHz at r = 0.5 and df = 3 kHz, 410 counts, 237 with 75 us de-emphasis.  The same tones read in `SWING_PEAK` from r / (1 - r) x df below the first tone to r / (1 + r) x df above it: 3 kHz below and 1 kHz above, within about a count, with df a little off a divisor of 240 kHz so the samples slide across the cycle.  Passed 2026-12-04 in `make fm-test`, see "Board test": the offset within 0.0001 Hz, `CHANNEL_POWER` within 0.003 dB, the squelch, 432 samples `SETTLING`, the audio tone within 0.01 % flat and with de-emphasis.  At df = 2812.5 Hz, the DDS step nearest 3 kHz, the audio tone is exactly 384 counts.  `SWING_PEAK` is predicted from a capture through the module's own filters, not from the ideal tones: see "Readouts" |
| C5 and C6, mock | the mock plays a 1 kHz tone at full modulation: the level meter reads -4.1 dBFS peak and -7.1 dBFS RMS, within 0.1 dB; channel power and swing arrive with every frame, and the three meters move when the audio plays.  C5 part passed 2026-12-04 in `make svc-test`: the tone at -4.1 dBFS peak and -7.1 RMS within 0.1 dB, readouts in every frame, the park on the mock's quietest spot, live writes, retune marks of 432 samples muted after a 5 ms fade, squelch and monitor, the radio rules.  The meters passed 2026-12-04 in `make ui-test`: the level meter at -4.1 dBFS peak and -7.1 RMS within 0.1 dB, signal and swing from the frames, the offset |
| C5, board | the same contract test against the board, real air at 99.9 MHz: passed 2026-12-04 in `make svc-board-test`, and `make fm-test` through the service |
| C6, board | `make ui-board-test` and `make fm-audio-test` passed 2026-12-04.  While a 30.72 MSPS recording downloaded at 24.5 MB/s for 20 s, all 670 audio frames arrived, none flagged, at most 27 ms behind their own 40 ms clock (3 ms before and after), against the 100 ms queue; the service's longest frame wait was 10.7 ms.  A held page thread made one counted underrun.  Still open: hearing that underrun's fades and a center change, and the 30-minute run |
| C5 and C6, board | audio while a 30.72 MSPS recording downloads at the link's full rate, with the board's network work at its peak: every audio frame arrives, none missing from the frame count, and the browser's underruns are counted.  The service's audio thread logs its longest delay.  Frames held back on purpose make an underrun that starts and ends with a fade, no click.  Over 30 minutes the buffer stays near its target and the play rate within 0.1 %.  A center change while playing is heard only as the marked dip; the park picks a quiet spot |

### Board test

`make fm-test` (`tools/fm-test.py`) loads the module through the deployed
service at 30.72 MSPS, R = 64, with TX1 DDS tones fed back through the
AD9363 digital loopback.  Nothing is transmitted.  It writes the live
registers and reads the readouts with `devmem` over SSH, and takes the
audio frames from the WebSocket.

- Each tone is a whole number of DDS steps, 30.72 MHz / 65536 = 468.75 Hz,
  read back from the DDS registers: the driver sets the lowest bit of every
  step and reports a rounded frequency
- A capture of 65536 samples is then one whole period of the tones, so it
  gives their sizes and every error the module sees
- `fm-v1` is a test profile in the service until C5: its parameters are
  the start registers, and it is not offered in the UI

| Check | Pass condition |
|---|---|
| `load` | the switch ends in `ACTIVE`, the self-test passed |
| `capture` | the tone within 0.5 Hz of its DDS step, SNR at least 50 dB |
| `offset` | two `FREQ_TOTAL` readings 1 s apart give the tone's offset from the tuned frequency within 0.01 Hz |
| `power` | `CHANNEL_POWER` within 4 steps (0.05 dB) of 11264 + 512 x log2(size / 2048), the size from the capture |
| `swing, 1 tone` and `swing, 2 tones` | `SWING_PEAK` within 1.7 counts of the range predicted from the capture through the CIC and channel filter, over every place the 240 kHz samples can fall |
| `squelch` | with the threshold 0.75 dB above the tone, the tone stepped to 0.25 dB either side of the threshold and of the close level: every sample `SQUELCHED` while closed, none while open |
| `settling` | a `TUNE_STEP` write and the write back each mark 432 samples `SETTLING` |
| `audio, flat` and `audio, 75 us` | two tones 2812.5 Hz apart, the second half the first's size: the audio tone within 0.5 % of ratio x 768 counts, times the de-emphasis response at 240 kHz |
| `health` | `ERROR_CODE` 0, no frame dropped in the module, none flagged `SATURATED` |
| `restore` | `null-v1` is loaded again and `ACTIVE` |

Run 2026-12-04, three times, all passing:

| Check | Board | Predicted |
|---|---|---|
| offset | 12031.2524 Hz | 12031.2524 Hz |
| power | 10239 | 10238.8 |
| swing, 1 tone | 3289 or 3290 / 3281 | 3288.14 to 3288.83 / 3281.84 to 3282.40 |
| swing, 2 tones | 3545 or 3546 / 2515 to 2517 | 3543.84 to 3544.82 / 2515.76 to 2517.76 |
| squelch | closed at -277 and -21, open at +21 and -234, closed at -277 again (steps from the threshold, closing 255 below it) | |
| settling | 432 samples, 9.0 ms | 432 |
| audio, flat | 384.13 counts | 384.15 |
| audio, 75 us | 231.43 counts | 231.44 |

## Decided at review

| # | Decision | Date |
|---|---|---|
| F1 | whole multiples of 480 kHz, 2.4 to 61.44 MSPS, no fractional resampler.  Loading `fm-v1` sets the radio to 30.72 MSPS with the whole band in view; a rate written while it runs moves to the nearest multiple instead of being refused | 2026-12-02 |
| F2 | correct the CIC's droop, built into the channel filter: 63 taps in place of the 51-tap half-band, flat within 0.002 dB over +-100 kHz at R = 32 to 128, at least 70 dB down from 140 kHz | 2026-12-02 |
| F3 | a tuner in the module: 32-bit oscillator and mixer, the 1024-entry table with a Taylor step, worst spur 128 dB down; the station stays off the radio's center | 2026-12-02 |
| F4 | CORDIC angle of each sample, then the 16-bit difference | 2026-12-02 |
| Audio word | 24-bit audio in a 32-bit word, `AUDIO_S32` (0x0006, ABI 1.2) in place of `AUDIO_S16`; full scale +-2^31, the module fills the bits C2's rounding budget needs | 2026-12-02 |
| F5 | de-emphasis a live setting, 75 us by default, 50 us and off, applied at 240 kHz | 2026-12-02 |
| F6 | squelch in the module in version 1, as accepted for N6 (2026-11-16): power over 1.07 ms against a threshold with hysteresis, both live registers, off by default.  The module only marks squelched samples, in bit 0; the service mutes them with a 5 ms fade, and the audio stays in the frames | 2026-12-02 |
| F7 | both readouts, every 34.1 ms: channel power over the last window, and the frequency as a 64-bit running total since the start, so the service averages any span exactly whatever its reading pace | 2026-12-02 |
| F8 | live writes of `TUNE_STEP`, `DEEMPH_ALPHA` and the squelch registers; a retune holds the old step 5 ms and marks about 10 ms `SETTLING` (bit 1), which the service fades out like the squelch; `rm-interface.md` lets a module name live registers | 2026-12-02 |
| F9 | audio frames 40 ms by default, `FRAME_SAMPLES` a register from 48 to 2048 set at start, exempt from the 20 per second limit on frames to each client, as N7 | 2026-12-02 |
| F10 | the user sets the station's frequency, with no default; the service computes from the center the radio reports.  At load the center is parked on the quietest spot within 1 MHz of 98.0 MHz, `rf_bandwidth_hz` 22 MHz; the user may move it by hand or park again.  `SETTLING_HOLD` marks any radio change made while playing | 2026-12-02 |
| F11 | scheduled audio buffers, the player behind a narrow interface; the buffer 100 ms, 40 ms more after each underrun up to 200 ms, easing back; drift taken up by resampling within 0.1 %, with the page's own 32-tap interpolation; a 5 ms fade scheduled ahead of every gap and a 5 ms fade-in after it; the service's audio path at real-time priority.  An AudioWorklet waits for HTTPS on the board, not planned | 2026-12-03 |
| F12 | the level meter in the browser, from the audio as received, before the volume: RMS over 300 ms, the peak of the last second.  A peak swing readout in the module, `SWING_PEAK`: the highest and lowest discriminator output over the last 1.09 s, without `SETTLING` samples.  The service reads channel power and swing with each audio frame and sends them with it, 25 a second; all three meters move when their audio plays | 2026-12-03 |
| C2 review | the model's changes below accepted.  `SWING_PEAK` keeps the highest sample, multipath spikes included: the alternatives read real peaks low | 2026-12-03 |
| C5 API | readouts in a 40-byte audio frame header; the park as the load's `PARK` stage and `POST /api/v1/mode/park`; real-time priority by raising the hardware thread and the WebSocket senders, a separate audio thread kept as the fallback | 2026-12-04 |

## Changed by the model

Accepted by the user at the C2 review, 2026-12-03.

| Change | Why |
|---|---|
| Three multipliers in the Taylor step, not two | d has to be turned into radians (x 2 pi) before the two corrections; 7 DSP blocks at the input rate, about 13 in all |
| The first discriminator output after `RUN` is 0, and the first 192 audio samples are marked `SETTLING` | the filters fill from zero: the first difference had no angle before it, and the channel filter's filling turned the angle by half a turn, spikes that `SWING_PEAK` held for 1.09 s |
| Every live write takes effect at the next audio-sample boundary | one rule for all live registers, so the test bench can compare every word with the model |
| 24 bits of signal in the audio word | the rounding budget is met with room: 0.015 dB at 60 dB carrier-to-noise |
| Retune marks: 432 samples, confirmed | the burst is over 1 ms after the new step, not the 3.6 ms first estimated |
| Corrected figures | spurs 123 dB over 65 steps (128 dB was over 16); flatness 0.003 dB at R = 32; folding 59.3 to 61.1 dB by R; 400 kHz away 71.9 dB; filters 74 dB and 77 dB down |

## Calls

As put to the user at this review; the decisions are above.  The
first-draft number (2026-11-16) is given where the call was raised then.

| # | Call | Options | Recommendation | Why |
|---|---|---|---|---|
| F1 | Sample rates (G4) | whole multiples of 480 kHz, 2.4 to 61.44 MSPS; or any rate, with a fractional resampler | multiples of 480 kHz | every default rate is one; a fractional resampler is a project of its own |
| F2 | Filter chain (N1) | CIC, half-band, audio filter, with no droop correction; or a correction filter after the CIC | no correction | the discriminator reads only the angle, so the 3 dB droop at the channel edge does not reach the audio; the half-band stays cheap |
| F3 | Tuning (N2) | an oscillator and mixer in the module; or the station must sit at the radio's center | oscillator and mixer | any station in a 30 MHz view without retuning, and off the center bump |
| F4 | Discriminator (N4) | CORDIC angle of each sample, then the difference; or each sample times the conjugate of the one before, then a CORDIC angle | angle, then difference | the same result without the complex multiply; the 16-bit difference wraps by itself |
| F5 | De-emphasis (N5) | 75 us, 50 us, off; where | a setting, 75 us by default, applied at 240 kHz | 75 us is the Americas' standard; at 240 kHz it matches the analog curve to 0.05 dB |
| F6 | Squelch (N6) | in the module in version 1; or with the narrowband widths | with the narrowband widths | broadcast stations send all the time; `CHANNEL_POWER` is there for it |
| F7 | Readouts | channel power and frequency offset registers; or none | both | signal strength for tuning, the tuning error, and the C4 board check |
| F8 | Live settings | tuning and de-emphasis written while running; or every change restarts the stream | live | changing station is the common action; a restart means a new epoch, a gap and an emptied audio buffer.  Needs one line in `rm-interface.md`: a module may name live registers |
| F9 | Audio frames (N7) | 40 ms, a register 48 to 2048 samples; fixed; exempt from the 20 per second limit or not | 40 ms default, a register, exempt | 40 ms balances overhead and latency; the register lets C6 and D1 tune latency without a rebuild; a held-back frame is a click |
| F10 | What the user sets | the station's frequency; or its offset from the radio's center | the station's frequency | "99.9 MHz" is what a listener means; the service does the arithmetic and refuses a radio change that would lose the station |
| F11 | Playback (N8, N9) | scheduled audio buffers; or an AudioWorklet.  Buffer 60, 100 or 200 ms | scheduled buffers, 100 ms, drift fixed by dropping or repeating samples | an AudioWorklet runs only on HTTPS or localhost, and the board serves plain HTTP; 100 ms keeps the total near 200 ms, under 300 |
| F12 | Level meter (N10) | in the browser from the audio; or in the module | browser | no hardware, and it shows what is actually played |
