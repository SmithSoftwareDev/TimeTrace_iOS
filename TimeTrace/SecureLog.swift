// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import CryptoKit
import Security
import LocalAuthentication

/// The v1/v2 JSON codec is also the authenticated v3 payload codec.
/// The codec itself never writes a file.
enum LegacyLogCodec {
    private struct VersionHeader: Decodable { let version: Int }
    private struct LegacyEnvelope: Decodable {
        struct Entry: Decodable {
            let id: UUID
            let createdAt: Date
            let message: String

            private enum CodingKeys: String, CodingKey { case id, createdAt, message, timestamp }

            init(from decoder: Decoder) throws {
                let values = try decoder.container(keyedBy: CodingKeys.self)
                // Only v2 may carry a correction. Ignoring that field in a
                // mislabeled file would lose it during in-place migration.
                guard !values.contains(.timestamp) else { throw LogError.invalidStore }
                id = try values.decode(UUID.self, forKey: .id)
                createdAt = try values.decode(Date.self, forKey: .createdAt)
                message = try values.decode(String.self, forKey: .message)
            }
        }
        let version: Int
        let entries: [Entry]
    }
    private struct Envelope: Codable {
        let version: Int
        let entries: [LogEntry]
    }

    static let maxPayloadBytes = 64 * 1024 * 1024

    // Codable may collapse duplicate keys and ignore unknown fields. Neither
    // is safe during a destructive migration. Check object keys on the wire,
    // including escaped spellings. JSONDecoder still validates syntax/types.
    private static func checkFields(_ data: Data, version: Int?) throws -> [Range<Int>] {
        var rows: [Range<Int>] = []
        var startOfRow = 0
        // One bit per permitted field avoids allocating a Set for every row.
        let header = 0b000011
        let record = version == 1 ? 0b011100 : 0b111100
        try data.withUnsafeBytes { raw in
            let bytes = raw.bindMemory(to: UInt8.self)
            var stack: [Int] = []
            var i = 0
            while i < bytes.count {
                if i & 0xffff == 0 { try Task.checkCancellation() }
                let token = bytes[i]
                i += 1
                switch token {
                case 123: // {
                    guard stack.count < 2 else { throw LogError.invalidStore }
                    if stack.count == 1 { startOfRow = i - 1 }
                    stack.append(0)
                case 125: // }
                    let fields = stack.count == 1 ? header : record
                    let allowLegacy = version == nil && stack.count == 2
                    guard let found = stack.popLast(), found == fields || (allowLegacy && found == 0b011100)
                        else { throw LogError.invalidStore }
                    if stack.count == 1 { rows.append(startOfRow..<i) }
                case 34: // quoted key or value
                    let start = i
                    var escaped = false
                    while i < bytes.count && bytes[i] != 34 {
                        if bytes[i] == 92 {
                            escaped = true
                            i += 1
                        }
                        i += 1
                    }
                    guard i < bytes.count else { throw LogError.invalidStore }
                    let end = i
                    i += 1
                    while i < bytes.count && (bytes[i] == 32 || bytes[i] == 9 ||
                                                bytes[i] == 10 || bytes[i] == 13) { i += 1 }
                    guard i < bytes.count && bytes[i] == 58 else { continue }
                    guard !stack.isEmpty, end - start <= 6 * 9 else { throw LogError.invalidStore }
                    let key: String
                    if escaped {
                        key = try JSONDecoder().decode(String.self, from: Data(bytes[(start-1)...end]))
                    } else {
                        key = String(decoding: bytes[start..<end], as: UTF8.self)
                    }
                    let bit: Int
                    switch key {
                    case "version": bit = 1 << 0
                    case "entries": bit = 1 << 1
                    case "id": bit = 1 << 2
                    case "createdAt": bit = 1 << 3
                    case "message": bit = 1 << 4
                    case "timestamp": bit = 1 << 5
                    default: throw LogError.invalidStore
                    }
                    let index = stack.count - 1
                    let fields = index == 0 ? header : record
                    guard fields & bit != 0, stack[index] & bit == 0 else { throw LogError.invalidStore }
                    stack[index] |= bit
                default: break
                }
            }
            guard stack.isEmpty else { throw LogError.invalidStore }
        }
        return rows
    }

    static func validate(_ entries: [LogEntry]) throws -> [LogEntry] {
        var ids = Set<UUID>()
        ids.reserveCapacity(entries.count)
        for (index, entry) in entries.enumerated() {
            if index.isMultiple(of: 2048) { try Task.checkCancellation() }
            guard ids.insert(entry.id).inserted, Timestamp.isRepresentable(entry.createdAt),
                  Timestamp.isRepresentable(entry.timestamp),
                  (try? MessageRules.validate(entry.message)) == entry.message else {
                throw LogError.invalidStore
            }
        }
        return LogEntry.chronological(entries)
    }

    // Offsets are useful only with the exact authenticated file they came from.
    // Keep no second copy of plaintext or secret material in the live snapshot.
    struct Decoded {
        let entries: [LogEntry]
        fileprivate let ranges: [Range<Int>]?
    }

    static func decode(_ data: Data, allowV1: Bool = true) throws -> [LogEntry] {
        try decodeIndexed(data, allowV1: allowV1).entries
    }

    // Decode the exact surrounding envelope with an empty entries array,
    // then decode independent batches. Enforce the entire wire grammar at
    // every splice, including whitespace and either header field order.
    private static let batch = 2048

    private static func bounded(_ data: Data, allowV1: Bool) throws -> Decoded? {
        guard data.count >= 1024 * 1024 else { return nil }
        let rows = try checkFields(data, version: nil)
        guard let lower = rows.first?.lowerBound, let upper = rows.last?.upperBound else { return nil }
        try data.withUnsafeBytes { raw in
            let bytes = raw.bindMemory(to: UInt8.self)
            func space(_ b: UInt8) -> Bool { b == 32 || b == 9 || b == 10 || b == 13 }
            var left = lower
            var right = upper
            while left > 0 && space(bytes[left - 1]) { left -= 1 }
            while right < bytes.count && space(bytes[right]) { right += 1 }
            guard left > 0, bytes[left - 1] == 91, right < bytes.count, bytes[right] == 93
                else { throw LogError.invalidStore }
            for i in rows.indices.dropFirst() {
                var gap = rows[i - 1].upperBound
                let stop = rows[i].lowerBound
                while gap < stop && space(bytes[gap]) { gap += 1 }
                guard gap < stop, bytes[gap] == 44 else { throw LogError.invalidStore }
                gap += 1
                while gap < stop && space(bytes[gap]) { gap += 1 }
                guard gap == stop else { throw LogError.invalidStore }
            }
        }
        var frame = Data(data.prefix(lower))
        frame.append(data.dropFirst(upper))
        let decoder = JSONDecoder()
        let envelope = try decoder.decode(Envelope.self, from: frame)
        let version = envelope.version
        guard envelope.entries.isEmpty, version == 2 || (allowV1 && version == 1) else {
            throw LogError.invalidStore
        }
        // V1's custom decoder rejects a correction, and every V2 row
        // requires one. The scanner has already rejected extra keys.
        var entries = [LogEntry]()
        entries.reserveCapacity(rows.count)
        var start = 0
        while start < rows.count {
            try Task.checkCancellation()
            let first = rows[start].lowerBound
            var end = start + 1
            while end < rows.count && end - start < batch &&
                    rows[end].upperBound - first <= 2 * 1024 * 1024 { end += 1 }
            let last = rows[end - 1].upperBound
            var chunk = Data([91])
            chunk.append(data[(data.startIndex + first)..<(data.startIndex + last)])
            chunk.append(93)
            if version == 2 {
                entries += try decoder.decode([LogEntry].self, from: chunk)
            } else {
                entries += try decoder.decode([LegacyEnvelope.Entry].self, from: chunk).map {
                    LogEntry(id: $0.id, createdAt: $0.createdAt,
                             timestamp: $0.createdAt, message: $0.message)
                }
            }
            guard entries.count == end else { throw LogError.invalidStore }
            start = end
        }
        let ordered = try validate(entries)
        let indexed = version == 2 && entries.elementsEqual(ordered, by: { $0.id == $1.id })
        return Decoded(entries: ordered, ranges: indexed ? rows : nil)
    }

    static func decodeIndexed(_ data: Data, allowV1: Bool = false) throws -> Decoded {
        guard data.count <= maxPayloadBytes else { throw LogError.storageLimit }
        do {
            if let fast = try bounded(data, allowV1: allowV1) { return fast }
            let decoder = JSONDecoder()
            let entries: [LogEntry]
            let version = try decoder.decode(VersionHeader.self, from: data).version
            let rows = try checkFields(data, version: version)
            switch version {
            case 1 where allowV1:
                entries = try decoder.decode(LegacyEnvelope.self, from: data).entries.map {
                    LogEntry(id: $0.id, createdAt: $0.createdAt,
                             timestamp: $0.createdAt, message: $0.message)
                }
            case 2:
                entries = try decoder.decode(Envelope.self, from: data).entries
            default: throw LogError.invalidStore
            }
            let ordered = try validate(entries)
            let indexed = version == 2 && entries.count == rows.count &&
                entries.elementsEqual(ordered, by: { $0.id == $1.id })
            return Decoded(entries: ordered, ranges: indexed ? rows : nil)
        } catch is CancellationError { throw CancellationError() }
        catch { throw LogError.invalidStore }
    }

    /// Reuse complete, unchanged v2 objects only after authenticating the exact
    /// prior revision. A noncanonical order takes the full encoder path. Always
    /// decode and compare the whole sealed candidate before any disk mutation.
    static func encodeUpdate(_ ordered: [LogEntry], previous: Decoded, payload: Data) throws -> Data {
        guard let ranges = previous.ranges else { return try encode(ordered) }
        var positions: [UUID: Int] = [:]
        positions.reserveCapacity(previous.entries.count)
        for (index, entry) in previous.entries.enumerated() { positions[entry.id] = index }

        var next = Data("{\"entries\":[".utf8)
        next.reserveCapacity(payload.count)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        try payload.withUnsafeBytes { raw in
            let bytes = raw.bindMemory(to: UInt8.self)
            for (offset, row) in ordered.enumerated() {
                if offset.isMultiple(of: batch) { try Task.checkCancellation() }
                if offset != 0 { next.append(44) }
                if let index = positions[row.id], row.exactlyMatches(previous.entries[index]) {
                    let range = ranges[index]
                    guard range.upperBound <= bytes.count else { throw LogError.inconsistentStore }
                    next.append(contentsOf: bytes[range])
                } else {
                    _ = try validate([row])
                    next.append(try encoder.encode(row))
                }
                guard next.count <= maxPayloadBytes else { throw LogError.storageLimit }
            }
        }
        next.append(contentsOf: "],\"version\":2}".utf8)
        guard next.count <= maxPayloadBytes else { throw LogError.storageLimit }
        return next
    }

    static func encode(_ entries: [LogEntry]) throws -> Data {
        let ordered = try validate(entries)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        // Preserve the exact canonical payload bytes bound by pending
        // migration markers, including Foundation's escaping and numbers.
        var data = Data("{\"entries\":[".utf8)
        for start in stride(from: 0, to: ordered.count, by: batch) {
            try Task.checkCancellation()
            let part = try encoder.encode(Array(ordered[start..<min(ordered.count, start + batch)]))
            if start != 0 { data.append(44) }
            guard part.first == 91, part.last == 93 else { throw LogError.invalidStore }
            guard part.count - 2 <= maxPayloadBytes - data.count else { throw LogError.storageLimit }
            data.append(part.dropFirst().dropLast())
        }
        data.append(contentsOf: "],\"version\":2}".utf8)
        guard data.count <= maxPayloadBytes else { throw LogError.storageLimit }
        return data
    }
}

/// Fixed header is authenticated as AAD. CryptoKit combined format is
/// 12-byte nonce || ciphertext || 16-byte tag. No plaintext metadata.
enum SecureLogCodec {
    static let magic = Data("TimeTrace".utf8)
    static let header = magic + Data([0, 3])
    static let overhead = header.count + 12 + 16

    static func digest(_ data: Data) -> Data { Data(SHA256.hash(data: data)) }

    private static func key(_ data: Data) throws -> SymmetricKey {
        guard data.count == 32 else { throw LogError.invalidKey }
        return SymmetricKey(data: data)
    }

    static func seal(_ payload: Data, key bytes: Data) throws -> Data {
        guard payload.count <= LegacyLogCodec.maxPayloadBytes else { throw LogError.storageLimit }
        let box = try AES.GCM.seal(payload, using: key(bytes), authenticating: header)
        guard let combined = box.combined else { throw LogError.invalidStore }
        return header + combined
    }

    static func open(_ data: Data, key bytes: Data) throws -> Data {
        guard data.count > overhead, data.starts(with: header),
              data.count <= LegacyLogCodec.maxPayloadBytes + overhead else {
            throw LogError.invalidStore
        }
        let symmetricKey = try key(bytes)
        do {
            let box = try AES.GCM.SealedBox(combined: data.dropFirst(header.count))
            return try AES.GCM.open(box, using: symmetricKey, authenticating: header)
        } catch { throw LogError.authenticationFailed }
    }
}

/// Fixed-length marker frames in the device-only Keychain. The committed
/// fingerprint binds the exact authenticated file, not just its records.
/// `.ready` is the old development marker and is accepted only on load.
enum LogInitialization: Equatable {
    case fresh(Data), legacy(Data, Data), ready, committed(Data), writing(Data, Data)

    init(bytes: Data) throws {
        if bytes == Data([1]) { self = .ready }
        else if bytes.count == 33, bytes.first == 2 {
            self = .fresh(Data(bytes.dropFirst()))
        } else if bytes.count == 65, bytes.first == 3 {
            self = .legacy(Data(bytes.dropFirst().prefix(32)), Data(bytes.suffix(32)))
        } else if bytes.count == 33, bytes.first == 4 {
            self = .committed(Data(bytes.dropFirst()))
        } else if bytes.count == 65, bytes.first == 5 {
            let before = Data(bytes.dropFirst().prefix(32))
            let after = Data(bytes.suffix(32))
            guard before != after else { throw LogError.inconsistentStore }
            self = .writing(before, after)
        } else { throw LogError.inconsistentStore }
    }

    var bytes: Data {
        switch self {
        case .ready: return Data([1])
        case .fresh(let payload): return Data([2]) + payload
        case .legacy(let source, let payload): return Data([3]) + source + payload
        case .committed(let file): return Data([4]) + file
        case .writing(let before, let after): return Data([5]) + before + after
        }
    }

    var expectedPayload: Data? {
        switch self {
        case .ready, .committed, .writing: return nil
        case .fresh(let payload), .legacy(_, let payload): return payload
        }
    }
}

enum LogSecret: String {
    case key = "encryption-key-v3"
    case marker = "initialization-v3"
}

protocol LogSecrets {
    func read(_ item: LogSecret) throws -> Data?
    func insert(_ data: Data, for item: LogSecret) throws
    func replaceMarker(_ next: LogInitialization, replacing previous: LogInitialization) throws
}

/// One app-specific service; exact account per item, no shared access group,
/// no synchronization. Read attributes as well as bytes to reject misconfigured items.
struct KeychainLogSecrets: LogSecrets {
    let service: String

    private func query(_ item: LogSecret) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: item.rawValue,
         kSecAttrSynchronizable as String: false]
    }

    func read(_ item: LogSecret) throws -> Data? {
        var request = query(item)
        request[kSecReturnData as String] = true
        request[kSecReturnAttributes as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        // Preserve the fail-closed, noninteractive read without deprecated
        // Security constants on current SDKs.
        let context = LAContext()
        context.interactionNotAllowed = true
        request[kSecUseAuthenticationContext as String] = context
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw LogError.keyUnavailable }
        guard let attributes = result as? [String: Any],
              attributes[kSecAttrAccessible as String] as? String ==
                  kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String,
              let bytes = attributes[kSecValueData as String] as? Data else {
            throw LogError.invalidKey
        }
        return bytes
    }

    func insert(_ data: Data, for item: LogSecret) throws {
        var request = query(item)
        request[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        request[kSecValueData as String] = data
        guard SecItemAdd(request as CFDictionary, nil) == errSecSuccess else {
            throw LogError.keyUnavailable
        }
    }

    func replaceMarker(_ next: LogInitialization, replacing previous: LogInitialization) throws {
        // LogDisk serializes all calls in the only writer process. Recheck
        // the exact prior marker before updating the existing Keychain item.
        guard try read(.marker) == previous.bytes else { throw LogError.inconsistentStore }
        let attributes = [kSecValueData as String: next.bytes]
        guard SecItemUpdate(query(.marker) as CFDictionary, attributes as CFDictionary) == errSecSuccess else {
            throw LogError.keyUnavailable
        }
    }
}
