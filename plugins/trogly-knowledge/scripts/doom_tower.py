"""Doom Tower status: the player's live tower progress joined with the game's static stages.

The Trogly Agent reads the tower from game memory (`--read-doom-tower`, contract `trogly.doom-tower/1`); the static
stage data (floors, waves, enemies, bosses) comes from the knowledge export. This module only joins the two and
applies the player's secret-room strategy. Nothing is written to the game. Stdlib only; `knowledge_mcp.py` is the MCP
wrapper.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import knowledge_tools
from knowledge_tools import Knowledge, TroglyError

CONTRACT = "trogly.doom-tower/1"
DOOM_TOWER_RELATIVE_PATH = Path("data") / "tmp" / "doom-tower.json"
STATE_RELATIVE_PATH = knowledge_tools.STATE_RELATIVE_PATH
READ_TIMEOUT_SECONDS = 120
DEFAULT_RESET_WARNING_HOURS = 72.0

# The strategy the advice encodes. Rules only: it states no rewards or key costs, which the game data doesn't give here.
STRATEGY_RULES = [
    "Do not clear secret rooms while still making progress up the tower.",
    "When stuck on a floor, farm the open secret rooms: they give silver keys.",
    "Spend silver keys on the highest boss floor that can be farmed.",
    "Always clear the open secret rooms before the rotation resets.",
]
FARMABLE_UNKNOWN_REASON = ("The floors could not be matched to the static stage data, so the highest farmable boss "
                           "floor is unknown (see missing).")

Runner = Callable[[Path, Path], None]


def doom_tower_status(
    home: Path | None = None,
    refresh: bool = True,
    stuck: bool | None = None,
    reset_warning_hours: float = DEFAULT_RESET_WARNING_HOURS,
    now: datetime | None = None,
    knowledge: Knowledge | None = None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    # Written so NaN is refused too: a NaN threshold would silently never warn.
    if not reset_warning_hours >= 0:
        raise TroglyError(f"reset_warning_hours must be 0 or more, not {reset_warning_hours}.")
    home = home or knowledge_tools.instance_home()
    now = now or datetime.now(timezone.utc)
    path = home / DOOM_TOWER_RELATIVE_PATH
    warnings: list[str] = []
    if refresh:
        try:
            (runner or run_agent)(home, path)
        except TroglyError as error:
            if not path.exists():
                raise
            warnings.append(f"Could not read the game now ({error}). Using the last saved Doom Tower read.")
    if not path.exists():
        raise TroglyError("No Doom Tower read saved yet. Run doom_tower_status with refresh on, with RAID open.")
    try:
        with path.open(encoding="utf-8-sig") as handle:
            tower = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise TroglyError(f"The saved Doom Tower read could not be read ({error}). Run doom_tower_status with refresh on, with RAID open.") from error
    if not isinstance(tower, dict) or tower.get("contract") != CONTRACT:
        raise TroglyError(f"The Doom Tower file is not the {CONTRACT} contract. Update the Trogly Agent.")

    missing: list[dict[str, str]] = []
    if knowledge is None:
        try:
            knowledge = Knowledge.load(home)
        except (TroglyError, OSError, ValueError) as error:
            # ValueError covers a corrupt knowledge file (json.JSONDecodeError). The live read is still returned.
            missing.append({"field": "static_data", "reason": f"Static stage data is unavailable: {error}"})

    rotation, hours_left = _rotation(tower.get("rotation"), now, missing)
    region = _static_region(knowledge, tower.get("rotation"), missing)
    secret_rooms = tower.get("secret_rooms") or []
    difficulties = [_difficulty(entry, region, secret_rooms, missing) for entry in tower.get("difficulties") or []]
    # The Agent lists rotation.ends_at as unknown. With a rotation read, this module either derives it or adds its own
    # entry saying why it couldn't, so the Agent's entry only stays when there is no rotation at all.
    agent_missing = [m for m in tower.get("missing") or []
                     if not (m.get("field") == "rotation.ends_at" and rotation is not None)]
    keys = tower.get("keys") or {}
    stale = _stale_reason(tower.get("read_at"), rotation)
    advice = _advice(difficulties, keys, stuck, reset_warning_hours, hours_left, stale)
    return {
        "read_at": tower.get("read_at"),
        "warnings": warnings,
        "rotation": rotation,
        "selected_difficulty": tower.get("selected_difficulty"),
        "difficulties": difficulties,
        "keys": {"gold": keys.get("gold"), "silver": keys.get("silver"),
                 "refilled_at": keys.get("refilled_at"), "refill_days": keys.get("refill_days")},
        "secret_room_advice": advice,
        # The Agent's entry first: for a field both report (rotation) it says why, such as a memory layout error;
        # this module's entry for the same field is generic.
        "missing": _one_per_field([*agent_missing, *missing]),
    }


def _one_per_field(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first entry for each field: the Agent and this module can both report the same gap."""
    seen: set[Any] = set()
    unique = []
    for entry in entries:
        if entry.get("field") not in seen:
            seen.add(entry.get("field"))
            unique.append(entry)
    return unique


def _rotation(raw: dict[str, Any] | None, now: datetime, missing: list[dict[str, str]]) -> tuple[dict[str, Any] | None, float | None]:
    """The rotation view and the unrounded hours left, clamped at 0 once the rotation has ended (the view's `ended`
    says so). Rounding is for display only."""
    if not raw:
        missing.append({"field": "rotation", "reason": "The Agent read no open rotation."})
        return None, None
    started = _parse_time(raw.get("updated_at"))
    ends = None
    minutes = raw.get("duration_minutes")
    ends_reason = None
    if started is not None and isinstance(minutes, (int, float)) and minutes > 0:
        ends = started + timedelta(minutes=minutes)
    else:
        ends_reason = "The game stores only when the rotation changed and how long it lasts; one of those is missing."
        missing.append({"field": "rotation.ends_at", "reason": ends_reason})
    view: dict[str, Any] = {
        "code": raw.get("code"),
        "region_id": raw.get("region_id"),
        "started": _format_time(started),
        "ends_at": _format_time(ends),
        "ends_at_derived": ends is not None,
        "days_left": None,
        "hours_left": None,
    }
    if ends_reason:
        view["ends_at_reason"] = ends_reason
    hours_left = None
    if ends is not None:
        unclamped_hours = (ends - now).total_seconds() / 3600
        hours_left = max(unclamped_hours, 0.0)
        view["hours_left"] = round(hours_left, 1)
        view["days_left"] = round(hours_left / 24, 1)
        if unclamped_hours < 0:
            view["ended"] = True
    return view, hours_left


def _stale_reason(read_at: Any, rotation: dict[str, Any] | None) -> str | None:
    """Why this read can't be trusted for advice: the rotation it describes has ended or was replaced since."""
    if rotation is None:
        return None
    if rotation.get("ended"):
        return "The derived end of this rotation has passed, so the game has probably rotated since this read."
    read = _parse_time(read_at)
    started = _parse_time(rotation.get("started"))
    if read is not None and started is not None and read < started:
        return "This read is older than the rotation's start time, so it describes an earlier rotation."
    return None


def _static_region(knowledge: Knowledge | None, rotation: dict[str, Any] | None, missing: list[dict[str, str]]) -> dict[str, Any] | None:
    if knowledge is None or not rotation:
        return None
    region_id = rotation.get("region_id")
    for region in knowledge.raw.get("regions") or []:
        if region.get("id") == region_id:
            return region
    missing.append({"field": "static.region", "reason": f"Region {region_id} is not in the knowledge export. Try refresh_knowledge."})
    return None


def _difficulty(entry: dict[str, Any], region: dict[str, Any] | None, secret_rooms: list[dict[str, Any]],
                missing: list[dict[str, str]]) -> dict[str, Any]:
    name = entry.get("difficulty")
    floors = entry.get("floors")
    stages: dict[int, dict[str, Any]] = {}
    listed: list[dict[str, Any]] = []
    if region is not None:
        listed = (region.get("difficulties") or {}).get(name) or []
        if not listed:
            missing.append({"field": f"static.{name}", "reason": f"The knowledge export has no {name} stages for this rotation."})
        stages = {stage["id"]: stage for stage in listed}
    mine = [room for room in secret_rooms if room.get("difficulty") == name]
    if entry.get("highest_floor_cleared") is None:
        missing.append({"field": f"{name}.highest_floor_cleared",
                        "reason": "The Agent gave no highest cleared floor, so the highest farmable boss floor is unknown."})
    if entry.get("next_floor") is not None and entry.get("next_stage_id") is None:
        missing.append({"field": f"{name}.next_stage_id",
                        "reason": f"The Agent gave no stage for floor {entry['next_floor']}, so its waves and boss are unknown."})
    floor_list, room_numbers = _floor_list(entry, listed, mine, floors, missing)
    view: dict[str, Any] = {
        "difficulty": name,
        "floors": floors,
        "highest_floor_cleared": entry.get("highest_floor_cleared"),
        "complete": bool(entry.get("complete")),
        "last_played_floor": entry.get("last_played_floor"),
        "next_floor": None,
        "highest_boss_floor_cleared": None,
        # False when the floors could not be matched to the static stages (no static data, unknown region, mismatch,
        # no highest cleared floor): then no boss floor can be named, which is not the same as none being cleared.
        "floor_map_known": floor_list is not None,
    }
    if entry.get("next_floor") is not None:
        view["next_floor"] = _floor_view(entry["next_floor"], entry.get("next_stage_id"), stages, f"{name} next floor", missing, with_waves=True)
    view["highest_boss_floor_cleared"] = _highest_boss(entry, floor_list, stages, missing)
    view["secret_rooms"] = _secret_rooms(mine, room_numbers, stages, missing)
    return view


def _floor_list(entry: dict[str, Any], listed: list[dict[str, Any]], rooms: list[dict[str, Any]], floors: int | None,
                missing: list[dict[str, str]]) -> tuple[list[dict[str, Any]] | None, dict[int, int]]:
    """Floors exactly as the Agent builds them: the static stage list in order with the secret-room stages (the ids the
    Agent lists as rooms) removed; floor n is item n-1. Checked against the Agent's own stage ids; any mismatch gives no
    floor list rather than a guessed one. Also returns each secret room's number, its position among the rooms."""
    if not listed:
        return None, {}
    room_ids = {room["stage_id"] for room in rooms}
    floor_list = [stage for stage in listed if stage["id"] not in room_ids]
    room_numbers = {stage["id"]: index for index, stage in enumerate((s for s in listed if s["id"] in room_ids), start=1)}
    highest = entry.get("highest_floor_cleared")
    if highest is None:
        # No floor to search down from: the farmable boss floor is unknown, not none (_difficulty reports the gap).
        return None, room_numbers
    name = entry.get("difficulty")
    problems = []
    if floors and len(floor_list) != floors:
        problems.append(f"the static list has {len(floor_list)} floors after removing secret rooms, the Agent counts {floors}")
    for floor, stage_id, label in ((highest, entry.get("highest_cleared_stage_id"), "highest cleared"),
                                   (entry.get("next_floor") or 0, entry.get("next_stage_id"), "next")):
        if floor > len(floor_list):
            problems.append(f"floor {floor} ({label}) is beyond the {len(floor_list)} static floors")
        elif floor >= 1 and stage_id is not None and floor_list[floor - 1]["id"] != stage_id:
            problems.append(f"floor {floor} ({label}) is stage {stage_id} for the Agent but not in the static list")
    if problems:
        missing.append({"field": f"static.{name}.floors", "reason": "Static floors do not match the Agent's: " + "; ".join(problems) + "."})
        return None, room_numbers
    return floor_list, room_numbers


def _floor_view(floor: int, stage_id: int | None, stages: dict[int, dict[str, Any]], label: str,
                missing: list[dict[str, str]], with_waves: bool) -> dict[str, Any]:
    view: dict[str, Any] = {"floor": floor, "stage_id": stage_id, "stage_number": None}
    stage = stages.get(stage_id)
    if stage is None:
        # A null stage id is the Agent's gap, reported by _difficulty; only a real id can be missing from the export.
        if stages and stage_id is not None:
            missing.append({"field": f"static.stage.{stage_id}", "reason": f"The {label} (stage {stage_id}) is not in the knowledge export."})
        view.update({"is_boss_floor": None, "boss": None, "waves": None})
        return view
    view["stage_number"] = _stage_number(stage, label, missing)
    boss = _boss(stage)
    view["is_boss_floor"] = _is_boss_stage(stage)
    view["boss"] = boss
    if with_waves:
        view["waves"] = _waves(stage)
    return view


def _wave_enemies(enemies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for enemy in enemies:
        counts[enemy.get("name")] = counts.get(enemy.get("name"), 0) + 1
    return [{"name": name, "count": count} for name, count in counts.items()]


def _waves(stage: dict[str, Any]) -> list[dict[str, Any]]:
    enemies = stage.get("enemies") or []
    return [{"wave": wave, "enemies": _wave_enemies([e for e in enemies if e.get("wave", 0) == wave])}
            for wave in sorted({e.get("wave", 0) for e in enemies})]


def _boss(stage: dict[str, Any]) -> dict[str, Any] | None:
    """The boss by knowledge_tools' rule (flagged enemies, else the strongest enemy of the last wave on a boss stage),
    with its wave's enemies so a reader can check the pick. `name_inferred` is true when the game flagged no enemy."""
    type_ids = knowledge_tools.stage_boss_type_ids(stage)
    if not type_ids:
        return None
    enemies = stage.get("enemies") or []
    # The boss's type can also appear unflagged in an earlier wave, so pick the slot, not the first of the type.
    flagged = next((e for e in enemies if e.get("is_boss")), None)
    if flagged is not None:
        boss = flagged
    else:
        # The same enemy knowledge_tools.stage_boss_type_ids infers: the strongest of the last wave.
        last_wave = max(e.get("wave", 0) for e in enemies)
        boss = max((e for e in enemies if e.get("wave", 0) == last_wave), key=lambda e: e.get("level", 0))
    return {
        "name": boss.get("name"),
        "wave": boss.get("wave"),
        "name_inferred": flagged is None,
        "wave_enemies": _wave_enemies([e for e in enemies if e.get("wave") == boss.get("wave")]),
    }


def _is_boss_stage(stage: dict[str, Any]) -> bool:
    """The static data marks the stage as a boss stage, or flags a boss enemy on it (the flag alone is enough)."""
    return bool(stage.get("has_boss")) or any(e.get("is_boss") for e in stage.get("enemies") or [])


def _highest_boss(entry: dict[str, Any], floor_list: list[dict[str, Any]] | None, stages: dict[int, dict[str, Any]],
                  missing: list[dict[str, str]]) -> dict[str, Any] | None:
    if floor_list is None:
        return None
    # _floor_list gives no list when the highest floor is null or beyond it, so every floor here is in the list.
    for floor in range(entry["highest_floor_cleared"], 0, -1):
        stage = floor_list[floor - 1]
        if _is_boss_stage(stage):
            return _floor_view(floor, stage["id"], stages, f"{entry.get('difficulty')} boss floor", missing, with_waves=False)
    return None


def _secret_rooms(mine: list[dict[str, Any]], room_numbers: dict[int, int], stages: dict[int, dict[str, Any]],
                  missing: list[dict[str, str]]) -> dict[str, Any]:
    open_unpassed = []
    for room in sorted((r for r in mine if r.get("opened") and not r.get("passed")), key=lambda r: r["stage_id"]):
        stage = stages.get(room["stage_id"])
        if stages and stage is None:
            missing.append({"field": f"static.stage.{room['stage_id']}", "reason": f"Secret room stage {room['stage_id']} is not in the knowledge export."})
        open_unpassed.append({
            "stage_id": room["stage_id"],
            "stage_number": _stage_number(stage, f"secret room (stage {room['stage_id']})", missing) if stage else None,
            "room": room_numbers.get(room["stage_id"]),
            "opens_after_floor": room.get("open_floor"),
        })
    return {
        "open_unpassed": open_unpassed,
        "counts": {
            "total": len(mine),
            "seen": sum(1 for r in mine if r.get("seen")),
            "opened": sum(1 for r in mine if r.get("opened")),
            "passed": sum(1 for r in mine if r.get("passed")),
            "open_unpassed": len(open_unpassed),
        },
    }


def _stage_number(stage: dict[str, Any], label: str, missing: list[dict[str, str]]) -> int | None:
    """The stage's own number in its region and difficulty, as the static data gives it: the `stage` find_stage takes.
    Never derived from floor counts, which skip the secret rooms the game numbers among the floors."""
    number = stage.get("number")
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    missing.append({"field": f"static.stage.{stage.get('id')}.number", "reason": f"The knowledge export gives no stage number for the {label}."})
    return None


def _advice(difficulties: list[dict[str, Any]], keys: dict[str, Any], stuck: bool | None, threshold: float,
            hours_left: float | None, stale: str | None) -> dict[str, Any]:
    """The secret-room advice block.

    `farmable_boss_floors` maps each difficulty to one of three values:
    the highest cleared boss floor (a floor view with `floor`, `stage_id`, `stage_number` and `boss`);
    null when the floor map is known and no boss floor has been cleared yet;
    `{"unknown": true, "reason": ...}` when the floors could not be matched to the static stage data
    (`floor_map_known` false on the difficulty; see `missing`), so a farmable boss may exist that nobody can name.
    """
    open_count = sum(d["secret_rooms"]["counts"]["open_unpassed"] for d in difficulties)
    reset_warning = hours_left is not None and hours_left <= threshold and open_count > 0
    all_complete = bool(difficulties) and all(d["complete"] for d in difficulties)
    if stuck is not None:
        stuck_now, stuck_source = stuck, "player"
    elif all_complete:
        stuck_now, stuck_source = True, "tower_complete"
    else:
        stuck_now, stuck_source = None, None
    silver = keys.get("silver") or 0
    farmable = {d["difficulty"]: d["highest_boss_floor_cleared"] if d["floor_map_known"]
                else {"unknown": True, "reason": FARMABLE_UNKNOWN_REASON} for d in difficulties}
    has_farmable_boss = any(d["highest_boss_floor_cleared"] is not None for d in difficulties)
    # A difficulty whose floors couldn't be matched to the static data may have a farmable boss nobody can name.
    farmable_unknown = any(not d["floor_map_known"] for d in difficulties)
    why_stuck = "Stuck" if stuck_source == "player" else "Every difficulty is complete, so nothing is left to climb (treated as stuck)"

    if stale:
        recommendation = "refresh_needed"
        reason = f"{stale} Read the game again (refresh on, RAID open) before acting on this."
    elif reset_warning:
        recommendation = "farm_secret_rooms"
        reason = f"The rotation ends in {round(hours_left, 1)} hours (warning at {threshold:g} or fewer) and {open_count} open secret room(s) are not passed."
    elif stuck_now and open_count > 0:
        recommendation = "farm_secret_rooms"
        reason = f"{why_stuck}, and open secret rooms remain to farm."
    elif stuck_now and silver > 0 and has_farmable_boss:
        recommendation = "spend_silver_keys"
        reason = f"{why_stuck}, no open secret rooms to farm, and silver keys are held."
    elif stuck_now and silver > 0 and farmable_unknown:
        recommendation = "spend_silver_keys"
        reason = (f"{why_stuck}, no open secret rooms to farm, and silver keys are held. The highest farmable boss "
                  "floor is unknown because the floors could not be matched to the stage data (see missing).")
    elif stuck_now and silver > 0:
        recommendation = "no_farmable_boss"
        reason = f"{why_stuck} and silver keys are held, but no boss floor has been cleared yet to spend them on."
    elif stuck_now:
        recommendation = "nothing_open"
        reason = f"{why_stuck}, but no secret room is open and no silver keys are held."
    else:
        recommendation = "progress"
        if all_complete:
            # Only reachable with stuck=False: a complete tower with stuck left empty counts as stuck.
            reason = ("Every difficulty is complete, but the player says they are not stuck: leave secret rooms "
                      "until stuck or the reset is close.")
        elif stuck is not None:
            reason = "Not marked stuck: keep climbing and leave secret rooms until stuck or the reset is close."
        else:
            reason = "Nothing in the game data says the player is stuck: keep climbing unless the player says otherwise."
    return {
        "recommendation": recommendation,
        "reason": reason,
        "reset_warning": reset_warning,
        "reset_warning_hours": threshold,
        "stuck": stuck_now,
        "stuck_source": stuck_source,
        "open_unpassed_total": open_count,
        "farmable_boss_floors": farmable,
        "rules": STRATEGY_RULES,
    }


def run_agent(home: Path, output: Path) -> None:
    configured = knowledge_tools._agent_path(home)
    output.parent.mkdir(parents=True, exist_ok=True)
    command = ["dotnet", "run", "--project", str(configured), "--"] if configured.suffix == ".csproj" else [str(configured)]
    try:
        completed = subprocess.run(
            [*command, "--read-doom-tower", str(output)],
            capture_output=True, text=True, timeout=READ_TIMEOUT_SECONDS, check=False,
            env={**os.environ, "TROGLY_STATE_OUTPUT": str(home / STATE_RELATIVE_PATH)},
        )
    except subprocess.TimeoutExpired as error:
        raise TroglyError(f"The Agent did not answer within {READ_TIMEOUT_SECONDS} seconds.") from error
    except OSError as error:
        raise TroglyError(f"The Agent could not be started ({error}). Check the path saved with set_agent_path.") from error
    try:
        result = json.loads(completed.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as error:
        tail = "\n".join((completed.stderr or completed.stdout).strip().splitlines()[-6:])
        raise TroglyError(f"The Agent returned something Trogly couldn't read. Is it up to date?\n{tail}") from error
    if isinstance(result, dict) and "error" in result:
        raise TroglyError(result["error"])
    if completed.returncode != 0:
        raise TroglyError(f"The Agent stopped with exit code {completed.returncode} while reading the Doom Tower.")


def _parse_time(value: Any) -> datetime | None:
    """An ISO 8601 time; naive times are UTC. Python 3.11+ (the marketplace minimum) reads a trailing Z and .NET's
    seven fraction digits itself."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _format_time(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None
