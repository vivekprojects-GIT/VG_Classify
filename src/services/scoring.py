"""Signal scoring — the incoming signal list collapses to ONE format reward.

Derived from catalog/signals.py (SIGNAL_CATALOG x REWARD_SCALE), so the
runtime reward and the admin UI's displayed config can never diverge.

Outcomes of score_signals(signals):
  (reward, signal_name)     — a clear format delta; strongest |value| wins,
                              normalized to [-1, +1].
  (None, AMBIGUOUS_SIGNAL)  — top-magnitude format signals conflict in sign
                              (e.g. explicit praise AND explicit reshape):
                              close the receipt, do NOT move the arm.
  (None, None)              — nothing carries format evidence (politeness
                              firewall: a lone it_worked_statement is C-axis
                              only and moves NOTHING on the bandit).
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from catalog.signals import REWARD_SCALE, SIGNAL_CATALOG

AMBIGUOUS_SIGNAL = "_ambiguous_"

# Full magnitude of the scale — used to normalize rewards into [-1, +1].
_MAX_MAGNITUDE = max(abs(v) for v in REWARD_SCALE.values() if v is not None)


def _tier_value(tier: Optional[str]) -> float:
    v = REWARD_SCALE.get(tier)
    return 0.0 if v is None else float(v)


# signal -> (content_delta, format_delta), raw tier values (±2 / ±1 / 0)
SIGNAL_TABLE: Dict[str, Tuple[float, float]] = {
    name: (_tier_value(e["content_strength"]), _tier_value(e["format_strength"]))
    for name, e in SIGNAL_CATALOG.items()
}


def score_signals(signals: List[str]) -> Tuple[Optional[float], Optional[str]]:
    """Collapse a signal list to one normalized format reward (see module doc)."""
    # Keep only signals that carry FORMAT evidence (format_delta != 0). This is
    # the firewall: content/politeness/UI signals (thanks, deeper_question,
    # copy) have format_delta == 0, so they drop out here and can NEVER move the
    # bandit. SIGNAL_TABLE[s][1] is the format delta; [0] would be content.
    fmt = [
        (s, SIGNAL_TABLE[s][1])
        for s in (signals or [])
        if s in SIGNAL_TABLE and SIGNAL_TABLE[s][1] != 0
    ]
    # Nothing format-relevant -> no reward to apply this turn.
    if not fmt:
        return None, None

    # The strongest-magnitude signal wins (explicit ±2 beats inferred ±1).
    top_mag = max(abs(v) for _, v in fmt)
    leaders = [(s, v) for s, v in fmt if abs(v) == top_mag]
    # If the top signals disagree in SIGN (e.g. explicit praise AND explicit
    # reshape at the same magnitude), the feedback is contradictory -> close the
    # turn without moving the arm. {+1, -1} has length 2 = a sign conflict.
    if len({1 if v > 0 else -1 for _, v in leaders}) > 1:
        return None, AMBIGUOUS_SIGNAL
    # Normalize the raw tier value (±2 / ±1) into [-1, +1] by dividing by the
    # scale's max magnitude (2). So thumbs_up -> +0.5, format_change -> -1.0.
    name, raw = leaders[0]
    return raw / _MAX_MAGNITUDE, name
