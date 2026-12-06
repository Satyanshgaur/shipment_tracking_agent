"""respond(): one WhatsApp message in, one verified reply out.

Flow: sender lookup -> which of the sender's shipments the message is about (one, several, or all of
them) -> diagnosis -> audience payload -> LLM draft -> verifier -> one retry with the errors ->
deterministic template if still failing or if the model is unreachable.
Every turn is appended to runs/transcripts.jsonl.
"""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from diagnosis import Store, diagnose_all
from diagnosis.clock import clock_now

from . import payload as payload_mod
from .llm import LLM
from .prompts import REPLY_SCHEMA, retry_prompt, system_prompt, user_prompt
from .templates import render_any
from .verifier import ID_PATTERNS, verify

RUNS = Path(__file__).resolve().parent.parent / "runs"

# Access control stays in code, with fixed wording on purpose: a parcel that exists but isn't yours
# must get exactly the same reply as one that doesn't exist, so the chat can't be used to probe.
NOT_FOUND = ("I can't find a shipment with that number on your account. Please check the number, or reply "
             "with the Xindus reference (it starts with XS) from your order confirmation.")
UNKNOWN_SENDER = ("Sorry, I can't find an account linked to this number. Please message us from the phone "
                  "number used on the order, or share your Xindus reference with our support team.")

EXPLICIT_FULL_DETAIL = 3   # up to this many named shipments get full detail; more, or "all", get a summary
REFRESH_SECONDS = 60       # rebuild the diagnosis when the live clock has moved this much


@dataclass
class Result:
    reply: str
    route: str                      # answered | fallback | not_found | unknown_sender
    ref: str | None = None          # first shipment (kept for simple callers)
    refs: list[str] = field(default_factory=list)
    audience: str | None = None
    attempts: list[dict] = field(default_factory=list)   # each LLM draft + verifier verdict
    used_fallback: bool = False
    model_error: str | None = None  # set when the model could not be reached
    claims: list[dict] = field(default_factory=list)
    payload: dict | None = None
    model: str | None = None
    latency_s: float = 0.0


class Agent:
    def __init__(self, store: Store | None = None, llm: LLM | None = None, log: bool = True):
        self.pinned = store is not None
        self.store = store or Store.load()
        self.diags = diagnose_all(self.store)
        self.llm = llm or LLM.from_env()
        self.log = log

    def refresh(self) -> None:
        """Keep the diagnosis in step with the live clock (unless a store was passed in)."""
        if not self.pinned and (clock_now() - self.store.rules.now).total_seconds() > REFRESH_SECONDS:
            self.store = Store.load()
            self.diags = diagnose_all(self.store)

    def resolve(self, contact: dict, message: str) -> tuple[list[str], list[str], bool]:
        """-> (refs to answer about, mentioned ids not on this account, whether refs were named explicitly)."""
        mentioned = []
        for pat in ID_PATTERNS[:6]:
            mentioned += re.findall(pat, message.upper())
        mentioned = list(dict.fromkeys(mentioned))
        own = contact["shipment_refs"]
        if not mentioned:
            return list(own), [], False
        refs, missing = [], []
        for m in mentioned:
            r = self.store.alias.get(m)
            if r in own:
                if r not in refs:
                    refs.append(r)
            else:
                missing.append(m)   # someone else's or nonexistent: treated the same
        return refs, missing, True

    def respond(self, phone: str, message: str) -> Result:
        t0 = time.time()
        self.refresh()
        contact = self.store.contacts.get(phone)
        if contact is None:
            return self._done(Result(UNKNOWN_SENDER, "unknown_sender"), phone, message, t0)

        refs, missing, explicit = self.resolve(contact, message)
        audience = contact["role"]
        if not refs:
            return self._done(Result(NOT_FOUND, "not_found", audience=audience), phone, message, t0)

        diags = [self.diags[r] for r in refs]
        if len(refs) == 1:
            p = payload_mod.build(diags[0], self.store, audience, contact.get("partner"))
        else:
            compact = not explicit or len(refs) > EXPLICIT_FULL_DETAIL
            p = payload_mod.build_multi(diags, self.store, audience, compact=compact,
                                        reader_partner=contact.get("partner"))
        if missing:
            p["not_found_ids"] = missing

        res = Result(reply="", route="answered", ref=refs[0], refs=refs, audience=audience, payload=p,
                     model=self.llm.describe())
        system = system_prompt(audience)
        # compact JSON for multi-parcel payloads: indentation alone costs ~20% of the context
        user = user_prompt(json.dumps(p, ensure_ascii=False, indent=None if "shipments" in p else 1),
                           message, contact["name"])
        for _ in range(2):
            try:
                out = self.llm.json(system, user, REPLY_SCHEMA, max_tokens=1200 + 300 * (len(refs) - 1))
            except httpx.ConnectError:
                res.model_error = (f"model unreachable at {self.llm.base_url} "
                                   f"(start it with `make serve-local`, or set LLM_* in .env)")
                res.attempts.append({"error": res.model_error})
                break
            except Exception as e:  # bad output, timeout, provider error: fall through to the template
                res.attempts.append({"error": f"{type(e).__name__}: {e}"})
                break
            v = verify(out.get("reply", ""), out.get("claims", []), p)
            res.attempts.append({"draft": out, "ok": v.ok, "errors": v.errors})
            if v.ok:
                res.reply, res.claims = out["reply"], out["claims"]
                return self._done(res, phone, message, t0)
            user += retry_prompt(v.errors)

        name = contact["name"].split()[0] if audience == "consumer" else None
        res.reply, res.claims = render_any(p, name)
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
