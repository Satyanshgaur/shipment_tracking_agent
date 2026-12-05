"""Where it should be, when it should arrive, and whether that beats the promised date.

Deterministic: sums of per-leg p50 (likely) and p90 (slow but normal) from rules.yaml.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .models import Eta, ExpectedStage
from .store import parse_utc
from .timeline import Timeline


def deadline_utc(promised_date: str, tz: str) -> datetime:
    """Promised date means end of that day where the customer lives."""
    d = datetime.fromisoformat(promised_date).date()
    return datetime.combine(d, time(23, 59, 59), ZoneInfo(tz)).astimezone(ZoneInfo("UTC"))


def legs_after(stage: str, rules, key: str) -> float:
    """Hours for all legs that start after `stage` (the leg starting at `stage` excluded)."""
    i = rules.stage_index[stage]
    return sum(s[key] for s in rules.stages[i + 1:])


def expected_stage(pickup: datetime | None, now: datetime, rules) -> ExpectedStage:
    if pickup is None:
        return ExpectedStage(by_p50=None, by_p90=None)
    elapsed = (now - pickup).total_seconds() / 3600
    out = {}
    for key in ("p50_hours", "p90_hours"):
        t, reached = 0.0, rules.stages[0]["code"]
        for s in rules.stages[:-1]:
            t += s[key]
            if t <= elapsed:
                reached = rules.stages[rules.stage_index[s["code"]] + 1]["code"]
        out[key] = reached
    return ExpectedStage(by_p50=out["p50_hours"], by_p90=out["p90_hours"])


def pace(current: str | None, exp: ExpectedStage, rules) -> str:
    if current is None or exp.by_p50 is None:
        return "unknown"
    i = rules.stage_index
    if i[current] >= i[exp.by_p50]:
        return "on_schedule"
    if i[current] >= i[exp.by_p90]:
        return "slower_than_typical"
    return "behind_schedule"


def estimate(tl: Timeline, rules, now: datetime, mode: str) -> Eta:
    """mode: schedule | if_released_now | rebooked_plan | if_moving_normally | not_estimable | delivered"""
    cur = tl.current
    if mode == "delivered":
        return Eta(likely=cur.occurred_at, worst=cur.occurred_at, basis="delivered",
                   explanation=f"delivered at {cur.occurred_at:%d %b %H:%M} UTC")
    if mode == "not_estimable" or cur is None:
        return Eta(likely=None, worst=None, basis="not_estimable",
                   explanation="no estimate until the parcel is located or moves again")
    stage = rules.stage(cur.stage)
    h = lambda x: timedelta(hours=x)
    if mode == "if_released_now":
        lo, hi = legs_after(cur.stage, rules, "p50_hours"), legs_after(cur.stage, rules, "p90_hours")
        return Eta(likely=now + h(lo), worst=now + h(hi), basis=mode,
                   explanation=f"only if released now: remaining legs take {lo:.0f} h typical, {hi:.0f} h slow")
    if mode == "rebooked_plan":
        start = parse_utc(tl.active_plan.detail["planned_departure"])
        lo = stage["p50_hours"] + legs_after(cur.stage, rules, "p50_hours")
        hi = stage["p90_hours"] + legs_after(cur.stage, rules, "p90_hours")
        return Eta(likely=start + h(lo), worst=start + h(hi), basis=mode,
                   explanation=f"from the airline's rebooked departure {start:%d %b %H:%M} UTC (a plan, not a scan)")
    # schedule / if_moving_normally: remaining part of the current leg + all later legs
    elapsed = (now - cur.occurred_at).total_seconds() / 3600
    if tl.last_scan and tl.last_scan.code == "OUT_FOR_DELIVERY" and cur.stage == "CARRIER_HANDOVER":
        lo, hi = 0.0, float(rules["out_for_delivery_worst_hours"])
    else:
        lo = max(stage["p50_hours"] - elapsed, 0) + legs_after(cur.stage, rules, "p50_hours")
        hi = max(stage["p90_hours"] - elapsed, 0) + legs_after(cur.stage, rules, "p90_hours")
    note = "" if mode == "schedule" else "only if the parcel is moving normally: "
    return Eta(likely=now + h(lo), worst=now + h(hi), basis=mode,
               explanation=f"{note}{elapsed:.0f} h into {cur.stage}; remaining {lo:.0f} h typical, {hi:.0f} h slow")


def status_from(eta: Eta, deadline: datetime, now: datetime, stalled: bool, unknown: bool) -> tuple[str, str]:
    if eta.basis == "delivered":
        return "delivered", "delivered"
    if now > deadline:
        return "late", "the promised date has passed and the parcel is not delivered"
    if unknown:
        return "unknown", "we do not have reliable data on where the parcel is"
    if eta.likely is None:
        return "at_risk", "parcel is not moving and no estimate is possible"
    if stalled:
        if eta.likely > deadline:
            return "will_miss", "even if it moved now, the typical remaining time ends after the promised date"
        return "at_risk", "not moving; it can still make the promised date if it moves soon"
    if eta.worst <= deadline:
        return "on_track", "even the slow-case estimate is before the promised date"
    if eta.likely <= deadline:
        return "at_risk", "typical estimate is before the promised date, slow case is after"
    return "will_miss", "typical estimate is after the promised date"
