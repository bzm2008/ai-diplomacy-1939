"""Stub tests: restoring a power's original model after an upgrade card
expires must use the launcher's routed spec, not the bare model id.

Regression: Italy played it_upgrade (S1942M, doubao-seed-2.1-turbo ->
doubao-seed-2.1-pro for 4 phases). At F1943M the countdown hit 0 and
lm_game.py restored with load_model_client(agent.card_original_model_id)
where card_original_model_id is only the BARE name
'doubao-seed-2.1-turbo'. The bare name falls through to the default
OpenAIClient, which raised ValueError("OPENAI_API_KEY missing") and
crashed the game deterministically on every resume (stdout39 + stdout40,
2026-11-16 02:32). Fix: resolve_model_spec() maps the bare id against
the launcher's --models specs (prefix:model@base#key) before loading.
"""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSED = 0


def check(cond, label):
    global PASSED
    assert cond, f"FAIL: {label}"
    PASSED += 1
    print(f"  ok: {label}")


# Fake --models list: same shapes as tools/run_game.py (dummy keys only).
SPECS = [
    "openai:gpt-6-luna@https://kuaipao.ai/v1#dummy-kuaipao-key",
    "openai:claude-opus-5-5@https://kuaipao.ai/v1#dummy-kuaipao-key",
    "openai:kimi-k3.1-pro@https://ai.max66.xyz/v1#dummy-cn-key",
    "openai:grok-4.7@https://kuaipao.ai/v1#dummy-kuaipao-key",
    "anthropic:doubao-seed-2.1-turbo@https://ark.cn-beijing.volces.com/api/plan#dummy-ark-key",
    "openai:glm-5.3@https://ai.max66.xyz/v1#dummy-cn-key",
    "openai:deepseek-v4.1-flash@https://ai.max66.xyz/v1#dummy-cn-key",
    "openai:gemini-4-argon@https://kuaipao.ai/v1#dummy-kuaipao-key",
    "openai:gpt-6.1-sol@https://kuaipao.ai/v1#dummy-kuaipao-key",
]
SPECS_STR = ",".join(SPECS)


def test_resolver():
    from ai_diplomacy.clients import resolve_model_spec

    # Italy: the exact crash case, comma-joined string form.
    check(
        resolve_model_spec("doubao-seed-2.1-turbo", SPECS_STR) == SPECS[4],
        "italy bare id resolves to full ARK spec (string form)",
    )
    # USA upgrade card: same path must work for us_upgrade later.
    check(
        resolve_model_spec("gpt-6.1-sol", SPECS) == SPECS[8],
        "usa bare id resolves to full spec (list form)",
    )
    check(
        resolve_model_spec("glm-5.3", SPECS) == SPECS[5],
        "poland bare id resolves to Max spec",
    )
    check(
        resolve_model_spec("kimi-k3.1-pro", SPECS) == SPECS[2],
        "france bare id resolves to Max spec",
    )
    # Fallbacks: unmatched / empty / prefix-less specs return the input.
    check(
        resolve_model_spec("no-such-model", SPECS) == "no-such-model",
        "unknown id returned unchanged",
    )
    check(
        resolve_model_spec("doubao-seed-2.1-turbo", "") == "doubao-seed-2.1-turbo",
        "empty specs returned unchanged",
    )
    check(
        resolve_model_spec("doubao-seed-2.1-turbo", None) == "doubao-seed-2.1-turbo",
        "None specs returned unchanged",
    )
    check(
        resolve_model_spec("doubao-seed-2.1-turbo", ["doubao-seed-2.1-turbo"])
        == "doubao-seed-2.1-turbo",
        "prefix-less spec in list does not count as routed",
    )
    # A spec whose model merely contains the bare id must not match.
    check(
        resolve_model_spec("gpt-6-luna", ["openai:gpt-6-luna-x@https://x/v1#k"])
        == "gpt-6-luna",
        "partial model name does not match",
    )


class _FakeAnthropic:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def test_resolved_spec_loads_routed_client():
    import ai_diplomacy.clients as clients

    resolved = clients.resolve_model_spec("doubao-seed-2.1-turbo", SPECS_STR)
    check(resolved.startswith("anthropic:"), "resolved italy spec keeps anthropic prefix")
    prompts_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "ai_diplomacy", "prompts_1937",
    )
    with patch.object(clients, "AsyncAnthropic", _FakeAnthropic):
        client = clients.load_model_client(resolved, prompts_dir=prompts_dir)
    check(isinstance(client, clients.ClaudeClient), "resolved spec loads ClaudeClient")
    check(client.model_name == "doubao-seed-2.1-turbo", "client model_name is the turbo id")
    check(
        client.base_url == "https://ark.cn-beijing.volces.com/api/plan",
        "client base_url is the ARK endpoint",
    )
    check(
        client.client.kwargs.get("api_key") == "dummy-ark-key",
        "client carries the inline ARK key",
    )


def test_bare_id_still_crashes_without_key():
    """Documents the bug mechanism: the bare id alone cannot route."""
    import ai_diplomacy.clients as clients

    env = dict(os.environ)
    env.pop("OPENAI_API_KEY", None)
    env.pop("ANTHROPIC_API_KEY", None)
    with patch.dict(os.environ, env, clear=True):
        try:
            clients.load_model_client(
                "doubao-seed-2.1-turbo",
                prompts_dir=os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "ai_diplomacy", "prompts_1937",
                ),
            )
        except ValueError as exc:
            check("OPENAI_API_KEY missing" in str(exc), "bare doubao id raises OPENAI_API_KEY missing")
        else:
            raise AssertionError("FAIL: bare doubao id should have raised ValueError")


if __name__ == "__main__":
    print("test_resolver")
    test_resolver()
    print("test_resolved_spec_loads_routed_client")
    test_resolved_spec_loads_routed_client()
    print("test_bare_id_still_crashes_without_key")
    test_bare_id_still_crashes_without_key()
    print(f"\nALL {PASSED} assertions passed")
