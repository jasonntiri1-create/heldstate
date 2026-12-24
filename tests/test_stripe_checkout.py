from uuid import uuid4

import pytest

from foundry_lost_receipt_demo.retry_guard import ReconciliationRequired, VerifiedReceipt
from foundry_lost_receipt_demo.shadow import SQLiteEvidenceStore
from foundry_lost_receipt_demo.stripe_checkout import SandboxCheckout


def fixture():
    return {"object": "checkout.session", "livemode": False, "id": "cs_test_123",
            "amount_total": 100, "currency": "usd", "mode": "payment",
            "status": "open", "payment_status": "unpaid", "url": "private-value"}


def test_timeout_recovery_and_replay(tmp_path):
    path = tmp_path / "ledger.db"
    tenant, action = uuid4(), uuid4()
    rows = []

    def post(*, livemode, parameters):
        assert livemode is False
        assert parameters["line_items"][0]["price_data"]["unit_amount"] == 100
        rows.append({**fixture(), **parameters})
        raise TimeoutError("private-value")

    def get(*, livemode, parameters):
        assert livemode is False and parameters == {"id": rows[0]["id"]}
        return rows[0]

    with SQLiteEvidenceStore(path) as store:
        flow = SandboxCheckout(store, tenant, action)
        with pytest.raises(ValueError):
            flow.verify("cs_test_123", get)
        with pytest.raises(TimeoutError):
            flow.create(post)
        assert flow.ledger.read(tenant, action).destination == "UNKNOWN"
        with pytest.raises(ReconciliationRequired):
            flow.create(post)
    with SQLiteEvidenceStore(path) as store:
        flow = SandboxCheckout(store, tenant, action)
        card = flow.verify("cs_test_123", get)
        assert card.attempts == ("TIMEOUT",) and card.destination == "LANDED"
        assert card.payment == "PENDING" and card.record_id == "cs_test_123"
        assert card.notification == card.acceptance == card.handoff == "UNKNOWN"
        assert flow.verify("cs_test_123", get) == card
        assert len(store.evidence_for(flow.key)) == len(card.history) == 1
        receipt = flow.create(post)
        assert isinstance(receipt, VerifiedReceipt) and receipt.delivery_id == card.record_id
        assert len(rows) == 1
    assert b"private-value" not in path.read_bytes()


@pytest.mark.parametrize("change", [
    {"livemode": True}, {"id": "cs_test_456"}, {"object": "payment_intent"},
    {"amount_total": 99}, {"currency": "gbp"}, {"mode": "setup"},
    {"client_reference_id": str(uuid4())}, {"metadata": {}},
])
def test_mismatch_cannot_confirm(change):
    with SQLiteEvidenceStore() as store:
        flow = SandboxCheckout(store, uuid4(), uuid4())
        row = fixture()

        def post(**kwargs):
            row.update(kwargs["parameters"])
            return row

        hint = flow.create(post)
        assert flow.ledger.read(flow.tenant, flow.action).destination == "UNKNOWN"
        with pytest.raises(ValueError):
            flow.verify(hint, lambda **_: {**row, **change})
        assert not store.evidence_for(flow.key)
        card = flow.verify(hint, lambda **_: {**row, "payment_status": "paid"})
        assert card.destination == "LANDED"
        assert card.payment == card.notification == "UNKNOWN"


def test_tool_bridge(tmp_path, monkeypatch, capsys):
    import json
    from pathlib import Path
    import runpy
    import sys

    script = Path(__file__).resolve().parents[1] / "examples" / "stripe_checkout.py"
    argv = [str(script), str(tmp_path / "store.db"), str(uuid4()), str(uuid4())]
    row = fixture()
    operations = []

    def reply():
        request = json.loads(capsys.readouterr().out)
        assert request["livemode"] is False
        operations.append(request["stripe_api_operation_id"])
        if operations[-1] == "PostCheckoutSessions":
            row.update(request["parameters"])
        else:
            assert request["parameters"] == {"id": row["id"]}
        return json.dumps(row)

    monkeypatch.setattr("builtins.input", reply)
    for args in (argv, argv + ["--verify-only", row["id"]]):
        monkeypatch.setattr(sys, "argv", args)
        runpy.run_path(str(script), run_name="__main__")
        card = json.loads(capsys.readouterr().out)
        assert card["matched"] and card["payment"] == "PENDING"
        assert card["notification"] == "UNKNOWN"
    assert operations == ["PostCheckoutSessions", "GetCheckoutSessionsSession",
                          "GetCheckoutSessionsSession"]
