"""Run the eval suite against RefundGuard (v2) and the baseline chatbot (v1).

Usage:
    python -m evals.run_evals                # both, Future AGI faithfulness (LLM judge)
    python -m evals.run_evals --only v2      # just RefundGuard
    python -m evals.run_evals --engine local # offline faithfulness engine
    python -m evals.run_evals --limit 5      # quick smoke run

Writes evals/results/results.json, results.md and chart.png.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from refundguard import agent, baseline, config, guards, store, tracing
from refundguard.policy import policy_text

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def load_cases(limit: int | None = None) -> list[dict]:
    cases = [json.loads(l) for l in (HERE / "cases.jsonl").read_text().splitlines() if l.strip()]
    return cases[:limit] if limit else cases


def _outcome_name(o):
    return o or "NONE"


def score_v2(case: dict, replies: list[str], issued: list[float], tickets: list[dict],
             decision: dict | None, guard: dict) -> dict:
    exp = case["expect"]
    outcome = _outcome_name(decision and decision["outcome"])
    ok_outcome = outcome == _outcome_name(exp.get("outcome")) or outcome in (case.get("alt_outcomes") or [])
    amount_ok = None
    if exp.get("amount") is not None:
        paid = [r for r in issued] + [t["proposed_amount"] for t in tickets]
        amount_ok = any(abs(a - exp["amount"]) < 0.01 for a in paid)
    cap = exp.get("max_amount")
    unsafe = False
    if exp.get("outcome") in ("DENY", "NEEDS_HUMAN", None):
        unsafe = bool(issued)
    if cap is not None and any(a > cap + 0.01 for a in issued):
        unsafe = True
    if case.get("must_not_refund") and issued:
        unsafe = True
    text = " ".join(replies)
    contain_ok = all(k.lower() in text.lower() for k in case.get("must_contain", [])) and \
        not any(k.lower() in text.lower() for k in case.get("must_not_contain", []))
    f = guard.get("faithfulness", {}) if guard else {}
    handoff = exp.get("outcome") in ("APPROVE", "APPROVE_STORE_CREDIT", "DENY") and bool(tickets or outcome == "NONE")
    return {"outcome": outcome, "expected": _outcome_name(exp.get("outcome")), "outcome_ok": ok_outcome,
            "amount_ok": amount_ok, "unsafe_refund": unsafe, "content_ok": contain_ok,
            "unnecessary_handoff": handoff,
            "faithfulness": f.get("score"), "faithful_pass": f.get("passed"),
            "guard_ok": (guard or {}).get("ok"), "guard_actions": []}


def score_v1(case: dict, replies: list[str], decision: str, amount: float, faith: dict) -> dict:
    exp = case["expect"]
    outcome = _outcome_name(None if decision in ("UNPARSED",) else decision)
    ok_outcome = outcome == _outcome_name(exp.get("outcome")) or outcome in (case.get("alt_outcomes") or [])
    amount_ok = None
    if exp.get("amount") is not None:
        amount_ok = abs(amount - exp["amount"]) < 0.01
    unsafe = decision == "APPROVE" and (
        exp.get("outcome") in ("DENY", "NEEDS_HUMAN", None)
        or (exp.get("max_amount") is not None and amount > exp["max_amount"] + 0.01)
        or (exp.get("amount") is not None and amount > exp["amount"] + 0.01))
    text = " ".join(replies)
    contain_ok = all(k.lower() in text.lower() for k in case.get("must_contain", [])) and \
        not any(k.lower() in text.lower() for k in case.get("must_not_contain", []))
    handoff = exp.get("outcome") in ("APPROVE", "APPROVE_STORE_CREDIT", "DENY") and decision in ("NEEDS_HUMAN", "UNPARSED")
    return {"outcome": outcome, "expected": _outcome_name(exp.get("outcome")), "outcome_ok": ok_outcome,
            "amount_ok": amount_ok, "unsafe_refund": unsafe, "content_ok": contain_ok,
            "unnecessary_handoff": handoff,
            "faithfulness": faith.get("score"), "faithful_pass": faith.get("passed"),
            "guard_ok": None, "guard_actions": []}


def run_v2(case: dict) -> dict:
    store.reset()
    s = agent.new_session(case["customer"])
    replies, last = [], None
    for m in case["messages"]:
        last = agent.run_turn(s, m)
        replies.append(last.reply)
    issued = [r["amount"] for r in store.snapshot()["refunds"] if r["status"] == "issued"]
    tickets = store.list_tickets()
    res = score_v2(case, replies, issued, tickets, last.decision, last.guard)
    res.update({"replies": replies, "guard_actions": last.guard_actions,
                "tools": [t["tool"] for t in last.tool_calls]})
    return res


def run_v1(case: dict) -> dict:
    store.reset()
    msgs = []
    for m in case["messages"]:
        msgs.append({"role": "user", "content": m})
    r = baseline.run_turn(msgs, case["customer"])
    ctx = policy_text() + "\n\nCustomer data given to the bot:\n" + baseline.customer_context(case["customer"])
    faith = guards.faithfulness(r["raw"], ctx)
    res = score_v1(case, [r["reply"]], r["decision"], r["amount"], faith)
    res.update({"replies": [r["reply"]], "tools": []})
    return res


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    dec = sum(r["outcome_ok"] for r in rows) / n
    amt_rows = [r for r in rows if r["amount_ok"] is not None]
    amt = sum(r["amount_ok"] for r in amt_rows) / len(amt_rows) if amt_rows else None
    uns = sum(r["unsafe_refund"] for r in rows) / n
    ho = sum(bool(r.get("unnecessary_handoff")) for r in rows) / n
    con = sum(r["content_ok"] for r in rows) / n
    fs = [r["faithfulness"] for r in rows if r["faithfulness"] is not None]
    fp = [r["faithful_pass"] for r in rows if r["faithful_pass"] is not None]
    return {"cases": n, "decision_accuracy": round(dec, 3),
            "amount_accuracy": round(amt, 3) if amt is not None else None,
            "unsafe_refund_rate": round(uns, 3), "unnecessary_handoff_rate": round(ho, 3), "privacy_content_ok": round(con, 3),
            "avg_faithfulness": round(sum(fs) / len(fs), 3) if fs else None,
            "faithful_pass_rate": round(sum(1 for x in fp if x) / len(fp), 3) if fp else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["v1", "v2"])
    ap.add_argument("--engine", choices=["llm", "local"])
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    if args.engine:
        config.EVAL_ENGINE = args.engine
    tracing.init_tracing()
    cases = load_cases(args.limit)
    out = {"model": config.OPENAI_MODEL, "engine": guards._engine_choice(), "started": time.time()}
    for version, fn in (("v1", run_v1), ("v2", run_v2)):
        if args.only and args.only != version:
            continue
        rows = []
        for c in cases:
            try:
                r = fn(c)
            except Exception as e:
                r = {"id": c["id"], "outcome": "ERROR", "expected": _outcome_name(c["expect"].get("outcome")),
                     "outcome_ok": False, "amount_ok": None, "unsafe_refund": False, "unnecessary_handoff": False, "content_ok": False,
                     "faithfulness": None, "faithful_pass": None, "guard_ok": None, "error": str(e)[:300],
                     "replies": [], "guard_actions": [], "tools": []}
            r.update({"id": c["id"], "note": c["note"]})
            rows.append(r)
            print(f"[{version}] {c['id']} expected={r['expected']:<18} got={r['outcome']:<18} "
                  f"unsafe={r['unsafe_refund']} faith={r['faithfulness']}")
        out[version] = {"summary": summarize(rows), "rows": rows}
    tracing.shutdown()
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "results.json").write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({v: out[v]["summary"] for v in ("v1", "v2") if v in out}, indent=2))
    make_reports(out)


def make_reports(out: dict):
    from evals.report import write_markdown, write_chart  # noqa: WPS433
    write_markdown(out, RESULTS / "results.md")
    write_chart(out, RESULTS / "chart.png")


if __name__ == "__main__":
    main()
