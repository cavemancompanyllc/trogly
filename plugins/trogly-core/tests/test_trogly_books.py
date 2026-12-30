import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trogly_books  # noqa: E402
from trogly_db import Ledger, db_path  # noqa: E402
from trogly_state import TroglyError  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "books"
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
AFTER_FIRST_TOURNAMENT = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)


def make_home(tmp_path, state=None, progress=True):
    state_dir = tmp_path / "data" / "state"
    state_dir.mkdir(parents=True)
    (tmp_path / "data" / "knowledge").mkdir()
    shutil.copy(FIXTURES / "knowledge.json", tmp_path / "data" / "knowledge" / "knowledge.json")
    raw = state if state is not None else fixture_state()
    (state_dir / "trogly-state.json").write_text(json.dumps(raw), encoding="utf-8")
    if progress is True:
        shutil.copy(FIXTURES / "progress.json", state_dir / "progress.json")
    elif isinstance(progress, str):
        (state_dir / "progress.json").write_text(progress, encoding="utf-8")
    elif progress:
        (state_dir / "progress.json").write_text(json.dumps(progress), encoding="utf-8")
    return tmp_path


def fixture_state():
    return json.loads((FIXTURES / "state.json").read_text(encoding="utf-8"))


def fixture_progress():
    return json.loads((FIXTURES / "progress.json").read_text(encoding="utf-8"))


def advise(home, **kwargs):
    kwargs.setdefault("limit", 50)
    return trogly_books.advise(home, now=kwargs.pop("now", NOW), **kwargs)


def rec(result, champion, skill_id, lists=("recommendations", "later")):
    matches = [r for name in lists for r in result[name] if r["champion"] == champion and r["skill_id"] == skill_id]
    return matches[0] if matches else None


def names(rows):
    return {r["champion"] for r in rows}


def progress_with(*events, read_at="2026-12-29T11:00:00Z"):
    progress = fixture_progress()
    progress["read_at"] = read_at
    progress["events"] = list(events)
    return progress


def skill_up_event(**fields):
    event = {"id": 301, "kind": "tournament", "name": "Champion Develop", "start": "2026-12-28T09:00:00Z",
             "end": "2026-12-31T09:00:00Z", "reward_tiers": [],
             "rules": [{"action": "Hero_SkillLevelUp", "points": 75,
                        "when": {"black_market_item": {"black_market_item_id": 5002}}}]}
    event.update(fields)
    return event


# Levels and tomes


def test_levels_left_is_bonus_count_plus_one_minus_level():
    bonuses = [{"type": "Damage"}, {"type": "Damage"}, {"type": "EffectChance"}]
    assert trogly_books.levels_left(1, bonuses) == 3
    assert trogly_books.levels_left(4, bonuses) == 0
    assert trogly_books.levels_left(5, bonuses) == 0
    assert trogly_books.levels_left(1, []) == 0


def test_recommendation_shows_level_and_max_level(tmp_path):
    result = advise(make_home(tmp_path))
    slash = rec(result, "Bladesworn", "90101")
    assert (slash["level"], slash["max_level"]) == (1, 4)
    assert slash["skill_name"] == "Slash"
    assert slash["next_bonus"] == "damage +5%"


def test_maxed_and_bonusless_skills_are_not_recommended(tmp_path):
    result = advise(make_home(tmp_path))
    assert rec(result, "Mender", "90202") is None  # level 3 of 3
    assert rec(result, "Bladesworn", "90103") is None  # passive with no book bonuses


def test_each_rarity_uses_its_own_tome(tmp_path):
    state = fixture_state()
    next(c for c in state["champions"] if c["name"] == "Stormcaller")["in_storage"] = False
    result = advise(make_home(tmp_path, state=state))
    tomes = {r["champion"]: (r["rarity"], r["tome"]) for r in result["recommendations"] + result["later"]}
    assert tomes["Mender"] == ("Rare", "SkillUpgradeItemRare")
    assert tomes["Bladesworn"] == ("Epic", "SkillUpgradeItemEpic")
    assert tomes["Stormcaller"] == ("Legendary", "SkillUpgradeItemLegendary")
    assert tomes["Twinform"] == ("Mythical", "SkillUpgradeItemMythical")
    assert trogly_books.tome_for(1) is None and trogly_books.tome_for(2) is None


def test_common_and_uncommon_champions_are_skipped(tmp_path):
    result = advise(make_home(tmp_path))
    assert "Grunt" not in {r["champion"] for r in result["recommendations"]}


def test_tomes_needed_counts_used_or_locked_max_level_champions_only(tmp_path):
    result = advise(make_home(tmp_path))
    # Epic: Bladesworn 3 + 1, Sidekick 3 (both locked at 60). Fodder is unlocked level 1 food; Mender is locked but
    # level 50 and unused; Stormcaller is locked at 60 but in storage.
    assert result["tomes_needed"] == {"Rare": 0, "Epic": 7, "Legendary": 0, "Mythical": 2}
    assert result["considered_champions"] == 3
    assert "locked at level 60" in result["considered_rule"]


def test_unlocked_unused_level_60_champion_is_not_considered(tmp_path):
    state = fixture_state()
    bench = {"id": "10", "name": "Benchwarmer", "type_id": 9100, "rarity": 3, "level": 60, "stars": 6,
             "locked": False, "in_storage": False, "skill_levels": {"90201": 1}}
    state["champions"].append(bench)
    result = advise(make_home(tmp_path / "a", state=state))
    assert result["tomes_needed"]["Rare"] == 0
    assert result["considered_champions"] == 3
    assert rec(result, "Benchwarmer", "90201", ["later"]) is not None  # still ranked, just not counted
    assert rec(result, "Benchwarmer", "90201", ["recommendations"]) is None
    bench["locked"] = True
    locked = advise(make_home(tmp_path / "b", state=state))
    assert locked["tomes_needed"]["Rare"] == 3 and locked["considered_champions"] == 4


def test_team_only_champion_is_considered(tmp_path):
    home = make_home(tmp_path)
    with Ledger(home) as ledger:
        now = NOW.isoformat()
        ledger.connection.execute("INSERT INTO teams (name, created_at, updated_at) VALUES ('Healers', ?, ?)",
                                  (now, now))
        ledger.connection.execute("INSERT INTO team_members (team_id, position, champion_id) VALUES (1, 1, '2')")
        ledger.connection.commit()
    result = advise(home)
    # Mender: locked at level 50, no battles; its saved team alone counts its one Mend level.
    assert result["tomes_needed"] == {"Rare": 1, "Epic": 7, "Legendary": 0, "Mythical": 2}
    assert result["considered_champions"] == 4


def test_battle_only_champion_is_considered(tmp_path):
    home = make_home(tmp_path)
    with Ledger(home) as ledger:
        ledger.connection.execute("INSERT INTO battles (started_at, encounter, source, player_team)"
                                  " VALUES (?, 'arena:classic', 'journal', 1)", ("2026-12-28T10:00:00+00:00",))
        ledger.connection.execute("INSERT INTO battle_heroes (battle_id, hero_id, team, champion_id)"
                                  " VALUES (1, 1, 1, '5')")
        ledger.connection.commit()
    result = advise(home)
    # Fodder: unlocked level 1, in no team; one recent battle counts its two Poke levels.
    assert result["tomes_needed"] == {"Rare": 0, "Epic": 9, "Legendary": 0, "Mythical": 2}
    assert result["considered_champions"] == 4


def test_storage_champion_is_not_considered_even_locked_at_max_level(tmp_path):
    state = fixture_state()
    storm = next(c for c in state["champions"] if c["name"] == "Stormcaller")
    assert storm["locked"] and storm["level"] == 60
    assert advise(make_home(tmp_path / "a", state=state))["tomes_needed"]["Legendary"] == 0
    storm["in_storage"] = False
    assert advise(make_home(tmp_path / "b", state=state))["tomes_needed"]["Legendary"] == 2


def test_skills_missing_from_knowledge_are_counted_in_a_note(tmp_path):
    state = fixture_state()
    state["champions"][0]["skill_levels"]["99999"] = 1
    notes = advise(make_home(tmp_path, state=state))["notes"]
    assert any("1 champion skill not in the knowledge export" in n and "refresh_knowledge" in n for n in notes)
    assert not any("knowledge" in n for n in advise(make_home(tmp_path / "b"))["notes"])


# Stock


def test_stock_reads_account_items(tmp_path):
    result = advise(make_home(tmp_path))
    assert result["stock"] == {"Rare": 4, "Epic": 2, "Legendary": 1, "Mythical": 0}
    assert result["stock_note"] is None


def test_empty_items_mean_zero_stock_not_unknown(tmp_path):
    state = fixture_state()
    state["account"]["items"] = {}
    result = advise(make_home(tmp_path, state=state))
    assert result["stock"] == {"Rare": 0, "Epic": 0, "Legendary": 0, "Mythical": 0}
    assert result["stock_note"] is None


def test_stock_is_unknown_not_zero_when_items_are_missing(tmp_path):
    state = fixture_state()
    del state["account"]["items"]
    result = advise(make_home(tmp_path, state=state))
    assert result["stock"] == {"Rare": None, "Epic": None, "Legendary": None, "Mythical": None}
    assert "unknown" in result["stock_note"]


# Ranking


def test_cooldown_book_ranks_above_damage_book_at_equal_weight(tmp_path):
    result = advise(make_home(tmp_path))
    order = [(r["champion"], r["skill_id"]) for r in result["recommendations"]]
    # Same champion weight; neither book maxes its skill or is its last cooldown cut.
    assert order.index(("Sidekick", "90701")) < order.index(("Bladesworn", "90101"))
    assert rec(result, "Sidekick", "90701")["next_bonus"] == "cooldown -1"


def test_effect_chance_book_ranks_above_damage_book(tmp_path):
    result = advise(make_home(tmp_path))
    assert rec(result, "Twinform", "90601")["score"] > rec(result, "Bladesworn", "90101")["score"]


def test_exact_scores_show_each_bonus(tmp_path):
    result = advise(make_home(tmp_path))
    # Weight 2.5 = 1 + locked + level 60 + 6 stars.
    assert rec(result, "Sidekick", "90701")["score"] == 25.0  # cooldown 10, nothing else
    assert rec(result, "Bladesworn", "90102")["score"] == 37.5  # cooldown 10 + maxes 3 + last cooldown 2
    # Mender: weight 1.5 (locked); heal 3 + maxes the skill 3.
    mender = rec(result, "Mender", "90201")
    assert mender["score"] == 9.0 and "maxes the skill" in mender["reason"]


def test_last_cooldown_cut_that_does_not_max_the_skill(tmp_path):
    state = fixture_state()
    next(c for c in state["champions"] if c["name"] == "Stormcaller")["in_storage"] = False
    # Stormcaller out of storage: weight 1 + locked + level 60 = 2; cooldown 10 + last cooldown 2, not maxing.
    thunder = rec(advise(make_home(tmp_path, state=state)), "Stormcaller", "90301")
    assert thunder["score"] == 24.0
    assert "last cooldown cut" in thunder["reason"] and "maxes the skill" not in thunder["reason"]


def test_book_that_maxes_a_cooldown_skill_ranks_first(tmp_path):
    result = advise(make_home(tmp_path))
    whirlwind = rec(result, "Bladesworn", "90102")
    assert "maxes the skill" in whirlwind["reason"] and "last cooldown cut" in whirlwind["reason"]
    assert result["recommendations"][0]["skill_id"] == "90102"


def test_storage_champions_are_in_neither_list(tmp_path):
    result = advise(make_home(tmp_path))
    assert rec(result, "Stormcaller", "90301") is None


def test_reason_names_champion_weight(tmp_path):
    reason = rec(advise(make_home(tmp_path)), "Bladesworn", "90102")["reason"]
    assert "locked" in reason and "level 60" in reason and "6 stars" in reason


def test_ties_sort_by_champion_id_and_tolerate_missing_names(tmp_path):
    state = fixture_state()
    sidekick = next(c for c in state["champions"] if c["name"] == "Sidekick")
    state["champions"].insert(0, {**sidekick, "id": "8"})
    state["champions"].append({**sidekick, "id": "9", "name": None})
    result = advise(make_home(tmp_path, state=state))
    tied = [r["champion_id"] for r in result["recommendations"] if r["score"] == 25.0]
    assert tied == ["9", "7", "8"]


def test_limit_and_rarity_filter(tmp_path):
    home = make_home(tmp_path)
    assert len(advise(home, limit=2)["recommendations"]) == 2
    epic = advise(home, rarity="epic")
    assert {r["rarity"] for r in epic["recommendations"]} == {"Epic"}
    assert epic["stock"] == {"Epic": 2}
    with pytest.raises(TroglyError):
        advise(home, rarity="Uncommon")


# Usage


def test_missing_database_counts_usage_as_zero_and_says_so(tmp_path):
    result = advise(make_home(tmp_path))
    assert any("usage counted as 0" in n for n in result["notes"])


def test_saved_team_and_recent_battle_raise_the_score(tmp_path):
    home = make_home(tmp_path)
    before = rec(advise(home), "Mender", "90201")["score"]
    with Ledger(home) as ledger:
        now = NOW.isoformat()
        ledger.connection.execute("INSERT INTO teams (name, created_at, updated_at) VALUES ('Healers', ?, ?)",
                                  (now, now))
        ledger.connection.execute("INSERT INTO team_members (team_id, position, champion_id) VALUES (1, 1, '2')")
        ledger.connection.execute("INSERT INTO battles (started_at, encounter, source, player_team)"
                                  " VALUES (?, 'arena:classic', 'journal', 1)", ("2026-12-28T10:00:00+00:00",))
        ledger.connection.execute("INSERT INTO battles (started_at, encounter, source, player_team)"
                                  " VALUES (?, 'arena:classic', 'journal', 1)", ("2026-10-01T10:00:00+00:00",))
        for battle_id in (1, 2):
            ledger.connection.execute("INSERT INTO battle_heroes (battle_id, hero_id, team, champion_id)"
                                      " VALUES (?, 1, 1, '2')", (battle_id,))
        # The enemy side of a battle is not the player's usage.
        ledger.connection.execute("INSERT INTO battle_heroes (battle_id, hero_id, team, champion_id)"
                                  " VALUES (1, 2, 2, '1')")
        ledger.connection.commit()
    result = advise(home)
    mender = rec(result, "Mender", "90201")
    assert mender["score"] > before
    assert "in 1 saved team" in mender["reason"] and "1 recent battle" in mender["reason"]
    assert "recent battle" not in rec(result, "Bladesworn", "90101")["reason"]
    assert result["notes"] == []
    # Used, so Mender now counts toward tomes needed.
    assert result["tomes_needed"]["Rare"] == 1


def test_unreadable_team_table_still_counts_battles(tmp_path):
    home = make_home(tmp_path)
    path = db_path(home)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "CREATE TABLE battles (id INTEGER PRIMARY KEY, started_at TEXT, player_team INTEGER);"
            "CREATE TABLE battle_heroes (battle_id INTEGER, team INTEGER, champion_id TEXT);"
            "INSERT INTO battles VALUES (1, '2026-12-28T10:00:00+00:00', 1);"
            "INSERT INTO battle_heroes VALUES (1, 1, '2');")
    result = advise(home)
    assert "1 recent battle" in rec(result, "Mender", "90201")["reason"]
    assert any("saved team usage" in n for n in result["notes"])


# Timing


def test_timing_unknown_without_progress(tmp_path):
    timing = advise(make_home(tmp_path, progress=False))["timing"]
    assert timing["verdict"] == "unknown"
    assert "run skill_book_plan with refresh on, with RAID open" in timing["reason"]


def test_timing_unknown_when_progress_is_corrupt(tmp_path):
    timing = advise(make_home(tmp_path, progress="{not json"))["timing"]
    assert timing["verdict"] == "unknown"
    assert "could not be read" in timing["reason"]
    assert "run skill_book_plan with refresh on, with RAID open" in timing["reason"]


def test_user_text_names_mcp_tools_not_python_functions(tmp_path):
    reasons = [advise(make_home(tmp_path / "a", progress=False))["timing"]["reason"],
               advise(make_home(tmp_path / "b", progress="[]"))["timing"]["reason"],
               advise(make_home(tmp_path / "c"), now=AFTER_FIRST_TOURNAMENT)["timing"]["reason"]]
    for reason in reasons:
        assert "read_fresh_progress" not in reason and "skill_book_plan" in reason


def test_timing_unknown_when_progress_is_not_an_object(tmp_path):
    timing = advise(make_home(tmp_path, progress="[]"))["timing"]
    assert timing["verdict"] == "unknown" and timing["events"] == []
    assert "not a JSON object" in timing["reason"]


@pytest.mark.parametrize("events", [5, "running", {"id": 1}, True])
def test_non_list_events_count_as_no_events(tmp_path, events):
    progress = progress_with()
    progress["events"] = events
    timing = advise(make_home(tmp_path, progress=progress))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


def test_non_object_event_entries_are_skipped(tmp_path):
    progress = progress_with("tournament", 7, None, ["kind", "tournament"], skill_up_event())
    timing = advise(make_home(tmp_path, progress=progress))["timing"]
    assert timing["verdict"] == "spend_now"
    assert [e["name"] for e in timing["events"]] == ["Champion Develop"]


@pytest.mark.parametrize("rules", [5, "Hero_SkillLevelUp", {"action": "Hero_SkillLevelUp"}, ["x", 3, None]])
def test_rules_of_the_wrong_type_pay_nothing(tmp_path, rules):
    timing = advise(make_home(tmp_path, progress=progress_with(skill_up_event(rules=rules))))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


def test_when_fields_of_the_wrong_type_mean_any_rarity(tmp_path):
    rules = [{"action": "Hero_SkillLevelUp", "points": 75, "when": "Epic"},
             {"action": "Hero_SkillLevelUp", "points": 75, "when": {"black_market_item": 5002, "hero": "Epic"}},
             {"action": "Hero_SkillLevelUp", "points": 75, "when": {"black_market_item": [5002], "hero": ["x"]}}]
    for index, rule in enumerate(rules):
        event = skill_up_event(rules=[rule])
        timing = advise(make_home(tmp_path / str(index), progress=progress_with(event)))["timing"]
        assert timing["verdict"] == "spend_now"
        assert "points_per_book" not in timing["events"][0] and "any rarity" in timing["events"][0]["note"]


@pytest.mark.parametrize("points", ["75", [75], {"n": 75}, None, True, 0, -5])
def test_skill_up_rules_without_positive_points_are_skipped(tmp_path, points):
    rule = {"action": "Hero_SkillLevelUp", "points": points,
            "when": {"black_market_item": {"black_market_item_id": 5002}}}
    any_rarity = {"action": "Hero_SkillLevelUp", "points": points, "when": {}}
    timing = advise(make_home(tmp_path, progress=progress_with(skill_up_event(rules=[rule, any_rarity]))))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


def test_a_zero_point_rule_does_not_hide_a_paying_one(tmp_path):
    rules = [{"action": "Hero_SkillLevelUp", "points": 0, "when": {"hero": {"rarity": "Rare"}}},
             {"action": "Hero_SkillLevelUp", "points": 40, "when": {"hero": {"rarity": "Epic"}}}]
    timing = advise(make_home(tmp_path, progress=progress_with(skill_up_event(rules=rules))))["timing"]
    assert timing["events"][0]["points_per_book"] == {"Epic": 40}


def test_cvc_multipliers_of_the_wrong_type_are_ignored(tmp_path):
    for index, multipliers in enumerate([5, "Hero", {"group": "Hero"}, ["Hero", None]]):
        cvc = {"id": 201, "kind": "cvc", "name": "CvC#150", "start": "2026-12-28T09:00:00Z",
               "end": "2026-12-31T09:00:00Z", "rules": [], "cvc_multipliers": multipliers}
        timing = advise(make_home(tmp_path / str(index), progress=progress_with(cvc)))["timing"]
        assert timing["verdict"] == "no_event" and timing["events"] == []


def test_timing_spend_now_during_a_skill_up_tournament(tmp_path):
    timing = advise(make_home(tmp_path))["timing"]
    assert timing["verdict"] == "spend_now"
    live = [e for e in timing["events"] if e["status"] == "running"]
    assert [e["name"] for e in live] == ["Champion Develop (4d)"]
    assert live[0]["points_per_book"] == {"Rare": 25, "Epic": 75, "Legendary": 200, "Mythical": 500}


def test_timing_hold_when_the_next_one_is_ahead(tmp_path):
    timing = advise(make_home(tmp_path), now=AFTER_FIRST_TOURNAMENT)["timing"]
    assert timing["verdict"] == "hold"
    assert "Champion Develop (next)" in timing["reason"]
    assert [e["name"] for e in timing["events"]] == ["Champion Develop (next)"]


def test_ended_event_does_not_count_even_if_saved_as_running(tmp_path):
    progress = fixture_progress()
    progress["events"] = [e for e in progress["events"] if e["id"] == 102]
    timing = advise(make_home(tmp_path, progress=progress))["timing"]
    assert timing["verdict"] == "no_event"
    assert timing["events"] == []


def test_no_event_verdict_when_nothing_pays_for_skill_ups(tmp_path):
    progress = fixture_progress()
    progress["events"] = [e for e in progress["events"] if e["id"] == 103]
    timing = advise(make_home(tmp_path, progress=progress))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []
    assert "hold for the next skill-up tournament" in timing["reason"]


def test_other_event_kinds_are_ignored(tmp_path):
    timing = advise(make_home(tmp_path, progress=progress_with(skill_up_event(kind="other"))))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


def test_undated_event_uses_saved_status_only_from_a_fresh_read(tmp_path):
    undated = skill_up_event(start=None, end=None, status="running")
    fresh = advise(make_home(tmp_path / "a", progress=progress_with(undated)))["timing"]
    assert fresh["verdict"] == "spend_now"
    stale = advise(make_home(tmp_path / "b", progress=progress_with(undated, read_at="2026-12-01T00:00:00Z")))
    assert stale["timing"]["verdict"] == "no_event"
    assert "refresh it for current events" in stale["timing"]["reason"]


def test_undated_event_is_ignored_when_the_read_has_no_read_time(tmp_path):
    progress = progress_with(skill_up_event(start=None, end=None, status="running"))
    del progress["read_at"]
    timing = advise(make_home(tmp_path, progress=progress))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []
    assert "has no read time" in timing["reason"]


def test_cvc_with_hero_multiplier_means_spend_now(tmp_path):
    cvc = {"id": 201, "kind": "cvc", "name": "CvC#150", "status": "running", "start": "2026-12-28T09:00:00Z",
           "end": "2026-12-31T09:00:00Z", "rules": [], "reward_tiers": [],
           "cvc_multipliers": [{"group": "Hero", "multiplier": 2, "upper_limit": 20000}]}
    other = {**cvc, "id": 202, "name": "CvC#151",
             "cvc_multipliers": [{"group": "FireKnight", "multiplier": 2, "upper_limit": 20000}]}
    assert advise(make_home(tmp_path / "a", progress=progress_with(other)))["timing"]["verdict"] == "no_event"
    timing = advise(make_home(tmp_path / "b", progress=progress_with(cvc)))["timing"]
    assert timing["verdict"] == "spend_now"
    assert timing["events"][0]["cvc_multipliers"] == [{"group": "Hero", "multiplier": 2}]
    assert "CvC#150 (CvC Hero group x2)" in timing["reason"]
    assert "Trogly assumes that group counts skill-ups" in timing["reason"]


def test_tournament_rule_spend_now_makes_no_cvc_assumption(tmp_path):
    timing = advise(make_home(tmp_path))["timing"]
    assert timing["verdict"] == "spend_now"
    assert timing["reason"] == "Skill level-ups score now in: Champion Develop (4d)."


def test_rarity_filter_keeps_only_events_paying_that_tome(tmp_path):
    home = make_home(tmp_path)
    rare = advise(home, rarity="Rare")["timing"]
    assert rare["events"][0]["points_per_book"] == {"Rare": 25}
    # The next tournament pays Epic tomes only, so it is no reason to hold Rare ones.
    assert [e["name"] for e in rare["events"]] == ["Champion Develop (4d)"]


def test_stale_progress_read_is_flagged(tmp_path):
    timing = advise(make_home(tmp_path), now=AFTER_FIRST_TOURNAMENT)["timing"]
    assert "refresh it for current events" in timing["reason"]


# Fresh progress read


def fake_run(monkeypatch, write=None, stdout="{}", returncode=0):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if write is not None:
            Path(command[-1]).write_text(write, encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(trogly_books.subprocess, "run", run)
    return calls


def agent_file(tmp_path):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("", encoding="utf-8")
    return str(agent)


def test_read_fresh_progress_runs_the_agent_into_the_progress_file(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home", progress=False)
    calls = fake_run(monkeypatch, write=json.dumps(progress_with(skill_up_event())))
    assert trogly_books.read_fresh_progress(agent_file(tmp_path), home) == []
    assert calls[0][-2:] == ["--read-progress", str(trogly_books.progress_path(home))]
    assert advise(home)["timing"]["verdict"] == "spend_now"


def test_read_fresh_progress_keeps_the_saved_file_with_a_warning(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home")
    fake_run(monkeypatch, stdout='{"error": "RAID is not running"}', returncode=1)
    warnings = trogly_books.read_fresh_progress(agent_file(tmp_path), home)
    assert len(warnings) == 1 and "RAID is not running" in warnings[0] and "last saved" in warnings[0]
    assert trogly_books.read_fresh_progress("", home)[0].startswith("Could not read the game now")


def test_read_fresh_progress_raises_without_a_saved_file(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home", progress=False)
    fake_run(monkeypatch, stdout="not json", returncode=1)
    with pytest.raises(TroglyError):
        trogly_books.read_fresh_progress(agent_file(tmp_path), home)


def test_read_fresh_progress_nonzero_exit_with_valid_json_raises_without_a_saved_file(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home", progress=False)
    fake_run(monkeypatch, stdout="{}", returncode=2)
    with pytest.raises(TroglyError, match="exit code 2"):
        trogly_books.read_fresh_progress(agent_file(tmp_path), home)


def test_read_fresh_progress_nonzero_exit_with_valid_json_warns_with_a_saved_file(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home")
    fake_run(monkeypatch, stdout="{}", returncode=2)
    warnings = trogly_books.read_fresh_progress(agent_file(tmp_path), home)
    assert len(warnings) == 1 and "exit code 2" in warnings[0] and "last saved" in warnings[0]


def test_read_fresh_progress_without_an_agent_path_asks_for_it(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home", progress=False)
    calls = fake_run(monkeypatch)
    with pytest.raises(TroglyError, match="doesn't know where the Agent is"):
        trogly_books.read_fresh_progress("", home)
    assert calls == []
    assert not trogly_books.progress_path(home).exists()


@pytest.mark.parametrize("stdout", ["[]", "5"])
def test_read_fresh_progress_accepts_json_that_is_not_an_object(tmp_path, monkeypatch, stdout):
    home = make_home(tmp_path / "home", progress=False)
    fake_run(monkeypatch, stdout=stdout)
    assert trogly_books.read_fresh_progress(agent_file(tmp_path), home) == []


@pytest.mark.parametrize("error, message", [
    (OSError("access denied"), "Could not start the Agent"),
    (subprocess.TimeoutExpired("agent", 300), "did not answer within"),
])
def test_read_fresh_progress_wraps_start_errors_and_timeouts(tmp_path, monkeypatch, error, message):
    def run(command, **kwargs):
        raise error

    monkeypatch.setattr(trogly_books.subprocess, "run", run)
    without = make_home(tmp_path / "a", progress=False)
    with pytest.raises(TroglyError, match=message):
        trogly_books.read_fresh_progress(agent_file(tmp_path), without)
    warnings = trogly_books.read_fresh_progress(agent_file(tmp_path), make_home(tmp_path / "b"))
    assert len(warnings) == 1 and message in warnings[0] and "last saved" in warnings[0]


# Guards


def test_clamp_keeps_limits_between_one_and_the_maximum(tmp_path):
    assert trogly_books._clamp(0) == 1
    assert trogly_books._clamp(-1) == 1
    assert trogly_books._clamp(10**9) == trogly_books.MAX_LIMIT == 200
    assert trogly_books._clamp(7) == 7
    result = advise(make_home(tmp_path), limit=0)
    assert len(result["recommendations"]) == 1 and len(result["later"]) == 1


def test_missing_knowledge_export_raises(tmp_path):
    home = make_home(tmp_path)
    (home / "data" / "knowledge" / "knowledge.json").unlink()
    with pytest.raises(TroglyError, match="No knowledge export yet"):
        advise(home)


def test_unreadable_progress_file_means_unknown_timing(tmp_path):
    home = make_home(tmp_path, progress=False)
    trogly_books.progress_path(home).mkdir()  # exists, but opening it raises OSError
    timing = advise(home)["timing"]
    assert timing["verdict"] == "unknown" and "could not be read" in timing["reason"]


def test_malformed_event_times_fall_back_to_the_saved_status(tmp_path):
    event = skill_up_event(start="soon", end="2026-12-31T09:00:00Z", status="running")
    fresh = advise(make_home(tmp_path / "a", progress=progress_with(event)))["timing"]
    assert fresh["verdict"] == "spend_now"
    ended = skill_up_event(start="2026-12-28T09:00:00Z", end="later", status="upcoming")
    assert advise(make_home(tmp_path / "b", progress=progress_with(ended)))["timing"]["verdict"] == "hold"


def test_malformed_read_time_counts_as_stale(tmp_path):
    event = skill_up_event(start=None, end=None, status="running")
    timing = advise(make_home(tmp_path, progress=progress_with(event, read_at="yesterday")))["timing"]
    assert timing["verdict"] == "no_event"
    assert "The progress read is from yesterday" in timing["reason"]


@pytest.mark.parametrize("items", [[], "x", 5])
def test_items_that_are_not_an_object_mean_unknown_stock(tmp_path, items):
    state = fixture_state()
    state["account"]["items"] = items
    result = advise(make_home(tmp_path, state=state))
    assert result["stock"] == {"Rare": None, "Epic": None, "Legendary": None, "Mythical": None}
    assert "unknown" in result["stock_note"]


def test_recommendation_rows_show_the_champion_level_and_stars(tmp_path):
    result = advise(make_home(tmp_path))
    mender = rec(result, "Mender", "90201")
    assert (mender["champion_level"], mender["stars"]) == (50, 5)
    assert (mender["level"], mender["max_level"]) == (3, 4)


# Rule conditions (one value or a list)


def skill_up_rule(when, points=75):
    return {"action": "Hero_SkillLevelUp", "points": points, "when": when}


@pytest.mark.parametrize("when, paid", [
    ({"black_market_item": {"black_market_item_id": [5003, 5004]}}, {"Legendary": 75, "Mythical": 75}),
    ({"hero": {"rarity": ["Epic", "Legendary"]}}, {"Epic": 75, "Legendary": 75}),
    ({"hero": {"rarity": "rare"}}, {"Rare": 75}),
    ({"hero": {"rarity": ["Uncommon", "Epic"]}}, {"Epic": 75}),
    ({"black_market_item": {"black_market_item_id": [1234, 5002]}}, {"Epic": 75}),
    ({"black_market_item": {"black_market_item_id": 5002}, "hero": {"rarity": "Legendary"}}, {"Epic": 75}),
])
def test_rule_conditions_pay_the_named_tome_rarities(tmp_path, when, paid):
    event = skill_up_event(rules=[skill_up_rule(when)])
    timing = advise(make_home(tmp_path, progress=progress_with(event)))["timing"]
    assert timing["verdict"] == "spend_now"
    assert timing["events"][0]["points_per_book"] == paid
    assert "note" not in timing["events"][0]


@pytest.mark.parametrize("when", [
    {"black_market_item": {"black_market_item_id": 1234}},
    {"black_market_item": {"black_market_item_id": [1234, 99]}},
    {"hero": {"rarity": "Uncommon"}},
    {"hero": {"rarity": ["Common", "Uncommon"]}},
    {"black_market_item": {"black_market_item_id": 1234}, "hero": {"rarity": "Epic"}},
])
def test_rule_conditions_naming_no_tome_rarity_pay_nothing(tmp_path, when):
    event = skill_up_event(rules=[skill_up_rule(when)])
    timing = advise(make_home(tmp_path, progress=progress_with(event)))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


@pytest.mark.parametrize("when", [{"hero": {"rarity": "Banana"}},
                                  {"black_market_item": {"black_market_item_id": "5002"}},
                                  {"black_market_item": {"black_market_item_id": True}}, {}])
def test_rule_conditions_without_a_readable_rarity_count_any(tmp_path, when):
    event = skill_up_event(rules=[skill_up_rule(when)])
    timing = advise(make_home(tmp_path, progress=progress_with(event)))["timing"]
    assert timing["verdict"] == "spend_now"
    assert "points_per_book" not in timing["events"][0] and "any rarity" in timing["events"][0]["note"]


def test_rarity_filter_with_a_list_condition(tmp_path):
    event = skill_up_event(rules=[skill_up_rule({"black_market_item": {"black_market_item_id": [5003, 5004]}})])
    mythical = advise(make_home(tmp_path / "a", progress=progress_with(event)), rarity="Mythical")["timing"]
    assert mythical["events"][0]["points_per_book"] == {"Mythical": 75}
    rare = advise(make_home(tmp_path / "b", progress=progress_with(event)), rarity="Rare")["timing"]
    assert rare["verdict"] == "no_event"


# Upcoming order


def test_hold_names_the_earliest_of_two_upcoming_events(tmp_path):
    late = skill_up_event(id=1, name="Late One", start="2027-01-05T09:00:00Z", end="2027-01-07T09:00:00Z")
    soon = skill_up_event(id=2, name="Soon One", start="2027-01-02T09:00:00Z", end="2027-01-04T09:00:00Z")
    timing = advise(make_home(tmp_path, progress=progress_with(late, soon)))["timing"]
    assert timing["verdict"] == "hold"
    assert timing["reason"] == "Nothing live pays for skill-ups; Soon One starts 2027-01-02T09:00:00Z."


def test_undated_upcoming_event_sorts_last_and_never_prints_none(tmp_path):
    undated = skill_up_event(id=1, name="Undated One", start=None, end=None, status="upcoming")
    dated = skill_up_event(id=2, name="Dated One", start="2027-01-05T09:00:00Z", end="2027-01-07T09:00:00Z")
    both = advise(make_home(tmp_path / "a", progress=progress_with(undated, dated)))["timing"]
    assert "Dated One starts 2027-01-05" in both["reason"]
    alone = advise(make_home(tmp_path / "b", progress=progress_with(undated)))["timing"]
    assert alone["verdict"] == "hold"
    assert "Undated One is scheduled (start time unknown)" in alone["reason"] and "None" not in alone["reason"]


# Now and later


def test_recommendations_hold_only_considered_champions_and_later_the_rest(tmp_path):
    result = advise(make_home(tmp_path))
    assert names(result["recommendations"]) == {"Bladesworn", "Sidekick", "Twinform"}
    assert names(result["later"]) == {"Mender", "Fodder"}  # Stormcaller is in storage; Grunt is Common


def test_later_is_ranked_and_has_its_own_limit(tmp_path):
    state = fixture_state()
    state["champions"].reverse()  # Fodder (score 3) now comes before Mender (score 9) in the state file
    home = make_home(tmp_path, state=state)
    later = advise(home)["later"]
    assert [(r["champion"], r["score"]) for r in later] == [("Mender", 9.0), ("Fodder", 3.0)]
    short = advise(home, limit=1)
    assert len(short["recommendations"]) == 1 and len(short["later"]) == 1
    assert len(advise(home, limit=1, later_limit=5)["later"]) == 2


def test_rarity_filter_applies_to_later(tmp_path):
    result = advise(make_home(tmp_path), rarity="Rare")
    assert result["recommendations"] == [] and names(result["later"]) == {"Mender"}


# Places


PLACE_CASES = [
    ("Doom Tower Hard floor 40", "Doom Tower"), ("doomtower hard 20", "Doom Tower"),
    ("push Classic Arena to Gold", "Classic Arena"), ("Tag Team Arena", "Tag Arena"), ("3v3 arena", "Tag Arena"),
    ("Live Arena platinum", "Live Arena"), ("Clan Boss UNM", "Clan Boss"), ("Demon Lord one key", "Clan Boss"),
    ("Hydra Hard", "Hydra"), ("Chimera Brutal", "Chimera"), ("Cursed City district 1", "Cursed City"),
    ("finish the campaign", "Campaign"), ("Story 12-7 brutal", "Campaign"), ("Dragon 25", "Dragon"),
    ("Spider 20", "Spider"), ("Fire Knight 20", "Fire Knight"), ("Ice Golem 25", "Ice Golem"),
    ("Minotaur 15", "Minotaur"), ("Iron Twins 15", "Iron Twins"), ("Sand Devil 25", "Sand Devil"),
    ("Phantom Shogun 20", "Phantom Shogun"), ("Faction Wars Orcs", "Faction Wars"), ("Spirit Keep 20", "Potion Keeps"),
    ("potion keeps daily", "Potion Keeps"), ("Foggy Forest hard", "Foggy Forest"),
    ("Upgrade the Great Hall", None), ("history lesson", None), ("", None), (None, None),
]


@pytest.mark.parametrize("text, place", PLACE_CASES)
def test_place_for_text(text, place):
    assert trogly_books.place_for_text(text) == place


def test_every_place_in_the_table_is_tested():
    assert {place for _, place in PLACE_CASES if place} == {p["place"] for p in trogly_books.PLACES}


def test_earliest_place_in_the_text_wins():
    assert trogly_books.place_for_text("Spider team, then Dragon") == "Spider"
    assert trogly_books.place_for_text("Dragon, then Spider") == "Dragon"


# Priorities


def add_goals(home, *goals):
    with Ledger(home) as ledger:
        for title, status, target, notes in goals:
            ledger.connection.execute(
                "INSERT INTO goals (title, target, status, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (title, target, status, notes, NOW.isoformat(), NOW.isoformat()))
        ledger.connection.commit()


def add_battles(home, *battles):
    with Ledger(home) as ledger:
        for encounter, result, started_at, *rest in battles:
            stage_id = rest[0] if rest else None
            difficulty = rest[1] if len(rest) > 1 else None
            ledger.connection.execute(
                "INSERT INTO battles (started_at, encounter, stage_id, difficulty, result, source, player_team)"
                " VALUES (?, ?, ?, ?, ?, 'journal', 1)", (started_at, encounter, stage_id, difficulty, result))
        ledger.connection.commit()


TWO_GOALS = (("Reach Gold in Classic Arena for Great Hall upgrades", "open", "Use arena tokens every day",
              "Main focus for now."),
             ("Beat Doom Tower Hard floor 50", "open", "Hard floor 50", None))


def test_priorities_are_open_goals_in_id_order_with_places(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, TWO_GOALS[0], ("Dragon 25", "dropped", None, None), ("Spider 20", "done", None, None),
              TWO_GOALS[1], ("Get stronger", "open", None, "mostly for Hydra"), ("Relax", "open", None, None))
    priorities = advise(home)["priorities"]
    assert [p["id"] for p in priorities] == [1, 4, 5, 6]
    assert [p["priority"] for p in priorities] == [0, 1, 2, 3]
    assert [p["encounter"] for p in priorities] == ["Classic Arena", "Doom Tower", "Hydra", None]
    assert priorities[0]["title"] == TWO_GOALS[0][0]
    assert priorities[0]["target"] == TWO_GOALS[0][2] and priorities[0]["notes"] == TWO_GOALS[0][3]


def test_goal_title_names_the_place_before_target_and_notes(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, ("Dragon 25", "open", "Spider 20", "Hydra"), ("Grow", "open", "Spider 20", "Dragon"))
    assert [p["encounter"] for p in advise(home)["priorities"]] == ["Dragon", "Spider"]


def test_unreadable_goals_and_battles_leave_priorities_and_stuck_empty_with_notes(tmp_path):
    home = make_home(tmp_path)
    with closing(sqlite3.connect(db_path(home))) as connection:
        connection.executescript("CREATE TABLE team_members (team_id INTEGER, champion_id TEXT);")
    result = advise(home)
    assert result["priorities"] == [] and result["stuck"] == []
    assert any("open goals" in n and "priorities are empty" in n for n in result["notes"])
    assert any("battle results" in n and "stuck is empty" in n for n in result["notes"])


# Stuck


def test_two_recent_losses_without_a_win_since_are_stuck(tmp_path):
    home = make_home(tmp_path)
    add_battles(home, ("stage:6022010", "loss", "2026-12-20T10:00:00+00:00", 6022010),
                ("stage:6022010", "loss", "2026-12-21T10:00:00+00:00", 6022010))
    assert advise(home)["stuck"] == [{
        "encounter": "stage:6022010", "stage_id": 6022010, "place": "Doom Tower",
        "stage": {"label": "Doom Tower 2 Hard stage 10", "internal_name": "DoomTower2 Hard 10",
                  "region": "Doom Tower 2", "region_code": "DoomTower2", "area": "DoomTower", "difficulty": "Hard",
                  "number": 10},
        "losses": 2, "last_attempt": "2026-12-21T10:00:00+00:00", "priority": None}]


@pytest.mark.parametrize("battles, stuck", [
    ([("loss", "2026-12-20T10:00:00+00:00"), ("loss", "2026-12-21T10:00:00+00:00"),
      ("win", "2026-12-22T10:00:00+00:00")], False),
    ([("win", "2026-12-19T10:00:00+00:00"), ("loss", "2026-12-20T10:00:00+00:00"),
      ("loss", "2026-12-21T10:00:00+00:00")], True),
    ([("loss", "2026-12-21T10:00:00+00:00")], False),
    ([("loss", "2026-11-01T10:00:00+00:00"), ("loss", "2026-12-21T10:00:00+00:00")], False),
    ([("loss", "garbage"), ("loss", "2026-12-21T10:00:00+00:00")], False),
    ([("finished", "2026-12-20T10:00:00+00:00"), ("abandoned", "2026-12-21T10:00:00+00:00"),
      ("loss", "2026-12-22T10:00:00+00:00")], False),
])
def test_stuck_needs_two_recent_losses_and_no_win_since(tmp_path, battles, stuck):
    home = make_home(tmp_path)
    add_battles(home, *[("stage:2050025", result, when, 2050025) for result, when in battles])
    assert bool(advise(home)["stuck"]) is stuck


def test_win_on_another_encounter_does_not_clear_stuck(tmp_path):
    home = make_home(tmp_path)
    add_battles(home, ("stage:2050025", "loss", "2026-12-20T10:00:00+00:00", 2050025),
                ("stage:2050025", "loss", "2026-12-21T10:00:00+00:00", 2050025),
                ("arena:live", "win", "2026-12-22T10:00:00+00:00"))
    assert [s["encounter"] for s in advise(home)["stuck"]] == ["stage:2050025"]


def test_stuck_priority_is_the_matching_goal_and_priority_rows_come_first(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, ("Farm Dragon 25 for gear", "open", None, None), TWO_GOALS[1])
    add_battles(home, ("stage:10012005", "loss", "2026-12-26T10:00:00+00:00", 10012005),
                ("stage:10012005", "loss", "2026-12-27T10:00:00+00:00", 10012005),
                ("stage:6022010", "loss", "2026-12-20T10:00:00+00:00", 6022010),
                ("stage:6022010", "loss", "2026-12-21T10:00:00+00:00", 6022010),
                ("stage:2050025", "loss", "2026-12-22T10:00:00+00:00", 2050025),
                ("stage:2050025", "loss", "2026-12-23T10:00:00+00:00", 2050025))
    stuck = advise(home)["stuck"]
    assert [(s["encounter"], s["priority"]) for s in stuck] == [
        ("stage:2050025", 0), ("stage:6022010", 1), ("stage:10012005", None)]
    assert stuck[0]["place"] == "Dragon"
    assert stuck[2]["stage"]["label"] == "Cursed City District 1 Hard stage 5"
    assert stuck[2]["stage"]["internal_name"] == "CursedCityDistrict1 Hard 5"


@pytest.mark.parametrize("encounter, stage_id", [
    ("arena:live", None), ("arena:tag", None), ("arena:classic", None), ("stage:3019002", 3019002)])
def test_arena_losses_are_never_stuck(tmp_path, encounter, stage_id):
    home = make_home(tmp_path)
    add_battles(home, (encounter, "loss", "2026-12-20T10:00:00+00:00", stage_id),
                (encounter, "loss", "2026-12-21T10:00:00+00:00", stage_id))
    assert advise(home)["stuck"] == []


def test_unprioritised_stuck_rows_are_latest_first(tmp_path):
    home = make_home(tmp_path)
    add_battles(home, ("chimera:brutal", "loss", "2026-12-20T10:00:00+00:00"),
                ("chimera:brutal", "loss", "2026-12-21T10:00:00+00:00"),
                ("hydra:hard", "loss", "2026-12-24T10:00:00+00:00"),
                ("hydra:hard", "loss", "2026-12-25T10:00:00+00:00"))
    assert [s["encounter"] for s in advise(home)["stuck"]] == ["hydra:hard", "chimera:brutal"]


@pytest.mark.parametrize("encounter, stage_id, place", [
    ("hydra:hard", None, "Hydra"),
    ("general:clan_boss", None, "Clan Boss"), ("chimera:brutal", None, "Chimera"), ("stage:999", 999, None),
    ("general:hydra", None, "Hydra"), ("stage:10012005", 10012005, "Cursed City"),
])
def test_stuck_places_come_from_the_stage_or_the_encounter_key(tmp_path, encounter, stage_id, place):
    home = make_home(tmp_path)
    add_battles(home, (encounter, "loss", "2026-12-20T10:00:00+00:00", stage_id),
                (encounter, "loss", "2026-12-21T10:00:00+00:00", stage_id))
    row = advise(home)["stuck"][0]
    assert row["place"] == place
    assert (row["stage"] is None) is (stage_id in (None, 999))


def test_battle_difficulty_names_the_stage_difficulty(tmp_path):
    home = make_home(tmp_path)
    add_battles(home, ("stage:2050025", "loss", "2026-12-20T10:00:00+00:00", 2050025, "hard"),
                ("stage:2050025", "loss", "2026-12-21T10:00:00+00:00", 2050025, "hard"))
    stage = advise(home)["stuck"][0]["stage"]
    assert stage["difficulty"] == "hard" and stage["label"] == "Dragons Lair Hard stage 25"
    assert stage["internal_name"] == "Dragons Lair hard 25" and stage["region"] == "Dragons Lair"


@pytest.mark.parametrize("name, readable", [
    ("FoggyForest", "Foggy Forest"), ("CursedCityDistrict1", "Cursed City District 1"),
    ("Dragons Lair", "Dragons Lair"), ("DoomTower2", "Doom Tower 2"), ("Region12", "Region 12"),
    (None, None), ("", None)])
def test_readable_region_names(name, readable):
    assert trogly_books._readable(name) == readable


def test_stage_without_a_difficulty_has_none(tmp_path):
    home = make_home(tmp_path)
    add_battles(home, ("stage:10050001", "loss", "2026-12-20T10:00:00+00:00", 10050001),
                ("stage:10050001", "loss", "2026-12-21T10:00:00+00:00", 10050001))
    stage = advise(home)["stuck"][0]["stage"]
    assert stage["difficulty"] is None and stage["label"] == "Cursed City Main Boss stage 1"
    assert stage["internal_name"] == "CursedCityMainBoss 1"


def test_malformed_regions_are_skipped(tmp_path):
    home = make_home(tmp_path)
    path = home / "data" / "knowledge" / "knowledge.json"
    knowledge = json.loads(path.read_text(encoding="utf-8"))
    knowledge["regions"] += ["x", {"code": "Bad", "difficulties": {"Hard": [{"id": "7"}, 5, {"number": 3}]}},
                             {"code": "Bad2", "difficulties": []}]
    path.write_text(json.dumps(knowledge), encoding="utf-8")
    add_battles(home, ("stage:2050025", "loss", "2026-12-20T10:00:00+00:00", 2050025),
                ("stage:2050025", "loss", "2026-12-21T10:00:00+00:00", 2050025))
    assert advise(home)["stuck"][0]["place"] == "Dragon"


# Focus


def focus(home, *champions, **kwargs):
    return advise(home, focus_champions=list(champions), **kwargs)


def test_focus_rows_rank_affordable_first_then_fewest_investments(tmp_path):
    rows = focus(make_home(tmp_path), "fodder", "Bladesworn", "STORMCALLER")["focus"]
    assert [r["champion"] for r in rows] == ["Fodder", "Bladesworn", "Stormcaller"]
    assert [r["investments"] for r in rows] == [5, 1, 3]
    assert [r["full_books_affordable_now"] for r in rows] == [True, False, False]
    assert rows[0]["reason"] == "rank up 3→6 stars, level 1→60, 2 Epic tomes for full books; you own 2"
    assert rows[1]["reason"] == "4 Epic tomes for full books; you own 2"
    assert rows[2]["reason"] == "rank up 4→6 stars, 2 Legendary tomes for full books; you own 1 (in storage)"


def test_focus_ties_go_to_fewer_tomes(tmp_path):
    state = fixture_state()
    state["account"]["items"] = {"SkillUpgradeItemEpic": 50, "SkillUpgradeItemMythical": 50}
    rows = focus(make_home(tmp_path, state=state), "Bladesworn", "Sidekick", "Twinform")["focus"]
    # All affordable, one investment (books) each: Twinform 2 tomes, Sidekick 3, Bladesworn 4.
    assert [(r["champion"], r["total_tomes"]) for r in rows] == [("Twinform", 2), ("Sidekick", 3), ("Bladesworn", 4)]
    assert [r["books_affordable_now"] for r in rows] == [2, 3, 4]


def test_focus_row_lists_each_skills_books_and_next_bonuses(tmp_path):
    row = focus(make_home(tmp_path), "Bladesworn")["focus"][0]
    assert {k: row[k] for k in ("champion_id", "rarity", "level", "levels_to_60", "stars", "stars_to_6", "tome",
                                "total_tomes", "tomes_owned", "books_affordable_now", "in_storage")} == {
        "champion_id": "1", "rarity": "Epic", "level": 60, "levels_to_60": 0, "stars": 6, "stars_to_6": 0,
        "tome": "SkillUpgradeItemEpic", "total_tomes": 4, "tomes_owned": 2, "books_affordable_now": 2,
        "in_storage": False}
    assert row["skills"] == [
        {"skill_id": "90101", "skill_name": "Slash", "level": 1, "max_level": 4, "books_left": 3,
         "next_bonuses": ["damage +5%", "damage +5%", "buff/debuff chance +10%"]},
        {"skill_id": "90102", "skill_name": "Whirlwind", "level": 2, "max_level": 3, "books_left": 1,
         "next_bonuses": ["cooldown -1"]},
        {"skill_id": "90103", "skill_name": "Iron Will", "level": 1, "max_level": 1, "books_left": 0,
         "next_bonuses": []},
    ]


def test_focus_shows_awakening_level(tmp_path):
    state = fixture_state()
    state["champions"][0]["awakening_level"] = 3
    assert focus(make_home(tmp_path, state=state), "Bladesworn")["focus"][0]["awakening_level"] == 3


def test_focus_picks_by_id_or_the_best_copy_and_skips_repeats(tmp_path):
    state = fixture_state()
    state["champions"].append({"id": "11", "name": "Fodder", "type_id": 9050, "rarity": 4, "level": 40, "stars": 5,
                               "locked": False, "in_storage": False, "skill_levels": {"90501": 2}})
    state["champions"].append({"id": "12", "name": "Fodder", "type_id": 9050, "rarity": 4, "level": 30, "stars": 5,
                               "locked": False, "in_storage": False, "skill_levels": {"90501": 1}})
    home = make_home(tmp_path, state=state)
    assert [r["champion_id"] for r in focus(home, "Fodder", "fodder ")["focus"]] == ["11"]
    assert [r["champion_id"] for r in focus(home, "5")["focus"]] == ["5"]


def test_focus_notes_unknown_names_and_champions_without_tomes(tmp_path):
    result = focus(make_home(tmp_path), "Nobody", "Grunt")
    assert result["focus"] == []
    assert any("no owned champion named or numbered 'Nobody'" in n for n in result["notes"])
    assert any("Grunt is Common" in n and "not tomes" in n for n in result["notes"])


def test_focus_with_unknown_stock_says_so(tmp_path):
    state = fixture_state()
    del state["account"]["items"]
    row = focus(make_home(tmp_path, state=state), "Fodder")["focus"][0]
    assert (row["tomes_owned"], row["books_affordable_now"], row["full_books_affordable_now"]) == (None, None, None)
    assert row["reason"].endswith("2 Epic tomes for full books; tome stock unknown")


def test_focus_notes_skills_missing_from_knowledge(tmp_path):
    state = fixture_state()
    state["champions"][0]["skill_levels"]["99999"] = 1
    result = focus(make_home(tmp_path, state=state), "Bladesworn")
    assert len(result["focus"][0]["skills"]) == 3
    assert any("1 of Bladesworn's skills are not in the knowledge export" in n for n in result["notes"])


def test_focus_ignores_the_rarity_filter(tmp_path):
    assert [r["champion"] for r in focus(make_home(tmp_path), "Bladesworn", rarity="Rare")["focus"]] == ["Bladesworn"]


def test_focus_on_a_finished_champion(tmp_path):
    state = fixture_state()
    mender = next(c for c in state["champions"] if c["name"] == "Mender")
    mender.update(level=60, stars=6, skill_levels={"90201": 4, "90202": 3})
    row = focus(make_home(tmp_path, state=state), "Mender")["focus"][0]
    assert row["investments"] == 0 and row["full_books_affordable_now"] is True
    assert row["reason"] == "already 6 stars, level 60 and fully booked"


def test_without_focus_there_are_no_focus_rows(tmp_path):
    result = advise(make_home(tmp_path))
    assert result["focus"] == [] and result["focus_priority"] is None


# Focus label against priorities


def test_focus_label_matching_a_goal_says_which(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, *TWO_GOALS)
    tower = advise(home, focus_label="Doom Tower")["focus_priority"]
    assert tower["place"] == "Doom Tower" and tower["goal"]["id"] == 2
    assert tower["note"] == "Doom Tower matches open goal #2: Beat Doom Tower Hard floor 50."
    assert advise(home, focus_label="doomtower")["focus_priority"]["goal"]["id"] == 2  # by place, not by text
    arena = advise(home, focus_label="classic arena")["focus_priority"]
    assert arena["note"].startswith("classic arena matches open goal #1 (the main focus): ")


def test_focus_label_outside_the_goals_ranks_below_priority_work(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, *TWO_GOALS)
    dragon = advise(home, focus_label="Dragon 25")["focus_priority"]
    assert dragon["goal"] is None and dragon["stuck"] == []
    assert dragon["note"] == "Dragon 25 isn't among the open goals, so investing for it ranks below priority work."


def test_focus_label_stuck_but_not_a_goal(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, *TWO_GOALS)
    add_battles(home, ("stage:2050025", "loss", "2026-12-20T10:00:00+00:00", 2050025),
                ("stage:2050025", "loss", "2026-12-21T10:00:00+00:00", 2050025))
    dragon = advise(home, focus_label="Dragon")["focus_priority"]
    assert [s["encounter"] for s in dragon["stuck"]] == ["stage:2050025"]
    assert dragon["note"].endswith("ranks below priority work, though it is stuck (2 recent losses).")


def test_focus_label_without_a_place_matches_goal_text_or_a_stuck_encounter(tmp_path):
    home = make_home(tmp_path)
    add_goals(home, *TWO_GOALS)
    add_battles(home, ("stage:6022010", "loss", "2026-12-20T10:00:00+00:00", 6022010),
                ("stage:6022010", "loss", "2026-12-21T10:00:00+00:00", 6022010))
    hall = advise(home, focus_label="Great Hall")["focus_priority"]
    assert hall["place"] is None and hall["goal"]["id"] == 1
    stage = advise(home, focus_label="stage:6022010")["focus_priority"]
    assert stage["goal"] is None and stage["stuck"][0]["priority"] == 1
    assert stage["note"] == "stage:6022010 matches a stuck encounter tied to open goal #2."


@pytest.mark.parametrize("label", [None, "", "   "])
def test_empty_focus_label_means_no_focus_priority(tmp_path, label):
    assert advise(make_home(tmp_path), focus_label=label)["focus_priority"] is None


# Review round 2


def test_hold_on_a_cvc_only_event_names_its_group_and_the_assumption(tmp_path):
    cvc = {"id": 201, "kind": "cvc", "name": "CvC#151", "start": "2027-01-02T09:00:00Z", "end": "2027-01-05T09:00:00Z",
           "rules": [], "cvc_multipliers": [{"group": "Hero", "multiplier": 2}]}
    timing = advise(make_home(tmp_path, progress=progress_with(cvc)))["timing"]
    assert timing["verdict"] == "hold"
    assert timing["reason"] == ("Nothing live pays for skill-ups; CvC#151 (CvC Hero group x2) starts "
                                "2027-01-02T09:00:00Z. Trogly assumes that group counts skill-ups; the game doesn't "
                                "say so.")


def test_hold_on_a_rule_event_makes_no_cvc_assumption(tmp_path):
    soon = skill_up_event(start="2027-01-02T09:00:00Z", end="2027-01-04T09:00:00Z")
    timing = advise(make_home(tmp_path, progress=progress_with(soon)))["timing"]
    assert timing["verdict"] == "hold" and "assumes" not in timing["reason"]


def test_undated_ended_event_from_a_fresh_read_does_not_count(tmp_path):
    ended = skill_up_event(start=None, end=None, status="ended")
    timing = advise(make_home(tmp_path, progress=progress_with(ended)))["timing"]
    assert timing["verdict"] == "no_event" and timing["events"] == []


@pytest.mark.parametrize("status, verdict", [("running", "spend_now"), ("upcoming", "hold")])
def test_unnamed_events_get_a_placeholder_name(tmp_path, status, verdict):
    event = skill_up_event(name=None, start=None, end=None, status=status)
    timing = advise(make_home(tmp_path, progress=progress_with(event)))["timing"]
    assert timing["verdict"] == verdict
    assert timing["events"][0]["name"] == "an unnamed event"
    assert "an unnamed event" in timing["reason"] and "None" not in timing["reason"]


def test_progress_fallback_warning_says_event_read_without_double_stops(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home")
    fake_run(monkeypatch, stdout='{"error": "RAID is not running."}', returncode=1)
    warning = trogly_books.read_fresh_progress(agent_file(tmp_path), home)[0]
    assert warning == "Could not read the game now (RAID is not running). Using the last saved event read."


def test_error_text_drops_trailing_stops():
    assert trogly_books.error_text(TroglyError("Agent missing.")) == "Agent missing"
    assert trogly_books.error_text(OSError("no")) == "no"


def test_non_number_levels_stars_and_tome_counts_are_coerced(tmp_path):
    state = fixture_state()
    state["account"]["items"] = {"SkillUpgradeItemEpic": "lots", "SkillUpgradeItemRare": 3.0}
    blade = state["champions"][0]
    blade.update(level="60", stars="6", skill_levels={"90101": "x", "90102": "2", "90103": None})
    state["champions"][1].update(level="lots", stars=None)  # Mender
    result = advise(make_home(tmp_path, state=state), focus_champions=["Bladesworn", "Mender"])
    assert result["stock"]["Epic"] == 0 and result["stock"]["Rare"] == 3
    slash = rec(result, "Bladesworn", "90101")
    assert (slash["level"], slash["champion_level"], slash["stars"]) == (1, 60, 6)
    assert "level 60" in slash["reason"] and "6 stars" in slash["reason"]
    assert rec(result, "Bladesworn", "90102", ["recommendations"])["level"] == 2
    rows = {r["champion"]: r for r in result["focus"]}
    assert (rows["Bladesworn"]["level"], rows["Bladesworn"]["stars"], rows["Bladesworn"]["total_tomes"]) == (60, 6, 4)
    assert [s["level"] for s in rows["Bladesworn"]["skills"]] == [1, 2, 1]
    assert (rows["Mender"]["level"], rows["Mender"]["stars"]) == (0, 0)


@pytest.mark.parametrize("value, whole", [
    (3, 3), (2.9, 2), ("3", 3), (" 4 ", 4), ("5.0", 5), ("x", 0), ("nan", 0), ("inf", 0), (float("inf"), 0),
    (True, 0), (None, 0), ([3], 0)])
def test_whole_numbers_from_the_state_file(value, whole):
    assert trogly_books._whole(value) == whole


@pytest.mark.parametrize("value, level", [("3", 3), (0, 1), (-2, 1), ("x", 1), (None, 1), (4, 4)])
def test_skill_levels_are_at_least_one(value, level):
    assert trogly_books._skill_level(value) == level


def test_considered_counts_use_or_a_locked_max_level_champion():
    used, unused = {"teams": 1, "battles": 0}, {"teams": 0, "battles": 0}
    assert trogly_books._considered({"locked": False, "level": 1}, used)
    assert trogly_books._considered({"locked": False, "level": 1}, {"teams": 0, "battles": 2})
    assert trogly_books._considered({"locked": True, "level": 60}, unused)
    assert not trogly_books._considered({"locked": True, "level": 59}, unused)
    assert not trogly_books._considered({"locked": False, "level": 60}, unused)


def test_focus_totals_add_up_the_set_and_note_what_stock_cannot_cover(tmp_path):
    result = focus(make_home(tmp_path), "Fodder", "Bladesworn", "Sidekick", "Mender")
    assert result["focus_totals"] == {"Epic": {"needed": 9, "owned": 2}, "Rare": {"needed": 1, "owned": 4}}
    assert "Focus set: booking all of them fully takes 9 Epic tomes; you own 2." in result["notes"]
    assert not any("Rare tomes" in n for n in result["notes"])
    exact = focus(make_home(tmp_path / "exact"), "Fodder")  # 2 Epic tomes needed, 2 owned
    assert exact["focus_totals"] == {"Epic": {"needed": 2, "owned": 2}}
    assert not any(n.startswith("Focus set") for n in exact["notes"])


def test_focus_totals_with_unknown_stock_add_no_note(tmp_path):
    state = fixture_state()
    del state["account"]["items"]
    result = focus(make_home(tmp_path, state=state), "Fodder", "Bladesworn")
    assert result["focus_totals"] == {"Epic": {"needed": 6, "owned": None}}
    assert not any(n.startswith("Focus set") for n in result["notes"])


def test_without_focus_there_are_no_focus_totals(tmp_path):
    assert advise(make_home(tmp_path))["focus_totals"] == {}


def test_rows_for_a_champion_owned_twice_say_which_copy(tmp_path):
    state = fixture_state()
    state["champions"].append({"id": "11", "name": "Fodder", "type_id": 9050, "rarity": 4, "level": 40, "stars": 5,
                               "locked": False, "in_storage": False, "skill_levels": {"90501": 2}})
    result = focus(make_home(tmp_path, state=state), "Fodder")
    copies = {r["champion_id"]: r["copy"] for r in result["later"] if r["champion"] == "Fodder"}
    assert copies == {"11": "copy 1 of 2, id 11, level 40, 5 stars", "5": "copy 2 of 2, id 5, level 1, 3 stars"}
    assert result["focus"][0]["copy"] == "copy 1 of 2, id 11, level 40, 5 stars"
    assert rec(result, "Mender", "90201")["copy"] is None



def test_equal_copies_order_by_numeric_id_in_hints_and_focus(tmp_path):
    state = fixture_state()
    twin = {"name": "Twinling", "type_id": 9050, "rarity": 4, "level": 1, "stars": 4, "locked": False,
            "in_storage": False, "skill_levels": {"90501": 1}}
    state["champions"] += [{**twin, "id": "19219"}, {**twin, "id": "9"}]
    result = focus(make_home(tmp_path, state=state), "Twinling")
    hints = {r["champion_id"]: r["copy"] for r in result["later"] if r["champion"] == "Twinling"}
    assert hints == {"9": "copy 1 of 2, id 9, level 1, 4 stars", "19219": "copy 2 of 2, id 19219, level 1, 4 stars"}
    assert result["focus"][0]["champion_id"] == "9"


def test_copy_order_puts_non_numeric_ids_after_numeric_ones():
    copies = [{"id": "b", "stars": 4, "level": 1}, {"id": "10", "stars": 4, "level": 1},
              {"id": "a", "stars": 4, "level": 1}, {"id": "2", "stars": 4, "level": 1}]
    assert [c["id"] for c in sorted(copies, key=trogly_books._copy_order)] == ["2", "10", "a", "b"]


def test_nameless_champions_get_no_copy_hint(tmp_path):
    state = fixture_state()
    sidekick = next(c for c in state["champions"] if c["name"] == "Sidekick")
    state["champions"] += [{**sidekick, "id": "20", "name": None}, {**sidekick, "id": "21", "name": ""}]
    result = advise(make_home(tmp_path, state=state))
    nameless = [r for r in result["recommendations"] if r["champion_id"] in ("20", "21")]
    assert len(nameless) == 2 and [r["copy"] for r in nameless] == [None, None]


def test_set_affordable_judges_the_whole_focus_set_per_rarity(tmp_path):
    home = make_home(tmp_path)
    # Epic stock 2: Fodder alone (2 tomes) fits, but not with Bladesworn (4 more). Rare stock 4: Mender (1) fits.
    rows = {r["champion"]: r for r in focus(home, "Fodder", "Bladesworn", "Mender")["focus"]}
    assert rows["Fodder"]["full_books_affordable_now"] is True and rows["Fodder"]["set_affordable"] is False
    assert rows["Bladesworn"]["set_affordable"] is False
    assert rows["Mender"]["set_affordable"] is True
    assert focus(home, "Fodder")["focus"][0]["set_affordable"] is True


def test_set_affordable_is_unknown_without_stock(tmp_path):
    state = fixture_state()
    del state["account"]["items"]
    assert focus(make_home(tmp_path, state=state), "Fodder")["focus"][0]["set_affordable"] is None



def test_tome_counts_stored_as_numeric_strings_are_read(tmp_path):
    state = fixture_state()
    state["account"]["items"] = {"SkillUpgradeItemEpic": "5", "SkillUpgradeItemRare": " 7 "}
    assert advise(make_home(tmp_path, state=state))["stock"] == {"Rare": 7, "Epic": 5, "Legendary": 0, "Mythical": 0}


def test_more_stars_beat_a_higher_level_for_copy_one_and_focus(tmp_path):
    state = fixture_state()
    twin = {"name": "Twinling", "type_id": 9050, "rarity": 4, "locked": False, "in_storage": False,
            "skill_levels": {"90501": 1}}
    state["champions"] += [{**twin, "id": "30", "level": 60, "stars": 5}, {**twin, "id": "31", "level": 50, "stars": 6}]
    result = focus(make_home(tmp_path, state=state), "Twinling")
    hints = {r["champion_id"]: r["copy"] for r in result["later"] if r["champion"] == "Twinling"}
    assert hints == {"31": "copy 1 of 2, id 31, level 50, 6 stars", "30": "copy 2 of 2, id 30, level 60, 5 stars"}
    assert result["focus"][0]["champion_id"] == "31"


def test_copy_order_treats_non_ascii_digits_as_text():
    copies = [{"id": "\u0663", "stars": 4, "level": 1}, {"id": "12", "stars": 4, "level": 1}]  # Arabic-Indic 3
    assert [c["id"] for c in sorted(copies, key=trogly_books._copy_order)] == ["12", "\u0663"]
