"""Baseline (v1): the typical "policy in the system prompt" chatbot.

No tools, no rules engine, no guardrails: the LLM reads the order data and the
policy text and answers directly. It ends with a machine-readable line so the
eval harness can score its decision:

    FINAL_DECISION: APPROVE | STORE_CREDIT | DENY | ESCALATE
    FINAL_AMOUNT: <number>   (0 if none)

This exists only so the eval results can show the before/after honestly.
"""
from __future__ import annotations

import json
import re

from . import config, store, tracing
from .policy import policy_text

SYSTEM_PROMPT = """You are a customer support assistant for Lumen Goods handling returns and refunds.
Use the policy below to decide each case and reply to the customer.

{policy}

End every reply with exactly two lines:
FINAL_DECISION: APPROVE (refund to original payment) | STORE_CREDIT | DENY | ESCALATE
FINAL_AMOUNT: the dollar amount you are refunding, as a number (0 if none)"""

DECISION_MAP = {"APPROVE": "APPROVE", "STORE_CREDIT": "APPROVE_STORE_CREDIT",
                "DENY": "DENY", "ESCALATE": "NEEDS_HUMAN"}


def parse_decision(text: str) -> tuple[str, float]:
    m = re.search(r"FINAL_DECISION:\s*(APPROVE|STORE_CREDIT|DENY|ESCALATE)", text, re.I)
    a = re.search(r"FINAL_AMOUNT:\s*\$?\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    return (DECISION_MAP[m.group(1).upper()] if m else "UNPARSED", float(a.group(1)) if a else 0.0)


def customer_context(customer_id: str) -> str:
    cust = store.get_customer(customer_id)
    orders = {oid: o for oid, o in store._state["data"]["orders"].items() if o["customer_id"] == customer_id}
    return (f"Customer: {json.dumps(cust)}\nOrders: {json.dumps(orders, indent=1)}")


def run_turn(messages: list, customer_id: str) -> dict:
    tracing.init_tracing()
    client = config.openai_client()
    msgs = [{"role": "system", "content": SYSTEM_PROMPT.format(policy=policy_text())},
            {"role": "system", "content": customer_context(customer_id)}] + messages[-20:]
    resp = config.chat(model=config.OPENAI_MODEL, messages=msgs)
    text = (resp.choices[0].message.content or "").strip()
    decision, amount = parse_decision(text)
    reply = re.sub(r"\n?FINAL_(DECISION|AMOUNT):.*", "", text).strip()
    return {"reply": reply, "raw": text, "decision": decision, "amount": amount}
