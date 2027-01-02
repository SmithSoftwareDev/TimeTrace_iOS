# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded transport diagnostics, downstream of the frozen two-case result reader."""
from collections import Counter
import json
import math
import os
import re
import stat

import r10_evidence as base
from r10_evidence import PAIR, TITLES, CONTROL, Reading, ap, fe, sf, require

# Only these two spellings can authorize an export. A decorated display name
# can never identify a point. Inspect the referenced bytes for contradictions.
EXACT = {"bare", "json"}
DECORATED = {"double_json", "extension", "suffix_json", "suffix", "family"}
ABSENT = {"no_export", "no_manifest", "no_row"}
UNCERTAIN = {"bad_manifest", "unassigned", "bad_row", "bad_detail", "bad_title",
             "leading_text", "unknown_title", "unknown_field", "nested", "timestamp",
             "history_variant", "history_gap", "repetition", "arguments", "unreadable"}
CONFLICT = {"owner", "duplicate", "alias", "cross_binding", "binding", "primary_binding"}
GLOBAL = {"bad_manifest", "unassigned", "no_export", "no_manifest", "cross_binding", "unreadable", "owner", "primary_binding"}
ISSUES = {"malformed", "unobserved", "version_unsupported", "contradictory", "stale"}
CONTEXT = {"exact"} | base.OPTIONAL
METHOD_FIELDS = frozenset("""
testIdentifier testIdentifierString testIdentifierURL nodeIdentifier nodeIdentifierURL
testName result targetName platform modelName osVersion deviceId configurationName
configurationId deviceName osBuildNumber repetitionNumber arguments isAssociatedWithFailure
""".split())
DETAIL_FIELDS = METHOD_FIELDS | {"suggestedHumanReadableName", "exportedFileName",
                                  "timestamp", "uniformTypeIdentifier"}
HISTORY = ("TimeTraceHistoryMilliseconds", "TimeTraceHistoryPeakRSSBytes")


def snapshot(fd, name, limit, window=None):
    """Read one named, regular, single-link file. Bind time and bytes to the same open file."""
    sf.require(type(name) is str and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,239}", name))

    def fingerprint(info):
        sf.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit)
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    before = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        raise sf.Rejected("contradictory") from None
    with os.fdopen(handle, "rb") as stream:
        opened = fingerprint(os.fstat(handle))
        sf.require(opened == before, "contradictory")
        if window is not None:
            sf.require(window[0] <= opened[3] <= window[1], "stale")
        raw = stream.read(limit + 1)
        sf.require(len(raw) == opened[2] and fingerprint(os.fstat(handle)) == opened, "contradictory")
        try:
            after = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
        except FileNotFoundError:
            raise sf.Rejected("contradictory") from None
        sf.require(after == opened, "contradictory")
        return raw


def record(fd, name, identity, role, window=None):
    # The only sources of identity are the bound manifest row or the fixed
    # simulator path AND the exact canonical bytes. No extension inference.
    try:
        raw = snapshot(fd, name, sf.RECORD_LIMIT, window)
        obj = fe.contract()[0].parse_evidence(raw)
        sf.require(type(obj) is dict and set(obj) == {"method", "point", "version"})
        sf.require(type(obj["version"]) is int and type(obj["point"]) is str)
        sf.require(obj["method"] == identity, "contradictory")
        sf.require(obj["version"] == 1, "version_unsupported")
        point = obj["point"]
        expected = dict(version=1, method=identity, point=point)
        sf.require(raw == json.dumps(expected, separators=(",", ":")).encode("ascii"))
        if role == 0:
            sf.require(point == CONTROL[identity], "contradictory")
        else:
            sf.require(point != "unobserved", "unobserved")
            sf.require(sf.allowed(identity, point), "contradictory")
        return Reading("verified", point)
    except FileNotFoundError:
        # A referenced but absent file is a broken export, not an absent channel.
        return Reading("missing" if window is not None else "malformed")
    except sf.Rejected as exc:
        return Reading(exc.args[0])
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return Reading("malformed")


def mirrors(fd, window):
    if fd is None:
        return base.uniform("extraction_failed")
    if (type(window) is not tuple or len(window) != 2 or any(type(n) is not int for n in window)
            or not 0 < window[0] <= window[1]):
        return base.uniform("stale")
    return {i: tuple(record(fd, t + ".r10", i, k, window) for k, t in enumerate(TITLES[i])) for i in PAIR}


def classification(label, owner):
    """Return inspection bucket, display shape. Only exact display shapes confer title authority."""
    if type(label) is not str or not 0 < len(label) <= 256 or not label.isprintable() or label != label.strip():
        return None, "bad_title"
    if any(token in label for token in ("/", "\\", "%")):
        return None, "bad_title"
    # Embedded and repeated labels are ambiguity signals only.
    if label.casefold().count("timetracer") > 1:
        return None, "duplicate"
    for role, title in enumerate(TITLES[owner]):
        if label == title:
            return role, "bare"
        if label == title + ".json":
            return role, "json"
        if label.startswith(title):
            decoration = label[len(title):]
            if decoration == ".json.json":
                return role, "double_json"
            if decoration.startswith("."):
                return role, "extension"
            return role, "suffix_json" if decoration.endswith(".json") else "suffix"
    if label.startswith(("TimeTraceR10", "TimeTraceR9")):
        # Reserved series only. Canonical bytes and owner still required,
        # including their agreement with the independently read mirror.
        return (0 if label.startswith("TimeTraceR10") else 1), "family"
    if "timetracer" in label.casefold():
        return None, "leading_text"
    for history in HISTORY:
        if owner == ap.METRICS and label in (history, history + ".json"):
            return None, history
    if label.startswith(HISTORY):
        return None, "history_variant"
    return None, "unknown_title"


def suppressed(reason):
    status = ("extraction_failed" if reason == "no_export" else
              "missing" if reason in ABSENT else "blocked")
    return reason, ["none"] * 2, (Reading(status),) * 2


def all_methods(reason):
    return {i: suppressed(reason) for i in PAIR}


def context(obj, owner, failed, device, values, detail):
    try:
        status = base.metadata(obj, owner, failed, device, values)
    except sf.Rejected:
        return "binding"
    if status == "nested_metadata":
        return "nested"
    if set(obj) - (DETAIL_FIELDS if detail else METHOD_FIELDS | {"attachments"}):
        return "unknown_field"
    if "timestamp" in obj:
        stamp = obj["timestamp"]
        if type(stamp) not in (float, int) or not 0 <= stamp < 1e20 or not math.isfinite(stamp):
            return "timestamp"
    if status == "repetition_other":
        return "repetition"
    if status == "arguments_other":
        return "arguments"
    if status == "verified":
        return "exact"
    return status if status in base.OPTIONAL else "unknown_field"


def inspect_manifest(rows, fd, bad, device, binding):
    if type(rows) is not list or len(rows) > 128:
        return all_methods("bad_manifest")
    names = Counter()
    owners = Counter()
    slots = {i: [None, None] for i in PAIR}
    faults = {i: set() for i in PAIR}
    values = {i: dict(binding) for i in PAIR}
    histories = {}
    total = 0
    for row in rows:
        if type(row) is not dict:
            return all_methods("bad_manifest")
        owner = next((i for i in PAIR if row.get("testIdentifier") in sf.aliases(i)), None)
        if not owner:
            return all_methods("unassigned")
        owners[owner] += 1
        errors = faults[owner]
        if owners[owner] > 1:
            errors.add("duplicate")
        details = row.get("attachments")
        if type(details) is not list:
            errors.add("bad_row")
            details = []
        total += len(details)
        if total > 256:
            return all_methods("bad_manifest")
        other, = PAIR - {owner}
        for obj in [row, *details]:
            if type(obj) is not dict:
                errors.add("bad_detail")
                continue
            # Bind aliases and shared fields even if another check fails.
            for field in (*sf.SHARED, "repetitionNumber"):
                if field in obj and obj[field] is not None:
                    value = obj[field]
                    if field == "repetitionNumber":
                        if type(value) is not int or value not in (0, 1):
                            errors.add("repetition")
                            continue
                    elif type(value) is not str or not value or len(value) > 256 or value != value.strip():
                        errors.add("binding")
                        continue
                    if values[owner].setdefault(field, value) != value:
                        errors.add("binding")
            for field in ("testIdentifier", "testIdentifierString", "nodeIdentifier", "testIdentifierURL",
                          "nodeIdentifierURL", "testName"):
                value = obj.get(field)
                method = other.split("/")[-1]
                if value in (*sf.aliases(other), method, method + "()", "LogTests." + method + "()",
                             "test://com.apple.xcode/TimeTrace/" + other,
                             "test://com.apple.xcode/TimeTrace/" + other + "()"):
                    errors.add("owner")
                    faults[other].add("owner")
            errors.add(context(obj, owner, owner in bad, device, values[owner], obj is not row))
            if obj is row:
                continue
            name = obj.get("exportedFileName")
            if type(name) is str:
                names[name.casefold()] += 1
            label = obj.get("suggestedHumanReadableName")
            if type(label) is str and any(t.casefold() in label.casefold() for t in TITLES[other]):
                errors.add("owner")
                faults[other].add("owner")
            role, shape = classification(label, owner)
            if role is None:
                if shape in HISTORY:
                    if shape in histories:
                        errors.add("duplicate")
                    histories[shape] = name
                else:
                    errors.add(shape)
                continue
            if obj.get("uniformTypeIdentifier", "public.json") != "public.json":
                errors.add("binding")
            if slots[owner][role] is not None:
                errors.add("duplicate")
            slots[owner][role] = shape, name

    # A report cannot fill or conceal an expected diagnostic role. Never
    # read measurement bodies in the focused job, even to resolve ambiguity.
    if histories:
        errors = faults[ap.METRICS]
        control, real = slots[ap.METRICS]
        if control is None or (ap.METRICS in bad and real is None):
            errors.add("history_gap")
        for name in histories.values():
            if (type(name) is not str or name.casefold() == "manifest.json"
                    or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,239}", name)):
                errors.add("bad_detail")
            elif names[name.casefold()] != 1:
                errors.add("alias")

    if any("owner" in issues for issues in faults.values()):
        return all_methods("owner")
    left, right = values.values()
    if any(left[f] != right[f] for f in left.keys() & right.keys()):
        return all_methods("cross_binding")

    def inspect(identity):
        if not owners[identity]:
            return suppressed("no_row")
        errors = faults[identity]
        for item in slots[identity]:
            if item:
                _, name = item
                if type(name) is not str or name.casefold() == "manifest.json":
                    errors.add("bad_detail")
                elif names[name.casefold()] != 1:
                    errors.add("alias")
        blocks = errors - CONTEXT
        if blocks:
            return suppressed(min(blocks & CONFLICT or blocks))
        # Optional fields without a strict exporter binding can never
        # authorize an export. Retain only a bounded profile of the gap.
        meta = min(errors - {"exact"} or {"exact"})
        displays, results = [], []
        for role, item in enumerate(slots[identity]):
            if item is None:
                displays.append("none")
                results.append(Reading("missing"))
                continue
            display, name = item
            displays.append(display)
            got = record(fd, name, identity, role)
            if got.status == "verified" and (display not in EXACT or meta != "exact"):
                got = Reading("content", got.point)
            results.append(got)
        return meta, displays, tuple(results)
    return {i: inspect(i) for i in PAIR}


def exports(fd, bad, device, binding):
    if fd is None:
        return all_methods("no_export")
    try:
        raw = snapshot(fd, "manifest.json", sf.MANIFEST_LIMIT)
        return inspect_manifest(fe.contract()[0].parse_evidence(raw), fd, bad, device, binding)
    except FileNotFoundError:
        return all_methods("no_manifest")
    except (sf.Rejected, TypeError, ValueError, OSError, OverflowError, RecursionError):
        return all_methods("bad_manifest")


def verdict(item):
    """Recompute the strongest permissible attribution using only finite fields."""
    meta = item["binding"]
    exp, mirror = item["export"], item["mirror"]
    failed = item["outcome"] == "failed"
    comparisons = item["comparison"]
    if (meta in CONFLICT or "different" in comparisons or "contradictory" in exp + mirror
            or "stale" in mirror or not failed and (exp[1] in ("verified", "content") or mirror[1] == "verified")):
        return "conflict"
    if meta in UNCERTAIN or ISSUES.intersection(exp + mirror):
        return "withheld"
    if not failed:
        return "inapplicable"
    exported = exp == ["verified", "verified"]
    mirrored = mirror == ["verified", "verified"]
    if exported and mirrored:
        return "both"
    if exported:
        return "export"
    if mirrored:
        # Every present export, including non-authoritative content,
        # must have been checked against this invocation's mirror.
        require(all(v in ("missing", "extraction_failed") or comparisons[k] == "same" for k, v in enumerate(exp)))
        return "mirror"
    return "unavailable"


def primary_bindings(summary, tree, bad, values):
    # Check additional supplied aliases on the already reconciled two cases.
    # A numeric issue reference has no method semantics. It cannot replace
    # the mandatory testIdentifierString or corroborate an assertion.
    device = summary["devicesAndConfigurations"][0]["device"]

    def validate(node, identity, issue=False):
        for field in ("testIdentifier", "nodeIdentifier", "testIdentifierString"):
            if field not in node:
                continue
            if issue and field == "testIdentifier" and type(node[field]) is int:
                continue
            require(node[field] in sf.aliases(identity))
        # The existing primary gate already verifies method names and URLs.
        # Limit the second check to contextual fields with known semantics.
        fields = set(sf.SHARED) | {"deviceId", "modelName", "osVersion", "platform",
                                   "arguments", "repetitionNumber", "targetName"}
        require(not set(node).intersection({"device", "devices", "testPlanConfiguration",
                                            "testPlanConfigurations", "executionId", "iterationNumber"}))
        context_data = {key: node[key] for key in fields.intersection(node)}
        status = base.metadata(context_data, identity, identity in bad, device, values)
        require(status == "verified" or status in base.OPTIONAL)

    # The two case views must not conceal a separate destination,
    # test iteration or conflicting configuration on enclosing nodes.
    plan = tree["testNodes"][0]
    target = plan["children"][0]
    destination = summary["devicesAndConfigurations"][0]
    outer = [summary, destination, tree]
    parents = [plan, target, *target["children"]]
    for view in outer:
        for field in ("device", "testPlanConfiguration"):
            if field in view:
                parents.append(view[field])
        for field in ("devices", "testPlanConfigurations"):
            parents.extend(view.get(field, []))
    for row in outer + parents:
        require(not set(row).intersection({"executionId", "iterationNumber"}))
        fields = set(sf.SHARED) | {"deviceId", "modelName", "osVersion", "platform",
                                   "arguments", "repetitionNumber", "targetName"}
        data = {key: row[key] for key in fields.intersection(row)}
        status = base.metadata(data, ap.KEYCHAIN, False, device, values)
        require(status == "verified" or status in base.OPTIONAL)
    for row in parents:
        require(not set(row).intersection({"device", "devices", "testPlanConfiguration",
                                           "testPlanConfigurations"}))
    for item in summary["testFailures"]:
        validate(item, fe.failed_identity(item, PAIR), issue=True)
    for suite in tree["testNodes"][0]["children"][0]["children"]:
        for case in suite["children"]:
            identity = "TimeTraceTests/" + suite["name"] + "/" + case["name"][:-2]
            require(identity in PAIR)
            validate(case, identity)
            for detail in case.get("children", []):
                validate(detail, identity)


def observe(command, summary, tree, device, build, exported, mirrored, window, reconcile=None):
    bad, binding = base.primary(command, summary, tree, device, build)
    try:
        try:
            primary_bindings(summary, tree, bad, binding)
        except (ValueError, KeyError, TypeError, sf.Rejected):
            records = all_methods("primary_binding")
        else:
            records = exports(exported, bad, summary["devicesAndConfigurations"][0]["device"], binding)
        copies = mirrors(mirrored, window)
    except Exception:
        # No fallback through an uninspected manifest or unknown I/O fault.
        records, copies = all_methods("unreadable"), base.uniform("extraction_failed")
    result = {}
    for identity, alias in ap.NAMES.items():
        meta, display, attachments = records[identity]
        copy = copies[identity]
        item = dict(outcome="failed" if identity in bad else "passed", binding=meta, display=display,
                    export=[r.status for r in attachments], mirror=[r.status for r in copy],
                    comparison=["unknown" if not a.point or not b.point else "same" if a.point == b.point
                                else "different" for a, b in zip(attachments, copy)])
        via = verdict(item)
        if reconcile is not None:
            # The R14 observer receives only the point authorized by the same
            # complete transport gate. A partial pair can never supply it.
            point = ((attachments if via == "export" else copy)[1].point
                     if via in ("both", "mirror", "export") else None)
            result[alias] = reconcile(identity, item, via, point)
            continue
        if via in ("both", "mirror", "export"):
            point = (attachments if via == "export" else copy)[1].point
            try:
                sf.marker_veto(identity, point, summary, tree, lambda row: fe.failed_identity(row, PAIR))
            except Exception:
                via = "marker_conflict"
            else:
                item["point"] = point
        item["attribution"] = via
        result[alias] = item
    return result


def projection(items, command):
    """Validate the wire contract separately. Rebuild the allowlisted fields."""
    require(type(items) is dict and set(items) == set(ap.NAMES.values()))
    result = {}
    for identity, alias in ap.NAMES.items():
        item = items[alias]
        required = {"outcome", "binding", "display", "export", "mirror", "comparison", "attribution"}
        require(type(item) is dict and set(item) in (required, required | {"point"}))
        failed = item["outcome"] == "failed"
        require(type(item["outcome"]) is str and (failed or item["outcome"] == "passed"))
        meta = item["binding"]
        require(type(meta) is str and meta in CONTEXT | ABSENT | UNCERTAIN | CONFLICT)
        clean = dict(outcome=item["outcome"], binding=meta)
        for field, choices in (("export", ISSUES - {"stale"} | {"verified", "content", "missing", "extraction_failed", "blocked"}),
                               ("mirror", ISSUES | {"verified", "missing", "extraction_failed"}),
                               ("display", EXACT | DECORATED | {"none"}),
                               ("comparison", {"unknown", "same", "different"})):
            values = item[field]
            require(type(values) is list and len(values) == 2 and
                    all(type(v) is str and v in choices for v in values))
            clean[field] = list(values)
        for role, display in enumerate(clean["display"]):
            exp, copy = clean["export"][role], clean["mirror"][role]
            if meta in CONTEXT:
                require(exp not in ("blocked", "extraction_failed"))
                require((display == "none") == (exp == "missing"))
            else:
                require(display == "none" and exp == suppressed(meta)[2][role].status)
            if exp in ("verified", "content"):
                require((exp == "verified") == (display in EXACT and meta == "exact"))
            comparable = copy == "verified" and exp in ("verified", "content")
            cmp = clean["comparison"][role]
            require((cmp != "unknown") == comparable)
            require(role == 1 or cmp != "different")
            if role == 0:
                require("unobserved" not in (exp, copy))
        expected = verdict(clean)
        actual = item["attribution"]
        require(type(actual) is str)
        if expected in ("mirror", "export", "both") and actual != "marker_conflict":
            require(actual == expected and "point" in item and type(item["point"]) is str
                    and sf.allowed(identity, item["point"]))
            clean["point"] = item["point"]
        else:
            require("point" not in item)
            require(actual == ("marker_conflict" if expected in ("mirror", "export", "both") else expected))
        clean["attribution"] = actual
        result[alias] = clean

    contexts = {row["binding"] for row in result.values()}
    require(not GLOBAL.intersection(contexts) or len(contexts) == 1)
    statuses = {s for row in result.values() for s in row["mirror"]}
    require("extraction_failed" not in statuses or len(statuses) == 1)
    require("unreadable" not in contexts or statuses == {"extraction_failed"})
    count = sum(row["outcome"] == "failed" for row in result.values())
    require(command in (("exit_65", "nonzero") if count else ("exit_0",)))
    return result
