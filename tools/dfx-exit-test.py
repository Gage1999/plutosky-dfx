#!/usr/bin/env python3
"""DFX exit test (DFX-13): load null-v1 as a partial image and check the board survived.

Loads the RM several times while the host pings the board, then checks that
the static logic kept its state, Linux did not restart or log a fault, and
the board checks still pass.
With --url the loads are mode requests to the running device service, a
corrupted partial bitstream must be refused, and the board checks are the
smoke test and the service contract test. With --direct the loads are made
by tools/load-rm.py with the service stopped, and the board checks are the
smoke and shell tests.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
COMMAND_TIMEOUT = 60
TOOLS = Path(__file__).resolve().parent
DEFAULT_MANIFEST = TOOLS.parent / "build" / "dfx" / "manifest.json"
MODULE = "null_v1"
PROFILE = "null-v1"
SERVICE_DFX_DIR = "/opt/plutosky/dfx"
SWITCH_TIMEOUT = 30
REQUEST_TIMEOUT = 10

SHELL_MAGIC = 0x44A00000
SHELL_SCRATCH = 0x44A0000C
SHELL_INGRESS_BEATS = 0x44A00040
SHELL_EGRESS_FRAMES = 0x44A00050
SHELL_MAGIC_VALUE = 0x4C485350
# ping below 0.2 s needs root
PING_INTERVAL = "0.2"
FAULT_PATTERN = re.compile(r"Oops|BUG|Unable to handle|Internal error|WARNING:|segfault|"
                           r"timed out|[Ee]rror|-110")
# every apply that adds properties to a base-tree node logs this; it is not a fault
EXPECTED_WARNING = re.compile(r"OF: overlay: WARNING: memory leak will occur if overlay removed")


class BoardUnreachable(Exception):
    pass


def remote(script):
    """Run a shell script on the board and return its stdout."""
    try:
        result = subprocess.run(SSH + [script], capture_output=True, timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise BoardUnreachable(f"timed out after {COMMAND_TIMEOUT} s") from error
    if result.returncode != 0:
        raise BoardUnreachable(result.stderr.decode(errors="replace").strip() or
                               f"remote exit {result.returncode}")
    return result.stdout.decode(errors="replace")


def read_counter(address):
    """Read a 64-bit static counter by the high, low, high rule."""
    for _ in range(3):
        high1, low, high2 = (int(word, 16) for word in remote(
            f"devmem {address + 4} 32; devmem {address} 32; devmem {address + 4} 32").split())
        if high1 == high2:
            return high1 << 32 | low
    raise BoardUnreachable("64-bit counter read kept tearing")


def snapshot():
    """Return the board state that a full PL load or a reboot would change."""
    boot_id, magic, scratch = remote(
        f"cat /proc/sys/kernel/random/boot_id; devmem {SHELL_MAGIC} 32; "
        f"devmem {SHELL_SCRATCH} 32").split()
    return {"boot_id": boot_id, "magic": int(magic, 16), "scratch": int(scratch, 16),
            "ingress": read_counter(SHELL_INGRESS_BEATS),
            "egress": read_counter(SHELL_EGRESS_FRAMES)}


def mark_kernel_log():
    """Write a line to the kernel log and return it, as the point new lines are counted from."""
    marker = f"plutosky-test-{secrets.token_hex(6)}"
    remote(f"echo {marker} > /dev/kmsg")
    return marker


def kernel_log_since(marker):
    """Return (lines logged after the marker, those that report a fault); (None, []) when the marker is gone."""
    lines = remote("dmesg").splitlines()
    # the log is a ring: once it is full its line count stops growing, so only a marker finds the new lines
    position = max((index for index, line in enumerate(lines) if marker in line), default=None)
    if position is None:
        return None, []
    new_lines = lines[position + 1:]
    return new_lines, [line for line in new_lines
                       if FAULT_PATTERN.search(line) and not EXPECTED_WARNING.search(line)]


def run_tool(name, *args):
    """Run another tool in this directory; returns (exit status, combined output)."""
    result = subprocess.run([sys.executable, str(TOOLS / name), *args],
                            capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def network_address():
    """Return the address ssh connects to, since PLUTO_HOST may be an ssh alias."""
    config = subprocess.run(["ssh", "-G", HOST], capture_output=True, text=True).stdout
    return next((line.split()[1] for line in config.splitlines()
                 if line.startswith("hostname ")), HOST)


def with_ping(address, action):
    """Run action() while pinging the board; returns (action result, ping problems, detail)."""
    ping = subprocess.Popen(["ping", "-n", "-i", PING_INTERVAL, "-W", "1", address],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        result = action()
    finally:
        # SIGINT makes ping print its summary before exiting
        ping.send_signal(signal.SIGINT)
        summary = ping.communicate(timeout=10)[0]
    match = re.search(r"(\d+) packets transmitted, (\d+) received", summary)
    if not match:
        return result, [f"ping did not run: {summary.strip()}"], "no ping"
    sent, received = int(match[1]), int(match[2])
    problems = [f"ping lost {sent - received} of {sent} during the load"] if received < sent else []
    return result, problems, f"ping {received}/{sent}"


def api(url, method, path, body=None):
    """One request to the device service; returns (HTTP status, parsed JSON body)."""
    data = None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(url + path, data=data, method=method,
                                  headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(call, timeout=REQUEST_TIMEOUT) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")
    except (urllib.error.URLError, OSError) as error:
        raise BoardUnreachable(f"the service at {url} did not answer: {error}") from error


def switch_through_service(url, build_id):
    """Request null-v1 from the service and wait for the switch to end; returns (problems, detail)."""
    before = api(url, "GET", "/api/v1/status")[1]
    started = time.monotonic()
    status, reply = api(url, "POST", "/api/v1/mode", {"profile": PROFILE})
    if status != 202:
        return [f"mode request answered {status}: {reply}"], ""
    deadline = started + SWITCH_TIMEOUT
    after = api(url, "GET", "/api/v1/status")[1]
    while after["dfx"]["state"] == "SWITCHING" and time.monotonic() < deadline:
        time.sleep(0.02)
        after = api(url, "GET", "/api/v1/status")[1]
    seconds = time.monotonic() - started
    # long enough for the reloaded module to produce frames at its default period
    time.sleep(0.5)
    running = api(url, "GET", "/api/v1/status")[1]
    module = running.get("module") or {}
    problems = []
    if after["dfx"]["state"] != "ACTIVE" or after["dfx"]["transition_id"] != reply["transition_id"]:
        problems.append(f"the switch ended as {after['dfx']}")
    if module.get("profile") != PROFILE or module.get("build_id") != build_id:
        problems.append(f"module after the switch is {module}")
    if running["dfx"]["stream_epoch"] != before["dfx"]["stream_epoch"] + 1 or running["counters"]["output_frames"] == 0:
        problems.append(f"no new stream: epoch {running['dfx']['stream_epoch']}, "
                        f"{running['counters']['output_frames']} frames")
    for counter in ("dma_errors", "framing_errors", "switch_failures"):
        if running["counters"][counter] != before["counters"][counter]:
            problems.append(f"{counter} went from {before['counters'][counter]} to {running['counters'][counter]}")
    return problems, (f"transition {reply['transition_id']}, {seconds:.2f} s, epoch {running['dfx']['stream_epoch']}, "
                      f"{running['counters']['output_frames']} frames")


def corrupt_partial_refused(url, partial):
    """Damage the service's copy of the partial bitstream, ask for it, then put the file back; returns problems."""
    # a deployed service keeps the build's directories, one started at boot holds the files flat
    path = remote(f"find {SERVICE_DFX_DIR} -name {partial.rsplit('/', 1)[-1]}").strip()
    if not path or "\n" in path:
        return [f"expected one copy of {partial} under {SERVICE_DFX_DIR} on the board, found: {path or 'none'}"]
    before = api(url, "GET", "/api/v1/status")[1]
    remote(f"cp {path} {path}.orig && echo damaged >> {path}")
    try:
        status, reply = api(url, "POST", "/api/v1/mode", {"profile": PROFILE})
        time.sleep(0.3)
        after = api(url, "GET", "/api/v1/status")[1]
    finally:
        remote(f"mv {path}.orig {path}")
    problems = []
    if status != 409 or reply.get("error", {}).get("code") != "wrong_state":
        problems.append(f"the request was answered {status}: {reply}")
    if after["dfx"] != before["dfx"] or after.get("module") != before.get("module"):
        problems.append(f"the state changed: {after['dfx']}")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cycles", type=int, default=3, metavar="N",
                        help="partial loads to run (default 3)")
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST,
                        help="DFX manifest (default build/dfx/manifest.json)")
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--url", help="base URL of the device service on the board: load through its API")
    how.add_argument("--direct", action="store_true",
                     help="load with tools/load-rm.py; the service must be stopped")
    args = parser.parse_args()
    url = args.url.rstrip("/") if args.url else None
    module = json.loads(Path(args.manifest).read_text())["modules"][MODULE]

    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:13} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        marker = mark_kernel_log()
        nonce = secrets.randbits(32) | 1
        remote(f"devmem {SHELL_SCRATCH} 32 {nonce}")
        before = snapshot()
        address = network_address()
        print(f"exit-test: {HOST}, {args.cycles} loads of {MODULE} "
              f"{'through the service at ' + url if url else 'with load-rm'}, shell SCRATCH {nonce:#010x}")
        if before["magic"] != SHELL_MAGIC_VALUE or before["scratch"] != nonce:
            record("baseline", [f"static shell not usable: MAGIC {before['magic']:#x}, "
                                f"SCRATCH {before['scratch']:#x}"])
            return 1

        for cycle in range(1, args.cycles + 1):
            if url:
                (problems, detail), ping_problems, ping_detail = with_ping(
                    address, lambda: switch_through_service(url, module["build_id"]))
                record(f"load {cycle}", problems + ping_problems, f"{detail}; {ping_detail}")
                if problems:
                    break
                continue
            (status, output), ping_problems, ping_detail = with_ping(
                address, lambda: run_tool("load-rm.py", MODULE, "--manifest", str(args.manifest)))
            problems = ([] if status == 0 else [output]) + ping_problems
            last = output.splitlines()[-1] if output else ""
            record(f"load {cycle}", problems, f"{last.removeprefix('load-rm: ')}; {ping_detail}")
            if status != 0:
                break

        if url:
            record("bad partial", corrupt_partial_refused(url, module["partial"]),
                   "a damaged partial bitstream is refused with 409, state unchanged")

        after = snapshot()
        problems = []
        if after["boot_id"] != before["boot_id"]:
            problems.append("the board rebooted during the test")
        if after["scratch"] != nonce:
            problems.append(f"shell SCRATCH is {after['scratch']:#x}, expected {nonce:#x}: "
                            "the static logic was reset")
        for name in ("ingress", "egress"):
            if after[name] < before[name]:
                problems.append(f"static {name} counter went back from {before[name]} "
                                f"to {after[name]}")
        record("static kept", problems, f"SCRATCH and boot ID unchanged, counters not reset "
               f"(INGRESS_BEATS {after['ingress']}, EGRESS_FRAMES {after['egress']})")

        board_checks = ((("smoke", "smoke-test.py", ()), ("contract", "svc-contract-test.py", ("--url", url, "--expect-ui")))
                        if url else (("smoke", "smoke-test.py", ()), ("shell-test", "shell-test.py", ())))
        for name, tool, tool_args in board_checks:
            status, output = run_tool(tool, *tool_args)
            summary = [line.strip() for line in output.splitlines()
                       if "FAIL" in line or line.startswith(name) or line.startswith("svc-contract-test")]
            record(name, [] if status == 0 else summary or [output],
                   "all checks pass" if status == 0 else "")

        new_lines, faults = kernel_log_since(marker)
        if new_lines is None:
            record("kernel log", ["the log wrapped past the start of the test: it could not be checked"])
        else:
            record("kernel log", faults[:12], f"{len(new_lines)} new lines, none a fault")
    except BoardUnreachable as error:
        print(f"exit-test: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2

    passed = all(results)
    print(f"exit-test: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
