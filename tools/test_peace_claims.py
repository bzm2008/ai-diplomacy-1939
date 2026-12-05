# 和平期认领改向自测（pytest，不调用大模型）：认领目标改为资源省。
# 用法：cd <repo> && <venv>/bin/python -m pytest tools/test_peace_claims.py -q
import os
import sys
from pathlib import Path

os.environ.pop("DIP_PEACE_SYSTEMS", None)  # 和平期系统默认启用
os.environ.setdefault("DIP_MECHANICS_SEED", "42")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from diplomacy import Game  # noqa: E402

from ai_diplomacy.mechanics import add_unit, get_mechanics_manager  # noqa: E402
from ai_diplomacy.peace_systems import (  # noqa: E402
    CENTER_RESOURCES,
    RESOURCE_PROVINCES,
    PeaceSystems,
    resolve_resource_claims,
)


def fresh_game_1937():
    g = Game(map_name="europe1937")
    get_mechanics_manager(g)
    return g


def test_registry_fallback_shape():
    assert RESOURCE_PROVINCES["SWE"] == "industrial"
    assert RESOURCE_PROVINCES["LVN"] == "financial"
    assert len(RESOURCE_PROVINCES) == 13
    assert CENTER_RESOURCES == {"NYC": "financial"}


def test_claim_resource_province_ok():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE", "ALB"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["SWE", "ALB"]


def test_claim_split_coast_province_ok():
    # BUL 在地图上是 BUL/EC 与 BUL/SC 双海岸省，仍可按 BUL 认领。
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["BUL"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["BUL"]


def test_claim_over_limit_rejected_whole():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE", "ALB", "BUD"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["SWE", "ALB", "BUD"]
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE", "ALB", "BUD", "SER"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["SWE", "ALB", "BUD"]


def test_claim_nyc_rejected():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["NYC"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == []
    # NYC 同时是美国本土中心：美国自己也不能“认领”它。
    mgr.peace.record_fields(g, "USA", {"claims": ["NYC"]}, mgr)
    assert mgr.peace.claims.claims_of("USA") == []


def test_claim_owned_and_non_resource_rejected():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["AZO"]}, mgr)  # 葡萄牙本土中心
    assert mgr.peace.claims.claims_of("GERMANY") == []
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["BOH"]}, mgr)  # 不是资源省
    assert mgr.peace.claims.claims_of("GERMANY") == []


def test_claim_already_claimed_rejected():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE"]}, mgr)
    mgr.peace.record_fields(g, "FRANCE", {"claims": ["SWE", "FIN"]}, mgr)
    assert mgr.peace.claims.claims_of("GERMANY") == ["SWE"]
    assert mgr.peace.claims.claims_of("FRANCE") == ["FIN"]


def test_resolve_registers_claimer():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE"]}, mgr)
    mgr.peace.record_fields(g, "FRANCE", {"claims": ["FIN"]}, mgr)
    resources_state = {"provinces": {"SWE": {"type": "industrial"}}}
    records = resolve_resource_claims(g, resources_state)
    assert resources_state["provinces"]["SWE"] == {"type": "industrial", "claimer": "GERMANY"}
    assert resources_state["provinces"]["FIN"]["claimer"] == "FRANCE"
    by_province = {r["province"]: r for r in records}
    assert by_province["SWE"] == {
        "province": "SWE", "resource": "industrial",
        "recipient": "GERMANY", "via": "claim",
    }
    assert by_province["FIN"] == {
        "province": "FIN", "resource": "industrial",
        "recipient": "FRANCE", "via": "claim",
    }


def test_resolve_occupation_takes_winter_output():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE"]}, mgr)
    add_unit(g, "FRANCE", "A SWE")
    resources_state = {}
    records = resolve_resource_claims(g, resources_state)
    assert records == [
        {"province": "SWE", "resource": "industrial",
         "recipient": "FRANCE", "via": "occupation"}
    ]
    # 占领只拿当冬产出，认领登记保留。
    assert resources_state["provinces"]["SWE"]["claimer"] == "GERMANY"


def test_claims_survive_roundtrip_and_1939():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE", "ALB"]}, mgr)
    blob = mgr.peace.to_dict()
    restored = PeaceSystems.from_dict(blob)
    assert restored.claims.claims_of("GERMANY") == ["SWE", "ALB"]
    # 认领登记永久有效：1939 年结算不清空。
    restored.resolve_pending(g, "S1939M")
    assert restored.claims.claims_of("GERMANY") == ["SWE", "ALB"]


def test_prompt_text_mentions_resource_claims_without_brackets():
    g = fresh_game_1937()
    mgr = get_mechanics_manager(g)
    mgr.peace.record_fields(g, "GERMANY", {"claims": ["SWE"]}, mgr)
    diary = mgr.peace.diary_instructions(g, "GERMANY")
    assert "资源省" in diary and "NYC" in diary and "不拿中心" in diary
    assert "【" not in diary and "】" not in diary
    block = mgr.peace.context_block_for_power(g, "GERMANY", "S1937M")
    assert "资源省认领" in block
    assert "【" not in block and "】" not in block
