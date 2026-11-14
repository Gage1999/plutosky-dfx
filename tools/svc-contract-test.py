#!/usr/bin/env python3
"""Check a running device service against the API contract in docs/api.md.

Usage: svc-contract-test.py --url <base-url>
       svc-contract-test.py --spawn <service-binary> --dfx-manifest <file> [--ui-dir <dir>]

With --url the service is already running, on the board or the build host.
A board that has had no module loaded since boot reports none, and the module
checks are then skipped unless --require-module is given.
With --spawn the script starts the binary on a free local port, tests it and
stops it. Prints pass or fail per check.
Exit status: 0 all checks passed, 1 a check failed, 2 the service was not reachable.
"""

import argparse
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

REQUEST_TIMEOUT = 10
START_TIMEOUT = 10

DFX_STATES = {"IDLE", "ACTIVE", "SWITCHING", "DEGRADED"}
COUNTERS = [
    "input_samples", "output_frames", "dropped_frames", "saturated_frames", "overruns", "dma_errors",
    "framing_errors", "switch_failures", "recoverable_errors", "ws_clients", "ws_frames_sent",
    "ws_frames_dropped",
]
RADIO_NUMBERS = ["center_frequency_hz", "sample_rate_sps", "rf_bandwidth_hz", "gain_db"]
# endpoints of later steps: move each to its own checks when it is implemented
NOT_YET = [
    ("PUT", "/api/v1/radio"), ("POST", "/api/v1/mode"), ("PUT", "/api/v1/mode/parameters"),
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


def request(base, method, path, body=None):
    """Return (status, content type, body bytes) for one request; HTTP errors are results, not exceptions."""
    data = None if body is None else json.dumps(body).encode()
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
    checker.check("status: no transmit capability (RAD-05)", capabilities.get("tx") is False)
    checker.check("status: every counter present and not negative (SVC-08)",
                  all(is_int(counters.get(name)) and counters[name] >= 0 for name in COUNTERS),
                  f"got {sorted(counters)}")
    return body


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


def run_checks(base, expect_ui, require_module):
    checker = Checker()
    status_body = check_status(checker, base, require_module)
    check_profiles(checker, base, status_body)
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
        failures = run_checks(base, arguments.expect_ui, arguments.require_module)
    else:
        if not arguments.dfx_manifest:
            parser.error("--spawn needs --dfx-manifest")
        listen = f"127.0.0.1:{free_port()}"
        command = [arguments.spawn, "--dfx-manifest", arguments.dfx_manifest, "--listen", listen]
        if arguments.ui_dir:
            command += ["--ui-dir", arguments.ui_dir]
        process = subprocess.Popen(command)
        try:
            base = f"http://{listen}"
            if not wait_until_up(base, process):
                print("svc-contract-test: the service did not start", file=sys.stderr)
                return 2
            failures = run_checks(base, bool(arguments.ui_dir), True)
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
