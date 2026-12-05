"""Shared helpers for the 1939 mechanics: env switches, phase parsing, unit
mutation, and the MechanicsManager container (events + exile state).

The manager is attached to the game object as ``game.mechanics_manager``
(following the ``game.card_manager`` pattern) and persisted by
``save_game_state`` / ``load_game_state`` as the top-level ``mechanics_state``
key of lmvsgame.json.
"""

from __future__ import annotations

import logging
import os
import random
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Powers of the europe1939 map, in canonical order (the eight majors).
MAJOR_POWERS = ("BRITAIN", "FRANCE", "GERMANY", "ITALY", "POLAND", "SOVIET", "SPAIN", "USA")
POWERS_1939 = MAJOR_POWERS

# Minor powers of the europe1937 map (GPT 6 Luna; 0 starting units).
# europe1937-v2 adds AUSTRIA and CZECHOSLOVAKIA as playable minors.
MINOR_POWERS = ("PORTUGAL", "HOLLAND", "BELGIUM", "NORWAY", "DENMARK", "GREECE", "ROMANIA", "TURKEY", "AUSTRIA", "CZECHOSLOVAKIA")

# Dormant reserve powers, activated when a major splits (max 4 live splits).
RESERVE_POWERS = ("SPLIT_A", "SPLIT_B", "SPLIT_C", "SPLIT_D")

ALL_1937_POWERS = MAJOR_POWERS + MINOR_POWERS + RESERVE_POWERS

_OFF_VALUES = {"0", "false", "no", "off", "n", "f"}


def _env_on(name: str, default: bool = True) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in _OFF_VALUES


def events_enabled() -> bool:
    return _env_on("DIP_EVENTS", True)


def passives_enabled() -> bool:
    return _env_on("DIP_PASSIVES", True)


def exile_enabled() -> bool:
    return _env_on("DIP_EXILE", True)


def laya_enabled() -> bool:
    return _env_on("DIP_LAYA", True)


def judge_enabled() -> bool:
    return _env_on("DIP_JUDGE", True)


def satisfaction_enabled() -> bool:
    return _env_on("DIP_SATISFACTION", True)


def peace_systems_enabled() -> bool:
    return _env_on("DIP_PEACE_SYSTEMS", True)


def puppets_enabled() -> bool:
    return _env_on("DIP_PUPPETS", True)


def focus_trees_enabled() -> bool:
    """Focus-tree wiring switch (next game, NEXT_RUN_PROPOSAL.md §1).

    Default OFF: with the switch off, annual production bonuses fire by
    year (PRODUCTION_BONUSES), focus diary fields are ignored, and no
    focus effect applies anywhere -- the running 1937 game is untouched.
    With DIP_FOCUS_TREES=1, the year-driven loop in adjust_build_balance
    is skipped and only completed-focus grants drive those bonuses.
    Read fresh from the environment on every call (same pattern as the
    other DIP_* switches above), so tests can flip it per case.
    """
    return _env_on("DIP_FOCUS_TREES", False)


_PHASE_RE = re.compile(r"([SFW])\s*(\d{4})\s*([MRA])")
_LONG_PHASE_RE = re.compile(r"(SPRING|FALL|WINTER)\s*(\d{4})", re.IGNORECASE)


def parse_phase(phase: str) -> Optional[tuple[str, int, str]]:
    """Parse a phase string into (season, year, type).

    Accepts short forms (``S1939M``, ``W1939A``) and long forms
    (``SPRING 1939 MOVEMENT``). Returns None when unparseable.
    """
    text = str(phase or "").upper()
    match = _PHASE_RE.search(text)
    if match:
        return match.group(1), int(match.group(2)), match.group(3)
    long_match = _LONG_PHASE_RE.search(text)
    if long_match:
        season = {"SPRING": "S", "FALL": "F", "WINTER": "W"}[long_match.group(1).upper()]
        kind = "A" if season == "W" else "M"
        return season, int(long_match.group(2)), kind
    return None


def phase_year(phase: str) -> Optional[int]:
    parsed = parse_phase(phase)
    return parsed[1] if parsed else None


# Annual "miracle drug" production bonuses (1937 restart): one extra build
# each winter inside the window, mirroring the USA arsenal hook below (the
# same +1 also exempts the overbuilt unit from forced disband while active).
# Multi-year notices deliberately omit the end year (only each power's own
# system prompt states the expiry); single-year notices say "this winter".
PRODUCTION_BONUSES = [
    {"power": "GERMANY", "years": (1939, 1939),
     "notice": "【历史事件·总体战动员】1939 年，德国进入总体战动员：德国今年冬季可多建造一支单位。"},
    {"power": "BRITAIN", "years": (1940, 1940),
     "notice": "【历史事件·敦刻尔克精神】1940 年，敦刻尔克大撤退后英国举国同仇敌忾：英国今年冬季可多建造一支单位。"},
    {"power": "USA", "years": (1941, 1941),
     "notice": "【历史事件·租借法案】1941 年，美国《租借法案》通过，军工全面开动：美国今年冬季可多建造一支单位。"},
    {"power": "GERMANY", "years": (1942, 1944),
     "notice": "【历史事件·施佩尔奇迹】1942 年，施佩尔出任德国军备部长，德国军工产量大幅提升：德国每个冬季可多建造一支单位。"},
    {"power": "SOVIET", "years": (1943, 1944),
     "notice": "【历史事件·乌拉尔军工】1943 年，迁往乌拉尔的苏联工业全力开工，苏联军工产量大幅提升：苏联每个冬季可多建造一支单位。"},
    {"power": "BRITAIN", "years": (1943, 1944),
     "notice": "【历史事件·大西洋胜利】1943 年，大西洋航线打通，英国物资供应大幅改善：英国每个冬季可多建造一支单位。"},
    {"power": "FRANCE", "years": (1944, 1944),
     "notice": "【历史事件·抵抗运动】1944 年，法国抵抗运动席卷全国：法国今年冬季可多建造一支单位。"},
    {"power": "SOVIET", "years": (1945, 1945),
     "notice": "【历史事件·柏林战役】1945 年，苏联红军向柏林发起最后总攻：苏联今年冬季可多建造一支单位。"},
]


def production_bonus_active(power_name: str, year: Optional[int]) -> bool:
    if year is None:
        return False
    return any(
        entry["power"] == power_name and entry["years"][0] <= year <= entry["years"][1]
        for entry in PRODUCTION_BONUSES
    )


def production_bonus_notices(year: Optional[int]) -> list[str]:
    if year is None:
        return []
    return [
        entry["notice"]
        for entry in PRODUCTION_BONUSES
        if entry["years"][0] <= year <= entry["years"][1]
    ]


def speer_miracle_active(year: Optional[int]) -> bool:
    return production_bonus_active("GERMANY", year)


def phase_season(phase: str) -> Optional[str]:
    parsed = parse_phase(phase)
    return parsed[0] if parsed else None


def is_movement_phase(phase: str) -> bool:
    parsed = parse_phase(phase)
    return bool(parsed and parsed[2] == "M")


def is_spring_phase(phase: str) -> bool:
    parsed = parse_phase(phase)
    return bool(parsed and parsed[0] == "S" and parsed[2] == "M")


def is_fall_phase(phase: str) -> bool:
    parsed = parse_phase(phase)
    return bool(parsed and parsed[0] == "F" and parsed[2] == "M")


def is_adjustment_phase(phase: str) -> bool:
    parsed = parse_phase(phase)
    return bool(parsed and parsed[2] == "A")


def current_phase_of(game: Any) -> str:
    try:
        return str(game.get_current_phase())
    except Exception:
        return str(getattr(game, "phase", "") or "")


def unit_loc(unit: str) -> str:
    """3-letter location of a unit string like ``A PAR`` or ``F STP/SC``."""
    parts = str(unit).split()
    if len(parts) < 2:
        return ""
    return parts[1].split("/")[0].upper()[:3]


def unit_type(unit: str) -> str:
    return str(unit).strip()[:1].upper()


# ---------------------------------------------------------------------------
# Board mutation helpers (mirror the engine's own move/build code paths:
# units list + zobrist hash + influence).
# ---------------------------------------------------------------------------

def _update_influence(game: Any, power: Any, loc: str) -> None:
    loc = loc[:3].upper()
    for other in game.powers.values():
        if loc in other.influence:
            other.influence.remove(loc)
    if loc not in power.influence:
        power.influence.append(loc)


def _invalidate_unit_owner_cache(game: Any) -> None:
    """Drop the engine's lazily built unit->owner cache.

    ``Game._unit_owner_cache`` is built once and never refreshed on its own;
    every direct ``power.units`` mutation below must invalidate it, otherwise
    the moved/added unit is invisible to ``Game._unit_owner`` and all of its
    orders are rejected as UNORDERABLE UNIT (this silently dropped Germany's
    bonus-moved army's Fall 1939 support order in the trial run).
    """
    try:
        game._unit_owner_cache = None
    except Exception:
        pass


def add_unit(game: Any, power_name: str, unit: str) -> bool:
    """Append a unit to a power's army, keeping hash/influence consistent."""
    power = game.powers.get(power_name)
    if power is None:
        return False
    unit = str(unit).upper()
    if unit in power.units:
        return False
    game.update_hash(power.name, unit_type=unit[0], loc=unit[2:])
    power.units.append(unit)
    _update_influence(game, power, unit_loc(unit))
    _invalidate_unit_owner_cache(game)
    return True


def remove_unit(game: Any, power_name: str, unit: str) -> bool:
    power = game.powers.get(power_name)
    if power is None or unit not in power.units:
        return False
    game.update_hash(power.name, unit_type=unit[0], loc=unit[2:])
    power.units.remove(unit)
    _invalidate_unit_owner_cache(game)
    return True


def move_unit(game: Any, power_name: str, unit: str, dest: str) -> Optional[str]:
    """Move a unit to a new province (post-resolution bonus moves).

    Returns the new unit string, or None if the unit is not on the board.
    """
    power = game.powers.get(power_name)
    if power is None or unit not in power.units:
        return None
    dest = dest[:3].upper()
    new_unit = unit[:2] + dest
    game.update_hash(power.name, unit_type=unit[0], loc=unit[2:])
    power.units.remove(unit)
    game.update_hash(power.name, unit_type=new_unit[0], loc=new_unit[2:])
    power.units.append(new_unit)
    _update_influence(game, power, dest)
    _invalidate_unit_owner_cache(game)
    return new_unit


def home_centers_of(game: Any, power_name: str) -> list[str]:
    power = game.powers.get(power_name)
    if power is not None and getattr(power, "homes", None):
        return [str(h).upper()[:3] for h in power.homes]
    homes = getattr(getattr(game, "map", None), "homes", {}) or {}
    return [str(h).upper()[:3] for h in homes.get(power_name, [])]


def supply_centers_of(game: Any) -> set[str]:
    scs = getattr(getattr(game, "map", None), "scs", None)
    if scs:
        return {str(c).upper()[:3] for c in scs}
    centers: set[str] = set()
    for power in game.powers.values():
        centers.update(str(c).upper()[:3] for c in power.centers)
    return centers


def sea_zones_of(game: Any) -> set[str]:
    loc_type = getattr(getattr(game, "map", None), "loc_type", None)
    if isinstance(loc_type, dict):
        return {str(loc).upper()[:3] for loc, kind in loc_type.items() if kind == "WATER"}
    return set()


def detect_attacks(
    orders_by_power: dict,
    centers_before: dict[str, str],
    units_before: dict[str, str],
) -> list[dict]:
    """Move orders into foreign-owned or foreign-occupied provinces.

    Used for betrayal/grievance detection and satisfaction facts. Supports,
    convoys, holds, retreats, and builds are not attacks.
    """
    attacks: list[dict] = []
    for attacker, orders in (orders_by_power or {}).items():
        for order in orders or []:
            text = str(order).upper()
            if " - " not in text or " S " in text or " C " in text:
                continue
            dest = text.rsplit(" - ", 1)[1].split()[0].split("/")[0][:3]
            owner = centers_before.get(dest)
            occupant = units_before.get(dest)
            if (owner and owner != attacker) or (occupant and occupant != attacker):
                attacks.append(
                    {"attacker": attacker, "dest": dest, "owner": owner, "occupant": occupant}
                )
    return attacks


# ---------------------------------------------------------------------------
# Germany strengthening (next game, NEXT_RUN_PROPOSAL.md §2):
# the Poland trigger chain + the inaction penalty.
# ---------------------------------------------------------------------------

#: Polish home centres: a German attack on any of these (or on any centre
#: owned by Poland) fires the chain. Attacking France/Belgium/Holland or
#: moving into an unowned province does not.
POLAND_HOME_CENTERS = ("WAR", "PRU", "GAL")

#: One-off rewards when the chain fires: SIL -> Poland, BER -> Soviet.
TRIGGER_REWARD_POLAND = "SIL"
TRIGGER_REWARD_SOVIET = "BER"

#: Contested reward: VIE goes to whichever of Poland / Soviet has a unit
#: standing in it when the chain fires; with no such unit it is not moved.
TRIGGER_CONTESTED_CENTER = "VIE"

#: From 1939 on, Germany loses this much satisfaction per movement phase
#: in which it launches no attack (see check_germany_inaction_penalty).
GERMANY_INACTION_PENALTY_YEAR = 1939
GERMANY_INACTION_PENALTY = -2


#: Gold the Soviet must pay to activate stage 2 of the chain (the
#: intervention is bought, not free). Deducted at settlement; when the
#: Soviet cannot pay, stage 2 does not fire and the chain stays armed.
TRIGGER_STAGE2_GOLD_COST = 1


def _trigger_phase_key(phase: str) -> tuple[int, int, int]:
    """Sortable phase key (same ordering as peace_systems._phase_key)."""
    parsed = parse_phase(phase)
    if not parsed:
        return (0, 0, 0)
    season, year, kind = parsed
    return (year, {"S": 0, "F": 1, "W": 2}[season], {"M": 0, "R": 1, "A": 2}[kind])


def _transfer_center(game: Any, province: str, dest_name: str) -> list[str]:
    """Move one supply centre to ``dest_name``, engine-style.

    Mirrors ``focus_trees._transfer_centers`` / ``satisfaction._execute_split``:
    ``update_hash`` with ``is_center=True`` on both the losing side (before
    ``remove``) and the gaining side (before ``append``), then ``clear_cache``.
    Centres only: units standing in the province are left untouched.
    Returns ``[province]`` when ownership actually changed, else ``[]``.
    """
    powers = getattr(game, "powers", None) or {}
    dest = powers.get(str(dest_name).upper())
    if dest is None:
        return []
    province = str(province).upper()[:3]
    scs = getattr(getattr(game, "map", None), "scs", None)
    if scs is not None and province not in {str(c).upper()[:3] for c in scs}:
        return []
    if province in [str(c).upper()[:3] for c in dest.centers]:
        return []
    for power in powers.values():
        held = [c for c in (power.centers or []) if str(c).upper()[:3] == province]
        for stored in held:
            game.update_hash(power.name, loc=province, is_center=True)
            power.centers.remove(stored)
    game.update_hash(dest.name, loc=province, is_center=True)
    dest.centers.append(province)
    try:
        game.clear_cache()
    except Exception:
        pass
    return [province]


def check_poland_trigger(
    game: Any, manager: "MechanicsManager", attacks: list[dict], phase: str
) -> Optional[dict]:
    """Fire the Germany-attacks-Poland chain (two stages, once per game).

    Trigger (both stages): ``attacks`` (``detect_attacks`` records)
    contains a German move into a Polish home centre (WAR/PRU/GAL) or
    into any centre owned by POLAND. A move into an unowned province is
    not an attack at all (``detect_attacks`` only records
    foreign-owned/occupied destinations), so it can never fire this
    chain; neither can an attack on France or any other power. Annexing
    Austria is a negotiation event, not an attack order, so it does not
    fire the chain either.

    Stage 1 (first German attack on Poland): SIL -> POLAND, plus a global
    warning that the Soviet will intervene if Germany attacks Poland
    again. BER is untouched. The chain is now "armed" (``trigger_stage``
    1, persisted via ``to_dict``).

    Stage 2 (a second German attack on Poland, in a LATER phase than
    stage 1, and only if the Soviet pays 1 gold to activate): BER ->
    SOVIET, VIE -> whichever of POLAND/SOVIET has a unit standing in VIE
    at trigger time (no such unit: VIE is not moved). Two attacks in the
    same phase count as stage 1 only. When the Soviet cannot pay, stage 2
    does not fire and the chain stays armed for the next attack.

    Centre transfers are hash-synced; the firing is announced in
    ``satisfaction.announcements`` so it shows up in the phase summary.
    Returns a report dict, or None when not triggered.
    """
    fired = any(
        (attack or {}).get("attacker") == "GERMANY"
        and (
            str((attack or {}).get("dest", "")).upper()[:3] in POLAND_HOME_CENTERS
            or (attack or {}).get("owner") == "POLAND"
        )
        for attack in (attacks or [])
    )
    if not fired:
        return None
    stage = int(getattr(manager, "trigger_stage", 0) or 0)
    if stage >= 2:
        return None
    if stage == 0:
        manager.trigger_stage = 1
        manager.trigger_stage1_phase = str(phase)
        moved = _transfer_center(game, TRIGGER_REWARD_POLAND, "POLAND")
        text = (
            "【波苏触发链·第一阶段】德国进攻波兰！波兰获得西里西亚（SIL）。"
            "苏联警告：若德国再次进攻波兰，苏联将出兵介入，柏林将归苏联。"
        )
        manager.satisfaction.announce(phase, text)
        logger.info("[触发链] %s", text)
        return {
            "fired": True,
            "stage": 1,
            "phase": phase,
            "moved": moved,
            "vie_holder": None,
        }
    # Stage 2: only in a phase later than stage 1 (two attacks in the
    # same phase count as stage 1 only).
    stage1_phase = str(getattr(manager, "trigger_stage1_phase", "") or "")
    if _trigger_phase_key(phase) <= _trigger_phase_key(stage1_phase):
        return None
    resources = getattr(manager, "resources", None)
    gold = 0
    if resources is not None:
        try:
            gold = int(resources.stock_of("SOVIET")["gold"])
        except Exception:
            gold = 0
    if gold < TRIGGER_STAGE2_GOLD_COST:
        logger.info(
            "[触发链] 第二阶段暂不触发：苏联黄金不足（现 %d，需 %d），链保持已激活",
            gold, TRIGGER_STAGE2_GOLD_COST,
        )
        return None
    if resources is not None:
        stock = resources.stock.setdefault("SOVIET", {"production": 0, "gold": 0})
        stock["gold"] = int(stock.get("gold", 0)) - TRIGGER_STAGE2_GOLD_COST
    manager.trigger_stage = 2
    manager.trigger_fired = True
    moved: list[str] = []
    moved += _transfer_center(game, TRIGGER_REWARD_SOVIET, "SOVIET")
    occupants = {
        unit_loc(str(unit)): name
        for name, power in (getattr(game, "powers", {}) or {}).items()
        for unit in (getattr(power, "units", None) or [])
    }
    vie_holder = occupants.get(TRIGGER_CONTESTED_CENTER)
    vie_moved: list[str] = []
    if vie_holder in ("POLAND", "SOVIET"):
        vie_moved = _transfer_center(game, TRIGGER_CONTESTED_CENTER, vie_holder)
        moved += vie_moved
    if vie_moved:
        vie_text = f"{TRIGGER_CONTESTED_CENTER}（维也纳）归 {vie_holder}"
    else:
        vie_text = f"{TRIGGER_CONTESTED_CENTER}（维也纳）无人进驻，暂不划转"
    text = (
        "【波苏触发链·第二阶段】德国再次进攻波兰，苏联出资介入！"
        "苏联获得柏林（BER），"
        f"{vie_text}。"
    )
    manager.satisfaction.announce(phase, text)
    logger.info("[触发链] %s", text)
    return {
        "fired": True,
        "stage": 2,
        "phase": phase,
        "moved": moved,
        "vie_holder": vie_holder,
        "gold_paid": TRIGGER_STAGE2_GOLD_COST,
    }


def check_germany_inaction_penalty(
    manager: "MechanicsManager", attacks: list[dict], phase: str
) -> Optional[int]:
    """1939+ inaction penalty: Germany -2 satisfaction per movement phase
    with no attack (``detect_attacks`` definition of attack: a move into a
    foreign-owned or foreign-occupied province).

    Applied AFTER ``score_phase`` in the 4d3 block, so the judge's facts
    stay battle-pure and this mechanical -2 is a separate, visible entry.
    Written via ``satisfaction.adjust`` + ``announce`` so the reason shows
    in the phase summary. Returns the new score, or None when no penalty
    applies (before 1939, Germany attacked, or satisfaction disabled).
    """
    if not satisfaction_enabled():
        return None
    year = phase_year(phase)
    if year is None or year < GERMANY_INACTION_PENALTY_YEAR:
        return None
    if any((attack or {}).get("attacker") == "GERMANY" for attack in (attacks or [])):
        return None
    new = manager.satisfaction.adjust(
        "GERMANY", GERMANY_INACTION_PENALTY, "1939 年起无进攻，民心 -2"
    )
    manager.satisfaction.announce(
        phase,
        "【德国扩张压力】德国本移动阶段未发动进攻，国内民族主义情绪受挫，满意度 -2。",
    )
    return new


def _engine_move_destination(order: str) -> Optional[str]:
    """Destination of an engine-internal move order ("- PAR" / "- PAR VIA")."""
    words = order.split()
    if not words or words[0] != "-":
        return None
    offset = 1 if words[-1] == "VIA" else 0
    return words[-1 - offset][:3].upper()


def _mechanics_seed() -> int:
    raw = os.environ.get("DIP_MECHANICS_SEED", "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return random.SystemRandom().randrange(2 ** 31)


# ---------------------------------------------------------------------------
# MechanicsManager: one container for events + exile state, plus the engine
# adjustment-balance hook (disband exemption + build modifiers).
# ---------------------------------------------------------------------------

class MechanicsManager:
    """Owns EventManager + ExileRegistry and the adjustment-balance hook.

    The diplomacy engine calls :meth:`adjust_build_balance` (via its
    ``_adjustment_balance`` helper) in every adjustment-phase computation,
    so build/disband rules stay consistent between possible orders,
    order validation, civil-disorder handling and resolution.
    """

    def __init__(self, data: Optional[dict] = None):
        # Local imports: submodules import the switches from this module.
        from .events import EventManager
        from .exile import ExileRegistry
        from .peace_systems import PeaceSystems
        from .puppets import PuppetRegistry
        from .resources import ResourceManager
        from .satisfaction import SatisfactionState

        data = data or {}
        self.events = EventManager(data.get("events"))
        self.exile = ExileRegistry(data.get("exile"))
        self.satisfaction = SatisfactionState(data.get("satisfaction"))
        self.peace = PeaceSystems(data.get("peace"))
        self.puppets = PuppetRegistry(data.get("puppets"))
        self.resources = ResourceManager(data.get("resources"))
        self.garrisons: Optional[set[str]] = (
            {str(g).upper()[:3] for g in data["garrisons"]}
            if data.get("garrisons") is not None
            else None
        )
        self.last_completed_phase: str = str(data.get("last_completed_phase") or "")
        # Germany-Poland trigger chain: True once it has fired (persisted so
        # a resume cannot fire it twice).
        self.trigger_fired: bool = bool(data.get("trigger_fired"))
        # Focus trees (next game): focus_state shape is
        # focus_trees.new_focus_state() (per-power current/started/completed);
        # focus_grants maps power -> grant flags (focus ids + flag values,
        # see focus_trees.grant_flags); focus_events holds pending/resolved
        # annexation negotiation events (focus_trees.build_annexation_event).
        # All three are plain JSON and survive to_dict/from_dict.
        self.focus_state: dict = dict(data.get("focus_state") or {})
        self.focus_grants: dict[str, list[str]] = {
            str(k): [str(v) for v in (vals or [])]
            for k, vals in (data.get("focus_grants") or {}).items()
        }
        self.focus_events: list[dict] = [
            dict(e) for e in (data.get("focus_events") or [])
            if isinstance(e, dict)
        ]
        # Mechanics feedback (three-fixes layer 2): rejection / unmatched
        # reasons written back into a later phase's context, so a model can
        # self-correct instead of silently losing a declaration. Shape:
        # {POWER: {"phase": <recording phase>, "texts": [str, ...]}}.
        # Plain JSON; survives to_dict/from_dict and checkpoint resume.
        self.mechanics_feedback: dict[str, dict] = {
            str(k): {
                "phase": str((v or {}).get("phase") or ""),
                "texts": [str(t) for t in ((v or {}).get("texts") or [])],
            }
            for k, v in (data.get("mechanics_feedback") or {}).items()
            if isinstance(v, dict)
        }
        # Germany-Poland trigger chain, two stages (decided 2026-11-26):
        # stage 1 = first German attack on Poland (SIL -> Poland + warning);
        # stage 2 = a second attack in a later phase, and only if the Soviet
        # pays 1 gold to activate (BER -> Soviet, VIE contested).
        # trigger_fired stays True only once stage 2 has fired (old saves
        # with trigger_fired set load as stage 2, unchanged).
        try:
            self.trigger_stage: int = int(
                data.get("trigger_stage", 2 if data.get("trigger_fired") else 0)
            )
        except (TypeError, ValueError):
            self.trigger_stage = 2 if data.get("trigger_fired") else 0
        self.trigger_stage1_phase: str = str(data.get("trigger_stage1_phase") or "")
        self.rng = random.Random(_mechanics_seed() + 1)

    def to_dict(self) -> dict:
        return {
            "events": self.events.to_dict(),
            "exile": self.exile.to_dict(),
            "satisfaction": self.satisfaction.to_dict(),
            "peace": self.peace.to_dict(),
            "puppets": self.puppets.to_dict(),
            "resources": self.resources.to_dict(),
            "garrisons": sorted(self.garrisons) if self.garrisons is not None else None,
            "last_completed_phase": self.last_completed_phase,
            "trigger_fired": self.trigger_fired,
            "focus_state": {k: dict(v) if isinstance(v, dict) else v
                            for k, v in self.focus_state.items()},
            "focus_grants": {k: list(v) for k, v in self.focus_grants.items()},
            "focus_events": [dict(e) for e in self.focus_events],
            "mechanics_feedback": {
                k: {"phase": v.get("phase", ""), "texts": list(v.get("texts") or [])}
                for k, v in self.mechanics_feedback.items()
            },
            "trigger_stage": self.trigger_stage,
            "trigger_stage1_phase": self.trigger_stage1_phase,
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "MechanicsManager":
        return cls(data or {})

    # -- mechanics feedback (three-fixes layer 2) --------------------------

    def add_mechanics_feedback(self, power: str, text: str, phase: str) -> None:
        """Queue a rejection / unmatched reason for one power.

        Shown once in a later phase's context (see
        mechanics_context_for_power); an identical text is never queued
        twice for the same power.
        """
        power = str(power).upper()
        text = str(text or "").strip()
        if not text:
            return
        entry = self.mechanics_feedback.setdefault(
            power, {"phase": str(phase or ""), "texts": []}
        )
        entry["phase"] = str(phase or "")
        if text not in entry["texts"]:
            entry["texts"].append(text)

    def take_mechanics_feedback(self, power: str, current_phase: str) -> list[str]:
        """Return queued feedback recorded in an earlier phase.

        Consumes the entry so each reason is shown once. Returns [] when
        nothing is queued, or when it was recorded in this same phase
        (it belongs to a later phase's context).
        """
        power = str(power).upper()
        entry = self.mechanics_feedback.get(power)
        if not entry:
            return []
        if _trigger_phase_key(str(current_phase or "")) <= _trigger_phase_key(
            str(entry.get("phase") or "")
        ):
            return []
        texts = list(entry.get("texts") or [])
        self.mechanics_feedback.pop(power, None)
        return texts

    def drop_mechanics_feedback(self, power: str, needle: str) -> None:
        """Remove queued feedback texts containing ``needle``.

        Used when the situation the feedback describes has since been
        resolved (e.g. a treaty forms after an "unmatched offer" note
        was queued but before it was shown).
        """
        power = str(power).upper()
        entry = self.mechanics_feedback.get(power)
        if not entry:
            return
        entry["texts"] = [t for t in (entry.get("texts") or []) if needle not in t]
        if not entry["texts"]:
            self.mechanics_feedback.pop(power, None)

    # -- engine hook ------------------------------------------------------

    def adjust_build_balance(self, game: Any, power_name: str, balance: int) -> int:
        """Adjust an adjustment-phase balance (centers - units, card-adjusted).

        Positive = builds allowed, negative = disbands required. Applies, in
        order: exile disband exemption, USA arsenal bonus, time-bounded
        production bonuses, resource build bonus, satisfaction modifier,
        puppet bonus, reserve spending, famine build ban, minor build cap,
        exile-funding cost.
        Only active during adjustment phases. Pure query: called repeatedly
        by the engine, so it must never mutate state (reserve spending is
        fixed at winter start by ReserveBank.begin_winter; the resource
        bonus is fixed at winter start by ResourceManager.begin_winter).
        """
        if getattr(game, "phase_type", None) != "A":
            return balance
        year = phase_year(current_phase_of(game))
        if year is None:
            return balance

        if exile_enabled() and self.exile.is_exiled(power_name):
            # Restoration armies are never force-disbanded.
            balance = max(0, balance)
        if passives_enabled() and power_name == "USA" and year >= 1941:
            # 民主兵工厂: one extra build each winter; the same +1 also
            # exempts the overbuilt unit from forced disband next winter.
            balance += 1
        if passives_enabled() and not focus_trees_enabled() and production_bonus_active(power_name, year):
            # Annual production bonus: one extra build each winter inside
            # the window; the same +1 also exempts the overbuilt unit from
            # forced disband while active. Skipped when the focus-tree
            # switch is on: the same bonuses then come only from completed
            # focuses (focus_grants), via focus_build_bonus() below.
            balance += 1
        # Resource economy: this winter's fixed conversion bonus (pure
        # query; fixed by ResourceManager.begin_winter before any balance
        # snapshot). Inserted after the annual bonus, before the
        # satisfaction modifier, so low satisfaction still taxes builds
        # bought with resources; famine and the minor cap below still
        # apply to them afterwards.
        resources = getattr(self, "resources", None)
        if resources is not None:
            balance += resources.build_bonus(power_name)
        if focus_trees_enabled():
            # Focus-tree build bonus (next game): pure query, parallel to
            # the annual bonus above (e.g. 乌拉尔军工 / 施佩尔 +1, 大清洗
            # -1 while its window runs). Reads focus_grants only.
            balance += self.focus_build_bonus(power_name, year)
        if satisfaction_enabled():
            balance += self.satisfaction.build_modifier(power_name)
        if puppets_enabled():
            from .puppets import MAX_PUPPETS_PER_OVERLORD

            balance += min(MAX_PUPPETS_PER_OVERLORD, len(self.puppets.puppets_of(power_name)))
        if peace_systems_enabled():
            balance += self.peace.reserves.spend_bonus(power_name)
        if events_enabled():
            famine_target = self.events.famine_target_for_year(year)
            if famine_target == power_name:
                balance = min(0, balance)
        if power_name in MINOR_POWERS or power_name in RESERVE_POWERS:
            # Minor powers build at most 1 unit per even-year winter.
            if balance > 0:
                balance = 1 if year % 2 == 0 else 0
        if exile_enabled() and power_name in self.exile.winter_funding and balance > 0:
            # Funding a restoration army costs the host one build.
            balance -= 1
        return balance

    # -- focus trees (next game, NEXT_RUN_PROPOSAL.md §1) ----------------

    def focus_build_bonus(self, power_name: str, year: Optional[int]) -> int:
        """Winter build bonus from completed focuses (pure query).

        Sums the live winter-scoped build_bonus effects of ``power_name``'s
        completed focuses in ``year`` (e.g. 乌拉尔军工 +1, 施佩尔 +1,
        闪电战学说 +1, 大清洗 -1). The purge debuff is suppressed once
        purge_lifted is granted (focus_trees.active_effects handles that).
        Returns 0 when the switch is off or nothing is live.
        """
        if not focus_trees_enabled() or year is None:
            return 0
        from .focus_trees import active_effects

        entry = (self.focus_state or {}).get(str(power_name).upper()) or {}
        total = 0
        for effect in active_effects(
            power_name, entry.get("completed") or [], int(year)
        ):
            if effect.get("type") == "build_bonus" and effect.get("season") == "winter":
                total += int(effect.get("value") or 0)
        return total

    def focus_attack_strength(self, game: Any, unit: str) -> int:
        """Attack-strength modifier from completed focuses (engine hook).

        Called by the engine's _strengths() for every unit, next to
        joint_attack_bonus; returns 0 unless the unit is moving, the
        switch is on, and the owner has a live attack_strength effect
        (e.g. Soviet purge -1 in 1937-38, lifted by 恢复军官团 or by
        entering 1939). Pure query: no state changes.
        """
        if not focus_trees_enabled():
            return 0
        year = phase_year(current_phase_of(game))
        if year is None:
            return 0
        if _engine_move_destination(str((getattr(game, "command", None) or {}).get(unit, ""))) is None:
            return 0
        owner = next(
            (name for name, p in (getattr(game, "powers", {}) or {}).items()
             if unit in (getattr(p, "units", None) or [])),
            None,
        )
        if owner is None:
            return 0
        from .focus_trees import active_effects

        entry = (self.focus_state or {}).get(owner) or {}
        total = 0
        for effect in active_effects(owner, entry.get("completed") or [], year):
            if effect.get("type") == "attack_strength":
                total += int(effect.get("value") or 0)
        return total

    def complete_focuses(self, game: Any, phase: str) -> list[dict]:
        """Complete due focuses at the start of a movement phase.

        Called once per movement phase from lm_game's phase-start block
        (before negotiations, so the completion is known during talks).
        A focus started in movement phase P completes when the current
        movement-phase ordinal is >= ordinal(P) + 2 (same season next
        year). On completion: the focus moves to ``completed`` and its
        grants are written to focus_grants (the durable record winter
        settlement reads); one-off satisfaction effects apply through
        satisfaction.adjust; negotiation_event effects build an annexation
        event in focus_events; the completion is announced (visible in
        the phase summary / war report). Returns one report dict per
        focus completed this phase. No-op when the switch is off.
        """
        if not focus_trees_enabled() or not is_movement_phase(phase):
            return []
        from .focus_trees import (
            build_annexation_event,
            complete_focus,
            get_focus,
            grant_flags,
        )

        completed_now: list[dict] = []
        for power in sorted(list((self.focus_state or {}).keys())):
            entry = self.focus_state.get(power) or {}
            current = entry.get("current")
            if not current:
                continue
            focus = get_focus(power, str(current).lower())
            name = focus["name"] if focus else str(current)
            effects = complete_focus(self.focus_state, power, phase)
            if not effects:
                continue
            completed = (self.focus_state.get(power) or {}).get("completed") or []
            self.focus_grants[power] = grant_flags(power, completed)
            for effect in effects:
                if effect.get("type") == "satisfaction":
                    if satisfaction_enabled():
                        self.satisfaction.adjust(
                            power, int(effect.get("value") or 0),
                            f"国策「{name}」完成",
                        )
                elif effect.get("type") == "negotiation_event":
                    target = str(effect.get("target") or "").upper()
                    focus_id = str(effect.get("value") or "")
                    if target and not any(
                        isinstance(e, dict) and e.get("focus_id") == focus_id
                        and e.get("status") in (
                            "pending", "awaiting_guarantees", "guaranteed",
                            "awaiting_choice")
                        for e in self.focus_events
                    ):
                        event = build_annexation_event(power, target, phase)
                        self.focus_events.append(event)
                        self.satisfaction.announce(
                            phase,
                            f"【国策·合并谈判】{power} 完成国策「{name}」：要求与 {target} "
                            "谈判合并，"
                            f"{target} 可在日记里回复接受、拒绝或找英法担保。",
                        )
            self.satisfaction.announce(phase, f"【国策】{power} 完成国策「{name}」。")
            logger.info("[国策] %s 完成国策 %s（%s）", power, current, phase)
            completed_now.append(
                {"power": power, "focus_id": str(current).lower(),
                 "name": name, "phase": phase, "effects": effects}
            )
        return completed_now

    # -- treaty joint-attack strength (engine _strengths hook) -----------

    def joint_attack_bonus(self, game: Any, unit: str) -> int:
        """+1 strength when a treaty partner attacks the same province.

        Called by the engine's _strengths() for every unit; returns 0 unless
        the unit is moving, the year is >= 1939, and a treaty partner's unit
        is moving to the same destination. Pure query: no state changes.
        """
        if not peace_systems_enabled():
            return 0
        year = phase_year(current_phase_of(game))
        if year is None or year < 1939:
            return 0
        command = getattr(game, "command", None) or {}
        order = command.get(unit)
        if not order:
            return 0
        dest = _engine_move_destination(str(order))
        if dest is None:
            return 0
        owner = next((name for name, p in game.powers.items() if unit in p.units), None)
        if owner is None:
            return 0
        partners = set(self.peace.treaties.partners_of(owner))
        if not partners:
            return 0
        for other_unit, other_order in command.items():
            if other_unit == unit:
                continue
            if _engine_move_destination(str(other_order)) != dest:
                continue
            other_owner = next(
                (name for name, p in game.powers.items() if other_unit in p.units), None
            )
            if other_owner in partners:
                return 1
        return 0

    # -- minor home garrisons ----------------------------------------------

    def garrisoned_provinces(self, game: Any) -> set[str]:
        """Minor home supply centers never yet occupied (1-point garrisons)."""
        if self.garrisons is None:
            homes: set[str] = set()
            for minor in MINOR_POWERS:
                if minor in game.powers:
                    homes.update(home_centers_of(game, minor))
            self.garrisons = homes
        return set(self.garrisons)

    def ungarrison_occupied(self, game: Any) -> set[str]:
        """Drop the garrison once any unit occupies the province."""
        garrisoned = self.garrisoned_provinces(game)
        occupied = {unit_loc(u) for p in game.powers.values() for u in p.units}
        lost = garrisoned & occupied
        if lost:
            self.garrisons = garrisoned - lost
            for prov in sorted(lost):
                logger.info("[驻军] %s 已有部队进驻，驻军防御取消", prov)
        return lost


def get_mechanics_manager(game: Any) -> MechanicsManager:
    manager = getattr(game, "mechanics_manager", None)
    if manager is None:
        manager = MechanicsManager()
        game.mechanics_manager = manager
        # Seed the exile registry's view of pre-existing eliminations so a
        # resumed game does not resurrect long-dead powers as asylum seekers.
        manager.exile.seed_processed(game)
    return manager


# ---------------------------------------------------------------------------
# Per-power context blocks (called from build_context_prompt).
# ---------------------------------------------------------------------------

def mechanics_context_for_power(
    game: Any,
    game_history: Any,
    power_name: str,
    agent_relationships: Optional[dict],
    phase: str,
) -> str:
    """Compose the mechanics blocks visible to one power this phase.

    Short by design (Grok timeouts); never contains ``Reasoning:`` wording.
    """
    manager = getattr(game, "mechanics_manager", None)
    if manager is None:
        return ""
    blocks: list[str] = []
    if passives_enabled() and not focus_trees_enabled():
        # Broadcast to every power: the facts are public (builds are visible
        # on the board anyway); the 1944 expiry is stated only in each
        # power's own system prompt. Suppressed when the focus-tree switch
        # is on: the same bonuses are then earned via focuses, not by year.
        year = phase_year(phase)
        for notice in production_bonus_notices(year):
            blocks.append(notice)
    if events_enabled():
        block = manager.events.context_block_for_power(game, power_name, agent_relationships or {}, phase)
        if block:
            blocks.append(block)
    if passives_enabled() and power_name == "BRITAIN":
        from .passives import diplomacy_brief

        brief = diplomacy_brief(game_history, phase)
        if brief:
            blocks.append(brief)
    if exile_enabled():
        block = manager.exile.context_block_for_power(game, power_name, phase)
        if block:
            blocks.append(block)
    if peace_systems_enabled():
        block = manager.peace.context_block_for_power(game, power_name, phase)
        if block:
            blocks.append(block)
    if puppets_enabled():
        block = manager.puppets.context_block_for_power(game, power_name, phase)
        if block:
            blocks.append(block)
    resources = getattr(manager, "resources", None)
    if resources is not None:
        # Own exact stock only: other powers never see this block (each
        # power's context is built separately). Public tiers go to the
        # narrative summary instead (resources.narrative_tier_text).
        blocks.append(resources.own_stock_text(power_name))
    try:
        from .focus_trees import focus_context_for_power

        focus_block = focus_context_for_power(manager, power_name, phase)
        if focus_block:
            blocks.append(focus_block)
    except Exception:
        pass
    if satisfaction_enabled():
        # Symptom language only: numbers and tiers never enter prompts.
        if manager.satisfaction.hold_only(power_name) and is_movement_phase(phase):
            blocks.append("【国内动态】国内动荡不安，本阶段你的部队只能驻守或支援，无法移动。")
        if is_adjustment_phase(phase):
            mod = manager.satisfaction.build_modifier(power_name)
            if mod > 0:
                blocks.append("【国内动态】国内军工全力开工，本冬季可多建造一支单位。")
            elif mod < 0:
                blocks.append("【国内动态】国内动荡，本冬季建造名额减少一支。")
    # Three-fixes layer 2: reasons a previous declaration did not take
    # effect (focus rejected, treaty unmatched, transfer short of stock
    # or route-blocked). Shown once, in a later phase than the one that
    # recorded it, so the model can self-correct.
    try:
        feedback = manager.take_mechanics_feedback(power_name, phase)
    except Exception:
        feedback = []
    if feedback:
        lines = ["【上阶段反馈】你之前申报的机制事项有未生效的，请据此调整："]
        lines.extend(f"- {text}" for text in feedback)
        blocks.append("\n".join(lines))
    last = getattr(manager, "last_completed_phase", "")
    if last:
        for registry in (
            manager.satisfaction,
            manager.peace.treaties,
            manager.peace.grievances,
            manager.peace.parades,
            manager.puppets,
        ):
            texts = getattr(registry, "announcements", {}).get(last, [])
            blocks.extend(texts)
    return "\n\n".join(blocks)
