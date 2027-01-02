"""Bounded offline unit checks for the optional read-only example."""
import base64
import importlib.util
from copy import deepcopy
from pathlib import Path
import sys

import pytest

crypto = pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

spec = importlib.util.spec_from_file_location(
    "watchkeeper_x402", Path(__file__).resolve().parents[1] / "examples/watchkeeper_x402.py")
wk = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = wk
spec.loader.exec_module(wk)


@pytest.fixture
def signed():
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()
    expected = wk.EXAMPLES[0]
    body = {"requestId": expected.request_id, "network": "devnet",
            "intent": {"requestId": expected.request_id, "wallet": expected.wallet,
                       "provider": expected.provider, "payloadFingerprint": expected.fingerprint},
            "amount": expected.amount, "asset": expected.asset, "status": "delivered",
            "paid": True, "delivered": True, "refunded": False, "txHash": "a" * 64,
            "resultHash": "b" * 64, "refund": None, "refundTxHash": None}

    def seal(value):
        value = deepcopy(value)
        value.pop("signature", None)
        value["signature"] = {"alg": "Ed25519", "kid": "test-key",
                              "signature": base64.b64encode(key.sign(wk.canonical(value))).decode()}
        return value
    return expected, body, seal, pub


def project(signed, body=None):
    expected, baseline, seal, pub = signed
    return wk.verify_and_project(seal(baseline if body is None else body), expected, pub, "test-key")


def test_delivered(signed):
    result = project(signed)
    assert (result["payment"], result["delivery"], result["refund"]) == ("PAID", "DELIVERED", "UNKNOWN")
    assert result["source_revision"] is None
    assert result["retry_authorized"] is False


def test_refunded_not_delivered(signed):
    _, body, _, _ = signed
    body.update(status="refund_confirmed", delivered=False, refunded=True,
                refundTxHash="c"*64, refund={"status":"refund_confirmed", "txHash":"c"*64})
    result = project(signed, body)
    assert (result["payment"], result["delivery"], result["refund"]) == ("PAID", "UNKNOWN", "REFUNDED")


def test_unknown_outcome(signed):
    _, body, _, _ = signed
    body.update(status="outcome_unknown", delivered=False)
    assert project(signed, body)["delivery"] == "UNKNOWN"


def test_signature_tamper(signed):
    expected, body, seal, pub = signed
    receipt = seal(body)
    receipt["paid"] = False
    with pytest.raises(InvalidSignature):
        wk.verify_and_project(receipt, expected, pub, "test-key")


@pytest.mark.parametrize("field,value", [
    ("requestId", "other"), ("network", "mainnet"), ("amount", "2"),
    ("asset", "OTHER"), ("paid", "true"), ("refunded", True),
    ("txHash", None), ("resultHash", None)])
def test_signed_mismatch_or_inconsistent_receipt(signed, field, value):
    _, body, _, _ = signed
    body[field] = value
    with pytest.raises(ValueError):
        project(signed, body)


@pytest.mark.parametrize("field,value", [
    ("requestId", "different"), ("wallet", "other"), ("provider", "other"),
    ("payloadFingerprint", "d"*64)])
def test_signed_intent_mismatch(signed, field, value):
    _, body, _, _ = signed
    body["intent"][field] = value
    with pytest.raises(ValueError):
        project(signed, body)


def test_untrusted_algorithm_or_key(signed):
    expected, body, seal, pub = signed
    receipt = seal(body)
    receipt["signature"]["alg"] = "none"
    with pytest.raises(ValueError):
        wk.verify_and_project(receipt, expected, pub, "test-key")
    receipt = seal(body)
    receipt["signature"]["kid"] = "different"
    with pytest.raises(ValueError):
        wk.verify_and_project(receipt, expected, pub, "test-key")


@pytest.mark.parametrize("raw", [b'{"paid":true,"paid":false}', b'[]', b'{}' * 32768], ids=["duplicate-key", "array", "oversize"])
def test_reject_invalid_json(raw):
    with pytest.raises(ValueError):
        wk.parse_receipt(raw)


@pytest.mark.parametrize("bad", [{"1": "x"}, {"__proto__": "x"}, {"x": 0.1}, {"x": "é"}], ids=["numeric-key", "prototype-key", "float", "non-ascii"])
def test_reject_ambiguous_canonicalization(bad):
    with pytest.raises(ValueError):
        wk.canonical(bad)


def test_ledger_admission_remains_unknown(signed, monkeypatch):
    expected, body, seal, pub = signed
    authenticate = wk.verify_and_project
    monkeypatch.setattr(wk, "verify_and_project", lambda r, e: authenticate(r, e, pub, "test-key"))
    result = wk.compare(expected, seal(body))
    assert result["signed_receipt"]["delivery"] == "DELIVERED"
    assert result["ledger"]["payment"] == result["ledger"]["destination"] == "UNKNOWN"
    assert result["ledger"]["attempts"] == result["external_writes"] == 0
    assert result["ledger_admission"].startswith("HELD_")
