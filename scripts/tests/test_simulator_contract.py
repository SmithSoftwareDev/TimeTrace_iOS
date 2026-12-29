# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic evidence only. Do not run xcodebuild from the portable suite."""
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import ROOT
from test_ui_gate import fixture
sys.path.insert(0, str(ROOT / "scripts"))
import qualify_simulator as runner


class SimulatorContractTests(unittest.TestCase):
    device = "99999999-9999-4999-8999-999999999999"
    runtime = "com.apple.CoreSimulator.SimRuntime.iOS-17-0"
    model = "iPhone-SE-3rd-generation"

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder = Path(t.name)
        # This class simulates xcodebuild. Exercise the physical output parser
        # separately with actual temporary regular files in test_native_evidence.
        extra = patch.object(runner.native_evidence, "collect", return_value={"fixture": True})
        self.collect = extra.start()
        self.addCleanup(extra.stop)
        self.summary, self.tree = fixture()
        self.summary["devicesAndConfigurations"] = [
            {"device": {"platform": "iOS Simulator", "deviceId": self.device,
                        "deviceName": "PRIVATE-NAME", "osVersion": "17.0.0"}}]
        self.args = SimpleNamespace(commit="a"*40, tree="b"*40, suite="ui", runtime="17.0",
                                    model=self.model, configuration="Debug", appearance="dark")
        self.runtimes = {"runtimes": [dict(identifier=self.runtime, version="17.0", isAvailable=True)]}

    def test_destination_rejects_wrong_runtime_device_or_platform(self):
        runner.validate_destination(self.summary, self.device, "17.0")
        for key, value in (("platform", "iOS"), ("deviceId", "0"*32), ("osVersion", "17.1")):
            s = json.loads(json.dumps(self.summary))
            s["devicesAndConfigurations"][0]["device"][key] = value
            with self.assertRaises(ValueError):
                runner.validate_destination(s, self.device, "17.0")

    def test_refuse_unavailable_or_ambiguous_runtime(self):
        self.assertEqual(runner.runtime_id(self.runtimes, "17.0.0"), self.runtime)
        for wanted in ("17.1", "16.0", "current"):
            with self.assertRaises(ValueError):
                runner.runtime_id(self.runtimes, wanted)
        self.runtimes["runtimes"] *= 2
        with self.assertRaises(ValueError):
            runner.runtime_id(self.runtimes, "17.0")

    def test_dirty_or_wrong_revision_blocks_build(self):
        for commit, tree, status in (("c"*40, "b"*40, ""), ("a"*40, "d"*40, ""),
                                     ("a"*40, "b"*40, "?? untracked")):
            values = iter([commit, tree, status])
            with self.assertRaises(ValueError):
                runner.source_identity(lambda *args: next(values), self.args.commit, self.args.tree)

    def simulate(self, fail=""):
        devices = {"devices": {self.runtime: [{"udid": self.device, "state": "Booted",
                   "deviceTypeIdentifier": "com.apple.CoreSimulator.SimDeviceType."+self.model}]}}
        def fake(cmd, **options):
            if "xcresulttool" in cmd:
                kind = cmd[4]
                if fail == kind:
                    raise subprocess.CalledProcessError(1, cmd)
                data = self.summary if kind == "summary" else self.tree
                options["stdout"].write(json.dumps(data).encode())
            if cmd[0] == "xcodebuild" and cmd[-1] in ("build-for-testing", "test-without-building"):
                self.assertIn("CODE_SIGNING_REQUIRED=NO", cmd)
                self.assertIn("SWIFT_TREAT_WARNINGS_AS_ERRORS=YES", cmd)
                self.assertIn("platform=iOS Simulator,id=" + self.device, cmd)
                self.assertIn("CODE_SIGNING_ALLOWED=NO", cmd)
                self.assertIn("TimeTraceUI", cmd)
                self.actions.append(cmd[-1])
                action = "build" if cmd[-1] == "build-for-testing" else "execute"
                return SimpleNamespace(returncode=65 if fail in (action, action + "_cleanup") else 0)
            result = ""
            if "HEAD" in cmd:
                result = self.args.commit
            if "HEAD^{tree}" in cmd:
                result = self.args.tree
            if "-version" in cmd:
                result = "Xcode 26.3\nBuild version 17A1"
            if "--show-sdk-version" in cmd:
                result = "26.2"
            if "runtimes" in cmd:
                result = json.dumps(self.runtimes)
            if "devices" in cmd:
                result = json.dumps(devices)
            if "create" in cmd:
                result = self.device
            if "-showBuildSettings" in cmd:
                path = self.folder/"derived/Build/Products/Release-iphonesimulator/TimeTrace.app"
                result = json.dumps([dict(target="TimeTrace", buildSettings=self.release_fixture(path))])
            if "appearance" in cmd:
                result = "dark"
            if "delete" in cmd:
                self.assertEqual(cmd[-1], self.device)
                self.discarded = True
                if fail.endswith("cleanup"):
                    raise subprocess.CalledProcessError(1, cmd, output="PRIVATE-OUTPUT")
            return subprocess.CompletedProcess(cmd, 0, result)
        self.discarded = False
        self.actions = []
        for name in ("stages", "created"):
            (self.folder / name).unlink(missing_ok=True)
        with patch.object(runner.subprocess, "run", side_effect=fake):
            with (self.folder/"log").open("w") as log:
                return runner.run(self.args, self.folder, log)

    def test_compilation_and_execution_failures_stop_before_extraction(self):
        for event in ("build", "execute", "build_cleanup", "execute_cleanup"):
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.simulate(event)
            compile_only = event.startswith("build")
            actions = ["build-for-testing"] + ([] if compile_only else ["test-without-building"])
            self.assertEqual(self.actions, actions)
            trace = (self.folder / "stages").read_text().splitlines()
            self.assertEqual(trace[-2], "compilation" if compile_only else "test_execution")
            self.assertEqual(trace[-1], "cleanup_failed" if event.endswith("cleanup") else "cleanup_passed")
            self.assertFalse((self.folder / "summary.json").exists())
            self.assertNotIn("PRIVATE", str(trace))
            self.assertNotIn(self.device, str(trace))

    def test_cleanup_failure_blocks_an_otherwise_valid_result(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.simulate("cleanup")
        self.assertEqual((self.folder / "stages").read_text().splitlines()[-2:],
                         ["validated", "cleanup_failed"])

    def test_verified_projection_excludes_private_fields(self):
        result = self.simulate()
        self.assertTrue(self.discarded)
        self.assertEqual(len(result["results"]), 11)
        self.assertNotIn(self.device, json.dumps(result))
        self.assertNotIn("PRIVATE-NAME", json.dumps(result))

    def test_nonzero_commands_even_with_valid_data_never_pass(self):
        for failed in ("summary", "tests", "build"):
            with self.subTest(command=failed):
                for f in self.folder.glob("*.json"):
                    f.unlink()
                with self.assertRaises((subprocess.CalledProcessError, ValueError)):
                    self.simulate(failed)
                self.assertTrue(self.discarded)

    def test_release_simulation_requires_verified_binary_projection(self):
        self.args.configuration = "Release"
        result = self.simulate()
        self.assertTrue(result["release"]["privacy_match"])
        self.assertEqual(result["release"]["optimization"], "-O")
        self.assertTrue(self.discarded)

    @staticmethod
    def macho(cpu=0x0100000C, platform=7, minimum=17 << 16, sdk=(26 << 16) | (2 << 8)):
        command = struct.pack("<6I", 0x32, 24, platform, minimum, sdk, 0)
        return struct.pack("<8I", 0xfeedfacf, cpu, 0, 2, 1, len(command), 0, 0) + command

    def test_release_rejects_non_simulator_executable_and_wrong_sdk(self):
        product = self.folder / "TimeTrace.app"
        settings = self.release_fixture(product)
        for binary in (b"synthetic text", self.macho(platform=2), self.macho(cpu=12),
                       self.macho(minimum=18 << 16), self.macho(sdk=16 << 16), self.macho()[:-1]):
            with self.subTest(binary=binary), self.assertRaises(ValueError):
                (product / "TimeTrace").write_bytes(binary)
                runner.inspect_release(product, settings)

    def test_fat_simulator_slices_must_match_platform_and_architecture(self):
        arm, intel = self.macho(), self.macho(cpu=0x01000007)
        hdr = struct.pack(">2I",0xcafebabe,2)
        off1, off2 = 64, 128
        hdr += struct.pack(">5I",0x0100000C,0,off1,len(arm),0)
        hdr += struct.pack(">5I",0x01000007,0,off2,len(intel),0)
        fat = hdr.ljust(off1,b"\0") + arm
        fat = fat.ljust(off2,b"\0") + intel
        self.assertEqual(runner.simulator_macho(fat)["architectures"], ["arm64","x86_64"])
        for mutated in (fat[:off2]+self.macho(cpu=0x01000007,platform=2),
                        fat[:off2]+self.macho(cpu=0x01000007,sdk=26 << 16),
                        fat[:off2]+arm, fat[:-1]):
            with self.subTest(mutated=mutated), self.assertRaises(ValueError):
                runner.simulator_macho(mutated)

    def release_fixture(self, product):
        import plistlib
        product.mkdir(parents=True)
        (product / "TimeTrace").write_bytes(self.macho())
        (product / "TimeTrace").chmod(0o755)
        (product / "Assets.car").write_bytes(b"synthetic")
        (product / "PrivacyInfo.xcprivacy").write_bytes((ROOT / "TimeTrace/PrivacyInfo.xcprivacy").read_bytes())
        (product / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "org.example.MomentLine", "CFBundleShortVersionString": "0.1",
            "CFBundleVersion": "3", "MinimumOSVersion": "17.0", "CFBundleExecutable": "TimeTrace",
            "UIDeviceFamily": [1], "CFBundleSupportedPlatforms": ["iPhoneSimulator"]}))
        settings = dict(CONFIGURATION="Release", PLATFORM_NAME="iphonesimulator",
                        PRODUCT_BUNDLE_IDENTIFIER="org.example.MomentLine",
                        IPHONEOS_DEPLOYMENT_TARGET="17.0", TARGETED_DEVICE_FAMILY="1",
                        SWIFT_OPTIMIZATION_LEVEL="-O", SWIFT_COMPILATION_MODE="wholemodule",
                        ENABLE_TESTABILITY="NO", ENABLE_PREVIEWS="NO", CODE_SIGNING_ALLOWED="NO")
        return settings

    def test_release_product_settings_and_inventory(self):
        import plistlib
        product = self.folder / "TimeTrace.app"
        settings = self.release_fixture(product)
        self.assertTrue(runner.inspect_release(product, settings)["privacy_match"])
        for key, value in (("CONFIGURATION", "Debug"), ("SWIFT_OPTIMIZATION_LEVEL", "-Onone"),
                           ("ENABLE_TESTABILITY", "YES"), ("ENABLE_PREVIEWS", "YES"),
                           ("CODE_SIGNING_ALLOWED", "YES"), ("SWIFT_ACTIVE_COMPILATION_CONDITIONS", "DEBUG")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                runner.inspect_release(product, dict(settings, **{key: value}))
        (product / "entries.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            runner.inspect_release(product, settings)
        (product / "entries.json").unlink()
        (product / "PrivacyInfo.xcprivacy").write_bytes(plistlib.dumps({}))
        with self.assertRaises(ValueError):
            runner.inspect_release(product, settings)

    def test_runtime_identifier_agrees_with_reported_version(self):
        self.assertEqual(runner.runtime_id(self.runtimes, "17.0.0"), self.runtime)
        for suffix in ("17-1", "17-0-", "17-00", "26-1", "17-0-1"):
            item = self.runtimes["runtimes"][0]
            item["identifier"] = "com.apple.CoreSimulator.SimRuntime.iOS-" + suffix
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                runner.runtime_id(self.runtimes, "17.0")

    def test_reject_noncanonical_destination_aliases(self):
        device = self.summary["devicesAndConfigurations"][0]["device"]
        for alias in (self.device.replace("-", ""), "{" + self.device + "}",
                      "urn:uuid:" + self.device, "-" + self.device):
            device["deviceId"] = alias
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                runner.validate_destination(self.summary, self.device, "17.0")

    def test_release_requires_independent_regular_products(self):
        product = self.folder / "TimeTrace.app"
        settings = self.release_fixture(product)
        link = self.folder / "other"
        for original in sorted(product.iterdir()):
            os.link(original, link)
            with self.subTest(name=original.name), self.assertRaises(ValueError):
                runner.inspect_release(product, settings)
            link.unlink()
        self.assertTrue(runner.inspect_release(product, settings)["privacy_match"])

    def test_summary_and_tree_must_be_independent_files(self):
        paths = (self.folder / "summary.json", self.folder / "tree.json")
        for path, value in zip(paths, (self.summary, self.tree)):
            path.write_text(json.dumps(value))
        self.assertIn("results", runner.inspect_results(*paths, "ui", self.device, "17.0"))
        for path in paths:
            for kind in ("link", "symlink"):
                original = self.folder / "original"
                path.rename(original)
                getattr(os, kind)(original, path)
                with self.subTest(path=path.name, kind=kind), self.assertRaises(ValueError):
                    runner.inspect_results(*paths, "ui", self.device, "17.0")
                path.unlink()
                original.rename(path)
