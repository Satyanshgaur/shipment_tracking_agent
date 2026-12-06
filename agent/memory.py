"""Conversation memory, per phone number.

A WhatsApp chat is a conversation: "when will it get here?" refers to the parcel we just talked about, and
"thanks" doesn't need the status again. The agent keeps the recent turns of each chat in memory and starts a
fresh conversation after 30 minutes of silence (or /new).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from diagnosis.clock import clock_now

IDLE_RESET = timedelta(minutes=30)
MAX_TURNS = 12          # turns kept per chat (6 exchanges)


@dataclass
class Turn:
    role: str            # customer | agent
    text: str
    refs: list[str] = field(default_factory=list)
    last_event_ids: dict[str, str] = field(default_factory=dict)   # what the agent had seen when it replied
    at: datetime = field(default_factory=clock_now)


class Conversations:
    def __init__(self):
        self._chats: dict[str, list[Turn]] = {}

    def history(self, phone: str) -> list[Turn]:
        turns = self._chats.get(phone, [])
        if turns and clock_now() - turns[-1].at > IDLE_RESET:
            turns = self._chats[phone] = []
        return list(turns)

    def add(self, phone: str, turn: Turn) -> None:
        self._chats.setdefault(phone, []).append(turn)
        del self._chats[phone][:-MAX_TURNS]

    def reset(self, phone: str) -> None:
        self._chats.pop(phone, None)

    def last_refs(self, phone: str) -> list[str]:
        """The shipments the conversation was last about."""
        return next((t.refs for t in reversed(self.history(phone)) if t.refs), [])

    def last_agent(self, phone: str) -> Turn | None:
        return next((t for t in reversed(self.history(phone)) if t.role == "agent"), None)


def transcript(turns: list[Turn]) -> str:
    return "\n".join(f"{'Customer' if t.role == 'customer' else 'You'}: {t.text}" for t in turns)
