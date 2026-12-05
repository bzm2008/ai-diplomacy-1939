"""Resource economy for the next game (europe1937-v2): production + gold.

Two resources, settled only in winter (``begin_winter``), read-only afterwards:

- **Production**: each occupied resource province yields 1 point of its
  kind each winter (industrial -> production, financial -> gold); every
  power also gets a +1 production floor. New York is the only resource
  supply centre (financial): it yields to whoever owns the centre.
  A claimed province yields to its claimer unless another power's unit
  occupies it at winter start (occupation beats claim; registration is
  done by ``peace_systems.resolve_resource_claims``).
- **Conversion**: at winter start, ``min(stock.production // 2, 2)``
  becomes that winter's fixed ``active_build_bonus`` (the spent
  production is deducted, the odd remainder stays). Gold converts 1:1
  into production when declared (``convert_production``), so 2 gold
  transitively buys +1 build inside the same +2 cap.
- **Trade**: declared transfers (``resource_transfer``) execute at the
  next winter start, after a map route check (land + sea provinces;
  a route crossing a land province owned by a power hostile to the
  sender or the recipient is void, nothing is deducted). Only declared
  transfers execute; promises in letters do not.
- **Card restore**: 3 gold restores one fully used card of the power,
  once per power per game (``restore_card``).

State lives under ``mechanics_state["resources"]`` (registered in
``MechanicsManager``), so checkpoints and saves carry it whole. The one
extra key beyond the §3.1 shape is ``pending_conversions``: a gold
conversion declared in a movement-phase diary must survive a
mid-phase checkpoint until the next winter executes it.
"""

from __future__ import annotations

import logging
from collections import deque
from typing import Any, Optional

from .mechanics import (
    ALL_1937_POWERS,
    RESERVE_POWERS,
    current_phase_of,
    phase_year,
    unit_loc,
)

logger = logging.getLogger(__name__)

#: Max extra builds per winter from resources (production and gold share it).
MAX_BUILD_BONUS = 2
#: Production points spent per +1 build.
PRODUCTION_PER_BUILD = 2
#: Gold spent to restore one used card (once per power per game).
RESTORE_CARD_COST_GOLD = 3

#: Fresh-game USA stock (only written on a brand-new game, never on resume).
USA_START_STOCK = {"production": 2, "gold": 3}

#: Winter phases that settle resources; the Pacific debuff fires in W1942A.
PACIFIC_DEBUFF_PHASE = "W1942A"

RESOURCE_KIND_TO_STOCK_KEY = {"industrial": "production", "financial": "gold"}


def _registry() -> tuple[dict[str, str], dict[str, str]]:
    """Return ({resource province: kind}, {resource centre: kind}).

    Prefers ``resource_data.load_resource_registry`` (the v2 JSON); falls
    back to the built-in table in ``peace_systems`` if that fails.
    """
    try:
        from .resource_data import load_resource_registry

        data = load_resource_registry()
        provinces = dict(data.get("provinces") or {})
        centers = dict(data.get("center_resources") or {})
        if provinces:
            return provinces, centers
    except Exception as exc:  # half-landed registry: fall back, loudly
        logger.warning("[资源] resource_data 加载失败，用内置资源省表：%s", exc)
    from .peace_systems import CENTER_RESOURCES, RESOURCE_PROVINCES

    return dict(RESOURCE_PROVINCES), dict(CENTER_RESOURCES)


def _as_int(value: Any) -> Optional[int]:
    """Strict int coercion for diary JSON: bools and non-integers rejected."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _centers_owner(game: Any) -> dict[str, str]:
    return {
        str(c).upper()[:3]: name
        for name, power in (getattr(game, "powers", {}) or {}).items()
        for c in (getattr(power, "centers", None) or [])
    }


def _unit_locations(game: Any) -> dict[str, str]:
    occupants: dict[str, str] = {}
    for name, power in (getattr(game, "powers", {}) or {}).items():
        for unit in (getattr(power, "units", None) or []):
            occupants.setdefault(unit_loc(str(unit)), name)
    return occupants


class ResourceManager:
    """Owns the resource ledger. JSON-serializable via to_dict/from_dict."""

    def __init__(self, data: Optional[dict] = None):
        data = data or {}
        registry_provinces, registry_centers = _registry()
        self._registry_provinces = dict(registry_provinces)
        self._registry_centers = dict(registry_centers)
        # In-memory only: guards a double begin_winter for one phase in a
        # single process (resume skips phase start, so this never needs to
        # survive a save). Deliberately NOT in to_dict.
        self._last_begin_phase: Optional[str] = None
        if data.get("stock") is not None:
            self.stock: dict[str, dict[str, int]] = {
                str(power): {
                    "production": max(0, int((entry or {}).get("production", 0))),
                    "gold": max(0, int((entry or {}).get("gold", 0))),
                }
                for power, entry in (data.get("stock") or {}).items()
                if isinstance(entry, dict)
            }
            for power in ALL_1937_POWERS:
                self.stock.setdefault(power, {"production": 0, "gold": 0})
        else:
            # Fresh game only: every power starts empty except the USA
            # opening stock (3 gold + 2 production). Resume never re-runs
            # this branch: a restored state always carries "stock".
            self.stock = {
                power: {"production": 0, "gold": 0} for power in ALL_1937_POWERS
            }
            self.stock["USA"] = dict(USA_START_STOCK)
        if data.get("provinces") is not None:
            self.provinces: dict[str, dict[str, Any]] = {}
            for code, entry in (data.get("provinces") or {}).items():
                if not isinstance(entry, dict):
                    continue
                self.provinces[str(code).upper()[:3]] = {
                    "kind": str(entry.get("kind") or ""),
                    "owner": entry.get("owner"),
                    "claimer": entry.get("claimer"),
                }
            for code, kind in {**registry_provinces, **registry_centers}.items():
                self.provinces.setdefault(
                    code, {"kind": kind, "owner": None, "claimer": None}
                )
        else:
            self.provinces = {
                code: {"kind": kind, "owner": None, "claimer": None}
                for code, kind in {**registry_provinces, **registry_centers}.items()
            }
        self.active_build_bonus: dict[str, int] = {
            str(k): int(v) for k, v in (data.get("active_build_bonus") or {}).items()
        }
        self.active_gold_spend: dict[str, int] = {
            str(k): int(v) for k, v in (data.get("active_gold_spend") or {}).items()
        }
        self.pending_transfers: list[dict] = [
            dict(t) for t in (data.get("pending_transfers") or [])
        ]
        self.transfers_log: list[dict] = [
            dict(t) for t in (data.get("transfers_log") or [])
        ]
        self.war_pairs: dict[str, list[list[str]]] = {
            str(year): [[str(a), str(b)] for a, b in (pairs or [])]
            for year, pairs in (data.get("war_pairs") or {}).items()
        }
        self.card_restores: dict[str, dict[str, Any]] = {
            str(k): dict(v) for k, v in (data.get("card_restores") or {}).items()
            if isinstance(v, dict)
        }
        self.pending_conversions: dict[str, int] = {
            str(k): int(v) for k, v in (data.get("pending_conversions") or {}).items()
        }

    def to_dict(self) -> dict:
        return {
            "stock": {
                power: dict(entry) for power, entry in self.stock.items()
            },
            "provinces": {
                code: dict(entry) for code, entry in self.provinces.items()
            },
            "active_build_bonus": dict(self.active_build_bonus),
            "active_gold_spend": dict(self.active_gold_spend),
            "pending_transfers": [dict(t) for t in self.pending_transfers],
            "transfers_log": [dict(t) for t in self.transfers_log],
            "war_pairs": {
                year: [list(pair) for pair in pairs]
                for year, pairs in self.war_pairs.items()
            },
            "card_restores": {
                power: dict(entry) for power, entry in self.card_restores.items()
            },
            "pending_conversions": dict(self.pending_conversions),
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "ResourceManager":
        return cls(data or {})

    # -- pure queries ------------------------------------------------------

    def stock_of(self, power: str) -> dict[str, int]:
        entry = self.stock.get(str(power).upper(), {})
        return {
            "production": max(0, int(entry.get("production", 0))),
            "gold": max(0, int(entry.get("gold", 0))),
        }

    def build_bonus(self, power: str) -> int:
        """This winter's fixed resource build bonus (pure query).

        Read by ``MechanicsManager.adjust_build_balance``; the value is
        fixed by ``begin_winter`` and never changes mid-winter.
        """
        return int(self.active_build_bonus.get(str(power).upper(), 0))

    def projected_build_bonus(self, power: str) -> int:
        """Builds the current production stock would buy (movement-phase
        projection for prompts; the real number is fixed at winter start)."""
        return min(self.stock_of(power)["production"] // PRODUCTION_PER_BUILD, MAX_BUILD_BONUS)

    def spend_production(self, power: str, amount: int) -> bool:
        """Deduct production points (hook for the focus-tree caller, which
        pays 1 production per focus). Returns False when unaffordable."""
        power = str(power).upper()
        amount = int(amount)
        if amount < 0 or self.stock_of(power)["production"] < amount:
            return False
        self.stock.setdefault(power, {"production": 0, "gold": 0})["production"] -= amount
        return True

    def _credit(self, power: str, resource: str, amount: int) -> None:
        entry = self.stock.setdefault(
            str(power).upper(), {"production": 0, "gold": 0}
        )
        entry[resource] = max(0, int(entry.get(resource, 0)) + int(amount))

    # -- war pairs (hostility: attacked each other this year) --------------

    def record_attacks(self, attacks: list[dict], phase: str) -> None:
        """Record this movement phase's attacks as this year's war pairs.

        Called after ``detect_attacks`` each phase. Only the current
        year's bucket is kept: the first record of a new year drops the
        old bucket (the "cleared each spring" rule). ``attacks`` uses
        the ``detect_attacks`` record shape (attacker / owner / occupant).
        """
        year = phase_year(phase)
        if year is None:
            return
        bucket = self.war_pairs.get(str(year), [])
        self.war_pairs = {str(year): bucket}
        seen = {tuple(sorted(pair)) for pair in bucket}
        for attack in attacks or []:
            attacker = attack.get("attacker")
            other = attack.get("owner") or attack.get("occupant")
            if not attacker or not other or attacker == other:
                continue
            pair = tuple(sorted((str(attacker).upper(), str(other).upper())))
            if pair not in seen:
                seen.add(pair)
                bucket.append([pair[0], pair[1]])
                logger.info("[资源] 交战记录：%s 与 %s（%d 年）", pair[0], pair[1], year)

    def _hostile(self, a: str, b: str, year: Optional[int]) -> bool:
        if year is None:
            return False
        pair = sorted((str(a).upper(), str(b).upper()))
        return pair in [sorted(p) for p in self.war_pairs.get(str(year), [])]

    # -- diary / state-update declarations ---------------------------------

    def record_fields(self, game: Any, power_name: str, parsed_data: Any, manager: Any = None) -> None:
        """Record resource diary fields (tolerant: bad input is logged and
        ignored, never raised). Called from ``agent._record_mechanics_fields``
        for negotiation diaries and state updates alike."""
        if not isinstance(parsed_data, dict):
            return
        power_name = str(power_name).upper()
        phase = current_phase_of(game)

        def _fb(text: str) -> None:
            # Three-fixes layer 2: rejection reasons go back into the next
            # phase's context via the manager's feedback store, not only
            # into the server log.
            mgr = manager if manager is not None else getattr(game, "mechanics_manager", None)
            add = getattr(mgr, "add_mechanics_feedback", None)
            if add is None:
                return
            try:
                add(power_name, text, phase)
            except Exception:
                pass

        value = parsed_data.get("resource_transfer")
        if isinstance(value, dict):
            target = str(value.get("target", "")).upper()
            resource = str(value.get("resource", "")).lower()
            amount = _as_int(value.get("amount"))
            powers = getattr(game, "powers", {}) or {}
            if target == power_name or target not in powers:
                logger.info("[资源] %s 转让目标无效，已忽略：%r", power_name, value)
                _fb("资源转让被拒：转让目标无效，已忽略")
            elif resource not in ("production", "gold"):
                logger.info("[资源] %s 转让资源种类无效，已忽略：%r", power_name, value)
                _fb("资源转让被拒：转让资源种类无效（只能是 production 或 gold），已忽略")
            elif amount is None or amount <= 0:
                logger.info("[资源] %s 转让数量无效，已忽略：%r", power_name, value)
                _fb("资源转让被拒：转让数量无效，已忽略")
            else:
                stock = self.stock_of(power_name)
                pending_out = sum(
                    int(t.get("amount", 0))
                    for t in self.pending_transfers
                    if t.get("from") == power_name and t.get("resource") == resource
                )
                if stock[resource] - pending_out < amount:
                    logger.info(
                        "[资源] %s 转让 %d 点%s 存量不足（现 %d，已申报转出 %d），已忽略",
                        power_name, amount, resource, stock[resource], pending_out,
                    )
                    _fb(
                        f"资源转让被拒：转让 {amount} 点{resource}给 {target} 存量不足"
                        f"（现 {stock[resource]}，已申报转出 {pending_out}），已忽略"
                    )
                elif any(
                    t.get("from") == power_name and t.get("to") == target
                    and t.get("resource") == resource and int(t.get("amount", 0)) == amount
                    for t in self.pending_transfers
                ):
                    # Same transfer re-recorded from another channel in the
                    # same window (plan + orders + diary): already pending,
                    # not a second transfer.
                    logger.debug(
                        "[资源] %s 转让 %d 点%s给 %s 已申报过，重复记录忽略",
                        power_name, amount, resource, target,
                    )
                else:
                    self.pending_transfers.append(
                        {
                            "phase": phase,
                            "from": power_name,
                            "to": target,
                            "resource": resource,
                            "amount": amount,
                        }
                    )
                    logger.info(
                        "[资源] %s 申报转让 %d 点%s给 %s（下个冬季执行）",
                        power_name, amount, resource, target,
                    )

        if "convert_production" in parsed_data:
            amount = _as_int(parsed_data.get("convert_production"))
            if power_name in self.pending_conversions:
                logger.info("[资源] %s 本冬已申报过黄金兑换，重复申报忽略", power_name)
            elif amount is None or amount <= 0:
                logger.info("[资源] %s 黄金兑换数量无效，已忽略：%r", power_name, parsed_data.get("convert_production"))
                _fb("黄金兑换被拒：兑换数量无效，已忽略")
            else:
                stock = self.stock_of(power_name)
                pending_gold_out = sum(
                    int(t.get("amount", 0))
                    for t in self.pending_transfers
                    if t.get("from") == power_name and t.get("resource") == "gold"
                )
                # Transfers execute before conversions in begin_winter, so
                # gold already promised to this power counts as cover.
                pending_gold_in = sum(
                    int(t.get("amount", 0))
                    for t in self.pending_transfers
                    if t.get("to") == power_name and t.get("resource") == "gold"
                )
                if stock["gold"] + pending_gold_in - pending_gold_out < amount:
                    logger.info(
                        "[资源] %s 黄金兑换 %d 存量不足（现 %d，将转入 %d，已申报转出 %d），已忽略",
                        power_name, amount, stock["gold"], pending_gold_in, pending_gold_out,
                    )
                    _fb(
                        f"黄金兑换被拒：兑换 {amount} 黄金存量不足"
                        f"（现 {stock['gold']}，将转入 {pending_gold_in}，已申报转出 {pending_gold_out}），已忽略"
                    )
                else:
                    self.pending_conversions[power_name] = amount
                    logger.info("[资源] %s 申报黄金兑换：%d 黄金换生产力（下个冬季执行）", power_name, amount)

        restore = parsed_data.get("restore_card")
        if isinstance(restore, str) and restore.strip():
            self._record_restore(game, power_name, restore.strip(), phase)

    def _record_restore(self, game: Any, power_name: str, card_id: str, phase: str) -> None:
        def _fb(text: str) -> None:
            mgr = getattr(game, "mechanics_manager", None)
            add = getattr(mgr, "add_mechanics_feedback", None)
            if add is None:
                return
            try:
                add(power_name, text, phase)
            except Exception:
                pass

        if power_name in self.card_restores:
            logger.info(
                "[资源] %s 已用过每局一次的卡牌恢复（%s），本次忽略",
                power_name, self.card_restores[power_name].get("card_id"),
            )
            _fb("卡牌恢复被拒：每局每国只能恢复一次，你已用过")
            return
        if self.stock_of(power_name)["gold"] < RESTORE_CARD_COST_GOLD:
            logger.info(
                "[资源] %s 黄金不足，无法恢复卡牌（需 3 黄金，现 %d）",
                power_name, self.stock_of(power_name)["gold"],
            )
            _fb(
                f"卡牌恢复被拒：黄金不足（需 3 黄金，现 {self.stock_of(power_name)['gold']}）"
            )
            return
        try:
            from .cards import get_card_manager

            card_manager = get_card_manager(game)
        except Exception as exc:
            logger.warning("[资源] %s 恢复卡牌取卡牌管理器失败：%s", power_name, exc)
            return
        ok, reason = card_manager.restore_card(power_name, card_id)
        if not ok:
            logger.info("[资源] %s 恢复卡牌 %s 失败：%s", power_name, card_id, reason)
            _fb(f"卡牌恢复被拒：{card_id}，原因：{reason}")
            return
        self.stock.setdefault(power_name, {"production": 0, "gold": 0})["gold"] -= RESTORE_CARD_COST_GOLD
        self.card_restores[power_name] = {"card_id": card_id.lower(), "phase": phase}
        logger.info("[资源] %s 花 3 黄金恢复卡牌 %s", power_name, card_id)

    def diary_instructions(self, game: Any, power_name: str) -> str:
        return (
            "资源申报（写在日记/状态 JSON 里，全部可选）："
            "\"resource_transfer\": {\"target\": \"国家代码\", \"resource\": \"production\"|\"gold\", \"amount\": 数量}："
            "向对方转让资源，下个冬季结算时执行；路线须走得通（陆地省加海洋省；今年内与你或对方交战过的国家所有的陆地省视为不通，会绕路；只有完全走不通，当季才作废，双方都不扣），"
            "只有申报的转让才执行，信件里的口头承诺不算。"
            "\"convert_production\": 黄金数：把黄金 1:1 换成生产力，每冬最多申报一次，下个冬季结算时执行；"
            "生产力每 2 点自动换 +1 建造名额（每冬上限 +2）。"
            "\"restore_card\": \"卡牌 id\"：花 3 黄金恢复一张你已用完的卡牌，每局每国只能恢复一次。"
        )

    # -- prompts -------------------------------------------------------------

    def own_stock_text(self, power_name: str) -> str:
        """This power's exact stock (own context only; never broadcast)."""
        stock = self.stock_of(power_name)
        return (
            f"资源存量（仅你可见）：生产力 {stock['production']}，"
            f"黄金 {stock['gold']}。"
        )

    # -- winter settlement ---------------------------------------------------

    def begin_winter(self, game: Any, phase: str) -> None:
        """Winter settlement, in fixed order: (1) execute pending
        transfers, (2) execute declared gold conversions, (3) settle
        occupation (claims first, occupation beats claim, NYC by centre
        owner), (4) pay production (+1 floor, Italy-Germany treaty +1
        each, Romania-puppet +1 to Germany, Pacific debuff in W1942A),
        (5) fix this winter's build bonus and deduct the spent
        production. Peace winters (1937-38) produce as well."""
        if self._last_begin_phase == phase:
            logger.info("[资源] %s 已结算过，跳过重复 begin_winter", phase)
            return
        self._last_begin_phase = phase
        self.active_build_bonus = {}
        self.active_gold_spend = {}
        self._execute_transfers(game, phase)
        self._execute_conversions(game, phase)

        try:
            from .peace_systems import resolve_resource_claims

            claim_records = resolve_resource_claims(game, {"provinces": self.provinces})
        except Exception as exc:
            logger.warning("[资源] 认领结算失败：%s", exc)
            claim_records = []
        claim_recipient = {
            str(r.get("province")): str(r.get("recipient"))
            for r in claim_records
            if r.get("recipient")
        }
        occupants = _unit_locations(game)
        centers_owner = _centers_owner(game)
        recipients: dict[str, Optional[str]] = {}
        for code, entry in self.provinces.items():
            if code in self._registry_centers:
                recipient = centers_owner.get(code)
            elif code in claim_recipient:
                recipient = claim_recipient[code]
            else:
                recipient = occupants.get(code)
            entry["owner"] = recipient
            recipients[code] = recipient

        for code, recipient in recipients.items():
            if recipient is None:
                continue
            kind = self.provinces[code].get("kind")
            key = RESOURCE_KIND_TO_STOCK_KEY.get(kind)
            if key is None:
                continue
            self._credit(recipient, key, 1)
        for power in list(getattr(game, "powers", {}) or {}):
            self._credit(power, "production", 1)

        manager = getattr(game, "mechanics_manager", None)
        if manager is not None:
            try:
                if manager.peace.treaties.treaty_between("ITALY", "GERMANY") is not None:
                    self._credit("ITALY", "production", 1)
                    self._credit("GERMANY", "production", 1)
                    logger.info("[资源] 意德同盟：双方本冬各 +1 生产力")
            except Exception as exc:
                logger.warning("[资源] 意德同盟加成读取失败：%s", exc)
            try:
                if manager.puppets.overlord_of("ROMANIA") == "GERMANY":
                    self._credit("GERMANY", "production", 1)
                    logger.info("[资源] 罗马尼亚傀儡：德国本冬 +1 生产力")
            except Exception as exc:
                logger.warning("[资源] 罗马尼亚傀儡加成读取失败：%s", exc)
            if phase == PACIFIC_DEBUFF_PHASE:
                try:
                    if manager.events.consume_pacific_debuff():
                        stock = self.stock.setdefault("USA", {"production": 0, "gold": 0})
                        stock["production"] = max(0, int(stock.get("production", 0)) - 1)
                        logger.info("[资源] 太平洋战争牵制：美国本冬生产力 -1")
                except Exception as exc:
                    logger.warning("[资源] 太平洋减益消费失败：%s", exc)

        # Focus-tree winter grants (next game, DIP_FOCUS_TREES=1):
        # completed focuses pay +1 production / +1 gold each winter inside
        # their year window (five_year_plan, north_africa, imperial_preference,
        # opportunist). Same position and pattern as the treaty/puppet
        # credits above: credited here, before the conversion below turns
        # production into this winter's fixed build bonus. Skipped entirely
        # when the switch is off; build_bonus effects are NOT paid here --
        # they are read as a pure query by adjust_build_balance.
        try:
            from .focus_trees import active_effects
            from .mechanics import focus_trees_enabled

            _mgr = getattr(game, "mechanics_manager", None)
            if _mgr is not None and focus_trees_enabled():
                _year = phase_year(phase)
                if _year is not None:
                    _state = getattr(_mgr, "focus_state", None) or {}
                    for _power in sorted(_state):
                        _completed = ((_state.get(_power) or {}).get("completed") or [])
                        for _eff in active_effects(_power, _completed, _year):
                            if _eff.get("season") not in (None, "winter"):
                                continue
                            if _eff.get("type") == "production_bonus":
                                self._credit(_power, "production", int(_eff.get("value") or 0))
                                logger.info(
                                    "[国策] %s 国策每冬 +1 生产力（%s）", _power, phase)
                            elif _eff.get("type") == "gold_bonus":
                                self._credit(_power, "gold", int(_eff.get("value") or 0))
                                logger.info(
                                    "[国策] %s 国策每冬 +1 黄金（%s）", _power, phase)
        except Exception as exc:
            logger.warning("[国策] 冬季国策发钱失败：%s", exc)

        for power in sorted(self.stock):
            production = self.stock[power]["production"]
            bonus = min(production // PRODUCTION_PER_BUILD, MAX_BUILD_BONUS)
            self.active_build_bonus[power] = bonus
            self.stock[power]["production"] = production - PRODUCTION_PER_BUILD * bonus
        logger.info("[资源] %s 结算完成：建造加成 %s", phase, self.active_build_bonus)

    def complete_winter(self) -> None:
        """Clear this winter's fixed numbers (end of the adjustment phase)."""
        self.active_build_bonus = {}
        self.active_gold_spend = {}

    def _execute_transfers(self, game: Any, phase: str) -> None:
        def _fb(power: str, text: str) -> None:
            # Three-fixes layer 2: a transfer voided at winter execution
            # (route blocked / stock short) is reported back to the sender
            # in a later phase's context, not only into the server log.
            mgr = getattr(game, "mechanics_manager", None)
            add = getattr(mgr, "add_mechanics_feedback", None)
            if add is None:
                return
            try:
                add(power, text, phase)
            except Exception:
                pass

        year = phase_year(phase)
        pending = self.pending_transfers
        self.pending_transfers = []
        for transfer in pending:
            sender = str(transfer.get("from", "")).upper()
            recipient = str(transfer.get("to", "")).upper()
            resource = str(transfer.get("resource", ""))
            amount = int(transfer.get("amount", 0))
            reason = self._route_blocked(game, sender, recipient, year)
            if reason is not None:
                self.transfers_log.append(
                    {**transfer, "executed_phase": phase, "status": "blocked", "note": reason}
                )
                logger.info("[资源] 转让作废：%s 转 %d 点%s给 %s（%s）", sender, amount, resource, recipient, reason)
                _fb(sender, f"你转让给 {recipient} 的 {amount} 点{resource}因路线不通作废（{reason}）")
                continue
            stock = self.stock_of(sender)
            if stock.get(resource, 0) < amount:
                note = f"{sender} 存量不足（{resource} {stock.get(resource, 0)} < {amount}）"
                self.transfers_log.append(
                    {**transfer, "executed_phase": phase, "status": "blocked", "note": note}
                )
                logger.info("[资源] 转让作废：%s 转 %d 点%s给 %s（%s）", sender, amount, resource, recipient, note)
                _fb(sender, f"你转让给 {recipient} 的 {amount} 点{resource}执行时存量不足作废")
                continue
            self.stock.setdefault(sender, {"production": 0, "gold": 0})[resource] -= amount
            self._credit(recipient, resource, amount)
            self.transfers_log.append(
                {**transfer, "executed_phase": phase, "status": "executed"}
            )
            logger.info("[资源] 转让执行：%s 转 %d 点%s给 %s", sender, amount, resource, recipient)

    def _execute_conversions(self, game: Any, phase: str) -> None:
        self.active_gold_spend = {}
        for power, amount in list(self.pending_conversions.items()):
            stock = self.stock.setdefault(power, {"production": 0, "gold": 0})
            spend = max(0, min(int(amount), int(stock.get("gold", 0))))
            if spend > 0:
                stock["gold"] -= spend
                stock["production"] += spend
                self.active_gold_spend[power] = spend
                logger.info("[资源] 黄金兑换执行：%s 用 %d 黄金换 %d 生产力", power, spend, spend)
            else:
                logger.info("[资源] 黄金兑换执行：%s 无黄金可用，申报 %d 作废", power, amount)
        self.pending_conversions = {}

    # -- route check (BFS over map adjacency) --------------------------------

    def _route_blocked(self, game: Any, sender: str, recipient: str, year: Optional[int]) -> Optional[str]:
        """Return None when a route exists, else the reason it is void.

        Route = shortest passable path over land + sea provinces (union
        of army and fleet adjacency). Hostile-owned land provinces are
        impassable: the search routes around them. Sea provinces always
        pass. Start/goal provinces are the sender's/recipient's unit
        locations and owned centres and are never blocked. Only when no
        passable path exists at all is the transfer void.
        """
        game_map = getattr(game, "map", None)
        if game_map is None:
            return "无地图数据，无法校验路线"
        provs = {
            str(loc).split("/")[0][:3].upper()
            for loc in (getattr(game_map, "locs", None) or [])
            if len(str(loc).split("/")[0]) == 3
        }
        if not provs:
            return "无地图数据，无法校验路线"
        centers_owner = _centers_owner(game)
        occupants = _unit_locations(game)
        starts = {
            p for p in provs
            if centers_owner.get(p) == sender or occupants.get(p) == sender
        }
        goals = {
            p for p in provs
            if centers_owner.get(p) == recipient or occupants.get(p) == recipient
        }
        if not starts:
            return f"{sender} 在棋盘上无起点（无单位、无中心）"
        if not goals:
            return f"{recipient} 在棋盘上无终点（无单位、无中心）"
        if starts & goals:
            return None
        # Deterministic BFS: adjacency lists are sorted, so the shortest
        # path (and the province named in a blockage note) never depends
        # on the hash seed of the province set.
        adjacency: dict[str, list[str]] = {}
        for src in provs:
            adjacency[src] = sorted(
                dst for dst in provs
                if dst != src and game_map.abuts("?", src, "-", dst)
            )
        loc_type = getattr(game_map, "loc_type", {}) or {}

        def is_water(code: str) -> bool:
            if loc_type.get(code) == "WATER":
                return True
            return any(
                kind == "WATER"
                for loc, kind in loc_type.items()
                if str(loc).split("/")[0][:3].upper() == code
            )

        prev: dict[str, Optional[str]] = {s: None for s in starts}
        queue: deque[str] = deque(sorted(starts))
        found: Optional[str] = None
        while queue:
            current = queue.popleft()
            if current in goals:
                found = current
                break
            for neighbour in adjacency.get(current, []):
                if neighbour in prev:
                    continue
                # Hostile-owned land is impassable: route around it.
                # Goal provinces are never blocked (a recipient unit may
                # sit in hostile-owned land); sea provinces always pass.
                if not is_water(neighbour) and neighbour not in goals:
                    owner = centers_owner.get(neighbour)
                    if (
                        owner
                        and owner not in (sender, recipient)
                        and (
                            self._hostile(owner, sender, year)
                            or self._hostile(owner, recipient, year)
                        )
                    ):
                        continue
                prev[neighbour] = current
                queue.append(neighbour)
        if found is None:
            return "双方之间无可通行路线（敌对封锁或地图不连通）"
        return None

    # -- narrative (tiers only; exact numbers never go public) ---------------

    @staticmethod
    def tier_of(total: int) -> str:
        if total <= 0:
            return "低"
        if total <= 3:
            return "中"
        return "高"

    def narrative_tier_text(self, game: Any) -> str:
        from .exile import is_active

        totals: dict[str, int] = {}
        for name in (getattr(game, "powers", {}) or {}):
            if name in RESERVE_POWERS and not is_active(game, name):
                continue
            stock = self.stock_of(name)
            totals[name] = stock["production"] + stock["gold"]
        if not totals:
            return ""
        parts = [
            f"{name} {self.tier_of(total)}"
            for name, total in sorted(totals.items(), key=lambda item: (-item[1], item[0]))
        ]
        return "资源档位：" + " / ".join(parts)

    def narrative_transfers_text(self, phase: str) -> str:
        lines = []
        for entry in self.transfers_log:
            if entry.get("executed_phase") != phase:
                continue
            if entry.get("status") == "executed":
                lines.append(
                    f"资源转让：{entry.get('from')} 转 {entry.get('amount')} 点"
                    f"{entry.get('resource')}给 {entry.get('to')}（已执行）。"
                )
            else:
                lines.append(
                    f"资源转让：{entry.get('from')} 转 {entry.get('amount')} 点"
                    f"{entry.get('resource')}给 {entry.get('to')} 未执行"
                    f"（{entry.get('note', '原因未注明')}）。"
                )
        return "\n".join(lines)


def resource_context_for_power(resources: Optional[ResourceManager], power_name: str, phase: Optional[str] = None) -> str:
    """Movement-phase resource block for one power's planning/negotiation
    prompts (appended next to the card context, same movement-only gate).

    Exact stock is also in ``mechanics_context_for_power`` (via
    ``own_stock_text``); it is repeated here so this block is complete
    on its own: exact stock, this winter's convertible builds, and
    declared transfers.
    """
    if resources is None:
        return ""
    power_name = str(power_name).upper()
    lines = ["# 资源"]
    lines.append(resources.own_stock_text(power_name))
    projected = resources.projected_build_bonus(power_name)
    lines.append(
        f"本冬预计可换算建造名额：+{projected}（每 2 点生产力换 +1，上限 +2；"
        "黄金 1:1 换生产力后同样参与换算）。"
    )
    outgoing = [t for t in resources.pending_transfers if t.get("from") == power_name]
    incoming = [t for t in resources.pending_transfers if t.get("to") == power_name]
    if outgoing or incoming:
        parts = []
        for transfer in outgoing:
            parts.append(f"你将转 {transfer.get('amount')} 点{transfer.get('resource')}给 {transfer.get('to')}")
        for transfer in incoming:
            parts.append(f"{transfer.get('from')} 将转 {transfer.get('amount')} 点{transfer.get('resource')}给你")
        lines.append("已申报的转让（下个冬季执行）：" + "；".join(parts) + "。")
    else:
        lines.append("已申报的转让：无。")
    conversion = resources.pending_conversions.get(power_name)
    if conversion:
        lines.append(f"已申报的黄金兑换：{conversion} 黄金换生产力（下个冬季执行）。")
    return "\n".join(lines)
