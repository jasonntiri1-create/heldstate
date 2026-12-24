"""JSON-lines bridge for a trusted Stripe sandbox tool host. See docs/stripe-checkout.md."""
import argparse
import json
from pathlib import Path
from uuid import UUID

from foundry_lost_receipt_demo.retry_guard import VerifiedReceipt
from foundry_lost_receipt_demo.shadow import SQLiteEvidenceStore
from foundry_lost_receipt_demo.stripe_checkout import SandboxCheckout


def exchange(operation, *, livemode, parameters):
    if livemode is not False:
        raise ValueError("sandbox only")
    print(json.dumps({"stripe_api_operation_id": operation, "livemode": False,
                      "parameters": parameters}), flush=True)
    reply = json.loads(input())
    if reply == {"timeout": True}:
        raise TimeoutError()
    return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("tenant", type=UUID)
    parser.add_argument("action", type=UUID)
    parser.add_argument("--verify-only", metavar="TEST_SESSION_ID")
    args = parser.parse_args()
    if not args.database.is_absolute() or (args.verify_only and not args.database.is_file()):
        parser.error("use an absolute persistent path, existing for verification")
    with SQLiteEvidenceStore(args.database) as store:
        flow = SandboxCheckout(store, args.tenant, args.action)
        hint = args.verify_only
        if not hint:
            hint = flow.create(lambda **kw: exchange("PostCheckoutSessions", **kw))
            if isinstance(hint, VerifiedReceipt):
                hint = hint.delivery_id
        card = flow.verify(hint, lambda **kw: exchange("GetCheckoutSessionsSession", **kw))
        print(json.dumps({"attempts": card.attempts, "destination": card.destination,
                          "matched": card.record_id == hint, "acceptance": card.acceptance,
                          "payment": card.payment, "notification": card.notification,
                          "handoff": card.handoff}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Unverified run. Reconcile by readback only.") from None
