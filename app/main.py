"""RefundGuard demo web app.

Run:  uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from refundguard import agent, store, tracing
from refundguard.policy import CLAUSES, policy_text

STATIC = Path(__file__).resolve().parent / "static"
app = FastAPI(title="RefundGuard")
_sessions: dict[str, agent.Session] = {}


class SessionIn(BaseModel):
    customer: str


class ChatIn(BaseModel):
    session_id: str
    message: str


class ResolveIn(BaseModel):
    action: str  # approve | deny
    note: Optional[str] = ""


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info():
    return {"policy": [{"id": k, **v} for k, v in CLAUSES.items()], "tracing": tracing.is_enabled(),
            "model": __import__("refundguard.config", fromlist=["x"]).OPENAI_MODEL}


@app.get("/api/customers")
def customers():
    return store.list_customers()


@app.post("/api/session")
def new_session(body: SessionIn):
    if not store.get_customer(body.customer):
        raise HTTPException(404, "Unknown customer")
    store.reset()
    sid = uuid.uuid4().hex[:10]
    _sessions[sid] = agent.new_session(body.customer)
    return {"session_id": sid, "orders": store._state["data"]["orders"] and [
        {"order_id": o, "items": [i["name"] for i in d["items"]]}
        for o, d in store._state["data"]["orders"].items() if d["customer_id"] == body.customer]}


@app.post("/api/chat")
def chat(body: ChatIn):
    s = _sessions.get(body.session_id)
    if not s:
        raise HTTPException(404, "Session expired, start a new chat")
    turn = agent.run_turn(s, body.message)
    return turn.to_dict()


@app.get("/api/approvals")
def approvals():
    return {"pending": store.list_tickets("pending"), "all": store.list_tickets()}


@app.post("/api/approvals/{ticket_id}")
def resolve(ticket_id: str, body: ResolveIn):
    if body.action not in {"approve", "deny"}:
        raise HTTPException(400, "action must be approve or deny")
    t = store.resolve_ticket(ticket_id, body.action)
    if not t:
        raise HTTPException(404, "No pending ticket with that ID")
    return t


@app.get("/api/state")
def state():
    snap = store.snapshot()
    return {"refunds": snap["refunds"], "guard_events": snap["guard_events"], "approvals": snap["approvals"]}


app.mount("/static", StaticFiles(directory=STATIC), name="static")
