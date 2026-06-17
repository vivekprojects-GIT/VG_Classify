"""End-to-end test of the turn-orchestration loop against an in-memory fake
store (no AWS). Covers the parts handler_test monkeypatches away: round-robin
selection, reward attribution to the PREVIOUS turn's arm across turns, and
unknown-intent coercion."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from models import Classification, TurnRequest
from services.turn import handle_turn

INTENT_MENU = {
    "Decision": ["standard_llm", "decision_card", "pros_cons_table",
                 "step_by_step_reasoning"],
}
INSTRUCTIONS = {
    "standard_llm":    "Respond in whatever format best fits the question.",
    "decision_card":   "Produce a card: a bold headline line, then bullets.",
    "pros_cons_table": "Produce a markdown table: Pros and Cons.",
}


class FakeStore:
    """Seeded Decision config + empty bandit, entirely in memory."""
    def __init__(self):
        self.bandit = {}
        self.receipts = []

    def list_active_intents(self):
        return {"Decision", "Comparison"}

    def get_policy_strategies(self, intent):
        return INTENT_MENU.get(intent, ["standard_llm"])

    def get_or_create_cell(self, user_id_hash, intent, strategies):
        rows = []
        for s in strategies:
            self.bandit.setdefault(
                (intent, s), {"strategy": s, "count": 0, "total_reward": 0.0})
            rows.append(self.bandit[(intent, s)])
        return rows

    def bump_serve_count(self, user_id_hash, intent, strategy):
        self.bandit[(intent, strategy)]["count"] += 1

    def get_active_instruction(self, strategy):
        if strategy in INSTRUCTIONS:
            return {"instruction_text": INSTRUCTIONS[strategy], "version": "v1"}
        return None

    def get_strategy_format_type(self, strategy):
        return "*"

    def write_pending_response(self, doc):
        self.receipts.append({**doc, "reward_status": "PENDING"})

    def get_latest_pending_response(self, user_id_hash, session_id):
        for r in reversed(self.receipts):
            if (r["session_id_optional"] == session_id
                    and r["user_id_hash"] == user_id_hash
                    and r["reward_status"] == "PENDING"):
                return r
        return None

    def get_response(self, response_id):
        return next((r for r in self.receipts
                     if r["response_id"] == response_id), None)

    def mark_response_rewarded(self, response_id, user_id_hash, signal,
                               normalized_reward):
        for r in self.receipts:
            if (r["response_id"] == response_id
                    and r["user_id_hash"] == user_id_hash
                    and r["reward_status"] == "PENDING"):
                r["reward_status"] = "APPLIED"
                return True
        return False

    def apply_reward_counters(self, user_id_hash, intent, strategy, reward):
        self.bandit[(intent, strategy)]["total_reward"] += reward


U = "u_9f8e7d6c5b4a3210"   # already-hashed key (orchestrator hashes upstream)
S = "session-001"


def _req(intent, signals=None):
    return TurnRequest(
        user_id=U, session_id=S,
        classification=Classification(intent=intent), signals=signals or [],
    )


def test_first_turn_is_round_robin_no_reward():
    store = FakeStore()
    resp = handle_turn(store, _req("Decision"))
    assert resp.selected_strategy == "standard_llm"     # first arm in the menu
    assert resp.selection_method == "round_robin"
    assert resp.reward_applied is None
    assert resp.instruction is not None
    assert resp.classification.intent == "Decision"


def test_reward_lands_on_previous_arm_and_round_robin_advances():
    store = FakeStore()
    handle_turn(store, _req("Decision"))                  # serves standard_llm
    resp = handle_turn(store, _req("Decision", ["thumbs_up"]))
    assert resp.reward_applied == 0.5                     # +0.5 (inferred positive)
    assert store.bandit[("Decision", "standard_llm")]["total_reward"] == 0.5
    assert resp.selected_strategy == "decision_card"      # next unpulled arm


def test_explicit_negative_reward_attribution():
    store = FakeStore()
    handle_turn(store, _req("Decision"))
    handle_turn(store, _req("Decision", ["thumbs_up"]))   # serves decision_card
    resp = handle_turn(store, _req("Decision", ["format_change_request"]))
    assert resp.reward_applied == -1.0                    # -1.0 (explicit negative)
    assert store.bandit[("Decision", "decision_card")]["total_reward"] == -1.0


def test_unknown_intent_coerced_to_unmapped():
    store = FakeStore()
    resp = handle_turn(store, _req("Pricing"))            # not an active intent
    assert resp.classification.intent == "unmapped"
    assert resp.suggested_intent == "Pricing"
    assert resp.selected_strategy == "standard_llm"


def test_one_receipt_per_turn_and_previous_closed():
    store = FakeStore()
    handle_turn(store, _req("Decision"))
    handle_turn(store, _req("Decision", ["thumbs_up"]))
    assert len(store.receipts) == 2
    assert store.receipts[0]["reward_status"] == "APPLIED"   # turn 1 rewarded
    assert store.receipts[1]["reward_status"] == "PENDING"   # turn 2 awaits feedback


def test_ambiguous_signals_close_receipt_without_moving_arm():
    store = FakeStore()
    handle_turn(store, _req("Decision"))                  # serves standard_llm
    # explicit praise AND explicit reshape at the same magnitude → ambiguous
    resp = handle_turn(
        store, _req("Decision", ["format_praise_explicit", "format_change_request"]))
    assert resp.reward_applied is None
    assert store.bandit[("Decision", "standard_llm")]["total_reward"] == 0.0
    assert store.receipts[0]["reward_status"] == "APPLIED"   # still closed out
