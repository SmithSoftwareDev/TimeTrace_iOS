# TimeTrace design goals

These goals guide the Phase C implementation and the physical acceptance
checks. Use original artwork and native system typography.

## Timeline

- Prioritize true black in dark mode and retain a legible light appearance.
  Use high-contrast text, restrained gray metadata and a muted teal accent.
- Keep the navigation title compact with a trailing, accessible export action.
- Group by editable event timestamp using the current local calendar and time
  zone. Show the newest day and entry first, with a deterministic UUID
  tie-break. Use Today and Yesterday headings relative to the current local
  day, otherwise a full date. Refresh after midnight, edits and zone changes.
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

Start each export sheet empty, require deliberate selection, offer Select
all and Deselect all, and warn before generation that recipients can read
and retain exported files. Newly added entries are not silently selected.
Show full local dates and zone-bearing times in selection rows, so entries
with the same visible timeline clock remain distinguishable. Support Markdown, JSON, plain text and PDF
through the system share sheet. Export the selected messages and their current
event timestamps oldest first, in UTC. Omit IDs and the separate creation field.

## Acceptance

Use fictional entries for all screenshots. Check small, medium and large
iPhones in portrait and landscape, including 16e-size displays. Verify
Dynamic Type through accessibility sizes, VoiceOver labels and focus order,
44-point targets, keyboard reachability and color contrast.
