#!/usr/bin/env python3
"""Phase 2 exit test: the control plane on the mock, on the board and through the build host.

Runs the service contract test and the UI browser test against the mock,
attaches to the service the board started from its root filesystem, runs
both tests against it, runs the UI test again through the UI dev server
on the build host, and ends with the DFX exit test.
Nothing is deployed: the board must have booted the service by itself.
Exit status: 0 all passed, 1 a step failed, 2 the board was not reachable.
"""

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
REPO = Path(__file__).resolve().parent.parent
UI_SRC = REPO / "sw" / "ui"
BOARD_URL_FILE = REPO / "build" / "svc" / "board-url"
BOOT_SERVICE = "/opt/plutosky/bin/plutosky-service"
PID_FILE = "/var/run/plutosky-service.pid"
DEV_SERVER_START_TIMEOUT = 60
COMMAND_TIMEOUT = 30


def make(*targets):
    """Run make targets in the repository and return True when they pass."""
    return subprocess.run(["make", "--no-print-directory", "-C", str(REPO), *targets]).returncode == 0


def boot_service_problems():
    """Return what is wrong with the service process on the board, empty when it is the boot service."""
    script = f"readlink /proc/$(cat {PID_FILE})/exe; cut -d' ' -f1 /proc/uptime"
    result = subprocess.run(SSH + [script], capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    if result.returncode == 255:
        raise ConnectionError(result.stderr.strip())
    lines = result.stdout.split()
    if result.returncode != 0 or len(lines) != 2:
        return [f"no service process found through {PID_FILE}: {result.stderr.strip()}"], ""
    problems = [] if lines[0] == BOOT_SERVICE else [f"service runs from {lines[0]}, not {BOOT_SERVICE}"]
    return problems, f"{lines[0]}, board up {float(lines[1]):.0f} s"


def free_port():
    """Return a loopback TCP port that is free now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def listens(address, port):
    try:
        with socket.create_connection((address, port), timeout=1):
            return True
    except OSError:
        return False


def outside_address():
    """Return an address of this host that is not loopback, or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # a UDP connect sends nothing: it only selects the source address
            probe.connect((urlsplit(BOARD_URL_FILE.read_text().strip()).hostname, 9))
            return probe.getsockname()[0]
        except OSError:
            return None


def dev_server_test():
    """Run the UI test through a dev server that proxies to the board, and check it is loopback only."""
    port = free_port()
    environment = dict(os.environ, PLUTOSKY_BACKEND=BOARD_URL_FILE.read_text().strip(),
                       PLUTOSKY_UI_PORT=str(port))
    server = subprocess.Popen(["npm", "run", "dev"], cwd=UI_SRC, env=environment, start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + DEV_SERVER_START_TIMEOUT
        while not listens("127.0.0.1", port):
            if server.poll() is not None or time.monotonic() > deadline:
                return ["the dev server did not start"]
            time.sleep(0.5)
        problems = []
        outside = outside_address()
        if outside and listens(outside, port):
            problems.append(f"the dev server answers on {outside}, not on loopback only")
        if not make("ui-test", f"URL=http://127.0.0.1:{port}"):
            problems.append("the UI test failed through the dev server")
        return problems
    finally:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args()
    results = []

    def record(name, problems, detail=""):
        results.append((name, not problems))
        print(f"phase2-test: {'PASS' if not problems else 'FAIL'}  {name}  {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    def step(name, *targets):
        record(name, [] if make(*targets) else [f"make {' '.join(targets)} failed"])

    step("contract test, mock", "svc-test")
    step("UI test, mock", "ui-test")
    try:
        problems, detail = boot_service_problems()
    except (ConnectionError, subprocess.TimeoutExpired) as error:
        print(f"phase2-test: {HOST} not reachable: {error}", file=sys.stderr)
        return 2
    record("boot service", problems, detail)
    if problems or not make("svc-attach"):
        record("attach", ["the board is not running the service from its root filesystem"])
        return 1
    step("contract test, board", "svc-board-test")
    step("UI test, board", "ui-board-test")
    record("UI test, dev server", dev_server_test())
    step("DFX exit test", "exit-test")

    failed = [name for name, passed in results if not passed]
    print(f"phase2-test: {len(results) - len(failed)} of {len(results)} steps passed"
          + (f", failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
