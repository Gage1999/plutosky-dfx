#!/usr/bin/env python3
"""Copy the device service to the board over SSH and start it.

Stops a running service, replaces the install directory in the board's RAM
root filesystem with the binary, the DFX manifest with the files it names and
an optional UI bundle, checks every hash on the board, then starts the service
and waits for its status reply. The service listens on the board address the
SSH connection arrived at, and on the board's loopback.
With --stop it only stops the service. With --attach it installs nothing and
records the URL of the service the board's root filesystem started at boot.
Exit status: 0 running and answering, 1 refused or failed, 2 board not reachable.
"""

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
COMMAND_TIMEOUT = 120
START_TIMEOUT = 15

INSTALL_DIR = "/opt/plutosky"
PID_FILE = "/var/run/plutosky-service.pid"
KEEPER_PID_FILE = "/var/run/plutosky-keeper.pid"
LOG_FILE = "/var/log/plutosky-service.log"
BINARY_NAME = "plutosky-service"
BOARD_SETTINGS = "/etc/plutosky.conf"


class BoardUnreachable(Exception):
    pass


class DeployFailed(Exception):
    pass


def remote(script, stdin=None):
    """Run a shell script on the board and return its stdout; stdin is optional bytes."""
    try:
        result = subprocess.run(SSH + ["set -e\n" + script], input=stdin, capture_output=True,
                                timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise BoardUnreachable(f"timed out after {COMMAND_TIMEOUT} s") from error
    # ssh itself exits 255; anything else is the remote script's status
    if result.returncode == 255:
        raise BoardUnreachable(result.stderr.decode(errors="replace").strip())
    if result.returncode != 0:
        raise DeployFailed(f"remote script failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode(errors="replace")


def collect_files(binary, manifest_path, ui_dir):
    """Return {path below the install directory: local path}, refusing files that differ from the manifest."""
    files = {f"bin/{BINARY_NAME}": binary, "dfx/manifest.json": manifest_path}
    manifest = json.loads(manifest_path.read_text())
    for name, module in manifest["modules"].items():
        for kind in ("partial", "overlay"):
            path = manifest_path.parent / module[kind]
            if hashlib.sha256(path.read_bytes()).hexdigest() != module[f"{kind}_sha256"]:
                raise DeployFailed(f"{path} does not match the manifest hash for {name}")
            files[f"dfx/{module[kind]}"] = path
    if ui_dir:
        for path in sorted(ui_dir.rglob("*")):
            if path.is_file():
                files[f"ui/{path.relative_to(ui_dir).as_posix()}"] = path
    return files


def make_archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, path in files.items():
            info = archive.gettarinfo(str(path), arcname=name)
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            with open(path, "rb") as source:
                archive.addfile(info, source)
    return buffer.getvalue()


def stop_service():
    """Stop the service named in the PID file and wait for it to exit; returns whether one was running.

    The boot script's keeper goes first: it would start the boot service again beside a deployed one.
    """
    out = remote(f"""
if [ -f {KEEPER_PID_FILE} ]; then
    kill $(cat {KEEPER_PID_FILE}) 2>/dev/null || true
    rm -f {KEEPER_PID_FILE}
fi
if [ -f {PID_FILE} ] && [ -d /proc/$(cat {PID_FILE}) ]; then
    pid=$(cat {PID_FILE})
    kill $pid
    n=0
    while [ -d /proc/$pid ] && [ $n -lt 50 ]; do sleep 0.1; n=$((n + 1)); done
    if [ -d /proc/$pid ]; then echo stuck; else echo stopped; fi
else
    echo none
fi
rm -f {PID_FILE}
""").strip()
    if out == "stuck":
        raise DeployFailed("the running service did not exit within 5 s of SIGTERM")
    return out == "stopped"


def install(files):
    """Replace the install directory with the given files and compare every hash on the board."""
    remote(f"rm -rf {INSTALL_DIR}; mkdir -p {INSTALL_DIR}; tar -x -C {INSTALL_DIR}", stdin=make_archive(files))
    out = remote(f"cd {INSTALL_DIR}; sha256sum " + " ".join(f"'{name}'" for name in files))
    on_board = {name: digest for digest, name in (line.split(None, 1) for line in out.splitlines())}
    for name, path in files.items():
        if on_board.get(name) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise DeployFailed(f"{name} arrived on the board with a different hash")


def start_service(port, has_ui):
    """Start the service in the background and return the base URL it answers on."""
    arguments = f"--dfx-manifest {INSTALL_DIR}/dfx/manifest.json"
    if has_ui:
        arguments += f" --ui-dir {INSTALL_DIR}/ui"
    # the third field of SSH_CONNECTION is the board address this session reached
    address = remote(f"""
address=$(echo "$SSH_CONNECTION" | cut -d' ' -f3)
[ -n "$address" ] || {{ echo "no SSH_CONNECTION on the board" >&2; exit 1; }}
case "$address" in *:*) address="[$address]";; esac
start-stop-daemon -S -b -m -p {PID_FILE} -x /bin/sh -- -c \\
    "exec {INSTALL_DIR}/bin/{BINARY_NAME} {arguments} --listen $address:{port},127.0.0.1:{port} >> {LOG_FILE} 2>&1"
echo "$address"
""").strip()
    return f"http://{address}:{port}"


def boot_service_url():
    """Return the base URL of the service started at boot, from the board's own settings file."""
    address, port = remote(f"""
. {BOARD_SETTINGS}
[ -d /proc/$(cat {PID_FILE} 2>/dev/null || echo none) ] || {{ echo "no service is running" >&2; exit 1; }}
echo $USB_ADDRESS $SERVICE_PORT
""").split()
    return f"http://{address}" + ("" if port == "80" else f":{port}")


def wait_until_up(url):
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + "/api/v1/status", timeout=2) as reply:
                status = json.loads(reply.read())
            # the service loads its default profile right after it starts
            if status["dfx"]["state"] != "SWITCHING":
                return status
            time.sleep(0.1)
        except urllib.error.HTTPError as error:
            raise DeployFailed(f"the service answers status with HTTP {error.code}; see {LOG_FILE}") from error
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.25)
    log = remote(f"tail -n 5 {LOG_FILE} 2>/dev/null || true").strip()
    raise DeployFailed(f"the service did not answer on {url} within {START_TIMEOUT} s"
                       + (f"; last log lines: {log}" if log else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--binary", type=Path, help="cross-built service binary")
    parser.add_argument("--dfx-manifest", type=Path, help="DFX manifest; the files it names are copied with it")
    parser.add_argument("--ui-dir", type=Path, help="UI bundle directory to install and serve")
    parser.add_argument("--port", type=int, default=8080, help="port the service listens on (default 8080)")
    parser.add_argument("--url-file", type=Path, help="write the service's base URL to this file")
    parser.add_argument("--stop", action="store_true", help="stop the service and do nothing else")
    parser.add_argument("--attach", action="store_true",
                        help="install nothing; record the URL of the service started at boot")
    arguments = parser.parse_args()
    if not (arguments.stop or arguments.attach) and not (arguments.binary and arguments.dfx_manifest):
        parser.error("--binary and --dfx-manifest are required unless --stop or --attach is given")

    try:
        if arguments.stop:
            print(f"deploy: {'stopped the service' if stop_service() else 'no service was running'} on {HOST}")
            return 0
        if arguments.attach:
            files = {}
            url = boot_service_url()
        else:
            files = collect_files(arguments.binary, arguments.dfx_manifest, arguments.ui_dir)
            stop_service()
            install(files)
            url = start_service(arguments.port, bool(arguments.ui_dir))
        status = wait_until_up(url)
    except BoardUnreachable as error:
        print(f"deploy: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2
    except (DeployFailed, OSError, KeyError, ValueError) as error:
        print(f"deploy: {error}", file=sys.stderr)
        return 1
    if arguments.url_file:
        arguments.url_file.write_text(url + "\n")
    module = status.get("module") or {}
    print(f"deploy: service {status['service']['build_id']} running on {HOST} at {url}: "
          f"static {status['firmware']['static_commit'][:8]}, "
          f"module {module.get('profile') or 'none answering'}, state {status['dfx']['state']}, "
          f"{len(files)} files installed")
    error = status["dfx"].get("last_error")
    if error:
        print(f"deploy: the default profile did not load: {error['stage']}: {error['message']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
