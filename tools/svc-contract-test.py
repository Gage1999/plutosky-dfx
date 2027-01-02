#!/usr/bin/env python3
"""Check a running device service against the API contract in docs/api.md.

Usage: svc-contract-test.py --url <base-url>
       svc-contract-test.py --spawn <service-binary> --dfx-manifest <file> [--ui-dir <dir>]

With --url the service is already running, on the board or the build host.
The radio checks change the receive settings and put back the ones they found.
The stream and mode checks stop, start and reload the module, and switch to
spectrum-v1 and back where that profile is installed; they end with
null-v1 loaded and its stream running with default parameters.
The static spectrum checks stop, start and reconfigure the always-on spectrum
and end with it running with default parameters.
The capture checks make several short recordings; against the mock they also
check every sample against the counting pattern the mock records.
With --spawn the script starts the binary on a free local port, tests it and
stops it, then starts it again once per injected fault to test refusal and
rollback, which only the fake hardware layer can provoke. Prints pass or fail
per check.
Exit status: 0 all checks passed, 1 a check failed, 2 the service was not reachable.
"""

import argparse
import array
import base64
import json
import math
import contextlib
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REQUEST_TIMEOUT = 10
START_TIMEOUT = 10

RADIO_SETTINGS = ["center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode", "gain_db", "rf_port"]
# how far a frequency read-back may sit from the request: the synthesizer has a finite step
FREQUENCY_TOLERANCE_HZ = 100
# a bandwidth the fake driver is told to refuse, for the restore path; only used with --spawn
FAKE_REJECTED_BANDWIDTH_HZ = 3141592
FAKE_REJECT_VARIABLE = "PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ"
FAKE_FAULTS_VARIABLE = "PLUTOSKY_FAKE_FAULTS"
FAKE_LOAD_MS_VARIABLE = "PLUTOSKY_FAKE_LOAD_MS"
FAKE_STATIC_VARIABLE = "PLUTOSKY_FAKE_STATIC_COMMIT"
# long enough that requests sent right after a mode request land inside the switch
FAKE_LOAD_MS = 400
# seconds into a switch that hangs for 24 s: the service calls it stuck after 20 s
STUCK_SWITCH_LOOKS = (1, 18, 22)
SWITCH_STAGES = ["STOP_INGRESS", "DRAIN", "QUIESCED", "LOAD_RM", "APPLY_OVERLAY", "PROBE_AND_SELF_TEST", "CONFIGURE"]
SWITCH_TIMEOUT = 15
# the service's limit for a request queued behind a switch
QUEUE_LIMIT_SECONDS = 5

DFX_STATES = {"IDLE", "ACTIVE", "SWITCHING", "DEGRADED"}
COUNTERS = [
    "input_samples", "output_frames", "dropped_frames", "saturated_frames", "overruns", "dma_errors",
    "framing_errors", "switch_failures", "recoverable_errors", "ws_clients", "ws_frames_sent",
    "ws_frames_dropped",
]
RADIO_NUMBERS = ["center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_db"]

CAPTURE_STATES = {"armed", "recording", "draining", "done"}
CAPTURE_END_REASONS = {"stopped", "limit", "buffer_full", "samples_lost", "client_closed", "not_downloaded", "fault"}
CAPTURE_LOSS_CAUSES = {"ring_exhausted", "refill_late", "memory_slow"}
CAPTURE_NUMBERS = ["capture_id", "center_frequency_hz", "sample_rate_sps", "max_samples", "samples", "sent_bytes",
                   "ring_bytes", "ring_used_bytes", "ring_setup_ms", "lost_samples"]
CAPTURE_BYTES_PER_SAMPLE = 4
# the service's wait for a download to begin
CAPTURE_ARMED_SECONDS = 10
# sending a full 512 MiB ring over the board's USB link takes about 21 s
CAPTURE_DONE_TIMEOUT = 40
CAPTURE_CLIENT_TIME = "2026-12-01T05:00:00.250Z"
# with --spawn the mock's ring is 64 blocks of 256 KiB, which a test fills in about a second
FAKE_CAPTURE_VARIABLE = "PLUTOSKY_FAKE_CAPTURE_BLOCK_BYTES"
FAKE_CAPTURE_BLOCK_BYTES = 262144
FAKE_CAPTURE_BLOCK_SAMPLES = FAKE_CAPTURE_BLOCK_BYTES // CAPTURE_BYTES_PER_SAMPLE
# the sample rate the mock records at in these checks: 16 MB/s, quick to check
FAKE_CAPTURE_RATE_SPS = 4000000
# samples an injected capture fault refuses in the mock
FAKE_CAPTURE_FAULT_SAMPLES = 4096
# the board's loopback count, which the mock records: I in the low 12 bits, Q in the next 12
PATTERN_PERIOD = 1048574

WS_HEADER = struct.Struct("<BBBBHHIIQIB3x")
WS_FLAG_CLIENT_DROPPED = 1
WS_FLAG_RATE_LIMITED = 2
WS_FRAME_TYPE_MODULE = 1
WS_FRAME_TYPE_SPECTRUM = 2
WS_CLIENT_LIMIT = 4
WS_FRAMES_PER_SECOND = 20
PAYLOAD_FORMAT_TEST_U64 = 1
NULL_V1_DEFAULTS = {"frame_period_us": 100000, "payload_words": 508}
PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 = 5
SPECTRUM_V1_DEFAULTS = {"fft_log2": 10, "avg_log2": 4, "row_period_us": 100000, "avg_count": 0}
# what puts the static spectrum back to its service defaults, and a fixed setting giving 10 rows per second
STATIC_SPECTRUM_DEFAULTS = {"fft_log2": 10, "avg_auto": True, "row_period_us": 100000}
STATIC_SPECTRUM_FIXED = {"fft_log2": 10, "avg_auto": False, "avg_log2": 4, "row_period_us": 100000, "avg_count": 0}
STATIC_SPECTRUM_SCHEMA_DEFAULTS = {"fft_log2": 10, "avg_auto": True, "avg_log2": 4, "row_period_us": 100000,
                                   "avg_count": 0}
SPECTRUM_AVG_COUNT_MAX = 65535
SPECTRUM_CLOCK_NS = 10
SPECTRUM_DRAIN_CYCLES = 21
SPECTRUM_EMIT_EXTRA_CYCLES = 3
SPECTRUM_VALUE_MAX = 12799
# the fake's spectrum: a tone at a quarter of full scale in bin N/8, half its amplitude in each neighbor
FAKE_TONE_VALUE = 10239
FAKE_TONE_NEIGHBOR_VALUE = FAKE_TONE_VALUE - 512
# and a burst at -30 dBFS in bin 3N/8 in one block of each row: the peak shows its full level
FAKE_BURST_VALUE = 8712
SPECTRUM_ROWS_PER_SECOND = (8.0, 11.0)
SPECTRUM_STATES = {"RUNNING", "STOPPED", "FAILED"}
SPECTRUM_COUNTERS = [
    "input_samples", "output_frames", "dropped_frames", "saturated_frames", "overruns", "dma_errors",
    "framing_errors", "samples_used",
]
# with --spawn: how much the service's memory may grow once a stalled client's queue is full
# a quarter of what buffering the stalled client's frames would add: 20 frames/s of 64 KiB for the hold time
# the host build's sanitizer makes small growth normal, so the limit cannot be near zero
MEMORY_GROWTH_LIMIT_KB = 2048
# long enough for the socket buffers and then the stalled client's queue to fill
STALL_FILL_SECONDS = 9
STALL_HOLD_SECONDS = 6
EVENT_TIMEOUT = 5


class WebSocketRefused(Exception):
    """The server answered the upgrade request with an HTTP status other than 101."""


class WebSocket:
    """A minimal WebSocket client: enough to receive text and binary messages and answer pings."""

    def __init__(self, base, receive_buffer=None):
        url = urllib.parse.urlparse(base)
        self.sock = socket.socket(socket.AF_INET6 if ":" in (url.hostname or "") else socket.AF_INET)
        if receive_buffer:
            # must be set before connecting to limit the window the server sees
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer)
        self.sock.settimeout(REQUEST_TIMEOUT)
        self.sock.connect((url.hostname, url.port or 80))
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /ws HTTP/1.1\r\nHost: {url.netloc}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buffer = bytearray()
        while b"\r\n\r\n" not in self.buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketRefused(0)
            self.buffer += chunk
        head, _, rest = bytes(self.buffer).partition(b"\r\n\r\n")
        self.buffer = bytearray(rest)
        status = int(head.split(None, 2)[1])
        if status != 101:
            self.sock.close()
            raise WebSocketRefused(status)

    def _read(self, count, deadline):
        while len(self.buffer) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout()
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed by the server")
            self.buffer += chunk
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    def _send(self, opcode, payload=b""):
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.settimeout(REQUEST_TIMEOUT)
        self.sock.sendall(bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + masked)

    def receive(self, timeout):
        """Return ("text", str), ("binary", bytes) or ("close", None); None if nothing arrives in time."""
        deadline = time.monotonic() + timeout
        try:
            while True:
                first, second = self._read(2, deadline)
                length = second & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._read(2, deadline))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._read(8, deadline))[0]
                # once a message has begun the rest of it is waited for, so a frame is never cut in half
                payload = self._read(length, max(deadline, time.monotonic() + REQUEST_TIMEOUT))
                opcode = first & 0x0F
                if opcode == 0x9:
                    self._send(0xA, payload)
                elif opcode == 0x8:
                    return "close", None
                elif opcode == 0x1:
                    return "text", payload.decode()
                elif opcode == 0x2:
                    return "binary", payload
        except socket.timeout:
            return None
        except (ConnectionError, OSError):
            return "close", None

    def next_event(self, event_type, timeout=EVENT_TIMEOUT):
        """Return the next JSON event of the given type, skipping other messages; None if none arrives."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.receive(deadline - time.monotonic())
            if message is None or message[0] == "close":
                return None
            if message[0] == "text":
                event = parse(message[1])
                if isinstance(event, dict) and event.get("type") == event_type:
                    return event
        return None

    def frames(self, count=None, seconds=None, epoch=None, frame_type=WS_FRAME_TYPE_MODULE, with_extension=False):
        """Collect binary frames of one type as (header tuple, payload): count of them, or all that arrive in seconds.

        With epoch, frames of other epochs are skipped. The payload starts at the header's header_bytes; with
        with_extension each entry also carries the header bytes after the first 32.
        """
        deadline = time.monotonic() + (seconds if seconds is not None else EVENT_TIMEOUT)
        frames = []
        while time.monotonic() < deadline and (count is None or len(frames) < count):
            message = self.receive(deadline - time.monotonic())
            if message is None or message[0] == "close":
                break
            if message[0] == "binary" and len(message[1]) >= WS_HEADER.size:
                header = WS_HEADER.unpack_from(message[1])
                size = max(header[1], WS_HEADER.size)
                if header[2] == frame_type and (epoch is None or header[6] == epoch):
                    entry = (header, message[1][size:])
                    frames.append(entry + (message[1][WS_HEADER.size:size],) if with_extension else entry)
        return frames

    def close(self):
        try:
            self._send(0x8)
        except OSError:
            pass
        self.sock.close()


class Checker:
    """Collects named checks and prints one line per result."""

    def __init__(self):
        self.failures = 0

    def check(self, name, condition, detail=""):
        if condition:
            print(f"pass  {name}")
        else:
            self.failures += 1
            print(f"FAIL  {name}{': ' + detail if detail else ''}")
        return condition

    def skip(self, name, reason):
        print(f"skip  {name}: {reason}")


def request(base, method, path, body=None, raw=None):
    """Return (status, content type, body bytes) for one request; HTTP errors are results, not exceptions.

    body is sent as JSON; raw is sent as given, for bodies that are not valid JSON.
    """
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        call.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(call, timeout=REQUEST_TIMEOUT) as reply:
            return reply.status, reply.headers.get("Content-Type", ""), reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Content-Type", ""), error.read()


def parse(payload):
    try:
        return json.loads(payload)
    except ValueError:
        return None


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_range(value, extra=()):
    return (isinstance(value, dict) and all(is_int(value.get(key)) for key in ("min", "max", *extra))
            and value["min"] <= value["max"])


def check_error(checker, base, method, path, status, code):
    got_status, content_type, payload = request(base, method, path, {} if method in ("PUT", "POST") else None)
    body = parse(payload)
    error = body.get("error") if isinstance(body, dict) else None
    ok = (got_status == status and content_type.startswith("application/json") and isinstance(error, dict)
          and error.get("code") == code and isinstance(error.get("message"), str))
    checker.check(f"{method} {path} gives {status} {code}", ok, f"got {got_status} {payload[:120]!r}")


def check_status(checker, base, require_module):
    status, content_type, payload = request(base, "GET", "/api/v1/status")
    body = parse(payload)
    if not checker.check("GET /api/v1/status gives 200 JSON",
                         status == 200 and content_type.startswith("application/json") and isinstance(body, dict),
                         f"got {status}"):
        return None
    service = body.get("service", {})
    firmware = body.get("firmware", {})
    module = body.get("module", {})
    if require_module:
        checker.check("status: a module is loaded and answering", isinstance(module, dict) and bool(module))
    dfx = body.get("dfx", {})
    manager = body.get("fpga_manager", {})
    radio = body.get("radio", {})
    capabilities = body.get("capabilities", {})
    counters = body.get("counters", {})

    checker.check("status: api version is 1.x", str(body.get("api", "")).startswith("1."))
    checker.check("status: service version, build ID, clean flag, backend, uptime",
                  isinstance(service.get("version"), str) and isinstance(service.get("build_id"), str)
                  and isinstance(service.get("clean"), bool) and service.get("backend") in ("board", "mock")
                  and is_int(service.get("uptime_s")))
    checker.check("status: firmware static build ID and manifest match",
                  isinstance(firmware.get("static_commit"), str) and len(firmware["static_commit"]) == 40
                  and isinstance(firmware.get("static_clean"), bool) and is_int(firmware.get("static_commit_time"))
                  and isinstance(firmware.get("manifest_static_match"), bool)
                  and isinstance(firmware.get("kernel"), str)
                  and (firmware.get("bundle_repo") is None or isinstance(firmware["bundle_repo"], str)))
    if module is None:
        checker.skip("status: loaded module identity", "no module is answering")
    else:
        checker.check("status: loaded module identity",
                      isinstance(module, dict) and is_int(module.get("module_id"))
                      and isinstance(module.get("version"), str) and isinstance(module.get("rm_abi"), str)
                      and is_int(module.get("frame_bytes")) and module["frame_bytes"] % 8 == 0
                      and isinstance(module.get("parameters"), dict)
                      and (module.get("profile") is None or isinstance(module["profile"], str)))
        checker.check("status: module hash is 64 hex digits when the module is in the manifest",
                      module.get("profile") is None or (isinstance(module.get("partial_sha256"), str)
                                                        and len(module["partial_sha256"]) == 64))
    checker.check("status: dfx state, stage, transition and epoch",
                  dfx.get("state") in DFX_STATES and is_int(dfx.get("transition_id"))
                  and is_int(dfx.get("stream_epoch")) and "stage" in dfx and "last_error" in dfx)
    checker.check("status: fpga manager state and flags",
                  isinstance(manager.get("state"), str) and is_int(manager.get("flags")))
    checker.check("status: radio settings read back",
                  all(is_int(radio.get(key)) for key in RADIO_NUMBERS) and isinstance(radio.get("gain_mode"), str)
                  and isinstance(radio.get("rf_port"), str) and isinstance(radio.get("warnings"), list))
    checker.check("status: capability ranges",
                  is_range(capabilities.get("center_frequency_hz"), ("guaranteed_min", "guaranteed_max"))
                  and is_range(capabilities.get("sample_rate_sps"), ("guaranteed_max",))
                  and is_range(capabilities.get("rf_bandwidth_hz"), ("guaranteed_max",))
                  and is_range(capabilities.get("gain_db"), ("step",)))
    checker.check("status: radio settings lie inside the capability lists and ranges",
                  radio.get("gain_mode") in capabilities.get("gain_modes", [])
                  and radio.get("rf_port") in capabilities.get("rf_ports", [])
                  and all(is_range(capabilities.get(key))
                          and capabilities[key]["min"] <= radio.get(key, -1) <= capabilities[key]["max"]
                          for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz")))
    checker.check("status: no transmit capability, transmit oscillator off (RAD-05)",
                  capabilities.get("tx") is False and isinstance(radio.get("warnings"), list)
                  and not any(warning.get("code") == "tx_enabled" for warning in radio["warnings"]),
                  f"warnings {radio.get('warnings')}")
    spectrum = body.get("spectrum") if isinstance(body.get("spectrum"), dict) else {}
    checker.check("status: spectrum state, epoch, parameters and counters",
                  spectrum.get("state") in SPECTRUM_STATES and is_int(spectrum.get("spectrum_epoch"))
                  and spectrum.get("payload_format") == "SPEC_AVG_PEAK_U16" and is_int(spectrum.get("frame_bytes"))
                  and set(spectrum.get("parameters", {})) == set(STATIC_SPECTRUM_SCHEMA_DEFAULTS)
                  and (spectrum.get("error") is None or isinstance(spectrum.get("error"), str))
                  and all(is_int(spectrum.get("counters", {}).get(name)) and spectrum["counters"][name] >= 0
                          for name in SPECTRUM_COUNTERS), f"got {spectrum}")
    checker.check("status: capture is null before the first recording, else a capture object",
                  "capture" in body and (body["capture"] is None or not capture_problems(body["capture"])),
                  f"got {body.get('capture')}")
    checker.check("status: every counter present and not negative (SVC-08)",
                  all(is_int(counters.get(name)) and counters[name] >= 0 for name in COUNTERS),
                  f"got {sorted(counters)}")
    return body


def read_radio(base):
    """Return the radio settings from the status reply, without the warnings."""
    body = parse(request(base, "GET", "/api/v1/status")[2]) or {}
    return {key: body.get("radio", {}).get(key) for key in RADIO_SETTINGS}


def put_radio(base, body=None, raw=None):
    """Return (status, reply body or None) for one radio request."""
    status, _, payload = request(base, "PUT", "/api/v1/radio", body, raw)
    return status, parse(payload)


def check_radio_accepts(checker, base, name, body, expected, warned=(), code="unguaranteed"):
    """Send a valid request and compare the reply and the status read-back with the expected settings."""
    status, reply = put_radio(base, body)
    radio = reply.get("radio", {}) if isinstance(reply, dict) else {}
    problems = []
    for key, value in expected.items():
        got = radio.get(key)
        close = (is_int(got) and abs(got - value) <= FREQUENCY_TOLERANCE_HZ if key == "center_frequency_hz"
                 else got == value)
        if not close:
            problems.append(f"{key} is {got}, expected {value}")
    warnings = radio.get("warnings")
    fields = sorted(warning.get("field") for warning in warnings) if isinstance(warnings, list) else None
    if fields != sorted(warned):
        problems.append(f"warnings on {fields}, expected {sorted(warned)}")
    if isinstance(warnings, list) and any(warning.get("code") != code for warning in warnings):
        problems.append(f"a warning code is not {code}")
    after = read_radio(base)
    # under automatic gain control the gain follows the signal, so two reads may differ
    compared = [key for key in RADIO_SETTINGS if key != "gain_db" or radio.get("gain_mode") == "manual"]
    if any(after.get(key) != radio.get(key) for key in compared):
        problems.append("status does not report the same read-back")
    checker.check(f"radio: {name}", status == 200 and not problems, f"got {status}; " + "; ".join(problems))


def check_radio_rejects(checker, base, name, code, field, body=None, raw=None, status=400):
    """Send a bad request; it must fail with the given code and leave every setting as it was (RAD-02)."""
    before = read_radio(base)
    got_status, reply = put_radio(base, body, raw)
    error = reply.get("error", {}) if isinstance(reply, dict) else {}
    after = read_radio(base)
    ok = (got_status == status and error.get("code") == code and isinstance(error.get("message"), str)
          and error.get("field") == field and after == before)
    detail = f"got {got_status} {error.get('code')} field {error.get('field')}"
    if after != before:
        detail += f"; the radio changed from {before} to {after}"
    checker.check(f"radio: {name} gives {status} {code}, radio unchanged", ok, detail)


def check_radio(checker, base, capabilities, fake_faults):
    """PUT /api/v1/radio: valid, flagged and invalid settings; the settings found at the start are put back."""
    original = read_radio(base)
    if not checker.check("radio: settings readable before the radio tests",
                         all(value is not None for value in original.values()), f"got {original}"):
        return
    frequency = capabilities["center_frequency_hz"]
    rate = capabilities["sample_rate_sps"]
    bandwidth = capabilities["rf_bandwidth_hz"]

    check_radio_accepts(checker, base, "an empty request changes nothing", {},
                        {key: original[key] for key in RADIO_SETTINGS if key != "gain_db"},
                        warned=expected_warnings(original, capabilities))
    full = {"center_frequency_hz": 1090000000, "sample_rate_sps": 4000000, "rf_bandwidth_hz": 2000000,
            "gain_mode": "manual", "gain_db": 40, "rf_port": original["rf_port"]}
    check_radio_accepts(checker, base, "all six settings applied and read back (RAD-01, RAD-04)", full, full)
    check_radio_accepts(checker, base, "one setting alone leaves the others as they were", {"gain_db": 30},
                        {**full, "gain_db": 30})
    check_radio_accepts(checker, base, "frequency below the guaranteed range is flagged (RAD-03)",
                        {"center_frequency_hz": 100000000}, {**full, "gain_db": 30, "center_frequency_hz": 100000000},
                        warned=["center_frequency_hz"])
    check_radio_accepts(checker, base, "frequency above the guaranteed range is flagged (RAD-03)",
                        {"center_frequency_hz": 5000000000}, {"center_frequency_hz": 5000000000},
                        warned=["center_frequency_hz"])
    check_radio_accepts(checker, base, "bandwidth above 20 MHz and rate above 30.72 MSPS are flagged (RAD-03, RAD-07)",
                        {"center_frequency_hz": 1090000000, "sample_rate_sps": 40000000, "rf_bandwidth_hz": 25000000},
                        {"center_frequency_hz": 1090000000, "sample_rate_sps": 40000000, "rf_bandwidth_hz": 25000000},
                        warned=["rf_bandwidth_hz", "sample_rate_sps"])
    check_radio_accepts(checker, base, "the lowest supported rate is accepted without a flag (RAD-07)",
                        {"sample_rate_sps": rate["min"], "rf_bandwidth_hz": 2000000},
                        {"sample_rate_sps": rate["min"], "rf_bandwidth_hz": 2000000})
    check_radio_accepts(checker, base, "bandwidth wider than the sample rate is flagged as aliasing",
                        {"sample_rate_sps": 4000000, "rf_bandwidth_hz": 10000000},
                        {"sample_rate_sps": 4000000, "rf_bandwidth_hz": 10000000}, warned=["rf_bandwidth_hz"],
                        code="aliasing")
    check_radio_accepts(checker, base, "a rate below the bandwidth narrows it to the rate, with a warning",
                        {"sample_rate_sps": 3840000}, {"sample_rate_sps": 3840000, "rf_bandwidth_hz": 3840000},
                        warned=["rf_bandwidth_hz"], code="adjusted")
    check_radio_accepts(checker, base, "a higher rate widens it again, no further than the rate",
                        {"sample_rate_sps": 7680000}, {"sample_rate_sps": 7680000, "rf_bandwidth_hz": 7680000},
                        warned=["rf_bandwidth_hz"], code="adjusted")
    check_radio_accepts(checker, base, "a rate above the bandwidth held before brings that one back",
                        {"sample_rate_sps": 15360000}, {"sample_rate_sps": 15360000, "rf_bandwidth_hz": 10000000},
                        warned=["rf_bandwidth_hz"], code="adjusted")
    put_radio(base, {"sample_rate_sps": 3840000})
    check_radio_accepts(checker, base, "a bandwidth set by hand at a low rate is taken", {"rf_bandwidth_hz": 3000000},
                        {"sample_rate_sps": 3840000, "rf_bandwidth_hz": 3000000})
    check_radio_accepts(checker, base, "and a higher rate then leaves it alone", {"sample_rate_sps": 15360000},
                        {"sample_rate_sps": 15360000, "rf_bandwidth_hz": 3000000})
    check_radio_accepts(checker, base, "back to a plain manual setting", full, full)
    gain_at = {}
    for frequency_hz in (1090000000, 2400000000):
        put_radio(base, {"center_frequency_hz": frequency_hz})
        gain_at[frequency_hz] = parse(request(base, "GET", "/api/v1/status")[2])["capabilities"]["gain_db"]["max"]
    low, high = sorted(gain_at, key=gain_at.get)
    if checker.check("radio: the gain range differs between the two test frequencies",
                     gain_at[low] < gain_at[high], f"got {gain_at}"):
        check_radio_accepts(checker, base, "a gain that fits the band it is in",
                            {"center_frequency_hz": high, "gain_db": gain_at[high]},
                            {"center_frequency_hz": high, "gain_db": gain_at[high]})
        check_radio_accepts(checker, base, "a frequency move pulls the held gain into the new band, with a warning",
                            {"center_frequency_hz": low}, {"center_frequency_hz": low, "gain_db": gain_at[low]},
                            warned=["gain_db"], code="adjusted")
        check_radio_accepts(checker, base, "a gain that fits the band it moves to gives no warning",
                            {"center_frequency_hz": high, "gain_db": gain_at[high]},
                            {"center_frequency_hz": high, "gain_db": gain_at[high]})
        check_radio_accepts(checker, base, "a gain sent with a frequency move is fitted to the new band, with a warning",
                            {"center_frequency_hz": low, "gain_db": gain_at[high]},
                            {"center_frequency_hz": low, "gain_db": gain_at[low]}, warned=["gain_db"],
                            code="adjusted")
        warnings = parse(request(base, "GET", "/api/v1/status")[2])["radio"]["warnings"]
        checker.check("radio: the adjusted warning is not repeated in the status reply",
                      not any(warning.get("code") == "adjusted" for warning in warnings), f"got {warnings}")
    check_radio_accepts(checker, base, "back to a plain manual setting", full, full)

    check_radio_rejects(checker, base, "frequency below the hard limit", "out_of_range", "center_frequency_hz",
                        {"center_frequency_hz": frequency["min"] - 1})
    check_radio_rejects(checker, base, "frequency above the hard limit", "out_of_range", "center_frequency_hz",
                        {"center_frequency_hz": frequency["max"] + 1})
    check_radio_rejects(checker, base, "sample rate below the hard limit", "out_of_range", "sample_rate_sps",
                        {"sample_rate_sps": rate["min"] - 1})
    check_radio_rejects(checker, base, "sample rate above the hard limit", "out_of_range", "sample_rate_sps",
                        {"sample_rate_sps": rate["max"] + 1})
    check_radio_rejects(checker, base, "bandwidth below the hard limit", "out_of_range", "rf_bandwidth_hz",
                        {"rf_bandwidth_hz": bandwidth["min"] - 1})
    check_radio_rejects(checker, base, "bandwidth above the hard limit", "out_of_range", "rf_bandwidth_hz",
                        {"rf_bandwidth_hz": bandwidth["max"] + 1})
    check_radio_rejects(checker, base, "gain above the range", "out_of_range", "gain_db", {"gain_db": 100})
    check_radio_rejects(checker, base, "a valid setting next to an invalid one", "out_of_range", "sample_rate_sps",
                        {"center_frequency_hz": 915000000, "sample_rate_sps": rate["max"] + 1})
    check_radio_rejects(checker, base, "fractional gain", "invalid_value", "gain_db", {"gain_db": 40.5})
    check_radio_rejects(checker, base, "frequency as a string", "invalid_value", "center_frequency_hz",
                        {"center_frequency_hz": "1090000000"})
    check_radio_rejects(checker, base, "unknown gain mode", "invalid_value", "gain_mode", {"gain_mode": "bogus"})
    check_radio_rejects(checker, base, "gain together with an automatic gain mode", "invalid_value", "gain_db",
                        {"gain_mode": "slow_attack", "gain_db": 40})
    check_radio_rejects(checker, base, "a receive port the board does not connect", "invalid_value", "rf_port",
                        {"rf_port": "B_BALANCED"})
    check_radio_rejects(checker, base, "a transmit setting (RAD-05)", "unknown_field", "tx_gain_db",
                        {"tx_gain_db": 0})
    check_radio_rejects(checker, base, "a filesystem path (SVC-06)", "unknown_field", "path",
                        {"path": "/etc/passwd"})
    check_radio_rejects(checker, base, "a body that is not JSON", "invalid_json", None, raw=b"{center")
    check_radio_rejects(checker, base, "a body that is a JSON list", "invalid_json", None, body=[1, 2])
    check_radio_rejects(checker, base, "a body over the size limit", "invalid_json", None,
                        raw=b'{"gain_db": 40' + b" " * 5000 + b"}")
    if fake_faults:
        check_radio_rejects(checker, base, "a write the driver refuses partway", "hardware_error",
                            "rf_bandwidth_hz", {"sample_rate_sps": 8000000, "center_frequency_hz": 433000000,
                                                "rf_bandwidth_hz": FAKE_REJECTED_BANDWIDTH_HZ}, status=500)
    check_error(checker, base, "GET", "/api/v1/radio", 405, "method_not_allowed")

    restore = {key: original[key] for key in RADIO_SETTINGS}
    if original["gain_mode"] != "manual":
        del restore["gain_db"]
    put_radio(base, restore)
    after = read_radio(base)
    compared = [key for key in RADIO_SETTINGS if key != "gain_db" or original["gain_mode"] == "manual"]
    checker.check("radio: the settings found at the start are back",
                  all(after[key] == original[key] for key in compared), f"now {after}, was {original}")


def expected_warnings(radio, capabilities):
    """Fields of the given settings that lie outside the guaranteed ranges in the capabilities."""
    fields = []
    frequency = capabilities["center_frequency_hz"]
    if not frequency["guaranteed_min"] <= radio["center_frequency_hz"] <= frequency["guaranteed_max"]:
        fields.append("center_frequency_hz")
    if radio["sample_rate_sps"] > capabilities["sample_rate_sps"]["guaranteed_max"]:
        fields.append("sample_rate_sps")
    if radio["rf_bandwidth_hz"] > capabilities["rf_bandwidth_hz"]["guaranteed_max"]:
        fields.append("rf_bandwidth_hz")
    return fields


def put_json(base, path, body):
    status, _, payload = request(base, "PUT", path, body)
    return status, parse(payload)


def get_status(base):
    return parse(request(base, "GET", "/api/v1/status")[2]) or {}


def frame_problems(frames, epoch, frame_bytes):
    """Check WebSocket frame headers and null-v1 payloads; returns a list of problems."""
    problems = []
    last_sequence = -1
    for header, payload in frames:
        (version, header_bytes, frame_type, _service_flags, module_id, payload_format, stream_epoch, sequence,
         _first_sample_index, payload_bytes, _module_flags) = header
        label = f"frame {sequence}"
        if (version, header_bytes, frame_type) != (1, WS_HEADER.size, 1):
            problems.append(f"{label}: version, header size or type is {(version, header_bytes, frame_type)}")
        if module_id != 1 or payload_format != PAYLOAD_FORMAT_TEST_U64:
            problems.append(f"{label}: module {module_id}, payload format {payload_format}")
        if stream_epoch != epoch:
            problems.append(f"{label}: epoch {stream_epoch}, expected {epoch}")
        if payload_bytes != len(payload) or payload_bytes != frame_bytes - WS_HEADER.size:
            problems.append(f"{label}: payload_bytes {payload_bytes}, message carries {len(payload)}, "
                            f"expected {frame_bytes - WS_HEADER.size}")
        elif struct.unpack(f"<{payload_bytes // 8}Q", payload) != tuple(
                sequence << 32 | word for word in range(payload_bytes // 8)):
            problems.append(f"{label}: payload words are not the TEST_U64 pattern")
        if sequence <= last_sequence:
            problems.append(f"{label}: sequence did not go up from {last_sequence}")
        last_sequence = sequence
    return problems[:6]


def check_stream_errors(checker, base):
    for name, path, body, code, field in (
            ("stream: an empty request", "/api/v1/stream", {}, "invalid_value", "run"),
            ("stream: run as a string", "/api/v1/stream", {"run": "yes"}, "invalid_value", "run"),
            ("stream: an unknown field", "/api/v1/stream", {"run": True, "path": "/dev/mem"}, "unknown_field", "path"),
            ("parameters: an unknown parameter", "/api/v1/mode/parameters", {"parameters": {"bogus": 1}},
             "unknown_field", "bogus"),
            ("parameters: a value above the schema limit", "/api/v1/mode/parameters",
             {"parameters": {"payload_words": 9000}}, "out_of_range", "payload_words"),
            ("parameters: a value of the wrong type", "/api/v1/mode/parameters",
             {"parameters": {"payload_words": "16"}}, "invalid_value", "payload_words"),
            ("parameters: values not wrapped in parameters", "/api/v1/mode/parameters", {"payload_words": 16},
             "unknown_field", "payload_words")):
        before = get_status(base)
        status, reply = put_json(base, path, body)
        error = reply.get("error", {}) if isinstance(reply, dict) else {}
        after = get_status(base)
        unchanged = (before.get("dfx") == after.get("dfx")
                     and (before.get("module") or {}).get("parameters") == (after.get("module") or {}).get("parameters"))
        checker.check(f"{name} gives 400 {code}, nothing changed",
                      status == 400 and error.get("code") == code and error.get("field") == field and unchanged,
                      f"got {status} {error}")


def check_stream(checker, base, memory_kb):
    """The stream, its WebSocket events and frames, parameters, rate limit and a stalled client."""
    status, _, _ = request(base, "GET", "/ws")
    checker.check("ws: a plain GET of /ws is refused with 400", status == 400, f"got {status}")
    put_json(base, "/api/v1/mode/parameters", {"parameters": NULL_V1_DEFAULTS})
    status, reply = put_json(base, "/api/v1/stream", {"run": False})
    if not checker.check("stream: stop request accepted, state IDLE",
                         status == 200 and isinstance(reply, dict) and reply.get("run") is False
                         and reply.get("state") == "IDLE", f"got {status} {reply}"):
        return
    idle_epoch = reply["stream_epoch"]
    check_stream_errors(checker, base)
    # WebSocket clients that are not this test's, such as an open UI page; client counts are relative to them
    others = get_status(base).get("counters", {}).get("ws_clients", 0)
    if others:
        print(f"note  {others} other WebSocket client(s) connected; client counts are checked relative to that")

    try:
        client = WebSocket(base)
    except (WebSocketRefused, OSError) as error:
        checker.check("ws: a client can connect", False, repr(error))
        return
    first = client.receive(EVENT_TIMEOUT)
    hello = parse(first[1]) if first and first[0] == "text" else None
    checker.check("ws: the first message is hello with the full status (SVC-04)",
                  isinstance(hello, dict) and hello.get("type") == "hello"
                  and isinstance(hello.get("status"), dict) and "api" in hello["status"]
                  and hello["status"].get("dfx", {}).get("state") == "IDLE", f"got {str(first)[:120]}")
    checker.check("ws: no frames while the stream is stopped", not client.frames(seconds=0.4))

    status, reply = put_json(base, "/api/v1/stream", {"run": True})
    epoch = reply.get("stream_epoch") if isinstance(reply, dict) else None
    if not checker.check("stream: start request gives ACTIVE and the next epoch",
                         status == 200 and reply.get("run") is True and reply.get("state") == "ACTIVE"
                         and epoch == idle_epoch + 1, f"got {status} {reply}"):
        client.close()
        return
    event = client.next_event("epoch") or {}
    radio = get_status(base).get("radio", {})
    checker.check("ws: epoch event describes the stream",
                  event.get("stream_epoch") == epoch and event.get("profile") == "null-v1"
                  and event.get("module_id") == 1 and event.get("payload_format") == "TEST_U64"
                  and event.get("frame_bytes") == 32 + 8 * NULL_V1_DEFAULTS["payload_words"]
                  and event.get("input_samples_per_frame") == 0
                  and event.get("sample_rate_sps") == radio.get("sample_rate_sps")
                  and event.get("center_frequency_hz") == radio.get("center_frequency_hz")
                  and event.get("parameters") == NULL_V1_DEFAULTS, f"got {event}")
    frames = client.frames(count=5, epoch=epoch)
    problems = frame_problems(frames, epoch, event.get("frame_bytes", 0))
    checker.check("ws: five binary frames with a valid header and the module's payload (SVC-05)",
                  len(frames) == 5 and not problems, f"{len(frames)} frames; " + "; ".join(problems))
    body = get_status(base)
    checker.check("status: ACTIVE, the same epoch, frames counted while the stream runs",
                  body.get("dfx", {}).get("state") == "ACTIVE" and body["dfx"].get("stream_epoch") == epoch
                  and body.get("counters", {}).get("output_frames", 0) > 0
                  and body["counters"].get("ws_frames_sent", 0) >= 5 and body["counters"].get("ws_clients") == others + 1,
                  f"dfx {body.get('dfx')}, counters {body.get('counters')}")
    event = client.next_event("status") or {}
    checker.check("ws: periodic status event carries dfx, radio, counters and fpga_manager",
                  all(isinstance(event.get(key), dict) for key in ("dfx", "radio", "counters", "fpga_manager"))
                  and event.get("dfx", {}).get("stream_epoch") == epoch, f"got keys {sorted(event)}")
    status, reply = put_json(base, "/api/v1/stream", {"run": True})
    checker.check("stream: starting a running stream changes nothing",
                  status == 200 and reply.get("stream_epoch") == epoch, f"got {status} {reply}")

    late = WebSocket(base)
    kinds = [parse(message[1]).get("type") if message and message[0] == "text" else None
             for message in (late.receive(EVENT_TIMEOUT), late.receive(EVENT_TIMEOUT), late.receive(EVENT_TIMEOUT))]
    spectrum_runs = get_status(base).get("spectrum", {}).get("state") == "RUNNING"
    checker.check("ws: a client joining mid-stream gets hello, then the current epoch event of each running stream",
                  kinds[:2] == ["hello", "epoch"] and (not spectrum_runs or kinds[2] == "spectrum_epoch"),
                  f"got {kinds}")
    late.close()

    small = {"frame_period_us": 20000, "payload_words": 16}
    status, reply = put_json(base, "/api/v1/mode/parameters", {"parameters": small})
    checker.check("parameters: new values accepted and returned",
                  status == 200 and isinstance(reply, dict) and reply.get("parameters") == small,
                  f"got {status} {reply}")
    end = client.next_event("stream_end") or {}
    event = client.next_event("epoch") or {}
    checker.check("ws: a parameter change ends the epoch and starts the next one",
                  end.get("stream_epoch") == epoch and end.get("reason") == "parameter_change"
                  and event.get("stream_epoch") == epoch + 1 and event.get("parameters") == small
                  and event.get("frame_bytes") == 32 + 8 * small["payload_words"], f"got {end} then {event}")
    epoch += 1
    frames = client.frames(count=5, epoch=epoch)
    problems = frame_problems(frames, epoch, 32 + 8 * small["payload_words"])
    checker.check("ws: frames of the new epoch have the new size and restart their sequence",
                  len(frames) == 5 and not problems and frames[0][0][7] < 50,
                  f"{len(frames)} frames; " + "; ".join(problems))
    checker.check("status: module parameters show the new values",
                  (get_status(base).get("module") or {}).get("parameters") == small)

    put_json(base, "/api/v1/mode/parameters", {"parameters": {"frame_period_us": 5000}})
    epoch += 1
    client.next_event("epoch")
    window = 3
    frames = client.frames(seconds=window, epoch=epoch)
    checker.check("ws: a 200 frames/s module is forwarded at about 20 frames/s, flagged RATE_LIMITED",
                  WS_FRAMES_PER_SECOND * window * 0.6 <= len(frames) <= WS_FRAMES_PER_SECOND * window + 4
                  and all(header[3] & WS_FLAG_RATE_LIMITED for header, _ in frames[1:]),
                  f"{len(frames)} frames in {window} s")

    original_rate = radio.get("sample_rate_sps")
    other_rate = 4000000 if original_rate != 4000000 else 8000000
    put_json(base, "/api/v1/radio", {"sample_rate_sps": other_rate})
    end = client.next_event("stream_end") or {}
    event = client.next_event("epoch") or {}
    checker.check("ws: a sample-rate change restarts the stream under a new epoch",
                  end.get("reason") == "radio_change" and end.get("stream_epoch") == epoch
                  and event.get("stream_epoch") == epoch + 1 and event.get("sample_rate_sps") == other_rate,
                  f"got {end} then {event}")
    put_json(base, "/api/v1/radio", {"sample_rate_sps": original_rate})
    epoch += 2
    client.next_event("epoch")

    check_stalled_client(checker, base, client, memory_kb)

    extra = []
    try:
        while len(extra) < WS_CLIENT_LIMIT - 1 - others:
            extra.append(WebSocket(base))
        try:
            WebSocket(base).close()
            refused = None
        except WebSocketRefused as error:
            refused = error.args[0]
        checker.check(f"ws: a client beyond the limit of {WS_CLIENT_LIMIT} is refused with 409", refused == 409,
                      f"got {refused}")
    except (WebSocketRefused, OSError) as error:
        checker.check(f"ws: {WS_CLIENT_LIMIT} clients can connect at once", False, repr(error))
    for other in extra:
        other.close()

    status, reply = put_json(base, "/api/v1/stream", {"run": False})
    end = client.next_event("stream_end") or {}
    checker.check("stream: stop gives IDLE and a stream_end event with reason stopped",
                  status == 200 and reply.get("state") == "IDLE" and end.get("reason") == "stopped",
                  f"got {status} {reply}, event {end}")
    client.frames(seconds=0.3)
    checker.check("ws: no frames after the stream stopped", not client.frames(seconds=0.5))
    client.close()
    put_json(base, "/api/v1/mode/parameters", {"parameters": NULL_V1_DEFAULTS})
    deadline = time.monotonic() + EVENT_TIMEOUT
    while time.monotonic() < deadline and get_status(base).get("counters", {}).get("ws_clients") != others:
        time.sleep(0.2)
    body = get_status(base)
    checker.check("status: no clients left, stream IDLE, default parameters back",
                  body.get("counters", {}).get("ws_clients") == others and body.get("dfx", {}).get("state") == "IDLE"
                  and (body.get("module") or {}).get("parameters") == NULL_V1_DEFAULTS,
                  f"counters {body.get('counters')}, dfx {body.get('dfx')}")


def check_stalled_client(checker, base, client, memory_kb):
    """A client that stops reading must cost frames for itself only (SVC-09)."""
    large = {"frame_period_us": 20000, "payload_words": 8188}
    put_json(base, "/api/v1/mode/parameters", {"parameters": large})
    event = client.next_event("epoch") or {}
    epoch = event.get("stream_epoch")
    try:
        stalled = WebSocket(base, receive_buffer=4096)
    except (WebSocketRefused, OSError) as error:
        checker.check("ws: a second client can connect for the overload test", False, repr(error))
        return
    before = get_status(base).get("counters", {})
    start = time.monotonic()
    frames = client.frames(seconds=STALL_FILL_SECONDS, epoch=epoch)
    filled = get_status(base).get("counters", {})
    memory_filled = memory_kb() if memory_kb else None
    frames += client.frames(seconds=STALL_HOLD_SECONDS, epoch=epoch)
    slowest = 0.0
    for _ in range(5):
        began = time.monotonic()
        after = get_status(base).get("counters", {})
        slowest = max(slowest, time.monotonic() - began)
    elapsed = time.monotonic() - start
    problems = frame_problems(frames, epoch, 32 + 8 * large["payload_words"])
    rate = len(frames) / elapsed
    checker.check("overload: the reading client keeps its frames while another client is stalled",
                  rate >= WS_FRAMES_PER_SECOND * 0.5 and not problems,
                  f"{rate:.1f} frames/s; " + "; ".join(problems))
    checker.check("overload: frames for the stalled client are dropped and counted (SVC-09)",
                  filled.get("ws_frames_dropped", 0) > before.get("ws_frames_dropped", 0)
                  and after.get("ws_frames_dropped", 0) > filled.get("ws_frames_dropped", 0),
                  f"ws_frames_dropped {before.get('ws_frames_dropped')} -> {filled.get('ws_frames_dropped')} "
                  f"-> {after.get('ws_frames_dropped')}")
    checker.check("overload: status requests stay fast", slowest < 1.0, f"slowest {slowest:.2f} s")
    if memory_kb:
        growth = memory_kb() - memory_filled
        checker.check("overload: memory stays flat while frames keep being dropped",
                      growth < MEMORY_GROWTH_LIMIT_KB, f"grew {growth} kB in {STALL_HOLD_SECONDS} s")
    stalled.close()
    put_json(base, "/api/v1/mode/parameters", {"parameters": NULL_V1_DEFAULTS})
    client.next_event("epoch")


def wait_settled(base, timeout=SWITCH_TIMEOUT):
    """Wait until no switch is running; returns the status body, or {} if one still is."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = get_status(base)
        if body.get("dfx", {}).get("state") not in (None, "SWITCHING"):
            return body
        time.sleep(0.05)
    return {}


def post_mode(base, body):
    status, _, payload = request(base, "POST", "/api/v1/mode", body)
    return status, parse(payload)


def collect_transition(client, transition_id, timeout=SWITCH_TIMEOUT):
    """Read WebSocket events until the given transition ends; returns (stages, final event, other events)."""
    stages, others = [], []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = client.receive(deadline - time.monotonic())
        if message is None or message[0] == "close":
            break
        if message[0] != "text":
            continue
        event = parse(message[1]) or {}
        if event.get("type") != "transition" or event.get("transition_id") != transition_id:
            others.append(event)
        elif "outcome" in event:
            return stages, event, others
        else:
            stages.append(event.get("stage"))
    return stages, None, others


def check_mode_errors(checker, base):
    for name, body, status, code, field in (
            ("mode: an empty request", {}, 400, "invalid_value", "profile"),
            ("mode: an unknown field", {"profile": "null-v1", "partial": "/tmp/x.bit"}, 400, "unknown_field", "partial"),
            ("mode: a profile that is not in the manifest", {"profile": "no-such-mode"}, 404, "not_found", "profile"),
            ("mode: a path as the profile name", {"profile": "../null_v1"}, 404, "not_found", "profile"),
            ("mode: a parameter outside the profile's schema", {"profile": "null-v1", "parameters": {"payload_words": 9000}},
             400, "out_of_range", "payload_words"),
            ("mode: a parameter the profile does not have", {"profile": "null-v1", "parameters": {"bogus": 1}},
             400, "unknown_field", "bogus")):
        before = get_status(base)
        got, reply = post_mode(base, body)
        error = reply.get("error", {}) if isinstance(reply, dict) else {}
        after = get_status(base)
        checker.check(f"{name} gives {status} {code}, nothing changed",
                      got == status and error.get("code") == code and error.get("field") == field
                      and before.get("dfx") == after.get("dfx"), f"got {got} {error}")


def check_mode(checker, base, timing_strict):
    """POST /api/v1/mode: refusals, a switch with its events, and requests made during a switch."""
    check_mode_errors(checker, base)
    put_json(base, "/api/v1/stream", {"run": True})
    before = wait_settled(base)
    try:
        client = WebSocket(base)
    except (WebSocketRefused, OSError) as error:
        checker.check("mode: a WebSocket client can connect", False, repr(error))
        return
    client.next_event("hello")

    status, reply = post_mode(base, {"profile": "null-v1", "parameters": {"frame_period_us": 50000}})
    transition = reply.get("transition_id") if isinstance(reply, dict) else None
    if not checker.check("mode: a request is accepted with 202, SWITCHING and the next transition ID",
                         status == 202 and reply.get("state") == "SWITCHING"
                         and transition == before["dfx"]["transition_id"] + 1, f"got {status} {reply}"):
        client.close()
        return
    # sent while the switch runs: a second mode request, a status read and a stream request
    second_status, second = post_mode(base, {"profile": "null-v1"})
    began = time.monotonic()
    during = get_status(base)
    status_seconds = time.monotonic() - began
    in_switch = during.get("dfx", {}).get("state") == "SWITCHING"
    queued_status, queued = put_json(base, "/api/v1/stream", {"run": True})
    after_queued = get_status(base)
    if in_switch or timing_strict:
        checker.check("mode: a second request during the switch is refused with 409 busy (DFX-02)",
                      second_status == 409 and second.get("error", {}).get("code") == "busy", f"got {second_status} {second}")
        checker.check("mode: status is answered at once during the switch, with no module and a stage",
                      in_switch and status_seconds < 0.3 and during.get("module") is None
                      and during["dfx"].get("stage") in SWITCH_STAGES and during["dfx"].get("transition_id") == transition,
                      f"{status_seconds:.2f} s, dfx {during.get('dfx')}")
        checker.check("mode: a stream request during the switch waits and is answered after it",
                      queued_status == 200 and queued.get("state") == "ACTIVE"
                      and after_queued.get("dfx", {}).get("state") == "ACTIVE", f"got {queued_status} {queued}")
    else:
        checker.skip("mode: requests during the switch", "the switch had ended before they were sent")

    stages, final, others = collect_transition(client, transition)
    checker.check("ws: transition events name every stage in order", stages == SWITCH_STAGES, f"got {stages}")
    checker.check("ws: the transition ends with outcome ok in ACTIVE",
                  isinstance(final, dict) and final.get("outcome") == "ok" and final.get("state") == "ACTIVE"
                  and final.get("stage") is None, f"got {final}")
    ends = [event for event in others if event.get("type") == "stream_end"]
    # a client that connects while a stream runs is first sent that stream's epoch event, which is not news here
    epochs = [event for event in others if event.get("type") == "epoch"
              and event.get("stream_epoch") != before["dfx"]["stream_epoch"]]
    checker.check("ws: the old stream ends with reason switch and a new epoch follows (DFX-08)",
                  len(ends) == 1 and ends[0].get("reason") == "switch"
                  and ends[0].get("stream_epoch") == before["dfx"]["stream_epoch"] and len(epochs) == 1
                  and epochs[0].get("stream_epoch") == before["dfx"]["stream_epoch"] + 1
                  and epochs[0].get("parameters") == {**NULL_V1_DEFAULTS, "frame_period_us": 50000},
                  f"ends {ends}, epochs {epochs}")
    after = wait_settled(base)
    module = after.get("module") or {}
    checker.check("status after the switch: ACTIVE, module verified, parameters from the request, no error (DFX-15)",
                  after.get("dfx", {}).get("state") == "ACTIVE" and after["dfx"].get("transition_id") == transition
                  and after["dfx"].get("stage") is None and after["dfx"].get("last_error") == before["dfx"].get("last_error")
                  and module.get("profile") == "null-v1"
                  and module.get("parameters") == {**NULL_V1_DEFAULTS, "frame_period_us": 50000}
                  and after["counters"]["switch_failures"] == before["counters"]["switch_failures"],
                  f"dfx {after.get('dfx')}, module {module}")
    epoch = after.get("dfx", {}).get("stream_epoch")
    frames = client.frames(count=5, epoch=epoch)
    problems = frame_problems(frames, epoch, module.get("frame_bytes", 0))
    checker.check("ws: frames of the new epoch arrive from the reloaded module",
                  len(frames) == 5 and not problems, f"{len(frames)} frames; " + "; ".join(problems))

    # a client with no WebSocket follows the switch by polling status; also puts the default parameters back
    status, reply = post_mode(base, {"profile": "null-v1"})
    transition = reply.get("transition_id") if isinstance(reply, dict) else None
    after = wait_settled(base)
    checker.check("mode: a switch with no parameters starts the module with its defaults",
                  status == 202 and after.get("dfx", {}).get("state") == "ACTIVE"
                  and after["dfx"].get("transition_id") == transition
                  and (after.get("module") or {}).get("parameters") == NULL_V1_DEFAULTS
                  and after["dfx"].get("stream_epoch") == epoch + 1, f"got {status}, dfx {after.get('dfx')}")
    client.close()


FM_PROFILE = "fm-v1"
FM_MODULE_ID = 4
PAYLOAD_FORMAT_AUDIO_S32 = 6
FM_STATION_HZ = 99900000
FM_DEFAULTS = {"width": "broadcast", "deemphasis": "75us", "frame_samples": 1920, "squelch_dbfs": "off",
               "squelch_hysteresis_db": 3, "monitor": False}
FM_LOAD_RATE_SPS = 30720000
FM_LOAD_BANDWIDTH_HZ = 22000000
FM_PARK_SPOTS = [97000000 + 100000 * k for k in range(21)]
FM_DECIMATION_AT_LOAD = 64
FM_HEADER_BYTES = 40
FM_READOUTS = struct.Struct("<iI")
FM_NO_POWER = -2 ** 31
FM_NO_SWING = 2 ** 32 - 1
FM_SAMPLE_SQUELCHED = 1
FM_SAMPLE_SETTLING = 2
FM_FADE_SAMPLES = 240
FM_RETUNE_MARK = 432
FM_FULL_SCALE = 2 ** 31
# every frame, outside the 20 per second limit: 25 per second at 1920 samples
FM_MIN_FRAMES_PER_SECOND = 23
# the mock: a 1 kHz tone at full modulation, a station at 99.9 MHz, -20 dBFS, its carrier 250 Hz high, the
# quietest spot near 98.0 MHz at 97.4 MHz
FAKE_FM_PEAK_DBFS = 20 * math.log10(20480 / 32768)
FAKE_FM_RMS_DBFS = FAKE_FM_PEAK_DBFS - 10 * math.log10(2)
FAKE_FM_STATION_CENTI_DB = -2000
FAKE_FM_SWING_HZ = 75000
FAKE_FM_OFFSET_HZ = 250
FAKE_FM_QUIET_HZ = 97400000
FM_LEVEL_TOLERANCE_DB = 0.1
# a radio rate that shows 3.84 MHz of the band, and a station out of its range from any spot within 1 MHz of 98.0 MHz
# and from FM_STATION_HZ
FM_NARROW_RATE_SPS = 3840000
FM_FAR_STATION_HZ = 95100000


def fm_frames(base, seconds, epoch, action=None):
    """fm-v1 frames for some seconds on a new client, after running action: (header, samples, readouts or None) each.

    A new client sees only frames sent from its connection on, never ones queued before a change.
    """
    frames = []
    client = WebSocket(base)
    try:
        client.next_event("hello")
        if action:
            action()
        received = client.frames(seconds=seconds, epoch=epoch, with_extension=True)
    finally:
        client.close()
    for header, payload, extension in received:
        samples = struct.unpack(f"<{len(payload) // 4}i", payload[:len(payload) // 4 * 4])
        frames.append((header, samples, FM_READOUTS.unpack(extension) if len(extension) == FM_READOUTS.size else None))
    return frames


def fm_frame_problems(frames, epoch, frame_samples):
    """Check fm-v1 frame headers, sizes and readouts; returns a list of problems."""
    problems, last_sequence = [], -1
    for header, samples, readouts in frames:
        (version, header_bytes, frame_type, _service_flags, module_id, payload_format, stream_epoch, sequence,
         _first_sample_index, payload_bytes, _module_flags) = header
        label = f"frame {sequence}"
        if (version, header_bytes, frame_type) != (1, FM_HEADER_BYTES, WS_FRAME_TYPE_MODULE):
            problems.append(f"{label}: version, header size or type is {(version, header_bytes, frame_type)}")
        if (module_id, payload_format, stream_epoch) != (FM_MODULE_ID, PAYLOAD_FORMAT_AUDIO_S32, epoch):
            problems.append(f"{label}: module {module_id}, payload format {payload_format}, epoch {stream_epoch}")
        if payload_bytes != 4 * frame_samples or len(samples) != frame_samples:
            problems.append(f"{label}: payload_bytes {payload_bytes}, {len(samples)} samples, expected {frame_samples}")
        if readouts is None:
            problems.append(f"{label}: no readouts after the header")
        if sequence <= last_sequence:
            problems.append(f"{label}: sequence did not go up from {last_sequence}")
        last_sequence = sequence
    return problems[:6]


def fm_audio(sample):
    """The audio of a sample, without its flag bits, as a fraction of full scale."""
    return (sample & ~0xFF) / FM_FULL_SCALE


def fm_marked_runs(samples, bit):
    """(start, length) of each stretch of samples marked with bit that begins and ends inside them."""
    runs, start = [], None
    for index, sample in enumerate(samples):
        if sample & bit and start is None:
            start = index
        elif not sample & bit and start is not None:
            if start > 0:
                runs.append((start, index - start))
            start = None
    return runs


def fm_contiguous(frames):
    """The samples of the longest run of frames with no gap in their sequence numbers."""
    best, current, last = [], [], None
    for header, samples, _ in frames:
        current = current + list(samples) if last is not None and header[7] == last + 1 else list(samples)
        last = header[7]
        best = current if len(current) > len(best) else best
    return best


def fm_put(base, parameters):
    return put_json(base, "/api/v1/mode/parameters", {"parameters": parameters})


def check_fm_schema(checker, profile):
    schema = {parameter.get("name"): parameter for parameter in profile.get("parameters", [])}
    station, deemphasis, squelch = schema.get("station_hz", {}), schema.get("deemphasis", {}), schema.get("squelch_dbfs", {})
    checker.check("fm: the profile lists its seven parameters in order, and is offered",
                  [parameter.get("name") for parameter in profile.get("parameters", [])]
                  == ["station_hz", *FM_DEFAULTS] and profile.get("offered") is True
                  and profile.get("payload_format") == "AUDIO_S32" and profile.get("module_id") == FM_MODULE_ID,
                  f"got {list(schema)}, offered {profile.get('offered')}")
    checker.check("fm: station_hz is required, with no default, live, 88.1 to 107.9 MHz",
                  station.get("required") is True and station.get("default") is None and station.get("live") is True
                  and station.get("min") == 88100000 and station.get("max") == 107900000, f"got {station}")
    checker.check("fm: defaults, enum values and which parameters are live",
                  {name: schema.get(name, {}).get("default") for name in FM_DEFAULTS} == FM_DEFAULTS
                  and deemphasis.get("values") == ["75us", "50us", "off"] and schema.get("width", {}).get("values") == ["broadcast"]
                  and squelch.get("accepts_off") is True and squelch.get("type") == "number"
                  and schema.get("frame_samples", {}).get("step") == 4
                  and [name for name in schema if schema[name].get("live")]
                  == ["station_hz", "deemphasis", "squelch_dbfs", "squelch_hysteresis_db", "monitor"], f"got {schema}")


def check_fm_errors(checker, base):
    for name, parameters, status, code, field in (
            ("a load with no station_hz", {}, 400, "invalid_value", "station_hz"),
            ("a station outside the band", {"station_hz": 87500000}, 400, "out_of_range", "station_hz"),
            ("a de-emphasis not listed", {"station_hz": FM_STATION_HZ, "deemphasis": "25us"}, 400, "invalid_value",
             "deemphasis"),
            ("frame_samples not a multiple of 4", {"station_hz": FM_STATION_HZ, "frame_samples": 50}, 400,
             "out_of_range", "frame_samples"),
            ("a squelch word other than off", {"station_hz": FM_STATION_HZ, "squelch_dbfs": "on"}, 400,
             "invalid_value", "squelch_dbfs"),
            ("monitor as a number", {"station_hz": FM_STATION_HZ, "monitor": 1}, 400, "invalid_value", "monitor")):
        before = get_status(base)
        got, reply = post_mode(base, {"profile": FM_PROFILE, "parameters": parameters})
        error = reply.get("error", {}) if isinstance(reply, dict) else {}
        after = get_status(base)
        checker.check(f"fm: {name} gives {status} {code}, nothing changed",
                      got == status and error.get("code") == code and error.get("field") == field
                      and before.get("dfx") == after.get("dfx"), f"got {got} {error}")


def check_fm_audio(checker, base, epoch, synthetic):
    """Frames, readouts, the status readouts and, on the mock, the tone's level."""
    seconds = 2.0
    frames = fm_frames(base, seconds, epoch)
    rate = len(frames) / seconds
    problems = fm_frame_problems(frames, epoch, FM_DEFAULTS["frame_samples"])
    checker.check("fm: every audio frame arrives, outside the 20 per second limit, with readouts after a "
                  "40-byte header", not problems and rate >= FM_MIN_FRAMES_PER_SECOND,
                  f"{len(frames)} frames, {rate:.1f} per second; " + "; ".join(problems))
    readouts = [entry[2] for entry in frames[-10:] if entry[2]]
    valid = [values for values in readouts if values[0] != FM_NO_POWER and values[1] != FM_NO_SWING]
    detail = f"last {readouts[-1] if readouts else None}"
    if synthetic:
        checker.check("fm: each frame carries the mock station's channel power and its 75 kHz swing",
                      len(valid) == len(readouts) > 0 and all(abs(power - FAKE_FM_STATION_CENTI_DB) <= 5
                                                              and abs(swing - FAKE_FM_SWING_HZ) <= 100
                                                              for power, swing in valid), detail)
        clean = [entry[1] for entry in frames if entry[1] and not any(sample & 0xFF for sample in entry[1])]
        if clean:
            audio = [fm_audio(sample) for sample in clean[-1]]
            peak = 20 * math.log10(max(abs(value) for value in audio))
            rms = 10 * math.log10(sum(value * value for value in audio) / len(audio))
            checker.check("fm: the mock's 1 kHz tone at full modulation reads -4.1 dBFS peak and -7.1 dBFS RMS",
                          abs(peak - FAKE_FM_PEAK_DBFS) <= FM_LEVEL_TOLERANCE_DB
                          and abs(rms - FAKE_FM_RMS_DBFS) <= FM_LEVEL_TOLERANCE_DB, f"peak {peak:.2f}, RMS {rms:.2f}")
        else:
            checker.check("fm: the mock's tone arrives unmarked", False, "every frame had a flag bit set")
    else:
        checker.check("fm: each frame carries a channel power and a swing", len(valid) == len(readouts) > 0, detail)
    time.sleep(2.5)
    status = get_status(base)
    module = status.get("module") or {}
    values = module.get("readouts") or {}
    offset = values.get("frequency_offset_hz")
    checker.check("fm: the status reports the readouts and the frequency offset averaged over seconds",
                  isinstance(values.get("channel_power_dbfs"), (int, float)) and isinstance(values.get("swing_hz"), (int, float))
                  and isinstance(offset, (int, float)) and values.get("offset_seconds", 0) >= 1
                  and (not synthetic or abs(offset - FAKE_FM_OFFSET_HZ) <= 1)
                  and isinstance(status.get("counters", {}).get("frame_wait_max_ms"), (int, float)), f"got {values}")


def check_fm_live(checker, base, epoch):
    """Live writes: a retune marked and muted with fades, squelch and monitor, de-emphasis; then a restart."""
    replies = []
    frames = fm_frames(base, 1.0, epoch, lambda: replies.append(fm_put(base, {"station_hz": FM_STATION_HZ - 200000})))
    status, reply = replies[0]
    fm_put(base, {"station_hz": FM_STATION_HZ})
    samples = fm_contiguous(frames)
    runs = fm_marked_runs(samples, FM_SAMPLE_SETTLING)
    muted = all(all(sample & ~0xFF == 0 for sample in samples[start + FM_FADE_SAMPLES:start + length])
                and abs(fm_audio(samples[start + length])) <= 1 / FM_FADE_SAMPLES for start, length in runs)
    checker.check("fm: a station change is live: same epoch, 432 samples SETTLING, muted after a 5 ms fade and "
                  "faded back in",
                  status == 200 and reply.get("parameters", {}).get("station_hz") == FM_STATION_HZ - 200000
                  and get_status(base)["dfx"]["stream_epoch"] == epoch and runs
                  and all(length == FM_RETUNE_MARK for _, length in runs) and muted,
                  f"got {status}, runs {runs}, muted {muted}")

    status, _ = fm_put(base, {"squelch_dbfs": 0})
    time.sleep(0.3)
    closed = fm_frames(base, 0.5, epoch)
    fm_put(base, {"monitor": True})
    time.sleep(0.2)
    monitored = fm_frames(base, 0.5, epoch)
    fm_put(base, {"squelch_dbfs": "off", "monitor": False})
    time.sleep(0.3)
    opened = fm_frames(base, 0.5, epoch)
    closed_samples = [sample for entry in closed[1:] for sample in entry[1]]
    monitored_samples = [sample for entry in monitored[1:] for sample in entry[1]]
    open_samples = [sample for entry in opened[1:] for sample in entry[1]]
    checker.check("fm: a squelch above the signal marks every sample SQUELCHED and the service mutes them; monitor "
                  "plays them; off clears the mark",
                  status == 200 and closed_samples and monitored_samples and open_samples
                  and all(sample & FM_SAMPLE_SQUELCHED and sample & ~0xFF == 0 for sample in closed_samples)
                  and all(sample & FM_SAMPLE_SQUELCHED for sample in monitored_samples)
                  and any(sample & ~0xFF for sample in monitored_samples)
                  and not any(sample & FM_SAMPLE_SQUELCHED for sample in open_samples),
                  f"{len(closed_samples)}, {len(monitored_samples)}, {len(open_samples)} samples")

    status, reply = fm_put(base, {"deemphasis": "50us", "squelch_hysteresis_db": 4.5})
    checker.check("fm: de-emphasis and hysteresis are live: same epoch, values read back",
                  status == 200 and reply.get("parameters", {}).get("deemphasis") == "50us"
                  and reply["parameters"].get("squelch_hysteresis_db") == 4.5
                  and get_status(base)["dfx"]["stream_epoch"] == epoch, f"got {status} {reply}")
    fm_put(base, {"deemphasis": "75us", "squelch_hysteresis_db": 3})
    status, reply = fm_put(base, {"frame_samples": 960})
    after = get_status(base)
    new_epoch = after.get("dfx", {}).get("stream_epoch")
    frames = fm_frames(base, 0.5, new_epoch)
    checker.check("fm: frame_samples takes a restart: a new epoch with frames of the new size",
                  status == 200 and new_epoch == epoch + 1 and frames and not fm_frame_problems(frames, new_epoch, 960),
                  f"got {status}, epoch {new_epoch}, {len(frames)} frames")
    fm_put(base, {"frame_samples": FM_DEFAULTS["frame_samples"]})
    return get_status(base)["dfx"]["stream_epoch"]


def fm_center_problem(base, station_hz):
    """What is wrong with the radio's center for a station at the settings held now, or an empty string."""
    status = get_status(base)
    radio, parameters = status["radio"], status["module"]["parameters"]
    offset = abs(radio["center_frequency_hz"] - station_hz)
    usable = min(radio["sample_rate_sps"], radio["rf_bandwidth_hz"]) / 2 - 100000
    clear = min(150000, usable) - FREQUENCY_TOLERANCE_HZ
    if parameters["station_hz"] != station_hz or status["dfx"]["state"] != "ACTIVE":
        return f"station {parameters['station_hz']}, state {status['dfx']['state']}"
    if not clear <= offset <= usable + FREQUENCY_TOLERANCE_HZ:
        return f"center {radio['center_frequency_hz']}, {offset} Hz from the station, usable {usable:.0f} Hz"
    return ""


def check_fm_narrow(checker, base, synthetic):
    """Settings and stations out of reach from the center: the center moves, the station never does."""
    def park_problem():
        """Whether a park at the settings held now agrees with the center the service chose."""
        chosen = read_radio(base)["center_frequency_hz"]
        status, _, payload = request(base, "POST", "/api/v1/mode/park", {})
        park = (parse(payload) or {}).get("park") or {}
        spots = park.get("spots") or []
        quietest = min((spot["channel_power_dbfs"] for spot in spots), default=None)
        picked = next((spot for spot in spots if spot["frequency_hz"] == park.get("center_frequency_hz")), {})
        if status != 200 or not spots or picked.get("channel_power_dbfs") != quietest:
            return f"park gives {status} {park}"
        if synthetic and abs(chosen - park["center_frequency_hz"]) > FREQUENCY_TOLERANCE_HZ:
            return f"chose {chosen}, the quietest is {park['center_frequency_hz']}"
        return ""

    fm_put(base, {"station_hz": FM_FAR_STATION_HZ})
    status, reply = put_radio(base, {"sample_rate_sps": FM_NARROW_RATE_SPS})
    radio = (reply or {}).get("radio", {})
    adjusted = [entry["field"] for entry in radio.get("warnings", []) if entry["code"] == "adjusted"]
    problem = fm_center_problem(base, FM_FAR_STATION_HZ)
    checker.check("fm: a rate too narrow for the station is taken, the bandwidth narrowed to it and the center moving into range",
                  status == 200 and radio.get("sample_rate_sps") == FM_NARROW_RATE_SPS and not problem
                  and radio.get("rf_bandwidth_hz") == FM_NARROW_RATE_SPS
                  and adjusted == ["rf_bandwidth_hz", "center_frequency_hz"]
                  and radio.get("center_frequency_hz") == read_radio(base)["center_frequency_hz"],
                  f"got {status} {reply}; {problem}")
    problem = park_problem() or fm_center_problem(base, FM_FAR_STATION_HZ)
    checker.check("fm: that center is the quietest spot in range, and a park at that rate works", not problem, problem)

    epoch = get_status(base)["dfx"]["stream_epoch"]
    status, reply = fm_put(base, {"station_hz": FM_STATION_HZ})
    problem = fm_center_problem(base, FM_STATION_HZ) or park_problem()
    checker.check("fm: a station out of range is tuned with a new center: same epoch",
                  status == 200 and reply["parameters"]["station_hz"] == FM_STATION_HZ and not problem
                  and get_status(base)["dfx"]["stream_epoch"] == epoch, f"got {status} {reply}; {problem}")
    status, reply = fm_put(base, {"station_hz": FM_FAR_STATION_HZ, "frame_samples": 960})
    problem = fm_center_problem(base, FM_FAR_STATION_HZ)
    checker.check("fm: a station out of range together with a parameter that restarts the stream",
                  status == 200 and not problem and get_status(base)["dfx"]["stream_epoch"] == epoch + 1,
                  f"got {status} {reply}; {problem}")
    fm_put(base, {"station_hz": FM_STATION_HZ, "frame_samples": FM_DEFAULTS["frame_samples"]})

    problems = []
    for bandwidth in (1000000, 200000):
        status, reply = put_radio(base, {"rf_bandwidth_hz": bandwidth})
        problem = fm_center_problem(base, FM_STATION_HZ)
        if status != 200 or problem:
            problems.append(f"{bandwidth}: {status} {problem or reply}")
    checker.check("fm: a narrow RF bandwidth keeps the station in range too, down to 200 kHz", not problems, "; ".join(problems))
    put_radio(base, {"rf_bandwidth_hz": FM_LOAD_BANDWIDTH_HZ})

    put_json(base, "/api/v1/stream", {"run": False})
    put_radio(base, {"sample_rate_sps": 5000000, "center_frequency_hz": 433000000})
    status, reply = put_json(base, "/api/v1/stream", {"run": True})
    problem = fm_center_problem(base, FM_STATION_HZ)
    checker.check("fm: a stream started after the radio went elsewhere brings it back to a rate and center it can use",
                  status == 200 and not problem
                  and abs(read_radio(base)["sample_rate_sps"] - 4800000) <= 1,
                  f"got {status} {reply}; {problem}")


def check_fm_radio(checker, base, epoch, synthetic):
    """The radio rules while fm-v1 runs, and the park."""
    radio = read_radio(base)
    status, reply = put_radio(base, {"sample_rate_sps": 20000000})
    after = get_status(base)
    checker.check("fm: a rate moves to the nearest whole multiple of 480 kHz, and the stream restarts",
                  status == 200 and (reply or {}).get("radio", {}).get("sample_rate_sps") == 20160000
                  and after["dfx"]["stream_epoch"] == epoch + 1, f"got {status} {reply}")
    put_radio(base, {"sample_rate_sps": FM_LOAD_RATE_SPS})
    epoch = get_status(base)["dfx"]["stream_epoch"]
    # automatic gain moves by itself between two reads
    before = {**read_radio(base), "gain_db": None}
    status, reply = put_radio(base, {"center_frequency_hz": FM_STATION_HZ + 15000000})
    checker.check("fm: a center that puts the station out of reach is refused with 409, the radio untouched",
                  status == 409 and (reply or {}).get("error", {}).get("code") == "wrong_state"
                  and {**read_radio(base), "gain_db": None} == before, f"got {status} {reply}")
    check_fm_narrow(checker, base, synthetic)
    put_radio(base, {"sample_rate_sps": FM_LOAD_RATE_SPS, "rf_bandwidth_hz": FM_LOAD_BANDWIDTH_HZ,
                     "center_frequency_hz": radio["center_frequency_hz"]})
    epoch = get_status(base)["dfx"]["stream_epoch"]
    status, reply = put_radio(base, {"center_frequency_hz": radio["center_frequency_hz"] + 300000})
    time.sleep(0.5)
    after = get_status(base)
    power = ((after.get("module") or {}).get("readouts") or {}).get("channel_power_dbfs")
    checker.check("fm: a center move retunes under the hold: same epoch, the station kept",
                  status == 200 and after["dfx"]["stream_epoch"] == epoch
                  and after["module"]["parameters"]["station_hz"] == FM_STATION_HZ
                  and (not synthetic or power == FAKE_FM_STATION_CENTI_DB / 100), f"got {status}, power {power}")

    replies = []
    frames = fm_frames(base, 1.0, epoch, lambda: replies.append(put_radio(base, {"gain_mode": "manual", "gain_db": 30})))
    put_radio(base, {key: before[key] for key in ("gain_mode", "gain_db") if key == "gain_mode" or before["gain_mode"] == "manual"})
    samples = fm_contiguous(frames)
    runs = fm_marked_runs(samples, FM_SAMPLE_SETTLING)
    loudest = max((abs(fm_audio(samples[start + k])) / (1 - k / FM_FADE_SAMPLES)
                   for start, _ in runs for k in range(FM_FADE_SAMPLES)), default=1.0)
    muted = all(sample & ~0xFF == 0 for start, length in runs for sample in samples[start + FM_FADE_SAMPLES:start + length])
    checker.check("fm: a gain change is live and waits for the 5 ms fade, so its noise is never heard",
                  replies[0][0] == 200 and get_status(base)["dfx"]["stream_epoch"] == epoch and len(runs) == 1 and muted
                  and (not synthetic or 20 * math.log10(loudest) <= FAKE_FM_PEAK_DBFS + FM_LEVEL_TOLERANCE_DB),
                  f"got {replies[0][0]}, runs {runs}, muted {muted}, loudest in the fade {20 * math.log10(loudest):.1f} dBFS")

    status, _, payload = request(base, "POST", "/api/v1/mode/park", {})
    reply = parse(payload) or {}
    park = reply.get("park") or {}
    spots = park.get("spots") or []
    center = (reply.get("radio") or {}).get("center_frequency_hz")
    checker.check("fm: POST /api/v1/mode/park reads the 21 spots and moves the center to the quietest, same epoch",
                  status == 200 and [spot.get("frequency_hz") for spot in spots] == FM_PARK_SPOTS
                  and all(isinstance(spot.get("channel_power_dbfs"), (int, float)) for spot in spots)
                  and park.get("center_frequency_hz") in FM_PARK_SPOTS
                  and abs(center - park["center_frequency_hz"]) <= FREQUENCY_TOLERANCE_HZ
                  and (not synthetic or park["center_frequency_hz"] == FAKE_FM_QUIET_HZ)
                  and get_status(base)["dfx"]["stream_epoch"] == epoch, f"got {status} {park.get('center_frequency_hz')}")
    status, _, payload = request(base, "POST", "/api/v1/mode/park", {"spots": 5})
    checker.check("fm: a park request with settings gives 400 unknown_field", status == 400
                  and (parse(payload) or {}).get("error", {}).get("code") == "unknown_field", f"got {status}")


def check_fm(checker, base, synthetic):
    """fm-v1 through the service: its schema, load and park, frames and readouts, live writes and radio rules."""
    listed = (parse(request(base, "GET", "/api/v1/profiles")[2]) or {}).get("profiles", [])
    profile = next((entry for entry in listed if entry.get("name") == FM_PROFILE), None)
    if not profile or not profile.get("loadable"):
        checker.skip("fm-v1 checks", "the profile is not installed")
        return
    check_fm_schema(checker, profile)
    check_fm_errors(checker, base)
    saved = read_radio(base)
    client = WebSocket(base)
    try:
        client.next_event("hello")
        status, reply = post_mode(base, {"profile": FM_PROFILE, "parameters": {"station_hz": FM_STATION_HZ}})
        transition = reply.get("transition_id") if isinstance(reply, dict) else None
        stages, final, others = collect_transition(client, transition)
        after = wait_settled(base)
        radio = after.get("radio", {})
        checker.check("fm: the load runs every stage and then PARK, ending ACTIVE",
                      status == 202 and stages == SWITCH_STAGES + ["PARK"] and isinstance(final, dict)
                      and final.get("outcome") == "ok" and final.get("state") == "ACTIVE", f"got {status}, {stages}")
        checker.check("fm: the load sets 30.72 MSPS and 22 MHz and parks the center on a spot within 1 MHz of 98.0 MHz",
                      radio.get("sample_rate_sps") == FM_LOAD_RATE_SPS and radio.get("rf_bandwidth_hz") == FM_LOAD_BANDWIDTH_HZ
                      and any(abs(radio.get("center_frequency_hz", 0) - spot) <= FREQUENCY_TOLERANCE_HZ for spot in FM_PARK_SPOTS)
                      and (not synthetic or radio["center_frequency_hz"] == FAKE_FM_QUIET_HZ), f"got {radio}")
        epochs = [event for event in others if event.get("type") == "epoch" and event.get("profile") == FM_PROFILE]
        expected = {"station_hz": FM_STATION_HZ, **FM_DEFAULTS}
        checker.check("fm: the epoch and the status carry the parameters, AUDIO_S32 and the input samples per frame",
                      len(epochs) == 1 and epochs[0].get("payload_format") == "AUDIO_S32"
                      and epochs[0].get("parameters") == expected
                      and epochs[0].get("input_samples_per_frame") == 10 * FM_DECIMATION_AT_LOAD * FM_DEFAULTS["frame_samples"]
                      and (after.get("module") or {}).get("parameters") == expected, f"epochs {epochs}")
        client.close()
        client = None
        epoch = after.get("dfx", {}).get("stream_epoch")
        check_fm_audio(checker, base, epoch, synthetic)
        epoch = check_fm_live(checker, base, epoch)
        check_fm_radio(checker, base, epoch, synthetic)
    finally:
        if client:
            client.close()
        post_mode(base, {"profile": "null-v1"})
        wait_settled(base)
        status, _, payload = request(base, "POST", "/api/v1/mode/park", {})
        checker.check("fm: the park is refused with 409 when fm-v1 is not running",
                      status == 409 and (parse(payload) or {}).get("error", {}).get("code") == "wrong_state", f"got {status}")
        put_radio(base, {key: saved[key] for key in ("center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz")})


def spectrum_problems(frames, epoch, size, synthetic, expected_type=WS_FRAME_TYPE_MODULE):
    """Check WebSocket frame headers and SPEC_AVG_PEAK_U16 payloads of N = size; returns a list of problems."""
    problems = []
    last_sequence = -1
    for header, payload in frames:
        (version, header_bytes, frame_type, _service_flags, module_id, payload_format, stream_epoch, sequence,
         _first_sample_index, payload_bytes, _module_flags) = header
        label = f"frame {sequence}"
        if (version, header_bytes, frame_type) != (1, WS_HEADER.size, expected_type):
            problems.append(f"{label}: version, header size or type is {(version, header_bytes, frame_type)}")
        if module_id != 3 or payload_format != PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16:
            problems.append(f"{label}: module {module_id}, payload format {payload_format}")
        if stream_epoch != epoch:
            problems.append(f"{label}: epoch {stream_epoch}, expected {epoch}")
        if sequence <= last_sequence:
            problems.append(f"{label}: sequence did not go up from {last_sequence}")
        last_sequence = sequence
        if payload_bytes != len(payload) or payload_bytes != 4 * size:
            problems.append(f"{label}: payload_bytes {payload_bytes}, message carries {len(payload)}, expected {4 * size}")
            continue
        values = struct.unpack(f"<{2 * size}H", payload)
        average, peak = values[:size], values[size:]
        if max(values) > SPECTRUM_VALUE_MAX:
            problems.append(f"{label}: value {max(values)} is above the format's largest")
        if any(peak[k] < average[k] for k in range(size)):
            problems.append(f"{label}: a peak value is below its average")
        if synthetic:
            tone, burst = size // 8, 3 * size // 8
            for name, part in (("average", average), ("peak", peak)):
                strongest = max(range(size), key=part.__getitem__)
                if strongest != tone or part[tone] != FAKE_TONE_VALUE:
                    problems.append(f"{label} {name}: strongest {part[strongest]} in bin {strongest}, "
                                    f"expected {FAKE_TONE_VALUE} in bin {tone}")
                if part[tone - 1] != FAKE_TONE_NEIGHBOR_VALUE or part[tone + 1] != FAKE_TONE_NEIGHBOR_VALUE:
                    problems.append(f"{label} {name}: the tone's neighbors read {part[tone - 1]} and {part[tone + 1]}")
                if sorted(part)[size // 2] >= FAKE_TONE_VALUE - 40 * 85:
                    problems.append(f"{label} {name}: the median bin is less than 40 dB under the tone")
            if peak[burst] != FAKE_BURST_VALUE:
                problems.append(f"{label}: the burst's peak reads {peak[burst]}, expected {FAKE_BURST_VALUE}")
    return problems[:6]


def check_spectrum(checker, base, synthetic):
    """One module replacing a different one: null-v1 to spectrum-v1, its rows, a size change, and back."""
    listed = (parse(request(base, "GET", "/api/v1/profiles")[2]) or {}).get("profiles", [])
    if not any(profile.get("name") == "spectrum-v1" and profile.get("loadable") for profile in listed):
        checker.skip("spectrum-v1 checks", "the profile is not installed")
        return
    put_json(base, "/api/v1/stream", {"run": True})
    before = wait_settled(base)
    try:
        client = WebSocket(base)
    except (WebSocketRefused, OSError) as error:
        checker.check("spectrum: a WebSocket client can connect", False, repr(error))
        return
    client.next_event("hello")
    try:
        status, reply = post_mode(base, {"profile": "spectrum-v1"})
        transition = reply.get("transition_id") if isinstance(reply, dict) else None
        if not checker.check("spectrum: a switch from null-v1 to spectrum-v1 is accepted", status == 202,
                             f"got {status} {reply}"):
            return
        stages, final, others = collect_transition(client, transition)
        size = 1 << SPECTRUM_V1_DEFAULTS["fft_log2"]
        epochs = [event for event in others if event.get("type") == "epoch"
                  and event.get("stream_epoch") != before["dfx"]["stream_epoch"]]
        event = epochs[0] if epochs else {}
        checker.check("spectrum: the switch ends ok and the new epoch describes spectrum-v1 rows",
                      stages == SWITCH_STAGES and isinstance(final, dict) and final.get("outcome") == "ok"
                      and len(epochs) == 1 and event.get("profile") == "spectrum-v1" and event.get("module_id") == 3
                      and event.get("payload_format") == "SPEC_AVG_PEAK_U16" and event.get("frame_bytes") == 32 + 4 * size
                      and event.get("input_samples_per_frame") == 0
                      and event.get("parameters") == SPECTRUM_V1_DEFAULTS, f"stages {stages}, final {final}, epochs {epochs}")
        after = wait_settled(base)
        module = after.get("module") or {}
        checker.check("status after the switch: spectrum-v1 verified with its default parameters, no error",
                      after.get("dfx", {}).get("state") == "ACTIVE" and module.get("profile") == "spectrum-v1"
                      and module.get("module_id") == 3 and module.get("frame_bytes") == 32 + 4 * size
                      and module.get("parameters") == SPECTRUM_V1_DEFAULTS
                      and after["dfx"].get("last_error") == before["dfx"].get("last_error")
                      and after["counters"]["switch_failures"] == before["counters"]["switch_failures"],
                      f"dfx {after.get('dfx')}, module {module}")
        epoch = after.get("dfx", {}).get("stream_epoch")
        client.frames(count=2, epoch=epoch)
        window = 2.0
        began = time.monotonic()
        frames = client.frames(seconds=window, epoch=epoch)
        rate = len(frames) / (time.monotonic() - began)
        problems = spectrum_problems(frames, epoch, size, synthetic)
        checker.check("ws: SPEC_AVG_PEAK_U16 rows of 1024 bins arrive at about 10 per second"
                      + (", with the fake's tone in bin N/8 and burst in 3N/8" if synthetic else ""),
                      SPECTRUM_ROWS_PER_SECOND[0] <= rate <= SPECTRUM_ROWS_PER_SECOND[1] and not problems,
                      f"{rate:.1f} rows/s; " + "; ".join(problems))

        status, reply = put_json(base, "/api/v1/mode/parameters", {"parameters": {"fft_log2": 13}})
        error = reply.get("error", {}) if isinstance(reply, dict) else {}
        checker.check("spectrum: an FFT size above the schema limit gives 400 out_of_range",
                      status == 400 and error.get("code") == "out_of_range" and error.get("field") == "fft_log2",
                      f"got {status} {error}")
        changed = {**SPECTRUM_V1_DEFAULTS, "fft_log2": 12, "avg_log2": 0}
        status, reply = put_json(base, "/api/v1/mode/parameters", {"parameters": {"fft_log2": 12, "avg_log2": 0}})
        event = client.next_event("epoch") or {}
        checker.check("spectrum: a new FFT size starts an epoch with the larger frame",
                      status == 200 and isinstance(reply, dict) and reply.get("parameters") == changed
                      and event.get("stream_epoch") == epoch + 1 and event.get("parameters") == changed
                      and event.get("frame_bytes") == 32 + 4 * 4096, f"got {status} {reply} then {event}")
        frames = client.frames(count=5, epoch=epoch + 1)
        problems = spectrum_problems(frames, epoch + 1, 4096, synthetic)
        checker.check("ws: rows of 4096 bins arrive after the change", len(frames) == 5 and not problems,
                      f"{len(frames)} frames; " + "; ".join(problems))
    finally:
        # also the way back: the test must end with null-v1 whatever failed above
        status, reply = post_mode(base, {"profile": "null-v1"})
        after = wait_settled(base)
        module = after.get("module") or {}
        epoch = after.get("dfx", {}).get("stream_epoch")
        frames = client.frames(count=5, epoch=epoch)
        problems = frame_problems(frames, epoch, module.get("frame_bytes", 0))
        checker.check("spectrum: switching back gives null-v1 with its defaults and TEST_U64 frames",
                      status == 202 and after.get("dfx", {}).get("state") == "ACTIVE" and module.get("profile") == "null-v1"
                      and module.get("parameters") == NULL_V1_DEFAULTS and len(frames) == 5 and not problems,
                      f"got {status}, module {module}, {len(frames)} frames; " + "; ".join(problems))
        client.close()


def automatic_avg_count(fft_log2, row_period_us, sample_rate_sps):
    """The FFTs per row the service must choose: the most whose blocks and the row's sending fit in the period."""
    size = 1 << fft_log2
    engine_ns = (1 + fft_log2 * (size // 2 + SPECTRUM_DRAIN_CYCLES) + size + SPECTRUM_DRAIN_CYCLES) * SPECTRUM_CLOCK_NS
    block_ns = max(engine_ns, size * 1_000_000_000 // sample_rate_sps)
    emit_ns = (size + SPECTRUM_EMIT_EXTRA_CYCLES) * SPECTRUM_CLOCK_NS
    return max(1, min(SPECTRUM_AVG_COUNT_MAX, (row_period_us * 1000 - emit_ns) // block_ns))


def automatic_parameters(sample_rate_sps, fft_log2=10, row_period_us=100000):
    """The static spectrum's parameters with automatic averaging at this sample rate, all but avg_log2."""
    return {"fft_log2": fft_log2, "avg_auto": True, "row_period_us": row_period_us,
            "avg_count": automatic_avg_count(fft_log2, row_period_us, sample_rate_sps)}


def without_log2(parameters):
    """Parameters less avg_log2, which the module ignores while avg_count is not 0"""
    return {name: value for name, value in (parameters or {}).items() if name != "avg_log2"}


def put_spectrum(base, body):
    """PUT /api/v1/spectrum; returns (status, the spectrum object of the reply or {}, the error of the reply or {})."""
    status, reply = put_json(base, "/api/v1/spectrum", body)
    reply = reply if isinstance(reply, dict) else {}
    return status, reply.get("spectrum") or {}, reply.get("error") or {}


def check_static_spectrum_errors(checker, base):
    before = get_status(base).get("spectrum")
    for name, body, code, field in (
            ("an unknown field", {"fft_log2": 10}, "unknown_field", "fft_log2"),
            ("run as a number", {"run": 1}, "invalid_value", "run"),
            ("parameters as a list", {"parameters": [10]}, "invalid_value", "parameters"),
            ("an unknown parameter", {"parameters": {"payload_words": 16}}, "unknown_field", "payload_words"),
            ("an FFT size above the limit", {"parameters": {"fft_log2": 13}}, "out_of_range", "fft_log2"),
            ("a fractional parameter", {"parameters": {"avg_log2": 1.5}}, "invalid_value", "avg_log2"),
            ("a valid parameter next to an invalid one", {"parameters": {"avg_log2": 2, "row_period_us": 10}},
             "out_of_range", "row_period_us"),
            ("avg_auto as a number", {"parameters": {"avg_auto": 1}}, "invalid_value", "avg_auto"),
            ("avg_log2 with avg_auto true", {"parameters": {"avg_auto": True, "avg_log2": 4}}, "invalid_value", "avg_log2"),
            ("avg_count with avg_auto true", {"parameters": {"avg_auto": True, "avg_count": 100}}, "invalid_value",
             "avg_count"),
            ("avg_count above the limit", {"parameters": {"avg_count": 65536}}, "out_of_range", "avg_count"),
    ):
        status, _, error = put_spectrum(base, body)
        after = get_status(base).get("spectrum") or {}
        checker.check(f"static spectrum: {name} gives 400 {code}, nothing changed",
                      status == 400 and error.get("code") == code and error.get("field") == field
                      and after.get("spectrum_epoch") == before.get("spectrum_epoch")
                      and after.get("parameters") == before.get("parameters"), f"got {status} {error}")
    check_error(checker, base, "GET", "/api/v1/spectrum", 405, "method_not_allowed")


def check_static_spectrum(checker, base, synthetic):
    """The always-on spectrum: its stream beside the module's, its parameters, and what it keeps through a switch."""
    body = get_status(base)
    spectrum = body.get("spectrum") or {}
    if spectrum.get("state") == "FAILED" and "no spectrum" in (spectrum.get("error") or ""):
        checker.skip("static spectrum checks", "the booted static design has no spectrum")
        return
    put_json(base, "/api/v1/stream", {"run": True})
    status, spectrum, _ = put_spectrum(base, {"run": True, "parameters": STATIC_SPECTRUM_DEFAULTS})
    rate = body.get("radio", {}).get("sample_rate_sps", 0)
    checker.check("static spectrum: with avg_auto it chooses the most FFTs per row that fit the row period",
                  status == 200 and without_log2(spectrum.get("parameters")) == automatic_parameters(rate),
                  f"at {rate} sps got {status} {spectrum.get('parameters')}, expected {automatic_parameters(rate)}")
    status, spectrum, _ = put_spectrum(base, {"parameters": {"avg_auto": False, "avg_count": 1568}})
    checker.check("static spectrum: without avg_auto, avg_count names any number of FFTs per row",
                  status == 200 and spectrum.get("parameters", {}).get("avg_count") == 1568
                  and spectrum.get("parameters", {}).get("avg_auto") is False, f"got {status} {spectrum.get('parameters')}")
    status, spectrum, _ = put_spectrum(base, {"parameters": {"avg_log2": 3}})
    checker.check("static spectrum: avg_log2 named alone sets 2^avg_log2 FFTs per row, avg_count back to 0",
                  status == 200 and spectrum.get("parameters", {}).get("avg_log2") == 3
                  and spectrum.get("parameters", {}).get("avg_count") == 0, f"got {status} {spectrum.get('parameters')}")
    status, spectrum, _ = put_spectrum(base, {"run": True, "parameters": STATIC_SPECTRUM_FIXED})
    size = 1 << STATIC_SPECTRUM_FIXED["fft_log2"]
    if not checker.check("static spectrum: running with fixed averaging, identified as module 3 of the booted static design",
                         status == 200 and spectrum.get("state") == "RUNNING" and spectrum.get("module_id") == 3
                         and spectrum.get("build_id") == body.get("firmware", {}).get("static_commit", "")[:8]
                         and spectrum.get("parameters") == STATIC_SPECTRUM_FIXED and spectrum.get("error") is None
                         and spectrum.get("frame_bytes") == 32 + 4 * size, f"got {status} {spectrum}"):
        return
    epoch = spectrum["spectrum_epoch"]
    check_static_spectrum_errors(checker, base)
    status, same, _ = put_spectrum(base, {})
    checker.check("static spectrum: an empty request and a request for the values it has change nothing",
                  status == 200 and same.get("spectrum_epoch") == epoch
                  and put_spectrum(base, {"run": True, "parameters": {"fft_log2": 10}})[1].get("spectrum_epoch") == epoch,
                  f"got {status} {same}")

    try:
        client = WebSocket(base)
    except (WebSocketRefused, OSError) as error:
        checker.check("static spectrum: a WebSocket client can connect", False, repr(error))
        return
    try:
        hello = client.next_event("hello") or {}
        event = client.next_event("spectrum_epoch") or {}
        radio = get_status(base).get("radio", {})
        checker.check("ws: hello carries the spectrum, and a spectrum_epoch event describes its stream",
                      hello.get("status", {}).get("spectrum", {}).get("spectrum_epoch") == epoch
                      and event.get("spectrum_epoch") == epoch and event.get("module_id") == 3
                      and event.get("payload_format") == "SPEC_AVG_PEAK_U16" and event.get("frame_bytes") == 32 + 4 * size
                      and event.get("sample_rate_sps") == radio.get("sample_rate_sps")
                      and event.get("center_frequency_hz") == radio.get("center_frequency_hz")
                      and event.get("parameters") == STATIC_SPECTRUM_FIXED, f"got {event}")
        client.frames(count=2, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        window = 2.0
        began = time.monotonic()
        rows = client.frames(seconds=window, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        rate = len(rows) / (time.monotonic() - began)
        problems = spectrum_problems(rows, epoch, size, synthetic, WS_FRAME_TYPE_SPECTRUM)
        checker.check("ws: frames of type 2 carry SPEC_AVG_PEAK_U16 rows of 1024 bins at about 10 per second"
                      + (", with the fake's tone in bin N/8 and burst in 3N/8" if synthetic else ""),
                      SPECTRUM_ROWS_PER_SECOND[0] <= rate <= SPECTRUM_ROWS_PER_SECOND[1] and not problems,
                      f"{rate:.1f} rows/s; " + "; ".join(problems))
        module_epoch = get_status(base)["dfx"]["stream_epoch"]
        module_frames = client.frames(count=5, epoch=module_epoch)
        event = client.next_event("status") or {}
        checker.check("ws: the module's frames arrive beside the rows, and the status event carries the spectrum",
                      len(module_frames) == 5 and not frame_problems(module_frames, module_epoch, 32 + 8 * 508)
                      and event.get("spectrum", {}).get("counters", {}).get("output_frames", 0) > 0,
                      f"{len(module_frames)} module frames, spectrum {event.get('spectrum')}")

        changed = {**STATIC_SPECTRUM_FIXED, "fft_log2": 12, "avg_log2": 0}
        status, spectrum, _ = put_spectrum(base, {"parameters": {"fft_log2": 12, "avg_log2": 0}})
        end = client.next_event("spectrum_end") or {}
        event = client.next_event("spectrum_epoch") or {}
        checker.check("static spectrum: a new FFT size ends its epoch and starts the next with the larger frame",
                      status == 200 and spectrum.get("parameters") == changed and spectrum.get("spectrum_epoch") == epoch + 1
                      and end.get("spectrum_epoch") == epoch and end.get("reason") == "parameter_change"
                      and event.get("spectrum_epoch") == epoch + 1 and event.get("parameters") == changed
                      and event.get("frame_bytes") == 32 + 4 * 4096
                      and get_status(base)["dfx"]["stream_epoch"] == module_epoch,
                      f"got {status} {spectrum}, {end} then {event}")
        epoch += 1
        rows = client.frames(count=5, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        problems = spectrum_problems(rows, epoch, 4096, synthetic, WS_FRAME_TYPE_SPECTRUM)
        checker.check("ws: rows of 4096 bins arrive after the change", len(rows) == 5 and not problems,
                      f"{len(rows)} rows; " + "; ".join(problems))

        status, spectrum, _ = put_spectrum(base, {"run": False})
        end = client.next_event("spectrum_end") or {}
        client.frames(seconds=0.3, frame_type=WS_FRAME_TYPE_SPECTRUM)
        quiet = not client.frames(seconds=0.5, frame_type=WS_FRAME_TYPE_SPECTRUM)
        checker.check("static spectrum: a stop gives STOPPED and a spectrum_end event; the module's stream runs on",
                      status == 200 and spectrum.get("state") == "STOPPED" and end.get("reason") == "stopped"
                      and end.get("spectrum_epoch") == epoch and quiet
                      and len(client.frames(count=3, epoch=module_epoch)) == 3
                      and get_status(base)["dfx"]["state"] == "ACTIVE", f"got {status} {spectrum}, event {end}")
        status, spectrum, _ = put_spectrum(base, {"run": True, "parameters": STATIC_SPECTRUM_DEFAULTS})
        event = client.next_event("spectrum_epoch") or {}
        original_rate = radio.get("sample_rate_sps")
        checker.check("static spectrum: one request sets the parameters and starts it under the next epoch",
                      status == 200 and spectrum.get("state") == "RUNNING" and spectrum.get("spectrum_epoch") == epoch + 1
                      and event.get("spectrum_epoch") == epoch + 1
                      and without_log2(event.get("parameters")) == automatic_parameters(original_rate),
                      f"got {status} {spectrum}, event {event}")
        epoch += 1
        client.frames(count=2, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        began = time.monotonic()
        rows = client.frames(seconds=window, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        rate = len(rows) / (time.monotonic() - began)
        checker.check("ws: with avg_auto the rows come on time, about 10 per second for 100 ms rows",
                      SPECTRUM_ROWS_PER_SECOND[0] <= rate <= SPECTRUM_ROWS_PER_SECOND[1], f"{rate:.1f} rows/s")

        other_rate = 4000000 if original_rate != 4000000 else 8000000
        put_json(base, "/api/v1/radio", {"sample_rate_sps": other_rate})
        end = client.next_event("spectrum_end") or {}
        event = client.next_event("spectrum_epoch") or {}
        checker.check("static spectrum: a sample-rate change restarts it under a new epoch, averaging chosen again",
                      end.get("reason") == "radio_change" and end.get("spectrum_epoch") == epoch
                      and event.get("spectrum_epoch") == epoch + 1 and event.get("sample_rate_sps") == other_rate
                      and without_log2(event.get("parameters")) == automatic_parameters(other_rate)
                      and automatic_parameters(other_rate) != automatic_parameters(original_rate),
                      f"got {end} then {event}")
        put_json(base, "/api/v1/radio", {"sample_rate_sps": original_rate})
        client.next_event("spectrum_epoch")
        epoch += 2

        original_center = radio.get("center_frequency_hz")
        put_json(base, "/api/v1/radio", {"center_frequency_hz": original_center + 1000000})
        end = client.next_event("spectrum_end") or {}
        event = client.next_event("spectrum_epoch") or {}
        checker.check("static spectrum: a center-frequency change restarts it under a new epoch with the new center",
                      end.get("reason") == "radio_change" and end.get("spectrum_epoch") == epoch
                      and event.get("spectrum_epoch") == epoch + 1
                      and event.get("center_frequency_hz") == get_status(base)["radio"]["center_frequency_hz"]
                      and event.get("center_frequency_hz") != original_center,
                      f"got {end} then {event}")
        put_json(base, "/api/v1/radio", {"center_frequency_hz": original_center})
        client.next_event("spectrum_epoch")

        # fixed averaging for 10 rows per second through the switch
        status, spectrum, _ = put_spectrum(base, {"parameters": STATIC_SPECTRUM_FIXED})
        epoch = spectrum.get("spectrum_epoch")

        # through a module switch: the spectrum's epoch stands and its rows keep their sequence
        # the fake's load is stretched to FAKE_LOAD_MS, which holds the hardware thread for several row periods
        allowed_loss = 2 if synthetic else 0
        client.frames(count=2, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        module_epoch = get_status(base)["dfx"]["stream_epoch"]
        status, reply = post_mode(base, {"profile": "null-v1"})
        began = time.monotonic()
        rows = client.frames(seconds=3.0, epoch=epoch, frame_type=WS_FRAME_TYPE_SPECTRUM)
        elapsed = time.monotonic() - began
        after = wait_settled(base)
        sequences = [header[7] for header, _ in rows]
        lost = sequences[-1] - sequences[0] + 1 - len(sequences) if sequences else None
        late = max((b[0][7] - a[0][7] for a, b in zip(rows, rows[1:])), default=0)
        spectrum = after.get("spectrum") or {}
        print(f"note  static spectrum through a switch: {len(rows)} rows in {elapsed:.1f} s, {lost} lost, "
              f"largest step in sequence {late}, reply {status}, module epoch {module_epoch} then "
              f"{after.get('dfx', {}).get('stream_epoch')}, spectrum epoch {epoch} then {spectrum.get('spectrum_epoch')}")
        checker.check("static spectrum: rows keep arriving through a module switch, in one epoch"
                      + ("" if synthetic else ", none lost"),
                      status == 202 and after.get("dfx", {}).get("state") == "ACTIVE"
                      and after["dfx"]["stream_epoch"] == module_epoch + 1
                      and spectrum.get("state") == "RUNNING" and spectrum.get("spectrum_epoch") == epoch
                      and len(rows) >= SPECTRUM_ROWS_PER_SECOND[0] * elapsed - 2 and 0 <= lost <= allowed_loss
                      and not spectrum_problems(rows, epoch, size, synthetic, WS_FRAME_TYPE_SPECTRUM),
                      f"{len(rows)} rows in {elapsed:.1f} s, {lost} lost, spectrum {spectrum}, dfx {after.get('dfx')}")
    finally:
        client.close()
        put_spectrum(base, {"run": True, "parameters": STATIC_SPECTRUM_DEFAULTS})


def check_spectrum_fails(checker, base):
    body = wait_settled(base)
    spectrum = body.get("spectrum") or {}
    status, _, error = put_spectrum(base, {"run": True})
    client = WebSocket(base)
    client.next_event("hello")
    rows = client.frames(seconds=0.5, frame_type=WS_FRAME_TYPE_SPECTRUM)
    frames = client.frames(count=3)
    client.close()
    checker.check("a spectrum that fails its self-test stays off and is reported; modules still work",
                  spectrum.get("state") == "FAILED" and "self-test" in (spectrum.get("error") or "")
                  and spectrum.get("spectrum_epoch") == 0 and status == 409 and error.get("code") == "wrong_state"
                  and not rows and len(frames) == 3 and body.get("dfx", {}).get("state") == "ACTIVE"
                  and body["dfx"].get("last_error") is None, f"spectrum {spectrum}, got {status} {error}")


def check_profiles(checker, base, status_body):
    status, content_type, payload = request(base, "GET", "/api/v1/profiles")
    body = parse(payload)
    profiles = body.get("profiles") if isinstance(body, dict) else None
    if not checker.check("GET /api/v1/profiles gives 200 with a profile list",
                         status == 200 and content_type.startswith("application/json")
                         and isinstance(profiles, list) and len(profiles) > 0, f"got {status}"):
        return
    names = [profile.get("name") for profile in profiles]
    checker.check("profiles: names are unique, lower case, digits and hyphens",
                  len(set(names)) == len(names)
                  and all(isinstance(name, str) and name and all(c.islower() or c.isdigit() or c == "-" for c in name)
                          for name in names), f"got {names}")
    checker.check("profiles: identity, loadable and offered flags and parameter list on every entry",
                  all(is_int(profile.get("module_id")) and isinstance(profile.get("version"), str)
                      and isinstance(profile.get("rm_abi"), str) and isinstance(profile.get("title"), str)
                      and isinstance(profile.get("loadable"), bool) and isinstance(profile.get("offered"), bool)
                      and isinstance(profile.get("parameters"), list) for profile in profiles))
    offered = {profile.get("name"): profile.get("offered") for profile in profiles}
    checker.check("profiles: null-v1 offered as the choice of no decoder, spectrum-v1 kept for tests only",
                  offered.get("null-v1") is True and offered.get("spectrum-v1", False) is False
                  and next((profile for profile in profiles if profile.get("name") == "null-v1"), {}).get("title") == "No decoder",
                  f"got {offered}")
    parameters = [parameter for profile in profiles for parameter in profile.get("parameters", [])]
    checker.check("profiles: every parameter has name, title, type and default",
                  all(isinstance(parameter.get("name"), str) and isinstance(parameter.get("title"), str)
                      and parameter.get("type") in ("integer", "number", "boolean", "enum")
                      and "default" in parameter for parameter in parameters))
    checker.check("profiles: numeric parameters have a default inside min to max, none when required, or off",
                  all(parameter["min"] <= parameter["default"] <= parameter["max"]
                      if isinstance(parameter.get("default"), (int, float))
                      else parameter.get("required") is True and parameter.get("default") is None
                      or parameter.get("accepts_off") is True and parameter.get("default") == "off"
                      for parameter in parameters if parameter.get("type") in ("integer", "number")))
    checker.check("profiles: null-v1 is listed, as the rollback target", "null-v1" in names, f"got {names}")
    schema = body.get("spectrum") if isinstance(body.get("spectrum"), dict) else {}
    checker.check("profiles: the static spectrum's title, payload format and parameter schema",
                  isinstance(schema.get("title"), str) and schema.get("payload_format") == "SPEC_AVG_PEAK_U16"
                  and {parameter.get("name"): parameter.get("default") for parameter in schema.get("parameters", [])}
                  == STATIC_SPECTRUM_SCHEMA_DEFAULTS
                  and all(parameter.get("type") == "boolean" if parameter.get("name") == "avg_auto"
                          else parameter.get("type") == "integer" and parameter["min"] <= parameter["default"] <= parameter["max"]
                          for parameter in schema.get("parameters", [])), f"got {schema}")
    if status_body and not status_body.get("module"):
        checker.skip("profiles: the loaded module is a listed profile", "no module is answering")
    elif status_body:
        loaded = status_body["module"].get("profile")
        match = next((profile for profile in profiles if profile.get("name") == loaded), None)
        checker.check("profiles: the loaded module is a listed profile with the same module ID",
                      match is not None and match["module_id"] == status_body["module"]["module_id"],
                      f"loaded {loaded}")
        checker.check("status: module parameters use the names in the profile's schema",
                      match is not None and set(status_body["module"]["parameters"])
                      == {parameter["name"] for parameter in match["parameters"]})


def check_static_files(checker, base):
    status, content_type, payload = request(base, "GET", "/")
    checker.check("GET / serves the UI bundle's index.html (SVC-02)",
                  status == 200 and content_type.startswith("text/html") and b"<html" in payload.lower(),
                  f"got {status} {content_type}")
    status, _, _ = request(base, "GET", "/no-such-file.js")
    checker.check("a missing static file gives 404", status == 404, f"got {status}")
    status, _, payload = request(base, "GET", "/../../../../etc/hostname")
    checker.check("a path that climbs out of the bundle is not served", status != 200 or b"<html" in payload.lower(),
                  f"got {status}")


def run_checks(base, expect_ui, require_module, fake_faults, memory_kb=None):
    checker = Checker()
    checker.check("the default profile finished loading after the service started", bool(wait_settled(base)))
    status_body = check_status(checker, base, require_module)
    check_profiles(checker, base, status_body)
    if status_body:
        check_radio(checker, base, status_body["capabilities"], fake_faults)
        if status_body.get("module"):
            check_stream(checker, base, memory_kb)
        else:
            checker.skip("stream and WebSocket checks", "no module is answering")
    check_error(checker, base, "GET", "/api/v1/no-such-endpoint", 404, "not_found")
    check_error(checker, base, "GET", "/api/v2/status", 404, "not_found")
    check_error(checker, base, "POST", "/api/v1/status", 405, "method_not_allowed")
    check_error(checker, base, "DELETE", "/api/v1/profiles", 405, "method_not_allowed")
    if expect_ui:
        check_static_files(checker, base)
    if status_body and status_body.get("module"):
        check_mode(checker, base, fake_faults)
        check_spectrum(checker, base, fake_faults)
        check_fm(checker, base, fake_faults)
        check_static_spectrum(checker, base, fake_faults)
    else:
        checker.skip("mode checks", "no module is answering")
    if status_body:
        check_capture_errors(checker, base, status_body)
        check_captures(checker, base, status_body, fake_faults)
    return checker.failures

_pattern = []


def pattern_bytes():
    """Two periods of the loopback count as ci16_le samples, so a period-long slice fits at any start."""
    if not _pattern:
        values = array.array("h")
        for count in range(PATTERN_PERIOD):
            i, q = count & 0xFFF, count >> 12 & 0xFFF
            values.append(i - 4096 if i & 0x800 else i)
            values.append(q - 4096 if q & 0x800 else q)
        if sys.byteorder != "little":
            values.byteswap()
        _pattern.append(values.tobytes() * 2)
    return _pattern[0]


def pattern_start(data):
    """The count the first sample holds, read from its 12-bit I and Q."""
    i, q = struct.unpack_from("<hh", data)
    return (q & 0xFFF) << 12 | (i & 0xFFF)


def pattern_mismatch(data):
    """Index of the first sample that breaks the count, or None when every sample follows it."""
    if len(data) < CAPTURE_BYTES_PER_SAMPLE:
        return None
    start = pattern_start(data)
    if start >= PATTERN_PERIOD:
        return 0
    ring, period, position, offset = pattern_bytes(), PATTERN_PERIOD * CAPTURE_BYTES_PER_SAMPLE, 0, start * 4
    while position < len(data):
        length = min(len(data) - position, period)
        if data[position:position + length] != ring[offset:offset + length]:
            for step in range(0, length, CAPTURE_BYTES_PER_SAMPLE):
                if data[position + step:position + step + 4] != ring[offset + step:offset + step + 4]:
                    return (position + step) // CAPTURE_BYTES_PER_SAMPLE
        position += length
        offset = (offset + length) % period
    return None


def capture_problems(capture):
    """What is wrong with a capture object's fields and types, as a list of text."""
    if not isinstance(capture, dict):
        return [f"not an object: {capture!r}"]
    problems = [name for name in CAPTURE_NUMBERS if not is_int(capture.get(name)) or capture[name] < 0]
    if capture.get("state") not in CAPTURE_STATES:
        problems.append(f"state {capture.get('state')}")
    if not isinstance(capture.get("file_name"), str) or not re.fullmatch(r'[^\\/:*?"<>|]+', capture["file_name"]):
        problems.append(f"file_name {capture.get('file_name')}")
    for name, suffix in (("data_url", "data"), ("meta_url", "meta")):
        if capture.get(name) != f"/api/v1/captures/{capture.get('capture_id')}/{suffix}":
            problems.append(f"{name} {capture.get(name)}")
    if capture.get("loss_cause") is not None and capture["loss_cause"] not in CAPTURE_LOSS_CAUSES:
        problems.append(f"loss_cause {capture['loss_cause']}")
    if not isinstance(capture.get("ended_early"), bool):
        problems.append("ended_early")
    reason = capture.get("end_reason")
    if (capture.get("state") == "done") != (reason in CAPTURE_END_REASONS) or (reason is not None and reason not in CAPTURE_END_REASONS):
        problems.append(f"end_reason {reason} in state {capture.get('state')}")
    return problems


def post_capture(base, body):
    """POST /api/v1/captures; returns (status, capture object or error body)."""
    status, _, payload = request(base, "POST", "/api/v1/captures", body)
    reply = parse(payload)
    if status == 201 and isinstance(reply, dict):
        return status, reply.get("capture")
    return status, reply


def get_capture(base, capture_id):
    status, _, payload = request(base, "GET", f"/api/v1/captures/{capture_id}")
    reply = parse(payload)
    return reply.get("capture") if status == 200 and isinstance(reply, dict) else None


def wait_capture(base, capture_id, states, timeout):
    """Poll a capture until its state is one of states; returns the object, or the last one read on timeout."""
    deadline = time.monotonic() + timeout
    capture = None
    while time.monotonic() < deadline:
        capture = get_capture(base, capture_id)
        if capture and capture.get("state") in states:
            return capture
        time.sleep(0.1)
    return capture


def error_code(reply):
    return reply.get("error", {}).get("code") if isinstance(reply, dict) else None


class Download:
    """A capture's data download, read in pieces; an HTTP error is kept as its status and error body."""

    def __init__(self, base, capture_id):
        self.data = bytearray()
        self.ended = False
        self.reply = None
        self.body = None
        try:
            self.reply = urllib.request.urlopen(f"{base}/api/v1/captures/{capture_id}/data", timeout=REQUEST_TIMEOUT)
            self.status, self.headers = self.reply.status, self.reply.headers
        except urllib.error.HTTPError as error:
            self.status, self.headers, self.body = error.code, error.headers, parse(error.read())

    def read(self, seconds=None, limit=None):
        """Read until the download ends, seconds pass or limit bytes are held; True once it has ended."""
        deadline = time.monotonic() + (seconds if seconds is not None else CAPTURE_DONE_TIMEOUT)
        while self.reply and not self.ended and time.monotonic() < deadline and (limit is None or len(self.data) < limit):
            try:
                chunk = self.reply.read(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                self.ended = True
            self.data += chunk
        return self.ended

    def close(self):
        if self.reply:
            self.reply.close()


def collect_capture_events(client, capture_id, until_state, timeout):
    """States of the capture events for one capture, in arrival order, until one reaches until_state."""
    states, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        event = client.next_event("capture", deadline - time.monotonic())
        if event is None:
            break
        capture = event.get("capture") or {}
        if capture.get("capture_id") == capture_id:
            states.append(capture.get("state"))
            if capture.get("state") == until_state:
                break
    return states


def check_capture_rejects(checker, base, name, body, code, field, raw=None):
    status, _, payload = request(base, "POST", "/api/v1/captures", body, raw)
    reply = parse(payload) or {}
    error = reply.get("error", {}) if isinstance(reply, dict) else {}
    checker.check(f"capture: {name} gives 400 {code}",
                  status == 400 and error.get("code") == code and (field is None or error.get("field") == field),
                  f"got {status} {payload[:160]!r}")


def check_capture_errors(checker, base, status_body):
    check_error(checker, base, "GET", "/api/v1/captures/abc", 404, "not_found")
    check_error(checker, base, "GET", "/api/v1/captures/0", 404, "not_found")
    check_error(checker, base, "GET", "/api/v1/captures/1/other", 404, "not_found")
    check_error(checker, base, "POST", "/api/v1/captures/1", 405, "method_not_allowed")
    check_error(checker, base, "DELETE", "/api/v1/captures/1/data", 405, "method_not_allowed")
    check_error(checker, base, "PUT", "/api/v1/captures", 405, "method_not_allowed")
    latest = status_body.get("capture")
    unknown = (latest or {}).get("capture_id", 0) + 1000
    check_error(checker, base, "GET", f"/api/v1/captures/{unknown}", 404, "not_found")
    check_error(checker, base, "GET", f"/api/v1/captures/{unknown}/data", 404, "not_found")
    if not status_body.get("capabilities", {}).get("captures"):
        checker.skip("capture request checks", "the board cannot record")
        return
    check_capture_rejects(checker, base, "an unknown field", {"length": 5}, "unknown_field", "length")
    check_capture_rejects(checker, base, "a client_time that is not UTC ISO 8601", {"client_time": "yesterday"},
                          "invalid_value", "client_time")
    check_capture_rejects(checker, base, "a client_time on a day that does not exist",
                          {"client_time": "2026-02-30T00:00:00Z"}, "invalid_value", "client_time")
    check_capture_rejects(checker, base, "a negative max_samples", {"max_samples": -1}, "out_of_range", "max_samples")
    check_capture_rejects(checker, base, "a fractional max_samples", {"max_samples": 1.5}, "invalid_value", "max_samples")
    check_capture_rejects(checker, base, "a description of 201 characters", {"description": "x" * 201},
                          "invalid_value", "description")
    check_capture_rejects(checker, base, "a description with a line break", {"description": "a\nb"},
                          "invalid_value", "description")
    for what, name in (("a path", "../etc/passwd"), ("a drive letter", "C:name"), ("a quote", 'a"b'), ("nothing in it", ""),
                       ("a leading dot", ".hidden"), ("a line break", "a\nb"), ("121 characters", "x" * 121)):
        check_capture_rejects(checker, base, f"a file name with {what}", {"file_name": name}, "invalid_value", "file_name")
    check_capture_rejects(checker, base, "a body that is not JSON", None, "invalid_json", None, raw=b"record")


def check_stopped_recording(checker, base, client, synthetic, radio):
    """One recording from POST to metadata, stopped with DELETE while its download runs."""
    status, capture = post_capture(base, {"client_time": CAPTURE_CLIENT_TIME, "description": "contract test"})
    if not checker.check("capture: POST gives 201 with an armed capture", status == 201 and isinstance(capture, dict)
                         and capture.get("state") == "armed" and not capture_problems(capture),
                         f"got {status} {capture}"):
        return
    capture_id = capture["capture_id"]
    checker.check("capture: a new capture has nothing captured, sent or lost and a whole ring",
                  capture["samples"] == 0 and capture["sent_bytes"] == 0 and capture["lost_samples"] == 0
                  and capture["loss_cause"] is None and capture["end_reason"] is None and capture["ring_bytes"] > 0
                  and capture["max_samples"] == 0, f"got {capture}")
    checker.check("capture: the file name carries the laptop time, frequency and rate",
                  re.fullmatch(r"plutosky-20261201T050000Z-[0-9.]+MHz-[0-9.]+Msps", capture["file_name"]) is not None
                  and capture["center_frequency_hz"] == radio["center_frequency_hz"]
                  and capture["sample_rate_sps"] == radio["sample_rate_sps"], f"got {capture}")
    checker.check("capture: the armed capture's event arrives", "armed" in collect_capture_events(client, capture_id, "armed", EVENT_TIMEOUT))
    status, reply = post_capture(base, {})
    checker.check("capture: a second POST while one is armed gives 409 busy", status == 409 and error_code(reply) == "busy",
                  f"got {status} {reply}")
    status, reply = put_radio(base, {"gain_mode": radio["gain_mode"]})
    checker.check("capture: a radio change while armed gives 409 wrong_state",
                  status == 409 and error_code(reply) == "wrong_state", f"got {status} {reply}")
    check_error(checker, base, "GET", f"/api/v1/captures/{capture_id}/meta", 409, "wrong_state")

    download = Download(base, capture_id)
    checker.check("capture: the data download starts with 200, octet-stream and the file name",
                  download.status == 200 and download.headers.get("Content-Type") == "application/octet-stream"
                  and f'filename="{capture["file_name"]}.sigmf-data"' in (download.headers.get("Content-Disposition") or ""),
                  f"got {download.status} {dict(download.headers or {})}")
    second = Download(base, capture_id)
    checker.check("capture: a second download of the same capture gives 409 busy",
                  second.status == 409 and error_code(second.body) == "busy", f"got {second.status} {second.body}")
    second.close()
    download.read(seconds=1.5)
    running = get_capture(base, capture_id) or {}
    checker.check("capture: while its download runs the capture is recording and counts samples",
                  running.get("state") == "recording" and running.get("samples", 0) > 0
                  and not capture_problems(running), f"got {running}")
    status_reply = get_status(base) or {}
    checker.check("status: the capture object is the recording one",
                  (status_reply.get("capture") or {}).get("capture_id") == capture_id
                  and status_reply["capture"].get("state") == "recording", f"got {status_reply.get('capture')}")
    status, _, payload = request(base, "DELETE", f"/api/v1/captures/{capture_id}")
    checker.check("capture: DELETE gives 200 with the capture", status == 200
                  and (parse(payload) or {}).get("capture", {}).get("capture_id") == capture_id, f"got {status}")
    ended = download.read()
    download.close()
    final = wait_capture(base, capture_id, {"done"}, CAPTURE_DONE_TIMEOUT) or {}
    data = bytes(download.data)
    checker.check("capture: the stopped download ends and the capture is done, stopped, not early",
                  ended and final.get("state") == "done" and final.get("end_reason") == "stopped"
                  and final.get("ended_early") is False and not capture_problems(final), f"ended {ended}, got {final}")
    checker.check("capture: the file holds every captured sample, all sent, none lost",
                  len(data) > 0 and len(data) == final.get("samples", -1) * CAPTURE_BYTES_PER_SAMPLE
                  and final.get("sent_bytes") == len(data) and final.get("lost_samples") == 0
                  and final.get("loss_cause") is None and final.get("ring_used_bytes") == 0,
                  f"{len(data)} bytes, got {final}")
    if synthetic:
        mismatch = pattern_mismatch(data)
        checker.check("capture: every sample follows the count from 0 (mock)",
                      mismatch is None and pattern_start(data) == 0, f"first wrong sample {mismatch}")
    states = collect_capture_events(client, capture_id, "done", EVENT_TIMEOUT)
    checker.check("capture: events follow the states: recording, draining, done", states == ["recording", "draining", "done"],
                  f"got {states}")

    status, content_type, payload = request(base, "GET", f"/api/v1/captures/{capture_id}/meta")
    meta = parse(payload) or {}
    meta_global = meta.get("global", {})
    segments = meta.get("captures", [])
    checker.check("capture: the metadata download is SigMF JSON",
                  status == 200 and content_type.startswith("application/json")
                  and meta_global.get("core:datatype") == "ci16_le" and meta_global.get("core:version") == "1.0.0"
                  and meta_global.get("core:num_channels") == 1 and isinstance(segments, list) and len(segments) == 1
                  and isinstance(meta.get("annotations"), list), f"got {status} {payload[:200]!r}")
    checker.check("capture: the metadata names the rate, frequency, samples and how the recording ended",
                  meta_global.get("core:sample_rate") == final.get("sample_rate_sps")
                  and segments and segments[0].get("core:frequency") == final.get("center_frequency_hz")
                  and segments[0].get("core:sample_start") == 0
                  and meta_global.get("plutosky:samples") == len(data) // CAPTURE_BYTES_PER_SAMPLE
                  and meta_global.get("plutosky:end_reason") == "stopped" and meta_global.get("plutosky:ended_early") is False
                  and meta_global.get("plutosky:lost_samples") == 0 and meta_global.get("plutosky:loss_cause") is None
                  and meta_global.get("core:description") == "contract test"
                  and meta_global.get("plutosky:full_scale") == 2048, f"got {meta_global}")
    datetime = segments[0].get("core:datetime", "") if segments else ""
    checker.check("capture: the recording's date is the laptop's time plus the wait for the download",
                  re.fullmatch(r"2026-12-01T05:00:[0-9]{2}\.[0-9]{3}Z", datetime) is not None
                  and datetime >= CAPTURE_CLIENT_TIME, f"got {datetime!r}")
    with urllib.request.urlopen(f"{base}/api/v1/captures/{capture_id}/meta", timeout=REQUEST_TIMEOUT) as reply:
        disposition = reply.headers.get("Content-Disposition") or ""
    checker.check("capture: the metadata download carries the file name",
                  f'filename="{capture["file_name"]}.sigmf-meta"' in disposition, f"got {disposition!r}")
    status, _ = put_radio(base, {"gain_mode": radio["gain_mode"]})
    checker.check("capture: the radio can change again once the recording is done", status == 200, f"got {status}")


def check_limited_recording(checker, base, synthetic):
    status, capture = post_capture(base, {"max_samples": 1000003})
    if not checker.check("capture: POST with max_samples gives 201", status == 201 and isinstance(capture, dict),
                         f"got {status} {capture}"):
        return
    download = Download(base, capture["capture_id"])
    ended = download.read()
    download.close()
    final = wait_capture(base, capture["capture_id"], {"done"}, CAPTURE_DONE_TIMEOUT) or {}
    checker.check("capture: a recording with max_samples ends at exactly that sample, as limit",
                  ended and len(download.data) == 1000003 * CAPTURE_BYTES_PER_SAMPLE
                  and final.get("end_reason") == "limit" and final.get("ended_early") is False
                  and final.get("samples") == 1000003 and capture["file_name"] == f"plutosky-capture-{capture['capture_id']}",
                  f"{len(download.data)} bytes, got {final}")
    if synthetic:
        mismatch = pattern_mismatch(bytes(download.data))
        checker.check("capture: the limited recording follows the count (mock)", mismatch is None,
                      f"first wrong sample {mismatch}")


def check_recordings_without_data(checker, base):
    status, capture = post_capture(base, {})
    if checker.check("capture: POST with an empty body gives 201", status == 201 and isinstance(capture, dict),
                     f"got {status} {capture}"):
        request(base, "DELETE", f"/api/v1/captures/{capture['capture_id']}")
        final = wait_capture(base, capture["capture_id"], {"done"}, EVENT_TIMEOUT) or {}
        checker.check("capture: DELETE before the download ends the capture as stopped, with no samples",
                      final.get("end_reason") == "stopped" and final.get("samples") == 0 and final.get("sent_bytes") == 0,
                      f"got {final}")
        late = Download(base, capture["capture_id"])
        checker.check("capture: a download of a finished capture gives 409 wrong_state",
                      late.status == 409 and error_code(late.body) == "wrong_state", f"got {late.status} {late.body}")
        status, _, payload = request(base, "GET", f"/api/v1/captures/{capture['capture_id']}/meta")
        meta_global = (parse(payload) or {}).get("global", {})
        segments = (parse(payload) or {}).get("captures") or [{}]
        checker.check("capture: its metadata has no samples and, without client_time, no date",
                      status == 200 and meta_global.get("plutosky:samples") == 0
                      and "core:datetime" not in segments[0], f"got {status} {payload[:160]!r}")

    status, capture = post_capture(base, {})
    if checker.check("capture: POST for an abandoned capture gives 201", status == 201 and isinstance(capture, dict),
                     f"got {status} {capture}"):
        final = wait_capture(base, capture["capture_id"], {"done"}, CAPTURE_ARMED_SECONDS + 5) or {}
        checker.check("capture: a capture whose download never starts ends after 10 s as not_downloaded",
                      final.get("end_reason") == "not_downloaded" and final.get("ended_early") is False
                      and final.get("samples") == 0, f"got {final}")


def check_closed_download(checker, base):
    name = "Morning show 7-8 (roof).v2"
    status, capture = post_capture(base, {"client_time": CAPTURE_CLIENT_TIME, "file_name": name})
    if not checker.check("capture: POST for a cancelled download gives 201", status == 201 and isinstance(capture, dict),
                         f"got {status} {capture}"):
        return
    download = Download(base, capture["capture_id"])
    download.read(seconds=2, limit=1 << 20)
    download.close()
    checker.check("capture: a file name in the request names the download",
                  capture["file_name"] == name
                  and f'filename="{name}.sigmf-data"' in (download.headers.get("Content-Disposition") or ""),
                  f"got {capture['file_name']!r}, {download.headers.get('Content-Disposition')!r}")
    final = wait_capture(base, capture["capture_id"], {"done"}, CAPTURE_DONE_TIMEOUT) or {}
    checker.check("capture: a download closed by the client ends the capture as client_closed, early",
                  final.get("end_reason") == "client_closed" and final.get("ended_early") is True, f"got {final}")


def check_full_ring(checker, base):
    """Mock only: a client that stops reading lets the ring fill, and the recording ends before a gap."""
    status, capture = post_capture(base, {})
    if not checker.check("capture: POST for a slow download gives 201", status == 201 and isinstance(capture, dict),
                         f"got {status} {capture}"):
        return
    download = Download(base, capture["capture_id"])
    # the socket buffers fill first, then the ring: a few seconds at 16 MB/s
    time.sleep(5)
    ended = download.read()
    download.close()
    final = wait_capture(base, capture["capture_id"], {"done"}, CAPTURE_DONE_TIMEOUT) or {}
    data = bytes(download.data)
    mismatch = pattern_mismatch(data)
    checker.check("capture: a client that stops reading ends the recording as buffer_full, early, none lost",
                  ended and final.get("end_reason") == "buffer_full" and final.get("ended_early") is True
                  and final.get("lost_samples") == 0 and len(data) == final.get("samples", -1) * CAPTURE_BYTES_PER_SAMPLE,
                  f"{len(data)} bytes, got {final}")
    checker.check("capture: the full-ring recording follows the count with no gap (mock)", mismatch is None,
                  f"first wrong sample {mismatch}")


def check_captures(checker, base, status_body, synthetic):
    if not status_body.get("capabilities", {}).get("captures"):
        checker.skip("capture checks", "the board cannot record")
        return
    version = str(status_body.get("api", ""))
    checker.check("status: api version 1.5 or later, with captures",
                  re.fullmatch(r"1\.\d+", version) is not None and int(version.split(".")[1]) >= 5, f"got {version}")
    radio = read_radio(base)
    if synthetic:
        put_radio(base, {"sample_rate_sps": FAKE_CAPTURE_RATE_SPS})
        radio = read_radio(base)
    client = WebSocket(base)
    try:
        check_stopped_recording(checker, base, client, synthetic, radio)
    finally:
        client.close()
    check_limited_recording(checker, base, synthetic)
    check_recordings_without_data(checker, base)
    check_closed_download(checker, base)
    if synthetic:
        check_full_ring(checker, base)
        put_radio(base, {"sample_rate_sps": status_body["radio"]["sample_rate_sps"]})


def check_capture_alloc_fails(checker, base):
    status, reply = post_capture(base, {})
    checker.check("capture: a ring the DMA pool cannot supply gives 500 hardware_error",
                  status == 500 and error_code(reply) == "hardware_error", f"got {status} {reply}")
    status, capture = post_capture(base, {})
    checker.check("capture: the next POST sets up its ring", status == 201 and isinstance(capture, dict), f"got {status}")
    if status == 201:
        request(base, "DELETE", f"/api/v1/captures/{capture['capture_id']}")
        wait_capture(base, capture["capture_id"], {"done"}, EVENT_TIMEOUT)


def check_capture_gap(checker, base, cause, gap_at):
    """A gap the mock injects: the file ends at the sample before it, with its size and cause reported."""
    put_radio(base, {"sample_rate_sps": FAKE_CAPTURE_RATE_SPS})
    status, capture = post_capture(base, {})
    if not checker.check(f"capture: POST for a {cause} gap gives 201", status == 201 and isinstance(capture, dict),
                         f"got {status} {capture}"):
        return
    download = Download(base, capture["capture_id"])
    ended = download.read()
    download.close()
    final = wait_capture(base, capture["capture_id"], {"done"}, CAPTURE_DONE_TIMEOUT) or {}
    data = bytes(download.data)
    checker.check(f"capture: a {cause} gap ends the recording as samples_lost at the sample before it",
                  ended and final.get("end_reason") == "samples_lost" and final.get("ended_early") is True
                  and len(data) == gap_at * CAPTURE_BYTES_PER_SAMPLE and final.get("samples") == gap_at,
                  f"{len(data)} bytes, got {final}")
    checker.check(f"capture: the {cause} gap's size and cause are reported",
                  final.get("lost_samples") == FAKE_CAPTURE_FAULT_SAMPLES and final.get("loss_cause") == cause,
                  f"got {final}")
    checker.check(f"capture: the file before the {cause} gap follows the count", pattern_mismatch(data) is None)
    status, _, payload = request(base, "GET", f"/api/v1/captures/{capture['capture_id']}/meta")
    meta_global = (parse(payload) or {}).get("global", {})
    memory = cause == "memory_slow"
    checker.check(f"capture: the metadata places the {cause} gap and splits the dropped count",
                  meta_global.get("plutosky:lost_at_sample") == gap_at
                  and meta_global.get("plutosky:loss_cause") == cause
                  and meta_global.get("plutosky:lost_samples") == FAKE_CAPTURE_FAULT_SAMPLES
                  and meta_global.get("plutosky:dropped_block_in_progress") == (FAKE_CAPTURE_FAULT_SAMPLES if memory else 0)
                  and meta_global.get("plutosky:dropped_no_block") == (0 if memory else FAKE_CAPTURE_FAULT_SAMPLES),
                  f"got {meta_global}")



PRIOR_PARAMETERS = {"frame_period_us": 50000, "payload_words": 64}


def failed_switch(checker, base, name, stage, code, restored, parameters):
    """Request a switch that an injected fault makes fail; check what is running afterwards.

    restored is the profile expected to run after the rollback with the given parameters, or None for no module.
    """
    put_json(base, "/api/v1/mode/parameters", {"parameters": PRIOR_PARAMETERS})
    before = wait_settled(base)
    client = WebSocket(base)
    client.next_event("hello")
    status, reply = post_mode(base, {"profile": "null-v1"})
    transition = reply.get("transition_id") if isinstance(reply, dict) else None
    stages, final, others = collect_transition(client, transition)
    after = wait_settled(base)
    error = after.get("dfx", {}).get("last_error") or {}
    state = "ACTIVE" if restored else "DEGRADED"
    expected_stages = SWITCH_STAGES[:SWITCH_STAGES.index(stage) + 1] + ["ROLLBACK"]
    checker.check(f"{name}: the switch stops at {stage}, rolls back and ends {state} (DFX-09)",
                  status == 202 and stages == expected_stages and isinstance(final, dict)
                  and final.get("outcome") == "rolled_back" and final.get("state") == state
                  and final.get("error", {}).get("stage") == stage and final["error"].get("code") == code
                  and final["error"].get("restored") == restored, f"stages {stages}, final {final}")
    checker.check(f"{name}: status reports the stage, the profile asked for, a log reference and one more failure",
                  after.get("dfx", {}).get("state") == state and error.get("transition_id") == transition
                  and error.get("stage") == stage and error.get("code") == code and error.get("profile") == "null-v1"
                  and error.get("restored") == restored
                  and isinstance(error.get("message"), str) and isinstance(error.get("log_reference"), str)
                  and after["counters"]["switch_failures"] == before["counters"]["switch_failures"] + 1,
                  f"dfx {after.get('dfx')}")
    module = after.get("module") or {}
    if restored:
        epoch = after["dfx"].get("stream_epoch")
        epochs = [event for event in others if event.get("type") == "epoch" and event.get("stream_epoch") == epoch]
        frames = client.frames(count=3, epoch=epoch)
        checker.check(f"{name}: {restored} is restored and streams again under a new epoch",
                      module.get("profile") == restored and module.get("parameters") == parameters
                      and epoch == before["dfx"]["stream_epoch"] + 1 and len(epochs) == 1 and len(frames) == 3
                      and not frame_problems(frames, epoch, module.get("frame_bytes", 0)),
                      f"module {module}, epoch {epoch}, {len(frames)} frames")
    else:
        status, reply = put_json(base, "/api/v1/stream", {"run": True})
        checker.check(f"{name}: no module is loaded and no stream can be started (DFX-10)",
                      after.get("module") is None and after["dfx"].get("stream_epoch") == before["dfx"]["stream_epoch"]
                      and status == 409 and reply.get("error", {}).get("code") == "wrong_state",
                      f"module {after.get('module')}, got {status} {reply}")
    client.close()
    return after


def check_fault_recovers(checker, base, name, stage, code):
    """The module that ran before comes back with the parameters it had, and a later request still works."""
    after = failed_switch(checker, base, name, stage, code, "null-v1", PRIOR_PARAMETERS)
    status, _ = post_mode(base, {"profile": "null-v1"})
    recovered = wait_settled(base)
    checker.check(f"{name}: the next mode request succeeds and keeps the error on record",
                  status == 202 and recovered.get("dfx", {}).get("state") == "ACTIVE"
                  and recovered["dfx"].get("last_error") == after["dfx"].get("last_error")
                  and (recovered.get("module") or {}).get("parameters") == NULL_V1_DEFAULTS,
                  f"got {status}, dfx {recovered.get('dfx')}")
    return after


def check_overlay_refused(checker, base):
    """A refused overlay rolls back like a failed load, and its message blames the overlay, not the bitstream."""
    name = "an overlay the kernel refuses"
    after = check_fault_recovers(checker, base, name, "APPLY_OVERLAY", "load_failed")
    message = (after.get("dfx", {}).get("last_error") or {}).get("message", "")
    checker.check(f"{name}: the message names the overlay, not the bitstream",
                  "did not apply the module's overlay" in message and "bitstream" not in message, message)


def check_fallback(checker, base):
    """The previous module cannot be restored either, so null-v1 starts with its defaults."""
    after = failed_switch(checker, base, "a failed load and a failed restore", "APPLY_OVERLAY", "load_failed",
                          "null-v1", NULL_V1_DEFAULTS)
    message = (after.get("dfx", {}).get("last_error") or {}).get("message", "")
    checker.check("a failed load and a failed restore: the message names both failures",
                  "restoring null-v1 failed" in message, message)


def check_nothing_restored(checker, base):
    after = failed_switch(checker, base, "three failed loads", "APPLY_OVERLAY", "load_failed", None, None)
    message = (after.get("dfx", {}).get("last_error") or {}).get("message", "")
    checker.check("three failed loads: the message is whole and gives the shared reason once",
                  message == "the partial bitstream could not be loaded: Input/output error; restoring null-v1 failed too",
                  message)
    status, _ = post_mode(base, {"profile": "null-v1"})
    recovered = wait_settled(base)
    checker.check("three failed loads: a later mode request leaves DEGRADED",
                  status == 202 and recovered.get("dfx", {}).get("state") == "ACTIVE", f"dfx {recovered.get('dfx')}")


def check_stuck_load(checker, base):
    name = "a load the kernel cannot undo"
    failed_switch(checker, base, name, "APPLY_OVERLAY", "load_failed", None, None)
    status, _ = post_mode(base, {"profile": "null-v1"})
    again = wait_settled(base)
    error = again.get("dfx", {}).get("last_error") or {}
    checker.check(f"{name}: a further request fails at LOAD_RM and says the board must be reset",
                  status == 202 and again.get("dfx", {}).get("state") == "DEGRADED" and error.get("stage") == "LOAD_RM"
                  and "reset" in error.get("message", "") and again.get("module") is None, f"dfx {again.get('dfx')}")


def check_quiesce_timeout(checker, base):
    before = wait_settled(base)
    status, _ = post_mode(base, {"profile": "null-v1"})
    after = wait_settled(base)
    checker.check("a module that will not go idle: the switch still completes and the timeout is counted (DFX-03)",
                  status == 202 and after.get("dfx", {}).get("state") == "ACTIVE"
                  and after["counters"]["recoverable_errors"] == before["counters"]["recoverable_errors"] + 1,
                  f"dfx {after.get('dfx')}, recoverable_errors {after.get('counters', {}).get('recoverable_errors')}")


def check_default_fails(checker, base):
    body = wait_settled(base)
    error = body.get("dfx", {}).get("last_error") or {}
    checker.check("the default profile fails to load at start: null-v1 is started by the rollback, error reported",
                  body.get("dfx", {}).get("state") == "ACTIVE" and error.get("stage") == "APPLY_OVERLAY"
                  and error.get("restored") == "null-v1" and (body.get("module") or {}).get("profile") == "null-v1"
                  and body["counters"]["switch_failures"] == 1, f"dfx {body.get('dfx')}, module {body.get('module')}")


def check_queue_limit(checker, base):
    before = wait_settled(base)
    status, _ = post_mode(base, {"profile": "null-v1"})
    began = time.monotonic()
    queued_status, queued = put_json(base, "/api/v1/stream", {"run": False})
    waited = time.monotonic() - began
    after = wait_settled(base)
    checker.check("a request queued behind a slow switch is dropped after 5 s with 409 busy, unapplied",
                  status == 202 and queued_status == 409 and queued.get("error", {}).get("code") == "busy"
                  and QUEUE_LIMIT_SECONDS - 0.5 <= waited <= QUEUE_LIMIT_SECONDS + 1.0
                  and after.get("dfx", {}).get("state") == "ACTIVE"
                  and after["dfx"]["stream_epoch"] == before["dfx"]["stream_epoch"] + 1,
                  f"got {queued_status} {queued} after {waited:.1f} s, dfx {after.get('dfx')}")


def check_wrong_static(checker, base):
    body = wait_settled(base)
    profiles = (parse(request(base, "GET", "/api/v1/profiles")[2]) or {}).get("profiles", [])
    status, reply = post_mode(base, {"profile": "null-v1"})
    after = get_status(base)
    checker.check("modules built for another static design are never loaded (DFX-06)",
                  body.get("firmware", {}).get("manifest_static_match") is False and body.get("module") is None
                  and body["dfx"].get("state") == "DEGRADED" and all(not profile["loadable"] for profile in profiles)
                  and status == 409 and reply.get("error", {}).get("code") == "wrong_state"
                  and after["dfx"] == body["dfx"], f"got {status} {reply}, dfx {body.get('dfx')}")


def check_corrupt_partial(checker, base, partial):
    """Corrupt the partial bitstream of a running service, then ask for it (DFX-07)."""
    put_json(base, "/api/v1/stream", {"run": True})
    before = wait_settled(base)
    with open(partial, "r+b") as image:
        image.seek(16)
        byte = image.read(1)
        image.seek(16)
        image.write(bytes([byte[0] ^ 0xFF]))
    status, reply = post_mode(base, {"profile": "null-v1"})
    time.sleep(0.3)
    after = get_status(base)
    checker.check("a partial bitstream that does not match its manifest hash is refused, nothing is touched (DFX-07)",
                  status == 409 and reply.get("error", {}).get("code") == "wrong_state"
                  and "hash" in reply["error"].get("message", "") and after["dfx"] == before["dfx"]
                  and after["dfx"].get("state") == "ACTIVE" and after.get("module") == before.get("module"),
                  f"got {status} {reply}, dfx {after.get('dfx')}")


def check_unusable_manifest(checker, base, name):
    """The module list cannot be used: no module, but the page, the radio and the spectrum work (OPS-07)."""
    body = wait_settled(base)
    error = body.get("dfx", {}).get("last_error") or {}
    profiles = (parse(request(base, "GET", "/api/v1/profiles")[2]) or {}).get("profiles")
    mode_status, _ = post_mode(base, {"profile": "null-v1"})
    radio_status, radio = put_json(base, "/api/v1/radio", {"center_frequency_hz": 100000000})
    checker.check(f"{name}: the service runs with no module and says why (OPS-07)",
                  body.get("module") is None and body["dfx"].get("state") == "DEGRADED"
                  and error.get("stage") == "LOAD_RM" and error.get("code") == "not_loadable"
                  and "manifest" in error.get("message", "") and "not in the manifest" not in error["message"]
                  and body["firmware"]["manifest_static_match"] is False and profiles == [] and mode_status == 404,
                  f"dfx {body.get('dfx')}, profiles {profiles}, mode {mode_status}")
    checker.check(f"{name}: the radio and the spectrum still work (OPS-07)",
                  radio_status == 200 and radio.get("radio", {}).get("center_frequency_hz") == 100000000
                  and get_status(base).get("spectrum", {}).get("state") == "RUNNING",
                  f"radio {radio_status} {radio}, spectrum {body.get('spectrum')}")


def check_damaged_default(checker, base):
    """null-v1's file is damaged before the start; the other module is intact (OPS-07)."""
    body = wait_settled(base)
    error = body.get("dfx", {}).get("last_error") or {}
    status, reply = post_mode(base, {"profile": "spectrum-v1"})
    after = wait_settled(base)
    checker.check("a damaged default module at start: none is loaded, the reason names the hash (OPS-07)",
                  body.get("module") is None and body["dfx"].get("state") == "DEGRADED"
                  and error.get("code") == "not_loadable" and "hash" in error.get("message", ""), f"dfx {body.get('dfx')}")
    checker.check("a damaged default module at start: an intact one still loads (OPS-07)",
                  status == 202 and after["dfx"].get("state") == "ACTIVE"
                  and (after.get("module") or {}).get("profile") == "spectrum-v1", f"got {status} {reply}, dfx {after.get('dfx')}")


@contextlib.contextmanager
def spawned(binary, manifest, extra_arguments=(), environment=None):
    """Run the service on a free local port; yields (base URL, process), then stops it."""
    listen = f"127.0.0.1:{free_port()}"
    command = [binary, "--dfx-manifest", manifest, "--listen", listen, *extra_arguments]
    # the sanitizer keeps freed memory back for a while by default, which would hide a flat memory use
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL if environment else None,
                               stderr=subprocess.DEVNULL if environment else None,
                               env={**os.environ, "ASAN_OPTIONS": "quarantine_size_mb=0",
                                    FAKE_REJECT_VARIABLE: str(FAKE_REJECTED_BANDWIDTH_HZ),
                                    FAKE_LOAD_MS_VARIABLE: str(FAKE_LOAD_MS),
                                    FAKE_CAPTURE_VARIABLE: str(FAKE_CAPTURE_BLOCK_BYTES), **(environment or {})})
    base = f"http://{listen}"
    try:
        yield (base if wait_until_up(base, process) else None), process
    finally:
        process.terminate()
        process.exit_status = process.wait(timeout=10)


def check_stuck_switch(checker, base):
    wait_settled(base)
    status, _ = post_mode(base, {"profile": "null-v1"})
    began = time.monotonic()
    answers = {}
    for moment in STUCK_SWITCH_LOOKS:
        time.sleep(max(0, began + moment - time.monotonic()))
        answers[moment] = request(base, "GET", "/api/v1/status")[0]
    after = wait_settled(base)
    checker.check("a switch that does not end answers status with 500 after 20 s, and with 200 again once it has ended",
                  status == 202 and list(answers.values()) == [200, 200, 500]
                  and after.get("dfx", {}).get("state") == "ACTIVE", f"answers by second {answers}, dfx {after.get('dfx')}")


def run_resume_checks(checker, binary, manifest):
    """Kill the service and start it again on the module it saved; returns the exit statuses of the clean stops."""
    fm = {"profile": "fm-v1", "parameters": {"station_hz": 95100000, "deemphasis": "50us"}}
    stops = []
    with tempfile.TemporaryDirectory() as folder:
        saved = os.path.join(folder, "resume.json")
        arguments = ("--resume-file", saved)

        def module_after_start(name):
            """Start on the file as it is; returns (module, dfx) once the first switch has ended."""
            with spawned(binary, manifest, arguments, {FAKE_FAULTS_VARIABLE: ""}) as (base, process):
                body = wait_settled(base) if checker.check(f"the service starts {name}", base is not None) else {}
            stops.append(process.exit_status)
            return body.get("module") or {}, body.get("dfx") or {}

        with spawned(binary, manifest, arguments, {FAKE_FAULTS_VARIABLE: ""}) as (base, process):
            if not checker.check("the service starts with a resume file named but missing", base is not None):
                return stops
            body = wait_settled(base)
            checker.check("with nothing saved the default profile is loaded", body.get("module", {}).get("profile") == "null-v1",
                          f"module {body.get('module')}")
            post_mode(base, fm)
            wait_settled(base)
            status, tuned = put_json(base, "/api/v1/mode/parameters", {"parameters": {"station_hz": 101100000}})
            process.kill()
        module, dfx = module_after_start("after it was killed while fm-v1 ran")
        parameters = module.get("parameters", {})
        checker.check("a service that was killed loads the same module, with a parameter changed while it ran (OPS-07)",
                      status == 200 and module.get("profile") == "fm-v1" and parameters == tuned.get("parameters")
                      and parameters.get("station_hz") == 101100000 and parameters.get("deemphasis") == "50us"
                      and dfx.get("state") == "ACTIVE" and dfx.get("last_error") is None,
                      f"module {module}, dfx {dfx}")
        for name, content in (("with half a resume file", '{"profile":"fm-v1","param'), ("with an empty resume file", ""),
                              ("with a resume file naming an unknown profile", '{"profile":"other-v1"}'),
                              ("with a resume file missing a required parameter", '{"profile":"fm-v1","parameters":{}}')):
            with open(saved, "w") as text:
                text.write(content)
            module, dfx = module_after_start(name)
            checker.check(f"{name} it loads the default profile", module.get("profile") == "null-v1"
                          and dfx.get("state") == "ACTIVE" and dfx.get("last_error") is None, f"module {module}, dfx {dfx}")
    return stops


def run_fault_checks(binary, manifest):
    """Start the service once per injected fault; returns the number of failed checks."""
    checker = Checker()
    # fault numbers count calls since the service started, and the default profile's load is the first
    scenarios = [
        ("load:2", lambda base: check_fault_recovers(checker, base, "a failed load", "APPLY_OVERLAY", "load_failed")),
        ("overlay:2", lambda base: check_overlay_refused(checker, base)),
        ("remove:2", lambda base: check_fault_recovers(checker, base, "a module that cannot be removed",
                                                         "LOAD_RM", "remove_failed")),
        ("identity:2", lambda base: check_fault_recovers(checker, base, "a module with the wrong build ID",
                                                           "PROBE_AND_SELF_TEST", "identity_mismatch")),
        ("self_test:2", lambda base: check_fault_recovers(checker, base, "a failed self-test",
                                                            "PROBE_AND_SELF_TEST", "self_test_failed")),
        # the stream starts once with the default profile and once when the test sets its parameters
        ("start:3", lambda base: check_fault_recovers(checker, base, "a module that refuses its configuration",
                                                        "CONFIGURE", "configure_failed")),
        ("load:2,load:3", lambda base: check_fallback(checker, base)),
        ("load:2,load:3,load:4", lambda base: check_nothing_restored(checker, base)),
        ("stuck_load:2", lambda base: check_stuck_load(checker, base)),
        ("quiesce:1", lambda base: check_quiesce_timeout(checker, base)),
        ("load:1", lambda base: check_default_fails(checker, base)),
        ("slow_load:2", lambda base: check_queue_limit(checker, base)),
        ("hang_load:2", lambda base: check_stuck_switch(checker, base)),
        ("spectrum_test:1", lambda base: check_spectrum_fails(checker, base)),
        ("capture_alloc:1", lambda base: check_capture_alloc_fails(checker, base)),
        # the gap comes before the third block and the slow memory in the middle of the second
        ("capture_gap:3", lambda base: check_capture_gap(checker, base, "refill_late", 2 * FAKE_CAPTURE_BLOCK_SAMPLES)),
        ("capture_memory:2", lambda base: check_capture_gap(checker, base, "memory_slow",
                                                            FAKE_CAPTURE_BLOCK_SAMPLES + FAKE_CAPTURE_BLOCK_SAMPLES // 2)),
    ]
    stops = run_resume_checks(checker, binary, manifest)
    for faults, scenario in scenarios:
        with spawned(binary, manifest, environment={FAKE_FAULTS_VARIABLE: faults}) as (base, process):
            if checker.check(f"the service starts with fault {faults}", base is not None):
                scenario(base)
        stops.append(process.exit_status)
    with spawned(binary, manifest, environment={FAKE_STATIC_VARIABLE: "f" * 40}) as (base, process):
        if checker.check("the service starts on a different static design", base is not None):
            check_wrong_static(checker, base)
    stops.append(process.exit_status)
    with tempfile.TemporaryDirectory() as copy:
        shutil.copytree(os.path.dirname(os.path.abspath(manifest)), copy, dirs_exist_ok=True)
        copied = os.path.join(copy, os.path.basename(manifest))
        with open(copied) as text:
            partial = os.path.join(copy, json.load(text)["modules"]["null_v1"]["partial"])
        with spawned(binary, copied, environment={FAKE_FAULTS_VARIABLE: ""}) as (base, process):
            if checker.check("the service starts on a copy of the module files", base is not None):
                check_corrupt_partial(checker, base, partial)
        stops.append(process.exit_status)
        # the check above left the file damaged
        with spawned(binary, copied, environment={FAKE_FAULTS_VARIABLE: ""}) as (base, process):
            if checker.check("the service starts with a damaged default module", base is not None):
                check_damaged_default(checker, base)
        stops.append(process.exit_status)
        with open(copied) as text:
            whole = text.read()
        incomplete = json.loads(whole)
        del incomplete["modules"]["spectrum_v1"]["partial_sha256"]
        for name, content in (("a truncated module list", whole[:len(whole) // 2]), ("an empty module list", ""),
                              ("a module list with an incomplete entry", json.dumps(incomplete)),
                              ("no module list", None)):
            if content is None:
                os.remove(copied)
            else:
                with open(copied, "w") as text:
                    text.write(content)
            with spawned(binary, copied, environment={FAKE_STATIC_VARIABLE: "f" * 40}) as (base, process):
                if checker.check(f"the service starts with {name}", base is not None):
                    check_unusable_manifest(checker, base, name)
            stops.append(process.exit_status)
    checker.check("every fault run of the service stopped cleanly", all(code == 0 for code in stops), f"exit {stops}")
    return checker.failures


def resident_kb(pid):
    """Resident memory of a local process in kB."""
    with open(f"/proc/{pid}/status") as status:
        return next(int(line.split()[1]) for line in status if line.startswith("VmRSS:"))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_until_up(base, process):
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            urllib.request.urlopen(base + "/api/v1/status", timeout=1).close()
            return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.1)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--url", help="base URL of a running service")
    target.add_argument("--spawn", metavar="BINARY", help="service binary to start and test")
    parser.add_argument("--dfx-manifest", help="DFX manifest for --spawn")
    parser.add_argument("--ui-dir", help="UI bundle directory for --spawn; also turns on the static file checks")
    parser.add_argument("--expect-ui", action="store_true", help="with --url, also run the static file checks")
    parser.add_argument("--require-module", action="store_true",
                        help="with --url, fail when the status reply has no loaded module")
    arguments = parser.parse_args()

    if arguments.url:
        base = arguments.url.rstrip("/")
        try:
            urllib.request.urlopen(base + "/api/v1/status", timeout=REQUEST_TIMEOUT).close()
        except urllib.error.HTTPError:
            pass
        except (urllib.error.URLError, OSError) as error:
            print(f"svc-contract-test: {base} is not reachable: {error}", file=sys.stderr)
            return 2
        failures = run_checks(base, arguments.expect_ui, arguments.require_module, False)
    else:
        if not arguments.dfx_manifest:
            parser.error("--spawn needs --dfx-manifest")
        extra = ["--ui-dir", arguments.ui_dir] if arguments.ui_dir else []
        with spawned(arguments.spawn, arguments.dfx_manifest, extra) as (base, process):
            if base is None:
                print("svc-contract-test: the service did not start", file=sys.stderr)
                return 2
            failures = run_checks(base, bool(arguments.ui_dir), True, True, lambda: resident_kb(process.pid))
        # a sanitizer report makes the service exit non-zero, so a clean stop is part of the test
        if process.exit_status != 0:
            print(f"FAIL  the service stopped cleanly: exit status {process.exit_status}")
            failures += 1
        else:
            print("pass  the service stopped cleanly")
        failures += run_fault_checks(arguments.spawn, arguments.dfx_manifest)

    print(f"svc-contract-test: {'all checks passed' if failures == 0 else f'{failures} check(s) failed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
