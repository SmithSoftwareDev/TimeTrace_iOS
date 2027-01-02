#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One ad hoc Debug simulator diagnostic. Never request credentials or a profile."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time

import r10 as driver
import r14_evidence as evidence
from r10_evidence import require

BEFORE = "48539c5372409f80fec56ba770b647be25e9400ef7136f6e70018e9fc7a9fb8a"
AFTER = "476cf48b5cb46f0600efaebe8394729e6486fb35762fa2030bd61a30e04ff936"
HOST = "org.example.MomentLine"
SETTINGS = ("CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM=", "PROVISIONING_PROFILE=",
            "PROVISIONING_PROFILE_SPECIFIER=")
HINTS = {"id_group", "id_only", "group_only", "neither", "unavailable", "unresolved"}


def fingerprint(root, files):
    digests = hashlib.sha256()
    require(len(files) == 45)
    for name in sorted(files):
        path = root / name
        require(path.is_file() and path.resolve() == path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        digests.update(f"{name} {digest}\n".encode())
    return digests.hexdigest()


def overlay(folder, source, deadline):
    """The original checkout is immutable. Pin both sides of the temporary instrumentation."""
    copy = folder / "observed"
    require(not os.path.lexists(copy))
    shutil.copytree(source, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    paths = list(copy.rglob("*"))
    require(not any(p.is_symlink() for p in paths))
    files = tuple(str(p.relative_to(copy)) for p in paths if p.is_file())
    require(fingerprint(copy, files) == BEFORE)
    patch = Path(__file__).with_name("r14-observation.patch").resolve(strict=True)
    subprocess.run(["git", "apply", "--whitespace=error-all", str(patch)], cwd=copy,
                   env=dict(PATH=os.environ["PATH"], GIT_CEILING_DIRECTORIES=str(folder),
                            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull),
                   check=True, timeout=min(5, driver.remaining(deadline)), **driver.SILENT)
    require(set(files) == {str(p.relative_to(copy)) for p in copy.rglob("*") if not p.is_dir()})
    require(fingerprint(copy, files) == AFTER)
    return copy, files


def guard(args, device, folder):
    require(driver.canonical_uuid(device))
    require(args == [
        "xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", "TimeTrace",
        "-configuration", "Debug", "-destination", "platform=iOS Simulator,id=" + device,
        "-destination-timeout", "180", "-derivedDataPath", str(folder / "derived"),
        "-parallel-testing-enabled", "NO", "SWIFT_STRICT_CONCURRENCY=complete",
        "SWIFT_TREAT_WARNINGS_AS_ERRORS=YES", "GCC_TREAT_WARNINGS_AS_ERRORS=YES",
        *SETTINGS, "SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) TIMETRACE_R10"])
    require(not any(k.startswith(("XCODE_XCCONFIG_FILE", "CODE_SIGN", "OTHER_CODE_SIGN",
                                  "DEVELOPMENT_TEAM", "PROVISIONING_PROFILE", "EXPANDED_CODE_SIGN",
                                  "XCODE_PRODUCT_BUILD_VERSION_OVERRIDE", "AD_HOC_CODE_SIGNING_ALLOWED"))
                    for k in os.environ))


def product(folder):
    app = folder / "derived/Build/Products/Debug-iphonesimulator/TimeTrace.app"
    for root, suffix in ((app, ""), (app / "PlugIns/TimeTraceTests.xctest", "Tests")):
        require(root.is_dir() and root.resolve() == root)
        require(not os.path.lexists(root / "embedded.mobileprovision"))
        info = root / "Info.plist"
        require(info.is_file() and not info.is_symlink() and info.stat().st_size <= 262144)
        data = plistlib.loads(info.read_bytes(), dict_type=Unique)
        name = "TimeTrace" + suffix
        require(data["CFBundleIdentifier"] == HOST + suffix and data["CFBundleExecutable"] == name)
        require(data.get("DTPlatformName", "iphonesimulator") == "iphonesimulator")
        require(data["CFBundleSupportedPlatforms"] == ["iPhoneSimulator"])
        require((root / name).is_file() and not (root / name).is_symlink() and (root / name).stat().st_size > 0)
    return app


def display(app, deadline, *options):
    # Display only. Xcode is the sole builder. Do not save tool output.
    response = subprocess.run(["/usr/bin/codesign", "--display", *options, str(app)],
                              capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=min(4, driver.remaining(deadline)))
    require(len(response.stdout) + len(response.stderr) <= 262144)
    return response


class Unique(dict):
    def __setitem__(self, key, value):
        require(key not in self)
        super().__setitem__(key, value)


def entitlement_hint(raw):
    # This is a static display hint, never a process entitlement assertion.
    try:
        data = plistlib.loads(raw, dict_type=Unique)
        require(isinstance(data, dict))
        app = data.get("application-identifier")
        groups = data.get("keychain-access-groups", [])
        require("application-identifier" not in data or
                type(app) is str and re.fullmatch(r"(?:[A-Z0-9]{10}\.)?" + re.escape(HOST), app))
        require("com.apple.application-identifier" not in data or
                app and data["com.apple.application-identifier"] == app)
        require(type(groups) is list and all(type(g) is str and re.fullmatch(
            r"[A-Za-z0-9_-]+(?:[.][A-Za-z0-9_-]+)*", g) for g in groups) and len(groups) == len(set(groups)))
        if app:
            return "id_group" if groups else "id_only"
        return "group_only" if groups else "neither"
    except Exception:
        return "unresolved"


def signature(app, deadline):
    response = display(app, deadline, "--verbose=4")
    lines = (response.stdout + b"\n" + response.stderr).splitlines()
    require(not any(line.startswith(b"Authority=") or
                    line.startswith(b"TeamIdentifier=") and line != b"TeamIdentifier=not set"
                    for line in lines))
    require(response.returncode == 0 and [s for s in lines if s.startswith(b"Signature=")] == [b"Signature=adhoc"])
    require([s for s in lines if s.startswith(b"Identifier=")] == [b"Identifier=" + HOST.encode()])
    try:
        hint = display(app, deadline, "--entitlements", "-", "--xml")
        if hint.returncode == 0 and hint.stdout:
            return entitlement_hint(hint.stdout)
    except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
        pass
    return "unavailable"


class Focused:
    ref = "refs/heads/ci/d-pre-native-r14"
    settings = SETTINGS
    reader = evidence
    hint = None

    def prepare(self, folder, state):
        self.source, self.files = overlay(folder, driver.q.SOURCE, state["setup_deadline"])

    def verify_inputs(self):
        require(fingerprint(self.source, self.files) == AFTER)

    def guard(self, args, device, folder):
        require(self.source == folder / "observed")
        self.verify_inputs()
        guard(args, device, folder)

    def inspect_product(self, folder, state):
        try:
            self.verify_inputs()
            app = product(folder)
        except Exception:
            driver.blocked(state, "product_rejected")
        try:
            self.hint = signature(app, min(state["build_deadline"], time.monotonic() + 8))
        except (subprocess.TimeoutExpired, TimeoutError):
            driver.blocked(state, "inspection_timeout")
        except Exception:
            driver.blocked(state, "signature_rejected")


def wire(state, hint):
    body = driver.public(state, current=True, reader=evidence)
    if body["stage"] in ("test_execution", "evidence", "postcheck", "complete"):
        require(type(hint) is str and hint in HINTS)
        body.update(signature="adhoc", static_hint=hint)
    else:
        require(hint is None)
    line = "TimeTrace R14 " + json.dumps(body, sort_keys=True, separators=(",", ":"))
    require(line.isascii() and len(line) < 1280)
    return line


if __name__ == "__main__":
    profile = Focused()
    print(wire(driver.execute(profile), profile.hint))
    raise SystemExit(1)
