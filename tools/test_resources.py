"""Resource-economy tests (pytest, no LLM calls): winter settlement
arithmetic, trade declarations + route checks, checkpoint roundtrips,
USA opening stock, NYC, alliance/puppet bonuses, Pacific debuff.

Usage: cd <repo> && <venv>/bin/python -m pytest tools/test_resources.py -q
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DIP_MECHANICS_SEED", "42")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

from ai_diplomacy.cards import get_card_manager  # noqa: E402
from ai_diplomacy.mechanics import (  # noqa: E402
    MechanicsManager,
    add_unit,
    get_mechanics_manager,
)
from ai_diplomacy.resources import ResourceManager, resource_context_for_power  # noqa: E402


def fresh_game():
    g = Game(map_name="europe1937-v2")
    get_card_manager(g)
    get_mechanics_manager(g)
    return g


def hold_orders(g):
    return {name: [f"{u} H" for u in p.units] for name, p in g.powers.items()}


def run_holds(g, n=1):
    for _ in range(n):
        for name, orders in hold_orders(g).items():
            g.set_orders(name, orders)
        g.process()


def advance_to(g, target_phase, limit=40):
    for _ in range(limit):
        if g.get_current_phase() == target_phase:
            return
        run_holds(g, 1)
    raise AssertionError(f"did not reach {target_phase}, stuck at {g.get_current_phase()}")


def raw_balance(g, power):
    return len(g.powers[power].centers) - len(g.powers[power].units)


# ---------------------------------------------------------------------------
# Fresh state
# ---------------------------------------------------------------------------

def test_fresh_init_usa_stock_and_registry():
    res = ResourceManager()
    assert res.stock_of("USA") == {"production": 2, "gold": 3}
    assert res.stock_of("GERMANY") == {"production": 0, "gold": 0}
    assert res.stock_of("PORTUGAL") == {"production": 0, "gold": 0}
    assert len(res.provinces) == 14  # 13 resource provinces + NYC
    assert res.provinces["SWE"]["kind"] == "industrial"
    assert res.provinces["LVN"]["kind"] == "financial"
    assert res.provinces["NYC"] == {"kind": "financial", "owner": None, "claimer": None}
    assert res.provinces["ALB"]["owner"] is None
    state = res.to_dict()
    for key in (
        "stock", "provinces", "active_build_bonus", "active_gold_spend",
        "pending_transfers", "transfers_log", "war_pairs", "card_restores",
    ):
        assert key in state, f"missing resources key: {key}"


def test_mechanics_manager_registers_resources_eighth_key():
    mgr = MechanicsManager()
    # trigger_fired is the 9th registered key (Germany-Poland chain,
    # ai_diplomacy/mechanics.py): it must survive to_dict/from_dict or a
    # resume could fire the chain twice. Focus trees add three more
    # (focus_state / focus_grants / focus_events, mechanics.py): same
    # rule -- a resume must not lose a running focus or a grant.
    assert sorted(mgr.to_dict().keys()) == [
        "events", "exile", "focus_events", "focus_grants", "focus_state",
        "garrisons", "last_completed_phase", "mechanics_feedback",
        "peace", "puppets", "resources", "satisfaction", "trigger_fired",
        "trigger_stage", "trigger_stage1_phase",
    ]
    assert mgr.resources.stock_of("USA") == {"production": 2, "gold": 3}
    # An old save without "resources" still loads (fresh resource state).
    old = {k: v for k, v in mgr.to_dict().items() if k != "resources"}
    mgr2 = MechanicsManager(old)
    assert mgr2.resources.stock_of("USA") == {"production": 2, "gold": 3}
    assert mgr2.to_dict()["resources"]["stock"]["USA"] == {"production": 2, "gold": 3}


def test_roundtrip_no_loss():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.stock["GERMANY"] = {"production": 5, "gold": 2}
    res.pending_transfers.append(
        {"phase": "S1937M", "from": "USA", "to": "BRITAIN", "resource": "gold", "amount": 2}
    )
    res.record_attacks(
        [{"attacker": "GERMANY", "owner": "POLAND", "dest": "WAR", "occupant": None}],
        "S1937M",
    )
    res.card_restores["USA"] = {"card_id": "us_industry", "phase": "S1937M"}
    assert ResourceManager.from_dict(res.to_dict()).to_dict() == res.to_dict()
    mgr = get_mechanics_manager(g)
    assert MechanicsManager.from_dict(mgr.to_dict()).to_dict() == mgr.to_dict()


# ---------------------------------------------------------------------------
# Winter settlement arithmetic
# ---------------------------------------------------------------------------

def test_begin_winter_baseline_w1937a_usa_nyc_and_floor():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.begin_winter(g, "W1937A")
    # USA: 2 prod + 1 floor = 3 -> +1 build, 1 left; 3 gold + 1 NYC = 4.
    assert res.stock_of("USA") == {"production": 1, "gold": 4}
    assert res.build_bonus("USA") == 1
    # Germany: 0 + 1 floor = 1 -> +0 builds, 1 left.
    assert res.stock_of("GERMANY") == {"production": 1, "gold": 0}
    assert res.build_bonus("GERMANY") == 0
    assert res.provinces["NYC"]["owner"] == "USA"
    res.complete_winter()
    assert res.build_bonus("USA") == 0
    assert res.active_gold_spend == {}


def test_begin_winter_conversion_cap_two_and_remainder_kept():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.stock["GERMANY"]["production"] = 4
    res.begin_winter(g, "W1937A")
    # 4 + 1 floor = 5 -> +2 builds (cap), 1 production left.
    assert res.build_bonus("GERMANY") == 2
    assert res.stock_of("GERMANY")["production"] == 1
    g2 = fresh_game()
    res2 = get_mechanics_manager(g2).resources
    res2.stock["FRANCE"]["production"] = 3
    res2.begin_winter(g2, "W1937A")
    # 3 + 1 floor = 4 -> +2 builds, 0 left.
    assert res2.build_bonus("FRANCE") == 2
    assert res2.stock_of("FRANCE")["production"] == 0


def test_begin_winter_twice_same_phase_is_noop():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.begin_winter(g, "W1937A")
    first = res.to_dict()
    res.begin_winter(g, "W1937A")
    assert res.to_dict() == first


def test_claim_pays_claimer_occupation_beats_claim():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["SWE"]
    res = mgr.resources
    res.begin_winter(g, "W1937A")
    assert res.provinces["SWE"]["claimer"] == "GERMANY"
    assert res.provinces["SWE"]["owner"] == "GERMANY"
    # Base 1 + SWE 1 = 2 production -> +1 build, 0 left.
    assert res.build_bonus("GERMANY") == 1
    assert res.stock_of("GERMANY")["production"] == 0

    g2 = fresh_game()
    mgr2 = get_mechanics_manager(g2)
    mgr2.peace.record_fields(g2, "GERMANY", {"claims": ["SWE"]}, mgr2)
    assert add_unit(g2, "FRANCE", "A SWE")
    res2 = mgr2.resources
    res2.begin_winter(g2, "W1937A")
    assert res2.provinces["SWE"]["claimer"] == "GERMANY"  # registration kept
    assert res2.provinces["SWE"]["owner"] == "FRANCE"  # occupier takes output
    assert res2.build_bonus("GERMANY") == 0  # only the +1 floor
    assert res2.build_bonus("FRANCE") == 1  # floor + SWE


# ---------------------------------------------------------------------------
# adjust_build_balance: order + pure query
# ---------------------------------------------------------------------------

def test_adjust_build_balance_resource_bonus_and_idempotent():
    g = fresh_game()
    advance_to(g, "W1937A")
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    res.stock["GERMANY"]["production"] = 4
    res.begin_winter(g, "W1937A")
    assert res.build_bonus("GERMANY") == 2
    raw = raw_balance(g, "GERMANY")
    sat = mgr.satisfaction.build_modifier("GERMANY")
    before = res.to_dict()
    results = [mgr.adjust_build_balance(g, "GERMANY", raw) for _ in range(3)]
    assert results == [raw + 2 + sat] * 3
    assert res.to_dict() == before  # pure query: no state change


def test_adjust_build_balance_famine_wipes_resource_bonus():
    g = fresh_game()
    advance_to(g, "W1937A")
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    res.stock["GERMANY"]["production"] = 4
    res.begin_winter(g, "W1937A")
    assert res.build_bonus("GERMANY") == 2
    mgr.events.famine_targets["1937"] = "GERMANY"
    raw = raw_balance(g, "GERMANY")
    assert mgr.adjust_build_balance(g, "GERMANY", raw) == 0


def test_adjust_build_balance_minor_cap_after_resource_bonus():
    g = fresh_game()
    advance_to(g, "W1938A")  # even year: minor cap is 1
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    res.stock["PORTUGAL"]["production"] = 4
    res.begin_winter(g, "W1938A")
    assert res.build_bonus("PORTUGAL") == 2
    raw = raw_balance(g, "PORTUGAL")
    assert raw > 0
    assert mgr.adjust_build_balance(g, "PORTUGAL", raw) == 1

    g2 = fresh_game()
    advance_to(g2, "W1937A")  # odd year: minor cap is 0
    mgr2 = get_mechanics_manager(g2)
    res2 = mgr2.resources
    res2.stock["PORTUGAL"]["production"] = 4
    res2.begin_winter(g2, "W1937A")
    assert mgr2.adjust_build_balance(g2, "PORTUGAL", raw_balance(g2, "PORTUGAL")) == 0


def test_adjust_build_balance_annual_bonus_stacks_with_resources():
    g = fresh_game()
    advance_to(g, "W1939A")  # Germany's 1939 annual bonus is active
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    res.stock["GERMANY"]["production"] = 4
    res.begin_winter(g, "W1939A")
    assert res.build_bonus("GERMANY") == 2
    raw = raw_balance(g, "GERMANY")
    sat = mgr.satisfaction.build_modifier("GERMANY")
    assert mgr.adjust_build_balance(g, "GERMANY", raw) == raw + 1 + 2 + sat


# ---------------------------------------------------------------------------
# Transfers: declaration, execution order, route checks
# ---------------------------------------------------------------------------

def test_transfer_declaration_valid_and_invalid():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.record_fields(g, "USA", {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 2}})
    assert len(res.pending_transfers) == 1
    assert res.pending_transfers[0]["to"] == "BRITAIN"
    bad = [
        {"target": "XX", "resource": "gold", "amount": 1},       # no such power
        {"target": "USA", "resource": "gold", "amount": 1},      # self
        {"target": "BRITAIN", "resource": "steel", "amount": 1},  # bad resource
        {"target": "BRITAIN", "resource": "gold", "amount": 0},   # not positive
        {"target": "BRITAIN", "resource": "gold", "amount": -1},
        {"target": "BRITAIN", "resource": "gold", "amount": "two"},
        {"target": "BRITAIN", "resource": "gold", "amount": 2},   # 2 + 2 pending > 3 gold
    ]
    for value in bad:
        res.record_fields(g, "USA", {"resource_transfer": value})
    assert len(res.pending_transfers) == 1  # only the first valid one kept


def test_transfer_executes_over_sea_and_is_logged():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.record_fields(g, "USA", {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 2}})
    res.begin_winter(g, "W1937A")
    assert res.pending_transfers == []
    assert res.stock_of("BRITAIN")["gold"] == 2
    # USA: 3 - 2 transferred + 1 NYC = 2 gold.
    assert res.stock_of("USA")["gold"] == 2
    assert len(res.transfers_log) == 1
    entry = res.transfers_log[0]
    assert entry["status"] == "executed" and entry["executed_phase"] == "W1937A"


def test_transfer_reroutes_around_hostile_land():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.stock["GERMANY"]["gold"] = 2
    res.record_fields(g, "GERMANY", {"resource_transfer": {"target": "SOVIET", "resource": "gold", "amount": 2}})
    res.record_attacks(
        [{"attacker": "GERMANY", "owner": "POLAND", "dest": "WAR", "occupant": None}],
        "S1937M",
    )
    res.begin_winter(g, "W1937A")
    # Shortest route via GAL is hostile-owned, but the transfer reroutes
    # (e.g. via BAL -> LVN) and executes; only a total blockade voids it.
    assert res.stock_of("GERMANY")["gold"] == 0
    assert res.stock_of("SOVIET")["gold"] == 2
    assert len(res.transfers_log) == 1
    assert res.transfers_log[0]["status"] == "executed"


def test_transfer_void_only_when_no_passable_route():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.stock["SOVIET"]["gold"] = 2
    res.record_fields(g, "SOVIET", {"resource_transfer": {"target": "CZECHOSLOVAKIA", "resource": "gold", "amount": 2}})
    # Czechoslovakia (BOH) is landlocked; every neighbour (GAL/MUN/SIL/
    # TYR/VIE) is owned by Poland/Germany/Austria. Soviet is hostile to
    # all three, so no passable route exists and the transfer is void.
    res.record_attacks(
        [
            {"attacker": "SOVIET", "owner": "GERMANY", "dest": "MUN", "occupant": None},
            {"attacker": "SOVIET", "owner": "POLAND", "dest": "WAR", "occupant": None},
            {"attacker": "SOVIET", "owner": "AUSTRIA", "dest": "VIE", "occupant": None},
        ],
        "S1937M",
    )
    res.begin_winter(g, "W1937A")
    assert res.stock_of("SOVIET")["gold"] == 2  # not deducted
    assert res.stock_of("CZECHOSLOVAKIA")["gold"] == 0  # not received
    assert len(res.transfers_log) == 1
    assert res.transfers_log[0]["status"] == "blocked"


def test_transfer_before_conversion_same_winter():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.record_fields(g, "USA", {"resource_transfer": {"target": "GERMANY", "resource": "gold", "amount": 2}})
    res.record_fields(g, "GERMANY", {"convert_production": 2})
    res.begin_winter(g, "W1937A")
    # Transfer first (GERMANY gold 2), then conversion (gold 0, prod 2),
    # then floor +1 -> 3 production -> +1 build, 1 left.
    assert res.active_gold_spend.get("GERMANY") == 2
    assert res.build_bonus("GERMANY") == 1
    assert res.stock_of("GERMANY") == {"production": 1, "gold": 0}


def test_convert_production_once_per_winter_and_gold_shortage():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.stock["GERMANY"]["gold"] = 1
    res.record_fields(g, "GERMANY", {"convert_production": 1})
    res.record_fields(g, "GERMANY", {"convert_production": 2})  # second ignored
    assert res.pending_conversions == {"GERMANY": 1}
    res.begin_winter(g, "W1937A")
    assert res.pending_conversions == {}
    assert res.active_gold_spend == {"GERMANY": 1}
    # 1 converted + 1 floor = 2 production -> +1 build, 0 left.
    assert res.build_bonus("GERMANY") == 1
    assert res.stock_of("GERMANY") == {"production": 0, "gold": 0}

    g2 = fresh_game()
    res2 = get_mechanics_manager(g2).resources
    res2.record_fields(g2, "GERMANY", {"convert_production": 5})  # more gold than held
    assert res2.pending_conversions == {}


# ---------------------------------------------------------------------------
# War pairs
# ---------------------------------------------------------------------------

def test_war_pairs_kept_only_this_year():
    res = ResourceManager()
    res.record_attacks(
        [{"attacker": "GERMANY", "owner": "POLAND", "dest": "WAR", "occupant": None}],
        "S1937M",
    )
    assert res.war_pairs == {"1937": [["GERMANY", "POLAND"]]}
    res.record_attacks(
        [{"attacker": "FRANCE", "owner": "GERMANY", "dest": "RUH", "occupant": None}],
        "S1938M",
    )
    assert res.war_pairs == {"1938": [["FRANCE", "GERMANY"]]}
    # Occupant-only attacks (no centre owner) count too.
    res.record_attacks(
        [{"attacker": "ITALY", "owner": None, "dest": "TYR", "occupant": "AUSTRIA"}],
        "F1938M",
    )
    assert ["AUSTRIA", "ITALY"] in res.war_pairs["1938"]


# ---------------------------------------------------------------------------
# Alliance / puppet / Pacific bonuses
# ---------------------------------------------------------------------------

def test_italy_germany_treaty_bonus_each():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "ITALY", {"treaty_offer": {"target": "GERMANY", "type": "public"}}, mgr)
    mgr.peace.record_fields(g, "GERMANY", {"treaty_accept": {"target": "ITALY", "type": "public"}}, mgr)
    mgr.peace.resolve_pending(g, "S1937M")
    assert mgr.peace.treaties.treaty_between("ITALY", "GERMANY") is not None
    res = mgr.resources
    res.begin_winter(g, "W1937A")
    # Base 1 + treaty 1 = 2 production -> +1 build, 0 left (both sides).
    assert res.build_bonus("ITALY") == 1
    assert res.stock_of("ITALY")["production"] == 0
    assert res.build_bonus("GERMANY") == 1
    assert res.stock_of("GERMANY")["production"] == 0


def test_romania_puppet_bonus_to_germany():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    mgr.puppets.record_fields(g, "ROMANIA", {"puppet_request": {"overlord": "GERMANY"}})
    mgr.puppets.record_fields(g, "GERMANY", {"puppet_decisions": {"ROMANIA": True}})
    mgr.puppets.resolve_pending(g, "S1937M")
    assert mgr.puppets.overlord_of("ROMANIA") == "GERMANY"
    res = mgr.resources
    res.begin_winter(g, "W1937A")
    # Base 1 + puppet 1 = 2 production -> +1 build, 0 left.
    assert res.build_bonus("GERMANY") == 1
    assert res.stock_of("GERMANY")["production"] == 0


def test_pacific_war_scheduled_once_and_debuff_w1942a_only():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert mgr.events.check_scheduled_events(g, "W1941A")
    assert mgr.events.check_scheduled_events(g, "W1941A") == []  # fires once
    assert mgr.events.pacific_debuff_pending is True

    g2 = fresh_game()
    mgr2 = get_mechanics_manager(g2)
    mgr2.events.pacific_debuff_pending = True
    res2 = mgr2.resources
    res2.stock["USA"] = {"production": 0, "gold": 0}
    res2.begin_winter(g2, "W1941A")
    assert mgr2.events.pacific_debuff_pending is True  # not consumed early
    assert res2.stock_of("USA")["production"] == 1  # floor only
    res2.begin_winter(g2, "W1942A")
    assert mgr2.events.pacific_debuff_pending is False  # consumed once
    # W1941A floor 1 + W1942A floor 1 - debuff 1 = 1 production.
    assert res2.stock_of("USA")["production"] == 1
    assert res2.build_bonus("USA") == 0

    g3 = fresh_game()
    mgr3 = get_mechanics_manager(g3)
    res3 = mgr3.resources
    res3.stock["USA"] = {"production": 0, "gold": 0}
    res3.begin_winter(g3, "W1941A")
    res3.begin_winter(g3, "W1942A")  # no flag: two floors survive
    # Two floors = 2 production-equivalents: 1 build fixed, 0 stock left.
    assert res3.stock_of("USA")["production"] + 2 * res3.build_bonus("USA") == 2
    assert res3.build_bonus("USA") == 1
    # The flag is worth exactly 1 production over the same two winters.
    assert res2.stock_of("USA")["production"] + 2 * res2.build_bonus("USA") == 1


# ---------------------------------------------------------------------------
# Card restore (3 gold, once per power per game)
# ---------------------------------------------------------------------------

def _play_industry_to_completion(g):
    cm = get_card_manager(g)
    ok, err = cm.validate_play(
        "USA", {"card": "us_industry", "reason": "测试恢复"}, "S1937M", game=g
    )
    assert ok, err
    cm.begin_phase("F1937M")  # takes effect
    cm.begin_phase("S1938M")  # runs out -> completed
    assert "us_industry" in cm.completed
    return cm


def test_restore_card_costs_three_gold_once_per_game():
    g = fresh_game()
    cm = _play_industry_to_completion(g)
    res = get_mechanics_manager(g).resources
    res.stock["USA"]["gold"] = 5
    res.record_fields(g, "USA", {"restore_card": "us_industry"})
    assert "us_industry" in cm.remaining["USA"]
    assert "us_industry" not in cm.completed
    assert res.stock_of("USA")["gold"] == 2
    assert res.card_restores["USA"]["card_id"] == "us_industry"
    # Second restore (any card) is refused: once per power per game.
    res.stock["USA"]["gold"] = 5
    res.record_fields(g, "USA", {"restore_card": "us_manhattan"})
    assert res.stock_of("USA")["gold"] == 5
    assert "us_manhattan" in cm.remaining["USA"]  # was never used anyway


def test_restore_card_rejected_without_gold_or_if_unused():
    g = fresh_game()
    cm = _play_industry_to_completion(g)
    res = get_mechanics_manager(g).resources
    res.stock["USA"]["gold"] = 2  # short of the 3-gold price
    res.record_fields(g, "USA", {"restore_card": "us_industry"})
    assert "us_industry" not in cm.remaining["USA"]
    assert res.card_restores == {}
    res.stock["USA"]["gold"] = 5
    res.record_fields(g, "USA", {"restore_card": "us_manhattan"})  # never used
    assert res.card_restores == {}
    assert res.stock_of("USA")["gold"] == 5


# ---------------------------------------------------------------------------
# Prompts + narrative (tiers only, exact numbers stay private)
# ---------------------------------------------------------------------------

def test_resource_context_and_mechanics_context():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    res.stock["GERMANY"] = {"production": 3, "gold": 1}
    res.record_fields(g, "USA", {"resource_transfer": {"target": "GERMANY", "resource": "gold", "amount": 1}})
    ctx = resource_context_for_power(res, "GERMANY", "S1937M")
    assert "生产力 3" in ctx and "黄金 1" in ctx
    assert "预计可换算建造名额：+1" in ctx  # 3 production // 2
    assert "USA 将转 1 点gold给你" in ctx
    from ai_diplomacy.mechanics import mechanics_context_for_power

    own = mechanics_context_for_power(g, None, "GERMANY", {}, "S1937M")
    assert "生产力 3" in own and "黄金 1" in own
    other = mechanics_context_for_power(g, None, "FRANCE", {}, "S1937M")
    assert "生产力 3" not in other  # Germany's exact stock is not leaked


def test_narrative_tiers_and_transfer_lines():
    g = fresh_game()
    res = get_mechanics_manager(g).resources
    res.record_fields(g, "USA", {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 2}})
    res.begin_winter(g, "W1937A")
    tiers = res.narrative_tier_text(g)
    # USA: 1 prod + 2 gold = 3 -> 中; force a 高 tier directly.
    assert "USA 中" in tiers
    assert "GERMANY 中" in tiers  # 1 prod
    res.stock["USA"] = {"production": 2, "gold": 3}
    assert "USA 高" in res.narrative_tier_text(g)  # total 5
    assert "SPLIT_A" not in tiers  # dormant reserves are not listed
    lines = res.narrative_transfers_text("W1937A")
    assert "USA 转 2 点gold给 BRITAIN（已执行）" in lines
    assert res.narrative_transfers_text("W1938A") == ""
