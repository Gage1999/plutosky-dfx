#!/usr/bin/env python3
"""Archive Pluto's SD boot files over SSH; never modify the board.

Uses the card where it is already mounted, otherwise mounts it read-only for
the run and unmounts it afterwards.
"""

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
# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR") or ROOT / "backups")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
CARD_DEVICE = "/dev/mmcblk0p1"
AUTO_MOUNT_POINT = "/tmp/pluto-sd-backup"
# a flash writes each file under this suffix first; after a power cut such a file can be unreadable
STAGING_SUFFIX = ".new"


def remote(command):
    return subprocess.check_output(SSH + [command])


def card_mountpoint(mounts):
    """Return where the card is mounted as vfat, from /proc/mounts text, or None."""
    for line in mounts.splitlines():
        fields = line.split()
        if fields[:1] == [CARD_DEVICE] and fields[2:3] == ["vfat"]:
            return fields[1]
    return None


def mount_card():
    """Return (/proc/mounts text, card mountpoint, whether this run mounted it).

    Mounts the card read-only at AUTO_MOUNT_POINT if it is not mounted yet.
    Raises if it still does not appear as vfat, so the run cannot silently
    archive the RAM filesystem in its place.
    """
    mounts = remote("cat /proc/mounts").decode()
    mount = card_mountpoint(mounts)
    if mount:
        return mounts, mount, False
    print(f"Mounting {CARD_DEVICE} read-only at {AUTO_MOUNT_POINT}", flush=True)
    remote(f"mkdir -p {AUTO_MOUNT_POINT} && "
           f"mount -t vfat -o ro {CARD_DEVICE} {AUTO_MOUNT_POINT}")
    mounts = remote("cat /proc/mounts").decode()
    mount = card_mountpoint(mounts)
    if mount != AUTO_MOUNT_POINT:
        raise RuntimeError(f"{CARD_DEVICE} did not appear as vfat at {AUTO_MOUNT_POINT}")
    return mounts, mount, True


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


def staged_files(mount):
    """Return the names of files an interrupted flash left on the card."""
    return [line[2:] for line in remote(f"cd {shlex.quote(mount)} && find . -type f -name '*{STAGING_SUFFIX}'").decode().splitlines()]


def inventory(mount, with_staged=False):
    """Return {name: sha256} of the card's files, without those an interrupted flash left unless asked."""
    skip = "" if with_staged else f"! -name '*{STAGING_SUFFIX}' "
    raw = remote(f"cd {shlex.quote(mount)} && find . -type f {skip}-exec sha256sum {{}} \\;")
    files = {}
    for line in raw.decode().splitlines():
        digest, name = line.split("  ", 1)
        if len(digest) != 64 or not name.startswith("./") or name in files:
            raise RuntimeError("Unexpected remote checksum manifest")
        files[name] = digest
    return dict(sorted(files.items()))


def snapshot_card(mounts, mount):
    """Archive the card mounted at mount into a new verified snapshot directory.

    Returns the snapshot directory; raises unless the archive is verified.
    """
    staged = staged_files(mount)
    if staged:
        print(f"Leaving out {len(staged)} files of an interrupted flash: {', '.join(staged)}", flush=True)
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
        subprocess.run(SSH + [f"cd {shlex.quote(mount)} && tar cf - {' '.join(map(shlex.quote, before))}"],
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
        "created_utc": stamp, "host": HOST, "device": CARD_DEVICE,
        "mount": mount, "kind": "file backup, not a raw disk or QSPI image",
        "selected": sorted(required), "files": before,
        "archive_sha256": digest.hexdigest(),
    }, indent=2) + "\n")
    (snapshot / "STATUS").write_text("VERIFIED: archive and before/after remote hashes match\n")
    print(f"VERIFIED: {len(before)} files, {len(required)} selected by uEnv.txt; "
          f"{archive.stat().st_size} archive bytes")
    return snapshot


def main():
    """Take one verified snapshot of the card and return its directory."""
    mounts, mount, mounted_here = mount_card()
    try:
        return snapshot_card(mounts, mount)
    finally:
        # only undo a mount this run made; a card mounted by hand stays mounted
        if mounted_here:
            remote(f"umount {AUTO_MOUNT_POINT}")
            print(f"Unmounted {AUTO_MOUNT_POINT}")


if __name__ == "__main__":
    main()
