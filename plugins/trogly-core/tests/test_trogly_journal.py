import copy
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trogly_journal  # noqa: E402
from test_trogly_db import write_state  # noqa: E402
from test_trogly_state import STATE  # noqa: E402
from trogly_db import MIGRATIONS, Ledger, db_path  # noqa: E402
from trogly_state import TroglyError  # noqa: E402

OLD_MS = 1_700_000_000_000  # 2023-11-14, far outside the keep period


def now_ms():
    return int(time.time() * 1000)


def write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


def hero(hero_id, type_id, name, team, slot):
    return {"id": hero_id, "type_id": type_id, "name": name, "team": team, "slot": slot}


def turn_line(round_number, turn, active_id, heroes):
    return {"ms": 0, "utc_ms": 0, "round": round_number, "turn": turn, "active": 1, "active_id": active_id,
            "heroes": [{**h, "spd": 100 + h["id"], "hp": 900, "max_hp": 1000 + h["id"]} for h in heroes]}


def write_pair(home, name, battle_extra=None, utc_ms=None, actions=(), end_extra=None, turns=None, heroes=None):
    folder = home / "data" / "journal"
    roster = heroes or [hero(1, 100, "Alpha", 1, 1), hero(2, 101, "Beta", 1, 2),
                        hero(7, 900, "Head of Fury", 2, 1), hero(8, 901, "Head of Calm", 2, 2)]
    battle = {"type": "battle", "utc_ms": utc_ms or now_ms(), "stage_id": None, "kind_id": None,
              "hydra_difficulty": None, "alliance_boss_id": None, "chimera_difficulty": None, "heroes": roster,
              **(battle_extra or {})}
    end = {"type": "end", "utc_ms": battle["utc_ms"] + 90_000, "round": 4, "turn": 9, "battle_finished": True,
           "give_up": False, "complete": True, "ids_only": False,
           "heroes": [{**h, "hp": 0 if h["team"] == 2 else 500, "max_hp": 1000 + h["id"], "damage_taken": 0,
                       "dead": h["team"] == 2} for h in roster], **(end_extra or {})}
    write_jsonl(folder / f"{name}.actions.jsonl", [battle, *actions, end])
    turn_lines = turns if turns is not None else [
        turn_line(1, 1, 1, roster), turn_line(1, 2, 7, roster), turn_line(2, 1, 1, roster), turn_line(2, 2, 1, roster)]
    write_jsonl(folder / f"{name}.jsonl", turn_lines)


def ended(dead_ids):
    """End-line hero entries for the default roster: heroes in dead_ids are dead, the rest of team 1 / 2 as listed."""
    roster = [hero(1, 100, "Alpha", 1, 1), hero(2, 101, "Beta", 1, 2),
              hero(7, 900, "Head of Fury", 2, 1), hero(8, 901, "Head of Calm", 2, 2)]
    return [{**h, "hp": 0 if h["id"] in dead_ids else 5, "max_hp": 9, "damage_taken": 0, "dead": h["id"] in dead_ids}
            for h in roster]


def hit(hero_id, producer, target, **fields):
    return {"type": "action", "round": 1, "turn": 1, "hero": hero_id, "active": producer, "producer": producer,
            "owner": producer, "target": target, "skill": 5, "effect": 0, "kind": 1, "status": 0, **fields}


HYDRA_ACTIONS = [
    {"type": "skill", "round": 1, "turn": 1, "hero": 1, "skill": 5, "target": 7, "counter": False, "team_attack": False},
    hit(1, 1, 7, damage=100, damage_to_enemy=100),
    hit(7, 1, 7, damage_taken=100),
    hit(1, 1, 7, damage=0, cocoon_damage=20000, proc=True, from_status=True),
    hit(1, 1, 8, damage=0, digestion_damage=50),
    hit(2, 2, 1, heal=30),
    hit(2, 2, 1, damage=999),  # friendly fire: not counted as damage dealt
    hit(7, 7, 1, damage=40),
    hit(1, 7, 1, damage_taken=40),
    {"type": "dead", "round": 1, "turn": 3, "hero": 7, "dead": True},
    {"type": "dead", "round": 1, "turn": 4, "hero": 7, "dead": False},
    {"type": "dead", "round": 2, "turn": 6, "hero": 7, "dead": True},
    {"type": "dead", "round": 2, "turn": 5, "hero": 2, "dead": True},
    {"type": "dead", "round": 2, "turn": 6, "hero": 2, "dead": False},
    {"type": "hero", "round": 2, "turn": 7, "hero": 10, "id": 10, "type_id": 900, "name": "Head of Fury", "team": 2,
     "slot": 1, "max_hp": 500},
    hit(10, 1, 10, damage_taken=500),
]


STORED_ACTIONS = len([a for a in HYDRA_ACTIONS if a["type"] != "hero"])


def hydra_pair(home, name="hydra1", utc_ms=None, **kwargs):
    # The new head (10) takes slot 1 again; it is dead at the end like the other heads.
    roster = [hero(1, 100, "Alpha", 1, 1), hero(2, 101, "Beta", 1, 2), hero(7, 900, "Head of Fury", 2, 1),
              hero(8, 901, "Head of Calm", 2, 2)]
    write_pair(home, name, {"hydra_difficulty": 1}, utc_ms, HYDRA_ACTIONS, heroes=roster,
               end_extra={"heroes": [
                   {**h, "hp": 0 if h["team"] == 2 else 500, "max_hp": 1000 + h["id"], "damage_taken": 0,
                    "dead": h["team"] == 2} for h in [*roster, hero(10, 900, "Head of Fury", 2, 1)]]}, **kwargs)


@pytest.fixture
def ledger(tmp_path):
    with Ledger(tmp_path) as opened:
        yield opened


def rows(ledger, sql, *args):
    return [dict(row) for row in ledger.connection.execute(sql, args)]


def test_v2_database_upgrades_to_latest(tmp_path):
    path = db_path(tmp_path)
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as old:
        old.executescript(MIGRATIONS[0])
        old.executescript(MIGRATIONS[1])
        old.execute("PRAGMA user_version = 2")
        old.commit()
    with Ledger(tmp_path) as upgraded:
        assert upgraded.connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        columns = {row[1] for row in upgraded.connection.execute("PRAGMA table_info(battle_heroes)")}
        assert {"hero_id", "joined_turn", "healing", "died_turn"} <= columns
        assert upgraded.connection.execute("SELECT COUNT(*) FROM battle_actions").fetchone()[0] == 0
        assert "type_id" in {row[1] for row in upgraded.connection.execute("PRAGMA table_info(snapshot_champions)")}


def test_hydra_battle_import_and_totals(tmp_path, ledger):
    hydra_pair(tmp_path)
    result = ledger.import_journal()
    assert (result["imported"], result["malformed"]) == (1, [])
    battle = rows(ledger, "SELECT * FROM battles")[0]
    assert battle["encounter"] == "hydra:hard"
    assert battle["difficulty"] == "hard"
    assert battle["result"] == "finished"
    assert (battle["rounds"], battle["ended_turn"], battle["duration_seconds"]) == (4, 9, 90.0)
    assert battle["source"] == "journal"
    assert battle["action_log_path"] == "data/journal/hydra1.actions.jsonl"
    assert battle["started_at"].endswith("+00:00")

    heroes = {h["hero_id"]: h for h in rows(ledger, "SELECT * FROM battle_heroes ORDER BY hero_id")}
    # Both Hydra heads of slot 1 are stored.
    assert {7, 10} <= set(heroes) and heroes[7]["slot"] == heroes[10]["slot"] == 1
    assert (heroes[7]["joined_turn"], heroes[10]["joined_turn"], heroes[1]["joined_turn"]) == (0, 7, 0)
    # damage_dealt: damage + cocoon + digestion, enemy targets only; friendly fire ignored.
    assert heroes[1]["damage_dealt"] == 100 + 20000 + 50
    assert heroes[7]["damage_dealt"] == 40
    assert heroes[1]["damage_taken"] == 40
    assert heroes[7]["damage_taken"] == 100
    assert heroes[10]["damage_taken"] == 500
    assert heroes[2]["healing"] == 30 and heroes[1]["healing"] == 0
    # Deaths and revivals.
    assert (heroes[7]["deaths"], heroes[7]["died_turn"]) == (2, 6)
    assert (heroes[2]["deaths"], heroes[2]["died_turn"]) == (1, None)
    # Starting stats from the first turn line; max_hp for the hero line comes from the hero line.
    assert json.loads(heroes[1]["battle_stats_json"]) == {"spd": 101, "max_hp": 1001}
    assert heroes[7]["battle_stats_json"] is None
    assert heroes[10]["max_hp"] == 500
    assert heroes[1]["turns_taken"] == 3 and heroes[7]["turns_taken"] == 1 and heroes[8]["turns_taken"] == 0


def test_action_rows_keep_order_and_extras(tmp_path, ledger):
    hydra_pair(tmp_path)
    ledger.import_journal()
    actions = rows(ledger, "SELECT * FROM battle_actions ORDER BY seq")
    assert len(actions) == STORED_ACTIONS
    assert [a["line"] for a in actions[:2]] == ["skill", "action"]
    cocoon = actions[3]
    assert cocoon["damage"] == 0
    assert json.loads(cocoon["extra_json"]) == {"active": 1, "owner": 1, "cocoon_damage": 20000, "proc": True,
                                                "from_status": True}
    assert actions[1]["seq"] < actions[2]["seq"]
    assert json.loads(actions[9]["extra_json"]) == {"dead": True}


def test_champion_fill_needs_exactly_one_match(tmp_path, ledger):
    state = copy.deepcopy(STATE)
    state["champions"][0]["type_id"] = 100  # Thor: the only champion of type 100
    for champion in state["champions"][1:]:
        champion["type_id"] = 101  # two copies of type 101
    ledger.import_snapshot(write_state(tmp_path, state))
    hydra_pair(tmp_path)
    ledger.import_journal()
    heroes = {h["hero_id"]: h for h in rows(ledger, "SELECT * FROM battle_heroes")}
    assert heroes[1]["champion_id"] == "16109"
    assert json.loads(heroes[1]["artifact_ids_json"]) == sorted(
        state["champions"][0]["equipped_artifact_ids"].values())
    assert heroes[2]["champion_id"] is None
    assert heroes[7]["champion_id"] is None
    battle = rows(ledger, "SELECT snapshot_id FROM battles")[0]
    assert battle["snapshot_id"] == ledger.history()[0]["id"]


def test_encounter_and_result_mapping(tmp_path, ledger):
    write_pair(tmp_path, "stage_win", {"stage_id": 12345, "kind_id": 3})
    write_pair(tmp_path, "stage_loss", {"stage_id": 12345}, end_extra={"heroes": ended([1, 2])})
    write_pair(tmp_path, "stage_open", {"stage_id": 12345}, end_extra={"heroes": ended([1, 8])})
    write_pair(tmp_path, "stage_quit", {"stage_id": 12345}, end_extra={"give_up": True})
    write_pair(tmp_path, "chimera", {"chimera_difficulty": 5})
    write_pair(tmp_path, "clan_boss", {"alliance_boss_id": 77})
    write_pair(tmp_path, "hydra_0", {"hydra_difficulty": 0})
    ledger.import_journal()
    by_path = {r["action_log_path"].split("/")[-1].split(".")[0]: r for r in rows(ledger, "SELECT * FROM battles")}
    assert (by_path["stage_win"]["encounter"], by_path["stage_win"]["result"]) == ("stage:12345", "win")
    assert by_path["stage_win"]["kind_id"] == 3 and by_path["stage_win"]["stage_id"] == 12345
    assert by_path["stage_loss"]["result"] == "loss"
    assert by_path["stage_open"]["result"] is None
    assert by_path["stage_quit"]["result"] == "abandoned" and by_path["stage_quit"]["give_up"] == 1
    assert (by_path["chimera"]["encounter"], by_path["chimera"]["result"]) == ("chimera:ultra_nightmare", "finished")
    assert by_path["clan_boss"]["encounter"] == "general:clan_boss"
    assert by_path["hydra_0"]["encounter"] == "hydra:normal"


def test_reimport_is_idempotent(tmp_path, ledger):
    hydra_pair(tmp_path)
    assert ledger.import_journal()["imported"] == 1
    second = ledger.import_journal()
    assert (second["imported"], second["already_imported"]) == (0, 1)
    assert ledger.connection.execute("SELECT COUNT(*) FROM battles").fetchone()[0] == 1
    assert ledger.connection.execute("SELECT COUNT(*) FROM battle_actions").fetchone()[0] == STORED_ACTIONS


def test_malformed_file_is_skipped_and_nothing_written(tmp_path, ledger):
    hydra_pair(tmp_path, "good")
    hydra_pair(tmp_path, "bad")
    sidecar = tmp_path / "data" / "journal" / "bad.actions.jsonl"
    sidecar.write_text(sidecar.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    write_jsonl(tmp_path / "data" / "journal" / "nobattle.actions.jsonl", [{"type": "end", "utc_ms": 1}])
    write_jsonl(tmp_path / "data" / "journal" / "nobattle.jsonl", [])
    write_jsonl(tmp_path / "data" / "journal" / "lonely.actions.jsonl", [])  # no turn file yet
    result = ledger.import_journal()
    assert result["imported"] == 1
    assert sorted(item["file"] for item in result["malformed"]) == ["bad.actions.jsonl", "nobattle.actions.jsonl"]
    assert result["incomplete"] == ["lonely.actions.jsonl"]
    assert [r["action_log_path"] for r in rows(ledger, "SELECT action_log_path FROM battles")] == [
        "data/journal/good.actions.jsonl"]
    assert ledger.connection.execute("SELECT COUNT(*) FROM battle_actions").fetchone()[0] == STORED_ACTIONS


def test_half_written_battle_rolls_back(tmp_path, ledger):
    # A duplicate hero line in the battle roster is fine, but an action row that violates the schema must not leave
    # a battle row behind.
    hydra_pair(tmp_path)
    sidecar = tmp_path / "data" / "journal" / "hydra1.actions.jsonl"
    lines = sidecar.read_text(encoding="utf-8").splitlines()
    lines.insert(2, json.dumps({"type": "action", "round": 1, "turn": 1, "hero": 1, "status": [1, 2]}))
    sidecar.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = ledger.import_journal()
    assert result["imported"] == 0 and len(result["malformed"]) == 1
    for table in ("battles", "battle_heroes", "battle_actions"):
        assert ledger.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_trim_removes_old_stage_actions_only(tmp_path, ledger):
    write_pair(tmp_path, "stage_old", {"stage_id": 1}, utc_ms=OLD_MS, actions=[hit(1, 1, 7, damage=5)])
    write_pair(tmp_path, "stage_new", {"stage_id": 1}, actions=[hit(1, 1, 7, damage=5)])
    hydra_pair(tmp_path, "hydra_old", utc_ms=OLD_MS)
    result = ledger.import_journal()
    assert result["imported"] == 3 and result["actions_trimmed"] == 1
    counts = {r["encounter"] + str(r["id"]): r["n"] for r in rows(
        ledger, "SELECT b.id, b.encounter, COUNT(a.seq) AS n FROM battles b LEFT JOIN battle_actions a"
                " ON a.battle_id = b.id GROUP BY b.id")}
    assert sorted(counts.values()) == [0, 1, STORED_ACTIONS]
    assert ledger.connection.execute("SELECT COUNT(*) FROM battles").fetchone()[0] == 3
    assert ledger.connection.execute("SELECT COUNT(*) FROM battle_heroes WHERE battle_id = 1").fetchone()[0] > 0


def test_keep_days_setting_is_respected(tmp_path, ledger):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "config.json").write_text(json.dumps({"journal_keep_actions_days": 100000}), encoding="utf-8")
    write_pair(tmp_path, "stage_old", {"stage_id": 1}, utc_ms=OLD_MS, actions=[hit(1, 1, 7, damage=5)])
    result = ledger.import_journal()
    assert result["actions_trimmed"] == 0
    assert ledger.connection.execute("SELECT COUNT(*) FROM battle_actions").fetchone()[0] == 1


def test_journal_enabled_read_and_set(tmp_path):
    assert trogly_journal.journal_enabled(tmp_path) is True
    assert trogly_journal.set_journal_enabled(False, tmp_path) == {"journal_enabled": False, "saved": True}
    assert trogly_journal.journal_enabled(tmp_path) is False
    config = json.loads((tmp_path / "data" / "config.json").read_text(encoding="utf-8"))
    assert config["journal_enabled"] is False
    trogly_journal.set_journal_enabled(True, tmp_path)
    assert trogly_journal.journal_enabled(tmp_path) is True


def test_set_journal_keeps_other_config(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "config.json").write_text(json.dumps({"agent_path": "x"}), encoding="utf-8")
    trogly_journal.set_journal_enabled(False, tmp_path)
    config = json.loads((tmp_path / "data" / "config.json").read_text(encoding="utf-8"))
    assert config == {"agent_path": "x", "journal_enabled": False}


def test_ledger_queries(tmp_path, ledger):
    hydra_pair(tmp_path)
    write_pair(tmp_path, "stage", {"stage_id": 9})
    ledger.import_journal()
    assert [b["encounter"] for b in ledger.find_battles(encounter="hydra")["battles"]] == ["hydra:hard"]
    assert len(ledger.find_battles(champion="alp")["battles"]) == 2
    assert {b["player_team"] for b in ledger.find_battles()["battles"]} == {1}
    assert len(ledger.find_battles(champion="900")["battles"]) == 2
    assert [b["result"] for b in ledger.find_battles(result="win")["battles"]] == ["win"]
    assert ledger.find_battles(since="2999-01-01")["battles"] == []
    with pytest.raises(TroglyError):
        ledger.find_battles(result="bogus")
    with pytest.raises(TroglyError):
        ledger.battle_stats(999)


mcp = pytest.importorskip("mcp.server.fastmcp")


def test_mcp_tools_happy_path(tmp_path, monkeypatch):
    monkeypatch.setenv("TROGLY_HOME", str(tmp_path))
    import trogly_mcp

    hydra_pair(tmp_path)
    imported = trogly_mcp.import_battles()
    assert imported["imported"] == 1

    found = trogly_mcp.find_battles(encounter="hydra", champion="Alpha")
    battle_id = found["battles"][0]["id"]
    assert found["battles"][0]["team_damage"] == 20150 + 0 + 0

    stats = trogly_mcp.battle_stats(battle_id)
    assert stats["battle"]["encounter"] == "hydra:hard"
    assert [(h["team"], h["slot"]) for h in stats["heroes"]] == sorted((h["team"], h["slot"]) for h in stats["heroes"])
    assert "actions" not in stats

    actions = trogly_mcp.battle_actions(battle_id, hero=2)
    assert actions["truncated"] is False and actions["actions"]
    assert all(2 in (a.get("hero"), a.get("producer"), a.get("target")) for a in actions["actions"])
    assert trogly_mcp.battle_actions(battle_id, round=2, limit=1)["truncated"] is True

    recorded = trogly_mcp.record_battle("stage:42", "win", notes="by hand", started_at="2026-12-01")
    assert recorded["recorded"]["source"] == "manual"
    assert recorded["recorded"]["opponent"] == {"notes": "by hand"}
    assert recorded["recorded"]["action_log_path"] is None
    assert "error" in trogly_mcp.record_battle("nonsense:thing")
    assert "error" in trogly_mcp.record_battle("stage:42", "draw")
    assert "error" in trogly_mcp.battle_stats(9999)

    assert trogly_mcp.set_journal(False) == {"journal_enabled": False, "saved": True}
    assert trogly_journal.journal_enabled(tmp_path) is False


def legacy_turn(turn, heroes):
    return {"ms": 0, "utc_ms": 0, "round": 1, "turn": turn, "active": 1, "active_id": 1,
            "heroes": [{"id": h[0], "spd": 100, "hp": 10, "max_hp": h[1], "dead": h[2]} for h in heroes]}


def test_older_recording_without_dead_lines_or_hero_turn(tmp_path, ledger):
    roster = [hero(1, 100, "Alpha", 1, 1), hero(7, 900, "Head of Fury", 2, 1)]
    turns = [legacy_turn(1, [(1, 1000, False), (7, 800, False)]),
             legacy_turn(2, [(1, 1000, False), (7, 800, True)]),
             legacy_turn(3, [(1, 1000, False), (7, 800, True), (10, 600, False)])]
    new_head = {"type": "hero", "round": 1, "hero": 10, "id": 10, "type_id": 900, "name": "Head of Fury",
                "team": 2, "slot": 1}  # no turn, no max_hp
    end_heroes = [{**h, "hp": 0 if h["team"] == 2 else 5, "max_hp": 9, "damage_taken": 0, "dead": h["team"] == 2}
                  for h in [*roster, hero(10, 900, "Head of Fury", 2, 1)]]
    write_pair(tmp_path, "old", {"hydra_difficulty": 3}, actions=[new_head], heroes=roster, turns=turns,
               end_extra={"heroes": end_heroes, "turn": 9})
    assert ledger.import_journal()["imported"] == 1
    heroes = {h["hero_id"]: h for h in rows(ledger, "SELECT * FROM battle_heroes")}
    assert (heroes[7]["deaths"], heroes[7]["died_turn"], heroes[7]["joined_turn"]) == (1, 2, 0)
    assert (heroes[10]["joined_turn"], heroes[10]["max_hp"]) == (3, 600)
    # Dead at the end, never seen dead in a turn line: one death at the end line's turn.
    assert (heroes[10]["deaths"], heroes[10]["died_turn"]) == (1, 9)
    assert (heroes[1]["deaths"], heroes[1]["died_turn"]) == (0, None)


def test_bare_boss_kinds_find_general_fallback(tmp_path, ledger):
    write_pair(tmp_path, "cb", {"alliance_boss_id": 77})
    write_pair(tmp_path, "hy", {"hydra_difficulty": 9})
    ledger.import_journal()
    assert [b["encounter"] for b in ledger.find_battles(encounter="clan_boss")["battles"]] == ["general:clan_boss"]
    assert [b["encounter"] for b in ledger.find_battles(encounter="hydra")["battles"]] == ["general:hydra"]


def test_absurd_times_and_deep_nesting_skip_only_that_file(tmp_path, ledger):
    hydra_pair(tmp_path, "good")
    write_pair(tmp_path, "absurd", {"hydra_difficulty": 1}, utc_ms=10 ** 20)
    write_pair(tmp_path, "deep", {"hydra_difficulty": 1})
    folder = tmp_path / "data" / "journal"
    sidecar = folder / "deep.actions.jsonl"
    sidecar.write_text(sidecar.read_text(encoding="utf-8") + "[" * 200000 + "\n", encoding="utf-8")
    result = ledger.import_journal()
    assert result["imported"] == 1
    assert sorted(m["file"] for m in result["malformed"]) == ["absurd.actions.jsonl", "deep.actions.jsonl"]


def test_snapshot_must_predate_the_battle(tmp_path, ledger):
    state = copy.deepcopy(STATE)
    state["champions"][0]["type_id"] = 100
    ledger.import_snapshot(write_state(tmp_path, state))
    hydra_pair(tmp_path, "before", utc_ms=OLD_MS)
    hydra_pair(tmp_path, "after")
    ledger.import_journal()
    by_name = {r["action_log_path"].split("/")[-1].split(".")[0]: r for r in rows(ledger, "SELECT * FROM battles")}
    assert by_name["before"]["snapshot_id"] is None
    assert by_name["after"]["snapshot_id"] is not None
    champion_ids = {r["battle_id"]: r["champion_id"] for r in rows(
        ledger, "SELECT battle_id, champion_id FROM battle_heroes WHERE hero_id = 1")}
    assert champion_ids[by_name["before"]["id"]] is None
    assert champion_ids[by_name["after"]["id"]] == "16109"


def test_failed_migration_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    import trogly_db

    path = db_path(tmp_path)
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as old:
        old.executescript(MIGRATIONS[0])
        old.executescript(MIGRATIONS[1])
        old.execute("PRAGMA user_version = 2")
        old.commit()
    broken = MIGRATIONS[2].replace("COMMIT;", "SELECT * FROM no_such_table; COMMIT;")
    monkeypatch.setattr(trogly_db, "MIGRATIONS", [*MIGRATIONS[:2], broken])
    with pytest.raises(sqlite3.OperationalError):
        Ledger(tmp_path)
    monkeypatch.undo()
    with Ledger(tmp_path) as retried:
        assert retried.connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_hero_id_zero_and_since_validation(tmp_path, ledger):
    roster = [hero(0, 100, "Alpha", 1, 1), hero(7, 900, "Head of Fury", 2, 1)]
    write_pair(tmp_path, "zero", {"stage_id": 4}, heroes=roster, actions=[
        hit(0, 0, 7, damage=5), hit(7, 7, 7, damage=9)])
    ledger.import_journal()
    only_zero = ledger.battle_actions(1, hero=0)["actions"]
    assert len(only_zero) == 1 and only_zero[0]["producer"] == 0
    assert len(ledger.battle_actions(1)["actions"]) == 2
    assert len(ledger.battle_actions(1, round_number=1)["actions"]) == 2
    assert len(ledger.find_battles(since="2020-01-01")["battles"]) == 1
    assert len(ledger.find_battles(since="2020-01-01T10:00:00Z")["battles"]) == 1
    with pytest.raises(TroglyError):
        ledger.find_battles(since="last tuesday")


def test_snapshot_choice_uses_real_time_not_text_order(tmp_path, ledger):
    # Text order says "...T23:00-05:00" < "...T10:00+00:00"? No: it sorts after. Real time: 04:00Z is earlier.
    for read_at, level in (("2026-12-01T10:00:00+00:00", 1), ("2026-12-01T23:00:00-05:00", 2)):
        ledger.connection.execute(
            "INSERT INTO snapshots (read_at, imported_at, level, champion_count, artifact_count, resources_json,"
            " shards_json) VALUES (?, ?, ?, 0, 0, '{}', '{}')", (read_at, read_at, level))
    ledger.connection.commit()
    ids = {r["level"]: r["id"] for r in rows(ledger, "SELECT id, level FROM snapshots")}
    # 2026-12-01T12:00Z: the -05:00 snapshot is really 2026-12-02T04:00Z (later), so only the 10:00Z one qualifies.
    assert trogly_journal._snapshot_at(ledger.connection, "2026-12-01T12:00:00+00:00") == ids[1]
    assert trogly_journal._snapshot_at(ledger.connection, "2026-12-02T05:00:00+00:00") == ids[2]
    assert trogly_journal._snapshot_at(ledger.connection, "2026-11-30T00:00:00+00:00") is None


def test_end_line_without_dead_flag_uses_last_turn_flag(tmp_path, ledger):
    roster = [hero(1, 100, "Alpha", 1, 1), hero(7, 900, "Head of Fury", 2, 1)]
    turns = [legacy_turn(1, [(1, 10, False), (7, 10, False)]), legacy_turn(2, [(1, 10, False), (7, 10, True)])]
    bare_end = [{"id": h["id"], "type_id": h["type_id"], "name": h["name"], "team": h["team"], "hp": 1, "max_hp": 10}
                for h in roster]
    write_pair(tmp_path, "nodead", {"stage_id": 3}, heroes=roster, turns=turns, end_extra={"heroes": bare_end})
    ledger.import_journal()
    heroes = {h["hero_id"]: h for h in rows(ledger, "SELECT * FROM battle_heroes")}
    assert (heroes[7]["deaths"], heroes[7]["died_turn"]) == (1, 2)
    assert heroes[1]["died_turn"] is None
    assert rows(ledger, "SELECT result FROM battles")[0]["result"] == "win"


def test_refresh_account_also_imports_recorded_battles(tmp_path, monkeypatch):
    monkeypatch.setenv("TROGLY_HOME", str(tmp_path))
    import trogly_mcp

    write_state(tmp_path, STATE)
    monkeypatch.setattr(trogly_mcp.trogly_state, "refresh_account", lambda agent: {"refreshed": True})
    hydra_pair(tmp_path)

    first = trogly_mcp.refresh_account()
    assert first["refreshed"] is True
    assert first["battles"]["imported"] == 1
    assert trogly_mcp.refresh_account()["battles"]["already_imported"] == 1


def test_refresh_account_survives_a_journal_error(tmp_path, monkeypatch):
    monkeypatch.setenv("TROGLY_HOME", str(tmp_path))
    import trogly_mcp

    write_state(tmp_path, STATE)
    monkeypatch.setattr(trogly_mcp.trogly_state, "refresh_account", lambda agent: {"refreshed": True})

    def broken(self):
        raise RuntimeError("journal broke")

    monkeypatch.setattr(Ledger, "import_journal", broken)
    result = trogly_mcp.refresh_account()
    assert result["refreshed"] is True
    assert result["history"]["imported"] is True
    assert result["battles"] == {"error": "journal broke"}
