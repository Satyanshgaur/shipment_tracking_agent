"""Loads rules and mock partner data. Everything downstream works on a Store."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from .clock import clock_now

DATA = Path(__file__).resolve().parent.parent / "data"
LIVE_EVENTS = DATA.parent / "runs" / "live_events.jsonl"


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@dataclass
class Rules:
    raw: dict
    now: datetime
    stages: list[dict]
    stage_index: dict[str, int] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = DATA / "rules.yaml") -> "Rules":
        raw = yaml.safe_load(path.read_text())
        stages = raw["stages"]
        return cls(raw=raw, now=clock_now(), stages=stages,
                   stage_index={s["code"]: i for i, s in enumerate(stages)})

    def stage(self, code: str) -> dict:
        return self.stages[self.stage_index[code]]

    def feed(self, name: str) -> dict:
        return self.raw["feeds"][name]

    def __getitem__(self, key):
        return self.raw[key]


@dataclass
class Store:
    rules: Rules
    shipments: dict[str, dict]       # ref -> shipment
    events: list[dict]               # raw partner events, as received
    feeds: dict[str, dict]           # feed -> poll state
    contacts: dict[str, dict]        # phone -> contact
    alias: dict[str, str]            # any tracking id -> ref

    @classmethod
    def load(cls, now: datetime | None = None, live: bool | None = None) -> "Store":
        """Mock partner data built against `now` (default: the live clock, see clock.py).
        live: also load events injected while the system runs (runs/live_events.jsonl). Defaults to on for the
        live clock and off when `now` is given, so tests and evals never see demo events."""
        live = (now is None) if live is None else live
        from data.gen import build

        rules = Rules.load()
        if now is not None:
            rules.now = now
        blob = build(rules.now)
        # events injected while the system runs (python -m agent.notify --scan ...), as a partner feed would
        if live and LIVE_EVENTS.exists():
            blob["events"] += [json.loads(line) for line in LIVE_EVENTS.read_text().splitlines() if line.strip()]
        shipments = {s["ref"]: s for s in blob["shipments"]}
        alias = {tid: s["ref"] for s in shipments.values() for tid in s["ids"].values()}
        return cls(rules=rules, shipments=shipments, events=blob["events"], feeds=blob["feeds"],
                   contacts=blob["contacts"], alias=alias)

    def tracking_id_for(self, ref: str, feed: str) -> str:
        """The id a given partner knows this shipment by."""
        ids = self.shipments[ref]["ids"]
        if feed in ("xindus_ops", "in_customs_broker"):
            return ids["xindus"]
        if feed in ("airline", "us_broker"):
            return ids["awb"]
        return ids["carrier"]

    def party_name(self, party: str) -> str:
        if party in self.rules["feeds"]:
            return self.rules.feed(party)["name"]
        return {"consumer": "the customer"}.get(party, party)
