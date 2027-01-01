# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic, method-bound two-case evidence. No Apple or service access."""
from copy import deepcopy
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_r10 as fixture
import r13_evidence as evidence

K, M = fixture.K, fixture.M
driver, base = fixture.runner, fixture.ev
LABEL = "suggestedHumanReadableName"
FILE = "exportedFileName"


class Transport(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Calibration()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.rows = self.f.rows
        self.control, self.real = self.rows[0]["attachments"]
        self.files = self.f.record
        self.manifest = self.f.x / "manifest.json"

    def state(self, code="exit_65", write=True, fds=None, cleanup="passed"):
        if write:
            self.manifest.write_text(json.dumps(self.rows))
        result = evidence.observe(code, *self.f.views, fixture.DEVICE, None,
                                  *(fds or self.f.fds), self.f.window)
        return dict(stage="complete", command=code, simulator_cleanup=cleanup,
                    scratch_cleanup=cleanup, observations=result)

    def out(self, **kw):
        state = self.state(**kw)
        line = driver.wire(state)
        self.assertLessEqual(len(line.encode()) + 1, 1024)
        self.assertTrue(line.startswith("TimeTrace R13 "))
        for forbidden in (fixture.SENTINEL, fixture.DEVICE, str(self.f.root), "test://", "TimeTraceR",
                          ".json", "TT8_", "LogTests", "TimeTraceHistory"):
            self.assertNotIn(forbidden, line)
        body = json.loads(line.split(" ", 2)[2])
        self.assertEqual(body["qualification"], "withheld")
        self.assertEqual(body["scope"], "focused_pair")
        self.assertEqual(body["command"], state["command"])
        return body

    def local_block(self, expected=None):
        result = self.out()
        item = result["keychain"]
        self.assertNotIn("point", item)
        if expected:
            self.assertEqual(item["binding"], expected)
        self.assertEqual(result["metrics"]["point"], fixture.POINTS[M])
        return item

    def decorate(self):
        for row in self.rows:
            for detail in row["attachments"]:
                detail[LABEL] += ".json"

    def test_exact_bare_and_json_only_can_verify_export(self):
        for row in self.rows:
            row["attachments"][0][LABEL] = row["attachments"][0][LABEL][:-5]
            row["attachments"].reverse()
        self.rows.reverse()
        for code in ("exit_65", "nonzero"):
            result = self.out(code=code)
            for i, name in base.ap.NAMES.items():
                self.assertEqual(result[name], dict(attribution="both", point=fixture.POINTS[i],
                                 binding="exact", display=["bare", "json"], comparison=["same"] * 2,
                                 mirror=["verified"] * 2, export=["verified"] * 2, outcome="failed"))

    def test_historical_projection_is_not_a_unique_input(self):
        for only in ("control", "real", "both"):
            self.rows = deepcopy(self.f.rows)
            self.decorate()
            for row in self.rows:
                if only != "both":
                    row["attachments"].pop(0 if only == "real" else 1)
            self.manifest.write_text(json.dumps(self.rows))
            legacy = self.f.observe(write=False)
            current = self.out()
            for name in ("metrics", "keychain"):
                self.assertEqual(legacy[name], dict(attribution="withheld", comparison=["unknown"] * 2,
                                 export=["title_variant"] * 2, mirror=["verified"] * 2, outcome="failed"))
                self.assertEqual(current[name]["attribution"], "mirror")
                self.assertEqual(current[name]["display"].count("double_json"), 2 if only == "both" else 1)
                self.assertNotIn("verified", current[name]["export"])

    def test_unsupported_display_never_confers_identity_or_export_authority(self):
        for tail, category in ((".json.json", "double_json"), (".dat", "extension"),
                               ("_23.json", "suffix_json"), (" " + fixture.SENTINEL, "suffix")):
            self.real[LABEL] = base.TITLES[K][1] + tail
            result = self.out()["keychain"]
            self.assertEqual(result["display"], ["json", category])
            self.assertEqual(result["export"], ["verified", "content"])
            self.assertEqual(result["attribution"], "mirror")
            item = self.out(fds=(self.f.fds[0], None))["keychain"]
            self.assertNotIn("point", item)
        self.real[LABEL] = "TimeTraceR9_other"
        self.assertEqual(self.out()["keychain"]["display"][1], "family")
        self.files().write_bytes(fixture.raw(K, "initial_marker"))
        self.assertEqual(self.local_block()["comparison"][1], "different")

    def test_no_title_can_authorize_the_wrong_role(self):
        self.decorate()
        self.control[LABEL], self.real[LABEL] = self.real[LABEL], self.control[LABEL]
        self.assertEqual(self.local_block()["export"], ["contradictory"] * 2)

    def test_wrong_role_without_known_stem(self):
        self.real[LABEL] = "TimeTraceR10Unknown"
        self.local_block("duplicate")

    def test_reserved_leading_text_and_decorated_aliases_cannot_hide_conflicts(self):
        for value in ("copy " + base.TITLES[K][1], base.TITLES[K][1].lower(),
                      base.TITLES[K][1] + base.TITLES[K][0], "wrong", "", None, False, [], "name\n",
                      base.TITLES[K][1] + "/x", base.TITLES[K][1] + "%00"):
            self.real[LABEL] = value
            self.local_block()
        del self.real[LABEL]
        self.local_block("bad_title")

    def test_no_measurement_bodies_read(self):
        for title in evidence.HISTORY:
            self.rows[1]["attachments"].append({FILE: "do-not-open-" + title, LABEL: title + ".json"})
        with patch.object(evidence, "snapshot", wraps=evidence.snapshot) as calls:
            self.assertEqual(self.out()["metrics"]["attribution"], "both")
            self.assertEqual(len(calls.call_args_list), 9)
            self.assertFalse(any("do-not-open" in call.args[1] for call in calls.call_args_list))
        self.rows[1]["attachments"][-1]["result"] = "Passed"
        self.assertNotIn("point", self.out()["metrics"])

    def test_partial_channels_cannot_be_spliced(self):
        self.rows[0]["attachments"].pop(0)
        self.files(K, 1, True).unlink()
        self.assertEqual(self.local_block()["attribution"], "unavailable")
        self.files(K, 0).unlink()
        self.rows[0]["attachments"][0][LABEL] += ".json"
        self.assertEqual(self.local_block()["attribution"], "unavailable")

    def test_missing_control_on_both_channels(self):
        self.rows[0]["attachments"].pop(0)
        self.files(K, 0, True).unlink()
        self.assertEqual(self.local_block()["attribution"], "unavailable")

    def test_attachments_missing_vs_unreadable_and_missing_mirrors(self):
        exp, copy = self.f.fds
        self.assertEqual(self.out(fds=(None, copy))["metrics"]["attribution"], "mirror")
        self.assertEqual(self.out(fds=(exp, None))["keychain"]["attribution"], "export")
        self.assertEqual(self.out(fds=(None, None))["metrics"]["attribution"], "unavailable")
        self.manifest.unlink()
        self.assertEqual(self.out(write=False)["keychain"]["binding"], "no_manifest")
        self.rows.pop(1)
        self.assertEqual(self.out()["metrics"]["binding"], "no_row")
        self.files().unlink()
        self.assertEqual(self.out()["keychain"]["attribution"], "withheld")

    def test_duplicate_owner_attachment_and_name_alias(self):
        self.decorate()
        self.rows.append(deepcopy(self.rows[0]))
        self.local_block()
        self.rows.pop()
        self.rows[0]["attachments"].append(deepcopy(self.real))
        self.local_block()
        self.rows[0]["attachments"].pop()
        self.real[FILE] = self.control[FILE].upper()
        self.local_block("alias")

    def test_cross_method_claims_and_reused_filenames(self):
        self.decorate()
        saved = deepcopy(self.real)
        for change in ({FILE: self.rows[1]["attachments"][0][FILE]}, {LABEL: base.TITLES[M][1]},
                       {"testIdentifierString": M}, {"testName": M.split("/")[-1]},
                       {"nodeIdentifierURL": "test://com.apple.xcode/TimeTrace/" + M + "()"}):
            self.real.clear()
            self.real.update(saved, **change)
            obj = self.out()
            self.assertFalse(any("point" in obj[name] for name in ("keychain", "metrics")))

    def test_method_ownership_and_supplied_urls(self):
        self.decorate()
        for url in ("test://com.apple.xcode/TimeTrace/" + K, "test://com.apple.xcode/TimeTrace/" + K + "()"):
            self.rows[0]["testIdentifierURL"] = url
            self.assertEqual(self.out()["keychain"]["attribution"], "mirror")
            for mutation in (url + "()", " " + url, url + "%20", url.replace("/TimeTrace/", "/Other/")):
                if mutation == "test://com.apple.xcode/TimeTrace/" + K + "()":
                    continue
                self.rows[0]["testIdentifierURL"] = mutation
                self.local_block("binding")

    def test_contrary_metadata_and_nested_unknowns(self):
        self.decorate()
        for field, value in (("targetName", "Other"), ("modelName", "Other"), ("deviceId", "Other"),
                             ("platform", "Other"), ("osVersion", "Other"), ("result", "Passed"),
                             ("testPlanConfiguration", {}), ("device", None), ("executionId", "Other"),
                             ("uniformTypeIdentifier", "public.text"), ("timestamp", True), ("arguments", ["a"]),
                             ("repetitionNumber", False), ("repetitionNumber", 2),
                             ("isAssociatedWithFailure", 1)):
            self.real[field] = value
            self.local_block()
            del self.real[field]

    def test_unsupported_title_and_explicit_optional_metadata(self):
        self.decorate()
        for n, arg in ((0, None), (None, None), (1, None), (0, []), (None, [])):
            self.rows[0].update(repetitionNumber=n, arguments=arg)
            row = self.out()["keychain"]
            self.assertIn(row["binding"], base.OPTIONAL)
            self.assertEqual((row["attribution"], row["comparison"]), ("mirror", ["same"] * 2))
        self.control["repetitionNumber"] = 0
        self.real["repetitionNumber"] = 1
        self.local_block("binding")

    def test_shared_values_checked_even_on_vetoed_and_optional_rows(self):
        self.decorate()
        self.real["arguments"] = ["wrong"]
        for key, left, right in (("repetitionNumber", 0, 1), ("configurationName", "one", "two"),
                                 ("deviceName", "one", "two")):
            self.control[key] = left
            self.rows[1][key] = right
            obj = self.out()
            for label in base.ap.NAMES.values():
                self.assertEqual(obj[label]["binding"], "cross_binding")
                self.assertNotIn("point", obj[label])
            del self.control[key], self.rows[1][key]

    def test_unassigned_or_malformed_manifest_is_global(self):
        for row in ({}, None, {"attachments": []}, {"testIdentifier": "Other", "attachments": [self.real]}):
            self.rows.append(row)
            obj = self.out()
            self.assertFalse(any("point" in obj[k] for k in base.ap.NAMES.values()))
            self.rows.pop()
        for data in (b'{"x":1,"x":2}', b"[" * 262145, b"[]null", b"{}", b"[" + b"{}, " * 130 + b"{}]"):
            self.manifest.write_bytes(data)
            self.assertEqual(self.out(write=False)["keychain"]["binding"], "bad_manifest")

    def test_malformed_wrong_method_or_conflicting_payloads_are_not_absence(self):
        self.decorate()
        body = self.files().read_bytes()
        for target in (self.files(), self.files(K, 1, True)):
            for data in (body + b"\n", b"[]", b'{"version":1,"version":1}', b"x" * 513,
                         fixture.raw(K, "unobserved"), fixture.raw(K, "initial_marker"),
                         fixture.raw(K, base.CONTROL[K]), fixture.raw(M, fixture.POINTS[M]),
                         body.replace(b":1", b":2"), body.replace(b":1", b":true")):
                target.write_bytes(data)
                self.local_block()
            target.write_bytes(body)

    def test_bad_control_and_foreign_control(self):
        for target in (self.files(K, 0), self.files(K, 0, True)):
            good = target.read_bytes()
            for tag in (fixture.POINTS[K], base.CONTROL[M], "unobserved", "arbitrary"):
                target.write_bytes(fixture.raw(K, tag))
                self.assertEqual(self.local_block()["attribution"], "conflict")
            target.write_bytes(good)

    def test_stale_and_replaced_files(self):
        target = self.files(K, 1, True)
        stale = self.f.m / "older"
        stale.write_bytes(fixture.raw(K, "initial_marker"))
        os.utime(stale, ns=(1, 1))
        original = os.stat
        swapped = []
        def swap(path, *args, **kwargs):
            status = original(path, *args, **kwargs)
            if path == target.name and not swapped:
                swapped.append(True)
                os.replace(stale, target)
            return status

        with patch.object(os, "stat", swap):
            record = self.out(fds=(None, self.f.fds[1]))
            self.assertTrue(swapped)
            self.assertNotIn("point", record["keychain"])
        self.assertEqual(self.local_block()["mirror"][1], "stale")
        self.f.window = (9, 1)
        self.assertNotIn("point", self.out()["metrics"])

    def test_symlink_hard_link_and_unsafe_reference(self):
        self.decorate()
        for name in ("../escape", "manifest.JSON", "bad%20name", "/absolute", ".", None, [], "x" * 241):
            self.real[FILE] = name
            self.local_block()
        self.real[FILE] = self.files().name
        self.files().unlink()
        self.files().symlink_to(self.files(K, 1, True))
        self.local_block()
        self.files().unlink()
        os.link(self.files(K, 1, True), self.files())
        self.local_block()

    def test_both_pass_mixed_results_and_both_fail(self):
        saved = deepcopy(self.rows)
        for bad in ([K, M], [K], [M], []):
            self.rows = deepcopy(saved)
            self.f.views = fixture.pair(bad)
            for idx, identity in enumerate((K, M)):
                path = self.files(identity, 1, True)
                if identity not in bad:
                    self.rows[idx]["attachments"].pop()
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(fixture.raw(identity, fixture.POINTS[identity]))
            self.decorate()
            obj = self.out(code="exit_65" if bad else "exit_0")
            for identity, label in base.ap.NAMES.items():
                self.assertEqual(obj[label]["outcome"], "failed" if identity in bad else "passed")
                self.assertEqual("point" in obj[label], identity in bad)
            with self.assertRaises(ValueError):
                self.out(code="exit_0" if bad else "exit_65")

    def test_inconsistent_success_still_withheld(self):
        self.f.views = fixture.pair([])
        obj = self.out(code="exit_0")
        for key in base.ap.NAMES.values():
            self.assertNotIn("point", obj[key])
            self.assertEqual(obj[key]["attribution"], "conflict")

    def test_conflicting_recognized_markers_still_veto(self):
        self.decorate()
        self.f.views[0]["testFailures"][0]["failureText"] = "TT8_initial_marker"
        self.assertEqual(self.local_block()["attribution"], "marker_conflict")

    def test_different_records_cannot_be_adjudicated_by_title(self):
        self.decorate()
        self.files().write_bytes(fixture.raw(K, "initial_marker"))
        item = self.local_block()
        self.assertEqual(item["attribution"], "conflict")
        self.assertEqual(item["comparison"], ["same", "different"])

    def test_primary_reconciliation_precedes_optional_channels(self):
        for field, value in (("failedTests", 1), ("passedTests", 2), ("skippedTests", 1),
                             ("totalTestCount", 105), ("expectedFailures", 1), ("testFailures", [])):
            self.f.views = fixture.pair()
            self.f.views[0][field] = value
            with patch.object(evidence, "exports") as reader, self.assertRaises(ValueError):
                self.out()
            reader.assert_not_called()

    def test_duplicate_leaf_and_wrong_destination_rejected(self):
        for mutate in ("duplicate", "device"):
            self.f.views = fixture.pair()
            if mutate == "duplicate":
                cases = self.f.views[1]["testNodes"][0]["children"][0]["children"][0]["children"]
                cases[1] = deepcopy(cases[0])
            else:
                self.f.views[0]["devicesAndConfigurations"][0]["device"]["modelName"] = "wrong"
            with self.assertRaises(ValueError):
                self.out()

    def test_secondary_failure_and_cleanup_never_erase_primary(self):
        self.decorate()
        result = self.out(cleanup="failed")
        self.assertEqual(result["keychain"]["point"], fixture.POINTS[K])
        with patch.object(evidence, "exports", side_effect=OSError(fixture.SENTINEL)):
            result = self.out(cleanup="failed")
        for label in base.ap.NAMES.values():
            self.assertEqual(result[label]["outcome"], "failed")
            self.assertEqual(result[label]["binding"], "unreadable")
            self.assertNotIn("point", result[label])
        self.assertEqual((result["scratch_cleanup"], result["simulator_cleanup"]), ("failed", "failed"))

    def test_strict_wire_rejects_old_grammar_or_forged_attribution(self):
        self.decorate()
        state = self.state()
        for changes in ({"point": "warm_workload"}, {"point": "account"}, {"point": fixture.SENTINEL},
                        {"diagnostic": True}, {"attribution": "both"}, {"attribution": "export"},
                        {"outcome": "passed"}, {"binding": "owner"}, {"binding": fixture.SENTINEL},
                        {"comparison": ["different", "same"]}, {"comparison": ["same", "unknown"]},
                        {"export": ["verified", "verified"]}, {"display": ["json", "double_json"]},
                        {"display": ["none"] * 2}, {"display": [fixture.SENTINEL] * 2},
                        {"mirror": ["missing", "verified"]}, {"mirror": ["verified"] * 3}):
            changed = deepcopy(state)
            changed["observations"]["keychain"].update(changes)
            with self.assertRaises(ValueError):
                driver.wire(changed)
        for row in state["observations"].values():
            del row["binding"], row["display"]
        with self.assertRaises((ValueError, KeyError)):
            driver.wire(state)

    def test_actual_inspect_entrypoint_and_single_export(self):
        self.decorate()
        self.manifest.write_text(json.dumps(self.rows))
        bundle = self.f.root / "bundle"
        bundle.mkdir()
        (bundle / "Info.plist").touch()
        with patch.object(base.fe, "read_view", side_effect=self.f.views), \
                patch.object(driver, "container", return_value=self.f.fds[1]), \
                patch.object(driver, "open_folder", return_value=self.f.fds[0]), \
                patch.object(subprocess, "run") as call:
            items = driver.inspect(bundle, fixture.DEVICE, None, "exit_65", self.f.window)
        self.assertEqual(call.call_count, 1)
        self.assertLessEqual(call.call_args.kwargs["timeout"], 20)
        self.assertEqual(call.call_args.args[0][:4], ["xcrun", "xcresulttool", "export", "attachments"])
        self.assertEqual(items["keychain"]["attribution"], "mirror")
        self.assertEqual(items["metrics"]["attribution"], "mirror")

    def test_metrics_history_cannot_mask_a_conflicting_role(self):
        details = self.rows[1]["attachments"]
        for role in (0, 1):
            item = details[role]
            saved = item[LABEL]
            original = self.files(M, role).read_bytes()
            self.files(M, role).write_bytes(fixture.raw(M, "history_zone"))
            for title in evidence.HISTORY:
                for ending in ("", ".json", ".json.json", ".other"):
                    item[LABEL] = title + ending
                    result = self.out()
                    self.assertNotIn("point", result["metrics"])
                    self.assertEqual(result["metrics"]["binding"],
                                     "history_gap" if ending in ("", ".json") else "history_variant")
                    self.assertEqual(result["keychain"]["point"], fixture.POINTS[K])
            item[LABEL] = saved
            self.files(M, role).write_bytes(original)

    def test_repeated_history_or_alias_is_ambiguous(self):
        details = self.rows[1]["attachments"]
        details.append({LABEL: evidence.HISTORY[0], FILE: "a"})
        details.append({LABEL: evidence.HISTORY[0] + ".json", FILE: "b"})
        self.assertEqual(self.out()["metrics"]["binding"], "duplicate")
        details.pop()
        details[-1][FILE] = self.real[FILE].upper()
        for name in ("keychain", "metrics"):
            self.assertNotIn("point", self.out()[name])

    def test_distinct_unsupported_metadata_reasons(self):
        for key, value, reason in (("timestamp", True, "timestamp"), ("configuration", "unknown", "unknown_field"),
                                   ("device", None, "nested"), ("arguments", [1], "arguments"),
                                   ("repetitionNumber", 2, "repetition")):
            self.real[key] = value
            self.local_block(reason)
            del self.real[key]

    def test_optional_primary_aliases_cannot_contradict_execution(self):
        for slot in ("issue", "case", "detail"):
            for field, value in (("testIdentifier", M), ("testIdentifier", True),
                                 ("deviceId", "another"), ("platform", "wrong"), ("osVersion", "25"),
                                 ("repetitionNumber", 2), ("executionId", "wrong"), ("modelName", "other")):
                self.f.views = fixture.pair()
                s, t = self.f.views
                case = next(c for c in t["testNodes"][0]["children"][0]["children"][0]["children"]
                            if c["name"] == K.split("/")[-1] + "()")
                node = {"issue": s["testFailures"][0], "case": case, "detail": case["children"][0]}[slot]
                node[field] = value
                result = self.out()
                for name in ("keychain", "metrics"):
                    self.assertEqual(result[name]["outcome"], "failed")
                    self.assertEqual(result[name]["binding"], "primary_binding")
                    self.assertNotIn("point", result[name])

    def test_issue_index_has_no_authority_and_context_must_agree(self):
        issue = self.f.views[0]["testFailures"][0]
        issue.update(testIdentifier=17, configurationName="one", repetitionNumber=1)
        self.assertEqual(self.out()["keychain"]["attribution"], "both")
        self.real["configurationName"] = "two"
        self.local_block("binding")
        del self.real["configurationName"]
        self.real["repetitionNumber"] = 0
        self.local_block("binding")

    def test_foreign_method_cannot_be_a_local_only_conflict(self):
        self.real["testName"] = "LogTests." + M.split("/")[-1] + "()"
        result = self.state()
        for row in result["observations"].values():
            self.assertEqual(row["binding"], "owner")
            self.assertNotIn("point", row)
        del self.real["testName"]
        result["observations"]["metrics"] = self.state()["observations"]["metrics"]
        with self.assertRaises(ValueError):
            driver.wire(result)
