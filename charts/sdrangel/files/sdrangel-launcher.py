#!/usr/bin/env python3
"""Run sdrangelsrv and apply the chart's startup configuration to it.

Usage: sdrangel-launcher.py <startup.json> -- <command> [args...]

The launcher is the container's main process. It starts sdrangelsrv as a
child, forwards stop signals to it (so SDRangel still saves its settings on a
clean shutdown) and exits with its exit code. Meanwhile it:

  1. waits for the REST API (FFTW planning can block it for minutes), then
     sets the console log level,
  2. optionally checks that the expected SDR was opened, and exits with an
     error if not, so Kubernetes restarts the container once the previous
     process has let go of the USB device,
  3. optionally stops the device, loads a preset and/or applies device and
     channel settings (including the Remote TCP sink's sample depth), then
     starts the device again. Settings are only changed while the device is
     stopped: changing the Remote TCP sink's settings while it runs has been
     seen to leave clients without data.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


def log(msg):
    print("[launcher] %s %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg), flush=True)


class Api:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d/sdrangel" % port

    def call(self, method, path, body=None, timeout=10):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else {}

    def get(self, path):
        return self.call("GET", path)


class StartupError(Exception):
    pass


def wait_for(description, check, timeout, child, interval=2):
    """Poll check() until it returns a truthy value, the child exits, or time runs out."""
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        if child.poll() is not None:
            raise StartupError("sdrangelsrv exited while waiting for %s" % description)
        try:
            result = check()
            if result:
                return result
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            last_error = e
        time.sleep(interval)
    raise StartupError("timed out after %ds waiting for %s (%s)" % (timeout, description, last_error))


def device_state(api, index):
    return api.get("/deviceset/%d/device/run" % index).get("state")


def settings_key(payload):
    keys = [k for k in payload if k.endswith("Settings") or k.endswith("settings")]
    if len(keys) != 1:
        raise StartupError("cannot find the settings object in %s" % sorted(payload))
    return keys[0]


def remote_tcp_sink_index(api, index):
    for ch in api.get("/deviceset/%d" % index).get("channels", []):
        if ch.get("id") == "RemoteTCPSink":
            return int(ch.get("index", 0))
    return None


def patch_settings(api, path, settings, what):
    current = api.get(path)
    key = settings_key(current)
    body = {k: v for k, v in current.items() if k != key}
    body[key] = settings
    api.call("PATCH", path, body)
    log("applied %s settings: %s" % (what, ", ".join(sorted(settings))))


def set_log_level(api, level):
    # PUT replaces every logging option, so keep the file ones as they are.
    # sdrangelsrv saves the level with its settings and restores it at start;
    # applying it every time keeps the chart's value in charge.
    try:
        current = api.get("/logging")
        current["consoleLevel"] = level
        current.setdefault("dumpToFile", 0)
        result = api.call("PUT", "/logging", current)
        log("console log level is %s" % result.get("consoleLevel", level))
    except (urllib.error.URLError, OSError, ValueError) as e:
        log("WARNING: could not set the log level to %s: %r" % (level, e))


def configure(cfg, api, child):
    timeout = int(cfg.get("timeoutSeconds", 900))
    index = int(cfg.get("deviceSet", 0))

    wait_for("the REST API", lambda: api.get(""), timeout, child)
    log("REST API is up")

    log_level = cfg.get("logLevel")
    if log_level:
        set_log_level(api, log_level)

    require = cfg.get("requireDevice") or {}
    hw_type = require.get("hwType")
    if hw_type:
        # When the SDR can't be opened, sdrangelsrv creates no device set at
        # all. FFTW planning blocks the API rather than leaving it answering,
        # so an API that answers with no device set for a while means the
        # device wasn't found.
        grace = int(require.get("graceSeconds", 30))
        empty_since = [None]

        def device_opened():
            sets = api.get("/devicesets").get("deviceSets", [])
            if len(sets) > index:
                return sets[index].get("samplingDevice", {}).get("hwType") or "?"
            if empty_since[0] is None:
                empty_since[0] = time.time()
            elif time.time() - empty_since[0] > grace:
                return "no device"
            return None

        opened = wait_for("device set %d" % index, device_opened, timeout, child)
        if opened != hw_type:
            raise StartupError(
                "device set %d has %s, not %s: the SDR was not found. Exiting so Kubernetes "
                "restarts the container." % (index, opened, hw_type)
            )
        log("device set %d is using %s" % (index, opened))

    preset = cfg.get("preset")
    device_settings = cfg.get("deviceSettings")
    channels = cfg.get("channels") or []
    sample_bits = cfg.get("remoteTcpSampleBits")
    if not (preset or device_settings or channels or sample_bits):
        return

    was_running = device_state(api, index) == "running"
    if was_running:
        log("stopping device set %d before changing settings" % index)
        api.call("DELETE", "/deviceset/%d/device/run" % index)
    wait_for(
        "device set %d to stop" % index,
        lambda: device_state(api, index) in ("idle", "ready", "notStarted"),
        60,
        child,
        interval=1,
    )

    if preset:
        group, name = preset["group"], preset["name"]
        kind = preset.get("type", "R")
        found = None
        for g in api.get("/presets").get("groups", []):
            if g.get("groupName") != group:
                continue
            for p in g.get("presets", []):
                if p.get("name") == name and p.get("type", "R") == kind:
                    found = p
        if not found:
            raise StartupError("preset %r in group %r (type %s) does not exist" % (name, group, kind))
        api.call(
            "PATCH",
            "/preset",
            {
                "deviceSetIndex": index,
                "preset": {
                    "groupName": group,
                    "name": name,
                    "type": kind,
                    "centerFrequency": found.get("centerFrequency", 0),
                },
            },
        )
        log("loaded preset %s / %s" % (group, name))
        time.sleep(1)

    if device_settings:
        patch_settings(api, "/deviceset/%d/device/settings" % index, device_settings, "device")

    # Channel settings by index. Read after the preset, which can replace
    # the channels. Explicit startup.channels entries win over sampleBits.
    channel_settings = {}
    sink = None
    if sample_bits:
        sink = remote_tcp_sink_index(api, index)
        if sink is None:
            log("WARNING: no Remote TCP sink in device set %d, not setting sampleBits" % index)
        else:
            channel_settings[sink] = {"sampleBits": int(sample_bits)}
    for ch in channels:
        i = int(ch.get("index", 0))
        channel_settings.setdefault(i, {}).update(ch.get("settings", {}))

    for i, settings in sorted(channel_settings.items()):
        patch_settings(api, "/deviceset/%d/channel/%d/settings" % (index, i), settings, "channel %d" % i)
        if i == sink:
            log("set Remote TCP sink sampleBits to %s" % settings["sampleBits"])

    if cfg.get("startDevice", True):
        api.call("POST", "/deviceset/%d/device/run" % index)
        state = wait_for(
            "device set %d to start" % index,
            lambda: device_state(api, index) == "running" and "running",
            60,
            child,
            interval=1,
        )
        log("device set %d is %s" % (index, state))


def main():
    if "--" not in sys.argv or sys.argv.index("--") != 2:
        sys.exit("usage: sdrangel-launcher.py <startup.json> -- <command> [args...]")
    with open(sys.argv[1]) as f:
        cfg = json.load(f)
    command = sys.argv[3:]

    delay = int(cfg.get("delaySeconds", 0))
    if delay:
        log("waiting %ds before starting sdrangelsrv" % delay)
        time.sleep(delay)

    log("starting: %s" % " ".join(command))
    child = subprocess.Popen(command)

    def forward(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward)

    failed = threading.Event()

    def run_configure():
        try:
            configure(cfg, Api(int(cfg.get("apiPort", 8091))), child)
        except StartupError as e:
            log("ERROR: %s" % e)
            failed.set()
            if child.poll() is None:
                child.terminate()
        except Exception as e:  # never take the radio down over an unexpected API reply
            log("WARNING: startup configuration failed: %r" % e)

    threading.Thread(target=run_configure, daemon=True).start()

    code = child.wait()
    if failed.is_set():
        sys.exit(1)
    log("sdrangelsrv exited with code %d" % code)
    sys.exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
