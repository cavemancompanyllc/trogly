#!/usr/bin/env python3
"""MCP server "trogly": lets Claude Code read the player's RAID account through the Trogly Agent.

Read-only toward the game. The Agent reads RAID's memory into `data/state/trogly-state.json` under the instance
(`TROGLY_HOME`); these tools answer questions from that file. Editing this file requires restarting the Claude Code
session, because MCP servers don't hot-reload.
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
import trogly_books  # noqa: E402
import trogly_clan  # noqa: E402
import trogly_journal  # noqa: E402
import trogly_records  # noqa: E402
import trogly_state  # noqa: E402
from trogly_db import Ledger, with_ledger  # noqa: E402
from trogly_state import AccountState, TroglyError  # noqa: E402

mcp = FastMCP("trogly")


def _answer(action) -> dict[str, Any]:
    try:
        return action()
    except TroglyError as error:
        return {"error": str(error)}


@mcp.tool()
def refresh_account() -> dict[str, Any]:
    """Read the player's RAID account from the running game into Trogly (takes up to a minute).

    Use when there is no account data yet, when data is older than about 30 minutes, or when the player says they
    changed something in game. RAID must be open and logged in on this PC. Each refresh is also recorded in the
    account history used by account_diff. It also loads any battles recorded since the last import into the battle
    journal (the "battles" key; same result as import_battles).
    """

    def refresh() -> dict[str, Any]:
        result = trogly_state.refresh_account(trogly_state.configured_agent_path())
        result["history"] = with_ledger(lambda ledger: ledger.import_snapshot(AccountState.load()))
        try:
            result["battles"] = with_ledger(lambda ledger: ledger.import_journal())
        except Exception as error:  # a journal problem must not fail the account refresh
            result["battles"] = {"error": str(error)}
        return result

    return _answer(refresh)


@mcp.tool()
def set_agent_path(path: str) -> dict[str, Any]:
    """Save where the player installed the Trogly Agent (Trogly.Agent.exe or the folder holding it).

    Use when refresh_account says the Agent location is unknown or wrong: ask the player for the path, then call this.
    """
    return _answer(lambda: trogly_state.set_agent_path(path))


@mcp.tool()
def account_summary() -> dict[str, Any]:
    """Account overview: level, power, champion and artifact counts, key resources, shards, and Great Hall levels."""
    return _answer(lambda: AccountState.load().account_summary())


@mcp.tool()
def find_champions(
    query: str = "", rarity: str = "", min_stars: int = 0, sort_by: str = "speed", limit: int = 25
) -> dict[str, Any]:
    """Search the player's champions.

    query: part of a champion name ("" for all). rarity: Common, Uncommon, Rare, Epic, Legendary, or Mythical.
    min_stars: 1-6. sort_by: speed, health, attack, defence, accuracy, resistance, critical_chance,
    critical_damage, level, or name. Returns compact rows with calculated total stats.
    """
    return _answer(lambda: AccountState.load().find_champions(query, rarity, min_stars, sort_by, limit))


@mcp.tool()
def get_champion(name_or_id: str) -> dict[str, Any]:
    """One champion in full: calculated base and total stats, every equipped artifact with substats, set pieces,
    awakening, blessing, and mastery count. Pass a name or an id from find_champions. If several copies match,
    the result lists them so you can ask which one."""
    return _answer(lambda: AccountState.load().get_champion(name_or_id))


@mcp.tool()
def find_artifacts(
    set_name: str = "",
    slot: str = "",
    main_stat: str = "",
    min_rank: int = 0,
    min_level: int = 0,
    equipped: str = "any",
    limit: int = 25,
) -> dict[str, Any]:
    """Search the player's artifacts and accessories.

    set_name: in-game name or code (Speed, Perception, Savage...). slot: Weapon, Helmet, Shield, Gloves, Chest,
    Boots, Ring, Amulet, Banner. main_stat: e.g. SPD, ATK%, C.RATE (a trailing % means the percent version).
    min_rank: stars 1-6. min_level: 0-16. equipped: any, yes, or no. Best pieces first, with who wears each.
    """
    return _answer(
        lambda: AccountState.load().find_artifacts(set_name, slot, main_stat, min_rank, min_level, equipped, limit)
    )


@mcp.tool()
def calc_stats(
    champion: str, equip: list[str] | None = None, remove_slots: list[str] | None = None, only_these: bool = False
) -> dict[str, Any]:
    """What a champion's stats would be with different gear, from the game's live data (takes a few seconds).

    champion: name or id. equip: artifact ids to put on (from find_artifacts or get_champion); each replaces what the
    champion wears in that slot, and pieces worn by someone else are shown as taken from them. remove_slots: slots to
    leave empty (Weapon, Helmet, Shield, Gloves, Chest, Boots, Ring, Amulet, Banner). only_these: wear only the
    equip list. Returns stats before and after, the change, and set bonuses after. Use this instead of adding up
    stats yourself; nothing changes in the game.
    """
    return _answer(lambda: trogly_state.calc_stats(
        trogly_state.configured_agent_path(), champion, equip, remove_slots, only_these))


def _with_state(action) -> dict[str, Any]:
    """Runs a ledger action with the current account loaded, recording that account read in history first."""

    def run(ledger: Ledger) -> dict[str, Any]:
        state = AccountState.load()
        ledger.import_snapshot(state)
        return action(ledger, state)

    return _answer(lambda: with_ledger(run))


@mcp.tool()
def account_diff(since: str = "previous") -> dict[str, Any]:
    """What changed on the account: level, power, resources, shards, new and removed champions, and per-champion
    changes (stars, level, awakening, masteries, gear swaps, calculated stats).

    since: "previous" (the refresh before the latest), a date YYYY-MM-DD (the last refresh on or before it), or a
    snapshot id from account_history. Refresh first if the player wants changes up to right now.
    """
    return _with_state(lambda ledger, _: ledger.diff(since))


@mcp.tool()
def account_history(limit: int = 10) -> dict[str, Any]:
    """Recorded account refreshes, newest first, with their ids for account_diff."""
    return _with_state(lambda ledger, _: {"snapshots": ledger.history(limit)})


@mcp.tool()
def goals(
    action: str = "list", title: str = "", goal_id: int = 0, champion: str = "", target: str = "",
    status: str = "", notes: str = "",
) -> dict[str, Any]:
    """The player's RAID goals ("6-star Thor", "Phantom Shogun 20 by November").

    action: list (status: open, done, dropped, or all; default open), add (title required; champion, target, notes
    optional), or update (goal_id required; title, target, status, notes). Check open goals at the start of a
    planning conversation, and offer to add one when the player states something they're working towards.
    """

    def run(ledger: Ledger, state: AccountState) -> dict[str, Any]:
        champion_id = ""
        if champion:
            matches = state.resolve_champion(champion)
            if not matches:
                raise TroglyError(f"No champion matches '{champion}'.")
            champion_id = matches[0]["id"]
        return ledger.goals(action, title=title, goal_id=goal_id, champion_id=champion_id, target=target,
                            status=status, notes=notes)

    return _with_state(run)


@mcp.tool()
def teams(
    action: str = "list", name: str = "", champions: list[str] | None = None, roles: list[str] | None = None,
    purpose: str = "", notes: str = "",
) -> dict[str, Any]:
    """Saved teams, shown with each member's current calculated stats.

    action: list, get (name), save (name and champions as names or ids, in position order; roles, purpose such as
    "Phantom Shogun 20" or "Tag Arena team 1", and notes optional; saving an existing name replaces it), or delete
    (name). Offer to save a team once the player settles on one.
    """
    return _with_state(lambda ledger, state: ledger.teams(
        action, state, name=name, champions=champions or [], roles=roles or [], purpose=purpose, notes=notes))


@mcp.tool()
def loadouts(
    action: str = "list", champion: str = "", name: str = "", artifact_ids: list[str] | None = None,
    target_stats: str = "", notes: str = "", encounter: str = "", team: str = "", status: str = "",
) -> dict[str, Any]:
    """Saved gear plans (builds) per champion, optionally tied to an encounter and a saved team.

    action: list (filter by champion, encounter, team, and status: current (default, hides retired), saved,
    active, retired, or all), save (champion and name; artifact_ids default to the gear the champion wears now;
    target_stats free text such as "SPD 230+, ACC 250+"; saving an existing name replaces it), update (champion and
    name; changes encounter, team, status, target_stats, or notes, never the pieces), compare (champion and name:
    where each saved piece is now: equipped, in the vault, or worn by someone else), or delete.

    encounter: stage:<game stage id> (the stage_id find_stage returns), arena:classic|tag|live,
    clan_boss:easy|normal|hard|brutal|nightmare|ultra_nightmare, hydra:normal|hard|brutal|nightmare,
    chimera:<same as clan_boss>, siege:attack|defense, or general:<label> (general:wave_clear). Listing by
    "clan_boss" finds every difficulty. team: a saved team's name. status: saved (default), active (worn for
    that encounter now), or retired.
    """
    return _with_state(lambda ledger, state: ledger.loadouts(
        action, state, champion=champion, name=name, artifact_ids=artifact_ids or [], target_stats=target_stats,
        notes=notes, encounter=encounter, team=team, status=status))


@mcp.tool()
def notes(action: str = "list", kind: str = "session", topic: str = "", body: str = "", next_steps: str = "",
          limit: int = 5) -> dict[str, Any]:
    """Notes that carry over between conversations.

    kind "session": at the end of a planning conversation, add what was worked on (body) and what to do next
    (next_steps); at the start of one, list the latest. kind "decision": record a choice and why (topic, body), for
    example why a champion was built for Clan Boss rather than Arena. action: list or add.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.notes(
        action, kind=kind, topic=topic, body=body, next_steps=next_steps, limit=limit)))


@mcp.tool()
def import_battles() -> dict[str, Any]:
    """Load the battles Trogly recorded since the last import into the battle journal (fast; safe to repeat).

    Run this before answering questions about recent fights. Returns how many battles were imported, how many were
    already known, files that could not be read (malformed) or are not complete yet (incomplete), and how many old
    stage-battle action rows were trimmed (boss fights are never trimmed).
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.import_journal()))


@mcp.tool()
def find_battles(
    encounter: str = "", champion: str = "", result: str = "", since: str = "", limit: int = 20
) -> dict[str, Any]:
    """List recorded battles, newest first, each with its id for battle_stats and battle_actions.

    encounter: stage:<stage id>, hydra:<normal|hard|brutal|nightmare>, chimera:<difficulty>, clan_boss:<difficulty>,
    arena:tag|live, or general:<label>; a bare kind such as "hydra" finds every difficulty. Clan Boss fights are stored
    as general:clan_boss (the game's boss id does not give the difficulty), and a bare "clan_boss" finds them. champion: a champion's name
    (part of it), account id, or the game's type id; finds battles it took part in, enemies included. result: win,
    loss, finished (boss fights, scored by damage), or abandoned. since: a date YYYY-MM-DD or a full time. Run import_battles first
    for the latest fights.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.find_battles(
        encounter or None, champion or None, result or None, since or None, limit)))


@mcp.tool()
def encounter_records(
    encounter: str = "", region: str = "", champion: str = "", since: str = "", by_team: bool = False,
    min_fights: int = trogly_records.DEFAULT_MIN_FIGHTS, limit: int = trogly_records.DEFAULT_LIMIT,
) -> dict[str, Any]:
    """The player's track record per encounter from recorded battles: win rate, win times, boss damage, and the
    highest stage or difficulty cleared. Use for "how do I do on X" or "what have I cleared"; use find_battles for
    single fights.

    encounter, champion, since: as in find_battles (champion finds battles it took part in, enemies included).
    region: part of a stage's region code or name; keeps stage encounters only. by_team adds `teams` per encounter:
    one entry per distinct team on the player's side (slot order ignored; starting heroes only). min_fights: entries
    with fewer wins plus losses (finished fights for bosses) carry too_few: true; don't draw conclusions from them.
    limit: at most this many encounters, newest fought first (highest_cleared covers all of them).

    win_rate is wins / (wins + losses); abandoned fights don't count. Win times cover wins only; team damage covers
    finished (boss) fights only. highest_cleared gives the best winning stage per region and stage difficulty, the
    highest Hydra and Chimera difficulty won or finished, and a Clan Boss fight count. Run import_battles first for
    the latest fights, and pass on the tool's notes.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.encounter_records(
        encounter or None, region or None, champion or None, since or None, by_team, min_fights, limit)))


@mcp.tool()
def battle_stats(battle_id: int) -> dict[str, Any]:
    """One battle in full except the action log: the battle row (encounter, result, turns, rounds, time) and every
    hero sorted by team and slot with damage dealt, damage taken, healing, deaths, turns taken, and the turn each
    died. A Hydra head that died and grew back appears twice (joined_turn says when the new one arrived). Totals match
    the game's result screen. healing counts the hero's heals on any ally, overheal included (Head of Mischief gets
    credit for the buffs it spreads). hp_restored = hp_end - (max_hp - damage_taken), floored at 0, null when unknown:
    HP got back from heals, revives, or a Hydra head's Life Barrier running out; exact for Hydra heads, a lower bound
    for a champion whose max HP was destroyed or who was devoured. The battle row's player_team (1 or 2) is the
    player's side; older rows without one were team 1. Use battle_actions for individual hits.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.battle_stats(battle_id)))


@mcp.tool()
def battle_actions(battle_id: int, round: int | None = None, hero: int | None = None, limit: int = 500) -> dict[str, Any]:
    """The hit-by-hit log of one battle, in order: every skill used, hit, heal, effect tick, and death.

    round: only that round (omit for all). hero: only lines where this battle hero id (from battle_stats; 0 is a real
    id) is the actor, the target, or the owner of the effect (omit for all). limit: at most 5000 rows; "truncated" says more exist.
    Stage-battle actions older than the keep period are trimmed, so an old stage battle may have none.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.battle_actions(battle_id, round, hero, limit)))


@mcp.tool()
def record_battle(
    encounter: str, result: str = "", notes: str = "", started_at: str = "", duration_seconds: float = 0,
    rounds: int = 0, opponent: str = "",
) -> dict[str, Any]:
    """Record a battle by hand, for a fight the Agent did not journal (such as one the player describes).

    encounter: stage:<stage id>, arena:classic|tag|live, clan_boss:<difficulty>, hydra:<difficulty>,
    chimera:<difficulty>, siege:attack|defense, or general:<label>. result: win, loss, finished, or abandoned (may
    be empty). notes and opponent: free text. started_at: YYYY-MM-DD or a full time (default now). Manual battles
    have no hero or action rows.
    """
    return _answer(lambda: with_ledger(lambda ledger: ledger.record_battle(
        encounter, result or None, notes, started_at, duration_seconds or None, rounds or None, opponent)))


@mcp.tool()
def clan_quest_plan(refresh: bool = True, difficulties: list[str] | None = None) -> dict[str, Any]:
    """Which clan quests to take this week: doable quests with the most reward per battle.

    Reads this week's clan quest pool from the running game (refresh off: the last saved read), then checks each
    quest against the account (roster, artifacts, resources, shards), the battle journal (Clan Boss, Chimera, and
    Hydra difficulty and boss turns survived, dungeon stages won, what the player fights every week, statuses the
    team lands per battle), the knowledge export (stages, champion skills), and the same read's daily quests, events,
    tournaments, and Clan vs Clan. Each quest has battles_needed (null when unknown, 0 for goals that spend stock)
    with battles_needed_why, reward_per_battle, its bonuses (what else the same actions advance), reward, cost per
    resource (unknown amounts say why; never fill them in yourself), and feasibility with evidence. Returns a
    recommended set (up to the weekly limit minus quests already taken) with the most reward per battle, runs shared
    between picks counted once; set_why (which runs serve which goals, with event and tournament dates);
    total_battles with total_battles_why; runners-up; and excluded quests with why. player_preferences lists the
    player's ledger decision notes whose topic starts with "Clan quests" (newest first), with preferences_applied
    and, on each recommended pick, preference_flags where it goes against one. difficulties limits the picks to
    those tiers as the quest read names them (Basic, Normal, Hard). Quote the tool's notes, such as an assumed weekly
    limit or missing rewards.
    """

    def run(ledger: Ledger, state: AccountState) -> dict[str, Any]:
        progress, warnings = trogly_clan.read_progress(trogly_state.configured_agent_path(), refresh)
        try:
            ledger.import_journal()
        except Exception as error:  # a journal problem must not stop the plan; it only weakens the evidence
            warnings.append(f"Could not import new battles ({error}); using the battles already in the journal.")
        return trogly_clan.plan(progress, state, trogly_clan.load_battles(ledger.connection),
                                trogly_clan.load_knowledge(), warnings=warnings, difficulties=difficulties,
                                preferences=trogly_clan.load_preferences(ledger.connection),
                                placements=lambda: trogly_clan.load_placements(ledger.connection))

    return _with_state(run)


@mcp.tool()
def set_journal(enabled: bool) -> dict[str, Any]:
    """Turn battle recording on or off. When off, the Agent stops writing new battle files (already recorded battles
    stay). Saved in data/config.json as journal_enabled; on by default."""
    return _answer(lambda: trogly_journal.set_journal_enabled(enabled))


@mcp.tool()
def skill_book_plan(refresh: bool = True, rarity: str | None = None, limit: int = 15,
                    focus_champions: list[str] | None = None, focus_label: str | None = None) -> dict[str, Any]:
    """Which champion skills to spend skill tomes on, whether to spend them now or hold for an event, and what it
    takes to fully book champions picked for a boss.

    refresh on reads the account (tome stock, skill levels) and this week's events, tournaments, and Clan vs Clan from
    the running game first; off uses the last saved reads. A read that fails becomes a line in `warnings` and the
    advice still comes back from the saved reads. Returns tome stock per rarity (null when unknown), tomes needed to
    max the considered champions, `recommendations` (books for champions in use: in a saved team, fought in the last
    30 days, or locked at level 60), `later` (the other Rare+ champions not in storage), each row with champion,
    champion level and stars, skill, level, max level, the next book's bonus, the tome, score and reason; `timing`:
    spend_now (a live event, tournament, or CvC pays for skill-ups), hold (one is scheduled ahead), no_event (nothing
    known pays), or unknown (no event read); `priorities` (the player's open goals, first = main focus, each with the
    place it names); and `stuck` (boss and dungeon encounters with repeated recent losses and no win since, arena left
    out, with a readable stage `label` and `priority` = the matching goal's 0-based index; say goal #1 for index 0).
    Rows for a champion owned more than once carry a `copy` hint. rarity limits the picks to one tome rarity (Rare,
    Epic, Legendary, Mythical); limit caps each list.

    Two-call workflow for a boss the player is stuck on or wants to beat: call once without focus. Then find owned
    champions whose kits answer that boss with trogly-knowledge team_candidates with min_stars 1 (so low-star,
    unbuilt champions show up; for Doom Tower, doom_tower_status first for the floor's stage), and call again with
    refresh false (the reads are fresh), focus_champions (names or ids) and focus_label (the boss or place, e.g.
    "Doom Tower"). `focus` then lists, easiest first, what each champion needs: rank-ups to 6 stars, levels to 60,
    awakening level, books per skill with every remaining bonus, total tomes vs tomes owned; `focus_totals` adds the
    tomes the whole set needs per rarity against stock, and each row's `set_affordable` says whether the whole set of
    its rarity fits; `focus_priority` says whether that boss is one of the player's open goals. Quote the tool's
    notes and scoring; the weights are Trogly heuristics, not game numbers.
    """

    def plan() -> dict[str, Any]:
        warnings = (trogly_books.refresh_reads(trogly_state.configured_agent_path, trogly_state.refresh_account)
                    if refresh else [])
        result = trogly_books.advise(rarity=rarity, limit=limit, focus_champions=focus_champions,
                                     focus_label=focus_label)
        result["warnings"] = warnings
        return result

    return _answer(plan)


if __name__ == "__main__":
    mcp.run()
