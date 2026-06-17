"""Pure-logic tests for round-robin -> UCB selection — no AWS, no network."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.selection import compute_ucb, select_strategy_from_rows


def _row(strategy, count, total_reward=0.0):
    return {"strategy": strategy, "count": count, "total_reward": total_reward}


def test_empty_rows_returns_none():
    assert select_strategy_from_rows([]) is None


def test_round_robin_picks_first_unpulled_in_input_order():
    rows = [_row("a", 1), _row("b", 0), _row("c", 0)]
    assert select_strategy_from_rows(rows)["strategy"] == "b"


def test_cold_cell_picks_first_arm():
    rows = [_row("a", 0), _row("b", 0)]
    assert select_strategy_from_rows(rows)["strategy"] == "a"


def test_ucb_prefers_higher_average_when_counts_equal():
    rows = [_row("good", 5, 4.0), _row("bad", 5, -2.0)]
    assert select_strategy_from_rows(rows)["strategy"] == "good"


def test_ucb_explores_undersampled_arm():
    # An arm pulled once gets a large exploration bonus vs a heavily
    # pulled arm with a mediocre average.
    rows = [_row("heavy", 100, 10.0), _row("light", 1, 0.0)]
    assert select_strategy_from_rows(rows)["strategy"] == "light"


def test_unpulled_ucb_is_infinite():
    assert compute_ucb(0, 0.0, 10) == float("inf")


def test_ucb_formula():
    # avg=0.5, N=10, count=4 -> 0.5 + sqrt(2*ln(10)/4)
    import math
    expected = 0.5 + math.sqrt(2 * math.log(10) / 4)
    assert abs(compute_ucb(4, 2.0, 10) - expected) < 1e-9


def test_selection_is_deterministic_on_ties():
    rows = [_row("alpha", 3, 1.5), _row("beta", 3, 1.5)]
    picks = {select_strategy_from_rows(rows)["strategy"] for _ in range(20)}
    assert len(picks) == 1  # same state -> same pick, always
