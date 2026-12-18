#!/usr/bin/env python3
"""Keep SDRangel's built-in MCP Server feature present, configured and running.

sdrangelsrv has no command-line switch for the MCP server: it is a "feature"
plugin that is added and configured through the REST API. This sidecar does
that, then keeps checking so the MCP server comes back after sdrangelsrv
restarts and picks up token rotations (the token is re-read from its mounted
file on every pass).

Configuration (environment):
  SDRANGEL_API       REST API base URL      (default http://127.0.0.1:8091)
  MCP_ADDRESS        listen address         (default 0.0.0.0)
  MCP_PORT           listen port            (default 8092)
  MCP_CAPTURE_DIR    recordings directory   (optional)
  MCP_TOKEN_FILE     file holding the token (optional; no file = no token)
  INTERVAL           seconds between passes (default 30)
"""

import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("SDRANGEL_API", "http://127.0.0.1:8091").rstrip("/") + "/sdrangel"
FEATURE = "MCPServer"
INTERVAL = int(os.environ.get("INTERVAL", "30"))


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def desired_settings():
    settings = {
        "address": os.environ.get("MCP_ADDRESS", "0.0.0.0"),
        "port": int(os.environ.get("MCP_PORT", "8092")),
        "token": "",
    }
    capture_dir = os.environ.get("MCP_CAPTURE_DIR")
    if capture_dir:
        settings["captureDir"] = capture_dir
    token_file = os.environ.get("MCP_TOKEN_FILE")
    if token_file and os.path.exists(token_file):
        with open(token_file) as f:
            settings["token"] = f.read().strip()
    return settings


def find_feature():
    for feature in call("GET", "/featureset").get("features", []):
        if feature.get("id") == FEATURE:
            return feature["index"]
    return None


def reconcile():
    index = find_feature()
    if index is None:
        log("adding the MCP Server feature")
        call("POST", "/featureset/feature", {"featureType": FEATURE})
        for _ in range(20):
            time.sleep(0.5)
            index = find_feature()
            if index is not None:
                break
        else:
            raise RuntimeError("MCP Server feature did not appear after being added")

    path = "/featureset/feature/%d" % index
    want = desired_settings()
    have = call("GET", path + "/settings").get(FEATURE + "Settings", {})
    drift = sorted(k for k, v in want.items() if have.get(k, "") != v)
    if drift:
        # Never log the token itself.
        log("applying MCP settings: %s" % ", ".join(drift))
        call("PATCH", path + "/settings", {"featureType": FEATURE, FEATURE + "Settings": want})

    if call("GET", path + "/run").get("state") != "running":
        log("starting the MCP server on %s:%d" % (want["address"], want["port"]))
        call("POST", path + "/run")
        if not want["token"]:
            log("WARNING: the MCP server has no bearer token")


def main():
    log("watching %s every %ds" % (API, INTERVAL))
    healthy = False
    while True:
        try:
            reconcile()
            if not healthy:
                log("MCP server is configured and running")
                healthy = True
        except (urllib.error.URLError, OSError, ValueError, RuntimeError, KeyError) as e:
            # Expected while sdrangelsrv starts or restarts.
            log("waiting for SDRangel: %s" % e)
            healthy = False
            time.sleep(min(INTERVAL, 5))
            continue
        time.sleep(INTERVAL)


if __name__ == "__main__":
    # As PID 1 the sidecar gets no default SIGTERM handling: without this,
    # every pod deletion waits out the full termination grace period.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
