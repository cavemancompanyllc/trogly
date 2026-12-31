"""Battle journal: imports the battles the Trogly Agent recorded into the ledger (`battles`, `battle_heroes`,
`battle_actions`).

The Agent writes each finished battle to `data/journal/` as a pair of files: `<name>.jsonl` (one line per turn) and
`<name>.actions.jsonl` (the sidecar: battle, hero, skill, action, dead, and end lines). Only complete pairs are
imported. A file that can't be read is reported and skipped; nothing from it is stored.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from trogly_state import CONFIG_RELATIVE_PATH, TroglyError, _load_config, instance_home

JOURNAL_RELATIVE_DIR = Path("data") / "journal"
ACTIONS_SUFFIX = ".actions.jsonl"
DEFAULT_KEEP_ACTIONS_DAYS = 90
HYDRA_DIFFICULTIES = ("normal", "hard", "brutal", "nightmare")
CHIMERA_DIFFICULTIES = ("easy", "normal", "hard", "brutal", "nightmare", "ultra_nightmare")
ARENA_KINDS = {4: "arena:tag", 6: "arena:live"}
RESULTS = ("win", "loss", "finished", "abandoned")

# Sidecar keys stored as columns on battle_actions; every other key goes to extra_json.
ACTION_COLUMN_KEYS = ("round", "turn", "hero", "producer", "target", "skill", "effect", "kind", "status",
                      "damage", "heal", "damage_taken")
ACTION_LINE_TYPES = ("action", "skill", "dead")


class _Malformed(Exception):
    """A journal file that can't be imported."""


# Config

def journal_enabled(home: Path | None = None) -> bool:
    value = _load_config(home).get("journal_enabled", True)
    return value if isinstance(value, bool) else True


def keep_actions_days(home: Path | None = None) -> int:
    value = _load_config(home).get("journal_keep_actions_days", DEFAULT_KEEP_ACTIONS_DAYS)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else DEFAULT_KEEP_ACTIONS_DAYS


def set_journal_enabled(enabled: bool, home: Path | None = None) -> dict[str, Any]:
    """Saves whether the Agent records battles (the Agent reads the same `journal_enabled` key)."""
    config = _load_config(home)
    config["journal_enabled"] = bool(enabled)
    path = (home or instance_home()) / CONFIG_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return {"journal_enabled": bool(enabled), "saved": True}


# Parsing

def _read_lines(path: Path) -> list[dict[str, Any]]:
    lines = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise _Malformed(f"can't read: {error}") from error
    except RecursionError as error:
        raise _Malformed("nested too deeply") from error
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except json.JSONDecodeError as error:
            raise _Malformed(f"line {number} is not JSON: {error.msg}") from error
        except RecursionError as error:
            raise _Malformed(f"line {number} is nested too deeply") from error
        if not isinstance(line, dict):
            raise _Malformed(f"line {number} is not a JSON object")
        lines.append(line)
    return lines


def _number(value: Any) -> float | int:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _iso(utc_ms: Any) -> str | None:
    if not isinstance(utc_ms, (int, float)) or isinstance(utc_ms, bool):
        return None
    try:
        return datetime.fromtimestamp(utc_ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _encounter(battle: dict[str, Any]) -> tuple[str, str | None]:
    """The encounter key and the difficulty name for a battle line."""
    hydra, chimera = battle.get("hydra_difficulty"), battle.get("chimera_difficulty")
    if hydra is not None:
        if isinstance(hydra, int) and 0 <= hydra < len(HYDRA_DIFFICULTIES):
            return f"hydra:{HYDRA_DIFFICULTIES[hydra]}", HYDRA_DIFFICULTIES[hydra]
        return "general:hydra", None
    if chimera is not None:
        if isinstance(chimera, int) and 0 <= chimera < len(CHIMERA_DIFFICULTIES):
            return f"chimera:{CHIMERA_DIFFICULTIES[chimera]}", CHIMERA_DIFFICULTIES[chimera]
        return "general:chimera", None
    if battle.get("alliance_boss_id") is not None:
        # The game's boss id doesn't say which difficulty it was, and "clan_boss:unknown" is not a valid encounter.
        return "general:clan_boss", None
    # Kinds seen on real battles; other kinds (classic arena among them) stay stage:<id> until someone confirms them.
    arena = ARENA_KINDS.get(battle.get("kind_id")) if isinstance(battle.get("kind_id"), int) else None
    if arena:
        return arena, None
    stage = battle.get("stage_id")
    if isinstance(stage, int) and not isinstance(stage, bool):
        return f"stage:{stage}", None
    return "general:unknown_stage", None


def parse_battle(turn_path: Path, actions_path: Path) -> dict[str, Any]:
    """Reads one journal pair into battle, hero, and action rows (no database access). Raises _Malformed."""
    sidecar = _read_lines(actions_path)
    turns = _read_lines(turn_path)
    battle = next((line for line in sidecar if line.get("type") == "battle"), None)
    if battle is None:
        raise _Malformed("the sidecar has no battle line")
    end = next((line for line in reversed(sidecar) if line.get("type") == "end"), None)

    heroes: dict[Any, dict[str, Any]] = {}
    for hero in battle.get("heroes") or []:
        _add_hero(heroes, hero, joined_turn=0)
    for line in sidecar:
        if line.get("type") == "hero":
            # Older recordings have no turn on the hero line; it is worked out from the turn file below.
            _add_hero(heroes, line, joined_turn=line.get("turn"), max_hp=line.get("max_hp"))

    # Starting speed and max HP come from the first turn line that shows each hero.
    first_seen: dict[Any, dict[str, Any]] = {}
    first_turn_of: dict[Any, Any] = {}
    dead_flags: dict[Any, list[tuple[Any, bool]]] = {}
    turns_by_hero: dict[Any, set[tuple[Any, Any]]] = {}
    for index, turn in enumerate(turns):
        for hero in turn.get("heroes") or []:
            if isinstance(hero, dict) and "id" in hero:
                first_seen.setdefault(hero["id"], hero)
                first_turn_of.setdefault(hero["id"], 0 if index == 0 else turn.get("turn") or 0)
                if "dead" in hero:
                    dead_flags.setdefault(hero["id"], []).append((turn.get("turn"), bool(hero["dead"])))
        if turn.get("active_id") is not None:
            turns_by_hero.setdefault(turn["active_id"], set()).add((turn.get("round"), turn.get("turn")))

    end_heroes = {h["id"]: h for h in (end or {}).get("heroes") or [] if isinstance(h, dict) and "id" in h}
    for hero_id, hero in heroes.items():
        seen, ended = first_seen.get(hero_id, {}), end_heroes.get(hero_id, {})
        hero["spd"] = seen.get("spd")
        hero["max_hp"] = _first_not_none(seen.get("max_hp"), hero.get("max_hp"), ended.get("max_hp"))
        if hero["joined_turn"] is None:
            hero["joined_turn"] = first_turn_of.get(hero_id, 0)
        hero["hp_end"] = ended.get("hp")
        hero["turns_taken"] = len(turns_by_hero.get(hero_id, ())) if turns else None
        hero.update(deaths=0, died_turn=None, damage_dealt=0, damage_taken=0, healing=0)

    team_of = {hero_id: hero["team"] for hero_id, hero in heroes.items()}
    dead_now: dict[Any, bool] = {}
    last_dead_turn: dict[Any, Any] = {}
    actions = []
    for seq, line in enumerate(sidecar):
        kind = line.get("type")
        if kind not in ACTION_LINE_TYPES:
            continue
        columns = {key: line.get(key) for key in ACTION_COLUMN_KEYS}
        extra = {key: value for key, value in line.items() if key != "type" and key not in ACTION_COLUMN_KEYS}
        actions.append({"seq": seq, "line": kind, **columns, "extra_json": json.dumps(extra) if extra else None})
        if kind == "dead" and line.get("hero") in heroes:
            hero_id = line["hero"]
            dead_now[hero_id] = bool(line.get("dead"))
            if line.get("dead"):
                heroes[hero_id]["deaths"] += 1
                last_dead_turn[hero_id] = line.get("turn")
        if kind != "action":
            continue
        producer, target, hero_id = line.get("producer"), line.get("target"), line.get("hero")
        if hero_id in heroes and hero_id == producer:
            heroes[hero_id]["healing"] += _number(line.get("heal"))
            if target in team_of and team_of[target] != team_of[hero_id]:
                heroes[hero_id]["damage_dealt"] += (
                    _number(line.get("damage")) + _number(line.get("cocoon_damage"))
                    + _number(line.get("digestion_damage"))
                )
        if hero_id in heroes:
            heroes[hero_id]["damage_taken"] += _number(line.get("damage_taken"))

    has_dead_lines = any(line.get("type") == "dead" for line in sidecar)
    for hero_id, hero in heroes.items():
        ended = end_heroes.get(hero_id)
        if ended and "dead" in ended:
            hero["dead_at_end"] = bool(ended["dead"])
        elif hero_id in dead_now:
            hero["dead_at_end"] = dead_now[hero_id]
        else:
            # The end line has no dead flag and there are no dead lines: use the hero's last turn-line flag.
            flags = dead_flags.get(hero_id)
            hero["dead_at_end"] = flags[-1][1] if flags else False
        if hero["dead_at_end"] and hero_id in last_dead_turn:
            hero["died_turn"] = last_dead_turn[hero_id]
        if not has_dead_lines:
            _deaths_from_turns(hero, dead_flags.get(hero_id, []), (end or {}).get("turn"))

    encounter, difficulty = _encounter(battle)
    boss = any(battle.get(key) is not None for key in ("hydra_difficulty", "chimera_difficulty", "alliance_boss_id"))
    return {
        "battle": battle,
        "end": end,
        "encounter": encounter,
        "difficulty": difficulty,
        "boss": boss,
        "heroes": heroes,
        "actions": actions,
    }


def _deaths_from_turns(hero: dict[str, Any], flags: list[tuple[Any, bool]], end_turn: Any) -> None:
    """Older recordings have no `dead` lines: count false-to-true flips of the turn lines' dead flag instead."""
    previous, flips = False, []
    for turn, dead in flags:
        if dead and not previous:
            flips.append(turn)
        previous = dead
    hero["deaths"] = len(flips)
    if hero["dead_at_end"]:
        if flips:
            hero["died_turn"] = flips[-1]
        else:
            # Dead at the end without a flip seen: one death, at the first turn line showing it dead if any.
            hero["deaths"] = 1
            hero["died_turn"] = _first_not_none(next((t for t, dead in flags if dead), None), end_turn)


def _first_not_none(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def _add_hero(heroes: dict[Any, dict[str, Any]], hero: Any, joined_turn: Any, max_hp: Any = None) -> None:
    if not isinstance(hero, dict) or "id" not in hero or hero.get("team") not in (1, 2):
        raise _Malformed("a hero entry has no id or team")
    heroes.setdefault(hero["id"], {
        "id": hero["id"], "type_id": hero.get("type_id"), "name": hero.get("name"), "team": hero["team"],
        "slot": hero.get("slot"), "joined_turn": joined_turn, "max_hp": max_hp,
    })


def _result(end: dict[str, Any] | None, boss: bool, heroes: dict[Any, dict[str, Any]], player_team: int = 1) -> str | None:
    if end is None:
        return None
    if end.get("give_up"):
        return "abandoned"
    if boss:
        return "finished"
    teams: dict[int, list[bool]] = {1: [], 2: []}
    for hero in heroes.values():
        teams[hero["team"]].append(hero["dead_at_end"])
    other = 3 - player_team
    if teams[other] and all(teams[other]):
        return "win"
    if teams[player_team] and all(teams[player_team]):
        return "loss"
    return None


# Database

def import_journal(connection: sqlite3.Connection, home: Path) -> dict[str, Any]:
    """Imports every complete pair in data/journal/ that is not in `battles` yet, then trims old stage actions."""
    folder = home / JOURNAL_RELATIVE_DIR
    result: dict[str, Any] = {"imported": 0, "already_imported": 0, "malformed": [], "incomplete": []}
    if folder.is_dir():
        known = {row[0] for row in connection.execute("SELECT action_log_path FROM battles WHERE action_log_path IS NOT NULL")}
        for actions_path in sorted(folder.glob(f"*{ACTIONS_SUFFIX}")):
            relative = (JOURNAL_RELATIVE_DIR / actions_path.name).as_posix()
            if relative in known:
                result["already_imported"] += 1
                continue
            turn_path = actions_path.with_name(actions_path.name[: -len(ACTIONS_SUFFIX)] + ".jsonl")
            if not turn_path.is_file():
                result["incomplete"].append(actions_path.name)
                continue
            try:
                parsed = parse_battle(turn_path, actions_path)
                _store(connection, parsed, relative)
            except (_Malformed, KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError,
                    sqlite3.Error) as error:
                result["malformed"].append({"file": actions_path.name, "error": str(error) or type(error).__name__})
                continue
            result["imported"] += 1
    result["actions_trimmed"] = trim_actions(connection, keep_actions_days(home))
    return result


def _store(connection: sqlite3.Connection, parsed: dict[str, Any], relative_path: str) -> int:
    battle, end = parsed["battle"], parsed["end"] or {}
    started_at = _iso(battle.get("utc_ms"))
    if started_at is None:
        raise _Malformed("the battle line has no start time")
    ended_ms = end.get("utc_ms")
    duration = (ended_ms - battle["utc_ms"]) / 1000 if isinstance(ended_ms, (int, float)) else None
    snapshot_id = _snapshot_at(connection, started_at)
    champions = _snapshot_champions(connection, snapshot_id)
    player_team = _player_team(connection, snapshot_id, started_at, parsed["heroes"])
    result = _result(parsed["end"], parsed["boss"], parsed["heroes"], player_team)
    with connection:
        battle_id = connection.execute(
            "INSERT INTO battles (started_at, ended_at, encounter, stage_id, kind_id, difficulty, result,"
            " duration_seconds, ended_turn, rounds, give_up, complete, opponent_json, snapshot_id, source,"
            " action_log_path, player_team) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'journal', ?, ?)",
            (started_at, _iso(ended_ms), parsed["encounter"], battle.get("stage_id"), battle.get("kind_id"),
             parsed["difficulty"], result, duration, end.get("turn"), end.get("round"),
             int(bool(end.get("give_up"))), int(bool(end.get("complete"))), snapshot_id, relative_path,
             player_team),
        ).lastrowid
        for hero in parsed["heroes"].values():
            champion_id, artifact_ids, stats = None, None, None
            if hero["team"] == player_team:
                stats = json.dumps({"spd": hero["spd"], "max_hp": hero["max_hp"]})
                matches = champions.get(hero["type_id"], []) if hero["type_id"] is not None else []
                if len(matches) == 1:
                    champion_id, artifact_ids = matches[0]["champion_id"], matches[0]["gear_ids_json"]
            connection.execute(
                "INSERT INTO battle_heroes (battle_id, hero_id, type_id, name, team, slot, joined_turn, champion_id,"
                " artifact_ids_json, battle_stats_json, max_hp, hp_end, deaths, died_turn, damage_dealt,"
                " damage_taken, healing, turns_taken) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (battle_id, hero["id"], hero["type_id"], hero["name"], hero["team"], hero["slot"],
                 hero["joined_turn"], champion_id, artifact_ids, stats, hero["max_hp"], hero["hp_end"],
                 hero["deaths"], hero["died_turn"], hero["damage_dealt"], hero["damage_taken"], hero["healing"],
                 hero["turns_taken"]),
            )
        connection.executemany(
            "INSERT INTO battle_actions (battle_id, seq, round, turn, line, hero, producer, target, skill, effect,"
            " kind, status, damage, heal, damage_taken, extra_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?, ?)",
            [(battle_id, a["seq"], a["round"], a["turn"], a["line"], a["hero"], a["producer"], a["target"],
              a["skill"], a["effect"], a["kind"], a["status"], a["damage"], a["heal"], a["damage_taken"],
              a["extra_json"]) for a in parsed["actions"]],
        )
    return battle_id


def _parse_time(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _snapshot_at(connection: sqlite3.Connection, started_at: str) -> int | None:
    """The newest snapshot read at or before the battle began; None when there is none."""
    start = _parse_time(started_at)
    best: tuple[datetime, int] | None = None
    for row in connection.execute("SELECT id, read_at FROM snapshots"):
        try:
            read = _parse_time(row["read_at"])
        except ValueError:
            continue
        if read <= start and (best is None or read > best[0]):
            best = (read, row["id"])
    return best[1] if best else None


def _player_team(connection: sqlite3.Connection, snapshot_id: int | None, started_at: str,
                 heroes: dict[Any, dict[str, Any]]) -> int:
    """The side with strictly more heroes whose type_id is one of the player's champions; team 1 on a tie or no data.

    Uses the snapshot at/before the battle when it has type_ids. Older snapshots predate type_id, so otherwise the
    nearest snapshot on either side of the start that has them is used.
    """
    types = {row[0] for row in connection.execute(
        "SELECT type_id FROM snapshot_champions WHERE snapshot_id = ? AND type_id IS NOT NULL", (snapshot_id,)
    )} if snapshot_id is not None else set()
    if not types:
        start, best = _parse_time(started_at), None
        for row in connection.execute(
            "SELECT s.id, s.read_at FROM snapshots s WHERE EXISTS"
            " (SELECT 1 FROM snapshot_champions c WHERE c.snapshot_id = s.id AND c.type_id IS NOT NULL)"
        ):
            try:
                gap = abs((_parse_time(row["read_at"]) - start).total_seconds())
            except ValueError:
                continue
            if best is None or gap < best[0]:
                best = (gap, row["id"])
        if best:
            types = {row[0] for row in connection.execute(
                "SELECT type_id FROM snapshot_champions WHERE snapshot_id = ? AND type_id IS NOT NULL", (best[1],))}
    counts = {1: 0, 2: 0}
    for hero in heroes.values():
        if hero["type_id"] in types:
            counts[hero["team"]] += 1
    return 2 if counts[2] > counts[1] else 1


def _snapshot_champions(connection: sqlite3.Connection, snapshot_id: int | None) -> dict[Any, list[sqlite3.Row]]:
    by_type: dict[Any, list[sqlite3.Row]] = {}
    if snapshot_id is None:
        return by_type
    for row in connection.execute(
        "SELECT champion_id, type_id, gear_ids_json FROM snapshot_champions"
        " WHERE snapshot_id = ? AND type_id IS NOT NULL", (snapshot_id,)
    ):
        by_type.setdefault(row["type_id"], []).append(row)
    return by_type


def trim_actions(connection: sqlite3.Connection, keep_days: int) -> int:
    """Deletes action rows of stage battles older than keep_days. Boss and other fights keep theirs."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(timespec="seconds")
    with connection:
        return connection.execute(
            "DELETE FROM battle_actions WHERE battle_id IN"
            " (SELECT id FROM battles WHERE encounter LIKE 'stage:%' AND started_at < ?)", (cutoff,)
        ).rowcount


def manual_battle(connection: sqlite3.Connection, encounter: str, result: str | None, notes: str, started_at: str,
                  duration_seconds: float | None, rounds: int | None, opponent: str) -> dict[str, Any]:
    """Stores a battle the player describes by hand (source 'manual')."""
    from trogly_db import normalize_encounter

    key = normalize_encounter(encounter)
    if not key:
        raise TroglyError("Say which encounter the battle was.")
    if result and result not in RESULTS:
        raise TroglyError(f"Result must be one of: {', '.join(RESULTS)}.")
    when = (started_at or "").strip()
    if when:
        try:
            parsed = datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError as error:
            raise TroglyError("started_at must look like 2026-12-15 or 2026-12-15T18:30:00.") from error
        when = (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(
            timespec="seconds")
    else:
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    details = {key_: value for key_, value in (("notes", notes), ("opponent", opponent)) if value}
    snapshot_id = _snapshot_at(connection, when)
    with connection:
        battle_id = connection.execute(
            "INSERT INTO battles (started_at, encounter, result, duration_seconds, rounds, opponent_json, snapshot_id,"
            " source) VALUES (?, ?, ?, ?, ?, ?, ?, 'manual')",
            (when, key, result or None, duration_seconds or None, rounds or None,
             json.dumps(details) if details else None, snapshot_id),
        ).lastrowid
    return {"recorded": battle_row(connection, battle_id)}


def battle_row(connection: sqlite3.Connection, battle_id: int) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone()
    if not row:
        raise TroglyError(f"No battle with id {battle_id}. Use find_battles to list battle ids.")
    battle = dict(row)
    battle["opponent"] = json.loads(battle.pop("opponent_json")) if battle["opponent_json"] else None
    battle["give_up"] = bool(battle["give_up"]) if battle["give_up"] is not None else None
    battle["complete"] = bool(battle["complete"]) if battle["complete"] is not None else None
    return battle


def battle_filters(encounter: str | None, champion: str | None, since: str | None) -> tuple[list[str], list[Any]]:
    """SQL clauses on `battles b` and their arguments for the encounter, champion, and since filters."""
    from trogly_db import _encounter_text

    clauses, args = [], []
    if encounter:
        # "hydra" finds every difficulty; "hydra:hard" only that one.
        text = _encounter_text(encounter)
        # A bare kind also finds the general:<kind> fallback used when a fight's difficulty is unknown.
        clauses.append("(b.encounter = ? OR b.encounter LIKE ? OR b.encounter = ?)")
        args += [text, f"{text}:%", f"general:{text}" if ":" not in text else text]
    if champion:
        needle = str(champion).strip()
        clauses.append(
            "b.id IN (SELECT battle_id FROM battle_heroes WHERE champion_id = ? OR type_id = ?"
            " OR name LIKE ? ESCAPE '\\')"
        )
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        args += [needle, int(needle) if needle.isdigit() else -1, f"%{escaped}%"]
    if since:
        try:
            moment = _parse_time(since)
        except ValueError as error:
            raise TroglyError("since must be a date like 2026-12-01 or a time like 2026-12-01T18:30:00.") from error
        clauses.append("b.started_at >= ?")
        args.append(moment.astimezone(timezone.utc).isoformat(timespec="seconds"))
    return clauses, args


def find_battles(connection: sqlite3.Connection, encounter: str | None, champion: str | None, result: str | None,
                 since: str | None, limit: int) -> dict[str, Any]:
    if result and result not in RESULTS:
        raise TroglyError(f"Result must be one of: {', '.join(RESULTS)}.")
    clauses, args = battle_filters(encounter, champion, since)
    if result:
        clauses.append("b.result = ?")
        args.append(result)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = max(1, min(int(limit or 20), 200))
    rows = connection.execute(
        "SELECT b.id, b.started_at, b.encounter, b.result, b.duration_seconds, b.rounds, b.ended_turn, b.source,"
        " b.player_team,"
        " (SELECT COUNT(*) FROM battle_heroes h WHERE h.battle_id = b.id) AS heroes,"
        " (SELECT SUM(damage_dealt) FROM battle_heroes h WHERE h.battle_id = b.id AND h.team = COALESCE(b.player_team, 1))"
        f" AS team_damage FROM battles b{where} ORDER BY b.started_at DESC, b.id DESC LIMIT ?",
        (*args, limit),
    ).fetchall()
    return {"battles": [dict(row) for row in rows]}


def battle_stats(connection: sqlite3.Connection, battle_id: int) -> dict[str, Any]:
    battle = battle_row(connection, battle_id)
    heroes = []
    for row in connection.execute(
        "SELECT * FROM battle_heroes WHERE battle_id = ? ORDER BY team, slot, joined_turn, hero_id", (battle_id,)
    ):
        hero = dict(row)
        hero["artifact_ids"] = json.loads(hero.pop("artifact_ids_json")) if hero["artifact_ids_json"] else None
        hero["battle_stats"] = json.loads(hero.pop("battle_stats_json")) if hero["battle_stats_json"] else None
        hero["hp_restored"] = _hp_restored(hero)
        heroes.append(hero)
    return {"battle": battle, "heroes": heroes}


def _hp_restored(hero: dict[str, Any]) -> float | int | None:
    """HP the hero got back during the fight: hp_end - (max_hp - damage_taken), floored at 0; None when unknown.

    max_hp is the starting value and damage_taken is gross, so a hero healed back (heals, heal over time, revives, a
    Hydra head's Life Barrier running out) ends higher than max_hp - damage_taken. Exact for Hydra heads. A lower
    bound for a champion whose max HP was destroyed or who was devoured (it dies with no damage line).
    """
    values = (hero.get("hp_end"), hero.get("max_hp"), hero.get("damage_taken"))
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in values):
        return None
    hp_end, max_hp, taken = values
    return max(0, hp_end - (max_hp - taken))


def battle_actions(connection: sqlite3.Connection, battle_id: int, round_number: int | None, hero: int | None,
                   limit: int) -> dict[str, Any]:
    battle_row(connection, battle_id)
    clauses, args = ["battle_id = ?"], [battle_id]
    if round_number is not None:
        clauses.append("round = ?")
        args.append(round_number)
    if hero is not None:
        clauses.append("(hero = ? OR producer = ? OR target = ?)")
        args += [hero, hero, hero]
    limit = max(1, min(int(limit or 500), 5000))
    rows = connection.execute(
        f"SELECT * FROM battle_actions WHERE {' AND '.join(clauses)} ORDER BY seq LIMIT ?", (*args, limit + 1)
    ).fetchall()
    actions = []
    for row in rows[:limit]:
        action = dict(row)
        action.pop("battle_id")
        extra = action.pop("extra_json")
        actions.append({**{k: v for k, v in action.items() if v is not None}, **(json.loads(extra) if extra else {})})
    result: dict[str, Any] = {"battle_id": battle_id, "actions": actions, "truncated": len(rows) > limit}
    if not rows:
        count = connection.execute("SELECT COUNT(*) FROM battle_actions WHERE battle_id = ?", (battle_id,)).fetchone()[0]
        if not count:
            result["note"] = "No action rows are stored for this battle (manual entry, or trimmed after the keep period)."
    return result
