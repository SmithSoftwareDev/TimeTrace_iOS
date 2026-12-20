// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI

@main
@MainActor
struct TimeTraceApp: App {
    @StateObject private var privacy = AppPrivacyCoordinator()

    var body: some Scene {
        WindowGroup {
            PrivateSceneRoot(privacy: privacy, store: privacy.store)
        }
    }
}
