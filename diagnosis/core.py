"""Orchestration: raw partner data -> one Diagnosis per shipment."""

from collections import defaultdict
from datetime import datetime

from . import eta as eta_mod
from .health import (feed_silent_alerts, hours, late_events, next_feed, node_backlog_alerts,
                     relabel_candidate, staleness)
from .models import Bottleneck, Conflict, Diagnosis, FeedAlert, Gap, Hold, Stage, TimelineEntry
from .normalize import dedupe, normalize, sort_events
from .prob import prob_late
from .store import Store
from .timeline import Timeline, build_timeline

STALLED_KINDS = {"node_backlog", "export_query", "us_customs_hold_duty", "us_customs_hold_docs",
                 "overdue", "lastmile_no_scan", "missed_connection"}


def utc(dt: datetime | None) -> str:
    return f"{dt:%a %d %b %H:%M} UTC" if dt else "unknown"


def diagnose_all(store: Store, with_prob: bool = True) -> dict[str, Diagnosis]:
    rules, now = store.rules, store.rules.now
    events, merged = dedupe(normalize(store), rules["dedupe_tolerance_minutes"])
    late_ids = late_events(events, rules)

    by_ref, orphans = defaultdict(list), []
    for e in events:
        (by_ref[e.ref] if e.ref else orphans).append(e)
    ref_of = {e.event_id: e.ref for e in normalize(store)}
    merged_by_ref = defaultdict(list)
    for m in merged:
        merged_by_ref[ref_of[m["kept"]]].append(m)

    tls = {ref: build_timeline(sort_events(by_ref.get(ref, []), rules), rules) for ref in store.shipments}

    active_feeds = {next_feed(tl.current.stage, store.shipments[ref], rules)
                    for ref, tl in tls.items() if tl.current and tl.current.stage != "DELIVERED"}
    silent = feed_silent_alerts(store, active_feeds)

    cands, stales, backlog_in = {}, {}, {}
    for ref, tl in tls.items():
        s = store.shipments[ref]
        cands[ref] = relabel_candidate(s, tl, orphans)
        stales[ref] = staleness(s, tl, store, silent, cands[ref])
        if (tl.current and not tl.active_exception and stales[ref].kind == "no_movement"
                and is_overdue(tl, now, rules)):
            backlog_in[ref] = (tl.current.stage, tl.current.location, tl.last_activity)
    backlog = node_backlog_alerts(backlog_in, rules)

    return {ref: finalize(store, ref, tls[ref], stales[ref], cands[ref], silent, backlog.get(ref),
                          late_ids, merged_by_ref[ref], with_prob)
            for ref in store.shipments}


def diagnose(store: Store, ref: str) -> Diagnosis:
    return diagnose_all(store)[ref]


def is_overdue(tl: Timeline, now: datetime, rules) -> bool:
    cur = tl.current
    if not cur or cur.stage == "DELIVERED":
        return False
    return hours(now - cur.occurred_at) > rules.stage(cur.stage)["p90_hours"]


def pick_bottleneck(store, ref, tl, stale, cand, silent, backlog, conflict_ahead) -> Bottleneck:
    rules, s = store.rules, store.shipments[ref]
    cur, exc = tl.current, tl.active_exception
    carrier = s["carrier"]
    if cur is None:
        return Bottleneck(kind="missing_data", category="data", party="xindus_ops",
                          party_name=store.party_name("xindus_ops"), detail="no events at all")
    if cur.stage == "DELIVERED":
        return Bottleneck(kind="none", category="none", evidence=[cur.event_id])

    party = rules.stage(cur.stage)["party"]
    party = carrier if party == "carrier" else party
    common = dict(stage=cur.stage, party=party, party_name=store.party_name(party), location=cur.location)

    if exc is not None:
        if exc.code == "IMPORT_HOLD":
            reason = exc.detail["reason"]
            detail = exc.detail.get("amount") or exc.detail.get("document")
            return Bottleneck(kind=f"us_customs_hold_{reason}", category="movement", since=exc.occurred_at,
                              detail=detail, evidence=[cur.event_id, exc.event_id], **common)
        if exc.code == "EXPORT_QUERY":
            return Bottleneck(kind="export_query", category="movement", since=exc.occurred_at,
                              detail=exc.detail["query"], evidence=[cur.event_id, exc.event_id], **common)
        if exc.code == "CONNECTION_MISSED":
            plan = tl.active_plan
            detail = (f"{plan.detail['flight']} planned {utc(datetime.fromisoformat(plan.detail['planned_departure'].replace('Z', '+00:00')))}"
                      if plan else None)
            ev = [cur.event_id, exc.event_id] + ([plan.event_id] if plan else [])
            return Bottleneck(kind="missed_connection", category="movement", since=exc.occurred_at,
                              detail=detail, evidence=ev, **{**common, "location": exc.location})
    if stale.kind == "feed_outage":
        return Bottleneck(kind="feed_outage", category="data", stage=cur.stage, party=carrier,
                          party_name=store.party_name(carrier), location=cur.location,
                          since=silent[carrier].since, evidence=[cur.event_id])
    if stale.kind == "possible_relabel":
        return Bottleneck(kind="possible_relabel", category="data", since=cur.occurred_at,
                          detail=cand["tracking_id"], evidence=[cur.event_id] + cand["evidence"], **common)
    if backlog is not None and backlog.kind == "node_backlog":
        return Bottleneck(kind="node_backlog", category="movement", since=cur.occurred_at,
                          evidence=[cur.event_id], **common)
    if stale.kind == "no_movement" and cur.stage == "CARRIER_HANDOVER":
        last = tl.last_scan or cur
        return Bottleneck(kind="lastmile_no_scan", category="movement", since=last.occurred_at,
                          evidence=[last.event_id], **{**common, "location": last.location})
    if stale.kind == "no_movement" or is_overdue(tl, store.rules.now, rules):
        return Bottleneck(kind="overdue", category="movement", since=tl.last_activity.occurred_at,
                          evidence=[tl.last_activity.event_id], **common)
    if tl.quarantined:
        q = tl.quarantined[0]
        return Bottleneck(kind="data_conflict", category="data", stage=cur.stage, party=q["event"].feed,
                          party_name=store.party_name(q["event"].feed), location=q["event"].location,
                          since=cur.occurred_at, detail=q["reason"],
                          evidence=[q["event"].event_id] + ([q["against"].event_id] if q["against"] else []))
    if tl.gaps:
        return Bottleneck(kind="missing_data", category="data", stage=tl.gaps[0]["stage"],
                          party="in_customs_broker", party_name=store.party_name("in_customs_broker"),
                          detail=", ".join(g["stage"] for g in tl.gaps), evidence=[cur.event_id])
    return Bottleneck(kind="none", category="none", evidence=[cur.event_id])


def finalize(store: Store, ref: str, tl: Timeline, stale, cand, silent, backlog, late_ids, merged,
             with_prob: bool = True) -> Diagnosis:
    rules, now, s = store.rules, store.rules.now, store.shipments[ref]
    cur = tl.current
    idx = rules.stage_index
    deadline = eta_mod.deadline_utc(s["promised_date"], s["consignee"]["tz"])
    conflict_ahead = bool(cur) and any(idx[q["event"].stage] > idx[cur.stage] for q in tl.quarantined)

    bn = pick_bottleneck(store, ref, tl, stale, cand, silent, backlog, conflict_ahead)
    delivered = bool(cur) and cur.stage == "DELIVERED"
    unknown = bn.kind in ("feed_outage", "possible_relabel") or conflict_ahead
    stalled = bn.kind in STALLED_KINDS and not (bn.kind == "missed_connection" and tl.active_plan)

    if delivered:
        mode = "delivered"
    elif bn.kind == "lastmile_no_scan":
        mode = "not_estimable"
    elif unknown:
        mode = "if_moving_normally"
    elif bn.kind == "missed_connection" and tl.active_plan:
        mode = "rebooked_plan"
    elif stalled:
        mode = "if_released_now"
    else:
        mode = "schedule"
    eta = eta_mod.estimate(tl, rules, now, mode)
    status, status_reason = eta_mod.status_from(eta, deadline, now, stalled, unknown)

    pickup = next((e.occurred_at for e in tl.kept if e.stage == "PICKED_UP"), None)
    exp = eta_mod.expected_stage(pickup, now, rules)

    hold = None
    if tl.active_exception and tl.active_exception.code == "IMPORT_HOLD":
        x = tl.active_exception
        held = round(hours(now - x.occurred_at) / 24, 1)
        left = round(rules["holds"]["disposal_after_days"] - held, 1)
        hold = Hold(kind=x.detail["reason"], detail=x.detail.get("amount") or x.detail.get("document"),
                    since=x.occurred_at, days_held=held, days_left=left,
                    escalate=left <= rules["holds"]["escalate_when_days_left_at_most"], event_id=x.event_id)

    alerts = []
    if backlog:
        alerts.append(backlog)
    nf = next_feed(cur.stage, s, rules) if cur and not delivered else None
    if nf in silent:
        alerts.append(silent[nf])
    late_here = [e.event_id for e in tl.kept if e.event_id in late_ids]
    if late_here:
        alerts.append(FeedAlert(kind="late_data", refs=[ref],
                                explanation=f"events {', '.join(late_here)} reached us much later than the "
                                            f"partner's normal delay; they were sorted by when they happened"))

    prob = None
    if not with_prob:
        pass
    elif delivered:
        prob = 0.0
    elif status == "late":
        prob = 1.0
    elif mode in ("schedule", "if_moving_normally", "rebooked_plan", "if_released_now") and not hold \
            and bn.kind != "export_query":
        start = eta.likely and tl.active_plan and datetime.fromisoformat(
            tl.active_plan.detail["planned_departure"].replace("Z", "+00:00"))
        prob = prob_late(cur.stage, cur.occurred_at, now, deadline, rules, start=start or None)

    d = Diagnosis(
        ref=ref, now=now, ids=s["ids"], carrier=s["carrier"], carrier_name=store.party_name(s["carrier"]),
        consignee_city=s["consignee"]["city"], consignee_tz=s["consignee"]["tz"],
        promised_date=s["promised_date"], deadline=deadline,
        current_stage=Stage(code=cur.stage, label=rules.stage(cur.stage)["label"], since=cur.occurred_at,
                            location=cur.location, event_id=cur.event_id) if cur else None,
        expected_stage=exp, pace=eta_mod.pace(cur.stage if cur else None, exp, rules),
        status=status, status_reason=status_reason, eta=eta, bottleneck=bn, stale=stale, hold=hold,
        relabel_candidate=cand if bn.kind == "possible_relabel" else None,
        feed_alerts=alerts,
        conflicts=[Conflict(event_id=q["event"].event_id, code=q["event"].code, feed=q["event"].feed,
                            occurred_at=q["event"].occurred_at,
                            against_event_id=q["against"].event_id if q["against"] else None,
                            reason=q["reason"]) for q in tl.quarantined],
        gaps=[Gap(**g) for g in tl.gaps],
        duplicates_merged=merged,
        unknowns=[], actions={}, escalate_to_human=False,
        prob_late_lognormal=prob,
        timeline=[TimelineEntry(event_id=e.event_id, code=e.code, stage=e.stage, kind=e.kind, location=e.location,
                                occurred_at=e.occurred_at, received_at=e.received_at, feed=e.feed,
                                lag_hours=round(e.lag_hours, 1), late_data=e.event_id in late_ids,
                                detail=e.detail) for e in tl.kept],
    )
    d.unknowns = unknowns_for(d, store, tl)
    d.actions = actions_for(d, store, tl)
    reasons = []
    if hold and hold.escalate:
        reasons.append(f"{hold.days_left} days left before disposal risk")
    if status == "late":
        reasons.append("promised date passed")
    if d.conflicts:
        reasons.append("partner data conflicts")
    if bn.kind == "lastmile_no_scan":
        reasons.append("possible lost parcel")
    d.escalate_to_human, d.escalation_reasons = bool(reasons), reasons
    return d


def unknowns_for(d: Diagnosis, store: Store, tl: Timeline) -> list[str]:
    bn, out = d.bottleneck, []
    if bn.kind == "node_backlog":
        out.append(f"The cause of the delay at {bn.location} customs has not been reported.")
    if bn.kind in ("overdue",):
        out.append("The reason for the delay has not been reported.")
    if bn.kind == "lastmile_no_scan":
        out.append(f"{d.carrier_name} has not scanned the parcel since {utc(bn.since)}; where it is now is unknown.")
    if bn.kind == "feed_outage":
        out.append(f"{d.carrier_name} has sent no tracking data for any parcel since {utc(bn.since)}, "
                   f"so where the parcel is now is unknown.")
    if bn.kind == "possible_relabel":
        out.append(f"Whether label {bn.detail} is a replacement for {d.ids['carrier']} is not confirmed.")
    if bn.kind == "missed_connection" and tl.active_plan:
        plan = tl.active_plan.detail
        planned = datetime.fromisoformat(plan["planned_departure"].replace("Z", "+00:00"))
        out.append(f"The airline plans to fly it on {plan['flight']} departing {utc(planned)}; no departure scan "
                   f"has confirmed that yet.")
    if d.stale.kind == "feed_lag":
        lag = store.rules.feed(store.shipments[d.ref]["carrier"])["expected_lag_hours"]
        out.append(f"{d.carrier_name} sends scans in batches up to {lag} hours late, so newer scans may not "
                   f"have reached us yet.")
    for c in d.conflicts:
        out.append(f"Partner data disagrees: {c.reason}. We cannot confirm the later stage.")
    if d.gaps:
        out.append(f"No records received for: {', '.join(g.stage for g in d.gaps)}. These steps are inferred "
                   f"from later events.")
    if bn.kind in ("export_query", "us_customs_hold_docs", "us_customs_hold_duty"):
        out.append("How long customs will take after the issue is resolved is not known.")
    return out


def actions_for(d: Diagnosis, store: Store, tl: Timeline) -> dict:
    bn = d.bottleneck
    tmpl = store.rules["actions"].get(bn.kind) or store.rules["actions"]["none"]
    party = bn.party if bn.party in store.rules["feeds"] else None
    ctx = dict(
        location=bn.location or "", since=utc(bn.since), detail=bn.detail or "",
        party_name=bn.party_name or "", tracking_id=store.tracking_id_for(d.ref, party) if party else d.ref,
        last_event=(tl.last_scan or tl.current).code if tl.current else "",
        days_left=d.hold.days_left if d.hold else "",
        conflict_event=d.conflicts[0].code if d.conflicts else "",
        conflict_time=utc(d.conflicts[0].occurred_at) if d.conflicts else "",
        feed_silent_since=utc(bn.since), candidate=bn.detail or "",
    )
    return {aud: (t.format(**ctx) if t else None) for aud, t in tmpl.items()}
