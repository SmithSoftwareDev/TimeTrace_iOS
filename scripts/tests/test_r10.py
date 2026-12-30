# SPDX-License-Identifier: AGPL-3.0-only
"""Fictional R10 adversarial fixtures. Never access Apple services or hardware."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from test_assertion_points import failed, ap, DEVICE, SENTINEL
import r10 as runner
import r10_evidence as ev

K, M = ap.KEYCHAIN, ap.METRICS
POINTS = {K: "read_key_probe_entitlement", M: "insert_key_probe_interaction"}


def pair(bad=(K, M)):
    s, t = failed({i: [SENTINEL] for i in bad})
    target = t["testNodes"][0]["children"][0]
    target["children"] = [u for u in target["children"] if u["name"] == "LogTests"]
    suite, = target["children"]
    suite["children"] = [c for c in suite["children"] if "TimeTraceTests/LogTests/" + c["name"][:-2] in ev.PAIR]
    s.update(totalTestCount=2, passedTests=2 - len(bad), result="Failed" if bad else "Passed")
    return s, t


def raw(i, point):
    return json.dumps(dict(version=1, method=i, point=point), separators=(",", ":")).encode()


class Calibration(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.x, self.m = [self.root / n for n in ("attachments", "mirror")]
        self.x.mkdir()
        self.m.mkdir()
        self.fds = [runner.open_folder(self.stack, p) for p in (self.x, self.m)]
        self.window = (time.time_ns() - 10**9, time.time_ns() + 10**10)
        self.views = pair()
        self.rows = []
        for identity in (K, M):
            details = []
            for role, title in enumerate(ev.TITLES[identity]):
                name = title + ".json"
                details.append(dict(suggestedHumanReadableName=name, exportedFileName=name))
                body = raw(identity, POINTS[identity] if role else ev.CONTROL[identity])
                (self.x / name).write_bytes(body)
                (self.m / (title + ".r10")).write_bytes(body)
            self.rows.append(dict(testIdentifier=ev.sf.aliases(identity)[-1], attachments=details))

    def record(self, identity=K, role=1, mirror=False):
        name = ev.TITLES[identity][role]
        return (self.m / (name + ".r10")) if mirror else (self.x / (name + ".json"))

    def observe(self, command="exit_65", write=True, fds=None):
        if write:
            (self.x / "manifest.json").write_text(json.dumps(self.rows))
        result = ev.observe(command, *self.views, DEVICE, None, *(fds or self.fds), self.window)
        out = runner.public(dict(stage="complete", command=command, observations=result,
                                 scratch_cleanup="passed", simulator_cleanup="passed"))
        body = json.dumps(out)
        for forbidden in (SENTINEL, DEVICE, str(self.root), "TimeTraceR", "TT8_", "test://"):
            self.assertNotIn(forbidden, body)
        self.assertLess(len(body), 1024)
        self.assertEqual(("focused_pair", "withheld"), (out["scope"], out["qualification"]))
        return out

    def test_known_throws_and_distinct_fixed_failure_codes(self):
        for command in ("nonzero", "exit_65"):
            for i in (K, M):
                obj = self.observe(command)[ap.NAMES[i]]
                self.assertEqual(obj, dict(export=["verified"]*2, mirror=["verified"]*2,
                                           comparison=["same"]*2, outcome="failed",
                                           attribution="both", point=POINTS[i]))

    def test_independent_pair_required_for_each_method_and_channel(self):
        self.record(K, 0).unlink()
        self.record(K, 1, True).unlink()
        obj = self.observe()
        self.assertEqual(obj["keychain"]["attribution"], "unavailable")
        self.assertNotIn("point", obj["keychain"])
        self.assertEqual(obj["metrics"]["point"], POINTS[M])
        self.assertEqual(self.observe(fds=(None, None))["metrics"]["mirror"], ["extraction_failed"]*2)

    def test_calibration_does_not_assert_two_real_failures(self):
        for i in (M, K):
            self.record(i).unlink()
            self.record(i, mirror=True).unlink()
            self.rows[int(i == M)]["attachments"].pop()
            self.views = pair([K] if i == M else [])
            item = self.observe("exit_65" if i == M else "exit_0")
            self.assertEqual(item[ap.NAMES[i]]["attribution"], "inapplicable")
            self.assertEqual(item[ap.NAMES[i]]["export"], ["verified", "missing"])
            self.assertNotIn("point", item[ap.NAMES[i]])

    def test_pass_cannot_acquire_failure_point(self):
        self.views = pair([])
        self.assertEqual(self.observe("exit_0")["metrics"]["attribution"], "conflict")
        for cmd in ("exit_65", "signal", "nonzero", "timeout"):
            with self.assertRaises(ValueError):
                self.observe(cmd)
        self.views = pair()
        with self.assertRaises(ValueError):
            self.observe("exit_0")

    def test_incomplete_full_and_inconsistent_primary_rejected(self):
        for views in (pair([M]), pair([]), pair()):
            for change in (dict(totalTestCount=105), dict(failedTests=True), dict(skippedTests=1),
                           dict(expectedFailures=1), dict(totalTestCount=3), dict(targetName="Elsewhere")):
                s, t = deepcopy(views)
                s.update(change)
                with self.assertRaises(ValueError):
                    ev.primary("exit_0" if not s["testFailures"] else "exit_65", s, t, DEVICE, None)
        for s, t in (failed({K: [SENTINEL], M: [SENTINEL]}), pair()):
            if s["totalTestCount"] == 2:
                s["testFailures"].pop()
            with self.assertRaises(ValueError):
                ev.primary("exit_65", s, t, DEVICE, None)

    def test_inconsistent_primary_urls_cases_destination_build_or_configuration(self):
        for which in range(8):
            s, t = pair()
            cases = t["testNodes"][0]["children"][0]["children"][0]["children"]
            if which == 0:
                cases.pop()
            elif which == 1:
                cases[0] = deepcopy(cases[1])
            elif which == 2:
                cases[0]["nodeIdentifierURL"] += "%20"
            elif which == 3:
                s["testFailures"][0]["testIdentifierURL"] += "/"
            elif which == 4:
                t["testPlanConfigurations"] = [{}, {}]
            elif which == 5:
                s["devicesAndConfigurations"][0]["device"]["deviceId"] = SENTINEL
            elif which == 6:
                s["devicesAndConfigurations"][0]["device"]["osBuildNumber"] = SENTINEL
            else:
                s["devicesAndConfigurations"][0]["skippedTests"] = 1
            with self.assertRaises((ValueError, ev.sf.Rejected)):
                ev.primary("exit_65", s, t, DEVICE, "26X")

    def test_global_format_rejections_are_distinct_and_no_export_claim(self):
        for rows, status in (({}, "manifest_shape"), ([None], "row_shape"), ([{}], "unassigned_attachments"),
                             ([{"attachments": [None]}], "unassigned_detail"), ([{}]*129, "malformed"),
                             ([{"attachments": [{}]*257}], "malformed")):
            self.rows = rows
            result = self.observe()
            for key in ("keychain", "metrics"):
                self.assertEqual(result[key]["export"], [status]*2)
                self.assertNotIn(result[key]["attribution"], ("export", "both"))

    def test_owner_and_title_categories(self):
        base = deepcopy(self.rows)
        for key, value, expected in (
                ("attachments", None, "attachments_shape"), ("attachments", [None], "detail_shape"),
                ("testIdentifier", None, "owner_unknown"), ("testIdentifier", "", "owner_missing"),
                ("label", None, "title_type"), ("label", "", "title_missing"),
                ("label", "TimeTraceR9Keychain" + SENTINEL, "title_variant")):
            self.rows = deepcopy(base)
            row = self.rows[0]
            if key == "label":
                row, key = row["attachments"][1], "suggestedHumanReadableName"
            if value == "":
                del row[key]
            else:
                row[key] = value
            obj = self.observe()
            self.assertIn(expected, obj["keychain"]["export"])
            self.assertEqual(obj["metrics"]["attribution"], "both")

    def test_metadata_profiles_and_identical_bytes_never_relax_frozen_grammar(self):
        for update, reason in (
                (dict(device={}), "nested_metadata"), (dict(testPlanConfiguration={}), "nested_metadata"),
                (dict(repetitionNumber=0), "repetition_zero"), (dict(repetitionNumber=None), "repetition_null"),
                (dict(repetitionNumber=0, arguments=None), "repetition_zero_arguments_null"),
                (dict(repetitionNumber=None, arguments=None), "repetition_null_arguments_null"),
                (dict(repetitionNumber=False), "repetition_other"), (dict(repetitionNumber=2), "repetition_other"),
                (dict(arguments=None), "arguments_null"), (dict(arguments=[SENTINEL]), "arguments_other")):
            self.rows[0] = dict(self.rows[0], **update)
            item = self.observe()["keychain"]
            self.assertEqual(item["export"], [reason]*2)
            self.assertEqual(item["comparison"], ["same"]*2)
            self.assertEqual(item["attribution"], "withheld" if reason in ev.VETO else "mirror")
            self.rows[0] = {k: v for k, v in self.rows[0].items() if k not in update}

    def test_conflicting_metadata_vetoes_even_if_other_field_unsupported(self):
        for key in ("deviceId", "testName", "targetName", "nodeIdentifierURL", "testIdentifierString",
                    "platform", "modelName", "osVersion", "result", "testIdentifierURL"):
            self.rows[0].update({key: SENTINEL, "repetitionNumber": 0})
            self.assertEqual(self.observe()["keychain"]["attribution"], "conflict")
            del self.rows[0][key]

    def test_incompatible_global_metadata_has_no_arbitrary_winner(self):
        for i in range(2):
            self.rows[i]["configurationName"] = "config" + str(i)
        result = self.observe()
        for key in ("keychain", "metrics"):
            self.assertEqual(result[key]["attribution"], "conflict")
            self.assertNotIn("point", result[key])

    def test_valid_export_independent_of_mirror_and_extra_unread_attachment(self):
        self.rows[0]["attachments"].append(dict(suggestedHumanReadableName="History",
                                                  exportedFileName=SENTINEL))
        self.rows[0].update(testIdentifier=K, arguments=[], repetitionNumber=1, deviceId=DEVICE)
        self.rows[0]["attachments"][1]["suggestedHumanReadableName"] = ev.TITLES[K][1]
        obj = self.observe(fds=(self.fds[0], None))
        self.assertEqual(obj["keychain"]["attribution"], "export")

    def test_wrong_owner_duplicate_export_owner_or_cross_link(self):
        base = deepcopy(self.rows)
        for which in range(4):
            self.rows = deepcopy(base)
            if which == 0:
                self.rows[1]["testIdentifier"] = K
            elif which == 1:
                self.rows.append(deepcopy(self.rows[0]))
            elif which == 2:
                self.rows[0]["attachments"] *= 2
            else:
                self.rows[1]["attachments"][0]["exportedFileName"] = self.record().name.upper()
            self.assertNotIn("point", self.observe()["keychain"])

    def test_canonical_payload_only(self):
        for data, state in ((b"[]", "payload_shape"), (b'{"version":1,"version":1}', "malformed"),
                            (raw(K, "unobserved"), "unobserved"),
                            (raw(K, POINTS[K]).replace(b":1", b":2"), "version_unsupported"),
                            (raw(K, POINTS[K]).replace(b":1", b":true"), "malformed"),
                            (raw(K, POINTS[K]) + b" ", "malformed"), (b"x"*513, "malformed"),
                            (raw(M, POINTS[K]), "contradictory"), (raw(K, SENTINEL), "contradictory"),
                            (raw(K, ev.CONTROL[K]), "contradictory")):
            self.record().write_bytes(data)
            obj = self.observe()
            self.assertEqual(obj["keychain"]["export"][1], state)
            self.assertNotIn("point", obj["keychain"])
            self.assertEqual(obj["metrics"]["point"], POINTS[M])

    def test_same_point_required_even_under_unsupported_repetition(self):
        self.record().write_bytes(raw(K, "initial_marker"))
        for repeat in (1, 0, None):
            self.rows[0]["repetitionNumber"] = repeat
            item = self.observe()["keychain"]
            self.assertEqual(item["comparison"][1], "different")
            self.assertNotIn("point", item)

    def test_recognized_contrary_marker_vetoes_both_channels(self):
        self.views[0]["testFailures"][0]["failureText"] = "TT8_initial_marker"
        self.assertNotIn("point", self.observe()["keychain"])

    def test_control_bound_to_test_and_role(self):
        for identity in (M, K):
            for code in (ev.CONTROL[M if identity == K else K], POINTS[identity]):
                self.record(identity, 0).write_bytes(raw(identity, code))
                self.assertNotIn("point", self.observe()[ap.NAMES[identity]])

    def test_stale_mirror_and_malformed_manifest(self):
        self.window = (1, 2)
        self.assertEqual(self.observe()["keychain"]["mirror"], ["contradictory"]*2)
        for raw_manifest in (b'{"a":0,"a":1}', b"["*262145, b"null null"):
            (self.x / "manifest.json").write_bytes(raw_manifest)
            self.assertEqual(self.observe(write=False)["metrics"]["export"], ["malformed"]*2)

    def test_unsafe_export_path_links_and_aliases(self):
        for filename in ("../" + SENTINEL, "manifest.JSON", ".", "/x", "../mirror/file", "file%20name", None):
            self.rows[0]["attachments"][1]["exportedFileName"] = filename
            self.assertNotIn("point", self.observe()["keychain"])
        self.rows[0]["attachments"][1]["exportedFileName"] = self.record().name
        self.record().unlink()
        self.record().symlink_to(self.record(mirror=True))
        self.assertNotIn("point", self.observe()["keychain"])
        self.record().unlink()
        os.link(self.record(mirror=True), self.record())
        self.assertNotIn("point", self.observe()["keychain"])

    def test_projection_rejects_field_substitution(self):
        original = self.observe()
        for key, value in (("point", SENTINEL), ("point", "accessible"), ("outcome", "passed"),
                           ("comparison", ["same", "different"]), ("mirror", ["verified", "missing"]),
                           ("export", ["verified", SENTINEL]), ("attribution", "export")):
            item = deepcopy(original)
            item["keychain"][key] = value
            with self.assertRaises(ValueError):
                runner.public(dict(stage="complete", command="exit_65", scratch_cleanup="passed",
                                   simulator_cleanup="passed", observations={k: item[k] for k in ("metrics", "keychain")}))

    def test_fresh_exact_simulator_container_only(self):
        with patch.object(Path, "home", return_value=self.root):
            base = self.root / "Library/Developer/CoreSimulator/Devices" / DEVICE
            good = base / "data/Containers/Data/Application" / DEVICE
            (good / "tmp").mkdir(parents=True)
            for folder in (self.root, base, good / "tmp", self.root / SENTINEL):
                with patch.object(runner, "command", return_value=str(folder)), self.assertRaises(ValueError):
                    runner.container(self.stack, DEVICE, time.monotonic() + 1)
            with patch.object(runner, "command", return_value=str(good)):
                self.assertGreaterEqual(runner.container(self.stack, DEVICE, time.monotonic() + 1), 0)

    def test_failed_export_preserves_pair_and_independent_copy(self):
        bundle = self.root / "pair.xcresult"
        bundle.mkdir()
        (bundle / "Info.plist").touch()
        with patch.object(ev.fe, "read_view", side_effect=self.views), \
                patch.object(runner, "container", return_value=self.fds[1]), \
                patch.object(subprocess, "run", side_effect=TimeoutError(SENTINEL)) as exporter:
            item = runner.inspect(bundle, DEVICE, None, "exit_65", self.window)
            self.assertEqual(exporter.call_count, 1)
            self.assertEqual(item["keychain"]["attribution"], "mirror")
            self.assertEqual(item["metrics"]["export"], ["extraction_failed"]*2)

    def test_wrong_primary_prevents_export_or_container_access(self):
        bundle = self.root / "pair.xcresult"
        bundle.mkdir()
        (bundle / "Info.plist").touch()
        with patch.object(ev.fe, "read_view", side_effect=self.views), \
                patch.object(runner, "container") as container, patch.object(subprocess, "run") as exporter:
            with self.assertRaises(ValueError):
                runner.inspect(bundle, DEVICE, None, "exit_0", self.window)
            exporter.assert_not_called()
            container.assert_not_called()

    def test_unreadable_row_cannot_conceal_contradiction(self):
        base = deepcopy(self.rows)
        for bad in ({}, None, {"attachments": [None]}):
            for front in (True, False):
                self.rows = deepcopy(base)
                self.rows[0]["attachments"][1]["deviceId"] = SENTINEL
                self.rows.insert(0 if front else 2, bad)
                self.assertNotIn("point", self.observe()["keychain"])

    def test_missing_identity_or_title_never_licenses_fallback(self):
        base = deepcopy(self.rows)
        for owner in (True, False):
            for key in ("deviceId", "testIdentifierString", "nodeIdentifierURL"):
                self.rows = deepcopy(base)
                row = self.rows[0]
                detail = row["attachments"][1]
                if owner:
                    row.pop("testIdentifier")
                else:
                    detail.pop("suggestedHumanReadableName")
                detail[key] = SENTINEL
                result = self.observe()
                self.assertNotIn("point", result["keychain"])
                self.assertEqual(result["metrics"]["point"], POINTS[M])

    def test_completion_cannot_omit_cleanup_or_mix_global_shapes(self):
        obj = self.observe()
        state = dict(stage="complete", command="exit_65", scratch_cleanup="passed",
                     simulator_cleanup="passed", observations={k: obj[k] for k in ("keychain", "metrics")})
        for key in ("simulator_cleanup", "scratch_cleanup"):
            with self.assertRaises(ValueError):
                runner.public({**state, key: "not_started"})
        for reason in ("manifest_shape", "extraction_failed", "row_shape", "unassigned_detail"):
            with self.assertRaises(ValueError):
                obj["keychain"].update(export=[reason]*2, comparison=["unknown"]*2,
                                       attribution="mirror" if reason == "extraction_failed" else "withheld")
                if reason != "extraction_failed":
                    obj["keychain"].pop("point", None)
                else:
                    obj["keychain"]["point"] = POINTS[K]
                runner.public(state)

    def test_explicit_repetitions_must_agree_inside_or_across_valid_owners(self):
        base = deepcopy(self.rows)
        for slot in ("owner", "control", "other"):
            for a, b in ((0, 1), (1, 0)):
                self.rows = deepcopy(base)
                ref = {"owner": self.rows[0], "control": self.rows[0]["attachments"][0],
                       "other": self.rows[1]}[slot]
                ref["repetitionNumber"] = a
                self.rows[0]["attachments"][1]["repetitionNumber"] = b
                result = self.observe()
                self.assertNotIn("point", result["keychain"])
                self.assertEqual("point" in result["metrics"], slot != "other")

    def test_unclaimed_detail_or_other_attachment_cannot_hide_wrong_metadata(self):
        base = deepcopy(self.rows)
        for change in (dict(testIdentifier=K, testIdentifierString=M), dict(deviceId=SENTINEL),
                       dict(nodeIdentifierURL=SENTINEL)):
            self.rows = deepcopy(base)
            self.rows.append(dict(attachments=[dict(change, exportedFileName="ignored.json")]))
            self.assertNotIn("point", self.observe()["keychain"])
            self.rows = deepcopy(base)
            self.rows[0]["attachments"].append(dict(change, suggestedHumanReadableName="History"))
            self.assertNotIn("point", self.observe()["keychain"])


class OfflineRunner(unittest.TestCase):
    def test_first_create_only_and_public_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "fiction.json"
            env = dict(GITHUB_REPOSITORY="SmithSoftwareDev/TimeTrace_iOS", GITHUB_REPOSITORY_ID="1503017113",
                       GITHUB_REF=runner.REF, GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1",
                       GITHUB_JOB="focused-pair", RUNNER_ARCH="ARM64", RUNNER_OS="macOS",
                       TIMETRACE_RUNNER_ENVIRONMENT="github-hosted", GITHUB_EVENT_PATH=str(file), GITHUB_SHA="a"*40)
            base = dict(repository=dict(full_name=env["GITHUB_REPOSITORY"], id=1503017113,
                                        visibility="public", private=False),
                        created=True, forced=False, before="0"*40, after="a"*40, ref=runner.REF)
            with patch.dict(os.environ, env), patch.object(runner.sys, "platform", "darwin"), \
                    patch.object(runner.platform, "machine", return_value="arm64"):
                file.write_text(json.dumps(base))
                runner.host()
                for key in env.keys() - {"GITHUB_EVENT_PATH"}:
                    with patch.dict(os.environ, {key: SENTINEL}), self.assertRaises(ValueError):
                        runner.host()
                for update in (dict(created=False), dict(forced=True), dict(before="a"*40), dict(ref=SENTINEL),
                               dict(repository=dict(base["repository"], private=True))):
                    file.write_text(json.dumps({**base, **update}))
                    with self.assertRaises(ValueError):
                        runner.host()

    def run_fixture(self, error=None, cleanup=False, scratch=False, compile_error=False):
        seen = []
        runtime = "com.apple.CoreSimulator.SimRuntime.iOS-26-5"

        def command(*args, **kw):
            seen.append(args)
            if "runtimes" in args:
                return json.dumps(dict(runtimes=[dict(isAvailable=True, identifier=runtime, version="26.5")]))
            if "devicetypes" in args:
                return json.dumps(dict(devicetypes=[dict(identifier=runner.MODEL)]))
            if "create" in args:
                self.name = args[3]
                return DEVICE
            if "devices" in args:
                device = dict(udid=DEVICE, state="Booted", name=self.name, deviceTypeIdentifier=runner.MODEL)
                return json.dumps(dict(devices={runtime: [device]}))
            if "delete" in args and cleanup:
                raise ValueError(SENTINEL)
            return "light"

        calls = []
        def invoke(args, **kw):
            calls.append(args)
            self.assertEqual(kw["stdout"], subprocess.DEVNULL)
            self.assertEqual(kw["stderr"], subprocess.DEVNULL)
            if args[-1] == "build-for-testing":
                if compile_error:
                    raise subprocess.CalledProcessError(65, SENTINEL)
                return subprocess.CompletedProcess(args, 0)
            if error:
                raise error
            return subprocess.CompletedProcess(args, 65)

        real = runner.shutil.rmtree
        def dispose(path):
            real(path)
            if scratch:
                raise OSError(SENTINEL)

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"RUNNER_TEMP": folder}), \
                patch.object(runner, "host"), patch.object(runner, "checkout"), patch.object(runner.q, "toolchain"), \
                patch.object(runner.shutil, "disk_usage", return_value=type("Usage", (), {"free": 20*1024**3})), \
                patch.object(runner.shutil, "rmtree", side_effect=dispose), patch.object(runner, "command", command), \
                patch.object(runner.subprocess, "run", invoke), patch.object(runner, "inspect", side_effect=ValueError(SENTINEL)):
            result = runner.public(runner.execute())
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertEqual(sum("delete" in args for args in seen), 1)
        self.assertEqual(sum("create" in args for args in seen), 1)
        self.assertNotIn(SENTINEL, json.dumps(result))
        self.assertEqual(len(calls), 1 if compile_error else 2)
        if not compile_error:
            self.assertEqual([v for v in calls[1] if v.startswith("-only-testing:")],
                             ["-only-testing:" + i for i in sorted((K, M))])
            self.assertEqual(calls[1][-1], "test-without-building")
            self.assertIn("SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) TIMETRACE_R10", calls[0])
        return result

    def test_no_retry_on_failure_or_extraction_error(self):
        result = self.run_fixture()
        self.assertEqual((result["command"], result["stage"]), ("exit_65", "evidence"))
        self.assertEqual(result["simulator_cleanup"], "passed")
        self.assertEqual(result["scratch_cleanup"], "passed")

    def test_both_cleanup_failures_preserve_command_and_stage(self):
        result = self.run_fixture(cleanup=True, scratch=True)
        self.assertEqual((result["command"], result["stage"]), ("exit_65", "evidence"))
        self.assertEqual(result["simulator_cleanup"], "failed")
        self.assertEqual(result["scratch_cleanup"], "failed")

    def test_no_test_after_build_error_and_no_retry_on_invocation_timeout(self):
        result = self.run_fixture(compile_error=True)
        self.assertEqual((result["command"], result["stage"]), ("not_run", "compilation"))
        for exc, code in ((subprocess.TimeoutExpired(SENTINEL, 40), "timeout"), (OSError(SENTINEL), "invocation_error")):
            result = self.run_fixture(error=exc)
            self.assertEqual((result["command"], result["stage"]), (code, "test_execution"))
            self.assertEqual(result["simulator_cleanup"], "passed")
            self.assertEqual(result["scratch_cleanup"], "passed")
