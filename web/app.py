"""Demo web UI. uv run uvicorn web.app:app --port 8000"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agent.core import Agent

app = FastAPI(title="Xindus shipment agent")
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
    return {"model": agent.llm.describe(), "model_problem": agent.llm.ping(), "now": agent.store.rules.now.isoformat()}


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
            "model_error": r.model_error,
            "used_fallback": r.used_fallback, "attempts": r.attempts, "claims": r.claims,
            "latency_s": r.latency_s, "model": r.model}
