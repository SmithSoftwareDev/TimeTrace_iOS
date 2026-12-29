#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One exact source, disposable iPhone, runtime, appearance and suite per invocation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import struct
import sys
import traceback
import time
import uuid

sys.dont_write_bytecode = True
import native_evidence
from ci_gate import parse_evidence, verify_results, verify_summary, expected_tests
from ui_gate import expected_ui, validate_ui, require

ROOT = Path(__file__).resolve().parent.parent


def checked(value, pattern):
    require(isinstance(value, str) and re.fullmatch(pattern, value), "Unexpected metadata")
    return value


def version(value):
    parts = checked(value, r"[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?").split(".")
    return tuple(int(v) for v in parts + ["0"] * (3 - len(parts)))


def runtime_id(data, requested):
    required = version(requested)
    require(required >= (17, 0, 0), "Unsupported runtime")
    matches = [r["identifier"] for r in data["runtimes"] if r.get("isAvailable") is True
               and re.fullmatch(r"com\.apple\.CoreSimulator\.SimRuntime\.iOS-[0-9-]+", r["identifier"])
               and version(r["version"]) == required]
    require(len(matches) == 1, "Missing or ambiguous runtime")
    suffix = matches[0].split(".iOS-", 1)[1]
    major, minor, patch = required
    short = f"{major}-{minor}"
    require(suffix == f"{short}-{patch}" or (patch == 0 and suffix == short),
            "Conflicting runtime identity")
    return matches[0]


def validate_destination(summary, udid, runtime):
    configs = summary.get("devicesAndConfigurations")
    require(isinstance(configs, list) and len(configs) == 1, "Ambiguous destination")
    require(isinstance(configs[0], dict), "Malformed configuration")
    validate_device(configs[0].get("device"), udid, runtime)


def validate_device(device, udid, runtime):
    canonical = str(uuid.UUID(udid))
    require(isinstance(device, dict) and device.get("platform") == "iOS Simulator" and udid.lower() == canonical and
            isinstance(device["deviceId"], str) and device["deviceId"].lower() == canonical and
            version(device["osVersion"]) == version(runtime), "Wrong destination")


def source_identity(command, commit, tree):
    checked(commit, r"[0-9a-f]{40}")
    checked(tree, r"[0-9a-f]{40}")
    require(command("git", "rev-parse", "HEAD") == commit and
            command("git", "rev-parse", "HEAD^{tree}") == tree and
            not command("git", "status", "--porcelain", "--untracked-files=all", "--ignored"),
            "Source identity or cleanliness mismatch")


def inspect_results(summary_path, tree_path, mode, udid, runtime, model=None, os_build=None):
    # Hash the same bytes we parse, including on the error-sensitive paths.
    raw = [native_evidence.regular(p, 64 * 1024 * 1024).read_bytes()
           for p in (summary_path, tree_path)]
    summary, tree = map(parse_evidence, raw)
    validate_destination(summary, udid, runtime)
    reports = [summary["devicesAndConfigurations"][0]["device"]]
    if isinstance(tree, dict) and "devices" in tree:
        devices = tree["devices"]
        require(isinstance(devices, list) and len(devices) == 1, "Ambiguous test tree destination")
        validate_device(devices[0], udid, runtime)
        reports.append(devices[0])
    expected_model = {"iPhone-SE-3rd-generation": "iPhone SE (3rd generation)",
                      "iPhone-15": "iPhone 15", "iPhone-15-Pro-Max": "iPhone 15 Pro Max"}.get(model)
    for key, selected in (("modelName", expected_model), ("osBuildNumber", os_build)):
        values = [report[key] for report in reports if key in report]
        require(all(isinstance(v, str) and v.strip() and v == values[0] and
                    (selected is None or v == selected) for v in values),
                "Contradictory simulator metadata")
    if mode == "ui":
        names = validate_ui(summary, tree, expected_ui())
        target = "TimeTraceUITests"
    else:
        require(mode == "unit", "Unknown suite")
        required = expected_tests(ROOT / "Tests")
        verify_summary(summary, len(required))
        require(verify_results(tree, required) == len(required) == 105, "Unit count mismatch")
        names = sorted(required)
        target = "TimeTraceTests"
    counts = {k: summary[k] for k in ("result", "totalTestCount", "passedTests", "failedTests",
                                       "expectedFailures", "skippedTests", "testFailures")}
    # Only the validated target, suite and method can enter the evidence tree.
    observed = {}
    for group in tree["testNodes"][0]["children"][0]["children"]:
        for case in group["children"]:
            item = target + "/" + group["name"] + "/" + case["nodeIdentifier"].split("/")[-1].removesuffix("()")
            require(item in names and item not in observed, "Unverified result")
            observed[item] = case["result"]
    require(sorted(observed) == names, "Missing leaf")
    return dict(target=target, summary=counts, results=observed,
                raw_sha256=[hashlib.sha256(item).hexdigest() for item in raw])


def simulator_macho(data):
    """Inspect the actual executable header, including supported fat slices."""
    def slice_info(binary):
        require(len(binary) >= 32 and binary[:4] == b"\xcf\xfa\xed\xfe",
                "Not a 64-bit little-endian simulator Mach-O")
        _, cpu, subtype, kind, count, table_size, _, _ = struct.unpack_from("<8I", binary)
        require(cpu in (0x01000007, 0x0100000C) and kind == 2 and
                0 < count <= 4096 and 32 + table_size <= len(binary),
                "Invalid simulator executable header")
        builds, cursor = [], 32
        for _ in range(count):
            require(cursor + 8 <= 32+table_size, "Truncated simulator command")
            cmd, n = struct.unpack_from("<2I", binary, cursor)
            require(n >= 8 and n % 8 == 0 and cursor+n <= 32+table_size,
                    "Invalid simulator command size")
            if cmd == 0x32:
                require(n >= 24, "Truncated build version")
                platform, minimum, sdk, tools = struct.unpack_from("<4I", binary, cursor+8)
                require(n == 24+8*tools and platform == 7 and minimum == 17 << 16
                        and sdk >= minimum, "Unexpected simulator platform or SDK")
                builds.append(sdk)
            elif cmd in (0x24, 0x25, 0x2F, 0x30):
                raise ValueError("Legacy platform command conflicts with simulator identity")
            cursor += n
        require(len(builds) == 1 and cursor == 32+table_size, "Ambiguous simulator build version")
        sdk = builds[0]
        return cpu, subtype, (sdk >> 16, (sdk >> 8) & 255, sdk & 255)

    # Xcode can emit a thin or universal 64-bit simulator executable.
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        wide = data[:4] == b"\xca\xfe\xba\xbf"
        stride = 32 if wide else 20
        require(len(data) >= 8, "Truncated universal header")
        count = struct.unpack_from(">I", data, 4)[0]
        require(1 <= count <= 2 and 8+count*stride <= len(data), "Invalid universal architecture count")
        spans, infos = [], []
        for i in range(count):
            pos = 8 + i*stride
            if wide:
                cpu, subtype, offset, size, align, reserved = struct.unpack_from(">IIQQII", data, pos)
                require(reserved == 0, "Unexpected fat64 reserved field")
            else:
                cpu, subtype, offset, size, align = struct.unpack_from(">5I", data, pos)
            require(align <= 30 and offset % (1 << align) == 0 and
                    offset >= 8+count*stride and size > 0 and offset+size <= len(data)
                    and all(offset+size <= a or offset >= b for a, b in spans),
                    "Invalid or overlapping universal slice")
            spans.append((offset, offset+size))
            info = slice_info(data[offset:offset+size])
            require(info[:2] == (cpu, subtype), "Universal architecture mismatch")
            infos.append(info)
        require(len({i[0] for i in infos}) == len(infos), "Repeated architecture")
    else:
        infos = [slice_info(data)]
    require(len({i[2] for i in infos}) == 1, "Universal SDK mismatch")
    return {"architectures": sorted("arm64" if i[0] == 0x0100000C else "x86_64" for i in infos),
            "sdk": ".".join(map(str, infos[0][2]))}


def inspect_release(product, settings):
    """Require the optimized simulator app, independently of UI test outcome."""
    import plistlib
    require(settings["CONFIGURATION"] == "Release" and settings["PLATFORM_NAME"] == "iphonesimulator"
            and settings["IPHONEOS_DEPLOYMENT_TARGET"] == "17.0"
            and settings["TARGETED_DEVICE_FAMILY"] == "1"
            and settings["PRODUCT_BUNDLE_IDENTIFIER"] == "org.example.MomentLine"
            and settings["SWIFT_OPTIMIZATION_LEVEL"] == "-O"
            and settings["SWIFT_COMPILATION_MODE"] == "wholemodule"
            and settings["ENABLE_TESTABILITY"] == settings["ENABLE_PREVIEWS"] == "NO"
            and settings["CODE_SIGNING_ALLOWED"] == "NO"
            and "DEBUG" not in settings.get("SWIFT_ACTIVE_COMPILATION_CONDITIONS", "").split(),
            "Unexpected Release settings")
    require(product.is_dir() and not product.is_symlink(), "Missing Release simulator product")
    for path in product.rglob("*"):
        require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1 and path.name in
                {"Info.plist", "TimeTrace", "Assets.car", "PrivacyInfo.xcprivacy", "PkgInfo",
                 "AppIcon60x60@2x.png", "AppIcon60x60@3x.png"}, "Unexpected Release product file")
    metadata = read_plist(product / "Info.plist")
    required = {"CFBundleIdentifier": "org.example.MomentLine", "CFBundleShortVersionString": "0.1",
                "CFBundleVersion": "3", "MinimumOSVersion": "17.0", "CFBundleExecutable": "TimeTrace",
                "UIDeviceFamily": [1], "CFBundleSupportedPlatforms": ["iPhoneSimulator"]}
    require(all(json.dumps(metadata.get(k)) == json.dumps(v) for k, v in required.items()),
            "Unexpected Release metadata")
    privacy = read_plist(product / "PrivacyInfo.xcprivacy")
    require(plistlib.dumps(privacy) == plistlib.dumps(read_plist(ROOT / "TimeTrace/PrivacyInfo.xcprivacy")),
            "Privacy mismatch")
    binary = product / "TimeTrace"
    require(binary.stat().st_size > 0 and os.access(binary, os.X_OK)
            and (product / "Assets.car").stat().st_size > 0, "Incomplete Release app")
    data = binary.read_bytes()
    return {"platform": "iOS Simulator", "optimization": "-O", "privacy_match": True,
            "binary_sha256": hashlib.sha256(data).hexdigest(), "metadata": required,
            "macho": simulator_macho(data)}


def read_plist(path):
    import plistlib
    return plistlib.loads(path.read_bytes())


def mark(private, label):
    # A fresh private directory belongs to this invocation. No tool output,
    # arguments, exception strings or record data enter the stage journal.
    with (private / "stages").open("ab") as journal:
        journal.write(label.encode("ascii") + b"\n")


def run(args, private, log):
    def stage(label):
        mark(private, label)

    def command(*parts, timeout=180):
        p = subprocess.run(parts, cwd=ROOT, stderr=log, stdout=subprocess.PIPE,
                           timeout=timeout, text=True)
        log.write(p.stdout)
        log.flush()
        p.check_returncode()
        return p.stdout.strip()

    stage("source")
    source_identity(command, args.commit, args.tree)
    require(args.suite != "unit" or args.configuration == "Debug",
            "Do not enable testability for the shipping app")
    model = checked(args.model, r"iPhone-[A-Za-z0-9-]{1,48}")
    stage("toolchain")
    xcode = checked(command("xcodebuild", "-version"), r"Xcode [0-9.]+\nBuild version [A-Za-z0-9]+")
    sdk = command("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version")
    require(version(sdk) >= version(args.runtime), "Incompatible SDK")
    if "TIMETRACE_REQUIRED_XCODE" in os.environ:
        require(xcode == os.environ["TIMETRACE_REQUIRED_XCODE"] and
                sdk == os.environ["TIMETRACE_REQUIRED_SDK"], "Selected toolchain changed")
    stage("runtime")
    runtimes = json.loads(command("xcrun", "simctl", "list", "runtimes", "-j"))
    runtime = runtime_id(runtimes, args.runtime)
    selected = [item for item in runtimes["runtimes"] if item["identifier"] == runtime]
    require(len(selected) == 1, "Ambiguous selected runtime")
    os_build = selected[0].get("buildversion")
    device_type = "com.apple.CoreSimulator.SimDeviceType." + model
    stage("creation")
    name = "TimeTrace-" + hashlib.sha256(str(private).encode()).hexdigest()[:24]
    device = command("xcrun", "simctl", "create", name, device_type, runtime)
    require(device.lower() == str(uuid.UUID(device)), "Malformed identifier")
    try:
        stage("boot")
        # Kept only for bounded outer recovery if this process is interrupted.
        with (private / "created").open("x") as receipt:
            receipt.write(device)
        command("xcrun", "simctl", "boot", device)
        command("xcrun", "simctl", "bootstatus", device, "-b", timeout=240)
        devices = json.loads(command("xcrun", "simctl", "list", "devices", "-j"))["devices"][runtime]
        require(sum(1 for d in devices if d["udid"] == device and d["state"] == "Booted" and
                    d["deviceTypeIdentifier"] == device_type) == 1, "Wrong simulated phone")
        stage("appearance")
        command("xcrun", "simctl", "ui", device, "appearance", args.appearance)
        require(command("xcrun", "simctl", "ui", device, "appearance").lower() == args.appearance,
                "Appearance mismatch")
        result = private / "run.xcresult"
        scheme = "TimeTraceUI" if args.suite == "ui" else "TimeTrace"
        build = ["xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", scheme,
                 "-configuration", args.configuration, "-destination", "platform=iOS Simulator,id="+device,
                 "-destination-timeout", "180", "-derivedDataPath", str(private/"derived"),
                 "-parallel-testing-enabled", "NO",
                 "SWIFT_TREAT_WARNINGS_AS_ERRORS=YES", "GCC_TREAT_WARNINGS_AS_ERRORS=YES",
                 "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO"]
        # One build, one execution, no retries. Both share the same source,
        # derived products, scheme, simulator and 30-minute time budget.
        stage("compilation")
        deadline = time.monotonic() + 1800
        compiled = subprocess.run(build + ["build-for-testing"], cwd=ROOT,
                                  stdout=log, stderr=log, timeout=1800).returncode
        require(type(compiled) is int and compiled == 0, "Native compilation command failed")
        stage("test_execution")
        started = time.time()
        # The failure marker is local to this run and never contains a message,
        # path, exit code supplied as text, or test output. Failure to write it
        # cannot change either the primary exception or the cleanup sequence.
        outcome = "unknown"
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                outcome = "no_budget"
            require(remaining > 0, "No execution budget")
            try:
                status = subprocess.run(build + ["-resultBundlePath", str(result), "test-without-building"],
                                        cwd=ROOT, stdout=log, stderr=log, timeout=remaining).returncode
            except subprocess.TimeoutExpired:
                outcome = "command_timeout"
                raise
            except OSError:
                outcome = "invocation_error"
                raise
            finished = time.time()
            if type(status) is int and status:
                outcome = "signal" if status < 0 else ("exit_65" if status == 65 else "nonzero")
            require(type(status) is int and status == 0, "Native test command failed")
        except Exception:
            try:
                with (private / "test-command").open("x", encoding="ascii") as marker:
                    marker.write(outcome)
            except Exception:
                pass
            raise
        paths = []
        for category, label in (("summary", "summary_export"), ("tests", "tree_export")):
            stage(label)
            path = private / (category+".json")
            with path.open("xb") as f:
                subprocess.run(["xcrun", "xcresulttool", "get", "test-results", category,
                                "--path", str(result)], stdout=f, stderr=log, timeout=120, check=True)
            paths.append(path)
        stage("evidence_validation")
        evidence = inspect_results(*paths, args.suite, device, args.runtime, model, os_build)
        stage("attachment_export")
        evidence["supplemental"] = native_evidence.collect(
            args.suite, command, result, device, started, finished, progress=stage)
        if args.configuration == "Release":
            stage("product_validation")
            settings = json.loads(command("xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", scheme,
                                          "-configuration", "Release", "-destination", "platform=iOS Simulator,id="+device,
                                          "-derivedDataPath", str(private/"derived"), "-showBuildSettings", "-json",
                                          "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO"))
            targets = [v["buildSettings"] for v in settings if v["target"] == "TimeTrace"]
            require(len(targets) == 1, "Missing or ambiguous app settings")
            product = private/"derived/Build/Products/Release-iphonesimulator/TimeTrace.app"
            evidence["release"] = inspect_release(product, targets[0])
            require(version(evidence["release"]["macho"]["sdk"]) == version(sdk),
                    "Simulator executable SDK disagrees with selected SDK")
        evidence.update(commit=args.commit, tree=args.tree, suite=args.suite,
                        configuration=args.configuration, platform="iOS Simulator",
                        runtime=args.runtime, model=model, appearance=args.appearance,
                        sdk=sdk, xcode=xcode, clean=True, compiled=compiled, xcodebuild=status)
        stage("validated")
    finally:
        # Preserve the original failed stage even if deletion also fails.
        primary = sys.exc_info()[0] is not None
        try:
            command("xcrun", "simctl", "delete", device, timeout=60)
        except Exception:
            stage("cleanup_failed")
            if not primary:
                raise
        else:
            stage("cleanup_passed")
    stage("source_postcheck")
    source_identity(command, args.commit, args.tree)
    return evidence


def main():
    global ROOT
    parser = argparse.ArgumentParser()
    for name in ("commit", "tree", "model", "runtime", "output"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--suite", choices=["unit", "ui"], required=True)
    parser.add_argument("--configuration", choices=["Debug", "Release"], required=True)
    parser.add_argument("--appearance", choices=["light", "dark"], required=True)
    parser.add_argument("--reviewed-source", action="store_true")
    args = parser.parse_args()
    if args.reviewed_source:
        # The updated CI driver lives in the harness. Build only the sibling
        # checkout, whose commit, tree and clean state are independently pinned.
        source = ROOT.parent / "source"
        if ROOT.name != "harness" or Path.cwd() != source or source.resolve() != source:
            return 2
        ROOT = source
    os.umask(0o077)
    out = Path(args.output).resolve()
    if sys.platform != "darwin" or out == ROOT or ROOT in out.parents:
        return 2
    out.mkdir()
    private = out / "private"
    private.mkdir()
    with (private/"diagnostics.log").open("x") as log:
        try:
            evidence = run(args, private, log)
        except Exception:
            traceback.print_exc(file=log)
            return 1
    mark(private, "projection")
    payload = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
    (out/"verified.json").write_bytes(payload)
    mark(private, "complete")
    print("Verified simulator evidence SHA-256", hashlib.sha256(payload).hexdigest())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("Simulator qualification blocked. Inspect private diagnostics.")
