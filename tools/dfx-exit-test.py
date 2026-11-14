#!/usr/bin/env python3
"""Phase 1 exit test (DFX-13): load null-v1 as a partial image and check the board survived.

Loads the RM several times with tools/load-rm.py while the host pings the
board, then checks that the static logic kept its state, Linux did not
restart or log a fault, and the smoke and shell tests still pass.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import os
import re
import secrets
import signal
import subprocess
import sys
from pathlib import Path

# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
COMMAND_TIMEOUT = 60
TOOLS = Path(__file__).resolve().parent
DEFAULT_MANIFEST = TOOLS.parent / "build" / "dfx" / "manifest.json"
MODULE = "null_v1"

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


def load_with_ping(manifest, address):
    """Load the RM while pinging the board; returns (load status, output, ping problems, detail)."""
    ping = subprocess.Popen(["ping", "-n", "-i", PING_INTERVAL, "-W", "1", address],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        status, output = run_tool("load-rm.py", MODULE, "--manifest", str(manifest))
    finally:
        # SIGINT makes ping print its summary before exiting
        ping.send_signal(signal.SIGINT)
        summary = ping.communicate(timeout=10)[0]
    match = re.search(r"(\d+) packets transmitted, (\d+) received", summary)
    if not match:
        return status, output, [f"ping did not run: {summary.strip()}"], "no ping"
    sent, received = int(match[1]), int(match[2])
    problems = [f"ping lost {sent - received} of {sent} during the load"] if received < sent else []
    return status, output, problems, f"ping {received}/{sent}"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cycles", type=int, default=3, metavar="N",
                        help="partial loads to run (default 3)")
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST,
                        help="DFX manifest (default build/dfx/manifest.json)")
    args = parser.parse_args()

    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:13} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        dmesg_start = int(remote("dmesg | wc -l"))
        nonce = secrets.randbits(32) | 1
        remote(f"devmem {SHELL_SCRATCH} 32 {nonce}")
        before = snapshot()
        address = network_address()
        print(f"exit-test: {HOST}, {args.cycles} loads of {MODULE}, shell SCRATCH {nonce:#010x}")
        if before["magic"] != SHELL_MAGIC_VALUE or before["scratch"] != nonce:
            record("baseline", [f"static shell not usable: MAGIC {before['magic']:#x}, "
                                f"SCRATCH {before['scratch']:#x}"])
            return 1

        for cycle in range(1, args.cycles + 1):
            status, output, ping_problems, ping_detail = load_with_ping(args.manifest, address)
            problems = ([] if status == 0 else [output]) + ping_problems
            last = output.splitlines()[-1] if output else ""
            record(f"load {cycle}", problems, f"{last.removeprefix('load-rm: ')}; {ping_detail}")
            if status != 0:
                break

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

        for name, tool in (("smoke", "smoke-test.py"), ("shell-test", "shell-test.py")):
            status, output = run_tool(tool)
            summary = [line.strip() for line in output.splitlines()
                       if "FAIL" in line or line.startswith(name)]
            record(name, [] if status == 0 else summary or [output],
                   "all checks pass" if status == 0 else "")

        new_lines = remote(f"dmesg | tail -n +{dmesg_start + 1}").splitlines()
        faults = [line for line in new_lines
                  if FAULT_PATTERN.search(line) and not EXPECTED_WARNING.search(line)]
        record("kernel log", faults[:12], f"{len(new_lines)} new lines, none a fault")
    except BoardUnreachable as error:
        print(f"exit-test: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2

    passed = all(results)
    print(f"exit-test: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
