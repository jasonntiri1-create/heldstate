from uuid import uuid4
from time import time
import pytest

from heldstate.agent import AgentWrite
from heldstate.shadow import Evidence

KEY = "tenant/operation"
ARGS = {"amount_cents": 75000}


def fixture(path, *, guard=True):
    calls = []
    proof = []
    def write(action_id, attempt_id, args):
        calls.append((action_id, attempt_id, args))
        raise TimeoutError("lost reply")
    def readback(action_id, attempts):
        return proof
    return AgentWrite(path, "invoice:create", write, readback=readback, guard=guard), calls, proof


def test_hold_recovery_restart_and_changed_intent(tmp_path):
    path = tmp_path / "db"
    adapter, calls, proof = fixture(path)
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 1
    proof.append(Evidence(str(uuid4()), KEY, calls[0][1], "destination", "landed",
                          delivery_id="invoice-1", reliable=True, observed_as_of=time()))
    recovered = AgentWrite(path, "invoice:create", pytest.fail, readback=adapter.readback, guard=True)
    assert recovered.decide(KEY, ARGS).status == "CONFIRMED"
    result = recovered.invoke(KEY, ARGS)
    assert result["status"] == "CONFIRMED"
    assert result["receipt"]["delivery_id"] == "invoice-1"
    assert recovered.invoke(KEY, {"amount_cents": 1})["status"] == "UNKNOWN"
    assert len(calls) == 1


def test_observe_default_and_store_failure(tmp_path):
    calls = []
    def write(*args):
        calls.append(args)
        return "not independently verified"
    adapter = AgentWrite(tmp_path / "observe.db", "invoice:create", write)
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 2 and calls[0][1] != calls[1][1]
    broken = tmp_path / "nonexistent" / "db"
    assert AgentWrite(broken, "invoice:create", write).invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 3
    assert AgentWrite(broken, "invoice:create", write, readback=lambda *_: (),
                      guard=True).invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 3


def test_guard_requires_readback_and_canonical_payload(tmp_path):
    with pytest.raises(ValueError):
        AgentWrite(tmp_path / "db", "invoice", pytest.fail, guard=True)
    with pytest.raises(ValueError):
        AgentWrite(":memory:", "invoice", pytest.fail)
    adapter = AgentWrite(tmp_path / "db", "invoice", pytest.fail)
    with pytest.raises(TypeError):
        adapter.invoke(KEY, {1: "not JSON"})
    with pytest.raises(ValueError):
        adapter.invoke(KEY, {"amount": float("nan")})


def test_langgraph_stategraph_real_entrypoint(tmp_path):
    pytest.importorskip("langgraph")
    from examples.langgraph_write import build_graph
    adapter, calls, proof = fixture(tmp_path / "graph.db")
    graph = build_graph(adapter)
    state = {"action_id": KEY, **ARGS}
    assert graph.invoke(state)["outcome"]["status"] == "UNKNOWN"
    assert graph.invoke(state)["outcome"]["status"] == "UNKNOWN"
    proof.append(Evidence("graph-proof", KEY, calls[0][1], "destination", "landed",
                          reliable=True, delivery_id="graph-invoice", observed_as_of=time()))
    assert graph.invoke(state)["outcome"]["status"] == "CONFIRMED"
    assert graph.invoke({"action_id": KEY, "amount_cents": 1})["outcome"]["status"] == "UNKNOWN"
    assert len(calls) == 1


def test_mcp_real_stdio_client():
    pytest.importorskip("mcp")
    import asyncio
    from pathlib import Path
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        server = StdioServerParameters(command=sys.executable,
                    args=[str(Path(__file__).parents[1] / "examples" / "mcp_write.py")])
        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_invoice"]
                first = await session.call_tool("create_invoice", ARGS)
                second = await session.call_tool("create_invoice", ARGS)
                assert not first.isError and not second.isError
                assert first.structuredContent["status"] == "CONFIRMED"
                assert second.structuredContent["status"] == "CONFIRMED"
                assert first.structuredContent["receipt"]["delivery_id"] == second.structuredContent["receipt"]["delivery_id"]
                changed = await session.call_tool("create_invoice", {"amount_cents": 1})
                assert changed.isError
    asyncio.run(run())

def test_retry_requires_terminal_evidence_and_new_attempt(tmp_path):
    adapter, calls, proof = fixture(tmp_path / "db")
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    proof.append(Evidence("terminal", KEY, calls[0][1], "provider", "not_landed",
                          reliable=True, conclusive=True, observed_as_of=time()))
    assert adapter.decide(KEY, ARGS).status == "SAFE_TO_RETRY"
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 2 and calls[0][1] != calls[1][1]
    assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
    assert len(calls) == 2


def test_observe_only_advisory_readback_never_authorizes_retry(tmp_path):
    adapter, calls, proof = fixture(tmp_path / "observe.db", guard=False)
    adapter.invoke(KEY, ARGS)
    proof.append(Evidence("observe-proof", KEY, calls[0][1], "destination", "landed",
                          reliable=True, delivery_id="original", observed_as_of=time()))
    # Observe mode intentionally permits every original dispatch.
    outcome = adapter.invoke(KEY, ARGS)
    assert outcome["observed_state"] == "LANDED"
    assert outcome["status"] == "UNKNOWN" and outcome["receipt"] is None
    assert len(calls) == 2

def test_constructor_and_post_dispatch_storage_errors(tmp_path, monkeypatch):
    import sqlite3
    from heldstate.tool import WriteTool
    calls = []
    def write(*args):
        calls.append(args)
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("unavailable")
    adapter = AgentWrite(tmp_path / "db", "invoice", write)
    guard = AgentWrite(tmp_path / "guard.db", "invoice", write,
                       readback=lambda *_: (), guard=True)
    with monkeypatch.context() as patch:
        patch.setattr(AgentWrite, "_tool", unavailable)
        assert adapter.invoke(KEY, ARGS)["status"] == "UNKNOWN"
        assert len(calls) == 1
        assert guard.invoke(KEY, ARGS)["status"] == "UNKNOWN"
        assert len(calls) == 1
    with monkeypatch.context() as patch:
        patch.setattr(WriteTool, "decide", unavailable)
        assert guard.invoke(KEY, ARGS)["status"] == "UNKNOWN"
        assert len(calls) == 2
        assert guard.invoke(KEY, ARGS)["status"] == "UNKNOWN"
        assert len(calls) == 2
    with monkeypatch.context() as patch:
        patch.setattr(WriteTool, "check", unavailable)
        outcome = adapter.invoke(KEY, ARGS)
        assert outcome["observed_state"] == "UNKNOWN"
        assert outcome["status"] == "UNKNOWN"
        assert len(calls) == 3
