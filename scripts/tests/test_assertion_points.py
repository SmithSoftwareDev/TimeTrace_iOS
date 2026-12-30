# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic R8 controls only. Neither Apple results nor Keychain acceptance."""
import json
import unittest
from unittest.mock import patch

from test_unit_urls import passing
from test_failure_evidence import controller, DEVICE, fe, SENTINEL, views
import assertion_points as ap


def failed(rows):
    """Construct matching failed leaves and independent summary issues."""
    summary, tree = passing()
    root = tree["testNodes"][0]
    target = root["children"][0]
    summary.update(result="Failed", passedTests=105 - len(rows), failedTests=len(rows))
    for suite in target["children"]:
        for leaf in suite["children"]:
            identity = "TimeTraceTests/" + suite["name"] + "/" + leaf["name"][:-2]
            if identity not in rows:
                continue
            for node in (root, target, suite, leaf):
                node["result"] = "Failed"
            leaf["children"] = []
            for message in rows[identity]:
                leaf["children"].append(dict(nodeType="Failure Message", name=message))
                summary["testFailures"].append(dict(
                    targetName="TimeTraceTests", testIdentifierString=leaf["nodeIdentifier"],
                    testName=leaf["name"], testIdentifierURL=leaf["nodeIdentifierURL"].removesuffix("()"),
                    failureText=message))
    return summary, tree


def first_detail(tree):
    target = tree["testNodes"][0]["children"][0]
    return next(case["children"][0] for suite in target["children"]
                for case in suite["children"] if case["result"] == "Failed")


class AssertionPointTests(unittest.TestCase):
    def blocked(self, pair, kind="full_failure", command="exit_65"):
        state = controller.Status()
        state.stage = "test_execution"
        state.simulator = state.scratch = "passed"
        state.failure = fe.reconcile(command, *pair, DEVICE)
        result = state.blocked()
        body = json.dumps(result, sort_keys=True)
        self.assertLess(len(body), 2048)
        for private in (SENTINEL, "TT8_", "test://", DEVICE, "failureText", "XCTAssert"):
            self.assertNotIn(private, body)
        self.assertEqual(result["result"], "blocked")
        detail = result["test_failure"]
        self.assertEqual((detail["command"], detail["bundle"]), (command, kind))
        if kind == "full_failure":
            self.assertEqual(detail["observed"], 105)
        return detail

    def test_focus_pair_independent_probes_and_follow_on_errors(self):
        pair = failed({ap.METRICS: ["failed - TT8_insert_key_probe_entitlement", SENTINEL],
                       ap.KEYCHAIN: ["XCTAssertNil threw error " + SENTINEL + " - TT8_empty_key",
                                     "failed - TT8_read_key_probe_entitlement", "TT8_dispose_entitlement"]})
        for command in ("exit_65", "nonzero"):
            d = self.blocked(pair, command=command)
            self.assertEqual((d["failed_cases"], d["passed"], d["failed"], d["skipped"]),
                             (sorted(ap.NAMES), 103, 2, 0))
            self.assertEqual(d["points"], {"metrics": "insert_key_probe_entitlement",
                                           "keychain": "read_key_probe_entitlement"})

    def test_every_fixed_code_round_trips_under_its_own_identity(self):
        for identity, label in ap.NAMES.items():
            codes = ap.vocabulary(identity)
            self.assertEqual(len(codes), len(set(codes)))
            for tag in codes:
                with self.subTest(tag=tag):
                    result = self.blocked(failed({identity: ["TT8_" + tag]}))
                    self.assertEqual(result["points"], {label: tag})

    def test_supported_assertion_formats_reveal_no_values(self):
        for text, code in (("XCTAssertEqual failed: " + SENTINEL + " - TT8_accessible", "accessible"),
                           ("XCTUnwrap failed: " + SENTINEL + " - TT8_attribute_shape", "attribute_shape"),
                           ("failed - Wrong rejection - TT8_wrong_class_error", "wrong_class_error"),
                           ("Authenticated workload did not complete - TT8_warm_workload", "warm_workload")):
            pair = failed({ap.METRICS: [text]})
            first_detail(pair[1])["name"] = SENTINEL + "/LogTests.swift:123: " + text.split(" - ")[-1]
            self.assertEqual(self.blocked(pair)["points"], {"metrics": code})

    def test_invalid_unknown_foreign_or_multiple_suffixes(self):
        for token in ("TT8_empty_key", "TT8_unknown", SENTINEL + "TT8_accessible", "TT8_accessible ",
                      "TT8_accessible\n", "TT8_accessible - TT8_accessible", "TT8_" + SENTINEL,
                      "TT8_accessible\u200b", "x" * 8193, "TT8_accessible/" + SENTINEL, "tt8_accessible"):
            self.assertNotIn("points", self.blocked(failed({ap.METRICS: [token]})))

    def test_conflicting_operation_status_or_view_suppresses_projection(self):
        self.assertNotIn("points", self.blocked(failed({ap.METRICS: ["TT8_update_auth", "TT8_update_other"]})))
        for summary, tree in (("TT8_sync", "TT8_service"), (SENTINEL, "TT8_sync"), ("TT8_sync", "TT8_no")):
            pair = failed({ap.METRICS: [summary]})
            first_detail(pair[1])["name"] = tree
            self.assertNotIn("points", self.blocked(pair))

    def test_tree_message_optional_and_exact_duplicates_are_collapsed(self):
        pair = failed({ap.KEYCHAIN: ["TT8_duplicate_other"] * 2})
        for row in pair[1]["testNodes"][0]["children"][0]["children"]:
            for case in row["children"]:
                case.pop("children", None)
        self.assertEqual(self.blocked(pair)["points"], {"keychain": "duplicate_other"})

    def test_no_annotation_without_exact_focus_inventory(self):
        for partial in (True, False):
            pair = views(partial=partial)
            pair[0]["testFailures"][0]["failureText"] = "TT8_accessible"
            self.assertNotIn("points", self.blocked(pair, "partial_failure" if partial else "full_failure"))
        other = next(iter(fe.contract()[1] - ap.NAMES.keys()))
        pair = failed({ap.METRICS: ["TT8_sync"], other: ["TT8_sync"]})
        self.assertNotIn("points", self.blocked(pair))

    def test_mismatched_identity_or_tally_remains_invalid(self):
        for change in ("identity", "count", "destination"):
            s, t = failed({ap.KEYCHAIN: ["TT8_initial_load"]})
            if change == "identity":
                s["testFailures"][0]["testIdentifierURL"] = "test://com.apple.xcode/TimeTrace/" + ap.METRICS
            if change == "count":
                s["passedTests"] -= 1
            if change == "destination":
                t["devices"][0]["deviceId"] = SENTINEL
            rejected = self.blocked((s, t), "invalid")
            self.assertTrue(set(rejected).isdisjoint({"points", "failed_cases", "failed"}))

    def test_revalidate_at_disclosure(self):
        good = (ap.METRICS, "accessible")
        for bad in ((good, good), ((ap.KEYCHAIN, "accessible"),), ((ap.METRICS, SENTINEL),),
                    (good, (ap.METRICS, "sync")), (("unknown", "sync"),), [good]):
            with patch.object(ap, "collect", return_value=bad):
                self.assertNotIn("points", self.blocked(failed({ap.METRICS: ["TT8_accessible"]})))
        for counts in ((104, 103, 1, 0), (105, 103, 1, 1), (105, 103, 2, 0)):
            with self.assertRaises(ValueError):
                ap.projection((good,), (ap.METRICS,), counts, "full_failure")

    def test_diagnostic_faults_preserve_primary_attribution(self):
        for function in ("collect", "projection"):
            with patch.object(ap, function, side_effect=RuntimeError(SENTINEL)):
                d = self.blocked(failed({ap.METRICS: ["TT8_main_thread"]}))
                self.assertEqual(d["failed_cases"], [ap.METRICS])
                self.assertNotIn("points", d)

    def test_insert_cannot_be_followed_by_metric_cleanup_or_work(self):
        tag = "failed - TT8_insert_key_probe_entitlement"
        for code in ap.vocabulary(ap.METRICS):
            if code.startswith("warm_") or code == "insert_key_probe_entitlement":
                continue
            with self.subTest(code=code):
                self.assertNotIn("points", self.blocked(failed({ap.METRICS: [tag, "TT8_" + code]})))
        d = self.blocked(failed({ap.METRICS: [tag, "TT8_warm_records"]}))
        self.assertEqual(d["points"], {"metrics": "insert_key_probe_entitlement"})

    def test_unrecognized_or_incompatible_xctest_assertions(self):
        for prefix in ("XCTAssertNotReal failed_INVALID - ", "XCTAssertTrue failed - ",
                       "XCTAssertEqual failed: value - ", "XCTUnwrap failed - ", "failed_ - ",
                       "failed: " + SENTINEL + " - "):
            msg = prefix + "TT8_insert_key_probe_auth"
            self.assertNotIn("points", self.blocked(failed({ap.METRICS: [msg]})))
        for msg in ("XCTAssertEqual failed - TT8_sync", "XCTAssertEqual failed_OTHER - TT8_service",
                    "XCTFail failed - TT8_main_thread", "failed - Wrong rejection - TT8_warm_open"):
            self.assertNotIn("points", self.blocked(failed({ap.METRICS: [msg]})))

    def test_failure_detail_cannot_merge_distinct_codes(self):
        pair = failed({ap.METRICS: ["TT8_readback", "TT8_read_key_invalid"]})
        self.assertIn("points", self.blocked(pair))
        first_detail(pair[1])["failureText"] = "TT8_read_key_invalid"
        self.assertNotIn("points", self.blocked(pair))

    def test_abort_cascades_and_incompatible_phases(self):
        for identity, tags in [(ap.METRICS, ("warm_open", "history_seed")),
                               (ap.METRICS, ("wrong_class_error", "wrong_class_accepted")),
                               (ap.METRICS, ("attribute_shape", "readback")),
                               (ap.KEYCHAIN, ("key_present", "authenticated_reopen")),
                               (ap.KEYCHAIN, ("insert_marker_probe_auth", "initial_marker")),
                               (ap.KEYCHAIN, ("authenticated_save", "authenticated_reopen")),
                               (ap.KEYCHAIN, ("duplicate_accepted", "duplicate_auth"))]:
            self.assertNotIn("points", self.blocked(failed({identity: ["TT8_" + t for t in tags]})))
        for tags, code in [(("attributes_auth", "attribute_shape", "delete_other"), "attributes_auth"),
                           (("wrong_class_fixture", "wrong_class_accepted", "update_other"), "update_other")]:
            d = self.blocked(failed({ap.METRICS: ["TT8_" + t for t in tags]}))
            self.assertEqual(d["points"], {"metrics": code})

    def test_delete_records_is_never_security_disposal(self):
        for tag in ("attribute_shape", "attributes_auth", "read_key_invalid", "wrong_class_fixture"):
            pair = failed({ap.METRICS: ["TT8_" + tag, "TT8_delete_records"]})
            self.assertNotIn("points", self.blocked(pair))
        pair = failed({ap.METRICS: ["TT8_attribute_shape", "TT8_delete_auth"]})
        self.assertEqual(self.blocked(pair)["points"], {"metrics": "delete_auth"})

    def test_throwing_autoclosure_required_for_error_message(self):
        for op, code in (("XCTAssertEqual", "delete_auth"), ("XCTAssertTrue", "sync_type"),
                         ("XCTAssertEqual", "accessible"), ("XCTUnwrap", "attribute_shape")):
            row = op + " threw error " + SENTINEL + " - TT8_" + code
            self.assertNotIn("points", self.blocked(failed({ap.METRICS: [row]})))
        row = "XCTAssertEqual threw error " + SENTINEL + " - TT8_readback"
        self.assertEqual(self.blocked(failed({ap.METRICS: [row]}))["points"], {"metrics": "readback"})
        row = "XCTAssertEqual threw error " + SENTINEL + " - TT8_key_changed"
        pair = failed({ap.KEYCHAIN: [row, "failed - TT8_read_key_probe_auth"]})
        self.assertEqual(self.blocked(pair)["points"], {"keychain": "read_key_probe_auth"})
