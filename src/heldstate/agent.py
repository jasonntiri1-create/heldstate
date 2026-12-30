"""Host-bound adapter for synchronous MCP tools and workflow nodes.

This layer does not authorize operations. Authenticate callers and persist the
tenant-scoped action ID, approved arguments and destination in the host first.
"""
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable
from uuid import uuid4

from .retry_guard import ReconciliationRequired, RetryDecision
from .shadow import SQLiteEvidenceStore
from .tool import WriteTool


class AgentWrite:
    """Return a delivery decision, never a provider's unverified success text.

    One adapter binds one destination/operation type and its trusted write and
    readback functions. The host supplies a stable logical action ID, not an
    agent-generated tool-call ID. Each actual invocation gets a fresh attempt ID.
    All guarded invocations must use one persistent local database.
    """

    def __init__(self, path: str | Path, destination: str, write: Callable[..., Any],
                 *, readback: Callable[..., Any] | None = None, guard: bool = False):
        if type(guard) is not bool:
            raise TypeError("guard must be a boolean")
        if not isinstance(destination, str) or not destination.strip():
            raise ValueError("destination must identify the write boundary")
        if guard and not callable(readback):
            raise ValueError("guard requires an explicit authoritative readback")
        if str(path) in ("", ":memory:"):
            raise ValueError("a persistent local database path is required")
        self.path = Path(path).resolve()
        self.destination = destination
        self.write = write
        self.readback = readback
        self.guard = guard

    def _canonical(self, action_id: str, arguments: dict[str, Any]) -> str:
        if not isinstance(action_id, str) or not action_id.strip():
            raise ValueError("a stable host-owned action ID is required")
        if not isinstance(arguments, dict):
            raise TypeError("arguments must be a canonical JSON object")
        # JSON-only host input; reject non-string keys and types that JSON
        # would silently coerce (tuples, arbitrary objects, etc.).
        def validate(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if type(key) is not str:
                        raise TypeError("JSON keys must be strings")
                    validate(item)
            elif isinstance(value, list):
                for item in value:
                    validate(item)
            elif type(value) not in (str, int, float, bool, type(None)):
                raise TypeError("canonical JSON values required")
        validate(arguments)
        canonical = json.dumps([self.destination, arguments], sort_keys=True,
                               separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return canonical

    def _tool(self, store, action_id, write):
        readback = (lambda prior: self.readback(action_id, prior)) if self.readback else None
        return WriteTool(store, write, readback=readback, guard=self.guard)

    def decide(self, action_id: str, arguments: dict[str, Any]) -> RetryDecision:
        """Inspect existing attempts; never dispatch. Keep UNKNOWN on missing proof."""
        canonical = self._canonical(action_id, arguments)
        fingerprint = sha256(canonical.encode('utf-8')).hexdigest()
        try:
            with SQLiteEvidenceStore(self.path) as store:
                return self._tool(store, action_id, lambda: None).decide(
                    action_id, intent_fingerprint=fingerprint)
        except sqlite3.Error:
            return RetryDecision(action_id, "UNKNOWN", "evidence store unavailable", "RECONCILE")

    def invoke(self, action_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke once through Heldstate and return an explicit delivery envelope.

        Observe-only never blocks a write on an evidence-store error and does
        not authorize retries. In guard mode, missing/ambiguous delivery proof
        remains UNKNOWN. SAFE_TO_RETRY is a snapshot, never permission to call
        the provider directly. A new invocation rechecks via the same guard.
        """
        canonical = self._canonical(action_id, arguments)
        fingerprint = sha256(canonical.encode('utf-8')).hexdigest()
        attempt_id = str(uuid4())
        # Freeze the actual payload from the canonical JSON representation: no
        # mutable nested data can drift between hashing and dispatch.
        frozen = json.loads(canonical)[1]

        def send():
            return self.write(action_id, attempt_id, frozen)

        def unavailable_before_dispatch():
            # Preserve observe-only dispatch if storage initialization fails.
            # This helper must never be used after invoke() has been entered.
            if not self.guard:
                try:
                    send()
                except (TimeoutError, ConnectionError):
                    pass
            return asdict(RetryDecision(action_id, "UNKNOWN", "evidence store unavailable", "RECONCILE"))

        try:
            store = SQLiteEvidenceStore(self.path)
        except sqlite3.Error:
            return unavailable_before_dispatch()

        with store:
            try:
                tool = self._tool(store, action_id, send)
            except sqlite3.Error:
                return unavailable_before_dispatch()
            try:
                tool.invoke(action_id, attempt_id, intent_fingerprint=fingerprint)
            except (TimeoutError, ConnectionError):
                # The destination might have committed. No direct retry.
                pass
            except ReconciliationRequired:
                # Do not turn a guard refusal into permission to dispatch.
                pass
            try:
                outcome = asdict(tool.decide(action_id, intent_fingerprint=fingerprint))
            except (sqlite3.Error, ReconciliationRequired):
                # The provider may have committed. Never invoke send here.
                return asdict(RetryDecision(action_id, "UNKNOWN", "verification unavailable", "RECONCILE"))
            if not self.guard:
                # Advisory evidence only; never advertise retry permission.
                try:
                    outcome["observed_state"] = tool.check(action_id).state
                except sqlite3.Error:
                    outcome["observed_state"] = "UNKNOWN"
            return outcome
