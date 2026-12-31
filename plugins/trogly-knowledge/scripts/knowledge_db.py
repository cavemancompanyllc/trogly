"""A local SQLite copy of the knowledge export, and a read-only SQL query over it.

`knowledge.db` sits next to `knowledge.json` and is rebuilt from it when it is missing, when the JSON's size or
modification time no longer match the ones the database recorded, or when this module's schema version changed. A
build writes a temporary file in the same folder and swaps it in with `os.replace`, so a reader never sees a half-built
database and a failed build leaves the previous one in place.

`query` runs exactly one read-only statement in a child process (`knowledge_query_worker.py`, which holds every
query guard) and kills that process when it runs past the time cap: a single slow SQLite step, such as one string
function on near-megabyte values, can't be stopped from inside SQLite. Stdlib only, apart from `knowledge_tools` for
paths, errors and status names.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import knowledge_tools
from knowledge_query_worker import (  # noqa: F401 - the guards live in the worker; re-exported for callers and tests
    ALLOWED_ACTIONS, DEFAULT_LIMIT, DENIED_FUNCTIONS, MAX_COLUMNS, MAX_LIKE_PATTERN_BYTES, MAX_LIMIT,
    MAX_RESPONSE_BYTES, MAX_SQL_LENGTH, MAX_VALUE_BYTES, PROGRESS_STEPS, QueryError, _Guard, check_limit, check_sql,
    connect, readonly_uri)
from knowledge_tools import TroglyError

SCHEMA_VERSION = 1
DB_NAME = "knowledge.db"
TIMEOUT_SECONDS = 5.0
WORKER_PATH = Path(__file__).resolve().with_name("knowledge_query_worker.py")
# The hard kill comes this long after the time cap, counted from the worker's launch. The worker's soft cap counts
# the time cap from just before the statement runs, after the interpreter starts (about 0.06 s), so a query the
# progress handler can stop gets the readable message first.
KILL_GRACE_SECONDS = 0.5
# Most bytes read from the worker: the answer cap (rows and column names) plus room for the answer's other fields.
MAX_WORKER_OUTPUT_BYTES = MAX_RESPONSE_BYTES + 16_000
WORKER_READ_CHUNK = 65536
# After the worker is killed or exits, how long to wait for its output pipe to close. Another process can hold the
# pipe open (a child the worker started); then the blocked read is cancelled, or on systems where that isn't
# possible left to finish on its own, and the query returns.
PIPE_JOIN_SECONDS = 1.0
REPLACE_WAIT_SECONDS = TIMEOUT_SECONDS + KILL_GRACE_SECONDS + 2.0
REPLACE_PAUSE_SECONDS = 0.2
LEFTOVER_TEMP_AGE_SECONDS = 600

# Stat keys the export writes in base_stats and enemy stats, in its order.
STAT_KEYS = ("health", "attack", "defence", "speed", "resistance", "accuracy", "critical_chance", "critical_damage",
             "critical_heal", "ignore_defence")
# Top-level export keys that have tables of their own; every other key goes into raw_sections as JSON.
TABLED_SECTIONS = {"exported_at", "owned_type_ids", "champion_types", "skills", "status_effects", "set_skills",
                   "blessing_skills", "regions", "artifact_sets"}

_build_lock = threading.Lock()


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    description: str


@dataclass(frozen=True)
class Table:
    name: str
    description: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...] = ()
    indexes: tuple[tuple[str, ...], ...] = field(default_factory=tuple)


def _stat_columns(what: str) -> tuple[Column, ...]:
    return tuple(Column(key, "REAL", f"{what} {key.replace('_', ' ')}") for key in STAT_KEYS)


# The schema, with every table's and column's description. The DDL is generated from this, so the text that
# knowledge_schema shows and the database can't drift apart.
TABLES: tuple[Table, ...] = (
    Table("meta", "About this database: one row per key.", (
        Column("key", "TEXT", "schema_version, exported_at (when the Agent exported the JSON), source_size, "
                              "source_mtime_ns, source_sha256 (the JSON this was built from), built_at"),
        Column("value", "TEXT", "the value, as text"),
    ), primary_key=("key",)),
    Table("champions", "Every champion type in the game's data, including bosses and enemies: one row per type_id.", (
        Column("type_id", "INTEGER", "the game's champion type id (a champion at each rank has its own id)"),
        Column("name", "TEXT", "champion name"),
        Column("rarity", "TEXT", "Common, Uncommon, Rare, Epic, Legendary, Mythical"),
        Column("faction", "TEXT", "faction code, e.g. Barbarians, SylvanWatchers"),
        Column("affinity", "TEXT", "Magic, Force, Spirit or Void"),
        Column("role", "TEXT", "Attack, Defense, Health, Support"),
        Column("owned", "INTEGER", "1 when the player owns at least one copy (the export's owned_type_ids), else 0"),
        *_stat_columns("base stat from the game's data (base_stats, not the stat at a level):"),
        Column("forms_json", "TEXT", "JSON list of alternative forms (affinity, role, base_stats, skill_ids) for "
                                     "form-changing champions, else NULL"),
    ), primary_key=("type_id",), indexes=(("name",), ("owned",))),
    Table("champion_skills", "Which skills each champion has, in order.", (
        Column("type_id", "INTEGER", "-> champions.type_id"),
        Column("form", "INTEGER", "NULL for the champion's own kit; 0, 1, ... for the skills of that entry of "
                                  "champions.forms_json"),
        Column("position", "INTEGER", "1 = first skill (A1), 2 = A2, ...; passives and auras follow in the "
                                      "game's order"),
        Column("skill_id", "INTEGER", "-> skills.skill_id"),
    ), indexes=(("type_id",), ("skill_id",))),
    Table("leader_skills", "Champions' leader skills (auras).", (
        Column("type_id", "INTEGER", "-> champions.type_id"),
        Column("position", "INTEGER", "1 = the champion's first aura"),
        Column("stat", "TEXT", "the stat the aura raises: Health, Attack, Defence, Speed, Resistance, Accuracy, "
                               "CriticalChance, CriticalDamage, ..."),
        Column("absolute", "INTEGER", "1 when amount is a flat number, 0 when it is a fraction (0.16 = 16%)"),
        Column("amount", "REAL", "how much the aura adds"),
        Column("area", "TEXT", "where the aura works (Dungeon, Arena, DoomTower, ...); NULL = everywhere"),
        Column("affinity", "TEXT", "only allies of this affinity; NULL = all"),
        Column("faction", "TEXT", "only allies of this faction; NULL = all"),
    ), primary_key=("type_id", "position")),
    Table("skills", "Every skill in the game's data: one row per skill_id.", (
        Column("skill_id", "INTEGER", "the game's skill id"),
        Column("name", "TEXT", "skill name (NULL for some hidden skills)"),
        Column("description", "TEXT", "the in-game description"),
        Column("cooldown", "INTEGER", "cooldown in turns at base level (0 = none)"),
        Column("start_cooldown", "INTEGER", "turns the skill is on cooldown when the battle starts, NULL = none"),
        Column("targets", "TEXT", "who the skill targets, the game's code"),
    ), primary_key=("skill_id",), indexes=(("name",),)),
    Table("skill_level_bonuses", "A skill's book upgrades, in order.", (
        Column("skill_id", "INTEGER", "-> skills.skill_id"),
        Column("position", "INTEGER", "1 = first book"),
        Column("type", "TEXT", "what the book improves: Damage, CooldownReduction, EffectChance, ..."),
        Column("value", "REAL", "how much (fractions are 0.1 = 10%)"),
    ), primary_key=("skill_id", "position")),
    Table("skill_effects", "What each skill does: one row per effect of a skill, in order.", (
        Column("skill_id", "INTEGER", "-> skills.skill_id"),
        Column("position", "INTEGER", "1 = the skill's first effect"),
        Column("effect_id", "INTEGER", "the game's effect id (the export's id)"),
        Column("kind", "TEXT", "the game's effect kind: Damage, ApplyDebuff, ApplyBuff, Heal, Revive, "
                               "ReduceStamina (turn meter), ..."),
        Column("chance", "REAL", "chance to happen (0.75 = 75%); NULL = always"),
        Column("count", "INTEGER", "how many times the effect repeats (e.g. hits)"),
        Column("multiplier", "TEXT", "the game's formula, e.g. 3.4*ATK; NULL when none"),
        Column("target", "TEXT", "who the effect hits, the game's code"),
        Column("exclude", "TEXT", "who the effect leaves out, the game's code; NULL = nobody"),
        Column("condition", "TEXT", "the game's condition formula; NULL = none"),
        Column("passive", "INTEGER", "1 when the effect belongs to a passive"),
        Column("stack_count", "INTEGER", "stacks the effect places"),
        Column("is_unique", "INTEGER", "the export's unique flag (1 = the effect doesn't stack with itself)"),
        Column("relation_json", "TEXT", "JSON: what triggers the effect (effect_id, kinds, phases); NULL = none"),
        Column("params_json", "TEXT", "JSON: extra parameters of the effect; NULL = none"),
        Column("damage_params_json", "TEXT", "JSON: extra damage parameters; NULL = none"),
    ), primary_key=("skill_id", "position"), indexes=(("kind",),)),
    Table("effect_statuses", "The buffs and debuffs a skill effect places, with their turns.", (
        Column("skill_id", "INTEGER", "-> skill_effects.skill_id"),
        Column("effect_position", "INTEGER", "-> skill_effects.position"),
        Column("position", "INTEGER", "1 = the effect's first status"),
        Column("name", "TEXT", "the game's status code, e.g. DecreaseDefence60, Stun, ContinuousHeal15p"),
        Column("label", "TEXT", "readable name, e.g. 'Decrease Defence 60%' (Trogly's spelling of name)"),
        Column("turns", "INTEGER", "duration in turns"),
        Column("unresistable_condition", "TEXT", "the game's condition under which it can't be resisted; NULL = "
                                                 "none"),
    ), primary_key=("skill_id", "effect_position", "position"), indexes=(("name",),)),
    Table("status_effects", "The game's definition of each buff or debuff kind (export key status_effects).", (
        Column("name", "TEXT", "status kind, e.g. Stun, Freeze, Provoke"),
        Column("id", "INTEGER", "the game's id"),
        Column("effect_kind", "TEXT", "kind of the effect it runs"),
        Column("effect_multiplier", "TEXT", "formula of the effect it runs; NULL when none"),
        Column("effect_json", "TEXT", "JSON: the full effect it runs"),
        Column("damage_factors_json", "TEXT", "JSON: its damage factors; NULL when none"),
    ), primary_key=("name",)),
    Table("set_skills", "Skills an artifact set's effect uses.", (
        Column("set_code", "TEXT", "artifact set code (export key), may match artifact_sets.code"),
        Column("pieces", "INTEGER", "pieces needed"),
        Column("skill_id", "INTEGER", "-> skills.skill_id"),
    ), indexes=(("set_code",),)),
    Table("blessing_skills", "Skills a blessing gives per grade.", (
        Column("blessing_id", "INTEGER", "the game's BlessingTypeId"),
        Column("grade", "INTEGER", "blessing grade"),
        Column("skill_id", "INTEGER", "-> skills.skill_id"),
    ), indexes=(("blessing_id",),)),
    Table("regions", "Places with stages: dungeons, story, Doom Tower, Hydra, faction wars, ... Key by region_id: "
                     "some names (Chimera, FoggyForest) appear more than once.", (
        Column("region_id", "INTEGER", "the game's region id (the export's id)"),
        Column("code", "TEXT", "region code, e.g. DragonsLair, DoomTower2"),
        Column("name", "TEXT", "region name, not unique"),
        Column("area", "TEXT", "Dungeon, Story, DoomTower, Hydra, Chimera, Fractions, CursedCity, ..."),
    ), primary_key=("region_id",), indexes=(("code",), ("name",))),
    Table("stages", "Every stage of every region.", (
        Column("stage_id", "INTEGER", "the game's stage id (the export's id)"),
        Column("region_id", "INTEGER", "-> regions.region_id"),
        Column("difficulty", "TEXT", "Normal, Hard, Brutal, Nightmare, Insane, ...; 'None' for places with one "
                                     "track (most dungeons)"),
        Column("number", "INTEGER", "the game's stage number within region and difficulty"),
        Column("champion_slots", "INTEGER", "how many champions the player brings"),
        Column("has_boss", "INTEGER", "1 when the stage has a boss"),
    ), primary_key=("stage_id",), indexes=(("region_id", "difficulty", "number"),)),
    Table("stage_enemies", "Each stage's enemies by wave, with stats at the stage's level and modifiers.", (
        Column("stage_id", "INTEGER", "-> stages.stage_id"),
        Column("position", "INTEGER", "1 = first enemy of the stage in the export's order (by wave, then slot)"),
        Column("wave", "INTEGER", "wave number"),
        Column("slot", "INTEGER", "1 = first enemy of its wave in the export's order"),
        Column("type_id", "INTEGER", "-> champions.type_id"),
        Column("name", "TEXT", "enemy name"),
        Column("stars", "INTEGER", "rank"),
        Column("level", "INTEGER", "level"),
        Column("game_boss_flag", "INTEGER", "the game's raw boss slot flag (the export's is_boss); the game sets it "
                                            "on only some boss stages, so use is_boss to find bosses"),
        Column("is_boss", "INTEGER", "1 for the stage's boss as Trogly infers it (the export's "
                                     "boss_modifiers_applied): the flagged enemy, else the highest-level enemy of the "
                                     "last wave on a stage with a boss; exactly one per boss stage"),
        *_stat_columns("stat at the stage's level with the stage's modifiers and wave leader's aura, NULL = "
                       "unknown:"),
        Column("slot_bonus_json", "TEXT", "JSON: the slot's own stat changes ({percent, flat}); NULL = none"),
    ), primary_key=("stage_id", "position"), indexes=(("type_id",), ("name",), ("is_boss",))),
    Table("stage_modifiers", "Each stage's stat changes for its enemies (the boss's extra stats).", (
        Column("stage_id", "INTEGER", "-> stages.stage_id"),
        Column("position", "INTEGER", "1 = the stage's first modifier"),
        Column("wave", "INTEGER", "wave it applies to"),
        Column("stat", "TEXT", "Health, Attack, Defence, Speed, Resistance, Accuracy, CriticalChance, ..."),
        Column("value", "REAL", "the change: flat when absolute = 1, else a fraction (-0.76 = -76%)"),
        Column("absolute", "INTEGER", "1 when value is a flat number"),
        Column("boss_only", "INTEGER", "1 when only the boss gets it"),
    ), primary_key=("stage_id", "position")),
    Table("artifact_sets", "Every artifact and accessory set.", (
        Column("set_id", "INTEGER", "the game's set id (the export's id)"),
        Column("code", "TEXT", "set code"),
        Column("name", "TEXT", "set name"),
        Column("pieces", "INTEGER", "pieces for the set bonus"),
        Column("description", "TEXT", "the set's in-game description"),
        Column("has_effect", "INTEGER", "1 when the set has an effect beyond stats"),
        Column("bonuses_json", "TEXT", "JSON list of stat bonuses (stat, value, absolute)"),
        Column("series_json", "TEXT", "JSON list of per-piece-count bonuses for variable sets; [] for fixed sets"),
    ), primary_key=("set_id",), indexes=(("name",), ("code",))),
    Table("raw_sections", "Every other part of the export as JSON, so nothing is lost: battle rules, hero_variants, "
                          "alliance_bosses (Hydra and Chimera), area_bonuses, export errors.", (
        Column("section", "TEXT", "the export's top-level key"),
        Column("raw_json", "TEXT", "its value as JSON"),
    ), primary_key=("section",)),
)

EXAMPLE_QUERIES: tuple[dict[str, str], ...] = (
    {"question": "Every boss stage's boss with its region and SPD",
     "sql": "SELECT r.name AS region, s.difficulty, s.number AS stage, e.name AS boss, e.level, e.speed "
            "FROM stage_enemies e JOIN stages s USING (stage_id) JOIN regions r USING (region_id) "
            "WHERE e.is_boss = 1 ORDER BY r.name, s.difficulty, s.number"},
    {"question": "Champions whose skills place Decrease DEF, owned first",
     "sql": "SELECT DISTINCT c.name, c.owned, sk.name AS skill, st.label, st.turns, ef.chance "
            "FROM champions c JOIN champion_skills cs USING (type_id) JOIN skills sk USING (skill_id) "
            "JOIN skill_effects ef ON ef.skill_id = sk.skill_id "
            "JOIN effect_statuses st ON st.skill_id = ef.skill_id AND st.effect_position = ef.position "
            "WHERE st.name LIKE 'DecreaseDefence%' AND ef.kind = 'ApplyDebuff' ORDER BY c.owned DESC, c.name"},
    {"question": "Doom Tower bosses by speed, fastest first",
     "sql": "SELECT r.code AS rotation, s.difficulty, s.number AS stage, e.name, e.speed, e.resistance "
            "FROM stage_enemies e JOIN stages s USING (stage_id) JOIN regions r USING (region_id) "
            "WHERE r.area = 'DoomTower' AND e.is_boss = 1 ORDER BY e.speed DESC"},
    {"question": "Owned champions with a Speed aura, and where it works",
     "sql": "SELECT c.name, l.amount, l.absolute, l.area, l.affinity, l.faction FROM leader_skills l "
            "JOIN champions c USING (type_id) WHERE c.owned = 1 AND l.stat = 'Speed' ORDER BY l.amount DESC"},
    {"question": "Highest enemy RES and SPD per Dragon's Lair stage, per difficulty track",
     "sql": "SELECT s.difficulty, s.number AS stage, MAX(e.resistance) AS max_res, MAX(e.speed) AS max_spd "
            "FROM stage_enemies e JOIN stages s USING (stage_id) JOIN regions r USING (region_id) "
            "WHERE r.code = 'DragonsLair' GROUP BY s.stage_id ORDER BY s.difficulty, s.number"},
    {"question": "Boss-only stage modifiers of Fire Knight's Castle stage 20",
     "sql": "SELECT m.wave, m.stat, m.value, m.absolute FROM stage_modifiers m JOIN stages s USING (stage_id) "
            "JOIN regions r USING (region_id) WHERE r.code = 'FireGolemCave' AND s.number = 20 AND m.boss_only = 1"},
    {"question": "Owned champions by faction and rarity",
     "sql": "SELECT faction, rarity, COUNT(*) AS champions FROM champions WHERE owned = 1 "
            "GROUP BY faction, rarity ORDER BY champions DESC"},
)


# Building


def db_path_for(json_path: Path) -> Path:
    return Path(json_path).with_name(DB_NAME)


def _ddl(table: Table) -> list[str]:
    parts = [f"{column.name} {column.type}" for column in table.columns]
    if table.primary_key:
        parts.append(f"PRIMARY KEY ({', '.join(table.primary_key)})")
    statements = [f"CREATE TABLE {table.name} ({', '.join(parts)})"]
    for columns in table.indexes:
        statements.append(f"CREATE INDEX idx_{table.name}_{'_'.join(columns)} ON {table.name} ({', '.join(columns)})")
    return statements


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _flag(value: Any) -> int | None:
    return None if value is None else int(bool(value))


def _stats(stats: dict[str, Any] | None) -> tuple[Any, ...]:
    stats = stats or {}
    return tuple(stats.get(key) for key in STAT_KEYS)


def _rows(raw: dict[str, Any]) -> dict[str, Iterable[tuple[Any, ...]]]:
    """The export as rows per table, in each table's column order (the meta table is filled by `build`)."""
    owned = set(raw.get("owned_type_ids") or [])
    champions, champion_skills, leader_skills = [], [], []
    for champion in raw.get("champion_types") or []:
        type_id = champion["type_id"]
        champions.append((type_id, champion.get("name"), champion.get("rarity"), champion.get("faction"),
                          champion.get("affinity"), champion.get("role"), int(type_id in owned),
                          *_stats(champion.get("base_stats")), _json(champion.get("forms"))))
        for position, skill_id in enumerate(champion.get("skill_ids") or [], 1):
            champion_skills.append((type_id, None, position, skill_id))
        for form_index, form in enumerate(champion.get("forms") or []):
            for position, skill_id in enumerate(form.get("skill_ids") or [], 1):
                champion_skills.append((type_id, form_index, position, skill_id))
        for position, aura in enumerate(champion.get("leader_skills") or [], 1):
            leader_skills.append((type_id, position, aura.get("stat"), _flag(aura.get("absolute")),
                                  aura.get("amount"), aura.get("area"), aura.get("affinity"), aura.get("faction")))

    skills, level_bonuses, effects, statuses = [], [], [], []
    for key, skill in (raw.get("skills") or {}).items():
        skill_id = int(key)
        skills.append((skill_id, skill.get("name"), skill.get("description"), skill.get("cooldown"),
                       skill.get("start_cooldown"), skill.get("targets")))
        for position, bonus in enumerate(skill.get("level_bonuses") or [], 1):
            level_bonuses.append((skill_id, position, bonus.get("type"), bonus.get("value")))
        for position, effect in enumerate(skill.get("effects") or [], 1):
            effects.append((skill_id, position, effect.get("id"), effect.get("kind"), effect.get("chance"),
                            effect.get("count"), effect.get("multiplier"), effect.get("target"),
                            effect.get("exclude"), effect.get("condition"), _flag(effect.get("passive")),
                            effect.get("stack_count"), _flag(effect.get("unique")), _json(effect.get("relation")),
                            _json(effect.get("params")), _json(effect.get("damage_params"))))
            for status_position, status in enumerate(effect.get("statuses") or [], 1):
                name = status.get("name")
                statuses.append((skill_id, position, status_position, name,
                                 knowledge_tools.status_name(name) if name else None, status.get("turns"),
                                 status.get("unresistable_condition")))

    status_effects = []
    for name, definition in (raw.get("status_effects") or {}).items():
        effect = definition.get("effect") or {}
        status_effects.append((name, definition.get("id"), effect.get("kind"), effect.get("multiplier"),
                               _json(definition.get("effect")), _json(definition.get("damage_factors"))))

    set_skills = [(code, entry.get("pieces"), entry.get("skill_id"))
                  for code, entries in (raw.get("set_skills") or {}).items() for entry in entries or []]
    blessing_skills = [(int(blessing), entry.get("grade"), entry.get("skill_id"))
                       for blessing, entries in (raw.get("blessing_skills") or {}).items() for entry in entries or []]

    regions, stages, enemies, modifiers = [], [], [], []
    for region in raw.get("regions") or []:
        regions.append((region["id"], region.get("code"), region.get("name"), region.get("area")))
        for difficulty, difficulty_stages in (region.get("difficulties") or {}).items():
            for stage in difficulty_stages:
                stage_id = stage["id"]
                stages.append((stage_id, region["id"], difficulty, stage.get("number"), stage.get("champion_slots"),
                               _flag(stage.get("has_boss"))))
                stage_enemies = stage.get("enemies") or []
                inferred = None
                if any("boss_modifiers_applied" not in enemy for enemy in stage_enemies):
                    inferred = knowledge_tools.stage_boss_indices(stage)  # older export: same rule as the Agent
                slots: dict[Any, int] = {}
                for index, enemy in enumerate(stage_enemies):
                    slots[enemy.get("wave")] = slots.get(enemy.get("wave"), 0) + 1
                    is_boss = (index in inferred) if inferred is not None else bool(enemy["boss_modifiers_applied"])
                    enemies.append((stage_id, index + 1, enemy.get("wave"), slots[enemy.get("wave")],
                                    enemy.get("type_id"), enemy.get("name"), enemy.get("stars"), enemy.get("level"),
                                    _flag(enemy.get("is_boss")), int(is_boss), *_stats(enemy.get("stats")),
                                    _json(enemy.get("slot_bonus"))))
                for position, modifier in enumerate(stage.get("modifiers") or [], 1):
                    modifiers.append((stage_id, position, modifier.get("wave"), modifier.get("stat"),
                                      modifier.get("value"), _flag(modifier.get("absolute")),
                                      _flag(modifier.get("boss_only"))))

    artifact_sets = [(item["id"], item.get("code"), item.get("name"), item.get("pieces"), item.get("description"),
                      _flag(item.get("has_effect")), _json(item.get("bonuses")), _json(item.get("series")))
                     for item in raw.get("artifact_sets") or []]
    raw_sections = [(key, _json(value)) for key, value in raw.items() if key not in TABLED_SECTIONS]
    return {
        "champions": champions, "champion_skills": champion_skills, "leader_skills": leader_skills,
        "skills": skills, "skill_level_bonuses": level_bonuses, "skill_effects": effects,
        "effect_statuses": statuses, "status_effects": status_effects, "set_skills": set_skills,
        "blessing_skills": blessing_skills, "regions": regions, "stages": stages, "stage_enemies": enemies,
        "stage_modifiers": modifiers, "artifact_sets": artifact_sets, "raw_sections": raw_sections,
    }


def _fingerprint(json_path: Path) -> dict[str, str]:
    stat = json_path.stat()
    return {"source_size": str(stat.st_size), "source_mtime_ns": str(stat.st_mtime_ns)}


def build(json_path: Path) -> dict[str, Any]:
    """Build knowledge.db from the JSON next to it. Writes a temp file in the same folder and swaps it in, so readers
    never see a half-built database; on any failure the temp file is removed and the previous database stays."""
    json_path = Path(json_path)
    db_path = db_path_for(json_path)
    started = time.monotonic()
    temp_path: Path | None = None
    counts: dict[str, int] = {}
    try:
        _remove_leftover_temp_files(db_path.parent)
        fingerprint = _fingerprint(json_path)
        content = json_path.read_bytes()
        try:
            raw = json.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TroglyError(f"The knowledge database couldn't be built: the knowledge file couldn't be read "
                              f"({error}); refresh_knowledge exports it again.") from error
        if not isinstance(raw, dict):
            raise TroglyError("The knowledge database couldn't be built: the knowledge file isn't a knowledge "
                              "export; refresh_knowledge exports it again.")
        handle, temp_name = tempfile.mkstemp(prefix=f"{DB_NAME}.", suffix=".tmp", dir=db_path.parent)
        os.close(handle)
        temp_path = Path(temp_name)
        connection = sqlite3.connect(temp_path)
        try:
            with connection:
                for table in TABLES:
                    for statement in _ddl(table):
                        connection.execute(statement)
                meta = {
                    "schema_version": str(SCHEMA_VERSION),
                    "exported_at": raw.get("exported_at"),
                    **fingerprint,
                    "source_sha256": hashlib.sha256(content).hexdigest(),
                    "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                connection.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
                columns_by_table = {table.name: len(table.columns) for table in TABLES}
                for name, rows in _rows(raw).items():
                    rows = list(rows)
                    placeholders = ", ".join("?" * columns_by_table[name])
                    connection.executemany(f"INSERT INTO {name} VALUES ({placeholders})", rows)
                    counts[name] = len(rows)
                _check_value_sizes(connection)
        finally:
            connection.close()
        _replace(temp_path, db_path)
    except BaseException as error:
        if temp_path is not None:
            _unlink_quietly(temp_path)
        if isinstance(error, TroglyError):
            raise
        if isinstance(error, Exception):
            raise TroglyError(f"The knowledge database couldn't be built: {type(error).__name__}: {error}") \
                from error
        raise
    return {"database": str(db_path), "seconds": round(time.monotonic() - started, 2), "rows": counts}


def _check_value_sizes(connection: sqlite3.Connection) -> None:
    """Fails the build when a value is bigger than a query may read (SQLITE_LIMIT_LENGTH on the query connection),
    so no stored value is ever unreadable."""
    for table in TABLES:
        for column in table.columns:
            if column.type != "TEXT":
                continue
            largest = connection.execute(
                f"SELECT MAX(length(CAST({column.name} AS BLOB))) FROM {table.name}").fetchone()[0] or 0
            if largest > MAX_VALUE_BYTES:
                raise TroglyError(f"The knowledge database couldn't be built: {table.name}.{column.name} has a value "
                                  f"of {largest} bytes, more than the {MAX_VALUE_BYTES} bytes a query can read.")


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _remove_leftover_temp_files(folder: Path) -> None:
    """Temp files a killed build left behind: knowledge.db.*.tmp and SQLite's journal beside it,
    knowledge.db.*.tmp-journal. Only in this folder, and only ones older than a build can take, so a build running in
    another process at the same time keeps its own."""
    cutoff = time.time() - LEFTOVER_TEMP_AGE_SECONDS
    leftovers = [*folder.glob(f"{DB_NAME}.*.tmp"), *folder.glob(f"{DB_NAME}.*.tmp-journal")]
    for path in leftovers:
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def _replace(source: Path, target: Path) -> None:
    # On Windows a reader with the old file open makes os.replace fail until it closes; a reader holds it for one
    # query at most, so keep trying for longer than the query time cap.
    deadline = time.monotonic() + REPLACE_WAIT_SECONDS
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise TroglyError("The knowledge database couldn't be built: the old database stayed in use and "
                                  "couldn't be replaced.") from None
            time.sleep(REPLACE_PAUSE_SECONDS)


def _recorded_meta(db_path: Path) -> dict[str, str]:
    try:
        connection = sqlite3.connect(readonly_uri(db_path), uri=True)
        try:
            return dict(connection.execute("SELECT key, value FROM meta").fetchall())
        finally:
            connection.close()
    except sqlite3.Error:
        return {}


def is_fresh(json_path: Path) -> bool:
    db_path = db_path_for(json_path)
    if not db_path.exists():
        return False
    meta = _recorded_meta(db_path)
    if meta.get("schema_version") != str(SCHEMA_VERSION):
        return False
    try:
        fingerprint = _fingerprint(Path(json_path))
    except OSError:
        return False  # the build that follows says what is wrong with the JSON
    return all(meta.get(key) == value for key, value in fingerprint.items())


def ensure_db(json_path: Path) -> Path:
    """knowledge.db for this JSON, built first when missing or out of date."""
    json_path = Path(json_path)
    with _build_lock:
        if not is_fresh(json_path):
            build(json_path)
    return db_path_for(json_path)


def rebuild(json_path: Path) -> dict[str, Any]:
    """Build knowledge.db again, under the same lock as ensure_db."""
    with _build_lock:
        return build(Path(json_path))


# Querying


def _worker_command() -> list[str]:
    # -I: the worker imports only the stdlib, so it needs neither its folder on sys.path nor PYTHON* variables.
    return [sys.executable, "-I", str(WORKER_PATH)]


def _open_own_thread_handle() -> int | None:
    """Open a handle to the calling thread (Windows only), for `_cancel_blocked_read`. Opened by the thread itself, so
    it is known to be alive, and while the handle is open Windows cannot give its id to another thread."""
    if os.name != "nt":
        return None
    try:
        import ctypes  # Windows only

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenThread.restype = ctypes.c_void_p
        kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
        # THREAD_TERMINATE, which CancelSynchronousIo needs
        return kernel32.OpenThread(0x0001, False, kernel32.GetCurrentThreadId()) or None
    except Exception:  # the cancel is best-effort; the query must still run
        return None


def _cancel_blocked_read(handle: int | None) -> None:
    """Cancel the pipe read the thread behind `handle` is blocked in (Windows: CancelSynchronousIo), so it can close
    the pipe and end. Elsewhere the daemon thread is left to end when the pipe's last writer closes it; the query
    returns either way."""
    if handle is None:
        return
    import ctypes  # Windows only, and only on this rare path

    ctypes.WinDLL("kernel32", use_last_error=True).CancelSynchronousIo(ctypes.c_void_p(handle))


def _close_thread_handle(handle: int | None) -> None:
    if handle is None:
        return
    import ctypes  # Windows only

    ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(ctypes.c_void_p(handle))


def _run_worker(request: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
    """Send one request to a fresh worker process and read its answer, killing it at the hard deadline (the time cap
    plus KILL_GRACE_SECONDS from launch) or when it writes more than MAX_WORKER_OUTPUT_BYTES. The process is always
    waited for, so it is never left running, and the wait for its output pipe is bounded (PIPE_JOIN_SECONDS). Its
    stdin, stdout and stderr are new pipes or the null device, never this process's own (the MCP server talks over
    its stdin and stdout)."""
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8", "surrogatepass")
    started = time.monotonic()
    # On Windows the worker gets no console at all (DETACHED_PROCESS): no window flashes up, and it starts about
    # 25 ms sooner than with a hidden one (CREATE_NO_WINDOW).
    try:
        process = subprocess.Popen(_worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    except OSError as error:
        raise TroglyError(f"The query process couldn't start: {error}") from error
    output = bytearray()
    overflow = threading.Event()
    # The reader thread's own handle, for _cancel_blocked_read: talk() opens it, the finally below closes it. Under the
    # lock, so a reader that starts after the close (a stalled thread) sees `closed` and opens none.
    handle_lock = threading.Lock()
    reader: dict[str, Any] = {"handle": None, "closed": False}

    def talk() -> None:
        # This thread owns both pipes and closes them when it ends: closing a pipe from another thread while a read
        # on it is blocked would wait for that read.
        try:
            with handle_lock:
                if not reader["closed"]:
                    reader["handle"] = _open_own_thread_handle()
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except OSError:
                pass  # the worker ended early; its output or exit code says why
            while True:
                chunk = process.stdout.read1(WORKER_READ_CHUNK)
                if not chunk:
                    return
                output.extend(chunk)
                if len(output) > MAX_WORKER_OUTPUT_BYTES:
                    overflow.set()
                    process.kill()
                    return
        except OSError:
            return  # the blocked read was cancelled (_cancel_blocked_read)
        finally:
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass  # the worker was killed with data still in the pipe

    talker = threading.Thread(target=talk, name="knowledge-query-worker-io", daemon=True)
    timed_out = True
    try:
        talker.start()
        talker.join(max(0.0, started + timeout_seconds + KILL_GRACE_SECONDS - time.monotonic()))
        timed_out = talker.is_alive()
    finally:
        try:
            if timed_out:  # also when this thread was interrupted: never leave the worker running
                process.kill()
            process.wait()
            if talker.ident is not None:
                talker.join(PIPE_JOIN_SECONDS)
                if talker.is_alive():  # another process still holds the worker's stdout
                    with handle_lock:
                        _cancel_blocked_read(reader["handle"])
                    talker.join(PIPE_JOIN_SECONDS)
        finally:  # also when a second interrupt lands in the waits above
            with handle_lock:
                reader["closed"] = True
                handle, reader["handle"] = reader["handle"], None
            _close_thread_handle(handle)
    if timed_out:
        raise TroglyError(f"The query ran longer than {timeout_seconds:g} seconds and was stopped. Narrow it down "
                          "(WHERE, LIMIT) or avoid string functions on very long values.")
    if overflow.is_set():
        raise TroglyError(f"The query process sent more than {MAX_WORKER_OUTPUT_BYTES} bytes and was stopped.")
    try:
        response = json.loads(output.decode("utf-8", "surrogatepass"))
    except (UnicodeDecodeError, ValueError):
        response = None
    if not isinstance(response, dict) or not ("answer" in response or "error" in response):
        raise TroglyError(f"The query process ended without an answer (exit code {process.returncode}).")
    if "error" in response:
        raise TroglyError(str(response["error"]))
    return response["answer"]


def query(db_path: Path, sql: str, limit: Any = DEFAULT_LIMIT,
          timeout_seconds: float = TIMEOUT_SECONDS) -> dict[str, Any]:
    """Run one read-only statement in a worker process (see `_run_worker`). The statement and limit are checked here
    first, for a quick refusal, and again inside the worker."""
    try:
        statement = check_sql(sql)
        limit = check_limit(limit)
    except QueryError as error:
        raise TroglyError(str(error)) from None
    exported_at = _recorded_meta(Path(db_path)).get("exported_at")
    answer = _run_worker({"db": str(Path(db_path).resolve()), "sql": statement, "limit": limit,
                          "timeout": timeout_seconds}, timeout_seconds)
    answer["exported_at"] = exported_at
    return answer


def query_knowledge(home: Path, sql: str, limit: Any = DEFAULT_LIMIT) -> dict[str, Any]:
    """Run one read-only SQL statement on the instance's knowledge database, building it first when needed. When a
    needed rebuild fails but an earlier database with this schema version exists, the answer comes from it with
    `stale` and the reason; one with another schema version has a different layout and is never served."""
    json_path = Path(home) / knowledge_tools.KNOWLEDGE_RELATIVE_PATH
    db_path = db_path_for(json_path)
    if not json_path.exists() and not db_path.exists():
        knowledge_tools.export_knowledge(Path(home))
    try:
        ensure_db(json_path)
    except TroglyError as error:
        if not db_path.exists():
            raise
        stored = _recorded_meta(db_path).get("schema_version")
        if stored != str(SCHEMA_VERSION):
            older = stored is not None and stored.isdigit() and int(stored) < SCHEMA_VERSION
            raise TroglyError(f"{error} The previous database has {'an older' if older else 'a different'} layout "
                              "than this version of Trogly reads, so it can't answer either.") from error
        answer = query(db_path, sql, limit)
        answer["stale"] = True
        answer["stale_reason"] = (f"{error} This answer comes from the previous database, built from an earlier "
                                  "knowledge file.")
        return answer
    return query(db_path, sql, limit)


def schema() -> dict[str, Any]:
    return {
        "tables": [{"name": table.name, "description": table.description,
                    "columns": [{"name": c.name, "type": c.type, "description": c.description}
                                for c in table.columns]}
                   for table in TABLES],
        "examples": list(EXAMPLE_QUERIES),
        "notes": [
            "One read-only SELECT (or WITH ... SELECT) per query; at most 1000 rows, 100 columns, 1 MB per value, "
            "LIKE/GLOB patterns of 500 bytes; 5 seconds.",
            "An answer carries at most about 36 KB of JSON; past that `truncated` is true and truncated_reason says "
            "so. Select only the columns you need and filter with WHERE.",
            "Booleans are 0/1. Fractions are 0.16 = 16%. JSON columns end in _json; use json_extract / json_each.",
            "stage_enemies.is_boss is the inferred boss (one per boss stage); game_boss_flag is the game's raw flag.",
            "Region names repeat (Chimera, FoggyForest): join and group by region_id, filter by code where you can.",
        ],
    }
