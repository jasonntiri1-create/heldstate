# Synthetic Stripe Checkout to the Verified Action Ledger

This narrow example observes creation of an open, unpaid USD 1.00 Checkout
Session. It never submits a payment, sends a message or shares the Checkout URL.
Use only a dedicated test account with no downstream production automations.
Resolve any Stripe Tax or approval requirements before starting. This version
is for a no-tax synthetic session only.

## Host boundary

Use the same authenticated test account for both calls. The trusted host maps
an opaque tenant UUIDv4 to that account, persists an action UUIDv4 before
dispatch, and supplies an absolute local database path. Do not switch the
account, identifiers or database on retries. Never pass credentials, customer
data, links or raw errors to the bridge. Restrict access to the SQLite file.

In the source checkout set `$env:PYTHONPATH = (Resolve-Path src).Path`.
Launch this child process from the host using the existing identifiers.

```powershell
python examples/stripe_checkout.py $db $tenant $action
```

The bridge has no credentials or network transport. Read one JSON request per
stdout line. The host must enforce livemode=false, add the authorized Stripe
context and route only the operations below. Disable automatic transport
retries. Feed only the listed response fields as one JSON object per stdin
line. Use a finite host deadline. The final line is a redacted card.

1. PostCheckoutSessions goes to the Stripe API write tool once, after the SDK
   commits the dispatch claim. Return only object, livemode and id. Keep the
   test session ID in the protected host mapping. A returned ID is a lookup hint.
2. GetCheckoutSessionsSession goes to the Stripe API read tool. Retrieve by
   that exact ID. Return object, livemode, id, mode, amount_total, currency,
   client_reference_id, metadata (ledger_attempt only), status and payment_status.
   Never substitute the create response for this independent read.

For in-process hosts, SandboxCheckout.create(post) and verify(session_id, get)
take equivalent trusted callbacks accepting livemode and parameters. A verified
create replay returns the SDK VerifiedReceipt. The host authenticates evidence
and handles any private signing separately. Neither callback may be model input.

## Recovery and limits

On a real timeout return `{"timeout":true}`. For other errors stop the bridge.
A crash can leave an in-flight claim. Do not repeat a POST or create another
action. If an authorized independent lookup finds the exact session, use
`python examples/stripe_checkout.py $db $tenant $action --verify-only $sessionId`.
Otherwise hold for reconciliation. Metadata is mutable at Stripe. The durable
local claim and fingerprint bind the original intent, and the trusted host must
exclude edited or ambiguous matches before providing a readback.

A correlated record establishes LANDED. Only an open and unpaid observation
adds an initial PAYMENT_PENDING fact. The example does not track settlement,
expiry or subsequent lifecycle events. Acceptance and notification remain
UNKNOWN. Re-read after interruption between evidence and proof commits. No
Pipedream timeout, production payment or delivery is established by local tests.
