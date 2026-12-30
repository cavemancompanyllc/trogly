"""Skill tome advice: which champion skills should get skill tomes, whether now is a good time to spend them, and
what it takes to fully book champions the player is looking at for a boss.

Plain Python (stdlib only), read-only toward every input. Inputs, all under the instance root (`TROGLY_HOME`, else the
current directory):

- `data/state/trogly-state.json`: champions with their skill levels; `account.items` holds tome stock when the Agent
  writes it. Without it, stock is unknown (None), never 0.
- `data/knowledge/knowledge.json`: each skill's book bonuses (`level_bonuses`, in level order from level 2), and the
  game's regions and stages (to name stages from battles).
- `data/trogly.db` (optional): saved teams, recorded battles and the player's open goals.
- `data/state/progress.json` (optional): events, tournaments and Clan vs Clan that pay for skill level-ups.

RAID rules used here: one tome of the champion's own rarity buys one skill level (Rare tomes for Rare champions, Epic
for Epic, and so on); Common and Uncommon champions level skills with copies of themselves, not tomes, so they are
left out. A skill with N book bonuses tops out at level N + 1.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from trogly_db import db_path
from trogly_state import (
    RARITY_NAMES,
    REFRESH_TIMEOUT_SECONDS,
    AccountState,
    TroglyError,
    _agent_command,
    _parse_time,
    _require_agent,
    instance_home,
    rarity_name,
)

PROGRESS_RELATIVE_PATH = Path("data") / "state" / "progress.json"
KNOWLEDGE_RELATIVE_PATH = Path("data") / "knowledge" / "knowledge.json"

# Rarity number (state file) -> the tome item that levels its skills (the game's BlackMarketItem names).
TOME_BY_RARITY = {
    3: "SkillUpgradeItemRare",
    4: "SkillUpgradeItemEpic",
    5: "SkillUpgradeItemLegendary",
    6: "SkillUpgradeItemMythical",
}
# The same tomes by BlackMarketItem id, as event rules name them (RaidBlackMarketItemNames.cs).
TOME_ITEM_IDS = {5001: 3, 5002: 4, 5003: 5, 5004: 6}
RARITY_BY_NAME = {rarity_name(number).lower(): number for number in TOME_BY_RARITY}
# Every rarity by name, Common and Uncommon included: event rules can name those too, and they pay no tome rarity.
ANY_RARITY_BY_NAME = {name.lower(): number for number, name in RARITY_NAMES.items()}

MAX_LEVEL = 60
MAX_STARS = 6

# Trogly's weights, not game data: what one book is worth by the bonus it unlocks.
BONUS_VALUE = {"Cooldown": 10.0, "EffectChance": 6.0, "IgnoreResistance": 5.0, "Damage": 3.0, "Heal": 3.0,
               "Shield": 3.0}
UNKNOWN_BONUS_VALUE = 2.0
COMPLETES_SKILL_BONUS = 3.0
FINISHES_COOLDOWN_BONUS = 2.0
BONUS_TEXT = {"Cooldown": "cooldown", "EffectChance": "buff/debuff chance", "IgnoreResistance": "ignore RES",
              "Damage": "damage", "Heal": "heal", "Shield": "shield"}

# Trogly's weights, not game data: how much a champion matters.
LOCKED_WEIGHT = 0.5
LEVEL_60_WEIGHT = 0.5
SIX_STAR_WEIGHT = 0.5
TEAM_WEIGHT_EACH, TEAM_WEIGHT_CAP = 0.25, 1.0
BATTLE_WEIGHT_EACH, BATTLE_WEIGHT_CAP = 0.1, 1.0
RECENT_BATTLE_DAYS = 30

# Trogly's rule, not game data: an encounter is stuck after this many recent losses with no win since the last one.
STUCK_MIN_LOSSES = 2

# Trogly mapping, not game data: places a goal or a battle can name. `keywords` are regexes matched against goal and
# focus text (lower case); `regions` and `areas` are the knowledge export's region codes and area names, for battles
# on a known stage; `encounters` are trogly.db encounter keys, exact or (ending in ":") a prefix. Iron Twins, Sand
# Devil and Phantom Shogun are the player-facing names Trogly gives the ascension dungeons.
PLACES: tuple[dict[str, Any], ...] = (
    {"place": "Doom Tower", "keywords": (r"doom ?tower",), "areas": ("DoomTower",)},
    {"place": "Classic Arena", "keywords": (r"classic arena",), "areas": ("Arena",), "encounters": ("arena:classic",)},
    {"place": "Tag Arena", "keywords": (r"tag (?:team )?arena", r"3v3 arena"), "areas": ("Arena3X3",),
     "encounters": ("arena:tag",)},
    {"place": "Live Arena", "keywords": (r"live arena",), "areas": ("LiveArena",), "encounters": ("arena:live",)},
    {"place": "Clan Boss", "keywords": (r"clan boss", r"demon lord"), "areas": ("AllianceBoss",),
     "encounters": ("clan_boss:", "general:clan_boss")},
    {"place": "Hydra", "keywords": (r"hydra",), "areas": ("Hydra",), "encounters": ("hydra:", "general:hydra")},
    {"place": "Chimera", "keywords": (r"chimera",), "areas": ("Chimera",),
     "encounters": ("chimera:", "general:chimera")},
    {"place": "Cursed City", "keywords": (r"cursed city",), "areas": ("CursedCity",)},
    {"place": "Campaign", "keywords": (r"campaign", r"\bstory\b"), "areas": ("Story",)},
    {"place": "Dragon", "keywords": (r"dragon",), "regions": ("DragonsLair",)},
    {"place": "Spider", "keywords": (r"spider",), "regions": ("SpiderCave",)},
    {"place": "Fire Knight", "keywords": (r"fire knight", r"fire golem"), "regions": ("FireGolemCave",)},
    {"place": "Ice Golem", "keywords": (r"ice golem",), "regions": ("IceGolemCave",)},
    {"place": "Minotaur", "keywords": (r"minotaur",), "regions": ("MinotaurCave",)},
    {"place": "Iron Twins", "keywords": (r"iron twins",),
     "regions": ("VoidDoubleAscendDungeon", "SpiritDoubleAscendDungeon", "MagicDoubleAscendDungeon",
                 "ForceDoubleAscendDungeon")},
    {"place": "Sand Devil", "keywords": (r"sand devil",), "regions": ("ArtifactAscendDungeon",)},
    {"place": "Phantom Shogun", "keywords": (r"shogun",), "regions": ("AccessoryAscendDungeon",)},
    {"place": "Faction Wars", "keywords": (r"faction wars?", r"faction crypts?"), "areas": ("Fractions",)},
    {"place": "Potion Keeps", "keywords": (r"potion keeps?", r"\b(?:void|spirit|magic|force|arcane) keeps?\b"),
     "regions": ("VoidKeep", "SpiritKeep", "MagicKeep", "ForceKeep", "ArcaneKeep")},
    {"place": "Foggy Forest", "keywords": (r"foggy forest",), "areas": ("FoggyForest",)},
)
GOAL_TEXT_FIELDS = ("title", "target", "notes")
# Player-versus-player places: a lost arena fight is another player's team, not a boss to get past, so never stuck.
PVP_PLACES = ("Classic Arena", "Tag Arena", "Live Arena")
# The knowledge export's difficulty key for regions without difficulties (arenas, Doom Tower rotations, ...).
NO_DIFFICULTY = "None"
UNNAMED_EVENT = "an unnamed event"
CONFIG_FIX = ("so Trogly can't find the Agent; using the last saved reads. Delete data/config.json, then call "
              "set_agent_path.")
CONFIG_NOT_JSON = f"data/config.json isn't valid JSON, {CONFIG_FIX}"
CONFIG_NOT_VALID = f"data/config.json isn't a valid Trogly config, {CONFIG_FIX}"
AGENT_FILE = "Trogly.Agent.exe"

# What a progress event pays for: the game's GlobalEventAction name for a skill level-up.
SKILL_UP_ACTION = "Hero_SkillLevelUp"
# Trogly mapping, not game data: the Clan vs Clan activity group assumed to cover champion skill-ups.
CVC_SKILL_GROUPS = ("Hero",)
EVENT_KINDS = ("event", "tournament", "cvc")
STALE_PROGRESS_HOURS = 24

DEFAULT_LIMIT = 15
MAX_LIMIT = 200

NO_EVENT_REASON = ("Nothing known pays for skill-ups; hold for the next skill-up tournament unless a book unlocks "
                   "content now.")
REFRESH_HINT = "run skill_book_plan with refresh on, with RAID open"
NO_PROGRESS_REASON = f"No event read saved, so timing is unknown: {REFRESH_HINT}."
CVC_ASSUMPTION = "Trogly assumes that group counts skill-ups; the game doesn't say so."
CONSIDERED_RULE = (f"recommendations and tomes needed count Rare or better champions not in storage that are in a "
                   f"saved team, fought in the last {RECENT_BATTLE_DAYS} days, or are locked at level {MAX_LEVEL}; "
                   "later lists the other Rare or better champions not in storage. Common and Uncommon champions are "
                   "skipped: they don't use tomes.")
SCORING = ("Book value: cooldown 10, buff/debuff chance 6, ignore RES 5, damage/heal/shield 3; +3 when the book maxes "
           "the skill, +2 when it is the skill's last cooldown cut. Times champion weight: 1, +0.5 locked, +0.5 level "
           "60, +0.5 six stars, +0.25 per saved team (max 1), +0.1 per recent battle (max 1). Trogly's weights, not "
           "game data.")
FOCUS_RULE = ("Focus rows: champions whose full booking the owned tomes cover come first, then fewest investments "
              "(each star rank-up to 6, levelling to 60, and booking count one each), then fewest tomes.")
STUCK_RULE = (f"stuck: an encounter with at least {STUCK_MIN_LOSSES} recorded losses in the last {RECENT_BATTLE_DAYS} "
              "days and no win after the latest loss; arena fights (other players' teams) are left out. priority is "
              "the 0-based index of the matching open goal in priorities (0 = the main focus, goal #1), or null.")


def error_text(error: BaseException) -> str:
    """An error's message without trailing full stops, to sit inside parentheses mid-sentence."""
    return str(error).rstrip(". ")


def agent_path_warning(agent_path: str) -> str | None:
    """A warning when the saved Agent path points to a folder instead of the Agent program, else None."""
    if agent_path and Path(agent_path).is_dir():
        return (f"The saved Agent path points to a folder, not {AGENT_FILE}. Call set_agent_path with the full path "
                f"to {AGENT_FILE}; using the last saved reads.")
    return None


def progress_path(home: Path | None = None) -> Path:
    return (home or instance_home()) / PROGRESS_RELATIVE_PATH


def load_knowledge(home: Path | None = None) -> dict[str, Any] | None:
    """The knowledge export, or None when the player hasn't exported it (trogly-knowledge's refresh_knowledge)."""
    path = (home or instance_home()) / KNOWLEDGE_RELATIVE_PATH
    if not path.exists():
        return None
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def read_fresh_progress(agent_path: str, home: Path | None = None) -> list[str]:
    """Runs the Agent's `--read-progress` into the instance's progress file. Returns warnings.

    When the game can't be read and a saved progress file exists, that file stays and a warning says so; without a
    saved file the error is raised.
    """
    output = progress_path(home)
    try:
        agent = _require_agent(agent_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            completed = subprocess.run(
                [*_agent_command(agent), "--read-progress", str(output)],
                capture_output=True, text=True, timeout=REFRESH_TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise TroglyError(f"The Agent did not answer within {REFRESH_TIMEOUT_SECONDS} seconds.") from error
        except OSError as error:
            raise TroglyError(f"Could not start the Agent ({error_text(error)})") from error
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            tail = "\n".join((completed.stderr or completed.stdout or "").strip().splitlines()[-6:])
            message = f"The Agent returned something Trogly couldn't read. Is it up to date?\n{tail}"
            raise TroglyError(message) from error
        if isinstance(result, dict) and "error" in result:
            raise TroglyError(result["error"])
        if completed.returncode != 0:
            raise TroglyError(f"The Agent stopped with exit code {completed.returncode} while reading events.")
    except TroglyError as error:
        if not output.exists():
            raise
        return [f"Could not read the game now ({error_text(error)}). Using the last saved event read."]
    return []


def refresh_reads(load_agent_path: Callable[[], str], refresh_account: Callable[[str], Any]) -> list[str]:
    """Reads the account and this week's events from the game before advising. Every failure becomes a warning; the
    advice then comes from the last saved reads."""
    try:
        agent_path = load_agent_path()
    except ValueError:
        return [CONFIG_NOT_JSON]
    except (AttributeError, TypeError):
        return [CONFIG_NOT_VALID]
    except (TroglyError, OSError) as error:
        return [f"Could not read the Agent location from data/config.json ({error_text(error)}). Using the last "
                "saved reads."]
    if not isinstance(agent_path, str):
        return [CONFIG_NOT_VALID]
    folder = agent_path_warning(agent_path)
    if folder:
        return [folder]
    warnings = []
    try:
        refresh_account(agent_path)
    except (TroglyError, OSError, ValueError) as error:
        warnings.append(f"Could not read the account now ({error_text(error)}). Using the last saved account read.")
    try:
        warnings.extend(read_fresh_progress(agent_path))
    except (TroglyError, OSError, ValueError) as error:
        warnings.append(f"Could not read events now ({error_text(error)}). Timing is unknown until a read works.")
    return warnings


def advise(home: Path | None = None, rarity: str | None = None, limit: int = DEFAULT_LIMIT,
           now: datetime | None = None, focus_champions: list[str] | None = None, focus_label: str | None = None,
           later_limit: int | None = None) -> dict[str, Any]:
    """Ranked skill-tome picks (in use now, and later), tome stock and need, timing, the player's priorities and
    stuck encounters, and, for focus champions, what it takes to fully book them."""
    home = home or instance_home()
    now = now or datetime.now(timezone.utc)
    wanted = _wanted_rarity(rarity)
    state = AccountState.load(home)
    knowledge = load_knowledge(home)
    if knowledge is None:
        raise TroglyError("No knowledge export yet. Run refresh_knowledge (trogly-knowledge) with RAID open.")
    skills = knowledge.get("skills") or {}
    reads = _read_db(home, now)
    rarities = [wanted] if wanted else list(TOME_BY_RARITY)
    copies = _copy_hints(state.champions)
    books = _rank_books(state, skills, reads["usage"], rarities, copies)
    priorities = _priorities(reads["goals"])
    stuck = _stuck(reads["battles"], now, _stage_index(knowledge), priorities)
    focus = _focus(state, skills, focus_champions or [], copies)
    stock = _stock(state, rarities)
    notes = reads["notes"] + _missing_skills_note(books["missing_skills"]) + focus["notes"]
    return {
        "stock": stock,
        "stock_note": None if any(v is not None for v in stock.values()) else
        "Tome stock unknown: the state file has no account.items yet. Refresh the account with an up-to-date Agent.",
        "tomes_needed": books["needed"],
        "considered_champions": books["considered"],
        "considered_rule": CONSIDERED_RULE,
        "notes": notes,
        "recommendations": books["recommendations"][:_clamp(limit)],
        "later": books["later"][:_clamp(limit if later_limit is None else later_limit)],
        "timing": _timing(home, now, wanted),
        "priorities": priorities,
        "stuck": stuck,
        "stuck_rule": STUCK_RULE,
        "focus": focus["rows"],
        "focus_totals": focus["totals"],
        "focus_rule": FOCUS_RULE,
        "focus_priority": _focus_priority(focus_label, priorities, stuck),
        "scoring": SCORING,
    }


def levels_left(level: int, bonuses: list[Any]) -> int:
    """Books a skill can still take: the skill tops out at one level per bonus, plus its base level 1."""
    return max(len(bonuses) + 1 - _skill_level(level), 0)


def tome_for(rarity: int) -> str | None:
    """The tome a champion of this rarity uses, or None for Common and Uncommon (they don't use tomes)."""
    return TOME_BY_RARITY.get(rarity)


def place_for_text(text: str | None) -> str | None:
    """The place (PLACES) the text names first, or None. Earliest match in the text wins; ties go to table order."""
    lowered = str(text or "").lower()
    best: tuple[int, int, str] | None = None
    for order, place in enumerate(PLACES):
        for keyword in place["keywords"]:
            match = re.search(keyword, lowered)
            if match and (best is None or (match.start(), order) < best[:2]):
                best = (match.start(), order, place["place"])
    return best[2] if best else None


def _wanted_rarity(rarity: str | None) -> int | None:
    if not rarity:
        return None
    number = RARITY_BY_NAME.get(rarity.strip().lower())
    if number is None:
        raise TroglyError(f"Unknown tome rarity '{rarity}'. Use Rare, Epic, Legendary or Mythical.")
    return number


def _clamp(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _stock(state: AccountState, rarities: list[int]) -> dict[str, int | None]:
    items = (state.raw.get("account") or {}).get("items")
    if not isinstance(items, dict):
        return {rarity_name(r): None for r in rarities}
    return {rarity_name(r): _whole(items.get(TOME_BY_RARITY[r])) for r in rarities}


def _missing_skills_note(missing: int) -> list[str]:
    if not missing:
        return []
    return [f"{missing} champion skill{'s' if missing != 1 else ''} not in the knowledge export were skipped; run "
            "refresh_knowledge (trogly-knowledge) after a game update."]


# Ranking


def _rank_books(state: AccountState, skills: dict[str, Any], usage: dict[str, dict[str, int]],
                rarities: list[int], copies: dict[str, str | None]) -> dict[str, Any]:
    """Book rows for Rare+ champions not in storage: in use (recommendations) or not (later), best first."""
    recommendations: list[dict[str, Any]] = []
    later: list[dict[str, Any]] = []
    needed = {rarity_name(r): 0 for r in rarities}
    considered = missing = 0
    for champion in state.champions:
        number = champion.get("rarity")
        if number not in rarities or champion.get("in_storage"):
            continue
        used = usage.get(str(champion.get("id")), {"teams": 0, "battles": 0})
        weight, why = _champion_weight(champion, used)
        kept = _considered(champion, used)
        considered += kept
        for skill_id, level in (champion.get("skill_levels") or {}).items():
            skill = skills.get(str(skill_id))
            if skill is None:
                missing += 1
                continue
            bonuses = skill.get("level_bonuses") or []
            left = levels_left(level, bonuses)
            if left <= 0:
                continue
            if kept:
                needed[rarity_name(number)] += left
            row = _recommendation(champion, str(skill_id), skill, _skill_level(level), len(bonuses) + 1, weight, why)
            row["copy"] = copies.get(str(champion.get("id")))
            (recommendations if kept else later).append(row)
    for rows in (recommendations, later):
        rows.sort(key=lambda row: (-row["score"], row["champion"] or "", row["champion_id"], row["skill_id"]))
    return {"recommendations": recommendations, "later": later, "needed": needed, "considered": considered,
            "missing_skills": missing}


def _considered(champion: dict[str, Any], used: dict[str, int]) -> bool:
    """Whether a champion out of storage counts toward tomes needed: in use, or locked at max level."""
    if used["teams"] or used["battles"]:
        return True
    return bool(champion.get("locked")) and _whole(champion.get("level")) >= MAX_LEVEL


def _champion_weight(champion: dict[str, Any], used: dict[str, int]) -> tuple[float, list[str]]:
    weight, why = 1.0, []
    if champion.get("locked"):
        weight += LOCKED_WEIGHT
        why.append("locked")
    if _whole(champion.get("level")) >= MAX_LEVEL:
        weight += LEVEL_60_WEIGHT
        why.append(f"level {MAX_LEVEL}")
    if _whole(champion.get("stars")) >= MAX_STARS:
        weight += SIX_STAR_WEIGHT
        why.append(f"{MAX_STARS} stars")
    if used["teams"]:
        weight += min(used["teams"] * TEAM_WEIGHT_EACH, TEAM_WEIGHT_CAP)
        why.append(f"in {used['teams']} saved team{'s' if used['teams'] != 1 else ''}")
    if used["battles"]:
        weight += min(used["battles"] * BATTLE_WEIGHT_EACH, BATTLE_WEIGHT_CAP)
        why.append(f"{used['battles']} recent battle{'s' if used['battles'] != 1 else ''}")
    return weight, why


def _book_value(bonuses: list[dict[str, Any]], level: int) -> tuple[float, dict[str, Any], list[str]]:
    """The worth of the next book on a skill at this level, the bonus it unlocks, and why."""
    bonus = bonuses[level - 1]
    kind = str(bonus.get("type"))
    value = BONUS_VALUE.get(kind, UNKNOWN_BONUS_VALUE)
    why = [f"next book: {_bonus_text(bonus)}"]
    if level == len(bonuses):
        value += COMPLETES_SKILL_BONUS
        why.append("maxes the skill")
    if kind == "Cooldown" and not any(b.get("type") == "Cooldown" for b in bonuses[level:]):
        value += FINISHES_COOLDOWN_BONUS
        why.append("last cooldown cut")
    return value, bonus, why


def _bonus_text(bonus: dict[str, Any]) -> str:
    kind = str(bonus.get("type"))
    value = float(bonus.get("value") or 0)
    if kind == "Cooldown":
        return f"cooldown -{round(value):d}"
    return f"{BONUS_TEXT.get(kind, kind)} +{round(value * 100):d}%"


def _recommendation(champion: dict[str, Any], skill_id: str, skill: dict[str, Any], level: int, max_level: int,
                    weight: float, champion_why: list[str]) -> dict[str, Any]:
    bonuses = skill.get("level_bonuses") or []
    value, bonus, book_why = _book_value(bonuses, level)
    number = champion.get("rarity")
    return {
        "champion": champion.get("name"),
        "champion_id": str(champion.get("id")),
        "champion_level": _whole(champion.get("level")),
        "stars": _whole(champion.get("stars")),
        "rarity": rarity_name(number),
        "tome": tome_for(number),
        "skill_id": skill_id,
        "skill_name": skill.get("name") or None,
        "level": level,
        "max_level": max_level,
        "next_bonus": _bonus_text(bonus),
        "score": round(value * weight, 2),
        "reason": "; ".join(book_why + ([", ".join(champion_why)] if champion_why else [])),
    }


# trogly.db reads


def _read_db(home: Path, now: datetime) -> dict[str, Any]:
    """Champion usage, open goals and recent win/loss battles, read-only. What can't be read is empty, with a note."""
    reads: dict[str, Any] = {"usage": {}, "goals": [], "battles": [], "notes": []}
    path = db_path(home)
    if not path.exists():
        reads["notes"].append("No trogly.db yet: team and battle usage counted as 0, and there are no saved goals or "
                              "battles for priorities and stuck.")
        return reads
    since = (now - timedelta(days=RECENT_BATTLE_DAYS)).isoformat(timespec="seconds")
    queries = (
        ("teams", "saved team usage", "counted as 0",
         "SELECT champion_id, COUNT(DISTINCT team_id) FROM team_members GROUP BY champion_id", ()),
        ("battles", "battle usage", "counted as 0",
         "SELECT h.champion_id, COUNT(DISTINCT h.battle_id) FROM battle_heroes h JOIN battles b ON b.id = h.battle_id"
         " WHERE h.champion_id IS NOT NULL AND h.team = COALESCE(b.player_team, 1) AND b.started_at >= ?"
         " GROUP BY h.champion_id", (since,)),
        ("goals", "open goals", "priorities are empty",
         "SELECT id, title, target, notes FROM goals WHERE status = 'open' ORDER BY id", ()),
        ("results", "battle results", "stuck is empty",
         "SELECT encounter, stage_id, difficulty, result, started_at FROM battles", ()),
    )
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        reads["notes"].append(f"Could not open trogly.db ({error}): usage counted as 0; priorities and stuck empty.")
        return reads
    with closing(connection):
        for key, label, fallback, sql, params in queries:
            try:
                rows = connection.execute(sql, params).fetchall()
            except sqlite3.Error as error:
                reads["notes"].append(f"Could not read {label} from trogly.db ({error}): {fallback}.")
                continue
            _store_rows(reads, key, rows)
    return reads


def _store_rows(reads: dict[str, Any], key: str, rows: list[tuple[Any, ...]]) -> None:
    if key in ("teams", "battles"):
        for champion_id, count in rows:
            reads["usage"].setdefault(str(champion_id), {"teams": 0, "battles": 0})[key] = count
    elif key == "goals":
        reads["goals"] = [{"id": r[0], "title": r[1], "target": r[2], "notes": r[3]} for r in rows]
    else:
        reads["battles"] = [{"encounter": r[0], "stage_id": r[1], "difficulty": r[2], "result": r[3],
                             "started_at": r[4]} for r in rows]


# Priorities and stuck


def _priorities(goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Open goals in id order (the first is the main focus), each with the place its text names first."""
    return [{**goal, "priority": index, "encounter": _goal_place(goal)} for index, goal in enumerate(goals)]


def _goal_place(goal: dict[str, Any]) -> str | None:
    for field in GOAL_TEXT_FIELDS:
        place = place_for_text(goal.get(field))
        if place:
            return place
    return None


def _stage_index(knowledge: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Stage id -> region code and name, area, difficulty and stage number, from the knowledge export's regions."""
    index: dict[int, dict[str, Any]] = {}
    for region in _list(knowledge.get("regions")):
        if not isinstance(region, dict):
            continue
        for difficulty, stages in _dict(region.get("difficulties")).items():
            for stage in _list(stages):
                if isinstance(stage, dict) and isinstance(stage.get("id"), int):
                    index[stage["id"]] = {"region_code": region.get("code"), "region": region.get("name"),
                                          "area": region.get("area"),
                                          "difficulty": None if difficulty == NO_DIFFICULTY else difficulty,
                                          "number": stage.get("number")}
    return index


def _battle_place(encounter: str, stage: dict[str, Any] | None) -> str | None:
    """The place a battle was at: by its stage's region or area when known, else by its encounter key."""
    for place in PLACES:
        if stage and (stage.get("region_code") in place.get("regions", ())
                      or stage.get("area") in place.get("areas", ())):
            return place["place"]
    for place in PLACES:
        for key in place.get("encounters", ()):
            if encounter == key or (key.endswith(":") and encounter.startswith(key)):
                return place["place"]
    return None


def _stuck(battles: list[dict[str, Any]], now: datetime, stages: dict[int, dict[str, Any]],
           priorities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Encounters with repeated recent losses and no win since the latest one, priority encounters first."""
    since = now - timedelta(days=RECENT_BATTLE_DAYS)
    groups: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
    for battle in battles:
        when = _time(battle.get("started_at"))
        if when is not None and when >= since and battle.get("encounter"):
            groups.setdefault(str(battle["encounter"]), []).append((when, battle))
    rows = []
    for encounter, attempts in groups.items():
        attempts.sort(key=lambda pair: pair[0])
        losses = [pair for pair in attempts if pair[1].get("result") == "loss"]
        if len(losses) < STUCK_MIN_LOSSES:
            continue
        last_loss_at, last_loss = losses[-1]
        if any(when > last_loss_at and b.get("result") == "win" for when, b in attempts):
            continue
        row = _stuck_row(encounter, last_loss, len(losses), attempts[-1][0], stages, priorities)
        if row["place"] not in PVP_PLACES:
            rows.append(row)
    rows.sort(key=lambda row: row["last_attempt"], reverse=True)
    rows.sort(key=lambda row: (row["priority"] is None, row["priority"] or 0))
    return rows


def _stuck_row(encounter: str, last_loss: dict[str, Any], losses: int, last_attempt: datetime,
               stages: dict[int, dict[str, Any]], priorities: list[dict[str, Any]]) -> dict[str, Any]:
    stage_id = last_loss.get("stage_id")
    stage = stages.get(stage_id) if isinstance(stage_id, int) else None
    place = _battle_place(encounter, stage)
    priority = next((p["priority"] for p in priorities if place and p["encounter"] == place), None)
    return {
        "encounter": encounter,
        "stage_id": stage_id,
        "place": place,
        "stage": _stage_text(stage, last_loss.get("difficulty")),
        "losses": losses,
        "last_attempt": last_attempt.isoformat(timespec="seconds"),
        "priority": priority,
    }


def _stage_text(stage: dict[str, Any] | None, difficulty: Any) -> dict[str, Any] | None:
    """The stage for players (`label`: region, difficulty, stage number) and as the game names it (`internal_name`)."""
    if stage is None:
        return None
    internal = stage.get("region") or stage.get("region_code")
    level, number = difficulty or stage.get("difficulty"), stage.get("number")
    readable_level = str(level).replace("_", " ").title() if level else None
    label = [part for part in (_readable(internal), readable_level, None if number is None else f"stage {number}")
             if part]
    internal_name = [str(part) for part in (internal, level, number) if part not in (None, "")]
    return {"label": " ".join(label) or None, "internal_name": " ".join(internal_name) or None,
            "region": _readable(internal), "region_code": stage.get("region_code"), "area": stage.get("area"),
            "difficulty": level, "number": number}


def _readable(name: Any) -> str | None:
    """A region name for players: the export's name with run-together words split (FoggyForest -> Foggy Forest,
    CursedCityDistrict1 -> Cursed City District 1); display names such as Dragons Lair stay as they are."""
    if not name:
        return None
    return re.sub(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[0-9])(?=[A-Z])", " ", str(name))


# Focus


def _focus(state: AccountState, skills: dict[str, Any], names: list[str],
           copies: dict[str, str | None]) -> dict[str, Any]:
    """What it takes to fully book each named champion (best owned copy), easiest first, and the set's tome totals."""
    stock = _stock(state, list(TOME_BY_RARITY))
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for name in names:
        champion = _find_copy(state.champions, name)
        if champion is None:
            notes.append(f"Focus: no owned champion named or numbered '{name}'.")
            continue
        if str(champion.get("id")) in seen:
            continue
        seen.add(str(champion.get("id")))
        if tome_for(champion.get("rarity")) is None:
            notes.append(f"Focus: {champion.get('name')} is {rarity_name(champion.get('rarity'))}; Common and "
                         "Uncommon champions level skills with copies of themselves, not tomes.")
            continue
        row, missing = _focus_row(champion, skills, stock)
        row["copy"] = copies.get(row["champion_id"])
        rows.append(row)
        if missing:
            notes.append(f"Focus: {missing} of {champion.get('name')}'s skills are not in the knowledge export; run "
                         "refresh_knowledge (trogly-knowledge).")
    rows.sort(key=lambda row: (row["full_books_affordable_now"] is not True, row["investments"], row["total_tomes"],
                               str(row["champion"] or ""), row["champion_id"]))
    totals, total_notes = _focus_totals(rows)
    return {"rows": rows, "totals": totals, "notes": notes + total_notes}


def _focus_totals(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, int | None]], list[str]]:
    """Tomes the whole focus set needs per rarity against stock, with a note for each rarity it can't cover."""
    totals: dict[str, dict[str, int | None]] = {}
    for row in rows:
        entry = totals.setdefault(row["rarity"], {"needed": 0, "owned": row["tomes_owned"]})
        entry["needed"] = (entry["needed"] or 0) + row["total_tomes"]
    notes = [f"Focus set: booking all of them fully takes {entry['needed']} {rarity} tomes; you own {entry['owned']}."
             for rarity, entry in totals.items() if entry["owned"] is not None and entry["needed"] > entry["owned"]]
    for row in rows:
        entry = totals[row["rarity"]]
        row["set_affordable"] = None if entry["owned"] is None else entry["needed"] <= entry["owned"]
    return totals, notes


def _find_copy(champions: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """The champion with this id, else the best owned copy with this name (copy 1 by _copy_order)."""
    wanted = str(name).strip()
    by_id = [c for c in champions if str(c.get("id")) == wanted]
    copies = by_id or [c for c in champions if str(c.get("name") or "").lower() == wanted.lower()]
    if not copies:
        return None
    return min(copies, key=_copy_order)


def _focus_row(champion: dict[str, Any], skills: dict[str, Any],
               stock: dict[str, int | None]) -> tuple[dict[str, Any], int]:
    number = champion.get("rarity")
    skill_rows, missing = _focus_skills(champion, skills)
    total = sum(s["books_left"] for s in skill_rows)
    owned = stock.get(rarity_name(number))
    level, stars = _whole(champion.get("level")), _whole(champion.get("stars"))
    levels_to_go, stars_to_go = max(MAX_LEVEL - level, 0), max(MAX_STARS - stars, 0)
    row = {
        "champion": champion.get("name"),
        "champion_id": str(champion.get("id")),
        "rarity": rarity_name(number),
        "in_storage": bool(champion.get("in_storage")),
        "level": level,
        "levels_to_60": levels_to_go,
        "stars": stars,
        "stars_to_6": stars_to_go,
        "awakening_level": champion.get("awakening_level"),
        "tome": tome_for(number),
        "skills": skill_rows,
        "total_tomes": total,
        "tomes_owned": owned,
        "books_affordable_now": None if owned is None else min(owned, total),
        "full_books_affordable_now": None if owned is None else owned >= total,
        "investments": stars_to_go + (1 if levels_to_go else 0) + (1 if total else 0),
    }
    row["reason"] = _focus_reason(row)
    return row, missing


def _focus_skills(champion: dict[str, Any], skills: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    rows, missing = [], 0
    for skill_id, level in (champion.get("skill_levels") or {}).items():
        skill = skills.get(str(skill_id))
        if skill is None:
            missing += 1
            continue
        bonuses = skill.get("level_bonuses") or []
        taken = _skill_level(level) - 1
        rows.append({"skill_id": str(skill_id), "skill_name": skill.get("name") or None, "level": _skill_level(level),
                     "max_level": len(bonuses) + 1, "books_left": levels_left(level, bonuses),
                     "next_bonuses": [_bonus_text(b) for b in bonuses[taken:]]})
    return rows, missing


def _focus_reason(row: dict[str, Any]) -> str:
    """What it takes, in the player's words: rank-ups, levels, tomes, and what the player owns."""
    steps = []
    if row["stars_to_6"]:
        steps.append(f"rank up {row['stars']}→{MAX_STARS} stars")
    if row["levels_to_60"]:
        steps.append(f"level {row['level']}→{MAX_LEVEL}")
    if row["total_tomes"]:
        owned = row["tomes_owned"]
        have = "tome stock unknown" if owned is None else f"you own {owned}"
        steps.append(f"{row['total_tomes']} {row['rarity']} tome{'s' if row['total_tomes'] != 1 else ''} for full "
                     f"books; {have}")
    text = ", ".join(steps) if steps else f"already {MAX_STARS} stars, level {MAX_LEVEL} and fully booked"
    return f"{text} (in storage)" if row["in_storage"] else text


def _focus_priority(label: str | None, priorities: list[dict[str, Any]],
                    stuck: list[dict[str, Any]]) -> dict[str, Any] | None:
    """How the focus boss ranks against the player's open goals and stuck encounters."""
    if not label or not str(label).strip():
        return None
    place = place_for_text(label)
    text = str(label).strip().lower()
    goal = next((p for p in priorities if (p["encounter"] == place if place else _goal_mentions(p, text))), None)
    stuck_here = [s for s in stuck if (s["place"] == place if place else text in str(s["encounter"]).lower())]
    if goal is not None:
        main = " (the main focus)" if goal["priority"] == 0 else ""
        note = f"{label} matches open goal #{goal['priority'] + 1}{main}: {goal['title']}."
    elif any(s["priority"] is not None for s in stuck_here):
        tied = next(s["priority"] for s in stuck_here if s["priority"] is not None)
        note = f"{label} matches a stuck encounter tied to open goal #{tied + 1}."
    else:
        note = (f"{label} isn't among the open goals, so investing for it ranks below priority work"
                + (f", though it is stuck ({stuck_here[0]['losses']} recent losses)." if stuck_here else "."))
    return {"label": label, "place": place, "goal": goal, "stuck": stuck_here, "note": note}


def _goal_mentions(goal: dict[str, Any], text: str) -> bool:
    return any(text in str(goal.get(field) or "").lower() for field in GOAL_TEXT_FIELDS)


# Timing


def _timing(home: Path, now: datetime, wanted: int | None) -> dict[str, Any]:
    path = progress_path(home)
    if not path.exists():
        return {"verdict": "unknown", "reason": NO_PROGRESS_REASON, "events": []}
    try:
        with path.open(encoding="utf-8-sig") as handle:
            progress = json.load(handle)
        if not isinstance(progress, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as error:
        return {"verdict": "unknown",
                "reason": f"The saved event read could not be read ({error_text(error)}): {REFRESH_HINT}.",
                "events": []}
    stale = _is_stale(progress, now)
    events = _paying_events(progress, now, stale, wanted)
    verdict, reason = _verdict(events)
    if stale:
        read_at = progress.get("read_at")
        when = f"is from {read_at}" if read_at else "has no read time"
        reason += f" The progress read {when}; refresh it for current events ({REFRESH_HINT})."
    return {"verdict": verdict, "reason": reason, "events": events}


def _paying_events(progress: dict[str, Any], now: datetime, stale: bool, wanted: int | None) -> list[dict[str, Any]]:
    events = []
    for event in _list(progress.get("events")):
        if not isinstance(event, dict) or event.get("kind") not in EVENT_KINDS:
            continue
        window = _window(event, now, stale)
        if window is None:
            continue
        pays = _skill_up_pay(event, wanted)
        if pays is not None:
            events.append({"kind": event.get("kind"), "name": event.get("name") or UNNAMED_EVENT, "status": window,
                           "start": event.get("start"), "end": event.get("end"), **pays})
    return events


def _verdict(events: list[dict[str, Any]]) -> tuple[str, str]:
    running = [e for e in events if e["status"] == "running"]
    upcoming = [e for e in events if e["status"] == "upcoming"]
    if running:
        reason = f"Skill level-ups score now in: {', '.join(_pay_label(e) for e in running)}."
        if any(_cvc_only(e) for e in running):
            reason += f" {CVC_ASSUMPTION}"
        return "spend_now", reason
    if upcoming:
        first = min(upcoming, key=_start_order)
        when = f"starts {first['start']}" if _time(first.get("start")) else "is scheduled (start time unknown)"
        reason = f"Nothing live pays for skill-ups; {_pay_label(first)} {when}."
        return "hold", reason + (f" {CVC_ASSUMPTION}" if _cvc_only(first) else "")
    return "no_event", NO_EVENT_REASON


def _start_order(event: dict[str, Any]) -> tuple[bool, datetime]:
    """Earliest start first; events without a readable start sort last."""
    start = _time(event.get("start"))
    return start is None, start or datetime.max.replace(tzinfo=timezone.utc)


def _cvc_only(event: dict[str, Any]) -> bool:
    """Whether the event pays for skill-ups only through a CvC multiplier, with no event or tournament rule."""
    return "points_per_book" not in event and "note" not in event


def _pay_label(event: dict[str, Any]) -> str:
    """The event's name, plus the CvC groups when a CvC multiplier is all that pays for skill-ups."""
    if not _cvc_only(event):
        return str(event["name"])
    groups = ", ".join(f"{m['group']} group x{m['multiplier']}" for m in event["cvc_multipliers"])
    return f"{event['name']} (CvC {groups})"


def _window(event: dict[str, Any], now: datetime, stale: bool) -> str | None:
    """running or upcoming by the event's own start and end, so an old read doesn't keep ended events alive. An
    event without both times falls back to its saved status, but only from a fresh read."""
    start, end = _time(event.get("start")), _time(event.get("end"))
    if start is None or end is None:
        if stale:
            return None
        return event.get("status") if event.get("status") in ("running", "upcoming") else None
    if start <= now < end:
        return "running"
    if now < start:
        return "upcoming"
    return None


def _skill_up_pay(event: dict[str, Any], wanted: int | None) -> dict[str, Any] | None:
    """What the event pays for a skill level-up: points per tome rarity from its rules, or a CvC multiplier.
    None when it pays nothing for skill-ups (or nothing for the wanted rarity)."""
    points: dict[str, int] = {}
    any_rarity = False
    for rule in _list(event.get("rules")):
        if not isinstance(rule, dict) or rule.get("action") != SKILL_UP_ACTION or _int(rule.get("points")) <= 0:
            continue
        numbers = _rule_rarities(_dict(rule.get("when")))
        if numbers is None:
            any_rarity = True
            continue
        for number in sorted(numbers):
            if wanted is None or number == wanted:
                points[rarity_name(number)] = _int(rule.get("points"))
    cvc = [{"group": m.get("group"), "multiplier": m.get("multiplier")}
           for m in _list(event.get("cvc_multipliers")) if isinstance(m, dict) and m.get("group") in CVC_SKILL_GROUPS]
    if not points and not any_rarity and not cvc:
        return None
    pay: dict[str, Any] = {}
    if points:
        pay["points_per_book"] = points
    if any_rarity:
        pay["note"] = "a skill-up rule without a tome rarity: counts any rarity"
    if cvc:
        pay["cvc_multipliers"] = cvc
        pay["cvc_note"] = "Trogly assumes the CvC Hero group covers skill-ups"
    return pay


def _rule_rarities(when: dict[str, Any]) -> set[int] | None:
    """The tome rarities a skill-up rule's condition pays for, or None when it names no rarity (it pays any).

    A condition is one value or a list (the Agent's ConditionValue). The tome item id wins over the hero rarity. A
    condition that names only non-tome items or Common/Uncommon heroes pays no tome rarity: an empty set."""
    items = _values(_dict(when.get("black_market_item")).get("black_market_item_id"))
    item_ids = [v for v in items if isinstance(v, int) and not isinstance(v, bool)]
    if item_ids:
        return {TOME_ITEM_IDS[v] for v in item_ids if v in TOME_ITEM_IDS}
    heroes = _values(_dict(when.get("hero")).get("rarity"))
    named = [ANY_RARITY_BY_NAME[v.lower()] for v in heroes if isinstance(v, str) and v.lower() in ANY_RARITY_BY_NAME]
    if named:
        return {number for number in named if number in TOME_BY_RARITY}
    return None


def _values(value: Any) -> list[Any]:
    """A rule condition as a list: its values when it is a list, else the one value (none when missing)."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_stale(progress: dict[str, Any], now: datetime) -> bool:
    """A read older than a day, or without a read time, can't vouch for saved event statuses."""
    read_at = _time(progress.get("read_at"))
    return read_at is None or now - read_at > timedelta(hours=STALE_PROGRESS_HOURS)


def _list(value: Any) -> list[Any]:
    """A progress-file list, or empty when the field holds something else."""
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    """A progress-file object, or empty when the field holds something else."""
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int:
    """Rule points as a whole number; anything that isn't a number counts as 0 (and the rule is skipped)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _whole(value: Any) -> int:
    """A whole number from the state file: numbers and numeric strings ("3"); anything else counts as 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        return int(float(value)) if not isinstance(value, int) else value
    except (ValueError, OverflowError):
        return 0


def _skill_level(value: Any) -> int:
    """A skill level from the state file: a whole number, at least the base level 1 (non-numbers count as 1)."""
    return max(_whole(value), 1)


def _copy_order(champion: dict[str, Any]) -> tuple[int, int, int, int, str]:
    """Best copy first: most stars, then highest level, then the lowest id (numeric ids by number)."""
    champion_id = str(champion.get("id"))
    numeric = champion_id.isascii() and champion_id.isdigit()
    return (-_whole(champion.get("stars")), -_whole(champion.get("level")), 0 if numeric else 1,
            int(champion_id) if numeric else 0, champion_id)


def _copy_hints(champions: list[dict[str, Any]]) -> dict[str, str | None]:
    """For champions the player owns more than one copy of: which copy (best first), with its level and stars."""
    by_name: dict[str, list[dict[str, Any]]] = {}
    for champion in champions:
        name = str(champion.get("name") or "").lower()
        if name:
            by_name.setdefault(name, []).append(champion)
    hints: dict[str, str | None] = {}
    for copies in by_name.values():
        if len(copies) < 2:
            continue
        copies.sort(key=_copy_order)
        for number, champion in enumerate(copies, start=1):
            hints[str(champion.get("id"))] = (f"copy {number} of {len(copies)}, id {champion.get('id')}, level "
                                              f"{_whole(champion.get('level'))}, {_whole(champion.get('stars'))} stars")
    return hints


def _time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return _parse_time(str(value))
    except ValueError:
        return None
