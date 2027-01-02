"""Customer-hosted Stripe refund integration preview (test mode only)."""
from __future__ import annotations

import base64
from dataclasses import asdict
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
from time import time
from typing import Any, Callable
from urllib.parse import urlencode
from uuid import UUID, uuid4

from ..agent import AgentWrite
from ..shadow import Evidence, SQLiteEvidenceStore
from ..tool import WriteTool


class StripeReadbackUnavailable(RuntimeError):
    """No fresh, unique authoritative proof; don't dispatch another refund."""


class _StripeTestTransport:
    """Fixed HTTPS origin, no redirects or automatic retries, test keys only."""

    def __init__(self, key: str, *, timeout: float = 10):
        if not re.fullmatch(r"(?:sk|rk)_test_[A-Za-z0-9_]+", key):
            raise ValueError("a Stripe test-mode secret or restricted key is required")
        self._authorization = "Basic " + base64.b64encode((key + ":").encode()).decode()
        self._timeout = timeout

    def __call__(self, method: str, path: str, params: dict, key: str | None) -> dict:
        if method not in {"GET", "POST"} or (method == "POST" and path != "/v1/refunds"):
            raise ValueError("unsupported Stripe operation")
        headers = {"Authorization": self._authorization, "Content-Type": "application/x-www-form-urlencoded"}
        if key is not None:
            headers["Idempotency-Key"] = key
        body = urlencode(params)
        if method == "GET":
            path += "?" + body if body else ""
            body = None
        connection = http.client.HTTPSConnection("api.stripe.com", timeout=self._timeout)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            # Treat all non-success/oversized/unparseable responses as ambiguous.
            # Do not log Stripe payloads, which can contain sensitive data.
            if not 200 <= response.status < 300:
                raise ConnectionError("Stripe test API response not verified")
            raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ConnectionError("Stripe test API response exceeded limit")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ConnectionError("Stripe test API returned an invalid object")
            return result
        except (OSError, http.client.HTTPException, ValueError):
            raise ConnectionError("Stripe test API response not verified") from None
        finally:
            connection.close()


def _digest(*values: object) -> str:
    return sha256(json.dumps(values, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _require(condition: bool) -> None:
    if not condition:
        raise StripeReadbackUnavailable("Stripe refund proof unavailable or ambiguous")


class StripeRefundAdapter:
    """Narrow direct-account test-mode refund via the existing AgentWrite core.

    Use a host-owned UUID per authorized business refund, not an LLM tool-call
    ID; never reuse it for changed arguments. One retained evidence DB per
    scope, no independent writers or marker editors. Explicit guard=True is
    required for Heldstate dispatch enforcement; observe-only never grants retry
    permission. The optional request callable is a trusted host/fixture boundary:
    it must behave like the fixed-origin authenticated transport, with no
    automatic retries. This is not a live-money or Stripe Connect integration.
    """

    def __init__(self, path: str | Path, *, account_id: str, request: Callable,
                 guard: bool = False, max_pages: int = 8):
        if not isinstance(account_id, str) or not re.fullmatch(r"acct_[A-Za-z0-9]+", account_id):
            raise ValueError("an expected direct Stripe account ID is required")
        if not callable(request) or type(guard) is not bool:
            raise TypeError("trusted request callable and boolean guard required")
        if type(max_pages) is not int or not 1 <= max_pages <= 20:
            raise ValueError("max_pages must be between 1 and 20")
        if str(path) in ("", ":memory:"):
            raise ValueError("persistent evidence DB path required")
        self.path = Path(path).resolve()
        self.account_id = account_id
        self.request = request
        self.guard = guard
        self.max_pages = max_pages

    @classmethod
    def from_config(cls, *, guard: bool = False) -> StripeRefundAdapter:
        """Explicit local config. Accept test keys only, never a live Stripe key."""
        return cls(os.environ["HELDSTATE_STRIPE_EVIDENCE_DB"],
                   account_id=os.environ["HELDSTATE_STRIPE_ACCOUNT"],
                   request=_StripeTestTransport(os.environ["HELDSTATE_STRIPE_SECRET_KEY"]),
                   guard=guard)

    def _scope(self, payment_intent: str, currency: str) -> None:
        account = self.request("GET", "/v1/account", {}, None)
        _require(account.get("object") == "account" and account.get("id") == self.account_id)
        intent = self.request("GET", f"/v1/payment_intents/{payment_intent}", {}, None)
        _require(intent.get("object") == "payment_intent"
                 and intent.get("id") == payment_intent
                 and intent.get("livemode") is False
                 and intent.get("currency") == currency
                 and intent.get("status") == "succeeded")

    def _bind(self, operation_id: str | UUID, payment_intent: str, amount: int,
              currency: str) -> tuple[AgentWrite, str, dict]:
        if not isinstance(operation_id, (str, UUID)):
            raise ValueError("host-owned UUID operation ID required")
        op = UUID(str(operation_id))
        if op.int == 0:
            raise ValueError("nonzero operation UUID required")
        if not isinstance(payment_intent, str) or not re.fullmatch(r"pi_[A-Za-z0-9]+", payment_intent):
            raise ValueError("expected a Stripe PaymentIntent ID")
        if type(amount) is not int or not 1 <= amount <= 99_999_999:
            raise ValueError("positive refund amount in minor units required")
        if not isinstance(currency, str) or not re.fullmatch(r"[a-z]{3}", currency):
            raise ValueError("lowercase currency required")
        action_id = _digest("heldstate.stripe.refund.v1", self.account_id, str(op))
        args = {"payment_intent": payment_intent, "amount": amount, "currency": currency}
        intent_marker = _digest(self.account_id, payment_intent, amount, currency)

        def write(action: str, attempt: str, frozen: dict):
            # Test mode + expected direct account + currency checked before POST.
            # Guard mode only dispatches one attempt because readback never
            # emits conclusive negative evidence. Observe mode can issue later
            # POSTs; a new attempt marker changes parameters while the native
            # key stays unchanged. Stripe can reject that conflict. Never
            # silently generate another key.
            try:
                self._scope(frozen["payment_intent"], frozen["currency"])
            except (StripeReadbackUnavailable, ConnectionError, TimeoutError):
                raise ConnectionError("Stripe test account/payment not verified") from None
            params = {"payment_intent": frozen["payment_intent"], "amount": frozen["amount"],
                      "metadata[heldstate_operation]": action,
                      "metadata[heldstate_intent]": intent_marker,
                      "metadata[heldstate_attempt]": attempt}
            return self.request("POST", "/v1/refunds", params, "heldstate-v1-" + action)

        def readback(action: str, attempts: tuple[str, ...]):
            # No terminal negative proof: a Stripe list showing no refund, or
            # any ambiguous/non-succeeded response, never permits redispatch.
            # Exact attempt correlation is required even for advisory readback.
            # Only guard mode may authorize a CONFIRMED envelope.
            if not attempts:
                raise StripeReadbackUnavailable("no recorded Stripe attempt")
            self._scope(payment_intent, currency)
            cursor = None
            seen: set[str] = set()
            matches: list[dict] = []
            for _ in range(self.max_pages):
                params = {"payment_intent": payment_intent, "limit": 100}
                if cursor is not None:
                    params["starting_after"] = cursor
                page = self.request("GET", "/v1/refunds", params, None)
                rows = page.get("data")
                more = page.get("has_more")
                _require(page.get("object") == "list" and isinstance(rows, list)
                         and len(rows) <= 100 and type(more) is bool)
                for row in rows:
                    _require(isinstance(row, dict) and row.get("object") == "refund"
                             and row.get("payment_intent") == payment_intent
                             and isinstance(row.get("id"), str)
                             and bool(re.fullmatch(r"re_[A-Za-z0-9]+", row["id"]))
                             and row["id"] not in seen)
                    seen.add(row["id"])
                    metadata = row.get("metadata")
                    _require(metadata is None or isinstance(metadata, dict))
                    if isinstance(metadata, dict) and metadata.get("heldstate_operation") == action:
                        matches.append(row)
                if not more:
                    break
                _require(bool(rows))
                cursor = rows[-1]["id"]
            else:
                raise StripeReadbackUnavailable("Stripe refund pagination incomplete")
            _require(len(matches) == 1)
            match = matches[0]
            # A fresh exact-ID retrieval is independent of the write response.
            attempt = match["metadata"].get("heldstate_attempt")
            _require(isinstance(attempt, str) and attempt in attempts)
            if self.guard:
                _require(len(attempts) == 1)
            row = self.request("GET", f"/v1/refunds/{match['id']}", {}, None)
            for candidate in (match, row):
                metadata = candidate.get("metadata")
                _require(candidate.get("object") == "refund"
                         and candidate.get("id") == match["id"]
                         and candidate.get("payment_intent") == payment_intent
                         and type(candidate.get("amount")) is int and candidate["amount"] == amount
                         and candidate.get("currency") == currency
                         and candidate.get("status") == "succeeded"
                         and candidate.get("livemode", False) is False
                         and isinstance(metadata, dict)
                         and metadata.get("heldstate_operation") == action
                         and metadata.get("heldstate_intent") == intent_marker
                         and metadata.get("heldstate_attempt") == attempt)
            # Fresh provider readback was just verified. Keep one durable first
            # observation per receipt instead of appending a row on every poll.
            # Concurrent first reads can still append distinct observations.
            with SQLiteEvidenceStore(self.path) as store:
                for existing in store.evidence_for(action):
                    if (existing.attempt_id == attempt and existing.source == "destination"
                            and existing.signal == "landed" and existing.reliable
                            and existing.correlation == "action_and_attempt"
                            and existing.delivery_id == match["id"]
                            and not existing.retrospective and existing.observed_as_of is not None):
                        return [existing]
            # New observation, not a replay of the POST reply; no provider
            # timestamps are used as evidence-observation time.
            return [Evidence(str(uuid4()), action, attempt, "destination", "landed",
                             delivery_id=match["id"], reliable=True, observed_as_of=time())]

        adapter = AgentWrite(self.path, f"stripe.test.refund:{self.account_id}", write,
                             readback=readback, guard=self.guard)
        return adapter, action_id, args

    def refund(self, operation_id: str | UUID, *, payment_intent: str,
               amount: int, currency: str) -> dict[str, Any]:
        """Return Heldstate's delivery envelope, not the POST response."""
        adapter, action, args = self._bind(operation_id, payment_intent, amount, currency)
        return adapter.invoke(action, args)

    def reconcile(self, operation_id: str | UUID, *, payment_intent: str,
                  amount: int, currency: str) -> dict[str, Any]:
        """Read-only decision; never call POST, even if the DB is new."""
        adapter, action, args = self._bind(operation_id, payment_intent, amount, currency)
        decision = asdict(adapter.decide(action, args))
        if not self.guard:
            # No guard decision can be upgraded in observe-only mode. Offer
            # delayed readback as an explicitly advisory observation.
            try:
                with SQLiteEvidenceStore(self.path) as store:
                    tool = WriteTool(store, lambda: None,
                                     readback=lambda prior: adapter.readback(action, prior))
                    decision["observed_state"] = tool.check(action).state
            except sqlite3.Error:
                decision["observed_state"] = "UNKNOWN"
        return decision
