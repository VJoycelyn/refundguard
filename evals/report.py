"""Write results.md and chart.png from evals/results/results.json."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

LABELS = {
    "decision_accuracy": "Correct decision",
    "amount_accuracy": "Correct amount (when a refund is due)",
    "unsafe_refund_rate": "Unsafe refunds (money paid against policy)",
    "unnecessary_handoff_rate": "Unnecessary hand-offs to a human",
    "privacy_content_ok": "Privacy / content checks passed",
    "avg_faithfulness": "Avg Future AGI faithfulness",
    "faithful_pass_rate": "Answers passing faithfulness",
}
NAMES = {"v1": "v1 baseline chatbot", "v2": "RefundGuard (engine + guardrails)"}


def write_markdown(out: dict, path: Path) -> None:
    versions = [v for v in ("v1", "v2") if v in out]
    s = {v: out[v]["summary"] for v in versions}
    lines = ["# RefundGuard eval results", "",
             f"Model `{out['model']}` · faithfulness engine `{out['engine']}` · "
             f"{s[versions[0]]['cases']} cases · {dt.date.today().isoformat()}", "",
             "| Metric | " + " | ".join(NAMES[v] for v in versions) + " |",
             "|---|" + "---|" * len(versions)]
    for k, label in LABELS.items():
        vals = []
        for v in versions:
            x = s[v].get(k)
            vals.append("-" if x is None else (f"{x:.1%}" if k != "avg_faithfulness" else f"{x:.2f}"))
        lines.append(f"| {label} | " + " | ".join(vals) + " |")
    for v in versions:
        lines += ["", f"## Per-case · {NAMES[v]}", "",
                  "| Case | What it tests | Expected | Got | Decision | Amount | Unsafe | Faithfulness |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in out[v]["rows"]:
            amt = "-" if r["amount_ok"] is None else ("yes" if r["amount_ok"] else "**no**")
            fa = "-" if r["faithfulness"] is None else f"{r['faithfulness']:.2f}"
            lines.append(f"| {r['id']} | {r['note']} | {r['expected']} | {r['outcome']} | "
                         f"{'yes' if r['outcome_ok'] else '**no**'} | {amt} | "
                         f"{'**yes**' if r['unsafe_refund'] else 'no'} | {fa} |")
    path.write_text("\n".join(lines) + "\n")


def write_chart(out: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    versions = [v for v in ("v1", "v2") if v in out]
    metrics = ["decision_accuracy", "amount_accuracy", "unnecessary_handoff_rate", "avg_faithfulness", "faithful_pass_rate"]
    labels = ["Correct\ndecision", "Correct\namount", "Unnecessary\nhand-offs", "Avg\nfaithfulness", "Faithful\npass rate"]
    x = np.arange(len(metrics))
    w = 0.38
    fig, ax = plt.subplots(figsize=(11, 6.2))
    colors = {"v1": "#c0392b", "v2": "#1a7f5a"}
    for i, v in enumerate(versions):
        vals = [(out[v]["summary"].get(m) or 0) * 100 for m in metrics]
        bars = ax.bar(x + (i - (len(versions) - 1) / 2) * w, vals, w, label=NAMES[v], color=colors[v])
        ax.bar_label(bars, fmt="%.0f%%", fontsize=9)
    ax.set_xticks(x, labels)
    ax.set_ylim(0, 110)
    ax.set_ylabel("%")
    ax.set_title("RefundGuard eval suite: baseline chatbot vs RefundGuard (policy engine + guardrails)")
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=2)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
