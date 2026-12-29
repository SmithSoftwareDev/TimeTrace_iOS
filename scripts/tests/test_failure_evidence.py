# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic diagnostic results only. Never invoke Xcode, GitHub or a simulator."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fixtures import ROOT
from test_validation_script import current_summary, current_tree

sys.path[:0] = [str(ROOT / ".github/ci"), str(ROOT / "scripts")]
import failure_evidence as fe
import qualify as controller

DEVICE = "12340000-0000-4000-a000-000000000001"
SENTINEL = "SYNTHETIC-PRIVATE-NEVER-PUBLISH"
MODEL = {"platform": "iOS Simulator", "deviceId": DEVICE, "osVersion": "26.5", "modelName": "iPhone 15"}


def views(number=1, partial=False):
    summary = current_summary()
    tree = current_tree()
    tree["devices"] = [MODEL.copy()]
    root = tree["testNodes"][0]
    bundle = root["children"][0]
    group = bundle["children"][0]
    for node in (root, bundle, group):
        node["result"] = "Failed"
    if partial:
        bundle["children"] = [group]
        group["children"] = group["children"][:number + 1]
    count = number + 1 if partial else 105
    summary.update(result="Failed", failedTests=number, totalTestCount=count, passedTests=count - number,
                   devicesAndConfigurations=[dict(device=MODEL.copy())])
    for leaf in group["children"][:number]:
        leaf.update(result="Failed", children=[dict(nodeType="Failure Message", name=SENTINEL)])
        summary["testFailures"].append(dict(targetName="TimeTraceTests", testIdentifierString=leaf["nodeIdentifier"],
                                             testName=leaf["name"], failureText="XCTAssertEqual failed: " + SENTINEL))
    return summary, tree


class FailureTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.directory = Path(t.name).resolve() / "private"
        self.bundle = self.directory / "run.xcresult"
        self.bundle.mkdir(parents=True)
        (self.bundle / "Info.plist").write_bytes(b"fixture")
        (self.directory / "created").write_text(DEVICE)
        (self.directory / "test-command").write_text("exit_65")

    def collect(self, *answers):
        with patch.object(fe, "read_view", side_effect=answers) as requests:
            item = fe.inspect_failure(self.directory, cleanup_recorded=True)
        if requests.call_count == 2:
            self.assertEqual([c.args[1] for c in requests.call_args_list], ["summary", "tests"])
            self.assertEqual(requests.call_args_list[0].args[2], requests.call_args_list[1].args[2])
        data = fe.public(item)
        for value in (SENTINEL, str(self.directory), DEVICE, "failureText", "xcresult"):
            self.assertNotIn(value, json.dumps(data))
        return data

    def test_bounded_names_and_totals(self):
        for n in (1, 3, 6):
            s, t = views(n)
            out = self.collect(s, t)
            self.assertEqual(out["reported"], "assertion")
            self.assertEqual(out["bundle"], "full_failure")
            self.assertEqual(out["failed"], n)
            self.assertEqual(out["observed"], 105)
            self.assertEqual(len(out["failed_cases"]), min(3, n))
            self.assertTrue(set(out["failed_cases"]) <= fe.contract()[1])

    def test_partial_evidence_is_only_a_failure(self):
        s, t = views(2, True)
        data = self.collect(s, t)
        self.assertEqual(data["observed"], 3)
        self.assertEqual(data["bundle"], "partial_failure")
        self.assertNotIn("result", data)
        gate, expected = fe.contract()
        with self.assertRaises(ValueError):
            gate.verify_results(t, expected)
        with self.assertRaises(ValueError):
            gate.verify_summary(s, 105)

    def test_issue_text_is_never_forwarded(self):
        for text, expected in (("Test runner crashed", "process_crash"),
                               ("Test execution timed out", "timeout"),
                               ("XCTAssertTrue failed", "assertion"),
                               ("unrecognized XCTest error", "unknown"),
                               ("description mentions Test runner crashed", "unknown")):
            s, t = views()
            s["testFailures"][0]["failureText"] = text + ": " + SENTINEL
            self.assertEqual(self.collect(s, t)["reported"], expected)
        s, t = views(2)
        s["testFailures"][0]["failureText"] = "Test runner crashed"
        self.assertEqual(self.collect(s, t)["reported"], "multiple")

    def test_host_launch_requires_explicit_target_bound_evidence(self):
        s, t = views()
        s.update(totalTestCount=0, failedTests=0, passedTests=0,
                 testFailures=[dict(targetName=fe.TARGET, failureText="Failed to launch test host: " + SENTINEL)])
        t["testNodes"] = []
        self.assertEqual(self.collect(s, t), dict(command="exit_65", bundle="no_cases", reported="host_launch"))
        s["testFailures"][0]["targetName"] = "other"
        self.assertEqual(self.collect(s, t)["bundle"], "invalid")
        s["testFailures"][0].update(targetName=fe.TARGET, failureText=SENTINEL)
        self.assertEqual(self.collect(s, t)["bundle"], "invalid")

    def test_bad_counts_devices_ancestry_and_identities(self):
        for i in range(26):
            s, t = views()
            issue = s["testFailures"][0]
            dest = s["devicesAndConfigurations"][0]
            root = t["testNodes"][0]
            bundle = root["children"][0]
            suite = bundle["children"][0]
            leaf = suite["children"][0]
            changes = [(s, "passedTests", True), (s, "failedTests", 106), (s, "skippedTests", -1),
                       (s, "expectedFailures", 1), (s, "result", "Passed"), (s, "totalTestCount", 104),
                       (issue, "targetName", "Wrong"), (issue, "testIdentifierString", SENTINEL),
                       (issue, "testName", SENTINEL), (root, "name", "Other"), (bundle, "name", "Other"),
                       (suite, "name", "ExportTests" if suite["name"] == "LogTests" else "LogTests"),
                       (leaf, "nodeIdentifierURL", SENTINEL), (leaf, "nodeIdentifier", SENTINEL),
                       (leaf, "name", SENTINEL), (leaf, "result", "Passed"), (leaf, "children", [leaf.copy()]),
                       (dest, "passedTests", 1), (dest["device"], "deviceId", SENTINEL),
                       (t["devices"][0], "modelName", "wrong"), (t["devices"][0], "osVersion", "17.0"),
                       (t, "testNodes", [root, root]), (suite, "children", [leaf, leaf]),
                       (s, "testFailures", []), (s, "devicesAndConfigurations", []), (root, "result", "Passed")]
            self.assertEqual(len(changes), 26)
            obj, key, val = changes[i]
            obj[key] = val
            with self.subTest(index=i):
                rejected = self.collect(s, t)
                self.assertIn(rejected.pop("rejected_at"), fe.REJECTIONS)
                self.assertEqual(rejected, dict(command="exit_65", bundle="invalid", reported="unknown"))

    def test_same_counts_wrong_case_or_repeated_case(self):
        for kind in ("repeated", "different"):
            s, t = views()
            cases = t["testNodes"][0]["children"][0]["children"][0]["children"]
            if kind == "repeated":
                cases[2] = cases[1]
            else:
                s["testFailures"][0].update(testIdentifierString=cases[1]["nodeIdentifier"], testName=cases[1]["name"])
            self.assertEqual(self.collect(s, t)["bundle"], "invalid")

    def test_missing_incomplete_and_symbolic_bundle(self):
        (self.bundle / "Info.plist").unlink()
        self.assertEqual(self.collect()["bundle"], "incomplete")
        self.bundle.rmdir()
        self.assertEqual(self.collect()["bundle"], "missing")
        self.bundle.symlink_to(self.directory, target_is_directory=True)
        self.assertEqual(self.collect()["bundle"], "invalid")

    def test_sibling_checkout_failed_command_and_result_reader(self):
        # Exercise the CI driver's real argument handling, stage order and
        # cleanup against an isolated checkout layout. All Apple tools are mocks.
        import importlib.util
        spec = importlib.util.spec_from_file_location("harness_driver", ROOT / "scripts/qualify_simulator.py")
        driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(driver)
        runtime = "com.apple.CoreSimulator.SimRuntime.iOS-26-5"
        model = "com.apple.CoreSimulator.SimDeviceType.iPhone-15"
        parent = self.directory.parent
        harness, source = parent / "harness", parent / "source"
        harness.mkdir()
        source.mkdir()
        for mode in ("exit_65", "signal", "nonzero", "invocation_error", "no_budget", "command_timeout", "double"):
            output = parent / mode
            argv = ["driver", "--reviewed-source", "--output", str(output), "--commit", controller.COMMIT,
                    "--tree", controller.TREE, "--model", "iPhone-15", "--runtime", "26.5",
                    "--appearance", "light", "--suite", "unit", "--configuration", "Debug"]
            calls = []

            def apple(args, **kw):
                self.assertEqual(kw["cwd"], source)
                value = ""
                if "HEAD" in args:
                    value = controller.COMMIT
                if "HEAD^{tree}" in args:
                    value = controller.TREE
                if "-version" in args:
                    value = controller.REQUIRED_XCODE
                if "--show-sdk-version" in args:
                    value = controller.REQUIRED_SDK
                if "runtimes" in args:
                    value = json.dumps({"runtimes": [dict(identifier=runtime, version="26.5", isAvailable=True)]})
                if "create" in args:
                    value = DEVICE
                if "devices" in args:
                    value = json.dumps({"devices": {runtime: [dict(udid=DEVICE, state="Booted", deviceTypeIdentifier=model)]}})
                if "appearance" in args:
                    value = "light"
                if "delete" in args:
                    calls.append("delete")
                    if mode == "double":
                        raise OSError(SENTINEL)
                if args[-1] in ("build-for-testing", "test-without-building"):
                    calls.append(args[-1])
                    self.assertIn("CODE_SIGNING_ALLOWED=NO", args)
                    if args[-1] == "test-without-building":
                        if mode == "command_timeout":
                            raise subprocess.TimeoutExpired(args, 1)
                        if mode == "invocation_error":
                            raise OSError(SENTINEL)
                        bundle = Path(args[args.index("-resultBundlePath") + 1])
                        bundle.mkdir()
                        (bundle / "Info.plist").write_bytes(b"fixture")
                        return subprocess.CompletedProcess(args, {"signal": -9, "nonzero": 1}.get(mode, 65))
                return subprocess.CompletedProcess(args, 0, value)

            with contextlib.ExitStack() as stack:
                enter = stack.enter_context
                enter(patch.object(driver, "ROOT", harness))
                enter(patch.object(sys, "platform", "darwin"))
                enter(patch.object(sys, "argv", argv))
                enter(patch.object(subprocess, "run", side_effect=apple))
                self.assertEqual(driver.main(), 2)  # caller is outside the approved sibling
                self.assertFalse(output.exists())
                enter(patch.object(Path, "cwd", return_value=source))
                if mode == "no_budget":
                    enter(patch.object(driver.time, "monotonic", side_effect=[0, 1801]))
                self.assertEqual(driver.main(), 1)
            expected = ["build-for-testing"] + ([] if mode == "no_budget" else ["test-without-building"]) + ["delete"]
            self.assertEqual(calls, expected)
            self.assertFalse((output / "verified.json").exists())
            scratch = output / "private"
            outcome = "exit_65" if mode == "double" else mode
            self.assertEqual((scratch / "test-command").read_text(), outcome)
            self.assertEqual(controller.journal(scratch, "Debug", False),
                             ("test_execution", "failed" if mode == "double" else "passed"))
            with patch.object(fe, "read_view", side_effect=views()) as reader:
                info = fe.public(fe.inspect_failure(scratch, cleanup_recorded=True))
            self.assertEqual(info["command"], outcome)
            self.assertEqual(reader.call_count, 2 if outcome in ("exit_65", "nonzero") else 0)
            self.assertEqual(info["reported"], "assertion" if reader.called else "unknown")
            self.assertNotIn(SENTINEL, json.dumps(info))

    def test_command_receipt_and_tool_limits(self):
        for category in ("invocation_error", "no_budget", "unknown", "signal", "command_timeout"):
            (self.directory / "test-command").write_text(category)
            self.assertEqual(self.collect(), dict(command=category, bundle="not_inspected", reported="unknown"))
        for category in ("exit_65", "nonzero"):
            (self.directory / "test-command").write_text(category)
            for error, label in ((TimeoutError(SENTINEL), "read_timeout"), (fe.TooLarge(), "too_large"),
                                 (OSError(SENTINEL), "unreadable"), (ValueError(SENTINEL), "invalid")):
                self.assertEqual(self.collect(error), dict(command=category, bundle=label, reported="unknown"))
            self.assertEqual(self.collect({}, None)["bundle"], "incomplete")
        (self.directory / "test-command").write_text(SENTINEL)
        self.assertEqual(self.collect()["bundle"], "invalid")

    def test_no_reads_without_completed_writer_and_recorded_cleanup(self):
        for command, recorded in (("nonzero", False), ("signal", True), ("command_timeout", True)):
            (self.directory / "test-command").write_text(command)
            with patch.object(fe, "read_view") as reader:
                data = fe.public(fe.inspect_failure(self.directory, cleanup_recorded=recorded))
                reader.assert_not_called()
            self.assertEqual(data, dict(command=command, bundle="not_inspected", reported="unknown"))

    def test_contradictory_marker_or_alias_blocks_success(self):
        trace = self.directory / "stages"
        trace.write_text("\n".join(controller.PHASES + controller.FINISH) + "\n")
        marker = self.directory / "test-command"
        with self.assertRaises(ValueError):
            controller.journal(self.directory, "Debug", True)
        marker.unlink()
        marker.symlink_to(self.directory / "missing")
        with self.assertRaises(ValueError):
            controller.journal(self.directory, "Debug", True)
        marker.unlink()
        self.assertEqual(controller.journal(self.directory, "Debug", True), ("complete", "passed"))

    def test_supplied_plan_configuration_and_child_identity_must_agree(self):
        config = dict(configurationId="1", configurationName="Default")
        s, t = views()
        s["devicesAndConfigurations"][0]["testPlanConfiguration"] = config
        t["testPlanConfigurations"] = [config.copy()]
        self.assertEqual(self.collect(s, t)["bundle"], "full_failure")
        for bad in ([dict(config, configurationId="2")], [dict(config, configurationName="Other")],
                    [config, config], [], [None], [{}]):
            t["testPlanConfigurations"] = bad
            self.assertEqual(self.collect(s, t), dict(command="exit_65", bundle="invalid", reported="unknown", rejected_at="configuration"))
        t["testPlanConfigurations"] = [config.copy()]
        detail = t["testNodes"][0]["children"][0]["children"][0]["children"][0]["children"][0]
        for key in ("nodeIdentifier", "nodeIdentifierURL", "testIdentifierString", "testIdentifierURL", "targetName", "testName"):
            with patch.dict(detail, {key: SENTINEL}):
                self.assertEqual(self.collect(s, t)["bundle"], "invalid")

    def test_private_receipt_requires_single_owned_regular_file(self):
        receipt = self.directory / "created"
        receipt.rename(self.directory / "copy")
        receipt.symlink_to(self.directory / "copy")
        self.assertEqual(self.collect()["bundle"], "invalid")
        receipt.unlink()
        os.link(self.directory / "copy", receipt)
        self.assertEqual(self.collect()["bundle"], "invalid")

    def test_public_revalidation(self):
        state = controller.Status()
        state.stage = "test_execution"
        for bad in (fe.Failure(SENTINEL, "invalid"), fe.Failure("exit_65", SENTINEL),
                    fe.Failure("nonzero", "missing", SENTINEL), fe.Failure("exit_65", "invalid", "assertion"),
                    fe.Failure("nonzero", "invalid", rejected_at=SENTINEL),
                    fe.Failure("exit_65", "full_failure", "assertion", (105, 104, 1, 0), (SENTINEL,)),
                    fe.Failure("no_budget", "full_failure", "assertion", (105, 0, 105, 0), ()), SENTINEL):
            state.failure = bad
            self.assertNotIn("test_failure", state.blocked())
            self.assertEqual(state.blocked()["result"], "blocked")

    def test_real_bounded_pipe_no_apple_commands(self):
        original = subprocess.Popen
        def read(code, cap=2):
            def run(argv, **kwargs):
                self.assertEqual(argv[:5], ["xcrun", "xcresulttool", "get", "test-results", "summary"])
                return original([sys.executable, "-I", "-B", "-c", code], **kwargs)
            with patch.object(subprocess, "Popen", side_effect=run):
                return fe.read_view(self.bundle, "summary", time.monotonic() + cap)
        self.assertEqual(read('print("{}")'), {})
        self.assertIsNone(read('print("{}"); raise SystemExit(1)'))
        with self.assertRaises(fe.TooLarge):
            read('print("x" * 1100000)')
        for data in ('{"x":1,"x":2}', '{"x":1e999}', '{"x":NaN}', '[]', 'truncated'):
            with self.assertRaises(ValueError):
                read("print(" + repr(data) + ")")
        with self.assertRaises(TimeoutError):
            read('import time; time.sleep(3)', 0.15)

    def test_failed_child_preserves_stage_during_extraction_and_cleanup_failure(self):
        (self.directory / "stages").write_text("\n".join(controller.PHASES[:8] + ("cleanup_failed",)) + "\n")
        error = subprocess.CalledProcessError(1, ["driver"], stderr=SENTINEL)
        for cause in (fe.Failure("nonzero", "invalid"), OSError(SENTINEL)):
            state = controller.Status()
            def command(*args):
                raise ValueError(SENTINEL)
            with patch.object(subprocess, "run", side_effect=error), patch.object(fe, "inspect_failure", side_effect=[cause]):
                with self.assertRaises(subprocess.CalledProcessError) as thrown:
                    controller.invoke([], self.directory.parent, "Debug", "iPhone-15", "26.5", command, io.StringIO(), state)
            self.assertIs(thrown.exception, error)
            report = state.blocked()
            self.assertEqual((report["stage"], report["outcome"], report["simulator_cleanup"], report["recovery"]),
                             ("test_execution", "failed", "failed", "failed"))
            self.assertNotIn(SENTINEL, json.dumps(report))

    def test_success_like_results_cannot_rescue_nonzero_command(self):
        s, t = views()
        s.update(result="Passed", failedTests=0, passedTests=105, testFailures=[])
        report = self.collect(s, current_tree())
        self.assertEqual(report["bundle"], "invalid")
        state = controller.Status()
        state.stage = "test_execution"
        state.failure = fe.Failure("nonzero", "invalid")
        def fail(_):
            raise RuntimeError(SENTINEL)
        sink = io.StringIO()
        with patch.object(controller, "Status", return_value=state), patch.object(controller, "execute", side_effect=fail):
            with contextlib.redirect_stdout(sink):
                self.assertEqual(controller.main(), 1)
        self.assertEqual(len(sink.getvalue().splitlines()), 1)
        self.assertTrue(sink.getvalue().startswith("TimeTrace diagnostic "))
        self.assertNotIn(SENTINEL, sink.getvalue())
