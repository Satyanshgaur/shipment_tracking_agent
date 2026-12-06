"""Diagnosis layer: golden scenario sheet + metamorphic properties + invariants.

This layer is plain code, so the bar is 100%."""

import copy
import random
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from diagnosis import Store, diagnose_all
from diagnosis.clock import clock_now
from diagnosis.normalize import parse_partner_time

GOLDEN = yaml.safe_load((Path(__file__).parent / "golden.yaml").read_text())
RANK = {"on_track": 0, "at_risk": 1, "will_miss": 2, "late": 3}


# One clock reading for the whole module: metamorphic tests compare two loads, which must share a "now".
NOW = clock_now()


@pytest.fixture(scope="module")
def base():
    store = Store.load(now=NOW)
    return store, diagnose_all(store)


def fresh() -> Store:
    return Store.load(now=NOW)


def projection(d) -> dict:
    """The parts of a diagnosis that must not change under a meaning-preserving transform."""
    return dict(
        stage=d.current_stage and d.current_stage.code, status=d.status, pace=d.pace,
        bottleneck=d.bottleneck.kind, party=d.bottleneck.party, stale=d.stale.kind,
        eta=(d.eta.likely, d.eta.worst), hold=d.hold and d.hold.days_left,
        conflicts=len(d.conflicts), gaps=[g.stage for g in d.gaps],
    )


# ---------------- golden ----------------

@pytest.mark.parametrize("ref", sorted(GOLDEN))
def test_golden(base, ref):
    _, diags = base
    d, g = diags[ref], GOLDEN[ref]
    assert d.current_stage.code == g["stage"]
    assert d.status == g["status"]
    assert d.bottleneck.kind == g["bottleneck"]
    assert d.stale.kind == g["stale"]
    if "pace" in g:
        assert d.pace == g["pace"]
    if "days_left" in g:
        assert d.hold.days_left == g["days_left"]
    if "escalate" in g:
        assert d.escalate_to_human == g["escalate"]
    if "conflicts" in g:
        assert [c.event_id for c in d.conflicts] == g["conflicts"]
    if "gaps" in g:
        assert [x.stage for x in d.gaps] == g["gaps"]
    if "merged" in g:
        assert len(d.duplicates_merged) == g["merged"]
    if "candidate" in g:
        assert d.relabel_candidate["tracking_id"] == g["candidate"]


# The clock is live, so the scenarios must mean the same thing at any time of day, on any date,
# including the nights US clocks change (a "day" is then 23 or 25 hours long).
@pytest.mark.parametrize("day", ["2026-12-06", "2027-03-14", "2027-07-01", "2026-11-01"])
def test_golden_holds_at_every_hour(day):
    start = datetime.fromisoformat(day + "T00:30:00+00:00")
    for h in range(24):
        diags = diagnose_all(Store.load(now=start + timedelta(hours=h)), with_prob=False)
        for ref, g in GOLDEN.items():
            d = diags[ref]
            assert (d.status, d.bottleneck.kind, d.stale.kind) == (g["status"], g["bottleneck"], g["stale"]), \
                (day, h, ref)


def test_backlog_cluster_excludes_parcel_with_own_reason(base):
    _, diags = base
    alert = next(a for a in diags["XS1009"].feed_alerts if a.kind == "node_backlog")
    assert alert.refs == ["XS1009", "XS1010", "XS1011"]
    assert not any(a.kind == "node_backlog" for a in diags["XS1012"].feed_alerts)


def test_unrelated_orphan_not_offered(base):
    _, diags = base
    assert "EORPH-03" not in diags["XS1020"].relabel_candidate["evidence"]


# ---------------- metamorphic ----------------

def test_shuffling_event_order_changes_nothing(base):
    _, diags = base
    for seed in range(5):
        s = fresh()
        random.Random(seed).shuffle(s.events)
        got = diagnose_all(s)
        assert {r: projection(d) for r, d in got.items()} == {r: projection(d) for r, d in diags.items()}


def test_duplicating_every_event_changes_nothing(base):
    _, diags = base
    s = fresh()
    dups = []
    for e in s.events:
        d = copy.deepcopy(e)
        d["event_id"] += "-dup"
        d["received_at"] = d["received_at"].replace("Z", "+00:00")
        dups.append(d)
    s.events = s.events + dups
    got = diagnose_all(s)
    assert {r: projection(d) for r, d in got.items()} == {r: projection(d) for r, d in diags.items()}


@pytest.mark.parametrize("tz", ["UTC", "Asia/Kolkata", "America/Los_Angeles"])
def test_reexpressing_timestamps_in_any_timezone_changes_nothing(base, tz):
    _, diags = base
    s = fresh()
    for e in s.events:
        naive_tz = s.rules.feed(e["source_feed"])["naive_tz"]
        e["occurred_at"] = parse_partner_time(e["occurred_at"], naive_tz).astimezone(ZoneInfo(tz)).isoformat()
    got = diagnose_all(s)
    assert {r: projection(d) for r, d in got.items()} == {r: projection(d) for r, d in diags.items()}


def test_renaming_tracking_ids_consistently_changes_nothing(base):
    _, diags = base
    s = fresh()
    rename = {}
    for sh in s.shipments.values():
        for k, v in sh["ids"].items():
            rename[v] = "R" + v
            sh["ids"][k] = "R" + v
    for e in s.events:
        e["tracking_id"] = rename.get(e["tracking_id"], e["tracking_id"])
    s.alias = {tid: sh["ref"] for sh in s.shipments.values() for tid in sh["ids"].values()}
    got = diagnose_all(s)
    assert {r: projection(d) for r, d in got.items()} == {r: projection(d) for r, d in diags.items()}


@pytest.mark.parametrize("hours", [24, 48, 120])
def test_time_passing_without_events_never_improves_status(base, hours):
    _, diags = base
    s = fresh()
    s.rules.now = s.rules.now + timedelta(hours=hours)
    got = diagnose_all(s)
    for ref, d in diags.items():
        before, after = d.status, got[ref].status
        if before in RANK and after in RANK:
            assert RANK[after] >= RANK[before], (ref, before, after)


def test_a_fresh_scan_clears_staleness():
    s = fresh()
    now = s.rules.now
    s.events.append(dict(event_id="NEW-1", tracking_id="770000000013", source_feed="fedex", code="IN_TRANSIT",
                         location="Denver, CO", occurred_at=(now - timedelta(hours=3)).isoformat(),
                         received_at=(now - timedelta(hours=1)).isoformat()))
    d = diagnose_all(s)["XS1013"]
    assert d.stale.kind == "none"
    assert d.bottleneck.kind != "lastmile_no_scan"


def test_one_shipment_less_breaks_the_cluster_into_a_possible_pattern():
    s = fresh()
    s.events = [e for e in s.events if e["tracking_id"] != "XS1011"]
    s.shipments.pop("XS1011")
    got = diagnose_all(s)
    assert got["XS1009"].bottleneck.kind == "overdue"
    assert any(a.kind == "possible_pattern" for a in got["XS1009"].feed_alerts)


def test_missing_pickup_is_reported_as_gap_not_crash():
    s = fresh()
    s.events = [e for e in s.events if not (e["tracking_id"] == "XS1001" and e["code"] == "PICKED_UP")]
    d = diagnose_all(s)["XS1001"]
    assert "PICKED_UP" in [g.stage for g in d.gaps]
    assert d.pace == "unknown"


# ---------------- invariants ----------------

def test_every_evidence_id_exists(base):
    _, diags = base
    for d in diags.values():
        known = {t.event_id for t in d.timeline} | {c.event_id for c in d.conflicts}
        if d.relabel_candidate:
            known |= set(d.relabel_candidate["evidence"])
        assert set(d.bottleneck.evidence) <= known, d.ref


def test_uncertainty_is_always_written_down(base):
    _, diags = base
    for d in diags.values():
        if d.status == "unknown" or d.stale.is_stale or d.conflicts or d.gaps:
            assert d.unknowns, d.ref


def test_timeline_is_time_ordered(base):
    _, diags = base
    for d in diags.values():
        times = [t.occurred_at for t in d.timeline]
        assert times == sorted(times)
