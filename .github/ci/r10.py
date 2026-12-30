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
from ci_gate import parse_evidence
from qualify_simulator import runtime_id, version

COMMIT = "15d0040aa005d4f867063d38c4819b638952219c"
TREE = "1e95a035880e0d3c1951ff8aab2694f2f97ff5e2"
REF = "refs/heads/ci/d-pre-native-r11"
MODEL = "com.apple.CoreSimulator.SimDeviceType.iPhone-15"
SILENT = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
IOS = "com.apple.CoreSimulator.SimRuntime.iOS-"
ENUMERATION = ("timeout", "nonzero", "invocation_error")
DISCOVERY = {
    "runtime_enumeration": ENUMERATION,
    "runtime_parsing": ("malformed_inventory",),
    "runtime_validation": ("runtime_unavailable", "runtime_ambiguous", "identity_inconsistent", "malformed_inventory"),
    "device_type_enumeration": ENUMERATION,
    "device_type_parsing": ("malformed_inventory",),
    "device_type_validation": ("device_type_missing", "device_type_ambiguous", "device_type_unavailable",
                               "identity_inconsistent"),
}
STAGES = ("host", "checkout", "scratch", "toolchain", *DISCOVERY, "creation", "boot", "appearance",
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


def command(*args, timeout=30, inventory=False):
    value = subprocess.check_output(args, cwd=q.SOURCE, text=True, stdin=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=timeout)
    return value if inventory else value.strip()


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
    deadline = state["work_deadline"]
    subprocess.run(base + ["build-for-testing"], check=True, timeout=remaining(deadline), cwd=q.SOURCE, **SILENT)
    state["stage"] = "test_execution"
    bundle = folder / "pair.xcresult"
    require(not os.path.lexists(bundle))
    filters = ["-only-testing:" + identity for identity in sorted(ev.PAIR)]
    args = base + filters + ["-resultBundlePath", str(bundle), "test-without-building"]
    budget = remaining(deadline)
    started = time.time_ns()
    try:
        code = subprocess.run(args, timeout=budget, cwd=q.SOURCE, **SILENT).returncode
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


def blocked(state, reason):
    state["reason"] = reason
    raise ValueError("Discovery blocked")


def inventory(state, stage, key, timeout):
    state["stage"] = stage + "_enumeration"
    try:
        raw = command("xcrun", "simctl", "list", key, "-j", timeout=timeout, inventory=True)
    except (subprocess.TimeoutExpired, TimeoutError):
        blocked(state, "timeout")
    except subprocess.CalledProcessError:
        blocked(state, "nonzero")
    except OSError:
        blocked(state, "invocation_error")
    except UnicodeError:
        state["stage"] = stage + "_parsing"
        blocked(state, "malformed_inventory")

    state["stage"] = stage + "_parsing"
    try:
        require(type(raw) is str and len(raw) <= 4 * 1024**2)
        data = parse_evidence(raw.encode("utf-8"))
        json.dumps(data, allow_nan=False)
        rows = data[key]
        require(type(rows) is list and len(rows) <= 4096)
        for row in rows:
            ident = row["identifier"]
            require(type(ident) is str and ident.isprintable() and 0 < len(ident) <= 256
                    and not any(c.isspace() for c in ident))
            if key == "runtimes":
                require(type(row["isAvailable"]) is bool)
                if ident.startswith(IOS):
                    version(row["version"])
            elif "isAvailable" in row:
                require(type(row["isAvailable"]) is bool)
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
        blocked(state, "malformed_inventory")
    state["stage"] = stage + "_validation"
    return rows


def discover(state):
    # R9 used separate command limits for the driver and the controller.
    rows = inventory(state, "runtime", "runtimes", 180)
    candidates = []
    for row in rows:
        ident = row["identifier"]
        if not ident.startswith(IOS):
            continue
        exact_id = ident in (IOS + "26-5", IOS + "26-5-0")
        exact_version = version(row["version"]) == (26, 5, 0)
        if exact_id != exact_version:
            blocked(state, "identity_inconsistent")
        if exact_id:
            candidates.append(row)
    if len(candidates) > 1:
        blocked(state, "runtime_ambiguous")
    if not candidates or not candidates[0]["isAvailable"]:
        blocked(state, "runtime_unavailable")
    row = candidates[0]
    if (row["version"] not in ("26.5", "26.5.0") or row.get("name", "iOS 26.5") not in ("iOS 26.5", "iOS 26.5.0")
            or row.get("platform", "iOS") != "iOS"):
        blocked(state, "identity_inconsistent")
    build = row.get("buildversion")
    if "buildversion" in row and (type(build) is not str or not re.fullmatch(r"[A-Za-z0-9]{1,64}", build)):
        blocked(state, "malformed_inventory")
    # Also require the original simulator driver's exact version/identifier contract.
    try:
        runtime = runtime_id({"runtimes": rows}, "26.5")
        require(runtime == row["identifier"])
    except (KeyError, TypeError, ValueError):
        blocked(state, "identity_inconsistent")

    types = inventory(state, "device_type", "devicetypes", 120)
    phones = [item for item in types if item["identifier"] == MODEL]
    if len(phones) > 1:
        blocked(state, "device_type_ambiguous")
    if not phones:
        blocked(state, "device_type_missing")
    phone = phones[0]
    if phone.get("name", "iPhone 15") != "iPhone 15" or phone.get("productFamily", "iPhone") != "iPhone":
        blocked(state, "identity_inconsistent")
    if not phone.get("isAvailable", True):
        blocked(state, "device_type_unavailable")
    return runtime, build


def simulator(folder, state):
    state["stage"] = "toolchain"
    q.toolchain(command, "current")
    runtime, build = discover(state)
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
        workload(folder, device, build, state)
    finally:
        state["simulator_cleanup"] = "failed"
        try:
            command("xcrun", "simctl", "delete", device, timeout=60)
            state["simulator_cleanup"] = "passed"
        except Exception:
            pass


def execute():
    state = dict(stage="host", command="not_run", simulator_cleanup="not_started", scratch_cleanup="not_started")
    # Both checkouts have two-minute step caps. Share 20 minutes from
    # controller entry through testing, reserving time for evidence,
    # postchecks, simulator deletion and scratch cleanup within 30 minutes.
    state["work_deadline"] = time.monotonic() + 1200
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
    if out["stage"] in DISCOVERY:
        reason = state.get("reason")
        require(type(reason) is str and reason in DISCOVERY[out["stage"]])
        require(out["simulator_cleanup"] == "not_started" and out["scratch_cleanup"] in ("passed", "failed"))
        require("observations" not in state)
        out["reason"] = reason
    else:
        require("reason" not in state)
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
    print("TimeTrace R11 " + json.dumps(public(execute()), sort_keys=True, separators=(",", ":")))
    # A two-case diagnostic cannot turn a release check green, even with two passes.
    raise SystemExit(1)
