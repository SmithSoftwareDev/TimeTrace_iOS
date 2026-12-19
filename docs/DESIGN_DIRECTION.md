# TimeTrace design goals

These goals describe future work. The current app uses a flat list.
Use original artwork and native system typography.

## Timeline

- Prioritize true black in dark mode and retain a legible light appearance.
  Use high-contrast text, restrained gray metadata and a muted teal accent.
- Keep the navigation title compact with a trailing, accessible export action.
- Group by editable event timestamp using the current local calendar and time
  zone. Show the newest day and entry first, with a deterministic UUID
  tie-break. Recompute day headers after midnight, edits and zone changes.
- Pair a compact local time column with a wrapping message. At accessibility
  sizes stack the fields. Provide full spoken dates and times.
- Keep the bottom composer reachable above the keyboard and safe area.
  A thumb-sized button and the Done key should save with the current instant.
  Preserve the draft on ordinary save failure.

## Editing and sharing

Open the editor on tap. Support native date and time controls, cancellation
and reset to the original creation time. Preserve the exact instant on
message-only edits. Test daylight saving transitions and changes between
time zones. Keep swipe deletion with confirmation and a VoiceOver action.

Require deliberate selection, offer Select All, and warn that recipients
can read and retain exported files. Support Markdown, JSON, plain text and PDF
through the system share sheet. Export the selected messages and their current
event timestamps oldest first, in UTC. Omit IDs and the separate creation field.

## Acceptance

Use fictional entries for all screenshots. Check small, medium and large
iPhones in portrait and landscape, including 16e-size displays. Verify
Dynamic Type through accessibility sizes, VoiceOver labels and focus order,
44-point targets, keyboard reachability and color contrast.
