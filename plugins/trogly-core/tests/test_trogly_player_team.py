"""Player side detection for journal battles: live Arena can put the player on team 1 or team 2."""

import copy
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from test_trogly_db import write_state  # noqa: E402
from test_trogly_journal import OLD_MS, hero, hit, rows, turn_line, write_pair  # noqa: E402
from test_trogly_state import STATE  # noqa: E402
from trogly_db import MIGRATIONS, Ledger, db_path  # noqa: E402

# Account champion ids 16109, 7, 8 are game types 100, 101, 102.
TYPES = {"16109": 100, "7": 101, "8": 102}
# The same account, but its champions share the types of the enemies in ROSTER_P2 (so the player is team 1).
ENEMY_TYPES = {"16109": 900, "7": 901, "8": 903}
START_MS = 1_800_000_000_000  # 2027-01-15T08:00:00Z


def typed_state(read_at=None, types=TYPES):
    state = copy.deepcopy(STATE)
    for champion in state["champions"]:
        champion["type_id"] = types[champion["id"]]
    if read_at:
        state["last_updated"] = read_at
    return state


def untyped_state(read_at):
    state = copy.deepcopy(STATE)
    state["last_updated"] = read_at
    return state


def end_heroes(roster, dead_ids):
    return [{**h, "hp": 0 if h["id"] in dead_ids else 5, "max_hp": 9, "damage_taken": 0, "dead": h["id"] in dead_ids}
            for h in roster]


# Player's three champions on team 2, two enemies on team 1.
ROSTER_P2 = [hero(21, 900, "Enemy A", 1, 1), hero(22, 901, "Enemy B", 1, 2),
             hero(11, 100, "Thor", 2, 1), hero(12, 101, "Kael", 2, 2), hero(13, 102, "Kael", 2, 3)]


def arena_pair(home, name, roster=ROSTER_P2, dead=(21, 22), battle_extra=None, **kwargs):
    write_pair(home, name, {"kind_id": 6, **(battle_extra or {})}, heroes=roster,
               end_extra={"heroes": end_heroes(roster, set(dead))}, turns=[turn_line(1, 1, 11, roster)], **kwargs)


@pytest.fixture
def ledger(tmp_path):
    with Ledger(tmp_path) as opened:
        yield opened


def only_battle(ledger):
    return rows(ledger, "SELECT * FROM battles")[0]


def test_player_on_team_2_wins_when_team_1_all_dead(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state()))
    arena_pair(tmp_path, "p2_win")
    arena_pair(tmp_path, "p2_loss", dead=(11, 12, 13))
    ledger.import_journal()
    by_name = {r["action_log_path"].split("/")[-1].split(".")[0]: r for r in rows(ledger, "SELECT * FROM battles")}
    assert (by_name["p2_win"]["player_team"], by_name["p2_win"]["result"]) == (2, "win")
    assert (by_name["p2_loss"]["player_team"], by_name["p2_loss"]["result"]) == (2, "loss")
    stats = ledger.battle_stats(by_name["p2_win"]["id"])
    assert stats["battle"]["player_team"] == 2
    listed = {b["id"]: b for b in ledger.find_battles()["battles"]}
    assert listed[by_name["p2_win"]["id"]]["player_team"] == 2


def test_tied_matches_default_to_team_1(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state()))
    roster = [hero(21, 100, "Mirror", 1, 1), hero(11, 101, "Kael", 2, 1)]
    arena_pair(tmp_path, "tie", roster=roster, dead=(11,))
    ledger.import_journal()
    battle = only_battle(ledger)
    assert (battle["player_team"], battle["result"]) == (1, "win")  # team 2 died; team 1 is assumed the player


def test_no_snapshot_or_no_type_ids_default_to_team_1(tmp_path, ledger):
    arena_pair(tmp_path, "nosnap")
    ledger.import_journal()
    battle = only_battle(ledger)
    assert (battle["player_team"], battle["result"]) == (1, "loss")  # team 1 is assumed; the enemies died
    # Snapshot without type ids anywhere: same default.
    ledger.import_snapshot(write_state(tmp_path, untyped_state("2026-10-16T19:11:45+00:00")))
    arena_pair(tmp_path, "untyped")
    ledger.import_journal()
    assert [r["player_team"] for r in rows(ledger, "SELECT player_team FROM battles ORDER BY id")] == [1, 1]


def test_untyped_snapshot_at_or_before_falls_back_to_nearest_typed(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state("2026-10-16T19:11:45+00:00")))
    # Newer than the typed one but with no type ids: it is the at/before snapshot for a battle now.
    ledger.import_snapshot(write_state(tmp_path, untyped_state("2026-10-20T00:00:00+00:00")))
    arena_pair(tmp_path, "fallback")
    ledger.import_journal()
    battle = only_battle(ledger)
    assert (battle["player_team"], battle["result"]) == (2, "win")
    # Gear and champion linking keep the at/before rule: that snapshot has no type ids, so nothing links.
    assert {r["champion_id"] for r in rows(ledger, "SELECT champion_id FROM battle_heroes")} == {None}


def test_nearest_typed_snapshot_decides_when_at_or_before_is_untyped(tmp_path, ledger):
    # Three typed snapshots that disagree: the first and the newest say the player is team 1, the nearest says team 2.
    ledger.import_snapshot(write_state(tmp_path, typed_state("2026-10-01T00:00:00+00:00", ENEMY_TYPES)))
    ledger.import_snapshot(write_state(tmp_path, untyped_state("2027-01-10T00:00:00+00:00")))  # at/before, untyped
    ledger.import_snapshot(write_state(tmp_path, typed_state("2027-01-16T00:00:00+00:00")))  # nearest
    ledger.import_snapshot(write_state(tmp_path, typed_state("2027-03-01T00:00:00+00:00", ENEMY_TYPES)))
    arena_pair(tmp_path, "nearest", utc_ms=START_MS)
    ledger.import_journal()
    battle = only_battle(ledger)
    assert (battle["player_team"], battle["result"]) == (2, "win")


def test_typed_at_or_before_snapshot_beats_a_nearer_typed_one_after(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state("2027-01-01T00:00:00+00:00")))  # at/before, says team 2
    ledger.import_snapshot(write_state(tmp_path, typed_state("2027-01-16T00:00:00+00:00", ENEMY_TYPES)))  # nearer
    arena_pair(tmp_path, "atbefore", utc_ms=START_MS)
    ledger.import_journal()
    battle = only_battle(ledger)
    assert (battle["player_team"], battle["result"]) == (2, "win")
    assert battle["snapshot_id"] == 1


def test_battle_before_the_only_typed_snapshot_still_finds_player_team(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state()))
    arena_pair(tmp_path, "early", utc_ms=OLD_MS)
    ledger.import_journal()
    battle = only_battle(ledger)
    assert battle["snapshot_id"] is None
    assert (battle["player_team"], battle["result"]) == (2, "win")
    assert {r["champion_id"] for r in rows(ledger, "SELECT champion_id FROM battle_heroes")} == {None}


def test_champion_linking_only_on_the_player_side(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state()))
    # An enemy on team 1 shares type 100 with the player's Thor; the player side (3 matches vs 1) is team 2.
    roster = [hero(21, 100, "Enemy Thor", 1, 1), hero(22, 901, "Enemy B", 1, 2), *ROSTER_P2[2:]]
    arena_pair(tmp_path, "link", roster=roster)
    ledger.import_journal()
    heroes = {h["hero_id"]: h for h in rows(ledger, "SELECT * FROM battle_heroes")}
    assert heroes[11]["champion_id"] == "16109"
    assert json.loads(heroes[11]["artifact_ids_json"]) == sorted(
        STATE["champions"][0]["equipped_artifact_ids"].values())
    assert json.loads(heroes[11]["battle_stats_json"]) == {"spd": 111, "max_hp": 1011}
    assert heroes[12]["champion_id"] == "7" and heroes[13]["champion_id"] == "8"
    assert heroes[21]["champion_id"] is None and heroes[21]["artifact_ids_json"] is None
    assert heroes[21]["battle_stats_json"] is None and heroes[22]["battle_stats_json"] is None


def test_team_damage_uses_the_player_side(tmp_path, ledger):
    ledger.import_snapshot(write_state(tmp_path, typed_state()))
    arena_pair(tmp_path, "dmg", actions=[hit(11, 11, 21, damage=100), hit(21, 21, 11, damage=40)])
    ledger.import_journal()
    assert ledger.find_battles()["battles"][0]["team_damage"] == 100


def test_arena_kind_encounters(tmp_path, ledger):
    write_pair(tmp_path, "tag", {"kind_id": 4, "stage_id": 77})
    write_pair(tmp_path, "live", {"kind_id": 6})
    write_pair(tmp_path, "classic", {"kind_id": 5, "stage_id": 78})
    ledger.import_journal()
    by_name = {r["action_log_path"].split("/")[-1].split(".")[0]: r["encounter"]
               for r in rows(ledger, "SELECT * FROM battles")}
    assert by_name == {"tag": "arena:tag", "live": "arena:live", "classic": "stage:78"}


def test_arena_actions_are_not_trimmed(tmp_path, ledger):
    write_pair(tmp_path, "old_live", {"kind_id": 6, "stage_id": 79}, utc_ms=OLD_MS, actions=[hit(1, 1, 7, damage=5)])
    write_pair(tmp_path, "old_stage", {"stage_id": 3}, utc_ms=OLD_MS, actions=[hit(1, 1, 7, damage=5)])
    ledger.import_journal()
    counts = {r["action_log_path"].split("/")[-1].split(".")[0]: r["n"] for r in rows(
        ledger, "SELECT b.action_log_path, COUNT(a.seq) AS n FROM battles b LEFT JOIN battle_actions a"
        " ON a.battle_id = b.id GROUP BY b.id")}
    assert counts == {"old_live": 1, "old_stage": 0}


def v3_database(tmp_path):
    path = db_path(tmp_path)
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as old:
        for script in MIGRATIONS[:3]:
            old.executescript(script)
        old.execute("INSERT INTO battles (started_at, encounter, result, source) VALUES"
                    " ('2026-11-01T00:00:00+00:00', 'stage:5', 'win', 'journal')")
        old.execute("INSERT INTO battle_heroes (battle_id, hero_id, team, damage_dealt) VALUES (1, 1, 1, 70)")
        old.execute("INSERT INTO battle_heroes (battle_id, hero_id, team, damage_dealt) VALUES (1, 2, 2, 9)")
        old.commit()
        assert old.execute("PRAGMA user_version").fetchone()[0] == 3
    return path


def test_v3_database_upgrades_to_v4_and_keeps_rows(tmp_path):
    v3_database(tmp_path)
    with Ledger(tmp_path) as upgraded:
        assert upgraded.connection.execute("PRAGMA user_version").fetchone()[0] == 4
        battle = upgraded.find_battles()["battles"][0]
        assert (battle["encounter"], battle["result"], battle["player_team"]) == ("stage:5", "win", None)
        assert battle["team_damage"] == 70  # an old row counts as team 1


def test_fresh_database_reaches_version_4(ledger):
    assert len(MIGRATIONS) == 4
    assert ledger.connection.execute("PRAGMA user_version").fetchone()[0] == 4
    assert "player_team" in {row[1] for row in ledger.connection.execute("PRAGMA table_info(battles)")}


def test_failed_migration_4_leaves_v3(tmp_path, monkeypatch):
    import trogly_db

    path = v3_database(tmp_path)
    broken = MIGRATIONS[3].replace("COMMIT;", "SELECT * FROM no_such_table; COMMIT;")
    monkeypatch.setattr(trogly_db, "MIGRATIONS", [*MIGRATIONS[:3], broken])
    with pytest.raises(sqlite3.OperationalError):
        Ledger(tmp_path)
    monkeypatch.undo()
    with closing(sqlite3.connect(path)) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 3
        assert "player_team" not in {row[1] for row in check.execute("PRAGMA table_info(battles)")}
    with Ledger(tmp_path) as retried:
        assert retried.connection.execute("PRAGMA user_version").fetchone()[0] == 4
