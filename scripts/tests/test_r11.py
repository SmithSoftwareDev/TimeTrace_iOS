# SPDX-License-Identifier: AGPL-3.0-only
"""Fictional simulator inventories only. No native service is invoked."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_r10 import DEVICE, SENTINEL, runner as r

RT = dict(identifier=r.IOS + "26-5", version="26.5", isAvailable=True,
          name="iOS 26.5", platform="iOS", buildversion="23A100")
PHONE = dict(identifier=r.MODEL, name="iPhone 15", productFamily="iPhone")
GOOD = (json.dumps({"runtimes": [RT]}), json.dumps({"devicetypes": [PHONE]}))
EXPECTED = [
    (("xcrun", "simctl", "list", "runtimes", "-j"), 180),
    (("xcrun", "simctl", "list", "devicetypes", "-j"), 120),
]


class DiscoveryTests(unittest.TestCase):
    def reject(self, position, value, phase, reason, cleanup_error=False):
        values = list(GOOD)
        values[position] = value
        calls = []

        def fixture(args, **options):
            calls.append((args, options["timeout"]))
            item = values[len(calls) - 1]
            if isinstance(item, Exception):
                raise item
            return item

        remove = r.shutil.rmtree

        def dispose(path):
            remove(path)
            if cleanup_error:
                raise OSError(SENTINEL)

        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"RUNNER_TEMP": folder}), \
                patch.object(r, "checkout"), patch.object(r, "host"), patch.object(r.q, "toolchain"), \
                patch.object(r.shutil, "disk_usage", return_value=type("Usage", (), {"free": 20*1024**3})), \
                patch.object(r.shutil, "rmtree", side_effect=dispose), \
                patch.object(subprocess, "check_output", side_effect=fixture), patch.object(subprocess, "run") as run, \
                redirect_stdout(stream), redirect_stderr(stream):
            result = r.public(r.execute())
            run.assert_not_called()
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertEqual(calls, EXPECTED[:position+1])
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(result, dict(scope="focused_pair", qualification="withheld", command="not_run",
                                     simulator_cleanup="not_started", scratch_cleanup="failed" if cleanup_error else "passed",
                                     stage=("runtime", "device_type")[position] + "_" + phase, reason=reason))
        self.assertLess(len(json.dumps(result)), 320)
        for text in (SENTINEL, DEVICE, folder, RT["identifier"], PHONE["identifier"], "stderr"):
            self.assertNotIn(text, json.dumps(result))

    def runtimes(self, rows, reason, phase="validation"):
        self.reject(0, json.dumps({"runtimes": rows}), phase, reason)

    def types(self, rows, reason, phase="validation"):
        self.reject(1, json.dumps({"devicetypes": rows}), phase, reason)

    def test_exact_limits_do_not_change_other_commands(self):
        with patch.object(subprocess, "check_output", side_effect=(*GOOD, "other\n")) as run:
            self.assertEqual(r.discover({}), (RT["identifier"], RT["buildversion"]))
            self.assertEqual(r.command("fictional"), "other")
        self.assertEqual([(c.args[0], c.kwargs["timeout"]) for c in run.call_args_list], EXPECTED + [(("fictional",), 30)])
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)

    def test_timeout_nonzero_and_invocation_failure_are_separate(self):
        for index in (0, 1):
            self.reject(index, subprocess.TimeoutExpired(SENTINEL, 1, output=SENTINEL), "enumeration", "timeout")
            self.reject(index, subprocess.CalledProcessError(65, SENTINEL, stderr=SENTINEL), "enumeration", "nonzero")
            self.reject(index, OSError(SENTINEL), "enumeration", "invocation_error")
            self.reject(index, UnicodeError(SENTINEL), "parsing", "malformed_inventory")

    def test_scratch_failure_preserves_primary_category(self):
        for index in (0, 1):
            self.reject(index, TimeoutError(SENTINEL), "enumeration", "timeout", cleanup_error=True)
            self.reject(index, "{", "parsing", "malformed_inventory", cleanup_error=True)

    def test_invalid_json_duplicate_keys_and_resource_bounds(self):
        for index, key in enumerate(("runtimes", "devicetypes")):
            for malformed in ("", "[", "null", "{}", "[]", '{"' + key + '":[],"' + key + '":[]}',
                              '{"' + key + '":[],"n":NaN}', '{"' + key + '":[],"n":1e500}',
                              "["*3000 + "]"*3000, " "*(4*1024**2)+GOOD[index],
                              json.dumps({key: [RT if index == 0 else PHONE]*4097})):
                self.reject(index, malformed, "parsing", "malformed_inventory")

    def test_malformed_inventory_cannot_mean_missing(self):
        for invalid in ({}, None, False, [None], [False], [{}], [{"identifier": "\n"}],
                        [{"identifier": 42}], [{"identifier": DEVICE + " " + SENTINEL}]):
            self.runtimes(invalid, "malformed_inventory", "parsing")
            self.types(invalid, "malformed_inventory", "parsing")
        for value in (0, 1, None, "true", []):
            self.runtimes([dict(RT, isAvailable=value)], "malformed_inventory", "parsing")
            self.types([dict(PHONE, isAvailable=value)], "malformed_inventory", "parsing")
        for value in ("", "26", "26.5\n", 26.5, False, None, SENTINEL):
            self.runtimes([dict(RT, version=value)], "malformed_inventory", "parsing")
        for value in ("", "a b", None, False, "a"*65):
            self.runtimes([dict(RT, buildversion=value)], "malformed_inventory")

    def test_no_fallback_to_another_runtime_or_platform(self):
        for rows in ([], [dict(RT, isAvailable=False)], [dict(RT, identifier=r.IOS+"26-6", version="26.6", name="iOS 26.6")],
                     [dict(RT, identifier="com.apple.CoreSimulator.SimRuntime.tvOS-26-5", platform="tvOS", name="tvOS 26.5")]):
            self.runtimes(rows, "runtime_unavailable")

    def test_runtime_identity_must_be_unambiguous(self):
        for second in (RT, dict(RT, identifier=r.IOS+"26-5-0"), dict(RT, isAvailable=False)):
            self.runtimes([RT, second], "runtime_ambiguous")
        for change in (dict(version="26.4"), dict(version="26.05"), dict(identifier=r.IOS+"26-6"),
                       dict(identifier=r.IOS+"26-5-1"), dict(platform="tvOS"), dict(name="iOS 26.6")):
            self.runtimes([dict(RT, **change)], "identity_inconsistent")

    def test_original_runtime_selection_remains_mandatory(self):
        for effect in (ValueError(SENTINEL), None):
            with patch.object(r, "runtime_id", return_value="other", side_effect=effect):
                self.runtimes([RT], "identity_inconsistent")

    def test_target_device_type_must_be_exact_and_available(self):
        self.types([], "device_type_missing")
        self.types([dict(PHONE, identifier=r.MODEL+"-Pro", name="iPhone 15 Pro")], "device_type_missing")
        self.types([PHONE, PHONE], "device_type_ambiguous")
        self.types([dict(PHONE, isAvailable=False)], "device_type_unavailable")
        for change in (dict(name="iPhone 15 Pro"), dict(productFamily="iPad")):
            self.types([dict(PHONE, **change)], "identity_inconsistent")

    def test_runtime_spellings_preserved_with_unrelated_inventory(self):
        for identifier in (r.IOS+"26-5", r.IOS+"26-5-0"):
            for version in ("26.5", "26.5.0"):
                rows = [dict(identifier=r.IOS+"17-0", version="17.0", isAvailable=False),
                        dict(identifier=identifier, version=version, isAvailable=True)]
                raw = [json.dumps(dict(runtimes=rows)),
                       json.dumps(dict(devicetypes=[dict(identifier=r.MODEL+"-Pro"), PHONE]))]
                with patch.object(r, "command", side_effect=raw) as run:
                    self.assertEqual(r.discover({}), (identifier, None))
                    self.assertEqual(run.call_count, 2)

    def test_public_fields_are_bound_to_discovery_and_cleanup_state(self):
        all_reasons = {x for values in r.DISCOVERY.values() for x in values}
        for stage, reasons in r.DISCOVERY.items():
            valid = dict(stage=stage, reason=reasons[0], command="not_run",
                         simulator_cleanup="not_started", scratch_cleanup="passed")
            for reason in all_reasons - set(reasons) | {SENTINEL, None}:
                with self.assertRaises(ValueError):
                    r.public(dict(valid, reason=reason))
            for edit in (dict(stage="runtime"), dict(stage="creation"), dict(command="exit_65"),
                         dict(observations={}), dict(simulator_cleanup="failed"), dict(scratch_cleanup="not_started")):
                with self.assertRaises(ValueError):
                    r.public(dict(valid, **edit))
            valid.pop("reason")
            with self.assertRaises(ValueError):
                r.public(valid)

    def test_compile_and_execution_share_remaining_budget(self):
        state = {"work_deadline": 1200.0, "command": "not_run"}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(r.time, "monotonic", side_effect=[700.0, 1100.0]), \
                patch.object(subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0),
                                                            subprocess.CompletedProcess([], -2)]) as run:
            r.workload(Path(folder), DEVICE, None, state)
        self.assertEqual([c.kwargs["timeout"] for c in run.call_args_list], [500.0, 100.0])
        self.assertEqual(state["command"], "signal")

    def test_expired_budget_does_not_launch_another_command(self):
        for times, count in (([1200.0], 0), ([1100.0, 1200.0], 1)):
            state = {"work_deadline": 1200.0, "command": "not_run"}
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(r.time, "monotonic", side_effect=times), \
                    patch.object(subprocess, "run") as run, self.assertRaises(TimeoutError):
                r.workload(Path(folder), DEVICE, None, state)
            self.assertEqual(run.call_count, count)
            self.assertEqual(state["command"], "not_run")
