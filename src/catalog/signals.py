"""Signal catalog + reward scale — the SINGLE SOURCE OF TRUTH for rewards.

Two-axis model (per APE_Reward_Computation): every signal maps its CONTENT
and FORMAT axes to an evidence tier; the bandit consumes only the FORMAT
axis. Two hard rules:

  1. NO CROSS-AXIS CONTAMINATION — explicit evidence about one axis never
     gives full magnitude to the other.
  2. POLITENESS IS NEVER ENDORSEMENT — "thanks / that worked / deeper
     question" can NEVER move the format axis (format_strength=None). The
     firewall that makes politeness-as-endorsement structurally impossible.

services/scoring.py derives SIGNAL_TABLE from these two dicts, and the seed
script loads the same two into config — so the admin UI's display and the
runtime reward can never diverge.
"""
from __future__ import annotations

from typing import Dict, Optional

REWARD_SCALE: Dict[Optional[str], Optional[float]] = {
    "explicit_positive": +2.0,
    "explicit_negative": -2.0,
    "inferred_positive": +1.0,
    "inferred_negative": -1.0,
    None:                None,   # NOT_RECORDED — the axis is not bumped
}

SIGNAL_CATALOG: Dict[str, Dict] = {
    "thumbs_up": {
        "source":             "ui",
        "format_strength":    "inferred_positive",   # F +1 (weak)
        "content_strength":   "explicit_positive",   # C +2
        "feature_id":         1,
        "expected_frequency": "moderate",
        "evidence_quality":   "high",
        "consumers":          ["bandit", "analytics"],
    },
    "thumbs_down": {
        "source":             "ui",
        "format_strength":    "inferred_negative",   # F -1 (weak)
        "content_strength":   "explicit_negative",   # C -2
        "feature_id":         2,
        "expected_frequency": "rare",
        "evidence_quality":   "high",
        "consumers":          ["bandit", "analytics"],
    },
    "content_correction": {
        "source":             "llm",
        "format_strength":    None,                  # F 0 — no format opinion
        "content_strength":   "explicit_negative",   # C -2
        "feature_id":         3,
        "expected_frequency": "rare",
        "evidence_quality":   "high",
        "consumers":          ["analytics"],
    },
    "format_change_request": {
        "source":             "llm",
        "format_strength":    "explicit_negative",   # F -2 — explicit reshape
        "content_strength":   None,
        "feature_id":         4,
        "expected_frequency": "rare",
        "evidence_quality":   "high",
        "consumers":          ["bandit"],
    },
    "format_praise_explicit": {
        "source":             "llm",
        "format_strength":    "explicit_positive",   # F +2 — "the table was perfect"
        "content_strength":   None,
        "feature_id":         5,
        "expected_frequency": "rare",
        "evidence_quality":   "high",
        "consumers":          ["bandit"],
    },
    "it_worked_statement": {
        "source":             "llm",
        "format_strength":    None,                  # F 0 — politeness firewall
        "content_strength":   "inferred_positive",
        "feature_id":         6,
        "expected_frequency": "moderate",
        "evidence_quality":   "medium",
        "consumers":          ["analytics"],
    },
    "deeper_question": {
        "source":             "llm",
        "format_strength":    None,                  # F 0 — politeness firewall
        "content_strength":   "inferred_positive",
        "feature_id":         7,
        "expected_frequency": "moderate",
        "evidence_quality":   "medium",
        "consumers":          ["analytics"],
    },
    "reask_same_question": {
        "source":             "llm",
        "format_strength":    None,
        "content_strength":   "inferred_negative",
        "feature_id":         8,
        "expected_frequency": "rare",
        "evidence_quality":   "medium",
        "consumers":          ["analytics"],
    },
    "no_signal": {
        "source":             "system",
        "format_strength":    None,
        "content_strength":   None,
        "feature_id":         9,
        "expected_frequency": "moderate",
        "evidence_quality":   "low",
        "consumers":          [],
    },
}
