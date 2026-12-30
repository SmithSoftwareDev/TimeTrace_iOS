#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One two-method calibration. Always withhold native qualification."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
import qualify as q
import r10_evidence as ev
from r10_evidence import require
sys.path.insert(0, str(q.HERE.parents[1] / "scripts"))
from qualify_simulator import runtime_id

COMMIT = "15d0040aa005d4f867063d38c4819b638952219c"
TREE = "1e95a035880e0d3c1951ff8aab2694f2f97ff5e2"
REF = "refs/heads/ci/d-pre-native-r10"
MODEL = "com.apple.CoreSimulator.SimDeviceType.iPhone-15"
SILENT = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
STAGES = ("host", "checkout", "scratch", "toolchain", "runtime", "creation", "boot", "appearance",
          "compilation", "test_execution", "evidence", "postcheck", "complete")
COMMANDS = ("not_run", "invocation_error", "timeout", "signal", "exit_65", "nonzero", "exit_0")


def host():
    env = os.environ
    required = dict(GITHUB_REPOSITORY="SmithSoftwareDev/TimeTrace_iOS", GITHUB_REPOSITORY_ID="1503017113",
                    GITHUB_REF=REF, GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1", GITHUB_JOB="focused-pair",
                    RUNNER_ARCH="ARM64", RUNNER_OS="macOS", TIMETRACE_RUNNER_ENVIRONMENT="github-hosted")
    require(all(env.get(k) == v for k, v in required.items()))
    require(sys.platform == "darwin" and platform.machine() == "arm64")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    repo = event["repository"]
    require(event["created"] is True and event["forced"] is False and event["before"] == "0" * 40
            and event["ref"] == REF and repo["full_name"] == required["GITHUB_REPOSITORY"]
            and repo["private"] is False and repo["visibility"] == "public" and repo["id"] == 1503017113
            and event["after"] == env["GITHUB_SHA"] and re.fullmatch("[0-9a-f]{40}", event["after"]))


def checkout():
    q.check_checkout(q.HERE.parents[1], os.environ["GITHUB_SHA"])
    q.check_checkout(q.SOURCE, COMMIT, TREE)
    gate, inventory = ev.fe.contract()
    require(frozenset(gate.expected_tests(q.SOURCE / "Tests")) == inventory)


def command(*args, timeout=30):
    return subprocess.check_output(args, cwd=q.SOURCE, text=True, stdin=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=timeout).strip()


def canonical_uuid(value):
    return str(uuid.UUID(value)) == value.lower()


def open_folder(stack, path):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    stack.callback(os.close, fd)
    return fd


def container(stack, device, deadline):
    require(canonical_uuid(device))
    home = Path(command("xcrun", "simctl", "get_app_container", device, "org.example.MomentLine", "data",
                        timeout=remaining(deadline)))
    base = Path.home() / "Library/Developer/CoreSimulator/Devices"
    require(home.parent == base / device / "data/Containers/Data/Application" and canonical_uuid(home.name))
    return open_folder(stack, home / "tmp")


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def inspect(bundle, device, build, outcome, window):
    require(bundle.is_dir() and not bundle.is_symlink() and (bundle / "Info.plist").is_file()
            and not (bundle / "Info.plist").is_symlink())
    deadline = time.monotonic() + 20
    summary, tree = [ev.fe.read_view(bundle, k, deadline) for k in ("summary", "tests")]
    ev.primary(outcome, summary, tree, device.lower(), build)
    with ExitStack() as stack:
        try:
            mirror = container(stack, device, min(deadline, time.monotonic() + 5))
        except Exception:
            mirror = None
        try:
            folder = bundle.parent / "export"
            require(not os.path.lexists(folder))
            subprocess.run(["xcrun", "xcresulttool", "export", "attachments", "--path", str(bundle),
                            "--output-path", str(folder)], check=True, timeout=remaining(deadline), **SILENT)
            exported = open_folder(stack, folder)
        except Exception:
            exported = None
        return ev.observe(outcome, summary, tree, device.lower(), build, exported, mirror, window)


def workload(folder, device, build, state):
    # A build and exactly one test invocation share the same simulator and
    # deadline. Do not run a wider selection if either identity is absent.
    state["stage"] = "compilation"
    base = ["xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", "TimeTrace",
            "-configuration", "Debug", "-destination", "platform=iOS Simulator,id=" + device,
            "-destination-timeout", "120", "-derivedDataPath", str(folder / "derived"),
            "-parallel-testing-enabled", "NO", "SWIFT_TREAT_WARNINGS_AS_ERRORS=YES",
            "GCC_TREAT_WARNINGS_AS_ERRORS=YES", "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO",
            "SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) TIMETRACE_R10"]
    deadline = time.monotonic() + 1200
    subprocess.run(base + ["build-for-testing"], check=True, timeout=remaining(deadline), cwd=q.SOURCE, **SILENT)
    state["stage"] = "test_execution"
    bundle = folder / "pair.xcresult"
    require(not os.path.lexists(bundle))
    filters = ["-only-testing:" + identity for identity in sorted(ev.PAIR)]
    args = base + filters + ["-resultBundlePath", str(bundle), "test-without-building"]
    started = time.time_ns()
    try:
        code = subprocess.run(args, timeout=remaining(deadline), cwd=q.SOURCE, **SILENT).returncode
    except (TimeoutError, subprocess.TimeoutExpired):
        state["command"] = "timeout"
        raise
    except OSError:
        state["command"] = "invocation_error"
        raise
    window = started, time.time_ns()
    state["command"] = ("exit_0" if code == 0 else "exit_65" if code == 65 else
                        "signal" if code < 0 else "nonzero")
    if code < 0:
        return
    state["stage"] = "evidence"
    records = inspect(bundle, device, build, state["command"], window)
    state["stage"] = "postcheck"
    checkout()
    state["observations"] = records
    state["stage"] = "complete"


def simulator(folder, state):
    state["stage"] = "toolchain"
    q.toolchain(command, "current")
    state["stage"] = "runtime"
    runtimes = json.loads(command("xcrun", "simctl", "list", "runtimes", "-j"))
    runtime = runtime_id(runtimes, "26.5")
    row, = [r for r in runtimes["runtimes"] if r.get("identifier") == runtime]
    types = json.loads(command("xcrun", "simctl", "list", "devicetypes", "-j"))
    require(sum(t["identifier"] == MODEL for t in types["devicetypes"]) == 1)
    state["stage"] = "creation"
    name = "TimeTrace-" + hashlib.sha256(str(folder).encode()).hexdigest()[:24]
    state["simulator_cleanup"] = "unconfirmed"
    device = command("xcrun", "simctl", "create", name, MODEL, runtime)
    require(canonical_uuid(device))
    try:
        state["stage"] = "boot"
        command("xcrun", "simctl", "boot", device)
        command("xcrun", "simctl", "bootstatus", device, "-b", timeout=240)
        devices = json.loads(command("xcrun", "simctl", "list", "devices", "-j"))["devices"][runtime]
        selected, = [d for d in devices if d["udid"] == device]
        require(selected["state"] == "Booted" and selected["deviceTypeIdentifier"] == MODEL
                and selected["name"] == name)
        state["stage"] = "appearance"
        command("xcrun", "simctl", "ui", device, "appearance", "light")
        require(command("xcrun", "simctl", "ui", device, "appearance").lower() == "light")
        workload(folder, device, row.get("buildversion"), state)
    finally:
        state["simulator_cleanup"] = "failed"
        try:
            command("xcrun", "simctl", "delete", device, timeout=60)
            state["simulator_cleanup"] = "passed"
        except Exception:
            pass


def execute():
    state = dict(stage="host", command="not_run", simulator_cleanup="not_started", scratch_cleanup="not_started")
    os.umask(0o077)
    try:
        host()
        state["stage"] = "checkout"
        checkout()
        state["stage"] = "scratch"
        folder = Path(tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"])).resolve()
        state["scratch_cleanup"] = "failed"
        try:
            require(shutil.disk_usage(folder).free >= 12 * 1024**3)
            simulator(folder, state)
        finally:
            shutil.rmtree(folder)
            state["scratch_cleanup"] = "passed"
    except Exception:
        pass
    return state


def public(state):
    require(state["stage"] in STAGES and state["command"] in COMMANDS)
    out = dict(scope="focused_pair", qualification="withheld", stage=state["stage"], command=state["command"])
    for key in ("simulator_cleanup", "scratch_cleanup"):
        require(state[key] in ("not_started", "unconfirmed", "passed", "failed"))
        out[key] = state[key]
    if STAGES.index(out["stage"]) < STAGES.index("test_execution"):
        require(out["command"] == "not_run")
    if out["stage"] in ("evidence", "postcheck", "complete"):
        require(out["command"] in ("exit_65", "nonzero", "exit_0"))
    if out["stage"] == "complete":
        require(all(out[k] in ("passed", "failed") for k in ("simulator_cleanup", "scratch_cleanup")))
        items = state["observations"]
        require(set(items) == set(ev.ap.NAMES.values()))
        for identity, key in ev.ap.NAMES.items():
            item = items[key]
            via = item["attribution"]
            require(item["outcome"] in ("passed", "failed"))
            failed = item["outcome"] == "failed"
            require(via in (("export", "mirror", "both", "conflict", "unavailable", "withheld") if failed
                            else ("inapplicable", "conflict", "withheld")))
            result = dict(outcome=item["outcome"], attribution=via)
            approved = []
            for channel in ("export", "mirror"):
                values = item[channel]
                require(type(values) is list and len(values) == 2 and all(v in ev.REASONS for v in values))
                result[channel] = list(values)
                if values == ["verified", "verified"]:
                    approved.append(channel)
            require(not ev.OPTIONAL.intersection(result["mirror"]))
            comparison = item["comparison"]
            require(type(comparison) is list and len(comparison) == 2
                    and all(v in ("same", "different", "unknown") for v in comparison))
            for k, status in enumerate(comparison):
                if result["mirror"][k] != "verified" or result["export"][k] in ("missing", "extraction_failed"):
                    require(status == "unknown")
                if result["export"][k] == result["mirror"][k] == "verified":
                    require(status != "unknown")
                if status == "different":
                    require(k == 1 and via == "conflict")
            result["comparison"] = list(comparison)
            if via in ("export", "mirror", "both"):
                require(approved == (["export", "mirror"] if via == "both" else [via])
                        and not ev.VETO.intersection(result["export"] + result["mirror"])
                        and type(item["point"]) is str and ev.sf.allowed(identity, item["point"]))
                result["point"] = item["point"]
            else:
                require("point" not in item)
                if via == "inapplicable":
                    require(not approved and not ev.VETO.intersection(result["export"] + result["mirror"]))
                if via == "unavailable":
                    require(not approved and not ev.VETO.intersection(result["export"] + result["mirror"]))
                if via == "withheld":
                    require(ev.VETO.intersection(result["export"] + result["mirror"]))
            out[key] = result
        for channel in ("export", "mirror"):
            statuses = [value for key in items for value in out[key][channel]]
            global_errors = {"extraction_failed"}
            if channel == "export":
                global_errors.update(("manifest_shape", "row_shape", "unassigned_attachments", "unassigned_detail"))
            else:
                require(set(statuses) <= {"extraction_failed", "verified", "missing", "contradictory",
                                          "unobserved", "malformed", "payload_shape", "version_unsupported"})
            if global_errors.intersection(statuses):
                require(len(set(statuses)) == 1)
        count = sum(out[k]["outcome"] == "failed" for k in items)
        require(state["command"] in (("exit_65", "nonzero") if count else ("exit_0",)))
    return out


if __name__ == "__main__":
    print("TimeTrace R10 " + json.dumps(public(execute()), sort_keys=True, separators=(",", ":")))
    # A two-case diagnostic cannot turn a release check green, even with two passes.
    raise SystemExit(1)
