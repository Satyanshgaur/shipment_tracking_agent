"""The system clock. Live by default; XINDUS_NOW pins it (e.g. to reproduce a run or a bug).

  XINDUS_NOW=2026-12-06T12:00:00Z uv run python -m diagnosis --all
"""

import os
from datetime import datetime, timezone


def clock_now() -> datetime:
    pinned = os.environ.get("XINDUS_NOW")
    if pinned:
        return datetime.fromisoformat(pinned.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc).replace(microsecond=0)
