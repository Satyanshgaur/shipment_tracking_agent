"""Data freshness: per-shipment staleness, per-feed health, cross-shipment correlation."""

from collections import defaultdict
from datetime import timedelta

from .models import FeedAlert, Stale
from .normalize import Event
from .store import Store, parse_utc
from .timeline import Timeline


def hours(td: timedelta) -> float:
    return round(td.total_seconds() / 3600, 1)


def feed_silent_alerts(store: Store, active_feeds: set[str]) -> dict[str, FeedAlert]:
    """A 200 OK with no events is not proof of freshness. Flag feeds that answer polls
    but have sent nothing for too long while we have parcels waiting on them."""
    rules, now = store.rules, store.rules.now
    limit = rules["feed_health"]["silent_after_hours"]
    alerts = {}
    for feed, st in store.feeds.items():
        last_ok, last_data = parse_utc(st["last_poll_ok_at"]), parse_utc(st["last_nonempty_at"])
        silent_for = hours(now - last_data)
        if feed in active_feeds and silent_for > limit and now - last_ok < timedelta(hours=2):
            name = rules.feed(feed)["name"]
            alerts[feed] = FeedAlert(
                kind="feed_silent", feed=feed, since=last_data,
                explanation=(f"{name} API answers polls (last OK {last_ok:%d %b %H:%M} UTC) but has returned no "
                             f"events for any parcel since {last_data:%d %b %H:%M} UTC ({silent_for:.0f} h)."),
            )
    return alerts


def late_events(events: list[Event], rules) -> set[str]:
    factor = rules["feed_health"]["late_event_factor"]
    return {e.event_id for e in events if e.lag_hours > factor * rules.feed(e.feed)["expected_lag_hours"]}


def next_feed(stage: str, shipment: dict, rules) -> str | None:
    f = rules.stage(stage)["next_feed"]
    return shipment["carrier"] if f == "carrier" else f


def relabel_candidate(shipment: dict, tl: Timeline, orphans: list[Event]) -> dict | None:
    """After handover, scans for an unlinked label of the same carrier to the same ZIP."""
    if not tl.current or tl.current.stage != "CARRIER_HANDOVER":
        return None
    hits = [o for o in orphans
            if o.feed == shipment["carrier"] and o.detail.get("dest_zip") == shipment["consignee"]["zip"]
            and o.occurred_at > tl.current.occurred_at]
    if not hits:
        return None
    hits.sort(key=lambda o: o.occurred_at)
    return {"tracking_id": hits[0].tracking_id,
            "evidence": [o.event_id for o in hits],
            "last_scan": {"location": hits[-1].location, "occurred_at": hits[-1].occurred_at.isoformat()},
            "match": "same carrier, same destination ZIP, first scan after our handover"}


def staleness(shipment: dict, tl: Timeline, store: Store, silent: dict[str, FeedAlert],
              candidate: dict | None) -> Stale:
    rules, now = store.rules, store.rules.now
    if not tl.current or tl.current.stage == "DELIVERED":
        return Stale(is_stale=False, kind="none", silence_hours=None, threshold_hours=None,
                     last_event_id=tl.last_activity.event_id if tl.last_activity else None,
                     explanation="delivered" if tl.current else "no events")
    last = tl.last_activity
    silence = hours(now - last.occurred_at)
    threshold = rules.stage(tl.current.stage)["max_silence_hours"]
    base = dict(silence_hours=silence, threshold_hours=threshold, last_event_id=last.event_id)

    if tl.active_exception and not tl.active_plan:
        return Stale(is_stale=False, kind="none", **base,
                     explanation=f"held: {tl.active_exception.code} reported, the reason for no movement is known")
    if tl.active_plan:
        planned = parse_utc(tl.active_plan.detail["planned_departure"])
        if planned > now:
            return Stale(is_stale=False, kind="none", **base,
                         explanation=f"waiting for the rebooked flight planned for {planned:%d %b %H:%M} UTC")
    if silence <= threshold:
        return Stale(is_stale=False, kind="none", **base, explanation=f"last event {silence:.0f} h ago, within {threshold} h")

    feed = next_feed(tl.current.stage, shipment, rules)
    lag = rules.feed(feed)["expected_lag_hours"]
    name = rules.feed(feed)["name"]
    if feed in silent:
        return Stale(is_stale=True, kind="feed_outage", **base,
                     explanation=f"no event for {silence:.0f} h, and {name} has sent no data for any parcel; "
                                 f"likely a feed problem, the parcel's position is unknown")
    if silence <= threshold + lag:
        return Stale(is_stale=True, kind="feed_lag", **base,
                     explanation=f"no event for {silence:.0f} h, but {name} normally delivers data up to {lag} h late; "
                                 f"newer scans are probably on their way")
    if candidate:
        return Stale(is_stale=True, kind="possible_relabel", **base,
                     explanation=f"no scan for our label in {silence:.0f} h, but {name} is scanning an unlinked "
                                 f"label {candidate['tracking_id']} to the same ZIP")
    return Stale(is_stale=True, kind="no_movement", **base,
                 explanation=f"no event for {silence:.0f} h, past the {threshold} h limit plus {lag} h normal "
                             f"feed delay; the parcel itself is likely not moving")


def node_backlog_alerts(candidates: dict[str, tuple[str, str, Event]], rules) -> dict[str, FeedAlert]:
    """candidates: ref -> (stage, location, last_activity) for parcels that are overdue, not moving and
    have no reported exception. >= min_shipments at the same stage+location, quiet within the window,
    is a node backlog. Exactly 2 is only a possible pattern."""
    cfg = rules["correlation"]
    groups = defaultdict(list)
    for ref, (stage, loc, last) in candidates.items():
        groups[(stage, loc)].append((ref, last))
    out = {}
    for (stage, loc), members in groups.items():
        members.sort(key=lambda m: m[1].occurred_at)
        spread = hours(members[-1][1].occurred_at - members[0][1].occurred_at)
        refs = [m[0] for m in members]
        if len(members) >= cfg["min_shipments"] and spread <= cfg["window_hours"]:
            alert = FeedAlert(kind="node_backlog", stage=stage, location=loc, refs=refs,
                              since=members[0][1].occurred_at,
                              explanation=(f"{len(refs)} parcels at {stage} in {loc} went quiet within {spread:.0f} h "
                                           f"of each other with no reported reason: likely a delay at {loc}, "
                                           f"not specific to one parcel. Cause not reported."))
        elif len(members) == 2:
            alert = FeedAlert(kind="possible_pattern", stage=stage, location=loc, refs=refs,
                              since=members[0][1].occurred_at,
                              explanation=f"2 parcels stuck at {stage} in {loc}. Too few to call it a pattern.")
        else:
            continue
        for r in refs:
            out[r] = alert
    return out
