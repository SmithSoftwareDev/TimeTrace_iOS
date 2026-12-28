# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic UI result regression fixtures. No Apple software involved."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

from fixtures import ROOT
sys.path.insert(0, str(ROOT / "scripts"))
from ci_gate import verify_results
from ui_gate import expected_ui, validate_ui, TARGET


def fixture():
    names = sorted(expected_ui())
    cases = []
    for identity in names:
        _, suite, method = identity.split("/")
        cases.append(dict(nodeType="Test Case", name=method+"()", result="Passed",
                          nodeIdentifier=suite+"/"+method+"()",
                          nodeIdentifierURL="test://com.apple.xcode/TimeTrace/"+identity+"()"))
    suite = dict(nodeType="Test Suite", name=TARGET, result="Passed", children=cases)
    bundle = dict(nodeType="UI test bundle", name=TARGET, result="Passed", children=[suite])
    plan = dict(nodeType="Test Plan", name="TimeTraceUI", result="Passed", children=[bundle])
    summary = dict(result="Passed", totalTestCount=len(names), passedTests=len(names),
                   skippedTests=0, expectedFailures=0, failedTests=0, testFailures=[])
    return summary, dict(testNodes=[plan])


class UIContractTests(unittest.TestCase):
    def setUp(self):
        self.required = expected_ui()
        self.summary, self.tree = fixture()

    def test_ui_requires_every_reviewed_source_identity(self):
        self.assertEqual(len(self.required), 11)
        self.assertEqual(validate_ui(self.summary, self.tree, self.required), sorted(self.required))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "UI.swift"
            s = (ROOT / "UITests/TimeTraceUITests.swift").read_text()
            for change in (s.replace("func testPDF", "func removedPDF"),
                           s.replace("func testPDF", "func testExtra() {}\n    func testPDF"),
                           s.replace("func testJSONSelection", "func testPDFSelection")):
                p.write_text(change)
                with self.assertRaises(ValueError):
                    expected_ui(Path(t))

    def test_ui_and_unit_evidence_are_not_interchangeable(self):
        with self.assertRaises(ValueError):
            verify_results(self.tree, {n.replace(TARGET, "TimeTraceTests", 1) for n in self.required})
        for key, value in [("nodeType", "Unit test bundle"), ("name", "TimeTraceTests"),
                           ("nodeIdentifier", "Other"), ("nodeIdentifierURL", "test://x/Other")]:
            tree = copy.deepcopy(self.tree)
            tree["testNodes"][0]["children"][0][key] = value
            with self.assertRaises(ValueError):
                validate_ui(self.summary, tree, self.required)

    def test_reject_bad_summary_fields(self):
        for field in self.summary:
            for bad in (None, False, 1, 11.0, "11", "Failed", ["failure"]):
                value = dict(self.summary)
                if bad is None:
                    del value[field]
                else:
                    value[field] = bad
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    validate_ui(value, self.tree, self.required)

    def test_reject_invalid_plan_bundle_suite_and_children(self):
        for level in range(3):
            for patch in ({"result": "Failed"}, {"result": "Skipped"}, {"children": []},
                          {"children": {}}, {"name": "Other"}, {"nodeType": "Test Case"}):
                tree = copy.deepcopy(self.tree)
                n = tree["testNodes"][0]
                for _ in range(level):
                    n = n["children"][0]
                n.update(patch)
                with self.subTest(level=level, patch=patch), self.assertRaises(ValueError):
                    validate_ui(self.summary, tree, self.required)

    def test_reject_every_bad_leaf_and_inventory_change(self):
        for i in range(len(self.required)):
            for patch in ([{"result": x} for x in ("Failed", "Skipped", "Expected Failure", "Unknown", None)]
                          + [{"nodeIdentifier": "Other/testOther()"}, {"name": "testUnknown()"},
                             {"nodeIdentifierURL": "test://x/TimeTraceTests/Other/test()"},
                             {"nodeIdentifierURL": None}, {"children": [{}]}, "missing", "duplicate"]):
                tree = copy.deepcopy(self.tree)
                rows = tree["testNodes"][0]["children"][0]["children"][0]["children"]
                if patch == "missing":
                    del rows[i]
                elif patch == "duplicate":
                    rows.append(rows[i])
                else:
                    rows[i].update(patch)
                with self.subTest(i=i, patch=patch), self.assertRaises(ValueError):
                    validate_ui(self.summary, tree, self.required)
