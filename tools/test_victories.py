"""Tests for ai_diplomacy.victories (multi-victory scoring, next game v1).

Pure scoring only -- no engine, no LLM, no I/O. Spec: NEXT_RUN_PROPOSAL.md
§8.1 and §7 item 9.

Usage: cd <repo> && PYTHONPATH=. <venv>/bin/python -m pytest tools/test_victories.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_diplomacy.victories import (  # noqa: E402
    check_conquest_winner,
    check_economic_winner,
    diplomatic_scores,
    final_scores,
    rank_winners,
    summarize_victories,
)


# --- Conquest: centre line 25 (win_line is a parameter, never hard-coded) ---

def test_conquest_below_line_no_winner():
    assert check_conquest_winner({"GERMANY": 24, "SOVIET": 10}, 25) is None


def test_conquest_at_line_wins():
    assert check_conquest_winner({"GERMANY": 25, "SOVIET": 10}, 25) == "GERMANY"


def test_conquest_highest_count_wins_not_first_key():
    # Both reach the line; the higher centre count wins, not dict order.
    assert check_conquest_winner({"GERMANY": 25, "SOVIET": 27}, 25) == "SOVIET"


def test_conquest_tie_is_lexicographically_first():
    result = summarize_victories({
        "centers": {"SOVIET": 25, "GERMANY": 25},
        "stocks": {}, "treaties": {}, "guarantees": [],
        "satisfaction": {}, "year": 1943, "win_line": 25,
    })
    assert result["conquest"]["winner"] == "GERMANY"
    assert result["conquest"]["tied"] is True
    assert result["conquest"]["tied_with"] == ["GERMANY", "SOVIET"]


def test_conquest_empty_centers_no_winner():
    assert check_conquest_winner({}, 25) is None


# --- Economic: stock = production + gold, first to 20 wins ---

def test_economic_production_plus_gold_reaches_threshold():
    # 19 production + 1 gold = 20: combined stock counts, not either alone.
    stocks = {"USA": {"production": 19, "gold": 1}, "GERMANY": {"production": 19, "gold": 0}}
    assert check_economic_winner(stocks) == "USA"
    assert check_economic_winner(stocks, threshold=20) == "USA"


def test_economic_below_threshold_no_winner():
    stocks = {"USA": {"production": 10, "gold": 9}, "GERMANY": {"production": 5, "gold": 5}}
    assert check_economic_winner(stocks) is None


def test_economic_highest_stock_wins_when_both_above_line():
    stocks = {"USA": {"production": 20, "gold": 0}, "GERMANY": {"production": 15, "gold": 10}}
    assert check_economic_winner(stocks) == "GERMANY"


def test_economic_tie_is_lexicographically_first():
    result = summarize_victories({
        "centers": {}, "stocks": {
            "USA": {"production": 10, "gold": 10},
            "GERMANY": {"production": 20, "gold": 0},
        },
        "treaties": {}, "guarantees": [], "satisfaction": {},
        "year": 1944, "win_line": 25,
    })
    assert result["economic"]["winner"] == "GERMANY"
    assert result["economic"]["tied"] is True
    assert result["economic"]["tied_with"] == ["GERMANY", "USA"]


def test_economic_nobody_reaches_threshold_final_compares_stock():
    # Nobody at 20: no mid-game economic winner; the 1945 final still
    # ranks by stock through final_scores (stock x2 component).
    stocks = {"USA": {"production": 10, "gold": 9}, "GERMANY": {"production": 5, "gold": 5}}
    assert check_economic_winner(stocks) is None
    result = summarize_victories({
        "centers": {"USA": 5, "GERMANY": 5},
        "stocks": stocks, "treaties": {}, "guarantees": [],
        "satisfaction": {"USA": 50, "GERMANY": 50},
        "year": 1945, "win_line": 25,
    })
    assert result["economic"]["winner"] is None
    assert result["is_final"] is True
    # Same centres (5x10=50) and same satisfaction (5.0 dip each);
    # USA stock 19 vs GERMANY 10 -> final 50+38+5=93 vs 50+20+5=75.
    assert result["final"]["scores"] == {"USA": 93.0, "GERMANY": 75.0}
    assert result["final"]["winner"] == "USA"
    assert result["final"]["tied"] is False


# --- Diplomatic: treaties x10 + guarantees x5 + satisfaction/10 ---

def test_diplomatic_arithmetic():
    # 2 treaties + 1 guarantee + satisfaction 76 = 20 + 5 + 7.6 = 32.6.
    scores = diplomatic_scores(
        {"BRITAIN": 2},
        [{"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "S1938M"}],
        {"BRITAIN": 76},
    )
    assert scores == {"BRITAIN": 32.6}


def test_diplomatic_guarantee_credits_guarantor_not_target():
    scores = diplomatic_scores(
        {},
        [{"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "S1938M"}],
        {"BRITAIN": 50, "AUSTRIA": 50},
    )
    assert scores["BRITAIN"] == 10.0  # 0 + 5 + 5.0
    assert scores["AUSTRIA"] == 5.0  # 0 + 0 + 5.0, no guarantee credit


def test_diplomatic_treaty_count_capped_at_two():
    # Max 2 treaties per power (peace_systems.MAX_TREATIES_PER_POWER):
    # 3 in the input still scores as 2.
    scores = diplomatic_scores({"BRITAIN": 3}, [], {"BRITAIN": 0})
    assert scores == {"BRITAIN": 20.0}


def test_diplomatic_missing_satisfaction_scores_zero():
    scores = diplomatic_scores({"BRITAIN": 1}, [], {})
    assert scores == {"BRITAIN": 10.0}


def test_diplomatic_raw_registry_shape():
    # {"treaties": [...]} registry records count one per side, active only.
    scores = diplomatic_scores(
        {"treaties": [
            {"a": "GERMANY", "b": "ITALY", "active": True},
            {"a": "GERMANY", "b": "SPAIN", "active": False},
        ]},
        [], {"GERMANY": 0, "ITALY": 0},
    )
    assert scores["GERMANY"] == 10.0
    assert scores["ITALY"] == 10.0


# --- Final score: centres x10 + stock x2 + diplomatic score ---

def test_final_score_arithmetic():
    # 10 centres, stock 6 production + 4 gold = 10, dip 32.6:
    # 100 + 20 + 32.6 = 152.6.
    scores = final_scores(
        {"BRITAIN": 10},
        {"BRITAIN": {"production": 6, "gold": 4}},
        {"BRITAIN": 32.6},
    )
    assert scores == {"BRITAIN": 152.6}


def test_final_score_missing_components_count_zero():
    scores = final_scores({"BRITAIN": 3}, {}, {})
    assert scores == {"BRITAIN": 30.0}


# --- rank_winners: deterministic ordering ---

def test_rank_winners_orders_by_score_then_name():
    assert rank_winners({"B": 10, "A": 10, "C": 20}) == [("C", 20), ("A", 10), ("B", 10)]


# --- summarize_victories: final-year gating and ties ---

def test_summarize_before_1945_diplomatic_and_final_are_none():
    result = summarize_victories({
        "centers": {"GERMANY": 20},
        "stocks": {"GERMANY": {"production": 15, "gold": 0}},
        "treaties": {"GERMANY": 1}, "guarantees": [],
        "satisfaction": {"GERMANY": 60},
        "year": 1944, "win_line": 25,
    })
    assert result["is_final"] is False
    assert result["diplomatic"] is None
    assert result["final"] is None
    assert result["note"] is not None and "未终局" in result["note"]
    # Conquest / economic lines are still judged mid-game.
    assert result["conquest"]["winner"] is None
    assert result["economic"]["winner"] is None


def test_summarize_1945_computes_diplomatic_and_final():
    result = summarize_victories({
        "centers": {"BRITAIN": 10, "GERMANY": 8},
        "stocks": {
            "BRITAIN": {"production": 6, "gold": 4},
            "GERMANY": {"production": 5, "gold": 5},
        },
        "treaties": {"BRITAIN": 2},
        "guarantees": [{"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "S1938M"}],
        "satisfaction": {"BRITAIN": 76, "GERMANY": 50},
        "year": 1945, "win_line": 25,
    })
    assert result["is_final"] is True
    assert result["note"] is None
    assert result["diplomatic"]["scores"] == {"BRITAIN": 32.6, "GERMANY": 5.0}
    assert result["diplomatic"]["winner"] == "BRITAIN"
    # Final: BRITAIN 100+20+32.6=152.6, GERMANY 80+20+5=105.0.
    assert result["final"]["scores"] == {"BRITAIN": 152.6, "GERMANY": 105.0}
    assert result["final"]["winner"] == "BRITAIN"
    assert result["conquest"]["winner"] is None
    assert result["economic"]["winner"] is None


def test_summarize_final_tie_flagged_not_silently_picked():
    result = summarize_victories({
        "centers": {"GERMANY": 10, "SOVIET": 10},
        "stocks": {
            "GERMANY": {"production": 5, "gold": 5},
            "SOVIET": {"production": 5, "gold": 5},
        },
        "treaties": {}, "guarantees": [],
        "satisfaction": {"GERMANY": 50, "SOVIET": 50},
        "year": 1945, "win_line": 25,
    })
    assert result["final"]["scores"] == {"GERMANY": 125.0, "SOVIET": 125.0}
    assert result["final"]["winner"] == "GERMANY"  # lexicographically first
    assert result["final"]["tied"] is True
    assert result["final"]["tied_with"] == ["GERMANY", "SOVIET"]
    assert result["diplomatic"]["tied"] is True


def test_summarize_missing_win_line_reports_note_not_guess():
    result = summarize_victories({
        "centers": {"GERMANY": 30}, "stocks": {},
        "treaties": {}, "guarantees": [], "satisfaction": {},
        "year": 1945,
    })
    assert result["conquest"]["winner"] is None
    assert result["conquest"]["threshold"] is None
    assert "win_line" in (result["conquest"]["note"] or "")
    # Other lines are unaffected by the missing win_line.
    assert result["diplomatic"] is not None
    assert result["final"] is not None
