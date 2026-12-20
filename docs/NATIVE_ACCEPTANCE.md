# TimeTrace native qualification

TimeTrace v0.1 (build 3) is unfinished. Use only fictional data in isolated
installations. Prior revisions have native simulator evidence; require exact
commit/tree qualification of the current integrated revision before relying on
it. Hardware acceptance remains pending.

## Phase A · Simulator baseline

Run the full [portable suite](../CONTRIBUTING.md) first. This suite mocks Apple
commands and runs separately so the shell tests cannot recursively invoke it.
Use Python 3.9+, macOS with Xcode 16+ selected, and an available iPhone simulator
running iOS 17 or newer. Use a clean checkout of the intended revision.

```sh
python3 -m unittest discover -s scripts/tests -v
bash -n scripts/validate-ios.sh
bash scripts/validate-ios.sh
```

The native command checks the project and shared scheme, then chooses the
newest eligible simulator. Set `TIMETRACE_SIMULATOR_ID` to request a specific
eligible simulator. Test the deployment floor and a current runtime. Check
the Release simulator configuration separately. Use only isolated synthetic
installations because the host app opens its own store at launch.

The manual workflow runs the portable checks and Debug simulator tests.
Confirm the intended revision, runner availability, cost and upstream action
pins before an authorized dispatch. It requires no signing credentials.

### Evidence contract

- Check the [21 original identities](../scripts/baseline-tests.txt) against
  recursive Swift source discovery. All additions are also required.
- Require successful xcodebuild and both xcresulttool commands. Verify one
  passing plan, one TimeTraceTests unit test bundle, passing suites and exactly
  one passed leaf per expected target, suite and method. Match the bundle and
  suite against the method identifier. Reject duplicates and unexpected cases.
- Require a successful summary with integer total and passed counts matching
  the inventory, zero failures, skips and expected failures, and an empty
  failure list. Missing, malformed or contradictory evidence blocks acceptance.
- Compare the parser with sanitized genuine success, skipped and failed runs.
  Verify node types, identifier formats, ancestry, test counts and any nested
  result details. Retain failing examples as sanitized regression fixtures.
  Investigate schema differences without relaxing identity or status checks.

### Evidence handling

The script creates a new directory under `artifacts/` or uses a fresh path
specified by `TIMETRACE_OUTPUT_DIR`. Existing directories are rejected.

- `private/` holds handoff.log, the project and destination listings, raw build
  log, DerivedData, TimeTrace.xcresult and raw summary and tree JSON. These may
  contain names, device identifiers, paths and other private information.
  Keep them local. Record commit, ref, working tree state, macOS, SDK, Xcode
  build and selected simulator runtime and UUID for controlled review.
- Only `evidence/validation.json` is eligible for upload. It contains the
  test target, platform, passed count and verified source identities.
  The workflow uploads this file on success for seven days. No raw failure
  log or result bundle is uploaded. For a failed hosted run, reproduce on a
  controlled Mac to retain the first diagnostic privately.
- Review the complete evidence before accepting the revision. Keep device
  testing separate from simulator qualification.

## Phases B and C · Security and design

Follow the [security requirements](../SECURITY.md) and
[design goals](DESIGN_DIRECTION.md). Keep the baseline JSON regression for
the legacy codec. During the encryption transition, verify authenticated
on-disk data and decoded record equivalence in the integration test. Preserve
all original identity, date, ordering and failure assertions.

## Phase D · Physical acceptance

Use a separately approved development installation with stable signing and
bundle identity. Run the combined changes on a clean test phone and on a
synthetic upgrade installation. Include the following checks.

| Test | Expected behavior |
|---|---|
| Fresh launch | Empty state, no onboarding or permission prompts |
| One-handed capture | Enter short note and save from bottom composer. Time defaults to now |
| Edit message | Message changes. Event/creation timestamps and entry ID unchanged |
| Correct date/time | Native picker. Edited event timestamp persists and reorders timeline |
| Cancel edit | No changes persisted |
| Reset timestamp | Original creation timestamp restored exactly |
| Time zone / DST | Local day groups and Today/Yesterday headers update across midnight and zone changes. UTC export remains same instant. Check ambiguous native picker times and spoken repeated fall-back times |
| Relaunch | All saved entries and edits persist |
| Legacy migration | Check v1 and v2 migration into authenticated storage with exact dates, IDs, corrected order and safe interruption recovery |
| Failure behavior | Use isolated synthetic failure fixtures. No empty overwrite and no premature publication |
| Delete/cancel | Confirmed deletion persists. Cancellation retains entry |
| Selected export | Each sheet starts empty. Select all/deselect all and readable-file warning. MD/JSON/TXT/PDF only deliberately selected current entries. Oldest first using corrected UTC event timestamps. No original creation timestamps or UUIDs |
| Share | Save locally on iPhone. Cancel share. Check temporary cleanup and retry of failed removals without deleting a live share |
| PDF | Multiple pages, readable/selectable text, no omitted entries. Check emoji and long messages |
| Accessibility | Dynamic Type accessibility sizes, VoiceOver navigation/edit/delete/export, no clipped controls |
| Appearance | Light and dark mode, portrait and landscape |
| Offline | Launch and use in Airplane Mode. No app-caused permission prompts or network features |
| Encryption | Verify raw store is authenticated ciphertext, not readable JSON. Test Keychain accessibility, wrong/missing key, tamper handling and protected-data lock/unlock. Use synthetic logs |
| Screen privacy | Verify app switcher redaction on inactive/locked device with timeline, composer, edit sheet, export selection, share sheet, date picker and delete confirmation visible. Check fast lock/unlock, background/foreground, notification/Control Center interruptions and VoiceOver. Do not claim screenshot prevention |
| Protected-data lifecycle | Launch while locked where possible; verify no key/store initialization on unavailable data, no mutation/share, clearing of drafts/sheets on lock, exact reload after unlock, stale callbacks blocked, and no temporary export remains in the app sandbox where cleanup is possible. Confirm ordinary inactive/foreground transitions retain a draft. Check rapid lock/unlock, missed transitions during suspension, and cold restart |
| Export interruption | Lock with an active share; verify app-owned file cleanup or retry after unlock, no old share can be resumed, and stale completion cannot disrupt a fresh share. Files already given to destinations may remain |
| Large synthetic logs | Exercise increasing sizes, low storage, long PDF exports and locks during save/share. Measure UI responsiveness, memory and privacy-cover timing; the payload bound is not a guaranteed capacity |
| File protection | On real hardware, use a synthetic log and verify configured file-protection/backup attributes and lock behavior. Simulator alone is insufficient |
| Upgrade | With matching bundle identity, upgrade a synthetic install. Confirm records retained |
| Delete app | Verify synthetic private app data is gone. Exports saved elsewhere remain |

Record OS/device model, test action, expected/actual result, and PASS/FAIL for
each. Do not include personal log messages or screenshots in public issues.
Record failures privately and repeat after fixes.
