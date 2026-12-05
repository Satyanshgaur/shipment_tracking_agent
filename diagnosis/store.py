"""Loads rules and mock partner data. Everything downstream works on a Store."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

DATA = Path(__file__).resolve().parent.parent / "data"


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
        return cls(raw=raw, now=parse_utc(raw["now"]), stages=stages,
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
    def load(cls, data_dir: Path = DATA, now: datetime | None = None) -> "Store":
        rules = Rules.load(data_dir / "rules.yaml")
        if now is not None:
            rules.now = now
        blob = json.loads((data_dir / "shipments.json").read_text())
        shipments = {s["ref"]: s for s in blob["shipments"]}
        alias = {tid: s["ref"] for s in shipments.values() for tid in s["ids"].values()}
        return cls(
            rules=rules,
            shipments=shipments,
            events=blob["events"],
            feeds=json.loads((data_dir / "feeds.json").read_text()),
            contacts=json.loads((data_dir / "contacts.json").read_text()),
            alias=alias,
        )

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
