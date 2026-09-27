#!/usr/bin/env python3
"""Write manifest.json for an SD bundle directory.

Records the SHA-256 of every bundle file and of the bitstream packed into
BOOT.bin, plus the repo and submodule revisions they were built from, so a
card can be traced back to its sources.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as payload:
        for block in iter(lambda: payload.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def main():
    bundle = Path(sys.argv[1])
    bitstream = Path(sys.argv[2])
    files = {p.name: sha256(p) for p in sorted(bundle.iterdir())
             if p.is_file() and p.name != "manifest.json"}
    submodules = {}
    for line in git("submodule", "status").splitlines():
        # each line starts with a status flag (space, +, - or U) glued to the hash
        commit, path = line.split()[:2]
        submodules[path] = commit.lstrip("+-U")
    manifest = {
        "repo": git("describe", "--always", "--dirty"),
        "submodules": submodules,
        "bitstream_sha256": sha256(bitstream),
        "files": files,
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"write-manifest: {len(files)} files in {bundle}")


if __name__ == "__main__":
    main()
