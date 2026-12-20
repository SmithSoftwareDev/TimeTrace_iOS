# v3 storage candidate

Development only; use fictional entries. This is a description of the candidate,
not evidence of native or physical acceptance. See SECURITY.md.

The original sandbox path and bundle IDs remain unchanged. Binary framing is
`TimeTrace` (9 ASCII bytes), zero separator, version byte 3, then CryptoKit's
combined GCM representation (12-byte nonce, ciphertext, 16-byte tag).
The 11-byte header is additional authenticated data. Authenticated plaintext
is the existing version-2 JSON record envelope. The serialized payload is
bounded to 64 MiB; over-limit reads/writes fail without truncation.

The two non-synchronizing Keychain generic-password accounts share a stable
app-specific service. They use unlocked-only, device-only accessibility.
One holds a 32-byte CryptoKit-generated key. The other holds one of these
fixed-length marker frames:

| State | Marker payload | Allowed behavior |
| --- | --- | --- |
| Absent | None | Only with absent key: validate legacy source or initialize absent file |
| Fresh pending | 2, 32-byte SHA-256 of intended empty payload | Absent file; or exact authenticated pending payload |
| Legacy pending | 3, 32-byte SHA-256 of source, 32-byte SHA-256 of intended payload | Original source bytes; or exact authenticated pending payload |
| Ready | 1 | Authenticated v3 log only, including encrypted empty log |

Before creating a key, record the pending marker. A failure before replacement
preserves the original legacy bytes. After replacement, reopen authenticated
ciphertext and compare the pending payload digest before finalizing. If a
replacement completed but finalization did not, retry verifies the committed
payload without rewriting. An absent or inconsistent initialized file, absent
key for ciphertext, orphan key, unknown state, legacy downgrade or failed
authentication is an error; no reset, key replacement or empty substitution.
A fresh pending state with no file can only initialize an empty log. Keychain
state may survive reinstall, and an initialized missing file is not treated as
a fresh installation.

Ordinary mutations require the ready marker and authentication of current
on-disk contents equal to the caller's previous record set. A process-wide
transaction lock serializes disk operations; the target has no extensions,
shared containers or external writers. The candidate is sealed and opened
before atomic replacement. Publishing entries follows the successful atomic
write. Ordinary failed writes retain the original published entries and draft.
A stale writer or security-state error requires safe reload.

The app requests complete file protection and directory backup exclusion.
There is no guarantee of forensic erasure, cross-device recovery or protection
against a privileged rollback of both disk and Keychain state. The bounded
migration's canonical JSON encoding is checked by digest; if an interrupted
migration crosses an incompatible encoder change, retry fails closed instead
of discarding or replacing records. See [protected-data coordination](PRIVACY_LIFECYCLE.md) for the Phase B2
lifecycle design. Physical-device checks remain separate work. No sensitive records may be used
until independent review and the remaining acceptance gates pass.
