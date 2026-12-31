import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import knowledge_db  # noqa: E402
from knowledge_tools import TroglyError  # noqa: E402


def enemy(wave, type_id, name, level, game_flag=False, boss=False, speed=100):
    return {"wave": wave, "type_id": type_id, "name": name, "stars": 6, "level": level, "is_boss": game_flag,
            "boss_modifiers_applied": boss,
            "stats": {"health": 1000, "attack": 200, "defence": 300, "speed": speed, "resistance": 50,
                      "accuracy": 10, "critical_chance": 15, "critical_damage": 50, "critical_heal": 0,
                      "ignore_defence": 0},
            "slot_bonus": None}


KNOWLEDGE = {
    "exported_at": "2026-12-01T00:00:00+00:00",
    "owned_type_ids": [100],
    "battle": {"stamina_to_turn": 1000},
    "champion_types": [
        {"type_id": 100, "name": "Test Hero", "rarity": "Epic", "faction": "Barbarians", "affinity": "Magic",
         "role": "Attack", "skill_ids": [1, 2],
         "leader_skills": [{"stat": "Speed", "absolute": False, "amount": 0.2, "area": "Dungeon", "affinity": None,
                            "faction": None}],
         "base_stats": {"health": 100, "attack": 90, "defence": 80, "speed": 101, "resistance": 30, "accuracy": 0,
                        "critical_chance": 15, "critical_damage": 50, "critical_heal": 50, "ignore_defence": 0},
         "forms": None},
        {"type_id": 200, "name": "Test Boss", "rarity": "Legendary", "faction": "Demonspawn", "affinity": "Force",
         "role": "Attack", "skill_ids": [3], "leader_skills": [], "base_stats": {}, "forms": None},
        {"type_id": 300, "name": "Test Minion", "rarity": "Common", "faction": "Orcs", "affinity": "Spirit",
         "role": "Attack", "skill_ids": [], "leader_skills": [], "base_stats": {}, "forms": None},
    ],
    "skills": {
        "1": {"name": "Strike", "description": "Attacks 1 enemy.", "cooldown": 0, "start_cooldown": None,
              "targets": "Enemy", "level_bonuses": [{"type": "Damage", "value": 0.05}],
              "effects": [{"kind": "Damage", "chance": None, "count": 1, "multiplier": "3.4*ATK", "target": "Enemy",
                           "exclude": None, "condition": None, "statuses": [], "id": 11, "passive": False,
                           "stack_count": 0, "unique": False, "relation": None, "params": None}]},
        "2": {"name": "Break", "description": "Places a 60% [Decrease DEF] debuff.", "cooldown": 3,
              "start_cooldown": None, "targets": "Enemy", "level_bonuses": [],
              "effects": [{"kind": "ApplyDebuff", "chance": 0.75, "count": 1, "multiplier": None, "target": "Enemy",
                           "exclude": None, "condition": None,
                           "statuses": [{"name": "DecreaseDefence60", "turns": 2, "unresistable_condition": None}],
                           "id": 21, "passive": False, "stack_count": 1, "unique": False, "relation": None,
                           "params": None}]},
        "3": {"name": "Boss Passive", "description": "Cannot be stunned.", "cooldown": 0, "start_cooldown": None,
              "targets": None, "level_bonuses": [], "effects": []},
    },
    "status_effects": {"Stun": {"id": 10, "effect": {"kind": "Stun", "multiplier": None}, "damage_factors": None}},
    "set_skills": {"LifeDrain": [{"pieces": 4, "skill_id": 9000}]},
    "blessing_skills": {"1101": [{"grade": 1, "skill_id": 9100}]},
    "regions": [
        {"id": 10, "code": "TestDungeon", "name": "Same Name", "area": "Dungeon", "difficulties": {"None": [
            # Boss stage where the game flags no slot: the inferred boss is the last wave's highest level.
            {"id": 1001, "number": 1, "champion_slots": 5, "has_boss": True,
             "enemies": [enemy(1, 300, "Test Minion", 50), enemy(2, 300, "Test Minion", 60),
                         enemy(2, 200, "Test Boss", 70, game_flag=False, boss=True, speed=190)],
             "modifiers": [{"wave": 2, "stat": "Speed", "value": 30, "absolute": True, "boss_only": True}]},
            # Boss stage where the game does flag the boss.
            {"id": 1002, "number": 2, "champion_slots": 5, "has_boss": True,
             "enemies": [enemy(1, 200, "Test Boss", 80, game_flag=True, boss=True, speed=200)], "modifiers": []},
        ]}},
        {"id": 11, "code": "TestDungeon2", "name": "Same Name", "area": "DoomTower", "difficulties": {"Hard": [
            {"id": 1101, "number": 1, "champion_slots": 5, "has_boss": False,
             "enemies": [enemy(1, 300, "Test Minion", 40)], "modifiers": []},
        ]}},
    ],
    "artifact_sets": [{"id": 1, "code": "Speed", "name": "Speed", "pieces": 2, "description": "SPD +12%",
                       "has_effect": False, "bonuses": [{"stat": "Speed", "value": 0.12, "absolute": False}],
                       "series": []}],
    "area_bonuses": {},
}


def write_json(path, data, mtime_ns=None):
    path.write_text(json.dumps(data), encoding="utf-8")
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))


@pytest.fixture
def json_path(tmp_path):
    path = tmp_path / "data" / "knowledge" / "knowledge.json"
    path.parent.mkdir(parents=True)
    write_json(path, KNOWLEDGE, mtime_ns=1_700_000_000_000_000_000)
    return path


@pytest.fixture
def db(json_path):
    return knowledge_db.ensure_db(json_path)


def run(db, sql, **kwargs):
    return knowledge_db.query(db, sql, **kwargs)


def writable_rows(db, sql):
    connection = sqlite3.connect(db)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


# Building


def test_build_lands_next_to_the_json_with_meta(json_path, db):
    assert db == json_path.with_name("knowledge.db")
    meta = dict(writable_rows(db, "SELECT key, value FROM meta"))
    assert meta["exported_at"] == "2026-12-01T00:00:00+00:00"
    assert meta["schema_version"] == str(knowledge_db.SCHEMA_VERSION)
    assert meta["source_size"] == str(json_path.stat().st_size)
    assert len(meta["source_sha256"]) == 64
    assert not list(json_path.parent.glob("*.tmp"))


def test_rebuilds_when_the_json_changes_and_not_otherwise(json_path, db):
    built_at = db.stat().st_mtime_ns
    knowledge_db.ensure_db(json_path)
    assert db.stat().st_mtime_ns == built_at  # unchanged JSON: no rebuild

    changed = json.loads(json.dumps(KNOWLEDGE))
    changed["champion_types"][0]["name"] = "Renamed Hero"
    write_json(json_path, changed, mtime_ns=1_800_000_000_000_000_000)
    knowledge_db.ensure_db(json_path)
    assert run(db, "SELECT name FROM champions WHERE type_id = 100")["rows"] == [["Renamed Hero"]]


def test_rebuilds_when_the_database_is_missing(json_path, db):
    db.unlink()
    knowledge_db.ensure_db(json_path)
    assert run(db, "SELECT COUNT(*) FROM champions")["rows"] == [[3]]


def test_a_failed_build_keeps_the_previous_database(json_path, db):
    json_path.write_text("{ not json", encoding="utf-8")
    os.utime(json_path, ns=(1_900_000_000_000_000_000,) * 2)
    with pytest.raises(TroglyError):
        knowledge_db.ensure_db(json_path)
    assert writable_rows(db, "SELECT name FROM champions WHERE type_id = 100") == [("Test Hero",)]
    assert not list(json_path.parent.glob("*.tmp"))


def test_a_build_failing_midway_keeps_the_previous_database(json_path, db):
    broken = json.loads(json.dumps(KNOWLEDGE))
    del broken["regions"][0]["difficulties"]["None"][1]["id"]  # tables are half written when this stage fails
    write_json(json_path, broken, mtime_ns=1_950_000_000_000_000_000)
    with pytest.raises(TroglyError):
        knowledge_db.ensure_db(json_path)
    assert writable_rows(db, "SELECT COUNT(*) FROM stages") == [(3,)]
    assert not list(json_path.parent.glob("*.tmp"))


def test_boss_columns_keep_the_raw_flag_and_the_inferred_boss(db):
    rows = run(db, "SELECT stage_id, name, game_boss_flag, is_boss FROM stage_enemies "
                   "WHERE stage_id IN (1001, 1002) ORDER BY stage_id, position")["rows"]
    unflagged = [r for r in rows if r[0] == 1001]
    assert [r[2] for r in unflagged] == [0, 0, 0]  # the game flags nothing here
    assert [(r[1], r[3]) for r in unflagged if r[3] == 1] == [("Test Boss", 1)]  # exactly one inferred boss
    assert [r for r in rows if r[0] == 1002] == [[1002, "Test Boss", 1, 1]]


def test_boss_comes_from_boss_modifiers_applied_not_the_raw_flag(json_path):
    data = json.loads(json.dumps(KNOWLEDGE))
    # The export marks the level-50 wave-1 enemy as the boss; the column must follow the export, not a re-derivation.
    stage = data["regions"][0]["difficulties"]["None"][0]
    stage["enemies"][0]["boss_modifiers_applied"] = True
    stage["enemies"][2]["boss_modifiers_applied"] = False
    write_json(json_path, data, mtime_ns=1_600_000_000_000_000_000)
    db = knowledge_db.ensure_db(json_path)
    assert run(db, "SELECT position FROM stage_enemies WHERE stage_id = 1001 AND is_boss = 1")["rows"] == [[1]]


def test_rows_land_in_their_tables(db):
    assert run(db, "SELECT label, turns FROM effect_statuses WHERE name = 'DecreaseDefence60'")["rows"] == \
        [["Decrease Defence 60%", 2]]
    assert run(db, "SELECT owned, speed FROM champions WHERE type_id = 100")["rows"] == [[1, 101]]
    assert run(db, "SELECT COUNT(*) FROM regions WHERE name = 'Same Name'")["rows"] == [[2]]
    assert run(db, "SELECT json_extract(raw_json, '$.stamina_to_turn') FROM raw_sections "
                   "WHERE section = 'battle'")["rows"] == [[1000]]


def test_schema_descriptions_cover_every_column(db):
    described = {t["name"]: {c["name"]: c["description"] for c in t["columns"]}
                 for t in knowledge_db.schema()["tables"]}
    tables = [r[0] for r in writable_rows(db, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    assert set(tables) == set(described)
    for table in tables:
        columns = [r[1] for r in writable_rows(db, f"PRAGMA table_info({table})")]
        assert columns, table
        for column in columns:
            assert described[table].get(column, "").strip(), f"{table}.{column} has no description"
    assert all(t["description"].strip() for t in knowledge_db.schema()["tables"])


def test_schema_examples_run(db):
    examples = knowledge_db.schema()["examples"]
    assert 5 <= len(examples) <= 8
    for example in examples:
        assert "error" not in run(db, example["sql"])


# Guards


@pytest.mark.parametrize("sql", [
    "INSERT INTO champions (type_id, name) VALUES (999, 'x')",
    "UPDATE champions SET name = 'x'",
    "DELETE FROM champions",
    "DROP TABLE champions",
    "CREATE TABLE extra (a)",
    "PRAGMA writable_schema = 1",
    "PRAGMA query_only = 0",
    "BEGIN",
])
def test_authorizer_refuses_anything_but_reading(db, sql):
    with pytest.raises(TroglyError, match="Only reading is allowed"):
        run(db, sql)
    assert writable_rows(db, "SELECT COUNT(*) FROM champions") == [(3,)]


def test_attach_of_another_file_is_refused(db, tmp_path):
    other = tmp_path / "other.db"
    with pytest.raises(TroglyError, match="Only reading is allowed"):
        run(db, f"ATTACH DATABASE '{other.as_posix()}' AS other")
    assert not other.exists()


def test_load_extension_is_refused_by_the_authorizer(db):
    with pytest.raises(TroglyError, match="load_extension"):
        run(db, "SELECT load_extension('missing_extension')")


def test_extension_loading_is_never_enabled(db):
    connection = knowledge_db.connect(db, knowledge_db._Guard(5))
    connection.set_authorizer(None)  # look past the authorizer at the connection itself
    try:
        with pytest.raises(sqlite3.OperationalError, match="not authorized"):
            connection.execute("SELECT load_extension('missing_extension')")
    finally:
        connection.close()


def test_connection_is_query_only(db):
    connection = knowledge_db.connect(db, knowledge_db._Guard(5))
    connection.set_authorizer(None)
    try:
        assert connection.execute("PRAGMA query_only").fetchone() == (1,)
    finally:
        connection.close()


def test_file_is_opened_read_only(db):
    connection = knowledge_db.connect(db, knowledge_db._Guard(5))
    connection.set_authorizer(None)
    try:
        connection.execute("PRAGMA query_only = 0")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM champions")
    finally:
        connection.close()
    assert writable_rows(db, "SELECT COUNT(*) FROM champions") == [(3,)]


@pytest.mark.parametrize("sql", ["SELECT 1; DELETE FROM champions", "SELECT 1; SELECT 2", "SELECT 1;;  SELECT 2"])
def test_more_than_one_statement_is_refused(db, sql):
    with pytest.raises(TroglyError, match="exactly one SQL statement"):
        run(db, sql)
    assert writable_rows(db, "SELECT COUNT(*) FROM champions") == [(3,)]


@pytest.mark.parametrize("sql", ["SELECT 1;", "SELECT 1 ;  \n", "SELECT ';' AS x"])
def test_one_statement_with_a_trailing_semicolon_or_quoted_semicolon_runs(db, sql):
    assert run(db, sql)["row_count"] == 1


def test_recursive_cte_reads_are_allowed(db):
    result = run(db, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5) SELECT x FROM n")
    assert result["rows"] == [[1], [2], [3], [4], [5]]


def test_row_cap_truncates_and_says_so(db):
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 50) SELECT x FROM n"
    result = run(db, sql, limit=10)
    assert result["row_count"] == 10 and result["rows"][-1] == [10]
    assert result["truncated"] is True
    exact = run(db, sql, limit=50)
    assert exact["row_count"] == 50 and exact["truncated"] is False
    assert result["columns"] == ["x"] and result["exported_at"] == "2026-12-01T00:00:00+00:00"


@pytest.mark.parametrize("asked, cap", [(0, 1), (-5, 1), (5000, 1000)])
def test_limit_is_clamped(db, asked, cap):
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 1500) SELECT x FROM n"
    result = run(db, sql, limit=asked)
    assert result["row_count"] == cap and result["truncated"] is True


def test_runaway_recursion_is_stopped_by_the_time_cap(db):
    sql = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 200000000) "
           "SELECT COUNT(*) FROM n")
    started = time.monotonic()
    # The progress handler's soft cap stops it with the readable message before the hard kill.
    with pytest.raises(TroglyError, match="ran longer than 1 seconds and was stopped; narrow it down .* runaway"):
        run(db, sql, timeout_seconds=1.0)
    assert time.monotonic() - started < 4


def test_sqlite_errors_come_back_with_sqlites_message(db):
    with pytest.raises(TroglyError, match="no such table: nope"):
        run(db, "SELECT * FROM nope")


def test_query_knowledge_builds_from_the_instance(tmp_path):
    home = tmp_path / "home"
    path = home / "data" / "knowledge" / "knowledge.json"
    path.parent.mkdir(parents=True)
    write_json(path, KNOWLEDGE)
    result = knowledge_db.query_knowledge(home, "SELECT name FROM champions WHERE owned = 1")
    assert result["rows"] == [["Test Hero"]]
    assert (path.parent / "knowledge.db").exists()
    assert "stale" not in result


# Output size


@pytest.mark.parametrize("sql", ["SELECT zeroblob(20000000) FROM champions",
                                 "SELECT printf('%.*c', 600000, 'x') || printf('%.*c', 600000, 'x')"])
def test_a_single_value_over_the_length_limit_is_refused(db, sql):
    with pytest.raises(TroglyError, match="at most 1000000 bytes"):
        run(db, sql, limit=50)


def test_values_up_to_a_megabyte_can_be_made(db):
    assert run(db, "SELECT length(printf('%.*c', 999000, 'x'))")["rows"] == [[999000]]


@pytest.fixture
def spawned(monkeypatch):
    """Every worker process a test starts, with the arguments it was started with."""
    started = []
    real_popen = subprocess.Popen

    class RecordingPopen(real_popen):
        def __init__(self, args, **kwargs):
            super().__init__(args, **kwargs)
            started.append((self, args, kwargs))

    monkeypatch.setattr(knowledge_db.subprocess, "Popen", RecordingPopen)
    return started


def test_a_query_runs_in_a_worker_with_its_own_pipes(db, spawned):
    assert run(db, "SELECT 1")["rows"] == [[1]]
    [(process, args, kwargs)] = spawned
    assert args[:2] == [sys.executable, "-I"]
    assert kwargs["stdin"] == subprocess.PIPE and kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert process.returncode == 0


def test_the_worker_ignores_pythonpath(db, tmp_path, monkeypatch):
    # -I keeps PYTHONPATH (and the script's folder) off the worker's sys.path, so a planted module can't load.
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "json.py").write_text("raise SystemExit('planted json imported')\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(planted))
    assert run(db, "SELECT 2")["rows"] == [[2]]


def test_a_slow_single_step_is_killed_at_the_hard_cap_and_leaves_no_process(db, spawned):
    # Each instr on ~1 MB strings takes seconds inside one SQLite step, where the progress handler can't fire.
    calls = " + ".join(["instr(a, b)"] * 60)
    sql = (f"WITH v(a, b) AS (SELECT printf('%.*c', 999990, 'a'), printf('%.*c', 499999, 'a') || 'b') "
           f"SELECT {calls} FROM v")
    started = time.monotonic()
    with pytest.raises(TroglyError, match=r"ran longer than 1 seconds and was stopped\. Narrow it down"):
        run(db, sql, timeout_seconds=1.0)
    assert time.monotonic() - started < 4.5
    [(process, _args, _kwargs)] = spawned
    assert process.returncode is not None  # killed and waited for


def test_a_long_like_pattern_is_refused_before_it_can_run_long(db):
    sql = ("SELECT sum((printf('%.*c', 199990, 'a') || x) LIKE '%' || printf('%.*c', 49000, 'a') || 'b') "
           "FROM (SELECT number AS x FROM stages)")
    started = time.monotonic()
    with pytest.raises(TroglyError, match="LIKE or GLOB pattern may be at most 500 bytes"):
        run(db, sql)
    assert time.monotonic() - started < 6


def test_a_worker_flooding_its_output_is_stopped(db, spawned, monkeypatch):
    # 20 MB, far past the read cap but small enough not to strain memory when the cap is missing.
    flood = "import sys\nfor _ in range(320):\n    sys.stdout.buffer.write(b'x' * 65536)\n"
    monkeypatch.setattr(knowledge_db, "_worker_command", lambda: [sys.executable, "-I", "-c", flood])
    started = time.monotonic()
    with pytest.raises(TroglyError, match="sent more than"):
        run(db, "SELECT 1")
    assert time.monotonic() - started < 4.5
    [(process, _args, _kwargs)] = spawned
    assert process.returncode is not None


def test_a_worker_holding_its_pipe_open_through_a_child_still_returns(db, spawned, monkeypatch, tmp_path):
    # The worker starts a child that inherits its stdout and outlives it, so the pipe stays open after the kill.
    child_pid = tmp_path / "child.pid"
    holder = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
              f"open({str(child_pid)!r}, 'w').write(str(child.pid))\n"
              "time.sleep(60)\n")
    monkeypatch.setattr(knowledge_db, "_worker_command", lambda: [sys.executable, "-I", "-c", holder])
    started = time.monotonic()
    try:
        with pytest.raises(TroglyError, match="ran longer than 1 seconds and was stopped"):
            run(db, "SELECT 1", timeout_seconds=1.0)
        assert time.monotonic() - started < 7
        [(process, _args, _kwargs)] = spawned
        assert process.returncode is not None
        assert process.stdout.closed  # the blocked read was cancelled and the pipe closed, not left to the child
    finally:
        if child_pid.exists():
            os.kill(int(child_pid.read_text()), 9)  # the child this test started


@pytest.mark.skipif(os.name != "nt", reason="the reader thread is cancelled through a Windows thread handle")
def test_the_cancelled_reader_is_reached_through_its_own_handle_which_is_then_closed(db, monkeypatch, tmp_path):
    # The handle is opened by the reader thread itself (so its id can't be reused by another thread before the
    # cancel), the cancel goes to that handle, and the handle is closed once the thread has been joined.
    events = []
    real_open, real_cancel, real_close = (knowledge_db._open_own_thread_handle, knowledge_db._cancel_blocked_read,
                                          knowledge_db._close_thread_handle)

    def open_handle():
        handle = real_open()
        events.append(("open", threading.current_thread().name, handle))
        return handle

    monkeypatch.setattr(knowledge_db, "_open_own_thread_handle", open_handle)
    monkeypatch.setattr(knowledge_db, "_cancel_blocked_read",
                        lambda handle: (events.append(("cancel", handle)), real_cancel(handle)))
    monkeypatch.setattr(knowledge_db, "_close_thread_handle",
                        lambda handle: (events.append(("close", handle)), real_close(handle)))
    child_pid = tmp_path / "child.pid"
    holder = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
              f"open({str(child_pid)!r}, 'w').write(str(child.pid))\n"
              "time.sleep(60)\n")
    monkeypatch.setattr(knowledge_db, "_worker_command", lambda: [sys.executable, "-I", "-c", holder])
    try:
        with pytest.raises(TroglyError, match="ran longer than 1 seconds"):
            run(db, "SELECT 1", timeout_seconds=1.0)
    finally:
        if child_pid.exists():
            os.kill(int(child_pid.read_text()), 9)  # the child this test started
    [opened, cancelled, closed] = events
    assert opened[0] == "open" and opened[1] == "knowledge-query-worker-io" and opened[2]
    assert cancelled == ("cancel", opened[2])
    assert closed == ("close", opened[2])


def test_the_reader_thread_handle_is_closed_after_a_normal_query(db, monkeypatch):
    opened, closed = [], []
    real_open, real_close = knowledge_db._open_own_thread_handle, knowledge_db._close_thread_handle
    monkeypatch.setattr(knowledge_db, "_open_own_thread_handle",
                        lambda: opened.append(real_open()) or opened[-1])
    monkeypatch.setattr(knowledge_db, "_close_thread_handle", lambda handle: (closed.append(handle), real_close(handle)))
    run(db, "SELECT 1")
    assert closed == opened == [opened[0]]
    assert (opened[0] is not None) == (os.name == "nt")


def test_a_reader_thread_that_starts_after_the_close_opens_no_handle(db, monkeypatch):
    # A reader stalled past every join must not open a handle that nothing would close.
    closed_event, opened, finished = threading.Event(), [], threading.Event()
    real_close = knowledge_db._close_thread_handle

    class StalledThread(threading.Thread):
        def run(self):
            closed_event.wait(10)
            try:
                super().run()
            finally:
                finished.set()

    monkeypatch.setattr(knowledge_db.threading, "Thread", StalledThread)
    monkeypatch.setattr(knowledge_db, "PIPE_JOIN_SECONDS", 0.1)
    monkeypatch.setattr(knowledge_db, "_open_own_thread_handle", lambda: opened.append(1) or 1)
    monkeypatch.setattr(knowledge_db, "_close_thread_handle",
                        lambda handle: (real_close(handle), closed_event.set()))
    with pytest.raises(TroglyError, match="ran longer than"):
        run(db, "SELECT 1", timeout_seconds=0.2)
    assert finished.wait(10)
    assert opened == []


def test_answer_cap_counts_json_escapes(db):
    # A control character is one byte in SQLite and six as JSON (\u0001).
    sql = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 10) "
           "SELECT printf('%.*c', 4000, char(1)) FROM n")
    result = run(db, sql, limit=50)
    assert "size cap after 1 rows" in result["truncated_reason"]
    assert len(json.dumps(result["rows"], ensure_ascii=False).encode("utf-8")) <= knowledge_db.MAX_RESPONSE_BYTES


def test_column_names_alone_past_the_answer_cap_are_refused(db):
    # 15000 control characters in a quoted name: 90 KB once JSON-escaped, past the 36 KB cap, before any row.
    with pytest.raises(TroglyError, match="column names alone pass the 36 KB answer cap"):
        run(db, 'SELECT 1 AS "' + "\x01" * 15000 + '"')


def test_more_than_100_result_columns_are_refused(db):
    wide = "SELECT " + ", ".join(f"{index} AS c{index}" for index in range(101))
    with pytest.raises(TroglyError, match="too many columns in result set .*at most 100 columns"):
        run(db, wide)
    assert run(db, "SELECT " + ", ".join(f"{index} AS c{index}" for index in range(100)))["columns"][-1] == "c99"


def test_blob_bytes_count_toward_the_answer_cap(db):
    sql = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 20) "
           "SELECT zeroblob(8000) FROM n")
    result = run(db, sql, limit=50)
    assert result["truncated"] is True
    assert "size cap after 4 rows" in result["truncated_reason"]
    assert result["rows"][0] == ["<blob 8000 bytes>"]


def test_printf_past_the_length_limit_gives_null_not_a_huge_string(db):
    # SQLite's printf returns NULL rather than an error when the result would pass SQLITE_LIMIT_LENGTH.
    assert run(db, "SELECT printf('%.*c', 50000000, 'x')")["rows"] == [[None]]


def test_answer_size_is_capped_and_says_why(db):
    sql = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 10) "
           "SELECT printf('%.*c', 8000, 'x') FROM n")
    result = run(db, sql, limit=50)
    assert result["truncated"] is True
    assert "the answer reached the 36 KB size cap after 4 rows; narrow the query" in result["truncated_reason"]
    assert result["row_count"] == 4
    answer = json.dumps({key: value for key, value in result.items()}, ensure_ascii=False, indent=2)
    assert len(answer.encode("utf-8")) <= knowledge_db.MAX_RESPONSE_BYTES + 1000


def test_row_limit_truncation_names_the_limit(db):
    result = run(db, "SELECT name FROM champions", limit=1)
    assert result["truncated"] is True and "limit" in result["truncated_reason"]
    assert "truncated_reason" not in run(db, "SELECT name FROM champions", limit=3)


def test_blobs_come_back_json_safe(db):
    small = run(db, "SELECT randomblob(8)")["rows"][0][0]
    assert isinstance(small, str) and small.startswith("x'") and len(small) == 2 + 16 + 1
    int(small[2:-1], 16)
    assert run(db, "SELECT zeroblob(100)")["rows"] == [["<blob 100 bytes>"]]
    json.dumps(run(db, "SELECT randomblob(8), zeroblob(100), 1, 'a'"))


# Authorizer messages


@pytest.mark.parametrize("sql, action", [
    ("INSERT INTO champions (type_id, name) VALUES (999, 'x')", "INSERT is not permitted"),
    ("DELETE FROM champions", "DELETE is not permitted"),
    ("ATTACH DATABASE ':memory:' AS other", "ATTACH is not permitted"),
    ("DETACH DATABASE main", "DETACH is not permitted"),
    ("PRAGMA query_only = 0", "PRAGMA is not permitted"),
])
def test_authorizer_names_the_refused_action(db, sql, action):
    with pytest.raises(TroglyError, match=action):
        run(db, sql)


# Statement check


@pytest.mark.parametrize("sql", ["SELECT 1; -- note", "SELECT 1; /* note */", "SELECT 1; -- a\n-- b\n;",
                                 "SELECT 1; /* unterminated"])
def test_trailing_comments_after_the_last_semicolon_are_allowed(db, sql):
    assert run(db, sql)["rows"] == [[1]]


@pytest.mark.parametrize("sql", ["SELECT 1; -- note\nDELETE FROM champions", "SELECT 1; /* note */ SELECT 2",
                                 "SELECT 1; -- note\n/* more */ SELECT 2"])
def test_a_second_statement_after_a_comment_is_refused(db, sql):
    with pytest.raises(TroglyError, match="exactly one SQL statement"):
        run(db, sql)


@pytest.mark.parametrize("limit", ["abc", "5", True, False, 5.0, float("inf"), float("nan")])
def test_a_limit_that_is_not_a_whole_number_is_a_trogly_error(db, limit):
    with pytest.raises(TroglyError, match="limit must be a whole number from 1 to 1000"):
        run(db, "SELECT 1", limit=limit)


@pytest.mark.parametrize("sql", [";", "-- note", "/* note */ ;", " ;; ", "-- a\n/* b */"])
def test_a_query_of_only_comments_or_semicolons_is_refused(db, sql):
    with pytest.raises(TroglyError, match="no SQL statement, only comments or semicolons"):
        run(db, sql)


@pytest.mark.parametrize("sql, keyword", [("VACUUM", "VACUUM"), ("VACUUM INTO 'copy.db'", "VACUUM"),
                                          ("/* x */ analyze", "ANALYZE")])
def test_a_refusal_names_the_statement_that_was_sent(db, sql, keyword):
    with pytest.raises(TroglyError, match=f"Only reading is allowed: {keyword} is not permitted") as refused:
        run(db, sql)
    assert "ATTACH" not in str(refused.value) and "INSERT" not in str(refused.value)


# Build failures


def test_a_malformed_field_fails_the_build_cleanly(json_path, db):
    broken = json.loads(json.dumps(KNOWLEDGE))
    broken["champion_types"][0]["base_stats"] = "notadict"
    write_json(json_path, broken, mtime_ns=1_960_000_000_000_000_000)
    with pytest.raises(TroglyError, match="knowledge database couldn't be built: AttributeError"):
        knowledge_db.ensure_db(json_path)
    assert writable_rows(db, "SELECT name FROM champions WHERE type_id = 100") == [("Test Hero",)]
    assert not list(json_path.parent.glob("*.tmp"))


def test_a_value_too_big_for_a_query_to_read_fails_the_build(json_path, db):
    big = json.loads(json.dumps(KNOWLEDGE))
    big["skills"]["3"]["description"] = "x" * (knowledge_db.MAX_VALUE_BYTES + 1)
    write_json(json_path, big, mtime_ns=1_965_000_000_000_000_000)
    with pytest.raises(TroglyError, match="skills.description has a value of 1000001 bytes, more than the 1000000"):
        knowledge_db.ensure_db(json_path)
    assert writable_rows(db, "SELECT name FROM champions WHERE type_id = 100") == [("Test Hero",)]
    assert not list(json_path.parent.glob("*.tmp"))
    big["skills"]["3"]["description"] = "x" * knowledge_db.MAX_VALUE_BYTES  # exactly the limit builds and reads
    write_json(json_path, big, mtime_ns=1_966_000_000_000_000_000)
    knowledge_db.ensure_db(json_path)
    assert run(db, "SELECT length(description) FROM skills WHERE skill_id = 3")["rows"] == [[1_000_000]]


def test_a_missing_json_fails_the_build_as_a_trogly_error(tmp_path):
    with pytest.raises(TroglyError, match="knowledge database couldn't be built"):
        knowledge_db.build(tmp_path / "knowledge.json")


def test_leftover_temp_files_are_removed_and_only_those(json_path):
    folder = json_path.parent
    old = time.time() - 3600
    leftover, running, unrelated = (folder / "knowledge.db.abc123.tmp", folder / "knowledge.db.fresh.tmp",
                                    folder / "other.db.abc.tmp")
    for path in (leftover, running, unrelated):
        path.write_bytes(b"x")
    for path in (leftover, unrelated):
        os.utime(path, (old, old))
    knowledge_db.build(json_path)
    assert not leftover.exists()
    assert running.exists() and unrelated.exists()


def test_leftover_build_journals_are_removed_and_a_running_builds_journal_is_kept(json_path):
    # SQLite writes knowledge.db.<random>.tmp-journal beside a build's temp file; a killed build leaves it behind.
    folder = json_path.parent
    old = time.time() - 3600
    leftover, running, unrelated = (folder / "knowledge.db.abc123.tmp-journal",
                                    folder / "knowledge.db.fresh.tmp-journal", folder / "other.db.abc.tmp-journal")
    for path in (leftover, running, unrelated):
        path.write_bytes(b"x")
    for path in (leftover, unrelated):
        os.utime(path, (old, old))
    knowledge_db.build(json_path)
    assert not leftover.exists()
    assert running.exists() and unrelated.exists()


# Swapping in a new database and stale answers


def test_swap_waits_longer_than_the_query_time_cap(json_path, db, monkeypatch):
    assert knowledge_db.REPLACE_WAIT_SECONDS > knowledge_db.TIMEOUT_SECONDS
    real_replace = os.replace
    calls = []

    def busy_then_free(source, target):
        calls.append(time.monotonic())
        if len(calls) < 4:
            raise PermissionError("in use")
        real_replace(source, target)

    monkeypatch.setattr(knowledge_db, "REPLACE_PAUSE_SECONDS", 0.01)
    monkeypatch.setattr(knowledge_db.os, "replace", busy_then_free)
    knowledge_db.build(json_path)
    assert len(calls) == 4


def _change_json(json_path, name="Renamed Hero", mtime_ns=1_990_000_000_000_000_000):
    changed = json.loads(json.dumps(KNOWLEDGE))
    changed["champion_types"][0]["name"] = name
    write_json(json_path, changed, mtime_ns=mtime_ns)


def test_query_answers_stale_from_the_previous_database_when_the_swap_stays_locked(json_path, db, monkeypatch):
    def always_busy(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(knowledge_db, "REPLACE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(knowledge_db, "REPLACE_PAUSE_SECONDS", 0.01)
    monkeypatch.setattr(knowledge_db.os, "replace", always_busy)
    _change_json(json_path)
    result = knowledge_db.query_knowledge(json_path.parents[2], "SELECT name FROM champions WHERE type_id = 100")
    assert result["rows"] == [["Test Hero"]]
    assert result["stale"] is True
    assert "stayed in use" in result["stale_reason"]
    assert not list(json_path.parent.glob("*.tmp"))


def test_query_answers_stale_when_the_new_json_is_broken(json_path, db):
    json_path.write_text("{ not json", encoding="utf-8")
    os.utime(json_path, ns=(1_970_000_000_000_000_000,) * 2)
    result = knowledge_db.query_knowledge(json_path.parents[2], "SELECT COUNT(*) FROM champions")
    assert result["rows"] == [[3]] and result["stale"] is True
    assert "couldn't be read" in result["stale_reason"]


@pytest.mark.parametrize("stored, layout", [(knowledge_db.SCHEMA_VERSION - 1, "an older layout"),
                                            (knowledge_db.SCHEMA_VERSION + 1, "a different layout"),
                                            (None, "a different layout")])
def test_a_previous_database_with_another_schema_is_not_served(json_path, db, stored, layout):
    connection = sqlite3.connect(db)
    try:
        with connection:
            if stored is None:
                connection.execute("DELETE FROM meta WHERE key = 'schema_version'")
            else:
                connection.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(stored),))
    finally:
        connection.close()
    json_path.write_text("{ not json", encoding="utf-8")
    os.utime(json_path, ns=(1_980_000_000_000_000_000,) * 2)
    with pytest.raises(TroglyError, match=f"couldn't be read.*{layout}"):
        knowledge_db.query_knowledge(json_path.parents[2], "SELECT COUNT(*) FROM champions")


def test_query_without_a_previous_database_returns_the_build_error(json_path):
    json_path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(TroglyError, match="couldn't be read"):
        knowledge_db.query_knowledge(json_path.parents[2], "SELECT 1")
    assert not knowledge_db.db_path_for(json_path).exists()


# refresh_knowledge


def test_rebuild_takes_the_build_lock(json_path):
    done = threading.Event()
    with knowledge_db._build_lock:
        worker = threading.Thread(target=lambda: (knowledge_db.rebuild(json_path), done.set()))
        worker.start()
        worker.join(0.5)
        assert not done.is_set()
    worker.join(10)
    assert done.is_set()


def test_refresh_reports_a_failed_database_build_beside_a_good_export(json_path, monkeypatch):
    knowledge_mcp = pytest.importorskip("knowledge_mcp")
    monkeypatch.setattr(knowledge_mcp.knowledge_tools, "export_knowledge", lambda home: {"exported": True})

    def broken(path):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(knowledge_mcp.knowledge_db, "rebuild", broken)
    result = knowledge_mcp.refresh_with_database(json_path.parents[2])
    assert result["exported"] is True
    assert result["query_database"] == {"rebuilt": False, "error": "disk on fire"}


def test_refresh_rebuilds_through_the_locked_rebuild(json_path, monkeypatch):
    knowledge_mcp = pytest.importorskip("knowledge_mcp")
    monkeypatch.setattr(knowledge_mcp.knowledge_tools, "export_knowledge", lambda home: {"exported": True})
    calls = []
    real_rebuild = knowledge_db.rebuild
    monkeypatch.setattr(knowledge_mcp.knowledge_db, "rebuild", lambda path: calls.append(path) or real_rebuild(path))
    result = knowledge_mcp.refresh_with_database(json_path.parents[2])
    assert calls == [json_path]
    assert result["query_database"]["rebuilt"] is True
