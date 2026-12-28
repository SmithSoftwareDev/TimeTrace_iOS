# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic evidence sent through the same parser used by simulator jobs."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

from fixtures import ROOT
from test_ui_gate import fixture as ui_fixture
from test_validation_script import CURRENT, current_summary, current_tree

sys.path.insert(0, str(ROOT / "scripts"))
from qualify_simulator import inspect_results


class EvidenceAgreementTests(unittest.TestCase):
    device = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.summary_path = Path(temp.name) / "summary.json"
        self.tree_path = Path(temp.name) / "tree.json"

    def fixture(self, suite):
        if suite == "unit":
            summary, tree = current_summary(), current_tree()
            # Provide complete positive evidence even when run on the old fixtures.
            for group in tree["testNodes"][0]["children"][0]["children"]:
                for leaf in group["children"]:
                    method = leaf["nodeIdentifier"]
                    leaf["name"] = method.split("/")[-1]
                    leaf["nodeIdentifierURL"] = "test://com.apple.xcode/TimeTrace/TimeTraceTests/" + method
        else:
            summary, tree = ui_fixture()
        dest = copy.deepcopy(summary)
        dest["device"] = dict(platform="iOS Simulator", deviceId=self.device,
                              deviceName="Synthetic private label", osVersion="17.0.0")
        summary["devicesAndConfigurations"] = [dest]
        return summary, tree

    def parse(self, suite, summary, tree):
        self.summary_path.write_text(json.dumps(summary), encoding="utf-8")
        self.tree_path.write_text(json.dumps(tree), encoding="utf-8")
        return inspect_results(self.summary_path, self.tree_path, suite, self.device, "17.0")

    def test_allowlisted_results_for_both_suites(self):
        for suite in ("unit", "ui"):
            with self.subTest(suite=suite):
                summary, tree = self.fixture(suite)
                report = self.parse(suite, summary, tree)
                expected = CURRENT if suite == "unit" else (ROOT / "scripts/ui-tests.txt").read_text().splitlines()
                self.assertEqual(report["results"], dict.fromkeys(expected, "Passed"))
                visible = json.dumps(report)
                for marker in (self.device, "Synthetic private label", str(self.summary_path)):
                    self.assertNotIn(marker, visible)

    def test_destination_cannot_disagree_with_global_counts(self):
        for suite in ("unit", "ui"):
            summary, tree = self.fixture(suite)
            for key, value in (("failedTests", 1), ("skippedTests", 1), ("passedTests", True),
                               ("expectedFailures", 1), ("totalTestCount", 0), ("passedTests", 0),
                               ("failedTests", False), ("passedTests", float(summary["passedTests"])),
                               ("skippedTests", None), ("expectedFailures", "0")):
                with self.subTest(suite=suite, field=key, value=value):
                    invalid = copy.deepcopy(summary)
                    invalid["devicesAndConfigurations"][0][key] = value
                    with self.assertRaises(ValueError):
                        self.parse(suite, invalid, tree)

    def test_destination_cannot_hide_failure_details(self):
        for suite in ("unit", "ui"):
            for key, value in (("testFailures", [{"message": "Synthetic failure"}]),
                               ("result", "Failed"), ("testFailures", None)):
                with self.subTest(suite=suite, field=key, value=value):
                    summary, tree = self.fixture(suite)
                    summary["devicesAndConfigurations"][0][key] = value
                    with self.assertRaises(ValueError):
                        self.parse(suite, summary, tree)

    def test_ancestry_cannot_contradict_its_children(self):
        for suite in ("unit", "ui"):
            for index, field, wrong in (
                (0, "name", "Unrelated"),
                (1, "nodeIdentifier", "OtherTests"),
                (1, "nodeIdentifierURL", "test://com.apple.xcode/TimeTrace/OtherTests"),
                (2, "nodeIdentifier", "OtherSuite"),
                (2, "nodeIdentifierURL", "test://com.apple.xcode/TimeTrace/OtherTests/OtherSuite"),
            ):
                with self.subTest(suite=suite, level=index, field=field):
                    summary, tree = self.fixture(suite)
                    node = tree["testNodes"][0]
                    for _ in range(index):
                        node = node["children"][0]
                    node[field] = wrong
                    with self.assertRaises(ValueError):
                        self.parse(suite, summary, tree)

    def test_leaf_name_and_complete_url_are_mandatory(self):
        for suite in ("unit", "ui"):
            for field in ("nodeIdentifierURL", "name"):
                with self.subTest(suite=suite, field=field):
                    summary, tree = self.fixture(suite)
                    leaf = tree["testNodes"][0]["children"][0]["children"][0]["children"][0]
                    del leaf[field]
                    with self.assertRaises(ValueError):
                        self.parse(suite, summary, tree)

    def test_leaf_url_is_bound_to_origin_project_and_method(self):
        for suite in ("unit", "ui"):
            summary, tree = self.fixture(suite)
            leaf = tree["testNodes"][0]["children"][0]["children"][0]["children"][0]
            url = leaf["nodeIdentifierURL"]
            for wrong in (url.replace("com.apple.xcode", "unrelated.invalid"), url + "?extra=1",
                          url + "#extra", url.replace("/TimeTrace/", "/Wrong/"),
                          url.replace("/TimeTrace/", "/Other/TimeTrace/"), url.replace("()", "%28%29"),
                          url.replace("com.apple.xcode", "com.apple.xcode:443")):
                with self.subTest(suite=suite, url=wrong):
                    leaf["nodeIdentifierURL"] = wrong
                    with self.assertRaises(ValueError):
                        self.parse(suite, summary, tree)

    def test_tree_destination_cannot_contradict_selected_simulator(self):
        for suite in ("unit", "ui"):
            summary, tree = self.fixture(suite)
            item = summary["devicesAndConfigurations"][0]["device"]
            tree["devices"] = [dict(item)]
            self.assertIn("results", self.parse(suite, summary, tree))
            for devices in ([], [item, item], [dict(item, platform="iOS")],
                            [dict(item, osVersion="17.1")], [dict(item, deviceId="1"*36)],
                            [dict(item, deviceId="AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAB")],
                            [None], True):
                tree["devices"] = devices
                with self.subTest(suite=suite, devices=devices), self.assertRaises(ValueError):
                    self.parse(suite, summary, tree)

    def test_plan_metadata_must_agree_with_the_expected_plan(self):
        for suite in ("unit", "ui"):
            summary, tree = self.fixture(suite)
            plan = tree["testNodes"][0]
            name = plan["name"]
            url = "test://com.apple.xcode/TimeTrace/" + name
            plan.update(nodeIdentifier=name, nodeIdentifierURL=url)
            self.assertIn("results", self.parse(suite, summary, tree))
            for key, valid in (("nodeIdentifier", name), ("nodeIdentifierURL", url)):
                for wrong in ("Other", valid + "/extra", "", False, None):
                    with self.subTest(suite=suite, key=key, wrong=wrong), self.assertRaises(ValueError):
                        plan[key] = wrong
                        self.parse(suite, summary, tree)
                    plan[key] = valid

    def test_optional_build_and_model_cannot_disagree(self):
        for suite in ("unit", "ui"):
            summary, tree = self.fixture(suite)
            device = summary["devicesAndConfigurations"][0]["device"]
            device.update(modelName="iPhone 15", osBuildNumber="21A123")
            tree["devices"] = [dict(device)]
            self.assertIn("results", self.parse(suite, summary, tree))
            for key in ("modelName", "osBuildNumber"):
                for value in ("Wrong", None, " ", 1):
                    tree["devices"] = [dict(device, **{key: value})]
                    with self.subTest(suite=suite, field=key, value=value), self.assertRaises(ValueError):
                        self.parse(suite, summary, tree)
                tree["devices"] = [dict(device)]
            self.parse(suite, summary, tree)
            for model, build in (("iPhone-15-Pro-Max", "21A123"), ("iPhone-15", "21B999")):
                with self.assertRaises(ValueError):
                    inspect_results(self.summary_path, self.tree_path, suite, self.device, "17.0", model, build)
