# SPDX-License-Identifier: AGPL-3.0-only
"""R14 only. A trace can corroborate a calibrated point, never create one."""
import json
import re

import r13_evidence as transport
from r10_evidence import PAIR, CONTROL, ap, fe, sf, require

POSITIVE = {"both", "mirror", "export"}
CLEAR = {"absent", "match", "cascade", "subset", "wrapper", "subset_wrapper"}
VETO = {"foreign", "detail_conflict", "views_disagree", "unsupported", "not_recorded",
        "anchor_missing", "multiple_status", "ordering", "cascade_unknown", "validator_error",
        "trace_rejected"}
INVALID = {"stale", "malformed", "binding", "host_mismatch", "sequence"}
TRACE = INVALID | {"verified", "missing", "unavailable", "unchecked"}
EXTRA = {"marker", "trace", "original", "follow"}
DISPOSE = {"dispose_" + s for s in ap.STATUS if s != "absent"}
EARLY = ("empty_key", "empty_marker", "initial_load", "key_present")


def origins(point):
    if point.startswith(("insert_key_probe_", "insert_marker_probe_")):
        operations = ("add",)
    elif point.startswith(("read_key_probe_", "read_marker_probe_")):
        operations = ("read",)
    elif point == "replace_marker_unavailable":
        operations = ("read", "update")
    else:
        return {"none"}
    # A read returning not-found returns nil before the adapter's throw.
    return {op + "_" + value for op in operations for value in ap.STATUS
            if (op, value) != ("read", "absent")}


def early_chain(identity, events):
    """Narrow recovery for a failed adapter, its enclosing assertions and disposal.

    Nonthrowing expectations can continue. A failed key unwrap stops the body.
    The two accounts can generate distinct cleanup statuses. Require the
    adapter's original status separately and never infer order from XCResult.
    """
    if identity != ap.KEYCHAIN or not events or not events[0].startswith((
            "read_key_", "read_marker_", "insert_key_", "insert_marker_", "replace_marker_")):
        return False
    allowed = EARLY
    if events[0].startswith("read_marker_"):
        allowed = EARLY[1:]
    elif not events[0].startswith("read_key_"):
        allowed = EARLY[2:]
    body = [e for e in events[1:] if e not in DISPOSE]
    tail = events[1 + len(body):]
    return (body == [p for p in allowed if p in body] and events[1:1+len(body)] == body
            and len(tail) <= 2 and set(tail) <= DISPOSE)


def veto(identity, point, tags):
    if not tags:
        return None
    if point not in tags:
        return "anchor_missing"
    for op, statuses in ap.OPERATIONS[identity]:
        if sum(op + "_" + s in tags for s in statuses) > 1:
            return "multiple_status"
    if not ap.compatible(identity, tags):
        return "cascade_unknown"
    if not sf.first_is_possible(identity, point, tags):
        return "ordering"
    return None


def sequence(identity, events):
    # A trace only lists first occurrences. Repeated measurement iterations
    # cannot induce a total order, but single-use operations and cleanup can.
    if len(events) <= 1 or early_chain(identity, events):
        return True
    if identity == ap.KEYCHAIN and len(events) == 2 and set(events) <= DISPOSE:
        return True
    if veto(identity, events[0], set(events)):
        return False
    ops = {op + "_" + status: op for op, statuses in ap.OPERATIONS[identity] for status in statuses}
    steps = [ops.get(tag, tag) for tag in events]
    if identity == ap.KEYCHAIN:
        order = ("read_key read_marker insert_marker insert_key replace_marker empty_key empty_marker "
                 "initial_load key_present key_length initial_marker duplicate_accepted duplicate "
                 "key_changed authenticated_save authenticated_reopen dispose").split()
        if steps[0] in {"insert_marker", "insert_key"}:
            return False  # Only the early chain can follow a failing insertion.
        if steps[0] == "read_marker" and "empty_key" in steps:
            return False
        if steps[0] == "replace_marker" and set(steps) & {"empty_key", "empty_marker"}:
            return False
        if "key_present" in steps and set(steps) - set(order[:9]) - {"dispose"}:
            return False
    else:
        order = ("warm_open warm_seed warm_zone measured warm_reload warm_marker insert_key "
                 "attributes attribute_shape service account accessible sync sync_type read_key readback "
                 "update reread wrong_class_fixture wrong_class_error wrong_class_accepted delete").split()
        steps = ["measured" if e in {"warm_read", "warm_records", "warm_order", "warm_write",
                                     "warm_workload"} else e for e in steps]
        if steps[0] == "insert_key":
            return False
    def position(step):
        return order.index(step) if step in order else len(order)
    ranks = [position(step) for step in steps]
    return ranks == sorted(ranks)


def trace(fd, window, identity, point):
    if fd is None:
        return "unavailable", [], "none"
    name = "TimeTraceR14" + ap.NAMES[identity].capitalize() + ".r14"
    try:
        raw = transport.snapshot(fd, name, 1024, window)
        doc = fe.contract()[0].parse_evidence(raw)
        require(type(doc) is dict and type(doc["version"]) is int and doc["version"] == 1)
        original, events, host = doc["original"], doc["events"], doc["host"]
        require(type(host) is str and host in ("match", "mismatch"))
        require(type(original) is str and type(events) is list and len(events) <= 16)
        require(all(type(e) is str and e in ap.vocabulary(identity) for e in events))
        require(len(set(events)) == len(events))
        expected = dict(version=1, method=identity, control=CONTROL[identity],
                        host=host, original=original, events=events)
        if raw != json.dumps(expected, separators=(",", ":")).encode("ascii"):
            return "binding", [], "none"
        if host != "match":
            return "host_mismatch", [], "none"
        if (events[0] if events else None) != point or original not in origins(point or ""):
            return "binding", [], "none"
        if not sequence(identity, events):
            return "sequence", [], "none"
        return "verified", events, original
    except FileNotFoundError:
        return "missing", [], "none"
    except sf.Rejected as error:
        return ("stale" if error.args == ("stale",) else "malformed"), [], "none"
    except Exception:
        return "malformed", [], "none"


def markers(identity, summary, tree):
    """Return recognized tags per view. Opaque prose never supplies a point."""
    issues, leaves, wrapped = set(), set(), set()
    errors = set()

    def parse(text, detail=False, local=None):
        if text is None:
            return set()
        try:
            return ap.marker(text, identity, detail=detail)
        except ValueError:
            if type(text) is not str or len(text) > 8192 or text.count("TT8_") != 1 or not text.isprintable():
                errors.add("unsupported")
                return set()
            # Screen an unrecognized wrapper only for contradictions. It
            # cannot establish an anchor or contribute a recognized tag.
            token = re.fullmatch(r".*?TT8_([A-Za-z0-9_]+)", text)
            name = token[1] if token else ""
            if name in ap.vocabulary(identity):
                wrapped.add(name)
                if local is not None:
                    local.add(name)
            else:
                other, = PAIR - {identity}
                errors.add("foreign" if name in ap.vocabulary(other) else "unsupported")
            return set()

    for issue in summary["testFailures"]:
        if fe.failed_identity(issue, PAIR) == identity:
            issues.update(parse(issue.get("failureText")))
    for suite in tree["testNodes"][0]["children"][0]["children"]:
        for case in suite["children"]:
            if "TimeTraceTests/" + suite["name"] + "/" + case["name"][:-2] == identity:
                for child in case.get("children", []):
                    local = set()
                    tags = parse(child.get("name"), True, local) | parse(child.get("failureText"), True, local)
                    if len(tags | local) > 1:
                        errors.add("detail_conflict")
                    leaves.update(tags)
    return issues, leaves, wrapped, errors


def evaluate(identity, point, events, views, corroborated):
    issues, leaves, wrapped, errors = views
    if errors:
        return min(errors)
    seen = issues | leaves
    if events and not (seen | wrapped) <= set(events):
        return "not_recorded"
    # Permit incomplete views only for a proven, source-ordered early
    # chain with an exact original status and two matched transport pairs.
    recover = (corroborated and early_chain(identity, events) and "none" not in origins(point)
               and len(events) > 1)
    if issues and leaves and issues != leaves and not recover:
        return "views_disagree"
    reason = veto(identity, point, seen)
    if reason and not recover:
        return reason
    if wrapped:
        if not corroborated:
            return "unsupported"
        if reason or issues and leaves and issues != leaves:
            return "subset_wrapper"
        return "wrapper"
    if recover and (reason or issues and leaves and issues != leaves):
        return "subset"
    if not seen:
        return "absent"
    return "match" if seen == {point} else "cascade"


def observe(command, summary, tree, device, build, exported, mirrored, window):
    def reconcile(identity, row, via, point):
        row.update(attribution=via, marker="unchecked", trace="unchecked")
        if via not in POSITIVE and via != "inapplicable":
            return row
        state, events, original = ("unavailable", [], "none")
        if mirrored is not None and "stale" not in row["mirror"]:
            state, events, original = trace(mirrored, window, identity, point)
            if state not in INVALID and (row["mirror"][0] != "verified" or
                                         point is not None and row["mirror"][1] != "verified"):
                state, events, original = "unavailable", [], "none"
        row["trace"] = state
        if via == "inapplicable":
            return row
        try:
            matched = state == "verified" and row["comparison"] == ["same", "same"]
            decision = evaluate(identity, point, events, markers(identity, summary, tree), matched)
        except Exception:
            decision = "validator_error"
        if decision in CLEAR and state in INVALID:
            decision = "trace_rejected"
        row["marker"] = decision
        if decision not in CLEAR:
            row["attribution"] = "marker_conflict"
            return row
        row["point"] = point
        if state == "verified":
            row["original"] = original
            row["follow"] = ("cleanup" if set(events[1:]) & DISPOSE else
                             "additional" if len(events) > 1 else "none")
        return row

    return transport.observe(command, summary, tree, device, build, exported, mirrored, window, reconcile)


def projection(items, command):
    require(type(items) is dict)
    stripped = {name: {k: v for k, v in row.items() if k not in EXTRA} for name, row in items.items()}
    result = transport.projection(stripped, command)
    for identity, name in ap.NAMES.items():
        raw, row = items[name], result[name]
        require(type(raw) is dict)
        state, marker = raw["trace"], raw["marker"]
        require(type(state) is str and state in TRACE and type(marker) is str)
        via = row["attribution"]
        positive = via in POSITIVE
        inspect = positive or via in {"marker_conflict", "inapplicable"}
        require((state == "unchecked") == (not inspect))
        if inspect:
            eligible = row["mirror"][0] == "verified" and (
                row["mirror"][1] == "verified" or via == "inapplicable")
            require(state in INVALID or (state != "unavailable") == eligible)
        row.update(marker=marker, trace=state)
        if positive:
            point = row["point"]
            require(marker in CLEAR and state not in INVALID)
            if marker in {"subset", "wrapper", "subset_wrapper"}:
                require(state == "verified" and row["comparison"] == ["same", "same"])
            if identity == ap.METRICS and point.startswith("insert_key_probe_"):
                require(marker != "cascade")
            if state == "verified":
                original, follow = raw["original"], raw["follow"]
                require(type(original) is str and original in origins(point))
                require(type(follow) is str and follow in {"none", "cleanup", "additional"})
                require(follow != "cleanup" or identity == ap.KEYCHAIN)
                if marker in {"subset", "subset_wrapper"}:
                    require(identity == ap.KEYCHAIN and original != "none" and follow != "none")
                if marker == "cascade":
                    require(follow != "none")
                if identity == ap.METRICS and point.startswith("insert_key_probe_"):
                    require(follow == "none")
                row.update(original=original, follow=follow)
        elif via == "marker_conflict":
            require(marker in VETO)
            require(marker != "trace_rejected" or state in INVALID)
            require(marker != "not_recorded" or state == "verified")
        else:
            require(marker == "unchecked")
        require(set(row) == set(raw))
    return result
