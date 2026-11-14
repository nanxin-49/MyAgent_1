"""CartCare MCP server (official MCP SDK, stdio transport).

Exposes the same tools the Agent uses. Risk levels are preserved in each tool's
description; Policy, ownership and approval stay in the app, so a write tool can
only ever return `awaiting_approval` or a Policy decision — never bypass it.
"""
from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from cartcare_mcp.bridge import call_tool

mcp = FastMCP("cartcare")


def _result(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return call_tool(tool, args)


@mcp.tool()
def get_order(order_id: str) -> dict[str, Any]:
    """Read one order the configured customer owns. Risk: read."""
    return _result("get_order", {"order_id": order_id})


@mcp.tool()
def get_shipment(order_id: str) -> dict[str, Any]:
    """Read the shipment for one owned order. Risk: read."""
    return _result("get_shipment", {"order_id": order_id})


@mcp.tool()
def get_product(product_id: str) -> dict[str, Any]:
    """Read product information. Risk: read."""
    return _result("get_product", {"product_id": product_id})


@mcp.tool()
def check_inventory(product_id: str) -> dict[str, Any]:
    """Read current stock for a product. Risk: read."""
    return _result("check_inventory", {"product_id": product_id})


@mcp.tool()
def get_refund_status(order_id: str) -> dict[str, Any]:
    """Read existing refund records for one owned order. Risk: read."""
    return _result("get_refund_status", {"order_id": order_id})


@mcp.tool()
def search_knowledge_base(query: str, top_k: int = 5) -> dict[str, Any]:
    """Search policy/FAQ knowledge; returns citations and retrieval status. Risk: read."""
    return _result("search_knowledge_base", {"query": query, "top_k": top_k})


@mcp.tool()
def request_refund(order_id: str, amount: float | None = None,
                   idempotency_key: str | None = None) -> dict[str, Any]:
    """Request a refund. Risk: dangerous. Always goes through Policy/HITL: the result is a
    receipt (completed / awaiting_approval / rejected / failed), never a promise of money."""
    args: dict[str, Any] = {"order_id": order_id}
    if amount is not None:
        args["amount"] = amount
    if idempotency_key:
        args["idempotency_key"] = idempotency_key
    return _result("request_refund", args)


@mcp.tool()
def request_cancel_order(order_id: str, idempotency_key: str | None = None) -> dict[str, Any]:
    """Request a cancellation. Risk: dangerous. Policy decides; approval may be required."""
    args: dict[str, Any] = {"order_id": order_id}
    if idempotency_key:
        args["idempotency_key"] = idempotency_key
    return _result("request_cancel_order", args)


@mcp.tool()
def request_handoff(reason_code: str) -> dict[str, Any]:
    """Create a simulated human-handoff record. Risk: dangerous (creates a record).
    reason_code must be explicit_request / complex_complaint / business_dependency_failure."""
    return _result("request_handoff", {"reason_code": reason_code})


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
