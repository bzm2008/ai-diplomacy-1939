"""Stub tests: ClaudeClient (Anthropic route) fallback support.

Mirrors the OpenAIClient DIP_MODEL_FALLBACKS behavior: on a primary failure,
utils.run_llm_and_log switches the client to the next configured route and
retries. The switch is sticky for the client instance's lifetime.
"""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSED = 0


def check(cond, label):
    global PASSED
    assert cond, f"FAIL: {label}"
    PASSED += 1
    print(f"  ok: {label}")


def make_prompts_dir():
    d = tempfile.mkdtemp(prefix="fb_prompts_")
    with open(os.path.join(d, "system_prompt.txt"), "w") as f:
        f.write("You are a test power.")
    return d


def make_client(env_fallbacks, model="doubao-seed-2.1-turbo"):
    from ai_diplomacy.clients import ClaudeClient
    if env_fallbacks is None:
        os.environ.pop("DIP_MODEL_FALLBACKS", None)
    else:
        os.environ["DIP_MODEL_FALLBACKS"] = env_fallbacks
    return ClaudeClient(model, prompts_dir=PROMPTS,
                        base_url="https://ark.test/api/plan", api_key="key-turbo")


PROMPTS = make_prompts_dir()
FB = "doubao-seed-2.1-turbo=doubao-seed-2.1-lite@https://ark.test/api/plan#key-lite"


def test_route_parsing():
    c = make_client(FB)
    check(len(c._routes) == 2, "two routes parsed")
    check(c._routes[0] == ("doubao-seed-2.1-turbo", "https://ark.test/api/plan", "key-turbo"), "primary route kept")
    check(c._routes[1] == ("doubao-seed-2.1-lite", "https://ark.test/api/plan", "key-lite"), "fallback route parsed with alias")
    check(c._active_model_name == "doubao-seed-2.1-turbo", "starts on primary model")
    check(c._route_index == 0, "starts at route 0")


def test_switch_semantics():
    c = make_client(FB)
    check(c._switch_fallback_route() is True, "first switch succeeds")
    check(c._active_model_name == "doubao-seed-2.1-lite", "active model is lite after switch")
    check(c._route_index == 1, "route index advanced")
    check(c._switch_fallback_route() is False, "no more routes -> False")
    check(c._active_model_name == "doubao-seed-2.1-lite", "stays on lite (sticky)")


def test_no_fallback_unchanged():
    c = make_client(None)
    check(len(c._routes) == 1, "no env -> single route")
    check(c._switch_fallback_route() is False, "no fallback -> switch returns False")
    c2 = make_client("kimi-k3.1-pro=kimi/kimi-k3@https://k.test/v1#k2")
    check(len(c2._routes) == 1, "other models' entries ignored")


def test_malformed_ignored():
    c = make_client("doubao-seed-2.1-turbo=garbage-no-separators;doubao-seed-2.1-turbo=doubao-seed-2.1-lite@https://ark.test/api/plan#key-lite")
    check(len(c._routes) == 2, "malformed entry skipped, valid entry kept")


class FakeMessages:
    """Shared script across client instances: fail once, then succeed."""

    def __init__(self, script):
        self._script = script

    async def create(self, **kwargs):
        self._script["models"].append(kwargs["model"])
        self._script["calls"] += 1
        if self._script["calls"] == 1:
            raise RuntimeError("simulated disconnect")
        return SimpleNamespace(content=[SimpleNamespace(text="lite answered")])


class FakeAnthropic:
    instances = []
    script = None

    def __init__(self, api_key=None, base_url=None):
        self.api_key = api_key
        self.base_url = base_url
        self.messages = FakeMessages(FakeAnthropic.script)
        FakeAnthropic.instances.append(self)


def test_generate_uses_active_model_and_retries_via_utils():
    import ai_diplomacy.clients as clients_mod
    from ai_diplomacy.utils import run_llm_and_log
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    FakeAnthropic.instances = []
    FakeAnthropic.script = {"models": [], "calls": 0}
    real_anthropic = clients_mod.AsyncAnthropic
    clients_mod.AsyncAnthropic = FakeAnthropic
    try:
        c = make_client(FB)
        out = asyncio.run(run_llm_and_log(c, "prompt", "ITALY", "S1938M", "plan_generation"))
    finally:
        clients_mod.AsyncAnthropic = real_anthropic
    check(out == "lite answered", "retry via fallback returns response")
    check(FakeAnthropic.script["models"] == ["doubao-seed-2.1-turbo", "doubao-seed-2.1-lite"],
          f"first turbo then lite, got {FakeAnthropic.script['models']}")
    check(len(FakeAnthropic.instances) == 2, "client rebuilt on switch")
    check(FakeAnthropic.instances[1].api_key == "key-lite", "rebuilt client uses fallback key")
    check(c._route_index == 1, "sticky after switch")


def test_generate_without_fallback_still_raises_after_retries():
    # Non-strict mode, no fallback: exhausts attempts and raises.
    import ai_diplomacy.clients as clients_mod
    from ai_diplomacy.utils import run_llm_and_log
    os.environ.pop("DIP_STRICT_MODEL_RESPONSES", None)

    class AlwaysFailMessages:
        async def create(self, **kwargs):
            raise RuntimeError("boom")

    class AlwaysFailAnthropic:
        def __init__(self, api_key=None, base_url=None):
            self.messages = AlwaysFailMessages()

    real_anthropic = clients_mod.AsyncAnthropic
    clients_mod.AsyncAnthropic = AlwaysFailAnthropic
    try:
        c = make_client(None)
        asyncio.run(run_llm_and_log(c, "prompt", "ITALY", "S1938M", "plan_generation",
                                    attempts=2, backoff_base=0.01, backoff_factor=1.0, jitter=0.0))
        check(False, "should have raised")
    except RuntimeError:
        check(True, "no fallback -> raises after attempts exhausted")
    finally:
        clients_mod.AsyncAnthropic = real_anthropic


if __name__ == "__main__":
    test_route_parsing()
    test_switch_semantics()
    test_no_fallback_unchanged()
    test_malformed_ignored()
    test_generate_uses_active_model_and_retries_via_utils()
    test_generate_without_fallback_still_raises_after_retries()
    print(f"anthropic fallback tests: {PASSED} assertions passed")
