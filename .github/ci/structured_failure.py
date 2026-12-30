# SPDX-License-Identifier: AGPL-3.0-only
"""Optional, failure-only first observations. Never an acceptance reader."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

import assertion_points as ap

TITLES = {ap.KEYCHAIN: "TimeTraceR9Keychain", ap.METRICS: "TimeTraceR9Metrics"}
UNAVAILABLE = ("missing", "unsupported_format", "malformed", "contradictory",
               "extraction_failed", "unobserved")
MANIFEST_LIMIT = 262144
RECORD_LIMIT = 512


def eligible(item):
    ids = item.identities
    return (item.command in ("exit_65", "nonzero") and item.bundle == "full_failure"
            and not item.points and not item.rejected_at and item.review is None
            and type(ids) is tuple and 1 <= len(ids) <= 2 and tuple(sorted(set(ids))) == ids
            and all(type(identity) is str and identity in TITLES for identity in ids)
            and type(item.counts) is tuple and all(type(n) is int for n in item.counts)
            and item.counts == (105, 105 - len(ids), len(ids), 0))


def allowed(identity, point):
    # The enclosing catch always follows a recorded failing checkedStep.
    return point != "warm_workload" and point in ap.vocabulary(identity)


def project(item):
    """Rebuild only the exact allowed union. Never serialize a record object."""
    records = item.attribution
    if not eligible(item) or type(records) is not tuple or len(records) != len(item.identities):
        raise ValueError
    output = {}
    for identity, row in zip(item.identities, records):
        if type(row) is not tuple or len(row) != 3 or any(type(x) is not str for x in row):
            raise ValueError
        owner, state, code = row
        if identity != owner:
            raise ValueError
        if state == "verified" and allowed(identity, code):
            output[ap.NAMES[identity]] = {"status": "verified", "point": code}
        elif state in UNAVAILABLE and not code:
            output[ap.NAMES[identity]] = {"status": state}
        else:
            raise ValueError
    return output


class Rejected(Exception):
    pass


def require(condition, reason="malformed"):
    if not condition:
        raise Rejected(reason)


def read_at(fd, name, limit, parse):
    # An exported path never selects a directory or a nested file. Check
    # before opening special files and again on the file descriptor.
    require(type(name) is str and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,239}", name))
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= limit)
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        require(os.path.samestat(info, before) and info.st_nlink == 1 and info.st_size == before.st_size)
        raw = stream.read(limit + 1)
        require(len(raw) == info.st_size)
    try:
        obj = parse(raw)
        json.dumps(obj, allow_nan=False)
        return obj
    except (ValueError, RecursionError, OverflowError):
        raise Rejected("malformed") from None


def aliases(identity):
    short = identity.split("/", 1)[1]
    return identity, identity + "()", short, short + "()"


SHARED = ("configurationName", "configurationId", "deviceName", "osBuildNumber")


def binding(summary, tree):
    dest = summary["devicesAndConfigurations"][0]
    values = {}
    for view in (summary, dest, tree):
        for obj in (view.get("testPlanConfigurations", []) + [view.get("testPlanConfiguration", {})]
                    + view.get("devices", []) + [view.get("device", {})]):
            for field in SHARED:
                if field in obj:
                    value = obj[field]
                    require(type(value) is str and 0 < len(value) <= 256)
                    require(values.setdefault(field, value) == value, "contradictory")
    return values


def validate_owner(data, identity, device, values, gate):
    # The title, payload, export owner and every supplied alias must agree.
    method = identity.split("/")[-1]
    for field in ("testIdentifier", "nodeIdentifier", "testIdentifierString"):
        require(field not in data or data[field] in aliases(identity), "contradictory")
    try:
        gate.verify_method_urls(data, identity)
    except (TypeError, ValueError):
        raise Rejected("contradictory") from None
    require(data.get("targetName", "TimeTraceTests") == "TimeTraceTests"
            and data.get("testName", method) in (method, method + "()")
            and data.get("result", "Failed") == "Failed", "contradictory")
    if "deviceId" in data:
        value = data["deviceId"]
        require(type(value) is str and value.lower() == device["deviceId"].lower(), "contradictory")
    require(data.get("platform", "iOS Simulator") == "iOS Simulator"
            and data.get("modelName", "iPhone 15") == "iPhone 15"
            and data.get("osVersion", "26.5") in ("26.5", "26.5.0"), "contradictory")
    require(not ({"device", "devices", "testPlanConfiguration", "testPlanConfigurations"}
                 & data.keys()), "unsupported_format")
    for field in SHARED:
        if field in data:
            value = data[field]
            require(type(value) is str and 0 < len(value) <= 256 and value == value.strip())
            require(values.setdefault(field, value) == value, "contradictory")
    if "repetitionNumber" in data:
        number = data["repetitionNumber"]
        require(type(number) is int and number == 1, "unsupported_format")
    require(data.get("arguments", []) == [], "unsupported_format")
    # Ordinary case attachments need not be associated with an XCTIssue.
    require(type(data.get("isAssociatedWithFailure", False)) is bool)


def first_is_possible(identity, code, observed):
    # The recorder runs inside the operation before its enclosing assertion.
    # Use only reviewed ordering constraints, never serialization order. The
    # repeated warm measurements do not establish an order between iterations.
    def step(tag):
        for op, outcomes in ap.OPERATIONS[identity]:
            if tag in {op + "_" + v for v in outcomes}:
                return op
        return tag

    if identity == ap.KEYCHAIN:
        stages = ("read_key read_marker insert_marker insert_key replace_marker empty_key empty_marker "
                  "initial_load key_present key_length initial_marker duplicate_accepted duplicate "
                  "key_changed authenticated_save authenticated_reopen dispose").split()
    else:
        stages = ("warm_open warm_seed warm_zone iteration warm_workload warm_reload warm_marker "
                  "insert_key attributes attribute_shape service account accessible sync sync_type read_key "
                  "readback update reread wrong_class_fixture wrong_class_accepted wrong_class_error delete").split()

    def rank(tag):
        point = step(tag)
        if point in ("warm_read", "warm_records", "warm_order", "warm_write"):
            point = "iteration"
        return stages.index(point) if point in stages else len(stages)

    return all(rank(code) <= rank(tag) for tag in observed)


def marker_veto(identity, code, summary, tree, failed_identity):
    """A recognized direct conflict can veto, never supply, a point.

    An unrecognized wrapper, missing message or partial cascade cannot
    establish the location of a failure. No new message grammar here.
    """
    def tags(text, detail=False):
        try:
            return ap.marker(text, identity, detail=detail)
        except ValueError:
            # A known marker belonging exclusively to the other method is
            # contrary evidence. Unsupported prose establishes nothing.
            other = ap.METRICS if identity == ap.KEYCHAIN else ap.KEYCHAIN
            try:
                foreign = ap.marker(text, other, detail=detail)
            except ValueError:
                return set()
            require(not foreign, "contradictory")
            return set()

    issues, leaves = set(), set()
    for issue in summary["testFailures"]:
        if failed_identity(issue) == identity:
            issues.update(tags(issue.get("failureText")))
    for suite in tree["testNodes"][0]["children"][0]["children"]:
        for case in suite["children"]:
            if "TimeTraceTests/" + suite["name"] + "/" + case["name"][:-2] == identity:
                for child in case.get("children", []):
                    detail = tags(child.get("name"), True) | tags(child.get("failureText"), True)
                    require(len(detail) <= 1, "contradictory")
                    leaves.update(detail)
    require(not issues or not leaves or issues == leaves, "contradictory")
    observed = issues | leaves
    require(not observed or (code in observed and ap.compatible(identity, observed)), "contradictory")
    require(first_is_possible(identity, code, observed), "contradictory")
    for op, statuses in ap.OPERATIONS[identity]:
        require(sum(op + "_" + status in observed for status in statuses) <= 1, "contradictory")


def inspect_one(identity, rows, names, fd, gate, summary, tree, failed_identity):
    title = TITLES[identity]
    matches = []
    unknown = False
    owners = 0
    for row in rows:
        same = row.get("testIdentifier") in aliases(identity)
        owners += int(same)
        if type(row.get("attachments")) is not list:
            require(not same, "unsupported_format")
            continue
        for detail in row["attachments"]:
            if type(detail) is not dict:
                require(not same, "unsupported_format")
                continue
            label = detail.get("suggestedHumanReadableName")
            if type(label) is str and label in (title, title + ".json"):
                require("testIdentifier" in row, "unsupported_format")
                require(same, "contradictory")
                matches.append((row, detail))
            elif same:
                if type(label) is not str or label.startswith(title):
                    unknown = True
                elif label.startswith("TimeTraceR9"):
                    raise Rejected("contradictory")
    require(owners <= 1 and len(matches) <= 1, "contradictory")
    require(not unknown, "unsupported_format")
    require(matches, "missing")
    row, detail = matches[0]
    dest = summary["devicesAndConfigurations"][0]
    values = binding(summary, tree)
    for obj in (row, detail):
        validate_owner(obj, identity, dest["device"], values, gate)
    name = detail.get("exportedFileName")
    require(type(name) is str and name.casefold() != "manifest.json")
    require(names[name.casefold()] == 1, "contradictory")
    body = read_at(fd, name, RECORD_LIMIT, gate.parse_evidence)
    require(type(body) is dict, "unsupported_format")
    require(set(body) == {"version", "method", "point"} and type(body["version"]) is int
            and type(body["method"]) is str and type(body["point"]) is str)
    require(body["version"] == 1, "unsupported_format")
    require(body["method"] == identity, "contradictory")
    point = body["point"]
    require(point != "unobserved", "unobserved")
    require(allowed(identity, point), "contradictory")
    marker_veto(identity, point, summary, tree, failed_identity)
    return (identity, "verified", point), values


def read_records(fd, ids, gate, summary, tree, failed_identity):
    rows = read_at(fd, "manifest.json", MANIFEST_LIMIT, gate.parse_evidence)
    require(type(rows) is list, "unsupported_format")
    require(len(rows) <= 128)
    names = Counter()
    count = 0
    for row in rows:
        require(type(row) is dict, "unsupported_format")
        assigned = any(row.get("testIdentifier") in aliases(key) for key in TITLES)
        if type(row.get("attachments")) is not list:
            require(assigned, "unsupported_format")
            continue
        count += len(row["attachments"])
        require(count <= 256)
        for detail in row["attachments"]:
            if type(detail) is not dict:
                require(assigned, "unsupported_format")
                continue
            name = detail.get("exportedFileName")
            if type(name) is str:
                names[name.casefold()] += 1
    result = []
    shared = {}
    conflict = False
    for identity in ids:
        try:
            record, values = inspect_one(identity, rows, names, fd, gate, summary, tree, failed_identity)
            result.append(record)
            for key, value in values.items():
                if shared.setdefault(key, value) != value:
                    conflict = True
        except Rejected as error:
            result.append((identity, error.args[0], ""))
        except FileNotFoundError:
            result.append((identity, "missing", ""))
        except Exception:
            result.append((identity, "extraction_failed", ""))
    # Two otherwise valid but incompatible destinations with no independent
    # tie-breaker cannot be attributed. A bad individual file is local.
    if conflict:
        return tuple((identity, "contradictory", "") for identity in ids)
    return tuple(result)


def extract(item, bundle, deadline, gate, summary, tree, failed_identity):
    """One export from the reconciled failure bundle. Share its 20 s budget."""
    if not eligible(item):
        return ()

    def unavailable(reason):
        return tuple((name, reason, "") for name in item.identities)

    try:
        with tempfile.TemporaryDirectory(dir=bundle.parent) as private:
            folder = Path(private) / "export"
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise TimeoutError
            subprocess.run(["xcrun", "xcresulttool", "export", "attachments", "--path",
                            str(bundle), "--output-path", str(folder)], check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=budget)
            if time.monotonic() >= deadline:
                raise TimeoutError
            fd = os.open(folder, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
            try:
                records = read_records(fd, item.identities, gate, summary, tree, failed_identity)
            finally:
                os.close(fd)
        if time.monotonic() >= deadline:
            raise TimeoutError
        return records
    except FileNotFoundError as error:
        return unavailable("missing" if error.filename == "manifest.json" else "extraction_failed")
    except Rejected as error:
        return unavailable(error.args[0])
    except Exception:
        return unavailable("extraction_failed")
