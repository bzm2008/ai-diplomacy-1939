"""Model-free tests for the Europe 1939 card rules."""

import asyncio
import json
import logging

from diplomacy import Game
from ai_diplomacy.cards import (
    CARD_DEFINITIONS,
    CARD_EFFECTS,
    CardManager,
    air_raid_penalty,
    card_context_for_power,
    prepare_special_orders,
    register_air_raid,
    upgrade_model_spec,
)
from ai_diplomacy.clients import BaseModelClient


def test_card_catalog_has_four_cards_per_power():
    assert len(CARD_DEFINITIONS) == 32
    assert all(sum(card.power == power for card in CARD_DEFINITIONS.values()) == 4
               for power in CardManager.POWERS)


def test_card_is_one_time_and_round_trips_in_save_state():
    manager = CardManager()
    assert manager.validate_play("BRITAIN", {"card": "uk_guard", "reason": "守住"}, "S1939M")[0]
    restored = CardManager.from_dict(json.loads(json.dumps(manager.to_dict())))
    assert restored.validate_play("BRITAIN", {"card": "uk_guard", "reason": "重复"}, "F1939M")[0] is False


def test_card_rejects_unknown_missing_reason_and_non_movement_phase():
    manager = CardManager()
    assert manager.validate_play("BRITAIN", {"card": "unknown", "reason": "x"}, "S1939M")[0] is False
    assert manager.validate_play("BRITAIN", {"card": "uk_guard"}, "S1939M")[0] is False
    assert manager.validate_play("BRITAIN", {"card": "uk_guard", "reason": "x"}, "S1939A")[0] is False


def test_delayed_protection_is_public_and_expires():
    manager = CardManager()
    manager.validate_play("BRITAIN", {"card": "uk_guard", "reason": "守住"}, "S1939M")
    assert manager.active_effects() == []
    manager.begin_phase("F1939M")
    assert "uk_guard" in manager.active_effects()
    assert "uk_guard" in card_context_for_power(manager, "FRANCE", "F1939M")
    manager.begin_phase("S1940M")
    manager.begin_phase("F1940M")
    assert "uk_guard" not in manager.active_effects()
    assert manager.status("uk_guard") == "已用完"


def test_build_modifiers_are_bounded_and_model_cards_cost_one_build():
    manager = CardManager()
    assert manager.validate_play("FRANCE", {"card": "fr_cluster", "reason": "多方案"}, "S1939M")[0]
    assert manager.build_modifiers["FRANCE"] == -1
    manager.build_modifiers["BRITAIN"] = -1
    assert manager.adjusted_build_limit("BRITAIN", 0) == 0
    manager.build_modifiers["USA"] = 2
    assert manager.adjusted_build_limit("USA", 1) == 3


def test_model_cards_run_three_candidates_and_log_choice(caplog):
    client = object.__new__(BaseModelClient)
    client.model_name = "test-model"
    responses = iter([
        '{"orders":["A PAR - BUR"]}',
        '{"orders":["A PAR - GAS"]}',
        '{"choice":2,"reason":"更安全"}',
    ])

    async def fake_generate_response(*args, **kwargs):
        return next(responses)

    client.generate_response = fake_generate_response

    async def choose():
        return await client._run_cluster_selection(
            "prompt", '{"orders":["A PAR H"]}', ["A PAR H"],
            {"PAR": ["A PAR H", "A PAR - BUR", "A PAR - GAS"]}, "FRANCE",
        )

    with caplog.at_level(logging.INFO):
        result = asyncio.run(choose())
    assert result == ["A PAR - BUR"]
    assert "集群" in caplog.text


def test_order_json_keeps_card_side_channel_separate():
    client = object.__new__(BaseModelClient)
    client.model_name = "test-model"
    response = 'PARSABLE OUTPUT: {"orders":["A LON H"],"play_card":{"card":"uk_guard","reason":"守住"}}'
    assert client._extract_moves(response, "BRITAIN") == ["A LON H"]
    assert client._extract_card_play(response, "BRITAIN")["card"] == "uk_guard"
    malformed = 'PARSABLE OUTPUT: {"orders":["A LON H"],"play_card":"bad"}'
    assert client._extract_moves(malformed, "BRITAIN") == ["A LON H"]
    assert client._extract_card_play(malformed, "BRITAIN") is None


def test_protection_bonus_applies_to_named_home_unit():
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    manager.active["uk_guard"] = {"card_id": "uk_guard", "power": "BRITAIN", "remaining": 1}
    assert manager.protection_bonus(game, "F LON") == 10
    assert manager.protection_bonus(game, "A BER") == 0


def test_order227_holds_enemy_unit_in_adjacent_province():
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    manager.active["su_order227"] = {
        "card_id": "su_order227", "power": "SOVIET", "target": "WAR", "remaining": 1,
    }
    game.powers["SOVIET"].units = ["A MOS"]
    game.powers["GERMANY"].units = ["A WAR"]
    orders = prepare_special_orders(game, {"GERMANY": ["A WAR - SIL"]})
    assert orders["GERMANY"] == ["A WAR H"]


def test_card_context_describes_each_remaining_card_effect():
    """Models held every card because prompts only showed bare ids.

    The per-phase card context must name each remaining card and state what
    it does, so a model can tell a cluster (no model swap) from an upgrade.
    """
    assert set(CARD_EFFECTS) == set(CARD_DEFINITIONS)
    assert all(text.strip() for text in CARD_EFFECTS.values())
    manager = CardManager()
    for power in CardManager.POWERS:
        text = card_context_for_power(manager, power, "S1939M")
        for card_id in manager.remaining[power]:
            assert card_id in text
            assert CARD_DEFINITIONS[card_id].name in text
            assert CARD_EFFECTS[card_id] in text
    britain = card_context_for_power(manager, "BRITAIN", "S1939M")
    assert "不换模型" in britain
    assert "作废" in britain
    usa = card_context_for_power(manager, "USA", "S1939M")
    assert "GPT-6 Astra" in usa
    assert "20个中心" in usa
    # Played cards leave the hand listing; declarations stay public.
    assert manager.validate_play("FRANCE", {"card": "fr_maginot", "reason": "守住", "target": "BRE PAR"}, "S1939M")[0]
    france = card_context_for_power(manager, "FRANCE", "F1939M")
    assert "fr_maginot（马奇诺防线）" not in france
    assert "fr_maginot" in france  # still visible as a public declaration


def test_airstrike_cards_one_per_power():
    """v1 空袭卡：8 大国各一张，kind 为 airstrike，须指定目标省。"""
    raids = {cid: card for cid, card in CARD_DEFINITIONS.items() if card.kind == "airstrike"}
    assert len(raids) == 8
    assert {card.power for card in raids.values()} == set(CardManager.POWERS)
    for card_id, card in raids.items():
        assert card_id.endswith("_airstrike")
        assert card.requires_target is True
        assert "该省单位强度 −1" in CARD_EFFECTS[card_id]
        assert "防御 −1" not in CARD_EFFECTS[card_id]


def test_es_upgrade_restored_and_isomorphic_to_it_upgrade(monkeypatch):
    """西班牙升格牌恢复：es_cluster 已移除，es_upgrade 与 it_upgrade 同构。"""
    assert "es_upgrade" in CARD_DEFINITIONS
    assert "es_cluster" not in CARD_DEFINITIONS
    assert "es_cluster" not in CARD_EFFECTS
    assert CARD_DEFINITIONS["es_upgrade"].kind == "upgrade"
    assert CARD_DEFINITIONS["es_upgrade"].name == "升格"
    assert "Gemini 4 Carbon" in CARD_EFFECTS["es_upgrade"]
    assert "建造-1" in CARD_EFFECTS["es_upgrade"]
    monkeypatch.delenv("DIP_CARD_UPGRADE_MODELS", raising=False)
    assert upgrade_model_spec("es_upgrade") == "gemini-4-carbon"
    for card_id, power in (("es_upgrade", "SPAIN"), ("it_upgrade", "ITALY")):
        manager = CardManager()
        assert manager.validate_play(power, {"card": card_id, "reason": "换更强模型"}, "S1939M")[0]
        assert manager.active[card_id]["remaining"] == 4
        assert manager.build_modifiers[power] == -1


def _battle_strengths(raid_target=None):
    """FRA A PAR 守、GER A BUR 攻 PAR，返回 {unit: strength}（combat['PAR']）。"""
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    if raid_target is not None:
        manager.active["de_airstrike"] = {
            "card_id": "de_airstrike", "power": "GERMANY",
            "target": raid_target, "remaining": 1,
        }
    game.powers["FRANCE"].units = ["A PAR"]
    game.powers["GERMANY"].units = ["A BUR"]
    game.clear_cache()
    game.set_orders("FRANCE", ["A PAR H"])
    game.set_orders("GERMANY", ["A BUR - PAR"])
    game.process()
    return {unit: strength for strength, entries in game.combat["PAR"].items()
            for unit, _ in entries}, manager, game


def test_airstrike_penalty_hits_attacker_and_defender():
    """_strengths 不分攻守：空袭目标省的单位强度 −1，攻守都减。"""
    strengths, _, _ = _battle_strengths()
    assert strengths == {"A PAR": 1, "A BUR": 1}
    strengths, _, _ = _battle_strengths("BUR")
    assert strengths == {"A PAR": 1, "A BUR": 0}
    strengths, _, _ = _battle_strengths("PAR")
    assert strengths == {"A PAR": 0, "A BUR": 1}


def test_airstrike_validation():
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    ok, _ = manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸巴黎", "target": "PAR"}, "S1939M", game=game)
    assert ok
    # 整局限一次：同一 manager 再出同一张牌被拒绝。
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "再炸", "target": "PAR"}, "F1939M", game=game)[0] is False
    manager = CardManager()
    game.card_manager = manager
    # 无效省、多个省、缺理由、非移动阶段、错国、重复出牌，一律拒绝。
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸", "target": "XXX"}, "S1939M", game=game)[0] is False
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸", "target": "PAR BUR"}, "S1939M", game=game)[0] is False
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "target": "PAR"}, "S1939M", game=game)[0] is False
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸", "target": "PAR"}, "S1939A", game=game)[0] is False
    assert manager.validate_play(
        "FRANCE", {"card": "de_airstrike", "reason": "炸", "target": "PAR"}, "S1939M", game=game)[0] is False
    # 无 game 时只校验格式：单个 token 通过，多个 token 拒绝。
    plain = CardManager()
    assert plain.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸", "target": "PAR"}, "S1939M")[0]
    plain = CardManager()
    assert plain.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸", "target": "PAR BUR"}, "S1939M")[0] is False


def test_airstrike_card_lifecycle_last_one_phase():
    """空袭卡：宣告的下一移动阶段生效，只持续一季，随后过期移除。"""
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    assert manager.validate_play(
        "GERMANY", {"card": "de_airstrike", "reason": "炸巴黎", "target": "PAR"}, "S1939M", game=game)[0]
    assert "de_airstrike" not in manager.active_effects()
    game.powers["FRANCE"].units = ["A PAR"]
    game.powers["GERMANY"].units = ["A BUR"]
    game.clear_cache()
    game.set_orders("FRANCE", ["A PAR H"])
    game.set_orders("GERMANY", ["A BUR - PAR"])
    game.process()  # S1939M：卡未生效，双方强度都是 1。
    assert {unit: s for s, es in game.combat["PAR"].items() for unit, _ in es} == {"A PAR": 1, "A BUR": 1}
    manager.begin_phase("F1939M")
    assert manager.active["de_airstrike"]["remaining"] == 1
    assert air_raid_penalty(game, "A PAR") == -1
    assert air_raid_penalty(game, "A BUR") == 0
    game.set_orders("FRANCE", ["A PAR H"])
    game.set_orders("GERMANY", ["A BUR - PAR"])
    game.process()  # F1939M：空袭生效，守军强度 0。
    assert {unit: s for s, es in game.combat["PAR"].items() for unit, _ in es} == {"A PAR": 0, "A BUR": 1}
    manager.begin_phase("S1940M")
    assert "de_airstrike" not in manager.active_effects()
    assert manager.status("de_airstrike") == "已用完"
    assert air_raid_penalty(game, "A PAR") == 0


def test_register_air_raid_round_trips_and_expires():
    """事件通道：register_air_raid 写入 air_raids，随存档往返，过期移除。"""
    game = Game(map_name="europe1939")
    manager = CardManager()
    game.card_manager = manager
    manager.register_air_raid("PAR", 2)
    assert manager.air_raid_penalty(game, "A PAR") == -1
    assert manager.air_raid_penalty(game, "A BUR") == 0
    restored = CardManager.from_dict(json.loads(json.dumps(manager.to_dict())))
    assert restored.air_raids == {"PAR": 2}
    game.card_manager = restored
    assert restored.air_raid_penalty(game, "A PAR") == -1
    restored.begin_phase("F1939M")
    assert restored.air_raids == {"PAR": 1}
    assert restored.air_raid_penalty(game, "A PAR") == -1
    restored.begin_phase("S1940M")
    assert restored.air_raids == {}
    assert restored.air_raid_penalty(game, "A PAR") == 0
    # 空战事件同事的调用形态：往状态 dict 里写。
    state: dict = {}
    register_air_raid(state, "BUR", 1)
    assert state == {"air_raids": {"BUR": 1}}


def test_manhattan_threshold_is_20():
    """曼哈顿门槛 26 -> 20：19 个中心不够，20 个够；年份下限 1942 不动。"""
    game = Game(map_name="europe1939")
    provinces = [str(loc) for loc in game.map.locs]
    game.powers["GERMANY"].centers = provinces[:19]
    assert CardManager().validate_play(
        "USA", {"card": "us_manhattan", "reason": "敲打领跑者"}, "S1942M", game=game)[0] is False
    game.powers["GERMANY"].centers = provinces[:20]
    assert CardManager().validate_play(
        "USA", {"card": "us_manhattan", "reason": "敲打领跑者"}, "S1941M", game=game)[0] is False
    assert CardManager().validate_play(
        "USA", {"card": "us_manhattan", "reason": "敲打领跑者"}, "S1942M", game=game)[0]
