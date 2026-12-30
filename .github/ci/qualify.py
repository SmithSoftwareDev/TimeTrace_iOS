#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One isolated qualification cell. Publish only the allowlisted summary or
blocked status. On a failed test command the latter can include categories,
counts, up to three failed public identities and two fixed assertion codes."""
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
from device_package import COMMIT as BASE_COMMIT, TREE as BASE_TREE, digest_file, require

# Only the isolated Debug unit cell consumes the test-only source revision.
COMMIT = "b167f68340f710c76b98a9efaf7312a015804ae0"
TREE = "3309e9a77075abe5bc544953957097fa30733796"

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2] / "source"
MODELS = {"small": "iPhone-SE-3rd-generation", "large": "iPhone-15-Pro-Max", "medium": "iPhone-15"}
SIZES = tuple(MODELS)
# Independent hashes of reviewed, sorted, newline-delimited test identities.
INVENTORY = {"unit": "445fe5cf0b604345a29790b7bff471e89cc192b21a4a06d23f86928baa31d08a",
             "ui": "6bb0921b6552fc90c912f215425d1c348d26ada5db0dc08f5769c4aeb3c9a5cc"}
CASES = {
    f"{track}-{suite}-{size}-{theme}-{config.lower()}": (track, suite, size, theme, config)
    for track in ("floor", "current")
    for suite, configurations in (("unit", ["Debug"]), ("ui", ["Debug", "Release"]))
    for size in SIZES
    for theme in ("light", "dark")
    for config in configurations
}


CELL = "current-unit-medium-light-debug"
REQUIRED_XCODE = "Xcode 26.6\nBuild version 17F113"
REQUIRED_SDK = "26.5"
PHASES = ("source", "toolchain", "runtime", "creation", "boot", "appearance", "compilation",
          "test_execution", "summary_export", "tree_export", "evidence_validation",
          "attachment_export", "attachment_validation")
FINISH = ("validated", "cleanup_passed", "source_postcheck", "projection", "complete")
OUTER = ("host", "checkout", "scratch", "capacity", "toolchain_selection", "model",
         "child", "stage_evidence", "projection_validation", "raw_replay", "inventory",
         "measurement_validation", "cleanup", "scratch_cleanup", "checkout_postcheck",
         "publication_validation", "product_validation", "unclassified")


class Status:
    # No message, tool output or arbitrary string is ever a diagnostic value.
    def __init__(self):
        self.stage = "host"
        self.simulator = "not_started"
        self.scratch = "not_started"
        self.recovery = "not_attempted"
        self.outcome = "failed"
        self.failure = None
        self.export_review = None

    def blocked(self):
        def fixed(value, choices):
            return value if type(value) is str and value in choices else "unknown"

        report = dict(result="blocked", stage=fixed(self.stage, PHASES + OUTER + FINISH[2:4]),
                    outcome=fixed(self.outcome, ("failed", "interrupted", "timeout")),
                    simulator_cleanup=fixed(self.simulator, ("not_started", "passed", "failed")),
                    scratch_cleanup=fixed(self.scratch, ("not_started", "passed", "failed")),
                    recovery=fixed(self.recovery, ("not_attempted", "passed", "failed")))

        if report["stage"] == "test_execution" and report["outcome"] == "failed" and self.failure is not None:
            try:
                from failure_evidence import public
                report["test_failure"] = public(self.failure)
                if self.failure.review is not None and self.simulator in ("passed", "failed"):
                    from tree_diagnostics import projection
                    report["tree_review"] = projection(self.failure.review)
            except Exception:
                pass
        if (report["stage"] in ("evidence_validation", "raw_replay") and report["outcome"] == "failed"
                and self.export_review is not None and self.simulator in ("passed", "failed")):
            try:
                from tree_diagnostics import projection
                detail = projection(self.export_review)
                if detail["issue_keys"] == "none":
                    report["tree_review"] = detail
            except Exception:
                pass
        return report


def private_file(path, limit):
    info = path.lstat()
    require(path.is_file() and not path.is_symlink() and info.st_nlink == 1 and
            0 < info.st_size <= limit, "Invalid private evidence")
    return path.read_bytes()


def phases(config):
    return PHASES + (("product_validation",) if config == "Release" else ())


def journal(directory, config, success):
    # Accept only a complete trace on a zero exit. On a nonzero exit the
    # last entered stage is diagnostic only. It cannot establish a pass.
    raw = private_file(directory / "stages", 1024)
    path = phases(config)

    def matches(labels):
        return raw == ("\n".join(labels) + "\n").encode("ascii")

    if success:
        require(matches(path + FINISH), "Unverified stage order")
        try:
            (directory / "test-command").lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("Contradictory command status")
        return "complete", "passed"
    for index, label in enumerate(path):
        prefix = path[:index + 1]
        if matches(prefix):
            return label, ("not_started" if index < path.index("creation") else "unknown")
        if index >= path.index("boot"):
            for result in ("passed", "failed"):
                if matches(prefix + ("cleanup_" + result,)):
                    return label, result
    if matches(path + ("validated", "cleanup_failed")):
        return "cleanup", "failed"
    if matches(path + ("validated",)):
        return "cleanup", "unknown"
    for length in (3, 4):
        if matches(path + FINISH[:length]):
            return FINISH[length - 1], "passed"
    raise ValueError("Inconsistent stage evidence")


def recover(command, directory, model, runtime):
    # Missing proof never authorizes deletion by name alone. A simulator
    # outside the private folder survives a killed child unless removed.
    import uuid
    identifier = private_file(directory / "created", 36).decode("ascii")
    require(str(uuid.UUID(identifier)) == identifier.lower(), "Missing creation receipt")
    name = "TimeTrace-" + hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:24]
    selected = "com.apple.CoreSimulator.SimRuntime.iOS-" + runtime.replace(".", "-")
    devices = json.loads(command("xcrun", "simctl", "list", "devices", "-j"))["devices"]
    matches = [(key, row) for key, group in devices.items() for row in group
               if row["udid"].lower() == identifier.lower()]
    require(len(matches) == 1 and matches[0][0] == selected and matches[0][1]["name"] == name and
            matches[0][1]["deviceTypeIdentifier"] == "com.apple.CoreSimulator.SimDeviceType." + model,
            "Unverified cleanup target")
    command("xcrun", "simctl", "delete", identifier)


def invoke(invocation, out, config, model, runtime, command, log, state):
    state.stage = "child"
    state.simulator = "unknown"
    directory = out / "private"
    try:
        result = subprocess.run(invocation, cwd=SOURCE, text=True, stdout=subprocess.PIPE,
                                stderr=log, timeout=2100, check=True)
        state.stage = "stage_evidence"
        require(type(result.returncode) is int and result.returncode == 0, "Invalid exit")
        _, state.simulator = journal(directory, config, True)
        return result
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        if isinstance(error, subprocess.TimeoutExpired):
            state.outcome = "timeout"
        elif error.returncode != 1:
            state.outcome = "interrupted"
        state.stage = "stage_evidence"
        state.stage, state.simulator = journal(directory, config, False)
        # The failed child has already attempted disposal. Never run the pass
        # validator on this path. Do not inspect a potentially still-live writer.
        if (state.stage == "test_execution" and state.outcome == "failed" and
                config == "Debug" and (model, runtime) == ("iPhone-15", REQUIRED_SDK)):
            try:
                from failure_evidence import inspect_failure
                state.failure = inspect_failure(directory, cleanup_recorded=state.simulator in ("passed", "failed"))
            except Exception:
                pass
        elif (state.stage == "evidence_validation" and state.outcome == "failed"
              and state.simulator in ("passed", "failed") and config == "Debug"
              and (model, runtime) == ("iPhone-15", REQUIRED_SDK)):
            try:
                from failure_evidence import inspect_exports
                state.export_review = inspect_exports(directory)
            except Exception:
                pass
        raise
    finally:
        if state.simulator in ("unknown", "failed") and (directory / "created").exists():
            try:
                recover(command, directory, model, runtime)
                state.recovery = "passed"
            except Exception:
                state.recovery = "failed"


def validate_host():
    env = os.environ
    require(env.get("GITHUB_REPOSITORY") == "SmithSoftwareDev/TimeTrace_iOS"
            and env.get("GITHUB_REPOSITORY_ID") == "1503017113"
            and env.get("GITHUB_REF") == "refs/heads/ci/d-pre-native-r9"
            and env.get("GITHUB_EVENT_NAME") == "push" and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("TIMETRACE_RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("RUNNER_OS") == "macOS" and sys.platform == "darwin", "Wrong host")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    require(event["created"] is True and event["forced"] is False and event["before"] == "0" * 40
            and event["ref"] == env["GITHUB_REF"] and env.get("RUNNER_ARCH") == "ARM64"
            and event["repository"]["private"] is False and event["repository"]["visibility"] == "public"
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
    if track == "current":
        pinned = Path("/Applications/Xcode_26.6.app")
        require(pinned.is_dir() and pinned.resolve() == pinned, "Missing exact approved Xcode")
        os.environ["DEVELOPER_DIR"] = str(pinned / "Contents/Developer")
        xcode = command("xcodebuild", "-version")
        sdk = command("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version")
        require((xcode, sdk) == (REQUIRED_XCODE, REQUIRED_SDK), "Unexpected toolchain")
        return xcode, sdk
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


def replay_unit(reader, data, summary, tree, created, runtime):
    """Bind the original bytes and independently replay the pinned application gate.

    The frozen gate requires () on primary case URLs. Project only that field
    on a private parsed copy. Never substitute its hash for the raw receipt.
    """
    from failure_evidence import LIMIT, small_bytes
    raw = [small_bytes(path, LIMIT) for path in (summary, tree)]
    hashes = [hashlib.sha256(part).hexdigest() for part in raw]
    require(data["raw_sha256"] == hashes, "Unbound raw evidence")
    report = reader.parse_evidence(raw[1])
    expected = reader.expected_tests(SOURCE / "Tests")
    require(len(expected) == 105 and hashlib.sha256(
        ("\n".join(sorted(expected)) + "\n").encode()).hexdigest() == INVENTORY["unit"],
        "Unverified application inventory")
    plan, = report["testNodes"]
    bundle, = plan["children"]
    seen = set()
    changed = False
    for group in bundle["children"]:
        for case in group["children"]:
            name = case["name"]
            require(type(name) is str and name.endswith("()"), "Invalid case")
            key = "TimeTraceTests/" + group["name"] + "/" + name[:-2]
            require(key in expected and key not in seen, "Unbound case")
            seen.add(key)
            bare = "test://com.apple.xcode/TimeTrace/" + key
            require(case["nodeIdentifierURL"] in (bare, bare + "()") and
                    case.get("testIdentifierURL", bare) in (bare, bare + "()"),
                    "Unbound method URL")
            if case["nodeIdentifierURL"] == bare:
                case["nodeIdentifierURL"] = bare + "()"
                changed = True
    require(seen == set(expected), "Missing unit evidence")

    def inspect(path, digest):
        observed = reader.inspect_results(summary, path, "unit", created, runtime, data["model"])
        require(observed["raw_sha256"] == [hashes[0], digest] and
                all(data[k] == observed[k] for k in ("target", "summary", "results")),
                "Contradictory replay")
        require(set(observed) == {"target", "summary", "results", "raw_sha256"},
                "Unexpected replay fields")

    if not changed:
        inspect(tree, hashes[1])
        return
    encoded = json.dumps(report, separators=(",", ":"), allow_nan=False).encode()
    require(reader.parse_evidence(encoded) == report, "Ambiguous replay encoding")
    with tempfile.TemporaryDirectory(dir=tree.parent) as folder:
        view = Path(folder) / "unit.json"
        with view.open("xb") as output:
            output.write(encoded)
        inspect(view, hashlib.sha256(encoded).hexdigest())


def replay_measurements(reader, folder):
    """Replay the two required unit attachments with the same URL-only rule."""
    evidence = reader.native_evidence
    require(folder.is_dir() and not folder.is_symlink(), "Invalid export folder")
    manifest = evidence.regular(folder / "manifest.json", 4_000_000)
    original = manifest.read_bytes()
    rows = reader.parse_evidence(original)
    require(type(rows) is list, "Invalid measurement manifest")
    identity = "TimeTraceTests/" + evidence.TIMING
    uri = "test://com.apple.xcode/TimeTrace/" + identity
    needed = []
    changed = False
    for item in rows:
        for detail in item["attachments"]:
            require(not detail.get("suggestedHumanReadableName", "").startswith("TimeTraceR9"),
                    "Unexpected failure record in passing evidence")
            if not detail.get("suggestedHumanReadableName", "").startswith(
                    ("TimeTraceHistoryMilliseconds", "TimeTraceHistoryPeakRSSBytes")):
                continue
            method = evidence.TIMING.split("/")[1]
            require(item["testIdentifier"] in (evidence.TIMING, identity) and
                    item.get("targetName", "TimeTraceTests") == "TimeTraceTests" and
                    item.get("testName", method) == method and
                    all(item.get(k, identity) in (identity, identity[:-2], evidence.TIMING, evidence.TIMING[:-2])
                        for k in ("nodeIdentifier", "testIdentifierString")),
                    "Unbound measurement test")
            for field in ("testIdentifierURL", "nodeIdentifierURL"):
                if field in item:
                    require(item[field] in (uri, uri[:-2]), "Unbound measurement URL")
            if item.get("testIdentifierURL") == uri[:-2]:
                item["testIdentifierURL"] = uri
                changed = True
            name = detail["exportedFileName"]
            require(re.fullmatch(r"[A-Za-z0-9_.-]{1,240}", name) and not name.startswith(".")
                    and name != "manifest.json" and name not in needed and len(needed) < 2,
                    "Invalid measurement filename")
            needed.append(name)
    require(len(needed) == 2, "Incomplete measurements")

    def inspect(path):
        return {**evidence.history(path), **evidence.memory(path)}

    if not changed:
        return inspect(folder)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        view = Path(temp)
        encoded = json.dumps(rows, separators=(",", ":"), allow_nan=False).encode()
        require(reader.parse_evidence(encoded) == rows, "Ambiguous measurement encoding")
        (view / "manifest.json").write_bytes(encoded)
        for name in needed:
            data = evidence.regular(folder / name, 8192).read_bytes()
            with (view / name).open("xb") as output:
                output.write(data)
        result = inspect(view)
        require(evidence.regular(manifest, 4_000_000).read_bytes() == original,
                "Changed measurement manifest")
        return result


def reconcile(data, directory, suite, runtime):
    # Always run the application reader, including on the compatible unit view.
    # The controller also checks both original unit exports after replay.
    scripts = (SOURCE / "scripts").resolve()
    sys.path.insert(0, str(scripts))
    try:
        import qualify_simulator as reader
        require(Path(reader.__file__).resolve() == scripts / "qualify_simulator.py",
                "Unverified result reader")
        summary, tree = (directory / name for name in ("summary.json", "tests.json"))
        # This receipt is created before boot by simctl create. Do not
        # use the result's own device identifier as its expected identity.
        created = private_file(directory / "created", 36).decode("ascii")
        require(data["platform"] == "iOS Simulator", "Unexpected platform")
        if suite == "unit":
            require(Path(reader.verify_results.__code__.co_filename).resolve() == scripts / "ci_gate.py" and
                    Path(reader.native_evidence.__file__).resolve() == scripts / "native_evidence.py",
                    "Unverified application gate")
            replay_unit(reader, data, summary, tree, created, runtime)
            folder = directory / "attachments"
            expected = replay_measurements(reader, folder)
            require(json.dumps(data["supplemental"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                    "Unbound attachments")
        else:
            observed = reader.inspect_results(summary, tree, suite, created, runtime, data["model"])
            require(all(data[k] == v for k, v in observed.items()), "Contradictory native evidence")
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


def qualify(cell, folder, log, state=None):
    state = state or Status()
    def command(*args):
        return subprocess.check_output(args, cwd=SOURCE, text=True, stderr=log, timeout=120).strip()

    device = cell == "unsigned-device"
    require(device or cell in CASES, "Unknown job")
    track = "device" if device else CASES[cell][0]
    state.stage = "capacity"
    require(shutil.disk_usage(folder).free >= 8 * 1024 ** 3, "Insufficient free space")
    state.stage = "toolchain_selection"
    xcode, sdk = toolchain(command, track)
    if cell == CELL:
        require((xcode, sdk) == (REQUIRED_XCODE, REQUIRED_SDK), "Toolchain mismatch")
        os.environ["TIMETRACE_REQUIRED_XCODE"] = REQUIRED_XCODE
        os.environ["TIMETRACE_REQUIRED_SDK"] = REQUIRED_SDK
    config = folder / "diagnostics.xcconfig"
    config.write_text("SWIFT_STRICT_CONCURRENCY = complete\nSWIFT_TREAT_WARNINGS_AS_ERRORS = YES\n"
                      "GCC_TREAT_WARNINGS_AS_ERRORS = YES\nCODE_SIGNING_ALLOWED = NO\n"
                      "CODE_SIGNING_REQUIRED = NO\n")
    os.environ["XCODE_XCCONFIG_FILE"] = str(config)
    out = folder / "validation"
    commit, tree = (COMMIT, TREE) if cell == CELL else (BASE_COMMIT, BASE_TREE)
    report = dict(cell=cell, commit=commit, tree=tree, xcode=xcode, sdk=sdk)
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
        require((data["commit"], data["tree"], data["xcode"], data["iphoneos_sdk"]) == (commit, tree, xcode, sdk)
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
        state.stage = "model"
        models = json.loads(command("xcrun", "simctl", "list", "devicetypes", "-j"))["devicetypes"]
        require(sum(d["identifier"] == "com.apple.CoreSimulator.SimDeviceType." + model
                    for d in models) == 1, "Missing or ambiguous phone model")
        args = dict(commit=commit, tree=tree, suite=suite, model=model, runtime=runtime,
                    appearance=theme, configuration=config)
        driver = str(HERE.parents[1] / "scripts/qualify_simulator.py") if cell == CELL else "scripts/qualify_simulator.py"
        invocation = [sys.executable, "-B", driver, "--output", str(out)]
        if cell == CELL:
            invocation.append("--reviewed-source")
        for key, value in args.items():
            invocation.extend(["--" + key, value])
        result = invoke(invocation, out, config, model, runtime, command, log, state)
        state.stage = "projection_validation"
        raw = private_file(out / "verified.json", 1024 * 1024)
        digest = hashlib.sha256(raw).hexdigest()
        require(result.stdout == "Verified simulator evidence SHA-256 " + digest + "\n",
                "Unbound evidence")
        data = json.loads(raw)
        require(json.dumps(data, sort_keys=True, separators=(",", ":")).encode() == raw,
                "Noncanonical projection")
        hashes = [digest_file(out / "private" / name) for name in ("summary.json", "tests.json")]
        require(hashes == data["raw_sha256"], "Unbound result projection")
        require(all(data[k] == v for k, v in args.items()) and data["sdk"] == sdk and data["xcode"] == xcode
                and data["clean"] is True and all(type(data[k]) is int and data[k] == 0
                for k in ("compiled", "xcodebuild")), "Simulator identity mismatch")
        state.stage = "raw_replay"
        reconcile(data, out / "private", suite, runtime)
        if cell == CELL and suite == "unit":
            from failure_evidence import inspect_exports
            state.export_review = inspect_exports(out / "private", replay_hashes=hashes)
            require(state.export_review is None, "Conflicting unit evidence")
        state.stage = "inventory"
        count = 105 if suite == "unit" else 11
        names = ("\n".join(sorted(data["results"])) + "\n").encode()
        expected = dict(result="Passed", totalTestCount=count, passedTests=count,
                        failedTests=0, skippedTests=0, expectedFailures=0, testFailures=[])
        require(len(data["results"]) == count and set(data["results"].values()) == {"Passed"}
                and hashlib.sha256(names).hexdigest() == INVENTORY[suite]
                and json.dumps(data["summary"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                "Incomplete native tests")
        state.stage = "measurement_validation"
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


def execute(state):
    os.umask(0o077)
    validate_host()
    sha = os.environ["GITHUB_SHA"]
    run_id = os.environ["GITHUB_RUN_ID"]
    job = os.environ["GITHUB_JOB"]
    require(re.fullmatch("[1-9][0-9]{0,23}", run_id) and job == "current-unit" and
            sys.argv[1:] == [CELL], "Invalid run identity")
    state.stage = "checkout"
    check_checkout(HERE.parents[1], sha)
    check_checkout(SOURCE, COMMIT, TREE)
    state.stage = "scratch"
    scratch = tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"])
    state.scratch = "unknown"
    try:
        folder = Path(scratch.name)
        with (folder / "checks.log").open("x") as log:
            projection = qualify(CELL, folder, log, state)
        state.stage = "scratch_cleanup"
    finally:
        state.scratch = "failed"
        scratch.cleanup()
        state.scratch = "passed"
    state.stage = "checkout_postcheck"
    check_checkout(HERE.parents[1], sha)
    check_checkout(SOURCE, COMMIT, TREE)
    state.stage = "publication_validation"
    require(state.simulator == state.scratch == "passed" and state.recovery == "not_attempted",
            "Incomplete cleanup")
    projection.update(run_id=run_id, job=job, harness=sha)
    summary = public_summary(projection)
    # The only allowed hosted cell. Bind every public field to a literal
    # or a checked service identifier. Only a locally computed digest varies.
    expected = dict(commit=COMMIT, tree=TREE, cell=CELL, model="iPhone-15", runtime=REQUIRED_SDK,
                    xcode=REQUIRED_XCODE, sdk=REQUIRED_SDK, passed=105, verified_measurements=21,
                    verified_peak_samples=4, run_id=run_id, job="current-unit", harness=sha)
    digest = summary.pop("evidence_sha256")
    require(re.fullmatch("[0-9a-f]{64}", digest) and re.fullmatch("[0-9a-f]{40}", sha) and
            json.dumps(summary, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "Unexpected public projection")
    return dict(expected, evidence_sha256=digest, result="verified",
                simulator_cleanup="passed", scratch_cleanup="passed", stages="complete")


def main():
    state = Status()
    try:
        summary = execute(state)
    except Exception:
        print("TimeTrace diagnostic", json.dumps(state.blocked(), sort_keys=True))
        return 1
    print("TimeTrace verified", json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
