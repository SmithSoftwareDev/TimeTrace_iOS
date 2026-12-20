// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI
import UIKit

@MainActor
struct ExportView: View {
    @ObservedObject var store: LogStore
    let session: UUID
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.dismiss) private var dismiss
    @State private var selection: Set<UUID>
    @State private var format: ExportFormat = .markdown
    @State private var share: ShareFile?
    @State private var activeFile: ShareFile?
    @State private var error: String?

    init(store: LogStore, session: UUID) {
        self.store = store
        self.session = session
        _selection = State(initialValue: Set(store.entries.map(\.id)))
    }

    private var entries: [LogEntry] {
        store.sessionID == session && !store.protectedDataLocked && !store.loadFailed
            ? store.entries : []
    }

    private var canInteract: Bool {
        scenePhase == .active && store.sessionID == session &&
            !store.protectedDataLocked && !store.loadFailed
    }

    var body: some View {
        NavigationStack {
            List {
                Section("Format") {
                    Picker("File type", selection: $format) {
                        ForEach(ExportFormat.allCases) { option in
                            Text(option.title).tag(option)
                        }
                    }
                }
                Section {
                    Button(selection.count == entries.count ? "Deselect all" : "Select all") {
                        guard canInteract else { return }
                        selection = selection.count == entries.count ? [] : Set(entries.map(\.id))
                    }
                    ForEach(Array(entries.reversed())) { entry in
                        Button {
                            guard canInteract else { return }
                            if selection.contains(entry.id) { selection.remove(entry.id) }
                            else { selection.insert(entry.id) }
                        } label: {
                            HStack(alignment: .top, spacing: 12) {
                                Image(systemName: selection.contains(entry.id) ?
                                      "checkmark.circle.fill" : "circle")
                                    .font(.title3)
                                    .foregroundStyle(selection.contains(entry.id) ? Color.accentColor : Color.secondary)
                                    .accessibilityHidden(true)
                                EntryRow(entry: entry)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(selection.contains(entry.id) ? .isSelected : [])
                    }
                } header: {
                    Text("Entries (\(selection.count) selected)")
                }
                if let error {
                    Section {
                        Text(error).foregroundStyle(.red)
                    }
                }
            }
            .navigationTitle("Export")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                        .disabled(activeFile != nil)
                }
            }
            .safeAreaInset(edge: .bottom) {
                VStack(spacing: 8) {
                    Text("The file includes selected messages and UTC timestamps, oldest first.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Button(action: prepareShare) {
                        Label("Share file", systemImage: "square.and.arrow.up")
                            .frame(maxWidth: .infinity, minHeight: 44)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!canInteract || selection.isEmpty || activeFile != nil)
                }
                .padding()
                .background(.bar)
            }
            .sheet(item: $share, onDismiss: finishShare) { file in
                ShareSheet(url: file.url) { message in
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
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            selection.removeAll()
            share = nil
            finishShare()
            error = nil
            dismiss()
        }
        .onDisappear {
            if share == nil || store.sessionID != session { finishShare() }
        }
    }

    private func prepareShare() {
        guard canInteract, activeFile == nil else { return }
        error = nil
        do {
            let file = try store.makeExport(selected: selection, format: format, session: session)
            activeFile = file
            share = file
        } catch {
            self.error = (error as? LogError)?.localizedDescription ?? "The export could not be created. Try again."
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
    let finished: (String?) -> Void

    func makeUIViewController(context: Context) -> UIActivityViewController {
        let controller = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        controller.completionWithItemsHandler = { _, _, _, error in
            Task { @MainActor in
                finished(error == nil ? nil : "The selected share action failed. Try again.")
            }
        }
        return controller
    }

    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}
