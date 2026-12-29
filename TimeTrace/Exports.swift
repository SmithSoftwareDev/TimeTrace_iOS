// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import CryptoKit
import UIKit
import CoreText

enum ExportFormat: String, CaseIterable, Identifiable {
    case markdown = "md"
    case json = "json"
    case text = "txt"
    case pdf = "pdf"

    var id: String { rawValue }
    var title: String {
        switch self {
        case .markdown: return "Markdown (.md)"
        case .json: return "JSON (.json)"
        case .text: return "Plain text (.txt)"
        case .pdf: return "PDF (.pdf)"
        }
    }
}

enum Exporter {
    private struct Record: Encodable {
        let message: String
        let timestamp: String
    }

    static func data(for entries: [LogEntry], format: ExportFormat) throws -> Data {
        guard !entries.isEmpty else { throw LogError.emptyExport }
        let formatter = Timestamp.exportFormatter()
        let ordered = LogEntry.chronological(entries)
        var bytes = Data()
        if format == .markdown { bytes.append(contentsOf: "# TimeTrace\n\n".utf8) }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        var records: [Record] = []
        for (index, entry) in ordered.enumerated() {
            if index.isMultiple(of: 128) { try Task.checkCancellation() }
            let stamp = Timestamp.export(entry.timestamp, using: formatter)
            switch format {
            case .json, .pdf:
                records.append(Record(message: entry.message, timestamp: stamp))
                if format == .json && (records.count == 1024 || index == ordered.count - 1) {
                    let part = try encoder.encode(records)
                    guard part.first == 91, part.last == 93 else { throw LogError.invalidStore }
                    // Join complete pretty-printed array bodies without a second
                    // document-sized object graph.
                    if !bytes.isEmpty {
                        guard bytes.last == 10 else { throw LogError.invalidStore }
                        bytes.removeLast()
                        bytes.append(44)
                    } else { bytes.append(91) }
                    bytes.append(part.dropFirst().dropLast())
                    records.removeAll(keepingCapacity: true)
                }
            case .markdown, .text:
                if format == .markdown {
                    bytes.append(contentsOf: "- ".utf8)
                    // CommonMark escapes only single-byte ASCII punctuation.
                    var line = [UInt8]()
                    line.reserveCapacity(entry.message.utf8.count)
                    for byte in entry.message.utf8 {
                        switch byte {
                        case 33...47, 58...64, 91...96, 123...126: line.append(92)
                        default: break
                        }
                        line.append(byte)
                    }
                    bytes.append(contentsOf: line)
                } else {
                    bytes.append(contentsOf: entry.message.utf8)
                }
                bytes.append(contentsOf: " — ".utf8)
                bytes.append(contentsOf: stamp.utf8)
                bytes.append(10)
            }
        }
        try Task.checkCancellation()
        if format == .pdf { return try pdf(records) }
        if format == .json { bytes.append(93) }
        return bytes
    }

    // Use worker-local Core Graphics and Core Text objects only. Lay out
    // bounded groups, checking cancellation between pages and groups.
    private static func pdf(_ records: [Record]) throws -> Data {
        var bounds = CGRect(x: 0, y: 0, width: 612, height: 792)
        let path = CGPath(rect: bounds.insetBy(dx: 42, dy: 42), transform: nil)
        let result = NSMutableData()
        guard let consumer = CGDataConsumer(data: result as CFMutableData),
              let context = CGContext(consumer: consumer, mediaBox: &bounds, nil),
              let title = CTFontCreateUIFontForLanguage(.emphasizedSystem, 21, nil),
              let body = CTFontCreateUIFontForLanguage(.system, 13, nil),
              let time = CTFontCreateUIFontForLanguage(.system, 10, nil) else { throw LogError.pdfLayout }
        func styled(_ text: String, _ font: CTFont, gray: CGFloat = 0) -> NSAttributedString {
            NSAttributedString(string: text, attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font,
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(gray: gray, alpha: 1)
            ])
        }
        for first in stride(from: 0, to: records.count, by: 128) {
            try Task.checkCancellation()
            try autoreleasepool {
                let document = NSMutableAttributedString(string: "")
                if first == 0 { document.append(styled("TimeTrace\n\n", title)) }
                for record in records[first..<min(first + 128, records.count)] {
                    document.append(styled(record.message + "\n", body))
                    document.append(styled(record.timestamp + "\n\n", time, gray: 0.33))
                }
                let layout = CTFramesetterCreateWithAttributedString(document as CFAttributedString)
                var offset = 0
                while offset < document.length {
                    try Task.checkCancellation()
                    let frame = CTFramesetterCreateFrame(layout, CFRange(location: offset, length: 0), path, nil)
                    let visible = CTFrameGetVisibleStringRange(frame)
                    guard visible.location == offset, visible.length > 0,
                          visible.length <= document.length - offset else { throw LogError.pdfLayout }
                    context.beginPDFPage(nil)
                    context.saveGState()
                    context.textMatrix = .identity
                    CTFrameDraw(frame, context)
                    context.restoreGState()
                    context.endPDFPage()
                    offset += visible.length
                }
            }
        }
        context.closePDF()
        guard result.length > 0 else { throw LogError.pdfLayout }
        return result as Data
    }
}

struct ShareFile: Identifiable {
    let url: URL
    fileprivate let size: Int
    fileprivate let digest: Data
    var id: URL { url }

    func matchesPreparedContents() -> Bool {
        do {
            let root = url.deletingLastPathComponent().deletingLastPathComponent()
            try PrivateFiles.requireDirectory(root)
            let valid = try PrivateFiles.read(url, size: size) { handle in
                var hash = SHA256()
                var remaining = size
                while remaining > 0 {
                    guard let chunk = try handle.read(upToCount: min(remaining, 256 * 1024)),
                          !chunk.isEmpty else { return false }
                    hash.update(data: chunk)
                    remaining -= chunk.count
                }
                guard (try handle.read(upToCount: 1))?.isEmpty != false else { return false }
                return Data(hash.finalize()) == digest
            }
            try PrivateFiles.requireDirectory(root)
            return valid
        } catch { return false }
    }

    @discardableResult
    func cleanup() -> Bool {
        do {
            let folder = url.deletingLastPathComponent()
            let root = folder.deletingLastPathComponent()
            // A missing root is already clean. Never traverse a redirected one.
            let metadata = try FileManager.default.attributesOfItem(atPath: root.path)
            guard metadata[.type] as? FileAttributeType == .typeDirectory else { return false }
            try PrivateFiles.requireDirectory(root)
            try FileManager.default.removeItem(at: folder)
            return true
        } catch let error as CocoaError where error.code == .fileNoSuchFile ||
            error.code == .fileReadNoSuchFile {
            return true // Already gone.
        } catch { return false }
    }
}

@MainActor
enum ExportFiles {
    private static var root: URL {
        FileManager.default.temporaryDirectory.appendingPathComponent(
            "MomentLineExports", isDirectory: true
        )
    }

    @discardableResult
    static func removeAbandonedFiles() -> Bool {
        do {
            try FileManager.default.removeItem(at: root)
            return true
        } catch let error as CocoaError where error.code == .fileNoSuchFile ||
            error.code == .fileReadNoSuchFile {
            return true
        } catch { return false }
    }

    static func make(entries: [LogEntry], format: ExportFormat,
                     onCleanupFailure: (ShareFile) -> Void = { _ in }) throws -> ShareFile {
        let data = try Exporter.data(for: entries, format: format)
        return try publish(data, digest: SecureLogCodec.digest(data), format: format,
                           onCleanupFailure: onCleanupFailure)
    }

    static func publish(_ data: Data, digest: Data, format: ExportFormat,
                        onCleanupFailure: (ShareFile) -> Void) throws -> ShareFile {
        let folder = root.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let url = folder.appendingPathComponent("TimeTrace.\(format.rawValue)")
        let file = ShareFile(url: url, size: data.count, digest: digest)
        do {
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                    attributes: [.protectionKey: FileProtectionType.complete])
            try PrivateFiles.requireDirectory(root)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false,
                                                    attributes: [.protectionKey: FileProtectionType.complete])
            try PrivateFiles.requireDirectory(folder)
            try data.write(to: url, options: [.atomic, .completeFileProtection])
            return file
        } catch {
            if !file.cleanup() { onCleanupFailure(file) }
            throw error
        }
    }
}
