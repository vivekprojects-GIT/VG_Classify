"""Apply one reward to the learning state — the SAME logic the rewards
Lambda runs (rewards/app/service.py mirrors this module; classify/ is the
source of truth for shared logic).

Used directly by classify only when APE_REWARD_SQS_URL is unset (local dev /
pre-queue). With the queue configured, this code path runs in the rewards
Lambda instead — byte-for-byte the same rules:

  1. Look up the receipt by response_id (strongly consistent read).
  2. GUARDS: receipt must exist; user_id_hash must match (no cross-user
     poisoning). Both failures are PERMANENT — log + drop, never retry.
  3. Claim the receipt FIRST (conditional PENDING -> APPLIED). If the claim
     fails, the reward was already applied — exit. This makes the whole
     operation idempotent under at-least-once delivery: the bandit ADD can
     never run twice for one receipt.
  4. If reward is not None, ADD it to the arm the receipt's STORED
     attribution names (never what any client claims). reward None
     (ambiguous signals) closes the receipt without touching the arm.

Ordering note (deliberate): claim-then-add means a crash between the two
loses one reward (at-most-once on the counter) instead of ever counting one
twice. For a learning counter, a rare missing +1 is noise; a double-count is
bias. We chose the noise.
"""
from __future__ import annotations

from typing import Optional

from log import get_logger
from store.dynamo import DynamoStore

log = get_logger(__name__)


def apply_reward(
    store: DynamoStore,
    response_id: str,
    user_id_hash: str,
    signal: str,
    reward: Optional[float],
) -> None:
    receipt = store.get_response(response_id)
    if receipt is None:
        log.warning("reward skipped: response_id %s not found", response_id)
        return

    if receipt.get("user_id_hash") != user_id_hash:
        log.warning(
            "reward refused: user_id_hash mismatch on response_id %s", response_id
        )
        return

    claimed = store.mark_response_rewarded(
        response_id=response_id,
        user_id_hash=user_id_hash,
        signal=signal,
        normalized_reward=reward,
    )
    if not claimed:
        log.info("reward already applied for response_id %s — noop", response_id)
        return

    if reward is None:
        log.info(
            "ambiguous signals on %s — receipt closed, bandit untouched",
            response_id,
        )
        return

    # Credit the arm the SERVER stored at serve time (covers the unmapped
    # coercion case automatically — the client's label is irrelevant here).
    pk = receipt.get("attribution_bandit_pk") or {}
    intent = pk.get("intent") or receipt.get("intent")
    strategy = receipt.get("attribution_bandit_sk") or receipt.get("selected_strategy")
    store.apply_reward_counters(
        user_id_hash=user_id_hash,
        intent=intent,
        strategy=strategy,
        reward=float(reward),
    )
    log.info(
        "reward %.2f applied: %s -> (%s, %s, %s)",
        reward, response_id, user_id_hash, intent, strategy,
    )
