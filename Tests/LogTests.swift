// SPDX-License-Identifier: AGPL-3.0-only
import XCTest
import CryptoKit
import Darwin
import Security
import LocalAuthentication
import UIKit
@testable import TimeTrace

final class LogTests: XCTestCase {
    private func temporaryDisk(secrets: LogSecrets = MemoryLogSecrets()) -> LogDisk {
        LogDisk(directory: FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true),
            excludeFromBackup: false, secrets: secrets)
    }

    private func assertCommitted(_ disk: LogDisk, diagnostic: String = "", file: StaticString = #filePath, line: UInt = #line) throws {
        let bytes = try Data(contentsOf: disk.file)
        XCTAssertEqual(try disk.secrets.read(.marker), LogInitialization.committed(SecureLogCodec.digest(bytes)).bytes, diagnostic,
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
        let first = LogStore(makeDisk: { disk })
        let instant = Date(timeIntervalSince1970: 1_700_000_000.123)
        try first.add("12ft", at: instant, session: first.sessionID)
        let original = try XCTUnwrap(first.entries.first)
        try first.edit(original.id, message: "13ft", session: first.sessionID)
        let relaunched = LogStore(makeDisk: { disk })
        let edited = try XCTUnwrap(relaunched.entries.first)
        XCTAssertEqual(edited.id, original.id)
        XCTAssertEqual(edited.createdAt, instant)
        XCTAssertEqual(edited.message, "13ft")
        try relaunched.delete(edited.id, session: relaunched.sessionID)
        XCTAssertTrue(LogStore(makeDisk: { disk }).entries.isEmpty)
    }

    @MainActor
    func testCorruptStoreNeverOverwritten() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let invalid = Data("corrupted".utf8)
        try invalid.write(to: disk.file)
        let store = LogStore(makeDisk: { disk })
        XCTAssertTrue(store.loadFailed)
        XCTAssertThrowsError(try store.add("Must not replace old file", session: store.sessionID))
        XCTAssertEqual(try Data(contentsOf: disk.file), invalid)
    }

    @MainActor
    func testFailedWriteDoesNotPublishChanges() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(makeDisk: { disk })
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
        let store = LogStore(makeDisk: { disk })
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
        let store = LogStore(makeDisk: { disk })
        let earlier = Date(timeIntervalSince1970: 100)
        let later = Date(timeIntervalSince1970: 200)
        try store.add("Early", at: earlier, session: store.sessionID)
        try store.add("Late", at: later, session: store.sessionID)
        let original = try XCTUnwrap(store.entries.last)
        XCTAssertEqual(original.timestamp, original.createdAt)

        let corrected = earlier.addingTimeInterval(-20)
        try store.edit(original.id, message: "Corrected", timestamp: corrected, session: store.sessionID)
        let reopened = LogStore(makeDisk: { disk })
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

        let store = LogStore(makeDisk: { disk })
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
        let store = LogStore(makeDisk: { disk })
        XCTAssertTrue(store.loadFailed)
        XCTAssertThrowsError(try store.add("Do not overwrite", session: store.sessionID))
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
    }

    @MainActor
    func testFailedTimestampWriteDoesNotPublishCorrection() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(makeDisk: { disk })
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
        let record = FailureRecord(self, .keychain)
#if TIMETRACE_R10 && targetEnvironment(simulator)
        record.calibrate()
#endif
        defer { record.attach() }
        let service = "org.example.MomentLine.tests." + UUID().uuidString
        let secrets = KeychainLogSecrets(service: service)
        let observed = ObservedKeychain(secrets, record: record)
        let disk = temporaryDisk(secrets: observed)
        defer {
            try? FileManager.default.removeItem(at: disk.directory)
            for item in [LogSecret.key, .marker] {
                let query: [String: Any] = [
                    kSecClass as String: kSecClassGenericPassword,
                    kSecAttrService as String: service,
                    kSecAttrAccount as String: item.rawValue,
                    kSecAttrSynchronizable as String: false
                ]
                let status = SecItemDelete(query as CFDictionary)
                if status != errSecSuccess && status != errSecItemNotFound { record.note("dispose_\(securityCategory(status))") }
                XCTAssertTrue(status == errSecSuccess || status == errSecItemNotFound,
                              "TT8_dispose_\(securityCategory(status))")
            }
        }
        try record.check("empty_key") {
            XCTAssertNil(try observed.read(.key), "TT8_empty_key")
        }
        try record.check("empty_marker") {
            XCTAssertNil(try observed.read(.marker), "TT8_empty_marker")
        }
        try record.check("initial_load") {
            XCTAssertEqual(try disk.load(), [], "TT8_initial_load")
        }
        let key = try record.check("key_present") {
            try XCTUnwrap(observed.read(.key), "TT8_key_present")
        }
        record.assertion("key_length") {
            XCTAssertEqual(key.count, 32, "TT8_key_length")
        }
        try checkedStep(record, "initial_marker") { try assertCommitted(disk, diagnostic: "TT8_initial_marker") }
        try record.check("duplicate_accepted") {
            XCTAssertThrowsError(try secrets.insert(Data(repeating: 0, count: 32), for: .key), "TT8_duplicate_accepted")
        }
        // The wrapper intentionally gives the same error for all add failures.
        // Independently require a real duplicate result for the occupied slot.
        let duplicate: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service, kSecAttrAccount as String: LogSecret.key.rawValue,
            kSecAttrSynchronizable as String: false,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecValueData as String: Data(repeating: 0, count: 32)
        ]
        let status = SecItemAdd(duplicate as CFDictionary, nil)
        if status != errSecDuplicateItem { record.note("duplicate_\(securityCategory(status))") }
        XCTAssertEqual(status, errSecDuplicateItem, "TT8_duplicate_\(securityCategory(status))")
        try record.check("key_changed") {
            XCTAssertEqual(try observed.read(.key), key, "TT8_key_changed")
        }
        let entry = LogEntry(message: "Synthetic device-only key")
        try checkedStep(record, "authenticated_save") { try disk.save([entry], replacing: []) }
        let reopened = LogDisk(directory: disk.directory, excludeFromBackup: false,
                               secrets: ObservedKeychain(KeychainLogSecrets(service: service), record: record))
        try record.check("authenticated_reopen") {
            XCTAssertEqual(try reopened.load(), [entry], "TT8_authenticated_reopen")
        }
    }

    @MainActor
    func testLockedLaunchDoesNotOpenDiskOrCreateSecrets() async throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = false
        var opens = 0
        let store = LogStore(dataAvailable: { available }, makeDisk: { opens += 1; return disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { available }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { available }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { available }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { available }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { opens += 1; return disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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

    func testAmbiguousLegacyTimestampPreservesOriginalAndSecrets() throws {
        for event in [42, NSNull()] as [Any] {
            let secrets = MemoryLogSecrets()
            let disk = temporaryDisk(secrets: secrets)
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
            let record: [String: Any] = ["id": UUID().uuidString, "message": "Synthetic",
                                         "createdAt": 10, "timestamp": event]
            let source = try JSONSerialization.data(withJSONObject: ["version": 1, "entries": [record]])
            try source.write(to: disk.file)
            XCTAssertThrowsError(try disk.load())
            XCTAssertTrue(try Data(contentsOf: disk.file) == source)
            XCTAssertTrue(secrets.items.isEmpty)
        }
    }

    @MainActor
    func testHandoffRejectsChangedOrMissingExportWithoutRevokingValidSiblings() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        try store.add("Synthetic", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let sibling = try store.makeExport(selected: [id], format: .json, session: session)
        defer { store.finishExport(sibling) }
        for missing in [false, true] {
            let file = try store.makeExport(selected: [id], format: .text, session: session)
            defer { store.finishExport(file) }
            if missing {
                try FileManager.default.removeItem(at: file.url)
            } else {
                var bytes = try Data(contentsOf: file.url)
                bytes[0] ^= 1
                try bytes.write(to: file.url)
            }
            XCTAssertFalse(store.canHandoffExport(file, session: session))
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
            XCTAssertTrue(store.canHandoffExport(sibling, session: session))
            XCTAssertEqual(store.sessionID, session)
        }
    }

    @MainActor
    func testHandoffRejectsDeletedRecordAndAllowsNewExport() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        try store.add("Synthetic previous entry", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let old = try store.makeExport(selected: [id], format: .text, session: session)
        defer { store.finishExport(old) }
        try store.delete(id, session: session)
        XCTAssertFalse(store.canHandoffExport(old, session: session))
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.url.path))
        XCTAssertFalse(store.loadFailed)
        try store.add("Synthetic new entry", session: session)
        let newID = try XCTUnwrap(store.entries.first?.id)
        let fresh = try store.makeExport(selected: [newID], format: .json, session: session)
        defer { store.finishExport(fresh) }
        XCTAssertTrue(store.canHandoffExport(fresh, session: session))
    }

    @MainActor
    func testHandoffReauthenticatesAndRevokesSessionOnStoreFailure() async throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        try store.add("Synthetic", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let file = try store.makeExport(selected: [id], format: .text, session: session)
        defer { store.finishExport(file) }
        let stored = try Data(contentsOf: disk.file)
        secrets.failReads = true
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertTrue(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, session)
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        XCTAssertTrue(try Data(contentsOf: disk.file) == stored)
        secrets.failReads = false
        store.reload()
        XCTAssertEqual(store.entries.first?.id, id)
    }

    @MainActor
    func testHandoffRejectsSymlinkAndPreservesTarget() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        try store.add("Synthetic", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let file = try store.makeExport(selected: [id], format: .text, session: session)
        defer { store.finishExport(file) }
        let target = disk.directory.appendingPathComponent("fixture.txt")
        let bytes = try Data(contentsOf: file.url)
        try FileManager.default.moveItem(at: file.url, to: target)
        try FileManager.default.createSymbolicLink(at: file.url, withDestinationURL: target)
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertTrue(try Data(contentsOf: target) == bytes)
    }

    @MainActor
    func testHandoffRechecksLockAfterValidation() async throws {
        var available = true
        var arm = false
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: {
            let observed = available
            if arm { available = false }
            return observed
        }, makeDisk: { disk })
        let session = store.sessionID
        try store.add("Synthetic", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let file = try store.makeExport(selected: [id], format: .text, session: session)
        defer { store.finishExport(file) }
        arm = true
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertTrue(store.entries.isEmpty)
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        arm = false
        available = true
        store.reconcileProtectedData(confirmedUnlock: true)
        XCTAssertEqual(store.entries.first?.id, id)
        XCTAssertNotEqual(store.sessionID, session)
    }

    @MainActor
    func testMultiChunkExportIntegrityRejectsAppendedBytes() async throws {
        let rows = (0..<1200).map { _ in LogEntry(message: String(repeating: "a", count: 250)) }
        let file = try ExportFiles.make(entries: rows, format: .text)
        defer { file.cleanup() }
        let bytes = try Data(contentsOf: file.url)
        XCTAssertGreaterThan(bytes.count, 256 * 1024)
        XCTAssertTrue(file.matchesPreparedContents())
        try (bytes + Data([10])).write(to: file.url)
        XCTAssertFalse(file.matchesPreparedContents())
        try Data(bytes.dropLast()).write(to: file.url)
        XCTAssertFalse(file.matchesPreparedContents())
    }

    @MainActor
    func testExportReauthenticatesAndIntegrityFailureRevokesPendingShares() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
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

    func testAmbiguousKeysNeverRewriteSourceOrInitializeSecrets() throws {
        let id = UUID().uuidString
        let entry = #"{"id":"\#(id)","createdAt":10,"timestamp":11,"message":"Synthetic"}"#
        let inputs = [
            #"{"version":2,"version":2,"entries":[\#(entry)]}"#,
            #"{"version":2,"entries":[],"entries":[\#(entry)]}"#,
            #"{"version":2,"entries":[\#(entry.dropLast()),"message":"Other"}]}"#,
            #"{"version":2,"entries":[\#(entry.dropLast()),"time\u0073tamp":12}]}"#,
            #"{"version":2,"entries":[\#(entry.dropLast()),"unknown":true}]}"#,
            #"{"version":2,"entries":[],"unparsedHistory":[\#(entry)]}"#
        ]
        for text in inputs {
            let secrets = MemoryLogSecrets()
            let disk = temporaryDisk(secrets: secrets)
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
            let source = Data(text.utf8)
            try source.write(to: disk.file)
            XCTAssertThrowsError(try disk.load())
            XCTAssertTrue(try Data(contentsOf: disk.file) == source)
            XCTAssertTrue(secrets.items.isEmpty)
        }
    }

    func testLinkedStoreDirectoryCannotRedirectMigration() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        let other = temporaryDisk()
        let fm = FileManager.default
        defer {
            try? fm.removeItem(at: disk.directory)
            try? fm.removeItem(at: other.directory)
        }
        try fm.createDirectory(at: other.directory, withIntermediateDirectories: true)
        let bytes = try LegacyLogCodec.encode([LogEntry(message: "Disposable")])
        try bytes.write(to: other.file)
        try fm.createSymbolicLink(at: disk.directory, withDestinationURL: other.directory)
        XCTAssertThrowsError(try disk.load())
        XCTAssertTrue(secrets.items.isEmpty)
        XCTAssertEqual(try Data(contentsOf: other.file), bytes)
    }

    @MainActor
    func testHandoffRejectsLinkedCopyEvenWithIdenticalBytes() async throws {
        let disk = temporaryDisk()
        let fm = FileManager.default
        defer { try? fm.removeItem(at: disk.directory) }
        let store = LogStore(makeDisk: { disk })
        let session = store.sessionID
        try store.add("Disposable", session: session)
        let id = try XCTUnwrap(store.entries.first?.id)
        let file = try store.makeExport(selected: [id], format: .text, session: session)
        defer { store.finishExport(file) }
        let alias = disk.directory.appendingPathComponent("isolated-copy")
        let data = try Data(contentsOf: file.url)
        try fm.linkItem(at: file.url, to: alias)
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertFalse(fm.fileExists(atPath: file.url.path))
        XCTAssertEqual(try Data(contentsOf: alias), data)
    }

    func testOutOfRangeFiniteInstantsFailBeforeMigration() throws {
        for t in [-1e100, 1e100] {
            let date = Date(timeIntervalSinceReferenceDate: t)
            XCTAssertThrowsError(try LegacyLogCodec.encode([LogEntry(createdAt: date, message: "Time")]))
            XCTAssertThrowsError(try LegacyLogCodec.encode([LogEntry(timestamp: date, message: "Time")]))
        }
    }

    func testEscapedKeysAndQuotedMessageRetainExactValues() throws {
        let id = UUID()
        let text = #"{"\u0076ersion":2,"entries":[{"id":"\#(id)","createdAt":-1.125,"time\u0073tamp":1.25,"message":"{\"id\":1} \\ \"quoted\" 🎯"}]}"#
        let expected = LogEntry(id: id, createdAt: Date(timeIntervalSinceReferenceDate: -1.125),
                                   timestamp: Date(timeIntervalSinceReferenceDate: 1.25),
                                   message: #"{"id":1} \ "quoted" 🎯"#)
        let entries = try LegacyLogCodec.decode(Data(text.utf8))
        XCTAssertEqual(entries, [expected])
        XCTAssertEqual(try LegacyLogCodec.decode(LegacyLogCodec.encode(entries)), [expected])
    }

    func testGraphemeAndExactUTF8Boundaries() throws {
        let family = "👨‍👩‍👧‍👦"
        let full = String(repeating: "a", count: 279) + family
        XCTAssertEqual(try MessageRules.validate(full), full)
        XCTAssertThrowsError(try MessageRules.validate(full+"x"))
        let limit = "ed" + String(repeating: "\u{0300}", count: 2047)
        XCTAssertEqual(limit.utf8.count, 4096)
        XCTAssertEqual(try MessageRules.validate(limit), limit)
        XCTAssertThrowsError(try MessageRules.validate(limit + "x"))
        XCTAssertThrowsError(try MessageRules.validate("\r\n\u{2028}\t"))
        XCTAssertEqual(try MessageRules.validate(" \nA\u{2028}B\n "), "A B")
    }

    func testSeededRoundTripsPreserveCorrectedInstantsTiesAndIDs() throws {
        var seed: UInt64 = 0x267319
        func random() -> UInt64 {
            seed = seed &* 6364136223846793005 &+ 1442695040888963407
            return seed
        }
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var previous = try disk.load()
        for _ in 0..<24 {
            var entries: [LogEntry] = []
            for i in 0..<(1 + Int(random() % 35)) {
                let id = try XCTUnwrap(UUID(uuidString: String(format: "00000000-0000-0000-0000-%012d", i)))
                let original = Date(timeIntervalSinceReferenceDate: Double(random() % 2_000_000) / 8 - 100_000)
                let event = Date(timeIntervalSinceReferenceDate: Double(random() % 8) / 4 - 1)
                let message = ["αβ", "👩🏽‍🚀", "cafe\u{301}", "صحيفة", "Note {\"text\":2}"][Int(random() % 5)]
                entries.append(LogEntry(id: id, createdAt: original, timestamp: event, message: message))
            }
            let ordered = entries.sorted { ($0.timestamp, $0.id.uuidString) < ($1.timestamp, $1.id.uuidString) }
            try disk.save(Array(entries.reversed()), replacing: previous)
            let actual = try disk.load()
            XCTAssertEqual(actual, ordered)
            XCTAssertEqual(actual.map { Data($0.message.utf8) }, ordered.map { Data($0.message.utf8) })
            try assertCommitted(disk)
            previous = actual
        }
    }

    func testEnvelopeEveryTruncationAndSingleByteMutationRejected() throws {
        let key = Data(repeating: 8, count: 32)
        let payload = try LegacyLogCodec.encode([LogEntry(message: "Fixture")])
        let bytes = try SecureLogCodec.seal(payload, key: key)
        XCTAssertEqual(try SecureLogCodec.open(bytes, key: key), payload)
        for i in bytes.indices {
            XCTAssertThrowsError(try SecureLogCodec.open(Data(bytes.prefix(i)), key: key))
            var damaged = bytes
            damaged[i] ^= 1
            XCTAssertThrowsError(try SecureLogCodec.open(damaged, key: key))
        }
        XCTAssertThrowsError(try SecureLogCodec.open(bytes + Data([0]), key: key))
        XCTAssertThrowsError(try SecureLogCodec.open(bytes, key: Data(repeating: 2, count: 32)))
    }

    func testMalformedJournalFramesFailClosed() throws {
        for tag in UInt8(0)...6 {
            for length in [1, 2, 31, 32, 33, 34, 63, 64, 65, 66] {
                let bytes = Data([tag]) + Data(repeating: 1, count: length - 1)
                let valid = (tag == 1 && length == 1) || ([2, 4].contains(tag) && length == 33)
                    || (tag == 3 && length == 65)
                if valid {
                    XCTAssertEqual(try LogInitialization(bytes: bytes).bytes, bytes)
                } else {
                    XCTAssertThrowsError(try LogInitialization(bytes: bytes))
                }
            }
        }
    }

    func testBothMigrationsRecoverEveryInjectedBoundaryWithoutRecordChanges() throws {
        for version in [1, 2] {
            for fault in 0..<5 {
                let secrets = MemoryLogSecrets()
                var disk = temporaryDisk(secrets: secrets)
                defer { try? FileManager.default.removeItem(at: disk.directory) }
                try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
                let entry = LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 40.25),
                                     timestamp: Date(timeIntervalSinceReferenceDate: version == 2 ? -5.5 : 40.25),
                                     message: "Before migration")
                var record: [String: Any] = ["id": entry.id.uuidString, "createdAt": 40.25, "message": entry.message]
                if version == 2 { record["timestamp"] = -5.5 }
                let source = try JSONSerialization.data(withJSONObject: ["version": version, "entries": [record]])
                try source.write(to: disk.file)
                let replace = disk.replaceFile
                switch fault {
                case 0: secrets.failInsert = .marker
                case 1: secrets.failInsert = .key
                case 2: disk.replaceFile = { _, _ in throw CocoaError(.fileWriteOutOfSpace) }
                case 3: disk.replaceFile = { data, url in
                    try replace(data, url)
                    throw LogError.storageUnavailable
                }
                default: secrets.failFinalize = true
                }
                XCTAssertThrowsError(try disk.load())
                let pending = try Data(contentsOf: disk.file)
                if fault < 3 { XCTAssertEqual(pending, source) }
                else { XCTAssertTrue(pending.starts(with: SecureLogCodec.header)) }
                let key = secrets.items[.key]
                disk.replaceFile = replace
                secrets.failInsert = nil
                secrets.failFinalize = false
                XCTAssertEqual(try disk.load(), [entry])
                let recovered = try Data(contentsOf: disk.file)
                if fault >= 3 { XCTAssertEqual(recovered, pending) }
                if let key { XCTAssertEqual(secrets.items[.key], key) }
                XCTAssertEqual(try disk.load(), [entry])
                XCTAssertEqual(try Data(contentsOf: disk.file), recovered)
                try assertCommitted(disk)
            }
        }
    }

    @MainActor
    func testSupersededExportRetiresAfterEditAndRetainsIndependentIdentity() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(makeDisk: { disk })
        let session = store.sessionID
        try store.add("Before", at: Date(timeIntervalSince1970: 123), session: session)
        let entry = try XCTUnwrap(store.entries.first)
        let file = try store.makeExport(selected: [entry.id], format: .json, session: session)
        defer { store.finishExport(file) }
        try store.edit(entry.id, message: "After\nedit 🎯", timestamp: Date(timeIntervalSince1970: 10), session: session)
        let next = try store.makeExport(selected: [entry.id], format: .json, session: session)
        defer { store.finishExport(next) }
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        store.finishExport(file)
        XCTAssertTrue(store.canHandoffExport(next, session: session))
        let rows = try JSONDecoder().decode([[String: String]].self, from: Data(contentsOf: next.url))
        XCTAssertEqual(rows, [["message": "After edit 🎯", "timestamp": "1970-01-01T00:00:10.000Z"]])
        let saved = try XCTUnwrap(try disk.load().first)
        XCTAssertEqual(saved.id, entry.id)
        XCTAssertEqual(saved.createdAt, entry.createdAt)
        XCTAssertEqual(saved.timestamp, Date(timeIntervalSince1970: 10))
    }

    @MainActor
    func testReadDescriptorDetectsEqualLengthPathReplacement() async throws {
        let file = try ExportFiles.make(entries: [LogEntry(message: "Source")], format: .text)
        defer { file.cleanup() }
        let data = try Data(contentsOf: file.url)
        XCTAssertThrowsError(try PrivateFiles.read(file.url) { handle -> Data in
            try data.write(to: file.url, options: .atomic)
            return try handle.readToEnd() ?? Data()
        })
    }

    @MainActor
    func testProtectedDataChurnRejectsAllPreviousSessions() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        var available = true
        let store = LogStore(dataAvailable: { available }, makeDisk: { disk })
        try store.add("Stable", session: store.sessionID)
        let original = try XCTUnwrap(store.entries.first)
        let previous = try Data(contentsOf: disk.file)
        for i in 0..<12 {
            let old = store.sessionID
            let file = try store.makeExport(selected: [original.id], format: .json, session: old)
            if i % 2 == 0 {
                available = false
                store.reconcileProtectedData()
                XCTAssertTrue(store.entries.isEmpty)
                available = true
            }
            store.reconcileProtectedData(confirmedUnlock: true)
            XCTAssertNotEqual(old, store.sessionID)
            XCTAssertFalse(store.canHandoffExport(file, session: old))
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
            XCTAssertThrowsError(try store.edit(original.id, message: "Obsolete", session: old))
            XCTAssertThrowsError(try store.delete(original.id, session: old))
            XCTAssertThrowsError(try store.add("Obsolete", session: old))
            XCTAssertEqual(store.entries, [original])
            XCTAssertEqual(try Data(contentsOf: disk.file), previous)
        }
    }

    func testCanonicalEquivalentBytesStillRejectStaleWriter() throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let first = LogEntry(message: "café")
        var newer = first
        newer.message = "cafe\u{301}"
        XCTAssertEqual(first, newer)
        XCTAssertFalse(first.message.utf8.elementsEqual(newer.message.utf8))
        try disk.save([first], replacing: [])
        try disk.save([newer], replacing: [first])
        let exact = try Data(contentsOf: disk.file)
        XCTAssertThrowsError(try disk.save([], replacing: [first]))
        XCTAssertEqual(try Data(contentsOf: disk.file), exact)
        let recovered = try XCTUnwrap(try disk.load().first)
        XCTAssertTrue(recovered.message.utf8.elementsEqual(newer.message.utf8))
    }

    func testRepeatedDayGroupingMatchesIndividualCalendarResults() throws {
        for id in ["UTC", "America/Chicago", "Pacific/Apia", "Asia/Kathmandu", "Australia/Lord_Howe"] {
            let zone = try XCTUnwrap(TimeZone(identifier: id))
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = zone
            let rows = [1_325_160_000, 1_710_028_800, 1_730_592_000].flatMap { epoch in
                (-110...110).map { step in
                    LogEntry(createdAt: Date(timeIntervalSince1970: Double(epoch + step * 1800)),
                             message: "Synthetic \(step)")
                }
            }
            let groups = TimelineDay.newestFirst(rows, calendar: calendar, timeZone: zone)
            XCTAssertEqual(groups.flatMap(\.entries), Array(LogEntry.chronological(rows).reversed()))
            XCTAssertEqual(Set(groups.map(\.day)).count, groups.count)
            for group in groups {
                XCTAssertTrue(group.entries.allSatisfy { calendar.startOfDay(for: $0.timestamp) == group.day })
            }
        }
    }

    @MainActor
    func testStoreRejectsExternallyRecommittedIdenticalHistory() async throws {
        // An independent writer can commit a new revision with identical values.
        // A sheet opened on the old revision cannot write through it.
        for exporting in [false, true] {
            let disk = temporaryDisk()
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
            let session = store.sessionID
            try store.add("Synthetic revision", session: session)
            let existing = store.entries
            let id = try XCTUnwrap(existing.first?.id)
            let first = try Data(contentsOf: disk.file)
            try disk.save(existing, replacing: existing)
            let reissued = try Data(contentsOf: disk.file)
            XCTAssertNotEqual(first, reissued)
            if exporting {
                XCTAssertThrowsError(try store.makeExport(selected: [id], format: .text, session: session))
            } else {
                XCTAssertThrowsError(try store.delete(id, session: session))
            }
            XCTAssertTrue(store.loadFailed)
            XCTAssertNotEqual(store.sessionID, session)
            XCTAssertFalse(store.hasRegisteredExports)
            XCTAssertEqual(try Data(contentsOf: disk.file), reissued)
            store.reload()
            XCTAssertEqual(store.entries, existing)
            try assertCommitted(disk)
        }
    }

    @MainActor
    func testStoreReauthenticatesSameFileAfterKeyChange() async throws {
        for action in 0...2 {
            let secrets = MemoryLogSecrets()
            let disk = temporaryDisk(secrets: secrets)
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
            let session = store.sessionID
            try store.add("Fictional", session: session)
            let id = try XCTUnwrap(store.entries.first?.id)
            let cached = try store.makeExport(selected: [id], format: .json, session: session)
            let original = try Data(contentsOf: disk.file)
            var bytes = try XCTUnwrap(secrets.items[.key])
            bytes[0] ^= 1
            secrets.items[.key] = bytes
            switch action {
            case 0: XCTAssertThrowsError(try store.edit(id, message: "Denied", session: session))
            case 1: XCTAssertThrowsError(try store.makeExport(selected: [id], format: .text, session: session))
            default: XCTAssertFalse(store.canHandoffExport(cached, session: session))
            }
            XCTAssertTrue(store.loadFailed)
            XCTAssertNotEqual(store.sessionID, session)
            XCTAssertFalse(FileManager.default.fileExists(atPath: cached.url.path))
            XCTAssertEqual(try Data(contentsOf: disk.file), original)
            try assertCommitted(disk)
        }
    }

    @MainActor
    func testWireEquivalenceAcrossReorderedUnicodeEditsAndDeletes() async throws {
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        let epoch = Date(timeIntervalSinceReferenceDate: 12_345.125)
        let values = ["literal },{ [ ] \\ \" / 🎯", "Cafe\u{301}", "Café", "中文 🪴", "Same", "Same"]
        for (i, message) in values.enumerated() {
            try store.add(message, at: epoch.addingTimeInterval(Double(i / 2)), session: session)
        }
        let ids = store.entries.map(\.id)
        let key = try XCTUnwrap(disk.secrets.read(.key))
        let decomposedID = try XCTUnwrap(store.entries.first { $0.message.utf8.elementsEqual(values[1].utf8) }?.id)
        try store.edit(decomposedID, message: values[2], session: session)
        let edited = try XCTUnwrap(disk.load().first { $0.id == decomposedID })
        XCTAssertTrue(edited.message.utf8.elementsEqual(values[2].utf8))
        for (i, id) in ids.reversed().enumerated() {
            try store.edit(id, message: values[i], timestamp: epoch.addingTimeInterval(-Double(i)), session: session)
            let bytes = try Data(contentsOf: disk.file)
            XCTAssertEqual(try SecureLogCodec.open(bytes, key: key), try LegacyLogCodec.encode(store.entries))
            XCTAssertEqual(try disk.load(), store.entries)
            try assertCommitted(disk)
        }
        for id in ids {
            try store.delete(id, session: session)
            let bytes = try Data(contentsOf: disk.file)
            XCTAssertEqual(try SecureLogCodec.open(bytes, key: key), try LegacyLogCodec.encode(store.entries))
        }
        XCTAssertTrue(try disk.load().isEmpty)
    }

    @MainActor
    func testUnorderedAuthenticatedHistoryCanBeEditedAndReopened() async throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let early = LogEntry(createdAt: Date(timeIntervalSince1970: 100), message: "Early")
        let late = LogEntry(createdAt: Date(timeIntervalSince1970: 200), message: "Late")
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted]
        let body = try encoder.encode([late, early])
        let wire = Data("{\"version\":2,\"entries\":".utf8) + body + Data("}".utf8)
        let key = try XCTUnwrap(secrets.items[.key])
        let sealed = try SecureLogCodec.seal(wire, key: key)
        try sealed.write(to: disk.file)
        secrets.items[.marker] = LogInitialization.committed(SecureLogCodec.digest(sealed)).bytes
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        XCTAssertEqual(store.entries, [early, late])
        try store.edit(early.id, message: "Adjusted", session: store.sessionID)
        XCTAssertEqual(try disk.load(), store.entries)
        XCTAssertEqual(store.entries.last, late)
        XCTAssertEqual(store.entries.first?.id, early.id)
        XCTAssertEqual(store.entries.first?.message, "Adjusted")
        try assertCommitted(disk)
    }

    @MainActor
    func testKeyChangeDuringReplacementCannotPublishAnUnreadableCommit() async throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let write = disk.replaceFile
        _ = try disk.load()
        let realKey = try XCTUnwrap(secrets.items[.key])
        var other = realKey
        other[0] ^= 1
        disk.replaceFile = { data, url in
            try write(data, url)
            secrets.items[.key] = other
        }
        let store = LogStore(dataAvailable: { true }, makeDisk: { disk })
        let session = store.sessionID
        XCTAssertThrowsError(try store.add("Synthetic interruption", session: session)) { error in
            guard case LogError.commitUncertain = error else { return XCTFail("Expected uncertainty") }
        }
        XCTAssertTrue(store.loadFailed)
        XCTAssertTrue(store.entries.isEmpty)
        XCTAssertNotEqual(store.sessionID, session)
        XCTAssertThrowsError(try disk.load())
        secrets.items[.key] = realKey
        store.reload()
        XCTAssertEqual(store.entries.map(\.message), ["Synthetic interruption"])
        try assertCommitted(disk)
    }

    func testMigrationDetectsDifferentAuthenticatedReplacementBytes() throws {
        let secrets = MemoryLogSecrets()
        var disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        let original = [LogEntry(message: "Synthetic migration")]
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        try LegacyLogCodec.encode(original).write(to: disk.file)
        let write = disk.replaceFile
        disk.replaceFile = { data, url in
            let key = try XCTUnwrap(secrets.items[.key])
            let same = try SecureLogCodec.open(data, key: key)
            let resealed = try SecureLogCodec.seal(same, key: key)
            XCTAssertNotEqual(resealed, data)
            try write(resealed, url)
        }
        XCTAssertThrowsError(try disk.load()) { issue in
            guard case LogError.commitUncertain = issue else { return XCTFail("Expected uncertainty") }
        }
        // A fresh open can use the journal's exact pending payload digest.
        let installed = try Data(contentsOf: disk.file)
        disk.replaceFile = write
        XCTAssertEqual(try disk.load(), original)
        XCTAssertEqual(try Data(contentsOf: disk.file), installed)
        try assertCommitted(disk)
    }

    func testWriteReadbackChecksLateBytesAcrossMultipleChunks() throws {
        var disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try disk.load()
        let text = String(repeating: "🪴", count: 275)
        let rows = (0..<960).map { LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: Double($0)), message: text) }
        try disk.save(rows, replacing: [])
        let before = try Data(contentsOf: disk.file)
        XCTAssertGreaterThan(before.count, 1_048_576)
        let write = disk.replaceFile
        disk.replaceFile = { data, url in
            var damaged = data
            damaged[damaged.count - 2] ^= 1
            try write(damaged, url)
        }
        XCTAssertThrowsError(try disk.save(rows + [LogEntry(message: "Append")], replacing: rows)) { issue in
            guard case LogError.commitUncertain = issue else { return XCTFail("Missed late change") }
        }
        XCTAssertThrowsError(try disk.load())
        try before.write(to: disk.file, options: .atomic)
        XCTAssertEqual(try disk.load(), rows)
        try assertCommitted(disk)
    }

    @MainActor
    func testExportUsesProlepticUTCDatesAndFourDigitBoundaryYears() async throws {
        let first = Date(timeIntervalSinceReferenceDate: -63_113_904_000)
        let last = Date(timeIntervalSinceReferenceDate: Double(252_423_993_600).nextDown)
        let rows = [LogEntry(createdAt: last, message: "Late"), LogEntry(createdAt: first, message: "Early")]
        let early = "0001-01-01T00:00:00.000Z"
        let late = "9999-12-31T23:59:59.999Z"
        XCTAssertTrue(Timestamp.isRepresentable(first) && Timestamp.isRepresentable(last))
        XCTAssertEqual(Timestamp.export(first), early)
        XCTAssertEqual(Timestamp.export(last), late)
        for format in [ExportFormat.markdown, .json, .text] {
            let text = String(decoding: try Exporter.data(for: rows, format: format), as: UTF8.self)
            XCTAssertTrue(text.contains(early) && text.contains(late))
        }
        XCTAssertEqual(try LegacyLogCodec.decode(LegacyLogCodec.encode(rows)), rows.reversed().map { $0 })
    }

    func testMidnightRollbackKeepsDistinctRunsInEventOrder() throws {
        let zone = try XCTUnwrap(TimeZone(identifier: "America/St_Johns"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let times = ["03:35:00", "03:00:00", "02:30:30", "02:29:52"]
        let rows = try times.map { time in
            LogEntry(createdAt: try XCTUnwrap(ISO8601DateFormatter().date(from: "2009-11-01T" + time + "Z")),
                     message: "Synthetic")
        }
        XCTAssertEqual(rows.map { calendar.component(.day, from: $0.timestamp) }, [1, 31, 1, 31])
        for entries in [rows, Array(rows[1...2])] {
            let groups = TimelineDay.newestFirst(entries.reversed(), calendar: calendar, timeZone: zone)
            XCTAssertEqual(groups.flatMap(\.entries), entries)
            XCTAssertEqual(groups.map(\.day), entries.map { calendar.startOfDay(for: $0.timestamp) })
            XCTAssertEqual(Set(groups.map(\.id)).count, entries.count)
            XCTAssertEqual(LogEntry.chronological(entries), Array(entries.reversed()))
        }
    }

    func testBoundedCodecPreservesWireBytesAndRejectsCrossBatchSplices() throws {
        struct Envelope: Encodable { let entries: [LogEntry]; let version: Int }
        let message = String(repeating: "a", count: 242) + "☀️/{}],\""
        let rows = (0..<4100).map { i in
            LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: Double(i) + 0.125), message: message)
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let original = try encoder.encode(Envelope(entries: rows, version: 2))
        XCTAssertGreaterThan(original.count, 1024 * 1024)
        XCTAssertEqual(try LegacyLogCodec.encode(rows.reversed()), original)
        XCTAssertEqual(try LegacyLogCodec.decode(original, allowV1: false), rows)
        var wire = try rows.map { try encoder.encode($0) }
        let offset = "{\"entries\":[".utf8.count + wire.prefix(2048).reduce(0) { $0 + $1.count + 1 } - 1
        XCTAssertEqual(original[offset], 44)
        for replacement in ["", ":", ",,", ",null,", "],[", ",[]," ] {
            var malformed = original
            malformed.replaceSubrange(offset...offset, with: replacement.utf8)
            XCTAssertThrowsError(try LegacyLogCodec.decode(malformed))
        }
        var spaced = original
        spaced.replaceSubrange(offset...offset, with: " ,\n ".utf8)
        XCTAssertEqual(try LegacyLogCodec.decode(spaced), rows)
        let escaped = String(decoding: spaced, as: UTF8.self)
            .replacingOccurrences(of: "{\"entries\":[", with: " { \"entr\\u0069es\" : [\n")
            .replacingOccurrences(of: "],\"version\":2}", with: "\n], \"ver\\u0073ion\" : 2 } ")
        XCTAssertEqual(try LegacyLogCodec.decode(Data(escaped.utf8)), rows)
        for bad in [escaped.replacingOccurrences(of: "[\n{", with: "[null,{"),
                    escaped.replacingOccurrences(of: "\n],", with: ",null],"),
                    escaped.replacingOccurrences(of: " : 2 } ", with: " : 1 } "),
                    escaped.replacingOccurrences(of: " : 2 } ", with: " : 2, \"version\":2 } ")] {
            XCTAssertNotEqual(bad, escaped)
            XCTAssertThrowsError(try LegacyLogCodec.decode(Data(bad.utf8)))
        }
        wire[2048] = wire[0]
        var duplicate = Data("{\"version\":2,\"entries\":[".utf8)
        duplicate.append(contentsOf: wire.joined(separator: [44]))
        duplicate.append(contentsOf: "]}".utf8)
        XCTAssertThrowsError(try LegacyLogCodec.decode(duplicate))
    }

    func testLargeLegacyPendingMarkerReusesOriginalCanonicalPayload() throws {
        struct Legacy: Encodable { let id: UUID; let createdAt: Date; let message: String }
        struct Canonical: Encodable { let entries: [LogEntry]; let version: Int }
        let rows = (0..<4200).map { i in
            LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: Double(i) - 10.75),
                     message: String(repeating: "z", count: 226))
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let expected = try encoder.encode(Canonical(entries: rows, version: 2))
        let legacy = try encoder.encode(rows.reversed().map {
            Legacy(id: $0.id, createdAt: $0.createdAt, message: $0.message)
        })
        XCTAssertGreaterThan(legacy.count, 1024 * 1024)
        for source in [Data("{\"version\":1,\"entries\":".utf8) + legacy + Data("}".utf8),
                       Data("{\"entries\":".utf8) + legacy + Data(",\"version\":1}".utf8)] {
            XCTAssertThrowsError(try LegacyLogCodec.decode(source, allowV1: false))
            let secrets = MemoryLogSecrets()
            let disk = temporaryDisk(secrets: secrets)
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
            try source.write(to: disk.file)
            let marker = LogInitialization.legacy(SecureLogCodec.digest(source), SecureLogCodec.digest(expected))
            try secrets.insert(marker.bytes, for: .marker)
            XCTAssertEqual(try disk.load(), rows)
            let key = try XCTUnwrap(secrets.items[.key])
            XCTAssertEqual(try SecureLogCodec.open(Data(contentsOf: disk.file), key: key), expected)
            try assertCommitted(disk)
        }
    }

    @MainActor
    func testWorkerExportPreservesJSONAcrossBatchAndRejectsRevisionDrift() async throws {
        struct Record: Encodable { let message: String; let timestamp: String }
        let slots = WorkerSlots(folder: temporaryDisk().directory)
        defer { try? FileManager.default.removeItem(at: slots.folder) }
        let rows = (0..<2050).map { i in
            LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: Double(i)), message: "Synthetic / ☀️ \(i)")
        }
        let disk = slots.disk()
        try disk.save(rows, replacing: disk.load())
        let store = LogStore(dataAvailable: { true }, workerDisk: { slots.disk() })
        try await waitForWorker { !store.isLoading }
        let session = store.sessionID
        let selected = Set(rows.map(\.id))
        let file = try await store.prepareExport(selected: selected, format: .json, session: session)
        defer { store.finishExport(file) }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let formatter = Timestamp.exportFormatter()
        let expected = try encoder.encode(rows.map {
            Record(message: $0.message, timestamp: Timestamp.export($0.timestamp, using: formatter))
        })
        XCTAssertEqual(try Data(contentsOf: file.url), expected)
        XCTAssertTrue(store.canHandoffExport(file, session: session))
        try disk.save(Array(rows.dropLast()), replacing: rows)
        do {
            _ = try await store.prepareExport(selected: selected, format: .text, session: session)
            XCTFail("Shared stale data")
        } catch {}
        XCTAssertFalse(store.canHandoffExport(file, session: session))
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertTrue(store.loadFailed)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
    }

    @MainActor
    func testWorkerExportCannotPublishAcrossLockOrCancellation() async throws {
        for cause in ["cancel", "scene", "lock"] {
            let lock = cause == "lock"
            let slots = WorkerSlots(folder: temporaryDisk().directory)
            defer { try? FileManager.default.removeItem(at: slots.folder) }
            let armed = DispatchSemaphore(value: 0)
            let entered = DispatchSemaphore(value: 0)
            let resume = DispatchSemaphore(value: 0)
            let store = LogStore(dataAvailable: { true }, workerDisk: {
                if armed.wait(timeout: .now()) == .success {
                    entered.signal()
                    guard resume.wait(timeout: .now() + 8) == .success else { throw LogError.unavailable }
                }
                return slots.disk()
            })
            try await waitForWorker { !store.isLoading }
            try await change(.add("Synthetic", Date(timeIntervalSinceReferenceDate: 1)), store: store)
            let session = store.sessionID
            let selected = Set(store.entries.map(\.id))
            armed.signal()
            let pending = Task { @MainActor in
                try await store.prepareExport(selected: selected, format: .markdown, session: session)
            }
            try await waitForWorker { entered.wait(timeout: .now()) == .success }
            if lock { store.protectedDataWillBecomeUnavailable() }
            else if cause == "scene" { store.cancelPreparation() }
            else { pending.cancel() }
            resume.signal()
            do {
                let file = try await pending.value
                store.finishExport(file)
                XCTFail("Late export")
            } catch {}
            XCTAssertFalse(store.hasRegisteredExports)
            XCTAssertEqual(store.protectedDataLocked, lock)
            XCTAssertEqual(store.entries.isEmpty, lock)
            if !lock {
                let file = try await store.prepareExport(selected: selected, format: .text, session: session)
                XCTAssertTrue(store.canHandoffExport(file, session: session))
                store.finishExport(file)
            }
        }
    }

    @MainActor
    func testWorkerPublicationFailureLatchesMissedProtectedDataLoss() async throws {
        let slots = WorkerSlots(folder: temporaryDisk().directory)
        defer { try? FileManager.default.removeItem(at: slots.folder) }
        var available = true
        var partial: ShareFile?
        let store = LogStore(dataAvailable: { available }, workerDisk: { slots.disk() }, publishExport: {
            bytes, digest, format, queue in
            let file = try ExportFiles.publish(bytes, digest: digest, format: format, onCleanupFailure: queue)
            partial = file
            queue(file)
            available = false
            throw LogError.writeFailed
        })
        try await waitForWorker { !store.isLoading }
        try await change(.add("Synthetic", Date(timeIntervalSinceReferenceDate: 1)), store: store)
        let old = store.sessionID
        let selected = Set(store.entries.map(\.id))
        let previous = try store.makeExport(selected: selected, format: .text, session: old)
        do {
            _ = try await store.prepareExport(selected: selected, format: .json, session: old)
            XCTFail("Export after failed publication")
        } catch LogError.protectedDataLocked {}
        XCTAssertNotEqual(store.sessionID, old)
        XCTAssertTrue(store.protectedDataLocked && store.entries.isEmpty)
        XCTAssertFalse(store.hasRegisteredExports)
        for file in [previous, try XCTUnwrap(partial)] {
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        }
    }

    @MainActor
    func testWorkerCancellationCannotDiscardKnownIntegrityFailure() async throws {
        try await verifyCancelledFailure(scene: false)
        try await verifyCancelledFailure(scene: true)
    }

    @MainActor
    private func verifyCancelledFailure(scene: Bool) async throws {
        let slots = WorkerSlots(folder: temporaryDisk().directory)
        defer { try? FileManager.default.removeItem(at: slots.folder) }
        let armed = DispatchSemaphore(value: 0)
        let entered = DispatchSemaphore(value: 0)
        let resume = DispatchSemaphore(value: 0)
        let pauseMutation = DispatchSemaphore(value: 0)
        let resumeMutation = DispatchSemaphore(value: 0)
        let store = LogStore(dataAvailable: { true }, workerDisk: {
            if armed.wait(timeout: .now()) == .success {
                entered.signal()
                guard resume.wait(timeout: .now() + 8) == .success else { throw LogError.unavailable }
                throw LogError.inconsistentStore
            }
            if pauseMutation.wait(timeout: .now()) == .success {
                guard resumeMutation.wait(timeout: .now() + 8) == .success else { throw LogError.unavailable }
            }
            return slots.disk()
        })
        try await waitForWorker { !store.isLoading }
        try await change(.add("Synthetic", Date(timeIntervalSinceReferenceDate: 1)), store: store)
        let old = store.sessionID
        let selected = Set(store.entries.map(\.id))
        let file = try store.makeExport(selected: selected, format: .text, session: old)
        armed.signal()
        let pending = Task { @MainActor in
            try await store.prepareExport(selected: selected, format: .text, session: old)
        }
        try await waitForWorker { entered.wait(timeout: .now()) == .success }
        var mutation: Result<Void, Error>?
        if scene {
            store.cancelPreparation()
            pauseMutation.signal()
            store.submit(.add("Must not start", Date(timeIntervalSinceReferenceDate: 2)), session: old) {
                mutation = $0
            }
            XCTAssertFalse(store.isSaving)
        } else {
            pending.cancel()
        }
        resume.signal()
        do {
            _ = try await pending.value
            XCTFail("Published after cancelled integrity failure")
        } catch LogError.inconsistentStore {}
        resumeMutation.signal()
        if scene {
            try await waitForWorker { mutation != nil }
            guard case .failure(LogError.unavailable)? = mutation else {
                XCTFail("A cancelled verifier must keep the reservation until it rejoins")
                XCTAssertFalse(store.isSaving)
                store.reload()
                XCTAssertTrue(store.isLoading)
                return
            }
        }
        XCTAssertFalse(store.isSaving)
        XCTAssertTrue(store.loadFailed)
        XCTAssertNotEqual(store.sessionID, old)
        XCTAssertFalse(store.hasRegisteredExports)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        store.reload()
        try await waitForWorker { !store.isLoading }
        XCTAssertFalse(store.loadFailed)
        XCTAssertEqual(store.entries.map(\.message), ["Synthetic"])
    }

    // File-backed synthetic slots allow separate disk instances in a worker
    // test. No contact with an installed app or the user's Keychain.
    private struct WorkerSlots: LogSecrets, Sendable {
        let folder: URL
        var entered: DispatchSemaphore?
        var resume: DispatchSemaphore?
        var pauseInitialMarker = false

        func read(_ item: LogSecret) throws -> Data? {
            let file = folder.appendingPathComponent(item.rawValue)
            guard FileManager.default.fileExists(atPath: file.path) else { return nil }
            return try Data(contentsOf: file)
        }
        func insert(_ data: Data, for item: LogSecret) throws {
            guard try read(item) == nil else { throw LogError.inconsistentStore }
            try data.write(to: folder.appendingPathComponent(item.rawValue), options: [.atomic, .completeFileProtection])
            if item == .marker, pauseInitialMarker, let entered, let resume {
                entered.signal()
                guard resume.wait(timeout: .now() + 8) == .success else { throw LogError.commitUncertain }
            }
        }
        func replaceMarker(_ next: LogInitialization, replacing previous: LogInitialization) throws {
            guard try read(.marker) == previous.bytes else { throw LogError.inconsistentStore }
            try next.bytes.write(to: folder.appendingPathComponent(LogSecret.marker.rawValue),
                                 options: [.atomic, .completeFileProtection])
            if case .writing = next, let entered, let resume {
                entered.signal()
                guard resume.wait(timeout: .now() + 8) == .success else { throw LogError.commitUncertain }
            }
        }
        func disk() -> LogDisk {
            LogDisk(directory: folder, excludeFromBackup: false, secrets: self)
        }
    }

    @MainActor
    private func waitForWorker(_ ready: () -> Bool) async throws {
        for _ in 0..<3000 {
            if ready() { return }
            try await Task.sleep(nanoseconds: 1_000_000)
        }
        throw LogError.unavailable
    }

    @MainActor
    private func change(_ action: LogChange, store: LogStore) async throws {
        try await withCheckedThrowingContinuation { continuation in
            store.submit(action, session: store.sessionID) { result in continuation.resume(with: result) }
        }
    }

    @MainActor
    func testWorkerRejectsSupersededEditAndDeleteWithinSession() async throws {
        let slots = WorkerSlots(folder: temporaryDisk().directory)
        defer { try? FileManager.default.removeItem(at: slots.folder) }
        let store = LogStore(dataAvailable: { true }, workerDisk: { slots.disk() })
        try await waitForWorker { !store.isLoading }
        XCTAssertFalse(store.loadFailed)
        let session = store.sessionID
        try await change(.add("Original", Date(timeIntervalSinceReferenceDate: 10)), store: store)
        let captured = try XCTUnwrap(store.entries.first)
        let corrected = Date(timeIntervalSinceReferenceDate: 20)
        try await change(.edit(captured.id, captured.message, corrected, expected: captured), store: store)
        let persisted = try Data(contentsOf: slots.disk().file)
        let stale = [LogChange.edit(captured.id, "Outdated", nil, expected: captured),
                     .delete(captured.id, expected: captured)]
        for attempt in stale {
            do {
                try await change(attempt, store: store)
                XCTFail("Superseded row accepted")
            } catch LogError.staleEntry {}
            XCTAssertEqual(store.sessionID, session)
            XCTAssertEqual(try Data(contentsOf: slots.disk().file), persisted)
        }
        let latest = try XCTUnwrap(store.entries.first)
        try await change(.edit(latest.id, "Updated", nil, expected: latest), store: store)
        XCTAssertEqual(try slots.disk().load().first?.timestamp, corrected)
        XCTAssertEqual(store.entries.first?.createdAt, captured.createdAt)
        try await change(.delete(latest.id, expected: store.entries.first), store: store)
        XCTAssertTrue(try slots.disk().load().isEmpty)
    }

    @MainActor
    private func checkInitialJournalCancellation(migrating: Bool) async throws {
        let entered = DispatchSemaphore(value: 0)
        let resume = DispatchSemaphore(value: 0)
        let slots = WorkerSlots(folder: temporaryDisk().directory, entered: entered,
                                resume: resume, pauseInitialMarker: true)
        defer { resume.signal(); try? FileManager.default.removeItem(at: slots.folder) }
        let rows = migrating ? [LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: 12),
                                         message: "Synthetic")] : []
        let payload = try LegacyLogCodec.encode(rows)
        if migrating {
            try FileManager.default.createDirectory(at: slots.folder, withIntermediateDirectories: true)
            try payload.write(to: slots.disk().file, options: [.atomic, .completeFileProtection])
        }
        // Same cancellation signal as the will-lock handler. Join the
        // worker before inspecting the pending transaction or reopening.
        let opening = Task.detached { try slots.disk().load() }
        try await waitForWorker { entered.wait(timeout: .now()) == .success }
        opening.cancel()
        resume.signal()
        do {
            _ = try await opening.value
            XCTFail("Cancelled initial journal completed")
        } catch is CancellationError {}
        let digest = SecureLogCodec.digest(payload)
        let pending: LogInitialization = migrating ? .legacy(digest, digest) : .fresh(digest)
        XCTAssertEqual(try slots.read(.marker), pending.bytes)
        XCTAssertNil(try slots.read(.key))
        if migrating {
            XCTAssertEqual(try Data(contentsOf: slots.disk().file), payload)
        } else {
            XCTAssertFalse(FileManager.default.fileExists(atPath: slots.disk().file.path))
        }
        XCTAssertEqual(try slots.disk().load(), rows)
        try assertCommitted(slots.disk())
        XCTAssertEqual(try slots.disk().load(), rows)
    }

    @MainActor
    func testWorkerLockDuringJournalCancelsBeforeReplacement() async throws {
        try await checkInitialJournalCancellation(migrating: false)
        try await checkInitialJournalCancellation(migrating: true)
        let entered = DispatchSemaphore(value: 0)
        let resume = DispatchSemaphore(value: 0)
        let slots = WorkerSlots(folder: temporaryDisk().directory, entered: entered, resume: resume)
        defer { resume.signal(); try? FileManager.default.removeItem(at: slots.folder) }
        let store = LogStore(dataAvailable: { true }, workerDisk: { slots.disk() })
        try await waitForWorker { !store.isLoading }
        let original = try Data(contentsOf: slots.disk().file)
        let session = store.sessionID
        var completion: Result<Void, Error>?
        store.submit(.add("Interrupted", Date()), session: session) { completion = $0 }
        XCTAssertTrue(store.isSaving)
        try await waitForWorker { entered.wait(timeout: .now()) == .success }
        var duplicate: Result<Void, Error>?
        store.submit(.add("Duplicate", Date()), session: session) { duplicate = $0 }
        let rejected = try XCTUnwrap(duplicate)
        XCTAssertThrowsError(try rejected.get())
        XCTAssertEqual(try Data(contentsOf: slots.disk().file), original)
        store.protectedDataWillBecomeUnavailable()
        XCTAssertTrue(store.protectedDataLocked)
        XCTAssertFalse(store.isSaving)
        XCTAssertNotEqual(store.sessionID, session)
        resume.signal()
        store.reconcileProtectedData(confirmedUnlock: true)
        try await waitForWorker { completion != nil && !store.isLoading }
        let result = try XCTUnwrap(completion)
        XCTAssertThrowsError(try result.get())
        XCTAssertFalse(store.loadFailed)
        XCTAssertTrue(store.entries.isEmpty)
        XCTAssertEqual(try Data(contentsOf: slots.disk().file), original)
        try assertCommitted(slots.disk())
    }

    @MainActor
    func testWorkerReloadProtectsNewSessionFromLateCompletion() async throws {
        let slots = WorkerSlots(folder: temporaryDisk().directory)
        defer { try? FileManager.default.removeItem(at: slots.folder) }
        let store = LogStore(dataAvailable: { true }, workerDisk: { slots.disk() })
        let first = store.sessionID
        XCTAssertTrue(store.isLoading)
        store.protectedDataWillBecomeUnavailable()
        store.reconcileProtectedData(confirmedUnlock: true)
        try await waitForWorker { !store.isLoading }
        XCTAssertFalse(store.loadFailed)
        XCTAssertNotEqual(first, store.sessionID)
        try await change(.add("Current", Date()), store: store)
        XCTAssertEqual(try slots.disk().load(), store.entries)
        XCTAssertEqual(store.entries.map(\.message), ["Current"])
    }

    @MainActor
    func testNativeReopenTimelineAndWriteMetrics() async throws {
        let record = FailureRecord(self, .metrics)
#if TIMETRACE_R10 && targetEnvironment(simulator)
        record.calibrate()
#endif
        defer { record.attach() }
        // Separate simulator metrics from Linux adapter timings. The fixture
        // uses platform file I/O and CryptoKit with isolated memory secrets.
        let disk = temporaryDisk()
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        _ = try checkedStep(record, "warm_open") { try disk.load() }
        let original = (0..<1_000).map { i in
            LogEntry(createdAt: Date(timeIntervalSinceReferenceDate: Double(i * 600)),
                     message: "Synthetic \(i) 🎯")
        }
        try checkedStep(record, "warm_seed") { try disk.save(original, replacing: []) }
        let zone = try record.check("warm_zone") {
            try XCTUnwrap(TimeZone(identifier: "America/Chicago"), "TT8_warm_zone")
        }
        let calendar = Calendar(identifier: .gregorian)
        let options = XCTMeasureOptions()
        options.iterationCount = 3
        measure(metrics: [XCTClockMetric(), XCTMemoryMetric()], options: options) {
            do {
                let entries = try checkedStep(record, "warm_read") { try disk.load() }
                record.assertion("warm_records") {
                    XCTAssertEqual(entries, original, "TT8_warm_records")
                }
                let groups = TimelineDay.newestFirst(entries, calendar: calendar, timeZone: zone)
                record.assertion("warm_order") {
                    XCTAssertEqual(groups.flatMap(\.entries), Array(original.reversed()), "TT8_warm_order")
                }
                try checkedStep(record, "warm_write") { try disk.save(entries, replacing: entries) }
            } catch {
                record.note("warm_workload")
                XCTFail("Authenticated workload did not complete - TT8_warm_workload")
            }
        }
        try record.check("warm_reload") {
            XCTAssertEqual(try disk.load(), original, "TT8_warm_reload")
        }
        try checkedStep(record, "warm_marker") { try assertCommitted(disk, diagnostic: "TT8_warm_marker") }
        try checkNoninteractiveSecrets(record)
        try collectHistoryMetrics(record)
    }

    // Read only disposable simulator items. Confirm both attributes and
    // failure on a valid Keychain item with the wrong protection class.
    private func checkNoninteractiveSecrets(_ record: FailureRecord) throws {
        let secrets = KeychainLogSecrets(service: "org.example.MomentLine.tests." + UUID().uuidString)
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: secrets.service, kSecAttrAccount as String: LogSecret.key.rawValue,
            kSecAttrSynchronizable as String: false]
        let bytes = Data(repeating: 3, count: 32)
        let observed = ObservedKeychain(secrets, record: record)
        try observed.insert(bytes, for: .key)
        defer {
            let status = SecItemDelete(query as CFDictionary)
            if status != errSecSuccess { record.note("delete_\(securityCategory(status))") }
            XCTAssertEqual(status, errSecSuccess, "TT8_delete_\(securityCategory(status))")
        }
        let context = LAContext()
        context.interactionNotAllowed = true
        var request = query
        request[kSecReturnAttributes as String] = true
        request[kSecUseAuthenticationContext as String] = context
        var result: CFTypeRef?
        let copy = SecItemCopyMatching(request as CFDictionary, &result)
        if copy != errSecSuccess { record.note("attributes_\(securityCategory(copy))") }
        XCTAssertEqual(copy, errSecSuccess, "TT8_attributes_\(securityCategory(copy))")
        let attributes = try record.check("attribute_shape") {
            try XCTUnwrap(result as? [String: Any], "TT8_attribute_shape")
        }
        record.assertion("service") {
            XCTAssertEqual(attributes[kSecAttrService as String] as? String, secrets.service, "TT8_service")
        }
        record.assertion("account") {
            XCTAssertEqual(attributes[kSecAttrAccount as String] as? String, LogSecret.key.rawValue, "TT8_account")
        }
        record.assertion("accessible") {
            XCTAssertEqual(attributes[kSecAttrAccessible as String] as? String,
                           kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String, "TT8_accessible")
        }
        record.assertion("sync") {
            XCTAssertFalse(attributes[kSecAttrSynchronizable as String] as? Bool ?? false, "TT8_sync")
        }
        if let flag = attributes[kSecAttrSynchronizable as String] {
            record.assertion("sync_type") {
                XCTAssertTrue(flag is Bool, "TT8_sync_type")
            }
        }
        try record.check("readback") {
            XCTAssertEqual(try observed.read(.key), bytes, "TT8_readback")
        }
        let wrong = [kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        let update = SecItemUpdate(query as CFDictionary, wrong as CFDictionary)
        if update != errSecSuccess { record.note("update_\(securityCategory(update))") }
        XCTAssertEqual(update, errSecSuccess, "TT8_update_\(securityCategory(update))")
        // Prove which class was installed before accepting invalidKey as the rejection.
        var changed: CFTypeRef?
        let reread = SecItemCopyMatching(request as CFDictionary, &changed)
        if reread != errSecSuccess { record.note("reread_\(securityCategory(reread))") }
        XCTAssertEqual(reread, errSecSuccess, "TT8_reread_\(securityCategory(reread))")
        record.assertion("wrong_class_fixture") {
            XCTAssertEqual((changed as? [String: Any])?[kSecAttrAccessible as String] as? String,
                           kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly as String, "TT8_wrong_class_fixture")
        }
        try record.check("wrong_class_accepted") {
            XCTAssertThrowsError(try secrets.read(.key), "TT8_wrong_class_accepted") { error in
                guard case LogError.invalidKey = error else {
                    record.note("wrong_class_error")
                    return XCTFail("Wrong rejection - TT8_wrong_class_error")
                }
            }
        }
    }

    @MainActor
    private func collectHistoryMetrics(_ record: FailureRecord) throws {
        // Darwin reports ru_maxrss in bytes. This is the process high-water
        // mark, including earlier tests, not an allocation delta for one call.
        func peakBytes() throws -> Int64 {
            var usage = rusage()
            guard getrusage(RUSAGE_SELF, &usage) == 0, usage.ru_maxrss > 0 else {
                record.note("peak")
                XCTFail("TT8_peak")
                throw LogError.unavailable
            }
            return Int64(usage.ru_maxrss)
        }
        var peaks = ["baseline": try peakBytes()]
        var samples: [String: [String: Double]] = [:]
        for count in [1_000, 10_000, 20_000] {
            let disk = temporaryDisk()
            defer { try? FileManager.default.removeItem(at: disk.directory) }
            try record.check("history_empty") {
                XCTAssertEqual(try disk.load(), [], "TT8_history_empty")
            }
            let rows = (0..<count).map { i in
                LogEntry(createdAt: Date(timeIntervalSince1970: Double(1_710_000_000 + (i / 2) * 121)),
                         message: "Synthetic \(i) " + String(repeating: "café 🎯 ", count: 6) + "end")
            }
            let original = LogEntry.chronological(rows)
            try checkedStep(record, "history_seed") { try disk.save(original, replacing: []) }
            var times: [String: Double] = [:]
            func timed<T>(_ name: String, _ body: () throws -> T) rethrows -> T {
                record.assertion("main_thread") {
                    XCTAssertTrue(Thread.isMainThread, "TT8_main_thread")
                }
                let start = ProcessInfo.processInfo.systemUptime
                let result: T
                do { result = try body() }
                catch {
                    record.note("history_\(name)")
                    XCTFail("TT8_history_\(name)")
                    throw error
                }
                let elapsed = (ProcessInfo.processInfo.systemUptime - start) * 1000
                record.assertion("elapsed") {
                    XCTAssertGreaterThan(elapsed, 0, "TT8_elapsed")
                }
                times[name] = elapsed
                return result
            }
            let store = timed("reopen") { LogStore(dataAvailable: { true }, makeDisk: { disk }) }
            record.assertion("history_reopen") {
                XCTAssertEqual(store.entries, original, "TT8_history_reopen")
            }
            let zone = try record.check("history_zone") {
                try XCTUnwrap(TimeZone(identifier: "America/Chicago"), "TT8_history_zone")
            }
            let groups = timed("calendar") {
                TimelineDay.newestFirst(store.entries, calendar: Calendar(identifier: .gregorian), timeZone: zone)
            }
            record.assertion("history_order") {
                XCTAssertEqual(groups.flatMap(\.entries), Array(original.reversed()), "TT8_history_order")
            }
            let session = store.sessionID
            try timed("saveOne") {
                try store.add("One more", at: Date(timeIntervalSince1970: 1_800_000_000), session: session)
            }
            let added = try record.check("added_present") {
                try XCTUnwrap(store.entries.last, "TT8_added_present")
            }
            record.assertion("added_message") {
                XCTAssertEqual(added.message, "One more", "TT8_added_message")
            }
            try timed("editOne") {
                try store.edit(added.id, message: "Adjusted", timestamp: Date(timeIntervalSince1970: 0),
                               session: session)
            }
            record.assertion("edit_order") {
                XCTAssertEqual(store.entries.first?.id, added.id, "TT8_edit_order")
            }
            try timed("deleteOne") { try store.delete(added.id, session: session) }
            record.assertion("delete_records") {
                XCTAssertEqual(store.entries, original, "TT8_delete_records")
            }
            try record.check("history_reload") {
                XCTAssertEqual(try disk.load(), original, "TT8_history_reload")
            }
            try checkedStep(record, "history_marker") { try assertCommitted(disk, diagnostic: "TT8_history_marker") }
            let selected = Set(original.prefix(10).map(\.id))
            let file = try timed("selected10") {
                try store.makeExport(selected: selected, format: .json, session: session)
            }
            let accepted = timed("handoff10") { store.canHandoffExport(file, session: session) }
            store.finishExport(file)
            record.assertion("handoff") {
                XCTAssertTrue(accepted, "TT8_handoff")
            }
            record.assertion("export_cleanup") {
                XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path), "TT8_export_cleanup")
            }
            samples[String(count)] = times
            peaks[String(count)] = try peakBytes()
        }
        let attachment = XCTAttachment(data: try checkedStep(record, "timing_encode") { try JSONEncoder().encode(samples) }, uniformTypeIdentifier: "public.json")
        attachment.name = "TimeTraceHistoryMilliseconds"
        attachment.lifetime = .keepAlways
        add(attachment)
        let memory = XCTAttachment(data: try checkedStep(record, "peak_encode") { try JSONEncoder().encode(peaks) }, uniformTypeIdentifier: "public.json")
        memory.name = "TimeTraceHistoryPeakRSSBytes"
        memory.lifetime = .keepAlways
        add(memory)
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

// Test target only. The production adapter decides every result. A probe
// describes a separate call on a disposable item, never a recovered status.
private func securityCategory(_ status: OSStatus) -> String {
    switch status {
    case errSecSuccess: return "ok"
    case errSecMissingEntitlement: return "entitlement"
    case errSecInteractionNotAllowed: return "interaction"
    case errSecNotAvailable: return "unavailable"
    case errSecAuthFailed: return "auth"
    case errSecParam: return "parameter"
    case errSecItemNotFound: return "absent"
    case errSecDuplicateItem: return "duplicate"
    default: return "other"
    }
}

private final class ObservedKeychain: LogSecrets {
    private let real: KeychainLogSecrets
    private var recorded = false

    private let record: FailureRecord

    init(_ real: KeychainLogSecrets, record: FailureRecord) {
        self.real = real
        self.record = record
    }

    func read(_ item: LogSecret) throws -> Data? {
        try observe(item == .key ? "read_key" : "read_marker", item) { try real.read(item) }
    }

    func insert(_ data: Data, for item: LogSecret) throws {
        try observe(item == .key ? "insert_key" : "insert_marker", item) {
            try real.insert(data, for: item)
        }
    }

    func replaceMarker(_ next: LogInitialization, replacing previous: LogInitialization) throws {
        try observe("replace_marker", .marker) { try real.replaceMarker(next, replacing: previous) }
    }

    private func observe<T>(_ point: String, _ item: LogSecret, _ operation: () throws -> T) rethrows -> T {
        do { return try operation() }
        catch {
            if !recorded {
                recorded = true
                let reason: String
                switch error {
                case LogError.invalidKey: reason = "invalid"
                case LogError.inconsistentStore: reason = "inconsistent"
                case LogError.keyUnavailable where point != "replace_marker":
                    reason = "probe_" + probe(item, insert: point.hasPrefix("insert_"))
                case LogError.keyUnavailable: reason = "unavailable"
                default: reason = "other"
                }
                record.note("\(point)_\(reason)")
                XCTFail("TT8_\(point)_\(reason)")
            }
            throw error
        }
    }

    private func probe(_ item: LogSecret, insert: Bool) -> String {
        // An independent, non-synchronizing test namespace. Never repeat or
        // update the production operation, and never read the real test value.
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "org.example.MomentLine.tests." + UUID().uuidString,
            kSecAttrAccount as String: item.rawValue, kSecAttrSynchronizable as String: false
        ]
        var request = query
        if insert {
            request[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
            request[kSecValueData as String] = Data(repeating: 3, count: item == .key ? 32 : 33)
            let status = SecItemAdd(request as CFDictionary, nil)
            if status == errSecSuccess && SecItemDelete(query as CFDictionary) != errSecSuccess {
                return "cleanup"
            }
            return securityCategory(status)
        }
        let context = LAContext()
        context.interactionNotAllowed = true
        request[kSecUseAuthenticationContext as String] = context
        request[kSecReturnData as String] = true
        request[kSecReturnAttributes as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var ignored: CFTypeRef?
        return securityCategory(SecItemCopyMatching(request as CFDictionary, &ignored))
    }
}

private func checkedStep<T>(_ record: FailureRecord, _ point: String, _ operation: () throws -> T) rethrows -> T {
    do { return try record.check(point, operation) }
    catch {
        XCTFail("TT8_\(point)")
        throw error
    }
}

// Per invocation, never shared between cases. Keep the first observed failure,
// even if subsequent assertions or item disposal also fail. Only enum values
// can enter the attachment. Nothing here decides whether the test passes.
private final class FailureRecord {
    enum Method: String {
        case keychain = "TimeTraceTests/LogTests/testRealKeychainDeviceOnlyItemsAndReopen"
        case metrics = "TimeTraceTests/LogTests/testNativeReopenTimelineAndWriteMetrics"
    }

    private enum Point: String {
        case unobserved
#if TIMETRACE_R10 && targetEnvironment(simulator)
        case controlKeychain, controlMetrics
#endif
        case accessible, account, added_message, added_present, attribute_shape, attributes_absent
        case attributes_auth, attributes_duplicate, attributes_entitlement, attributes_interaction
        case attributes_other, attributes_parameter, attributes_unavailable, authenticated_reopen
        case authenticated_save, delete_absent, delete_auth, delete_duplicate, delete_entitlement
        case delete_interaction, delete_other, delete_parameter, delete_records, delete_unavailable
        case dispose_auth, dispose_duplicate, dispose_entitlement, dispose_interaction, dispose_other
        case dispose_parameter, dispose_unavailable, duplicate_absent, duplicate_accepted, duplicate_auth
        case duplicate_entitlement, duplicate_interaction, duplicate_ok, duplicate_other
        case duplicate_parameter, duplicate_unavailable, edit_order, elapsed, empty_key, empty_marker
        case export_cleanup, handoff, history_deleteOne, history_editOne, history_empty, history_marker
        case history_order, history_reload, history_reopen, history_saveOne, history_seed
        case history_selected10, history_zone, initial_load, initial_marker, insert_key_other
        case insert_key_probe_absent, insert_key_probe_auth, insert_key_probe_cleanup
        case insert_key_probe_duplicate, insert_key_probe_entitlement, insert_key_probe_interaction
        case insert_key_probe_ok, insert_key_probe_other, insert_key_probe_parameter
        case insert_key_probe_unavailable, insert_marker_other, insert_marker_probe_absent
        case insert_marker_probe_auth, insert_marker_probe_cleanup, insert_marker_probe_duplicate
        case insert_marker_probe_entitlement, insert_marker_probe_interaction, insert_marker_probe_ok
        case insert_marker_probe_other, insert_marker_probe_parameter, insert_marker_probe_unavailable
        case key_changed, key_length, key_present, main_thread, peak, peak_encode, read_key_invalid
        case read_key_other, read_key_probe_absent, read_key_probe_auth, read_key_probe_duplicate
        case read_key_probe_entitlement, read_key_probe_interaction, read_key_probe_ok
        case read_key_probe_other, read_key_probe_parameter, read_key_probe_unavailable
        case read_marker_invalid, read_marker_other, read_marker_probe_absent, read_marker_probe_auth
        case read_marker_probe_duplicate, read_marker_probe_entitlement, read_marker_probe_interaction
        case read_marker_probe_ok, read_marker_probe_other, read_marker_probe_parameter
        case read_marker_probe_unavailable, readback, replace_marker_inconsistent, replace_marker_invalid
        case replace_marker_other, replace_marker_unavailable, reread_absent, reread_auth
        case reread_duplicate, reread_entitlement, reread_interaction, reread_other, reread_parameter
        case reread_unavailable, service, sync, sync_type, timing_encode, update_absent, update_auth
        case update_duplicate, update_entitlement, update_interaction, update_other, update_parameter
        case update_unavailable, warm_marker, warm_open, warm_order, warm_read, warm_records, warm_reload
        case warm_seed, warm_workload, warm_write, warm_zone, wrong_class_accepted, wrong_class_error
        case wrong_class_fixture
    }

    private let owner: XCTestCase
    private let method: Method
    private var first: Point?

    init(_ owner: XCTestCase, _ method: Method) {
        self.owner = owner
        self.method = method
    }

    func note(_ point: String) {
        if first == nil { first = Point(rawValue: point) ?? .unobserved }
    }

    // No message parsing and no reevaluation of assertion arguments. Throws
    // are recorded before rethrow. For nonthrowing XCTest assertions a point
    // requires a synchronous increase in this test's failure count.
    func check<T>(_ point: String, _ body: () throws -> T) rethrows -> T {
        let before = owner.testRun?.totalFailureCount
        do {
            let value = try body()
            if let before, let after = owner.testRun?.totalFailureCount, after > before {
                note(point)
            }
            return value
        } catch {
            note(point)
            throw error
        }
    }

    func assertion(_ point: String, _ body: () -> Void) {
        check(point, body)
    }

#if TIMETRACE_R10 && targetEnvironment(simulator)
    private enum Fixture: Error { case known }

    // A separate recorder catches only its own synthetic throw. Never turn
    // an actual XCTest failure into a control or change the real recorder.
    func calibrate() {
        let control = FailureRecord(owner, method)
        let expected: Point = method == .metrics ? .controlMetrics : .controlKeychain
        do {
            try control.check(expected.rawValue) { () throws -> Void in throw Fixture.known }
        } catch Fixture.known {
            guard control.first == expected else { return }
            control.emit(expected, name: method == .metrics ? "TimeTraceR10Metrics" : "TimeTraceR10Keychain")
        } catch {
            return
        }
    }
#endif

    func attach() {
        guard first != nil || (owner.testRun?.totalFailureCount ?? 0) > 0 else { return }
        let point = first ?? .unobserved
        emit(point, name: method == .metrics ? "TimeTraceR9Metrics" : "TimeTraceR9Keychain")
    }

    private func emit(_ point: Point, name: String) {
        let json = #"{"version":1,"method":"\#(method.rawValue)","point":"\#(point.rawValue)"}"#
        let bytes = Data(json.utf8)
#if TIMETRACE_R10 && targetEnvironment(simulator)
        // Only on the dedicated, freshly created simulator. Mirror the same
        // fixed bytes privately for independent comparison with Xcode export.
        // A missing copy is unavailable. Never overwrite an earlier sample.
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(name + ".r10")
        try? bytes.write(to: file, options: .withoutOverwriting)
#endif
        let record = XCTAttachment(data: bytes, uniformTypeIdentifier: "public.json")
        record.name = name
        record.lifetime = .keepAlways
        owner.add(record)
    }
}
