// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI
import Combine

@main
@MainActor
struct TimeTraceApp: App {
    @StateObject private var store = LogStore()
    @Environment(\.scenePhase) private var scenePhase
    @State private var zone = TimeZone.current

    init() {
        ExportFiles.removeAbandonedFiles()
    }

    var body: some Scene {
        WindowGroup {
            ContentView(store: store)
                .environment(\.timeZone, zone)
                .onReceive(NotificationCenter.default.publisher(
                    for: .NSSystemTimeZoneDidChange
                )) { _ in zone = .current }
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active { zone = .current }
                }
        }
    }
}
