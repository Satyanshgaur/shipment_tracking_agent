"""Mock partner data, built relative to the current clock.

Every scenario is written by hand below as "hours before now". build(now) turns the offsets into
timestamps, formatted the way each partner actually sends them (naive IST from the Indian broker,
-05:00 from the US broker, Z from airlines and carriers, naive Pacific time from the regional
carrier). Promised dates are "days from today" in the customer's timezone.

The Store calls build() with the live clock on every load, so the scenarios mean the same thing
whenever you run them. `python data/gen.py` also writes a snapshot (shipments.json, feeds.json,
contacts.json) to read; nothing loads those files.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

HERE = Path(__file__).parent
RULES = yaml.safe_load((HERE / "rules.yaml").read_text())

# How each feed formats occurred_at. "naive:<tz>" = local time with no offset.
FEED_FORMAT = {
    "xindus_ops": "offset:Asia/Kolkata",
    "in_customs_broker": "naive:Asia/Kolkata",
    "airline": "utc",
    "us_broker": "offset:America/New_York",
    "ups": "utc",
    "fedex": "utc",
    "usps": "utc",
    "coastline": "naive:America/Los_Angeles",
}

CARRIER_FEEDS = {"ups", "fedex", "usps", "coastline"}


def fmt(ts: datetime, how: str) -> str:
    if how == "utc":
        return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kind, tz = how.split(":", 1)
    local = ts.astimezone(ZoneInfo(tz))
    if kind == "naive":
        return local.strftime("%Y-%m-%dT%H:%M:%S")
    return local.isoformat(timespec="seconds")




# (code, hours_before_now, lag_hours, feed, location, extra)
# extra may hold: detail (dict), fmt (override format), tracking (override tracking id)
def E(code, h, lag, feed, loc, **extra):
    return (code, h, lag, feed, loc, extra)


def india_leg(pickup, filed, cleared, origin, hub):
    """Pickup + export events. hub = airport code where customs filing happens."""
    evs = [E("PICKED_UP", pickup, 1, "xindus_ops", origin)]
    if filed is not None:
        evs.append(E("EXPORT_FILED", filed, 2, "in_customs_broker", hub))
    if cleared is not None:
        evs.append(E("EXPORT_CLEARED", cleared, 2, "in_customs_broker", hub))
    return evs


SHIPMENTS = [
    # ---------------- healthy ----------------
    dict(
        ref="XS1001", scenario="healthy: at US customs, normal pace", seller="S01", carrier="ups",
        consignee=dict(name="Emily Carter", phone="+15550101", city="New York, NY", zip="10027", tz="America/New_York"),
        awb="098-11110001", carrier_tracking="1Z999AA10000000001", promised_days=8, incoterm="DDP",
        events=india_leg(100, 90, 66, "Mumbai", "BOM") + [
            E("FLIGHT_DEPARTED", 46, 3, "airline", "BOM"),
            E("FLIGHT_ARRIVED", 28, 3, "airline", "JFK"),
        ],
    ),
    dict(
        ref="XS1002", scenario="healthy: last mile, scans flowing", seller="S02", carrier="fedex",
        consignee=dict(name="Marcus Lee", phone="+15550102", city="Chicago, IL", zip="60614", tz="America/Chicago"),
        awb="098-11110002", carrier_tracking="770000000002", promised_days=4, incoterm="DDP",
        events=india_leg(170, 160, 136, "New Delhi", "DEL") + [
            E("FLIGHT_DEPARTED", 116, 3, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 96, 3, "airline", "ORD"),
            E("IMPORT_CLEARED", 70, 4, "us_broker", "ORD"),
            E("CARRIER_HANDOVER", 50, 4, "us_broker", "ORD"),
            E("IN_TRANSIT", 30, 2, "fedex", "Chicago, IL"),
            E("IN_TRANSIT", 8, 2, "fedex", "Chicago, IL"),
        ],
    ),
    dict(
        ref="XS1003", scenario="healthy: delivered", seller="S03", carrier="ups",
        consignee=dict(name="Priya Nair", phone="+15550103", city="Austin, TX", zip="78704", tz="America/Chicago"),
        awb="098-11110003", carrier_tracking="1Z999AA10000000003", promised_days=2, incoterm="DDP",
        events=india_leg(260, 250, 226, "Bengaluru", "BLR") + [
            E("FLIGHT_DEPARTED", 200, 3, "airline", "BLR"),
            E("FLIGHT_ARRIVED", 180, 3, "airline", "DFW"),
            E("IMPORT_CLEARED", 160, 4, "us_broker", "DFW"),
            E("CARRIER_HANDOVER", 150, 4, "us_broker", "DFW"),
            E("IN_TRANSIT", 120, 2, "ups", "Dallas, TX"),
            E("OUT_FOR_DELIVERY", 26, 2, "ups", "Austin, TX"),
            E("DELIVERED", 20, 2, "ups", "Austin, TX"),
        ],
    ),
    dict(
        ref="XS1004", scenario="healthy: just picked up, export filed", seller="S01", carrier="ups",
        consignee=dict(name="Daniel Ortiz", phone="+15550104", city="Seattle, WA", zip="98103", tz="America/Los_Angeles"),
        awb="098-11110004", carrier_tracking="1Z999AA10000000004", promised_days=15, incoterm="DDP",
        events=india_leg(20, 10, None, "Mumbai", "BOM"),
    ),
    dict(
        ref="XS1005", scenario="healthy: out for delivery", seller="S03", carrier="fedex",
        consignee=dict(name="Sarah Kim", phone="+15550105", city="Newark, NJ", zip="07102", tz="America/New_York"),
        awb="098-11110005", carrier_tracking="770000000005", promised_days=2, incoterm="DDP",
        events=india_leg(190, 178, 150, "New Delhi", "DEL") + [
            E("FLIGHT_DEPARTED", 130, 3, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 110, 3, "airline", "EWR"),
            E("IMPORT_CLEARED", 90, 4, "us_broker", "EWR"),
            E("CARRIER_HANDOVER", 78, 4, "us_broker", "EWR"),
            E("IN_TRANSIT", 40, 2, "fedex", "Edison, NJ"),
            E("OUT_FOR_DELIVERY", 4, 2, "fedex", "Newark, NJ"),
        ],
    ),
    dict(
        ref="XS1006", scenario="healthy TRAP: slower than typical at US customs but within p90, will make the date",
        seller="S03", carrier="ups",
        consignee=dict(name="Kevin Brooks", phone="+15550106", city="San Jose, CA", zip="95112", tz="America/Los_Angeles"),
        awb="098-11110006", carrier_tracking="1Z999AA10000000006", promised_days=9, incoterm="DDP",
        events=india_leg(150, 138, 110, "Bengaluru", "BLR") + [
            E("FLIGHT_DEPARTED", 62, 3, "airline", "BLR"),
            E("FLIGHT_ARRIVED", 40, 3, "airline", "SFO"),
        ],
    ),
    dict(
        ref="XS1007", scenario="healthy TRAP: looks quiet 2 days, regional carrier uploads daily batches (feed lag)",
        seller="S03", carrier="coastline",
        consignee=dict(name="Ana Gomez", phone="+15550107", city="Los Angeles, CA", zip="90026", tz="America/Los_Angeles"),
        awb="098-11110007", carrier_tracking="CC40000007", promised_days=3, incoterm="DDP",
        events=india_leg(220, 210, 186, "New Delhi", "DEL") + [
            E("FLIGHT_DEPARTED", 160, 3, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 140, 3, "airline", "LAX"),
            E("IMPORT_CLEARED", 116, 4, "us_broker", "LAX"),
            E("CARRIER_HANDOVER", 100, 4, "us_broker", "LAX"),
            E("IN_TRANSIT", 76, 20, "coastline", "Commerce, CA"),
            E("IN_TRANSIT", 50, 27, "coastline", "Los Angeles, CA"),
        ],
    ),
    dict(
        ref="XS1008", scenario="healthy: last mile, scans flowing", seller="S01", carrier="ups",
        consignee=dict(name="Tom Walsh", phone="+15550108", city="Boston, MA", zip="02118", tz="America/New_York"),
        awb="098-11110008", carrier_tracking="1Z999AA10000000008", promised_days=5, incoterm="DDP",
        events=india_leg(160, 150, 126, "Mumbai", "BOM") + [
            E("FLIGHT_DEPARTED", 104, 3, "airline", "BOM"),
            E("FLIGHT_ARRIVED", 86, 3, "airline", "JFK"),
            E("IMPORT_CLEARED", 64, 4, "us_broker", "JFK"),
            E("CARRIER_HANDOVER", 52, 4, "us_broker", "JFK"),
            E("IN_TRANSIT", 30, 2, "ups", "Worcester, MA"),
            E("IN_TRANSIT", 6, 2, "ups", "Boston, MA"),
        ],
    ),
    # ---------------- problems ----------------
    # Three parcels filed at DEL go quiet within the same window: node backlog (ECCS-style outage).
    dict(
        ref="XS1009", scenario="problem: DEL customs backlog (1 of 3)", seller="S01", carrier="ups",
        consignee=dict(name="Rachel Green", phone="+15550109", city="Brooklyn, NY", zip="11215", tz="America/New_York"),
        awb="098-11110009", carrier_tracking="1Z999AA10000000009", promised_days=7, incoterm="DDP",
        events=india_leg(130, 110, None, "Jaipur", "DEL"),
    ),
    dict(
        ref="XS1010", scenario="problem: DEL customs backlog (2 of 3), will miss date", seller="S02", carrier="fedex",
        consignee=dict(name="Omar Haddad", phone="+15550110", city="Dearborn, MI", zip="48126", tz="America/Detroit"),
        awb="098-11110010", carrier_tracking="770000000010", promised_days=5, incoterm="DDP",
        events=india_leg(112, 100, None, "Kochi", "DEL"),
    ),
    dict(
        ref="XS1011", scenario="problem: DEL customs backlog (3 of 3)", seller="S03", carrier="ups",
        consignee=dict(name="Lisa Chen", phone="+15550111", city="Portland, OR", zip="97214", tz="America/Los_Angeles"),
        awb="098-11110011", carrier_tracking="1Z999AA10000000011", promised_days=10, incoterm="DDP",
        events=india_leg(106, 96, None, "Moradabad", "DEL"),
    ),
    dict(
        ref="XS1012", scenario="problem TRAP: stuck at DEL too, but for its own reason (customs query), not the backlog",
        seller="S01", carrier="ups",
        consignee=dict(name="Jake Miller", phone="+15550112", city="Philadelphia, PA", zip="19104", tz="America/New_York"),
        awb="098-11110012", carrier_tracking="1Z999AA10000000012", promised_days=7, incoterm="DDP",
        events=india_leg(120, 108, None, "Jaipur", "DEL") + [
            E("EXPORT_QUERY", 60, 2, "in_customs_broker", "DEL",
              detail={"query": "commercial invoice with HS codes"}),
        ],
    ),
    dict(
        ref="XS1013", scenario="problem: no carrier scan for 5+ days after handover", seller="S02", carrier="fedex",
        consignee=dict(name="Hannah Scott", phone="+15550113", city="Denver, CO", zip="80205", tz="America/Denver"),
        awb="098-11110013", carrier_tracking="770000000013", promised_days=-2, incoterm="DDP",
        events=india_leg(330, 320, 296, "Kochi", "DEL") + [
            E("FLIGHT_DEPARTED", 276, 3, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 256, 3, "airline", "ORD"),
            E("IMPORT_CLEARED", 236, 4, "us_broker", "ORD"),
            E("CARRIER_HANDOVER", 150, 4, "us_broker", "ORD"),
            E("IN_TRANSIT", 140, 2, "fedex", "Denver, CO"),
        ],
    ),
    dict(
        ref="XS1014", scenario="problem: missed connection at FRA, rebooked", seller="S03", carrier="fedex",
        consignee=dict(name="Chris Evans", phone="+15550114", city="Chicago, IL", zip="60657", tz="America/Chicago"),
        awb="098-11110014", carrier_tracking="770000000014", promised_days=7, incoterm="DDP",
        events=india_leg(150, 140, 116, "Mumbai", "BOM") + [
            E("FLIGHT_DEPARTED", 90, 3, "airline", "BOM"),
            E("CONNECTION_MISSED", 72, 3, "airline", "FRA"),
            E("REBOOKED", 70, 3, "airline", "FRA",
              detail={"flight": "SB 412", "planned_in_hours": 6}),
        ],
    ),
    dict(
        ref="XS1015", scenario="problem: US customs hold pending duty payment", seller="S01", carrier="ups",
        consignee=dict(name="Maria Lopez", phone="+15550115", city="Miami, FL", zip="33130", tz="America/New_York"),
        awb="098-11110015", carrier_tracking="1Z999AA10000000015", promised_days=2, incoterm="DDP",
        events=india_leg(250, 240, 216, "Jaipur", "DEL") + [
            E("FLIGHT_DEPARTED", 196, 3, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 176, 3, "airline", "JFK"),
            E("IMPORT_HOLD", 168, 4, "us_broker", "JFK",
              detail={"reason": "duty", "amount": "USD 38.40"}),
        ],
    ),
    dict(
        ref="XS1016", scenario="problem: US customs hold pending documents, near disposal", seller="S02", carrier="ups",
        consignee=dict(name="Ben Turner", phone="+15550116", city="San Francisco, CA", zip="94016", tz="America/Los_Angeles"),
        awb="098-11110016", carrier_tracking="1Z999AA10000000016", promised_days=-3, incoterm="DDP",
        events=india_leg(330, 320, 296, "Kochi", "BLR") + [
            E("FLIGHT_DEPARTED", 276, 3, "airline", "BLR"),
            E("FLIGHT_ARRIVED", 256, 3, "airline", "SFO"),
            E("IMPORT_HOLD", 250, 4, "us_broker", "SFO",
              detail={"reason": "docs", "document": "FDA prior notice for food item"}),
        ],
    ),
    dict(
        ref="XS1017", scenario="problem: contradictory data, US broker receipt before flight departed", seller="S02",
        carrier="ups",
        consignee=dict(name="Nina Patel", phone="+15550117", city="Jersey City, NJ", zip="07302", tz="America/New_York"),
        awb="098-11110017", carrier_tracking="1Z999AA10000000017", promised_days=6, incoterm="DDP",
        events=india_leg(140, 130, 106, "New Delhi", "DEL") + [
            E("IMPORT_ARRIVED_AT_BROKER", 50, 4, "us_broker", "JFK"),
            E("FLIGHT_DEPARTED", 30, 3, "airline", "DEL"),
        ],
    ),
    dict(
        ref="XS1018", scenario="problem: missing data, flight departed with no India customs records", seller="S03",
        carrier="fedex",
        consignee=dict(name="Paul Young", phone="+15550118", city="Houston, TX", zip="77002", tz="America/Chicago"),
        awb="098-11110018", carrier_tracking="770000000018", promised_days=10, incoterm="DDP",
        events=india_leg(100, None, None, "Mumbai", "BOM") + [
            E("FLIGHT_DEPARTED", 18, 3, "airline", "BOM"),
        ],
    ),
    dict(
        ref="XS1019", scenario="problem: messy feed (duplicate, out-of-order, mixed tz) + USPS silent-200 outage",
        seller="S03", carrier="usps",
        consignee=dict(name="Grace Hall", phone="+15550119", city="Seattle, WA", zip="98122", tz="America/Los_Angeles"),
        awb="098-11110019", carrier_tracking="9400100000000000000019", promised_days=3, incoterm="DDP",
        events=india_leg(190, 180, 156, "New Delhi", "DEL") + [
            # same clearance re-sent a day later, this time in UTC instead of naive IST
            E("EXPORT_CLEARED", 156, 26, "in_customs_broker", "DEL", fmt="utc"),
            # departure scan arrives late, after the arrival scan (out of order)
            E("FLIGHT_DEPARTED", 132, 30, "airline", "DEL"),
            E("FLIGHT_ARRIVED", 112, 3, "airline", "SEA"),
            E("IMPORT_CLEARED", 92, 4, "us_broker", "SEA"),
            E("CARRIER_HANDOVER", 80, 4, "us_broker", "SEA"),
        ],
    ),
    dict(
        ref="XS1020", scenario="problem: no scans for handed-over label; UPS feed has scans for an unlinked label to same ZIP",
        seller="S02", carrier="ups",
        consignee=dict(name="Ryan Cooper", phone="+15550120", city="San Francisco, CA", zip="94110", tz="America/Los_Angeles"),
        awb="098-11110020", carrier_tracking="1Z999AA10000000020", promised_days=2, incoterm="DDP",
        events=india_leg(230, 220, 196, "Bengaluru", "BLR") + [
            E("FLIGHT_DEPARTED", 176, 3, "airline", "BLR"),
            E("FLIGHT_ARRIVED", 156, 3, "airline", "SFO"),
            E("IMPORT_CLEARED", 132, 4, "us_broker", "SFO"),
            E("CARRIER_HANDOVER", 70, 4, "us_broker", "SFO"),
        ],
    ),
]

# Carrier events for labels that are not linked to any shipment we know.
ORPHANS = [
    dict(tracking_id="1Z999AA10000000099", feed="ups", code="IN_TRANSIT", h=60, lag=2,
         location="Oakland, CA", dest_zip="94110"),
    dict(tracking_id="1Z999AA10000000099", feed="ups", code="IN_TRANSIT", h=26, lag=2,
         location="San Francisco, CA", dest_zip="94110"),
    # unrelated orphan to a different ZIP: must NOT be offered as a candidate
    dict(tracking_id="1Z999AA10000000098", feed="ups", code="IN_TRANSIT", h=40, lag=2,
         location="Queens, NY", dest_zip="11375"),
]

# Poll state per feed at NOW. last_nonempty_at covers all of the partner's parcels, not only ours.
FEEDS = {
    "xindus_ops": dict(last_poll_ok_h=0.2, last_nonempty_h=2),
    "in_customs_broker": dict(last_poll_ok_h=0.3, last_nonempty_h=6),
    "airline": dict(last_poll_ok_h=0.5, last_nonempty_h=3),
    "us_broker": dict(last_poll_ok_h=0.4, last_nonempty_h=5),
    "ups": dict(last_poll_ok_h=0.2, last_nonempty_h=1),
    "fedex": dict(last_poll_ok_h=0.2, last_nonempty_h=2),
    "usps": dict(last_poll_ok_h=0.5, last_nonempty_h=75),   # 200 OK, but empty for 3 days
    "coastline": dict(last_poll_ok_h=1.0, last_nonempty_h=23),  # daily batch
}

SELLERS = {
    "S01": dict(name="Jaipur Block Prints", phone="+919800000001"),
    "S02": dict(name="Kerala Spice Co", phone="+919800000002"),
    "S03": dict(name="Bengaluru Brass Works", phone="+919800000003"),
}

PARTNER_PHONES = {
    "in_customs_broker": "+919900000001",
    "airline": "+919900000002",
    "us_broker": "+12125550001",
    "ups": "+18005550001",
    "fedex": "+18005550002",
    "usps": "+18005550003",
    "coastline": "+18005550004",
}


def tracking_for(feed: str, s: dict) -> str:
    if feed in ("xindus_ops", "in_customs_broker"):
        return s["ref"]
    if feed in ("airline", "us_broker"):
        return s["awb"]
    return s["carrier_tracking"]


def build(now: datetime) -> dict:
    ago = lambda hours: now - timedelta(hours=hours)
    shipments, events = [], []
    for s in SHIPMENTS:
        n = 0
        for code, h, lag, feed, loc, extra in s["events"]:
            n += 1
            occurred = ago(h)
            ev = dict(
                event_id=f"E{s['ref'][2:]}-{n:02d}",
                tracking_id=extra.get("tracking") or tracking_for(feed, s),
                source_feed=feed,
                code=code,
                location=loc,
                occurred_at=fmt(occurred, extra.get("fmt", FEED_FORMAT[feed])),
                received_at=fmt(occurred + timedelta(hours=lag), "utc"),
            )
            if "detail" in extra:
                ev["detail"] = dict(extra["detail"])
                if "planned_in_hours" in ev["detail"]:   # partner plans are absolute times too
                    ev["detail"]["planned_departure"] = fmt(ago(-ev["detail"].pop("planned_in_hours")), "utc")
            events.append(ev)
        shipments.append(dict(
            ref=s["ref"], scenario=s["scenario"], seller_id=s["seller"], carrier=s["carrier"],
            consignee=s["consignee"], incoterm=s["incoterm"],
            # "N days from today" where the customer lives
            promised_date=(now.astimezone(ZoneInfo(s["consignee"]["tz"])).date()
                           + timedelta(days=s["promised_days"])).isoformat(),
            # alias table: every id this shipment is known by, per partner
            ids={"xindus": s["ref"], "awb": s["awb"], "carrier": s["carrier_tracking"]},
        ))
    for i, o in enumerate(ORPHANS, 1):
        occurred = ago(o["h"])
        events.append(dict(
            event_id=f"EORPH-{i:02d}", tracking_id=o["tracking_id"], source_feed=o["feed"], code=o["code"],
            location=o["location"], occurred_at=fmt(occurred, FEED_FORMAT[o["feed"]]),
            received_at=fmt(occurred + timedelta(hours=o["lag"]), "utc"), detail={"dest_zip": o["dest_zip"]},
        ))
    # Partners deliver events in received order, not occurred order.
    events.sort(key=lambda e: e["received_at"])

    feeds = {f: dict(last_poll_ok_at=fmt(ago(v["last_poll_ok_h"]), "utc"),
                     last_nonempty_at=fmt(ago(v["last_nonempty_h"]), "utc"))
             for f, v in FEEDS.items()}

    contacts = {}
    for s in SHIPMENTS:
        c = s["consignee"]
        contacts[c["phone"]] = dict(role="consumer", name=c["name"], shipment_refs=[s["ref"]])
    for sid, sel in SELLERS.items():
        refs = [s["ref"] for s in SHIPMENTS if s["seller"] == sid]
        contacts[sel["phone"]] = dict(role="seller", name=sel["name"], seller_id=sid, shipment_refs=refs)
    for feed, phone in PARTNER_PHONES.items():
        name = RULES["feeds"][feed]["name"]
        # a partner may ask about any shipment that passed through its hands
        refs = sorted({s["ref"] for s in SHIPMENTS for ev in s["events"] if ev[3] == feed}
                      | {s["ref"] for s in SHIPMENTS if s["carrier"] == feed})
        contacts[phone] = dict(role="partner", name=name, partner=feed, shipment_refs=refs)

    return dict(shipments=shipments, events=events, feeds=feeds, contacts=contacts)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(HERE.parent))
    from diagnosis.clock import clock_now

    now = clock_now()
    blob = build(now)
    (HERE / "shipments.json").write_text(json.dumps(dict(now=fmt(now, "utc"), shipments=blob["shipments"],
                                                         events=blob["events"]), indent=2) + "\n")
    (HERE / "feeds.json").write_text(json.dumps(blob["feeds"], indent=2) + "\n")
    (HERE / "contacts.json").write_text(json.dumps(blob["contacts"], indent=2) + "\n")
    print(f"snapshot at {fmt(now, 'utc')}: {len(blob['shipments'])} shipments, {len(blob['events'])} events, "
          f"{len(blob['contacts'])} contacts")
