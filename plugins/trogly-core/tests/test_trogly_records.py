"""Encounter records (encounter_records): per-encounter figures, teams, highest cleared, and filters."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from trogly_db import Ledger  # noqa: E402
from trogly_state import TroglyError  # noqa: E402

GOLEM_HARD_3, GOLEM_HARD_5, GOLEM_HARD_7, GOLEM_NORMAL_9, DRAGON_HARD_2 = 303, 305, 307, 109, 402


def stage_row(stage_id, number):
    return {"id": stage_id, "number": number}


KNOWLEDGE = {"regions": [
    {"code": "FireGolemCave", "name": "Fire Golem Cave", "area": "Dungeon", "difficulties": {
        "Hard": [stage_row(GOLEM_HARD_3, 3), stage_row(GOLEM_HARD_5, 5), stage_row(GOLEM_HARD_7, 7)],
        "Normal": [stage_row(GOLEM_NORMAL_9, 9)]}},
    {"code": "DragonsLair", "name": "Dragon's Lair", "area": "Dungeon", "difficulties": {
        "Hard": [stage_row(DRAGON_HARD_2, 2)]}},
]}

# (champion_id, type_id, name)
THOR, KAEL, ELHAIN = ("1", 100, "Thor"), ("2", 101, "Kael"), ("3", 102, "Elhain")
ENEMY = (None, 900, "Golem")


@pytest.fixture
def ledger(tmp_path):
    with Ledger(tmp_path) as opened:
        yield opened


def write_knowledge(tmp_path):
    path = tmp_path / "data" / "knowledge" / "knowledge.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(KNOWLEDGE), encoding="utf-8")


def fight(ledger, encounter, result="win", day=1, seconds=None, team=(THOR, KAEL), enemies=(ENEMY,),
          player_team=None, damage=10, joiners=()):
    """One battle row with its heroes; `damage` is per hero on both sides."""
    with ledger.connection:
        battle_id = ledger.connection.execute(
            "INSERT INTO battles (started_at, encounter, result, duration_seconds, source, player_team)"
            " VALUES (?, ?, ?, ?, 'journal', ?)",
            (f"2026-12-{day:02d}T10:00:00+00:00", encounter, result, seconds, player_team)).lastrowid
        mine = player_team or 1
        sides = [(mine, 0, h) for h in team] + [(3 - mine, 0, h) for h in enemies] + [(mine, 5, h) for h in joiners]
        for hero_id, (side, joined, (champion_id, type_id, name)) in enumerate(sides):
            ledger.connection.execute(
                "INSERT INTO battle_heroes (battle_id, hero_id, type_id, name, team, slot, joined_turn, champion_id,"
                " damage_dealt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (battle_id, hero_id, type_id, name, side, hero_id, joined, champion_id, damage))
    return battle_id


def only(result):
    assert len(result["encounters"]) == 1
    return result["encounters"][0]


def names(result):
    return [e["encounter"] for e in result["encounters"]]


def test_win_rate_leaves_out_abandoned(ledger):
    for outcome in ("win", "win", "win", "loss", "abandoned", "abandoned"):
        fight(ledger, "arena:tag", outcome)
    entry = only(ledger.encounter_records())
    assert (entry["fights"], entry["wins"], entry["losses"], entry["abandoned"], entry["finished"]) == (6, 3, 1, 2, 0)
    assert entry["win_rate"] == 0.75


def test_win_rate_is_null_without_wins_or_losses(ledger):
    fight(ledger, "arena:tag", "abandoned")
    assert only(ledger.encounter_records())["win_rate"] is None


def test_timings_cover_timed_wins_only(ledger):
    fight(ledger, "arena:tag", "win", seconds=40)
    fight(ledger, "arena:tag", "win", seconds=61)
    fight(ledger, "arena:tag", "win", seconds=None)
    fight(ledger, "arena:tag", "loss", seconds=5)
    fight(ledger, "arena:tag", "abandoned", seconds=1)
    fight(ledger, "arena:live", "loss", day=2, seconds=5)
    live, tag = ledger.encounter_records()["encounters"]
    assert (tag["avg_win_seconds"], tag["fastest_win_seconds"]) == (50.5, 40)
    assert (live["avg_win_seconds"], live["fastest_win_seconds"]) == (None, None)


def test_team_damage_covers_finished_fights_and_the_whole_player_side_with_joiners(ledger):
    fight(ledger, "hydra:hard", "finished", damage=100)
    fight(ledger, "hydra:hard", "finished", damage=300, joiners=(ELHAIN,), enemies=(ENEMY, ENEMY, ENEMY))
    fight(ledger, "hydra:hard", "abandoned", damage=9000)
    entry = only(ledger.encounter_records())
    assert (entry["best_team_damage"], entry["avg_team_damage"]) == (900, 550)


def test_damage_is_null_without_finished_fights(ledger):
    fight(ledger, "arena:tag", "win", damage=100)
    entry = only(ledger.encounter_records())
    assert (entry["best_team_damage"], entry["avg_team_damage"]) == (None, None)


def test_encounters_newest_first_with_dates_and_limit(ledger):
    fight(ledger, "arena:tag", day=1)
    fight(ledger, "arena:live", day=2)
    fight(ledger, "arena:tag", day=3)
    result = ledger.encounter_records()
    assert names(result) == ["arena:tag", "arena:live"]
    tag = result["encounters"][0]
    assert (tag["first_fought"], tag["last_fought"]) == ("2026-12-01T10:00:00+00:00", "2026-12-03T10:00:00+00:00")
    assert names(ledger.encounter_records(limit=1)) == ["arena:tag"]


def test_limit_does_not_cut_highest_cleared(tmp_path, ledger):
    write_knowledge(tmp_path)
    fight(ledger, f"stage:{GOLEM_HARD_5}", day=1)
    fight(ledger, "arena:tag", day=2)
    result = ledger.encounter_records(limit=1)
    assert [s["stage_number"] for s in result["highest_cleared"]["stages"]] == [5]


def test_teams_ignore_slot_order_and_sort_by_fights(ledger):
    fight(ledger, "arena:tag", "win", team=(ELHAIN,), day=3)
    fight(ledger, "arena:tag", "win", team=(THOR, KAEL), day=1)
    fight(ledger, "arena:tag", "loss", team=(KAEL, THOR), day=2)
    teams = only(ledger.encounter_records(by_team=True))["teams"]
    assert [(t["champions"], t["fights"], t["win_rate"]) for t in teams] == [
        (["Kael", "Thor"], 2, 0.5), (["Elhain"], 1, 1.0)]


def test_teams_use_the_player_side_on_team_2_and_leave_out_enemies_and_joiners(ledger):
    fight(ledger, "arena:live", team=(THOR, KAEL), enemies=(ENEMY,), player_team=2, joiners=(ELHAIN,))
    teams = only(ledger.encounter_records(by_team=True))["teams"]
    assert [t["champions"] for t in teams] == [["Kael", "Thor"]]


def test_teams_fall_back_to_type_id_and_keep_duplicate_copies(ledger):
    unmatched_a, unmatched_b = (None, 101, "Kael"), (None, 102, "Elhain")
    fight(ledger, "arena:tag", team=(unmatched_a,))
    fight(ledger, "arena:tag", team=(unmatched_b,))
    fight(ledger, "arena:tag", team=(unmatched_a, unmatched_a))
    teams = only(ledger.encounter_records(by_team=True))["teams"]
    assert sorted(t["champions"] for t in teams) == [["Elhain"], ["Kael"], ["Kael", "Kael"]]


def test_hero_without_name_or_type_is_unknown(ledger):
    fight(ledger, "arena:tag", team=((None, None, None), (None, 101, None)))
    assert only(ledger.encounter_records(by_team=True))["teams"][0]["champions"] == ["type 101", "unknown"]


def test_no_teams_key_without_by_team(ledger):
    fight(ledger, "arena:tag")
    assert "teams" not in only(ledger.encounter_records())


def test_stage_labels_with_knowledge(tmp_path, ledger):
    write_knowledge(tmp_path)
    fight(ledger, f"stage:{GOLEM_HARD_5}")
    entry = only(ledger.encounter_records())
    assert entry["label"] == "Fire Golem Cave hard 5"
    assert (entry["area"], entry["region"], entry["stage_difficulty"], entry["stage_number"]) == (
        "Dungeon", "FireGolemCave", "Hard", 5)
    assert not any("knowledge.json" in note for note in ledger.encounter_records()["notes"])


def test_unknown_stage_has_no_label(tmp_path, ledger):
    write_knowledge(tmp_path)
    fight(ledger, "stage:999999")
    result = ledger.encounter_records()
    assert only(result)["label"] is None
    assert result["highest_cleared"]["stages"] == []


def test_without_knowledge_labels_are_null_and_noted(ledger):
    fight(ledger, f"stage:{GOLEM_HARD_5}")
    result = ledger.encounter_records()
    entry = only(result)
    assert (entry["encounter"], entry["label"], entry["region"]) == (f"stage:{GOLEM_HARD_5}", None, None)
    assert any("knowledge.json is missing" in note for note in result["notes"])


def add_region(tmp_path, code, name, area, stage_id):
    region = {"code": code, "name": name, "area": area, "difficulties": {"None": [stage_row(stage_id, 15)]}}
    path = tmp_path / "data" / "knowledge" / "knowledge.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"regions": [*KNOWLEDGE["regions"], region]}), encoding="utf-8")


def test_single_difficulty_stage_label_has_no_difficulty(tmp_path, ledger):
    add_region(tmp_path, "VoidKeep", "Void Keep", "Dungeon", 777)
    fight(ledger, "stage:777")
    entry = only(ledger.encounter_records())
    assert (entry["label"], entry["stage_difficulty"]) == ("Void Keep 15", "None")
    assert ledger.encounter_records()["highest_cleared"]["stages"][0]["label"] == "Void Keep 15"


@pytest.mark.parametrize("area", ["Arena", "Arena3X3", "LiveArena"])
def test_arena_stages_are_listed_but_not_cleared(tmp_path, ledger, area):
    add_region(tmp_path, area, "Bronze", area, 888)
    fight(ledger, "stage:888")
    result = ledger.encounter_records()
    assert names(result) == ["stage:888"]
    assert result["highest_cleared"]["stages"] == []


@pytest.mark.parametrize("region", ["firegolem", "FIRE GOLEM", "golem cave"])
def test_region_filter_matches_code_or_name(tmp_path, ledger, region):
    write_knowledge(tmp_path)
    fight(ledger, f"stage:{GOLEM_HARD_5}")
    fight(ledger, f"stage:{DRAGON_HARD_2}")
    fight(ledger, "hydra:hard", "finished")
    result = ledger.encounter_records(region=region)
    assert names(result) == [f"stage:{GOLEM_HARD_5}"]
    assert result["highest_cleared"]["hydra"] is None


def test_highest_cleared_takes_the_top_winning_stage_per_region_and_difficulty(tmp_path, ledger):
    write_knowledge(tmp_path)
    fight(ledger, f"stage:{GOLEM_HARD_5}", "win")
    fight(ledger, f"stage:{GOLEM_HARD_3}", "win", day=2)
    fight(ledger, f"stage:{GOLEM_HARD_7}", "loss")
    fight(ledger, f"stage:{GOLEM_NORMAL_9}", "win")
    fight(ledger, f"stage:{DRAGON_HARD_2}", "win")
    stages = ledger.encounter_records()["highest_cleared"]["stages"]
    assert [(s["region"], s["stage_difficulty"], s["stage_number"], s["label"], s["encounter"]) for s in stages] == [
        ("DragonsLair", "Hard", 2, "Dragon's Lair hard 2", f"stage:{DRAGON_HARD_2}"),
        ("FireGolemCave", "Hard", 5, "Fire Golem Cave hard 5", f"stage:{GOLEM_HARD_5}"),
        ("FireGolemCave", "Normal", 9, "Fire Golem Cave normal 9", f"stage:{GOLEM_NORMAL_9}"),
    ]


def test_highest_boss_difficulty_follows_game_order_not_alphabet_or_recency(ledger):
    # Alphabetically "normal" sorts above "nightmare" and "brutal"; the game order says otherwise.
    fight(ledger, "hydra:nightmare", "finished", day=1)
    fight(ledger, "hydra:normal", "finished", day=2)
    fight(ledger, "chimera:ultra_nightmare", "abandoned", day=1)
    fight(ledger, "chimera:brutal", "win", day=1)
    fight(ledger, "chimera:easy", "finished", day=2)
    fight(ledger, "general:clan_boss", "finished")
    fight(ledger, "general:clan_boss", "abandoned")
    fight(ledger, "clan_boss:hard", "finished")
    cleared = ledger.encounter_records()["highest_cleared"]
    assert cleared["hydra"] == {"difficulty": "nightmare", "encounter": "hydra:nightmare"}
    assert cleared["chimera"] == {"difficulty": "brutal", "encounter": "chimera:brutal"}
    assert cleared["clan_boss_fights"] == 3


def test_too_few_counts_decided_or_finished_fights(ledger):
    for _ in range(4):
        fight(ledger, "arena:tag", "win")
        fight(ledger, "hydra:hard", "finished")
    fight(ledger, "arena:tag", "abandoned")
    assert [e.get("too_few") for e in ledger.encounter_records()["encounters"]] == [True, True]
    fight(ledger, "arena:tag", "loss")
    fight(ledger, "hydra:hard", "finished")
    assert [e.get("too_few") for e in ledger.encounter_records()["encounters"]] == [None, None]
    assert [e.get("too_few") for e in ledger.encounter_records(min_fights=6)["encounters"]] == [True, True]


def test_teams_carry_their_own_too_few(ledger):
    fight(ledger, "arena:tag", team=(THOR,))
    fight(ledger, "arena:tag", team=(THOR,))
    fight(ledger, "arena:tag", team=(KAEL,))
    teams = only(ledger.encounter_records(by_team=True, min_fights=2))["teams"]
    assert [t.get("too_few") for t in teams] == [None, True]


def test_encounter_champion_and_since_filters(ledger):
    fight(ledger, "hydra:hard", "finished", day=1, team=(THOR,))
    fight(ledger, "hydra:normal", "finished", day=5, team=(KAEL,))
    fight(ledger, "arena:tag", day=6, team=(THOR,))
    assert names(ledger.encounter_records(encounter="hydra")) == ["hydra:normal", "hydra:hard"]
    assert names(ledger.encounter_records(champion="tho")) == ["arena:tag", "hydra:hard"]
    assert names(ledger.encounter_records(since="2026-12-04")) == ["arena:tag", "hydra:normal"]
    filtered = ledger.encounter_records(champion="Thor", since="2026-12-04", by_team=True)
    assert names(filtered) == ["arena:tag"]
    assert filtered["encounters"][0]["teams"][0]["champions"] == ["Thor"]
    with pytest.raises(TroglyError):
        ledger.encounter_records(since="last week")


def test_champion_filter_keeps_the_whole_team(ledger):
    fight(ledger, "arena:tag", team=(THOR, KAEL), damage=10)
    teams = only(ledger.encounter_records(champion="Thor", by_team=True))["teams"]
    assert teams[0]["champions"] == ["Kael", "Thor"]


def test_notes_give_the_earliest_battle_even_when_filtered_out(ledger):
    fight(ledger, "arena:tag", day=2)
    fight(ledger, "arena:live", day=9)
    notes = ledger.encounter_records(since="2026-12-05")["notes"]
    assert any("2026-12-02T10:00:00+00:00" in note for note in notes)
    assert any("auto is not recorded" in note for note in notes)


def test_empty_journal(ledger):
    result = ledger.encounter_records()
    assert result["encounters"] == []
    assert result["highest_cleared"] == {"stages": [], "hydra": None, "chimera": None, "clan_boss_fights": 0}
    assert "none yet" in result["notes"][0]


def test_manual_battles_count(ledger):
    ledger.record_battle("clan_boss:hard", "finished", started_at="2026-12-01")
    entry = only(ledger.encounter_records(by_team=True))
    assert (entry["fights"], entry["finished"], entry["best_team_damage"], entry["teams"]) == (1, 1, None, [])
