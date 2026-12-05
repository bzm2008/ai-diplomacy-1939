"""Three-fixes tests (pytest, no LLM calls): the 2026-11-26 repairs.

Layer 1: mechanics fields written in plan / order JSON are recorded
(the trial proved diary-only recording silently dropped 16 attempts).
Layer 2: rejection / unmatched reasons are fed back into a later
phase's context, and the diary / state-update prompts carry the
mechanics keys in their Required JSON.
Two-stage trigger chain: stage 1 moves SIL only; stage 2 needs a later
phase + 1 Soviet gold (see test_germany_buff.py for the full chain).

Usage: cd <repo> && <venv>/bin/python -m pytest tools/test_three_fixes.py -q
"""
import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("DIP_MECHANICS_SEED", "42")
os.environ.setdefault("DIP_FOCUS_TREES", "1")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

import ai_diplomacy.clients as clients_mod  # noqa: E402
from ai_diplomacy.agent import _record_mechanics_fields  # noqa: E402
from ai_diplomacy.clients import BaseModelClient  # noqa: E402
from ai_diplomacy.game_history import GameHistory  # noqa: E402
from ai_diplomacy.mechanics import (  # noqa: E402
    get_mechanics_manager,
    mechanics_context_for_power,
)
from ai_diplomacy.utils import gather_possible_orders, get_valid_orders  # noqa: E402


def fresh_game():
    g = Game(map_name="europe1937-v2")
    get_mechanics_manager(g)
    return g


def set_stock(mgr, power, production=0, gold=0):
    mgr.resources.stock[power] = {"production": production, "gold": gold}


# ---------------------------------------------------------------------------
# Layer 1: order JSON
# ---------------------------------------------------------------------------

def test_focus_start_from_order_json_recorded(monkeypatch):
    """The trial's smoking gun: a focus_start written in the order JSON
    must reach the focus registry (before the fix it was dropped)."""
    canned = '{"orders": ["A BER H"], "focus_start": "rhineland"}'

    async def fake_run_llm_and_log(**kwargs):
        return canned

    monkeypatch.setattr(clients_mod, "run_llm_and_log", fake_run_llm_and_log)
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    set_stock(mgr, "GERMANY", production=2)
    gh = GameHistory()
    client = BaseModelClient("test-model")
    possible = gather_possible_orders(g, "GERMANY")

    result = asyncio.run(get_valid_orders(
        g, client, g.get_state(), "GERMANY", possible, gh, {}, phase="S1937M",
    ))
    assert result.get("mechanics", {}).get("focus_start") == "rhineland"
    _record_mechanics_fields(g, "GERMANY", result.get("mechanics") or {})
    assert mgr.focus_state.get("GERMANY", {}).get("current") == "rhineland"
    assert mgr.focus_state["GERMANY"]["started_phase"] == "S1937M"
    assert mgr.resources.stock_of("GERMANY")["production"] == 1  # cost 1, once


def test_focus_start_from_plan_json_recorded():
    """Same channel, plan side: a focus_start in an embedded plan JSON
    block must reach the registry."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    set_stock(mgr, "GERMANY", production=2)
    client = BaseModelClient("test-model")
    plan = (
        "本阶段计划：先点莱茵兰，稳住西线。\n"
        "```json\n"
        '{"focus_start": "rhineland", "orders": ["A BER H"]}\n'
        "```\n"
    )
    fields = client._extract_mechanics_fields(plan, "GERMANY")
    assert isinstance(fields, dict) and fields.get("focus_start") == "rhineland"
    _record_mechanics_fields(g, "GERMANY", fields)
    assert mgr.focus_state.get("GERMANY", {}).get("current") == "rhineland"
    assert mgr.resources.stock_of("GERMANY")["production"] == 1


def test_focus_same_phase_rerecord_idempotent():
    """Plan + order + diary can carry the same focus_start in one phase:
    the second recording must not deduct again or cry rejection."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    set_stock(mgr, "GERMANY", production=2)
    fields = {"focus_start": "rhineland"}
    _record_mechanics_fields(g, "GERMANY", fields)
    _record_mechanics_fields(g, "GERMANY", fields)
    assert mgr.focus_state["GERMANY"]["current"] == "rhineland"
    assert mgr.resources.stock_of("GERMANY")["production"] == 1
    assert not mgr.mechanics_feedback.get("GERMANY")


# ---------------------------------------------------------------------------
# Layer 2: feedback into a later phase's context
# ---------------------------------------------------------------------------

def test_focus_rejection_feedback_next_phase_only():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    set_stock(mgr, "GERMANY", production=0)
    _record_mechanics_fields(g, "GERMANY", {"focus_start": "rhineland"})
    assert mgr.focus_state.get("GERMANY", {}).get("current") is None
    gh = GameHistory()
    ctx_same = mechanics_context_for_power(g, gh, "GERMANY", {}, "S1937M")
    assert "上阶段反馈" not in ctx_same
    ctx_next = mechanics_context_for_power(g, gh, "GERMANY", {}, "F1937M")
    assert "上阶段反馈" in ctx_next
    assert "rhineland" in ctx_next
    # Consumed once: a further take finds nothing.
    assert mgr.take_mechanics_feedback("GERMANY", "F1937M") == []


def test_treaty_diary_offer_plus_order_accept_forms_cross_phase():
    """Spain-France case: diary offer in one phase, order accept in the
    next, matched at the next phase's post-diary resolve_pending."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    peace = mgr.peace
    # S1937M diary: GERMANY offers SOVIET a public treaty.
    _record_mechanics_fields(
        g, "GERMANY", {"treaty_offer": {"target": "SOVIET", "type": "public"}}
    )
    peace.resolve_pending(g, "S1937M")
    assert peace.treaties.treaty_between("GERMANY", "SOVIET") is None
    # F1937M orders: SOVIET accepts.
    _record_mechanics_fields(
        g, "SOVIET", {"treaty_accept": {"target": "GERMANY", "type": "public"}}
    )
    peace.resolve_pending(g, "F1937M")
    assert peace.treaties.treaty_between("GERMANY", "SOVIET") is not None


def test_treaty_unmatched_offer_feedback_and_same_phase_guard():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    peace = mgr.peace
    peace.record_fields(
        g, "GERMANY", {"treaty_offer": {"target": "SOVIET", "type": "public"}}, mgr
    )
    # Same phase: the offer may still be accepted in orders later in the
    # phase, so no feedback yet (no crying wolf).
    peace.resolve_pending(g, "S1937M")
    assert mgr.take_mechanics_feedback("GERMANY", "S1937M") == []
    # Next phase, still unmatched: feedback is queued, time-qualified.
    # It is recorded at the F1937M settlement, so it surfaces in a phase
    # LATER than F1937M (S1938M), never in the recording phase itself.
    peace.resolve_pending(g, "F1937M")
    assert mgr.take_mechanics_feedback("GERMANY", "F1937M") == []
    texts = mgr.take_mechanics_feedback("GERMANY", "S1938M")
    assert len(texts) == 1
    assert "SOVIET" in texts[0] and "尚未接受" in texts[0]
    assert "F1937M" in texts[0]


def test_treaty_feedback_dropped_when_treaty_forms():
    """A queued 'not yet accepted' note is dropped once the treaty forms,
    so the model is never told a stale failure."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    peace = mgr.peace
    peace.record_fields(
        g, "GERMANY", {"treaty_offer": {"target": "SOVIET", "type": "public"}}, mgr
    )
    peace.resolve_pending(g, "S1937M")
    peace.resolve_pending(g, "F1937M")
    assert mgr.mechanics_feedback.get("GERMANY")
    peace.record_fields(
        g, "SOVIET", {"treaty_accept": {"target": "GERMANY", "type": "public"}}, mgr
    )
    peace.resolve_pending(g, "F1937M")
    assert peace.treaties.treaty_between("GERMANY", "SOVIET") is not None
    assert not mgr.mechanics_feedback.get("GERMANY")


# ---------------------------------------------------------------------------
# Layer 1+2: resource transfers (plan JSON -> winter execution)
# ---------------------------------------------------------------------------

def test_resource_transfer_from_plan_json_executes_at_winter():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    client = BaseModelClient("test-model")
    plan = (
        "支援英国：转 1 点生产力。\n"
        "```json\n"
        '{"resource_transfer": {"target": "BRITAIN", "resource": "production", "amount": 1}}\n'
        "```\n"
    )
    fields = client._extract_mechanics_fields(plan, "USA")
    assert fields["resource_transfer"]["target"] == "BRITAIN"
    _record_mechanics_fields(g, "USA", fields)
    assert len(res.pending_transfers) == 1
    res.begin_winter(g, "W1937A")
    assert res.transfers_log[0]["status"] == "executed"
    # BRITAIN: 0 + 1 (transfer) + 1 (winter floor) = 2 -> +1 build.
    assert res.build_bonus("BRITAIN") == 1
    # Control game without a transfer: BRITAIN gets only the floor.
    g2 = fresh_game()
    res2 = get_mechanics_manager(g2).resources
    res2.begin_winter(g2, "W1937A")
    assert res2.build_bonus("BRITAIN") == 0


def test_duplicate_transfer_declared_once():
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    fields = {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 1}}
    _record_mechanics_fields(g, "USA", fields)
    _record_mechanics_fields(g, "USA", fields)
    assert len(mgr.resources.pending_transfers) == 1


def test_transfer_route_blocked_feedback():
    """SPLIT_A has no units or centres, so no route exists at all: the
    winter execution voids the transfer and tells the sender why."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    set_stock(mgr, "SPLIT_A", gold=2)
    _record_mechanics_fields(
        g, "SPLIT_A",
        {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 1}},
    )
    assert len(res.pending_transfers) == 1
    res.begin_winter(g, "W1937A")
    assert res.transfers_log[0]["status"] == "blocked"
    texts = mgr.take_mechanics_feedback("SPLIT_A", "S1938M")
    assert len(texts) == 1 and "路线不通" in texts[0]


def test_transfer_stock_short_at_execution_feedback():
    """Recorded when stock was enough, drained before winter: the
    execution blocks and the sender is told."""
    g = fresh_game()
    mgr = get_mechanics_manager(g)
    res = mgr.resources
    _record_mechanics_fields(
        g, "USA",
        {"resource_transfer": {"target": "BRITAIN", "resource": "gold", "amount": 2}},
    )
    assert len(res.pending_transfers) == 1
    set_stock(mgr, "USA", production=2, gold=0)  # drained before winter
    res.begin_winter(g, "W1937A")
    assert res.transfers_log[0]["status"] == "blocked"
    texts = mgr.take_mechanics_feedback("USA", "S1938M")
    assert len(texts) == 1 and "存量不足" in texts[0]


# ---------------------------------------------------------------------------
# Layer 2: prompts carry the mechanics keys (regression: the trial's
# prompts only mentioned them in an appendix, so models never wrote them)
# ---------------------------------------------------------------------------

def test_prompts_carry_mechanics_keys():
    base = REPO / "ai_diplomacy"
    for rel in (
        "prompts_1937/negotiation_diary_prompt.txt",
        "prompts_1937/state_update_prompt.txt",
        "prompts/negotiation_diary_prompt.txt",
        "prompts/state_update_prompt.txt",
        "prompts/formatting/format_negotiation_diary.txt",
        "prompts/formatting/format_state_update.txt",
    ):
        text = (base / rel).read_text()
        for key in (
            "focus_start", "treaty_offer", "treaty_accept",
            "resource_transfer", "convert_production", "restore_card",
        ):
            assert key in text, f"{rel} missing {key}"
