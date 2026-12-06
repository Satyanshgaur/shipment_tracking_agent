"""Diagnosis -> the facts one audience is allowed to see, pre-formatted.

The LLM sees only this. Times are already formatted in the reader's timezone so the model
never does date arithmetic, and the verifier can check every date against this payload.
"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from diagnosis import Diagnosis, Store

AUDIENCE_TZ = {"seller": "Asia/Kolkata", "partner": "UTC"}

# Internal names a consumer should not see.
CONSUMER_HIDE = {
    "Saral Customs Brokers": "our customs broker in India",
    "SkyBridge Cargo": "the airline",
    "Harbor Clearance LLC": "our US customs broker",
    "Xindus pickup ops": "our pickup team",
}

AIRPORTS = {"DEL": "Delhi airport", "BOM": "Mumbai airport", "BLR": "Bengaluru airport",
            "JFK": "New York JFK airport", "ORD": "Chicago O'Hare airport", "EWR": "Newark airport",
            "SFO": "San Francisco airport", "LAX": "Los Angeles airport", "DFW": "Dallas airport",
            "SEA": "Seattle airport", "FRA": "Frankfurt airport"}

CONSUMER_CONFLICT = ("Our partners' tracking records disagree about whether your parcel has reached the US yet, "
                     "so we cannot confirm that it has.")

CONSUMER_PROBLEM = {
    "node_backlog": "a delay at customs that is affecting several parcels",
    "export_query": "Indian customs asked the seller for a document",
    "overdue": "it is taking longer than usual at this step",
    "lastmile_no_scan": "the delivery carrier has not scanned it recently",
    "missed_connection": "it missed a connecting flight and was rebooked",
    "us_customs_hold_duty": "US customs is holding it until import duty is paid",
    "us_customs_hold_docs": "US customs is holding it until a document is provided",
    "data_conflict": "our tracking records disagree",
    "missing_data": "some tracking records are missing",
    "feed_outage": "the delivery carrier has not sent us tracking updates",
    "possible_relabel": "the delivery carrier may have put a new label on the parcel",
}

STATUS_TEXT = {
    "on_track": "on track to arrive by the promised date",
    "at_risk": "at risk of missing the promised date",
    "will_miss": "likely to arrive after the promised date",
    "late": "past the promised date and not delivered",
    "delivered": "delivered",
    "unknown": "we cannot tell from our data whether it will arrive by the promised date",
}


def tz_for(audience: str, d: Diagnosis) -> ZoneInfo:
    return ZoneInfo(AUDIENCE_TZ.get(audience, d.consignee_tz))


def fmt_time(dt: datetime | None, tz: ZoneInfo) -> str | None:
    if dt is None:
        return None
    local = dt.astimezone(tz)
    return f"{local:%a} {local.day} {local:%b}, {local:%H:%M} {local.tzname()}"


def fmt_day(dt: datetime | None, tz: ZoneInfo) -> str | None:
    if dt is None:
        return None
    local = dt.astimezone(tz)
    return f"{local:%a} {local.day} {local:%b}"


def to_local_text(text: str, tz: ZoneInfo, now: datetime) -> str:
    """Rewrite 'Thu 03 Dec 09:00 UTC' / '03 Dec 09:00 UTC' inside diagnosis strings to the reader's tz."""
    def repl(m):
        dt = datetime.strptime(f"{m.group(2)} {m.group(3)} {now.year} {m.group(4)}", "%d %b %Y %H:%M")
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        if dt > now + timedelta(days=200):
            dt = dt.replace(year=now.year - 1)
        return fmt_time(dt, tz)
    return re.sub(r"(?:(Mon|Tue|Wed|Thu|Fri|Sat|Sun) )?(\d{2}) (\w{3}) (\d{2}:\d{2}) UTC", repl, text)


def consumer_safe(text: str | None, store: Store) -> str | None:
    if text is None:
        return None
    for name, generic in CONSUMER_HIDE.items():
        text = text.replace(name, generic)
    words = store.rules["consumer_words"]
    text = re.sub(r"\b([A-Z]+(?:_[A-Z]+)+)\b", lambda m: words.get(m.group(1), m.group(1).lower().replace("_", " ")),
                  text)
    text = re.sub(r"\s*\((?:in_customs_broker|us_broker|airline|xindus_ops)\)", "", text)
    return text


def action_for(d: Diagnosis, audience: str, reader_partner: str | None) -> str | None:
    """A partner gets the partner action only if it is the party that has to act; another partner
    (the airline asking about a parcel FedEx now holds) gets none."""
    if audience == "partner" and reader_partner and d.bottleneck.party != reader_partner:
        return None
    return d.actions.get(audience)


def build(d: Diagnosis, store: Store, audience: str, reader_partner: str | None = None) -> dict:
    tz = tz_for(audience, d)
    place = (lambda c: AIRPORTS.get(c, c)) if audience == "consumer" else (lambda c: c)
    words = store.rules["consumer_words"]
    loc = lambda s: to_local_text(s, tz, d.now) if s else s
    safe = (lambda s: consumer_safe(loc(s), store)) if audience == "consumer" else loc
    cur = d.current_stage

    ids = {"shipment_ref": d.ref, "carrier_tracking": d.ids["carrier"]}
    if audience != "consumer":
        ids["awb"] = d.ids["awb"]

    where = None
    if cur:
        where = {
            "stage": words[cur.code] if audience == "consumer" else cur.label,
            "reached_this_stage_at": place(cur.location),
            "reached_this_stage_on": fmt_time(cur.since, tz),
            "evidence": cur.event_id,
        }

    # Where the parcel was LAST SEEN (latest event of any kind) is not the same as where the current
    # stage started: a parcel that departed Mumbai and missed its connection is in Frankfurt.
    last_seen = None
    if d.timeline:
        ls = d.timeline[-1]
        what = (words.get(ls.stage, ls.code) if ls.kind == "milestone" else ls.code.replace("_", " ").lower()) \
            if audience == "consumer" else ls.code
        last_seen = {"what": what, "where": place(ls.location), "when": fmt_time(ls.occurred_at, tz),
                     "evidence": ls.event_id}

    bn = d.bottleneck
    problem = None
    if bn.kind != "none":
        who = bn.party_name
        if audience == "consumer":
            who = CONSUMER_HIDE.get(who, who)
        problem = {
            "kind": CONSUMER_PROBLEM.get(bn.kind, bn.kind) if audience == "consumer" else bn.kind.replace("_", " "),
            "held_by": who,
            "location": place(bn.location),
            "since": fmt_time(bn.since, tz),
            "detail": CONSUMER_CONFLICT if audience == "consumer" and bn.kind == "data_conflict" else safe(bn.detail),
            "evidence": bn.evidence,
        }

    estimate = None
    if d.eta.likely and d.status != "delivered":
        estimate = {
            "typical": fmt_day(d.eta.likely, tz),
            "slow_case": fmt_day(d.eta.worst, tz),
            "basis": safe(d.eta.explanation) if audience != "consumer" else {
                "schedule": "based on normal transit times from the last scan",
                "if_released_now": "only if it starts moving again now",
                "rebooked_plan": "based on the airline's rebooked flight plan, not yet confirmed",
                "if_moving_normally": "only if it is moving normally, which we cannot confirm",
            }[d.eta.basis],
        }

    hold = None
    if d.hold:
        reason = {"duty": "waiting for import duty to be paid", "docs": "waiting for a document"}[d.hold.kind] \
            if audience == "consumer" else d.hold.kind
        hold = {"reason": reason, "detail": d.hold.detail, "since": fmt_time(d.hold.since, tz)}
        if audience != "consumer":
            hold |= {"days_held": d.hold.days_held, "days_left_before_disposal_risk": d.hold.days_left}

    recent = d.timeline[-8:]
    timeline = [{
        "id": t.event_id,
        "what": words.get(t.stage, t.code) if audience == "consumer" and t.kind == "milestone"
        else (t.code.replace("_", " ").lower() if audience == "consumer" else t.code),
        "where": place(t.location),
        "when": fmt_time(t.occurred_at, tz),
    } for t in recent]

    payload = {
        "audience": audience,
        "now": f"{fmt_day(d.now, tz)} {d.now.astimezone(tz).year}, {d.now.astimezone(tz):%H:%M %Z}",
        "ids": ids,
        "delivery_city": d.consignee_city,
        "carrier": d.carrier_name,
        "promised_delivery_date": fmt_day(d.deadline, ZoneInfo(d.consignee_tz)),
        "status": d.status.replace("_", " "),
        "status_meaning": STATUS_TEXT[d.status],
        "where_it_is": where,
        "last_seen": last_seen,
        "estimate": estimate,
        "problem": problem,
        "hold": hold,
        "data_freshness": safe(d.stale.explanation) if d.stale.is_stale else "up to date",
        "days_since_last_update": round(d.stale.silence_hours / 24) if d.stale.silence_hours else 0,
        "hours_since_last_update": round(d.stale.silence_hours) if d.stale.silence_hours else 0,
        "unknowns": [CONSUMER_CONFLICT if audience == "consumer" and u.startswith("Partner data disagrees")
                     else safe(u) for u in d.unknowns],
        "action_for_reader": safe(action_for(d, audience, reader_partner)),
        "escalated_to_human_team": d.escalate_to_human,
        "timeline": timeline,
    }
    if audience != "consumer":
        payload["pace"] = d.pace.replace("_", " ")
        payload["feed_alerts"] = [loc(a.explanation) for a in d.feed_alerts]
        payload["conflicts"] = [{"id": c.event_id, "reason": loc(c.reason)} for c in d.conflicts]
    if audience == "partner":
        payload["escalation_reasons"] = d.escalation_reasons
    plan = next((t for t in reversed(d.timeline) if t.code == "REBOOKED"), None)
    if plan and d.bottleneck.kind == "missed_connection":
        planned = datetime.fromisoformat(plan.detail["planned_departure"].replace("Z", "+00:00"))
        if where:   # it is not "on its flight": it is waiting at the connecting airport for the rebooked one
            where["stage"] = (f"waiting at {place(plan.location)} for its rebooked flight" if audience == "consumer"
                              else f"Missed connection at {plan.location}, waiting for rebooked flight")
        payload["rebooked_flight"] = {"flight": plan.detail["flight"], "planned_departure": fmt_time(planned, tz),
                                      "confirmed_by_scan": False, "evidence": plan.event_id}
    if audience != "partner" and d.eta.likely and d.status != "delivered":
        payload["estimate_vs_promised"] = versus_promised(d)

    # Where the parcel is right now is only known when the latest data is trustworthy. When it isn't, the
    # reply may say where it was LAST SEEN, never "it is in X" or "it is not lost".
    payload["position_known"] = d.bottleneck.kind not in POSITION_UNKNOWN and not d.conflicts
    if audience != "partner":
        payload |= explain(d, store)
    return payload


def versus_promised(d: Diagnosis) -> str:
    """'Fri 11 Dec is 2 days before the promised Sun 13 Dec; Tue 15 Dec is 2 days after it.' Computed here so
    the model never does date arithmetic for "how late will it be?"."""
    tz = ZoneInfo(d.consignee_tz)
    promised = d.deadline.astimezone(tz).date()

    def rel(dt: datetime) -> str:
        days = (dt.astimezone(tz).date() - promised).days
        if days == 0:
            return "on the promised date"
        unit = "day" if abs(days) == 1 else "days"
        return f"{abs(days)} {unit} {'after' if days > 0 else 'before'} the promised date"

    out = f"Typical estimate {fmt_day(d.eta.likely, tz)} is {rel(d.eta.likely)} ({fmt_day(d.deadline, tz)})"
    if d.eta.worst and d.eta.worst != d.eta.likely:
        out += f"; slow case {fmt_day(d.eta.worst, tz)} is {rel(d.eta.worst)}"
    return out + "."


POSITION_UNKNOWN = {"lastmile_no_scan", "feed_outage", "possible_relabel"}
STAGE_EXPLANATIONS = {"EXPORT_FILED": "export_customs", "EXPORT_CLEARED": "export_customs",
                      "FLIGHT_ARRIVED": "us_customs", "CARRIER_HANDOVER": "in_transit"}


def seller_name(store: Store, ref: str) -> str:
    sid = store.shipments[ref]["seller_id"]
    return next((c["name"] for c in store.contacts.values() if c.get("seller_id") == sid), "the seller")


def explain(d: Diagnosis, store: Store) -> dict:
    """Vetted explanations (rules.yaml) relevant to this parcel, plus who is responsible for the delay.
    The model may rephrase these, never add to them."""
    rules = store.rules
    fill = dict(seller=seller_name(store, d.ref), carrier=d.carrier_name,
                party=d.bottleneck.party_name or "our partner")
    keys = ["journey"]
    if d.current_stage and d.current_stage.code in STAGE_EXPLANATIONS:
        keys.append(STAGE_EXPLANATIONS[d.current_stage.code])
    keys += rules["explanation_keys"].get(d.bottleneck.kind, [])
    if d.stale.kind == "feed_lag":
        keys.append("feed_delay")
    keys = list(dict.fromkeys(keys))
    resp = rules["responsibility"].get(d.bottleneck.kind, rules["responsibility"]["none"])
    return {"explanations": {k: " ".join(rules["explanations"][k].format(**fill).split()) for k in keys},
            "who_is_responsible": resp.format(**fill),
            "seller": fill["seller"]}


def _list_key(x) -> str | None:
    if not isinstance(x, dict):
        return None
    return x.get("id") or (x.get("ids") or {}).get("shipment_ref")


def resolves(ref: str, payload: dict) -> bool:
    """A dotted path into the payload ('where_it_is.location', 'timeline.E1006-05', 'shipments.XS1011.status').

    A citation is for tracing a claim to a real part of the payload; the facts themselves are checked token by
    token elsewhere. So a wrong field name under a real section ('where_it_is.where') is accepted, but a list
    index or event id that doesn't exist, or an invented top-level name, is not."""
    node = payload
    parts = re.sub(r"\[(\d+)\]", r".\1", ref).split(".")
    for i, part in enumerate(parts):
        if isinstance(node, str):   # path ends in the cited value itself: "passed_to.Jaipur Block Prints"
            return ".".join(parts[i:]).lower() in node.lower()
        if isinstance(node, list) and part.isdigit():
            if int(part) >= len(node):
                return False
            node = node[int(part)]
            continue
        if isinstance(node, dict) and node.get(part) not in (None, [], {}, ""):
            node = node[part]
        elif isinstance(node, list) and any(_list_key(x) == part for x in node):
            node = next(x for x in node if _list_key(x) == part)
        elif isinstance(node, list) and any(isinstance(x, dict) and x.get(part) for x in node):
            node = next(x[part] for x in node if isinstance(x, dict) and x.get(part))   # "conflicts.id"
        else:
            return i > 0 and isinstance(node, dict) and not any(x.isdigit() or re.match(r"E\d{4}-|XS\d{4}", x)
                                                                 for x in parts[i:])
    return True


def evidence_ok(ref: str, payload: dict) -> bool:
    ref = ref.strip().replace("<", "").replace(">", "")   # "<XS1013>.status": copied the prompt's placeholder style
    if ref.startswith("REF."):
        ref = ref[4:]
    head, _, rest = ref.partition(".")
    if head in payload.get("not_found_ids", []) and rest in ("", "not_found_ids"):
        return True
    if "shipments" in payload:
        if resolves(ref, payload) or ref in payload:
            return True
        head, _, rest = ref.partition(".")
        for sp in payload["shipments"]:
            if head == sp["ids"]["shipment_ref"] and (not rest or evidence_ok(rest, sp)):
                return True
        return any(evidence_ok(ref, sp) for sp in payload["shipments"])
    own = payload["ids"]["shipment_ref"] + "."
    if ref.startswith(own):          # "XS1001.status" in a single-shipment payload
        ref = ref[len(own):]
    if ref in evidence_keys(payload) or resolves(ref, payload) or ref in payload:
        return True
    # a path that starts below a top-level section, e.g. "shipment_ref" or "refund_or_cancel_request.passed_to"
    return any(isinstance(v, dict) and head in v and resolves(ref, v) for v in payload.values())


def evidence_keys(payload: dict) -> set[str]:
    """What a claim may cite: event ids shown in the payload, or a top-level payload field."""
    keys = {k for k, v in payload.items() if v not in (None, [], {})}
    keys |= {t["id"] for t in payload["timeline"]}
    for k in ("where_it_is", "last_seen"):
        if payload.get(k):
            keys.add(payload[k]["evidence"])
    if payload.get("problem"):
        keys |= set(payload["problem"]["evidence"])
    keys |= {c["id"] for c in payload.get("conflicts", [])}
    return keys


SEVERITY = ["late", "will miss", "at risk", "unknown", "on track", "delivered"]


# Fields a summary entry keeps. Everything else (timeline, freshness, alerts, conflicts) is dropped: a summary
# across many parcels has to fit a small model's context, and detail is one "what about XS1013?" away.
SUMMARY_KEYS = ("ids", "status", "promised_delivery_date", "where_it_is", "last_seen", "estimate", "problem",
                "unknowns", "action_for_reader", "position_known", "days_since_last_update", "hours_since_last_update")


def _summary(sp: dict) -> dict:
    out = {k: sp[k] for k in SUMMARY_KEYS if sp.get(k) not in (None, [], {}) or k == "position_known"}
    if "where_it_is" in out:
        out["where_it_is"] = {k: out["where_it_is"][k] for k in ("stage", "evidence")}
    if "problem" in out:
        out["problem"] = {k: v for k, v in out["problem"].items() if k in ("kind", "detail", "evidence") and v}
    if "estimate" in out:
        out["estimate"] = {k: out["estimate"][k] for k in ("typical", "slow_case")}
    out["unknowns"] = sp["unknowns"][:1]
    out["timeline"] = []
    return out


def build_multi(diags: list[Diagnosis], store: Store, audience: str, compact: bool, max_items: int = 10,
                reader_partner: str | None = None) -> dict:
    """Facts for a message about several shipments. compact=True for a general question across all of the
    sender's parcels: one short summary entry per shipment (no timeline), problems first. Shipments past
    max_items are listed by ref only; by_status still covers every one of them."""
    ships = [build(d, store, audience, reader_partner) for d in diags]
    for sp in ships:
        for k in ("audience", "now"):
            sp.pop(k, None)
    if compact:
        ships = sorted((_summary(sp) for sp in ships), key=lambda sp: SEVERITY.index(sp["status"]))
    shown, rest = ships[:max_items], ships[max_items:]
    tz = tz_for(audience, diags[0])
    now = diags[0].now
    out = {
        "audience": audience,
        "now": f"{fmt_day(now, tz)} {now.astimezone(tz).year}, {now.astimezone(tz):%H:%M %Z}",
        "shipment_count": len(ships),
        # pre-grouped so "which ones are late?" / "only X is at risk" is copied, not counted by the model
        "by_status": {st: [sp["ids"]["shipment_ref"] for sp in ships if sp["status"] == st]
                      for st in SEVERITY if any(sp["status"] == st for sp in ships)},
        "shipments": shown,
    }
    if rest:
        out["not_shown"] = [sp["ids"]["shipment_ref"] for sp in rest]
    return out
