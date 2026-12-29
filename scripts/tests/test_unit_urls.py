# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic JSON only. These tests do not execute XCTest or read real results."""
import copy
import hashlib
import itertools
import json
from pathlib import Path
import tempfile
import unittest

from test_failure_evidence import controller, DEVICE, fe, MODEL, SENTINEL, views
from test_tree_diagnostics import nodes
from test_ui_gate import fixture as ui_fixture, expected_ui, validate_ui
from test_validation_script import current_summary, current_tree
import native_evidence as native
from qualify_simulator import inspect_results

ORIGIN = "test://com.apple.xcode/TimeTrace/"
URLS = ("nodeIdentifierURL", "testIdentifierURL")


def invalid(bare):
    yield from (None, False, 1, [], {}, "", " " + bare, bare + " ", bare + "\n",
                "test://" + SENTINEL + "/" + bare, bare + "?x", bare + "#fragment",
                bare + "/", bare + "(", bare + ")", bare + "()()", bare + "( )",
                bare + "%28%29", bare.replace("test://", "TEST://"), bare.replace("://", ":///"),
                bare.replace("xcode/", "xcode:443/"), bare.replace("com.apple", "com.example"),
                bare.replace("/TimeTrace/", "/TimeTraceUI/"), bare.replace("Tests/", "Tests%2F", 1),
                bare.replace("/TimeTraceTests/", "/Other/"), bare.replace("/TimeTraceTests/", "/"),
                bare.replace("/ExportTests/", "/LogTests/"), bare + "Other", bare + "\x00",
                bare.replace("/TimeTrace/", "/TimeTrace/../TimeTrace/"))


def passing():
    summary = current_summary()
    summary["devicesAndConfigurations"] = [dict(device=MODEL.copy())]
    tree = current_tree()
    tree["devices"] = [MODEL.copy()]
    return summary, tree


def cases(tree):
    for suite in tree["testNodes"][0]["children"][0]["children"]:
        yield from suite["children"]


class UnitURLTests(unittest.TestCase):
    def blocked(self, summary, tree):
        state = controller.Status()
        state.stage = "test_execution"
        state.simulator = state.scratch = "passed"
        state.failure = fe.reconcile("exit_65", summary, tree, DEVICE)
        output = state.blocked()
        self.assertEqual(output["result"], "blocked")
        self.assertEqual(output["test_failure"]["command"], "exit_65")
        for token in (SENTINEL, ORIGIN, DEVICE, "failureText", "xcresult"):
            self.assertNotIn(token, json.dumps(output))
        return output

    def rejected(self, summary, tree):
        item = self.blocked(summary, tree)["test_failure"]
        self.assertEqual((item["bundle"], item["reported"]), ("invalid", "unknown"))
        self.assertFalse({"observed", "failed", "failed_cases"} & item.keys())

    def test_observed_categories_and_parenthesized_controls(self):
        for leaf, issue in itertools.product(("", "()"), repeat=2):
            s, t = views()
            _, _, _, case, _, row = nodes(s, t)
            bare = case["nodeIdentifierURL"][:-2]
            case["nodeIdentifierURL"] = bare + leaf
            row["testIdentifierURL"] = bare + issue
            out = self.blocked(s, t)
            self.assertNotIn("tree_review", out)
            self.assertEqual(out["test_failure"]["bundle"], "full_failure")
            self.assertEqual(out["test_failure"]["failed_cases"], [bare[len(ORIGIN):]])
            self.assertEqual(out["test_failure"]["failed"], 1)

    def test_all_six_method_fields_allow_only_independently_bound_spellings(self):
        for endings in itertools.product(("", "()"), repeat=6):
            s, t = views()
            _, _, _, case, detail, issue = nodes(s, t)
            bare = case["nodeIdentifierURL"][:-2]
            for (row, field), ending in zip(itertools.product((case, detail, issue), URLS), endings):
                row[field] = bare + ending
            item = self.blocked(s, t)["test_failure"]
            self.assertEqual(item["bundle"], "full_failure")
            self.assertEqual(item["failed_cases"], [bare[len(ORIGIN):]])

    def test_wrong_member_encoded_malformed_and_ambiguous_fields(self):
        s, t = views(1, True)
        _, _, suite, case, detail, issue = nodes(s, t)
        bare = case["nodeIdentifierURL"][:-2]
        other = suite["children"][1]["nodeIdentifierURL"]
        for row, field in itertools.product((case, detail, issue), URLS):
            row[field] = bare
        for row, field in itertools.product((case, detail, issue), URLS):
            for value in (*invalid(bare), other, other[:-2]):
                row[field] = value
                self.rejected(s, t)
            row[field] = bare
        del case["nodeIdentifierURL"]
        self.rejected(s, t)

    def test_duplicate_views_differ_only_in_same_method_url(self):
        s, t = views(2)
        for case, issue in zip(cases(t), s["testFailures"]):
            issue["testIdentifierURL"] = case["nodeIdentifierURL"][:-2]
            issue["nodeIdentifierURL"] = case["nodeIdentifierURL"]
        for view in (t, s["devicesAndConfigurations"][0]):
            rows = copy.deepcopy(s["testFailures"])
            view["testFailures"] = rows
            for row in rows:
                row["testIdentifierURL"], row["nodeIdentifierURL"] = row["nodeIdentifierURL"], row["testIdentifierURL"]
            self.assertEqual(self.blocked(s, t)["test_failure"]["failed"], 2)
            for field in ("testIdentifierURL", "nodeIdentifierURL", "testIdentifierString", "testName", "failureText"):
                old = rows[0][field]
                rows[0][field] = SENTINEL if field == "failureText" else rows[1][field]
                self.rejected(s, t)
                rows[0][field] = old
            rows[0].pop("testIdentifierURL")
            self.rejected(s, t)
            del view["testFailures"]

    def test_bare_control_does_not_hide_other_failures(self):
        s, t = views()
        plan, _, _, case, detail, issue = nodes(s, t)
        issue["testIdentifierURL"] = case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
        plan.pop("name")
        detail["nodeType"] = "Test Activity"
        self.assertEqual(self.blocked(s, t)["tree_review"]["checks"],
                         [["plan_name", "absent"], ["detail_kind", "test_activity"]])

    def test_bad_identity_or_totals_never_acquire_names(self):
        for defect in ("id", "issue_set", "duplicate", "missing", "totals", "runtime", "config", "rollup"):
            s, t = views()
            plan, _, suite, case, _, issue = nodes(s, t)
            other = suite["children"][1]
            issue["testIdentifierURL"] = case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
            if defect == "id":
                case["nodeIdentifier"] = other["nodeIdentifier"]
            if defect == "issue_set":
                issue.update(testIdentifierString=other["nodeIdentifier"], testName=other["name"],
                             testIdentifierURL=other["nodeIdentifierURL"])
            if defect == "duplicate":
                suite["children"][1] = copy.deepcopy(case)
            if defect == "missing":
                suite["children"].pop()
            if defect == "totals":
                s["failedTests"] += 1
            if defect == "runtime":
                t["devices"][0]["osVersion"] = "17.0"
            if defect == "config":
                s["testPlanConfiguration"] = dict(configurationId="a", configurationName="one")
                t["testPlanConfiguration"] = dict(configurationId="b", configurationName="one")
            if defect == "rollup":
                plan["result"] = "Passed"
            self.rejected(s, t)

    def test_success_child_and_independent_export_veto(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "created").write_text(DEVICE)
            paths = [folder / name for name in ("summary.json", "tests.json")]
            for mode in ("existing", "bare", "mixed"):
                s, t = passing()
                for index, case in enumerate(cases(t)):
                    url = case["nodeIdentifierURL"]
                    if mode == "bare" or (mode == "mixed" and index % 2):
                        case["nodeIdentifierURL"] = url[:-2]
                    case["testIdentifierURL"] = url if index % 2 else url[:-2]
                for path, obj in zip(paths, (s, t)):
                    path.write_text(json.dumps(obj))
                observed = inspect_results(*paths, "unit", DEVICE, "26.5", "iPhone-15")
                hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
                self.assertEqual(observed["raw_sha256"], hashes)
                self.assertEqual(set(observed["results"]), fe.contract()[1])
                self.assertIsNone(fe.inspect_exports(folder, replay_hashes=hashes))
                with self.assertRaises(ValueError):
                    fe.inspect_exports(folder, replay_hashes=hashes[::-1])
                self.rejected(s, t)

    def test_success_reader_rejects_foreign_urls_and_missing_primary(self):
        gate, names = fe.contract()
        s, t = passing()
        leaf, other = list(cases(t))[:2]
        bare = leaf["nodeIdentifierURL"][:-2]
        leaf["nodeIdentifierURL"] = bare
        for field in URLS:
            for bad in (*invalid(bare), other["nodeIdentifierURL"], other["nodeIdentifierURL"][:-2]):
                leaf[field] = bad
                with self.assertRaises(ValueError):
                    gate.verify_unit_run(s, t, names)
            leaf[field] = bare
        del leaf["nodeIdentifierURL"]
        with self.assertRaises(ValueError):
            gate.verify_unit_run(s, t, names)

    def test_success_reader_rejects_contrary_aliases_counts_and_containers(self):
        gate, names = fe.contract()
        s, t = passing()
        plan = t["testNodes"][0]
        suite = plan["children"][0]["children"][0]
        case, other = list(cases(t))[:2]
        case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
        for row, field, value in ((case, "testIdentifierString", other["nodeIdentifier"]),
                                  (case, "testName", other["name"]), (case, "targetName", SENTINEL),
                                  (plan, "nodeIdentifierURL", ORIGIN + "TimeTrace()"),
                                  (suite, "nodeIdentifierURL", ORIGIN + "TimeTraceTests/" + suite["name"] + "()"),
                                  (suite, "testIdentifierURL", case["nodeIdentifierURL"]),
                                  (t, "result", "Failed"), (t, "failedTests", False),
                                  (t, "testFailures", [{}]), (t, "passedTests", 104)):
            row[field] = value
            with self.assertRaises(ValueError):
                gate.verify_unit_run(s, t, names)
            del row[field]
        for replacement in ([case], []):
            invalid_tree = copy.deepcopy(t)
            invalid_tree["testNodes"][0]["children"][0]["children"][0]["children"][1:2] = replacement
            with self.assertRaises(ValueError):
                gate.verify_unit_run(s, invalid_tree, names)

    def test_timing_manifest_url_and_identifier_are_bound_separately(self):
        uri = ORIGIN + "TimeTraceTests/" + native.TIMING
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "value.json").write_text("{}")
            row = dict(testIdentifier=native.TIMING, attachments=[
                dict(suggestedHumanReadableName="TimeTraceHistoryMilliseconds", exportedFileName="value.json")])

            def read():
                (folder / "manifest.json").write_text(json.dumps([row]))
                return native.attachment(folder, "TimeTraceHistoryMilliseconds")[0]

            for a, b in itertools.product((uri, uri[:-2]), repeat=2):
                row.update(testIdentifierURL=a, nodeIdentifierURL=b)
                self.assertEqual(read(), {})
            for field in URLS:
                for bad in (uri + "()", uri[:-2] + "%28%29", uri.replace("/LogTests/", "/ExportTests/"), None):
                    row[field] = bad
                    with self.assertRaises(ValueError):
                        read()
                row[field] = uri
            for field in ("testIdentifierString", "testName", "targetName", "nodeIdentifier"):
                row[field] = SENTINEL
                with self.assertRaises(ValueError):
                    read()
                del row[field]
            row["testIdentifier"] = native.TIMING[:-2]
            with self.assertRaises(ValueError):
                read()

    def test_secondary_conflict_rejected_before_and_after_replay(self):
        s, t = passing()
        case, other = list(cases(t))[:2]
        case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
        case["testName"] = other["name"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "created").write_text(DEVICE)
            paths = [folder / name for name in ("summary.json", "tests.json")]
            for path, obj in zip(paths, (s, t)):
                path.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):
                inspect_results(*paths, "unit", DEVICE, "26.5", "iPhone-15")
            hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
            for receipt in (None, hashes):
                review = fe.inspect_exports(folder, replay_hashes=receipt)
                self.assertEqual(review.findings, (("case_test_name", "conflict"),))

    def test_ui_contract_is_unchanged(self):
        s, t = ui_fixture()
        case = next(cases(t))
        case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
        with self.assertRaises(ValueError):
            validate_ui(s, t, expected_ui())
