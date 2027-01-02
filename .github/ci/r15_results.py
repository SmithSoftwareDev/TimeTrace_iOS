# SPDX-License-Identifier: AGPL-3.0-only
"""One fresh result bundle, one simulator, two private readers and no exported values."""
import json
import math
import os
import sys
import time

import r10
from r10_evidence import fe, sf, require
import r15_history as history

TIMING_KEYS = ("startTime", "finishTime", "endTime")
FIELDS = ("observed", "missing", "unexpected", "duplicate", "passed", "failed", "skipped")
COMMANDS = ("exit_0", "exit_65", "nonzero")


def step(state, stage, reason="invalid"):
    state.update(stage=stage, reason=reason)


def context(node, device, values, *, nested=False, issue=False):
    require(type(node) is dict)
    if nested:
        require(not {"testNodes", "devicesAndConfigurations", "testPlanConfiguration", "testPlanConfigurations",
                     "device", "devices"} & node.keys())
    for key in sf.SHARED:
        if key in node:
            v = node[key]
            require(type(v) is str and v == v.strip() and 0 < len(v) <= 256
                    and values.setdefault(key, v) == v)
    require(node.get("deviceId", device).lower() == device and
            node.get("modelName", "iPhone 15") == "iPhone 15" and
            node.get("platform", "iOS Simulator") == "iOS Simulator" and
            node.get("architecture", "arm64") == "arm64" and
            node.get("modelCode", "iPhone15,4") == "iPhone15,4" and
            node.get("osVersion", "26.5") in ("26.5", "26.5.0"))
    for key in ("repetitionNumber", "iterationNumber", "repetitionCount"):
        require(type(node.get(key, 1)) is int and node.get(key, 1) == 1)
    require(node.get("arguments", []) == [] and node.get("targetName", fe.TARGET) == fe.TARGET)
    require(not {"repetitions", "iterations", "testRepetitions", "testRuns", "iterationNumber",
                 "executionId", "attemptNumber", "runAttempt", "testPlanId", "testRunId", "testRunIdentifier", "executionIdentifier",
                 "testIteration", "repetitionIndex", "iterationIndex"} & node.keys())
    if issue:
        require(node.get("children", []) == [] and not {"testFailures", *fe.FIELDS} & node.keys())
        require(node.get("result", "Failed") == "Failed")
    elif node.get("result", "Passed") == "Passed":
        require(not {"failureText", "failureMessage", "failureReason", "failureIssues", "errorMessage"}
                & node.keys())
        require(node.get("isAssociatedWithFailure", False) is False)


def timing(node, span):
    lo, hi = span
    require(0 < lo <= hi)
    stamps = {}
    for k in TIMING_KEYS:
        if k in node:
            x = node[k]
            require(type(x) in (float, int) and math.isfinite(x))
            stamps[k] = round(x * 10**9)
            require(lo - 10**9 <= stamps[k] <= hi + 10**9)
    if "finishTime" in stamps and "endTime" in stamps:
        require(stamps["finishTime"] == stamps["endTime"])
    beginning = stamps.get("startTime", lo)
    end = stamps.get("finishTime", stamps.get("endTime", hi))
    require(beginning <= end)
    for k in ("duration", "durationInSeconds"):
        value = node.get(k, 0)
        if k == "duration" and type(value) is str:
            continue  # Localized duration text is never measurement authority.
        require(type(value) in (int, float) and math.isfinite(value) and
                0 <= value <= (end - beginning) / 10**9 + 1)
    if type(node.get("duration")) in (int, float) and "durationInSeconds" in node:
        require(node["duration"] == node["durationInSeconds"])
    require(max(lo, beginning) <= min(hi, end))
    return max(lo, beginning), min(hi, end)


def result_span(summary, tree, span):
    interval = span
    for view in (summary, tree, fe.one(summary["devicesAndConfigurations"])):
        interval = timing(view, interval)
        for parent in (view.get("devices", []) + [view.get("device", {})] +
                       view.get("testPlanConfigurations", []) + [view.get("testPlanConfiguration", {})]):
            interval = timing(parent, interval)
    return interval


def envelope(obj):
    # Test identity belongs to tree nodes and issues, never to a destination,
    # configuration, or a second tree competing with the single tests view.
    require(not {"children", "testIdentifier", "testIdentifierString", "testIdentifierURL",
                 "testName", "nodeIdentifier", "nodeIdentifierURL", "nodeType"} & obj.keys())


def destination(summary, tree, device, build, span):
    require(r10.canonical_uuid(device) and type(summary) is dict and type(tree) is dict)
    dest = fe.one(summary["devicesAndConfigurations"])
    require("devicesAndConfigurations" not in tree and "devicesAndConfigurations" not in dest)
    fe.destination(dest["device"], device)
    fe.check_configuration(summary, dest, tree)
    values = sf.binding(summary, tree)
    if build is not None:
        require(values.setdefault("osBuildNumber", build) == build)
    for obj in (summary, dest, tree):
        envelope(obj)
        require(obj is tree or "testNodes" not in obj)
        context(obj, device, values)
        devices = list(obj.get("devices", []))
        if "device" in obj:
            devices.append(obj["device"])
        for device_view in devices:
            require(not {"testFailures", "testNodes", "children", *fe.FIELDS} & device_view.keys())
            require(device_view.get("result", summary["result"]) == summary["result"])
            envelope(device_view)
            fe.destination(device_view, device)
            context(device_view, device, values, nested=True)
        if "devices" in obj:
            fe.one(obj["devices"])
        for config in obj.get("testPlanConfigurations", []) + [obj.get("testPlanConfiguration", {})]:
            envelope(config)
            context(config, device, values, nested=True)
            require(not {"testFailures", "testNodes", "children", *fe.FIELDS} & config.keys())
            require(config.get("result", summary["result"]) == summary["result"])
    result_span(summary, tree, span)
    return dest, values


def inventory(tree, expected):
    # Counts here describe candidate leaves. No name is ever disclosed from this scan.
    plan = fe.one(tree["testNodes"])
    bundle = fe.one(plan["children"])
    require(plan["nodeType"] == "Test Plan" and bundle["nodeType"] == "Unit test bundle")
    ids, states = [], []
    for suite in bundle["children"]:
        require(suite["nodeType"] == "Test Suite")
        for case in suite["children"]:
            require(case["nodeType"] == "Test Case" and case["result"] in ("Passed", "Failed", "Skipped"))
            ids.append(fe.TARGET + "/" + suite["name"] + "/" + case["name"].removesuffix("()"))
            states.append(case["result"])
    require(len(ids) <= 210)
    return (len(ids), len(expected - set(ids)), len(set(ids) - expected), len(ids) - len(set(ids)),
            *(states.count(s) for s in ("Passed", "Failed", "Skipped")))


def aliases(node, key):
    if "testIdentifier" in node:
        require(node["testIdentifier"] in sf.aliases(key))


def ancestry(tree, values, device, span):
    plan = fe.one(tree["testNodes"])
    bundle = fe.one(plan["children"])
    span = timing(bundle, timing(plan, span))
    for node in (plan, bundle, *bundle["children"]):
        context(node, device, values, nested=True)
        require("testIdentifier" not in node and not set(fe.FIELDS) & node.keys()
                and node.get("testFailures", []) == [])
    for group in bundle["children"]:
        suite_span = timing(group, span)
        for case in group["children"]:
            key = fe.TARGET + "/" + group["name"] + "/" + case["name"].removesuffix("()")
            context(case, device, values, nested=True)
            aliases(case, key)
            timing(case, suite_span)
            require(not set(fe.FIELDS) & case.keys() and case.get("testFailures", []) == [])
            for detail in case.get("children", []):
                context(detail, device, values, nested=True, issue=True)
                aliases(detail, key)


def measurement_span(summary, tree, span):
    plan = fe.one(tree["testNodes"])
    bundle = fe.one(plan["children"])
    group, = (g for g in bundle["children"] if g["name"] == "LogTests")
    leaf, = (x for x in group["children"] if x["name"] == sf.ap.METRICS.split("/")[-1] + "()")
    interval = result_span(summary, tree, span)
    for node in (plan, bundle, group, leaf):
        interval = timing(node, interval)
    return interval, leaf


def elapsed(samples, observed, leaf):
    # Swift measures seven nonoverlapping calls at each of three sizes on the
    # main actor. Their sum cannot exceed the enclosing clock. One second
    # allows for display precision, never a responsiveness requirement.
    seconds = (observed[1] - observed[0]) / 10**9
    for name in ("durationInSeconds", "duration"):
        if type(leaf.get(name)) in (int, float):
            seconds = min(seconds, leaf[name])
    total = math.fsum(v for row in samples["main_actor_ms"].values() for v in row.values())
    history.check(total <= (seconds + 1) * 1000, "elapsed", "milliseconds")


def primary(summary, tree, device, build, span, state):
    require(state["command"] in COMMANDS)
    gate, expected = fe.contract()
    step(state, "destination")
    dest, values = destination(summary, tree, device, build, span)
    if state["command"] != "exit_0" and tree.get("testNodes") == []:
        item = fe.reconcile(state["command"], summary, tree, device, legacy_points=False)
        require(item.bundle == "no_cases")
        fe.public(item)
        step(state, "no_cases", item.reported)
        return None
    step(state, "inventory")
    stats = inventory(tree, expected)
    state["stats"] = stats
    total, missing, extra, dup, passed, failed, skipped = stats
    require(not extra and not dup)
    if state["command"] == "exit_0":
        require(total == 105 and not missing and not skipped)
    step(state, "results")
    ancestry(tree, values, device, result_span(summary, tree, span))
    for obj in summary["testFailures"]:
        context(obj, device, values, nested=True, issue=True)
        key = fe.failed_identity(obj, expected)
        if "testIdentifier" in obj and type(obj["testIdentifier"]) is not int:
            aliases(obj, key)
    if state["command"] != "exit_0":
        item = fe.reconcile(state["command"], summary, tree, device, legacy_points=False)
        require(item.bundle in ("full_failure", "partial_failure"))
        require(item.counts == (total, passed, failed, skipped))
        fe.public(item)
        state["cases"] = list(item.identities)
        step(state, "native_failure", item.reported)
        return None
    require(gate.verify_unit_run(summary, tree, expected) == 105)
    report = fe.td.examine(tree, expected, (105, 105, 0, 0), [], outcome="Passed",
                           summary=summary, destination=dest)
    require(not report.findings and report.issues == "none" and report.tally == "equal")
    return values


def regular_bundle(path, span):
    require(path.resolve(strict=True) == path and path.is_dir())
    info = path / "Info.plist"
    require(info.resolve(strict=True) == info and info.is_file() and info.stat().st_nlink == 1
            and info.stat().st_size > 0 and span[0] <= info.stat().st_mtime_ns <= span[1])
    return tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                 for s in (path.stat(), info.stat()))


def output(state, bundle, device, build, span, deadline, run):
    path = bundle.parent
    step(state, "views", "bundle")
    before = regular_bundle(bundle, span)
    raw = []
    for name in ("summary", "tests"):
        step(state, "views", name)
        doc, b = fe.read_view(bundle, name, deadline, with_bytes=True)
        require(fe.contract()[0].parse_evidence(b) == doc)
        raw.append(b)
        with (path / (name + ".json")).open("xb") as f:
            f.write(b)
    device = device.lower()
    first, second = map(r10.parse_evidence, raw)
    binding = primary(first, second, device, build, span, state)
    if binding is None:
        return
    step(state, "replay", "primary")
    import qualify_simulator as reader
    summary, tree = path / "summary.json", path / "tests.json"
    data = reader.inspect_results(summary, tree, "unit", device, "26.5", "iPhone-15", build)
    require(data["raw_sha256"] == list(map(history.sha, raw)))
    data["model"] = "iPhone-15"
    step(state, "export")
    folder = path / "attachments"
    require(not os.path.lexists(folder))
    require(run(["xcrun", "xcresulttool", "export", "attachments", "--path", str(bundle),
                 "--output-path", str(folder)], path, deadline) == 0)
    window = span[0], time.time_ns()
    observed, leaf = measurement_span(first, second, span)
    step(state, "history")
    data["supplemental"], proof = history.verify(folder, device, binding, window, observed)
    elapsed(data["supplemental"], observed, leaf)
    step(state, "replay", "source")
    context_data = dict(data=data, device=device, proof=proof)
    receipt = json.dumps(context_data, separators=(",", ":"), allow_nan=False).encode("ascii")
    with (path / "receipt.json").open("xb") as f:
        f.write(receipt)
    # A fresh interpreter is necessary. The controller already loaded the harness versions.
    require(run([sys.executable, "-I", "-B", str(r10.q.HERE / "r15_replay.py"),
                 str(r10.q.SOURCE), str(path)], path, deadline) == 0)
    step(state, "replay", "changed")
    require(regular_bundle(bundle, span) == before)
    with r10.ExitStack() as stack:
        fd = r10.open_folder(stack, path)
        for name, expected in zip(("summary.json", "tests.json", "receipt.json"), [*raw, receipt]):
            try:
                require(history.transport.snapshot(fd, name, len(expected)) == expected)
            except sf.Rejected as exc:
                raise ValueError("Changed replay input") from exc
    require(history.verify(folder, device, binding, window, observed) == (data["supplemental"], proof))
    r10.remaining(deadline)
    state["forms"] = proof["forms"]
    step(state, "verified", "none")
