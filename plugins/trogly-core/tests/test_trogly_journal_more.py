import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from test_trogly_journal import hit, write_pair  # noqa: E402
from trogly_db import Ledger  # noqa: E402


def test_damage_only_credited_when_producer_is_hero(tmp_path):
    actions = [
        hit(1, 1, 7, damage=100),   # hero 1 produced it: credited to 1
        hit(1, 2, 7, damage=777),   # hero 1 listed, producer 2: not credited to 1
        hit(2, 2, 7, damage=50),    # credited to 2
    ]
    write_pair(tmp_path, "b1", actions=actions)
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        rows = {r["hero_id"]: r["damage_dealt"] for r in
                ledger.connection.execute("SELECT hero_id, damage_dealt FROM battle_heroes")}
    assert rows[1] == 100
    assert rows[2] == 50


def test_heads_healed_back_show_hp_restored_and_stolen_heal_credit(tmp_path):
    # Synthetic Hydra-style fight: head 8 owns stolen 15% heal-over-time buffs (effect 91, kind 2003) that tick on
    # head 7 and on itself, overheal included; head 7 ends at full HP after taking 600.
    tick = {"effect": 91, "kind": 2003}
    actions = [
        hit(1, 1, 7, damage=600),
        hit(7, 1, 7, damage_taken=600),
        {**hit(8, 8, 7, heal=150, **tick), "owner": 7, "active": 7},
        {**hit(8, 8, 8, heal=150, **tick), "owner": 8, "active": 8},  # head 8 is at full HP: overheal still counts
    ]
    roster_end = [
        {"id": 1, "type_id": 100, "name": "Alpha", "team": 1, "slot": 1, "hp": 500, "max_hp": 1001,
         "damage_taken": 0, "dead": False},
        {"id": 2, "type_id": 101, "name": "Beta", "team": 1, "slot": 2, "hp": 900, "max_hp": 1002,
         "damage_taken": 0, "dead": False},
        {"id": 7, "type_id": 900, "name": "Head of Fury", "team": 2, "slot": 1, "hp": 1007, "max_hp": 1007,
         "damage_taken": 600, "dead": False},
        {"id": 8, "type_id": 901, "name": "Head of Calm", "team": 2, "slot": 2, "hp": 1008, "max_hp": 1008,
         "damage_taken": 0, "dead": False},
    ]
    write_pair(tmp_path, "heal", {"hydra_difficulty": 1}, actions=actions, end_extra={"heroes": roster_end})
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        battle_id = ledger.connection.execute("SELECT id FROM battles").fetchone()[0]
        heroes = {h["hero_id"]: h for h in ledger.battle_stats(battle_id)["heroes"]}
    # healing: every tick the head produced, on any ally, before the max-HP cap.
    assert heroes[8]["healing"] == 300 and heroes[7]["healing"] == 0
    # Head 7 took 600 and ended full: all 600 came back.
    assert (heroes[7]["damage_taken"], heroes[7]["hp_end"], heroes[7]["max_hp"]) == (600, 1007, 1007)
    assert heroes[7]["hp_restored"] == 600
    assert heroes[8]["hp_restored"] == 0
    # Alpha: max_hp 1001 from the first turn line, no damage taken, ended at 500: nothing restored, never negative.
    assert heroes[1]["hp_restored"] == 0


def test_hp_restored_is_none_when_end_hp_is_unknown(tmp_path):
    write_pair(tmp_path, "noend", actions=[hit(1, 1, 7, damage=5)], end_extra={"heroes": []})
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        battle_id = ledger.connection.execute("SELECT id FROM battles").fetchone()[0]
        heroes = ledger.battle_stats(battle_id)["heroes"]
    assert heroes and all(h["hp_end"] is None and h["hp_restored"] is None for h in heroes)


def test_hp_restored_ignores_max_hp_destroyed_below_the_cap(tmp_path):
    # Beta starts at max_hp 1002 (first turn line) and takes 300 (702 left). A head then destroys 200 max HP: the new
    # max is 802, above her 702, so her HP does not drop. A 100 heal fills her to 802 of 802. She got back 100, which
    # the plain formula gives: 802 - (1002 - 300). Counting destroyed_hp as a loss would claim 300.
    actions = [
        hit(2, 7, 2, damage_taken=300),
        {**hit(7, 7, 2, destroyed_hp=200), "kind": 5009},
        hit(1, 1, 2, heal=100),
    ]
    roster_end = [
        {"id": 1, "type_id": 100, "name": "Alpha", "team": 1, "slot": 1, "hp": 1001, "max_hp": 1001,
         "damage_taken": 0, "dead": False},
        {"id": 2, "type_id": 101, "name": "Beta", "team": 1, "slot": 2, "hp": 802, "max_hp": 802,
         "damage_taken": 300, "dead": False},
    ]
    write_pair(tmp_path, "destroy", {"hydra_difficulty": 1}, actions=actions, end_extra={"heroes": roster_end})
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        battle_id = ledger.connection.execute("SELECT id FROM battles").fetchone()[0]
        heroes = {h["hero_id"]: h for h in ledger.battle_stats(battle_id)["heroes"]}
    assert (heroes[2]["max_hp"], heroes[2]["damage_taken"], heroes[2]["hp_end"]) == (1002, 300, 802)
    assert heroes[2]["hp_restored"] == 100
    assert heroes[1]["hp_restored"] == 0


def test_hp_restored_is_none_when_max_hp_is_unknown(tmp_path):
    no_max = [{"id": 1, "type_id": 100, "name": "Alpha", "team": 1, "slot": 1, "hp": 500, "damage_taken": 0,
               "dead": False}]
    write_pair(tmp_path, "nomax", actions=[hit(1, 1, 7, damage=5)], end_extra={"heroes": no_max},
               turns=[{"ms": 0, "utc_ms": 0, "round": 1, "turn": 1, "active": 1, "active_id": 1, "heroes": []}])
    with closing(Ledger(tmp_path)) as ledger:
        ledger.import_journal()
        battle_id = ledger.connection.execute("SELECT id FROM battles").fetchone()[0]
        heroes = {h["hero_id"]: h for h in ledger.battle_stats(battle_id)["heroes"]}
    assert (heroes[1]["hp_end"], heroes[1]["max_hp"], heroes[1]["hp_restored"]) == (500, None, None)
