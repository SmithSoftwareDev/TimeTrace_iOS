#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One CI-only qualification cell. Only validated aggregate data may leave the runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from device_package import COMMIT, TREE, digest_file, require

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2] / "source"
MODELS = {"small": "iPhone-SE-3rd-generation", "large": "iPhone-15-Pro-Max", "medium": "iPhone-15"}
SIZES = tuple(MODELS)
# Independent hashes of reviewed, sorted, newline-delimited test identities.
INVENTORY = {"unit": "1a6a325b404b3ed655cd28b972d8f670515fd32edcb9f3fedb4a99e8d25e29a7",
             "ui": "6bb0921b6552fc90c912f215425d1c348d26ada5db0dc08f5769c4aeb3c9a5cc"}
CASES = {
    f"{track}-{suite}-{size}-{theme}-{config.lower()}": (track, suite, size, theme, config)
    for track in ("floor", "current")
    for suite, configurations in (("unit", ["Debug"]), ("ui", ["Debug", "Release"]))
    for size in SIZES
    for theme in ("light", "dark")
    for config in configurations
}


def validate_host():
    env = os.environ
    require(env.get("GITHUB_REPOSITORY") == "SmithSoftwareDev/TimeTrace_iOS"
            and env.get("GITHUB_REPOSITORY_ID") == "1503017113"
            and env.get("GITHUB_REF") == "refs/heads/ci/d-pre-native"
            and env.get("GITHUB_EVENT_NAME") == "push" and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("TIMETRACE_RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("RUNNER_OS") == "macOS" and sys.platform == "darwin", "Wrong host")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    require(event["repository"]["private"] is False and event["repository"]["visibility"] == "public"
            and event["repository"]["id"] == 1503017113 and event["after"] == env["GITHUB_SHA"],
            "Wrong repository event")


def check_checkout(root, commit, tree=None):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args], text=True,
                                       stderr=subprocess.DEVNULL, timeout=30).strip()
    require(re.fullmatch("[0-9a-f]{40}", commit) and git("rev-parse", "HEAD") == commit
            and (tree is None or git("rev-parse", "HEAD^{tree}") == tree)
            and not git("status", "--porcelain", "--untracked-files=all", "--ignored"),
            "Unclean or unexpected checkout")


def toolchain(command, track):
    # Only preinstalled Xcode and runtimes. Never substitute a newer OS for 17.0.
    paths = {p.resolve() for p in Path("/Applications").glob("Xcode*.app")
             if re.fullmatch(r"Xcode(?:_[0-9.]+)?\.app", p.name)
             and re.fullmatch(r"Xcode(?:_[0-9.]+)?\.app", p.resolve().name)}
    versions = []
    for path in sorted(paths):
        os.environ["DEVELOPER_DIR"] = str(path / "Contents/Developer")
        try:
            value = command("xcodebuild", "-version")
            found = re.fullmatch(r"Xcode ([0-9]+(?:\.[0-9]+){0,2})\nBuild version [A-Za-z0-9]+", value)
            if not found:
                continue
            version = tuple(map(int, found[1].split(".")))
            if version[0] < (16 if track == "floor" else 26):
                continue
            sdk = command("xcrun", "--sdk", "iphoneos" if track == "device" else "iphonesimulator",
                          "--show-sdk-version")
            if not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?", sdk):
                continue
            if int(sdk.split(".")[0]) < (17 if track == "floor" else 26):
                continue
            if track == "floor":
                runtimes = json.loads(command("xcrun", "simctl", "list", "runtimes", "-j"))["runtimes"]
                if not any(r.get("isAvailable") is True and r.get("version") in ("17.0", "17.0.0")
                           and r.get("identifier") == "com.apple.CoreSimulator.SimRuntime.iOS-17-0"
                           for r in runtimes):
                    continue
            versions.append((version, value, sdk, str(path)))
        except subprocess.CalledProcessError:
            continue
    require(versions, "No approved installed toolchain")
    _, xcode, sdk, selected = max(versions)
    os.environ["DEVELOPER_DIR"] = str(Path(selected) / "Contents/Developer")
    return xcode, sdk


def release_binary(command, product, expected_hash, device):
    binary = product / "TimeTrace"
    require(digest_file(binary) == expected_hash, "Unexpected executable bytes")
    arch = command("xcrun", "lipo", "-archs", str(binary)).split()
    require(arch and set(arch) <= {"arm64", "x86_64"} and len(set(arch)) == len(arch)
            and (not device or arch == ["arm64"]), "Unexpected architecture")
    for cpu in arch:
        output = command("xcrun", "otool", "-arch", cpu, "-l", str(binary))
        for token in ("cmd LC_MAIN", "segname __TEXT", "sectname __text", "cmd LC_BUILD_VERSION"):
            require(token in output, "Incomplete executable")
        if device:
            require("cmd LC_CODE_SIGNATURE" not in output, "Signed device binary")
        dependencies = command("xcrun", "otool", "-arch", cpu, "-L", str(binary)).splitlines()[1:]
        require(dependencies and all(item.strip().startswith(("/System/Library/Frameworks/", "/usr/lib/",
                "@rpath/libswift")) for item in dependencies), "Unexpected dependency")


def measurements(supplemental, directory):
    # Reconcile the projected numbers against one raw attachment while it
    # is still private. Rounded durations remain local to the job.
    operations = {"reopen", "calendar", "saveOne", "editOne", "deleteOne", "selected10", "handoff10"}
    require(isinstance(supplemental, dict) and set(supplemental) == {"sha256", "main_actor_ms"}
            and re.fullmatch(r"[0-9a-f]{64}", supplemental["sha256"]),
            "Incomplete measurement provenance")
    samples = supplemental["main_actor_ms"]
    require(isinstance(samples, dict) and set(samples) == {"1000", "10000", "20000"},
            "Missing measurements")
    clean = {}
    for count, row in samples.items():
        require(isinstance(row, dict) and set(row) == operations and all(
            type(v) in (int, float) and 0 < v <= 1_800_000 for v in row.values()),
            "Invalid measurement")
        clean[count] = {key: round(row[key], 3) for key in operations}
    require(directory.is_dir() and not directory.is_symlink(), "Missing attachments")
    matches = []
    for path in directory.iterdir():
        if (not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1
                and 0 < path.stat().st_size <= 8192):
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() == supplemental["sha256"]:
                matches.append(raw)
    require(len(matches) == 1 and
            json.dumps(json.loads(matches[0]), sort_keys=True) == json.dumps(samples, sort_keys=True),
            "Unbound measurement evidence")
    return clean


def reconcile(data, directory, suite, runtime):
    # Replay the pinned reader over the original bytes in this process. Hash
    # agreement alone cannot establish that the raw files contain passing tests.
    scripts = (SOURCE / "scripts").resolve()
    sys.path.insert(0, str(scripts))
    try:
        import qualify_simulator as reader
        require(Path(reader.__file__).resolve() == scripts / "qualify_simulator.py",
                "Unverified result reader")
        summary, tree = (directory / name for name in ("summary.json", "tests.json"))
        raw = reader.native_evidence.regular(summary, 64 * 1024 * 1024).read_bytes()
        destination = reader.parse_evidence(raw)["devicesAndConfigurations"][0]["device"]
        observed = reader.inspect_results(summary, tree, suite, destination["deviceId"], runtime, data["model"])
        require(data["platform"] == "iOS Simulator" and
                all(data[k] == v for k, v in observed.items()), "Contradictory native evidence")
        if suite == "unit":
            folder = directory / "attachments"
            expected = {**reader.native_evidence.history(folder), **reader.native_evidence.memory(folder)}
            require(json.dumps(data["supplemental"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                    "Unbound attachments")
        else:
            packet = data["supplemental"]
            require(isinstance(packet, dict) and set(packet) == {"local_files_sha256", "correction_sha256"},
                    "Missing UI provenance")
            _, observed_digest = reader.native_evidence.correction(directory / "attachments")
            require(observed_digest == packet["correction_sha256"], "Unbound corrected event")
            verify_outputs({"local_files_sha256": packet["local_files_sha256"]})
    except (OSError, LookupError, TypeError, AttributeError, ValueError) as error:
        raise ValueError("Inconsistent native evidence") from error
    finally:
        sys.path.pop(0)


def memory_count(supplemental, directory):
    # A second count and digest check rejects even unlisted duplicate exports.
    samples = supplemental["peak_rss_bytes"]
    order = ("baseline", "1000", "10000", "20000")
    require(isinstance(samples, dict) and set(samples) == set(order), "Missing process peaks")
    previous = 0
    for count in order:
        value = samples[count]
        require(type(value) is int and 0 < value <= 2**63 - 1 and value >= previous,
                "Invalid process peak")
        previous = value
    matches = [item for item in directory.iterdir()
               if not item.is_symlink() and item.is_file() and item.stat().st_nlink == 1
               and 0 < item.stat().st_size <= 8192 and digest_file(item) == supplemental["memory_sha256"]]
    require(len(matches) == 1, "Ambiguous process peaks")
    return len(order)


def verify_outputs(supplemental):
    require(isinstance(supplemental, dict) and set(supplemental) == {"local_files_sha256"},
            "Missing local outputs")
    hashes = supplemental["local_files_sha256"]
    require(isinstance(hashes, dict) and set(hashes) == {"json", "txt", "md", "pdf"}
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values())
            and len(set(hashes.values())) == 4, "Invalid local outputs")


def qualify(cell, folder, log):
    def command(*args):
        return subprocess.check_output(args, cwd=SOURCE, text=True, stderr=log, timeout=120).strip()

    device = cell == "unsigned-device"
    require(device or cell in CASES, "Unknown job")
    track = "device" if device else CASES[cell][0]
    require(shutil.disk_usage(folder).free >= 8 * 1024 ** 3, "Insufficient free space")
    xcode, sdk = toolchain(command, track)
    config = folder / "diagnostics.xcconfig"
    config.write_text("SWIFT_STRICT_CONCURRENCY = complete\nSWIFT_TREAT_WARNINGS_AS_ERRORS = YES\n"
                      "GCC_TREAT_WARNINGS_AS_ERRORS = YES\nCODE_SIGNING_ALLOWED = NO\n"
                      "CODE_SIGNING_REQUIRED = NO\n")
    os.environ["XCODE_XCCONFIG_FILE"] = str(config)
    out = folder / "validation"
    report = dict(cell=cell, commit=COMMIT, tree=TREE, xcode=xcode, sdk=sdk)
    if device:
        settings = json.loads(command("xcodebuild", "-project", "TimeTrace.xcodeproj", "-scheme", "TimeTrace",
                                      "-configuration", "Release", "-sdk", "iphoneos", "-destination",
                                      "generic/platform=iOS", "-showBuildSettings", "-json"))
        targets = [row["buildSettings"] for row in settings if row["target"] == "TimeTrace"]
        required = dict(CONFIGURATION="Release", PLATFORM_NAME="iphoneos", IPHONEOS_DEPLOYMENT_TARGET="17.0",
                        SWIFT_OPTIMIZATION_LEVEL="-O", SWIFT_COMPILATION_MODE="wholemodule",
                        ENABLE_TESTABILITY="NO", ENABLE_PREVIEWS="NO", SWIFT_STRICT_CONCURRENCY="complete",
                        CODE_SIGNING_ALLOWED="NO", CODE_SIGNING_REQUIRED="NO", TARGETED_DEVICE_FAMILY="1")
        require(len(targets) == 1 and all(targets[0].get(k) == v for k, v in required.items())
                and "DEBUG" not in targets[0].get("SWIFT_ACTIVE_COMPILATION_CONDITIONS", "").split(),
                "Release settings mismatch")
        build = subprocess.run(["bash", HERE / "build-device.sh", SOURCE, out], text=True, cwd=SOURCE,
                               stdout=subprocess.PIPE, stderr=log, timeout=900, check=True)
        records = [line for line in build.stdout.splitlines() if line.startswith("TIMETRACE_DEVICE_EVIDENCE ")]
        require(len(records) == 2 and records[0] == records[1], "Package checks disagree")
        verified = command(sys.executable, "-B", str(HERE / "device_package.py"), "verify", str(out / "package"))
        require(verified == records[0], "Independent verification disagreement")
        data = json.loads(verified.split(" ", 1)[1])
        require((data["commit"], data["tree"], data["xcode"], data["iphoneos_sdk"]) == (COMMIT, TREE, xcode, sdk)
                and data["device_binary"]["unsigned"] is True and data["source_inventory"] == 45,
                "Device evidence mismatch")
        binary = data["device_binary"]["executable_sha256"]
        release_binary(command, out / "private/DerivedData/Build/Products/Release-iphoneos/TimeTrace.app",
                       binary, True)
        report.update(executable=binary, package=data["ipa_sha256"], unsigned=True)
    else:
        track, suite, size, theme, config = CASES[cell]
        runtime = "17.0" if track == "floor" else sdk
        model = MODELS[size]
        models = json.loads(command("xcrun", "simctl", "list", "devicetypes", "-j"))["devicetypes"]
        require(any(d["identifier"] == "com.apple.CoreSimulator.SimDeviceType." + model
                    for d in models), "Missing phone model")
        args = dict(commit=COMMIT, tree=TREE, suite=suite, model=model, runtime=runtime,
                    appearance=theme, configuration=config)
        invocation = [sys.executable, "-B", "scripts/qualify_simulator.py", "--output", str(out)]
        for key, value in args.items():
            invocation.extend(["--" + key, value])
        result = subprocess.run(invocation, cwd=SOURCE, text=True, stdout=subprocess.PIPE,
                                stderr=log, timeout=2250, check=True)
        raw = (out / "verified.json").read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        require(result.stdout.strip() == "Verified simulator evidence SHA-256 " + digest,
                "Unbound evidence")
        data = json.loads(raw)
        require(json.dumps(data, sort_keys=True, separators=(",", ":")).encode() == raw,
                "Noncanonical projection")
        hashes = [digest_file(out / "private" / name) for name in ("summary.json", "tests.json")]
        require(hashes == data["raw_sha256"], "Unbound result projection")
        require(all(data[k] == v for k, v in args.items()) and data["sdk"] == sdk and data["xcode"] == xcode
                and data["clean"] is True and type(data["xcodebuild"]) is int and data["xcodebuild"] == 0, "Simulator identity mismatch")
        reconcile(data, out / "private", suite, runtime)
        count = 99 if suite == "unit" else 11
        names = ("\n".join(sorted(data["results"])) + "\n").encode()
        expected = dict(result="Passed", totalTestCount=count, passedTests=count,
                        failedTests=0, skippedTests=0, expectedFailures=0, testFailures=[])
        require(len(data["results"]) == count and set(data["results"].values()) == {"Passed"}
                and hashlib.sha256(names).hexdigest() == INVENTORY[suite]
                and json.dumps(data["summary"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                "Incomplete native tests")
        if suite == "unit":
            folder = out / "private/attachments"
            timing = {key: data["supplemental"][key] for key in ("sha256", "main_actor_ms")}
            report["synthetic_main_actor_ms"] = measurements(timing, folder)
            report["verified_peak_samples"] = memory_count(data["supplemental"], folder)
        else:
            # Both the Files digests and the private event attachment were checked in reconcile.
            report["verified_formats"] = 4
        if config == "Release":
            binary = data["release"]["binary_sha256"]
            release_binary(command, out / "private/derived/Build/Products/Release-iphonesimulator/TimeTrace.app",
                           binary, False)
            report["executable"] = binary
        report.update(runtime=runtime, passed=count, model=model, evidence_sha256=digest)
    return report


def public_summary(projection):
    # Even synthetic durations and individual file hashes stay private.
    allowed = {"cell", "commit", "tree", "xcode", "sdk", "runtime", "model", "passed",
               "evidence_sha256", "verified_formats", "executable", "package", "unsigned",
               "run_id", "job", "harness", "verified_peak_samples"}
    summary = {k: projection[k] for k in allowed if k in projection}
    if "synthetic_main_actor_ms" in projection:
        summary["verified_measurements"] = sum(len(row) for row in projection["synthetic_main_actor_ms"].values())
    return summary


def main():
    os.umask(0o077)
    validate_host()
    sha = os.environ["GITHUB_SHA"]
    for stage in ("before", "after"):
        check_checkout(HERE.parents[1], sha)
        check_checkout(SOURCE, COMMIT, TREE)
        if stage == "before":
            with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as scratch:
                folder = Path(scratch)
                with (folder / "checks.log").open("x") as log:
                    projection = qualify(sys.argv[1], folder, log)
    # Only allowlisted source, toolchain, workload and result metadata.
    run_id = os.environ["GITHUB_RUN_ID"]
    job = os.environ["GITHUB_JOB"]
    require(re.fullmatch("[0-9]{1,24}", run_id) and re.fullmatch("[a-z0-9-]{1,80}", job),
            "Invalid run identity")
    projection.update(run_id=run_id, job=job, harness=sha)
    print("TimeTrace verified", json.dumps(public_summary(projection), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("TimeTrace qualification blocked. No native pass recorded.")
