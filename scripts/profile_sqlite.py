"""Bounded SQLite timing breakdown, synthetic only."""
import sys
import adversarial_replay as a
from time import perf_counter_ns as ns
from uuid import uuid4


def measure(path, workers, mode):
    barrier = a.threading.Barrier(workers, timeout=20)
    size = 24 if mode in ("commit", "fresh", "workflow", "open") else 520

    def worker(i):
        samples = []
        with a.SQLiteEvidenceStore(path) as store:
            db = store.db
            ledger = a.ActionLedger(store)
            tool = a.WriteTool(store, lambda: 1, guard=True)
            action = a.UUID(int=2, version=4)
            key = ledger.key(a.TENANT, action)
            barrier.wait()
            for j in range(i, size, workers):
                uid = uuid4()
                fresh = ledger.key(a.TENANT, uid)
                if mode == "commit":
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("INSERT INTO records VALUES (?,?,?,?)", (fresh, "", "", ""))
                start = ns()
                if mode == "open":
                    a.SQLiteEvidenceStore(path).close()
                elif mode == "commit":
                    db.commit()
                elif mode == "reserve":
                    db.execute("BEGIN IMMEDIATE")
                    db.rollback()
                elif mode == "snapshot":
                    db.execute("BEGIN")
                    db.execute("SELECT 1 FROM invocations WHERE action_id=?", (key,)).fetchone()
                    db.commit()
                elif mode == "fresh" or mode == "workflow":
                    assert tool.invoke(fresh, "first", intent_fingerprint=a.FP) == 1
                    if mode == "workflow":
                        store.add_evidence(a.Evidence(fresh, fresh, "first", "destination",
                                                     "landed", delivery_id="r", reliable=True,
                                                     observed_as_of=1))
                        assert ledger.read(a.TENANT, uid).record_id == "r"
                elif mode == "projection":
                    assert ledger.read(a.TENANT, action).record_id == "original"
                elif mode == "receipt":
                    assert isinstance(tool.invoke(key, str(j), intent_fingerprint=a.FP), a.VerifiedReceipt)
                samples.append((start, ns()))
        return samples

    with a.ThreadPoolExecutor(workers) as pool:
        pairs = sum(pool.map(worker, range(workers)), [])
    times = sorted((end-start)/1000 for start, end in pairs)
    rate = size*1e9/(max(y for x,y in pairs)-min(x for x,y in pairs))
    return [mode, workers, size, round(rate), *[round(times[(size*p-1)//100], 2) for p in (50,95,99)]]


with a.TemporaryDirectory() as folder:
    path = a.Path(folder) / "db"
    cards = a.seed(path)
    with a.SQLiteEvidenceStore(path) as store:
        db = store.db
        trace = []
        db.set_trace_callback(trace.append)
        a.ActionLedger(store).read(a.TENANT, a.UUID(int=2, version=4))
        db.set_trace_callback(None)
        print("projection SQL", len(trace), "evidence reads", sum("FROM evidence" in q for q in trace),
              "sync", db.execute("pragma synchronous").fetchone(),
              "journal", db.execute("pragma journal_mode").fetchone(), file=sys.stderr)
        for table in ("invocations", "evidence", "action_proofs_v1"):
            print(db.execute(f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE action_id='x'").fetchone(),
                  file=sys.stderr)
    print("mode,workers,count,per_second,p50_us,p95_us,p99_us")
    for a.WORKERS in (1,4,8):
        for mode in "timer open snapshot reserve commit fresh workflow projection receipt".split():
            print(*measure(path, a.WORKERS, mode), sep=",", flush=True)
        for strategy in ("native", "sdk"):
            order = list(range(26))*20
            a.random.Random(2412).shuffle(order)
            row = a.stage(path, strategy, order)
            print(strategy, a.WORKERS, len(order), row["per_second"], row["p50_us"],
                  row["p95_us"], row["p99_us"], sep=",", flush=True)
        with a.SQLiteEvidenceStore(path) as store:
            assert cards == [a.ActionLedger(store).read(a.TENANT, a.UUID(int=i+2, version=4))
                             for i in range(26)]
