"""Pure-logic tests for signal scoring — no AWS, no network."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.scoring import AMBIGUOUS_SIGNAL, score_signals


def test_no_signals_moves_nothing():
    assert score_signals([]) == (None, None)


def test_unknown_signals_move_nothing():
    assert score_signals(["made_up_signal"]) == (None, None)


def test_thumbs_up_is_weak_positive():
    reward, signal = score_signals(["thumbs_up"])
    assert signal == "thumbs_up"
    assert 0 < reward < 1  # inferred (+1) normalized by the ±2 scale


def test_explicit_format_signal_is_full_magnitude():
    reward, signal = score_signals(["format_praise_explicit"])
    assert signal == "format_praise_explicit"
    assert reward == 1.0

    reward, signal = score_signals(["format_change_request"])
    assert signal == "format_change_request"
    assert reward == -1.0


def test_explicit_outweighs_inferred_in_same_turn():
    # thumbs_up (+1 inferred) + format_change_request (-2 explicit):
    # strongest |delta| wins — the explicit reshape.
    reward, signal = score_signals(["thumbs_up", "format_change_request"])
    assert signal == "format_change_request"
    assert reward == -1.0


def test_politeness_firewall_never_moves_format():
    # All content-only signals: zero format evidence -> nothing moves.
    for s in ("it_worked_statement", "deeper_question",
              "content_correction", "reask_same_question", "no_signal"):
        assert score_signals([s]) == (None, None), s


def test_contradiction_at_top_magnitude_is_ambiguous():
    reward, signal = score_signals(
        ["format_praise_explicit", "format_change_request"]
    )
    assert reward is None
    assert signal == AMBIGUOUS_SIGNAL


def test_opposite_inferred_signals_are_ambiguous():
    reward, signal = score_signals(["thumbs_up", "thumbs_down"])
    assert reward is None
    assert signal == AMBIGUOUS_SIGNAL
