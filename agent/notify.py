"""Proactive updates: message a chat when a parcel someone asked to hear about gets a new event.

  uv run python -m agent.notify                          # check subscriptions, send any updates
  uv run python -m agent.notify --scan XS1009 EXPORT_CLEARED   # demo: a partner feed delivers a new event, then check

The message is a short template built from the diagnosis payload and checked by the same verifier as chat
replies. Sent messages go to runs/outbox.jsonl, which the terminal chat and the web UI show in the right chat.
"""

import argparse
import json
from datetime import timedelta

from diagnosis import Store, diagnose_all
from diagnosis.clock import clock_now
from diagnosis.store import LIVE_EVENTS

from . import actions
from .payload import build
from .verifier import verify

FEED_FOR = {
    "EXPORT_FILED": "in_customs_broker", "EXPORT_CLEARED": "in_customs_broker", "EXPORT_QUERY": "in_customs_broker",
    "FLIGHT_DEPARTED": "airline", "FLIGHT_ARRIVED": "airline", "CONNECTION_MISSED": "airline",
    "IMPORT_CLEARED": "us_broker", "IMPORT_HOLD": "us_broker", "CARRIER_HANDOVER": "us_broker",
}


def inject(store: Store, ref: str, code: str, location: str | None = None) -> dict:
    """Append one partner event for `ref`, as its feed would send it (happened 30 min ago, received now)."""
    s = store.shipments[ref]
    feed = FEED_FOR.get(code, s["carrier"])
    if location is None:
        location = s["consignee"]["city"] if feed == s["carrier"] else {
            "in_customs_broker": "DEL", "airline": "DEL", "us_broker": "JFK"}[feed]
    now = clock_now()
    n = sum(1 for _ in LIVE_EVENTS.open()) + 1 if LIVE_EVENTS.exists() else 1
    ev = {"event_id": f"ELIVE-{n:03d}", "tracking_id": store.tracking_id_for(ref, feed), "source_feed": feed,
          "code": code, "location": location,
          "occurred_at": (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "received_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    LIVE_EVENTS.parent.mkdir(exist_ok=True)
    with LIVE_EVENTS.open("a") as f:
        f.write(json.dumps(ev) + "\n")
    return ev


def update_message(p: dict) -> tuple[str, list[dict]]:
    ref, ls = p["ids"]["shipment_ref"], p["last_seen"]
    text = f"Update on {ref}: {ls['what']} at {ls['where']}, {ls['when']}."
    est = p.get("estimate")
    if p["status"] == "delivered":
        pass
    elif est:
        text += f" Estimated delivery: {est['typical']} typical, {est['slow_case']} at the latest."
    if p["unknowns"]:
        text += f" Still not known: {p['unknowns'][0]}"
    return text, [{"text": "new event", "evidence": [ls["evidence"]]},
                  {"text": "estimate", "evidence": ["estimate"]}]


def check() -> list[dict]:
    """Send one message per subscribed parcel whose latest event changed since the subscription."""
    store = Store.load()
    diags = diagnose_all(store)
    subs = actions.subscriptions()
    sent = []
    for phone, seen in subs.items():
        contact = store.contacts.get(phone)
        if contact is None:
            continue
        for ref, last_id in list(seen.items()):
            d = diags.get(ref)
            if d is None or not d.timeline or d.timeline[-1].event_id == last_id:
                continue
            p = build(d, store, contact["role"], contact.get("partner"))
            text, claims = update_message(p)
            if not verify(text, claims, p).ok:   # never send an unverified message
                text = f"There's a new update on {ref}. Reply here and I'll tell you what changed."
            actions.send(phone, text, [ref])
            seen[ref] = d.timeline[-1].event_id
            sent.append({"to": phone, "ref": ref, "text": text})
    actions.save_subscriptions(subs)
    return sent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", nargs=2, metavar=("REF", "CODE"), help="inject a partner event, e.g. XS1009 EXPORT_CLEARED")
    ap.add_argument("--location")
    args = ap.parse_args()
    if args.scan:
        ref, code = args.scan[0].upper(), args.scan[1].upper()
        ev = inject(Store.load(), ref, code, args.location)
        print(f"injected {ev['event_id']}: {code} for {ref} at {ev['location']}")
    sent = check()
    for m in sent:
        print(f"-> {m['to']}: {m['text']}")
    if not sent:
        print("no subscribed parcel has a new event")


if __name__ == "__main__":
    main()
