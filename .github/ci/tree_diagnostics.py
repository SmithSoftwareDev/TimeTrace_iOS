# SPDX-License-Identifier: AGPL-3.0-only
"""Failure-only structural observations. Nothing here can qualify a run."""
import json
from typing import NamedTuple

TARGET = "TimeTraceTests"
BASE = "test://com.apple.xcode/TimeTrace/"
RESULTS = ("Failed", "Passed", "Skipped")
MAX_FINDINGS = 8
ABSENT = object()
CONTAINERS = ("plan", "bundle", "suite")
FIELDS = {level + "_" + key for level in CONTAINERS for key in (
    "object", "name", "id", "url", "kind", "result", "children", "failure_rollup", "skip_rollup",
    "target", "test_id", "test_url", "test_name"
)} | {
    "summary_target", "destination_target", "tests_target", "roots", "plan_outcome", "bundle_count", "suite_duplicate",
    "case_object", "case_kind", "case_result", "case_name", "case_inventory",
    "case_total", "case_duplicate", "case_id", "case_url", "case_target",
    "case_test_id", "case_test_url", "case_test_name", "case_details",
    "detail_parent", "detail_object", "detail_kind", "detail_children", "detail_result",
    "detail_target", "detail_id", "detail_test_id", "detail_url", "detail_test_url", "detail_test_name",
    "issue_test_id", "issue_test_name", "issue_test_url", "issue_id", "issue_url", "issue_result",
    "count_agreement", "identity_agreement", "issue_children", "view_counts", "view_failures", "view_result",
}
REASONS = {
    "absent", "type", "empty", "multiple", "limit", "unexpected", "conflict", "repeated",
    "no_parentheses", "parentheses", "different_case", "different_suite", "other_project",
    "other_origin", "encoded", "different_path", "case_run", "test_failure", "test_activity",
    "skip_message", "not_run", "expected_failure", "passed", "skipped", "failed",
}


class Review(NamedTuple):
    findings: tuple
    more: bool
    tally: str
    issues: str


def projection(review):
    """Rebuild a closed, bounded grammar at the public output boundary."""
    if (type(review) is not Review or type(review.findings) is not tuple
            or not 1 <= len(review.findings) <= MAX_FINDINGS
            or type(review.more) is not bool or (review.more and len(review.findings) != MAX_FINDINGS)
            or type(review.tally) is not str or review.tally not in ("equal", "different", "unavailable")
            or type(review.issues) is not str or review.issues not in ("equal", "different", "unavailable", "none")):
        raise ValueError
    rows = []
    for pair in review.findings:
        if (type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
                or type(pair[1]) is not str or pair[0] not in FIELDS or pair[1] not in REASONS
                or pair in rows):
            raise ValueError
        rows.append(pair)
    return dict(checks=[list(p) for p in rows], more=review.more,
                status_tally=review.tally, issue_keys=review.issues)


def mismatch(value, fallback="unexpected"):
    if value is ABSENT:
        return "absent"
    if type(value) is not str:
        return "type"
    return fallback if value else "empty"


def result_reason(value):
    return {"Passed": "passed", "Failed": "failed", "Skipped": "skipped",
            "Not Run": "not_run", "Expected Failure": "expected_failure"}.get(
                value, mismatch(value)) if type(value) is str else mismatch(value)


def alternate(value, canonical, expected):
    """Only describe spelling differences. Never normalize an input to accept it."""
    if value == canonical.removesuffix("()") and value != canonical:
        return "no_parentheses"
    if value == canonical + "()":
        return "parentheses"
    if type(value) is str:
        key = value.removesuffix("()")
        if TARGET + "/" + key == canonical.removesuffix("()"):
            return "different_path"
        if key in expected or TARGET + "/" + key in expected:
            return "different_case"
        if key in ("LogTests", "ExportTests", TARGET + "/LogTests", TARGET + "/ExportTests"):
            return "different_suite"
    return mismatch(value, "different_path")


def url_reason(value, suffix, expected):
    if type(value) is not str or not value:
        return mismatch(value)
    if not value.startswith("test://com.apple.xcode/"):
        return "other_origin"
    if "%" in value:
        return "encoded"
    if not value.startswith(BASE):
        return "other_project"
    return alternate(value[len(BASE):], suffix, expected)


def target_conflicts(summary, destination, tree):
    # Optional metadata cannot override the one reviewed unit target.
    for field, row in (("summary_target", summary), ("destination_target", destination), ("tests_target", tree)):
        if "targetName" in row and row["targetName"] != TARGET:
            yield field, mismatch(row["targetName"], "conflict")


def method_url(value, key):
    # key comes from the independent case name or issue identifier, never the URL.
    return value in (BASE + key, BASE + key + "()")


def same_issues(view, issues, expected):
    """Retain exact ordered JSON agreement except for proven method URLs."""
    if type(view) is not list or len(view) != len(issues):
        return False
    for row, issue in zip(view, issues):
        if type(row) is not dict or set(row) != set(issue):
            return False
        copy = dict(row)
        for field in ("testIdentifierURL", "nodeIdentifierURL"):
            if field not in row or row[field] == issue[field]:
                continue
            name = issue.get("testIdentifierString")
            if type(name) is not str:
                return False
            key = name.removesuffix("()")
            if key.count("/") == 1:
                key = TARGET + "/" + key
            if key not in expected or not method_url(row[field], key) or not method_url(issue[field], key):
                return False
            copy[field] = issue[field]
        if json.dumps(copy, sort_keys=True) != json.dumps(issue, sort_keys=True):
            return False
    return True


def examine(tree, expected, counts, issues, *, outcome, summary, destination):
    """Compare leaf status totals and issue keys separately from structural checks.

    Equality of those projections establishes neither provenance nor acceptance.
    Traversal has fixed depth. No recursion through unknown nodes or attachments.
    """
    findings = []
    more = False
    complete = True
    keys_known = True
    statuses = []
    keys = set()
    failed = set()
    suites = set()
    seen = 0

    def flag(field, reason):
        nonlocal more
        if (field, reason) not in findings:
            if len(findings) < MAX_FINDINGS:
                findings.append((field, reason))
            else:
                more = True

    def vector(value, field, maximum, minimum=0):
        if type(value) is not list:
            flag(field, "absent" if value is ABSENT else "type")
        elif len(value) < minimum:
            flag(field, "empty")
        elif len(value) > maximum:
            flag(field, "multiple" if maximum == 1 else "limit")
        else:
            return value
        return None

    def literal(node, key, accepted, field, optional=False):
        if optional and key not in node:
            return
        value = node.get(key, ABSENT)
        if value not in accepted:
            flag(field, mismatch(value, "conflict"))

    def url(node, key, suffix, field, required=False):
        value = node.get(key, ABSENT)
        if (required or key in node) and value != BASE + suffix:
            flag(field, url_reason(value, suffix, expected))

    def case_url(node, field, key, label, required=False):
        value = node.get(field, ABSENT)
        if (required or field in node) and not method_url(value, key):
            flag(label, url_reason(value, key + "()", expected))

    def identity(node, key, canonical, field, required=False):
        if not required and key not in node:
            return
        value = node.get(key, ABSENT)
        if type(value) is not str or value.removesuffix("()") not in (canonical, canonical.split("/", 1)[1]):
            flag(field, alternate(value, canonical, expected))

    def kind_result(node, level, kind):
        value = node.get("nodeType", ABSENT)
        if value != kind:
            known = {"Test Case Run": "case_run", "Test Activity": "test_activity",
                     "Test Failure": "test_failure", "Skip Message": "skip_message"}
            flag(level + "_kind", known.get(value, mismatch(value)) if type(value) is str else mismatch(value))
        result = node.get("result", "Failed" if level == "detail" else ABSENT)
        if result not in RESULTS:
            flag(level + "_result", result_reason(result))
        return result

    def container(node, level, kind):
        nonlocal complete
        result = kind_result(node, level, kind)
        if level == "plan" and result in RESULTS and result != outcome:
            flag("plan_outcome", result_reason(result))
        literal(node, "targetName", (TARGET,), level + "_target", True)
        # Method aliases have no reviewed interpretation on ancestors.
        for key, suffix in (("testIdentifierString", "_test_id"), ("testIdentifierURL", "_test_url"),
                            ("testName", "_test_name")):
            if key in node:
                flag(level + suffix, "unexpected")
        rows = vector(node.get("children", ABSENT), level + "_children", 105, 1)
        if rows is None:
            complete = False
            return []
        values = [r.get("result") if type(r) is dict else None for r in rows]
        if result in RESULTS and all(v in RESULTS for v in values):
            if (result == "Failed") != ("Failed" in values):
                flag(level + "_failure_rollup", result_reason(result))
            if (result == "Skipped") != all(v == "Skipped" for v in values):
                flag(level + "_skip_rollup", result_reason(result))
        return rows

    def aliases(node, level, key):
        literal(node, "targetName", (TARGET,), level + "_target", True)
        identity(node, "testIdentifierString", key, level + "_test_id")
        case_url(node, "testIdentifierURL", key, level + "_test_url")
        literal(node, "testName", (key.split("/")[-1] + "()",), level + "_test_name", True)

    def leaf(node, suite):
        nonlocal complete, keys_known
        if type(node) is not dict:
            flag("case_object", "type")
            complete = False
            return
        status = kind_result(node, "case", "Test Case")
        if status in RESULTS and node.get("nodeType") == "Test Case":
            statuses.append(status)
        else:
            complete = False
        name = node.get("name", ABSENT)
        key = None
        if type(name) is not str or not name.endswith("()"):
            flag("case_name", mismatch(name, "no_parentheses"))
        elif suite is not None:
            candidate = suite + "/" + name[:-2]
            if candidate not in expected:
                flag("case_inventory", "unexpected")
            else:
                key = candidate
        if key is None:
            keys_known = False
        else:
            if key in keys:
                flag("case_duplicate", "repeated")
                keys_known = False
            keys.add(key)
            if status == "Failed":
                failed.add(key)
            identity(node, "nodeIdentifier", key, "case_id", True)
            case_url(node, "nodeIdentifierURL", key, "case_url", True)
            aliases(node, "case", key)
        details = vector(node.get("children", []), "case_details", 32)
        for detail in details or ():
            if status != "Failed":
                flag("detail_parent", result_reason(status))
            if type(detail) is not dict:
                flag("detail_object", "type")
                continue
            # A missing detail result is allowed. A supplied result must agree.
            kind_result(detail, "detail", "Failure Message")
            if detail.get("result", "Failed") in ("Passed", "Skipped"):
                flag("detail_result", result_reason(detail["result"]))
            if detail.get("children", []) != []:
                flag("detail_children", "unexpected" if type(detail["children"]) is list else "type")
            if key is not None:
                identity(detail, "nodeIdentifier", key, "detail_id")
                case_url(detail, "nodeIdentifierURL", key, "detail_url")
                aliases(detail, "detail", key)

    def walk():
        nonlocal complete, seen, keys_known
        roots = vector(tree.get("testNodes", ABSENT), "roots", 1, 1)
        if not roots:
            complete = False
            return
        plan = roots[0]
        if type(plan) is not dict:
            flag("plan_object", "type")
            complete = False
            return
        literal(plan, "name", ("TimeTrace",), "plan_name")
        literal(plan, "nodeIdentifier", ("TimeTrace",), "plan_id", True)
        url(plan, "nodeIdentifierURL", "TimeTrace", "plan_url")
        bundles = container(plan, "plan", "Test Plan")
        if len(bundles) != 1:
            if bundles:
                flag("bundle_count", "multiple")
            complete = False
            return
        bundle = bundles[0]
        if type(bundle) is not dict:
            flag("bundle_object", "type")
            complete = False
            return
        literal(bundle, "name", (TARGET, TARGET + ".xctest"), "bundle_name")
        literal(bundle, "nodeIdentifier", (TARGET,), "bundle_id", True)
        url(bundle, "nodeIdentifierURL", TARGET, "bundle_url")
        for suite in container(bundle, "bundle", "Unit test bundle"):
            if type(suite) is not dict:
                flag("suite_object", "type")
                complete = False
                continue
            name = suite.get("name", ABSENT)
            prefix = None
            if name not in ("LogTests", "ExportTests"):
                flag("suite_name", mismatch(name))
                keys_known = False
            else:
                if name in suites:
                    flag("suite_duplicate", "repeated")
                    keys_known = False
                suites.add(name)
                prefix = TARGET + "/" + name
                literal(suite, "nodeIdentifier", (name, prefix), "suite_id", True)
                url(suite, "nodeIdentifierURL", prefix, "suite_url")
            for case in container(suite, "suite", "Test Suite"):
                if seen >= 105:
                    flag("case_total", "limit")
                    complete = False
                    return
                seen += 1
                leaf(case, prefix)

    for field, reason in target_conflicts(summary, destination, tree):
        flag(field, reason)
    if tree.get("result", outcome) != outcome:
        flag("view_result", result_reason(tree["result"]))
    fields = ("totalTestCount", "passedTests", "failedTests", "skippedTests", "expectedFailures")
    for key, value in zip(fields, counts + (0,)):
        if key in tree and (type(tree[key]) is not int or tree[key] != value):
            flag("view_counts", "conflict")
    if "testFailures" in tree and not same_issues(tree["testFailures"], issues, expected):
        flag("view_failures", "conflict")
    walk()
    tally = "unavailable"
    if complete:
        actual = (len(statuses), statuses.count("Passed"), statuses.count("Failed"), statuses.count("Skipped"))
        tally = "equal" if actual == counts else "different"
        if tally == "different":
            flag("count_agreement", "conflict")
    reported = set()
    for issue in issues:
        if issue.get("children", []) != []:
            flag("issue_children", "unexpected")
        value = issue.get("testIdentifierString", ABSENT)
        key = value.removesuffix("()") if type(value) is str else ""
        if key.count("/") == 1:
            key = TARGET + "/" + key
        if key not in expected:
            flag("issue_test_id", mismatch(value))
            keys_known = False
            continue
        reported.add(key)
        _, suite, bare = key.split("/")
        method = bare + "()"
        literal(issue, "testName", (method, bare, suite + "." + method, suite + "/" + method),
                "issue_test_name", True)
        case_url(issue, "testIdentifierURL", key, "issue_test_url")
        identity(issue, "nodeIdentifier", key, "issue_id")
        case_url(issue, "nodeIdentifierURL", key, "issue_url")
        if issue.get("result", "Failed") != "Failed":
            flag("issue_result", result_reason(issue["result"]))
    relation = "none" if not issues else "unavailable"
    if issues and complete and keys_known:
        relation = "equal" if failed == reported else "different"
        if relation == "different":
            flag("identity_agreement", "conflict")
    return Review(tuple(findings), more, tally, relation)
