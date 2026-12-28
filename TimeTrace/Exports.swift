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

@MainActor
enum Exporter {
    private struct Record: Encodable {
        let message: String
        let timestamp: String
    }

    static func data(for entries: [LogEntry], format: ExportFormat) throws -> Data {
        guard !entries.isEmpty else { throw LogError.emptyExport }
        let formatter = Timestamp.exportFormatter()
        let records = LogEntry.chronological(entries).map {
            Record(message: $0.message, timestamp: Timestamp.export($0.timestamp, using: formatter))
        }
        switch format {
        case .json:
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
            return try encoder.encode(records)
        case .markdown:
            let rows = records.map { "- \(escapeMarkdown($0.message)) — \($0.timestamp)" }
            return Data(("# TimeTrace\n\n" + rows.joined(separator: "\n") + "\n").utf8)
        case .text:
            let rows = records.map { "\($0.message) — \($0.timestamp)" }
            return Data((rows.joined(separator: "\n") + "\n").utf8)
        case .pdf:
            return try pdf(records)
        }
    }

    // CommonMark permits backslash escaping all ASCII punctuation.
    private static func escapeMarkdown(_ message: String) -> String {
        let punctuation = CharacterSet(charactersIn:
            "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
        )
        return message.unicodeScalars.map {
            punctuation.contains($0) ? "\\\($0)" : String($0)
        }.joined()
    }

    private static func pdf(_ records: [Record]) throws -> Data {
        let document = NSMutableAttributedString(string: "TimeTrace\n\n", attributes: [
            .font: UIFont.boldSystemFont(ofSize: 21), .foregroundColor: UIColor.black
        ])
        for record in records {
            document.append(NSAttributedString(string: record.message + "\n", attributes: [
                .font: UIFont.systemFont(ofSize: 13), .foregroundColor: UIColor.black
            ]))
            document.append(NSAttributedString(string: record.timestamp + "\n\n", attributes: [
                .font: UIFont.systemFont(ofSize: 10), .foregroundColor: UIColor.darkGray
            ]))
        }
        let bounds = CGRect(x: 0, y: 0, width: 612, height: 792)
        let frameBounds = bounds.insetBy(dx: 42, dy: 42)
        let framesetter = CTFramesetterCreateWithAttributedString(document as CFAttributedString)
        let renderer = UIGraphicsPDFRenderer(bounds: bounds)
        var stalled = false
        let result = renderer.pdfData { context in
            var offset = 0
            while offset < document.length {
                context.beginPage()
                let cg = context.cgContext
                cg.saveGState()
                cg.translateBy(x: 0, y: bounds.height)
                cg.scaleBy(x: 1, y: -1)
                cg.textMatrix = .identity
                let path = CGPath(rect: frameBounds, transform: nil)
                let frame = CTFramesetterCreateFrame(
                    framesetter, CFRange(location: offset, length: 0), path, nil
                )
                let visible = CTFrameGetVisibleStringRange(frame)
                guard visible.length > 0 else {
                    cg.restoreGState()
                    stalled = true
                    break
                }
                CTFrameDraw(frame, cg)
                cg.restoreGState()
                offset += visible.length
            }
        }
        guard !stalled else { throw LogError.pdfLayout }
        return result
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
        let folder = root.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let url = folder.appendingPathComponent("TimeTrace.\(format.rawValue)")
        let file = ShareFile(url: url, size: data.count, digest: SecureLogCodec.digest(data))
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
