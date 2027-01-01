// Runnable walkthrough: broadcast, lose confirmation, reconcile by evidence.
// Local mock only -- no network, funds or credentials.
import { MockStablecoinProvider, PayoutRecovery } from "./payout-recovery.ts";

const provider = new MockStablecoinProvider();
const recovery = new PayoutRecovery(provider);
const key = "payout-demo-0001";

const first = recovery.pay(
  {
    recipient: "0x1111111111111111111111111111111111111111",
    amountMinor: "1000000",
    token: "USDC",
    attemptId: "attempt-demo-0001",
  },
  key,
);
console.log("After lost confirmation:", first);

if (first.txHash) {
  const decision = recovery.reconcile(key, provider.readEvidence(first.txHash));
  console.log("After authoritative readback:", decision);
}
console.log("Broadcasts:", provider.broadcastCount, "(exactly one payout)");
