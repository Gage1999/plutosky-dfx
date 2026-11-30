#!/usr/bin/env python3
"""Measure what this board's radio does beyond the AD9363 datasheet.

Four parts, each optional:
- prbs: at each sample rate the AD9363 sends a PRBS over the LVDS data pins;
  the driver's delay scan maps the timing window and the ADI core's PN
  checker watches every sample for a set time
- tuning: the receive LO stepped from 70 MHz to 6 GHz through the service,
  checking the answer, the readback, VCO lock and calibration errors
- soak: 61.44 MSPS with the widest analog filter, the PRBS checked and both
  chip temperatures logged while the capture probe runs the DMA
- filter: the receiver's own noise at high gain shows the passband for each
  analog bandwidth setting at 61.44 MSPS; needs the antenna disconnected
Only settings inside the guaranteed range count toward the exit status;
beyond it the results are measurements.  TX is left as found.  Ends with the
radio settings and PRBS injection as they were.
Exit status: 0 all counted checks passed, 1 one failed, 2 the board was not reachable.
"""

import argparse
import datetime
import importlib.util
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
SAVE_DIR = REPO / "build" / "radio-limits"
REMOTE_PROBE = "/tmp/capture-probe"

RATES = [2083333, 7680000, 15360000, 30720000, 40000000, 50000000, 56000000, 61440000]
GUARANTEED_RATE_MAX = 30720000
GUARANTEED_LO_MIN = 325000000
GUARANTEED_LO_MAX = 3800000000
PN_SECONDS = 10.0
PRBS_OFF, PRBS_RX = 0, 2
CHANNELS = 4
DELAY_STEPS = 16
# AD9363 register 0x006: DATA_CLK delay in bits 7:4, RX data delay in bits 3:0
REG_RX_CLOCK_DATA_DELAY = 0x006
# AD9363 register 0x247: bit 1 is the RX synthesizer VCO lock
REG_RX_VCO_LOCK = 0x247
VCO_LOCK = 0x2

TUNING_POINTS = sorted({70000000, GUARANTEED_LO_MIN, GUARANTEED_LO_MAX}
                       | set(range(100000000, 1000000000, 50000000))
                       | set(range(1000000000, 6000000001, 100000000)))
LO_TOLERANCE_HZ = 100
# calibration and synthesizer failures the driver logs against the radio
DRIVER_ERROR_PATTERN = "ad9361.*(timeout|fail)"

SOAK_SECONDS = 900.0
SOAK_INTERVAL = 30.0
SOAK_RATE = 61440000
SOAK_BANDWIDTH_HZ = 56000000
# a plateau: the last five minutes rise by less than this
PLATEAU_RISE_C = 1.0
PLATEAU_SECONDS = 300.0

FILTER_RATE = 61440000
FILTER_BANDWIDTHS = [20000000, 30000000, 40000000, 50000000, 56000000]
FILTER_CENTER_HZ = 1000000000
FILTER_GAIN_DB = 70
# the same capture at the lowest gain: the radio's noise falls below the ADC's, leaving the digital filters' shape
CONTROL_GAIN_DB = 0
CAPTURE_SAMPLES = 1 << 20
FFT_SIZE = 4096
GROUP_HZ = 500000
# the DC correction notches the centre, so the reference is taken beside it
DC_EXCLUDE_HZ = 500000
REFERENCE_HZ = 2000000
ADC_FULL_SCALE = 2048
CLIP_LEVEL = 2047


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = load("smoke-test")
service = load("svc-contract-test")


def mhz(value):
    return f"{value / 1e6:g}"


def set_radio(base, body, settle=0.5):
    """Apply radio settings through the service; returns (problems, radio as the service reports it)."""
    status, reply = service.put_radio(base, body)
    if status != 200:
        return [f"radio request {body} answered {status} {reply}"], None
    time.sleep(settle)
    return [], service.get_status(base)["radio"]


def read_register(address):
    return int(smoke.remote(f"iio_reg ad9361-phy {address:#x}").strip(), 0)


def eye_scan(phy_debug):
    """Run the driver's 16 x 16 delay scan at the current rate; returns grid[data delay][clock delay] as pass flags."""
    smoke.write_attr(f"{phy_debug}/bist_timing_analysis", 1)
    report = smoke.read_attr(f"{phy_debug}/bist_timing_analysis")
    grid = []
    for line in report.splitlines():
        head, _, cells = line.partition(":")
        if len(head) == 1 and head in "0123456789abcdef":
            flags = cells.split()
            if len(flags) == DELAY_STEPS:
                grid.append([flag == "o" for flag in flags])
    if len(grid) != DELAY_STEPS:
        raise ValueError(f"unreadable delay scan: {report!r}")
    return grid


def eye_window(grid, clock, data):
    """Passing range of data minus clock delay around the given setting, counting a skew only if every cell passes.

    Returns (low, high) skews or None when the setting's own skew fails.
    """
    def passes(skew):
        cells = [grid[c + skew][c] for c in range(DELAY_STEPS) if 0 <= c + skew < DELAY_STEPS]
        return bool(cells) and all(cells)

    chosen = data - clock
    if not passes(chosen):
        return None
    low = high = chosen
    while low - 1 > -DELAY_STEPS and passes(low - 1):
        low -= 1
    while high + 1 < DELAY_STEPS and passes(high + 1):
        high += 1
    return low, high


def pn_check(adc_debug):
    """Read the PN checker, which also clears what it latched; returns (in sync count, lines)."""
    lines = [line.strip() for line in smoke.read_attr(f"{adc_debug}/pseudorandom_err_check").splitlines() if line.strip()]
    return sum("In Sync : OK" in line for line in lines), lines


def temperatures(phy, xadc):
    """Return (AD9363 degC, Zynq degC)."""
    values = smoke.remote(f"cat /sys/bus/iio/devices/{phy}/in_temp0_input /sys/bus/iio/devices/{xadc}/in_temp0_raw "
                          f"/sys/bus/iio/devices/{xadc}/in_temp0_offset /sys/bus/iio/devices/{xadc}/in_temp0_scale").split()
    rfic = float(values[0]) / 1000
    zynq = (float(values[1]) + float(values[2])) * float(values[3]) / 1000
    return rfic, zynq


def run_prbs(base, devices, rates, seconds, record, log):
    phy_debug = f"/sys/kernel/debug/iio/{devices['ad9361-phy']}"
    adc_debug = f"/sys/kernel/debug/iio/{devices['cf-ad9361-lpc']}"
    for rate in rates:
        counted = rate <= GUARANTEED_RATE_MAX
        problems, radio = set_radio(base, {"sample_rate_sps": rate})
        if problems:
            record(f"{mhz(rate)} MSPS prbs", problems, counted=counted)
            continue
        grid = eye_scan(phy_debug)
        setting = read_register(REG_RX_CLOCK_DATA_DELAY)
        clock, data = setting >> 4, setting & 0xF
        window = eye_window(grid, clock, data)
        smoke.write_attr(f"{phy_debug}/bist_prbs", PRBS_RX)
        try:
            pn_check(adc_debug)
            time.sleep(seconds)
            in_sync, lines = pn_check(adc_debug)
        finally:
            smoke.write_attr(f"{phy_debug}/bist_prbs", PRBS_OFF)
        passing = sum(map(sum, grid))
        if window is None:
            problems.append(f"the driver's delay setting (clock {clock}, data {data}) fails the scan")
            margin = "setting outside the window"
        else:
            skew = data - clock
            margin = (f"window {window[1] - window[0] + 1} steps wide, the driver's setting {skew - window[0]} "
                      f"from its low edge and {window[1] - skew} from its high edge")
        if in_sync != CHANNELS:
            problems.append(f"PN check after {seconds:g} s: {'; '.join(lines)}")
        record(f"{mhz(radio['sample_rate_sps'])} MSPS prbs", problems,
               f"{passing} of 256 delay settings pass, {margin}; PN {in_sync}/{CHANNELS} in sync over {seconds:g} s",
               counted=counted)
        log["prbs"].append({"sample_rate_sps": radio["sample_rate_sps"], "grid": ["".join("o" if c else "." for c in row)
                                                                                for row in grid],
                            "clock_delay": clock, "data_delay": data, "window": window, "pn_in_sync": in_sync,
                            "pn_seconds": seconds, "pn_report": lines})


def run_tuning(base, devices, record, log):
    """Step the LO across TUNING_POINTS, then put it back where it was."""
    original = service.get_status(base)["radio"]["center_frequency_hz"]
    try:
        tune_points(base, devices, record, log)
    finally:
        service.put_radio(base, {"center_frequency_hz": original})


def tune_points(base, devices, record, log):
    lo_path = f"/sys/bus/iio/devices/{devices['ad9361-phy']}/out_altvoltage0_RX_LO_frequency"
    count_errors = f"dmesg | grep -c -i -E {shlex.quote(DRIVER_ERROR_PATTERN)} || true"
    errors_before = int(smoke.remote(count_errors).strip() or 0)
    bands = {"below": [], "guaranteed": [], "above": []}
    for frequency in TUNING_POINTS:
        began = time.monotonic()
        status, reply = service.put_radio(base, {"center_frequency_hz": frequency})
        took = time.monotonic() - began
        problems = [] if status == 200 else [f"answered {status} {reply}"]
        values = smoke.remote(f"cat {lo_path}; iio_reg ad9361-phy {REG_RX_VCO_LOCK:#x}; {count_errors}").split()
        readback, lock, errors = int(values[0]), int(values[1], 0), int(values[2])
        if abs(readback - frequency) > LO_TOLERANCE_HZ:
            problems.append(f"LO reads {readback} Hz")
        if not lock & VCO_LOCK:
            problems.append(f"VCO not locked (0x247 = {lock:#04x})")
        if errors > errors_before:
            problems.append(f"{errors - errors_before} new driver error lines")
        errors_before = errors
        band = "below" if frequency < GUARANTEED_LO_MIN else "above" if frequency > GUARANTEED_LO_MAX else "guaranteed"
        bands[band].append((frequency, problems, took))
        log["tuning"].append({"frequency_hz": frequency, "status": status, "readback_hz": readback,
                              "vco_lock": bool(lock & VCO_LOCK), "seconds": round(took, 3), "problems": problems})
    for band, points in bands.items():
        if not points:
            continue
        failed = [f"{mhz(frequency)} MHz: {', '.join(problems)}" for frequency, problems, _ in points if problems]
        span = f"{mhz(points[0][0])} to {mhz(points[-1][0])} MHz"
        record(f"tuning {band}", failed, f"{span}: {len(points) - len(failed)} of {len(points)} points locked and "
               f"read back, slowest {max(took for _, _, took in points):.2f} s", counted=band == "guaranteed")


def run_soak(base, devices, seconds, probe_args, record, log):
    phy, xadc = devices["ad9361-phy"], devices["xadc"]
    phy_debug = f"/sys/kernel/debug/iio/{phy}"
    adc_debug = f"/sys/kernel/debug/iio/{devices['cf-ad9361-lpc']}"
    before = temperatures(phy, xadc)
    problems, radio = set_radio(base, {"sample_rate_sps": SOAK_RATE, "rf_bandwidth_hz": SOAK_BANDWIDTH_HZ})
    if problems:
        record("soak", problems, counted=False)
        return
    smoke.write_attr(f"{phy_debug}/bist_prbs", PRBS_RX)
    command = " ".join(shlex.quote(part) for part in
                       [REMOTE_PROBE, "--stage", "dma", "--seconds", str(seconds)] + probe_args)
    probe = subprocess.Popen(list(smoke.SSH) + [command], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    readings, bad_intervals = [], []
    try:
        pn_check(adc_debug)
        began = time.monotonic()
        while True:
            elapsed = time.monotonic() - began
            if elapsed >= seconds:
                break
            time.sleep(min(SOAK_INTERVAL, seconds - elapsed))
            elapsed = time.monotonic() - began
            in_sync, lines = pn_check(adc_debug)
            rfic, zynq = temperatures(phy, xadc)
            readings.append({"seconds": round(elapsed, 1), "rfic_c": round(rfic, 2), "zynq_c": round(zynq, 2),
                             "pn_in_sync": in_sync})
            print(f"        {elapsed:5.0f} s  AD9363 {rfic:5.1f} C  Zynq {zynq:5.1f} C  PN {in_sync}/{CHANNELS}", flush=True)
            if in_sync != CHANNELS:
                bad_intervals.append(f"{elapsed:.0f} s: {'; '.join(lines)}")
        output, error = probe.communicate(timeout=120)
    finally:
        if probe.poll() is None:
            smoke.remote(f"killall -INT {Path(REMOTE_PROBE).name} || true")
            probe.communicate(timeout=60)
        smoke.write_attr(f"{phy_debug}/bist_prbs", PRBS_OFF)
    result = (json.loads(output.decode().strip().splitlines()[-1]) if probe.returncode == 0
              else {"error": error.decode(errors="replace").strip() or f"exit {probe.returncode}"})
    problems = [f"PN errors in {len(bad_intervals)} of {len(readings)} intervals, first {bad_intervals[0]}"] if bad_intervals else []
    if "error" in result:
        problems.append(f"probe: {result['error']}")
    late = [r for r in readings if r["seconds"] >= readings[-1]["seconds"] - PLATEAU_SECONDS] if readings else []
    rise = late[-1]["rfic_c"] - late[0]["rfic_c"] if len(late) > 1 else float("nan")
    peak_rfic = max(r["rfic_c"] for r in readings) if readings else float("nan")
    peak_zynq = max(r["zynq_c"] for r in readings) if readings else float("nan")
    settled = "settled" if rise < PLATEAU_RISE_C else "still rising"
    detail = (f"{seconds:g} s at {mhz(radio['sample_rate_sps'])} MSPS, {mhz(radio['rf_bandwidth_hz'])} MHz: AD9363 "
              f"{before[0]:.1f} -> peak {peak_rfic:.1f} C ({settled}, {rise:+.1f} C in the last {PLATEAU_SECONDS:g} s), Zynq "
              f"{before[1]:.1f} -> peak {peak_zynq:.1f} C; PN {len(readings) - len(bad_intervals)} of {len(readings)} "
              f"intervals clean")
    if "error" not in result:
        detail += (f"; DMA {result.get('measured_sps', 0) / 1e6:.2f} MSPS measured, longest hold "
                   f"{result.get('max_hold_ms', 0):.1f} ms, probe CPU {result.get('probe_cpu_percent', 0):.0f} %")
    record("soak", problems, detail, counted=False)
    log["soak"] = {"before": {"rfic_c": round(before[0], 2), "zynq_c": round(before[1], 2)}, "readings": readings,
                   "probe": result, "radio": radio}


def capture(samples):
    """Capture RX1 as complex int16 through the IIO buffer in one block, so the samples are contiguous."""
    raw = smoke.remote(f"iio_readdev -u local: -b {samples} -s {samples} cf-ad9361-lpc voltage0 voltage1", binary=True)
    values = np.frombuffer(raw, dtype="<i2")
    if len(values) != 2 * samples:
        raise ValueError(f"captured {len(values) // 2} of {samples} samples")
    return values


def noise_profile(values, rate):
    """Averaged spectrum in dBFS per bin, then the median of each GROUP_HZ group; returns (bin dB, freqs, groups)."""
    iq = (values[0::2].astype(np.float64) + 1j * values[1::2].astype(np.float64)) / ADC_FULL_SCALE
    window = np.hanning(FFT_SIZE)
    segments = iq[: len(iq) // FFT_SIZE * FFT_SIZE].reshape(-1, FFT_SIZE) * window
    power = np.mean(np.abs(np.fft.fft(segments, axis=1)) ** 2, axis=0) / np.sum(window) ** 2
    power_db = 10 * np.log10(np.fft.fftshift(power) + 1e-30)
    freqs = np.fft.fftshift(np.fft.fftfreq(FFT_SIZE, 1 / rate))
    groups = []
    edges = np.arange(-rate / 2, rate / 2 + 1, GROUP_HZ)
    for low, high in zip(edges[:-1], edges[1:]):
        inside = (freqs >= low) & (freqs < high)
        if inside.any():
            groups.append(((low + high) / 2, float(np.median(power_db[inside]))))
    return power_db, freqs, groups


def band_edges(groups, reference, drop_db):
    """Offsets of the outermost groups before the level first falls drop_db below the reference, walking out from DC."""
    def walk(side):
        edge = 0.0
        for centre, level in sorted((g for g in groups if side * g[0] > DC_EXCLUDE_HZ), key=lambda g: abs(g[0])):
            if level < reference - drop_db:
                break
            edge = centre
        return edge
    return walk(-1), walk(1)


def run_filter(base, center, record, log):
    problems, radio = set_radio(base, {"center_frequency_hz": center, "sample_rate_sps": FILTER_RATE,
                                       "gain_mode": "manual", "gain_db": FILTER_GAIN_DB})
    if problems:
        record("filter", problems, counted=False)
        return
    runs = [(bandwidth, FILTER_GAIN_DB) for bandwidth in FILTER_BANDWIDTHS] + [(FILTER_BANDWIDTHS[-1], CONTROL_GAIN_DB)]
    for bandwidth, gain in runs:
        name = f"filter {mhz(bandwidth)} MHz" + (f" gain {gain}" if gain != FILTER_GAIN_DB else "")
        problems, radio = set_radio(base, {"rf_bandwidth_hz": bandwidth, "gain_db": gain})
        if problems:
            record(name, problems, counted=False)
            continue
        values = capture(CAPTURE_SAMPLES)
        clipped = int(np.count_nonzero(np.abs(values) >= CLIP_LEVEL))
        power_db, freqs, groups = noise_profile(values, radio["sample_rate_sps"])
        near = (np.abs(freqs) >= DC_EXCLUDE_HZ) & (np.abs(freqs) <= REFERENCE_HZ)
        reference = float(np.median(power_db[near]))
        one = band_edges(groups, reference, 1.0)
        three = band_edges(groups, reference, 3.0)
        problems = [f"{clipped} clipped values"] if clipped else []
        per_bin = f"dBFS per {radio['sample_rate_sps'] / FFT_SIZE / 1e3:.0f} kHz bin"
        if gain == CONTROL_GAIN_DB:
            outer = [level for centre, level in groups if abs(centre) >= radio["sample_rate_sps"] / 2 - REFERENCE_HZ]
            detail = (f"the converter's own noise: {reference:.1f} {per_bin} beside DC, "
                      f"{max(outer) - reference:+.1f} dB at the band edges")
        else:
            detail = (f"-1 dB at {mhz(one[0])} / +{mhz(one[1])} MHz, -3 dB at {mhz(three[0])} / +{mhz(three[1])} MHz "
                      f"({mhz(three[1] - three[0])} MHz wide); {reference:.1f} {per_bin} beside DC")
        record(name, problems, detail, counted=False)
        log["filter"].append({"rf_bandwidth_hz": radio["rf_bandwidth_hz"], "gain_db": radio["gain_db"],
                              "center_frequency_hz": radio["center_frequency_hz"],
                              "sample_rate_sps": radio["sample_rate_sps"], "reference_dbfs": round(reference, 2),
                              "minus_1db_hz": one, "minus_3db_hz": three, "clipped": clipped,
                              "profile": [(round(centre), round(level - reference, 2)) for centre, level in groups]})


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    parser.add_argument("--probe", type=Path, help="the capture probe built for the board, for the soak")
    parser.add_argument("--stages", nargs="+", default=["prbs", "tuning", "soak", "filter"],
                        choices=["prbs", "tuning", "soak", "filter"], help="parts to run")
    parser.add_argument("--rates", type=int, nargs="+", default=RATES, help="sample rates for the PRBS check")
    parser.add_argument("--pn-seconds", type=float, default=PN_SECONDS, help="PRBS checking time at each rate")
    parser.add_argument("--soak", type=float, default=SOAK_SECONDS, help="length of the soak in seconds")
    parser.add_argument("--probe-args", default="--realtime", help="options for the capture probe during the soak")
    parser.add_argument("--antenna-off", action="store_true",
                        help="confirms the antenna is disconnected; the filter part runs only with it")
    parser.add_argument("--filter-center", type=int, default=FILTER_CENTER_HZ, help="LO for the filter part")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results, uncounted = [], []
    log = {"prbs": [], "tuning": [], "soak": None, "filter": []}

    def record(name, problems, detail="", counted=True):
        if counted:
            results.append(not problems)
            label = "FAIL" if problems else "PASS"
        else:
            uncounted.append(name)
            label = "fail*" if problems else "meas*"
        print(f"  {label:5} {name:24} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        devices = smoke.iio_devices()
        phy_debug = f"/sys/kernel/debug/iio/{devices['ad9361-phy']}"
        saved_prbs = smoke.read_attr(f"{phy_debug}/bist_prbs")
        start = service.get_status(base)
        radio = start["radio"]
        log["start"] = {"radio": radio, "service": start["service"].get("build_id"),
                        "static_commit": start["firmware"].get("static_commit")}
        print(f"radio-limits: {smoke.HOST}, service {start['service']['build_id']}, static "
              f"{start['firmware'].get('static_commit', '')[:8]}, parts {', '.join(args.stages)}", flush=True)
        if "soak" in args.stages:
            if not args.probe:
                parser.error("the soak needs --probe")
            subprocess.run(list(smoke.SSH) + [f"cat > {REMOTE_PROBE} && chmod +x {REMOTE_PROBE}"],
                           stdin=args.probe.open("rb"), check=True, timeout=60)
        try:
            if "prbs" in args.stages:
                run_prbs(base, devices, args.rates, args.pn_seconds, record, log)
            if "tuning" in args.stages:
                run_tuning(base, devices, record, log)
            if "soak" in args.stages and args.soak > 0:
                run_soak(base, devices, args.soak, shlex.split(args.probe_args), record, log)
            if "filter" in args.stages:
                if args.antenna_off:
                    run_filter(base, args.filter_center, record, log)
                else:
                    print("  skip  filter                   needs the antenna disconnected and --antenna-off", flush=True)
        finally:
            smoke.write_attr(f"{phy_debug}/bist_prbs", saved_prbs)
            restore = {key: radio[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode")}
            if radio["gain_mode"] == "manual":
                restore["gain_db"] = radio["gain_db"]
            service.put_radio(base, restore)
        end = service.get_status(base)["radio"]
        record("restore", [] if all(end[key] == radio[key] for key in restore) else [f"radio {end}"],
               "radio settings and PRBS injection as before")
    except smoke.BoardUnreachable as error:
        print(f"radio-limits: board not reachable: {error}", file=sys.stderr)
        return 2
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    saved = SAVE_DIR / f"radio-limits-{stamp}.json"
    saved.write_text(json.dumps(log, indent=1) + "\n")
    if uncounted:
        print("  * beyond the guaranteed range: measured, not counted in the exit status")
    print(f"radio-limits: {'PASS' if all(results) else 'FAIL'}, results in {saved.relative_to(REPO)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
