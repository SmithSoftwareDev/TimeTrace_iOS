// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import Combine
import CryptoKit

/// A single transaction lock covers all disk instances in this process.
/// The app has no extensions/shared containers or other writers.
struct LogDisk {
    let directory: URL
    var excludeFromBackup = true
    let secrets: LogSecrets
    // Injection point for isolated failure tests. Live writes always use
    // Foundation atomic replacement with complete file protection.
    var replaceFile: (Data, URL) throws -> Void = { data, url in
        try data.write(to: url, options: [.atomic, .completeFileProtection])
    }
    private static let transaction = NSLock()

    var file: URL { directory.appendingPathComponent("entries.json") }

    static func live() throws -> LogDisk {
        let folder = try FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask,
            appropriateFor: nil, create: true
        )
        return LogDisk(directory: folder.appendingPathComponent(
            "MomentLine", isDirectory: true
        ), secrets: KeychainLogSecrets(service: "org.example.MomentLine.local-log"))
    }

    private func prepare() throws {
        try FileManager.default.createDirectory(
            at: directory, withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.complete]
        )
        if excludeFromBackup {
            var folder = directory
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try folder.setResourceValues(values)
        }
    }

    private func readFile() throws -> Data? {
        let values: URLResourceValues
        do { values = try file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]) }
        catch let error as CocoaError where error.code == .fileReadNoSuchFile ||
            error.code == .fileNoSuchFile { return nil }
        guard values.isRegularFile == true, values.isSymbolicLink != true else {
            throw LogError.invalidStore
        }
        let handle = try FileHandle(forReadingFrom: file)
        defer { try? handle.close() }
        var data = Data()
        let limit = LegacyLogCodec.maxPayloadBytes + SecureLogCodec.overhead
        while let chunk = try handle.read(upToCount: min(1024 * 1024, limit + 1 - data.count)),
              !chunk.isEmpty {
            data.append(chunk)
            guard data.count <= limit else { throw LogError.storageLimit }
        }
        return data
    }

    private func readKey() throws -> Data? {
        let bytes = try secrets.read(.key)
        if let bytes, bytes.count != 32 { throw LogError.invalidKey }
        return bytes
    }

    private func readMarker() throws -> LogInitialization? {
        guard let bytes = try secrets.read(.marker) else { return nil }
        return try LogInitialization(bytes: bytes)
    }

    private func requireKey(_ bytes: Data?) throws -> Data {
        guard let bytes else { throw LogError.missingKey }
        return bytes
    }

    private func reopen(_ data: Data, key: Data, expected: Data? = nil) throws -> [LogEntry] {
        let payload = try SecureLogCodec.open(data, key: key)
        if let expected, SecureLogCodec.digest(payload) != expected {
            throw LogError.inconsistentStore
        }
        return try LegacyLogCodec.decode(payload, allowV1: false)
    }

    private func pendingPayload(_ data: Data?, marker: LogInitialization) throws -> Data {
        switch marker {
        case .fresh:
            guard data == nil else { throw LogError.inconsistentStore }
            return try LegacyLogCodec.encode([])
        case .legacy(let source, _):
            guard let data, SecureLogCodec.digest(data) == source else {
                throw LogError.inconsistentStore
            }
            return try LegacyLogCodec.encode(LegacyLogCodec.decode(data))
        case .ready: throw LogError.inconsistentStore
        }
    }

    func load() throws -> [LogEntry] {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try prepare()
        let data = try readFile()
        let existingKey = try readKey()
        var marker = try readMarker()

        if marker == nil {
            // No state may be synthesized for existing ciphertext or an orphan key.
            guard existingKey == nil else { throw LogError.inconsistentStore }
            let initial: LogInitialization
            if let data {
                guard !data.starts(with: SecureLogCodec.magic) else { throw LogError.missingKey }
                let payload = try LegacyLogCodec.encode(LegacyLogCodec.decode(data))
                initial = .legacy(SecureLogCodec.digest(data), SecureLogCodec.digest(payload))
            } else {
                initial = .fresh(SecureLogCodec.digest(try LegacyLogCodec.encode([])))
            }
            // Marker first: a crash before key creation can be retried only
            // while the exact expected source (or fresh absence) remains.
            try secrets.insert(initial.bytes, for: .marker)
            marker = initial
        }

        guard let marker else { throw LogError.inconsistentStore }
        if marker == .ready {
            guard let data else { throw LogError.missingStore }
            return try reopen(data, key: requireKey(existingKey))
        }

        guard let expected = marker.expectedPayload else { throw LogError.inconsistentStore }
        if let data, data.starts(with: SecureLogCodec.magic) {
            // Replacement completed before marker finalization. Never create a
            // replacement key or retry from legacy on failed authentication.
            let entries = try reopen(data, key: requireKey(existingKey), expected: expected)
            try secrets.finalizeMarker()
            return entries
        }

        let payload = try pendingPayload(data, marker: marker)
        guard SecureLogCodec.digest(payload) == expected else { throw LogError.inconsistentStore }
        let key: Data
        if let existingKey { key = existingKey }
        else {
            key = SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) }
            try secrets.insert(key, for: .key)
        }
        let sealed = try SecureLogCodec.seal(payload, key: key)
        // Verify before replacing the legacy file. No plaintext staging.
        let expectedEntries = try reopen(sealed, key: key, expected: expected)
        guard try readFile() == data else { throw LogError.inconsistentStore }
        try replaceFile(sealed, file)
        guard let committed = try readFile() else { throw LogError.missingStore }
        let actual = try reopen(committed, key: key, expected: expected)
        guard actual == expectedEntries else { throw LogError.inconsistentStore }
        try secrets.finalizeMarker()
        return actual
    }

    func save(_ entries: [LogEntry], replacing previous: [LogEntry]) throws {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try prepare()
        guard try readMarker() == .ready else { throw LogError.inconsistentStore }
        let key = try requireKey(readKey())
        guard let current = try readFile() else { throw LogError.missingStore }
        guard try reopen(current, key: key) == previous else { throw LogError.staleStore }
        let payload = try LegacyLogCodec.encode(entries)
        let sealed = try SecureLogCodec.seal(payload, key: key)
        guard try reopen(sealed, key: key) == LegacyLogCodec.validate(entries) else {
            throw LogError.inconsistentStore
        }
        guard try readFile() == current else { throw LogError.staleStore }
        // Atomic replacement is the commit point. Do not introduce a fallible
        // post-commit check that could report an ordinary save as uncommitted.
        try replaceFile(sealed, file)
    }
}

/// Serialized on the main actor; publish changes only after disk writes succeed.
@MainActor
final class LogStore: ObservableObject {
    @Published private(set) var entries: [LogEntry] = []
    @Published private(set) var loadFailed = false
    @Published private(set) var loadError: String?
    private let makeDisk: () throws -> LogDisk
    private var disk: LogDisk?

    init(makeDisk: @escaping () throws -> LogDisk = { try LogDisk.live() }) {
        self.makeDisk = makeDisk
        reload()
    }

    func reload() {
        do {
            let candidate = try makeDisk()
            let loaded = try candidate.load()
            disk = candidate
            entries = loaded
            loadFailed = false
            loadError = nil
        } catch {
            disk = nil
            entries = []
            loadFailed = true
            loadError = (error as? LogError)?.localizedDescription
        }
    }

    private func commit(_ next: [LogEntry]) throws {
        guard !loadFailed, let disk else { throw LogError.unavailable }
        let ordered = LogEntry.chronological(next)
        do {
            try disk.save(ordered, replacing: entries)
            entries = ordered
        } catch {
            // An ordinary failed replacement retains the draft and published
            // entries. Integrity or key failures require an explicit reload.
            if let issue = error as? LogError {
                switch issue {
                case .invalidStore, .missingKey, .invalidKey, .keyUnavailable,
                     .authenticationFailed, .inconsistentStore, .missingStore, .staleStore:
                    self.disk = nil
                    loadFailed = true
                    loadError = issue.localizedDescription
                default: break
                }
            }
            throw error
        }
    }

    func add(_ message: String, at date: Date = Date()) throws {
        let value = try MessageRules.validate(message)
        guard date.timeIntervalSinceReferenceDate.isFinite else { throw LogError.invalidTimestamp }
        try commit(entries + [LogEntry(createdAt: date, message: value)])
    }

    func edit(_ id: UUID, message: String, timestamp: Date? = nil) throws {
        let value = try MessageRules.validate(message)
        var next = entries
        guard let index = next.firstIndex(where: { $0.id == id }) else {
            throw LogError.missingEntry
        }
        next[index].message = value
        if let timestamp {
            guard timestamp.timeIntervalSinceReferenceDate.isFinite else { throw LogError.invalidTimestamp }
            next[index].timestamp = timestamp
        }
        try commit(next)
    }

    func delete(_ id: UUID) throws {
        guard entries.contains(where: { $0.id == id }) else {
            throw LogError.missingEntry
        }
        try commit(entries.filter { $0.id != id })
    }
}
