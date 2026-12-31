"""Encounter records: per-encounter figures over the recorded battles (`battles`, `battle_heroes`). Read-only.

The player's side of a battle is the team in `battles.player_team` (team 1 on rows without one). Team damage sums
every hero on that side; a team's identity is only the heroes present from the start (joined_turn 0).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from trogly_clan import _region_names, _stage_index, load_knowledge
from trogly_journal import CHIMERA_DIFFICULTIES, HYDRA_DIFFICULTIES, battle_filters

DEFAULT_MIN_FIGHTS = 5  # Trogly heuristic: fewer decided (or, for bosses, finished) fights than this is too few
DEFAULT_LIMIT = 50  # encounters listed when the caller doesn't say
MAX_LIMIT = 200  # the most encounters one answer lists, as for find_battles
RATE_DIGITS = 3  # decimals kept on win_rate
SECONDS_DIGITS = 1  # decimals kept on average win times
CLEARING_BOSS_RESULTS = ("win", "finished")  # Hydra and Chimera results that count a difficulty as cleared
NO_DIFFICULTY = "None"  # the export's difficulty key for stages that have only one difficulty
# Knowledge-export areas whose wins aren't progress clears (classic, 3x3, and live arena): left out of highest_cleared.
NOT_CLEARABLE_AREAS = ("Arena", "Arena3X3", "LiveArena")
CLAN_BOSS_PREFIXES = ("general:clan_boss", "clan_boss:")  # journal fights, and ones recorded by hand


def encounter_records(connection: sqlite3.Connection, home: Path, encounter: str | None = None,
                      region: str | None = None, champion: str | None = None, since: str | None = None,
                      by_team: bool = False, min_fights: int | None = None,
                      limit: int | None = None) -> dict[str, Any]:
    min_fights = DEFAULT_MIN_FIGHTS if min_fights is None else int(min_fights)
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    knowledge = load_knowledge(home)
    stages, region_names = _stage_index(knowledge), _region_names(knowledge)

    clauses, args = battle_filters(encounter, champion, since)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    battles = [dict(row) for row in connection.execute(
        f"SELECT b.id, b.started_at, b.encounter, b.result, b.duration_seconds FROM battles b{where}", args)]
    heroes: dict[int, list[sqlite3.Row]] = {}
    for row in connection.execute(
        "SELECT h.battle_id, h.champion_id, h.type_id, h.name, h.joined_turn, h.damage_dealt FROM battle_heroes h"
        " JOIN battles b ON b.id = h.battle_id"
        f" WHERE {' AND '.join([*clauses, 'h.team = COALESCE(b.player_team, 1)'])}", args
    ):
        heroes.setdefault(row["battle_id"], []).append(row)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for battle in battles:
        side = heroes.get(battle["id"], [])
        damage = [h["damage_dealt"] for h in side if h["damage_dealt"] is not None]
        battle["team_damage"] = sum(damage) if damage else None
        battle["heroes"] = [h for h in side if h["joined_turn"] == 0]  # who the team is; joiners only add damage
        grouped.setdefault(battle["encounter"], []).append(battle)

    places = {key: _place(key, stages, region_names) for key in grouped}
    needle = str(region or "").strip().lower()
    if needle:
        grouped = {key: fights for key, fights in grouped.items()
                   if any(needle in str(value).lower()
                          for value in (places[key]["region"], region_names.get(places[key]["region"])) if value)}

    newest_first = sorted(sorted(grouped), key=lambda key: max(b["started_at"] for b in grouped[key]), reverse=True)
    encounters = []
    for key in newest_first[:limit]:
        entry = {"encounter": key, **places[key], **_figures(grouped[key], min_fights)}
        if by_team:
            entry["teams"] = _teams(grouped[key], min_fights)
        encounters.append(entry)

    return {
        "encounters": encounters,
        "highest_cleared": _highest_cleared(grouped, places),
        "notes": _notes(connection, knowledge is None),
    }


def _place(encounter: str, stages: dict[int, dict[str, Any]], region_names: dict[str, str]) -> dict[str, Any]:
    """The label and stage fields of an encounter; all None for non-stage encounters and unknown stages."""
    kind, _, detail = encounter.partition(":")
    stage = stages.get(int(detail)) if kind == "stage" and detail.isascii() and detail.isdigit() else None
    if stage is None:
        return dict.fromkeys(("label", "area", "region", "stage_difficulty", "stage_number"))
    name = region_names.get(stage["region"]) or stage["region"]
    difficulty, number = stage["stage_difficulty"], stage["number"]
    parts = (name, difficulty.lower() if difficulty and difficulty != NO_DIFFICULTY else None, number)
    return {"label": " ".join(str(part) for part in parts if part is not None) or None, "area": stage["area"],
            "region": stage["region"], "stage_difficulty": difficulty, "stage_number": number}


def _figures(battles: list[dict[str, Any]], min_fights: int) -> dict[str, Any]:
    by_result = {result: [b for b in battles if b["result"] == result]
                 for result in ("win", "loss", "abandoned", "finished")}
    wins, losses, finished = len(by_result["win"]), len(by_result["loss"]), len(by_result["finished"])
    seconds = [b["duration_seconds"] for b in by_result["win"] if b["duration_seconds"] is not None]
    damage = [b["team_damage"] for b in by_result["finished"] if b["team_damage"] is not None]
    figures = {
        "fights": len(battles),
        "wins": wins,
        "losses": losses,
        "abandoned": len(by_result["abandoned"]),
        "finished": finished,
        "win_rate": round(wins / (wins + losses), RATE_DIGITS) if wins + losses else None,
        "avg_win_seconds": round(sum(seconds) / len(seconds), SECONDS_DIGITS) if seconds else None,
        "fastest_win_seconds": min(seconds) if seconds else None,
        "best_team_damage": max(damage) if damage else None,
        "avg_team_damage": round(sum(damage) / len(damage)) if damage else None,
        "first_fought": min(b["started_at"] for b in battles),
        "last_fought": max(b["started_at"] for b in battles),
    }
    if max(wins + losses, finished) < min_fights:
        figures["too_few"] = True
    return figures


def _identity(hero: sqlite3.Row) -> tuple[str, str]:
    """Who a hero is for team grouping: the account champion, else the game type (else the name)."""
    if hero["champion_id"] is not None:
        return "champion", str(hero["champion_id"])
    if hero["type_id"] is not None:
        return "type", str(hero["type_id"])
    return "name", str(hero["name"])


def _hero_name(hero: sqlite3.Row) -> str:
    if hero["name"]:
        return hero["name"]
    return f"type {hero['type_id']}" if hero["type_id"] is not None else "unknown"


def _teams(battles: list[dict[str, Any]], min_fights: int) -> list[dict[str, Any]]:
    """One entry per distinct player-side team. Slot order is ignored; two copies of a champion stay two members.
    Battles with no recorded heroes belong to no team."""
    grouped: dict[tuple, list[dict[str, Any]]] = {}
    names: dict[tuple, list[str]] = {}
    for battle in sorted(battles, key=lambda b: (b["started_at"], b["id"])):
        if not battle["heroes"]:
            continue
        key = tuple(sorted(_identity(h) for h in battle["heroes"]))
        grouped.setdefault(key, []).append(battle)
        names[key] = sorted(_hero_name(h) for h in battle["heroes"])
    teams = [{"champions": names[key], **_figures(fights, min_fights)} for key, fights in grouped.items()]
    return sorted(teams, key=lambda team: (team["fights"], team["last_fought"]), reverse=True)


def _highest_cleared(grouped: dict[str, list[dict[str, Any]]], places: dict[str, dict[str, Any]]) -> dict[str, Any]:
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for key, fights in grouped.items():
        place = places[key]
        if place["region"] is None or place["stage_number"] is None or place["area"] in NOT_CLEARABLE_AREAS:
            continue
        if not any(b["result"] == "win" for b in fights):
            continue
        group = (str(place["region"]), str(place["stage_difficulty"]))
        if group not in best or place["stage_number"] > best[group]["stage_number"]:
            best[group] = {"region": place["region"], "stage_difficulty": place["stage_difficulty"],
                           "stage_number": place["stage_number"], "label": place["label"], "encounter": key}
    return {
        "stages": [best[group] for group in sorted(best)],
        "hydra": _highest_difficulty(grouped, "hydra", HYDRA_DIFFICULTIES),
        "chimera": _highest_difficulty(grouped, "chimera", CHIMERA_DIFFICULTIES),
        "clan_boss_fights": sum(len(fights) for key, fights in grouped.items() if key.startswith(CLAN_BOSS_PREFIXES)),
    }


def _highest_difficulty(grouped: dict[str, list[dict[str, Any]]], boss: str,
                        order: Iterable[str]) -> dict[str, str] | None:
    cleared = [difficulty for difficulty in order
               if any(b["result"] in CLEARING_BOSS_RESULTS for b in grouped.get(f"{boss}:{difficulty}", []))]
    return {"difficulty": cleared[-1], "encounter": f"{boss}:{cleared[-1]}"} if cleared else None


def _notes(connection: sqlite3.Connection, no_knowledge: bool) -> list[str]:
    earliest = connection.execute("SELECT MIN(started_at) FROM battles").fetchone()[0]
    notes = [
        "Records only cover fights the journal recorded; "
        + (f"the earliest one started {earliest}." if earliest else "it has none yet."),
        "Whether a fight was on auto is not recorded.",
    ]
    if no_knowledge:
        notes.append("knowledge.json is missing, so stage labels are ids only and the region filter matches nothing."
                     " Run refresh_knowledge (trogly-knowledge).")
    return notes
