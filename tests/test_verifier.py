"""Verifier + templates. No LLM: hand-written replies the verifier must catch or let through."""

import pytest

from agent.payload import build
from agent.templates import render
from agent.verifier import verify
from diagnosis import Store, diagnose_all

STORE = Store.load()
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
