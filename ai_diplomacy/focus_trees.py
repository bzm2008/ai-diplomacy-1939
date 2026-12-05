"""Focus trees for the next game (国策树, NEXT_RUN_PROPOSAL.md §1).

Data + pure logic, plus the wiring entry points added in the second
wave (``record_focus_fields`` / ``focus_diary_instructions`` /
``focus_context_for_power``), which mechanics.py / agent.py / lm_game.py
call. The core data/logic never touches the engine, the main loop, or
any LLM; effects are applied through mechanics.py / satisfaction.py /
cards.py.

Rules (final, per proposal §1):
- One focus line per power, 3-4 focuses each (Soviet has 5, Germany has
  6 including the two annexation branches); each focus takes 1 year
  (2 movement phases) to complete; only one focus at a time per power.
- Starting a focus costs 1 production point. The caller deducts it;
  this module only exposes FOCUS_COST and validates the stock.
- Existing annual bonuses (mechanics.py PRODUCTION_BONUSES) are wired
  into the trees instead of dropping out of the sky; the card system
  stays untouched.

State shapes (field names fixed for wiring):
    focus_state = {"GERMANY": {"current": "rhineland",
                                "started_phase": "S1937M",
                                "completed": []}, ...}
    focus_grants = {"SOVIET": ["five_year_plan"], ...}
``focus_grants`` holds durable flags of completed focuses and is written
into ``mechanics_state`` by the wiring; use grant_flags() to derive it
from a power's completed list. A grant entry is either a completed focus
id (e.g. "five_year_plan") or a flag value from one of its effects
(e.g. "purge_lifted").

Effect types (only these): build_bonus, production_bonus, gold_bonus,
satisfaction, attack_strength, flag, negotiation_event. Every effect
carries its year window ("years": (first, last), or None for a one-off
effect applied at completion) and, for winter-scoped bonuses,
"season": "winter".

Completion rule: a focus started in movement phase P completes when the
movement-phase ordinal of the current phase is >= ordinal(P) + 2, i.e.
the same season one year later (S1937M -> S1938M, F1937M -> F1938M).
complete_focus() called earlier returns [] and changes nothing.

Two judgement calls, flagged for the coordinator:
- "闪电战学说": the proposal calls it an existing annual bonus, but in
  code there is no blitzkrieg entry in mechanics.py PRODUCTION_BONUSES;
  it exists as the once-per-game card de_blitz (+1 build). Decided
  2026-11-21: the focus is an attack bonus, attack_strength +1 in
  1940-41 (the engine hook already exists and is used by four other
  focuses); the de_blitz card is unchanged, once per game.
- "柏林战役": available_from is 1944 (not 1945). A focus started in
  spring 1945 could never complete inside the game (it needs the same
  season next year), so the 1945 effect is only reachable if the focus
  is started in 1944, right after 乌拉尔军工 completes.
- Satisfaction deltas from annexation outcomes are *recorded* in the
  event record / result dict, never applied here: the wiring applies
  them through satisfaction.py. Likewise the guarantee-breach penalty
  (-5 to the guarantor) is reported by check_guarantee_breach(); the
  caller applies it when it detects the attack.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Optional

from .mechanics import parse_phase, remove_unit

logger = logging.getLogger(__name__)

# One focus costs 1 production point (proposal §4). The caller deducts;
# this module only validates that the stock covers it.
FOCUS_COST = 1
# A focus takes 1 year = 2 movement phases.
FOCUS_DURATION_MOVEMENT_PHASES = 2

EFFECT_TYPES = {
    "build_bonus",
    "production_bonus",
    "gold_bonus",
    "satisfaction",
    "attack_strength",
    "flag",
    "negotiation_event",
}

_SEASON_RANK = {"S": 0, "F": 1, "W": 2}

# Annexation branches: target power -> focus id.
ANNEXATION_TARGETS = {
    "AUSTRIA": "annex_austria",
    "CZECHOSLOVAKIA": "sudetenland",
}
ANNEXATION_FOCUS_BY_TARGET = dict(ANNEXATION_TARGETS)
ANNEXATION_TARGET_BY_FOCUS = {v: k for k, v in ANNEXATION_TARGETS.items()}
# Guarantors the target may appeal to (proposal §1: Britain and France).
ANNEXATION_GUARANTORS = ("BRITAIN", "FRANCE")
# Satisfaction penalty on a guarantor when the initiator attacks the
# guaranteed target (reported, not applied, by check_guarantee_breach).
GUARANTEE_BREACH_SATISFACTION_PENALTY = -5


def _fx(effect_type: str, value: Any, years: Optional[tuple] = None,
        text: str = "", **extra: Any) -> dict:
    effect: dict[str, Any] = {"type": effect_type, "value": value,
                              "years": years, "text": text}
    effect.update(extra)
    return effect


# ---------------------------------------------------------------------------
# Focus trees. Each focus: id, Chinese name, one-sentence description,
# "years" (historical/effect window), "available_from" (year, season) for
# the earliest start, "requires" (focus ids that must be completed first),
# "prereq" (extra gate, evaluated by _prereq_met), "effects".
# ---------------------------------------------------------------------------

FOCUS_TREES: dict[str, dict] = {
    "SOVIET": {"line_name": "苏联线", "focuses": [
        {
            "id": "purge", "name": "大清洗",
            "description": "1937–38 年清洗红军指挥层：进攻力量 −1，冬季建造 −1；1939 年起解除。",
            "years": (1937, 1938), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("attack_strength", -1, (1937, 1938), "1937–38 年进攻力量 −1"),
                _fx("build_bonus", -1, (1937, 1938), "1937–38 年冬季建造 −1", season="winter"),
            ],
        },
        {
            "id": "restore_officer_corps", "name": "恢复军官团",
            "description": "1939–40 年恢复军官团：解除大清洗 debuff，满意度 +5。",
            "years": (1939, 1940), "available_from": (1939, "S"),
            "requires": ["purge"], "prereq": None,
            "effects": [
                _fx("flag", "purge_lifted", None, "大清洗 debuff 解除"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "five_year_plan", "name": "五年计划",
            "description": "1941–42 年五年计划：每冬 +1 生产力。",
            "years": (1941, 1942), "available_from": (1941, "S"),
            "requires": ["restore_officer_corps"], "prereq": None,
            "effects": [
                _fx("production_bonus", 1, (1941, 1942), "1941–42 年每冬 +1 生产力", season="winter"),
            ],
        },
        {
            "id": "ural_industry", "name": "乌拉尔军工",
            "description": "1943–44 年乌拉尔军工（已有加成接入）：每冬 +1 建造。",
            "years": (1943, 1944), "available_from": (1943, "S"),
            "requires": ["five_year_plan"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1943, 1944), "1943–44 年每冬 +1 建造", season="winter"),
            ],
        },
        {
            "id": "berlin_offensive", "name": "柏林战役",
            "description": "1945 年柏林战役（已有加成接入）：每冬 +1 建造。须 1944 年点下，1945 年春完成方能生效。",
            "years": (1945, 1945), "available_from": (1944, "S"),
            "requires": ["ural_industry"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1945, 1945), "1945 年每冬 +1 建造", season="winter"),
            ],
        },
    ]},
    "GERMANY": {"line_name": "德国线", "focuses": [
        {
            "id": "rhineland", "name": "莱茵兰",
            "description": "重整莱茵兰军备，国内士气提振，满意度 +5。",
            "years": (1937, 1937), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "rhineland_remilitarized", None, "莱茵兰已重整军备"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "total_war", "name": "总体战",
            "description": "1939 年总体战动员（已有加成接入）：今年冬季多建造一支。",
            "years": (1939, 1939), "available_from": (1939, "S"),
            "requires": ["rhineland"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1939, 1939), "1939 年冬季 +1 建造", season="winter"),
            ],
        },
        {
            "id": "blitzkrieg", "name": "闪电战学说",
            "description": "1940–41 年闪电战学说：进攻力量 +1（装甲突击，进攻时力量 +1）。",
            "years": (1940, 1941), "available_from": (1940, "S"),
            "requires": ["total_war"], "prereq": None,
            "effects": [
                _fx("attack_strength", 1, (1940, 1941), "1940–41 年进攻力量 +1"),
            ],
        },
        {
            "id": "speer", "name": "施佩尔",
            "description": "1942–44 年施佩尔奇迹（已有加成接入）：每冬 +1 建造。",
            "years": (1942, 1944), "available_from": (1942, "S"),
            "requires": ["blitzkrieg"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1942, 1944), "1942–44 年每冬 +1 建造", season="winter"),
            ],
        },
        {
            "id": "annex_austria", "name": "合并奥地利",
            "description": "1938 年起可用（前置：德国陆军 ≥5 支）：完成后触发与奥地利的合并谈判事件，不自动给地。",
            "years": (1938, 1945), "available_from": (1938, "S"),
            "requires": [], "prereq": {"min_german_army": 5},
            "effects": [
                _fx("negotiation_event", "annex_austria", None,
                    "完成后触发与奥地利的合并谈判事件（不自动给地）", target="AUSTRIA"),
            ],
        },
        {
            "id": "sudetenland", "name": "索取苏台德",
            "description": "1938 年秋起可用（前置：已完成合并奥地利，或进入 1939 年）：完成后触发与捷克斯洛伐克的谈判事件，不自动给地。",
            "years": (1938, 1945), "available_from": (1938, "F"),
            "requires": [],
            "prereq": {"any": [{"completed": "annex_austria"}, {"year_gte": 1939}]},
            "effects": [
                _fx("negotiation_event", "sudetenland", None,
                    "完成后触发与捷克斯洛伐克的谈判事件（不自动给地）", target="CZECHOSLOVAKIA"),
            ],
        },
    ]},
    "BRITAIN": {"line_name": "英国线", "focuses": [
        {
            "id": "appeasement", "name": "绥靖",
            "description": "绥靖政策：短期内国内满意，满意度 +5。",
            "years": (1937, 1938), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "appeasement", None, "绥靖政策"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "dunkirk", "name": "敦刻尔克",
            "description": "1940 年敦刻尔克精神（已有加成接入）：今年冬季多建造一支。",
            "years": (1940, 1940), "available_from": (1940, "S"),
            "requires": ["appeasement"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1940, 1940), "1940 年冬季 +1 建造", season="winter"),
            ],
        },
        {
            "id": "atlantic_victory", "name": "大西洋胜利",
            "description": "1943–44 年大西洋胜利（已有加成接入）：每冬 +1 建造。",
            "years": (1943, 1944), "available_from": (1943, "S"),
            "requires": ["dunkirk"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1943, 1944), "1943–44 年每冬 +1 建造", season="winter"),
            ],
        },
        {
            "id": "imperial_preference", "name": "帝国特惠制",
            "description": "1945 年帝国特惠制：每冬 +1 黄金。",
            "years": (1945, 1945), "available_from": (1945, "S"),
            "requires": ["atlantic_victory"], "prereq": None,
            "effects": [
                _fx("gold_bonus", 1, (1945, 1945), "1945 年每冬 +1 黄金", season="winter"),
            ],
        },
    ]},
    "USA": {"line_name": "美国线", "focuses": [
        {
            "id": "isolationism", "name": "孤立主义",
            "description": "1937–40 年孤立主义：不得进攻欧洲大国（沿用现有规则），1941 年起解除。",
            "years": (1937, 1940), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "isolationism", (1937, 1940), "1937–40 年孤立主义：不得进攻欧洲大国"),
            ],
        },
        {
            "id": "lend_lease", "name": "租借法案",
            "description": "1941 年租借法案（已有加成接入）：今年冬季多建造一支。",
            "years": (1941, 1941), "available_from": (1941, "S"),
            "requires": ["isolationism"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1941, 1941), "1941 年冬季 +1 建造", season="winter"),
            ],
        },
        {
            "id": "manhattan", "name": "曼哈顿计划",
            "description": "曼哈顿计划：解锁核研发线（卡牌门槛按比例改为 26 中心）。",
            "years": (1942, 1945), "available_from": (1942, "S"),
            "requires": ["lend_lease"], "prereq": None,
            "effects": [
                _fx("flag", "manhattan_project", (1942, 1945), "曼哈顿计划进行中：解锁核研发线"),
            ],
        },
    ]},
    "FRANCE": {"line_name": "法国线", "focuses": [
        {
            "id": "maginot", "name": "马奇诺",
            "description": "马奇诺防线：本土防御信心提振，满意度 +5（防线本身的防御加成由接线层实现）。",
            "years": (1937, 1939), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "maginot_line", (1937, 1939), "马奇诺防线"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "saar_offensive", "name": "萨尔攻势",
            "description": "1939 年萨尔攻势：当年进攻力量 +1。",
            "years": (1939, 1939), "available_from": (1939, "S"),
            "requires": ["maginot"], "prereq": None,
            "effects": [
                _fx("attack_strength", 1, (1939, 1939), "1939 年进攻力量 +1"),
            ],
        },
        {
            "id": "resistance", "name": "抵抗运动",
            "description": "1944 年抵抗运动（已有加成接入）：今年冬季多建造一支。",
            "years": (1944, 1944), "available_from": (1944, "S"),
            "requires": ["saar_offensive"], "prereq": None,
            "effects": [
                _fx("build_bonus", 1, (1944, 1944), "1944 年冬季 +1 建造", season="winter"),
            ],
        },
    ]},
    "ITALY": {"line_name": "意大利线", "focuses": [
        {
            "id": "mediterranean_sea_power", "name": "地中海制海权",
            "description": "地中海制海权：1937–39 年进攻力量 +1。",
            "years": (1937, 1939), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("attack_strength", 1, (1937, 1939), "1937–39 年进攻力量 +1"),
            ],
        },
        {
            "id": "steel_pact", "name": "钢铁条约",
            "description": "钢铁条约：向德国发出同盟邀约（意方可接受/拒绝）；缔约后双方满意度 +5（接受与否由条约接线处理）。",
            "years": (1939, 1940), "available_from": (1939, "S"),
            "requires": ["mediterranean_sea_power"], "prereq": None,
            "effects": [
                _fx("flag", "steel_pact_offer", None, "已向德国发出钢铁条约邀约"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "north_africa", "name": "北非开发",
            "description": "北非开发：1941–44 年每冬 +1 生产力。",
            "years": (1941, 1944), "available_from": (1941, "S"),
            "requires": ["steel_pact"], "prereq": None,
            "effects": [
                _fx("production_bonus", 1, (1941, 1944), "1941–44 年每冬 +1 生产力", season="winter"),
            ],
        },
    ]},
    "POLAND": {"line_name": "波兰线", "focuses": [
        {
            "id": "exile_vanguard", "name": "流亡先锋",
            "description": "流亡先锋（已有被动接入）：战败后可组建流亡政府。",
            "years": (1937, 1945), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "exile_vanguard", (1937, 1945), "流亡先锋：战败后可组建流亡政府"),
            ],
        },
        {
            "id": "hel_fortress", "name": "海尔要塞",
            "description": "海尔要塞：波兰沿海据点死守，满意度 +5（要塞防御加成由接线层实现）。",
            "years": (1939, 1940), "available_from": (1939, "S"),
            "requires": ["exile_vanguard"], "prereq": None,
            "effects": [
                _fx("flag", "hel_fortress", (1939, 1940), "海尔要塞"),
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "last_stand", "name": "殊死防守",
            "description": "殊死防守：1941 年起进攻力量 +1（背水一战）。",
            "years": (1941, 1945), "available_from": (1941, "S"),
            "requires": ["hel_fortress"], "prereq": None,
            "effects": [
                _fx("attack_strength", 1, (1941, 1945), "1941 年起进攻力量 +1"),
            ],
        },
    ]},
    "SPAIN": {"line_name": "西班牙线", "focuses": [
        {
            "id": "non_intervention", "name": "置身事外",
            "description": "置身事外（已有被动接入）：中立姿态，免于早期卷入。",
            "years": (1937, 1939), "available_from": (1937, "S"),
            "requires": [], "prereq": None,
            "effects": [
                _fx("flag", "non_intervention", (1937, 1939), "置身事外：中立姿态"),
            ],
        },
        {
            "id": "wait_and_see", "name": "观望",
            "description": "观望局势：满意度 +5。",
            "years": (1940, 1942), "available_from": (1940, "S"),
            "requires": ["non_intervention"], "prereq": None,
            "effects": [
                _fx("satisfaction", 5, None, "满意度 +5（完成时一次性）", once=True),
            ],
        },
        {
            "id": "opportunist", "name": "见风使舵",
            "description": "见风使舵：两边做生意，1943 年起每冬 +1 黄金。",
            "years": (1943, 1945), "available_from": (1943, "S"),
            "requires": ["wait_and_see"], "prereq": None,
            "effects": [
                _fx("gold_bonus", 1, (1943, 1945), "1943 年起每冬 +1 黄金", season="winter"),
            ],
        },
    ]},
}

_FOCUS_INDEX: dict[tuple[str, str], dict] = {}
for _power, _line in FOCUS_TREES.items():
    for _focus in _line["focuses"]:
        _FOCUS_INDEX[(_power, _focus["id"])] = _focus


def _validate_trees() -> None:
    for power, line in FOCUS_TREES.items():
        ids = {focus["id"] for focus in line["focuses"]}
        for focus in line["focuses"]:
            for effect in focus.get("effects", []):
                if effect.get("type") not in EFFECT_TYPES:
                    raise ValueError(
                        f"bad effect type {effect.get('type')!r} in {power}/{focus['id']}")
            for req in focus.get("requires", []):
                if req not in ids:
                    raise ValueError(
                        f"unknown requires {req!r} in {power}/{focus['id']}")
            for effect in focus.get("effects", []):
                if effect.get("type") == "negotiation_event":
                    if effect.get("target") not in ANNEXATION_TARGETS:
                        raise ValueError(
                            f"bad negotiation target {effect.get('target')!r} "
                            f"in {power}/{focus['id']}")


_validate_trees()


# ---------------------------------------------------------------------------
# Lookups and state helpers
# ---------------------------------------------------------------------------

def new_focus_state() -> dict:
    """Empty focus_state (field names fixed for wiring)."""
    return {}


def get_focus(power: str, focus_id: str) -> Optional[dict]:
    """Deep copy of one focus record, or None for an unknown power/id."""
    focus = _FOCUS_INDEX.get((str(power).upper(), str(focus_id).lower()))
    return copy.deepcopy(focus) if focus is not None else None


def _completed_of(state: Optional[dict], power: str) -> list[str]:
    entry = (state or {}).get(str(power).upper())
    if not isinstance(entry, dict):
        return []
    completed = entry.get("completed") or []
    return [str(c).lower() for c in completed if isinstance(c, str)]


def _entry(state: dict, power: str) -> tuple[str, dict]:
    """Normalise (creating if needed) one power's entry in focus_state."""
    power = str(power).upper()
    entry = state.setdefault(power, {})
    if not isinstance(entry, dict):
        raise ValueError(f"focus_state entry for {power} is not a dict")
    entry.setdefault("current", None)
    entry.setdefault("started_phase", None)
    completed = entry.setdefault("completed", [])
    if not isinstance(completed, list):
        raise ValueError(f"focus_state completed list for {power} is not a list")
    return power, entry


def _phase_rank(phase: str) -> Optional[tuple[int, int]]:
    """(year, season rank) for availability checks (S=0, F=1, W=2)."""
    parsed = parse_phase(phase)
    if parsed is None:
        return None
    season, year, _kind = parsed
    return year, _SEASON_RANK[season]


def _movement_ordinal(phase: str) -> Optional[int]:
    """Ordinal of a phase on the movement-phase timeline.

    S=0, F/W=1 within a year (winter follows the fall movement phase;
    retreats share their season's ordinal). A focus started in S1937M
    (ordinal 0) completes at S1938M (ordinal 2).
    """
    parsed = parse_phase(phase)
    if parsed is None:
        return None
    season, year, _kind = parsed
    return 2 * year + (0 if season == "S" else 1)


# ---------------------------------------------------------------------------
# Prerequisites. game_facts carries the inputs a prereq needs, e.g.
# {"german_army_count": 5, "phase": "F1938M"} (german_army_count = number
# of German land units, "A ..." units of GERMANY; "german_land_units"
# is accepted as an alias). A prereq that cannot be verified from the
# facts given fails closed: the focus is not startable / not listed.
# Supported prereq keys: min_german_army, completed, year_gte, any, all.
# ---------------------------------------------------------------------------

def _prereq_met(prereq: Optional[dict], power: str, state: Optional[dict],
                year: Optional[int], game_facts: Optional[dict]) -> tuple[bool, str]:
    if not prereq:
        return True, ""
    facts = game_facts or {}
    if "any" in prereq:
        reasons = []
        for sub in prereq["any"]:
            ok, reason = _prereq_met(sub, power, state, year, facts)
            if ok:
                return True, ""
            reasons.append(reason)
        return False, "none satisfied: " + "; ".join(reasons)
    if "all" in prereq:
        for sub in prereq["all"]:
            ok, reason = _prereq_met(sub, power, state, year, facts)
            if not ok:
                return False, reason
        return True, ""
    if "min_german_army" in prereq:
        count = None
        for key in ("german_army_count", "german_land_units"):
            if key in facts and facts[key] is not None:
                count = facts[key]
                break
        if count is None:
            return False, "missing game fact: german_army_count"
        try:
            have = int(count)
        except (TypeError, ValueError):
            return False, f"bad game fact: german_army_count={count!r}"
        needed = int(prereq["min_german_army"])
        if have < needed:
            return False, f"german army {have} < {needed}"
        return True, ""
    if "completed" in prereq:
        wanted = prereq["completed"]
        wanted = [wanted] if isinstance(wanted, str) else list(wanted)
        completed = _completed_of(state, power)
        missing = [w for w in wanted if str(w).lower() not in completed]
        if missing:
            return False, "not completed: " + ",".join(missing)
        return True, ""
    if "year_gte" in prereq:
        if year is None or int(year) < int(prereq["year_gte"]):
            return False, f"year {year} < {prereq['year_gte']}"
        return True, ""
    return False, f"unknown prereq: {sorted(prereq)}"


# ---------------------------------------------------------------------------
# Start / complete / list
# ---------------------------------------------------------------------------

def available_focuses(power: str, state: Optional[dict], year: int,
                      game_facts: Optional[dict] = None) -> list[dict]:
    """Focuses ``power`` may start now (deep copies).

    Excludes completed and currently-running focuses; enforces chain
    order (``requires``), the earliest start (``available_from``) and
    prereq gates. Season-gated focuses (e.g. sudetenland, autumn 1938)
    need the current phase in ``game_facts["phase"]``; without it the
    season is assumed to be spring (start of the year). The
    one-focus-at-a-time rule is enforced by start_focus(), not here.
    """
    power = str(power).upper()
    line = FOCUS_TREES.get(power)
    if line is None:
        return []
    facts = dict(game_facts or {})
    season = "S"
    phase = facts.get("phase")
    if phase:
        parsed = parse_phase(phase)
        if parsed:
            season = parsed[0]
    rank = (int(year), _SEASON_RANK.get(season, 0))
    completed = _completed_of(state, power)
    current = ((state or {}).get(power) or {}).get("current")
    out = []
    for focus in line["focuses"]:
        focus_id = focus["id"]
        if focus_id in completed or focus_id == current:
            continue
        if any(req not in completed for req in focus.get("requires", [])):
            continue
        available_from = focus.get("available_from")
        if available_from is not None:
            af_year, af_season = available_from
            if rank < (int(af_year), _SEASON_RANK[af_season]):
                continue
        ok, _reason = _prereq_met(focus.get("prereq"), power, state, int(year), facts)
        if not ok:
            continue
        out.append(copy.deepcopy(focus))
    return out


def start_focus(state: dict, power: str, focus_id: str, phase: str,
                stock: Optional[int], game_facts: Optional[dict] = None) -> tuple[bool, str]:
    """Start a focus. Returns (ok, reason); reason is "ok" on success.

    Checks, in order: known focus, not already completed, no other focus
    currently running (one at a time), chain ``requires`` met, earliest
    start reached, prereq gates met (fail closed when the facts needed
    are not supplied), production stock >= FOCUS_COST. On success the
    state entry is set to {"current": focus_id, "started_phase": phase,
    ...}; the caller deducts FOCUS_COST from the stock itself.
    """
    power = str(power).upper()
    focus_id = str(focus_id).lower()
    focus = get_focus(power, focus_id)
    if focus is None:
        return False, f"unknown_focus: {power}/{focus_id}"
    _power, entry = _entry(state, power)
    completed = [str(c).lower() for c in entry["completed"]]
    if focus_id in completed:
        return False, f"already_completed: {focus_id}"
    current = entry.get("current")
    if current is not None:
        return False, f"already_active: {current}"
    missing = [req for req in focus.get("requires", []) if req not in completed]
    if missing:
        return False, "requires_not_met: " + ",".join(missing)
    rank = _phase_rank(phase)
    if rank is None:
        return False, f"invalid_phase: {phase}"
    available_from = focus.get("available_from")
    if available_from is not None:
        af_year, af_season = available_from
        if rank < (int(af_year), _SEASON_RANK[af_season]):
            return False, f"not_yet_available: available from {af_season}{af_year}"
    ok, reason = _prereq_met(focus.get("prereq"), power, state, rank[0], game_facts)
    if not ok:
        return False, f"prerequisite_not_met: {reason}"
    try:
        have = None if stock is None else int(stock)
    except (TypeError, ValueError):
        return False, f"insufficient_production: bad stock {stock!r}"
    if have is None or have < FOCUS_COST:
        return False, f"insufficient_production: need {FOCUS_COST}, have {stock}"
    entry["current"] = focus_id
    entry["started_phase"] = str(phase)
    return True, "ok"


def complete_focus(state: dict, power: str, phase: str) -> list[dict]:
    """Complete the running focus if 2 movement phases have passed.

    Returns the focus's effects (deep copies) on completion, or [] when
    nothing is running, the phase is unparseable, or the focus is not
    due yet. On completion the focus moves to ``completed`` and the
    entry's ``current`` / ``started_phase`` are cleared. One-off
    effects (satisfaction, flags, negotiation events) are returned here
    for the caller to apply; persistent effects are read later through
    active_effects().
    """
    power = str(power).upper()
    entry = (state or {}).get(power)
    if not isinstance(entry, dict):
        return []
    current = entry.get("current")
    started = entry.get("started_phase")
    if not current or not started:
        return []
    start_ord = _movement_ordinal(started)
    now_ord = _movement_ordinal(phase)
    if start_ord is None or now_ord is None:
        return []
    if now_ord - start_ord < FOCUS_DURATION_MOVEMENT_PHASES:
        return []
    focus = get_focus(power, str(current).lower())
    if focus is None:
        return []
    completed = entry.setdefault("completed", [])
    if current not in completed:
        completed.append(current)
    entry["current"] = None
    entry["started_phase"] = None
    return copy.deepcopy(focus.get("effects", []))


def active_effects(power: str, completed: Optional[list],
                   year: Optional[int]) -> list[dict]:
    """Persistent effects of ``completed`` focuses that are live in ``year``.

    Only effects with a year window containing ``year`` are returned
    (one-off completion effects are not persistent). The purge debuff
    is suppressed once the "purge_lifted" grant exists (and it expires
    after 1938 through its window in any case).
    """
    power = str(power).upper()
    if year is None:
        return []
    year = int(year)
    grants = grant_flags(power, completed)
    out: list[dict] = []
    for focus_id in (completed or []):
        focus_id = str(focus_id).lower()
        focus = get_focus(power, focus_id)
        if focus is None:
            continue
        if focus_id == "purge" and "purge_lifted" in grants:
            continue
        for effect in focus.get("effects", []):
            window = effect.get("years")
            if window is None:
                continue
            if window[0] <= year <= window[1]:
                out.append(copy.deepcopy(effect))
    return out


def grant_flags(power: str, completed: Optional[list]) -> list[str]:
    """Durable grant flags for ``completed`` focuses (for focus_grants).

    Contains each completed focus id (e.g. "five_year_plan") followed by
    any flag values from its effects (e.g. "purge_lifted"), deduped in
    tree order. The wiring writes this list into mechanics_state as
    focus_grants[power].
    """
    power = str(power).upper()
    flags: list[str] = []
    for focus_id in (completed or []):
        focus_id = str(focus_id).lower()
        focus = get_focus(power, focus_id)
        if focus is None:
            continue
        if focus_id not in flags:
            flags.append(focus_id)
        for effect in focus.get("effects", []):
            if effect.get("type") == "flag":
                value = str(effect.get("value"))
                if value not in flags:
                    flags.append(value)
    return flags


# ---------------------------------------------------------------------------
# Annexation negotiation events (Germany: Austria / Czechoslovakia)
# ---------------------------------------------------------------------------

def build_annexation_event(power: str, target: str, phase: str) -> dict:
    """Build a pending annexation negotiation event record.

    The target AI answers with one of three choices (see
    resolve_annexation): accept / reject / seek_guarantee. The event
    never transfers land by itself.
    """
    initiator = str(power).upper()
    target = str(target).upper()
    if target not in ANNEXATION_TARGETS:
        raise ValueError(f"unknown annexation target: {target}")
    return {
        "type": "annexation",
        # Stable id the diary replies reference (one event per target:
        # each annexation focus completes at most once per game).
        "event_id": f"annex_{target}_{phase}",
        "initiator": initiator,
        "target": target,
        "focus_id": ANNEXATION_TARGETS[target],
        "phase": str(phase),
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


def _transfer_centers(game: Any, source_name: str, dest_name: str,
                      centers: list) -> list[str]:
    """Move supply centers between powers, engine-style.

    Mirrors Game.set_centers: for each center, remove it from whichever
    power holds it (update_hash with is_center=True + centers.remove)
    and append it to the destination (update_hash + centers.append).
    Centers not on the map's supply-center list are skipped when the
    game has a map. Returns the centers actually moved.
    """
    powers = getattr(game, "powers", None) or {}
    dest = powers.get(str(dest_name).upper())
    if dest is None:
        return []
    raw_scs = getattr(getattr(game, "map", None), "scs", None)
    scs = None
    if raw_scs is not None:
        scs = {str(c).upper()[:3] for c in raw_scs}
    moved: list[str] = []
    for raw in (centers or []):
        center = str(raw).upper()[:3]
        if scs is not None and center not in scs:
            continue
        for power in powers.values():
            held = [c for c in (power.centers or []) if str(c).upper()[:3] == center]
            for stored in held:
                game.update_hash(power.name, loc=center, is_center=True)
                power.centers.remove(stored)
        if center not in [str(c).upper()[:3] for c in dest.centers]:
            game.update_hash(dest.name, loc=center, is_center=True)
            dest.centers.append(center)
        moved.append(center)
    try:
        game.clear_cache()
    except Exception:
        pass
    return moved


def resolve_annexation(event: dict, choice: str, game_state: Any) -> dict:
    """Resolve a pending annexation event with the target's choice.

    choice is "accept", "reject" or "seek_guarantee". Raises ValueError
    on an unknown choice or an already-resolved event. Satisfaction
    deltas are recorded in the event and the result, not applied here.
    - accept: all target centers move to the initiator (engine-style
      transfer), all target units disband, initiator satisfaction +5,
      the target exits the game (event["target_exited"]=True; its model
      slot is deactivated by the wiring, its data is not deleted).
    - reject: the initiator gains a casus belli (casus_belli=True) that
      does NOT lift the peace-period attack ban; the target gains +5
      satisfaction and may appeal to Britain and France.
    - seek_guarantee: guarantee requests are opened to Britain and
      France; each answers through resolve_guarantee().
    """
    if not isinstance(event, dict) or event.get("type") != "annexation":
        raise ValueError("not an annexation event record")
    if event.get("status") != "pending":
        raise ValueError(
            f"annexation event already resolved: status={event.get('status')!r}")
    choice = str(choice).lower()
    if choice not in ("accept", "reject", "seek_guarantee"):
        raise ValueError(f"unknown annexation choice: {choice!r}")
    initiator = str(event["initiator"]).upper()
    target = str(event["target"]).upper()
    phase = str(event.get("phase") or "")

    if choice == "accept":
        powers = getattr(game_state, "powers", None) or {}
        target_power = powers.get(target)
        centers: list[str] = []
        units: list[str] = []
        if target_power is not None:
            centers = [str(c).upper()[:3] for c in list(target_power.centers or [])]
            units = [str(u) for u in list(target_power.units or [])]
        moved = _transfer_centers(game_state, target, initiator, centers)
        disbanded: list[str] = []
        for unit in units:
            if remove_unit(game_state, target, unit):
                disbanded.append(unit)
        event["status"] = "accepted"
        event["choice"] = "accept"
        event["transferred_centers"] = moved
        event["disbanded_units"] = disbanded
        event["satisfaction_changes"] = {initiator: 5}
        event["target_exited"] = True
        return {
            "ok": True,
            "choice": "accept",
            "transferred_centers": moved,
            "disbanded_units": disbanded,
            "satisfaction_changes": {initiator: 5},
            "target_exited": True,
            "target_not_a_power": target_power is None,
        }

    if choice == "reject":
        event["status"] = "rejected"
        event["choice"] = "reject"
        event["casus_belli"] = True
        # The casus belli does NOT lift the peace-period attack ban.
        event["casus_belli_bypasses_peace_ban"] = False
        event["may_appeal"] = list(ANNEXATION_GUARANTORS)
        event["satisfaction_changes"] = {target: 5}
        return {
            "ok": True,
            "choice": "reject",
            "casus_belli": True,
            "casus_belli_bypasses_peace_ban": False,
            "satisfaction_changes": {target: 5},
            "may_appeal": list(ANNEXATION_GUARANTORS),
        }

    # seek_guarantee
    event["status"] = "awaiting_guarantees"
    event["choice"] = "seek_guarantee"
    requests = [
        {"guarantor": guarantor, "target": target, "phase": phase,
         "status": "pending"}
        for guarantor in ANNEXATION_GUARANTORS
    ]
    event["guarantee_requests"] = requests
    return {
        "ok": True,
        "choice": "seek_guarantee",
        "guarantee_requests": copy.deepcopy(requests),
    }


def resolve_guarantee(event: dict, guarantor: str, accept: bool,
                      phase: Optional[str] = None) -> dict:
    """Record one guarantor's answer to a pending guarantee request.

    accept=True appends {"guarantor", "target", "phase"} to the event's
    "guarantees" list; accept=False records the guarantor in
    "guarantee_declined". Once every request is answered the status
    becomes "guaranteed" (at least one guarantee) or "awaiting_choice"
    (all declined: the wiring re-prompts the target to accept/reject).
    Raises ValueError when the event is not awaiting guarantees or the
    guarantor has no pending request.
    """
    if not isinstance(event, dict) or event.get("type") != "annexation":
        raise ValueError("not an annexation event record")
    if event.get("status") != "awaiting_guarantees":
        raise ValueError(
            f"event is not awaiting guarantees: status={event.get('status')!r}")
    guarantor = str(guarantor).upper()
    target = str(event["target"]).upper()
    request = None
    for item in event.get("guarantee_requests") or []:
        if str(item.get("guarantor", "")).upper() == guarantor and item.get("status") == "pending":
            request = item
            break
    if request is None:
        raise ValueError(f"no pending guarantee request from {guarantor}")
    if accept:
        request["status"] = "accepted"
        event.setdefault("guarantees", []).append({
            "guarantor": guarantor,
            "target": target,
            "phase": str(phase or event.get("phase") or ""),
        })
    else:
        request["status"] = "declined"
        declined = event.setdefault("guarantee_declined", [])
        if guarantor not in declined:
            declined.append(guarantor)
    pending = [r for r in event.get("guarantee_requests") or []
               if r.get("status") == "pending"]
    if not pending:
        event["status"] = "guaranteed" if event.get("guarantees") else "awaiting_choice"
    return {
        "ok": True,
        "guarantor": guarantor,
        "accepted": bool(accept),
        "status": event["status"],
        "guarantees": copy.deepcopy(event.get("guarantees") or []),
    }


def check_guarantee_breach(attacks: Optional[list], guarantees: Optional[list],
                           initiator: str = "GERMANY") -> list[dict]:
    """Find attacks by ``initiator`` on a guaranteed target.

    Pure function over detect_attacks-style records
    ({"attacker", "dest", "owner", "occupant"}) and guarantee records
    ({"guarantor", "target", "phase"}). An attack counts when its
    destination province is owned or occupied by the guaranteed target.
    Returns one breach per (guarantor, target); the -5 satisfaction
    penalty on the guarantor is reported, not applied -- the caller
    applies it when it detects the attack.
    """
    initiator = str(initiator).upper()
    breaches: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for guarantee in (guarantees or []):
        guarantor = str((guarantee or {}).get("guarantor") or "").upper()
        target = str((guarantee or {}).get("target") or "").upper()
        if not guarantor or not target:
            continue
        for attack in (attacks or []):
            attack = attack or {}
            if str(attack.get("attacker") or "").upper() != initiator:
                continue
            owner = str(attack.get("owner") or "").upper()
            occupant = str(attack.get("occupant") or "").upper()
            if owner != target and occupant != target:
                continue
            key = (guarantor, target)
            if key in seen:
                continue
            seen.add(key)
            breaches.append({
                "guarantor": guarantor,
                "target": target,
                "attacker": initiator,
                "dest": str(attack.get("dest") or "").upper(),
                "phase": str((guarantee or {}).get("phase") or ""),
                "satisfaction_penalty": GUARANTEE_BREACH_SATISFACTION_PENALTY,
                "satisfaction_changes": {guarantor: GUARANTEE_BREACH_SATISFACTION_PENALTY},
            })
    return breaches



# ---------------------------------------------------------------------------
# Wiring entry points (second wave): diary parsing, prompt blocks.
# These are the only functions the game loop / agent call; the pure logic
# above stays untouched. All three diary fields are optional and tolerant:
# a malformed field is logged and ignored, never raised, so one bad field
# cannot stall a game (same contract as resources.record_fields).
#
# Diary formats (fixed):
#   "focus_start": "<focus_id>"  (e.g. "purge", "annex_austria")
#   "annexation_choice": {"event_id": "...", "choice":
#       "accept" | "refuse" | "guarantee"}
#       ("refuse" = reject, "guarantee" = seek a British/French guarantee;
#       "reject" / "seek_guarantee" are accepted as aliases.)
#   "guarantee_choice": {"event_id": "...", "choice":
#       "guarantee" | "stand_aside"}
# ---------------------------------------------------------------------------

def _game_facts_for_focus(game: Any, phase: str) -> dict:
    """Facts start_focus() prereqs need: phase + German land-army count."""
    facts: dict[str, Any] = {"phase": str(phase)}
    try:
        germany = (getattr(game, "powers", None) or {}).get("GERMANY")
        units = getattr(germany, "units", None) or []
        facts["german_army_count"] = sum(
            1 for u in units if str(u).upper().startswith("A ")
        )
    except Exception:
        pass
    return facts


def _find_focus_event(manager: Any, event_id: str) -> Optional[dict]:
    for event in (getattr(manager, "focus_events", None) or []):
        if isinstance(event, dict) and str(event.get("event_id") or "") == event_id:
            return event
    return None


def record_focus_fields(game: Any, power_name: str, parsed_data: Any,
                        manager: Any = None) -> None:
    """Record focus-tree diary fields (tolerant: bad input is logged and
    ignored, never raised). Called from agent._record_mechanics_fields,
    next to resources.record_fields.

    - "focus_start": validates through start_focus(); on success deducts
      FOCUS_COST production via ResourceManager.spend_production (the
      stock check inside start_focus and the deduction use the same
      ResourceManager, so the ledger in to_dict stays consistent). A
      failed validation logs and deducts nothing. A deduction that
      unexpectedly fails rolls the start back.
    - "annexation_choice" / "guarantee_choice": resolve the pending
      annexation event; satisfaction deltas are applied here through
      satisfaction.adjust (focus_trees only records them).
    No-ops entirely when DIP_FOCUS_TREES is off.
    """
    if not isinstance(parsed_data, dict):
        return
    if manager is None:
        manager = getattr(game, "mechanics_manager", None)
    if manager is None:
        return
    from .mechanics import (
        current_phase_of,
        focus_trees_enabled,
        satisfaction_enabled,
    )

    if not focus_trees_enabled():
        return
    power = str(power_name).upper()
    phase = current_phase_of(game)
    resources = getattr(manager, "resources", None)

    raw_start = parsed_data.get("focus_start")
    if isinstance(raw_start, str) and raw_start.strip():
        focus_id = raw_start.strip().lower()
        entry = (manager.focus_state or {}).get(power) or {}
        if (
            str(entry.get("current") or "").lower() == focus_id
            and str(entry.get("started_phase") or "") == str(phase)
        ):
            # Re-recorded from another channel in the same phase (a plan,
            # an order JSON and a diary can all carry the same
            # focus_start): the focus is already running. Not a
            # rejection: deduct nothing and queue no feedback.
            logger.debug("[国策] %s 国策 %s 本阶段已点下，重复记录忽略", power, focus_id)
        else:
            stock = None
            if resources is not None:
                try:
                    stock = resources.stock_of(power)["production"]
                except Exception:
                    stock = None
            ok, reason = start_focus(
                manager.focus_state, power, focus_id, phase, stock,
                _game_facts_for_focus(game, phase),
            )
            if not ok:
                logger.info("[国策] %s 点国策 %s 被拒：%s", power, focus_id, reason)
                try:
                    manager.add_mechanics_feedback(
                        power, f"国策申请被拒：{focus_id}，原因：{reason}", phase
                    )
                except Exception:
                    pass
            else:
                paid = False
                if resources is not None:
                    try:
                        paid = resources.spend_production(power, FOCUS_COST)
                    except Exception as exc:
                        logger.warning("[国策] %s 扣费失败：%s", power, exc)
                if not paid:
                    entry = (manager.focus_state or {}).get(power) or {}
                    entry["current"] = None
                    entry["started_phase"] = None
                    logger.info("[国策] %s 点国策 %s 扣费失败，已回滚", power, focus_id)
                else:
                    logger.info(
                        "[国策] %s 点下国策 %s（%s），扣 1 点生产力",
                        power, focus_id, phase,
                    )

    raw_choice = parsed_data.get("annexation_choice")
    if isinstance(raw_choice, dict):
        event_id = str(raw_choice.get("event_id") or "").strip()
        choice = str(raw_choice.get("choice") or "").strip().lower()
        aliases = {
            "accept": "accept",
            "refuse": "reject",
            "reject": "reject",
            "guarantee": "seek_guarantee",
            "seek_guarantee": "seek_guarantee",
        }
        event = _find_focus_event(manager, event_id) if event_id else None
        if event is None:
            logger.info("[国策] %s 合并答复无此事件，已忽略：%r", power, raw_choice)
        elif str(event.get("target") or "").upper() != power:
            logger.info(
                "[国策] %s 不是合并事件 %s 的目标国（目标 %s），已忽略",
                power, event_id, event.get("target"),
            )
        elif choice not in aliases:
            logger.info("[国策] %s 合并答复 choice 无效，已忽略：%r", power, raw_choice)
        else:
            # Re-decision after all guarantors declined: resolve_annexation
            # only accepts a "pending" event, so return the event to
            # pending first (the wiring layer owns the re-prompt; the pure
            # resolver's guard stays untouched).
            if event.get("status") == "awaiting_choice":
                event["status"] = "pending"
                logger.info("[国策] %s 担保均被拒，合并事件 %s 回到待答复",
                            power, event_id)
            try:
                result = resolve_annexation(event, aliases[choice], game)
            except ValueError as exc:
                logger.info("[国策] %s 合并答复执行失败：%s", power, exc)
                result = None
            if result is not None:
                if satisfaction_enabled():
                    for pname, delta in (result.get("satisfaction_changes") or {}).items():
                        manager.satisfaction.adjust(
                            pname, int(delta), f"合并谈判：{event.get('target')} {choice}")
                initiator = str(event.get("initiator") or "").upper()
                target = str(event.get("target") or "").upper()
                if result.get("choice") == "accept":
                    manager.satisfaction.announce(
                        phase,
                        f"【合并谈判】{target} 接受与 {initiator} 合并："
                        f"{', '.join(result.get('transferred_centers') or [])} 移交 {initiator}，"
                        f"{target} 退出对局。",
                    )
                elif result.get("choice") == "reject":
                    manager.satisfaction.announce(
                        phase,
                        f"【合并谈判】{target} 拒绝与 {initiator} 合并：{initiator} 获得宣战借口"
                        "（不解除和平期进攻禁令），"
                        f"{target} 满意度 +5，可找英法担保。",
                    )
                else:
                    manager.satisfaction.announce(
                        phase,
                        f"【合并谈判】{target} 请求英法担保，免于被 {initiator} 合并，等待英法回复。",
                    )

    raw_guarantee = parsed_data.get("guarantee_choice")
    if isinstance(raw_guarantee, dict):
        event_id = str(raw_guarantee.get("event_id") or "").strip()
        choice = str(raw_guarantee.get("choice") or "").strip().lower()
        accept_alias = {"guarantee": True, "accept": True,
                        "stand_aside": False, "decline": False}
        event = _find_focus_event(manager, event_id) if event_id else None
        if event is None:
            logger.info("[国策] %s 担保答复无此事件，已忽略：%r", power, raw_guarantee)
        elif power not in ANNEXATION_GUARANTORS:
            logger.info("[国策] %s 不是担保国，已忽略担保答复", power)
        elif choice not in accept_alias:
            logger.info("[国策] %s 担保答复 choice 无效，已忽略：%r", power, raw_guarantee)
        else:
            try:
                result = resolve_guarantee(
                    event, power, accept_alias[choice], phase)
            except ValueError as exc:
                logger.info("[国策] %s 担保答复执行失败：%s", power, exc)
                result = None
            if result is not None:
                target = str(event.get("target") or "").upper()
                if accept_alias[choice]:
                    manager.satisfaction.announce(
                        phase, f"【担保】{power} 决定担保 {target}，免于被合并。")
                else:
                    manager.satisfaction.announce(
                        phase, f"【担保】{power} 决定对 {target} 袖手旁观。")
                if result.get("status") == "awaiting_choice":
                    manager.satisfaction.announce(
                        phase,
                        f"【合并谈判】英法均拒绝担保，{target} 须重新选择接受或拒绝合并。",
                    )


def focus_diary_instructions(game: Any, manager: Any, power_name: str) -> str:
    """Diary JSON hints for the focus tree (one power's own view).

    Lists the focuses this power may start now (ids + costs); the
    annexation / guarantee reply formats appear only while an event
    involving this power is pending. Empty when the switch is off.
    """
    if manager is None:
        return ""
    from .mechanics import current_phase_of, focus_trees_enabled, phase_year

    if not focus_trees_enabled():
        return ""
    power = str(power_name).upper()
    phase = current_phase_of(game)
    year = phase_year(phase)
    if year is None:
        return ""
    state = getattr(manager, "focus_state", None) or {}
    facts = _game_facts_for_focus(game, phase)
    parts = [
        "国策（写在日记/状态 JSON 里，可选）："
        "\"focus_start\": \"<国策 id>\"：点一个国策，每次只能点一个，"
        "每个耗时 1 年（2 个移动阶段）完成，点一次花 1 点生产力"
        "（生产力不足、前置未满足或已有国策进行中时会被拒绝，不扣费）。"
    ]
    entry = state.get(power) or {}
    if entry.get("current"):
        parts.append(f"你正在推进的国策：{entry['current']}（{entry.get('started_phase')} 点下）。")
    avail = available_focuses(power, state, year, facts)
    if avail:
        items = "；".join(
            f"{f['id']}（{f['name']}：{f['description']}）" for f in avail
        )
        parts.append(f"现在可点的国策：{items}。")
    else:
        parts.append("现在没有可点的国策（前置或年份未到）。")
    for event in (getattr(manager, "focus_events", None) or []):
        if not isinstance(event, dict):
            continue
        eid = event.get("event_id") or ""
        status = event.get("status")
        if status in ("pending", "awaiting_choice") and event.get("target") == power:
            parts.append(
                f"合并谈判（事件 {eid}）：在日记里写 "
                f"\"annexation_choice\": {{\"event_id\": \"{eid}\", "
                f"\"choice\": \"accept\"|\"refuse\"|\"guarantee\"}} 回复。"
            )
        if status == "awaiting_guarantees" and power in ANNEXATION_GUARANTORS:
            pending = [r for r in (event.get("guarantee_requests") or [])
                       if r.get("guarantor") == power and r.get("status") == "pending"]
            if pending:
                parts.append(
                    f"担保请求（事件 {eid}）：在日记里写 "
                    f"\"guarantee_choice\": {{\"event_id\": \"{eid}\", "
                    f"\"choice\": \"guarantee\"|\"stand_aside\"}} 回复。"
                )
    return " ".join(parts)


def focus_context_for_power(manager: Any, power_name: str, phase: str) -> str:
    """Per-phase focus block for one power's negotiation/order prompts.

    Only what this power may know: its running focus, annexation events
    where it is the target / a pending guarantor / the initiator. Other
    powers' focuses are never shown. Empty when the switch is off.
    """
    if manager is None:
        return ""
    from .mechanics import focus_trees_enabled

    if not focus_trees_enabled():
        return ""
    power = str(power_name).upper()
    lines: list[str] = []
    state = getattr(manager, "focus_state", None) or {}
    entry = state.get(power) or {}
    if entry.get("current"):
        focus = get_focus(power, str(entry["current"]).lower())
        name = focus["name"] if focus else str(entry["current"])
        lines.append(
            f"【国策】你正在推进国策「{name}」（{entry.get('started_phase')} 点下，1 年后完成）。"
        )
    for event in (getattr(manager, "focus_events", None) or []):
        if not isinstance(event, dict):
            continue
        status = event.get("status")
        eid = event.get("event_id") or ""
        initiator = str(event.get("initiator") or "").upper()
        target = str(event.get("target") or "").upper()
        if status in ("pending", "awaiting_choice") and target == power:
            lines.append(
                f"【合并谈判】{initiator} 已完成国策，要求与你合并（事件 {eid}）。"
                "在日记 JSON 里用 "
                f"\"annexation_choice\": {{\"event_id\": \"{eid}\", "
                "\"choice\": \"accept\"|\"refuse\"|\"guarantee\"}} 回复："
                f"accept=接受合并（你的中心与部队移交 {initiator}，你退出对局）；"
                f"refuse=拒绝（{initiator} 获得宣战借口，但不解除和平期进攻禁令，"
                "你满意度 +5）；guarantee=请求英法担保。"
            )
        elif status == "awaiting_guarantees" and power in ANNEXATION_GUARANTORS:
            pending = [r for r in (event.get("guarantee_requests") or [])
                       if r.get("guarantor") == power and r.get("status") == "pending"]
            if pending:
                lines.append(
                    f"【担保请求】{target} 请求你担保它，免于被 {initiator} 合并（事件 {eid}）。"
                    "在日记 JSON 里用 "
                    f"\"guarantee_choice\": {{\"event_id\": \"{eid}\", "
                    "\"choice\": \"guarantee\"|\"stand_aside\"}} 回复。"
                )
        elif status in ("pending", "awaiting_guarantees", "guaranteed",
                        "awaiting_choice") and initiator == power:
            lines.append(
                f"【合并谈判】你对 {target} 的合并谈判进行中（事件 {eid}，状态 {status}）。"
            )
    return "\n".join(lines)


__all__ = [
    "FOCUS_COST",
    "FOCUS_DURATION_MOVEMENT_PHASES",
    "FOCUS_TREES",
    "ANNEXATION_TARGETS",
    "ANNEXATION_GUARANTORS",
    "GUARANTEE_BREACH_SATISFACTION_PENALTY",
    "new_focus_state",
    "get_focus",
    "available_focuses",
    "start_focus",
    "complete_focus",
    "active_effects",
    "grant_flags",
    "build_annexation_event",
    "record_focus_fields",
    "focus_diary_instructions",
    "focus_context_for_power",
    "resolve_annexation",
    "resolve_guarantee",
    "check_guarantee_breach",
]
