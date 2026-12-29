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
            try PrivateFiles.requireDirectory(directory)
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
        return try PrivateFiles.read(file) { handle in
            let limit = LegacyLogCodec.maxPayloadBytes + SecureLogCodec.overhead
            let length = try handle.seekToEnd()
            guard length <= UInt64(limit) else { throw LogError.storageLimit }
            try handle.seek(toOffset: 0)
            var data = Data(capacity: Int(length))
            while let chunk = try handle.read(upToCount: min(1024 * 1024, limit + 1 - data.count)),
                  !chunk.isEmpty {
                data.append(chunk)
                guard data.count <= limit else { throw LogError.storageLimit }
            }
            guard UInt64(data.count) == length else { throw LogError.invalidStore }
            return data
        }
    }

    // Compare both possible journal outcomes in one descriptor pass. Do not
    // allocate a third whole file just to compare it with two resident ones.
    private func matchesFile(_ expected: Data, fallback: Data? = nil) throws -> Bool {
        do {
            return try PrivateFiles.read(file) { handle in
                var offset = 0
                var first = true
                var second = fallback != nil
                while let chunk = try handle.read(upToCount: 256 * 1024), !chunk.isEmpty {
                    let end = offset + chunk.count
                    first = first && end <= expected.count && chunk == expected[offset..<end]
                    if second, let fallback {
                        second = end <= fallback.count && chunk == fallback[offset..<end]
                    }
                    guard first || second else { throw LogError.staleStore }
                    offset = end
                }
                if first && offset == expected.count { return true }
                guard second, offset == fallback?.count else { throw LogError.staleStore }
                return false
            }
        } catch let error as LogError { throw error }
        catch { throw LogError.storageUnavailable }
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

    private func confirmKey(_ expected: Data) throws {
        guard try requireKey(readKey()) == expected else { throw LogError.inconsistentStore }
    }

    /// Created only after full decoding and a known committed marker. This
    /// immutable pair is the actor's one published set of records.
    fileprivate struct Snapshot {
        let records: LegacyLogCodec.Decoded
        let fileDigest: Data
    }

    private func reopen(_ data: Data, key: Data, expected: Data? = nil) throws -> LegacyLogCodec.Decoded {
        let payload = try SecureLogCodec.open(data, key: key)
        if let expected, SecureLogCodec.digest(payload) != expected {
            throw LogError.inconsistentStore
        }
        return try LegacyLogCodec.decodeIndexed(payload)
    }

    // Derive the canonical bytes once on first open. On recovery the
    // original marker independently binds both the source and the intent.
    // Keep the full plaintext local to this stage.
    @inline(never)
    private func prepareInitialization(_ data: Data?, key existingKey: Data?,
                                       marker prior: LogInitialization?) throws
        -> (sealed: Data, key: Data, marker: LogInitialization, expected: Data) {
        if prior == nil {
            guard existingKey == nil else { throw LogError.inconsistentStore }
            if let data, data.starts(with: SecureLogCodec.magic) { throw LogError.missingKey }
        }
        let payload: Data
        let marker: LogInitialization
        if let data {
            let source = SecureLogCodec.digest(data)
            if let prior {
                guard case .legacy(let bound, _) = prior, source == bound else {
                    throw LogError.inconsistentStore
                }
            }
            payload = try LegacyLogCodec.encode(LegacyLogCodec.decode(data))
            marker = .legacy(source, SecureLogCodec.digest(payload))
        } else {
            if let prior, case .legacy = prior { throw LogError.inconsistentStore }
            payload = try LegacyLogCodec.encode([])
            marker = .fresh(SecureLogCodec.digest(payload))
        }
        guard let expected = marker.expectedPayload else { throw LogError.inconsistentStore }
        try Task.checkCancellation()
        if let prior {
            guard marker == prior else { throw LogError.inconsistentStore }
        } else {
            // Persist intent before the key. No unverified source gets a marker.
            try secrets.insert(marker.bytes, for: .marker)
        }
        // Cancellation while persisting intent leaves a resumable marker.
        // Do not start another secret operation on a revoked worker.
        try Task.checkCancellation()
        let key: Data
        if let existingKey { key = existingKey }
        else {
            key = SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) }
            try Task.checkCancellation()
            try secrets.insert(key, for: .key)
        }
        try Task.checkCancellation()
        return (try SecureLogCodec.seal(payload, key: key), key, marker, expected)
    }

    func load() throws -> [LogEntry] { try loadSnapshot().records.entries }

    fileprivate func loadSnapshot() throws -> Snapshot {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try Task.checkCancellation()
        try prepare()
        let data = try readFile()
        try Task.checkCancellation()
        let existingKey = try readKey()
        try Task.checkCancellation()
        let prior = try readMarker()
        try Task.checkCancellation()
        if let marker = prior {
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
                try Task.checkCancellation()
                let committed = LogInitialization.committed(digest)
                if marker != committed { try secrets.replaceMarker(committed, replacing: marker) }
                return Snapshot(records: entries, fileDigest: digest)
            case .fresh, .legacy: break
            }

            guard let expected = marker.expectedPayload else { throw LogError.inconsistentStore }
            if let data, data.starts(with: SecureLogCodec.magic) {
                // Replacement completed before marker finalization. Never create a
                // replacement key or retry from legacy on failed authentication.
                let entries = try reopen(data, key: requireKey(existingKey), expected: expected)
                let digest = SecureLogCodec.digest(data)
                try Task.checkCancellation()
                try secrets.replaceMarker(.committed(digest), replacing: marker)
                return Snapshot(records: entries, fileDigest: digest)
            }
        }

        try Task.checkCancellation()
        let (sealed, key, marker, expected) = try prepareInitialization(data, key: existingKey, marker: prior)
        // Verify before replacing the legacy file. No plaintext staging.
        try Task.checkCancellation()
        let expectedEntries = try reopen(sealed, key: key, expected: expected)
        try PrivateFiles.requireDirectory(directory)
        if let data {
            guard try matchesFile(data) else { throw LogError.inconsistentStore }
        } else {
            guard try readFile() == nil else { throw LogError.inconsistentStore }
        }
        try Task.checkCancellation()
        try confirmKey(key)
        try Task.checkCancellation()
        // After the replacement is attempted, failure is no longer proof
        // that the previous file is intact. Leave the pending marker for
        // authenticated recovery and never promise the file was unchanged.
        do {
            try replaceFile(sealed, file)
            guard try matchesFile(sealed) else { throw LogError.inconsistentStore }
            try confirmKey(key)
            // The complete readback equals the validated candidate byte for
            // byte. Reauthenticate and check the canonical payload digest
            // without allocating another decoded record array.
            guard SecureLogCodec.digest(try SecureLogCodec.open(sealed, key: key)) == expected else {
                throw LogError.inconsistentStore
            }
            try confirmKey(key)
            let digest = SecureLogCodec.digest(sealed)
            try secrets.replaceMarker(.committed(digest), replacing: marker)
            return Snapshot(records: expectedEntries, fileDigest: digest)
        } catch { throw LogError.commitUncertain }
    }

    private static func sameRecords(_ lhs: [LogEntry], _ rhs: [LogEntry]) -> Bool {
        lhs.elementsEqual(rhs, by: { $0.exactlyMatches($1) })
    }

    private enum Prior {
        case records([LogEntry])
        case committed(Snapshot)
    }

    private struct Revision {
        let file: Data
        let key: Data
        let digest: Data
    }

    private func currentFile() throws -> Revision {
        guard let marker = try readMarker(), case .committed(let expected) = marker else {
            throw LogError.inconsistentStore
        }
        try Task.checkCancellation()
        let key = try requireKey(readKey())
        let current: Data
        do {
            guard let bytes = try readFile() else { throw LogError.missingStore }
            current = bytes
        } catch LogError.storageLimit { throw LogError.invalidStore }
        try Task.checkCancellation()
        guard SecureLogCodec.digest(current) == expected else { throw LogError.inconsistentStore }
        return Revision(file: current, key: key, digest: expected)
    }

    // Validate the current marker and freshly read key on every operation.
    // Only a committed snapshot can skip reparsing the prior plaintext.
    private func authenticatedPayload(_ revision: Revision, matching prior: Prior) throws -> Data {
        let payload = try SecureLogCodec.open(revision.file, key: revision.key)
        switch prior {
        case .committed(let snapshot):
            guard snapshot.fileDigest == revision.digest else { throw LogError.staleStore }
        case .records(let previous):
            let records = try LegacyLogCodec.decode(payload, allowV1: false)
            guard Self.sameRecords(records, previous) else { throw LogError.staleStore }
        }
        return payload
    }

    // Keep each full-size plaintext inside its own call. The previous data
    // can die before sealing and the proposed data before reopening. Keep
    // both ciphertexts until the byte-for-byte journal check has completed.
    @inline(never)
    private func encodeChange(_ ordered: [LogEntry], revision: Revision, prior: Prior) throws -> Data {
        let payload = try authenticatedPayload(revision, matching: prior)
        switch prior {
        case .records:
            return try LegacyLogCodec.encode(ordered)
        case .committed(let snapshot):
            return try LegacyLogCodec.encodeUpdate(ordered, previous: snapshot.records, payload: payload)
        }
    }

    @inline(never)
    private func sealChange(_ ordered: [LogEntry], revision: Revision, prior: Prior) throws -> Data {
        let payload = try encodeChange(ordered, revision: revision, prior: prior)
        return try SecureLogCodec.seal(payload, key: revision.key)
    }

    fileprivate func verifyCurrent(_ previous: Snapshot) throws -> Data {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try Task.checkCancellation()
        try prepare()
        let revision = try currentFile()
        _ = try authenticatedPayload(revision, matching: .committed(previous))
        return revision.digest
    }

    func save(_ entries: [LogEntry], replacing previous: [LogEntry]) throws {
        _ = try save(entries, prior: .records(previous))
    }

    fileprivate func save(_ entries: [LogEntry], replacing previous: Snapshot) throws -> Snapshot {
        try save(entries, prior: .committed(previous))
    }

    private func save(_ entries: [LogEntry], prior: Prior) throws -> Snapshot {
        Self.transaction.lock()
        defer { Self.transaction.unlock() }
        try Task.checkCancellation()
        try prepare()
        let verified = try currentFile()
        let current = verified.file
        let ordered = LogEntry.chronological(entries)
        let sealed = try sealChange(ordered, revision: verified, prior: prior)
        let decoded = try reopen(sealed, key: verified.key)
        guard Self.sameRecords(decoded.entries, ordered) else { throw LogError.inconsistentStore }
        try PrivateFiles.requireDirectory(directory)
        guard try matchesFile(current) else { throw LogError.staleStore }
        try Task.checkCancellation()
        try confirmKey(verified.key)
        let before = verified.digest
        let after = SecureLogCodec.digest(sealed)
        guard before != after else { throw LogError.inconsistentStore }
        try Task.checkCancellation()
        let pending = LogInitialization.writing(before, after)
        // First record both exact authenticated candidates. A crash now can
        // reconcile only the previous or the new bytes, never another replay.
        do { try secrets.replaceMarker(pending, replacing: .committed(before)) }
        catch { throw LogError.commitUncertain }
        // Cancellation after the journal begins leaves an exact recoverable prior file.
        try Task.checkCancellation()
        var replaced = true
        do { try replaceFile(sealed, file) }
        catch { replaced = false }
        // Never report an ordinary failure unless the previous exact bytes and
        // committed marker are both established. Conversely, a throwing writer
        // that did replace the exact candidate is a successful write if sealed.
        let committedNew: Bool
        do {
            committedNew = try matchesFile(sealed, fallback: replaced ? nil : current)
            // Do not publish success if the Keychain changed during replacement.
            try confirmKey(verified.key)
            try secrets.replaceMarker(.committed(committedNew ? after : before), replacing: pending)
        } catch { throw LogError.commitUncertain }
        if !committedNew { throw LogError.writeFailed }
        return Snapshot(records: decoded, fileDigest: after)
    }
}

/// Capture exactly the row the user saw. Multiple editors can share a session.
enum LogChange: Sendable {
    case add(String, Date)
    case edit(UUID, String, Date?, expected: LogEntry?)
    case delete(UUID, expected: LogEntry?)

    func applying(to entries: [LogEntry]) throws -> [LogEntry] {
        switch self {
        case let .add(message, date):
            let value = try MessageRules.validate(message)
            guard Timestamp.isRepresentable(date) else { throw LogError.invalidTimestamp }
            return entries + [LogEntry(createdAt: date, message: value)]
        case let .edit(id, message, date, expected):
            let value = try MessageRules.validate(message)
            guard let index = entries.firstIndex(where: { $0.id == id }) else { throw LogError.missingEntry }
            if let expected, !entries[index].exactlyMatches(expected) { throw LogError.staleEntry }
            var next = entries
            next[index].message = value
            if let date {
                guard Timestamp.isRepresentable(date) else { throw LogError.invalidTimestamp }
                next[index].timestamp = date
            }
            return next
        case let .delete(id, expected):
            guard let index = entries.firstIndex(where: { $0.id == id }) else { throw LogError.missingEntry }
            if let expected, !entries[index].exactlyMatches(expected) { throw LogError.staleEntry }
            var next = entries
            next.remove(at: index)
            return next
        }
    }
}

/// Live opens and changes use a fresh worker-local disk. The process-wide
/// transaction lock and authenticated revision gate still serialize writes.
/// Only the main actor publishes a completed result to its original session.
/// A protected-data loss revokes the current session, drops accessible records
/// and all registered temporary exports, and forbids reads/writes until recovery.
@MainActor
final class LogStore: ObservableObject {
    @Published private var snapshot: LogDisk.Snapshot?
    var entries: [LogEntry] { snapshot?.records.entries ?? [] }
    @Published private(set) var loadFailed = false
    @Published private(set) var loadError: String?
    @Published private(set) var protectedDataLocked = false
    @Published private(set) var sessionID = UUID()
    private let dataAvailable: @MainActor () -> Bool
    private let makeDisk: () throws -> LogDisk
    private let workerDisk: (@Sendable () throws -> LogDisk)?
    private struct UnverifiedExport: Error {
        let issue: LogError
    }

    private struct Prepared: Sendable {
        let bytes: Data
        let digest: Data
        let revision: Data
    }

    private var preparation: Task<Prepared, Error>?
    private var preparationRevoked = false
    private var work: Task<LogDisk.Snapshot, Error>?
    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    private var disk: LogDisk?
    private var exports: [URL: (file: ShareFile, storeDigest: Data)] = [:]
    // Failed removals are kept separately from live shares and retried.
    private var pendingExportCleanup: [URL: ShareFile] = [:]
    typealias PublishExport = @MainActor (Data, Data, ExportFormat, (ShareFile) -> Void) throws -> ShareFile
    private let publishExport: PublishExport
    private let removeExport: @MainActor (ShareFile) -> Bool
    private var observedUnavailable = false

    var hasRegisteredExports: Bool { !exports.isEmpty }

    init(dataAvailable: @escaping @MainActor () -> Bool = { UIApplication.shared.isProtectedDataAvailable },
         workerDisk: (@Sendable () throws -> LogDisk)? = nil,
         publishExport: @escaping PublishExport = {
             try ExportFiles.publish($0, digest: $1, format: $2, onCleanupFailure: $3)
         },
         removeExport: @escaping @MainActor (ShareFile) -> Bool = { $0.cleanup() },
         makeDisk: @escaping () throws -> LogDisk = { try LogDisk.live() }) {
        self.dataAvailable = dataAvailable
        self.publishExport = publishExport
        self.removeExport = removeExport
        self.workerDisk = workerDisk
        self.makeDisk = makeDisk
        reload()
    }

    /// The will-lock signal is authoritative even if the OS query still reads
    /// true. A later ordinary retry must never clear this latch.
    func protectedDataWillBecomeUnavailable() {
        if !dataAvailable() { observedUnavailable = true }
        cancelPreparation()
        preparation = nil
        work?.cancel()
        work = nil
        isLoading = false
        isSaving = false
        if !protectedDataLocked {
            protectedDataLocked = true
            sessionID = UUID()
        }
        disk = nil
        snapshot = nil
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
        guard preparation == nil, !isSaving, !isLoading, !loadFailed, disk != nil else { throw LogError.unavailable }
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
        for registered in files { queueExportCleanup(registered.file) }
        retryPendingExportCleanup()
    }

    /// Keep the last successfully published snapshot for the failed-write
    /// contract, but revoke the view session and expose only the retry screen.
    /// Ordinary, demonstrably uncommitted writes do not invalidate drafts.
    private func invalidateForIntegrityFailure(_ issue: LogError) {
        if protectedDataLocked { return }
        cancelPreparation()
        preparation = nil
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
            guard !isLoading, !isSaving, disk == nil || loadFailed else { return }
            if let workerDisk {
                let session = sessionID
                isLoading = true
                let job = Task.detached(priority: .userInitiated) {
                    try Task.checkCancellation()
                    return try workerDisk().loadSnapshot()
                }
                work = job
                Task { [weak self] in
                    let result = await job.result
                    guard let self, self.sessionID == session else { return }
                    self.work = nil
                    self.isLoading = false
                    do {
                        try self.requireProtectedData()
                        let loaded = try result.get()
                        let candidate = try workerDisk()
                        try self.requireProtectedData()
                        self.disk = candidate
                        self.snapshot = loaded
                        self.loadFailed = false
                        self.loadError = nil
                    } catch {
                        if !self.dataAvailable() { self.protectedDataWillBecomeUnavailable(); return }
                        self.recordLoadFailure(error)
                    }
                }
                return
            }
            let candidate = try makeDisk()
            try requireProtectedData()
            let loaded = try candidate.loadSnapshot()
            try requireProtectedData()
            disk = candidate
            snapshot = loaded
            loadFailed = false
            loadError = nil
        } catch {
            if !dataAvailable() { protectedDataWillBecomeUnavailable(); return }
            recordLoadFailure(error)
        }
    }

    private func recordLoadFailure(_ error: Error) {
        disk = nil
        snapshot = nil
        loadFailed = true
        loadError = (error as? LogError)?.localizedDescription
    }

    private func commit(_ next: [LogEntry], session: UUID) throws {
        try requireAccess(session: session)
        guard let disk, let prior = snapshot else { throw LogError.unavailable }
        do {
            let saved = try disk.save(next, replacing: prior)
            // If the OS locked during the atomic write, do not expose the
            // decrypted result. It may already be committed; reload on unlock.
            try requireAccess(session: session)
            snapshot = saved
        } catch {
            throw handleWriteFailure(error)
        }
    }

    private func handleWriteFailure(_ error: Error) -> Error {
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
        if protectedDataLocked { return LogError.protectedDataLocked }
        return error
    }

    // Enqueue at most one live mutation. Busy state is set synchronously,
    // before another button action can capture the same draft or revision.
    func submit(_ change: LogChange, session: UUID,
                completion: @escaping @MainActor (Result<Void, Error>) -> Void) {
        do {
            try requireAccess(session: session)
            guard let prior = snapshot else { throw LogError.unavailable }
            guard let workerDisk else {
                try commit(change.applying(to: prior.records.entries), session: session)
                completion(.success(()))
                return
            }
            isSaving = true
            let job = Task.detached(priority: .userInitiated) {
                try Task.checkCancellation()
                let next = try change.applying(to: prior.records.entries)
                try Task.checkCancellation()
                return try workerDisk().save(next, replacing: prior)
            }
            work = job
            Task { [weak self] in
                let result = await job.result
                guard let self, self.sessionID == session else {
                    completion(.failure(LogError.staleSession))
                    return
                }
                self.work = nil
                self.isSaving = false
                do {
                    try self.requireAccess(session: session)
                    self.snapshot = try result.get()
                    completion(.success(()))
                } catch {
                    completion(.failure(self.handleWriteFailure(error)))
                }
            }
        } catch { completion(.failure(error)) }
    }

    func add(_ message: String, at date: Date = Date(), session: UUID) throws {
        try requireAccess(session: session)
        try commit(LogChange.add(message, date).applying(to: entries), session: session)
    }

    func edit(_ id: UUID, message: String, timestamp: Date? = nil, session: UUID) throws {
        try requireAccess(session: session)
        try commit(LogChange.edit(id, message, timestamp, expected: nil).applying(to: entries), session: session)
    }

    func delete(_ id: UUID, session: UUID) throws {
        try requireAccess(session: session)
        try commit(LogChange.delete(id, expected: nil).applying(to: entries), session: session)
    }

    func cancelPreparation() {
        // Keep the revision reserved while this session is live. Otherwise
        // a subsequent save can race a late verification failure. Cancellation
        // may also arrive after the worker finished but before actor reentry.
        preparationRevoked = true
        preparation?.cancel()
    }

    /// A worker has no file-publication authority. Cancellation, lock and
    /// an intervening session all retire its ticket before any readable write.
    func prepareExport(selected: Set<UUID>, format: ExportFormat, session: UUID) async throws -> ShareFile {
        try requireAccess(session: session)
        try Task.checkCancellation()
        guard let workerDisk, let prior = snapshot else { throw LogError.unavailable }
        let job = Task.detached(priority: .userInitiated) {
            var chosen: [LogEntry] = []
            chosen.reserveCapacity(min(selected.count, prior.records.entries.count))
            for (index, entry) in prior.records.entries.enumerated() {
                if index.isMultiple(of: 1024) { try Task.checkCancellation() }
                if selected.contains(entry.id) { chosen.append(entry) }
            }
            guard !chosen.isEmpty else { throw LogError.emptyExport }
            guard chosen.count == selected.count else { throw LogError.missingEntry }
            func verify() throws -> Data {
                do { return try workerDisk().verifyCurrent(prior) }
                catch is CancellationError { throw CancellationError() }
                catch { throw UnverifiedExport(issue: (error as? LogError) ?? .storageUnavailable) }
            }
            let revision = try verify()
            try Task.checkCancellation()
            let bytes = try Exporter.data(for: chosen, format: format)
            try Task.checkCancellation()
            let digest = SecureLogCodec.digest(bytes)
            guard try verify() == revision else { throw UnverifiedExport(issue: .staleStore) }
            try Task.checkCancellation()
            return Prepared(bytes: bytes, digest: digest, revision: revision)
        }
        preparationRevoked = false
        preparation = job
        let result = await withTaskCancellationHandler {
            await job.result
        } onCancel: {
            job.cancel()
        }
        // A confirmed integrity failure belongs to the revision, even if
        // the sheet cancelled while the result was waiting for the actor.
        // It must never revoke an unrelated session or newer revision.
        if case .failure(let failure as UnverifiedExport) = result,
           sessionID == session, snapshot?.fileDigest == prior.fileDigest {
            try requireProtectedData()
            invalidateForIntegrityFailure(failure.issue)
            throw failure.issue
        }
        guard preparation == job else { throw LogError.staleSession }
        preparation = nil
        try requireAccess(session: session)
        if preparationRevoked { throw CancellationError() }
        try Task.checkCancellation()
        let output = try result.get()
        guard snapshot?.fileDigest == output.revision else { throw LogError.staleStore }
        retryPendingExportCleanup()
        try requireAccess(session: session)
        try Task.checkCancellation()
        var produced: ShareFile?
        do {
            let file = try publishExport(output.bytes, output.digest, format) { queueExportCleanup($0) }
            produced = file
            try requireAccess(session: session)
            try Task.checkCancellation()
            exports[file.id] = (file, output.revision)
            return file
        } catch {
            if let produced { queueExportCleanup(produced) }
            if !dataAvailable() { protectedDataWillBecomeUnavailable() }
            retryPendingExportCleanup()
            if protectedDataLocked { throw LogError.protectedDataLocked }
            throw error
        }
    }

    /// Sharing always uses the current authenticated record set, not a sheet's
    /// stale copy. Each view must pass its captured session ID.
    func makeExport(selected: Set<UUID>, format: ExportFormat, session: UUID) throws -> ShareFile {
        try requireAccess(session: session)
        guard let disk, let snapshot else { throw LogError.unavailable }
        let chosen = entries.filter { selected.contains($0.id) }
        guard !chosen.isEmpty else { throw LogError.emptyExport }
        guard chosen.count == selected.count else { throw LogError.missingEntry }
        var produced: ShareFile?
        do {
            // A file changed since the view opened must not be shared from an
            // old cached snapshot. The current file and marker must agree.
            let storeDigest: Data
            do { storeDigest = try disk.verifyCurrent(snapshot) }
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
            exports[file.id] = (file, storeDigest)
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
        guard let registered = exports[file.id], let disk, let snapshot else { return false }
        let current: Data
        do {
            current = try disk.verifyCurrent(snapshot)
        } catch {
            if !dataAvailable() { protectedDataWillBecomeUnavailable() }
            else { invalidateForIntegrityFailure((error as? LogError) ?? .storageUnavailable) }
            return false
        }
        // A legitimate edit can supersede a prepared export without ending
        // this session. Retire only that export and leave other shares alone.
        let valid = current == registered.storeDigest && registered.file.matchesPreparedContents()
        do { try requireAccess(session: session) }
        catch { return false }
        guard valid else {
            finishExport(file)
            return false
        }
        return true
    }

    /// A delayed share callback can clean only its own registered file.
    /// Lock invalidation already removed any pre-lock files from the registry.
    func finishExport(_ file: ShareFile) {
        if let registered = exports.removeValue(forKey: file.id) {
            queueExportCleanup(registered.file)
        }
        retryPendingExportCleanup()
    }
}
