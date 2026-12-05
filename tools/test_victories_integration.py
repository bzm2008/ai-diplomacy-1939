"""Multi-victory wiring tests (pytest, no LLM calls, no run dir).

Covers the third-wave wiring: lm_game._check_v2_victories (conquest /
economic judged after every settled phase, diplomatic + final scores
only once the year is >= 1945), and the check_run.py victory section
against a synthetic run directory.

Usage: cd <repo> && <venv>/bin/python -m pytest tools/test_victories_integration.py -q
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DIP_MECHANICS_SEED", "42")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

from lm_game import _check_v2_victories  # noqa: E402


class _TreatyRegistry:
    def __init__(self, treaties):
        self._treaties = treaties

    def to_dict(self):
        return {"treaties": self._treaties}


def _mech(stock=None, treaties=None, guarantees=None, scores=None):
    return SimpleNamespace(
        resources=SimpleNamespace(stock=stock or {}),
        peace=SimpleNamespace(treaties=_TreatyRegistry(treaties or [])),
        # One focus event carrying the whole guarantees list, as the
        # real focus_events do (each event's "guarantees" is a list).
        focus_events=[{"guarantees": list(guarantees or [])}] if guarantees else [],
        satisfaction=SimpleNamespace(scores=scores or {}),
    )


def _game(centers, win=25):
    return SimpleNamespace(
        powers={p: SimpleNamespace(centers=list(cs)) for p, cs in centers.items()},
        win=win,
    )


def test_conquest_winner_after_settlement():
    game = _game({"GERMANY": ["BER"] * 25, "BRITAIN": ["LON"] * 8, "SOVIET": ["MOS"] * 8})
    out = _check_v2_victories(game, _mech(), "S1943M")
    assert out is not None
    assert out["conquest"]["winner"] == "GERMANY"
    assert out["economic"]["winner"] is None
    assert out["diplomatic"] is None  # year < 1945: not judged
    assert out["final"] is None


def test_economic_winner_stock_is_production_plus_gold():
    game = _game({"GERMANY": ["BER"] * 10, "BRITAIN": ["LON"] * 8})
    mech = _mech(stock={
        "GERMANY": {"production": 15, "gold": 5},  # 20 total: first to 20
        "BRITAIN": {"production": 10, "gold": 9},  # 19: not there yet
    })
    out = _check_v2_victories(game, mech, "F1944M")
    assert out["economic"]["winner"] == "GERMANY"
    assert out["conquest"]["winner"] is None


def test_no_winner_early():
    game = _game({"GERMANY": ["BER"] * 10, "BRITAIN": ["LON"] * 8})
    mech = _mech(stock={"GERMANY": {"production": 3, "gold": 1}})
    out = _check_v2_victories(game, mech, "S1938M")
    assert out["conquest"]["winner"] is None
    assert out["economic"]["winner"] is None


def test_final_standings_at_1945():
    game = _game({"BRITAIN": ["LON"] * 8, "GERMANY": ["BER"] * 10})
    mech = _mech(
        stock={"BRITAIN": {"production": 5, "gold": 2}, "GERMANY": {"production": 3, "gold": 1}},
        treaties=[
            {"a": "BRITAIN", "b": "FRANCE", "active": True},
            {"a": "BRITAIN", "b": "USA", "active": True},
            {"a": "GERMANY", "b": "ITALY", "active": True},
        ],
        guarantees=[{"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "S1938M"}],
        scores={"BRITAIN": 80, "GERMANY": 60},
    )
    out = _check_v2_victories(game, mech, "W1945A")
    # Diplomatic: BRITAIN 2*10 + 5 + 80/10 = 33; GERMANY 10 + 60/10 = 16.
    assert out["diplomatic"]["winner"] == "BRITAIN"
    # Final: BRITAIN 8*10 + (5+2)*2 + 33 = 127; GERMANY 10*10 + (3+1)*2 + 16 = 124.
    assert out["final"]["winner"] == "BRITAIN"


def test_no_win_line_means_no_conquest_guess():
    game = _game({"GERMANY": ["BER"] * 25}, win=None)
    out = _check_v2_victories(game, _mech(), "S1943M")
    assert out["conquest"]["winner"] is None


def test_missing_resources_state_does_not_crash():
    game = _game({"GERMANY": ["BER"] * 25})
    mech = SimpleNamespace(peace=SimpleNamespace(treaties=_TreatyRegistry([])),
                           focus_events=[], satisfaction=SimpleNamespace(scores={}))
    out = _check_v2_victories(game, mech, "S1943M")
    assert out is not None
    assert out["conquest"]["winner"] == "GERMANY"


def test_check_run_prints_victory_section(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "general_game.log").write_text("")
    save = {
        "map": "europe1937-v2",
        "phases": [{"state": {
            "phase": "W1945A",
            "centers": {
                "BRITAIN": ["LON"] * 8,
                "GERMANY": ["BER"] * 10,
            },
        }}],
        "mechanics_state": {
            "resources": {"stock": {
                "BRITAIN": {"production": 5, "gold": 2},
                "GERMANY": {"production": 3, "gold": 1},
            }},
            "peace": {"treaties": {"treaties": [
                {"a": "BRITAIN", "b": "FRANCE", "active": True},
                {"a": "BRITAIN", "b": "USA", "active": True},
                {"a": "GERMANY", "b": "ITALY", "active": True},
            ]}},
            "focus_events": [{"guarantees": [
                {"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "S1938M"},
            ]}],
            "satisfaction": {"scores": {"BRITAIN": 80, "GERMANY": 60}},
        },
    }
    (run_dir / "lmvsgame.json").write_text(json.dumps(save))
    proc = subprocess.run(
        [sys.executable, "-I", str(REPO / "tools" / "check_run.py"), str(run_dir)],
        capture_output=True, text=True, cwd=str(REPO / "tools"),
    )
    assert proc.returncode == 0, proc.stderr
    assert "== 胜利结算" in proc.stdout
    assert "BRITAIN" in proc.stdout
