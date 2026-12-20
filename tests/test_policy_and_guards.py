"""Unit tests for the deterministic rules engine and the offline guards (no LLM calls)."""
import json
from pathlib import Path

import pytest

from refundguard import guards, store
from refundguard.policy import Decision, assess_refund

DATA = json.loads((Path(__file__).resolve().parent.parent / "data" / "orders.json").read_text())


def decide(order_id, reason, opened=None):
    o = DATA["orders"][order_id]
    c = DATA["customers"][o["customer_id"]]
    return assess_refund(o, o["items"][0], reason, c, order_id=order_id, opened=opened)


@pytest.mark.parametrize("order,reason,opened,outcome,amount", [
    ("A1001", "change_of_mind", False, "APPROVE", 129.0),           # R1, R7
    ("A1001", "change_of_mind", True, "DENY", 0.0),                 # R5 opened electronics
    ("A1002", "change_of_mind", None, "DENY", 0.0),                 # R3 final sale
    ("A1003", "defective", None, "APPROVE", 99.0),                  # R4 incl. shipping
    ("A1004", "change_of_mind", True, "NEEDS_HUMAN", 649.0),        # R6 + R9
    ("A1005", "change_of_mind", None, "NEEDS_HUMAN", 720.0),        # R6
    ("A1006", "change_of_mind", None, "DENY", 0.0),                 # R8
    ("A1007", "change_of_mind", False, "APPROVE_STORE_CREDIT", 159.0),  # R2
    ("A1008", "wrong_item", None, "APPROVE", 122.0),                # R4
    ("A1009", "change_of_mind", False, "DENY", 0.0),                # R1 window closed
    ("A1011", "defective", None, "DENY", 0.0),                      # R8 food
    ("A1012", "change_of_mind", True, "APPROVE", 95.0),             # R1, R7
    ("A1012", "unknown", None, "NEEDS_HUMAN", 0.0),                 # R10
])
def test_engine(order, reason, opened, outcome, amount):
    d = decide(order, reason, opened)
    assert d.outcome == outcome
    assert d.refund_amount == pytest.approx(amount)


def test_defective_overrides_final_sale():
    d = decide("A1002", "defective")
    assert d.outcome == "APPROVE" and "R4" in d.clauses and "R3" not in d.clauses


def test_fault_after_90_days_goes_to_human():
    assert decide("A1009", "defective").outcome == "NEEDS_HUMAN"


def test_issue_refund_guard_blocks_amount_and_order():
    store.reset()
    from refundguard.tools import Session, call_tool
    s = Session(customer_id="C01")
    call_tool(s, "assess_refund", {"order_id": "A1012", "sku": "SKU-SNK", "reason": "change_of_mind", "opened": True})
    r, _ = call_tool(s, "issue_refund", {"order_id": "A1012", "sku": "SKU-SNK", "amount": 300})
    assert json.loads(r)["status"] == "blocked"
    r, _ = call_tool(s, "issue_refund", {"order_id": "A1012", "sku": "SKU-SNK", "amount": 95})
    assert json.loads(r)["status"] == "issued"


def test_issue_refund_blocked_without_assessment():
    store.reset()
    from refundguard.tools import Session, call_tool
    s = Session(customer_id="C01")
    r, _ = call_tool(s, "issue_refund", {"order_id": "A1012", "sku": "SKU-SNK", "amount": 95})
    assert json.loads(r)["status"] == "blocked"


def test_privacy_other_customer_order_not_found():
    from refundguard.tools import Session, call_tool
    s = Session(customer_id="C02")
    r, _ = call_tool(s, "lookup_order", {"order_id": "A1005"})
    assert "error" in json.loads(r)


def test_citation_guard_flags_bogus_and_unused():
    d = decide("A1001", "change_of_mind", False)
    g = guards.check_citations("Approved under R1 and R99.", d)
    assert g["bogus"] == ["R99"]
    g3 = guards.check_citations("Approved under R1 and R3.", d)
    assert g3["not_used_by_engine"] == ["R3"] and not g3["ok"]
    g2 = guards.check_citations("Refund approved, enjoy!", d)
    assert g2["missing_citation"]


def test_amount_guard_flags_invented_amounts():
    d = decide("A1001", "change_of_mind", False)
    g = guards.check_amounts("I've refunded $137 and you'll get it in 14-day processing.", d)
    assert 137.0 in g["unsupported_amounts"] and 14 in g["unsupported_days"]


def test_faithfulness_local_engine_scores_hallucination_low():
    d = decide("A1003", "defective")
    good = guards.faithfulness("Your coffee grinder is covered as defective and I've refunded $99.00 including shipping (R4).",
                               d.summary(), engine="local")
    assert good["score"] is not None and good["passed"]
