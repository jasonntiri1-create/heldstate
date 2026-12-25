# Opt-in retry guard (experimental)

The existing shadow observer is unchanged. To enforce a decision, opt in with
`RetryGuard` around one write tool, **outside all automatic transport retries**.
All workers for that tool must use the same persistent SQLite database on a local
disk. Route every attempt for an action through this guard. This design does not
coordinate separate databases/hosts, and cannot stop a retry hidden inside the
wrapped tool itself.

Supply the same logical action ID and intent fingerprint (SHA-256 of a canonical
action and its destination) across retries, and a distinct attempt ID each time
the wrapper is invoked. Before a write, Heldstate atomically records its claim. A
store failure stops dispatch, unlike the observe-only feature. A crash before
dispatch leaves the action unresolved; it does not authorize an automatic retry.

A readback adapter is optional and receives prior attempt IDs. It must be
read-only, use its own finite timeout, correlate results to this exact intent,
and supply real observation times on the guard's clock. A verified unique
delivery returns `VerifiedReceipt`, not a copy of the lost provider response.
Translate it explicitly in the tool's return type. Do not retry on
`ReconciliationRequired`; report that reconciliation or human review is needed.
A known queue state or ambiguous result cannot trigger another write.

Only reliable, conclusive provider evidence that **every previous attempt
cannot still complete** authorizes a fresh retry. Empty listings, elapsed time,
timeouts, and guesswork do not. This first guard does not send even where a
provider might allow same-key idempotent retry of an unresolved write. It does
not auto-retry, poll indefinitely, reach across tools, or alter the runtime's
policy outside the wrapped tool.

The first tool result or exception still reaches the caller unchanged. On the
next attempted retry the decision is based on independent, correlated evidence.
A later readback does not change the recorded historical knowledge.

## Delivery decisions for MCP and workflow hosts

The guard already commits an in-flight claim before dispatch, preserves the
first result or exception, checks the immutable intent and rechecks evidence
under a writer reservation before another send. A crash before sending,
during a remote request or after a commit but before local acknowledgment
can leave identical local state. The observer and WriteTool.check report
evidence only. Never route a retry from DIDNT_LAND or an exception alone.

For a guarded tool, inspect an existing business operation without claiming
an attempt. See the [runnable example](../examples/action_ledger.py).

```python
from dataclasses import asdict

decision = tool.decide(action_id, intent_fingerprint=fingerprint)
payload = asdict(decision)  # for an authorized host with opaque IDs
```

The default refresh calls the configured read-only adapter and can persist
evidence locally. Use refresh=False for stored evidence only. RetryGuard.decide
accepts an optional readback directly. Neither method dispatches. Route on
status and next_action. Treat reason as diagnostic text.

| status | next_action | Meaning |
| --- | --- | --- |
| CONFIRMED | USE_RECEIPT | One independently verified destination delivery. Use receipt.delivery_id. |
| SAFE_TO_RETRY | RETRY_THROUGH_GUARD | Reliable, timely terminal proof excludes completion of every prior attempt. Invoke through the same guard with a fresh attempt ID. |
| UNKNOWN | RECONCILE | Hold this operation. Check authoritative evidence or arrange review. Independent items can proceed. |

A decision is a snapshot. Another worker can claim a retry immediately.
Only invoke rechecks under lock. Missing attempts and disabled protection
return UNKNOWN. A first authorized operation starts through guarded invoke.
Invalid argument formats can raise validation errors. Never send on errors.

Persist the tenant-scoped business key before first dispatch, for example
ActionLedger.key(tenant_uuid, operation_uuid). Thread it through job restarts,
tool exceptions, delayed redelivery and fallback. Never substitute an MCP
request ID or worker lease. Preserve the fingerprint across attempts. A
changed destination or payload needs reconciliation and separate approval.
A fallback outside this guard, a hidden transport retry or another database
can bypass protection. The host must enforce routing and tenant access.

A socket close, expired lease, missing queued task, empty lookup, matching
amount or reference prefix cannot prove delivery or definitive absence.
Adapters must suppress ambiguous matches and authenticate provider evidence.
Facts referencing attempts outside the guarded operation now cause a hold,
including facts inserted directly into the shared evidence store.

CONFIRMED covers delivery only. Consult the [ledger](action-ledger.md) for
separate approval, payment and notification facts. UNKNOWN alone never
enqueues a booking. Only the trusted host can classify an unconfirmed
booking. A pending or acknowledged handoff never proves caller notification.

## Optional local voice booking handoff

Run `python examples/booking_handoff.py` with this checkout's `src` on
PYTHONPATH. The example discards its temporary database. Use a persistent,
private local file in deployment. No wrapper defaults change.

Only trusted host code deciding the outcome of an actual voice booking may
supply `BookingOutcome.UNCONFIRMED` to `BookingQueue.record`. Never expose
this decision to model or caller input. A verified booking, intent drift,
rejection, or a missing attempt does not qualify. Neither an empty readback,
a timeout, UNKNOWN, nor ReconciliationRequired alone classifies the booking.
Other outcomes return None with no queue action or caller wording.

Generate random UUIDv4 tenant and logical booking keys once, before dispatch.
Persist the mapping securely in the host and reuse both across attempts and
restarts. Scope the guard action to the tenant too. Never encode personal data
in IDs. Shape validation cannot detect disguised PII. Keep names, phones,
transcripts, requests, credentials, free text and exceptions out of this queue.
The host authenticates staff and authorizes tenant access. Restrict file and
backup permissions and agree retention before rollout.

For created, duplicate or unavailable, say only "I can't confirm that yet."
Never promise a callback or retry the booking. Invalid IDs raise ValueError
and require host correction. On failure keep the same safe wording, escalate
locally and replay only the handoff from durable host decisions. Recording
and booking are separate transactions, so recover gaps after crashes.
QueueUnavailable on read or ack means the operation needs checking.

Each voice.booking.unconfirmed.v1 event carries tenant and booking UUIDs,
UTC creation time and a stable event_id derived from type and both IDs.
Read pending(tenant_id), resolve details through the protected host mapping,
and verify current destination evidence before acting. A later confirmation
does not automatically remove historical work. ack(tenant_id, booking_id)
records review only. The destination remains authoritative for booking status.
Acknowledged keys suppress future duplicates until purged.

All workers must share one SQLite file on local disk. Independent files or
hosts do not coordinate. Reads do not reserve tasks. Multiple readers or a
crash before acknowledgment can repeat delivery. External consumers must
deduplicate by event_id atomically with their effects. No external delivery
or exactly-once processing is provided.
