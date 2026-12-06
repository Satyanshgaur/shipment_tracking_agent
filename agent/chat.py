"""WhatsApp-style terminal chat.

  uv run python -m agent.chat                 # chat as the first consumer
  uv run python -m agent.chat --as +919800000002

Commands: /who  list contacts   /as <phone>  switch sender   /diag [ref]  diagnosis summary
          /why  verifier log of the last reply   /new  start a new conversation   /quit
Updates sent by `python -m agent.notify` show up before your next prompt.
The clock is live (XINDUS_NOW pins it).
"""

import json
import sys

from . import actions
from .core import Agent
from .memory import Turn

DIM, BOLD, GREEN, RED, RESET = "\033[2m", "\033[1m", "\033[32m", "\033[31m", "\033[0m"


def show_diag(agent: Agent, ref: str) -> None:
    d = agent.diags[ref]
    print(f"{DIM}{ref}: {d.current_stage.code if d.current_stage else '-'} | status {d.status} | pace {d.pace} | "
          f"bottleneck {d.bottleneck.kind} ({d.bottleneck.party_name}) | stale {d.stale.kind}")
    print(f"  eta {d.eta.basis}: {d.eta.likely} .. {d.eta.worst} | promised {d.promised_date} | "
          f"P(late, lognormal extra) {d.prob_late_lognormal}")
    for u in d.unknowns:
        print(f"  unknown: {u}")
    for a in d.feed_alerts:
        print(f"  alert: {a.explanation}")
    print(f"  actions: {json.dumps(d.actions)}{RESET}")


def main(argv: list[str]) -> None:
    agent = Agent()
    phone = argv[argv.index("--as") + 1] if "--as" in argv else "+15550113"
    last = None
    print(f"{BOLD}Xindus shipment chat{RESET}  model={agent.llm.describe()}  "
          f"now={agent.store.rules.now:%a %d %b %H:%M} UTC  (type /who, /as, /diag, /why, /quit)")
    if problem := agent.llm.ping():
        print(f"{RED}warning: {problem}{RESET}")
    seen = len(actions.outbox(phone))
    while True:
        for m in actions.outbox(phone, seen):          # proactive updates sent since the last prompt
            print(f"\n{BOLD}Xindus{RESET} [{GREEN}update sent by the system{RESET}]: {m['text']}")
            agent.chats.add(phone, Turn("agent", m["text"], m["refs"], agent.last_event_ids(m["refs"])))
            seen = m["seq"]
        c = agent.store.contacts.get(phone, {"role": "unknown", "name": "unknown sender"})
        try:
            msg = input(f"\n{BOLD}{c['name']} ({c['role']}, {phone}){RESET} > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not msg:
            continue
        if msg == "/quit":
            return
        if msg == "/who":
            for ph, x in agent.store.contacts.items():
                print(f"  {ph:15} {x['role']:9} {x['name']:24} {', '.join(x['shipment_refs'][:6])}")
            continue
        if msg.startswith("/as"):
            phone = msg.split(maxsplit=1)[1] if " " in msg else phone
            seen = len(actions.outbox(phone))
            continue
        if msg == "/new":
            agent.reset(phone)
            print(f"  {DIM}new conversation{RESET}")
            continue
        if msg.startswith("/diag"):
            parts = msg.split()
            ref = parts[1].upper() if len(parts) > 1 else (last.ref if last and last.ref else None)
            if ref in agent.diags:
                show_diag(agent, ref)
            else:
                print("  usage: /diag XS1013")
            continue
        if msg == "/why":
            if last:
                for i, a in enumerate(last.attempts, 1):
                    mark = f"{GREEN}pass{RESET}" if a.get("ok") else f"{RED}fail{RESET}"
                    print(f"  draft {i}: {mark} {a.get('errors') or a.get('error') or ''}")
                    if "draft" in a:
                        print(f"    {DIM}{a['draft']['reply']}{RESET}")
                print(f"  claims: {json.dumps(last.claims)}")
            continue
        last = agent.respond(phone, msg)
        did = ", ".join({"refund_handoff": "passed to seller", "subscribed": "update notification set"}[a]
                        for a in last.actions)
        tag = {"answered": GREEN + "verified" + (f" · {did}" if did else ""),
               "fallback": RED + "template fallback" + (" (model offline)" if last.model_error else "")
               }.get(last.route, DIM + last.route)
        about = f", {', '.join(last.refs)}" if last.refs else ""
        print(f"\n{BOLD}Xindus{RESET} [{tag}{RESET}, {last.latency_s}s{about}]: {last.reply}")
        if last.model_error:
            print(f"{RED}  {last.model_error}{RESET}")


if __name__ == "__main__":
    main(sys.argv[1:])
