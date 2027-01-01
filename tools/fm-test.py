#!/usr/bin/env python3
"""On-board check of fm-v1: DDS tones through the AD9363 digital loopback must read as predicted.

Loads fm-v1 through the device service, which sets 30.72 MSPS (R = 64) and
parks the center, then feeds TX1 DDS tones placed from the tuner's step back
through the AD9363 digital loopback, reads the module's readouts over SSH
and its audio frames from the WebSocket, and checks:
one tone's offset from FREQ_TOTAL and its level in CHANNEL_POWER; the
squelch opening at SQUELCH_THRESHOLD and closing SQUELCH_HYSTERESIS lower;
a TUNE_STEP write marking 432 audio samples SETTLING; two tones making an
audio tone of the predicted size with and without de-emphasis, and the
predicted SWING_PEAK; and no error, dropped frame or clipped sample.
The tones' frequencies come from the DDS registers, and their sizes and the
swing from a raw capture of the same samples: the capture is one whole
period of the tones, so it holds every error the module sees.
The loopback is digital, so nothing is transmitted.
Ends with null-v1 loaded and the radio and DDS settings put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import cmath
import importlib.util
import math
import shlex
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hw" / "ip" / "fm_v1" / "tb"))
import fm_model  # noqa: E402

TOOLS = Path(__file__).resolve().parent
PROFILE = "fm-v1"
MODULE_ID = 4
PAYLOAD_FORMAT_AUDIO_S32 = 6
SAMPLE_RATE = 30720000
DECIMATION = 64
FRAME_SAMPLES = 2048
INPUT_SAMPLES_PER_FRAME = 10 * DECIMATION * FRAME_SAMPLES
DISCRIMINATOR_RATE = 240000
AUDIO_RATE = 48000
COUNTS_PER_TURN = 65536
HZ_PER_COUNT = DISCRIMINATOR_RATE / COUNTS_PER_TURN
WINDOW_SAMPLES = 8192
SWING_WINDOWS = 32
ADC_FULL_SCALE = 2048
# CHANNEL_POWER of a tone of ADC_FULL_SCALE when R is a power of two
FULL_SCALE_POWER = 11264
POWER_STEPS_PER_OCTAVE = 512

STATION_HZ = 99900000
RETUNE_HZ = 2000
# the tuner's step as the service set it, read once fm-v1 is loaded and parked
TUNE_STEP = 0
RETUNE_STEP = 0
TONE_ABOVE_STATION_HZ = 12000
TONE_SCALE = 0.25
SECOND_TONE_SCALE = 0.125
# 2812.5 Hz, 768 counts: not a divisor of 240 kHz, so the samples slide across the beat, and a
# whole number of cycles in a frame
TONE_STEPS_APART = 6
DDS_STEPS_PER_TURN = 65536
# a whole number of cycles of every tone: both are a whole number of DDS steps
CAPTURE_SAMPLES = 65536
CAPTURE_PATH = "/tmp/fm-test-capture.bin"

DEEMPH_75US = 3542
SQUELCH_HYSTERESIS = 255
# 0.25 dB: far outside the readings' rounding, inside the 3 dB band
SQUELCH_MARGIN = 21
SETTLING_SAMPLES = 432
SETTLING_ATTEMPTS = 4

OFFSET_TOLERANCE_HZ = 0.01
POWER_TOLERANCE = 4
DDS_FREQUENCY_TOLERANCE_HZ = 0.5
AUDIO_TONE_TOLERANCE = 0.005
# each 16-bit angle is within 0.82 counts of exact: half a count of rounding and the CORDIC's last step
SWING_TOLERANCE = 1.7
MIN_CAPTURE_SNR_DB = 50.0

SETTLE_SECONDS = 0.5
READOUT_SECONDS = 1.0
# the reads of one try take nearly a whole window: with few tries, all of them can see it move
READOUT_TRIES = 60
FRAME_SECONDS = 0.6

RM_BASE = 0x44A20000
REG_ERROR_CODE = 0x02C
REG_FRAMES_DROPPED = 0x050
REG_TUNE_STEP = 0x108
REG_DEEMPH_ALPHA = 0x110
REG_CHANNEL_POWER = 0x118
REG_FREQ_TOTAL_LO = 0x11C
REG_FREQ_TOTAL_HI = 0x120
REG_MEASUREMENTS = 0x124
REG_SQUELCH_THRESHOLD = 0x128
REG_SQUELCH_HYSTERESIS = 0x12C
REG_SWING_PEAK = 0x134

FLAG_FRAMES_DROPPED = 1 << 1
FLAG_SATURATED = 1 << 2
SAMPLE_SQUELCHED = 1 << 0
SAMPLE_SETTLING = 1 << 1

# TX1 DDS tone parts: IIO channel number and sysfs name; I leads Q by 90 degrees for a tone above the center
DDS_PARTS = {
    (1, "I"): (0, "out_altvoltage0_TX1_I_F1", "90000"),
    (2, "I"): (1, "out_altvoltage1_TX1_I_F2", "90000"),
    (1, "Q"): (2, "out_altvoltage2_TX1_Q_F1", "0"),
    (2, "Q"): (3, "out_altvoltage3_TX1_Q_F2", "0"),
}


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = load("smoke-test")
service = load("svc-contract-test")


def read_words(addresses):
    """Read 32-bit words on the board in one SSH call."""
    output = smoke.remote(" && ".join(f"devmem {address:#x} 32" for address in addresses))
    return [int(word, 16) for word in output.split()]


def write_module(offset, value):
    smoke.remote(f"devmem {RM_BASE + offset:#x} 32 {value:#x}")


def write_attrs(pairs):
    """Write sysfs attributes in order in one SSH call."""
    smoke.remote(" && ".join(f"echo {shlex.quote(str(value))} > {shlex.quote(path)}" for path, value in pairs))


def signed(value, bits):
    return value - (1 << bits) if value >= 1 << (bits - 1) else value


def readouts():
    """Return (MEASUREMENTS, CHANNEL_POWER, FREQ_TOTAL) all from the same window."""
    addresses = [RM_BASE + offset for offset in
                 (REG_MEASUREMENTS, REG_CHANNEL_POWER, REG_FREQ_TOTAL_LO, REG_FREQ_TOTAL_HI, REG_MEASUREMENTS)]
    for _ in range(READOUT_TRIES):
        before, power, low, high, after = read_words(addresses)
        if before == after:
            return before, power, signed(high << 32 | low, 64)
    raise RuntimeError("MEASUREMENTS moved during every reading")


def measure_offset():
    """Return (offset in Hz over the windows between two readings, windows, CHANNEL_POWER)."""
    first, _, first_total = readouts()
    time.sleep(READOUT_SECONDS)
    last, power, last_total = readouts()
    windows = last - first
    if windows <= 0:
        raise RuntimeError(f"MEASUREMENTS went from {first} to {last}")
    return (last_total - first_total) / (windows * WINDOW_SAMPLES) * HZ_PER_COUNT, windows, power


def dds_base(dds_dir):
    """Physical address of the DDS core, from the name of the platform device its IIO device hangs off."""
    parent = smoke.remote(f"basename $(dirname $(readlink -f {shlex.quote(dds_dir)}))").strip()
    return int(parent.split(".")[0], 16)


def dds_steps(base):
    """Phase step of each tone part, from the DDS registers: {(tone, part): step}."""
    offsets = {key: 0x404 + (channel >> 1) * 0x40 + (channel & 1) * 0x8
               for key, (channel, _, _) in DDS_PARTS.items()}
    words = read_words([base + offset for offset in offsets.values()])
    return {key: word & 0xFFFF for key, word in zip(offsets, words)}


def set_tones(dds_dir, dac_clock, tones):
    """Drive tones above the center from the TX1 DDS: [(phase step, scale)] for tone 1 then tone 2.

    A step is a 65536th of the sample rate.  The driver computes its step as frequency x 65535 / clock,
    rounded down, with the lowest bit set: the frequency written is the least that gives the step.
    """
    pairs = []
    for tone in (1, 2):
        step, scale = tones[tone - 1] if tone <= len(tones) else (None, 0)
        for part in ("I", "Q"):
            _, name, phase = DDS_PARTS[(tone, part)]
            if step is not None:
                pairs.append((f"{dds_dir}/{name}_frequency", math.ceil(step * dac_clock / 65535)))
            pairs += [(f"{dds_dir}/{name}_phase", phase), (f"{dds_dir}/{name}_scale", f"{scale:.6f}")]
    pairs += [(f"{dds_dir}/{DDS_PARTS[(1, part)][1]}_raw", 1) for part in ("I", "Q")]
    write_attrs(pairs)


def set_scale(dds_dir, scale):
    write_attrs([(f"{dds_dir}/{DDS_PARTS[(1, part)][1]}_scale", f"{scale:.6f}") for part in ("I", "Q")])


def capture_fit(steps):
    """Capture RX1, one whole period of the tones, and fit the tones at the given DDS steps.

    Returns (samples, [(amplitude, frequency error in Hz from the phase moved between the halves)], SNR in dB).
    """
    try:
        smoke.remote(f"iio_readdev -u local: -b {CAPTURE_SAMPLES} -s {CAPTURE_SAMPLES} "
                     f"cf-ad9361-lpc voltage0 voltage1 > {CAPTURE_PATH}")
        raw = smoke.remote(f"cat {CAPTURE_PATH}", binary=True)
    finally:
        smoke.remote(f"rm -f {CAPTURE_PATH}")
    if len(raw) != 4 * CAPTURE_SAMPLES:
        raise RuntimeError(f"capture is {len(raw)} bytes, expected {4 * CAPTURE_SAMPLES}")
    values = np.frombuffer(raw, dtype="<i2").astype(float)
    samples = values[0::2] + 1j * values[1::2]
    index = np.arange(CAPTURE_SAMPLES)
    half = CAPTURE_SAMPLES // 2
    fits, tone_power = [], 0.0
    for step in steps:
        turned = samples * np.exp(-2j * np.pi * step * index / DDS_STEPS_PER_TURN)
        first, second = turned[:half].mean(), turned[half:].mean()
        amplitude = abs(first + second) / 2
        fits.append((amplitude, np.angle(second / first) / (2 * np.pi * half / SAMPLE_RATE)))
        tone_power += amplitude ** 2
    noise_power = max(np.mean(np.abs(samples) ** 2) - tone_power, 1e-9)
    return samples, fits, 10 * math.log10(tone_power / noise_power)


def predicted_swing(samples):
    """Highest and lowest discriminator output in counts for the captured period, through the module's filters.

    The capture is one whole period, so the CIC and channel filter apply exactly in the frequency domain,
    noise outside the channel that they let through included.  Each result is a (least, most) pair over
    the places the module's 240 kHz samples can fall.
    """
    count = len(samples)
    station = signed(TUNE_STEP, 32) * count / 2**32
    center = round(station)
    # shifted down by center, content at bin b lies b - (station - center) steps from the station
    cycles = (np.fft.fftfreq(count, 1 / count) - (station - center)) / count
    turn = np.exp(-2j * np.pi * cycles)
    at_zero = np.abs(1 - turn) < 1e-12
    cic = np.where(at_zero, DECIMATION, (1 - turn ** DECIMATION) / np.where(at_zero, 1, 1 - turn)) ** fm_model.CIC_STAGES
    taps = fm_model.CHANNEL_HALF[:0:-1] + fm_model.CHANNEL_HALF
    channel = sum(tap * np.exp(-2j * np.pi * cycles * DECIMATION * k) for k, tap in enumerate(taps))
    signal = np.fft.ifft(np.roll(np.fft.fft(samples), -center) * cic * channel)
    stride = SAMPLE_RATE // DISCRIMINATOR_RATE
    residual_counts = (station - center) * SAMPLE_RATE / count / HZ_PER_COUNT
    steps = np.angle(signal * np.conj(np.roll(signal, stride))) * COUNTS_PER_TURN / (2 * np.pi) - residual_counts
    by_place = steps.reshape(-1, stride)
    highest, lowest = by_place.max(axis=0), by_place.min(axis=0)
    return (highest.min(), highest.max()), (lowest.min(), lowest.max())


def check_swing(record, name, bounds, offset_counts, ready_at):
    """SWING_PEAK against the bounds predicted from the capture, once the ring holds only the present tones."""
    time.sleep(max(0.0, ready_at - time.monotonic()))
    word, = read_words([RM_BASE + REG_SWING_PEAK])
    highest, lowest = signed(word & 0xFFFF, 16), signed(word >> 16, 16)
    problems = []
    for side, value, (least, most) in (("highest", highest, bounds[0]), ("lowest", lowest, bounds[1])):
        if not least - SWING_TOLERANCE <= value <= most + SWING_TOLERANCE:
            problems.append(f"{side} {value}, expected {least:.2f} to {most:.2f}")
    record(name, problems,
           f"highest {highest} ({(highest - offset_counts) * HZ_PER_COUNT:+.0f} Hz from the first tone), expected "
           f"{bounds[0][0]:.2f} to {bounds[0][1]:.2f}; lowest {lowest} ({(lowest - offset_counts) * HZ_PER_COUNT:+.0f} Hz), "
           f"expected {bounds[1][0]:.2f} to {bounds[1][1]:.2f}")


def swing_ready():
    """When the SWING_PEAK ring will hold only windows that start from now."""
    return time.monotonic() + (SWING_WINDOWS + 2) * WINDOW_SAMPLES / DISCRIMINATOR_RATE


def collect_frames(base, seconds=FRAME_SECONDS, action=None):
    """Frames of the loaded module for some seconds, after running action once the WebSocket is open.

    Returns (frames as (module flags, first sample index, samples), problems).
    """
    client = service.WebSocket(base)
    try:
        epoch = ((client.next_event("hello") or {}).get("status", {}).get("dfx", {}).get("stream_epoch"))
        if action:
            action()
        received = client.frames(seconds=seconds, epoch=epoch)
    finally:
        client.close()
    frames, problems = [], []
    for header, payload in received:
        module_id, payload_format, first_index, payload_bytes, flags = header[4], header[5], header[8], header[9], header[10]
        if (module_id, payload_format) != (MODULE_ID, PAYLOAD_FORMAT_AUDIO_S32):
            problems.append(f"frame from module {module_id}, payload format {payload_format}")
        elif payload_bytes != 4 * FRAME_SAMPLES or len(payload) != 4 * FRAME_SAMPLES:
            problems.append(f"payload of {len(payload)} bytes, expected {4 * FRAME_SAMPLES}")
        else:
            frames.append((flags, first_index, struct.unpack(f"<{FRAME_SAMPLES}i", payload)))
    if not frames:
        problems.append("no audio frames arrived")
    return frames, problems[:3]


def runs_of_frames(frames):
    """Split frames into runs with no gap between them; returns a list of sample lists."""
    runs = []
    for index, (_, first_index, samples) in enumerate(frames):
        if index and first_index - frames[index - 1][1] == INPUT_SAMPLES_PER_FRAME:
            runs[-1].extend(samples)
        else:
            runs.append(list(samples))
    return runs


def marked_runs(samples, bit):
    """Lengths of the stretches marked with bit that start and end inside the samples."""
    lengths, start = [], None
    for index, sample in enumerate(samples):
        if sample & bit and start is None:
            start = index
        elif not sample & bit and start is not None:
            if start > 0:
                lengths.append(index - start)
            start = None
    return lengths


def audio_tone(samples, cycles):
    """Size in counts of 2^16 of the audio tone making a whole number of cycles over the samples."""
    count = len(samples)
    total = sum((sample & ~0xFF) * cmath.exp(-2j * math.pi * cycles * n / count) for n, sample in enumerate(samples))
    return 2 * abs(total) / count / 65536


def deemphasis_gain(alpha, frequency_hz):
    """Size of the de-emphasis response at a frequency: y += alpha x (x - y) at 240 kHz."""
    a = alpha / 65536
    return abs(a / (1 - (1 - a) * cmath.exp(-2j * math.pi * frequency_hz / DISCRIMINATOR_RATE)))


def switch(base, parameters):
    """Request fm-v1 with the parameters and wait for ACTIVE; returns (status body, seconds) or (None, problem)."""
    began = time.monotonic()
    status, reply = service.post_mode(base, {"profile": PROFILE, "parameters": parameters})
    if status != 202:
        return None, f"mode request answered {status} {reply}"
    body = service.wait_settled(base)
    dfx = body.get("dfx", {})
    if dfx.get("state") != "ACTIVE" or (body.get("module") or {}).get("profile") != PROFILE:
        return None, f"after the switch: state {dfx.get('state')}, error {dfx.get('last_error')}"
    return body, time.monotonic() - began


def nearest_odd(value):
    step = round(value)
    return step if step % 2 else step + (1 if value > step else -1)


def check_one_tone(record, steps, ready_at):
    """Offset from FREQ_TOTAL and level in CHANNEL_POWER; returns the CHANNEL_POWER read."""
    station_hz = signed(TUNE_STEP, 32) * SAMPLE_RATE / 2**32
    tone_hz = steps[(1, "I")] * SAMPLE_RATE / DDS_STEPS_PER_TURN
    samples, fits, snr_db = capture_fit([steps[(1, "I")]])
    amplitude, error_hz = fits[0]
    problems = []
    if abs(error_hz) > DDS_FREQUENCY_TOLERANCE_HZ:
        problems.append(f"the capture puts the tone {error_hz:+.3f} Hz from its DDS step")
    if snr_db < MIN_CAPTURE_SNR_DB:
        problems.append(f"capture SNR {snr_db:.1f} dB")
    record("capture", problems, f"tone {tone_hz:.3f} Hz, size {amplitude:.2f}, {error_hz:+.4f} Hz from the step, "
                                f"SNR {snr_db:.1f} dB")

    offset_hz, windows, power = measure_offset()
    expected_offset = tone_hz - station_hz
    problems = []
    if abs(offset_hz - expected_offset) > OFFSET_TOLERANCE_HZ:
        problems.append(f"offset {offset_hz:.4f} Hz, expected {expected_offset:.4f} Hz")
    record("offset", problems, f"{offset_hz:.4f} Hz over {windows} windows, expected {expected_offset:.4f} Hz")

    expected_power = FULL_SCALE_POWER + POWER_STEPS_PER_OCTAVE * math.log2(amplitude / ADC_FULL_SCALE)
    problems = []
    if abs(power - expected_power) > POWER_TOLERANCE:
        problems.append(f"CHANNEL_POWER {power}, expected {expected_power:.1f}")
    record("power", problems, f"CHANNEL_POWER {power}, expected {expected_power:.1f} "
                              f"({(power - expected_power) * 10 * math.log10(2) / 256:+.3f} dB)")
    check_swing(record, "swing, 1 tone", predicted_swing(samples), (tone_hz - station_hz) / HZ_PER_COUNT, ready_at)
    return power


def check_squelch(record, base, dds_dir, power):
    """Step the tone around the threshold and its hysteresis; the SQUELCHED bit must follow."""
    threshold = power + 64
    close_level = threshold - SQUELCH_HYSTERESIS
    # target power, squelch closed afterwards
    steps = [(close_level - SQUELCH_MARGIN, True), (threshold - SQUELCH_MARGIN, True),
             (threshold + SQUELCH_MARGIN, False), (close_level + SQUELCH_MARGIN, False),
             (close_level - SQUELCH_MARGIN, True)]
    write_module(REG_SQUELCH_HYSTERESIS, SQUELCH_HYSTERESIS)
    write_module(REG_SQUELCH_THRESHOLD, threshold)
    try:
        for target, closed in steps:
            set_scale(dds_dir, TONE_SCALE * 2 ** ((target - power) / POWER_STEPS_PER_OCTAVE))
            time.sleep(SETTLE_SECONDS)
            _, reading, _ = readouts()
            frames, problems = collect_frames(base)
            if abs(reading - target) > POWER_TOLERANCE:
                problems.append(f"CHANNEL_POWER {reading}, aimed at {target}")
            marked = sum(1 for _, _, samples in frames for sample in samples if sample & SAMPLE_SQUELCHED)
            total = sum(len(samples) for _, _, samples in frames)
            if marked != (total if closed else 0):
                problems.append(f"{marked} of {total} samples SQUELCHED, expected {'all' if closed else 'none'}")
            record(f"squelch {reading - threshold:+d}", problems,
                   f"power {reading}, threshold {threshold}, closes below {close_level}: "
                   f"{'closed' if marked == total else 'open' if marked == 0 else 'mixed'}")
    finally:
        write_module(REG_SQUELCH_THRESHOLD, 0)
        set_scale(dds_dir, TONE_SCALE)


def check_settling(record, base):
    """A TUNE_STEP write and the write back each mark SETTLING_SAMPLES audio samples."""
    def retune():
        write_module(REG_TUNE_STEP, RETUNE_STEP)
        time.sleep(0.2)
        write_module(REG_TUNE_STEP, TUNE_STEP)

    lengths, problems = [], []
    for _ in range(SETTLING_ATTEMPTS):
        frames, problems = collect_frames(base, seconds=1.5, action=retune)
        lengths += [length for run in runs_of_frames(frames) for length in marked_runs(run, SAMPLE_SETTLING)]
        if lengths:
            break
    if not lengths:
        problems.append("no whole SETTLING stretch arrived")
    elif any(length != SETTLING_SAMPLES for length in lengths):
        problems.append(f"SETTLING stretches of {lengths} samples, expected {SETTLING_SAMPLES}")
    record("settling", problems, f"stretches of {lengths} samples, "
                                 f"{SETTLING_SAMPLES / AUDIO_RATE * 1000:.1f} ms expected")


def check_two_tones(record, base, dds_dir, dac_clock, dds, steps):
    """Two tones: the audio tone at their spacing with and without de-emphasis, then SWING_PEAK."""
    second = steps[(1, "I")] + TONE_STEPS_APART
    set_tones(dds_dir, dac_clock, [(steps[(1, "I")], TONE_SCALE), (second, SECOND_TONE_SCALE)])
    steps = dds_steps(dds)
    problems = []
    if steps[(2, "I")] != second or steps[(2, "Q")] != second:
        problems.append(f"second tone at DDS steps {steps[(2, 'I')]} and {steps[(2, 'Q')]}, wanted {second}")
    ready_at = swing_ready()
    samples, fits, snr_db = capture_fit([steps[(1, "I")], second])
    ratio = fits[1][0] / fits[0][0]
    beat_hz = TONE_STEPS_APART * SAMPLE_RATE / DDS_STEPS_PER_TURN
    beat_counts = beat_hz / HZ_PER_COUNT
    record("two tones", problems, f"{beat_hz} Hz apart ({beat_counts:.1f} counts), sizes {fits[0][0]:.2f} and "
                                  f"{fits[1][0]:.2f}, ratio {ratio:.5f}, SNR {snr_db:.1f} dB")

    cycles = round(beat_hz * FRAME_SAMPLES / AUDIO_RATE)
    for alpha, name in ((0, "audio, flat"), (DEEMPH_75US, "audio, 75 us")):
        write_module(REG_DEEMPH_ALPHA, alpha)
        time.sleep(SETTLE_SECONDS)
        frames, problems = collect_frames(base)
        expected = ratio * beat_counts * (deemphasis_gain(alpha, beat_hz) if alpha else 1.0)
        sizes = [audio_tone(audio, cycles) for _, _, audio in frames]
        if sizes and any(abs(size / expected - 1) > AUDIO_TONE_TOLERANCE for size in sizes):
            problems.append(f"audio tone from {min(sizes):.2f} to {max(sizes):.2f} counts, expected {expected:.2f}")
        detail = f"{len(sizes)} frames, {sum(sizes) / len(sizes):.2f} counts" if sizes else "no frames"
        record(name, problems, f"{detail}, expected {expected:.2f} ({20 * math.log10(expected / 32768):.1f} dBFS)")

    station_hz = signed(TUNE_STEP, 32) * SAMPLE_RATE / 2**32
    offset_counts = (steps[(1, "I")] * SAMPLE_RATE / DDS_STEPS_PER_TURN - station_hz) / HZ_PER_COUNT
    check_swing(record, "swing, 2 tones", predicted_swing(samples), offset_counts, ready_at)


def check_health(record, base):
    """No error, no frame dropped in the module, nothing clipped."""
    frames, problems = collect_frames(base)
    error_code, dropped = read_words([RM_BASE + REG_ERROR_CODE, RM_BASE + REG_FRAMES_DROPPED])
    if error_code:
        problems.append(f"ERROR_CODE {error_code:#06x}")
    if dropped:
        problems.append(f"{dropped} frames dropped in the module")
    flagged = [flags for flags, _, _ in frames if flags & (FLAG_FRAMES_DROPPED | FLAG_SATURATED)]
    if flagged:
        problems.append(f"{len(flagged)} frames flagged FRAMES_DROPPED or SATURATED")
    record("health", problems, f"ERROR_CODE {error_code:#06x}, {dropped} frames dropped")


def run_checks(record, base, dds_dir, dds, phy_debug):
    """Load fm-v1, place the first tone from its tuner, and run every check; stops early if the load fails."""
    global TUNE_STEP, RETUNE_STEP

    smoke.write_attr(f"{phy_debug}/loopback", 1)
    service.put_json(base, "/api/v1/stream", {"run": True})
    body, took = switch(base, {"station_hz": STATION_HZ, "deemphasis": "off", "frame_samples": FRAME_SAMPLES})
    if body is None:
        record("load", [took])
        return
    radio = body.get("radio", {})
    problems = [] if (radio.get("sample_rate_sps"), radio.get("rf_bandwidth_hz")) == (SAMPLE_RATE, 22000000) else [
        f"the load set the radio to {radio}"]
    TUNE_STEP, = read_words([RM_BASE + REG_TUNE_STEP])
    RETUNE_STEP = (TUNE_STEP + round(RETUNE_HZ * 2**32 / SAMPLE_RATE)) % 2**32
    station_hz = signed(TUNE_STEP, 32) * SAMPLE_RATE / 2**32
    dac_clock = int(smoke.read_attr(f"{dds_dir}/out_altvoltage_sampling_frequency"))
    first = nearest_odd((station_hz + TONE_ABOVE_STATION_HZ) * DDS_STEPS_PER_TURN / SAMPLE_RATE)
    set_tones(dds_dir, dac_clock, [(first, TONE_SCALE)])
    steps = dds_steps(dds)
    if not steps[(1, "I")] == steps[(1, "Q")] == first:
        problems.append(f"tone at DDS steps {steps[(1, 'I')]} and {steps[(1, 'Q')]}, wanted {first}")
    ready_at = swing_ready()
    module = body.get("module") or {}
    record("load", problems, f"{PROFILE} {module.get('version')}, build {module.get('build_id')}, self-test passed, "
                             f"switch and park {took:.2f} s; center {radio.get('center_frequency_hz')} Hz, station "
                             f"{station_hz:.3f} Hz above it, DDS clock {dac_clock}, step {first}")
    time.sleep(SETTLE_SECONDS)

    power = check_one_tone(record, steps, ready_at)
    check_squelch(record, base, dds_dir, power)
    check_settling(record, base)
    check_two_tones(record, base, dds_dir, dac_clock, dds, steps)
    check_health(record, base)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:14} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        devices = smoke.iio_devices()
        phy_debug = f"/sys/kernel/debug/iio/{devices['ad9361-phy']}"
        phy_dir = f"/sys/bus/iio/devices/{devices['ad9361-phy']}"
        dds_dir = f"/sys/bus/iio/devices/{devices['cf-ad9361-dds-core-lpc']}"
        saved_loopback = smoke.read_attr(f"{phy_debug}/loopback")
        saved_dds = {f"{dds_dir}/{name}_{attr}": smoke.read_attr(f"{dds_dir}/{name}_{attr}")
                     for _, name, _ in DDS_PARTS.values() for attr in smoke.DDS_RESTORED_ATTRIBUTES}
        saved_tx_gain = smoke.save_tx_gain(phy_dir)
        radio = service.get_status(base).get("radio", {})
        dds = dds_base(dds_dir)
        print(f"fm-test: {smoke.HOST} through {base}")
        try:
            for path in saved_tx_gain:
                smoke.write_attr(path, smoke.TX_MAX_ATTENUATION_DB)
            try:
                run_checks(record, base, dds_dir, dds, phy_debug)
            except (RuntimeError, subprocess.CalledProcessError) as error:
                record("stopped", [f"{error}: {getattr(error, 'stderr', b'') or ''}"])
        finally:
            for _, name, _ in DDS_PARTS.values():
                smoke.write_attr(f"{dds_dir}/{name}_scale", 0)
            smoke.write_attr(f"{phy_debug}/loopback", saved_loopback)
            for path, value in saved_dds.items():
                smoke.write_attr(path, value)
            for path, value in saved_tx_gain.items():
                smoke.write_attr(path, value)
            service.post_mode(base, {"profile": "null-v1"})
            restored = service.wait_settled(base)
            service.put_radio(base, {"sample_rate_sps": radio.get("sample_rate_sps"),
                                     "rf_bandwidth_hz": radio.get("rf_bandwidth_hz")})
        record("restore", [] if (restored.get("module") or {}).get("profile") == "null-v1"
               and restored.get("dfx", {}).get("state") == "ACTIVE" else ["null-v1 is not back"],
               f"null-v1, {restored.get('dfx', {}).get('state')}")
    except smoke.BoardUnreachable as error:
        print(f"fm-test: board not reachable: {error}", file=sys.stderr)
        return 2

    print(f"fm-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
