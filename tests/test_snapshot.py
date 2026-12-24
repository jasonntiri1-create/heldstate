import os
import multiprocessing
import pytest

from foundry_lost_receipt_demo.retry_guard import ReconciliationRequired, RetryGuard, VerifiedReceipt
from foundry_lost_receipt_demo.shadow import Evidence, SQLiteEvidenceStore


def crash(path, marker):
    with SQLiteEvidenceStore(path) as store:
        def write():
            marker.touch(exist_ok=False)
            os._exit(17)
        RetryGuard(store).invoke("a", "first", "a"*64, write)


def test_process_death_and_writer_reservation(tmp_path):
    path = tmp_path / "store"
    marker = tmp_path / "sent"
    proc = multiprocessing.get_context("spawn").Process(target=crash, args=(path, marker))
    proc.start()
    proc.join(15)
    assert proc.exitcode == 17 and marker.exists()
    with SQLiteEvidenceStore(path) as store, SQLiteEvidenceStore(path) as writer:
        guard = RetryGuard(store)
        store.db.execute("PRAGMA busy_timeout=10")
        with pytest.raises(ReconciliationRequired):
            guard.invoke("a", "retry", "a"*64, pytest.fail)
        store.add_evidence(Evidence("fact", "a", "first", "destination", "landed",
                                    delivery_id="record", observed_as_of=1, reliable=True))
        writer.db.execute("BEGIN IMMEDIATE")
        receipt = guard.invoke("a", "retry", "a"*64, pytest.fail)
        assert isinstance(receipt, VerifiedReceipt) and receipt.delivery_id == "record"
        with pytest.raises(ReconciliationRequired):
            guard.invoke("fresh", "attempt", "a"*64, pytest.fail)
        with pytest.raises(ReconciliationRequired):
            guard.invoke("a", "retry", "b"*64, pytest.fail)
        writer.db.rollback()
        with pytest.raises(ValueError):
            store.add_evidence(Evidence("fact", "a", "first", "destination", "landed",
                                        delivery_id="changed", observed_as_of=1, reliable=True))
