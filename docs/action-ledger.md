# Verified Action Ledger

Run from this checkout in PowerShell with Python 3.10+.

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python examples/action_ledger.py
```

The synthetic write saves a record and times out. The first card shows UNKNOWN.
A read-only check finds synthetic_42. The next card shows LANDED while approval
and payment remain PENDING. Nobody has proved the caller received a message.

## Host contract

Persist two random UUIDv4 values before dispatch, one per tenant and one per
immutable logical action. Use ActionLedger.key(tenant, action) as the WriteTool
action ID, with a fresh opaque attempt ID per invocation. Keep the same intent
fingerprint across attempts. Use the action UUID as the BookingQueue booking ID.
Give the queue and SQLiteEvidenceStore the same private, persistent local file.
Use a separate idle SDK connection per worker. See the [guard and queue
contract](retry-guard.md) for concurrency and recovery limits.

ActionLedger(store).read(tenant, action) takes a local snapshot. Reads do not
refresh a connector, dispatch a write, send a notification or enqueue work.
The ledger never authorizes retries. Keep the existing guard enabled wherever
retry prevention is required. Observation alone cannot prevent duplicates.

| Card field | Evidence and interpretation |
| --- | --- |
| attempts | Invocation order. IN_FLIGHT can survive a crash. RETURNED and RAISED describe execution only. TIMEOUT means built-in TimeoutError. A connector 504 should be classified by the host adapter as TimeoutError if known. No error text is parsed. |
| destination, record_id | Use WriteTool.check with an independent read-only lookup correlated to the exact action and attempt. A single reliable observed record establishes LANDED. Multiple records, missing timing or conflicts require review. Execution traces alone establish no record ID. |
| acceptance | The authoritative business approval source can report pending, accepted or rejected. Existence alone cannot confirm a booking. |
| payment | Require separate billing evidence for pending, paid or failed. |
| notification | Require independent delivery evidence for NOTIFIED. A queued message or accepted booking is insufficient. |
| handoff | Local front-desk queue state only. ACKNOWLEDGED does not prove notification. Missing evidence remains UNKNOWN. |

Only trusted adapters may call append after verifying an independent fact
against the exact tenant, action and applicable record. Validate signed receipts
in the host when available. The SDK VerifiedReceipt is an unsigned correlation
result. The ledger cannot authenticate a caller's assertion. Never expose append
to the model. Require all applicable business conditions before caller confirmation.

Supply a stable random proof UUID per fact and a positive monotonic source
revision per action and evidence category. Exact replays return False. Reusing
a proof ID with changed content raises ValueError. The highest revision wins,
with conflicting states at that revision reported as UNKNOWN. History retains
the original append order and UTC ingestion time. It covers business and
notification proofs. Attempts and queue acknowledgments reflect current SDK
state. SQLite provides no tamper protection or distributed coordination.
Recover missing observations from source systems after crashes. A storage
error means unavailable evidence and must never trigger a new write.

Keep the proof mapping and authorization in the host. Store only approved
opaque identifiers. The card accepts destination IDs of 1–128 ASCII letters,
digits, underscores or hyphens. Use a stable opaque receipt reference for
other formats. Syntax cannot guarantee redaction. Never pass personal data,
credentials, bodies or exception messages as identifiers. The exact record
ID is excluded from repr but available to authorized readers and serializers.
Restrict database, backups and exports accordingly.
