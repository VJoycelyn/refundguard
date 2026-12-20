"""In-memory data store: orders, refund ledger and the human approval queue.

Seeded from data/orders.json and reset between demo runs. A real deployment
would swap this for a database; the agent code only talks to this interface.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from typing import Optional

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "orders.json"

_lock = threading.Lock()
_state: dict = {}
_counters = {"refund": 1000, "ticket": 5000}


def _load() -> dict:
    return json.loads(DATA_FILE.read_text())


def reset() -> None:
    global _state
    with _lock:
        _state = {"data": _load(), "refunds": [], "approvals": [], "guard_events": []}
        _counters.update(refund=1000, ticket=5000)


def _next(kind: str) -> str:
    _counters[kind] += 1
    return f"{'RF' if kind == 'refund' else 'T'}{_counters[kind]}"


if not _state:
    reset()


def get_customer(customer_id: str) -> Optional[dict]:
    c = _state["data"]["customers"].get(customer_id)
    return {"customer_id": customer_id, **copy.deepcopy(c)} if c else None


def list_customers() -> list[dict]:
    return [{"customer_id": k, **v} for k, v in _state["data"]["customers"].items()]


def get_order(order_id: str) -> Optional[dict]:
    o = _state["data"]["orders"].get(order_id.upper().strip())
    return {**copy.deepcopy(o), "order_id": order_id.upper().strip()} if o else None


def get_item(order: dict, sku: str) -> Optional[dict]:
    sku = sku.upper().strip()
    for it in order["items"]:
        if it["sku"] == sku:
            return it
    return None


def record_refund(order_id: str, sku: str, amount: float, method: str, customer_id: str,
                  status: str, clauses: list[str]) -> dict:
    with _lock:
        ref = {
            "refund_id": _next("refund"), "order_id": order_id, "sku": sku, "amount": amount,
            "method": method, "customer_id": customer_id, "status": status,
            "clauses": clauses, "created_at": time.time(),
        }
        _state["refunds"].append(ref)
        if status == "issued" and method == "store_credit":
            _state["data"]["customers"][customer_id]["store_credit"] = round(
                _state["data"]["customers"][customer_id]["store_credit"] + amount, 2)
        return dict(ref)


def create_ticket(order_id: str, sku: str, customer_id: str, amount: float, method: str,
                  clauses: list[str], reason: str, conversation: str) -> dict:
    with _lock:
        t = {
            "ticket_id": _next("ticket"), "order_id": order_id, "sku": sku, "customer_id": customer_id,
            "proposed_amount": amount, "method": method, "clauses": clauses, "reason": reason,
            "conversation": conversation, "status": "pending", "created_at": time.time(),
        }
        _state["approvals"].append(t)
        return dict(t)


def list_tickets(status: Optional[str] = None) -> list[dict]:
    return [dict(t) for t in _state["approvals"] if status is None or t["status"] == status]


def resolve_ticket(ticket_id: str, action: str) -> Optional[dict]:
    """Human approves or denies a pending ticket. Approving issues the refund."""
    with _lock:
        for t in _state["approvals"]:
            if t["ticket_id"] == ticket_id and t["status"] == "pending":
                if action == "approve":
                    t["status"] = "approved"
                    _state["refunds"].append({
                        "refund_id": _next("refund"), "order_id": t["order_id"], "sku": t["sku"],
                        "amount": t["proposed_amount"], "method": t["method"] or "original_payment",
                        "customer_id": t["customer_id"], "status": "issued",
                        "clauses": t["clauses"], "created_at": time.time(),
                    })
                else:
                    t["status"] = "denied"
                return dict(t)
    return None


def ticket_status(ticket_id: str) -> Optional[dict]:
    for t in _state["approvals"]:
        if t["ticket_id"] == ticket_id:
            return dict(t)
    return None


def record_guard_event(event: dict) -> None:
    _state["guard_events"].append({**event, "at": time.time()})


def snapshot() -> dict:
    return copy.deepcopy(_state)
