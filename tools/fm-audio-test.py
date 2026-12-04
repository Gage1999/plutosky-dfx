#!/usr/bin/env python3
"""On-board check of fm-v1's audio stream while a recording downloads at the link's full rate.

Loads fm-v1 through the device service at a station, which sets 30.72 MSPS,
collects its audio frames on a WebSocket, and in the middle downloads a
30.72 MSPS recording as fast as the link takes it, discarding the data.
Checks that every audio frame arrives, none skipped or flagged by the
service; that none comes late for the browser's 100 ms queue, judged from
the arrival times against the frames' own 40 ms clock; and reports the
service's longest frame wait.
Ends with null-v1 loaded and the radio put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import importlib.util
import sys
import threading
import time
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PROFILE = "fm-v1"
STATION_HZ = 99900000
FRAME_SECONDS = 1920 / 48000
# the browser's queue starts at 100 ms: a frame later than that against the steady schedule empties it
QUEUE_SECONDS = 0.1
BEFORE_SECONDS = 3.0
AFTER_SECONDS = 2.0
RECORDING_SECONDS = 4.0
READ_BYTES = 1 << 20


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = load("svc-contract-test")


class FrameLog(threading.Thread):
    """Collects (arrival time, sequence, service flags) of the module's frames of one epoch until stopped."""

    def __init__(self, base, epoch):
        super().__init__(daemon=True)
        self.client = service.WebSocket(base)
        self.client.next_event("hello")
        self.epoch = epoch
        self.frames = []
        self.stopping = False

    def run(self):
        # each message is timed as it is read: a batch read would time them all at its end
        while not self.stopping:
            message = self.client.receive(0.2)
            if message is None:
                continue
            if message[0] == "close":
                break
            if message[0] == "binary" and len(message[1]) >= service.WS_HEADER.size:
                header = service.WS_HEADER.unpack_from(message[1])
                if header[2] == service.WS_FRAME_TYPE_MODULE and header[6] == self.epoch:
                    self.frames.append((time.monotonic(), header[7], header[3]))

    def stop(self):
        self.stopping = True
        self.join()
        self.client.close()


def download(base, capture_id, result):
    """Read a capture's data as fast as it comes and drop it; result gets the bytes and the seconds taken."""
    began = time.monotonic()
    count = 0
    with urllib.request.urlopen(f"{base}/api/v1/captures/{capture_id}/data", timeout=60) as reply:
        while chunk := reply.read(READ_BYTES):
            count += len(chunk)
    result["bytes"], result["seconds"] = count, time.monotonic() - began


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:14} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        saved = service.read_radio(base)
    except OSError as error:
        print(f"fm-audio-test: the service did not answer: {error}", file=sys.stderr)
        return 2
    print(f"fm-audio-test: through {base}")
    try:
        status, reply = service.post_mode(base, {"profile": PROFILE, "parameters": {"station_hz": STATION_HZ}})
        body = service.wait_settled(base)
        if status != 202 or (body.get("module") or {}).get("profile") != PROFILE or body["dfx"]["state"] != "ACTIVE":
            record("load", [f"mode request answered {status} {reply}, then {body.get('dfx')}"])
            return 1
        epoch = body["dfx"]["stream_epoch"]
        record("load", [], f"{PROFILE} at {STATION_HZ / 1e6} MHz, center {body['radio']['center_frequency_hz']} Hz, "
                           f"{body['radio']['sample_rate_sps']} sps")

        log = FrameLog(base, epoch)
        log.start()
        time.sleep(BEFORE_SECONDS)
        rate = body["radio"]["sample_rate_sps"]
        status, capture = service.post_capture(base, {"max_samples": int(rate * RECORDING_SECONDS),
                                                      "description": "fm-audio-test"})
        fetched = {}
        if status == 201:
            reader = threading.Thread(target=download, args=(base, capture["capture_id"], fetched), daemon=True)
            reader.start()
            reader.join(timeout=120)
            capture = service.wait_capture(base, capture["capture_id"], {"done"}, 30) or {}
        time.sleep(AFTER_SECONDS)
        log.stop()
        after = service.get_status(base)

        if status != 201:
            record("recording", [f"capture request answered {status} {capture}"])
        else:
            record("recording", [] if fetched.get("bytes") else ["no data came"],
                   f"{capture.get('end_reason')}: {fetched.get('bytes', 0) / 1e6:.0f} MB in {fetched.get('seconds', 0):.1f} s, "
                   f"{fetched.get('bytes', 0) / 1e6 / max(fetched.get('seconds', 1), 1e-3):.1f} MB/s")

        frames = log.frames
        sequences = [sequence for _, sequence, _ in frames]
        gaps = sum(later - earlier - 1 for earlier, later in zip(sequences, sequences[1:]) if later != earlier + 1)
        flagged = sum(1 for _, _, flags in frames if flags)
        problems = []
        if len(frames) < 2:
            problems.append(f"only {len(frames)} frames arrived")
        if gaps:
            problems.append(f"{gaps} frames missing from the sequence")
        if flagged:
            problems.append(f"{flagged} frames flagged dropped or rate limited by the service")
        record("every frame", problems, f"{len(frames)} frames, sequences {sequences[0] if sequences else None} to "
                                        f"{sequences[-1] if sequences else None}")

        # lateness against the frames' own clock, from the earliest any frame arrived relative to it
        if frames:
            first_time, first_sequence, _ = frames[0]
            lateness = [arrival - (first_time + (sequence - first_sequence) * FRAME_SECONDS)
                        for arrival, sequence, _ in frames]
            spread = max(lateness) - min(lateness)
            late = sum(1 for value in lateness if value - min(lateness) > QUEUE_SECONDS)
            record("arrival", [f"{late} frames would come after a {QUEUE_SECONDS * 1000:.0f} ms queue ran out"] if late else [],
                   f"spread of arrival against the frame clock {spread * 1000:.1f} ms")
        wait = after.get("counters", {}).get("frame_wait_max_ms")
        record("frame wait", [] if isinstance(wait, (int, float)) and wait < QUEUE_SECONDS * 1000 else [f"{wait} ms"],
               f"the service's longest frame wait {wait} ms")
    finally:
        service.post_mode(base, {"profile": "null-v1"})
        service.wait_settled(base)
        service.put_radio(base, {key: saved[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz")})

    print(f"fm-audio-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
