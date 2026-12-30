# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic failure exports only. No Apple tool or Security call is made."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_assertion_points import DEVICE, SENTINEL, ap, controller, failed, fe
from test_failure_evidence import views
import structured_failure as sf

K, M = ap.KEYCHAIN, ap.METRICS
POINT = {K: "read_key_probe_entitlement", M: "insert_key_probe_entitlement"}


def sample(identity):
    label = sf.TITLES[identity]
    return dict(testIdentifier=identity.split("/", 1)[1] + "()",
                testIdentifierURL="test://com.apple.xcode/TimeTrace/" + identity,
                attachments=[dict(suggestedHumanReadableName=label, exportedFileName=label + ".json",
                                  isAssociatedWithFailure=False, deviceId=DEVICE.upper())])


def payload(identity, **changes):
    return json.dumps({**dict(version=1, method=identity, point=POINT[identity]), **changes}).encode()


class StructuredTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bundle = self.root / "run.xcresult"
        self.bundle.mkdir()
        (self.bundle / "Info.plist").write_bytes(b"fixture")
        (self.root / "created").write_text(DEVICE)
        (self.root / "test-command").write_text("exit_65")
        self.rows = [sample(K), sample(M)]
        self.data = {K: payload(K), M: payload(M)}
        self.views = failed({K: [SENTINEL], M: [SENTINEL]})
        self.raw = None
        self.effect = None
        self.folders = []

    def export(self, args, **kwargs):
        self.assertEqual(args[:-1], ["xcrun", "xcresulttool", "export", "attachments",
                                     "--path", str(self.bundle), "--output-path"])
        self.assertEqual(kwargs["check"], True)
        self.assertTrue(0 < kwargs.pop("timeout") <= 20)
        self.assertEqual(kwargs, dict(check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL))
        folder = Path(args[-1])
        self.assertEqual(folder.parent.parent, self.root)
        self.assertEqual(folder.parent.stat().st_mode & 0o077, 0)
        self.folders.append(folder.parent)
        folder.mkdir()
        (folder / "manifest.json").write_bytes(self.raw if self.raw is not None else json.dumps(self.rows).encode())
        for identity, data in self.data.items():
            (folder / (sf.TITLES[identity] + ".json")).write_bytes(data)
        if self.effect:
            self.effect(folder)

    def collect(self, exports=1, cleanup=True):
        before = len(self.folders)
        with patch.object(fe, "read_view", side_effect=self.views), patch.object(
                sf.subprocess, "run", side_effect=self.export) as run:
            item = fe.inspect_failure(self.root, cleanup_recorded=cleanup)
        self.assertEqual(run.call_count, exports)
        self.assertEqual(len(self.folders), before + exports)
        self.assertFalse(any(p.exists() for p in self.folders))
        state = controller.Status()
        state.stage = "test_execution"
        state.failure = item
        state.simulator = state.scratch = "passed"
        blocked = state.blocked()
        self.assertEqual(blocked["result"], "blocked")
        body = blocked["test_failure"]
        self.assertNotIn("points", body)
        raw = json.dumps(blocked)
        self.assertLess(len(raw), 2048)
        for private in (SENTINEL, "TT8_", DEVICE, "TimeTraceR9", str(self.root), "test://", "failureText"):
            self.assertNotIn(private, raw)
        if exports:
            self.assertEqual(body["bundle"], "full_failure")
            self.assertEqual(body["command"], "exit_65")
            self.assertEqual(body["observed"], 105)
            self.assertEqual(body["failed_cases"], list(item.identities))
            self.assertEqual(body["passed"], 105 - len(item.identities))
            self.assertEqual(body["skipped"], 0)
        return body

    def expect(self, key="verified", metrics="verified"):
        result = self.collect()["attribution"]
        expected = {}
        for identity, status in ((K, key), (M, metrics)):
            row = {"status": status}
            if status == "verified":
                row["point"] = POINT[identity]
            expected[ap.NAMES[identity]] = row
        self.assertEqual(result, expected)

    def test_exact_and_alternate_spellings(self):
        self.expect()
        for row, method in zip(self.rows, (K, M)):
            row["testIdentifier"] = method
            row["testIdentifierURL"] += "()"
            row["attachments"][0].update(suggestedHumanReadableName=sf.TITLES[method] + ".json",
                                         repetitionNumber=1, arguments=[], isAssociatedWithFailure=True)
        self.rows.reverse()
        self.expect()

    def test_either_single_failure_only(self):
        for identity in (K, M):
            self.views = failed({identity: [SENTINEL]})
            self.assertEqual(self.collect()["attribution"], {ap.NAMES[identity]: {
                "status": "verified", "point": POINT[identity]}})

    def test_global_manifest_absent_or_malformed(self):
        self.effect = lambda folder: (folder / "manifest.json").unlink()
        self.expect("missing", "missing")
        self.effect = None
        for raw, reason in [(b'{}', "unsupported_format"), (b'[null]', "unsupported_format"),
                            (b'[{"a":0,"a":1}]', "malformed"), (b'[]', "missing"),
                            (b'[NaN]', "malformed"), (b'[]' + b' ' * sf.MANIFEST_LIMIT, "malformed"),
                            (json.dumps([sample(K)] * 129).encode(), "malformed"),
                            (json.dumps([dict(attachments=[{}] * 257)]).encode(), "malformed")]:
            self.raw = raw
            self.expect(reason, reason)

    def test_missing_body_and_absent_method_preserve_sibling(self):
        self.data.pop(K)
        self.expect("missing")
        self.rows.pop(0)
        self.expect("missing")

    def test_per_method_extraction_failure_does_not_hide_sibling(self):
        real = sf.read_at

        def fail_one(fd, name, *args):
            if name.startswith(sf.TITLES[M]):
                raise OSError(SENTINEL)
            return real(fd, name, *args)

        with patch.object(sf, "read_at", side_effect=fail_one):
            self.expect("verified", "extraction_failed")

    def test_record_grammar_and_fallback(self):
        for raw, status in [(b"", "malformed"), (b"z" * 513, "malformed"), (b"\xff", "malformed"),
                            (b'{"point":1,"point":2}', "malformed"), (b'[]', "unsupported_format"),
                            (payload(K, version=True), "malformed"), (payload(K, version=2), "unsupported_format"),
                            (payload(K, extra=SENTINEL), "malformed"), (payload(K, point=[]), "malformed"),
                            (payload(K, point=SENTINEL), "contradictory"), (payload(M), "contradictory"),
                            (payload(K, point="peak"), "contradictory"),
                            (payload(K, point="unobserved"), "unobserved")]:
            self.data[K] = raw
            self.expect(status)

    def test_unknown_shapes_local_to_a_bound_owner(self):
        for value in (None, False, [None], [{}]):
            self.rows[0]["attachments"] = value
            self.expect("unsupported_format")
        self.rows[0] = sample(K)
        self.rows[0]["attachments"][0]["suggestedHumanReadableName"] += ".txt"
        self.expect("unsupported_format")

    def test_duplicate_rows_and_titles(self):
        self.rows.append(sample(K))
        self.expect("contradictory")
        self.rows.pop()
        self.rows[0]["attachments"] *= 2
        self.expect("contradictory")

    def test_cross_case_title_rejects_both(self):
        self.rows[0]["attachments"][0]["suggestedHumanReadableName"] = sf.TITLES[M]
        self.expect("contradictory", "contradictory")

    def test_conflicting_owner_and_destination_metadata(self):
        self.views[0]["testPlanConfiguration"] = dict(configurationId="ID", configurationName="CFG")
        for field, value in (("testIdentifier", M), ("testIdentifierString", M), ("nodeIdentifier", M),
                             ("testName", "other"), ("targetName", "other"), ("deviceId", SENTINEL),
                             ("configurationName", "wrong"), ("configurationId", "wrong"), ("result", "Passed"),
                             ("testIdentifierURL", sample(K)["testIdentifierURL"] + "%28%29"),
                             ("nodeIdentifierURL", sample(M)["testIdentifierURL"])):
            for detail in (True, False):
                self.rows[0] = sample(K)
                obj = self.rows[0]["attachments"][0] if detail else self.rows[0]
                obj[field] = value
                self.expect("contradictory", "contradictory" if field == "testIdentifier" and not detail else "verified")

    def test_attachment_types_and_iteration(self):
        for field, value, reason in (("repetitionNumber", True, "unsupported_format"),
                                     ("repetitionNumber", 2, "unsupported_format"),
                                     ("arguments", [SENTINEL], "unsupported_format"),
                                     ("isAssociatedWithFailure", 1, "malformed")):
            self.rows[0] = sample(K)
            self.rows[0]["attachments"][0][field] = value
            self.expect(reason)

    def test_unrelated_bodies_are_never_read(self):
        self.rows[1]["attachments"].append(dict(suggestedHumanReadableName="TimeTraceHistoryMilliseconds",
                                                 exportedFileName="private.json"))
        with patch.object(sf, "read_at", wraps=sf.read_at) as read:
            self.expect()
            self.assertEqual([c.args[1] for c in read.call_args_list],
                             ["manifest.json", sf.TITLES[M] + ".json", sf.TITLES[K] + ".json"])

    def test_traversal_and_file_aliases(self):
        for name in ("../a", "/a", "a/b", "a\\b", ".a", "manifest.json", "a" * 241, 99):
            self.rows[0]["attachments"][0]["exportedFileName"] = name
            self.expect("malformed")
        self.rows[0]["attachments"][0]["exportedFileName"] = (sf.TITLES[M] + ".json").upper()
        self.expect("contradictory", "contradictory")

    def test_special_files_rejected_and_cleaned(self):
        from os import link, mkfifo

        def replace(folder):
            path = folder / (sf.TITLES[K] + ".json")
            path.unlink()
            create(path)

        self.effect = replace
        for create in (lambda p: p.symlink_to(self.root / "created"), lambda p: link(self.root / "created", p),
                       mkfifo, lambda p: p.mkdir()):
            self.expect("malformed")
            self.assertEqual((self.root / "created").read_text(), DEVICE)

    def test_unknown_wrapper_is_not_a_source_and_cannot_hide_a_record(self):
        self.views = failed({K: ["unrecognized wrapper TT8_" + POINT[K]], M: ["TT8_" + POINT[M]]})
        self.expect()
        self.rows = []
        self.expect("missing", "missing")

    def test_recognized_conflict_vetoes_only_its_own_method(self):
        self.views = failed({K: ["TT8_read_key_invalid"], M: ["TT8_" + POINT[M]]})
        self.expect("contradictory")
        self.views = failed({K: ["TT8_" + POINT[K]], M: ["TT8_" + POINT[M]]})
        suites = self.views[1]["testNodes"][0]["children"][0]["children"]
        leaf, = [c for group in suites for c in group["children"] if c["name"] == M.split("/")[-1] + "()"]
        leaf["children"][0]["name"] = "TT8_peak"
        self.expect("verified", "contradictory")
        self.views = failed({K: ["TT8_peak"], M: [SENTINEL]})
        self.expect("contradictory")

    def test_timed_out_and_nonzero_exports_unconditionally_disposed(self):
        for error in (subprocess.TimeoutExpired(SENTINEL, 1), subprocess.CalledProcessError(1, SENTINEL),
                      RuntimeError(SENTINEL)):
            def abort(folder):
                raise error
            self.effect = abort
            self.expect("extraction_failed", "extraction_failed")

    def test_expired_deadline_does_not_launch_export(self):
        with patch.object(sf.time, "monotonic", side_effect=[1, 22]):
            out = self.collect(0)
            self.assertEqual(out["attribution"]["keychain"], {"status": "extraction_failed"})

    def test_primary_survives_optional_reader_error(self):
        with patch.object(sf, "extract", side_effect=RuntimeError(SENTINEL)):
            data = self.collect(0)
        self.assertEqual(data["failed"], 2)
        self.assertNotIn("attribution", data)

    def test_bad_primary_never_promoted_by_a_record(self):
        for pair in (views(1, partial=True), views(1), (None, None)):
            self.views = pair
            self.assertNotIn("attribution", self.collect(0))
        self.views = failed({K: [SENTINEL]})
        self.views[0]["failedTests"] = 2
        self.assertEqual(self.collect(0)["bundle"], "invalid")
        self.assertEqual(self.collect(0, False)["bundle"], "not_inspected")
        (self.root / "test-command").write_text("command_timeout")
        self.assertEqual(self.collect(0)["bundle"], "not_inspected")

    def test_closed_projection_for_all_codes_and_illegal_combinations(self):
        for identity in (K, M):
            item = fe.reconcile("exit_65", *failed({identity: [SENTINEL]}), DEVICE, legacy_points=False)
            for code in ap.vocabulary(identity):
                value = item._replace(attribution=((identity, "verified", code),))
                if code == "warm_workload":
                    self.assertNotIn("attribution", fe.public(value))
                    continue
                self.assertEqual(fe.public(value)["attribution"][ap.NAMES[identity]]["point"], code)
            for malformed in ((identity, "unobserved", POINT[identity]), (identity, "verified", SENTINEL),
                              (identity, SENTINEL, ""), (identity, "verified", True),
                              (SENTINEL, "verified", POINT[identity]), (identity, "missing", SENTINEL)):
                self.assertNotIn("attribution", fe.public(item._replace(attribution=(malformed,))))
            valid = item._replace(attribution=((identity, "verified", POINT[identity]),))
            for changed in (dict(command="signal"), dict(counts=(105, 103, 1, 1)),
                            dict(points=((identity, POINT[identity]),)), dict(identities=(K if identity == M else M,))):
                with self.assertRaises(ValueError):
                    sf.project(valid._replace(**changed))

    def test_failure_attachment_contradicts_passing_replay(self):
        import types
        reader = types.SimpleNamespace(native_evidence=types.SimpleNamespace(
            TIMING="LogTests/testNativeReopenTimelineAndWriteMetrics()", regular=lambda p, n: p),
            parse_evidence=fe.contract()[0].parse_evidence)
        (self.root / "manifest.json").write_text(json.dumps(self.rows))
        with self.assertRaisesRegex(ValueError, "Unexpected failure record"):
            controller.replay_measurements(reader, self.root)

    def test_one_detail_cannot_supply_multiple_known_codes(self):
        self.data[M] = payload(M, point="read_key_invalid")
        self.views = failed({K: [SENTINEL], M: ["TT8_read_key_invalid", "TT8_readback"]})
        def metrics():
            return self.collect()["attribution"]["metrics"]
        self.assertEqual(metrics(), dict(status="verified", point="read_key_invalid"))
        suites = self.views[1]["testNodes"][0]["children"][0]["children"]
        leaf, = [c for group in suites for c in group["children"] if c["name"] == M.split("/")[-1] + "()"]
        leaf["children"][0]["failureText"] = "TT8_readback"
        self.expect("verified", "contradictory")

    def test_known_later_points_cannot_be_reported_first(self):
        for identity, ordered in ((M, ["read_key_invalid", "readback"]),
                                  (M, ["attributes_auth", "attribute_shape", "delete_auth"]),
                                  (M, ["warm_records", "insert_key_probe_auth"]),
                                  (M, ["warm_write", "warm_workload"]),
                                  (M, ["update_auth", "wrong_class_fixture", "wrong_class_accepted"]),
                                  (K, ["read_key_probe_entitlement", "dispose_auth"]),
                                  (K, ["insert_key_probe_entitlement", "initial_load", "key_present"])):
            self.views = failed({identity: ["TT8_" + tag for tag in reversed(ordered)]})
            for idx, tag in enumerate(ordered):
                self.data[identity] = payload(identity, point=tag)
                info = self.collect()["attribution"][ap.NAMES[identity]]
                expected = dict(status="contradictory") if idx else dict(status="verified", point=tag)
                self.assertEqual(info, expected, tag)
        self.data[M] = payload(M, point="warm_workload")
        self.views = failed({M: [SENTINEL]})
        self.assertEqual(self.collect()["attribution"]["metrics"], {"status": "contradictory"})

    def test_primary_device_and_configuration_resolve_conflicts_locally(self):
        self.views[1]["devices"][0].update(deviceName="Bound", osBuildNumber="Build")
        self.views[0]["testPlanConfiguration"] = dict(configurationName="Plan", configurationId="One")
        for field, value in (("deviceName", "Other"), ("osBuildNumber", "Other"), ("platform", "macOS"),
                             ("modelName", "Other"), ("osVersion", "26.6"), ("configurationId", "Two"),
                             ("configurationName", "Other")):
            self.rows[0] = sample(K)
            self.rows[0]["attachments"][0][field] = value
            self.expect("contradictory")

    def test_no_tiebreaker_between_inconsistent_exports(self):
        for key in ("configurationId", "configurationName", "deviceName", "osBuildNumber"):
            self.rows = [sample(K), sample(M)]
            self.rows[0][key] = "One"
            self.rows[1]["attachments"][0][key] = "Two"
            self.expect("contradictory", "contradictory")
            self.rows[0][key] = "Two"
            self.expect()
