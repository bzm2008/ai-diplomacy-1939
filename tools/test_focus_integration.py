"""Focus-tree wiring tests (pytest, no LLM calls, no run dir, no saves).

Covers the second-wave wiring only: diary activation via
record_focus_fields (cost, gates), completion timing via
MechanicsManager.complete_focuses, winter effects (production / gold /
build via begin_winter + adjust_build_balance), the purge attack hook,
the DIP_FOCUS_TREES switch, the annexation negotiation flow, and the
mechanics_state roundtrip.

Usage: cd <repo> && <venv>/bin/python -m pytest tools/test_focus_integration.py -q
"""
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("DIP_MECHANICS_SEED", "42")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

from ai_diplomacy.exile import is_active  # noqa: E402
from ai_diplomacy.focus_trees import (  # noqa: E402
    check_guarantee_breach,
    focus_context_for_power,
    grant_flags,
    record_focus_fields,
)
from ai_diplomacy.mechanics import (  # noqa: E402
    MechanicsManager,
    focus_trees_enabled,
    get_mechanics_manager,
)
from ai_diplomacy.resources import ResourceManager  # noqa: E402

FOCUS_ON = {"DIP_FOCUS_TREES": "1"}
FOCUS_OFF = {"DIP_FOCUS_TREES": "0"}


@pytest.fixture(autouse=True)
def _focus_switch(monkeypatch):
    # Every test in this file runs with the switch ON unless it overrides
    # it (switch-off behaviour has its own tests below).
    monkeypatch.setenv("DIP_FOCUS_TREES", "1")
    assert focus_trees_enabled() is True
    yield


# ---------------------------------------------------------------- helpers

def fresh_game():
    g = Game(map_name="europe1937-v2")
    get_mechanics_manager(g)
    return g


def mgr_of(g):
    return get_mechanics_manager(g)


def set_production(mgr, power, amount):
    mgr.resources.stock.setdefault(power, {"production": 0, "gold": 0})
    mgr.resources.stock[power]["production"] = amount


def complete(mgr, power, *focus_ids):
    """Mark focuses completed directly (bypasses diary timing)."""
    entry = mgr.focus_state.setdefault(
        power, {"current": None, "started_phase": None, "completed": []})
    for fid in focus_ids:
        if fid not in entry["completed"]:
            entry["completed"].append(fid)
    mgr.focus_grants[power] = grant_flags(power, entry["completed"])


class StubGame:
    """Minimal game for adjust_build_balance / focus_attack_strength."""

    def __init__(self, phase, phase_type="A", powers=None, command=None):
        self.phase = phase
        self.phase_type = phase_type
        self.powers = powers or {}
        self.command = command or {}

    def get_current_phase(self):
        return self.phase


class FakePower:
    def __init__(self, name, centers=(), units=()):
        self.name = name
        self.centers = list(centers)
        self.units = list(units)
        self.influence = list(centers)
        self.retreats = []

    def is_eliminated(self):
        return not (self.units or self.centers or self.retreats)


class FakeGame:
    """Minimal game for the annexation flow (hash calls recorded)."""

    def __init__(self, powers, phase="S1938M"):
        self.powers = {p.name: p for p in powers}
        self.map = None
        self.phase = phase
        self.mechanics_manager = MechanicsManager()
        self.hash_calls = []
        self._unit_owner_cache = None

    def get_current_phase(self):
        return self.phase

    def update_hash(self, power, unit_type="", loc="", is_dislodged=False,
                    is_center=False, is_home=False):
        self.hash_calls.append({"power": power, "loc": loc,
                                "is_center": is_center})

    def clear_cache(self):
        pass


def fake_annex_game():
    germany = FakePower("GERMANY", ["BER", "MUN", "KIE"],
                        ["A BER", "A MUN", "A KIE", "A PRU", "A SIL"])
    austria = FakePower("AUSTRIA", ["VIE", "TYR"], ["A VIE"])
    britain = FakePower("BRITAIN", ["LON", "EDI", "LVP"], ["A LON"])
    france = FakePower("FRANCE", ["PAR", "MAR", "BRE"], ["A PAR"])
    return FakeGame([germany, austria, britain, france])


def start_annexation(g):
    """Germany starts annex_austria in S1938M and it completes S1939M."""
    mgr = g.mechanics_manager
    set_production(mgr, "GERMANY", 1)
    record_focus_fields(g, "GERMANY", {"focus_start": "annex_austria"}, mgr)
    assert mgr.focus_state["GERMANY"]["current"] == "annex_austria"
    done = mgr.complete_focuses(g, "S1939M")
    assert [d["focus_id"] for d in done] == ["annex_austria"]
    assert len(mgr.focus_events) == 1
    return mgr.focus_events[0]


def winter_totals(res, power):
    """Production credited in a winter = stock left + 2 per build bought."""
    return (res.stock_of(power)["production"]
            + 2 * res.active_build_bonus.get(power, 0))


# ---------------------------------------------------------------- activation

def test_activation_deducts_one_production():
    g = fresh_game()
    mgr = mgr_of(g)
    assert g.get_current_phase() == "S1937M"
    set_production(mgr, "SOVIET", 2)
    record_focus_fields(g, "SOVIET", {"focus_start": "purge"}, mgr)
    assert mgr.focus_state["SOVIET"] == {
        "current": "purge", "started_phase": "S1937M", "completed": []}
    assert mgr.resources.stock_of("SOVIET")["production"] == 1


def test_activation_insufficient_production_refused_no_charge():
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 0)
    record_focus_fields(g, "SOVIET", {"focus_start": "purge"}, mgr)
    assert mgr.focus_state.get("SOVIET", {}).get("current") is None
    assert mgr.resources.stock_of("SOVIET")["production"] == 0


def test_activation_prereq_not_met_refused_no_charge():
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 5)
    # restore_officer_corps requires purge completed first.
    record_focus_fields(g, "SOVIET", {"focus_start": "restore_officer_corps"}, mgr)
    assert mgr.focus_state.get("SOVIET", {}).get("current") is None
    assert mgr.resources.stock_of("SOVIET")["production"] == 5


def test_activation_only_one_at_a_time():
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 5)
    record_focus_fields(g, "SOVIET", {"focus_start": "purge"}, mgr)
    assert mgr.focus_state["SOVIET"]["current"] == "purge"
    record_focus_fields(g, "SOVIET", {"focus_start": "five_year_plan"}, mgr)
    assert mgr.focus_state["SOVIET"]["current"] == "purge"
    assert mgr.resources.stock_of("SOVIET")["production"] == 4  # only one fee


def test_activation_unknown_focus_refused_no_charge():
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 3)
    record_focus_fields(g, "SOVIET", {"focus_start": "no_such_focus"}, mgr)
    assert mgr.focus_state.get("SOVIET", {}).get("current") is None
    assert mgr.resources.stock_of("SOVIET")["production"] == 3


def test_activation_ignored_when_switch_off(monkeypatch):
    monkeypatch.setenv("DIP_FOCUS_TREES", "0")
    assert focus_trees_enabled() is False
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 2)
    record_focus_fields(g, "SOVIET", {"focus_start": "purge"}, mgr)
    assert mgr.focus_state.get("SOVIET", {}).get("current") is None
    assert mgr.resources.stock_of("SOVIET")["production"] == 2


def test_malformed_focus_fields_do_not_raise():
    g = fresh_game()
    mgr = mgr_of(g)
    record_focus_fields(g, "SOVIET", {"focus_start": 123}, mgr)
    record_focus_fields(g, "SOVIET", {"focus_start": None}, mgr)
    record_focus_fields(g, "SOVIET", "not a dict", mgr)
    record_focus_fields(g, "SOVIET", {"annexation_choice": "nope"}, mgr)
    record_focus_fields(g, "SOVIET", {"guarantee_choice": {"event_id": 1}}, mgr)
    assert mgr.focus_state == {}


# ---------------------------------------------------------------- completion

def test_completion_timing_s1937m_to_s1938m():
    g = fresh_game()
    mgr = mgr_of(g)
    set_production(mgr, "SOVIET", 2)
    record_focus_fields(g, "SOVIET", {"focus_start": "purge"}, mgr)
    assert mgr.complete_focuses(g, "F1937M") == []  # not due yet
    assert mgr.focus_state["SOVIET"]["current"] == "purge"
    done = mgr.complete_focuses(g, "S1938M")
    assert [d["focus_id"] for d in done] == ["purge"]
    assert mgr.focus_state["SOVIET"]["completed"] == ["purge"]
    assert mgr.focus_state["SOVIET"]["current"] is None
    assert "purge" in mgr.focus_grants["SOVIET"]
    assert any("完成国策" in text and "大清洗" in text
               for texts in mgr.satisfaction.announcements.values()
               for text in texts)


def test_completion_satisfaction_effect_applies():
    g = fresh_game()
    mgr = mgr_of(g)
    complete(mgr, "SOVIET", "purge")
    before = mgr.satisfaction.score_of("SOVIET")
    mgr.focus_state["SOVIET"]["current"] = "restore_officer_corps"
    mgr.focus_state["SOVIET"]["started_phase"] = "S1939M"
    done = mgr.complete_focuses(g, "S1940M")
    assert [d["focus_id"] for d in done] == ["restore_officer_corps"]
    assert mgr.satisfaction.score_of("SOVIET") == before + 5
    assert "purge_lifted" in mgr.focus_grants["SOVIET"]


def test_completion_ignored_when_switch_off(monkeypatch):
    monkeypatch.setenv("DIP_FOCUS_TREES", "0")
    mgr = MechanicsManager()
    mgr.focus_state["SOVIET"] = {"current": "purge",
                                 "started_phase": "S1937M", "completed": []}
    assert mgr.complete_focuses(StubGame("S1938M", "M"), "S1938M") == []
    assert mgr.focus_state["SOVIET"]["current"] == "purge"


# ---------------------------------------------------------------- winter effects

def test_winter_five_year_plan_plus_one_production():
    base = fresh_game()
    base_mgr = mgr_of(base)
    set_production(base_mgr, "SOVIET", 10)
    base_mgr.resources.begin_winter(base, "W1941A")
    base_total = winter_totals(base_mgr.resources, "SOVIET")

    g = fresh_game()
    mgr = mgr_of(g)
    complete(mgr, "SOVIET", "purge", "restore_officer_corps", "five_year_plan")
    set_production(mgr, "SOVIET", 10)
    mgr.resources.begin_winter(g, "W1941A")
    assert winter_totals(mgr.resources, "SOVIET") == base_total + 1


def test_winter_five_year_plan_outside_window_pays_nothing():
    g = fresh_game()
    mgr = mgr_of(g)
    complete(mgr, "SOVIET", "purge", "restore_officer_corps", "five_year_plan")
    set_production(mgr, "SOVIET", 10)
    mgr.resources.begin_winter(g, "W1943A")
    # 1943 is outside the 1941-42 window: same total as a no-focus winter
    # would give (floor +1, no focus credit) -- stock 11 converts to +2
    # builds with 7 left, i.e. total credited 11.
    assert winter_totals(mgr.resources, "SOVIET") == 11


def test_winter_imperial_preference_plus_one_gold():
    g = fresh_game()
    mgr = mgr_of(g)
    complete(mgr, "BRITAIN", "appeasement", "dunkirk",
             "atlantic_victory", "imperial_preference")
    before_gold = mgr.resources.stock_of("BRITAIN")["gold"]
    mgr.resources.begin_winter(g, "W1945A")
    assert mgr.resources.stock_of("BRITAIN")["gold"] == before_gold + 1


def test_winter_ural_build_bonus_via_adjust_build_balance():
    mgr = MechanicsManager()
    complete(mgr, "SOVIET", "purge", "restore_officer_corps",
             "five_year_plan", "ural_industry")
    game = StubGame("W1943A", "A")
    assert mgr.adjust_build_balance(game, "SOVIET", 0) == 1


def test_winter_purge_build_minus_one_then_lifted_in_1939():
    mgr = MechanicsManager()
    complete(mgr, "SOVIET", "purge")
    # W1938A: purge completed, window 1937-38 -> -1.
    assert mgr.adjust_build_balance(StubGame("W1938A", "A"), "SOVIET", 0) == -1
    # W1939A: window over -> 0 even without restore_officer_corps.
    assert mgr.adjust_build_balance(StubGame("W1939A", "A"), "SOVIET", 0) == 0
    # And with restore completed the 1938 debuff is lifted too.
    complete(mgr, "SOVIET", "restore_officer_corps")
    assert mgr.adjust_build_balance(StubGame("W1938A", "A"), "SOVIET", 0) == 0


def test_blitzkrieg_attack_plus_one_during_1940_41():
    # Blitzkrieg is an attack bonus (+1 attack strength 1940-41), not a
    # build bonus: the card de_blitz keeps its own once-per-game +1 build.
    mgr = MechanicsManager()
    complete(mgr, "GERMANY", "rhineland", "total_war", "blitzkrieg")
    powers = {"GERMANY": FakePower("GERMANY", ["BER"], ["A BER"])}
    moving = StubGame("S1940M", "M", powers, {"A BER": "- WAR"})
    assert mgr.focus_attack_strength(moving, "A BER") == 1
    assert mgr.focus_attack_strength(StubGame("S1941M", "M", powers,
                                              {"A BER": "- WAR"}), "A BER") == 1
    assert mgr.focus_attack_strength(StubGame("S1942M", "M", powers,
                                              {"A BER": "- WAR"}), "A BER") == 0
    # Only moving units get it.
    holding = StubGame("S1940M", "M", powers, {"A BER": "H"})
    assert mgr.focus_attack_strength(holding, "A BER") == 0
    # No build bonus: winter balance is untouched by blitzkrieg.
    assert mgr.adjust_build_balance(StubGame("W1940A", "A"), "GERMANY", 0) == 0


# ---------------------------------------------------------------- attack hook

def test_purge_attack_minus_one_during_1937_38():
    mgr = MechanicsManager()
    complete(mgr, "SOVIET", "purge")
    powers = {"SOVIET": FakePower("SOVIET", ["MOS"], ["A MOS"])}
    moving = StubGame("S1937M", "M", powers, {"A MOS": "- WAR"})
    assert mgr.focus_attack_strength(moving, "A MOS") == -1
    holding = StubGame("S1937M", "M", powers, {"A MOS": "H"})
    assert mgr.focus_attack_strength(holding, "A MOS") == 0  # not moving
    assert mgr.focus_attack_strength(StubGame("S1938M", "M", powers,
                                              {"A MOS": "- WAR"}), "A MOS") == -1


def test_purge_attack_lifted_by_restore_or_by_1939():
    mgr = MechanicsManager()
    complete(mgr, "SOVIET", "purge")
    powers = {"SOVIET": FakePower("SOVIET", ["MOS"], ["A MOS"])}
    game = StubGame("S1938M", "M", powers, {"A MOS": "- WAR"})
    assert mgr.focus_attack_strength(game, "A MOS") == -1
    complete(mgr, "SOVIET", "restore_officer_corps")
    assert mgr.focus_attack_strength(game, "A MOS") == 0
    mgr2 = MechanicsManager()
    complete(mgr2, "SOVIET", "purge")
    assert mgr2.focus_attack_strength(
        StubGame("S1939M", "M", powers, {"A MOS": "- WAR"}), "A MOS") == 0


def test_engine_strengths_calls_focus_hook():
    # The engine hook is two lines next to joint_attack_bonus; check the
    # call site exists (the live combat path is exercised by the engine's
    # own tests, not here).
    text = (REPO / "diplomacy" / "engine" / "game.py").read_text(encoding="utf-8")
    assert "focus_attack_strength(self, unit)" in text


# ---------------------------------------------------------------- switch

def test_switch_off_annual_bonuses_still_apply(monkeypatch):
    monkeypatch.setenv("DIP_FOCUS_TREES", "0")
    assert focus_trees_enabled() is False
    mgr = MechanicsManager()
    # 1943 Soviet: the year-driven 乌拉尔军工 bonus, no focus needed.
    assert mgr.adjust_build_balance(StubGame("W1943A", "A"), "SOVIET", 0) == 1
    # 1939 Germany: the year-driven 总体战 bonus.
    assert mgr.adjust_build_balance(StubGame("W1939A", "A"), "GERMANY", 0) == 1


def test_switch_on_annual_bonuses_skipped_without_grants(monkeypatch):
    monkeypatch.setenv("DIP_FOCUS_TREES", "1")
    mgr = MechanicsManager()
    assert mgr.adjust_build_balance(StubGame("W1943A", "A"), "SOVIET", 0) == 0
    assert mgr.adjust_build_balance(StubGame("W1939A", "A"), "GERMANY", 0) == 0
    # ... and only a completed focus restores it.
    complete(mgr, "SOVIET", "purge", "restore_officer_corps",
             "five_year_plan", "ural_industry")
    assert mgr.adjust_build_balance(StubGame("W1943A", "A"), "SOVIET", 0) == 1


def test_switch_default_is_off(monkeypatch):
    monkeypatch.delenv("DIP_FOCUS_TREES", raising=False)
    assert focus_trees_enabled() is False


# ---------------------------------------------------------------- annexation flow

def test_annexation_accept_transfers_centers_and_exits_target():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    assert event["status"] == "pending"
    assert event["event_id"] == "annex_AUSTRIA_S1939M"
    assert "annex_austria" in mgr.focus_grants["GERMANY"]
    # The target sees the event in its own prompt block.
    block = focus_context_for_power(mgr, "AUSTRIA", "S1939M")
    assert event["event_id"] in block and "annexation_choice" in block
    # Germany scores 60 by default; accept pays it +5.
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "accept"}}, mgr)
    assert event["status"] == "accepted"
    assert event["target_exited"] is True
    assert sorted(g.powers["GERMANY"].centers) == ["BER", "KIE", "MUN", "TYR", "VIE"]
    assert g.powers["AUSTRIA"].centers == []
    assert g.powers["AUSTRIA"].units == []
    assert mgr.satisfaction.score_of("GERMANY") == 65
    # Eliminated with no exile: the main loop's is_active() skips it.
    assert is_active(g, "AUSTRIA") is False
    assert is_active(g, "GERMANY") is True


def test_annexation_refuse_gives_casus_belli_and_satisfaction():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "refuse"}}, mgr)
    assert event["status"] == "rejected"
    assert event["casus_belli"] is True
    assert event["casus_belli_bypasses_peace_ban"] is False
    assert event["may_appeal"] == ["BRITAIN", "FRANCE"]
    assert mgr.satisfaction.score_of("AUSTRIA") == 60  # minor default 55 + 5
    assert g.powers["AUSTRIA"].centers == ["VIE", "TYR"]


def test_annexation_guarantee_flow_and_breach_penalty():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "guarantee"}}, mgr)
    assert event["status"] == "awaiting_guarantees"
    # Britain sees the guarantee request in its own prompt block.
    block = focus_context_for_power(mgr, "BRITAIN", "S1939M")
    assert event["event_id"] in block and "guarantee_choice" in block
    record_focus_fields(g, "BRITAIN", {"guarantee_choice": {
        "event_id": event["event_id"], "choice": "guarantee"}}, mgr)
    record_focus_fields(g, "FRANCE", {"guarantee_choice": {
        "event_id": event["event_id"], "choice": "stand_aside"}}, mgr)
    assert event["status"] == "guaranteed"
    assert [gu["guarantor"] for gu in event["guarantees"]] == ["BRITAIN"]
    assert event["guarantee_declined"] == ["FRANCE"]
    # Germany attacks the guaranteed target: the breach path (as wired in
    # lm_game 4d3) penalises the guarantor -5.
    attacks = [{"attacker": "GERMANY", "dest": "VIE",
                "owner": "AUSTRIA", "occupant": None}]
    breaches = check_guarantee_breach(attacks, event["guarantees"])
    assert [b["guarantor"] for b in breaches] == ["BRITAIN"]
    assert breaches[0]["satisfaction_penalty"] == -5
    for breach in breaches:
        mgr.satisfaction.adjust(
            breach["guarantor"], breach["satisfaction_penalty"],
            f"担保被违背：德国进攻 {breach['target']}")
    assert mgr.satisfaction.score_of("BRITAIN") == 55  # 60 - 5
    assert mgr.satisfaction.score_of("FRANCE") == 60  # declined: untouched


def test_annexation_wrong_power_or_bad_event_ignored():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    # A non-target answering, and an unknown event id: both ignored.
    record_focus_fields(g, "BRITAIN", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "accept"}}, mgr)
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": "annex_NOPE_S1939M", "choice": "accept"}}, mgr)
    assert event["status"] == "pending"
    assert g.powers["AUSTRIA"].centers == ["VIE", "TYR"]


def test_annexation_all_decline_reprompts_target():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "guarantee"}}, mgr)
    record_focus_fields(g, "BRITAIN", {"guarantee_choice": {
        "event_id": event["event_id"], "choice": "stand_aside"}}, mgr)
    record_focus_fields(g, "FRANCE", {"guarantee_choice": {
        "event_id": event["event_id"], "choice": "stand_aside"}}, mgr)
    assert event["status"] == "awaiting_choice"
    block = focus_context_for_power(mgr, "AUSTRIA", "S1939M")
    assert "annexation_choice" in block
    # The target can now answer accept / refuse instead.
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "refuse"}}, mgr)
    assert event["status"] == "rejected"


# ---------------------------------------------------------------- roundtrip

def test_focus_state_grants_events_survive_roundtrip():
    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    record_focus_fields(g, "AUSTRIA", {"annexation_choice": {
        "event_id": event["event_id"], "choice": "guarantee"}}, mgr)
    record_focus_fields(g, "BRITAIN", {"guarantee_choice": {
        "event_id": event["event_id"], "choice": "guarantee"}}, mgr)
    restored = MechanicsManager.from_dict(mgr.to_dict())
    assert restored.to_dict() == mgr.to_dict()
    assert restored.focus_state["GERMANY"]["completed"] == ["annex_austria"]
    assert restored.focus_grants["GERMANY"] == ["annex_austria"]
    assert restored.focus_events[0]["status"] == "awaiting_guarantees"
    assert restored.focus_events[0]["guarantees"][0]["guarantor"] == "BRITAIN"
    # An old save without the new keys still loads (fresh focus state).
    old = {k: v for k, v in mgr.to_dict().items()
           if k not in ("focus_state", "focus_grants", "focus_events")}
    fresh = MechanicsManager(old)
    assert fresh.focus_state == {}
    assert fresh.focus_grants == {}
    assert fresh.focus_events == []


def test_diary_instructions_list_available_focuses():
    from ai_diplomacy.agent import _mechanics_diary_instructions

    g = fresh_game()
    mgr = mgr_of(g)
    text = _mechanics_diary_instructions(g, "SOVIET")
    assert '"focus_start"' in text
    assert "purge" in text


def test_mechanics_context_shows_pending_event_to_target():
    from ai_diplomacy.mechanics import mechanics_context_for_power

    g = fake_annex_game()
    mgr = g.mechanics_manager
    event = start_annexation(g)
    text = mechanics_context_for_power(g, None, "AUSTRIA", {}, "S1939M")
    assert event["event_id"] in text
    # Other powers do not see the target's event block.
    assert event["event_id"] not in mechanics_context_for_power(
        g, None, "SPAIN", {}, "S1939M")


# ---------------------------------------------------------------- opening purge

def test_opening_purge_seeded_when_switch_on():
    # The purge is a starting condition, not a choice: pre-completing it
    # makes the 1937-38 debuff live from S1937M (attack -1, winter build
    # -1) and lifts it in 1939 through the year window.
    from ai_diplomacy.focus_trees import active_effects
    from ai_diplomacy.game_logic import seed_opening_purge

    g = fresh_game()
    mgr = mgr_of(g)
    assert seed_opening_purge(g) is True
    entry = mgr.focus_state["SOVIET"]
    assert entry["completed"] == ["purge"]
    assert entry["current"] is None
    assert mgr.focus_grants["SOVIET"] == ["purge"]
    fx37 = active_effects("SOVIET", entry["completed"], 1937)
    assert any(e["type"] == "attack_strength" and e["value"] == -1 for e in fx37)
    assert any(e["type"] == "build_bonus" and e["value"] == -1 for e in fx37)
    assert active_effects("SOVIET", entry["completed"], 1939) == []
    # Idempotent: a second call leaves the state untouched.
    assert seed_opening_purge(g) is True
    assert mgr.focus_state["SOVIET"]["completed"] == ["purge"]


def test_opening_purge_not_seeded_when_switch_off(monkeypatch):
    from ai_diplomacy.game_logic import seed_opening_purge

    monkeypatch.setenv("DIP_FOCUS_TREES", "0")
    g = fresh_game()
    assert seed_opening_purge(g) is False
    assert "SOVIET" not in mgr_of(g).focus_state


def test_opening_purge_does_not_block_completion_cycle():
    # A seeded (completed-only) entry has no current focus, so the
    # per-phase completion pass ignores it and never clears it.
    from ai_diplomacy.game_logic import seed_opening_purge

    g = fresh_game()
    mgr = mgr_of(g)
    seed_opening_purge(g)
    assert mgr.complete_focuses(g, "S1938M") == []
    assert mgr.focus_state["SOVIET"]["completed"] == ["purge"]


def test_opening_purge_attack_hook_live_in_1937():
    from ai_diplomacy.game_logic import seed_opening_purge

    g = fresh_game()
    mgr = mgr_of(g)
    seed_opening_purge(g)
    powers = {"SOVIET": FakePower("SOVIET", ["MOS"], ["A MOS"])}
    game = StubGame("S1937M", "M", powers, {"A MOS": "- WAR"})
    assert mgr.focus_attack_strength(game, "A MOS") == -1
    assert mgr.focus_attack_strength(
        StubGame("S1939M", "M", powers, {"A MOS": "- WAR"}), "A MOS") == 0
