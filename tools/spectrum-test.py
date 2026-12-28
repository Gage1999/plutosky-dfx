#!/usr/bin/env python3
"""On-board check of the spectrum: a known tone must land in the right bin at the right level.

Loads spectrum-v1 through the device service at every FFT size, with the
TX1 DDS tone fed back through the AD9363 digital loopback, and reads the
rows from the WebSocket. Checks the strongest bin, its level in the average
and the peak, the floor around it and the row rate, then a tone below the
center frequency and no tone.
Then sets the static spectrum to every FFT size and checks its rows for the
same tone, where the booted static design has one, and measures the share
of samples it uses with the averaging the service chooses against the share
its cycle counts predict, and its row rate, at the radio's sample rate and at
one where every sample of each row's blocks is used.
The loopback is digital, so nothing is transmitted.
Ends with null-v1 loaded, the static spectrum running with its defaults and
the radio test settings put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import importlib.util
import math
import struct
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PROFILE = "spectrum-v1"
MODULE_ID = 3
PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 = 5
FFT_LOG2_RANGE = range(8, 13)
AVG_LOG2 = 4
TONE_SCALE = 0.25
ADC_FULL_SCALE = 2047
# 256 * log2 of the power a full-scale tone at a bin center gives
FULL_SCALE_VALUE = 512 * math.log2(ADC_FULL_SCALE * 0.5 * 4096)
DB_PER_STEP = 10 * math.log10(2) / 256
# a tone between two bins reads up to 1.42 dB low under a Hann window
LEVEL_TOLERANCE_DB = (-2.5, 1.0)
MIN_PEAK_ABOVE_MEDIAN_DB = 40.0
ROWS_PER_SECOND = (8.0, 11.0)
MEASURE_SECONDS = 2.0
# a steady tone has the same power in every block, so its peak reads its average
TONE_PEAK_OVER_AVERAGE_DB = 0.2
CLOCK_HZ = 100_000_000
# drains after each FFT stage and after the power pass, and the cycle that finds the next block
DRAIN_CYCLES = 21
# log2 N with averaging chosen by the service: the most FFTs that fit the 100 ms period, so the rows come
# on time and the share used is set by the FFT count and the cycle count
COVERAGE_CASES = [8, 10, 12]
COVERAGE_TOLERANCE = 0.02
COVERAGE_SECONDS = 3.0
ROW_PERIOD_US = 100000
# rows per second against 1 / ROW_PERIOD_US, both counted from the spectrum's counters
ON_TIME_TOLERANCE = 0.02
# at this rate collecting a block takes longer than transforming one, so a row uses every sample of its blocks
GAP_FREE_SAMPLE_RATE = 7680000
GAP_FREE_CASES = [10, 12]
GAP_FREE_TOLERANCE = 0.002


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = load("smoke-test")
service = load("svc-contract-test")


def dbfs(value):
    return (value - FULL_SCALE_VALUE) * DB_PER_STEP


def set_tone(dds_dir, frequency_hz, scale):
    """Drive one complex tone from the TX1 DDS; a negative frequency swaps the I and Q phases."""
    for channel, settings in smoke.DDS_TONE_CHANNELS.items():
        leads = (settings["phase"] != "0") == (frequency_hz >= 0)
        smoke.write_attr(f"{dds_dir}/{channel}_frequency", abs(frequency_hz))
        smoke.write_attr(f"{dds_dir}/{channel}_phase", "90000" if leads else "0")
        smoke.write_attr(f"{dds_dir}/{channel}_scale", scale if settings["scale"] else 0)
        smoke.write_attr(f"{dds_dir}/{channel}_raw", 1)
    return int(smoke.read_attr(f"{dds_dir}/out_altvoltage0_TX1_I_F1_frequency")) * (1 if frequency_hz >= 0 else -1)


def switch(base, parameters):
    """Request spectrum-v1 with the parameters and wait for ACTIVE; returns (status body, seconds) or a problem."""
    began = time.monotonic()
    status, reply = service.post_mode(base, {"profile": PROFILE, "parameters": parameters})
    if status != 202:
        return None, f"mode request answered {status} {reply}"
    body = service.wait_settled(base)
    dfx = body.get("dfx", {})
    if dfx.get("state") != "ACTIVE" or (body.get("module") or {}).get("profile") != PROFILE:
        return None, f"after the switch: state {dfx.get('state')}, error {dfx.get('last_error')}"
    return body, time.monotonic() - began


def read_rows(base, size, static=False):
    """Collect rows for MEASURE_SECONDS; returns (list of (average, peak) bin tuples, rows per second, problems).

    The rows are the loaded module's, or with static those of the static spectrum.
    """
    frame_type = service.WS_FRAME_TYPE_SPECTRUM if static else service.WS_FRAME_TYPE_MODULE
    client = service.WebSocket(base)
    try:
        status = (client.next_event("hello") or {}).get("status", {})
        epoch = (status.get("spectrum", {}).get("spectrum_epoch") if static
                 else status.get("dfx", {}).get("stream_epoch"))
        client.frames(count=2, epoch=epoch, frame_type=frame_type)
        began = time.monotonic()
        frames = client.frames(seconds=MEASURE_SECONDS, epoch=epoch, frame_type=frame_type)
        elapsed = time.monotonic() - began
    finally:
        client.close()
    problems, rows = [], []
    for header, payload in frames:
        module_id, payload_format, payload_bytes = header[4], header[5], header[9]
        if (module_id, payload_format) != (MODULE_ID, PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16):
            problems.append(f"frame from module {module_id}, payload format {payload_format}")
        elif payload_bytes != 4 * size or len(payload) != 4 * size:
            problems.append(f"payload of {len(payload)} bytes, expected {4 * size}")
        else:
            values = struct.unpack(f"<{2 * size}H", payload)
            rows.append((values[:size], values[size:]))
    if not rows:
        problems.append("no spectrum rows arrived")
    return rows, len(frames) / elapsed, problems[:3]


def tone_problems(rows, size, tone_hz, sample_rate):
    """Check the last row's average and peak for the tone; returns (problems, detail)."""
    average, peak = rows[-1]
    expected_bin = round(tone_hz * size / sample_rate) % size
    strongest = max(range(size), key=average.__getitem__)
    level = dbfs(average[strongest])
    peak_level = dbfs(peak[strongest])
    expected_level = 20 * math.log10(TONE_SCALE * (ADC_FULL_SCALE + 1) / ADC_FULL_SCALE)
    median = dbfs(sorted(average)[size // 2])
    problems = []
    if strongest != expected_bin or max(range(size), key=peak.__getitem__) != expected_bin:
        problems.append(f"strongest bin {strongest}, expected {expected_bin}")
    if not LEVEL_TOLERANCE_DB[0] <= level - expected_level <= LEVEL_TOLERANCE_DB[1]:
        problems.append(f"tone at {level:.1f} dBFS, expected {expected_level:.1f}")
    if abs(peak_level - level) > TONE_PEAK_OVER_AVERAGE_DB:
        problems.append(f"the tone's peak reads {peak_level:.2f} dBFS against an average of {level:.2f}")
    if level - median < MIN_PEAK_ABOVE_MEDIAN_DB:
        problems.append(f"tone only {level - median:.1f} dB above the median bin")
    if any(high < low for row_average, row_peak in rows for low, high in zip(row_average, row_peak)):
        problems.append("a peak value is below its average")
    return problems, f"bin {strongest}, {level:.2f} dBFS, peak {peak_level:.2f} dBFS, median bin {median:.1f} dBFS"


def engine_cycles(fft_log2):
    """Clock cycles the spectrum's engine spends on one block: FFT stages and power pass with their drains."""
    size = 1 << fft_log2
    return 1 + fft_log2 * (size // 2 + DRAIN_CYCLES) + size + DRAIN_CYCLES


def predicted_coverage(fft_log2, sample_rate, count):
    """Share of samples a spectrum of count FFTs per row uses: the samples of its blocks out of a row period's."""
    collect_cycles = (1 << fft_log2) * CLOCK_HZ / sample_rate
    block_seconds = max(collect_cycles, engine_cycles(fft_log2)) / CLOCK_HZ
    row_seconds = max(ROW_PERIOD_US / 1e6, count * block_seconds)
    return min(1.0, count * (1 << fft_log2) / (sample_rate * row_seconds))


def measure_coverage(base, fft_log2, sample_rate):
    """Run the static spectrum at this size with the averaging the service chooses.

    Returns (samples used / samples in, rows per second from the counters, FFTs per row, problems).
    """
    status, spectrum, error = service.put_spectrum(
        base, {"run": True, "parameters": {"fft_log2": fft_log2, "avg_auto": True, "row_period_us": ROW_PERIOD_US}})
    if status != 200 or spectrum.get("state") != "RUNNING":
        return None, None, None, [f"spectrum request answered {status} {error or spectrum}"]
    chosen = spectrum.get("parameters", {}).get("avg_count")
    expected = service.automatic_avg_count(fft_log2, ROW_PERIOD_US, sample_rate)
    problems = [] if chosen == expected else [f"the service chose {chosen} FFTs per row, expected {expected}"]
    time.sleep(0.5)
    first = service.get_status(base).get("spectrum", {}).get("counters", {})
    time.sleep(COVERAGE_SECONDS)
    second = service.get_status(base).get("spectrum", {}).get("counters", {})
    samples_in = second.get("input_samples", 0) - first.get("input_samples", 0)
    if samples_in <= 0:
        return None, None, chosen, problems + ["no input samples counted"]
    # the input count is the radio's clock, so rows per second by it does not depend on when the replies came
    rate = (second.get("output_frames", 0) - first.get("output_frames", 0)) * sample_rate / samples_in
    if abs(rate * ROW_PERIOD_US / 1e6 - 1) > ON_TIME_TOLERANCE:
        problems.append(f"{rate:.2f} rows per second, expected {1e6 / ROW_PERIOD_US:.2f}")
    return (second.get("samples_used", 0) - first.get("samples_used", 0)) / samples_in, rate, chosen, problems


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
        adc_dir = f"/sys/bus/iio/devices/{devices['cf-ad9361-lpc']}"
        saved_loopback = smoke.read_attr(f"{phy_debug}/loopback")
        saved_dds = smoke.save_dds(dds_dir)
        saved_tx_gain = smoke.save_tx_gain(phy_dir)
        sample_rate = int(smoke.read_attr(f"{adc_dir}/in_voltage_sampling_frequency"))
        print(f"spectrum-test: {smoke.HOST} through {base}, sample rate {sample_rate} sps")
        try:
            for path in saved_tx_gain:
                smoke.write_attr(path, smoke.TX_MAX_ATTENUATION_DB)
            tone_hz = set_tone(dds_dir, sample_rate // 8, TONE_SCALE)
            smoke.write_attr(f"{phy_debug}/loopback", 1)
            service.put_json(base, "/api/v1/stream", {"run": True})

            for fft_log2 in FFT_LOG2_RANGE:
                size = 1 << fft_log2
                body, took = switch(base, {"fft_log2": fft_log2, "avg_log2": AVG_LOG2})
                if body is None:
                    record(f"N = {size}", [took])
                    continue
                rows, rate, problems = read_rows(base, size)
                detail = ""
                if rows:
                    found, detail = tone_problems(rows, size, tone_hz, sample_rate)
                    problems += found
                    if not ROWS_PER_SECOND[0] <= rate <= ROWS_PER_SECOND[1]:
                        problems.append(f"{rate:.1f} rows per second")
                record(f"N = {size}", problems, f"{detail}, {rate:.1f} rows/s, switch {took:.2f} s")

            size = 1024
            body, took = switch(base, {"fft_log2": 10, "avg_log2": AVG_LOG2})
            if body is None:
                record("negative tone", [took])
            else:
                tone_hz = set_tone(dds_dir, -(sample_rate // 5), TONE_SCALE)
                time.sleep(0.3)
                rows, _, problems = read_rows(base, size)
                found, detail = tone_problems(rows, size, tone_hz, sample_rate) if rows else ([], "")
                record("negative tone", problems + found, f"{tone_hz} Hz: {detail}")

                set_tone(dds_dir, tone_hz, 0)
                time.sleep(0.3)
                rows, _, problems = read_rows(base, size)
                if rows:
                    highest = dbfs(max(max(rows[-1][0]), max(rows[-1][1])))
                    if highest > -60:
                        problems.append(f"highest bin at {highest:.1f} dBFS with the tone off")
                    record("tone off", problems, f"highest bin {highest:.1f} dBFS")
                else:
                    record("tone off", problems)

            static = service.get_status(base).get("spectrum") or {}
            if static.get("state") == "FAILED":
                print(f"  note  static spectrum not checked: {static.get('error')}")
            else:
                tone_hz = set_tone(dds_dir, sample_rate // 8, TONE_SCALE)
                time.sleep(0.3)
                for fft_log2 in FFT_LOG2_RANGE:
                    size = 1 << fft_log2
                    status, spectrum, error = service.put_spectrum(
                        base, {"run": True, "parameters": {"fft_log2": fft_log2, "avg_auto": False, "avg_log2": AVG_LOG2}})
                    if status != 200 or spectrum.get("state") != "RUNNING":
                        record(f"static {size}", [f"spectrum request answered {status} {error or spectrum}"])
                        continue
                    rows, rate, problems = read_rows(base, size, static=True)
                    detail = ""
                    if rows:
                        found, detail = tone_problems(rows, size, tone_hz, sample_rate)
                        problems += found
                        if not ROWS_PER_SECOND[0] <= rate <= ROWS_PER_SECOND[1]:
                            problems.append(f"{rate:.1f} rows per second")
                    record(f"static {size}", problems, f"{detail}, {rate:.1f} rows/s")

                for fft_log2 in COVERAGE_CASES:
                    size = 1 << fft_log2
                    coverage, rate, chosen, problems = measure_coverage(base, fft_log2, sample_rate)
                    predicted = predicted_coverage(fft_log2, sample_rate, chosen or 1)
                    if coverage is not None and abs(coverage - predicted) > COVERAGE_TOLERANCE:
                        problems.append(f"used {coverage:.1%} of the samples, predicted {predicted:.1%}")
                    record(f"coverage {size}", problems, "" if coverage is None else
                           f"{coverage:.1%} of {sample_rate} sps used, predicted {predicted:.1%}, "
                           f"{chosen} FFTs per row chosen, {rate:.2f} rows/s")

                radio = service.get_status(base).get("radio", {})
                status, reply = service.put_radio(base, {"sample_rate_sps": GAP_FREE_SAMPLE_RATE})
                if status != 200:
                    record("gap-free", [f"radio request answered {status} {reply}"])
                else:
                    try:
                        for fft_log2 in GAP_FREE_CASES:
                            size = 1 << fft_log2
                            coverage, rate, chosen, problems = measure_coverage(base, fft_log2, GAP_FREE_SAMPLE_RATE)
                            predicted = predicted_coverage(fft_log2, GAP_FREE_SAMPLE_RATE, chosen or 1)
                            if coverage is not None and abs(coverage - predicted) > GAP_FREE_TOLERANCE:
                                problems.append(f"used {coverage:.2%} of the samples, every sample of the blocks "
                                                f"is {predicted:.2%}")
                            record(f"gap-free {size}", problems, "" if coverage is None else
                                   f"{coverage:.2%} of {GAP_FREE_SAMPLE_RATE} sps used, predicted {predicted:.2%}, "
                                   f"{chosen} FFTs per row chosen, {rate:.2f} rows/s")
                    finally:
                        service.put_radio(base, {"sample_rate_sps": radio.get("sample_rate_sps", sample_rate),
                                                 "rf_bandwidth_hz": radio.get("rf_bandwidth_hz")})
        finally:
            service.put_spectrum(base, {"run": True, "parameters": service.STATIC_SPECTRUM_DEFAULTS})
            for channel in smoke.DDS_TONE_CHANNELS:
                smoke.write_attr(f"{dds_dir}/{channel}_scale", 0)
            smoke.write_attr(f"{phy_debug}/loopback", saved_loopback)
            for path, value in saved_dds.items():
                smoke.write_attr(path, value)
            for path, value in saved_tx_gain.items():
                smoke.write_attr(path, value)
            service.post_mode(base, {"profile": "null-v1"})
            restored = service.wait_settled(base)
        record("restore", [] if (restored.get("module") or {}).get("profile") == "null-v1"
               and restored.get("dfx", {}).get("state") == "ACTIVE" else ["null-v1 is not back"],
               f"null-v1, {restored.get('dfx', {}).get('state')}")
    except smoke.BoardUnreachable as error:
        print(f"spectrum-test: board not reachable: {error}", file=sys.stderr)
        return 2

    print(f"spectrum-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
