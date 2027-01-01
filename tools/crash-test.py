#!/usr/bin/env python3
"""On-board check that the device service comes back after a crash or a hang, and that nothing is left over.

Kills the service the board started at boot with SIGKILL while fm-v1 plays,
while it is idle and while it records at 4 and at 30.72 MSPS, and freezes it
with SIGSTOP while fm-v1 plays. Checks each time that the boot script starts it
again after the wait it is meant to keep, that the module and the static
spectrum stream without errors, that the recorder's memory is free again, that
a client's download ends, and that the kernel logs no fault. fm-v1 must be back
by itself at its station, with the radio as it was, unless the service had run
for less than a minute: then null-v1 is loaded.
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
# not a center that loading fm-v1 picks, so a radio set again after the restart shows
CENTER_HZ = 95000000
# the boot script waits longer before the next start when the service ran for less than a minute
LONG_RUN_SECONDS = 62
WAIT_AFTER_LONG_RUN = 1
WAIT_AFTER_SHORT_RUN = 10
START_SECONDS = 5
# a hung service is stopped once it has been silent for 30 s, counted from a check up to 5 s before it hung;
# the checks that go unanswered are 10 s apart
HANG_SECONDS = (25, 41)
RESTART_TIMEOUT = 60
STREAM_SECONDS = 3
MIN_FRAMES = 25
AUDIO_SECONDS = 4
MIN_AUDIO_FRAMES = 20
RECORD_RATES = (4000000, 30720000)
MEMORY_MARGIN_MIB = 8
RADIO_KEYS = ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode")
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


def end_and_wait(base, signal):
    """Send the service a signal and wait for the next one; returns (its status or None, seconds taken, seconds it had run)."""
    ran = service.get_status(base)["service"]["uptime_s"]
    board.remote(f"kill -{signal} $(cat {PID_FILE})")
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
    for name, a, b in ((first["module"]["profile"], first, second), ("spectrum", first["spectrum"], second["spectrum"])):
        frames = b["counters"]["output_frames"] - a["counters"]["output_frames"]
        errors = {key: b["counters"][key] for key in STREAM_ERRORS if b["counters"].get(key)}
        made.append(f"{name} {frames}")
        if frames < MIN_FRAMES or errors:
            problems.append(f"{name}: {frames} frames in {STREAM_SECONDS} s, errors {errors}")
    if second["spectrum"]["state"] != "RUNNING":
        problems.append(f"the spectrum is {second['spectrum']['state']}: {second['spectrum']['error']}")
    return problems, f"frames in {STREAM_SECONDS} s: {', '.join(made)}"


def check_crash(record, base, name, memory, signal="KILL"):
    """Kill or freeze the service and check the one that follows; returns whether there is one."""
    before = service.get_status(base)
    old = board.remote(f"cat {PID_FILE}").strip()
    marker = board.mark_kernel_log()
    body, took, ran = end_and_wait(base, signal)
    if body is None:
        record(name, [f"no service answered within {RESTART_TIMEOUT} s"])
        return False
    problems = []
    short = ran < LONG_RUN_SECONDS - 2
    wait = WAIT_AFTER_SHORT_RUN if short else WAIT_AFTER_LONG_RUN
    earliest, latest = (wait + hang for hang in (HANG_SECONDS if signal == "STOP" else (0, 0)))
    if not earliest <= took < latest + START_SECONDS:
        problems.append(f"expected an answer after {earliest} to {latest + START_SECONDS} s")
    now = board.remote(f"cat {PID_FILE}; pidof plutosky-service").split()
    if len(now) != 2 or now[0] != now[1] or now[0] == old:
        problems.append(f"process {old} was killed, now the PID file and the running processes are {now}")
    expected = "null-v1" if short else before["module"]["profile"]
    module = body["module"] or {}
    if body["dfx"]["state"] != "ACTIVE" or module.get("profile") != expected or body["dfx"]["last_error"]:
        problems.append(f"{expected} is not running cleanly: {module.get('profile')}, {body['dfx']}")
    elif expected == before["module"]["profile"] and module["parameters"] != before["module"]["parameters"]:
        problems.append(f"parameters {before['module']['parameters']} before, {module['parameters']} now")
    radio = {key: (before["radio"][key], body["radio"][key]) for key in RADIO_KEYS}
    if any(was != now for was, now in radio.values()):
        problems.append(f"the radio's settings before and now: {radio}")
    if body.get("capture"):
        problems.append(f"a recording is left over: {body['capture']}")
    record(name, problems, f"ran {ran} s, answers again after {took:.1f} s with {module.get('profile')}")

    problems, detail = stream_problems(base)
    after = free_memory()
    if any(after[key] < memory[key] - MEMORY_MARGIN_MIB for key in memory):
        problems.append(f"memory not free again: {memory} MiB before, {after} MiB now")
    new_lines, faults = board.kernel_log_since(marker)
    problems += faults[:6] if new_lines is not None else ["the kernel log wrapped and could not be checked"]
    record("  afterwards", problems, detail)
    return True


def load_fm(record, base):
    """Load fm-v1 and move the radio's center; returns whether it runs."""
    body, problem = fm.switch(base, {"station_hz": STATION_HZ, "frame_samples": fm.FRAME_SAMPLES})
    if body is None:
        record("  fm-v1", [problem])
        return False
    service.put_radio(base, {"center_frequency_hz": CENTER_HZ})
    return True


def check_audio(record, base):
    """Check that fm-v1, which is loaded, plays without a gap."""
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


def check_playing(record, base, name, memory, signal="KILL"):
    """Kill or freeze the service while a client receives fm-v1, which is loaded; returns whether it came back."""
    client = service.WebSocket(base)
    try:
        return check_crash(record, base, name, memory, signal)
    finally:
        client.close()


def wait_long_run(base):
    time.sleep(max(0, LONG_RUN_SECONDS - service.get_status(base)["service"]["uptime_s"]))


def run_checks(record, base):
    memory = free_memory()
    if not load_fm(record, base):
        return
    wait_long_run(base)
    if not check_playing(record, base, "fm-v1 playing", memory):
        return
    check_audio(record, base)
    if not check_playing(record, base, "fm-v1, again at once", memory) or not check_crash(record, base, "idle", memory):
        return
    for rate in RECORD_RATES:
        if not check_recording(record, base, rate, memory):
            return
    if not load_fm(record, base):
        return
    wait_long_run(base)
    if check_playing(record, base, "fm-v1, frozen", memory, "STOP"):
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
            service.put_radio(base, {key: saved[key] for key in RADIO_KEYS})
    except (board.BoardUnreachable, OSError) as error:
        print(f"crash-test: board {board.HOST} not reachable: {error}", file=sys.stderr)
        return 2

    print(f"crash-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
