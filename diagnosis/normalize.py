"""Raw partner events -> clean, UTC, de-duplicated, linked events."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .store import Store, parse_utc

MILESTONE, SCAN, EXCEPTION, PLAN = "milestone", "scan", "exception", "plan"


@dataclass
class Event:
    event_id: str
    tracking_id: str
    ref: str | None          # None = could not be linked to any shipment (orphan)
    feed: str
    code: str
    stage: str               # milestone this event belongs to
    kind: str                # milestone | scan | exception | plan
    location: str
    occurred_at: datetime    # UTC
    received_at: datetime    # UTC
    raw_occurred_at: str
    detail: dict = field(default_factory=dict)

    @property
    def lag_hours(self) -> float:
        return (self.received_at - self.occurred_at).total_seconds() / 3600


def parse_partner_time(s: str, naive_tz: str) -> datetime:
    """Partners send ISO times with Z, with an offset, or with no offset at all (local time)."""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(naive_tz))
    return dt.astimezone(timezone.utc)


def classify(code: str, rules) -> tuple[str, str]:
    if code in rules.stage_index:
        return code, MILESTONE
    if code in rules["milestone_aliases"]:
        return rules["milestone_aliases"][code], MILESTONE
    if code in rules["scan_codes"]:
        return "CARRIER_HANDOVER", SCAN
    if code in rules["exceptions"]:
        return rules["exceptions"][code]["stage"], EXCEPTION
    if code in rules["plan_codes"]:
        return rules["plan_codes"][code]["stage"], PLAN
    raise ValueError(f"unknown event code {code}")


def normalize(store: Store) -> list[Event]:
    rules = store.rules
    out = []
    for raw in store.events:
        stage, kind = classify(raw["code"], rules)
        out.append(Event(
            event_id=raw["event_id"],
            tracking_id=raw["tracking_id"],
            ref=store.alias.get(raw["tracking_id"]),
            feed=raw["source_feed"],
            code=raw["code"],
            stage=stage,
            kind=kind,
            location=raw["location"],
            occurred_at=parse_partner_time(raw["occurred_at"], rules.feed(raw["source_feed"])["naive_tz"]),
            received_at=parse_utc(raw["received_at"]),
            raw_occurred_at=raw["occurred_at"],
            detail=raw.get("detail", {}),
        ))
    return out


def dedupe(events: list[Event], tolerance_minutes: int) -> tuple[list[Event], list[dict]]:
    """Same tracking id + code + location within the tolerance = one event.
    Keeps the copy that reached us first. Returns (kept, merged-log)."""
    tol = timedelta(minutes=tolerance_minutes)
    kept: list[Event] = []
    merged = []
    for ev in sorted(events, key=lambda e: (e.occurred_at, e.received_at, e.event_id)):
        twin = next((k for k in kept if k.tracking_id == ev.tracking_id and k.code == ev.code
                     and k.location == ev.location and abs(k.occurred_at - ev.occurred_at) <= tol), None)
        if twin is None:
            kept.append(ev)
            continue
        if ev.received_at < twin.received_at:
            kept[kept.index(twin)] = ev
            ev, twin = twin, ev
        merged.append({"kept": twin.event_id, "dropped": ev.event_id})
    return kept, merged


def sort_events(events: list[Event], rules) -> list[Event]:
    return sorted(events, key=lambda e: (e.occurred_at, rules.stage_index[e.stage], e.event_id))
