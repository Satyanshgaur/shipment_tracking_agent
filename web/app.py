"""Demo web UI. uv run uvicorn web.app:app --port 8000"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agent import actions
from agent.core import Agent
from agent.memory import Turn

app = FastAPI(title="Xindus shipment agent")
ROOT = Path(__file__).resolve().parent.parent


def code_stamp() -> float:
    """Newest modification time of the Python code this server runs."""
    return max(f.stat().st_mtime for d in ("agent", "diagnosis", "web", "data") for f in (ROOT / d).glob("*.py"))


STARTED_WITH = code_stamp()
agent = Agent()
HERE = Path(__file__).parent


class ChatIn(BaseModel):
    phone: str
    message: str


@app.get("/")
def index():
    return FileResponse(HERE / "index.html")


@app.get("/api/contacts")
def contacts():
    return [{"phone": ph, **c} for ph, c in agent.store.contacts.items()]


@app.get("/api/meta")
def meta():
    agent.refresh()
    return {"model": agent.llm.describe(), "model_problem": agent.llm.ping(), "now": agent.store.rules.now.isoformat(),
            # the page is read from disk on every load, the server's code only at start: say when they differ
            "code_changed": code_stamp() > STARTED_WITH}


@app.get("/api/diagnosis/{ref}")
def diagnosis(ref: str):
    agent.refresh()
    d = agent.diags.get(ref.upper())
    if d is None:
        raise HTTPException(404)
    return d.model_dump(mode="json") | {"scenario": agent.store.shipments[d.ref]["scenario"]}


@app.post("/api/chat")
def chat(body: ChatIn):
    r = agent.respond(body.phone, body.message)
    return {"reply": r.reply, "route": r.route, "ref": r.ref, "refs": r.refs, "audience": r.audience,
            "actions": r.actions,
            "model_error": r.model_error,
            "used_fallback": r.used_fallback, "attempts": r.attempts, "claims": r.claims,
            "latency_s": r.latency_s, "model": r.model}


@app.post("/api/reset/{phone}")
def reset(phone: str):
    """Start a fresh conversation for this number (the UI calls this on 'New chat' and on switching contact)."""
    agent.reset(phone)
    return {"ok": True}


@app.get("/api/outbox/{phone}")
def outbox(phone: str, after: int = 0):
    """Proactive updates sent to this number since message `after` (python -m agent.notify)."""
    msgs = actions.outbox(phone, after)
    for m in msgs:   # an update we sent is part of the conversation
        agent.chats.add(phone, Turn("agent", m["text"], m["refs"], agent.last_event_ids(m["refs"])))
    return msgs
