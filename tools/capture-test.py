#!/usr/bin/env python3
"""On-board measurement of the raw IQ capture path, stage by stage.

Copies the capture probe to the board and runs it at each sample rate in
three stages: the DMA alone, a copy of every block into a RAM ring, and
that ring sent over TCP to this host.  With the counting pattern looped
back inside the ADI core every sample is checked: on the board at block
boundaries, and here for every byte received.  A soak then keeps capture,
copy and send going for minutes, the sender skipping ahead when it falls
behind, with the board checking every block boundary.  With real radio input the
probe's timing shows whether a block could have been lost.  Then captures
at full rate through decoder switches, and records the FM band at 98 MHz
to check that what arrives is the radio's signal.
TX stays powered down and fully attenuated throughout; the probe refuses
the pattern otherwise.  Ends with the radio settings, the loopback select
and null-v1 as they were.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import datetime
import importlib.util
import json
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
REMOTE_PROBE = "/tmp/capture-probe"
RATES = [2083333, 4000000, 7680000, 15360000, 23040000, 30720000, 61440000]
# the supported range ends here; above it the rates are measured, not required
REQUIRED_MAX_RATE = 30720000
BYTES_PER_SAMPLE = 4
# the probe's count: I in the low 12 bits, Q in the next 12, modulo this period
PATTERN_PERIOD = 1048574
SAMPLE_MASK = 0xFFF
# the measured rate against the radio's setting: the board's clocks differ by some ppm, and a backlog of up
# to the whole block queue can be left at either end of a run
RATE_TOLERANCE = 0.0005
PORT = 18090
RECEIVE_CHUNK = 4 << 20
SWITCHES = 100
SWITCH_RATE = 30720000
SOAK_SECONDS = 60
SOAK_RATES = [30720000]
FM_CENTER_HZ = 98000000
FM_RATE = 7680000
FM_BANDWIDTH_HZ = 7000000
FM_SECONDS = 2.0
FM_SEGMENT = 8192
# offsets from the center of the two stations the test was set up with, 99.9 and 95.1 MHz
FM_STRONG_OFFSET_HZ = 1900000
FM_WEAK_OFFSET_HZ = -2900000
FM_CHANNEL_HZ = 200000
# against the quietest tenth of the channels: the band is busy, so the median channel holds stations too
FM_MIN_ABOVE_QUIET_DB = 5.0
SAVE_DIR = REPO / "build" / "capture"
# probe options every run gets, from --probe-args: by default the capture loop runs real-time, without
# which network load starves it for a whole block queue
DEFAULT_PROBE_ARGS = "--realtime"
probe_options = []


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = load("smoke-test")
service = load("svc-contract-test")


def probe_command(stage, seconds, pattern, bind=None):
    command = [REMOTE_PROBE, "--stage", stage, "--seconds", str(seconds)] + probe_options
    if pattern:
        command.append("--pattern")
    if bind:
        command += ["--bind", bind, "--port", str(PORT)]
    return " ".join(shlex.quote(part) for part in command)


def run_probe(stage, seconds, pattern):
    """Run the probe to the end on the board; returns its JSON result, or a dict with an error."""
    try:
        output = smoke.remote(probe_command(stage, seconds, pattern))
    except subprocess.CalledProcessError as error:
        return {"error": (error.stderr or b"").decode(errors="replace").strip() or f"exit {error.returncode}"}
    return json.loads(output.strip().splitlines()[-1])


class Receiver(threading.Thread):
    """Reads the send stage's stream: counts it, checks the pattern in every sample, saves it if asked."""

    def __init__(self, address, pattern, save_path=None):
        super().__init__(daemon=True)
        self.address, self.pattern, self.save_path = address, pattern, save_path
        self.bytes = self.errors = 0
        self.first_error = None
        self.seconds = 0.0
        self.problem = None

    def check(self, data):
        values = np.frombuffer(data, dtype="<i2").astype(np.int32)
        count = ((values[1::2] & SAMPLE_MASK) << 12) | (values[0::2] & SAMPLE_MASK)
        if self.expected is not None and count[0] != self.expected:
            self.note_error(self.samples, int(count[0]), self.expected)
        steps = np.nonzero((np.diff(count) - 1) % PATTERN_PERIOD)[0]
        if len(steps):
            self.note_error(self.samples + int(steps[0]) + 1, int(count[steps[0] + 1]),
                            int((count[steps[0]] + 1) % PATTERN_PERIOD), len(steps) - 1)
        self.expected = int((count[-1] + 1) % PATTERN_PERIOD)
        self.samples += len(count)

    def note_error(self, sample, got, expected, more=0):
        self.errors += 1 + more
        if self.first_error is None:
            self.first_error = f"sample {sample}: count {got}, expected {expected}"

    def run(self):
        self.expected, self.samples = None, 0
        try:
            connection = socket.create_connection((self.address, PORT), timeout=30)
        except OSError as error:
            self.problem = f"cannot connect to the probe: {error}"
            return
        carry = b""
        began = time.monotonic()
        saved = open(self.save_path, "wb") if self.save_path else None
        try:
            with connection:
                connection.settimeout(60)
                while True:
                    chunk = connection.recv(RECEIVE_CHUNK)
                    if not chunk:
                        break
                    self.bytes += len(chunk)
                    if saved:
                        saved.write(chunk)
                    if self.pattern:
                        data = carry + chunk
                        whole = len(data) - len(data) % BYTES_PER_SAMPLE
                        if whole:
                            self.check(data[:whole])
                        carry = data[whole:]
        except OSError as error:
            self.problem = f"receive failed: {error}"
        finally:
            if saved:
                saved.close()
        self.seconds = time.monotonic() - began


def run_send(address, seconds, pattern, save_path=None, stage="send"):
    """Run the send or soak stage with this host receiving; returns (probe result, receiver)."""
    process = subprocess.Popen(list(smoke.SSH) + [probe_command(stage, seconds, pattern, bind=address)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # the probe maps and clears its ring before it listens
    while True:
        line = process.stderr.readline().decode(errors="replace")
        if not line or "listening" in line:
            break
    receiver = Receiver(address, pattern, save_path)
    receiver.start()
    output, error = process.communicate(timeout=seconds + 300)
    receiver.join(timeout=120)
    if process.returncode != 0:
        return {"error": error.decode(errors="replace").strip() or f"exit {process.returncode}"}, receiver
    return json.loads(output.decode().strip().splitlines()[-1]), receiver


def rate_problems(result, rate):
    """The measured rate against the setting, for real input, where it is the only sign of a lasting loss"""
    if "error" in result:
        return [result["error"]]
    problems = []
    tolerance = RATE_TOLERANCE + 2 * result["queue_ms"] / 1e3 / max(result["seconds"], 1e-3)
    if not result["pattern"] and abs(result["measured_sps"] / rate - 1) > tolerance:
        problems.append(f"measured {result['measured_sps']:.0f} samples per second against {rate}, "
                        f"more than {100 * tolerance:.2f} % off")
    return problems


def describe(result):
    if "error" in result:
        return result["error"]
    text = (f"{result['measured_sps'] / 1e6:.3f} MSPS, {result['mb_per_s']:.1f} MB/s, longest hold "
            f"{result['max_hold_ms']:.1f} of {result['queue_ms']:.0f} ms, probe CPU {result['probe_cpu_percent']:.0f} %, "
            f"board CPU {result['board_cpu_percent']:.0f} %")
    if result["pattern"]:
        text += f", {result['pattern_errors']} pattern errors"
    return text


def stage_problems(result, rate, pattern):
    """Losses in a dma or copy run: the count with the pattern, the probe's timing and the rate without it."""
    problems = rate_problems(result, rate)
    if "error" in result:
        return problems
    if pattern and result["pattern_errors"]:
        problems.append(f"{result['pattern_errors']} pattern errors, the first in block {result['first_error_block']} at "
                        f"sample {result['first_error_offset']}: count {result['first_error_got']}, expected "
                        f"{result['first_error_expected']}")
    if pattern and result["tx_underflow"]:
        problems.append("the TX pattern underflowed, so pattern errors may come from the source, not the capture")
    if result["max_hold_ms"] > result["queue_ms"]:
        problems.append(f"a block was held {result['max_hold_ms']:.1f} ms, longer than the {result['queue_ms']:.0f} ms "
                        f"the queued blocks last")
    return problems


def send_problems(result, receiver, rate, pattern):
    problems = list(stage_problems(result, rate, pattern))
    if "error" in result:
        return problems
    if receiver.problem:
        problems.append(receiver.problem)
    if receiver.bytes != result["sent_bytes"] or result["sent_bytes"] != result["samples"] * BYTES_PER_SAMPLE:
        problems.append(f"{receiver.bytes} bytes received, {result['sent_bytes']} sent, "
                        f"{result['samples'] * BYTES_PER_SAMPLE} captured")
    if pattern and receiver.errors:
        problems.append(f"{receiver.errors} pattern errors in the received stream, first at {receiver.first_error}")
    if result["send_failed"]:
        problems.append("the probe's send failed")
    return problems


def soak_problems(result, receiver, rate):
    """Losses in a soak: the board's boundary check alone, since the sender skips data by design"""
    problems = list(stage_problems(result, rate, True))
    if "error" in result:
        return problems
    if receiver.problem:
        problems.append(receiver.problem)
    if result["send_failed"]:
        problems.append("the probe's send failed")
    return problems


def describe_soak(result, receiver):
    if "error" in result:
        return result["error"]
    return (f"{result['seconds']:.0f} s, {result['mb_per_s']:.1f} MB/s in, sent {result['send_mb_per_s']:.1f} MB/s "
            f"({receiver.bytes / 1e6:.0f} MB received), skipped {result['skipped_bytes'] / 1e6:.0f} MB, longest hold "
            f"{result['max_hold_ms']:.1f} of {result['queue_ms']:.0f} ms, probe CPU {result['probe_cpu_percent']:.0f} %, "
            f"board CPU {result['board_cpu_percent']:.0f} %, {result['pattern_errors']} pattern errors")


def describe_send(result, receiver):
    if "error" in result:
        return result["error"]
    text = (f"{result['mb_per_s']:.1f} MB/s in, sent {result['send_mb_per_s']:.1f} MB/s, "
            f"{result['sent_bytes'] / 1e6:.0f} MB, ring peak {result['ring_peak_mib']:.0f} MiB")
    text += (f", full after {result['full_after_s']:.1f} s" if result["ended_early"]
             else f", kept up for {result['seconds']:.0f} s")
    if receiver.bytes and receiver.seconds:
        text += f", received {receiver.bytes / receiver.seconds / 1e6:.1f} MB/s"
    if result["pattern"]:
        text += f", {receiver.errors} errors in every sample checked here"
    return text


def write_sigmf(data_path, radio, began):
    """Metadata beside a raw capture, so tools that read SigMF open it"""
    meta = {
        "global": {
            "core:datatype": "ci16_le",
            "core:sample_rate": radio["sample_rate_sps"],
            "core:version": "1.0.0",
            "core:hw": "PlutoSky AD9363, RX1; 12-bit samples sign-extended to 16 bits",
            "core:description": "capture-test FM band recording",
        },
        "captures": [{"core:sample_start": 0, "core:frequency": radio["center_frequency_hz"],
                      "core:datetime": began.strftime("%Y-%m-%dT%H:%M:%SZ")}],
        "annotations": [],
    }
    data_path.with_suffix(".sigmf-meta").write_text(json.dumps(meta, indent=2) + "\n")


def fm_problems(data_path, rate):
    """The strongest 200 kHz channel must be 99.9 MHz, above the center, and 95.1 MHz must stand clear of the quiet ones"""
    raw = np.fromfile(data_path, dtype="<i2")
    samples = (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)
    segments = len(samples) // FM_SEGMENT
    if segments < 10:
        return [f"only {len(samples)} samples saved"], ""
    window = np.hanning(FM_SEGMENT).astype(np.float32)
    power = np.zeros(FM_SEGMENT)
    for k in range(segments):
        power += np.abs(np.fft.fft(samples[k * FM_SEGMENT:(k + 1) * FM_SEGMENT] * window)) ** 2
    power = np.fft.fftshift(power)
    frequencies = (np.arange(FM_SEGMENT) - FM_SEGMENT // 2) * rate / FM_SEGMENT
    # broadcast channels sit at odd multiples of 100 kHz, so from a center on a whole MHz they are this grid
    offsets = np.arange(-3500000, 3500001, FM_CHANNEL_HZ)
    channels = {int(offset): float(power[np.abs(frequencies - offset) <= FM_CHANNEL_HZ / 2].sum()) for offset in offsets}
    quiet = float(np.percentile(list(channels.values()), 10))
    level = {offset: 10 * np.log10(value / quiet) for offset, value in channels.items()}
    strongest = max(level, key=level.get)
    detail = (f"strongest channel {(FM_CENTER_HZ + strongest) / 1e6:.1f} MHz, {level[strongest]:.1f} dB over the quietest "
              f"tenth; "
              f"{(FM_CENTER_HZ + FM_WEAK_OFFSET_HZ) / 1e6:.1f} MHz {level[FM_WEAK_OFFSET_HZ]:.1f} dB; mirror of "
              f"{(FM_CENTER_HZ + FM_STRONG_OFFSET_HZ) / 1e6:.1f} MHz at {(FM_CENTER_HZ - FM_STRONG_OFFSET_HZ) / 1e6:.1f} MHz "
              f"{level[-FM_STRONG_OFFSET_HZ]:.1f} dB")
    problems = []
    if strongest != FM_STRONG_OFFSET_HZ:
        problems.append(f"the strongest channel is {(FM_CENTER_HZ + strongest) / 1e6:.1f} MHz, "
                        f"not {(FM_CENTER_HZ + FM_STRONG_OFFSET_HZ) / 1e6:.1f} MHz")
    if level[FM_WEAK_OFFSET_HZ] < FM_MIN_ABOVE_QUIET_DB:
        problems.append(f"{(FM_CENTER_HZ + FM_WEAK_OFFSET_HZ) / 1e6:.1f} MHz is only {level[FM_WEAK_OFFSET_HZ]:.1f} dB "
                        f"over the quietest tenth of the channels")
    return problems, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    parser.add_argument("--probe", required=True, type=Path, help="the capture probe built for the board")
    parser.add_argument("--seconds", type=float, default=20.0, help="length of each dma and copy run")
    parser.add_argument("--rates", type=int, nargs="+", default=RATES, help="sample rates to measure")
    parser.add_argument("--skip", nargs="+", default=[], choices=["sweep", "pattern", "real", "send", "switch", "fm"],
                        help="parts to leave out")
    parser.add_argument("--stages", nargs="+", default=["dma", "copy", "send"], choices=["dma", "copy", "send"],
                        help="stages of the sweep")
    parser.add_argument("--switches", type=int, default=SWITCHES, help="decoder switches during the switch test")
    parser.add_argument("--soak", type=float, default=SOAK_SECONDS, help="length of each soak run, 0 for none")
    parser.add_argument("--soak-rates", type=int, nargs="+", default=SOAK_RATES, help="sample rates to soak")
    parser.add_argument("--probe-args", default=DEFAULT_PROBE_ARGS,
                        help="options for every probe run, replacing the default real-time capture loop")
    args = parser.parse_args()
    probe_options.extend(shlex.split(args.probe_args))
    base = args.url.rstrip("/")
    address = urlparse(base).hostname
    results = []

    def record(name, problems, detail="", required=True):
        if required:
            results.append(not problems)
        label = ("FAIL" if problems else "PASS") if required else "note"
        print(f"  {label}  {name:22} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        subprocess.run(list(smoke.SSH) + [f"cat > {REMOTE_PROBE} && chmod +x {REMOTE_PROBE}"], stdin=args.probe.open("rb"),
                       check=True, timeout=60)
        start = service.get_status(base)
        radio = start["radio"]
        saved_select = [smoke.remote(f"iio_reg cf-ad9361-lpc {0x80000418 + 0x40 * channel:#x}").strip()
                        for channel in range(2)]
        print(f"capture-test: {smoke.HOST}, service {start['service']['build_id']}, static "
              f"{start['firmware'].get('static_commit', '')[:8]}, rates {', '.join(f'{r / 1e6:g}' for r in args.rates)} MSPS",
              flush=True)
        try:
            for rate in [] if "sweep" in args.skip else args.rates:
                required = rate <= REQUIRED_MAX_RATE
                status, reply = service.put_radio(base, {"sample_rate_sps": rate})
                if status != 200:
                    record(f"{rate / 1e6:g} MSPS", [f"radio request answered {status} {reply}"], required=required)
                    continue
                time.sleep(0.5)
                rate = service.get_status(base)["radio"]["sample_rate_sps"]
                for pattern in (True, False):
                    if ("pattern" if pattern else "real") in args.skip:
                        continue
                    kind = "pattern" if pattern else "real"
                    for stage in [stage for stage in ("dma", "copy") if stage in args.stages]:
                        result = run_probe(stage, args.seconds, pattern)
                        record(f"{rate / 1e6:g} {kind} {stage}", stage_problems(result, rate, pattern), describe(result),
                               required)
                    if pattern and "send" not in args.skip and "send" in args.stages:
                        result, receiver = run_send(address, args.seconds, True)
                        record(f"{rate / 1e6:g} {kind} send", send_problems(result, receiver, rate, True),
                               describe_send(result, receiver), required)

            for rate in args.soak_rates if args.soak > 0 and "pattern" not in args.skip else []:
                service.put_radio(base, {"sample_rate_sps": rate})
                time.sleep(0.5)
                result, receiver = run_send(address, args.soak, True, stage="soak")
                record(f"{rate / 1e6:g} soak", soak_problems(result, receiver, rate), describe_soak(result, receiver),
                       rate <= REQUIRED_MAX_RATE)

            if "switch" not in args.skip and "pattern" not in args.skip:
                service.put_radio(base, {"sample_rate_sps": SWITCH_RATE})
                time.sleep(0.5)
                process = subprocess.Popen(list(smoke.SSH) + [probe_command("copy", 3600, True)],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                time.sleep(3)
                problems, done = [], 0
                began = time.monotonic()
                for number in range(args.switches):
                    profile = "spectrum-v1" if number % 2 == 0 else "null-v1"
                    status, reply = service.post_mode(base, {"profile": profile})
                    body = service.wait_settled(base)
                    if status != 202 or body.get("dfx", {}).get("state") != "ACTIVE":
                        problems.append(f"switch {number + 1} to {profile}: {status}, {body.get('dfx')}")
                        break
                    done += 1
                took = time.monotonic() - began
                time.sleep(1)
                smoke.remote(f"killall -INT {Path(REMOTE_PROBE).name}")
                output, error = process.communicate(timeout=60)
                result = (json.loads(output.decode().strip().splitlines()[-1]) if process.returncode == 0
                          else {"error": error.decode(errors="replace").strip()})
                problems += stage_problems(result, SWITCH_RATE, True)
                record("switches", problems, f"{done} of {args.switches} in {took:.0f} s, copy stage at "
                       f"{SWITCH_RATE / 1e6:g} MSPS: " + describe(result))

            if "fm" not in args.skip:
                status, reply = service.put_radio(base, {"center_frequency_hz": FM_CENTER_HZ, "sample_rate_sps": FM_RATE,
                                                         "rf_bandwidth_hz": FM_BANDWIDTH_HZ, "gain_mode": "slow_attack"})
                if status != 200:
                    record("fm band", [f"radio request answered {status} {reply}"])
                else:
                    time.sleep(2)
                    fm_radio = service.get_status(base)["radio"]
                    SAVE_DIR.mkdir(parents=True, exist_ok=True)
                    data_path = SAVE_DIR / f"fm-{FM_CENTER_HZ / 1e6:g}MHz-{FM_RATE / 1e6:g}Msps.sigmf-data"
                    began = datetime.datetime.now(datetime.timezone.utc)
                    result, receiver = run_send(address, FM_SECONDS, False, data_path)
                    problems = send_problems(result, receiver, fm_radio["sample_rate_sps"], False)
                    detail = describe_send(result, receiver)
                    if not problems:
                        write_sigmf(data_path, fm_radio, began)
                        found, detail = fm_problems(data_path, fm_radio["sample_rate_sps"])
                        problems += found
                        detail += f"; saved {data_path.relative_to(REPO)}"
                    record("fm band", problems, detail)
        finally:
            for channel, value in enumerate(saved_select):
                smoke.remote(f"iio_reg cf-ad9361-lpc {0x80000418 + 0x40 * channel:#x} {value}")
            restore = {key: radio[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode")}
            if radio["gain_mode"] == "manual":
                restore["gain_db"] = radio["gain_db"]
            service.put_radio(base, restore)
            if (service.get_status(base).get("module") or {}).get("profile") != "null-v1":
                service.post_mode(base, {"profile": "null-v1"})
                service.wait_settled(base)
        end = service.get_status(base)
        record("restore", [] if end["radio"]["sample_rate_sps"] == radio["sample_rate_sps"]
               and end["radio"]["center_frequency_hz"] == radio["center_frequency_hz"]
               and (end.get("module") or {}).get("profile") == "null-v1" and end["dfx"]["state"] == "ACTIVE"
               else [f"radio {end['radio']}, module {end.get('module')}"], "radio, loopback select and null-v1 as before")
    except smoke.BoardUnreachable as error:
        print(f"capture-test: board not reachable: {error}", file=sys.stderr)
        return 2
    print(f"capture-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
