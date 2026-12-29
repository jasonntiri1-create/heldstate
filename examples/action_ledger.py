"""Local lost-response example with independent pending business facts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

from heldstate.ledger import ActionLedger, Signal
from heldstate.shadow import Evidence, SQLiteEvidenceStore
from heldstate.tool import WriteTool


def main():
    tenant, action = uuid4(), uuid4()
    key = ActionLedger.key(tenant, action)
    destination = {}

    def write():
        destination[key] = "synthetic_42"
        raise TimeoutError()

    def lookup(attempts):
        return [Evidence(str(uuid4()), key, attempts[0], "destination", "landed",
                         delivery_id=destination[key], reliable=True, observed_as_of=time())]

    with TemporaryDirectory() as folder, SQLiteEvidenceStore(Path(folder) / "demo.db") as store:
        ledger = ActionLedger(store)
        tool = WriteTool(store, write, guard=True, readback=lookup)
        try:
            tool.invoke(key, "first", intent_fingerprint="a" * 64)
        except TimeoutError:
            print("After timeout:", ledger.read(tenant, action).destination)
        decision = tool.decide(key, intent_fingerprint="a" * 64)
        print("Delivery:", decision.status, decision.next_action)
        # Synthetic independent approval and billing observations.
        for signal in (Signal.APPROVAL_PENDING, Signal.PAYMENT_PENDING):
            ledger.append(tenant, action, proof_id=uuid4(), signal=signal, revision=1)
        card = ledger.read(tenant, action)
        print("Execution:", card.attempts, "Destination:", card.destination, card.record_id)
        print("Approval:", card.acceptance, "Payment:", card.payment,
              "Notification:", card.notification, "Handoff:", card.handoff)
        print("Transaction timeline (local synthetic evidence):")
        print(json.dumps(ledger.timeline(tenant, action).to_dict(), indent=2))


if __name__ == "__main__":
    main()
