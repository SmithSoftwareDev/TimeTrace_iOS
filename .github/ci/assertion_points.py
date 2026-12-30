# SPDX-License-Identifier: AGPL-3.0-only
"""Optional failure annotations for two public tests. Never a result validator."""

import re

METRICS = "TimeTraceTests/LogTests/testNativeReopenTimelineAndWriteMetrics"
KEYCHAIN = "TimeTraceTests/LogTests/testRealKeychainDeviceOnlyItemsAndReopen"
NAMES = {METRICS: "metrics", KEYCHAIN: "keychain"}
STATUS = ("entitlement", "interaction", "unavailable", "auth", "parameter", "absent", "duplicate", "other")
READ = ("invalid", "other") + tuple("probe_" + s for s in STATUS + ("ok",))
ADD = ("other",) + tuple("probe_" + s for s in STATUS + ("ok", "cleanup"))
# Order controls the single disclosed point per method. This is diagnostic
# priority, not the order XCTest serialized issues or a claim about causation.
OPERATIONS = {
    KEYCHAIN: (("read_key", READ), ("read_marker", READ), ("insert_marker", ADD), ("insert_key", ADD),
               ("replace_marker", ("invalid", "inconsistent", "unavailable", "other")),
               ("duplicate", tuple(s for s in STATUS if s != "duplicate") + ("ok",)),
               ("dispose", tuple(s for s in STATUS if s != "absent"))),
    METRICS: (("insert_key", ADD), ("attributes", STATUS), ("read_key", READ),
              ("update", STATUS), ("reread", STATUS), ("delete", STATUS)),
}
ASSERTIONS = {
    KEYCHAIN: ("empty_key empty_marker initial_load key_present key_length initial_marker "
               "duplicate_accepted key_changed authenticated_save authenticated_reopen").split(),
    METRICS: ("warm_open warm_seed warm_zone warm_read warm_records warm_order warm_write warm_workload "
              "warm_reload warm_marker attribute_shape service account accessible sync sync_type readback "
              "wrong_class_fixture wrong_class_accepted wrong_class_error peak history_empty history_seed "
              "main_thread elapsed history_reopen history_zone history_order history_saveOne added_present "
              "added_message history_editOne edit_order history_deleteOne delete_records history_reload "
              "history_marker history_selected10 handoff export_cleanup timing_encode peak_encode").split(),
}


def vocabulary(identity):
    return tuple(op + "_" + status for op, statuses in OPERATIONS[identity]
                 for status in statuses) + tuple(ASSERTIONS[identity])


def projection(points, identities, counts, bundle):
    """Rebuild the entire optional field, binding each value to its failed method."""
    if (type(points) is not tuple or not 1 <= len(points) <= 2 or bundle != "full_failure"
            or counts != (105, 105 - len(identities), len(identities), 0)
            or not set(identities) <= NAMES.keys()):
        raise ValueError
    result = {}
    for pair in points:
        if type(pair) is not tuple or len(pair) != 2:
            raise ValueError
        method, point = pair
        if (type(method) is not str or method not in identities or NAMES[method] in result
                or type(point) is not str or point not in vocabulary(method)):
            raise ValueError
        result[NAMES[method]] = point
    return result


def assertion_prefix(code):
    if code in {"empty_key", "empty_marker"}:
        return "XCTAssertNil"
    if code in {"key_present", "warm_zone", "attribute_shape", "history_zone", "added_present"}:
        return "XCTUnwrap"
    if code in {"duplicate_accepted", "wrong_class_accepted"}:
        return "XCTAssertThrowsError"
    if code in {"main_thread", "sync_type", "handoff"} or code.startswith("dispose_"):
        return "XCTAssertTrue"
    if code in {"sync", "export_cleanup"}:
        return "XCTAssertFalse"
    if code == "elapsed":
        return "XCTAssertGreaterThan"
    if code in {"initial_load", "key_length", "initial_marker", "key_changed", "authenticated_reopen",
                "warm_records", "warm_order", "warm_reload", "warm_marker", "service", "account", "accessible",
                "readback", "wrong_class_fixture", "history_empty", "history_reopen", "history_order",
                "added_message", "edit_order", "delete_records", "history_reload", "history_marker"} or (
            code.startswith(("duplicate_", "attributes_", "update_", "reread_", "delete_"))):
        return "XCTAssertEqual"
    return None


def marker(text, identity, *, detail=False):
    if type(text) is not str or len(text) > 8192:
        raise ValueError
    if "TT8_" not in text:
        return set()
    if text.count("TT8_") != 1 or not text.isprintable():
        raise ValueError
    prefix, code = text.split("TT8_")
    if code not in vocabulary(identity):
        raise ValueError
    if detail:
        prefix = re.sub(r"^(?:[^:]*[/])?LogTests\.swift:[0-9]{1,6}: ", "", prefix)
    if not prefix:
        return {code}
    fail = ("", "failed - ", "failed: ", "XCTFail failed - ", "XCTFail failed: ")
    extra = {"wrong_class_error": "Wrong rejection - ",
             "warm_workload": "Authenticated workload did not complete - "}.get(code, "")
    if prefix in tuple(p + extra for p in fail) and (
            assertion_prefix(code) is None or code in {"initial_marker", "warm_marker", "history_marker"}):
        return {code}
    assertion = assertion_prefix(code)
    if not assertion:
        raise ValueError
    if re.fullmatch(assertion + r" failed(?:: .+)? - ", prefix):
        return {code}
    # Only assertions with a throwing autoclosure can carry an error prefix.
    if code in {"empty_key", "empty_marker", "initial_load", "key_present", "initial_marker",
                "key_changed", "authenticated_reopen", "warm_reload", "warm_marker", "readback",
                "history_empty", "history_reload", "history_marker"} and re.fullmatch(
                    assertion + r" threw error .+ - ", prefix):
        return {code}
    raise ValueError


def compatible(identity, tags):
    """Only project a single observation or a recognized cascade. No ordering assumptions."""
    def group(*ops):
        # For example, delete_records is a history equality check. Only
        # delete_<known Security status> belongs to the Keychain defer.
        return tags & {op + "_" + status for op, choices in OPERATIONS[identity] if op in ops
                       for status in choices}

    if len(tags) <= 1:
        return True
    if identity == KEYCHAIN:
        # A failed unwrap stops before the duplicate, save and reopen steps.
        # Disposal still runs during unwinding. Do not guess between observers.
        reads = group("read_key", "read_marker", "insert_key", "insert_marker", "replace_marker")
        if len(reads) > 1:
            return False
        body = tags - reads - group("dispose")
        if group("insert_key", "insert_marker"):
            return body <= {"initial_load", "key_present"}
        if body <= {"empty_key", "empty_marker", "initial_load", "key_present"}:
            return True
        if body <= {"initial_load", "initial_marker", "authenticated_save"}:
            return True
        if body <= {"key_changed", "authenticated_reopen"}:
            return True
        return len(tags - group("dispose")) == 1

    # A thrown insert precedes defer registration, all attribute checks and
    # history capture. A failed attribute unwrap still runs the deletion defer.
    warm = {"warm_records", "warm_order", "warm_read", "warm_write", "warm_workload", "warm_reload"}
    if group("insert_key"):
        return tags - warm == group("insert_key")
    body = tags - group("delete")
    if "attribute_shape" in tags or group("attributes"):
        return body <= group("attributes") | {"attribute_shape"}
    if body <= group("read_key") | {"accessible", "readback", "wrong_class_fixture"}:
        return True
    if body <= (group("update", "reread") |
                {"wrong_class_fixture", "wrong_class_accepted", "wrong_class_error"}):
        return not {"wrong_class_accepted", "wrong_class_error"} <= tags
    return tags <= warm or (len(body) == 1 and not body & {"warm_open", "warm_seed", "warm_zone", "warm_marker"})


def collect(issues, root, failed):
    """Called only after full two-view identity and result reconciliation.

    The summary binds each assertion to its verified issue. Cross-check any
    test-tree tags, which are optional across toolchains. Never use a tree-only
    tag. Unexpected or conflicting markers suppress the supplemental output.
    """
    summary = {identity: set() for identity in failed}
    tree = {identity: set() for identity in failed}
    for identity, issue in issues:
        summary[identity].update(marker(issue.get("failureText", ""), identity))
    for suite in root["children"][0]["children"]:
        for leaf in suite["children"]:
            if leaf["result"] != "Failed":
                continue
            identity = "TimeTraceTests/" + suite["name"] + "/" + leaf["name"][:-2]
            for row in leaf.get("children", []):
                detail = set()
                for key in ("name", "failureText"):
                    detail.update(marker(row.get(key, ""), identity, detail=True))
                if len(detail) > 1:
                    raise ValueError
                tree[identity].update(detail)
    selected = []
    for identity in sorted(failed):
        tags = summary[identity]
        if (tree[identity] and tree[identity] != tags) or not compatible(identity, tags):
            raise ValueError
        for op, statuses in OPERATIONS[identity]:
            if sum(op + "_" + outcome in tags for outcome in statuses) > 1:
                raise ValueError
        if tags:
            selected.append((identity, next(code for code in vocabulary(identity) if code in tags)))
    return tuple(selected)
