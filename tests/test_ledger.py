from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from foundry_lost_receipt_demo.handoff import BookingOutcome, BookingQueue
from foundry_lost_receipt_demo.ledger import ActionLedger, Signal
from foundry_lost_receipt_demo.retry_guard import ReconciliationRequired, VerifiedReceipt
from foundry_lost_receipt_demo.shadow import Evidence, SQLiteEvidenceStore
from foundry_lost_receipt_demo.tool import WriteTool


def test_lost_response_then_verified_but_pending(tmp_path):
    path = tmp_path / "actions.db"
    tenant, action = uuid4(), uuid4()
    key = ActionLedger.key(tenant, action)
    calls, reads = [], []

    def send():
        calls.append("record_42")
        raise TimeoutError("private@example.org")

    def lookup(prior):
        reads.append(prior)
        return [Evidence("proof", key, prior[0], "destination", "landed",
                         delivery_id=calls[0], observed_as_of=1, reliable=True)]

    with SQLiteEvidenceStore(path) as store:
        ledger = ActionLedger(store)
        tool = WriteTool(store, send, guard=True)
        with pytest.raises(TimeoutError):
            tool.invoke(key, "first", intent_fingerprint="a" * 64)
        with pytest.raises(ReconciliationRequired):
            tool.invoke(key, "retry", intent_fingerprint="a" * 64)
        card = ledger.read(tenant, action)
        assert card.attempts == ("TIMEOUT",)
        assert card.destination == card.acceptance == card.payment == "UNKNOWN"
        assert card.record_id is None and card.handoff == "UNKNOWN"
        queue = BookingQueue(path)
        for _ in range(2):
            queue.record(tenant_id=tenant, booking_id=action, outcome=BookingOutcome.UNCONFIRMED)
        assert len(queue.pending(tenant)) == 1
        assert ledger.read(tenant, action).handoff == "PENDING"

    with SQLiteEvidenceStore(path) as store:
        ledger = ActionLedger(store)
        tool = WriteTool(store, send, guard=True, readback=lookup)
        receipt = tool.invoke(key, "replay", intent_fingerprint="a" * 64)
        assert isinstance(receipt, VerifiedReceipt)
        for signal in (Signal.APPROVAL_PENDING, Signal.PAYMENT_PENDING):
            ledger.append(tenant, action, proof_id=uuid4(), signal=signal, revision=1)
        assert queue.ack(tenant, action)
        card = ledger.read(tenant, action)
        assert card.destination == "LANDED"
        assert card.record_id == receipt.delivery_id == "record_42"
        assert card.acceptance == card.payment == "PENDING"
        assert card.handoff == "ACKNOWLEDGED" and card.notification == "UNKNOWN"
        assert "private" not in repr(card) and "record_42" not in repr(card)
        assert reads == [("first",)] and calls == ["record_42"]

    with SQLiteEvidenceStore(path) as store:
        ledger = ActionLedger(store)
        assert ledger.read(tenant, action) == card
        other = ledger.read(uuid4(), action)
        assert other.history == other.attempts == ()
        assert other.handoff == other.destination == other.payment == "UNKNOWN"


def test_shadow_and_conflicting_destinations(tmp_path):
    with SQLiteEvidenceStore(tmp_path / "local") as store:
        ledger = ActionLedger(store)
        tenant, action = uuid4(), uuid4()
        key = ledger.key(tenant, action)
        calls = []
        tool = WriteTool(store, lambda: calls.append(1), readback=lambda _: pytest.fail())
        tool.invoke(key, "attempt")
        card = ledger.read(tenant, action)
        assert card.attempts == ("RETURNED",) and card.destination == "UNKNOWN"
        for delivery in ("private@example.org", "record_2"):
            store.add_evidence(Evidence(str(uuid4()), key, "attempt", "destination", "landed",
                                        delivery_id=delivery, reliable=True, observed_as_of=1))
            card = ledger.read(tenant, action)
            assert card.destination == "UNKNOWN" and card.record_id is None
        assert calls == [1]


def test_proof_replay_order_and_isolation(tmp_path):
    path = tmp_path / "actions.db"
    tenant, action, proof = uuid4(), uuid4(), uuid4()

    def append(_):
        with SQLiteEvidenceStore(path) as store:
            return ActionLedger(store).append(tenant, action, proof_id=proof,
                                              signal=Signal.PAID, revision=2)

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(append, range(4))) == 1
    with SQLiteEvidenceStore(path) as store:
        ledger = ActionLedger(store)
        with pytest.raises(ValueError):
            ledger.append(tenant, action, proof_id=proof, signal=Signal.ACCEPTED, revision=2)
        with pytest.raises(ValueError):
            ledger.append(tenant, action, proof_id=uuid4(), signal="paid", revision=2)
        ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.PAYMENT_PENDING, revision=1)
        card = ledger.read(tenant, action)
        assert card.payment == "PAID" and len(card.history) == 2
        assert card.destination == card.acceptance == card.notification == "UNKNOWN"
        ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.PAYMENT_FAILED, revision=2)
        assert ledger.read(tenant, action).payment == "UNKNOWN"
        ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.ACCEPTED, revision=3)
        assert ledger.read(tenant, action).notification == "UNKNOWN"
        ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.NOTIFIED, revision=1)
        assert ledger.read(tenant, action).notification == "NOTIFIED"


def test_interrupted_attempt_survives_restart(tmp_path):
    path = tmp_path / "actions.db"
    tenant, action = uuid4(), uuid4()
    with SQLiteEvidenceStore(path) as store:
        store.record_invocation_start(ActionLedger.key(tenant, action), "attempt")
    with SQLiteEvidenceStore(path) as store:
        card = ActionLedger(store).read(tenant, action)
        assert card.attempts == ("IN_FLIGHT",)
        assert card.destination == card.notification == "UNKNOWN"


def test_host_transaction_is_never_rolled_back_by_ledger(tmp_path):
    with SQLiteEvidenceStore(tmp_path / "local") as store:
        ledger = ActionLedger(store)
        tenant, action = uuid4(), uuid4()
        store.db.execute("BEGIN")
        with pytest.raises(RuntimeError):
            ledger.read(tenant, action)
        with pytest.raises(RuntimeError):
            ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.ACCEPTED, revision=1)
        assert store.db.in_transaction
        store.db.rollback()


def test_provider_rejection_requires_reliable_complete_proof(tmp_path):
    with SQLiteEvidenceStore(tmp_path / "local") as store:
        ledger = ActionLedger(store)
        tenant, action = uuid4(), uuid4()
        key = ledger.key(tenant, action)
        store.record_invocation_start(key, "one")
        for reliable, expected in [(False, "UNKNOWN"), (True, "NOT_LANDED")]:
            store.add_evidence(Evidence(str(uuid4()), key, "one", "provider", "not_landed",
                                        observed_as_of=1, reliable=reliable, conclusive=True))
            assert ledger.read(tenant, action).destination == expected
        store.record_invocation_start(key, "two")
        assert ledger.read(tenant, action).destination == "UNKNOWN"
