#!/usr/bin/env python3
"""Put the SSH files for the SD card into the bundle folder.

Writes authorized_keys from the user's public keys, and ssh_host_key from the
board's host key. That key is made once and kept outside the build folder, so
the board stays the same machine to every PC that knows it.
"""

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SAVED_HOST_KEY = ROOT / ".board_host_key"
APPLIANCE_CONF = ROOT / "sw/rootfs/board/plutosky/rootfs-overlay/etc/plutosky.conf"


def read_public_key(path):
    """Return the key line of a public key file; raises for anything else."""
    if not path.is_file():
        raise RuntimeError(f"no file {path}; check SSH_PUBLIC_KEY in .env, or make a key with ssh-keygen")
    text = path.read_text(errors="replace").strip()
    if "PRIVATE KEY" in text:
        raise RuntimeError(f"{path} is a private key; SSH_PUBLIC_KEY must name the .pub file")
    if len(text.splitlines()) != 1 or " AAAA" not in text:
        raise RuntimeError(f"{path} is not an SSH public key")
    return text


def login_keys():
    """Return the key lines of every file SSH_PUBLIC_KEY names, or an empty list when it is unset."""
    setting = os.environ.get("SSH_PUBLIC_KEY", "").strip()
    # one path may hold spaces without quotes
    names = [setting] if Path(setting).expanduser().is_file() else shlex.split(setting)
    return [read_public_key(Path(name).expanduser().absolute()) for name in names]


def require_keygen():
    if not SAVED_HOST_KEY.exists() and not shutil.which("ssh-keygen"):
        raise RuntimeError("ssh-keygen not found; install openssh-client")


def host_key():
    """Return the board's private host key, making it on the first run."""
    if not SAVED_HOST_KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "plutosky", "-f", SAVED_HOST_KEY],
                       stdin=subprocess.DEVNULL, check=True)
        # the public half can be had from the private one
        SAVED_HOST_KEY.with_name(SAVED_HOST_KEY.name + ".pub").unlink()
        print(f"ssh-setup: made the board's host key, kept in {SAVED_HOST_KEY.name}")
    # a copy taken from the card comes with open permissions
    SAVED_HOST_KEY.chmod(0o600)
    return SAVED_HOST_KEY.read_text()


def board_address():
    for line in APPLIANCE_CONF.read_text().splitlines():
        if line.startswith("USB_ADDRESS="):
            return line.partition("=")[2].strip()
    raise RuntimeError(f"no USB_ADDRESS in {APPLIANCE_CONF}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="the folder that holds the files for the SD card")
    parser.add_argument("--optional", action="store_true", help="do nothing when SSH_PUBLIC_KEY is unset")
    parser.add_argument("--check", action="store_true", help="only check the settings, write nothing")
    args = parser.parse_args()

    keys = login_keys()
    if not keys:
        if args.optional:
            if not args.check:
                print("ssh-setup: SSH_PUBLIC_KEY is not set in .env, so the card gets no SSH login")
            return
        raise RuntimeError("set SSH_PUBLIC_KEY in .env to the path of your public key, "
                           "such as ~/.ssh/id_ed25519.pub; ssh-keygen makes one")
    require_keygen()
    if args.check:
        return

    args.folder.mkdir(parents=True, exist_ok=True)
    (args.folder / "authorized_keys").write_text("\n".join(keys) + "\n")
    private = args.folder / "ssh_host_key"
    private.unlink(missing_ok=True)
    private.touch(mode=0o600)
    private.write_text(host_key())
    print(f"ssh-setup: authorized_keys ({len(keys)} login key(s)) and ssh_host_key are in {args.folder}\n"
          f"ssh-setup: with them on the card, connect with ssh root@{board_address()}\n"
          "ssh-setup: ssh_host_key is private, so do not share this folder with it inside")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"ssh-setup: {error}")
