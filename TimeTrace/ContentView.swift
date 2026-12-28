// SPDX-License-Identifier: AGPL-3.0-only
import SwiftUI

import UIKit
import Combine

struct EntryRow: View {
    let entry: LogEntry
    let showsFullTimestamp: Bool

    init(entry: LogEntry, showsFullTimestamp: Bool = false) {
        self.entry = entry
        self.showsFullTimestamp = showsFullTimestamp
    }

    @Environment(\.locale) private var locale
    @Environment(\.calendar) private var calendar
    @Environment(\.timeZone) private var zone
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private var clock: some View {
        Text(showsFullTimestamp
             ? Timestamp.selectionLabel(entry.timestamp, locale: locale, calendar: calendar, timeZone: zone)
             : Timestamp.clock(entry.timestamp, locale: locale, calendar: calendar, timeZone: zone))
            .font(.subheadline.monospacedDigit())
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: !showsFullTimestamp, vertical: showsFullTimestamp)
    }

    private var message: some View {
        Text(entry.message)
            .font(.body)
            .foregroundStyle(.primary)
            .fixedSize(horizontal: false, vertical: true)
    }

    var body: some View {
        Group {
            if showsFullTimestamp || dynamicTypeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 5) {
                    clock
                    message
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    clock.frame(minWidth: 74, alignment: .leading)
                    message
                }
            }
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .padding(.vertical, 5)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(entry.message))
        .accessibilityValue(Text(Timestamp.spoken(entry.timestamp, locale: locale,
                                                 calendar: calendar, timeZone: zone)))
        .privacySensitive()
    }
}

@MainActor
struct ContentView: View {
    @ObservedObject var store: LogStore
    let session: UUID
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var zone
    @State private var referenceDate = Date()
    @State private var editing: LogEntry?
    @State private var deleting: LogEntry?
    @State private var showingExport = false
    @State private var failure: String?
    @FocusState private var composing: Bool

    private var canInteract: Bool {
        scenePhase == .active && !store.isLoading && !store.isSaving && !store.protectedDataLocked && store.sessionID == session
    }

    private var timelineBackground: Color {
        colorScheme == .dark ? .black : Color(uiColor: .systemBackground)
    }

    private var days: [TimelineDay] {
        TimelineDay.newestFirst(store.entries, calendar: calendar, timeZone: zone)
    }

    var body: some View {
        NavigationStack {
            Group {
                if store.isLoading {
                    ProgressView("Opening log…")
                } else if store.loadFailed {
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
                    .accessibilityIdentifier("timeline.empty")
                } else {
                    List {
                        ForEach(days) { section in
                            Section {
                                ForEach(section.entries) { entry in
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
                                    .accessibilityIdentifier("timeline.row")
                                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                        Button(role: .destructive) { if canInteract { deleting = entry } } label: {
                                            Label("Delete", systemImage: "trash")
                                        }
                                        .accessibilityIdentifier("timeline.delete")
                                    }
                                    .accessibilityAction(named: "Delete") { if canInteract { deleting = entry } }
                                    .listRowBackground(timelineBackground)
                                }
                            } header: {
                                Text(Timestamp.dayTitle(section.day, now: referenceDate, locale: locale,
                                                        calendar: calendar, timeZone: zone))
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .accessibilityLabel(Text(Timestamp.day(section.day, locale: locale,
                                                                            calendar: calendar, timeZone: zone)))
                                    .accessibilityAddTraits(.isHeader)
                                    .textCase(nil)
                            }
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .background(timelineBackground)
                    .scrollDismissesKeyboard(.interactively)
                }
            }
            .background(timelineBackground.ignoresSafeArea())
            .navigationTitle("TimeTrace")
            .navigationBarTitleDisplayMode(.inline)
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
                    .accessibilityIdentifier("timeline.export")
                }
            }
            .safeAreaInset(edge: .bottom) {
                if !store.isLoading && !store.loadFailed {
                    Composer(store: store, session: session, failure: $failure, composing: $composing)
                }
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
                    store.submit(.delete(entry.id, expected: entry), session: session) { result in
                        guard store.sessionID == session, case let .failure(error) = result else { return }
                        failure = (error as? LogError)?.localizedDescription ?? "The entry was not deleted. Please try again."
                    }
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
        .tint(.teal)
        .onReceive(NotificationCenter.default.publisher(for: .NSCalendarDayChanged)) { _ in
            referenceDate = Date()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.significantTimeChangeNotification)) { _ in
            referenceDate = Date()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { referenceDate = Date() }
        }
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            editing = nil
            deleting = nil
            showingExport = false
            failure = nil
            composing = false
        }
    }

}

/// Keystrokes only invalidate the composer. Session replacement still
/// destroys the entire draft, and ordinary inactivity preserves it.
@MainActor
private struct Composer: View {
    @ObservedObject var store: LogStore
    let session: UUID
    @Binding var failure: String?
    @FocusState.Binding var composing: Bool
    @Environment(\.scenePhase) private var scenePhase
    @State private var draft = ""

    private var canInteract: Bool {
        scenePhase == .active && !store.isLoading && !store.isSaving && !store.protectedDataLocked && !store.loadFailed && store.sessionID == session
    }

    private var draftValid: Bool { MessageRules.isValid(draft) }
    private var tooLong: Bool {
        let normalized = MessageRules.normalize(draft)
        return normalized.count > MessageRules.limit || normalized.utf8.count > 4096
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 12) {
                TextField("Message", text: $draft)
                    .textFieldStyle(.roundedBorder)
                    .font(.body)
                    .frame(minHeight: 44)
                    .disabled(store.isSaving)
                    .focused($composing)
                    .submitLabel(.done)
                    .onSubmit(add)
                    .accessibilityLabel("New message")
                    .accessibilityIdentifier("compose.message")
                    .privacySensitive()
                Button(action: add) {
                    Image(systemName: "plus")
                        .font(.title2.weight(.semibold))
                        .frame(minWidth: 44, minHeight: 44)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canInteract || !draftValid)
                .accessibilityLabel("Save entry")
                .accessibilityIdentifier("compose.save")
            }
            if tooLong {
                Text("Maximum 280 characters and 4 KB.")
                    .font(.footnote)
                    .foregroundStyle(.red)
            }
        }
        .padding()
        .background(.bar)
        .onChange(of: store.sessionID) { _, newSession in
            if newSession != session {
                draft = ""
                composing = false
            }
        }
    }

    private func add() {
        guard canInteract, draftValid else { return }
        let pending = draft
        store.submit(.add(pending, Date()), session: session) { result in
            guard store.sessionID == session else { return }
            switch result {
            case .success:
                if draft.utf8.elementsEqual(pending.utf8) {
                    draft = ""
                    composing = false
                }
            case .failure(let error):
                failure = (error as? LogError)?.localizedDescription ?? "The entry was not saved. Your message is still here."
            }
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
        scenePhase == .active && !store.isLoading && !store.isSaving && !store.protectedDataLocked && store.sessionID == session
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Message") {
                    TextField("Message", text: $message, axis: .vertical)
                        .lineLimit(1...6)
                        .accessibilityLabel("Edit message")
                        .accessibilityIdentifier("edit.message")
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
                        .accessibilityIdentifier("edit.date")
                        .privacySensitive()
                    if timestamp != entry.createdAt {
                        Button("Reset to original timestamp") {
                            timestamp = entry.createdAt
                        }
                        .accessibilityIdentifier("edit.reset")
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
            .disabled(store.isSaving)
            .navigationTitle("Edit entry")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                    .disabled(store.isSaving)
                    .accessibilityIdentifier("edit.cancel")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        guard canInteract else { return }
                        let correction = timestamp == entry.timestamp ? nil : timestamp
                        store.submit(.edit(entry.id, message, correction, expected: entry), session: session) { result in
                            guard store.sessionID == session else { return }
                            switch result {
                            case .success: dismiss()
                            case .failure(let error):
                                self.error = (error as? LogError)?.localizedDescription ?? "The change was not saved. Try again."
                            }
                        }
                    }
                    .disabled(!canInteract || !MessageRules.isValid(message))
                    .accessibilityIdentifier("edit.save")
                }
            }
        }
        .interactiveDismissDisabled(store.isSaving)
        .onChange(of: store.sessionID) { _, newSession in
            guard newSession != session else { return }
            message = ""
            timestamp = .distantPast
            error = nil
            dismiss()
        }
    }
}
