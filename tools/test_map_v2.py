"""Tests for the europe1937-v2 map (next game): 48 centers, 25 to win,
13 resource provinces, AUSTRIA + CZECHOSLOVAKIA as playable minors.

Run: cd <repo> && <venv>/bin/python -m pytest tools/test_map_v2.py
No LLM calls, no game run, no writes outside the repo.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

from diplomacy import Game  # noqa: E402

from ai_diplomacy.agent import ALL_POWERS  # noqa: E402
from ai_diplomacy.resource_data import RESOURCE_PROVINCES  # noqa: E402
import run_game  # noqa: E402

MAP_PATH = REPO / "diplomacy" / "maps" / "europe1937-v2.map"


def test_check_map_passes_on_v2_map():
    proc = subprocess.run(
        [sys.executable, str(REPO / "tools" / "check_map.py"), str(MAP_PATH)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "资源省 13 个" in proc.stdout


def test_engine_loads_v2_map():
    game = Game(map_name="europe1937-v2")
    m = game.map
    assert len(m.scs) == 48, sorted(m.scs)
    assert m.victory == [25]
    # 13 resource provinces are not supply centers ...
    assert len(RESOURCE_PROVINCES) == 13
    assert not (set(RESOURCE_PROVINCES) & set(m.scs))
    # ... but VIE/TYR/BOH are, owned by the two new minors.
    for code in ("VIE", "TYR", "BOH"):
        assert code in m.scs
    assert m.centers.get("AUSTRIA") == ["VIE", "TYR"]
    assert m.centers.get("CZECHOSLOVAKIA") == ["BOH"]
    assert not m.units.get("AUSTRIA")
    assert not m.units.get("CZECHOSLOVAKIA")
    assert "AUSTRIA" in game.powers and "CZECHOSLOVAKIA" in game.powers


def test_powers_registered():
    assert "AUSTRIA" in ALL_POWERS
    assert "CZECHOSLOVAKIA" in ALL_POWERS
    assert len(ALL_POWERS) == 22


def test_models_table_matches_sorted_powers():
    assert len(run_game.MODELS) == 22
    block = (REPO / "tools" / "run_game.py").read_text(encoding="utf-8")
    block = block.split("MODELS = [")[1].split("]")[0]
    order = re.findall(r"#\s*([A-Z_]+)", block)
    assert order == sorted(ALL_POWERS), order
    luna = ("openai", "gpt-6-luna", "KUAIPAO_BASE", "KUAIPAO_KEY")
    assert run_game.MODELS[order.index("AUSTRIA")] == luna
    assert run_game.MODELS[order.index("CZECHOSLOVAKIA")] == luna
