import dataclasses
from pathlib import Path
import shutil
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from heldstate.integrity import (HardenedRetryGuard, IntegrityHold, SQLiteIntegrityAuthority,
                                 attest, fingerprint, issue_authorization)
from heldstate.shadow import SQLiteEvidenceStore

APPROVAL = b"a"*32
KEYS = {"destination":b"d"*32,"provider":b"p"*32}


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)
        self.runtime=self.path/"runtime.db"
        self.authority_path=self.path/"authority.db"
        self.clock=lambda: 100.0
        self.authority=SQLiteIntegrityAuthority.provision(self.authority_path,approval_key=APPROVAL,
                                                          evidence_keys=KEYS,clock=self.clock)
        self.store=SQLiteEvidenceStore(self.runtime)
        self.guard=HardenedRetryGuard(self.store,self.authority)
        self.guard.enroll()
        self.fp=fingerprint({"tenant":"tenant","destination":"bookings","amount":12})
        self.auth=issue_authorization(APPROVAL,authority_id=self.authority.state()[0],tenant="tenant",operation="original-approval",
                                      intent_fingerprint=self.fp)
        self.posts=[]
    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
    def invoke(self, attempt="a1", auth=None, fp=None, readback=None):
        return self.guard.invoke(auth or self.auth,attempt,intent_fingerprint=fp or self.fp,
                                 write=lambda:self.posts.append(attempt),readback=readback)
    def proof(self, attempt="a1", source="destination", verdict="LANDED", **kw):
        return attest(KEYS[source],self.auth,evidence_id=kw.pop("evidence_id",str(uuid.uuid4())),
                      attempt_id=attempt,source=source,verdict=verdict,
                      observed_at=kw.pop("observed_at",100.0),
                      delivery_id=kw.pop("delivery_id","original-record" if source=="destination" else None),**kw)
    def test_unsigned_or_corrupted_cannot_confirm_or_retry(self):
        self.assertTrue(self.invoke().dispatched)
        forged=dataclasses.replace(self.proof(),delivery_id="fake")
        self.assertEqual(self.invoke("a2",readback=lambda _:[forged]).status,"UNKNOWN")
        forged=dataclasses.replace(self.proof(source="provider",verdict="TERMINAL_NOT_LANDED"),signature="0"*64)
        self.assertEqual(self.invoke("a3",readback=lambda _:[forged]).status,"UNKNOWN")
        self.assertEqual(self.invoke("a4",readback=lambda _:[{"source":"provider","signal":"not_landed","reliable":True,"conclusive":True}]).status,"UNKNOWN")
        self.assertEqual(self.posts,["a1"])
    def test_regenerated_id_and_changed_intent_rejected(self):
        self.invoke()
        forged=dataclasses.replace(self.auth,operation="new-agent-id")
        self.assertFalse(self.invoke("a2",auth=forged).dispatched)
        self.assertFalse(self.invoke("a3",fp="f"*64).dispatched)
        another=issue_authorization(APPROVAL,authority_id=self.authority.state()[0],tenant="tenant",operation="original-approval",intent_fingerprint="f"*64)
        self.assertFalse(self.invoke("a4",auth=another,fp="f"*64).dispatched)
        self.assertEqual(self.posts,["a1"])
    def test_verified_destination_receipt_replayed(self):
        self.invoke()
        p=self.proof()
        result=self.invoke("a2",readback=lambda _:[p])
        self.assertEqual((result.status,result.delivery_id,result.dispatched),("CONFIRMED","original-record",False))
        self.assertEqual(self.posts,["a1"])
        self.assertEqual(self.guard.decide(self.auth,intent_fingerprint=self.fp).status,"CONFIRMED")
    def test_terminal_signed_exclusion_allows_retry_then_no_third(self):
        self.invoke()
        p=self.proof(source="provider",verdict="TERMINAL_NOT_LANDED")
        self.assertEqual(self.guard.decide(self.auth,intent_fingerprint=self.fp,readback=lambda _:[p]).status,"SAFE_TO_RETRY")
        self.assertTrue(self.invoke("a2",readback=lambda _:[p]).dispatched)
        self.assertFalse(self.invoke("a3",readback=lambda _:[p]).dispatched)
        self.assertEqual(self.posts,["a1","a2"])
    def test_conflicting_authenticated_proof_fail_closed(self):
        self.invoke()
        positive=self.proof()
        negative=self.proof(source="provider",verdict="TERMINAL_NOT_LANDED")
        self.assertEqual(self.invoke("a2",readback=lambda _:[positive,negative]).status,"UNKNOWN")
        self.assertEqual(self.posts,["a1"])
    def test_other_operation_attempt_time_source_rejected(self):
        self.invoke()
        other=issue_authorization(APPROVAL,authority_id=self.authority.state()[0],tenant="other",operation="original-approval",intent_fingerprint=self.fp)
        signed=attest(KEYS["destination"],other,evidence_id="cross",attempt_id="a1",source="destination",
                      verdict="LANDED",observed_at=100,delivery_id="other-record")
        for proof in (signed,self.proof(attempt="a2"),self.proof(observed_at=99),self.proof(observed_at=101)):
            self.assertFalse(self.invoke("a3",readback=lambda _:[proof]).dispatched)
        self.assertEqual(self.posts,["a1"])
    def test_rollback_of_local_db_fails_closed_for_all_actions(self):
        backup=self.path/"before.db"
        self.store.close()
        shutil.copyfile(self.runtime,backup)
        self.store=SQLiteEvidenceStore(self.runtime);self.guard=HardenedRetryGuard(self.store,self.authority)
        self.invoke()
        self.store.close()
        shutil.copyfile(backup,self.runtime)
        self.store=SQLiteEvidenceStore(self.runtime);self.guard=HardenedRetryGuard(self.store,self.authority)
        self.assertFalse(self.invoke("a2").dispatched)
        other=issue_authorization(APPROVAL,authority_id=self.authority.state()[0],tenant="tenant",operation="second-approval",intent_fingerprint=self.fp)
        self.assertFalse(self.invoke("a3",auth=other).dispatched)
        with self.assertRaises(IntegrityHold): self.guard.enroll()
        self.assertEqual(self.posts,["a1"])
    def test_new_authority_cannot_replay_old_authorization(self):
        self.invoke()
        another=SQLiteIntegrityAuthority.provision(self.path/"new-authority.db",approval_key=APPROVAL,
                                                   evidence_keys=KEYS,clock=self.clock)
        with SQLiteEvidenceStore(self.path/"new-runtime.db") as store:
            guard=HardenedRetryGuard(store,another)
            guard.enroll()
            result=guard.invoke(self.auth,"new",intent_fingerprint=self.fp,write=lambda:self.posts.append("new"))
            self.assertFalse(result.dispatched)
        self.assertEqual(self.posts,["a1"])
    def test_restored_authority_alone_is_detected(self):
        backup=self.path/"authority-before.db"
        shutil.copyfile(self.authority_path,backup)
        self.invoke()
        shutil.copyfile(backup,self.authority_path)
        self.assertFalse(self.invoke("a2").dispatched)
        self.assertEqual(self.posts,["a1"])

    def test_tampered_persisted_evidence_is_reverified(self):
        import sqlite3
        from contextlib import closing
        self.invoke()
        proof=self.proof()
        self.assertEqual(self.guard.decide(self.auth,intent_fingerprint=self.fp,readback=lambda _:[proof]).status,"CONFIRMED")
        with closing(sqlite3.connect(self.authority_path)) as db, db:
            db.execute("UPDATE proofs SET signature=?",("0"*64,))
        self.assertEqual(self.guard.decide(self.auth,intent_fingerprint=self.fp).status,"UNKNOWN")
        self.assertFalse(self.invoke("a2").dispatched)
        self.assertEqual(self.posts,["a1"])

    def test_missing_authority_never_autocreates(self):
        self.authority_path.rename(self.path/"lost.db")
        self.assertFalse(self.invoke().dispatched)
        self.assertFalse(self.authority_path.exists())
        self.assertEqual(self.posts,[])
    def test_authority_claim_local_commit_failure_blocks_future_dispatch(self):
        self.store.db.execute("CREATE TRIGGER reject_checkpoint BEFORE UPDATE ON integrity_checkpoint "
                              "BEGIN SELECT RAISE(ABORT,'simulated commit failure'); END")
        self.assertFalse(self.invoke().dispatched)
        self.store.db.execute("DROP TRIGGER reject_checkpoint")
        self.assertFalse(self.invoke("a2").dispatched)
        self.assertEqual(self.posts,[])
    def test_concurrent_proposals_only_one_dispatch(self):
        def attempt(i):
            with SQLiteEvidenceStore(self.runtime) as store:
                guard=HardenedRetryGuard(store,self.authority)
                return guard.invoke(self.auth,f"retry-{i}",intent_fingerprint=self.fp,
                                    write=lambda:self.posts.append(i))
        with ThreadPoolExecutor(max_workers=12) as ex:
            results=list(ex.map(attempt,range(100)))
        self.assertEqual(sum(x.dispatched for x in results),1)
        self.assertEqual(len(self.posts),1)
    def test_runtime_anchor_rollback_and_dirty_transition(self):
        runtime2=self.path/"runtime2.db"
        authority2=SQLiteIntegrityAuthority.provision(self.path/"anchor.db",approval_key=APPROVAL,
                                                       evidence_keys=KEYS,clock=self.clock)
        state={"seq":0,"hash":"0"*64}
        def snapshot(previous=None): return {"appointment":dict(state)}
        with SQLiteEvidenceStore(runtime2) as store:
            guard=HardenedRetryGuard(store,authority2,runtime_snapshot=snapshot)
            guard.enroll()
            auth=issue_authorization(APPROVAL,authority_id=authority2.state()[0],tenant="tenant",
                                     operation="anchored1",intent_fingerprint=self.fp)
            def write(): state.update(seq=1,hash="1"*64);self.posts.append("first")
            self.assertTrue(guard.invoke(auth,"a1",intent_fingerprint=self.fp,write=write).dispatched)
            state.update(seq=0,hash="0"*64)
            fresh=issue_authorization(APPROVAL,authority_id=authority2.state()[0],tenant="tenant",
                                      operation="anchored2",intent_fingerprint=self.fp)
            self.assertFalse(guard.invoke(fresh,"a2",intent_fingerprint=self.fp,write=write).dispatched)
            state.update(seq=1,hash="1"*64)
            def crash(): self.posts.append("crash");raise TimeoutError()
            self.assertTrue(guard.invoke(fresh,"a2",intent_fingerprint=self.fp,write=crash).dispatched)
            third=issue_authorization(APPROVAL,authority_id=authority2.state()[0],tenant="tenant",
                                      operation="anchored3",intent_fingerprint=self.fp)
            self.assertFalse(guard.invoke(third,"a3",intent_fingerprint=self.fp,write=write).dispatched)
            self.assertEqual(self.posts,["first","crash"])

    def test_write_exception_preserves_external_claim(self):
        def write():
            self.posts.append("lost")
            raise TimeoutError()
        result=self.guard.invoke(self.auth,"a1",intent_fingerprint=self.fp,write=write)
        self.assertTrue(result.dispatched)
        self.assertFalse(self.invoke("a2").dispatched)
        self.assertEqual(self.posts,["lost"])


if __name__=="__main__":
    unittest.main()
