"""Synthetic hardened recovery; never contacts a real API or external service."""
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import time

from heldstate.integrity import (
    HardenedRetryGuard, SQLiteIntegrityAuthority, attest, fingerprint, issue_authorization,
)
from heldstate.shadow import SQLiteEvidenceStore


def main():
    approval = token_bytes(32)
    keys = {"destination": token_bytes(32), "provider": token_bytes(32)}
    with TemporaryDirectory() as temp:
        root = Path(temp)
        # Separate local files illustrate the contract, not independent
        # failure domains. Production authority/key custody must be separate.
        authority = SQLiteIntegrityAuthority.provision(
            root / "authority.db", approval_key=approval, evidence_keys=keys
        )
        with SQLiteEvidenceStore(root / "runtime.db") as store:
            guard = HardenedRetryGuard(store, authority)
            guard.enroll()
            intent = {"tenant": "demo", "destination": "synthetic-booking", "slot": "2035-01-01T14:00Z"}
            fp = fingerprint(intent)
            auth = issue_authorization(
                approval, authority_id=authority.state()[0], tenant="demo",
                operation="original-approved-booking", intent_fingerprint=fp,
            )
            destination = []
            def write():
                destination.append("record-1")
                raise TimeoutError("synthetic lost response after commit")
            first = guard.invoke(auth, "attempt-1", intent_fingerprint=fp, write=write)
            assert first.status == "UNKNOWN"
            # This local trusted test observer has direct access to fixture
            # ground truth. A production adapter must not sign its own claims.
            assert destination == ["record-1"]
            proof = attest(keys["destination"], auth, evidence_id="proof-1",
                           attempt_id="attempt-1", source="destination", verdict="LANDED",
                           observed_at=time(), delivery_id=destination[0])
            second = guard.invoke(auth, "attempt-2", intent_fingerprint=fp, write=write,
                                  readback=lambda prior: [proof] if "attempt-1" in prior else [])
            assert second.status == "CONFIRMED" and not second.dispatched
            assert destination == ["record-1"]
            print("first=UNKNOWN; recovered=CONFIRMED; writes=1; duplicate_writes=0")


if __name__ == "__main__":
    main()
