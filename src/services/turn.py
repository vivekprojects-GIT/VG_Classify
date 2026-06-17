"""The /turn service — Path B (reward) then Path A (select).

This is the whole runtime in one readable file:

  handle_turn(req)
    ├─ score_signals(...)            -> one format reward (or None / ambiguous)
    ├─ dispatch_reward(...)          -> SQS (or inline) against the newest
    │                                   PENDING receipt in (user, session)
    └─ _select(...)                  -> validate intent, load menu,
                                        round-robin -> UCB, bump count,
                                        fetch instruction, write receipt

If the store is UNREACHABLE during SELECT (wrong table / missing IAM /
connection error), the boto3 exception propagates to the HTTP layer, which
returns 503 with a clear "DynamoDB store unavailable" message. We do NOT
silently degrade — a dead store must fail loud, or a broken deploy looks
healthy. (Path B reward failures are still swallowed: a reward hiccup should
never fail the user's turn.)
"""
from __future__ import annotations

from typing import List, Optional

from log import get_logger
from metrics import emit
from models import (
    Classification,
    StrategyInstruction,
    TurnRequest,
    TurnResponse,
)
from store.dynamo import DynamoStore, new_response_id, utcnow_iso
from util.constants import UNMAPPED
from services.reward_dispatch import dispatch_reward
from services.scoring import AMBIGUOUS_SIGNAL, score_signals
from services.selection import (
    cell_n_total,
    compute_ucb,
    safe_finite,
    select_strategy_from_rows,
)

log = get_logger(__name__)


def handle_turn(store: DynamoStore, req: TurnRequest) -> TurnResponse:
    # The orchestrator sends an already-hashed user key, so we use it directly
    # (NO re-hashing — that would double-hash). The raw user id never reaches
    # classify; the orchestrator owns the raw->hash mapping.
    uhash = req.user_id

    # ----- Path B: reward for the PREVIOUS turn in this session -----------
    reward_applied: Optional[float] = None
    # Turn the incoming signals (about the PREVIOUS answer) into one reward.
    reward_val, picked_signal = score_signals(req.signals)
    if picked_signal == AMBIGUOUS_SIGNAL:
        emit("AmbiguousSignal")
    # Only do reward work if there's a reward to apply, or an ambiguity to close
    # out. No signals (e.g. the first turn) -> skip Path B entirely.
    if reward_val is not None or picked_signal == AMBIGUOUS_SIGNAL:
        try:
            # Find the turn this feedback is about: the newest un-rewarded
            # receipt in THIS session. (session_id finds it; no client pointer.)
            prev = store.get_latest_pending_response(uhash, req.session_id)
        except Exception:
            # A reward lookup failure must never break the user's turn.
            log.exception("pending-receipt lookup failed — skipping reward")
            prev = None
        if prev is not None:
            reward_applied = float(reward_val) if reward_val is not None else None
            # Hand the reward to the rewards Lambda (SQS) — or apply inline if
            # no queue is configured. classify computes it; rewards applies it.
            dispatch_reward(
                store,
                response_id=prev["response_id"],
                user_id_hash=uhash,
                signal=picked_signal or "none",
                reward=reward_applied,
            )

    # ----- Path A: SELECT --------------------------------------------------
    # A store error here PROPAGATES to the HTTP layer (dispatch -> 503). We do
    # not catch it: a dead/misconfigured DynamoDB must fail loud, not serve a
    # fake "healthy" 200.
    return _select(store, req, uhash, reward_applied)


def _select(
    store: DynamoStore,
    req: TurnRequest,
    uhash: str,
    reward_applied: Optional[float],
) -> TurnResponse:
    # Intent guard: trust the orchestrator's classification, but verify the
    # label exists. Unknown -> serve under `unmapped` (its own real menu and
    # learning) and keep the raw label as a taxonomy suggestion.
    raw_intent = req.classification.intent
    if raw_intent in store.list_active_intents():
        intent, suggested = raw_intent, None
    else:
        intent, suggested = UNMAPPED, raw_intent
        # Taxonomy signal: how often the orchestrator sends a label we don't
        # have yet. The raw label rides as a property for the backlog view.
        emit("UnmappedIntent", suggested_intent=raw_intent)

    # The strategy menu for this intent (which formats are allowed), from
    # config. Empty (e.g. unseeded) -> fall back to the no-format default.
    strategies: List[str] = store.get_policy_strategies(intent) or ["standard_llm"]

    # The user's bandit arms for this (user, intent) cell — created on first use.
    rows = store.get_or_create_cell(uhash, intent, strategies)
    # Pick one arm: round-robin while any arm is unpulled, else UCB argmax.
    picked = select_strategy_from_rows(rows)
    if picked is None:  # cannot happen with a non-empty menu — belt and braces
        selected, method, ucb_at = strategies[0], "fallback", 0.0
    else:
        selected = picked["strategy"]
        # count == 0 means round-robin picked it (cold start); otherwise UCB did.
        method = "round_robin" if int(picked.get("count", 0)) == 0 else "ucb"
        # Freeze the score at THIS moment for the audit receipt (the live score
        # changes the instant any arm in the cell is served again).
        ucb_at = safe_finite(
            compute_ucb(
                int(picked.get("count", 0)),
                float(picked.get("total_reward", 0.0)),
                cell_n_total(rows),
            )
        )

    # Bump "times served" now (atomic +1) so round-robin advances even if the
    # user never gives feedback. total_reward only moves when feedback arrives.
    store.bump_serve_count(uhash, intent, selected)

    # Look up the instruction TEXT for the chosen strategy — this is the payload
    # the caller's LLM will use. Read from config (admin-owned); may be absent
    # if config isn't seeded yet (then we return no instruction, not an error).
    instr = store.get_active_instruction(selected)
    instruction = None
    if instr and instr.get("instruction_text"):
        instruction = StrategyInstruction(
            strategy=selected,
            version=instr.get("version", "v1"),
            format_type=store.get_strategy_format_type(selected),
            text=instr["instruction_text"],
        )

    # Mint this turn's id (also the receipt's primary key).
    response_id = new_response_id()
    store.write_pending_response({
        "response_id":          response_id,
        "user_id_hash":         uhash,
        "session_id_optional":  req.session_id,
        "ts":                   utcnow_iso(),
        "intent":               intent,
        "selected_strategy":    selected,
        "selection_method":     method,
        "ucb_at_selection":     ucb_at,
        "instruction_version":  instruction.version if instruction else None,
        "suggested_intent":     suggested,
        # The reward's target, frozen at serve time. The rewards app credits
        # THIS, never what any client claims later.
        "attribution_bandit_pk": {"user_id_hash": uhash, "intent": intent},
        "attribution_bandit_sk": selected,
    })

    # Receipt persisted — the turn is real now. selection_method rides as a
    # property so Logs Insights can show the round_robin -> ucb shift.
    emit("TurnServed", selection_method=method)

    return TurnResponse(
        turn_id=response_id,
        session_id=req.session_id,
        user_id=req.user_id,
        classification=Classification(intent=intent),
        selected_strategy=selected,
        suggested_intent=suggested,
        reward_applied=reward_applied,
        selection_method=method,
        instruction=instruction,
    )
