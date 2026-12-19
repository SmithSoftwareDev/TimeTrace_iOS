// SPDX-License-Identifier: AGPL-3.0-only
import Foundation

struct LogEntry: Codable, Equatable, Identifiable {
    let id: UUID
    let createdAt: Date
    var timestamp: Date
    var message: String

    init(id: UUID = UUID(), createdAt: Date = Date(), timestamp: Date? = nil, message: String) {
        self.id = id
        self.createdAt = createdAt
        self.timestamp = timestamp ?? createdAt
        self.message = message
    }

    static func chronological(_ entries: [LogEntry]) -> [LogEntry] {
        entries.sorted {
            if $0.timestamp == $1.timestamp {
                return $0.id.uuidString < $1.id.uuidString
            }
            return $0.timestamp < $1.timestamp
        }
    }
}

enum LogError: LocalizedError {
    case emptyMessage, messageTooLong, missingEntry, unavailable, invalidStore
    case emptyExport, pdfLayout, invalidTimestamp

    var errorDescription: String? {
        switch self {
        case .emptyMessage: return "Enter a message first."
        case .messageTooLong: return "Use at most 280 characters and 4 KB per entry."
        case .missingEntry: return "This entry no longer exists."
        case .unavailable: return "The log is unavailable. Retry loading it first."
        case .invalidStore: return "The saved log could not be read. It has not been changed."
        case .invalidTimestamp: return "Choose a valid date and time."
        case .emptyExport: return "Select at least one entry."
        case .pdfLayout: return "The PDF could not be laid out. Try a text or JSON export."
        }
    }
}

enum MessageRules {
    static let limit = 280

    static func normalize(_ text: String) -> String {
        text.components(separatedBy: .newlines)
            .joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func validate(_ text: String) throws -> String {
        let result = normalize(text)
        guard !result.isEmpty else { throw LogError.emptyMessage }
        guard result.count <= limit, result.utf8.count <= 4096 else {
            throw LogError.messageTooLong
        }
        return result
    }

    static func isValid(_ text: String) -> Bool {
        (try? validate(text)) == normalize(text)
    }
}

enum Timestamp {
    static func display(
        _ date: Date,
        locale: Locale = .autoupdatingCurrent,
        timeZone: TimeZone = .autoupdatingCurrent
    ) -> String {
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.timeZone = timeZone
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }

    static func export(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.string(from: date)
    }
}
