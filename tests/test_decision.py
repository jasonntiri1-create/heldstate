from dataclasses import asdict, replace
import json

import pytest

from heldstate.retry_guard import ReconciliationRequired
from heldstate.shadow import Evidence, SQLiteEvidenceStore
from heldstate.tool import WriteTool

FP = "a" * 64
KEY = "tenant/operation"


def decide(tool, fingerprint=FP):
    return tool.decide(KEY, intent_fingerprint=fingerprint)


def test_redelivery_and_fallback(tmp_path):
    path = tmp_path / "db"
    calls = []

    def send():
        calls.append(KEY)
        raise ConnectionResetError("lost reply")

    with SQLiteEvidenceStore(path) as store:
        assert decide(WriteTool(store, send)).status == "UNKNOWN"
        tool = WriteTool(store, send, guard=True)
        assert decide(tool).status == "UNKNOWN"
        with pytest.raises(ConnectionResetError):
            tool.invoke(KEY, "first", intent_fingerprint=FP)

    with SQLiteEvidenceStore(path) as store:
        rows = []
        fallback = WriteTool(store, lambda: calls.append("fallback"), guard=True,
                             readback=lambda prior: rows)
        assert decide(fallback).next_action == "RECONCILE"
        with pytest.raises(ReconciliationRequired):
            fallback.invoke(KEY, "later", intent_fingerprint=FP)
        fallback.invoke("tenant/independent", "new", intent_fingerprint=FP)
        fact = Evidence("proof", KEY, "first", "destination", "landed",
                        delivery_id="exact", reliable=True, observed_as_of=1)
        rows.append(replace(fact, evidence_id="weak", correlation="prefix"))
        assert decide(fallback).status == "UNKNOWN"
        rows.append(fact)
        result = decide(fallback)
        assert result.status == "CONFIRMED" and result.next_action == "USE_RECEIPT"
        assert json.loads(json.dumps(asdict(result)))["receipt"]["delivery_id"] == "exact"
        assert decide(fallback, "b" * 64).status == "UNKNOWN"
        assert fallback.invoke(KEY, "redelivery", intent_fingerprint=FP) == result.receipt
        assert calls == [KEY, "fallback"]
        rows.append(replace(fact, evidence_id="another", delivery_id="different"))
        assert decide(fallback).status == "UNKNOWN"
    assert decide(fallback).status == "UNKNOWN"


def test_permission_expires_when_new_attempt_exists():
    with SQLiteEvidenceStore() as store:
        calls = []
        tool = WriteTool(store, lambda: calls.append(1), guard=True)
        tool.invoke(KEY, "first", intent_fingerprint=FP)
        negative = Evidence("negative", KEY, "first", "provider", "not_landed",
                            reliable=True, conclusive=True, observed_as_of=1)
        store.add_evidence(replace(negative, reliable=False, evidence_id="weak"))
        assert decide(tool).status == "UNKNOWN"
        store.add_evidence(negative)
        result = decide(tool)
        assert result.status == "SAFE_TO_RETRY"
        assert result.next_action == "RETRY_THROUGH_GUARD" and result.receipt is None
        assert calls == [1]
        tool.invoke(KEY, "second", intent_fingerprint=FP)
        assert decide(tool).status == "UNKNOWN"
        with pytest.raises(ReconciliationRequired):
            tool.invoke(KEY, "stale", intent_fingerprint=FP)
        assert calls == [1, 1]


def test_foreign_attempt_evidence_and_failed_refresh_hold():
    with SQLiteEvidenceStore() as store:
        tool = WriteTool(store, lambda: None, guard=True)
        tool.invoke(KEY, "first", intent_fingerprint=FP)
        broken = WriteTool(store, pytest.fail, guard=True, readback=lambda prior: 1/0)
        assert decide(broken).status == "UNKNOWN"
        store.add_evidence(Evidence("wrong", KEY, "other", "destination", "landed",
                                    delivery_id="record", reliable=True, observed_as_of=1))
        assert decide(tool).status == "UNKNOWN"
        with pytest.raises(ReconciliationRequired):
            tool.invoke(KEY, "next", intent_fingerprint=FP)
