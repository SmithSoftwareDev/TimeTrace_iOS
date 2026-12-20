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
| Old development ready | 1 | On load only, authenticate the existing v3 log and bind its exact bytes without rewriting |
| Committed | 4, 32-byte SHA-256 of complete ciphertext file | Authenticate the exact bound v3 bytes only |
| Writing | 5, 32-byte previous and 32-byte intended ciphertext digests | On recovery, accept and authenticate exactly one of these two candidates |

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

Ordinary mutations require the committed marker, its exact file fingerprint,
and authentication of current on-disk contents equal to the caller's previous
record set. A process-wide transaction lock serializes disk operations; the
target has no extensions, shared containers or external writers. Seal and
authenticate the candidate before recording the writing marker, then replace
the file atomically. Verify the persisted exact bytes before binding their
digest in the committed marker. Only then publish the new entries. A failed
replacement is an ordinary uncommitted failure only if the old exact file and
committed marker can be established. A throwing replacement that actually
installed the exact candidate may be recognized as committed. Ambiguous or
interrupted transactions block mutation and sharing until authenticated reload.
An ordinary failed write retains the previous published entries and draft;
integrity failures revoke the view session and in-flight app-owned exports.
Export creation independently checks the current committed file against the
authenticated record snapshot before generating readable output.

The app requests complete file protection and directory backup exclusion.
There is no guarantee of forensic erasure, cross-device recovery or protection
against rollback of both disk and Keychain state.
The committed marker detects replay of older authentic ciphertext after a
completed commit. During an incomplete write, either recorded candidate can
be valid: an attacker replaying exactly the prior file before reconciliation
may still discard the intended change. Old one-byte development markers and
legacy plaintext cannot establish freshness retroactively; first authenticated
binding preserves whichever valid development file exists at upgrade. This
is not a monotonic hardware counter or guaranteed forensic erasure. The bounded
migration's canonical JSON encoding is checked by digest; if an interrupted
migration crosses an incompatible encoder change, retry fails closed instead
of discarding or replacing records. See [protected-data coordination](PRIVACY_LIFECYCLE.md) for the Phase B2
lifecycle design. Physical-device checks remain separate work. No sensitive records may be used
until independent review and the remaining acceptance gates pass.
