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
import r13_evidence as diagnostic
from r10_evidence import require
sys.path.insert(0, str(q.HERE.parents[1] / "scripts"))
from ci_gate import parse_evidence
from qualify_simulator import runtime_id, version

COMMIT = "15d0040aa005d4f867063d38c4819b638952219c"
TREE = "1e95a035880e0d3c1951ff8aab2694f2f97ff5e2"
REF = "refs/heads/ci/d-pre-native-r13"
MODEL = "com.apple.CoreSimulator.SimDeviceType.iPhone-15"
SILENT = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
IOS = "com.apple.CoreSimulator.SimRuntime.iOS-"
# Two checkouts have 120 s each. Reserve 600 s for the work after setup,
# including at least 240 s for the single test launch. Cleanup is separate.
SETUP = 600
BUILD_END = 960
WORK_END = 1200
ENUMERATION = ("timeout", "nonzero", "invocation_error", "setup_exhausted", "setup_timeout")
DISCOVERY = {
    "runtime_enumeration": ENUMERATION,
    "runtime_parsing": ("malformed_inventory",),
    "runtime_validation": ("runtime_unavailable", "runtime_ambiguous", "identity_inconsistent", "malformed_inventory"),
    "device_type_enumeration": ENUMERATION,
    "device_type_parsing": ("malformed_inventory",),
    "device_type_validation": ("device_type_missing", "device_type_ambiguous", "device_type_unavailable",
                               "identity_inconsistent"),
}
FAILURES = {
    "toolchain": ENUMERATION + ("unsupported_format", "identity_inconsistent"),
    **DISCOVERY,
    "creation": ENUMERATION + ("invalid_identifier",),
    "boot_request": ENUMERATION,
    "boot_status": ENUMERATION,
    "device_enumeration": ENUMERATION,
    "device_decoding": ("malformed_inventory",),
    "device_structure": ("malformed_inventory", "unsupported_format"),
    "device_identity": ("runtime_missing", "runtime_mismatch", "device_missing", "device_ambiguous",
                        "identifier_mismatch", "name_mismatch", "model_mismatch", "device_unavailable",
                        "not_booted", "unsupported_format"),
    "appearance_set": ENUMERATION,
    "appearance_read": ENUMERATION,
    "appearance_validation": ("unsupported_format", "mismatch"),
    "compilation": ("setup_exhausted", "timeout", "nonzero", "invocation_error", "invalid_status",
                    "settings_rejected", "product_rejected", "signature_rejected", "inspection_timeout"),
    "test_execution": ("result_conflict", "test_budget", "invalid_status"),
    "evidence": ("work_exhausted", "timeout", "unavailable", "rejected"),
}
STAGES = ("host", "checkout", "scratch", *FAILURES, "postcheck", "complete")
COMMANDS = ("unknown", "not_run", "invocation_error", "timeout", "signal", "exit_65", "nonzero", "exit_0")


def host(ref=REF, job="focused-pair"):
    env = os.environ
    required = dict(GITHUB_REPOSITORY="SmithSoftwareDev/TimeTrace_iOS", GITHUB_REPOSITORY_ID="1503017113",
                    GITHUB_REF=ref, GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1", GITHUB_JOB=job,
                    RUNNER_ARCH="ARM64", RUNNER_OS="macOS", TIMETRACE_RUNNER_ENVIRONMENT="github-hosted")
    require(all(env.get(k) == v for k, v in required.items()))
    require(sys.platform == "darwin" and platform.machine() == "arm64")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    repo = event["repository"]
    require(event["created"] is True and event["forced"] is False and event["before"] == "0" * 40
            and event["ref"] == ref and repo["full_name"] == required["GITHUB_REPOSITORY"]
            and repo["private"] is False and repo["visibility"] == "public" and repo["id"] == 1503017113
            and event["after"] == env["GITHUB_SHA"] and re.fullmatch("[0-9a-f]{40}", event["after"]))


def checkout():
    q.check_checkout(q.HERE.parents[1], os.environ["GITHUB_SHA"])
    q.check_checkout(q.SOURCE, COMMIT, TREE)
    gate, inventory = ev.fe.contract()
    require(frozenset(gate.expected_tests(q.SOURCE / "Tests")) == inventory)


def command(*args, timeout=30, inventory=False, discard=False):
    if discard:
        subprocess.run(args, cwd=q.SOURCE, check=True, timeout=timeout, **SILENT)
        return ""
    value = subprocess.check_output(args, cwd=q.SOURCE, text=True, stdin=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=timeout)
    return value if inventory else value.strip()


def canonical_uuid(value):
    try:
        return type(value) is str and value.isascii() and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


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


def inspect(bundle, device, build, outcome, window, reader=diagnostic):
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
        return reader.observe(outcome, summary, tree, device.lower(), build, exported, mirror, window)


def exhausted(state, reason):
    state["reason"] = reason
    raise TimeoutError


def allocation(state, boundary, refusal):
    # A standalone workload may supply only one shared deadline. The
    # hosted controller always supplies both earlier launch cutoffs.
    deadline = state["work_deadline"]
    limit = min(deadline, state.get(boundary, deadline))
    now = time.monotonic()
    if now >= limit:
        exhausted(state, refusal)
    return now


def workload(folder, device, build, state, profile=None):
    state["stage"] = "compilation"
    source = q.SOURCE if profile is None else profile.source
    signing = ("CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO") if profile is None else profile.settings
    base = ["xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", "TimeTrace",
            "-configuration", "Debug", "-destination", "platform=iOS Simulator,id=" + device,
            "-destination-timeout", "180", "-derivedDataPath", str(folder / "derived"),
            "-parallel-testing-enabled", "NO", "SWIFT_STRICT_CONCURRENCY=complete",
            "SWIFT_TREAT_WARNINGS_AS_ERRORS=YES", "GCC_TREAT_WARNINGS_AS_ERRORS=YES",
            *signing,
            "SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) TIMETRACE_R10"]
    if profile is not None:
        try:
            profile.guard(base, device, folder)
        except Exception:
            blocked(state, "settings_rejected")
    end = state["work_deadline"]
    now = allocation(state, "setup_deadline", "setup_exhausted")
    budget = min(end, state.get("build_deadline", end)) - now
    if budget <= 0:
        exhausted(state, "setup_exhausted")
    try:
        compiled = subprocess.run(base + ["build-for-testing"], check=True, timeout=budget, cwd=source, **SILENT)
    except (TimeoutError, subprocess.TimeoutExpired):
        blocked(state, "timeout")
    except subprocess.CalledProcessError:
        blocked(state, "nonzero")
    except OSError:
        blocked(state, "invocation_error")

    if profile is not None:
        if type(compiled.returncode) is not int or compiled.returncode:
            blocked(state, "invalid_status")
        profile.inspect_product(folder, state)
    state["stage"] = "test_execution"
    bundle = folder / "pair.xcresult"
    if os.path.lexists(bundle):
        blocked(state, "result_conflict")
    filters = ["-only-testing:" + identity for identity in sorted(ev.PAIR)]
    args = base + filters + ["-resultBundlePath", str(bundle), "test-without-building"]
    budget = end - allocation(state, "build_deadline", "test_budget")
    if type(compiled.returncode) is not int or compiled.returncode:
        state["stage"] = "compilation"
        blocked(state, "invalid_status")
    started = time.time_ns()
    try:
        code = subprocess.run(args, timeout=budget, cwd=source, **SILENT).returncode
    except (TimeoutError, subprocess.TimeoutExpired):
        state["command"] = "timeout"
        raise
    except OSError:
        state["command"] = "invocation_error"
        raise
    window = started, time.time_ns()
    if type(code) is not int:
        state["command"] = "unknown"
        blocked(state, "invalid_status")
    state["command"] = ("exit_0" if code == 0 else "exit_65" if code == 65 else
                        "signal" if code < 0 else "nonzero")
    if code < 0:
        return
    state["stage"] = "evidence"
    if time.monotonic() >= end:
        blocked(state, "work_exhausted")
    try:
        records = inspect(bundle, device, build, state["command"], window,
                          diagnostic if profile is None else profile.reader)
    except (TimeoutError, subprocess.TimeoutExpired):
        blocked(state, "timeout")
    except OSError:
        blocked(state, "unavailable")
    except Exception:
        blocked(state, "rejected")
    if time.monotonic() >= end + 20:
        blocked(state, "timeout")
    state["stage"] = "postcheck"
    checkout()
    if profile is not None:
        profile.verify_inputs()
    state["observations"] = records
    state["stage"] = "complete"


def blocked(state, reason):
    state["reason"] = reason
    raise ValueError("Focused diagnostic blocked")


def setup(state, stage, limit, *args, inventory=False, discard=False):
    state["stage"] = stage
    left = state.get("setup_deadline", float("inf")) - time.monotonic()
    if left <= 0:
        exhausted(state, "setup_exhausted")
    if stage == "creation":
        state["simulator_cleanup"] = "unconfirmed"
    try:
        return command(*args, timeout=min(limit, left), inventory=inventory, discard=discard)
    except (subprocess.TimeoutExpired, TimeoutError):
        blocked(state, "setup_timeout" if left < limit else "timeout")
    except subprocess.CalledProcessError:
        blocked(state, "nonzero")
    except OSError:
        blocked(state, "invocation_error")
    except UnicodeError:
        if inventory:
            state["stage"] = ("device_decoding" if stage == "device_enumeration"
                              else stage.removesuffix("_enumeration") + "_parsing")
            blocked(state, "malformed_inventory")
        if stage == "creation":
            blocked(state, "invalid_identifier")
        if stage == "appearance_read":
            state["stage"] = "appearance_validation"
        blocked(state, "unsupported_format")


def check_depth(value, depth=0):
    require(depth <= 64)
    if type(value) in (dict, list):
        for child in (value.values() if type(value) is dict else value):
            check_depth(child, depth + 1)


def decoded(state, stage, raw):
    state["stage"] = stage
    try:
        require(type(raw) is str and len(raw) <= 4 * 1024**2)
        data = parse_evidence(raw.encode("utf-8"))
        check_depth(data)
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return data
    except (TypeError, ValueError, RecursionError, OverflowError):
        blocked(state, "malformed_inventory")


def inventory(state, stage, key, timeout):
    raw = setup(state, stage + "_enumeration", timeout, "xcrun", "simctl", "list", key, "-j", inventory=True)
    data = decoded(state, stage + "_parsing", raw)
    try:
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


def verify_boot(state, raw, device, runtime, name):
    data = decoded(state, "device_decoding", raw)
    state["stage"] = "device_structure"
    if type(data) is not dict or type(data.get("devices")) is not dict:
        blocked(state, "unsupported_format")
    groups = data["devices"]
    if len(groups) > 4096:
        blocked(state, "malformed_inventory")
    matches = []
    names = []
    count = 0
    for key, devices in groups.items():
        if not key or not key.isprintable() or type(devices) is not list:
            blocked(state, "unsupported_format")
        count += len(devices)
        if count > 4096:
            blocked(state, "malformed_inventory")
        for row in devices:
            if type(row) is not dict or type(row.get("udid")) is not str:
                blocked(state, "unsupported_format")
            if not canonical_uuid(row["udid"]):
                blocked(state, "malformed_inventory")
            if row["udid"].lower() == device.lower():
                matches.append((key, row))
            if row.get("name") == name:
                names.append(row["udid"])

    state["stage"] = "device_identity"
    if len(matches) > 1 or len(names) > 1:
        blocked(state, "device_ambiguous")
    if not matches:
        if names:
            blocked(state, "identifier_mismatch")
        blocked(state, "device_missing" if runtime in groups else "runtime_missing")
    key, selected = matches[0]
    if key != runtime or any(selected.get(field, runtime) != runtime for field in ("runtime", "runtimeIdentifier")):
        blocked(state, "runtime_mismatch")
    if selected["udid"] != device:
        blocked(state, "identifier_mismatch")
    if (any(type(selected.get(k)) is not str or not selected[k] for k in ("state", "deviceTypeIdentifier", "name"))
            or type(selected.get("isAvailable", True)) is not bool):
        blocked(state, "unsupported_format")
    if selected["deviceTypeIdentifier"] != MODEL:
        blocked(state, "model_mismatch")
    if selected["name"] != name:
        blocked(state, "name_mismatch")
    if not selected.get("isAvailable", True) or selected.get("availabilityError") not in (None, ""):
        blocked(state, "device_unavailable")
    if selected.get("availability", "available") not in ("(available)", "available"):
        blocked(state, "unsupported_format")
    if selected["state"] != "Booted":
        blocked(state, "not_booted")


def simulator(folder, state, profile=None, *, worker=None):
    state["stage"] = "toolchain"
    try:
        q.toolchain(lambda *args: setup(state, "toolchain", 120, *args), "current")
    except OSError:
        if "reason" in state:
            raise
        blocked(state, "invocation_error")
    except ValueError:
        if "reason" in state:
            raise
        blocked(state, "identity_inconsistent")
    runtime, build = discover(state)
    name = "TimeTrace-" + hashlib.sha256(str(folder).encode()).hexdigest()[:24]
    device = setup(state, "creation", 180, "xcrun", "simctl", "create", name, MODEL, runtime)
    if not canonical_uuid(device):
        blocked(state, "invalid_identifier")
    try:
        setup(state, "boot_request", 180, "xcrun", "simctl", "boot", device, discard=True)
        setup(state, "boot_status", 240, "xcrun", "simctl", "bootstatus", device, "-b", discard=True)
        raw = setup(state, "device_enumeration", 180, "xcrun", "simctl", "list", "devices", "-j", inventory=True)
        verify_boot(state, raw, device, runtime, name)
        setup(state, "appearance_set", 180, "xcrun", "simctl", "ui", device, "appearance", "light", discard=True)
        appearance = setup(state, "appearance_read", 180, "xcrun", "simctl", "ui", device, "appearance")
        state["stage"] = "appearance_validation"
        if type(appearance) is not str or appearance.lower() not in ("light", "dark"):
            blocked(state, "unsupported_format")
        if appearance.lower() != "light":
            blocked(state, "mismatch")
        (worker or workload)(folder, device, build, state, profile)
    finally:
        state["simulator_cleanup"] = "failed"
        try:
            command("xcrun", "simctl", "delete", device, timeout=60, discard=True)
            state["simulator_cleanup"] = "passed"
        except Exception:
            pass


def execute(profile=None):
    state = dict(stage="host", command="not_run", simulator_cleanup="not_started", scratch_cleanup="not_started")
    start = time.monotonic()
    state.update(setup_deadline=start + SETUP, build_deadline=start + BUILD_END, work_deadline=start + WORK_END)
    os.umask(0o077)
    try:
        host(REF if profile is None else profile.ref)
        state["stage"] = "checkout"
        checkout()
        state["stage"] = "scratch"
        folder = Path(tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"])).resolve()
        state["scratch_cleanup"] = "failed"
        try:
            require(shutil.disk_usage(folder).free >= 12 * 1024**3)
            if profile is not None:
                profile.prepare(folder, state)
            simulator(folder, state, profile)
        finally:
            shutil.rmtree(folder)
            state["scratch_cleanup"] = "passed"
    except Exception:
        pass
    return state


def public(state, *, current=False, reader=diagnostic):
    require(set(state) <= {"stage", "reason", "command", "simulator_cleanup", "scratch_cleanup",
                           "observations", "work_deadline", "setup_deadline", "build_deadline"})
    stage = state["stage"]
    code = state["command"]
    require(type(stage) is str and stage in STAGES and type(code) is str and code in COMMANDS)
    sim, scratch = state["simulator_cleanup"], state["scratch_cleanup"]
    require(type(sim) is str and type(scratch) is str)
    out = dict(scope="focused_pair", qualification="withheld", stage=stage, command=code,
               simulator_cleanup=sim, scratch_cleanup=scratch)
    if stage in FAILURES and not (stage == "test_execution" and code in ("signal", "timeout", "invocation_error")):
        reason = state.get("reason")
        require(type(reason) is str and reason in FAILURES[stage])
        out["reason"] = reason
    else:
        require("reason" not in state)
    require(("observations" in state) == (stage == "complete"))
    if stage in ("host", "checkout"):
        require(scratch == "not_started")
    elif stage == "scratch":
        require(scratch in ("not_started", "passed", "failed"))
    else:
        require(scratch in ("passed", "failed"))
    if STAGES.index(stage) < STAGES.index("creation"):
        require(sim == "not_started")
    elif stage == "creation":
        require(sim == ("not_started" if out["reason"] == "setup_exhausted" else "unconfirmed"))
    else:
        require(sim in ("passed", "failed"))
    if STAGES.index(stage) < STAGES.index("test_execution"):
        require(code == "not_run")
    elif stage == "test_execution":
        if "reason" in out:
            require(code == ("unknown" if out["reason"] == "invalid_status" else "not_run"))
        else:
            require(code in ("timeout", "signal", "invocation_error"))
    else:
        require(code in ("exit_65", "nonzero", "exit_0"))
    if out["stage"] == "complete":
        require(all(out[k] in ("passed", "failed") for k in ("simulator_cleanup", "scratch_cleanup")))
        items = state["observations"]
        require(set(items) == set(ev.ap.NAMES.values()))
        if current or any("display" in item for item in items.values()):
            out.update(reader.projection(items, code))
            return out
        # Offline replay of the frozen R10–R12 fixtures only. The wire
        # encoder and the R13 receipt validator always require current=True.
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


def wire(state):
    record = public(state, current=True)
    line = "TimeTrace R13 " + json.dumps(record, sort_keys=True, separators=(",", ":"))
    require(line.isascii() and len(line) < 1024)
    return line


if __name__ == "__main__":
    print(wire(execute()))
    # A two-case diagnostic cannot turn a release check green, even with two passes.
    raise SystemExit(1)
