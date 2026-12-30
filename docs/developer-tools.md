# Heldstate for developers

**Find out what happened when an agent's write times out.** Try recovery locally, wrap an existing Python tool, and inspect independently supplied evidence — without a sales call, account, API key, telemetry or access to your production data.

The console command below is available from the development checkout (not in the tagged 0.9.0 package). Use an isolated virtual environment.

```sh
python -m pip install git+https://github.com/jasonntiri1-create/heldstate.git@main
heldstate --help
heldstate demo
```

The demo reuses the existing synthetic loopback approval test: the mock saves a pending approval, drops the response, and the client reads it back without re-dispatching. Expected: `PASS`, one write attempt and one commit. Approval itself is still pending. This is not a live integration or new benchmark. The mock listens only on loopback.

## Learn from an incident

```sh
heldstate replay
heldstate replay --json
```

The bundled, redacted Matrix incident remained UNKNOWN at the original retry decision. Later retrospective evidence showed three deliveries. It illustrates the need to hold uncertainty; it is not proof of live prevention.

## Bring your own write

```sh
heldstate template --output my_write_tool.py
```

The command creates a new file, refusing to overwrite an existing one. It never runs the generated Python. Replace the example imports with your own trusted write and readback functions, review the identifiers, and try it in staging first.

- [Python wrapper and retry contract](retry-guard.md)
- [MCP and LangGraph integration](agent-integrations.md)
- [Local action ledger and timeline](action-ledger.md)

Observe-only is the default; it does **not** prevent duplicates. Enable the guard only after your host persists a stable operation identity and intent, every attempt passes through the guard, and trustworthy destination readback has been implemented. Unknown outcomes should stay pending, not be treated as failed or successful.

## Inspect an existing timeline

From an authorized host, export the ledger's existing redacted view:

```python
import json
from pathlib import Path

# ledger, tenant_id and action_id come from your host.
report = ledger.timeline(tenant_id, action_id).to_dict()
with Path("timeline.json").open("x", encoding="utf-8") as output:
    json.dump(report, output, indent=2)
```

```sh
heldstate inspect timeline.json
```

The CLI displays only the reported state per stage and observation counts. It opens no database, runs no adapters, sends no data, does not validate underlying proof, and cannot authorize a retry. The file may still contain sensitive timestamps and workflow state; keep it local and access-controlled.

## From local development to production

The open-source SDK is useful for local testing, observe-only instrumentation and a host-controlled opt-in retry guard. It is not a distributed production authority or proof that a customer's deployment is safe. A live workflow requires independent durable authority, enrollment, trusted destination correlation, agreed acceptance checks and operational ownership.

For a supported go-live on a high-stakes payment, booking or other workflow, see [Heldstate](https://heldstate.dev). The separately maintained production engine is not distributed in the public SDK.
