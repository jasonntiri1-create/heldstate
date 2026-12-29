"""Opt-in, local Verified Action Ledger. Reads never invoke a tool or adapter."""
from dataclasses import asdict, dataclass, field
from enum import Enum
import re
import time
from uuid import UUID

from .handoff import _opaque
from .shadow import Evidence, LANDED, NOT_LANDED, UNKNOWN, SQLiteEvidenceStore, ShadowVerifier


class Signal(Enum):
    APPROVAL_PENDING = ("acceptance", "PENDING")
    ACCEPTED = ("acceptance", "ACCEPTED")
    REJECTED = ("acceptance", "REJECTED")
    PAYMENT_PENDING = ("payment", "PENDING")
    PAID = ("payment", "PAID")
    PAYMENT_FAILED = ("payment", "FAILED")
    NOTIFICATION_PENDING = ("notification", "PENDING")
    NOTIFIED = ("notification", "NOTIFIED")
    NOTIFICATION_FAILED = ("notification", "FAILED")


@dataclass(frozen=True)
class Proof:
    proof_id: UUID
    signal: Signal
    revision: int
    recorded_at: str


@dataclass(frozen=True)
class ActionCard:
    action_id: str
    attempts: tuple[str, ...]
    destination: str
    record_id: str | None = field(repr=False)
    acceptance: str
    payment: str
    notification: str
    handoff: str
    history: tuple[Proof, ...]


@dataclass(frozen=True)
class AttemptObservation:
    """Invocation ordinal and latest execution outcome, not proof of dispatch."""
    ordinal: int
    outcome: str


@dataclass(frozen=True)
class DestinationObservation:
    """One stored observation; its signal is not necessarily a verified outcome."""
    ordinal: int
    attempt_ordinal: int | None
    source: str
    signal: str
    correlated: bool
    reliable: bool
    conclusive: bool
    retrospective: bool
    observed_as_of: float | None
    event_time: float | None


@dataclass(frozen=True)
class BusinessObservation:
    """One independently supplied business proof in local ingestion order."""
    ordinal: int
    stage: str
    state: str
    revision: int
    recorded_at_utc: str


@dataclass(frozen=True)
class TransactionTimeline:
    """Redacted, local evidence view with separate ordered observation lanes.

    No global event order is asserted: invocation timestamps are not persisted,
    source timestamps are descriptive, and business timestamps show ingestion.
    The summary uses the ledger's existing evidence interpretation.
    """
    destination: str
    acceptance: str
    payment: str
    notification: str
    handoff: str
    attempts: tuple[AttemptObservation, ...]
    destination_observations: tuple[DestinationObservation, ...]
    business_observations: tuple[BusinessObservation, ...]

    def to_dict(self) -> dict:
        """Serializable summary and evidence lanes; no action/record/proof IDs."""
        return asdict(self)


def _latest(history: tuple[Proof, ...], axis: str) -> str:
    # Source revisions order delayed observations. Equal-version conflicts
    # remain visible in history but cannot establish a positive result.
    relevant = [p for p in history if p.signal.value[0] == axis]
    revision = max((p.revision for p in relevant), default=0)
    states = {p.signal.value[1] for p in relevant if p.revision == revision}
    return states.pop() if len(states) == 1 else UNKNOWN


class ActionLedger:
    """Use one persistent SDK store per worker, shared with the booking queue."""

    def __init__(self, store: SQLiteEvidenceStore):
        self.store = store
        store.db.execute("""
            CREATE TABLE IF NOT EXISTS action_proofs_v1 (
                action_id TEXT NOT NULL,
                proof_id TEXT NOT NULL,
                signal TEXT NOT NULL,
                revision INTEGER NOT NULL,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (action_id, proof_id)
            )
        """)

    @staticmethod
    def key(tenant_id: UUID, action_id: UUID) -> str:
        return f"{_opaque(tenant_id)}/{_opaque(action_id)}"

    def append(self, tenant_id: UUID, action_id: UUID, *, proof_id: UUID,
               signal: Signal, revision: int) -> bool:
        """Trusted adapter only. Reference an independently verified host fact."""
        key = self.key(tenant_id, action_id), _opaque(proof_id)
        if type(signal) is not Signal or type(revision) is not int or not 0 < revision < 2**63:
            raise ValueError("expected a ledger signal and positive source revision")
        db = self.store.db
        if db.in_transaction:
            raise RuntimeError("ledger requires an idle SDK connection")
        with db:
            db.execute("BEGIN IMMEDIATE")
            inserted = db.execute("""
                INSERT INTO action_proofs_v1(action_id, proof_id, signal, revision)
                VALUES (?, ?, ?, ?) ON CONFLICT(action_id, proof_id) DO NOTHING
            """, (*key, signal.name, revision)).rowcount
            if not inserted:
                previous = db.execute("""
                    SELECT signal, revision FROM action_proofs_v1
                    WHERE action_id = ? AND proof_id = ?
                """, key).fetchone()
                if previous != (signal.name, revision):
                    raise ValueError("conflicting proof replay")
            return bool(inserted)

    def _destination(self, key: str, attempts: set[str],
                     facts: list[Evidence]) -> tuple[str, str | None]:
        now = time.time()
        result = ShadowVerifier._assess_snapshot(key, now, facts, attempts)
        if not attempts or any(f.attempt_id not in attempts for f in facts):
            return UNKNOWN, None
        records = {f.delivery_id for f in facts if f.source == "destination"
                   and f.reliable and f.correlation == "action_and_attempt" and f.delivery_id}
        if result.state == LANDED:
            if len(records) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result.delivery_ids[0]):
                return LANDED, result.delivery_ids[0]
            return UNKNOWN, None
        if records:
            return UNKNOWN, None
        if result.state == NOT_LANDED:
            terminal = {f.attempt_id for f in facts if f.source == "provider"
                        and f.reliable and f.conclusive and not f.retrospective
                        and f.correlation == "action_and_attempt"
                        and f.observed_as_of is not None and f.observed_as_of <= now}
            if not attempts <= terminal:
                return UNKNOWN, None
        return result.state, None

    def read(self, tenant_id: UUID, action_id: UUID) -> ActionCard:
        """Read one consistent local snapshot. No refresh, dispatch or queue insert."""
        return self._snapshot(tenant_id, action_id)[0]

    def timeline(self, tenant_id: UUID, action_id: UUID) -> TransactionTimeline:
        """Project current state and stored evidence from one local snapshot.

        This observer does not refresh adapters, authorize retry, or write.
        Ordinals are local to each lane, not a reconstructed global chronology.
        """
        card, rows, facts = self._snapshot(tenant_id, action_id)
        ordinals = {row[0]: i for i, row in enumerate(rows, 1)}
        return TransactionTimeline(
            card.destination, card.acceptance, card.payment,
            card.notification, card.handoff,
            tuple(AttemptObservation(i, outcome)
                  for i, outcome in enumerate(card.attempts, 1)),
            tuple(DestinationObservation(
                i, ordinals.get(f.attempt_id), f.source, f.signal,
                f.correlation == "action_and_attempt" and f.attempt_id in ordinals,
                f.reliable, f.conclusive, f.retrospective, f.observed_as_of,
                f.event_time,
            ) for i, f in enumerate(facts, 1)),
            tuple(BusinessObservation(
                i, proof.signal.value[0], proof.signal.value[1],
                proof.revision, proof.recorded_at,
            ) for i, proof in enumerate(card.history, 1)),
        )

    def _snapshot(self, tenant_id: UUID, action_id: UUID):
        """Read the card and its inputs together under one SQLite snapshot."""
        key = self.key(tenant_id, action_id)
        db = self.store.db
        if db.in_transaction:
            raise RuntimeError("ledger requires an idle SDK connection")
        with db:
            db.execute("BEGIN DEFERRED")
            rows = db.execute("""
                SELECT attempt_id, outcome, exception_type FROM invocations
                WHERE action_id = ? ORDER BY rowid
            """, (key,)).fetchall()
            attempts = tuple(
                "TIMEOUT" if error == "builtins.TimeoutError" and outcome == "raised"
                else outcome.upper() for _, outcome, error in rows
            )
            facts = self.store.evidence_for(key)
            destination, record = self._destination(key, {row[0] for row in rows}, facts)
            history = tuple(
                Proof(UUID(ref), Signal[name], revision, recorded)
                for ref, name, revision, recorded in db.execute("""
                    SELECT proof_id, signal, revision, recorded_at FROM action_proofs_v1
                    WHERE action_id = ? ORDER BY rowid
                """, (key,))
            )
            handoff = UNKNOWN
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='booking_handoffs_v1'").fetchone():
                row = db.execute("""
                    SELECT acknowledged FROM booking_handoffs_v1
                    WHERE tenant_id = ? AND booking_id = ?
                """, (str(tenant_id), str(action_id))).fetchone()
                if row:
                    handoff = "ACKNOWLEDGED" if row[0] else "PENDING"
            card = ActionCard(key, attempts, destination, record,
                              _latest(history, "acceptance"), _latest(history, "payment"),
                              _latest(history, "notification"), handoff, history)
            return card, rows, facts
