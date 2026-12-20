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

/// Calendar-day sections use corrected event instants, not creation dates.
struct TimelineDay: Identifiable, Equatable {
    let day: Date
    var entries: [LogEntry]
    var id: Date { day }

    static func newestFirst(_ entries: [LogEntry], calendar: Calendar,
                            timeZone: TimeZone) -> [TimelineDay] {
        var local = calendar
        local.timeZone = timeZone
        var days: [TimelineDay] = []
        // Reverse the same canonical order used by storage and export,
        // retaining its deterministic UUID tie-break.
        for entry in LogEntry.chronological(entries).reversed() {
            let day = local.startOfDay(for: entry.timestamp)
            if days.last?.day == day {
                days[days.count - 1].entries.append(entry)
            } else {
                days.append(TimelineDay(day: day, entries: [entry]))
            }
        }
        return days
    }
}

/// Selection starts empty in every new sheet and never silently selects
/// newly added records. Only current IDs may be shared.
struct ExportSelection: Equatable {
    private(set) var ids: Set<UUID> = []

    func liveIDs(in entries: [LogEntry]) -> Set<UUID> {
        ids.intersection(entries.map(\.id))
    }

    mutating func reconcile(with entries: [LogEntry]) {
        ids = liveIDs(in: entries)
    }

    mutating func toggle(_ id: UUID, in entries: [LogEntry]) {
        reconcile(with: entries)
        guard entries.contains(where: { $0.id == id }) else { return }
        if ids.contains(id) { ids.remove(id) }
        else { ids.insert(id) }
    }

    mutating func toggleAll(in entries: [LogEntry]) {
        let available = Set(entries.map(\.id))
        let current = ids.intersection(available)
        ids = current == available ? [] : available
    }

    mutating func clear() { ids.removeAll() }
}

enum LogError: LocalizedError {
    case emptyMessage, messageTooLong, missingEntry, unavailable, invalidStore
    case emptyExport, pdfLayout, invalidTimestamp
    case invalidKey, missingKey, keyUnavailable, authenticationFailed
    case inconsistentStore, missingStore, storageLimit, staleStore
    case storageUnavailable, writeFailed, commitUncertain
    case protectedDataLocked, staleSession

    var errorDescription: String? {
        switch self {
        case .emptyMessage: return "Enter a message first."
        case .messageTooLong: return "Use at most 280 characters and 4 KB per entry."
        case .missingEntry: return "This entry no longer exists."
        case .unavailable: return "The log is unavailable. Retry loading it first."
        case .invalidStore: return "The saved log could not be read. It has not been changed."
        case .invalidKey, .missingKey: return "The log key is missing or invalid. The saved file was not replaced."
        case .keyUnavailable: return "Secure storage is unavailable. Try again while the device is unlocked."
        case .authenticationFailed: return "The saved log could not be authenticated. It was not replaced."
        case .inconsistentStore, .missingStore: return "The saved log and secure storage state do not agree. No automatic reset was performed."
        case .storageLimit: return "The log exceeds the supported storage size. No automatic deletion was performed."
        case .staleStore: return "The saved log changed. Retry loading it before making changes."
        case .storageUnavailable: return "The saved log could not be verified. Retry while your device is unlocked."
        case .writeFailed: return "The change was not saved. Your previous log is intact; try again."
        case .commitUncertain: return "The storage update could not be confirmed. Reload and check the saved log before trying again."
        case .protectedDataLocked: return "Device data is locked. Unlock and reopen the log to check its saved state."
        case .staleSession: return "This session ended. Reopen the log before making changes."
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

    static func clock(_ date: Date, locale: Locale, calendar: Calendar,
                      timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.calendar = calendar
        formatter.timeZone = timeZone
        formatter.dateStyle = .none
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }

    static func day(_ date: Date, locale: Locale, calendar: Calendar,
                    timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.calendar = calendar
        formatter.timeZone = timeZone
        formatter.dateStyle = .full
        formatter.timeStyle = .none
        return formatter.string(from: date)
    }

    static func dayTitle(_ date: Date, now: Date, locale: Locale,
                         calendar: Calendar, timeZone: TimeZone) -> String {
        var local = calendar
        local.timeZone = timeZone
        if local.isDate(date, inSameDayAs: now) { return "Today" }
        if let yesterday = local.date(byAdding: .day, value: -1, to: local.startOfDay(for: now)),
           local.isDate(date, inSameDayAs: yesterday) { return "Yesterday" }
        return day(date, locale: locale, calendar: calendar, timeZone: timeZone)
    }

    static func selectionLabel(_ date: Date, locale: Locale, calendar: Calendar,
                               timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.calendar = calendar
        formatter.timeZone = timeZone
        formatter.dateStyle = .medium
        formatter.timeStyle = .long
        return formatter.string(from: date)
    }

    static func spoken(_ date: Date, locale: Locale, calendar: Calendar,
                       timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.calendar = calendar
        formatter.timeZone = timeZone
        formatter.dateStyle = .full
        // Include the zone and seconds so repeated fall-back times can be
        // distinguished by VoiceOver while the visual clock stays compact.
        formatter.timeStyle = .long
        return formatter.string(from: date)
    }

    static func export(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.string(from: date)
    }
}
