import argparse
import logging
import time
import dotenv
import os
import json
import asyncio
from collections import defaultdict
from argparse import Namespace
from typing import Any, Dict, Optional
import shutil
import sys

# Suppress Gemini/PaLM gRPC warnings
os.environ["GRPC_PYTHON_LOG_LEVEL"] = "40"  # ERROR level only
os.environ["GRPC_VERBOSITY"] = "ERROR"  # Additional gRPC verbosity control
os.environ["ABSL_MIN_LOG_LEVEL"] = "2"  # Suppress abseil warnings
# Disable gRPC forking warnings
os.environ["GRPC_POLL_STRATEGY"] = "poll"  # Use 'poll' for macOS compatibility

from diplomacy import Game

from ai_diplomacy.utils import get_valid_orders, gather_possible_orders, parse_prompts_dir_arg
from ai_diplomacy.negotiations import conduct_negotiations
from ai_diplomacy.planning import planning_phase
from ai_diplomacy.game_history import GameHistory
from ai_diplomacy.agent import DiplomacyAgent, _record_mechanics_fields
from ai_diplomacy.game_logic import (
    save_game_state,
    load_game_state,
    initialize_new_game,
    activate_reserve_agent,
)
from ai_diplomacy.checkpoint import (
    checkpoint_enabled,
    clear_checkpoint,
    load_checkpoint,
    restore_checkpoint,
    save_checkpoint,
)
from ai_diplomacy.diary_logic import run_diary_consolidation
from ai_diplomacy.cards import (
    CardManager,
    get_card_manager,
    prepare_special_orders,
    upgrade_model_spec,
)
from ai_diplomacy.exile import is_active
from ai_diplomacy.mechanics import (
    check_germany_inaction_penalty,
    check_poland_trigger,
    detect_attacks,
    get_mechanics_manager,
    home_centers_of,
    is_adjustment_phase,
    is_spring_phase,
    passives_enabled,
    unit_loc,
)
from ai_diplomacy.passives import apply_bonus_move, filter_mechanics_orders
from ai_diplomacy.clients import load_model_client, resolve_model_spec
from config import config

dotenv.load_dotenv()

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    datefmt="%H:%M:%S",
)
# Silence noisy dependencies
logging.getLogger("httpx").setLevel(logging.WARNING)
# logging.getLogger("root").setLevel(logging.WARNING) # Assuming root handles AFC


async def apply_special_card_actions(game, agents, orders_by_power, current_phase):
    """Resolve cards that inspect or revise all submitted movement orders."""
    manager = get_card_manager(game)
    for effect in list(manager.active.values()):
        card_id = effect.get("card_id")
        if effect.get("last_phase") != current_phase:
            continue
        if card_id == "uk_ultra":
            target_power = str(effect.get("target", "")).upper()
            target_orders = orders_by_power.get(target_power, [])
            if not target_orders or "BRITAIN" not in agents:
                continue
            prompt = (
                f"ULTRA：请查看 {target_power} 本阶段指令并选择一条作废。\n"
                f"指令：{target_orders}\n只返回 JSON：{{\"index\": 1, \"reason\": \"中文理由\"}}"
            )
            response = await agents["BRITAIN"].client.generate_response(
                prompt, temperature=0.0, inject_random_seed=False
            )
            match = __import__("re").search(r'"index"\s*:\s*(\d+)', response or "")
            index = int(match.group(1)) - 1 if match else 0
            if 0 <= index < len(target_orders):
                removed = target_orders.pop(index)
                logger.info(
                    "[CARD] BRITAIN 生效 ULTRA，作废 %s 的 %s，理由=%s",
                    target_power, removed, effect.get("reason", ""),
                )
        elif card_id == "it_pact":
            if "ITALY" not in agents or not gather_possible_orders(game, "ITALY"):
                continue
            german_orders = orders_by_power.get("GERMANY", [])
            prompt = (
                "钢铁条约：你已看到德国本阶段指令，请重新提交意大利本阶段完整 orders。\n"
                f"德国指令：{german_orders}\n只返回 JSON {{\"orders\": [\"...\"]}}。"
            )
            response = await agents["ITALY"].client.generate_response(
                prompt, temperature=0.0, inject_random_seed=False
            )
            moves = agents["ITALY"].client._extract_moves(response, "ITALY") or []
            possible = gather_possible_orders(game, "ITALY")
            replacement, _ = agents["ITALY"].client._validate_orders(moves, possible)
            if replacement:
                orders_by_power["ITALY"] = replacement
                logger.info(
                    "[CARD] ITALY 生效 钢铁条约，基于德国指令重新下单，理由=%s",
                    effect.get("reason", ""),
                )
    return orders_by_power


def _str2bool(v: str) -> bool:
    v = str(v).lower()
    if v in {"1", "true", "t", "yes", "y"}:
        return True
    if v in {"0", "false", "f", "no", "n"}:
        return False
    raise argparse.ArgumentTypeError(f"Boolean value expected, got '{v}'")

def _bank_unused_builds(game, mechanics, allowance, raw_orders, snapshot, phase) -> None:
    """Bank unused peace-winter builds as reserve tokens (1937-1938).

    ``allowance`` is the pre-resolution build balance per power (engine hook
    result); ``raw_orders`` are the accepted winter orders; ``snapshot`` is
    the pre-resolution board (centers + unit locations).
    """
    if not allowance:
        return
    occupied_before: set = set()
    for snap in snapshot.values():
        occupied_before |= set(snap.get("unit_locs", set()))
    for power, allowed in allowance.items():
        if allowed <= 0:
            continue
        submitted = raw_orders.get(power, [])
        builds = sum(1 for o in submitted if str(o).strip().upper().endswith(" B"))
        unused = allowed - builds
        if unused <= 0:
            continue
        homes = home_centers_of(game, power)
        owned_before = snapshot.get(power, {}).get("centers", set())
        free = sum(1 for h in homes if h in owned_before and h not in occupied_before)
        if free <= 0:
            continue
        mechanics.peace.reserves.bank_unused(power, unused, free, phase)


def _detect_victory(game: Game, threshold: int | None = None) -> bool:
    """True iff any MAJOR power already owns ≥ `threshold` supply centres.

    Minors and breakaway reserves never win, even if they somehow reached
    the line (the engine's own win check has the same practical effect).
    """
    threshold = threshold or game.win or 18
    try:
        from ai_diplomacy.mechanics import MAJOR_POWERS
    except Exception:
        MAJOR_POWERS = None
    return any(
        len(p.centers) >= threshold
        and (MAJOR_POWERS is None or name in MAJOR_POWERS)
        for name, p in game.powers.items()
    )


def _check_v2_victories(game: Game, mechanics: Any, phase: str) -> Optional[dict]:
    """Snapshot the multi-victory standings (next game, §8.1).

    Builds the ``victories.summarize_victories`` snapshot from the live
    board + mechanics state (centres, resource stocks, treaty register,
    focus-event guarantees, satisfaction scores, year, map win line) and
    returns its summary. Conquest/economic winners are judged after every
    settled phase; diplomatic victory and final scores only when the
    year is >= 1945. Returns None when the victories module or the data
    is unavailable; never raises.
    """
    try:
        from ai_diplomacy.victories import summarize_victories
    except Exception:
        return None
    try:
        year = int(str(phase)[1:5])
    except Exception:
        year = None
    try:
        centers = {
            name: len(getattr(pwr, "centers", None) or [])
            for name, pwr in (getattr(game, "powers", {}) or {}).items()
        }
        stocks = {}
        res = getattr(mechanics, "resources", None)
        for pwr, stock in (getattr(res, "stock", None) or {}).items():
            if isinstance(stock, dict):
                stocks[pwr] = {
                    "production": int(stock.get("production") or 0),
                    "gold": int(stock.get("gold") or 0),
                }
        treaties: Any = {}
        try:
            reg = getattr(getattr(mechanics, "peace", None), "treaties", None)
            treaties = reg.to_dict() if reg is not None else {}
        except Exception:
            treaties = {}
        guarantees = [
            g
            for ev in (getattr(mechanics, "focus_events", None) or [])
            for g in (((ev or {}).get("guarantees") or []))
        ]
        satisfaction = dict(
            getattr(getattr(mechanics, "satisfaction", None), "scores", None) or {}
        )
        return summarize_victories({
            "centers": centers,
            "stocks": stocks,
            "treaties": treaties,
            "guarantees": guarantees,
            "satisfaction": satisfaction,
            "year": year,
            "win_line": getattr(game, "win", None),
        })
    except Exception as exc:  # noqa: BLE001 - victory check must not kill a phase
        logger.warning("[胜利] 多胜利结算失败：%s", exc)
        return None

def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Run a Diplomacy game simulation with configurable parameters."
    )
    parser.add_argument(
        "--run_dir",
        type=str,
        default="",
        help="Directory for results. If it exists, the game resumes. If not, it's created. Defaults to a new timestamped directory.",
    )
    parser.add_argument(
        "--output",            # alias for back compatibility
        dest="run_dir",        # write to the same variable as --run_dir
        type=str,
        help=argparse.SUPPRESS # hides it from `--help`
    )
    parser.add_argument(
        "--critical_state_analysis_dir",
        type=str,
        default="",
        help="Resumes from the game state in --run_dir, but saves new results to a separate dir, leaving the original run_dir intact.",
    )
    parser.add_argument(
        "--resume_from_phase",
        type=str,
        default="",
        help="Phase to resume from (e.g., 'S1902M'). Requires --run_dir. IMPORTANT: This option clears any existing phase results ahead of & including the specified resume phase.",
    )
    parser.add_argument(
        "--end_at_phase",
        type=str,
        default="",
        help="Phase to end the simulation after (e.g., 'F1905M').",
    )
    parser.add_argument(
        "--max_year",
        type=int,
        help="Maximum year to simulate. The game will stop once this year is reached.",
    )
    parser.add_argument(
        "--num_negotiation_rounds",
        type=int,
        default=0,
        help="Number of negotiation rounds per phase.",
    )
    parser.add_argument(
        "--models",
        type=str,
        default="",
        help=(
            "Comma-separated list of model names to assign to powers in order. "
            "The order is: BRITAIN, FRANCE, GERMANY, ITALY, POLAND, SOVIET, SPAIN, USA."
        ),
    )
    parser.add_argument(
        "--planning_phase", 
        action="store_true",
        help="Enable the planning phase for each power to set strategic directives.",
    )
    parser.add_argument(
        "--max_tokens",
        type=int,
        default=16000,
        help="Maximum number of new tokens to generate per LLM call (default: 16000)."
    )
    parser.add_argument(
        "--seed_base",
        type=int,
        default=42,
        help="RNG seed placeholder for compatibility with experiment_runner. Currently unused."
    )
    parser.add_argument(
        "--max_tokens_per_model",
        type=str,
        default="",
        help="Comma-separated list of per-power token limits (in order: BRITAIN, FRANCE, GERMANY, ITALY, POLAND, SOVIET, SPAIN, USA). Overrides --max_tokens."
    )
    parser.add_argument(
        "--prompts_dir",
        type=str,
        default=None,
        help="Path to the directory containing prompt files. Defaults to the packaged prompts directory."
    )
    parser.add_argument(
        "--simple_prompts",
        type=_str2bool,
        nargs="?",
        const=True,
        default=True,
        help=(
            "When true (1 / true / yes) the engine switches to simpler prompts which low-midrange models handle better."
        ),
    )
    parser.add_argument(
        "--generate_phase_summaries",
        type=_str2bool,
        nargs="?",
        const=True,
        default=False,
        help=(
            "When true (1 / true / yes / default) generates narrative phase summaries. "
            "Set to false (0 / false / no) to skip phase summary generation."
        ),
    )
    parser.add_argument(
        "--use_unformatted_prompts",
        type=_str2bool,
        nargs="?",
        const=True,
        default=False,
        help=(
            "When true (1 / true / yes / default) uses two-step approach: unformatted prompts + Gemini Flash formatting. "
            "Set to false (0 / false / no) to use original single-step formatted prompts."
        ),
    )
    parser.add_argument(
        "--country_specific_prompts",
        type=_str2bool,
        nargs="?",
        const=True,
        default=False,
        help=(
            "When true (1 / true / yes) enables country-specific order and conversation prompts. "
            "Each power will use their own custom prompts if available (e.g., order_instructions_movement_phase_france.txt). "
            "Falls back to generic prompts if country-specific not found."
        ),
    )

    return parser.parse_args()


async def main():
    args = parse_arguments()
    start_whole = time.time()

    logger.info(f"args.simple_prompts = {args.simple_prompts} (type: {type(args.simple_prompts)}), args.prompts_dir = {args.prompts_dir}")
    logger.info(f"config.SIMPLE_PROMPTS before update = {config.SIMPLE_PROMPTS}")
    
    # IMPORTANT: Check if user explicitly provided a prompts_dir
    user_provided_prompts_dir = args.prompts_dir is not None
    
    if args.simple_prompts:
        config.SIMPLE_PROMPTS = True
        if args.prompts_dir is None:
            pkg_root = os.path.join(os.path.dirname(__file__), "ai_diplomacy")
            args.prompts_dir = os.path.join(pkg_root, "prompts_simple")
            logger.info(f"Set prompts_dir to {args.prompts_dir} because simple_prompts=True and prompts_dir was None")
        else:
            # User provided their own prompts_dir, but simple_prompts is True
            # This is likely a conflict - warn the user
            logger.warning(f"Both --simple_prompts=True and --prompts_dir={args.prompts_dir} were specified. Using user-provided prompts_dir.")
    else:
        logger.info(f"simple_prompts is False, using prompts_dir: {args.prompts_dir}")

    # Prompt-dir validation & mapping
    try:
        logger.info(f"About to parse prompts_dir: {args.prompts_dir}")
        args.prompts_dir_map = parse_prompts_dir_arg(args.prompts_dir)
        logger.info(f"prompts_dir_map after parsing: {args.prompts_dir_map}")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    # Handle phase summaries flag - import narrative module only if enabled
    if args.generate_phase_summaries:
        import ai_diplomacy.narrative
        logger.info("Phase summary generation enabled")
    else:
        logger.info("Phase summary generation disabled")

    # Handle unformatted prompts flag
    if args.use_unformatted_prompts:
        config.USE_UNFORMATTED_PROMPTS = True
        logger.info("Using two-step approach: unformatted prompts + Gemini Flash formatting")
    else:
        config.USE_UNFORMATTED_PROMPTS = False
        logger.info("Using original single-step formatted prompts")
    
    # Handle country-specific prompts flag
    if args.country_specific_prompts:
        config.COUNTRY_SPECIFIC_PROMPTS = True
        logger.info("Country-specific prompts enabled - powers will use their custom prompts when available")
    else:
        config.COUNTRY_SPECIFIC_PROMPTS = False
        logger.info("Using generic prompts for all powers")

    if args.max_year == None:
        if args.end_at_phase:
            # infer the max year
            args.max_year = int(args.end_at_phase[1:5])
        else:
            raise Exception("--max_year is required.")

    # --- Determine Run Directory and Mode (New vs. Resume) ---
    run_dir = args.run_dir
    is_resuming = False
    if run_dir and os.path.exists(run_dir) and not args.critical_state_analysis_dir:
        is_resuming = True
    
    if args.critical_state_analysis_dir:
        if not run_dir:
            raise ValueError("--run_dir must be given when using --critical_state_analysis_dir")

        original_run_dir = run_dir                      # where the live game lives
        run_dir = args.critical_state_analysis_dir      # where new artefacts will be written
        os.makedirs(run_dir, exist_ok=True)

        # copy the most-recent game snapshot so we can resume from it
        src = os.path.join(original_run_dir, "lmvsgame.json")
        dst = os.path.join(run_dir,        "lmvsgame.json")
        if not os.path.exists(src):
            raise FileNotFoundError(f"No saved game found at {src}")
        if not os.path.exists(dst):
            shutil.copy2(src, dst)

        is_resuming = True                              # we *are* continuing a game
        logger.info(
            "Critical state analysis: resuming from %s, writing new results to %s",
            original_run_dir, run_dir,
        )

    
    if not run_dir:
        # Default behavior: create a new timestamped directory
        timestamp_str = time.strftime("%Y%m%d_%H%M%S")
        run_dir = f"./results/{timestamp_str}"
    
    os.makedirs(run_dir, exist_ok=True)
    logger.info(f"Using result directory: {run_dir}")

    # --- 2. Setup Logging and File Paths ---
    general_log_file_path = os.path.join(run_dir, "general_game.log")
    file_handler = logging.FileHandler(general_log_file_path, mode='a')
    file_formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - [%(funcName)s:%(lineno)d] - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler.setFormatter(file_formatter)
    file_handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(file_handler)
    logger.info(f"General game logs will be appended to: {general_log_file_path}")

    game_file_name = "lmvsgame.json"
    game_file_path = os.path.join(run_dir, game_file_name)
    llm_log_file_path = os.path.join(run_dir, "llm_responses.csv")
    model_error_stats = defaultdict(lambda: {"conversation_errors": 0, "order_decoding_errors": 0})

    # --- 3. Initialize or Load Game State ---
    game: Game
    agents: Dict[str, DiplomacyAgent]
    game_history: GameHistory
    run_config: Namespace = args # Default to current args

    # --- 3b. Mid-phase checkpoint: loaded once, used by the branches below.
    # A checkpoint overlays mid-phase progress (negotiation rounds, plans,
    # diaries) onto a resume. Any problem -> full phase replay / new game.
    _payload = load_checkpoint(run_dir) if checkpoint_enabled() else None
    checkpoint_progress = None
    _loaded_from_save = False
    if is_resuming:
        try:
            # When resuming, we always use the provided params (they will override the params used in the saved state)
            game, agents, game_history, _ = load_game_state(run_dir, game_file_name, run_config, args.resume_from_phase)
            _loaded_from_save = True
            logger.info(f"Successfully resumed game from phase: {game.get_current_phase()}.")
        except (FileNotFoundError, ValueError) as e:
            logger.error(f"Could not resume game: {e}. Starting a new game instead.")
            is_resuming = False # Fallback to new game

    if _loaded_from_save and _payload is not None:
        # Normal case: overlay the checkpoint onto the loaded save.
        try:
            agents, checkpoint_progress = restore_checkpoint(
                game, agents, game_history, _payload, run_config
            )
        except Exception as exc:  # noqa: BLE001 - fall back to full replay
            logger.warning("[断点] 断点不可用（%s），整阶段重跑。", exc)
            checkpoint_progress = None
    elif not _loaded_from_save and _payload is not None:
        # No save (no phase ever settled) but a checkpoint exists: rebuild
        # from the fresh map — the board state of a game that never settled
        # a phase — and overlay the checkpoint. restore_checkpoint rejects
        # a checkpoint for any phase but the fresh game's first phase.
        try:
            game = Game(map_name=os.environ.get("DIP_MAP", "europe1939"))
            game.card_manager = CardManager()
            game_history = GameHistory()
            if not hasattr(game, "phase_summaries"):
                game.phase_summaries = {}
            agents, checkpoint_progress = restore_checkpoint(
                game, {}, game_history, _payload, run_config
            )
            is_resuming = True
            logger.info("[断点] 无存档，从断点重建对局（%s）。", _payload["phase"])
        except Exception as exc:  # noqa: BLE001 - fall back to a new game
            logger.warning("[断点] 断点重建失败（%s），开新局。", exc)
            checkpoint_progress = None

    if not _loaded_from_save and checkpoint_progress is None:
        game = Game(map_name=os.environ.get("DIP_MAP", "europe1939"))
        game.card_manager = CardManager()
        game_history = GameHistory()
        if not hasattr(game, "phase_summaries"):
            game.phase_summaries = {}
        agents = await initialize_new_game(run_config, game, game_history, llm_log_file_path)
        # A fresh game must never pick up a stale checkpoint.
        clear_checkpoint(run_dir)

    if getattr(game, "card_manager", None) is None:
        game.card_manager = CardManager()
    # 1939 mechanics state (events + exile); attached once, persisted with saves.
    get_mechanics_manager(game)

    if _detect_victory(game):
        # is_game_done is a read-only property (phase == 'COMPLETED'); a
        # loaded save with a winner is already finished by the engine, so
        # just log it — the while loop below checks the property.
        logger.info(
            "Game already complete on load – a major power has reached "
            f"the win threshold (current phase {game.get_current_phase()})."
        )

    # --- 4. Main Game Loop ---
    while not game.is_game_done:
        phase_start = time.time()
        current_phase = game.get_current_phase()
        current_short_phase = game.current_short_phase

        # --- 4a. Termination Checks ---
        year_int = int(current_phase[1:5])
        if year_int > run_config.max_year:
            logger.info(f"Reached max year {run_config.max_year}, stopping simulation.")
            break
        if run_config.end_at_phase and current_phase == run_config.end_at_phase:
            logger.info(f"Reached end phase {run_config.end_at_phase}, stopping simulation.")
            break

        logger.info(f"PHASE: {current_phase} (time so far: {time.time() - start_whole:.2f}s)")
        # A restored checkpoint already applied the phase-start effects
        # (event draw, winter setup, card countdown) for this phase.
        from_checkpoint = (
            checkpoint_progress is not None
            and checkpoint_progress.get("phase") == current_phase
        )
        if not from_checkpoint:
            game_history.add_phase(current_phase)
            card_manager = get_card_manager(game)
            card_manager.begin_phase(current_phase)
            # 1939 mechanics, phase start: expire/activate events, draw the yearly
            # Spring event (before negotiations, so it is known during talks),
            # and finalize winter exile funding before orders are generated.
            mechanics = get_mechanics_manager(game)
            if current_short_phase.endswith("M"):
                mechanics.events.begin_phase(game, current_phase)
                if is_spring_phase(current_phase):
                    mechanics.events.draw_event(game, game_history, current_phase)
                # Focus trees (next game): complete due focuses at the
                # start of the movement phase, before negotiations, so the
                # completion (and any annexation event it opens) is known
                # during talks. No-op when DIP_FOCUS_TREES is off.
                mechanics.complete_focuses(game, current_phase)
            if is_adjustment_phase(current_phase):
                mechanics.exile.begin_winter(game, current_phase)
                mechanics.peace.reserves.begin_winter(current_phase)
                # Fixed-date events (Pacific War fires once at W1941A),
                # then the resource winter settlement (transfers first,
                # then conversions, occupation, production, fixed bonus).
                mechanics.events.check_scheduled_events(game, current_phase)
                mechanics.resources.begin_winter(game, current_phase)
            for agent in agents.values():
                if agent.card_model_phases_remaining > 0:
                    agent.card_model_phases_remaining -= 1
                    if agent.card_model_phases_remaining == 0 and agent.card_original_model_id:
                        # card_original_model_id is only the bare model name;
                        # resolve it against the launcher's routed --models
                        # specs, or the bare name falls through to the default
                        # OpenAIClient and dies with "OPENAI_API_KEY missing".
                        original_spec = resolve_model_spec(
                            agent.card_original_model_id, run_config.models
                        )
                        replacement = load_model_client(original_spec, prompts_dir=agent.prompts_dir)
                        replacement.max_tokens = agent.client.max_tokens
                        replacement.set_system_prompt(agent.client.system_prompt)
                        agent.client = replacement
                        logger.info("[CARD] %s 结束模型牌，恢复 %s", agent.power_name, agent.card_original_model_id)
                        agent.card_active_model_id = None
            # Phase-start checkpoint: preserves the event draw etc. even if
            # the game dies during the first negotiation round.
            await save_checkpoint(
                run_dir, game, agents, game_history,
                {"rounds_done": 0, "planning_done": False,
                 "diaries_done": False, "round_message_counts": []},
            )
        else:
            card_manager = get_card_manager(game)
            mechanics = get_mechanics_manager(game)
            logger.info("[断点] %s 从断点继续，跳过阶段开始步骤。", current_phase)

        # --- 4b. Pre-Order Generation Steps (Movement Phases Only) ---
        if current_short_phase.endswith("M"):
            _rounds_done = checkpoint_progress.get("rounds_done", 0) if from_checkpoint else 0
            _neg_counts = list(checkpoint_progress.get("round_message_counts", [])) if from_checkpoint else []

            async def _on_round_complete(round_index: int) -> None:
                _phase = game_history._get_phase(current_short_phase)
                _total = len(_phase.messages) if _phase is not None else 0
                _neg_counts.append(_total - sum(_neg_counts))
                await save_checkpoint(
                    run_dir, game, agents, game_history,
                    {"rounds_done": round_index + 1, "planning_done": False,
                     "diaries_done": False, "round_message_counts": list(_neg_counts)},
                )

            if run_config.num_negotiation_rounds > 0:
                if _rounds_done < run_config.num_negotiation_rounds:
                    game_history = await conduct_negotiations(
                        game, agents, game_history, model_error_stats,
                        max_rounds=run_config.num_negotiation_rounds, log_file_path=llm_log_file_path,
                        start_round=_rounds_done,
                        round_message_counts=list(_neg_counts),
                        on_round_complete=_on_round_complete,
                    )
                else:
                    logger.info("[断点] 谈判 %d 轮已全部恢复，跳过。", run_config.num_negotiation_rounds)
            _planning_done = checkpoint_progress.get("planning_done", False) if from_checkpoint else False
            if run_config.planning_phase and not _planning_done:
                await planning_phase(
                    game, agents, game_history, model_error_stats, log_file_path=llm_log_file_path,
                )
                await save_checkpoint(
                    run_dir, game, agents, game_history,
                    {"rounds_done": run_config.num_negotiation_rounds, "planning_done": True,
                     "diaries_done": False, "round_message_counts": list(_neg_counts)},
                )
            elif run_config.planning_phase:
                logger.info("[断点] 规划阶段已恢复，跳过。")

            _diaries_done = checkpoint_progress.get("diaries_done", False) if from_checkpoint else False
            if not _diaries_done:
                neg_diary_tasks = [
                    agent.generate_negotiation_diary_entry(game, game_history, llm_log_file_path)
                    for agent in agents.values() if is_active(game, agent.power_name)
                ]
                if neg_diary_tasks:
                    diary_results = await asyncio.gather(*neg_diary_tasks, return_exceptions=True)
                    if os.environ.get("DIP_STRICT_MODEL_RESPONSES") == "1":
                        failures = [result for result in diary_results if isinstance(result, Exception)]
                        if failures:
                            raise RuntimeError(f"Strict model pause during diary generation: {failures[0]}") from failures[0]
                # Exile decisions recorded in the diaries take effect before orders.
                get_mechanics_manager(game).exile.resolve_pending(game, current_phase)
                # 1937 systems: treaty/claim/parade intents and puppet requests.
                get_mechanics_manager(game).peace.resolve_pending(game, current_phase)
                get_mechanics_manager(game).puppets.resolve_pending(game, current_phase)
                await save_checkpoint(
                    run_dir, game, agents, game_history,
                    {"rounds_done": run_config.num_negotiation_rounds, "planning_done": True,
                     "diaries_done": True, "round_message_counts": list(_neg_counts)},
                )
            else:
                logger.info("[断点] 谈判日记与机制决议已恢复，跳过。")

        # --- 4c. Parallel Order Generation and Diary Consolidation ---
        # Start diary consolidation in parallel with order generation
        consolidation_future = None
        if current_short_phase.startswith("S") and current_short_phase.endswith("M"):
            consolidation_tasks = [
                run_diary_consolidation(agent, game, llm_log_file_path,
                                        prompts_dir=agent.prompts_dir)
                for agent in agents.values()
                if is_active(game, agent.power_name)
            ]
            if consolidation_tasks:
                # Start consolidation tasks but don't await yet
                consolidation_future = asyncio.gather(*consolidation_tasks, return_exceptions=True)

        # Order Generation (proceeds with current diary state)
        logger.info("Getting orders from agents...")
        board_state = game.get_state()
        order_tasks = []
        for power_name, agent in agents.items():
            if is_active(game, power_name):
                possible_orders = gather_possible_orders(game, power_name)
                if not possible_orders:
                    game.set_orders(power_name, [])
                    continue
                
                order_tasks.append(
                    get_valid_orders(
                        game, agent.client, board_state, power_name, possible_orders,
                        game_history, model_error_stats,
                        agent_goals=agent.goals, agent_relationships=agent.relationships,
                        agent_private_diary_str=agent.get_latest_phase_diary_entries(), # only include latest phase in orders prompt
                        log_file_path=llm_log_file_path, phase=current_phase,
                    )
                )
        
        order_results = await asyncio.gather(*order_tasks, return_exceptions=True)
        if os.environ.get("DIP_STRICT_MODEL_RESPONSES") == "1":
            failures = [result for result in order_results if isinstance(result, Exception)]
            if failures:
                raise RuntimeError(f"Strict model pause during order generation: {failures[0]}") from failures[0]
        
        # Ensure consolidation completes before proceeding to diary entries
        if consolidation_future:
            await consolidation_future
        
        active_powers = [p for p, a in agents.items() if is_active(game, p)]
        order_power_names = [p for p in active_powers if gather_possible_orders(game, p)]
        submitted_orders_this_phase = defaultdict(list)

        raw_orders_by_power = {}
        card_plays_by_power = {}
        bonus_moves_by_power = {}
        for i, result in enumerate(order_results):
            p_name = order_power_names[i]
            card_play = None
            bonus_move = None
            puppet_orders = None
            mechanics_fields = None

            if isinstance(result, Exception):
                logger.error("Error getting orders for %s: %s", p_name, result, exc_info=result)
                valid, invalid = [], []
            else:
                valid   = result.get("valid", [])
                invalid = result.get("invalid", [])
                card_play = result.get("card")
                bonus_move = result.get("bonus_move")
                puppet_orders = result.get("puppet_orders")
                mechanics_fields = result.get("mechanics")

            # Three-fixes layer 1: mechanics fields written in the order
            # JSON (focus_start, treaty_offer/accept, resource_transfer,
            # ...) are recorded here. Diaries alone never carried them,
            # so without this the fields were silently dropped every
            # phase. Tolerant: registries ignore bad input, never raise.
            if isinstance(mechanics_fields, dict):
                try:
                    _record_mechanics_fields(game, p_name, mechanics_fields)
                except Exception as exc:
                    logger.warning("[机制] %s 指令机制字段记录失败：%s", p_name, exc)

            if card_play is not None and current_short_phase.endswith("M"):
                accepted, card_error = card_manager.validate_play(p_name, card_play, current_phase, game=game)
                if accepted:
                    card_plays_by_power[p_name] = card_play
                    # Model and cluster cards are active immediately; other
                    # cards have already been queued by validate_play.
                    card_id = str(card_play.get("card", "")).lower()
                    upgraded_model = upgrade_model_spec(card_id)
                    if upgraded_model:
                        agent = agents[p_name]
                        if agent.card_original_model_id is None:
                            agent.card_original_model_id = agent.client.model_name
                        replacement = load_model_client(upgraded_model, prompts_dir=agent.prompts_dir)
                        replacement.max_tokens = agent.client.max_tokens
                        replacement.set_system_prompt(agent.client.system_prompt)
                        agent.client = replacement
                        agent.card_active_model_id = upgraded_model
                        agent.card_model_phases_remaining = 4
                        logger.info("[CARD] %s 生效 升级 -> %s", p_name, upgraded_model)
                    if card_id == "es_wind":
                        target_power = str(card_play.get("target", "")).upper()
                        if target_power in agents[p_name].relationships:
                            agents[p_name].relationships[target_power] = "Friendly"
                            card_manager.relationship_events.append({
                                "power": p_name, "target": target_power,
                                "reason": str(card_play.get("reason", "")),
                            })
                            logger.info("[CARD] %s 生效 见风使舵，转向 %s", p_name, target_power)
                else:
                    logger.info("[CARD] %s 非法出牌忽略 card=%s 原因=%s", p_name, card_play.get("card") if isinstance(card_play, dict) else card_play, card_error)

            # what the engine will actually execute
            raw_orders_by_power[p_name] = valid

            # Germany's bonus move (passive) is applied after resolution.
            if bonus_move:
                bonus_moves_by_power[p_name] = bonus_move
            if puppet_orders and current_short_phase.endswith("M"):
                try:
                    get_mechanics_manager(game).puppets.record_directives(
                        game, p_name, puppet_orders, current_phase
                    )
                except Exception as exc:
                    logger.warning("[傀儡] %s 的傀儡指令记录失败：%s", p_name, exc)

            # what we record for prompt/history purposes
            submitted_orders_this_phase[p_name] = valid + invalid

            # diary entry only for the orders we tried to submit
            if False: # disabled for now
                if valid or invalid:
                    await agents[p_name].generate_order_diary_entry(
                        game, valid + invalid, llm_log_file_path
                    )
                
        if current_short_phase.endswith("M"):
            raw_orders_by_power = await apply_special_card_actions(
                game, agents, raw_orders_by_power, current_phase
            )
        # Apply public special-card rewrites only after all orders are known.
        raw_orders_by_power = prepare_special_orders(game, raw_orders_by_power)
        # 1939 mechanics: passive + event order filters (support-required
        # attacks, strikes, storm, Winter General). Needs all orders known.
        if current_short_phase.endswith("M"):
            raw_orders_by_power, _mechanics_forbidden = filter_mechanics_orders(
                game, raw_orders_by_power, current_phase,
                get_mechanics_manager(game).events.active_filter_effect(),
            )
        for p_name, valid in raw_orders_by_power.items():
            game.set_orders(p_name, valid)

        # --- 4c2. Pre-resolution snapshot for the 1937 systems ---
        # Satisfaction scoring, grievances and reserve banking all compare
        # the pre-resolution board with the post-resolution one.
        _pre_snapshot: dict = {}
        _centers_before: dict = {}
        _units_before: dict = {}
        for _pname, _power in game.powers.items():
            _locs = {unit_loc(u) for u in _power.units}
            _centers = {str(c).upper()[:3] for c in _power.centers}
            _pre_snapshot[_pname] = {"centers": _centers, "units": len(_power.units), "unit_locs": _locs}
            for _c in _centers:
                _centers_before[_c] = _pname
            for _loc in _locs:
                _units_before[_loc] = _pname
        _winter_allowance: dict = {}
        if is_adjustment_phase(current_phase):
            _mech = get_mechanics_manager(game)
            for _pname, _power in game.powers.items():
                _winter_allowance[_pname] = _mech.adjust_build_balance(
                    game, _pname, len(_power.centers) - len(_power.units)
                )

        # --- 4d. Process Phase ---
        completed_phase = current_phase
        game.process()
        logger.info(f"Results for {current_phase}:")
        for power_name, power in game.powers.items():
            logger.info(f"{power_name}: {power.centers}")

        # --- 4d2. Mechanics post-resolution effects ---
        mechanics = get_mechanics_manager(game)
        if current_short_phase.endswith("M") and is_spring_phase(current_phase) and passives_enabled():
            bonus = bonus_moves_by_power.get("GERMANY")
            if bonus:
                ok, why = apply_bonus_move(
                    game, "GERMANY", str(bonus.get("unit", "")), str(bonus.get("target", "")),
                    submitted_orders_this_phase.values(),
                )
                if not ok:
                    logger.info("[被动] 德国机动战奖励移动被忽略：%s", why)
        registry = mechanics.exile
        registry.detect_triggers(game, completed_phase)
        registry.check_hosts_down(game, completed_phase)
        registry.check_restorations(game, completed_phase)
        if current_short_phase.endswith("M"):
            registry.end_movement_phase(game, completed_phase)
        if is_adjustment_phase(current_phase):
            registry.complete_winter(game, completed_phase)

        # --- 4d3. 1937 systems post-resolution effects ---
        mechanics.last_completed_phase = completed_phase
        try:
            _attacks = detect_attacks(raw_orders_by_power, _centers_before, _units_before)
        except Exception as exc:
            logger.warning("[机制] 攻击检测失败：%s", exc)
            _attacks = []
        try:
            mechanics.resources.record_attacks(_attacks, completed_phase)
        except Exception as exc:
            logger.warning("[资源] 交战记录失败：%s", exc)
        try:
            mechanics.ungarrison_occupied(game)
        except Exception as exc:
            logger.warning("[机制] 驻军更新失败：%s", exc)
        if current_short_phase.endswith("M"):
            try:
                mechanics.peace.grievances.check_claim_intrusions(
                    game, completed_phase, mechanics.peace.claims
                )
                mechanics.peace.grievances.check_puppet_attacks(
                    _centers_before, game, completed_phase, mechanics.puppets
                )
                mechanics.peace.treaties.check_betrayals(
                    _attacks, completed_phase, mechanics.satisfaction
                )
                mechanics.peace.treaties.check_joint_attacks(_attacks, completed_phase)
                mechanics.peace.grievances.evaluate(
                    _attacks, completed_phase, mechanics.satisfaction
                )
                mechanics.puppets.check_overlords_down(game, completed_phase)
                mechanics.puppets.check_puppet_losses(game, completed_phase)
            except Exception as exc:
                logger.warning("[机制] 和平/傀儡结算失败：%s", exc)
            try:
                from ai_diplomacy.judge import get_director as _get_judge

                sat_report = mechanics.satisfaction.score_phase(
                    game, completed_phase, _pre_snapshot, _attacks,
                    mechanics, _get_judge(), mechanics.rng,
                )
                # Split-awareness (§8.2): when the reserve agent already
                # exists, hand it the split cause + first diary entry now.
                # (When it does not exist yet, the cause waits in
                # satisfaction.reserve_cause for the agent-creation path.)
                for _split in sat_report.get("splits", []):
                    _reserve = _split.get("reserve")
                    _cause = mechanics.satisfaction.reserve_cause.get(_reserve)
                    if not _cause:
                        continue
                    # Split-awareness (§8.2): the reserve agent does not
                    # exist at game start (no centres), so create it now
                    # or the new state could never negotiate or order.
                    if _reserve not in agents:
                        try:
                            await activate_reserve_agent(
                                game, agents, _reserve, run_config,
                                game_history, llm_log_file_path,
                            )
                        except Exception as exc:  # noqa: BLE001 - creation is best-effort
                            logger.warning("[分裂] 预留智能体创建失败：%s", exc)
                    if _reserve in agents:
                        agents[_reserve].apply_split_cause(
                            _cause,
                            diary_seed=mechanics.satisfaction.reserve_diary_seed.get(_reserve),
                            phase=mechanics.satisfaction.reserve_split_phase.get(_reserve),
                        )
            except Exception as exc:
                logger.warning("[机制] 满意度评分失败：%s", exc)
            # Germany strengthening (next game, §2), after scoring so the
            # judge's facts stay battle-pure: the Poland trigger chain
            # (one-off centre transfers) and the 1939+ inaction penalty
            # (Germany -2 per movement phase with no attack). Both are
            # no-ops when their conditions are not met.
            try:
                check_poland_trigger(game, mechanics, _attacks, completed_phase)
            except Exception as exc:
                logger.warning("[机制] 波苏触发链结算失败：%s", exc)
            try:
                check_germany_inaction_penalty(mechanics, _attacks, completed_phase)
            except Exception as exc:
                logger.warning("[机制] 德国无进攻惩罚失败：%s", exc)
            # Focus-tree guarantee breach (next game, §1): Germany attacks
            # a guaranteed annexation target -> each guarantor -5
            # satisfaction, announced. Same region as the trigger chain
            # above; no-op when there are no guarantees (or the switch
            # is off, since no events can exist then).
            try:
                from ai_diplomacy.focus_trees import check_guarantee_breach

                _guarantees = [
                    g
                    for _ev in (getattr(mechanics, "focus_events", None) or [])
                    for g in (((_ev or {}).get("guarantees") or []))
                ]
                for _breach in check_guarantee_breach(_attacks, _guarantees):
                    mechanics.satisfaction.adjust(
                        _breach["guarantor"], _breach["satisfaction_penalty"],
                        f"担保被违背：德国进攻 {_breach['target']}",
                    )
                    mechanics.satisfaction.announce(
                        completed_phase,
                        f"【担保被违背】德国进攻受担保的 {_breach['target']}，"
                        f"担保国 {_breach['guarantor']} 满意度 -5。",
                    )
            except Exception as exc:
                logger.warning("[机制] 担保违背结算失败：%s", exc)
        if is_adjustment_phase(current_phase):
            try:
                _bank_unused_builds(
                    game, mechanics, _winter_allowance, raw_orders_by_power,
                    _pre_snapshot, completed_phase,
                )
                mechanics.peace.reserves.complete_winter()
                mechanics.resources.complete_winter()
            except Exception as exc:
                logger.warning("[机制] 预备役结算失败：%s", exc)

        # --- 4e. Post-Processing and State Updates ---
        phase_history_from_game = game.get_phase_history()
        if phase_history_from_game:
            last_phase_from_game = phase_history_from_game[-1]
            if last_phase_from_game.name == completed_phase:
                phase_obj_in_my_history = game_history._get_phase(completed_phase)
                if phase_obj_in_my_history:
                    # Store the orders the agents generated
                    phase_obj_in_my_history.submitted_orders_by_power = submitted_orders_this_phase
                    # Store the orders the engine actually accepted
                    phase_obj_in_my_history.orders_by_power = last_phase_from_game.orders
                    
                    # Store the results for the accepted orders
                    converted_results = defaultdict(list)
                    if last_phase_from_game.results:
                        for pwr, res_list in last_phase_from_game.results.items():
                            converted_results[pwr] = [[res] for res in res_list]
                    phase_obj_in_my_history.results_by_power = converted_results
                    logger.debug(f"Populated submitted/accepted order and result history for phase {completed_phase}.")

        phase_summary = game.phase_summaries.get(current_phase, "(Summary not generated)")
        all_orders_this_phase = game.order_history.get(current_short_phase, {})
        
        # Phase Result Diary Entries
        if current_short_phase.endswith("M"):
            phase_result_diary_tasks = [
                agent.generate_phase_result_diary_entry(game, game_history, phase_summary, all_orders_this_phase, llm_log_file_path, current_short_phase)
                for agent in agents.values() if is_active(game, agent.power_name)
            ]
            if phase_result_diary_tasks:
                await asyncio.gather(*phase_result_diary_tasks, return_exceptions=True)

        

        # Agent State Updates
        if current_short_phase.endswith("M") and run_config.num_negotiation_rounds == 0: # r'ships are updated in negotiation round. otherwise in no press, updated in a separate step.
            current_board_state = game.get_state()
            state_update_tasks = [
                agent.analyze_phase_and_update_state(game, current_board_state, phase_summary, game_history, llm_log_file_path)
                for agent in agents.values() if is_active(game, agent.power_name)
            ]
            if state_update_tasks:
                await asyncio.gather(*state_update_tasks, return_exceptions=True)
            # No-press mode: exile intents come from state updates instead.
            get_mechanics_manager(game).exile.resolve_pending(game, current_phase)
            get_mechanics_manager(game).peace.resolve_pending(game, current_phase)
            get_mechanics_manager(game).puppets.resolve_pending(game, current_phase)

        # --- 4f. Save State At End of Phase ---
        # Multi-victory (next game, §8.1): conquest/economic are judged
        # after every settled phase. A winner is written into this
        # phase's summary (so it is saved) and stops the game after the
        # save. The engine already ends the game on a conquest win; the
        # economic line needs this explicit stop.
        _v2_winner = None
        try:
            _v2 = _check_v2_victories(game, get_mechanics_manager(game), completed_phase)
            if _v2:
                _cw = (_v2.get("conquest") or {}).get("winner")
                _ew = (_v2.get("economic") or {}).get("winner")
                if _cw or _ew:
                    _v2_winner = _cw or _ew
                    _kind = "征服" if _cw else "经济"
                    _line = f"\n【胜利】{_kind}线达成：{_v2_winner} 获胜。"
                    _cur = game.phase_summaries.get(completed_phase) or ""
                    game.phase_summaries[completed_phase] = _cur + _line
                    logger.info("[胜利] %s线达成：%s（%s）", _kind, _v2_winner, completed_phase)
        except Exception as exc:  # noqa: BLE001 - victory check must not kill a phase
            logger.warning("[胜利] 胜利结算失败：%s", exc)
        await save_game_state(game, agents, game_history, game_file_path, run_config, completed_phase)
        # The phase settled: its checkpoint is obsolete.
        clear_checkpoint(run_dir)
        checkpoint_progress = None
        logger.info(f"Phase {current_phase} took {time.time() - phase_start:.2f}s")
        if _v2_winner:
            break

    # --- 5. Game End ---
    total_time = time.time() - start_whole
    logger.info(f"Game ended after {total_time:.2f}s. Final state saved in {run_dir}")

    # Final multi-victory standings (next game, §8.1): diplomatic
    # victory and final scores only exist once the game reaches 1945.
    # The last settled phase carries the year; fall back to the current
    # phase when the loop never ran (game already done on load).
    _final_victories = None
    try:
        try:
            _last_phase = completed_phase
        except NameError:
            # The loop never ran (game already done on load).
            _last_phase = game.get_current_phase()
        _final_victories = _check_v2_victories(game, get_mechanics_manager(game), _last_phase)
        if _final_victories:
            logger.info("[胜利] 终局结算：%s", _final_victories)
    except Exception as exc:  # noqa: BLE001 - final summary must not kill shutdown
        logger.warning("[胜利] 终局结算失败：%s", exc)

    # Save final overview stats
    overview_file_path = os.path.join(run_dir, "overview.jsonl")
    with open(overview_file_path, "w") as overview_file:
        # ---- make Namespace JSON-safe ----------------------------------
        cfg = vars(run_config).copy()
        if "prompts_dir_map" in cfg and isinstance(cfg["prompts_dir_map"], dict):
            cfg["prompts_dir_map"] = {p: str(path) for p, path in cfg["prompts_dir_map"].items()}
        # ----------------------------------------------------------------
        overview_file.write(json.dumps(model_error_stats) + "\n")
        overview_file.write(json.dumps(getattr(game, 'power_model_map', {})) + "\n")
        overview_file.write(json.dumps(cfg) + "\n")
        if _final_victories is not None:
            overview_file.write(json.dumps(_final_victories, ensure_ascii=False) + "\n")

    logger.info("Done.")


if __name__ == "__main__":
    asyncio.run(main())
