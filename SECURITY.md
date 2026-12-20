# TimeTrace v0.1 security policy

**Unfinished and unsuitable for sensitive information.** Use fictional entries
only. This development candidate implements authenticated storage, device-only
Keychain items and in-place v1/v2 migration. It requests complete iOS file
protection and backup exclusion, with atomic writes. Native qualification,
independent security review, integrated screen-shielding/protected-data
qualification and hardware evidence remain required before sensitive use.

## Reporting vulnerabilities

Use GitHub private vulnerability reporting if enabled. Otherwise contact
[Smith Software Development](mailto:contact@smithsoftware.org) to arrange
private disclosure. Include the affected revision and synthetic reproduction
steps. Keep notes, keys, personal screenshots, identifiers, raw logs and
exports out of public issues and CI artifacts.

## Threat model

The planned protection covers disclosure of copied app files and detection of
tampering with stored notes, identities and timestamps. It cannot prevent
authorized access on an unlocked device, a compromised OS or keyboard, memory
inspection, privileged rollback of both files and Keychain state, forensic
recovery or retention by a share recipient. A committed fingerprint rejects
replays of older authenticated files after a completed commit. An interrupted
write can reconcile either exact recorded candidate, so replay of the prior
candidate before reconciliation remains possible. Previously unbound
development stores cannot establish historical freshness retroactively.

Maintain offline operation without networking, tracking, advertising, accounts,
analytics, cloud sync, shared containers, third-party runtime libraries or
permission prompts. Never log security material or personal content.

## Requirements before sensitive use

### Storage and keys

- Use Apple CryptoKit AES.GCM with a randomly generated 256-bit key and a
  fresh nonce per encryption. Use the framework's authenticated seal and open
  operations. Encrypt the complete serialized log, including IDs, both dates
  and all private metadata. Authenticate a fixed, unambiguous binary format
  header as additional data. Expose only nonsensitive framing and version.
- Store the validated 32-byte key as an app-specific generic password in the
  Security framework Keychain. Use a stable service and account, no shared
  access group, no synchronization and
  `kSecAttrAccessibleWhenUnlockedThisDeviceOnly`. Avoid long-lived key caching.
  Never persist keys in files, preferences, URLs, logs, exports or source.
- Explain that key loss makes ciphertext unrecoverable. Device-only keys do
  not automatically transfer to another device. Keychain state may survive
  app deletion. Recommend a strong device passcode because iOS regards a
  device without a passcode as unlocked.
- Seal every successful write, including the empty log after final deletion.
  Encode in memory. Use complete file protection, directory backup exclusion
  and atomic replacement. Bind the exact ciphertext digest in the device-only
  Keychain; journal the previous and intended digests before replacement. Only
  publish after confirming exact persisted bytes and finalized binding. If
  the outcome is uncertain, block further writes until authenticated reload.

### Migration and failure handling

Validate legacy v1 and v2 records in a bounded migration. Preserve all IDs,
messages, creation instants, corrections and ordering. Seal and authenticate
the candidate before replacing the same logical file. Avoid plaintext staging
or rollback copies. Confirmed failed writes must preserve the previous file.
After an unconfirmed migration replacement, report uncertainty and leave the
pending marker for authenticated recovery; never promise unchanged bytes.

Keep durable, device-only, non-synchronizing migration state in the Keychain.
Reconcile interruptions across key creation, sealing, file replacement and
marker finalization. Finalize a pending commit only after verified authenticated
reopening. Once initialized, reject legacy fallback and downgrade.

Distinguish first use from a missing file, stale Keychain item after reinstall,
unavailable or invalid key, locked device, format error and failed authentication.
Block mutation and sharing, revoke stale sessions and offer safe retry on uncertainty. Never silently reset, erase
or substitute a key for existing ciphertext. Any future destructive reset
requires an explicit irreversible warning and confirmation outside quick entry.

### Screen and export privacy

Cover all inactive scenes and sheets with a neutral placeholder. On loss of
protected data, prevent mutation and sharing, invalidate stale work and clear
accessible decrypted state. A confirmed unlock revokes any unlatched session
before authenticated reload, even if a preceding lock signal was missed.
Retain drafts after ordinary write failure. Avoid claims of screenshot prevention or zeroization.

Markdown, JSON, text and PDF exports are readable by design. Each new export
sheet starts with no records selected. Require deliberate selection and show
a readable-file warning before generation. Verify the current session and
registered file before handing its URL to the activity controller. Include
only selected messages and current event timestamps. Keep keys, UUIDs and
separate creation fields private. Use random temporary subdirectories,
complete file protection and best-effort cleanup on dismissal, failure,
activation, unlock and relaunch. Retry unsuccessful app-owned cleanup without
deleting live shares. External destinations can retain copies.

## Required evidence

- Exercise Unicode and metadata round trips, fresh nonces, repeated writes,
  deletion to empty and inspection for plaintext or key bytes in persistent
  files, temporary storage and diagnostics outside intentional exports.
- Reject wrong, missing, inaccessible and wrong-length keys, unsupported
  versions, truncation and changes to header, nonce, ciphertext or tag.
  Confirm unchanged bytes on read or confirmed noncommit errors and no
  automatic key replacement. Verify post-replacement uncertainty separately.
- Exercise v1 and v2 upgrades, interruption at each migration and journal boundary,
  failed replacement, stale or missing state, replay of a previously valid file,
  failed finalization, concurrency and low storage.
- Check protected-data transitions, Keychain behavior, restart, upgrade,
  backup flags, file protection, screen privacy and export cleanup on hardware.
- Require independent security review of the implementation, actual native
  results and [physical acceptance](docs/NATIVE_ACCEPTANCE.md).

## Apple documentation

- [CryptoKit AES.GCM](https://developer.apple.com/documentation/cryptokit/aes/gcm)
- [Device-only Keychain accessibility](https://developer.apple.com/documentation/security/ksecattraccessiblewhenunlockedthisdeviceonly)
- [Keychain item accessibility](https://developer.apple.com/documentation/security/restricting-keychain-item-accessibility)
- [Complete file protection](https://developer.apple.com/documentation/foundation/nsdata/writingoptions/completefileprotection)
