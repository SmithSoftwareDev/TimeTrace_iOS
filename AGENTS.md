# TimeTrace engineering requirements

TimeTrace is an unfinished iPhone notebook from Smith Software Development.
Use Swift and SwiftUI, target iOS 17+, preserve AGPL-3.0-only notices and keep
the runtime free of third-party dependencies.

## Data and privacy

- Preserve offline operation. Avoid network access, analytics, accounts, cloud
  sync and sharing outside explicit user actions.
- Use fictional records and isolated temporary stores. Keep raw test bundles,
  device identifiers, logs, keys and personal screenshots private.
- Preserve the app and test bundle identifiers and the existing storage paths.
  Require a reviewed migration and upgrade tests for any change to data identity.
- Keep IDs and creation instants immutable. Corrections affect ordering and
  exported event timestamps. Export only selected messages and UTC event dates.
- Validate before writing, replace atomically, request file protection, exclude
  the store from backup and publish changes only after successful persistence.
  Never replace unreadable data with an empty log.
- Follow [SECURITY.md](SECURITY.md) before handling sensitive data. Never
  treat an unqualified encryption candidate as approved for sensitive use.

## Contributions

Preserve the quick composer, native editor, light appearance and accessibility.
Keep storage versions independent of the development version. Follow the
[contribution guide](CONTRIBUTING.md) and [native checklist](docs/NATIVE_ACCEPTANCE.md).
Preserve every baseline regression and add coverage for fixes. Never weaken
assertions to obtain a pass. Report portable, simulator and device results
separately. Keep the workflow manual, read-only and free of signing secrets.
