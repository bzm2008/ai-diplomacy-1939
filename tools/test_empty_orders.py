"""Stub tests: get_orders must accept an empty order list when a power has
NO legal orders at all (e.g. a winter adjustment with centers == units).

Regression: in W1941A Denmark (1 center ICE / 1 unit F SKA) had satisfaction
37, so the -1 satisfaction build modifier pushed its adjustment balance to
-1 and the engine required disbanding 'F SKA D' — but Luna returned
{"orders": []} at temp 0 every time, and strict mode
(DIP_STRICT_MODEL_RESPONSES=1) treated the empty list as a parse failure
and retried forever (300+ calls across stdout33/34/35/36, csv frozen).
Two fixes: (1) accept [] immediately when possible_orders is empty, in
both the empty-parse branch and the invalid-moves branch; (2) cap strict
retries at 5 attempts and fall back (fallback orders / validated moves),
so a deterministic wrong answer can never wedge the game again. Strict
retries are preserved when legal orders DO exist (a model that corrects
itself on the second try still gets through).
"""
import asyncio
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSED = 0


def check(cond, label):
    global PASSED
    assert cond, f"FAIL: {label}"
    PASSED += 1
    print(f"  ok: {label}")


def make_prompts_dir():
    d = tempfile.mkdtemp(prefix="empty_orders_prompts_")
    with open(os.path.join(d, "system_prompt.txt"), "w") as f:
        f.write("You are a test power.")
    return d


PROMPTS = make_prompts_dir()


def make_client():
    from ai_diplomacy.clients import BaseModelClient
    return BaseModelClient("test-model", prompts_dir=PROMPTS)


def run_llm_stub(responses):
    """Return an async fake for run_llm_and_log cycling through responses."""
    calls = []

    async def fake(*args, **kwargs):
        calls.append(1)
        return responses[min(len(calls) - 1, len(responses) - 1)]

    fake.calls = calls
    return fake


def call_get_orders(client, possible, stub):
    import ai_diplomacy.clients as clients_mod
    with patch.object(clients_mod, "run_llm_and_log", stub), \
         patch.object(clients_mod, "construct_order_generation_prompt",
                      return_value="PROMPT"):
        return asyncio.run(client.get_orders(
            game=None, board_state=None, power_name="DENMARK",
            possible_orders=possible, conversation_text=None,
            model_error_stats={}, log_file_path=None, phase="W1941A",
        ))


def test_empty_possible_empty_dict():
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": []}'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={}, conversation_text=None,
                model_error_stats={}, log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=10))
    check(result == [], "strict + possible={} + [] returns []")
    check(len(stub.calls) == 1, "strict + possible={} calls LLM exactly once")


def test_empty_possible_empty_lists():
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": []}'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={"SKA": []}, conversation_text=None,
                model_error_stats={}, log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=10))
    check(result == [], "strict + possible={'SKA': []} + [] returns []")
    check(len(stub.calls) == 1, "strict + possible={'SKA': []} calls LLM exactly once")


def test_empty_possible_hallucinated_move():
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": ["F SKA H"] }'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={}, conversation_text=None,
                model_error_stats={}, log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=10))
    check(result == [], "strict + possible={} + hallucinated move returns []")
    check(len(stub.calls) == 1, "hallucinated move with no legal orders: 1 call")


def test_strict_retry_preserved_when_orders_exist():
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub([
        'PARSABLE OUTPUT:\n{"orders": []}',
        'PARSABLE OUTPUT:\n{"orders": ["A DEN"]}',
    ])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={"DEN": ["A DEN", "F DEN"]},
                conversation_text=None, model_error_stats={},
                log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=15))
    check(result == ["A DEN"], "strict + orders exist: [] then valid -> valid")
    check(len(stub.calls) == 2, "strict + orders exist: retried exactly once")


def test_strict_cap_denmark_disband_case():
    # The live W1941A case: Denmark satisfaction 37 -> build_modifier -1 ->
    # balance -1 -> engine requires disbanding 'F SKA D', but Luna returns
    # [] at temp 0 every time. The cap must stop after 5 attempts and fall
    # back to the disband order instead of looping forever.
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": []}'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={"SKA": ["F SKA D"]},
                conversation_text=None, model_error_stats={},
                log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=30))
    check(result == ["F SKA D"], "strict cap: Denmark [] x5 -> fallback disband")
    check(len(stub.calls) == 5, "strict cap: exactly 5 LLM calls before fallback")


def test_strict_cap_invalid_case():
    # Same cap on the invalid-moves branch: model keeps hallucinating a hold
    # that is not a legal order; after 5 attempts the validated/fallback
    # disband order is used.
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": ["F SKA H"] }'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={"SKA": ["F SKA D"]},
                conversation_text=None, model_error_stats={},
                log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=30))
    check(result == ["F SKA D"], "strict cap (invalid branch): -> fallback disband")
    check(len(stub.calls) == 5, "strict cap (invalid branch): exactly 5 calls")


def test_strict_caps_after_five_attempts():
    # With legal orders available, a model that keeps returning [] is
    # retried (strict mode preserved) but no longer forever: after 5
    # attempts the fallback (first legal order) is used.
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": []}'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={"DEN": ["A DEN", "F DEN"]},
                conversation_text=None, model_error_stats={},
                log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=30))
    check(result == ["A DEN"], "strict cap: always [] -> fallback first order")
    check(len(stub.calls) == 5, "strict cap: exactly 5 calls before fallback")


def test_nonstrict_empty_possible():
    os.environ.pop("DIP_STRICT_MODEL_RESPONSES", None)
    stub = run_llm_stub(['PARSABLE OUTPUT:\n{"orders": []}'])

    async def _call():
        import ai_diplomacy.clients as clients_mod
        with patch.object(clients_mod, "run_llm_and_log", stub), \
             patch.object(clients_mod, "construct_order_generation_prompt",
                          return_value="PROMPT"):
            return await make_client().get_orders(
                game=None, board_state=None, power_name="DENMARK",
                possible_orders={}, conversation_text=None,
                model_error_stats={}, log_file_path=None, phase="W1941A")
    result = asyncio.run(asyncio.wait_for(_call(), timeout=10))
    check(result == [], "non-strict + possible={} + [] returns []")
    check(len(stub.calls) == 1, "non-strict + possible={} calls LLM exactly once")


if __name__ == "__main__":
    test_empty_possible_empty_dict()
    test_empty_possible_empty_lists()
    test_empty_possible_hallucinated_move()
    test_strict_retry_preserved_when_orders_exist()
    test_strict_cap_denmark_disband_case()
    test_strict_cap_invalid_case()
    test_strict_caps_after_five_attempts()
    test_nonstrict_empty_possible()
    print(f"\nALL {PASSED} ASSERTIONS PASSED")
