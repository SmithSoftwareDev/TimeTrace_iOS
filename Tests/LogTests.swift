// SPDX-License-Identifier: AGPL-3.0-only
import XCTest
@testable import TimeTrace

final class LogTests: XCTestCase {
    private func temporaryDisk() -> LogDisk {
        LogDisk(directory: FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true),
            excludeFromBackup: false)
    }

    func testTimestampFormattingAndDST() throws {
        let iso = ISO8601DateFormatter()
        let before = try XCTUnwrap(iso.date(from: "2024-03-10T07:59:00Z"))
        let after = try XCTUnwrap(iso.date(from: "2024-03-10T08:01:00Z"))
        let locale = Locale(identifier: "en_US")
        let chicago = try XCTUnwrap(TimeZone(identifier: "America/Chicago"))
        let utc = try XCTUnwrap(TimeZone(secondsFromGMT: 0))
        XCTAssertTrue(Timestamp.display(before, locale: locale, timeZone: chicago).contains("1:59"))
        XCTAssertTrue(Timestamp.display(after, locale: locale, timeZone: chicago).contains("3:01"))
        XCTAssertTrue(Timestamp.display(before, locale: locale, timeZone: utc).contains("7:59"))
        XCTAssertEqual(Timestamp.export(before), "2024-03-10T07:59:00.000Z")
    }

    func testFallBackHoursRemainDistinct() throws {
        let iso = ISO8601DateFormatter()
        let first = try XCTUnwrap(iso.date(from: "2024-11-03T06:30:00Z"))
        let second = try XCTUnwrap(iso.date(from: "2024-11-03T07:30:00Z"))
        let chicago = try XCTUnwrap(TimeZone(identifier: "America/Chicago"))
        let locale = Locale(identifier: "en_US")
        XCTAssertEqual(Timestamp.display(first, locale: locale, timeZone: chicago),
                       Timestamp.display(second, locale: locale, timeZone: chicago))
        XCTAssertNotEqual(Timestamp.export(first), Timestamp.export(second))
        XCTAssertEqual(second.timeIntervalSince(first), 3600)
    }

    func testMessageRules() throws {
        XCTAssertEqual(try MessageRules.validate("  12ft\n"), "12ft")
        XCTAssertEqual(try MessageRules.validate("first\nsecond"), "first second")
        XCTAssertEqual(try MessageRules.validate("👨‍👩‍👧‍👦"), "👨‍👩‍👧‍👦")
        XCTAssertThrowsError(try MessageRules.validate("   "))
        XCTAssertThrowsError(try MessageRules.validate(String(repeating: "a", count: 281)))
        XCTAssertFalse(MessageRules.isValid(""))
        XCTAssertTrue(MessageRules.isValid(" 12ft "))
    }

    func testDiskRoundTripPreservesExactInstantAndOrder() throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        XCTAssertEqual(try disk.load(), [])
        let a = LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 1234567.123456), message: "12ft")
        let b = LogEntry(createdAt: a.createdAt.addingTimeInterval(180), message: "Next")
        try disk.save([b, a])
        XCTAssertEqual(try disk.load(), [a, b])
    }

    func testSameTimeEntriesUseStableTieBreak() throws {
        let a = LogEntry(id: try XCTUnwrap(UUID(uuidString: "00000000-0000-0000-0000-000000000001")),
                         createdAt: Date(timeIntervalSince1970: 100), message: "a")
        let b = LogEntry(id: try XCTUnwrap(UUID(uuidString: "00000000-0000-0000-0000-000000000002")),
                         createdAt: a.createdAt, message: "b")
        XCTAssertEqual(LogEntry.chronological([b, a]), [a, b])
    }

    @MainActor
    func testAddEditDeleteAndRelaunch() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let first = LogStore { disk }
        let instant = Date(timeIntervalSince1970: 1_700_000_000.123)
        try first.add("12ft", at: instant)
        let original = try XCTUnwrap(first.entries.first)
        try first.edit(original.id, message: "13ft")
        let relaunched = LogStore { disk }
        let edited = try XCTUnwrap(relaunched.entries.first)
        XCTAssertEqual(edited.id, original.id)
        XCTAssertEqual(edited.createdAt, instant)
        XCTAssertEqual(edited.message, "13ft")
        try relaunched.delete(edited.id)
        XCTAssertTrue(LogStore { disk }.entries.isEmpty)
    }

    @MainActor
    func testCorruptStoreNeverOverwritten() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let invalid = Data("corrupted".utf8)
        try invalid.write(to: disk.file)
        let store = LogStore { disk }
        XCTAssertTrue(store.loadFailed)
        XCTAssertThrowsError(try store.add("Must not replace old file"))
        XCTAssertEqual(try Data(contentsOf: disk.file), invalid)
    }

    @MainActor
    func testFailedWriteDoesNotPublishChanges() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore { disk }
        try store.add("Original")
        let original = store.entries
        try FileManager.default.removeItem(at: disk.file)
        // A nonempty directory at the file path cannot be atomically replaced by a file.
        try FileManager.default.createDirectory(at: disk.file, withIntermediateDirectories: true)
        try Data([1]).write(to: disk.file.appendingPathComponent("keep"))
        XCTAssertThrowsError(try store.add("Unsaved"))
        XCTAssertEqual(store.entries, original)
    }

    @MainActor
    func testRetryAfterReadFailure() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        try Data([0]).write(to: disk.file)
        let store = LogStore { disk }
        XCTAssertTrue(store.loadFailed)
        let entry = LogEntry(message: "Recovered")
        try disk.save([entry])
        store.reload()
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.entries, [entry])
    }
    @MainActor
    func testTimestampCorrectionReordersAndSurvivesRelaunch() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore { disk }
        let earlier = Date(timeIntervalSince1970: 100)
        let later = Date(timeIntervalSince1970: 200)
        try store.add("Early", at: earlier)
        try store.add("Late", at: later)
        let original = try XCTUnwrap(store.entries.last)
        XCTAssertEqual(original.timestamp, original.createdAt)

        let corrected = earlier.addingTimeInterval(-20)
        try store.edit(original.id, message: "Corrected", timestamp: corrected)
        let reopened = LogStore { disk }
        let entry = try XCTUnwrap(reopened.entries.first)
        XCTAssertEqual(entry.id, original.id)
        XCTAssertEqual(entry.createdAt, later)
        XCTAssertEqual(entry.timestamp, corrected)
        XCTAssertEqual(entry.message, "Corrected")

        // Message-only editing preserves a previous correction.
        try reopened.edit(entry.id, message: "Renamed")
        XCTAssertEqual(reopened.entries.first?.timestamp, corrected)
        // Resetting uses the exact original creation instant.
        try reopened.edit(entry.id, message: "Renamed", timestamp: entry.createdAt)
        XCTAssertEqual(reopened.entries.last?.id, original.id)
        XCTAssertEqual(reopened.entries.last?.timestamp, later)
        XCTAssertEqual(try disk.load(), reopened.entries)
    }

    @MainActor
    func testVersionOneMigrationPreservesRecordsAndWritesVersionTwoOnEdit() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let oldID = UUID()
        let initialTime = Date(timeIntervalSinceReferenceDate: 12345.678)
        let fixture: [String: Any] = [
            "version": 1,
            "entries": [["id": oldID.uuidString, "message": "Legacy",
                         "createdAt": initialTime.timeIntervalSinceReferenceDate]]
        ]
        let bytes = try JSONSerialization.data(withJSONObject: fixture)
        try bytes.write(to: disk.file)

        let store = LogStore { disk }
        XCTAssertFalse(store.loadFailed)
        let migrated = try XCTUnwrap(store.entries.first)
        XCTAssertEqual(migrated.id, oldID)
        XCTAssertEqual(migrated.message, "Legacy")
        XCTAssertEqual(migrated.createdAt, initialTime)
        XCTAssertEqual(migrated.timestamp, initialTime)
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes) // No rewrite on read.

        let corrected = initialTime.addingTimeInterval(-3600)
        try store.edit(oldID, message: "Legacy", timestamp: corrected)
        let raw = try JSONSerialization.jsonObject(with: Data(contentsOf: disk.file))
        let upgraded = try XCTUnwrap(raw as? [String: Any])
        XCTAssertEqual(upgraded["version"] as? Int, 2)
        let recovered = try XCTUnwrap(disk.load().first)
        XCTAssertEqual(recovered.id, oldID)
        XCTAssertEqual(recovered.createdAt, initialTime)
        XCTAssertEqual(recovered.timestamp, corrected)
    }

    @MainActor
    func testIncompleteVersionTwoFileIsNotTreatedAsLegacy() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let broken: [String: Any] = [
            "version": 2,
            "entries": [["id": UUID().uuidString, "message": "Missing timestamp", "createdAt": 10]]
        ]
        let bytes = try JSONSerialization.data(withJSONObject: broken)
        try bytes.write(to: disk.file)
        let store = LogStore { disk }
        XCTAssertTrue(store.loadFailed)
        XCTAssertThrowsError(try store.add("Do not overwrite"))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    @MainActor
    func testFailedTimestampWriteDoesNotPublishCorrection() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore { disk }
        try store.add("Original", at: Date(timeIntervalSince1970: 100))
        let original = try XCTUnwrap(store.entries.first)
        try FileManager.default.removeItem(at: disk.file)
        try FileManager.default.createDirectory(at: disk.file, withIntermediateDirectories: true)
        try Data([1]).write(to: disk.file.appendingPathComponent("keep"))
        XCTAssertThrowsError(try store.edit(original.id, message: "Unsaved",
                                           timestamp: Date(timeIntervalSince1970: 90)))
        XCTAssertEqual(store.entries, [original])
    }

}
