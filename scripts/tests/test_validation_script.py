# SPDX-License-Identifier: AGPL-3.0-only
"""Mock the Apple commands to test shell wiring; this never compiles Swift."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from fixtures import BASELINE, ROOT, baseline_tree, case, tree, summary


# Keep the original 21 identities immutable in the baseline fixture. The
# shell's synthetic success must include storage, privacy and journal tests.
STORAGE_METHODS = (
    "testEncryptedRoundTripNonceUnicodeAndEmptyDeletion",
    "testAuthenticatedHeaderNonceCiphertextTagAndTruncationReject",
    "testMissingWrongLengthWrongAndUnavailableKeyNeverReplaced",
    "testMissingFileStaleKeychainAndDowngradeRejected",
    "testLegacyV2MigrationPreservesCorrectionAndOrder",
    "testMigrationInterruptionBeforeKeyAndBeforeReplacement",
    "testMigrationInterruptionAfterReplacementReopensWithoutRewrite",
    "testPendingMigrationRejectsChangedLegacyMissingSourceAndUnrelatedCiphertext",
    "testFreshInitializationRetryAndMissingPendingKeyCiphertext",
    "testFailedReplacementAndStaleWriterNeverPublishOrOverwrite",
    "testInvalidEntriesAndUnsupportedMarkerDoNotModifyStore",
    "testRealKeychainDeviceOnlyItemsAndReopen",
)
PRIVACY_METHODS = (
    "testLockedLaunchDoesNotOpenDiskOrCreateSecrets",
    "testEarlyLockClearsEntriesAndRejectsEveryMutationAndShare",
    "testActualAvailabilityRecheckedBeforeAccessAndAfterFailedUnlock",
    "testLockDuringCommittedWriteDoesNotPublishAndUnlockReloadsExactBytes",
    "testUnlockCorruptCiphertextFailsClosedWithoutReset",
    "testLockCleansRegisteredExportsAndStaleCompletionCannotAffectNewShare",
    "testProtectedDataNotificationsSynchronousAndSweepOnUnlockOnly",
    "testWindowCoverOpaqueModalIdempotentAndIndependent",
    "testPerScenePrivacyDecisionNeverUncoversInactiveOrLockedScene",
)
JOURNAL_METHODS = (
    "testCommittedMarkerRejectsAuthenticatedFileReplay",
    "testOldReadyMarkerBindsOnlyAuthenticatedBytesWithoutRewrite",
    "testInterruptedSaveBeforeReplacementRecoversExactPriorBytes",
    "testInterruptedSaveAfterReplacementRecoversExactNewBytes",
    "testWriterThrowsAfterReplacementButExactCommitIsRecognized",
    "testUncertainSaveRevokesSessionAndOldCallbacksCannotRetry",
    "testDefiniteReplacementFailureRetainsPublishedSnapshotAndSession",
    "testExportReauthenticatesAndIntegrityFailureRevokesPendingShares",
)
SECURITY_REVIEW_METHODS = (
    "testConfirmedUnlockWithoutObservedLockRevokesSessionAndExports",
    "testFailedExportCleanupRetriesWithoutDeletingLiveShare",
    "testFailedAbandonedSweepWaitsForLiveSharesAndRetries",
    "testHealthyRetryCannotRefreshUnderExistingSheet",
    "testMigrationPostReplacementFailureReportsUncertainty",
)
TIMELINE_METHODS = (
    "testTimelineUsesCorrectedDayAndStableNewestFirstOrder",
    "testTimelineRegroupsAtLocalMidnightAndZoneChange",
    "testTimelineSpringAndFallDSTDaysUseCalendarBoundaries",
    "testDayHeaderUpdatesAtMidnightWithoutChangingStoredDate",
)
EXPORT_SELECTION_METHODS = (
    "testExportSelectionLabelsDistinguishDaysAndRepeatedLocalTimes",
    "testExportSelectionStartsEmptyAndDoesNotAutoSelectNewRecords",
    "testExportSelectAllIsExplicitAndDeselectsOnlyCurrentIDs",
    "testDeliberateSelectionExportsOnlyLiveChosenRecord",
)
PRIOR_JOURNAL = BASELINE + ["TimeTraceTests/LogTests/" + method for method in STORAGE_METHODS + PRIVACY_METHODS + JOURNAL_METHODS]
PRIOR_INTEGRATED = (PRIOR_JOURNAL
           + ["TimeTraceTests/LogTests/" + method for method in SECURITY_REVIEW_METHODS + TIMELINE_METHODS]
           + ["TimeTraceTests/ExportTests/" + method for method in EXPORT_SELECTION_METHODS])


INTEGRITY_METHODS = (
    "testAmbiguousLegacyTimestampPreservesOriginalAndSecrets",
    "testHandoffRejectsChangedOrMissingExportWithoutRevokingValidSiblings",
    "testHandoffRejectsDeletedRecordAndAllowsNewExport",
    "testHandoffReauthenticatesAndRevokesSessionOnStoreFailure",
    "testHandoffRejectsSymlinkAndPreservesTarget",
    "testHandoffRechecksLockAfterValidation",
    "testMultiChunkExportIntegrityRejectsAppendedBytes",
)
CURRENT = PRIOR_INTEGRATED + ["TimeTraceTests/LogTests/" + method for method in INTEGRITY_METHODS]
CURRENT += [
    "TimeTraceTests/LogTests/testNativeReopenTimelineAndWriteMetrics",
]
CURRENT += [
    "TimeTraceTests/LogTests/testCanonicalEquivalentBytesStillRejectStaleWriter",
    "TimeTraceTests/LogTests/testRepeatedDayGroupingMatchesIndividualCalendarResults",
]
CURRENT += [
    "TimeTraceTests/LogTests/testEscapedKeysAndQuotedMessageRetainExactValues",
    "TimeTraceTests/LogTests/testGraphemeAndExactUTF8Boundaries",
    "TimeTraceTests/LogTests/testSeededRoundTripsPreserveCorrectedInstantsTiesAndIDs",
    "TimeTraceTests/LogTests/testEnvelopeEveryTruncationAndSingleByteMutationRejected",
    "TimeTraceTests/LogTests/testMalformedJournalFramesFailClosed",
    "TimeTraceTests/LogTests/testBothMigrationsRecoverEveryInjectedBoundaryWithoutRecordChanges",
    "TimeTraceTests/LogTests/testSupersededExportRetiresAfterEditAndRetainsIndependentIdentity",
    "TimeTraceTests/LogTests/testReadDescriptorDetectsEqualLengthPathReplacement",
    "TimeTraceTests/LogTests/testProtectedDataChurnRejectsAllPreviousSessions",
    "TimeTraceTests/ExportTests/testSelectedUnicodeDuplicatesAllFormatsAndPagedRendering",
]
CURRENT += [
    "TimeTraceTests/LogTests/testAmbiguousKeysNeverRewriteSourceOrInitializeSecrets",
    "TimeTraceTests/LogTests/testLinkedStoreDirectoryCannotRedirectMigration",
    "TimeTraceTests/LogTests/testHandoffRejectsLinkedCopyEvenWithIdenticalBytes",
    "TimeTraceTests/LogTests/testOutOfRangeFiniteInstantsFailBeforeMigration",
]
CURRENT += [
    "TimeTraceTests/LogTests/testStoreRejectsExternallyRecommittedIdenticalHistory",
    "TimeTraceTests/LogTests/testStoreReauthenticatesSameFileAfterKeyChange",
    "TimeTraceTests/LogTests/testWireEquivalenceAcrossReorderedUnicodeEditsAndDeletes",
    "TimeTraceTests/LogTests/testUnorderedAuthenticatedHistoryCanBeEditedAndReopened",
]
CURRENT += [
    "TimeTraceTests/LogTests/testKeyChangeDuringReplacementCannotPublishAnUnreadableCommit",
    "TimeTraceTests/LogTests/testMigrationDetectsDifferentAuthenticatedReplacementBytes",
    "TimeTraceTests/LogTests/testWriteReadbackChecksLateBytesAcrossMultipleChunks",
    "TimeTraceTests/LogTests/testExportUsesProlepticUTCDatesAndFourDigitBoundaryYears",
]

CURRENT += [
    "TimeTraceTests/LogTests/testMidnightRollbackKeepsDistinctRunsInEventOrder",
    "TimeTraceTests/LogTests/testWorkerRejectsSupersededEditAndDeleteWithinSession",
    "TimeTraceTests/LogTests/testWorkerLockDuringJournalCancelsBeforeReplacement",
    "TimeTraceTests/LogTests/testWorkerReloadProtectsNewSessionFromLateCompletion",
]
CURRENT += [
    "TimeTraceTests/LogTests/testBoundedCodecPreservesWireBytesAndRejectsCrossBatchSplices",
    "TimeTraceTests/LogTests/testLargeLegacyPendingMarkerReusesOriginalCanonicalPayload",
    "TimeTraceTests/LogTests/testWorkerExportPreservesJSONAcrossBatchAndRejectsRevisionDrift",
    "TimeTraceTests/LogTests/testWorkerExportCannotPublishAcrossLockOrCancellation",
    "TimeTraceTests/LogTests/testWorkerPublicationFailureLatchesMissedProtectedDataLoss",
    "TimeTraceTests/LogTests/testWorkerCancellationCannotDiscardKnownIntegrityFailure",
]


def current_tree():
    return tree(*(case(method, suite=suite)
                  for _, suite, method in (line.split("/") for line in CURRENT)))


def current_summary():
    return dict(summary(), totalTestCount=len(CURRENT), passedTests=len(CURRENT))


class WorkflowScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.output = self.base / "result"
        stubs = {
            "uname": 'printf "Darwin\\n"',
            "sw_vers": 'printf "Synthetic macOS fixture\\n"',
            "xcode-select": 'printf "/mock/Xcode.app/Contents/Developer\\n"',
            "xcodebuild": r'''
if [[ "${1:-}" == "-version" ]]; then
    printf 'Xcode 26.2\nBuild version MOCK\n'
elif [[ " $* " == *" -list "* ]]; then
    printf '{"project":{"schemes":["TimeTrace"],"targets":["TimeTrace","TimeTraceTests"]}}\n'
elif [[ " $* " == *" -showdestinations "* ]]; then
    printf '{ platform:iOS, id:SYNTHETIC-DEVICE, name:Private Phone }\n' >&2
    printf 'Available destinations for the "TimeTrace" scheme:\n'
    printf '{ platform:iOS, id:SYNTHETIC-DEVICE, name:Private Phone }\n'
    printf '{ platform:iOS Simulator, id:AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA, OS:26.2, name:iPhone 17 }\n'
else
    [[ "$*" == *"platform=iOS Simulator,id=AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"* ]] || exit 91
    while (( $# )); do
        if [[ "$1" == "-resultBundlePath" ]]; then
            mkdir "$2"
            break
        fi
        shift
    done
    printf 'Private Phone SYNTHETIC-DEVICE\n' >&2
    printf 'Synthetic native output; NOT an actual build\n'
    exit "${MOCK_BUILD_STATUS:-0}"
fi
''',
            "xcrun": r'''
if [[ "${1:-}" == "--version" ]]; then
    printf 'Mock xcrun\n'
elif [[ " $* " == *" summary "* ]]; then
    cat "$MOCK_SUMMARY"
    exit "${MOCK_SUMMARY_STATUS:-0}"
elif [[ " $* " == *" tests "* ]]; then
    [[ "${MOCK_NO_TREE:-0}" == 0 ]] || exit 1
    cat "$MOCK_TREE"
    exit "${MOCK_TREE_STATUS:-0}"
else
    exit 92
fi
''',
        }
        for name, body in stubs.items():
            f = self.bin / name
            f.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n", encoding="utf-8")
            f.chmod(0o755)
        self.tree = self.base / "tree.json"
        self.tree.write_text(json.dumps(current_tree()))
        self.summary = self.base / "summary.json"
        self.summary.write_text(json.dumps(current_summary()))
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("TIMETRACE_", "MOCK_"))}
        self.env.update({
            "PATH": str(self.bin) + os.pathsep + self.env["PATH"],
            "TIMETRACE_OUTPUT_DIR": str(self.output),
            "MOCK_TREE": str(self.tree),
            "MOCK_SUMMARY": str(self.summary),
        })

    def execute(self, **extra):
        env = {**self.env, **extra}
        return subprocess.run(["bash", str(ROOT / "scripts/validate-ios.sh")],
                              env=env, capture_output=True, text=True, timeout=15)

    def test_synthetic_success_with_complete_test_tree(self):
        result = self.execute()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Synthetic native output", (self.output / "private/xcodebuild-test.log").read_text())
        self.assertTrue((self.output / "private/test-tree.json").is_file())
        report = json.loads((self.output / "evidence/validation.json").read_text())
        self.assertEqual(report["passed"], len(CURRENT))
        self.assertEqual(report["tests"], sorted(CURRENT))

    def test_xcodebuild_failure_is_not_masked_by_tee(self):
        result = self.execute(MOCK_BUILD_STATUS="65")
        self.assertEqual(result.returncode, 65, result.stdout + result.stderr)
        self.assertIn("FAIL: native build/test command failed", result.stdout)

    def test_baseline_only_does_not_qualify_new_storage_tests(self):
        self.tree.write_text(json.dumps(baseline_tree()))
        self.summary.write_text(json.dumps(summary()))
        self.assert_blocked()

    def test_storage_only_does_not_qualify_privacy_tests(self):
        storage = BASELINE + ["TimeTraceTests/LogTests/" + method for method in STORAGE_METHODS]
        self.tree.write_text(json.dumps(tree(*(case(method, suite=suite)
            for _, suite, method in (line.split("/") for line in storage)))))
        self.summary.write_text(json.dumps(dict(summary(), totalTestCount=len(storage),
                                                passedTests=len(storage))))
        self.assert_blocked()

    def test_prior_privacy_candidate_does_not_qualify_journal_tests(self):
        previous = BASELINE + ["TimeTraceTests/LogTests/" + method for method in STORAGE_METHODS + PRIVACY_METHODS]
        self.tree.write_text(json.dumps(tree(*(case(method, suite=suite)
            for _, suite, method in (line.split("/") for line in previous)))))
        self.summary.write_text(json.dumps(dict(summary(), totalTestCount=len(previous),
                                                passedTests=len(previous))))
        self.assert_blocked()

    def test_prior_journal_candidate_does_not_qualify_integrated_candidate(self):
        self.tree.write_text(json.dumps(tree(*(case(method, suite=suite)
            for _, suite, method in (line.split("/") for line in PRIOR_JOURNAL)))))
        self.summary.write_text(json.dumps(dict(summary(), totalTestCount=len(PRIOR_JOURNAL),
                                                passedTests=len(PRIOR_JOURNAL))))
        self.assert_blocked()

    def test_prior_integrated_candidate_cannot_qualify_handoff_changes(self):
        self.assertEqual(len(PRIOR_INTEGRATED), 63)
        old = tree(*(case(method, suite=suite)
                     for _, suite, method in (name.split("/") for name in PRIOR_INTEGRATED)))
        self.tree.write_text(json.dumps(old))
        self.summary.write_text(json.dumps(dict(summary(), totalTestCount=63, passedTests=63)))
        self.assert_blocked()

    def test_missing_xcresult_tree_blocks_success(self):
        result = self.execute(MOCK_NO_TREE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL: no XCTest result evidence", result.stdout)

    def test_existing_output_directory_is_not_overwritten(self):
        self.output.mkdir()
        sentinel = self.output / "keep.txt"
        sentinel.write_text("retain", encoding="utf-8")
        result = self.execute()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sentinel.read_text(), "retain")

    def assert_blocked(self, **env):
        run = self.execute(**env)
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse((self.output / "evidence/validation.json").exists())

    def test_summary_extraction_failure_even_with_valid_output(self):
        self.assert_blocked(MOCK_SUMMARY_STATUS="70")

    def test_tree_extraction_failure_even_with_valid_output(self):
        self.assert_blocked(MOCK_TREE_STATUS="70")

    def test_empty_summary(self):
        self.summary.write_text("")
        self.assert_blocked()

    def test_malformed_tree(self):
        self.tree.write_text('{"testNodes":')
        self.assert_blocked()

    def test_missing_summary_fields(self):
        self.summary.write_text("{}")
        self.assert_blocked()

    def test_inconsistent_counts(self):
        self.summary.write_text(json.dumps(dict(current_summary(), passedTests=len(CURRENT) - 1)))
        self.assert_blocked()

    def test_physical_device_and_simulator_information_stays_private(self):
        raw = {"name": "Private Phone", "id": "SYNTHETIC-DEVICE"}
        self.summary.write_text(json.dumps(dict(current_summary(), devices=[raw])))
        self.tree.write_text(json.dumps(dict(current_tree(), devices=[raw])))
        result = self.execute()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        private = self.output / "private"
        self.assertIn(raw["id"], (private / "destinations.txt").read_text())
        self.assertIn(raw["name"], (private / "xcodebuild-test.log").read_text())
        shared = self.output / "evidence"
        self.assertEqual(list(shared.iterdir()), [shared / "validation.json"])
        visible = result.stdout + result.stderr + (shared / "validation.json").read_text()
        for marker in (*raw.values(), "AAAAAAAA-AAAA", "iPhone 17", str(self.base)):
            self.assertNotIn(marker, visible)

    def test_failed_build_keeps_diagnostics_private(self):
        result = self.execute(MOCK_BUILD_STATUS="65", MOCK_SUMMARY_STATUS="70")
        self.assertEqual(result.returncode, 65)
        self.assertNotIn("SYNTHETIC-DEVICE", result.stdout + result.stderr)
        self.assertNotIn("Private Phone", result.stdout + result.stderr)
        self.assertFalse((self.output / "evidence/validation.json").exists())


if __name__ == "__main__":
    unittest.main()
