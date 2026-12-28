# SPDX-License-Identifier: AGPL-3.0-only
"""Temporary synthetic Files and measurement records. No API or Xcode claims."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

from fixtures import ROOT
from test_ui_gate import fixture
from test_validation_script import CURRENT, current_tree
import test_simulator_contract

sys.path.insert(0, str(ROOT / "scripts"))
import native_evidence as proof
from ci_gate import verify_results
from ui_gate import expected_ui, validate_ui


class IntegratedTests(unittest.TestCase):
    def test_absent_plan_name_is_not_verified(self):
        unit = current_tree()
        del unit["testNodes"][0]["name"]
        with self.assertRaises(ValueError):
            verify_results(unit, set(CURRENT))

    def test_absent_ui_plan_name_is_not_verified(self):
        summary, tree = fixture()
        del tree["testNodes"][0]["name"]
        with self.assertRaises(ValueError):
            validate_ui(summary, tree, expected_ui())

    def test_mixed_project_ancestry(self):
        summary, tree = fixture()
        cases = tree["testNodes"][0]["children"][0]["children"][0]["children"]
        cases[0]["nodeIdentifierURL"] = cases[0]["nodeIdentifierURL"].replace("/TimeTrace/", "/TimeTraceUI/")
        with self.assertRaises(ValueError):
            validate_ui(summary, tree, expected_ui())

    def test_verified_xcresult_alone_cannot_satisfy_files_gate(self):
        harness = test_simulator_contract.SimulatorContractTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        harness.collect.side_effect = ValueError("Missing local Files output")
        with self.assertRaisesRegex(ValueError, "Missing local Files output"):
            harness.simulate()
        self.assertTrue(harness.discarded)


class OutputChecks(unittest.TestCase):
    device = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
    stamp = "2026-01-01T00:00:00.123Z"

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.group = self.root / self.device / "data/Containers/Shared/AppGroup" / self.device
        self.folder = self.group / "File Provider Storage"
        self.folder.mkdir(parents=True)
        self.metadata = self.group / ".com.apple.mobile_container_manager.metadata.plist"
        self.metadata.write_bytes(plistlib.dumps({"MCMMetadataIdentifier": "group.com.apple.FileProvider.LocalStorage"}))
        self.line = f"701 — {self.stamp}\n"
        self.pdf = f"TimeTrace\n701\n{self.stamp}"
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        self.data = {"txt": self.line, "md": "# TimeTrace\n\n- " + self.line,
                     "json": '[\n  {\n    "message" : "701",\n    "timestamp" : "' + self.stamp + '"\n  }\n]',
                     "pdf": "%PDF-1.4\nfixture\n%%EOF"}
        for ext, content in self.data.items():
            (self.folder / ("TimeTrace." + ext)).write_bytes(content.encode())

    def inspect(self):
        return proof.saved_outputs(proof.local_folder(self.root, self.device), self.now, self.now+1,
                                   lambda path: self.pdf)

    def test_four_files_required_and_no_fixture_text_disclosed(self):
        projection = self.inspect()
        self.assertEqual(set(projection), {"md", "txt", "json", "pdf"})
        self.assertTrue(all(len(d) == 64 for d in projection.values()))
        self.assertNotIn(self.stamp, json.dumps(projection))
        for path in self.folder.iterdir():
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises((ValueError, OSError)):
                    self.inspect()
                path.write_bytes(original + b"unselected")
                with self.assertRaises(ValueError):
                    self.inspect()
                path.write_bytes(original)

    def test_stale_timestamp_and_unrelated_pdf_text(self):
        self.now += 10
        with self.assertRaises(ValueError):
            self.inspect()
        self.now -= 10
        self.pdf += "\n702"
        with self.assertRaises(ValueError):
            self.inspect()

    def test_repeated_json_key_duplicate_files_and_provider_mismatch(self):
        path = self.folder / "TimeTrace.json"
        path.write_text(self.data["json"].replace('"701",', '"702", "message" : "701",'))
        with self.assertRaises(ValueError):
            self.inspect()
        path.write_text(self.data["json"])
        duplicate = self.folder / "TimeTrace 2.txt"
        duplicate.write_text(self.line)
        with self.assertRaises(ValueError):
            self.inspect()
        duplicate.unlink()
        self.metadata.write_bytes(plistlib.dumps({"MCMMetadataIdentifier": "other"}))
        with self.assertRaises(ValueError):
            self.inspect()

    def test_redirects_and_hard_links_never_count(self):
        path = self.folder / "TimeTrace.txt"
        backup = self.root / "external"
        path.rename(backup)
        path.symlink_to(backup)
        with self.assertRaises(ValueError):
            self.inspect()
        path.unlink()
        os.link(backup, path)
        with self.assertRaises(ValueError):
            self.inspect()
        self.assertEqual(backup.read_text(), self.line)


class TimingChecks(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.info = {"testIdentifier": proof.TIMING, "attachments": [
            {"suggestedHumanReadableName": "TimeTraceHistoryMilliseconds.json", "exportedFileName": "timing.json"}]}
        self.samples = {str(n): dict.fromkeys(proof.OPERATIONS, 1.5) for n in (1000, 10000, 20000)}

    def inspect(self):
        (self.folder / "manifest.json").write_text(json.dumps([self.info]))
        (self.folder / "timing.json").write_text(json.dumps(self.samples))
        return proof.history(self.folder)

    def test_complete_timing_metrics_bound_to_test(self):
        self.assertEqual(self.inspect()["main_actor_ms"], self.samples)
        self.info["testIdentifier"] = "Other/testMetrics()"
        with self.assertRaises(ValueError):
            self.inspect()

    def test_missing_duplicate_or_redirected_attachment(self):
        record = self.info["attachments"][0]
        for attachments in ([], [record, record], [dict(record, exportedFileName="../timing.json")]):
            self.info["attachments"] = attachments
            with self.assertRaises(ValueError):
                self.inspect()

    def test_operation_types_and_completeness(self):
        for value in (0, -1, None, True, "1", 1800001, float("inf")):
            self.samples["1000"]["editOne"] = value
            with self.assertRaises(ValueError):
                self.inspect()
        del self.samples["1000"]["editOne"]
        with self.assertRaises(ValueError):
            self.inspect()
        del self.samples["1000"]
        with self.assertRaises(ValueError):
            self.inspect()

    def test_unrelated_attachment_with_similar_prefix_is_not_a_measurement(self):
        for alias in ("TimeTraceHistoryMillisecondsPrevious.json", "TimeTraceHistoryMilliseconds.json.txt"):
            self.info["attachments"][0]["suggestedHumanReadableName"] = alias
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                self.inspect()

    def test_peak_resident_bytes_bound_to_complete_monotone_workload(self):
        title = "TimeTraceHistoryPeakRSSBytes.json"
        self.info["attachments"][0]["suggestedHumanReadableName"] = title
        peaks = {"baseline": 4096, "1000": 8192, "10000": 8192, "20000": 12288}

        def inspect(values):
            (self.folder / "manifest.json").write_text(json.dumps([self.info]))
            (self.folder / "timing.json").write_text(json.dumps(values))
            return proof.memory(self.folder)

        self.assertEqual(inspect(peaks)["peak_rss_bytes"], peaks)
        for value in (0, -1, 4096, 1.5, True, "8192", 2**63, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                inspect(dict(peaks, **{"10000": value}))
        for name in peaks:
            with self.subTest(name=name), self.assertRaises(ValueError):
                inspect({k: v for k, v in peaks.items() if k != name})
        self.info["testIdentifier"] = "Other/testHistory()"
        with self.assertRaises(ValueError):
            inspect(peaks)

    def test_real_unit_collection_requires_both_independent_attachments(self):
        bundle = self.folder / "run.xcresult"
        out = self.folder / "attachments"

        def export(*args):
            out.mkdir()
            (out / "manifest.json").write_text(json.dumps([self.info]))
            (out / "timing.json").write_text(json.dumps(self.samples))
            (out / "rss.json").write_text(json.dumps(dict.fromkeys(("baseline", "1000", "10000", "20000"), 4096)))

        with self.assertRaises(ValueError):
            proof.collect("unit", export, bundle, None, 0, 1)
        for path in out.iterdir():
            path.unlink()
        out.rmdir()
        self.info["attachments"].append({"suggestedHumanReadableName": "TimeTraceHistoryPeakRSSBytes",
                                         "exportedFileName": "rss.json"})
        result = proof.collect("unit", export, bundle, None, 0, 1)
        self.assertEqual(result["main_actor_ms"], self.samples)
        self.assertEqual(result["peak_rss_bytes"]["20000"], 4096)
        self.assertNotEqual(result["memory_sha256"], result["sha256"])

class CorrectedFiles(unittest.TestCase):
    def test_correction_requires_exact_ui_test_and_previous_month(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            event = dict(created=1767225600, corrected=1765756800, createdOffset=0, correctedOffset=0)
            manifest = [{"testIdentifier": proof.FILES, "attachments": [
                {"suggestedHumanReadableName": "TimeTraceSelectedEvent", "exportedFileName": "stamp.json"}]}]
            (folder / "manifest.json").write_text(json.dumps(manifest))
            path = folder / "stamp.json"
            path.write_text(json.dumps(event))
            self.assertEqual(proof.correction(folder)[0], event)
            for changed in (dict(corrected=event["created"]), dict(created=True), dict(corrected=1765843200),
                            dict(createdOffset=100000), dict(extra=0), dict(corrected=1765756800.5)):
                path.write_text(json.dumps({**event, **changed}))
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    proof.correction(folder)
            path.write_text(json.dumps(event))
            manifest[0]["testIdentifier"] = proof.TIMING
            (folder / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                proof.correction(folder)

    def test_four_formats_require_the_observed_corrected_second(self):
        case = OutputChecks()
        self.addCleanup(case.doCleanups)
        case.setUp()
        stamp = "2025-12-15T00:00:00.125Z"
        event = dict(created=int(case.now), corrected=1765756800, createdOffset=0, correctedOffset=0)

        def inspect():
            return proof.saved_outputs(case.folder, case.now, case.now + 10,
                                       lambda path: case.pdf.replace(case.stamp, stamp), observed=event)
        with self.assertRaises(ValueError):
            inspect()
        for ext, value in case.data.items():
            (case.folder / ("TimeTrace." + ext)).write_text(value.replace(case.stamp, stamp))
        self.assertEqual(set(inspect()), proof.FORMATS)
        event["corrected"] += 2
        with self.assertRaises(ValueError):
            inspect()
        event["corrected"] -= 2
        event["created"] -= 3600
        with self.assertRaises(ValueError):
            inspect()
