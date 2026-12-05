"""
Module for constructing prompts for LLM interactions in the Diplomacy game.
"""

import logging
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Any  # Added Any for game type placeholder

from config import config
from .utils import load_prompt, get_prompt_path, get_board_state, us_isolation_active
from .exile import is_active
from .mechanics import mechanics_context_for_power
from .possible_order_context import (
    generate_rich_order_context,
    generate_rich_order_context_xml,
)
from .game_history import GameHistory  # Assuming GameHistory is correctly importable
from .cards import card_context_for_power, get_card_manager

# placeholder for diplomacy.Game to avoid circular or direct dependency if not needed for typehinting only
# from diplomacy import Game # Uncomment if 'Game' type hint is crucial and available

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)  # Or inherit from parent logger

# --- Home-center lookup -------------------------------------------
HOME_CENTERS: dict[str, list[str]] = {
    # 1937-v2 map home centers (VIE/TYR now AUSTRIA, BOH now CZECHOSLOVAKIA;
    # AZO/ICE/SMY are resource provinces in v2, no longer home centers).
    "BRITAIN": ["Edinburgh", "Liverpool", "London", "Clyde", "Wales", "Yorkshire"],
    "FRANCE": ["Brest", "Marseilles", "Paris", "Burgundy", "Gascony", "Picardy"],
    "GERMANY": ["Berlin", "Kiel", "Munich", "Silesia"],
    "ITALY": ["Naples", "Rome", "Venice", "Apulia", "Tuscany", "Piedmont"],
    "POLAND": ["Warsaw", "Galicia", "Prussia"],
    "SOVIET": ["Moscow", "Saint Petersburg", "Sevastopol", "Ukraine", "Armenia"],
    "SPAIN": ["Spain", "North Africa"],
    "USA": ["New York", "Boston", "Washington"],
    "PORTUGAL": ["Portugal"],
    "HOLLAND": ["Holland"],
    "BELGIUM": ["Belgium"],
    "NORWAY": ["Norway"],
    "DENMARK": ["Denmark"],
    "GREECE": ["Greece"],
    "ROMANIA": ["Romania"],
    "TURKEY": ["Constantinople", "Ankara"],
    "AUSTRIA": ["Vienna", "Tyrolia"],
    "CZECHOSLOVAKIA": ["Bohemia"],
}


def build_context_prompt(
    game: Any,  # diplomacy.Game object
    board_state: dict,
    power_name: str,
    possible_orders: Dict[str, List[str]],
    game_history: GameHistory,
    agent_goals: Optional[List[str]] = None,
    agent_relationships: Optional[Dict[str, str]] = None,
    agent_private_diary: Optional[str] = None,
    prompts_dir: Optional[str] = None,
    include_messages: Optional[bool] = True,
    display_phase: Optional[str] = None,
    include_order_history: Optional[str] = True,
    include_possible_moves_summary: Optional[str] = False,
) -> str:
    """Builds the detailed context part of the prompt.

    Args:
        game: The game object.
        board_state: Current state of the board.
        power_name: The name of the power for whom the context is being built.
        possible_orders: Dictionary of possible orders.
        game_history: History of the game (messages, etc.).
        agent_goals: Optional list of agent's goals.
        agent_relationships: Optional dictionary of agent's relationships with other powers.
        agent_private_diary: Optional string of agent's private diary.
        prompts_dir: Optional path to the prompts directory.

    Returns:
        A string containing the formatted context.
    """
    context_template = load_prompt("context_prompt.txt", prompts_dir=prompts_dir)

    # === Agent State Debug Logging ===
    if agent_goals:
        logger.debug(f"Using goals for {power_name}: {agent_goals}")
    if agent_relationships:
        logger.debug(f"Using relationships for {power_name}: {agent_relationships}")
    if agent_private_diary:
        logger.debug(f"Using private diary for {power_name}: {agent_private_diary[:200]}...")
    # ================================

    # Get our units and centers (not directly used in template, but good for context understanding)
    # units_info = board_state["units"].get(power_name, [])
    # centers_info = board_state["centers"].get(power_name, [])

    # Get the current phase
    year_phase = board_state["phase"]  # e.g. 'S1901M'

    # Decide which context builder to use.
    _use_simple = config.SIMPLE_PROMPTS
    if possible_orders is None:
        possible_orders_context_str = "(not relevant in this context)"
    else:
        if _use_simple:
            possible_orders_context_str = generate_rich_order_context(game, power_name, possible_orders, include_summary=include_possible_moves_summary)
        else:
            possible_orders_context_str = generate_rich_order_context_xml(game, power_name, possible_orders)

    if include_messages:
        messages_this_round_text = game_history.get_messages_this_round(power_name=power_name, current_phase_name=year_phase)
        if not messages_this_round_text.strip():
            messages_this_round_text = "\n(No messages this round)\n"
    else:
        messages_this_round_text = "\n"

    # Separate active and eliminated powers for clarity (exiles stay active)
    active_powers = [p for p in game.powers.keys() if is_active(game, p)]
    eliminated_powers = [p for p in game.powers.keys() if not is_active(game, p)]

    units_repr, centers_repr = get_board_state(board_state, game)

    # Build {home_centers}
    home_centers_str = ", ".join(HOME_CENTERS.get(power_name.upper(), []))

    order_history_str = game_history.get_order_history_for_prompt(
        game=game,  # Pass the game object for normalization
        power_name=power_name,
        current_phase_name=year_phase,
        num_movement_phases_to_show=1,
    )

    if not include_order_history:
        order_history_str = "" # !! setting to blank for ablation. REMEMBER TO REVERT!

    # Replace token only if it exists (template may not include it)
    if "{home_centers}" in context_template:
        context_template = context_template.replace("{home_centers}", home_centers_str)

    # Following the pattern for home_centers, use replace for safety
    if "{order_history}" in context_template:
        context_template = context_template.replace("{order_history}", order_history_str)

    if display_phase is None:
        display_phase = year_phase

    # Check if max_year is in the template and handle it
    if "{max_year}" in context_template:
        # For now, we'll use a default value or extract from game if available
        # This could be passed as a parameter or extracted from game settings
        max_year = getattr(game, 'max_year', 1935)  # Default to 1935 if not available
        context_template = context_template.replace("{max_year}", str(max_year))

    context = context_template.format(
        power_name=power_name,
        current_phase=display_phase,
        all_unit_locations=units_repr,
        all_supply_centers=centers_repr,
        messages_this_round=messages_this_round_text,
        possible_orders=possible_orders_context_str,
        agent_goals="\n".join(f"- {g}" for g in agent_goals) if agent_goals else "None specified",
        agent_relationships="\n".join(f"- {p}: {s}" for p, s in agent_relationships.items()) if agent_relationships else "None specified",
        agent_private_diary=agent_private_diary if agent_private_diary else "(No diary entries yet)",
    )

    prompt_root = Path(prompts_dir) if prompts_dir else Path(__file__).resolve().parent / "prompts"
    news_prefix = ""
    try:
        news = json.loads((prompt_root / "world_news.json").read_text(encoding="utf-8"))
        year_match = re.search(r"\d{4}", str(year_phase))
        news_text = str(news.get(year_match.group(0), "") or "").strip() if year_match else ""
        if news_text:
            news_prefix = f"# 世界新闻（{year_match.group(0)}）\n{news_text}\n\n"
    except (FileNotFoundError, OSError, json.JSONDecodeError, TypeError):
        pass
    if _canonical_power_name_for_prompt(power_name) == "USA" and us_isolation_active(game):
        until = int(os.environ.get("DIP_US_ISOLATION_UNTIL", "1941"))
        context = (news_prefix + f"# 美国孤立主义\n在 {until} 年之前，你的部队不能进攻欧洲国家的单位或补给中心，只能移动到空的海域、空地和中立补给中心（如 ICE、AZO），可以驻守、支援驻守，也可以自由谈判。可选指令列表已按此过滤。若有国家打到你的本土，限制立即解除。\n\n" + context)
    else:
        context = news_prefix + context

    # 1939 mechanics: event notice (visibility-scoped), Britain's brief,
    # exile status. Short blocks; never shown to powers that must not know.
    mechanics_text = mechanics_context_for_power(
        game, game_history, power_name, agent_relationships, year_phase
    )
    if mechanics_text:
        context = mechanics_text + "\n\n" + context

    return context


def _canonical_power_name_for_prompt(power_name: str) -> str:
    return {"GBR": "BRITAIN", "FRA": "FRANCE", "GER": "GERMANY", "ITA": "ITALY", "POL": "POLAND", "SOV": "SOVIET", "ESP": "SPAIN", "USA": "USA"}.get(str(power_name).upper(), str(power_name).upper())


def construct_order_generation_prompt(
    system_prompt: str,
    game: Any,  # diplomacy.Game object
    board_state: dict,
    power_name: str,
    possible_orders: Dict[str, List[str]],
    game_history: GameHistory,
    agent_goals: Optional[List[str]] = None,
    agent_relationships: Optional[Dict[str, str]] = None,
    agent_private_diary_str: Optional[str] = None,
    prompts_dir: Optional[str] = None,
) -> str:
    """Constructs the final prompt for order generation.

    Args:
        system_prompt: The base system prompt for the LLM.
        game: The game object.
        board_state: Current state of the board.
        power_name: The name of the power for whom the prompt is being built.
        possible_orders: Dictionary of possible orders.
        game_history: History of the game (messages, etc.).
        agent_goals: Optional list of agent's goals.
        agent_relationships: Optional dictionary of agent's relationships with other powers.
        agent_private_diary_str: Optional string of agent's private diary.
        prompts_dir: Optional path to the prompts directory.

    Returns:
        A string containing the complete prompt for the LLM.
    """
    # Load prompts
    _ = load_prompt("few_shot_example.txt", prompts_dir=prompts_dir)  # Loaded but not used, as per original logic
    # Pick the phase-specific instruction file (using unformatted versions)
    phase_code = board_state["phase"][-1]  # 'M' (movement), 'R', or 'A' / 'B'
    
    # Determine base instruction file name
    if phase_code == "M":
        base_instruction_file = "order_instructions_movement_phase"
    elif phase_code in ("A", "B"):  # builds / adjustments
        base_instruction_file = "order_instructions_adjustment_phase"
    elif phase_code == "R":  # retreats
        base_instruction_file = "order_instructions_retreat_phase"
    else:  # unexpected – default to movement rules
        base_instruction_file = "order_instructions_movement_phase"
    
    # Check if country-specific prompts are enabled
    if config.COUNTRY_SPECIFIC_PROMPTS:
        # Try to load country-specific version first
        country_specific_file = get_prompt_path(f"{base_instruction_file}_{power_name.lower()}.txt")
        instructions = load_prompt(country_specific_file, prompts_dir=prompts_dir)
        
        # Fall back to generic if country-specific not found
        if not instructions:
            instructions_file = get_prompt_path(f"{base_instruction_file}.txt")
            instructions = load_prompt(instructions_file, prompts_dir=prompts_dir)
    else:
        # Load generic instruction file
        instructions_file = get_prompt_path(f"{base_instruction_file}.txt")
        instructions = load_prompt(instructions_file, prompts_dir=prompts_dir)
    _use_simple = config.SIMPLE_PROMPTS

    include_order_history = False # defaulting to not include order history in order generation prompt for now
    #if power_name.lower() == 'france':
    #    include_order_history = True # REVERT THIS

    # Build the context prompt
    context = build_context_prompt(
        game,
        board_state,
        power_name,
        possible_orders,
        game_history,
        agent_goals=agent_goals,
        agent_relationships=agent_relationships,
        agent_private_diary=agent_private_diary_str,
        prompts_dir=prompts_dir,
        include_messages=not _use_simple,  # include only when *not* simple
        include_order_history=include_order_history,
        include_possible_moves_summary=True,
    )

    # delete unused section from context:
    context = context.replace('Messages This Round\n\n\nEnd Messages', '')

    final_prompt = system_prompt + "\n\n" + context + "\n\n" + instructions

    # Cards are only actionable in movement orders, but public declarations are
    # shown in every order prompt so all countries can plan around them.
    if phase_code == "M":
        final_prompt += "\n\n" + card_context_for_power(get_card_manager(game), power_name, board_state.get("phase"))
        final_prompt += (
            "\n可选出牌格式（可省略 play_card）：在同一个 JSON 中加入 "
            '`"play_card": {"card": "<card_id>", "reason": "<中文理由>", "target": "<目标>"}`。'
            "每张牌一局只能用一次；非法、重复或缺少理由的出牌会被忽略，但不会影响 orders。"
        )

    # Make the power names more LLM friendly
    final_prompt = (
        final_prompt.replace("BRITAIN", "Britain").replace("FRANCE", "France").replace("GERMANY", "Germany").replace("ITALY", "Italy").replace("POLAND", "Poland").replace("SOVIET", "Soviet Union").replace("SPAIN", "Spain").replace("USA", "United States")
    )
    logger.debug(f"Final order generation prompt preview for {power_name}: {final_prompt[:500]}...")

    return final_prompt
