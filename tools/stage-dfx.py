#!/usr/bin/env python3
"""Copy the DFX manifest and the module files it names into an SD bundle directory.

The card holds no subdirectories, so each partial bitstream and overlay is
stored under its base name and the card's copy of the manifest, written as
dfx-manifest.json, names them that way. Everything else in the manifest is
unchanged. Refuses a file whose hash differs from the manifest.
"""

import hashlib
import json
import shutil
import sys
from pathlib import Path

CARD_MANIFEST_NAME = "dfx-manifest.json"


def main():
    manifest_path, bundle = Path(sys.argv[1]), Path(sys.argv[2])
    manifest = json.loads(manifest_path.read_text())
    staged = set()
    for name, module in manifest["modules"].items():
        for kind in ("partial", "overlay"):
            source = manifest_path.parent / module[kind]
            if hashlib.sha256(source.read_bytes()).hexdigest() != module[f"{kind}_sha256"]:
                sys.exit(f"stage-dfx: {source} does not match the manifest hash for {name}")
            if source.name in staged:
                sys.exit(f"stage-dfx: two module files are named {source.name}")
            staged.add(source.name)
            shutil.copyfile(source, bundle / source.name)
            module[kind] = source.name
    (bundle / CARD_MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"stage-dfx: {len(staged)} module files and {CARD_MANIFEST_NAME} in {bundle}")


if __name__ == "__main__":
    main()
