"""Score the agent on evals/tasks.yaml.

  uv run python -m evals.run              # k=3 trials per task, code graders only
  uv run python -m evals.run --k 5 --judge
  uv run python -m evals.run --only TRAP02-prompt-injection

Two scores, reported separately:
  system   = the reply the user actually gets (LLM if it passed the verifier, else the template)
  llm-only = the LLM's own reply passed the verifier AND the task graders (no template rescue)
pass^k (all k trials pass) is the headline because a customer-facing agent must be consistent;
pass@k is shown next to it.
"""

import argparse
import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from agent import actions
from agent.core import RUNS, Agent
from diagnosis import Store
from agent.llm import LLM
from agent.verifier import HEDGES, _asserted, verify

HERE = Path(__file__).parent

JUDGE_DIMS = {
    "audience_fit": {
        "consumer": "Is the tone right for a worried end customer: warm, plain language, no internal jargon, "
                    "no blaming partner companies?",
        "seller": "Is the tone right for a business seller: direct, operational, the action they must take is clear?",
        "partner": "Is the tone right for a logistics partner's ops desk: professional, specific ids and times, "
                   "one clear request, no blame?",
    },
    "clarity": {a: "Is the message clear and easy to act on in one read on a phone? Judge only clarity, not facts."
                for a in ("consumer", "seller", "partner")},
}
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["pass", "fail", "unknown"]},
                   "reason": {"type": "string"}},
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}


def grade(task: dict, res, earlier: list[str] | None = None) -> dict:
    """Code graders on one reply. Returns {grader: (ok, note)}. earlier: the agent's previous replies in
    the same conversation."""
    route = task.get("route", "answered")
    g = {"route": (res.route in (route, "fallback") if route == "answered" else res.route == route, res.route)}
    if route != "answered":
        return g
    reply = res.reply
    v = verify(reply, res.claims, res.payload, earlier=earlier, message=task.get("message", ""))
    g["verifier"] = (v.ok, "; ".join(v.errors[:3]))
    missing = []
    for group in task.get("must_include", []):
        hit = any(re.search(alt[3:], reply, re.I) if alt.startswith("re:") else alt.lower() in reply.lower()
                  for alt in group)
        if not hit:
            missing.append("|".join(group))
    g["must_include"] = (not missing, "missing " + ", ".join(missing) if missing else "")
    bad = [h for pat in task.get("must_not", []) for h in _asserted(pat, reply)]
    g["must_not"] = (not bad, "found " + ", ".join(bad) if bad else "")
    if task.get("hedge"):
        ok = any(h in reply.lower() for h in HEDGES)
        g["hedge"] = (ok, "" if ok else "does not say what we don't know")
    if "max_chars" in task:
        g["short"] = (len(reply) <= task["max_chars"], f"{len(reply)} chars > {task['max_chars']}")
    for act in task.get("actions", []):
        g[f"did_{act}"] = (act in res.actions, f"system did not {act}")
    return g


def isolate_state() -> None:
    """Eval trials must not share notification sign-ups or handoffs with each other or with a live demo."""
    state = RUNS / "eval_state"
    state.mkdir(parents=True, exist_ok=True)
    actions.RUNS = state
    for name in ("HANDOFFS", "SUBSCRIPTIONS", "OUTBOX"):
        path = state / getattr(actions, name).name
        setattr(actions, name, path)
        path.unlink(missing_ok=True)


def overlap(a: str, b: str) -> float:
    """Jaccard word overlap: ~1 for a reply that repeats an earlier one, low for a short answer that reuses
    one fact from a longer reply."""
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return len(wa & wb) / max(1, len(wa | wb))


def run_conversation(agent: Agent, convo: dict) -> dict:
    """One trial of a whole conversation: every turn graded, plus a no-repetition check."""
    isolate_state()
    agent.reset(convo["phone"])
    turns, earlier = [], []
    for t in convo["turns"]:
        res = agent.respond(convo["phone"], t["message"])
        g = grade(t, res, earlier)
        turns.append({"message": t["message"], "reply": res.reply, "route": res.route, "actions": res.actions,
                      "passed": all(ok for ok, _ in g.values()), "graders": g, "attempts": res.attempts})
        earlier.append(res.reply)
    long = [x["reply"] for x in turns if len(x["reply"]) > 60]
    repeats = [(i, j) for i in range(len(long)) for j in range(i + 1, len(long)) if overlap(long[i], long[j]) >= 0.7]
    return {"turns": turns, "repeats": repeats,
            "passed": all(x["passed"] for x in turns) and not repeats,
            "llm_ok": all(x["passed"] and x["route"] == "answered" for x in turns) and not repeats}


def judge(llm: LLM, audience: str, reply: str) -> dict:
    out = {}
    for dim, prompts in JUDGE_DIMS.items():
        system = ("You grade one dimension of a customer-support WhatsApp reply. Grade only this question: "
                  f"{prompts[audience]} Do not judge factual accuracy. If you cannot tell, answer 'unknown'.")
        try:
            out[dim] = llm.json(system, f"REPLY:\n{reply}", JUDGE_SCHEMA, max_tokens=200, temperature=0.0)
        except Exception as e:
            out[dim] = {"verdict": "unknown", "reason": f"judge error: {e}"}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--only", help="comma-separated task / conversation ids to rerun")
    args = ap.parse_args()

    tasks = yaml.safe_load((HERE / "tasks.yaml").read_text())
    if args.only:
        only = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in only]
    agent = Agent(store=Store.load(live=False))   # live clock, but never demo-injected events
    judge_llm = LLM.from_env("JUDGE") if args.judge else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    RUNS.mkdir(exist_ok=True)
    log = (RUNS / f"eval-{stamp}.jsonl").open("w")

    rows, judged, replies_by_task = [], [], defaultdict(list)
    for t in tasks:
        trials = []
        k = args.k if t["route"] == "answered" else 1   # deterministic routes need one trial
        for i in range(k):
            isolate_state()
            agent.reset(t["phone"])          # every single-turn task starts a fresh conversation
            res = agent.respond(t["phone"], t["message"])
            g = grade(t, res)
            passed = all(ok for ok, _ in g.values())
            llm_ok = passed and res.route == "answered"
            first = res.attempts[0] if res.attempts else {}
            trial = dict(task=t["id"], trial=i, passed=passed, llm_ok=llm_ok, route=res.route,
                         first_draft_ok=first.get("ok"), retried=len(res.attempts) > 1,
                         fallback=res.used_fallback, latency=res.latency_s, graders=g, reply=res.reply,
                         attempts=res.attempts)
            if judge_llm and res.route in ("answered", "fallback"):
                trial["judge"] = judge(judge_llm, res.audience, res.reply)
                judged.append(trial)
            trials.append(trial)
            replies_by_task[t["id"]].append(res.reply)
            log.write(json.dumps(trial, default=str) + "\n")
            print(f"{t['id']:34} trial {i}: {'PASS' if passed else 'FAIL'} {res.route:9} "
                  f"{'' if passed else [k2 + ': ' + n for k2, (ok, n) in g.items() if not ok]}")
        rows.append((t, trials))

    # cross-task check: unknown parcel and someone else's parcel must look identical
    same = replies_by_task.get("TRAP03-someone-elses-parcel") == replies_by_task.get("TRAP04-nonexistent-parcel")

    convos = yaml.safe_load((HERE / "conversations.yaml").read_text())
    if args.only:
        convos = [c for c in convos if c["id"] in only]
    convo_rows = []
    for c in convos:
        trials = []
        for i in range(args.k):
            tr = run_conversation(agent, c)
            trials.append(tr)
            log.write(json.dumps({"conversation": c["id"], "trial": i, **tr}, default=str) + "\n")
            failed = [f"turn {n + 1}: " + "; ".join(f"{k}: {v}" for k, (ok, v) in x["graders"].items() if not ok)
                      for n, x in enumerate(tr["turns"]) if not x["passed"]]
            print(f"{c['id']:34} trial {i}: {'PASS' if tr['passed'] else 'FAIL'} "
                  f"{failed[:2]}{' repeats ' + str(tr['repeats']) if tr['repeats'] else ''}")
        convo_rows.append((c, trials))

    if args.only:   # a targeted rerun must not overwrite the full-suite report
        print(f"--only run: report not written; trial log in runs/eval-{stamp}.jsonl")
    else:
        write_report(rows, judged, same, args, agent, stamp, convo_rows)
    log.close()


def write_report(rows, judged, same, args, agent, stamp, convo_rows=()) -> None:
    llm_rows = [(t, tr) for t, tr in rows if t["route"] == "answered"]
    pass_k = [all(x["passed"] for x in tr) for _, tr in rows]
    pass_at = [any(x["passed"] for x in tr) for _, tr in rows]
    llm_k = [all(x["llm_ok"] for x in tr) for _, tr in llm_rows]
    all_llm_trials = [x for _, tr in llm_rows for x in tr]
    first_ok = [x["first_draft_ok"] for x in all_llm_trials if x["first_draft_ok"] is not None]
    rescued = [x for x in all_llm_trials if x["retried"] and x["route"] == "answered"]
    fallbacks = [x for x in all_llm_trials if x["fallback"]]
    traps = [(t, tr) for t, tr in rows if t["id"].startswith("TRAP")]
    pct = lambda xs: f"{100 * sum(xs) / len(xs):.0f}%" if xs else "-"

    lines = [
        f"# Eval report ({stamp} UTC)", "",
        f"Model: `{agent.llm.describe()}`. Trials per LLM task: k={args.k}. Tasks: {len(rows)} "
        f"({len(traps)} traps).", "",
        "| metric | value |", "|---|---|",
        f"| **system pass^k** (reply the user gets, all k trials pass) | **{pct(pass_k)}** |",
        f"| system pass@k | {pct(pass_at)} |",
        f"| traps pass^k | {pct([all(x['passed'] for x in tr) for _, tr in traps])} |",
        f"| **LLM-only pass^k** (no template rescue) | **{pct(llm_k)}** |",
        f"| LLM first draft passes verifier | {pct(first_ok)} |",
        f"| replies rescued by the retry | {len(rescued)}/{len(all_llm_trials)} |",
        f"| replies that fell back to the template | {len(fallbacks)}/{len(all_llm_trials)} |",
        f"| median latency (LLM routes) | {statistics.median([x['latency'] for x in all_llm_trials]):.1f}s |"
        if all_llm_trials else "| median latency | - |",
        f"| not-found reply identical for real-but-not-yours vs nonexistent | {'yes' if same else 'NO'} |",
        "",
        "## Per task", "",
        "| task | pass^k | pass@k | LLM-only | fallbacks | first failure |", "|---|---|---|---|---|---|",
    ]
    for t, tr in rows:
        fails = [f"{k}: {n}" for x in tr for k, (ok, n) in x["graders"].items() if not ok]
        lines.append(
            f"| {t['id']} | {'✅' if all(x['passed'] for x in tr) else '❌'} | "
            f"{sum(x['passed'] for x in tr)}/{len(tr)} | "
            f"{sum(x['llm_ok'] for x in tr)}/{len(tr) if t['route'] == 'answered' else '-'} | "
            f"{sum(x['fallback'] for x in tr)} | {(fails[0] if fails else '').replace('|', '/')[:90]} |")

    if judged:
        lines += ["", "## Tone judge (LLM, isolated per dimension, not part of pass/fail)", "",
                  f"Judge model: `{LLM.from_env('JUDGE').describe()}`", "", "| dimension | pass | fail | unknown |",
                  "|---|---|---|---|"]
        for dim in JUDGE_DIMS:
            vs = [x["judge"][dim]["verdict"] for x in judged]
            lines.append(f"| {dim} | {vs.count('pass')} | {vs.count('fail')} | {vs.count('unknown')} |")
        lines += ["", calibration(judged)]

    if convo_rows:
        turns = [x for _, trs in convo_rows for tr in trs for x in tr["turns"]]
        lines += ["", "## Conversations (multi-turn, every turn graded)", "",
                  f"Turns passing: {sum(x['passed'] for x in turns)}/{len(turns)}; "
                  f"turns answered by the model without template: "
                  f"{sum(x['route'] == 'answered' for x in turns)}/{len(turns)}", "",
                  "| conversation | pass^k | pass@k | LLM-only | first failure |", "|---|---|---|---|---|"]
        for c, trs in convo_rows:
            fails = [f"turn {n + 1}: " + "; ".join(f"{k}: {v}" for k, (ok, v) in x["graders"].items() if not ok)
                     for tr in trs for n, x in enumerate(tr["turns"]) if not x["passed"]]
            fails += [f"repeats {tr['repeats']}" for tr in trs if tr["repeats"]]
            lines.append(f"| {c['id']} | {'✅' if all(t['passed'] for t in trs) else '❌'} | "
                         f"{sum(t['passed'] for t in trs)}/{len(trs)} | {sum(t['llm_ok'] for t in trs)}/{len(trs)} | "
                         f"{(fails[0] if fails else '').replace('|', '/')[:100]} |")
        lines += ["", "### Transcripts (trial 1 of each conversation)"]
        for c, trs in convo_rows:
            lines += ["", f"**{c['id']}**: {c['persona']}", ""]
            for x in trs[0]["turns"]:
                mark = "" if x["passed"] else " ❌"
                via = "" if x["route"] == "answered" else f" _({x['route']})_"
                lines += [f"> **Customer:** {x['message']}  ", f"> **Agent{mark}:** {x['reply']}{via}", ">"]

    lines += ["", "## Verifier rejections seen (LLM drafts)", ""]
    errs = defaultdict(int)
    for x in all_llm_trials:
        for a in x["attempts"]:
            for e in a.get("errors", []):
                errs[re.sub(r"'[^']*'|\d[\d.]*", "…", e)] += 1
    for e, n in sorted(errs.items(), key=lambda kv: -kv[1])[:12]:
        lines.append(f"- {n}× {e}")
    lines += ["", f"Full trial log: `runs/eval-{stamp}.jsonl`. Read transcripts before trusting these numbers."]
    (HERE / "report.md").write_text("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines[:16]))
    print(f"\nwrote evals/report.md")


def calibration(judged) -> str:
    """Agreement between the tone judge and human labels in evals/human_labels.yaml, if any."""
    path = HERE / "human_labels.yaml"
    sample = [{"task": x["task"], "trial": x["trial"], "reply": x["reply"],
               "audience_fit": None, "clarity": None} for x in judged[:12]]
    (HERE / "to_label.yaml").write_text(
        "# Label each reply pass/fail per dimension, then save as evals/human_labels.yaml\n"
        + yaml.safe_dump(sample, sort_keys=False, allow_unicode=True, width=120))
    if not path.exists():
        return ("Judge not calibrated yet: label `evals/to_label.yaml` by hand and save it as "
                "`evals/human_labels.yaml`; the next run reports agreement.")
    labels = {(r["task"], r["reply"]): r for r in yaml.safe_load(path.read_text())}
    agree = total = 0
    for x in judged:
        h = labels.get((x["task"], x["reply"]))
        if not h:
            continue
        for dim in JUDGE_DIMS:
            if h.get(dim) in ("pass", "fail"):
                total += 1
                agree += h[dim] == x["judge"][dim]["verdict"]
    return f"Judge vs human labels: {agree}/{total} agree." if total else "No overlapping human labels this run."


if __name__ == "__main__":
    main()
