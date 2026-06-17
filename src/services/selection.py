"""Strategy selection — round-robin cold start, then UCB1. Pure functions.

  1. ROUND-ROBIN — walk rows in input (catalog) order; the first arm with
     count == 0 wins. Every arm gets tried once before judging starts.
  2. UCB1 — pick argmax( avg + sqrt(2 ln N / count) ), computed LIVE from
     (count, total_reward, N). Nothing is cached or stored — the database
     keeps facts (count, total_reward); scores are derived at read time, so
     they are never stale. Ties break deterministically on strategy name.

For unpulled arms UCB is mathematically undefined; we return +inf as a
safety net, but round-robin handles those before UCB ever runs.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional


def compute_ucb(count: int, total_reward: float, n_total: int) -> float:
    """UCB1 score for one arm; N = sum of counts across the cell."""
    # A never-served arm has no data -> return +inf so it is always picked next.
    # This is exactly what makes round-robin work: every arm is tried once
    # before any reward starts to matter.
    if count == 0:
        return float("inf")
    # Exploitation term: how well this arm has done on average so far.
    avg = total_reward / count
    # Cold cell (no pulls anywhere yet) -> no exploration term to add.
    if n_total <= 0:
        return avg
    # UCB1 = average + exploration bonus. The bonus GROWS with total pulls N
    # (we've seen more, so be more willing to revisit) and SHRINKS the more
    # this specific arm was pulled (we're already confident about it).
    return avg + math.sqrt(2.0 * math.log(n_total) / count)


def cell_n_total(rows: List[Dict[str, Any]]) -> int:
    # N in the UCB formula = total times every arm in the cell was served.
    return sum(int(r.get("count", 0)) for r in rows)


def select_strategy_from_rows(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Pick one arm; None if rows is empty. Rows need: strategy, count, total_reward."""
    if not rows:
        return None  # no candidate strategies for this cell

    # STEP 1 - ROUND-ROBIN cold start. Walk the arms in catalog order and return
    # the first one never served (count == 0), so every format gets one trial
    # before the bandit starts judging by reward.
    for r in rows:
        if int(r.get("count", 0)) == 0:
            return r

    # STEP 2 - every arm has been tried: pick the highest UCB, computed LIVE
    # from the current counts (nothing is cached or stored).
    n_total = cell_n_total(rows)
    return max(
        rows,
        key=lambda r: (
            # primary sort key: the arm's current UCB score
            compute_ucb(
                int(r.get("count", 0)),
                float(r.get("total_reward", 0.0)),
                n_total,
            ),
            # tie-break: a deterministic function of the strategy name, so two
            # equal scores always resolve to the SAME arm (replayable picks).
            -sum(ord(c) for c in r.get("strategy", "")),
        ),
    )


def safe_finite(x: float) -> float:
    """+inf serializes badly in JSON; round-robin picks store 0.0."""
    return x if math.isfinite(x) else 0.0
