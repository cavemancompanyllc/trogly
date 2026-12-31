#!/usr/bin/env python3
"""MCP server "trogly-knowledge": champion kits and stage details from RAID's own static data.

Read-only toward the game. Needs trogly-core for the saved Agent location. Editing this file requires restarting the
Claude Code session, because MCP servers don't hot-reload.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    sys.exit(
        "Trogly needs the 'mcp' Python package for the Python that Claude Code runs. Install it with:\n"
        f'  "{sys.executable}" -m pip install "mcp>=1.28,<2.0.0"'
    )

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doom_tower  # noqa: E402
import knowledge_db  # noqa: E402
import knowledge_tools  # noqa: E402
from knowledge_tools import Knowledge, TroglyError  # noqa: E402

mcp = FastMCP("trogly-knowledge")


def _answer(action) -> dict[str, Any]:
    try:
        return action()
    except TroglyError as error:
        return {"error": str(error)}


@mcp.tool()
def champion_kit(champion: str) -> dict[str, Any]:
    """A champion's skills from the game's own data: name, cooldown, the in-game description, damage formulas, and
    every buff or debuff with its chance and turns. Works for any champion, owned or not, and for bosses."""
    return _answer(lambda: Knowledge.load().champion_kit(champion))


@mcp.tool()
def search_kits(effect: str, owned_only: bool = True, limit: int = 25) -> dict[str, Any]:
    """Find champions whose skills do something, e.g. "Decrease DEF", "Increase SPD", "Revive", "Enfeeble",
    "Block Buffs", "Heal". By default only the player's own champions, with their stars and levels, best first."""
    return _answer(lambda: Knowledge.load().search_kits(effect, owned_only, limit))


@mcp.tool()
def find_stage(location: str, stage: int | None = None, difficulty: str = "", enemies: list[str] | None = None) -> dict[str, Any]:
    """A dungeon or other stage from the game's own data: enemies by wave, the boss's full kit, stage modifiers
    (the boss's extra stats), and how many champions the player brings. location: dungeon, region, or boss name
    (e.g. "Phantom Shogun", "Dragon", "Ice Golem", "Doom Tower"). stage: the stage number. difficulty: Normal, Hard,
    Brutal, or Nightmare where the place has them (most dungeons have one track). With a stage, `encounter` is the
    key to save builds under (trogly-core `loadouts`). enemies: a few enemy names the player sees, to pick between
    places that share a name, such as Doom Tower's rotations; when several still match, the answer lists each one's
    lineup for that stage. With a stage, `enemy_stats` gives per wave each enemy's HP, ATK, DEF, SPD, RES and ACC at
    the stage's level with its modifiers, plus the wave's max_RES, min_RES and max_SPD (null when any enemy in the
    wave has that stat unknown; known_max_RES, known_min_RES, known_max_SPD cover the known ones); `boss_stats` the
    boss's, with RES_at_least when a flat boss-only RES boost was left out of its stats. A null stat is unknown
    (never zero), with the reason in `unknown` or `stats_unknown`; read `enemy_stats_note`."""
    return _answer(lambda: Knowledge.load().find_stage(location, stage, difficulty, enemies))


@mcp.tool()
def team_candidates(location: str, stage: int, difficulty: str = "", min_stars: int = 6, limit: int = 40,
                    enemies: list[str] | None = None) -> dict[str, Any]:
    """Everything needed to pick a team for one stage: team size, waves, the boss's full kit and affinity matchup,
    stage modifiers, enemy affinities per wave, and the player's owned champions (best copy of each, min_stars and up)
    ranked by how they hit the boss (strong, normal, weak), or on a stage without a boss by how many of the wave
    enemies they hit strong or weak (hits_on_enemies), then awakening and stars. Each candidate has calculated stats,
    masteries by name (capstone = tier 6), blessing (in-game name and skill text when known, else the game code),
    leader skill with works_here for this stage's area,
    and a kit summary: skills with cooldowns, buffs it places on allies, debuffs on enemies, other abilities (heal,
    revive, cleanse, turn meter, ...), and what its damage scales with. Also the enemy stats of find_stage
    (enemy_stats, boss_stats), the stage's highest enemy RES and SPD (enemy_max_RES, enemy_max_SPD and which enemies
    have them; null with enemy_max_RES_note / enemy_max_SPD_note when any enemy's value is unknown, and then
    enemy_max_RES_known / enemy_max_SPD_known for the other enemies only), and per candidate ACC_minus_enemy_max_RES
    and resist_chance_vs_enemy_max_RES (the game's resist rule; not a land chance: the skill's own chance and in-fight
    ACC/RES changes are left out), or, when the stage's highest RES is unknown, the same against the known enemies in
    fields ending _excluding_unknown_enemies. Candidate stats leave out the account's area bonuses and the leader's
    aura. enemies: as for find_stage, to pick Doom Tower's rotation."""
    return _answer(lambda: Knowledge.load().team_candidates(location, stage, difficulty, min_stars, limit,
                                                            enemies=enemies))


@mcp.tool()
def arena_candidates(mode: str = "classic", min_stars: int = 5, limit: int = 60) -> dict[str, Any]:
    """The player's champions for arena teams, fastest first. mode: classic (one team of 4) or tag (three teams of
    3, no champion twice). Each candidate has calculated stats, its aura and whether it works in arena, its turn meter
    and SPD skills with booked cooldowns, and a kit summary. Comes with the mode's team rules."""
    return _answer(lambda: Knowledge.load().arena_candidates(mode, min_stars, limit))


@mcp.tool()
def speed_tune(
    team: list[dict[str, Any]],
    area: str = "Arena",
    enemies: list[dict[str, Any]] | None = None,
    turns: int = 12,
) -> dict[str, Any]:
    """Turn order for one of the player's teams, played out tick by tick the way the game does it: SPD with the
    leader's aura, turn meter fills and reductions, Increase/Decrease SPD, extra turns, and booked cooldowns.

    team: the champions in slot order, leader first, each {"champion": name or id} plus optional "priority" (skills
    in the order the champion should use them, e.g. ["A3", "A1"]), "target" (ally for ally-target skills), and
    "speed" (try a different SPD, e.g. after a gear change). area: where the fight is, for the aura: Arena (Classic),
    Arena3X3 (Tag), LiveArena, Dungeon, or "" for none. enemies: optional [{"name", "speed"}] to see who moves first;
    they only use basic attacks. turns: how many turns to play out (all sides together).
    """
    return _answer(lambda: Knowledge.load().speed_tune(team, area, enemies, turns))


@mcp.tool()
def clan_boss_teams(
    teams: list[Any] | None = None,
    count: int = 5,
    runs: int = 10,
    difficulty: str = "Nightmare",
    affinity: str = "Void",
    analysis: str = "claude",
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Simulates Clan Boss battles in code (no AI per turn) from the game's own rules and data, and writes an HTML
    report to publish as an Artifact.

    teams: optional list of teams to compare; each is a list of champion names (leader first) or
    {"label", "champions": [...]}, and a champion can be {"champion", "priority": ["A3", "A1"], "never": ["A2"],
    "delay": {"A3": 2}} to set its skill order. Without teams, Trogly suggests `count` teams from the roster: it plays
    every five-champion team from the best boss champions a few times and keeps the strongest distinct ones (include /
    exclude force or forbid champions). runs: battles per team (seeded, so teams face the same dice). difficulty: Easy,
    Normal, Hard, Brutal, Nightmare, UltraNightmare. affinity: Void, Magic, Force, Spirit. analysis: "claude" (you
    explain the returned digest), "ollama" (the local model writes the analysis; relay it), or "opus" (give the digest
    to the battle-analyst agent). Publish report_file with the Artifact tool as is.
    """
    return _answer(lambda: Knowledge.load().clan_boss_teams(teams, count, runs, difficulty, affinity, analysis, include,
                                                            exclude, title))


@mcp.tool()
def hydra_teams(
    teams: list[Any],
    difficulty: str = "Normal",
    season: int | None = None,
    focus: list[str] | None = None,
    runs: int = 10,
) -> dict[str, Any]:
    """Simulates alliance Hydra battles in code from the game's own rules and head kits, and ranks the teams by damage.

    teams: list of teams; each is a list of up to 6 champion names (leader first) or {"label", "champions": [...]}, and a
    champion can be {"champion", "priority", "never", "delay"} as in clan_boss_teams. difficulty: Normal, Hard, Brutal,
    Nightmare. season: the Hydra rotation 1-6 (its four heads differ); omitted, the last one. focus: head names in the
    order the team should attack them (e.g. ["Head of Decay", "Head of Wrath"]). runs: battles per team. Regrowth,
    Devour and Digestion follow the game's code when the knowledge file has the head kits (refresh_knowledge). Read
    `not_simulated` and `assumed` before trusting absolute numbers; comparisons between teams are the reliable part.
    """
    return _answer(lambda: Knowledge.load().hydra_teams(teams, difficulty, season, focus, runs))


@mcp.tool()
def chimera_teams(
    teams: list[Any],
    difficulty: str = "Normal",
    rotation: int | None = None,
    runs: int = 10,
) -> dict[str, Any]:
    """Simulates alliance Chimera battles in code from the game's own rules and the Chimera's kit, and ranks the teams
    by damage.

    teams: list of teams; each is a list of up to 5 champion names (leader first) or {"label", "champions": [...]}, and
    a champion can be {"champion", "priority", "never", "delay"} as in clan_boss_teams. difficulty: Easy, Normal, Hard,
    Brutal, Nightmare, UltraNightmare. rotation: the Chimera rotation 1-4; omitted, the last one. runs: battles per
    team. Form changes and Trials need a knowledge file with the Chimera's forms (refresh_knowledge). Read
    `not_simulated` and `assumed` before trusting absolute numbers.
    """
    return _answer(lambda: Knowledge.load().chimera_teams(teams, difficulty, rotation, runs))


@mcp.tool()
def hydra_rewards(
    teams: list[Any],
    difficulties: list[str] | None = None,
    season: int | None = None,
    focus: list[str] | None = None,
    runs: int = 10,
    keys: int = 1,
    title: str | None = None,
) -> dict[str, Any]:
    """Which Hydra difficulty gives each team the best chest: plays the teams at every difficulty (or the given ones)
    and turns the damage into the chest the game's code awards, with the chance of each chest and what it holds.

    teams, season, focus, runs: as in hydra_teams. keys: keys spent at one difficulty in the reward period (default 1,
    the chest per key). `best_difficulty` ranks chests by the game's chest id order; `chests` lists their contents
    and `chest_needs` the damage each chest needs. Needs a knowledge file with the chest tables (refresh_knowledge).
    Writes an HTML chest report: publish report_file with the Artifact tool as is.
    """
    return _answer(lambda: Knowledge.load().hydra_rewards(teams, difficulties, season, focus, runs, keys, title=title))


@mcp.tool()
def chimera_rewards(
    teams: list[Any],
    difficulties: list[str] | None = None,
    rotation: int | None = None,
    runs: int = 10,
    keys: int = 1,
    title: str | None = None,
) -> dict[str, Any]:
    """Which Chimera difficulty gives each team the best chest: plays the teams at every difficulty (or the given
    ones) and turns the damage into the chest the game's code awards, with the chance of each chest and what it holds.

    teams, rotation, runs: as in chimera_teams. keys: keys spent at one difficulty in the reward period (default 1,
    the chest per key). `best_difficulty` ranks chests by the game's chest id order; `chests` lists their contents
    and `chest_needs` the damage each chest needs. Needs a knowledge file with the chest tables (refresh_knowledge).
    Writes an HTML chest report: publish report_file with the Artifact tool as is.
    """
    return _answer(lambda: Knowledge.load().chimera_rewards(teams, difficulties, rotation, runs, keys, title=title))


@mcp.tool()
def doom_tower_status(refresh: bool = True, stuck: bool | None = None, reset_warning_hours: float = 72.0) -> dict[str, Any]:
    """The player's Doom Tower, read live from the game and joined with the game's stage data: the open rotation (when
    it started and, derived, when it ends and how long is left), per difficulty the highest floor cleared, the next
    floor with its waves and boss, the highest boss floor already cleared (the best one to farm), the open secret
    rooms not yet passed, and the keys held. `secret_room_advice` applies the player's strategy: don't do secret rooms
    while still progressing; when stuck, farm the open ones (they give silver keys), then spend silver keys on the
    highest farmable boss floor; clear open secret rooms before the rotation resets.

    refresh: read the game now (needs RAID open); off, the last saved read is used. If the read fails and a saved
    read exists, that saved read is returned with a note in `warnings`; when it describes an ended or earlier
    rotation the recommendation is "refresh_needed" (read again with RAID open before acting). stuck: whether the
    player is stuck on a floor; memory can't tell, so ask the player. Left empty, a tower with every difficulty
    complete counts as stuck (`stuck_source` "tower_complete"); otherwise the advice stays "progress" unless the
    reset warning fires. Pass false to override the complete-tower rule. reset_warning_hours: warn when the rotation
    ends within this many hours and open rooms remain (0 or more).

    Each next floor, boss floor and open secret room carries `stage_id` and `stage_number`. For its waves, kits and
    modifiers call find_stage with location = `rotation.code` (e.g. "DoomTower2"), stage = `stage_number` and the
    difficulty; `stage_number` is the game's stage number, not the floor or room number. A null `stage_number`
    means the stage data has none (see `missing`). `secret_room_advice.farmable_boss_floors` maps each difficulty to
    the highest cleared boss floor (with `floor`, `stage_id`, `stage_number`, `boss`), to null when no boss floor
    has been cleared yet, or to {"unknown": true, "reason": ...} when the floors could not be matched to the stage
    data. Read `missing` for anything the game or the stage data could not give: unknown is never reported as
    none."""
    return _answer(lambda: doom_tower.doom_tower_status(refresh=refresh, stuck=stuck, reset_warning_hours=reset_warning_hours))


@mcp.tool()
def query_knowledge(sql: str, limit: int = 200) -> dict[str, Any]:
    """One read-only SQL query (SQLite) over a local copy of the game's data: champions, skills and their effects,
    buffs and debuffs, auras, regions, stages, stage enemies with stats, stage modifiers, artifact sets. For questions
    the other tools don't answer, such as lists across many champions or stages. Call knowledge_schema first for the
    tables, columns and example queries. Exactly one SELECT (or WITH ... SELECT); nothing can be changed. limit: rows
    to return, 1-1000; `truncated` says when more rows matched. Stops after about 5 seconds."""
    return _answer(lambda: knowledge_db.query_knowledge(knowledge_tools.instance_home(), sql, limit))


@mcp.tool()
def knowledge_schema() -> dict[str, Any]:
    """The tables and columns query_knowledge can read, each with a one-line description, and example queries that
    work. stage_enemies.is_boss is the stage's boss as Trogly infers it (one per boss stage); game_boss_flag is the
    game's raw flag, set on only some boss stages."""
    return _answer(knowledge_db.schema)


@mcp.tool()
def refresh_knowledge() -> dict[str, Any]:
    """Re-read champion kits and stages from the game. Needed only after a game update or when new champions are
    pulled (kits for newly owned champions); takes a few seconds with RAID open."""
    return _answer(lambda: refresh_with_database(knowledge_tools.instance_home()))


def refresh_with_database(home: Path) -> dict[str, Any]:
    """Export, then rebuild the query database. A failed rebuild never fails the export: it is reported under
    `query_database`, and query_knowledge keeps answering from the previous database."""
    result = knowledge_tools.export_knowledge(home)
    try:
        built = knowledge_db.rebuild(home / knowledge_tools.KNOWLEDGE_RELATIVE_PATH)
        result["query_database"] = {"rebuilt": True, "seconds": built["seconds"]}
    except Exception as error:  # noqa: BLE001 - the export succeeded; report the database problem beside it
        result["query_database"] = {"rebuilt": False, "error": str(error)}
    return result


if __name__ == "__main__":
    mcp.run()
