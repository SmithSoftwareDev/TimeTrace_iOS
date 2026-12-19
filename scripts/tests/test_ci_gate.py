# SPDX-License-Identifier: AGPL-3.0-only
"""Standard-library tests of CI evidence handling, not tests of the iOS app."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci_gate import choose_destination, discover_tests, verify_results
from fixtures import case, tree

A = "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
B = "BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB"
C = "CCCCCCCC-CCCC-CCCC-CCCC-CCCCCCCCCCCC"
D = "DDDDDDDD-DDDD-DDDD-DDDD-DDDDDDDDDDDD"
DESTINATIONS = f"""
Available destinations for the "TimeTrace" scheme:
    {{ platform:iOS Simulator, id:{A}, OS:18.5, name:iPhone 16 }}
    {{ platform:iOS Simulator, id:{B}, OS:26.2, name:iPhone 17 }}
    {{ platform:iOS Simulator, id:{C}, OS:26.2, name:iPhone 17 Pro Max }}
    {{ platform:iOS Simulator, id:dvtdevice-DVTiOSDeviceSimulatorPlaceholder-iphonesimulator:placeholder, name:Any iOS Simulator Device }}
    {{ platform:iOS, id:{D}, name:iPhone physical }}
Ineligible destinations for the "TimeTrace" scheme:
    {{ platform:iOS Simulator, id:{D}, OS:99.0, name:iPhone unsupported }}
"""


class DestinationTests(unittest.TestCase):
    def test_select_latest_eligible_normal_size_iphone(self):
        self.assertEqual(choose_destination(DESTINATIONS), B)

    def test_explicit_destination(self):
        self.assertEqual(choose_destination(DESTINATIONS, A.lower()), A)

    def test_never_selects_physical_or_ineligible(self):
        with self.assertRaises(ValueError):
            choose_destination(DESTINATIONS, D)

    def test_malformed_override_is_rejected(self):
        with self.assertRaises(ValueError):
            choose_destination(DESTINATIONS, "$(bad command)")

    def test_empty_or_only_unsupported_destinations(self):
        with self.assertRaises(ValueError):
            choose_destination(f'Available destinations for the "TimeTrace" scheme:\n'
                               f'{{ platform:iOS Simulator, id:{A}, OS:16.4, name:iPhone 14 }}')
        with self.assertRaises(ValueError):
            choose_destination("No eligible destinations")

    def test_version_comparison_is_numeric(self):
        output = (f'Available destinations for the "TimeTrace" scheme:\n'
                  f'{{ platform:iOS Simulator, id:{A}, OS:26.10, name:iPhone A }}\n'
                  f'{{ platform:iOS Simulator, id:{B}, OS:26.9, name:iPhone B }}')
        self.assertEqual(choose_destination(output), A)


class EvidenceTests(unittest.TestCase):
    first = "TimeTraceTests/LogTests/testA"
    second = "TimeTraceTests/LogTests/testB"

    def test_all_named_tests_pass(self):
        self.assertEqual(verify_results(tree(case("testA"), case("testB")), {self.first, self.second}), 2)

    def test_skipped_failed_or_expected_failure_rejected(self):
        for status in ("Skipped", "Failed", "Expected Failure"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                verify_results(tree(case("testA", status)), {self.first})

    def test_missing_test_rejected(self):
        with self.assertRaises(ValueError):
            verify_results(tree(case("testA")), {self.first, self.second})

    def test_zero_tests_rejected(self):
        with self.assertRaises(ValueError):
            verify_results(tree(), {self.first})

    def test_duplicate_and_unexpected_results_rejected(self):
        for result in (tree(case("testA"), case("testA")), tree(case("testA"), case("testB"))):
            with self.subTest(result=result), self.assertRaises(ValueError):
                verify_results(result, {self.first})

    def test_malformed_result_rejected(self):
        for result in ({}, {"testNodes": [{"nodeType":"Test Case"}]}, []):
            with self.subTest(result=result), self.assertRaises(ValueError):
                verify_results(result, {self.first})

    def test_inventory_reads_async_actor_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "Example.swift").write_text(
                "final class Example: XCTestCase {\n"
                "    @MainActor\n    func testA() async throws {}\n"
                "    func testB() {}\n    func helper() {}\n}\n", encoding="utf-8")
            expected = {"TimeTraceTests/Example/testA", "TimeTraceTests/Example/testB"}
            self.assertEqual(discover_tests(directory), expected)

    def test_inventory_refuses_duplicate_methods(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for name in ("One.swift", "Two.swift"):
                (directory / name).write_text("class Same: XCTestCase { func testA() {} }", encoding="utf-8")
            with self.assertRaises(ValueError):
                discover_tests(directory)


if __name__ == "__main__":
    unittest.main()
