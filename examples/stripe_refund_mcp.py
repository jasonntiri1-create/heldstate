"""Host-approved Stripe refund MCP demo; offline fixture by default.

python -m examples.stripe_refund_mcp
For an explicitly authorized Stripe *test* payment, use --stripe-test with
the environment configuration in docs/adapters/stripe-refunds.md.
"""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from typing import Any

from heldstate.adapters.stripe import StripeRefundAdapter
from mcp.server.fastmcp import FastMCP


class FixtureStripe:
    """Synthetic API shape; commits once then drops the POST response."""

    def __init__(self):
        self.rows: list[dict] = []
        self.posts = 0

    def __call__(self, method, path, params, key):
        if method == "GET" and path == "/v1/account":
            return {"object": "account", "id": "acct_fixture"}
        if method == "GET" and path == "/v1/payment_intents/pi_fixture":
            return {"object": "payment_intent", "id": "pi_fixture", "livemode": False,
                    "currency": "usd", "status": "succeeded"}
        if method == "POST" and path == "/v1/refunds":
            self.posts += 1
            self.rows.append({
                "object": "refund", "id": f"re_fixture{self.posts}",
                "payment_intent": params["payment_intent"], "amount": params["amount"],
                "currency": "usd", "status": "succeeded",
                "metadata": {k[9:-1]: v for k, v in params.items() if k.startswith("metadata[")},
            })
            raise TimeoutError("synthetic lost POST response")
        if method == "GET" and path == "/v1/refunds":
            return {"object": "list", "has_more": False, "data": list(self.rows)}
        if method == "GET" and path.startswith("/v1/refunds/"):
            return next(row for row in self.rows if row["id"] == path.rsplit("/", 1)[1])
        raise ValueError("unexpected fixture request")


def build_server(adapter: StripeRefundAdapter, operation_id: str, approved: dict) -> FastMCP:
    """Operation ID and write parameters belong to the trusted host, not model."""
    server = FastMCP("Heldstate Stripe test refund preview")
    frozen = dict(approved)

    @server.tool()
    def refund_approved_payment() -> dict[str, Any]:
        """Submit the single host-approved test refund; do not invent success."""
        return adapter.refund(operation_id, **frozen)

    @server.tool()
    def reconcile_approved_refund() -> dict[str, Any]:
        """Inspect the original refund using read-only provider requests."""
        return adapter.reconcile(operation_id, **frozen)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stripe-test", action="store_true")
    parser.add_argument("--operation-id", help="persisted host-approved UUID")
    parser.add_argument("--payment-intent")
    parser.add_argument("--amount", type=int, help="approved refund amount in minor units")
    parser.add_argument("--currency")
    args = parser.parse_args()
    if args.stripe_test:
        if not all((args.operation_id, args.payment_intent, args.amount, args.currency)):
            parser.error("test mode requires operation ID, payment intent, amount, currency")
        adapter = StripeRefundAdapter.from_config(guard=True)
        approved = {"payment_intent": args.payment_intent, "amount": args.amount,
                    "currency": args.currency}
        build_server(adapter, args.operation_id, approved).run(transport="stdio")
    else:
        with TemporaryDirectory() as directory:
            adapter = StripeRefundAdapter(Path(directory) / "refund.db", account_id="acct_fixture",
                                          request=FixtureStripe(), guard=True)
            build_server(adapter, str(uuid4()), {"payment_intent": "pi_fixture", "amount": 500,
                                                "currency": "usd"}).run(transport="stdio")


if __name__ == "__main__":
    main()
