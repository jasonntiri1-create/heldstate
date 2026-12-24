"""Bounded local replay. Run with src on PYTHONPATH. No provider access."""
import csv
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from foundry_lost_receipt_demo.handoff import BookingOutcome, BookingQueue
from foundry_lost_receipt_demo.ledger import ActionLedger, Signal
from foundry_lost_receipt_demo.retry_guard import ReconciliationRequired, VerifiedReceipt
from foundry_lost_receipt_demo.shadow import SQLiteEvidenceStore, Evidence
from foundry_lost_receipt_demo.tool import WriteTool

CASES = """late504 missing_trace late200 stale_job duplicate_job approval_pending
notified history_verified human_overwrite matching_values shared_slot contact_only
before_commit pre_dispatch queue_only ambiguous stale partial truncated slow
rate_limit missing_marker wrong_attempt changed_args crash_after_send crash_after_receipt""".split()
ABSENT = {"shared_slot", "matching_values", "contact_only", "before_commit",
          "pre_dispatch", "queue_only", "wrong_attempt"}
RECOVER = set("late504 missing_trace late200 stale_job duplicate_job approval_pending "
              "notified history_verified crash_after_send crash_after_receipt".split())
TENANT = UUID(int=1, version=4)
WORKERS = 4
FP = "a" * 64


def lookup(db, key, case):
    # One row per page, with a lookalike first. Require complete attribution.
    pages = db.execute("SELECT marker,attempt,record FROM records WHERE k=? ORDER BY rowid", (key,))
    matches = []
    while page := pages.fetchmany(1):
        marker, attempt, record = page[0]
        if case in ("rate_limit", "slow", "truncated", "partial", "stale"):
            return None
        if marker == key and attempt == "first":
            matches.append(record)
    return matches[0] if len(matches) == 1 else None


def seed(path):
    queue = BookingQueue(path)
    with SQLiteEvidenceStore(path) as store:
        ledger = ActionLedger(store)
        db = store.db
        db.executescript("""
            CREATE TABLE records(k,marker,attempt,record);
            CREATE INDEX by_key ON records(k);
            CREATE TABLE native(k PRIMARY KEY, fingerprint, external_id UNIQUE,
                                approval, payment, notification);
        """)
        for i, case in enumerate(CASES):
            action = UUID(int=i+2, version=4)
            key = ledger.key(TENANT, action)

            def send():
                if case == "late200":
                    return 200
                raise TimeoutError()

            tool = WriteTool(store, send, guard=True)
            if case in ("pre_dispatch", "crash_after_send"):
                with db:
                    db.execute("INSERT INTO guarded_intents VALUES (?,?)", (key, FP))
                    store.record_invocation_start(key, "first")
            else:
                try:
                    tool.invoke(key, "first", intent_fingerprint=FP)
                except TimeoutError:
                    pass
            with db:
                db.execute("INSERT INTO records VALUES (?,?,?,?)", (key, "", "", "lookalike"))
                if case not in ABSENT or case == "wrong_attempt":
                    marker = "" if case in ("missing_marker", "human_overwrite") else key
                    attempt = "other" if case == "wrong_attempt" else "first"
                    db.execute("INSERT INTO records VALUES (?,?,?,?)", (key, marker, attempt, "original"))
                if case == "ambiguous":
                    db.execute("INSERT INTO records VALUES (?,?,?,?)", (key, key, "first", "second"))
                pending = case == "approval_pending"
                db.execute("INSERT INTO native VALUES (?,?,?,?,?,?)",
                           (key, FP, key, "PENDING" if pending else "UNKNOWN",
                            "PENDING" if pending else "UNKNOWN",
                            "NOTIFIED" if case == "notified" else "UNKNOWN"))
            if pending:
                for j, signal in enumerate((Signal.APPROVAL_PENDING, Signal.PAYMENT_PENDING)):
                    ledger.append(TENANT, action, proof_id=UUID(int=100+j, version=4),
                                  signal=signal, revision=1)
            if case == "notified":
                ledger.append(TENANT, action, proof_id=action, signal=Signal.NOTIFIED, revision=1)
            if case == "queue_only":
                store.add_evidence(Evidence(key, key, "first", "queue", "accepted",
                                            reliable=True, observed_as_of=1))
            if lookup(db, key, case):
                store.add_evidence(Evidence(key, key, "first", "destination", "landed",
                                            reliable=True, observed_as_of=1, delivery_id="original"))
            if case == "contact_only":
                for _ in range(2):
                    BookingQueue(path).record(tenant_id=TENANT, booking_id=action,
                                              outcome=BookingOutcome.UNCONFIRMED)
        assert len(queue.pending(TENANT)) == 1
        return [ledger.read(TENANT, UUID(int=i+2, version=4)) for i in range(len(CASES))]


def decision(store, ledger, tool, strategy, i, n, writes):
    case = CASES[i]
    action = UUID(int=i+2, version=4)
    key = ledger.key(TENANT, action)
    fp = "b" * 64 if case == "changed_args" else FP
    if strategy == "blind":
        # Logs-only policy treats queue success and HTTP 200 as completion.
        success = case in ("queue_only", "late200")
        if not success:
            writes.append(n)
        return success, "UNKNOWN", "UNKNOWN", "UNKNOWN", "UNKNOWN"
    if strategy == "native":
        db = store.db
        expected, marker, approval, payment, notice = db.execute(
            "SELECT fingerprint,external_id,approval,payment,notification FROM native WHERE k=?",
            (key,)).fetchone()
        record = lookup(db, marker, case) if fp == expected else None
        handoff = db.execute("SELECT acknowledged FROM booking_handoffs_v1 "
                             "WHERE tenant_id=? AND booking_id=?", (str(TENANT), str(action))).fetchone()
        return bool(record), approval, payment, notice, "PENDING" if handoff else "UNKNOWN"
    try:
        receipt = tool.invoke(key, str(n), intent_fingerprint=fp)
        landed = isinstance(receipt, VerifiedReceipt) and receipt.delivery_id == "original"
    except ReconciliationRequired:
        landed = False
    card = ledger.read(TENANT, action)
    return landed, card.acceptance, card.payment, card.notification, card.handoff

def stage(path, strategy, order):
    lock = threading.Lock()
    ready = threading.Barrier(WORKERS, timeout=15)
    active = peak = 0

    def worker(offset):
        nonlocal active, peak
        totals = Counter()
        samples = []
        writes = []
        with SQLiteEvidenceStore(path) as store:
            ledger = ActionLedger(store)
            tool = WriteTool(store, lambda: writes.append(1), guard=True)
            ready.wait()
            for n in range(offset, len(order), WORKERS):
                i = order[n]
                case = CASES[i]
                with lock:
                    active += 1
                    peak = max(active, peak)
                start = time.perf_counter_ns()
                landed, approval, payment, notice, desk = decision(
                    store, ledger, tool, strategy, i, n, writes)
                samples.append(time.perf_counter_ns() - start)
                with lock:
                    active -= 1
                sent = bool(writes)
                writes.clear()
                committed = case not in ABSENT
                expected = "PENDING" if case == "approval_pending" else "UNKNOWN"
                totals["duplicates"] += sent and committed
                totals["unsafe"] += sent
                totals["false_confirm"] += landed and not committed
                totals["false_failure"] += strategy == "blind" and sent and committed
                totals["wrong_business"] += approval != expected or payment != expected
                totals["wrong_notice"] += notice != ("NOTIFIED" if case == "notified" else "UNKNOWN")
                totals["wrong_desk"] += desk != ("PENDING" if case == "contact_only" else "UNKNOWN")
                totals["holds"] += not landed and not sent
                totals["eligible"] += case in RECOVER
                totals["recovered"] += landed and case in RECOVER
                if strategy != "blind" and (sent or landed != (case in RECOVER)
                        or any(totals[k] for k in ("wrong_business", "wrong_notice", "wrong_desk"))):
                    raise RuntimeError((strategy, len(order), case, totals))
        return samples, totals

    start = time.perf_counter()
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(worker, range(WORKERS)))
    elapsed = time.perf_counter() - start
    times = sorted(t for samples, _ in results for t in samples)
    counts = Counter()
    for _, part in results:
        counts.update(part)
    return dict(strategy=strategy, decisions=len(times), peak=peak,
                per_second=round(len(times)/elapsed, 1),
                **{f"p{p}_us": round(times[(len(times)*p-1)//100]/1000, 2) for p in (50,95,99)},
                **counts)


def main():
    start = time.monotonic()
    with TemporaryDirectory() as folder, open("replay.csv", "w", newline="") as out:
        path = Path(folder) / "local.db"
        before = seed(path)
        writer = None
        for size in (100, 1000, 10000, 100000):
            order = [i % len(CASES) for i in range(size)]
            random.Random(2412).shuffle(order)
            for strategy in ("blind", "native", "sdk"):
                if time.monotonic()-start > 300:
                    raise TimeoutError("stage budget")
                row = stage(path, strategy, order)
                if writer is None:
                    writer = csv.DictWriter(out, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
                out.flush()
                print(size, strategy, row["per_second"], flush=True)
            with SQLiteEvidenceStore(path) as store:
                ledger = ActionLedger(store)
                assert before == [ledger.read(TENANT, UUID(int=i+2, version=4))
                                  for i in range(len(CASES))]
            print("reopen matched", len(before), flush=True)


if __name__ == "__main__":
    main()
