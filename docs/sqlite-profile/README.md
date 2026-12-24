# Local SQLite timing and safety checks

Base 876d228. Run scripts/profile_sqlite.py from this tree with the source
directory on PYTHONPATH for the desired revision. The four CSVs correspond
to before (876d228), snapshot (5047bb6), reuse (4ced7b6) and after
(73f84b03b3c4cac42fa1b585132656a2cbd04563). Same Windows machine, SQLite
DELETE journal and synchronous FULL throughout. Use Python without -O.

```powershell
$env:PYTHONPATH=(Resolve-Path src).Path
python scripts/profile_sqlite.py
python scripts/adversarial_replay.py
python scripts/scale_shared_sdk.py
python examples/action_ledger.py
python -m foundry_lost_receipt_demo.mock_server -- python -m foundry_lost_receipt_demo.example reconcile
python -m pytest -q --basetemp="$env:TEMP\perf-$([guid]::NewGuid())"
```

Each profile runs 520 samples per read mode and 24 per open or write mode
per worker count. Nearest-rank microseconds. Timer measures empty branch
overhead. Open includes schema checks and close. Snapshot includes a keyed
read. Reserve measures BEGIN IMMEDIATE and rollback including wait.
Commit measures commit after a single insert, including sync and locking.
No OS-level fsync isolation. Fresh includes guarded invocation and outcome.
Workflow adds local evidence persistence and card read. No network latency.
Component throughput spans first start to last finish, including loop gaps
and lock waits. Mixed native and SDK use the existing 26-case harness with
pool startup, scoring and reopen checks as described in ../local-replay.
One sample run per revision, no statistical confidence intervals. Small
write samples have noisy tails. These are observed rates, not hard limits.

## Why it works

EXPLAIN showed indexed action lookups on invocations, evidence and proofs.
Projection SQL fell from ten statements to eight including ledger setup,
with one evidence fetch instead of two. Reads reuse only rows in the
transaction. No long-lived cache. Without an adapter no preflight is needed.
With one, authentication of the binding and attempt scope still precedes
evidence ingestion. A read transaction may return a receipt or hold.
Every path to the callable must first commit the claim under BEGIN IMMEDIATE,
re-reading binding, attempts and evidence there. A subprocess exits inside
the write after the claim. Restart holds until exact evidence arrives.
An independent reserved writer permits verified reads while blocking new
claims. Conflicting evidence ID reuse is rejected through the API. This
does not detect hostile file edits or prove all possible schedules.

Keep one idle connection per worker. No durability settings changed.
For multi-host dispatch use a transactional PostgreSQL adapter with unique
tenant/action and attempt keys, per-action row locks, append-only evidence
and synchronous commit before dispatch. Recheck all predicates under the
lock and rerun crash and competing-worker tests before adoption. No
PostgreSQL, live MCP server or workflow service was benchmarked. The suite
exercises the bundled synthetic MCP trace compiler and local workflow only.

Four-worker 100k mixed SDK replay went from 514.8 to 3106.7 decisions/s
and p95 from 47.329 to 1.758 ms. Native reached 7551.3/s and 0.765 ms.
Both recovered 38464 and held 61536. The four-worker component profiles
met 1 ms p95 separately for receipt and projection. Mixed replay, fresh
writes and eight-worker reads missed it. No formal proof or latency SLA.
