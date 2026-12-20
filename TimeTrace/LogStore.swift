// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import Combine
import CryptoKit
import UIKit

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
        do {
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
        } catch { throw LogError.storageUnavailable }
    }

    private func readFile() throws -> Data? {
        do { return try readBoundedFile() }
        catch let error as LogError { throw error }
        catch { throw LogError.storageUnavailable }
    }

    private func readBoundedFile() throws -> Data? {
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
        case .ready, .committed, .writing: throw LogError.inconsistentStore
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
        switch marker {
        case .ready, .committed, .writing:
            guard let data else { throw LogError.missingStore }
            let digest = SecureLogCodec.digest(data)
            switch marker {
            case .committed(let expected):
                guard digest == expected else { throw LogError.inconsistentStore }
            case .writing(let before, let after):
                guard digest == before || digest == after else { throw LogError.inconsistentStore }
            default: break // Authenticate the old one-byte development marker once.
            }
            let entries = try reopen(data, key: requireKey(existingKey))
            let committed = LogInitialization.committed(digest)
            if marker != committed { try secrets.replaceMarker(committed, replacing: marker) }
            return entries
        case .fresh, .legacy: break
        }

        guard let expected = marker.expectedPayload else { throw LogError.inconsistentStore }
        if let data, data.starts(with: SecureLogCodec.magic) {
            // Replacement completed before marker finalization. Never create a
            // replacement key or retry from legacy on failed authentication.
            let entries = try reopen(data, key: requireKey(existingKey), expected: expected)
            try secrets.replaceMarker(.committed(SecureLogCodec.digest(data)), replacing: marker)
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
        // After the replacement is attempted, failure is no longer proof
        // that the previous file is intact. Leave the pending marker for
        // authenticated recovery and never promise the file was unchanged.
        do {
            try replaceFile(sealed, file)
            guard let committed = try readFile() else { throw LogError.missingStore }
            let actual = try reopen(committed, key: key, expected: expected)
            guard actual == expectedEntries else { throw LogError.inconsistentStore }
            try secrets.replaceMarker(.committed(SecureLogCodec.digest(committed)), replacing: marker)
            return actual
        } catch { throw LogError.commitUncertain }
    }

    /// Check the exact current file and Keychain marker and require the record
    /// set to match the caller's authenticated snapshot. No marker repair here.
    private func currentFile(matching previous: [LogEntry]) throws -> (Data, Data, LogInitialization) {
        guard let marker = try readMarker(), case .committed(let expected) = marker else {
            throw LogError.inconsistentStore
        }
        let key = try requireKey(readKey())
        let current: Data
        do {
            guard let bytes = try readFile() else { throw LogError.missingStore }
            current = bytes
        } catch LogError.storageLimit { throw LogError.invalidStore }
        guard SecureLogCodec.digest(current) == expected else { throw LogError.inconsistentStore }
        guard try reopen(current, key: key) == previous else { throw LogError.staleStore }
        return (current, key, marker)
    }

    func verifyCurrent(_ previous: [LogEntry]) throws {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try prepare()
        _ = try currentFile(matching: previous)
    }

    func save(_ entries: [LogEntry], replacing previous: [LogEntry]) throws {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try prepare()
        let (current, key, marker) = try currentFile(matching: previous)
        let payload = try LegacyLogCodec.encode(entries)
        let sealed = try SecureLogCodec.seal(payload, key: key)
        guard try reopen(sealed, key: key) == LegacyLogCodec.validate(entries) else {
            throw LogError.inconsistentStore
        }
        do {
            guard try readFile() == current else { throw LogError.staleStore }
        } catch LogError.storageLimit { throw LogError.invalidStore }
        let before = SecureLogCodec.digest(current)
        let after = SecureLogCodec.digest(sealed)
        guard before != after else { throw LogError.inconsistentStore }
        let pending = LogInitialization.writing(before, after)
        // First record both exact authenticated candidates. A crash now can
        // reconcile only the previous or the new bytes, never another replay.
        do { try secrets.replaceMarker(pending, replacing: marker) }
        catch { throw LogError.commitUncertain }
        var replaced = true
        do { try replaceFile(sealed, file) }
        catch { replaced = false }
        // Never report an ordinary failure unless the previous exact bytes and
        // committed marker are both established. Conversely, a throwing writer
        // that did replace the exact candidate is a successful write if sealed.
        let committedNew: Bool
        do {
            guard let persisted = try readFile() else { throw LogError.missingStore }
            if persisted == sealed { committedNew = true }
            else if !replaced && persisted == current { committedNew = false }
            else { throw LogError.inconsistentStore }
            try secrets.replaceMarker(.committed(committedNew ? after : before), replacing: pending)
        } catch { throw LogError.commitUncertain }
        if !committedNew { throw LogError.writeFailed }
    }
}

/// Serialized on the main actor; publish changes only after disk writes succeed.
/// A protected-data loss revokes the current session, drops accessible records
/// and all registered temporary exports, and forbids reads/writes until recovery.
@MainActor
final class LogStore: ObservableObject {
    @Published private(set) var entries: [LogEntry] = []
    @Published private(set) var loadFailed = false
    @Published private(set) var loadError: String?
    @Published private(set) var protectedDataLocked = false
    @Published private(set) var sessionID = UUID()
    private let dataAvailable: @MainActor () -> Bool
    private let makeDisk: () throws -> LogDisk
    private var disk: LogDisk?
    private var exports: [URL: ShareFile] = [:]
    // Failed removals are kept separately from live shares and retried.
    private var pendingExportCleanup: [URL: ShareFile] = [:]
    private let removeExport: @MainActor (ShareFile) -> Bool
    private var observedUnavailable = false

    var hasRegisteredExports: Bool { !exports.isEmpty }

    init(dataAvailable: @escaping @MainActor () -> Bool = { UIApplication.shared.isProtectedDataAvailable },
         removeExport: @escaping @MainActor (ShareFile) -> Bool = { $0.cleanup() },
         makeDisk: @escaping () throws -> LogDisk = { try LogDisk.live() }) {
        self.dataAvailable = dataAvailable
        self.removeExport = removeExport
        self.makeDisk = makeDisk
        reload()
    }

    /// The will-lock signal is authoritative even if the OS query still reads
    /// true. A later ordinary retry must never clear this latch.
    func protectedDataWillBecomeUnavailable() {
        if !dataAvailable() { observedUnavailable = true }
        if !protectedDataLocked {
            protectedDataLocked = true
            sessionID = UUID()
        }
        disk = nil
        entries = []
        loadFailed = true
        loadError = LogError.protectedDataLocked.localizedDescription
        cleanupExports()
    }

    /// Called only for the did-unlock notification or a new active scene.
    /// Re-check the OS before opening anything, even after an unlock signal.
    func reconcileProtectedData(confirmedUnlock: Bool = false) {
        guard dataAvailable() else {
            protectedDataWillBecomeUnavailable()
            return
        }
        // A confirmed did-unlock is evidence that protected data became
        // unavailable, even if we missed the will-lock signal while suspended.
        // Duplicate signals cannot be reliably distinguished from a missed
        // cycle; conservatively revoke any unlatched session before reopening.
        if confirmedUnlock && !protectedDataLocked {
            protectedDataWillBecomeUnavailable()
        }
        if protectedDataLocked {
            // Never reopen on a still-true pre-lock OS query. A did-unlock
            // notification, or a witnessed false -> true transition at
            // activation, is needed to clear the latch.
            guard confirmedUnlock || observedUnavailable else { return }
            observedUnavailable = false
            protectedDataLocked = false
            reload()
        }
        retryPendingExportCleanup()
    }

    private func requireProtectedData() throws {
        if !dataAvailable() { protectedDataWillBecomeUnavailable() }
        guard !protectedDataLocked else { throw LogError.protectedDataLocked }
    }

    private func requireAccess(session: UUID) throws {
        try requireProtectedData()
        if session != sessionID { throw LogError.staleSession }
        guard !loadFailed, disk != nil else { throw LogError.unavailable }
    }

    private func queueExportCleanup(_ file: ShareFile) {
        pendingExportCleanup[file.id] = file
    }

    private func retryPendingExportCleanup() {
        for file in Array(pendingExportCleanup.values) {
            // Never delete a registered live share. The registry and retry
            // queue are disjoint; the guard also protects future callers.
            guard exports[file.id] == nil else { continue }
            if removeExport(file) { pendingExportCleanup.removeValue(forKey: file.id) }
        }
    }

    private func cleanupExports() {
        let files = Array(exports.values)
        exports.removeAll()
        for file in files { queueExportCleanup(file) }
        retryPendingExportCleanup()
    }

    /// Keep the last successfully published snapshot for the failed-write
    /// contract, but revoke the view session and expose only the retry screen.
    /// Ordinary, demonstrably uncommitted writes do not invalidate drafts.
    private func invalidateForIntegrityFailure(_ issue: LogError) {
        if protectedDataLocked { return }
        disk = nil
        loadFailed = true
        loadError = issue.localizedDescription
        sessionID = UUID()
        cleanupExports()
    }

    func reload() {
        do {
            try requireProtectedData()
            // UI retry is recovery, not an unlatched refresh of a healthy
            // session (which might replace state under existing sheets).
            guard disk == nil || loadFailed else { return }
            let candidate = try makeDisk()
            try requireProtectedData()
            let loaded = try candidate.load()
            try requireProtectedData()
            disk = candidate
            entries = loaded
            loadFailed = false
            loadError = nil
        } catch {
            if !dataAvailable() { protectedDataWillBecomeUnavailable(); return }
            disk = nil
            entries = []
            loadFailed = true
            loadError = (error as? LogError)?.localizedDescription
        }
    }

    private func commit(_ next: [LogEntry], session: UUID) throws {
        try requireAccess(session: session)
        guard let disk else { throw LogError.unavailable }
        let ordered = LogEntry.chronological(next)
        do {
            try disk.save(ordered, replacing: entries)
            // If the OS locked during the atomic write, do not expose the
            // decrypted result. It may already be committed; reload on unlock.
            try requireAccess(session: session)
            entries = ordered
        } catch {
            if !dataAvailable() { protectedDataWillBecomeUnavailable() }
            // Ordinary write failure retains the draft and published entries;
            // integrity or key failures require explicit reload.
            if let issue = error as? LogError, !protectedDataLocked {
                switch issue {
                case .invalidStore, .missingKey, .invalidKey, .keyUnavailable,
                     .authenticationFailed, .inconsistentStore, .missingStore, .staleStore,
                     .storageUnavailable, .commitUncertain:
                    invalidateForIntegrityFailure(issue)
                default: break
                }
            }
            if protectedDataLocked { throw LogError.protectedDataLocked }
            throw error
        }
    }

    func add(_ message: String, at date: Date = Date(), session: UUID) throws {
        try requireAccess(session: session)
        let value = try MessageRules.validate(message)
        guard date.timeIntervalSinceReferenceDate.isFinite else { throw LogError.invalidTimestamp }
        try commit(entries + [LogEntry(createdAt: date, message: value)], session: session)
    }

    func edit(_ id: UUID, message: String, timestamp: Date? = nil, session: UUID) throws {
        try requireAccess(session: session)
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
        try commit(next, session: session)
    }

    func delete(_ id: UUID, session: UUID) throws {
        try requireAccess(session: session)
        guard entries.contains(where: { $0.id == id }) else {
            throw LogError.missingEntry
        }
        try commit(entries.filter { $0.id != id }, session: session)
    }

    /// Sharing always uses the current authenticated record set, not a sheet's
    /// stale copy. Each view must pass its captured session ID.
    func makeExport(selected: Set<UUID>, format: ExportFormat, session: UUID) throws -> ShareFile {
        try requireAccess(session: session)
        guard let disk else { throw LogError.unavailable }
        let chosen = entries.filter { selected.contains($0.id) }
        guard !chosen.isEmpty else { throw LogError.emptyExport }
        guard chosen.count == selected.count else { throw LogError.missingEntry }
        var produced: ShareFile?
        do {
            // A file changed since the view opened must not be shared from an
            // old cached snapshot. The current file and marker must agree.
            do { try disk.verifyCurrent(entries) }
            catch {
                if !dataAvailable() { protectedDataWillBecomeUnavailable() }
                else { invalidateForIntegrityFailure((error as? LogError) ?? .storageUnavailable) }
                throw error
            }
            try requireAccess(session: session)
            retryPendingExportCleanup()
            let file = try ExportFiles.make(entries: chosen, format: format) { failedFile in
                queueExportCleanup(failedFile)
            }
            produced = file
            try requireAccess(session: session)
            exports[file.id] = file
            return file
        } catch {
            if let produced {
                queueExportCleanup(produced)
                retryPendingExportCleanup()
            }
            if !dataAvailable() { protectedDataWillBecomeUnavailable() }
            if protectedDataLocked { throw LogError.protectedDataLocked }
            throw error
        }
    }

    /// The native activity controller is constructed on a later UI turn.
    /// Recheck the protected-data latch, session and live registry before
    /// handing the readable URL to UIKit, not merely when generating it.
    func canHandoffExport(_ file: ShareFile, session: UUID) -> Bool {
        do { try requireAccess(session: session) }
        catch { return false }
        return exports[file.id] != nil && FileManager.default.fileExists(atPath: file.url.path)
    }

    /// A delayed share callback can clean only its own registered file.
    /// Lock invalidation already removed any pre-lock files from the registry.
    func finishExport(_ file: ShareFile) {
        if let registered = exports.removeValue(forKey: file.id) {
            queueExportCleanup(registered)
        }
        retryPendingExportCleanup()
    }
}
