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
With --spawn the script starts the binary on a free local port, tests it and
stops it, then starts it again once per injected fault to test refusal and
rollback, which only the fake hardware layer can provoke. Prints pass or fail
per check.
Exit status: 0 all checks passed, 1 a check failed, 2 the service was not reachable.
"""

import argparse
import base64
import json
import contextlib
import os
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
# endpoints of later steps: move each to its own checks when it is implemented
NOT_YET = [
    ("POST", "/api/v1/captures"), ("GET", "/api/v1/captures/1"),
    ("DELETE", "/api/v1/captures/1"),
]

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

    def frames(self, count=None, seconds=None, epoch=None, frame_type=WS_FRAME_TYPE_MODULE):
        """Collect binary frames of one type as (header tuple, payload): count of them, or all that arrive in seconds.

        With epoch, frames of other epochs are skipped.
        """
        deadline = time.monotonic() + (seconds if seconds is not None else EVENT_TIMEOUT)
        frames = []
        while time.monotonic() < deadline and (count is None or len(frames) < count):
            message = self.receive(deadline - time.monotonic())
            if message is None or message[0] == "close":
                break
            if message[0] == "binary" and len(message[1]) >= WS_HEADER.size:
                header = WS_HEADER.unpack_from(message[1])
                if header[2] == frame_type and (epoch is None or header[6] == epoch):
                    frames.append((header, message[1][WS_HEADER.size:]))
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
    checker.check("profiles: numeric parameters have a default inside min to max",
                  all(parameter["min"] <= parameter["default"] <= parameter["max"] for parameter in parameters
                      if parameter.get("type") in ("integer", "number")))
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
    for method, path in NOT_YET:
        check_error(checker, base, method, path, 501, "not_implemented")
    if expect_ui:
        check_static_files(checker, base)
    if status_body and status_body.get("module"):
        check_mode(checker, base, fake_faults)
        check_spectrum(checker, base, fake_faults)
        check_static_spectrum(checker, base, fake_faults)
    else:
        checker.skip("mode checks", "no module is answering")
    return checker.failures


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


def check_fallback(checker, base):
    """The previous module cannot be restored either, so null-v1 starts with its defaults."""
    after = failed_switch(checker, base, "a failed load and a failed restore", "APPLY_OVERLAY", "load_failed",
                          "null-v1", NULL_V1_DEFAULTS)
    message = (after.get("dfx", {}).get("last_error") or {}).get("message", "")
    checker.check("a failed load and a failed restore: the message names both failures",
                  "restoring null-v1 failed" in message, message)


def check_nothing_restored(checker, base):
    failed_switch(checker, base, "three failed loads", "APPLY_OVERLAY", "load_failed", None, None)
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
                                    FAKE_LOAD_MS_VARIABLE: str(FAKE_LOAD_MS), **(environment or {})})
    base = f"http://{listen}"
    try:
        yield (base if wait_until_up(base, process) else None), process
    finally:
        process.terminate()
        process.exit_status = process.wait(timeout=10)


def run_fault_checks(binary, manifest):
    """Start the service once per injected fault; returns the number of failed checks."""
    checker = Checker()
    # fault numbers count calls since the service started, and the default profile's load is the first
    scenarios = [
        ("load:2", lambda base: check_fault_recovers(checker, base, "a failed load", "APPLY_OVERLAY", "load_failed")),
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
        ("spectrum_test:1", lambda base: check_spectrum_fails(checker, base)),
    ]
    stops = []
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
