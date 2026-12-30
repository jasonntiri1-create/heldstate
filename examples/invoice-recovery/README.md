# Invoice recovery walkthrough

A visual explanation of what can happen when an agent creates an invoice, the
destination saves it, and the response is lost. This is a fictional example,
not a claim about any invoicing provider or a new test or benchmark.

## Open the walkthrough

Open [index.html](index.html) in a local browser from a repository checkout
(or download the file from GitHub and open it directly). No backend, install,
credentials or live API calls are needed for the walkthrough. The optional
embedded recording is the existing published synthetic replay and needs internet
access.

1. Select **Start walkthrough**. A fictional £750 invoice has been saved, while
   the agent receives no response and remains UNKNOWN.
2. Select **Retry blindly**. If the destination accepts the retry as a separate
   create, a duplicate invoice can result. Native idempotency may prevent this.
3. Select **Verify original**. If authoritative readback ties the original
   operation to the saved invoice, return the original confirmation without
   submitting another create.
4. Select **Readback unavailable**. Keep UNKNOWN and reconcile; do not claim
   the original write failed or succeeded without evidence.

The buttons compare alternate illustrative outcomes, not actual API calls or
measurements. Integrating a real invoice tool requires a stable operation
identity and authoritative destination readback.

## Existing evidence

- [45-second synthetic dropped-response recording](https://heldstate.dev/__l5e/assets-v1/93c7fa2a-246f-4681-9878-d7c0f4a525d1/heldstate-terminal-demo-45s.mp4)
- [Reproducible loopback test](../../README.md#try-the-dropped-response-test)
- [Separate Stripe test-mode recovery results](../../docs/stripe-recovery-gate.md):
  10/10 original refunds recovered, zero recovery POSTs. These are refund
  recovery results, not a live invoice integration.

The production runtime is not included.
