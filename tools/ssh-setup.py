#!/usr/bin/env python3
"""Prepare SSH access to the board: files for the SD card and settings for this PC.

Writes board-ssh/ and nothing else. The board's host key is made once and kept,
so the board stays the same machine to every PC that knows it.
"""

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "board-ssh"
CARD = OUTPUT / "card"
APPLIANCE_CONF = ROOT / "sw/rootfs/board/plutosky/rootfs-overlay/etc/plutosky.conf"
# the name known_hosts files the board under, independent of its address
HOST_KEY_NAME = "plutosky"


def read_public_key():
    """Return (path, key line) of the user's public key; raises for anything else."""
    setting = os.environ.get("SSH_PUBLIC_KEY")
    if not setting:
        raise RuntimeError("set SSH_PUBLIC_KEY in .env to the path of your public key, "
                           "such as ~/.ssh/id_ed25519.pub; ssh-keygen makes one")
    path = Path(setting).expanduser().absolute()
    if not path.is_file():
        raise RuntimeError(f"no file {path}; check SSH_PUBLIC_KEY in .env")
    text = path.read_text(errors="replace").strip()
    if "PRIVATE KEY" in text:
        raise RuntimeError(f"{path} is a private key; SSH_PUBLIC_KEY must name the .pub file")
    if len(text.splitlines()) != 1 or " AAAA" not in text:
        raise RuntimeError(f"{path} is not an SSH public key")
    return path, text


def add_login_key(key):
    """Add the key to the card's list, keeping keys already there."""
    path = CARD / "authorized_keys"
    lines = path.read_text().splitlines() if path.exists() else []
    blob = key.split(" AAAA", 1)[1].split()[0]
    if not any(f" AAAA{blob}" in line for line in lines):
        lines.append(key)
        path.write_text("\n".join(lines) + "\n")
    return sum(" AAAA" in line for line in lines)


def host_public_key():
    """Return the board's public host key, making the key pair on the first run."""
    path = CARD / "ssh_host_key"
    if not path.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", HOST_KEY_NAME, "-f", path],
                       stdin=subprocess.DEVNULL, check=True)
        # the card needs only the private half
        path.with_suffix(".pub").unlink()
    public = subprocess.check_output(["ssh-keygen", "-y", "-f", path], stdin=subprocess.DEVNULL, text=True)
    return " ".join(public.split()[:2])


def board_address():
    for line in APPLIANCE_CONF.read_text().splitlines():
        if line.startswith("USB_ADDRESS="):
            return line.partition("=")[2].strip()
    raise RuntimeError(f"no USB_ADDRESS in {APPLIANCE_CONF}")


def write_client_config(public_key, host_key):
    """Write known_hosts and an SSH config block for the name PLUTO_HOST uses."""
    known_hosts = OUTPUT / "known_hosts"
    known_hosts.write_text(f"{HOST_KEY_NAME} {host_key}\n")
    host = (os.environ.get("PLUTO_HOST") or "pluto").rpartition("@")[2]
    # with only the .pub file here, ssh takes the private key from its agent
    private_key = public_key.with_suffix("")
    identity = private_key if public_key.suffix == ".pub" and private_key.is_file() else public_key
    (OUTPUT / "config").write_text(
        f"Host {host}\n"
        f"    HostName {board_address()}\n"
        "    User root\n"
        f'    IdentityFile "{identity}"\n'
        "    IdentitiesOnly yes\n"
        f"    HostKeyAlias {HOST_KEY_NAME}\n"
        f'    UserKnownHostsFile "{known_hosts}"\n'
        "    StrictHostKeyChecking yes\n")
    return host


def main():
    public_key, key = read_public_key()
    OUTPUT.mkdir(mode=0o700, exist_ok=True)
    CARD.mkdir(exist_ok=True)
    count = add_login_key(key)
    host = write_client_config(public_key, host_public_key())
    print(f"1. Copy both files in {CARD} to the SD card ({count} login key(s))\n"
          f"2. Add this line at the top of ~/.ssh/config:\n"
          f'   Include "{OUTPUT / "config"}"\n'
          f"3. Start the board with that card and run: ssh {host}\n"
          "ssh_host_key is private and belongs to one board: never publish it or put it on another")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"ssh-setup: {error}")
