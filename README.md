# Heldstate: transaction integrity for AI agents

Help stop AI agents from double-charging cards, double-booking appointments, and falsely confirming transactions.

When an API response disappears, Heldstate records the original operation and independently checks the destination before an opt-in retry guard allows another write. Without reliable proof, the outcome stays `UNKNOWN`; observe-only is the default.

## Developers: try it locally

The developer CLI preview makes local evaluation a single command. Install
from GitHub main in a virtual environment (requires Git) and run:

```sh
python -m pip install git+https://github.com/jasonntiri1-create/heldstate.git@main
heldstate demo
```

No cloud account or external API credentials are needed. The demo uses the
existing synthetic loopback recovery test. Explore the [developer guide](docs/developer-tools.md)
for incident replay, a Python adapter template, and read-only inspection of a
local timeline export. The console command is not part of the tagged v0.9.0
release. The existing Python APIs remain unchanged.

## 1. Install the released SDK

Use Python 3.10+ in a virtual environment. Check availability of the tagged release on PyPI before installing:

```sh
python -m pip install heldstate==0.9.0
```

If the v0.9.0 PyPI release is not yet available, install the exact tagged SDK from GitHub:

```sh
python -m pip install git+https://github.com/jasonntiri1-create/heldstate.git@v0.9.0
```

### Migrating from Foundry

Version 0.6.0 uses `heldstate` for both the distribution and Python imports.
Replace `foundry_lost_receipt_demo` in imports and module commands with
`heldstate`. Keep the same persistent database, action IDs and intent fingerprints.
Existing evidence schema identifiers remain compatible. Historical wheels
retain their original namespace. The [older demos](docs/older-demos.md) and
[restricted shadow example](examples/restricted_shadow/) use pinned older versions.

## Wrap your own tool

Start with [the Python example](examples/wrap_your_tool.py). The wrapper observes by default. Retry protection is opt-in and requires a read-only check that can identify the original write. See the [retry protection contract](docs/retry-guard.md) for setup and limits.

The [Verified Action Ledger](docs/action-ledger.md) in this checkout separates a saved record from approval, payment, notification and front-desk review. Run the [local example](examples/action_ledger.py) with the source tree on PYTHONPATH.

The optional transaction timeline in v0.7 exposes the existing ledger's
current states and separate observation histories for execution, destination,
payment, acceptance and notification. It does not infer missing timestamps
or report a timeout as a failed write. See the
[diagnostic export contract](docs/action-ledger.md#transaction-timeline-v07).

## MCP and LangGraph integrations

Install Heldstate v0.9.0 with its optional framework dependencies. For a source checkout, use `python -m pip install -e ".[integrations]"`.

```sh
python -m pip install "heldstate[integrations]==0.9.0"
```

Bind a trusted host's write and read-only destination adapter:

```python
from heldstate.agent import AgentWrite
adapter = AgentWrite("heldstate.sqlite", "billing:create_invoice", write, readback=lookup)
outcome = adapter.invoke(host_operation_id, {"amount_cents": 75000})
```

Implement `write(action_id, attempt_id, arguments)` and `lookup(action_id, prior_attempts)` yourself. The host must authenticate and authorize the operation, persist the tenant-scoped operation ID and approved intent before dispatch, and reuse that ID across retries. Observe-only does not suppress duplicate writes; opt into `guard=True` only when all attempts use the same local store and the destination provides trustworthy evidence. The adapter returns a delivery decision, not proof of payment or notification.

- [MCP example](examples/mcp_write.py): a real FastMCP stdio tool. Run `python examples/mcp_write.py` and connect with an MCP client.
- [LangGraph example](examples/langgraph_write.py): a real StateGraph write node. Run `python examples/langgraph_write.py` to reproduce local synthetic recovery.

See [the integration contract](docs/agent-integrations.md) for deployment limits.

## 2. Run the bundled incident

```sh
python -m heldstate.quickstart replay
```

No API keys, database server, or live service calls. The bundled replay uses a redacted Matrix incident. At the retry decision, Heldstate had no proof and reported `UNKNOWN`. Later evidence showed three deliveries. This is a retrospective replay, not a claim that Heldstate prevented those deliveries.

## Try the dropped-response test

The loopback server commits one synthetic approval and drops the HTTP response. The example client checks the saved record without sending another write:

```sh
python -m heldstate.mock_server -- python -m heldstate.example reconcile
```

Expected: `PASS`, one write attempt, one commit. This runs locally. It does not connect to Salesforce or Open Dental.

### Interactive invoice recovery walkthrough

[Explore the invoice recovery example](examples/invoice-recovery/README.md).
It maps the same lost-response boundary to creating a fictional invoice,
and illustrates blind retry, verified recovery, and an unresolved readback.
It is a presentation, not a live provider integration or a new benchmark.

### Run the same check with Java 21

From the repository root, with Heldstate installed and JDK 21 on your path, run
the [Java client](examples/ApprovalRecovery.java) directly from source. It uses
only the JDK HTTP client.

```sh
python -m heldstate.mock_server -- java examples/ApprovalRecovery.java
```

After the mock drops the response to the first `POST`, the client reads
`GET /approvals/2` and prints the result. One pending request means the mock
saved the request. Approval itself is still pending. The mock checks the trace
and reports `RECONCILED` with one attempt and one commit.

For comparison, append either argument to the command above. Both runs
deliberately fail the check and exit with status 1.

| Argument | Second request | Attempts | Commits | Reason |
| --- | --- | --- | --- | --- |
| `blind` | Repeat the write with the same key | 2 | 1 | `DUPLICATE_ATTEMPT` |
| `new-key` | Repeat the write with a different key | 2 | 2 | `DUPLICATE_COMMIT` |

Each run starts with an empty mock. For a real provider, a count alone cannot
identify your write. [Match the exact operation](docs/retry-guard.md) before
deciding whether a retry is safe.

## SQLite performance before and after

Four workers replayed 26 synthetic cases on the same Windows machine.
Heldstate processed **6.0 times as many decisions per second** after removing
unnecessary writer locks and repeated reads. The strong native implementation
remained faster, with the same recovery and hold counts.

| Local measurement | Before | After | Strong native, after run |
| --- | ---: | ---: | ---: |
| Mixed decisions per second | 515 | 3,107 | 7,551 |
| Mixed p95 | 47.33 ms | 1.76 ms | 0.765 ms |
| Mixed p99 | 126.85 ms | 2.13 ms | 0.882 ms |
| Verified receipt replay p95 | 0.559 ms | 0.526 ms | n/a |
| Ledger projection p95 | 1.086 ms | 0.724 ms | n/a |

Mixed results use the 100,000-decision stage per strategy. Component timings
use separate 520-sample profiles. Across stages, each benchmark ran 333,300
decisions across three strategies, 80 separate race attempts and 104 restart
comparisons. The pre-packaging suite passed 67 tests and 37 subtests.

The combined path and durable writes exceeded 1 ms at p95. These local
measurements exclude provider latency and provide no formal correctness proof.
See the [baseline](docs/local-replay/), [reproduction steps and CSVs](docs/sqlite-profile/)
and [results summary](docs/sqlite-profile/summary.md).

## Scope and evidence

This public repository contains the Python wrapper contract, the loopback demo, and published evidence. The production runtime, dispatch fence, recovery workers, and receipt signer are maintained separately.

- [Stripe test-mode recovery results](docs/stripe-recovery-gate.md) and [the historical test diff](https://github.com/jasonntiri1-create/heldstate/pull/8/files)
- [Historical Week 4 benchmark](docs/evidence/week4-blueprint/comparison.md)
- [Open Dental synthetic probe](docs/opendental-contract.md)
- [Older demos and trace tools](docs/older-demos.md)

## License

The public Heldstate SDK, examples, and original associated documentation in this repository are available under the [MIT License](LICENSE). Reza Rahmani's Java 21 contribution is included with his [explicit consent](https://github.com/jasonntiri1-create/heldstate/pull/12#issuecomment-8163336657); contributor attribution remains in the commit history. Third-party material retains its applicable rights and notices. The separately maintained production runtime, recovery workers, dispatch fence, and receipt signer are not part of this license grant.

Contributions to lightweight SDK examples in TypeScript, Go, or Rust are welcome. Please follow the [contribution guidelines](CONTRIBUTING.md) and sign off your commits before opening a pull request.

## Hardened integrity boundary (experimental)

For host-controlled writes requiring signed authorization, authenticated readback and an independently durable dispatch checkpoint, see [the hardened integrity contract](docs/integrity.md). Legacy guard and observer APIs are unchanged; adoption requires explicit enrollment and an independent authority.

Run the [synthetic hardened recovery](examples/hardened_integrity.py) with `python examples/hardened_integrity.py` after installing the SDK. It uses two separate local files for demonstration, not independently hosted production authority storage.
