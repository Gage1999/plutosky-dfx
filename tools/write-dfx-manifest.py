#!/usr/bin/env python3
"""Write the DFX manifest pairing one static build with its partial bitstreams.

Usage: write-dfx-manifest.py <manifest.json> <static_build_id.json>
           <full.bit> <rm_name>=<rm_top_source>...

Each RM's profile name is its build name with hyphens for underscores, the
form the device service API uses. Its identity is read from the localparams
of its top source, its build ID from build_id.txt, and its partial bitstream
and device tree overlay from the directory <manifest dir>/rm/<rm_name>/. Paths in the manifest are relative to the
manifest. Exits non-zero if an identity value cannot be found.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

BOARD = "plutosky"
PART = "xc7z020clg400-2"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as payload:
        for block in iter(lambda: payload.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def localparam(source, name):
    """Return the integer value of a sized hex or decimal localparam in Verilog text."""
    match = re.search(rf"localparam\s+\[[^\]]+\]\s+{name}\s*=\s*\d+'([hd])([0-9a-fA-F_]+)\s*;", source)
    if not match:
        raise SystemExit(f"write-dfx-manifest: no localparam {name} in the RM top source")
    return int(match.group(2).replace("_", ""), 16 if match.group(1) == "h" else 10)


def module_entry(name, top_source, root):
    """Describe one RM: identity from its source, hashes from its build directory."""
    source = Path(top_source).read_text()
    rm_dir = root / "rm" / name
    partial = rm_dir / f"{name}_partial.bit.bin"
    overlay = rm_dir / f"{name}.dtbo"
    build = (rm_dir / "build_id.txt").read_text().strip()
    version = localparam(source, "MODULE_VERSION")
    return {
        "name": name.replace("_", "-"),
        "module_id": localparam(source, "MODULE_ID"),
        "module_version": f"{version >> 16 & 0xFF}.{version >> 8 & 0xFF}.{version & 0xFF}",
        "rm_abi": f"{localparam(source, 'ABI_MAJOR')}.{localparam(source, 'ABI_MINOR')}",
        "build_id": build.removesuffix("-dirty"),
        "clean": not build.endswith("-dirty"),
        "partial": str(partial.relative_to(root)),
        "partial_sha256": sha256(partial),
        "overlay": str(overlay.relative_to(root)),
        "overlay_sha256": sha256(overlay),
    }


def main():
    manifest_path = Path(sys.argv[1])
    static_id = json.loads(Path(sys.argv[2]).read_text())
    full_bitstream = Path(sys.argv[3])
    root = manifest_path.parent
    modules = {}
    for argument in sys.argv[4:]:
        name, _, top_source = argument.partition("=")
        modules[name] = module_entry(name, top_source, root)
    manifest = {
        "board": BOARD,
        "part": PART,
        "static": {
            "commit": static_id["commit"],
            "clean": static_id["clean"],
            "commit_time": static_id["commit_time"],
            "bitstream": str(full_bitstream.relative_to(root)),
            "bitstream_sha256": sha256(full_bitstream),
        },
        "modules": modules,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"write-dfx-manifest: static {static_id['commit'][:8]}, modules: {', '.join(modules)}")


if __name__ == "__main__":
    main()
