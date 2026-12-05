"""EXTRA, never shown to customers: P(late) from a lognormal model of each leg.

Each leg ~ lognormal with mu = ln(p50), sigma = (ln p90 - ln p50) / z90. The current leg is
sampled conditional on the time already spent in it (T | T > elapsed, via inverse CDF).
Parameters come from the invented rules.yaml values, so this number is only as good as those
guesses. See README "Lognormal ETA" for what real data would change.
"""

import math
import random
from datetime import datetime
from statistics import NormalDist

Z90 = NormalDist().inv_cdf(0.90)
N = NormalDist()


def leg_params(stage: dict) -> tuple[float, float] | None:
    p50, p90 = stage["p50_hours"], stage["p90_hours"]
    if p50 <= 0:
        return None
    return math.log(p50), (math.log(p90) - math.log(p50)) / Z90


def sample_leg(rng: random.Random, mu: float, sigma: float, elapsed: float = 0.0) -> float:
    """Remaining hours in a leg, given `elapsed` hours already spent in it."""
    lo = N.cdf((math.log(elapsed) - mu) / sigma) if elapsed > 0 else 0.0
    u = lo + (1 - lo) * rng.random()
    u = min(max(u, 1e-12), 1 - 1e-12)
    return math.exp(mu + sigma * N.inv_cdf(u)) - elapsed


def prob_late(current_stage: str, since: datetime, now: datetime, deadline: datetime, rules,
              start: datetime | None = None, n: int = 10_000, seed: int = 7) -> float:
    """start: if given (a rebooked plan), the current leg restarts at that time instead."""
    rng = random.Random(seed)
    i = rules.stage_index[current_stage]
    legs = [leg_params(s) for s in rules.stages[i:-1]]
    budget = (deadline - now).total_seconds() / 3600
    offset = 0.0
    elapsed = (now - since).total_seconds() / 3600
    if start is not None:
        offset, elapsed = (start - now).total_seconds() / 3600, 0.0
    late = 0
    for _ in range(n):
        total = offset
        for k, p in enumerate(legs):
            if p is None:
                continue
            total += sample_leg(rng, *p, elapsed if k == 0 else 0.0)
        late += total > budget
    return round(late / n, 3)
