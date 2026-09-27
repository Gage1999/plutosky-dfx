#!/usr/bin/env python3
"""Archive Pluto's mounted SD boot files over SSH; never modify the board."""

import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
HOST = os.environ.get("PLUTO_HOST", "pluto")
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", ROOT / "backups"))
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]


def remote(command):
    return subprocess.check_output(SSH + [command])


def card_mountpoint(mounts):
    """Return where /dev/mmcblk0p1 is mounted as vfat, from /proc/mounts text.

    Raises if the card is not mounted, so the run cannot silently archive the
    RAM filesystem in its place.
    """
    for line in mounts.splitlines():
        fields = line.split()
        if fields[:1] == ["/dev/mmcblk0p1"] and fields[2:3] == ["vfat"]:
            return fields[1]
    raise RuntimeError(
        "/dev/mmcblk0p1 is not mounted as vfat on the board. Mount it first, "
        "for example: ssh pluto mount /dev/mmcblk0p1 /mnt")


def selected_boot_files(uenv):
    """Return the boot filenames uEnv.txt selects, as archive-relative names.

    Reads boot_image, kernel_image, devicetree_image and ramdisk_image so the
    guard follows the card instead of a hardcoded list. Raises if any selector
    is missing rather than narrowing the guard to whatever is left.
    """
    values = {}
    for line in uenv.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()
    keys = ("boot_image", "kernel_image", "devicetree_image", "ramdisk_image")
    missing = [key for key in keys if not values.get(key)]
    if missing:
        raise RuntimeError(f"uEnv.txt selects no {', '.join(missing)}")
    return {"./" + values[key] for key in keys}


def inventory(mount):
    raw = remote(f"cd {shlex.quote(mount)} && find . -type f -exec sha256sum {{}} \\;")
    files = {}
    for line in raw.decode().splitlines():
        digest, name = line.split("  ", 1)
        if len(digest) != 64 or not name.startswith("./") or name in files:
            raise RuntimeError("Unexpected remote checksum manifest")
        files[name] = digest
    return dict(sorted(files.items()))


def main():
    mounts = remote("cat /proc/mounts").decode()
    mount = card_mountpoint(mounts)
    before = inventory(mount)
    if "./uEnv.txt" not in before:
        raise RuntimeError("No uEnv.txt on the card; inspect it before archiving")
    uenv = remote(f"cat {shlex.quote(mount)}/uEnv.txt").decode(errors="replace")
    required = selected_boot_files(uenv) | {"./uEnv.txt"}
    missing = sorted(required - set(before))
    if missing:
        raise RuntimeError(f"uEnv.txt selects missing files: {', '.join(missing)}")

    parent = BACKUP_DIR / "pluto-sd"
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshot = Path(tempfile.mkdtemp(prefix=stamp + "-", dir=parent))
    archive = snapshot / "sd-files.tar"
    print(f"Snapshot: {snapshot}", flush=True)
    (snapshot / "STATUS").write_text("INCOMPLETE: do not use for cleanup\n")
    (snapshot / "mounts.txt").write_text(mounts)
    (snapshot / "runtime.txt").write_bytes(remote("uname -a; cat /proc/cmdline"))
    with archive.open("xb") as output:
        subprocess.run(SSH + [f"cd {shlex.quote(mount)} && tar cf - ."],
                       stdout=output, check=True)

    archived = {}
    with tarfile.open(archive, "r:") as contents:
        for member in contents:
            if member.isdir():
                continue
            if not member.isfile() or member.name in archived:
                raise RuntimeError(f"Unexpected archive member: {member.name}")
            with contents.extractfile(member) as payload:
                digest = hashlib.sha256()
                for block in iter(lambda: payload.read(1024 * 1024), b""):
                    digest.update(block)
            archived[member.name] = digest.hexdigest()
    if archived != before or inventory(mount) != before:
        raise RuntimeError("Archive mismatch or card changed during backup")

    (snapshot / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in before.items()))
    with archive.open("rb") as payload:
        digest = hashlib.sha256()
        for block in iter(lambda: payload.read(1024 * 1024), b""):
            digest.update(block)
    (snapshot / "ARCHIVE.sha256").write_text(f"{digest.hexdigest()}  sd-files.tar\n")
    (snapshot / "manifest.json").write_text(json.dumps({
        "created_utc": stamp, "host": HOST, "device": "/dev/mmcblk0p1",
        "mount": mount, "kind": "file backup, not a raw disk or QSPI image",
        "selected": sorted(required), "files": before,
        "archive_sha256": digest.hexdigest(),
    }, indent=2) + "\n")
    (snapshot / "STATUS").write_text("VERIFIED: archive and before/after remote hashes match\n")
    print(f"VERIFIED: {len(before)} files, {len(required)} selected by uEnv.txt; "
          f"{archive.stat().st_size} archive bytes")


if __name__ == "__main__":
    main()
