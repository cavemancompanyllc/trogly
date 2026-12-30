import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import doom_tower  # noqa: E402
from doom_tower import doom_tower_status  # noqa: E402
from knowledge_tools import Knowledge, TroglyError  # noqa: E402

REGION = 900
FLOORS = 10
NOW = datetime(2030, 1, 10, 0, 0, tzinfo=timezone.utc)


TYPE_IDS = {"Imp": 1, "Wisp": 2, "Boss Five": 3, "Boss Ten": 4, "Minion": 5}


def enemy(wave, name, is_boss=False, level=100):
    return {"wave": wave, "type_id": TYPE_IDS[name], "name": name, "stars": 6, "level": level, "is_boss": is_boss}


def stage(number, boss_name=None, flagged=False):
    enemies = [enemy(1, "Imp"), enemy(1, "Imp"), enemy(1, "Wisp"), enemy(2, "Imp")]
    modifiers = []
    if boss_name:
        enemies += [enemy(3, boss_name, flagged, level=200), enemy(3, "Minion")]
        modifiers = [{"wave": 3, "stat": "Speed", "value": 50, "absolute": True, "boss_only": True}]
    return {"id": 9000000 + number, "number": number, "champion_slots": 5, "has_boss": bool(boss_name),
            "enemies": enemies, "modifiers": modifiers}


def knowledge_raw(interleaved=False):
    stages = [stage(n) for n in range(1, FLOORS + 1)]
    stages[4] = stage(5, "Boss Five")
    stages[9] = stage(10, "Boss Ten", flagged=True)
    rooms = [stage(11), stage(12)]  # secret rooms 1 and 2 (stage ids 9000011 and 9000012)
    if interleaved:
        # The game lists rooms among the floors, and their `number` is not floor-ordered.
        stages = stages[:3] + [rooms[0]] + stages[3:6] + [rooms[1]] + stages[6:]
        for index, item in enumerate(stages, start=1):
            item["number"] = index
    else:
        stages += rooms
    return {"regions": [{"id": REGION, "code": "DoomTowerX", "name": "DoomTowerX", "area": "DoomTower",
                         "difficulties": {"Hard": stages}}]}


NO_OPEN = [
    {"stage_id": 9000011, "difficulty": "Hard", "open_stage_id": 9000003, "open_floor": 3, "opened": True, "passed": True, "seen": True},
    {"stage_id": 9000012, "difficulty": "Hard", "open_stage_id": 9000006, "open_floor": 6, "opened": False, "passed": False, "seen": False},
]


def tower_file(highest=7, secret=None, **overrides):
    complete = highest >= FLOORS
    data = {
        "contract": "trogly.doom-tower/1",
        "read_at": "2030-01-10T00:00:00Z",
        "rotation": {"region_id": REGION, "code": "DoomTowerX", "updated_at": "2030-01-01T00:00:00Z",
                     "duration_minutes": 14 * 24 * 60},
        "selected_difficulty": "Hard",
        "difficulties": [{
            "difficulty": "Hard", "difficulty_id": 2, "floors": FLOORS, "highest_floor_cleared": highest,
            "highest_cleared_stage_id": 9000000 + highest, "next_floor": None if complete else highest + 1,
            "next_stage_id": None if complete else 9000000 + highest + 1, "complete": complete,
            "last_played_floor": highest,
        }],
        "secret_rooms": secret if secret is not None else [
            {"stage_id": 9000011, "difficulty": "Hard", "open_stage_id": 9000003, "open_floor": 3, "opened": True, "passed": False, "seen": True},
            {"stage_id": 9000012, "difficulty": "Hard", "open_stage_id": 9000006, "open_floor": 6, "opened": True, "passed": True, "seen": True},
        ],
        "keys": {"gold": 4, "silver": 6, "refilled_at": "2030-01-10T00:00:00Z", "refill_days": 1},
        "missing": [{"field": "rotation.ends_at", "reason": "The game stores no end."}],
    }
    data.update(overrides)
    return data


class FakeAgent:
    def __init__(self, data=None, error=None):
        self.data, self.error, self.calls = data, error, 0

    def __call__(self, home, output):
        self.calls += 1
        if self.error:
            raise TroglyError(self.error)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.data), encoding="utf-8")


@pytest.fixture
def knowledge(tmp_path):
    return Knowledge(knowledge_raw(), tmp_path / "knowledge.json")


def status(tmp_path, knowledge, data=None, **kwargs):
    kwargs.setdefault("now", NOW)
    return doom_tower_status(home=tmp_path, knowledge=knowledge, runner=FakeAgent(data or tower_file()), **kwargs)


def test_next_floor_joins_static_waves(tmp_path, knowledge):
    next_floor = status(tmp_path, knowledge)["difficulties"][0]["next_floor"]
    assert next_floor["floor"] == 8 and next_floor["stage_id"] == 9000008
    assert next_floor["waves"] == [
        {"wave": 1, "enemies": [{"name": "Imp", "count": 2}, {"name": "Wisp", "count": 1}]},
        {"wave": 2, "enemies": [{"name": "Imp", "count": 1}]},
    ]
    assert next_floor["is_boss_floor"] is False and next_floor["boss"] is None


def test_boss_floor_comes_from_static_data_not_floor_numbers(tmp_path, knowledge):
    # Floor 5 is a boss floor in the fixture and floor 6 is not; floor numbers alone say nothing.
    data = tower_file(highest=4)
    next_floor = status(tmp_path, knowledge, data)["difficulties"][0]["next_floor"]
    assert next_floor["is_boss_floor"] is True
    assert next_floor["boss"]["name"] == "Boss Five" and next_floor["boss"]["name_inferred"] is True


def test_flagged_boss_enemy_is_named_without_inference(tmp_path, knowledge):
    data = tower_file(highest=9)
    boss = status(tmp_path, knowledge, data)["difficulties"][0]["next_floor"]["boss"]
    assert boss["name"] == "Boss Ten" and boss["wave"] == 3 and boss["name_inferred"] is False


def test_highest_farmable_boss_is_the_highest_cleared_boss_floor(tmp_path, knowledge):
    view = status(tmp_path, knowledge, tower_file(highest=9))["difficulties"][0]["highest_boss_floor_cleared"]
    assert view["floor"] == 5 and view["stage_id"] == 9000005 and view["boss"]["name"] == "Boss Five"
    # Floor 10 is a boss floor but not cleared yet, so it must not be offered.
    assert status(tmp_path, knowledge, tower_file(highest=4))["difficulties"][0]["highest_boss_floor_cleared"] is None


def test_complete_tower_has_no_next_floor(tmp_path, knowledge):
    result = status(tmp_path, knowledge, tower_file(highest=10))
    difficulty = result["difficulties"][0]
    assert difficulty["complete"] is True and difficulty["next_floor"] is None
    assert difficulty["highest_boss_floor_cleared"]["floor"] == 10
    # No next floor means no next stage id is expected: nothing is missing.
    assert result["missing"] == []


def test_ends_at_is_derived_and_marked(tmp_path, knowledge):
    rotation = status(tmp_path, knowledge)["rotation"]
    assert rotation["started"] == "2030-01-01T00:00:00Z"
    assert rotation["ends_at"] == "2030-01-15T00:00:00Z" and rotation["ends_at_derived"] is True
    assert rotation["hours_left"] == 120.0 and rotation["days_left"] == 5.0
    assert "ends_at_reason" not in rotation and "ended" not in rotation


def test_complete_join_reports_nothing_missing(tmp_path, knowledge):
    assert status(tmp_path, knowledge)["missing"] == []


def test_derived_end_removes_the_agents_ends_at_missing_entry(tmp_path, knowledge):
    assert all(m["field"] != "rotation.ends_at" for m in status(tmp_path, knowledge)["missing"])


def test_ends_at_null_with_reason_when_duration_missing(tmp_path, knowledge):
    data = tower_file()
    del data["rotation"]["duration_minutes"]
    result = status(tmp_path, knowledge, data)
    assert result["rotation"]["ends_at"] is None and result["rotation"]["hours_left"] is None
    assert "ends_at_reason" in result["rotation"]
    assert any(m["field"] == "rotation.ends_at" for m in result["missing"])
    assert result["secret_room_advice"]["reset_warning"] is False


def test_time_with_seven_fraction_digits_parses(tmp_path, knowledge):
    data = tower_file()
    data["rotation"]["updated_at"] = "2030-01-01T00:00:00.1234567Z"
    assert status(tmp_path, knowledge, data)["rotation"]["started"] == "2030-01-01T00:00:00Z"


def test_ended_rotation_clamps_hours_and_asks_for_a_fresh_read(tmp_path, knowledge):
    result = status(tmp_path, knowledge, now=datetime(2030, 2, 1, tzinfo=timezone.utc), stuck=True)
    assert result["rotation"]["hours_left"] == 0.0 and result["rotation"]["ended"] is True
    advice = result["secret_room_advice"]
    assert advice["reset_warning"] is True and advice["recommendation"] == "refresh_needed"
    assert "rotated" in advice["reason"]


def test_read_older_than_rotation_start_asks_for_a_fresh_read(tmp_path, knowledge):
    data = tower_file(read_at="2029-12-31T00:00:00Z")
    advice = status(tmp_path, knowledge, data, stuck=True)["secret_room_advice"]
    assert advice["recommendation"] == "refresh_needed" and "earlier rotation" in advice["reason"]
    fresh = status(tmp_path, knowledge, tower_file(read_at="2030-01-01T00:00:00Z"), stuck=True)["secret_room_advice"]
    assert fresh["recommendation"] == "farm_secret_rooms"


def test_unparseable_read_at_does_not_block_advice(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, tower_file(read_at="soon"), stuck=True)["secret_room_advice"]
    assert advice["recommendation"] == "farm_secret_rooms"


def test_stale_saved_read_after_failed_refresh_asks_for_a_fresh_read(tmp_path, knowledge):
    status(tmp_path, knowledge)
    result = doom_tower_status(home=tmp_path, knowledge=knowledge, runner=FakeAgent(error="RAID is closed"),
                               now=datetime(2030, 2, 1, tzinfo=timezone.utc), stuck=True)
    assert result["warnings"] and result["secret_room_advice"]["recommendation"] == "refresh_needed"


def test_secret_rooms_list_only_open_unpassed_with_room_number(tmp_path, knowledge):
    rooms = status(tmp_path, knowledge)["difficulties"][0]["secret_rooms"]
    assert rooms["open_unpassed"] == [{"stage_id": 9000011, "stage_number": 11, "room": 1, "opens_after_floor": 3}]
    assert rooms["counts"] == {"total": 2, "seen": 2, "opened": 2, "passed": 1, "open_unpassed": 1}


def test_closed_room_is_not_listed_as_open(tmp_path, knowledge):
    secret = [{"stage_id": 9000011, "difficulty": "Hard", "open_stage_id": 9000003, "open_floor": 3,
               "opened": False, "passed": False, "seen": False}]
    rooms = status(tmp_path, knowledge, tower_file(secret=secret))["difficulties"][0]["secret_rooms"]
    assert rooms["open_unpassed"] == []
    assert rooms["counts"] == {"total": 1, "seen": 0, "opened": 0, "passed": 0, "open_unpassed": 0}


def test_keys_pass_through(tmp_path, knowledge):
    assert status(tmp_path, knowledge)["keys"] == {
        "gold": 4, "silver": 6, "refilled_at": "2030-01-10T00:00:00Z", "refill_days": 1}


@pytest.mark.parametrize("hours,warns", [(71.9, True), (72.0, True), (72.03, False), (72.1, False)])
def test_reset_warning_threshold_boundary(tmp_path, knowledge, hours, warns):
    data = tower_file()
    data["rotation"]["duration_minutes"] = round((9 * 24 + hours) * 60)
    result = status(tmp_path, knowledge, data)
    assert result["secret_room_advice"]["reset_warning"] is warns
    assert result["secret_room_advice"]["recommendation"] == ("farm_secret_rooms" if warns else "progress")


def test_reset_warning_threshold_is_a_parameter(tmp_path, knowledge):
    assert status(tmp_path, knowledge, reset_warning_hours=130)["secret_room_advice"]["reset_warning"] is True
    assert status(tmp_path, knowledge, reset_warning_hours=72)["secret_room_advice"]["reset_warning"] is False


def test_no_reset_warning_without_open_rooms(tmp_path, knowledge):
    data = tower_file(secret=NO_OPEN)
    data["rotation"]["duration_minutes"] = 9 * 24 * 60 + 60
    advice = status(tmp_path, knowledge, data)["secret_room_advice"]
    assert advice["reset_warning"] is False and advice["recommendation"] == "progress"


def test_stuck_unknown_keeps_progress(tmp_path, knowledge):
    advice = status(tmp_path, knowledge)["secret_room_advice"]
    assert advice["recommendation"] == "progress" and advice["stuck"] is None and advice["stuck_source"] is None


def test_stuck_false_keeps_progress(tmp_path, knowledge):
    assert status(tmp_path, knowledge, stuck=False)["secret_room_advice"]["recommendation"] == "progress"


def test_stuck_true_with_open_rooms_farms_them(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, stuck=True)["secret_room_advice"]
    assert advice["recommendation"] == "farm_secret_rooms" and advice["reset_warning"] is False


def test_stuck_without_open_rooms_spends_silver_keys_else_nothing_open(tmp_path, knowledge):
    assert status(tmp_path, knowledge, tower_file(secret=NO_OPEN), stuck=True)["secret_room_advice"]["recommendation"] == "spend_silver_keys"
    data = tower_file(secret=NO_OPEN)
    data["keys"]["silver"] = 0
    assert status(tmp_path, knowledge, data, stuck=True)["secret_room_advice"]["recommendation"] == "nothing_open"


def test_complete_tower_counts_as_stuck_unless_told_otherwise(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, tower_file(highest=10))["secret_room_advice"]
    assert advice["recommendation"] == "farm_secret_rooms"
    assert advice["stuck"] is True and advice["stuck_source"] == "tower_complete"
    assert "Every difficulty is complete" in advice["reason"]
    told = status(tmp_path, knowledge, tower_file(highest=10), stuck=False)["secret_room_advice"]
    assert told["recommendation"] == "progress" and told["stuck"] is False and told["stuck_source"] == "player"
    assert "Every difficulty is complete" in told["reason"] and "keep climbing" not in told["reason"]


def test_stuck_false_on_unfinished_tower_says_keep_climbing(tmp_path, knowledge):
    reason = status(tmp_path, knowledge, stuck=False)["secret_room_advice"]["reason"]
    assert reason.startswith("Not marked stuck") and "keep climbing" in reason


def test_complete_tower_without_open_rooms_spends_silver_keys(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, tower_file(highest=10, secret=NO_OPEN))["secret_room_advice"]
    assert advice["recommendation"] == "spend_silver_keys" and advice["reason"].startswith("Every difficulty is complete")


def test_one_unfinished_difficulty_is_not_a_complete_tower(tmp_path, knowledge):
    data = tower_file(highest=10)
    data["difficulties"].append({**data["difficulties"][0], "difficulty": "Normal", "complete": False})
    advice = status(tmp_path, knowledge, data)["secret_room_advice"]
    assert advice["stuck"] is None and advice["recommendation"] == "progress"


def test_no_difficulties_is_not_a_complete_tower(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, tower_file(difficulties=[]))["secret_room_advice"]
    assert advice["stuck"] is None and advice["recommendation"] == "progress"


def test_player_stuck_is_sourced_to_the_player(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, stuck=True)["secret_room_advice"]
    assert advice["stuck"] is True and advice["stuck_source"] == "player" and advice["reason"].startswith("Stuck")


def test_silver_keys_need_a_farmable_boss_to_spend_on(tmp_path, knowledge):
    # Highest 3: no boss floor cleared yet (floor 5 is the first), so there is nothing to spend silver keys on.
    advice = status(tmp_path, knowledge, tower_file(highest=3, secret=NO_OPEN), stuck=True)["secret_room_advice"]
    assert advice["recommendation"] == "no_farmable_boss"
    with_boss = status(tmp_path, knowledge, tower_file(highest=6, secret=NO_OPEN), stuck=True)["secret_room_advice"]
    assert with_boss["recommendation"] == "spend_silver_keys"


def test_unknown_floor_map_does_not_claim_no_boss_was_cleared(tmp_path, knowledge):
    data = tower_file(highest=9, secret=NO_OPEN)
    data["rotation"]["region_id"] = 1
    result = status(tmp_path, knowledge, data, stuck=True)
    assert result["difficulties"][0]["floor_map_known"] is False
    advice = result["secret_room_advice"]
    assert advice["recommendation"] == "spend_silver_keys"
    assert "unknown" in advice["reason"] and "no boss floor has been cleared" not in advice["reason"]
    assert any(m["field"] == "static.region" for m in result["missing"])
    assert advice["farmable_boss_floors"]["Hard"] == {"unknown": True, "reason": doom_tower.FARMABLE_UNKNOWN_REASON}


def test_farmable_boss_floor_is_null_only_when_none_is_cleared(tmp_path, knowledge):
    farmable = status(tmp_path, knowledge, tower_file(highest=3))["secret_room_advice"]["farmable_boss_floors"]
    assert farmable == {"Hard": None}


def test_unknown_floor_map_without_silver_keys_is_nothing_open(tmp_path, knowledge):
    data = tower_file(highest=9, secret=NO_OPEN)
    data["rotation"]["region_id"] = 1
    data["keys"]["silver"] = 0
    assert status(tmp_path, knowledge, data, stuck=True)["secret_room_advice"]["recommendation"] == "nothing_open"


def test_boss_inferred_from_the_last_wave_even_if_its_type_shows_earlier(tmp_path):
    # Boss Five is unflagged and also sits in wave 1: the boss is the wave-3 one, as knowledge_tools infers it.
    raw = knowledge_raw()
    floor_five = raw["regions"][0]["difficulties"]["Hard"][4]
    floor_five["enemies"].insert(0, enemy(1, "Boss Five", level=50))
    boss = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=4))["difficulties"][0]["next_floor"]["boss"]
    assert boss["name"] == "Boss Five" and boss["wave"] == 3 and boss["name_inferred"] is True
    assert boss["wave_enemies"] == [{"name": "Boss Five", "count": 1}, {"name": "Minion", "count": 1}]


def _flagged_boss_without_has_boss(floor):
    raw = knowledge_raw()
    item = raw["regions"][0]["difficulties"]["Hard"][floor - 1]
    item["has_boss"] = False
    item["enemies"] += [enemy(3, "Boss Five", is_boss=True, level=200)]
    return raw


def test_flagged_boss_makes_a_boss_floor_without_has_boss(tmp_path):
    raw = _flagged_boss_without_has_boss(8)
    next_floor = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=7))["difficulties"][0]["next_floor"]
    assert next_floor["is_boss_floor"] is True and next_floor["boss"]["name"] == "Boss Five"


def test_flagged_boss_floor_without_has_boss_is_farmable(tmp_path):
    raw = _flagged_boss_without_has_boss(7)
    view = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=7))["difficulties"][0]["highest_boss_floor_cleared"]
    assert view["floor"] == 7 and view["stage_id"] == 9000007


def test_boss_is_the_flagged_enemy_even_if_its_type_shows_earlier_unflagged(tmp_path):
    raw = knowledge_raw()
    floor_ten = raw["regions"][0]["difficulties"]["Hard"][9]
    floor_ten["enemies"].insert(0, enemy(1, "Boss Ten", level=50))
    boss = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=9))["difficulties"][0]["next_floor"]["boss"]
    assert boss["name"] == "Boss Ten" and boss["wave"] == 3 and boss["name_inferred"] is False
    assert boss["wave_enemies"] == [{"name": "Boss Ten", "count": 1}, {"name": "Minion", "count": 1}]


def test_flagged_boss_wins_over_a_stronger_enemy_in_the_last_wave(tmp_path):
    # The game's flag names the boss; the strongest-in-last-wave rule is only for unflagged stages.
    raw = knowledge_raw()
    floor_ten = raw["regions"][0]["difficulties"]["Hard"][9]
    floor_ten["enemies"].append(enemy(3, "Wisp", level=300))
    boss = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=9))["difficulties"][0]["next_floor"]["boss"]
    assert boss["name"] == "Boss Ten" and boss["name_inferred"] is False


def test_boss_pick_follows_the_shared_rule_and_lists_the_boss_wave(tmp_path, knowledge):
    # Boss Five is unflagged: the strongest enemy of the last wave (level 200), ahead of Minion (level 100).
    boss = status(tmp_path, knowledge, tower_file(highest=4))["difficulties"][0]["next_floor"]["boss"]
    assert boss["name"] == "Boss Five" and boss["name_inferred"] is True
    assert boss["wave_enemies"] == [{"name": "Boss Five", "count": 1}, {"name": "Minion", "count": 1}]


def test_advice_carries_rules_and_farmable_boss_but_no_reward_numbers(tmp_path, knowledge):
    advice = status(tmp_path, knowledge, tower_file(highest=9))["secret_room_advice"]
    assert len(advice["rules"]) == 4
    assert advice["farmable_boss_floors"]["Hard"]["floor"] == 5
    assert not any(ch.isdigit() for rule in advice["rules"] for ch in rule)


def test_agent_missing_list_passes_through(tmp_path, knowledge):
    data = tower_file()
    data["missing"].append({"field": "keys.refilled_at", "reason": "no daily update"})
    assert {"field": "keys.refilled_at", "reason": "no daily update"} in status(tmp_path, knowledge, data)["missing"]


def test_stage_not_in_static_data_is_reported_not_invented(tmp_path, knowledge):
    data = tower_file()
    data["difficulties"][0]["next_stage_id"] = 9999999
    result = status(tmp_path, knowledge, data)
    next_floor = result["difficulties"][0]["next_floor"]
    assert next_floor["is_boss_floor"] is None and next_floor["waves"] is None and next_floor["boss"] is None
    assert any(m["field"] == "static.stage.9999999" for m in result["missing"])


def test_unknown_region_is_reported(tmp_path, knowledge):
    data = tower_file()
    data["rotation"]["region_id"] = 1
    result = status(tmp_path, knowledge, data)
    assert any(m["field"] == "static.region" for m in result["missing"])
    assert result["difficulties"][0]["next_floor"]["waves"] is None
    # One gap, reported once: no per-stage or floor-mismatch entries follow from the unknown region.
    assert [m["field"] for m in result["missing"]] == ["static.region"]


def test_missing_rotation_is_reported(tmp_path, knowledge):
    result = status(tmp_path, knowledge, tower_file(rotation=None))
    assert result["rotation"] is None and any(m["field"] == "rotation" for m in result["missing"])


def test_unknown_secret_room_stage_has_no_room_number(tmp_path, knowledge):
    secret = [{"stage_id": 9000099, "difficulty": "Hard", "open_stage_id": 9000003, "open_floor": 3,
               "opened": True, "passed": False, "seen": True}]
    result = status(tmp_path, knowledge, tower_file(secret=secret))
    assert result["difficulties"][0]["secret_rooms"]["open_unpassed"][0]["room"] is None
    assert any(m["field"] == "static.stage.9000099" for m in result["missing"])


def test_wrong_contract_is_refused(tmp_path, knowledge):
    with pytest.raises(TroglyError, match="contract"):
        status(tmp_path, knowledge, tower_file(contract="trogly.doom-tower/2"))


def test_agent_failure_without_saved_read_raises(tmp_path, knowledge):
    with pytest.raises(TroglyError, match="RAID is closed"):
        doom_tower_status(home=tmp_path, knowledge=knowledge, runner=FakeAgent(error="RAID is closed"), now=NOW)


def test_agent_failure_falls_back_to_saved_read_with_warning(tmp_path, knowledge):
    status(tmp_path, knowledge)
    result = doom_tower_status(home=tmp_path, knowledge=knowledge, runner=FakeAgent(error="RAID is closed"), now=NOW)
    assert "RAID is closed" in result["warnings"][0] and result["difficulties"][0]["highest_floor_cleared"] == 7


def test_refresh_off_uses_saved_read_without_calling_agent(tmp_path, knowledge):
    status(tmp_path, knowledge)
    agent = FakeAgent(error="must not run")
    result = doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, runner=agent, now=NOW)
    assert agent.calls == 0 and result["warnings"] == []


def test_refresh_off_without_saved_read_raises(tmp_path, knowledge):
    with pytest.raises(TroglyError, match="No Doom Tower read"):
        doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, runner=FakeAgent(), now=NOW)


def test_unavailable_static_data_is_reported_and_live_data_still_returned(tmp_path, monkeypatch):
    def fail(home, refresh=False):
        raise TroglyError("no agent")

    monkeypatch.setattr(Knowledge, "load", classmethod(lambda cls, home=None, refresh=False: fail(home)))
    result = doom_tower_status(home=tmp_path, runner=FakeAgent(tower_file()), now=NOW)
    assert any(m["field"] == "static_data" for m in result["missing"])
    assert result["difficulties"][0]["highest_floor_cleared"] == 7
    assert result["difficulties"][0]["next_floor"]["waves"] is None


def test_run_agent_reports_agent_error_line(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 2, stdout='{"error": "Could not read the game: closed"}\n', stderr=""))
    with pytest.raises(TroglyError, match="Could not read the game"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")


def test_run_agent_passes_command_and_output_path(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0, stdout='{"written": "x"}\n', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    doom_tower.run_agent(tmp_path, tmp_path / "out.json")
    assert seen["command"] == [str(agent), "--read-doom-tower", str(tmp_path / "out.json")]


def test_run_agent_timeout_and_garbage_output(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("agent", 1)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(TroglyError, match="did not answer"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="not json", stderr=""))
    with pytest.raises(TroglyError, match="couldn't read"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")


def test_run_agent_nonzero_exit_without_error_json(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 3, stdout='{"written": "x"}', stderr=""))
    with pytest.raises(TroglyError, match="exit code 3"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")


@pytest.fixture
def interleaved(tmp_path):
    return Knowledge(knowledge_raw(interleaved=True), tmp_path / "knowledge.json")


def test_floors_skip_secret_rooms_listed_between_floors(tmp_path, interleaved):
    # Floors 4-6 sit after the first room in the static list, so `number` (and list position) is not the floor.
    result = status(tmp_path, interleaved, tower_file(highest=6))
    difficulty = result["difficulties"][0]
    assert difficulty["highest_boss_floor_cleared"]["floor"] == 5
    assert difficulty["highest_boss_floor_cleared"]["stage_id"] == 9000005
    assert difficulty["next_floor"]["stage_id"] == 9000007 and difficulty["next_floor"]["floor"] == 7
    assert not any(m["field"].endswith(".floors") for m in result["missing"])


def test_secret_room_numbers_follow_the_static_order_not_floor_numbers(tmp_path, interleaved):
    rooms = status(tmp_path, interleaved)["difficulties"][0]["secret_rooms"]["open_unpassed"]
    assert rooms == [{"stage_id": 9000011, "stage_number": 4, "room": 1, "opens_after_floor": 3}]


def test_stage_numbers_come_from_the_static_record_and_find_stage_accepts_them(tmp_path):
    # Interleaved: room 1 is stage 4, floor 7 is stage 9, floor 5 is stage 6; none equals the floor or room number.
    raw = knowledge_raw(interleaved=True)
    # find_stage also returns the boss kits, so it needs the champion types.
    raw["champion_types"] = [{"type_id": type_id, "name": name, "affinity": "Magic", "skill_ids": []}
                             for name, type_id in TYPE_IDS.items()]
    interleaved = Knowledge(raw, tmp_path / "knowledge.json")
    difficulty = status(tmp_path, interleaved, tower_file(highest=6))["difficulties"][0]
    room = difficulty["secret_rooms"]["open_unpassed"][0]
    assert room["stage_number"] == 4
    assert difficulty["next_floor"]["stage_number"] == 9
    assert difficulty["highest_boss_floor_cleared"]["stage_number"] == 6
    for item in (room, difficulty["next_floor"], difficulty["highest_boss_floor_cleared"]):
        assert interleaved.find_stage("DoomTowerX", item["stage_number"], "Hard")["stage_id"] == item["stage_id"]


def test_stage_number_unknown_is_null_with_missing_entry(tmp_path):
    raw = knowledge_raw()
    for item in raw["regions"][0]["difficulties"]["Hard"]:
        if item["id"] in (9000008, 9000011):
            del item["number"]
    result = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=7))
    difficulty = result["difficulties"][0]
    assert difficulty["next_floor"]["stage_number"] is None
    assert difficulty["secret_rooms"]["open_unpassed"][0]["stage_number"] is None
    fields = {m["field"] for m in result["missing"]}
    assert {"static.stage.9000008.number", "static.stage.9000011.number"} <= fields


def test_unknown_region_gives_no_stage_numbers(tmp_path, knowledge):
    data = tower_file()
    data["rotation"]["region_id"] = 1
    difficulty = status(tmp_path, knowledge, data)["difficulties"][0]
    assert difficulty["next_floor"]["stage_number"] is None
    assert difficulty["secret_rooms"]["open_unpassed"][0]["stage_number"] is None


def test_floor_map_mismatch_is_reported_and_no_boss_is_guessed(tmp_path, knowledge):
    data = tower_file(highest=7)
    data["difficulties"][0]["highest_cleared_stage_id"] = 9000099
    result = status(tmp_path, knowledge, data)
    assert result["difficulties"][0]["highest_boss_floor_cleared"] is None
    assert any(m["field"] == "static.Hard.floors" and "floor 7" in m["reason"] for m in result["missing"])


def test_floor_count_mismatch_is_reported(tmp_path, knowledge):
    data = tower_file(highest=7)
    data["difficulties"][0]["floors"] = 9
    result = status(tmp_path, knowledge, data)
    assert any(m["field"] == "static.Hard.floors" and "counts 9" in m["reason"] for m in result["missing"])
    assert result["difficulties"][0]["highest_boss_floor_cleared"] is None


def test_next_floor_mismatch_is_reported(tmp_path, knowledge):
    data = tower_file(highest=7)
    data["difficulties"][0]["next_stage_id"] = 9000004
    result = status(tmp_path, knowledge, data)
    assert any(m["field"] == "static.Hard.floors" and "(next)" in m["reason"] for m in result["missing"])


def test_naive_timestamp_is_read_as_utc(tmp_path, knowledge):
    data = tower_file()
    data["rotation"]["updated_at"] = "2030-01-01T00:00:00"
    rotation = status(tmp_path, knowledge, data)["rotation"]
    assert rotation["started"] == "2030-01-01T00:00:00Z" and rotation["hours_left"] == 120.0


@pytest.mark.parametrize("minutes", [0, -5, None])
def test_non_positive_duration_gives_no_end(tmp_path, knowledge, minutes):
    data = tower_file()
    data["rotation"]["duration_minutes"] = minutes
    rotation = status(tmp_path, knowledge, data)["rotation"]
    assert rotation["ends_at"] is None and rotation["ends_at_derived"] is False


def test_agent_that_cannot_start_is_a_friendly_error(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))

    def broken(*a, **k):
        raise PermissionError("access denied")

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(TroglyError, match="could not be started"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")


def test_corrupt_saved_read_is_a_friendly_error(tmp_path, knowledge):
    saved = tmp_path / doom_tower.DOOM_TOWER_RELATIVE_PATH
    saved.parent.mkdir(parents=True)
    saved.write_text("{not json", encoding="utf-8")
    with pytest.raises(TroglyError, match="could not be read"):
        doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, now=NOW)


def test_failed_refresh_over_corrupt_saved_read_is_a_friendly_error(tmp_path, knowledge):
    saved = tmp_path / doom_tower.DOOM_TOWER_RELATIVE_PATH
    saved.parent.mkdir(parents=True)
    saved.write_text("", encoding="utf-8")
    with pytest.raises(TroglyError, match="could not be read"):
        doom_tower_status(home=tmp_path, knowledge=knowledge, runner=FakeAgent(error="RAID is closed"), now=NOW)


def _save_read(tmp_path, text, encoding="utf-8"):
    saved = tmp_path / doom_tower.DOOM_TOWER_RELATIVE_PATH
    saved.parent.mkdir(parents=True)
    saved.write_text(text, encoding=encoding)


def test_saved_read_holding_a_list_is_refused_as_the_wrong_contract(tmp_path, knowledge):
    _save_read(tmp_path, "[]")
    with pytest.raises(TroglyError, match="contract"):
        doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, now=NOW)


def test_saved_read_with_a_byte_order_mark_is_read(tmp_path, knowledge):
    # .NET tools on Windows may write a UTF-8 BOM.
    _save_read(tmp_path, json.dumps(tower_file()), encoding="utf-8-sig")
    result = doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, now=NOW)
    assert result["difficulties"][0]["highest_floor_cleared"] == 7


def test_run_agent_non_object_last_line_is_not_read_as_an_error(tmp_path, monkeypatch):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 3, stdout='["error"]', stderr=""))
    with pytest.raises(TroglyError, match="exit code 3"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")


def test_boolean_stage_number_is_not_a_number(tmp_path):
    raw = knowledge_raw()
    raw["regions"][0]["difficulties"]["Hard"][7]["number"] = True
    result = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=7))
    assert result["difficulties"][0]["next_floor"]["stage_number"] is None
    assert any(m["field"] == "static.stage.9000008.number" for m in result["missing"])


def _knowledge_file(tmp_path):
    path = tmp_path / doom_tower.knowledge_tools.KNOWLEDGE_RELATIVE_PATH
    path.parent.mkdir(parents=True)
    return path


def test_corrupt_knowledge_file_is_reported_and_live_data_still_returned(tmp_path):
    _knowledge_file(tmp_path).write_text("{not json", encoding="utf-8")
    result = doom_tower_status(home=tmp_path, runner=FakeAgent(tower_file()), now=NOW)
    assert any(m["field"] == "static_data" for m in result["missing"])
    assert result["difficulties"][0]["highest_floor_cleared"] == 7
    assert result["difficulties"][0]["next_floor"]["waves"] is None


def test_unreadable_knowledge_file_is_reported_and_live_data_still_returned(tmp_path):
    # A directory where the file should be: opening it raises an OSError.
    _knowledge_file(tmp_path).mkdir()
    result = doom_tower_status(home=tmp_path, runner=FakeAgent(tower_file()), now=NOW)
    assert any(m["field"] == "static_data" for m in result["missing"])
    assert result["difficulties"][0]["highest_floor_cleared"] == 7


def test_missing_lists_each_field_once(tmp_path, knowledge):
    data = tower_file()
    del data["rotation"]["duration_minutes"]
    entries = [m for m in status(tmp_path, knowledge, data)["missing"] if m["field"] == "rotation.ends_at"]
    # The Agent's entry and this module's name the same field; the module's says why nothing was derived.
    assert len(entries) == 1 and "how long it lasts" in entries[0]["reason"]
    data = tower_file(rotation=None)
    data["missing"].append({"field": "rotation", "reason": "Layout error reading the rotation."})
    missing = status(tmp_path, knowledge, data)["missing"]
    # Without a rotation nothing is derived here, so the Agent's own rotation.ends_at entry stays.
    assert sorted(m["field"] for m in missing) == ["rotation", "rotation.ends_at"]
    # For a field both name, the Agent's entry is kept: it says why.
    assert next(m for m in missing if m["field"] == "rotation")["reason"] == "Layout error reading the rotation."


def test_missing_rotation_without_an_agent_reason_gets_the_generic_one(tmp_path, knowledge):
    missing = status(tmp_path, knowledge, tower_file(rotation=None, missing=[]))["missing"]
    assert missing == [{"field": "rotation", "reason": "The Agent read no open rotation."}]


@pytest.mark.parametrize("hours", [-1, float("nan")])
def test_reset_warning_hours_must_not_be_negative(tmp_path, knowledge, hours):
    agent = FakeAgent(tower_file())
    with pytest.raises(TroglyError, match="reset_warning_hours"):
        doom_tower_status(home=tmp_path, knowledge=knowledge, runner=agent, reset_warning_hours=hours, now=NOW)
    assert agent.calls == 0


def test_reset_warning_hours_zero_is_allowed(tmp_path, knowledge):
    assert status(tmp_path, knowledge, reset_warning_hours=0)["secret_room_advice"]["reset_warning"] is False


def test_saved_read_that_cannot_be_opened_is_a_friendly_error(tmp_path, knowledge):
    (tmp_path / doom_tower.DOOM_TOWER_RELATIVE_PATH).mkdir(parents=True)
    with pytest.raises(TroglyError, match="could not be read"):
        doom_tower_status(home=tmp_path, refresh=False, knowledge=knowledge, now=NOW)


def test_null_lists_and_counts_from_the_agent_do_not_crash(tmp_path, knowledge):
    data = tower_file(secret_rooms=None, keys=None, missing=None)
    data["difficulties"][0].update({"floors": None, "complete": None, "highest_floor_cleared": None,
                                    "highest_cleared_stage_id": None})
    result = status(tmp_path, knowledge, data, stuck=True)
    difficulty = result["difficulties"][0]
    # Unknown counts stay unknown rather than turning into 0.
    assert difficulty["floors"] is None and difficulty["highest_floor_cleared"] is None
    assert difficulty["complete"] is False and difficulty["floor_map_known"] is False
    assert result["keys"]["silver"] is None and result["secret_room_advice"]["recommendation"] == "nothing_open"
    assert status(tmp_path, knowledge, tower_file(difficulties=None))["difficulties"] == []


def test_null_highest_floor_is_unknown_not_none_cleared(tmp_path, knowledge):
    data = tower_file(highest=9, secret=NO_OPEN)
    data["difficulties"][0].update({"highest_floor_cleared": None, "highest_cleared_stage_id": None})
    result = status(tmp_path, knowledge, data, stuck=True)
    difficulty = result["difficulties"][0]
    assert difficulty["floor_map_known"] is False and difficulty["highest_boss_floor_cleared"] is None
    advice = result["secret_room_advice"]
    assert advice["farmable_boss_floors"]["Hard"] == {"unknown": True, "reason": doom_tower.FARMABLE_UNKNOWN_REASON}
    assert advice["recommendation"] == "spend_silver_keys" and "unknown" in advice["reason"]
    assert any(m["field"] == "Hard.highest_floor_cleared" for m in result["missing"])
    # The next floor's own stage id still joins.
    assert difficulty["next_floor"]["stage_id"] == 9000010 and difficulty["next_floor"]["waves"] is not None


def test_null_next_stage_id_is_the_agents_gap_not_a_missing_stage(tmp_path, knowledge):
    data = tower_file(highest=7)
    data["difficulties"][0]["next_stage_id"] = None
    result = status(tmp_path, knowledge, data)
    next_floor = result["difficulties"][0]["next_floor"]
    assert next_floor["floor"] == 8 and next_floor["waves"] is None and next_floor["boss"] is None
    fields = [m["field"] for m in result["missing"]]
    assert fields == ["Hard.next_stage_id"]


def test_missing_rotation_start_gives_no_end(tmp_path, knowledge):
    data = tower_file()
    data["rotation"]["updated_at"] = None
    result = status(tmp_path, knowledge, data, stuck=True)
    assert result["rotation"]["started"] is None and result["rotation"]["ends_at"] is None
    assert result["secret_room_advice"]["recommendation"] == "farm_secret_rooms"


def test_non_text_read_at_does_not_block_advice(tmp_path, knowledge):
    assert status(tmp_path, knowledge, tower_file(read_at=123), stuck=True)["secret_room_advice"]["recommendation"] == "farm_secret_rooms"


def test_cleared_stage_id_and_floor_count_unknown_still_map_floors(tmp_path, knowledge):
    data = tower_file(highest=7)
    data["difficulties"][0].update({"highest_cleared_stage_id": None, "floors": None})
    difficulty = status(tmp_path, knowledge, data)["difficulties"][0]
    assert difficulty["floor_map_known"] is True and difficulty["highest_boss_floor_cleared"]["floor"] == 5


def test_floor_zero_ignores_a_stage_id(tmp_path, knowledge):
    # Nothing cleared: floor 0 has no stage, so whatever id sits beside it is not compared.
    difficulty = status(tmp_path, knowledge, tower_file(highest=0))["difficulties"][0]
    assert difficulty["floor_map_known"] is True and difficulty["next_floor"]["floor"] == 1


@pytest.mark.parametrize("floor,stage_id", [(11, None), (11, 9000011), (12, None), (12, 9000012)])
def test_floor_beyond_the_static_list_is_a_mismatch(tmp_path, knowledge, floor, stage_id):
    # 11 is the first floor past the 10 static floors; with or without a stage id it must not be looked up.
    data = tower_file(highest=7)
    data["difficulties"][0].update({"highest_floor_cleared": floor, "highest_cleared_stage_id": stage_id,
                                    "next_floor": None, "next_stage_id": None})
    result = status(tmp_path, knowledge, data)
    assert result["difficulties"][0]["floor_map_known"] is False
    assert any(m["field"] == "static.Hard.floors" and f"floor {floor} (highest cleared) is beyond the 10 static floors"
               in m["reason"] for m in result["missing"])


def test_difficulty_without_static_stages_is_reported(tmp_path, knowledge):
    data = tower_file()
    data["difficulties"][0]["difficulty"] = "Normal"
    result = status(tmp_path, knowledge, data)
    assert any(m["field"] == "static.Normal" for m in result["missing"])
    assert result["difficulties"][0]["floor_map_known"] is False


def test_truthy_has_boss_gives_a_boolean_boss_flag(tmp_path):
    raw = knowledge_raw()
    raw["regions"][0]["difficulties"]["Hard"][4]["has_boss"] = 1
    next_floor = status(tmp_path, Knowledge(raw, tmp_path / "k.json"), tower_file(highest=4))["difficulties"][0]["next_floor"]
    assert next_floor["is_boss_floor"] is True


def test_boss_floor_view_has_no_waves(tmp_path, knowledge):
    view = status(tmp_path, knowledge, tower_file(highest=9))["difficulties"][0]["highest_boss_floor_cleared"]
    assert "waves" not in view and view["is_boss_floor"] is True


def test_open_rooms_are_listed_in_stage_order(tmp_path, knowledge):
    secret = [
        {"stage_id": 9000012, "difficulty": "Hard", "open_stage_id": 9000006, "open_floor": 6, "opened": True, "passed": False, "seen": True},
        {"stage_id": 9000011, "difficulty": "Hard", "open_stage_id": 9000003, "open_floor": 3, "opened": True, "passed": False, "seen": True},
    ]
    rooms = status(tmp_path, knowledge, tower_file(secret=secret))["difficulties"][0]["secret_rooms"]["open_unpassed"]
    assert [room["room"] for room in rooms] == [1, 2]


def test_defaults_use_the_instance_home_the_real_agent_and_the_clock(tmp_path, knowledge, monkeypatch):
    calls = []

    def fake_run_agent(home, output):
        calls.append(home)
        FakeAgent(tower_file())(home, output)

    monkeypatch.setattr(doom_tower.knowledge_tools, "instance_home", lambda: tmp_path)
    monkeypatch.setattr(doom_tower, "run_agent", fake_run_agent)
    result = doom_tower_status(knowledge=knowledge)
    assert calls == [tmp_path] and result["rotation"]["started"] == "2030-01-01T00:00:00Z"
    # The real clock is before the 2030 fixture rotation ends.
    assert result["rotation"]["hours_left"] > 0


def _agent_exe(tmp_path, monkeypatch, name="Trogly.Agent.exe"):
    agent = tmp_path / name
    agent.write_text("")
    monkeypatch.setenv("TROGLY_AGENT_PATH", str(agent))
    return agent


def test_run_agent_runs_a_project_with_dotnet_and_prepares_the_output(tmp_path, monkeypatch):
    project = _agent_exe(tmp_path, monkeypatch, "Trogly.Agent.csproj")
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"], seen["env"] = command, kwargs["env"]
        return subprocess.CompletedProcess(command, 0, stdout='{"written": "x"}\n', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    output = tmp_path / "new" / "out.json"
    doom_tower.run_agent(tmp_path, output)
    assert seen["command"] == ["dotnet", "run", "--project", str(project), "--", "--read-doom-tower", str(output)]
    assert output.parent.is_dir()
    assert seen["env"]["TROGLY_STATE_OUTPUT"] == str(tmp_path / doom_tower.STATE_RELATIVE_PATH)


def test_run_agent_empty_output_shows_the_error_stream(tmp_path, monkeypatch):
    _agent_exe(tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="Unhandled crash"))
    with pytest.raises(TroglyError, match="(?s)couldn't read.*Unhandled crash"):
        doom_tower.run_agent(tmp_path, tmp_path / "out.json")
