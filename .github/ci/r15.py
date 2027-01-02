#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One current-runtime Debug unit cell. No focused filters or temporary source edits."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
import r10 as base
import r14 as products
from r10_evidence import require
import r15_history as history
import r15_results as results
from r15_wire import render

REF = "refs/heads/ci/d-pre-native-r15"
JOB = "unit-debug"
SETUP, BUILD, WORK, PROOF, POST = 600, 1020, 1800, 2010, 2085
PROHIBITED = ("XCODE_XCCONFIG_FILE", "XCODE_PRODUCT_BUILD_VERSION_OVERRIDE", "CODE_SIGN",
              "OTHER_CODE_SIGN", "DEVELOPMENT_TEAM", "PROVISIONING_PROFILE", "EXPANDED_CODE_SIGN",
              "AD_HOC_CODE_SIGNING_ALLOWED", "SWIFT_ACTIVE_COMPILATION_CONDITIONS", "OTHER_SWIFT_FLAGS",
              "SDKROOT", "SWIFT_EXEC", "TOOLCHAINS", "GCC_PREPROCESSOR_DEFINITIONS", "TEST_HOST",
              "BUNDLE_LOADER", "PRODUCT_BUNDLE_IDENTIFIER", "TIMETRACE_R10", "TIMETRACE_R14", "XCTestConfiguration")


def argv(folder, device, test):
    require(type(test) is bool and base.canonical_uuid(device) and folder.resolve(strict=True) == folder)
    require(not any(key.startswith(PROHIBITED) for key in os.environ))
    args = ["xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", "TimeTrace",
            "-configuration", "Debug", "-destination", "platform=iOS Simulator,id=" + device,
            "-destination-timeout", "180", "-derivedDataPath", str(folder / "derived"),
            "-parallel-testing-enabled", "NO", "SWIFT_STRICT_CONCURRENCY=complete",
            "SWIFT_TREAT_WARNINGS_AS_ERRORS=YES", "GCC_TREAT_WARNINGS_AS_ERRORS=YES",
            *products.SETTINGS, "SWIFT_ACTIVE_COMPILATION_CONDITIONS=DEBUG"]
    if test:
        return args + ["-resultBundlePath", str(folder / "unit.xcresult"), "test-without-building"]
    return args + ["build-for-testing"]


def verify_args(args, folder, device, test):
    require(products.SETTINGS == ("CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM=",
                                  "PROVISIONING_PROFILE=", "PROVISIONING_PROFILE_SPECIFIER="))
    require(args == argv(folder, device, test))


def run(args, cwd, deadline):
    # Inherit only the local toolchain and OS context, never build-setting overrides or CI credentials.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG",
                                       "LC_ALL", "DEVELOPER_DIR", "TMP", "TEMP") if k in os.environ}
    base.remaining(deadline)
    child = subprocess.Popen(args, cwd=cwd, env=env, start_new_session=True, **base.SILENT)
    try:
        status = child.wait(timeout=base.remaining(deadline))
        require(type(status) is int)
        return status
    finally:
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=2)


@contextmanager
def limit(until):
    def expired(*_):
        raise TimeoutError
    prior = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, base.remaining(until))
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prior)


def pristine(source, paths):
    require(products.fingerprint(source, paths) == products.BEFORE)
    for p in source.rglob("*"):
        require(not p.is_symlink())
        if not p.is_dir() and str(p.relative_to(source)) not in paths:
            # Xcode may materialize local IDE state. It must never add a build input.
            relative = p.relative_to(source).parts
            require(relative[0] == "TimeTrace.xcodeproj"
                    and ("xcuserdata" in relative or "project.xcworkspace" in relative)
                    and p.name.endswith((".xcuserstate", ".xcworkspacedata", ".xcsettings", ".plist")))


def prepare(folder):
    source = folder / "application"
    shutil.copytree(base.q.SOURCE, source, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    names = frozenset(str(p.relative_to(source)) for p in source.rglob("*") if p.is_file())
    pristine(source, names)
    return source, names


def workload(folder, device, build, state, prepared):
    source, paths = prepared
    start = state["started"]
    results.step(state, "compilation", "settings_rejected")
    pre = argv(folder, device, False)
    test = argv(folder, device, True)
    verify_args(pre, folder, device, False)
    verify_args(test, folder, device, True)
    pristine(source, paths)
    results.step(state, "compilation", "setup_exhausted")
    base.remaining(start + SETUP)
    results.step(state, "compilation", "invocation_error")
    status = run(pre, source, start + BUILD)
    require(type(status) is int)
    if status:
        results.step(state, "compilation", "signal" if status < 0 else "nonzero")
        return
    results.step(state, "product")
    with limit(start + BUILD):
        pristine(source, paths)
        app = products.product(folder)
        results.step(state, "signature")
        state["hint"] = products.signature(app, min(start + BUILD, time.monotonic() + 8))
    results.step(state, "test_execution", "launch")
    verify_args(test, folder, device, True)
    bundle = folder / "unit.xcresult"
    require(not os.path.lexists(bundle))
    results.step(state, "test_execution", "test_budget")
    base.remaining(start + BUILD)
    beginning = time.time_ns()
    results.step(state, "test_execution", "invocation_error")
    state["command"] = "invocation_error"
    try:
        code = run(test, source, start + WORK)
    except (TimeoutError, subprocess.TimeoutExpired):
        state["command"] = "timeout"
        raise
    span = beginning, time.time_ns()
    require(type(code) is int)
    state["command"] = ("exit_0" if code == 0 else "exit_65" if code == 65 else
                        "signal" if code < 0 else "nonzero")
    if code < 0:
        results.step(state, "test_execution", "signal")
        return
    results.step(state, "views", "work_exhausted")
    base.remaining(start + WORK)
    with limit(start + PROOF):
        results.output(state, bundle, device, build, span, start + PROOF, run)


def execute():
    start = time.monotonic()
    state = dict(stage="host", command="not_run", simulator_cleanup="not_started",
                 scratch_cleanup="not_started", source="unchecked", started=start,
                 setup_deadline=start + SETUP)
    os.umask(0o077)
    folder = prepared = None
    try:
        base.host(REF, JOB)
        state["stage"] = "checkout"
        with limit(start + SETUP):
            base.checkout()
            state["stage"] = "scratch"
            folder = Path(tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"])).resolve()
            state["scratch_cleanup"] = "failed"
            require(shutil.disk_usage(folder).free >= 12 * 1024**3)
            prepared = prepare(folder)
        base.simulator(folder, state, prepared, worker=workload)
    except history.Invalid as exc:
        state.update(stage="history", reason=exc.kind, role=exc.role)
    except (TimeoutError, subprocess.TimeoutExpired):
        if state["stage"] == "test_execution" and state["command"] == "timeout":
            state["reason"] = "timeout"
        elif state.get("reason") not in ("setup_timeout", "setup_exhausted", "test_budget", "work_exhausted"):
            state["reason"] = "timeout"
    except Exception:
        state.setdefault("reason", "invalid")
    finally:
        if prepared is not None:
            state["source"] = "failed"
            try:
                # Simulator deletion may already have taken its separate 60-second allowance.
                with limit(min(start + POST + 60, time.monotonic() + 75)):
                    pristine(*prepared)
                    base.checkout()
                    state["source"] = "passed"
            except Exception:
                pass
        if folder is not None:
            try:
                with limit(min(start + POST + 105, time.monotonic() + 45)):
                    shutil.rmtree(folder)
                    require(not os.path.lexists(folder))
                    state["scratch_cleanup"] = "passed"
            except Exception:
                pass
    return state


def finish(state):
    try:
        line, accepted = render(state)
    except Exception:
        line, accepted = ('TimeTrace R15 {"qualification":"withheld","scope":"unit_debug_105",'
                          '"stage":"projection_rejected"}'), False
    print(line, flush=True)
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(finish(execute()))
