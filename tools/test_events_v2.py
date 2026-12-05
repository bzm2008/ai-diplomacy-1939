# 事件系统 v2 测试（下一局）：抽完放回、空战事件、太平洋战争定时事件。
# 用法：cd <repo> && PYTHONPATH=. <venv>/bin/python -m pytest tools/test_events_v2.py -v
# 不调用大模型：裁判默认走种子随机/公式兜底；空袭登记用 stub card_state 验证，
# 不直接断言 cards.register_air_raid（对方未落地时测试也不挂）。
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DIP_LAYA", "0")
os.environ.setdefault("DIP_MECHANICS_SEED", "42")
os.environ.pop("DIP_JUDGE_MODEL", None)  # 裁判默认走种子随机/公式兜底，不联网

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

from ai_diplomacy import events as events_mod  # noqa: E402
from ai_diplomacy import judge as judge_director  # noqa: E402
from ai_diplomacy.cards import get_card_manager  # noqa: E402
from ai_diplomacy.events import (  # noqa: E402
    AIR_EVENTS,
    DRAWABLE_EVENT_IDS,
    EVENT_IDS,
    EVENT_TEXTS,
    EventManager,
)
from ai_diplomacy.game_history import GameHistory  # noqa: E402
from ai_diplomacy.mechanics import get_mechanics_manager  # noqa: E402


class FakeDirector:
    """Deterministic stand-in for JudgeDirector (injected via set_director)."""

    def __init__(self, pick=None, timing="this_phase", confidence=0.9):
        self.pick = pick
        self.timing = timing
        self.confidence = confidence
        self.calls = []

    def choose(self, state_summary, question_id, instructions, options, rng):
        self.calls.append(question_id)
        keys = list(options.keys())
        choice = self.pick if self.pick in keys else keys[0]
        return choice, self.confidence, "judge"

    def choose_timing(self, state_summary, rng):
        return self.timing, self.confidence, "judge"


def fresh_game():
    g = Game(map_name="europe1939")
    get_card_manager(g)
    get_mechanics_manager(g)
    return g


def draw_forced(g, card_id, pick="GERMANY", timing="this_phase"):
    """Force one draw of card_id with a fake director; returns (events, record)."""
    ev = get_mechanics_manager(g).events
    ev.force_next_card(card_id)
    fake = FakeDirector(pick=pick, timing=timing)
    judge_director.set_director(fake)
    try:
        rec = ev.draw_event(g, GameHistory(), "S1939M")
    finally:
        judge_director.set_director(None)
    return ev, rec


# ---------------------------------------------------------------- 抽卡规则
def test_draw_with_replacement_repeats_and_never_consumes_deck():
    mgr = EventManager({"seed": 7})
    assert mgr.with_replacement is True
    assert len(DRAWABLE_EVENT_IDS) == 11
    assert "pacific_war" not in DRAWABLE_EVENT_IDS
    drawn = [mgr.draw_card_id() for _ in range(12)]
    assert all(c in DRAWABLE_EVENT_IDS for c in drawn), drawn
    # 12 次抽 11 张池，鸽巢原理：同一事件必在 12 次内重复出现。
    assert len(set(drawn)) < 12, drawn
    assert sorted(mgr.deck) == sorted(DRAWABLE_EVENT_IDS), mgr.deck


def test_draw_same_seed_reproducible():
    seqs = [[EventManager({"seed": 99}).draw_card_id() for _ in range(20)]]
    seqs.append([EventManager({"seed": 99}).draw_card_id() for _ in range(20)])
    assert seqs[0] == seqs[1], seqs[0]


def test_pacific_war_never_drawn_randomly():
    mgr = EventManager({"seed": 1234})
    assert all(mgr.draw_card_id() != "pacific_war" for _ in range(500))


def test_legacy_mode_unchanged():
    legacy = EventManager({"seed": 7, "with_replacement": False})
    drawn = [legacy.draw_card_id() for _ in range(11)]
    assert sorted(drawn) == sorted(DRAWABLE_EVENT_IDS), drawn
    assert legacy.draw_card_id() is None and legacy.deck == []
    restored = EventManager({"seed": 7, "with_replacement": False, "deck": [],
                             "drawn": [{"card_id": c} for c in DRAWABLE_EVENT_IDS]})
    assert restored.deck == []
    g = fresh_game()
    empty = EventManager({"seed": 7, "with_replacement": False, "deck": [],
                          "drawn": [{"card_id": c} for c in DRAWABLE_EVENT_IDS]})
    assert empty.draw_event(g, GameHistory(), "S1939M") is None
    # 旧模式的 with_replacement=False 能从存档 round-trip 回来。
    assert EventManager.from_dict(legacy.to_dict()).with_replacement is False


# ---------------------------------------------------------------- 新事件 id
def test_new_event_ids_registered_and_drawable():
    for card_id in ("air_battle_britain", "london_air_raid", "ruhr_air_raid", "pacific_war"):
        assert card_id in EVENT_IDS, card_id
    for card_id in AIR_EVENTS:
        assert card_id in DRAWABLE_EVENT_IDS, card_id
        assert card_id in EVENT_TEXTS, card_id
    assert "pacific_war" in EVENT_TEXTS


def test_event_texts_have_no_brackets():
    for card_id, text in EVENT_TEXTS.items():
        assert "【" not in text and "】" not in text, card_id
    # 新事件文案确实写进了会被读取的 events.json（1937 优先，1939 回退）。
    for sub in ("prompts_1937", "prompts_1939"):
        data = json.loads((REPO / "ai_diplomacy" / sub / "events.json").read_text(encoding="utf-8"))
        for card_id in ("air_battle_britain", "london_air_raid", "ruhr_air_raid", "pacific_war"):
            assert card_id in data, (sub, card_id)


# ---------------------------------------------------------------- 空战事件
def test_air_raid_registration_with_stub_card_state():
    stub: dict = {}
    events_mod._register_air_raid(stub, "LON", 1)
    assert stub == {"air_raids": {"LON": 1}}, stub
    events_mod._fallback_register_air_raid(stub, "BER", 1)
    assert stub["air_raids"] == {"LON": 1, "BER": 1}, stub


def test_air_events_drawable_and_register_raid():
    germany_homes = {"BER", "KIE", "MUN", "VIE"}
    for card_id in ("air_battle_britain", "london_air_raid", "ruhr_air_raid"):
        g = fresh_game()
        ev, rec = draw_forced(g, card_id, pick="GERMANY")
        assert rec["card_id"] == card_id, rec
        assert not rec["fizzled"], rec
        assert rec["targets"] == ["GERMANY"], rec
        assert rec["province"] in germany_homes, rec
        assert rec["air_raid"] == {"province": rec["province"], "duration": 1}, rec
        assert rec["province"] in rec["text"] and "−1" in rec["text"], rec["text"]
        assert "【" not in rec["text"] and "】" not in rec["text"]
        # 空袭已登记进卡牌状态（镜像在 live manager 上）。
        assert get_card_manager(g).air_raids.get(rec["province"]) == 1


def test_air_battle_britain_is_global():
    g = fresh_game()
    ev, rec = draw_forced(g, "air_battle_britain", pick="GERMANY")
    assert not rec["fizzled"]
    assert "空战" in ev.context_block_for_power(g, "SPAIN", {}, "S1939M")


def test_air_event_next_movement_registers_on_activation():
    g = fresh_game()
    ev, rec = draw_forced(g, "london_air_raid", pick="GERMANY", timing="next_movement")
    assert not rec["fizzled"]
    assert ev.pending is not None and "air_raid" not in rec
    ev.begin_phase(g, "F1939M")
    assert ev.active is not None and ev.active["card_id"] == "london_air_raid"
    assert ev.active["air_raid"] == {"province": rec["province"], "duration": 1}


# ---------------------------------------------------------------- 太平洋战争
def test_pacific_war_fires_once_at_w1941a():
    mgr = EventManager({"seed": 7})
    assert mgr.check_scheduled_events(None, "W1940A") == []
    assert mgr.pacific_debuff_pending is False
    triggered = mgr.check_scheduled_events(None, "W1941A")
    assert len(triggered) == 1, triggered
    rec = triggered[0]
    assert rec["card_id"] == "pacific_war" and rec["source"] == "scheduled"
    assert rec["targets"] == ["USA"] and not rec["fizzled"]
    assert "两线作战牵制" in rec["text"], rec["text"]
    assert mgr.pacific_war_triggered is True
    assert mgr.pacific_debuff_pending is True
    # 同一冬季重复调用、下一冬季再调用，都不再触发。
    assert mgr.check_scheduled_events(None, "W1941A") == []
    assert mgr.check_scheduled_events(None, "W1942A") == []
    # 资源模块在 W1942A 读标志执行扣费：只消费一次。
    assert mgr.consume_pacific_debuff() is True
    assert mgr.consume_pacific_debuff() is False
    assert mgr.pacific_debuff_pending is False
    # resume 后仍只触发一次。
    resumed = EventManager.from_dict(mgr.to_dict())
    assert resumed.pacific_war_triggered is True
    assert resumed.check_scheduled_events(None, "W1941A") == []


def test_pacific_war_via_module_level_hook():
    g = fresh_game()
    ev = get_mechanics_manager(g).events
    assert events_mod.check_scheduled_events(g, "W1941A")[0]["card_id"] == "pacific_war"
    assert ev.pacific_debuff_pending is True
    assert events_mod.check_scheduled_events(g, "W1941A") == []
