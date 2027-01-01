#!/usr/bin/env python3
"""Run every on-board check in one go and print one line for each.

Checks the release the board started by itself: nothing is deployed and the SD
card is not written. Each check is the make target of the same name; its
output goes to a log file, and only its failures are shown. After each one the
board must be as it was before: null-v1 running, no client left, no recording.
With --deploy it then runs the two checks that replace the service with builds
of the working tree, and reboots the board, which brings the release back.
Refuses to start while a page or another client is connected.
Ends with null-v1 loaded and the radio put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import importlib.util
import re
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
BOARD_URL_FILE = REPO / "build" / "svc" / "board-url"
LOG_ROOT = REPO / "build" / "board-test"
BOOT_SCRIPT = "/etc/init.d/S60plutosky"
KEEPER_PID_FILE = "/var/run/plutosky-keeper.pid"
RADIO_KEYS = ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode")
# a client that vanished without closing its connection is dropped after about 70 s
IDLE_TIMEOUT = 90
BOOT_TIMEOUT = 120
FAILURE_LINE = re.compile(r"^\s*FAIL\b|not reachable|^Traceback")
# the reasons a check prints below its FAIL line
REASON_INDENT = " " * 8
MAX_FAILURE_LINES = 12

# exit-test runs the smoke test and the service contract test as well
# crash-test comes last: the checks before it compare counters that a restart sets back
CHECKS = ("exit-test", "ui-board-test", "spectrum-test", "fm-test", "fm-audio-test", "recorder-test", "phase3-test",
          "shell-test", "lost-client-test", "crash-test")
DEPLOYING_CHECKS = ("failed-switch-test", "recorder-gap-test")


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


board = load("dfx-exit-test")
service = load("svc-contract-test")


class NotReady(Exception):
    pass


def make(target, log):
    """Run a make target with its output in the log file; returns whether it passed."""
    with log.open("w") as output:
        return subprocess.run(["make", "--no-print-directory", "-C", str(REPO), target],
                              stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode == 0


def failure_lines(log):
    """Return the failures a check printed with their reasons, or the end of its output when it printed none."""
    lines = log.read_text(errors="replace").splitlines()
    found, below = [], False
    for line in lines:
        below = bool(FAILURE_LINE.search(line)) or (below and line.startswith(REASON_INDENT))
        if below:
            found.append(line.strip())
    return (found or lines[-3:])[:MAX_FAILURE_LINES]


def started_at_boot():
    """Return whether the service on the board is the one its boot script started and watches."""
    return board.remote(f"[ -d /proc/$(cat {KEEPER_PID_FILE} 2>/dev/null || echo none) ] && echo yes || echo no").strip() == "yes"


def wait_answer(base, timeout):
    """Wait until the service answers and no module is loading; returns its status, or None."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            body = service.get_status(base)
            if body.get("dfx", {}).get("state") not in (None, "SWITCHING"):
                return body
        except OSError:
            pass
        time.sleep(0.25)
    return None


def leftovers(base):
    """Wait for the board to be idle again; returns what a check left behind."""
    deadline = time.monotonic() + IDLE_TIMEOUT
    while True:
        body = wait_answer(base, IDLE_TIMEOUT)
        if body is None:
            return ["the service does not answer"]
        problems = []
        if body["dfx"]["state"] != "ACTIVE" or (body.get("module") or {}).get("profile") != "null-v1":
            problems.append(f"left the board in {body['dfx']['state']} with module {(body.get('module') or {}).get('profile')}")
        if (body.get("capture") or {}).get("state") not in (None, "done"):
            problems.append("left a recording running")
        if body["counters"]["ws_clients"]:
            problems.append(f"{body['counters']['ws_clients']} client(s) still connected: is a page open?")
        if not problems or time.monotonic() > deadline:
            return problems
        time.sleep(0.5)


def run_check(name, log):
    """Run one check; the shell test drives the registers itself, so the service stops for it."""
    if name != "shell-test":
        return make(name, log)
    board.remote(f"{BOOT_SCRIPT} stop")
    try:
        return make(name, log)
    finally:
        board.remote(f"{BOOT_SCRIPT} start")


def reboot(base, release):
    """Reboot the board and check that it starts the release by itself; returns (problems, detail)."""
    boot_id = board.remote("cat /proc/sys/kernel/random/boot_id")
    began = time.monotonic()
    # the delay lets this command return before the network goes away
    board.remote("(sleep 1; reboot) > /dev/null 2>&1 &")
    time.sleep(5)
    body = wait_answer(base, BOOT_TIMEOUT)
    if body is None:
        return [f"the board does not answer {BOOT_TIMEOUT} s after the reboot"], ""
    took = time.monotonic() - began
    problems = []
    if board.remote("cat /proc/sys/kernel/random/boot_id") == boot_id:
        problems.append("the board did not reboot")
    if not started_at_boot() or body["service"]["build_id"] != release:
        problems.append(f"the service is {body['service']['build_id']}, expected {release} from the boot script")
    return problems, f"release {release} answers {took:.0f} s after the reboot"


def prepare():
    """Check that the board is free and runs its own release; returns (base URL, status)."""
    if not started_at_boot():
        raise NotReady("the board does not run the service it started at boot: reboot it first")
    attach = subprocess.run(["make", "--no-print-directory", "-C", str(REPO), "svc-attach"], capture_output=True, text=True)
    if attach.returncode != 0:
        raise NotReady((attach.stdout + attach.stderr).strip())
    base = BOARD_URL_FILE.read_text().strip()
    body = service.get_status(base)
    if body["counters"]["ws_clients"]:
        raise NotReady(f"{body['counters']['ws_clients']} page(s) or other clients are connected to the board: close them first")
    if (body.get("capture") or {}).get("state") not in (None, "done"):
        raise NotReady("the board is recording")
    return base, body


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    every = CHECKS + DEPLOYING_CHECKS
    parser.add_argument("--only", nargs="+", choices=every, metavar="CHECK", help=f"run only these: {', '.join(every)}")
    parser.add_argument("--deploy", action="store_true",
                        help=f"also run {' and '.join(DEPLOYING_CHECKS)}, which replace the service, then reboot the board")
    args = parser.parse_args()
    if args.only and not args.deploy and set(args.only) & set(DEPLOYING_CHECKS):
        parser.error(f"{' and '.join(DEPLOYING_CHECKS)} need --deploy")

    try:
        base, first = prepare()
    except NotReady as error:
        print(f"board-test: {error}", file=sys.stderr)
        return 1
    except (board.BoardUnreachable, OSError) as error:
        print(f"board-test: board {board.HOST} not reachable: {error}", file=sys.stderr)
        return 2
    release = first["service"]["build_id"]
    radio = {key: first["radio"][key] for key in RADIO_KEYS}
    logs = LOG_ROOT / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    logs.mkdir(parents=True)
    checks = [name for name in (every if args.deploy else CHECKS) if not args.only or name in args.only]
    deployed = False
    began = time.monotonic()
    results = {}

    def record(name, problems, seconds, detail=""):
        results[name] = not problems
        print(f"  {'FAIL' if problems else 'PASS'}  {name:20} {seconds:4.0f} s  {detail}".rstrip(), flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    print(f"board-test: release {release} on {board.HOST} at {base}, {len(checks)} checks, logs in {logs.relative_to(REPO)}",
          flush=True)
    try:
        for name in checks:
            started = time.monotonic()
            log = logs / f"{name}.log"
            deployed |= name in DEPLOYING_CHECKS
            problems = [] if run_check(name, log) else failure_lines(log)
            # the two that deploy leave the service at another address
            left = leftovers(BOARD_URL_FILE.read_text().strip() if name in DEPLOYING_CHECKS else base)
            record(name, problems + left, time.monotonic() - started)
            if left:
                print("board-test: stopped, the next checks need an idle board", file=sys.stderr)
                break
        if deployed:
            started = time.monotonic()
            problems, detail = reboot(base, release)
            record("reboot", problems, time.monotonic() - started, detail)
            BOARD_URL_FILE.write_text(base + "\n")
        service.post_mode(base, {"profile": "null-v1"})
        service.wait_settled(base)
        service.put_radio(base, radio)
    except (board.BoardUnreachable, OSError) as error:
        print(f"board-test: board {board.HOST} not reachable: {error}", file=sys.stderr)
        return 2

    failed = [name for name, passed in results.items() if not passed]
    missing = [name for name in checks if name not in results]
    print(f"board-test: {len(results) - len(failed)} of {len(results)} passed in {(time.monotonic() - began) / 60:.0f} min"
          + (f", failed: {', '.join(failed)}" if failed else "") + (f", not run: {', '.join(missing)}" if missing else ""))
    return 1 if failed or missing else 0


if __name__ == "__main__":
    sys.exit(main())
