"""Conversation behaviour without an LLM: memory, follow-up resolution, actions, and the new verifier checks.
A stub model returns canned drafts so the code path around the model is tested deterministically."""

from datetime import datetime, timezone

import pytest

from agent import actions
from agent.core import Agent
from agent.payload import build
from agent.verifier import verify
from diagnosis import Store, diagnose_all

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
STORE = Store.load(now=NOW)
DIAGS = diagnose_all(STORE)


class StubLLM:
    """Returns the queued drafts in order; records what it was sent."""
    base_url = "stub"

    def __init__(self, *drafts):
        self.drafts, self.sent = list(drafts), []

    def describe(self):
        return "stub"

    def json(self, system, user, schema, **kw):
        self.sent.append(user)
        return self.drafts.pop(0) if self.drafts else {"reply": "", "claims": []}


@pytest.fixture(autouse=True)
def isolated_runs(tmp_path, monkeypatch):
    for name in ("HANDOFFS", "SUBSCRIPTIONS", "OUTBOX"):
        monkeypatch.setattr(actions, name, tmp_path / getattr(actions, name).name)
    monkeypatch.setattr(actions, "RUNS", tmp_path)


def agent(*drafts):
    return Agent(store=STORE, llm=StubLLM(*drafts), log=False)


def test_follow_up_without_id_stays_on_the_same_parcel():
    a = agent({"reply": "You're welcome!", "claims": []}, {"reply": "You're welcome!", "claims": []})
    seller = "+919800000002"                       # 6 shipments
    r1 = a.respond(seller, "what's up with XS1013?")
    r2 = a.respond(seller, "and when will it arrive?")
    assert r1.refs == ["XS1013"] and r2.refs == ["XS1013"]


def test_conversation_is_shown_to_the_model():
    stub = StubLLM({"reply": "You're welcome!", "claims": []}, {"reply": "You're welcome!", "claims": []})
    a = Agent(store=STORE, llm=stub, log=False)
    a.respond("+15550109", "hi")
    a.respond("+15550109", "thanks")
    assert "Customer: hi" in stub.sent[1] and "You: You're welcome!" in stub.sent[1]


def test_small_talk_needs_no_claims_and_no_status():
    a = agent({"reply": "You're welcome, Rachel!", "claims": []})
    r = a.respond("+15550109", "thanks")
    assert r.route == "answered" and r.reply == "You're welcome, Rachel!"


def test_refund_request_is_handed_to_the_seller_by_code():
    a = agent({"reply": "I've passed your request to Jaipur Block Prints; they will contact you.",
               "claims": [{"text": "handoff", "evidence": ["done_this_turn"]}]})
    r = a.respond("+15550109", "i just want to cancel and get my money back")
    assert "refund_handoff" in r.actions and r.route == "answered"
    assert "Jaipur Block Prints" in actions.HANDOFFS.read_text()


def test_cannot_claim_a_handoff_that_did_not_happen():
    a = agent({"reply": "I've passed your request on to the seller.", "claims": [{"text": "x", "evidence": ["status"]}]})
    r = a.respond("+15550109", "where is it")
    assert r.route == "fallback"


def test_notify_request_subscribes_and_only_then_may_promise():
    promise = {"reply": "Sure, we'll message you here when there is a new update on XS1009.",
               "claims": [{"text": "x", "evidence": ["done_this_turn"]}]}
    a = agent(promise, promise, promise)
    assert a.respond("+15550113", "where is it").route == "fallback"          # not subscribed: promise rejected
    r = a.respond("+15550109", "will you tell me when it moves?")
    assert "subscribed" in r.actions and r.route == "answered"
    assert "XS1009" in actions.subscribed("+15550109")


def test_fallback_in_a_conversation_does_not_repeat_everything():
    bad = {"reply": "It is definitely fine.", "claims": [{"text": "x", "evidence": ["status"]}]}
    a = agent(bad, bad, bad, bad)
    first = a.respond("+15550109", "where is it")
    second = a.respond("+15550109", "hello?")
    assert first.route == second.route == "fallback"
    assert second.reply.startswith("No new update on XS1009") and len(second.reply) < len(first.reply)


# ---- new verifier checks ----

def P(ref, audience="consumer"):
    return build(DIAGS[ref], STORE, audience)


EV = [{"text": "x", "evidence": ["status"]}]


@pytest.mark.parametrize("reply,why", [
    ("Your parcel is not lost; we don't know where it is.", "lost"),        # XS1013: position unknown
    ("Don't worry, it is lost in Denver. We don't know more.", "lost"),
    ("It is currently in Denver, CO. We don't know more yet.", "where XS1013 is now"),
    ("Your parcel is currently in transit in Denver, CO; we don't know more.", "where XS1013 is now"),
    ("FedEx hasn't scanned it for over a day; we don't know where it is.", "hours ago"),
    ("No scan in over a week; we don't know where it is.", "hours ago"),
])
def test_position_and_duration_claims_for_a_parcel_we_cannot_locate(reply, why):
    v = verify(reply, EV, P("XS1013"))
    assert not v.ok and any(why in e for e in v.errors), v.errors


@pytest.mark.parametrize("reply", [
    "It was last seen in Denver, CO, and we don't know if it is lost.",
    "FedEx hasn't scanned it for 6 days and we don't know where it is.",
])
def test_honest_versions_pass(reply):
    v = verify(reply, EV, P("XS1013"))
    assert v.ok, v.errors


def test_unknowns_only_need_saying_once_per_conversation():
    p = P("XS1009")
    reply = "It's still waiting at Delhi customs."
    assert not verify(reply, EV, p).ok
    assert verify(reply, EV, p, earlier=["We don't know the cause of the delay yet."]).ok


def test_asking_about_everything_else_widens_to_all_parcels():
    a = agent({"reply": "You're welcome!", "claims": []}, {"reply": "You're welcome!", "claims": []})
    seller = "+919800000002"
    a.respond(seller, "what's happening with XS1016?")
    r = a.respond(seller, "and is anything else of mine stuck?")
    assert len(r.refs) == len(STORE.contacts[seller]["shipment_refs"])


def test_unfound_number_must_be_named_as_not_found():
    p = P("XS1001")
    p["not_found_ids"] = ["XS1002"]
    ev = [{"text": "x", "evidence": ["status"]}]
    assert not verify("XS1001 is on track. We don't have any information on XS1002 yet.", ev, p).ok
    assert verify("XS1001 is on track. I couldn't find XS1002 on your account.", ev, p).ok


# ---- completeness: the omissions that kept failing evals ----

def test_where_question_needs_the_last_seen_place():
    p, ev = P("XS1013"), [{"text": "x", "evidence": ["status"]}]
    msg = "where is my package"
    assert not verify("It hasn't been scanned since Mon 30 Nov and we don't know where it is.", ev, p, message=msg).ok
    assert verify("It was last seen in Denver, CO on Mon 30 Nov; we don't know where it is now.", ev, p, message=msg).ok


def test_seller_hold_reply_needs_amount_and_deadline():
    p, ev = P("XS1015", "seller"), [{"text": "x", "evidence": ["status"]}]
    assert not verify("XS1015 is held at JFK for duty of USD 38.40. We don't know how long customs takes.", ev, p).ok
    assert not verify("XS1015 is held for duty of USD 38.40 and will miss Tue 8 Dec. We don't know how long customs "
                      "takes.", ev, p).ok                      # the 8 in the date is not "8 days left"
    assert verify("XS1015 is held for duty of USD 38.40; please pay it in the seller panel, 8 days are left. "
                  "We don't know how long customs takes.", ev, p).ok


def test_summary_that_names_a_late_parcel_must_name_all_of_them():
    from agent.payload import build_multi
    c = STORE.contacts["+919800000002"]
    m = build_multi([DIAGS[r] for r in c["shipment_refs"]], STORE, "seller", compact=True)
    ev = [{"text": "x", "evidence": ["by_status"]}]
    assert not verify("XS1013 and XS1016 are late; we don't know when they'll move.", ev, m).ok



def test_action_given_earlier_need_not_be_repeated():
    p, ev = P("XS1015", "seller"), [{"text": "x", "evidence": ["status"]}]
    earlier = ["XS1015 is held for duty of USD 38.40; please pay it in the seller panel, 8 days are left. "
               "We don't know how long customs takes."]
    assert verify("Customs normally releases it soon after the duty is paid, but we don't know exactly when.",
                  ev, p, earlier=earlier).ok



def test_delay_question_gets_the_comparison_with_the_promised_date():
    p, ev = P("XS1014"), [{"text": "x", "evidence": ["estimate"]}]
    msg = "How much delay do we expect?"
    assert "2 days before the promised date" in p["estimate_vs_promised"]
    assert not verify("The estimated delivery window is Fri 11 Dec to Tue 15 Dec. The flight isn't confirmed yet.",
                      ev, p, message=msg).ok
    assert verify("Typically Fri 11 Dec, 2 days before the promised Sun 13 Dec; at worst Tue 15 Dec, 2 days late. "
                  "The flight isn't confirmed yet.", ev, p, message=msg).ok


def test_flight_question_gets_the_planned_departure():
    p, ev = P("XS1014"), [{"text": "x", "evidence": ["rebooked_flight"]}]
    msg = "Can you estimate when the next flight will take place?"
    assert not verify("We don't know when the new flight will depart yet.", ev, p, message=msg).ok
    assert verify("The airline plans to fly it on SB 412 on Sun 6 Dec; no scan has confirmed it yet.",
                  ev, p, message=msg).ok



def test_agreeing_with_a_wrong_duration_is_caught():
    p, ev = P("XS1013"), [{"text": "x", "evidence": ["status"]}]
    v = verify("FedEx shows it in transit since Mon 30 Nov, which is indeed over a week. We don't know where it is.",
               ev, p)
    assert not v.ok and any("hours ago" in e for e in v.errors), v.errors


def test_repeating_an_earlier_reply_is_sent_back():
    p, ev = P("XS1009"), [{"text": "x", "evidence": ["estimate"]}]
    first = ("We estimate it could arrive by Sat 12 Dec, though a slower case might push it to Thu 17 Dec. "
             "We are following up with customs.")
    again = ("We can't give a single date, but we estimate it could arrive by Sat 12 Dec, though a slower case "
             "might push it to Thu 17 Dec. We are following up with customs.")
    v = verify(again, ev, p, earlier=["We don't know the cause yet.", first])
    assert not v.ok and any("repeats an earlier reply" in e for e in v.errors)
