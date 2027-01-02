from copy import deepcopy
from uuid import uuid4

import pytest

from heldstate.adapters.stripe import StripeRefundAdapter, _StripeTestTransport


ARGS = {"payment_intent": "pi_test", "amount": 500, "currency": "usd"}
ACCOUNT = "acct_test"


class StripeFixture:
    def __init__(self):
        self.rows = []
        self.posts = []
        self.calls = []
        self.visible = True
        self.more = False
        self.split = False
        self.account = ACCOUNT
        self.mode = False
        self.status = "succeeded"
        self.read_error = False

    def __call__(self, method, path, params, key):
        self.calls.append((method, path, deepcopy(params), key))
        if method == "GET":
            assert key is None
        if path == "/v1/account":
            return {"object": "account", "id": self.account}
        if path == "/v1/payment_intents/pi_test":
            return {"object": "payment_intent", "id": "pi_test", "livemode": self.mode,
                    "status": "succeeded", "currency": "usd"}
        if method == "POST":
            self.posts.append((deepcopy(params), key))
            # Model Stripe's native key + exact-parameters contract.
            if len(self.posts) > 1:
                prior, prior_key = self.posts[0]
                if key == prior_key:
                    if params != prior:
                        raise ConnectionError("fixture idempotency conflict")
                    raise TimeoutError("cached response also disappears")
            self.rows.append({"object": "refund", "id": f"re_fixture{len(self.rows)+1}",
                              "payment_intent": params["payment_intent"],
                              "amount": params["amount"], "status": self.status,
                              "currency": "usd", "metadata": {
                                  k[9:-1]: v for k, v in params.items()
                                  if k.startswith("metadata[")}})
            raise TimeoutError("fixture commit then lost response")
        if self.read_error:
            raise ConnectionError("read unavailable")
        if path == "/v1/refunds":
            rows = deepcopy(self.rows) if self.visible else []
            if self.split:
                if params.get("starting_after"):
                    assert params["starting_after"] == rows[0]["id"]
                    rows = rows[1:]
                    more = self.more
                else:
                    rows = rows[:1]
                    more = True
            else:
                more = self.more
            return {"object": "list", "data": rows, "has_more": more}
        if path.startswith("/v1/refunds/"):
            return deepcopy(next(row for row in self.rows if row["id"] == path.rsplit("/", 1)[1]))
        pytest.fail("unexpected fixture request")


def adapter(tmp_path, provider, *, guard=True, max_pages=8):
    return StripeRefundAdapter(tmp_path / "refund.db", account_id=ACCOUNT,
                               request=provider, guard=guard, max_pages=max_pages)


def test_recover_lost_response_and_restart(tmp_path):
    provider = StripeFixture()
    provider.visible = False
    operation = uuid4()
    wrapped = adapter(tmp_path, provider)
    assert wrapped.refund(operation, **ARGS)["status"] == "UNKNOWN"
    assert wrapped.refund(operation, **ARGS)["status"] == "UNKNOWN"
    assert len(provider.posts) == 1
    provider.visible = True
    restarted = adapter(tmp_path, provider)
    decision = restarted.reconcile(operation, **ARGS)
    assert decision["status"] == "CONFIRMED"
    assert decision["receipt"]["delivery_id"] == "re_fixture1"
    assert restarted.refund(operation, **ARGS)["status"] == "CONFIRMED"
    assert restarted.refund(operation, **{**ARGS, "amount": 600})["status"] == "UNKNOWN"
    assert len(provider.posts) == 1


def test_observe_default_is_advisory_and_stable_idempotency_key(tmp_path):
    provider = StripeFixture()
    wrapped = StripeRefundAdapter(tmp_path / "refund.db", account_id=ACCOUNT, request=provider)
    operation = uuid4()
    first = wrapped.refund(operation, **ARGS)
    assert first["status"] == "UNKNOWN" and first["observed_state"] == "LANDED"
    second = wrapped.refund(operation, **ARGS)
    assert second["status"] == "UNKNOWN" and second["receipt"] is None
    assert len(provider.posts) == 2
    assert provider.posts[0][1] == provider.posts[1][1]
    assert provider.posts[0][0]["metadata[heldstate_attempt]"] != provider.posts[1][0]["metadata[heldstate_attempt]"]
    assert len(provider.rows) == 1


@pytest.mark.parametrize("mutation", ["wrong_amount", "wrong_currency", "wrong_attempt",
    "wrong_intent", "wrong_operation", "other_pi", "pending", "failed", "cancelled",
    "duplicate", "partial", "error", "explicit_live"])
def test_ambiguous_or_mismatched_readback_never_confirms_or_resends(tmp_path, mutation):
    provider = StripeFixture()
    provider.visible = False
    operation = uuid4()
    wrapped = adapter(tmp_path, provider)
    assert wrapped.refund(operation, **ARGS)["status"] == "UNKNOWN"
    provider.visible = True
    row = provider.rows[0]
    if mutation == "wrong_amount":
        row["amount"] += 1
    elif mutation == "wrong_currency":
        row["currency"] = "gbp"
    elif mutation == "wrong_attempt":
        row["metadata"]["heldstate_attempt"] = "foreign"
    elif mutation == "wrong_intent":
        row["metadata"]["heldstate_intent"] = "foreign"
    elif mutation == "wrong_operation":
        row["metadata"]["heldstate_operation"] = "foreign"
    elif mutation == "other_pi":
        row["payment_intent"] = "pi_other"
    elif mutation in {"pending", "failed", "cancelled"}:
        row["status"] = mutation
    elif mutation == "duplicate":
        provider.rows.append(dict(deepcopy(row), id="re_duplicate"))
    elif mutation == "partial":
        provider.more = True
    elif mutation == "error":
        provider.read_error = True
    elif mutation == "explicit_live":
        row["livemode"] = True
    assert wrapped.reconcile(operation, **ARGS)["status"] == "UNKNOWN"
    assert wrapped.refund(operation, **ARGS)["status"] == "UNKNOWN"
    assert len(provider.posts) == 1


def test_complete_pagination_requires_every_page(tmp_path):
    provider = StripeFixture()
    operation = uuid4()
    provider.visible = False
    wrapped = adapter(tmp_path, provider)
    wrapped.refund(operation, **ARGS)
    unrelated = dict(deepcopy(provider.rows[0]), id="re_other", metadata={})
    provider.rows.insert(0, unrelated)
    provider.visible = True
    provider.split = True
    limited = adapter(tmp_path, provider, max_pages=1)
    assert limited.reconcile(operation, **ARGS)["status"] == "UNKNOWN"
    assert wrapped.reconcile(operation, **ARGS)["status"] == "CONFIRMED"
    assert len(provider.posts) == 1


def test_fresh_unavailable_readback_does_not_reuse_prior_confirmation(tmp_path):
    provider = StripeFixture()
    operation = uuid4()
    wrapped = adapter(tmp_path, provider)
    assert wrapped.refund(operation, **ARGS)["status"] == "CONFIRMED"
    provider.read_error = True
    assert wrapped.reconcile(operation, **ARGS)["status"] == "UNKNOWN"
    assert wrapped.refund(operation, **ARGS)["status"] == "UNKNOWN"
    assert len(provider.posts) == 1


@pytest.mark.parametrize("invalid_scope", ["account", "live_payment"])
def test_preflight_blocks_wrong_scope_before_post(tmp_path, invalid_scope):
    provider = StripeFixture()
    if invalid_scope == "account":
        provider.account = "acct_other"
    else:
        provider.mode = True
    result = adapter(tmp_path, provider).refund(uuid4(), **ARGS)
    assert result["status"] == "UNKNOWN"
    assert provider.posts == []


def test_reconcile_new_operation_never_posts_and_no_live_key(tmp_path):
    provider = StripeFixture()
    assert adapter(tmp_path, provider).reconcile(uuid4(), **ARGS)["status"] == "UNKNOWN"
    assert provider.calls == []
    with pytest.raises(ValueError):
        _StripeTestTransport("sk_live_fake_example")


def test_same_arguments_distinct_approved_operations_not_conflated(tmp_path):
    provider = StripeFixture()
    wrapped = adapter(tmp_path, provider)
    assert wrapped.refund(uuid4(), **ARGS)["status"] == "CONFIRMED"
    assert wrapped.refund(uuid4(), **ARGS)["status"] == "CONFIRMED"
    assert len(provider.rows) == 2
    assert provider.posts[0][1] != provider.posts[1][1]


def test_mcp_stdio_offline_entrypoint():
    pytest.importorskip("mcp")
    import asyncio
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "examples.stripe_refund_mcp"])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                first = await session.call_tool("refund_approved_payment", {})
                second = await session.call_tool("refund_approved_payment", {})
                checked = await session.call_tool("reconcile_approved_refund", {})
                assert not first.isError and not second.isError and not checked.isError
                assert first.structuredContent["status"] == "CONFIRMED"
                assert second.structuredContent["receipt"]["delivery_id"] == first.structuredContent["receipt"]["delivery_id"]
                assert checked.structuredContent["receipt"]["delivery_id"] == "re_fixture1"
    asyncio.run(run())


def test_langgraph_offline_entrypoint(tmp_path):
    pytest.importorskip("langgraph")
    pytest.importorskip("mcp")
    from examples.stripe_refund_langgraph import build_graph
    provider = StripeFixture()
    graph = build_graph(adapter(tmp_path, provider), str(uuid4()), ARGS)
    assert graph.invoke({})["outcome"]["status"] == "CONFIRMED"
    assert graph.invoke({})["outcome"]["receipt"]["delivery_id"] == "re_fixture1"
    assert len(provider.posts) == 1



def test_observe_delayed_readback_never_authorizes_redispatch(tmp_path):
    provider = StripeFixture()
    provider.visible = False
    action = uuid4()
    wrapped = adapter(tmp_path, provider, guard=False)
    assert wrapped.refund(action, **ARGS)["observed_state"] == "UNKNOWN"
    provider.visible = True
    decision = wrapped.reconcile(action, **ARGS)
    assert decision["status"] == "UNKNOWN" and decision["observed_state"] == "LANDED"
    assert decision["receipt"] is None and len(provider.posts) == 1



def test_fixed_https_transport_no_redirect_or_retry(monkeypatch):
    calls = []

    class Response:
        status = 200
        def read(self, _):
            return b'{"object":"refund","id":"re_fixture"}'

    class Connection:
        def __init__(self, host, timeout):
            assert host == "api.stripe.com"
            assert timeout == 10
        def request(self, method, path, body, headers):
            calls.append((method, path, body, headers))
        def getresponse(self):
            return Response()
        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", Connection)
    client = _StripeTestTransport("rk_test_fixture")
    assert client("POST", "/v1/refunds", {"amount": 500}, "key")["id"] == "re_fixture"
    assert calls[0][3]["Idempotency-Key"] == "key"
    assert calls[0][2] == "amount=500"
    client("GET", "/v1/refunds", {"limit": 100}, None)
    assert calls[1][1] == "/v1/refunds?limit=100" and calls[1][2] is None
    assert "Idempotency-Key" not in calls[1][3]
    Response.status = 307
    with pytest.raises(ConnectionError):
        client("POST", "/v1/refunds", {"amount": 500}, "key")
    assert len(calls) == 3
