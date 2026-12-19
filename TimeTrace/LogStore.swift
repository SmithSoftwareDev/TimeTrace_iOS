// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import Combine

/// Private, versioned JSON file. All changes replace the file atomically.
struct LogDisk {
    let directory: URL
    var excludeFromBackup = true

    var file: URL { directory.appendingPathComponent("entries.json") }

    private struct VersionHeader: Decodable {
        let version: Int
    }

    // Version 1 used creation time for both the event and the original record.
    private struct LegacyEnvelope: Decodable {
        struct Entry: Decodable {
            let id: UUID
            let createdAt: Date
            let message: String
        }
        let version: Int
        let entries: [Entry]
    }

    private struct Envelope: Codable {
        let version: Int
        let entries: [LogEntry]
    }

    static func live() throws -> LogDisk {
        let folder = try FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask,
            appropriateFor: nil, create: true
        )
        return LogDisk(directory: folder.appendingPathComponent(
            "MomentLine", isDirectory: true
        ))
    }

    private func prepare() throws {
        try FileManager.default.createDirectory(
            at: directory, withIntermediateDirectories: true
        )
        if excludeFromBackup {
            var folder = directory
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try folder.setResourceValues(values)
        }
    }

    func load() throws -> [LogEntry] {
        try prepare()
        let data: Data
        do {
            data = try Data(contentsOf: file)
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile
            || error.code == .fileNoSuchFile {
            return []
        }
        let decoder = JSONDecoder()
        let version = try decoder.decode(VersionHeader.self, from: data).version
        let entries: [LogEntry]
        switch version {
        case 1:
            let legacy = try decoder.decode(LegacyEnvelope.self, from: data)
            entries = legacy.entries.map {
                LogEntry(id: $0.id, createdAt: $0.createdAt,
                         timestamp: $0.createdAt, message: $0.message)
            }
        case 2:
            entries = try decoder.decode(Envelope.self, from: data).entries
        default:
            throw LogError.invalidStore
        }
        guard Set(entries.map(\.id)).count == entries.count,
              entries.allSatisfy({
                  $0.createdAt.timeIntervalSinceReferenceDate.isFinite &&
                  $0.timestamp.timeIntervalSinceReferenceDate.isFinite &&
                  (try? MessageRules.validate($0.message)) == $0.message
              }) else { throw LogError.invalidStore }
        // Reading v1 is non-destructive. The next successful write uses v2.
        return LogEntry.chronological(entries)
    }

    func save(_ entries: [LogEntry]) throws {
        try prepare()
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let data = try encoder.encode(Envelope(
            version: 2, entries: LogEntry.chronological(entries)
        ))
        try data.write(to: file, options: [.atomic, .completeFileProtection])
    }
}

/// Serialized on the main actor; publish changes only after disk writes succeed.
@MainActor
final class LogStore: ObservableObject {
    @Published private(set) var entries: [LogEntry] = []
    @Published private(set) var loadFailed = false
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
        } catch {
            disk = nil
            loadFailed = true
        }
    }

    private func commit(_ next: [LogEntry]) throws {
        guard !loadFailed, let disk else { throw LogError.unavailable }
        let ordered = LogEntry.chronological(next)
        try disk.save(ordered)
        entries = ordered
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
