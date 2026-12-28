// SPDX-License-Identifier: AGPL-3.0-only
import XCTest
import PDFKit
@testable import TimeTrace

final class ExportTests: XCTestCase {
    private let early = LogEntry(createdAt: Date(timeIntervalSince1970: 0), message: "12ft")
    private let late = LogEntry(createdAt: Date(timeIntervalSince1970: 60), message: "13ft")

    func testExportSelectionLabelsDistinguishDaysAndRepeatedLocalTimes() throws {
        let iso = ISO8601DateFormatter()
        let chicago = try XCTUnwrap(TimeZone(identifier: "America/Chicago"))
        let calendar = Calendar(identifier: .gregorian)
        let locale = Locale(identifier: "en_US")
        let first = try XCTUnwrap(iso.date(from: "2024-11-03T06:30:00Z"))
        let repeated = try XCTUnwrap(iso.date(from: "2024-11-03T07:30:00Z"))
        let followingDay = try XCTUnwrap(iso.date(from: "2024-11-04T07:30:00Z"))
        func label(_ date: Date) -> String {
            Timestamp.selectionLabel(date, locale: locale, calendar: calendar, timeZone: chicago)
        }
        let clocks = [first, repeated, followingDay].map {
            Timestamp.clock($0, locale: locale, calendar: calendar, timeZone: chicago)
        }
        XCTAssertEqual(Set(clocks).count, 1)
        XCTAssertEqual(Set([first, repeated, followingDay].map(label)).count, 3)
    }

    func testExportSelectionStartsEmptyAndDoesNotAutoSelectNewRecords() {
        var selection = ExportSelection()
        XCTAssertTrue(selection.liveIDs(in: [early, late]).isEmpty)
        selection.toggle(early.id, in: [early])
        XCTAssertEqual(selection.liveIDs(in: [early, late]), [early.id])
        selection.reconcile(with: [late])
        XCTAssertTrue(selection.ids.isEmpty)
        selection.toggle(early.id, in: [late])
        XCTAssertTrue(selection.ids.isEmpty)
    }

    func testExportSelectAllIsExplicitAndDeselectsOnlyCurrentIDs() {
        var selection = ExportSelection()
        selection.toggleAll(in: [early, late])
        XCTAssertEqual(selection.ids, [early.id, late.id])
        let newer = LogEntry(message: "New synthetic")
        XCTAssertEqual(selection.liveIDs(in: [early, late, newer]), [early.id, late.id])
        selection.toggleAll(in: [late, newer])
        XCTAssertEqual(selection.ids, [late.id, newer.id])
        selection.toggleAll(in: [late, newer])
        XCTAssertTrue(selection.ids.isEmpty)
        selection.toggleAll(in: [])
        XCTAssertTrue(selection.ids.isEmpty)
    }

    @MainActor
    func testDeliberateSelectionExportsOnlyLiveChosenRecord() async throws {
        var selection = ExportSelection()
        let entries = [early, late]
        XCTAssertThrowsError(try Exporter.data(for: entries.filter {
            selection.liveIDs(in: entries).contains($0.id)
        }, format: .text))
        selection.toggle(late.id, in: entries)
        let selected = selection.liveIDs(in: entries)
        let data = try Exporter.data(for: entries.filter { selected.contains($0.id) }, format: .text)
        let result = try XCTUnwrap(String(data: data, encoding: .utf8))
        XCTAssertTrue(result.contains(late.message))
        XCTAssertFalse(result.contains(early.message))
        selection.clear()
        XCTAssertTrue(selection.liveIDs(in: entries).isEmpty)
    }

    @MainActor
    func testMarkdownIsChronologicalAndEscapesMarkup() async throws {
        let markup = LogEntry(createdAt: early.createdAt, message: "*bold* <tag> [x](url)")
        let bytes = try Exporter.data(for: [late, markup], format: .markdown)
        let text = try XCTUnwrap(String(data: bytes, encoding: .utf8))
        XCTAssertEqual(text, "# TimeTrace\n\n- \\*bold\\* \\<tag\\> \\[x\\]\\(url\\) — 1970-01-01T00:00:00.000Z\n- 13ft — 1970-01-01T00:01:00.000Z\n")
    }

    @MainActor
    func testTextIsChronological() async throws {
        let data = try Exporter.data(for: [late, early], format: .text)
        XCTAssertEqual(String(data: data, encoding: .utf8),
                       "12ft — 1970-01-01T00:00:00.000Z\n13ft — 1970-01-01T00:01:00.000Z\n")
    }

    @MainActor
    func testJSONIsChronologicalAndContainsOnlyExportFields() async throws {
        let data = try Exporter.data(for: [late, early], format: .json)
        let raw = try JSONSerialization.jsonObject(with: data)
        let records = try XCTUnwrap(raw as? [[String: String]])
        XCTAssertEqual(records, [
            ["message": "12ft", "timestamp": "1970-01-01T00:00:00.000Z"],
            ["message": "13ft", "timestamp": "1970-01-01T00:01:00.000Z"]
        ])
    }

    @MainActor
    func testPDFContainsReadableMessagesAndTimestampsInOrder() async throws {
        let data = try Exporter.data(for: [late, early], format: .pdf)
        XCTAssertTrue(data.starts(with: Data("%PDF".utf8)))
        let pdf = try XCTUnwrap(PDFDocument(data: data))
        let text = try XCTUnwrap(pdf.string)
        let start = try XCTUnwrap(text.range(of: "12ft"))
        let end = try XCTUnwrap(text.range(of: "13ft"))
        XCTAssertLessThan(start.lowerBound, end.lowerBound)
        XCTAssertTrue(text.contains("1970-01-01T00:00:00.000Z"))
        XCTAssertTrue(text.contains("1970-01-01T00:01:00.000Z"))
    }

    @MainActor
    func testPDFPaginatesWithoutDroppingEntries() async throws {
        let entries = (0..<160).map { i in
            LogEntry(createdAt: Date(timeIntervalSince1970: Double(i)), message: "Entry number \(i);")
        }
        let data = try Exporter.data(for: Array(entries.reversed()), format: .pdf)
        let pdf = try XCTUnwrap(PDFDocument(data: data))
        XCTAssertGreaterThan(pdf.pageCount, 1)
        let text = try XCTUnwrap(pdf.string)
        for entry in entries { XCTAssertTrue(text.contains(entry.message), entry.message) }
    }

    @MainActor
    func testAllFormatsRejectEmptySelection() async {
        for format in ExportFormat.allCases {
            XCTAssertThrowsError(try Exporter.data(for: [], format: format))
        }
    }

    @MainActor
    func testSelectedExportAndTemporaryFileCleanup() async throws {
        // Exporter receives only the selected entries from the view.
        let chosen = [late, early].filter { $0.id == late.id }
        for format in ExportFormat.allCases {
            let file = try ExportFiles.make(entries: chosen, format: format)
            defer { file.cleanup() }
            XCTAssertEqual(file.url.pathExtension, format.rawValue)
            XCTAssertTrue(FileManager.default.fileExists(atPath: file.url.path))
            if format == .pdf {
                let pdf = try XCTUnwrap(PDFDocument(url: file.url))
                let text = try XCTUnwrap(pdf.string)
                XCTAssertTrue(text.contains("13ft"))
                XCTAssertFalse(text.contains("12ft"))
            } else {
                let text = try String(contentsOf: file.url, encoding: .utf8)
                XCTAssertTrue(text.contains("13ft"))
                XCTAssertFalse(text.contains("12ft"))
            }
            file.cleanup()
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.url.path))
        }
    }
    @MainActor
    func testEveryExportUsesCorrectedTimestampsAndOrder() async throws {
        let first = LogEntry(createdAt: Date(timeIntervalSince1970: 180),
                             timestamp: Date(timeIntervalSince1970: 0), message: "Corrected")
        let second = LogEntry(createdAt: Date(timeIntervalSince1970: 120),
                              timestamp: Date(timeIntervalSince1970: 60), message: "Next")
        for format in ExportFormat.allCases {
            let data = try Exporter.data(for: [second, first], format: format)
            let text: String
            if format == .pdf {
                text = try XCTUnwrap(PDFDocument(data: data)?.string)
            } else {
                text = try XCTUnwrap(String(data: data, encoding: .utf8))
            }
            XCTAssertTrue(text.contains("1970-01-01T00:00:00.000Z"))
            XCTAssertTrue(text.contains("1970-01-01T00:01:00.000Z"))
            XCTAssertFalse(text.contains("1970-01-01T00:03:00.000Z"))
            XCTAssertFalse(text.contains("1970-01-01T00:02:00.000Z"))
            let correctedRange = try XCTUnwrap(text.range(of: "Corrected"))
            let nextRange = try XCTUnwrap(text.range(of: "Next"))
            XCTAssertLessThan(correctedRange.lowerBound, nextRange.lowerBound)
        }
    }

    @MainActor
    func testSelectedUnicodeDuplicatesAllFormatsAndPagedRendering() async throws {
        let rows = (0..<96).map { i in
            LogEntry(createdAt: Date(timeIntervalSince1970: 900_000),
                     timestamp: Date(timeIntervalSince1970: Double(i)),
                     message: "Item\(1000+i)  👩🏽‍🚀 cafe\u{301} " + String(repeating: "wrap ", count: 48) + "end")
        }
        let duplicate = LogEntry(createdAt: rows[0].createdAt,
                                 timestamp: rows[0].timestamp, message: rows[0].message)
        for format in ExportFormat.allCases {
            let bytes = try Exporter.data(for: [duplicate] + Array(rows.reversed()), format: format)
            let text: String
            if format == .pdf {
                let pdf = try XCTUnwrap(PDFDocument(data: bytes))
                XCTAssertGreaterThan(pdf.pageCount, 1)
                for i in 0..<pdf.pageCount {
                    let page = try XCTUnwrap(pdf.page(at: i))
                    XCTAssertGreaterThan(page.numberOfCharacters, 0)
                    let image = page.thumbnail(of: CGSize(width: 150, height: 200), for: .mediaBox)
                    XCTAssertGreaterThan(image.size.height, 0)
                }
                text = try XCTUnwrap(pdf.string)
            } else {
                text = try XCTUnwrap(String(data: bytes, encoding: .utf8))
                XCTAssertTrue(text.contains("👩🏽‍🚀"))
            }
            XCTAssertEqual(text.components(separatedBy: "Item1000").count, 3)
            for i in rows.indices {
                XCTAssertTrue(text.contains("Item\(1000+i)"))
                XCTAssertTrue(text.contains(Timestamp.export(rows[i].timestamp)))
                XCTAssertFalse(text.contains(rows[i].id.uuidString))
            }
            XCTAssertFalse(text.contains(Timestamp.export(rows[0].createdAt)))
        }
    }

}
