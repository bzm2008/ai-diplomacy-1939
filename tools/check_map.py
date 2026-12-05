# 不依赖引擎，直接读 .map 文本：检查相邻关系是否对称、补给中心数、起始单位是否在本土
# 用法：python tools/check_map.py [地图名 | 地图文件路径]（默认 europe1939.map）
#   地图名在 ~/ai-diplomacy-1939/diplomacy/maps/ 下找；直接传路径则读该文件
#   （开发版测试传工作目录下的 diplomacy/maps/europe1937-v2.map）。
# 若地图同目录有 <stem>.resources.json（如 europe1937-v2.resources.json），
# 额外校验资源省注册表：每个资源省须在邻接表里有定义、且不在本土行与
# UNOWNED 行里；资源省总数 13 且 VIE/TYR/BOH 不在其中；胜利线读数 25。
# 有任何问题时 sys.exit(1)，全过时 sys.exit(0)。
import json
import re, sys
from pathlib import Path

arg = sys.argv[1] if len(sys.argv) > 1 else "europe1939.map"
given = Path(arg)
if given.is_file():
    path = given
elif "/" in arg or arg.endswith(".map"):
    path = given
else:
    path = Path.home() / "ai-diplomacy-1939/diplomacy/maps" / arg
abut, kind, homes, units, unowned, victory = {}, {}, {}, [], [], None
power = None
for line in path.read_text().splitlines():
    w = line.split()
    if not w or w[0].startswith("#"):
        continue
    if w[0] in ("WATER", "COAST", "LAND", "SHUT") and len(w) > 2 and w[2] == "ABUTS":
        kind[w[1].upper()] = w[0]
        abut[w[1].upper()] = [x.upper() for x in w[3:]]
    elif w[0] == "VICTORY":
        victory = int(w[1])
    elif w[0] == "UNOWNED":
        unowned = w[1:]
    elif len(w) >= 2 and re.fullmatch(r"\([A-Z]+:[A-Z]\)", w[1]):
        power = w[0]; homes[power] = w[2:]
    elif w[0] in ("A", "F") and len(w) == 2 and power:
        units.append((power, w[0], w[1].upper()))
base = lambda x: x.split("/")[0]
errs = []
for a, ns in abut.items():
    for b in ns:
        if b not in abut and base(b) not in abut:
            errs.append(f"{a} 相邻的 {b} 不存在")
        elif not any(base(x) == base(a) for x in abut.get(b, abut.get(base(b), []))):
            errs.append(f"不对称：{a} → {b}，但 {b} 不连回 {a}")
for p, hs in homes.items():
    for h in hs:
        if h not in abut: errs.append(f"{p} 的本土 {h} 不存在")
for p, t, loc in units:
    if base(loc) not in homes[p]: errs.append(f"{p} 的单位 {t} {loc} 不在本土")
    k = kind.get(loc, kind.get(base(loc)))
    if t == "F" and k not in ("COAST", "WATER"): errs.append(f"舰队 {loc} 不在海岸")
    if t == "A" and k == "WATER": errs.append(f"陆军 {loc} 在海里")
allsc = [h for hs in homes.values() for h in hs] + unowned
if len(allsc) != len(set(allsc)): errs.append("补给中心有重复")
print(f"国家 {len(homes)}，补给中心 {len(allsc)}（本土 {len(allsc) - len(unowned)} + 中立 {len(unowned)}），胜利线 {victory}，过半需要 {len(allsc)//2 + 1}")
for p, hs in homes.items():
    print(f"  {p:<8} {len(hs)} 个本土：{' '.join(hs)}；单位 {sum(1 for u in units if u[0] == p)}")

# --- 资源省注册表校验（仅当同目录有 <stem>.resources.json 时）---
res_path = path.with_suffix("").with_suffix(".resources.json")
if res_path.is_file():
    res = json.loads(res_path.read_text(encoding="utf-8"))
    provinces = res.get("provinces", {})
    center_resources = res.get("center_resources", {})
    home_set = {h for hs in homes.values() for h in hs}
    if len(provinces) != 13:
        errs.append(f"资源省总数 {len(provinces)}，应为 13")
    for code in ("VIE", "TYR", "BOH"):
        if code in provinces:
            errs.append(f"资源省不应含 {code}（它是奥地利/捷克斯洛伐克本土）")
    for code, kind_name in provinces.items():
        if code not in abut and base(code) not in abut:
            errs.append(f"资源省 {code} 不在邻接表里")
        if code in home_set:
            errs.append(f"资源省 {code} 在本土行里（资源省不是补给中心）")
        if code in unowned:
            errs.append(f"资源省 {code} 在 UNOWNED 行里（资源省不是补给中心）")
    for code in center_resources:
        if code not in home_set and code not in unowned:
            errs.append(f"资源中心 {code} 不是补给中心")
    if victory != 25:
        errs.append(f"胜利线 {victory}，europe1937-v2 应为 25")
    ind = sum(1 for v in provinces.values() if v == "industrial")
    fin = sum(1 for v in provinces.values() if v == "financial")
    print(f"资源省 {len(provinces)} 个（工业 {ind} + 金融 {fin}），资源中心 {center_resources}")

print("问题：" if errs else "相邻关系对称，单位位置正确。", *errs, sep="\n  ")
sys.exit(1 if errs else 0)
