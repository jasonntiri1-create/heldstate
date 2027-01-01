import assert from "node:assert/strict";
import { test } from "node:test";

import {
  IdempotencyConflictError,
  MockStablecoinProvider,
  PayoutRecovery,
} from "./payout-recovery.ts";
import type { PayoutIntent } from "./payout-recovery.ts";

const intent: PayoutIntent = {
  recipient: "0x1111111111111111111111111111111111111111",
  amountMinor: "1000000", // 1.00 USDC in minor units, as a string
  token: "USDC",
  attemptId: "attempt-0001",
};
const KEY = "payout-2027-01-01-0001";

function setup() {
  const provider = new MockStablecoinProvider();
  return { provider, recovery: new PayoutRecovery(provider) };
}

test("unconfirmed broadcast is UNKNOWN and never redispatches, even with the same key", () => {
  const { provider, recovery } = setup();

  const first = recovery.pay(intent, KEY);
  assert.equal(first.status, "UNKNOWN");
  assert.equal(first.nextAction, "RECONCILE");
  assert.equal(first.retrySafe, false);
  assert.ok(first.txHash);
  assert.equal(provider.broadcastCount, 1);

  // The blind-retry temptation: same key, same intent.
  const again = recovery.pay(intent, KEY);
  assert.equal(again.status, "UNKNOWN");
  assert.equal(again.retrySafe, false);
  assert.equal(again.txHash, first.txHash);
  assert.equal(provider.broadcastCount, 1, "no second broadcast");
});

test("authoritative evidence for the exact attempt confirms", () => {
  const { provider, recovery } = setup();
  const first = recovery.pay(intent, KEY);
  assert.ok(first.txHash);

  const decision = recovery.reconcile(
    KEY,
    provider.readEvidence(first.txHash),
  );
  assert.equal(decision.status, "CONFIRMED");
  assert.equal(decision.nextAction, "USE_RECEIPT");
  assert.equal(decision.retrySafe, false);
  assert.equal(decision.txHash, first.txHash);
  assert.equal(provider.broadcastCount, 1);
});

test("ambiguous evidence stays UNKNOWN", () => {
  const { provider, recovery } = setup();
  const first = recovery.pay(intent, KEY);
  assert.ok(first.txHash);
  const [event] = provider.readEvidence(first.txHash);

  // Two events claim to be this attempt: suppress the match, hold.
  const decision = recovery.reconcile(KEY, [event, { ...event }]);
  assert.equal(decision.status, "UNKNOWN");
  assert.equal(decision.nextAction, "RECONCILE");
  assert.equal(decision.retrySafe, false);
});

test("mismatched or missing evidence stays UNKNOWN", () => {
  const { provider, recovery } = setup();
  const first = recovery.pay(intent, KEY);
  assert.ok(first.txHash);
  const [event] = provider.readEvidence(first.txHash);

  const wrongAmount = recovery.reconcile(KEY, [
    { ...event, amountMinor: "2000000" },
  ]);
  assert.equal(wrongAmount.status, "UNKNOWN");
  assert.equal(wrongAmount.retrySafe, false);

  const wrongRecipient = recovery.reconcile(KEY, [
    { ...event, recipient: "0x2222222222222222222222222222222222222222" },
  ]);
  assert.equal(wrongRecipient.status, "UNKNOWN");

  // An empty lookup is not proof the payout failed.
  const missing = recovery.reconcile(KEY, []);
  assert.equal(missing.status, "UNKNOWN");
  assert.equal(missing.retrySafe, false);
  assert.equal(provider.broadcastCount, 1);
});

test("same key with a different intent conflicts and does not broadcast", () => {
  const { provider, recovery } = setup();
  recovery.pay(intent, KEY);

  assert.throws(
    () => recovery.pay({ ...intent, amountMinor: "5000000" }, KEY),
    IdempotencyConflictError,
  );
  assert.throws(
    () =>
      recovery.pay(
        { ...intent, recipient: "0x3333333333333333333333333333333333333333" },
        KEY,
      ),
    IdempotencyConflictError,
  );
  assert.equal(provider.broadcastCount, 1, "conflict never re-executes");
});
