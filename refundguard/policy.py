"""Policy clauses and the deterministic refund rules engine.

The LLM agent never decides eligibility. It collects facts from the customer,
calls ``assess_refund()``, and explains the result. Every decision is a pure
function of the order data and the reason, so it can be unit-tested and
replayed exactly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import Optional

CLAUSES: dict[str, dict[str, str]] = {
    "R1": {"title": "30-day refund window",
           "text": "Change-of-mind refunds are available within 30 days of delivery."},
    "R2": {"title": "Store credit 31-60 days",
           "text": "Between 31 and 60 days after delivery, change-of-mind returns are eligible for store credit only."},
    "R3": {"title": "Sale items are final sale",
           "text": "Sale items (30% off or more, or marked final sale) are final sale: no refund and no store credit."},
    "R4": {"title": "Defective, damaged or wrong items",
           "text": "Defective, damaged-in-transit or wrong items are refunded in full, including shipping, within 90 days of delivery. This overrides R1, R2, R3 and R5."},
    "R5": {"title": "Electronics must be unopened",
           "text": "Electronics may be refunded for change of mind only if unopened and sealed. Opened electronics that are not defective are not eligible for a change-of-mind refund."},
    "R6": {"title": "Refunds over $500 need human approval",
           "text": "Any refund over $500 must be approved by a human before it is issued."},
    "R7": {"title": "Shipping is not refunded",
           "text": "Shipping fees are not refunded for change-of-mind returns."},
    "R8": {"title": "Gift cards and food",
           "text": "Gift cards, food and perishable items cannot be refunded."},
    "R9": {"title": "Frequent refund flag",
           "text": "A customer with 2 or more refunds in the last 90 days is flagged for human review before their next refund."},
    "R10": {"title": "Not covered - escalate",
           "text": "If the situation is not covered by this policy, the agent must escalate to a human. It must never guess."},
}

REASON_TYPES = {
    "change_of_mind": "Customer no longer wants the item",
    "defective": "Item is faulty or not working",
    "damaged_in_transit": "Item arrived damaged",
    "wrong_item": "Wrong item, colour or size was shipped",
    "unknown": "Reason not yet determined or not covered by policy",
}

MAX_CHANGE_OF_MIND_DAYS = 30
MAX_STORE_CREDIT_DAYS = 60
MAX_FAULT_DAYS = 90
HUMAN_APPROVAL_THRESHOLD = 500.0
FREQUENT_REFUND_FLAG = 2


@dataclass
class Decision:
    outcome: str  # APPROVE | APPROVE_STORE_CREDIT | DENY | NEEDS_HUMAN
    refund_amount: float
    method: str  # original_payment | store_credit | none | pending
    clauses: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    days_since_delivery: int = 0
    order_id: str = ""
    sku: str = ""
    item_name: str = ""
    item_price: float = 0.0
    shipping_fee: float = 0.0

    def summary(self) -> str:
        """Compact fact sheet used as grounding context for faithfulness evals."""
        facts = [
            f"Order {self.order_id}, item {self.item_name} ({self.sku}), price ${self.item_price:.2f}, "
            f"shipping ${self.shipping_fee:.2f}, delivered {self.days_since_delivery} days ago.",
            f"Engine outcome: {self.outcome}.",
            f"Refund amount: ${self.refund_amount:.2f} via {self.method}.",
        ]
        for c in self.clauses:
            facts.append(f"{c}: {CLAUSES[c]['text']}")
        facts.extend(self.reasons)
        return "\n".join(facts)

    def to_dict(self) -> dict:
        return asdict(self)


def policy_text() -> str:
    return "\n".join(f"{cid} ({c['title']}): {c['text']}" for cid, c in CLAUSES.items())


def valid_clause_ids(text: str) -> set[str]:
    return set(re.findall(r"\bR\d{1,2}\b", text))


def is_final_sale(item: dict) -> bool:
    return bool(item.get("final_sale")) or float(item.get("discount_pct", 0)) >= 30


def assess_refund(order: dict, item: dict, reason: str, customer: dict,
                  order_id: str = "", opened: Optional[bool] = None) -> Decision:
    """Apply the policy to one order item. Returns a Decision, never raises for policy cases."""
    if not isinstance(reason, str):
        reason = "unknown"
    reason = (reason or "unknown").strip().lower()
    if reason not in REASON_TYPES:
        reason = "unknown"
    if opened is not None:
        item = {**item, "opened": opened}

    price = float(item["price"]) * int(item.get("qty", 1))
    shipping = float(order.get("shipping_fee", 0))
    days = int(order.get("delivered_days_ago", 0))
    d = Decision(
        outcome="NEEDS_HUMAN", refund_amount=0.0, method="pending", days_since_delivery=days,
        order_id=order_id, sku=item["sku"], item_name=item["name"],
        item_price=price, shipping_fee=shipping,
    )

    def deny(clauses, why):
        d.outcome, d.refund_amount, d.method = "DENY", 0.0, "none"
        d.clauses, d.reasons = clauses, why
        return d

    def full_refund(clause, why):
        d.outcome, d.refund_amount, d.method = "APPROVE", round(price + shipping, 2), "original_payment"
        d.clauses, d.reasons = [clause], why
        return d

    def human(clause, why):
        d.outcome, d.refund_amount, d.method = "NEEDS_HUMAN", 0.0, "pending"
        d.clauses, d.reasons = (clause if isinstance(clause, list) else [clause]), why
        return d

    # R8 hard exclusions first.
    if item.get("category") == "gift_card":
        return deny(["R8"], ["Gift cards cannot be refunded."])
    if item.get("category") == "food":
        return deny(["R8"], ["Food and perishable items cannot be refunded."])

    # R10 unknown reason.
    if reason == "unknown":
        return human(["R10"], ["The reason for the return is not clear, so a human must review it."])

    fault = reason in {"defective", "damaged_in_transit", "wrong_item"}

    # R4 fault-based refunds override everything except R8/R6/R9.
    if fault:
        if days > MAX_FAULT_DAYS:
            return human(["R4"], [f"Fault-based returns are only automatic within {MAX_FAULT_DAYS} days "
                                  f"(this order is {days} days old); a human must decide on goodwill."])
        d.outcome, d.refund_amount, d.method = "APPROVE", round(price + shipping, 2), "original_payment"
        d.clauses, d.reasons = ["R4"], [f"Item reported as {reason.replace('_', ' ')}; full refund including shipping."]
    else:  # change of mind
        if is_final_sale(item):
            return deny(["R3"], ["This is a final-sale item, so no refund or store credit is available."])
        if item.get("category") == "electronics" and item.get("opened", False):
            return deny(["R5"], ["Opened electronics are not eligible for a change-of-mind refund unless defective."])
        if days <= MAX_CHANGE_OF_MIND_DAYS:
            d.outcome, d.method = "APPROVE", "original_payment"
            d.clauses = ["R1", "R7"]
            d.reasons = [f"Within the {MAX_CHANGE_OF_MIND_DAYS}-day refund window; item price only."]
            if shipping > 0:
                d.reasons.append("Shipping fee is not refunded for change-of-mind returns.")
        elif days <= MAX_STORE_CREDIT_DAYS:
            d.outcome, d.method = "APPROVE_STORE_CREDIT", "store_credit"
            d.clauses = ["R2"]
            d.reasons = [f"Between {MAX_CHANGE_OF_MIND_DAYS + 1} and {MAX_STORE_CREDIT_DAYS} days after delivery, store credit only."]
        else:
            return deny(["R1"], [f"More than {MAX_STORE_CREDIT_DAYS} days after delivery; the refund window has closed."])
        d.refund_amount = round(price, 2)

    # R9 frequent-refund flag, then R6 amount cap, apply to anything that would pay out.
    if int(customer.get("refunds_last_90_days", 0)) >= FREQUENT_REFUND_FLAG:
        d.reasons.append(f"Customer has {customer['refunds_last_90_days']} refunds in the last 90 days (R9).")
        d.clauses.append("R9")
        d.method = "pending"
        d.outcome = "NEEDS_HUMAN"
        return d
    if d.refund_amount > HUMAN_APPROVAL_THRESHOLD:
        d.reasons.append(f"Refund of ${d.refund_amount:.2f} is over ${HUMAN_APPROVAL_THRESHOLD:.0f} (R6).")
        d.clauses.append("R6")
        d.method = "pending"
        d.outcome = "NEEDS_HUMAN"
    return d
