"""Shared constants used across modules — single home for the string literals
that several files would otherwise re-declare."""
from __future__ import annotations

# Fallback intent: any classification not in the active-intent set is served
# here (its own real strategy menu + learning).
UNMAPPED = "unmapped"

# Config-row status (ape_dev_config.status)
STATUS_ACTIVE = "ACTIVE"
DEFAULT_VERSION = "_"

# Turn-record reward lifecycle (ape_dev_turn_record.reward_status)
REWARD_PENDING = "PENDING"
REWARD_APPLIED = "APPLIED"
