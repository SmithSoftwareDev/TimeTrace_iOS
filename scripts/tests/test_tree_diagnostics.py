# SPDX-License-Identifier: AGPL-3.0-only
"""Adversarial synthetic structures. No native evidence or Apple tools."""
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_failure_evidence import controller, DEVICE, fe, MODEL, SENTINEL, views
from test_validation_script import current_summary, current_tree
import tree_diagnostics as td


def nodes(summary, tree):
    root = tree["testNodes"][0]
    bundle = root["children"][0]
    suite = bundle["children"][0]
    case = suite["children"][0]
    return root, bundle, suite, case, case["children"][0], summary["testFailures"][0]


def contradictions():
    # Each row selects a fresh, originally consistent pair of views.
    def change(index, key, value):
        return lambda s, t: nodes(s, t)[index].update({key: value})

    def add(index, row):
        return lambda s, t: nodes(s, t)[index]["children"].append(row)

    for n, level in enumerate(("plan", "bundle", "suite")):
        for field, key, value in (
                ("target", "targetName", SENTINEL), ("test_id", "testIdentifierString", SENTINEL),
                ("test_url", "testIdentifierURL", SENTINEL), ("test_name", "testName", SENTINEL),
                ("name", "name", SENTINEL), ("id", "nodeIdentifier", SENTINEL),
                ("url", "nodeIdentifierURL", SENTINEL), ("kind", "nodeType", SENTINEL),
                ("result", "result", False), ("children", "children", []),
                ("failure_rollup", "result", "Passed"), ("skip_rollup", "result", "Skipped")):
            yield level + "_" + field, change(n, key, value)
    yield "roots", lambda s, t: t.update(testNodes=[])
    yield "plan_outcome", change(0, "result", "Passed")
    yield "plan_object", lambda s, t: t.update(testNodes=[None])
    yield "bundle_count", add(0, {"result": "Passed"})
    yield "bundle_object", change(0, "children", [None])
    yield "suite_object", change(1, "children", [None])
    yield "suite_duplicate", lambda s, t: nodes(s, t)[1]["children"].append(nodes(s, t)[2])
    yield "case_object", add(2, None)
    yield "case_total", lambda s, t: nodes(s, t)[1]["children"][1]["children"].append(nodes(s, t)[3])
    yield "case_duplicate", lambda s, t: nodes(s, t)[2]["children"].append(nodes(s, t)[3])
    for field, key, value in (("kind", "nodeType", "Test Case Run"), ("result", "result", "Not Run"),
                              ("target", "targetName", SENTINEL), ("test_id", "testIdentifierString", SENTINEL),
                ("test_url", "testIdentifierURL", SENTINEL), ("test_name", "testName", SENTINEL),
                ("name", "name", SENTINEL), ("inventory", "name", SENTINEL + "()"),
                              ("details", "children", [None] * 33)):
        yield "case_" + field, change(3, key, value)
    for index, level in ((3, "case"), (4, "detail"), (5, "issue")):
        for field, key in (("id", "nodeIdentifier"), ("url", "nodeIdentifierURL"),
                           ("test_id", "testIdentifierString"), ("test_url", "testIdentifierURL"),
                           ("test_name", "testName")):
            yield level + "_" + field, change(index, key, SENTINEL)
        if level != "issue":
            yield level + "_target", change(index, "targetName", SENTINEL)
    yield "detail_parent", change(3, "result", "Passed")
    yield "detail_object", change(3, "children", [None])
    yield "detail_kind", change(4, "nodeType", "Test Failure")
    yield "detail_children", change(4, "children", [{}])
    yield "detail_result", change(4, "result", "Passed")
    yield "summary_target", lambda s, t: s.update(targetName=SENTINEL)
    yield "destination_target", lambda s, t: s["devicesAndConfigurations"][0].update(targetName=None)
    yield "tests_target", lambda s, t: t.update(targetName=SENTINEL)
    yield "view_counts", lambda s, t: t.update(failedTests=True)
    yield "view_failures", lambda s, t: t.update(testFailures=[])
    yield "issue_children", change(5, "children", [None])
    yield "issue_result", change(5, "result", "Skipped")
    yield "count_agreement", lambda s, t: s.update(passedTests=103, totalTestCount=104)

    def conflict(s, t):
        other = nodes(s, t)[2]["children"][1]
        nodes(s, t)[5].update(testIdentifierString=other["nodeIdentifier"], testName=other["name"])
    yield "identity_agreement", conflict


class StructuralTests(unittest.TestCase):
    def rejected(self, s, t):
        state = controller.Status()
        state.stage, state.simulator = "test_execution", "passed"
        state.failure = fe.reconcile("exit_65", s, t, DEVICE)
        report = state.blocked()
        self.assertEqual(report["result"], "blocked")
        review = report["tree_review"]
        self.assertEqual(report["test_failure"], dict(bundle="invalid", command="exit_65", reported="unknown",
                                                       rejected_at="tree_" + review["checks"][0][0]))
        text = json.dumps(report)
        self.assertLess(len(text), 1500)
        for private in (DEVICE, SENTINEL, "failureText", "failed_cases", "test://", "TimeTraceTests"):
            self.assertNotIn(private, text)
        return review

    def test_every_field_has_an_adverse_witness(self):
        # R4 rejects a top-level result conflict before tree examination.
        s, t = views()
        t["result"] = "Passed"
        self.assertEqual(fe.reconcile("exit_65", s, t, DEVICE).rejected_at, "result")
        review = td.examine(t, fe.contract()[1], (105, 104, 1, 0), s["testFailures"], outcome="Failed",
                            summary=s, destination=s["devicesAndConfigurations"][0])
        self.assertEqual(review.findings, (("view_result", "passed"),))
        covered = {"view_result"}
        for field, edit in contradictions():
            with self.subTest(field=field):
                s, t = views()
                edit(s, t)
                out = self.rejected(s, t)
                self.assertIn(field, {k for k, v in out["checks"]})
                covered.add(field)
        self.assertEqual(covered, td.FIELDS)

    def test_reason_vocabulary_is_reachable_and_closed(self):
        reasons = set()
        for _, edit in contradictions():
            s, t = views()
            edit(s, t)
            reasons.update(v for _, v in self.rejected(s, t)["checks"])
        for value in ("", "Expected Failure", "Passed", "Skipped", None, [], 5):
            s, t = views()
            nodes(s, t)[3]["result"] = value
            reasons.update(v for _, v in self.rejected(s, t)["checks"])
        for value in ("Test Activity", "Skip Message", "Test Case Run"):
            s, t = views()
            nodes(s, t)[4]["nodeType"] = value
            reasons.update(v for _, v in self.rejected(s, t)["checks"])
        for mode in ("missing", "parentheses", "encoded", "other_project", "different_case", "different_suite"):
            s, t = views()
            plan, _, suite, case, _, _ = nodes(s, t)
            if mode == "missing":
                del plan["name"]
            elif mode == "different_case":
                case["nodeIdentifier"] = suite["children"][1]["nodeIdentifier"]
            elif mode == "different_suite":
                case["nodeIdentifier"] = "LogTests"
            else:
                old = case["nodeIdentifierURL"]
                case["nodeIdentifierURL"] = {"parentheses": old + "()", "encoded": old[:-2] + "%28%29",
                                               "other_project": old.replace("/TimeTrace/", "/Synthetic/")}[mode]
            reasons.update(v for _, v in self.rejected(s, t)["checks"])
        self.assertEqual(reasons, td.REASONS)

    def test_schema_and_arithmetic_are_independent(self):
        s, t = views()
        p, _, suite, case, detail, issue = nodes(s, t)
        p.pop("name")
        case["nodeIdentifierURL"] = case["nodeIdentifierURL"][:-2]
        detail["nodeType"] = "Test Activity"
        out = self.rejected(s, t)
        self.assertEqual(out["checks"], [["plan_name", "absent"], ["case_url", "no_parentheses"],
                                         ["detail_kind", "test_activity"]])
        self.assertEqual((out["status_tally"], out["issue_keys"]), ("equal", "equal"))
        s.update(totalTestCount=104, passedTests=103)
        issue.update(testIdentifierString=suite["children"][1]["nodeIdentifier"])
        out = self.rejected(s, t)
        self.assertEqual((out["status_tally"], out["issue_keys"]), ("different", "different"))
        case["result"] = None
        out = self.rejected(s, t)
        self.assertEqual((out["status_tally"], out["issue_keys"]), ("unavailable", "unavailable"))

    def test_issue_alias_and_ambiguous_aggregation(self):
        s, t = views(3)
        _, _, suite, case, _, issue = nodes(s, t)
        s["testFailures"].append(dict(issue))
        self.assertEqual(fe.public(fe.reconcile("nonzero", s, t, DEVICE))["failed"], 3)
        issue["nodeIdentifier"] = suite["children"][1]["nodeIdentifier"]
        self.assertIn(["issue_id", "different_case"], self.rejected(s, t)["checks"])
        suite["children"][1] = case
        self.assertEqual(self.rejected(s, t)["issue_keys"], "unavailable")

    def test_skip_child_and_optional_detail_metadata(self):
        s, t = views()
        _, _, suite, case, detail, _ = nodes(s, t)
        detail.update(result="Failed", children=[], testIdentifierString=case["nodeIdentifier"],
                      nodeIdentifierURL=case["nodeIdentifierURL"], testName=case["name"])
        other = suite["children"][1]
        other.update(result="Skipped")
        s.update(skippedTests=1, passedTests=103)
        self.assertEqual(fe.public(fe.reconcile("exit_65", s, t, DEVICE))["skipped"], 1)
        other["children"] = [dict(nodeType="Skip Message", result="Skipped", name=SENTINEL)]
        self.assertEqual(self.rejected(s, t)["checks"][0], ["detail_parent", "skipped"])

    def test_more_is_explicit_and_no_values_can_be_smuggled(self):
        s, t = views()
        for row in nodes(s, t):
            row.update(nodeIdentifier=SENTINEL, nodeIdentifierURL=SENTINEL, name=SENTINEL, nodeType=SENTINEL)
        out = self.rejected(s, t)
        self.assertEqual((out["more"], len(out["checks"])), (True, 8))
        valid = td.Review((("plan_name", "absent"),), False, "equal", "equal")
        for bad in (valid._replace(findings=((SENTINEL, "empty"),)),
                    valid._replace(findings=(("plan_id", SENTINEL),)), valid._replace(findings=valid.findings * 2),
                    valid._replace(findings=()), valid._replace(more=1), valid._replace(more=True),
                    valid._replace(tally=SENTINEL), valid._replace(issues=SENTINEL)):
            with self.assertRaises(ValueError):
                td.projection(bad)
        with self.assertRaises(ValueError):
            fe.public(fe.Failure("exit_65", "invalid", rejected_at="tree_case_name", review=valid))

    def test_original_attribution_gate_remains_mandatory(self):
        s, t = views()
        del nodes(s, t)[3]["nodeIdentifierURL"]
        fake = td.Review((), False, "equal", "equal")
        with patch.object(td, "examine", return_value=fake):
            out = fe.public(fe.reconcile("exit_65", s, t, DEVICE))
        self.assertEqual(out, dict(command="exit_65", bundle="invalid", reported="unknown", rejected_at="contract"))
        with patch.object(td, "examine", side_effect=ValueError(SENTINEL)):
            out = fe.public(fe.reconcile("exit_65", s, t, DEVICE))
        self.assertEqual(out["rejected_at"], "inspection")
        with self.assertRaises(ValueError):
            fe.contract()[0].verify_results(t, fe.contract()[1])

    def test_zero_case_conflicts_are_never_launch_markers(self):
        s, t = views()
        issue = dict(targetName=td.TARGET, failureText="Failed to launch test host: " + SENTINEL)
        s.update(totalTestCount=0, passedTests=0, failedTests=0, testFailures=[issue])
        t["testNodes"] = []
        self.assertEqual(fe.reconcile("exit_65", s, t, DEVICE).reported, "host_launch")
        for row, key, value in ((s, "targetName", SENTINEL), (t, "targetName", SENTINEL),
                                (s["devicesAndConfigurations"][0], "targetName", SENTINEL),
                                (issue, "result", "Passed"), (issue, "children", [{}]),
                                (issue, "nodeIdentifier", SENTINEL), (t, "passedTests", True),
                                (t, "testFailures", [])):
            row[key] = value
            report = fe.public(fe.reconcile("exit_65", s, t, DEVICE))
            self.assertEqual((report["bundle"], report["reported"]), ("invalid", "unknown"))
            del row[key]

    def test_digest_bound_extra_veto_after_original_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "created").write_text(DEVICE)
            s = current_summary()
            s["devicesAndConfigurations"] = [dict(device=MODEL)]
            t = current_tree()
            def check():
                raw = [json.dumps(view).encode() for view in (s, t)]
                for label, body in zip(("summary", "tests"), raw):
                    (d / (label + ".json")).write_bytes(body)
                return fe.inspect_exports(d, replay_hashes=[hashlib.sha256(blob).hexdigest() for blob in raw])
            self.assertIsNone(check())
            for label, wrapper in (("summary_target", s), ("destination_target", s["devicesAndConfigurations"][0]),
                                   ("tests_target", t)):
                wrapper["targetName"] = SENTINEL
                self.assertEqual(check().findings, ((label, "conflict"),))
                wrapper["targetName"] = td.TARGET
                self.assertIsNone(check())
            t.update(result="Failed", passedTests=0, testFailures=[{}])
            leaf = t["testNodes"][0]["children"][0]["children"][0]["children"][0]
            leaf.update(testIdentifierString=SENTINEL)
            self.assertEqual(fe.contract()[0].verify_results(t, fe.contract()[1]), 105)
            state = controller.Status()
            state.stage, state.simulator = "raw_replay", "passed"
            state.export_review = check()
            self.assertEqual([key for key, _ in state.blocked()["tree_review"]["checks"]],
                             ["view_result", "view_counts", "view_failures", "case_test_id"])
            with self.assertRaises(ValueError):
                fe.inspect_exports(d, replay_hashes=["0" * 64] * 2)

    def test_supplemental_read_of_rejected_exports_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "private"
            d.mkdir()
            (d / "created").write_text(DEVICE)
            s = current_summary()
            s.update(devicesAndConfigurations=[dict(device=MODEL)])
            (d / "summary.json").write_text(json.dumps(s))
            t = current_tree()
            tree = d / "tests.json"
            tree.write_text(json.dumps(t))
            self.assertIsNone(fe.inspect_exports(d))
            t["testNodes"][0].update(nodeIdentifierURL=SENTINEL)
            tree.write_text(json.dumps(t))
            end = controller.PHASES.index("evidence_validation") + 1

            def failed(extra, code=1):
                (d / "stages").write_text("\n".join(controller.PHASES[:end] + extra) + "\n")
                state = controller.Status()
                error = subprocess.CalledProcessError(code, ["child"], stderr=SENTINEL)
                with patch.object(subprocess, "run", side_effect=error) as runner:
                    with self.assertRaises(subprocess.CalledProcessError) as caught:
                        controller.invoke([], d.parent, "Debug", "iPhone-15", "26.5", None, io.StringIO(), state)
                self.assertIs(caught.exception, error)
                runner.assert_called_once()
                report = state.blocked()
                self.assertEqual((report["stage"], report["result"]), ("evidence_validation", "blocked"))
                self.assertNotIn("test_failure", report)
                self.assertNotIn(SENTINEL, json.dumps(report))
                return report

            ok = ("cleanup_passed",)
            self.assertEqual(failed(ok)["tree_review"]["checks"], [["plan_url", "other_origin"]])
            self.assertNotIn("tree_review", failed(()))
            self.assertNotIn("tree_review", failed(ok, -9))
            (d / "test-command").write_text("exit_65")
            self.assertNotIn("tree_review", failed(ok))
            (d / "test-command").unlink()
            for raw in ('{"x":0,"x":1}', "{" + " " * fe.LIMIT, "{", "[]"):
                tree.write_text(raw)
                self.assertNotIn("tree_review", failed(ok))
            tree.unlink()
            tree.symlink_to(d / "summary.json")
            self.assertNotIn("tree_review", failed(ok))
