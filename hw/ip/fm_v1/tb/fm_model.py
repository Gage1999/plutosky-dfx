#!/usr/bin/env python3
"""Bit-exact integer model of the fm-v1 datapath, with a floating-point twin.

Mirrors the fixed-point arithmetic of the fm_v1 module: oscillator with a
Taylor step, mixer, CIC, channel filter, CORDIC discriminator, de-emphasis,
audio filter, DC removal, squelch, SETTLING marks and readouts. It is the
reference for the RTL test bench, the source of the coefficient and table
contents, and the step C2 check of the design.
  --design            print freshly designed coefficient tables
  --check             check the design and the integer model against floating point
  --decode FILE       decode stations of a SigMF recording to 24-bit WAV files
  --retune FILE       retune between two stations of a recording and check the marks
  --write-rom FILE    write the tables as the fm_v1_rom Verilog module
  --vectors DIR       write the test bench's input, expected words and case script
"""

import argparse
import json
import math
import sys
import wave
from collections import deque
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

SAMPLE_BITS = 12
CHANNEL_RATE = 480000
DISCRIMINATOR_RATE = 240000
AUDIO_RATE = 48000
MIN_DECIMATION = 5
MAX_DECIMATION = 128
DESIGN_DECIMATION = 64
# input beats per audio sample are 10 x R
AUDIO_PER_CHANNEL = CHANNEL_RATE // AUDIO_RATE

SINE_ENTRIES = 1024
SINE_ONE = (1 << 17) - 1
# 2 pi x 2^14, the largest such scale that fits the multiplier's 18-bit signed port
TWO_PI_SCALED = round(2 * math.pi * (1 << 14))
DELTA_SHIFT = 12
OSC_FRACTION_BITS = 2
CORRECTION_SHIFT = 34 - OSC_FRACTION_BITS
MIXER_SHIFT = 16

CIC_STAGES = 5
CIC_EXTRA_BITS = 8
CHANNEL_TAPS = 63
CHANNEL_BITS = 24
COEF_MAX = (1 << 17) - 1

CORDIC_GUARD_BITS = 6
CORDIC_ITERATIONS = 16
ANGLE_BITS = 16
ANGLE_FRACTION_BITS = 6
CORDIC_ATAN = [round(math.atan(2.0 ** -k) / (2 * math.pi) * (1 << (ANGLE_BITS + ANGLE_FRACTION_BITS)))
               for k in range(CORDIC_ITERATIONS)]
QUARTER_TURN = 1 << (ANGLE_BITS - 2 + ANGLE_FRACTION_BITS)

DEEMPH_FRACTION_BITS = 8
DEEMPH_ALPHA_75US = round(65536 * (1 - math.exp(-1 / (DISCRIMINATOR_RATE * 75e-6))))
DEEMPH_ALPHA_50US = round(65536 * (1 - math.exp(-1 / (DISCRIMINATOR_RATE * 50e-6))))
AUDIO_TAPS = 255
AUDIO_STOP_WEIGHT = 3.0
AUDIO_LAWSON_STEPS = 60
DCR_SHIFT = 11
DCR_FRACTION_BITS = 12
AUDIO_BITS = 24
AUDIO_WORD_SHIFT = 32 - AUDIO_BITS
SQUELCHED = 1
SETTLING = 2

SQUELCH_WINDOW_LOG2 = 8
READOUT_WINDOW_LOG2 = 13
SWING_RING = 32
SWING_EMPTY = (0x7FFF, -0x8000)
HOLD_SAMPLES = 240
SETTLE_SAMPLES = 192

LOG_INDEX_BITS = 10
LOG_FRACTION_BITS = 8
LOG_ROM = [min((1 << LOG_FRACTION_BITS) - 1,
               round((1 << LOG_FRACTION_BITS) * math.log2(1 + (m + 0.5) / (1 << LOG_INDEX_BITS))))
           for m in range(1 << LOG_INDEX_BITS)]
DB_PER_LOG_STEP = 10 * math.log10(2) / (1 << LOG_FRACTION_BITS)

SELFTEST_DECIMATION = 64
SELFTEST_TUNE_STEP = 0x0FD55555
SELFTEST_AUDIO_SAMPLES = 256
SELFTEST_LFSR_SEED = 0xACE1ACE1
SELFTEST_LFSR_TAPS = 0xEDB88320
MISR_SEED = 0xFFFFFFFF
MISR_POLYNOMIAL = 0x04C11DB7

CHUNK_AUDIO = 2048

SINE_TABLE = [round(SINE_ONE * math.sin(2 * math.pi * (m + 0.5) / (4 * SINE_ENTRIES))) for m in range(SINE_ENTRIES)]

# centre tap first, then the taps 1, 2, ... away from it; the shift is the coefficients' scale, 2^shift = 1
CHANNEL_SHIFT = 17
CHANNEL_HALF = [78733, 46036, -8376, -20751, 2501, 12314, -1080, -8132, 549, 5605, -303, -3911, 173, 2715, -100,
    -1854, 58, 1233, -32, -791, 18, 485, -9, -280, 4, 150, -2, -72, 1, 29, 0, -9]
AUDIO_SHIFT = 19
AUDIO_HALF = [73876, 71474, 64550, 53911, 40775, 26602, 12898, 1013, -8028, -13640, -15730, -14666, -11191, -6282,
    -987, 3733, 7145, 8825, 8695, 6993, 4204, 945, -2146, -4530, -5844, -5955, -4955, -3130, -889, 1320, 3095, 4145,
    4337, 3708, 2441, 821, -823, -2184, -3032, -3249, -2845, -1941, -744, 501, 1558, 2245, 2462, 2203, 1552, 661,
    -287, -1110, -1665, -1867, -1705, -1238, -575, 145, 783, 1226, 1406, 1311, 978, 489, -52, -541, -891, -1046,
    -995, -762, -407, -5, 364, 635, 765, 742, 583, 329, 37, -237, -442, -547, -541, -436, -259, -51, 146, 298, 380,
    384, 316, 197, 54, -85, -193, -255, -263, -222, -145, -49, 44, 119, 163, 173, 149, 101, 41, -19, -68, -99, -107,
    -95, -67, -31, 5, 36, 55, 61, 56, 41, 21, 1, -20, -26, -42, -24, -47, -24]


def full_taps(half):
    """Every tap of the symmetric filter whose centre and outer taps are half."""
    return np.array(list(half[:0:-1]) + list(half), np.int64)


def signed(value, bits):
    """Interpret the low bits of value as a two's complement number."""
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def cic_shift(decimation):
    """Right shift after the CIC: ceil(5 log2 R), less the bits kept for the channel filter."""
    return (decimation ** CIC_STAGES - 1).bit_length() - CIC_EXTRA_BITS


def log2_fixed(value):
    """256 * log2(value) from the leading one and the 10 bits below it, looked up; 0 for 0."""
    if value <= 0:
        return 0
    exponent = value.bit_length() - 1
    mantissa = ((value << LOG_INDEX_BITS) >> exponent) & ((1 << LOG_INDEX_BITS) - 1)
    return (exponent << LOG_FRACTION_BITS) + LOG_ROM[mantissa]


def window_power(total, window_log2):
    """A window's mean of I^2 + Q^2 in log units, from its sum; 0 when below one."""
    return min(0xFFFF, max(0, log2_fixed(total) - (window_log2 << LOG_FRACTION_BITS)))


def tune_step(offset_hz, rate):
    """TUNE_STEP for a station offset_hz from the radio's centre at rate samples per second."""
    return round(offset_hz * (1 << 32) / rate) % (1 << 32)


def oscillator(phases):
    """Cosine and sine of each 32-bit phase, scaled by SINE_ONE x 2^OSC_FRACTION_BITS, as the module forms them."""
    table = np.array(SINE_TABLE, np.int64)
    index = phases >> 20
    quadrant = index >> 10
    entry = index & (SINE_ENTRIES - 1)
    straight, mirrored = table[entry], table[SINE_ENTRIES - 1 - entry]
    sin_a = np.choose(quadrant, [straight, mirrored, -straight, -mirrored])
    cos_a = np.choose(quadrant, [mirrored, -straight, -mirrored, straight])
    leftover = (phases & 0xFFFFF) - 0x80000
    delta = (leftover * TWO_PI_SCALED + (1 << (DELTA_SHIFT - 1))) >> DELTA_SHIFT
    half = 1 << (CORRECTION_SHIFT - 1)
    sine = (sin_a << OSC_FRACTION_BITS) + ((delta * cos_a + half) >> CORRECTION_SHIFT)
    cosine = (cos_a << OSC_FRACTION_BITS) - ((delta * sin_a + half) >> CORRECTION_SHIFT)
    return cosine, sine


def cordic_angle(i, q):
    """Angle of each (i, q) in 16-bit turns, 65536 to a turn, as the module's CORDIC forms it."""
    x, y = i << CORDIC_GUARD_BITS, q << CORDIC_GUARD_BITS
    up, down = (x < 0) & (y >= 0), (x < 0) & (y < 0)
    x, y = np.where(up, y, np.where(down, -y, x)), np.where(up, -x, np.where(down, x, y))
    z = np.where(up, QUARTER_TURN, np.where(down, -QUARTER_TURN, 0))
    for k, step in enumerate(CORDIC_ATAN):
        clockwise = y >= 0
        dx, dy = y >> k, x >> k
        x, y = np.where(clockwise, x + dx, x - dx), np.where(clockwise, y - dy, y + dy)
        z = np.where(clockwise, z + step, z - step)
    angle = ((z + (1 << (ANGLE_FRACTION_BITS - 1))) >> ANGLE_FRACTION_BITS) & 0xFFFF
    return angle - ((angle & 0x8000) << 1)


def fir_decimate(history, x, taps, factor):
    """Outputs of an FIR at every factor-th input, the last of each group; returns them and the new history."""
    data = np.concatenate([history, x])
    windows = sliding_window_view(data, len(taps))[factor - 1::factor]
    return windows @ taps[::-1], data[len(data) - len(history):]


def round_shift(values, shift):
    """Round half up and divide by 2^shift."""
    return (values + (1 << (shift - 1))) >> shift


class FmModel:
    """The module from RUN 0 -> 1: integer datapath state, live registers, marks and readouts."""

    def __init__(self, decimation=DESIGN_DECIMATION, tune_step=0, deemph_alpha=DEEMPH_ALPHA_75US,
                 squelch_threshold=0, squelch_hysteresis=255, keep=False, phase=0):
        if not MIN_DECIMATION <= decimation <= MAX_DECIMATION:
            raise ValueError(f"DECIMATION {decimation} outside {MIN_DECIMATION} to {MAX_DECIMATION}")
        self.decimation = decimation
        self.period = AUDIO_PER_CHANNEL * decimation
        self.cic_shift = cic_shift(decimation)
        self.channel_taps = full_taps(CHANNEL_HALF)
        self.audio_taps = full_taps(AUDIO_HALF)
        # phase is 0 at RUN in the module; another start phase only lines up test decodes
        self.step, self.phase, self.pending, self.switch_at = tune_step, phase, None, 0
        self.deemph_alpha = deemph_alpha
        self.squelch_threshold, self.squelch_hysteresis = squelch_threshold, squelch_hysteresis
        # the filters fill after RUN: the first audio samples are marked as after a retune
        self.hold, self.mark_start, self.mark_end = False, 0, SETTLE_SAMPLES
        self.audio_index = 0
        self.integrators = [[0] * CIC_STAGES for _ in range(2)]
        self.combs = [[0] * CIC_STAGES for _ in range(2)]
        self.channel_history = [np.zeros(CHANNEL_TAPS - 1, np.int64) for _ in range(2)]
        self.audio_history = np.zeros(AUDIO_TAPS - 1, np.int64)
        self.angle, self.deemph, self.dcr_input, self.dcr = None, 0, 0, 0
        self.squelch_open, self.squelch_sum, self.squelch_states = False, 0, [True]
        self.readout_sum, self.readout_low, self.readout_high = 0, *SWING_EMPTY
        self.freq_total, self.swing_ring = 0, deque(maxlen=SWING_RING)
        self.readouts, self.squelch_powers = [], []
        self.channel_saturated = self.audio_saturated = 0
        self.clipped = []
        self.keep, self.kept = keep, {"disc": [], "channel_i": [], "channel_q": [], "audio_filtered": []}

    def write_tune_step(self, step):
        """TUNE_STEP written now, at an audio-sample boundary: a retune with the hold and SETTLING marks."""
        if self.hold:
            self.step = step
            return
        if self.audio_index >= self.mark_end:
            self.mark_start = self.audio_index
        self.pending, self.switch_at = step, self.audio_index + HOLD_SAMPLES
        self.mark_end = self.switch_at + SETTLE_SAMPLES

    def write_settling_hold(self, hold):
        """SETTLING_HOLD written now, at an audio-sample boundary."""
        if hold and not self.hold:
            if self.audio_index >= self.mark_end:
                self.mark_start = self.audio_index
            if self.pending is not None:
                self.step, self.pending = self.pending, None
        elif self.hold and not hold:
            self.mark_end = self.audio_index + SETTLE_SAMPLES
        self.hold = hold

    def marked(self, audio_indices):
        """SETTLING for each audio sample index of the current chunk."""
        if self.hold:
            return audio_indices >= self.mark_start
        return (audio_indices >= self.mark_start) & (audio_indices < self.mark_end)

    def tune(self, i, q):
        """Oscillator and mixer over a chunk, taking a pending step at its audio-sample boundary."""
        count, start = len(i), self.audio_index * self.period
        cut = count
        if self.pending is not None and self.switch_at * self.period < start + count:
            cut = self.switch_at * self.period - start
        phases = np.empty(count, np.int64)
        phases[:cut] = (self.phase + self.step * np.arange(cut, dtype=np.int64)) & 0xFFFFFFFF
        self.phase = (self.phase + self.step * cut) & 0xFFFFFFFF
        if cut < count:
            self.step, self.pending = self.pending, None
            phases[cut:] = (self.phase + self.step * np.arange(count - cut, dtype=np.int64)) & 0xFFFFFFFF
            self.phase = (self.phase + self.step * (count - cut)) & 0xFFFFFFFF
        cosine, sine = oscillator(phases)
        half = 1 << (MIXER_SHIFT - 1)
        return (i * cosine + q * sine + half) >> MIXER_SHIFT, (q * cosine - i * sine + half) >> MIXER_SHIFT

    def cic(self, values, part):
        """Five integrators at the input rate, the drop by R, five combs, then the shift to the channel scale."""
        integrators, combs = self.integrators[part], self.combs[part]
        # the integrators wrap modulo 2^64 here and 2^51 in the module: the comb outputs agree while they fit 51 bits
        for stage in range(CIC_STAGES):
            values = np.cumsum(values) + integrators[stage]
            integrators[stage] = int(values[-1])
        values = values[self.decimation - 1::self.decimation]
        for stage in range(CIC_STAGES):
            previous = np.concatenate([[combs[stage]], values[:-1]])
            combs[stage] = int(values[-1])
            values = values - previous
        return round_shift(values, self.cic_shift)

    def channel(self, values, part):
        """Channel filter at 480 kHz, every second output, rounded and saturated to 24 bits."""
        acc, self.channel_history[part] = fir_decimate(self.channel_history[part], values, self.channel_taps, 2)
        out = round_shift(acc, CHANNEL_SHIFT)
        limit = (1 << (CHANNEL_BITS - 1)) - 1
        self.channel_saturated += int(np.count_nonzero((out > limit) | (out < -limit - 1)))
        return np.clip(out, -limit - 1, limit)

    def discriminate(self, ch_i, ch_q):
        """CORDIC angle of each 240 kHz sample, then the 16-bit difference from the one before; 0 for the first."""
        angle = cordic_angle(ch_i, ch_q)
        # the first sample after RUN has no angle before it: its difference is 0, not a spike of up to half a turn
        previous = np.concatenate([[angle[0] if self.angle is None else self.angle], angle[:-1]])
        self.angle = int(angle[-1])
        disc = (angle - previous) & 0xFFFF
        return disc - ((disc & 0x8000) << 1)

    def process(self, i, q):
        """Run whole audio periods of 12-bit (i, q) input; returns the 32-bit audio words, signed."""
        if len(i) % self.period:
            raise ValueError(f"input length {len(i)} is not a multiple of {self.period}")
        i, q = np.asarray(i, np.int64), np.asarray(q, np.int64)
        mixed = self.tune(i, q)
        ch_i, ch_q = (self.channel(self.cic(mixed[part], part), part) for part in range(2))
        disc = self.discriminate(ch_i, ch_q)
        audio_count = len(disc) // (DISCRIMINATOR_RATE // AUDIO_RATE)
        audio_indices = self.audio_index + np.arange(audio_count)
        marks = self.marked(audio_indices)
        self.window_stats(ch_i * ch_i + ch_q * ch_q, disc, np.repeat(marks, DISCRIMINATOR_RATE // AUDIO_RATE))
        if self.keep:
            self.kept["disc"].append(disc)
            self.kept["channel_i"].append(ch_i)
            self.kept["channel_q"].append(ch_q)
        audio = self.audio(self.emphasis(disc))
        completed = (DISCRIMINATOR_RATE // AUDIO_RATE * (audio_indices + 1)) >> SQUELCH_WINDOW_LOG2
        first = int(completed[0])
        closed = np.array(self.squelch_states[first:], bool)[completed - first]
        squelched = closed & (self.squelch_threshold != 0)
        self.audio_index += audio_count
        return (audio << AUDIO_WORD_SHIFT) | (marks.astype(np.int64) * SETTLING) | squelched.astype(np.int64)

    def window_stats(self, power, disc, settling):
        """Squelch decisions every 256 samples at 240 kHz and readouts every 8192, in sample order."""
        first = (self.audio_index * (DISCRIMINATOR_RATE // AUDIO_RATE))
        squelch_size, readout_size = 1 << SQUELCH_WINDOW_LOG2, 1 << READOUT_WINDOW_LOG2
        position = 0
        while position < len(power):
            sample = first + position
            end = min(len(power), position + squelch_size - sample % squelch_size,
                      position + readout_size - sample % readout_size)
            part_power = int(power[position:end].sum())
            part_disc = disc[position:end]
            self.squelch_sum += part_power
            self.readout_sum += part_power
            self.freq_total += int(part_disc.sum())
            kept = part_disc[~settling[position:end]]
            if len(kept):
                self.readout_low = min(self.readout_low, int(kept.min()))
                self.readout_high = max(self.readout_high, int(kept.max()))
            sample_end = first + end
            if sample_end % squelch_size == 0:
                self.squelch_decide()
            if sample_end % readout_size == 0:
                self.readout_latch(sample_end)
            position = end

    def squelch_decide(self):
        """One squelch decision from the last 256 samples' power."""
        level = window_power(self.squelch_sum, SQUELCH_WINDOW_LOG2)
        self.squelch_powers.append(level)
        if self.squelch_threshold == 0 or level >= self.squelch_threshold:
            self.squelch_open = True
        elif level < self.squelch_threshold - self.squelch_hysteresis:
            self.squelch_open = False
        self.squelch_states.append(not self.squelch_open)
        self.squelch_sum = 0

    def readout_latch(self, sample_end):
        """Latch CHANNEL_POWER, FREQ_TOTAL, MEASUREMENTS and SWING_PEAK at the end of a readout window."""
        self.swing_ring.append((self.readout_low, self.readout_high))
        low = min(entry[0] for entry in self.swing_ring)
        high = max(entry[1] for entry in self.swing_ring)
        self.readouts.append({"measurements": len(self.readouts) + 1, "end_sample": sample_end,
                              "channel_power": window_power(self.readout_sum, READOUT_WINDOW_LOG2),
                              "freq_total": self.freq_total, "window_low": self.readout_low,
                              "window_high": self.readout_high,
                              "swing_peak": ((low & 0xFFFF) << 16) | (high & 0xFFFF)})
        self.readout_sum, (self.readout_low, self.readout_high) = 0, SWING_EMPTY

    def emphasis(self, disc):
        """De-emphasis at 240 kHz on the discriminator's counts, kept with 8 fraction bits; alpha 0 passes."""
        out, value, alpha = np.empty(len(disc), np.int64), self.deemph, self.deemph_alpha
        for index, sample in enumerate(disc.tolist()):
            if alpha:
                value += (alpha * ((sample << DEEMPH_FRACTION_BITS) - value) + 32768) >> 16
            else:
                value = sample << DEEMPH_FRACTION_BITS
            out[index] = value
        self.deemph = value
        return out

    def audio(self, emphasized):
        """Audio filter, the drop to 48 kHz, DC removal, then saturation to the 24-bit audio sample."""
        acc, self.audio_history = fir_decimate(self.audio_history, emphasized, self.audio_taps,
                                               DISCRIMINATOR_RATE // AUDIO_RATE)
        filtered = round_shift(acc, AUDIO_SHIFT)
        if self.keep:
            self.kept["audio_filtered"].append(filtered)
        out, previous, state = np.empty(len(filtered), np.int64), self.dcr_input, self.dcr
        for index, sample in enumerate(filtered.tolist()):
            state += ((sample - previous) << DCR_FRACTION_BITS) - ((state + (1 << (DCR_SHIFT - 1))) >> DCR_SHIFT)
            previous = sample
            out[index] = (state + (1 << (DCR_FRACTION_BITS - 1))) >> DCR_FRACTION_BITS
        self.dcr_input, self.dcr = previous, state
        limit = (1 << (AUDIO_BITS - 1)) - 1
        clipped = (out > limit) | (out < -limit - 1)
        self.audio_saturated += int(np.count_nonzero(clipped))
        self.clipped.append(clipped)
        return np.clip(out, -limit - 1, limit)


def run_model(i, q, chunk_audio=CHUNK_AUDIO, **settings):
    """The integer model over whole audio periods of the input; returns the model and its audio words."""
    model = FmModel(**settings)
    usable = len(i) // model.period * model.period
    words = [model.process(i[start:start + chunk_audio * model.period], q[start:start + chunk_audio * model.period])
             for start in range(0, usable, chunk_audio * model.period)]
    return model, np.concatenate(words)


def audio_counts(words):
    """Audio samples as counts of the discriminator scale, 3.66 Hz each, from the 32-bit words."""
    return (np.asarray(words, np.int64) >> AUDIO_WORD_SHIFT) / (1 << DEEMPH_FRACTION_BITS)


def cic_level(offset_hz, decimation):
    """CIC level at offset_hz from the station, relative to 0 Hz, before the division by 2^G."""
    x = np.pi * np.asarray(offset_hz, float) / (decimation * CHANNEL_RATE)
    safe = np.where(x == 0, 1.0, x)
    return np.abs(np.where(x == 0, 1.0, np.sin(decimation * safe) / (decimation * np.sin(safe)))) ** CIC_STAGES


def symmetric_response(half, frequencies, rate):
    """Zero-phase response of the symmetric filter with centre tap half[0] and outer taps half[1:]."""
    k = np.arange(len(half))
    basis = np.where(k == 0, 1.0, 2 * np.cos(2 * np.pi * np.asarray(frequencies, float)[:, None] * k / rate))
    return basis @ np.asarray(half, float)


def least_squares_half(taps, rate, bands, iterations=0):
    """Symmetric FIR fitted by weighted least squares to bands of (start, stop, desired, weight);
    Lawson iterations move the fit toward equal ripple. Returns the centre and outer taps."""
    grid = rate / (16 * taps)
    parts = [(np.linspace(start, stop, int(round((stop - start) / grid)) + 1), desired, weight)
             for start, stop, desired, weight in bands]
    frequencies = np.concatenate([f for f, _, _ in parts])
    target = np.concatenate([desired(f) for f, desired, _ in parts])
    weight = np.concatenate([np.full(len(f), float(w)) for f, _, w in parts])
    k = np.arange(taps // 2 + 1)
    basis = np.where(k == 0, 1.0, 2 * np.cos(2 * np.pi * frequencies[:, None] * k / rate))
    lawson = np.ones(len(frequencies))
    for _ in range(iterations + 1):
        root = weight * np.sqrt(lawson)
        half = np.linalg.lstsq(basis * root[:, None], target * root, rcond=None)[0]
        lawson *= weight * np.abs(basis @ half - target)
        lawson /= lawson.sum()
    return half


def channel_design():
    """Floating-point channel filter: flat with the CIC at R = 64 over +-100 kHz, stopped from 140 kHz."""
    return least_squares_half(CHANNEL_TAPS, CHANNEL_RATE, [
        (0, 100e3, lambda f: 1 / cic_level(f, DESIGN_DECIMATION), 1.0),
        (140e3, 240e3, np.zeros_like, 1.0)])


def audio_design():
    """Floating-point audio filter at 240 kHz: flat to 15 kHz, stopped from 19 kHz."""
    return least_squares_half(AUDIO_TAPS, DISCRIMINATOR_RATE, [
        (0, 15e3, np.ones_like, 1.0), (19e3, 120e3, np.zeros_like, AUDIO_STOP_WEIGHT)], AUDIO_LAWSON_STEPS)


def quantize(half):
    """18-bit coefficients at the largest power-of-two scale that fits; returns the shift and the integers."""
    shift = int(math.floor(math.log2(COEF_MAX / np.max(np.abs(half)))))
    return shift, [int(round(value * (1 << shift))) for value in half]


def float_chain(i, q, decimation, step, alpha, channel_half, audio_half):
    """The same chain in floating point: exact oscillator, unrounded filters and angle; audio in counts."""
    phases = (step * np.arange(len(i), dtype=np.int64)) & 0xFFFFFFFF
    scale = SINE_ONE * (1 << OSC_FRACTION_BITS) / (1 << MIXER_SHIFT)
    values = (i + 1j * q) * np.exp(-2j * np.pi * phases / 2.0 ** 32) * scale
    for _ in range(CIC_STAGES):
        total = np.concatenate([np.zeros(decimation, complex), np.cumsum(values)])
        values = total[decimation:] - total[:-decimation]
    values = values[decimation - 1::decimation] / 2.0 ** cic_shift(decimation)
    taps = np.array(list(channel_half[:0:-1]) + list(channel_half))
    values = np.concatenate([np.zeros(len(taps) - 1, complex), values])
    channel = sliding_window_view(values, len(taps))[1::2] @ taps
    angle = np.angle(channel) * 32768 / np.pi
    disc = np.diff(angle, prepend=angle[0])
    disc = (disc + 32768) % 65536 - 32768
    emphasized, value = np.empty(len(disc)), 0.0
    for index, sample in enumerate(disc):
        value = value + alpha / 65536 * (sample - value) if alpha else sample
        emphasized[index] = value
    taps = np.array(list(audio_half[:0:-1]) + list(audio_half))
    emphasized = np.concatenate([np.zeros(len(taps) - 1), emphasized])
    filtered = sliding_window_view(emphasized, len(taps))[4::5] @ taps
    audio, previous, state = np.empty(len(filtered)), 0.0, 0.0
    pole = 1 - 2.0 ** -DCR_SHIFT
    for index, sample in enumerate(filtered):
        state = sample - previous + pole * state
        previous = sample
        audio[index] = state
    return audio


def selftest_input():
    """The self-test input: one (i, q) pair from the module's LFSR per input beat."""
    state, i, q = SELFTEST_LFSR_SEED, [], []
    for _ in range(SELFTEST_AUDIO_SAMPLES * AUDIO_PER_CHANNEL * SELFTEST_DECIMATION):
        i.append(signed(state, SAMPLE_BITS))
        q.append(signed(state >> 16, SAMPLE_BITS))
        state = (state >> 1) ^ (SELFTEST_LFSR_TAPS if state & 1 else 0)
    return np.array(i, np.int64), np.array(q, np.int64)


def selftest_signature():
    """Signature the module's self-test must reach: its audio beats folded into the common MISR."""
    _, words = run_model(*selftest_input(), decimation=SELFTEST_DECIMATION, tune_step=SELFTEST_TUNE_STEP)
    words = (words & 0xFFFFFFFF).tolist()
    signature = MISR_SEED
    for low, high in zip(words[0::2], words[1::2]):
        feedback = MISR_POLYNOMIAL if signature >> 31 else 0
        signature = ((signature << 1) & 0xFFFFFFFF) ^ feedback ^ high ^ low
    return signature


def fm_input(rng, seconds, rate, offset_hz, amplitude, tone_hz=1000.0, deviation_hz=75000.0, cnr_db=None):
    """12-bit samples of a station offset_hz from the centre, FM by a tone, with noise at cnr_db in 200 kHz."""
    t = np.arange(int(seconds * rate)) / rate
    phase = 2 * np.pi * offset_hz * t
    if deviation_hz:
        phase += deviation_hz / tone_hz * np.sin(2 * np.pi * tone_hz * t)
    values = amplitude * np.exp(1j * phase)
    if cnr_db is not None:
        sigma = amplitude * math.sqrt(rate / 200e3 / 10 ** (cnr_db / 10) / 2)
        values = values + rng.normal(scale=sigma, size=len(t)) + 1j * rng.normal(scale=sigma, size=len(t))
    limit = 1 << (SAMPLE_BITS - 1)
    return (np.clip(np.round(values.real), -limit, limit - 1).astype(np.int64),
            np.clip(np.round(values.imag), -limit, limit - 1).astype(np.int64))


def tone_and_noise(audio, tone_hz):
    """Power of the tone and of what is left once it, its harmonics below 15 kHz and DC are fitted out."""
    t = np.arange(len(audio)) / AUDIO_RATE
    columns = [np.ones(len(t))]
    for k in range(1, int(15000 // tone_hz) + 1):
        columns += [np.cos(2 * np.pi * k * tone_hz * t), np.sin(2 * np.pi * k * tone_hz * t)]
    basis = np.stack(columns, 1)
    fit = np.linalg.lstsq(basis, audio, rcond=None)[0]
    return (fit[1] ** 2 + fit[2] ** 2) / 2, float(np.mean((audio - basis @ fit) ** 2))


def db(ratio):
    return 10 * math.log10(ratio)


def dbfs(counts):
    """Level of an audio value in counts against the word's full scale, 32768 counts."""
    return 20 * math.log10(max(abs(counts), 1e-12) / 32768)


class Report:
    """Named results with a pass or fail each; the problems are the fails."""

    def __init__(self):
        self.problems = []

    def add(self, name, text, ok=True):
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {text}")
        if not ok:
            self.problems.append(name)


def check_tables(report):
    """The committed coefficients against a fresh design, and the de-emphasis constants."""
    for name, design, shift, half in (("channel", channel_design(), CHANNEL_SHIFT, CHANNEL_HALF),
                                      ("audio", audio_design(), AUDIO_SHIFT, AUDIO_HALF)):
        fresh_shift, fresh = quantize(design)
        worst = max(abs(a - b) for a, b in zip(fresh, half)) if fresh_shift == shift else None
        report.add(f"{name} coefficients", f"{len(half)} unique, scale 2^{shift}, fresh design differs by "
                   f"{worst} LSB at most", worst is not None and worst <= 1)
    report.add("de-emphasis alpha", f"75 us {DEEMPH_ALPHA_75US}, 50 us {DEEMPH_ALPHA_50US}",
               (DEEMPH_ALPHA_75US, DEEMPH_ALPHA_50US) == (3542, 5240))


def check_filters(report):
    """CIC and channel filter together, the stopbands, the audio filter, de-emphasis and DC removal."""
    channel = np.array(CHANNEL_HALF) / (1 << CHANNEL_SHIFT)
    band = np.linspace(0, 100e3, 2001)
    for decimation in (5, 8, 16, 32, 64, 128):
        level = 20 * np.log10(np.abs(cic_level(band, decimation) * symmetric_response(channel, band, CHANNEL_RATE)))
        limit = 0.003 if decimation >= 32 else 0.15
        report.add(f"flatness R = {decimation}", f"{level.min():+.4f} to {level.max():+.4f} dB over +-100 kHz, "
                   f"edge {level[-1]:+.4f} dB", max(abs(level.min()), abs(level.max())) <= limit)
    stop = np.linspace(140e3, 240e3, 2001)
    worst = 20 * np.log10(np.abs(symmetric_response(channel, stop, CHANNEL_RATE)).max())
    report.add("channel stopband", f"{worst:.1f} dB from 140 kHz", worst <= -70)
    combined = np.linspace(-240e3, 240e3, 4801)
    over = 20 * np.log10(np.abs(cic_level(combined, 64) * symmetric_response(channel, combined, CHANNEL_RATE)).max())
    report.add("channel and CIC peak", f"{over:+.3f} dB over the whole 480 kHz", over <= 0.05)
    level75, level100 = (20 * math.log10(cic_level(f, 64)) for f in (75e3, 100e3))
    report.add("CIC droop", f"{level75:.2f} dB at 75 kHz, {level100:.2f} dB at 100 kHz",
               abs(level75 + 1.76) < 0.01 and abs(level100 + 3.15) < 0.01)
    for decimation in (5, 16, 64, 128):
        folds = np.concatenate([np.linspace(k * CHANNEL_RATE - 100e3, k * CHANNEL_RATE + 100e3, 201)
                                for k in range(1, decimation // 2 + 1)])
        fold = 20 * math.log10(cic_level(folds, decimation).max())
        report.add(f"CIC folding R = {decimation}", f"{fold:.1f} dB onto +-100 kHz",
                   fold <= (-61 if decimation >= 64 else -59))
    report.add("station 400 kHz away", f"{20 * math.log10(cic_level(400e3, 64)):.1f} dB at its centre",
               20 * math.log10(cic_level(400e3, 64)) <= -71.5)
    audio = np.array(AUDIO_HALF) / (1 << AUDIO_SHIFT)
    passband = 20 * np.log10(np.abs(symmetric_response(audio, np.linspace(0, 15e3, 1501), DISCRIMINATOR_RATE)))
    report.add("audio passband", f"{passband.min():+.4f} to {passband.max():+.4f} dB to 15 kHz",
               passband.max() - passband.min() < 0.01)
    stopband = 20 * np.log10(np.abs(symmetric_response(audio, np.linspace(19e3, 120e3, 10101),
                                                       DISCRIMINATOR_RATE)).max())
    report.add("audio stopband", f"{stopband:.1f} dB from 19 kHz", stopband <= -60)
    for tau, alpha, at1k, at15k in ((75, DEEMPH_ALPHA_75US, -0.87, -17.02), (50, DEEMPH_ALPHA_50US, -0.41, -13.60)):
        a = alpha / 65536
        levels = [20 * math.log10(abs(a / (1 - (1 - a) * np.exp(-2j * np.pi * f / DISCRIMINATOR_RATE))))
                  for f in (1e3, 15e3)]
        report.add(f"de-emphasis {tau} us", f"{levels[0]:.2f} dB at 1 kHz, {levels[1]:.2f} dB at 15 kHz",
                   abs(levels[0] - at1k) < 0.01 and abs(levels[1] - at15k) < 0.01)
    pole = 1 - 2.0 ** -DCR_SHIFT

    def dcr(f):
        z = np.exp(2j * np.pi * f / AUDIO_RATE)
        return abs((1 - 1 / z) / (1 - pole / z))
    grid = np.linspace(0.1, 50, 50000)
    corner = grid[np.argmin(np.abs(np.array([dcr(f) for f in grid]) - 2 ** -0.5))]
    report.add("DC removal", f"corner {corner:.2f} Hz, {20 * math.log10(dcr(30)):.3f} dB at 30 Hz",
               abs(corner - 3.7) < 0.1 and abs(20 * math.log10(dcr(30)) + 0.07) < 0.01)


def check_oscillator(report, rng):
    """Worst spur over the tuning steps of the US grid at 30.72 MSPS and random steps."""
    rate = 30720000
    steps = [tune_step(100e3 * k + 2, rate) for k in range(-109, 110, 13)]
    steps += [int(step) for step in rng.integers(0, 1 << 32, 48)]
    length = 1 << 18
    window = np.kaiser(length, 22)
    worst = (-1e9, 0)
    for step in steps:
        cosine, sine = oscillator((step * np.arange(length, dtype=np.int64)) & 0xFFFFFFFF)
        spectrum = np.abs(np.fft.fft((cosine + 1j * sine) * window)) ** 2
        peak = int(np.argmax(spectrum))
        distance = np.abs((np.arange(length) - peak + length // 2) % length - length // 2)
        spur = db(spectrum[distance > 16].max() / spectrum[peak])
        worst = max(worst, (spur, step), key=lambda pair: pair[0])
    report.add("oscillator spurs", f"worst {worst[0]:.1f} dBc over {len(steps)} steps (step 0x{worst[1]:08X})",
               worst[0] <= -120)


def check_cordic(report, rng):
    """The CORDIC angle against the exact angle of the same integer inputs, by input size."""
    texts, ok = [], True
    for bits in (8, 12, 16, 20, 23):
        angle = rng.uniform(-math.pi, math.pi, 20000)
        size = (1 << bits) - 1
        i, q = np.round(size * np.cos(angle)).astype(np.int64), np.round(size * np.sin(angle)).astype(np.int64)
        exact = np.arctan2(q, i) * 32768 / math.pi
        error = (cordic_angle(i, q) - exact + 32768) % 65536 - 32768
        texts.append(f"2^{bits} {np.abs(error).max():.2f}")
        ok &= bits < 12 or bool(np.abs(error).max() <= 1.0)
    report.add("CORDIC error", "worst in angle counts by size: " + ", ".join(texts), ok)


def check_against_float(report, rng):
    """The rounding budget at 60 dB carrier to noise, and the integer model against floating point."""
    rate, offset = 30720000, 1.9e6
    step = tune_step(offset, rate)
    skip, budget_skip = AUDIO_RATE // 10, AUDIO_RATE * 4 // 10
    channel = channel_design()
    audio = audio_design()
    for cnr, alpha in ((60, DEEMPH_ALPHA_75US), (70, DEEMPH_ALPHA_75US), (60, 0)):
        # the DC removal's start-up tail decays over about 0.3 s to below the 70 dB carrier-to-noise floor
        i, q = fm_input(rng, 0.6, rate, offset, 1024, cnr_db=cnr)
        model, words = run_model(i, q, decimation=64, tune_step=step, deemph_alpha=alpha)
        fixed = audio_counts(words)[budget_skip:]
        exact = float_chain(i, q, 64, step, alpha, channel, audio)[budget_skip:len(fixed) + budget_skip]
        tone_f, noise_f = tone_and_noise(exact, 1000.0)
        _, noise_i = tone_and_noise(fixed, 1000.0)
        added = db(noise_i / noise_f)
        label = f"{cnr} dB CNR, de-emphasis {'75 us' if alpha else 'off'}"
        report.add(f"rounding budget {label}", f"audio SNR {db(tone_f / noise_f):.1f} dB in floating point, "
                   f"the module's rounding adds {added:+.4f} dB", cnr != 60 or added <= 0.1)
    for decimation, offset_hz in ((5, 0.5e6), (16, 1.9e6), (64, -10.9e6), (128, 10.0e6)):
        rate = decimation * CHANNEL_RATE
        step = tune_step(offset_hz, rate)
        i, q = fm_input(rng, 0.12, rate, offset_hz, 1024)
        model, words = run_model(i, q, decimation=decimation, tune_step=step)
        fixed = audio_counts(words)[skip:]
        exact = float_chain(i, q, decimation, step, DEEMPH_ALPHA_75US, channel, audio)[skip:len(fixed) + skip]
        tone, _ = tone_and_noise(exact, 1000.0)
        difference = db(np.mean((fixed - exact) ** 2) / tone)
        report.add(f"integer against float R = {decimation}", f"difference {difference:.1f} dB under the tone, "
                   f"{model.channel_saturated + model.audio_saturated} saturated",
                   difference <= -90 and model.channel_saturated + model.audio_saturated == 0)


def check_readouts(report, rng):
    """Audio scale, FREQ_TOTAL, CHANNEL_POWER of a full-scale tone, squelch power spread, self-test."""
    rate, offset = 30720000, 1.9e6
    step = tune_step(offset, rate)
    i, q = fm_input(rng, 0.05, rate, offset + 75e3, 2047, deviation_hz=0)
    model, _ = run_model(i, q, decimation=64, tune_step=step, keep=True)
    disc = np.concatenate(model.kept["disc"])[2000:]
    report.add("audio scale", f"a carrier 75 kHz off reads {disc.mean():.2f} counts", abs(disc.mean() - 20480) < 0.5)
    i, q = fm_input(rng, 0.2, rate, offset + 1200, 2047, deviation_hz=0)
    model, _ = run_model(i, q, decimation=64, tune_step=step)
    steps = np.diff([entry["freq_total"] for entry in model.readouts])[1:]
    expected = 1200 * 65536 / 240000 * 8192
    report.add("FREQ_TOTAL", f"a carrier 1.2 kHz off adds {steps.min()} to {steps.max()} per window, "
               f"expected {expected:.1f}", np.abs(steps - expected).max() < 50)
    powers = [entry["channel_power"] for entry in model.readouts[1:]]
    full_scale = 2 * (SAMPLE_BITS - 1 + 3 + CIC_EXTRA_BITS) << LOG_FRACTION_BITS
    report.add("CHANNEL_POWER full scale", f"a 2047 tone reads {min(powers)} to {max(powers)}; full scale, 2048, "
               f"is {full_scale}", abs(np.median(powers) - full_scale) <= 3)
    noise_sigma = 40
    i = np.round(rng.normal(scale=noise_sigma, size=int(0.5 * rate))).astype(np.int64)
    q = np.round(rng.normal(scale=noise_sigma, size=int(0.5 * rate))).astype(np.int64)
    model, _ = run_model(i, q, decimation=64, tune_step=step)
    spread = np.std(model.squelch_powers[4:]) * DB_PER_LOG_STEP
    report.add("squelch power on noise", f"{spread:.3f} dB RMS over 1.07 ms windows", spread <= 0.35)
    report.add("self-test signature", f"0x{selftest_signature():08X}")


def read_recording(path):
    """Samples (pairs of int16), sample rate and centre frequency of a SigMF recording."""
    path = Path(path)
    meta = json.loads(path.with_suffix(".sigmf-meta").read_text())
    if meta["global"]["core:datatype"] != "ci16_le":
        raise ValueError(f"{path}: datatype {meta['global']['core:datatype']}, not ci16_le")
    samples = np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)
    return samples, int(meta["global"]["core:sample_rate"]), int(meta["captures"][0]["core:frequency"])


def decode(samples, rate, centre, station_hz, retune=None, keep=False, seconds=None, phase=0):
    """The integer model over a recording; retune is (audio sample index, new station) or None."""
    if rate % CHANNEL_RATE:
        raise ValueError(f"{rate} samples per second is not a whole multiple of {CHANNEL_RATE}")
    model = FmModel(rate // CHANNEL_RATE, tune_step(station_hz - centre, rate), keep=keep, phase=phase)
    total = len(samples) if seconds is None else min(len(samples), int(seconds * rate))
    total = total // model.period * model.period
    words, position = [], 0
    while position < total:
        if retune is not None and model.audio_index == retune[0]:
            model.write_tune_step(tune_step(retune[1] - centre, rate))
            retune = None
        end = min(total, position + CHUNK_AUDIO * model.period)
        if retune is not None:
            end = min(end, retune[0] * model.period)
        block = np.asarray(samples[position:end], np.int64)
        words.append(model.process(block[:, 0], block[:, 1]))
        position = end
    return model, np.concatenate(words)


def write_wav(path, words):
    """The audio samples as a 48 kHz mono 24-bit WAV file."""
    audio = (np.asarray(words, np.int64) >> AUDIO_WORD_SHIFT).astype("<i4")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(3)
        out.setframerate(AUDIO_RATE)
        out.writeframes(audio.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def offset_counts(model):
    """The station's mean discriminator output over a decode, from the first and last FREQ_TOTAL readouts."""
    readouts = model.readouts
    return (readouts[-1]["freq_total"] - readouts[0]["freq_total"]) / ((len(readouts) - 1) << READOUT_WINDOW_LOG2)


def describe_readouts(model):
    """Channel power, frequency offset and swing from a decode's readouts, in plain units."""
    readouts = model.readouts
    if len(readouts) < 2:
        return "too short for readouts"
    hz_per_count = DISCRIMINATOR_RATE / 65536
    span = offset_counts(model)
    full_scale = (2 * (SAMPLE_BITS - 1 + 3 + CIC_EXTRA_BITS) << LOG_FRACTION_BITS) + \
        2 * round(256 * math.log2(model.decimation ** CIC_STAGES / 2 ** (cic_shift(model.decimation) + CIC_EXTRA_BITS)))
    power = np.median([entry["channel_power"] for entry in readouts]) - full_scale
    windows = [max(entry["window_high"] - span, span - entry["window_low"]) * hz_per_count / 1e3
               for entry in readouts if entry["window_high"] >= entry["window_low"]]
    registers = [max(signed(entry["swing_peak"], 16) - span, span - signed(entry["swing_peak"] >> 16, 16))
                 * hz_per_count / 1e3 for entry in readouts[SWING_RING - 1:]]
    text = (f"channel power {power * DB_PER_LOG_STEP:.1f} dBFS, offset {span * hz_per_count:+.0f} Hz, "
            f"swing median window {np.median(windows):.1f} kHz")
    if registers:
        text += f", SWING_PEAK {min(registers):.1f} to {max(registers):.1f} kHz"
    return text


def decode_stations(path, stations, out_dir, seconds):
    """Decode each station of a recording to a WAV file and describe its readouts."""
    samples, rate, centre = read_recording(path)
    out_dir.mkdir(parents=True, exist_ok=True)
    for station in stations:
        model, words = decode(samples, rate, centre, station, seconds=seconds)
        name = out_dir / f"{Path(path).name.removesuffix('.sigmf-data')}-{station / 1e6:.1f}MHz.wav"
        write_wav(name, words)
        print(f"{station / 1e6:.1f} MHz: {len(words) / AUDIO_RATE:.1f} s to {name}; {describe_readouts(model)}; "
              f"{model.audio_saturated} audio samples clipped")


def check_retune(path, first, second, at_seconds, report, seconds=None):
    """Retune between two stations of a recording, against the two decoded alone and spliced where the step is
    taken: the burst before the DC removal, then the offset the DC removal carries from one station to the other."""
    samples, rate, centre = read_recording(path)
    switch = int(at_seconds * AUDIO_RATE)
    taken = switch + HOLD_SAMPLES
    # the second station alone starts at the phase that meets the retuned oscillator where the step is taken:
    # below the FM threshold a different phase rounds differently and moves every click
    beat = taken * AUDIO_PER_CHANNEL * (rate // CHANNEL_RATE)
    phase = (tune_step(first - centre, rate) - tune_step(second - centre, rate)) * beat & 0xFFFFFFFF
    alone_first, words_first = decode(samples, rate, centre, first, keep=True, seconds=seconds)
    alone_second, words_second = decode(samples, rate, centre, second, keep=True, seconds=seconds, phase=phase)
    model, words = decode(samples, rate, centre, first, retune=(switch, second), keep=True, seconds=seconds)

    def filtered(decoded):
        return np.concatenate(decoded.kept["audio_filtered"]) / (1 << DEEMPH_FRACTION_BITS)
    burst = filtered(model) - np.concatenate([filtered(alone_first)[:taken], filtered(alone_second)[taken:]])
    marks = (np.asarray(words) & SETTLING) != 0
    marked = np.flatnonzero(marks[switch:]) + switch
    report.add("retune marks", f"{len(marked)} samples marked, {marked[0] - switch} to {marked[-1] - switch} "
               f"after the write; the step taken at +{HOLD_SAMPLES}", len(marked) == HOLD_SAMPLES + SETTLE_SAMPLES)
    limit = 32768 * 10 ** (-60 / 20)
    loud = np.flatnonzero(np.abs(burst) > limit)
    if len(loud):
        report.add("retune burst", f"peak {dbfs(np.abs(burst).max()):.1f} dBFS, above -60 dBFS from "
                   f"{loud[0] - taken} to {loud[-1] - taken} samples after the step is taken")
    outside = np.abs(burst[~marks]).max()
    report.add("retune burst outside the marks", f"largest {dbfs(outside):.1f} dBFS before the DC removal",
               dbfs(outside) <= -60)
    spliced = np.concatenate([audio_counts(words_first)[:taken], audio_counts(words_second)[taken:]])
    after = (audio_counts(words) - spliced)[marked[-1] + 1:]
    still = np.flatnonzero(np.abs(after) > limit)
    hz = DISCRIMINATOR_RATE / 65536
    offsets = [offset_counts(decoded) * hz for decoded in (alone_first, alone_second)]
    report.add("retune DC carried over", f"{dbfs(np.abs(after).max()):.1f} dBFS when the marks end, under -60 dBFS "
               f"{(still[-1] + 1 if len(still) else 0) / 48:.1f} ms later; the stations read {offsets[0]:+.0f} and "
               f"{offsets[1]:+.0f} Hz off, {abs(offsets[0] - offsets[1]):.0f} Hz apart")


LIVE_REGISTERS = {"TUNE_STEP": 0x108, "DEEMPH_ALPHA": 0x110, "SQUELCH_THRESHOLD": 0x128,
                  "SQUELCH_HYSTERESIS": 0x12C, "SETTLING_HOLD": 0x130}
OUTPUT_ALWAYS, OUTPUT_RANDOM, OUTPUT_STALL = 0, 1, 2

# events are (period, register, value), applied before that audio period's first beat; "check" reads the readouts.
# spacing is cycles per beat: faster than the radio but inside each unit's budget, and R = 64 at one beat per cycle
TB_CASES = [
    {"decimation": 5, "spacing": (8, 8), "frame_samples": 48, "periods": 3300, "output": OUTPUT_ALWAYS,
     "tune_hz": 0.5e6, "noise": 6.0, "seed": 11,
     "stations": [(0.5e6, 700, 1000.0, 75000.0), (-0.7e6, 30, 2500.0, 40000.0)],
     "events": [(60, "SQUELCH_THRESHOLD", 9000), (100, "TUNE_STEP", -0.7e6), (900, "DEEMPH_ALPHA", 5240),
                (1300, "DEEMPH_ALPHA", 0), (1500, "TUNE_STEP", 0.5e6), (1700, "check", 0),
                (2500, "SQUELCH_THRESHOLD", 0), (3300, "check", 0)]},
    {"decimation": 16, "spacing": (3, 3), "frame_samples": 96, "periods": 1100, "output": OUTPUT_ALWAYS,
     "tune_hz": 1.9e6, "noise": 4.0, "seed": 12,
     "stations": [(1.9e6, 1500, 1000.0, 60000.0), (1.9e6, 0, 19000.0, 7500.0)],
     "events": [(250, "SETTLING_HOLD", 1), (280, "TUNE_STEP", 1.95e6), (300, "SETTLING_HOLD", 0),
                (560, "SQUELCH_HYSTERESIS", 100), (600, "TUNE_STEP", 1.9e6), (610, "TUNE_STEP", 1.91e6)]},
    {"decimation": 64, "spacing": (1, 1), "frame_samples": 192, "periods": 500, "output": OUTPUT_RANDOM,
     "tune_hz": -10.9e6, "noise": 20.0, "seed": 13,
     "stations": [(-10.9e6, 2000, 3000.0, 75000.0)], "events": []},
    {"decimation": 128, "spacing": (1, 2), "frame_samples": 48, "periods": 260, "output": OUTPUT_STALL,
     "tune_hz": 10.0e6, "noise": 10.0, "seed": 14,
     "stations": [(10.0e6, 1800, 1500.0, 75000.0)], "events": []},
    {"decimation": 8, "spacing": (6, 6), "frame_samples": 48, "periods": 300, "output": OUTPUT_ALWAYS,
     "tune_hz": 0.3e6, "noise": 3.0, "seed": 15,
     "stations": [(0.3e6, 1500, 1200.0, 118000.0, "square")], "events": [(0, "DEEMPH_ALPHA", 0)]},
]


def case_input(case):
    """12-bit input of a test bench case: its stations, each FM by a tone (sine, or square for a clipping test),
    with stations at one offset sharing a carrier, plus noise."""
    rate = case["decimation"] * CHANNEL_RATE
    count = case["periods"] * AUDIO_PER_CHANNEL * case["decimation"]
    rng = np.random.default_rng(case["seed"])
    t = np.arange(count) / rate
    phases, amplitudes = {}, {}
    for offset, amplitude, tone, deviation, *shape in case["stations"]:
        if shape and shape[0] == "square":
            phase = 2 * np.pi * np.cumsum(deviation * np.sign(np.sin(2 * np.pi * tone * t))) / rate
        else:
            phase = deviation / tone * np.sin(2 * np.pi * tone * t)
        phases[offset] = phases.get(offset, 0) + phase
        amplitudes[offset] = max(amplitudes.get(offset, 0), amplitude)
    values = sum(amplitudes[offset] * np.exp(1j * (2 * np.pi * offset * t + phases[offset])) for offset in phases)
    values = values + rng.normal(scale=case["noise"], size=count) + 1j * rng.normal(scale=case["noise"], size=count)
    limit = 1 << (SAMPLE_BITS - 1)
    return (np.clip(np.round(values.real), -limit, limit - 1).astype(np.int64),
            np.clip(np.round(values.imag), -limit, limit - 1).astype(np.int64))


def run_case(case, i, q):
    """The model over a case, period by period with its events; returns the words, the clipping and the checks."""
    rate = case["decimation"] * CHANNEL_RATE
    model = FmModel(case["decimation"], tune_step(case["tune_hz"], rate))
    period = model.period
    words, clipped, checks, position = [], [], [], 0
    events = sorted(case["events"], key=lambda event: event[0])
    stops = sorted({event[0] for event in events} | {case["periods"]})
    for stop in stops:
        if stop > position:
            words.append(model.process(i[position * period:stop * period], q[position * period:stop * period]))
            position = stop
        for at, register, value in events:
            if at != stop:
                continue
            if register == "check":
                latest = model.readouts[-1]
                checks.append((at, latest["measurements"], latest["channel_power"],
                               latest["freq_total"] & ((1 << 64) - 1), latest["swing_peak"]))
            elif register == "TUNE_STEP":
                model.write_tune_step(tune_step(value, rate))
            elif register == "SETTLING_HOLD":
                model.write_settling_hold(bool(value))
            elif register == "DEEMPH_ALPHA":
                model.deemph_alpha = value
            elif register == "SQUELCH_THRESHOLD":
                model.squelch_threshold = value
            elif register == "SQUELCH_HYSTERESIS":
                model.squelch_hysteresis = value
    return np.concatenate(words), np.concatenate(model.clipped), checks


def write_vectors(directory):
    """Write input.hex, expected.hex, cases.svh and sizes.svh for the test bench."""
    directory.mkdir(parents=True, exist_ok=True)
    inputs, expected, script = [], [], []
    for number, case in enumerate(TB_CASES):
        rate = case["decimation"] * CHANNEL_RATE
        i, q = case_input(case)
        words, clipped, checks = run_case(case, i, q)
        script.append(f"    begin_case({number}, {case['decimation']}, 32'h{tune_step(case['tune_hz'], rate):08X}, "
                      f"{case['frame_samples']}, {sum(len(part) for part in inputs)}, {len(expected)}, "
                      f"{case['spacing'][0]}, {case['spacing'][1]}, {case['output']});")
        position = 0
        events = sorted(case["events"], key=lambda event: event[0])
        for at, register, value in events + [(case["periods"], "end", 0)]:
            if at > position:
                script.append(f"    send_periods({at - position});")
                position = at
            if register == "check":
                _, measurements, power, total, swing = next(c for c in checks if c[0] == at)
                script.append(f"    check_readout({measurements}, {power}, 64'h{total:016X}, 32'h{swing:08X});")
            elif register == "TUNE_STEP":
                script.append(f"    write_live(16'h{LIVE_REGISTERS[register]:03X}, 32'h{tune_step(value, rate):08X});")
            elif register in LIVE_REGISTERS:
                script.append(f"    write_live(16'h{LIVE_REGISTERS[register]:03X}, 32'd{value});")
        script.append(f"    end_case({case['periods']});")
        inputs.append(np.stack([i, q], 1))
        expected += [((int(c) << 32) | (int(w) & 0xFFFFFFFF)) for w, c in zip(words, clipped)]
        print(f"case {number}: R = {case['decimation']}, {case['periods']} periods, {len(words)} audio samples, "
              f"{int(np.count_nonzero(np.asarray(words) & SQUELCHED))} squelched, "
              f"{int(np.count_nonzero(np.asarray(words) & SETTLING))} settling, {int(clipped.sum())} clipped")
    beats = np.concatenate(inputs)
    with open(directory / "input.hex", "w") as out:
        out.writelines(f"{(int(b) & 0xFFFF) << 16 | (int(a) & 0xFFFF):08X}\n" for a, b in beats.tolist())
    with open(directory / "expected.hex", "w") as out:
        out.writelines(f"{word:09X}\n" for word in expected)
    (directory / "cases.svh").write_text("\n".join(script) + "\n")
    (directory / "sizes.svh").write_text(f"  localparam integer INPUT_BEATS = {len(beats)};\n"
                                         f"  localparam integer EXPECTED_WORDS = {len(expected)};\n"
                                         f"  localparam [31:0] SELFTEST_EXPECTED = 32'h{selftest_signature():08X};\n")
    print(f"vectors: {len(beats)} input beats, {len(expected)} audio words in {directory}")


def write_rom(path):
    """Write the oscillator, coefficient, log2 and arctangent tables and the CIC shift as a Verilog module."""
    def bits18(value):
        return value & 0x3FFFF
    lines = [
        "/*",
        " * Tables of fm-v1: oscillator quarter wave, channel and audio filter coefficients, log2 fraction,",
        " * CORDIC arctangents and the CIC's output shift for each decimation",
        " * Generated by tb/fm_model.py --write-rom: do not edit",
        " */",
        "",
        "`timescale 1ns/100ps",
        "",
        "// keep_hierarchy: flattened, synthesis moves the output registers away and builds the tables from LUTs",
        '(* keep_hierarchy = "yes" *)',
        "module fm_v1_rom (",
        "  input             clk,",
        "  input      [ 9:0] sine_addr_a,",
        "  output reg [17:0] sine_a,",
        "  input      [ 9:0] sine_addr_b,",
        "  output reg [17:0] sine_b,",
        "  input      [ 4:0] channel_addr,",
        "  output reg [17:0] channel_coef,",
        "  input      [ 6:0] audio_addr,",
        "  output reg [17:0] audio_coef,",
        "  input      [ 9:0] log_addr,",
        "  output reg [ 7:0] log_data,",
        "  input      [ 3:0] atan_index,",
        "  output reg [21:0] atan_value,",
        "  input      [ 7:0] decimation,",
        "  output reg [ 5:0] cic_shift",
        ");",
        "",
        '  (* rom_style = "block" *)',
        "  reg [17:0] sine [0:1023];",
        '  (* rom_style = "distributed" *)',
        "  reg [17:0] channel [0:31];",
        '  (* rom_style = "distributed" *)',
        "  reg [17:0] audio [0:127];",
        '  (* rom_style = "block" *)',
        "  reg [ 7:0] log2_fraction [0:1023];",
        "",
        "  always @(posedge clk) begin",
        "    sine_a <= sine[sine_addr_a];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    sine_b <= sine[sine_addr_b];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    channel_coef <= channel[channel_addr];",
        "    audio_coef <= audio[audio_addr];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    log_data <= log2_fraction[log_addr];",
        "  end",
        "",
        "  always @(*) begin",
        "    case (atan_index)",
    ]
    lines += [f"      4'd{k}: atan_value = 22'd{value};" for k, value in enumerate(CORDIC_ATAN)]
    lines += ["      default: atan_value = 22'd0;", "    endcase", "  end", "",
              "  always @(*) begin", "    case (decimation)"]
    lines += [f"      8'd{r}: cic_shift = 6'd{cic_shift(r)};" for r in range(MIN_DECIMATION, MAX_DECIMATION + 1)]
    lines += ["      default: cic_shift = 6'd0;", "    endcase", "  end", "", "  initial begin"]
    lines += [f"    sine[{m}] = 18'h{bits18(v):05X};" for m, v in enumerate(SINE_TABLE)]
    lines += [f"    channel[{k}] = 18'h{bits18(v):05X};" for k, v in enumerate(CHANNEL_HALF)]
    lines += [f"    audio[{k}] = 18'h{bits18(v):05X};" for k, v in enumerate(AUDIO_HALF)]
    lines += [f"    log2_fraction[{m}] = 8'h{v:02X};" for m, v in enumerate(LOG_ROM)]
    lines += ["  end", "", "endmodule", ""]
    path.write_text("\n".join(lines))
    print(f"rom: {path}")


def print_design():
    """Print freshly designed, quantized coefficient tables in the form this file keeps them."""
    for name, design in (("CHANNEL", channel_design()), ("AUDIO", audio_design())):
        shift, half = quantize(design)
        print(f"{name}_SHIFT = {shift}")
        lines, line = [], f"{name}_HALF = ["
        for value in half:
            item = f"{value}, "
            if len(line) + len(item) > 118:
                lines.append(line.rstrip())
                line = "    "
            line += item
        lines.append(line.rstrip().rstrip(",") + "]")
        print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--design", action="store_true", help="print freshly designed coefficient tables")
    parser.add_argument("--check", action="store_true", help="check the design and the model against floating point")
    parser.add_argument("--decode", metavar="FILE", type=Path, help="decode stations of a SigMF recording")
    parser.add_argument("--retune", metavar="FILE", type=Path, help="retune between two stations of a recording")
    parser.add_argument("--station", metavar="HZ", type=float, action="append", default=[],
                        help="station frequency; twice for --retune, from and to")
    parser.add_argument("--out", metavar="DIR", type=Path, default=Path("."), help="directory for WAV files")
    parser.add_argument("--seconds", type=float, help="decode at most this much of the recording")
    parser.add_argument("--at", type=float, default=1.0, help="seconds into the recording to retune")
    parser.add_argument("--write-rom", metavar="FILE", type=Path, help="write the ROM module")
    parser.add_argument("--vectors", metavar="DIR", type=Path, help="write the test bench vectors")
    args = parser.parse_args()
    if not (args.design or args.check or args.decode or args.retune or args.write_rom or args.vectors):
        parser.error("nothing to do")
    if args.write_rom:
        write_rom(args.write_rom)
    if args.vectors:
        write_vectors(args.vectors)
    if args.design:
        print_design()
    report = Report()
    if args.check:
        rng = np.random.default_rng(20261203)
        check_tables(report)
        check_filters(report)
        check_oscillator(report, rng)
        check_cordic(report, rng)
        check_readouts(report, rng)
        check_against_float(report, rng)
    if args.decode:
        decode_stations(args.decode, args.station, args.out, args.seconds)
    if args.retune:
        if len(args.station) != 2:
            parser.error("--retune takes two --station values")
        check_retune(args.retune, args.station[0], args.station[1], args.at, report, args.seconds)
    if report.problems:
        print("FAIL: " + ", ".join(report.problems))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
