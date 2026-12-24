"""One synthetic Stripe sandbox checkout. The trusted host owns transport."""
from hashlib import sha256
import json
import re
from time import time
from typing import Callable
from uuid import UUID, uuid4

from .ledger import ActionCard, ActionLedger, Signal
from .shadow import Evidence, SQLiteEvidenceStore
from .tool import WriteTool


class SandboxCheckout:
    """Bind the tenant to one test account in the host before using this adapter."""

    def __init__(self, store: SQLiteEvidenceStore, tenant: UUID, action: UUID):
        self.ledger = ActionLedger(store)
        self.tenant = tenant
        self.action = action
        self.key = self.ledger.key(tenant, action)
        params = {
            "mode": "payment",
            "client_reference_id": self.key,
            "success_url": "https://example.invalid/success",
            "line_items": [{"quantity": 1, "price_data": {
                "currency": "usd", "unit_amount": 100,
                "product_data": {"name": "Synthetic ledger check"},
            }}],
        }
        self._payload = json.dumps(params)
        self.fingerprint = sha256(json.dumps(
            ["stripe.test.checkout.v1", params], sort_keys=True
        ).encode()).hexdigest()

    def create(self, post: Callable):
        """The write response supplies a lookup hint only. Never log it."""
        attempt = str(uuid4())

        def write():
            response = post(livemode=False, parameters={
                **json.loads(self._payload), "metadata": {"ledger_attempt": attempt},
            })
            return _test_id(response)

        return WriteTool(self.ledger.store, write, guard=True).invoke(
            self.key, attempt, intent_fingerprint=self.fingerprint,
        )

    def verify(self, session_id: str, get: Callable) -> ActionCard:
        """Retrieve by ID only. Even on a fresh store this method cannot dispatch."""
        if not isinstance(session_id, str) or not re.fullmatch(r"cs_test_[a-zA-Z0-9]{1,120}", session_id):
            raise ValueError("expected a test session ID")
        db = self.ledger.store.db
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='guarded_intents'").fetchone():
            raise ValueError("no matching guarded checkout")
        binding = db.execute("SELECT fingerprint FROM guarded_intents WHERE action_id = ?",
                             (self.key,)).fetchone()
        if binding != (self.fingerprint,):
            raise ValueError("no matching guarded checkout")
        row = get(livemode=False, parameters={"id": session_id})
        if (_test_id(row) != session_id or row.get("mode") != "payment"
                or row.get("client_reference_id") != self.key
                or row.get("currency") != "usd" or row.get("amount_total") != 100):
            raise ValueError("checkout does not match the guarded intent")
        attempt = row.get("metadata", {}).get("ledger_attempt")
        if not isinstance(attempt, str) or not db.execute(
            "SELECT 1 FROM invocations WHERE action_id = ? AND attempt_id = ?",
            (self.key, attempt),
        ).fetchone():
            raise ValueError("checkout does not match an attempt")

        # Stable evidence identity and first observation time across read retries.
        ref = sha256(f"{self.key}/{attempt}/{session_id}".encode()).hexdigest()
        existing = db.execute("SELECT observed_as_of FROM evidence WHERE evidence_id = ?",
                              (ref,)).fetchone()
        self.ledger.store.add_evidence(Evidence(
            ref, self.key, attempt, "destination", "landed", delivery_id=session_id,
            reliable=True, observed_as_of=existing[0] if existing else time(),
        ))
        card = self.ledger.read(self.tenant, self.action)
        if (card.record_id == session_id and row.get("status") == "open"
                and row.get("payment_status") == "unpaid"):
            # This narrow workflow only observes the initial pending state.
            self.ledger.append(self.tenant, self.action, proof_id=UUID(attempt),
                               signal=Signal.PAYMENT_PENDING, revision=1)
        return self.ledger.read(self.tenant, self.action)


def _test_id(row: dict) -> str:
    if (not isinstance(row, dict) or row.get("livemode") is not False
            or row.get("object") != "checkout.session" or not isinstance(row.get("id"), str)
            or not re.fullmatch(r"cs_test_[a-zA-Z0-9]{1,120}", row["id"])):
        raise ValueError("invalid sandbox response")
    return row["id"]
