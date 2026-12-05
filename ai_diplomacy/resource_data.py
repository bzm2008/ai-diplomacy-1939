"""Resource-province registry for the europe1937-v2 map (next game).

Single source of truth is ``diplomacy/maps/europe1937-v2.resources.json``:
13 resource provinces (not supply centers) plus New York, the only
resource supply center. This module only reads the registry; the resource
economy and peacetime-claim modules that consume it live elsewhere.

Do not change the JSON shape: ``{"provinces": {CODE: kind}, ...}`` with
kind in {"industrial", "financial"}, and ``{"center_resources": {CODE: kind}}``.
"""

from __future__ import annotations

import json
from pathlib import Path

RESOURCE_KINDS = frozenset({"industrial", "financial"})

_MAPS_DIR = Path(__file__).resolve().parent.parent / "diplomacy" / "maps"


def load_resource_registry(map_name: str = "europe1937-v2") -> dict:
    """Read ``diplomacy/maps/<map_name>.resources.json`` and return it.

    Validates the shape (13 provinces, known kinds) so a bad registry
    fails loudly here instead of silently mis-pricing the economy.
    """
    path = _MAPS_DIR / f"{map_name}.resources.json"
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    provinces = data.get("provinces")
    center_resources = data.get("center_resources")
    if not isinstance(provinces, dict) or not isinstance(center_resources, dict):
        raise ValueError(f"{path}: expected dicts under 'provinces' and 'center_resources'")
    if len(provinces) != 13:
        raise ValueError(f"{path}: expected 13 resource provinces, got {len(provinces)}")
    bad = {code: kind for code, kind in {**provinces, **center_resources}.items() if kind not in RESOURCE_KINDS}
    if bad:
        raise ValueError(f"{path}: unknown resource kind(s): {bad}")
    return data


_REGISTRY = load_resource_registry()

#: Province code -> "industrial" | "financial" (13 provinces, none a supply center).
RESOURCE_PROVINCES: dict[str, str] = dict(_REGISTRY["provinces"])

#: Supply-center code -> kind. Only NYC: the single resource center.
CENTER_RESOURCES: dict[str, str] = dict(_REGISTRY["center_resources"])
