// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import CryptoKit
import Security

/// The v1/v2 JSON codec is also the authenticated v3 payload codec.
/// The codec itself never writes a file.
enum LegacyLogCodec {
    private struct VersionHeader: Decodable { let version: Int }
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

    static let maxPayloadBytes = 64 * 1024 * 1024

    static func validate(_ entries: [LogEntry]) throws -> [LogEntry] {
        guard Set(entries.map(\.id)).count == entries.count,
              entries.allSatisfy({
                  $0.createdAt.timeIntervalSinceReferenceDate.isFinite &&
                  $0.timestamp.timeIntervalSinceReferenceDate.isFinite &&
                  (try? MessageRules.validate($0.message)) == $0.message
              }) else { throw LogError.invalidStore }
        return LogEntry.chronological(entries)
    }

    static func decode(_ data: Data, allowV1: Bool = true) throws -> [LogEntry] {
        guard data.count <= maxPayloadBytes else { throw LogError.storageLimit }
        do {
            let decoder = JSONDecoder()
            let entries: [LogEntry]
            switch try decoder.decode(VersionHeader.self, from: data).version {
            case 1 where allowV1:
                entries = try decoder.decode(LegacyEnvelope.self, from: data).entries.map {
                    LogEntry(id: $0.id, createdAt: $0.createdAt,
                             timestamp: $0.createdAt, message: $0.message)
                }
            case 2:
                entries = try decoder.decode(Envelope.self, from: data).entries
            default: throw LogError.invalidStore
            }
            return try validate(entries)
        } catch { throw LogError.invalidStore }
    }

    static func encode(_ entries: [LogEntry]) throws -> Data {
        let ordered = try validate(entries)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let data = try encoder.encode(Envelope(version: 2, entries: ordered))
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
            let box = try AES.GCM.SealedBox(combined: Data(data.dropFirst(header.count)))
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
        request[kSecUseAuthenticationUI as String] = kSecUseAuthenticationUIFail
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
