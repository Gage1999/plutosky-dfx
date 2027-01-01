#!/usr/bin/env python3
"""On-board check of requests that are cut short: they block nobody and load nothing.

Holds five half-sent requests open and checks that the device service still
answers others quickly and closes the five by itself; sends half of a module
request and leaves, which must load nothing; sends a whole one and leaves
before the reply, which must load the module.
Ends with null-v1 loaded and the radio put back.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import importlib.util
import json
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

TOOLS = Path(__file__).resolve().parent
PROFILE = "fm-v1"
STATION_HZ = 99900000
HELD_STATUS_REQUESTS = 4
STATUS_REQUESTS = 20
MAX_ANSWER_SECONDS = 0.5
# the service's own limit for a silent client is 30 s
CLOSE_TIMEOUT = 40


def load(name):
    """Import a sibling tool whose file name is not a module name."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = load("svc-contract-test")


def send(address, text):
    """Open a connection, send the text and return the socket."""
    client = socket.create_connection(address, timeout=5)
    client.sendall(text.encode())
    return client


def closed_by_service(client, deadline):
    """Wait until the other end closes the connection; returns whether it did."""
    try:
        while True:
            client.settimeout(max(0.1, deadline - time.monotonic()))
            if not client.recv(4096):
                return True
    except TimeoutError:
        return False
    except OSError:
        return True
    finally:
        client.close()


def run_checks(record, base):
    parts = urlsplit(base)
    address = (parts.hostname, parts.port or 80)
    body = json.dumps({"profile": PROFILE, "parameters": {"station_hz": STATION_HZ}})
    request = (f"POST /api/v1/mode HTTP/1.1\r\nHost: {parts.netloc}\r\nContent-Type: application/json\r\n"
               f"Content-Length: {len(body)}\r\n\r\n")
    last = service.get_status(base)["dfx"]["transition_id"]

    held = [send(address, f"GET /api/v1/status HTTP/1.1\r\nHost: {parts.netloc}\r\n") for _ in range(HELD_STATUS_REQUESTS)]
    held.append(send(address, request + body[:20]))
    began = time.monotonic()
    slowest = 0.0
    for _ in range(STATUS_REQUESTS):
        asked = time.monotonic()
        service.get_status(base)
        slowest = max(slowest, time.monotonic() - asked)
        time.sleep(0.05)
    record("others answered", [] if slowest < MAX_ANSWER_SECONDS else ["too slow"],
           f"slowest answer {slowest * 1000:.0f} ms with {len(held)} half-sent requests open")
    still_open = sum(not closed_by_service(client, began + CLOSE_TIMEOUT) for client in held)
    record("closed", [f"{still_open} still open after {CLOSE_TIMEOUT} s"] if still_open else [],
           f"the service closed them within {time.monotonic() - began:.0f} s")

    send(address, request + body[:20]).close()
    time.sleep(0.5)
    now = service.get_status(base)["dfx"]["transition_id"]
    record("half a load", [] if now == last else [f"transition {last} became {now}"], "loads nothing")

    send(address, request + body).close()
    time.sleep(0.3)
    after = service.wait_settled(base)
    good = (after.get("module") or {}).get("profile") == PROFILE and after["dfx"]["state"] == "ACTIVE" \
        and after["dfx"]["transition_id"] == last + 1 and not after["dfx"]["last_error"]
    record("no wait for reply", [] if good else [f"after the request: {after.get('dfx')}"], f"{PROFILE} loads")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the device service on the board")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []

    def record(name, problems, detail=""):
        results.append(not problems)
        print(f"  {'FAIL' if problems else 'PASS'}  {name:18} {detail}", flush=True)
        for problem in problems:
            print(f"        {problem}", flush=True)

    try:
        saved = service.read_radio(base)
        print(f"half-request-test: through {base}", flush=True)
        try:
            run_checks(record, base)
        finally:
            service.post_mode(base, {"profile": "null-v1"})
            service.wait_settled(base)
            service.put_radio(base, {key: saved[key] for key in ("center_frequency_hz", "sample_rate_sps",
                                                                 "rf_bandwidth_hz", "gain_mode")})
    except OSError as error:
        print(f"half-request-test: the service did not answer: {error}", file=sys.stderr)
        return 2

    print(f"half-request-test: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
