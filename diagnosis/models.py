"""Diagnosis output. This JSON is the only thing the agent is allowed to see."""

from datetime import datetime

from pydantic import BaseModel


class Stage(BaseModel):
    code: str
    label: str
    since: datetime | None = None
    location: str | None = None
    event_id: str | None = None


class TimelineEntry(BaseModel):
    event_id: str
    code: str
    stage: str
    kind: str
    location: str
    occurred_at: datetime
    received_at: datetime
    feed: str
    lag_hours: float
    late_data: bool = False
    detail: dict = {}


class Conflict(BaseModel):
    event_id: str
    code: str
    feed: str
    occurred_at: datetime
    against_event_id: str | None
    reason: str


class Gap(BaseModel):
    stage: str
    reason: str


class Stale(BaseModel):
    is_stale: bool
    kind: str                 # none | feed_lag | feed_outage | no_movement | possible_relabel
    silence_hours: float | None
    threshold_hours: float | None
    last_event_id: str | None
    explanation: str


class Hold(BaseModel):
    kind: str                 # duty | docs
    detail: str
    since: datetime
    days_held: float
    days_left: float
    escalate: bool
    event_id: str


class Bottleneck(BaseModel):
    kind: str                 # see rules.yaml actions
    category: str             # movement | data | none
    stage: str | None = None
    party: str | None = None
    party_name: str | None = None
    location: str | None = None
    since: datetime | None = None
    detail: str | None = None
    evidence: list[str] = []


class Eta(BaseModel):
    likely: datetime | None
    worst: datetime | None
    basis: str                # schedule | if_released_now | rebooked_plan | if_moving_normally | not_estimable | delivered
    explanation: str


class ExpectedStage(BaseModel):
    by_p50: str | None
    by_p90: str | None


class FeedAlert(BaseModel):
    kind: str                 # feed_silent | node_backlog | possible_pattern | late_data
    feed: str | None = None
    stage: str | None = None
    location: str | None = None
    refs: list[str] = []
    since: datetime | None = None
    explanation: str


class Diagnosis(BaseModel):
    ref: str
    now: datetime
    ids: dict[str, str]
    carrier: str
    carrier_name: str
    consignee_city: str
    consignee_tz: str
    promised_date: str
    deadline: datetime
    current_stage: Stage | None
    expected_stage: ExpectedStage
    pace: str                 # on_schedule | slower_than_typical | behind_schedule | unknown
    status: str               # on_track | at_risk | will_miss | late | delivered | unknown
    status_reason: str
    eta: Eta
    bottleneck: Bottleneck
    stale: Stale
    hold: Hold | None = None
    relabel_candidate: dict | None = None
    feed_alerts: list[FeedAlert] = []
    conflicts: list[Conflict] = []
    gaps: list[Gap] = []
    duplicates_merged: list[dict] = []
    unknowns: list[str] = []
    actions: dict[str, str | None]
    escalate_to_human: bool
    escalation_reasons: list[str] = []
    prob_late_lognormal: float | None = None   # extra, never shown to customers
    timeline: list[TimelineEntry]
