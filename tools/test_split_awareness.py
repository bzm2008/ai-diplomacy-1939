# 分裂小国知情（§8.2）自测：不调用大模型，固定种子。
# 用法：cd <repo> && <venv>/bin/python -m pytest tools/test_split_awareness.py
import os
import random
import re
import sys
from pathlib import Path

os.environ.setdefault("DIP_LAYA", "0")
os.environ.setdefault("DIP_MECHANICS_SEED", "42")
os.environ.pop("DIP_JUDGE_MODEL", None)  # 裁判走种子随机/公式兜底，不联网

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ai_diplomacy.agent import DiplomacyAgent  # noqa: E402
from ai_diplomacy.game_logic import deserialize_agent, serialize_agent  # noqa: E402
from ai_diplomacy.mechanics import get_mechanics_manager  # noqa: E402
from ai_diplomacy.satisfaction import (  # noqa: E402
    SatisfactionState,
    _build_split_cause,
)
from test_new_mechanics import FakeJudge, _snapshot, fresh_game_1937  # noqa: E402
from test_new_mechanics import test_satisfaction as _run_existing_satisfaction_tests  # noqa: E402

PROMPTS_1937 = str(REPO / "ai_diplomacy" / "prompts_1937")


class FakeClient:
    """Minimal stand-in: only the system-prompt surface DiplomacyAgent uses."""

    def __init__(self):
        self.model_name = "fake-model"
        self.max_tokens = 16000
        self.system_prompt = ""

    def set_system_prompt(self, prompt):
        self.system_prompt = prompt


def _force_split(g):
    """Germany collapses in S1937M with observable facts: it loses SIL,
    is attacked by Poland, and carries a claim grievance against France."""
    mgr = get_mechanics_manager(g)
    sat = mgr.satisfaction
    snap = _snapshot(g)
    assert "SIL" in snap["GERMANY"]["centers"], snap["GERMANY"]["centers"]
    g.powers["GERMANY"].centers.remove("SIL")
    mgr.peace.grievances.add("claim", "GERMANY", "FRANCE", "S1937M", "SIL")
    sat.scores["GERMANY"] = 15
    sat.low_streak["GERMANY"] = 1
    attacks = [{"attacker": "POLAND", "owner": "GERMANY", "dest": "SIL"}]
    report = sat.score_phase(
        g, "S1937M", snap, attacks, mgr,
        FakeJudge(scores={"GERMANY": 15}, pick="MUN"), random.Random(1),
    )
    assert len(report["splits"]) == 1, report
    return mgr, sat, report


def test_split_cause_content():
    """Cause text names mother/province/collapsed drivers; no numbers, no 【】."""
    g = fresh_game_1937()
    mgr, sat, report = _force_split(g)
    assert report["splits"][0]["reserve"] == "SPLIT_A"
    cause = sat.reserve_cause["SPLIT_A"]
    assert "德国" in cause and "GERMANY" in cause
    assert "慕尼黑" in cause and "MUN" in cause
    assert "失去了 西里西亚（SIL）" in cause
    assert "遭到 波兰 的进攻" in cause
    assert "宣称的势力范围被 法国 践踏" in cause
    assert not re.search(r"\d", cause), cause
    assert "【" not in cause and "】" not in cause
    # The split record itself carries the cause for audit.
    assert report["splits"][0]["cause"] == cause
    # Diary seed: first-person narrative of the same cause.
    seed = sat.reserve_diary_seed["SPLIT_A"]
    assert "德国" in seed and "慕尼黑" in seed
    assert seed.startswith("我是 慕尼黑 的人")
    assert "我为 慕尼黑 而活" in seed
    assert sat.reserve_split_phase["SPLIT_A"] == "S1937M"


def test_split_cause_fallback_no_facts():
    """With no facts to draw on, the cause falls back without inventing any."""
    g = fresh_game_1937()
    sat = get_mechanics_manager(g).satisfaction
    sat._execute_split(g, "S1937M", "GERMANY", "MUN", "SPLIT_A")
    cause = sat.reserve_cause["SPLIT_A"]
    assert "德国" in cause and "慕尼黑" in cause
    assert "满意度长期过低" in cause
    assert not re.search(r"\d", cause), cause


def test_split_cause_reason_sanitised():
    """A judge reason with digits is dropped (scores never enter prompts);
    a digit-free reason is kept."""
    with_digits = _build_split_cause("GERMANY", "MUN", "", "丢了2个中心")
    assert "2" not in with_digits
    assert "满意度长期过低" in with_digits
    clean = _build_split_cause("GERMANY", "MUN", "", "盟友背信弃义")
    assert "盟友背信弃义" in clean


def test_apply_in_place_agent_exists():
    """Path A: the reserve agent already exists at split time (lm_game hook)."""
    agent = DiplomacyAgent(
        power_name="SPLIT_A", client=FakeClient(), prompts_dir=PROMPTS_1937
    )
    assert "分裂起因" in agent.client.system_prompt  # placeholder section
    g = fresh_game_1937()
    mgr, sat, report = _force_split(g)
    cause = sat.reserve_cause["SPLIT_A"]
    # Mirror the lm_game.py post-score_phase hook.
    changed = agent.apply_split_cause(
        cause,
        diary_seed=sat.reserve_diary_seed["SPLIT_A"],
        phase=sat.reserve_split_phase["SPLIT_A"],
    )
    assert changed is True
    assert cause in agent.client.system_prompt
    assert agent.split_cause == cause
    diary = "\n".join(agent.full_private_diary)
    assert "[S1937M]" in diary and "慕尼黑" in diary and "德国" in diary
    # Idempotent: a second apply (e.g. on resume) changes nothing.
    assert agent.apply_split_cause(
        cause,
        diary_seed=sat.reserve_diary_seed["SPLIT_A"],
        phase=sat.reserve_split_phase["SPLIT_A"],
    ) is False
    assert agent.client.system_prompt.count(cause) == 1
    seed = sat.reserve_diary_seed["SPLIT_A"]
    assert sum(seed[:80] in entry for entry in agent.full_private_diary) == 1


def test_creation_reads_cause():
    """Path B: the reserve agent is created after the split and reads the
    persisted cause (and diary seed) at construction."""
    g = fresh_game_1937()
    mgr, sat, report = _force_split(g)
    cause = sat.reserve_cause["SPLIT_A"]
    agent = DiplomacyAgent(
        power_name="SPLIT_A", client=FakeClient(), prompts_dir=PROMPTS_1937,
        split_cause=cause,
        split_diary_seed=sat.reserve_diary_seed["SPLIT_A"],
        split_phase=sat.reserve_split_phase["SPLIT_A"],
    )
    assert cause in agent.client.system_prompt
    assert agent.split_cause == cause
    assert "You are playing as SPLIT_A" in agent.client.system_prompt
    diary = "\n".join(agent.full_private_diary)
    assert "[S1937M]" in diary and "慕尼黑" in diary


def test_persistence_roundtrip():
    """reserve_cause survives SatisfactionState to_dict/from_dict, and the
    agent's split_cause survives serialize/deserialize (incl. the explicit
    split_cause creation parameter)."""
    g = fresh_game_1937()
    mgr, sat, report = _force_split(g)
    cause = sat.reserve_cause["SPLIT_A"]
    restored = SatisfactionState.from_dict(sat.to_dict())
    assert restored.reserve_cause == sat.reserve_cause
    assert restored.reserve_diary_seed == sat.reserve_diary_seed
    assert restored.reserve_split_phase == sat.reserve_split_phase

    agent = DiplomacyAgent(
        power_name="SPLIT_A", client=FakeClient(), prompts_dir=PROMPTS_1937,
        split_cause=cause,
        split_diary_seed=sat.reserve_diary_seed["SPLIT_A"],
        split_phase=sat.reserve_split_phase["SPLIT_A"],
    )
    seed = sat.reserve_diary_seed["SPLIT_A"]
    assert sum(seed[:80] in e for e in agent.full_private_diary) == 1
    data = serialize_agent(agent)
    assert data["split_cause"] == cause
    # FakeClient's bare model name is not a loadable spec; use the same dummy
    # spec shape tools/test_checkpoint.py uses for offline deserialization.
    data["model_id"] = "openai:fake-model@https://127.0.0.1:9/v1#dummy"
    again = deserialize_agent(data, prompts_dir=PROMPTS_1937)
    assert cause in again.client.system_prompt
    assert again.client.system_prompt.count(cause) == 1
    assert again.split_cause == cause
    # Resume restores the diary from the save and must NOT re-add the seed.
    assert sum(seed[:80] in e for e in again.full_private_diary) == 1
    # Creation path: explicit split_cause param, data without stored cause.
    data.pop("split_cause")
    created = deserialize_agent(data, prompts_dir=PROMPTS_1937, split_cause=cause)
    assert cause in created.client.system_prompt


def test_split_prompt_files():
    """All four split prompts carry the placeholder section, name no mother,
    and contain no 【】 brackets anywhere."""
    for letter in "abcd":
        text = (REPO / "ai_diplomacy" / "prompts_1937" /
                f"split_{letter}_system_prompt.txt").read_text(encoding="utf-8")
        assert "分裂起因" in text
        assert "【" not in text and "】" not in text, letter
        section = text.split("# 分裂起因")[1].split("# 小国规则")[0]
        for name in ("德国", "英国", "法国", "苏联", "意大利", "波兰", "美国", "西班牙"):
            assert name not in section, (letter, name)


def test_existing_split_regression():
    """Run the pre-existing satisfaction/split suite (tools/test_new_mechanics
    §16) unchanged: split-out, +15 release, broadcast, 2-split cap."""
    _run_existing_satisfaction_tests()


# ---------------------------------------------------------------- reserve activation

def test_activate_reserve_agent_creates_and_registers(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import ai_diplomacy.game_logic as gl

    calls = []

    class FakeClient:
        model_name = "gpt-6-luna"

        def set_system_prompt(self, text):
            self.system_prompt = text

    def fake_load(model_id, prompts_dir=None):
        calls.append(("load", model_id, prompts_dir))
        return FakeClient()

    async def fake_init(agent, game, history, log_path, prompts_dir=None):
        calls.append(("init", agent.power_name))

    monkeypatch.setattr(gl, "load_model_client", fake_load)
    monkeypatch.setattr(gl, "initialize_agent_state_ext", fake_init)
    game = SimpleNamespace(
        power_model_map={"SPLIT_A": "openai:gpt-6-luna@https://example.invalid#k"}
    )
    agents = {}
    run_config = SimpleNamespace(
        prompts_dir=str(REPO / "ai_diplomacy" / "prompts_1937"), max_tokens=1000
    )
    agent = asyncio.run(gl.activate_reserve_agent(
        game, agents, "SPLIT_A", run_config, None, "/tmp/x.log"))
    assert agent is not None
    assert agents["SPLIT_A"] is agent
    assert agent.power_name == "SPLIT_A"
    assert agent.client.max_tokens == 1000
    assert ("init", "SPLIT_A") in calls
    # A second call returns the registered agent without rebuilding it.
    before = len(calls)
    assert asyncio.run(gl.activate_reserve_agent(
        game, agents, "SPLIT_A", run_config, None, "/tmp/x.log")) is agent
    assert len(calls) == before


def test_activate_reserve_agent_failed_init_still_registers(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import ai_diplomacy.game_logic as gl

    class FakeClient:
        model_name = "gpt-6-luna"

        def set_system_prompt(self, text):
            self.system_prompt = text

    monkeypatch.setattr(gl, "load_model_client", lambda m, prompts_dir=None: FakeClient())

    async def boom(*args, **kwargs):
        raise RuntimeError("LLM down")

    monkeypatch.setattr(gl, "initialize_agent_state_ext", boom)
    game = SimpleNamespace(power_model_map={"SPLIT_B": "openai:gpt-6-luna"})
    agents = {}
    run_config = SimpleNamespace(
        prompts_dir=str(REPO / "ai_diplomacy" / "prompts_1937"), max_tokens=1000
    )
    agent = asyncio.run(gl.activate_reserve_agent(
        game, agents, "SPLIT_B", run_config, None, "/tmp/x.log"))
    assert agent is not None  # usable with default state
    assert agents["SPLIT_B"] is agent


def test_activate_reserve_agent_no_model_mapping_returns_none(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import ai_diplomacy.game_logic as gl

    monkeypatch.setattr(
        gl, "load_model_client",
        lambda m, prompts_dir=None: (_ for _ in ()).throw(AssertionError("must not load")),
    )
    game = SimpleNamespace(power_model_map={})
    assert asyncio.run(gl.activate_reserve_agent(
        game, {}, "SPLIT_C", SimpleNamespace(prompts_dir="x", max_tokens=1),
        None, "/tmp/x.log")) is None


def test_activate_reserve_agent_client_failure_returns_none(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import ai_diplomacy.game_logic as gl

    def boom(*args, **kwargs):
        raise RuntimeError("no client")

    monkeypatch.setattr(gl, "load_model_client", boom)
    game = SimpleNamespace(power_model_map={"SPLIT_D": "openai:gpt-6-luna"})
    agents = {}
    assert asyncio.run(gl.activate_reserve_agent(
        game, agents, "SPLIT_D",
        SimpleNamespace(prompts_dir="x", max_tokens=1), None, "/tmp/x.log")) is None
    assert agents == {}
