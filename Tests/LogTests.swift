// SPDX-License-Identifier: AGPL-3.0-only
import XCTest
import CryptoKit
import Security
import UIKit
@testable import TimeTrace

final class LogTests: XCTestCase {
    private func temporaryDisk(secrets: LogSecrets = MemoryLogSecrets()) -> LogDisk {
        LogDisk(directory: FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true),
            excludeFromBackup: false, secrets: secrets)
    }

    private func assertCommitted(_ disk: LogDisk, file: StaticString = #filePath, line: UInt = #line) throws {
        let bytes = try Data(contentsOf: disk.file)
        XCTAssertEqual(try disk.secrets.read(.marker), LogInitialization.committed(SecureLogCodec.digest(bytes)).bytes,
                       file: file, line: line)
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

    func testTimelineUsesCorrectedDayAndStableNewestFirstOrder() throws {
        let iso = ISO8601DateFormatter()
        let utc = try XCTUnwrap(TimeZone(secondsFromGMT: 0))
        let old = try XCTUnwrap(iso.date(from: "2026-12-18T23:59:00Z"))
        let new = try XCTUnwrap(iso.date(from: "2026-12-19T00:01:00Z"))
        let a = LogEntry(id: try XCTUnwrap(UUID(uuidString: "00000000-0000-0000-0000-000000000001")),
                         createdAt: new, timestamp: old, message: "Corrected")
        let b = LogEntry(id: try XCTUnwrap(UUID(uuidString: "00000000-0000-0000-0000-000000000002")),
                         createdAt: old, timestamp: old, message: "Tie")
        let c = LogEntry(createdAt: new, message: "Newest")
        let days = TimelineDay.newestFirst([a, c, b], calendar: Calendar(identifier: .gregorian), timeZone: utc)
        XCTAssertEqual(days.map(\.entries), [[c], [b, a]])
        XCTAssertEqual(days.map(\.day), [
            try XCTUnwrap(iso.date(from: "2026-12-19T00:00:00Z")),
            try XCTUnwrap(iso.date(from: "2026-12-18T00:00:00Z"))
        ])
        XCTAssertEqual(a.createdAt, new)
        XCTAssertEqual(a.timestamp, old)
    }

    func testTimelineRegroupsAtLocalMidnightAndZoneChange() throws {
        let iso = ISO8601DateFormatter()
        let chicago = try XCTUnwrap(TimeZone(identifier: "America/Chicago"))
        let utc = try XCTUnwrap(TimeZone(secondsFromGMT: 0))
        let a = LogEntry(createdAt: try XCTUnwrap(iso.date(from: "2024-03-10T05:59:00Z")), message: "Before")
        let b = LogEntry(createdAt: try XCTUnwrap(iso.date(from: "2024-03-10T06:01:00Z")), message: "After")
        let calendar = Calendar(identifier: .gregorian)
        XCTAssertEqual(TimelineDay.newestFirst([a, b], calendar: calendar, timeZone: chicago).map(\.entries), [[b], [a]])
        XCTAssertEqual(TimelineDay.newestFirst([a, b], calendar: calendar, timeZone: utc).map(\.entries), [[b, a]])
        XCTAssertEqual(Timestamp.export(a.timestamp), "2024-03-10T05:59:00.000Z")
        XCTAssertEqual(Timestamp.export(b.timestamp), "2024-03-10T06:01:00.000Z")
    }

    func testTimelineSpringAndFallDSTDaysUseCalendarBoundaries() throws {
        let iso = ISO8601DateFormatter()
        let chicago = try XCTUnwrap(TimeZone(identifier: "America/Chicago"))
        let locale = Locale(identifier: "en_US")
        let calendar = Calendar(identifier: .gregorian)
        func entry(_ time: String) throws -> LogEntry {
            LogEntry(createdAt: try XCTUnwrap(iso.date(from: time)), message: "Synthetic")
        }
        let springA = try entry("2024-03-10T07:59:00Z")
        let springB = try entry("2024-03-10T08:01:00Z")
        let springNext = try entry("2024-03-11T05:01:00Z")
        let spring = TimelineDay.newestFirst([springA, springB, springNext], calendar: calendar, timeZone: chicago)
        XCTAssertEqual(spring.map(\.entries), [[springNext], [springB, springA]])
        XCTAssertEqual(spring[0].day.timeIntervalSince(spring[1].day), 23 * 3600)
        let fallA = try entry("2024-11-03T06:30:00Z")
        let fallB = try entry("2024-11-03T07:30:00Z")
        let fallNext = try entry("2024-11-04T06:01:00Z")
        let fall = TimelineDay.newestFirst([fallB, fallNext, fallA], calendar: calendar, timeZone: chicago)
        XCTAssertEqual(fall.map(\.entries), [[fallNext], [fallB, fallA]])
        XCTAssertEqual(fall[0].day.timeIntervalSince(fall[1].day), 25 * 3600)
        XCTAssertEqual(Timestamp.clock(fallA.timestamp, locale: locale, calendar: calendar, timeZone: chicago),
                       Timestamp.clock(fallB.timestamp, locale: locale, calendar: calendar, timeZone: chicago))
        XCTAssertNotEqual(Timestamp.spoken(fallA.timestamp, locale: locale, calendar: calendar, timeZone: chicago),
                          Timestamp.spoken(fallB.timestamp, locale: locale, calendar: calendar, timeZone: chicago))
    }

    func testDayHeaderUpdatesAtMidnightWithoutChangingStoredDate() throws {
        let iso = ISO8601DateFormatter()
        let utc = try XCTUnwrap(TimeZone(secondsFromGMT: 0))
        let calendar = Calendar(identifier: .gregorian)
        let locale = Locale(identifier: "en_US")
        let before = try XCTUnwrap(iso.date(from: "2026-12-19T23:59:00Z"))
        let after = try XCTUnwrap(iso.date(from: "2026-12-20T00:01:00Z"))
        let later = try XCTUnwrap(iso.date(from: "2026-12-21T00:01:00Z"))
        XCTAssertEqual(Timestamp.dayTitle(before, now: before, locale: locale, calendar: calendar, timeZone: utc), "Today")
        XCTAssertEqual(Timestamp.dayTitle(before, now: after, locale: locale, calendar: calendar, timeZone: utc), "Yesterday")
        XCTAssertEqual(Timestamp.dayTitle(before, now: later, locale: locale, calendar: calendar, timeZone: utc),
                       Timestamp.day(before, locale: locale, calendar: calendar, timeZone: utc))
        XCTAssertEqual(Timestamp.export(before), "2026-12-19T23:59:00.000Z")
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
        try disk.save([b, a], replacing: [])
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
        try first.add("12ft", at: instant, session: first.sessionID)
        let original = try XCTUnwrap(first.entries.first)
        try first.edit(original.id, message: "13ft", session: first.sessionID)
        let relaunched = LogStore { disk }
        let edited = try XCTUnwrap(relaunched.entries.first)
        XCTAssertEqual(edited.id, original.id)
        XCTAssertEqual(edited.createdAt, instant)
        XCTAssertEqual(edited.message, "13ft")
        try relaunched.delete(edited.id, session: relaunched.sessionID)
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
        XCTAssertThrowsError(try store.add("Must not replace old file", session: store.sessionID))
        XCTAssertEqual(try Data(contentsOf: disk.file), invalid)
    }

    @MainActor
    func testFailedWriteDoesNotPublishChanges() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore { disk }
        try store.add("Original", session: store.sessionID)
        let original = store.entries
        try FileManager.default.removeItem(at: disk.file)
        // A nonempty directory at the file path cannot be atomically replaced by a file.
        try FileManager.default.createDirectory(at: disk.file, withIntermediateDirectories: true)
        try Data([1]).write(to: disk.file.appendingPathComponent("keep"))
        XCTAssertThrowsError(try store.add("Unsaved", session: store.sessionID))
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
        // Restore a known-good legacy fixture externally; the app must never
        // overwrite the corrupt file as a recovery mechanism.
        try LegacyLogCodec.encode([entry]).write(to: disk.file)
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
        try store.add("Early", at: earlier, session: store.sessionID)
        try store.add("Late", at: later, session: store.sessionID)
        let original = try XCTUnwrap(store.entries.last)
        XCTAssertEqual(original.timestamp, original.createdAt)

        let corrected = earlier.addingTimeInterval(-20)
        try store.edit(original.id, message: "Corrected", timestamp: corrected, session: store.sessionID)
        let reopened = LogStore { disk }
        let entry = try XCTUnwrap(reopened.entries.first)
        XCTAssertEqual(entry.id, original.id)
        XCTAssertEqual(entry.createdAt, later)
        XCTAssertEqual(entry.timestamp, corrected)
        XCTAssertEqual(entry.message, "Corrected")

        // Message-only editing preserves a previous correction.
        try reopened.edit(entry.id, message: "Renamed", session: reopened.sessionID)
        XCTAssertEqual(reopened.entries.first?.timestamp, corrected)
        // Resetting uses the exact original creation instant.
        try reopened.edit(entry.id, message: "Renamed", timestamp: entry.createdAt, session: reopened.sessionID)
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

        let legacy = try XCTUnwrap(LegacyLogCodec.decode(Data(contentsOf: disk.file)).first)
        XCTAssertEqual(legacy.id, oldID)
        XCTAssertEqual(legacy.createdAt, initialTime)
        XCTAssertEqual(legacy.timestamp, initialTime)
        XCTAssertEqual(legacy.message, "Legacy")
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes) // Codec read is non-destructive.

        let store = LogStore { disk }
        XCTAssertFalse(store.loadFailed)
        let migrated = try XCTUnwrap(store.entries.first)
        XCTAssertEqual(migrated.id, oldID)
        XCTAssertEqual(migrated.message, "Legacy")
        XCTAssertEqual(migrated.createdAt, initialTime)
        XCTAssertEqual(migrated.timestamp, initialTime)
        let encrypted = try Data(contentsOf: disk.file)
        XCTAssertTrue(encrypted.starts(with: SecureLogCodec.header))
        XCTAssertNotEqual(encrypted, bytes)
        let key = try XCTUnwrap(disk.secrets.read(.key))
        XCTAssertEqual(try LegacyLogCodec.decode(SecureLogCodec.open(encrypted, key: key),
                                                allowV1: false), [migrated])

        let corrected = initialTime.addingTimeInterval(-3600)
        try store.edit(oldID, message: "Legacy", timestamp: corrected, session: store.sessionID)
        let ciphertext = try Data(contentsOf: disk.file)
        XCTAssertTrue(ciphertext.starts(with: SecureLogCodec.header))
        let raw = try JSONSerialization.jsonObject(with: SecureLogCodec.open(ciphertext, key: key))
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
        XCTAssertThrowsError(try store.add("Do not overwrite", session: store.sessionID))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    @MainActor
    func testFailedTimestampWriteDoesNotPublishCorrection() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore { disk }
        try store.add("Original", at: Date(timeIntervalSince1970: 100), session: store.sessionID)
        let original = try XCTUnwrap(store.entries.first)
        try FileManager.default.removeItem(at: disk.file)
        try FileManager.default.createDirectory(at: disk.file, withIntermediateDirectories: true)
        try Data([1]).write(to: disk.file.appendingPathComponent("keep"))
        XCTAssertThrowsError(try store.edit(original.id, message: "Unsaved",
                                           timestamp: Date(timeIntervalSince1970: 90), session: store.sessionID))
        XCTAssertEqual(store.entries, [original])
    }

    func testEncryptedRoundTripNonceUnicodeAndEmptyDeletion() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        XCTAssertEqual(try disk.load(), [])
        let initial = try Data(contentsOf: disk.file)
        XCTAssertTrue(initial.starts(with: SecureLogCodec.header))
        let entry = LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 123.456789),
                             timestamp: Date(timeIntervalSinceReferenceDate: -321.987654),
                             message: "Synthetic 🧪 café 日本語")
        try disk.save([entry], replacing: [])
        let first = try Data(contentsOf: disk.file)
        try disk.save([entry], replacing: [entry])
        let second = try Data(contentsOf: disk.file)
        let offset = SecureLogCodec.header.count
        XCTAssertNotEqual(first.subdata(in: offset..<offset + 12),
                          second.subdata(in: offset..<offset + 12))
        XCTAssertEqual(try disk.load(), [entry])
        let key = try XCTUnwrap(secrets.read(.key))
        XCTAssertEqual(key.count, 32)
        for needle in [Data(entry.message.utf8), Data(entry.id.uuidString.utf8), key] {
            XCTAssertNil(second.range(of: needle))
        }
        try disk.save([], replacing: [entry])
        let empty = try Data(contentsOf: disk.file)
        XCTAssertTrue(empty.starts(with: SecureLogCodec.header))
        XCTAssertNotEqual(initial, empty)
        XCTAssertEqual(try disk.load(), [])
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: disk.directory.path),
                       ["entries.json"])
        try assertCommitted(disk)
    }

    func testAuthenticatedHeaderNonceCiphertextTagAndTruncationReject() throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let entry = LogEntry(message: "Synthetic")
        _ = try disk.load()
        try disk.save([entry], replacing: [])
        let bytes = try Data(contentsOf: disk.file)
        let header = SecureLogCodec.header.count
        let offsets = [0, header - 1, header, header + 12, bytes.count - 1]
        var invalid = offsets.map { offset -> Data in
            var changed = bytes
            changed[offset] ^= 1
            return changed
        }
        invalid.append(Data(bytes.dropLast()))
        invalid.append(bytes + Data([0]))
        invalid.append(Data(bytes.prefix(header)))
        let key = try XCTUnwrap(disk.secrets.read(.key))
        for candidate in invalid {
            // Even with no committed-fingerprint gate, GCM/header validation
            // must independently reject every corrupted/truncated envelope.
            XCTAssertThrowsError(try SecureLogCodec.open(candidate, key: key))
            try candidate.write(to: disk.file)
            XCTAssertThrowsError(try disk.load())
            XCTAssertThrowsError(try disk.save([], replacing: [entry]))
            XCTAssertEqual(try Data(contentsOf: disk.file), candidate)
            XCTAssertEqual(try disk.secrets.read(.key), key)
        }
    }

    func testMissingWrongLengthWrongAndUnavailableKeyNeverReplaced() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let bytes = try Data(contentsOf: disk.file)
        let correct = try XCTUnwrap(secrets.read(.key))
        var wrong = correct
        wrong[0] ^= 1
        for key in [nil, Data([1]), wrong] as [Data?] {
            secrets.items[.key] = key
            XCTAssertThrowsError(try disk.load())
            XCTAssertThrowsError(try disk.save([], replacing: []))
            XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
            XCTAssertEqual(secrets.items[.key], key)
        }
        secrets.items[.key] = correct
        secrets.failReads = true
        XCTAssertThrowsError(try disk.load())
        XCTAssertThrowsError(try disk.save([], replacing: []))
        secrets.failReads = false
        XCTAssertEqual(try disk.load(), [])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        XCTAssertEqual(secrets.items[.key], correct)
    }

    func testMissingFileStaleKeychainAndDowngradeRejected() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let bytes = try Data(contentsOf: disk.file)
        let key = secrets.items[.key]
        try FileManager.default.removeItem(at: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertThrowsError(try disk.save([], replacing: []))
        XCTAssertFalse(FileManager.default.fileExists(atPath: disk.file.path))
        let legacy = try LegacyLogCodec.encode([LogEntry(message: "Synthetic")])
        try legacy.write(to: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(try Data(contentsOf: disk.file), legacy)
        secrets.items[.marker] = nil
        XCTAssertThrowsError(try disk.load()) // Orphan key.
        XCTAssertEqual(secrets.items[.key], key)
        try bytes.write(to: disk.file)
        secrets.items[.key] = nil
        XCTAssertThrowsError(try disk.load()) // Ciphertext without any key/state.
        XCTAssertNil(secrets.items[.key])
        XCTAssertNil(secrets.items[.marker])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    func testLegacyV2MigrationPreservesCorrectionAndOrder() throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let a = LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 40.123456),
                         timestamp: Date(timeIntervalSinceReferenceDate: 2.345678), message: "First")
        let b = LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 20.123456),
                         timestamp: Date(timeIntervalSinceReferenceDate: 3.456789), message: "Second")
        let legacy = try LegacyLogCodec.encode([b, a])
        try legacy.write(to: disk.file)
        XCTAssertEqual(try disk.load(), [a, b])
        let ciphertext = try Data(contentsOf: disk.file)
        XCTAssertTrue(ciphertext.starts(with: SecureLogCodec.header))
        XCTAssertEqual(try disk.load(), [a, b])
        XCTAssertEqual(try Data(contentsOf: disk.file), ciphertext)
    }

    func testMigrationInterruptionBeforeKeyAndBeforeReplacement() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let entry = LogEntry(message: "Synthetic migration")
        let legacy = try LegacyLogCodec.encode([entry])
        try legacy.write(to: disk.file)
        secrets.failInsert = .marker
        XCTAssertThrowsError(try disk.load())
        XCTAssertNil(secrets.items[.marker])
        XCTAssertNil(secrets.items[.key])
        XCTAssertEqual(try Data(contentsOf: disk.file), legacy)
        secrets.failInsert = .key
        XCTAssertThrowsError(try disk.load())
        XCTAssertNotNil(secrets.items[.marker])
        XCTAssertNil(secrets.items[.key])
        XCTAssertEqual(try Data(contentsOf: disk.file), legacy)
        secrets.failInsert = nil
        let actualWrite = disk.replaceFile
        disk.replaceFile = { _, _ in throw LogError.unavailable }
        XCTAssertThrowsError(try disk.load())
        let key = try XCTUnwrap(secrets.items[.key])
        XCTAssertEqual(try Data(contentsOf: disk.file), legacy)
        XCTAssertEqual(secrets.items[.marker], LogInitialization.legacy(SecureLogCodec.digest(legacy),
                     SecureLogCodec.digest(try LegacyLogCodec.encode([entry]))).bytes)
        disk.replaceFile = actualWrite
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(secrets.items[.key], key)
        try assertCommitted(disk)
    }

    func testMigrationInterruptionAfterReplacementReopensWithoutRewrite() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let entry = LogEntry(message: "Synthetic")
        let legacy = try LegacyLogCodec.encode([entry])
        try legacy.write(to: disk.file)
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.load())
        let bytes = try Data(contentsOf: disk.file)
        let key = secrets.items[.key]
        XCTAssertTrue(bytes.starts(with: SecureLogCodec.header))
        XCTAssertEqual(secrets.items[.marker], LogInitialization.legacy(SecureLogCodec.digest(legacy),
                     SecureLogCodec.digest(legacy)).bytes)
        XCTAssertThrowsError(try disk.save([], replacing: [entry]))
        secrets.failFinalize = false
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        XCTAssertEqual(secrets.items[.key], key)
        try assertCommitted(disk)
    }

    func testPendingMigrationRejectsChangedLegacyMissingSourceAndUnrelatedCiphertext() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let legacy = try LegacyLogCodec.encode([LogEntry(message: "Synthetic")])
        try legacy.write(to: disk.file)
        let actualWrite = disk.replaceFile
        disk.replaceFile = { _, _ in throw LogError.unavailable }
        XCTAssertThrowsError(try disk.load())
        let key = try XCTUnwrap(secrets.items[.key])
        let marker = secrets.items[.marker]
        let other = try LegacyLogCodec.encode([LogEntry(message: "Not the pending source")])
        let unrelated = try SecureLogCodec.seal(other, key: key)
        for bytes in [other, unrelated] {
            try bytes.write(to: disk.file)
            XCTAssertThrowsError(try disk.load())
            XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
            XCTAssertEqual(secrets.items[.marker], marker)
        }
        try FileManager.default.removeItem(at: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertFalse(FileManager.default.fileExists(atPath: disk.file.path))
        try legacy.write(to: disk.file)
        disk.replaceFile = actualWrite
        XCTAssertEqual(try disk.load(), try LegacyLogCodec.decode(legacy))
    }

    func testFreshInitializationRetryAndMissingPendingKeyCiphertext() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.load())
        let bytes = try Data(contentsOf: disk.file)
        let key = secrets.items[.key]
        secrets.items[.key] = nil
        secrets.failFinalize = false
        XCTAssertThrowsError(try disk.load())
        XCTAssertNil(secrets.items[.key])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        secrets.items[.key] = key
        XCTAssertEqual(try disk.load(), [])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    func testFailedReplacementAndStaleWriterNeverPublishOrOverwrite() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        XCTAssertEqual(try disk.load(), [])
        let first = LogEntry(message: "First")
        try disk.save([first], replacing: [])
        let bytes = try Data(contentsOf: disk.file)
        XCTAssertThrowsError(try disk.save([], replacing: []))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        disk.replaceFile = { _, _ in throw LogError.unavailable }
        XCTAssertThrowsError(try disk.save([], replacing: [first]))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        XCTAssertEqual(try disk.load(), [first])
    }

    func testInvalidEntriesAndUnsupportedMarkerDoNotModifyStore() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let bytes = try Data(contentsOf: disk.file)
        let entry = LogEntry(message: "Synthetic")
        for invalid in [[entry, entry], [LogEntry(message: " ")],
                        [LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: .infinity), message: "Bad date")]] {
            XCTAssertThrowsError(try disk.save(invalid, replacing: []))
            XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        }
        secrets.items[.marker] = Data([255])
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    func testRealKeychainDeviceOnlyItemsAndReopen() throws {
        let service = "org.example.MomentLine.tests." + UUID().uuidString
        let secrets = KeychainLogSecrets(service: service)
        let disk = temporaryDisk(secrets: secrets)
        defer {
            try? FileManager.default.removeItem(at: disk.directory)
            for item in [LogSecret.key, .marker] {
                let query: [String: Any] = [
                    kSecClass as String: kSecClassGenericPassword,
                    kSecAttrService as String: service,
                    kSecAttrAccount as String: item.rawValue,
                    kSecAttrSynchronizable as String: false
                ]
                SecItemDelete(query as CFDictionary)
            }
        }
        XCTAssertNil(try secrets.read(.key))
        XCTAssertNil(try secrets.read(.marker))
        XCTAssertEqual(try disk.load(), [])
        let key = try XCTUnwrap(secrets.read(.key))
        XCTAssertEqual(key.count, 32)
        try assertCommitted(disk)
        XCTAssertThrowsError(try secrets.insert(Data(repeating: 0, count: 32), for: .key))
        XCTAssertEqual(try secrets.read(.key), key)
        let entry = LogEntry(message: "Synthetic device-only key")
        try disk.save([entry], replacing: [])
        let reopened = LogDisk(directory: disk.directory, excludeFromBackup: false,
                               secrets: KeychainLogSecrets(service: service))
        XCTAssertEqual(try reopened.load(), [entry])
    }

    @MainActor
    func testLockedLaunchDoesNotOpenDiskOrCreateSecrets() async throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = false
        var opens = 0
        let store = LogStore(dataAvailable: { available }) { opens += 1; return disk }
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        XCTAssertEqual(opens, 0)
        XCTAssertTrue(secrets.items.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: disk.directory.path))
        store.reload()
        XCTAssertThrowsError(try store.add("Must not open", session: store.sessionID))
        XCTAssertEqual(opens, 0)
        available = true
        store.reload() // An ordinary retry must not clear the early lock latch.
        XCTAssertEqual(opens, 0)
        store.reconcileProtectedData()
        XCTAssertFalse(store.protectedDataLocked)
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(opens, 1)
        try assertCommitted(disk)
    }

    @MainActor
    func testEarlyLockClearsEntriesAndRejectsEveryMutationAndShare() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        let before = store.sessionID
        try store.add("Fictional", session: before)
        let original = try XCTUnwrap(store.entries.first)
        let bytes = try Data(contentsOf: disk.file)
        // The OS query can still be true during its will-lock notification.
        store.protectedDataWillBecomeUnavailable()
        let revoked = store.sessionID
        XCTAssertNotEqual(revoked, before)
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        store.protectedDataWillBecomeUnavailable()
        XCTAssertEqual(store.sessionID, revoked)
        store.reload()
        XCTAssertTrue(store.entries.isEmpty)
        XCTAssertThrowsError(try store.add("Unsaved", session: revoked))
        XCTAssertThrowsError(try store.edit(original.id, message: "Unsaved", session: revoked))
        XCTAssertThrowsError(try store.delete(original.id, session: revoked))
        XCTAssertThrowsError(try store.makeExport(selected: [original.id], format: .text, session: revoked))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        store.reconcileProtectedData()
        XCTAssertTrue(store.protectedDataLocked) // True query alone is not proof of unlock.
        store.reconcileProtectedData(confirmedUnlock: true)
        XCTAssertEqual(store.entries, [original])
        XCTAssertFalse(store.loadFailed)
        for stale in [before] {
            XCTAssertThrowsError(try store.add("Stale", session: stale))
            XCTAssertThrowsError(try store.edit(original.id, message: "Stale", session: stale))
            XCTAssertThrowsError(try store.delete(original.id, session: stale))
            XCTAssertThrowsError(try store.makeExport(selected: [original.id], format: .json, session: stale))
        }
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        try store.edit(original.id, message: "New session", session: store.sessionID)
        XCTAssertEqual(store.entries.first?.message, "New session")
    }

    @MainActor
    func testActualAvailabilityRecheckedBeforeAccessAndAfterFailedUnlock() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = true
        let store = LogStore(dataAvailable: { available }) { disk }
        try store.add("Fictional", session: store.sessionID)
        let original = store.entries
        let bytes = try Data(contentsOf: disk.file)
        available = false // Simulate a missed will-lock notification.
        XCTAssertThrowsError(try store.add("Unsaved", session: store.sessionID))
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        store.reconcileProtectedData() // OS still reports unavailable.
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        available = true
        store.reconcileProtectedData()
        XCTAssertFalse(store.protectedDataLocked)
        XCTAssertEqual(store.entries, original)
    }

    @MainActor
    func testLockDuringCommittedWriteDoesNotPublishAndUnlockReloadsExactBytes() async throws {
        var disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = true
        var lockOnWrite = false
        let write = disk.replaceFile
        disk.replaceFile = { data, url in
            try write(data, url)
            if lockOnWrite { available = false }
        }
        let store = LogStore(dataAvailable: { available }) { disk }
        let oldSession = store.sessionID
        try store.add("Before lock", session: oldSession)
        let first = try XCTUnwrap(store.entries.first)
        lockOnWrite = true
        XCTAssertThrowsError(try store.add("Committed at lock", session: oldSession))
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        let committed = try Data(contentsOf: disk.file)
        XCTAssertTrue(committed.starts(with: SecureLogCodec.header))
        available = true
        lockOnWrite = false
        store.reconcileProtectedData()
        XCTAssertEqual(store.entries.count, 2)
        XCTAssertTrue(store.entries.contains(first))
        XCTAssertTrue(store.entries.contains { $0.message == "Committed at lock" })
        XCTAssertEqual(try Data(contentsOf: disk.file), committed)
        XCTAssertThrowsError(try store.add("Duplicate stale action", session: oldSession))
    }

    @MainActor
    func testUnlockCorruptCiphertextFailsClosedWithoutReset() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        try store.add("Fictional", session: store.sessionID)
        let original = try Data(contentsOf: disk.file)
        store.protectedDataWillBecomeUnavailable()
        var damaged = original
        damaged[damaged.count - 1] ^= 1
        try damaged.write(to: disk.file)
        store.reconcileProtectedData(confirmedUnlock: true)
        XCTAssertFalse(store.protectedDataLocked)
        XCTAssertTrue(store.loadFailed)
        XCTAssertEqual(store.entries, [])
        XCTAssertThrowsError(try store.add("No reset", session: store.sessionID))
        XCTAssertEqual(try Data(contentsOf: disk.file), damaged)
        try original.write(to: disk.file)
        store.reload()
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.entries.first?.message, "Fictional")
    }

    @MainActor
    func testLockCleansRegisteredExportsAndStaleCompletionCannotAffectNewShare() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        let oldSession = store.sessionID
        try store.add("Selected fictional record", at: Date(timeIntervalSince1970: 1), session: oldSession)
        try store.add("Not selected", at: Date(timeIntervalSince1970: 2), session: oldSession)
        let a = try XCTUnwrap(store.entries.first)
        let b = try XCTUnwrap(store.entries.last)
        let old = try store.makeExport(selected: [a.id], format: .text, session: oldSession)
        defer { old.cleanup() }
        let other = try store.makeExport(selected: [b.id], format: .json, session: oldSession)
        defer { other.cleanup() }
        XCTAssertTrue(FileManager.default.fileExists(atPath: old.url.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: other.url.path))
        store.protectedDataWillBecomeUnavailable()
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.url.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: other.url.path))
        store.reconcileProtectedData(confirmedUnlock: true)
        XCTAssertThrowsError(try store.makeExport(selected: [a.id], format: .text, session: oldSession))
        let fresh = try store.makeExport(selected: [a.id], format: .text, session: store.sessionID)
        defer { fresh.cleanup() }
        XCTAssertNotEqual(fresh.id, old.id)
        store.finishExport(old) // A late pre-lock callback.
        XCTAssertTrue(FileManager.default.fileExists(atPath: fresh.url.path))
        let text = try String(contentsOf: fresh.url, encoding: .utf8)
        XCTAssertTrue(text.contains(a.message))
        XCTAssertFalse(text.contains(b.message))
        store.finishExport(fresh)
        XCTAssertFalse(FileManager.default.fileExists(atPath: fresh.url.path))
    }

    @MainActor
    func testProtectedDataNotificationsSynchronousAndSweepOnUnlockOnly() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = true
        let store = LogStore(dataAvailable: { available }) { disk }
        try store.add("Fictional", session: store.sessionID)
        let records = store.entries
        let center = NotificationCenter()
        var sweeps = 0
        let privacy = AppPrivacyCoordinator(store: store, center: center,
                                            scenes: { [] }, sweepExports: { sweeps += 1; return true })
        defer { withExtendedLifetime(privacy) {} }
        XCTAssertEqual(sweeps, 1)
        center.post(name: UIApplication.protectedDataWillBecomeUnavailableNotification, object: nil)
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        privacy.reconcile()
        XCTAssertTrue(store.protectedDataLocked)
        available = false
        center.post(name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertEqual(sweeps, 1)
        available = true
        center.post(name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        XCTAssertFalse(store.protectedDataLocked)
        XCTAssertEqual(store.entries, records)
        XCTAssertEqual(sweeps, 2)
        let recoveredSession = store.sessionID
        center.post(name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        // A duplicate notification and an entirely missed lock cycle have
        // the same payload. Conservatively revoke and sweep again.
        XCTAssertEqual(sweeps, 3)
        XCTAssertNotEqual(store.sessionID, recoveredSession)
        XCTAssertEqual(store.entries, records)
        XCTAssertThrowsError(try store.add("Stale", session: recoveredSession))
    }

    @MainActor
    func testConfirmedUnlockWithoutObservedLockRevokesSessionAndExports() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = true
        let store = LogStore(dataAvailable: { available }) { disk }
        let oldSession = store.sessionID
        try store.add("Synthetic missed lock", session: oldSession)
        let record = try XCTUnwrap(store.entries.first)
        let old = try store.makeExport(selected: [record.id], format: .text, session: oldSession)
        defer { old.cleanup() }
        let center = NotificationCenter()
        var sweeps = 0
        let privacy = AppPrivacyCoordinator(store: store, center: center,
                                            scenes: { [] }, sweepExports: { sweeps += 1; return true })
        defer { withExtendedLifetime(privacy) {} }
        let valid = try Data(contentsOf: disk.file)
        XCTAssertEqual(sweeps, 0)
        XCTAssertTrue(store.canHandoffExport(old, session: oldSession))
        // The process did not observe the false predicate or will-lock.
        available = false
        available = true
        center.post(name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        XCTAssertEqual(sweeps, 1)
        XCTAssertFalse(store.protectedDataLocked)
        XCTAssertFalse(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, oldSession)
        XCTAssertEqual(store.entries, [record])
        XCTAssertEqual(try Data(contentsOf: disk.file), valid)
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.url.path))
        XCTAssertFalse(store.canHandoffExport(old, session: oldSession))
        XCTAssertFalse(store.canHandoffExport(old, session: store.sessionID))
        XCTAssertThrowsError(try store.add("Stale", session: oldSession))
        XCTAssertThrowsError(try store.makeExport(selected: [record.id], format: .text, session: oldSession))
    }

    @MainActor
    func testFailedExportCleanupRetriesWithoutDeletingLiveShare() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var allowCleanup = false
        var attempts: [URL] = []
        let store = LogStore(dataAvailable: { true }, removeExport: { file in
            attempts.append(file.id)
            return allowCleanup ? file.cleanup() : false
        }) { disk }
        let session = store.sessionID
        try store.add("Synthetic cleanup", session: session)
        let entry = try XCTUnwrap(store.entries.first)
        let finished = try store.makeExport(selected: [entry.id], format: .text, session: session)
        let live = try store.makeExport(selected: [entry.id], format: .json, session: session)
        defer { finished.cleanup(); live.cleanup() }
        store.finishExport(finished)
        XCTAssertEqual(attempts, [finished.id])
        XCTAssertTrue(FileManager.default.fileExists(atPath: finished.url.path))
        XCTAssertFalse(store.canHandoffExport(finished, session: session))
        XCTAssertTrue(store.canHandoffExport(live, session: session))
        // Normal activation retries old cleanup but never deletes live files.
        allowCleanup = true
        store.reconcileProtectedData()
        XCTAssertEqual(attempts, [finished.id, finished.id])
        XCTAssertFalse(FileManager.default.fileExists(atPath: finished.url.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: live.url.path))
        XCTAssertTrue(store.canHandoffExport(live, session: session))
        store.finishExport(live)
        XCTAssertFalse(FileManager.default.fileExists(atPath: live.url.path))
    }

    @MainActor
    func testFailedAbandonedSweepWaitsForLiveSharesAndRetries() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        var sweeps = 0
        var canSweep = false
        let privacy = AppPrivacyCoordinator(store: store, center: NotificationCenter(),
                                            scenes: { [] }, sweepExports: {
            sweeps += 1
            return canSweep
        })
        XCTAssertEqual(sweeps, 1)
        try store.add("Synthetic live share", session: store.sessionID)
        let entry = try XCTUnwrap(store.entries.first)
        let live = try store.makeExport(selected: [entry.id], format: .text, session: store.sessionID)
        defer { live.cleanup() }
        canSweep = true
        privacy.reconcile()
        XCTAssertEqual(sweeps, 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: live.url.path))
        store.finishExport(live)
        privacy.reconcile()
        XCTAssertEqual(sweeps, 2)
        privacy.reconcile()
        XCTAssertEqual(sweeps, 2)
    }

    @MainActor
    func testHealthyRetryCannotRefreshUnderExistingSheet() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var opens = 0
        let store = LogStore(dataAvailable: { true }) { opens += 1; return disk }
        let session = store.sessionID
        try store.add("Synthetic original", session: session)
        let initial = store.entries
        let external = initial + [LogEntry(message: "External synthetic edit")]
        try disk.save(external, replacing: initial)
        store.reload()
        XCTAssertEqual(opens, 1)
        XCTAssertEqual(store.sessionID, session)
        XCTAssertEqual(store.entries, initial)
        XCTAssertThrowsError(try store.add("No overwrite", session: session))
        XCTAssertTrue(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, session)
        store.reload()
        XCTAssertEqual(opens, 2)
        XCTAssertEqual(store.entries, LogEntry.chronological(external))
    }

    func testMigrationPostReplacementFailureReportsUncertainty() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let synthetic = LogEntry(message: "Synthetic migration verification")
        let legacy = try LegacyLogCodec.encode([synthetic])
        try legacy.write(to: disk.file)
        let write = disk.replaceFile
        disk.replaceFile = { bytes, url in
            var damaged = bytes
            damaged[damaged.count - 1] ^= 1
            try write(damaged, url)
        }
        XCTAssertThrowsError(try disk.load()) { error in
            guard case .some(.commitUncertain) = error as? LogError else {
                return XCTFail("Expected uncertain migration outcome")
            }
        }
        let damaged = try Data(contentsOf: disk.file)
        XCTAssertNotEqual(damaged, legacy)
        XCTAssertTrue(damaged.starts(with: SecureLogCodec.header))
        XCTAssertEqual(secrets.items[.marker], LogInitialization.legacy(
            SecureLogCodec.digest(legacy), SecureLogCodec.digest(legacy)).bytes)
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(try Data(contentsOf: disk.file), damaged)
    }

    @MainActor
    func testWindowCoverOpaqueModalIdempotentAndIndependent() async throws {
        let a = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 640))
        let b = UIWindow(frame: CGRect(x: 0, y: 0, width: 400, height: 800))
        let body = UIView(frame: a.bounds)
        a.addSubview(body)
        let keyBefore = a.isKeyWindow
        SceneWindowShield.cover(a)
        SceneWindowShield.cover(b)
        let cover = try XCTUnwrap(a.subviews.last as? PrivacyCoverView)
        XCTAssertTrue(cover.isOpaque)
        XCTAssertTrue(cover.isUserInteractionEnabled)
        XCTAssertTrue(cover.accessibilityViewIsModal)
        XCTAssertEqual(cover.frame, a.bounds)
        XCTAssertEqual(a.isKeyWindow, keyBefore)
        a.addSubview(UIView(frame: a.bounds)) // Simulate a later presentation layer.
        SceneWindowShield.cover(a)
        XCTAssertTrue(a.subviews.last === cover)
        XCTAssertEqual(a.subviews.filter { $0 is PrivacyCoverView }.count, 1)
        SceneWindowShield.uncover(a)
        XCTAssertTrue(a.subviews.contains(body))
        XCTAssertFalse(a.subviews.contains { $0 is PrivacyCoverView })
        XCTAssertTrue(b.subviews.contains { $0 is PrivacyCoverView })
        SceneWindowShield.uncover(b)
        XCTAssertFalse(b.subviews.contains { $0 is PrivacyCoverView })
    }

    @MainActor
    func testPerScenePrivacyDecisionNeverUncoversInactiveOrLockedScene() async {
        XCTAssertFalse(SceneWindowShield.shouldCover(locked: false, state: .foregroundActive, deactivating: false, presentationReady: true))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: false, state: .foregroundActive, deactivating: false, presentationReady: false))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: true, state: .foregroundActive, deactivating: false, presentationReady: true))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: false, state: .foregroundActive, deactivating: true, presentationReady: true))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: false, state: .foregroundInactive, deactivating: false, presentationReady: true))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: false, state: .background, deactivating: false, presentationReady: true))
        XCTAssertTrue(SceneWindowShield.shouldCover(locked: false, state: .unattached, deactivating: false, presentationReady: true))
    }

    func testCommittedMarkerRejectsAuthenticatedFileReplay() throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let a = LogEntry(message: "Synthetic record to delete")
        try disk.save([a], replacing: [])
        let older = try Data(contentsOf: disk.file)
        try disk.save([], replacing: [a])
        let latest = try Data(contentsOf: disk.file)
        let marker = try disk.secrets.read(.marker)
        let key = try XCTUnwrap(disk.secrets.read(.key))
        XCTAssertEqual(try LegacyLogCodec.decode(SecureLogCodec.open(older, key: key), allowV1: false), [a])
        try older.write(to: disk.file) // A valid ciphertext, not a bad GCM tag.
        XCTAssertThrowsError(try disk.load())
        XCTAssertThrowsError(try disk.save([a], replacing: []))
        XCTAssertEqual(try Data(contentsOf: disk.file), older)
        XCTAssertEqual(try disk.secrets.read(.marker), marker)
        XCTAssertEqual(try disk.secrets.read(.key), key)
        try latest.write(to: disk.file)
        XCTAssertEqual(try disk.load(), [])
        try assertCommitted(disk)
    }

    func testOldReadyMarkerBindsOnlyAuthenticatedBytesWithoutRewrite() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let entry = LogEntry(message: "Synthetic old development record")
        try disk.save([entry], replacing: [])
        let valid = try Data(contentsOf: disk.file)
        let key = secrets.items[.key]
        secrets.items[.marker] = LogInitialization.ready.bytes
        var corrupted = valid
        corrupted[corrupted.count - 1] ^= 1
        try corrupted.write(to: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(secrets.items[.marker], LogInitialization.ready.bytes)
        XCTAssertEqual(try Data(contentsOf: disk.file), corrupted)
        try valid.write(to: disk.file)
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(secrets.items[.marker], LogInitialization.ready.bytes)
        XCTAssertEqual(try Data(contentsOf: disk.file), valid)
        secrets.failFinalize = false
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(try Data(contentsOf: disk.file), valid)
        XCTAssertEqual(secrets.items[.key], key)
        try assertCommitted(disk)
    }

    func testInterruptedSaveBeforeReplacementRecoversExactPriorBytes() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let before = try Data(contentsOf: disk.file)
        let oldMarker = secrets.items[.marker]
        let key = try XCTUnwrap(secrets.items[.key])
        let entry = LogEntry(message: "Synthetic pending write")
        var candidate: Data?
        disk.replaceFile = { bytes, _ in candidate = bytes; throw LogError.unavailable }
        secrets.failPending = true
        XCTAssertThrowsError(try disk.save([entry], replacing: []))
        XCTAssertNil(candidate)
        XCTAssertEqual(secrets.items[.marker], oldMarker)
        XCTAssertEqual(try Data(contentsOf: disk.file), before)
        secrets.failPending = false
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.save([entry], replacing: [])) { error in
            guard case .some(.commitUncertain) = error as? LogError else { return XCTFail("Expected uncertain save") }
        }
        let intended = try XCTUnwrap(candidate)
        let pending = LogInitialization.writing(SecureLogCodec.digest(before), SecureLogCodec.digest(intended)).bytes
        XCTAssertEqual(secrets.items[.marker], pending)
        XCTAssertEqual(try Data(contentsOf: disk.file), before)
        secrets.failFinalize = false
        let unrelated = try SecureLogCodec.seal(LegacyLogCodec.encode([entry]), key: key)
        XCTAssertNotEqual(unrelated, intended)
        try unrelated.write(to: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(secrets.items[.marker], pending)
        XCTAssertEqual(try Data(contentsOf: disk.file), unrelated)
        try before.write(to: disk.file)
        XCTAssertEqual(try disk.load(), [])
        XCTAssertEqual(try Data(contentsOf: disk.file), before)
        try assertCommitted(disk)
    }

    func testInterruptedSaveAfterReplacementRecoversExactNewBytes() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let before = try Data(contentsOf: disk.file)
        let entry = LogEntry(message: "Synthetic committed write")
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.save([entry], replacing: [])) { error in
            guard case .some(.commitUncertain) = error as? LogError else { return XCTFail("Expected uncertain save") }
        }
        let after = try Data(contentsOf: disk.file)
        XCTAssertNotEqual(before, after)
        XCTAssertEqual(secrets.items[.marker], LogInitialization.writing(SecureLogCodec.digest(before), SecureLogCodec.digest(after)).bytes)
        // No mutation is allowed while a transaction awaits reconciliation.
        XCTAssertThrowsError(try disk.save([], replacing: [entry]))
        XCTAssertEqual(try Data(contentsOf: disk.file), after)
        secrets.failFinalize = false
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(try Data(contentsOf: disk.file), after)
        try assertCommitted(disk)
        try before.write(to: disk.file)
        XCTAssertThrowsError(try disk.load())
        XCTAssertEqual(try Data(contentsOf: disk.file), before)
    }

    func testWriterThrowsAfterReplacementButExactCommitIsRecognized() throws {
        var disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let write = disk.replaceFile
        disk.replaceFile = { bytes, url in try write(bytes, url); throw LogError.unavailable }
        let entry = LogEntry(message: "Synthetic exact committed result")
        try disk.save([entry], replacing: [])
        XCTAssertEqual(try disk.load(), [entry])
        try assertCommitted(disk)
    }

    @MainActor
    func testUncertainSaveRevokesSessionAndOldCallbacksCannotRetry() async throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        let session = store.sessionID
        try store.add("Previous", session: session)
        let original = store.entries
        secrets.failFinalize = true
        XCTAssertThrowsError(try store.add("Uncertain", session: session))
        XCTAssertTrue(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, session)
        XCTAssertEqual(store.entries, original)
        let bytes = try Data(contentsOf: disk.file)
        XCTAssertThrowsError(try store.add("Must not retry", session: store.sessionID))
        secrets.failFinalize = false
        store.reload()
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.entries.count, 2)
        XCTAssertTrue(store.entries.contains { $0.message == "Uncertain" })
        XCTAssertThrowsError(try store.add("Stale callback", session: session))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        try assertCommitted(disk)
    }

    @MainActor
    func testDefiniteReplacementFailureRetainsPublishedSnapshotAndSession() async throws {
        var disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let write = disk.replaceFile
        var failWrite = false
        disk.replaceFile = { bytes, url in
            if failWrite { throw LogError.unavailable }
            try write(bytes, url)
        }
        let store = LogStore(dataAvailable: { true }) { disk }
        let session = store.sessionID
        try store.add("Previous", session: session)
        let original = store.entries
        let bytes = try Data(contentsOf: disk.file)
        failWrite = true
        XCTAssertThrowsError(try store.add("Retry", session: session)) { error in
            guard case .some(.writeFailed) = error as? LogError else { return XCTFail("Expected definite uncommitted save") }
        }
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.sessionID, session)
        XCTAssertEqual(store.entries, original)
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        try assertCommitted(disk)
        failWrite = false
        try store.add("Retry", session: session)
        XCTAssertEqual(store.entries.count, 2)
    }

    @MainActor
    func testExportReauthenticatesAndIntegrityFailureRevokesPendingShares() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }) { disk }
        let session = store.sessionID
        try store.add("Synthetic share", session: session)
        let entry = try XCTUnwrap(store.entries.first)
        let file = try store.makeExport(selected: [entry.id], format: .text, session: session)
        defer { file.cleanup() }
        let valid = try Data(contentsOf: disk.file)
        let marker = try disk.secrets.read(.marker)
        var damaged = valid
        damaged[damaged.count - 1] ^= 1
        try damaged.write(to: disk.file)
        XCTAssertThrowsError(try store.makeExport(selected: [entry.id], format: .json, session: session))
        XCTAssertTrue(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, session)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        XCTAssertEqual(try Data(contentsOf: disk.file), damaged)
        XCTAssertEqual(try disk.secrets.read(.marker), marker)
        try valid.write(to: disk.file)
        store.reload()
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.entries, [entry])
        XCTAssertThrowsError(try store.makeExport(selected: [entry.id], format: .text, session: session))
        XCTAssertThrowsError(try store.edit(entry.id, message: "Stale editor", session: session))
        XCTAssertEqual(try Data(contentsOf: disk.file), valid)
    }

}

// Test-only keychain substitute. Never used by the app or persisted to disk.
private final class MemoryLogSecrets: LogSecrets {
    var items: [LogSecret: Data] = [:]
    var failReads = false
    var failInsert: LogSecret?
    var failFinalize = false
    var failPending = false

    func read(_ item: LogSecret) throws -> Data? {
        if failReads { throw LogError.keyUnavailable }
        return items[item]
    }
    func insert(_ data: Data, for item: LogSecret) throws {
        guard item != failInsert, items[item] == nil else { throw LogError.keyUnavailable }
        items[item] = data
    }
    func replaceMarker(_ next: LogInitialization, replacing previous: LogInitialization) throws {
        guard items[.marker] == previous.bytes else { throw LogError.inconsistentStore }
        if case .committed = next, failFinalize { throw LogError.keyUnavailable }
        if case .writing = next, failPending { throw LogError.keyUnavailable }
        items[.marker] = next.bytes
    }
}
