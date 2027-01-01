// TypeScript stablecoin payout recovery example for Heldstate.
//
// A local mock only: no network, no real funds, no credentials. It maps the
// retry-guard contract (docs/retry-guard.md) onto a stablecoin payout whose
// broadcast returns a transaction hash but whose confirmation is then lost.
//
// The rule this example exists to show: an unconfirmed broadcast is
// UNKNOWN, not a failure. UNKNOWN never authorizes a redispatch -- not even
// with the original idempotency key. Only authoritative evidence tied to
// the exact attempt can move the outcome to CONFIRMED, and ambiguous or
// mismatched evidence leaves it UNKNOWN.

import { createHash } from "node:crypto";

export interface PayoutIntent {
  /** Destination address (synthetic in this example). */
  recipient: string;
  /** Amount in the token's minor units, as a decimal string. Never a float. */
  amountMinor: string;
  /** Token symbol, e.g. "USDC". */
  token: string;
  /** Distinct ID for this dispatch attempt, persisted before broadcast. */
  attemptId: string;
}

export interface TransferEvidence {
  txHash: string;
  recipient: string;
  amountMinor: string;
  token: string;
  attemptId: string;
}

export type PayoutDecision =
  | {
      status: "CONFIRMED";
      nextAction: "USE_RECEIPT";
      retrySafe: false;
      txHash: string;
    }
  | {
      status: "UNKNOWN";
      nextAction: "RECONCILE";
      retrySafe: false;
      txHash: string | null;
      reason: string;
    };

/** Same idempotency key reused with a different payout intent. */
export class IdempotencyConflictError extends Error {
  readonly code = "IDEMPOTENCY_CONFLICT";
  constructor(key: string) {
    super(
      `Idempotency key "${key}" was already used with a different payout ` +
        `intent. Refusing to replay or re-execute; reconcile first.`,
    );
    this.name = "IdempotencyConflictError";
  }
}

/** The provider broadcast the transaction, then confirmation was lost. */
export class ConfirmationLostError extends Error {
  readonly txHash: string;
  constructor(txHash: string) {
    super(`Confirmation lost after broadcast of ${txHash}`);
    this.name = "ConfirmationLostError";
    this.txHash = txHash;
  }
}

/**
 * Local mock stablecoin payout provider. `broadcastAndConfirm` records the
 * transfer and returns its hash, then simulates the confirmation channel
 * dropping -- the exact shape that tempts an agent into a double-pay.
 */
export class MockStablecoinProvider {
  broadcastCount = 0;
  readonly #events = new Map<string, TransferEvidence>();

  broadcastAndConfirm(intent: PayoutIntent): never {
    this.broadcastCount += 1;
    const txHash =
      "0x" +
      createHash("sha256")
        .update(`${intent.attemptId}:${this.broadcastCount}`)
        .digest("hex");
    this.#events.set(txHash, { txHash, ...intent });
    throw new ConfirmationLostError(txHash);
  }

  /** Authoritative readback: the recorded transfer event, if any. */
  readEvidence(txHash: string): TransferEvidence[] {
    const event = this.#events.get(txHash);
    return event ? [event] : [];
  }
}

interface RecordedPayout {
  fingerprint: string;
  txHash: string | null;
  intent: PayoutIntent;
  confirmed: boolean;
}

function fingerprint(intent: PayoutIntent): string {
  // Canonical intent binding: key order is fixed here, amount stays a
  // decimal string so 1 and 1.0 can never fingerprint as the same payment.
  return createHash("sha256")
    .update(
      JSON.stringify([
        intent.recipient,
        intent.amountMinor,
        intent.token,
        intent.attemptId,
      ]),
    )
    .digest("hex");
}

/**
 * Minimal in-memory illustration of the guard decision, not a production
 * store. A real host persists the key, fingerprint and attempt ID before
 * dispatch and routes every attempt through the same guard.
 */
export class PayoutRecovery {
  readonly #provider: MockStablecoinProvider;
  readonly #records = new Map<string, RecordedPayout>();

  constructor(provider: MockStablecoinProvider) {
    this.#provider = provider;
  }

  pay(intent: PayoutIntent, idempotencyKey: string): PayoutDecision {
    const print = fingerprint(intent);
    const existing = this.#records.get(idempotencyKey);
    if (existing) {
      if (existing.fingerprint !== print) {
        throw new IdempotencyConflictError(idempotencyKey);
      }
      // Same key, same intent, outcome still unresolved: do not redispatch.
      // UNKNOWN does not authorize another write, even with the original key.
      return existing.confirmed && existing.txHash
        ? {
            status: "CONFIRMED",
            nextAction: "USE_RECEIPT",
            retrySafe: false,
            txHash: existing.txHash,
          }
        : {
            status: "UNKNOWN",
            nextAction: "RECONCILE",
            retrySafe: false,
            txHash: existing.txHash,
            reason:
              "A previous broadcast with this key is unconfirmed. " +
              "Reconcile by transaction evidence; do not pay again.",
          };
    }

    // Record the claim before dispatch.
    const record: RecordedPayout = {
      fingerprint: print,
      txHash: null,
      intent,
      confirmed: false,
    };
    this.#records.set(idempotencyKey, record);

    try {
      this.#provider.broadcastAndConfirm(intent);
      // Unreachable with the mock; a provider that confirms synchronously
      // would return its receipt here.
      return {
        status: "UNKNOWN",
        nextAction: "RECONCILE",
        retrySafe: false,
        txHash: null,
        reason: "Provider returned without a verifiable receipt.",
      };
    } catch (error) {
      if (error instanceof ConfirmationLostError) {
        record.txHash = error.txHash;
        return {
          status: "UNKNOWN",
          nextAction: "RECONCILE",
          retrySafe: false,
          txHash: error.txHash,
          reason:
            "Broadcast returned a transaction hash but confirmation was " +
            "lost. The payout may have landed; reconcile, never retry blind.",
        };
      }
      throw error;
    }
  }

  /**
   * Resolve an UNKNOWN payout from authoritative evidence. Only a unique
   * event matching tx hash, recipient, amount, token and attempt ID
   * confirms. Zero matches, multiple matches, or any field mismatch stay
   * UNKNOWN -- a matching amount or a balance movement proves nothing.
   */
  reconcile(
    idempotencyKey: string,
    evidence: TransferEvidence[],
  ): PayoutDecision {
    const record = this.#records.get(idempotencyKey);
    if (!record) {
      return {
        status: "UNKNOWN",
        nextAction: "RECONCILE",
        retrySafe: false,
        txHash: null,
        reason: "No recorded payout for this idempotency key.",
      };
    }
    if (record.confirmed && record.txHash) {
      return {
        status: "CONFIRMED",
        nextAction: "USE_RECEIPT",
        retrySafe: false,
        txHash: record.txHash,
      };
    }

    const matches = evidence.filter(
      (event) =>
        event.txHash === record.txHash &&
        event.recipient === record.intent.recipient &&
        event.amountMinor === record.intent.amountMinor &&
        event.token === record.intent.token &&
        event.attemptId === record.intent.attemptId,
    );

    if (matches.length === 1 && record.txHash) {
      record.confirmed = true;
      return {
        status: "CONFIRMED",
        nextAction: "USE_RECEIPT",
        retrySafe: false,
        txHash: record.txHash,
      };
    }

    return {
      status: "UNKNOWN",
      nextAction: "RECONCILE",
      retrySafe: false,
      txHash: record.txHash,
      reason:
        matches.length > 1
          ? "Ambiguous evidence: more than one event matches this attempt. " +
            "Staying UNKNOWN for review."
          : "No authoritative event matches this exact attempt yet. " +
            "Staying UNKNOWN; absence of evidence is not proof of failure.",
    };
  }
}
