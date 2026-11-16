#!/usr/bin/env python3
"""Phase 3 exit test (DFX-14, PRF-04, PRF-05): switch null-v1 and spectrum-v1 many times.

Alternates the two modules through the device service on the board, timing
every switch and its stages from the WebSocket events and checking that each
new module delivers frames. Then measures the service's CPU and memory use
in each mode, and checks that the static logic kept its state, the service
and Linux did not restart, and the kernel logged no fault.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import importlib.util
import secrets
import statistics
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PROFILES = ("spectrum-v1", "null-v1")
MODULE_IDS = {"null-v1": 1, "spectrum-v1": 3}
TIMED = ("REQUEST", "STOP_INGRESS", "DRAIN", "QUIESCED", "LOAD_RM", "APPLY_OVERLAY", "PROBE_AND_SELF_TEST", "CONFIGURE")
STAGES = TIMED[1:]
PID_FILE = "/var/run/plutosky-service.pid"
# both modules send a frame every 0.1 s at their defaults
FIRST_FRAMES = 3
FIRST_FRAMES_TIMEOUT = 2.0
ERROR_COUNTERS = ("dma_errors", "framing_errors", "switch_failures", "overruns")
LOAD_SECONDS = 10.0
# few enough that their kernel lines cannot push the marker out of the log
LOG_CHECK_EVERY = 10
# the kernel counts process time in ticks of 1/100 s on every architecture
TICKS_PER_SECOND = 100


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


board = load("dfx-exit-test")
service = load("svc-contract-test")


def switch(base, client, profile, build_id):
    """Switch to the profile and wait for its first frames; returns (problems, stage seconds, total seconds).

    The stage REQUEST is the time the service takes to answer the mode request, in which it
    checks the files; the stream runs until the stage after it.
    """
    before = service.get_status(base)
    began = time.monotonic()
    status, reply = service.post_mode(base, {"profile": profile})
    if status != 202:
        return [f"mode request answered {status}: {reply}"], {}, 0.0
    entered, final = [("REQUEST", began)], None
    deadline = began + service.SWITCH_TIMEOUT
    while final is None and time.monotonic() < deadline:
        message = client.receive(deadline - time.monotonic())
        if message is None or message[0] == "close":
            break
        if message[0] != "text":
            continue
        event = service.parse(message[1]) or {}
        if event.get("type") != "transition" or event.get("transition_id") != reply["transition_id"]:
            continue
        # the first events may have been sent before the answer was read
        entered.append((event.get("stage"), max(time.monotonic(), entered[-1][1])))
        if "outcome" in event:
            final = event
    if final is None:
        return [f"the switch did not end; stages seen: {[stage for stage, _ in entered]}"], {}, 0.0
    total = entered[-1][1] - began
    stages = {stage: later - at for (stage, at), (_, later) in zip(entered, entered[1:])}
    problems = []
    if final.get("outcome") != "ok":
        problems.append(f"the switch ended as {final}")
    if [stage for stage, _ in entered[:-1]] != ["REQUEST", *STAGES]:
        problems.append(f"stages were {[stage for stage, _ in entered[:-1]]}")

    after = service.get_status(base)
    module = after.get("module") or {}
    epoch = after["dfx"]["stream_epoch"]
    if after["dfx"]["state"] != "ACTIVE" or module.get("profile") != profile or module.get("build_id") != build_id:
        problems.append(f"after the switch: {after['dfx']}, module {module}")
    if epoch != before["dfx"]["stream_epoch"] + 1:
        problems.append(f"stream epoch went from {before['dfx']['stream_epoch']} to {epoch}")
    frames = client.frames(count=FIRST_FRAMES, seconds=FIRST_FRAMES_TIMEOUT, epoch=epoch)
    if len(frames) < FIRST_FRAMES:
        problems.append(f"{len(frames)} frames of epoch {epoch} in {FIRST_FRAMES_TIMEOUT} s: the stream hangs")
    elif any(header[4] != MODULE_IDS[profile] for header, _ in frames):
        problems.append(f"frames from module {frames[0][0][4]}, expected {MODULE_IDS[profile]}")
    counters = service.get_status(base)["counters"]
    for name in ERROR_COUNTERS:
        if counters[name] != before["counters"][name]:
            problems.append(f"{name} went from {before['counters'][name]} to {counters[name]}")
    return problems, stages, total


def process_use(pid):
    """Return (CPU seconds used so far, resident kB, peak resident kB) of a process on the board."""
    stat, resident, peak = board.remote(
        f"cat /proc/{pid}/stat; grep VmRSS /proc/{pid}/status; grep VmHWM /proc/{pid}/status").splitlines()
    # the fields after the command name, which may itself hold spaces
    fields = stat.rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / TICKS_PER_SECOND, int(resident.split()[1]), int(peak.split()[1])


def load_in_mode(base, pid):
    """Measure the service with one client receiving the stream; returns (CPU percent of one core, resident kB, frames/s)."""
    client = service.WebSocket(base)
    try:
        client.next_event("hello")
        cpu_before = process_use(pid)[0]
        began = time.monotonic()
        frames = client.frames(seconds=LOAD_SECONDS)
        elapsed = time.monotonic() - began
        cpu_after, resident, _ = process_use(pid)
    finally:
        client.close()
    return 100.0 * (cpu_after - cpu_before) / elapsed, resident, len(frames) / elapsed


def spread(values):
    return f"median {statistics.median(values):.3f} s, {min(values):.3f} to {max(values):.3f}"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    parser.add_argument("--switches", type=int, default=100, metavar="N", help="switches to run (default 100)")
    parser.add_argument("--manifest", default=board.DEFAULT_MANIFEST,
                        help="DFX manifest (default build/dfx/manifest.json)")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:13} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        modules = service.json.loads(Path(args.manifest).read_text())["modules"]
        build_ids = {profile: modules[profile.replace("-", "_")]["build_id"] for profile in PROFILES}
        pid = int(board.remote(f"cat {PID_FILE}"))
        nonce = secrets.randbits(32) | 1
        board.remote(f"devmem {board.SHELL_SCRATCH} 32 {nonce}")
        before = board.snapshot()
        start = service.wait_settled(base)
        print(f"phase3-test: {board.HOST}, {args.switches} switches through the service at {base} "
              f"(build {start.get('service', {}).get('build_id')}, process {pid})")
        if not start or before["magic"] != board.SHELL_MAGIC_VALUE:
            record("baseline", ["the service is still switching, or the static shell does not answer"])
            return 1
        _, resident_start, _ = process_use(pid)

        times = {profile: {"total": [], "stopped": [], **{stage: [] for stage in TIMED}} for profile in PROFILES}

        log = {"lines": 0, "faults": [], "lost": False, "marker": board.mark_kernel_log()}

        def check_log():
            new_lines, faults = board.kernel_log_since(log["marker"])
            log["lost"] |= new_lines is None
            log["lines"] += len(new_lines or ())
            log["faults"] += faults
            log["marker"] = board.mark_kernel_log()

        def run_switches():
            client = service.WebSocket(base)
            try:
                client.next_event("hello")
                first = 1 if (start.get("module") or {}).get("profile") == PROFILES[0] else 0
                for number in range(1, args.switches + 1):
                    profile = PROFILES[(number - 1 + first) % 2]
                    problems, stages, total = switch(base, client, profile, build_ids[profile])
                    if problems:
                        return number, profile, problems
                    times[profile]["total"].append(total)
                    times[profile]["stopped"].append(total - stages["REQUEST"])
                    for stage, seconds in stages.items():
                        times[profile][stage].append(seconds)
                    if number % LOG_CHECK_EVERY == 0:
                        check_log()
                        print(f"        {number} switches done", flush=True)
                return args.switches, None, []
            finally:
                client.close()

        (done, failed_profile, problems), ping_problems, ping_detail = board.with_ping(
            board.network_address(), run_switches)
        record("switches", [f"switch {done}, to {failed_profile}:"] + problems if problems else [],
               f"{done} of {args.switches} completed, each with frames from the new module")
        record("network", ping_problems, f"{ping_detail} at {board.PING_INTERVAL} s intervals during the switches")
        for profile in PROFILES:
            if times[profile]["total"]:
                print(f"        to {profile}: {len(times[profile]['total'])} switches, "
                      f"switch time {spread(times[profile]['total'])}")
                print(f"          stream stopped {spread(times[profile]['stopped'])}; "
                      f"partial load (APPLY_OVERLAY) {spread(times[profile]['APPLY_OVERLAY'])}")
                print("          median per stage: " + ", ".join(
                    f"{stage} {statistics.median(times[profile][stage]) * 1000:.0f} ms" for stage in TIMED))

        after = board.snapshot()
        problems = []
        if after["boot_id"] != before["boot_id"]:
            problems.append("the board rebooted during the test")
        if after["scratch"] != nonce:
            problems.append(f"shell SCRATCH is {after['scratch']:#x}, expected {nonce:#x}: the static logic was reset")
        if int(board.remote(f"cat {PID_FILE}")) != pid or "plutosky-service" not in board.remote(f"cat /proc/{pid}/cmdline"):
            problems.append("the service process restarted")
        record("static kept", problems, "SCRATCH, boot ID and service process unchanged")

        _, resident_end, resident_peak = process_use(pid)
        record("memory", [], f"service resident {resident_start} kB before, {resident_end} kB after "
               f"({resident_end - resident_start:+d} kB), peak {resident_peak} kB")

        if not problems and all(results):
            for profile in PROFILES:
                client = service.WebSocket(base)
                try:
                    client.next_event("hello")
                    problems, _, _ = switch(base, client, profile, build_ids[profile])
                finally:
                    client.close()
                cpu, resident, rate = (0.0, 0, 0.0) if problems else load_in_mode(base, pid)
                record(f"use {profile}", problems, f"{cpu:.1f} % of one core, {resident} kB resident, "
                       f"one client receiving {rate:.1f} frames/s over {LOAD_SECONDS:.0f} s")

        check_log()
        record("kernel log", log["faults"][:12] + (["the log wrapped between two checks: part of it was not seen"]
                                                   if log["lost"] else []),
               f"{log['lines']} new lines, none a fault")
    except board.BoardUnreachable as error:
        print(f"phase3-test: board {board.HOST} not reachable: {error}", file=sys.stderr)
        return 2

    passed = all(results)
    print(f"phase3-test: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
