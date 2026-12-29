// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import Darwin

/// Sandbox-owned children of Application Support and tmp. Refuse aliases
/// before writing. Bind reads to one descriptor, then recheck the path.
enum PrivateFiles {
    static func requireDirectory(_ url: URL) throws {
        let fd = open(url.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw LogError.storageUnavailable }
        close(fd)
    }

    static func read<T>(_ url: URL, size: Int? = nil,
                        using body: (FileHandle) throws -> T) throws -> T {
        let directory = url.deletingLastPathComponent()
        let parent = open(directory.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard parent >= 0 else { throw LogError.storageUnavailable }
        defer { close(parent) }
        let fd = openat(parent, url.lastPathComponent, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { throw LogError.storageUnavailable }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? file.close() }
        var before = stat()
        guard fstat(fd, &before) == 0, before.st_mode & mode_t(S_IFMT) == mode_t(S_IFREG),
              before.st_nlink == 1, size.map({ Int64($0) == before.st_size }) ?? true else {
            throw LogError.invalidStore
        }
        let value = try body(file)
        var after = stat()
        try requireDirectory(directory)
        guard lstat(url.path, &after) == 0, after.st_nlink == 1,
              after.st_dev == before.st_dev, after.st_ino == before.st_ino,
              after.st_size == before.st_size else { throw LogError.invalidStore }
        return value
    }
}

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

    // String equality alone treats distinct UTF-8 spellings as equivalent.
    func exactlyMatches(_ other: LogEntry) -> Bool {
        self == other && message.utf8.elementsEqual(other.message.utf8)
    }

    static func chronological(_ entries: [LogEntry]) -> [LogEntry] {
        func earlier(_ lhs: LogEntry, _ other: LogEntry) -> Bool {
            if lhs.timestamp == other.timestamp {
                // UUID text has fixed-width hexadecimal groups in byte order.
                // The same ordering needs no temporary strings for tied instants.
                let rhs = other.id.uuid
                return withUnsafeBytes(of: lhs.id.uuid) { left in
                    withUnsafeBytes(of: rhs) { right in left.lexicographicallyPrecedes(right) }
                }
            }
            return lhs.timestamp < other.timestamp
        }
        for i in entries.indices.dropFirst() where earlier(entries[i], entries[i - 1]) {
            return entries.sorted(by: earlier)
        }
        return entries
    }
}

/// Calendar-day sections use corrected event instants, not creation dates.
struct TimelineDay: Identifiable, Equatable {
    let day: Date
    var entries: [LogEntry]
    // A civil date can occur in two nonadjacent runs when clocks roll back
    // over midnight. The leading entry is unique even for a repeated day.
    let id: UUID

    static func newestFirst(_ entries: [LogEntry], calendar: Calendar,
                            timeZone: TimeZone) -> [TimelineDay] {
        var local = calendar
        local.timeZone = timeZone
        var days: [TimelineDay] = []
        // The offset can roll back across local midnight. Recompute the
        // calendar boundary on any offset or civil-day change. Equal wall
        // dates in nonadjacent runs must remain separate in event order.
        var previous: (offset: Int, day: Double)?
        for entry in LogEntry.chronological(entries).reversed() {
            let instant = entry.timestamp
            let offset = timeZone.secondsFromGMT(for: instant)
            // Whole seconds before adding the offset avoid rounding an
            // instant just before midnight into the following day.
            let wall = instant.timeIntervalSinceReferenceDate.rounded(.down) + Double(offset)
            let number = (wall / 86_400).rounded(.down)
            if previous?.offset != offset || previous?.day != number {
                previous = (offset, number)
                let day = local.startOfDay(for: instant)
                if days.last?.day != day {
                    days.append(TimelineDay(day: day, entries: [entry], id: entry.id))
                    continue
                }
            }
            days[days.count - 1].entries.append(entry)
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
    case protectedDataLocked, staleSession, staleEntry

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
        case .staleEntry: return "This entry changed. Reopen it before editing or deleting."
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
        let scalars = text.unicodeScalars
        if let first = scalars.first, let last = scalars.last,
           !CharacterSet.whitespacesAndNewlines.contains(first),
           !CharacterSet.whitespacesAndNewlines.contains(last),
           !scalars.contains(where: CharacterSet.newlines.contains) { return text }
        return text.components(separatedBy: .newlines)
            .joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func validate(_ text: String) throws -> String {
        let result = normalize(text)
        guard !result.isEmpty else { throw LogError.emptyMessage }
        // A grapheme occupies at least one UTF-8 byte. Only longer messages
        // need segmentation, and only within the existing storage limit.
        let size = result.utf8.count
        guard size <= 4096, size <= limit || result.count <= limit else {
            throw LogError.messageTooLong
        }
        return result
    }

    static func isValid(_ text: String) -> Bool {
        (try? validate(text)) == normalize(text)
    }
}

enum Timestamp {
    // UTC event dates must fit the four-digit years used by our exports.
    static func isRepresentable(_ date: Date) -> Bool {
        let seconds = date.timeIntervalSinceReferenceDate
        return seconds.isFinite && seconds >= -63_113_904_000 && seconds < 252_423_993_600
    }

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

    static func exportFormatter() -> DateFormatter {
        // Use Gregorian dates even before the historical 1582 calendar change.
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.gregorianStartDate = Date(timeIntervalSinceReferenceDate: -64_000_000_000)
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
        return formatter
    }

    static func export(_ date: Date, using formatter: DateFormatter = exportFormatter()) -> String {
        // Nearest-millisecond rounding must never turn a valid instant in
        // the last millisecond of year 9999 into a five-digit year.
        let last = Date(timeIntervalSinceReferenceDate: 252_423_993_599.999)
        return formatter.string(from: isRepresentable(date) ? min(last, date) : date)
    }
}
