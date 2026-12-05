# 国策树自测（不调用大模型、不碰跑局目录与存档、不写 GitHub）。
# 用法：cd <repo> && <venv>/bin/python -m pytest tools/test_focus_trees.py
# 或直接跑：<venv>/bin/python tools/test_focus_trees.py
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

from ai_diplomacy.focus_trees import (  # noqa: E402
    FOCUS_COST,
    active_effects,
    available_focuses,
    build_annexation_event,
    check_guarantee_breach,
    complete_focus,
    get_focus,
    grant_flags,
    new_focus_state,
    resolve_annexation,
    resolve_guarantee,
    start_focus,
)
from ai_diplomacy.focus_trees import _transfer_centers  # noqa: E402


# ---------------------------------------------------------------- helpers

class FakePower:
    """Minimal stand-in for a diplomacy engine Power."""

    def __init__(self, name, centers=(), units=()):
        self.name = name
        self.centers = list(centers)
        self.units = list(units)
        self.influence = list(centers)
        self.retreats = []

    def is_eliminated(self):
        return not (self.units or self.centers or self.retreats)


class FakeGame:
    """Minimal stand-in for a diplomacy Game (hash calls recorded)."""

    def __init__(self, powers):
        self.powers = {p.name: p for p in powers}
        self.map = None  # no scs list: transfer does not filter centers
        self.hash_calls = []
        self._unit_owner_cache = None

    def update_hash(self, power, unit_type="", loc="", is_dislodged=False,
                    is_center=False, is_home=False):
        self.hash_calls.append({
            "power": power, "unit_type": unit_type, "loc": loc,
            "is_center": is_center, "is_dislodged": is_dislodged,
        })

    def clear_cache(self):
        pass


def fake_1938_game():
    germany = FakePower("GERMANY", ["BER", "MUN", "KIE"],
                        ["A BER", "A MUN", "A KIE", "A PRU", "A SIL"])
    austria = FakePower("AUSTRIA", ["VIE", "TYR"], ["A VIE"])
    czech = FakePower("CZECHOSLOVAKIA", ["BOH"], ["A BOH"])
    britain = FakePower("BRITAIN", ["LON", "EDI", "LVP"], ["A LON"])
    france = FakePower("FRANCE", ["PAR", "MAR", "BRE"], ["A PAR"])
    return FakeGame([germany, austria, czech, britain, france])


def effect_types(effects):
    return [(e["type"], e["value"]) for e in effects]


def start_ok(state, power, focus_id, phase, stock=1, facts=None):
    ok, reason = start_focus(state, power, focus_id, phase, stock, facts)
    assert ok, f"start {power}/{focus_id} at {phase} failed: {reason}"
    return reason


# ---------------------------------------------------------------- Soviet line

def test_soviet_full_line():
    state = new_focus_state()

    # 大清洗：S1937M 点下，F1937M 未到 1 年，S1938M 完成。
    start_ok(state, "SOVIET", "purge", "S1937M")
    assert state["SOVIET"] == {"current": "purge", "started_phase": "S1937M",
                               "completed": []}
    assert complete_focus(state, "SOVIET", "F1937M") == []
    assert state["SOVIET"]["current"] == "purge"  # 未完成，不动
    effects = complete_focus(state, "SOVIET", "S1938M")
    assert ("attack_strength", -1) in effect_types(effects)
    assert ("build_bonus", -1) in effect_types(effects)
    assert state["SOVIET"]["completed"] == ["purge"]
    assert state["SOVIET"]["current"] is None

    # 恢复军官团：1939 年点下，1940 年春完成，满意度 +5 并解除大清洗。
    start_ok(state, "SOVIET", "restore_officer_corps", "S1939M")
    effects = complete_focus(state, "SOVIET", "S1940M")
    assert ("satisfaction", 5) in effect_types(effects)
    assert ("flag", "purge_lifted") in effect_types(effects)
    grants = grant_flags("SOVIET", state["SOVIET"]["completed"])
    assert "purge_lifted" in grants
    assert "restore_officer_corps" in grants
    # 大清洗已解除：1939 年起不再有进攻/建造 debuff。
    assert active_effects("SOVIET", state["SOVIET"]["completed"], 1939) == []
    assert active_effects("SOVIET", state["SOVIET"]["completed"], 1940) == []

    # 五年计划：1941 年点下，1942 年春完成，每冬 +1 生产力。
    start_ok(state, "SOVIET", "five_year_plan", "S1941M")
    effects = complete_focus(state, "SOVIET", "S1942M")
    assert ("production_bonus", 1) in effect_types(effects)
    active41 = active_effects("SOVIET", state["SOVIET"]["completed"], 1941)
    assert ("production_bonus", 1) in effect_types(active41)
    assert active_effects("SOVIET", state["SOVIET"]["completed"], 1943) == []

    # 乌拉尔军工：1943 年点下，1944 年春完成，每冬 +1 建造。
    start_ok(state, "SOVIET", "ural_industry", "S1943M")
    effects = complete_focus(state, "SOVIET", "S1944M")
    assert ("build_bonus", 1) in effect_types(effects)
    active43 = active_effects("SOVIET", state["SOVIET"]["completed"], 1943)
    assert ("build_bonus", 1) in effect_types(active43)

    # 柏林战役：1944 年点下（须赶在 1945 年前），1945 年春完成。
    start_ok(state, "SOVIET", "berlin_offensive", "S1944M")
    effects = complete_focus(state, "SOVIET", "S1945M")
    assert ("build_bonus", 1) in effect_types(effects)
    active45 = active_effects("SOVIET", state["SOVIET"]["completed"], 1945)
    assert ("build_bonus", 1) in effect_types(active45)
    # 乌拉尔窗口已过，1945 年只剩柏林战役的 +1 建造。
    assert [e for e in active45 if e["type"] == "build_bonus"] == [
        e for e in effects if e["type"] == "build_bonus"]
    assert state["SOVIET"]["completed"] == [
        "purge", "restore_officer_corps", "five_year_plan",
        "ural_industry", "berlin_offensive"]
    # grant_flags 按树顺序交错：标志紧跟在其国策之后。
    assert grant_flags("SOVIET", state["SOVIET"]["completed"]) == [
        "purge", "restore_officer_corps", "purge_lifted",
        "five_year_plan", "ural_industry", "berlin_offensive"]


def test_purge_active_window_and_lift():
    # 只有大清洗完成时：1937–38 年有 debuff，1939 年起窗口过期自动解除。
    assert ("attack_strength", -1) in effect_types(
        active_effects("SOVIET", ["purge"], 1937))
    assert ("build_bonus", -1) in effect_types(
        active_effects("SOVIET", ["purge"], 1938))
    assert active_effects("SOVIET", ["purge"], 1939) == []
    # 即使在窗口内，恢复军官团的 purge_lifted 标志也会压住 debuff。
    assert active_effects("SOVIET", ["purge", "restore_officer_corps"], 1938) == []


def test_complete_focus_edge_cases():
    state = new_focus_state()
    assert complete_focus(state, "SOVIET", "S1938M") == []  # 无进行中国策
    assert complete_focus(state, "BRITAIN", "S1938M") == []  # 无此国记录
    assert complete_focus(state, "SOVIET", "not-a-phase") == []
    start_ok(state, "SOVIET", "purge", "S1937M")
    assert complete_focus(state, "SOVIET", "not-a-phase") == []
    assert state["SOVIET"]["current"] == "purge"


# ---------------------------------------------------------------- German gates

def test_german_annex_austria_prereq():
    # 1937 年还不能点（1938 年可用）。
    state = new_focus_state()
    ok, reason = start_focus(state, "GERMANY", "annex_austria", "S1937M", 1,
                             {"german_army_count": 9})
    assert not ok and "not_yet_available" in reason
    # 1938 年陆军 <5 不能点。
    ok, reason = start_focus(state, "GERMANY", "annex_austria", "S1938M", 1,
                             {"german_army_count": 4})
    assert not ok and "prerequisite_not_met" in reason
    # 前置事实没给：fail closed，拒绝。
    ok, reason = start_focus(state, "GERMANY", "annex_austria", "S1938M", 1)
    assert not ok and "prerequisite_not_met" in reason
    # 陆军 ≥5 可以。
    ok, reason = start_focus(state, "GERMANY", "annex_austria", "S1938M", 1,
                             {"german_army_count": 5})
    assert ok, reason
    # 完成时返回谈判事件效果（不直接给地）。
    effects = complete_focus(state, "GERMANY", "S1939M")
    assert len(effects) == 1
    assert effects[0]["type"] == "negotiation_event"
    assert effects[0]["target"] == "AUSTRIA"


def test_sudetenland_prereq_two_ways():
    # 方式一：已完成合并奥地利，1938 年秋可点。
    state = new_focus_state()
    start_ok(state, "GERMANY", "annex_austria", "S1938M", 1,
             {"german_army_count": 5})
    complete_focus(state, "GERMANY", "S1939M")
    # 1938 年春（季节未到秋）即使已完成合并也不行：季节门禁。
    ok, reason = start_focus(state, "GERMANY", "sudetenland", "S1938M", 1)
    assert not ok and "not_yet_available" in reason
    ok, reason = start_focus(state, "GERMANY", "sudetenland", "F1938M", 1)
    assert ok, reason

    # 方式二：没合并奥地利，1938 年秋不行，进入 1939 年就行。
    state2 = new_focus_state()
    ok, reason = start_focus(state2, "GERMANY", "sudetenland", "F1938M", 1)
    assert not ok and "prerequisite_not_met" in reason
    ok, reason = start_focus(state2, "GERMANY", "sudetenland", "S1939M", 1)
    assert ok, reason


def test_one_at_a_time_repeat_and_stock():
    state = new_focus_state()
    start_ok(state, "GERMANY", "rhineland", "S1937M")
    # 一次只能点一个：进行中再点别的拒绝。
    ok, reason = start_focus(state, "GERMANY", "total_war", "S1937M", 1)
    assert not ok and reason.startswith("already_active")
    # 重复点进行中的同一国策也拒绝。
    ok, reason = start_focus(state, "GERMANY", "rhineland", "S1937M", 1)
    assert not ok and reason.startswith("already_active")
    # 完成后重复点同一国策拒绝。
    complete_focus(state, "GERMANY", "S1938M")
    ok, reason = start_focus(state, "GERMANY", "rhineland", "S1938M", 1)
    assert not ok and "already_completed" in reason
    # 生产力不足拒绝（1 点成本）。
    assert FOCUS_COST == 1
    state2 = new_focus_state()
    ok, reason = start_focus(state2, "GERMANY", "rhineland", "S1937M", 0)
    assert not ok and "insufficient_production" in reason
    ok, reason = start_focus(state2, "GERMANY", "rhineland", "S1937M", None)
    assert not ok and "insufficient_production" in reason
    # 未知国策 / 未知国家拒绝。
    ok, reason = start_focus(state2, "GERMANY", "no_such_focus", "S1937M", 1)
    assert not ok and "unknown_focus" in reason
    ok, reason = start_focus(state2, "ROMANIA", "rhineland", "S1937M", 1)
    assert not ok and "unknown_focus" in reason


def test_available_focuses():
    # 1937 年苏联只能看到大清洗。
    listed = [f["id"] for f in available_focuses("SOVIET", {}, 1937)]
    assert listed == ["purge"]
    # 1938 年春、德军 5 支：莱茵兰与合并奥地利可见，总体战不可见（须先完成莱茵兰）。
    listed = [f["id"] for f in available_focuses(
        "GERMANY", {}, 1938, {"phase": "S1938M", "german_army_count": 5})]
    assert "rhineland" in listed and "annex_austria" in listed
    assert "total_war" not in listed and "sudetenland" not in listed
    # 德军 4 支：合并奥地利不可见。
    listed = [f["id"] for f in available_focuses(
        "GERMANY", {}, 1938, {"phase": "S1938M", "german_army_count": 4})]
    assert "annex_austria" not in listed
    # 1938 年秋、已完成合并：索取苏台德可见。
    state = {"GERMANY": {"current": None, "started_phase": None,
                         "completed": ["annex_austria"]}}
    listed = [f["id"] for f in available_focuses(
        "GERMANY", state, 1938, {"phase": "F1938M"})]
    assert "sudetenland" in listed
    # 未知国家返回空表。
    assert available_focuses("ROMANIA", {}, 1937) == []
    # 取回的是深拷贝：改动不污染国策表。
    first = available_focuses("SOVIET", {}, 1937)[0]
    first["effects"].append({"type": "flag", "value": "tampered"})
    assert get_focus("SOVIET", "purge")["effects"] != first["effects"]


# ---------------------------------------------------------------- Annexation

def test_build_annexation_event_shape():
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    assert event == {
        "type": "annexation",
        # event_id added by the second-wave wiring (diary replies
        # reference it); one event per target per game, so it is unique.
        "event_id": "annex_AUSTRIA_F1938M",
        "initiator": "GERMANY",
        "target": "AUSTRIA",
        "focus_id": "annex_austria",
        "phase": "F1938M",
        "status": "pending",
        "choice": None,
        "guarantees": [],
        "guarantee_requests": [],
        "guarantee_declined": [],
        "casus_belli": False,
        "casus_belli_bypasses_peace_ban": False,
        "may_appeal": [],
        "transferred_centers": [],
        "disbanded_units": [],
        "satisfaction_changes": {},
        "target_exited": False,
    }
    event2 = build_annexation_event("germany", "czechoslovakia", "F1938M")
    assert event2["initiator"] == "GERMANY"
    assert event2["target"] == "CZECHOSLOVAKIA"
    assert event2["focus_id"] == "sudetenland"
    with pytest.raises(ValueError):
        build_annexation_event("GERMANY", "POLAND", "F1938M")


def test_annexation_accept():
    game = fake_1938_game()
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    result = resolve_annexation(event, "accept", game)
    assert result["ok"] and result["choice"] == "accept"
    assert result["transferred_centers"] == ["VIE", "TYR"]
    assert result["disbanded_units"] == ["A VIE"]
    assert result["satisfaction_changes"] == {"GERMANY": 5}
    assert result["target_exited"] is True
    # 棋盘：中心到了德国，奥地利空了，部队解散。
    assert sorted(game.powers["GERMANY"].centers) == \
        ["BER", "KIE", "MUN", "TYR", "VIE"]
    assert game.powers["AUSTRIA"].centers == []
    assert game.powers["AUSTRIA"].units == []
    assert game.powers["AUSTRIA"].is_eliminated()
    # 划转用了引擎写法：update_hash(is_center=True) + centers 的 remove/append。
    center_calls = [c for c in game.hash_calls if c["is_center"]]
    assert {"VIE", "TYR"} <= {c["loc"] for c in center_calls}
    assert any(c["power"] == "GERMANY" and c["loc"] == "VIE"
               for c in center_calls)
    assert any(c["power"] == "AUSTRIA" and c["loc"] == "TYR"
               for c in center_calls)
    # 事件记录同步了结果与退出标记。
    assert event["status"] == "accepted"
    assert event["transferred_centers"] == ["VIE", "TYR"]
    assert event["disbanded_units"] == ["A VIE"]
    assert event["satisfaction_changes"] == {"GERMANY": 5}
    assert event["target_exited"] is True


def test_annexation_reject():
    game = fake_1938_game()
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    result = resolve_annexation(event, "reject", game)
    assert result["ok"] and result["choice"] == "reject"
    assert result["casus_belli"] is True
    # 借口不突破和平期进攻禁令。
    assert result["casus_belli_bypasses_peace_ban"] is False
    assert event["casus_belli_bypasses_peace_ban"] is False
    # 目标国满意度 +5，可向英法求援；棋盘不动。
    assert result["satisfaction_changes"] == {"AUSTRIA": 5}
    assert result["may_appeal"] == ["BRITAIN", "FRANCE"]
    assert event["status"] == "rejected"
    assert game.powers["AUSTRIA"].centers == ["VIE", "TYR"]
    assert game.powers["AUSTRIA"].units == ["A VIE"]
    assert game.hash_calls == []


def test_annexation_guarantee_flow():
    game = fake_1938_game()
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    result = resolve_annexation(event, "seek_guarantee", game)
    assert result["choice"] == "seek_guarantee"
    assert event["status"] == "awaiting_guarantees"
    assert [r["guarantor"] for r in result["guarantee_requests"]] == \
        ["BRITAIN", "FRANCE"]
    assert all(r["status"] == "pending" for r in result["guarantee_requests"])

    # 英国担保，法国袖手旁观：担保记录进 guarantees 列表。
    answer = resolve_guarantee(event, "BRITAIN", True)
    assert answer["accepted"] is True
    assert event["guarantees"] == [
        {"guarantor": "BRITAIN", "target": "AUSTRIA", "phase": "F1938M"}]
    assert event["status"] == "awaiting_guarantees"  # 还有法国未答
    answer = resolve_guarantee(event, "FRANCE", False)
    assert answer["accepted"] is False
    assert event["guarantee_declined"] == ["FRANCE"]
    assert event["status"] == "guaranteed"

    # 德国进攻被担保的奥地利：英国满意度 −5（只上报，由调用方执行）。
    attacks = [{"attacker": "GERMANY", "dest": "VIE", "owner": "AUSTRIA",
                "occupant": None}]
    breaches = check_guarantee_breach(attacks, event["guarantees"])
    assert len(breaches) == 1
    assert breaches[0]["guarantor"] == "BRITAIN"
    assert breaches[0]["target"] == "AUSTRIA"
    assert breaches[0]["satisfaction_penalty"] == -5
    assert breaches[0]["satisfaction_changes"] == {"BRITAIN": -5}
    # 同一阶段多省进攻只算一次 breach。
    attacks.append({"attacker": "GERMANY", "dest": "TYR", "owner": "AUSTRIA",
                    "occupant": "AUSTRIA"})
    assert len(check_guarantee_breach(attacks, event["guarantees"])) == 1
    # 别国进攻、或进攻非担保目标，都不算 breach。
    assert check_guarantee_breach(
        [{"attacker": "FRANCE", "dest": "VIE", "owner": "AUSTRIA",
          "occupant": None}], event["guarantees"]) == []
    assert check_guarantee_breach(
        [{"attacker": "GERMANY", "dest": "BOH", "owner": "CZECHOSLOVAKIA",
          "occupant": None}], event["guarantees"]) == []
    # 占领军被攻击也算（occupant 匹配）。
    assert len(check_guarantee_breach(
        [{"attacker": "GERMANY", "dest": "TYR", "owner": None,
          "occupant": "AUSTRIA"}], event["guarantees"])) == 1


def test_annexation_guarantee_both_decline():
    game = fake_1938_game()
    event = build_annexation_event("GERMANY", "CZECHOSLOVAKIA", "F1938M")
    resolve_annexation(event, "seek_guarantee", game)
    resolve_guarantee(event, "BRITAIN", False)
    assert event["status"] == "awaiting_guarantees"
    resolve_guarantee(event, "FRANCE", False)
    assert event["status"] == "awaiting_choice"  # 均拒绝：接线层重新问目标国
    assert event["guarantees"] == []


def test_annexation_invalid_inputs():
    game = fake_1938_game()
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    with pytest.raises(ValueError):
        resolve_annexation(event, "surrender", game)
    resolve_annexation(event, "reject", game)
    # 已解决的事件不能再解决。
    with pytest.raises(ValueError):
        resolve_annexation(event, "accept", game)
    with pytest.raises(ValueError):
        resolve_guarantee(event, "BRITAIN", True)
    # 非谈判事件记录拒绝处理。
    with pytest.raises(ValueError):
        resolve_annexation({"type": "other"}, "accept", game)


def test_transfer_centers_real_game():
    # 真引擎上的划转：丹麦的中心交给德国，hash 变化、棋盘一致。
    game = Game(map_name="europe1937")
    denmark = game.powers["DENMARK"]
    assert denmark.centers, "europe1937 map should give DENMARK a center"
    center = str(denmark.centers[0]).upper()[:3]
    before_hash = game.zobrist_hash
    moved = _transfer_centers(game, "DENMARK", "GERMANY", [center])
    assert moved == [center]
    assert center not in [str(c).upper()[:3] for c in denmark.centers]
    assert center in [str(c).upper()[:3] for c in game.powers["GERMANY"].centers]
    assert game.zobrist_hash != before_hash
    # 目标国不是对局国家时：无中心可移交，只记录、不崩。
    event = build_annexation_event("GERMANY", "AUSTRIA", "F1938M")
    result = resolve_annexation(event, "accept", game)
    assert result["transferred_centers"] == []
    assert result["target_not_a_power"] is True


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
