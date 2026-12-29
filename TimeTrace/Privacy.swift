// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI
import UIKit
import Combine

/// The cover is inserted into the actual window above its presented views,
/// rather than only obscuring the SwiftUI navigation root behind a sheet.
/// It never changes the key window or captures any private content.
@MainActor
final class PrivacyCoverView: UIView {
    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .systemBackground
        isOpaque = true
        autoresizingMask = [.flexibleWidth, .flexibleHeight]
        isUserInteractionEnabled = true
        accessibilityViewIsModal = true
        isAccessibilityElement = true
        accessibilityLabel = "TimeTrace content hidden"
        let label = UILabel()
        label.text = "TimeTrace"
        label.font = .preferredFont(forTextStyle: .headline)
        label.adjustsFontForContentSizeCategory = true
        label.textColor = .secondaryLabel
        label.isAccessibilityElement = false
        label.translatesAutoresizingMaskIntoConstraints = false
        addSubview(label)
        NSLayoutConstraint.activate([
            label.centerXAnchor.constraint(equalTo: centerXAnchor),
            label.centerYAnchor.constraint(equalTo: centerYAnchor)
        ])
    }

    required init?(coder: NSCoder) { fatalError("Programmatic privacy cover only") }
}

@MainActor
enum SceneWindowShield {
    static func shouldCover(locked: Bool, state: UIScene.ActivationState, deactivating: Bool,
                            presentationReady: Bool) -> Bool {
        locked || state != .foregroundActive || deactivating || !presentationReady
    }

    static func cover(_ window: UIWindow) {
        let cover = window.subviews.compactMap { $0 as? PrivacyCoverView }.first
            ?? PrivacyCoverView(frame: window.bounds)
        if cover.superview == nil { window.addSubview(cover) }
        cover.frame = window.bounds
        window.bringSubviewToFront(cover)
    }

    static func uncover(_ window: UIWindow) {
        for cover in window.subviews.compactMap({ $0 as? PrivacyCoverView }) {
            cover.removeFromSuperview()
        }
    }
}

/// Ownership is confined to the coordinator. The last reference may disappear
/// on any executor, where NotificationCenter can safely remove its tokens.
private final class NotificationRegistrations {
    let center: NotificationCenter
    private var tokens: [NSObjectProtocol] = []

    init(_ center: NotificationCenter) { self.center = center }
    func append(_ token: NSObjectProtocol) { tokens.append(token) }
    deinit { for token in tokens { center.removeObserver(token) } }
}

/// Notifications are delivered on the main queue, and handled synchronously
/// before returning. Per-scene deactivation is latched before UIKit changes
/// activationState. A different active scene cannot uncover an inactive one.
@MainActor
final class AppPrivacyCoordinator: ObservableObject {
    let store: LogStore
    private let scenes: @MainActor () -> [UIWindowScene]
    private let sweepExports: @MainActor () -> Bool
    private var needsExportSweep = true
    private let observers: NotificationRegistrations
    private var deactivating: Set<ObjectIdentifier> = []
    private var presentedSessions: [ObjectIdentifier: UUID] = [:]

    init(store: LogStore? = nil, center: NotificationCenter = .default,
         scenes: @escaping @MainActor () -> [UIWindowScene] = {
             UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
         }, sweepExports: @escaping @MainActor () -> Bool = { ExportFiles.removeAbandonedFiles() }) {
        self.store = store ?? LogStore(workerDisk: { try LogDisk.live() })
        self.observers = NotificationRegistrations(center)
        self.scenes = scenes
        self.sweepExports = sweepExports
        retryAbandonedExportSweep()
        observe(UIApplication.protectedDataWillBecomeUnavailableNotification) { coordinator, _, _ in
            // Cover now, before the SwiftUI update/dismissal pass.
            for scene in coordinator.scenes() {
                for window in scene.windows { SceneWindowShield.cover(window) }
            }
            coordinator.store.protectedDataWillBecomeUnavailable()
        }
        observe(UIApplication.protectedDataDidBecomeAvailableNotification) { coordinator, _, _ in
            coordinator.reconcile(confirmedUnlock: true)
        }
        for name in [UIScene.willConnectNotification, UIScene.willEnterForegroundNotification,
                     UIScene.willDeactivateNotification, UIScene.didEnterBackgroundNotification] {
            observe(name) { coordinator, scene, _ in
                guard let scene else { return }
                coordinator.store.cancelPreparation()
                coordinator.deactivating.insert(ObjectIdentifier(scene))
                for window in scene.windows { SceneWindowShield.cover(window) }
            }
        }
        observe(UIScene.didActivateNotification) { coordinator, scene, _ in
            guard let scene else { return }
            coordinator.deactivating.remove(ObjectIdentifier(scene))
            coordinator.reconcile()
        }
        observe(UIScene.didDisconnectNotification) { coordinator, scene, _ in
            guard let scene else { return }
            coordinator.deactivating.remove(ObjectIdentifier(scene))
            coordinator.store.cancelPreparation()
            coordinator.presentedSessions.removeValue(forKey: ObjectIdentifier(scene))
            for window in scene.windows { SceneWindowShield.cover(window) }
        }
        observe(UIWindow.didBecomeVisibleNotification) { coordinator, _, window in
            guard let window, let scene = window.windowScene else { return }
            coordinator.refresh(window: window, scene: scene)
        }
        refreshWindows()
    }

    private func observe(_ name: Notification.Name,
                         handler: @escaping @MainActor @Sendable
                            (AppPrivacyCoordinator, UIWindowScene?, UIWindow?) -> Void) {
        observers.append(observers.center.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
            // Never transfer arbitrary Notification.userInfo across isolation.
            // The queue is main and lock handling must finish before returning.
            let scene = note.object as? UIWindowScene
            let window = note.object as? UIWindow
            MainActor.assumeIsolated {
                guard let self else { return }
                handler(self, scene, window)
            }
        })
    }

    /// A confirmed unlock or newly active scene can reconcile a missed
    /// protected-data transition. An ordinary button retry cannot do this.
    func reconcile(confirmedUnlock: Bool = false) {
        let wasLocked = store.protectedDataLocked
        // Cover first even when the earlier will-lock signal was missed.
        // The new session must acknowledge its own mounted content tree.
        if confirmedUnlock {
            for scene in scenes() {
                for window in scene.windows { SceneWindowShield.cover(window) }
            }
        }
        store.reconcileProtectedData(confirmedUnlock: confirmedUnlock)
        if wasLocked || confirmedUnlock { needsExportSweep = true }
        retryAbandonedExportSweep()
        refreshWindows()
    }

    private func retryAbandonedExportSweep() {
        // An unsuccessful sweep stays pending until a later active/unlock
        // reconciliation. Never sweep the root under a live native share.
        guard needsExportSweep, !store.protectedDataLocked, !store.hasRegisteredExports else { return }
        needsExportSweep = !sweepExports()
    }

    private func refresh(window: UIWindow, scene: UIWindowScene) {
        if SceneWindowShield.shouldCover(locked: store.protectedDataLocked,
                                         state: scene.activationState,
                                         deactivating: deactivating.contains(ObjectIdentifier(scene)),
                                         presentationReady: presentedSessions[ObjectIdentifier(scene)] == store.sessionID) {
            SceneWindowShield.cover(window)
        } else {
            SceneWindowShield.uncover(window)
        }
    }

    func presentationReady(scene: UIWindowScene, session: UUID) {
        // Never acknowledge an old SwiftUI tree mounted before lock.
        guard !store.protectedDataLocked, session == store.sessionID else { return }
        presentedSessions[ObjectIdentifier(scene)] = session
        for window in scene.windows { refresh(window: window, scene: scene) }
    }

    func refreshWindows() {
        for scene in scenes() {
            for window in scene.windows { refresh(window: window, scene: scene) }
        }
    }
}

/// A zero-sized, noninteractive marker actually attached to the new content
/// tree. Its next-main-turn acknowledgement keeps window covers up until
/// the post-lock SwiftUI session has mounted in that particular scene.
@MainActor
final class SessionProbeView: UIView {
    weak var privacy: AppPrivacyCoordinator?
    var session: UUID?
    private var scheduledSession: UUID?
    private var scheduledScene: ObjectIdentifier?

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if window == nil { scheduledSession = nil; scheduledScene = nil }
        scheduleAcknowledgement()
    }

    func scheduleAcknowledgement() {
        guard let privacy, let session, let scene = window?.windowScene else { return }
        let identifier = ObjectIdentifier(scene)
        guard scheduledSession != session || scheduledScene != identifier else { return }
        scheduledSession = session
        scheduledScene = identifier
        DispatchQueue.main.async { [weak self, weak privacy, weak scene] in
            guard let self, let privacy, let scene,
                  self.window?.windowScene === scene, self.session == session else { return }
            privacy.presentationReady(scene: scene, session: session)
        }
    }
}

@MainActor
struct SessionProbe: UIViewRepresentable {
    let privacy: AppPrivacyCoordinator
    let session: UUID

    func makeUIView(context: Context) -> SessionProbeView {
        let view = SessionProbeView()
        view.isUserInteractionEnabled = false
        view.isAccessibilityElement = false
        view.privacy = privacy
        view.session = session
        return view
    }

    func updateUIView(_ view: SessionProbeView, context: Context) {
        view.privacy = privacy
        view.session = session
        view.scheduleAcknowledgement()
    }
}

/// SwiftUI's per-scene cover is a second layer under the synchronous UIKit
/// window covers. Destroy the content tree on lock, not on ordinary inactivity,
/// so unsaved drafts survive normal switching but not protected-data loss.
@MainActor
struct PrivateSceneRoot: View {
    let privacy: AppPrivacyCoordinator
    @ObservedObject var store: LogStore
    @Environment(\.scenePhase) private var scenePhase
    @State private var zone = TimeZone.current

    private var hidden: Bool { store.protectedDataLocked || scenePhase != .active }

    var body: some View {
        ZStack {
            if !store.protectedDataLocked {
                ContentView(store: store, session: store.sessionID)
                    .background(SessionProbe(privacy: privacy, session: store.sessionID)
                        .frame(width: 0, height: 0))
                    .id(store.sessionID)
                    .environment(\.timeZone, zone)
                    .allowsHitTesting(!hidden)
                    .accessibilityHidden(hidden)
            }
            if hidden {
                ZStack {
                    Color(uiColor: .systemBackground).ignoresSafeArea()
                    Text("TimeTrace").font(.headline).foregroundStyle(.secondary)
                }
                .accessibilityLabel("TimeTrace content hidden")
                .accessibilityAddTraits(.isModal)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .NSSystemTimeZoneDidChange)) { _ in
            zone = .current
        }
        .onAppear {
            if scenePhase == .active { privacy.reconcile() }
            else { privacy.refreshWindows() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                zone = .current
                privacy.reconcile()
            } else { privacy.refreshWindows() }
        }
        .onChange(of: store.protectedDataLocked) { _, _ in privacy.refreshWindows() }
    }
}
