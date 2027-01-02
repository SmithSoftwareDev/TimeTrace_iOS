# SPDX-License-Identifier: AGPL-3.0-only
"""Fictional full-suite controls. No signing, simulator boot or application execution."""
import contextlib
import copy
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
from test_failure_evidence import DEVICE, MODEL, SENTINEL, views
from test_validation_script import current_summary, current_tree
import r15 as host
import r15_history as h
import r15_results as rr
import r15_wire as wire

FIELD = "suggestedHumanReadableName"
FILE = "exportedFileName"
START = 1780010000
WINDOW = (START * 10**9, (START + 45) * 10**9)


def encode(data):
    return json.dumps(data, separators=(",", ":"), sort_keys=True).encode("ascii")


def data():
    summary = current_summary()
    summary.update(startTime=START + 1, finishTime=START + 39,
                   devicesAndConfigurations=[dict(device=MODEL.copy())])
    tree = current_tree()
    tree["devices"] = [MODEL.copy()]
    return summary, tree


def leaves(tree):
    return tree["testNodes"][0]["children"][0]["children"][0]["children"]


def clean(**kw):
    state = dict(command="exit_0", hint="unavailable", stage="verified", reason="none",
                 source="passed", simulator_cleanup="passed", scratch_cleanup="passed",
                 stats=wire.PERFECT, forms=["json", "json"])
    state.update(kw)
    return state


def compact(state):
    line, accepted = wire.render(state)
    if wire.receive(line) != accepted:
        raise AssertionError()
    return json.loads(line[len(wire.PREFIX):])


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "attachments"
        self.details = [{FIELD: title + ".json", FILE: f"file{i}.json",
                         "timestamp": START + 20, "uniformTypeIdentifier": "public.json",
                         "deviceId": DEVICE, "repetitionNumber": 1} for i, title in enumerate(h.HISTORY)]
        self.row = dict(testIdentifier=h.ap.METRICS + "()",
                        testIdentifierURL="test://com.apple.xcode/TimeTrace/" + h.ap.METRICS,
                        attachments=self.details)
        self.clock = {n: {key: 2.5 for key in h.OPERATIONS} for n in h.SIZES}
        self.rss = {"baseline": 100, "1000": 101, "10000": 101, "20000": 105}

    def export(self):
        self.folder.mkdir(exist_ok=True)
        for n, v in (("manifest.json", [self.row]), ("file0.json", self.clock), ("file1.json", self.rss)):
            self.write(n, encode(v))

    def write(self, n, b):
        p = self.folder / n
        p.write_bytes(b)
        os.utime(p, (START + 33, START + 33))

    def read(self):
        return h.verify(self.folder, DEVICE, {}, WINDOW)

    def bad(self):
        self.export()
        with self.assertRaises(ValueError):
            self.read()


class History(Fixture):
    def test_precise_roles_and_decorations(self):
        for end, key in (("", "bare"), (".json", "json"), ("_0.json", "index"),
                         ("_" + DEVICE + ".json", "uuid"), ("_1_" + DEVICE + ".json", "index_uuid")):
            with self.subTest(end=end):
                for i, item in enumerate(self.details):
                    item[FIELD] = h.HISTORY[i] + end
                self.export()
                observed, proof = self.read()
                self.assertEqual(proof["forms"], [key, key])
                self.assertEqual(observed["peak_rss_bytes"], self.rss)
                self.assertEqual(observed["main_actor_ms"], self.clock)
                self.assertEqual(proof["manifest"], h.sha((self.folder / "manifest.json").read_bytes()))

    def test_reverse_order_and_bare_owner(self):
        self.row["testIdentifier"] = h.ap.METRICS.split("/", 1)[1]
        self.row["testName"] = h.ap.METRICS.split("/")[-1]
        self.row["attachments"].reverse()
        self.export()
        self.assertEqual(self.read()[0]["main_actor_ms"], self.clock)

    def test_unexpected_decorations(self):
        for suffix in (".JSON", ".json.json", "_thing.json", "_02.json", "%20.json", "/x",
                       "_1_bad.json", ".log", "_01_.json", ".json ", "_0.json?test"):
            with self.subTest(suffix=suffix):
                self.details[0][FIELD] = h.HISTORY[0] + suffix
                self.bad()

    def test_alias_and_owner_substitution(self):
        for obj in (self.row, self.details[1]):
            for k, v in (("targetName", "Other"), ("deviceId", "second"), ("testName", "other"),
                         ("testIdentifier", h.ap.KEYCHAIN), ("testIdentifierURL", "test://other"),
                         ("nodeIdentifier", h.ap.KEYCHAIN), ("executionId", "different"),
                         ("repetitionNumber", True), ("arguments", ["x"]), ("configurationId", "other"),
                         ("result", "Failed"), ("isAssociatedWithFailure", True)):
                with patch.dict(obj, {k: v}):
                    self.bad()

    def test_cardinality_and_interference(self):
        for details in ([], self.details[:1], self.details + self.details, self.details + [{FIELD: SENTINEL}]):
            with patch.dict(self.row, attachments=details):
                self.bad()

    def test_duplicate_title_and_wrong_role(self):
        with patch.dict(self.details[1], {FIELD: h.HISTORY[0]}):
            self.bad()
        with patch.dict(self.details[1], {FIELD: h.HISTORY[0]}), patch.dict(self.details[0], {FIELD: h.HISTORY[1]}):
            self.bad()

    def test_paths(self):
        for name in ("../file0.json", ".file", "File0.json", "manifest.json", "", "NUL/other"):
            with patch.dict(self.details[1], {FILE: name}):
                self.bad()

    def test_link_or_stale_input(self):
        self.export()
        x = self.folder / "file0.json"
        os.utime(x, (START-22, START-22))
        with self.assertRaises(ValueError):
            self.read()
        self.export()
        x.rename(self.root / "outside")
        x.symlink_to(self.root / "outside")
        with self.assertRaises(ValueError):
            self.read()

    def test_unlisted_copy(self):
        self.export()
        self.write("unexpected", encode(self.clock))
        with self.assertRaises(ValueError):
            self.read()

    def test_digest_type_and_clocks(self):
        for item in self.details:
            item["timestamp"] -= 978307200
        self.export()
        self.read()
        with patch.dict(self.details[1], timestamp=START + 22):
            self.bad()
        with patch.dict(self.details[1], uniformTypeIdentifier="public.text"):
            self.bad()

    def test_strict_duration(self):
        for item in (0, -1, -0., "1", True, 1800001, None, float("inf"), float("nan")):
            with patch.dict(self.clock["1000"], reopen=item):
                self.bad()
        self.export()
        for value in (b'1e9999', b'1e-9999', b'1.80000000000000000001e6', b'2.5,"reopen":2.5'):
            self.write("file0.json", encode(self.clock).replace(b'"reopen":2.5', b'"reopen":' + value))
            with self.assertRaises(ValueError):
                self.read()

    def test_scope_keys(self):
        with patch.dict(self.clock, {"2000": self.clock["1000"]}):
            self.bad()
        del self.clock["1000"]["saveOne"]
        self.clock["1000"]["saveOneSeconds"] = 1
        self.bad()

    def test_high_water_values(self):
        for item in (0, -1, 100, 104.0, True, 2**63, "105", None):
            with patch.dict(self.rss, {"20000": item}):
                self.bad()
        with patch.dict(self.rss, {"20000": 2**63-1}):
            self.export()
            self.read()


class Results(Fixture):
    def reject(self, pair, command="exit_0"):
        with self.assertRaises((ValueError, KeyError, TypeError)):
            rr.primary(*pair, DEVICE, None, WINDOW, {"command": command})

    def test_exact_105(self):
        state = {"command": "exit_0"}
        rr.primary(*data(), DEVICE, None, WINDOW, state)
        self.assertEqual(state["stats"], wire.PERFECT)

    def test_duplicate_and_incomplete(self):
        for mode in ("missing", "repeat", "unexpected", "wrong_status", "wrapped"):
            s, t = data()
            cases = leaves(t)
            if mode == "missing":
                cases.pop()
            elif mode == "repeat":
                cases[0] = copy.deepcopy(cases[1])
            elif mode == "unexpected":
                cases[0]["name"] = "testOther()"
            elif mode == "wrapped":
                cases[0]["children"] = [copy.deepcopy(cases[0])]
            else:
                cases[0]["result"] = "Skipped"
            self.reject((s, t))

    def test_context_conflicts(self):
        for key, value in (("testRunId", 42), ("executionId", 3), ("iterationNumber", 1),
                           ("repetitionNumber", 2), ("arguments", None), ("platform", "iOS"),
                           ("deviceId", "other"), ("targetName", "TimeTraceUITests"),
                           ("attemptNumber", 2), ("testPlanId", 1)):
            s, t = data()
            for obj in (s, t, t["devices"][0], t["testNodes"][0], leaves(t)[0]):
                with patch.dict(obj, {key: value}):
                    self.reject((s, t))

    def test_single_tree_and_device(self):
        s, t = data()
        d = s["devicesAndConfigurations"][0]
        for obj in (s, d, t["devices"][0], t["testNodes"][0], leaves(t)[0]):
            with patch.dict(obj, testNodes=[{"result": "Failed"}]):
                self.reject((s, t))
        for obj in (s, d, d["device"], t, t["devices"][0]):
            for bad in (dict(children=[]), dict(nodeIdentifier="other"), dict(testIdentifierURL="test://wrong"),
                        dict(modelCode="iPad1,1"), dict(architecture="x86_64")):
                with patch.dict(obj, bad):
                    self.reject((s, t))
        d["device"].update(modelCode="iPhone15,4", architecture="arm64")
        rr.primary(s, t, DEVICE, None, WINDOW, {"command": "exit_0"})

    def test_time_and_positive_issues(self):
        s, t = data()
        for u in (dict(durationInSeconds=-3), dict(durationInSeconds=520),
                  dict(startTime=START+3, endTime=START+2), dict(failureText="Fictional failure"),
                  dict(startTime=START-4)):
            with patch.dict(leaves(t)[0], u):
                self.reject((s, t))
        with patch.dict(t, startTime=START+42):
            self.reject((s, t))

    def test_mixed_destination(self):
        s, t = data()
        t["devices"] *= 2
        self.reject((s, t))

    def test_conflicting_destination_result(self):
        s, t = data()
        t["devices"][0]["result"] = "Failed"
        self.reject((s, t))

    def test_bad_ancestry_and_summary(self):
        s, t = data()
        for item, key, bad in ((t["testNodes"][0], "name", "Other"),
                               (s, "totalTestCount", 104), (s, "expectedFailures", False),
                               (s, "testFailures", [{}]), (t, "passedTests", 104),
                               (t["testNodes"][0]["children"][0], "name", "Other")):
            with patch.dict(item, {key: bad}):
                self.reject((s, t))

    def test_command_precedence(self):
        self.reject(data(), "exit_65")
        self.reject(views(1))
        self.reject(views(1), "timeout")

    def test_verified_failures_and_name_ceiling(self):
        for count in (1, 2, 3, 4):
            s, t = views(count)
            state = dict(command="exit_65", simulator_cleanup="passed", scratch_cleanup="failed",
                         source="passed", hint="unavailable")
            self.assertIsNone(rr.primary(s, t, DEVICE, None, WINDOW, state))
            r = compact(state)
            self.assertEqual(r["stage"], "native_failure")
            self.assertEqual(len(r["failed_cases"]), min(3, count))
            self.assertNotIn(SENTINEL, str(r))
            self.assertEqual(r["qualification"], "withheld")

    def test_wrong_failure_alias(self):
        s, t = views(1)
        for d in (dict(testName="testOther()"), dict(result="Passed"), dict(deviceId="bad")):
            with patch.dict(s["testFailures"][0], d):
                self.reject((s, t), "nonzero")

    def test_partial_failure(self):
        state = dict(command="nonzero")
        rr.primary(*views(1, True), DEVICE, None, WINDOW, state)
        self.assertEqual(state["stage"], "native_failure")
        self.assertEqual(state["stats"][1], 103)

    def full(self, change=None):
        bundle = self.root / "unit.xcresult"
        bundle.mkdir()
        (bundle / "Info.plist").write_bytes(b"synthetic")
        os.utime(bundle / "Info.plist", (START+20, START+20))
        docs = dict(zip(("summary", "tests"), data()))
        def read(_, name, *args, **kwargs):
            return docs[name], encode(docs[name])
        def run(args, path, deadline):
            if args[0] == "xcrun":
                self.export()
                return 0
            require_python = args[:3] == [sys.executable, "-I", "-B"]
            self.assertTrue(require_python)
            code = subprocess.run(args, capture_output=True, check=True).returncode
            if change:
                change()
            return code
        state = {"command": "exit_0"}
        with patch.object(rr.fe, "read_view", read), patch.object(rr.r10.q, "SOURCE", ROOT):
            rr.output(state, bundle, DEVICE, None, WINDOW, time.monotonic()+20, run)
        return state

    def test_independent_private_replay(self):
        self.details[0][FIELD] = h.HISTORY[0] + "_0_" + DEVICE + ".json"
        self.assertEqual(self.full()["forms"], ["index_uuid", "json"])

    def test_replay_receipt_bytes(self):
        def mutation():
            p = self.root / "receipt.json"
            p.write_bytes(p.read_bytes().replace(b'"failedTests":0', b'"failedTests":false'))
        with self.assertRaises(ValueError):
            self.full(mutation)

    def test_replay_manifest_bytes(self):
        with self.assertRaises(ValueError):
            self.full(lambda: self.write("manifest.json", b" " + encode([self.row])))


class Projection(unittest.TestCase):
    def test_one_acceptance(self):
        self.assertEqual(compact(clean())["qualification"], "accepted")

    def test_blocked_cleanup_has_valid_measurement_counts(self):
        for attr in ("simulator_cleanup", "scratch_cleanup", "source"):
            body = compact(clean(**{attr: "failed"}))
            self.assertEqual(body["qualification"], "withheld")
            self.assertEqual((body["timing_count"], body["peak_count"]), (21, 4))

    def test_malformed_positive_and_disclosure(self):
        for k, v in [("stats", (105, 0, 0, False, 105, 0, 0)), ("stats", (104, 1, 0, 0, 104, 0, 0)),
                     ("hint", SENTINEL), ("command", "nonzero"), ("reason", "unknown"), ("source", None),
                     ("stage", "complete"), ("cases", []), ("details", [SENTINEL])]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(host.finish(clean(**{k:v})), 1)
            self.assertNotIn(SENTINEL, buf.getvalue())
            self.assertNotIn("accepted", buf.getvalue())

    def test_tampering_rejected(self):
        line, _ = wire.render(clean())
        for edited in (line.replace("105", "104"), line.replace("21", "20"),
                       line.replace("unit_debug_105", "focused_pair"),
                       line.replace('"expected":105', '"expected":105,"expected":105'),
                       line.replace("adhoc", "unavailable"), line+" ", line.replace("exit_0", "exit_65"),
                       line.replace('"static_hint"', '"foreign"')):
            with self.assertRaises((ValueError, KeyError)):
                wire.receive(edited)

    def test_no_failure_names_from_unvalidated_bundle(self):
        with self.assertRaises(ValueError):
            wire.render(dict(stage="views", reason="bundle", command="exit_65", cases=[SENTINEL],
                             source="passed", scratch_cleanup="failed", simulator_cleanup="failed", hint="id_only"))

    def test_early_stop_never_accepted(self):
        for step in ("boot_status", "device_enumeration", "appearance_read", "product", "signature"):
            body = compact(dict(stage=step, reason="timeout", command="not_run",
                                scratch_cleanup="passed", simulator_cleanup="passed", source="passed"))
            self.assertEqual(body["qualification"], "withheld")
            self.assertNotIn("signature", body)

    def test_failure_plus_missing_result(self):
        failed = dict(command="exit_65", stage="views", reason="summary", source="failed",
                      simulator_cleanup="passed", scratch_cleanup="failed", hint="unavailable")
        body = compact(failed)
        self.assertEqual(body["command"], "exit_65")
        self.assertEqual(body["evidence"], "rejected")
        self.assertNotIn("failed_cases", body)

    def test_measurement_failure_after_passed_tests(self):
        v = clean(stage="history", role="milliseconds", reason="suffix_json")
        del v["forms"]
        body = compact(v)
        self.assertEqual(body["leaves"]["passed"], 105)
        self.assertEqual(body["qualification"], "withheld")
        self.assertNotIn("timing_count", body)


class Launch(Fixture):
    def test_full_argv_and_approved_environment(self):
        with patch.dict(os.environ, {"TIMETRACE_RUNNER_ENVIRONMENT": "github-hosted"}, clear=True):
            build, test = [host.argv(self.root, DEVICE, t) for t in (False, True)]
            self.assertEqual(build[:-1], test[:-3])
            for args in (build, test):
                self.assertIn("CODE_SIGN_IDENTITY=-", args)
                self.assertIn("SWIFT_ACTIVE_COMPILATION_CONDITIONS=DEBUG", args)
                self.assertFalse(any("TIMETRACE_R" in x or "only-testing" in x or
                                     "CODE_SIGNING_" in x or "skip-testing" in x for x in args))

    def test_build_variable_conflicts(self):
        for name in ("CODE_SIGNING_ALLOWED", "CODE_SIGNING_REQUIRED", "DEVELOPMENT_TEAM", "TEST_HOST",
                     "OTHER_SWIFT_FLAGS", "PROVISIONING_PROFILE_SPECIFIER", "XCODE_XCCONFIG_FILE",
                     "SDKROOT", "PRODUCT_BUNDLE_IDENTIFIER", "TIMETRACE_R10", "TIMETRACE_R14"):
            with patch.dict(os.environ, {name: "other"}, clear=True), self.assertRaises(ValueError):
                host.argv(self.root, DEVICE, True)

    def test_substitution_refused(self):
        for test in (True, False):
            args = host.argv(self.root, DEVICE, test)
            for item in ("-allowProvisioningUpdates", "CODE_SIGNING_ALLOWED=NO", "-sdk", "-only-testing:X",
                         "-skip-testing:Y", "-retry-tests-on-failure", "DEVELOPMENT_TEAM=another"):
                with self.assertRaises(ValueError):
                    host.verify_args(args+[item], self.root, DEVICE, test)

    def test_expired_process_never_launched(self):
        with patch.object(host.subprocess, "Popen") as proc, self.assertRaises(TimeoutError):
            host.run(["fiction"], self.root, time.monotonic()-1)
        proc.assert_not_called()

    def test_real_controlled_child_timeout(self):
        with self.assertRaises((TimeoutError, subprocess.TimeoutExpired)):
            host.run([sys.executable, "-I", "-c", "import time; time.sleep(3)"],
                     self.root, time.monotonic()+0.1)
        self.assertEqual(host.run([sys.executable, "-I", "-c", "raise SystemExit(7)"],
                                  self.root, time.monotonic()+5), 7)

    def test_budget_cannot_be_reset(self):
        self.assertEqual([host.SETUP, host.BUILD, host.WORK, host.PROOF, host.POST],
                         [600, 1020, 1800, 2010, 2085])
        self.assertEqual(host.POST+60+45+240+90, 42*60)
        for t in range(0, 2086):
            for end in (host.SETUP, host.BUILD, host.WORK, host.PROOF, host.POST):
                with patch.object(time, "monotonic", lambda: t):
                    if t >= end:
                        with self.assertRaises(TimeoutError):
                            host.base.remaining(end)
                    else:
                        self.assertEqual(host.base.remaining(end), end-t)

    def simulate(self, *, commands=(0, 0), fail=None, post=False):
        called = []
        prepared = self.root, ()
        def invoke(args, source, deadline):
            called.append(args)
            if fail == len(called):
                raise subprocess.TimeoutExpired(args, 1)
            if isinstance(commands[len(called)-1], Exception):
                raise commands[len(called)-1]
            return commands[len(called)-1]
        def fake_result(state, *args):
            if state["command"] == "exit_0":
                state.update(stats=wire.PERFECT, forms=["bare", "json"])
                rr.step(state, "verified", "none")
            else:
                rr.step(state, "views", "tests")
                raise ValueError()
        def simulator(folder, state, profile, worker):
            state["simulator_cleanup"] = "passed"
            worker(folder, DEVICE, None, state, profile)
        with patch.dict(os.environ, {"RUNNER_TEMP":str(self.root)}, clear=True), \
                patch.object(host.base, "host"), patch.object(host.base, "checkout",
                    side_effect=[None, ValueError() if post else None]), \
                patch.object(host, "prepare", return_value=prepared), patch.object(host, "pristine"), \
                patch.object(host.shutil, "disk_usage", return_value=type("Space", (), {"free": 20*1024**3})), \
                patch.object(host.base, "simulator", simulator), patch.object(host.products, "product"), \
                patch.object(host.products, "signature", return_value="unavailable"), \
                patch.object(host, "run", side_effect=invoke), patch.object(host.results, "output", fake_result):
            state = host.execute()
        self.assertFalse(list(self.root.iterdir()))
        return compact(state), called

    def test_single_launch(self):
        body, seen = self.simulate()
        self.assertEqual(body["qualification"], "accepted")
        self.assertEqual([x[-1] for x in seen], ["build-for-testing", "test-without-building"])

    def test_fail_and_preserve(self):
        for k in (1,2):
            body, calls = self.simulate(fail=k)
            self.assertEqual(body["reason"], "timeout")
            self.assertEqual(body["qualification"], "withheld")
            self.assertEqual(len(calls), k)
        body, calls = self.simulate(commands=(0,65), post=True)
        self.assertEqual((body["command"],body["source"],body["stage"]), ("exit_65","failed","views"))
        self.assertEqual(body["qualification"], "withheld")

    def test_compilation_nonzero(self):
        body, calls = self.simulate(commands=(65,))
        self.assertEqual(body["stage"], "compilation")
        self.assertEqual(body["command"], "not_run")
        self.assertEqual(len(calls), 1)

    def test_compilation_launch_failure(self):
        for status, reason in ((FileNotFoundError(), "invocation_error"), (False, "invocation_error"),
                               (-9, "signal"), (65, "nonzero")):
            body, calls = self.simulate(commands=(status,))
            self.assertEqual(len(calls), 1)
            self.assertEqual((body["stage"], body["command"], body["reason"]),
                             ("compilation", "not_run", reason))

    def test_failed_postcheck_veto(self):
        body, calls = self.simulate(post=True)
        self.assertEqual(body["source"], "failed")
        self.assertEqual(body["qualification"], "withheld")



class Accounting(Fixture):
    def test_duration_must_fit_its_enclosing_span(self):
        row = {"main_actor_ms": self.clock}
        rr.elapsed(row, WINDOW, {})
        for item in (1_800_000, 10000):
            with patch.dict(self.clock["10000"], dict.fromkeys(h.OPERATIONS, item)), self.assertRaises(h.Invalid):
                rr.elapsed(row, WINDOW, {})
        with patch.dict(self.clock["20000"], saveOne=3000), self.assertRaises(h.Invalid):
            rr.elapsed(row, WINDOW, {"durationInSeconds": 1})

    def test_anchored_measurement_stamp(self):
        s, t = data()
        p = t["testNodes"][0]
        group = next(g for g in p["children"][0]["children"] if g["name"] == "LogTests")
        leaf = next(c for c in group["children"] if c["name"] == h.ap.METRICS.split("/")[-1] + "()")
        self.export()
        for item in (s, t["devices"][0], p, group, leaf):
            with patch.dict(item, startTime=START + 29, finishTime=START+35):
                observed, _ = rr.measurement_span(s, t, WINDOW)
                with self.assertRaises(h.Invalid):
                    h.verify(self.folder, DEVICE, {}, WINDOW, observed)

    def test_missing_case_launch_summary(self):
        s, t = data()
        s.update(totalTestCount=0, passedTests=0, result="Failed",
                 testFailures=[dict(targetName="TimeTraceTests", failureText="Test host failed to launch")])
        t["testNodes"] = []
        state = dict(command="exit_65", source="passed", simulator_cleanup="passed",
                     scratch_cleanup="passed", hint="unavailable")
        rr.primary(s, t, DEVICE, None, WINDOW, state)
        self.assertEqual(compact(state)["reason"], "host_launch")

    def test_raw_view_byte_preservation(self):
        # Mock only the absent Apple CLI with a short controlled Python subprocess.
        raw = b'{"value": 1}\n'
        original = subprocess.Popen
        def fake(args, **kw):
            self.assertIn("xcresulttool", args)
            return original([sys.executable, "-I", "-c", "print('{\"value\": 1}')"], **kw)
        with patch.object(subprocess, "Popen", side_effect=fake):
            self.assertEqual(rr.fe.read_view(self.root, "summary", time.monotonic()+4, with_bytes=True),
                             (dict(value=1), raw))
            self.assertEqual(rr.fe.read_view(self.root, "summary", time.monotonic()+4), dict(value=1))

    def test_active_workflow_scope(self):
        wf = (ROOT/".github/workflows/qualify-native.yml").read_text()
        for literal in ("ci/d-pre-native-r15", "github.event.created == true", "github.event.forced == false",
                        "github.run_attempt == '1'", "timeout-minutes: 42", "contents: read",
                        "runs-on: macos-26", "r15.py", host.base.COMMIT):
            self.assertIn(literal, wf)
        self.assertEqual(wf.count("persist-credentials: false"), 2)
        for literal in ("upload-artifact", "actions/cache", "workflow_dispatch", "pull_request",
                        "r14.py", "-only-testing", "TIMETRACE_R10"):
            self.assertNotIn(literal, wf)

    def test_setup_workflow_guards(self):
        event = self.root / "event.json"
        repo = "SmithSoftwareDev/TimeTrace_iOS"
        env = dict(GITHUB_REPOSITORY=repo, GITHUB_REPOSITORY_ID="1503017113",
                   GITHUB_REF=host.REF, GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1", GITHUB_JOB=host.JOB,
                   RUNNER_ARCH="ARM64", RUNNER_OS="macOS", GITHUB_EVENT_PATH=str(event), GITHUB_SHA="a"*40,
                   TIMETRACE_RUNNER_ENVIRONMENT="github-hosted")
        base = dict(created=True, forced=False, before="0"*40, after=env["GITHUB_SHA"], ref=host.REF,
                    repository=dict(full_name=repo, private=False, visibility="public", id=1503017113))
        with patch.dict(os.environ, env), patch.object(host.base.sys, "platform", "darwin"), \
                patch.object(host.base.platform, "machine", return_value="arm64"):
            event.write_bytes(encode(base))
            host.base.host(host.REF, host.JOB)
            for key in ("GITHUB_RUN_ATTEMPT", "GITHUB_JOB", "GITHUB_REF", "RUNNER_ARCH", "GITHUB_SHA"):
                with patch.dict(os.environ, {key: "other"}), self.assertRaises(ValueError):
                    host.base.host(host.REF, host.JOB)
            for altered in (dict(created=False), dict(forced=True), dict(before="a"*40)):
                event.write_bytes(encode(dict(base, **altered)))
                with self.assertRaises(ValueError):
                    host.base.host(host.REF, host.JOB)
