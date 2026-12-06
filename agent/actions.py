"""Things the agent DOES, decided by code (never by the model): hand a refund/cancel request to the seller,
and sign the customer up for an update when the parcel moves.

Each action is recorded before the reply is written, and the payload tells the model what was done, so a
reply can only say "I've passed this to the seller" or "I'll message you when it moves" when it is true.
"""

import json
import re
from pathlib import Path

from diagnosis.clock import clock_now

RUNS = Path(__file__).resolve().parent.parent / "runs"
HANDOFFS = RUNS / "handoffs.jsonl"
SUBSCRIPTIONS = RUNS / "subscriptions.json"
OUTBOX = RUNS / "outbox.jsonl"

REFUND = re.compile(r"\b(refund|money back|cancel+(ed|ing|ation)?|replacement|replace it|return (it|the order))\b",
                    re.I)
NOTIFY = re.compile(r"\b(let me know|tell me when|notify me|update me|keep me (posted|updated)|message me|text me|"
                    r"(will|can|could) you (tell|let|message|notify|update) me|ping me)\b", re.I)


def intents(message: str) -> set[str]:
    out = set()
    if REFUND.search(message):
        out.add("refund_cancel")
    if NOTIFY.search(message):
        out.add("notify")
    return out


def record_handoff(phone: str, contact: dict, refs: list[str], message: str, seller: str) -> dict:
    RUNS.mkdir(exist_ok=True)
    row = {"at": clock_now().isoformat(), "to": seller, "from_phone": phone, "customer": contact["name"],
           "refs": refs, "request": message}
    with HANDOFFS.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return {"refund_or_cancel_request": {"passed_to": seller, "what_happens_next": f"{seller} will contact you"}}


def _load_subs() -> dict:
    try:
        return json.loads(SUBSCRIPTIONS.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def subscribe(phone: str, last_event_ids: dict[str, str]) -> dict:
    """Remember the last event we've seen per shipment; the notifier messages the chat when it changes."""
    RUNS.mkdir(exist_ok=True)
    subs = _load_subs()
    subs.setdefault(phone, {}).update(last_event_ids)
    SUBSCRIPTIONS.write_text(json.dumps(subs, indent=1))
    refs = ", ".join(last_event_ids)
    return {"notification_set_up": f"We will message you here when there is a new update on {refs}."}


def subscribed(phone: str) -> list[str]:
    return list(_load_subs().get(phone, {}))


def subscriptions() -> dict:
    return _load_subs()


def save_subscriptions(subs: dict) -> None:
    SUBSCRIPTIONS.write_text(json.dumps(subs, indent=1))


def send(phone: str, text: str, refs: list[str]) -> None:
    """Prototype WhatsApp send: append to the outbox the chat UIs read from."""
    RUNS.mkdir(exist_ok=True)
    with OUTBOX.open("a") as f:
        f.write(json.dumps({"at": clock_now().isoformat(), "to": phone, "text": text, "refs": refs}) + "\n")


def outbox(phone: str, after: int = 0) -> list[dict]:
    """Messages sent to this phone, from line `after` on (the UI remembers how many it has shown)."""
    try:
        lines = OUTBOX.read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for i, line in enumerate(lines):
        row = json.loads(line)
        if i >= after and row["to"] == phone:
            out.append(row | {"seq": i + 1})
    return out
