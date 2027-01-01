#!/usr/bin/env python3
"""Replace the contents of Pluto's SD card with the bundle in build/sd, over SSH.

Takes a verified backup first, asks for confirmation, then writes the bundle
so the card holds exactly the bundle files, their manifest and the SSH files.
An SSH file that build/sd lacks stays as it is on the card. Does not reboot the
board.
"""

import argparse
import hashlib
import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUNDLE_DIR = ROOT / "build" / "sd"
FLASH_MOUNT_POINT = "/tmp/pluto-sd-flash"
# not in the manifest; deleting them from the card could lock the user out at the next boot
SSH_FILES = ("authorized_keys", "ssh_host_key")

# the backup tool's filename has a hyphen, so it is loaded by path
_spec = importlib.util.spec_from_file_location("backup_pluto_sd", ROOT / "tools" / "backup-pluto-sd.py")
backup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup)
remote = backup.remote
STAGING_SUFFIX = backup.STAGING_SUFFIX


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as payload:
        for block in iter(lambda: payload.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_bundle():
    """Return ({name: sha256} of every file to write, revision), with manifest.json and any SSH files.

    Raises unless build/sd matches its manifest, SSH files aside, uEnv.txt selects only
    bundle files, and the manifest was written from the current, clean revision.
    """
    manifest_path = BUNDLE_DIR / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"no {manifest_path}; run make bundle first")
    manifest = json.loads(manifest_path.read_text())
    present = {p.name for p in BUNDLE_DIR.iterdir() if p.is_file()} - {"manifest.json", *SSH_FILES}
    if present != set(manifest["files"]):
        raise RuntimeError(f"build/sd does not match its manifest: {sorted(present ^ set(manifest['files']))}")
    for name, expected in manifest["files"].items():
        if sha256(BUNDLE_DIR / name) != expected:
            raise RuntimeError(f"{name} changed since make bundle wrote the manifest")

    selected = backup.selected_boot_files((BUNDLE_DIR / "uEnv.txt").read_text())
    missing = sorted(name[2:] for name in selected if name[2:] not in manifest["files"])
    if missing:
        raise RuntimeError(f"uEnv.txt selects files not in the bundle: {', '.join(missing)}")

    revision = subprocess.check_output(["git", "describe", "--always", "--dirty"],
                                       cwd=ROOT, text=True).strip()
    if manifest["repo"].endswith("-dirty"):
        raise RuntimeError(f"bundle was built from uncommitted changes ({manifest['repo']}); "
                           "commit, then run make bundle")
    if manifest["repo"] != revision:
        raise RuntimeError(f"bundle was built at {manifest['repo']}, the checkout is {revision}; "
                           "run make bundle")

    files = dict(manifest["files"])
    files["manifest.json"] = sha256(manifest_path)
    files |= {name: sha256(BUNDLE_DIR / name) for name in SSH_FILES if (BUNDLE_DIR / name).is_file()}
    return files, manifest["repo"]


def is_kept(name, bundle_files):
    """Whether a flash leaves this card file alone; FAT names ignore case."""
    return name.lower() in SSH_FILES and name.lower() not in bundle_files


def describe_changes(card_files, bundle_files):
    """Print what the flash deletes, replaces, adds and keeps unchanged."""
    card = {name[2:]: digest for name, digest in card_files.items()}
    rows = []
    for name in sorted(set(card) | set(bundle_files)):
        if name not in bundle_files:
            rows.append(("keep" if is_kept(name, bundle_files) else "delete", name))
        elif name not in card:
            rows.append(("add", name))
        elif card[name] != bundle_files[name]:
            rows.append(("replace", name))
        else:
            rows.append(("same", name))
    for action, name in rows:
        print(f"  {action:8} {name}")


def confirm(assume_yes):
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise RuntimeError("no terminal to confirm on; pass --yes to flash without a prompt")
    answer = input("Replace the files on the card with this bundle? Type yes to continue: ")
    if answer.strip() != "yes":
        raise RuntimeError("not confirmed; the card is unchanged")


def card_hashes(mount, names):
    """Return {name: sha256} read back from the card, bypassing the page cache."""
    remote("sync && echo 3 > /proc/sys/vm/drop_caches")
    paths = " ".join(shlex.quote(f"{mount}/{name}") for name in names)
    hashes = {}
    for line in remote(f"sha256sum {paths}").decode().splitlines():
        digest, path = line.split("  ", 1)
        hashes[path[len(mount) + 1:]] = digest
    return hashes


def release_card():
    """Unmount the card where an interrupted flash left it mounted; raises if it is mounted anywhere else."""
    mount = backup.card_mountpoint(remote("cat /proc/mounts").decode())
    if mount == FLASH_MOUNT_POINT:
        print("Unmounting the card, left mounted by an interrupted flash", flush=True)
        remote(f"umount {FLASH_MOUNT_POINT}")
    elif mount:
        raise RuntimeError(f"{backup.CARD_DEVICE} is mounted; unmount it so flashing owns the mount")


def clear_staged():
    """Delete what an interrupted flash left on the card, in a mount of its own."""
    # a power cut can leave files without their data: by default FAT goes read-only when one is deleted
    remote(f"mkdir -p {FLASH_MOUNT_POINT} && "
           f"mount -t vfat -o rw,errors=continue {backup.CARD_DEVICE} {FLASH_MOUNT_POINT}")
    try:
        staged = backup.staged_files(FLASH_MOUNT_POINT)
        if staged:
            print(f"Deleting {len(staged)} files of an interrupted flash", flush=True)
            remote(f"cd {FLASH_MOUNT_POINT} && rm -f {' '.join(map(shlex.quote, staged))} && sync")
    finally:
        remote(f"umount {FLASH_MOUNT_POINT}")


def write_card(mount, bundle_files):
    """Stage, verify and switch the bundle onto the card mounted read-write at mount."""
    needed_kib = sum((BUNDLE_DIR / name).stat().st_size for name in bundle_files) // 1024 + 1
    free_kib = int(remote(f"df -k {mount} | tail -1").split()[3])
    if free_kib < needed_kib:
        raise RuntimeError(f"card has {free_kib} KiB free, staging needs {needed_kib} KiB")

    staged = {name + STAGING_SUFFIX: digest for name, digest in bundle_files.items()}
    for name in bundle_files:
        print(f"Uploading {name}", flush=True)
        with open(BUNDLE_DIR / name, "rb") as payload:
            subprocess.run(backup.SSH + [f"cat > {shlex.quote(f'{mount}/{name}{STAGING_SUFFIX}')}"],
                           stdin=payload, check=True)
    if card_hashes(mount, staged) != staged:
        raise RuntimeError("staged files do not match the bundle on read-back")

    # uEnv.txt is the switch point between old and new kernel and tree,
    # BOOT.bin goes last so a cut before it still boots the old bitstream
    order = [n for n in bundle_files if n not in ("uEnv.txt", "BOOT.bin", "manifest.json")]
    order += ["uEnv.txt", "BOOT.bin", "manifest.json"]
    for name in order:
        target = shlex.quote(f"{mount}/{name}")
        remote(f"mv -f {target}{STAGING_SUFFIX} {target} && sync")

    # FAT ignores case: deleting BOOT.BIN would delete the BOOT.bin just written
    written = {name.lower() for name in bundle_files}
    listing = remote(f"find {shlex.quote(mount)} -mindepth 1 -maxdepth 1").decode().splitlines()
    for path in listing:
        name = path[len(mount) + 1:]
        if name.lower() in written or is_kept(name, bundle_files):
            continue
        print(f"Deleting {name}", flush=True)
        remote(f"rm -rf {shlex.quote(path)}")
    remote("sync")


def verify_card(bundle_files, kept_files):
    """Remount read-only and require the card to hold exactly the bundle and the kept files."""
    remote(f"mount -t vfat -o ro {backup.CARD_DEVICE} {FLASH_MOUNT_POINT}")
    try:
        found = backup.inventory(FLASH_MOUNT_POINT, with_staged=True)
    finally:
        remote(f"umount {FLASH_MOUNT_POINT}")
    expected = kept_files | {f"./{name}": digest for name, digest in bundle_files.items()}
    if {name.lower(): digest for name, digest in found.items()} != \
            {name.lower(): digest for name, digest in expected.items()}:
        raise RuntimeError("card contents differ from the bundle after remount")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--yes", action="store_true",
                        help="skip the confirmation prompt")
    args = parser.parse_args()

    bundle_files, revision = check_bundle()
    print(f"Bundle {revision}: {len(bundle_files)} files in {BUNDLE_DIR}")

    release_card()
    snapshot = backup.main()
    card_files = json.loads((snapshot / "manifest.json").read_text())["files"]
    print(f"Card changes, backup in {snapshot}:")
    describe_changes(card_files, bundle_files)
    kept_files = {name: digest for name, digest in card_files.items() if is_kept(name[2:], bundle_files)}
    confirm(args.yes)

    clear_staged()
    remote(f"mkdir -p {FLASH_MOUNT_POINT} && "
           f"mount -t vfat -o rw {backup.CARD_DEVICE} {FLASH_MOUNT_POINT}")
    try:
        write_card(FLASH_MOUNT_POINT, bundle_files)
    except BaseException:
        print(f"FLASH FAILED: the card may hold a partial update; do not reboot.\n"
              f"Restore from {snapshot}, or rerun make flash", file=sys.stderr)
        raise
    finally:
        remote(f"umount {FLASH_MOUNT_POINT}")
    verify_card(bundle_files, kept_files)

    print(f"VERIFIED: card holds bundle {revision}, {len(bundle_files)} files")
    print("Next: reboot with the console attached, then run make smoke")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"flash-pluto-sd: {error}")
