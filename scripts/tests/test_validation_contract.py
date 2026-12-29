# SPDX-License-Identifier: AGPL-3.0-only
"""Regression cases for the portable validation contract. All data is synthetic."""
import hashlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from fixtures import BASELINE, ROOT, baseline_tree, case, summary

sys.path.insert(0, str(ROOT / "scripts"))
from ci_gate import choose_destination, expected_tests, read_evidence, verify_results, verify_summary


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sources = Path(temporary.name) / "Tests"
        shutil.copytree(ROOT / "Tests", self.sources)

    def test_raw_strings_do_not_hide_following_methods(self):
        from ci_gate import discover_tests
        with tempfile.TemporaryDirectory() as temporary:
            p = Path(temporary)
            (p / "One.swift").write_text(
                'final class One: XCTestCase {\n'
                '    let literal = #"{"a":"\\\"hi\\\"","b":"func testFalse()"}"#\n'
                '    func testFirst() {}\n'
                '    let other = ##"""\\n func testGhost() {} \\n"""##\n'
                '    /* outer /* nested */ func testHidden() {} */\n'
                '    let text = "value \\(call("func testPhantom()"))"\n'
                '    func testSecond() {}\n}\n')
            self.assertEqual(discover_tests(p), {"TimeTraceTests/One/testFirst",
                                                 "TimeTraceTests/One/testSecond"})

    def test_unclosed_literals_or_nested_comments_block_validation(self):
        from ci_gate import declarations
        for text in ['let x = #"unfinished"', '/* /* closed */', 'let y = "a \\(f()']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                declarations(text)

    def test_reviewed_unit_manifest_matches_discovery(self):
        from test_validation_script import CURRENT
        # Preserve every pre-optimization identity independently of discovery.
        original = ("\n".join(sorted(CURRENT[:87])) + "\n").encode()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "7831d6ec8a0ba08f6526791e71852631d97ad9bab19fbaa9215c7995a5d76a05")
        optimized = ("\n".join(sorted(CURRENT[:91])) + "\n").encode()
        self.assertEqual(hashlib.sha256(optimized).hexdigest(),
                         "edc488a76b9e897d00c0884e2e2cee08c2acd054eadbed310ecf6eb5f17d58ca")
        previous = ("\n".join(sorted(CURRENT[:95])) + "\n").encode()
        self.assertEqual(hashlib.sha256(previous).hexdigest(),
                         "4ccf3d70b32a0af74cd0902240012339d4f6745739ab6ea075c4d8248e7a2b46")
        published = ("\n".join(sorted(CURRENT[:99])) + "\n").encode()
        self.assertEqual(hashlib.sha256(published).hexdigest(),
                         "1a6a325b404b3ed655cd28b972d8f670515fd32edcb9f3fedb4a99e8d25e29a7")
        self.assertEqual(len(CURRENT), 105)
        self.assertEqual(len(set(CURRENT)), len(CURRENT))
        self.assertEqual(expected_tests(ROOT / "Tests"), set(CURRENT))

    def test_nested_export_suite_preserves_all_original_cases(self):
        subfolder = self.sources / "nested" / "exports"
        subfolder.mkdir(parents=True)
        (self.sources / "ExportTests.swift").rename(subfolder / "ExportTests.swift")
        inventory = expected_tests(self.sources)
        self.assertEqual(len(BASELINE), 21)
        self.assertTrue(set(BASELINE).issubset(inventory))
        reduced = baseline_tree()
        suites = reduced["testNodes"][0]["children"][0]["children"]
        suites[:] = [s for s in suites if s["name"] == "LogTests"]
        with self.assertRaises(ValueError):
            verify_results(reduced, inventory)

    def test_renamed_baseline_method_cannot_hide_behind_another_test(self):
        path = self.sources / "LogTests.swift"
        source = path.read_text().replace("func testMessageRules(", "func testReplacement(")
        path.write_text(source + "\n// func testMessageRules() {}\n")
        with self.assertRaises(ValueError):
            expected_tests(self.sources)

    def test_removed_suite_rejected_before_result_comparison(self):
        (self.sources / "ExportTests.swift").rename(self.sources / "excluded.txt")
        with self.assertRaises(ValueError):
            expected_tests(self.sources)

    def test_new_nested_suite_is_also_mandatory(self):
        nested = self.sources / "Future"
        nested.mkdir()
        (nested / "Extra.swift").write_text(
            "final class Extra: XCTestCase { @MainActor func testMessageRules() async throws {} }")
        expected = expected_tests(self.sources)
        self.assertIn("TimeTraceTests/Extra/testMessageRules", expected)
        with self.assertRaises(ValueError):
            verify_results(baseline_tree(), expected)

    def test_damaged_baseline_rejected(self):
        manifest = self.sources / "inventory.txt"
        for lines in ([], BASELINE[1:], BASELINE[1:] + [BASELINE[-1]],
                      BASELINE[1:] + ["testIncomplete"]):
            manifest.write_text("\n".join(lines))
            with self.subTest(lines=len(lines)), self.assertRaises(ValueError):
                expected_tests(self.sources, manifest)


class ResultTests(unittest.TestCase):
    def setUp(self):
        self.result = baseline_tree()
        self.bundle = self.result["testNodes"][0]["children"][0]
        self.suite = self.bundle["children"][0]
        self.item = self.suite["children"][0]

    def assert_rejected(self):
        with self.assertRaises(ValueError):
            verify_results(self.result, set(BASELINE))

    def test_wrong_target_rejected(self):
        self.bundle["name"] = "AnotherTarget"
        self.assert_rejected()

    def test_all_methods_in_unrelated_suite_rejected(self):
        self.bundle["children"] = [{
            "name": "Other", "nodeType": "Test Suite", "result": "Passed",
            "children": [case(name.split("/")[-1], suite="Other") for name in BASELINE]
        }]
        self.assert_rejected()

    def test_suite_and_method_ancestry_must_agree(self):
        self.suite["name"] = "AnotherSuite"
        self.assert_rejected()

    def test_qualified_identifiers_must_match_the_target(self):
        suffix = self.item["nodeIdentifier"]
        self.item["nodeIdentifier"] = "TimeTraceTests/" + suffix
        self.assertEqual(verify_results(self.result, set(BASELINE)), 21)
        self.item["nodeIdentifier"] = "OtherTarget/" + suffix
        self.assert_rejected()

    def test_conflicting_test_url_or_case_name_rejected(self):
        identifier = self.item["nodeIdentifier"]
        url = "test://com.apple.xcode/TimeTrace/TimeTraceTests/" + identifier
        self.item["nodeIdentifierURL"] = url
        self.item["name"] = identifier.split("/")[-1]
        self.assertEqual(verify_results(self.result, set(BASELINE)), 21)
        self.item["nodeIdentifierURL"] = url.replace("/TimeTraceTests/", "/Other/")
        self.assert_rejected()
        self.item["nodeIdentifierURL"] = url
        self.item["name"] = "testAnother()"
        self.assert_rejected()

    def test_test_urls_require_exact_xcode_origin_and_project(self):
        suffix = self.item["nodeIdentifier"]
        correct = "test://com.apple.xcode/TimeTrace/TimeTraceTests/" + suffix
        self.item["nodeIdentifierURL"] = correct
        self.assertEqual(verify_results(self.result, set(BASELINE)), 21)
        for url in (correct.replace("com.apple.xcode", "foreign.invalid"),
                    correct.replace("/TimeTrace/", "/OtherProject/"),
                    correct.replace("/TimeTrace/", "/nested/TimeTrace/"),
                    correct + "?fake=1", correct + "#fake",
                    correct.replace("com.apple.xcode", "x@com.apple.xcode")):
            with self.subTest(url=url):
                self.item["nodeIdentifierURL"] = url
                self.assert_rejected()

    def test_unexpected_children_and_missing_identifiers_rejected(self):
        self.suite["children"].append(None)
        self.assert_rejected()
        self.suite["children"].pop()
        del self.item["nodeIdentifier"]
        self.assert_rejected()

    def test_failed_ancestor_and_nested_retry_rejected(self):
        self.bundle["result"] = "Failed"
        self.assert_rejected()
        self.bundle["result"] = "Passed"
        self.item["children"] = [case("testRetry", "Failed")]
        self.assert_rejected()

    def test_summary_requires_typed_matching_counts_and_success(self):
        verify_summary(summary(), 21)
        for key in summary():
            incomplete = summary()
            del incomplete[key]
            with self.subTest(omitted=key), self.assertRaises(ValueError):
                verify_summary(incomplete, 21)
        for changes in ({"result": "Failed"}, {"totalTestCount": 20}, {"failedTests": 1},
                        {"passedTests": 21.0}, {"expectedFailures": 1}, {"skippedTests": 1},
                        {"testFailures": [{}]}, {"failedTests": False}, {"passedTests": "21"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify_summary(dict(summary(), **changes), 21)

    def test_duplicate_json_keys_and_nonstandard_numbers_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            for data in ('{"result":"Failed","result":"Passed"}', '{"value":NaN}', '[]x'):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    read_evidence(path)


class WorkflowContractTests(unittest.TestCase):
    def test_all_portable_tests_run_outside_native_script(self):
        workflow = (ROOT / ".github/workflows/ios-validation.yml").read_text()
        command = "python3 -m unittest discover -s scripts/tests -v"
        self.assertIn(command + "\n", workflow)
        self.assertLess(workflow.index(command), workflow.index("run: bash scripts/validate-ios.sh"))
        self.assertNotIn("unittest discover", (ROOT / "scripts/validate-ios.sh").read_text())

    def test_only_completed_report_is_uploaded(self):
        workflow = (ROOT / ".github/workflows/ios-validation.yml").read_text()
        paths = [line.strip() for line in workflow.splitlines() if line.strip().startswith("path:")]
        self.assertEqual(paths, ["path: ${{ runner.temp }}/timetrace-validation/evidence/validation.json"])
        self.assertIn("if-no-files-found: error", workflow)
        self.assertIn("if: success()", workflow)

    def test_duplicate_platform_and_wrong_scheme_are_ineligible(self):
        device = "{ platform:iOS Simulator, id:AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA, OS:17, name:iPhone 15 }"
        header = 'Available destinations for the "TimeTrace" scheme:\n'
        with self.assertRaises(ValueError):
            choose_destination(header + device.replace("{ ", "{ platform:iOS, "))
        with self.assertRaises(ValueError):
            choose_destination(header.replace("TimeTrace", "Other") + device)
