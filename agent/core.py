"""respond(): one WhatsApp message in, one verified reply out.

Flow: sender lookup -> shipment resolution (deterministic) -> diagnosis -> audience payload
-> LLM draft -> verifier -> one retry with the errors -> deterministic template if still failing.
Every turn is appended to runs/transcripts.jsonl.
"""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from diagnosis import Store, diagnose_all

from . import payload as payload_mod
from .llm import LLM
from .prompts import REPLY_SCHEMA, retry_prompt, system_prompt, user_prompt
from .templates import render
from .verifier import ID_PATTERNS, verify

RUNS = Path(__file__).resolve().parent.parent / "runs"

NOT_FOUND = ("I can't find a shipment with that number on your account. Please check the number, or reply "
             "with the Xindus reference (it starts with XS) from your order confirmation.")
UNKNOWN_SENDER = ("Sorry, I can't find an account linked to this number. Please message us from the phone "
                  "number used on the order, or share your Xindus reference with our support team.")


@dataclass
class Result:
    reply: str
    route: str                      # answered | fallback | not_found | clarify | unknown_sender
    ref: str | None = None
    audience: str | None = None
    attempts: list[dict] = field(default_factory=list)   # each LLM draft + verifier verdict
    used_fallback: bool = False
    claims: list[dict] = field(default_factory=list)
    payload: dict | None = None
    model: str | None = None
    latency_s: float = 0.0


class Agent:
    def __init__(self, store: Store | None = None, llm: LLM | None = None, log: bool = True):
        self.store = store or Store.load()
        self.diags = diagnose_all(self.store)
        self.llm = llm or LLM.from_env()
        self.log = log

    def resolve(self, contact: dict, message: str) -> tuple[str | None, str | None]:
        """Returns (ref, route_if_not_answerable). Never reveals whether someone else's parcel exists."""
        mentioned = []
        for pat in ID_PATTERNS[:6]:
            mentioned += re.findall(pat, message.upper())
        refs = [self.store.alias[m] for m in mentioned if m in self.store.alias]
        own = set(contact["shipment_refs"])
        if mentioned:
            mine = [r for r in refs if r in own]
            return (mine[0], None) if mine else (None, "not_found")
        if len(own) == 1:
            return next(iter(own)), None
        return None, "clarify"

    def respond(self, phone: str, message: str) -> Result:
        t0 = time.time()
        contact = self.store.contacts.get(phone)
        if contact is None:
            return self._done(Result(UNKNOWN_SENDER, "unknown_sender"), phone, message, t0)

        ref, route = self.resolve(contact, message)
        if route == "not_found":
            return self._done(Result(NOT_FOUND, route, audience=contact["role"]), phone, message, t0)
        if route == "clarify":
            refs = ", ".join(sorted(contact["shipment_refs"])[:12])
            more = "" if len(contact["shipment_refs"]) <= 12 else " and others"
            reply = f"Which shipment do you mean? Please send its reference. Your shipments: {refs}{more}."
            return self._done(Result(reply, route, audience=contact["role"]), phone, message, t0)

        audience = contact["role"]
        p = payload_mod.build(self.diags[ref], self.store, audience)
        res = Result(reply="", route="answered", ref=ref, audience=audience, payload=p, model=self.llm.describe())
        now_local = self.store.rules.now.astimezone(payload_mod.tz_for(audience, self.diags[ref]))

        system = system_prompt(audience)
        user = user_prompt(json.dumps(p, ensure_ascii=False, indent=1), message, contact["name"])
        for attempt in range(2):
            try:
                out = self.llm.json(system, user, REPLY_SCHEMA)
            except Exception as e:  # model down or bad output: fall through to the template
                res.attempts.append({"error": f"{type(e).__name__}: {e}"})
                break
            v = verify(out.get("reply", ""), out.get("claims", []), p, now_local)
            res.attempts.append({"draft": out, "ok": v.ok, "errors": v.errors})
            if v.ok:
                res.reply, res.claims = out["reply"], out["claims"]
                return self._done(res, phone, message, t0)
            user += retry_prompt(v.errors)

        name = contact["name"].split()[0] if audience == "consumer" else None
        res.reply, res.claims = render(p, name)
        res.used_fallback, res.route = True, "fallback"
        return self._done(res, phone, message, t0)

    def _done(self, res: Result, phone: str, message: str, t0: float) -> Result:
        res.latency_s = round(time.time() - t0, 2)
        if self.log:
            RUNS.mkdir(exist_ok=True)
            row = {"at": datetime.now(timezone.utc).isoformat(), "phone": phone, "message": message} | asdict(res)
            with (RUNS / "transcripts.jsonl").open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")
        return res
