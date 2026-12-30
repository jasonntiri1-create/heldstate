"""One trusted workflow node using LangGraph's StateGraph, no LLM/key needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import TypedDict
from uuid import uuid4

from heldstate.agent import AgentWrite
from heldstate.shadow import Evidence
from langgraph.graph import END, START, StateGraph


class InvoiceState(TypedDict):
    action_id: str
    amount_cents: int
    outcome: dict


def build_graph(adapter: AgentWrite):
    def submit(state: InvoiceState):
        return {"outcome": adapter.invoke(state["action_id"],
                                          {"amount_cents": state["amount_cents"]})}

    graph = StateGraph(InvoiceState)
    graph.add_node("submit", submit)
    graph.add_edge(START, "submit")
    graph.add_edge("submit", END)
    return graph.compile()


def main():
    # Trusted host persists the operation ID and authorized amount before
    # invoking the graph; never let a model mint/replace these fields on retry.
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

    with TemporaryDirectory() as directory:
        adapter = AgentWrite(Path(directory) / "demo.db", "mock/create_invoice",
                             write, readback=readback, guard=True)
        graph = build_graph(adapter)
        state = {"action_id": action_id, "amount_cents": 75000}
        print(graph.invoke(state)["outcome"])
        print(graph.invoke(state)["outcome"])


if __name__ == "__main__":
    main()
