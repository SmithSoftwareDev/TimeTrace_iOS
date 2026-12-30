# SPDX-License-Identifier: AGPL-3.0-only
"""Two-case observation only. No entry point into native qualification."""
from collections import Counter
import json
import os
from typing import NamedTuple

import assertion_points as ap
import failure_evidence as fe
import structured_failure as sf

PAIR = frozenset(ap.NAMES)
TITLES = {key: (title.replace("R9", "R10"), title) for key, title in sf.TITLES.items()}
CONTROL = {ap.KEYCHAIN: "controlKeychain", ap.METRICS: "controlMetrics"}
REASONS = frozenset("""
verified missing extraction_failed malformed contradictory unobserved
manifest_shape row_shape unassigned_attachments unassigned_detail
attachments_shape detail_shape owner_missing owner_unknown title_missing title_type title_variant
nested_metadata repetition_zero repetition_null repetition_other arguments_null arguments_other
payload_shape version_unsupported repetition_zero_arguments_null repetition_null_arguments_null
""".split())
# Missing data or schema incompatibility is never affirmative evidence.
# Explicit ambiguity, contradictory bindings and invalid bytes veto a point.
# Only absence or these individually inspected optional fields leave a
# separately calibrated mirror eligible. An unreadable row anywhere can
# conceal a second owner or a contradiction and must never enable fallback.
OPTIONAL = frozenset("""repetition_zero repetition_null arguments_null
repetition_zero_arguments_null repetition_null_arguments_null""".split())
VETO = REASONS - OPTIONAL - {"verified", "missing", "extraction_failed"}


class Reading(NamedTuple):
    status: str
    point: str = ""


def require(condition):
    if not condition:
        raise ValueError("Inconsistent focused diagnostic")


def primary(command, summary, tree, device, build):
    gate, expected = fe.contract()
    require(len(PAIR) == 2 and PAIR < expected and command in ("exit_65", "nonzero", "exit_0"))
    dest = fe.one(summary["devicesAndConfigurations"])
    fe.destination(dest["device"], device)
    fe.check_configuration(summary, dest, tree)
    for view in (summary, tree, dest):
        if "devices" in view:
            fe.destination(fe.one(view["devices"]), device)
        if "device" in view:
            fe.destination(view["device"], device)
    binding = sf.binding(summary, tree)
    if build is not None:
        require(type(build) is str and build and binding.setdefault("osBuildNumber", build) == build)
    issues = summary["testFailures"]
    counts = tuple(summary[k] for k in fe.FIELDS)
    require(all(type(n) is int for n in counts))
    failed = counts[2]
    require(counts == (2, 2 - failed, failed, 0, 0) and 0 <= failed <= 2)
    for field in (*fe.FIELDS, "result", "testFailures"):
        if field in dest:
            if field == "testFailures" and failed:
                require(fe.td.same_issues(dest[field], issues, PAIR))
            else:
                require(type(dest[field]) is type(summary[field]) and dest[field] == summary[field])
    if command == "exit_0":
        require(failed == 0 and gate.verify_unit_run(summary, tree, PAIR) == 2)
        bad = frozenset()
    else:
        original = fe.reconcile(command, summary, tree, device, legacy_points=False)
        require(original.bundle == "partial_failure" and original.counts == counts[:4])
        rows = fe.observed_cases(fe.one(tree["testNodes"]), gate, PAIR)
        bad = frozenset(i for i, result in rows.items() if result == "Failed")
        require(set(rows) == PAIR and len(bad) == failed > 0 and tuple(sorted(bad)) == original.identities)
        require(bad == {fe.failed_identity(issue, PAIR) for issue in issues})
    review = fe.td.examine(tree, PAIR, counts[:4], issues, outcome="Failed" if bad else "Passed",
                           summary=summary, destination=dest)
    require(not review.findings and review.tally == "equal" and review.issues == ("equal" if bad else "none"))
    return bad, binding


def read(fd, filename, limit, parser):
    return sf.read_at(fd, filename, limit, parser)


def payload(fd, filename, identity, role, window=None):
    gate = fe.contract()[0]

    def parse(raw):
        value = gate.parse_evidence(raw)
        sf.require(type(value) is dict, "payload_shape")
        sf.require(set(value) == {"version", "method", "point"} and type(value["version"]) is int
                   and type(value["method"]) is str and type(value["point"]) is str)
        sf.require(value["method"] == identity, "contradictory")
        sf.require(value["version"] == 1, "version_unsupported")
        point = value["point"]
        wanted = dict(version=1, method=identity, point=point)
        sf.require(raw == json.dumps(wanted, separators=(",", ":")).encode("ascii"))
        if role == 0:
            sf.require(point == CONTROL[identity], "contradictory")
        else:
            sf.require(point != "unobserved", "unobserved")
            sf.require(sf.allowed(identity, point), "contradictory")
        return point

    try:
        if window is not None:
            info = os.stat(filename, dir_fd=fd, follow_symlinks=False)
            sf.require(window[0] <= info.st_mtime_ns <= window[1], "contradictory")
        point = read(fd, filename, sf.RECORD_LIMIT, parse)
        return Reading("verified", point)
    except FileNotFoundError:
        return Reading("missing")
    except sf.Rejected as rejected:
        return Reading(rejected.args[0])
    except (OSError, TypeError, ValueError):
        return Reading("malformed")


def uniform(reason):
    require(reason in REASONS - {"verified"})
    return {i: (Reading(reason), Reading(reason)) for i in PAIR}


def mirrors(fd, window):
    if fd is None:
        return uniform("extraction_failed")
    require(0 < window[0] <= window[1])
    return {i: tuple(payload(fd, name + ".r10", i, k, window)
                     for k, name in enumerate(TITLES[i])) for i in PAIR}


def metadata(data, identity, failed, device, binding):
    # Keep the frozen owner validator. Classify its unsupported fields
    # independently, checking all comparable fields even after a mismatch.
    values = dict(data)
    sf.require(values.pop("result", "Failed" if failed else "Passed")
               == ("Failed" if failed else "Passed"), "contradictory")
    repetition = values.pop("repetitionNumber", 1)
    arguments = values.pop("arguments", [])
    nested = {"device", "devices", "testPlanConfiguration", "testPlanConfigurations"} & values.keys()
    for key in nested:
        del values[key]
    sf.validate_owner(values, identity, device, binding, fe.contract()[0])
    if nested:
        return "nested_metadata"
    if not (repetition is None or type(repetition) is int and repetition in (0, 1)):
        return "repetition_other"
    if type(repetition) is int and "repetitionNumber" in data:
        sf.require(binding.setdefault("repetitionNumber", repetition) == repetition, "contradictory")
    if arguments is not None and arguments != []:
        return "arguments_other"
    if repetition != 1:
        reason = "repetition_zero" if repetition == 0 else "repetition_null"
        return reason + "_arguments_null" if arguments is None else reason
    if arguments is None:
        return "arguments_null"
    return "verified"


def inspect_manifest(rows, fd, bad, device, binding):
    if type(rows) is not list:
        return uniform("manifest_shape")
    if len(rows) > 128:
        return uniform("malformed")
    names = Counter()
    owned = {i: [] for i in PAIR}
    errors = {i: set() for i in PAIR}
    total = 0
    for row in rows:
        if type(row) is not dict:
            return uniform("row_shape")
        owner = next((i for i in PAIR if row.get("testIdentifier") in sf.aliases(i)), None)
        if owner:
            owned[owner].append(row)
        details = row.get("attachments")
        if type(details) is not list:
            if not owner:
                return uniform("unassigned_attachments")
            errors[owner].add("attachments_shape")
            continue
        total += len(details)
        if total > 256:
            return uniform("malformed")
        for detail in details:
            if type(detail) is not dict:
                if not owner:
                    return uniform("unassigned_detail")
                errors[owner].add("detail_shape")
                continue
            name = detail.get("exportedFileName")
            if type(name) is str:
                names[name.casefold()] += 1
            label = detail.get("suggestedHumanReadableName")
            if not owner and not (type(label) is str and any(
                    label.startswith(title) for titles in TITLES.values() for title in titles)):
                return uniform("unassigned_detail")
            if type(label) is str:
                for i, titles in TITLES.items():
                    if any(label.startswith(t) for t in titles) and i != owner:
                        errors[i].add("owner_missing" if "testIdentifier" not in row
                                      else "contradictory" if owner else "owner_unknown")
                        if owner:
                            errors[owner].add("contradictory")

    def inspect(identity, values):
        faults = errors[identity]
        if len(owned[identity]) > 1:
            faults.add("contradictory")
        matches = [[], []]
        if len(owned[identity]) == 1:
            row, = owned[identity]
            objs = [row]
            if type(row.get("attachments")) is list:
                for detail in row["attachments"]:
                    if type(detail) is not dict:
                        continue
                    label = detail.get("suggestedHumanReadableName")
                    if type(label) is not str:
                        faults.add("title_type" if "suggestedHumanReadableName" in detail else "title_missing")
                        continue
                    objs.append(detail)  # Check metadata even on unrelated attachments.
                    if not label.startswith(("TimeTraceR9", "TimeTraceR10")):
                        continue  # No other attachment body is read.
                    for k, title in enumerate(TITLES[identity]):
                        if label in (title, title + ".json"):
                            matches[k].append(detail.get("exportedFileName"))
                            break
                    else:
                        faults.add("title_variant")
            for obj in objs:
                try:
                    state = metadata(obj, identity, identity in bad, device, values)
                    if state != "verified":
                        faults.add(state)
                except sf.Rejected as rejected:
                    faults.add(rejected.args[0])
        result = []
        for selected in matches:
            if len(selected) > 1:
                faults.add("contradictory")
            if not selected:
                result.append(Reading("missing"))
                continue
            name = selected[0]
            if type(name) is not str or name.casefold() == "manifest.json":
                result.append(Reading("malformed"))
            elif names[name.casefold()] != 1:
                result.append(Reading("contradictory"))
            else:
                result.append(payload(fd, name, identity, len(result)))
        if faults:
            reason = "contradictory" if "contradictory" in faults else min(faults & VETO or faults)
            # Retain a readable point privately solely for conflict detection.
            result = [r if r.status in VETO else Reading(reason, r.point) for r in result]
        return tuple(result)

    records, shared = {}, {}
    for identity in sorted(PAIR):
        values = dict(binding)
        records[identity] = inspect(identity, values)
        if any(r.status in VETO for r in records[identity]):
            continue
        for field, value in values.items():
            if shared.setdefault(field, value) != value:
                return uniform("contradictory")
    return records


def exports(fd, bad, device, binding):
    if fd is None:
        return uniform("extraction_failed")
    try:
        rows = read(fd, "manifest.json", sf.MANIFEST_LIMIT, fe.contract()[0].parse_evidence)
        return inspect_manifest(rows, fd, bad, device, dict(binding))
    except FileNotFoundError:
        return uniform("missing")
    except (sf.Rejected, TypeError, ValueError, OSError):
        return uniform("malformed")


def project(identity, failed, exported, mirrored, summary, tree):
    # All outward data are reconstructed finite tokens. No manifest values,
    # XCTest prose, file names or Xcode-generated identifiers are forwarded.
    result = dict(outcome="failed" if failed else "passed")
    veto = False
    channels = []
    points = set()
    for label, pair in (("export", exported), ("mirror", mirrored)):
        require(type(pair) is tuple and len(pair) == 2)
        for role, r in enumerate(pair):
            require(type(r) is Reading and type(r.status) is str and r.status in REASONS)
            require(type(r.point) is str and (r.point or r.status != "verified"))
            require(label == "export" or r.status not in OPTIONAL)
            if r.point:
                require(r.status not in ("missing", "extraction_failed"))
                require(r.point == CONTROL[identity] if not role else sf.allowed(identity, r.point))
                if role:
                    points.add(r.point)
            veto |= r.status in VETO
        result[label] = [r.status for r in pair]
        if all(r.status == "verified" for r in pair):
            channels.append(label)
    # Each payload accepted by parse has exactly one byte encoding. A byte
    # comparison alone grants no authority to unsupported export metadata.
    result["comparison"] = [("unknown" if not a.point or not b.point
                             else "same" if a.point == b.point else "different")
                            for a, b in zip(exported, mirrored)]
    if len(points) > 1 or (points and not failed) or "contradictory" in result["export"] + result["mirror"]:
        result["attribution"] = "conflict"
    elif veto:
        result["attribution"] = "withheld"
    elif not failed:
        result["attribution"] = "inapplicable"
    elif not channels:
        result["attribution"] = "unavailable"
    else:
        point, = points
        try:
            sf.marker_veto(identity, point, summary, tree, lambda row: fe.failed_identity(row, PAIR))
        except Exception:
            result["attribution"] = "conflict"
        else:
            result.update(attribution="both" if len(channels) == 2 else channels[0], point=point)
    return result


def observe(command, summary, tree, device, build, exported, mirrored, window):
    bad, binding = primary(command, summary, tree, device, build)
    device_data = summary["devicesAndConfigurations"][0]["device"]
    records = exports(exported, bad, device_data, binding)
    copies = mirrors(mirrored, window)
    return {ap.NAMES[i]: project(i, i in bad, records[i], copies[i], summary, tree)
            for i in sorted(PAIR)}
