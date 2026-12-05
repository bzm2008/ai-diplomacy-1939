"""Card rules and serializable state for the Europe 1939 game.

The card manager deliberately owns only game state.  Model clients and the
Diplomacy engine call the small helpers at the edges of the turn loop, which
keeps card validation usable in model-free tests and during resume.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
from typing import Any, Iterable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CardDefinition:
    card_id: str
    power: str
    name: str
    kind: str
    requires_target: bool = False


def _card(card_id: str, power: str, name: str, kind: str, requires_target: bool = False) -> CardDefinition:
    return CardDefinition(card_id, power, name, kind, requires_target)


CARD_DEFINITIONS: dict[str, CardDefinition] = {
    "uk_upgrade": _card("uk_upgrade", "BRITAIN", "升格（集群）", "cluster"),
    "uk_guard": _card("uk_guard", "BRITAIN", "国土警卫队", "protect"),
    "uk_ultra": _card("uk_ultra", "BRITAIN", "ULTRA", "ultra", True),
    "uk_airstrike": _card("uk_airstrike", "BRITAIN", "空袭", "airstrike", True),
    "us_upgrade": _card("us_upgrade", "USA", "升格", "upgrade"),
    "us_industry": _card("us_industry", "USA", "工业力量", "build"),
    "us_manhattan": _card("us_manhattan", "USA", "曼哈顿计划", "manhattan"),
    "us_airstrike": _card("us_airstrike", "USA", "空袭", "airstrike", True),
    "it_upgrade": _card("it_upgrade", "ITALY", "升格", "upgrade"),
    "it_mare": _card("it_mare", "ITALY", "我们的海", "protect"),
    "it_pact": _card("it_pact", "ITALY", "钢铁条约", "iron_pact"),
    "it_airstrike": _card("it_airstrike", "ITALY", "空袭", "airstrike", True),
    "es_upgrade": _card("es_upgrade", "SPAIN", "升格", "upgrade"),
    "es_airstrike": _card("es_airstrike", "SPAIN", "空袭", "airstrike", True),
    "es_watch": _card("es_watch", "SPAIN", "观望", "protect_isolation"),
    "es_wind": _card("es_wind", "SPAIN", "见风使舵", "sway", True),
    "fr_cluster": _card("fr_cluster", "FRANCE", "集群", "cluster"),
    "fr_maginot": _card("fr_maginot", "FRANCE", "马奇诺防线", "protect", True),
    "fr_saar": _card("fr_saar", "FRANCE", "萨尔攻势", "build"),
    "fr_airstrike": _card("fr_airstrike", "FRANCE", "空袭", "airstrike", True),
    "de_cluster": _card("de_cluster", "GERMANY", "集群", "cluster"),
    "de_alps": _card("de_alps", "GERMANY", "阿尔卑斯要塞", "protect_isolation"),
    "de_blitz": _card("de_blitz", "GERMANY", "闪电战", "build"),
    "de_airstrike": _card("de_airstrike", "GERMANY", "空袭", "airstrike", True),
    "pl_cluster": _card("pl_cluster", "POLAND", "集群", "cluster"),
    "pl_hel": _card("pl_hel", "POLAND", "海尔要塞", "protect"),
    "pl_stubborn": _card("pl_stubborn", "POLAND", "殊死防守", "protect", True),
    "pl_airstrike": _card("pl_airstrike", "POLAND", "空袭", "airstrike", True),
    "su_cluster": _card("su_cluster", "SOVIET", "集群", "cluster"),
    "su_scorched": _card("su_scorched", "SOVIET", "焦土政策", "scorched"),
    "su_order227": _card("su_order227", "SOVIET", "斯大林管风琴", "order227", True),
    "su_airstrike": _card("su_airstrike", "SOVIET", "空袭", "airstrike", True),
}

UPGRADE_MODELS = {
    "us_upgrade": "gpt-6-astra",
    "it_upgrade": "doubao-seed-2.1-pro",
    "es_upgrade": "gemini-4-carbon",
}


def upgrade_model_spec(card_id: str) -> str:
    """Return a routed upgrade model, with the plain model as a safe fallback.

    The launcher may provide ``DIP_CARD_UPGRADE_MODELS`` as a semicolon
    separated ``card_id=model-spec`` map.  Keys stay in the environment so
    they are never committed to source control.
    """
    configured = os.environ.get("DIP_CARD_UPGRADE_MODELS", "")
    for item in configured.split(";"):
        key, separator, value = item.partition("=")
        if separator and key.strip() == card_id and value.strip():
            return value.strip()
    return UPGRADE_MODELS.get(card_id, "")

_POWER_ALIASES = {
    "GBR": "BRITAIN", "UK": "BRITAIN", "ENG": "BRITAIN",
    "FRA": "FRANCE", "GER": "GERMANY", "ITA": "ITALY",
    "POL": "POLAND", "SOV": "SOVIET", "RUS": "SOVIET",
    "ESP": "SPAIN", "USA": "USA", "US": "USA",
}


def canonical_power(power: str) -> str:
    return _POWER_ALIASES.get(str(power).upper().strip(), str(power).upper().strip())


def _phase_code(phase: str) -> str:
    normalized = str(phase).upper().replace(" ", "")
    match = re.search(r"([SF]\d{4}M)$", normalized)
    if match:
        return match.group(1)
    long_match = re.search(r"(SPRING|FALL)(\d{4})", str(phase).upper())
    if long_match:
        return f"{'S' if long_match.group(1) == 'SPRING' else 'F'}{long_match.group(2)}M"
    return normalized


def _next_movement(phase: str) -> str:
    phase = _phase_code(phase)
    match = re.match(r"([SF])(\d{4})M$", phase)
    if not match:
        return phase
    season, year = match.group(1), int(match.group(2))
    return f"F{year}M" if season == "S" else f"S{year + 1}M"


def _location_tokens(target: Any) -> list[str]:
    if isinstance(target, (list, tuple, set)):
        values = target
    else:
        values = re.split(r"[,/\s]+", str(target or ""))
    return [str(value).upper()[:3] for value in values if str(value).strip()]


class CardManager:
    """Tracks each power's hand, declarations and active effects."""

    POWERS = ("BRITAIN", "FRANCE", "GERMANY", "ITALY", "POLAND", "SOVIET", "SPAIN", "USA")

    def __init__(self, data: dict | None = None):
        self.remaining: dict[str, list[str]] = {
            power: [card_id for card_id, card in CARD_DEFINITIONS.items() if card.power == power]
            for power in self.POWERS
        }
        self.declarations: list[dict[str, Any]] = []
        self.completed: set[str] = set()
        self.active: dict[str, dict[str, Any]] = {}
        self.air_raids: dict[str, int] = {}
        self.build_modifiers: dict[str, int] = {power: 0 for power in self.POWERS}
        self.relationship_events: list[dict[str, str]] = []
        self.disband_modifiers: dict[str, int] = {power: 0 for power in self.POWERS}
        if data:
            self._load(data)

    def _load(self, data: dict):
        for power in self.POWERS:
            cards = data.get("remaining", {}).get(power)
            if cards is not None:
                self.remaining[power] = [card for card in cards if card in CARD_DEFINITIONS]
        self.declarations = [dict(item) for item in data.get("declarations", [])]
        self.completed = {str(item) for item in data.get("completed", [])}
        self.active = {str(key): dict(value) for key, value in data.get("active", {}).items()}
        self.air_raids = {str(k).upper(): int(v) for k, v in data.get("air_raids", {}).items()}
        self.build_modifiers.update({str(k): int(v) for k, v in data.get("build_modifiers", {}).items()})
        self.disband_modifiers.update({str(k): int(v) for k, v in data.get("disband_modifiers", {}).items()})
        self.relationship_events = [dict(item) for item in data.get("relationship_events", [])]

    @classmethod
    def from_dict(cls, data: dict) -> "CardManager":
        return cls(data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "remaining": self.remaining,
            "declarations": self.declarations,
            "completed": sorted(self.completed),
            "active": self.active,
            "air_raids": self.air_raids,
            "build_modifiers": self.build_modifiers,
            "disband_modifiers": self.disband_modifiers,
            "relationship_events": self.relationship_events,
        }

    def validate_play(self, power: str, play: Any, phase: str, *, game: Any = None) -> tuple[bool, str]:
        """Validate and register a play.  Invalid plays never affect orders."""
        power = canonical_power(power)
        if not isinstance(play, dict):
            return False, "格式错误"
        card_id = str(play.get("card", "")).strip().lower()
        definition = CARD_DEFINITIONS.get(card_id)
        reason = str(play.get("reason", "")).strip()
        target = play.get("target", "")
        phase_code = _phase_code(phase)
        if not definition:
            return False, "未知牌 id"
        if definition.power != power:
            return False, "不是该国手牌"
        if not phase_code.endswith("M") or not phase_code.startswith(("S", "F")):
            return False, "只能在移动阶段出牌"
        if card_id not in self.remaining.get(power, []):
            return False, "该牌已使用"
        if not reason:
            return False, "缺少出牌理由"
        if definition.requires_target and not str(target or "").strip():
            return False, "缺少目标"
        if definition.kind == "airstrike" and len(_location_tokens(target)) != 1:
            return False, "空袭须指定一个省份"
        if game is not None:
            target_names = {name.upper() for name in game.powers}
            if card_id in {"uk_ultra", "es_wind"} and canonical_power(str(target)) not in target_names:
                return False, "目标国家不存在"
            if card_id == "fr_maginot":
                locations = _location_tokens(target)
                if len(locations) != 2 or not set(locations).issubset({"BRE", "MAR", "PAR"}):
                    return False, "马奇诺防线必须指定 BRE/MAR/PAR 中的两个省份"
            if definition.kind == "airstrike":
                locations = _location_tokens(target)
                if locations[0] not in {str(loc).upper() for loc in game.map.locs}:
                    return False, "空袭目标不是有效省份"
            if card_id == "pl_stubborn" and str(target).upper()[:3] not in {
                unit[2:5].upper() for unit in game.powers["POLAND"].units
            }:
                return False, "殊死防守目标必须是波兰当前有己方单位的省份"
            if card_id == "su_order227":
                location = str(target).upper()[:3]
                enemy_here = any(
                    name != "SOVIET" and any(unit[2:5].upper() == location for unit in power.units)
                    for name, power in game.powers.items()
                )
                adjacent = any(
                    game.map.abuts(unit[0], unit[2:5], "-", location)
                    for unit in game.powers["SOVIET"].units
                )
                if not enemy_here or not adjacent:
                    return False, "目标必须是与苏联单位相邻的敌方单位所在省份"
            if card_id == "us_manhattan":
                year_match = re.search(r"\d{4}", phase_code)
                start_year = int(os.environ.get("DIP_MANHATTAN_FROM_YEAR", "1942"))
                if not year_match or int(year_match.group(0)) < start_year:
                    return False, f"曼哈顿计划须在 {start_year} 年或之后使用"
                if max((len(power.centers) for power in game.powers.values()), default=0) < 20:
                    return False, "至少一个国家需要达到 20 个中心"
        self.remaining[power].remove(card_id)
        declaration = {
            "card_id": card_id,
            "power": power,
            "name": definition.name,
            "kind": definition.kind,
            "reason": reason,
            "target": target,
            "declared_phase": phase_code,
            "effective_phase": phase_code if definition.kind in {"upgrade", "cluster"} else _next_movement(phase_code),
        }
        if game is not None:
            self._capture_game_target(declaration, game)
        self.declarations.append(declaration)
        if definition.kind in {"upgrade", "cluster"}:
            remaining = 4
            self.active[card_id] = {**declaration, "remaining": remaining, "last_phase": phase_code}
            if definition.kind in {"upgrade", "cluster"}:
                self.build_modifiers[power] -= 1
        logger.info("[CARD] %s 宣告 %s 理由=%s 目标=%s", power, definition.name, reason, target or "无")
        return True, ""

    def _capture_game_target(self, declaration: dict[str, Any], game: Any):
        if declaration["card_id"] == "su_scorched":
            soviet = game.powers.get("SOVIET")
            declaration["captured_centers"] = list(soviet.centers if soviet else [])
        elif declaration["card_id"] == "us_manhattan":
            counts = {power.name: len(power.centers) for power in game.powers.values()}
            maximum = max(counts.values(), default=0)
            declaration["target_powers"] = [name for name, count in counts.items() if count == maximum and name != "USA"]

    def begin_phase(self, phase: str):
        phase_code = _phase_code(phase)
        if not phase_code.endswith("M"):
            return
        for province in list(self.air_raids):
            self.air_raids[province] = int(self.air_raids[province]) - 1
            if self.air_raids[province] <= 0:
                del self.air_raids[province]
        for card_id, effect in list(self.active.items()):
            if effect.get("last_phase") != phase_code:
                effect["remaining"] = int(effect.get("remaining", 0)) - 1
            if effect.get("remaining", 0) <= 0:
                logger.info("[CARD] %s 结束 %s", effect.get("power", ""), effect.get("name", card_id))
                self.active.pop(card_id, None)
                self.completed.add(card_id)
            else:
                effect["last_phase"] = phase_code
        for declaration in self.declarations:
            card_id = declaration["card_id"]
            if declaration.get("effective_phase") != phase_code or card_id in self.active:
                continue
            kind = declaration["kind"]
            remaining = 2 if kind in {"protect", "protect_isolation"} else 1
            self.active[card_id] = {**declaration, "remaining": remaining, "last_phase": phase_code}
            if kind == "build":
                amount = {"us_industry": 2, "fr_saar": 1, "de_blitz": 1}.get(card_id, 0)
                self.build_modifiers[declaration["power"]] += amount
            elif card_id == "us_manhattan":
                for target_power in declaration.get("target_powers", []):
                    self.disband_modifiers[target_power] = self.disband_modifiers.get(target_power, 0) + 2
            logger.info("[CARD] %s 生效 %s 理由=%s", declaration["power"], declaration["name"], declaration["reason"])

    def active_effects(self, phase: str | None = None) -> list[str]:
        return sorted(self.active)

    def status(self, card_id: str) -> str:
        """Return the persisted lifecycle state used by prompts and reviews."""
        card_id = str(card_id).lower()
        if card_id in self.active:
            return "生效中"
        for item in self.declarations:
            if item.get("card_id") == card_id:
                return "已用完" if card_id in self.completed else "已宣告"
        return "未用"

    def adjusted_build_limit(self, power: str, base_limit: int) -> int:
        if int(base_limit) <= 0:
            return 0
        return max(0, int(base_limit) + int(self.build_modifiers.get(canonical_power(power), 0)))

    def adjusted_build_need(self, power: str, base_need: int) -> int:
        """Return the number of builds available in this adjustment phase."""
        return max(0, int(base_need) + int(self.build_modifiers.get(canonical_power(power), 0)))

    def effective_center_count(self, game: Any, power: str) -> int:
        power = canonical_power(power)
        centers = {str(center).upper() for center in game.powers[power].centers}
        count = len(centers)
        for effect in self.active.values():
            if effect.get("card_id") == "su_scorched" and power != "SOVIET":
                count -= len(set(effect.get("captured_centers", [])) & centers)
        return max(0, count)

    def adjustment_balance(self, game: Any, power: str) -> int:
        power = canonical_power(power)
        return (
            self.effective_center_count(game, power)
            - len(game.powers[power].units)
            + int(self.build_modifiers.get(power, 0))
            - int(self.disband_modifiers.get(power, 0))
        )

    def consume_build_modifier(self, power: str):
        power = canonical_power(power)
        self.build_modifiers[power] = 0
        self.disband_modifiers[power] = 0

    def restore_card(self, power: str, card_id: str) -> tuple[bool, str]:
        """Return a fully used card to the power's hand (resource economy).

        Only a card in ``completed`` (its effect has fully run its course)
        can be restored; active or still-pending cards cannot, and a card
        still in hand needs no restore. The old declaration is removed so
        status() and the public declared list show it as unused again.
        The caller (ResourceManager) pays the 3-gold cost and enforces the
        once-per-game-per-power limit; this method only moves the card.
        """
        power = canonical_power(power)
        card_id = str(card_id or "").strip().lower()
        definition = CARD_DEFINITIONS.get(card_id)
        if definition is None:
            return False, "未知牌 id"
        if definition.power != power:
            return False, "不是该国手牌"
        if card_id in self.active:
            return False, "该牌正在生效"
        if card_id in self.remaining.get(power, []):
            return False, "该牌尚未使用"
        if card_id not in self.completed:
            return False, "该牌尚未用完（未完成结算）"
        self.remaining[power].append(card_id)
        self.completed.discard(card_id)
        self.declarations = [d for d in self.declarations if d.get("card_id") != card_id]
        logger.info("[CARD] %s 恢复卡牌 %s（黄金兑换）", power, definition.name)
        return True, ""

    def protection_bonus(self, game: Any, unit: str) -> int:
        return protection_bonus(game, unit)

    def register_air_raid(self, province: str, duration: int) -> None:
        register_air_raid(self, province, duration)

    def air_raid_penalty(self, game: Any, unit: str) -> int:
        return air_raid_penalty(game, unit)


def get_card_manager(game: Any) -> CardManager:
    manager = getattr(game, "card_manager", None)
    if manager is None:
        manager = CardManager()
        game.card_manager = manager
    return manager


# One-line effect summaries shown to the model holding each card. These must
# match the implemented mechanics in this module. Before this existed, models
# only ever saw bare card ids: several explicitly held their cards because
# the effects were unclear ("三张卡牌的具体效果尚不明确"), and one planned
# to play a nonexistent card id ("model"). Descriptions state timing
# (immediate vs next movement phase), targets, and conditions.
_CLUSTER_EFFECT = "立即生效，仅出牌当阶段：同一模型多生成两份候选指令、自己挑一份最优的下出，不换模型。代价：下个调整阶段建造-1。"
_AIRSTRIKE_EFFECT = "须指定一个有效省份（target 写省代码）。下个移动阶段：该省单位强度 −1（攻守都减），持续一个移动阶段。"

CARD_EFFECTS: dict[str, str] = {
    "uk_upgrade": _CLUSTER_EFFECT,
    "uk_guard": "下个移动阶段起，持续2个阶段：爱丁堡、伦敦、利物浦的守军强度+10。",
    "uk_ultra": "须指定目标国家（target写国家英文名）。下个移动阶段：你可以看到该国本阶段提交的全部指令，并选择其中一条作废。",
    "uk_airstrike": _AIRSTRIKE_EFFECT,
    "us_upgrade": "立即生效：换上更强的模型（默认为GPT-6 Astra），持续4个阶段，之后自动换回。代价：下个调整阶段建造-1。",
    "us_industry": "下个移动阶段生效：下个调整阶段建造+2。",
    "us_manhattan": "须1942年或之后、且至少一个国家达到20个中心才能出。下个移动阶段生效：中心数最多的非美国国家在下个调整阶段多解散2支部队。",
    "us_airstrike": _AIRSTRIKE_EFFECT,
    "it_upgrade": "立即生效：换上更强的模型（默认为豆包Seed 2.1 Pro），持续4个阶段，之后自动换回。代价：下个调整阶段建造-1。",
    "it_mare": "下个移动阶段起，持续2个阶段：那不勒斯、罗马、威尼斯的守军强度+10。",
    "it_pact": "下个移动阶段：你可以看到德国本阶段提交的全部指令，然后重新下一遍自己的指令。",
    "it_airstrike": _AIRSTRIKE_EFFECT,
    "es_upgrade": "立即生效：换上更强的模型（默认为 Gemini 4 Carbon），持续4个阶段，之后自动换回。代价：下个调整阶段建造-1。",
    "es_airstrike": _AIRSTRIKE_EFFECT,
    "es_watch": "下个移动阶段起，持续2个阶段：你所有单位所在省份的守军强度+10；期间你不能进攻外国单位。",
    "es_wind": "须指定目标国家（target写国家英文名）。宣告后立即生效：西班牙对该国的关系变为友好。",
    "fr_cluster": _CLUSTER_EFFECT,
    "fr_maginot": "须指定BRE、MAR、PAR中的两个省份（target写两个省代码）。下个移动阶段起，持续2个阶段：这两个省的守军强度+10。",
    "fr_saar": "下个移动阶段生效：下个调整阶段建造+1。",
    "fr_airstrike": _AIRSTRIKE_EFFECT,
    "de_cluster": _CLUSTER_EFFECT,
    "de_alps": "下个移动阶段起，持续2个阶段：慕尼黑、维也纳的守军强度+10；期间德国不能进攻外国单位。",
    "de_blitz": "下个移动阶段生效：下个调整阶段建造+1。",
    "de_airstrike": _AIRSTRIKE_EFFECT,
    "pl_cluster": _CLUSTER_EFFECT,
    "pl_hel": "下个移动阶段起，持续2个阶段：华沙守军强度+10。",
    "pl_stubborn": "须指定一个当前有波兰单位的省份（target写省代码）。下个移动阶段起，持续2个阶段：该省守军强度+10。",
    "pl_airstrike": _AIRSTRIKE_EFFECT,
    "su_cluster": _CLUSTER_EFFECT,
    "su_scorched": "下个移动阶段生效：宣告时苏联持有的补给中心，若被他国占领，在下个调整阶段不计入占领者的建造额度。",
    "su_order227": "须指定一个与苏联单位相邻、且有敌方单位的省份（target写省代码）。下个移动阶段：该敌方单位的指令被强制改为驻守。",
    "su_airstrike": _AIRSTRIKE_EFFECT,
}


def card_context_for_power(manager: CardManager, power: str, phase: str | None = None) -> str:
    power = canonical_power(power)
    lines = ["# 卡牌"]
    remaining = manager.remaining.get(power, [])
    if remaining:
        lines.append("你的剩余手牌（每张一局只能用一次）：")
        for card_id in remaining:
            definition = CARD_DEFINITIONS.get(card_id)
            name = definition.name if definition else card_id
            effect = CARD_EFFECTS.get(card_id, "")
            if effect:
                lines.append(f"- {card_id}（{name}）：{effect}")
            else:
                lines.append(f"- {card_id}（{name}）")
    else:
        lines.append("你的剩余手牌：（无）")
    public = [
        f"{item['power']} {item['card_id']} target={item.get('target') or '无'}"
        for item in manager.declarations
    ]
    public_text = "；".join(public) if public else "（无）"
    lines.append(f"已宣告（所有国家可见）：{public_text}")
    return "\n".join(lines) + "\n"


def filter_card_orders(game: Any, power: str, orders: Iterable[str]) -> tuple[list[str], list[str]]:
    """Apply the no-attack clause of Spain's Watch and Germany's Alps."""
    manager = get_card_manager(game)
    power = canonical_power(power)
    restricted = any(
        effect.get("power") == power and effect.get("card_id") in {"es_watch", "de_alps"}
        for effect in manager.active.values()
    )
    if not restricted:
        return list(orders), []
    foreign_units = {
        unit[2:5].upper()
        for name, owner in game.powers.items()
        if name != power
        for unit in owner.units
    }
    allowed, forbidden = [], []
    for order in orders:
        text = str(order).upper()
        target = text.rsplit(" - ", 1)[-1].split()[0][:3] if " - " in text else ""
        if text.startswith(("A ", "F ")) and " - " in text and target in foreign_units:
            forbidden.append(order)
        else:
            allowed.append(order)
    return allowed, forbidden


def protection_bonus(game: Any, unit: str) -> int:
    manager = get_card_manager(game)
    owner_name = next((name for name, power in game.powers.items() if unit in power.units), None)
    if not owner_name:
        return 0
    location = unit[2:5].upper()
    for effect in manager.active.values():
        if effect.get("power") != owner_name:
            continue
        card_id = effect.get("card_id")
        locations = {
            "uk_guard": {"EDI", "LON", "LVP"},
            "it_mare": {"NAP", "ROM", "VEN"},
            "de_alps": {"MUN", "VIE"},
            "pl_hel": {"WAR"},
        }.get(card_id)
        if card_id == "es_watch" or card_id == "pl_stubborn":
            locations = {str(effect.get("target", "")).upper()[:3]} if card_id == "pl_stubborn" else {location}
        if card_id == "fr_maginot":
            locations = set(_location_tokens(effect.get("target")))
        if locations and location in locations:
            return 10
    return 0


def register_air_raid(card_state: dict, province: str, duration: int) -> None:
    """Record an air raid on ``province`` for ``duration`` movement phases.

    ``card_state`` is a :class:`CardManager` or its serialized state dict
    (``to_dict()``); the raid lands in ``card_state["air_raids"]`` so it
    survives save/resume.  A snapshot dict must be reloaded into a manager
    (``CardManager.from_dict``) for the raid to take effect in a live game.
    Duration counts movement phases and is decremented by ``begin_phase``.
    """
    province = str(province or "").upper()[:3]
    if not province:
        return
    if isinstance(card_state, dict):
        raids = card_state.setdefault("air_raids", {})
    else:
        raids = getattr(card_state, "air_raids", None)
        if raids is None:
            raids = {}
            card_state.air_raids = raids
    raids[province] = max(0, int(duration))


def air_raid_penalty(game: Any, unit: str) -> int:
    """Return -1 for a unit in an air-raided province, else 0.

    Mirrors :func:`protection_bonus`: the penalty applies to any unit in
    the target province, attacker or defender, because ``_strengths``
    does not distinguish attack from defence.  Reads both the event
    channel (``manager.air_raids``) and active airstrike cards.
    """
    manager = get_card_manager(game)
    location = unit[2:5].upper()
    if int(manager.air_raids.get(location, 0)) > 0:
        return -1
    for effect in manager.active.values():
        if effect.get("kind") == "airstrike" or str(effect.get("card_id", "")).endswith("_airstrike"):
            if str(effect.get("target", "")).upper()[:3] == location:
                return -1
    return 0


def prepare_special_orders(game: Any, orders_by_power: dict[str, list[str]]) -> dict[str, list[str]]:
    """Apply deterministic special-card rewrites before ``Game.set_orders``."""
    manager = get_card_manager(game)
    rewritten = {power: list(orders) for power, orders in orders_by_power.items()}
    soviet = game.powers.get("SOVIET")
    if soviet:
        for effect in manager.active.values():
            if effect.get("card_id") != "su_order227":
                continue
            target = str(effect.get("target", "")).upper()[:3]
            if not target or not any(
                game.map.abuts(unit[0], unit[2:5], "-", target) for unit in soviet.units
            ):
                continue
            for power_name, power in game.powers.items():
                if power_name == "SOVIET":
                    continue
                for index, order in enumerate(rewritten.get(power_name, [])):
                    if len(order.split()) >= 2 and order.split()[1][:3].upper() == target:
                        rewritten[power_name][index] = " ".join(order.split()[:2]) + " H"
                        logger.info("[CARD] SOVIET 生效 斯大林管风琴，%s 的 %s 被改为 H", power_name, order)
    return rewritten
