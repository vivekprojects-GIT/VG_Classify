"""The FROZEN /turn contract (Ticket 8 — docs/openapi.json is exported from this).

Do not change request/response shapes here without going through the
change-control rule: the committed OpenAPI file changes first, in its own PR.

The cell key is (user, intent) — no domain, no topic, by design.
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class Classification(BaseModel):
    intent: str = Field(..., min_length=1, max_length=128)


class TurnRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128)
    session_id: str = Field(..., min_length=1, max_length=128)
    classification: Classification
    # Bounded so a buggy client can't send a huge list we must iterate.
    # 32 is generous for the 9-signal catalog.
    signals: List[str] = Field(default_factory=list, max_length=32)


class StrategyInstruction(BaseModel):
    """The format contract the caller prepends to its LLM prompt."""
    strategy: str
    version: str          # "v1", "v2", ... (the active instruction version)
    format_type: Optional[str] = None
    text: str


class TurnResponse(BaseModel):
    turn_id: str
    session_id: str
    user_id: str
    # Echoes the SERVER-resolved intent ("unmapped" for unknowns); the raw
    # client label is preserved in suggested_intent for the taxonomy backlog.
    classification: Classification
    selected_strategy: str
    suggested_intent: Optional[str] = None
    reward_applied: Optional[float] = None
    # "round_robin" (cold-start exploration) | "ucb" (learned) | "fallback"
    selection_method: Optional[str] = None
    instruction: Optional[StrategyInstruction] = None


class HealthResponse(BaseModel):
    status: str
