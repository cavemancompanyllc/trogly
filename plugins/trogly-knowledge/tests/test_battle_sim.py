import json
import math
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import battle_rules as rules  # noqa: E402
import battle_sim  # noqa: E402
import formula  # noqa: E402
from knowledge_tools import Knowledge  # noqa: E402


def skill(name, cooldown=0, effects=(), targets="AliveEnemies", bonuses=(), description=""):
    return {"name": name, "description": description, "cooldown": cooldown, "start_cooldown": None, "targets": targets,
            "level_bonuses": [{"type": kind, "value": value} for kind, value in bonuses], "effects": list(effects)}


def effect(kind, target="Target", multiplier=None, statuses=(), chance=None, condition=None, count=1):
    return {"kind": kind, "chance": chance, "count": count, "multiplier": multiplier, "target": target, "exclude": None,
            "condition": condition, "statuses": [{"name": name, "turns": turns} for name, turns in statuses]}


def champion_type(type_id, name, skill_ids, affinity="Magic", rarity="Legendary"):
    return {"type_id": type_id, "name": name, "rarity": rarity, "faction": "Barbarians", "affinity": affinity,
            "role": "Attack", "skill_ids": list(skill_ids), "leader_skills": []}


BOSS_STATS = {"health": 50_000_000, "attack": 1000, "defence": 1500, "speed": 120, "resistance": 100, "accuracy": 100,
              "critical_chance": 0.0, "critical_damage": 0.5}

KNOWLEDGE = {
    "exported_at": "2026-10-28T00:00:00+00:00",
    "battle": {"stamina_by_tick": 0.06999999983236194, "stamina_to_turn": 100},
    "owned_type_ids": [1, 2, 3],
    "champion_types": [
        champion_type(1, "Poisoner", [11, 12, 13]),
        champion_type(2, "Medic", [21, 22]),
        champion_type(3, "Tank", [31]),
        champion_type(9000, "Demon Lord", [901, 902, 903, 904, 905, 906], affinity="Void", rarity="Common"),
    ],
    "skills": {
        "11": skill("Jab", effects=[effect("Damage", multiplier="1*ATK")]),
        "12": skill("Venom", 2, [effect("Damage", multiplier="2*ATK"),
                                 effect("ApplyDebuff", "RelationTarget", statuses=[("ContinuousDamage5p", 2)]),
                                 effect("ApplyDebuff", "RelationTarget", statuses=[("Stun", 1)])]),
        "13": skill("Rally", 4, [effect("TeamAttack", "AllAllies")], targets="AliveAllies"),
        "21": skill("Tap", effects=[effect("Damage", multiplier="1*ATK")]),
        "22": skill("Second Wind", 3, [effect("Revive", "AllDeadAllies", multiplier="0.5")], targets="AliveAllies"),
        "31": skill("Bonk", effects=[effect("Damage", multiplier="1*DEF")]),
        "901": skill("Crushing Force", effects=[effect("Damage", multiplier="0.2*TRG_B_HP"),
                                                effect("ApplyDebuff", "RelationTarget", statuses=[("Stun", 1)], chance=1)],
                     description="Attacks 1 enemy. Places a [Stun] debuff for 1 turn. This debuff cannot be resisted."),
        "902": skill("Flesh Wither", 3, [effect("Damage", "AllEnemies", "3*ATK")]),
        "903": skill("Dark Nova", 3, [effect("Damage", "AllEnemies", "3.6*ATK")]),
        "904": skill("Infernal Resilience [P]", effects=[], targets=None,
                     description="Immune to [Stun], [Freeze], [Sleep], and [Decrease SPD] debuffs."),
        "905": skill("Clan Boss Cont damage resistance IV", targets=None, effects=[
            effect("ChangeDamageMultiplier", "Owner", "-(DMG_MUL-(!relatedEffectWasDetonated*50000))",
                   condition="relatedStatusEffectTypeId==ContinuousDamage5p&&DMG_MUL>=!relatedEffectWasDetonated*50000")]),
        "906": skill("Gathering Fury [P]", targets=None, effects=[
            effect("ChangeDamageMultiplier", "Owner", "DMG_MUL*0.75*(OWNERS_TURN_NUMBER-9)",
                   condition="isOwnerProduceRelatedEffect&&OWNERS_TURN_NUMBER>=10&&OWNERS_TURN_NUMBER<20")]),
    },
    "regions": [{"id": 401, "code": "AllianceBoss", "name": "AllianceBoss", "area": "AllianceBoss", "difficulties": {"None": [
        {"id": 4019017, "number": 17, "champion_slots": 5, "has_boss": True, "modifiers": [],
         "enemies": [{"wave": 1, "type_id": 9000, "name": "Demon Lord", "stars": 6, "level": 185, "is_boss": False,
                      "stats": BOSS_STATS}]},
    ]}}],
}


def champion(champion_id, type_id, name, speed, attack=3000, defence=1500, health=40000, accuracy=250, levels=None):
    total = {"health": health, "attack": attack, "defence": defence, "speed": speed, "resistance": 100,
             "accuracy": accuracy, "critical_chance": 0.5, "critical_damage": 1.0, "critical_heal": 0, "ignore_defence": 0}
    return {"id": champion_id, "type_id": type_id, "name": name, "stars": 6, "level": 60, "awakening_level": 0,
            "skill_levels": levels or {}, "calculated_stats": {"base": {**total, "health": 15000}, "precise": total, "sets": []}}


STATE = {"champions": [
    champion("1", 1, "Poisoner", 200),
    champion("2", 2, "Medic", 180),
    champion("3", 3, "Tank", 150, health=200000),
]}


@pytest.fixture
def knowledge(tmp_path):
    (tmp_path / "data" / "knowledge").mkdir(parents=True)
    (tmp_path / "data" / "knowledge" / "knowledge.json").write_text(json.dumps(KNOWLEDGE), encoding="utf-8")
    return Knowledge.load(tmp_path)


def simulate(knowledge, team=("Poisoner", "Medic", "Tank"), **options):
    return battle_sim.simulate_clan_boss(knowledge, STATE, [{"champion": name} for name in team], "Nightmare", "Void",
                                         boss_turn_limit=options.pop("boss_turn_limit", 12), **options)


class Values:
    def __init__(self, **values):
        self.values = values

    def value(self, name):
        if name not in self.values:
            raise formula.Unsupported(name)
        return self.values[name]

    def call(self, name, args):
        raise formula.Unsupported(name)


# Game formulas


def test_resist_chance_follows_the_game_curve():
    assert rules.resist_chance(100, 130) == pytest.approx(0.30)
    assert rules.resist_chance(100, 100) == pytest.approx(0.03 + 0.27 * math.exp(-1.8))
    assert rules.resist_chance(300, 100) == pytest.approx(0.03, abs=0.001)
    assert rules.resist_chance(100, 230) == pytest.approx(0.3 + 0.67 * (1 - math.exp(-3)))


def test_defence_absorbs_at_most_85_percent():
    assert rules.defence_factor(1500) == pytest.approx(1 - 0.85 * (1 - math.exp(-1)))
    assert rules.defence_factor(0) == pytest.approx(1.0)
    assert rules.defence_factor(10 ** 7) == pytest.approx(0.15)
    # Ignore DEF lowers the effective DEF.
    assert rules.defence_factor(3000, defence_modifier=-0.5) == pytest.approx(rules.defence_factor(1500))


def test_one_roll_checks_glance_before_crit():
    constants, _ = rules.gameplay_constants({})
    rng = random.Random()
    rng.random = lambda: 0.1
    assert rules.hit_type(-1, 1.0, rng, constants) == rules.GLANCING
    assert rules.hit_type(0, 1.0, rng, constants) == rules.CRITICAL
    assert rules.hit_type(0, 0.05, rng, constants) == rules.NORMAL
    # An advantage adds crit chance before crushing hits get their turn.
    assert rules.hit_type(1, 0.0, rng, constants) == rules.CRITICAL
    rng.random = lambda: 0.2
    assert rules.hit_type(1, 0.0, rng, constants) == rules.CRUSHING


def test_damage_variance_is_90_to_109_percent():
    rng = random.Random(3)
    rolls = {rules.damage_roll(rng) for _ in range(2000)}
    assert min(rolls) == 0.9 and max(rolls) == 1.09


# Formulas


def test_formulas_follow_operator_precedence():
    assert formula.run("!a*5+2", Values(a=0)) == 7
    assert formula.run("-(DMG-(!x*100))", Values(DMG=250, x=0)) == -150
    assert formula.run("a>=10&&a<20||b", Values(a=12, b=0)) == 1
    assert formula.run("3.9*DEF", Values(DEF=1000)) == pytest.approx(3900)


def test_unknown_names_are_reported_not_guessed():
    with pytest.raises(formula.Unsupported) as error:
        formula.run("mystery*2", Values())
    assert error.value.name == "mystery"
    assert formula.names_in("TargetHasEffectOfKind(Burn)&&x") == {"TargetHasEffectOfKind", "x"}


# Battles


def test_the_same_seed_plays_the_same_battle(knowledge):
    first, second = simulate(knowledge, runs=3, seed=7), simulate(knowledge, runs=3, seed=7)
    assert first["per_run"] == second["per_run"]
    assert simulate(knowledge, runs=3, seed=8)["per_run"] != first["per_run"]


def test_the_boss_opens_with_its_aoes_then_stuns(knowledge):
    turns = [entry["skill"] for entry in simulate(knowledge, runs=1)["timeline"] if entry["who"] == "Demon Lord"]
    assert turns[:6] == ["A3 Dark Nova", "A2 Flesh Wither", "A1 Crushing Force"] * 2


def test_boss_damage_caps_apply_to_poison(knowledge):
    events = [event for entry in simulate(knowledge, runs=1)["timeline"] if entry["who"] == "Demon Lord" for event in entry["events"]]
    poison = [event for event in events if event.startswith("poison")]
    # 5% of 50M would be 2.5M; the boss's own passive caps a 5% poison tick at 50,000.
    assert poison and all(event == "poison 50000" for event in poison)


def test_the_boss_is_immune_to_what_its_passive_says(knowledge):
    debuffs = simulate(knowledge, runs=2)["debuffs"]
    assert debuffs["Stun"]["landed"] == 0 and debuffs["Stun"]["boss_immune"] == debuffs["Stun"]["attempted"]
    assert debuffs["ContinuousDamage5p"]["landed"] > 0


def test_revives_wait_until_someone_is_dead(knowledge):
    timeline = simulate(knowledge, runs=1)["timeline"]
    medic = [entry for entry in timeline if entry["who"] == "Medic"]
    assert medic and all(entry["skill"] != "A2 Second Wind" for entry in medic[:3])


def test_presets_override_the_default_order(knowledge):
    team = [{"champion": "Poisoner", "priority": ["A1"], "never": ["A2"]}, {"champion": "Tank"}]
    result = battle_sim.simulate_clan_boss(knowledge, STATE, team, "Nightmare", "Void", runs=1, boss_turn_limit=5)
    used = {entry["skill"] for entry in result["timeline"] if entry["who"] == "Poisoner"} - {"-"}  # "-": stunned
    assert used == {"A1 Jab"}


def test_what_isnt_modelled_is_listed(knowledge):
    result = simulate(knowledge, runs=1)
    assert "Rally: TeamAttack effect" in result["not_simulated"]["Poisoner"]
    assert result["champions"][0]["coverage"] < 1


def test_gathering_fury_raises_the_bosses_damage_from_turn_10(knowledge):
    timeline = simulate(knowledge, team=("Tank",), runs=1, boss_turn_limit=13)["timeline"]
    nova = {entry["turn"]: entry for entry in timeline if entry["who"] == "Demon Lord" and entry["skill"] == "A3 Dark Nova"}
    early = int(nova[1]["events"][0].split()[-1])
    late = int(nova[13]["events"][0].split()[-1])
    assert late > early * 1.9


def test_a_knowledge_file_without_boss_stats_says_what_to_do(knowledge):
    knowledge.raw["regions"][0]["difficulties"]["None"][0]["enemies"][0]["stats"] = None
    with pytest.raises(battle_sim.BattleError, match="refresh_knowledge"):
        simulate(knowledge, runs=1)


# Report


def test_compared_teams_rank_by_mean_damage_and_fill_the_report(knowledge, tmp_path):
    import battle_report

    results = battle_report.compare_teams(knowledge, STATE, [["Tank"], {"label": "Poison </script>", "champions": ["Poisoner", "Tank"]}],
                                          runs=2)
    assert [r["damage"]["mean"] for r in results["teams"]] == sorted((r["damage"]["mean"] for r in results["teams"]), reverse=True)
    report = battle_report.write_report(results, tmp_path, title="Test <Report>")
    html = report.read_text(encoding="utf-8")
    assert "<title>Test &lt;Report&gt;</title>" in html
    assert r"Poison <\/script>" in html and "__TROGLY_DATA__" not in html


def test_ollama_mode_returns_the_local_write_up(knowledge, tmp_path, monkeypatch):
    import io
    import battle_report

    def fake_urlopen(request, timeout):
        url = request if isinstance(request, str) else request.full_url
        if url.endswith("/api/tags"):
            return io.BytesIO(json.dumps({"models": [{"name": "nomic-embed-text"}, {"name": "qwen3:32b"}]}).encode())
        assert json.loads(request.data)["model"] == "qwen3:32b"
        return io.BytesIO(json.dumps({"response": "<think>hmm</think>Team 1 wins on poison uptime."}).encode())

    monkeypatch.setattr(battle_report.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.delenv("TROGLY_OLLAMA_MODEL", raising=False)
    results = battle_report.compare_teams(knowledge, STATE, [["Poisoner", "Tank"]], runs=1)
    answer = battle_report.finish(results, tmp_path, analysis="ollama")
    assert answer["analysis"] == {"by": "Ollama qwen3:32b", "text": "Team 1 wins on poison uptime."}
    assert "digest" not in answer and Path(answer["report_file"]).exists()


# Damage-changing statuses


HIT = {"kind": "Damage", "target": "Target", "multiplier": "1*ATK"}
POISON_TICK = {"kind": "ContinuousDamage", "target": "Target", "multiplier": None}
STATUS_TYPES = {
    "IncreaseDamageTaken25": {"id": 350, "effect": {"kind": "IncreaseDamageTaken", "multiplier": "1.3",
                                                    "condition": "ownerIsRelatedEffectTarget",
                                                    "relation": {"kinds": ["Damage"], "phases": ["BeforeDamageCalculated"]}}},
    "ReduceDamageTaken15": {"id": 510, "effect": {"kind": "ReduceDamageTaken", "multiplier": "0.85", "condition": None,
                                                  "relation": {"kinds": ["Damage"], "phases": ["BeforeDamageCalculated"]}}},
}


def one_battle(knowledge, status_types=None):
    if status_types is not None:
        knowledge.raw["status_effects"] = status_types
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}]) + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [hero, boss], 1, record=False)
    return sim, battle, hero, boss, battle_sim.SkillContext(hero, hero.skills[0], boss)


def test_weaken_and_strengthen_use_the_games_own_formulas(knowledge):
    sim, battle, hero, boss, context = one_battle(knowledge, STATUS_TYPES)
    boss.statuses.append(battle_sim.Status("IncreaseDamageTaken25", 2, hero, False))
    assert battle.status_multiplier(hero, boss, HIT, context) == pytest.approx(1.3)
    # Two damage-multiplying statuses multiply, as the processor does to the hit's base value.
    boss.statuses.append(battle_sim.Status("ReduceDamageTaken15", 2, boss, True))
    assert battle.status_multiplier(hero, boss, HIT, context) == pytest.approx(1.3 * 0.85)
    # Only the effect kinds in the status's relation: poison ticks aren't Damage.
    assert battle.status_multiplier(hero, boss, POISON_TICK, context) == 1.0
    assert not sim.fallback_statuses


def test_a_damage_taken_status_only_changes_the_damage_its_holder_takes(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge, STATUS_TYPES)
    hero.statuses += [battle_sim.Status("IncreaseDamageTaken25", 2, boss, False), battle_sim.Status("ReduceDamageTaken15", 2, hero, True)]
    assert battle.status_multiplier(hero, boss, HIT, context) == 1.0


def test_older_knowledge_files_fall_back_to_the_share_in_the_name(knowledge):
    sim, battle, hero, boss, context = one_battle(knowledge)
    boss.statuses.append(battle_sim.Status("IncreaseDamageTaken15", 2, hero, False))
    assert battle.status_multiplier(hero, boss, HIT, context) == pytest.approx(1.15)
    assert sim.fallback_statuses == {"IncreaseDamageTaken15"}


def test_freeze_invisible_and_stone_skin_reduce_damage_as_the_game_does():
    assert rules.status_reduction({"Freeze"}, False, "Damage", {}) == (0.75, [])
    assert rules.status_reduction({"Invisible2"}, True, "Damage", {})[0] == pytest.approx(0.85)
    assert rules.status_reduction({"Invisible2"}, False, "Damage", {})[0] == 1.0
    assert rules.status_reduction({"Freeze", "Invisible1"}, True, "Damage", {})[0] == pytest.approx(0.675)
    factors = {"SimpleStoneSkin": {"stone_skin": 0.5, "stone_skin_hp_burn": 0.2}}
    assert rules.status_reduction({"SimpleStoneSkin"}, False, "AoEContinuousDamage", factors)[0] == pytest.approx(0.2)
    assert rules.status_reduction({"Freeze", "SimpleStoneSkin"}, False, "Damage", factors)[0] == pytest.approx(0.375)
    assert rules.status_reduction({"Petrification"}, False, "Damage", {}) == (1.0, ["Petrification"])


# Passives and masteries


WARMASTER = skill("Warmaster", targets=None, effects=[{
    **effect("Damage", "RelationTarget", "0.1*TRG_HP", chance=1.0, condition="isOwnerProduceRelatedEffect"),
    "id": 5001632, "passive": True, "unique": True,
    "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]},
}])
MAX_HP_CAP = effect("ChangeDamageMultiplier", "Owner", "-(DMG_MUL-75000)",
                    condition="reletionEffectScalesByTargetHp&&DMG_MUL>=75000&&relatedEffectId==5001632")


def with_warmaster(knowledge):
    knowledge.raw["skills"]["500163"] = WARMASTER
    knowledge.raw["skills"]["907"] = skill("Infernal Resilience [P]", targets=None, effects=[MAX_HP_CAP])
    boss_type = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 9000)
    boss_type["skill_ids"] = boss_type["skill_ids"] + [907]
    knowledge.types[9000] = boss_type
    state = json.loads(json.dumps(STATE))
    state["champions"][0]["masteries"] = ["500163", "500111"]
    return state


def test_a_mastery_hits_once_per_skill_and_the_boss_caps_it(knowledge, monkeypatch):
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    state = with_warmaster(knowledge)
    state["champions"][0]["calculated_stats"]["precise"]["critical_chance"] = 0.0
    team = [{"champion": "Poisoner", "priority": ["A1"], "never": ["A2", "A3"]}]
    result = battle_sim.simulate_clan_boss(knowledge, state, team, "Nightmare", "Void", runs=1, boss_turn_limit=6)
    turns = [entry for entry in result["timeline"] if entry["who"] == "Poisoner" and entry["skill"] == "A1 Jab"]
    assert turns
    for entry in turns:
        # The boss caps the base value; its DEF still absorbs its share of the capped hit.
        capped = round(75_000 * rules.defence_factor(BOSS_STATS["defence"]))
        assert [event for event in entry["events"] if event.startswith("Warmaster")] == [f"Warmaster Demon Lord {capped}"]
    assert not any("Warmaster" in item for item in result["not_simulated"].get("Poisoner", []))


def plain_hit(knowledge, monkeypatch, changes, multiplier="1*ATK", statuses=()):
    """One hit on a boss with 1,500 DEF and these passive damage changes: no crit, no roll, neutral affinity."""
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    _, battle, hero, boss, context = one_battle(knowledge, STATUS_TYPES)
    hero.stats["critical_chance"] = 0.0
    boss.passives = list(changes)
    boss.statuses += [battle_sim.Status(name, 2, hero, False) for name in statuses]
    battle.deal_damage({**HIT, "multiplier": multiplier}, context, boss, [])
    return hero.damage_dealt


def change(kind, multiplier, phase=None, condition="ownerIsRelatedEffectTarget"):
    relation = {"effect_id": None, "kinds": [], "phases": [phase]} if phase else None
    return {**effect(kind, "Owner", multiplier, condition=condition), "passive": True, "relation": relation}


AFTER_DEFENCE = rules.defence_factor(BOSS_STATS["defence"])
BASE_CAP = ("ChangeDamageMultiplier", "-(DMG_MUL-1000)", "BeforeDamageCalculated", "DMG_MUL>=1000")


def test_a_change_to_the_base_value_comes_before_def(knowledge, monkeypatch):
    assert plain_hit(knowledge, monkeypatch, []) == pytest.approx(3000 * AFTER_DEFENCE)
    assert plain_hit(knowledge, monkeypatch, [change(*BASE_CAP)]) == pytest.approx(1000 * AFTER_DEFENCE)


def test_a_change_to_the_calculated_damage_comes_after_def(knowledge, monkeypatch):
    cap = change("ChangeCalculatedDamage", "-(CALCULATED_DMG-1000)", "AfterDamageCalculated", "CALCULATED_DMG>=1000")
    assert plain_hit(knowledge, monkeypatch, [cap]) == pytest.approx(1000)


def test_final_damage_changes_run_after_the_other_calculated_ones(knowledge, monkeypatch):
    final = change("ChangeCalculatedDamage", "100", "AfterFinalDamageCalculated")
    doubled = change("ChangeCalculatedDamage", "CALCULATED_DMG", "AfterDamageCalculated")
    assert plain_hit(knowledge, monkeypatch, [final, doubled]) == pytest.approx(2 * 3000 * AFTER_DEFENCE + 100)


def test_without_a_phase_the_kind_decides_when_a_damage_change_runs(knowledge, monkeypatch):
    base = change("ChangeDamageMultiplier", "-(DMG_MUL-1000)")
    assert plain_hit(knowledge, monkeypatch, [base]) == pytest.approx(1000 * AFTER_DEFENCE)
    calculated = change("ChangeCalculatedDamage", "-(CALCULATED_DMG-1000)")
    assert plain_hit(knowledge, monkeypatch, [calculated]) == pytest.approx(1000)


def test_the_base_value_is_capped_before_weaken_and_strengthen(knowledge, monkeypatch):
    weakened = plain_hit(knowledge, monkeypatch, [change(*BASE_CAP)], statuses=["IncreaseDamageTaken25"])
    assert weakened == pytest.approx(1000 * 1.3 * AFTER_DEFENCE)
    # 1,100 is over the cap only before Strengthen takes its 15%.
    strengthened = plain_hit(knowledge, monkeypatch, [change(*BASE_CAP)], "1100", statuses=["ReduceDamageTaken15"])
    assert strengthened == pytest.approx(1000 * 0.85 * AFTER_DEFENCE)


FIXED = {"hit_type": "normal", "is_fixed": True, "does_not_count_as_hit": True}
DISADVANTAGE = {"hero": "Magic", "boss": "Force"}
NEUTRAL = {"hero": "Magic", "boss": "Magic"}


def flagged_battle(knowledge, monkeypatch, crit_chance=1.0, affinity=None, roll=1.07):
    """One battle where an ordinary hit crits (unless told otherwise), loses damage to affinity, and rolls 107%."""
    monkeypatch.setattr(rules, "damage_roll", lambda rng: roll)
    sim, battle, hero, boss, context = one_battle(knowledge, STATUS_TYPES)
    sim.constants["glancing_hit_chance"] = 0.0
    hero.stats.update(critical_chance=crit_chance, critical_damage=0.5)
    affinity = affinity or DISADVANTAGE
    hero.affinity, boss.affinity = affinity["hero"], affinity["boss"]
    return sim, battle, hero, boss, context


def flagged_hit(knowledge, monkeypatch, params, ignore_defence=0.0, changes=(), statuses=(), book_bonus=0.0, **options):
    """The damage of one 3,000 hit with these damage_params on a boss with these passive damage changes and statuses."""
    _, battle, hero, boss, context = flagged_battle(knowledge, monkeypatch, **options)
    hero.stats["ignore_defence"] = ignore_defence
    hero.skills[0].damage_bonus = book_bonus
    boss.passives = list(changes)
    boss.statuses += [battle_sim.Status(name, 2, hero, False) for name in statuses]
    battle.deal_damage({**HIT, "damage_params": params}, context, boss, [])
    return hero.damage_dealt


def affinity_loss(knowledge):
    return 1 + battle_sim.Simulator(knowledge, STATE).constants["element_disadvantage_coef"]


# Each thing that scales a hit between the base value and the calculated damage, alone: the options and the share.
ORDINARY = {"crit_chance": 0.0, "affinity": NEUTRAL, "roll": 1.0}
FACTORS = {
    "crit": ({"crit_chance": 1.0}, 1.5),
    "affinity": ({"affinity": DISADVANTAGE}, 0.8),
    "book bonus": ({"book_bonus": 0.2}, 1.2),
    "roll": ({"roll": 1.07}, 1.07),
    "Freeze": ({"statuses": ["Freeze"]}, 0.75),
    "Weaken": ({"statuses": ["IncreaseDamageTaken25"]}, 1.3),
    "Strengthen": ({"statuses": ["ReduceDamageTaken15"]}, 0.85),
    "nothing": ({}, 1.0),
}


@pytest.mark.parametrize("name", FACTORS)
def test_a_base_value_cap_comes_before_everything_that_scales_the_hit(knowledge, monkeypatch, name):
    options, share = FACTORS[name]
    capped = flagged_hit(knowledge, monkeypatch, None, changes=[change(*BASE_CAP)], **{**ORDINARY, **options})
    assert capped == pytest.approx(1000 * share * AFTER_DEFENCE)


@pytest.mark.parametrize("name", FACTORS)
def test_a_calculated_cap_comes_after_everything_that_scales_the_hit(knowledge, monkeypatch, name):
    options, share = FACTORS[name]
    assert 3000 * share * AFTER_DEFENCE > 1000
    cap = change("ChangeCalculatedDamage", "-(CALCULATED_DMG-1000)", "AfterDamageCalculated", "CALCULATED_DMG>=1000")
    assert flagged_hit(knowledge, monkeypatch, None, changes=[cap], **{**ORDINARY, **options}) == pytest.approx(1000)


@pytest.mark.parametrize("name", FACTORS)
def test_a_final_change_comes_after_everything_that_scales_the_hit(knowledge, monkeypatch, name):
    options, share = FACTORS[name]
    final = change("ChangeCalculatedDamage", "100", "AfterFinalDamageCalculated")
    damage = flagged_hit(knowledge, monkeypatch, None, changes=[final], **{**ORDINARY, **options})
    assert damage == pytest.approx(3000 * share * AFTER_DEFENCE + 100)


@pytest.mark.parametrize("name", ["book bonus", "Freeze", "Weaken", "Strengthen"])
def test_a_fixed_hit_keeps_the_factors_that_arent_the_hits_own(knowledge, monkeypatch, name):
    options, share = FACTORS[name]
    assert flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, **options) == pytest.approx(3000 * share * AFTER_DEFENCE)


def test_a_fixed_hit_follows_its_own_def_modifier_and_the_attackers_ignore_def(knowledge, monkeypatch):
    damage = flagged_hit(knowledge, monkeypatch, {"is_fixed": True, "defence_modifier": -0.3}, ignore_defence=0.2)
    assert damage == pytest.approx(3000 * rules.defence_factor(BOSS_STATS["defence"], 0.0, -0.5))


def test_passive_damage_changes_apply_to_a_fixed_hit(knowledge, monkeypatch):
    base = flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, changes=[change(*BASE_CAP)])
    assert base == pytest.approx(1000 * AFTER_DEFENCE)
    cap = change("ChangeCalculatedDamage", "-(CALCULATED_DMG-1000)", "AfterDamageCalculated", "CALCULATED_DMG>=1000")
    assert flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, changes=[cap]) == pytest.approx(1000)


def test_a_fixed_hit_stays_normal_and_neutral_whatever_else_is_set(knowledge, monkeypatch):
    params = {"is_fixed": True, "hit_type": "critical", "element_relation": -1, "increase_critical_hit_chance": 1.0}
    _, battle, hero, boss, context = flagged_battle(knowledge, monkeypatch, affinity=NEUTRAL)
    battle.deal_damage({**HIT, "damage_params": params}, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * AFTER_DEFENCE)
    assert context.last_hit == "normal"


def test_an_ordinary_hit_crits_rolls_and_loses_damage_to_affinity(knowledge, monkeypatch):
    expected = 3000 * 1.5 * 1.07 * affinity_loss(knowledge) * AFTER_DEFENCE
    assert flagged_hit(knowledge, monkeypatch, None) == pytest.approx(expected)


def test_a_fixed_hit_never_crits(knowledge, monkeypatch):
    options = {"affinity": NEUTRAL, "roll": 1.0}
    assert flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, **options) == pytest.approx(3000 * AFTER_DEFENCE)


def test_a_fixed_hit_skips_the_damage_roll(knowledge, monkeypatch):
    options = {"affinity": NEUTRAL, "crit_chance": 0.0}
    assert flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, **options) == pytest.approx(3000 * AFTER_DEFENCE)


def test_a_fixed_hit_ignores_affinity(knowledge, monkeypatch):
    options = {"roll": 1.0, "crit_chance": 0.0}
    assert flagged_hit(knowledge, monkeypatch, {"is_fixed": True}, **options) == pytest.approx(3000 * AFTER_DEFENCE)


def test_def_still_absorbs_its_share_of_a_fixed_hit(knowledge, monkeypatch):
    assert AFTER_DEFENCE < 0.9
    assert flagged_hit(knowledge, monkeypatch, FIXED) == pytest.approx(3000 * AFTER_DEFENCE)


def test_a_hit_type_of_its_own_replaces_the_rolled_one_and_nothing_else(knowledge, monkeypatch):
    rest = 1.07 * affinity_loss(knowledge) * AFTER_DEFENCE
    assert flagged_hit(knowledge, monkeypatch, {"hit_type": "normal"}) == pytest.approx(3000 * rest)
    critical = flagged_hit(knowledge, monkeypatch, {"hit_type": "critical"}, crit_chance=0.0)
    assert critical == pytest.approx(3000 * 1.5 * rest)


def test_an_affinity_relation_of_its_own_replaces_the_real_one(knowledge, monkeypatch):
    options = {"crit_chance": 0.0, "roll": 1.0}
    assert flagged_hit(knowledge, monkeypatch, {"element_relation": 0}, **options) == pytest.approx(3000 * AFTER_DEFENCE)
    disadvantaged = flagged_hit(knowledge, monkeypatch, {"element_relation": -1}, affinity=NEUTRAL, **options)
    assert disadvantaged == pytest.approx(3000 * affinity_loss(knowledge) * AFTER_DEFENCE)


def test_a_hit_that_ignores_def_adds_to_the_attackers_own_ignore_def(knowledge, monkeypatch):
    options = {"crit_chance": 0.0, "roll": 1.0, "affinity": NEUTRAL}
    defence = BOSS_STATS["defence"]
    part = flagged_hit(knowledge, monkeypatch, {"defence_modifier": -0.3}, ignore_defence=0.2, **options)
    assert part == pytest.approx(3000 * rules.defence_factor(defence, 0.0, -0.5))
    # All of the DEF is the most a hit can ignore.
    whole = flagged_hit(knowledge, monkeypatch, {"defence_modifier": -1}, ignore_defence=0.2, **options)
    assert whole == pytest.approx(3000)


def test_a_hit_cannot_raise_def_to_take_back_ignore_def(knowledge, monkeypatch):
    raised = flagged_hit(knowledge, monkeypatch, {"defence_modifier": 0.2}, ignore_defence=0.1, **ORDINARY)
    assert raised == pytest.approx(3000 * rules.defence_factor(BOSS_STATS["defence"], 0.0, -0.1))


def test_ignore_def_counts_only_against_the_other_team(knowledge, monkeypatch):
    _, battle, hero, ally, context = flagged_battle(knowledge, monkeypatch, **ORDINARY)
    hero.stats["ignore_defence"] = 0.2
    ally.side, ally.is_boss = hero.side, False
    battle.deal_damage(HIT, context, ally, [])
    assert ally.max_hp - ally.hp == pytest.approx(3000 * AFTER_DEFENCE)
    # The hit's own modifier still counts.
    ally.hp = ally.max_hp
    battle.deal_damage({**HIT, "damage_params": {"defence_modifier": -0.3}}, context, ally, [])
    assert ally.max_hp - ally.hp == pytest.approx(3000 * rules.defence_factor(BOSS_STATS["defence"], 0.0, -0.3))


def test_extra_crit_chance_counts_for_that_hit_only(knowledge, monkeypatch):
    options = {"crit_chance": 0.5, "roll": 1.0, "affinity": NEUTRAL}
    crit = flagged_hit(knowledge, monkeypatch, {"increase_critical_hit_chance": 0.5}, **options)
    assert crit == pytest.approx(3000 * 1.5 * AFTER_DEFENCE)
    _, battle, hero, boss, context = flagged_battle(knowledge, monkeypatch, **options)
    battle.deal_damage({**HIT, "count": 40, "damage_params": {"increase_critical_hit_chance": 0.5}}, context, boss, [])
    assert battle.hits == {"critical": 40}
    battle.hits.clear()
    battle.deal_damage({**HIT, "count": 40}, context, boss, [])
    assert battle.hits.get("normal")


@pytest.mark.parametrize("params", [{"is_fixed": True}, {"does_not_count_as_hit": True}])
def test_fixed_damage_and_damage_that_isnt_a_hit_stay_out_of_the_hit_statistics(knowledge, monkeypatch, params):
    _, battle, _, boss, context = flagged_battle(knowledge, monkeypatch)
    battle.deal_damage({**HIT, "damage_params": params}, context, boss, [])
    assert battle.hits == {}
    battle.deal_damage(HIT, context, boss, [])
    assert battle.hits == {"critical": 1}


def test_a_fixed_hit_does_not_set_off_passives_that_need_a_crit(knowledge, monkeypatch):
    on_crit = {**effect("ApplyBuff", "Owner", statuses=[("IncreaseAttack25", 1)], condition="isCritical"), "passive": True,
               "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}
    _, battle, hero, boss, context = flagged_battle(knowledge, monkeypatch)
    hero.passives.append(on_crit)
    battle.deal_damage({**HIT, "damage_params": FIXED}, context, boss, [])
    assert not hero.has("IncreaseAttack")
    battle.deal_damage(HIT, context, boss, [])
    assert hero.has("IncreaseAttack")


@pytest.mark.parametrize("params, share", [
    ({"is_fixed": True}, AFTER_DEFENCE),
    ({"is_fixed": True, "hit_type": "critical", "element_relation": -1}, AFTER_DEFENCE),
    ({"element_relation": 0, "hit_type": "critical"}, 1.5 * AFTER_DEFENCE),
    ({"element_relation": 0, "defence_modifier": -1}, 1.0),
])
def test_the_bosses_damage_estimate_follows_the_hits_own_settings(knowledge, monkeypatch, params, share):
    _, battle, hero, boss, _ = flagged_battle(knowledge, monkeypatch)
    hero.skills[0].effects = [{**HIT, "damage_params": params}]
    assert battle.potential_damage(hero, hero.skills[0], boss) == pytest.approx(3000 * share)


def test_the_bosses_damage_estimate_counts_the_attackers_ignore_def(knowledge, monkeypatch):
    _, battle, hero, boss, _ = flagged_battle(knowledge, monkeypatch, **ORDINARY)
    hero.stats["ignore_defence"] = 0.2
    hero.skills[0].effects = [{**HIT, "damage_params": {"defence_modifier": -0.3}}]
    expected = 3000 * rules.defence_factor(BOSS_STATS["defence"], 0.0, -0.5)
    assert battle.potential_damage(hero, hero.skills[0], boss) == pytest.approx(expected)


def test_a_file_without_damage_settings_says_to_refresh(knowledge):
    old = simulate(knowledge, runs=1)
    assert old["hit_types"]
    assert any("damage settings" in note and "refresh_knowledge" in note for note in old["assumed"])
    knowledge.raw["skills"]["31"]["effects"][0]["damage_params"] = {"defence_modifier": -0.3}
    assert not any("damage settings" in note for note in simulate(knowledge, runs=1)["assumed"])


def test_damage_over_time_runs_its_changes_in_one_pass_and_ignores_def(knowledge):
    _, battle, hero, boss, _ = one_battle(knowledge)
    boss.passives = [change("ChangeCalculatedDamage", "100", "AfterDamageCalculated"),
                     change("ChangeDamageMultiplier", "-0.5*DMG_MUL", "BeforeDamageCalculated")]
    assert battle.receive_fixed(boss, hero, 1000, "ContinuousDamage5p", False) == pytest.approx((1000 + 100) * 0.5)


def test_a_once_per_turn_mastery_hits_once_however_many_hits_set_it_off(knowledge):
    state = with_warmaster(knowledge)
    knowledge.raw["skills"]["500163"]["effects"][0].update(
        unique=False, condition="isOwnerProduceRelatedEffect&&!relationTargetIsAlly&&canUniqueApplyForTargetCurrentTurn")
    knowledge.raw["skills"]["11"]["effects"][0]["count"] = 3
    team = [{"champion": "Poisoner", "priority": ["A1"], "never": ["A2", "A3"]}]
    result = battle_sim.simulate_clan_boss(knowledge, state, team, "Nightmare", "Void", runs=1, boss_turn_limit=4)
    turns = [entry for entry in result["timeline"] if entry["who"] == "Poisoner" and entry["skill"] == "A1 Jab"]
    assert turns
    for entry in turns:
        assert len([event for event in entry["events"] if event.startswith("Warmaster")]) == 1
    assert not any("Warmaster" in item for item in result["not_simulated"].get("Poisoner", []))


def test_relation_variables_name_the_hit_target(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    assert battle_sim.Resolver(battle, hero, boss, context).value("relationTargetIsAlly") == 0
    assert battle_sim.Resolver(battle, hero, hero, context).value("relationTargetIsAlly") == 1
    assert battle_sim.Resolver(battle, hero, boss, context).value("REL_TRG_HP") == boss.max_hp
    assert battle_sim.Resolver(battle, hero, boss, context, related_producer=boss).value("relationProducerIsAlly") == 0


def test_a_random_hit_count_above_a_wave_means_each_enemy_once(knowledge):
    knowledge.raw["skills"]["11"]["effects"][0].update(target="RandomEnemy", count=20)
    _, battle, hero, boss, _ = one_battle(knowledge)
    context = battle_sim.SkillContext(hero, hero.skills[0], boss)
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [boss], notes := [])
    assert len([note for note in notes if "Demon Lord" in note]) == 1


def test_masteries_in_an_older_knowledge_file_are_reported(knowledge):
    state = json.loads(json.dumps(STATE))
    state["champions"][0]["masteries"] = ["500163"]
    result = battle_sim.simulate_clan_boss(knowledge, state, [{"champion": "Poisoner"}], "Nightmare", "Void", runs=1, boss_turn_limit=2)
    assert any("predates" in item for item in result["not_simulated"]["Poisoner"])


def test_turn_variables_know_whose_turn_it_is(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    battle.turn_owner = boss
    assert battle_sim.Resolver(battle, hero, None, context).value("isOwnersTurn") == 0
    assert battle_sim.Resolver(battle, hero, None, context).value("isAllyTurn") == 0
    battle.turn_owner = hero
    assert battle_sim.Resolver(battle, hero, None, context).value("isOwnersTurn") == 1


def test_an_active_set_grants_its_skill(knowledge):
    knowledge.raw["set_skills"] = {"Poison": [{"pieces": 4, "skill_id": 600001}]}
    knowledge.raw["skills"]["600001"] = skill("Toxic", targets=None, effects=[{
        **effect("ApplyDebuff", "RelationTarget", statuses=[("ContinuousDamage025p", 2)], chance=1.0,
                 condition="isOwnerProduceRelatedEffect"),
        "id": 6000011, "passive": True, "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]},
    }])
    state = json.loads(json.dumps(STATE))
    state["champions"][2]["calculated_stats"]["sets"] = [
        {"set": "Poison", "name": "Toxic", "pieces": 4, "active": True, "series": False, "skill_effect": True}]
    result = battle_sim.simulate_clan_boss(knowledge, state, [{"champion": "Tank"}], "Nightmare", "Void", runs=1, boss_turn_limit=4)
    assert result["debuffs"]["ContinuousDamage025p"]["landed"] > 0
    assert "Tank" not in result["not_simulated"]


def test_a_blessing_grants_the_skill_for_the_highest_grade_reached(knowledge):
    knowledge.raw["blessing_skills"] = {"1301": [{"grade": 1, "skill_id": 700101}, {"grade": 4, "skill_id": 700104}]}
    for skill_id, name in (("700101", "Blessed I"), ("700104", "Blessed IV")):
        knowledge.raw["skills"][skill_id] = skill(name, targets=None, effects=[{**effect("Heal", "Owner", "1"), "passive": True}])
    sim = battle_sim.Simulator(knowledge, STATE)
    champion = {"blessing_id": "1301", "awakening_level": 3}
    assert {p["skill_name"] for p in sim.blessing_passives(champion)} == {"Blessed I"}
    assert {p["skill_name"] for p in sim.blessing_passives({**champion, "awakening_level": 6})} == {"Blessed IV"}
    assert sim.blessing_passives({**champion, "awakening_level": 0}) == []


def test_immunities_come_only_from_the_immune_to_sentences(knowledge):
    knowledge.raw["skills"]["904"]["description"] = (
        "Decreases the damage the Demon Lord receives from [Poison] debuffs.\n\nImmune to [Stun] and [Freeze] debuffs.")
    immune = battle_sim.Simulator(knowledge, STATE).immunities(knowledge.types[9000])
    assert {"Stun", "Freeze"} <= immune
    assert "ContinuousDamage" not in immune


def test_a_passive_tied_to_one_effect_fires_only_after_that_effect(knowledge):
    knowledge.raw["skills"]["11"]["effects"][0]["id"] = 111
    knowledge.raw["skills"]["13"] = skill("Rally [P]", targets=None, effects=[{
        **effect("ApplyBuff", "Owner", statuses=[("IncreaseAttack25", 1)]), "passive": True,
        "relation": {"effect_id": 999, "kinds": [], "phases": ["AfterDamageDealt"]}}])
    _, battle, hero, boss, context = one_battle(knowledge)
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [boss], [])
    assert not hero.has("IncreaseAttack")
    hero.passives[0]["relation"]["effect_id"] = 111
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [boss], [])
    assert hero.has("IncreaseAttack")


def test_a_damage_passive_changes_only_the_damage_kinds_it_names(knowledge):
    knowledge.raw["skills"]["904"]["effects"] = [{
        **effect("ChangeDamageMultiplier", "Owner", "-0.9*DMG_MUL", condition="ownerIsRelatedEffectTarget"),
        "passive": True, "relation": {"effect_id": None, "kinds": ["ContinuousDamage"], "phases": ["BeforeDamageCalculated"]}}]
    _, battle, hero, boss, _ = one_battle(knowledge)
    assert battle.passive_damage(hero, boss, 1000, HIT, False, kind="Damage") == pytest.approx(1000)
    assert battle.passive_damage(hero, boss, 1000, None, False, kind="ContinuousDamage") == pytest.approx(100)


def test_a_passive_hit_on_its_owner_sees_the_attacker_and_the_damage(knowledge):
    sim = battle_sim.Simulator(knowledge, STATE)
    owner, attacker = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}]))
    attacker.statuses.append(battle_sim.Status("Invisible2", 2, attacker, True))
    battle = battle_sim.Battle(sim, [owner, attacker], 1, record=False)
    passive = battle_sim.Skill("P", "passive", 0, 0, 0, None, [])
    context = battle_sim.SkillContext(actor=owner, skill=passive, chosen=attacker, passive=True, owner_produces=False,
                                      dealt=1234.0)
    resolver = battle_sim.Resolver(battle, owner, owner, context)
    assert resolver.call("RelationProducerHasEffectOfKind", ["Invisible_KindId"]) == 1.0
    assert resolver.value("DEALT_DMG") == 1234.0


def test_a_selected_removal_takes_only_the_listed_statuses_and_moves_each_one_on(knowledge):
    knowledge.raw["status_effects"] = {"ContinuousDamage5p": {"id": 80}, "DecreaseAttack50": {"id": 140}}
    sim = battle_sim.Simulator(knowledge, STATE)
    owner, enemy = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}]))
    battle = battle_sim.Battle(sim, [owner, enemy], 1, record=False)
    for name in ("ContinuousDamage5p", "DecreaseAttack50", "ContinuousDamage5p"):
        owner.statuses.append(battle_sim.Status(name, 2, enemy, False))
    remove = {**effect("RemoveDebuff", "Owner"), "id": 7, "passive": True,
              "params": {"UnapplyStatusEffectParams.Count": "-1", "UnapplyStatusEffectParams.UnapplyMode": "Selected",
                         "UnapplyStatusEffectParams.StatusEffectTypeIds": "80"}}
    move = {**effect("ApplyDebuff", "AllEnemies", statuses=[("ContinuousDamage5p", 2)]), "id": 8, "passive": True,
            "condition": "relationTypeId==ContinuousDamage5p",
            "relation": {"effect_id": 7, "kinds": [], "phases": ["AfterEffectUnappliedFromHero"]}}
    passive = battle_sim.Skill("Enemy of Mortality", "passive", 0, 0, 0, None, [remove, move])
    context = battle_sim.SkillContext(actor=owner, skill=passive, chosen=owner, passive=True)
    applied = []
    real = battle.apply_effect
    battle.apply_effect = lambda e, *rest: applied.append(e["id"]) if e["id"] == 8 else real(e, *rest)
    real(remove, context, [owner], [enemy], [])
    assert [s.name for s in owner.statuses] == ["DecreaseAttack50"]
    assert applied == [8, 8]


def test_type_and_count_checks_on_the_target(knowledge):
    sim = battle_sim.Simulator(knowledge, STATE)
    owner, target = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}]))
    battle = battle_sim.Battle(sim, [owner, target], 1, record=False)
    target.statuses += [battle_sim.Status("ContinuousDamage5p", 2, owner, False),
                        battle_sim.Status("ContinuousDamage025p", 2, owner, False)]
    context = battle_sim.SkillContext(actor=owner, skill=battle_sim.Skill("A1", "A1", 0, 0, 0, None, []), chosen=target)
    resolver = battle_sim.Resolver(battle, owner, target, context)
    assert resolver.call("TargetHasEffectOfType", ["ContinuousDamage025p"]) == 1.0
    assert resolver.call("TargetHasEffectOfType", ["Burn"]) == 0.0
    assert resolver.call("EffectsAppliedOnTargetCountOfKind", ["ContinuousDamage_KindId"]) == 2.0


def test_trial_conditions_read_the_hitters_buffs_and_rule_out_ally_attacks(knowledge):
    sim = battle_sim.Simulator(knowledge, STATE)
    owner, hitter = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}]))
    battle = battle_sim.Battle(sim, [owner, hitter], 1, record=False)
    hitter.statuses += [battle_sim.Status("BlockDebuff", 2, hitter, True), battle_sim.Status("IncreaseAttack25", 2, hitter, True)]
    context = battle_sim.SkillContext(actor=owner, skill=battle_sim.Skill("P", "passive", 0, 0, 0, None, []), chosen=hitter,
                                      passive=True, owner_produces=False)
    resolver = battle_sim.Resolver(battle, owner, owner, context)
    condition = ("RelationProducerHasEffectOfKind(BlockDebuff_KindId)&&RelationProducerBuffCount>=2&&"
                 "((effectThatCausedRelationSkillKindId!=TeamAttack_KindId)||producerIdThatCausedRelationSkill==1)&&"
                 "!relatedEffectIsInCounterattack")
    assert battle_sim.formula.run(condition, resolver) == 1.0


def test_relation_target_is_boss(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    assert battle_sim.Resolver(battle, hero, boss, context).value("relationTargetIsBoss") == 1.0
    assert battle_sim.Resolver(battle, hero, hero, context).value("relationTargetIsBoss") == 0.0


def test_the_clever_brain_prefers_a_kill_then_low_hp_and_debuffs_and_skips_a_wasted_hit(knowledge):
    sim = battle_sim.Simulator(knowledge, STATE)
    a, b = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}]))
    battle = battle_sim.Battle(sim, [a, b], 1, record=False)
    skill = battle_sim.Skill("Bite", "A1", 0, 0, 0, "Target", [effect("Damage", "Target", "1*ATK")])
    battle.potential_damage = lambda actor, s, target: 100.0
    for f in (a, b):
        f.stats["health"] = f.hp = 1000.0
        f.affinity = None
    # Equal targets: the first one wins the tie.
    assert battle.clever_target(a, skill, [a, b]) is a
    b.statuses.append(battle_sim.Status("DecreaseDefence60", 2, a, False))
    assert battle.clever_target(a, skill, [a, b]) is b
    a.hp = 50.0  # 100 potential > 1.2 x 50: Decisive Blow, and low HP adds 80 - 5
    assert battle.clever_score(a, skill, a) == pytest.approx(10 + 150 + 75)
    a.statuses.append(battle_sim.Status("Unkillable", 1, a, True))
    assert battle.clever_score(a, skill, a) == pytest.approx(10 + 150 + 75 - 250)
    assert battle.clever_target(a, skill, [a, b]) is b


def veil_battle(knowledge):
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    a, b, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}, {"champion": "Poisoner"}])
                                + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [a, b, boss], 1, record=False)
    battle.potential_damage = lambda actor, s, target: 100.0
    for f in (a, b):
        f.stats["health"] = f.hp = 1000.0
        f.affinity = None
    return battle, a, b, boss


def test_a_skill_aimed_at_alive_enemies_skips_a_hidden_champion(knowledge):
    battle, a, b, boss = veil_battle(knowledge)
    stun = battle_sim.Skill("A1", "Crush", 0, 0, 0, "AliveEnemies", [effect("Damage", "Target", "1*ATK")])
    # The Clever brain would take b (debuffed); under Perfect Veil or Veil it takes a instead.
    b.statuses.append(battle_sim.Status("DecreaseDefence60", 2, a, False))
    assert battle.pick_target(boss, stun, [boss], [a, b]) is b
    b.statuses.append(battle_sim.Status("Invisible2", 2, b, True))
    assert battle.pick_target(boss, stun, [boss], [a, b]) is a
    b.statuses[-1] = battle_sim.Status("Invisible1", 2, b, True)
    assert battle.pick_target(boss, stun, [boss], [a, b]) is a
    # Skills that name hidden enemies as fair targets, or all enemies, still take b.
    seeing = battle_sim.Skill("A1", "Crush", 0, 0, 0, "AliveEnemiesIncludeInvisible", [effect("Damage", "Target", "1*ATK")])
    assert battle.pick_target(boss, seeing, [boss], [a, b]) is b
    every = battle_sim.Skill("A1", "Crush", 0, 0, 0, "AllEnemies", [effect("Damage", "Target", "1*ATK")])
    assert battle.pick_target(boss, every, [boss], [a, b]) is b
    # With every enemy hidden, the brain chooses among all of them.
    a.statuses.append(battle_sim.Status("Invisible2", 2, a, True))
    assert battle.pick_target(boss, stun, [boss], [a, b]) is b


def test_aoe_hits_and_their_debuff_still_land_on_a_hidden_champion(knowledge):
    battle, a, b, boss = veil_battle(knowledge)
    a.statuses.append(battle_sim.Status("Invisible2", 2, a, True))
    for f in (a, b):
        f.stats["health"] = f.hp = 1e9
    second = {**effect("Damage", "AllEnemies", "1*ATK"), "id": 72}
    debuff = {**effect("ApplyDebuff", "RelationTarget", statuses=[("DecreaseAttack25", 2)], chance=1),
              "relation": {"effect_id": 72, "kinds": [], "phases": ["AfterDamageDealt"]}}
    # Unresistable, so the debuff's reach and not the RES roll is under test.
    belittle = battle_sim.Skill("A2", "Belittle", 0, 3, 0, "AliveEnemies",
                                [effect("Damage", "AllEnemies", "2*ATK"), second, debuff],
                                description="This debuff cannot be resisted.")
    battle.use_skill(boss, belittle, [])
    assert a.hp < 1e9 and b.hp < 1e9
    assert a.has("DecreaseAttack") and b.has("DecreaseAttack")


def test_a_champion_does_not_choose_a_hidden_enemy(knowledge):
    battle, a, b, boss = veil_battle(knowledge)
    bite = battle_sim.Skill("A1", "Bite", 0, 0, 0, "AliveEnemies", [effect("Damage", "Target", "1*ATK")])
    a.statuses.append(battle_sim.Status("Invisible2", 2, a, True))
    assert battle.pick_target(boss, bite, [boss], [a, b]) is b
    # The same holds from the team's side: the first living enemy that isn't hidden.
    assert battle.pick_target(a, bite, [a, b], [a, b]) is b


# Area bonuses (observatory): the account holds the level, the knowledge file the value per level.

AREA_TABLE = {"Speed": [{"value": 2, "absolute": True}, {"value": 4, "absolute": True}],
              "Health": [{"value": 0.02, "absolute": False}, {"value": 0.04, "absolute": False}],
              "CriticalDamage": [{"value": 0.03, "absolute": False}, {"value": 0.06, "absolute": False}],
              "IgnoreDefence": [{"value": 0.02, "absolute": False}]}


def with_area_bonuses(tmp_path, table=True):
    data = json.loads(json.dumps(KNOWLEDGE))
    if table:
        data["area_bonuses"] = {"AllianceBoss": AREA_TABLE, "Hydra": AREA_TABLE, "DoomTower": AREA_TABLE}
    (tmp_path / "data" / "knowledge").mkdir(parents=True)
    (tmp_path / "data" / "knowledge" / "knowledge.json").write_text(json.dumps(data), encoding="utf-8")
    state = json.loads(json.dumps(STATE))
    # A base C.DMG of 50% (total 100%), so a percent that wrongly scaled from the base would show.
    state["champions"][0]["calculated_stats"]["base"]["critical_damage"] = 0.5
    state["area_bonuses"] = {"AllianceBoss": {"Speed": 2, "Health": 1, "CriticalDamage": 2, "IgnoreDefence": 1},
                             "DoomTower": {"Speed": 1}}
    return Knowledge.load(tmp_path), state


def test_the_area_bonus_for_the_fights_area_adds_to_the_champions_stats(tmp_path):
    knowledge, state = with_area_bonuses(tmp_path)
    poisoner = battle_sim.Simulator(knowledge, state).team_fighters([{"champion": "Poisoner"}])[0]
    assert poisoner.stats["speed"] == pytest.approx(200 + 4)  # level 2: +4 SPD, flat
    assert poisoner.stats["health"] == pytest.approx(40000 + 15000 * 0.02)  # level 1: 2% of base HP
    assert poisoner.stats["critical_damage"] == pytest.approx(1.0 + 0.06)  # a fraction stat adds as it is
    assert poisoner.stats["ignore_defence"] == pytest.approx(0.02)


def test_another_areas_bonus_does_not_count(tmp_path):
    knowledge, state = with_area_bonuses(tmp_path)
    sim = battle_sim.Simulator(knowledge, state)
    sim.area = "Hydra"  # the account has Clan Boss and Doom Tower levels, both with values, but no Hydra levels
    assert sim.team_fighters([{"champion": "Poisoner"}])[0].stats["speed"] == pytest.approx(200)
    assert "Area bonus" not in sim.missing


def test_a_level_beyond_the_table_is_reported_not_guessed(tmp_path):
    knowledge, state = with_area_bonuses(tmp_path)
    state["area_bonuses"]["AllianceBoss"]["Speed"] = 3  # the table has two levels
    sim = battle_sim.Simulator(knowledge, state)
    poisoner = sim.team_fighters([{"champion": "Poisoner"}])[0]
    assert poisoner.stats["speed"] == pytest.approx(200)
    assert poisoner.stats["health"] == pytest.approx(40000 + 15000 * 0.02)  # the other stats still count
    assert sim.missing["Area bonus"] == {"AllianceBoss Speed area bonus level 3"}


def test_an_area_bonus_without_its_values_is_reported_not_guessed(tmp_path):
    knowledge, state = with_area_bonuses(tmp_path, table=False)
    sim = battle_sim.Simulator(knowledge, state)
    assert sim.team_fighters([{"champion": "Poisoner"}])[0].stats["speed"] == pytest.approx(200)
    assert any("predates area bonus values" in item for item in sim.missing["Area bonus"])


# Passives set off by being hit, and a guardian that shields its allies and reflects damage (Stoneguard's shape)


def passive(kind, target, multiplier=None, condition=None, phase="AfterDamageDealt", kinds=("Damage",), effect_id=None,
            chance=None, statuses=(), damage_params=None, effect_no=None):
    made = {**effect(kind, target, multiplier, statuses=statuses, chance=chance, condition=condition), "passive": True,
            "id": effect_no, "relation": {"effect_id": effect_id, "kinds": list(kinds), "phases": [phase]}}
    if damage_params:
        made["damage_params"] = damage_params
    return made


ALLY_HIT = "relationTargetIsAlly&&!relationProducerIsAlly&&!ownerIsRelatedEffectTarget"
OWNER_HIT = "ownerIsRelatedEffectTarget&&!relationProducerIsAlly"
REFLECT_PARAMS = {"hit_type": "normal", "is_fixed": True, "does_not_count_as_hit": True}
GUARD = [
    passive("ChangeDamageMultiplier", "RelationProducer", "-0.15*DMG_MUL", ALLY_HIT, "BeforeDamageCalculated", effect_no=91),
    passive("PassiveReflectDamage", "AllEnemies", "DMG_MUL/0.85*0.15", ALLY_HIT, damage_params=REFLECT_PARAMS, effect_no=92),
    passive("ChangeDamageMultiplier", "RelationProducer", "-0.3*DMG_MUL", OWNER_HIT, "BeforeDamageCalculated", effect_no=93),
    passive("PassiveReflectDamage", "AllEnemies", "DMG_MUL/0.7*0.3", OWNER_HIT, damage_params=REFLECT_PARAMS, effect_no=94),
    passive("PassiveReflectDamage", "RelationTarget", "0.03*TRG_HP", kinds=(), effect_id=92, chance=0.3,
            damage_params={"is_fixed": True}, effect_no=95),
    passive("PassiveReflectDamage", "RelationTarget", "0.03*TRG_HP", kinds=(), effect_id=94, chance=0.3,
            damage_params={"is_fixed": True}, effect_no=96),
]
REFLECT_CAP = passive("ChangeDamageMultiplier", "Owner", "-(DMG_MUL-75000)",
                      "reletionEffectScalesByTargetHp&&DMG_MUL>=75000&&REL_PRODUCER_RARITY>=4", "BeforeDamageCalculated",
                      kinds=("PassiveReflectDamage",))  # the game's cap also lists Damage; this one tells reflects apart
BOSS_HIT = {"kind": "Damage", "target": "Target", "multiplier": "1*ATK", "id": 9901}


def guarded_battle(knowledge, monkeypatch, team=("Tank", "Guardian"), guard=None, text=""):
    """The team and the boss, built from the knowledge file: the Guardian has the guard passives (its skill text ends
    with `text`); the boss caps reflected damage that scales by its HP at 75,000. No damage roll, and rolls of 0.99 (no
    crits, no 30% procs)."""
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    monkeypatch.setattr(rules, "is_resisted", lambda accuracy, resistance, rng: False)
    knowledge.raw["skills"]["41"] = skill("Smash", effects=[effect("Damage", multiplier="1*ATK")])
    knowledge.raw["skills"]["42"] = skill("Stoneguard [P]", targets=None, effects=guard if guard is not None else GUARD,
                                          description="If there are multiple Champions on the team with this skill, "
                                                      "only one will activate. " + text)
    knowledge.raw["skills"]["908"] = skill("Reflect cap", targets=None, effects=[REFLECT_CAP])
    guardian_type = champion_type(4, "Guardian", [41, 42], rarity="Epic")
    knowledge.raw["champion_types"].append(guardian_type)
    knowledge.types[4] = guardian_type
    knowledge.types[9000]["skill_ids"] = knowledge.types[9000]["skill_ids"] + [908]
    state = json.loads(json.dumps(STATE))
    state["champions"].append(champion("4", 4, "Guardian", 160, health=60000))
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    fighters = sim.fresh_copy(sim.team_fighters([{"champion": name} for name in team]) + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, fighters, 1, record=False)
    battle.rng.random = lambda: 0.99
    return sim, battle, {f.name: f for f in fighters}


def boss_hits(battle, fighters, name):
    """The boss hits one champion for a base 1,000; returns the damage that champion took and the turn's notes."""
    boss, target = fighters["Demon Lord"], fighters[name]
    before, notes = target.hp, []
    battle.deal_damage(BOSS_HIT, battle_sim.SkillContext(boss, boss.skills[0], target), target, notes)
    return before - target.hp, notes


TANK_HIT = 1000 * rules.defence_factor(1500)


def test_a_passive_set_off_by_a_hit_on_its_owner_lands_on_the_attacker(knowledge, monkeypatch):
    caustic = passive("ApplyDebuff", "RelationProducer", condition=OWNER_HIT, statuses=[("ContinuousDamage5p", 2)], chance=1.0)
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[caustic])
    boss_hits(battle, fighters, "Guardian")
    poison = [s for s in fighters["Demon Lord"].statuses if s.name == "ContinuousDamage5p"]
    assert len(poison) == 1 and poison[0].producer is fighters["Guardian"]
    assert not fighters["Guardian"].has("ContinuousDamage")


def test_an_allys_guard_cuts_the_hit_before_def_and_the_guardian_takes_its_own_cut(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.85)
    # The Guardian's own 30% only, not the 15% it gives its allies on top.
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(1000 * 0.7 * rules.defence_factor(1500))


def test_a_bystanders_damage_change_needs_a_condition_about_its_ally(knowledge, monkeypatch):
    blanket = passive("ChangeDamageMultiplier", "Owner", "-0.5*DMG_MUL", "!relationProducerIsAlly", "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[blanket])
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT)


def test_a_bystanders_triggered_passive_needs_a_condition_about_its_ally(knowledge, monkeypatch):
    poison = passive("ApplyDebuff", "RelationProducer", condition="!relationProducerIsAlly",
                     statuses=[("ContinuousDamage5p", 2)], chance=1.0)
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[poison])
    boss_hits(battle, fighters, "Tank")
    assert not fighters["Demon Lord"].has("ContinuousDamage")
    boss_hits(battle, fighters, "Guardian")
    assert fighters["Demon Lord"].has("ContinuousDamage")


def test_a_damage_change_on_the_hit_champion_sees_itself_as_the_allied_target(knowledge, monkeypatch):
    own = passive("ChangeDamageMultiplier", "Owner", "-0.5*DMG_MUL", "relationTargetIsAlly&&ownerIsRelatedEffectTarget",
                  "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[own])
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(1000 * 0.5 * rules.defence_factor(1500))


def test_reflect_reaches_only_enemies_under_the_owners_hp_burn(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    guardian, tank, boss = fighters["Guardian"], fighters["Tank"], fighters["Demon Lord"]
    boss_hits(battle, fighters, "Tank")
    assert guardian.damage_dealt == 0
    boss.statuses.append(battle_sim.Status("Burn", 2, tank, False))  # someone else's Burn doesn't count
    boss_hits(battle, fighters, "Tank")
    assert guardian.damage_dealt == 0
    boss.statuses.append(battle_sim.Status("Burn", 2, guardian, False))
    _, notes = boss_hits(battle, fighters, "Tank")
    # 15% of the hit's 1,000 before the guard's cut, credited to the Guardian; the reflect itself meets no DEF.
    assert guardian.damage_dealt == pytest.approx(150)
    assert notes[-1] == "Stoneguard [P] Demon Lord 150"
    guardian.damage_dealt = 0
    boss_hits(battle, fighters, "Guardian")
    assert guardian.damage_dealt == pytest.approx(300)


def test_reflect_reads_the_hit_before_def_and_damage_taken_changes_not_the_hp_lost(knowledge, monkeypatch):
    knowledge.raw["status_effects"] = STATUS_TYPES
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    guardian, tank = fighters["Guardian"], fighters["Tank"]
    fighters["Demon Lord"].statuses.append(battle_sim.Status("Burn", 2, guardian, False))
    tank.statuses.append(battle_sim.Status("ReduceDamageTaken15", 2, tank, True))
    taken, _ = boss_hits(battle, fighters, "Tank")
    # The Tank lost the hit after DEF (TANK_HIT), less the guard's 15% and less its ReduceDamageTaken15 buff's 15%.
    assert taken == pytest.approx(TANK_HIT * 0.85 * 0.85)
    assert guardian.damage_dealt == pytest.approx(150)


def test_reflected_damage_ignores_the_owners_own_damage_changes(knowledge, monkeypatch):
    boost = passive("ChangeDamageMultiplier", "Owner", "DMG_MUL", "isOwnerProduceRelatedEffect", "BeforeDamageCalculated",
                    kinds=())
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=GUARD + [boost])
    fighters["Demon Lord"].statuses.append(battle_sim.Status("Burn", 2, fighters["Guardian"], False))
    boss_hits(battle, fighters, "Tank")
    assert fighters["Guardian"].damage_dealt == pytest.approx(150)


def test_a_reflect_sets_off_its_max_hp_extra_which_the_boss_caps(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    guardian, boss = fighters["Guardian"], fighters["Demon Lord"]
    boss.statuses.append(battle_sim.Status("Burn", 2, guardian, False))
    battle.rng.random = lambda: 0.0  # every 30% chance comes up; the boss can't crit (0% C.RATE)
    _, notes = boss_hits(battle, fighters, "Tank")
    # 3% of 50M is 1.5M; the boss caps it at 75,000, and nothing (DEF included) takes more off.
    assert notes[-2:] == ["Stoneguard [P] Demon Lord 150", "Stoneguard [P] Demon Lord 75000"]
    assert guardian.damage_dealt == pytest.approx(150 + 75000)
    _, notes = boss_hits(battle, fighters, "Guardian")
    assert notes[-1] == "Stoneguard [P] Demon Lord 75000"


def test_reflects_are_no_longer_listed_as_not_simulated(knowledge, monkeypatch):
    sim, _, _ = guarded_battle(knowledge, monkeypatch)
    assert not any("Stoneguard" in item for item in sim.missing.get("Guardian", set()))


def test_relation_target_checks_read_the_hits_target(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    boss.statuses.append(battle_sim.Status("Burn", 2, hero, False))
    resolver = battle_sim.Resolver(battle, hero, hero, context, relation_target=boss)
    assert resolver.call("RelationTargetHasEffectOfKind", ["Burn"]) == 1.0
    assert resolver.call("TargetHasEffectOfKind", ["Burn"]) == 0.0
    assert resolver.value("relationTargetIsAlly") == 0.0


def holders(fighters, status):
    return sorted(name for name, fighter in fighters.items() if fighter.has(status))


def test_a_passive_aimed_at_the_relation_target_lands_on_the_champion_hit(knowledge, monkeypatch):
    ally_hit = passive("ApplyBuff", "RelationTarget", condition="relationTargetIsAlly&&!ownerIsRelatedEffectTarget",
                       statuses=[("Counterattack", 2)])
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[ally_hit])
    boss_hits(battle, fighters, "Tank")
    assert holders(fighters, "Counterattack") == ["Tank"]
    own_hit = passive("ApplyBuff", "RelationTarget", condition="ownerIsRelatedEffectTarget", statuses=[("Counterattack", 2)])
    fighters["Guardian"].passives = [own_hit]
    fighters["Tank"].statuses = []
    boss_hits(battle, fighters, "Guardian")
    assert holders(fighters, "Counterattack") == ["Guardian"]


def test_relation_producer_on_the_owners_own_hit_stays_on_the_owner(knowledge, monkeypatch):
    rally = passive("ApplyBuff", "RelationProducer", condition="isOwnerProduceRelatedEffect",
                    statuses=[("IncreaseAttack25", 2)], chance=1.0)
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[rally])
    guardian, boss = fighters["Guardian"], fighters["Demon Lord"]
    battle.deal_damage({**BOSS_HIT, "id": 9902}, battle_sim.SkillContext(guardian, guardian.skills[0], boss), boss, [])
    assert holders(fighters, "IncreaseAttack") == ["Guardian"]


def test_only_the_first_living_holder_of_an_only_one_skill_works(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    tank, guardian, boss = fighters["Tank"], fighters["Guardian"], fighters["Demon Lord"]
    tank.passives = tank.passives + list(guardian.passives)  # a second Stoneguard, in slot 1
    boss.statuses += [battle_sim.Status("Burn", 2, tank, False), battle_sim.Status("Burn", 2, guardian, False)]
    taken, _ = boss_hits(battle, fighters, "Guardian")
    # The Tank's copy runs: the Guardian is an ally hit (15% off, 15% reflected by the Tank), not a guard hit (30%).
    assert taken == pytest.approx(TANK_HIT * 0.85)
    assert (tank.damage_dealt, guardian.damage_dealt) == (pytest.approx(150), 0)
    tank.alive = False
    taken, _ = boss_hits(battle, fighters, "Guardian")
    assert taken == pytest.approx(TANK_HIT * 0.7)
    assert guardian.damage_dealt == pytest.approx(300)


def test_the_same_damage_change_on_several_teammates_counts_once_per_hit(knowledge, monkeypatch):
    # The Hydra heads' AoE cut: each carries it, aimed at all allies; one hit loses 10% once, not 10% per carrier.
    cut = passive("ChangeDamageMultiplier", "RelationTarget", "-0.1*DMG_MUL",
                  "relatedEffectIsAoe&&relationTargetIsAlly&&!relationProducerIsAlly", "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[cut])
    tank, boss = fighters["Tank"], fighters["Demon Lord"]
    tank.passives = tank.passives + [cut]
    aoe = {**BOSS_HIT, "target": "AllEnemies", "id": 9903}
    before = tank.hp
    battle.deal_damage(aoe, battle_sim.SkillContext(boss, boss.skills[0], tank), tank, [])
    assert before - tank.hp == pytest.approx(TANK_HIT * 0.9)


def test_producer_is_related_effect_target_follows_the_hits_target(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    guardian, tank, boss = fighters["Guardian"], fighters["Tank"], fighters["Demon Lord"]
    context = battle_sim.SkillContext(guardian, battle_sim.Skill("P", "P", 0, 0, 0, None, []), boss, passive=True,
                                      owner_produces=False, relation_target=tank)
    assert battle_sim.Resolver(battle, guardian, boss, context).value("producerIsRelatedEffectTarget") == 0.0
    context.relation_target = guardian
    assert battle_sim.Resolver(battle, guardian, boss, context).value("producerIsRelatedEffectTarget") == 1.0


def test_a_bystander_ignores_a_condition_that_only_negates_the_ally_check(knowledge, monkeypatch):
    cut = passive("ChangeDamageMultiplier", "Owner", "-0.5*DMG_MUL", "!relationTargetIsAlly||!relationProducerIsAlly",
                  "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[cut])
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT)


def test_a_once_per_target_passive_checks_the_same_target_it_records(knowledge, monkeypatch):
    # A once-per-target extra hit on every enemy, set off by the owner's hits: the boss takes it once per turn, even
    # when the second hit that sets it off lands on someone else.
    extra = passive("Damage", "AllEnemies", "0.1*ATK", "isOwnerProduceRelatedEffect&&canUniqueApplyForTargetCurrentTurn")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[extra])
    guardian, tank, boss = fighters["Guardian"], fighters["Tank"], fighters["Demon Lord"]
    context = battle_sim.SkillContext(guardian, guardian.skills[0], boss)
    notes = []
    battle.deal_damage({**BOSS_HIT, "id": 9904}, context, boss, notes)
    battle.deal_damage({**BOSS_HIT, "id": 9904}, context, tank, notes)
    assert [note for note in notes if note.startswith("Stoneguard")] == [f"Stoneguard [P] Demon Lord {round(300 * AFTER_DEFENCE)}"]


def test_hp_perc_is_a_share_of_max_hp(knowledge, monkeypatch):
    fortress = passive("PassiveReflectDamage", "RelationProducer", "0.30*DEALT_DMG",
                       "ownerIsRelatedEffectTarget&&!relationProducerIsAlly&&HP_PERC>0.5")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[fortress])
    guardian = fighters["Guardian"]
    taken, _ = boss_hits(battle, fighters, "Guardian")
    assert guardian.damage_dealt == pytest.approx(0.3 * taken)
    guardian.damage_dealt, guardian.hp = 0, guardian.max_hp * 0.4
    boss_hits(battle, fighters, "Guardian")
    assert guardian.damage_dealt == 0


def test_a_reflect_sets_off_no_hit_passive(knowledge, monkeypatch):
    sting = passive("ApplyBuff", "Owner", condition="ownerIsRelatedEffectTarget", kinds=(), statuses=[("Counterattack", 2)])
    warmaster = passive("Damage", "RelationTarget", "0.04*TRG_HP", "isOwnerProduceRelatedEffect&&!relationTargetIsAlly",
                        "AfterEffectProcessedOnTarget", kinds=())
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=GUARD + [warmaster])
    guardian, boss = fighters["Guardian"], fighters["Demon Lord"]
    boss.passives = boss.passives + [sting]
    boss.statuses.append(battle_sim.Status("Burn", 2, guardian, False))
    boss_hits(battle, fighters, "Tank")
    assert guardian.damage_dealt == pytest.approx(150)  # the reflect alone: no Warmaster after it
    assert not boss.has("Counterattack")


def test_target_hp_perc_is_a_share_of_the_targets_max_hp(knowledge, monkeypatch):
    # An extra heal for a target below half HP, as the game data writes it (TRG_HP_PERC<=0.5).
    _, battle, fighters = guarded_battle(knowledge, monkeypatch)
    guardian, tank = fighters["Guardian"], fighters["Tank"]
    mend = effect("Heal", "Target", "1000", condition="TRG_HP_PERC<=0.5")
    context = battle_sim.SkillContext(guardian, guardian.skills[0], tank)
    for share, healed in ((0.6, 0), (0.4, 1000)):
        tank.hp = tank.max_hp * share
        battle.apply_effect(mend, context, [guardian, tank], [fighters["Demon Lord"]], [])
        assert tank.hp - tank.max_hp * share == pytest.approx(healed)


# Poison activation and Poison Sensitivity

# The game's UNM Clan Boss cap on 5% Poison: 50,000 a tick, or 50,000 per turn left on every 5% Poison when activated.
DETONATION_CAP = ("-(DMG_MUL-(!relatedEffectWasDetonated*50000+relatedEffectWasDetonated*"
                  "(TotalTurnLeftForEffectOfKindOnOwner(ContinuousDamage025p)*25000+"
                  "TotalTurnLeftForEffectOfKindOnOwner(ContinuousDamage5p)*50000)))")
SENSITIVITY_TYPES = {"IncreasePoisoning25": {"id": 500, "effect": {
    "kind": "IncreasePoisoning", "multiplier": "CALCULATED_DMG*0.25", "condition": "ownerIsRelatedEffectTarget",
    "relation": {"kinds": ["ContinuousDamage"], "phases": ["BeforeDamageDealt"]}}}}
ACTIVATE_TEXT = ("Attacks all enemies. Instantly activates all [Poison] debuffs on enemies under 4 or more debuffs.")


def poison_battle(knowledge):
    knowledge.raw["skills"]["905"]["effects"][0].update(
        multiplier=DETONATION_CAP,
        condition="relatedStatusEffectTypeId==ContinuousDamage5p&&DMG_MUL>=0")
    knowledge.raw["status_effects"] = SENSITIVITY_TYPES
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, medic, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}, {"champion": "Medic"}])
                                       + [sim.boss_fighter(stage, None)])
    return battle_sim.Battle(sim, [hero, medic, boss], 1, record=False), hero, medic, boss


def activate(battle, actor, boss, text=ACTIVATE_TEXT, chance=None):
    detonate = effect("DetonateContinuousDamage", "AllEnemies", chance=chance)
    skill = battle_sim.Skill("A2", "Design", 102702, 3, 0, "AliveEnemies", [detonate], description=text)
    notes = []
    battle.apply_effect(detonate, battle_sim.SkillContext(actor, skill, boss), [actor], [boss], notes)
    return notes


def test_poison_sensitivity_adds_its_share_of_the_capped_tick(knowledge):
    battle, hero, _, boss = poison_battle(knowledge)
    assert battle.receive_fixed(boss, hero, boss.max_hp * 0.05, "ContinuousDamage5p", False) == pytest.approx(50000)
    boss.statuses.append(battle_sim.Status("IncreasePoisoning25", 2, hero, False))
    assert battle.receive_fixed(boss, hero, boss.max_hp * 0.05, "ContinuousDamage5p", False) == pytest.approx(62500)
    # Only damage of the kinds its relation names: an HP Burn tick isn't Poison.
    assert battle.sensitivity(boss, hero, 75000, "AoEContinuousDamage", "Burn") == 0


def test_activation_deals_every_tick_left_capped_as_one_and_removes_the_poisons(knowledge):
    battle, hero, medic, boss = poison_battle(knowledge)
    boss.statuses += [battle_sim.Status("ContinuousDamage5p", 1, medic, False),
                      battle_sim.Status("ContinuousDamage5p", 2, hero, False),
                      battle_sim.Status("IncreasePoisoning25", 2, hero, False),
                      battle_sim.Status("Burn", 2, medic, False)]
    notes = activate(battle, hero, boss)
    # Three ticks left (1 + 2) at the 50,000 cap each, plus Poison Sensitivity: one line, as recorded fights show.
    assert notes == ["poison activation 187500"]
    assert medic.damage_dealt == pytest.approx(187500) and hero.damage_dealt == 0  # the oldest Poison's placer
    assert [s.name for s in boss.statuses] == ["IncreasePoisoning25", "Burn"]  # HP Burn isn't activated


def test_a_second_hp_burn_merges_into_the_first_and_ticks_once(knowledge):
    # Recorded fights never showed two HP Burns on one fighter: one placed onto a burning fighter kept the longer
    # duration, and one placed by another champion passed to that champion.
    battle, hero, medic, boss = poison_battle(knowledge)
    burn = {"name": "Burn", "turns": 3, "unresistable_condition": "1"}
    battle.place_status(burn, False, None, battle_sim.SkillContext(hero, hero.skills[0], boss), boss, [])
    battle.place_status({**burn, "turns": 2}, False, None, battle_sim.SkillContext(medic, medic.skills[0], boss), boss, [])
    assert [(s.name, s.turns, s.producer) for s in boss.statuses] == [("Burn", 3, medic)]
    notes = []
    battle.tick_statuses(boss, notes)
    assert notes == [f"HP Burn {round(boss.max_hp * 0.03)}"]  # one tick of 3% (this boss has no cap)
    assert hero.damage_dealt == 0 and medic.damage_dealt == pytest.approx(boss.max_hp * 0.03)


def test_activation_waits_for_the_debuff_count_its_text_names(knowledge):
    battle, hero, _, boss = poison_battle(knowledge)
    boss.statuses += [battle_sim.Status("ContinuousDamage5p", 2, hero, False) for _ in range(3)]
    assert activate(battle, hero, boss) == []
    assert hero.damage_dealt == 0 and len(boss.statuses) == 3
    boss.statuses.append(battle_sim.Status("DecreaseDefence60", 2, hero, False))
    assert activate(battle, hero, boss) == ["poison activation 300000"]  # 6 ticks left, no sensitivity
    # A skill without the gate activates whatever the count.
    boss.statuses = [battle_sim.Status("ContinuousDamage5p", 1, hero, False)]
    assert activate(battle, hero, boss, text="Instantly activates all [Poison] debuffs on all enemies.") == [
        "poison activation 50000"]


def test_an_activation_of_hp_burn_is_reported_not_simulated(knowledge):
    battle, hero, medic, boss = poison_battle(knowledge)
    boss.statuses += [battle_sim.Status("ContinuousDamage5p", 2, hero, False), battle_sim.Status("Burn", 2, medic, False)]
    assert activate(battle, hero, boss, text="If a target is already under a [HP Burn] debuff, instantly detonates "
                                             "all stacks of any [HP Burn] debuff on that target.") == []
    assert hero.damage_dealt == 0 and len(boss.statuses) == 2
    assert any("DetonateContinuousDamage" in item for item in battle.sim.missing[hero.name])


def test_stone_skin_conditions_read_the_targets_stone_skin(knowledge):
    battle, hero, _, boss = poison_battle(knowledge)
    resolver = battle_sim.Resolver(battle, hero, boss, None)
    assert resolver.call("TargetHasEffectOfKind", ["StoneSkin_KindId"]) == 0.0
    boss.statuses.append(battle_sim.Status("SimpleStoneSkin", 2, boss, True))
    assert resolver.call("TargetHasEffectOfKind", ["StoneSkin_KindId"]) == 1.0


def test_without_a_cap_activation_deals_each_poisons_remaining_ticks(knowledge):
    battle, hero, medic, _ = poison_battle(knowledge)
    medic.statuses += [battle_sim.Status("ContinuousDamage5p", 2, hero, False),
                       battle_sim.Status("ContinuousDamage025p", 3, hero, False)]
    # No caps on a champion: 2 ticks of 5% and 3 of 2.5% of its max HP.
    assert activate(battle, hero, medic, text="Instantly activates all [Poison] debuffs on all enemies.") == [
        f"poison activation {round(medic.max_hp * (2 * 0.05 + 3 * 0.025))}"]
    assert medic.hp == pytest.approx(medic.max_hp * (1 - 0.175)) and not medic.statuses


def test_poisons_on_a_dead_target_are_not_activated(knowledge):
    battle, hero, medic, _ = poison_battle(knowledge)
    medic.statuses.append(battle_sim.Status("ContinuousDamage5p", 2, hero, False))
    medic.alive = False
    # Rot Away: its hit can kill the target before the activation on that same target ("Target" isn't filtered).
    rot = effect("DetonateContinuousDamage", "Target")
    skill = battle_sim.Skill("A3", "Rot Away", 18103, 3, 0, "AliveEnemies", [rot],
                             description="Attacks 1 enemy. Instantly activates all [Poison] debuffs on the target.")
    notes = []
    battle.apply_effect(rot, battle_sim.SkillContext(hero, skill, medic), [hero], [medic], notes)
    assert notes == [] and [s.name for s in medic.statuses] == ["ContinuousDamage5p"] and hero.damage_dealt == 0


def test_an_activation_chance_is_rolled_per_target(knowledge, monkeypatch):
    battle, hero, medic, boss = poison_battle(knowledge)
    text = "Instantly activates all [Poison] debuffs on all enemies."
    boss.statuses.append(battle_sim.Status("ContinuousDamage5p", 1, hero, False))
    monkeypatch.setattr(battle.rng, "random", lambda: 0.5)
    assert activate(battle, hero, boss, text=text, chance=0.4) == []
    assert boss.has("ContinuousDamage5p")
    assert activate(battle, hero, boss, text=text, chance=0.6) == ["poison activation 50000"]


def test_effects_tied_to_an_activation_reach_the_targets_it_reached(knowledge):
    # Deadly Catalyst: Block Revive on each enemy its Poison activation killed (relationTargetIsDead).
    battle, hero, medic, boss = poison_battle(knowledge)
    tank = battle_sim.Simulator(knowledge, STATE).team_fighters([{"champion": "Tank"}])[0]
    tank.hp = tank.max_hp
    medic.hp = 1000
    for victim in (medic, tank):
        victim.statuses.append(battle_sim.Status("ContinuousDamage5p", 2, hero, False))
    detonate = {**effect("DetonateContinuousDamage", "AllEnemies"), "id": 348043}
    seal = {**effect("ApplyDebuff", "RelationTarget", statuses=[("BlockRevive", -1)], condition="relationTargetIsDead"),
            "id": 348044, "relation": {"effect_id": 348043, "kinds": [], "phases": ["AfterEffectProcessedOnTarget"]}}
    skill = battle_sim.Skill("A3", "Catalyst", 348040, 4, 0, "AliveEnemies", [detonate, seal],
                             description="Attacks all enemies. Instantly activates all [Poison] debuffs on all enemies.")
    context = battle_sim.SkillContext(hero, skill, tank)  # the skill's chosen target survives
    for each in (detonate, seal):
        battle.apply_effect(each, context, [hero], [medic, tank], [])
    assert not medic.alive and medic.has("BlockRevive")
    assert tank.alive and not tank.has("BlockRevive")


# Poison placement


def test_a_debuff_effects_count_places_that_many_each_rolled_on_its_own(knowledge, monkeypatch):
    battle, hero, medic, _ = poison_battle(knowledge)
    stab = effect("ApplyDebuff", "Target", statuses=[("ContinuousDamage5p", 2)], chance=0.5, count=3)
    rolls = iter([0.1, 0.9, 0.2])
    monkeypatch.setattr(battle.rng, "random", lambda: next(rolls))
    battle.apply_effect(stab, battle_sim.SkillContext(hero, hero.skills[0], medic), [hero], [medic], [])
    assert [s.name for s in medic.statuses] == ["ContinuousDamage5p", "ContinuousDamage5p"]  # the second roll failed


@pytest.mark.parametrize("level, lands", [(3, True), (1, False)])
def test_a_passive_keeps_its_booked_effect_chance(knowledge, monkeypatch, level, lands):
    knowledge.raw["skills"]["32"] = skill("Caustic [P]", targets=None, bonuses=[("EffectChance", 0.1), ("EffectChance", 0.15)],
                                          effects=[{**effect("ApplyDebuff", "RelationProducer", statuses=[("ContinuousDamage5p", 2)],
                                                             chance=0.25, condition="ownerIsRelatedEffectTarget"),
                                                    "passive": True, "relation": {"effect_id": None, "kinds": ["Damage"],
                                                                                  "phases": ["AfterDamageDealt"]}}])
    knowledge.raw["champion_types"][2]["skill_ids"].append(32)
    state = json.loads(json.dumps(STATE))
    state["champions"][2]["skill_levels"] = {"31": 1, "32": level}
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    tank, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Tank"}]) + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [tank, boss], 1, record=False)
    monkeypatch.setattr(battle.rng, "random", lambda: 0.4)  # above the 25% base chance, below 25% + 10% + 15%
    monkeypatch.setattr(rules, "is_resisted", lambda *_: False)
    battle.fire(tank, battle_sim.HIT_PHASES, [], kinds={"Damage"}, other=boss, as_target=True, relation_target=tank)
    assert boss.has("ContinuousDamage5p") == lands


STACKING_TYPES = {**SENSITIVITY_TYPES,
                  "TimeBomb": {"id": 330, "effect": {"kind": "TimeBomb", "stack_count": 10}},
                  "ContinuousHeal15p": {"id": 30, "effect": {"kind": "ContinuousHeal", "stack_count": 10}},
                  "DecreaseDefence60": {"id": 151, "effect": {"kind": "StatusReduceDefence", "stack_count": 1}}}


def place(battle, actor, target, made, rolls=None, monkeypatch=None, enemies=None):
    if rolls is not None:
        rolls = iter(rolls)
        monkeypatch.setattr(battle.rng, "random", lambda: next(rolls))
    battle.apply_effect(made, battle_sim.SkillContext(actor, actor.skills[0], target), [actor], enemies or [target], [])


def test_a_count_on_random_enemies_picks_that_many_different_ones_once_each(knowledge):
    battle, hero, medic, boss = poison_battle(knowledge)
    tank = battle_sim.Simulator(knowledge, STATE).team_fighters([{"champion": "Tank"}])[0]
    spread = effect("ApplyDebuff", "RandomEnemy", statuses=[("ContinuousDamage5p", 2)], count=2)
    place(battle, hero, medic, spread, enemies=[medic, tank, boss])
    counts = sorted(sum(s.name == "ContinuousDamage5p" for s in f.statuses) for f in (medic, tank, boss))
    assert counts == [0, 1, 1]  # two different enemies, one Poison each, never two on one


def test_a_count_stacks_only_statuses_the_game_keeps_apart(knowledge, monkeypatch):
    knowledge.raw["status_effects"] = STACKING_TYPES
    battle, hero, medic, _ = poison_battle(knowledge)
    battle.sim.status_types = STACKING_TYPES
    bombs = effect("ApplyDebuff", "Target", statuses=[("TimeBomb", 2)], count=2)
    place(battle, hero, medic, bombs)
    assert [s.name for s in medic.statuses] == ["TimeBomb", "TimeBomb"]  # Bomb stack_count 10: two Bombs
    medic.statuses = []
    # Decrease DEF merges into one: a single 50% roll, not one per count (the second roll would have landed).
    weaken = effect("ApplyDebuff", "Target", statuses=[("DecreaseDefence60", 2)], chance=0.5, count=2)
    place(battle, hero, medic, weaken, rolls=[0.9, 0.1], monkeypatch=monkeypatch)
    assert medic.statuses == []


def test_a_buff_effects_count_stacks_only_continuous_heal(knowledge):
    knowledge.raw["status_effects"] = STACKING_TYPES
    battle, hero, medic, _ = poison_battle(knowledge)
    battle.sim.status_types = {**STACKING_TYPES, "IncreaseAttack25": {"id": 120, "effect": {"kind": "x", "stack_count": 1}}}
    place(battle, hero, medic, effect("ApplyBuff", "Target", statuses=[("ContinuousHeal15p", 2)], count=2))
    assert [s.name for s in medic.statuses] == ["ContinuousHeal15p", "ContinuousHeal15p"]  # Clan Mentor: 2 heals
    medic.statuses = []
    place(battle, hero, medic, effect("ApplyBuff", "Target", statuses=[("IncreaseAttack25", 2)], count=2))
    assert [s.name for s in medic.statuses] == ["IncreaseAttack25"]


def test_a_passive_set_off_by_a_reflect_keeps_its_booked_effect_chance(knowledge, monkeypatch):
    reflect = passive("PassiveReflectDamage", "AllEnemies", "DMG_MUL/0.7*0.3", OWNER_HIT, damage_params=REFLECT_PARAMS,
                      effect_no=94)
    follow = passive("ApplyDebuff", "RelationTarget", kinds=(), effect_id=94, chance=0.25,
                     statuses=[("ContinuousDamage5p", 2)], effect_no=97)
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[reflect, follow])
    guardian, boss = fighters["Guardian"], fighters["Demon Lord"]
    for each in guardian.passives:
        each["chance_bonus"] = 0.25  # booked, as passives_for gives it
    boss.statuses.append(battle_sim.Status("Burn", 2, guardian, False))
    battle.rng.random = lambda: 0.4  # above the 25% base chance, below 25% + 25%
    boss_hits(battle, fighters, "Guardian")
    assert boss.has("ContinuousDamage5p")


def test_a_count_on_random_allies_picks_that_many_different_ones(knowledge):
    knowledge.raw["status_effects"] = STACKING_TYPES
    battle, hero, medic, _ = poison_battle(knowledge)
    battle.sim.status_types = STACKING_TYPES
    tank = battle_sim.Simulator(knowledge, STATE).team_fighters([{"champion": "Tank"}])[0]
    # Two random allies get one heal over time each, even though Continuous Heal stacks apart on one target.
    mend = effect("ApplyBuff", "RandomAlly", statuses=[("ContinuousHeal15p", 2)], count=2)
    battle.apply_effect(mend, battle_sim.SkillContext(hero, hero.skills[0], hero), [hero, medic, tank], [], [])
    counts = sorted(sum(s.name == "ContinuousHeal15p" for s in f.statuses) for f in (hero, medic, tank))
    assert counts == [0, 1, 1]


def test_a_damage_count_on_a_random_enemy_hits_one_target_that_many_times(knowledge, monkeypatch):
    battle, hero, medic, _ = poison_battle(knowledge)
    tank = battle_sim.Simulator(knowledge, STATE).team_fighters([{"champion": "Tank"}])[0]
    tank.hp = tank.max_hp
    hits = []
    monkeypatch.setattr(battle, "receive", lambda target, dealer, amount: hits.append(target.name) or 0.0)
    battle.apply_effect(effect("Damage", "RandomEnemy", "1*ATK", count=2),
                        battle_sim.SkillContext(hero, hero.skills[0], medic), [hero], [medic, tank], [])
    assert len(hits) == 2 and len(set(hits)) == 1


# Damage the boss deals: cuts on the receiving side, stat decreases, counters, and hit types taken away


def test_a_negated_owner_check_marks_a_cut_on_damage_taken(knowledge, monkeypatch):
    # Blastproof's shape: "!isOwnerProduceRelatedEffect" is about damage its owner takes, not damage it deals.
    cut = passive("ChangeDamageMultiplier", "Owner", "-0.05*DMG_MUL",
                  "ownerIsRelatedEffectTarget&&!isOwnerProduceRelatedEffect", "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[cut])
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(1000 * 0.95 * rules.defence_factor(1500))


ABYSS_TEXT = ("Attacks 1 enemy 2 times. Each hit decreases the target's ATK by 5% (stacks up to 25%). Each hit also "
              "increases this Champion's ATK by 5% (stacks up to 50%).")


def abyss_battle(knowledge, text=ABYSS_TEXT, multiplier="0.05*TRG_B_ATK"):
    """The Poisoner's A1 hits twice and takes `multiplier` of the boss's stat per hit; the boss's base ATK is 1,000."""
    knowledge.raw["skills"]["11"] = skill("Abyss", description=text, effects=[
        {**effect("Damage", multiplier="1*ATK", count=2), "id": 111},
        {**effect("DestroyStats", "RelationTarget", multiplier),
         "relation": {"effect_id": 111, "kinds": [], "phases": ["AfterDamageDealt"]}}])
    return one_battle(knowledge)


def test_each_hit_takes_its_share_of_the_targets_base_stat_up_to_the_texts_cap(knowledge):
    sim, battle, hero, boss, _ = abyss_battle(knowledge)
    battle.use_skill(hero, hero.skills[0], [])
    assert boss.stats["attack"] == pytest.approx(900)  # two hits, 5% of the base 1,000 each
    assert boss.stat("attack") == pytest.approx(900)
    battle.use_skill(hero, hero.skills[0], [])
    battle.use_skill(hero, hero.skills[0], [])
    assert boss.stats["attack"] == pytest.approx(750)  # stops at 25%, the ATK sentence's cap (not the 50%)
    assert "Poisoner" not in sim.missing


def test_a_stat_decrease_without_a_cap_in_its_text_is_reported_not_guessed(knowledge):
    sim, battle, hero, boss, _ = abyss_battle(knowledge, text="Attacks 1 enemy 2 times. Decreases the target's ATK.")
    battle.use_skill(hero, hero.skills[0], [])
    assert boss.stats["attack"] == pytest.approx(1000)
    assert any("DestroyStats" in item for item in sim.missing["Poisoner"])


SINS_TEXT = "All allies receive 1% less damage for each turn taken by enemies and allies (stacks up to 15%)."
SINS = [
    passive("SetSpecificHeroCounter", "AllAllies", "TargetCounterWithId(Skill4Turns_Counter)+1", phase="AfterTurnStarted",
            kinds=(), effect_no=42),
    passive("ChangeDamageMultiplier", "RelationTarget", "-0.01*DMG_MUL*TargetCounterWithId(Skill4Turns_Counter)",
            "!relationProducerIsAlly", "BeforeDamageCalculated", effect_no=41),
]


def turns_start(battle, fighters, turns):
    for _ in range(turns):
        for fighter in fighters.values():
            battle.fire(fighter, battle_sim.TURN_START_PHASES, [])


def test_a_turn_counter_cuts_the_damage_every_ally_takes(knowledge, monkeypatch):
    # For My Sins: every turn's start adds 1 to each ally's counter; a hit on any ally loses 1% per count.
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=SINS, text=SINS_TEXT)
    turns_start(battle, fighters, 3)
    assert fighters["Tank"].counters == {"Skill4Turns_Counter": 3}
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.97)


def test_a_cut_that_grows_with_a_count_stops_at_the_texts_cap(knowledge, monkeypatch):
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=SINS, text=SINS_TEXT)
    turns_start(battle, fighters, 40)
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.85)


@pytest.mark.parametrize("text", [
    # Overlay / Wrath of the Slain: the cap is a sentence of its own after the damage sentence.
    "All allies receive 1% less damage for each turn taken. Stacks up to 15%.",
    # Sky Rupture: DMG, not "damage".
    "Decreases the DMG all allies take by 1% for each turn (stacks up to 15%).",
    # Great Purge: C. DMG, then the cap as a sentence of its own.
    "All allies take 1% less C. DMG for each turn taken. Stacks up to 15%.",
    # A capital letter's full stop doesn't end the sentence: the damage word before "C." holds for the cap after it.
    "All allies receive 1% less damage from C. RATE hits for each turn (stacks up to 15%).",
    # The cap after a blank line still belongs to the damage sentence.
    "All allies receive 1% less damage for each turn taken. \r\n\r\nStacks up to 15%.",
    # "DEF." ends a sentence (only a lone capital's full stop doesn't): the DEF cap isn't the damage sentence's.
    "All allies receive 1% less damage for each turn (stacks up to 15%) and gain DEF. DEF stacks up to 50%.",
])
def test_a_damage_cap_is_read_from_the_texts_damage_sentence_in_every_wording(knowledge, monkeypatch, text):
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=SINS, text=text)
    turns_start(battle, fighters, 40)
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.85)
    assert not any("stacking cap" in item for item in sim.missing.get("Guardian", []))


def test_a_teammates_change_tied_to_its_own_effect_ignores_a_hit_on_an_ally(knowledge, monkeypatch):
    tied = {**SINS[1], "multiplier": "-0.5*DMG_MUL", "relation": {"effect_id": 77, "kinds": [], "phases": []}}
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[tied])
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT)


def test_a_bare_counter_reset_clears_only_the_counters_its_skill_names(knowledge, monkeypatch):
    # The reset's skill names Skill4Turns_Counter only: a counter with a longer id (Skill40...) or another name stays.
    reset = passive("SetSpecificHeroCounter", "Owner", "0", phase="HeroDead", kinds=(), effect_no=43)
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[SINS[0], reset], text=SINS_TEXT)
    guardian = fighters["Guardian"]
    guardian.counters = {"Skill4Turns_Counter": 7, "Skill4Immune_Counter": 1, "Skill40Turns_Counter": 2}
    battle.fire(guardian, battle_sim.DEATH_PHASES, [], kinds={"Damage"}, other=guardian, as_target=True)
    assert guardian.counters == {"Skill4Immune_Counter": 1, "Skill40Turns_Counter": 2}


def test_a_counter_set_on_the_attacker_reads_the_attackers_counter(knowledge, monkeypatch):
    # Losan's shape: a hit on the owner adds 1 to the attacker's counter only while that counter is 0.
    mark = passive("SetSpecificHeroCounter", "RelationProducer", "TargetCounterWithId(Hero4_Counter)+1",
                   "ownerIsRelatedEffectTarget&&!relationProducerIsAlly&&TargetCounterWithId(Hero4_Counter)==0")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[mark])
    fighters["Guardian"].counters = {"Hero4_Counter": 5}
    boss_hits(battle, fighters, "Guardian")
    boss_hits(battle, fighters, "Guardian")
    assert fighters["Demon Lord"].counters == {"Hero4_Counter": 1}
    assert fighters["Guardian"].counters == {"Hero4_Counter": 5}


def test_a_cut_per_hit_from_the_same_dealer_counts_earlier_hits_up_to_the_texts_cap(knowledge, monkeypatch):
    # Delay Death: 0.75% less per hit already taken from that enemy, up to 6%.
    delay = passive("ChangeDamageMultiplier", "Owner", "-(0.0075*sameRelationProducerDamageCount)*DMG_MUL",
                    "ownerIsRelatedEffectTarget&&!isOwnerProduceRelatedEffect", "BeforeDamageCalculated")
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[delay],
                                         text="Damage reduction stacks up to 6% for each enemy.")
    full = 1000 * rules.defence_factor(1500)
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(full)
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(full * 0.9925)
    for _ in range(10):
        boss_hits(battle, fighters, "Guardian")
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(full * 0.94)


def test_a_set_skill_counts_once_per_complete_set(knowledge, monkeypatch):
    # Defiant's 2-piece -15% from AoE, times sameSkillCount: 4 pieces are two sets.
    knowledge.raw["set_skills"] = {"Def": [{"pieces": 2, "skill_id": 600002}]}
    knowledge.raw["skills"]["600002"] = skill("Stalwart", targets=None, effects=[
        passive("ChangeDamageMultiplier", "Owner", "-0.15*DMG_MUL*sameSkillCount", "ownerIsRelatedEffectTarget",
                "BeforeDamageCalculated")])
    _, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[])
    sim = battle.sim
    tank_record = json.loads(json.dumps(sim.roster_champion("Tank")))
    tank_record["calculated_stats"]["sets"] = [
        {"set": "Def", "name": "Defiant", "pieces": 4, "active": True, "series": False, "skill_effect": True}]
    fighters["Tank"].passives = sim.set_passives(tank_record)
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.7)


NO_CRIT = passive("ExcludeHitType", "Owner",
                  condition="ownerIsRelatedEffectTarget&&!relationProducerIsAlly&&(relationProducerRaceId==Corrupted_Race)"
                            "||(relationProducerIsBoss)||(relationProducerIsMinion)",
                  phase="AfterDamageContextCreated")
NO_CRIT_TEXT = "Enemies from the Corrupted Alliance, Bosses and minions cannot land a critical hit on this Champion."


def test_a_passive_that_takes_crits_away_holds_for_every_boss_hit_while_its_owner_lives(knowledge, monkeypatch):
    # Evil's Nightmare's condition, read as the game reads it: "...||relationProducerIsBoss||..." holds for a boss's
    # hit on any of its owner's team, and the race it can't read doesn't matter then.
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[NO_CRIT], text=NO_CRIT_TEXT)
    fighters["Demon Lord"].stats["critical_chance"] = 1.0
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT)
    assert boss_hits(battle, fighters, "Guardian")[0] == pytest.approx(1000 * rules.defence_factor(1500))
    fighters["Guardian"].alive = False
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 1.5)
    assert "Guardian" not in sim.missing


def test_champions_hit_the_boss_normally_beside_a_passive_that_takes_boss_crits_away(knowledge, monkeypatch):
    # The same condition on a champion's own hit: no part holds, and no champion is a minion, so nothing is reported.
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[NO_CRIT], text=NO_CRIT_TEXT)
    tank, boss = fighters["Tank"], fighters["Demon Lord"]
    tank.stats["critical_chance"] = 1.0
    notes = []
    battle.deal_damage(BOSS_HIT, battle_sim.SkillContext(tank, tank.skills[0], boss), boss, notes)
    assert notes[0].startswith("crit Demon Lord")
    assert "Guardian" not in sim.missing


def test_a_hit_type_passive_whose_text_names_no_hit_type_is_reported(knowledge, monkeypatch):
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[NO_CRIT])
    fighters["Demon Lord"].stats["critical_chance"] = 1.0
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 1.5)
    assert any("ExcludeHitType" in item for item in sim.missing["Guardian"])


def test_without_crits_the_whole_roll_goes_to_the_next_hit_type():
    constants, _ = rules.gameplay_constants({})
    rng = random.Random()
    rng.random = lambda: 0.1
    assert rules.hit_type(1, 0.15, rng, constants) == rules.CRITICAL
    assert rules.hit_type(1, 0.15, rng, constants, can_crit=False) == rules.CRUSHING
    assert rules.hit_type(0, 1.0, rng, constants, can_crit=False) == rules.NORMAL


def test_a_percent_debuff_takes_its_share_of_the_stat_before_a_stat_decrease(knowledge):
    sim, battle, hero, boss, _ = abyss_battle(knowledge)
    for _ in range(3):
        battle.use_skill(hero, hero.skills[0], [])
    boss.statuses.append(battle_sim.Status("DecreaseAttack25", 2, hero, False))
    assert boss.stat("attack") == pytest.approx(500)  # 1,000 less 25% destroyed less 25% of the 1,000: they add


def test_each_hits_stat_decrease_lands_before_the_skills_next_hit(knowledge, monkeypatch):
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    sim, battle, hero, boss, _ = abyss_battle(knowledge, "Attacks 1 enemy 2 times. Each hit decreases the target's DEF "
                                                         "by 5% (Stacks up to 30%).", "0.05*TRG_B_DEF")
    hero.stats["critical_chance"] = 0.0
    battle.use_skill(hero, hero.skills[0], [])
    assert boss.stats["defence"] == pytest.approx(1350)
    first, second = 3000 * rules.defence_factor(1500), 3000 * rules.defence_factor(1425)
    assert hero.damage_dealt == pytest.approx(first + second)


def test_an_active_skills_hit_type_exclusion_is_reported(knowledge):
    knowledge.raw["skills"]["11"] = skill("Judgment", effects=[effect("Damage", multiplier="1*ATK"),
                                                               effect("ExcludeHitType", "Owner")])
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.use_skill(hero, hero.skills[0], [])
    assert any("ExcludeHitType" in item for item in sim.missing["Poisoner"])


def test_a_skill_with_two_hit_type_exclusions_is_reported_and_keeps_crits(knowledge, monkeypatch):
    # Two exclusions under a text naming only crits: which effect takes them away isn't in the data.
    own = passive("ExcludeHitType", "Owner", condition="relationProducerId==producerId", phase="AfterDamageContextCreated")
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[NO_CRIT, own], text=NO_CRIT_TEXT)
    fighters["Demon Lord"].stats["critical_chance"] = 1.0
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 1.5)
    assert any("ExcludeHitType" in item for item in sim.missing["Guardian"])


def test_a_hit_type_exclusion_whose_text_also_names_another_hit_type_is_reported(knowledge, monkeypatch):
    # Demon Slayer's text: no crits on its owner, and no weak hits of its own; one effect can't be tied to either.
    text = NO_CRIT_TEXT + " This Champion cannot land weak hits on Bosses."
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=[NO_CRIT], text=text)
    fighters["Demon Lord"].stats["critical_chance"] = 1.0
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 1.5)
    assert any("ExcludeHitType" in item for item in sim.missing["Guardian"])


def test_a_text_cap_on_something_other_than_damage_does_not_cap_a_damage_change(knowledge, monkeypatch):
    # By Fire Be Healed's shape: the text's only cap is on MAX HP, so the count-based cut runs uncapped and is reported.
    sim, battle, fighters = guarded_battle(knowledge, monkeypatch, guard=SINS,
                                           text="Each turn increases this Champion's MAX HP by 5% (stacks up to 25%).")
    turns_start(battle, fighters, 40)
    assert boss_hits(battle, fighters, "Tank")[0] == pytest.approx(TANK_HIT * 0.6)
    assert any("stacking cap" in item for item in sim.missing["Guardian"])


def test_a_set_skill_dealing_more_damage_counts_once_per_complete_set(knowledge, monkeypatch):
    # Zeal's shape: +3% damage per 25% HP left, times sameSkillCount; 4 pieces of a 2-piece set at full HP is +24%.
    knowledge.raw["set_skills"] = {"Zeal": [{"pieces": 2, "skill_id": 600003}]}
    knowledge.raw["skills"]["600003"] = skill("Zeal", targets=None, effects=[
        passive("ChangeDamageMultiplier", "Owner", "(DMG_MUL*HP_PERC/0.25*0.03)*sameSkillCount",
                "isOwnerProduceRelatedEffect&&!relationTargetIsAlly", "BeforeDamageCalculated")])
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    sim, battle, hero, boss, context = one_battle(knowledge)
    hero.stats["critical_chance"] = 0.0
    record = json.loads(json.dumps(sim.roster_champion("Poisoner")))
    record["calculated_stats"]["sets"] = [
        {"set": "Zeal", "name": "Zeal", "pieces": 4, "active": True, "series": False, "skill_effect": True}]
    hero.passives = sim.set_passives(record)
    battle.deal_damage(HIT, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * 1.24 * AFTER_DEFENCE)


def test_a_part_on_a_phase_that_is_not_simulated_is_named_with_its_phase(knowledge, monkeypatch):
    reset = passive("SetSpecificHeroCounter", "AllAllies", "0", phase="RoundFinished", kinds=())
    sim, _, _ = guarded_battle(knowledge, monkeypatch, guard=[SINS[0], reset], text=SINS_TEXT)
    assert "passive Stoneguard [P]: SetSpecificHeroCounter on RoundFinished (that phase isn't simulated)" in \
        sim.missing["Guardian"]


def test_when_neither_side_can_be_read_both_names_are_reported():
    with pytest.raises(formula.Unsupported) as raised:
        formula.run("first||second", Values())
    assert raised.value.name == "first, second"


def test_and_or_skip_a_side_they_cannot_read_only_when_the_other_side_decides():
    values = Values(known=1, zero=0)
    assert formula.run("unknown||known", values) == 1.0
    assert formula.run("unknown&&zero", values) == 0.0
    assert formula.run("zero&&unknown", values) == 0.0
    with pytest.raises(formula.Unsupported):
        formula.run("unknown||zero", values)
    with pytest.raises(formula.Unsupported):
        formula.run("unknown&&known", values)


# Brimstone (blessing) and Fire Mark

FIRE_MARK_TYPES = {"FireMark": {"id": 740, "effect": {
    "kind": "FireMark", "multiplier": "(0.2*(ownerId==targetId)+0.05)*TRG_HP", "target": "OwnerAllies",
    "condition": "skillProducerId==ownerId&&!skillIsDefault&&!skillCausedByEffect",
    "relation": {"effect_id": None, "kinds": [], "phases": ["AfterSkillUsed"]},
    "damage_params": {"defence_modifier": -1, "is_fixed": True}}}}
FIRE_MARK_CAP = {**effect("ChangeDamageMultiplier", "Owner", "-(DMG_MUL-250000)",
                          condition="reletionEffectScalesByTargetHp&&DMG_MUL>=250000"),
                 "passive": True, "relation": {"effect_id": None, "kinds": ["FireMark"], "phases": ["BeforeDamageCalculated"]}}
BRIMSTONE_ID = 700190


def brimstone_effect(effect_id, chance, level):
    condition = ("isOwnerProduceRelatedEffect&&!relationTargetIsAlly&&EnemyTeamAppliedEffectsTotalCountOfKind("
                 f"FireMark_KindId)==0&&ownersDoubleAscendLevel=={level}")
    return {**effect("ApplyDebuff", "RelationTarget", statuses=[("FireMark", 2)], chance=chance, condition=condition),
            "id": effect_id, "passive": True, "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}


def on_own_hit(kind, target="RelationTarget", effect_id=7001905, **options):
    """A blessing effect set off by its owner's hits."""
    return {**effect(kind, target, condition="isOwnerProduceRelatedEffect", **options), "id": effect_id, "passive": True,
            "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}


def fire_mark_battle(knowledge, awakening=5, roll=0.5, cap=True, effects=None):
    """The Poisoner with a Brimstone-like blessing (60% at awakening 5, sure at 6, cooldown 4; or `effects`), the Medic,
    and the boss; every random roll returns `roll`."""
    knowledge.raw["status_effects"] = FIRE_MARK_TYPES
    knowledge.raw["blessing_skills"] = {"4101": [{"grade": 1, "skill_id": BRIMSTONE_ID}, {"grade": 6, "skill_id": BRIMSTONE_ID}]}
    knowledge.raw["skills"][str(BRIMSTONE_ID)] = skill("Brimstone", 4, targets=None, effects=effects or [
        brimstone_effect(7001903, 0.6, 5), brimstone_effect(7001904, None, 6)])
    if cap:
        knowledge.raw["skills"]["907"] = skill("Infernal Resilience [P]", targets=None, effects=[FIRE_MARK_CAP])
        boss_type = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 9000)
        knowledge.types[9000] = {**boss_type, "skill_ids": boss_type["skill_ids"] + [907]}
    state = json.loads(json.dumps(STATE))
    state["champions"][0].update(blessing_id="4101", awakening_level=awakening)
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, medic, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}, {"champion": "Medic"}])
                                       + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [hero, medic, boss], 1, record=False)
    battle.rng.random = lambda: roll
    return battle, hero, medic, boss


def jab(battle, hero):
    battle.use_skill(hero, hero.skills[0], [])


def fire_marks(fighter):
    return [(s.name, s.turns, s.producer) for s in fighter.statuses if s.name == "FireMark"]


def test_brimstone_places_fire_mark_after_its_owners_hit_and_starts_its_cooldown(knowledge):
    battle, hero, _, boss = fire_mark_battle(knowledge)
    jab(battle, hero)
    assert fire_marks(boss) == [("FireMark", 2, hero)]
    assert hero.passive_cooldowns == {BRIMSTONE_ID: 4}
    # On cooldown it doesn't go off again, even with the mark gone.
    boss.statuses = []
    jab(battle, hero)
    assert fire_marks(boss) == []
    # The next run starts with the blessing ready.
    assert battle.sim.fresh_copy([hero])[0].passive_cooldowns == {}


def test_every_effect_a_hit_sets_off_runs_before_the_blessings_cooldown_starts(knowledge):
    battle, hero, _, boss = fire_mark_battle(knowledge, effects=[
        on_own_hit("ApplyDebuff", statuses=[("DecreaseDefence60", 2)], effect_id=7001906),
        on_own_hit("ApplyDebuff", statuses=[("FireMark", 2)], effect_id=7001907)])
    jab(battle, hero)
    assert sorted(s.name for s in boss.statuses) == ["DecreaseDefence60", "FireMark"]
    assert hero.passive_cooldowns == {BRIMSTONE_ID: 4}


@pytest.mark.parametrize("roll, cooldown", [(0.7, {}), (0.5, {BRIMSTONE_ID: 4})])
def test_a_blessing_hit_starts_the_cooldown_only_when_its_roll_passes(knowledge, roll, cooldown):
    battle, hero, _, _ = fire_mark_battle(knowledge, roll=roll, effects=[
        on_own_hit("Damage", multiplier="100", chance=0.6)])
    jab(battle, hero)
    assert hero.passive_cooldowns == cooldown


@pytest.mark.parametrize("roll, cooldown", [(0.15, {}), (0.05, {BRIMSTONE_ID: 4})])
def test_a_turn_meter_blessing_starts_the_cooldown_only_when_its_own_roll_passes(knowledge, roll, cooldown):
    battle, hero, _, _ = fire_mark_battle(knowledge, roll=roll, effects=[
        on_own_hit("IncreaseStamina", "Owner", multiplier="0.1*MAX_STAMINA", chance=0.1)])
    jab(battle, hero)
    assert hero.passive_cooldowns == cooldown


ROLLED = {
    "Damage": dict(target="Target", multiplier="100"),
    "ApplyDebuff": dict(target="Target", statuses=[("DecreaseDefence60", 1)]),
    "IncreaseStamina": dict(target="Owner", multiplier="0.1*MAX_STAMINA"),
    "ReduceStamina": dict(target="Target", multiplier="0.1*MAX_STAMINA"),
    "ExtraTurn": dict(target="Owner"),
    "DestroyStats": dict(target="Target", multiplier="0.05*TRG_B_ATK"),
    "PassiveReflectDamage": dict(target="Target", multiplier="DMG_MUL*0.3"),
    "DetonateContinuousDamage": dict(target="Target"),
}
ROLLED_TEXT = "Each hit decreases the target's ATK by 5% (stacks up to 25%). Instantly activates all [Poison] debuffs."


@pytest.mark.parametrize("roll, went_off", [(0.15, False), (0.05, True)])
@pytest.mark.parametrize("kind", sorted(ROLLED))
def test_an_effect_that_rolls_its_chance_goes_off_only_once_the_roll_passes(knowledge, kind, roll, went_off):
    battle, hero, _, boss = fire_mark_battle(knowledge, roll=roll)
    boss.statuses.append(battle_sim.Status("ContinuousDamage5p", 2, hero, False))
    rolled = {**effect(kind, chance=0.1, **ROLLED[kind]), "id": 7001911, "passive": True}
    blessing = battle_sim.Skill("P", "Blessing", 0, 0, 0, None, [rolled], description=ROLLED_TEXT)
    context = battle_sim.SkillContext(hero, blessing, boss, passive=True, hit_value=1000.0)
    battle.apply_effect(rolled, context, [hero], [boss], [])
    assert context.went_off is went_off


def test_a_skill_use_name_in_a_passive_is_reported_by_its_own_name(knowledge):
    # Harmonic Impulse's shape: !skillIsDefault on a passive, which has no skill use of its own to read.
    battle, hero, _, boss = fire_mark_battle(knowledge)
    impulse = {**effect("ReduceCooldown", "Owner", condition="ownerIsRelatedEffectTarget&&!skillIsDefault"),
               "id": 7001912, "passive": True}
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Harmonic Impulse", 0, 0, 0, None, [impulse]), boss,
                                      passive=True, owner_produces=False)
    battle.apply_effect(impulse, context, [hero], [boss], [])
    assert "Harmonic Impulse: condition uses skillIsDefault" in battle.sim.missing[hero.name]


@pytest.mark.parametrize("linked, cooldown", [(False, {}), (True, {BRIMSTONE_ID: 4})])
def test_a_blessing_effect_without_condition_or_tie_to_an_effect_does_not_start_the_cooldown(knowledge, linked, cooldown):
    knowledge.raw["skills"]["11"]["effects"][0]["id"] = 111
    fear = {**effect("ApplyDebuff", "RelationTarget", statuses=[("DecreaseDefence60", 1)]), "id": 7001908,
            "passive": True, "relation": {"effect_id": 111 if linked else None, "kinds": [], "phases": ["AfterDamageDealt"]}}
    battle, hero, _, boss = fire_mark_battle(knowledge, effects=[fear])
    jab(battle, hero)
    assert boss.has("DecreaseDefence60")  # it goes off either way
    assert hero.passive_cooldowns == cooldown


def test_a_blessing_debuff_tied_to_its_own_hit_never_lands_on_its_owner_when_the_owner_is_hit(knowledge):
    # Soul Reap's shape: [Fear] tied to the blessing's own damage effect, no condition.
    reap = {**effect("Damage", "AllEnemies", "100", condition="isOwnerProduceRelatedEffect"), "id": 7001909,
            "passive": True, "relation": {"effect_id": None, "kinds": [], "phases": ["AfterSkillUsed"]},
            "damage_params": {"is_fixed": True}}
    fear = {**effect("ApplyDebuff", "RelationTarget", statuses=[("Fear2", 1)]), "id": 7001910, "passive": True,
            "relation": {"effect_id": 7001909, "kinds": [], "phases": ["AfterDamageDealt"]}}
    battle, hero, _, boss = fire_mark_battle(knowledge, effects=[reap, fear])
    battle.use_skill(boss, boss.skills[1], [])  # the boss's AoE hits the owner
    assert not hero.has("Fear2")


def test_fire_mark_stops_once_its_holder_dies(knowledge):
    battle, hero, medic, boss = fire_mark_battle(knowledge, cap=False)
    medic.hp = medic.max_hp * 0.1
    medic.statuses += [battle_sim.Status("FireMark", 2, boss, False), battle_sim.Status("FireMark", 2, boss, False)]
    battle.use_skill(medic, medic.skills[1], [])
    assert not medic.alive
    assert hero.hp == pytest.approx(hero.max_hp * 0.95)  # the second mark on the dead holder did nothing


def test_a_blessing_effect_without_a_roll_starts_the_cooldown_once_its_condition_passes(knowledge):
    battle, hero, _, _ = fire_mark_battle(knowledge, effects=[on_own_hit("Heal", "Owner", multiplier="100")])
    jab(battle, hero)
    assert hero.passive_cooldowns == {BRIMSTONE_ID: 4}


def test_brimstone_does_not_place_a_second_fire_mark_on_the_enemy_team(knowledge):
    battle, hero, medic, boss = fire_mark_battle(knowledge)
    boss.statuses.append(battle_sim.Status("FireMark", 1, medic, False))
    jab(battle, hero)
    assert fire_marks(boss) == [("FireMark", 1, medic)]
    assert battle.tallies.get("FireMark") is None and hero.passive_cooldowns == {}


def test_brimstones_chance_follows_the_owners_awakening_level(knowledge):
    # A roll of 0.7 misses the 60% at awakening 5 but not the sure placement at 6.
    battle, hero, _, boss = fire_mark_battle(knowledge, awakening=5, roll=0.7)
    jab(battle, hero)
    assert fire_marks(boss) == []
    battle, hero, _, boss = fire_mark_battle(knowledge, awakening=6, roll=0.7)
    jab(battle, hero)
    assert fire_marks(boss) == [("FireMark", 2, hero)]


def test_a_failed_roll_leaves_brimstone_ready_but_a_resisted_mark_starts_its_cooldown(knowledge):
    battle, hero, _, boss = fire_mark_battle(knowledge, roll=0.7)
    jab(battle, hero)
    assert hero.passive_cooldowns == {} and battle.tallies["FireMark"].missed_chance == 1
    battle, hero, _, boss = fire_mark_battle(knowledge, roll=0.5)
    boss.stats["resistance"] = 10_000
    jab(battle, hero)
    assert fire_marks(boss) == [] and battle.tallies["FireMark"].resisted == 1
    assert hero.passive_cooldowns == {BRIMSTONE_ID: 4}


def test_brimstones_cooldown_counts_down_at_the_start_of_its_owners_turns(knowledge):
    battle, hero, _, boss = fire_mark_battle(knowledge)
    hero.turns_taken = 1
    hero.passive_cooldowns = {BRIMSTONE_ID: 4}
    for _ in range(3):
        battle.take_turn(hero)
    assert hero.passive_cooldowns == {BRIMSTONE_ID: 1} and fire_marks(boss) == []
    battle.take_turn(hero)  # ready again at the start of the 4th turn: the turn's hit places the mark
    assert fire_marks(boss) == [("FireMark", 2, hero)]


def test_fire_mark_hits_its_holder_after_a_skill_other_than_a1_capped_and_credited_to_its_placer(knowledge):
    battle, hero, _, boss = fire_mark_battle(knowledge)
    boss.statuses.append(battle_sim.Status("FireMark", 2, hero, False))
    notes = []
    battle.use_skill(boss, boss.skills[0], notes)  # A1: Fire Mark stays quiet
    assert hero.damage_dealt == 0 and not any(n.startswith("FireMark") for n in notes)
    battle.use_skill(boss, boss.skills[1], notes)  # A2: 25% of the boss's MAX HP, cut to the cap
    assert hero.damage_dealt == pytest.approx(250_000)
    assert "FireMark 250000 on Demon Lord" in notes


def test_without_a_cap_fire_mark_deals_a_quarter_of_its_holders_max_hp_and_5_percent_to_its_allies(knowledge):
    battle, hero, medic, boss = fire_mark_battle(knowledge, cap=False)
    medic.statuses.append(battle_sim.Status("FireMark", 2, boss, False))
    battle.use_skill(medic, medic.skills[1], [])  # Second Wind: no one to revive, but a skill other than A1
    assert medic.hp == pytest.approx(medic.max_hp * 0.75)
    assert hero.hp == pytest.approx(hero.max_hp * 0.95)
    assert boss.damage_dealt == pytest.approx(medic.max_hp * 0.25 + hero.max_hp * 0.05)


# DEF changes, stat changes and hero counters (Back to the Abyss, Helmsmasher, Slayer, Caustic Blood, Evil's Nightmare)


def defence_battle(knowledge, monkeypatch, passives=(), effects=None, text=""):
    """The Poisoner (3,000 ATK, no crits, no roll) with `passives` as a passive skill of its kit and `effects` (and
    `text`) as its A1; the boss has 1,500 DEF."""
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    if effects is not None:
        knowledge.raw["skills"]["11"] = skill("Abyss", effects=effects, description=text)
    if passives:
        knowledge.raw["skills"]["13"] = skill("Kit [P]", targets=None, effects=list(passives))
    sim, battle, hero, boss, context = one_battle(knowledge, STATUS_TYPES)
    hero.stats["critical_chance"] = 0.0
    return sim, battle, hero, boss, context


def test_a_hits_own_def_change_adds_to_its_ignore_def_when_its_condition_holds(knowledge, monkeypatch):
    # Back to the Abyss: the hit ignores 25%, and another 25% when the target is a boss (the race isn't read).
    tied = {**effect("ChangeDefenceModifier", "RelationTarget", "-0.25",
                     condition="(targetRaceId==Corrupted_Race)||(targetIsBoss)||(targetIsMinion)"),
            "relation": {"effect_id": 111, "kinds": [], "phases": ["BeforeDamageCalculated"]}}
    hit = {**effect("Damage", multiplier="1*ATK"), "id": 111, "damage_params": {"defence_modifier": -0.25}}
    sim, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch, effects=[hit, tied])
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.5))
    assert "Poisoner" not in sim.missing
    # Tied to another hit effect, it leaves this one alone.
    tied["relation"]["effect_id"] = 222
    sim, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch, effects=[hit, tied])
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.25))


SLAYER = passive("ChangeDefenceModifier", "RelationTarget", "-0.3",
                 "isOwnerProduceRelatedEffect&&!relationTargetIsAlly&&relatedEffectIsAoe", "BeforeDamageCalculated")
HELMSMASHER = passive("ChangeDefenceModifier", "RelationTarget", "-0.25", "isOwnerProduceRelatedEffect&&!relationTargetIsAlly",
                      "BeforeDamageCalculated", chance=1.0)
NEVER = passive("ChangeDefenceModifier", "RelationTarget", "-0.5", "isOwnerProduceRelatedEffect", "BeforeDamageCalculated",
                chance=0.0)


def test_the_dealers_def_change_passives_follow_their_condition_and_chance(knowledge, monkeypatch):
    sim, battle, hero, boss, context = defence_battle(knowledge, monkeypatch, passives=[SLAYER, HELMSMASHER, NEVER])
    battle.deal_damage({**HIT, "id": 1}, context, boss, [])  # single target: Helmsmasher only, Slayer needs AoE
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.25))
    hero.damage_dealt = 0.0
    battle.deal_damage({**HIT, "id": 2, "target": "AllEnemies"}, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.55))
    assert not any("ChangeDefenceModifier" in item for item in sim.missing.get("Poisoner", []))


def test_def_changes_stop_at_all_def_ignored(knowledge, monkeypatch):
    hit = {**effect("Damage", multiplier="1*ATK"), "id": 111, "damage_params": {"defence_modifier": -0.5}}
    wide = passive("ChangeDefenceModifier", "RelationTarget", "-0.8", "isOwnerProduceRelatedEffect", "BeforeDamageCalculated")
    _, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch, passives=[wide], effects=[hit])
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.damage_dealt == pytest.approx(3000)


def test_a_status_placed_by_the_producer_is_told_from_anothers(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    resolver = battle_sim.Resolver(battle, hero, boss, context)
    boss.statuses.append(battle_sim.Status("ContinuousDamage5p", 2, boss, False))
    assert resolver.call("TargetHasEffectOfKindPlacedByProducer", ["ContinuousDamage_KindId"]) == 0.0
    boss.statuses.append(battle_sim.Status("ContinuousDamage5p", 2, hero, False))
    assert resolver.call("TargetHasEffectOfKindPlacedByProducer", ["ContinuousDamage_KindId"]) == 1.0
    assert resolver.call("TargetHasEffectOfKindPlacedByProducer", ["AoEContinuousDamage_KindId"]) == 0.0


CAUSTIC = passive("PassiveChangeStats", "AllEnemies",
                  "-0.2*TRG_B_DEF*TargetHasEffectOfKindPlacedByProducer(ContinuousDamage_KindId)",
                  phase="AfterTurnStarted", kinds=(), effect_no=43)


def test_a_stat_change_lowers_def_while_its_owners_poison_is_on_and_adds_to_decrease_def(knowledge, monkeypatch):
    _, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch, passives=[CAUSTIC])
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert boss.stat("defence") == pytest.approx(1500)
    poison = battle_sim.Status("ContinuousDamage5p", 2, hero, False)
    boss.statuses.append(poison)
    assert boss.stat("defence") == pytest.approx(1500)  # read at the next turn's start
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert boss.stat("defence") == pytest.approx(1200)
    # Decrease DEF 60% takes its share of the 1,500, not of the 1,200: 1,500 - 900 - 300.
    boss.statuses.append(battle_sim.Status("DecreaseDefence60", 2, hero, False))
    assert boss.stat("defence") == pytest.approx(300)
    hero.alive = False
    assert boss.stat("defence") == pytest.approx(600)
    hero.alive = True
    boss.statuses.remove(poison)
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert boss.stat("defence") == pytest.approx(600)


STACKS = {**passive("PassiveChangeStats", "Producer", "0.05*B_ATK*HeroCounterWithId(3)",
                    "thereIsNoRelation||isOwnerProduceRelatedEffect&&relationSkillId==11", "AfterEffectProcessed",
                    kinds=("SetHeroCounter",)), "id": 44}


def stacking_battle(knowledge, monkeypatch, text=ABYSS_TEXT):
    """Back to the Abyss's ATK growth: each of A1's two hits adds 1 to hero counter 3, and the kit's stat change gives
    5% of B_ATK per count. The Poisoner's battle ATK is 3,000, its calculated base ATK 1,000."""
    hit = {**effect("Damage", multiplier="1*ATK", count=2), "id": 111}
    count = {**effect("SetHeroCounter", "Producer", "HeroCounterWithId(3)+1"),
             "relation": {"effect_id": 111, "kinds": [], "phases": ["AfterDamageDealt"]}}
    sim, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch, passives=[STACKS], effects=[hit, count], text=text)
    hero.base["attack"] = 1000.0
    return sim, battle, hero, boss


def test_each_hit_adds_to_the_hero_counter_and_the_next_skill_use_has_the_atk_it_gives(knowledge, monkeypatch):
    sim, battle, hero, boss = stacking_battle(knowledge, monkeypatch)
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.counters["hero:3"] == 2
    # 5% of the 3,000 battle ATK per count, not of the 1,000 base. A skill's hits share the value read before the first.
    assert hero.stat("attack") == pytest.approx(3300)
    assert hero.damage_dealt == pytest.approx(2 * 3000 * AFTER_DEFENCE)
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.damage_dealt == pytest.approx(2 * (3000 + 3300) * AFTER_DEFENCE)
    assert "Poisoner" not in sim.missing
    for _ in range(4):
        battle.use_skill(hero, hero.skills[0], [])
    assert hero.counters["hero:3"] == 12
    assert hero.stat("attack") == pytest.approx(4500)  # stops at the text's 50%


def test_the_atk_growths_cap_comes_from_the_kits_text(knowledge, monkeypatch):
    sim = battle_sim.Simulator(knowledge, STATE)
    knowledge.raw["skills"]["11"] = skill("Abyss", description=ABYSS_TEXT)
    knowledge.raw["skills"]["13"] = skill("Kit [P]", targets=None, effects=[STACKS])
    poisoner = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 1)
    capped = [p for p in sim.passives_for(poisoner) if p.get("id") == 44]
    assert capped[0]["stat_cap"] == pytest.approx(0.5)  # the "this Champion's ATK" sentence's, not the 25%
    knowledge.raw["skills"]["11"] = skill("Abyss", description="Attacks 1 enemy 2 times.")
    assert "stat_cap" not in [p for p in sim.passives_for(poisoner) if p.get("id") == 44][0]


NIGHTMARE_TEXT = "Activates Jab skill every fifth turn this Champion takes."
NIGHTMARE = [
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(2)+1", "isOwnersTurn", "AfterTurnStarted", kinds=(),
            effect_no=41),
    passive("ActivateSkill", "Producer", None, "HeroCounterWithId(2)==5", "AfterEffectProcessed", kinds=(), effect_id=41),
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(2)*0", "HeroCounterWithId(2)==5", "TurnFinished", kinds=()),
]


def test_an_activated_skill_runs_at_the_start_of_every_fifth_turn(knowledge, monkeypatch):
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    knowledge.raw["skills"]["13"] = skill("Evil's Nightmare [P]", targets=None, effects=NIGHTMARE,
                                          description=NIGHTMARE_TEXT)
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.record = True
    hero.never = {"A2", "A3"}
    for _ in range(10):
        battle.take_turn(hero)
    activated = [entry["turn"] for entry in battle.timeline if "activates A1 Jab" in entry["events"]]
    assert activated == [5, 10]
    # Every turn has its own Jab; the fifth and tenth have the activated one on top.
    hits = [sum(1 for event in entry["events"] if event.split()[0] in ("hits", "crit")) for entry in battle.timeline]
    assert hits == [1, 1, 1, 1, 2, 1, 1, 1, 1, 2]
    assert hero.counters["hero:2"] == 0
    assert not any("ActivateSkill" in item for item in sim.missing.get("Poisoner", []))


def test_a_counter_a_passive_sets_leaves_the_stat_change_for_hero_skills_alone(knowledge, monkeypatch):
    # Evil's Nightmare's turn count is a hero counter too; Tholin's ATK growth asks only about Back to the Abyss.
    knowledge.raw["skills"]["13"] = skill("Evil's Nightmare [P]", targets=None, effects=NIGHTMARE + [STACKS],
                                          description=NIGHTMARE_TEXT)
    sim, battle, hero, boss, _ = one_battle(knowledge)
    hero.never = {"A2", "A3"}
    for _ in range(5):
        battle.take_turn(hero)
    assert hero.counters["hero:2"] == 0 and not hero.stat_changes
    assert "Poisoner" not in sim.missing


def test_an_activated_skill_its_text_does_not_name_is_reported(knowledge):
    knowledge.raw["skills"]["13"] = skill("Evil's Nightmare [P]", targets=None, effects=NIGHTMARE,
                                          description="Activates a skill every fifth turn.")
    sim = battle_sim.Simulator(knowledge, STATE)
    sim.team_fighters([{"champion": "Poisoner"}])
    assert any("ActivateSkill" in item for item in sim.missing["Poisoner"])


def test_there_is_no_relation_without_a_skill_use_or_from_a_passives_own_trigger(knowledge):
    _, battle, hero, boss, context = one_battle(knowledge)
    assert battle_sim.Resolver(battle, hero, boss, None).value("thereIsNoRelation") == 1.0
    stand_in = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Kit", 0, 0, 0, None, []), None, passive=True)
    assert battle_sim.Resolver(battle, hero, boss, stand_in).value("thereIsNoRelation") == 1.0
    assert battle_sim.Resolver(battle, hero, boss, context).value("thereIsNoRelation") == 0.0
    # Swift Justice set off by a Stun its owner placed: a passive's context, but the debuff is its relation.
    reacting = battle_sim.SkillContext(hero, stand_in.skill, None, passive=True, related_effect=HIT)
    assert battle_sim.Resolver(battle, hero, boss, reacting).value("thereIsNoRelation") == 0.0
    assert battle_sim.Resolver(battle, hero, boss, stand_in, related_effect=HIT).value("thereIsNoRelation") == 0.0


def test_a_growth_on_two_stats_and_on_its_owner_as_target_gets_the_texts_cap(knowledge):
    # Toshiro: "increases this Champion’s ATK and HP by 5% ... (stacks up to 100%)", formula 0.05*TRG_B_ATK on himself.
    text = ("Attacks 4 times at random. Each hit increases this Champion\u2019s ATK and HP by 5% while in their Base "
            "Form (stacks up to 100%).")
    grow = {**passive("PassiveChangeStats", "Producer", "0.05*TRG_B_ATK*HeroCounterWithId(2)", phase="AfterEffectProcessed",
                      kinds=("SetHeroCounter",)), "id": 46}
    knowledge.raw["skills"]["11"] = skill("Base Form", description=text)
    knowledge.raw["skills"]["13"] = skill("Kit [P]", targets=None, effects=[grow])
    poisoner = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 1)
    capped = [p for p in battle_sim.Simulator(knowledge, STATE).passives_for(poisoner) if p.get("id") == 46]
    assert capped[0]["stat_cap"] == pytest.approx(1.0)
    # On enemies the same formula is theirs to lose, not the owner's growth: no cap from this text.
    knowledge.raw["skills"]["13"] = skill("Kit [P]", targets=None, effects=[{**grow, "target": "AllEnemies"}])
    assert "stat_cap" not in [p for p in battle_sim.Simulator(knowledge, STATE).passives_for(poisoner) if p.get("id") == 46][0]


GLOOM_COUNT = {**effect("SetHeroCounter", "Owner", "HeroCounterWithId(1)+1"), "id": 2001}
GLOOM_RESET = {**effect("SetHeroCounter", "Owner", "0", condition="isOwnersTurn"), "id": 2002,
               "relation": {"effect_id": None, "kinds": [], "phases": ["TurnFinished"]}}


def test_a_literal_counter_reset_sets_the_counter_its_skill_names(knowledge):
    # Gloomwrecker: the count grows during the skill and a literal "0" resets it; without the reset it grows forever.
    knowledge.raw["skills"]["11"] = skill("Gloom", effects=[GLOOM_COUNT, GLOOM_RESET])
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.turn_owner = hero
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.counters["hero:1"] == 0
    assert "Poisoner" not in sim.missing
    # A passive's literal reset takes its counter from its own skill's other effects too.
    knowledge.raw["skills"]["13"] = skill("Nightmare [P]", targets=None, effects=NIGHTMARE[:2] + [
        passive("SetHeroCounter", "Producer", "0", "HeroCounterWithId(2)==5", "TurnFinished", kinds=())])
    reset = [p for p in battle_sim.Simulator(knowledge, STATE).passives_for(knowledge.types[1]) if p.get("multiplier") == "0"]
    assert reset[0]["hero_counters"] == ["2"]


def test_a_reset_whose_counter_is_unknown_leaves_the_counters_readers_out(knowledge):
    knowledge.raw["skills"]["11"] = skill("Gloom", effects=[GLOOM_RESET])
    sim, battle, hero, boss, context = one_battle(knowledge)
    battle.turn_owner = hero
    hero.counters["hero:1"] = 7.0
    battle.use_skill(hero, hero.skills[0], [])
    assert any("which counter isn't known" in item for item in sim.missing["Poisoner"])
    with pytest.raises(formula.Unsupported):
        battle_sim.Resolver(battle, hero, boss, context).call("HeroCounterWithId", [1])


def test_a_fixed_hit_takes_no_def_changes_and_rolls_none(knowledge, monkeypatch):
    # Warmaster's hits came to the same values from a dealer with Helmsmasher as from dealers without it.
    halves = {**HELMSMASHER, "chance": 0.5}
    sim, battle, hero, boss, context = defence_battle(knowledge, monkeypatch, passives=[HELMSMASHER, halves])
    fixed = {**HIT, "id": 1, "damage_params": {"is_fixed": True}}
    before = battle.rng.getstate()
    battle.deal_damage(fixed, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, 0))
    assert battle.rng.getstate() == before


def test_a_formulas_owner_as_its_own_target_reads_its_battle_stat(knowledge, monkeypatch):
    # A Toshiro-shaped self formula: TRG_B_ATK on its owner is the owner's B_ATK (battle ATK), as in the cap's basis.
    grow = {**passive("PassiveChangeStats", "Producer", "0.1*TRG_B_ATK", phase="AfterTurnStarted", kinds=()),
            "id": 45, "stat_cap": 0.05}
    _, battle, hero, boss, context = defence_battle(knowledge, monkeypatch, passives=[grow])
    hero.base["attack"] = 1000.0
    resolver = battle_sim.Resolver(battle, hero, hero, context)
    assert resolver.value("TRG_B_ATK") == resolver.value("B_ATK") == pytest.approx(3000)
    assert battle_sim.Resolver(battle, hero, boss, context).value("TRG_B_ATK") == pytest.approx(BOSS_STATS["attack"])
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert hero.stat("attack") == pytest.approx(3150)  # 300 capped at 5% of 3,000, not of the 1,000 base


@pytest.mark.parametrize("text, name", [
    ("Attacks 1 enemy. Instantly activates the Crack Armor skill if the target is killed.", "Crack Armor"),
    ("Instantly activates the [Baneful Burst] skill.", "Baneful Burst"),
    ("Fills this Champion's Turn Meter and instantly activates the Death's Majesty skill.", "Death's Majesty"),
    ("Activates Demonbreaker skill every fifth turn.", "Demonbreaker"),
])
def test_the_activated_skills_name_comes_without_article_or_brackets(text, name):
    assert battle_sim.text_settings(effect("ActivateSkill", "Producer"), {"description": text})["activated_skill"] == name


def test_an_activated_skill_on_another_target_is_reported_not_run(knowledge):
    other = [*NIGHTMARE[:1], {**NIGHTMARE[1], "target": "RandomEnemy"}, NIGHTMARE[2]]
    knowledge.raw["skills"]["13"] = skill("Devastate [P]", targets=None, effects=other, description=NIGHTMARE_TEXT)
    sim, battle, hero, boss, _ = one_battle(knowledge)
    assert any("ActivateSkill on RandomEnemy" in item for item in sim.missing["Poisoner"])
    battle.record = True
    hero.never = {"A2", "A3"}
    for _ in range(5):
        battle.take_turn(hero)
    assert not any("activates" in event for entry in battle.timeline for event in entry["events"])


def mastery_battle(knowledge, masteries):
    """The Poisoner with `masteries` ({id: effect}) and the boss."""
    for mastery_id, made in masteries.items():
        knowledge.raw["skills"][mastery_id] = skill(f"Mastery {mastery_id}", targets=None, effects=[made])
    state = json.loads(json.dumps(STATE))
    state["champions"][0]["masteries"] = list(masteries)
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}]) + [sim.boss_fighter(stage, None)])
    return sim, battle_sim.Battle(sim, [hero, boss], 1, record=False), hero, boss


def test_only_a_masterys_fixed_bonus_to_its_owner_is_left_to_the_calculated_stats(knowledge):
    keen = passive("PassiveChangeStats", "Owner", "0.1", phase="AfterTurnStarted", kinds=())
    swarm = passive("PassiveChangeStats", "Owner", "aliveEnemiesCount*4", phase="AfterTurnStarted", kinds=())
    chains = passive("PassiveChangeStats", "AllEnemies", "-0.1*TRG_B_SPD", phase="AfterTurnStarted", kinds=())
    sim, battle, hero, boss = mastery_battle(knowledge, {"500122": keen, "500333": swarm, "600020": chains})
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert hero.stat("speed") == pytest.approx(200)  # the owner's own bonuses change nothing here
    assert boss.stat("speed") == pytest.approx(108)  # an enemy's SPD cut runs
    missing = sim.missing.get("Poisoner", set())
    assert [item for item in missing if "500333" in item] == [
        "passive Mastery 500333: PassiveChangeStats (a stat bonus that depends on the battle)"]
    assert not any("500122" in item or "600020" in item or "PassiveChangeStats without" in item for item in missing)


def test_a_revived_champion_keeps_its_counters_and_atk_growth(knowledge, monkeypatch):
    # Recorded Clan Boss fight: Back to the Abyss's hits right after Tholin's revive matched those before his death
    # under the same statuses, not the smaller ones from the fight's start.
    sim, battle, hero, boss = stacking_battle(knowledge, monkeypatch)
    battle.use_skill(hero, hero.skills[0], [])
    battle.die(hero, boss)
    revive = effect("Revive", "AllDeadAllies", "0.5")
    battle.apply_effect(revive, battle_sim.SkillContext(hero, hero.skills[0], hero), [hero], [boss], [])
    assert hero.alive
    assert hero.counters["hero:3"] == 2
    assert hero.stat("attack") == pytest.approx(3300)


def test_a_stunned_turn_still_counts_toward_the_fifth(knowledge, monkeypatch):
    # Recorded fight: Tholin's stunned 23rd turn counted; Demonbreaker came on his 25th.
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    knowledge.raw["skills"]["13"] = skill("Evil's Nightmare [P]", targets=None, effects=NIGHTMARE,
                                          description=NIGHTMARE_TEXT)
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.record = True
    hero.never = {"A2", "A3"}
    for turn in range(1, 11):
        if turn == 3:
            hero.statuses.append(battle_sim.Status("Stun", 1, boss, False))
        battle.take_turn(hero)
    activated = [entry["turn"] for entry in battle.timeline if "activates A1 Jab" in entry["events"]]
    assert activated == [5, 10]


def test_a_counter_another_skill_sets_leaves_the_atk_growth_alone(knowledge, monkeypatch):
    # The growth's condition names Back to the Abyss (relationSkillId==11); a count from skill 12 doesn't grow ATK.
    knowledge.raw["skills"]["12"] = skill("Other", effects=[effect("SetHeroCounter", "Producer", "HeroCounterWithId(3)+1")])
    sim, battle, hero, boss = stacking_battle(knowledge, monkeypatch)
    battle.use_skill(hero, hero.skills[1], [])
    assert hero.counters["hero:3"] == 1
    assert hero.stat("attack") == pytest.approx(3000)
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.stat("attack") == pytest.approx(3450)


def test_an_activated_skill_leaves_its_cooldown_alone(knowledge, monkeypatch):
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    knowledge.raw["skills"]["13"] = skill("Evil's Nightmare [P]", targets=None, effects=NIGHTMARE,
                                          description="Activates Venom skill every fifth turn.")
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.record = True
    hero.never = {"A2", "A3"}
    for _ in range(5):
        battle.take_turn(hero)
    assert "activates A2 Venom" in battle.timeline[4]["events"]
    assert hero.cooldowns.get("A2", 0) == 0


def test_def_change_passives_follow_their_effect_id_and_kinds(knowledge, monkeypatch):
    tied = {**HELMSMASHER, "relation": {**HELMSMASHER["relation"], "effect_id": 999}}
    heals = {**HELMSMASHER, "relation": {**HELMSMASHER["relation"], "kinds": ["Heal"]}}
    sim, battle, hero, boss, context = defence_battle(knowledge, monkeypatch, passives=[tied, heals])
    battle.deal_damage({**HIT, "id": 1}, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * AFTER_DEFENCE)
    hero.damage_dealt = 0.0
    battle.deal_damage({**HIT, "id": 999}, context, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.25))


def test_an_activated_skill_the_kit_lacks_is_reported_when_it_runs(knowledge):
    sim, battle, hero, boss, context = one_battle(knowledge)
    battle.activate_skill({"kind": "ActivateSkill", "target": "Producer", "activated_skill": "Nope"}, context, notes := [])
    assert any("ActivateSkill without a skill" in item for item in sim.missing["Poisoner"])
    assert hero.damage_dealt == 0 and not notes


def test_a_passives_hit_leaves_the_skills_own_def_changes_alone(knowledge, monkeypatch):
    hit = {**effect("Damage", multiplier="1*ATK"), "id": 111, "damage_params": {"defence_modifier": -0.25}}
    tied = {**effect("ChangeDefenceModifier", "RelationTarget", "-0.25"),
            "relation": {"effect_id": 111, "kinds": [], "phases": ["BeforeDamageCalculated"]}}
    _, battle, hero, boss, _ = defence_battle(knowledge, monkeypatch)
    stand_in = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Kit", 0, 0, 0, None, [hit, tied]), None, passive=True)
    battle.deal_damage(hit, stand_in, boss, [])
    assert hero.damage_dealt == pytest.approx(3000 * rules.defence_factor(1500, 0, -0.25))


# Counterattacks (recorded Clan Boss fights: Full Synchronization's 35% per hit, Retribution, the boss's A1 stun)


RIPOSTE = {**effect("PassiveCounterattack", "RelationProducer", chance=0.35,
                    condition="ownerIsRelatedEffectTarget&&!relationProducerIsAlly&&!isAlreadyCounterattack"),
           "passive": True, "id": 5201, "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}
COUNTER_STATUS_TYPES = {
    "Counterattack": {"id": 50, "effect": {
        "kind": "StatusCounterattack", "chance": None, "count": 1, "multiplier": None, "target": "RelationProducer",
        "condition": "ownerIsRelatedEffectTarget && !isAlreadyCounterattack && relatedSkillSource == Hero_Skill",
        "statuses": [], "id": 50, "passive": False, "relation": {"effect_id": None, "kinds": ["Damage"],
                                                                  "phases": ["AfterEffectAppliedOnTarget"]}}},
}


class Rolls:
    """A random generator whose rolls come from a list, in order; `taken` holds the ones used."""

    def __init__(self, values):
        self.values, self.taken = list(values), []

    def __call__(self):
        self.taken.append(self.values.pop(0) if self.values else 0.99)
        return self.taken[-1]


def counter_battle(knowledge, monkeypatch, riposte=(RIPOSTE,), strike=None, rolls=(), status_types=None, bosses=1):
    """The Duelist (A1 Strike: 1x ATK and a sure 60% Decrease DEF for 2 turns; passive Riposte), the Tank and the boss
    (`bosses` copies), the boss's turn under way. Normal hits only, no damage roll, nothing resisted; random rolls come
    from `rolls`, then 0.99."""
    monkeypatch.setattr(rules, "damage_roll", lambda rng: 1.0)
    monkeypatch.setattr(rules, "is_resisted", lambda accuracy, resistance, rng: False)
    monkeypatch.setattr(rules, "hit_type", lambda *args, **kwargs: rules.NORMAL)
    if status_types is not None:
        knowledge.raw["status_effects"] = status_types
    knowledge.raw["battle"]["counterattack_modifier"] = -0.25
    knowledge.raw["skills"]["51"] = skill("Strike", effects=strike or [
        {**effect("Damage", multiplier="1*ATK"), "id": 5101},
        {**effect("ApplyDebuff", "RelationTarget", statuses=[("DecreaseDefence60", 2)]), "id": 5102}])
    knowledge.raw["skills"]["52"] = skill("Riposte [P]", targets=None, effects=list(riposte))
    duelist_type = champion_type(5, "Duelist", [51, 52])
    knowledge.raw["champion_types"].append(duelist_type)
    knowledge.types[5] = duelist_type
    state = json.loads(json.dumps(STATE))
    state["champions"].append(champion("5", 5, "Duelist", 170))
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    fighters = sim.fresh_copy(sim.team_fighters([{"champion": "Duelist"}, {"champion": "Tank"}])
                              + [sim.boss_fighter(stage, None) for _ in range(bosses)])
    for number, boss in enumerate(fighters[2:], start=1):
        boss.name = "Demon Lord" if number == 1 else f"Demon Lord {number}"
    battle = battle_sim.Battle(sim, fighters, 1, record=False)
    battle.rng.random = Rolls(rolls)
    battle.turn_owner = fighters[-1]
    return battle, {f.name: f for f in fighters}


def boss_skill(*effects):
    return battle_sim.Skill("A2", "Boss Skill", 0, 0, 0, "AliveEnemies", list(effects))


def aoe(hits=1, effect_id=9902):
    return {**effect("Damage", "AllEnemies", "1*ATK", count=hits), "id": effect_id}


def counters(notes):
    return [note for note in notes if note.endswith("counterattacks")]


def test_a_counterattack_is_the_a1_on_the_attacker_once_its_skill_is_over(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1], bosses=2)
    attacker, other = fighters["Demon Lord 2"], fighters["Demon Lord"]
    battle.use_skill(attacker, boss_skill(aoe()), notes := [])
    assert counters(notes) == ["Duelist counterattacks"]
    # After every hit of the boss's skill, the Tank's (hit after the Duelist) included.
    assert notes.index("Duelist counterattacks") > max(i for i, note in enumerate(notes) if note.startswith("hits Tank"))
    # Its A1 lands on the one who attacked, with the A1's debuff, not on the first enemy alive.
    assert fighters["Duelist"].damage_dealt > 0
    assert [s.name for s in attacker.statuses] == ["DecreaseDefence60"] and other.statuses == []


def test_each_hit_rolls_until_one_counter_is_booked(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.9, 0.1, 0.2, 0.3])
    battle.use_skill(fighters["Demon Lord"], boss_skill(aoe(hits=4)), notes := [])
    # The first hit's roll failed, the second's passed: one counter, and the last two hits rolled nothing.
    assert counters(notes) == ["Duelist counterattacks"]
    assert battle.rng.random.taken == [0.9, 0.1]
    # Once booked, the effect stops before its condition and use count too.
    assert battle.effect_uses[("team", 5201)] == 2


def test_a_once_per_skill_counter_keeps_its_roll_on_each_hit_until_booked(knowledge, monkeypatch):
    once = {**RIPOSTE, "chance": 0.5, "condition": "ownerIsRelatedEffectTarget&&canUniqueApplyForSkill"}
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(once,), rolls=[0.9, 0.1, 0.2])
    battle.use_skill(fighters["Demon Lord"], boss_skill(aoe(hits=4)), notes := [])
    assert counters(notes) == ["Duelist counterattacks"]
    assert battle.rng.random.taken == [0.9, 0.1]


def test_a_failed_roll_on_every_hit_means_no_counter(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.9, 0.5])
    battle.use_skill(fighters["Demon Lord"], boss_skill(aoe(hits=2)), notes := [])
    assert counters(notes) == [] and fighters["Duelist"].damage_dealt == 0


def test_a_stunned_or_dead_champion_does_not_counter(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1])
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    stun = {**effect("ApplyDebuff", "RelationTarget", statuses=[("Stun", 1)]), "id": 9903}
    battle.use_skill(boss, battle_sim.Skill("A1", "Stunning Hit", 0, 0, 0, "AliveEnemies",
                                            [{**effect("Damage", multiplier="1*ATK"), "id": 9904}, stun]), notes := [])
    assert duelist.has("Stun") and counters(notes) == [] and duelist.damage_dealt == 0
    # The first of two hits books the counter; the second kills the Duelist before the skill is over.
    duelist.statuses, before = [], duelist.hp
    battle.use_skill(boss, boss_skill(aoe()), [])
    duelist.hp = (before - duelist.hp) * 1.5
    battle.rng.random = Rolls([0.1])
    battle.use_skill(boss, boss_skill(aoe(hits=2)), notes := [])
    assert battle.rng.random.taken == [0.1]
    assert not duelist.alive and counters(notes) == [] and duelist.damage_dealt == 0


def test_a_counter_takes_no_turn(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1])
    duelist = fighters["Duelist"]
    duelist.stamina, duelist.cooldowns = 400, {"A1": 0}
    battle.use_skill(fighters["Demon Lord"], boss_skill(aoe()), notes := [])
    assert counters(notes) == ["Duelist counterattacks"]
    assert (duelist.turns_taken, duelist.stamina, duelist.cooldowns) == (0, 400, {"A1": 0})


def test_a_counter_grants_nothing_that_asks_for_its_owners_turn(knowledge, monkeypatch):
    extra = {**effect("ExtraTurn", "Producer", condition="isOwnersTurn"), "id": 5103}
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1],
                                      strike=[{**effect("Damage", multiplier="1*ATK"), "id": 5101}, extra])
    battle.use_skill(fighters["Demon Lord"], boss_skill(aoe()), notes := [])
    assert counters(notes) == ["Duelist counterattacks"] and battle.extra_turns == []


def test_a_counters_own_hit_takes_the_counterattack_modifier(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1])
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    battle.turn_owner = duelist
    battle.use_skill(duelist, duelist.skills[0], [])
    on_turn, duelist.damage_dealt, boss.statuses = duelist.damage_dealt, 0.0, []
    battle.turn_owner = boss
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    assert counters(notes) == ["Duelist counterattacks"]
    assert duelist.damage_dealt == pytest.approx(on_turn * 0.75)


def test_a_counters_debuff_on_the_boss_skips_the_bosses_countdown(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1])
    boss = fighters["Demon Lord"]
    battle.use_skill(boss, boss_skill(aoe()), [])
    battle.end_turn(boss)
    assert [(s.name, s.turns) for s in boss.statuses] == [("DecreaseDefence60", 2)]
    # One with a turn left, refreshed by a counter, also keeps both turns (recorded: 1 before, 2 after).
    boss.statuses[0].turns = 1
    battle.rng.random = Rolls([0.1])
    battle.use_skill(boss, boss_skill(aoe()), [])
    battle.end_turn(boss)
    assert [(s.name, s.turns) for s in boss.statuses] == [("DecreaseDefence60", 2)]
    battle.end_turn(boss)
    assert [(s.name, s.turns) for s in boss.statuses] == [("DecreaseDefence60", 1)]


TRUE_FEAR = {"name": "Fear2", "turns": 1, "unresistable_condition": "1"}


def test_a_status_another_places_on_the_turn_owner_skips_that_turns_countdown(knowledge):
    # The Head of Torment's passive puts True Fear (1 turn) on the champion attacking it, during that champion's turn:
    # recorded, it still had its turn after that turn ended, a refreshed one too.
    sim, battle, hero, boss, _ = one_battle(knowledge)
    passive = battle_sim.SkillContext(boss, boss.skills[0], hero, passive=True, owner_produces=False)
    battle.turn_owner = hero
    battle.place_status(TRUE_FEAR, False, None, passive, hero, [])
    battle.end_turn(hero)
    assert [(s.name, s.turns) for s in hero.statuses] == [("Fear2", 1)]
    battle.end_turn(hero)
    assert hero.statuses == []
    hero.statuses = [battle_sim.Status("Fear2", 1, boss, False)]
    battle.place_status(TRUE_FEAR, False, None, passive, hero, [])
    battle.end_turn(hero)
    assert [(s.name, s.turns) for s in hero.statuses] == [("Fear2", 1)]
    # Placed during someone else's turn, it counts down at the end of its holder's next turn.
    hero.statuses, battle.turn_owner = [], boss
    battle.place_status(TRUE_FEAR, False, None, passive, hero, [])
    battle.end_turn(hero)
    assert hero.statuses == []


def test_a_status_its_holder_refreshes_in_its_own_turn_skips_that_turns_countdown(knowledge):
    # Recorded: a champion's own Perfect Veil refreshed in its turn still had both turns after it; its own Reduce Damage
    # Taken at 1 turn went back to 2.
    sim, battle, hero, boss, _ = one_battle(knowledge)
    own = battle_sim.SkillContext(hero, hero.skills[0], hero)
    battle.turn_owner = hero
    hero.statuses = [battle_sim.Status("ReduceDamageTaken25", 1, hero, True)]
    battle.place_status({"name": "ReduceDamageTaken25", "turns": 2}, True, None, own, hero, [])
    battle.end_turn(hero)
    assert [(s.name, s.turns) for s in hero.statuses] == [("ReduceDamageTaken25", 2)]


def test_a_status_its_holder_places_at_the_battles_start_counts_down_at_its_first_turn(knowledge):
    # Recorded: a Perfect Veil a champion placed on itself at the battle's start lost a turn at the end of its first turn.
    sim, battle, hero, boss, _ = one_battle(knowledge)
    own = battle_sim.SkillContext(hero, hero.skills[0], hero, passive=True)
    assert battle.turn_owner is None
    battle.place_status({"name": "Invisible2", "turns": 2}, True, None, own, hero, [])
    battle.end_turn(hero)
    assert [(s.name, s.turns) for s in hero.statuses] == [("Invisible2", 1)]


FEAR_TYPES = {"Fear2": {"id": 491, "effect": {"kind": "Fear", "chance": 0.5, "target": "Owner",
                                              "condition": "ownerIsSkillProducer",
                                              "relation": {"effect_id": None, "kinds": [], "phases": ["FearProcessing"]}}}}


def test_fear_takes_the_turn_only_at_its_effects_chance(knowledge):
    sim, battle, hero, boss, _ = one_battle(knowledge, FEAR_TYPES)
    hero.statuses = [battle_sim.Status("Fear2", 1, boss, False)]
    battle.rng.random = Rolls([0.7, 0.3])
    assert not battle.skips_turn(hero)
    assert battle.skips_turn(hero)
    # The turn counts either way; the one the roll lets through uses a skill.
    battle.rng.random, battle.record = Rolls([0.7]), True
    battle.take_turn(hero)
    assert hero.turns_taken == 1 and battle.timeline[-1]["skill"] != "-"
    # Stun takes the turn without a roll, Fear with it too.
    hero.statuses = [battle_sim.Status("Fear2", 1, boss, False), battle_sim.Status("Stun", 1, boss, False)]
    battle.rng.random = Rolls([])
    assert battle.skips_turn(hero) and battle.rng.random.taken == []
    # A knowledge file without the Fear effect's chance: Fear takes every turn.
    _, old, hero, boss, _ = one_battle(knowledge, {})
    hero.statuses = [battle_sim.Status("Fear2", 1, boss, False)]
    old.rng.random = Rolls([0.7])
    assert old.skips_turn(hero) and old.rng.random.taken == []
    # Only a Fear effect's chance counts: a status of another kind with a chance takes the turn without a roll.
    other = {"Fear2": {**FEAR_TYPES["Fear2"], "effect": {**FEAR_TYPES["Fear2"]["effect"], "kind": "Stun"}}}
    _, odd, hero, boss, _ = one_battle(knowledge, other)
    hero.statuses = [battle_sim.Status("Fear2", 1, boss, False)]
    odd.rng.random = Rolls([0.7])
    assert odd.skips_turn(hero) and odd.rng.random.taken == []


def tm(kind, target, multiplier, effect_id, related=None, condition=None):
    """A Turn Meter effect with its id and the effect its relation names."""
    return {**effect(kind, target, multiplier, condition=condition), "id": effect_id,
            "relation": {"effect_id": related, "kinds": [], "phases": []}}


def tm_battle(knowledge, monkeypatch, effects, hero_meter=10, boss_meter=60):
    knowledge.raw["skills"]["11"] = skill("Jaws", effects=effects)
    sim, battle, hero, boss, _ = one_battle(knowledge)
    monkeypatch.setattr(battle, "resisted", lambda actor, target, what: False)
    hero.stamina, boss.stamina = battle_sim.to_raw(hero_meter), battle_sim.to_raw(boss_meter)
    battle.turn_owner = hero
    return sim, battle, hero, boss


JAWS_HIT = {**effect("Damage", multiplier="1*ATK"), "id": 1}


def test_a_turn_meter_steal_gives_the_thief_what_the_target_lost(knowledge, monkeypatch):
    # Thieving Jaws: half the target's Turn Meter comes off (REL_TRG_STAMINA) and goes to its owner (-CHANGED_STAMINA_AMOUNT).
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("ReduceStamina", "RelationTarget", "0.5*REL_TRG_STAMINA", 2, related=1),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 3, related=2)])
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(30), battle_sim.to_raw(40))
    assert "Poisoner" not in sim.missing
    # A resisted reduction takes nothing, so the owner gains nothing.
    monkeypatch.setattr(battle, "resisted", lambda actor, target, what: True)
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(30), battle_sim.to_raw(40))


def test_a_paired_steal_gives_back_only_what_its_own_branch_took(knowledge, monkeypatch):
    # Clever Brutality: two reductions behind opposite conditions, each with its own give-back. Only the branch that ran
    # gives anything; the other give-back reads its own branch, which took nothing.
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT,
        tm("ReduceStamina", "RelationTarget", "0.5*MAX_STAMINA", 2, related=1, condition="HP_PERC>=0.5"),
        tm("ReduceStamina", "RelationTarget", "MAX_STAMINA", 3, related=1, condition="HP_PERC<0.5"),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 4, related=2),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 5, related=3)])
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(10), battle_sim.to_raw(60))
    assert "Poisoner" not in sim.missing


def test_a_give_back_after_a_reduction_that_did_not_run_gives_nothing(knowledge, monkeypatch):
    # Coup de Grace on a stunned target: the reduction's condition fails, so the give-back has nothing to give.
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("ReduceStamina", "Target", "0.5*MAX_STAMINA", 2, condition="HP_PERC<0.5"),
        tm("IncreaseStamina", "RelationProducer", "-CHANGED_STAMINA_AMOUNT", 3, related=2)])
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(60), battle_sim.to_raw(10))
    assert "Poisoner" not in sim.missing


def test_a_give_back_after_a_reduction_on_several_enemies_is_not_guessed(knowledge, monkeypatch):
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("ReduceStamina", "AllEnemies", "0.25*MAX_STAMINA", 2),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 3, related=2)])
    second = sim.fresh_copy([boss])[0]
    second.name, second.stamina = "Demon Lord 2", battle_sim.to_raw(60)
    battle.fighters.append(second)
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, second.stamina) == (battle_sim.to_raw(35), battle_sim.to_raw(35))
    assert hero.stamina == battle_sim.to_raw(10)
    assert any("-CHANGED_STAMINA_AMOUNT" in item for item in sim.missing["Poisoner"])


def test_a_give_back_whose_relation_names_no_effect_is_not_simulated(knowledge, monkeypatch):
    # Fair Wind: its relation names kinds of effect, not one effect, so which change to give back isn't known.
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("ReduceStamina", "RelationTarget", "0.5*MAX_STAMINA", 2, related=1),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 3)])
    battle.use_skill(hero, hero.skills[0], [])
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(10), battle_sim.to_raw(10))
    assert any("-CHANGED_STAMINA_AMOUNT" in item for item in sim.missing["Poisoner"])


def test_the_relation_targets_meter_counts_only_on_the_relation_target(knowledge, monkeypatch):
    # REL_TRG_STAMINA on an effect aimed at its owner isn't the owner's own meter: not simulated.
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("IncreaseStamina", "Owner", "REL_TRG_STAMINA", 2, related=1)])
    battle.use_skill(hero, hero.skills[0], [])
    assert hero.stamina == battle_sim.to_raw(10)
    assert any("REL_TRG_STAMINA" in item for item in sim.missing["Poisoner"])


def test_a_turn_meter_change_never_leaves_a_meter_below_zero(knowledge, monkeypatch):
    # Giving back the negative of a fill takes Turn Meter away, but no further than empty.
    sim, battle, hero, boss = tm_battle(knowledge, monkeypatch, [
        JAWS_HIT, tm("IncreaseStamina", "Target", "0.3*MAX_STAMINA", 2),
        tm("IncreaseStamina", "Owner", "-CHANGED_STAMINA_AMOUNT", 3, related=2)])
    battle.use_skill(hero, hero.skills[0], [])
    fill = battle_sim.stamina_change("0.3*MAX_STAMINA", 0, battle_sim.to_raw(100))
    assert (boss.stamina, hero.stamina) == (battle_sim.to_raw(60) + fill, 0)


def test_a_counterattack_sets_off_no_counterattack(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1, 0.1])
    boss = fighters["Demon Lord"]
    # A boss counter whose condition doesn't rule out answering a counterattack.
    boss.passives.append({**RIPOSTE, "chance": None, "condition": "ownerIsRelatedEffectTarget", "id": 9905})
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    assert counters(notes) == ["Duelist counterattacks"]


def test_counterattack_names_in_formulas(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch)
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    hit_on_duelist = battle_sim.SkillContext(duelist, battle_sim.Skill("P", "passive", 0, 0, 0, None, []), boss,
                                             passive=True, owner_produces=False, related_effect=aoe())
    resolver = battle_sim.Resolver(battle, duelist, boss, hit_on_duelist)
    names = ("isAlreadyCounterattack", "relatedEffectIsInCounterattack", "skillCausedByEffect")
    assert [resolver.value(name) for name in names] == [0.0, 0.0, 0.0]
    battle.countering = duelist
    assert [resolver.value(name) for name in names] == [1.0, 1.0, 1.0]
    assert formula.run("relatedSkillSource == Hero_Skill", resolver) == 1.0
    # With no hit that set it off, the skill's source isn't known.
    with pytest.raises(formula.Unsupported):
        battle_sim.Resolver(battle, duelist, None, battle_sim.SkillContext(duelist, duelist.skills[0], None)).value(
            "relatedSkillSource")


def test_the_counterattack_buff_counters_each_hit_from_an_enemy_skill(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(), status_types=COUNTER_STATUS_TYPES)
    tank, boss = fighters["Tank"], fighters["Demon Lord"]
    tank.statuses.append(battle_sim.Status("Counterattack", 2, tank, True))
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    # No roll: the buff always answers. The Duelist, without it or Riposte, doesn't.
    assert counters(notes) == ["Tank counterattacks"] and tank.damage_dealt > 0 and fighters["Duelist"].damage_dealt == 0


def test_a_counterattack_passive_is_no_longer_listed_as_not_simulated(knowledge, monkeypatch):
    battle, _ = counter_battle(knowledge, monkeypatch)
    assert not any("PassiveCounterattack" in item for item in battle.sim.missing.get("Duelist", ()))


def test_a_counters_passive_hit_takes_no_counterattack_modifier(knowledge, monkeypatch):
    warmaster = {**effect("Damage", "RelationTarget", "1000", condition="isOwnerProduceRelatedEffect"), "id": 5202,
                 "passive": True, "damage_params": {"is_fixed": True},
                 "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(RIPOSTE, warmaster), rolls=[0.1])
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    battle.turn_owner = duelist
    battle.use_skill(duelist, duelist.skills[0], on_turn := [])
    boss.statuses, battle.turn_owner = [], boss
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    passive_hits = [note for note in on_turn + notes if note.startswith("Riposte [P] Demon Lord")]
    assert counters(notes) == ["Duelist counterattacks"] and len(passive_hits) == 2
    assert passive_hits[0] == passive_hits[1]


def test_counters_wait_for_the_skill_that_activated_another(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1])
    boss = fighters["Demon Lord"]
    boss.skills.append(battle_sim.Skill("A3", "Second Wave", 0, 0, 0, "AliveEnemies", [aoe(effect_id=9906)]))
    activate = {**effect("ActivateSkill", "Producer"), "id": 9907, "activated_skill": "Second Wave"}
    battle.use_skill(boss, boss_skill(activate, aoe()), notes := [])
    # The activated skill's hit books the counter; it waits for the outer skill's own hit on the Tank after it.
    tank_hits = [i for i, note in enumerate(notes) if note.startswith("hits Tank")]
    assert len(tank_hits) == 2 and counters(notes) == ["Duelist counterattacks"]
    assert notes.index("Duelist counterattacks") > tank_hits[1]


def test_status_damage_after_the_attackers_skill_comes_before_the_counter(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch, rolls=[0.1], status_types=FIRE_MARK_TYPES)
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    boss.statuses.append(battle_sim.Status("FireMark", 2, duelist, False))
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    fire_mark = [i for i, note in enumerate(notes) if note.startswith("FireMark")]
    assert fire_mark and counters(notes) == ["Duelist counterattacks"]
    assert max(fire_mark) < notes.index("Duelist counterattacks")


@pytest.mark.parametrize("share, rolled", [(0.24, []), (0.26, [0.1])])
def test_a_retribution_counter_rolls_only_on_a_hit_of_a_quarter_of_max_hp(knowledge, monkeypatch, share, rolled):
    retribution = {**RIPOSTE, "chance": 0.5,
                   "condition": "ownerIsRelatedEffectTarget&&!relationProducerIsAlly&&DEALT_DMG>=0.25*HP&&"
                                "!isAlreadyCounterattack",
                   "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterEffectProcessedOnTarget"]}}
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(retribution,), rolls=[0.1])
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    duelist.stats["health"] = duelist.hp = 10 ** 9  # the probe hit is far under a quarter
    battle.use_skill(boss, boss_skill(aoe()), [])
    taken = 10 ** 9 - duelist.hp
    duelist.stats["health"] = duelist.hp = taken / share
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    assert battle.rng.random.taken == rolled
    assert counters(notes) == (["Duelist counterattacks"] if rolled else [])


def test_an_attacker_killed_by_a_reflect_during_its_skill_draws_no_counter(knowledge, monkeypatch):
    thorns = {**effect("PassiveReflectDamage", "RelationProducer", "1000", condition="ownerIsRelatedEffectTarget"),
              "id": 5203, "passive": True, "damage_params": REFLECT_PARAMS,
              "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}}
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(RIPOSTE, thorns), rolls=[0.1])
    boss = fighters["Demon Lord"]
    boss.is_boss, boss.hp = False, 1.0
    battle.use_skill(boss, boss_skill(aoe()), notes := [])
    assert not boss.alive and counters(notes) == [] and fighters["Duelist"].damage_dealt > 0


def test_the_skill_source_is_unknown_for_a_passives_own_effect(knowledge, monkeypatch):
    battle, fighters = counter_battle(knowledge, monkeypatch)
    duelist, boss = fighters["Duelist"], fighters["Demon Lord"]
    reflect = {**effect("PassiveReflectDamage", "RelationProducer", "1000"), "id": 92, "passive": True}
    follow_up = battle_sim.SkillContext(duelist, battle_sim.Skill("P", "passive", 0, 0, 0, None, []), boss,
                                        passive=True, related_effect=reflect)
    with pytest.raises(formula.Unsupported):
        battle_sim.Resolver(battle, duelist, boss, follow_up).value("relatedSkillSource")


@pytest.mark.parametrize("unique", ["canUniqueApplyForTurn", "canUniqueApplyForTargetCurrentTurn"])
def test_a_once_per_turn_counter_rolls_no_more_that_turn_once_booked(knowledge, monkeypatch, unique):
    once = {**RIPOSTE, "chance": 0.5, "condition": f"ownerIsRelatedEffectTarget&&{unique}"}
    battle, fighters = counter_battle(knowledge, monkeypatch, riposte=(once,), rolls=[0.9, 0.1, 0.1, 0.1])
    boss = fighters["Demon Lord"]
    battle.use_skill(boss, boss_skill(aoe(hits=2)), first := [])
    # A second skill of the attacker in the same turn (an extra skill use): the booked counter's mark still holds.
    battle.use_skill(boss, boss_skill(aoe(hits=2)), second := [])
    assert counters(first) == ["Duelist counterattacks"] and counters(second) == []
    assert battle.rng.random.taken == [0.9, 0.1]


# Debuff transfers (TransferDebuff)

FERVOR_TEXT = ("Attacks 1 enemy. Before attacking, has a 75% chance of transferring all debuffs from all allies to the "
               "target. Heals all allies by 25% of this Champion's MAX HP.")


def transfer_battle(knowledge, roll=0.99):
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, tank, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}, {"champion": "Tank"}])
                                      + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [hero, tank, boss], 1, record=False)
    battle.rng.random = lambda: roll  # 0.99: every chance passes and nothing is resisted; 0.0: everything is resisted
    return sim, battle, hero, tank, boss


def transfer_skill(description=FERVOR_TEXT, chance=None, phase="BeforeEffectProcessed", target="RelationTarget"):
    hit = {**effect("Damage", multiplier="1*ATK"), "id": 501}
    move = {**effect("TransferDebuff", target, chance=chance), "id": 502,
            "relation": {"effect_id": 501, "kinds": [], "phases": [phase]}}
    return battle_sim.Skill("A2", "Redemptive Fervor", 0, 0, 0, "AliveEnemies", [hit, move], description=description)


def debuffs(fighter):
    return sorted((s.name, s.turns, s.producer.name) for s in fighter.statuses if not s.buff)


def test_a_transfer_moves_every_allys_debuffs_to_the_target_with_their_turns(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 1, boss, False))
    tank.statuses += [battle_sim.Status("DecreaseDefence60", 2, boss, False),
                      battle_sim.Status("IncreaseAttack25", 2, tank, True)]
    battle.use_skill(hero, transfer_skill(), [])
    assert debuffs(hero) == [] and debuffs(tank) == []
    assert [s.name for s in tank.statuses] == ["IncreaseAttack25"]  # buffs stay
    # Recorded: a moved debuff keeps its turns and names the transferring champion as its producer.
    assert debuffs(boss) == [("DecreaseAttack25", 1, "Poisoner"), ("DecreaseDefence60", 2, "Poisoner")]


def test_a_transferred_debuff_leaves_its_holder_even_when_the_target_cannot_take_it(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    tank.statuses.append(battle_sim.Status("Stun", 1, boss, False))  # the boss is immune to Stun
    boss.statuses += [battle_sim.Status("ContinuousDamage5p", 2, hero, False) for _ in range(10)]  # at the limit
    battle.use_skill(hero, transfer_skill(), [])
    assert debuffs(hero) == [] and debuffs(tank) == []
    assert {s.name for s in boss.statuses} == {"ContinuousDamage5p"}


def test_a_transferred_debuff_can_be_resisted(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge, roll=0.0)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    battle.use_skill(hero, transfer_skill(), notes := [])
    assert debuffs(hero) == [] and debuffs(boss) == []
    assert "Demon Lord resists DecreaseAttack25" in notes


def test_a_failed_transfer_roll_moves_nothing(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    battle.use_skill(hero, transfer_skill(chance=0.5), [])
    assert debuffs(tank) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(boss) == []


def test_a_transfer_from_this_champion_takes_its_own_random_debuffs_only(knowledge):
    text = "Attacks 1 enemy. Has a 50% chance of transferring 1 random debuff from this Champion to the target."
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses += [battle_sim.Status("DecreaseAttack25", 2, boss, False), battle_sim.Status("DecreaseSpeed30", 2, boss, False)]
    tank.statuses.append(battle_sim.Status("DecreaseDefence60", 2, boss, False))
    battle.use_skill(hero, transfer_skill(text, phase="AfterDamageDealt"), [])
    assert len(debuffs(hero)) == 1 and debuffs(tank) == [("DecreaseDefence60", 2, "Demon Lord")]
    moved = [name for name, _, _ in debuffs(boss)]
    assert len(moved) == 1 and moved[0] in {"DecreaseAttack25", "DecreaseSpeed30"} and moved[0] not in {n for n, _, _ in debuffs(hero)}


@pytest.mark.parametrize("text, target", [
    # Curse Feeder's shape: the debuffs go to this Champion.
    ("Attacks all enemies. After attacking, transfers all debuffs except [Stun] from all allies to this Champion.",
     "RelationTarget"),
    # Unburdening Strike's shape: its text has the supported sentence, but this effect's destination is the allies.
    ("Before attacking, transfers 1 random debuff from all allies to this Champion. Transfers all debuffs from this "
     "Champion to the target.", "AllAllies"),
])
def test_a_transfer_the_simulator_cannot_read_is_reported_and_moves_nothing(knowledge, text, target):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    tank.statuses.append(battle_sim.Status("DecreaseDefence60", 2, boss, False))
    battle.use_skill(hero, transfer_skill(text, target=target), [])
    assert debuffs(hero) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(tank) == [("DecreaseDefence60", 2, "Demon Lord")]
    assert any(item.startswith("Redemptive Fervor: TransferDebuff") for item in sim.missing["Poisoner"])


def test_a_transfer_before_attacking_lands_before_the_hit(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    battle.use_skill(hero, transfer_skill(), notes := [])
    placed = notes.index("DecreaseAttack25 on Demon Lord")
    hit = next(i for i, note in enumerate(notes) if note.split()[0] in ("crit", "hits") and "Demon Lord" in note)
    assert placed < hit


def test_a_passive_transfer_is_reported_not_simulated(knowledge):
    knowledge.raw["skills"]["13"] = skill("Sleeping Sage [P]", targets=None, effects=[{
        **effect("TransferDebuff", "AllEnemies"), "passive": True,
        "relation": {"effect_id": None, "kinds": [], "phases": ["AfterTurnStarted"]}}],
        description="Has a 75% chance of transferring any debuffs placed on an ally to this Champion.")
    result = simulate(knowledge, runs=1)
    assert "passive Sleeping Sage [P]: TransferDebuff" in result["not_simulated"]["Poisoner"]


@pytest.mark.parametrize("roll, left", [(0.5, 3), (0.01, 2)])
def test_a_cooldown_change_rolls_its_chance(knowledge, roll, left):
    _, battle, hero, _, boss = transfer_battle(knowledge, roll=roll)
    hero.cooldowns = {"A1": 0, "A2": 3}
    cycle = {**effect("ReduceCooldown", "Owner", chance=0.05, condition="isOwnersTurn"), "id": 5003421, "passive": True}
    battle.turn_owner = hero
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Cycle of Magic", 0, 0, 0, None, [cycle]), hero, passive=True)
    battle.apply_effect(cycle, context, [hero], [boss], [])
    assert hero.cooldowns["A2"] == left


def test_a_transfer_of_n_random_debuffs_moves_exactly_n(knowledge):
    text = "Attacks 1 enemy. Has a 75% chance of transferring 2 random debuffs from this Champion to the target."
    _, battle, hero, _, boss = transfer_battle(knowledge)
    hero.statuses += [battle_sim.Status(name, 2, boss, False)
                      for name in ("DecreaseAttack25", "DecreaseSpeed30", "DecreaseDefence60")]
    battle.use_skill(hero, transfer_skill(text, phase="AfterEffectProcessed"), [])
    left, moved = {n for n, _, _ in debuffs(hero)}, {n for n, _, _ in debuffs(boss)}
    assert len(left) == 1 and len(moved) == 2 and left | moved == {"DecreaseAttack25", "DecreaseSpeed30", "DecreaseDefence60"}


def test_a_transfer_on_each_hit_is_reported_and_moves_nothing(knowledge):
    text = "Attacks 1 enemy 2 times. Each hit transfers a random debuff from this Champion to the target."
    sim, battle, hero, _, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    battle.use_skill(hero, transfer_skill(text, phase="AfterDamageDealt"), [])
    assert debuffs(hero) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(boss) == []
    assert any(item.startswith("Redemptive Fervor: TransferDebuff") for item in sim.missing["Poisoner"])


def after_hit_transfer(battle, hero, recipients):
    move = transfer_skill(phase="AfterDamageDealt").effects[1]
    context = battle_sim.SkillContext(hero, transfer_skill(phase="AfterDamageDealt"), recipients[0],
                                      relation_targets=list(recipients))
    allies = [f for f in battle.fighters if f.side == hero.side]
    battle.apply_effect(move, context, allies, [f for f in battle.fighters if f.side != hero.side], [])


def test_a_transfer_whose_target_is_dead_moves_nothing(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    boss.alive = False  # the hit killed it
    after_hit_transfer(battle, hero, [boss])
    assert debuffs(hero) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(boss) == []


def test_a_transfer_never_moves_debuffs_onto_an_ally(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    after_hit_transfer(battle, hero, [tank])
    assert debuffs(hero) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(tank) == []


def test_a_transfer_to_several_targets_is_reported_and_moves_nothing(knowledge):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.side = boss.side  # a second enemy
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    after_hit_transfer(battle, hero, [boss, tank])
    assert debuffs(hero) == [("DecreaseAttack25", 2, "Demon Lord")] and debuffs(boss) == [] and debuffs(tank) == []
    assert "Redemptive Fervor: TransferDebuff to several targets" in sim.missing["Poisoner"]


def test_moved_debuffs_stay_out_of_the_debuff_odds(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    battle.use_skill(hero, transfer_skill(), [])
    assert debuffs(boss) == [("DecreaseAttack25", 2, "Poisoner")]
    assert "DecreaseAttack25" not in battle.tallies


def test_a_transfer_before_a_hit_goes_to_that_hits_target(knowledge):
    # An earlier hit of the same skill left its own target as the relation target; the transfer before the second
    # hit goes where that hit is about to go (the most injured enemy).
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.side = boss.side
    tank.hp = tank.max_hp / 2
    hero.statuses.append(battle_sim.Status("DecreaseAttack25", 2, boss, False))
    first = {**effect("Damage", multiplier="1*ATK"), "id": 500}
    second = {**effect("Damage", "MostInjuredEnemy", multiplier="1*ATK"), "id": 501}
    move = {**effect("TransferDebuff", "RelationTarget"), "id": 502,
            "relation": {"effect_id": 501, "kinds": [], "phases": ["BeforeEffectProcessed"]}}
    two_hits = battle_sim.Skill("A2", "Redemptive Fervor", 0, 0, 0, "AliveEnemies", [first, second, move],
                                description=FERVOR_TEXT)
    battle.use_skill(hero, two_hits, [], target=boss)
    assert debuffs(tank) == [("DecreaseAttack25", 2, "Poisoner")] and debuffs(boss) == []


def cooldown_change(knowledge, kind, text, cooldowns):
    _, battle, hero, _, boss = transfer_battle(knowledge, roll=0.01)
    battle.rng.choice = lambda pool: pool[0]
    hero.cooldowns = dict(cooldowns)
    change = {**effect(kind, "Owner", chance=0.05), "id": 1, "passive": True}
    change.update(battle_sim.text_settings(change, {"description": text}))  # as a mastery's effect gets it
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Cycle of Magic", 0, 0, 0, None, [change]), hero,
                                      passive=True)
    battle.apply_effect(change, context, [hero], [boss], [])
    return hero.cooldowns


CYCLE_TEXT = "Has a 5% chance of decreasing the cooldown of a random Skill by 1 turn at the start of every turn."


@pytest.mark.parametrize("cooldowns, expected", [
    ({"A1": 0, "A2": 3, "A3": 2}, {"A1": 0, "A2": 2, "A3": 2}),  # one skill, not both
    ({"A1": 0, "A2": 0, "A3": 2}, {"A1": 0, "A2": 0, "A3": 1}),  # one on cooldown, not a ready one
])
def test_a_cooldown_decrease_on_a_random_skill_changes_one_skill_on_cooldown(knowledge, cooldowns, expected):
    assert cooldown_change(knowledge, "ReduceCooldown", CYCLE_TEXT, cooldowns) == expected


def test_a_cooldown_increase_on_a_random_skill_can_reach_a_ready_one(knowledge):
    text = "Has a 50% chance of increasing the cooldown of one of the target's Skills by 1 turn at random."
    assert cooldown_change(knowledge, "IncreaseCooldown", text, {"A1": 0, "A2": 0, "A3": 2}) == {"A1": 0, "A2": 1, "A3": 2}


def test_a_cooldown_change_that_names_a_skill_changes_that_skill(knowledge):
    text = "Attacks 1 enemy. Resets the cooldown of this Champion's Rally skill if the target is killed."
    assert cooldown_change(knowledge, "ReduceCooldown", text, {"A1": 0, "A2": 3, "A3": 2}) == {"A1": 0, "A2": 3, "A3": 1}


def test_a_cooldown_change_without_text_changes_every_skill_but_the_a1(knowledge):
    # A set skill: its knowledge entry has no text.
    assert cooldown_change(knowledge, "ReduceCooldown", "", {"A1": 0, "A2": 3, "A3": 2}) == {"A1": 0, "A2": 2, "A3": 1}


@pytest.mark.parametrize("text, target, why", [
    # Unfair Fight's shape: one of the target's Skills, or all of them instead.
    ("Each hit has a 30% chance of increasing the cooldown of one of the target's Skills by 1 turn at random. Increases "
     "the cooldowns of all of the target's Skills by 1 turn instead if this Champion has less than 50% HP.", "Owner",
     "mixes cooldown wordings"),
    # Psychic Overload's shape: one ally in the text, all allies in the effect data.
    ("If the cooldown increase is successful, will also decrease the cooldown of one random skill (by 1 turn) of the "
     "ally with the highest Turn Meter.", "AllAllies", "names one champion"),
    # Phasing's shape: an ally's skill in use.
    ("Whenever an ally uses an Active Skill, has a 20% chance of decreasing the cooldown of that skill by 1 turn.",
     "Owner", "another champion's skill"),
])
def test_a_cooldown_change_the_text_does_not_settle_is_reported_and_changes_nothing(knowledge, text, target, why):
    sim, battle, hero, _, boss = transfer_battle(knowledge, roll=0.01)
    hero.cooldowns = {"A1": 0, "A2": 3, "A3": 2}
    change = {**effect("ReduceCooldown", target), "id": 1, "passive": True}
    change.update(battle_sim.text_settings(change, {"description": text}))
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Overload", 0, 0, 0, None, [change]), hero, passive=True)
    battle.apply_effect(change, context, [hero], [boss], [])
    assert hero.cooldowns == {"A1": 0, "A2": 3, "A3": 2}
    assert any(item.startswith("Overload: ReduceCooldown") and why in item for item in sim.missing["Poisoner"])


def own_cooldown_turn(knowledge, text):
    _, battle, hero, _, boss = transfer_battle(knowledge)
    jab = hero.skills[0]
    own = battle_sim.Skill("A2", "Faster Than The Eye", 0, 4, 0, "AliveEnemies",
                           [{**effect("Damage", multiplier="1*ATK"), "id": 601},
                            {**effect("ReduceCooldown", "Producer"), "id": 602}], description=text)
    other = battle_sim.Skill("A3", "Rally", 0, 5, 0, "AliveAllies", [])
    hero.skills, hero.priority = [jab, own, other], ["A2", "A1"]
    hero.cooldowns = {"A1": 0, "A2": 0, "A3": 5}
    hero.turns_taken = 1  # past the first turn: cooldowns count down at the start
    battle.take_turn(hero)
    return hero.cooldowns


def test_a_decrease_of_this_skill_shortens_the_cooldown_it_starts(knowledge):
    cooldowns = own_cooldown_turn(knowledge, "Attacks all enemies. Decreases the cooldown of this skill by 1 turn.")
    assert cooldowns == {"A1": 0, "A2": 3, "A3": 4}  # A3 only counted down at the turn's start


def test_a_reset_of_this_skill_leaves_it_ready(knowledge):
    cooldowns = own_cooldown_turn(knowledge, "Attacks 1 enemy. Resets the cooldown of this skill if the target is killed.")
    assert cooldowns == {"A1": 0, "A2": 0, "A3": 4}


def test_a_change_to_this_skill_from_a_passive_is_reported(knowledge):
    sim, battle, hero, _, boss = transfer_battle(knowledge, roll=0.01)
    hero.cooldowns = {"A1": 0, "A2": 3, "A3": 2}
    change = {**effect("ReduceCooldown", "Owner"), "id": 1, "passive": True}
    change.update(battle_sim.text_settings(change, {"description": "Decreases the cooldown of this skill by 1 turn."}))
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Overload", 0, 0, 0, None, [change]), hero, passive=True)
    battle.apply_effect(change, context, [hero], [boss], [])
    assert hero.cooldowns == {"A1": 0, "A2": 3, "A3": 2}
    assert any(item.startswith("Overload: ReduceCooldown") for item in sim.missing["Poisoner"])


FASTER_TEXT = "Attacks all enemies. Decreases the cooldown of this skill by 1 turn when attacking under a buff."


def own_skill(label="A2", name="Faster Than The Eye", cooldown=4, text=FASTER_TEXT, extra=(), chance=None, target="Producer"):
    return battle_sim.Skill(label, name, 0, cooldown, 0, "AliveEnemies",
                            [{**effect("Damage", multiplier="1*ATK"), "id": 601},
                             {**effect("ReduceCooldown", target, chance=chance), "id": 602}, *extra], description=text)


def test_a_held_change_belongs_to_one_use_of_the_skill(knowledge):
    # A2 goes off with its 1-turn decrease, then A1 twice, then A2 again without it: that cooldown starts at full.
    _, battle, hero, _, boss = transfer_battle(knowledge)
    roll = {"value": 0.01}
    battle.rng.random = lambda: roll["value"]
    hero.skills, hero.priority = [hero.skills[0], own_skill(chance=0.5)], ["A2", "A1"]
    hero.cooldowns, hero.turns_taken = {"A1": 0, "A2": 0}, 1
    battle.take_turn(hero)
    assert hero.cooldowns["A2"] == 3
    roll["value"] = 0.99
    for _ in range(3):
        battle.take_turn(hero)
    assert hero.cooldowns["A2"] == 4


def test_a_use_of_the_skill_outside_its_owners_turn_changes_its_cooldown_at_once(knowledge):
    _, battle, hero, _, boss = transfer_battle(knowledge)
    faster = own_skill()
    hero.skills, hero.priority = [hero.skills[0], faster], ["A2", "A1"]
    hero.cooldowns, hero.turns_taken = {"A1": 0, "A2": 0}, 1
    battle.take_turn(hero)
    assert hero.cooldowns["A2"] == 3
    battle.use_skill(hero, faster, [])  # used again outside its owner's turn (no turn skill any more)
    assert hero.cooldowns["A2"] == 2


def test_an_activated_skill_that_resets_itself_is_ready_at_once_and_holds_nothing(knowledge):
    _, battle, hero, _, boss = transfer_battle(knowledge)
    bane = own_skill("A3", "Baneful Burst", 5, "Attacks all enemies. Resets the cooldown of this skill.")
    trigger = battle_sim.Skill("A2", "Curse", 0, 4, 0, "AliveEnemies", [
        {**effect("Damage", multiplier="1*ATK"), "id": 701},
        {**effect("ActivateSkill", "Owner"), "id": 702, "activated_skill": "Baneful Burst"}])
    hero.skills, hero.priority = [hero.skills[0], trigger, bane], ["A2", "A1"]
    hero.cooldowns, hero.turns_taken = {"A1": 0, "A2": 0, "A3": 4}, 1
    battle.take_turn(hero)
    assert hero.cooldowns == {"A1": 0, "A2": 4, "A3": 0}


def test_a_skill_activating_itself_during_its_own_use_is_reported(knowledge):
    sim, battle, hero, _, boss = transfer_battle(knowledge)
    faster = own_skill()
    hero.skills, hero.cooldowns = [hero.skills[0], faster], {"A1": 0, "A2": 2}
    battle.turn_skill, battle.skill_depth = faster, 2  # inside an activation of the skill the turn is using
    context = battle_sim.SkillContext(hero, faster, boss)
    battle.apply_effect(faster.effects[1], context, [hero], [boss], [])
    assert hero.cooldowns["A2"] == 2 and battle.own_cooldown_shift == 0
    assert any("activated itself" in item for item in sim.missing["Poisoner"])


def test_this_skill_changes_only_its_owners_cooldown(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    faster = own_skill(target="AllAllies")  # synthetic: the change reaches every ally
    hero.skills, hero.cooldowns = [hero.skills[0], faster], {"A1": 0, "A2": 3}
    tank.cooldowns = {"A1": 0, "A2": 3}
    battle.use_skill(hero, faster, [])
    assert hero.cooldowns["A2"] == 2 and tank.cooldowns["A2"] == 3


def test_a_sentence_that_only_mentions_a_cooldown_doesnt_count_as_a_wording(knowledge):
    # Psychic Overload: its Stun sentence speaks of a cooldown increased to the max without changing one.
    text = ("Attacks 1 enemy. Has a 75% chance of increasing the cooldown of 1 of the target's skills, at random, by 1 "
            "turn. Has a 25% chance of placing a [Stun] debuff on the target for 1 turn if a skill has its cooldown "
            "increased to the max.")
    sim, battle, hero, _, boss = transfer_battle(knowledge, roll=0.01)
    battle.rng.choice = lambda pool: pool[0]
    hero.cooldowns = {"A1": 0, "A2": 0, "A3": 2}
    change = {**effect("IncreaseCooldown", "Owner", chance=0.75), "id": 1}
    context = battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Psychic Overload", 0, 0, 0, None, [change],
                                                             description=text), hero)
    battle.apply_effect(change, context, [hero], [boss], [])
    assert hero.cooldowns == {"A1": 0, "A2": 1, "A3": 2}
    assert not sim.missing.get("Poisoner")


# Revives, steals, duration changes, turn-start set skills, once-a-turn Turn Meter


def savior_skill():
    """Humble Savior's shape: revive all dead allies, then 50% Turn Meter to those the revive reached, then an AoE hit."""
    revive = {**effect("Revive", "AllDeadAllies", "0.5"), "id": 601}
    meter = {**effect("IncreaseStamina", "RelationTarget", "0.5*MAX_STAMINA"), "id": 602,
             "relation": {"effect_id": 601, "kinds": [], "phases": ["AfterEffectProcessedOnTarget"]}}
    hit = {**effect("Damage", "AllEnemies", "1*ATK"), "id": 603}
    return battle_sim.Skill("A3", "Humble Savior", 5, 0, 0, "AliveEnemies", [revive, meter, hit])


def test_a_revives_turn_meter_goes_only_to_those_it_revived(knowledge):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    battle.use_skill(hero, savior_skill(), [])
    assert boss.stamina == 0 and tank.stamina == 0  # no one was dead: no one gets the Turn Meter, the boss least
    battle.die(tank, boss)
    battle.use_skill(hero, savior_skill(), [])
    assert tank.alive and tank.stamina == sim.to_turn // 2
    assert boss.stamina == 0


STEAL_ALL = {"UnapplyStatusEffectParams.Count": "-1", "UnapplyStatusEffectParams.UnapplyMode": "Selected"}


def test_a_steal_moves_every_buff_with_its_turns_to_the_thief(knowledge):
    # Hidden Gun's shape: Selected with no status list and Count -1 takes every buff.
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True), battle_sim.Status("Shield", 1, boss, True, 5000.0),
                     battle_sim.Status("DecreaseDefence60", 2, hero, False)]
    steal = {**effect("StealBuff", "Target"), "id": 701, "params": STEAL_ALL}
    battle.apply_effect(steal, battle_sim.SkillContext(hero, battle_sim.Skill("A3", "Hidden Gun", 3, 0, 0, None, [steal]), boss),
                        [hero, tank], [boss], [])
    assert [s.name for s in boss.statuses] == ["DecreaseDefence60"]
    assert sorted((s.name, s.turns, s.value) for s in hero.statuses) == [("IncreaseAttack25", 2, 0.0), ("Shield", 1, 5000.0)]
    assert not sim.missing.get("Poisoner")


def test_a_removal_with_a_status_list_still_takes_only_those(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True), battle_sim.Status("Shield", 1, boss, True, 5000.0)]
    battle.sim.status_types = {"Shield": {"id": 60}, "IncreaseAttack25": {"id": 120}}
    strip = {**effect("RemoveBuff", "Target"), "id": 702,
             "params": {**STEAL_ALL, "UnapplyStatusEffectParams.StatusEffectTypeIds": "60"}}
    battle.apply_effect(strip, battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Strip", 3, 0, 0, None, [strip]), boss),
                        [hero, tank], [boss], [])
    assert [s.name for s in boss.statuses] == ["IncreaseAttack25"]


GIFTS_TEXT = ("Has a 30% chance to extend the duration of any buff cast by this Champion by 1 turn.\r\n\r\nIt will not extend "
              "[Block Damage], [Unkillable], [Revive on Death], or [Taunt] buffs.")
GIFTS = {**effect("EffectDurationModifier", "RelationTarget", "1", chance=0.3, condition=(
    "isOwnerProduceRelatedEffect&&!(RelationAppliesEffectOfKind(BlockDamage_KindId)||RelationAppliesEffectOfKind(Unkillable_KindId)"
    "||RelationAppliesEffectOfKind(ReviveOnDeath_KindId)||RelationAppliesEffectOfKind(Taunt_KindId))")),
    "id": 5003511, "passive": True, "relation": {"effect_id": None, "kinds": [], "phases": ["AfterStatusEffectToApplySelected"]}}
HEXER_TEXT = "Has a 30% chance to extend the duration of any debuff cast by this Champion by 1 turn."
HEXER = {**effect("EffectDurationModifier", "RelationTarget", "1", chance=0.3, condition=(
    "isOwnerProduceRelatedEffect&&!(relationAppliesControlEffect||RelationAppliesEffectOfKind(Provoke_KindId)"
    "||RelationAppliesEffectOfKind(TimeBomb_KindId)||RelationAppliesEffectOfKind(Fear_KindId)"
    "||RelationAppliesEffectOfKind(FireMark_KindId))&&!relationTargetIsAlly")),
    "id": 5003541, "passive": True, "relation": {"effect_id": None, "kinds": ["ApplyDebuff"], "phases": ["AfterStatusEffectToApplySelected"]}}


def duration_battle(knowledge, monkeypatch, roll):
    """The Poisoner with Lasting Gifts and Master Hexer as masteries, the Tank, and the boss; every roll is `roll`."""
    monkeypatch.setattr(rules, "is_resisted", lambda accuracy, resistance, rng: False)
    knowledge.raw["skills"]["500351"] = skill("Lasting Gifts", targets=None, effects=[GIFTS], description=GIFTS_TEXT)
    knowledge.raw["skills"]["500354"] = skill("Master Hexer", targets=None, effects=[HEXER], description=HEXER_TEXT)
    state = json.loads(json.dumps(STATE))
    state["champions"][0]["masteries"] = ["500351", "500354"]
    sim = battle_sim.Simulator(knowledge, state)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    hero, tank, boss = sim.fresh_copy(sim.team_fighters([{"champion": "Poisoner"}, {"champion": "Tank"}])
                                      + [sim.boss_fighter(stage, None)])
    battle = battle_sim.Battle(sim, [hero, tank, boss], 1, record=False)
    battle.rng.random = lambda: roll
    return sim, battle, hero, tank, boss


def placed_turns(battle, hero, target, name, buff, **options):
    context = battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Gift", 3, 0, 0, None, []), target)
    battle.place_status({"name": name, "turns": 2}, buff, None, context, target, [], **options)
    return next(s.turns for s in target.statuses if s.name == name)


def test_duration_changes_extend_their_own_kind_of_status_when_their_roll_passes(knowledge, monkeypatch):
    sim, battle, hero, tank, boss = duration_battle(knowledge, monkeypatch, roll=0.1)
    assert placed_turns(battle, hero, tank, "ReduceDamageTaken25", True) == 3  # Lasting Gifts: a buff
    assert placed_turns(battle, hero, boss, "DecreaseDefence60", False) == 3  # Master Hexer: a debuff, once
    # The kinds their conditions leave out keep their turns.
    for kept in ("Unkillable", "BlockDamage", "ReviveOnDeath", "Taunt"):
        assert placed_turns(battle, hero, tank, kept, True) == 2
    boss.immune = set()  # a Clan Boss shrugs off Stun; the condition is what's tested here
    for kept in ("FireMark", "Stun", "TimeBomb"):
        assert placed_turns(battle, hero, boss, kept, False) == 2
    # A buff moved from someone else (a steal, a transfer) keeps the turns it had.
    assert placed_turns(battle, hero, hero, "IncreaseAttack25", True, moved=True) == 2
    assert not any("Lasting Gifts" in item or "Master Hexer" in item for item in sim.missing.get("Poisoner", set()))


def test_duration_changes_leave_the_status_alone_when_their_roll_fails(knowledge, monkeypatch):
    _, battle, hero, tank, boss = duration_battle(knowledge, monkeypatch, roll=0.5)
    assert placed_turns(battle, hero, tank, "ReduceDamageTaken25", True) == 2
    assert placed_turns(battle, hero, boss, "DecreaseDefence60", False) == 2


def test_a_duration_change_reads_its_scope_from_its_relation_or_its_text():
    assert battle_sim.duration_scope(HEXER, HEXER_TEXT) == "debuff"
    assert battle_sim.duration_scope(GIFTS, GIFTS_TEXT) == "buff"
    assert battle_sim.duration_scope(GIFTS, "Extends buffs and debuffs by 1 turn.") is None


HEAL_SET = {**passive("Heal", "Owner", "HP*0.03*sameSkillCount", "isOwnersTurn", phase="BeforeTurnStarted", kinds=("Heal",),
                      effect_no=10002001), "skill_name": "Immortal set", "same_skill_count": 2}


def test_the_heal_set_heals_its_owner_at_the_start_of_each_of_his_turns(knowledge):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.passives = hero.passives + [HEAL_SET]
    hero.hp = hero.max_hp / 2
    battle.turn_owner = tank
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert hero.hp == pytest.approx(hero.max_hp / 2)  # not his turn
    battle.turn_owner = hero
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert hero.hp == pytest.approx(hero.max_hp * 0.56)  # 3% of MAX HP per set worn, two sets
    assert not sim.missing.get("Poisoner")


def test_a_turn_start_passive_naming_another_kind_still_waits_for_it(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.passives = hero.passives + [{**HEAL_SET, "relation": {"effect_id": None, "kinds": ["ContinuousDamage"],
                                                               "phases": ["BeforeTurnStarted"]}}]
    hero.hp = hero.max_hp / 2
    battle.turn_owner = hero
    battle.fire(hero, battle_sim.TURN_START_PHASES, [])
    assert hero.hp == pytest.approx(hero.max_hp / 2)


MONSTER_HUNTER = {**passive("IncreaseStamina", "Owner", "0.05*MAX_STAMINA", "relatedEffectIsAoe&&isOwnerProduceRelatedEffect"
                            "&&!relationTargetIsAlly&&canUniqueApplyForRelationTargetCurrentTurn", effect_no=1000521),
                  "skill_name": "Monster Hunter set"}


def test_a_once_a_turn_per_target_effect_goes_off_once_for_a_skill_hitting_twice(knowledge):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.passives = hero.passives + [MONSTER_HUNTER]
    fury = battle_sim.Skill("A3", "Rabid Fury", 3, 0, 0, "AliveEnemies",
                            [{**effect("Damage", "AllEnemies", "1*ATK"), "id": 801}, {**effect("Damage", "AllEnemies", "1*ATK"), "id": 802}])
    five = battle_sim.stamina_change("0.05*MAX_STAMINA", 0, sim.to_turn)
    battle.turn_owner = hero
    battle.use_skill(hero, fury, [])
    assert hero.stamina == five
    battle.unique_applied.clear()  # a new turn
    battle.use_skill(hero, fury, [])
    assert hero.stamina == 2 * five
    assert not sim.missing.get("Poisoner")


def test_a_removal_or_a_steal_rolls_its_chance_for_each_target(knowledge):
    for kind, roll, left_on_boss in (("RemoveBuff", 0.6, 1), ("RemoveBuff", 0.4, 0), ("StealBuff", 0.6, 1), ("StealBuff", 0.4, 0)):
        _, battle, hero, tank, boss = transfer_battle(knowledge, roll=roll)
        boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True)]
        taking = {**effect(kind, "Target", chance=0.5), "id": 703, "params": STEAL_ALL}
        context = battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Condemn", 3, 0, 0, None, [taking]), boss)
        battle.apply_effect(taking, context, [hero, tank], [boss], [])
        assert len(boss.statuses) == left_on_boss, (kind, roll)
        assert context.went_off == (left_on_boss == 0)
        if kind == "StealBuff":
            assert len(hero.statuses) == 1 - left_on_boss
    # Two targets: the first roll fails, the second passes; only the second loses its buff.
    for kind in ("RemoveBuff", "StealBuff"):
        _, battle, hero, tank, boss = transfer_battle(knowledge)
        rolls = iter([0.6, 0.4])
        battle.rng.random = lambda: next(rolls)
        tank.statuses = [battle_sim.Status("IncreaseAttack25", 2, tank, True)]
        boss.statuses = [battle_sim.Status("IncreaseDefence60", 2, boss, True)]
        taking = {**effect(kind, "AllEnemies", chance=0.5), "id": 707, "params": STEAL_ALL}
        context = battle_sim.SkillContext(hero, battle_sim.Skill("A3", "Condemn", 3, 0, 0, None, [taking]), boss)
        battle.apply_effect(taking, context, [hero], [tank, boss], [])
        assert (len(tank.statuses), len(boss.statuses)) == (1, 0), kind
        if kind == "StealBuff":
            assert [s.name for s in hero.statuses] == ["IncreaseDefence60"]


def test_a_revive_whose_condition_fails_gives_its_turn_meter_to_no_one(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    savior = savior_skill()
    savior.effects[0] = {**savior.effects[0], "condition": "deadAlliesCount>=2"}
    battle.die(tank, boss)
    battle.use_skill(hero, savior, [])
    assert not tank.alive
    assert boss.stamina == 0 and hero.stamina == 0


def test_a_once_a_turn_per_target_effect_after_a_hit_is_keyed_by_its_own_id(knowledge):
    # An active skill: the hit comes first, the once-a-turn Turn Meter second (Crippling Blows' shape).
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    meter = {**effect("IncreaseStamina", "Owner", "0.05*MAX_STAMINA", condition="canUniqueApplyForRelationTargetCurrentTurn"),
             "id": 812}
    strike = battle_sim.Skill("A1", "Strike", 0, 0, 0, "AliveEnemies", [{**effect("Damage", "Target", "1*ATK"), "id": 811}, meter])
    five = battle_sim.stamina_change("0.05*MAX_STAMINA", 0, sim.to_turn)
    battle.use_skill(hero, strike, [])
    battle.use_skill(hero, strike, [])  # the same turn
    assert hero.stamina == five


def test_a_once_a_turn_per_target_effect_on_all_enemies_counts_each_enemy(knowledge):
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    meter = {**effect("IncreaseStamina", "AllEnemies", "0.05*MAX_STAMINA", condition="canUniqueApplyForRelationTargetCurrentTurn"),
             "id": 821}
    skill_used = battle_sim.Skill("A2", "Agonize", 3, 0, 0, None, [meter])
    five = battle_sim.stamina_change("0.05*MAX_STAMINA", 0, sim.to_turn)
    for _ in range(2):  # the same turn
        battle.apply_effect(meter, battle_sim.SkillContext(hero, skill_used, boss), [hero], [tank, boss], [])
    assert (tank.stamina, boss.stamina) == (five, five)


def test_a_duration_change_extends_a_status_its_owner_places_from_a_passive_set_off_by_a_hit(knowledge, monkeypatch):
    _, battle, hero, tank, boss = duration_battle(knowledge, monkeypatch, roll=0.1)
    reaction = battle_sim.Skill("P", "Retaliate", 0, 0, 0, None, [])
    context = battle_sim.SkillContext(hero, reaction, boss, passive=True, owner_produces=False, relation_target=hero)
    battle.place_status({"name": "ReduceDamageTaken25", "turns": 2}, True, None, context, hero, [])
    assert hero.statuses[-1].turns == 3


def test_all_except_selected_takes_every_status_but_those_listed(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    battle.sim.status_types = {"Shield": {"id": 60}, "IncreaseAttack25": {"id": 120}}
    boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True), battle_sim.Status("Shield", 1, boss, True, 5000.0)]
    strip = {**effect("RemoveBuff", "Target"), "id": 704,
             "params": {"UnapplyStatusEffectParams.Count": "-1", "UnapplyStatusEffectParams.UnapplyMode": "AllExceptSelected",
                        "UnapplyStatusEffectParams.StatusEffectTypeIds": "60"}}
    battle.apply_effect(strip, battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Strip", 3, 0, 0, None, [strip]), boss),
                        [hero, tank], [boss], [])
    assert [s.name for s in boss.statuses] == ["Shield"]


def test_a_removal_whose_relation_names_a_status_takes_that_status(knowledge):
    # Standstill's shape: Selected, no list, Count 1, relation kinds Freeze; its text removes the [Freeze].
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    battle.sim.status_types = {"Freeze": {"id": 5}, "DecreaseDefence60": {"id": 151}}
    boss.statuses = [battle_sim.Status("DecreaseDefence60", 2, hero, False), battle_sim.Status("Freeze", 1, hero, False)]
    thaw = {**effect("RemoveDebuff", "Target"), "id": 705, "relation": {"effect_id": 1, "kinds": ["Freeze"], "phases": []},
            "params": {"UnapplyStatusEffectParams.Count": "1", "UnapplyStatusEffectParams.UnapplyMode": "Selected"}}
    battle.apply_effect(thaw, battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Standstill", 3, 0, 0, None, [thaw]), boss),
                        [hero, tank], [boss], [])
    assert [s.name for s in boss.statuses] == ["DecreaseDefence60"]


TOTEM = {**passive("StealBuff", "RandomEnemy", condition="!relationProducerIsAlly", phase="AfterEffectProcessed", kinds=()),
         "params": STEAL_ALL, "skill_name": "Totem Ward"}
DEFENSE = {**passive("StealBuff", "RelationProducer", condition="!relationProducerIsAlly&&ownerIsRelatedEffectTarget"),
           "params": STEAL_ALL, "skill_name": "Grim Defense"}


def test_a_passive_steal_whose_trigger_is_only_in_its_text_is_reported_and_steals_nothing(knowledge):
    sim, battle, hero, boss = mastery_battle(knowledge, {"500901": TOTEM, "500902": DEFENSE})
    missing = sim.missing.get("Poisoner", set())
    assert any("500901" in item and "StealBuff" in item for item in missing), missing
    assert not any("500902" in item for item in missing)
    for steal, stolen in ((TOTEM, 0), (DEFENSE, 1)):
        boss.statuses, hero.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True)], []
        reaction = battle_sim.Skill("P", steal["skill_name"], 0, 0, 0, None, [steal])
        context = battle_sim.SkillContext(hero, reaction, boss, passive=True, owner_produces=False)
        battle.apply_effect(steal, context, [hero], [boss], [])
        assert len(hero.statuses) == stolen, steal["skill_name"]


def test_a_stolen_or_transferred_status_keeps_its_turns_under_a_duration_change(knowledge, monkeypatch):
    _, battle, hero, tank, boss = duration_battle(knowledge, monkeypatch, roll=0.1)
    boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True)]
    steal = {**effect("StealBuff", "Target"), "id": 706, "params": STEAL_ALL}
    battle.apply_effect(steal, battle_sim.SkillContext(hero, battle_sim.Skill("A3", "Hidden Gun", 3, 0, 0, None, [steal]), boss),
                        [hero, tank], [boss], [])
    assert [(s.name, s.turns) for s in hero.statuses] == [("IncreaseAttack25", 2)]
    tank.statuses = [battle_sim.Status("DecreaseDefence60", 2, boss, False)]
    battle.use_skill(hero, transfer_skill(), [])
    assert ("DecreaseDefence60", 2, "Poisoner") in debuffs(boss)


def test_a_passive_naming_its_own_kind_waits_for_it_outside_a_turns_start(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    hero.passives = hero.passives + [{**HEAL_SET, "relation": {"effect_id": None, "kinds": ["Heal"], "phases": ["AfterSkillUsed"]}}]
    hero.hp = hero.max_hp / 2
    battle.turn_owner = hero
    battle.fire(hero, battle_sim.SKILL_PHASES, [], kinds={"Damage"})
    assert hero.hp == pytest.approx(hero.max_hp / 2)


def test_a_cocoon_holds_its_placing_formula(knowledge):
    # Rotten Ward's shape: ApplyBuff Cocoon at 0.2*TRG_HP, the target's MAX HP.
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.hp = tank.max_hp / 2
    ward = {**effect("ApplyBuff", "Target", "0.2*TRG_HP", statuses=[("Cocoon", 4)]), "id": 801}
    context = battle_sim.SkillContext(hero, battle_sim.Skill("A3", "Rotten Ward", 8, 5, 0, None, [ward]), tank)
    battle.apply_effect(ward, context, [hero, tank], [boss], [])
    cocoon = next(s for s in tank.statuses if s.name == "Cocoon")
    assert cocoon.value == pytest.approx(0.2 * tank.max_hp) and cocoon.turns == 4 and cocoon.buff
    # Placed by another fighter: it counts down at the end of each of the holder's turns, gone after the 4th (a recorded
    # Hydra fight: Wrath's Cocoon showed 4, 3, 2, 1 turns and was gone after Wrath's 4th turn).
    for _ in range(3):
        battle.end_turn(tank)
    assert any(s.name == "Cocoon" for s in tank.statuses)
    battle.end_turn(tank)
    assert not any(s.name == "Cocoon" for s in tank.statuses)


def test_a_cocoon_cant_be_removed_or_stolen_but_still_counts_as_a_buff(knowledge):
    # Life Barrier "cannot be removed or stolen".
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    boss.statuses = [battle_sim.Status("IncreaseAttack25", 2, boss, True), battle_sim.Status("Cocoon", 4, boss, True, 5000.0)]
    strip = {**effect("RemoveBuff", "Target"), "id": 703, "params": STEAL_ALL}
    battle.apply_effect(strip, battle_sim.SkillContext(hero, battle_sim.Skill("A2", "Strip", 3, 0, 0, None, [strip]), boss),
                        [hero, tank], [boss], [])
    assert [(s.name, s.value) for s in boss.statuses] == [("Cocoon", 5000.0)] and boss.count_of(True) == 1
    boss.statuses.insert(0, battle_sim.Status("IncreaseAttack25", 2, boss, True))
    steal = {**effect("StealBuff", "Target"), "id": 704, "params": STEAL_ALL}
    battle.apply_effect(steal, battle_sim.SkillContext(hero, battle_sim.Skill("A3", "Hidden Gun", 3, 0, 0, None, [steal]), boss),
                        [hero, tank], [boss], [])
    assert [s.name for s in boss.statuses] == ["Cocoon"]
    assert [s.name for s in hero.statuses] == ["IncreaseAttack25"]


def test_a_fighter_already_at_0_hp_absorbs_nothing_with_its_cocoon(knowledge):
    # Waiting for its hit's passives before it dies (dies_after_hit): the Cocoon takes no more damage and scores none.
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.hp = 0.0
    cocoon = battle_sim.Status("Cocoon", 4, tank, True, 1000.0)
    tank.statuses = [cocoon]
    battle.receive(tank, boss, 500)
    assert cocoon.value == pytest.approx(1000) and boss.damage_dealt == 0


def test_a_cocoon_absorbs_damage_before_hp_scores_it_and_goes_when_emptied(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.statuses = [battle_sim.Status("Cocoon", 4, tank, True, 1000.0)]
    assert battle.receive(tank, boss, 600) == 0  # all of it into the Cocoon, none into HP
    assert tank.hp == tank.max_hp and tank.statuses[0].value == pytest.approx(400)
    assert boss.damage_dealt == pytest.approx(600)  # absorbed by a Cocoon still counts as dealt
    battle.receive_fixed(tank, boss, 1000, related_status="ContinuousDamage5p", scales_by_hp=True)  # damage over time too
    assert tank.statuses == [] and tank.hp == pytest.approx(tank.max_hp - 600)
    assert boss.damage_dealt == pytest.approx(1600)


def test_damage_empties_a_shield_before_a_cocoon_and_only_the_cocoon_part_scores(knowledge):
    _, battle, hero, tank, boss = transfer_battle(knowledge)
    tank.statuses = [battle_sim.Status("Cocoon", 4, tank, True, 200.0), battle_sim.Status("Shield", 2, tank, True, 100.0)]
    battle.receive(tank, boss, 250)
    assert [(s.name, s.value) for s in tank.statuses] == [("Cocoon", pytest.approx(50))]
    assert boss.damage_dealt == pytest.approx(150) and tank.hp == tank.max_hp


def test_formulas_read_a_relation_targets_cocoon(knowledge):
    # Valla's Piercing Blade checks Cocoon_KindId; Yannica's Elven Judgment reads RelationTargetCocoonValue.
    _, battle, hero, boss, context = one_battle(knowledge)
    resolver = battle_sim.Resolver(battle, hero, boss, context)
    assert resolver.call("RelationTargetHasEffectOfKind", ["Cocoon_KindId"]) == 0
    assert resolver.value("RelationTargetCocoonValue") == 0
    boss.statuses.append(battle_sim.Status("Cocoon", 2, boss, True, 3000.0))
    assert resolver.call("RelationTargetHasEffectOfKind", ["Cocoon_KindId"]) == 1
    assert resolver.value("RelationTargetCocoonValue") == pytest.approx(3000)


def test_a_name_glued_to_a_number_counts_for_nothing():
    # Second Wind's shield: "DEALT_DMG>=0.1TRG_B_HP" reads as DEALT_DMG>=0.1, so any hit that takes HP passes.
    condition = "DEALT_DMG>=0.1TRG_B_HP"
    assert formula.run(condition, Values(DEALT_DMG=52, TRG_B_HP=16000)) == 1
    assert formula.run(condition, Values(DEALT_DMG=0, TRG_B_HP=16000)) == 0
    assert formula.names_in(condition) == {"DEALT_DMG"}


@pytest.mark.parametrize("text", ["1e-5", "1E5*ATK", "0x10", "2*0XfF", "1e5HP", "0xFFG"])
def test_an_exponent_or_hex_number_cant_be_read(text):
    with pytest.raises(formula.FormulaError):
        formula.parse(text)


# Revives


def glorious_return(count=2):
    """Revives `count` random allies; the Turn Meter and the Shield go only to those it revived (relation effect_id)."""
    return skill("Glorious Return", 5, [
        {**effect("Revive", "RandomRevivableAlly", "0.2*TRG_HP", count=count), "id": 221},
        {**effect("IncreaseStamina", "RelationTarget", "0.2*MAX_STAMINA"), "id": 222,
         "relation": {"effect_id": 221, "kinds": [], "phases": ["AfterEffectProcessedOnTarget"]}},
        {**effect("ApplyBuff", "RelationTarget", "0.3*TRG_HP", statuses=[("Shield", 2)]), "id": 223,
         "relation": {"effect_id": 221, "kinds": [], "phases": ["AfterEffectAppliedOnTarget"]}},
    ], targets="DeadAllies")


def revive_battle(knowledge, count=2):
    knowledge.raw["skills"]["22"] = glorious_return(count)
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    fighters = sim.fresh_copy(sim.team_fighters([{"champion": name} for name in ("Poisoner", "Medic", "Tank")])
                              + [sim.boss_fighter(stage, None)])
    return sim, battle_sim.Battle(sim, fighters, 1, record=False), fighters


def kill(*fighters):
    for fighter in fighters:
        fighter.alive, fighter.hp = False, 0.0


def test_a_revive_whose_other_effects_follow_the_revived_waits_for_a_dead_ally(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = revive_battle(knowledge)
    revive = medic.skills[1]
    medic.turns_taken = 1  # choose_skill runs inside the Medic's own turn
    assert not battle.worth_using(medic, revive) and battle.choose_skill(medic).name == "Tap"
    kill(tank)
    assert battle.worth_using(medic, revive) and battle.choose_skill(medic).name == "Glorious Return"


def test_a_random_revive_with_a_count_brings_back_that_many_different_allies(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = revive_battle(knowledge)
    kill(poisoner, tank)
    battle.use_skill(medic, medic.skills[1], [])
    assert poisoner.alive and tank.alive
    assert poisoner.hp == pytest.approx(0.2 * poisoner.max_hp) and tank.hp == pytest.approx(0.2 * tank.max_hp)
    assert all(any(s.name == "Shield" for s in f.statuses) and f.stamina > 0 for f in (poisoner, tank))
    sim, battle, (poisoner, medic, tank, boss) = revive_battle(knowledge)
    kill(tank)
    battle.use_skill(medic, medic.skills[1], notes := [])  # 2 to revive, 1 dead: that one
    assert tank.alive and [note for note in notes if note.startswith("revives")] == ["revives Tank"]


def revive_with(knowledge, *others):
    """The Medic's A2: a revive of all dead allies (id 301) with `others` beside it."""
    knowledge.raw["skills"]["22"] = skill("Revive Plus", 4, [
        {**effect("Revive", "AllDeadAllies", "0.5*TRG_HP"), "id": 301}, *others], targets="AliveAllies")
    sim = battle_sim.Simulator(knowledge, STATE)
    stage = sim.clan_boss_stage("Nightmare", "Void")["stage"]
    fighters = sim.fresh_copy(sim.team_fighters([{"champion": name} for name in ("Poisoner", "Medic", "Tank")])
                              + [sim.boss_fighter(stage, None)])
    return battle_sim.Battle(sim, fighters, 1, record=False), fighters


TIED_TURN_METER = {**effect("IncreaseStamina", "RelationTarget", "0.5*MAX_STAMINA"), "id": 302,
                   "relation": {"effect_id": 301, "kinds": [], "phases": ["AfterEffectProcessedOnTarget"]}}


def test_a_revive_that_grants_its_user_an_extra_turn_is_used_with_no_one_dead(knowledge):
    # Lifestream: its Extra Turn names the revive in its relation but goes to the user, when no one was revived.
    extra_turn = {**effect("ExtraTurn", "Producer", condition="revivedAlliesCount==0"), "id": 303,
                  "relation": {"effect_id": 301, "kinds": [], "phases": ["AfterEffectProcessed"]}}
    battle, (poisoner, medic, tank, boss) = revive_with(knowledge, TIED_TURN_METER, extra_turn)
    assert battle.worth_using(medic, medic.skills[1])


def test_a_revive_that_also_heals_every_ally_is_used_with_no_one_dead(knowledge):
    # Its Turn Meter goes only to the revived, but its heal reaches every ally: used on cooldown, as before.
    heal = {**effect("Heal", "AllAllies", "0.2*TRG_HP"), "id": 304}
    battle, (poisoner, medic, tank, boss) = revive_with(knowledge, TIED_TURN_METER, heal)
    assert battle.worth_using(medic, medic.skills[1])


def test_a_revive_whose_only_other_effect_follows_another_tied_one_waits(knowledge):
    # A chain: a buff on whoever the revived-only Turn Meter reached is tied to the revive too.
    chained = {**effect("ApplyBuff", "RelationTarget", statuses=[("Shield", 2)]), "id": 305,
               "relation": {"effect_id": 302, "kinds": [], "phases": ["AfterEffectProcessedOnTarget"]}}
    battle, (poisoner, medic, tank, boss) = revive_with(knowledge, TIED_TURN_METER, chained)
    assert not battle.worth_using(medic, medic.skills[1])
    kill(tank)
    assert battle.worth_using(medic, medic.skills[1])


# A skill that works while its owner is dead (Unbeatable Wukong's shape): a turn count while dead, a revive at the fourth,
# a reset once revived, and the revive's own Turn Meter.
SELF_REVIVE = [
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(1)+1", "producerIsDead", "AfterTurnStarted", kinds=(),
            effect_no=8001),
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(1)*0", "!producerIsDead", "AfterEffectProcessedOnTarget",
            kinds=("Revive", "ReviveOnDeath"), effect_no=8002),
    passive("Revive", "Producer", "1*HP", "HeroCounterWithId(1)==4", "AfterTurnStarted", kinds=(), effect_no=8003),
    passive("IncreaseStamina", "Producer", "MAX_STAMINA", None, "AfterEffectProcessedOnTarget", kinds=(), effect_id=8003,
            effect_no=8004),
]
# A passive of another skill that counts every turn start: it has no business going on while its owner is dead.
TURN_TALLY = passive("SetHeroCounter", "Producer", "HeroCounterWithId(2)+1", None, "AfterTurnStarted", kinds=(),
                     effect_no=8011)


def self_revive_battle(knowledge, effects=SELF_REVIVE):
    knowledge.raw["skills"]["13"] = skill("Unbeatable [P]", targets=None, effects=effects)
    knowledge.raw["skills"]["14"] = skill("Tally [P]", targets=None, effects=[TURN_TALLY])
    poisoner = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 1)
    poisoner["skill_ids"] = [11, 12, 13, 14]
    sim, battle, hero, boss, _ = one_battle(knowledge)
    battle.choose_skill = lambda actor: None  # the boss's turns only start and end
    return sim, battle, hero, boss


def test_a_dead_champions_skill_counts_turn_starts_and_revives_it_at_the_fourth(knowledge):
    # Recorded fights: Sun Wukong came back at the 4th turn start after his death, any side's turn, all 44 times. The
    # snapshots after it: full HP in 39 of 39, Turn Meter 100 in 37 (110 in 2), no buffs or debuffs in 36.
    sim, battle, hero, boss = self_revive_battle(knowledge)
    hero.statuses.append(battle_sim.Status("IncreaseAttack25", 2, hero, True))
    battle.die(hero, boss)
    for turn in range(1, 4):
        battle.take_turn(boss)
        assert not hero.alive and hero.counters["hero:1"] == turn
    battle.take_turn(boss)
    assert hero.alive and hero.hp == hero.max_hp and hero.statuses == []
    assert hero.stamina == sim.to_turn


def test_a_dead_champions_other_passives_stay_quiet(knowledge):
    sim, battle, hero, boss = self_revive_battle(knowledge)
    battle.take_turn(boss)
    assert hero.counters["hero:2"] == 1  # alive: it counts
    battle.die(hero, boss)
    for _ in range(3):
        battle.take_turn(boss)
    assert hero.counters["hero:2"] == 1 and hero.counters["hero:1"] == 3


def test_a_revive_resets_the_count_so_the_champion_comes_back_after_each_death(knowledge):
    # Recorded fights: up to 3 such revives in one battle, each 4 turn starts after the death before it.
    sim, battle, hero, boss = self_revive_battle(knowledge)
    for _ in range(3):
        battle.die(hero, boss)
        for _ in range(4):
            battle.take_turn(boss)
        assert hero.alive and hero.counters["hero:1"] == 0


def test_only_a_condition_that_asks_if_the_owner_is_dead_at_a_turns_start_or_end_keeps_a_skill_working():
    def one(condition, phase="AfterTurnStarted"):
        return [passive("SetHeroCounter", "Producer", "0", condition, phase, kinds=())]

    assert battle_sim.works_while_dead(one("producerIsDead")) == [True]
    assert battle_sim.works_while_dead(one("(HeroCounterWithId(1)==9)||ownerIsDead", "TurnFinished")) == [True]
    assert battle_sim.works_while_dead(one("!producerIsDead")) == [False]
    assert battle_sim.works_while_dead(one("producerIsDead", "AfterDamageDealt")) == [False]


def test_a_reset_that_asks_if_the_owner_is_dead_runs_at_each_turns_end_while_dead(knowledge):
    # Odin's Wisdom's shape: a count on every turn start, back to 0 at a turn's end once its owner is dead.
    every_ninth = [
        passive("SetHeroCounter", "Producer", "HeroCounterWithId(1)+1", None, "AfterTurnStarted", kinds=(), effect_no=8021),
        passive("SetHeroCounter", "Producer", "HeroCounterWithId(1)*0", "(HeroCounterWithId(1)==9)||ownerIsDead",
                "TurnFinished", kinds=(), effect_no=8022),
    ]
    sim, battle, hero, boss = self_revive_battle(knowledge, every_ninth)
    battle.take_turn(boss)
    battle.take_turn(boss)
    assert hero.counters["hero:1"] == 2
    battle.die(hero, boss)
    battle.take_turn(boss)
    assert hero.counters["hero:1"] == 0
    assert not any("ownerIsDead" in item for item in sim.missing.get("Poisoner", set()))


# Of a skill that works while its owner is dead, an effect with no condition (Odin's Wisdom's count on every turn
# start) stays quiet; one whose condition reads the counter the dead-asking effect counts up runs (here always true).
WHILE_DEAD_SPLIT = SELF_REVIVE[:1] + [
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(3)+1", None, "AfterTurnStarted", kinds=(), effect_no=8031),
    passive("SetHeroCounter", "Producer", "HeroCounterWithId(4)+1", "HeroCounterWithId(1)>=0", "AfterTurnStarted",
            kinds=(), effect_no=8032),
]


def test_only_the_effects_that_ask_or_read_the_dead_count_run_while_dead(knowledge):
    sim, battle, hero, boss = self_revive_battle(knowledge, WHILE_DEAD_SPLIT)
    battle.take_turn(boss)
    assert hero.counters["hero:3"] == 1 and hero.counters["hero:4"] == 1  # alive: both count
    battle.die(hero, boss)
    for _ in range(3):
        battle.take_turn(boss)
    assert hero.counters["hero:1"] == 3 and hero.counters["hero:4"] == 4
    assert hero.counters["hero:3"] == 1


REVIVE_LISTENER = passive("SetHeroCounter", "Producer", "HeroCounterWithId(1)*0", "ownerIsRelatedEffectTarget",
                          "AfterEffectProcessedOnTarget", kinds=("Revive", "ReviveOnDeath"), effect_no=8041)


def test_a_revive_on_death_status_sets_off_the_holders_revive_listeners(knowledge):
    knowledge.raw["skills"]["13"] = skill("Listener [P]", targets=None, effects=[REVIVE_LISTENER])
    sim, battle, hero, boss, _ = one_battle(knowledge)
    hero.counters["hero:1"] = 3
    hero.statuses.append(battle_sim.Status("ReviveOnDeath", 2, hero, True))
    battle.die(hero, boss)
    assert hero.alive and hero.counters["hero:1"] == 0


def test_a_passive_revives_tied_turn_meter_goes_to_the_ally_it_revived(knowledge):
    # Skull Brood's shape: a revive at its owner's turn start, 50% Turn Meter tied to it on the revived ally.
    knowledge.raw["skills"]["13"] = skill("Brood [P]", targets=None, effects=[
        passive("Revive", "AllDeadAllies", "0.5*TRG_HP", "isOwnersTurn&&deadAlliesCount>0", "AfterTurnStarted",
                kinds=(), effect_no=8051),
        passive("IncreaseStamina", "RelationTarget", "0.5*MAX_STAMINA", None, "AfterEffectProcessedOnTarget",
                kinds=(), effect_id=8051, effect_no=8052)])
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    battle.choose_skill = lambda actor: None
    battle.die(tank, boss)
    battle.take_turn(hero)
    assert tank.alive and tank.stamina == sim.to_turn // 2
    assert hero.stamina == 0


def test_a_revive_listener_of_an_only_one_per_team_copy_stays_quiet(knowledge):
    knowledge.raw["skills"]["33"] = skill("Listener [P]", targets=None, effects=[REVIVE_LISTENER],
                                          description="If there are multiple Champions on the team with this skill, "
                                                      "only one will activate.")
    for type_id in (1, 3):
        holder = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == type_id)
        holder["skill_ids"] = holder["skill_ids"] + [33]
    sim, battle, hero, tank, boss = transfer_battle(knowledge)
    revive = effect("Revive", "Target", "0.5")
    for hero_alive, left in ((True, 5), (False, 0)):
        hero.alive = hero_alive
        tank.counters["hero:1"] = 5
        tank.alive, tank.hp = False, 0.0
        battle.apply_effect(revive, battle_sim.SkillContext(hero, hero.skills[0], tank), [hero, tank], [boss], [])
        assert tank.alive and tank.counters["hero:1"] == left  # the copy in the earlier slot is the one that works


def test_a_reader_of_a_counter_only_reset_while_dead_stays_quiet_while_dead(knowledge):
    # The dead-asking effect here only resets its counter (Odin's Wisdom's 919042), so nothing reading that counter has
    # a dead count to follow: the reader (always true here) runs only while its owner is alive.
    reset_only = [
        passive("SetHeroCounter", "Producer", "HeroCounterWithId(5)*0", "ownerIsDead", "TurnFinished", kinds=(),
                effect_no=8061),
        passive("SetHeroCounter", "Producer", "HeroCounterWithId(6)+1", "HeroCounterWithId(5)>=0", "AfterTurnStarted",
                kinds=(), effect_no=8062),
    ]
    assert battle_sim.works_while_dead(reset_only) == [True, False]
    sim, battle, hero, boss = self_revive_battle(knowledge, reset_only)
    battle.take_turn(boss)
    assert hero.counters["hero:6"] == 1
    battle.die(hero, boss)
    for _ in range(3):
        battle.take_turn(boss)
    assert hero.counters["hero:6"] == 1


# Revives on a death (PassiveReviveOnDeathProcessing). Pyre's shape: when its owner is killed, a random other dead ally
# comes back with full HP, if one is dead and the owner died this turn.
PYRE = {**passive("Revive", "RandomRevivableAlly", "TRG_HP", "deadAlliesCount>1&&ownerIsDead&&didProducerDieThisTurn",
                  "PassiveReviveOnDeathProcessing", kinds=(), effect_no=9101), "exclude": "Producer"}
# A revive of its own owner when killed (Unkillable's shape).
UNKILLABLE = passive("Revive", "Producer", "0.5*HP", "ownerIsDead", "PassiveReviveOnDeathProcessing", kinds=(),
                     effect_no=9111)


def on_death_battle(knowledge, effects=(PYRE,), cooldown=6, bonuses=(("Cooldown", 1),), description=""):
    """The Poisoner gets a revive on death; Poisoner, Medic, Tank and the boss fight."""
    knowledge.raw["skills"]["13"] = skill("Pyre [P]", cooldown, effects, targets=None, bonuses=bonuses,
                                          description=description)
    sim, battle, fighters = revive_battle(knowledge)
    battle.choose_skill = lambda actor: None  # turns only start and end
    return sim, battle, fighters


def test_a_revive_of_others_on_its_owners_death_brings_back_a_dead_ally_with_full_hp(knowledge):
    # The recorded fight: Pyre went off as its owner was killed, and the snapshot after showed the ally it revived at
    # full HP, with no statuses, its Turn Meter one tick above 0; its owner stayed dead.
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    medic.stamina = 500
    battle.die(medic, boss)
    poisoner.statuses.append(battle_sim.Status("IncreaseAttack25", 2, poisoner, True))
    battle.die(poisoner, boss)
    assert medic.alive and medic.hp == medic.max_hp and medic.stamina == 0 and medic.statuses == []
    assert not poisoner.alive and poisoner.statuses == []
    assert [death["champion"] for death in battle.deaths] == ["Medic", "Poisoner"]
    assert not any("PassiveReviveOnDeathProcessing" in item for item in sim.missing.get("Poisoner", set()))


def test_a_revive_of_others_never_picks_its_own_dead_owner(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    battle.rng.choice = lambda pool: pool[0]  # the Poisoner comes first among the dead, were it in the pool
    kill(medic)
    battle.die(poisoner, boss)
    assert medic.alive


def test_a_revive_on_death_needs_another_dead_ally_and_then_waits_out_its_booked_cooldown(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    battle.die(poisoner, boss)  # no one else dead: nothing to revive, and the skill stays ready
    assert poisoner.passive_cooldowns.get(13, 0) == 0
    poisoner.alive, poisoner.hp = True, poisoner.max_hp
    kill(medic)
    battle.die(poisoner, boss)
    assert medic.alive and poisoner.passive_cooldowns[13] == 5  # 6, one turn off booked
    poisoner.alive, poisoner.hp = True, poisoner.max_hp
    kill(tank)
    battle.die(poisoner, boss)
    assert not tank.alive  # on cooldown
    poisoner.alive, poisoner.hp = True, poisoner.max_hp
    for _ in range(6):  # the owner's turns count it down (not the first)
        battle.take_turn(poisoner)
    battle.die(poisoner, boss)
    assert tank.alive


def test_a_revive_on_death_goes_off_for_an_ally_killed_later_in_the_turn_its_owner_died(knowledge):
    # Pyre's didProducerDieThisTurn: its owner, killed first with no one else dead, still revives an ally killed after
    # it in the same turn; not one killed in a later turn. No cooldown here, so only the turn holds it back.
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, cooldown=0, bonuses=())
    battle.die(poisoner, boss)
    battle.die(medic, boss)
    assert medic.alive and [death["champion"] for death in battle.deaths] == ["Poisoner"]
    battle.take_turn(boss)
    battle.die(tank, boss)
    assert not tank.alive


def test_a_revive_of_its_own_owner_saves_it_from_dying(knowledge):
    # Recorded fights: none of 10 passive self-revives was logged as a death; the snapshot after showed the share of HP
    # the effect names, no statuses, and a Turn Meter one tick above 0.
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE], 3, ())
    poisoner.stamina = 500
    poisoner.statuses.append(battle_sim.Status("IncreaseAttack25", 2, poisoner, True))
    battle.die(poisoner, boss)
    assert poisoner.alive and poisoner.hp == poisoner.max_hp / 2 and poisoner.statuses == [] and poisoner.stamina == 0
    assert battle.deaths == [] and poisoner.passive_cooldowns[13] == 3


def test_a_block_revive_on_the_dying_owner_stops_its_revive_of_itself(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE], 3, ())
    poisoner.statuses.append(battle_sim.Status("BlockRevive", 2, boss, False))
    battle.die(poisoner, boss)
    assert not poisoner.alive and poisoner.statuses == [] and len(battle.deaths) == 1


def test_a_revive_on_death_only_available_with_a_partner_waits_for_the_partner(knowledge):
    # Recorded fights: Alika's and Skullcrown's revives on death didn't go off, ready, with their partner missing.
    text = "Revives this Champion with 50% HP. [Only available when {} is on the same team.]"
    for partner, saved in (("Tank", True), ("Demon Lord", False)):
        sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE], 3, (),
                                                                     text.format(partner))
        battle.die(poisoner, boss)
        assert poisoner.alive == saved


def test_a_passive_revives_tied_effect_after_it_goes_off_once_on_the_revived_owner(knowledge):
    # Withstand's shape: a Block Damage buff tied to the revive, on AfterEffectProcessed, for the reviver itself.
    block = passive("ApplyBuff", "RelationProducer", None, None, "AfterEffectProcessed", kinds=(), effect_id=9111,
                    statuses=[("BlockDamage", 1)], effect_no=9112)
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE, block], 8, ())
    battle.die(poisoner, boss)
    assert poisoner.alive and [s.name for s in poisoner.statuses] == ["BlockDamage"]


def test_the_partner_and_cooldown_of_a_revive_on_death_come_from_its_skill():
    sim = battle_sim.Simulator.__new__(battle_sim.Simulator)
    sim.knowledge = type("K", (), {"types": {3: {"name": "Tank"}, 4: {"name": "Tanker"}}})()
    one = skill("Pyre [P]", 6, [PYRE], targets=None, bonuses=(("Cooldown", 1),),
                description="[Only available when Tank is on the same team.]")
    assert sim.revive_on_death_settings(PYRE, one, 13, {}) == {"skill_cooldown": 5, "cooldown_skill_id": 13,
                                                               "partner_ids": {3}}
    assert sim.revive_on_death_settings(PYRE, one, 13, {"13": 1})["skill_cooldown"] == 6  # not booked
    assert sim.revive_on_death_settings(UNKILLABLE, skill("U [P]", 0, [UNKILLABLE], targets=None), 13, {}) == {}
    assert sim.revive_on_death_settings(passive("Heal", "Producer", "1"), one, 13, {}) == {}


def test_a_blocked_revive_of_itself_still_starts_its_cooldown_so_its_owner_stays_dead(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE], 3, ())
    poisoner.statuses.append(battle_sim.Status("BlockRevive", 2, boss, False))
    battle.die(poisoner, boss)
    assert not poisoner.alive and poisoner.passive_cooldowns[13] == 3
    battle.die(medic, boss)  # a later death: the dead owner's cooldown never counts down
    assert not poisoner.alive


def test_a_partner_named_in_the_text_counts_while_dead(knowledge):
    text = "Revives this Champion with 50% HP. [Only available when Tank is on the same team.]"
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE], 3, (), text)
    battle.die(tank, boss)
    battle.die(poisoner, boss)
    assert poisoner.alive


def test_ally_team_names_count_the_whole_team_by_hero_id(knowledge):
    # A hero id is the type id without its last digit; the owner and the dead count, the other side doesn't.
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    poisoner.type_id, medic.type_id, tank.type_id, boss.type_id = 10891, 3914, 10905, 3916
    kill(tank)
    resolver = battle_sim.Resolver(battle, poisoner, None, None)
    assert resolver.call("AllyTeamContainsHero", [10900.0]) == 1.0
    assert resolver.call("AllyTeamContainsHero", [4770.0]) == 0.0
    assert resolver.call("AllyTeamHeroCountWithId", [3910.0]) == 1.0
    poisoner.type_id = 3916
    assert resolver.call("AllyTeamHeroCountWithId", [3910.0]) == 2.0
    assert resolver.value("AllyTeamMembersCount") == 3.0


def test_a_revive_on_death_whose_condition_names_a_dead_partner_saves_its_owner(knowledge):
    # Cimmerian Connection's shape: in a recorded fight it revived Conan with 50% HP while Valeria lay dead.
    partner = passive("Revive", "Producer", "0.5*HP", "AllyTeamContainsHero(10900)&&ownerIsDead",
                      "PassiveReviveOnDeathProcessing", kinds=(), effect_no=9121)
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [partner], 3, ())
    tank.type_id = 10905
    battle.die(tank, boss)
    battle.die(poisoner, boss)
    assert poisoner.alive and poisoner.hp == poisoner.max_hp / 2 and battle.deaths[-1]["champion"] == "Tank"
    assert not any("AllyTeamContainsHero" in item for item in sim.missing.get("Poisoner", set()))


def test_a_debuff_a_champion_places_on_its_own_side_isnt_tallied(knowledge):
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    freeze = {"name": "Freeze", "turns": 1}
    context = battle_sim.SkillContext(poisoner, poisoner.skills[0], poisoner, passive=True)
    battle.place_status(freeze, False, None, context, poisoner, [])
    assert "Freeze" not in battle.tallies
    battle.place_status(freeze, False, None, context, boss, [])
    assert battle.tallies["Freeze"].attempted == 1


def test_the_dying_ones_own_revive_goes_before_a_teammates(knowledge):
    # Pyre's owner died this turn; then the Medic, who revives itself at 50%, dies: its own revive saves it first, so
    # Pyre (full HP) finds no one else dead and stays ready.
    knowledge.raw["skills"]["23"] = skill("Unkillable [P]", 3, [UNKILLABLE], targets=None)
    medic_type = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 2)
    medic_type["skill_ids"] = [21, 22, 23]
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge)
    battle.die(poisoner, boss)
    battle.die(medic, boss)
    assert medic.alive and medic.hp == medic.max_hp / 2 and poisoner.passive_cooldowns.get(13, 0) == 0


def test_a_passive_revives_tied_turn_meter_after_it_goes_off_once(knowledge):
    # Abominable Snogryn's shape: 30% Turn Meter tied to the revive on AfterEffectProcessed, for the reviver itself.
    meter = passive("IncreaseStamina", "RelationProducer", "0.3*MAX_STAMINA", None, "AfterEffectProcessed", kinds=(),
                    effect_id=9111, effect_no=9113)
    sim, battle, (poisoner, medic, tank, boss) = on_death_battle(knowledge, [UNKILLABLE, meter], 3, ())
    battle.die(poisoner, boss)
    assert poisoner.alive and poisoner.stamina == pytest.approx(0.3 * sim.to_turn, rel=1e-6)
