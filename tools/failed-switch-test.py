#!/usr/bin/env python3
"""On-board check of recovery from a failed switch (S7, DFX-09): the service rolls back and nothing else is lost.

Deploys the service with a test manifest that adds three broken modules beside the real ones: broken-overlay,
whose overlay the kernel refuses before the partition is touched; broken-partial, null-v1's partial
bitstream cut after its first frame and given another device's IDCODE, so the configuration logic refuses
its frame data; and broken-checksum, null-v1's partial bitstream with one bit of its last checksum changed,
so all its frames are good but the configuration logic reports them as damaged and the kernel fails the
load.  The manifest hashes are of those copies, so the service passes them to the kernel.
Switches to them from null-v1, spectrum-v1 and fm-v1, each running with parameters of its own, and from
null-v1 during a recording, and checks each time: the switch rolls back to the module that ran, with its
parameters, streaming under a new epoch; the static spectrum keeps its epoch; the error names the stage,
the profile asked for and a kernel log reference; the next switch succeeds; the recording loses no
sample; the kernel logs no fault but the failed load.  The two broken bitstreams run only with --partial,
without the other cases, with someone at the board: if the kernel cannot load a module after one, the board
needs a power cycle.
Ends by deploying the service with the normal manifest again.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
FAULTS_MANIFEST = "manifest-faults.json"
BROKEN_OVERLAY = "broken_overlay"
BROKEN_PARTIAL = "broken_partial"
BROKEN_CHECKSUM = "broken_checksum"
BROKEN_BITSTREAMS = (BROKEN_PARTIAL, BROKEN_CHECKSUM)
SYNC_WORD = 0xAA995566
NOOP = 0x20000000
WRITE_CMD_ONE_WORD = 0x30008001
DESYNC = 0x0000000D
CRC_REGISTER = 0x00
FDRI_REGISTER = 0x02
IDCODE_REGISTER = 0x0C
# the XC7Z010's: a real device ID, so the copy reads as built for another part
OTHER_DEVICE_IDCODE = 0x03722093
RECORDING_RATE = 4000000
RECORDING_SECONDS = 120
FRAMES_AFTER = 3
CASES = [
    ("null-v1", {"frame_period_us": 50000}, BROKEN_OVERLAY, False),
    ("spectrum-v1", {"fft_log2": 12}, BROKEN_OVERLAY, False),
    ("fm-v1", {"station_hz": 99900000, "deemphasis": "50us"}, BROKEN_OVERLAY, False),
    ("null-v1", {"frame_period_us": 50000}, BROKEN_OVERLAY, True),
    ("null-v1", {"frame_period_us": 50000}, BROKEN_PARTIAL, False),
    ("null-v1", {"frame_period_us": 50000}, BROKEN_CHECKSUM, False),
    ("fm-v1", {"station_hz": 99900000, "deemphasis": "50us"}, BROKEN_CHECKSUM, False),
    ("null-v1", {"frame_period_us": 50000}, BROKEN_CHECKSUM, True),
]
LOAD_FAILED = "Error after writing image data to FPGA"
# what the kernel logs when the FPGA reports a damaged bitstream, and for the overlay it then refuses
EXPECTED_FAULT = re.compile(LOAD_FAILED + r"|overlay changeset pre-apply notifier error -110|Failed to create overlay \(err=-110\)")
BITSTREAM_OVERLAY = """/dts-v1/;
/plugin/;

/ {
	fragment@0 {
		target-path = "/fpga-full/rm-region";
		__overlay__ {
			firmware-name = "%s_partial.bit.bin";
			partial-fpga-config;

			rm@44a20000 {
				compatible = "generic-uio";
				reg = <0x44a20000 0x10000>;
				interrupts = <0 53 4>;
			};
		};
	};
};
"""
OVERLAY_SOURCES = {
    # the target node does not exist, so the kernel refuses the overlay before it loads anything
    BROKEN_OVERLAY: """/dts-v1/;
/plugin/;

/ {
	fragment@0 {
		target-path = "/fpga-full/no-such-region";
		__overlay__ {
			firmware-name = "null_v1_partial.bit.bin";
		};
	};
};
""",
    BROKEN_PARTIAL: BITSTREAM_OVERLAY % BROKEN_PARTIAL,
    BROKEN_CHECKSUM: BITSTREAM_OVERLAY % BROKEN_CHECKSUM,
}


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = load("svc-contract-test")
exit_test = load("dfx-exit-test")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bitstream_words(partial):
    """Return (byte order, words) of a partial bitstream, in the order that shows its sync word."""
    for order in ("big", "little"):
        words = [int.from_bytes(partial[i:i + 4], order) for i in range(0, len(partial) - 3, 4)]
        if SYNC_WORD in words:
            return order, words
    raise SystemExit("failed-switch-test: no sync word found in null-v1's partial bitstream")


def register_writes(words):
    """Yield (register, index of the first data word, count) for each packet with data after the sync word."""
    index, register = words.index(SYNC_WORD) + 1, None
    while index < len(words):
        header = words[index]
        kind = header >> 29
        count = header & 0x7FF if kind == 1 else header & 0x7FFFFFF if kind == 2 else 0
        if kind == 1:
            register = (header >> 13) & 0x1F
        if count:
            yield register, index + 1, count
        index += 1 + count


def wrong_device(partial):
    """The partial bitstream with another device's IDCODE, cut after its first frame data packet and desynced.

    The configuration logic refuses frame data after a failed ID check; nothing after that first packet is
    kept, so a multi-frame write cannot copy a stale frame into the partition either.
    """
    order, words = bitstream_words(partial)
    idcode_at, end = None, None
    for register, at, count in register_writes(words):
        if register == IDCODE_REGISTER and count == 1:
            idcode_at = at
        if register == FDRI_REGISTER and idcode_at is not None:
            end = at + count
            break
    if end is None or words[idcode_at] == OTHER_DEVICE_IDCODE:
        raise SystemExit("failed-switch-test: no IDCODE and frame data packet found in null-v1's partial bitstream")
    words[idcode_at] = OTHER_DEVICE_IDCODE
    tail = [NOOP, WRITE_CMD_ONE_WORD, DESYNC] + [NOOP] * 16
    return b"".join(word.to_bytes(4, order) for word in words[:end] + tail)


def wrong_checksum(partial):
    """The partial bitstream with one bit of its last checksum changed; every frame stays as built."""
    order, words = bitstream_words(partial)
    writes = list(register_writes(words))
    checksums = [at for register, at, count in writes if register == CRC_REGISTER and count == 1]
    frames = [at for register, at, _ in writes if register == FDRI_REGISTER]
    if not checksums or not frames or checksums[-1] < frames[-1]:
        raise SystemExit("failed-switch-test: no checksum found after the frame data of null-v1's partial bitstream")
    words[checksums[-1]] ^= 1
    return b"".join(word.to_bytes(4, order) for word in words) + partial[len(words) * 4:]


def write_faults_manifest(manifest_path):
    """Add the broken modules beside the manifest's own and write the test manifest next to it."""
    root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text())
    base = manifest["modules"]["null_v1"]
    for name, source in OVERLAY_SOURCES.items():
        folder = root / "rm" / name
        folder.mkdir(parents=True, exist_ok=True)
        overlay = folder / f"{name}.dtbo"
        subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(overlay), "-"], input=source.encode(), check=True)
        partial = root / base["partial"]
        if name in BROKEN_BITSTREAMS:
            damage = wrong_device if name == BROKEN_PARTIAL else wrong_checksum
            damaged = damage(partial.read_bytes())
            partial = folder / f"{name}_partial.bit.bin"
            partial.write_bytes(damaged)
        manifest["modules"][name] = {
            **base,
            # no module reports this build: a load the kernel passes in silence still fails the identity check
            "build_id": f"{int(base['build_id'], 16) ^ 0xFFFFFFFF:08x}",
            "name": name.replace("_", "-"),
            "partial": str(partial.relative_to(root)),
            "partial_sha256": sha256(partial),
            "overlay": str(overlay.relative_to(root)),
            "overlay_sha256": sha256(overlay),
        }
    path = root / FAULTS_MANIFEST
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return path


def deploy(args, manifest):
    """Install and start the service with this manifest; returns its base URL."""
    subprocess.run([sys.executable, str(TOOLS / "deploy-service.py"), "--binary", args.binary, "--dfx-manifest", str(manifest),
                    "--ui-dir", args.ui_dir, "--port", args.port, "--url-file", args.url_file], check=True)
    return Path(args.url_file).read_text().strip().rstrip("/")


def drain(base, capture_id, result):
    """Read a recording's data as it comes and drop it."""
    count = 0
    with urllib.request.urlopen(f"{base}/api/v1/captures/{capture_id}/data", timeout=60) as reply:
        while chunk := reply.read(1 << 20):
            count += len(chunk)
    result["bytes"] = count


def switch(base, profile, parameters):
    status, reply = service.post_mode(base, {"profile": profile, "parameters": parameters})
    body = service.wait_settled(base, timeout=30)
    return status, reply, body


def run_case(base, start, parameters, target, recording, record):
    """One failed switch from start to target; records its checks."""
    label = f"{target.replace('_', '-')} from {start}{' recording' if recording else ''}"
    if recording:
        service.put_radio(base, {"sample_rate_sps": RECORDING_RATE})
    status, reply, before = switch(base, start, parameters)
    if (before.get("module") or {}).get("profile") != start or before.get("dfx", {}).get("state") != "ACTIVE":
        record(label, [f"{start} did not load: {status} {reply}, {before.get('dfx')}"])
        return
    capture, drained, reader = None, {}, None
    if recording:
        status, capture = service.post_capture(base, {"max_samples": RECORDING_RATE * RECORDING_SECONDS,
                                                      "description": "failed-switch-test"})
        if status != 201:
            record(label, [f"the recording was refused: {status} {capture}"])
            return
        reader = threading.Thread(target=drain, args=(base, capture["capture_id"], drained), daemon=True)
        reader.start()
        service.wait_capture(base, capture["capture_id"], {"recording"}, 15)
    marker = exit_test.mark_kernel_log()
    client = service.WebSocket(base)
    try:
        client.next_event("hello")
        status, reply = service.post_mode(base, {"profile": target.replace("_", "-")})
        transition = reply.get("transition_id") if isinstance(reply, dict) else None
        stages, final, _ = service.collect_transition(client, transition, timeout=30)
        after = service.wait_settled(base, timeout=30)
        epoch = after.get("dfx", {}).get("stream_epoch")
        frames = client.frames(count=FRAMES_AFTER, epoch=epoch, seconds=5) if epoch else []
    finally:
        client.close()
    error = (final or {}).get("error") or {}
    module = after.get("module") or {}
    problems = []
    if status != 202:
        problems.append(f"the mode request was answered {status} {reply}")
    if (final or {}).get("outcome") != "rolled_back" or (final or {}).get("state") != "ACTIVE":
        problems.append(f"the switch ended {final}")
    if error.get("restored") != start or error.get("profile") != target.replace("_", "-") or not error.get("log_reference"):
        problems.append(f"the error reads {error}")
    if target == BROKEN_OVERLAY and "did not apply the module's overlay" not in error.get("message", ""):
        problems.append(f"the message does not name the overlay: {error.get('message')}")
    if target == BROKEN_CHECKSUM and (error.get("stage"), error.get("code")) != ("APPLY_OVERLAY", "load_failed"):
        problems.append(f"the load itself did not fail: {error.get('stage')} {error.get('code')}")
    if module.get("profile") != start or any(module.get("parameters", {}).get(key) != value for key, value in parameters.items()):
        problems.append(f"running {module.get('profile')} with {module.get('parameters')}")
    if epoch is None or epoch <= before["dfx"]["stream_epoch"] or len(frames) < FRAMES_AFTER:
        problems.append(f"stream epoch {before['dfx']['stream_epoch']} then {epoch}, {len(frames)} frames after")
    if after.get("spectrum", {}).get("spectrum_epoch") != before.get("spectrum", {}).get("spectrum_epoch"):
        problems.append("the static spectrum started a new epoch")
    if after.get("counters", {}).get("switch_failures") != before["counters"]["switch_failures"] + 1:
        problems.append("switch_failures did not count the failure")
    lines, faults = exit_test.kernel_log_since(marker)
    if target == BROKEN_CHECKSUM:
        faults = [line for line in faults if not EXPECTED_FAULT.search(line)]
        if not any(LOAD_FAILED in line for line in lines or []):
            problems.append("the kernel did not log the failed load")
    if lines is None or faults:
        problems.append(f"kernel log: {faults or 'the marker is gone'}")
    status, reply, again = switch(base, start, parameters)
    if (again.get("module") or {}).get("profile") != start or again.get("dfx", {}).get("state") != "ACTIVE":
        problems.append(f"the next switch did not succeed: {status} {reply}, {again.get('dfx')}")
    if recording:
        service.request(base, "DELETE", f"/api/v1/captures/{capture['capture_id']}")
        done = service.wait_capture(base, capture["capture_id"], {"done"}, 60) or {}
        reader.join(timeout=120)
        if done.get("lost_samples") or done.get("end_reason") != "stopped":
            problems.append(f"the recording ended {done.get('end_reason')} with {done.get('lost_samples')} samples lost")
    detail = (f"{' > '.join(stage for stage in stages if stage)}; {error.get('stage')} {error.get('code')}: "
              f"{error.get('message', '')[:90]}; {start} back under epoch {epoch}")
    if recording:
        detail += f"; recording {drained.get('bytes', 0) / 1e6:.0f} MB, none lost"
    record(label, problems, detail)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dfx-manifest", required=True, type=Path, help="the normal DFX manifest")
    parser.add_argument("--binary", required=True, help="the service built for the board")
    parser.add_argument("--ui-dir", required=True, help="the UI bundle")
    parser.add_argument("--port", default="8080")
    parser.add_argument("--url-file", required=True, help="where the deployed service's URL is written")
    parser.add_argument("--partial", action="store_true", help="only the broken bitstreams, which may need a power cycle")
    args = parser.parse_args()
    if not shutil.which("dtc"):
        print("failed-switch-test: dtc is needed to build the broken overlays", file=sys.stderr)
        return 1
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:34} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    faults = write_faults_manifest(args.dfx_manifest)
    try:
        base = deploy(args, faults)
    except subprocess.CalledProcessError:
        print("failed-switch-test: the service with the test manifest did not start", file=sys.stderr)
        return 2
    print(f"failed-switch-test: through {base}, with {faults.name}", flush=True)
    saved = service.read_radio(base)
    try:
        for start, parameters, target, recording in CASES:
            if (target in BROKEN_BITSTREAMS) != args.partial:
                continue
            run_case(base, start, parameters, target, recording, record)
            service.put_radio(base, {key: saved[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz")})
    except exit_test.BoardUnreachable as error:
        print(f"failed-switch-test: board not reachable: {error}; it may need a power cycle", file=sys.stderr)
        return 2
    finally:
        try:
            base = deploy(args, args.dfx_manifest)
            print(f"failed-switch-test: the service runs with the normal manifest again at {base}", flush=True)
        except subprocess.CalledProcessError:
            print("failed-switch-test: could not deploy the normal manifest again", file=sys.stderr)
    print(f"failed-switch-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
