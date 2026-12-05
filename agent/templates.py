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

    parts.append(f"{greet}update on {ref}. {_where(p)}")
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
