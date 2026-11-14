#!/usr/bin/env python3
"""Check a running device service against the API contract in docs/api.md.

Usage: svc-contract-test.py --url <base-url>
       svc-contract-test.py --spawn <service-binary> --dfx-manifest <file> [--ui-dir <dir>]

With --url the service is already running, on the board or the build host.
The radio checks change the receive settings and put back the ones they found.
A board that has had no module loaded since boot reports none, and the module
checks are then skipped unless --require-module is given.
With --spawn the script starts the binary on a free local port, tests it and
stops it. Prints pass or fail per check.
Exit status: 0 all checks passed, 1 a check failed, 2 the service was not reachable.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

REQUEST_TIMEOUT = 10
START_TIMEOUT = 10

RADIO_SETTINGS = ["center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_mode", "gain_db", "rf_port"]
# how far a frequency read-back may sit from the request: the synthesizer has a finite step
FREQUENCY_TOLERANCE_HZ = 100
# a bandwidth the fake driver is told to refuse, for the restore path; only used with --spawn
FAKE_REJECTED_BANDWIDTH_HZ = 3141592
FAKE_REJECT_VARIABLE = "PLUTOSKY_FAKE_REJECT_RF_BANDWIDTH_HZ"

DFX_STATES = {"IDLE", "ACTIVE", "SWITCHING", "DEGRADED"}
COUNTERS = [
    "input_samples", "output_frames", "dropped_frames", "saturated_frames", "overruns", "dma_errors",
    "framing_errors", "switch_failures", "recoverable_errors", "ws_clients", "ws_frames_sent",
    "ws_frames_dropped",
]
RADIO_NUMBERS = ["center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_db"]
# endpoints of later steps: move each to its own checks when it is implemented
NOT_YET = [
    ("POST", "/api/v1/mode"), ("PUT", "/api/v1/mode/parameters"),
    ("PUT", "/api/v1/stream"), ("POST", "/api/v1/captures"), ("GET", "/api/v1/captures/1"),
    ("DELETE", "/api/v1/captures/1"), ("GET", "/ws"),
]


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
    if any(after.get(key) != radio.get(key) for key in RADIO_SETTINGS):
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
    checker.check("profiles: identity, loadable flag and parameter list on every entry",
                  all(is_int(profile.get("module_id")) and isinstance(profile.get("version"), str)
                      and isinstance(profile.get("rm_abi"), str) and isinstance(profile.get("title"), str)
                      and isinstance(profile.get("loadable"), bool) and isinstance(profile.get("parameters"), list)
                      for profile in profiles))
    parameters = [parameter for profile in profiles for parameter in profile.get("parameters", [])]
    checker.check("profiles: every parameter has name, title, type and default",
                  all(isinstance(parameter.get("name"), str) and isinstance(parameter.get("title"), str)
                      and parameter.get("type") in ("integer", "number", "boolean", "enum")
                      and "default" in parameter for parameter in parameters))
    checker.check("profiles: numeric parameters have a default inside min to max",
                  all(parameter["min"] <= parameter["default"] <= parameter["max"] for parameter in parameters
                      if parameter.get("type") in ("integer", "number")))
    checker.check("profiles: null-v1 is listed, as the rollback target", "null-v1" in names, f"got {names}")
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


def run_checks(base, expect_ui, require_module, fake_faults):
    checker = Checker()
    status_body = check_status(checker, base, require_module)
    check_profiles(checker, base, status_body)
    if status_body:
        check_radio(checker, base, status_body["capabilities"], fake_faults)
    check_error(checker, base, "GET", "/api/v1/no-such-endpoint", 404, "not_found")
    check_error(checker, base, "GET", "/api/v2/status", 404, "not_found")
    check_error(checker, base, "POST", "/api/v1/status", 405, "method_not_allowed")
    check_error(checker, base, "DELETE", "/api/v1/profiles", 405, "method_not_allowed")
    for method, path in NOT_YET:
        check_error(checker, base, method, path, 501, "not_implemented")
    if expect_ui:
        check_static_files(checker, base)
    return checker.failures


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
        listen = f"127.0.0.1:{free_port()}"
        command = [arguments.spawn, "--dfx-manifest", arguments.dfx_manifest, "--listen", listen]
        if arguments.ui_dir:
            command += ["--ui-dir", arguments.ui_dir]
        environment = {**os.environ, FAKE_REJECT_VARIABLE: str(FAKE_REJECTED_BANDWIDTH_HZ)}
        process = subprocess.Popen(command, env=environment)
        try:
            base = f"http://{listen}"
            if not wait_until_up(base, process):
                print("svc-contract-test: the service did not start", file=sys.stderr)
                return 2
            failures = run_checks(base, bool(arguments.ui_dir), True, True)
        finally:
            process.terminate()
            exit_code = process.wait(timeout=10)
        # a sanitizer report makes the service exit non-zero, so a clean stop is part of the test
        if exit_code != 0:
            print(f"FAIL  the service stopped cleanly: exit status {exit_code}")
            failures += 1
        else:
            print("pass  the service stopped cleanly")

    print(f"svc-contract-test: {'all checks passed' if failures == 0 else f'{failures} check(s) failed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
