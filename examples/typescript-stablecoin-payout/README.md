# TypeScript stablecoin payout recovery example

A small, dependency-free TypeScript example mapping Heldstate's
[retry-guard contract](../../docs/retry-guard.md) onto a stablecoin payout:
the provider broadcasts the transfer and returns a transaction hash, then
confirmation is lost. The agent must not pay again.

Everything runs against a local mock. No network, real funds, or credentials
are involved, and the mock's addresses and amounts are synthetic.

## Run it

Requires Node.js 24+ (built-in TypeScript type stripping and test runner;
no install step). From the repository root:

```sh
node examples/typescript-stablecoin-payout/demo.ts
node --test examples/typescript-stablecoin-payout/payout-recovery.test.ts
```

## What it shows

| Step | Decision | Meaning |
| --- | --- | --- |
| Broadcast returns a tx hash, confirmation lost | `UNKNOWN` / `RECONCILE`, `retrySafe: false` | The payout may have landed. Hold it; do not redispatch, not even with the original idempotency key. |
| Readback returns one event matching tx hash, recipient, amount, token and attempt ID | `CONFIRMED` / `USE_RECEIPT`, `retrySafe: false` | Authoritative evidence ties this exact attempt to the transfer. Use the receipt; still no second payout. |
| Readback is empty, mismatched, or ambiguous (more than one match) | `UNKNOWN` / `RECONCILE`, `retrySafe: false` | Absence or ambiguity is not proof of failure. Stay held for reconciliation or review. |
| Same idempotency key, different amount or recipient | `IdempotencyConflictError` | The key is bound to the original intent fingerprint. Conflict loudly; never replay or re-execute. |

Points carried over from payment integrations:

- **The idempotency key is bound to intent, not just present.** The example
  fingerprints recipient, amount, token and attempt ID before dispatch.
- **Reconcile by authoritative readback, not balance movement.** Balances
  move for other reasons; only an event matching the exact attempt counts.
- **`retrySafe` is machine-readable in every outcome.** Agents branch on the
  boolean, not on prose.
- **Amounts are decimal strings in minor units**, never floats, so intent
  fingerprints cannot drift on numeric representation.

## Limits

This is an illustration of the decision contract, not a production guard:
records are in memory, there is no persistence, signing, chain client, or
provider integration, and it does not implement the SQLite-backed
`RetryGuard`. A real host persists the tenant-scoped operation key,
fingerprint and attempt ID before dispatch, authenticates provider evidence,
and routes every attempt through the same guard, per
[docs/retry-guard.md](../../docs/retry-guard.md).
