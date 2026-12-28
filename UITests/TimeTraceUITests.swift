// SPDX-License-Identifier: AGPL-3.0-only
import Foundation
import XCTest

#if !targetEnvironment(simulator)
#error("UI qualification requires a disposable simulator")
#endif

/// One new, unsigned, account-free simulator per matrix job. Use the real
/// store and Keychain. Never erase a pre-existing installation to start a test.
final class TimeTraceUITests: XCTestCase {
    @MainActor private func launch(accessibility: Bool = false) -> XCUIApplication {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
        let app = XCUIApplication()
        app.launchArguments = ["-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        if accessibility {
            app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        }
        app.launch()
        empty(app)
        return app
    }

    @MainActor private func empty(_ app: XCUIApplication) {
        XCTAssertTrue(app.descendants(matching: .any)["timeline.empty"].firstMatch.waitForExistence(timeout: 12))
        XCTAssertFalse(app.buttons["timeline.export"].isEnabled)
        XCTAssertFalse(app.buttons["compose.save"].isEnabled)
        XCTAssertEqual(app.buttons.matching(identifier: "timeline.row").count, 0)
    }

    @MainActor private func ready(_ element: XCUIElement, timeout: TimeInterval = 10) {
        let condition = NSPredicate(format: "exists == true AND hittable == true")
        let waiter = XCTNSPredicateExpectation(predicate: condition, object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [waiter], timeout: timeout), .completed)
    }

    @MainActor private func tap(_ element: XCUIElement) {
        ready(element)
        XCTAssertTrue(element.isEnabled)
        element.tap()
    }

    @MainActor private func row(_ app: XCUIApplication, _ message: String, export: Bool = false) -> XCUIElement {
        app.buttons.matching(identifier: export ? "export.row" : "timeline.row")
            .matching(NSPredicate(format: "label == %@", message)).firstMatch
    }

    @MainActor private func add(_ app: XCUIApplication, _ message: String, keyboard: Bool = false) {
        let draft = app.textFields["compose.message"]
        tap(draft)
        draft.typeText(message)
        let save = app.buttons["compose.save"]
        ready(save)
        XCTAssertTrue(save.isEnabled)
        XCTAssertGreaterThanOrEqual(save.frame.height, 44)
        XCTAssertGreaterThanOrEqual(save.frame.width, 44)
        if keyboard {
            let keys = app.keyboards.firstMatch
            XCTAssertTrue(keys.waitForExistence(timeout: 5))
            XCTAssertLessThanOrEqual(save.frame.maxY, keys.frame.minY + 1)
            tap(keys.buttons["Done"])
        } else {
            tap(save)
        }
        ready(row(app, message))
        XCTAssertFalse(save.isEnabled)
        XCTAssertFalse((row(app, message).value as? String ?? "").isEmpty)
    }

    @MainActor private func remove(_ app: XCUIApplication, _ message: String, cancel: Bool = false) {
        let entry = row(app, message)
        ready(entry)
        entry.swipeLeft()
        tap(app.buttons["timeline.delete"].firstMatch)
        let confirm = app.buttons["Delete entry"].firstMatch
        ready(confirm)
        if cancel {
            tap(app.buttons["Cancel"].firstMatch)
            ready(entry)
        } else {
            tap(confirm)
            let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: entry)
            XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 8), .completed)
        }
    }

    @MainActor private func foreground(_ app: XCUIApplication) {
        XCUIDevice.shared.press(.home)
        XCTAssertTrue(app.wait(for: .runningBackground, timeout: 5) ||
                      app.state == .runningBackgroundSuspended)
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 8))
    }

    @MainActor func testCaptureEditCancelDeleteAndRelaunch() {
        let app = launch()
        add(app, "101", keyboard: true)
        let original = row(app, "101").value as? String
        tap(row(app, "101"))
        let field = app.descendants(matching: .any)["edit.message"].firstMatch
        ready(field)
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)).tap()
        field.typeText("2")
        tap(app.buttons["edit.cancel"])
        ready(row(app, "101"))
        tap(row(app, "101"))
        ready(field)
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)).tap()
        field.typeText("2")
        tap(app.buttons["edit.save"])
        ready(row(app, "1012"))
        app.terminate()
        app.launch()
        ready(row(app, "1012"))
        XCTAssertEqual(original, row(app, "1012").value as? String)
        remove(app, "1012", cancel: true)
        app.terminate()
        app.launch()
        remove(app, "1012")
        app.terminate()
        app.launch()
        empty(app)
    }

    @MainActor func testNativeCorrectionReordersAndResetRestoresDate() {
        let app = launch()
        add(app, "201")
        add(app, "202")
        let first = row(app, "201")
        let latest = row(app, "202")
        let original = latest.value as? String
        XCTAssertLessThan(latest.frame.minY, first.frame.minY)
        tap(latest)
        let picker = app.datePickers["edit.date"]
        ready(picker)
        tap(picker.buttons.firstMatch)
        tap(app.buttons["Previous Month"].firstMatch)
        let day = app.buttons.matching(NSPredicate(format: "label MATCHES %@", ".*\\b15\\b.*")).firstMatch
        tap(day)
        app.navigationBars["Edit entry"].coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        XCTAssertTrue(app.buttons["edit.reset"].waitForExistence(timeout: 5))
        tap(app.buttons["edit.save"])
        ready(first)
        XCTAssertLessThan(first.frame.minY, latest.frame.minY)
        app.terminate()
        app.launch()
        ready(latest)
        XCTAssertLessThan(first.frame.minY, latest.frame.minY)
        XCTAssertNotEqual(original, latest.value as? String)
        tap(latest)
        tap(app.buttons["edit.reset"])
        tap(app.buttons["edit.save"])
        ready(latest)
        XCTAssertLessThan(latest.frame.minY, first.frame.minY)
        XCTAssertEqual(original, latest.value as? String)
        remove(app, "202")
        remove(app, "201")
        empty(app)
    }

    @MainActor func testBackgroundKeepsDraftAndEditorWithoutCommitting() {
        let app = launch()
        let draft = app.textFields["compose.message"]
        tap(draft)
        draft.typeText("301")
        foreground(app)
        ready(draft)
        XCTAssertEqual(draft.value as? String, "301")
        tap(app.buttons["compose.save"])
        tap(row(app, "301"))
        let field = app.descendants(matching: .any)["edit.message"].firstMatch
        ready(field)
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)).tap()
        field.typeText("5")
        foreground(app)
        ready(field)
        XCTAssertEqual(field.value as? String, "3015")
        tap(app.buttons["edit.cancel"])
        remove(app, "301")
        empty(app)
    }

    @MainActor private func shareAndCancel(_ format: String) {
        let app = launch()
        add(app, "401")
        add(app, "402")
        tap(app.buttons["timeline.export"])
        let share = app.buttons["export.share"]
        let warning = app.staticTexts["export.warning"]
        XCTAssertTrue(warning.waitForExistence(timeout: 5))
        XCTAssertTrue(warning.label.contains("not encrypted"))
        XCTAssertFalse(share.isEnabled)
        let all = app.buttons["export.all"]
        tap(all)
        XCTAssertTrue(share.isEnabled)
        XCTAssertTrue(row(app, "402", export: true).isSelected)
        tap(all)
        XCTAssertFalse(share.isEnabled)
        tap(row(app, "401", export: true))
        XCTAssertFalse(row(app, "402", export: true).isSelected)
        XCTAssertTrue(row(app, "401", export: true).isSelected)
        let picker = app.buttons["export.format"]
        tap(picker)
        tap(app.buttons[format].firstMatch)
        XCTAssertTrue((picker.value as? String ?? picker.label).contains(format))
        tap(share)
        // Require an actual system activity action. A neutral placeholder
        // or an app-owned sheet alone cannot satisfy this check.
        let files = app.buttons["Save to Files"].firstMatch
        XCTAssertTrue(files.waitForExistence(timeout: 12))
        tap(app.buttons["Close"].firstMatch)
        ready(share)
        XCTAssertTrue(share.isEnabled)
        XCTAssertTrue(row(app, "401", export: true).isSelected)
        tap(app.buttons["export.done"])
        tap(app.buttons["timeline.export"])
        XCTAssertTrue(warning.waitForExistence(timeout: 5))
        XCTAssertFalse(share.isEnabled)
        XCTAssertFalse(row(app, "401", export: true).isSelected)
        tap(app.buttons["export.done"])
        remove(app, "402")
        remove(app, "401")
        empty(app)
    }

    @MainActor func testMarkdownSelectionAndActivityCancellation() { shareAndCancel("Markdown (.md)") }
    @MainActor func testJSONSelectionAndActivityCancellation() { shareAndCancel("JSON (.json)") }
    @MainActor func testTextSelectionAndActivityCancellation() { shareAndCancel("Plain text (.txt)") }
    @MainActor func testPDFSelectionAndActivityCancellation() { shareAndCancel("PDF (.pdf)") }

    @MainActor func testAccessibilitySizeAndRotatedControls() throws {
        let app = launch(accessibility: true)
        let save = app.buttons["compose.save"]
        let draft = app.textFields["compose.message"]
        XCTAssertEqual(draft.label, "New message")
        XCTAssertEqual(save.label, "Save entry")
        XCTAssertGreaterThanOrEqual(draft.frame.height, 44)
        add(app, "501")
        try app.performAccessibilityAudit()
        XCUIDevice.shared.orientation = .landscapeLeft
        defer { XCUIDevice.shared.orientation = .portrait }
        ready(draft)
        XCTAssertGreaterThan(app.frame.width, app.frame.height)
        tap(app.buttons["timeline.export"])
        let share = app.buttons["export.share"]
        for _ in 0..<8 where !share.isHittable { app.swipeUp() }
        ready(share)
        XCTAssertFalse(share.isEnabled)
        XCTAssertTrue(app.staticTexts["export.warning"].exists)
        try app.performAccessibilityAudit()
        tap(app.buttons["export.done"])
        XCUIDevice.shared.orientation = .portrait
        remove(app, "501")
        empty(app)
    }

    @MainActor func testTimelineScrollAndPersistence() {
        let app = launch()
        for i in 600..<612 { add(app, String(i)) }
        app.terminate()
        app.launch()
        ready(row(app, "611"))
        for _ in 0..<6 where !row(app, "600").isHittable { app.swipeUp() }
        ready(row(app, "600"))
        for _ in 0..<6 where !row(app, "611").isHittable { app.swipeDown() }
        for i in (600..<612).reversed() { remove(app, String(i)) }
        empty(app)
    }
    // Read the actual visible event through the same accessibility surface
    // used by VoiceOver. The host verifies all four copies against this time.
    @MainActor private func spokenEvent(_ item: XCUIElement) throws -> Date {
        ready(item)
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = .current
        formatter.dateStyle = .full
        formatter.timeStyle = .long
        let value = try XCTUnwrap(item.value as? String)
        return try XCTUnwrap(formatter.date(from: value))
    }

    @MainActor func testOfflineLocalSaveViaSystemFiles() throws {
        let app = launch()
        add(app, "701")
        add(app, "702")
        let selected = row(app, "701")
        let created = try spokenEvent(selected)
        tap(selected)
        let picker = app.datePickers["edit.date"]
        ready(picker)
        tap(picker.buttons.firstMatch)
        tap(app.buttons["Previous Month"].firstMatch)
        tap(app.buttons.matching(NSPredicate(format: "label MATCHES %@", ".*\\b15\\b.*")).firstMatch)
        app.navigationBars["Edit entry"].coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        XCTAssertTrue(app.buttons["edit.reset"].waitForExistence(timeout: 5))
        tap(app.buttons["edit.save"])
        let corrected = try spokenEvent(selected)
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        let previous = try XCTUnwrap(calendar.date(byAdding: .month, value: -1, to: created))
        XCTAssertEqual(calendar.component(.day, from: corrected), 15)
        XCTAssertTrue(calendar.isDate(corrected, equalTo: previous, toGranularity: .month))
        XCTAssertLessThan(corrected, created)
        let observation = [
            "created": Int(created.timeIntervalSince1970),
            "corrected": Int(corrected.timeIntervalSince1970),
            "createdOffset": calendar.timeZone.secondsFromGMT(for: created),
            "correctedOffset": calendar.timeZone.secondsFromGMT(for: corrected)
        ]
        let proof = XCTAttachment(data: try JSONEncoder().encode(observation), uniformTypeIdentifier: "public.json")
        proof.name = "TimeTraceSelectedEvent"
        proof.lifetime = .keepAlways
        super.add(proof)
        tap(app.buttons["timeline.export"])
        tap(row(app, "701", export: true))
        XCTAssertTrue(row(app, "701", export: true).isSelected)
        XCTAssertFalse(row(app, "702", export: true).isSelected)
        tap(app.buttons["export.share"])
        tap(app.buttons["Save to Files"].firstMatch)
        // Never choose cloud storage. Require a visible local phone location.
        let local = app.staticTexts["On My iPhone"].firstMatch
        if !local.waitForExistence(timeout: 4) {
            tap(app.buttons["Browse"].firstMatch)
        }
        tap(local)
        let save = app.buttons["Save"].firstMatch
        ready(save)
        XCTAssertTrue(app.navigationBars["On My iPhone"].exists)
        tap(save)
        ready(app.buttons["export.done"])
        tap(app.buttons["export.done"])
        // Keep the same selected record across formats. A separate host
        // check reads only these four outputs from this disposable phone.
        for format in ["JSON (.json)", "Plain text (.txt)", "PDF (.pdf)"] {
            tap(app.buttons["timeline.export"])
            tap(row(app, "701", export: true))
            XCTAssertTrue(row(app, "701", export: true).isSelected)
            XCTAssertFalse(row(app, "702", export: true).isSelected)
            let picker = app.buttons["export.format"]
            tap(picker)
            tap(app.buttons[format].firstMatch)
            XCTAssertTrue((picker.value as? String ?? picker.label).contains(format))
            tap(app.buttons["export.share"])
            tap(app.buttons["Save to Files"].firstMatch)
            if !app.navigationBars["On My iPhone"].waitForExistence(timeout: 3) {
                if !local.waitForExistence(timeout: 4) { tap(app.buttons["Browse"].firstMatch) }
                tap(local)
            }
            ready(save)
            XCTAssertTrue(app.navigationBars["On My iPhone"].exists)
            tap(save)
            ready(app.buttons["export.done"])
            tap(app.buttons["export.done"])
        }
        remove(app, "702")
        remove(app, "701")
        empty(app)
        // The system copy is deliberately outside the app. Discard the
        // disposable simulator, including its Files container, after this run.
    }

    @MainActor func testProcessLaunchToEmptyComposerMetrics() {
        let app = launch()
        let options = XCTMeasureOptions()
        options.iterationCount = 3
        measure(metrics: [XCTApplicationLaunchMetric(), XCTClockMetric()], options: options) {
            app.terminate()
            app.launch()
            empty(app)
        }
    }
}
