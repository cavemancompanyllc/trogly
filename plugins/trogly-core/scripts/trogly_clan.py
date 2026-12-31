"""Clan quest planner: which of this week's clan quests to take, favouring doable quests that pay the most reward per
battle, where runs shared between picks count once and running events and tournaments on the same runs weigh in;
then the fewest resources.

Reads the Agent's quest progress (`--read-progress`: `clan_quests`, and when the Agent provides them each quest's
`reward` and the top-level `clan` limits, plus `quests` and `events`), the account read (roster, artifacts, resources,
shards), the battle journal (what the player fights and how well), and the knowledge export
(`data/knowledge/knowledge.json`: stages, champion skills, Hydra slots). Game rules and numbers come only from those
files. A cost the data can't price is reported as unknown with the reason; nothing is guessed. Stdlib only.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from typing import Any, Callable

from trogly_journal import CHIMERA_DIFFICULTIES, HYDRA_DIFFICULTIES
from trogly_state import (
    RARITY_NAMES,
    REFRESH_TIMEOUT_SECONDS,
    AccountState,
    TroglyError,
    _agent_command,
    _parse_time,
    _require_agent,
    instance_home,
    state_path,
)

PROGRESS_RELATIVE_PATH = Path("data") / "state" / "progress.json"
KNOWLEDGE_RELATIVE_PATH = Path("data") / "knowledge" / "knowledge.json"

# Recommend this many when the progress read has no clan weekly limit (the answer says the limit was assumed).
ASSUMED_WEEKLY_LIMIT = 3
RUNNERS_UP = 5
# Trogly's own cut-offs, not game numbers: a place fought this often in the last week counts as routine play.
ROUTINE_WINDOW_DAYS = 7
ROUTINE_BATTLES_PER_WEEK = 3

VERDICT_ORDER = ("no", "unlikely", "unknown", "likely", "yes")
DOABLE = ("yes", "likely")  # one ranking bucket: cost class decides between them before the verdict does
# Trogly heuristic, not game data: the order of what a quest uses up, cheapest first (see _cost_class).
COST_CLASSES = ("rides_on_routine_play", "extra_battles", "spends_stock", "unknown")
# Goal kinds that consume stock: champions (rank-up food, summons), skill tomes, shards, silver, artifacts, forge
# materials, shop currency.
STOCK_KINDS = ("hero", "artifact", "forge", "action")
DIFFICULTY_ORDER = ("Basic", "Normal", "Hard")  # the clan quest difficulties in the progress read
# Trogly heuristic, not game data: what a running event or tournament on a quest's runs is worth in battles. With n of
# them, a quest's battles count as battles / (1 + EVENT_BATTLE_WEIGHT * n) when ranking by reward per battle, so one
# running tournament halves them: it outweighs a few extra battles. Upcoming ones, daily quests and Clan vs Clan don't
# count here (they still show as bonuses).
EVENT_BATTLE_WEIGHT = 1
WEIGHTED_SOURCES = ("event", "tournament")
# Goal kinds that are not battles: champions, artifacts, forge, shop and sales, power-ups.
NON_BATTLE_KINDS = ("hero", "artifact", "forge", "action", "power_up")
NON_BATTLE_WHY = "not a battle goal; it spends stock instead (see cost)"
ESTIMATE_PREFIX = "estimate (Trogly heuristic)"  # battles_needed_why of a count estimated from the journal
# Within a feasibility bucket: quests with a known battle count, then non-battle quests, then unknown counts (an
# unknown count is never treated as zero battles).
BATTLE_COUNT_GROUPS = ("known", "not_a_battle", "unknown")
PREFERENCE_TOPIC = "clan quests"  # ledger decision notes whose topic starts with this are the player's preferences
PREFERENCES_APPLIED = (
    "The ranking already favours the fewest battles (reward per battle), quests your roster covers (yes or likely "
    "feasibility first) and runs that stack with running events and tournaments, so those preferences are applied by "
    "default; preference_flags on each recommended pick says where it goes against one. Anything else in "
    "player_preferences is for the answer to weigh: Trogly does not read the notes' text.")
RARITY_BY_NAME = {name.lower(): number for number, name in RARITY_NAMES.items()}

# Account resource keys as the Agent writes them in the state file (account.resources). Hydra and Chimera keys are
# not in the account read, so their stock is unknown.
AREA_RESOURCES = {
    "AllianceBoss": ("Clan Boss keys", "AllianceBossKey"),
    "Hydra": ("Hydra keys", None),
    "Chimera": ("Chimera keys", None),
    "Arena": ("Classic Arena tokens", "Token"),
    "Arena3X3": ("Tag Arena tokens", "Arena3x3Token"),
}
# Trogly assumption, not in the tool data: campaign and dungeon stages (knowledge region areas Story and Dungeon)
# are paid in Energy, the account read's only resource for them. Any other area's resource stays unknown.
ENERGY_AREAS = ("Story", "Dungeon")
# Knowledge region codes Fraction_<Faction> pair with account resources FractionWarKey_<Faction>.
FACTION_REGION_PREFIX = "Fraction_"
FACTION_KEY_PREFIX = "FractionWarKey_"
# Forge materials in account.resources end in the rarity they craft: Forge_<Material>Rare|Epic|Leg.
FORGE_PREFIX = "Forge_"
FORGE_RARITY_SUFFIX = {"rare": "Rare", "epic": "Epic", "legendary": "Leg"}
# Accessory slots as the account read names them (Cloak is the in-game Amulet).
ACCESSORY_SLOTS = ("Ring", "Cloak", "Banner")
SLOT_BY_QUEST_WORD = {"Amulet": "Cloak"}
# Knowledge stage difficulty keys for a dungeon's normal stages; other keys (Hard) are harder modes.
BASE_STAGE_DIFFICULTIES = ("None", "Normal")
# Daily and weekly quest counters (progress[].filters.counts) and the area each one plays.
COUNTER_AREAS = {"FightInArenaBattles": "Arena"}
# Daily quests without an area filter, matched by their game text.
AREA_TEXT_PATTERNS = {
    "AllianceBoss": r"\bclan boss\b|\bCB\b",
    "Arena3X3": r"\barena ?3x3\b|\btag arena\b",
    "Hydra": r"\bhydra\b",
    "Chimera": r"\bchimera\b",
    "Arena": r"(?<!live )\barena\b(?! ?3x3)",
    "Fractions": r"\bfaction wars\b",
}
ROUTINE_QUEST_GROUPS = ("daily", "advanced_daily", "weekly")

# The recommended set is chosen by brute force over this many of the best single-quest picks: C(20, 3) is 1,140
# combinations at the usual 3 slots, and the set rarely reaches past the top 20.
SET_CANDIDATES = 20

# Trogly mapping, not game data: what a daily or weekly quest counter (progress[].filters.counts, the game's
# PeriodicQuestPrototypeId names) advances, in the same shape as a clan quest's activity (see _activity). Counters
# not listed (LevelUpHero, AscendHero, PurchaseItemInMagicShop, CollectFreeShard, PerformPack, CompleteQuests) match
# no clan quest. UseEnergy rests on the Energy assumption above (ENERGY_AREAS).
COUNTER_ACTIVITIES = {
    "FightInArenaBattles": {"type": "battle", "areas": ("Arena",)},
    "WinArenaBattles": {"type": "battle", "areas": ("Arena",)},
    "ClearScenario": {"type": "battle", "areas": ("Story",)},
    "DefeatStoryBoss": {"type": "battle", "areas": ("Story",)},
    "DefeatDungeonBoss": {"type": "battle", "areas": ("Dungeon",)},
    "UseEnergy": {"type": "battle", "areas": ENERGY_AREAS},
    "UpgradeArtifacts": {"type": "artifact_upgrade"},
    "UpgradeArtifactsToSpecificLevel": {"type": "artifact_upgrade"},
    "SummonHero": {"type": "summon"},
    "RankUpHero": {"type": "rank_up"},
    "SkillUpHero": {"type": "skill_up"},
}
# Trogly mapping, not game data: event and tournament rule actions (the game's GlobalEventAction names) and the
# activity they count. Actions not listed (Hero_LevelUp, Hero_Ascend, Hero_Fuse, Hero_Receive, Hero_Assemble,
# Shards_Open, ResourceReceive_ArenaMedals, BlackMarketItemReceive, DoubleAscend_*, CompleteCooperationEventMinionQuest)
# are left out and listed in the answer's unmapped. Artifact_Collect counts toward the clan quests that ask for
# artifact drops ("to get 5*+ artifacts").
EVENT_ACTION_TYPES = {
    "Battle_Dungeon": "battle", "Battle_DungeonTurn": "battle", "Battle_DungeonReward": "battle",
    "Battle_Story": "battle", "Battle_Arena": "battle", "Battle_Arena3X3": "battle", "Artifact_Collect": "battle",
    "Artifact_Upgrade": "artifact_upgrade", "Hero_Summon": "summon", "Hero_RankUp": "rank_up",
    "Hero_SkillLevelUp": "skill_up",
}
EVENT_ACTION_AREAS = {"Battle_Story": ("Story",), "Battle_Arena": ("Arena",), "Battle_Arena3X3": ("Arena3X3",),
                      "Battle_Dungeon": ("Dungeon",)}
# Trogly mapping, not game data: Clan vs Clan multiplier groups (the game's CvcActivityGroup names) and the clan quest
# activity they cover. Groups not listed (Hero, ArtifactAndJewelry, AllKeep, Other, the ascend and event dungeons,
# RelicCraft, RelicRankUp) are left out and listed in unmapped when a running CvC uses them.
CVC_GROUP_ACTIVITIES = {
    "AllianceBoss": {"type": "battle", "areas": ("AllianceBoss",)},
    "Dragon": {"type": "battle", "region": "DragonsLair"},
    "IceGolem": {"type": "battle", "region": "IceGolemCave"},
    "FireKnight": {"type": "battle", "region": "FireGolemCave"},
    "Spider": {"type": "battle", "region": "SpiderCave"},
    "Minotaur": {"type": "battle", "region": "MinotaurCave"},
    "FactionWars": {"type": "battle", "areas": ("Fractions",)},
    "Arena": {"type": "battle", "areas": ("Arena",)},
    "Story": {"type": "battle", "areas": ("Story",)},
    "Craft": {"type": "forge"},
}
# Activities two clan quests can share: one run, or one upgrade, craft, rank-up, summon or sale, counts for both.
LINKED_TYPES = ("battle", "artifact_upgrade", "forge", "rank_up", "summon", "sell")
NAMES_NOTE = ("Difficulties are the game's internal tier names from the quest read (Basic, Normal, Hard); the names "
              "the clan screen shows are not in the tool data, so Trogly doesn't map them. Place names are the "
              "knowledge export's region names (place.region_name, such as Fire Golem Cave) with the game's region "
              "codes; place.cvc_group is the Clan vs Clan group Trogly maps the place to (FireKnight for "
              "FireGolemCave), also an internal name.")
# Quest text phrase -> the game's status-effect name prefix in the knowledge export (IncreaseSpeed30, Burn, ...).
STATUS_PHRASES = (
    (r"increase speed", "IncreaseSpeed"),
    (r"increase attack", "IncreaseAttack"),
    (r"increase defen[cs]e", "IncreaseDefence"),
    (r"decrease defen[cs]e", "DecreaseDefence"),
    (r"decrease speed", "DecreaseSpeed"),
    (r"block revive", "BlockRevive"),
    (r"\bburn\b", "Burn"),
)
# Quests that only say "debuffs" or "buffs" (no specific status) ask for any status of that kind. A champion places
# one when a skill has an effect of these kinds; the kinds are the knowledge export's effect kinds (ApplyDebuff and
# ApplyOrProlongDebuff place debuffs, ApplyBuff places buffs). Checked only when no specific phrase above matches.
GENERIC_STATUSES = {
    "any debuff": (r"\bdebuffs?\b", ("ApplyDebuff", "ApplyOrProlongDebuff")),
    "any buff": (r"\bbuffs?\b", ("ApplyBuff",)),
}
# The game's quest text misspells some difficulties ("Nigtmare").
DIFFICULTY_SPELLING = {"nigtmare": "nightmare", "ultranigtmare": "ultra_nightmare", "ultranightmare": "ultra_nightmare"}
RARITY_PATTERN = "Common|Uncommon|Rare|Epic|Legendary|Mythical"
# "In one time" quests (place N statuses at once). Trogly heuristics, not game data: the roster check builds a team
# from champions at BUILT_STARS and BUILT_LEVEL, filling missing slots with the next highest stars and level down to
# FALLBACK_STARS and FALLBACK_LEVEL, and DEFAULT_TEAM_SLOTS is the team size when the export gives none for the place.
BUILT_STARS = 6
BUILT_LEVEL = 60
FALLBACK_STARS = 5
FALLBACK_LEVEL = 50
DEFAULT_TEAM_SLOTS = 5
# Trogly heuristic, not game data: the knowledge areas whose regions share an enemy-level ladder, so a win in one
# region stands in for an unplayed region of the same area. Faction Wars ("Fractions") is left out: each crypt needs
# its own faction's team, so a win in one says nothing about another.
STAGE_PROXY_AREAS = ("Dungeon",)
# Trogly heuristic: dungeon-area regions with special rules whose enemy levels aren't comparable to the shared
# ladder. A win there never stands in for another region, and a quest there gets no stand-in either.
STAGE_PROXY_EXCLUDED_REGIONS = ("EventDungeon", "ChampionJourney")


# Loading


def progress_path(home: Path | None = None) -> Path:
    return (home or instance_home()) / PROGRESS_RELATIVE_PATH


def read_progress(agent_path: str, refresh: bool = True, home: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """The quest progress: a fresh Agent read when refresh is on, else (or when the game can't be read) the saved one.

    Returns the progress and warnings about where it came from.
    """
    path = progress_path(home)
    warnings: list[str] = []
    if refresh:
        try:
            _run_read_progress(agent_path, path, home)
        except TroglyError as error:
            if not path.exists():
                raise
            warnings.append(f"Could not read the game now ({error}). Using the last saved quest read.")
    if not path.exists():
        raise TroglyError("No quest progress saved yet. Run clan_quest_plan with refresh on, with RAID open.")
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle), warnings


def _run_read_progress(agent_path: str, output: Path, home: Path | None) -> None:
    agent = _require_agent(agent_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(
            [*_agent_command(agent), "--read-progress", str(output)],
            capture_output=True, text=True, timeout=REFRESH_TIMEOUT_SECONDS, check=False,
            env={**os.environ, "TROGLY_STATE_OUTPUT": str(state_path(home))},
        )
    except subprocess.TimeoutExpired as error:
        raise TroglyError(f"The Agent did not answer within {REFRESH_TIMEOUT_SECONDS} seconds.") from error
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        tail = "\n".join((completed.stderr or completed.stdout).strip().splitlines()[-6:])
        raise TroglyError(f"The Agent returned something Trogly couldn't read. Is it up to date?\n{tail}") from error
    if isinstance(result, dict) and "error" in result:
        raise TroglyError(result["error"])
    if completed.returncode != 0:
        raise TroglyError(f"The Agent stopped with exit code {completed.returncode} while reading quests.")


def load_knowledge(home: Path | None = None) -> dict[str, Any] | None:
    """The knowledge export, or None when the player hasn't exported it (trogly-knowledge's refresh_knowledge)."""
    path = (home or instance_home()) / KNOWLEDGE_RELATIVE_PATH
    if not path.exists():
        return None
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def load_battles(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every recorded battle with the most turns any enemy took (the boss's turns in a boss fight). The statuses placed
    in each are read separately and only when a quest needs them (load_placements, passed to plan as placements)."""
    rows = connection.execute(
        "SELECT b.id, b.started_at, b.encounter, b.stage_id, b.difficulty, b.result, b.source,"
        " (SELECT MAX(h.turns_taken) FROM battle_heroes h WHERE h.battle_id = b.id"
        "  AND h.team != COALESCE(b.player_team, 1)) AS boss_turns"
        " FROM battles b ORDER BY b.started_at"
    ).fetchall()
    return [dict(row) for row in rows]


def load_placements(connection: sqlite3.Connection) -> dict[int, dict[tuple[int, int, str], int]]:
    """Per battle with an action log: (effect id, status id, side) -> how many times a champion on the player's team
    landed that status, side "enemy" or "ally" for the target's team. Resisted placements (proc false) don't count."""
    placed: dict[int, dict[tuple[int, int, str], int]] = {
        row[0]: {} for row in connection.execute("SELECT DISTINCT battle_id FROM battle_actions")}
    rows = connection.execute(
        "SELECT a.battle_id, a.effect, a.status, a.extra_json, t.team = COALESCE(b.player_team, 1)"
        " FROM battle_actions a JOIN battles b ON b.id = a.battle_id"
        " JOIN battle_heroes p ON p.battle_id = a.battle_id AND p.hero_id = a.producer"
        " JOIN battle_heroes t ON t.battle_id = a.battle_id AND t.hero_id = a.target"
        " WHERE a.line = 'action' AND a.status IS NOT NULL AND p.team = COALESCE(b.player_team, 1)")
    for battle_id, effect, status, extra_json, on_ally in rows:
        try:
            extra = json.loads(extra_json) if extra_json else {}
        except ValueError:
            extra = {}
        if isinstance(extra, dict) and extra.get("proc") is False:
            continue
        key = (effect, status, "ally" if on_ally else "enemy")
        counts = placed.setdefault(battle_id, {})
        counts[key] = counts.get(key, 0) + 1
    return placed


def load_preferences(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """The player's clan quest preferences: ledger decision notes whose topic starts with "Clan quests" (any case),
    newest first. The plugin holds no preference text of its own."""
    rows = connection.execute(
        "SELECT id, topic, body, created_at FROM notes WHERE kind = 'decision' AND topic IS NOT NULL"
        " AND substr(lower(ltrim(topic)), 1, ?) = ? ORDER BY created_at DESC, id DESC",
        (len(PREFERENCE_TOPIC), PREFERENCE_TOPIC)).fetchall()
    return [{"id": row[0], "topic": row[1], "body": row[2], "created_at": row[3]} for row in rows]


# Planning


def plan(
    progress: dict[str, Any],
    state: AccountState,
    battles: list[dict[str, Any]],
    knowledge: dict[str, Any] | None,
    now: datetime | None = None,
    warnings: list[str] | None = None,
    difficulties: list[str] | None = None,
    preferences: list[dict[str, Any]] | None = None,
    placements: Callable[[], dict[int, dict[tuple[int, int, str], int]]] | None = None,
) -> dict[str, Any]:
    """Picks this week's clan quests: a doable set with the most reward per battle (shared runs counted once, running
    events and tournaments weighed in); then ranks the rest of the pool one quest at a time. preferences are the
    player's clan quest notes (load_preferences); they are returned and flagged against, never parsed. placements
    reads the statuses placed per battle (load_placements); it is called once, and only when a quest counts them."""
    now = now or datetime.now(timezone.utc)
    pool = progress.get("clan_quests")
    if pool is None:
        raise TroglyError("This quest read has no clan quests. Update the Trogly Agent, or join a clan in game.")
    wanted = _wanted_difficulties(difficulties)
    context = _Context(progress, state, battles, knowledge, now, placements)
    weekly = _weekly(progress)
    evaluated = [_evaluate(quest, context) for quest in pool]
    _score_rewards(evaluated)
    notes = list(warnings or []) + context.notes + weekly.pop("notes") + _pool_notes(progress, evaluated, now)
    account_level = (state.raw.get("account") or {}).get("level")
    eligible, excluded = _split(evaluated, weekly, account_level, wanted)
    sources = _bonus_sources(progress, context)
    _add_bonuses(eligible, sources, context)
    _score_battles(eligible)
    eligible = _smaller_goals_first(sorted(eligible, key=_rank_key))
    picks = weekly["slots_left"] if weekly["slots_left"] is not None else ASSUMED_WEEKLY_LIMIT
    if weekly["slots_left"] == 0:
        notes.append("You have taken all your clan quests for this week, so nothing is recommended now; runners_up "
                     f"shows the best of the rest of this pool (it refreshes at {weekly['pool_refreshes_at']}).")
    chosen = _choose_set(eligible, picks, context)
    chosen_ids = {id(row) for row in chosen}
    rest = [row for row in eligible if id(row) not in chosen_ids]
    total_battles, total_battles_why = _total_battles(chosen, context)
    recommended = [_public_row(row) for row in chosen]
    if preferences:
        for public, row in zip(recommended, chosen):
            public["preference_flags"] = _preference_flags(row, chosen_ids, eligible)
    return {
        "data": _data_used(progress, state, battles, knowledge, context),
        "weekly": weekly,
        "eligible_count": len(eligible),
        "recommended": recommended,
        "set_why": _set_why(chosen, context),
        "total_battles": total_battles,
        "total_battles_why": total_battles_why,
        "player_preferences": [{key: note.get(key) for key in ("id", "topic", "body", "created_at")}
                               for note in preferences or []],
        "preferences_applied": PREFERENCES_APPLIED if preferences else None,
        "runners_up": [_public_row(row) for row in rest[:RUNNERS_UP]],
        "others": [_compact_row(row) for row in rest[RUNNERS_UP:]],
        "excluded": [{"prototype_id": row["prototype_id"], "name": row["name"], "difficulty": row["difficulty"],
                      "why": row["excluded"]} for row in excluded],
        "ranking": (
            "recommended is a set, not the top of a list: among every combination of the best "
            f"{SET_CANDIDATES} eligible quests (single-quest order below) that fills your slots, the one with the "
            "most doable quests (yes or likely), then the fewest picks with an unknown battle count, then the fewest "
            "picks that spend stock instead of battles (as in the single-quest order), then the most reward per set "
            "battle (the reward of its picks with a known battle count over the set's battles; "
            "picks that one run surely serves count their runs once, at the most any of them needs: same dungeon "
            "at the higher stage floor, same area, or the same non-battle action; quests demanding different "
            "faction-only teams never pair, and conditional pairs, such as a faction-only team that may not place "
            "a status or an 'in one time' battle, are shown but not merged; each running event or tournament on a "
            f"group's runs divides its battles by 1 + {EVENT_BATTLE_WEIGHT} per bonus), then the lowest total "
            "cost_class, then the most reward. total_battles adds the set's battles the same way, without the "
            "event weighting. runners_up and others follow the single-quest order: feasibility bucket (doable = yes "
            "or likely, then unknown, then unlikely), then battle count (known battle count, then non-battle goals "
            "that spend stock, then unknown battle count, never read as zero), then reward_per_battle (reward_value "
            "over battles_needed, the battles divided by 1 + "
            f"{EVENT_BATTLE_WEIGHT} for each running event or tournament on the quest's runs, so one running "
            "tournament halves them), then cost_class (0 rides_on_routine_play, 1 extra_battles, 2 spends_stock, "
            "3 unknown), then bonus_count, then reward, then yes before likely, then known cost (share of your "
            "stock), overlap with routine play, smaller goal and fewer unknown costs; a bigger goal of the same "
            "kind only ever moves down, to just after its smaller sibling. The event weight, cost_class and the "
            "bonus matching are Trogly heuristics and a Trogly mapping, not game data: the tool data prices almost "
            "no quest, so quests are ordered by the battles they take, what they use up and what else they count "
            "toward. reward_value adds each reward as a share of the largest amount of it any pool quest offers "
            "(no exchange rates between resources). others lists every other eligible quest."),
        "names": NAMES_NOTE,
        "unmapped": sorted(context.unmapped),
        "notes": notes,
    }


def _wanted_difficulties(difficulties: list[str] | None) -> list[str] | None:
    """The tiers the player limited the picks to, spelled as the quest read spells them."""
    if not difficulties:
        return None
    by_lower = {name.lower(): name for name in DIFFICULTY_ORDER}
    unknown = [d for d in difficulties if str(d).lower() not in by_lower]
    if unknown:
        raise TroglyError(f"Unknown clan quest difficulty {', '.join(map(str, unknown))}. The quest read names them "
                          f"{', '.join(DIFFICULTY_ORDER)}; their in-game display names are not in the tool data.")
    return [by_lower[str(d).lower()] for d in difficulties]


def _pool_notes(progress: dict[str, Any], rows: list[dict[str, Any]], now: datetime) -> list[str]:
    notes = []
    refresh = progress.get("clan_quests_refresh")
    if refresh:
        try:
            if _parse_time(str(refresh)) < now:
                notes.append(f"This quest read is from before the pool refreshed ({refresh}), so the pool may have "
                             "changed. Refresh with RAID open.")
        except ValueError:
            pass
    if not rows:
        notes.append("The clan quest pool is empty: you may not be in a clan, or the game has no quests on offer.")
        return notes
    if not any(row["reward"] for row in rows):
        notes.append("The quest read has no rewards (older Agent), so quests are ranked by cost only. Update the "
                     "Agent to rank by reward per cost.")
    flat = _flat_rewards(rows)
    if flat:
        notes.append(f"Every quest of a difficulty pays the same ({flat}), so within a difficulty the reward per "
                     "battle comes down to how few battles a quest needs.")
    return notes


def _goal_family(row: dict[str, Any]) -> tuple:
    """Quests that differ only in their goal count (20 or 100 speed buffs in Tag Arena) are one family. Other numbers
    (stage minimums such as Spider 10+ or 20+, artifact ranks, levels) keep quests apart."""
    filters = json.dumps(row["goal"]["filters"] or {}, sort_keys=True)
    name = row["name"].lower()
    required = row["goal"]["required"]
    if isinstance(required, int) and not isinstance(required, bool):
        name = re.sub(rf"(?<![\d*+.]){required}(?![\d*+])", "#", name, count=1)
    return row["goal"]["kind"], filters, name


def _smaller_goals_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Nothing is promoted: each quest keeps its own place, except that a bigger goal of a family waits until every
    smaller goal of its family is placed, then goes right after it."""
    families: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        families.setdefault(_goal_family(row), []).append(row)
    placed: set[int] = set()
    ordered: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []

    def blocked(row: dict[str, Any]) -> bool:
        return any(id(other) not in placed and _goal_size(other) < _goal_size(row)
                   for other in families[_goal_family(row)])

    def place(row: dict[str, Any]) -> None:
        ordered.append(row)
        placed.add(id(row))
        released = next((r for r in waiting if not blocked(r)), None)
        if released is not None:
            waiting.remove(released)
            place(released)

    for row in rows:
        if blocked(row):
            waiting.append(row)
        else:
            place(row)
    return ordered


def _goal_size(row: dict[str, Any]) -> float:
    required = row["goal"]["required"]
    return required if isinstance(required, (int, float)) and not isinstance(required, bool) else math.inf


class _Context:
    """Account, journal, and knowledge facts the quest checks share."""

    def __init__(self, progress: dict[str, Any], state: AccountState, battles: list[dict[str, Any]],
                 knowledge: dict[str, Any] | None, now: datetime, placements=None):
        self._placements_source = placements
        self._placements: dict[int, dict[tuple[int, int, str], int]] | None = None
        account = state.raw.get("account") or {}
        self.resources: dict[str, float] = account.get("resources") or {}
        self.shards: dict[str, int] = account.get("shards") or {}
        self.champions = state.champions
        self.artifacts = list(state.artifacts_by_id.values())
        self.knowledge = knowledge
        self.types = {t["type_id"]: t for t in (knowledge or {}).get("champion_types") or []}
        self.skills: dict[str, Any] = (knowledge or {}).get("skills") or {}
        statuses = (knowledge or {}).get("status_effects") or {}
        self.status_names = set(statuses)
        # The journal's action log names statuses and effects by id; the knowledge export carries both ids.
        self.status_by_id = {s["id"]: name for name, s in statuses.items()
                             if isinstance(s, dict) and isinstance(s.get("id"), int)}
        self.effect_kinds = {effect["id"]: effect.get("kind") for skill in self.skills.values()
                             if isinstance(skill, dict) for effect in skill.get("effects") or []
                             if isinstance(effect, dict) and isinstance(effect.get("id"), int)}
        self.hydra_slots = ((knowledge or {}).get("alliance_bosses") or {}).get("hydra_slots")
        self.stages = _stage_index(knowledge)
        self.region_areas = {s["region"]: s["area"] for s in self.stages.values()}
        self.region_names = _region_names(knowledge)
        self.unmapped: set[str] = set()
        self.region_slots: dict[str, int] = {}
        for stage in self.stages.values():
            if isinstance(stage.get("slots"), int):
                self.region_slots[stage["region"]] = max(self.region_slots.get(stage["region"], 0), stage["slots"])
        self.now = now
        self.notes: list[str] = []
        if knowledge is None:
            self.notes.append("No knowledge export found, so stage, skill, and Hydra checks are unknown. Run "
                              "refresh_knowledge (trogly-knowledge) and ask again.")
        self.battles = [{**b, **_battle_place(b, self.stages)} for b in battles]
        window_start = now - timedelta(days=ROUTINE_WINDOW_DAYS)
        self.recent = [b for b in self.battles if b.get("source") == "journal" and _when(b) >= window_start]
        self.routine_areas = _routine_areas(progress)

    def placed(self, battle: dict[str, Any]) -> dict[tuple[int, int, str], int] | None:
        """The statuses the player's team landed in a battle (see load_placements); None without an action log. A
        battle that already carries `placed` keeps it; otherwise the placements are read on first use."""
        if "placed" in battle:
            return battle["placed"]
        if self._placements is None:
            self._placements = self._placements_source() if self._placements_source else {}
        return self._placements.get(battle.get("id"))


def _region_names(knowledge: dict[str, Any] | None) -> dict[str, str]:
    """Region code -> the region's name in the knowledge export."""
    return {r.get("code"): r.get("name") for r in (knowledge or {}).get("regions") or []
            if r.get("code") and r.get("name")}


def _stage_index(knowledge: dict[str, Any] | None) -> dict[int, dict[str, Any]]:
    """Stage id -> region code, area, difficulty, and number, from the knowledge export's regions."""
    index: dict[int, dict[str, Any]] = {}
    for region in (knowledge or {}).get("regions") or []:
        for difficulty, stages in (region.get("difficulties") or {}).items():
            for stage in stages or []:
                index[stage["id"]] = {"region": region.get("code"), "area": region.get("area"),
                                      "stage_difficulty": difficulty, "number": stage.get("number"),
                                      "slots": stage.get("champion_slots"), "boss_level": _boss_level(stage),
                                      "max_enemy_level": _max_enemy_level(stage)}
    _name_clan_boss_tiers(index)
    return index


def _max_enemy_level(stage: dict[str, Any]) -> int | None:
    """The highest level of any enemy on the stage, boss or not; None when the export gives no levels."""
    levels = [e.get("level") for e in stage.get("enemies") or [] if isinstance(e.get("level"), (int, float))]
    return max(levels) if levels else None


def _boss_level(stage: dict[str, Any]) -> int | None:
    """The boss's level: the flagged boss, else the highest-level enemy (the export doesn't flag the Clan Boss)."""
    enemies = stage.get("enemies") or []
    levels = [e.get("level") for e in enemies if e.get("is_boss")] or [e.get("level") for e in enemies]
    levels = [level for level in levels if isinstance(level, (int, float))]
    return max(levels) if levels else None


def _name_clan_boss_tiers(index: dict[int, dict[str, Any]]) -> None:
    """Names Clan Boss stages by difficulty. Trogly heuristic: the export lists the Clan Boss stages without
    difficulty names, in tiers of one enemy level each (four stages per tier in the game data). When there are as
    many tiers as the Chimera's difficulty ladder (the same six names the journal uses), tier N gets the Nth name,
    lowest level first; otherwise the difficulty stays unknown."""
    boss_stages = [s for s in index.values() if s["area"] == "AllianceBoss" and s["boss_level"] is not None]
    tiers = sorted({s["boss_level"] for s in boss_stages})
    if len(tiers) != len(CHIMERA_DIFFICULTIES):
        return
    for stage in boss_stages:
        stage["clan_boss_difficulty"] = CHIMERA_DIFFICULTIES[tiers.index(stage["boss_level"])]


def _battle_place(battle: dict[str, Any], stages: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Where a recorded battle was fought: area, region, difficulty, stage number."""
    kind, _, detail = str(battle.get("encounter") or "").partition(":")
    stage = stages.get(battle.get("stage_id")) if isinstance(battle.get("stage_id"), int) else None
    if kind == "hydra" or detail == "hydra":
        named = battle.get("difficulty") or _known(detail, HYDRA_DIFFICULTIES)
        return {"area": "Hydra", "region": None, "difficulty": named}
    if kind == "chimera" or detail == "chimera":
        named = battle.get("difficulty") or _known(detail, CHIMERA_DIFFICULTIES)
        return {"area": "Chimera", "region": None, "difficulty": named}
    if kind == "clan_boss" or detail == "clan_boss":
        named = _known(detail, CHIMERA_DIFFICULTIES) or (stage or {}).get("clan_boss_difficulty")
        return {"area": "AllianceBoss", "region": None, "difficulty": named}
    if kind == "arena":
        return {"area": {"tag": "Arena3X3", "classic": "Arena", "live": "LiveArena"}.get(detail), "region": None,
                "difficulty": None}
    if stage:
        return {"area": stage["area"], "region": stage["region"], "difficulty": stage["stage_difficulty"],
                "number": stage["number"]}
    return {"area": None, "region": None, "difficulty": None}


def _known(detail: str, ladder: tuple[str, ...]) -> str | None:
    return detail if detail in ladder else None


def _when(battle: dict[str, Any]) -> datetime:
    try:
        return _parse_time(str(battle.get("started_at")))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _routine_areas(progress: dict[str, Any]) -> dict[str, list[str]]:
    """Area -> the daily and weekly quests that send the player there (the game asks for these every day or week)."""
    areas: dict[str, list[str]] = {}
    for quest in progress.get("quests") or []:
        if quest.get("group") not in ROUTINE_QUEST_GROUPS:
            continue
        name = str(quest.get("name") or "")
        found = set()
        for entry in quest.get("progress") or []:
            filters = entry.get("filters") or {}
            places = (filters.get("area"), filters.get("region"), COUNTER_AREAS.get(filters.get("counts")))
            found.update(place for place in places if place)
        if not found:
            found.update(area for area, pattern in AREA_TEXT_PATTERNS.items() if re.search(pattern, name, re.I))
        for area in found:
            areas.setdefault(area, []).append(f"{quest.get('group')}: {name}")
    return areas


def _weekly(progress: dict[str, Any]) -> dict[str, Any]:
    clan = progress.get("clan") if isinstance(progress.get("clan"), dict) else {}
    error = progress.get("clan_error")
    notes = []
    if error:
        notes.append(f"The Agent could not read your clan's quest settings ({error}), so the weekly limit, the quests "
                     "you took this week, and the allowed difficulties are unknown.")
    limit = clan.get("weekly_limit") if isinstance(clan.get("weekly_limit"), int) else None
    taken = clan.get("taken_this_week") if isinstance(clan.get("taken_this_week"), list) else None
    known = limit is not None and taken is not None
    if not known:
        missing = ("the weekly limit" if taken is not None else "the quests you took this week"
                   if limit is not None else "the weekly limit and the quests you took this week")
        notes.append(f"This quest read doesn't have {missing} (update the Trogly Agent, or the clan read failed). "
                     f"Recommended are the best {ASSUMED_WEEKLY_LIMIT} picks if you still have slots; check your "
                     "slots in game.")
    return {
        "limit": limit,
        "limit_assumed": limit is None,
        "taken_this_week": taken,
        "slots_left": max(0, limit - len(taken)) if known else None,
        "recommended_are": ("picks for the slots you have left this week" if known else
                            "best picks if you still have slots (slots unknown)"),
        "allowed_difficulties": clan.get("allowed_difficulties"),
        "pool_refreshes_at": progress.get("clan_quests_refresh"),
        "clan_goal": _clan_goal(clan),
        "notes": notes,
    }


def _clan_goal(clan: dict[str, Any]) -> dict[str, Any] | None:
    """The clan's weekly goal and how far it is (completed quests against the quests needed)."""
    goal = clan.get("weekly_goal") or {}
    completed, needed = clan.get("completed_quests"), goal.get("quests")
    if completed is None and not goal:
        return None
    result = {"completed_quests": completed, "quests_needed": needed, "clan_experience": goal.get("clan_experience"),
              "clan_level": clan.get("clan_level")}
    if isinstance(completed, int) and isinstance(needed, int):
        result["quests_left"] = max(0, needed - completed)
    return result


def _flat_rewards(rows: list[dict[str, Any]]) -> str:
    """'Basic: AllianceCoin 100, ...' when every quest of each difficulty has the same reward; '' otherwise."""
    by_difficulty: dict[str, set[str]] = {}
    for row in rows:
        if not row["reward"]:
            return ""
        by_difficulty.setdefault(str(row["difficulty"]), set()).add(_reward_text(row["reward"]))
    if not by_difficulty or any(len(texts) > 1 for texts in by_difficulty.values()):
        return ""
    ordered = sorted(by_difficulty, key=lambda d: DIFFICULTY_ORDER.index(d) if d in DIFFICULTY_ORDER else 99)
    return ", ".join(f"{d}: {next(iter(by_difficulty[d]))}" for d in ordered)


def _split(rows: list[dict[str, Any]], weekly: dict[str, Any], account_level: Any, wanted: list[str] | None = None):
    taken = set(weekly["taken_this_week"] or [])
    allowed = weekly["allowed_difficulties"]
    eligible, excluded = [], []
    for row in rows:
        why = []
        if row["state"] != "available":
            why.append(f"state is {row['state']}, not available")
        if row["prototype_id"] in taken:
            why.append("already taken this week")
        if allowed is not None and row["difficulty"] not in allowed:
            why.append(f"{row['difficulty']} quests are not allowed for you ({', '.join(allowed) or 'none'})")
        if wanted is not None and row["difficulty"] not in wanted:
            why.append(f"you limited the picks to {', '.join(wanted)}")
        level = row["required_level"]
        if isinstance(level, int) and isinstance(account_level, int) and level > account_level:
            why.append(f"needs account level {level}, you are {account_level}")
        if row["feasibility"]["verdict"] == "no":
            why.append("not feasible: " + "; ".join(row["feasibility"]["evidence"]))
        row["excluded"] = why
        (excluded if why else eligible).append(row)
    return eligible, excluded


def _battle_count_group(row: dict[str, Any]) -> int:
    needed = row["battles_needed"]
    return BATTLE_COUNT_GROUPS.index("unknown" if needed is None else "not_a_battle" if needed == 0 else "known")


def _running_weighted(row: dict[str, Any]) -> int:
    """Running (not upcoming) events and tournaments the quest's runs count for."""
    return sum(1 for b in row["bonuses"] if b["source"] in WEIGHTED_SOURCES and b.get("status") == "running")


def _effective_battles(battles: float, running: int) -> float:
    return battles / (1 + EVENT_BATTLE_WEIGHT * running)


def _score_battles(rows: list[dict[str, Any]]) -> None:
    """reward_per_battle: reward_value over the quest's battles, each running event or tournament on its runs
    dividing the battles by 1 + EVENT_BATTLE_WEIGHT (a Trogly heuristic). None when the battle count is unknown or the
    goal is not a battle."""
    for row in rows:
        row["running_events"] = _running_weighted(row)
        needed = row["battles_needed"]
        row["reward_per_battle"] = (round((row["reward_value"] or 0) /
                                          _effective_battles(needed, row["running_events"]), 6)
                                    if needed else None)


def _rank_key(row: dict[str, Any]) -> tuple:
    value, cost = row["reward_value"], row["cost"]["marginal"]
    verdict = row["feasibility"]["verdict"]
    return (
        _feasibility_bucket(verdict),
        _battle_count_group(row),
        -(row["reward_per_battle"] or 0),
        row["cost_class"],
        -row["bonus_count"],
        -(value or 0),  # a quest without a reward sorts after every rewarded quest of its class
        -VERDICT_ORDER.index(verdict),  # within a bucket, yes before likely
        math.inf if cost is None else cost,
        not row["overlaps_daily_play"],
        _goal_size(row),
        len(row["cost"]["unknown"]),
        DIFFICULTY_ORDER.index(row["difficulty"]) if row["difficulty"] in DIFFICULTY_ORDER else len(DIFFICULTY_ORDER),
        row["prototype_id"],
    )


def _feasibility_bucket(verdict: str) -> int:
    """yes and likely are one bucket ("doable"), so what a quest uses up decides between them; then unknown,
    unlikely, no."""
    return 0 if verdict in DOABLE else VERDICT_ORDER.index(DOABLE[-1]) - VERDICT_ORDER.index(verdict)


def _compact_row(row: dict[str, Any]) -> dict[str, Any]:
    cost = row["cost"]
    summary = ("free on top of routine play" if cost["marginal"] == 0 else
               f"{cost['marginal']:.0%} of your stock" if cost["marginal"] is not None else
               "unknown: " + "; ".join(cost["unknown"]))
    return {"prototype_id": row["prototype_id"], "name": row["name"], "difficulty": row["difficulty"],
            "reward": row["reward"], "feasibility": row["feasibility"]["verdict"],
            "battles_needed": row["battles_needed"], "battles_needed_why": row["battles_needed_why"],
            "reward_per_battle": row["reward_per_battle"], "cost_class": row["cost_class"],
            "cost_class_label": row["cost_class_label"],
            "cost_class_why": row["cost_class_why"], "feasibility_evidence": row["feasibility"]["evidence"][0],
            "bonus_count": row["bonus_count"], "bonuses": [_bonus_label(b) for b in row["bonuses"]],
            "overlaps_daily_play": row["overlaps_daily_play"], "cost": summary}


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row[key] for key in ("prototype_id", "name", "difficulty", "required_level", "place", "goal",
                                      "reward", "clan_reward", "reward_value", "battles_needed",
                                      "battles_needed_why", "reward_per_battle", "bonus_count", "bonuses",
                                      "cost_class", "cost_class_label", "cost_class_why", "cost", "feasibility",
                                      "overlaps_daily_play", "overlap_evidence", "reason")}


def _data_used(progress, state, battles, knowledge, context) -> dict[str, Any]:
    read_at = progress.get("read_at")
    data: dict[str, Any] = {"quests_read_at": read_at, "account": state.snapshot(),
                            "journal_battles": len(battles),
                            "journal_battles_last_7_days": len(context.recent),
                            "knowledge_exported_at": (knowledge or {}).get("exported_at")}
    if read_at:
        try:
            data["quests_age_minutes"] = max(0, int((context.now - _parse_time(read_at)).total_seconds() // 60))
        except ValueError:
            pass
    return data


# One quest


def _evaluate(quest: dict[str, Any], ctx: _Context) -> dict[str, Any]:
    text = str(quest.get("text") or quest.get("name") or "")
    entries = quest.get("progress") or []
    entry = entries[0] if entries else {}
    kind = entry.get("kind")
    evaluator = {"battle": _battle, "hero": _hero, "artifact": _artifact, "forge": _forge, "action": _action,
                 "power_up": _power_up}.get(kind, _unsupported)
    items, checks, overlap, overlap_evidence = evaluator(text, entry, ctx)
    feasibility = _combine(checks)
    if "{0}" in text:
        feasibility = _cap(feasibility, "the quest names a {0} that the quest read does not fill in")
    cost = _cost(items)
    cost_class, cost_class_why = _cost_class(kind, items)
    activity = _activity(text, kind, entry, ctx)
    if kind == "battle":
        filters = entry.get("filters") or {}
        battles_needed, battles_why = _battles_needed(text, entry.get("required"), filters.get("area"), ctx,
                                                      filters.get("region"))
    elif kind in NON_BATTLE_KINDS:
        battles_needed, battles_why = 0, NON_BATTLE_WHY
    else:
        battles_needed, battles_why = None, f"Trogly can't tell what a {kind or 'goal of this kind'} goal takes"
    row = {
        "prototype_id": quest.get("prototype_id"),
        "name": text,
        "difficulty": quest.get("difficulty"),
        "required_level": quest.get("required_level"),
        "state": quest.get("state"),
        "activity": activity,
        "place": _place(activity, ctx),
        "bonuses": [],
        "bonus_count": 0,
        "goal": {"kind": kind, "required": entry.get("required"), "collected": entry.get("collected"),
                 "filters": entry.get("filters")},
        "reward": quest.get("reward"),
        "clan_reward": quest.get("clan_reward"),
        "battles_needed": battles_needed,
        "battles_needed_why": battles_why,
        "cost_class": cost_class,
        "cost_class_label": COST_CLASSES[cost_class],
        "cost_class_why": cost_class_why,
        "cost": cost,
        "feasibility": feasibility,
        "overlaps_daily_play": overlap,
        "overlap_evidence": overlap_evidence,
    }
    row["reason"] = _reason(row)
    return row


def _cost_class(kind: str | None, items: list[dict[str, Any]]) -> tuple[int, str]:
    """Trogly heuristic, not game data: with no cost priced in the tool data, how much a quest draws on the account
    is ordered by what it uses. Battles where the journal shows routine play ride on it (a daily quest, event or
    tournament there is a bonus, not routine); other battles only use keys, energy or tokens; everything else
    spends stock the player built up."""
    if kind == "battle":
        if any(item.get("routine_play") for item in items):
            return 0, (f"battles where your journal shows {ROUTINE_BATTLES_PER_WEEK}+ fights in the last "
                       f"{ROUTINE_WINDOW_DAYS} days")
        return 1, f"battles only ({items[0]['resource']}), beyond what your journal shows you fight routinely"
    if kind in STOCK_KINDS and items:
        return 2, "spends " + ", ".join(dict.fromkeys(item["resource"] for item in items))
    return 3, f"Trogly can't tell what a {kind or 'this'} goal uses up"


def _combine(checks: list[tuple[str, str]]) -> dict[str, Any]:
    """The weakest verdict among the checks, with every check's evidence."""
    if not checks:
        return {"verdict": "unknown", "evidence": ["Trogly has no check for this goal"]}
    verdict = min((v for v, _ in checks), key=VERDICT_ORDER.index)
    return {"verdict": verdict, "evidence": [e for _, e in checks]}


def _cap(feasibility: dict[str, Any], why: str) -> dict[str, Any]:
    if feasibility["verdict"] == "yes":
        return {"verdict": "likely", "evidence": [*feasibility["evidence"], why]}
    return {**feasibility, "evidence": [*feasibility["evidence"], why]}


def _cost(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Marginal cost: the sum of each uncovered item's share of the player's stock; None when any is unknown."""
    if not items:
        items = [_item("unknown", None, None, "nothing in the tool data prices this goal")]
    unknown = [f"{i['resource']}: {i['unknown_reason']}" for i in items
               if not i["covered_by_daily_play"] and i.get("share_of_stock") is None]
    marginal = None if unknown else round(sum(i.get("share_of_stock") or 0 for i in items
                                              if not i["covered_by_daily_play"]), 4)
    return {"items": items, "marginal": marginal, "unknown": unknown}


def _item(resource: str, key: str | None, amount: float | None, unknown_reason: str = "", ctx: _Context | None = None,
          **extra: Any) -> dict[str, Any]:
    stock = ctx.resources.get(key) if ctx and key else None
    share = None
    if amount is not None and isinstance(stock, (int, float)) and stock > 0:
        share = round(amount / stock, 4)
    elif amount is not None and not unknown_reason:
        unknown_reason = "your stock of it is not in the account read"
    item = {"resource": resource, "amount": amount, "stock": round(stock, 2) if isinstance(stock, float) else stock,
            "share_of_stock": share, "covered_by_daily_play": False, "unknown_reason": unknown_reason or None}
    item.update(extra)
    return item


def _reason(row: dict[str, Any]) -> str:
    feasibility = row["feasibility"]
    parts = [f"Feasible: {feasibility['verdict']} ({feasibility['evidence'][0]})"]
    needed = row["battles_needed"]
    parts.append(f"battles needed: {'unknown' if needed is None else needed} ({row['battles_needed_why']})")
    if row["overlaps_daily_play"]:
        parts.append("overlaps daily play")
    parts.append(f"cost class (Trogly heuristic): {row['cost_class_label']}, {row['cost_class_why']}")
    cost = row["cost"]
    parts.append("cost: free on top of routine play" if cost["marginal"] == 0 else
                 f"cost: {cost['marginal']:.0%} of your stock" if cost["marginal"] is not None else
                 f"cost unknown ({cost['unknown'][0]})")
    parts.append("reward unknown" if not row["reward"] else "reward: " + _reward_text(row["reward"]))
    return "; ".join(parts)


# Rewards


def _reward_amounts(reward: dict[str, Any] | None) -> dict[str, float]:
    """A prize ({"resources", "items", "champions", "fragments"}) flattened to kind:name -> amount."""
    amounts: dict[str, float] = {}
    for kind in ("resources", "items", "fragments"):
        for name, amount in ((reward or {}).get(kind) or {}).items():
            if isinstance(amount, (int, float)) and not isinstance(amount, bool):
                amounts[f"{kind}:{name}"] = amounts.get(f"{kind}:{name}", 0) + amount
    for champion in (reward or {}).get("champions") or []:
        if isinstance(champion, dict):
            name = champion.get("name") or champion.get("champion") or champion.get("type_id")
        else:
            name = champion
        amounts[f"champions:{name}"] = amounts.get(f"champions:{name}", 0) + 1
    return amounts


def _reward_text(reward: dict[str, Any]) -> str:
    return ", ".join(f"{key.split(':', 1)[1]} {amount:,.0f}" for key, amount in _reward_amounts(reward).items())


def _score_rewards(rows: list[dict[str, Any]]) -> None:
    """reward_value: each reward amount as a share of the largest amount of the same thing any pool quest offers."""
    flattened = [_reward_amounts(row["reward"]) for row in rows]
    largest: dict[str, float] = {}
    for amounts in flattened:
        for key, amount in amounts.items():
            largest[key] = max(largest.get(key, 0), amount)
    any_known = any(flattened)
    for row, amounts in zip(rows, flattened):
        if not any_known:
            row["reward_value"] = 1.0  # no rewards anywhere: every quest weighs the same and cost decides
        elif not amounts:
            row["reward_value"] = None
        else:
            row["reward_value"] = round(sum(a / largest[k] for k, a in amounts.items() if largest[k] > 0), 4)


# Battles


def _battle(text: str, entry: dict[str, Any], ctx: _Context):
    filters = entry.get("filters") or {}
    area, region = filters.get("area"), filters.get("region")
    battles_needed, why = _battles_needed(text, entry.get("required"), area, ctx, region)
    estimated = battles_needed is not None and why.startswith(ESTIMATE_PREFIX)
    overlap, evidence, weekly = _overlap(area, region, ctx)
    # Free only when the journal shows the player already fights there at least as often as the goal needs. An
    # unknown battle count keeps the cost unknown; the overlap still shows as a flag and a tie-break.
    covered = overlap and battles_needed is not None and weekly is not None and weekly >= battles_needed
    item = _battle_item(area, region, battles_needed, ctx)
    item["routine_play"] = weekly is not None and weekly >= ROUTINE_BATTLES_PER_WEEK
    if covered:
        item["covered_by_daily_play"] = True
        item["note"] = "covered by fights you already do every week"
    elif overlap and battles_needed is None:
        item["note"] = ("overlaps play you already do, but how many battles the goal takes depends on your team or "
                        "the drops, so the extra cost is unknown")
    elif overlap and weekly is None:
        item["note"] = (f"overlaps play the game asks for, but the journal has no battles from the last "
                        f"{ROUTINE_WINDOW_DAYS} days, so Trogly can't tell whether your routine covers "
                        f"{battles_needed} battles")
    elif overlap:
        item["note"] = f"about {battles_needed - weekly} more battles than you fight there in a usual week"
    if estimated:
        item["battles_estimated"] = True
        estimate_note = "the battle count is a journal estimate (see battles_needed_why)"
        item["note"] = f"{item['note']}; {estimate_note}" if item.get("note") else estimate_note
    return [item], _battle_checks(text, area, region, entry, ctx), overlap, evidence


def _battles_needed(text: str, required: Any, area: str | None, ctx: _Context,
                    region: str | None = None) -> tuple[int | None, str]:
    """Battles the goal takes, with why: from the quest text, or for a goal that counts statuses placed, an estimate
    from the journal's action log. None (with the reason) when it depends on the team, the drops, or data the tool
    doesn't have; never a guess. A battle goal never comes out as 0 battles: 0 is kept for goals that spend stock."""
    needed, why = _count_battles(text, required, area, region, ctx)
    if needed is not None and needed <= 0:
        return None, (f"the goal count ({required}) works out to {needed} battles, which can't be right for a "
                      "battle goal")
    return needed, why


def _count_battles(text: str, required: Any, area: str | None, region: str | None,
                   ctx: _Context) -> tuple[int | None, str]:
    # "In one time": everything is placed in a single battle, whatever the count the goal names (or none).
    if re.search(r"\bin one time\b", text, re.I):
        if re.search(r"\bkill him\b", text, re.I):
            return 1, "one battle: the goal is a single kill with all debuffs placed at once"
        return 1, "one battle: the goal is met by placing them all at once in a single battle"
    if isinstance(required, bool) or not isinstance(required, int):
        return None, "the quest read has no goal count"
    if re.search(r"\buse \d+ heroes\b.*\bhydra\b", text, re.I):
        if not ctx.hydra_slots:
            return None, "the Hydra team size is not in the knowledge export"
        needed = math.ceil(required / ctx.hydra_slots)
        return needed, f"{required} heroes at {ctx.hydra_slots} per Hydra team"
    if re.search(r"\bto get\b.*\bartifacts?\b", text, re.I):
        return None, "the goal counts artifact drops, and drops per battle are not in the tool data"
    # "Kill ... 10 times" counts wins; "Battle ... to get 5*+ artifacts 10 times" counts drops (above).
    if re.match(r"(kill|complete|win)\b.*\b\d+ times\b", text, re.I):
        return required, f"the goal counts battles: {required} times"
    if re.search(r"\bcomplete \d+ (multi )?battles\b", text, re.I):
        return required, f"the goal counts battles: {required}"
    if required == 1 and re.search(r"\bsurvive\b|\bkill him\b", text, re.I):
        if re.search(r"\bkill him\b", text, re.I):
            return 1, "one battle: the goal is met in a single battle that kills the boss"
        return 1, "one battle: the goal is met by surviving long enough in a single battle"
    if re.search(r"\bchallenges?\b", text, re.I):
        return None, "the goal counts challenges, and how many one battle completes is not in the tool data"
    estimate = _estimate_from_journal(text, required, area, region, ctx)
    if estimate is not None:
        return estimate
    return None, ("the goal counts something other than battles (kills, damage, turns or effects), and the tool data "
                  "gives no per-battle figure for it")


def _estimate_from_journal(text: str, required: int, area: str | None, region: str | None,
                           ctx: _Context) -> tuple[int | None, str] | None:
    """Goals that count statuses placed ("Place 100 decrease speed debuffs on Fire golem 20+"): the required count
    over the mean the player's team landed per journal battle there (at the quest's stage floor, normal stages).
    Trogly heuristic: the action log's effect ids are matched to the knowledge export's skill effects, and only
    ApplyDebuff/ApplyOrProlongDebuff (on enemies) or ApplyBuff (on allies) count. None when the goal is not of that
    kind; (None, why) when the data can't support an estimate."""
    if not re.match(r"(place|apply)\b", text, re.I):
        return None
    status = _quest_status(text, ctx)
    if status is None:
        return None
    if status == "unknown":
        return None, "the quest lists statuses the knowledge export doesn't name, so the journal can't count them"
    label = _status_label(status)
    placing = _placing(status, text)
    if placing is None:
        return None, f"the goal counts {label} placed, but doesn't say whether it is a buff or a debuff"
    kinds, side = placing
    if not ctx.status_by_id or not ctx.effect_kinds:
        return None, (f"the goal counts {label} placed, and the knowledge export has no status or effect ids to "
                      "count them in the journal's action log")
    floor_match = re.search(r"(\d+)\+", text) if region else None
    floor = int(floor_match.group(1)) if floor_match else None
    place = region or area
    if place is None:
        return None, f"the goal counts {label} placed, and the quest read doesn't say where"
    where = f"{place} stage {floor}+" if floor else place
    sample = [(b, ctx.placed(b)) for b in ctx.battles if b.get("source") == "journal"
              and _fought_at(b, area, region, floor)]
    sample = [(b, placed) for b, placed in sample if placed is not None]
    if not sample:
        return None, (f"the goal counts {label} placed, and the journal has no battle with an action log at {where} "
                      "to count them per battle")
    counts = [_placed_count(placed, status, kinds, side, ctx) for _, placed in sample]
    mean = sum(counts) / len(counts)
    battles = "battle" if len(sample) == 1 else "battles"
    if mean == 0:
        return None, (f"the goal counts {label} placed, and your team landed none in {len(sample)} journal {battles} "
                      f"at {where}")
    return math.ceil(required / mean), (f"{ESTIMATE_PREFIX}: {required} / {mean:.1f} {label} your team "
                                        f"landed per battle, the mean of {len(sample)} journal {battles} at {where}")


def _placing(status: Status, text: str) -> tuple[tuple[str, ...], str] | None:
    """The effect kinds that place the quest's status and the side they land on (enemy for debuffs, ally for buffs);
    None when the quest doesn't say whether it is a buff or a debuff."""
    if status in GENERIC_STATUSES:
        return GENERIC_STATUSES[status][1], "ally" if status == "any buff" else "enemy"
    if re.search(r"\bdebuffs?\b", text, re.I):
        return GENERIC_STATUSES["any debuff"][1], "enemy"
    if re.search(r"\bbuffs?\b", text, re.I):
        return GENERIC_STATUSES["any buff"][1], "ally"
    return None


def _placed_count(placed: dict[tuple[int, int, str], int], status: Status, kinds: tuple[str, ...], side: str,
                  ctx: _Context) -> int:
    """How many of the quest's status the player's team landed in one battle (see load_placements)."""
    return sum(n for (effect, status_id, target_side), n in placed.items()
               if target_side == side and ctx.effect_kinds.get(effect) in kinds
               and _status_fits(ctx.status_by_id.get(status_id), status))


def _fought_at(battle: dict[str, Any], area: str | None, region: str | None, floor: int | None) -> bool:
    if region:
        return (battle.get("region") == region and battle.get("difficulty") in BASE_STAGE_DIFFICULTIES
                and (floor is None or (battle.get("number") or 0) >= floor))
    return area is not None and battle.get("area") == area


def _status_fits(name: str | None, status: Status) -> bool:
    if name is None:
        return False
    if isinstance(status, tuple):
        return name in status
    return status in GENERIC_STATUSES or name.startswith(status)


def _battle_item(area: str | None, region: str | None, battles: int | None, ctx: _Context) -> dict[str, Any]:
    if area in AREA_RESOURCES:
        label, key = AREA_RESOURCES[area]
    elif region and region.startswith(FACTION_REGION_PREFIX):
        faction = region[len(FACTION_REGION_PREFIX):]
        label, key = f"Faction Wars keys ({faction})", FACTION_KEY_PREFIX + faction
    elif (area or ctx.region_areas.get(region)) in ENERGY_AREAS:
        label, key = "Energy", "Energy"
    else:
        label, key = "unknown resource", None
    reason = f"what one battle costs in {label} is not in the tool data (knowledge export or account read)"
    if label == "Energy":
        reason = "Trogly assumes these stages cost Energy; " + reason
    elif key is None:
        reason += "; the account read has no stock of it either"
    stock = ctx.resources.get(key) if key else None
    return {"resource": label, "amount": None, "battles": battles,
            "stock": round(stock, 2) if isinstance(stock, float) else stock, "share_of_stock": None,
            "covered_by_daily_play": False, "unknown_reason": reason}


def _overlap(area: str | None, region: str | None, ctx: _Context) -> tuple[bool, list[str], int | None]:
    """Whether the quest's place is part of the player's routine: journal fights in the last week, else (journal not
    in use) a daily or weekly quest that sends them there. Returns (overlap, evidence, battles there last week)."""
    place = region or area
    if place is None:
        return False, [], None
    journal_active = bool(ctx.recent)
    weekly = sum(1 for b in ctx.recent if place in (b.get("area"), b.get("region"))) if journal_active else None
    evidence = []
    if weekly is not None:
        evidence.append(f"journal: {weekly} battles there in the last {ROUTINE_WINDOW_DAYS} days")
    routine = ctx.routine_areas.get(area or "", [])
    if routine:
        evidence.append("the game asks for it in " + "; ".join(routine))
    if weekly is not None:
        return weekly >= ROUTINE_BATTLES_PER_WEEK, evidence, weekly
    return bool(routine), evidence, None


def _battle_checks(text: str, area: str | None, region: str | None, entry: dict[str, Any], ctx: _Context):
    checks: list[tuple[str, str]] = []
    if area in ("AllianceBoss", "Chimera") and re.search(r"\bsurvive\b", text, re.I):
        checks.append(_boss_turns_check(text, area, ctx))
    elif area == "Chimera":
        checks.append(_difficulty_check(text, area, CHIMERA_DIFFICULTIES, ctx))
    elif area == "Hydra":
        checks.append(_hydra_check(text, entry, ctx))
    if region:
        checks.append(_stage_check(text, region, ctx))
    faction = _faction_named(text) or (region[len(FACTION_REGION_PREFIX):]
                                       if region and region.startswith(FACTION_REGION_PREFIX) else None)
    if faction:
        checks.append(_faction_team_check(faction, region, ctx))
    if re.search(r"\bin one time\b", text, re.I):
        checks.append(_one_time_check(text, area, region, ctx))
    status = _status_check(text, ctx)
    if status:
        checks.append(status)
    return checks


def _faction_named(text: str) -> str | None:
    match = re.search(r"heroes (?:of )?(?:the )?([A-Za-z' ]+?) fraction", text, re.I)
    return match.group(1).strip() if match else None


def _faction_key(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def _faction_members(faction: str, ctx: _Context) -> list[dict[str, Any]] | None:
    """Owned champions of a faction (from the knowledge export's champion types); None when the export lacks it."""
    wanted = _faction_key(faction)
    if not any(_faction_key(t.get("faction") or "") == wanted for t in ctx.types.values()):
        return None
    return [c for c in ctx.champions
            if _faction_key((ctx.types.get(c.get("type_id")) or {}).get("faction") or "") == wanted]


def _untyped(champions: list[dict[str, Any]], ctx: _Context) -> list[dict[str, Any]]:
    """Champions whose type is not in the knowledge export (so their faction and skills are unknown)."""
    return [c for c in champions if c.get("type_id") not in ctx.types]


def _faction_team_check(faction: str, region: str | None, ctx: _Context) -> tuple[str, str]:
    if ctx.knowledge is None:
        return "unknown", "no knowledge export to read champion factions"
    members = _faction_members(faction, ctx)
    if members is None:
        return "unknown", f"the knowledge export has no faction called {faction}"
    if not members:
        untyped = _untyped(ctx.champions, ctx)
        if untyped:
            return "unknown", (f"roster: no {faction} champions found, but {len(untyped)} of yours are missing from "
                               "the knowledge export, so their faction is unknown")
        return "no", f"roster: no {faction} champions"
    slots = ctx.region_slots.get(region or "")
    if slots and len(members) >= slots:
        return "likely", (f"roster: {len(members)} {faction} champions, a full team takes {slots}; whether they "
                          "clear the stage is not checked")
    return "unknown", (f"roster: {len(members)} {faction} champions" +
                       (f", a full team takes {slots}" if slots else "") + "; whether they clear it is not checked")


def _required_difficulty(text: str) -> str | None:
    match = re.search(r"\b(Easy|Normal|Hard|Brutal|Nightmare|Nigtmare|UltraNightmare|UltraNigtmare)\+", text, re.I)
    if not match:
        return None
    word = match.group(1).lower()
    return DIFFICULTY_SPELLING.get(word, word)


def _boss_turns_check(text: str, area: str, ctx: _Context) -> tuple[str, str]:
    """Survive-N-turns quests. Trogly heuristic: the quest's turns are read as the boss's turns, taken from the most
    turns any enemy took in a recorded fight at the required difficulty or harder (Clan Boss difficulty itself is
    a heuristic, see _name_clan_boss_tiers)."""
    turns_match = re.search(r"more than (\d+) turns", text, re.I)
    needed = int(turns_match.group(1)) if turns_match else None
    minimum = _required_difficulty(text) or CHIMERA_DIFFICULTIES[0]
    fights = [b for b in ctx.battles if b.get("area") == area]
    hard_enough = [b for b in fights if _at_least(b.get("difficulty"), minimum, CHIMERA_DIFFICULTIES)]
    turns = [b["boss_turns"] for b in hard_enough if isinstance(b.get("boss_turns"), int)]
    label = "Clan Boss" if area == "AllianceBoss" else "Chimera"
    heuristic = (" (Trogly heuristic: quest turns read as boss turns" +
                 ("; Clan Boss difficulty inferred from the stage's enemy level)" if area == "AllianceBoss" else ")"))
    if needed is not None and turns and max(turns) > needed:
        return "yes", (f"journal: {label} survived {max(turns)} boss turns at {minimum} or harder "
                       f"(needs more than {needed}){heuristic}")
    if needed is None and hard_enough:
        return "likely", f"journal: you fight {label} at {minimum} or harder{heuristic}"
    if turns:
        return "unlikely", (f"journal: best {max(turns)} boss turns at {minimum} or harder; needs more than "
                            f"{needed}{heuristic}")
    if fights:
        return "unknown", (f"journal: {len(fights)} {label} fights, none at {minimum} or harder with a known "
                           "difficulty and turn count")
    return "unknown", f"journal: no recorded {label} fights"


def _at_least(difficulty: str | None, minimum: str, ladder: tuple[str, ...]) -> bool:
    return difficulty in ladder and minimum in ladder and ladder.index(difficulty) >= ladder.index(minimum)


def _difficulty_check(text: str, area: str, ladder: tuple[str, ...], ctx: _Context) -> tuple[str, str]:
    minimum = _required_difficulty(text) or ladder[0]
    fights = [b for b in ctx.battles if b.get("area") == area]
    if any(_at_least(b.get("difficulty"), minimum, ladder) for b in fights):
        return "likely", f"journal: you fight {area} at {minimum} or harder (challenge progress isn't recorded)"
    if fights:
        return "unlikely", f"journal: your {area} fights are all below {minimum}"
    return "unknown", f"journal: no recorded {area} fights"


def _hydra_check(text: str, entry: dict[str, Any], ctx: _Context) -> tuple[str, str]:
    level_match = re.search(r"heroes of (\d+) lvl", text, re.I)
    if level_match:
        level = int(level_match.group(1))
        count = sum(1 for c in ctx.champions if (c.get("level") or 0) >= level)
        if ctx.hydra_slots is None:
            return "unknown", f"roster: {count} champions at level {level}+; Hydra team size not in the data"
        if count < ctx.hydra_slots:
            return "no", f"roster: {count} champions at level {level}+, a Hydra team takes {ctx.hydra_slots}"
        return "yes", f"roster: {count} champions at level {level}+ (Hydra team: {ctx.hydra_slots})"
    fights = [b for b in ctx.battles if b.get("area") == "Hydra"]
    if fights:
        return "likely", f"journal: {len(fights)} Hydra fights recorded"
    return "unknown", "journal: no recorded Hydra fights"


def _stage_check(text: str, region: str, ctx: _Context) -> tuple[str, str]:
    """Dungeon and faction stages: the best stage won in that region against the quest's minimum stage."""
    if ctx.knowledge is None:
        return "unknown", "no knowledge export to match recorded stages to regions"
    minimum_match = re.search(r"(\d+)\+", text)
    minimum = int(minimum_match.group(1)) if minimum_match else None
    fought = [b for b in ctx.battles if b.get("region") == region]
    if not fought:
        return _stage_proxy_check(region, minimum, ctx)
    wins = [b for b in fought if b.get("result") == "win"]
    base = [b["number"] for b in wins if b.get("difficulty") in BASE_STAGE_DIFFICULTIES and b.get("number")]
    harder = [b for b in wins if b.get("difficulty") not in BASE_STAGE_DIFFICULTIES]
    # Battles whose end the journal couldn't score (result empty) still show the stage was played.
    unscored = [b["number"] for b in fought if b.get("result") is None and b.get("number")
                and b.get("difficulty") in BASE_STAGE_DIFFICULTIES]
    needs = f" (needs {minimum}+)" if minimum else ""
    if base and (minimum is None or max(base) >= minimum):
        return "yes", f"journal: won {region} stage {max(base)}{needs}"
    if harder:
        return "likely", f"journal: won {region} on {harder[-1]['difficulty']} difficulty"
    if unscored and (minimum is None or max(unscored) >= minimum):
        return "likely", f"journal: played {region} stage {max(unscored)}, result not recorded{needs}"
    if base:
        return "unlikely", f"journal: best {region} win is stage {max(base)}, needs {minimum}+"
    return "unknown", f"journal: no recorded wins in {region}"


def _region_label(region: str, ctx: _Context) -> str:
    return ctx.region_names.get(region) or region


def _stage_proxy_check(region: str, minimum: int | None, ctx: _Context) -> tuple[str, str]:
    """A region the journal has no fights in at all. Trogly heuristic, not game data: the regions of one knowledge
    area (the dungeons) share an enemy-level ladder, so a win elsewhere in the area against enemies at least as high
    as the target stage's highest-level enemy makes the stage likely. The target is the quest's floor stage (its N+),
    else the region's lowest stage, at base difficulty. Never "yes": the region was not played."""
    label = _region_label(region, ctx)
    base = [s for s in ctx.stages.values()
            if s["region"] == region and s["stage_difficulty"] in BASE_STAGE_DIFFICULTIES
            and isinstance(s.get("number"), int)]
    if minimum is not None:
        target = [s for s in base if s["number"] == minimum]
    else:
        lowest = min((s["number"] for s in base), default=None)
        target = [s for s in base if s["number"] == lowest]
    area = ctx.region_areas.get(region)
    if area not in STAGE_PROXY_AREAS or region in STAGE_PROXY_EXCLUDED_REGIONS:
        return "unknown", (f"journal: no recorded fights in {label}; Trogly only compares dungeon stages with wins "
                           "elsewhere")
    if not target:
        stage = f"stage {minimum}" if minimum is not None else "any stage"
        return "unknown", (f"journal: no recorded fights in {label}, and the knowledge export has no {stage} of it at "
                           "normal difficulty to compare with your wins elsewhere")
    levels = [s["max_enemy_level"] for s in target if s.get("max_enemy_level") is not None]
    if not levels:
        return "unknown", (f"journal: no recorded fights in {label}, and the knowledge export has no enemy levels for "
                           "its stage to compare with your wins elsewhere")
    level = max(levels)
    number = target[0]["number"]
    proxies = []
    for b in ctx.battles:
        if (b.get("result") != "win" or not b.get("region") or b["region"] == region
                or b["region"] in STAGE_PROXY_EXCLUDED_REGIONS):
            continue
        stage = ctx.stages.get(b.get("stage_id")) if isinstance(b.get("stage_id"), int) else None
        if stage and stage["area"] == area and (stage.get("max_enemy_level") or 0) >= level:
            proxies.append((stage["max_enemy_level"], b))
    if not proxies:
        return "unknown", (f"journal: no recorded fights in {label}, and no win elsewhere in {area} at enemy level "
                           f"{level} or higher")
    best_level, best = max(proxies, key=lambda p: (p[0], p[1].get("number") or 0))
    harder = "" if best.get("difficulty") in BASE_STAGE_DIFFICULTIES else f" on {best.get('difficulty')}"
    return "likely", (f"Trogly heuristic, not played here: you won {_region_label(best['region'], ctx)} stage "
                      f"{best.get('number')}{harder} (enemy level {best_level}); {label} stage {number} enemies are "
                      f"level {level}")


def _one_time_check(text: str, area: str | None, region: str | None, ctx: _Context) -> tuple[str, str]:
    """"Place N debuffs in one time": N of the quest's status on at once in one battle. Journal evidence first (a
    battle at the place where the team landed N or more, a win when the quest says to kill), else the roster: what
    one use of each skill of the best team places. Both are Trogly heuristics, so never more than "likely": the
    journal doesn't record whether the statuses were on at the same time, and the roster sum ignores cooldowns,
    resists and durations."""
    needed = _one_time_count(text)
    status = _quest_status(text, ctx)
    if ctx.knowledge is None:
        return "unknown", ("the goal needs them all placed at once, and there is no knowledge export to read champion "
                           "skills")
    if needed is None or status in (None, "unknown"):
        return "unknown", ("the goal needs them all placed at once, and Trogly can't read how many or which statuses "
                           "from the quest text")
    placing = _placing(status, text)
    if placing is None:
        return "unknown", "the goal needs them all placed at once, but doesn't say whether they are buffs or debuffs"
    kinds, side = placing
    label = _status_label(status)
    journal = _one_time_journal(text, area, region, status, kinds, side, needed, ctx)
    if journal is not None:
        best, count = journal
        place = (f"{_region_label(region, ctx)} stage {best.get('number')}" if region else area)
        return "likely", (f"journal: placed {count} {label} (needs {needed}) in one battle at {place}; whether they "
                          "were all on at once isn't recorded")
    team = _one_time_team(status, kinds, area, region, ctx)
    total = sum(n for _, n in team)
    names = ", ".join(f"{c.get('name')} ({c.get('stars')}* L{c.get('level')})" for c, _ in team) or "no champions"
    evidence = (f"roster, not play: one use of each skill of {names} places {total} {label} (needs {needed} at "
                "once); cooldowns, resists and durations aren't checked")
    return ("likely" if team and total >= needed else "unknown"), evidence


def _one_time_count(text: str) -> int | None:
    """How many statuses an "in one time" quest asks for: the number right after "place" or "apply", else the
    number before "debuffs" or "buffs"."""
    match = (re.search(r"\b(?:place|apply)\s+(\d+)\b", text, re.I)
             or re.search(r"(\d+)\D*?\b(?:de)?buffs?\b", text, re.I))
    return int(match.group(1)) if match else None


def _one_time_journal(text: str, area: str | None, region: str | None, status: Status, kinds: tuple[str, ...],
                      side: str, needed: int, ctx: _Context) -> tuple[dict[str, Any], int] | None:
    """The journal battle at the quest's place (stage floor and up, base difficulty; a win when the quest says to
    kill) where the team landed the most of the status, if that is at least the quest's count."""
    floor_match = re.search(r"(\d+)\+", text) if region else None
    floor = int(floor_match.group(1)) if floor_match else None
    kill = re.search(r"\bkill him\b", text, re.I) is not None
    best: tuple[dict[str, Any], int] | None = None
    for b in ctx.battles:
        if b.get("source") != "journal" or not _fought_at(b, area, region, floor):
            continue
        if kill and b.get("result") != "win":
            continue
        placed = ctx.placed(b)
        if placed is None:
            continue
        count = _placed_count(placed, status, kinds, side, ctx)
        if count >= needed and (best is None or count > best[1]):
            best = (b, count)
    return best


def _one_time_team(status: Status, kinds: tuple[str, ...], area: str | None, region: str | None,
                   ctx: _Context) -> list[tuple[dict[str, Any], int]]:
    """The team that places the most of the status with one use of each skill: the team size of the place (the Hydra
    team size for Hydra, the region's slots, else DEFAULT_TEAM_SLOTS) from the built champions, missing slots filled
    with the next highest stars and level down to FALLBACK_STARS and FALLBACK_LEVEL."""
    hydra = ctx.hydra_slots if area == "Hydra" and isinstance(ctx.hydra_slots, int) else None
    slots = hydra or ctx.region_slots.get(region or "") or DEFAULT_TEAM_SLOTS
    ranked = sorted(ctx.champions, key=lambda c: (-(c.get("stars") or 0), -(c.get("level") or 0), c.get("name") or ""))
    built = [c for c in ranked if (c.get("stars") or 0) >= BUILT_STARS and (c.get("level") or 0) >= BUILT_LEVEL]
    pool = built
    if len(built) < slots:
        taken = {id(c) for c in built}
        fill = [c for c in ranked if id(c) not in taken
                and (c.get("stars") or 0) >= FALLBACK_STARS and (c.get("level") or 0) >= FALLBACK_LEVEL]
        pool = built + fill[:slots - len(built)]
    counted = [(c, _one_use_count(c, status, kinds, ctx)) for c in pool]
    counted.sort(key=lambda pair: -pair[1])
    return counted[:slots]


def _one_use_count(champion: dict[str, Any], status: Status, kinds: tuple[str, ...], ctx: _Context) -> int:
    """Statuses of the quest's kind one use of each of the champion's skills places: each status in an effect of the
    placing kinds counts once; a specific or listed status counts only matching names."""
    count = 0
    for skill_id in (ctx.types.get(champion.get("type_id")) or {}).get("skill_ids") or []:
        for effect in (ctx.skills.get(str(skill_id)) or {}).get("effects") or []:
            if effect.get("kind") not in kinds:
                continue
            count += sum(1 for s in effect.get("statuses") or [] if _status_fits(str(s.get("name", "")), status))
    return count


Status = str | tuple[str, ...]


def _listed_statuses(text: str, ctx: _Context) -> tuple[list[str], list[str]] | None:
    """Statuses a quest lists in parentheses after "debuffs" or "buffs" ("debuffs (mark, timebomb or
    DecreaseAccuracy50)"), resolved against the knowledge export's status names (case, spaces and underscores
    ignored). Returns (resolved export names, names that didn't resolve); None when the quest lists none."""
    match = re.search(r"\b(?:de)?buffs?\s*\(([^)]*)\)", text, re.I)
    if not match:
        return None
    listed = [name.strip() for name in re.split(r",|\bor\b|\band\b", match.group(1), flags=re.I) if name.strip()]
    if not listed:
        return None
    by_key = {re.sub(r"[\s_]", "", name).lower(): name for name in ctx.status_names}
    resolved = [by_key[re.sub(r"[\s_]", "", name).lower()] for name in listed
                if re.sub(r"[\s_]", "", name).lower() in by_key]
    missing = [name for name in listed if re.sub(r"[\s_]", "", name).lower() not in by_key]
    return resolved, missing


def _quest_status(text: str, ctx: _Context) -> Status | None:
    """The status a quest asks the team to place: the statuses it lists in parentheses (a tuple of export names, or
    "unknown" when one doesn't resolve), else a specific one (IncreaseSpeed, ...), else any debuff or any buff when
    the text only says "debuffs" or "buffs"; None when it names neither."""
    listed = _listed_statuses(text, ctx)
    if listed is not None:
        resolved, missing = listed
        return "unknown" if missing else tuple(resolved)
    specific = next((p for pattern, p in STATUS_PHRASES if re.search(pattern, text, re.I)), None)
    if specific:
        return specific
    return next((status for status, (pattern, _) in GENERIC_STATUSES.items() if re.search(pattern, text, re.I)),
                None)


def _status_label(status: Status) -> str:
    return " or ".join(status) if isinstance(status, tuple) else status


def _team_need(text: str, ctx: _Context) -> Status | None:
    """What a battle quest needs the team to do beyond fighting: a status (see _quest_status), "unknown" for other
    team actions Trogly can't check (turn meter, first turn, shields, returns), or None for plain fights."""
    status = _quest_status(text, ctx)
    if status:
        return status
    if re.match(r"(place|apply|increase|take|return|use|survive)\b", text, re.I):
        return "unknown"
    return None


def _status_check(text: str, ctx: _Context) -> tuple[str, str] | None:
    """Buff and debuff quests: owned champions whose skills place that status, from the knowledge export."""
    if ctx.knowledge is None and _quest_status(text, ctx) is not None:
        return "unknown", "no knowledge export to read champion skills"
    listed = _listed_statuses(text, ctx)
    if listed is not None and listed[1]:
        missing = listed[1]
        if not ctx.status_names:
            return "unknown", "the knowledge export has no status list, so Trogly can't tell which champions place them"
        return "unknown", (f"the quest lists {', '.join(missing)}, which "
                           f"{'is not a status name' if len(missing) == 1 else 'are not status names'} in the "
                           "knowledge export, so Trogly can't tell which champions place them")
    prefix = _quest_status(text, ctx)
    if prefix is None:
        return None
    if isinstance(prefix, str) and prefix not in GENERIC_STATUSES and not any(
            name.startswith(prefix) for name in ctx.status_names):
        return "unknown", f"the knowledge export has no {prefix} status"
    label = _status_label(prefix)
    owners = [c for c in ctx.champions if _places_status(c, prefix, ctx)]
    if not owners:
        return "no", f"no owned champion has a skill that places {label}"
    # Most built first, so the evidence names champions the player could field.
    owners.sort(key=lambda c: (-(c.get("stars") or 0), -(c.get("level") or 0), c.get("name") or ""))
    names = list(dict.fromkeys(f"{c.get('name')} ({c.get('stars')}* L{c.get('level')})" for c in owners))
    shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
    return "likely", (f"roster, not play: owned champions with a skill that places {label}: {shown}; whether "
                      "they are on the team you use there is not checked")


def _places_status(champion: dict[str, Any], prefix: Status, ctx: _Context) -> bool:
    """Whether one of the champion's skills places the status: one of a quest's listed status names, a status name
    prefix, or for "any debuff" and "any buff" an effect of the kinds that apply one."""
    champion_type = ctx.types.get(champion.get("type_id"))
    generic_kinds = GENERIC_STATUSES[prefix][1] if isinstance(prefix, str) and prefix in GENERIC_STATUSES else None
    for skill_id in (champion_type or {}).get("skill_ids") or []:
        for effect in (ctx.skills.get(str(skill_id)) or {}).get("effects") or []:
            names = [str(s.get("name", "")) for s in effect.get("statuses") or []]
            if isinstance(prefix, tuple):
                if any(name in prefix for name in names):
                    return True
            elif generic_kinds is not None:
                if effect.get("kind") in generic_kinds:
                    return True
            elif any(name.startswith(prefix) for name in names):
                return True
    return False


# Champions


def _hero(text: str, entry: dict[str, Any], ctx: _Context):
    required = entry.get("required") if isinstance(entry.get("required"), int) else 1
    rank = re.search(rf"rank up (?:(\d+) )?({RARITY_PATTERN})(\+)?.*?\bto (\d)\*", text, re.I)
    if rank:
        return _rank_up(rank, required, ctx)
    skill = re.search(rf"fully skill up all skills for (\d+) ({RARITY_PATTERN})\b", text, re.I)
    if skill:
        return _skill_up(skill.group(2), int(skill.group(1)), ctx)
    summon = re.search(r"summon (\d+) .*?from (\w+) shard", text, re.I)
    if summon:
        return _summon(summon.group(2).title(), int(summon.group(1)), ctx)
    if re.search(r"\bcollect \d+\b", text, re.I):
        return _collect(ctx)
    return [], [], False, []


def _rarity_matches(rarity: int, name: str, plus: bool) -> bool:
    wanted = RARITY_BY_NAME[name.lower()]
    return rarity >= wanted if plus else rarity == wanted


def _rank_up(match: re.Match, required: int, ctx: _Context):
    count = int(match.group(1)) if match.group(1) else required
    rarity, plus, stars = match.group(2), bool(match.group(3)), int(match.group(4))
    pool = ctx.champions
    wanted = f"{rarity}{'+' if plus else ''}"
    faction = _faction_named(match.string)
    if faction:
        pool = _faction_members(faction, ctx)
        if pool is None:
            why = ("no knowledge export to read champion factions" if ctx.knowledge is None else
                   f"the knowledge export has no faction called {faction}")
            return [_item("champions eaten as rank-up food", None, None,
                          "how many champions a rank-up eats is not in the tool data")], [("unknown", why)], False, []
        wanted = f"{wanted} {faction}"
    ready = [c for c in pool if c.get("stars") == stars - 1 and _rarity_matches(c.get("rarity", 0), rarity, plus)]
    fodder = sum(1 for c in ctx.champions if c.get("stars") == stars - 1 and not c.get("locked"))
    if len(ready) >= count:
        check = ("likely", f"roster: {len(ready)} {wanted} champions at {stars - 1} stars ready to rank up "
                           f"(needs {count}); rank-up food is not checked")
    elif faction and any(c.get("stars") == stars - 1 and _rarity_matches(c.get("rarity", 0), rarity, plus)
                         for c in _untyped(ctx.champions, ctx)):
        check = ("unknown", f"roster: {len(ready)} {wanted} champions at {stars - 1} stars, needs {count}; some "
                            f"{rarity} champions at {stars - 1} stars are missing from the knowledge export, so "
                            "their faction is unknown")
    else:
        check = ("no", f"roster: only {len(ready)} {wanted} champions at {stars - 1} stars, needs {count}")
    item = _item("champions eaten as rank-up food", None, None,
                 "how many champions a rank-up eats is not in the tool data",
                 note=f"{fodder} unlocked champions at {stars - 1} stars could serve")
    return [item], [check], False, []


def _skill_up(rarity: str, count: int, ctx: _Context):
    tome = f"{rarity.title()} skill tomes"
    if ctx.knowledge is None:
        return ([_item(tome, None, None, "no knowledge export to read skill levels")],
                [("unknown", "no knowledge export to read skill levels")], False, [])
    missing = sorted(m for m in (_missing_skill_levels(c, ctx) for c in ctx.champions
                                 if c.get("rarity") == RARITY_BY_NAME[rarity.lower()]) if m)
    if len(missing) < count:
        check = ("no", f"roster: {len(missing)} {rarity} champions with skills left to level, needs {count}")
        return [_item(tome, None, None, "no champion to skill up")], [check], False, []
    item = _item(tome, None, None, "tomes per skill level and your tome stock are not in the tool data",
                 skill_levels_left=sum(missing[:count]),
                 note=f"skill levels left on your {count} closest {rarity} champion(s), from the knowledge export "
                      "(each skill's level bonuses)")
    return [item], [("likely", f"roster: {len(missing)} {rarity} champions with skills left to level; "
                               "tome stock is not in the account read")], False, []


def _missing_skill_levels(champion: dict[str, Any], ctx: _Context) -> int:
    """Skill levels left: each skill's maximum (1 + its level bonuses in the export) minus its current level."""
    champion_type = ctx.types.get(champion.get("type_id"))
    if not champion_type:
        return 0
    levels = champion.get("skill_levels") or {}
    missing = 0
    for skill_id in champion_type.get("skill_ids") or []:
        skill = ctx.skills.get(str(skill_id))
        if skill:
            missing += max(0, 1 + len(skill.get("level_bonuses") or []) - int(levels.get(str(skill_id), 1)))
    return missing


def _summon(shard: str, count: int, ctx: _Context):
    owned = ctx.shards.get(shard)
    item = {"resource": f"{shard} shards", "amount": None, "stock": owned, "share_of_stock": None,
            "covered_by_daily_play": False,
            "unknown_reason": (f"needs {count} qualifying summons; shards per summon and pull odds are not in "
                               "the tool data")}
    if not owned:
        return [item], [("no", f"account: no {shard} shards")], False, []
    if owned < count:
        return [item], [("unknown", f"account: {owned} {shard} shards, fewer than the {count} summons the goal "
                                    "counts")], False, []
    return [item], [("likely", f"account: {owned} {shard} shards for {count} summons (Trogly assumes one summon per "
                               "shard; how many pulls count for the goal is not in the tool data)")], False, []


def _collect(ctx: _Context):
    owned = {name: count for name, count in ctx.shards.items() if count}
    item = {"resource": "summon shards", "amount": None, "stock": owned or None, "share_of_stock": None,
            "covered_by_daily_play": False,
            "unknown_reason": "which shards and how many pulls it takes is not in the tool data"}
    # The quest names no shard type, and which shards give that rarity is not in the tool data.
    return [item], [("unknown", f"account: shards {owned or 'none'}; the quest names no shard type and the pull "
                                "odds are not in the tool data")], False, []


# Artifacts, forge, actions


def _artifact(text: str, entry: dict[str, Any], ctx: _Context):
    required = entry.get("required") if isinstance(entry.get("required"), int) else 1
    rank_match = re.search(r"(\d)\*\+", text)
    level_match = re.search(r"to level (\d+)", text, re.I)
    min_rank = int(rank_match.group(1)) if rank_match else 0
    level = int(level_match.group(1)) if level_match else None
    accessory = re.search(r"\baccessor", text, re.I) is not None
    slot_match = re.search(r"\b(Weapon|Helmet|Shield|Gloves|Chest|Boots|Ring|Amulet|Banner)\b", text, re.I)
    slot = SLOT_BY_QUEST_WORD.get(slot_match.group(1).title(), slot_match.group(1).title()) if slot_match else None
    set_names = {a.get("set_name") for a in ctx.artifacts if a.get("set_name")}
    wanted_set = next((name for name in sorted(set_names, key=len, reverse=True)
                       if re.search(rf"\b{re.escape(name)}\b", text, re.I)), None)
    candidates = [a for a in ctx.artifacts if (a.get("rank") or 0) >= min_rank
                  and (level is None or (a.get("level") or 0) < level)
                  and (not accessory or a.get("slot") in ACCESSORY_SLOTS)
                  and (slot is None or a.get("slot") == slot)
                  and (wanted_set is None or a.get("set_name") == wanted_set)]
    kind = " ".join(p for p in (wanted_set, slot_match.group(1).title() if slot_match else None) if p) or (
        "accessories" if accessory else "artifacts")
    if len(candidates) >= required:
        check = ("yes", f"account: {len(candidates)} {kind} at {min_rank}+ stars below level {level} "
                        f"(needs {required})")
    elif candidates:
        check = ("unlikely", f"account: only {len(candidates)} {kind} at {min_rank}+ stars below level {level}")
    else:
        check = ("no", f"account: no {kind} at {min_rank}+ stars below level {level}")
    item = _item("Silver", "Silver", None, "artifact upgrade prices are not in the tool data", ctx)
    return [item], [check], False, []


def _forge(text: str, entry: dict[str, Any], ctx: _Context):
    rarity_match = re.search(r"\b(Rare|Epic|Legendary)\b", text, re.I)
    suffix = FORGE_RARITY_SUFFIX.get(rarity_match.group(1).lower()) if rarity_match else None
    held = {key: count for key, count in ctx.resources.items()
            if key.startswith(FORGE_PREFIX) and (not suffix or key.endswith(suffix)) and count}
    items = [
        {"resource": "forge materials", "amount": None, "stock": held or None, "share_of_stock": None,
         "covered_by_daily_play": False, "unknown_reason": "forge recipes are not in the tool data"},
        _item("Silver", "Silver", None, "forge prices are not in the tool data", ctx),
    ]
    if held:
        return items, [("likely", f"account: holds {len(held)} kinds of {suffix or 'forge'} materials; "
                                  "recipes not checked")], False, []
    return items, [("unknown", f"account: no {suffix or ''} forge materials in the read")], False, []


def _action(text: str, entry: dict[str, Any], ctx: _Context):
    if re.search(r"silver from artifacts? selling", text, re.I):
        spare = sum(1 for a in ctx.artifacts if a.get("id") not in _equipped_ids(ctx))
        item = {"resource": "unequipped artifacts sold", "amount": None, "stock": spare, "share_of_stock": None,
                "covered_by_daily_play": False, "unknown_reason": "artifact sell prices are not in the tool data"}
        verdict = "likely" if spare else "no"
        return [item], [(verdict, f"account: {spare} unequipped artifacts to sell")], False, []
    if re.search(r"arena 3x3 shop", text, re.I):
        item = _item("Tag Arena shop currency", "Arena3X3ShopCurrency", None,
                     "shop prices are not in the tool data", ctx)
        stock = item["stock"]
        return [item], [("likely" if stock else "unknown", f"account: {stock or 0} Tag Arena shop currency")], False, []
    return [], [], False, []


def _equipped_ids(ctx: _Context) -> set[str]:
    return {artifact_id for c in ctx.champions for artifact_id in (c.get("equipped_artifact_ids") or {}).values()}


def _power_up(text: str, entry: dict[str, Any], ctx: _Context):
    item = _item("power-up items", None, None, "what a power-up item is and costs is not in the tool data")
    return [item], [], False, []


def _unsupported(text: str, entry: dict[str, Any], ctx: _Context):
    kind = entry.get("kind") or "unknown"
    item = _item(kind, None, None, f"Trogly can't price a {kind} goal from the tool data")
    return [item], [("unknown", f"Trogly has no check for {kind} goals")], False, []


# One run, many goals: what else a quest's actions count toward


SOURCE_LABELS = {"daily": "daily", "weekly": "weekly", "advanced_daily": "advanced daily", "event": "event",
                 "tournament": "tournament", "cvc": "CvC"}


def _activity(text: str, kind: str | None, entry: dict[str, Any], ctx: _Context) -> dict[str, Any] | None:
    """What doing the quest means (a battle place, or an upgrade, craft, rank-up, summon or sale), in the shape daily
    quests, events, CvC and other clan quests are matched against. None when Trogly can't place the quest."""
    filters = entry.get("filters") or {}
    if kind == "battle":
        region = filters.get("region")
        area = filters.get("area") or ctx.region_areas.get(region)
        if not region and not area:
            return None
        stage = re.search(r"(\d+)\+", text) if region else None
        activity: dict[str, Any] = {"type": "battle", "region": region, "areas": (area,) if area else None,
                                    "stage_min": int(stage.group(1)) if stage else None,
                                    "faction": _faction_named(text),
                                    "status": _team_need(text, ctx),
                                    "one_time": re.search(r"\bin one time\b", text, re.I) is not None}
        drops_rank = re.search(r"to get (\d)\*\+ artifacts", text, re.I)
        drops_rarity = re.search(rf"to get ({RARITY_PATTERN}) ", text, re.I)
        if drops_rank:
            activity["drops"] = {"rank": int(drops_rank.group(1))}
        elif drops_rarity:
            activity["drops"] = {"rarity": RARITY_BY_NAME[drops_rarity.group(1).lower()]}
        return activity
    if kind == "artifact" and re.search(r"\bupgrade\b", text, re.I):
        rank = re.search(r"(\d)\*\+", text)
        level = re.search(r"to level (\d+)", text, re.I)
        return {"type": "artifact_upgrade", "slots": _artifact_slots(text),
                "rank_min": int(rank.group(1)) if rank else None, "level": int(level.group(1)) if level else None}
    if kind == "forge":
        return {"type": "forge", "slots": _artifact_slots(text), "sets": _set_range(text)}
    if kind == "hero":
        return _hero_activity(text)
    if kind == "action":
        if re.search(r"silver from artifacts? selling", text, re.I):
            return {"type": "sell"}
        if re.search(r"arena 3x3 shop", text, re.I):
            return {"type": "shop", "shop": "Arena3X3"}
    return None


def _hero_activity(text: str) -> dict[str, Any] | None:
    rank = re.search(rf"rank up (?:\d+ )?({RARITY_PATTERN})(\+)?.*?\bto (\d)\*", text, re.I)
    if rank:
        return {"type": "rank_up", "stars": int(rank.group(3)), "rarity": RARITY_BY_NAME[rank.group(1).lower()],
                "plus": bool(rank.group(2))}
    skill = re.search(rf"skill up all skills for \d+ ({RARITY_PATTERN})\b", text, re.I)
    if skill:
        return {"type": "skill_up", "rarity": RARITY_BY_NAME[skill.group(1).lower()], "plus": False}
    summon = re.search(rf"summon \d+ (?:({RARITY_PATTERN})(\+)? )?.*?from (\w+) shard", text, re.I)
    if summon:
        return {"type": "summon", "shard": summon.group(3).title(),
                "rarity": RARITY_BY_NAME[summon.group(1).lower()] if summon.group(1) else None,
                "plus": bool(summon.group(2))}
    return None


def _artifact_slots(text: str) -> tuple[str, ...] | None:
    """The account-read slots a quest's artifact must be in; None when any slot will do."""
    match = re.search(r"\b(Weapon|Helmet|Shield|Gloves|Chest|Boots|Ring|Amulet|Banner)\b", text, re.I)
    if match:
        word = match.group(1).title()
        return (SLOT_BY_QUEST_WORD.get(word, word),)
    if re.search(r"\baccessor", text, re.I):
        return ACCESSORY_SLOTS
    return None


def _set_range(text: str) -> tuple[int, int] | None:
    """Forge set numbers named in quest text: Set#39-44, Set#37."""
    match = re.search(r"Set#(\d+)(?:-(\d+))?", text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2) or match.group(1))


def _ranges_meet(low_a: int | None, high_a: int | None, low_b: int | None, high_b: int | None) -> bool:
    lows = [v for v in (low_a, low_b) if v is not None]
    highs = [v for v in (high_a, high_b) if v is not None]
    return not lows or not highs or max(lows) <= min(highs)


def _slots_meet(a: tuple[str, ...] | None, b: tuple[str, ...] | None) -> bool:
    return a is None or b is None or bool(set(a) & set(b))


def _sets_meet(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    return a is None or b is None or _ranges_meet(a[0], a[1], b[0], b[1])


def _rarity_fits(rarity: int | None, activity: dict[str, Any]) -> bool:
    """A counted champion rarity against the quest's: Rare+ takes Rare or better, Rare takes Rare only."""
    wanted = activity.get("rarity")
    if rarity is None or wanted is None:
        return True
    return rarity >= wanted if activity.get("plus") else rarity == wanted


def _drops_fit(counted: dict[str, int], drops: dict[str, int] | None) -> bool:
    """An event's counted artifact (rank or rarity) against the drop the quest asks for."""
    if not drops:
        return False
    for key in ("rank", "rarity"):
        if key in counted and key in drops:
            return counted[key] >= drops[key]
    return False


def _serves(spec: dict[str, Any], activity: dict[str, Any] | None) -> bool:
    """Whether what a daily quest, event rule or CvC group counts (spec) includes doing the clan quest (activity)."""
    if activity is None or spec.get("type") != activity["type"]:
        return False
    kind = activity["type"]
    if kind == "battle":
        if spec.get("region") or spec.get("areas"):
            if spec.get("region") and activity.get("region"):
                if spec["region"] != activity["region"]:
                    return False
            elif not (spec.get("areas") and activity.get("areas") and set(spec["areas"]) & set(activity["areas"])):
                return False
        if not _ranges_meet(spec.get("stage_min"), spec.get("stage_max"), activity.get("stage_min"), None):
            return False
        # A quest's stage floor ("Dragon 20+") counts normal stages; a rule for a harder dungeon mode (Hard) is
        # a different set of stages, so it doesn't meet that floor.
        if spec.get("mode") and spec["mode"] not in BASE_STAGE_DIFFICULTIES and activity.get("stage_min"):
            return False
        return _drops_fit(spec["drops"], activity.get("drops")) if "drops" in spec else True
    if kind == "artifact_upgrade":
        rank, level = spec.get("rank"), spec.get("level")
        if rank is not None and activity.get("rank_min") is not None and rank < activity["rank_min"]:
            return False
        if level is not None and activity.get("level") is not None and level > activity["level"]:
            return False
        return _slots_meet(spec.get("slots"), activity.get("slots"))
    if kind == "forge":
        return _slots_meet(spec.get("slots"), activity.get("slots")) and _sets_meet(spec.get("sets"),
                                                                                    activity.get("sets"))
    if kind == "rank_up":
        return spec.get("stars") in (None, activity.get("stars")) and _rarity_fits(spec.get("rarity"), activity)
    if kind == "summon":
        return spec.get("shard") in (None, activity.get("shard")) and _rarity_fits(spec.get("rarity"), activity)
    if kind == "skill_up":
        return _rarity_fits(spec.get("rarity"), activity)
    return spec.get("shop") == activity.get("shop")


def _shares(a: dict[str, Any] | None, b: dict[str, Any] | None, ctx: _Context) -> bool:
    """Whether one run (or one upgrade, craft, rank-up, summon or sale) surely counts for both clan quests."""
    link = _link(a, b, ctx)
    return link is not None and link[0] == "shared"


def _link(a: dict[str, Any] | None, b: dict[str, Any] | None, ctx: _Context) -> tuple[str, str] | None:
    """("shared", why) when one run counts for both clan quests; ("conditional", why) when it can only if a condition
    Trogly can't confirm holds (shown, but not counted when picking the set); None when they don't share.

    Battles share at the higher of their stage floors. Quests that each demand a different faction-only team never
    share; a faction-only team serves a buff or debuff quest only if an owned champion of that faction places that
    status; "in one time" quests share only conditionally."""
    if not _same_target(a, b):
        return None
    if a["type"] != "battle":
        return "shared", "the same action counts for both"
    floors = [f for f in (a.get("stage_min"), b.get("stage_min")) if f]
    at = f" at stage {max(floors)}+" if floors else ""
    factions = [f for f in (a.get("faction"), b.get("faction")) if f]
    if len({_faction_key(f) for f in factions}) > 1:
        return None
    if a.get("one_time") or b.get("one_time"):
        return "conditional", (f"runs{at} could serve both, but one needs all its debuffs placed in one battle; "
                               "whether that battle also serves the other is not checked")
    for team, other in ((a, b), (b, a)):
        faction, status = team.get("faction"), other.get("status")
        if not (faction and status):
            continue  # no faction-only team here, or the other quest only needs fights won
        if status == "unknown":
            return "conditional", (f"one run{at} serves both only if the {faction} team can also do what the other "
                                   "quest asks, which Trogly can't check")
        label = _status_label(status)
        members = _faction_members(faction, ctx)
        placers = sorted((c for c in members or [] if _places_status(c, status, ctx)),
                         key=lambda c: (-(c.get("stars") or 0), -(c.get("level") or 0), c.get("name") or ""))
        if not placers:
            why = ("the knowledge export doesn't list that faction" if members is None else
                   f"no {faction} champion you own has a skill that places {label}")
            return "conditional", f"one run{at} serves both only if the {faction} team places {label}: {why}"
        return "shared", (f"the same runs{at} count for both ({placers[0].get('name')} is a {faction} champion who "
                          f"places {label})")
    return "shared", f"the same runs{at} count for both"


def _same_target(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    """The same dungeon (open-ended "N+" stage ranges always meet), the same area, or the same non-battle action on a
    compatible target."""
    if a is None or b is None or a["type"] != b["type"] or a["type"] not in LINKED_TYPES:
        return False
    kind = a["type"]
    if kind == "battle":
        if a.get("region") or b.get("region"):
            return a.get("region") == b.get("region")
        return bool(a.get("areas")) and a.get("areas") == b.get("areas")
    if kind == "artifact_upgrade":
        return _slots_meet(a.get("slots"), b.get("slots"))
    if kind == "forge":
        return _slots_meet(a.get("slots"), b.get("slots")) and _sets_meet(a.get("sets"), b.get("sets"))
    if kind == "rank_up":
        return a.get("stars") == b.get("stars")
    if kind == "summon":
        return a.get("shard") == b.get("shard")
    return True


def _areas_of(region: str | None, ctx: _Context) -> tuple[str, ...] | None:
    area = ctx.region_areas.get(region)
    return (area,) if area else None


def _time_or_none(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return _parse_time(str(value))
    except ValueError:
        return None


def _bonus_sources(progress: dict[str, Any], ctx: _Context) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Open daily, weekly and advanced daily quests; events and tournaments running, or starting before the clan
    pool refreshes; running Clan vs Clan. Each with what it counts, in the shape of a clan quest's activity."""
    sources = []
    for quest in progress.get("quests") or []:
        if quest.get("group") not in ROUTINE_QUEST_GROUPS or quest.get("state") == "completed":
            continue
        deadline = _time_or_none(quest.get("deadline"))
        if deadline is not None and deadline <= ctx.now:
            continue
        specs = _routine_specs(quest, ctx)
        if specs:
            sources.append(({"source": quest["group"], "id": quest.get("quest_id") or quest.get("prototype_id"),
                             "name": quest.get("name"), "start": None, "end": quest.get("deadline"),
                             "status": quest.get("state")}, specs))
    refresh = _time_or_none(progress.get("clan_quests_refresh"))
    for event in progress.get("events") or []:
        kind = event.get("kind")
        if kind not in ("event", "tournament", "cvc"):
            continue
        window = _event_window(event, refresh, ctx.now)
        if window is None or (kind == "cvc" and window != "running"):
            continue
        specs = _cvc_specs(event, ctx) if kind == "cvc" else _event_specs(event, ctx)
        if specs:
            info = {"source": kind, "id": event.get("id"), "name": event.get("name"), "start": event.get("start"),
                    "end": event.get("end"), "status": window}
            condition = _name_condition(str(event.get("name") or ""))
            if condition:
                info["condition_unchecked"] = condition
            sources.append((info, specs))
    return sources


def _name_condition(name: str) -> str | None:
    """A tournament's team condition as its name states it ("... + Condition: Epics + 40 ST, 30-12-2026"). The
    rules don't carry it, so Trogly passes the text on without checking it."""
    if "Condition:" not in name:
        return None
    text = re.sub(r",\s*\d{2}-\d{2}-\d{4}\s*$", "", name.split("Condition:", 1)[1]).strip()
    return text or None


def _event_window(event: dict[str, Any], refresh: datetime | None, now: datetime) -> str | None:
    """running, upcoming (starts before the clan pool refreshes), or None (ended, or starts after the refresh)."""
    start, end = _time_or_none(event.get("start")), _time_or_none(event.get("end"))
    if start is None or end is None:
        return "running" if event.get("status") == "running" else None
    if start <= now < end:
        return "running"
    if now < start and (refresh is None or start < refresh):
        return "upcoming"
    return None


def _routine_specs(quest: dict[str, Any], ctx: _Context) -> list[dict[str, Any]]:
    name = str(quest.get("name") or "")
    label = f"{SOURCE_LABELS.get(quest.get('group'), quest.get('group'))} '{name}'"
    specs = []
    for entry in quest.get("progress") or []:
        filters = entry.get("filters") or {}
        counter = filters.get("counts")
        if counter:
            if counter not in COUNTER_ACTIVITIES:
                ctx.unmapped.add(f"{label} (counter {counter})")
                continue
            spec = dict(COUNTER_ACTIVITIES[counter])
            if str(filters.get("stars") or "").isdigit():
                spec["stars"] = int(filters["stars"])
            if str(filters.get("artifact_level") or "").isdigit():
                spec["level"] = int(filters["artifact_level"])
        elif filters.get("region"):
            spec = {"type": "battle", "region": filters["region"], "areas": _areas_of(filters["region"], ctx)}
        elif filters.get("area"):
            spec = {"type": "battle", "areas": (filters["area"],)}
        elif entry.get("kind") == "forge":
            spec = {"type": "forge", "slots": _artifact_slots(name), "sets": _set_range(name)}
        elif entry.get("kind") == "artifact" and re.search(r"\b(upgrade|enhance)\b", name, re.I):
            spec = {"type": "artifact_upgrade"}
        else:
            areas = tuple(area for area, pattern in AREA_TEXT_PATTERNS.items() if re.search(pattern, name, re.I))
            if not areas:
                ctx.unmapped.add(label)
                continue
            spec = {"type": "battle", "areas": areas}
        spec["how"] = label
        specs.append(spec)
    return specs


def _event_specs(event: dict[str, Any], ctx: _Context) -> list[dict[str, Any]]:
    specs = []
    for rule in event.get("rules") or []:
        action, when = rule.get("action"), rule.get("when") or {}
        kind = EVENT_ACTION_TYPES.get(action)
        if kind is None:
            ctx.unmapped.add(f"{event.get('kind')} action {action} ({event.get('name')})")
            continue
        spec: dict[str, Any] = {"type": kind, "how": _rule_text(action, when), "points": rule.get("points")}
        if kind == "battle":
            dungeon = when.get("dungeon") or {}
            artifact = when.get("artifact") or {}
            if action == "Artifact_Collect":
                rarity = RARITY_BY_NAME.get(str(artifact.get("rarity") or "").lower())
                drops = ({"rank": artifact["rank"]} if isinstance(artifact.get("rank"), int) else
                         {"rarity": rarity} if rarity else None)
                if drops is None:
                    ctx.unmapped.add(f"{event.get('kind')} action {action} without an artifact rank or rarity")
                    continue
                spec["drops"] = drops
            elif dungeon.get("region"):
                spec["region"] = dungeon["region"]
                spec["areas"] = _areas_of(dungeon["region"], ctx)
                spec["stage_min"] = dungeon.get("stage_min", dungeon.get("stage"))
                spec["stage_max"] = dungeon.get("stage_max", dungeon.get("stage"))
                spec["mode"] = dungeon.get("difficulty")
            elif action in EVENT_ACTION_AREAS:
                spec["areas"] = EVENT_ACTION_AREAS[action]
            else:
                ctx.unmapped.add(f"{event.get('kind')} action {action} without a dungeon ({event.get('name')})")
                continue
        elif kind == "artifact_upgrade":
            artifact = when.get("artifact") or {}
            spec["rank"], spec["level"] = artifact.get("rank"), artifact.get("level")
        else:
            rarity = (when.get("hero") or {}).get("rarity")
            spec["rarity"] = RARITY_BY_NAME.get(str(rarity).lower()) if rarity else None
        specs.append(spec)
    return specs


def _rule_text(action: str, when: dict[str, Any]) -> str:
    parts = [f"{key} {value}" for group in when.values() if isinstance(group, dict) for key, value in group.items()]
    return action + (f" ({', '.join(parts)})" if parts else "")


def _cvc_specs(event: dict[str, Any], ctx: _Context) -> list[dict[str, Any]]:
    specs = []
    for multiplier in event.get("cvc_multipliers") or []:
        group = multiplier.get("group")
        if group not in CVC_GROUP_ACTIVITIES:
            ctx.unmapped.add(f"CvC group {group} ({event.get('name')})")
            continue
        specs.append({**CVC_GROUP_ACTIVITIES[group], "how": f"CvC group {group} x{multiplier.get('multiplier')}"})
    return specs


def _add_bonuses(rows: list[dict[str, Any]], sources: list[tuple[dict[str, Any], list[dict[str, Any]]]],
                 ctx: _Context) -> None:
    """Each quest's bonuses: what else the same actions count toward. bonus_count counts daily, weekly and advanced
    daily quests, events, tournaments and CvC; other eligible clan quests sharing the runs are listed too, with
    status shared or conditional."""
    for row in rows:
        activity = row["activity"]
        bonuses = []
        for info, specs in sources:
            matching = [s for s in specs if _serves(s, activity)]
            if matching:
                bonuses.append({**info, "how": _best_rule(matching)})
        row["bonus_count"] = len(bonuses)
        for other in rows:
            link = _link(activity, other["activity"], ctx) if other is not row else None
            if link is not None:
                bonuses.append({"source": "clan quest", "id": other["prototype_id"], "name": other["name"],
                                "start": None, "end": None, "status": link[0], "how": link[1]})
        row["bonuses"] = bonuses
        if row["bonuses"]:
            labels = [_bonus_label(b) for b in row["bonuses"]]
            shown = ", ".join(labels[:4]) + (f" and {len(labels) - 4} more" if len(labels) > 4 else "")
            row["reason"] += f"; the same actions also count for: {shown}"


def _best_rule(matching: list[dict[str, Any]]) -> str:
    """The matching event rule worth the most points; when no matching rule has points, say so instead of guessing.
    Daily quests and CvC groups have no rule points, so their match is cited as is."""
    if "points" not in matching[0]:
        return matching[0]["how"]
    scored = [s for s in matching if isinstance(s.get("points"), (int, float)) and not isinstance(s["points"], bool)]
    best = max(scored, key=lambda s: s["points"], default=None)
    if best is None or best["points"] <= 0:
        return f"{matching[0]['how']}; points per run aren't in the rules"
    return f"{best['how']}: {best['points']} points"


def _bonus_label(bonus: dict[str, Any]) -> str:
    if bonus["source"] == "clan quest":
        prefix = "maybe " if bonus.get("status") == "conditional" else ""
        return f"{prefix}clan {bonus['id']} '{bonus['name']}'"
    start, end = (str(bonus.get("start") or "")[:10], str(bonus.get("end") or "")[:10])
    dates = f" ({start} to {end})" if start and end else f" (until {end})" if end else ""
    upcoming = ", starts later" if bonus.get("status") == "upcoming" else ""
    condition = (f", team condition not checked: {bonus['condition_unchecked']}"
                 if bonus.get("condition_unchecked") else "")
    return f"{SOURCE_LABELS.get(bonus['source'], bonus['source'])} '{bonus['name']}'{dates}{upcoming}{condition}"


def _choose_set(ranked: list[dict[str, Any]], picks: int, ctx: _Context) -> list[dict[str, Any]]:
    """The combination of `picks` quests, among the best SET_CANDIDATES single picks, with the most doable quests,
    then the fewest picks with an unknown battle count, then the fewest picks that spend stock (0 battles), as in the
    single-quest order, then the most reward per set battle (see _set_rate: shared
    runs count once, conditional pairs don't merge, running events and tournaments weigh in), then the lowest total
    cost class, then the most reward; ties go to the better single-quest ranks."""
    if picks <= 0 or not ranked:
        return []
    pool = ranked[:SET_CANDIDATES]
    if len(pool) <= picks:
        return list(pool)
    linked = {(i, j) for i, j in combinations(range(len(pool)), 2)
              if _shares(pool[i]["activity"], pool[j]["activity"], ctx)}

    def key(combo: tuple[int, ...]) -> tuple:
        members = [pool[i] for i in combo]
        groups = _groups(list(combo), lambda i, j: (min(i, j), max(i, j)) in linked)
        return (
            -sum(1 for m in members if m["feasibility"]["verdict"] in DOABLE),
            sum(1 for m in members if m["battles_needed"] is None),
            sum(1 for m in members if m["battles_needed"] == 0),  # stock picks stay behind battle picks
            -_set_rate([[pool[i] for i in group] for group in groups]),
            sum(m["cost_class"] for m in members),
            -sum(m["reward_value"] or 0 for m in members),
            combo,
        )

    return [pool[i] for i in min(combinations(range(len(pool)), picks), key=key)]


def _groups(items: list[Any], shares) -> list[list[Any]]:
    """Items in groups whose runs one battle surely serves for every member: an item joins the first group it shares
    with every member of (shares(a, b)), else starts its own. Not transitive: a Dwarves-only and a Barbarians-only
    quest at the same place never end up in one group through a plain quest there. Greedy, in the items' order."""
    groups: list[list[Any]] = []
    for item in items:
        home = next((g for g in groups if all(shares(item, other) for other in g)), None)
        if home is None:
            groups.append([item])
        else:
            home.append(item)
    return groups


def _set_rate(groups: list[list[dict[str, Any]]]) -> float:
    """Reward per set battle: the reward of the picks with a known battle count over the set's battles. A group of
    picks one run surely serves costs the most battles any of its picks needs, divided by 1 + EVENT_BATTLE_WEIGHT for
    each distinct running event or tournament on the group's runs. Non-battle and unknown-count picks add neither
    reward nor battles (unknown counts are counted separately, before this)."""
    reward, battles = 0.0, 0.0
    for group in groups:
        known = [m for m in group if m["battles_needed"]]
        if not known:
            continue
        running = {(b["source"], b["id"]) for m in group for b in m["bonuses"]
                   if b["source"] in WEIGHTED_SOURCES and b.get("status") == "running"}
        reward += sum(m["reward_value"] or 0 for m in known)
        battles += _effective_battles(max(m["battles_needed"] for m in known), len(running))
    return reward / battles if battles else 0.0


def _shared_groups(chosen: list[dict[str, Any]], ctx: _Context) -> list[list[dict[str, Any]]]:
    return _groups(chosen, lambda a, b: _shares(a["activity"], b["activity"], ctx))


def _total_battles(chosen: list[dict[str, Any]], ctx: _Context) -> tuple[int | None, str]:
    """Battles the set takes: picks that one run surely serves count once, at the most any of them needs; non-battle
    picks add none. When a battle pick's count is unknown, the total is the known part and the why names it."""
    if not chosen:
        return 0, "nothing is recommended"
    total, parts, unknown = 0, [], []
    for group in _shared_groups(chosen, ctx):
        known = [m for m in group if m["battles_needed"]]
        unknown += [m for m in group if m["battles_needed"] is None]
        if not known:
            continue
        most = max(m["battles_needed"] for m in known)
        total += most
        names = " + ".join(f"clan {m['prototype_id']}" for m in known)
        parts.append(f"{names} share runs, counted once: {most}" if len(known) > 1 else f"{names}: {most}")
    stock = [m for m in chosen if m["battles_needed"] == 0]
    if stock:
        parts.append(", ".join(f"clan {m['prototype_id']}" for m in stock) + ": 0 (not a battle goal)")
    why = "; ".join(parts) if parts else "no battle picks with a known count"
    if unknown:
        named = "; ".join(f"clan {m['prototype_id']} ({m['battles_needed_why']})" for m in unknown)
        return total, f"known part only, the battle count is unknown for {named}. Known: {why}"
    return total, why


def _preference_flags(row: dict[str, Any], chosen_ids: set[int], eligible: list[dict[str, Any]]) -> list[str]:
    """Where a recommended pick goes against the generic preferences the ranking applies (few battles, quests the
    roster clearly covers, stacking with running events and tournaments)."""
    flags = []
    needed = row["battles_needed"]
    verdict = row["feasibility"]["verdict"]

    def better(other: dict[str, Any]) -> bool:
        """A battle quest left out of the set that is at least as feasible and pays more per battle."""
        return (id(other) not in chosen_ids and other["battles_needed"]
                and _feasibility_bucket(other["feasibility"]["verdict"]) <= _feasibility_bucket(verdict)
                and (other["reward_per_battle"] or 0) > (row["reward_per_battle"] or 0))

    if needed is None:
        flags.append(f"few battles: its battle count is unknown ({row['battles_needed_why']})")
    elif needed > 1:
        one = next((r for r in eligible if r["battles_needed"] == 1 and better(r)), None)
        if one is not None:
            flags.append(f"few battles: it needs {needed} battles, while clan {one['prototype_id']} '{one['name']}' "
                         f"(not picked, feasibility {one['feasibility']['verdict']}) needs 1")
    if verdict not in DOABLE:
        flags.append(f"roster clearly covers it: feasibility is {verdict}, not yes or likely")
    if needed and not row["running_events"]:  # stock picks and unknown counts get no stacking flag
        other = next((r for r in eligible if r["running_events"] and better(r)), None)
        if other is not None:
            flags.append(f"stacking with running tournaments: no running event or tournament on its runs, while clan "
                         f"{other['prototype_id']} '{other['name']}' (not picked, feasibility "
                         f"{other['feasibility']['verdict']}) has one and pays more per battle")
    return flags


def _set_why(chosen: list[dict[str, Any]], ctx: _Context) -> list[str]:
    """One line per group of picks that the same runs surely serve: the runs (at the highest stage floor among them),
    then every goal they count for; then one line per pair of picks that share runs only conditionally."""
    groups = _shared_groups(chosen, ctx)
    order = {id(row): position for position, row in enumerate(chosen)}
    lines = []
    for group in sorted(groups, key=lambda g: min(order[id(r)] for r in g)):
        group.sort(key=lambda r: order[id(r)])
        parts = [f"clan {r['prototype_id']}" for r in group]
        seen: set[tuple] = set()
        for row in group:
            for bonus in row["bonuses"]:
                key = (bonus["source"], bonus["id"])
                if bonus["source"] != "clan quest" and key not in seen:
                    seen.add(key)
                    parts.append(_bonus_label(bonus))
        lines.append(f"{_group_label(group, ctx)}: " + " + ".join(parts))
    for first, second in combinations(chosen, 2):
        link = _link(first["activity"], second["activity"], ctx)
        if link is not None and link[0] == "conditional":
            lines.append(f"Maybe shared: clan {first['prototype_id']} + clan {second['prototype_id']}: {link[1]}")
    return lines


def _group_label(group: list[dict[str, Any]], ctx: _Context) -> str:
    activity = group[0]["activity"]
    if activity is None:
        return f"'{group[0]['name']}'"
    kind = activity["type"]
    if kind == "battle":
        minimums = [r["activity"].get("stage_min") for r in group if r["activity"].get("stage_min")]
        stage = f" {max(minimums)}+" if minimums else ""
        region = activity.get("region")
        if region:
            name = ctx.region_names.get(region)
            return f"{name} ({region}){stage} runs" if name and name != region else f"{region}{stage} runs"
        return f"{(activity.get('areas') or ('?',))[0]} battles"
    if kind == "artifact_upgrade":
        slots = {s for r in group for s in (r["activity"].get("slots") or ())}
        return "Artifact upgrades" + (f" ({', '.join(sorted(slots))})" if slots else "")
    return {"forge": "Forge crafts", "rank_up": f"Rank-ups to {activity.get('stars')}*",
            "summon": f"Summons from {activity.get('shard')} shards", "skill_up": "Skill-ups",
            "sell": "Artifact sales", "shop": "Arena 3x3 shop purchases"}.get(kind, kind)


def _place(activity: dict[str, Any] | None, ctx: _Context) -> dict[str, Any] | None:
    """Where a battle quest is fought, with the knowledge export's region name and the CvC group Trogly maps it to."""
    if not activity or activity["type"] != "battle":
        return None
    region, areas = activity.get("region"), activity.get("areas") or ()
    cvc = next((group for group, spec in CVC_GROUP_ACTIVITIES.items() if region and spec.get("region") == region),
               None) or next((group for group, spec in CVC_GROUP_ACTIVITIES.items()
                              if spec["type"] == "battle" and not spec.get("region")
                              and set(spec.get("areas") or ()) & set(areas)), None)
    return {"area": areas[0] if areas else None, "region": region, "region_name": ctx.region_names.get(region),
            "cvc_group": cvc}
