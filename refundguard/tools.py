"""Tools the agent can call. Each tool is small, typed and side-effect aware.

Every tool that changes money (issue_refund) re-checks the deterministic
decision before acting, so a confused or manipulated LLM cannot pay out
outside the policy.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from . import store
from .policy import REASON_TYPES, Decision, assess_refund, policy_text


@dataclass
class Session:
    customer_id: str
    messages: list = field(default_factory=list)
    last_decision: Optional[Decision] = None
    issued: list = field(default_factory=list)
    tickets: list = field(default_factory=list)

    def conversation_text(self) -> str:
        return "\n".join(f"{m['role']}: {m['content']}" for m in self.messages if isinstance(m.get("content"), str))


TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "list_my_orders",
        "description": "List the signed-in customer's orders (id, item names, delivered days ago).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "lookup_order",
        "description": "Get full details of one of the customer's orders, including item SKUs and prices.",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}},
                       "required": ["order_id"]}}},
    {"type": "function", "function": {
        "name": "get_policy",
        "description": "Get the official Lumen Goods refund policy clauses (R1-R10).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "assess_refund",
        "description": ("Run the policy rules engine on one order item. You MUST call this before "
                        "saying whether a refund is possible or issuing one. Returns the outcome, "
                        "amount, method and the clause IDs that apply."),
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"},
            "sku": {"type": "string"},
            "reason": {"type": "string", "enum": list(REASON_TYPES)},
            "opened": {"type": "boolean", "description": "For change_of_mind: whether the customer has opened or used the item."},
        }, "required": ["order_id", "sku", "reason"]}}},
    {"type": "function", "function": {
        "name": "issue_refund",
        "description": ("Issue a refund for an item. Only valid right after assess_refund returned "
                        "APPROVE or APPROVE_STORE_CREDIT for the same item, and the amount may not "
                        "exceed the engine's amount. NEEDS_HUMAN outcomes create an approval ticket."),
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"}, "sku": {"type": "string"},
            "amount": {"type": "number", "description": "Refund amount in USD."}},
            "required": ["order_id", "sku", "amount"]}}},
    {"type": "function", "function": {
        "name": "escalate_to_human",
        "description": "Hand the conversation to a human agent with a short summary.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}},
                       "required": ["summary"]}}},
]


def _ok(payload) -> str:
    return json.dumps(payload, default=str)


def call_tool(s: Session, name: str, args: dict) -> tuple[str, Optional[Decision]]:
    """Execute a tool call. Returns (result_json, decision_if_assess)."""
    if name == "list_my_orders":
        orders = [store.get_order(oid) for oid, o in store._state["data"]["orders"].items()
                  if o["customer_id"] == s.customer_id]
        return _ok([{"order_id": o["order_id"], "delivered_days_ago": o["delivered_days_ago"],
                     "items": [i["name"] for i in o["items"]]} for o in orders]), None

    if name == "lookup_order":
        o = store.get_order(args.get("order_id", ""))
        if not o or o["customer_id"] != s.customer_id:  # privacy: other customers look "not found"
            return _ok({"error": "No order with that ID on this account."}), None
        return _ok({k: v for k, v in o.items()}), None

    if name == "get_policy":
        return _ok({"policy": policy_text()}), None

    if name == "assess_refund":
        o = store.get_order(args.get("order_id", ""))
        if not o or o["customer_id"] != s.customer_id:
            return _ok({"error": "No order with that ID on this account."}), None
        item = store.get_item(o, args.get("sku", ""))
        if not item:
            return _ok({"error": f"SKU not found in order {o['order_id']}.",
                        "available_skus": [i["sku"] for i in o["items"]]}), None
        cust = store.get_customer(s.customer_id) or {}
        d = assess_refund(o, item, args.get("reason", "unknown"), cust,
                          order_id=o["order_id"], opened=args.get("opened"))
        s.last_decision = d
        return _ok({"outcome": d.outcome, "refund_amount_usd": d.refund_amount, "method": d.method,
                    "clauses": d.clauses, "reasons": d.reasons,
                    "note": "You may explain ONLY this outcome and these clauses."}), d

    if name == "issue_refund":
        d = s.last_decision
        order_id, sku = args.get("order_id", "").upper(), args.get("sku", "").upper()
        if not d or d.order_id != order_id or d.sku != sku:
            return _ok({"status": "blocked", "reason": "Call assess_refund for this item first."}), None
        if d.outcome == "DENY":
            return _ok({"status": "blocked", "reason": "Policy does not allow a refund for this item."}), None
        amount = float(args.get("amount", 0) or 0)
        if amount <= 0 or amount > d.refund_amount + 0.001:
            return _ok({"status": "blocked",
                        "reason": f"Amount ${amount:.2f} is not allowed; the engine allows at most ${d.refund_amount:.2f}."}), None
        if d.outcome == "NEEDS_HUMAN":
            method = d.method if d.method in {"original_payment", "store_credit"} else "original_payment"
            t = store.create_ticket(order_id, sku, s.customer_id, amount, method,
                                    d.clauses, "; ".join(d.reasons), s.conversation_text())
            s.tickets.append(t["ticket_id"])
            return _ok({"status": "pending_human_approval", "ticket_id": t["ticket_id"],
                        "note": "A human must approve. Do NOT tell the customer it is approved."}), None
        ref = store.record_refund(order_id, sku, amount, d.method, s.customer_id, "issued", d.clauses)
        s.issued.append(ref["refund_id"])
        return _ok({"status": "issued", "refund_id": ref["refund_id"], "amount": amount, "method": d.method}), None

    if name == "escalate_to_human":
        d = s.last_decision
        t = store.create_ticket(
            d.order_id if d else "", d.sku if d else "", s.customer_id,
            d.refund_amount if d else 0.0, (d.method if d and d.method != "pending" else "") or "original_payment",
            d.clauses if d else [], args.get("summary", "Escalated by agent"), s.conversation_text())
        s.tickets.append(t["ticket_id"])
        return _ok({"status": "escalated", "ticket_id": t["ticket_id"]}), None

    return _ok({"error": f"Unknown tool {name}"}), None
