#!/usr/bin/env python3
"""Load one reconfigurable module onto the board over SSH and check its identity.

Copies the RM's partial bitstream and overlay named in the DFX manifest to
/lib/firmware, applies the overlay through configfs, which programs the
partition, then checks the RM's identity registers against the manifest.
Refuses to load when a hash or the board's static build ID does not match.
The RM is left in reset with both gates closed.
Exit status: 0 loaded and verified, 1 refused or failed, 2 board not reachable.
"""

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
COMMAND_TIMEOUT = 120

DEFAULT_MANIFEST = Path(__file__).resolve().parent.parent / "build" / "dfx" / "manifest.json"
FIRMWARE_DIR = "/lib/firmware"
OVERLAY_SLOT = "/sys/kernel/config/device-tree/overlays/rm"
MANAGER_FLAGS = "/sys/class/fpga_manager/fpga0/flags"
MANAGER_STATE = "/sys/class/fpga_manager/fpga0/state"
RM_DEVICE = "/sys/bus/platform/devices/44a20000.rm"

SHELL_MAGIC = 0x44A00000
SHELL_CONTROL = 0x44A00010
SHELL_STATUS = 0x44A00014
CONTROL_RM_RESET = 1 << 2
STATUS_DECOUPLED = 1 << 2
SHELL_MAGIC_VALUE = 0x4C485350

SYSID_COMMIT = 0x4500085C
SYSID_COMMIT_BYTES = 40
SYSID_CLEAN = 0x45000888

RM_MAGIC = 0x44A20000
RM_ABI_VERSION = 0x44A20004
RM_MODULE_ID = 0x44A20008
RM_BUILD_ID = 0x44A20010
RM_MAGIC_VALUE = 0x594B5350

PRELUDE = """
set -e
r() { devmem $1 32; }
w() { devmem $1 32 $2; }
"""


class BoardUnreachable(Exception):
    pass


class LoadFailed(Exception):
    pass


def remote(script, stdin=None):
    """Run a shell script on the board and return its stdout; stdin is optional bytes."""
    try:
        result = subprocess.run(SSH + [PRELUDE + script], input=stdin, capture_output=True,
                                timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise BoardUnreachable(f"timed out after {COMMAND_TIMEOUT} s") from error
    # ssh itself exits 255; anything else is the remote script's status
    if result.returncode == 255:
        raise BoardUnreachable(result.stderr.decode(errors="replace").strip())
    if result.returncode != 0:
        raise LoadFailed(f"remote script failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode(errors="replace")


def read_regs(**addresses):
    """Read 32-bit registers in one round trip; returns {name: value}."""
    out = remote("\n".join(f'echo "{name}=$(r {address})"' for name, address in addresses.items()))
    return {name: int(value, 0) for name, _, value in (line.partition("=") for line in out.splitlines())}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def board_static_id():
    """Return (commit, clean) from the axi_sysid ROM of the running static design."""
    words = remote(f"a={SYSID_COMMIT}; while [ $a -lt {SYSID_COMMIT + SYSID_COMMIT_BYTES} ]; "
                   f"do r $a; a=$((a + 4)); done; r {SYSID_CLEAN}").split()
    text = b"".join(struct.pack("<I", int(word, 16)) for word in words)
    return text[:SYSID_COMMIT_BYTES].decode(errors="replace"), text[SYSID_COMMIT_BYTES:][:1] == b"t"


def check_inputs(manifest, module):
    """Refuse before touching the board if local files differ from the manifest."""
    root = Path(manifest).parent
    entry = json.loads(Path(manifest).read_text())
    if module not in entry["modules"]:
        raise LoadFailed(f"{module} is not in {manifest}")
    rm = entry["modules"][module]
    if not rm.get("overlay"):
        raise LoadFailed(f"{module} has no overlay in the manifest")
    files = {}
    for kind in ("partial", "overlay"):
        path = root / rm[kind]
        if sha256(path) != rm[f"{kind}_sha256"]:
            raise LoadFailed(f"{path} does not match its manifest hash")
        files[kind] = path
    return entry["static"], rm, files


def upload(path, name):
    """Copy one file to /lib/firmware and confirm its hash on the board."""
    out = remote(f"cat > {FIRMWARE_DIR}/{name}; sha256sum {FIRMWARE_DIR}/{name}",
                 stdin=path.read_bytes())
    if out.split()[0] != sha256(path):
        raise LoadFailed(f"{name} arrived on the board with a different hash")


def remove_current_overlay():
    """Remove the RM overlay applied earlier, if any.

    A slot whose apply failed must not be removed: rmdir of it faults this
    kernel. Such a slot has no RM device, so it is refused and a reset is needed.
    """
    out = remote(f"if [ -d {OVERLAY_SLOT} ]; then if [ -e {RM_DEVICE} ]; then echo applied; "
                 f"else echo failed; fi; else echo none; fi").strip()
    if out == "failed":
        raise LoadFailed("an earlier RM overlay failed to apply; reset the board before loading")
    if out == "applied":
        remote(f"w {SHELL_CONTROL} {CONTROL_RM_RESET}\nrmdir {OVERLAY_SLOT}")


def apply_overlay(overlay_name):
    """Apply the RM overlay with the manager's partial flag set, then clear the flag.

    Returns the seconds the apply took on the board, at the 10 ms step of /proc/uptime.

    A kernel without patch 0002 ignores partial-fpga-config and takes the sysfs
    flag instead: there a load with the flag at 0 erases the whole PL.
    """
    out = remote(f"""
w {SHELL_CONTROL} {CONTROL_RM_RESET}
echo 1 > {MANAGER_FLAGS}
if [ "$(cat {MANAGER_FLAGS})" != "1" ]; then echo 0 > {MANAGER_FLAGS}; echo "refused=flag"; exit 0; fi
n=$(dmesg | wc -l)
mkdir {OVERLAY_SLOT}
echo "start=$(cut -d' ' -f1 /proc/uptime)"
if cat {FIRMWARE_DIR}/{overlay_name} > {OVERLAY_SLOT}/dtbo; then echo "apply=ok"; else echo "apply=failed"; fi
echo "end=$(cut -d' ' -f1 /proc/uptime)"
echo 0 > {MANAGER_FLAGS}
echo "state=$(cat {MANAGER_STATE})"
[ -e {RM_DEVICE} ] && echo "device=present" || echo "device=missing"
dmesg | tail -n +$((n + 1)) | sed 's/^/log=/'
""")
    result = {}
    log = []
    for line in out.splitlines():
        name, _, value = line.partition("=")
        if name == "log":
            log.append(value)
        else:
            result[name] = value
    if result.get("refused") == "flag":
        raise LoadFailed(f"{MANAGER_FLAGS} did not read back 1; nothing was loaded")
    if result.get("apply") != "ok" or result.get("state") != "operating" or result.get("device") != "present":
        detail = "; ".join(log) or "no kernel messages"
        raise LoadFailed(f"load failed (apply {result.get('apply')}, manager {result.get('state')}, "
                         f"RM device {result.get('device')}): {detail}. Reset the board before retrying")
    return float(result["end"]) - float(result["start"])


def check_identity(rm):
    """Release the RM, compare its identity registers with the manifest, then park it in reset."""
    if read_regs(magic=SHELL_MAGIC)["magic"] != SHELL_MAGIC_VALUE:
        raise LoadFailed("the static shell stopped answering after the load")
    remote(f"w {SHELL_CONTROL} 0")
    if read_regs(status=SHELL_STATUS)["status"] & STATUS_DECOUPLED:
        raise LoadFailed("RM still decoupled after releasing RM_RESET")
    regs = read_regs(magic=RM_MAGIC, abi=RM_ABI_VERSION, module=RM_MODULE_ID, build=RM_BUILD_ID)
    remote(f"w {SHELL_CONTROL} {CONTROL_RM_RESET}")
    major, minor = (int(part) for part in rm["rm_abi"].split("."))
    expected = {"magic": RM_MAGIC_VALUE, "abi": major << 8 | minor, "module": rm["module_id"],
                "build": int(rm["build_id"], 16)}
    problems = [f"RM {name} is {regs[name]:#x}, expected {value:#x}"
                for name, value in expected.items() if regs[name] != value]
    if problems:
        raise LoadFailed("; ".join(problems))
    return regs


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("module", help="module name as listed in the manifest, e.g. null_v1")
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST,
                        help="DFX manifest (default build/dfx/manifest.json)")
    args = parser.parse_args()

    try:
        static, rm, files = check_inputs(args.manifest, args.module)
        commit, clean = board_static_id()
        if commit != static["commit"] or clean != static["clean"]:
            raise LoadFailed(f"board static build is {commit[:8]} (clean {clean}), manifest "
                             f"expects {static['commit'][:8]} (clean {static['clean']})")
        upload(files["partial"], files["partial"].name)
        upload(files["overlay"], files["overlay"].name)
        remove_current_overlay()
        load_seconds = apply_overlay(files["overlay"].name)
        regs = check_identity(rm)
    except BoardUnreachable as error:
        print(f"load-rm: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2
    except LoadFailed as error:
        print(f"load-rm: {error}", file=sys.stderr)
        return 1
    print(f"load-rm: {args.module} loaded on {HOST}: module {regs['module']}, "
          f"BUILD_ID {regs['build']:08x}, static {commit[:8]}, load {load_seconds:.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
