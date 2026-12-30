import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trogly_clan  # noqa: E402
from trogly_db import Ledger  # noqa: E402
from trogly_state import AccountState, TroglyError  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "clan_progress.json"
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)

# Quests in the fixture
CB_EASY_TAKEN = 7361009
CB_NORMAL = 7361010
CHIMERA_NORMAL = 7361033
RANK_UP_RARE = 7361026
SKILL_UP_RARE = 7361025
SPIDER_DROPS = 7361021
DRAGON_DROPS = 7361020
ARENA_SPEED = 7361002
SELL_SILVER = 7361028
FORGE_RARE = 7361013
HYDRA_LEVEL_60 = 7362040
FIRE_GOLEM_200 = 7362020
COLLECT_EPIC = 7362033
BANNER_UPGRADE = 7362011
TAG_ARENA_SPEED_100 = 7362008
TAG_ARENA_ATTACK_100 = 7362006
RANK_UP_DEMONSPAWN = 7362036
CHIMERA_RAM_HARD = 7362046
SUMMON_MYSTERY = 7363036
TAG_ARENA_ATTACK_200 = 7363003
ICE_GOLEM_BLOCK_REVIVE = 7363028
SILVER_HARD_TAKEN = 7363039
DRAGON_BARBARIANS = 7363020
SPIDER_ONE_TIME = 7363034
RANK_UP_LEGENDARY = 7363038
SOLO_TOURNAMENT = 7363040

SPIDER, FIRE, ICE, DRAGON = 209, 208, 207, 206
TEAM_SLOTS = 5


def stage_id(region, number):
    return region * 10000 + 9000 + number


def region(code, region_number, area="Dungeon", name=None):
    stages = [{"id": stage_id(region_number, n), "number": n, "champion_slots": TEAM_SLOTS, "has_boss": True,
               "enemies": []} for n in range(1, 26)]
    return {"code": code, "name": name or code, "area": area, "difficulties": {"None": stages}}


CLAN_BOSS_LEVELS = (60, 90, 120, 150, 185, 250)


def clan_boss_region(levels=CLAN_BOSS_LEVELS):
    """As the real export has it: four stages per level, and the Demon Lord is not flagged is_boss."""
    stages = []
    for tier, level in enumerate(levels):
        for affinity in range(4):
            number = tier * 4 + affinity + 1
            stages.append({"id": 4019000 + number, "number": number, "champion_slots": TEAM_SLOTS, "has_boss": True,
                           "enemies": [{"wave": 1, "name": "Demon Lord", "level": level, "is_boss": False}]})
    return {"code": "AllianceBoss", "area": "AllianceBoss", "difficulties": {"None": stages}}


UNM_STAGE, EASY_STAGE = 4019022, 4019001


def knowledge(clan_boss=None):
    return {
        "exported_at": "2026-12-29T00:00:00Z",
        "champion_types": [
            {"type_id": 100, "name": "Speedster", "faction": "Barbarians", "skill_ids": [1001, 1002]},
            {"type_id": 200, "name": "Wall", "faction": "Demonspawn", "skill_ids": [2001]},
            {"type_id": 300, "name": "Food", "faction": "Dwarves", "skill_ids": [3001]},
        ],
        "skills": {
            "1001": {"level_bonuses": [{}, {}], "effects": [{"kind": "ApplyBuff",
                                                             "statuses": [{"name": "IncreaseSpeed30"}]}]},
            "1002": {"level_bonuses": [{}, {}, {}], "effects": []},
            "2001": {"level_bonuses": [], "effects": [{"kind": "ApplyBuff",
                                                       "statuses": [{"name": "IncreaseDefence30"},
                                                                    {"name": "IncreaseAttack25"}]}]},
            "3001": {"level_bonuses": [], "effects": [{"kind": "ApplyOrProlongDebuff",
                                                       "statuses": [{"name": "Poison5"}]}]},
        },
        "status_effects": {"IncreaseSpeed30": {}, "IncreaseDefence30": {}, "IncreaseAttack25": {}, "BlockRevive": {},
                           "Poison5": {}},
        "alliance_bosses": {"hydra_slots": 6},
        "regions": [
            region("SpiderCave", SPIDER), region("FireGolemCave", FIRE, name="Fire Golem Cave"),
            region("IceGolemCave", ICE),
            region("DragonsLair", DRAGON),
            {"code": "Arena", "area": "Arena", "difficulties": {"None": [{"id": 3019001, "number": 1, "enemies": []}]}},
            clan_boss or clan_boss_region(),
        ],
    }


KNOWLEDGE = knowledge()


def champion(champion_id, type_id, rarity, stars, level=60, skill_levels=None, locked=False):
    return {"id": str(champion_id), "name": {100: "Speedster", 200: "Wall", 300: "Food"}.get(type_id, "Stranger"),
            "type_id": type_id, "rarity": rarity, "stars": stars, "level": level, "locked": locked,
            "skill_levels": skill_levels or {}, "equipped_artifact_ids": {}}


def default_roster():
    return [
        champion(1, 100, 3, 4, skill_levels={"1001": 1, "1002": 2}),  # 2 + 2 levels left
        champion(2, 100, 3, 4, skill_levels={"1001": 3, "1002": 1}),  # 0 + 3 levels left
        champion(3, 100, 3, 4, skill_levels={"1001": 3, "1002": 4}),  # fully skilled
        champion(4, 200, 5, 5),
        champion(5, 200, 5, 6),
        champion(6, 300, 2, 2),
    ]


def account(champions=None, level=50, shards=None, resources=None, artifacts=None):
    raw = {
        "last_updated": "2026-12-29T23:00:00Z",
        "account": {"level": level,
                    "resources": resources if resources is not None else {
                        "Energy": 500, "Silver": 2_000_000.5, "Token": 10, "Arena3x3Token": 10,
                        "AllianceBossKey": 2, "Forge_SoulstoneRare": 5},
                    "shards": shards if shards is not None else {"Mystery": 30}},
        "champions": champions if champions is not None else default_roster(),
        "artifacts": artifacts if artifacts is not None else [
            {"id": "a1", "slot": "Banner", "set_name": "Speed", "rank": 4, "level": 8},
            {"id": "a2", "slot": "Banner", "set_name": "Speed", "rank": 5, "level": 12},
            {"id": "a3", "slot": "Banner", "set_name": "Speed", "rank": 6, "level": 0},
            {"id": "a4", "slot": "Weapon", "set_name": "Speed", "rank": 6, "level": 0},
        ],
    }
    return AccountState(raw, Path("state.json"))


def battle(encounter, stage=None, result="win", days_ago=1, boss_turns=None, source="journal", difficulty=None):
    return {"id": 0, "started_at": (NOW - timedelta(days=days_ago)).isoformat(), "encounter": encounter,
            "stage_id": stage, "difficulty": difficulty, "result": result, "source": source, "boss_turns": boss_turns}


def progress():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def run(prog=None, state=None, battles=(), knowledge=KNOWLEDGE, difficulties=None):
    return trogly_clan.plan(prog if prog is not None else progress(), state or account(), list(battles), knowledge,
                            now=NOW, difficulties=difficulties)


def every_row(result):
    return {row["prototype_id"]: row for row in result["recommended"] + result["runners_up"]}


def full_ranking(monkeypatch, **kwargs):
    """The single-quest order: with no slots left nothing is picked as a set, so runners_up holds every quest."""
    monkeypatch.setattr(trogly_clan, "RUNNERS_UP", 100)
    prog = kwargs.pop("prog", None) or progress()
    if isinstance(prog.get("clan"), dict) and isinstance(prog["clan"].get("taken_this_week"), list):
        prog["clan"]["weekly_limit"] = len(prog["clan"]["taken_this_week"])
    result = run(prog=prog, **kwargs)
    return result, [row["prototype_id"] for row in result["recommended"] + result["runners_up"]], every_row(result)


def excluded(result):
    return {row["prototype_id"]: row["why"] for row in result["excluded"]}


def verdict(monkeypatch, quest_id, **kwargs):
    result, _, rows = full_ranking(monkeypatch, **kwargs)
    if quest_id in rows:
        return rows[quest_id]["feasibility"]
    return {"verdict": "excluded", "evidence": excluded(result)[quest_id]}


def recent(encounter, stage=None, count=3, **kwargs):
    return [battle(encounter, stage, days_ago=day + 1, **kwargs) for day in range(count)]


# Exclusions


def test_quest_not_available_is_excluded():
    assert excluded(run())[CB_EASY_TAKEN] == ["state is taken, not available"]


def test_quest_taken_this_week_is_excluded_even_when_available():
    prog = progress()
    prog["clan"]["taken_this_week"] = [ARENA_SPEED]
    assert excluded(run(prog))[ARENA_SPEED] == ["already taken this week"]


def test_disallowed_difficulty_is_excluded():
    prog = progress()
    prog["clan"]["allowed_difficulties"] = ["Basic", "Normal"]
    result = run(prog)
    assert "Hard quests are not allowed for you (Basic, Normal)" in excluded(result)[ICE_GOLEM_BLOCK_REVIVE]
    assert all(row["difficulty"] != "Hard" for row in result["recommended"] + result["runners_up"])


def test_quest_above_account_level_is_excluded_and_missing_level_is_no_gate(monkeypatch):
    result, _, rows = full_ranking(monkeypatch, state=account(level=30))
    assert "needs account level 33, you are 30" in excluded(result)[CHIMERA_NORMAL]
    assert CB_NORMAL in rows  # no required_level in the read: not gated


def test_infeasible_quest_is_excluded_with_evidence():
    roster = [champion(4, 200, 5, 5), champion(6, 300, 2, 2)]  # nobody places Increase SPD
    why = excluded(run(state=account(roster)))[ARENA_SPEED]
    assert why == ["not feasible: no owned champion has a skill that places IncreaseSpeed"]


# Weekly limit and the clan block


def test_recommends_weekly_limit_minus_taken():
    prog = progress()
    prog["clan"].update(weekly_limit=3, taken_this_week=[SILVER_HARD_TAKEN])
    result = run(prog)
    assert result["weekly"]["slots_left"] == 2
    assert len(result["recommended"]) == 2


def test_no_recommendation_when_week_is_used_up():
    prog = progress()
    prog["clan"].update(weekly_limit=1, taken_this_week=[SILVER_HARD_TAKEN])
    result = run(prog)
    assert result["recommended"] == []
    assert result["runners_up"]
    assert any("taken all your clan quests" in note for note in result["notes"])


def test_without_clan_block_slots_are_unknown_and_mine_is_not_used(monkeypatch):
    prog = progress()
    del prog["clan"]
    for quest in prog["clan_quests"]:
        quest["mine"] = quest["prototype_id"] == ARENA_SPEED
    result, _, rows = full_ranking(monkeypatch, prog=prog)
    weekly = result["weekly"]
    assert weekly["limit"] is None and weekly["limit_assumed"] is True
    assert weekly["taken_this_week"] is None and weekly["slots_left"] is None
    assert weekly["recommended_are"] == "best picks if you still have slots (slots unknown)"
    monkeypatch.setattr(trogly_clan, "RUNNERS_UP", 5)
    assert len(run(prog)["recommended"]) == 3
    assert ARENA_SPEED in rows  # marked mine, but that says nothing about this week
    assert any("update the Trogly Agent" in note for note in result["notes"])


def test_unknown_limit_with_known_taken_still_recommends_three_and_excludes_taken():
    prog = progress()
    del prog["clan"]["weekly_limit"]
    prog["clan"]["taken_this_week"] = [ARENA_SPEED, RANK_UP_RARE]
    result = run(prog)
    assert len(result["recommended"]) == 3
    assert result["weekly"]["slots_left"] is None
    assert excluded(result)[ARENA_SPEED] == ["already taken this week"]
    assert any("doesn't have the weekly limit" in note for note in result["notes"])


def test_clan_error_is_reported_and_limits_are_unknown():
    prog = progress()
    del prog["clan"]
    prog["clan_error"] = "clan screen not loaded"
    result = run(prog)
    assert result["weekly"]["slots_left"] is None and result["weekly"]["allowed_difficulties"] is None
    assert any("clan screen not loaded" in note and "unknown" in note for note in result["notes"])


def test_clan_goal_progress_is_shown():
    goal = run()["weekly"]["clan_goal"]
    assert goal["completed_quests"] == 18 and goal["quests_needed"] == 30 and goal["quests_left"] == 12


def test_empty_pool_gets_its_own_note_not_the_older_agent_one():
    prog = progress()
    prog["clan_quests"] = []
    notes = run(prog)["notes"]
    assert any("pool is empty" in note for note in notes)
    assert not any("older Agent" in note for note in notes)


def test_read_from_before_the_pool_refresh_is_flagged():
    prog = progress()
    prog["clan_quests_refresh"] = "2026-12-29T08:00:00Z"
    assert any("from before the pool refreshed" in note for note in run(prog)["notes"])
    assert not any("from before the pool refreshed" in note for note in run()["notes"])


def test_every_eligible_quest_is_listed_once():
    result = run()
    ids = ([row["prototype_id"] for row in result["recommended"] + result["runners_up"]]
           + [row["prototype_id"] for row in result["others"]])
    assert len(ids) == len(set(ids)) == result["eligible_count"]
    assert result["others"] and set(result["others"][0]) >= {"prototype_id", "name", "difficulty", "reward",
                                                             "feasibility", "cost"}
    assert len(ids) + len(result["excluded"]) == len(progress()["clan_quests"])


# Rewards


def test_missing_rewards_fall_back_to_cost_only(monkeypatch):
    prog = progress()
    for quest in prog["clan_quests"]:
        quest.pop("reward", None)
    result, _, rows = full_ranking(monkeypatch, prog=prog)
    assert any("ranked by cost only" in note for note in result["notes"])
    assert {row["reward_value"] for row in rows.values()} == {1.0}
    assert "; reward unknown" in rows[ARENA_SPEED]["reason"]


def test_flat_rewards_per_difficulty_are_called_out():
    flat = [note for note in run()["notes"] if note.startswith("Every quest of a difficulty pays the same")]
    assert flat and "Basic: AllianceCoin 100" in flat[0] and "Hard: AllianceCoin 350" in flat[0]


def test_bigger_reward_wins_when_feasibility_and_cost_class_match(monkeypatch):
    _, order, rows = full_ranking(monkeypatch)
    assert rows[RANK_UP_LEGENDARY]["feasibility"]["verdict"] == rows[RANK_UP_RARE]["feasibility"]["verdict"]
    assert rows[RANK_UP_LEGENDARY]["cost_class"] == rows[RANK_UP_RARE]["cost_class"] == 2
    assert order.index(RANK_UP_LEGENDARY) < order.index(RANK_UP_RARE)  # Hard pays more than Basic
    prog = progress()
    for quest in prog["clan_quests"]:
        if quest["prototype_id"] == RANK_UP_RARE:
            quest["reward"] = {"resources": {"AllianceCoin": 5000}}
    result, order, _ = full_ranking(monkeypatch, prog=prog)
    assert not any("pays the same" in note for note in result["notes"])
    assert order.index(RANK_UP_RARE) < order.index(RANK_UP_LEGENDARY)


def test_quest_without_reward_ranks_after_rewarded_ones_of_its_class(monkeypatch):
    prog = progress()
    for quest in prog["clan_quests"]:
        if quest["prototype_id"] == RANK_UP_LEGENDARY:
            del quest["reward"]
    _, order, rows = full_ranking(monkeypatch, prog=prog)
    assert rows[RANK_UP_LEGENDARY]["reward_value"] is None
    same = [pid for pid in order if rows[pid]["feasibility"]["verdict"] == "likely" and rows[pid]["cost_class"] == 2]
    assert len(same) > 1 and same[-1] == RANK_UP_LEGENDARY


# Cost class (Trogly heuristic)


def test_cost_class_follows_what_the_quest_uses_up(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    assert (rows[ARENA_SPEED]["cost_class"], rows[ARENA_SPEED]["cost_class_label"]) == (0, "rides_on_routine_play")
    assert (rows[TAG_ARENA_ATTACK_100]["cost_class"], rows[TAG_ARENA_ATTACK_100]["cost_class_label"]) == (
        1, "extra_battles")
    for quest_id in (BANNER_UPGRADE, RANK_UP_RARE, SKILL_UP_RARE, SUMMON_MYSTERY, FORGE_RARE, SELL_SILVER):
        assert (rows[quest_id]["cost_class"], rows[quest_id]["cost_class_label"]) == (2, "spends_stock"), quest_id
    assert (rows[SOLO_TOURNAMENT]["cost_class"], rows[SOLO_TOURNAMENT]["cost_class_label"]) == (3, "unknown")
    assert "Silver" in rows[BANNER_UPGRADE]["cost_class_why"]
    assert "battles only (Tag Arena tokens)" in rows[TAG_ARENA_ATTACK_100]["cost_class_why"]
    assert "cost class (Trogly heuristic): spends_stock" in rows[BANNER_UPGRADE]["reason"]


def test_same_battles_without_routine_play_are_extra_battles(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=recent("stage", stage_id(SPIDER, 3)))
    assert rows[ARENA_SPEED]["cost_class_label"] == "extra_battles"


def test_cost_class_outranks_difficulty_reward_at_equal_feasibility(monkeypatch):
    _, order, rows = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    routine, extra, stock = ARENA_SPEED, TAG_ARENA_ATTACK_200, RANK_UP_LEGENDARY
    assert {rows[q]["feasibility"]["verdict"] for q in (routine, extra, stock)} == {"likely"}
    assert (rows[routine]["difficulty"], rows[extra]["difficulty"], rows[stock]["difficulty"]) == (
        "Basic", "Hard", "Hard")
    assert order.index(routine) < order.index(extra) < order.index(stock)


def test_likely_routine_quest_beats_yes_quest_that_spends_stock(monkeypatch):
    _, order, rows = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    assert (rows[ARENA_SPEED]["feasibility"]["verdict"], rows[ARENA_SPEED]["cost_class"]) == ("likely", 0)
    assert (rows[BANNER_UPGRADE]["feasibility"]["verdict"], rows[BANNER_UPGRADE]["cost_class"]) == ("yes", 2)
    assert order.index(ARENA_SPEED) < order.index(BANNER_UPGRADE)


def test_yes_before_likely_in_the_same_class_and_reward(monkeypatch):
    prog = progress()
    for quest in prog["clan_quests"]:
        if quest["prototype_id"] == RANK_UP_DEMONSPAWN:
            quest["progress"][0]["required"] = 1  # the smaller goal, so only the verdict puts the banner first
    _, order, rows = full_ranking(monkeypatch, prog=prog)
    yes, likely = rows[BANNER_UPGRADE], rows[RANK_UP_DEMONSPAWN]
    assert (yes["feasibility"]["verdict"], likely["feasibility"]["verdict"]) == ("yes", "likely")
    assert yes["cost_class"] == likely["cost_class"] and yes["reward_value"] == likely["reward_value"]
    assert yes["goal"]["required"] > likely["goal"]["required"]
    assert order.index(BANNER_UPGRADE) < order.index(RANK_UP_DEMONSPAWN)


def test_unknown_feasibility_stays_below_doable_whatever_its_class(monkeypatch):
    _, order, rows = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    doable = [order.index(q) for q in order if rows[q]["feasibility"]["verdict"] in ("yes", "likely")]
    unknown = [order.index(q) for q in order if rows[q]["feasibility"]["verdict"] == "unknown"]
    assert any(rows[q]["cost_class"] == 1 for q in order if rows[q]["feasibility"]["verdict"] == "unknown")
    assert any(rows[q]["cost_class"] == 2 for q in order if rows[q]["feasibility"]["verdict"] in ("yes", "likely"))
    assert max(doable) < min(unknown)


def test_ranking_states_the_cost_class_order_and_rows_carry_it():
    result = run(battles=recent("stage", 3019001))
    assert "then cost_class (0 rides_on_routine_play, 1 extra_battles, 2 spends_stock, 3 unknown)" in (
        result["ranking"])
    assert "Trogly heuristic" in result["ranking"]
    assert ("runners_up and others follow the single-quest order: feasibility bucket (doable = yes or likely, then "
            "unknown, then unlikely), then bonus_count, then cost_class") in result["ranking"]
    assert "then reward, then yes before likely" in result["ranking"]
    assert result["ranking"].startswith("recommended is a set, not the top of a list")
    assert ("the most doable quests (yes or likely), then the most pairs of its quests that one run surely serves"
            in result["ranking"])
    for row in result["recommended"] + result["runners_up"] + result["others"]:
        assert {"cost_class", "cost_class_label", "cost_class_why"} <= set(row) and row["cost_class_why"]


# Feasibility from the journal


def test_clan_boss_tiers_named_from_enemy_level_even_without_boss_flag(monkeypatch):
    feasibility = verdict(monkeypatch, CB_NORMAL, battles=[battle("general:clan_boss", UNM_STAGE, "finished",
                                                                  boss_turns=25)])
    assert feasibility["verdict"] == "yes"
    assert "survived 25 boss turns at normal or harder" in feasibility["evidence"][0]
    assert "Trogly heuristic" in feasibility["evidence"][0]


def test_clan_boss_survival_unlikely_when_boss_turns_fall_short(monkeypatch):
    feasibility = verdict(monkeypatch, CB_NORMAL, battles=[battle("general:clan_boss", UNM_STAGE, "finished",
                                                                  boss_turns=15)])
    assert feasibility["verdict"] == "unlikely"
    assert "best 15 boss turns" in feasibility["evidence"][0]


def test_clan_boss_fights_below_the_difficulty_do_not_count(monkeypatch):
    easy = battle("general:clan_boss", EASY_STAGE, "finished", boss_turns=40)
    assert verdict(monkeypatch, CB_NORMAL, battles=[easy])["verdict"] == "unknown"


def test_clan_boss_difficulty_stays_unknown_when_tiers_do_not_match_the_ladder(monkeypatch):
    five_tiers = knowledge(clan_boss_region(CLAN_BOSS_LEVELS[:5]))
    fight = battle("general:clan_boss", 4019018, "finished", boss_turns=40)  # top tier of five
    assert verdict(monkeypatch, CB_NORMAL, battles=[fight], knowledge=five_tiers)["verdict"] == "unknown"


def test_chimera_challenges_need_fights_at_the_difficulty(monkeypatch):
    brutal = battle("chimera:brutal", difficulty="brutal", result="finished")
    easy = battle("chimera:easy", difficulty="easy", result="finished")
    assert verdict(monkeypatch, CHIMERA_RAM_HARD, battles=[brutal])["verdict"] == "likely"
    assert verdict(monkeypatch, CHIMERA_RAM_HARD, battles=[easy])["verdict"] == "unlikely"
    assert verdict(monkeypatch, CHIMERA_RAM_HARD, battles=[])["verdict"] == "unknown"


def test_dungeon_stage_won_at_minimum_is_feasible(monkeypatch):
    feasibility = verdict(monkeypatch, FIRE_GOLEM_200, battles=[battle("stage", stage_id(FIRE, 22), days_ago=30)])
    assert feasibility["verdict"] == "yes"
    assert "won FireGolemCave stage 22 (needs 20+)" in feasibility["evidence"][0]


def test_dungeon_stage_below_minimum_is_unlikely(monkeypatch):
    battles = [battle("stage", stage_id(FIRE, 10), days_ago=30)]
    assert verdict(monkeypatch, FIRE_GOLEM_200, battles=battles)["verdict"] == "unlikely"


def test_without_knowledge_stage_checks_are_unknown_and_noted(monkeypatch):
    result, _, rows = full_ranking(monkeypatch, battles=[battle("stage", stage_id(FIRE, 22))], knowledge=None)
    assert rows[FIRE_GOLEM_200]["feasibility"]["verdict"] == "unknown"
    assert any("No knowledge export" in note for note in result["notes"])


def test_placing_all_at_once_caps_at_unknown(monkeypatch):
    feasibility = verdict(monkeypatch, SPIDER_ONE_TIME, battles=[battle("stage", stage_id(SPIDER, 20))])
    assert feasibility["verdict"] == "unknown"
    assert any("all placed at once" in e for e in feasibility["evidence"])


# Feasibility from the roster


def test_faction_quest_needs_owned_champions_of_that_faction(monkeypatch):
    dragon_won = [battle("stage", stage_id(DRAGON, 22), days_ago=30)]
    barbarians = [champion(i, 100, 3, 6) for i in range(TEAM_SLOTS)]
    full = verdict(monkeypatch, DRAGON_BARBARIANS, battles=dragon_won, state=account(barbarians))
    assert full["verdict"] == "likely"
    assert any(f"{TEAM_SLOTS} Barbarians champions, a full team takes {TEAM_SLOTS}" in e for e in full["evidence"])
    few = verdict(monkeypatch, DRAGON_BARBARIANS, battles=dragon_won, state=account(barbarians[:2]))
    assert few["verdict"] == "unknown"
    none = verdict(monkeypatch, DRAGON_BARBARIANS, battles=dragon_won, state=account([champion(9, 200, 5, 6)]))
    assert none["verdict"] == "excluded" and "roster: no Barbarians champions" in none["evidence"][0]


def test_faction_rank_up_needs_a_champion_of_that_faction_one_star_below(monkeypatch):
    assert verdict(monkeypatch, RANK_UP_DEMONSPAWN)["verdict"] == "likely"  # Wall: Epic+ Demonspawn at 5 stars
    other_faction = [champion(1, 100, 5, 5), champion(5, 200, 5, 6)]
    feasibility = verdict(monkeypatch, RANK_UP_DEMONSPAWN, state=account(other_faction))
    assert feasibility["verdict"] == "excluded"
    assert "only 0 Epic+ Demonspawn champions at 5 stars" in feasibility["evidence"][0]


def test_champions_missing_from_the_export_turn_faction_no_into_unknown(monkeypatch):
    stranger = champion(7, 999, 5, 5)  # type not in the knowledge export: faction unknown
    rank_up = verdict(monkeypatch, RANK_UP_DEMONSPAWN, state=account([champion(1, 100, 5, 5), stranger]))
    assert rank_up["verdict"] == "unknown" and "missing from the knowledge export" in rank_up["evidence"][0]
    dragon_won = [battle("stage", stage_id(DRAGON, 22), days_ago=30)]
    roster = account([champion(9, 200, 5, 6), stranger])
    team = verdict(monkeypatch, DRAGON_BARBARIANS, battles=dragon_won, state=roster)
    assert team["verdict"] == "unknown"
    assert any("missing from the knowledge export" in e for e in team["evidence"])


def test_rank_up_needs_enough_champions_one_star_below(monkeypatch):
    assert verdict(monkeypatch, RANK_UP_RARE)["verdict"] == "likely"
    roster = [champion(1, 100, 3, 4), champion(2, 100, 3, 4), champion(5, 200, 5, 6)]
    why = excluded(run(state=account(roster)))[RANK_UP_RARE]
    assert why == ["not feasible: roster: only 2 Rare+ champions at 4 stars, needs 3"]


def test_skill_up_reports_levels_left_but_tomes_unknown(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)
    tomes = rows[SKILL_UP_RARE]["cost"]["items"][0]
    assert tomes["resource"] == "Rare skill tomes" and tomes["amount"] is None
    assert tomes["skill_levels_left"] == 3  # champion 2: 0 + 3 levels left
    assert "tomes per skill level" in tomes["unknown_reason"]


def test_hydra_hero_count_needs_a_full_team_at_level(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, state=account([champion(i, 100, 3, 6) for i in range(6)]))
    assert rows[HYDRA_LEVEL_60]["feasibility"]["verdict"] == "yes"
    assert rows[HYDRA_LEVEL_60]["cost"]["items"][0]["battles"] == 3  # 18 heroes / 6 slots
    why = excluded(run(state=account([champion(i, 100, 3, 6) for i in range(5)])))[HYDRA_LEVEL_60]
    assert why == ["not feasible: roster: 5 champions at level 60+, a Hydra team takes 6"]


def test_upgrade_quest_filters_by_slot_and_rank(monkeypatch):
    evidence = verdict(monkeypatch, BANNER_UPGRADE)["evidence"][0]
    assert evidence == "account: 3 Banner at 4+ stars below level 16 (needs 3)"


def test_buff_placers_are_roster_evidence_capped_at_likely_most_built_first(monkeypatch):
    roster = [champion(1, 100, 3, 3, level=20), champion(2, 100, 3, 6, level=60), champion(6, 300, 2, 2)]
    feasibility = verdict(monkeypatch, ARENA_SPEED, state=account(roster))
    assert feasibility["verdict"] == "likely"
    evidence = feasibility["evidence"][0]
    assert evidence.startswith("roster, not play:")
    assert evidence.index("Speedster (6* L60)") < evidence.index("Speedster (3* L20)")


def test_summon_needs_enough_of_the_named_shard(monkeypatch):
    assert verdict(monkeypatch, SUMMON_MYSTERY)["verdict"] == "likely"  # 30 Mystery shards for 20 summons
    assert verdict(monkeypatch, SUMMON_MYSTERY, state=account(shards={"Mystery": 10}))["verdict"] == "unknown"
    assert verdict(monkeypatch, SUMMON_MYSTERY, state=account(shards={"Ancient": 50}))["verdict"] == "excluded"


def test_collect_is_unknown_even_with_shards(monkeypatch):
    feasibility = verdict(monkeypatch, COLLECT_EPIC, state=account(shards={"Mystery": 500, "Ancient": 50}))
    assert feasibility["verdict"] == "unknown"
    assert "names no shard type" in feasibility["evidence"][0]


def test_forge_needs_materials_of_the_rarity(monkeypatch):
    assert verdict(monkeypatch, FORGE_RARE)["verdict"] == "likely"
    epic_only = account(resources={"Silver": 1000, "Forge_SoulstoneEpic": 9})
    assert verdict(monkeypatch, FORGE_RARE, state=epic_only)["verdict"] == "unknown"


def test_selling_needs_unequipped_artifacts(monkeypatch):
    assert verdict(monkeypatch, SELL_SILVER)["verdict"] == "likely"
    assert verdict(monkeypatch, SELL_SILVER, state=account(artifacts=[]))["verdict"] == "excluded"


# Costs and overlap with daily play


def test_routine_fights_cover_a_known_battle_count(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=recent("general:clan_boss", UNM_STAGE, result="finished",
                                                          boss_turns=30))
    row = rows[CB_NORMAL]
    assert row["overlaps_daily_play"] is True
    assert row["cost"]["marginal"] == 0
    assert row["cost"]["items"][0]["covered_by_daily_play"] is True


def test_overlap_with_unknown_battle_count_keeps_cost_unknown(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    row = rows[ARENA_SPEED]
    assert row["overlaps_daily_play"] is True
    assert row["cost"]["marginal"] is None
    assert "extra cost is unknown" in row["cost"]["items"][0]["note"]


def test_overlap_breaks_ties_between_unknown_costs(monkeypatch):
    _, order, _ = full_ranking(monkeypatch, battles=recent("stage", 3019001))
    # Same reward and feasibility, both unknown cost; the rank-up has the smaller goal but no overlap.
    assert order.index(ARENA_SPEED) < order.index(RANK_UP_RARE)


def test_bigger_goal_of_the_same_kind_never_ranks_above_the_smaller(monkeypatch):
    _, order, rows = full_ranking(monkeypatch, battles=recent("arena:tag"))
    assert rows[TAG_ARENA_ATTACK_200]["reward_value"] > rows[TAG_ARENA_ATTACK_100]["reward_value"]
    assert order.index(TAG_ARENA_ATTACK_100) < order.index(TAG_ARENA_ATTACK_200)


def test_journal_showing_no_fights_there_overrides_the_daily_quest(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=[battle("stage", stage_id(SPIDER, 5), days_ago=1)])
    row = rows[ARENA_SPEED]
    assert row["overlaps_daily_play"] is False
    assert "journal: 0 battles there in the last 7 days" in row["overlap_evidence"]


def test_daily_quest_counts_as_overlap_when_the_journal_has_nothing_recent(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=[])
    row = rows[CB_NORMAL]
    assert row["overlaps_daily_play"] is True
    assert any("Survive for more than 20 turns in a CB battle" in e for e in row["overlap_evidence"])
    assert row["cost"]["marginal"] is None  # can't tell whether the routine covers it


def test_routine_play_too_small_for_the_battle_count_is_not_free(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, battles=recent("stage", stage_id(FIRE, 22)))
    row = rows[FIRE_GOLEM_200]
    assert row["overlaps_daily_play"] is True
    assert row["cost"]["marginal"] is None
    assert row["cost"]["items"][0]["note"] == "about 197 more battles than you fight there in a usual week"


def test_drop_based_times_are_not_a_battle_count(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)
    assert rows[DRAGON_DROPS]["cost"]["items"][0]["battles"] is None
    assert rows[FIRE_GOLEM_200]["cost"]["items"][0]["battles"] == 200


def test_unpriced_cost_is_unknown_with_reason_and_ranks_after_known(monkeypatch):
    _, order, rows = full_ranking(monkeypatch, battles=recent("general:clan_boss", UNM_STAGE, result="finished",
                                                              boss_turns=30))
    energy = rows[SPIDER_DROPS]["cost"]["items"][0]
    assert energy["resource"] == "Energy" and energy["amount"] is None
    assert "Trogly assumes" in energy["unknown_reason"] and "not in the tool data" in energy["unknown_reason"]
    assert rows[SPIDER_DROPS]["cost"]["marginal"] is None
    assert order.index(CB_NORMAL) < order.index(SPIDER_DROPS)


def test_unmapped_place_has_an_unknown_resource_not_energy():
    ctx = trogly_clan._Context(progress(), account(), [], KNOWLEDGE, NOW)
    assert trogly_clan._battle_item(None, None, 90, ctx)["resource"] == "unknown resource"
    assert trogly_clan._battle_item(None, "SpiderCave", 10, ctx)["resource"] == "Energy"


def test_known_amount_with_stock_is_priced_as_share_of_stock():
    ctx = trogly_clan._Context(progress(), account(), [], KNOWLEDGE, NOW)
    item = trogly_clan._item("Silver", "Silver", 500_000, "", ctx)
    cost = trogly_clan._cost([item])
    assert item["share_of_stock"] == pytest.approx(0.25, abs=1e-4)
    assert cost["marginal"] == pytest.approx(0.25, abs=1e-4) and cost["unknown"] == []


def test_goal_with_no_cost_model_is_unknown_not_free():
    cost = trogly_clan._cost([])
    assert cost["marginal"] is None and cost["unknown"]


def test_quest_text_is_preferred_over_the_template_name(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)
    assert rows[BANNER_UPGRADE]["name"] == "Upgrade Banner 4*+ to level 16 3 times"


def test_unfilled_placeholder_caps_feasibility_at_likely(monkeypatch):
    prog = progress()
    for quest in prog["clan_quests"]:
        quest.pop("text", None)  # an older Agent: only the template name with {0}
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert "{0}" in rows[BANNER_UPGRADE]["name"]
    assert rows[BANNER_UPGRADE]["feasibility"]["verdict"] == "likely"
    assert any("{0}" in e for e in rows[BANNER_UPGRADE]["feasibility"]["evidence"])


# Loading


def test_refresh_failure_falls_back_to_saved_read(tmp_path, monkeypatch):
    saved = trogly_clan.progress_path(tmp_path)
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps({"clan_quests": []}), encoding="utf-8")

    def fail(*_):
        raise TroglyError("game closed")

    monkeypatch.setattr(trogly_clan, "_run_read_progress", fail)
    loaded, warnings = trogly_clan.read_progress("agent", refresh=True, home=tmp_path)
    assert loaded == {"clan_quests": []}
    assert warnings and "game closed" in warnings[0]


def test_refresh_failure_without_saved_read_raises(tmp_path, monkeypatch):
    def fail(*_):
        raise TroglyError("game closed")

    monkeypatch.setattr(trogly_clan, "_run_read_progress", fail)
    with pytest.raises(TroglyError, match="game closed"):
        trogly_clan.read_progress("agent", refresh=True, home=tmp_path)


def fake_agent(tmp_path, monkeypatch, stdout, returncode):
    agent = tmp_path / "Trogly.Agent.exe"
    agent.write_text("", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(trogly_clan.subprocess, "run", fake_run)
    return str(agent), calls


def test_agent_error_is_relayed(tmp_path, monkeypatch):
    agent, calls = fake_agent(tmp_path, monkeypatch, json.dumps({"error": "Could not read the game: closed"}), 2)
    with pytest.raises(TroglyError, match="Could not read the game: closed"):
        trogly_clan._run_read_progress(agent, trogly_clan.progress_path(tmp_path), tmp_path)
    assert calls[0][-2] == "--read-progress"


def test_agent_non_zero_exit_without_error_is_an_error(tmp_path, monkeypatch):
    agent, _ = fake_agent(tmp_path, monkeypatch, json.dumps({"written": "x"}), 3)
    with pytest.raises(TroglyError, match="exit code 3"):
        trogly_clan._run_read_progress(agent, trogly_clan.progress_path(tmp_path), tmp_path)


def test_agent_unreadable_output_is_an_error(tmp_path, monkeypatch):
    agent, _ = fake_agent(tmp_path, monkeypatch, "Unhandled exception", 0)
    with pytest.raises(TroglyError, match="couldn't read"):
        trogly_clan._run_read_progress(agent, trogly_clan.progress_path(tmp_path), tmp_path)


def test_progress_without_clan_quests_is_an_error():
    with pytest.raises(TroglyError, match="no clan quests"):
        run({"quests": []})


def test_load_battles_reads_the_enemy_sides_most_turns(tmp_path):
    with Ledger(tmp_path) as ledger:
        connection = ledger.connection
        with connection:
            battle_id = connection.execute(
                "INSERT INTO battles (started_at, encounter, stage_id, result, source, player_team)"
                " VALUES ('2026-12-29T10:00:00+00:00', 'general:clan_boss', 4019022, 'finished', 'journal', 1)"
            ).lastrowid
            for hero_id, team, turns in ((1, 1, 90), (2, 2, 31), (3, 2, 12)):
                connection.execute(
                    "INSERT INTO battle_heroes (battle_id, hero_id, team, turns_taken) VALUES (?, ?, ?, ?)",
                    (battle_id, hero_id, team, turns))
        loaded = trogly_clan.load_battles(connection)
    assert loaded[0]["boss_turns"] == 31
    assert loaded[0]["stage_id"] == 4019022


def test_fixture_has_no_personal_data():
    text = FIXTURE.read_text(encoding="utf-8")
    assert "user_id" not in text and ":\\\\" not in text and "events" not in json.loads(text)


# One run, many goals


REWARDS = {"Basic": 100, "Normal": 200, "Hard": 350}


def clan_quest(quest_id, difficulty, text, kind="battle", required=1, filters=None):
    return {"prototype_id": quest_id, "name": text, "text": text, "difficulty": difficulty, "state": "available",
            "required_level": None, "reward": {"resources": {"AllianceCoin": REWARDS[difficulty]}},
            "progress": [{"kind": kind, "required": required, "collected": 0, "filters": filters}]}


def small_progress(quests, events=(), daily=(), limit=3):
    prog = progress()
    prog["clan_quests"], prog["events"], prog["quests"] = list(quests), list(events), list(daily)
    prog["clan"]["taken_this_week"], prog["clan"]["weekly_limit"] = [], limit
    return prog


def when(days):
    return (NOW + timedelta(days=days)).isoformat().replace("+00:00", "Z")


def event(event_id, kind, name, start_days, end_days, rules=(), cvc=()):
    return {"id": event_id, "kind": kind, "type": None, "name": name, "start": when(start_days),
            "end": when(end_days), "status": "running", "rules": list(rules), "cvc_multipliers": list(cvc)}


def dungeon_turn(region_code, low, high, points=1, mode="Normal"):
    return {"action": "Battle_DungeonTurn", "points": points,
            "when": {"dungeon": {"region": region_code, "stage_min": low, "stage_max": high, "difficulty": mode}}}


def daily(quest_id, name, counter=None, state="in_progress", group="daily", filters=None, kind="periodic"):
    return {"quest_id": quest_id, "prototype_id": quest_id, "group": group, "state": state, "name": name,
            "deadline": when(1), "progress": [{"kind": kind, "required": 5, "collected": 0,
                                               "filters": filters or ({"counts": counter} if counter else None)}]}


FIRE_KILL = clan_quest(9001, "Normal", "Kill Fire golem 20+ 200 times", required=200,
                       filters={"region": "FireGolemCave"})
FIRE_APPLY = clan_quest(9002, "Normal", "Apply 5 debuffs on Fire Golem 5+ and kill him",
                        filters={"region": "FireGolemCave"})
ICE_KILL = clan_quest(9003, "Normal", "Kill Ice golem 20+ 200 times", required=200, filters={"region": "IceGolemCave"})
FIRE_TA = event(501, "tournament", "TA Fire Knight", -1, 1, [dungeon_turn("FireGolemCave", 20, 25)])


def bonus_names(row, source=None):
    return [b["name"] for b in row["bonuses"] if source is None or b["source"] == source]


def test_daily_quest_alone_is_a_bonus_not_routine_play(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)  # no journal: only the daily "Fight on Arena 5 times" sends you there
    assert rows[ARENA_SPEED]["overlaps_daily_play"] is True
    assert rows[ARENA_SPEED]["cost_class_label"] == "extra_battles"
    assert bonus_names(rows[ARENA_SPEED], "daily") == ["Fight on Arena 5 times"]
    assert rows[ARENA_SPEED]["bonus_count"] == 1


def test_completed_daily_quest_is_no_bonus(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)
    assert "Use 50 Energy" not in bonus_names(rows[SPIDER_DROPS])  # completed in the fixture
    prog = progress()
    prog["quests"][3]["state"] = "in_progress"
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert "Use 50 Energy" in bonus_names(rows[SPIDER_DROPS], "daily")


def test_daily_quest_past_its_deadline_is_no_bonus(monkeypatch):
    prog = progress()
    prog["quests"][2]["deadline"] = when(-1)
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert bonus_names(rows[ARENA_SPEED], "daily") == []


def test_artifact_collect_counts_only_for_drop_quests_of_that_rank(monkeypatch):
    collect5 = event(701, "event", "Get Artifacts 5*", -1, 1, [{"action": "Artifact_Collect", "points": 1,
                                                                 "when": {"artifact": {"rank": 5}}}])
    collect4 = event(702, "event", "Get Artifacts 4*", -1, 1, [{"action": "Artifact_Collect", "points": 1,
                                                                 "when": {"artifact": {"rank": 4}}}])
    prog = progress()
    prog["events"] = [collect5, collect4]
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert bonus_names(rows[SPIDER_DROPS], "event") == ["Get Artifacts 5*"]
    assert bonus_names(rows[FIRE_GOLEM_200], "event") == []


def test_two_fire_golem_quests_share_runs_and_another_dungeon_does_not(monkeypatch):
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([FIRE_KILL, FIRE_APPLY, ICE_KILL]))
    assert [b["id"] for b in rows[9001]["bonuses"] if b["source"] == "clan quest"] == [9002]
    assert [b["id"] for b in rows[9003]["bonuses"] if b["source"] == "clan quest"] == []
    assert rows[9001]["bonus_count"] == 0  # other clan quests are listed but not counted as bonuses


def test_running_tournament_matches_and_ended_one_does_not(monkeypatch):
    ended = event(502, "tournament", "TA Fire Knight (last week)", -5, -3, [dungeon_turn("FireGolemCave", 20, 25)])
    low = event(503, "tournament", "TA Fire Knight low stages", -1, 1, [dungeon_turn("FireGolemCave", 1, 3)])
    prog = small_progress([FIRE_KILL, ICE_KILL], events=[FIRE_TA, ended, low])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    tournament = [b for b in rows[9001]["bonuses"] if b["source"] == "tournament"]
    assert [b["name"] for b in tournament] == ["TA Fire Knight"]  # not the ended one, not stages 1-3 against 20+
    assert tournament[0]["start"] == FIRE_TA["start"] and tournament[0]["end"] == FIRE_TA["end"]
    assert "stage_min 20" in tournament[0]["how"]
    assert bonus_names(rows[9003]) == []


def test_tournament_starting_after_the_pool_refresh_does_not_count(monkeypatch):
    prog = small_progress([FIRE_KILL])
    refresh = datetime.fromisoformat(prog["clan_quests_refresh"].replace("Z", "+00:00"))
    later_days = (refresh - NOW).days + 1
    after = event(504, "tournament", "TA after refresh", later_days, later_days + 2,
                  [dungeon_turn("FireGolemCave", 20, 25)])
    before = event(505, "tournament", "TA before refresh", 1, 2, [dungeon_turn("FireGolemCave", 20, 25)])
    prog["events"] = [after, before]
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert bonus_names(rows[9001], "tournament") == ["TA before refresh"]
    assert rows[9001]["bonuses"][0]["status"] == "upcoming"


def test_running_cvc_group_matches_and_unmapped_group_is_listed(monkeypatch):
    cvc = event(601, "cvc", "CvC#1", -1, 1, cvc=[{"group": "FireKnight", "multiplier": 2, "upper_limit": 100},
                                                  {"group": "Hero", "multiplier": 2, "upper_limit": 100}])
    ended = event(602, "cvc", "CvC#0", -4, -2, cvc=[{"group": "IceGolem", "multiplier": 2, "upper_limit": 100}])
    upcoming = event(603, "cvc", "CvC#2", 1, 3, cvc=[{"group": "IceGolem", "multiplier": 2, "upper_limit": 100}])
    result, _, rows = full_ranking(monkeypatch, prog=small_progress([FIRE_KILL, ICE_KILL],
                                                                    events=[cvc, ended, upcoming]))
    assert bonus_names(rows[9001], "cvc") == ["CvC#1"]
    assert bonus_names(rows[9003], "cvc") == []
    assert "CvC group Hero (CvC#1)" in result["unmapped"]


def test_daily_counter_rank_and_level_filters(monkeypatch):
    upgrades = daily(801, "Enhance 1 Artifact(s) to 12 level", filters={"counts": "UpgradeArtifactsToSpecificLevel",
                                                                          "artifact_level": "20"})
    rank_ups = daily(802, "Rank up 1 Champion(s) to 4 grade", filters={"counts": "RankUpHero", "stars": "5"})
    banner = clan_quest(9004, "Normal", "Upgrade Banner 4*+ to level 16 3 times", kind="artifact", required=3)
    rank_up = clan_quest(9005, "Basic", "Rank up 3 Rare+ heroes to 5*", kind="hero", required=3)
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([banner, rank_up], daily=[upgrades, rank_ups]))
    assert bonus_names(rows[9004]) == []  # level 20 is past the quest's 16
    assert bonus_names(rows[9005], "daily") == ["Rank up 1 Champion(s) to 4 grade"]
    to_four = daily(804, "Rank up to 4 stars", filters={"counts": "RankUpHero", "stars": "4"})
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([rank_up], daily=[to_four]))
    assert bonus_names(rows[9005]) == []  # the quest ranks up to 5 stars


def test_bonus_count_ranks_before_cost_class(monkeypatch):
    rank_up = clan_quest(9005, "Basic", "Rank up 3 Rare+ heroes to 5*", kind="hero", required=3)
    rank_ups = daily(802, "Rank up champions", counter="RankUpHero")
    prog = small_progress([FIRE_KILL, rank_up], daily=[rank_ups])
    _, order, rows = full_ranking(monkeypatch, prog=prog, battles=[battle("stage", stage_id(FIRE, 20))])
    assert (rows[9001]["cost_class"], rows[9005]["cost_class"]) == (1, 2)
    assert order.index(9005) < order.index(9001)


def test_linked_pair_with_tournament_beats_higher_reward_unlinked_trio():
    dragon = clan_quest(9011, "Hard", "Kill Dragon 20+ 200 times", required=200, filters={"region": "DragonsLair"})
    spider = clan_quest(9012, "Hard", "Kill Spider 20+ 200 times", required=200, filters={"region": "SpiderCave"})
    banner = clan_quest(9013, "Hard", "Upgrade Banner 4*+ to level 16 3 times", kind="artifact", required=3)
    events = [FIRE_TA, event(506, "tournament", "TA Dragon", -1, 1, [dungeon_turn("DragonsLair", 20, 25)]),
              event(507, "tournament", "TA Spider", -1, 1, [dungeon_turn("SpiderCave", 20, 25)]),
              event(508, "event", "Upgrade Artifacts", -1, 1,
                    [{"action": "Artifact_Upgrade", "points": 1, "when": {"artifact": {"rank": 4, "level": 10}}}])]
    prog = small_progress([FIRE_KILL, FIRE_APPLY, dragon, spider, banner], events=events)
    journal = [battle("stage", stage_id(region_number, 20)) for region_number in (FIRE, DRAGON, SPIDER)]
    result = run(prog, battles=journal)
    rows = {row["prototype_id"]: row for row in result["recommended"] + result["runners_up"]}
    assert {rows[q]["feasibility"]["verdict"] for q in rows} <= {"yes", "likely"}
    assert [rows[q]["bonus_count"] for q in (9001, 9002, 9011, 9012, 9013)] == [1, 1, 1, 1, 1]
    picked = {row["prototype_id"] for row in result["recommended"]}
    assert {9001, 9002} <= picked
    line = next(line for line in result["set_why"] if "clan 9001" in line)
    assert line.startswith("Fire Golem Cave (FireGolemCave) 20+ runs: ")
    assert "clan 9002" in line and "tournament 'TA Fire Knight'" in line


def test_set_prefers_distinct_bonuses_over_reward():
    dragon = clan_quest(9011, "Hard", "Kill Dragon 20+ 200 times", required=200, filters={"region": "DragonsLair"})
    spider = clan_quest(9012, "Hard", "Kill Spider 20+ 200 times", required=200, filters={"region": "SpiderCave"})
    energy = daily(803, "Use 50 Energy", counter="UseEnergy")
    arena = event(509, "tournament", "Arena tournament", -1, 1, [{"action": "Battle_Arena", "points": 1,
                                                                   "when": {"arena": {"league": "GoldI"}}}])
    arena_quest = clan_quest(9014, "Basic", "Place 20 increase speed buffs in the Arena", required=20,
                             filters={"area": "Arena"})
    prog = small_progress([dragon, spider, arena_quest], events=[arena], daily=[energy], limit=2)
    journal = [battle("stage", stage_id(DRAGON, 20)), battle("stage", stage_id(SPIDER, 20))]
    result = run(prog, battles=journal)
    rows = {row["prototype_id"]: row for row in result["recommended"] + result["runners_up"]}
    assert [rows[q]["bonus_count"] for q in (9011, 9012, 9014)] == [1, 1, 1]
    assert {row["prototype_id"] for row in result["recommended"]} == {9011, 9014}


HYDRA_HARD = clan_quest(9015, "Hard", "Use 18 heroes of 60 lvl in hydra battles", required=18,
                        filters={"area": "Hydra"})
BANNER_HARD = clan_quest(9013, "Hard", "Upgrade Banner 4*+ to level 16 3 times", kind="artifact", required=3)


def picked(prog, battles=()):
    return {row["prototype_id"] for row in run(prog, battles=battles)["recommended"]}


def test_set_takes_doable_quests_before_a_linked_pair():
    fire_hard = clan_quest(9006, "Hard", "Apply 5 debuffs on Fire Golem 5+ and kill him",
                           filters={"region": "FireGolemCave"})
    prog = small_progress([FIRE_KILL, fire_hard, BANNER_HARD, HYDRA_HARD], limit=2)
    result = run(prog)  # no journal: the Fire Golem pair's feasibility is unknown
    assert result["runners_up"][0]["feasibility"]["verdict"] == "unknown"
    assert {row["prototype_id"] for row in result["recommended"]} == {9013, 9015}


def test_set_takes_the_lower_cost_class_before_reward():
    prog = small_progress([FIRE_APPLY, BANNER_HARD], limit=1)
    assert picked(prog, battles=[battle("stage", stage_id(FIRE, 20))]) == {9002}


def test_set_takes_more_reward_when_everything_else_ties():
    dragon = clan_quest(9011, "Basic", "Kill Dragon 20+ 200 times", required=200, filters={"region": "DragonsLair"})
    spider = clan_quest(9012, "Basic", "Kill Spider 20+ 200 times", required=200, filters={"region": "SpiderCave"})
    energy = daily(803, "Use 50 Energy", counter="UseEnergy")
    prog = small_progress([dragon, spider, HYDRA_HARD], daily=[energy], limit=2)
    journal = [battle("stage", stage_id(DRAGON, 20)), battle("stage", stage_id(SPIDER, 20))]
    assert 9015 in picked(prog, battles=journal)  # Dragon and Spider share one daily, so Hydra's reward decides


def test_set_does_not_count_other_clan_quests_as_bonuses():
    fire_hard = clan_quest(9006, "Hard", "Kill Fire golem 20+ 10 times", required=10,
                           filters={"region": "FireGolemCave"})
    dragon = clan_quest(9011, "Basic", "Kill Dragon 20+ 200 times", required=200, filters={"region": "DragonsLair"})
    dragon_ta = event(506, "tournament", "TA Dragon", -1, 1, [dungeon_turn("DragonsLair", 20, 25)])
    prog = small_progress([fire_hard, FIRE_APPLY, dragon], events=[dragon_ta], limit=1)
    journal = [battle("stage", stage_id(FIRE, 20)), battle("stage", stage_id(DRAGON, 20))]
    assert picked(prog, battles=journal) == {9011}


def test_difficulties_param_limits_the_picks():
    result = run(difficulties=["normal"])
    listed = result["recommended"] + result["runners_up"] + result["others"]
    assert listed and {row["difficulty"] for row in listed} == {"Normal"}
    assert "you limited the picks to Normal" in excluded(result)[RANK_UP_RARE]
    with pytest.raises(TroglyError, match="Basic, Normal, Hard"):
        run(difficulties=["Elite"])


def test_place_names_come_from_the_knowledge_export(monkeypatch):
    result, _, rows = full_ranking(monkeypatch)
    assert rows[FIRE_GOLEM_200]["place"] == {"area": "Dungeon", "region": "FireGolemCave",
                                             "region_name": "Fire Golem Cave", "cvc_group": "FireKnight"}
    assert "not in the tool data" in result["names"]


def test_bigger_goal_only_moves_down_and_other_families_keep_their_place(monkeypatch):
    big = clan_quest(9101, "Hard", "Place 200 increase speed buffs in the Arena3x3", required=200,
                     filters={"area": "Arena3X3"})
    other = clan_quest(9102, "Hard", "Place 200 increase attack buffs in the Arena", required=200,
                       filters={"area": "Arena"})
    small = clan_quest(9103, "Normal", "Place 100 increase speed buffs in the Arena3x3", required=100,
                       filters={"area": "Arena3X3"})
    _, order, _ = full_ranking(monkeypatch, prog=small_progress([big, other, small]))
    assert order == [9102, 9103, 9101]


def test_different_stage_minimums_are_not_one_family(monkeypatch):
    deep = clan_quest(9104, "Hard", "Kill 2000 spiders in Spider dungeon 15+", required=2000,
                      filters={"region": "SpiderCave"})
    shallow = clan_quest(9105, "Basic", "Kill 500 spiders in Spider dungeon 10+", required=500,
                         filters={"region": "SpiderCave"})
    _, order, _ = full_ranking(monkeypatch, prog=small_progress([deep, shallow]),
                               battles=[battle("stage", stage_id(SPIDER, 20))])
    assert order == [9104, 9105]


def test_others_rows_carry_the_first_feasibility_evidence(monkeypatch):
    monkeypatch.setattr(trogly_clan, "RUNNERS_UP", 0)
    result = run()
    _, _, rows = full_ranking(monkeypatch)
    assert result["others"]
    for row in result["others"]:
        assert row["feasibility_evidence"] == rows[row["prototype_id"]]["feasibility"]["evidence"][0]


# Shared runs: factions, statuses, one battle


def fire_faction(quest_id, faction, difficulty="Normal"):
    return clan_quest(quest_id, difficulty, f"Kill Fire golem 20+ with all heroes {faction} fraction 10 times",
                      required=10, filters={"region": "FireGolemCave"})


def fire_status(quest_id, status, difficulty="Normal"):
    return clan_quest(quest_id, difficulty, f"Place 50 {status} buffs on Fire golem 20+", required=50,
                      filters={"region": "FireGolemCave"})


def clan_links(row):
    return {b["id"]: b for b in row["bonuses"] if b["source"] == "clan quest"}


def barbarian_roster():
    return [champion(i, 100, 3, 4) for i in range(1, 6)] + [champion(6, 200, 5, 6)]


def test_quests_demanding_different_factions_never_share_runs(monkeypatch):
    prog = small_progress([fire_faction(9201, "Barbarians"), fire_faction(9202, "Demonspawn"), FIRE_KILL])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert set(clan_links(rows[9201])) == {9001}
    assert set(clan_links(rows[9202])) == {9001}


def test_faction_team_shares_a_status_quest_only_with_a_faction_placer(monkeypatch):
    prog = small_progress([fire_faction(9201, "Barbarians"), fire_status(9203, "increase speed"),
                           fire_status(9204, "increase attack")])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    links = clan_links(rows[9201])
    assert links[9203]["status"] == "shared" and "Speedster" in links[9203]["how"]
    assert links[9204]["status"] == "conditional"
    assert "no Barbarians champion you own has a skill that places IncreaseAttack" in links[9204]["how"]
    assert "at stage 20+" in links[9203]["how"]
    assert clan_links(rows[9204])[9201]["status"] == "conditional"


FIRE_DEBUFFS = clan_quest(9205, "Normal", "Place 10 debuffs on a Fire golem 10+ level and kill him",
                          filters={"region": "FireGolemCave"})
FIRE_BUFFS = clan_quest(9206, "Normal", "Place 20 buffs on Fire golem 20+", required=20,
                        filters={"region": "FireGolemCave"})


def test_faction_team_and_generic_debuff_quest_need_a_faction_debuffer(monkeypatch):
    prog = small_progress([fire_faction(9201, "Barbarians"), fire_faction(9207, "Dwarves"), FIRE_DEBUFFS])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    links = clan_links(rows[9205])
    assert links[9201]["status"] == "conditional"  # Speedster only places buffs
    assert "no Barbarians champion you own has a skill that places any debuff" in links[9201]["how"]
    assert links[9207]["status"] == "shared"
    assert "Food is a Dwarves champion who places any debuff" in links[9207]["how"]


def test_faction_team_and_generic_buff_quest_need_a_faction_buffer(monkeypatch):
    prog = small_progress([fire_faction(9201, "Barbarians"), fire_faction(9207, "Dwarves"), FIRE_BUFFS])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    links = clan_links(rows[9206])
    assert links[9201]["status"] == "shared" and "Speedster is a Barbarians champion" in links[9201]["how"]
    assert links[9207]["status"] == "conditional"  # Food only places debuffs


def test_faction_team_with_an_uncheckable_team_action_is_conditional(monkeypatch):
    first_turn = clan_quest(9208, "Normal", "Take first turn on Fire golem 20+ 30 times", required=30,
                            filters={"region": "FireGolemCave"})
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([fire_faction(9201, "Barbarians"), first_turn]))
    assert clan_links(rows[9208])[9201]["status"] == "conditional"


def test_generic_debuff_quest_feasibility_comes_from_the_roster(monkeypatch):
    journal = [battle("stage", stage_id(FIRE, 20))]
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([FIRE_DEBUFFS]), battles=journal)
    assert rows[9205]["feasibility"]["verdict"] == "likely"
    assert any("places any debuff: Food" in e for e in rows[9205]["feasibility"]["evidence"])
    no_debuffers = account(champions=[champion(1, 100, 3, 4), champion(4, 200, 5, 5)])
    result = run(small_progress([FIRE_DEBUFFS]), state=no_debuffers, battles=journal)
    assert "no owned champion has a skill that places any debuff" in " ".join(excluded(result)[9205])


def test_listed_statuses_are_checked_exactly_when_all_resolve(monkeypatch):
    listed = clan_quest(9209, "Normal", "Place 20 debuffs (poison5 or Block Revive) on Fire golem 20+", required=20,
                        filters={"region": "FireGolemCave"})
    prog = small_progress([listed, fire_faction(9207, "Dwarves"), fire_faction(9201, "Barbarians")])
    _, _, rows = full_ranking(monkeypatch, prog=prog, battles=[battle("stage", stage_id(FIRE, 20))])
    assert rows[9209]["feasibility"]["verdict"] == "likely"
    assert any("places Poison5 or BlockRevive: Food" in e for e in rows[9209]["feasibility"]["evidence"])
    links = clan_links(rows[9209])
    assert links[9207]["status"] == "shared" and "Food is a Dwarves champion who places Poison5 or BlockRevive" in (
        links[9207]["how"])
    assert links[9201]["status"] == "conditional"


def test_listed_status_that_does_not_resolve_makes_the_status_unknown(monkeypatch):
    listed = clan_quest(9210, "Normal", "Place 20 debuffs (mark, timebomb or Poison5) on Fire golem 20+", required=20,
                        filters={"region": "FireGolemCave"})
    prog = small_progress([listed, fire_faction(9207, "Dwarves")])
    _, _, rows = full_ranking(monkeypatch, prog=prog, battles=[battle("stage", stage_id(FIRE, 20))])
    assert rows[9210]["feasibility"]["verdict"] == "unknown"
    assert any("the quest lists mark, timebomb, which are not status names in the knowledge export" in e
               for e in rows[9210]["feasibility"]["evidence"])
    assert clan_links(rows[9210])[9207]["status"] == "conditional"  # Food places Poison5, but mark and timebomb?


def test_one_battle_quest_shares_runs_only_conditionally(monkeypatch):
    _, _, rows = full_ranking(monkeypatch)
    link = clan_links(rows[SPIDER_DROPS])[SPIDER_ONE_TIME]
    assert link["status"] == "conditional" and "in one battle" in link["how"]


def test_conditional_pairs_do_not_count_when_picking_the_set():
    journal = [battle("stage", stage_id(FIRE, 20))]
    pool = [fire_faction(9201, "Barbarians"), fire_status(9204, "increase attack"), HYDRA_HARD]
    state = account(champions=barbarian_roster())
    two = run(small_progress(pool, limit=2), state=state, battles=journal)
    rows = {row["prototype_id"]: row for row in two["recommended"] + two["runners_up"]}
    assert {rows[q]["feasibility"]["verdict"] for q in (9201, 9204, 9015)} <= {"yes", "likely"}
    assert 9015 in {row["prototype_id"] for row in two["recommended"]}  # the conditional pair doesn't win the slots
    three = run(small_progress(pool), state=state, battles=journal)
    assert "Maybe shared: clan 9201 + clan 9204: " in "\n".join(three["set_why"])
    assert not any("clan 9201 + clan 9204 +" in line for line in three["set_why"])


# Event rules: points, team conditions, dungeon modes


def test_bonus_cites_the_matching_rule_worth_the_most_points(monkeypatch):
    rules = [dungeon_turn("FireGolemCave", 17, 20, points=5), dungeon_turn("FireGolemCave", 21, 25, points=50),
             dungeon_turn("FireGolemCave", 1, 3, points=500)]
    prog = small_progress([FIRE_KILL], events=[event(510, "tournament", "TA Fire", -1, 1, rules)])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    how = rows[9001]["bonuses"][0]["how"]
    assert how.endswith(": 50 points") and "stage_min 21" in how


def test_bonus_with_zero_point_rules_says_points_are_not_in_the_rules(monkeypatch):
    rules = [dungeon_turn("FireGolemCave", 20, 25, points=0)]
    prog = small_progress([FIRE_KILL], events=[event(511, "tournament", "TA Fire", -1, 1, rules)])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert rows[9001]["bonuses"][0]["how"].endswith("; points per run aren't in the rules")


def test_tournament_team_condition_from_its_name_is_passed_on_unchecked(monkeypatch):
    named = event(512, "tournament", "TA Fire (2d) + Condition: Epics + 40 ST, 30-12-2026", -1, 1,
                  [dungeon_turn("FireGolemCave", 20, 25)])
    _, _, rows = full_ranking(monkeypatch, prog=small_progress([FIRE_KILL], events=[named, FIRE_TA]))
    bonuses = {b["name"]: b for b in rows[9001]["bonuses"]}
    assert bonuses[named["name"]]["condition_unchecked"] == "Epics + 40 ST"
    assert "condition_unchecked" not in bonuses["TA Fire Knight"]
    assert "team condition not checked: Epics + 40 ST" in rows[9001]["reason"]


def test_hard_mode_rule_does_not_meet_a_normal_stage_floor(monkeypatch):
    hard = event(513, "tournament", "TA Fire Hard", -1, 1, [dungeon_turn("FireGolemCave", 1, 10, mode="Hard")])
    prog = small_progress([FIRE_KILL, FIRE_APPLY], events=[hard, FIRE_TA])
    _, _, rows = full_ranking(monkeypatch, prog=prog)
    assert bonus_names(rows[9001], "tournament") == ["TA Fire Knight"]
    assert bonus_names(rows[9002], "tournament") == ["TA Fire Knight"]  # "5+" is a normal-stage floor too


# Plumbing


def test_unmapped_event_action_and_daily_counter_are_listed():
    fuse = event(514, "event", "Fuse event", -1, 1, [{"action": "Hero_Fuse", "points": 1,
                                                       "when": {"hero": {"rarity": "Epic"}}}])
    level_up = daily(805, "Upgrade 3 Champion(s)", counter="LevelUpHero")
    result = run(small_progress([FIRE_KILL], events=[fuse], daily=[level_up]))
    assert "event action Hero_Fuse (Fuse event)" in result["unmapped"]
    assert "daily 'Upgrade 3 Champion(s)' (counter LevelUpHero)" in result["unmapped"]


def test_mcp_tool_passes_difficulties_through(monkeypatch):
    import trogly_mcp

    seen = {}

    class FakeLedger:
        connection = None

        def import_journal(self):
            return {}

    monkeypatch.setattr(trogly_mcp, "_with_state", lambda action: action(FakeLedger(), account()))
    monkeypatch.setattr(trogly_clan, "read_progress", lambda agent, refresh: (progress(), []))
    monkeypatch.setattr(trogly_clan, "load_battles", lambda connection: [])
    monkeypatch.setattr(trogly_clan, "load_knowledge", lambda: KNOWLEDGE)
    monkeypatch.setattr(trogly_clan, "plan", lambda *args, **kwargs: seen.update(kwargs) or {"ok": True})
    assert trogly_mcp.clan_quest_plan(refresh=False, difficulties=["Basic", "Normal"]) == {"ok": True}
    assert seen["difficulties"] == ["Basic", "Normal"]
