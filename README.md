# TimeTrace v0.1

An offline, timestamped notebook for iPhone from **Smith Software Development**.
Contact [contact@smithsoftware.org](mailto:contact@smithsoftware.org).

**Unfinished development software. Use only fictional entries.**
**Do not use it for sensitive information.** This development candidate implements
authenticated storage and migration, protected-data coordination and
inactive-scene covers. Independent security review, integrated native
qualification of the current revision and physical-device acceptance remain
required. Treat every exported file as readable by its recipient. Exports
start with no records selected.

## Development

The project targets iPhone on iOS 17 or later. Its current marketing version is
0.1 (build 3). Open `TimeTrace.xcodeproj` with the shared `TimeTrace` scheme.
Use a clean simulator for testing. No signing team is configured. Preserve
the existing bundle IDs and internal directory names for upgrade compatibility.
Changing either can make an existing log appear empty.

Run the portable checks from the repository root with Python 3.9+ and Bash.

```sh
python3 -m unittest discover -s scripts/tests -v
bash -n scripts/validate-ios.sh
```

These tests use synthetic Apple command output. See [native acceptance](docs/NATIVE_ACCEPTANCE.md)
for the separate Xcode 16+ procedure and its current limitations. GitHub Actions
is manual only. The workflow uploads a limited validation report. Keep raw
result bundles, diagnostics, device identifiers and paths private.

See the [security policy](SECURITY.md), [roadmap](ROADMAP.md),
[contribution guide](CONTRIBUTING.md) and [design goals](docs/DESIGN_DIRECTION.md).

## Use

1. Enter a short message in the bottom field and press **+** or Done. TimeTrace
   trims whitespace, converts line breaks to spaces and limits a message to
   280 Swift characters and 4,096 UTF-8 bytes.
2. Tap a row to edit the message or local timestamp. The newest-first timeline
   groups by local calendar day. Correcting a time can move it to another day.
   Reset restores the original creation instant.
   Cancel discards changes. Creation time and identity stay fixed.
3. Swipe left, tap Delete and confirm. VoiceOver also offers a Delete action.
4. Choose Export, deliberately select entries or use Select all, and choose
   one format. Read the warning and tap Share readable file to choose a
   destination. A recipient or service can read and keep a copy even after
   local deletion.

## Storage and privacy

The app uses its private sandbox. It retains the original directory names so
upgrades can find previously saved logs and clean up old temporary exports.

- `Library/Application Support/MomentLine/entries.json` retains its original name
  and location but uses a v3 authenticated binary envelope (AES-256-GCM). The
  entire version-2 JSON payload, including UUIDs and both exact dates, is sealed
  with a fresh nonce per write. On first successful opening, legacy v1/v2 logs
  migrate in place; v1 event time defaults to creation time. Older builds cannot
  read the encrypted format. Opening a migrated log never falls back to JSON.
- A device-only, unlocked-only Keychain key protects the log. Key loss makes
  ciphertext unrecoverable. Keys do not transfer automatically to other devices,
  and Keychain state may survive app deletion. Use a strong device passcode.
  Missing/inconsistent initialized state, invalid data and authentication failures
  block edits instead of replacing the file. A failed load offers safe retry.
- A bounded migration (64 MiB serialized payload limit) uses a durable Keychain
  marker; incomplete transactions reconcile only matching original bytes or
  verified authenticated replacements. No plaintext staging copy is created.
  Oversized logs are not truncated or reset. Changes publish only after atomic
  replacement and finalized ciphertext binding both succeed. The device-only
  Keychain marker detects older authenticated-file replay after a completed
  commit; interrupted writes accept only the two recorded exact candidates.
  An uncertain write requires reloading and checking the saved log before
  retrying. The app requests complete file protection for the log
  and temporary exports and excludes the log directory from backup. Hardware
  verification remains mandatory. No cloud sync is implemented.
- The app covers inactive app windows, including presented sheets, with a
  neutral view. Protected-data loss revokes the current editing/sharing session,
  clears accessible decrypted entries and unsaved drafts, and attempts to remove
  in-flight local exports. A confirmed unlock revokes any unlatched session
  and reopens authenticated storage, including after a missed lock signal.
  Ordinary inactive transitions alone do not discard drafts. iOS screenshots,
  third-party keyboards, share destinations and physical memory erasure are
  outside this protection. Device behavior still requires acceptance testing.
- Temporary exports use a unique folder under `MomentLineExports`. The app
  attempts cleanup on dismissal, lock and launch; failed known removals and
  abandoned-file sweeps retry at activation or unlock without deleting live
  shares. Copies shared elsewhere are
  outside its control. Deletion provides no forensic erasure guarantee.
- The app has no account, networking, analytics, ads or tracking integrations.
  Keyboards and share destinations may handle data independently. The privacy
  manifest declares no tracking or collection. It lists the file timestamp
  category for sandbox file metadata checks (C617.1). The application checks
  file identity, length and type to prevent redirection and unsafe sharing.
  Review the built privacy report when dependencies or system APIs change.

### Apple reference documentation

- [Data file protection](https://developer.apple.com/documentation/foundation/nsdata/writingoptions/completefileprotection)
- [Backup exclusion](https://developer.apple.com/documentation/foundation/urlresourcevalues/isexcludedfrombackup)
- [Share sheet](https://developer.apple.com/documentation/uikit/uiactivityviewcontroller)

## Export examples

Every export includes **only the selected messages and their current (possibly corrected) timestamps**
(with a heading in Markdown/PDF), oldest to newest. JSON exports omit internal
UUIDs, original creation times and storage metadata.

### Markdown

```md
# TimeTrace

- 12ft — 2026-12-15T19:14:00.000Z
- Next — 2026-12-15T19:15:00.000Z
```

### Plain text

```text
12ft — 2026-12-15T19:14:00.000Z
Next — 2026-12-15T19:15:00.000Z
```

### JSON

```json
[
  {
    "message": "12ft",
    "timestamp": "2026-12-15T19:14:00.000Z"
  },
  {
    "message": "Next",
    "timestamp": "2026-12-15T19:15:00.000Z"
  }
]
```

### PDF

The PDF renderer places a heading above the messages, each followed by its
UTC timestamp. Confirm selectable text and pagination during native testing.

## Implementation

| Component | Responsibility |
|---|---|
| `LogModel.swift` | Entry identity, validation, date formatting and sorting |
| `LogStore.swift` | Versioned disk persistence and protected session state |
| `SecureLog.swift` | Authenticated framing, legacy codec and device-only secrets |
| `Privacy.swift` | Per-scene covers, protected-data notifications and fresh presentation gating |
| `ContentView.swift` | Timeline, composer, editing and deletion |
| `ExportView.swift` | Selection, file type and system share sheet |
| `Exports.swift` | Markdown, text, JSON and paginated PDF rendering |
| `Tests/` | Chronology, persistence, migration, failures and exports |
| `UITests/` | Simulator-only user journeys using the real app and disposable data |

The app uses Apple SDK frameworks only. XCTest and PDFKit are test dependencies.
The Python validation tools use the standard library.

## License

SPDX-License-Identifier: AGPL-3.0-only

The project is licensed under the GNU Affero General Public License, version 3
only. See the complete [LICENSE](LICENSE) for the terms. Contributions are
accepted under AGPL-3.0-only.
