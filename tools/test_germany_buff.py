"""Germany strengthening tests (pytest, no LLM calls): the Poland trigger
chain, the 1939+ inaction penalty, and the opening Romania puppet.

Usage: cd <repo> && <venv>/bin/python -m pytest tools/test_germany_buff.py -q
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
    check_germany_inaction_penalty,
    check_poland_trigger,
    detect_attacks,
    get_mechanics_manager,
    unit_loc,
)
from ai_diplomacy.puppets import seed_opening_puppet  # noqa: E402


def fresh_game():
    g = Game(map_name="europe1937-v2")
    get_card_manager(g)
    get_mechanics_manager(g)
    return g


def snapshot_maps(g):
    centers, units = {}, {}
    for name, power in g.powers.items():
        for c in power.centers:
            centers[str(c).upper()[:3]] = name
        for u in power.units:
            units[unit_loc(u)] = name
    return centers, units


def attacks_from(g, orders_by_power):
    centers_before, units_before = snapshot_maps(g)
    return detect_attacks(orders_by_power, centers_before, units_before)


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


def centers_of(g, power):
    return {str(c).upper()[:3] for c in g.powers[power].centers}


# ---------------------------------------------------------------------------
# Trigger chain (two stages, 2026-11-26 redesign)
# ---------------------------------------------------------------------------
# Stage 1: first German attack on Poland -> SIL to POLAND + global Soviet
# warning, BER untouched, chain armed (trigger_stage 1).
# Stage 2: a second attack in a LATER phase + Soviet pays 1 gold -> BER to
# SOVIET, VIE contested by garrison. Gold short -> no fire, stays armed.
# Same-phase double attack counts as stage 1 only.

def stage1(g, mgr, phase="S1939M", order="A BER - PRU"):
    """Fire stage 1 and assert its shape; returns the report."""
    report = check_poland_trigger(g, mgr, attacks_from(g, {"GERMANY": [order]}), phase)
    assert report is not None and report["fired"] is True
    assert report["stage"] == 1
    assert mgr.trigger_stage == 1
    assert mgr.trigger_stage1_phase == phase
    assert mgr.trigger_fired is False
    assert "SIL" in centers_of(g, "POLAND")
    assert "BER" in centers_of(g, "GERMANY")
    return report


def stage2(g, mgr, phase="F1939M", order="A BER - WAR", gold=1):
    """Fire stage 2 (Soviet gold set first) and assert its shape."""
    mgr.resources.stock["SOVIET"] = {"production": 0, "gold": gold}
    report = check_poland_trigger(g, mgr, attacks_from(g, {"GERMANY": [order]}), phase)
    assert report is not None and report["fired"] is True
    assert report["stage"] == 2
    assert report["gold_paid"] == 1
    assert mgr.trigger_stage == 2
    assert mgr.trigger_fired is True
    assert "BER" in centers_of(g, "SOVIET")
    assert "BER" not in centers_of(g, "GERMANY")
    return report


def test_trigger_stage1_moves_only_sil():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    attacks = attacks_from(g, {"GERMANY": ["A BER - PRU"]})
    assert len(attacks) == 1 and attacks[0]["attacker"] == "GERMANY"
    assert attacks[0]["dest"] == "PRU" and attacks[0]["owner"] == "POLAND"
    hash_before = g.get_hash()
    report = stage1(g, mgr)
    assert report["moved"] == ["SIL"]
    assert "SIL" not in centers_of(g, "GERMANY")
    # VIE: no Polish/Soviet unit there, and stage 1 never contests it.
    assert "VIE" in centers_of(g, "AUSTRIA")
    assert g.get_hash() != hash_before
    # Hash consistency: the engine's own set_centers path to the same board
    # must yield the identical zobrist hash.
    ref = fresh_game()
    ref.set_centers("POLAND", ["SIL"])
    assert g.get_hash() == ref.get_hash()
    assert centers_of(g, "POLAND") == centers_of(ref, "POLAND")
    assert centers_of(g, "SOVIET") == centers_of(ref, "SOVIET")
    # Announced, so the phase summary shows why the centre moved.
    # (Stage 1 warns about Berlin in Chinese; the code BER appears at stage 2.)
    texts = mgr.satisfaction.announcements.get("S1939M", [])
    assert any("SIL" in t and "柏林" in t for t in texts)


def test_trigger_stage1_fires_on_attack_on_polish_owned_non_home_center():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    # Poland holds RUH (not a Polish home centre): the owner==POLAND
    # branch must still fire stage 1.
    g.set_centers("POLAND", ["RUH"])
    attacks = attacks_from(g, {"GERMANY": ["A MUN - RUH"]})
    assert len(attacks) == 1 and attacks[0]["owner"] == "POLAND"
    stage1(g, mgr, phase="F1939M", order="A MUN - RUH")


def test_trigger_stage2_needs_later_phase():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    stage1(g, mgr)
    # A second attack in the SAME phase counts as stage 1 only.
    mgr.resources.stock["SOVIET"] = {"production": 0, "gold": 5}
    second = check_poland_trigger(
        g, mgr, attacks_from(g, {"GERMANY": ["A BER - WAR"]}), "S1939M"
    )
    assert second is None
    assert mgr.trigger_stage == 1
    assert mgr.trigger_fired is False
    assert "BER" in centers_of(g, "GERMANY")


def test_trigger_stage2_blocked_without_soviet_gold_then_fires_when_paid():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    stage1(g, mgr)
    # Soviet gold is 0 at game start: stage 2 must not fire, chain stays armed.
    blocked = check_poland_trigger(
        g, mgr, attacks_from(g, {"GERMANY": ["A BER - WAR"]}), "F1939M"
    )
    assert blocked is None
    assert mgr.trigger_stage == 1
    assert mgr.trigger_fired is False
    assert "BER" in centers_of(g, "GERMANY")
    # Next attack, now that the Soviet can pay, fires stage 2.
    report = stage2(g, mgr, phase="S1940M")
    assert report["moved"] == ["BER"]
    assert mgr.resources.stock_of("SOVIET")["gold"] == 0


def test_trigger_stage2_deducts_one_soviet_gold():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    stage1(g, mgr)
    stage2(g, mgr, gold=2)
    assert mgr.resources.stock_of("SOVIET")["gold"] == 1


def test_trigger_ignores_attack_on_france():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    attacks = attacks_from(g, {"GERMANY": ["A MUN - BUR"]})
    assert len(attacks) == 1 and attacks[0]["owner"] == "FRANCE"
    assert check_poland_trigger(g, mgr, attacks, "S1939M") is None
    assert mgr.trigger_fired is False
    assert "SIL" in centers_of(g, "GERMANY")
    assert "BER" in centers_of(g, "GERMANY")


def test_trigger_ignores_attack_on_austria():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    attacks = attacks_from(g, {"GERMANY": ["A MUN - VIE"]})
    assert len(attacks) == 1 and attacks[0]["owner"] == "AUSTRIA"
    assert check_poland_trigger(g, mgr, attacks, "S1939M") is None
    assert mgr.trigger_fired is False
    assert "VIE" in centers_of(g, "AUSTRIA")


def test_trigger_ignores_move_into_unowned_province():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    # SWE is a province with no owner and no occupant: detect_attacks does
    # not even record the move as an attack.
    attacks = attacks_from(g, {"GERMANY": ["A BER - SWE"]})
    assert attacks == []
    assert check_poland_trigger(g, mgr, attacks, "S1939M") is None
    assert mgr.trigger_fired is False


def test_trigger_fires_only_once():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    stage1(g, mgr)
    stage2(g, mgr)
    hash_after = g.get_hash()
    third = check_poland_trigger(
        g, mgr, attacks_from(g, {"GERMANY": ["A BER - WAR"]}), "S1940M"
    )
    assert third is None
    assert g.get_hash() == hash_after
    assert "SIL" in centers_of(g, "POLAND")
    assert "BER" in centers_of(g, "SOVIET")


def test_trigger_roundtrip_preserves_stage():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    stage1(g, mgr)
    restored = MechanicsManager.from_dict(mgr.to_dict())
    assert restored.trigger_stage == 1
    assert restored.trigger_stage1_phase == "S1939M"
    assert restored.trigger_fired is False
    # Stage 2 still works on the restored manager.
    stage2(g, restored)
    restored2 = MechanicsManager.from_dict(restored.to_dict())
    assert restored2.trigger_stage == 2
    assert restored2.trigger_fired is True
    assert check_poland_trigger(
        g, restored2, attacks_from(g, {"GERMANY": ["A BER - WAR"]}), "S1940M"
    ) is None
    fresh = MechanicsManager.from_dict(MechanicsManager().to_dict())
    assert fresh.trigger_stage == 0
    assert fresh.trigger_fired is False


def test_trigger_old_save_with_trigger_fired_loads_as_stage2():
    # Old (one-stage) saves persist trigger_fired=True only; they must
    # load as fully fired, never re-arm as stage 1.
    data = MechanicsManager().to_dict()
    data["trigger_fired"] = True
    data.pop("trigger_stage", None)
    data.pop("trigger_stage1_phase", None)
    loaded = MechanicsManager.from_dict(data)
    assert loaded.trigger_stage == 2
    assert loaded.trigger_fired is True
    g = fresh_game()
    assert check_poland_trigger(
        g, loaded, attacks_from(g, {"GERMANY": ["A BER - PRU"]}), "S1939M"
    ) is None


def test_trigger_vie_goes_to_poland_when_polish_unit_present():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert add_unit(g, "POLAND", "A VIE") is True
    stage1(g, mgr)
    report = stage2(g, mgr)
    assert report["vie_holder"] == "POLAND"
    assert "VIE" in centers_of(g, "POLAND")
    assert "VIE" not in centers_of(g, "AUSTRIA")


def test_trigger_vie_goes_to_soviet_when_soviet_unit_present():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert add_unit(g, "SOVIET", "A VIE") is True
    stage1(g, mgr)
    report = stage2(g, mgr)
    assert report["vie_holder"] == "SOVIET"
    assert "VIE" in centers_of(g, "SOVIET")


def test_trigger_vie_stays_when_no_polish_or_soviet_unit():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert add_unit(g, "GERMANY", "A VIE") is True
    stage1(g, mgr)
    report = stage2(g, mgr)
    assert report["vie_holder"] == "GERMANY"
    assert "VIE" in centers_of(g, "AUSTRIA")


# ---------------------------------------------------------------------------
# Inaction penalty
# ---------------------------------------------------------------------------

def test_penalty_1939_no_attack_minus_two_and_announced():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert mgr.satisfaction.score_of("GERMANY") == 60
    new = check_germany_inaction_penalty(mgr, [], "S1939M")
    assert new == 58
    assert mgr.satisfaction.score_of("GERMANY") == 58
    texts = mgr.satisfaction.announcements.get("S1939M", [])
    assert any("德国" in t and "-2" in t for t in texts)
    # Fall counts as a separate movement phase: another -2.
    new = check_germany_inaction_penalty(mgr, [], "F1939M")
    assert new == 56


def test_penalty_not_applied_when_germany_attacks():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    attacks = attacks_from(g, {"GERMANY": ["A BER - PRU"]})
    assert check_germany_inaction_penalty(mgr, attacks, "S1939M") is None
    assert mgr.satisfaction.score_of("GERMANY") == 60
    assert mgr.satisfaction.announcements.get("S1939M", []) == []


def test_penalty_not_applied_before_1939():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    assert check_germany_inaction_penalty(mgr, [], "S1938M") is None
    assert check_germany_inaction_penalty(mgr, [], "F1938M") is None
    assert mgr.satisfaction.score_of("GERMANY") == 60


def test_adjust_has_no_per_phase_cap():
    """Report §8 item 13, pinned: satisfaction.adjust() clamps only to
    [0, 100] -- it does NOT share score_phase's +/-15 per-phase clamp.
    A -2 penalty and a -15 judge delta in the same phase can therefore
    total -17; the -2 itself is inside +/-15, the stacking is not capped.
    """
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    mgr.satisfaction.scores["GERMANY"] = 60
    assert mgr.satisfaction.adjust("GERMANY", -2, "mechanical penalty") == 58
    assert mgr.satisfaction.adjust("GERMANY", -15, "judge delta") == 43
    # Floor clamp at 0 still applies.
    mgr.satisfaction.scores["GERMANY"] = 1
    assert mgr.satisfaction.adjust("GERMANY", -2, "floor check") == 0


# ---------------------------------------------------------------------------
# Opening puppet: Romania starts as Germany's puppet
# ---------------------------------------------------------------------------

def test_opening_puppet_registered_and_board_untouched():
    g = fresh_game()
    assert seed_opening_puppet(g) is True
    mgr = get_mechanics_manager(g)
    assert mgr.puppets.overlord_of("ROMANIA") == "GERMANY"
    assert mgr.puppets.puppets_of("GERMANY") == ["ROMANIA"]
    assert centers_of(g, "ROMANIA") == {"RUM"}
    assert g.powers["ROMANIA"].units == []
    texts = mgr.puppets.announcements.get("S1937M", [])
    assert any("ROMANIA" in t and "GERMANY" in t for t in texts)


def test_opening_puppet_idempotent_and_roundtrips():
    g = fresh_game()
    assert seed_opening_puppet(g) is True
    assert seed_opening_puppet(g) is True
    mgr = get_mechanics_manager(g)
    assert mgr.puppets.puppets_of("GERMANY") == ["ROMANIA"]
    restored = MechanicsManager.from_dict(mgr.to_dict())
    assert restored.puppets.overlord_of("ROMANIA") == "GERMANY"


def test_opening_puppet_winter_production_bonus():
    g = fresh_game()
    assert seed_opening_puppet(g) is True
    mgr = get_mechanics_manager(g)
    advance_to(g, "W1937A")
    # Floor 1 + Romania-puppet 1 = 2 production -> +1 build, 0 left.
    mgr.resources.begin_winter(g, "W1937A")
    assert mgr.resources.build_bonus("GERMANY") == 1
    assert mgr.resources.stock_of("GERMANY")["production"] == 0


def test_opening_puppet_winter_build_bonus():
    g = fresh_game()
    assert seed_opening_puppet(g) is True
    mgr = get_mechanics_manager(g)
    advance_to(g, "W1937A")
    raw = len(g.powers["GERMANY"].centers) - len(g.powers["GERMANY"].units)
    assert raw == 2  # 5 centres - 3 units
    # Puppet +1 build on top of the raw balance (resource bonus is 0 here:
    # begin_winter has not run, so active_build_bonus is empty).
    assert mgr.adjust_build_balance(g, "GERMANY", raw) == raw + 1
    # With the winter settlement run as well, the resource bonus stacks:
    # raw 2 + resource 1 + puppet 1 = 4.
    mgr.resources.begin_winter(g, "W1937A")
    assert mgr.adjust_build_balance(g, "GERMANY", raw) == raw + 2
