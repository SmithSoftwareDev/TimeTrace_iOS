// SPDX-License-Identifier: AGPL-3.0-only
import XCTest
import CryptoKit
import Security
@testable import TimeTrace

final class LogTests: XCTestCase {
    private func temporaryDisk(secrets: LogSecrets = MemoryLogSecrets()) -> LogDisk {
        LogDisk(directory: FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true),
            excludeFromBackup: false, secrets: secrets)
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
        try store.edit(oldID, message: "Legacy", timestamp: corrected)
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
        XCTAssertEqual(try secrets.read(.marker), LogInitialization.ready.bytes)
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
        XCTAssertNotEqual(secrets.items[.marker], LogInitialization.ready.bytes)
        disk.replaceFile = actualWrite
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(secrets.items[.key], key)
        XCTAssertEqual(secrets.items[.marker], LogInitialization.ready.bytes)
    }

    func testMigrationInterruptionAfterReplacementReopensWithoutRewrite() throws {
        let secrets = MemoryLogSecrets()
        let disk = temporaryDisk(secrets: secrets)
        defer { try? FileManager.default.removeItem(at: disk.directory) }
        try FileManager.default.createDirectory(at: disk.directory, withIntermediateDirectories: true)
        let entry = LogEntry(message: "Synthetic")
        try LegacyLogCodec.encode([entry]).write(to: disk.file)
        secrets.failFinalize = true
        XCTAssertThrowsError(try disk.load())
        let bytes = try Data(contentsOf: disk.file)
        let key = secrets.items[.key]
        XCTAssertTrue(bytes.starts(with: SecureLogCodec.header))
        XCTAssertNotEqual(secrets.items[.marker], LogInitialization.ready.bytes)
        XCTAssertThrowsError(try disk.save([], replacing: [entry]))
        secrets.failFinalize = false
        XCTAssertEqual(try disk.load(), [entry])
        XCTAssertEqual(try Data(contentsOf: disk.file), bytes)
        XCTAssertEqual(secrets.items[.key], key)
        XCTAssertEqual(secrets.items[.marker], LogInitialization.ready.bytes)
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
        XCTAssertEqual(try secrets.read(.marker), LogInitialization.ready.bytes)
        XCTAssertThrowsError(try secrets.insert(Data(repeating: 0, count: 32), for: .key))
        XCTAssertEqual(try secrets.read(.key), key)
        let entry = LogEntry(message: "Synthetic device-only key")
        try disk.save([entry], replacing: [])
        let reopened = LogDisk(directory: disk.directory, excludeFromBackup: false,
                               secrets: KeychainLogSecrets(service: service))
        XCTAssertEqual(try reopened.load(), [entry])
    }

}

// Test-only keychain substitute. Never used by the app or persisted to disk.
private final class MemoryLogSecrets: LogSecrets {
    var items: [LogSecret: Data] = [:]
    var failReads = false
    var failInsert: LogSecret?
    var failFinalize = false

    func read(_ item: LogSecret) throws -> Data? {
        if failReads { throw LogError.keyUnavailable }
        return items[item]
    }
    func insert(_ data: Data, for item: LogSecret) throws {
        guard item != failInsert, items[item] == nil else { throw LogError.keyUnavailable }
        items[item] = data
    }
    func finalizeMarker() throws {
        guard !failFinalize, items[.marker] != nil else { throw LogError.keyUnavailable }
        items[.marker] = LogInitialization.ready.bytes
    }
}
