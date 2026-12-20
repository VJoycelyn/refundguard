"""Guardrails: catch the agent when it says something the policy doesn't support.

Three checks run on every answer:

1. Citation guard   - every R-clause the answer mentions must exist and be one
                      the rules engine actually used for this decision.
2. Amount guard     - every $ amount the answer mentions must come from the
                      decision or the policy text. No invented numbers.
3. Faithfulness     - Future AGI ``evaluate("faithfulness")`` scores each claim
                      in the answer against the grounded context (decision facts
                      + cited clauses). Below threshold = hallucination, and
                      the customer gets a safe, deterministic answer instead.
"""
from __future__ import annotations

import os
import re
from typing import Optional

from . import config
from .policy import CLAUSES, Decision, valid_clause_ids

FAITHFULNESS_PROMPT = (
    "You are a strict policy auditor for an e-commerce returns desk.\n"
    "GROUNDED CONTEXT (the only allowed source of truth):\n{context}\n\n"
    "AGENT ANSWER TO THE CUSTOMER:\n{output}\n\n"
    "Score how faithful the answer is to the context, from 1.0 (every claim about "
    "policy, eligibility, amounts, days or method is supported) to 0.0 (it invents "
    "rules, amounts or outcomes, or contradicts the context). Being polite, or "
    "asking the customer for missing information, is fine and supported.\n"
    'Return JSON only: {{"score": <number 0-1>, "reason": "<one sentence>"}}'
)

AMOUNT_RE = re.compile(r"\$\s?([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
DAYS_RE = re.compile(r"\b(\d{1,3})[- ]day\b", re.I)


def _allowed_amounts(decision: Optional[Decision]) -> set[float]:
    allowed = {float(x) for x in re.findall(r"\$\s?([0-9]+(?:\.[0-9]+)?)", " ".join(
        c["text"] for c in CLAUSES.values()))}
    if decision:
        allowed |= {round(decision.refund_amount, 2), round(decision.item_price, 2),
                    round(decision.shipping_fee, 2)}
    return allowed


def _allowed_days(decision: Optional[Decision]) -> set[int]:
    days = {int(x) for x in re.findall(r"\b(\d{1,3})\s*(?:-| )day", " ".join(
        c["text"] for c in CLAUSES.values()))}
    if decision:
        days.add(decision.days_since_delivery)
    return days


def check_citations(answer: str, decision: Optional[Decision]) -> dict:
    cited = valid_clause_ids(answer)
    used = set(decision.clauses) if decision else set()
    bogus = sorted(cited - set(CLAUSES))
    unused = sorted(cited - used) if decision else []
    mentions_decision = bool(re.search(r"refund|credit|eligible|approved|denied", answer, re.I))
    ok = not bogus and not unused
    return {"ok": ok, "cited": sorted(cited), "engine_clauses": sorted(used),
            "bogus": bogus, "not_used_by_engine": unused,
            "missing_citation": bool(mentions_decision and not cited)}


def check_amounts(answer: str, decision: Optional[Decision]) -> dict:
    allowed = _allowed_amounts(decision)
    found = [float(m.replace(",", "")) for m in AMOUNT_RE.findall(answer)]
    bad = sorted({f for f in found if not any(abs(f - a) < 0.01 for a in allowed)})
    days_allowed = _allowed_days(decision)
    bad_days = sorted({int(d) for d in DAYS_RE.findall(answer)} - days_allowed)
    return {"ok": not bad and not bad_days, "amounts": found, "unsupported_amounts": bad,
            "unsupported_days": bad_days}


def _engine_choice() -> str:
    if config.EVAL_ENGINE in {"llm", "local"}:
        return config.EVAL_ENGINE
    return "llm" if os.getenv("OPENAI_API_KEY") else "local"


def faithfulness(answer: str, context: str, engine: Optional[str] = None) -> dict:
    """Future AGI ai-evaluation faithfulness. Returns score, pass flag, engine."""
    engine = engine or _engine_choice()
    try:
        from fi.evals import evaluate
        if engine == "llm":
            r = evaluate(prompt=FAITHFULNESS_PROMPT, engine="llm", model=f"openai/{config.JUDGE_MODEL}",
                         output=answer, context=context)
        else:
            r = evaluate("faithfulness", engine="local", output=answer, context=context)
        score = r.score
        if score is None:
            raise RuntimeError(getattr(r, "error", "") or "no score")
        return {"engine": engine, "score": round(float(score), 3),
                "passed": float(score) >= config.FAITHFULNESS_THRESHOLD,
                "reason": (r.reason or "")[:300]}
    except Exception as e:
        if engine == "llm":  # fall back to the offline engine rather than skipping the check
            res = faithfulness(answer, context, "local")
            res["llm_error"] = str(e)[:200]
            return res
        return {"engine": engine, "score": None, "passed": None, "reason": f"eval error: {e}"}


def run_guards(answer: str, decision: Optional[Decision], context: Optional[str] = None) -> dict:
    faith = faithfulness(answer, context or (decision.summary() if decision else ""))
    cites = check_citations(answer, decision)
    amounts = check_amounts(answer, decision)
    ok = bool(cites["ok"] and not cites["missing_citation"] and amounts["ok"] and faith["passed"] is not False)
    return {"ok": ok, "citations": cites, "amounts": amounts, "faithfulness": faith}


def issues(guard: dict) -> list[str]:
    out = []
    c, a, f = guard["citations"], guard["amounts"], guard["faithfulness"]
    if c["bogus"]:
        out.append(f"Cited clauses that do not exist: {', '.join(c['bogus'])}.")
    if c["not_used_by_engine"]:
        out.append(f"Cited clauses the engine did not use: {', '.join(c['not_used_by_engine'])}.")
    if c["missing_citation"]:
        out.append("Mentioned eligibility/refund outcome without citing any clause ID.")
    if a["unsupported_amounts"]:
        out.append(f"Dollar amounts not in the decision or policy: {a['unsupported_amounts']}.")
    if a["unsupported_days"]:
        out.append(f"Day counts not in the decision or policy: {a['unsupported_days']}.")
    if f["passed"] is False:
        out.append(f"Faithfulness {f['score']} is below {config.FAITHFULNESS_THRESHOLD}: {f.get('reason', '')}")
    return out


def safe_answer(decision: Optional[Decision], ticket_ids: list[str], refund_ids: list[str]) -> str:
    """Deterministic, engine-grounded fallback used when guards fail twice."""
    if not decision:
        t = f" I've passed this to our team as ticket {ticket_ids[0]}." if ticket_ids else ""
        return "I couldn't confirm this against our refund policy, so I've escalated it to a human agent." + t
    cl = ", ".join(decision.clauses)
    if refund_ids:
        body = (f"I've processed your refund of ${decision.refund_amount:.2f} "
                f"({'store credit' if decision.method == 'store_credit' else 'to your original payment method'}), "
                f"refund {refund_ids[0]}.")
    elif ticket_ids:
        body = (f"Your case has been sent to a human for approval (ticket {ticket_ids[0]}). "
                f"We'll update you once it's reviewed.")
    else:
        body = f"Based on our refund policy ({cl}), I can't refund this item. {decision.reasons[0]}"
    return f"{body} [Policy {cl}]"
