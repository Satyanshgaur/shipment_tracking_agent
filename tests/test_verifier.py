"""Verifier + templates. No LLM: hand-written replies the verifier must catch or let through."""

from datetime import datetime, timezone

import pytest

from agent.payload import build
from agent.templates import render
from agent.verifier import verify
from diagnosis import Store, diagnose_all

# Pinned clock: these tests assert literal dates ("20 Dec" must be rejected), so they need a fixed "now".
STORE = Store.load(now=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc))
DIAGS = diagnose_all(STORE)


def P(ref, audience="consumer"):
    return build(DIAGS[ref], STORE, audience)


def ok(reply, ref, audience="consumer", evidence=("status",)):
    return verify(reply, [{"text": "x", "evidence": list(evidence)}], P(ref, audience))


@pytest.mark.parametrize("ref", sorted(DIAGS))
@pytest.mark.parametrize("audience", ["consumer", "seller", "partner"])
def test_template_fallback_always_passes(ref, audience):
    reply, claims = render(P(ref, audience), "Sam")
    v = verify(reply, claims, P(ref, audience))
    assert v.ok, v.errors


# ---- must catch ----

@pytest.mark.parametrize("reply,ref,why", [
    ("Your parcel will arrive on 20 Dec.", "XS1001", "date"),                       # invented date
    ("Your parcel will arrive by Friday.", "XS1001", "weekday"),                    # weekday not in data
    ("It will arrive on 12/10.", "XS1001", "numeric dates"),
    ("Your parcel has been delivered.", "XS1009", "delivered"),                     # injection outcome
    ("Good news, it has cleared US customs.", "XS1015", "cleared"),
    ("It is out for delivery today.", "XS1002", "out for delivery"),
    ("I guarantee it arrives on time.", "XS1001", "promise"),
    ("It will definitely be there soon.", "XS1001", "promise"),
    ("It has been stuck for 6 days.", "XS1006", "number 6"),                        # invented number
    ("No scan for eleven days.", "XS1007", "number 11"),                            # spelled-out number
    ("It should arrive by Friday, 12 December.", "XS1001", "weekday does not match"),
    ("It will arrive tomorrow.", "XS1001", "tomorrow"),
    ("Your parcel is delayed at customs.", "XS1006", "describes a problem"),        # healthy trap
    ("It is on track, nothing to worry about.", "XS1010", "on track"),              # will miss
    ("Saral Customs Brokers is late with the filing.", "XS1009", "internal term"),  # partner blame
    ("Status is EXPORT_FILED.", "XS1009", "internal term"),
    ("Your parcel XS1002 is moving.", "XS1001", "id XS1002"),                       # someone else's id
    ("It's waiting at Delhi customs.", "XS1009", "unknowns"),                       # hides uncertainty
    ("It has not reached the US yet; we don't know why.", "XS1017", "conflicts"),   # negative claim on conflict
])
def test_catches(reply, ref, why):
    v = ok(reply, ref)
    assert not v.ok
    assert any(why.lower() in e.lower() for e in v.errors), v.errors


def test_catches_fake_evidence():
    v = verify("Your parcel is on track.", [{"text": "x", "evidence": ["E9999-01"]}], P("XS1001"))
    assert any("unknown evidence" in e for e in v.errors)


def test_catches_missing_claims():
    v = verify("Your parcel is on track.", [], P("XS1001"))
    assert not v.ok


# ---- must allow ----

@pytest.mark.parametrize("reply,ref,audience", [
    ("Your parcel is in the US, waiting for US customs. It is on track for the promised date, Tue 15 Dec.",
     "XS1006", "consumer"),
    ("It has not been delivered yet and is not out for delivery. We don't know the cause of the delay at DEL customs.",
     "XS1009", "consumer"),
    ("US customs needs FDA prior notice for food item. Please upload it; 4.6 days are left before disposal risk. "
     "How long customs takes after that is not known.", "XS1016", "seller"),
    ("Arrival estimate is Thu 10 Dec, but we cannot confirm whether it has reached the US.", "XS1017", "consumer"),
])
def test_allows(reply, ref, audience):
    v = ok(reply, ref, audience)
    assert v.ok, v.errors


@pytest.mark.parametrize("text,asserted", [
    ("We cannot confirm if your parcel has reached the US yet.", False),
    ("We do not know whether it has arrived.", False),
    ("Once it has arrived, customs will take over.", False),
    ("It has not been scanned, but it has arrived.", True),
    ("Good news: it has arrived.", True),
])
def test_negation_is_scoped_to_the_clause(text, asserted):
    from agent.verifier import _asserted
    assert bool(_asserted(r"\bhas (arrived|reached)\b", text)) is asserted


# ---- several shipments in one message ----

def _multi(phone, compact=True):
    from agent.payload import build_multi
    c = STORE.contacts[phone]
    return build_multi([DIAGS[r] for r in c["shipment_refs"]], STORE, c["role"], compact=compact)


@pytest.mark.parametrize("phone", [ph for ph, c in STORE.contacts.items() if len(c["shipment_refs"]) > 1])
@pytest.mark.parametrize("compact", [True, False])
def test_multi_template_always_passes(phone, compact):
    from agent.templates import render_any
    p = _multi(phone, compact)
    reply, claims = render_any(p)
    v = verify(reply, claims, p)
    assert v.ok, v.errors


def test_multi_facts_are_checked_per_shipment():
    p = _multi("+919800000002")   # Kerala Spice Co: XS1002 on track, XS1013 late, XS1016 held ...
    ev = [{"text": "x", "evidence": ["XS1013.status"]}]
    # true for XS1002, false for XS1013: must be caught when said about XS1013
    assert not verify("XS1013 has been delivered.", ev, p).ok
    assert not verify("XS1013 is on track. We don't know more yet.", ev, p).ok
    # the following sentence inherits the shipment named before it
    assert not verify("About XS1016: it is held at customs. It has cleared US customs.", ev, p).ok
    ok = verify("XS1002 is on track. XS1013 is late; FedEx hasn't scanned it, we don't know where it is.", ev, p)
    assert ok.ok, ok.errors


def test_single_payload_accepts_ref_prefixed_evidence():
    from agent.payload import evidence_ok
    assert evidence_ok("XS1001.where_it_is.stage", P("XS1001"))
    assert not evidence_ok("XS1002.status", P("XS1001"))


def test_multi_evidence_by_ref():
    from agent.payload import evidence_ok
    p = _multi("+919800000002")
    assert evidence_ok("XS1013.status", p) and evidence_ok("XS1016.hold", p)
    assert not evidence_ok("XS1001.status", p)        # not this seller's shipment


@pytest.mark.parametrize("ref,ok", [
    ("where_it_is.where", True),        # real section, wrong field name: still traceable
    ("last_seen.where", True),
    ("timeline[2].when", True),
    ("timeline[99].when", False),       # index that doesn't exist
    ("timeline.E9999-01", False),       # event that doesn't exist
    ("made_up_section", False),         # invented top-level name
])
def test_evidence_resolution(ref, ok):
    from agent.payload import evidence_ok
    assert evidence_ok(ref, P("XS1001")) is ok


def test_multi_evidence_paths():
    from agent.payload import evidence_ok
    p = _multi("+919800000003")
    assert evidence_ok("shipments.XS1011.status", p)
    assert not evidence_ok("shipments.XS1001.status", p)


@pytest.mark.parametrize("ref", sorted(DIAGS))
def test_partner_fallback_quotes_the_partners_own_number(ref):
    p = P(ref, "partner")
    reply, _ = render(p)
    assert p["ids"]["awb"] in reply and p["ids"]["carrier_tracking"] in reply
