# SPDX-License-Identifier: AGPL-3.0-only
"""Fictional local controls. Never launch Xcode, codesign or a simulator."""
from copy import deepcopy
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import test_r10 as f
import test_r12 as setup
import r14 as host
import r14_evidence as reader

K, M = f.K, f.M
KEY = "read_key_probe_entitlement"
MET = "insert_key_probe_entitlement"
EARLY = [KEY, "empty_key", "empty_marker", "initial_load", "key_present"]


def raw(doc):
    return json.dumps(doc, separators=(",", ":")).encode()


class Evidence(unittest.TestCase):
    def setUp(self):
        self.f = f.Calibration()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.rows = self.f.rows
        for row in self.rows:
            for detail in row["attachments"]:
                detail["suggestedHumanReadableName"] = detail["suggestedHumanReadableName"][:-5] + "_sample.json"
        self.setup_trace(K, [KEY], "read_entitlement")
        self.setup_trace(M, [MET], "add_parameter")

    def path(self, i):
        return self.f.m / ("TimeTraceR14" + f.ap.NAMES[i].capitalize() + ".r14")

    def setup_trace(self, i, events, original):
        doc = dict(version=1, method=i, control=f.ev.CONTROL[i], host="match",
                   original=original, events=events)
        self.path(i).write_bytes(raw(doc))
        for mirror in (True, False):
            p = self.f.record(i, mirror=mirror)
            if events:
                p.write_bytes(f.raw(i, events[0]))
            else:
                p.unlink()
        if not events:
            self.rows[int(i == M)]["attachments"].pop()
        return doc

    def messages(self, summary, leaf, detail=None, identity=K):
        s, t = self.f.views
        issue, = [r for r in s["testFailures"] if f.ev.fe.failed_identity(r, f.ev.PAIR) == identity]
        issue["failureText"] = summary
        cases = t["testNodes"][0]["children"][0]["children"][0]["children"]
        item, = [c for c in cases if c["name"] == identity.split("/")[-1] + "()"]
        child, = item["children"]
        child["name"] = leaf
        if detail is not None:
            child["failureText"] = detail

    def get(self, code="exit_65", name="keychain", cleanup="passed", fds=None):
        (self.f.x / "manifest.json").write_bytes(raw(self.rows))
        items = reader.observe(code, *self.f.views, f.DEVICE, None, *(fds or self.f.fds), self.f.window)
        self.state = dict(command=code, observations=items, stage="complete",
                          simulator_cleanup=cleanup, scratch_cleanup=cleanup)
        line = host.wire(self.state, "id_only")
        self.assertTrue(line.startswith("TimeTrace R14 "))
        self.assertLessEqual(len(line) + 1, 1280)
        for private in (f.SENTINEL, f.DEVICE, str(self.f.root), "TT8_", "TimeTraceR", "test://",
                        "org.example", "Tests/", ".json", "failureText"):
            self.assertNotIn(private, line)
        self.body = json.loads(line.split(" ", 2)[2])
        self.assertEqual(self.body["qualification"], "withheld")
        self.assertEqual(self.body["command"], code)
        return self.body[name]

    def reject(self, field, value):
        row = self.get()
        self.assertEqual(row[field], value)
        self.assertNotIn("point", row)
        self.assertNotIn("original", row)
        self.assertEqual(self.body["metrics"]["point"], MET)

    def test_separate_original_and_probe(self):
        for status in f.ap.STATUS:
            self.setup_trace(M, [MET], "add_" + status)
            row = self.get(name="metrics")
            self.assertEqual((row["point"], row["original"]), (MET, "add_" + status))
            self.assertEqual(row["attribution"], "mirror")
            self.assertEqual(row["comparison"], ["same", "same"])
            self.assertEqual(row["export"], ["content", "content"])

    def test_exact_export_and_mirror(self):
        for row in self.rows:
            for detail in row["attachments"]:
                detail["suggestedHumanReadableName"] = detail["exportedFileName"]
        self.assertEqual(self.get()["attribution"], "both")
        self.assertEqual(self.get(fds=(self.f.fds[0], None))["attribution"], "export")
        self.assertNotIn("original", self.body["metrics"])
        self.assertEqual(self.get(fds=(None, self.f.fds[1]))["attribution"], "mirror")

    def test_adapter_update_vs_marker_read(self):
        for origin in ("update_entitlement", "read_parameter"):
            self.setup_trace(K, ["replace_marker_unavailable", "initial_load", "initial_marker",
                                 "authenticated_save"], origin)
            self.assertEqual(self.get()["original"], origin)
        self.setup_trace(K, ["read_key_invalid", "initial_load", "key_present"], "none")
        self.assertEqual(self.get()["original"], "none")

    def test_observation_binds_operation_and_error(self):
        for invalid in ("read_absent", "add_ok", "entitlement", "update_other", "none", "ambiguous"):
            self.setup_trace(K, [KEY], invalid)
            self.reject("trace", "binding")

    def test_first_record_and_later_cleanup(self):
        self.setup_trace(K, EARLY + ["dispose_interaction", "dispose_entitlement"], "read_entitlement")
        self.messages("TT8_dispose_interaction", "TT8_empty_key")
        row = self.get()
        self.assertEqual((row["point"], row["follow"], row["marker"]), (KEY, "cleanup", "subset"))
        self.assertEqual(row["original"], "read_entitlement")

    def test_partial_view_requires_complete_ordered_trace_and_comparison(self):
        self.setup_trace(K, EARLY, "read_auth")
        self.messages("TT8_empty_key", "TT8_empty_marker")
        self.assertEqual(self.get()["marker"], "subset")
        self.assertEqual(self.get(fds=(None, self.f.fds[1]))["marker"], "views_disagree")
        self.path(K).unlink()
        self.reject("marker", "views_disagree")

    def test_unobserved_later_marker_is_never_spliced(self):
        self.messages("TT8_dispose_auth", "TT8_dispose_auth")
        self.reject("marker", "not_recorded")
        self.path(K).unlink()
        self.reject("marker", "anchor_missing")

    def test_cleanup_cannot_be_first_then_body(self):
        for replay in ([KEY, "dispose_auth", "empty_key"], [KEY, "initial_load", "empty_marker"],
                       ["dispose_auth", KEY], [KEY, "dispose_auth", "dispose_parameter", "dispose_other"]):
            self.setup_trace(K, replay, "none" if replay[0] != KEY else "read_parameter")
            self.reject("trace", "sequence")

    def test_unexpected_method_and_false_control(self):
        doc = json.loads(self.path(K).read_bytes())
        for change in (dict(method=M), dict(control=f.ev.CONTROL[M]), dict(method=K+"()"),
                       dict(repetitionNumber=2), dict(events=["read_key_probe_auth"])):
            self.path(K).write_bytes(raw(dict(doc, **change)))
            self.reject("trace", "binding")

    def test_trace_uses_canonical_bounded_fresh_bytes(self):
        path = self.path(K)
        original = path.read_bytes()
        for b in (b"{}", original + b"\n", original.replace(b'"version":1', b'"version":true'),
                  b"z"*1025, b'{"version":1,' + original[1:], b"\xff"):
            path.write_bytes(b)
            self.assertNotIn("point", self.get())
        path.write_bytes(original)
        os.utime(path, ns=(1, 1))
        self.reject("trace", "stale")
        path.unlink()
        path.symlink_to(self.path(M))
        self.reject("trace", "malformed")

    def test_duplicate_overlong_and_invalid_notes(self):
        doc = json.loads(self.path(K).read_bytes())
        for values in ([KEY, KEY], [KEY]*17, [KEY, MET + "_bad"], [KEY, "warm_write"], [KEY, True]):
            self.path(K).write_bytes(raw(dict(doc, events=values)))
            self.reject("trace", "malformed")

    def test_runtime_host_mismatch_is_veto(self):
        p = self.path(K)
        p.write_bytes(p.read_bytes().replace(b'"match"', b'"mismatch"'))
        self.reject("trace", "host_mismatch")

    def test_missing_trace_never_reconstructs_original(self):
        self.path(K).unlink()
        row = self.get()
        self.assertEqual((row["point"], row["trace"]), (KEY, "missing"))
        self.assertNotIn("original", row)

    def test_missing_control_cannot_be_replaced_by_trace(self):
        self.f.record(K, 0, True).unlink()
        self.rows[0]["attachments"].pop(0)
        self.reject("attribution", "unavailable")

    def test_bad_mirror_export_and_repetition_veto(self):
        self.f.record(K, mirror=True).write_bytes(f.raw(K, "initial_load"))
        self.reject("attribution", "conflict")
        self.f.record(K, mirror=True).write_bytes(f.raw(K, KEY))
        self.rows[0]["repetitionNumber"] = 2
        self.reject("attribution", "withheld")
        self.rows[0]["deviceId"] = f.SENTINEL
        self.assertNotIn("point", self.get())

    def test_secondary_error_cannot_erase_either_failure(self):
        with patch.object(reader, "markers", side_effect=RuntimeError(f.SENTINEL)):
            self.assertEqual(self.get(cleanup="failed")["marker"], "validator_error")
        for name in ("metrics", "keychain"):
            self.assertEqual(self.body[name]["outcome"], "failed")
            self.assertNotIn("point", self.body[name])
        self.assertEqual(self.body["simulator_cleanup"], "failed")
        self.assertEqual(self.body["scratch_cleanup"], "failed")

    def test_exact_marker_and_missing_marker_differ(self):
        self.assertEqual(self.get()["marker"], "absent")
        self.messages("TT8_"+KEY, "failed - TT8_"+KEY)
        self.assertEqual(self.get()["marker"], "match")

    def test_foreign_and_unrecognized_markers(self):
        for text, result in (("TT8_warm_reload", "foreign"), ("TT8_unreviewed", "unsupported"),
                             ("TT8_"+KEY+" TT8_"+KEY, "unsupported")):
            self.messages(text, f.SENTINEL)
            self.reject("marker", result)

    def test_wrapped_tag_is_only_a_veto_screen(self):
        self.messages(f.SENTINEL+" TT8_"+KEY, f.SENTINEL)
        self.assertEqual(self.get()["marker"], "wrapper")
        self.path(K).unlink()
        self.reject("marker", "unsupported")

    def test_contradictory_detail_even_when_both_tags_seen(self):
        self.setup_trace(K, EARLY, "read_auth")
        for second in ("TT8_empty_key", "unexpected TT8_empty_key"):
            self.messages("TT8_"+KEY, "TT8_"+KEY, second)
            self.reject("marker", "detail_conflict")

    def test_marker_exception_isolated(self):
        real = reader.markers
        def fail_one(identity, *args):
            if identity == K:
                raise RuntimeError(f.SENTINEL)
            return real(identity, *args)
        with patch.object(reader, "markers", side_effect=fail_one):
            self.reject("marker", "validator_error")

    def test_legacy_order_and_multiple_status_veto(self):
        self.assertEqual(reader.veto(K, "empty_key", {"empty_key", KEY}), "ordering")
        self.assertEqual(reader.veto(K, KEY, {KEY, "read_key_probe_auth"}), "multiple_status")
        self.assertEqual(reader.veto(K, KEY, {KEY, "key_length"}), "cascade_unknown")

    def test_passing_companion_and_both_pass(self):
        for identity in (K, M):
            self.setup_trace(identity, [], "none")
            self.f.views = f.pair([M] if identity == K else [])
            row = self.get("exit_65" if identity == K else "exit_0")
            self.assertEqual(row["outcome"], "passed")
            self.assertEqual(row["trace"], "verified")
            self.assertNotIn("point", row)
        with self.assertRaises(ValueError):
            self.get("exit_65")

    def test_upstream_execution_binding(self):
        s, t = self.f.views
        plan = t["testNodes"][0]
        bundle = plan["children"][0]
        for obj in (s, t, plan, bundle, bundle["children"][0], s["devicesAndConfigurations"][0]):
            for key, val in (("repetitionNumber", 5), ("executionId", f.SENTINEL),
                             ("deviceId", f.SENTINEL), ("targetName", "Unrelated")):
                obj[key] = val
                if key == "targetName":
                    with self.assertRaises(ValueError):
                        self.get()
                    del obj[key]
                    continue
                self.assertEqual(self.get()["binding"], "primary_binding")
                for name in ("metrics", "keychain"):
                    self.assertNotIn("point", self.body[name])
                del obj[key]

    def test_no_failed_command_upgrade(self):
        for code in ("exit_0", "timeout", "signal"):
            with self.assertRaises(ValueError):
                self.get(code)

    def test_wire_rechecks_bounded_classifications(self):
        self.get()
        for field, value in (("original", "add_parameter"), ("original", "read_absent"),
                             ("trace", "missing"), ("marker", "validator_error"), ("marker", "subset"),
                             ("attribution", "both"), ("unknown", True), ("point", f.SENTINEL),
                             ("follow", f.SENTINEL)):
            bad = deepcopy(self.state)
            bad["observations"]["keychain"][field] = value
            with self.assertRaises(ValueError):
                host.wire(bad, "unavailable")
        for invalid in (None, f.SENTINEL, True):
            with self.assertRaises(ValueError):
                host.wire(self.state, invalid)


class Simulator(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.app = self.folder / "derived/Build/Products/Debug-iphonesimulator/TimeTrace.app"
        self.target = self.app / "PlugIns/TimeTraceTests.xctest"
        for directory, suffix in ((self.app, ""), (self.target, "Tests")):
            directory.mkdir(parents=True)
            (directory / ("TimeTrace"+suffix)).write_bytes(b"fixture")
            self.plist(directory, CFBundleExecutable="TimeTrace"+suffix, CFBundleIdentifier=host.HOST+suffix,
                       CFBundleSupportedPlatforms=["iPhoneSimulator"])
        self.display = b"Identifier=" + host.HOST.encode() + b"\nSignature=adhoc\nTeamIdentifier=not set\n"

    def plist(self, folder, **fields):
        (folder / "Info.plist").write_bytes(plistlib.dumps(fields))

    def test_host_and_bundle(self):
        self.assertEqual(host.product(self.folder), self.app)
        for wrong in ("org.example.other", host.HOST):
            self.plist(self.target, CFBundleExecutable="TimeTraceTests", CFBundleIdentifier=wrong,
                       CFBundleSupportedPlatforms=["iPhoneSimulator"])
            with self.assertRaises(ValueError):
                host.product(self.folder)

    def test_device_and_profile_refusal(self):
        profile = self.app / "embedded.mobileprovision"
        profile.write_bytes(b"fictional")
        with self.assertRaises(ValueError):
            host.product(self.folder)
        profile.unlink()
        self.plist(self.app, CFBundleExecutable="TimeTrace", CFBundleIdentifier=host.HOST,
                   CFBundleSupportedPlatforms=["iPhoneOS"])
        with self.assertRaises(ValueError):
            host.product(self.folder)

    def test_static_display_is_only_a_hint(self):
        fields = {"application-identifier": host.HOST, "keychain-access-groups": ["group"]}
        for which in ("id_group", "id_only", "group_only", "neither"):
            data = {k:v for k,v in fields.items() if which == "id_group" or
                    which == "id_only" and k.startswith("app") or which == "group_only" and k.startswith("key")}
            self.assertEqual(host.entitlement_hint(plistlib.dumps(data)), which)
        for key, value in (("application-identifier", "bad."+host.HOST), ("application-identifier", True),
                           ("keychain-access-groups", ["*"]), ("keychain-access-groups", ["group"]*2)):
            self.assertEqual(host.entitlement_hint(plistlib.dumps({key:value})), "unresolved")
        self.assertEqual(host.entitlement_hint(b"private"), "unresolved")

    def test_display_reads_only_and_has_bounded_time(self):
        responses = [subprocess.CompletedProcess([], 0, b"", self.display),
                     subprocess.CompletedProcess([], 1, b"", b"")]
        with patch.object(subprocess, "run", side_effect=responses) as call:
            self.assertEqual(host.signature(self.app, time.monotonic()+8), "unavailable")
        for c in call.call_args_list:
            self.assertEqual(c.args[0][:2], ["/usr/bin/codesign", "--display"])
            self.assertTrue(0 < c.kwargs["timeout"] <= 4)
            self.assertTrue(c.kwargs["capture_output"])

    def test_credential_and_identity_mismatch_rejected(self):
        for bad in (b"", self.display+b"Authority=fictional", self.display+b"TeamIdentifier=unexpected",
                    self.display.replace(b"adhoc", b"unexpected"), self.display.replace(b"org.", b"other.")):
            with patch.object(host, "display", return_value=subprocess.CompletedProcess([], 0, b"", bad)):
                with self.assertRaises(ValueError):
                    host.signature(self.app, time.monotonic()+8)

    def run_work(self, state, inspection=None):
        profile = host.Focused()
        profile.source = self.folder / "observed"
        commands = []
        def mock(args, **opts):
            commands.append(args)
            self.assertEqual(opts["cwd"], profile.source)
            self.assertEqual(opts["stdout"], subprocess.DEVNULL)
            return subprocess.CompletedProcess(args, 0 if len(commands) == 1 else -1)
        with patch.object(profile, "verify_inputs"), patch.object(host, "signature", return_value="id_group",
                side_effect=inspection), patch.object(subprocess, "run", mock):
            host.driver.workload(self.folder, setup.PHONE, None, state, profile)
        return commands, profile

    def test_only_simulator_local_identity(self):
        state = dict(work_deadline=time.monotonic()+300, build_deadline=time.monotonic()+45)
        calls, profile = self.run_work(state)
        self.assertEqual([c[-1] for c in calls], ["build-for-testing", "test-without-building"])
        self.assertEqual(profile.hint, "id_group")
        for args in calls:
            self.assertIn("CODE_SIGN_IDENTITY=-", args)
            self.assertIn("DEVELOPMENT_TEAM=", args)
            self.assertFalse(any(v.startswith(("CODE_SIGNING_", "-allowProvisioning")) for v in args))
            self.assertIn("platform=iOS Simulator,id="+setup.PHONE, args)
        self.assertEqual([v[14:] for v in calls[1] if v.startswith("-only-testing:")], sorted([K,M]))
        for extra in ("-allowProvisioningUpdates", "DEVELOPMENT_TEAM=fictional", "CODE_SIGNING_ALLOWED=NO"):
            with self.assertRaises(ValueError):
                host.guard(calls[0][:-1]+[extra], setup.PHONE, self.folder)
        for bad in ("Release", "generic/platform=iOS"):
            args = list(calls[0][:-1])
            args[args.index("Debug" if bad=="Release" else "-destination")+int(bad!="Release")] = bad
            with self.assertRaises(ValueError):
                host.guard(args, setup.PHONE, self.folder)

    def test_configuration_injection_blocked(self):
        for k in ("XCODE_XCCONFIG_FILE", "CODE_SIGN_IDENTITY", "DEVELOPMENT_TEAM", "PROVISIONING_PROFILE_SPECIFIER"):
            state = dict(work_deadline=time.monotonic()+600)
            with patch.dict(os.environ, {k:f.SENTINEL}), self.assertRaises(ValueError):
                self.run_work(state)
            self.assertEqual(state["reason"], "settings_rejected")

    def test_no_fallback_after_inspection_error(self):
        for exc, reason in ((ValueError(), "signature_rejected"), (TimeoutError(), "inspection_timeout")):
            state = dict(work_deadline=time.monotonic()+600, build_deadline=time.monotonic()+45, command="not_run")
            with self.assertRaises(ValueError):
                self.run_work(state, inspection=exc)
            self.assertEqual((state["command"], state["reason"]), ("not_run", reason))

    def test_budget_still_clips_test_launch(self):
        state = dict(work_deadline=1200, build_deadline=960, setup_deadline=600, command="not_run")
        with patch.object(host.time, "monotonic", side_effect=[590,959,960]), self.assertRaises(TimeoutError):
            self.run_work(state)
        self.assertEqual(state["reason"], "test_budget")
        self.assertEqual(state["command"], "not_run")

    def test_contract_does_not_claim_signature_before_build(self):
        partial = dict(stage="compilation", command="not_run", reason="product_rejected",
                       simulator_cleanup="passed", scratch_cleanup="failed")
        with self.assertRaises(ValueError):
            host.wire(partial, "neither")
        self.assertNotIn("signature", host.wire(partial, None))


class OrderedTrace(unittest.TestCase):
    def test_impossible_sequence_after_initial_identity(self):
        for events in ([KEY, "authenticated_reopen", "key_changed"],
                       ["dispose_interaction", "key_present"], [KEY, "empty_marker", "empty_key"]):
            self.assertFalse(reader.sequence(K, events))
        for events in (["update_entitlement", "delete_auth", "wrong_class_error"],
                       ["update_unavailable", "wrong_class_fixture", "reread_absent"],
                       ["read_key_probe_auth", "wrong_class_fixture", "readback"]):
            self.assertFalse(reader.sequence(M, events))

    def test_repeated_measurements_and_distinct_cleanup_accounts(self):
        self.assertTrue(reader.sequence(M, ["warm_order", "warm_records"]))
        self.assertTrue(reader.sequence(K, ["dispose_interaction", "dispose_entitlement"]))
        self.assertTrue(reader.sequence(M, ["update_unavailable", "wrong_class_fixture", "wrong_class_accepted"]))

    def test_duplicate_plist_keys_rejected(self):
        with self.assertRaises(ValueError):
            plistlib.loads(b"<plist><dict><key>Key</key><false/><key>Key</key><true/></dict></plist>",
                           dict_type=host.Unique)
