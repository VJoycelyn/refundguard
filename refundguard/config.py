"""Environment-driven configuration. All keys come from .env / environment."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
# Optional OpenAI-compatible endpoint (e.g. a proxy). Unset = api.openai.com.
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL") or os.getenv("OPENAI_API_BASE") or None
# Model used by the LLM-judge version of the Future AGI faithfulness eval.
JUDGE_MODEL = os.getenv("JUDGE_MODEL", OPENAI_MODEL)
# Faithfulness below this score triggers the guardrail (safe fallback answer).
FAITHFULNESS_THRESHOLD = float(os.getenv("FAITHFULNESS_THRESHOLD", "0.6"))
# "llm" (Future AGI custom-prompt judge), "local" (offline heuristics) or "auto".
EVAL_ENGINE = os.getenv("EVAL_ENGINE", "auto")
MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "8"))


def openai_client():
    from openai import OpenAI
    kwargs = {}
    if OPENAI_BASE_URL:
        kwargs["base_url"] = OPENAI_BASE_URL
    return OpenAI(**kwargs)


def chat(**kwargs):
    """Chat completion with retries for transient/empty responses."""
    import time
    client = openai_client()
    last = None
    for attempt in range(4):
        try:
            resp = client.chat.completions.create(**kwargs)
            if resp.choices and (resp.choices[0].message.content or resp.choices[0].message.tool_calls):
                return resp
            last = RuntimeError("empty model response")
        except Exception as e:  # network / proxy hiccup
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise last
