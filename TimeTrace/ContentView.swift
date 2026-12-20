// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI

struct EntryRow: View {
    let entry: LogEntry
    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var zone

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(entry.message)
                .font(.body)
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)
            Text(Timestamp.display(entry.timestamp, locale: locale, timeZone: zone))
                .font(.subheadline)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 5)
        .accessibilityElement(children: .combine)
        .privacySensitive()
    }
}

@MainActor
struct ContentView: View {
    @ObservedObject var store: LogStore
    let session: UUID
    @Environment(\.scenePhase) private var scenePhase
    @State private var draft = ""
    @State private var editing: LogEntry?
    @State private var deleting: LogEntry?
    @State private var showingExport = false
    @State private var failure: String?
    @FocusState private var composing: Bool

    private var canInteract: Bool {
        scenePhase == .active && !store.protectedDataLocked && store.sessionID == session
    }

    private var draftValid: Bool { MessageRules.isValid(draft) }
    private var tooLong: Bool {
        let normalized = MessageRules.normalize(draft)
        return normalized.count > MessageRules.limit || normalized.utf8.count > 4096
    }

    var body: some View {
        NavigationStack {
            Group {
                if store.loadFailed {
                    VStack(spacing: 12) {
                        ContentUnavailableView(
                            "Unable to open log", systemImage: "exclamationmark.circle",
                            description: Text(store.loadError ?? "Retry while your device is unlocked. No automatic reset was performed.")
                        )
                        Button("Retry") { if canInteract { store.reload() } }
                            .buttonStyle(.borderedProminent)
                    }
                    .padding()
                } else if store.entries.isEmpty {
                    ContentUnavailableView(
                        "No entries", systemImage: "clock",
                        description: Text("Write a short message below to record your first moment.")
                    )
                } else {
                    List {
                        ForEach(Array(store.entries.reversed())) { entry in
                            Button {
                                guard canInteract else { return }
                                composing = false
                                editing = entry
                            } label: {
                                EntryRow(entry: entry)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityHint("Edits this entry")
                            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                Button(role: .destructive) { if canInteract { deleting = entry } } label: {
                                    Label("Delete", systemImage: "trash")
                                }
                            }
                            .accessibilityAction(named: "Delete") { if canInteract { deleting = entry } }
                        }
                    }
                    .listStyle(.plain)
                    .scrollDismissesKeyboard(.interactively)
                }
            }
            .navigationTitle("TimeTrace")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        guard canInteract else { return }
                        composing = false
                        showingExport = true
                    } label: {
                        Label("Export", systemImage: "square.and.arrow.up")
                    }
                    .disabled(!canInteract || store.loadFailed || store.entries.isEmpty)
                }
            }
            .safeAreaInset(edge: .bottom) {
                if !store.loadFailed { composer }
            }
            .sheet(item: $editing) { entry in
                EditView(entry: entry, store: store, session: session)
            }
            .sheet(isPresented: $showingExport) {
                ExportView(store: store, session: session)
            }
            .confirmationDialog(
                "Delete this entry?",
                isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                titleVisibility: .visible, presenting: deleting
            ) { entry in
                Button("Delete entry", role: .destructive) {
                    guard canInteract else { return }
                    do { try store.delete(entry.id, session: session) }
                    catch { failure = (error as? LogError)?.localizedDescription ?? "The entry was not deleted. Please try again." }
                    deleting = nil
                }
            } message: { _ in
                Text("This removes it from the log.")
            }
            .alert("Something went wrong", isPresented: Binding(
                get: { failure != nil }, set: { if !$0 { failure = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(failure ?? "")
            }
        }
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            draft = ""
            editing = nil
            deleting = nil
            showingExport = false
            failure = nil
            composing = false
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 12) {
                TextField("Message", text: $draft)
                    .textFieldStyle(.roundedBorder)
                    .font(.body)
                    .focused($composing)
                    .submitLabel(.done)
                    .onSubmit(add)
                    .accessibilityLabel("New message")
                    .privacySensitive()
                Button(action: add) {
                    Image(systemName: "plus")
                        .font(.title2.weight(.semibold))
                        .frame(minWidth: 44, minHeight: 44)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canInteract || !draftValid)
                .accessibilityLabel("Save entry")
            }
            if tooLong {
                Text("Maximum 280 characters and 4 KB.")
                    .font(.footnote)
                    .foregroundStyle(.red)
            }
        }
        .padding()
        .background(.bar)
    }

    private func add() {
        guard canInteract, draftValid else { return }
        do {
            try store.add(draft, session: session)
            draft = ""
            composing = false
        } catch {
            failure = (error as? LogError)?.localizedDescription ?? "The entry was not saved. Your message is still here."
        }
    }
}

@MainActor
private struct EditView: View {
    let entry: LogEntry
    @ObservedObject var store: LogStore
    let session: UUID
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.dismiss) private var dismiss
    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var zone
    @State private var message: String
    @State private var timestamp: Date
    @State private var error: String?

    init(entry: LogEntry, store: LogStore, session: UUID) {
        self.entry = entry
        self.store = store
        self.session = session
        _message = State(initialValue: entry.message)
        _timestamp = State(initialValue: entry.timestamp)
    }

    private var canInteract: Bool {
        scenePhase == .active && !store.protectedDataLocked && store.sessionID == session
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Message") {
                    TextField("Message", text: $message, axis: .vertical)
                        .lineLimit(1...6)
                        .accessibilityLabel("Edit message")
                        .privacySensitive()
                    if !MessageRules.isValid(message) {
                        Text("Enter a message of 1–280 characters (up to 4 KB).")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
                Section("Timestamp") {
                    DatePicker("Date and time", selection: $timestamp,
                               displayedComponents: [.date, .hourAndMinute])
                        .datePickerStyle(.compact)
                        .privacySensitive()
                    if timestamp != entry.createdAt {
                        Button("Reset to original timestamp") {
                            timestamp = entry.createdAt
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Originally recorded")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(Timestamp.display(entry.createdAt, locale: locale, timeZone: zone))
                                .foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                        .privacySensitive()
                    }
                }
                if let error {
                    Section {
                        Text(error).foregroundStyle(.red)
                    }
                }
            }
            .navigationTitle("Edit entry")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        guard canInteract else { return }
                        do {
                            try store.edit(entry.id, message: message, timestamp: timestamp, session: session)
                            dismiss()
                        } catch {
                            self.error = (error as? LogError)?.localizedDescription ?? "The change was not saved. Try again."
                        }
                    }
                    .disabled(!canInteract || !MessageRules.isValid(message))
                }
            }
        }
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            message = ""
            timestamp = .distantPast
            error = nil
            dismiss()
        }
    }
}
