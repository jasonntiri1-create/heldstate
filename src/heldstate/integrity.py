"""Strict transaction integrity boundary with an independent dispatch authority.

The local SQLite checkpoint is not authoritative. A production deployment must
place the authority, its backups, and its signing keys outside the agent and
runtime's failure/restore domain. This reference backend is not a remote
service or a substitute for a trustworthy destination observer.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable, Iterable, Mapping
import uuid


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def fingerprint(intent: Mapping[str, Any]) -> str:
    """Hash the exact tenant-scoped, approved action and destination."""
    return hashlib.sha256(_canonical(dict(intent))).hexdigest()


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,160}", value):
        raise ValueError("invalid opaque identity")
    return value


def _key(key: bytes) -> bytes:
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("integrity keys must contain at least 32 bytes")
    return key


def _signature(key: bytes, domain: str, payload: Mapping[str, Any]) -> str:
    return hmac.new(_key(key), domain.encode("ascii") + b"\0" + _canonical(dict(payload)),
                    hashlib.sha256).hexdigest()


def _verified(key: bytes, domain: str, payload: Mapping[str, Any], signature: str) -> bool:
    return isinstance(signature, str) and bool(re.fullmatch(r"[0-9a-f]{64}", signature)) and hmac.compare_digest(
        _signature(key, domain, payload), signature)


@dataclass(frozen=True)
class Authorization:
    authority_id: str
    tenant: str
    operation: str
    fingerprint: str
    signature: str

    @property
    def action_id(self) -> str:
        return hashlib.sha256(_canonical([self.authority_id, self.tenant, self.operation])).hexdigest()

    def payload(self) -> dict:
        return {"authority_id": self.authority_id, "tenant": self.tenant, "operation": self.operation, "fingerprint": self.fingerprint}


def issue_authorization(key: bytes, *, authority_id: str, tenant: str, operation: str,
                        intent_fingerprint: str) -> Authorization:
    """Trusted host only: reuse an operation identity minted at approval."""
    _identifier(authority_id); _identifier(tenant); _identifier(operation)
    if not isinstance(intent_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", intent_fingerprint):
        raise ValueError("invalid intent fingerprint")
    payload = dict(authority_id=authority_id, tenant=tenant, operation=operation, fingerprint=intent_fingerprint)
    return Authorization(**payload, signature=_signature(key, "heldstate/approval/v1", payload))


@dataclass(frozen=True)
class SignedEvidence:
    evidence_id: str
    action_id: str
    fingerprint: str
    attempt_id: str
    source: str
    verdict: str
    observed_at: float
    delivery_id: str | None
    signature: str

    def payload(self) -> dict:
        value = asdict(self)
        del value["signature"]
        return value


def attest(key: bytes, authorization: Authorization, *, evidence_id: str,
           attempt_id: str, source: str, verdict: str, observed_at: float,
           delivery_id: str | None = None) -> SignedEvidence:
    """Trusted independent observer only; never sign an adapter's unverified claim.

    A provider's TERMINAL_NOT_LANDED assertion must prove the attempt cannot
    complete later, not merely that a read returned no record.
    """
    payload = dict(evidence_id=evidence_id, action_id=authorization.action_id,
                   fingerprint=authorization.fingerprint, attempt_id=attempt_id,
                   source=source, verdict=verdict, observed_at=observed_at,
                   delivery_id=delivery_id)
    return SignedEvidence(**payload, signature=_signature(key, "heldstate/evidence/v1", payload))


@dataclass(frozen=True)
class IntegrityDecision:
    status: str
    reason: str
    delivery_id: str | None = None
    dispatched: bool = False


class IntegrityHold(RuntimeError):
    """No new dispatch is permitted."""


class SQLiteIntegrityAuthority:
    """Reference authority; always provision separately, never recreate on open."""

    def __init__(self, path: str | Path, *, approval_key: bytes,
                 evidence_keys: Mapping[str, bytes], clock: Callable[[], float] = time.time):
        self.path = Path(path).resolve()
        self.approval_key = _key(approval_key)
        self.evidence_keys = dict(evidence_keys)
        if set(self.evidence_keys) != {"destination", "provider"}:
            raise ValueError("independent destination and provider keys required")
        for key in self.evidence_keys.values():
            _key(key)
        if len({self.approval_key, *self.evidence_keys.values()}) != 3:
            raise ValueError("approval, destination, and provider keys must be distinct")
        self.clock = clock
        self.config = fingerprint({k: hashlib.sha256(v).hexdigest() for k,v in
                                   {"approval": self.approval_key, **self.evidence_keys}.items()})
        with self._db() as db:
            self._state(db)

    @classmethod
    def provision(cls, path: str | Path, *, approval_key: bytes,
                  evidence_keys: Mapping[str, bytes], clock: Callable[[], float] = time.time):
        if set(evidence_keys) != {"destination", "provider"}:
            raise ValueError("independent destination and provider keys required")
        keys = {"approval": _key(approval_key), **{name:_key(key) for name,key in evidence_keys.items()}}
        if len(set(keys.values())) != 3:
            raise ValueError("approval, destination, and provider keys must be distinct")
        config = fingerprint({k: hashlib.sha256(v).hexdigest() for k,v in keys.items()})
        path = Path(path).resolve()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""CREATE TABLE authority_state(id TEXT NOT NULL, generation INTEGER NOT NULL,
                                   config TEXT NOT NULL, runtime_anchor TEXT, runtime_dirty INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE operations(action_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL);
                CREATE TABLE claims(action_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                       claimed_at REAL NOT NULL, PRIMARY KEY(action_id, attempt_id));
                CREATE TABLE proofs(action_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
                       payload TEXT NOT NULL, signature TEXT NOT NULL,
                       PRIMARY KEY(action_id,evidence_id));""")
            db.execute("INSERT INTO authority_state(id,generation,config) VALUES (?,0,?)", (str(uuid.uuid4()), config))
        return cls(path, approval_key=approval_key, evidence_keys=evidence_keys, clock=clock)

    @contextmanager
    def _db(self):
        try:
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)
        except sqlite3.Error as exc:
            raise IntegrityHold("independent authority unavailable") from exc
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            raise IntegrityHold("independent authority unavailable") from exc
        finally:
            db.close()

    def _state(self, db) -> tuple[str, int]:
        rows = db.execute("SELECT id,generation,config FROM authority_state").fetchall()
        if len(rows) != 1 or rows[0][2] != self.config or rows[0][1] < 0:
            raise IntegrityHold("authority state or trust configuration mismatch")
        return rows[0][:2]

    def state(self) -> tuple[str, int]:
        with self._db() as db:
            return self._state(db)

    def bind_runtime(self, snapshot: Mapping[str, Any]) -> None:
        """Enroll the independently observed runtime head before any write."""
        if not snapshot or any(type(v.get("seq")) is not int or v["seq"] != 0 or
                               v.get("hash") != "0"*64 for v in snapshot.values()):
            raise IntegrityHold("nonempty runtime history requires explicit reconciliation")
        anchor = _canonical(dict(snapshot)).decode("ascii")
        with self._db() as db:
            if self._state(db)[1] != 0:
                raise IntegrityHold("cannot bind runtime after dispatch")
            old,dirty=db.execute("SELECT runtime_anchor,runtime_dirty FROM authority_state").fetchone()
            if old is not None or dirty:
                raise IntegrityHold("runtime anchor already bound")
            db.execute("UPDATE authority_state SET runtime_anchor=?",(anchor,))

    def _check_runtime(self, db, snapshot) -> None:
        old,dirty=db.execute("SELECT runtime_anchor,runtime_dirty FROM authority_state").fetchone()
        if dirty:
            raise IntegrityHold("previous runtime transition incomplete; reconcile before dispatch")
        if (old is None) != (snapshot is None):
            raise IntegrityHold("runtime anchor required or not enrolled")
        if old is not None and old != _canonical(dict(snapshot)).decode("ascii"):
            raise IntegrityHold("runtime receipt checkpoint mismatch")

    def finish_runtime(self, expected: tuple[str,int], previous: Mapping[str,Any],
                       snapshot: Mapping[str,Any]) -> None:
        """Close an observed transition; crash or mismatch leaves dirty hold."""
        with self._db() as db:
            if self._state(db)!=expected:
                raise IntegrityHold("runtime transition generation mismatch")
            old,dirty=db.execute("SELECT runtime_anchor,runtime_dirty FROM authority_state").fetchone()
            if not dirty or old != _canonical(dict(previous)).decode("ascii"):
                raise IntegrityHold("runtime transition anchor mismatch")
            # Snapshot contract: named receipt chains with integer sequence
            # and digest. An equal sequence cannot change its anchored digest.
            if set(previous)!=set(snapshot):
                raise IntegrityHold("runtime receipt chains changed")
            for name,prior in previous.items():
                current=snapshot[name]
                if (type(prior["seq"]) is not int or type(current["seq"]) is not int
                        or current["seq"]<prior["seq"]
                        or (current["seq"]==prior["seq"] and current["hash"]!=prior["hash"])):
                    raise IntegrityHold("runtime chain regressed")
            db.execute("UPDATE authority_state SET runtime_anchor=?,runtime_dirty=0",
                       (_canonical(dict(snapshot)).decode("ascii"),))

    def _authorize(self, auth: Authorization, actual_fingerprint: str) -> None:
        if type(auth) is not Authorization:
            raise IntegrityHold("signed host authorization required")
        _identifier(auth.authority_id); _identifier(auth.tenant); _identifier(auth.operation)
        if (not re.fullmatch(r"[0-9a-f]{64}", auth.fingerprint)
                or auth.fingerprint != actual_fingerprint
                or not _verified(self.approval_key, "heldstate/approval/v1",
                                 auth.payload(), auth.signature)):
            raise IntegrityHold("authorization or immutable intent mismatch")

    def _attempts(self, db, auth):
        binding = db.execute("SELECT fingerprint FROM operations WHERE action_id=?",
                             (auth.action_id,)).fetchone()
        if binding and binding[0] != auth.fingerprint:
            raise IntegrityHold("operation already bound to a different intent")
        attempts = dict(db.execute("SELECT attempt_id,claimed_at FROM claims WHERE action_id=?",
                                   (auth.action_id,)).fetchall())
        if attempts and not binding:
            raise IntegrityHold("inconsistent authority claim history")
        return attempts

    def attempts(self, auth: Authorization, actual_fingerprint: str,
                 expected: tuple[str, int], runtime_snapshot=None) -> tuple[str, ...]:
        self._authorize(auth, actual_fingerprint)
        with self._db() as db:
            if self._state(db) != expected or auth.authority_id != expected[0]:
                raise IntegrityHold("authority identity, rollback or incomplete checkpoint; dispatch blocked")
            self._check_runtime(db,runtime_snapshot)
            return tuple(self._attempts(db, auth))

    def _validate_proof(self, p: SignedEvidence, auth, attempts):
        if type(p) is not SignedEvidence:
            raise IntegrityHold("unsigned evidence rejected")
        _identifier(p.evidence_id); _identifier(p.attempt_id)
        if (p.action_id != auth.action_id or p.fingerprint != auth.fingerprint
            or p.attempt_id not in attempts
            or p.source not in self.evidence_keys
            or not isinstance(p.observed_at, (int,float)) or isinstance(p.observed_at,bool)
            or not math.isfinite(p.observed_at)
            or not attempts[p.attempt_id] <= p.observed_at <= self.clock()
            or not _verified(self.evidence_keys[p.source], "heldstate/evidence/v1",
                             p.payload(), p.signature)):
            raise IntegrityHold("evidence signature, identity, scope, or time invalid")
        if p.source == "destination" and p.verdict == "LANDED" and p.delivery_id:
            _identifier(p.delivery_id)
        elif p.source == "provider" and p.verdict == "TERMINAL_NOT_LANDED" and p.delivery_id is None:
            pass
        else:
            raise IntegrityHold("unsupported evidence source or verdict")

    def _evaluate(self, db, auth, attempts, proofs):
        # Reject entire incoming batch before any durable changes.
        for p in proofs:
            self._validate_proof(p, auth, attempts)
        for p in proofs:
            payload = _canonical(p.payload()).decode("ascii")
            old = db.execute("SELECT payload,signature FROM proofs WHERE action_id=? AND evidence_id=?",
                             (auth.action_id,p.evidence_id)).fetchone()
            if old and old != (payload,p.signature):
                raise IntegrityHold("conflicting evidence identity")
            if not old:
                db.execute("INSERT INTO proofs VALUES (?,?,?,?)",
                           (auth.action_id,p.evidence_id,payload,p.signature))
        known = []
        for raw, sig in db.execute("SELECT payload,signature FROM proofs WHERE action_id=?",
                                   (auth.action_id,)):
            p = SignedEvidence(**json.loads(raw),signature=sig)
            self._validate_proof(p, auth, attempts)
            known.append(p)
        landed = {p.delivery_id for p in known if p.verdict == "LANDED"}
        landed_attempts = {p.attempt_id for p in known if p.verdict == "LANDED"}
        excluded = {p.attempt_id for p in known if p.verdict == "TERMINAL_NOT_LANDED"}
        if landed_attempts & excluded or len(landed) > 1:
            return IntegrityDecision("UNKNOWN","conflicting authenticated evidence")
        if len(landed) == 1:
            if set(attempts) - excluded - landed_attempts:
                return IntegrityDecision("UNKNOWN","other attempted deliveries unresolved")
            return IntegrityDecision("CONFIRMED","authenticated destination proof",next(iter(landed)))
        if attempts and set(attempts) <= excluded:
            return IntegrityDecision("SAFE_TO_RETRY","all prior attempts terminally excluded")
        return IntegrityDecision("UNKNOWN","no prior claim" if not attempts else "prior attempt unresolved")

    def evaluate(self, auth, actual_fingerprint, expected, proofs=(), *, claim: str | None = None, runtime_snapshot=None):
        self._authorize(auth, actual_fingerprint)
        proofs = tuple(proofs)
        with self._db() as db:
            if self._state(db) != expected or auth.authority_id != expected[0]:
                raise IntegrityHold("authority identity, rollback or incomplete checkpoint; dispatch blocked")
            self._check_runtime(db,runtime_snapshot)
            attempts = self._attempts(db,auth)
            decision = self._evaluate(db,auth,attempts,proofs)
            if claim is None or decision.status == "CONFIRMED":
                return decision, expected
            _identifier(claim)
            if claim in attempts or (attempts and decision.status != "SAFE_TO_RETRY"):
                return IntegrityDecision("UNKNOWN","prior attempt unresolved or already used"),expected
            db.execute("INSERT OR IGNORE INTO operations VALUES (?,?)",(auth.action_id,auth.fingerprint))
            db.execute("INSERT INTO claims VALUES (?,?,?)",(auth.action_id,claim,self.clock()))
            db.execute("UPDATE authority_state SET generation=generation+1,runtime_dirty=?",
                       (1 if runtime_snapshot is not None else 0,))
            return IntegrityDecision("DISPATCH_RESERVED","independent committed claim"),self._state(db)


class HardenedRetryGuard:
    """One trusted write entrypoint; raw tool results never establish delivery.

    The local checkpoint must be enrolled explicitly once in a fresh runtime
    store. Provisioning a replacement runtime store is deliberately blocked
    once the authority has admitted any operation.
    """
    def __init__(self, store, authority: SQLiteIntegrityAuthority, *, runtime_snapshot=None):
        self.store = store
        self.authority = authority
        self.runtime_snapshot = runtime_snapshot
        store_path = Path(store.path).resolve()
        if store.path == ":memory:" or store_path == authority.path or (
                store_path.exists() and authority.path.exists() and os.path.samefile(store_path,authority.path)):
            raise ValueError("persistent local checkpoint separate from authority required")
        self.db = store.db

    def enroll(self):
        identity,generation = self.authority.state()
        if generation != 0:
            raise IntegrityHold("cannot enroll after an authority admitted writes")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM invocations LIMIT 1").fetchone():
                raise IntegrityHold("legacy history requires explicit reconciliation")
            self.db.execute("CREATE TABLE IF NOT EXISTS integrity_checkpoint(id TEXT PRIMARY KEY,generation INTEGER NOT NULL)")
            if self.db.execute("SELECT 1 FROM integrity_checkpoint LIMIT 1").fetchone():
                raise IntegrityHold("checkpoint already enrolled")
            if self.runtime_snapshot is not None:
                self.authority.bind_runtime(self.runtime_snapshot())
            self.db.execute("INSERT INTO integrity_checkpoint VALUES (?,?)",(identity,generation))

    def _checkpoint(self):
        rows=self.db.execute("SELECT id,generation FROM integrity_checkpoint").fetchall()
        if len(rows)!=1:
            raise IntegrityHold("missing or ambiguous local checkpoint")
        return rows[0]

    def _read(self, auth, actual_fingerprint, readback):
        expected=self._checkpoint()
        snapshot=self.runtime_snapshot() if self.runtime_snapshot is not None else None
        prior=self.authority.attempts(auth,actual_fingerprint,expected,snapshot)
        proofs=tuple(readback(prior)) if prior and readback is not None else ()
        return expected,proofs,snapshot

    def decide(self, auth: Authorization, *, intent_fingerprint: str, readback=None):
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                expected,proofs,snapshot=self._read(auth,intent_fingerprint,readback)
                decision,_=self.authority.evaluate(auth,intent_fingerprint,expected,proofs,runtime_snapshot=snapshot)
                return decision
        except Exception:
            return IntegrityDecision("UNKNOWN","integrity authority, checkpoint, authorization, or evidence invalid")

    def invoke(self, auth: Authorization, attempt_id: str, *, intent_fingerprint: str,
               write: Callable[[], Any], readback=None):
        """Claim externally, commit local checkpoint, then (and only then) write."""
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                expected,proofs,snapshot=self._read(auth,intent_fingerprint,readback)
                decision,new=self.authority.evaluate(auth,intent_fingerprint,expected,proofs,claim=attempt_id,runtime_snapshot=snapshot)
                if decision.status != "DISPATCH_RESERVED":
                    return decision
                updated=self.db.execute("UPDATE integrity_checkpoint SET generation=? WHERE id=? AND generation=?",
                                        (new[1],expected[0],expected[1])).rowcount
                if updated != 1:
                    raise IntegrityHold("local checkpoint changed")
        except Exception:
            return IntegrityDecision("UNKNOWN","integrity authority, checkpoint, authorization, or evidence invalid")
        # Failure after external reservation is a hold, never a repeat write.
        try:
            if snapshot is not None and self.runtime_snapshot()!=snapshot:
                return IntegrityDecision("UNKNOWN","runtime changed after reservation; reconciliation required")
            write()
            if snapshot is not None:
                self.authority.finish_runtime(new,snapshot,self.runtime_snapshot(snapshot))
        except Exception:
            if snapshot is not None:
                return IntegrityDecision("UNKNOWN","runtime transition incomplete; reconciliation required",dispatched=True)
        outcome=self.decide(auth,intent_fingerprint=intent_fingerprint,readback=readback)
        return IntegrityDecision(outcome.status,outcome.reason,outcome.delivery_id,True)
