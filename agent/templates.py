"""Deterministic fallback replies, built only from the payload.

Used when the LLM fails verification twice (or is unreachable). Plain, but always true.
Tested to pass the verifier for every shipment and audience."""


def _status_line(p: dict) -> str:
    promised = p["promised_delivery_date"]
    est = p.get("estimate")
    s = p["status"]
    if s == "delivered":
        last = p["timeline"][-1]
        return f"It was delivered on {last['when']}."
    lines = {
        "on track": f"It is on track for the promised date, {promised}.",
        "at risk": f"It may miss the promised date, {promised}.",
        "will miss": f"It is likely to arrive after the promised date, {promised}.",
        "late": f"It has missed the promised date, {promised}.",
        "unknown": f"We cannot confirm yet whether it will arrive by {promised}.",
    }
    out = lines[s]
    if est:
        out += f" Estimate: {est['typical']} typical, {est['slow_case']} at the latest ({est['basis']})."
    return out


def _where(p: dict) -> str:
    w, ls = p.get("where_it_is"), p.get("last_seen")
    if not w:
        return "We have no tracking events for it yet."
    seen = f" Last seen: {ls['what']} at {ls['where']}, {ls['when']}." if ls and ls["evidence"] != w["evidence"] else ""
    if p["audience"] == "consumer":
        return f"Your parcel is {w['stage']} (since {w['reached_this_stage_on']}, {w['reached_this_stage_at']}).{seen}"
    return f"Current stage: {w['stage']}, reached at {w['reached_this_stage_at']} on {w['reached_this_stage_on']}.{seen}"


def render(p: dict, name: str | None = None) -> tuple[str, list[dict]]:
    ref = p["ids"]["shipment_ref"]
    greet = f"Hi {name}, " if name else "Hi, "
    parts, claims = [], []

    ids = p["ids"]
    # partners know the parcel by their own number (airway bill or carrier tracking), not our ref
    known_as = f" (AWB {ids['awb']}, carrier tracking {ids['carrier_tracking']})" if p["audience"] == "partner" else ""
    parts.append(f"{greet}update on {ref}{known_as}. {_where(p)}")
    if p.get("where_it_is"):
        claims.append({"text": "current stage", "evidence": [p["where_it_is"]["evidence"], p["last_seen"]["evidence"]]})

    parts.append(_status_line(p))
    claims.append({"text": "status vs promised date", "evidence": ["status", "promised_delivery_date"]})

    prob = p.get("problem")
    if prob and p["audience"] != "consumer":
        detail = f" ({prob['detail']})" if prob.get("detail") else ""
        parts.append(f"Issue: {prob['kind']}, with {prob['held_by']}{detail}.")
        claims.append({"text": "issue", "evidence": prob["evidence"]})
    if p.get("hold") and p["audience"] == "consumer":
        parts.append(f"It is held at US customs ({p['hold']['reason']}).")
        claims.append({"text": "customs hold", "evidence": ["hold"]})

    if p["unknowns"]:
        parts.append("What we don't know yet: " + " ".join(p["unknowns"][:2]))
        claims.append({"text": "unknowns", "evidence": ["unknowns"]})
    if p.get("action_for_reader"):
        parts.append(p["action_for_reader"])
        claims.append({"text": "action", "evidence": ["action_for_reader"]})
    if p.get("escalated_to_human_team") and p["audience"] != "partner":
        parts.append("Our team is also looking at it.")
        claims.append({"text": "escalated", "evidence": ["escalated_to_human_team"]})
    return " ".join(parts), claims


def render_any(p: dict, name: str | None = None) -> tuple[str, list[dict]]:
    """Single- or multi-shipment fallback. Names each shipment by ref so the verifier can attribute it."""
    missing = p.get("not_found_ids") or []
    note = (f" I couldn't find {', '.join(missing)} on your account." if missing else "")
    done = p.get("done_this_turn", {})
    tail, tail_claims = [], []
    if "refund_or_cancel_request" in done:
        tail.append(f"I've passed your request to {done['refund_or_cancel_request']['passed_to']}; they will "
                    f"contact you.")
        tail_claims.append({"text": "handoff", "evidence": ["done_this_turn"]})
    if "notification_set_up" in done:
        tail.append(done["notification_set_up"])
        tail_claims.append({"text": "subscribed", "evidence": ["done_this_turn"]})
    if "shipments" not in p:
        reply, claims = render(p, name)
        return " ".join([reply + note] + tail), claims + tail_claims
    greet = f"Hi {name}," if name else "Hi,"
    parts, claims = [f"{greet} here is where your {p['shipment_count']} shipments stand.{note}"], []
    for sp in p["shipments"]:
        ref = sp["ids"]["shipment_ref"]
        w, ls = sp.get("where_it_is"), sp.get("last_seen")
        line = f"{ref}: {sp['status']}"
        if w:
            line += f", {w['stage']}"
        if ls and w and ls["evidence"] != w["evidence"]:
            line += f", last seen at {ls['where']} ({ls['when']})"
        line += f". Promised {sp['promised_delivery_date']}."
        if sp["unknowns"]:
            line += f" Not known yet: {sp['unknowns'][0]}"
        if sp.get("action_for_reader"):
            line += f" {sp['action_for_reader']}"
        parts.append(line)
        claims.append({"text": f"{ref} status", "evidence": [f"{ref}.status", f"{ref}.where_it_is"]})
    if p.get("not_shown"):
        parts.append(f"Also on your account: {', '.join(p['not_shown'])}. Ask about any of them by reference.")
    return " ".join(parts + tail), claims + tail_claims


def render_followup(p: dict) -> tuple[str, list[dict]]:
    """Fallback inside a conversation when nothing changed since our last message: don't repeat everything."""
    refs = [sp["ids"]["shipment_ref"] for sp in p.get("shipments", [p])]
    parts = [f"No new update on {', '.join(refs)} since my last message."]
    claims = [{"text": "no change", "evidence": [f"{r}.last_seen" if "shipments" in p else "last_seen" for r in refs]}]
    if p.get("unknowns") and "shipments" not in p:   # e.g. "is it lost?" -> "where it is now is unknown"
        parts.append(f"What we still don't know: {p['unknowns'][0]}")
        claims.append({"text": "unknown", "evidence": ["unknowns"]})
    est = p.get("estimate")
    if p.get("estimate_vs_promised") and "shipments" not in p:   # answers "so when?" and "how late?" at once
        parts.append(p["estimate_vs_promised"])
        claims.append({"text": "estimate vs promised", "evidence": ["estimate_vs_promised"]})
    elif est and "shipments" not in p:
        parts.append(f"The estimate is still {est['typical']}, or {est['slow_case']} at the latest.")
        claims.append({"text": "estimate", "evidence": ["estimate"]})
    if p.get("action_for_reader") and "shipments" not in p:   # "what are you doing about it?"
        parts.append(p["action_for_reader"])
        claims.append({"text": "action", "evidence": ["action_for_reader"]})
    done = p.get("done_this_turn", {})
    if "refund_or_cancel_request" in done:
        parts.append(f"I've passed your request to {done['refund_or_cancel_request']['passed_to']}; they will "
                     f"contact you.")
        claims.append({"text": "handoff", "evidence": ["done_this_turn"]})
    if "notification_set_up" in done:
        parts.append(done["notification_set_up"])
        claims.append({"text": "subscribed", "evidence": ["done_this_turn"]})
    return " ".join(parts), claims
