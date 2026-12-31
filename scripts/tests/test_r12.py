# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic controller paths only. No Apple process, inventory or user data."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_r11 import r, GOOD, SENTINEL
from test_r10 import K, M

PHONE = "abcdef01-1234-4321-beef-123456789abc"
OTHER = "12345678-1234-4321-beef-123456789abc"
RT = r.IOS + "26-5"
NAME = "TimeTrace-fictional"
BASE = dict(udid=PHONE, name=NAME, deviceTypeIdentifier=r.MODEL, state="Booted", isAvailable=True)
CAPS = dict(xcode=120, sdk=120, runtimes=180, devicetypes=120, create=180, boot=180, bootstatus=240,
            devices=180, appearance_set=180, appearance_read=180, build=960, test=1200, delete=60)


def inventory(*rows):
    return json.dumps({"devices": {RT: list(rows)}})


class BootInventory(unittest.TestCase):
    def reject(self, raw, reason, stage="device_identity"):
        state = {}
        with self.assertRaises(ValueError):
            r.verify_boot(state, raw, PHONE, RT, NAME)
        self.assertEqual(state, dict(stage=stage, reason=reason))

    def test_exact_target_with_unrelated_rows(self):
        groups = {RT: [BASE], r.IOS+"17-0": [dict(BASE, name="unrelated", udid=OTHER, isAvailable=False)]}
        r.verify_boot({}, json.dumps({"devices": groups}), PHONE, RT, NAME)
        minimal = {k: v for k, v in BASE.items() if k != "isAvailable"}
        r.verify_boot({}, inventory(minimal), PHONE, RT, NAME)

    def test_duplicate_key_invalid_number_and_boundaries(self):
        for raw in ["{", '{"devices":{},"devices":{}}', '{"devices":{},"extra":NaN}',
                    '{"devices":{},"extra":1e500}', "["*3000+"]"*3000, None, "\ud801",
                    " "*(4*1024**2)+inventory(BASE), inventory(BASE).replace('"udid":', '"udid":null,"udid":')]:
            self.reject(raw, "malformed_inventory", "device_decoding")
        self.reject(inventory(*([BASE]*4097)), "malformed_inventory", "device_structure")
        self.reject(json.dumps(dict(devices={str(k): [] for k in range(4097)})),
                    "malformed_inventory", "device_structure")

    def test_unsupported_group_and_row_format(self):
        for raw in ("[]", "null", "{}", '{"devices":[]}', '{"devices":{"key":{}}}', inventory(None),
                    inventory({}), inventory(dict(BASE, udid=4))):
            self.reject(raw, "unsupported_format", "device_structure")
        for value in (PHONE.replace("-", ""), "{"+PHONE+"}", " ", PHONE+"\n"):
            self.reject(inventory(dict(BASE, udid=value)), "malformed_inventory", "device_structure")

    def test_match_has_required_typed_fields(self):
        for k in ("name", "deviceTypeIdentifier", "state"):
            self.reject(inventory({a: b for a, b in BASE.items() if a != k}), "unsupported_format")
            for v in (None, "", False, []):
                self.reject(inventory(dict(BASE, **{k: v})), "unsupported_format")
        for bad in (0, 1, None, "true", []):
            self.reject(inventory(dict(BASE, isAvailable=bad)), "unsupported_format")
        self.reject(inventory(dict(BASE, availability="unrecognized")), "unsupported_format")

    def test_never_accept_duplicate_identity_even_across_groups(self):
        for copy in (BASE, dict(BASE, udid=PHONE.upper()), dict(BASE, udid=OTHER),
                     dict(BASE, name="wrong", state="Shutdown", isAvailable=False)):
            self.reject(inventory(BASE, copy), "device_ambiguous")
            self.reject(json.dumps({"devices": {RT: [BASE], r.IOS+"17-0": [copy]}}), "device_ambiguous")

    def test_no_cross_runtime_fallback(self):
        self.reject('{"devices":{}}', "runtime_missing")
        self.reject(inventory(), "device_missing")
        for runtime in (RT+"-0", r.IOS+"26-4"):
            self.reject(json.dumps({"devices": {RT: [], runtime: [BASE]}}), "runtime_mismatch")
            for field in ("runtime", "runtimeIdentifier"):
                self.reject(inventory(dict(BASE, **{field: runtime})), "runtime_mismatch")

    def test_identity_must_match_all_dimensions(self):
        for edit, reason in [(dict(name=NAME+" "), "name_mismatch"),
                             (dict(deviceTypeIdentifier=r.MODEL+"-Pro"), "model_mismatch"),
                             (dict(udid=OTHER), "identifier_mismatch"), (dict(udid=PHONE.upper()), "identifier_mismatch"),
                             (dict(udid=OTHER, name="unrelated"), "device_missing"),
                             (dict(state="Shutdown"), "not_booted"), (dict(state="Booting"), "not_booted"),
                             (dict(isAvailable=False), "device_unavailable"),
                             (dict(availabilityError=SENTINEL), "device_unavailable")]:
            self.reject(inventory(dict(BASE, **edit)), reason)


class Controller(unittest.TestCase):
    def drive(self, *, faults=None, spend=None, delete=False, scratch=False, conflict=False):
        faults, spend = faults or {}, spend or {}
        clock = [100.0]
        self.calls = {}
        self.args = {}
        name = []
        self.secret = SENTINEL

        def run(label, args, timeout, value):
            self.assertNotIn(label, self.calls)
            self.calls[label] = timeout
            self.args[label] = args
            clock[0] += spend.get(label, 0)
            item = faults.get(label, value)
            if isinstance(item, BaseException):
                raise item
            return item

        def fake(*args, timeout, inventory=False, discard=False):
            if args[0] == "xcodebuild":
                return run("xcode", args, timeout, r.q.REQUIRED_XCODE)
            if args[1] == "--sdk":
                return run("sdk", args, timeout, r.q.REQUIRED_SDK)
            op = args[2]
            if op == "create":
                name.append(args[3])
                self.assertEqual(args[4:], (r.MODEL, RT))
                return run(op, args, timeout, PHONE)
            if op == "list":
                self.assertTrue(inventory)
                key = args[3]
                if key == "devices":
                    device = dict(BASE, name=name[0])
                    value = json.dumps(dict(devices={RT: [device]}))
                else:
                    value = GOOD[("runtimes", "devicetypes").index(key)]
                return run(key, args, timeout, value)
            self.assertEqual(args[3], PHONE)
            if op == "ui":
                op = "appearance_set" if args[-1] == "light" else "appearance_read"
            self.assertIs(discard, op != "appearance_read")
            return run(op, args, timeout, OSError(SENTINEL) if op == "delete" and delete else "light")

        def build(args, **kwargs):
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            label = "build" if args[-1] == "build-for-testing" else "test"
            return run(label, args, kwargs["timeout"], subprocess.CompletedProcess(args, 0 if label == "build" else 65))

        def tools(command, track):
            self.assertEqual(track, "current")
            command("xcodebuild", "-version")
            command("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version")
            if "selection" in faults:
                raise ValueError(SENTINEL)

        remove = r.shutil.rmtree
        def dispose(path):
            remove(path)
            if scratch:
                raise OSError(SENTINEL)

        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(RUNNER_TEMP=tmp)), \
                patch.object(r, "host"), patch.object(r, "checkout"), patch.object(r.q, "toolchain", tools), \
                patch.object(r.shutil, "disk_usage", return_value=type("Usage", (), {"free": 20*1024**3})), \
                patch.object(r.shutil, "rmtree", side_effect=dispose), patch.object(r, "command", fake), \
                patch.object(subprocess, "run", build), patch.object(r.time, "monotonic", lambda: clock[0]), \
                patch.object(r.os.path, "lexists", return_value=conflict), \
                patch.object(r, "inspect", side_effect=faults.get("evidence", ValueError(SENTINEL))), \
                redirect_stdout(stream), redirect_stderr(stream):
            result = r.public(r.execute())
            self.assertFalse(list(Path(tmp).iterdir()))
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(result["qualification"], "withheld")
        self.assertEqual(result["scope"], "focused_pair")
        self.assertEqual(result["scratch_cleanup"], "failed" if scratch else "passed")
        self.assertLess(len(json.dumps(result)), 320)
        for secret in [PHONE, r.MODEL, RT, SENTINEL, tmp, *name]:
            self.assertNotIn(secret, json.dumps(result))
        if "delete" in self.calls:
            self.assertEqual(self.calls["delete"], 60)
            self.assertEqual(result["simulator_cleanup"], "failed" if delete else "passed")
        return result

    def expect(self, stage, reason, *, command="not_run", **kwargs):
        obj = self.drive(**kwargs)
        self.assertEqual((obj["stage"], obj.get("reason"), obj["command"]), (stage, reason, command))
        if stage not in ("compilation", "test_execution", "evidence"):
            self.assertNotIn("build", self.calls)
        if stage not in ("test_execution", "evidence") or command == "not_run":
            self.assertNotIn("test", self.calls)
        if stage in ("toolchain", "creation", "device_type_enumeration", "runtime_enumeration"):
            self.assertNotIn("delete", self.calls)
        else:
            self.assertIn("delete", self.calls)
        return obj

    def test_pins_launch_sequence_and_caps(self):
        self.expect("evidence", "rejected", command="exit_65")
        self.assertEqual(self.calls, CAPS)
        self.assertEqual(list(self.calls), list(CAPS))
        for label in ("build", "test"):
            args = self.args[label]
            self.assertIn("SWIFT_STRICT_CONCURRENCY=complete", args)
            self.assertIn("CODE_SIGNING_ALLOWED=NO", args)
            self.assertIn("CODE_SIGNING_REQUIRED=NO", args)
            self.assertIn("SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) TIMETRACE_R10", args)
            self.assertEqual(args[args.index("-destination-timeout")+1], "180")
            self.assertEqual(args[args.index("-configuration")+1], "Debug")
            self.assertEqual(args[args.index("-destination")+1], "platform=iOS Simulator,id="+PHONE)
            self.assertEqual(args[args.index("-parallel-testing-enabled")+1], "NO")
        self.assertEqual([s[14:] for s in self.args["test"] if s.startswith("-only-testing:")], sorted([K, M]))

    def test_setup_errors_do_not_reach_build(self):
        cases = [("xcode", "toolchain"), ("sdk", "toolchain"), ("create", "creation"),
                 ("boot", "boot_request"), ("bootstatus", "boot_status"), ("devices", "device_enumeration"),
                 ("appearance_set", "appearance_set"), ("appearance_read", "appearance_read")]
        for op, stage in cases:
            for err, reason in [(subprocess.TimeoutExpired(SENTINEL, 1), "timeout"),
                                (subprocess.CalledProcessError(65, SENTINEL), "nonzero"),
                                (OSError(SENTINEL), "invocation_error")]:
                with self.subTest(command=op, reason=reason):
                    obj = self.expect(stage, reason, faults={op: err})
                    if op == "create":
                        self.assertEqual(obj["simulator_cleanup"], "unconfirmed")
                    self.assertEqual([k for k in self.calls if k != "delete"], list(CAPS)[:list(CAPS).index(op)+1])

    def test_creation_receipt_must_be_canonical(self):
        for value in ("", " ", None, "{"+PHONE+"}", PHONE+" "+OTHER, UnicodeError(SENTINEL)):
            obj = self.expect("creation", "invalid_identifier", faults={"create": value})
            self.assertEqual(obj["simulator_cleanup"], "unconfirmed")
            self.assertNotIn("boot", self.calls)

    def test_toolchain_and_appearance_mismatch(self):
        self.expect("toolchain", "identity_inconsistent", faults={"selection": True})
        self.expect("toolchain", "unsupported_format", faults={"xcode": UnicodeError()})
        for value in (None, "", "automatic", "light\ndark", UnicodeError(SENTINEL)):
            self.expect("appearance_validation", "unsupported_format", faults={"appearance_read": value})
        self.expect("appearance_validation", "mismatch", faults={"appearance_read": "Dark"})

    def test_boot_failures_survive_both_cleanup_errors(self):
        for op, bad, stage, reason in [
                ("boot", OSError(SENTINEL), "boot_request", "invocation_error"),
                ("bootstatus", TimeoutError(), "boot_status", "timeout"),
                ("devices", UnicodeError(), "device_decoding", "malformed_inventory"),
                ("devices", "{", "device_decoding", "malformed_inventory"),
                ("devices", "{}", "device_structure", "unsupported_format"),
                ("devices", inventory(), "device_identity", "device_missing"),
                ("devices", inventory(BASE), "device_identity", "name_mismatch")]:
            self.expect(stage, reason, faults={op: bad}, scratch=True, delete=True)
            self.assertNotIn("appearance_set", self.calls)

    def test_dispatch_clipped_by_shared_setup_budget(self):
        spend = dict(xcode=80, sdk=60, runtimes=120, devicetypes=60, create=120, boot=100)
        self.expect("boot_status", "setup_timeout", faults={"bootstatus": TimeoutError()}, spend=spend)
        self.assertEqual(self.calls["bootstatus"], 60)
        self.assertNotIn("devices", self.calls)
        self.expect("device_enumeration", "setup_exhausted", spend=dict(spend, bootstatus=60))
        self.assertNotIn("devices", self.calls)
        self.expect("creation", "setup_exhausted", spend={"devicetypes": 600})
        self.assertNotIn("create", self.calls)

    def test_budget_blocks_at_inventory_and_boot_boundaries(self):
        for stage, op, before in [("runtime_enumeration", "runtimes", "sdk"),
                                  ("device_type_enumeration", "devicetypes", "runtimes"),
                                  ("boot_request", "boot", "create"), ("boot_status", "bootstatus", "boot"),
                                  ("appearance_set", "appearance_set", "devices"),
                                  ("appearance_read", "appearance_read", "appearance_set")]:
            self.expect(stage, "setup_exhausted", spend={before: 600})
            self.assertNotIn(op, self.calls)
            self.expect(stage, "setup_timeout", spend={before: 599}, faults={op: TimeoutError()})
            self.assertEqual(self.calls[op], 1)

    def test_exhausted_setup_cannot_steal_workload_time(self):
        self.expect("compilation", "setup_exhausted", spend={"appearance_read": 600})
        self.expect("evidence", "rejected", command="exit_65", spend={"appearance_read": 599, "build": 360})
        self.assertEqual((self.calls["build"], self.calls["test"]), (361, 241))
        self.expect("test_execution", "test_budget", spend={"appearance_read": 599, "build": 361})
        self.assertEqual(self.calls["build"], 361)

    def test_compile_and_launch_failures_and_cleanup(self):
        for value, reason in [(TimeoutError(), "timeout"), (subprocess.CalledProcessError(65, SENTINEL), "nonzero"),
                              (OSError(SENTINEL), "invocation_error"), (subprocess.CompletedProcess([], False), "invalid_status")]:
            self.expect("compilation", reason, faults={"build": value}, delete=True, scratch=True)
        self.expect("test_execution", "result_conflict", conflict=True)
        for value, code in [(TimeoutError(), "timeout"), (OSError(SENTINEL), "invocation_error"),
                            (subprocess.CompletedProcess([], -2), "signal")]:
            self.expect("test_execution", None, command=code, faults={"test": value}, delete=True, scratch=True)
        self.expect("test_execution", "invalid_status", command="unknown",
                    faults={"test": subprocess.CompletedProcess([], False)})

    def test_late_command_keeps_exit_and_leaves_cleanup_time(self):
        self.expect("evidence", "work_exhausted", command="exit_65", spend={"test": 1201}, delete=True)
        self.assertEqual(self.calls["delete"], 60)

    def test_evidence_failure_never_replaces_command(self):
        for status, code in [(65, "exit_65"), (0, "exit_0"), (1, "nonzero")]:
            for exc, reason in [(TimeoutError(), "timeout"), (OSError(SENTINEL), "unavailable"),
                                (ValueError(SENTINEL), "rejected")]:
                self.expect("evidence", reason, command=code, delete=True, scratch=True,
                            faults={"test": subprocess.CompletedProcess([], status), "evidence": exc})

    def test_every_stage_rejects_wrong_or_extra_fields(self):
        for stage, options in r.FAILURES.items():
            for reason in options:
                code, sim = "not_run", "passed"
                if stage in r.DISCOVERY or stage == "toolchain":
                    sim = "not_started"
                if stage == "creation":
                    sim = "not_started" if reason == "setup_exhausted" else "unconfirmed"
                if stage == "test_execution" and reason == "invalid_status":
                    code = "unknown"
                if stage == "evidence":
                    code = "exit_65"
                state = dict(stage=stage, reason=reason, command=code, simulator_cleanup=sim, scratch_cleanup="passed")
                self.assertEqual(r.public(state), dict(state, scope="focused_pair", qualification="withheld"))
                for change in (dict(command="exit_0" if stage != "evidence" else "not_run"),
                               dict(scratch_cleanup="not_started"), dict(simulator_cleanup="not_started" if sim != "not_started" else "passed"),
                               dict(observations={}), dict(reason=SENTINEL), dict(reason=1), dict(extra=SENTINEL)):
                    with self.assertRaises(ValueError):
                        r.public(dict(state, **change))
                del state["reason"]
                with self.assertRaises(ValueError):
                    r.public(state)
