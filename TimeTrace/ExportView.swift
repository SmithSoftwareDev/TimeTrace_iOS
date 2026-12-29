// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI
import UIKit

@MainActor
struct ExportView: View {
    @ObservedObject var store: LogStore
    let session: UUID
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.verticalSizeClass) private var heightClass
    @Environment(\.dynamicTypeSize) private var textSize
    @State private var selection = ExportSelection()
    @State private var format: ExportFormat = .markdown
    @State private var share: ShareFile?
    @State private var activeFile: ShareFile?
    @State private var preparation: Task<Void, Never>?
    @State private var error: String?

    init(store: LogStore, session: UUID) {
        self.store = store
        self.session = session
        // Every newly presented sheet starts with no records selected.
    }

    private var entries: [LogEntry] {
        store.sessionID == session && !store.protectedDataLocked && !store.loadFailed
            ? store.entries : []
    }

    private var canInteract: Bool {
        preparation == nil && scenePhase == .active && !store.isSaving && !store.isLoading && store.sessionID == session &&
            !store.protectedDataLocked && !store.loadFailed
    }

    private var background: Color {
        colorScheme == .dark ? .black : Color(uiColor: .systemBackground)
    }

    // A pinned footer can occupy the entire landscape or accessibility
    // viewport. Keep both the warning and action reachable by scrolling.
    private var scrollActions: Bool {
        heightClass == .compact || textSize.isAccessibilitySize
    }

    var body: some View {
        let visibleEntries = entries
        // Reconcile on record changes. Avoid rebuilding a dense ID set
        // every time progress, a picker or the share sheet changes.
        let selected = selection.ids
        let allSelected = !visibleEntries.isEmpty && selected.count == visibleEntries.count
        NavigationStack {
            List {
                Section("Format") {
                    Picker("File type", selection: $format) {
                        ForEach(ExportFormat.allCases) { option in
                            Text(option.title).tag(option)
                        }
                    }
                    .accessibilityIdentifier("export.format")
                    .disabled(!canInteract || activeFile != nil)
                }
                Section {
                    Button(allSelected ? "Deselect all" : "Select all") {
                        guard canInteract else { return }
                        selection.toggleAll(in: entries)
                    }
                    .accessibilityIdentifier("export.all")
                    .disabled(!canInteract || visibleEntries.isEmpty || activeFile != nil)
                    ForEach(visibleEntries.reversed()) { entry in
                        Button {
                            guard canInteract, activeFile == nil else { return }
                            selection.toggle(entry.id, in: entries)
                        } label: {
                            HStack(alignment: .top, spacing: 12) {
                                Image(systemName: selected.contains(entry.id) ?
                                      "checkmark.circle.fill" : "circle")
                                    .font(.title3)
                                    .foregroundStyle(selected.contains(entry.id) ? Color.accentColor : Color.secondary)
                                    .accessibilityHidden(true)
                                EntryRow(entry: entry, showsFullTimestamp: true)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityIdentifier("export.row")
                        .accessibilityAddTraits(selected.contains(entry.id) ? .isSelected : [])
                        .disabled(!canInteract || activeFile != nil)
                    }
                } header: {
                    Text("Entries (\(selected.count) selected)")
                }
                if scrollActions { Section { shareActions(empty: selected.isEmpty) } }
                if let error {
                    Section {
                        Text(error).foregroundStyle(.red)
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(background)
            .navigationTitle("Export")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { preparation?.cancel(); dismiss() }
                        .accessibilityIdentifier("export.done")
                        .disabled(activeFile != nil)
                }
            }
            .safeAreaInset(edge: .bottom) {
                if !scrollActions { shareActions(empty: selected.isEmpty) }
            }
            .sheet(item: $share, onDismiss: finishShare) { file in
                ShareSheet(url: file.url, authorize: {
                    scenePhase == .active && UIApplication.shared.applicationState == .active &&
                        store.canHandoffExport(file, session: session) &&
                        UIApplication.shared.applicationState == .active && scenePhase == .active
                }) { message in
                    // The controller may complete after lock or dismissal.
                    // Cleanup only this file; never change a later sheet.
                    store.finishExport(file)
                    guard store.sessionID == session, !store.protectedDataLocked,
                          activeFile?.id == file.id else { return }
                    if let message { error = message }
                    share = nil
                }
            }
        }
        .interactiveDismissDisabled(activeFile != nil && !store.protectedDataLocked)
        .onChange(of: entries.map(\.id)) { _, _ in
            selection.reconcile(with: entries)
        }
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            selection.clear()
            share = nil
            finishShare()
            error = nil
            dismiss()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { preparation?.cancel() }
        }
        .onDisappear {
            preparation?.cancel()
            if share == nil || store.sessionID != session { finishShare() }
        }
    }

    private func shareActions(empty: Bool) -> some View {
        VStack(spacing: 8) {
            Text("Exported files are not encrypted. Anyone with a copy can read and keep them.")
                .accessibilityIdentifier("export.warning")
                .font(.footnote)
                .foregroundStyle(.primary)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text("Selected messages and UTC timestamps, oldest first.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            if preparation != nil {
                ProgressView("Preparing readable file…")
                Button("Cancel preparation") { preparation?.cancel() }
            }
            Button(action: prepareShare) {
                Label("Share readable file", systemImage: "square.and.arrow.up")
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("export.share")
            .disabled(!canInteract || empty || activeFile != nil)
        }
        .padding()
        .background(.bar)
    }

    private func prepareShare() {
        guard canInteract, activeFile == nil else { return }
        error = nil
        let selected = selection.ids
        guard !selected.isEmpty else { return }
        preparation = Task { @MainActor [format] in
            defer { preparation = nil }
            do {
                let file = try await store.prepareExport(selected: selected, format: format, session: session)
                guard !Task.isCancelled, scenePhase == .active, store.sessionID == session,
                      UIApplication.shared.applicationState == .active else {
                    store.finishExport(file)
                    return
                }
                activeFile = file
                share = file
            } catch {
                guard !Task.isCancelled, store.sessionID == session else { return }
                self.error = (error as? LogError)?.localizedDescription ?? "The export could not be created. Try again."
            }
        }
    }

    private func finishShare() {
        if let file = activeFile { store.finishExport(file) }
        activeFile = nil
    }
}

@MainActor
private struct ShareSheet: UIViewControllerRepresentable {
    let url: URL
    let authorize: @MainActor () -> Bool
    let finished: (String?) -> Void

    func makeUIViewController(context: Context) -> UIViewController {
        // SwiftUI can create this controller after the preparation callback.
        // Do not give UIKit a readable URL from an ended or inactive session.
        guard authorize() else {
            let placeholder = UIViewController()
            placeholder.view.backgroundColor = .systemBackground
            Task { @MainActor in finished("The share session ended. Select entries and try again.") }
            return placeholder
        }
        let controller = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        controller.completionWithItemsHandler = { _, _, _, error in
            Task { @MainActor in
                finished(error == nil ? nil : "The selected share action failed. Try again.")
            }
        }
        return controller
    }

    func updateUIViewController(_ uiViewController: UIViewController, context: Context) {}
}
