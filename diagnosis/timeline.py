"""One clean timeline per shipment: sequence check, quarantine, gaps, current position."""

from dataclasses import dataclass, field

from .normalize import EXCEPTION, MILESTONE, PLAN, Event


@dataclass
class Timeline:
    kept: list[Event]
    quarantined: list[dict]          # {event, against, reason}
    gaps: list[dict]                 # {stage, reason}
    current: Event | None            # latest milestone
    last_activity: Event | None      # latest event of any kind
    active_exception: Event | None   # exception at the current stage, not yet resolved by a later milestone
    active_plan: Event | None        # partner plan (e.g. rebooking) after the exception
    last_scan: Event | None
    events_by_id: dict = field(default_factory=dict)


def consistent_subsequence(events: list[Event], idx: dict[str, int]) -> list[int]:
    """Largest set of events whose stages never go backwards in time.

    Longest non-decreasing subsequence over stage index. When two subsequences are equally
    long, keep the one that ends at the LOWER stage: we never claim progress that the
    other events contradict.
    """
    n = len(events)
    if n == 0:
        return []
    st = [idx[e.stage] for e in events]
    length = [1] * n
    prev = [-1] * n
    for i in range(n):
        for j in range(i):
            if st[j] <= st[i] and length[j] + 1 > length[i]:
                length[i], prev[i] = length[j] + 1, j
    best = max(length)
    end = min((i for i in range(n) if length[i] == best), key=lambda i: (st[i], -i))
    chain = []
    while end != -1:
        chain.append(end)
        end = prev[end]
    return chain[::-1]


def build_timeline(events: list[Event], rules) -> Timeline:
    idx = rules.stage_index
    keep_pos = set(consistent_subsequence(events, idx))
    kept = [e for i, e in enumerate(events) if i in keep_pos]

    quarantined = []
    for i, e in enumerate(events):
        if i in keep_pos:
            continue
        later_lower = next((k for k in kept if k.occurred_at > e.occurred_at and idx[k.stage] < idx[e.stage]), None)
        earlier_higher = next((k for k in reversed(kept)
                               if k.occurred_at < e.occurred_at and idx[k.stage] > idx[e.stage]), None)
        against = later_lower or earlier_higher
        if later_lower:
            reason = (f"{e.code} ({e.feed}) at {e.occurred_at:%d %b %H:%M} UTC is earlier than "
                      f"{against.code} ({against.feed}) at {against.occurred_at:%d %b %H:%M} UTC, "
                      f"which should come first")
        else:
            reason = f"{e.code} ({e.feed}) moves the parcel backwards after {against.code}"
        quarantined.append({"event": e, "against": against, "reason": reason})

    milestones = [e for e in kept if e.kind == MILESTONE]
    current = milestones[-1] if milestones else None

    gaps = []
    if current:
        seen = {e.stage for e in milestones}
        for s in rules.stages[: idx[current.stage]]:
            if s["code"] not in seen:
                gaps.append({"stage": s["code"],
                             "reason": f"no {s['code']} event received, but the parcel reached {current.stage}"})

    active_exception = active_plan = None
    if current:
        after = [e for e in kept if e.occurred_at >= current.occurred_at and e.stage == current.stage]
        excs = [e for e in after if e.kind == EXCEPTION]
        if excs:
            active_exception = excs[-1]
            plans = [e for e in after if e.kind == PLAN and e.occurred_at >= active_exception.occurred_at]
            active_plan = plans[-1] if plans else None

    scans = [e for e in kept if e.kind == "scan"]
    return Timeline(
        kept=kept,
        quarantined=quarantined,
        gaps=gaps,
        current=current,
        last_activity=kept[-1] if kept else None,
        active_exception=active_exception,
        active_plan=active_plan,
        last_scan=scans[-1] if scans else None,
        events_by_id={e.event_id: e for e in events},
    )
