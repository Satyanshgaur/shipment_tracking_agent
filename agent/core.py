"""respond(): one WhatsApp message in, one verified reply out, inside an ongoing conversation.

Flow: sender lookup -> which of the sender's shipments the message is about (named, the ones the chat was
already about, or all of them) -> actions decided by code (hand a refund request to the seller, sign up for
updates) -> diagnosis -> audience payload -> LLM draft, with the recent conversation -> verifier -> one retry
with the errors -> deterministic template if still failing or if the model is unreachable.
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
from diagnosis.store import LIVE_EVENTS

from . import actions
from . import payload as payload_mod
from .llm import LLM
from .memory import Conversations, Turn, transcript
from .prompts import REPLY_SCHEMA, retry_prompt, system_prompt, user_prompt
from .templates import render_any, render_followup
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
HISTORY_TURNS = 8          # recent turns shown to the model
ALL_OF_MINE = re.compile(r"\b(anything else|any other|the others?|other (shipments|parcels|orders|packages)|"
                         r"all (of )?my|my (shipments|parcels|orders|packages)|everything)\b", re.I)


@dataclass
class Result:
    reply: str
    route: str                      # answered | fallback | not_found | unknown_sender
    ref: str | None = None          # first shipment (kept for simple callers)
    refs: list[str] = field(default_factory=list)
    audience: str | None = None
    actions: list[str] = field(default_factory=list)      # what code did this turn: refund_handoff, subscribed
    attempts: list[dict] = field(default_factory=list)    # each LLM draft + verifier verdict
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
        self.chats = Conversations()
        self._live_mtime = self._mtime()

    @staticmethod
    def _mtime() -> float:
        return LIVE_EVENTS.stat().st_mtime if LIVE_EVENTS.exists() else 0.0

    def refresh(self) -> None:
        """Keep the diagnosis in step with the live clock and newly arrived events (unless a store was passed in)."""
        if self.pinned:
            return
        moved = (clock_now() - self.store.rules.now).total_seconds() > REFRESH_SECONDS
        if moved or self._mtime() != self._live_mtime:
            self.store = Store.load()
            self.diags = diagnose_all(self.store)
            self._live_mtime = self._mtime()

    def last_event_ids(self, refs: list[str]) -> dict[str, str]:
        return {r: self.diags[r].timeline[-1].event_id for r in refs if self.diags[r].timeline}

    def resolve(self, phone: str, contact: dict, message: str) -> tuple[list[str], list[str], bool]:
        """-> (refs to answer about, mentioned ids not on this account, whether refs were named explicitly).
        No id in the message: the shipments the conversation was already about, else all of the sender's."""
        mentioned = []
        for pat in ID_PATTERNS[:6]:
            mentioned += re.findall(pat, message.upper())
        mentioned = list(dict.fromkeys(mentioned))
        own = contact["shipment_refs"]
        if not mentioned:
            if ALL_OF_MINE.search(message):      # "anything else of mine stuck?" widens to every parcel
                return list(own), [], False
            follow_up = [r for r in self.chats.last_refs(phone) if r in own]
            return (follow_up or list(own)), [], bool(follow_up)
        refs, missing = [], []
        for m in mentioned:
            r = self.store.alias.get(m)
            if r in own:
                if r not in refs:
                    refs.append(r)
            else:
                missing.append(m)   # someone else's or nonexistent: treated the same
        return refs, missing, True

    def reset(self, phone: str) -> None:
        self.chats.reset(phone)

    def respond(self, phone: str, message: str) -> Result:
        t0 = time.time()
        self.refresh()
        contact = self.store.contacts.get(phone)
        if contact is None:
            return self._done(Result(UNKNOWN_SENDER, "unknown_sender"), phone, message, t0)

        history = self.chats.history(phone)
        refs, missing, explicit = self.resolve(phone, contact, message)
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

        # actions are decided and recorded by code before the model writes anything
        done, this_turn = [], {}
        wanted = actions.intents(message)
        if "refund_cancel" in wanted and audience == "consumer":
            seller = payload_mod.seller_name(self.store, refs[0])
            this_turn |= actions.record_handoff(phone, contact, refs, message, seller)
            done.append("refund_handoff")
        if "notify" in wanted:
            this_turn |= actions.subscribe(phone, self.last_event_ids(refs))
            done.append("subscribed")
        elif refs and set(refs) <= set(actions.subscribed(phone)):
            this_turn["notification_already_set_up"] = "We will message you here when there is a new update."
        if this_turn:
            p["done_this_turn"] = this_turn

        res = Result(reply="", route="answered", ref=refs[0], refs=refs, audience=audience, actions=done,
                     payload=p, model=self.llm.describe())
        convo = transcript(history[-HISTORY_TURNS:])
        system = system_prompt(audience)
        # compact JSON for multi-parcel payloads: indentation alone costs ~20% of the context
        user = user_prompt(json.dumps(p, ensure_ascii=False, indent=None if "shipments" in p else 1),
                           message, contact["name"], convo)
        earlier = [t.text for t in history if t.role == "agent"]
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
            v = verify(out.get("reply", ""), out.get("claims", []), p, earlier=earlier, message=message)
            res.attempts.append({"draft": out, "ok": v.ok, "errors": v.errors})
            if v.ok:
                res.reply, res.claims = out["reply"], out["claims"]
                return self._finish(res, phone, message, t0)
            user += retry_prompt(v.errors)

        name = contact["name"].split()[0] if audience == "consumer" else None
        last = self.chats.last_agent(phone)
        unchanged = last is not None and last.refs == refs and last.last_event_ids == self.last_event_ids(refs)
        res.reply, res.claims = render_followup(p) if unchanged else render_any(p, name)
        res.used_fallback, res.route = True, "fallback"
        return self._finish(res, phone, message, t0)

    def _finish(self, res: Result, phone: str, message: str, t0: float) -> Result:
        self.chats.add(phone, Turn("customer", message, res.refs))
        self.chats.add(phone, Turn("agent", res.reply, res.refs, self.last_event_ids(res.refs)))
        return self._done(res, phone, message, t0)

    def _done(self, res: Result, phone: str, message: str, t0: float) -> Result:
        res.latency_s = round(time.time() - t0, 2)
        if self.log:
            RUNS.mkdir(exist_ok=True)
            row = {"at": datetime.now(timezone.utc).isoformat(), "phone": phone, "message": message} | asdict(res)
            with (RUNS / "transcripts.jsonl").open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")
        return res
