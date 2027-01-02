"""Read-only Watchkeeper devnet receipt comparison; no production authority.

Run with PYTHONPATH=src and cryptography installed. Only the two public
example receipts are fetched. This does not invoke or authorize any write.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from cryptography.hazmat.primitives.serialization import load_der_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from heldstate.ledger import ActionLedger
from heldstate.shadow import SQLiteEvidenceStore

BASE = "https://watchkeeperapp.io"
# Public devnet key observed 2027-01-02. Deliberate pin, not trust-on-first-use
# or automatic rotation. A new key must be reviewed independently.
KID = "wk-bebb29a86a35"
PUBLIC_KEY = "MCowBQYDK2VwAyEA8gRW+JHS+Db4cpIhFTXJUubGKOCXn5MZ8EOmFb4CU6Y="
MAX_BYTES = 32_768
HASH = re.compile(r"[0-9a-f]{64}")
STATUSES = {"requested", "confirming", "paid", "delivered", "refund_pending",
            "refund_confirmed", "refund_failed", "outcome_unknown", "failed"}


@dataclass(frozen=True)
class Expected:
    request_id: str
    fingerprint: str
    wallet: str
    provider: str | None
    amount: str = "1000000000000000"
    asset: str = "EGLD"


# Public example bindings recorded from the published devnet receipts.
# This is a fixture comparison, not proof of a pre-dispatch customer intent.
EXAMPLES = (
    Expected("lat-final-1798885184593-0",
             "66a391592fe1f62754790d8905f6d02891c4a52c8eb59a75efcd3c8b0d3a3abc",
             "erd1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq6gq4hu", None),
    Expected("live-refund-1798883852744",
             "8b627eab1e894884ec0467d98b8a16463be86bc262100575547ce17d5c377a2b",
             "not-a-wallet", None),
)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _canonical(value):
    # Watchkeeper's verifier sorts object keys and JSON.stringify's the body.
    # Deliberately accept only the shared ASCII / safe-integer JSON subset.
    # Reject rather than guess JS floating-point/Unicode/property-order rules.
    if value is None or type(value) is bool:
        return
    if type(value) is int and abs(value) <= 2**53 - 1:
        return
    if type(value) is str and value.isascii():
        return
    if type(value) is list:
        for item in value:
            _canonical(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if (not key.isascii() or key == "__proto__" or key.isdigit()):
                raise ValueError("unsupported canonical object key")
            _canonical(item)
        return
    raise ValueError("unsupported canonical JSON value")


def canonical(body):
    _canonical(body)
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("ascii")


def parse_receipt(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("receipt too large")
    receipt = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if type(receipt) is not dict:
        raise ValueError("expected receipt object")
    return receipt


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("receipt endpoint redirected")


def fetch(expected):
    if expected not in EXAMPLES:
        raise ValueError("only published devnet examples are allowed")
    request = Request(BASE + "/x402/receipt/" + expected.request_id,
                      headers={"Accept": "application/json"}, method="GET")
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError("unexpected HTTP status")
        return parse_receipt(response.read(MAX_BYTES + 1))


def verify_and_project(receipt, expected, public_key=PUBLIC_KEY, kid=KID):
    """Return authenticated source assertions, never retry authorization."""
    sig = receipt.get("signature")
    if (type(sig) is not dict or sig.get("alg") != "Ed25519"
            or sig.get("kid") != kid or set(sig) != {"alg", "kid", "signature"}):
        raise ValueError("untrusted receipt signature metadata")
    key = load_der_public_key(base64.b64decode(public_key, validate=True))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("not an Ed25519 key")
    body = {k: v for k, v in receipt.items() if k != "signature"}
    key.verify(base64.b64decode(sig["signature"], validate=True), canonical(body))

    intent = body.get("intent")
    if (type(intent) is not dict or body.get("network") != "devnet"
            or body.get("requestId") != expected.request_id
            or intent.get("requestId") != expected.request_id
            or intent.get("payloadFingerprint") != expected.fingerprint
            or intent.get("wallet") != expected.wallet
            or intent.get("provider") != expected.provider
            or body.get("amount") != expected.amount or body.get("asset") != expected.asset
            or not HASH.fullmatch(expected.fingerprint)):
        raise ValueError("signed receipt does not match expected devnet intent")

    status = body.get("status")
    paid, delivered, refunded = (body.get(k) for k in ("paid", "delivered", "refunded"))
    if (type(status) is not str or status not in STATUSES
            or any(type(v) is not bool for v in (paid, delivered, refunded))
            or (delivered or refunded) and not paid
            or delivered and refunded
            or status in {"paid", "delivered", "refund_pending", "refund_confirmed", "refund_failed"} and not paid
            or status in {"requested", "confirming", "failed"} and (paid or delivered or refunded)):
        raise ValueError("inconsistent signed receipt")
    if paid and not HASH.fullmatch(body.get("txHash") or ""):
        raise ValueError("paid without transaction reference")
    if delivered and (status != "delivered" or not HASH.fullmatch(body.get("resultHash") or "")):
        raise ValueError("delivered without result evidence")
    if status == "delivered" and not delivered:
        raise ValueError("delivery status conflicts with flag")
    refund = body.get("refund")
    refund_status = "UNKNOWN"
    if refunded:
        if (status != "refund_confirmed" or type(refund) is not dict
                or refund.get("status") != "refund_confirmed"
                or not HASH.fullmatch(body.get("refundTxHash") or "")
                or refund.get("txHash") != body.get("refundTxHash")):
            raise ValueError("refund without matching confirmation evidence")
        refund_status = "REFUNDED"
    elif status == "refund_confirmed":
        raise ValueError("refund status conflicts with flag")
    elif status in {"refund_pending", "refund_failed"}:
        if type(refund) is not dict or refund.get("status") != status or not paid:
            raise ValueError("inconsistent refund status")
        refund_status = status.upper()

    # Keep the provider fingerprint separate from Heldstate's own fingerprint.
    # The local mapping would be persisted before dispatch in a real host.
    return {"signature": "VERIFIED", "source": "Watchkeeper signed devnet assertion",
            "payment": "PAID" if paid else "UNKNOWN",
            "delivery": "DELIVERED" if delivered else "UNKNOWN",
            "refund": refund_status, "provider_status": status,
            "source_revision": None, "retry_authorized": False}


def compare(expected, receipt):
    projected = verify_and_project(receipt, expected)
    tenant, action = uuid4(), uuid4()
    # Local mapping: external fingerprint and local immutable logical action,
    # not a claim that the two fingerprint algorithms are equivalent.
    local_intent = hashlib.sha256(canonical({
        "network": "devnet", "requestId": expected.request_id,
        "provider_fingerprint": expected.fingerprint, "wallet": expected.wallet,
        "provider": expected.provider, "amount": expected.amount, "asset": expected.asset,
    })).hexdigest()
    mapping = (ActionLedger.key(tenant, action), local_intent)
    with SQLiteEvidenceStore() as store:
        ledger = ActionLedger(store)
        # No genuine local invocation, independent chain read, or monotonic
        # source revision exists. Do not fabricate any of them to get LANDED
        # or PAID in the ledger. Inspect the public redacted diagnostic export.
        timeline = ledger.timeline(tenant, action).to_dict()
    return {"request_id": expected.request_id, "mapped": bool(all(mapping)),
            "signed_receipt": projected,
            "ledger_admission": "HELD_MISSING_SOURCE_REVISION_AND_HOST_EVIDENCE",
            "ledger": {"payment": timeline["payment"], "destination": timeline["destination"],
                       "notification": timeline["notification"], "attempts": len(timeline["attempts"])},
            "external_writes": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts-dir", type=Path,
                        help="directory of saved public devnet JSON receipts (no network)")
    args = parser.parse_args()
    for expected in EXAMPLES:
        if args.receipts_dir is None:
            receipt = fetch(expected)
        else:
            with (args.receipts_dir / (expected.request_id + ".json")).open("rb") as file:
                receipt = parse_receipt(file.read(MAX_BYTES + 1))
        print(json.dumps(compare(expected, receipt), sort_keys=True))


if __name__ == "__main__":
    main()
