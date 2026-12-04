#!/usr/bin/env python3
"""Board test of the recorder in the device service, recording the loopback count.

The capture probe's pattern stage loops a counting pattern from the TX DMA back into RX1 inside the ADI
core while the service records, and every sample downloaded is checked here against the count.
Checks: a recording at each sample rate to 61.44 MSPS, ending at its sample limit or with a full ring,
with no sample lost or out of order; decoder switches during a recording at 4 MSPS, which the link
keeps up with, and at 30.72 MSPS until its ring fills; the ring's setup time over many tries, with the
memory pool idle and with it lent out; and the board's CPU and memory while recording.
With --long it makes one long recording instead (PRF-03): at the first of --rates for --seconds, which
must end at its limit with every sample in order, and reports its progress once a minute.
With --gap it checks a real gap instead, on the forced-gap build of the service, which lets a recording
run until its ring runs out: the file must end at the gap, and the jump in the count across the gap
must match the length the capture counters report.
TX stays powered down and fully attenuated; the probe refuses the pattern otherwise.  Ends with the
radio, the loopback select and null-v1 as they were.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import datetime
import http.client
import importlib.util
import json
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

TOOLS = Path(__file__).resolve().parent
REMOTE_PROBE = "/tmp/capture-probe"
SERVICE_LOG = "/var/log/plutosky-service.log"
RATES = [2083333, 4000000, 7680000, 15360000, 23040000, 30720000, 61440000]
# from here up the link cannot keep up for long, so a recording of RECORD_SECONDS fills its ring
RING_FILLS_RATE = 30720000
RECORD_SECONDS = 10.0
BYTES_PER_SAMPLE = 4
# the probe's count: I in the low 12 bits, Q in the next 12, modulo this period
PATTERN_PERIOD = 1048574
SAMPLE_MASK = 0xFFF
READ_CHUNK = 4 << 20
DOWNLOAD_TIMEOUT = 60
DONE_TIMEOUT = 120
# the probe's pattern stage stops itself after this long; a long recording asks for its own length and a margin
PATTERN_SECONDS = 3600
PATTERN_MARGIN_SECONDS = 300
LONG_PROGRESS_SECONDS = 60
POLL_SECONDS = 0.2
SLOW_SWITCH_RATE = 4000000
SLOW_SWITCHES = 100
FULL_SWITCH_RATE = 30720000
FULL_SWITCHES_MAX = 1000
GAP_RATE = 30720000
SETUP_TRIES = 10
# file data in tmpfs, which the kernel may place in the DMA pool until the pool is needed
LEND_MB = 250
LEND_FILE = "/tmp/recorder-test-lend"
# the ring setup time the user accepted for a recording's start (L4)
SETUP_ACCEPTED_MS = 3000
# board memory kept free while recording, from the requirements' limits
MEMORY_FREE_MIN_KB = 128 * 1024
SAMPLE_SECONDS = 0.5
# clock ticks in /proc/PID/stat
USER_HZ = 100
# reads the service's CPU, the board's CPU and memory twice a second; builtins only, so it adds little
SAMPLER_SCRIPT = r"""
set -- $(pidof plutosky-service)
pid=$1
[ -n "$pid" ] || { echo "no plutosky-service running" >&2; exit 1; }
while :; do
    read up rest < /proc/uptime
    read name user nice system idle iowait irq softirq steal rest < /proc/stat
    read -r stat < /proc/$pid/stat
    rss=0; cma=0; available=0
    while read key value unit; do case $key in VmRSS:) rss=$value;; esac; done < /proc/$pid/status
    while read key value unit; do
        case $key in CmaFree:) cma=$value;; MemAvailable:) available=$value;; esac
    done < /proc/meminfo
    set -- $stat
    echo "$up $user $nice $system $idle $iowait $irq $softirq $steal ${14} ${15} $rss $cma $available"
    sleep 0.5
done
"""


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = load("smoke-test")
service = load("svc-contract-test")


class PatternFailed(Exception):
    pass


class PatternCheck:
    """Checks a stream of ci16_le samples against the loopback count, wherever the count starts."""

    def __init__(self):
        self.carry = b""
        self.samples = self.errors = 0
        self.first = self.last = None
        self.first_error = None

    def note(self, sample, got, expected, more=0):
        self.errors += 1 + more
        if self.first_error is None:
            self.first_error = f"sample {sample}: count {got}, expected {expected}"

    def feed(self, data):
        if self.carry:
            data = self.carry + data
        whole = len(data) - len(data) % BYTES_PER_SAMPLE
        self.carry = data[whole:]
        if not whole:
            return
        values = np.frombuffer(data, dtype="<i2", count=whole // 2).astype(np.int32)
        count = ((values[1::2] & SAMPLE_MASK) << 12) | (values[0::2] & SAMPLE_MASK)
        if self.first is None:
            self.first = int(count[0])
            if self.first >= PATTERN_PERIOD:
                self.note(0, self.first, f"below {PATTERN_PERIOD}")
        elif count[0] != (self.last + 1) % PATTERN_PERIOD:
            self.note(self.samples, int(count[0]), (self.last + 1) % PATTERN_PERIOD)
        steps = np.nonzero((np.diff(count) - 1) % PATTERN_PERIOD)[0]
        if len(steps):
            self.note(self.samples + int(steps[0]) + 1, int(count[steps[0] + 1]),
                      int((count[steps[0]] + 1) % PATTERN_PERIOD), len(steps) - 1)
        self.last = int(count[-1])
        self.samples += len(count)


class Download(threading.Thread):
    """Reads a capture's data download to its end, checking every sample against the count."""

    def __init__(self, base, capture_id):
        super().__init__(daemon=True)
        self.url = f"{base}/api/v1/captures/{capture_id}/data"
        self.check = PatternCheck()
        self.status = None
        self.complete = False
        self.problem = None
        self.bytes = 0
        self.started = self.ended = None

    def run(self):
        try:
            reply = urllib.request.urlopen(self.url, timeout=DOWNLOAD_TIMEOUT)
        except urllib.error.HTTPError as error:
            self.status, self.problem = error.code, error.read().decode(errors="replace")
            return
        except OSError as error:
            self.problem = f"cannot start the download: {error}"
            return
        self.status = reply.status
        self.started = time.monotonic()
        try:
            with reply:
                while True:
                    chunk = reply.read(READ_CHUNK)
                    if not chunk:
                        self.complete = True
                        break
                    self.bytes += len(chunk)
                    self.check.feed(chunk)
        except (OSError, http.client.HTTPException) as error:
            self.problem = f"the download broke off: {error!r}"
        self.ended = time.monotonic()

    def mb_per_s(self):
        if not self.started or not self.ended or self.ended <= self.started:
            return 0.0
        return self.bytes / (self.ended - self.started) / 1e6


class BoardSampler:
    """The board's CPU and memory, and the service's, sampled twice a second while open."""

    def __enter__(self):
        self.samples = []
        self.process = subprocess.Popen(list(smoke.SSH) + [SAMPLER_SCRIPT], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        return self

    def read(self):
        for line in self.process.stdout:
            fields = line.split()
            if len(fields) == 14:
                self.samples.append((time.monotonic(), [float(fields[0])] + [int(field) for field in fields[1:]]))

    def __exit__(self, *exception):
        self.process.terminate()
        self.process.wait(timeout=10)
        return False

    def window(self, began, ended):
        """CPU and memory between two host times; None with fewer than two samples inside."""
        inside = [fields for when, fields in list(self.samples) if began <= when <= ended]
        if len(inside) < 2:
            return None
        first, last = inside[0], inside[-1]

        def busy(fields):
            return sum(fields[1:4]) + sum(fields[6:9])

        def total(fields):
            return busy(fields) + fields[4] + fields[5]

        span = last[0] - first[0]
        return {
            "board_cpu": 100.0 * (busy(last) - busy(first)) / max(total(last) - total(first), 1),
            "service_cpu": 100.0 * (last[9] + last[10] - first[9] - first[10]) / USER_HZ / span if span > 0 else 0.0,
            "rss_kb": max(fields[11] for fields in inside),
            "cma_free_kb": min(fields[12] for fields in inside),
            "available_kb": min(fields[13] for fields in inside),
        }


class PatternSource:
    """The probe's pattern stage on the board: the loopback count runs from enter to exit."""

    def __init__(self, seconds=PATTERN_SECONDS):
        self.seconds = seconds

    def __enter__(self):
        self.result = {}
        self.process = subprocess.Popen(list(smoke.SSH) + [f"{REMOTE_PROBE} --stage pattern --seconds {self.seconds:.0f}"],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        said = []
        while True:
            line = self.process.stderr.readline().decode(errors="replace")
            if not line or "pattern running" in line:
                break
            said.append(line.strip())
        if not line:
            self.process.communicate(timeout=30)
            raise PatternFailed(" ".join(said) or f"the probe exited with {self.process.returncode}")
        return self

    def __exit__(self, *exception):
        smoke.remote(f"killall -INT {Path(REMOTE_PROBE).name} 2>/dev/null || true")
        output, error = self.process.communicate(timeout=60)
        try:
            self.result = json.loads(output.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            self.result = {"error": error.decode(errors="replace").strip() or f"exit {self.process.returncode}"}
        return False

    def problems(self):
        if "error" in self.result:
            return [f"pattern stage: {self.result['error']}"]
        return ["the TX DMA ran dry: the count itself has a gap"] if self.result.get("tx_underflow") else []


class Recording:
    """One recording: POSTed, downloaded with every sample checked, and its state followed to the end."""

    def __init__(self, base, max_samples, seconds=0.0):
        self.base = base
        # a long recording is waited on for its own length beyond the usual allowance
        self.allow = seconds
        self.capture = self.meta = None
        self.recording_began = self.recording_ended = None
        status, reply = service.post_capture(base, {"client_time": utc_now(), "max_samples": max_samples,
                                                    "description": "recorder-test"})
        if status != 201:
            raise RuntimeError(f"POST /api/v1/captures answered {status}: {reply}")
        self.capture_id = reply["capture_id"]
        self.ring_setup_ms = reply["ring_setup_ms"]
        self.download = Download(base, self.capture_id)
        self.watcher = threading.Thread(target=self.watch, daemon=True)
        self.download.start()
        self.watcher.start()

    def watch(self):
        """Note when the capture starts and stops recording, and keep its final object."""
        deadline = time.monotonic() + DONE_TIMEOUT + 600 + self.allow
        while time.monotonic() < deadline:
            capture = service.get_capture(self.base, self.capture_id)
            state = (capture or {}).get("state")
            now = time.monotonic()
            if state == "recording" and self.recording_began is None:
                self.recording_began = now
            if state in ("draining", "done") and self.recording_ended is None:
                self.recording_ended = now
            if state == "done":
                self.capture = capture
                return
            time.sleep(POLL_SECONDS)

    def wait_recording(self, timeout=15):
        deadline = time.monotonic() + timeout
        while self.recording_began is None and self.recording_ended is None and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.recording_began is not None and self.recording_ended is None

    def recording(self):
        return self.recording_ended is None

    def stop(self):
        return service.request(self.base, "DELETE", f"/api/v1/captures/{self.capture_id}")[0]

    def finish(self):
        self.download.join(timeout=DONE_TIMEOUT + 600 + self.allow)
        self.watcher.join(timeout=DONE_TIMEOUT)
        status, _, payload = service.request(self.base, "GET", f"/api/v1/captures/{self.capture_id}/meta")
        self.meta = service.parse(payload) if status == 200 else None
        return self

    def problems(self, rate, reasons):
        """What is wrong with the recording, its download and its metadata, as a list of text."""
        download, capture, problems = self.download, self.capture, []
        if download.status != 200:
            problems.append(f"download answered {download.status}: {download.problem}")
        elif not download.complete:
            problems.append(download.problem or "the download did not end with its last chunk")
        if download.check.errors:
            problems.append(f"{download.check.errors} breaks in the count, first at {download.check.first_error}")
        if not capture:
            return problems + ["the recording did not reach done"]
        if capture["end_reason"] not in reasons:
            problems.append(f"ended {capture['end_reason']}, expected {' or '.join(reasons)}")
        if "samples_lost" not in reasons and (capture["lost_samples"] or capture["loss_cause"]):
            problems.append(f"{capture['lost_samples']} samples lost, cause {capture['loss_cause']}")
        if capture["sample_rate_sps"] != rate:
            problems.append(f"recorded at {capture['sample_rate_sps']} SPS, the radio was at {rate}")
        if download.check.samples != capture["samples"] or download.bytes != capture["sent_bytes"]:
            problems.append(f"downloaded {download.check.samples} samples, {download.bytes} bytes; the capture says "
                            f"{capture['samples']} samples, {capture['sent_bytes']} bytes")
        meta = (self.meta or {}).get("global", {})
        if (meta.get("plutosky:samples") != capture["samples"] or meta.get("plutosky:end_reason") != capture["end_reason"]
                or meta.get("plutosky:lost_samples") != capture["lost_samples"]):
            problems.append(f"metadata samples {meta.get('plutosky:samples')}, end {meta.get('plutosky:end_reason')}, "
                            f"lost {meta.get('plutosky:lost_samples')} against the capture object")
        return problems

    def describe(self, rate):
        capture = self.capture or {}
        samples = capture.get("samples", 0)
        recorded = (self.recording_ended or 0) - (self.recording_began or 0)
        return (f"{capture.get('end_reason')}: {samples / 1e6:.1f} M samples ({samples / rate:.2f} s of signal) in "
                f"{recorded:.1f} s recording, downloaded at {self.download.mb_per_s():.1f} MB/s, "
                f"ring set up in {self.ring_setup_ms} ms")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def set_rate(base, rate):
    """Set the sample rate with no recording running; returns the rate the radio took."""
    status, reply = service.put_radio(base, {"sample_rate_sps": rate})
    if status != 200:
        raise RuntimeError(f"radio request for {rate} SPS answered {status}: {reply}")
    time.sleep(0.5)
    return service.get_status(base)["radio"]["sample_rate_sps"]


def describe_load(load):
    if not load:
        return "CPU and memory: too few samples"
    return (f"board CPU {load['board_cpu']:.0f} % of both cores, service {load['service_cpu']:.0f} % of a core, "
            f"service RSS {load['rss_kb'] / 1024:.1f} MiB, lowest MemAvailable {load['available_kb'] / 1024:.0f} MiB, "
            f"lowest CmaFree {load['cma_free_kb'] / 1024:.0f} MiB")


def switch_during(base, recording, count):
    """Switch decoders while the recording runs, at most count times; returns (switches, problems, times)."""
    done, problems, times = 0, [], []
    if not recording.wait_recording():
        return 0, ["the recording did not start"], times
    for number in range(count):
        if not recording.recording():
            break
        profile = "spectrum-v1" if number % 2 == 0 else "null-v1"
        began = time.monotonic()
        status, reply = service.post_mode(base, {"profile": profile})
        body = service.wait_settled(base)
        if (status != 202 or body.get("dfx", {}).get("state") != "ACTIVE"
                or (body.get("module") or {}).get("profile") != profile):
            problems.append(f"switch {number + 1} to {profile}: {status} {reply}, {body.get('dfx')}")
            break
        times.append(time.monotonic() - began)
        done += 1
    return done, problems, times


def switch_problems(recording, done):
    meta = (recording.meta or {}).get("global", {})
    if meta.get("plutosky:module_switches") != done:
        return [f"metadata counts {meta.get('plutosky:module_switches')} switches, {done} were made"]
    return []


def setup_times(base, tries):
    """POST and stop a recording tries times; returns (ring setup times in ms, problems)."""
    times, problems = [], []
    for number in range(tries):
        status, capture = service.post_capture(base, {"max_samples": 0})
        if status != 201:
            problems.append(f"try {number + 1}: POST answered {status}: {capture}")
            time.sleep(1)
            continue
        times.append(capture["ring_setup_ms"])
        service.request(base, "DELETE", f"/api/v1/captures/{capture['capture_id']}")
        final = service.wait_capture(base, capture["capture_id"], {"done"}, 30)
        if (final or {}).get("state") != "done":
            problems.append(f"try {number + 1}: the stopped recording did not reach done: {final}")
            break
    return times, problems


def describe_times(times):
    if not times:
        return "no ring was set up"
    over = sum(1 for value in times if value > SETUP_ACCEPTED_MS)
    return (f"{len(times)} rings, {min(times)} / {statistics.median(times):.0f} / {max(times)} ms min / median / max"
            + (f", {over} over {SETUP_ACCEPTED_MS} ms" if over else ""))


def meminfo(names):
    out = smoke.remote("cat /proc/meminfo")
    values = {line.split(":")[0]: int(line.split()[1]) for line in out.splitlines() if ":" in line}
    return ", ".join(f"{name} {values.get(name, 0) / 1024:.0f} MiB" for name in names)


def sweep(base, args, record):
    """A recording at each rate, limited to args.seconds of signal, with the board's load while it records."""
    lowest_available = None
    with BoardSampler() as sampler:
        for rate in args.rates:
            rate = set_rate(base, rate)
            reasons = ("buffer_full",) if rate >= RING_FILLS_RATE else ("limit", "buffer_full")
            with PatternSource() as pattern:
                recording = Recording(base, int(rate * args.seconds)).finish()
            load = None
            if recording.recording_began and recording.recording_ended:
                load = sampler.window(recording.recording_began, recording.recording_ended)
            if load:
                lowest_available = min(load["available_kb"], lowest_available or load["available_kb"])
            record(f"{rate / 1e6:g} MSPS", recording.problems(rate, reasons) + pattern.problems(),
                   recording.describe(rate))
            record(f"{rate / 1e6:g} MSPS load", [], describe_load(load), required=False)
    if lowest_available is not None:
        record("memory free", [] if lowest_available >= MEMORY_FREE_MIN_KB else
               [f"MemAvailable fell to {lowest_available / 1024:.0f} MiB"],
               f"lowest MemAvailable while recording {lowest_available / 1024:.0f} MiB, "
               f"at least {MEMORY_FREE_MIN_KB // 1024} MiB required")


def long_run(base, args, record):
    """One recording of args.seconds at the first rate, which the link must keep up with to its limit."""
    rate = set_rate(base, args.rates[0])
    with BoardSampler() as sampler:
        with PatternSource(args.seconds + PATTERN_MARGIN_SECONDS) as pattern:
            recording = Recording(base, int(rate * args.seconds), args.seconds)
            began = time.monotonic()
            while recording.recording() and time.monotonic() < began + args.seconds + DONE_TIMEOUT:
                time.sleep(LONG_PROGRESS_SECONDS)
                capture = service.get_capture(base, recording.capture_id) or {}
                print(f"  {(time.monotonic() - began) / 60:5.0f} min: {capture.get('samples', 0) / rate:7.0f} s of signal, "
                      f"{capture.get('sent_bytes', 0) / 1e9:6.1f} GB sent, ring {capture.get('ring_used_bytes', 0) / 1048576:4.0f} MiB, "
                      f"{capture.get('lost_samples', 0)} lost, {recording.download.check.errors} count breaks", flush=True)
            recording.finish()
    load = None
    if recording.recording_began and recording.recording_ended:
        load = sampler.window(recording.recording_began, recording.recording_ended)
    record(f"long {rate / 1e6:g} MSPS", recording.problems(rate, ("limit",)) + pattern.problems(), recording.describe(rate))
    record(f"long {rate / 1e6:g} MSPS load", [], describe_load(load), required=False)


def switches(base, args, record):
    """Decoder switches during a recording the link keeps up with, then during one that fills its ring."""
    rate = set_rate(base, SLOW_SWITCH_RATE)
    with PatternSource() as pattern:
        recording = Recording(base, 0)
        done, problems, times = switch_during(base, recording, SLOW_SWITCHES)
        recording.stop()
        recording.finish()
    problems += recording.problems(rate, ("stopped",)) + switch_problems(recording, done) + pattern.problems()
    if done != SLOW_SWITCHES:
        problems.append(f"{done} of {SLOW_SWITCHES} switches made")
    record(f"switches {rate / 1e6:g}", problems,
           f"{done} switches, median {1e3 * statistics.median(times or [0]):.0f} ms; " + recording.describe(rate))

    rate = set_rate(base, FULL_SWITCH_RATE)
    with PatternSource() as pattern:
        recording = Recording(base, 0)
        done, problems, times = switch_during(base, recording, FULL_SWITCHES_MAX)
        recording.finish()
    problems += recording.problems(rate, ("buffer_full",)) + switch_problems(recording, done) + pattern.problems()
    if done == 0:
        problems.append("no switch was made while recording")
    record(f"switches {rate / 1e6:g}", problems, f"{done} switches before the ring filled; " + recording.describe(rate))


def ring_setup(base, args, record):
    """Ring setup times with the DMA pool idle, then with tmpfs data lent into it."""
    times, problems = setup_times(base, args.setup_tries)
    record("ring setup, idle", problems, describe_times(times) + "; " + meminfo(["CmaFree"]))
    try:
        smoke.remote(f"dd if=/dev/zero of={LEND_FILE} bs=1M count={LEND_MB} 2>/dev/null")
        lent = meminfo(["CmaFree", "MemAvailable"])
        times, problems = setup_times(base, args.setup_tries)
    finally:
        smoke.remote(f"rm -f {LEND_FILE}")
    record("ring setup, pool lent", problems, f"{LEND_MB} MB in tmpfs ({lent} before): " + describe_times(times))


def gap_check(base, args, record):
    """On the forced-gap build: a recording at GAP_RATE runs until its ring runs out."""
    rate = set_rate(base, GAP_RATE)
    log_lines = int(smoke.remote(f"wc -l < {SERVICE_LOG}").strip() or 0)
    with PatternSource() as pattern:
        recording = Recording(base, 0).finish()
    problems = recording.problems(rate, ("samples_lost",)) + pattern.problems()
    capture = recording.capture or {}
    if capture.get("loss_cause") != "ring_exhausted" or not capture.get("lost_samples"):
        problems.append(f"loss cause {capture.get('loss_cause')}, {capture.get('lost_samples')} lost: expected "
                        "ring_exhausted")
    log = smoke.remote(f"tail -n +{log_lines + 1} {SERVICE_LOG}")
    found = re.search(r"capture test: gap at sample (\d+), (\d+) lost, first sample after it I (-?\d+) Q (-?\d+)", log)
    detail = recording.describe(rate)
    if not found:
        problems.append("the service logged no sample after the gap: is the forced-gap build deployed?")
    elif recording.download.check.last is not None and capture:
        gap_at, lost, i, q = (int(value) for value in found.groups())
        after = ((q & SAMPLE_MASK) << 12) | (i & SAMPLE_MASK)
        jump = (after - recording.download.check.last - 1) % PATTERN_PERIOD
        if gap_at != capture["samples"]:
            problems.append(f"the counters place the gap at sample {gap_at}, the file ends at {capture['samples']}")
        if lost != capture["lost_samples"]:
            problems.append(f"the log says {lost} lost, the capture {capture['lost_samples']}")
        if jump != lost % PATTERN_PERIOD:
            problems.append(f"the count jumps by {jump} across the gap; {lost} lost is {lost % PATTERN_PERIOD} "
                            f"modulo {PATTERN_PERIOD}")
        meta = (recording.meta or {}).get("global", {})
        if (meta.get("plutosky:lost_at_sample") != gap_at or meta.get("plutosky:dropped_no_block") != lost
                or meta.get("plutosky:dropped_block_in_progress") != 0):
            problems.append(f"metadata lost_at {meta.get('plutosky:lost_at_sample')}, no block "
                            f"{meta.get('plutosky:dropped_no_block')}, in progress "
                            f"{meta.get('plutosky:dropped_block_in_progress')}")
        detail = (f"file ends at sample {gap_at} ({gap_at / rate:.2f} s), {lost} lost ({1e3 * lost / rate:.1f} ms), "
                  f"cause {capture['loss_cause']}; the count jumps by {jump}, {lost} modulo {PATTERN_PERIOD}; "
                  f"downloaded at {recording.download.mb_per_s():.1f} MB/s")
    record(f"forced gap {rate / 1e6:g}", problems, detail)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    parser.add_argument("--probe", required=True, type=Path, help="the capture probe built for the board")
    parser.add_argument("--rates", type=int, nargs="+", default=RATES, help="sample rates to record")
    parser.add_argument("--seconds", type=float, default=RECORD_SECONDS, help="sample limit of each rate's recording")
    parser.add_argument("--skip", nargs="+", default=[], choices=["sweep", "switch", "setup"], help="parts to leave out")
    parser.add_argument("--setup-tries", type=int, default=SETUP_TRIES, help="ring setups with the pool idle, and lent")
    parser.add_argument("--gap", action="store_true", help="only the forced-gap check, on the forced-gap build")
    parser.add_argument("--long", action="store_true",
                        help="only one long recording at the first rate for --seconds, which must end at its limit")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail="", required=True):
        if required:
            results.append(not problems)
        label = ("FAIL" if problems else "PASS") if required else "note"
        print(f"  {label}  {name:22} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        start = service.get_status(base)
        if not start.get("capabilities", {}).get("captures"):
            print(f"recorder-test: the service at {urlparse(base).netloc} cannot record", file=sys.stderr)
            return 1
        subprocess.run(list(smoke.SSH) + [f"cat > {REMOTE_PROBE} && chmod +x {REMOTE_PROBE}"],
                       stdin=args.probe.open("rb"), check=True, timeout=60)
        radio = start["radio"]
        saved_select = [smoke.remote(f"iio_reg cf-ad9361-lpc {0x80000418 + 0x40 * channel:#x}").strip()
                        for channel in range(2)]
        print(f"recorder-test: {smoke.HOST}, service {start['service']['build_id']}, static "
              f"{start['firmware'].get('static_commit', '')[:8]}" + (", forced-gap check" if args.gap else ""),
              flush=True)
        try:
            parts = [("forced gap", gap_check)] if args.gap else [("long", long_run)] if args.long else [
                (name, check) for name, check in (("sweep", sweep), ("switch", switches), ("setup", ring_setup))
                if name not in args.skip]
            for name, check in parts:
                try:
                    check(base, args, record)
                except (PatternFailed, RuntimeError) as error:
                    record(name, [str(error)])
        finally:
            for channel, value in enumerate(saved_select):
                smoke.remote(f"iio_reg cf-ad9361-lpc {0x80000418 + 0x40 * channel:#x} {value}")
            restore = {key: radio[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode")}
            if args.long:
                print(f"recorder-test: {smoke.HOST}, long recording at {args.rates[0]} SPS for {args.seconds:.0f} s", flush=True)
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
        print(f"recorder-test: board not reachable: {error}", file=sys.stderr)
        return 2
    except (PatternFailed, RuntimeError) as error:
        print(f"recorder-test: {error}", file=sys.stderr)
        return 1
    print(f"recorder-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
