# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only, failure-only diagnostics. No pass decision. Optional private export only after reconciliation."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import time
import uuid
from functools import lru_cache
from typing import NamedTuple

import tree_diagnostics as td

ROOT = Path(__file__).resolve().parents[2]
TARGET = "TimeTraceTests"
INVENTORY = "445fe5cf0b604345a29790b7bff471e89cc192b21a4a06d23f86928baa31d08a"
COMMANDS = {"exit_65", "nonzero", "signal", "command_timeout", "invocation_error", "no_budget", "unknown"}
BUNDLES = {"missing", "incomplete", "invalid", "read_timeout", "too_large", "unreadable",
           "partial_failure", "full_failure", "no_cases", "not_inspected"}
REPORTS = {"assertion", "host_launch", "process_crash", "timeout", "multiple", "unknown"}
REJECTIONS = {"result", "configuration", "destination", "counts", "issues", "inspection", "contract"}
TREE_CODES = {"tree_" + field for field in td.FIELDS}
REJECTIONS |= TREE_CODES
FIELDS = ("totalTestCount", "passedTests", "failedTests", "skippedTests", "expectedFailures")
LIMIT = 1024 * 1024
MAX_NAMES = 3


class Failure(NamedTuple):
    command: str
    bundle: str
    reported: str = "unknown"
    counts: tuple = ()
    identities: tuple = ()
    rejected_at: str = ""
    review: object = None
    points: tuple = ()
    attribution: tuple = ()


class TooLarge(Exception):
    pass


def check(ok):
    if not ok:
        raise ValueError("Unverified failure evidence")


@lru_cache(maxsize=1)
def contract():
    spec = importlib.util.spec_from_file_location("failure_gate", ROOT / "scripts/ci_gate.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    tests = frozenset(gate.expected_tests(ROOT / "Tests"))
    check(len(tests) == 105 and hashlib.sha256(("\n".join(sorted(tests)) + "\n").encode()).hexdigest() == INVENTORY)
    return gate, tests


def public(item):
    """Reconstruct from fixed tokens, bounded integers and hash-pinned public names."""
    check(type(item) is Failure)
    for value, choices in ((item.command, COMMANDS), (item.bundle, BUNDLES), (item.reported, REPORTS)):
        check(type(value) is str and value in choices)
    check(type(item.counts) is tuple and type(item.identities) is tuple)
    if item.command not in {"exit_65", "nonzero"}:
        check(item.bundle in {"not_inspected", "unreadable", "invalid"})
    result = dict(command=item.command, bundle=item.bundle, reported=item.reported)
    check(type(item.rejected_at) is str)
    if item.review is not None or item.rejected_at in TREE_CODES:
        detail = td.projection(item.review)
        check(detail["issue_keys"] != "none" and item.rejected_at == "tree_" + detail["checks"][0][0])
    if item.rejected_at:
        check(item.command in {"exit_65", "nonzero"} and item.bundle == "invalid" and item.rejected_at in REJECTIONS)
        result["rejected_at"] = item.rejected_at
    if item.bundle not in ("full_failure", "partial_failure", "no_cases"):
        check(not item.counts and not item.identities and item.reported == "unknown")
        return result
    check(item.command in {"exit_65", "nonzero"})
    if item.bundle == "no_cases":
        check(not item.counts and not item.identities and item.reported in {"host_launch", "process_crash", "timeout"})
        return result
    check(len(item.counts) == 4 and all(type(n) is int and 0 <= n <= 105 for n in item.counts))
    total, passed, failed, skipped = item.counts
    check(failed > 0 and total == passed + failed + skipped and (total == 105) == (item.bundle == "full_failure"))
    check(len(item.identities) == min(MAX_NAMES, failed) and tuple(sorted(set(item.identities))) == item.identities)
    check(all(type(case) is str and case in contract()[1] for case in item.identities))
    result.update(observed=total, passed=passed, failed=failed, skipped=skipped, failed_cases=list(item.identities))
    if item.attribution:
        try:
            import structured_failure as sf
            result["attribution"] = sf.project(item)
        except Exception:
            pass  # Unpublishable detail cannot change the primary outcome.
    elif item.points:
        try:
            import assertion_points as ap
            result["points"] = ap.projection(item.points, item.identities, item.counts, item.bundle)
        except Exception:
            pass  # An optional annotation can never replace the primary result.
    return result


def read_view(bundle, name, deadline, *, with_bytes=False):
    """At most one MiB per view. Both calls share a wall clock deadline."""
    check(name in ("summary", "tests"))
    args = ["xcrun", "xcresulttool", "get", "test-results", name, "--path", str(bundle)]
    if time.monotonic() >= deadline:
        raise TimeoutError
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        data = bytearray()
        with selectors.DefaultSelector() as ready:
            ready.register(child.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not ready.select(remaining):
                    raise TimeoutError
                chunk = os.read(child.stdout.fileno(), min(65536, LIMIT + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > LIMIT:
                    raise TooLarge
        if child.wait(timeout=max(0, deadline - time.monotonic())) or not data:
            return None
        obj = contract()[0].parse_evidence(bytes(data))
        json.dumps(obj, allow_nan=False)
        check(type(obj) is dict)
        return (obj, bytes(data)) if with_bytes else obj
    finally:
        child.stdout.close()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=1)


def one(items):
    check(type(items) is list and len(items) == 1 and type(items[0]) is dict)
    return items[0]


def destination(device, created):
    check(type(device) is dict and device["platform"] == "iOS Simulator")
    check(device["deviceId"].lower() == created and device["osVersion"] in ("26.5", "26.5.0"))
    check(device.get("modelName", "iPhone 15") == "iPhone 15")
    if "osBuildNumber" in device:
        check(type(device["osBuildNumber"]) is str and device["osBuildNumber"].strip())


def reported_kind(issue):
    # These are reported issue markers only, never an inferred root cause.
    text = issue.get("failureText", "")
    check(type(text) is str)
    patterns = (
        ("assertion", r"XCT(?:Assert[A-Za-z]*|Fail|Unwrap) failed(?:\b|:)"),
        ("host_launch", r"(?:Failed to launch (?:the )?test host|Test host failed to launch)\b"),
        ("process_crash", r"(?:Test (?:runner|process|host) crashed\b|Crash: (?:TimeTrace|TimeTraceTests)\b)"),
        ("timeout", r"(?:Test (?:case|execution|runner) timed out\b|Asynchronous wait failed: Exceeded timeout\b)"),
    )
    for category, pattern in patterns:
        if re.match(pattern, text):
            return category
    return "unknown"


def failed_identity(issue, expected):
    check(issue.get("targetName") == TARGET)
    name = issue["testIdentifierString"]
    check(type(name) is str)
    parts = name.removesuffix("()").split("/")
    if len(parts) == 2:
        parts.insert(0, TARGET)
    identity = "/".join(parts)
    check(len(parts) == 3 and identity in expected)
    method = parts[2] + "()"
    check(issue.get("testName", method) in (method, parts[2], parts[1] + "." + method, parts[1] + "/" + method))
    contract()[0].verify_method_urls(issue, identity)
    return identity


def check_configuration(summary, dest, tree):
    configs = []
    for view in (summary, dest, tree):
        if "testPlanConfigurations" in view:
            configs.append(one(view["testPlanConfigurations"]))
        if "testPlanConfiguration" in view:
            configs.append(view["testPlanConfiguration"])
    ids, names = set(), set()
    for config in configs:
        check(type(config) is dict and "configurationId" in config and "configurationName" in config)
        for key, values in (("configurationId", ids), ("configurationName", names)):
            value = config[key]
            check(type(value) is str and 0 < len(value) <= 256 and value == value.strip())
            values.add(value)
    check(len(ids) <= 1 and len(names) <= 1)


def observed_cases(root, gate, expected):
    """Require plan, target, suite, leaf and URL agreement even for a subset."""
    def children(node, kind):
        check(type(node) is dict and node["nodeType"] == kind)
        rows = node["children"]
        check(type(rows) is list and 0 < len(rows) <= 105)
        check(node["result"] in ("Passed", "Failed", "Skipped"))
        check((node["result"] == "Failed") == any(row["result"] == "Failed" for row in rows))
        check((node["result"] == "Skipped") == all(row["result"] == "Skipped" for row in rows))
        return rows

    gate.verify_plan(root, "TimeTrace")
    check(root["result"] == "Failed")
    bundle = one(children(root, "Test Plan"))
    check(bundle["name"] in (TARGET, TARGET + ".xctest") and bundle.get("nodeIdentifier", TARGET) == TARGET)
    gate.verify_unit_url(bundle, TARGET)
    suites, cases = set(), {}
    for suite in children(bundle, "Unit test bundle"):
        name = suite["name"]
        check(name in ("LogTests", "ExportTests") and name not in suites)
        suites.add(name)
        prefix = TARGET + "/" + name
        check(suite.get("nodeIdentifier", name) in (name, prefix))
        gate.verify_unit_url(suite, prefix)
        for case in children(suite, "Test Suite"):
            check(case["nodeType"] == "Test Case" and case["result"] in ("Passed", "Failed", "Skipped"))
            identity = prefix + "/" + case["name"].removesuffix("()")
            check(identity in expected and identity not in cases and case["name"].endswith("()"))
            check(case["nodeIdentifier"].removesuffix("()") in (identity, identity.split("/", 1)[1]))
            gate.verify_method_urls(case, identity, primary=True)
            details = case.get("children", [])
            check(type(details) is list and len(details) <= 32)
            for detail in details:
                check(case["result"] == "Failed" and detail["nodeType"] == "Failure Message")
                check(detail.get("children", []) == [] and detail.get("result", "Failed") == "Failed")
                check(detail.get("targetName", TARGET) == TARGET)
                for key in ("nodeIdentifier", "testIdentifierString"):
                    if key in detail:
                        check(detail[key].removesuffix("()") in (identity, identity.split("/", 1)[1]))
                gate.verify_method_urls(detail, identity)
                check(detail.get("testName", case["name"]) == case["name"])
            cases[identity] = case["result"]
    return cases


def reconcile(command, summary, tree, created, *, legacy_points=True):
    gate, expected = contract()
    phase = "result"
    try:
        check(summary["result"] == "Failed" and tree.get("result", "Failed") == "Failed")
        dest = one(summary["devicesAndConfigurations"])
        phase = "configuration"
        check_configuration(summary, dest, tree)
        phase = "destination"
        device = dest["device"]
        destination(device, created)
        if "devices" in tree:
            other = one(tree["devices"])
            destination(other, created)
            if "osBuildNumber" in other and "osBuildNumber" in device:
                check(other["osBuildNumber"] == device["osBuildNumber"])
        phase = "counts"
        counts = tuple(summary[k] for k in FIELDS)
        check(all(type(n) is int and 0 <= n <= 105 for n in counts))
        total, passed, failed, skipped, expected_failures = counts
        check(expected_failures == 0 and total == passed + failed + skipped)
        phase = "issues"
        issues = summary["testFailures"]
        check(type(issues) is list and 0 < len(issues) <= 420)
        check(all(type(row) is dict and row.get("targetName") == TARGET for row in issues))
        for key in FIELDS + ("result",):
            if key in dest:
                check(json.dumps(dest[key], sort_keys=True) == json.dumps(summary[key], sort_keys=True))
        if "testFailures" in dest:
            check(td.same_issues(dest["testFailures"], issues, expected))
        markers = {reported_kind(issue) for issue in issues}
        marker = next(iter(markers)) if len(markers) == 1 else "multiple"
        if not total:
            check(not any(td.target_conflicts(summary, dest, tree)))
            check(tree["testNodes"] == [] and marker in ("host_launch", "process_crash", "timeout"))
            check(all(issue.get(k) in (None, "") for issue in issues for k in ("testIdentifierString", "testName", "testIdentifierURL", "nodeIdentifier", "nodeIdentifierURL")))
            check(all(issue.get("result", "Failed") == "Failed" and issue.get("children", []) == []
                      for issue in issues))
            for key in FIELDS + ("testFailures",):
                if key in tree:
                    check(json.dumps(tree[key], sort_keys=True) == json.dumps(summary[key], sort_keys=True))
            return Failure(command, "no_cases", marker)
        check(failed > 0)
        phase = "inspection"
        findings = td.examine(tree, expected, counts[:4], issues, outcome="Failed",
                              summary=summary, destination=dest)
        if findings.findings:
            return Failure(command, "invalid", rejected_at="tree_" + findings.findings[0][0], review=findings)
        # Independent backstop. The original attribution contract still has
        # to succeed even when the structural observations found no problem.
        phase = "contract"
        rows = observed_cases(one(tree["testNodes"]), gate, expected)
        bad = {k for k, v in rows.items() if v == "Failed"}
        check(len(rows) == total and len(bad) == failed and sum(v == "Skipped" for v in rows.values()) == skipped)
        check(bad == {failed_identity(issue, expected) for issue in issues})
        points = ()
        if legacy_points and total == 105 and skipped == 0 and command in {"exit_65", "nonzero"}:
            try:
                import assertion_points as ap
                if bad <= ap.NAMES.keys():
                    points = ap.collect(((failed_identity(row, expected), row) for row in issues),
                                        one(tree["testNodes"]), bad)
            except Exception:
                pass  # Omit ambiguous or unavailable details, retaining attribution.
        return Failure(command, "full_failure" if total == 105 else "partial_failure",
                       marker, counts[:4], tuple(sorted(bad)[:MAX_NAMES]), points=points)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return Failure(command, "invalid", rejected_at=phase)


def small_bytes(path, limit):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit)
    with path.open("rb") as stream:
        val = stream.read(limit + 1)
    check(len(val) == info.st_size)
    return val


def small_file(path, limit):
    return small_bytes(path, limit).decode("ascii")


def inspect_exports(directory, *, replay_hashes=None):
    """Check exported views after rejection or add a stricter veto at replay.

    No command failure is inferred. Replay binds these bytes to both pinned
    readers. An observation can only block, never supply a pass.
    """
    check(directory.is_dir() and not directory.is_symlink() and not directory.parent.is_symlink())
    check(not os.path.lexists(directory / "test-command"))
    created = small_file(directory / "created", 36).lower()
    check(created == str(uuid.UUID(created)))
    gate, expected = contract()
    raw = [small_bytes(directory / key, LIMIT) for key in ("summary.json", "tests.json")]
    if replay_hashes is not None:
        check([hashlib.sha256(part).hexdigest() for part in raw] == replay_hashes)
    summary, tree = map(gate.parse_evidence, raw)
    for view in (summary, tree):
        check(type(view) is dict)
        json.dumps(view, allow_nan=False)
    gate.verify_summary(summary, len(expected))
    dest = one(summary["devicesAndConfigurations"])
    check_configuration(summary, dest, tree)
    device = dest["device"]
    destination(device, created)
    if "devices" in tree:
        other = one(tree["devices"])
        destination(other, created)
        if "osBuildNumber" in other and "osBuildNumber" in device:
            check(other["osBuildNumber"] == device["osBuildNumber"])
    try:
        if replay_hashes is None:
            gate.verify_unit_run(summary, tree, expected)
        else:
            gate.verify_results(tree, expected)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        # On the rejection path, reproduce the gate before projecting reasons.
        if replay_hashes is not None:
            raise
    else:
        if replay_hashes is None:
            return None
    review = td.examine(tree, expected, (105, 105, 0, 0), [], outcome="Passed",
                              summary=summary, destination=dest)
    return review if review.findings else None


def inspect_failure(directory, *, cleanup_recorded):
    command = "unknown"
    try:
        check(directory.is_dir() and not directory.is_symlink() and not directory.parent.is_symlink())
        value = small_file(directory / "test-command", 32)
        check(value in COMMANDS)
        command = value
        # A timeout or signal can leave a live writer. An incomplete journal
        # cannot establish that the child reached its disposal sequence.
        if cleanup_recorded is not True or command not in {"exit_65", "nonzero"}:
            return Failure(command, "not_inspected")
        created = small_file(directory / "created", 36).lower()
        check(created == str(uuid.UUID(created)))
        bundle = directory / "run.xcresult"
        try:
            info = bundle.lstat()
        except FileNotFoundError:
            return Failure(command, "missing")
        check(stat.S_ISDIR(info.st_mode))
        try:
            info = (bundle / "Info.plist").lstat()
        except FileNotFoundError:
            return Failure(command, "incomplete")
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= LIMIT)
        deadline = time.monotonic() + 20
        summary = read_view(bundle, "summary", deadline)
        if summary is None:
            return Failure(command, "unreadable")
        tree = read_view(bundle, "tests", deadline)
        if tree is None:
            return Failure(command, "incomplete")
        primary = reconcile(command, summary, tree, created, legacy_points=False)
        try:
            import structured_failure as sf
            gate, expected = contract()
            records = sf.extract(primary, bundle, deadline, gate, summary, tree,
                                 lambda row: failed_identity(row, expected))
            return primary._replace(attribution=records)
        except Exception:
            return primary
    except TooLarge:
        return Failure(command, "too_large")
    except (TimeoutError, subprocess.TimeoutExpired):
        return Failure(command, "read_timeout")
    except OSError:
        return Failure(command, "unreadable")
    except Exception:
        return Failure(command, "invalid")
