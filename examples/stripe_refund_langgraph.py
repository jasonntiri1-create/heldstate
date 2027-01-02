"""LangGraph with one immutable host-approved Stripe test refund (offline)."""
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict
from uuid import uuid4

from heldstate.adapters.stripe import StripeRefundAdapter
from langgraph.graph import END, START, StateGraph
from examples.stripe_refund_mcp import FixtureStripe


class RefundState(TypedDict, total=False):
    outcome: dict


def build_graph(adapter: StripeRefundAdapter, operation_id: str, approved: dict):
    frozen = dict(approved)

    def submit(_state: RefundState):
        return {"outcome": adapter.refund(operation_id, **frozen)}

    graph = StateGraph(RefundState)
    graph.add_node("refund", submit)
    graph.add_edge(START, "refund")
    graph.add_edge("refund", END)
    return graph.compile()


def main():
    with TemporaryDirectory() as directory:
        provider = FixtureStripe()
        adapter = StripeRefundAdapter(Path(directory) / "refund.db", account_id="acct_fixture",
                                      request=provider, guard=True)
        graph = build_graph(adapter, str(uuid4()),
                            {"payment_intent": "pi_fixture", "amount": 500, "currency": "usd"})
        print(graph.invoke({})["outcome"])
        print(graph.invoke({})["outcome"])
        print("Synthetic provider POST count:", provider.posts)


if __name__ == "__main__":
    main()
