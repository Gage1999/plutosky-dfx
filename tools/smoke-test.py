#!/usr/bin/env python3
"""Run the on-board checks over SSH and report pass or fail per step.

Covers driver probe, PRBS on the LVDS interface, DDS loopback through DMA and
the DFX kernel interfaces. Radio test settings are restored afterwards,
except that the TX1 DDS tones are always left muted.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import cmath
import datetime
import json
import math
import os
import shlex
import struct
import subprocess
import sys
import time


# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
# busybox on the board has no timeout, so a hung DMA read is bounded here
COMMAND_TIMEOUT = 60

IIO_NAMES = ("ad9361-phy", "xadc", "cf-ad9361-lpc", "cf-ad9361-dds-core-lpc")
TONE_HZ = 2000000
TONE_SCALE = 0.25
ADC_FULL_SCALE = 2048
CAPTURE_SAMPLES = 16384
FREQUENCY_TOLERANCE_HZ = 1000
AMPLITUDE_TOLERANCE = 0.05
MIN_TONE_SNR_DB = 40.0

# TX1 DDS channels: I leads Q by 90 degrees for a single complex tone
DDS_TONE_CHANNELS = {
    "out_altvoltage0_TX1_I_F1": {"phase": "90000", "scale": TONE_SCALE},
    "out_altvoltage1_TX1_I_F2": {"phase": "90000", "scale": 0.0},
    "out_altvoltage2_TX1_Q_F1": {"phase": "0", "scale": TONE_SCALE},
    "out_altvoltage3_TX1_Q_F2": {"phase": "0", "scale": 0.0},
}
# scale is not restored: every run ends with the DDS muted, so a test tone
# left on by hand or by an earlier run cannot keep transmitting
DDS_RESTORED_ATTRIBUTES = ("phase", "frequency", "raw")
TX_GAIN_ATTRIBUTES = ("out_voltage0_hardwaregain", "out_voltage1_hardwaregain")
TX_MAX_ATTENUATION_DB = "-89.75"


class BoardUnreachable(Exception):
    pass


def remote(command, binary=False):
    """Run a shell command on the board and return its stdout.

    Raises BoardUnreachable on SSH failure or timeout, CalledProcessError if
    the command itself fails.
    """
    try:
        result = subprocess.run(SSH + [command], capture_output=True,
                                timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise BoardUnreachable(f"timed out after {COMMAND_TIMEOUT} s: {command}") from error
    # ssh itself exits 255; anything else is the remote command's status
    if result.returncode == 255:
        raise BoardUnreachable(result.stderr.decode(errors="replace").strip())
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, command,
                                            result.stdout, result.stderr)
    return result.stdout if binary else result.stdout.decode(errors="replace")


def wait_for_board(seconds):
    """Poll SSH until the board answers or the deadline passes."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            remote("true")
            return
        except BoardUnreachable:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)


def iio_devices():
    """Map IIO device names to sysfs directory names, e.g. iio:device0."""
    listing = remote("cd /sys/bus/iio/devices && grep -H . iio:device*/name")
    devices = {}
    for line in listing.splitlines():
        directory, _, name = line.partition("/name:")
        devices[name.strip()] = directory
    return devices


def write_attr(path, value):
    remote(f"echo {shlex.quote(str(value))} > {shlex.quote(path)}")


def read_attr(path):
    return remote(f"cat {shlex.quote(path)}").strip()


def check_probe(devices):
    """On-board check 1: radio and both converter cores probed cleanly."""
    log = remote("dmesg")
    problems = []
    # the log is a ring: once the first boot line has left it, the probe lines may be gone too
    from_boot = "Booting Linux on physical CPU" in log
    if from_boot and "AD936x Rev 0 successfully initialized" not in log:
        problems.append("no 'AD936x Rev 0 successfully initialized' in dmesg")
    for driver in ("cf_axi_adc", "cf_axi_dds") if from_boot else ():
        if driver not in log:
            problems.append(f"{driver} not in dmesg")
    for marker in ("Calibration TIMEOUT", "deferred probe pending"):
        if marker in log:
            problems.append(f"dmesg contains '{marker}'")
    missing = [name for name in IIO_NAMES if name not in devices]
    if missing:
        problems.append(f"IIO devices missing: {', '.join(missing)}")
    return problems, f"{len(devices)} IIO devices" + ("" if from_boot else ", boot messages no longer in the kernel log")


def check_prbs(devices):
    """On-board check 2: RX PRBS injection is in sync on all four channels."""
    phy_debug = f"/sys/kernel/debug/iio/{devices['ad9361-phy']}"
    adc_debug = f"/sys/kernel/debug/iio/{devices['cf-ad9361-lpc']}"
    saved_mode = read_attr(f"{phy_debug}/bist_prbs")
    try:
        write_attr(f"{phy_debug}/bist_prbs", 2)
        # the first read clears errors latched before injection started
        read_attr(f"{adc_debug}/pseudorandom_err_check")
        report = read_attr(f"{adc_debug}/pseudorandom_err_check")
    finally:
        write_attr(f"{phy_debug}/bist_prbs", saved_mode)
    lines = [line.strip() for line in report.splitlines() if line.strip()]
    in_sync = [line for line in lines if "In Sync : OK" in line]
    problems = [] if len(in_sync) == 4 else [f"PN check: {'; '.join(lines)}"]
    return problems, f"{len(in_sync)}/4 channels in sync"


def save_dds(dds_dir):
    """Return the current value of the DDS attributes restored after the test."""
    return {f"{dds_dir}/{channel}_{attr}": read_attr(f"{dds_dir}/{channel}_{attr}")
            for channel in DDS_TONE_CHANNELS for attr in DDS_RESTORED_ATTRIBUTES}


def dds_tone_enabled(dds_dir):
    """Return True if any TX1 DDS tone has a non-zero scale."""
    return any(float(read_attr(f"{dds_dir}/{channel}_scale")) != 0
               for channel in DDS_TONE_CHANNELS)


def save_tx_gain(phy_dir):
    """Return the TX attenuation of both channels, as writable values."""
    # sysfs reads back "-10.000000 dB" but rejects the unit on write
    return {f"{phy_dir}/{attr}": read_attr(f"{phy_dir}/{attr}").split()[0]
            for attr in TX_GAIN_ATTRIBUTES}


def tone_metrics(raw, sample_rate):
    """Measure frequency, mean amplitude and SNR of a single complex tone.

    raw is interleaved little-endian int16 I/Q. Frequency comes from the mean
    phase step, SNR from the residual after subtracting the fitted tone.
    """
    values = struct.unpack(f"<{len(raw) // 2}h", raw)
    iq = [complex(i, q) for i, q in zip(values[0::2], values[1::2])]
    step = sum(b * a.conjugate() for a, b in zip(iq, iq[1:]))
    frequency = cmath.phase(step) * sample_rate / (2 * math.pi)
    omega = 2 * math.pi * frequency / sample_rate
    rotations = [cmath.exp(-1j * omega * n) for n in range(len(iq))]
    fit = sum(x * r for x, r in zip(iq, rotations)) / len(iq)
    residual = sum(abs(x - fit / r) ** 2 for x, r in zip(iq, rotations)) / len(iq)
    amplitude = sum(abs(x) for x in iq) / len(iq)
    snr_db = 10 * math.log10(abs(fit) ** 2 / max(residual, 1e-12))
    return frequency, amplitude, snr_db


def check_loopback(devices):
    """On-board check 3: DDS tone through AD9363 digital loopback into DMA."""
    phy_debug = f"/sys/kernel/debug/iio/{devices['ad9361-phy']}"
    phy_dir = f"/sys/bus/iio/devices/{devices['ad9361-phy']}"
    dds_dir = f"/sys/bus/iio/devices/{devices['cf-ad9361-dds-core-lpc']}"
    adc_dir = f"/sys/bus/iio/devices/{devices['cf-ad9361-lpc']}"
    saved_loopback = read_attr(f"{phy_debug}/loopback")
    saved_dds = save_dds(dds_dir)
    tone_was_enabled = dds_tone_enabled(dds_dir)
    saved_tx_gain = save_tx_gain(phy_dir)
    capture = "/tmp/smoke-test-capture.bin"
    try:
        # the loop test is digital, before the analog TX path, so muting the
        # TX outputs keeps the test tone off the air without affecting it
        for path in saved_tx_gain:
            write_attr(path, TX_MAX_ATTENUATION_DB)
        for channel, settings in DDS_TONE_CHANNELS.items():
            write_attr(f"{dds_dir}/{channel}_frequency", TONE_HZ)
            write_attr(f"{dds_dir}/{channel}_phase", settings["phase"])
            write_attr(f"{dds_dir}/{channel}_scale", settings["scale"])
            write_attr(f"{dds_dir}/{channel}_raw", 1)
        expected_hz = int(read_attr(f"{dds_dir}/out_altvoltage0_TX1_I_F1_frequency"))
        sample_rate = int(read_attr(f"{adc_dir}/in_voltage_sampling_frequency"))
        write_attr(f"{phy_debug}/loopback", 1)
        remote(f"iio_readdev -u local: -b {CAPTURE_SAMPLES} -s {CAPTURE_SAMPLES} "
               f"cf-ad9361-lpc voltage0 voltage1 > {capture}")
        raw = remote(f"cat {capture}", binary=True)
    finally:
        for channel in DDS_TONE_CHANNELS:
            write_attr(f"{dds_dir}/{channel}_scale", 0)
        write_attr(f"{phy_debug}/loopback", saved_loopback)
        for path, value in saved_dds.items():
            write_attr(path, value)
        for path, value in saved_tx_gain.items():
            write_attr(path, value)
        remote(f"rm -f {capture}")

    if len(raw) != CAPTURE_SAMPLES * 4:
        return [f"capture is {len(raw)} bytes, expected {CAPTURE_SAMPLES * 4}"], ""
    frequency, amplitude, snr_db = tone_metrics(raw, sample_rate)
    expected_amplitude = TONE_SCALE * ADC_FULL_SCALE
    problems = []
    if abs(frequency - expected_hz) > FREQUENCY_TOLERANCE_HZ:
        problems.append(f"tone at {frequency:.0f} Hz, expected {expected_hz} Hz")
    if abs(amplitude / expected_amplitude - 1) > AMPLITUDE_TOLERANCE:
        problems.append(f"amplitude {amplitude:.1f}, expected {expected_amplitude:.0f}")
    if snr_db < MIN_TONE_SNR_DB:
        problems.append(f"tone SNR {snr_db:.1f} dB, minimum {MIN_TONE_SNR_DB:.0f} dB")
    detail = (f"{frequency:.0f} Hz, amplitude {amplitude / ADC_FULL_SCALE:.3f} FS, "
              f"SNR {snr_db:.1f} dB")
    if tone_was_enabled:
        detail += "; a DDS tone was on before the run and is now muted"
    return problems, detail


def check_dfx(_devices):
    """DFX kernel check: FPGA manager, overlay ConfigFS and FPGA region present."""
    paths = ("/sys/kernel/debug/fpga/fpga0", "/sys/kernel/config/device-tree/overlays",
             "/sys/class/fpga_region/region0")
    present = remote(" ; ".join(f"[ -e {path} ] && echo {path}" for path in paths) + " ; true")
    missing = [path for path in paths if path not in present.split()]
    return [f"missing {path}" for path in missing], f"{len(paths) - len(missing)}/{len(paths)} present"


CHECKS = (
    ("probe", check_probe),
    ("prbs", check_prbs),
    ("loopback", check_loopback),
    ("dfx", check_dfx),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                        help="keep retrying SSH for up to SECONDS, e.g. right after power-on")
    parser.add_argument("--log", metavar="FILE",
                        help="append a JSON line with the results to FILE")
    args = parser.parse_args()

    try:
        wait_for_board(args.wait)
        kernel = remote("uname -rv").strip()
        uptime_s = float(remote("cat /proc/uptime").split()[0])
        devices = iio_devices()
    except BoardUnreachable as error:
        print(f"smoke-test: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2

    print(f"smoke-test: {HOST}, kernel {kernel}, up {uptime_s:.0f} s")
    results = {}
    for name, check in CHECKS:
        try:
            problems, detail = check(devices)
        except BoardUnreachable as error:
            problems, detail = [f"board stopped answering: {error}"], ""
        except (subprocess.CalledProcessError, KeyError, ValueError) as error:
            problems, detail = [f"{type(error).__name__}: {error}"], ""
        results[name] = "pass" if not problems else "fail"
        print(f"  {results[name].upper():4}  {name:9} {detail}")
        for problem in problems:
            print(f"        {problem}")

    passed = all(result == "pass" for result in results.values())
    print(f"smoke-test: {'PASS' if passed else 'FAIL'}")
    if args.log:
        record = {
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "host": HOST,
            "kernel": kernel,
            "uptime_s": round(uptime_s),
            "results": results,
            "pass": passed,
        }
        with open(args.log, "a") as log:
            log.write(json.dumps(record) + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
