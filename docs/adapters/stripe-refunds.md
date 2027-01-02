# Stripe refund adapter (branch preview, test mode only)

This is a customer-hosted evaluation adapter for a single direct Stripe
account and a captured, succeeded test PaymentIntent. It requires no
Stripe SDK dependency, does not support Connect or live-money requests, and
is not part of the published v0.9.0 release.

## Offline five-minute setup

From this branch's checkout (Python 3.10+; optional integration dependencies
can impose a newer minimum):

```sh
python -m pip install -e ".[integrations]"
python -m examples.stripe_refund_langgraph
python -m examples.stripe_refund_mcp
```

The latter starts a stdio MCP server. Use an MCP client to invoke
`refund_approved_payment` and `reconcile_approved_refund` with empty
arguments. Both examples use an in-memory synthetic Stripe-shaped provider,
explicit guard mode, a temporary local DB, and a fixed host-approved refund.
The provider commits once then deliberately loses the POST response. The
LangGraph example invokes the same operation twice and prints its dispatch
count. No credentials or network are needed. Restarting the fixture resets
its synthetic provider and DB.

## Evaluate against your authorized Stripe test account

Use credentials only in your own environment. Configure these variables:

- `HELDSTATE_STRIPE_SECRET_KEY`: `sk_test_...` or `rk_test_...` only; grant
  account, PaymentIntent, and refund read plus refund creation access if using
  a restricted key. Never pass keys to model/tool arguments.
- `HELDSTATE_STRIPE_ACCOUNT`: expected direct account ID (`acct_...`).
- `HELDSTATE_STRIPE_EVIDENCE_DB`: retained local file, in a protected existing
  directory. All guarded calls for a scope must share it. Do not reset it to
  retry; do not run independent writers.
- Host-approve a captured, succeeded test PaymentIntent, exact partial/full
  amount in minor units, currency, and a persistent unique operation UUID.

The proposed two-line interface after configuration:

```python
from heldstate.adapters.stripe import StripeRefundAdapter
refund = StripeRefundAdapter.from_config().refund
```

Call the bound function with the host-owned UUID, `payment_intent`,
`amount` (integer minor units), and `currency` (lowercase). The default
is observe-only: it will not block repeated write calls or authorize retries.
The native Stripe key is always derived from account + logical operation,
never generated from a new tool-call ID. A repeat observation can submit a
different attempt marker under the same key; Stripe can reject a parameter
conflict, which is treated as ambiguous, not a reason to rotate the key.
Observe-only does not guarantee duplicate prevention, particularly after
provider key expiry. A positive readback may show advisory `observed_state`,
but the decision remains UNKNOWN.

For explicit single-host guarded evaluation, instantiate with
`from_config(guard=True)`. The host, not the model, persists authorization
and exact business operation ID before dispatch. The guarded readback checks
the account, test PaymentIntent, and the unique matching refund across
bounded pagination, then independently retrieves that refund by exact ID.
It checks the operation, intent and actual attempt markers, amount, currency,
payment intent and succeeded status. A non-success state, missing rows,
conflict, invalid/partial list, unavailable endpoint or unknown response
remains UNKNOWN; no absence is interpreted as permission to retry. Provider
native idempotency is retained. No retry or redirect is performed within the
transport. The adapter cannot recover lost local evidence or guarantee
against out-of-band writers or edited markers.

To inspect without dispatch, use the adapter's `reconcile` method with the
original persisted UUID and identical approved parameters. A fully guarded
CONFIRMED decision verifies one succeeded refund object, not settlement,
customer receipt or universal exactly-once delivery. The public receipt is
local evidence, not a privately signed enterprise audit receipt.

Run a real stdio MCP example only against a test account and a test payment
that you are authorized to refund:

```sh
python -m examples.stripe_refund_mcp --stripe-test --operation-id <persisted-uuid> --payment-intent <test-pi> --amount 500 --currency usd
```

This is a narrow evaluation contract, not an authorization system, PCI
certification, hosted service, or production integration. It assumes
trusted account access and metadata ownership, fully retained local evidence,
and Stripe's documented API semantics. The bounded list scan is not an atomic
provider snapshot; out-of-band writers or concurrent metadata changes are
outside its trust boundary. Deployment needs validated API version,
permission model, retention, operational recovery and acceptance checks.

References: [refund create](https://docs.stripe.com/api/refunds/create),
[refund list](https://docs.stripe.com/api/refunds/list),
[refund object](https://docs.stripe.com/api/refunds/object),
[native idempotency](https://docs.stripe.com/api/idempotent_requests).
