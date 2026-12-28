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

A v1 entry derives its event time from its creation time. A v1 record that
already contains a `timestamp` field, even a null one, has ambiguous version
information. Initial migration rejects it before generating secrets or
replacing the source. A v2 record still requires a valid timestamp.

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
authenticated record snapshot before generating readable output. The share
registry keeps the committed file digest in memory until cleanup. A later
change to the log invalidates that prepared selection at handoff.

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

### Reusing validated records

The visible session is bound to the exact committed ciphertext digest.
A new commit with identical records still invalidates an old session on its
next write or share. Each operation rereads the marker, key and file and
authenticates the whole ciphertext. The session retains record offsets
alongside its entries. It keeps no extra decrypted file or cached key.

A write may reuse unchanged JSON objects from that authenticated payload.
The ID, creation and event times and message bytes must match. An unordered
source falls back to full encoding. Before recording a pending transaction,
the app authenticates, decodes and validates the entire proposed file and
compares every record. The journal, file protection, atomic replacement,
readback and final marker are still required. The live app performs opens
and durable mutations on a worker, then publishes a verified snapshot on
the main actor. The synchronous test interface uses the same transactions.

### Validation at the storage boundary

Only the known envelope and entry fields are accepted. Unknown or repeated
JSON keys, including equivalent escaped spellings, fail closed before
migration. Preserve the original file for controlled recovery if an older
development variant included undocumented fields. Event and creation
instants must fit the four-digit UTC export range. Check original message
UTF-8 bytes as well as semantic equality before accepting a writer snapshot.

Require a real store directory and a regular single-link file. Descriptor
checks compare the device, inode and length with the path after reading.
These are defense in depth for an app with no other authorized writer.
They cannot prevent every concurrent replacement by a privileged actor.
The privacy manifest records the file metadata category for operations
inside the application container. Confirm the declared reason against the
shipping SDK and built privacy report before distribution.

### Write verification and memory

Each mutation authenticates the current revision and verifies its records against
the session before preparing the replacement. Separate encoding and sealing
scopes limit the lifetime of full-size buffers. The replacement is authenticated
and decoded before writing. File comparisons read at most 256 KiB at a time.
Before committing the marker, the store checks the key again and requires the
exact replacement bytes. An ambiguous failure can leave a pending revision
for recovery on reopen. Whole-document serialization and encryption still
require substantial memory. These checks assume the single app writer.

### Worker and recovery

The main actor admits one live load or mutation at a time. The worker uses
a fresh disk handle and the same process-wide transaction lock. Captured
edit and delete rows must still match, including the exact message bytes.
Lock cancels the task and revokes its session. A cancelled operation can
leave a pending journal, or can finish a replacement that already began.
Reopen authenticates the recorded outcome. A late completion cannot
publish into the new session.

Migration computes its canonical payload once per attempt. After streaming
the entire installed file against the prevalidated sealed candidate, it
checks the current key, authenticates the identical bytes and verifies the
pending payload digest again. No second decoded array is needed for this
comparison. Record density, synchronous export generation and handoff
validation still require memory and responsiveness testing.
