"""Code checks on a drafted reply. Pass/fail with reasons, no scores.

The rule: every date, number, id and stage claim in the reply must be backed by the payload
the model was given, and uncertainty in the payload must show up in the reply.

Known limits (also in the README): a free-text claim with no number, date, id or stage word
in it (e.g. "it is in the arrivals hall") cannot be checked by regex. The evidence citations and
the tone judge cover part of that gap; the rest needs an entailment check, see README "Next".
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .payload import evidence_ok

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MONTH_RE = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WD_RE = r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b"

ID_PATTERNS = [
    r"\bXS\d{4}\b", r"\b\d{3}-\d{8}\b", r"\b1Z[0-9A-Z]{16}\b", r"\b9\d{21}\b", r"\b\d{12}\b",
    r"\bCC\d{8}\b", r"\bE\d{4}-\d{2}\b", r"\bEORPH-\d{2}\b",
]

# A match is not an assertion if its own clause negates or conditions it ("cannot confirm whether it has
# reached the US", "once it has cleared customs"). Clauses end at punctuation, "but" and "and".
NEGATION = re.compile(r"(\bnot\b|n't\b|\bcannot\b|\bnever\b|\bno\b|\byet to\b|\bwhether\b|\bif\b|\bbefore\b|"
                      r"\bonce\b|\buntil\b|\bwhen\b|\bafter\b)")
CLAUSE_END = re.compile(r"[.;:!?,]|\bbut\b|\band\b", re.I)

# Stage claims: pattern -> what the payload must show for the claim to be allowed.
STAGE_CLAIMS = [
    (r"\b(has been|was|been|is|got)\s+delivered\b|\bdelivered (on|at|yesterday|today|this)\b", "delivered"),
    (r"\bout for delivery\b", "out for delivery"),
    (r"\bcleared (the )?(us|u\.s\.|american) customs\b|\b(has|have) cleared (us|u\.s\.) customs\b", "us_cleared"),
    (r"\b(has|have|already) (arrived|landed) in the (us|u\.s\.|united states)\b|\bis (now )?in the (us|u\.s\.)\b",
     "in_us"),
]

PROMISE = r"\bguarantee[sd]?\b|\bi promise\b|\bwe promise\b|\bdefinitely\b|\bcertainly\b|\bfor sure\b|\b100 ?%|\bwithout (a )?doubt\b"

CONSUMER_JARGON = [
    r"\bp50\b", r"\bp90\b", r"\bfeed\b", r"\bAPI\b", r"\bstale\b", r"\bquarantin", r"\bbottleneck\b",
    r"\bECCS\b", r"\bSaral\b", r"\bHarbor Clearance\b", r"\bSkyBridge\b", r"\bAWB\b", r"\b[A-Z]+_[A-Z_]+\b",
    r"\bevidence\b", r"\bE\d{4}-\d{2}\b", r"\brelabel", r"\bnode\b",
]

HEDGES = [
    "not sure", "don't know", "do not know", "unknown", "can't confirm", "cannot confirm", "not confirmed",
    "unconfirmed", "no update", "haven't received", "have not received", "not received", "unclear",
    "not been reported", "hasn't been reported", "not reported", "don't have", "do not have", "no information",
    "unable to confirm", "not able to confirm", "disagree", "conflict", "can't tell", "cannot tell", "not known",
    "yet to", "we're checking", "we are checking", "checking with", "not yet", "can't say", "cannot say",
    "may not", "might", "no scan", "not scanned", "hasn't scanned", "no tracking", "still being", "no further",
    "isn't confirmed", "not yet confirmed", "hasn't been confirmed", "isn't known", "aren't sure", "plans to",
]

PROBLEM_WORDS = r"\b(is|has been|got|seems|appears)\s+(delayed|stuck|lost|held)\b|\bthere is a (problem|delay|issue)\b"

MAX_CHARS = {"consumer": 900, "seller": 1000, "partner": 1300}


@dataclass
class Verdict:
    ok: bool
    errors: list[str] = field(default_factory=list)


def _asserted(pattern: str, text: str) -> list[str]:
    """Matches of pattern that are not negated or conditioned within their clause."""
    hits = []
    for m in re.finditer(pattern, text, re.I):
        before = text[:m.start()]
        cut = max((b.end() for b in CLAUSE_END.finditer(before)), default=0)
        if not NEGATION.search(before[cut:].lower()):
            hits.append(m.group(0))
    return hits


def _dates(text: str) -> set[tuple[int, int]]:
    out = set()
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_RE}", text, re.I):
        out.add((MONTHS[m.group(2).lower()[:3]], int(m.group(1))))
    for m in re.finditer(rf"\b{MONTH_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", text, re.I):
        out.add((MONTHS[m.group(1).lower()[:3]], int(m.group(2))))
    return out


DAY_MONTH = rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_RE}|{MONTH_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b"
TIME_RE = r"\b\d{1,2}:\d{2}\b"


def _strip_dates(text: str) -> str:
    text = re.sub(rf"\b(?:{DAY_MONTH})", " ", text, flags=re.I)
    return re.sub(TIME_RE, " ", text)


FUTURE = re.compile(r"\b(will|by|expect\w*|arriv\w*|next|until|should|estimate\w*|coming)\b", re.I)


def _bare_weekdays(text: str) -> list[tuple[int, bool]]:
    """Weekday names NOT directly followed by a day+month (those are checked as dates).
    Returns (weekday, is_future_context) using the sentence around the mention."""
    out = []
    for m in re.finditer(WD_RE, text, re.I):
        tail = text[m.end():m.end() + 16]
        if re.match(rf"\W{{0,3}}(?:{DAY_MONTH})", tail, re.I):
            continue
        start = max(text.rfind(".", 0, m.start()), text.rfind("!", 0, m.start()), text.rfind("?", 0, m.start())) + 1
        end = min([i for i in (text.find(".", m.end()), text.find("!", m.end()), text.find("?", m.end())) if i != -1]
                  or [len(text)])
        out.append((["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(m.group(1).lower()),
                    bool(FUTURE.search(text[start:end]))))
    return out


def _now(payload: dict) -> datetime:
    m = re.match(r"\w{3} (\d{1,2}) (\w{3}) (\d{4})", payload["now"])
    return datetime.strptime(" ".join(m.groups()), "%d %b %Y")


WORD_NUMBERS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}


def _numbers(text: str) -> set[str]:
    """Digits, plus spelled-out numbers used as quantities ("two days", "three hours")."""
    out = set()
    for m in re.finditer(r"\b(" + "|".join(WORD_NUMBERS) + r")\s+(days?|hours?|weeks?|times|scans?)\b", text, re.I):
        out.add(WORD_NUMBERS[m.group(1).lower()])
    for m in re.finditer(r"(?<![\w.])\d+(?:[.,]\d+)?", text):
        n = m.group(0).replace(",", "")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n)
    return out


def _global_checks(reply: str, payload: dict) -> list[str]:
    """Checks on the whole reply against everything the model was shown."""
    errors: list[str] = []
    src = json.dumps(payload, ensure_ascii=False)
    audience = payload["audience"]
    low = reply.lower()
    n_ships = len(payload.get("shipments", [None]))
    limit = MAX_CHARS[audience] + 350 * (n_ships - 1)
    if len(reply) > limit:
        errors.append(f"reply is {len(reply)} chars, max {limit} for chat")

    # ids: must be the reader's own shipment ids, as given
    stripped = reply
    for pat in ID_PATTERNS:
        for m in re.finditer(pat, reply):
            if m.group(0) not in src:
                errors.append(f"id {m.group(0)} is not in the diagnosis")
        stripped = re.sub(pat, " ", stripped)

    # dates
    allowed_dates = _dates(src)
    for md in _dates(stripped):
        if md not in allowed_dates:
            errors.append(f"date {md[1]} {list(MONTHS)[md[0]-1].title()} is not in the diagnosis")
    if re.search(r"\b\d{1,2}/\d{1,2}(/\d{2,4})?\b", stripped):
        errors.append("numeric dates like 12/09 are ambiguous; use the day and month name")
    now = _now(payload)
    past, future = {now.weekday()}, {now.weekday()}
    for mo, dd in allowed_dates:
        for yr in (now.year - 1, now.year, now.year + 1):
            try:
                dt = datetime(yr, mo, dd)
            except ValueError:
                continue
            if 0 <= (now - dt).days <= 6:
                past.add(dt.weekday())
            if 0 <= (dt - now).days <= 6:
                future.add(dt.weekday())
    for wd, is_future in _bare_weekdays(stripped):
        if wd not in (future if is_future else past):
            when = "coming" if is_future else "past"
            errors.append(f"weekday {WEEKDAYS[wd].title()} does not refer to a {when} date in the diagnosis")
    for m in re.finditer(rf"{WD_RE}\W{{0,3}}(?:{DAY_MONTH})", stripped, re.I):
        for mo, dd in _dates(m.group(0)):
            for yr in (now.year - 1, now.year, now.year + 1):
                try:
                    dt = datetime(yr, mo, dd)
                except ValueError:
                    continue
                if abs((dt - now).days) < 200 and \
                        dt.weekday() != ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(m.group(1).lower()[:3]):
                    errors.append(f"'{m.group(0)}': weekday does not match the date")
    if re.search(r"\btomorrow\b", low):
        tmr = now + timedelta(days=1)
        if (tmr.month, tmr.day) not in allowed_dates:
            errors.append("'tomorrow' does not match any date in the diagnosis")

    # numbers (after removing ids, dates and clock times on both sides)
    allowed_nums = _numbers(_strip_dates(src)) | {"0", "1"}
    for n in _numbers(_strip_dates(stripped)):
        if n not in allowed_nums:
            errors.append(f"number {n} is not in the diagnosis")

    # no promises ("we can't give a guaranteed date" is honest, not a promise)
    for hit in _asserted(PROMISE, reply):
        errors.append(f"makes a promise: '{hit}'")

    # consumer wording
    if audience == "consumer":
        for pat in CONSUMER_JARGON:
            for m in re.finditer(pat, reply):
                errors.append(f"internal term in a consumer reply: '{m.group(0)}'")
    return errors


def _shipment_checks(text: str, p: dict, status_words: bool = True) -> list[str]:
    """Checks that depend on ONE shipment's facts: stage claims, conflicts, status words."""
    errors: list[str] = []
    codes = " ".join(t["what"].lower() for t in p.get("timeline", []))
    if p.get("last_seen"):
        codes += " " + p["last_seen"]["what"].lower()
    stage = (p.get("where_it_is") or {}).get("stage", "").lower()
    facts = {
        "delivered": p["status"] == "delivered",
        "out for delivery": "out for delivery" in codes or "out_for_delivery" in codes,
        "us_cleared": any(k in codes for k in ("cleared us customs", "import_cleared"))
                      or any(k in stage for k in ("cleared us customs", "with the us delivery carrier",
                                                   "handed to us delivery carrier")),
        "in_us": any(k in codes for k in ("in the us", "flight_arrived", "import_arrived"))
                 or any(k in stage for k in ("in the us", "arrived in the us", "cleared us customs",
                                             "us delivery carrier", "delivered")),
    }
    if p["status"] == "unknown" and p.get("conflicts", p["unknowns"]):
        facts["in_us"] = facts["in_us"] and not any("reached the us" in u.lower() for u in p["unknowns"])
    for pat, fact in STAGE_CLAIMS:
        for hit in _asserted(pat, text):
            if not facts[fact]:
                errors.append(f"claims '{hit}' for {p['ids']['shipment_ref']} but the diagnosis does not show that")

    # when partner data conflicts about arrival, "has not arrived" is as unsupported as "has arrived"
    if any("reached the us" in u.lower() or "cannot confirm the later stage" in u.lower() for u in p["unknowns"]):
        for m in re.finditer(r"\b(has not|hasn't|not yet|did not|didn't)( yet)? (reached|arrived in|landed in|got to) the "
                             r"(us|u\.s\.|united states)\b", text, re.I):
            errors.append(f"claims '{m.group(0)}' but our data conflicts on whether it has")

    errors += _position_checks(text, p) + _duration_checks(text, p)

    if status_words:
        if p["status"] in ("on track", "delivered") and _asserted(PROBLEM_WORDS, text):
            errors.append(f"describes a problem, but the diagnosis says {p['ids']['shipment_ref']} is {p['status']}")
        if p["status"] in ("late", "will miss", "at risk", "unknown") and \
                _asserted(r"\b(on track|on time|on schedule|no delay|nothing to worry)\b", text):
            errors.append(f"says {p['ids']['shipment_ref']} is on track, but the status is {p['status']}")
        # "late" means past the promised date; at risk / will miss are not late yet
        if p["status"] != "late" and _asserted(r"\b(is|are|was|were|now|already|running) late\b|"
                                               r"\b(missed|past) (its|the|their) promised", text):
            errors.append(f"says {p['ids']['shipment_ref']} is late, but the status is {p['status']}")
    return errors


UNSURE = re.compile(r"\b(know|sure|confirm|whether|if|might|may|could|possibl|unclear|can't tell|cannot tell)", re.I)
LOST = re.compile(r"\b(?:is|isn't|is not|it's|its|not|been|got|be|being)\s+(?:lost|missing)\b", re.I)
LOCATED_NOW = re.compile(r"\b(?:is|'s|are)\s+(?:currently\s+|now\s+|still\s+|sitting\s+|right now\s+)*"
                         r"(?:with\s+\w+\s+)?(?:in transit\s+)?(?:in|at)\s+(?!transit\b|the US\b|the U\.S\.)[A-Z][\w.]*")


def _clause_before(text: str, pos: int) -> str:
    before = text[:pos]
    cut = max((b.end() for b in CLAUSE_END.finditer(before)), default=0)
    return before[cut:]


def _position_checks(text: str, p: dict) -> list[str]:
    """When only the last-seen position is known (no recent scans, broken feed, possible relabel), the reply
    may not say where the parcel IS, and may not say it is (or isn't) lost."""
    if p.get("position_known", True):
        return []
    ref, out = p["ids"]["shipment_ref"], []
    for m in LOST.finditer(text):
        if not UNSURE.search(_clause_before(text, m.start())):
            out.append(f"says '{m.group(0)}' about {ref}, but we don't know where it is")
    for m in LOCATED_NOW.finditer(text):
        if "last" not in _clause_before(text, m.start()).lower():
            out.append(f"says where {ref} is now ('{m.group(0)}'), but only where it was last seen is known")
    return out


DURATION = re.compile(r"\b(over|more than|at least|almost|nearly|about|around|roughly|under|less than)?\s*"
                      r"\b(a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d+(?:\.\d+)?)"
                      r"\s+(hour|day|week)s?\b(?!\s+(?:left|remaining|before|to go|until|typical|slow))", re.I)
SILENCE_CONTEXT = re.compile(r"\b(scan|scanned|update|updated|moved|moving|changed|heard|stuck|waiting|quiet|"
                             r"silent|news|sitting|sat|transit|since|been)\b", re.I)
UNIT_HOURS = {"hour": 1, "day": 24, "week": 168}


def _duration_checks(text: str, p: dict) -> list[str]:
    """'No scan for over a day' when it's been 5 days is literally true and badly misleading. A duration said
    about how long the parcel has been quiet must match hours_since_last_update."""
    actual = p.get("hours_since_last_update")
    if not actual:
        return []
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if not SILENCE_CONTEXT.search(sent):
            continue
        for m in DURATION.finditer(sent):
            qual, num, unit = (m.group(1) or "").lower(), m.group(2).lower(), m.group(3).lower()
            n = 1.0 if num in ("a", "an") else float(WORD_NUMBERS.get(num, num))
            said = n * UNIT_HOURS[unit]
            if qual in ("over", "more than", "at least"):
                ok = actual / 2 <= said <= actual
            elif qual in ("under", "less than"):
                ok = actual <= said <= 2 * actual
            elif qual in ("almost", "nearly"):
                ok = actual <= said <= actual * 1.3 + 24
            else:
                ok = abs(said - actual) <= max(24, 0.25 * actual)
            if not ok:
                out.append(f"says '{m.group(0).strip()}' for {p['ids']['shipment_ref']}, but the last update was "
                           f"{actual:.0f} hours ago")
    return out


def _ship_ids(p: dict) -> list[str]:
    return [v for v in p["ids"].values() if v]


def _segments(reply: str, ships: list[dict]) -> list[tuple[str, list[dict]]]:
    """Split a multi-shipment reply into clauses and attach each to the shipments it names.
    A clause that names none belongs to the last-named shipment ("XS1009 is at customs. It is late.").
    Clauses (not just sentences) so "XS1002 is on track, but XS1013 is late" checks each half separately,
    and "XS1010 and XS1009 are late" checks XS1009 against "are late"."""
    out, current = [], []
    for sent in re.split(r"(?<=[.!?])\s+|\n+", reply):
        for clause in re.split(r"[;,]\s*|\s+(?:but|while|whereas|and)\s+", sent):
            if not clause.strip():
                continue
            named = [sp for sp in ships if any(i in clause for i in _ship_ids(sp))]
            if named:
                current = named
            out.append((clause, current))
    return out


NOTIFY_PROMISE = re.compile(r"\b(?:i'll|i will|we'll|we will)\s+(?:also\s+)?(?:message|notify|text|ping|update|"
                            r"let you know|keep you (?:posted|updated)|tell you|send you)", re.I)
REFUND_OUTCOME = re.compile(r"\brefund (?:is|has been|was|will be) (?:approved|processed|issued|sent|done|confirmed)\b|"
                            r"\byou(?:'ll| will) (?:get|receive) (?:a|your) refund\b|"
                            r"\bto (?:process|issue|approve|arrange) (?:it|the refund|your refund|a refund)\b", re.I)
PASSED_ON = re.compile(r"\b(?:passed|forwarded|sent|shared)\b[^.]{0,30}\b(?:request|it|this)\b[^.]{0,20}\b(?:to|on)\b|"
                       r"\b(?:passed|forwarded) (?:it|this|your request) on\b", re.I)
STATUS_TALK = re.compile(r"\d|\b(customs|arriv|deliver|estimate|on track|at risk|late|scan|transit|flight|last seen|"
                         r"stuck|held|moving|promised|carrier|ups|fedex|usps)", re.I)


WHERE_Q = re.compile(r"\bwhere\b|\blocation\b|\bwhereabouts\b", re.I)
DELAY_Q = re.compile(r"\bhow (late|much delay|long (a|of a|is the) delay)\b|\bdelay(ed)? by\b|\bhow many days\b|"
                     r"\bhow much (later|longer)\b|\bexpect\w*\b[^?]*\bdelay", re.I)
FLIGHT_Q = re.compile(r"\b(flight|plane|depart\w*|take off|fly)\b", re.I)
REQUEST = re.compile(r"\b(please|could you|can you|kindly|we need you to|requesting|request that)\b|\?", re.I)


def _completeness(reply: str, payload: dict, message: str, earlier: list[str] | None = None) -> list[str]:
    """What the reply must not leave out, derived from the diagnosis. The other checks catch false statements;
    these catch the omissions that kept failing evals: no location for "where is it?", a seller told about a
    hold but not what to pay or by when, a partner given no request, a summary that drops a late parcel."""
    errors, low = [], reply.lower()
    ships = payload.get("shipments")
    if ships is None:
        ls = payload.get("last_seen") or {}
        place = (ls.get("where") or "").split(",")[0].lower()
        if message and WHERE_Q.search(message) and place and place not in low:
            errors.append(f"they asked where it is; say where it was last seen ({ls['where']})")
        vs = payload.get("estimate_vs_promised")
        if message and DELAY_Q.search(message) and vs and "promised" not in low:
            errors.append(f"they asked how late it will be; compare with the promised date: {vs}")
        flight = payload.get("rebooked_flight")
        if message and FLIGHT_Q.search(message) and flight:
            day = flight["planned_departure"].split(",")[0]          # "Sun 6 Dec"
            if flight["flight"].lower() not in low and not (_dates(day) & _dates(reply)):
                errors.append(f"they asked about the flight; give the rebooked flight {flight['flight']} planned "
                              f"{flight['planned_departure']} (the airline's plan, not yet confirmed)")
        action = payload.get("action_for_reader") or ""
        told_before = action and earlier and any(_numbers(action) <= _numbers(e) for e in earlier)
        if action and payload["audience"] in ("seller", "partner") and not told_before:
            said = _numbers(_strip_dates(reply))     # "Tue 8 Dec" must not count as "8 days"
            for token in re.findall(r"USD \d+(?:\.\d+)?|\d+(?:\.\d+)? days", action):
                if not (_numbers(token) & said):          # "8.0 days" is satisfied by "8 days"
                    errors.append(f"leaves out part of the action they must take: '{token}'")
            if payload["audience"] == "partner" and not REQUEST.search(reply):
                errors.append("a partner reply must make the request in action_for_reader (e.g. 'please ...')")
    else:
        troubled = [r for st in ("late", "will miss") for r in payload.get("by_status", {}).get(st, [])]
        named = [r for r in troubled if r in reply]
        if named and len(named) < len(troubled):
            missing = [r for r in troubled if r not in reply]
            errors.append(f"names some late / will-miss parcels but leaves out {', '.join(missing)}")
    return errors


def _overlap(a: str, b: str) -> float:
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return len(wa & wb) / max(1, len(wa | wb))


def verify(reply: str, claims: list[dict], payload: dict, now_local: datetime | None = None,
           earlier: list[str] | None = None, message: str = "") -> Verdict:
    """payload is one shipment's facts, or {"shipments": [...]} when the message covers several.
    earlier: what the agent already said in this conversation (for "say what we don't know once")."""
    if not reply.strip():
        return Verdict(False, ["empty reply"])
    errors = _global_checks(reply, payload)
    low = reply.lower()
    ships = payload.get("shipments")
    earlier = earlier or []

    if ships is None:
        errors += _shipment_checks(reply, payload)
        discussed = [payload]
    else:
        for sent, named in _segments(reply, ships):
            if named:
                for sp in named:   # a clause naming several shipments claims it for each of them
                    errors += _shipment_checks(sent, sp)
            else:
                # names no shipment yet: a stage claim must hold for at least one of them
                per = [_shipment_checks(sent, sp, status_words=False) for sp in ships]
                if all(per):
                    errors += per[0]
        discussed = [sp for sp in ships if any(i in reply for i in _ship_ids(sp))] or ships

    no_ids = reply
    for pt in ID_PATTERNS:
        no_ids = re.sub(pt, " ", no_ids)
    talks_status = bool(STATUS_TALK.search(no_ids))   # a parcel reference alone is not status talk

    # uncertainty must be disclosed when the reply talks status, once per conversation
    already_said = any(any(h in e.lower() for h in HEDGES) for e in earlier)
    if talks_status and not already_said and any(sp["unknowns"] for sp in discussed) \
            and not any(h in low for h in HEDGES):
        errors.append("the diagnosis lists unknowns but the reply does not say what we don't know")

    errors += _completeness(reply, payload, message, earlier)   # already told them the action: no need to repeat

    # a near-copy of an earlier reply: the customer asked again because the last answer didn't help
    for e in earlier or []:
        if len(reply) > 60 and len(e) > 60 and _overlap(reply, e) >= 0.7:
            errors.append("this mostly repeats an earlier reply; answer the new question differently (e.g. say why "
                          "there is no firmer answer, using what we don't know)")
            break

    # a number that isn't on their account: say so plainly ("no information yet" hints that it exists)
    if payload.get("not_found_ids") and not re.search(r"\b(couldn't|could not|can't|cannot|unable to|didn't|did not)"
                                                      r" (find|locate|see)\b|\bnot (on|linked to) your account\b",
                                                      reply, re.I):
        errors.append("a number they asked about isn't on their account; say you couldn't find it on their account")

    # actions: only claim what the system actually did this turn
    done = payload.get("done_this_turn", {})
    if _asserted(NOTIFY_PROMISE.pattern, reply) and not (done.get("notification_set_up")
                                                         or done.get("notification_already_set_up")):
        errors.append("promises to message them later, but no update notification is set up; offer it instead")
    for m in REFUND_OUTCOME.finditer(reply):
        errors.append(f"promises a refund outcome: '{m.group(0)}'; only the seller can decide that")
    if PASSED_ON.search(reply) and "refund_or_cancel_request" not in done:
        errors.append("says a request was passed on, but nothing was passed on this turn")

    # claims must cite real evidence; a reply with no facts ("You're welcome!") needs none
    if not claims and (talks_status or any(re.search(pt, reply) for pt in ID_PATTERNS)):
        errors.append("no claims listed; every factual sentence needs evidence")
    for c in claims:
        if not c.get("evidence") and STATUS_TALK.search(c.get("text", "")):   # "Hi Hannah" needs none
            errors.append(f"claim without evidence: '{c.get('text', '')[:60]}'")
        for ev in c.get("evidence", []):
            if not evidence_ok(ev, payload):
                errors.append(f"cites unknown evidence '{ev}'")

    return Verdict(not errors, list(dict.fromkeys(errors)))
