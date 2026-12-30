"""Enemy stats per stage (find_stage) and ACC against the stage's highest RES (team_candidates).

The fixtures are synthetic but shaped like the Agent's export: every enemy has `is_boss` (false unless a test is about
the flag), `stats` with the export's keys (or null), and `slot_bonus` (null or the export's percent/flat shape).
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import battle_rules  # noqa: E402
import knowledge_tools  # noqa: E402
from knowledge_tools import Knowledge  # noqa: E402

SLOT_BONUS = {"percent": {"health": -2.0}, "flat": {"accuracy": -100.0}}


def enemy(wave, type_id, name, level, hp=100000, atk=10000, df=7000, spd=190, res=260, acc=250, *, is_boss=False,
          slot_bonus=None, stats=True, drop=()):
    entry = {"wave": wave, "type_id": type_id, "name": name, "stars": 6, "level": level, "is_boss": is_boss}
    if stats is None:
        entry["stats"] = None
    elif stats:
        values = {"health": hp, "attack": atk, "defence": df, "speed": spd, "resistance": res, "accuracy": acc,
                  "critical_chance": 0.14999999990686774, "critical_damage": 0.5999999998603016,
                  "critical_heal": 0.5, "ignore_defence": 0}
        entry["stats"] = {key: value for key, value in values.items() if key not in drop}
    entry["slot_bonus"] = slot_bonus
    return entry


def modifier(wave, stat, value, absolute=True, boss_only=False):
    return {"wave": wave, "stat": stat, "value": value, "absolute": absolute, "boss_only": boss_only}


def all_enemies(waves, res, acc, spd):
    return [modifier(w, stat, value) for w in waves for stat, value in (("Resistance", res), ("Accuracy", acc))] + \
        [modifier(w, "Speed", spd) for w in waves]


FLOOR_88 = {
    "id": 7012088, "number": 88, "champion_slots": 5, "has_boss": False,
    "modifiers": all_enemies((1, 2, 3), 230, 250, 100),
    "enemies": [
        enemy(1, 3226, "Cagebreaker", 305, hp=145095, spd=198, res=260),
        enemy(1, 2276, "Angar", 305, hp=198945, spd=198, res=275, acc=260),
        enemy(1, 4996, "Dark Elhain", 305, hp=154080, spd=194, res=260),
        enemy(2, 2276, "Angar", 300, hp=190200, spd=198, res=275, acc=260),
        enemy(2, 2276, "Angar", 300, hp=190200, spd=198, res=275, acc=260),
        enemy(2, 4996, "Dark Elhain", 300, hp=147300, spd=194.4, res=260),
        enemy(3, 2276, "Angar", 303, hp=195405.6, spd=199, res=275, acc=260),
    ],
}

# A boss floor: the boss is alone in its wave, so the export applied its boss-only modifiers. Its type also appears
# in wave 1 at a lower level, where it is not the boss.
FLOOR_80 = {
    "id": 7012080, "number": 80, "champion_slots": 5, "has_boss": True,
    "modifiers": all_enemies((1, 2), 170, 200, 0)[:4] + [
        modifier(3, "Speed", 65, boss_only=True), modifier(3, "Health", 0.8, absolute=False, boss_only=True),
        modifier(3, "Resistance", 170, boss_only=True), modifier(3, "Accuracy", 200, boss_only=True)],
    "enemies": [
        enemy(1, 5026, "Skull Lord Var-Gall", 140, hp=56295, spd=107, res=260, acc=270),
        enemy(1, 22370, "Kuldath", 140, hp=90000, spd=100, res=200, acc=200),
        enemy(2, 5026, "Skull Lord Var-Gall", 140, hp=56295, spd=107, res=260, acc=270),
        enemy(3, 22370, "Kuldath", 285, hp=2811618, atk=27491.2, df=8331, spd=165, res=200, acc=200),
    ],
}

# A boss wave with adds and no boss flag: the export applied the boss-only modifiers to nobody. The boss ties with
# its adds on level; the first of them is the boss. A wave-1 add has a higher level but is not in the boss wave.
KEEP_4 = {
    "id": 1004, "number": 4, "champion_slots": 5, "has_boss": True,
    "modifiers": [
        modifier(1, "Speed", 10, boss_only=True),
        modifier(3, "Accuracy", 30, boss_only=True), modifier(3, "Resistance", 5, boss_only=True),
        modifier(3, "Accuracy", 30), modifier(3, "Resistance", 5),
        modifier(3, "Health", 0.5, absolute=False),
    ],
    "enemies": [
        enemy(1, 9002, "Block buffs add", 15, hp=5000, spd=90, res=40, acc=40),
        enemy(3, 9001, "Void Guardian", 11, hp=21060, spd=130, res=60, acc=60),
        enemy(3, 9002, "Block buffs add", 11, hp=6480, spd=110, res=50, acc=40),
        enemy(3, 9002, "Block buffs add", 11, hp=6480, spd=90, res=55, acc=40),
    ],
}

# One wave, the boss flagged by the game among higher-level adds: the export applied its boss-only modifiers.
KEEP_5 = {
    "id": 1005, "number": 5, "champion_slots": 5, "has_boss": True,
    "modifiers": [modifier(1, "Resistance", 50, boss_only=True)],
    "enemies": [
        enemy(1, 9001, "Void Guardian", 20, spd=140, res=120, acc=90, is_boss=True),
        enemy(1, 9002, "Block buffs add", 25, spd=100, res=70, acc=50),
    ],
}

EVENT_1 = {
    "id": 3001, "number": 1, "champion_slots": 5, "has_boss": False, "modifiers": [],
    "enemies": [
        enemy(1, 9004, "Ozilda the Wicked", 60, hp=80000, spd=120, res=100, acc=-40, slot_bonus=SLOT_BONUS),
        enemy(1, 9003, "Skavag", 60, hp=-108432.4, spd=105, res=90, acc=60, slot_bonus=SLOT_BONUS),
        enemy(1, 9005, "Training Dummy", 1, hp=1000, spd=0, res=0, acc=0),
        enemy(1, 9005, "Training Dummy", 1, spd=100, res=80, drop=("accuracy",)),
        enemy(1, 9005, "Training Dummy", 1, stats=None),
        enemy(1, 9005, "Training Dummy", 1, stats=None),
        enemy(1, 9006, "Tiny Imp", 1, hp=500, spd=10, res=10, acc=-0.4),
    ],
}

# Like Ice Golem's Cave 20: no boss flag, the boss shares its wave with adds, and the boss-only RES and ACC boosts are
# flat, so the export left them out but RES has an exact lower bound. Here the boss is listed after a lower-level add.
ICE_GOLEM_20 = {
    "id": 2079020, "number": 20, "champion_slots": 5, "has_boss": True,
    "modifiers": [
        modifier(3, "Accuracy", 200, boss_only=True), modifier(3, "Resistance", 170, boss_only=True),
        modifier(1, "Health", 0.72, absolute=False), modifier(3, "Health", 0.72, absolute=False),
        modifier(3, "Health", 0.72, absolute=False, boss_only=True), modifier(3, "Speed", 20, boss_only=True),
        modifier(3, "Accuracy", 200), modifier(3, "Resistance", 170),
        modifier(1, "Accuracy", 133), modifier(1, "Resistance", 103),
    ],
    "enemies": [
        enemy(1, 9007, "Penitent", 260, spd=110, res=133, acc=133),
        enemy(1, 9007, "Penitent", 260, spd=110, res=133, acc=133),
        enemy(3, 9002, "Ice Golem add 1", 255, spd=100, res=200, acc=200),
        enemy(3, 9008, "Klyssus", 260, spd=120, res=200, acc=200),
        enemy(3, 9002, "Ice Golem add 2", 255, spd=100, res=200, acc=200),
    ],
}

ZERO_RES = {
    "id": 4001, "number": 1, "champion_slots": 5, "has_boss": False, "modifiers": [],
    "enemies": [enemy(1, 9005, "Training Dummy", 1, hp=1000, spd=50, res=0, acc=0)],
}

ZERO_AND_NULL = {
    "id": 4002, "number": 1, "champion_slots": 5, "has_boss": False, "modifiers": [],
    "enemies": [enemy(1, 9005, "Training Dummy", 1, hp=1000, spd=50, res=0, acc=0),
                enemy(1, 9005, "Training Dummy", 1, stats=None)],
}

NO_STATS = {
    "id": 5001, "number": 1, "champion_slots": 5, "has_boss": False, "modifiers": [],
    "enemies": [enemy(1, 9005, "Training Dummy", 1, stats=None), enemy(2, 9005, "Training Dummy", 2, stats=None)],
}

OLD_FILE = {
    "id": 6001, "number": 1, "champion_slots": 5, "has_boss": False, "modifiers": [],
    "enemies": [enemy(1, 9005, "Training Dummy", 1, stats=False)],
}


def champion(type_id, name, affinity):
    return {"type_id": type_id, "name": name, "rarity": "Legendary", "faction": "Barbarians", "affinity": affinity,
            "role": "Attack", "skill_ids": []}


KNOWLEDGE = {
    "exported_at": "2026-12-30T00:00:00+00:00",
    "owned_type_ids": [9176, 5000, 6000],
    "champion_types": [
        champion(9176, "Thor Faehammer", "Magic"), champion(5000, "Fayne", "Void"), champion(6000, "Lowbie", "Force"),
        champion(2276, "Angar", "Void"), champion(3226, "Cagebreaker", "Force"), champion(4996, "Dark Elhain", "Spirit"),
        champion(22370, "Kuldath", "Magic"), champion(5026, "Skull Lord Var-Gall", "Force"),
        champion(9001, "Void Guardian", "Void"), champion(9002, "Block buffs add", "Void"),
        champion(9003, "Skavag", "Force"), champion(9004, "Ozilda the Wicked", "Magic"),
        champion(9005, "Training Dummy", "Force"), champion(9006, "Tiny Imp", "Force"),
        champion(9007, "Penitent", "Spirit"), champion(9008, "Klyssus", "Spirit"),
    ],
    "skills": {},
    "regions": [
        {"id": 701, "code": "DoomTower1", "name": "DoomTower1", "area": "DoomTower",
         "difficulties": {"Hard": [FLOOR_80, FLOOR_88]}},
        {"id": 1, "code": "VoidKeep", "name": "VoidKeep", "area": "Dungeon", "difficulties": {"None": [KEEP_4, KEEP_5]}},
        {"id": 3, "code": "EventDungeon", "name": "EventDungeon", "area": "Dungeon", "difficulties": {"None": [EVENT_1]}},
        {"id": 4, "code": "ZeroResRoom", "name": "ZeroResRoom", "area": "Story", "difficulties": {"None": [ZERO_RES]}},
        {"id": 8, "code": "ZeroAndNullRoom", "name": "ZeroAndNullRoom", "area": "Story",
         "difficulties": {"None": [ZERO_AND_NULL]}},
        {"id": 5, "code": "NoStatsRoom", "name": "NoStatsRoom", "area": "Story", "difficulties": {"None": [NO_STATS]}},
        {"id": 6, "code": "OldFileRoom", "name": "OldFileRoom", "area": "Story", "difficulties": {"None": [OLD_FILE]}},
        {"id": 207, "code": "IceGolemCave", "name": "IceGolemCave", "area": "Dungeon",
         "difficulties": {"None": [ICE_GOLEM_20]}},
    ],
}


def owned(champion_id, type_id, total):
    return {"id": champion_id, "type_id": type_id, "stars": 6, "level": 60, "calculated_stats": {"total": total}}


STATE = {"champions": [
    owned("1", 9176, {"health": 40000, "speed": 180, "accuracy": 300, "resistance": 100}),
    owned("2", 5000, {"health": 30000, "speed": 170, "accuracy": 0, "resistance": 40}),
    owned("3", 6000, {"health": 20000, "speed": 150}),
]}


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "data" / "knowledge").mkdir(parents=True)
    (tmp_path / "data" / "knowledge" / "knowledge.json").write_text(json.dumps(KNOWLEDGE), encoding="utf-8")
    (tmp_path / "data" / "state").mkdir(parents=True)
    (tmp_path / "data" / "state" / "trogly-state.json").write_text(json.dumps(STATE), encoding="utf-8")
    return tmp_path, Knowledge.load(tmp_path)


def enemies_of(found, wave):
    return next(w for w in found["enemy_stats"] if w["wave"] == wave)["enemies"]


def candidate(result, name):
    return next(c for c in result["candidates"] if c["champion"] == name)


# find_stage


def test_find_stage_gives_each_wave_enemy_key_stats_and_the_wave_extremes(setup):
    _, k = setup
    found = k.find_stage("DoomTower1", 88, "Hard")
    assert [(w["wave"], w["max_RES"], w["min_RES"], w["max_SPD"]) for w in found["enemy_stats"]] == [
        (1, 275, 260, 198), (2, 275, 260, 198), (3, 275, 275, 199)]
    # With every stat known, the known extremes are the same numbers.
    assert [(w["known_max_RES"], w["known_min_RES"], w["known_max_SPD"]) for w in found["enemy_stats"]] == [
        (275, 260, 198), (275, 260, 198), (275, 275, 199)]
    assert enemies_of(found, 1)[0] == {"name": "Cagebreaker", "level": 305, "boss": False, "HP": 145095, "ATK": 10000,
                                       "DEF": 7000, "SPD": 198, "RES": 260, "ACC": 250}
    # Fractions round to whole stats, as the game shows them.
    assert enemies_of(found, 3)[0]["HP"] == 195406 and enemies_of(found, 2)[2]["SPD"] == 194
    assert found["boss_stats"] == []
    assert not any("unknown" in w for w in found["enemy_stats"])


def test_find_stage_keeps_its_existing_fields(setup):
    _, k = setup
    found = k.find_stage("DoomTower1", 88, "Hard")
    assert found["waves"][0] == {"wave": 1, "enemies": ["Cagebreaker (6* level 305)", "Angar (6* level 305)",
                                                        "Dark Elhain (6* level 305)"]}
    assert found["stage_modifiers"][0] == "all enemies: RES +230 (wave 1)"
    assert {"place", "area", "difficulty", "stage", "stage_id", "encounter", "champion_slots", "enemy_affinities",
            "boss_kits", "exported_at"} <= set(found)


def test_one_wave_stage(setup):
    _, k = setup
    found = k.find_stage("ZeroResRoom", 1)
    assert [w["wave"] for w in found["enemy_stats"]] == [1]


def test_boss_floor_shows_the_boss_stats_and_only_the_boss_instance_of_a_shared_type(setup):
    _, k = setup
    found = k.find_stage("DoomTower1", 80, "Hard")
    # Kuldath is the boss in wave 3 only; the level-140 Kuldath in wave 1 is not.
    assert [e["boss"] for e in enemies_of(found, 1)] == [False, False]
    assert found["boss_stats"] == [{"wave": 3, "name": "Kuldath", "level": 285, "boss": True, "HP": 2811618,
                                    "ATK": 27491, "DEF": 8331, "SPD": 165, "RES": 200, "ACC": 200}]


def test_boss_only_modifiers_the_export_left_out_make_those_boss_stats_unknown(setup):
    _, k = setup
    found = k.find_stage("VoidKeep", 4)
    guardian, add, other_add = enemies_of(found, 3)
    assert guardian["boss"] is True and add["boss"] is False and other_add["boss"] is False
    assert guardian["RES"] is None and guardian["ACC"] is None
    assert "RES +5 (wave 3)" in guardian["unknown"]["RES"] and "ACC +30 (wave 3)" in guardian["unknown"]["ACC"]
    # The all-enemy HP modifier and the boss-only SPD modifier of another wave are not boss-only ones it missed.
    assert guardian["HP"] == 21060 and guardian["SPD"] == 130 and set(guardian["unknown"]) == {"RES", "ACC"}
    assert add["RES"] == 50 and "unknown" not in add and "RES_at_least" not in add
    # The left-out boss-only RES boost is flat and the wave has no percent RES modifier: 60 + 5 is exact.
    assert guardian["RES_at_least"] == 65 and "ACC_at_least" not in guardian
    wave = next(w for w in found["enemy_stats"] if w["wave"] == 3)
    # The boss's RES is unknown, so the wave's RES extremes are too; SPD is known for everyone.
    assert (wave["max_RES"], wave["min_RES"], wave["max_SPD"]) == (None, None, 130)
    assert (wave["known_max_RES"], wave["known_min_RES"], wave["known_max_SPD"]) == (55, 50, 130)
    assert wave["unknown"] == ["Void Guardian RES"]
    assert found["boss_stats"][0]["name"] == "Void Guardian" and found["boss_stats"][0]["RES"] is None


def test_ice_golem_boss_after_a_lower_level_add_gets_a_res_lower_bound(setup):
    _, k = setup
    found = k.find_stage("IceGolemCave", 20)
    add, klyssus, other_add = enemies_of(found, 3)
    assert (add["boss"], klyssus["boss"], other_add["boss"]) == (False, True, False)
    assert klyssus["RES"] is None and klyssus["RES_at_least"] == 370
    assert "boss: RES +170 (wave 3)" in klyssus["unknown"]["RES"]
    # ACC, SPD and the percent HP boost stay unknown with no bound: only RES gets one.
    assert klyssus["ACC"] is None and klyssus["HP"] is None and klyssus["SPD"] is None
    assert set(klyssus["unknown"]) == {"HP", "SPD", "RES", "ACC"}
    assert [b["name"] for b in found["boss_stats"]] == ["Klyssus"]


@pytest.mark.parametrize("skipped,wave_modifiers,expected", [
    ([modifier(3, "Resistance", 170, boss_only=True)], [], 370),
    ([modifier(3, "Resistance", 100, boss_only=True), modifier(3, "Resistance", 20, boss_only=True)], [], 320),
    ([modifier(3, "Resistance", 0.5, absolute=False, boss_only=True)], [], None),
    ([modifier(3, "Resistance", -30, boss_only=True)], [], None),
    ([modifier(3, "Resistance", -0.5, boss_only=True)], [], None),
    ([modifier(3, "Resistance", 170, boss_only=True)], [modifier(3, "Resistance", 0.2, absolute=False)], None),
    # A percent RES modifier of another wave does not touch this enemy.
    ([modifier(3, "Resistance", 170, boss_only=True)], [modifier(1, "Resistance", 0.2, absolute=False)], 370),
    # Nor does a percent modifier on another stat.
    ([modifier(3, "Resistance", 170, boss_only=True)], [modifier(3, "Health", 0.2, absolute=False)], 370),
])
def test_res_lower_bound_only_when_it_is_exact_arithmetic(skipped, wave_modifiers, expected):
    stage = {"modifiers": skipped + wave_modifiers}
    assert knowledge_tools._res_with_skipped_flat(stage, {"wave": 3}, 200, skipped) == expected


def test_a_flagged_boss_keeps_its_stats_and_outranks_higher_level_adds(setup):
    _, k = setup
    found = k.find_stage("VoidKeep", 5)
    guardian, add = enemies_of(found, 1)
    assert guardian["boss"] is True and add["boss"] is False
    assert guardian["RES"] == 120 and "unknown" not in guardian


def marked(stage, applied):
    """A copy of `stage` as a newer export writes it: each enemy with `boss_modifiers_applied`, true at `applied`."""
    copy = json.loads(json.dumps(stage))
    for i, e in enumerate(copy["enemies"]):
        e["boss_modifiers_applied"] = i in applied
    return copy


def test_a_newer_export_marks_the_boss_that_took_its_modifiers_and_its_stats_are_real():
    # Void Keep 4 from a newer export: the unflagged guardian shares its wave and took the boss-only RES and ACC, so its
    # stats are the export's own, with no unknown and no lower bound.
    stage = marked(KEEP_4, {1})
    stage["enemies"][1]["stats"].update({"resistance": 65, "accuracy": 90})
    assert knowledge_tools.export_treats_as_boss(stage, 1) is True
    guardian, add, other_add = enemies_of(knowledge_tools.stage_enemy_stats(stage), 3)
    assert (guardian["boss"], add["boss"], other_add["boss"]) == (True, False, False)
    assert (guardian["RES"], guardian["ACC"]) == (65, 90)
    assert "unknown" not in guardian and "RES_at_least" not in guardian
    assert not any("unknown" in w for w in knowledge_tools.stage_enemy_stats(stage)["enemy_stats"])


def test_the_marker_wins_over_the_older_rule():
    # The boss alone in its wave would count as treated under the older rule; a marker saying no means the stats lack
    # the boss-only modifiers, so they are unknown.
    stage = marked(FLOOR_80, set())
    assert knowledge_tools.export_treats_as_boss(stage, 3) is False
    kuldath = enemies_of(knowledge_tools.stage_enemy_stats(stage), 3)[0]
    assert kuldath["boss"] is True and kuldath["RES"] is None and kuldath["RES_at_least"] == 370
    assert set(kuldath["unknown"]) == {"HP", "SPD", "RES", "ACC"}
    # And an add the marker names is treated even though the older rule would not.
    assert knowledge_tools.export_treats_as_boss(marked(KEEP_4, {2}), 2) is True


def test_an_older_export_without_the_marker_uses_the_older_agent_rule():
    # Older EnemyStatsCalculator.ModifiersFor: flagged, or alone in its wave on a stage with a boss.
    assert all("boss_modifiers_applied" not in e for s in (FLOOR_80, KEEP_5, KEEP_4, ZERO_RES) for e in s["enemies"])
    assert knowledge_tools.export_treats_as_boss(FLOOR_80, 3) is True
    assert knowledge_tools.export_treats_as_boss(KEEP_5, 0) is True
    assert knowledge_tools.export_treats_as_boss(KEEP_4, 1) is False
    assert knowledge_tools.export_treats_as_boss(ZERO_RES, 0) is False


def test_negative_and_missing_stats_are_unknown_with_a_reason_and_zero_stays_zero(setup):
    _, k = setup
    ozilda, skavag, dummy, no_acc, no_stats, _, imp = enemies_of(k.find_stage("EventDungeon", 1), 1)
    assert ozilda["ACC"] is None and ozilda["unknown"] == {
        "ACC": "calculated as -40.0, below zero, so the calculation is wrong for this enemy"}
    assert ozilda["RES"] == 100 and ozilda["stats_note"] == knowledge_tools.SLOT_BONUS_NOTE
    assert skavag["HP"] is None and "calculated as -108432.4," in skavag["unknown"]["HP"]
    # A value that would round to 0 still shows as the negative it is.
    assert imp["ACC"] is None and "calculated as -0.4," in imp["unknown"]["ACC"]
    assert (dummy["SPD"], dummy["RES"], dummy["ACC"]) == (0, 0, 0)
    assert "unknown" not in dummy and "stats_note" not in dummy
    assert no_acc["ACC"] is None and no_acc["unknown"] == {"ACC": "not in the knowledge file"}
    assert no_stats["stats_unknown"] == knowledge_tools.NO_STATS_FOR_ENEMY
    assert all(no_stats[label] is None for label in ("HP", "ATK", "DEF", "SPD", "RES", "ACC"))


def test_a_wave_with_some_unknown_stats_says_which(setup):
    _, k = setup
    found = k.find_stage("EventDungeon", 1)
    wave = found["enemy_stats"][0]
    assert (wave["max_RES"], wave["min_RES"], wave["max_SPD"]) == (None, None, None)
    assert (wave["known_max_RES"], wave["known_min_RES"], wave["known_max_SPD"]) == (100, 0, 120)
    assert wave["unknown"] == ["Training Dummy RES", "Training Dummy SPD"] * 2
    # Some enemies have stats, so the stage is not reported as having none.
    assert found["enemy_stats_note"] == knowledge_tools.ENEMY_STATS_NOTE


def test_a_stage_with_no_stats_says_so(setup):
    _, k = setup
    found = k.find_stage("NoStatsRoom", 1)
    assert found["enemy_stats_note"].startswith("No enemy stats for this stage: " + knowledge_tools.NO_STATS_FOR_ENEMY)
    assert [(w["max_RES"], w["min_RES"], w["max_SPD"]) for w in found["enemy_stats"]] == [(None, None, None)] * 2
    assert [(w["known_max_RES"], w["known_min_RES"], w["known_max_SPD"]) for w in found["enemy_stats"]] == \
        [(None, None, None)] * 2


def test_an_older_knowledge_file_without_enemy_stats_says_to_refresh(setup):
    _, k = setup
    found = k.find_stage("OldFileRoom", 1)
    assert found["enemy_stats"][0]["enemies"][0]["stats_unknown"] == knowledge_tools.NO_STATS_IN_FILE
    assert found["enemy_stats_note"].startswith("No enemy stats for this stage: " + knowledge_tools.NO_STATS_IN_FILE)


# team_candidates


def test_team_candidates_give_the_stage_highest_res_and_each_candidate_acc_against_it(setup):
    home, k = setup
    result = k.team_candidates("DoomTower1", 88, "Hard", home=home)
    assert result["enemy_max_RES"] == 275 and result["enemy_max_RES_known"] == 275
    # Tied enemies are all named, each place once.
    assert result["enemy_max_RES_from"] == ["Angar (wave 1)", "Angar (wave 2)", "Angar (wave 3)"]
    assert result["enemy_max_RES_known_from"] == result["enemy_max_RES_from"]
    assert (result["enemy_max_SPD"], result["enemy_max_SPD_from"]) == (199, ["Angar (wave 3)"])
    assert result["enemy_max_unknown_for"] == {"RES": [], "SPD": []}
    assert "enemy_max_RES_note" not in result and "enemy_max_SPD_note" not in result
    assert result["enemy_stats"][0]["max_RES"] == 275 and result["boss_stats"] == []
    thor = candidate(result, "Thor Faehammer")
    assert thor["ACC_minus_enemy_max_RES"] == 25
    assert thor["resist_chance_vs_enemy_max_RES"] == f"{round(battle_rules.resist_chance(300, 275) * 100)}%"
    assert "ACC_note" not in thor and "ACC_minus_known_max_RES_excluding_unknown_enemies" not in thor
    assert "not a land chance" in result["note"] and "area bonuses" in result["note"]
    assert "leader's aura" in result["note"]


def test_a_candidate_with_zero_acc_is_compared_and_one_without_acc_is_unknown(setup):
    home, k = setup
    result = k.team_candidates("DoomTower1", 88, "Hard", home=home)
    fayne, lowbie = candidate(result, "Fayne"), candidate(result, "Lowbie")
    assert fayne["ACC_minus_enemy_max_RES"] == -275 and fayne["resist_chance_vs_enemy_max_RES"] is not None
    assert lowbie["ACC_minus_enemy_max_RES"] is None and lowbie["resist_chance_vs_enemy_max_RES"] is None
    assert lowbie["ACC_note"] == "no ACC in this champion's calculated stats"


def test_highest_res_of_zero_is_a_number(setup):
    home, k = setup
    result = k.team_candidates("ZeroResRoom", 1, home=home)
    assert result["enemy_max_RES"] == 0
    # A highest RES of 0 is known, so there is no note saying it is unknown.
    assert "enemy_max_RES_note" not in result
    assert candidate(result, "Thor Faehammer")["ACC_minus_enemy_max_RES"] == 300


def test_a_known_zero_res_next_to_an_unknown_enemy_is_still_compared(setup):
    home, k = setup
    result = k.team_candidates("ZeroAndNullRoom", 1, home=home)
    assert result["enemy_max_RES"] is None and result["enemy_max_RES_known"] == 0
    thor = candidate(result, "Thor Faehammer")
    assert thor["ACC_minus_enemy_max_RES"] is None
    assert thor["ACC_minus_known_max_RES_excluding_unknown_enemies"] == 300
    assert thor["resist_chance_vs_known_max_RES_excluding_unknown_enemies"] == \
        f"{round(battle_rules.resist_chance(300, 0) * 100)}%"


def test_unknown_enemy_res_is_named_and_never_counted(setup):
    home, k = setup
    result = k.team_candidates("VoidKeep", 4, home=home)
    assert result["enemy_max_RES"] is None and result["enemy_max_RES_from"] == []
    assert result["enemy_max_RES_known"] == 55 and result["enemy_max_RES_known_from"] == ["Block buffs add (wave 3)"]
    assert result["enemy_max_unknown_for"] == {"RES": ["Void Guardian (wave 3)"], "SPD": []}
    assert result["enemy_max_SPD"] == 130 and "enemy_max_SPD_note" not in result


def test_ice_golem_unknown_boss_res_is_never_the_stage_max(setup):
    home, k = setup
    result = k.team_candidates("IceGolemCave", 20, home=home)
    assert result["enemy_max_RES"] is None and result["enemy_max_RES_from"] == []
    assert result["enemy_max_RES_known"] == 200
    assert result["enemy_max_RES_known_from"] == ["Ice Golem add 1 (wave 3)", "Ice Golem add 2 (wave 3)"]
    note = result["enemy_max_RES_note"]
    assert note.startswith("The stage's highest RES is unknown. RES unknown for Klyssus (wave 3) (at least 370): ")
    assert "boss: RES +170 (wave 3)" in note and "never call it the stage's highest" in note
    # The RES lower bound belongs to RES only.
    assert result["enemy_max_SPD"] is None and result["enemy_max_SPD_known"] == 110
    assert result["enemy_max_SPD_note"].startswith("The stage's highest SPD is unknown. SPD unknown for Klyssus (wave 3): ")
    thor = candidate(result, "Thor Faehammer")
    assert thor["ACC_minus_enemy_max_RES"] is None and thor["resist_chance_vs_enemy_max_RES"] is None
    assert thor["ACC_note"] == "the stage's highest RES is unknown (see enemy_max_RES_note)"
    assert thor["ACC_minus_known_max_RES_excluding_unknown_enemies"] == 100
    assert thor["resist_chance_vs_known_max_RES_excluding_unknown_enemies"] == \
        f"{round(battle_rules.resist_chance(300, 200) * 100)}%"
    # Without ACC there is nothing to compare, known max or not.
    lowbie = candidate(result, "Lowbie")
    assert lowbie["ACC_note"] == "no ACC in this champion's calculated stats"
    assert "ACC_minus_known_max_RES_excluding_unknown_enemies" not in lowbie


def test_highest_marks_a_slot_bonus_estimate_and_lists_each_unknown_enemy_once(setup):
    home, k = setup
    result = k.team_candidates("EventDungeon", 1, home=home)
    assert result["enemy_max_RES_known"] == 100
    assert result["enemy_max_RES_known_from"] == ["Ozilda the Wicked (wave 1)" + knowledge_tools.ESTIMATE_MARK]
    # Two Training Dummies of wave 1 have no stats: one entry, one reason.
    assert result["enemy_max_unknown_for"] == {"RES": ["Training Dummy (wave 1)"], "SPD": ["Training Dummy (wave 1)"]}
    assert result["enemy_max_RES_note"].count("Training Dummy (wave 1)") == 1
    assert result["enemy_max_SPD"] is None and result["enemy_max_SPD_known"] == 120
    assert result["enemy_max_SPD_note"].startswith("The stage's highest SPD is unknown. SPD unknown for Training Dummy")


def test_no_enemy_stats_means_no_comparison(setup):
    home, k = setup
    result = k.team_candidates("NoStatsRoom", 1, home=home)
    assert result["enemy_max_RES"] is None and result["enemy_max_RES_from"] == []
    assert result["enemy_max_RES_known"] is None and result["enemy_max_RES_known_from"] == []
    assert result["enemy_max_unknown_for"]["RES"] == ["Training Dummy (wave 1)", "Training Dummy (wave 2)"]
    thor = candidate(result, "Thor Faehammer")
    assert thor["ACC_minus_enemy_max_RES"] is None and thor["resist_chance_vs_enemy_max_RES"] is None
    assert thor["ACC_note"] == "the stage's highest RES is unknown (see enemy_max_RES_note)"
    assert "ACC_minus_known_max_RES_excluding_unknown_enemies" not in thor
    assert result["enemy_stats_note"].startswith("No enemy stats for this stage")
