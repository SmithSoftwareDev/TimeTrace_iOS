# TimeTrace roadmap

TimeTrace v0.1 is an unfinished development version. Use fictional data only.
Version 1.0 is reserved for the first stable release.

## Phase 0 · Source preparation

Review the public file list, developer attribution, asset rights, identity
compatibility, secret scans and portable checks. Preserve the existing license
and history. Confirm upstream action pins before using CI.

## Phase A · Native baseline

Build the shared scheme on an isolated Mac. Compare the validator with
sanitized genuine Xcode results, including failing and skipped cases. Require
the original 21 methods and all additions to pass individually. Record the
tested revision, toolchain and simulator. See [native acceptance](docs/NATIVE_ACCEPTANCE.md).

## Phase B · Storage and privacy

Implement [authenticated storage](SECURITY.md), device-only key management,
interruption-safe migration, protected-data coordination and inactive-screen
shielding. Preserve exact identities and timestamps across upgrades. Test
corruption, key loss, lock, failed writes and recovery before independent review.

## Phase C · Timeline and sharing

Follow the [design goals](docs/DESIGN_DIRECTION.md) for local day sections,
corrected timestamps, accessible dark and light appearances and one-handed
entry. Require deliberate selection and a clear warning about readable exports.
Test sharing, cancellation, temporary file cleanup, calendar changes and DST.

## Phase D · Integrated qualification

Repeat all checks on the combined revision. Verify lock and upgrade behavior,
file protection, backup exclusion, offline use, accessibility, export cleanup
and large synthetic logs on physical iPhones. Resolve security findings.

## Phase E · Release decision

Review distribution rights, privacy disclosures, production identity and
signing, final test evidence and release documentation before owner acceptance.
