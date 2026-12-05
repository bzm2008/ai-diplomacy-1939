# 1937-v2 试跑启动器（只用于试跑，不动正式局）。
# 用开发版代码（本仓库）跑 europe1937-v2 + 国策树，1937 春开局，打到 1939 年底（停在 1940 春之前），谈判 1 轮。
# 存档：~/ai-diplomacy-1939/results/1937-v2-trial（新目录，不碰 1937-full / 1939-full）。
# 用法（在 ~/ai-diplomacy-1939 目录下，用 venv-test 的 python 运行）：
#   python <dev-repo>/tools/run_trial.py trial    新开试跑
#   python <dev-repo>/tools/run_trial.py resume   从试跑存档续跑
# 路由（2026-11-21 用户令：Gemini 和 GPT 用 XZZ；2026-11-21 17:06 用户令：deepseek 和 glm 用 modoapi，Luna 不行换 modoapi deepseek；实测见 trial-route-test）：
#   XZZ 通：gemini-4-argon、gpt-6.1-sol、gpt-6-astra、claude、kimi、grok、glm。
#   Luna（12 小国+分裂预留+裁判）自 15:22 起 404（快跑 429/500、XZZ 404），改 deepseek-v4.1-flash 走 modoapi（2026-11-21 实测通）。
#   意大利豆包走 ARK（带 lite 回退）；苏联 deepseek 走 modoapi（快跑回退）；叙事走 lingzhan。
#   波兰 glm-5.3 仍留 XZZ：modoapi 无 glm-5.3，只有 glm-5.3-flash（异模型，用户 2026-11-21 17:14 定继续用 5.3）。
#   法国 Kimi 改 modoapi kimi-k2.8-preview（新 kimi key；XZZ 主路故障、快跑回退 403 余额不足）：modoapi 仅此一款 Kimi。
#   2026-11-21 19:40 用户令：deepseek 和 kimi 用同一个 key（MODOAPI_KIMI_KEY；实测该 key 的 deepseek-v4.1-flash 通 200）。
#   2026-11-21 22:09 用户令：deepseek 换回第一个 key（MODOAPI_KEY）——实测第二个 key 的 deepseek 五次全 502 上游不可用，第一个 key 连测两次 200；Kimi 仍留第二个 key（第一个 key 上无 Kimi）。
#   2026-11-21 23:52 用户令：再试两个 key 哪个能用用哪个——实测反转：第一个 key 的 deepseek/kimi 全 403 SUBSCRIPTION_NOT_FOUND（订阅没了），第二个 key 的 deepseek 连测两次 200；故 deepseek 再换回第二个 key（MODOAPI_KIMI_KEY），第一个 key 停用。
#   2026-11-22 07:42 用户点头：deepseek-v4.1-flash 在 modoapi 上游 502，改 deepseek-v4.1-flash-1017（第二个 key 实测 200，23.6 秒）；回退仍为快跑 deepseek-v4.1-flash。
#   2026-11-22 08:10 用户点头：deepseek-v4.1-flash-1017 改走 XZZ（新密钥 XZZ_DEEPSEEK，实测 200，1.7–2.9 秒）；modoapi 1017 虽通但慢（30–46 秒）且并行易断；回退仍为快跑 deepseek-v4.1-flash。
#   2026-11-26 用户令：国模全走 ARK——deepseek-1017（15 国）与 glm-5.3（波兰）改走 ARK（anthropic 协议，同名 ID，ark-models-probe.py 实测 7/7 通）；裁判仍留 XZZ（judge.py 只认 openai: 格式）；回退 deepseek→flash@ARK、glm→flash@ARK（回退模型同名，渠道快跑/XZZ→ARK；XZZ 不认 anthropic 协议，实测 404）。
# 密钥只从 ~/ai-diplomacy-1939/.env 读取，不写进代码。
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent  # 开发版仓库（v1 机制 + v2 地图）
ENV_FILE = Path.home() / "ai-diplomacy-1939" / ".env"
# Three-fixes verification overrides (defaults preserve the original trial):
#   DIP_TRIAL_DIR       save dir (default results/1937-v2-trial)
#   DIP_TRIAL_MAX_YEAR  max year (default 1940)
#   DIP_TRIAL_END_PHASE end phase (default S1940M)
TRIAL_DIR = Path(os.environ.get(
    "DIP_TRIAL_DIR", str(Path.home() / "ai-diplomacy-1939" / "results" / "1937-v2-trial")
))
TRIAL_MAX_YEAR = os.environ.get("DIP_TRIAL_MAX_YEAR", "1940")
TRIAL_END_PHASE = os.environ.get("DIP_TRIAL_END_PHASE", "S1940M")

# 顺序固定：game_logic.py 按 sorted(ALL_POWERS) 的字母序把 --models 依次分给各国。
# 22 国字母序：AUSTRIA, BELGIUM, BRITAIN, CZECHOSLOVAKIA, DENMARK, FRANCE, GERMANY, GREECE, HOLLAND, ITALY,
# NORWAY, POLAND, PORTUGAL, ROMANIA, SOVIET, SPAIN, SPLIT_A, SPLIT_B, SPLIT_C, SPLIT_D, TURKEY, USA
MODELS = [
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # AUSTRIA（ARK，国模全走 ARK，用户 2026-11-26 令）
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # BELGIUM
    ("openai", "claude-opus-5-5", "XZZ_BASE", "XZZ_CLAUDE"),  # BRITAIN（XZZ）
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # CZECHOSLOVAKIA
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # DENMARK
    ("anthropic", "kimi-k2.8-preview", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # FRANCE（豆包路线的 kimi；用户 2026-11-22 令，走豆包的 kimi）
    ("openai", "grok-4.7", "XZZ_BASE", "XZZ_GROK"),  # GERMANY（XZZ）
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # GREECE
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # HOLLAND
    ("anthropic", "doubao-seed-2.1-turbo", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # ITALY
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # NORWAY
    ("anthropic", "glm-5.3", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # POLAND（ARK，国模全走 ARK，用户 2026-11-26 令）
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # PORTUGAL
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # ROMANIA
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # SOVIET（ARK）
    ("openai", "gemini-4-argon", "XZZ_BASE", "XZZ_GEMINI"),  # SPAIN（XZZ，2026-11-21 实测通）
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # SPLIT_A
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # SPLIT_B
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # SPLIT_C
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # SPLIT_D
    ("anthropic", "deepseek-v4.1-flash-1017", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),  # TURKEY
    ("openai", "gpt-6.1-sol", "XZZ_BASE", "XZZ_GPT"),  # USA（XZZ，2026-11-21 实测通）
]
# Card upgrade routes are injected at launch so credentials never live in code.
UPGRADES = [
    ("us_upgrade", "openai:gpt-6-astra", "XZZ_BASE", "XZZ_GPT"),  # XZZ，2026-11-21 实测通
    ("it_upgrade", "anthropic:doubao-seed-2.1-pro", "ARK_BASE", "ARK_AGENT_PLAN_CN_API_KEY"),
    ("es_upgrade", "openai:gemini-4-carbon", "XZZ_BASE", "XZZ_GEMINI"),  # XZZ（2026-11-20 实测通）
]
# 裁判路由（原 Luna 404，改 deepseek 走 modoapi，用户 2026-11-21 令）：judge.py 读取 DIP_JUDGE_MODEL，格式 openai:model@base#key。
JUDGE = ("openai", "deepseek-v4.1-flash-1017", "XZZ_BASE", "XZZ_DEEPSEEK")
# 阶段摘要和 JSON 格式化用便宜模型（走国产网关）
NARRATIVE = "openai:deepseek-v4.1-flash@{CN_BASE}#{CN_KEY}"

# 试跑：1937 春开局，打到 1939 年底，停在 1940 春之前，谈判 1 轮（省时间省费用）。
# 覆盖见上方 DIP_TRIAL_* 环境变量（验证跑：DIP_TRIAL_MAX_YEAR=1939 DIP_TRIAL_END_PHASE=W1938A）。
TRIAL_ARGS = ["--max_year", TRIAL_MAX_YEAR, "--end_at_phase", TRIAL_END_PHASE, "--num_negotiation_rounds", "1"]


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k] = v.strip()
    return env


def build(env):
    models = ",".join(f"{p}:{m}@{env[b]}#{env[k]}" for p, m, b, k in MODELS)
    args = [
        sys.executable, str(REPO / "lm_game.py"),
        "--run_dir", str(TRIAL_DIR),
        "--prompts_dir", str(REPO / "ai_diplomacy" / "prompts_1937"),
        "--simple_prompts", "false",
        "--planning_phase",
        "--generate_phase_summaries", "true",
        "--use_unformatted_prompts", "false",
        "--country_specific_prompts", "false",
        "--max_tokens", "16000",
        "--models", models,
        *TRIAL_ARGS,
    ]
    return args


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("trial", "resume"):
        raise SystemExit("用法：run_trial.py trial | resume")
    if mode == "resume" and not TRIAL_DIR.exists():
        raise SystemExit("没有可续跑的试跑存档")
    env = load_env()
    missing = [k for _, _, _, k in MODELS + UPGRADES + [JUDGE] if not env.get(k)]
    if missing:
        raise SystemExit(f".env 里缺这些密钥：{missing}")
    os.environ.update(env)
    # NO_PROXY 含 [::1] 会导致客户端初始化报 Invalid port，跑局时去掉方括号。
    os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
    os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
    os.environ["DIP_MAP"] = "europe1937-v2"
    # 下一局开国策树（默认关；开时年度加成改由国策授予，见 mechanics.py）
    os.environ["DIP_FOCUS_TREES"] = "1"
    # Grok 默认深度推理超过网关 60 秒断线，必须用 low
    os.environ["DIP_REASONING_EFFORT"] = "grok-4.7=low"
    os.environ["DIP_STRICT_MODEL_RESPONSES"] = "1"
    os.environ["DIP_MODEL_FALLBACKS"] = ";".join([
        f"kimi-k2.8-preview=kimi-k3.1-pro@{env['ARK_BASE']}#{env['ARK_AGENT_PLAN_CN_API_KEY']}",  # 法国回退改走 ARK（Kimi 在 ARK 上实测通），用户 2026-11-22
        f"glm-5.3=glm-5.3-flash@{env['ARK_BASE']}#{env['ARK_AGENT_PLAN_CN_API_KEY']}",  # 波兰回退改走 ARK（XZZ 不认 anthropic 协议，实测 404；ARK 上 flash 实测通）
        f"doubao-seed-2.1-turbo=doubao-seed-2.1-lite@{env['ARK_BASE']}#{env['ARK_AGENT_PLAN_CN_API_KEY']}",
        f"deepseek-v4.1-flash-1017=deepseek-v4.1-flash@{env['ARK_BASE']}#{env['ARK_AGENT_PLAN_CN_API_KEY']}",  # 回退改走 ARK（同名回退模型，快跑余额已空；XZZ 不认 anthropic 协议）
        f"claude-opus-5-5=claude-opus-5-5@{env['KUAIPAO_BASE']}#{env['KUAIPAO_KEY']}",
        f"grok-4.7=grok-4.7@{env['KUAIPAO_BASE']}#{env['KUAIPAO_KEY']}",
        f"gemini-4-argon=gemini-4-argon@{env['KUAIPAO_BASE']}#{env['KUAIPAO_KEY']}",
        f"gpt-6.1-sol=gpt-6.1-sol@{env['KUAIPAO_BASE']}#{env['KUAIPAO_KEY']}",
        f"gpt-6-astra=gpt-6-astra@{env['KUAIPAO_BASE']}#{env['KUAIPAO_KEY']}",
        f"gpt-6-luna=gpt-6-luna@{env['XZZ_BASE']}#{env['XZZ_GPT']}",
    ])
    os.environ["DIP_CARD_UPGRADE_MODELS"] = ";".join(
        f"{card_id}={spec}@{env[base]}#{env[key]}"
        for card_id, spec, base, key in UPGRADES
    )
    jp, jm, jb, jk = JUDGE
    os.environ["DIP_JUDGE_MODEL"] = f"{jp}:{jm}@{env[jb]}#{env[jk]}"
    os.environ["AI_DIPLOMACY_NARRATIVE_MODEL"] = NARRATIVE.format(**env)
    os.environ["AI_DIPLOMACY_FORMATTER_MODEL"] = NARRATIVE.format(**env)
    os.chdir(REPO)
    print(f"试跑启动（{'续跑' if mode == 'resume' else '新开'}）：{TRIAL_DIR}", flush=True)
    subprocess.run(build(env), check=False)


if __name__ == "__main__":
    main()
