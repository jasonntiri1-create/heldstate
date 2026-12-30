# Agent framework adapters (source preview)

The synchronous `AgentWrite` adapter is a thin binding over the existing `WriteTool`.
It works with FastMCP tool functions and LangGraph StateGraph nodes without making
either framework a mandatory SDK dependency. Install from a checkout with
`python -m pip install -e ".[integrations]"`. The already-published 0.8.0 wheel
does not contain this adapter.

## Host responsibilities

1. Authenticate and authorize the action and destination; persist a tenant-scoped
   business operation ID and canonical approved payload before the first write.
   Do not use an MCP request ID, LLM-generated ID or graph execution ID as the
   business operation identity. Never let the model change the approved intent.
2. Bind a destination/tool identity unique to the destination scope. Supply a
   synchronous callable `write(action_id, attempt_id, arguments)`. It must make
   only one attempt, with transport retries disabled. The adapter creates a fresh
   attempt ID for every wrapper invocation and derives a fingerprint from the
   bound destination and canonical JSON payload.
3. Supply `readback(action_id, prior_attempt_ids)` for authoritative evidence.
   It must authenticate the provider, identify the exact original operation and
   attempt, suppress ambiguous matches, and own a finite timeout. Empty searches
   are not proof of failure. See [the retry guard](retry-guard.md).
4. Use a persistent private local SQLite file shared by all workers for the same
   write boundary, and route every retry/fallback through it. This adapter does
   not provide a distributed fence or trusted enrollment; for independently
   durable authority and signed authorization see [integrity](integrity.md).

The public adapter defaults to observe-only. It records attempts and exposes
advisory `observed_state` where available but always reports the retry decision
as `UNKNOWN`. It dispatches again on a repeated invocation in observe-only
mode; that mode is not duplicate prevention. Unlike the transparent existing
`WriteTool.invoke`, this adapter intentionally gives the framework a delivery
envelope, not an ordinary provider return value. Other existing Python tools can
continue using `WriteTool` unchanged.

With explicit `guard=True` and a readback adapter, the return envelope is one
of the following:

| status | next_action | Meaning |
| --- | --- | --- |
| CONFIRMED | USE_RECEIPT | A unique independently verified record; only then use the receipt. |
| UNKNOWN | RECONCILE | Hold and verify, never say the write failed or succeeded. |
| SAFE_TO_RETRY | RETRY_THROUGH_GUARD | Prior attempts conclusively excluded; retry only through the same adapter and same action ID. |

A receipt is delivery evidence, not proof of payment settlement, approval, or
customer notification. A safe-to-retry decision is a snapshot, not authority
to call the provider directly. A successful provider return alone is not
independent proof. Timeout and connection exceptions are treated as ambiguous;
other exceptions propagate, and hosts must not use indiscriminate automatic
retry policies on write nodes.

## MCP and LangGraph

[FastMCP stdio tool](../examples/mcp_write.py) registers a single invoice write
with a fixed host-owned action ID and approved amount. The model cannot mint
a new ID or choose enforcement mode. Run it with a local MCP client.
A real service must resolve authorization and approved operation ID from
authenticated server-side context, rather than reusing the demo's single key.

[LangGraph StateGraph node](../examples/langgraph_write.py) takes an already
authorized operation ID and amount from trusted workflow state. A real host must
persist and protect these fields across checkpoints and restarts. The graph
ends after the decision rather than automatically retrying. Pass the same
operation ID on re-entry.

Both examples use a synthetic in-memory destination that writes and deliberately
drops the reply; they do not access a payment provider, MCP deployment or LLM.
The temporary evidence store in these examples is for demonstration only.
