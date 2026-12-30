"""One approved synthetic operation exposed as a real MCP tool.

Run from the repository root: python examples/mcp_write.py
This is a local stdio demo, not a live payment provider.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4
from typing import Any

from heldstate.agent import AgentWrite
from heldstate.shadow import Evidence
from mcp.server.fastmcp import FastMCP


def build_server(adapter: AgentWrite, action_id: str, approved_amount_cents: int) -> FastMCP:
    server = FastMCP("Heldstate example")

    @server.tool()
    def create_invoice(amount_cents: int) -> dict[str, Any]:
        """Submit one pre-approved invoice. Report UNKNOWN if delivery is unverified."""
        if amount_cents != approved_amount_cents:
            raise ValueError('amount differs from host approval')
        return adapter.invoke(action_id, {'amount_cents': amount_cents})

    return server


def main():
    # Real host: authorize and persist this ID and immutable payload first.
    # The model cannot choose action_id; this synthetic server exposes one invoice.
    action_id = "demo/" + str(uuid4())
    destination = {}

    def write(key, attempt, arguments):
        destination[key] = (attempt, "synthetic-invoice-" + str(uuid4()), arguments)
        raise TimeoutError("synthetic lost response")

    def readback(key, attempts):
        record = destination.get(key)
        if record and record[0] in attempts:
            yield Evidence(str(uuid4()), key, record[0], "destination", "landed",
                           delivery_id=record[1], reliable=True, observed_as_of=time())

    # Explicit guard=True only for this known local fixture. Real deployments
    # need authenticated, correlated and time-bounded destination readback.
    with TemporaryDirectory() as directory:
        adapter = AgentWrite(Path(directory) / "demo.db", "mock/create_invoice",
                             write, readback=readback, guard=True)
        build_server(adapter, action_id, 75000).run(transport="stdio")


if __name__ == "__main__":
    main()
