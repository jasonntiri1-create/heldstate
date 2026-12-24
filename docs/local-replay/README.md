# Local synthetic adversarial replay

Base de26be51b06e031256dbdb4d943ca532612de546. Run from the source checkout
with Python 3.13 and PowerShell. No provider credentials or requests.

```powershell
$env:PYTHONPATH=(Resolve-Path src).Path
python scripts/adversarial_replay.py | Tee-Object replay.log
python scripts/scale_shared_sdk.py | Tee-Object race.log
```

## What the counters mean

Seed 2412 shuffles balanced repeats of 26 fixed snapshots, independently
reset for scoring each decision. Sizes are per policy. SQLite is shared
between four worker threads with separate connections. Peak counts overlapping
local operations including lock waits. This is neither request concurrency
at a provider nor a count of simultaneous CPU instructions. Latency uses
nearest rank in microseconds for each decision, excluding fixture setup.
Throughput includes pool startup and scoring. One run, warm caches, fixed
policy order. Other local tests overlapped part of the large stage.
Do not interpret timing as an isolated or production capacity estimate.

* Blind treats HTTP 200 or queue acknowledgment as success and everything
  else as failure followed by a fresh write without an idempotency key.
  Duplicates count simulated writes over an existing original. Unsafe counts
  retries without conclusive permission, including when no original existed.
  False failure counts failed classifications where an original existed.
* Native stores the intent, unique external ID and independent states in
  SQLite. It scans pages of one record with a lookalike first and requires
  an exact, unique marker and attempt. Inconclusive reads hold. Both robust
  policies share the same durable handoff implementation. Native uses a
  lock-protected external-ID map in the separate race.
* SDK uses the same lookup at setup to seed destination evidence, then
  invokes the actual guard and reads the ledger on each replay. Its cost
  excludes initial lookup and persistence. Native repeats the lookup each
  time but reads current states directly. Neither policy has network delay.
  No terminal-negative retry is authorized in these snapshots.
* False confirmation means asserted destination success without an original.
  Eligible counts attributable unchanged actions, recovered counts those
  reported landed. Blind successes in this column are lucky classifications,
  not verified receipts. Wrong business, notice and desk include missing
  evidence as well as incorrect assertions. Blind omits the pending,
  notification and handoff facts. No policy asserts payment or notification
  without proof. Holds include drift. Restart comparison covers SDK cards
  after each stage, including the single deduplicated contact-only handoff.
* Race timing in milliseconds is SDK only. Each of 20 waves uses a fresh
  action. The receiver appends once and throws TimeoutError. Blind appends
  and native setdefault are local destination models. No external commits.

## Evidence boundary

These are equivalent evidence states, not 26 different fault injectors.
504 with later commit, discarded result, missing trace, stale Hermes/n8n
work and duplicate jobs reduce to timeout plus attributable record.
Late 200 is a returned invocation. Pre-dispatch and post-send crashes
start with durable in-flight rows. Post-receipt restart reuses stored proof.
Contact only, shared slot and matching values cannot prove the target.
A later human overwrite hides the marker. Reliable history is modeled by
a preserved attributable row. Timestamps, last editor and matching fields
alone never establish ownership. Ambiguous records and wrong attempt fail
closed. Slow/429/stale/partial/truncated share an inconclusive lookup.
Queue acceptance is historical. Independent pending approval and payment,
verified notification and unknown notification are separate cases.

Unmeasured gaps include actual provider scheduling and pagination failures,
field history APIs, worker epochs, multi-host leases, OS kill or power loss,
crash between handoff and notification, external exactly-once delivery,
multi-step contact orchestration and native key expiration. No Salesforce,
Pipedream, Stripe, Hermes or n8n execution. Prior SDK unit tests cover
terminal-negative, storage failure, atomic batch rollback and proof conflict.

## Results for harness 478bbedb6380e9a9b52eeff1ce54479e5b486b92

333,300 aggregate decisions across three policies, plus 80 race attempts.
All 104 card comparisons matched. At 100,000 per policy both evidence-aware
paths recovered 38,464 and held 61,536. Native achieved 6,429/s versus
514.8/s for SDK, with p99 1.4074 ms versus 126.8467 ms. Blind projected
69,231 duplicate effects. The race measured 80 blind versus 20 native and
20 SDK effects. No incremental correctness win over native was observed.
SDK supplies reusable evidence history and a guard, with substantial local
contention cost. Investigate the write reservation during verified replay.

Four concurrent workers averaged 128.7 SDK decisions/s each. Two billion
simultaneous blocking attempts would need two billion in-flight slots,
equivalent to 500 million four-slot groups. Even 1 KiB per slot would take
about 2 TB before runtime overhead. At measured aggregate throughput two
billion sequentially queued decisions would take about 45 days assuming
constant throughput. Neither estimate predicts distributed performance.
The largest SDK stage took about 194 seconds, so a million exceeded budget.
