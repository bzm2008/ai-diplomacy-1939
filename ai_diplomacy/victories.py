"""Multi-victory scoring for the next game (v1) -- pure functions only.

Spec: NEXT_RUN_PROPOSAL.md §8.1 and §7 item 9 (2026-11-20, user-approved
starting values, to be tuned after trial runs).

Three lines, plus a final score used when nobody has won by 1945:

* Conquest: first power whose supply-centre count reaches ``win_line``.
  The line is read from the map (``game.win``), never hard-coded here:
  every function that needs it takes ``win_line`` as a parameter.
* Economic: first power whose stock reaches ``threshold`` (default 20).
  Stock = production + gold combined. If nobody reaches the threshold,
  the 1945 final compares stocks instead (via :func:`final_scores`).
* Diplomatic: only judged at the 1945 final. Diplomatic score per power =
  treaties x 10 + guarantees x 5 + satisfaction / 10. The score is computed
  by code from save data, never by a judge's subjective rating.
* Final score (1945 only): centres x 10 + stock x 2 + diplomatic score.

This module deliberately does NOT touch the engine or the main loop: no
imports from ``ai_diplomacy`` or ``diplomacy``, no I/O, no LLM calls. The
third-wave wiring (``lm_game.py`` / ``tools/check_run.py``) will feed it
snapshots and act on the results.

Input shapes (all power keys are the uppercase codes, e.g. ``"GERMANY"``):

* ``centers``: ``{power: centre_count}`` (``power.centers`` length).
* ``stocks``: ``{power: {"production": n, "gold": n}}`` -- the
  ``resources_state["stock"]`` shape. A bare int per power (already-summed
  stock) is also accepted. Missing keys count as 0; negative components
  are clamped to 0 (a stock cannot be negative).
* ``treaties`` (for :func:`diplomatic_scores` / :func:`summarize_victories`):
  ``{power: count}`` or ``{power: [treaty, ...]}`` -- the per-power count
  of *active* treaties, as counted from ``mechanics_state.peace.treaties``
  (``TreatyRegistry.count_active``). A raw registry dict
  ``{"treaties": [{"a": ..., "b": ..., "active": ...}, ...]}`` is also
  accepted and counted the same way. Counts are capped at
  ``MAX_TREATIES_PER_POWER`` (2, same rule as
  ``peace_systems.MAX_TREATIES_PER_POWER``) -- a power cannot hold more
  than 2 effective treaties, so a larger input is a data error, not
  extra points.
* ``guarantees``: ``[{"guarantor": "BRITAIN", "target": "AUSTRIA",
  "phase": "S1938M"}, ...]`` -- produced by the policy-tree events
  (Anschluss / Sudetenland). Credit goes to the *guarantor* only; the
  target gets no diplomatic points for being guaranteed. Entries without
  a ``"guarantor"`` string are skipped.
* ``satisfaction``: ``{power: 0-100}`` from ``satisfaction.scores``.
  Values outside 0-100 are clamped. A power missing from the dict
  scores 0 on this component (no invented default).

Tie rule (applies everywhere): equal top scores are NOT silently
resolved. The winner returned is the lexicographically first power
among the tied leaders, and the result always carries ``tied=True``
plus ``tied_with`` listing every tied leader. The single-value helpers
(:func:`check_conquest_winner`, :func:`check_economic_winner`) return
only the power name, so their ties are documented here and surfaced
in full by :func:`summarize_victories`.
"""

from __future__ import annotations

from typing import Any

# 1945 is the final year: diplomatic victory and final scores are only
# judged then. Before that, summarize_victories returns None for both.
FINAL_YEAR = 1945

# Starting values approved by the user (NEXT_RUN_PROPOSAL.md §7 item 9).
ECONOMIC_THRESHOLD = 20
TREATY_POINTS = 10
GUARANTEE_POINTS = 5
MAX_TREATIES_PER_POWER = 2

# Final-score weights: centres x 10 + stock x 2 + diplomatic score.
CENTER_WEIGHT = 10
STOCK_WEIGHT = 2


def _stock_total(stock: Any) -> int:
    """Sum one power's stock: ``{"production": n, "gold": n}`` or bare int."""
    if isinstance(stock, dict):
        total = 0
        for key in ("production", "gold"):
            value = stock.get(key, 0)
            if value is None:
                continue
            total += int(value)
        return max(0, total)
    if stock is None:
        return 0
    return max(0, int(stock))


def _clamp_satisfaction(value: Any) -> float:
    """Satisfaction is defined on 0-100; clamp anything outside that range."""
    if value is None:
        return 0.0
    return min(100.0, max(0.0, float(value)))


def _treaty_counts(treaties: dict) -> dict[str, int]:
    """Normalise ``treaties`` to ``{power: active_treaty_count}``.

    Accepts per-power counts, per-power treaty lists, or the raw
    ``{"treaties": [...]}`` registry shape (counting only ``active``
    records, one credit per side ``a`` / ``b``).
    """
    if not isinstance(treaties, dict):
        raise TypeError("treaties must be a dict")
    records = treaties.get("treaties")
    if isinstance(records, list):
        counts: dict[str, int] = {}
        for record in records:
            if not isinstance(record, dict) or not record.get("active", True):
                continue
            for side in (record.get("a"), record.get("b")):
                if isinstance(side, str) and side:
                    counts[side] = counts.get(side, 0) + 1
        return counts
    counts = {}
    for power, value in treaties.items():
        if isinstance(value, list):
            counts[power] = len(value)
        elif value is None:
            counts[power] = 0
        else:
            counts[power] = int(value)
    return counts


def _pick_leader(scores: dict[str, Any]) -> tuple[str | None, bool, list[str]]:
    """Pick the leader of a ``{power: score}`` map.

    Returns ``(winner, tied, tied_with)``: ``winner`` is the
    lexicographically first power among those sharing the top score
    (``None`` when ``scores`` is empty), ``tied`` is True when more than
    one power shares the top score, and ``tied_with`` lists all of them
    in lexicographic order.
    """
    if not scores:
        return None, False, []
    top = max(scores.values())
    leaders = sorted(p for p, s in scores.items() if s == top)
    return leaders[0], len(leaders) > 1, leaders


def rank_winners(scores: dict[str, Any]) -> list[tuple[str, Any]]:
    """Rank powers by score, highest first; ties broken lexicographically.

    Returns ``[(power, score), ...]`` sorted by score descending, then
    power name ascending, so the order is fully deterministic.
    """
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def check_conquest_winner(centers: dict, win_line: int) -> str | None:
    """Conquest winner: highest centre count, if it reaches ``win_line``.

    Returns the power name, or ``None`` when nobody has reached the line.
    Ties on the top count resolve to the lexicographically first power
    (see :func:`summarize_victories` for the explicit ``tied`` flag --
    this helper's ``str | None`` return cannot carry it).
    """
    if win_line is None:
        raise ValueError("win_line is required (read from the map, game.win)")
    qualified = {p: c for p, c in centers.items() if c >= win_line}
    winner, _tied, _leaders = _pick_leader(qualified)
    return winner


def check_economic_winner(stocks: dict, threshold: int = ECONOMIC_THRESHOLD) -> str | None:
    """Economic winner: highest stock (production + gold), if >= ``threshold``.

    Returns the power name, or ``None`` when nobody has reached the
    threshold. Ties on the top stock resolve to the lexicographically
    first power (see :func:`summarize_victories` for the explicit
    ``tied`` flag).
    """
    totals = {p: _stock_total(s) for p, s in stocks.items()}
    qualified = {p: t for p, t in totals.items() if t >= threshold}
    winner, _tied, _leaders = _pick_leader(qualified)
    return winner


def diplomatic_scores(
    treaties: dict, guarantees: list, satisfaction: dict
) -> dict[str, float]:
    """Diplomatic score per power: treaties x 10 + guarantees x 5 + sat/10.

    Every power appearing in any input gets a score (a power with no
    treaties/guarantees still scores satisfaction / 10; a power missing
    from ``satisfaction`` scores 0 on that component). Scores are
    rounded to 2 decimals to keep e.g. ``20 + 5 + 7.6`` exactly ``32.6``.
    """
    treaty_counts = _treaty_counts(treaties)
    guarantee_counts: dict[str, int] = {}
    for record in guarantees or []:
        if not isinstance(record, dict):
            continue
        guarantor = record.get("guarantor")
        if isinstance(guarantor, str) and guarantor:
            guarantee_counts[guarantor] = guarantee_counts.get(guarantor, 0) + 1

    powers = set(treaty_counts) | set(guarantee_counts) | set(satisfaction or {})
    scores: dict[str, float] = {}
    for power in powers:
        n_treaties = min(treaty_counts.get(power, 0), MAX_TREATIES_PER_POWER)
        score = (
            n_treaties * TREATY_POINTS
            + guarantee_counts.get(power, 0) * GUARANTEE_POINTS
            + _clamp_satisfaction((satisfaction or {}).get(power, 0)) / 10
        )
        scores[power] = round(float(score), 2)
    return scores


def final_scores(
    centers: dict, stocks: dict, dip_scores: dict
) -> dict[str, float]:
    """Final score per power: centres x 10 + stock x 2 + diplomatic score.

    Powers appearing in any input are scored; missing components count
    as 0. Scores are rounded to 2 decimals.
    """
    powers = set(centers or {}) | set(stocks or {}) | set(dip_scores or {})
    scores: dict[str, float] = {}
    for power in powers:
        stock_total = _stock_total((stocks or {}).get(power, 0))
        score = (
            int((centers or {}).get(power, 0)) * CENTER_WEIGHT
            + stock_total * STOCK_WEIGHT
            + float((dip_scores or {}).get(power, 0))
        )
        scores[power] = round(float(score), 2)
    return scores


def summarize_victories(game_state: dict) -> dict:
    """Summarise all victory lines from one game snapshot.

    ``game_state`` keys (all optional except as noted)::

        centers:    {power: centre_count}
        stocks:     {power: {"production": n, "gold": n}}
        treaties:   per-power treaty counts (see diplomatic_scores)
        guarantees: [{"guarantor": ..., "target": ..., "phase": ...}, ...]
        satisfaction: {power: 0-100}
        year:       int, e.g. 1945. Diplomatic victory and final scores
                    are only judged when ``year >= 1945``.
        win_line:   int, read from the map (game.win). Required for a
                    conquest verdict; when absent, conquest reports
                    ``winner: None`` with a note instead of guessing 25.
        economic_threshold: int, default 20.

    Returns::

        {
            "year": year, "is_final": bool,
            "conquest": {"winner": str|None, "tied": bool,
                         "tied_with": [...], "threshold": win_line|None,
                         "centers": {...}, "note": str|None},
            "economic": {"winner": str|None, "tied": bool,
                         "tied_with": [...], "threshold": int,
                         "totals": {power: stock_total}},
            "diplomatic": None | {"winner": ..., "tied": bool,
                                  "tied_with": [...], "scores": {...}},
            "final": None | {"winner": ..., "tied": bool,
                             "tied_with": [...], "scores": {...}},
            "note": str|None,  # "未终局 ..." while year < 1945
        }

    Conquest and economic lines are judged in every year (a power can
    win mid-game by reaching its line); diplomatic and final are
    1945-only, and return ``None`` before then with ``note`` saying so.
    """
    state = game_state or {}
    centers = dict(state.get("centers") or {})
    stocks = dict(state.get("stocks") or {})
    treaties = state.get("treaties") or {}
    guarantees = state.get("guarantees") or []
    satisfaction = state.get("satisfaction") or {}
    year = state.get("year")
    win_line = state.get("win_line")
    threshold = state.get("economic_threshold", ECONOMIC_THRESHOLD)

    is_final = isinstance(year, int) and year >= FINAL_YEAR

    totals = {p: _stock_total(s) for p, s in stocks.items()}

    if win_line is None:
        conquest: dict[str, Any] = {
            "winner": None,
            "tied": False,
            "tied_with": [],
            "threshold": None,
            "centers": centers,
            "note": "未提供 win_line（应从地图 game.win 读），无法判定征服胜利",
        }
    else:
        qualified = {p: c for p, c in centers.items() if c >= win_line}
        winner, tied, leaders = _pick_leader(qualified)
        conquest = {
            "winner": winner,
            "tied": tied,
            "tied_with": leaders,
            "threshold": win_line,
            "centers": centers,
            "note": None,
        }

    qualified_eco = {p: t for p, t in totals.items() if t >= threshold}
    eco_winner, eco_tied, eco_leaders = _pick_leader(qualified_eco)
    economic: dict[str, Any] = {
        "winner": eco_winner,
        "tied": eco_tied,
        "tied_with": eco_leaders,
        "threshold": threshold,
        "totals": totals,
    }

    if not is_final:
        if year is None:
            note = "未终局：未提供 year，外交胜利与终局分数仅在 1945 年判定"
        else:
            note = f"未终局：当前 {year} 年，外交胜利与终局分数仅在 1945 年判定"
        return {
            "year": year,
            "is_final": False,
            "conquest": conquest,
            "economic": economic,
            "diplomatic": None,
            "final": None,
            "note": note,
        }

    dip = diplomatic_scores(treaties, guarantees, satisfaction)
    dip_winner, dip_tied, dip_leaders = _pick_leader(dip)
    final = final_scores(centers, stocks, dip)
    fin_winner, fin_tied, fin_leaders = _pick_leader(final)
    return {
        "year": year,
        "is_final": True,
        "conquest": conquest,
        "economic": economic,
        "diplomatic": {
            "winner": dip_winner,
            "tied": dip_tied,
            "tied_with": dip_leaders,
            "scores": dip,
        },
        "final": {
            "winner": fin_winner,
            "tied": fin_tied,
            "tied_with": fin_leaders,
            "scores": final,
        },
        "note": None,
    }
