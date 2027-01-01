#!/usr/bin/env python3
"""On-board check that the device service comes back after a crash, and that nothing is left over.

Kills the service the board started at boot with SIGKILL while it is idle,
while fm-v1 plays and while it records at 4 and at 30.72 MSPS. Checks each
time that the boot script starts it again after the wait it is meant to keep,
that null-v1 and the static spectrum stream without errors, that the
recorder's memory is free again, that a client's download ends, and that the
kernel logs no fault; then that fm-v1 plays without a gap.
Only the service started at boot is started again: a deployed one is refused.
Ends with null-v1 loaded and the radio put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import http.client
import importlib.util
import sys
import threading
import time
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PID_FILE = "/var/run/plutosky-service.pid"
KEEPER_PID_FILE = "/var/run/plutosky-keeper.pid"
STATION_HZ = 99900000
# the boot script waits longer before the next start when the service ran for less than a minute
LONG_RUN_SECONDS = 62
WAIT_AFTER_LONG_RUN = 1
WAIT_AFTER_SHORT_RUN = 10
START_SECONDS = 5
RESTART_TIMEOUT = 40
STREAM_SECONDS = 3
MIN_FRAMES = 25
AUDIO_SECONDS = 4
MIN_AUDIO_FRAMES = 20
RECORD_RATES = (4000000, 30720000)
MEMORY_MARGIN_MIB = 8
STREAM_ERRORS = ("overruns", "dma_errors", "framing_errors", "dropped_frames")


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fm = load("fm-test")
board = load("dfx-exit-test")
service = fm.service


class Reader(threading.Thread):
    """Downloads a recording and drops it until the download ends, and notes how it ended."""

    def __init__(self, base, capture_id):
        super().__init__(daemon=True)
        self.url, self.bytes, self.end = f"{base}/api/v1/captures/{capture_id}/data", 0, None

    def run(self):
        try:
            with urllib.request.urlopen(self.url, timeout=15) as reply:
                while chunk := reply.read(1 << 20):
                    self.bytes += len(chunk)
            self.end = "ended"
        except (OSError, http.client.HTTPException) as error:
            self.end = type(error).__name__


def free_memory():
    """Return the board's available memory and free CMA memory in MiB."""
    words = board.remote("grep -E 'MemAvailable|CmaFree' /proc/meminfo").split()
    return {words[i].rstrip(":"): int(words[i + 1]) // 1024 for i in range(0, len(words), 3)}


def kill_and_wait(base):
    """SIGKILL the service and wait for the next one; returns (its status or None, seconds taken, seconds it had run)."""
    ran = service.get_status(base)["service"]["uptime_s"]
    board.remote(f"kill -9 $(cat {PID_FILE})")
    began = time.monotonic()
    while time.monotonic() < began + RESTART_TIMEOUT:
        try:
            body = service.get_status(base)
            if body["service"]["uptime_s"] < ran and body["dfx"]["state"] != "SWITCHING":
                return body, time.monotonic() - began, ran
        except (OSError, KeyError):
            pass
        time.sleep(0.1)
    return None, time.monotonic() - began, ran


def stream_problems(base):
    """Watch both streams of a service that has just started; returns (problems, detail)."""
    first = service.get_status(base)
    time.sleep(STREAM_SECONDS)
    second = service.get_status(base)
    problems, made = [], []
    for name, a, b in (("null-v1", first, second), ("spectrum", first["spectrum"], second["spectrum"])):
        frames = b["counters"]["output_frames"] - a["counters"]["output_frames"]
        errors = {key: b["counters"][key] for key in STREAM_ERRORS if b["counters"].get(key)}
        made.append(f"{name} {frames}")
        if frames < MIN_FRAMES or errors:
            problems.append(f"{name}: {frames} frames in {STREAM_SECONDS} s, errors {errors}")
    if second["spectrum"]["state"] != "RUNNING":
        problems.append(f"the spectrum is {second['spectrum']['state']}: {second['spectrum']['error']}")
    return problems, f"frames in {STREAM_SECONDS} s: {', '.join(made)}"


def check_crash(record, base, name, memory):
    """Kill the service and check the one that follows; returns whether there is one."""
    old = board.remote(f"cat {PID_FILE}").strip()
    marker = board.mark_kernel_log()
    body, took, ran = kill_and_wait(base)
    if body is None:
        record(name, [f"no service answered within {RESTART_TIMEOUT} s"])
        return False
    problems = []
    wait = WAIT_AFTER_SHORT_RUN if ran < LONG_RUN_SECONDS - 2 else WAIT_AFTER_LONG_RUN
    if not wait <= took < wait + START_SECONDS:
        problems.append(f"expected a wait of {wait} s and a start within {START_SECONDS} s")
    now = board.remote(f"cat {PID_FILE}; pidof plutosky-service").split()
    if len(now) != 2 or now[0] != now[1] or now[0] == old:
        problems.append(f"process {old} was killed, now the PID file and the running processes are {now}")
    if body["dfx"]["state"] != "ACTIVE" or body["module"]["profile"] != "null-v1" or body["dfx"]["last_error"]:
        problems.append(f"the default module is not running cleanly: {body['dfx']}")
    if body.get("capture"):
        problems.append(f"a recording is left over: {body['capture']}")
    record(name, problems, f"ran {ran} s, answers again after {took:.1f} s")

    problems, detail = stream_problems(base)
    after = free_memory()
    if any(after[key] < memory[key] - MEMORY_MARGIN_MIB for key in memory):
        problems.append(f"memory not free again: {memory} MiB before, {after} MiB now")
    new_lines, faults = board.kernel_log_since(marker)
    problems += faults[:6] if new_lines is not None else ["the kernel log wrapped and could not be checked"]
    record("  afterwards", problems, detail)
    return True


def check_audio(record, base):
    """Load fm-v1 and check that it plays without a gap; leaves it playing."""
    body, problem = fm.switch(base, {"station_hz": STATION_HZ, "frame_samples": fm.FRAME_SAMPLES})
    if body is None:
        record("  fm-v1", [problem])
        return
    frames, problems = fm.collect_frames(base, seconds=AUDIO_SECONDS)
    runs = len(fm.runs_of_frames(frames))
    if runs != 1 or len(frames) < MIN_AUDIO_FRAMES:
        problems.append(f"{len(frames)} audio frames in {runs} runs")
    record("  fm-v1", problems, f"{len(frames)} audio frames in {AUDIO_SECONDS} s, no gap")


def check_recording(record, base, rate, memory):
    """Kill the service in the middle of a recording; returns whether it came back."""
    name = f"recording at {rate / 1e6:g} MSPS"
    service.post_mode(base, {"profile": "null-v1"})
    service.wait_settled(base)
    service.put_radio(base, {"sample_rate_sps": rate})
    status, capture = service.post_capture(base, {"max_samples": 0, "description": "crash-test"})
    if status != 201:
        record(name, [f"capture request answered {status} {capture}"])
        return True
    reader = Reader(base, capture["capture_id"])
    reader.start()
    time.sleep(2)
    state = (service.get_capture(base, capture["capture_id"]) or {}).get("state")
    if state != "recording" or not reader.bytes:
        record(name, [f"not recording before the kill: {state}, {reader.bytes} bytes received"])
        return True
    back = check_crash(record, base, name, memory)
    reader.join(timeout=20)
    record("  download", [] if reader.end else ["the client still waits for data"],
           f"{reader.bytes / 1e6:.0f} MB received, then {reader.end}")
    return back


def run_checks(record, base):
    memory = free_memory()
    time.sleep(max(0, LONG_RUN_SECONDS - service.get_status(base)["service"]["uptime_s"]))
    if not check_crash(record, base, "idle", memory):
        return
    check_audio(record, base)
    client = service.WebSocket(base)
    back = check_crash(record, base, "fm-v1 playing", memory)
    client.close()
    if not back:
        return
    check_audio(record, base)
    for rate in RECORD_RATES:
        if not check_recording(record, base, rate, memory):
            return
    check_audio(record, base)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:24} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        saved = service.read_radio(base)
        if board.remote(f"[ -d /proc/$(cat {KEEPER_PID_FILE} 2>/dev/null || echo none) ] && echo yes || echo no").strip() != "yes":
            print("crash-test: the service was not started at boot, so nothing would start it again; reboot the board",
                  file=sys.stderr)
            return 1
        print(f"crash-test: through {base}", flush=True)
        try:
            run_checks(record, base)
        finally:
            service.post_mode(base, {"profile": "null-v1"})
            service.wait_settled(base)
            service.put_radio(base, {key: saved[key] for key in ("center_frequency_hz", "sample_rate_sps",
                                                                 "rf_bandwidth_hz", "gain_mode")})
    except (board.BoardUnreachable, OSError) as error:
        print(f"crash-test: board {board.HOST} not reachable: {error}", file=sys.stderr)
        return 2

    print(f"crash-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
