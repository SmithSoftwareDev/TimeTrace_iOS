# Protected-data coordination and screen privacy

Development candidate only. No sensitive information until independent security
review and physical acceptance. See [SECURITY.md](../SECURITY.md).

## State transitions

- At startup and before each store operation, consult the OS protected-data
  availability predicate. If unavailable, do not open or initialize the log.
- Handle UIKit's will-become-unavailable notification synchronously on the main
  queue. Cover every connected app scene before clearing the store. The early
  signal latches the lock even if the OS predicate still returns true.
- Revoke the current session identifier, clear accessible records and drop the
  disk reference. Cancel/dismiss views with decrypted records and drafts by
  invalidating their SwiftUI identity; every mutation and export request must
  carry the session captured when its view was created. An old session cannot
  mutate or prepare an export after unlock. Inactive scenes alone retain drafts.
- An ordinary retry never clears a latched lock. Reopen only on a confirmed
  did-become-available notification with a true OS predicate, or on activation
  after observing an unavailable-to-available transition. A confirmed unlock
  conservatively revokes an unlatched session before reload because a missed
  lock and a duplicate did-unlock notification have indistinguishable
  payloads. Ordinary retry cannot refresh a healthy session. If an early signal
  was received but the subsequent unlock cannot be established, fail closed.
  This may require locking/unlocking the device again. Authenticate existing
  storage; do not reset on failure. Recheck availability after loading or a
  write. If a write already committed at a lock, publish nothing until reload.
- Keep registered temporary export files in the store, keyed by unique file
  URL. Check selected IDs against current records, authenticate the exact file
  against the committed marker and cached records, and recheck state after
  export generation. Before constructing the native activity controller,
  reauthenticate the log and compare its current binding to the one recorded
  at preparation. Require the registered regular file, original length and
  matching SHA-256 digest. Recheck protected data and session after reading.
  If the log legitimately changed or the export is missing or altered, retire
  that share. If storage authentication fails, revoke the entire session.
  Validation covers the instant before handing off a URL. It cannot control
  later reads by a recipient. On lock drop the live
  registry and attempt each cleanup. Retain failed removals in a pending
  queue; retry on activation/unlock, and retry failed abandoned-file sweeps
  only when no live shares are registered. Delayed share completions remove
  only their registered URL, never a newer share. No guarantee is made about
  copies already handed to external destinations.
- Integrity or ambiguous-commit failures revoke the editing/sharing session
  and remove registered exports. The last published snapshot is retained in
  memory for the failed-write contract, but the UI exposes only the retry
  screen. Reload authenticates the recovered transaction; an old callback
  cannot retry after recovery. Ordinary confirmed-uncommitted failures retain
  the draft and current session. The protected-data lock always clears entries.

## Window presentation

UIKit scene deactivation, foreground transition and background notifications
cover each scene's windows without making a new key window. An opaque neutral
view is brought above the window's view hierarchy, including app-owned sheets.
Reapply on newly visible windows and scene transitions. Inactive scenes stay
covered even if another scene activates. The cover is accessibility-modal and
blocks interaction. SwiftUI also replaces the locked root and shields the
inactive root. After lock, keep the window covers until a marker in the new
content tree acknowledges the current session in that specific scene. A new
probe is not proof that all old native presentations have finished dismissal;
verify rapid transitions with presented sheets on actual hardware.

These measures are intended to obscure app-owned inactive/locked windows.
They do not prevent screenshots in an active app, control the system keyboard
or recipient UI, or securely zeroize Swift strings or OS memory. UIKit
presentation/snapshot timing, real Keychain and file access during hardware
lock, fast transitions, app-switcher appearance, and temporary-file cleanup
must be checked on a physical iPhone. Simulator tests exercise the state
machine, notification delivery, and real UIKit window-cover behavior, not the
physical device lock or snapshot pipeline.

### File handoff boundary

The readable export root and per-export directories must not be symbolic
links. Reject a hard link or a changed path while reading a share. Verify
the current registered digest, length and store binding, then recheck active
application state before creating the activity controller. The recipient
can open a URL later. Verification is point-in-time and cannot establish the
contents of a later external read. Failed app-owned cleanup remains pending.
