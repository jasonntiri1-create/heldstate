# Hardened integrity boundary (experimental)

`heldstate.integrity.HardenedRetryGuard` is the strict write path for a
host that needs protection beyond the v0.7 local guard. It is not enabled by
changing a flag on an existing store: legacy operations require explicit
reconciliation and migration. Continue using the shadow observer for
observe-only data; its conclusions are not authenticated confirmations.

The host must provision a **separate, independently durable authority** and
its three distinct random keys (approval, provider, destination). Do not
save keys, authority state or backups with the runtime database. Keep them
in a trusted process outside the model and untrusted readback adapter.
The included SQLite reference authority is a local filesystem implementation:
it is useful for testing and separate-volume/backup-domain deployment, but
does not itself provide network authentication, hardware key custody,
independent replication or rollback resistance if both databases are restored.

## Contract

- Trusted approval code mints an opaque operation ID once per approval,
  persists it independently and signs the authority ID, tenant, operation
  ID and canonical intent fingerprint. Never let a model sign or mint a
  replacement approval. Reuse the authority and operation ID across retries.
- Compute the fingerprint from the **actual** destination, tenant and
  immutable dispatch arguments at the trusted write entrypoint. The write
  callback must be host-controlled, issue only the approved external write
  and contain no hidden retry or side effect outside the guard.
- Provision a fresh authority explicitly with `SQLiteIntegrityAuthority.provision`;
  open with its original keys using the constructor. Missing, corrupt or
  misconfigured authority state fails closed; never auto-create it.
- Bind a fresh persistent runtime store with `guard.enroll()` exactly once.
  Each dispatch increments the independent generation and atomically records
  a claim before committing the local checkpoint. A crash between commits,
  storage rollback, authority mismatch or missing checkpoint blocks dispatch
  across all actions until an operator reconciles the authority and runtime.
  There is deliberately no automatic reset or re-enrollment.
- The readback adapter may transport signed facts only. An independent
  trusted destination observer signs LANDED proofs; a separate provider
  observer signs TERMINAL_NOT_LANDED only if the attempt **cannot complete
  later**. An empty lookup is not this proof. Evidence is bound to the
  authority-scoped action, exact fingerprint, attempt, source, observation
  time and unique evidence ID. Replays and stored evidence are revalidated.
  Conflicting or incomplete facts hold rather than confirm or retry.
- A raw successful response or execution exception never establishes
  confirmation. Only authenticated destination evidence may return CONFIRMED.
  A retry requires signed terminal exclusion of every preceding attempt.
  `dispatched` records that the write callback was invoked, not that an
  external write committed. UNKNOWN means hold.
- Optional externally anchored runtime receipt snapshots detect rollback
  of the private PostgreSQL chain. A dirty transition blocks the next
  dispatch; a completed transition must extend the previously trusted
  chain. This mode serializes runtime transitions, and full-chain checking
  costs grow with history; no throughput or latency claim is made.

## Minimal synthetic example

```python
from pathlib import Path
from secrets import token_bytes
from heldstate.shadow import SQLiteEvidenceStore
from heldstate.integrity import (
    SQLiteIntegrityAuthority, HardenedRetryGuard, fingerprint,
    issue_authorization, attest,
)

# Demonstration only. In deployment, key custody and independent storage
# must be provisioned by the trusted host, not by its agent.
approval_key = token_bytes(32)
keys = {"destination": token_bytes(32), "provider": token_bytes(32)}
authority = SQLiteIntegrityAuthority.provision(
    Path("authority.db"), approval_key=approval_key, evidence_keys=keys
)
with SQLiteEvidenceStore("runtime.db") as store:
    guard = HardenedRetryGuard(store, authority)
    guard.enroll()
    intent = {"tenant": "tenant-1", "destination": "synthetic", "amount": 100}
    fp = fingerprint(intent)
    auth = issue_authorization(
        approval_key, authority_id=authority.state()[0], tenant="tenant-1",
        operation="previously-approved-operation-1", intent_fingerprint=fp,
    )
    result = guard.invoke(auth, "attempt-1", intent_fingerprint=fp,
                          write=lambda: None)
    assert result.status == "UNKNOWN"  # raw return does not prove arrival
```

Only a trustworthy independent observer may call `attest` after verifying
the destination fact; never have an arbitrary adapter sign its own input.

## Boundaries

These controls do not make an ultimately compromised approval or evidence
signer trustworthy, prevent direct external calls outside the entrypoint,
or detect a coordinated rollback of every trusted authority/checkpoint copy.
The reference authority uses HMAC with separate keys; the trusted process
must protect all keys, and production key isolation/remote authorization
service remains a deployment requirement. Legacy APIs are unchanged and
must not be treated as the hardened boundary. No automatic migration or
production deployment is included.
