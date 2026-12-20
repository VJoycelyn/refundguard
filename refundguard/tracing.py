"""Future AGI tracing (traceAI) setup.

Tracing turns on automatically when FI_API_KEY and FI_SECRET_KEY are set
(free key at app.futureagi.com). Without them the agent still runs and every
step is also kept in-process (see ``Run.trace``), so the demo works offline.
"""
from __future__ import annotations

import os
from typing import Optional

_tracer = None
_enabled = False


def init_tracing(project_name: str = "refundguard") -> bool:
    global _tracer, _enabled
    if _tracer is not None:
        return _enabled
    if not (os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")):
        _tracer = _NoopTracer()
        _enabled = False
        return False
    try:
        from fi_instrumentation import register
        from fi_instrumentation.fi_types import ProjectType
        from traceai_openai import OpenAIInstrumentor

        provider = register(project_name=project_name, project_type=ProjectType.OBSERVE)
        OpenAIInstrumentor().instrument(tracer_provider=provider)
        _tracer = provider.get_tracer(project_name)
        _enabled = True
    except Exception as e:  # tracing must never break the agent
        print(f"[tracing] Future AGI tracing disabled: {e}")
        _tracer = _NoopTracer()
        _enabled = False
    return _enabled


class _NoopSpan:
    def set_attribute(self, *_a, **_k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _NoopTracer:
    def start_as_current_span(self, *_a, **_k):
        return _NoopSpan()


def tracer():
    if _tracer is None:
        init_tracing()
    return _tracer


def is_enabled() -> bool:
    return _enabled


def shutdown() -> None:
    try:
        from opentelemetry import trace
        provider: Optional[object] = trace.get_tracer_provider()
        if hasattr(provider, "shutdown"):
            provider.shutdown()  # type: ignore[attr-defined]
    except Exception:
        pass
