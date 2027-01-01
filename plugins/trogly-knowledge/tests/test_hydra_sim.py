import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import battle_sim  # noqa: E402
import hydra_sim  # noqa: E402
from knowledge_tools import Knowledge  # noqa: E402
from test_battle_sim import (KNOWLEDGE, PYRE, SELF_REVIVE, STATE, UNKILLABLE, WHILE_DEAD_SPLIT,  # noqa: E402
                              champion_type, effect, glorious_return, skill)

HEAD_STATS = {"health": 60_000, "attack": 500, "defence": 300, "speed": 90, "resistance": 50, "accuracy": 50,
              "critical_chance": 0.0, "critical_damage": 0.5}


def head(type_id, name):
    return {"wave": 1, "type_id": type_id, "name": name, "stars": 6, "level": 260, "is_boss": False, "stats": HEAD_STATS}


def hydra_knowledge():
    data = json.loads(json.dumps(KNOWLEDGE))
    data["champion_types"] += [
        champion_type(26070, "Head of Decay", [2601, 2602, 2603], affinity="Spirit"),
        champion_type(26090, "Head of Torment", [2601], affinity="Force"),
    ]
    data["skills"].update({
        "2601": skill("Jaws", effects=[effect("Damage", multiplier="0.5*ATK")]),
        "2602": skill("Tide of Hope [P]", targets=None, effects=[{
            **effect("Heal", "AllEnemies", "0.3*TRG_HP", condition="CUR_HP==0&&canUniqueApplyForTurn"), "passive": True,
            "relation": {"effect_id": None, "kinds": [], "phases": ["AfterDamageDealt"]}}]),
        "2603": skill("Feast", effects=[effect("Devour", "AllEnemies")], targets="AliveEnemiesIncludeInvisible"),
    })
    stages = [{"id": 8069001 + n, "number": n + 1, "champion_slots": 6, "has_boss": True, "modifiers": [],
               "enemies": [head(26070, "Head of Decay"), head(26090, "Head of Torment")]} for n in range(4)]
    data["regions"].append({"id": 806, "code": "AllianceHydraSeason6", "name": "HydraSeason6", "area": "Hydra",
                            "difficulties": {"None": stages}})
    return data


@pytest.fixture
def knowledge(tmp_path):
    (tmp_path / "data" / "knowledge").mkdir(parents=True)
    (tmp_path / "data" / "knowledge" / "knowledge.json").write_text(json.dumps(hydra_knowledge()), encoding="utf-8")
    return Knowledge.load(tmp_path)


def team(*names):
    return [{"champion": name} for name in names]


def test_champions_hit_the_first_standing_head_in_the_focus_order(knowledge):
    poisoner = [{"champion": "Poisoner", "priority": ["A1"]}]
    result = hydra_sim.simulate_hydra(knowledge, STATE, poisoner, "Normal", focus=["Head of Torment"], runs=1, turn_limit=4)
    first = next(entry for entry in result["timeline"] if entry["who"] == "Poisoner")
    assert any("Head of Torment" in event for event in first["events"])
    assert not any("Head of Decay" in event for event in first["events"])


def test_a_decapitated_head_runs_its_death_passive_then_stays_down(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=["Head of Decay"])
    hero.hp = hero.max_hp / 2
    decay.hp = 1
    battle.turn_owner = hero
    context = battle_sim.SkillContext(hero, hero.skills[0], decay)
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [decay, torment], [])
    assert hero.hp == pytest.approx(hero.max_hp / 2 + 0.3 * hero.max_hp)
    assert not decay.alive
    assert [cut["head"] for cut in battle.decapitations] == ["Head of Decay"]
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is torment


def test_heads_leave_out_feast_and_say_so(knowledge):
    result = hydra_sim.simulate_hydra(knowledge, STATE, team("Poisoner", "Medic", "Tank"), "Nightmare", runs=1, turn_limit=6)
    assert any(entry["skill"].endswith("Feast") for entry in result["timeline"]) is False
    assert any(item.startswith("Feast") for item in result["not_simulated"]["Head of Decay"])
    assert result["encounter"] == "Hydra Season6 Nightmare"
    assert hydra_sim.HydraSimulator(knowledge, STATE).turn_limit() == (hydra_sim.ASSUMED_TURN_LIMIT, True)


def test_hydra_takes_six_champions_and_checks_the_focus_names(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    with pytest.raises(battle_sim.BattleError, match="at most 6"):
        sim.team_fighters(team(*["Poisoner"] * 7), max_size=hydra_sim.HYDRA_TEAM_SIZE)
    with pytest.raises(battle_sim.BattleError, match="No head called Head of Wrath"):
        hydra_sim.simulate_hydra(knowledge, STATE, team("Poisoner"), focus=["Head of Wrath"], runs=1)
    with pytest.raises(battle_sim.BattleError, match="Unknown Hydra difficulty"):
        hydra_sim.simulate_hydra(knowledge, STATE, team("Poisoner"), "UltraNightmare", runs=1)


def test_the_turn_limit_comes_from_the_knowledge_file_when_it_has_one(knowledge):
    knowledge.raw["battle"]["turn_limits"] = {"Default": 500, "Hydra": 7}
    result = hydra_sim.simulate_hydra(knowledge, STATE, team("Tank"), runs=1)
    assert result["turn_limit"] == 7
    assert result["turns"]["max"] <= 7
    assert not any("turn limit assumed" in note for note in result["assumed"])


def test_a_file_without_damage_settings_says_to_refresh(knowledge):
    result = hydra_sim.simulate_hydra(knowledge, STATE, team("Tank"), runs=1, turn_limit=3)
    assert any("damage settings" in note and "refresh_knowledge" in note for note in result["assumed"])


def with_necks(knowledge, grow_self):
    knowledge.raw["skills"]["2604"] = skill("Shed Head [P]", targets=None, effects=[{
        **effect("Transformation", "Owner", condition="TRG_CUR_HP==0&&ownerIsRelatedEffectTarget"), "passive": True,
        "params": {"TransformationParams.VariantId": "7"},
        "relation": {"effect_id": None, "kinds": [], "phases": ["AfterDamageDealt"]}}])
    knowledge.raw["skills"]["2605"] = skill("Grow Head", 2, [{
        **effect("GrowHydraHead", "Owner"), "params": {"GrowHydraHeadParams.GrowSelfProbability": str(grow_self)}}],
        targets="Producer")
    for type_ in knowledge.raw["champion_types"]:
        if type_["type_id"] in (26070, 26090):
            type_["skill_ids"].append(2604)
    knowledge.raw["hero_variants"] = [{"id": 7, "type": "HydraNeck", "base_stats": None,
                                       "stats_multiplier": {"Health": 0.5}, "skill_ids": [2605]}]


def test_a_decapitated_head_becomes_a_neck_that_regrows_a_head(knowledge):
    with_necks(knowledge, grow_self=1)
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=[])
    decay.hp = 1
    context = battle_sim.SkillContext(hero, hero.skills[0], decay)
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [decay, torment], [])
    neck = battle.fighters[-1]
    assert neck.name == "Head of Decay neck" and neck.alive
    assert decay.counts_as_boss and neck.counts_as_boss  # the neck counts as a boss exactly when its head does
    decay.counts_as_boss = False
    assert not sim.neck_fighter(decay, sim.variants[7]).counts_as_boss
    assert neck.max_hp == pytest.approx(decay.max_hp * 0.5)
    neck_context = battle_sim.SkillContext(neck, neck.skills[0], neck)
    battle.apply_effect(neck.skills[0].effects[0], neck_context, [neck], [hero], notes := [])
    regrown = battle.fighters[-1]
    assert (regrown.name, regrown.alive, regrown.hp) == ("Head of Decay", True, regrown.max_hp)
    assert not neck.alive
    assert notes == ["Head of Decay neck grows Head of Decay"]


def test_a_neck_regrows_only_a_head_that_is_not_standing(knowledge):
    with_necks(knowledge, grow_self=0)
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=[])
    neck = sim.neck_fighter(decay, sim.variants[7])
    decay.alive = False
    battle.fighters.append(neck)
    # Torment stands, so Decay is the only head the neck can grow, whatever GrowSelfProbability says.
    assert battle.grow_head(neck, neck.skills[0].effects[0]).name == "Head of Decay"


def with_devour(knowledge, linked=None):
    """Decay gets Ravening (a Hunger counter of 3, one lower on its turns) and a Feast whose Devour has its digestion
    formulas: 1000 damage absorbed, 2 turns."""
    knowledge.raw["skills"]["2606"] = skill("Ravening [P]", targets=None, effects=[
        {**effect("PlaceHungerCounter", "Owner", "3", condition="EnemyTeamAppliedEffectsTotalCountOfKind(HungerCounter_KindId)==0"),
         "id": 2600061, "passive": True, "params": {"PlaceHungerCounterParams.IterationsBetweenDevouring": "1"},
         "relation": {"effect_id": None, "kinds": [], "phases": ["BeforeTurnStarted"]}},
        {**effect("SetHungerCounter", "AllEnemies", "GetHungerCounterValueOnHero(heroIdWithHungerCounter)-1",
                  condition="isOwnersTurn"), "id": 2600062, "passive": True,
         "relation": {"effect_id": None, "kinds": [], "phases": ["AfterTurnStarted"]}},
    ])
    knowledge.raw["skills"]["2603"]["effects"] = [{
        **effect("Devour", "AllEnemies", condition="!OwnerHasEffectOfKind(Digestion_KindId)&&ownersLevel==260"),
        "id": 2600075, "params": {"DevourParams.DigestionStrengthFormula": "1000",
                                  "DevourParams.DigestionLifetimeFormula": "2"}}]
    decay = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 26070)
    decay["skill_ids"].append(2606)
    if linked is not None:
        knowledge.raw.setdefault("status_effects", {})["Devoured"] = {"id": 690, "effect": {
            "kind": "Devoured", "params": {"StatusEffectParams.UnapplyWhenProducerDied": linked}}}


def devour_battle(knowledge, linked=None):
    with_devour(knowledge, linked)
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    fighters = sim.fresh_copy(sim.team_fighters(team("Poisoner", "Medic", "Tank")) + heads)
    battle = hydra_sim.HydraBattle(sim, fighters, 1, record=False, focus=[])
    return sim, battle, fighters


def swallow(battle, decay, victim):
    battle.hunger_counter(victim).value = 0
    feast = battle.choose_skill(decay)
    assert feast.name == "Feast" and battle.feast_target is victim
    battle.use_skill(decay, feast, notes := [])
    return notes


def test_the_first_hunger_counter_goes_to_the_most_crit_damage_and_counts_down_on_the_heads_turn(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    medic.stats["critical_damage"] = 2.5
    battle.turn_owner = decay
    battle.fire(decay, battle_sim.TURN_START_PHASES, [])
    assert battle.hunger_counter(medic).value == 2  # placed at 3, then one lower on Decay's own turn
    assert battle.hunger_counter(medic).special and medic.count_of(False) == 0
    used = battle_sim.Resolver(battle, torment, None, None).call("EffectUsedByAllyTeamCountWholeBattleWithId", [2600061.0])
    assert used == 1  # counted for the heads' whole team, whichever head placed it
    battle.turn_owner = torment
    battle.fire(decay, battle_sim.TURN_START_PHASES, [])
    assert battle.hunger_counter(medic).value == 2  # not Decay's turn, and Medic already has the counter
    assert sum(1 for f in (poisoner, medic, tank) if battle.hunger_counter(f)) == 1
    assert battle.choose_skill(decay).name != "Feast"


def test_feast_swallows_the_champion_at_0_and_digestion_absorbs_damage_until_it_spits_it_out(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    medic.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    medic.statuses.append(battle_sim.Status("IncreaseAttack25", 2, medic, True))
    swallow(battle, decay, medic)
    assert not medic.alive and medic.statuses == [] and battle.held(medic)
    assert battle.digesting(decay) and battle.choose_skill(decay).name != "Feast"
    dealt = battle.receive(decay, poisoner, 1500)
    assert dealt == pytest.approx(500) and battle.absorbed == pytest.approx(1000)
    assert medic.alive and not battle.digesting(decay) and battle.spat_out == {"Medic": 0}
    assert battle.devours[0]["outcome"] == "spat out"


def test_digestion_running_out_kills_the_champion_for_good(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    battle.end_turn(decay)  # placed this turn on itself: doesn't count down yet
    battle.end_turn(decay)
    assert battle.digesting(decay)
    battle.end_turn(decay)
    assert not tank.alive and battle.devours[0]["outcome"] == "digested"
    assert [d["champion"] for d in battle.deaths] == ["Tank"]
    revive = effect("Revive", "AllDeadAllies", "0.5")
    context = battle_sim.SkillContext(medic, medic.skills[0], None)
    assert battle.effect_targets(revive, context, [poisoner, medic, tank], [decay, torment]) == []


def test_a_head_that_dies_frees_its_champion_unless_devoured_isnt_linked(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    poisoner.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, poisoner)
    battle.die(decay, medic)
    assert poisoner.alive and battle.devours[0]["outcome"] == "freed" and sim.release_assumed


def test_an_unlinked_devoured_status_keeps_the_champion_inside(tmp_path):
    (tmp_path / "data" / "knowledge").mkdir(parents=True)
    (tmp_path / "data" / "knowledge" / "knowledge.json").write_text(json.dumps(hydra_knowledge()), encoding="utf-8")
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(Knowledge.load(tmp_path), linked="false")
    poisoner.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, poisoner)
    battle.die(decay, medic)
    assert not poisoner.alive and battle.held(poisoner) and not sim.release_on_head_death


def test_later_hunger_counters_skip_the_champion_spat_out_last(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    place = next(p for p in decay.passives if p["kind"] == "PlaceHungerCounter")
    battle.spat_out = {"Poisoner": 3, "Medic": 9}
    picks = {battle.hunger_victim(place, first=False).name for _ in range(40)}
    assert picks == {"Poisoner", "Tank"}
    poisoner.alive = tank.alive = False
    assert battle.hunger_victim(place, first=False) is medic  # nobody else left: the one spat out goes back in


def test_a_revive_passes_over_a_digested_champion_and_waits_while_only_digested_ones_are_dead(knowledge):
    knowledge.raw["skills"]["22"] = glorious_return(count=2)
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    for _ in range(3):
        battle.end_turn(decay)
    assert not tank.alive and battle.held(tank)
    revive = medic.skills[1]
    assert not battle.worth_using(medic, revive)  # the only dead champion is digested
    poisoner.alive, poisoner.hp = False, 0.0
    assert battle.worth_using(medic, revive)
    one = {**revive.effects[0], "count": 1}
    context = battle_sim.SkillContext(medic, revive, None)
    for seed in range(20):
        battle.rng.seed(seed)
        assert battle.effect_targets(one, context, [poisoner, medic, tank], [decay, torment]) == [poisoner]
        assert battle.effect_targets(revive.effects[0], context, [poisoner, medic, tank], [decay, torment]) == [poisoner]


def test_a_revive_of_a_chosen_dead_ally_passes_over_a_digested_one_in_an_earlier_slot(knowledge):
    knowledge.raw["skills"]["22"] = skill("Raise", 3, [effect("Revive", "Target", "0.5*TRG_HP")], targets="DeadAllies")
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    poisoner.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, poisoner)
    for _ in range(3):
        battle.end_turn(decay)
    assert battle.held(poisoner) and not poisoner.alive
    tank.alive, tank.hp = False, 0.0
    battle.use_skill(medic, medic.skills[1], notes := [])
    assert tank.alive and not poisoner.alive
    assert [note for note in notes if note.startswith("revives")] == ["revives Tank"]


def test_a_hydra_battle_with_devour_reports_swallows(knowledge):
    with_devour(knowledge)
    result = hydra_sim.simulate_hydra(knowledge, STATE, team("Tank"), "Normal", runs=3, turn_limit=60)
    assert result["devours"]["per_battle"] > 0
    assert not any(item.startswith("Feast") for item in result["not_simulated"].get("Head of Decay", []))
    assert any("Hunger counter" in note for note in result["assumed"])


def heads_and_battle(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    fighters = sim.fresh_copy(sim.team_fighters(team("Tank")) + heads)
    return fighters, hydra_sim.HydraBattle(sim, fighters, 1, record=False, focus=[])


def test_each_head_runs_its_own_brain_by_type_id(knowledge):
    fighters, _ = heads_and_battle(knowledge)
    brains = {f.name: hydra_sim.head_brain(f) for f in fighters}
    assert brains == {"Tank": None, "Head of Decay": "Heal", "Head of Torment": "Ghost"}


def test_mischief_steals_only_with_a_buff_other_than_share_damage(knowledge):
    fighters, _ = heads_and_battle(knowledge)
    head = fighters[1]
    assert not hydra_sim.HydraBattle.thief_may_steal(head)
    head.statuses.append(battle_sim.Status("ShareDamage25", 2, head, True))
    assert not hydra_sim.HydraBattle.thief_may_steal(head)
    head.statuses.append(battle_sim.Status("IncreaseAttack25", 2, head, True))
    assert hydra_sim.HydraBattle.thief_may_steal(head)


def test_decays_third_skill_goes_to_the_most_injured_head(knowledge):
    fighters, battle = heads_and_battle(knowledge)
    champion, decay, torment = fighters
    decay.hp = decay.max_hp * 0.9
    torment.hp = torment.max_hp * 0.4
    ward = battle_sim.Skill("A3", "Rotten Ward", 2604, 5, 0, "AliveAllies", [effect("ApplyBuff", "Target")])
    assert battle.pick_target(decay, ward, [decay, torment], [champion]) is torment


def with_wrath(knowledge):
    """Torment gets Wrath's Spite Lash (the game data's effects) and Death Throes, and the HydraHitCounter and BloodRage
    status types."""
    after_set = {"effect_id": 2624056, "kinds": [], "phases": ["AfterEffectProcessed"]}
    knowledge.raw["skills"]["2607"] = skill("Spite Lash [P]", targets=None, effects=[
        {**effect("ApplyCounter", "Owner", statuses=[("HydraHitCounter", -1)]), "id": 2624051, "passive": True,
         "relation": {"effect_id": None, "kinds": [], "phases": ["RoundStarted"]}},
        {**effect("ApplyBuff", "Owner", statuses=[("BloodRage", 1)]), "id": 2624052, "passive": True, "relation": after_set},
        {**effect("Damage", "AllEnemies", "3*ATK"), "id": 2624055, "passive": True, "relation": after_set},
        {**effect("SetHydraHitCounter", "Producer", "hydraHitCounterStackCount-15",
                  condition="hydraHitCounterStackCount>=15"), "id": 2624056, "passive": True,
         "relation": {"effect_id": None, "kinds": ["AoEContinuousDamage", "Damage"], "phases": ["AfterEffectProcessed"]}},
    ])
    knowledge.raw["skills"]["2608"] = skill("Death Throes [P]", targets=None, effects=[
        {**effect("Damage", "AllAllies", "5*ATK",
                  condition="CUR_HP==0&&!OwnerHasEffectOfKind(StatusChangeDamageMultiplier_KindId)&&canUniqueApplyForTurn"),
         "exclude": "Producer", "id": 2624041, "passive": True,
         "relation": {"effect_id": None, "kinds": [], "phases": ["AfterDamageDealt"]}},
    ])
    torment = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 26090)
    torment["skill_ids"] += [2607, 2608]
    statuses = knowledge.raw.setdefault("status_effects", {})
    statuses["BloodRage"] = {"id": 650, "effect": {"kind": "StatusChangeDamageMultiplier", "multiplier": "4",
                                                   "condition": "isOwnerProduceRelatedEffect", "target": "Owner",
                                                   "relation": {"kinds": ["Damage"], "phases": ["BeforeDamageCalculated"]}}}


def wrath_battle(knowledge):
    with_wrath(knowledge)
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    fighters = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, fighters, 1, record=False, focus=["Head of Torment"])
    for fighter in fighters:
        battle.fire(fighter, battle_sim.BATTLE_START_PHASES, [])
    return battle, fighters


def jab(battle, hero, head):
    battle.turn_owner = hero
    battle.unique_applied.clear()
    context = battle_sim.SkillContext(hero, hero.skills[0], head)
    battle.apply_effect(hero.skills[0].effects[0], context, [hero], [f for f in battle.fighters if f.side == "enemy"], [])


def test_wrath_counts_hits_and_takes_vengeance_at_15(knowledge):
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    counter = battle.hit_counter(torment)
    assert counter is not None and counter.value == 0
    counter.value = 13
    jab(battle, hero, torment)
    assert counter.value == 14 and not battle.vengeances
    before = hero.hp
    jab(battle, hero, torment)
    assert counter.value == 0
    assert [v["head"] for v in battle.vengeances] == ["Head of Torment"]
    assert torment.has("BloodRage") and hero.hp < before
    # A buff its passive placed during the champion's turn lasts through the head's next turn.
    assert not next(s for s in torment.statuses if s.name == "BloodRage").fresh
    jab(battle, hero, torment)
    assert counter.value == 0  # hits under Vengeance don't count


def test_damage_over_time_doesnt_count_as_a_hit(knowledge):
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    battle.receive_fixed(torment, hero, 100, related_status="ContinuousDamage5p", scales_by_hp=False)
    assert battle.hit_counter(torment).value == 0


def test_reflected_damage_doesnt_count_as_a_hit(knowledge):
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    reflect = {**effect("PassiveReflectDamage", "RelationTarget", "DMG_MUL*0.3"), "id": 77, "passive": True,
               "damage_params": {"hit_type": "normal", "is_fixed": True, "does_not_count_as_hit": True}}
    context = battle_sim.SkillContext(hero, battle_sim.Skill("P", "Reflector", 0, 0, 0, None, [reflect]), torment,
                                      passive=True, owner_produces=False, hit_value=1000.0)
    before = torment.hp
    battle.reflect(reflect, context, [torment], None, [hero], [decay, torment], [])
    assert before - torment.hp == pytest.approx(300)
    assert battle.hit_counter(torment).value == 0


def test_death_throes_hits_the_other_heads_and_not_the_score(knowledge):
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    torment.hp = 1
    jab(battle, hero, torment)
    battle.settle_deaths()
    assert not torment.alive
    assert decay.hp < decay.max_hp
    assert battle.taken.get("Head of Decay", 0) == 0


def test_mischief_sends_single_target_attacks_to_another_head(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=["Head of Torment"])
    torment.passives.append({**effect("ChangeSkillTarget", "RandomAlly", chance=1.0), "exclude": "Producer",
                             "passive": True, "relation": {"effect_id": None, "kinds": [], "phases": ["BeforeSkillProcessed"]}})
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is decay
    assert battle.redirects == 1
    torment.statuses.append(battle_sim.Status("Mark", 2, hero, False))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is torment
    aoe = battle_sim.Skill("A2", "Sweep", 99, 3, 0, "AliveEnemies", [effect("Damage", "AllEnemies", "1*ATK")])
    torment.statuses.clear()
    assert battle.pick_target(hero, aoe, [hero], [decay, torment]) is torment


def auto_battle(knowledge):
    """A Spirit champion (strong against Torment, Force) with no focus: Decay (Spirit) stands first."""
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    hero.affinity = "Spirit"
    return hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=[]), hero, decay, torment


def test_with_no_focus_a_single_target_attack_goes_to_the_head_the_clever_brain_scores_best(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    jab = hero.skills[0]
    assert battle.pick_target(hero, jab, [hero], [decay, torment]) is torment
    # Mischief's redirect still applies to the auto pick.
    torment.passives.append({**effect("ChangeSkillTarget", "RandomAlly", chance=1.0), "exclude": "Producer",
                             "passive": True, "relation": {"effect_id": None, "kinds": [], "phases": ["BeforeSkillProcessed"]}})
    assert battle.pick_target(hero, jab, [hero], [decay, torment]) is decay
    assert battle.redirects == 1


def test_with_no_focus_a_single_target_attack_goes_to_the_head_digesting_a_champion(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    decay.statuses.append(battle_sim.Status("Digestion", 3, decay, False, 1000.0, special=True))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is decay


def test_with_no_focus_an_aoe_skill_names_the_first_standing_head(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    aoe = battle_sim.Skill("A2", "Sweep", 99, 3, 0, "AliveEnemies", [effect("Damage", "AllEnemies", "1*ATK")])
    assert battle.pick_target(hero, aoe, [hero], [decay, torment]) is decay


def test_with_no_focus_a_single_target_skill_without_damage_names_the_first_standing_head(knowledge):
    # Clever would pick at random for a skill without damage; on auto it names the first standing head every time.
    hex_ = battle_sim.Skill("A2", "Hex", 98, 3, 0, "AliveEnemies",
                            [effect("ApplyDebuff", "Target", statuses=[("DecreaseDefence60", 2)])])
    for seed in range(1, 9):
        battle, hero, decay, torment = auto_battle(knowledge)
        battle.rng.seed(seed)
        assert battle.pick_target(hero, hex_, [hero], [decay, torment]) is decay
        decay.alive = False
        assert battle.pick_target(hero, hex_, [hero], [decay, torment]) is torment


def test_a_provoked_champion_hits_its_provoker_over_the_auto_pick(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    hero.statuses.append(battle_sim.Status("Provoke", 1, decay, False))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is decay  # over the Clever pick
    hero.statuses = [battle_sim.Status("Provoke", 1, torment, False)]
    decay.statuses.append(battle_sim.Status("Digestion", 3, decay, False, 1000.0, special=True))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is torment  # over the digesting head


def test_with_no_focus_a_dead_digesting_head_is_passed_over_for_the_clever_pick(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    hero.affinity = "Magic"  # strong against Decay: Clever would take it if it stood
    decay.statuses.append(battle_sim.Status("Digestion", 3, decay, False, 1000.0, special=True))
    decay.alive = False
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is torment


def test_with_no_focus_the_clever_brain_picks_among_several_digesting_heads(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    for head in (decay, torment):
        head.statuses.append(battle_sim.Status("Digestion", 3, head, False, 1000.0, special=True))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is torment


def test_with_no_focus_a_neck_is_a_head_like_any_other(knowledge):
    # Necks can be chosen: a recorded fight's champions on auto hit a neck with single-target skills.
    with_necks(knowledge, grow_self=1)
    battle, hero, decay, torment = auto_battle(knowledge)
    neck = battle.sim.neck_fighter(torment, battle.sim.variants[7])
    torment.alive = False
    battle.fighters.append(neck)
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment, neck]) is neck


def test_a_focus_head_overrides_the_auto_pick(knowledge):
    battle, hero, decay, torment = auto_battle(knowledge)
    battle.focus = ["head of decay"]
    torment.statuses.append(battle_sim.Status("Digestion", 3, torment, False, 1000.0, special=True))
    assert battle.pick_target(hero, hero.skills[0], [hero], [decay, torment]) is decay


def test_a_head_does_not_choose_a_hidden_champion(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    tank, poisoner, decay, torment = sim.fresh_copy(sim.team_fighters(team("Tank", "Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [tank, poisoner, decay, torment], 1, record=False, focus=[])
    battle.potential_damage = lambda actor, s, target: 100.0
    for f in (tank, poisoner):
        f.stats["health"] = f.hp = 1000.0
        f.affinity = None
    jaws = battle_sim.Skill("A1", "Jaws", 2601, 0, 0, "AliveEnemies", [effect("Damage", "Target", "0.5*ATK")])
    # The Clever brain would take the debuffed Poisoner; under Perfect Veil it takes the Tank instead.
    poisoner.statuses.append(battle_sim.Status("DecreaseDefence60", 2, tank, False))
    assert battle.pick_target(torment, jaws, [decay, torment], [tank, poisoner]) is poisoner
    poisoner.statuses.append(battle_sim.Status("Invisible2", 2, poisoner, True))
    assert battle.pick_target(torment, jaws, [decay, torment], [tank, poisoner]) is tank
    # A skill that names hidden enemies as fair targets still takes the Poisoner.
    seeing = battle_sim.Skill("A1", "Jaws", 2601, 0, 0, "AliveEnemiesIncludeInvisible", jaws.effects)
    assert battle.pick_target(torment, seeing, [decay, torment], [tank, poisoner]) is poisoner
    # With every champion hidden, the head chooses among all of them.
    tank.statuses.append(battle_sim.Status("Invisible2", 2, tank, True))
    assert battle.pick_target(torment, jaws, [decay, torment], [tank, poisoner]) is poisoner


def test_hydra_counts_the_hydra_area_bonus(knowledge):
    knowledge.raw["area_bonuses"] = {"Hydra": {"Speed": [{"value": 2 * n, "absolute": True} for n in range(1, 11)]}}
    state = {**STATE, "area_bonuses": {"Hydra": {"Speed": 10}, "AllianceBoss": {"Speed": 1}}}
    sim = hydra_sim.HydraSimulator(knowledge, state)
    assert sim.team_fighters(team("Poisoner"), max_size=6)[0].stats["speed"] == pytest.approx(200 + 20)


def test_heads_from_an_older_knowledge_file_say_their_own_stat_changes_are_missing(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    sim.head_fighters(sim.hydra_stage("Hard", None)["stage"])
    assert any("predates them" in item for item in sim.missing["Head of Decay"])
    stage = sim.hydra_stage("Hard", None)["stage"]
    for enemy in stage["enemies"]:
        enemy["slot_bonus"] = None
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    sim.head_fighters(stage)
    assert "Head of Decay" not in sim.missing or not any("predates them" in i for i in sim.missing["Head of Decay"])


# Warmaster's two branches, the non-boss one made 25x larger so the branch that ran shows in the damage.
WARMASTER_BOTH = skill("Warmaster", targets=None, effects=[
    {**effect("Damage", "RelationTarget", "1*TRG_HP", chance=1.0, condition="!targetIsBoss&&isOwnerProduceRelatedEffect"),
     "id": 5001611, "passive": True, "unique": True,
     "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}},
    {**effect("Damage", "RelationTarget", "0.04*TRG_HP", chance=1.0, condition="targetIsBoss&&isOwnerProduceRelatedEffect"),
     "id": 5001612, "passive": True, "unique": True,
     "relation": {"effect_id": None, "kinds": ["Damage"], "phases": ["AfterDamageDealt"]}},
])


def test_heads_count_as_the_boss_when_the_stage_flags_no_slot(knowledge):
    knowledge.raw["skills"]["500161"] = WARMASTER_BOTH
    state = json.loads(json.dumps(STATE))
    state["champions"][0]["masteries"] = ["500161"]
    sim = hydra_sim.HydraSimulator(knowledge, state)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    assert all(head.boss and not head.is_boss for head in heads)  # a boss to skills, yet its HP still runs out

    def warmaster_hit(as_boss):
        hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner"), max_size=6) + heads)
        decay.counts_as_boss = as_boss
        battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=["Head of Decay"])
        battle.turn_owner = hero
        notes = []
        battle.apply_effect(hero.skills[0].effects[0], battle_sim.SkillContext(hero, hero.skills[0], decay), [hero],
                            [decay, torment], notes)
        return [int(note.rsplit(" ", 1)[1]) for note in notes if note.startswith("Warmaster")]

    boss_hit, plain_hit = warmaster_hit(True), warmaster_hit(False)
    assert len(boss_hit) == 1 and boss_hit[0] < 0.04 * 60_000 * 2  # the 4% branch (crit and roll aside)
    assert len(plain_hit) == 1 and plain_hit[0] > 0.04 * 60_000 * 5  # same seed: only the boss flag changed


def test_a_flagged_boss_slot_leaves_the_other_heads_as_plain_enemies(knowledge):
    stage = hydra_sim.HydraSimulator(knowledge, STATE).hydra_stage("Normal", None)["stage"]
    stage["enemies"] = [dict(stage["enemies"][0], is_boss=True), dict(stage["enemies"][1])]
    heads = hydra_sim.HydraSimulator(knowledge, STATE).head_fighters(stage)
    assert [head.boss for head in heads] == [True, False]


def test_heads_on_a_stage_without_a_boss_are_plain_enemies(knowledge):
    stage = hydra_sim.HydraSimulator(knowledge, STATE).hydra_stage("Normal", None)["stage"]
    stage["has_boss"] = False
    heads = hydra_sim.HydraSimulator(knowledge, STATE).head_fighters(stage)
    assert [head.counts_as_boss for head in heads] == [False, False]


def test_relation_names_see_a_head_as_a_boss(knowledge):
    sim = hydra_sim.HydraSimulator(knowledge, STATE)
    heads = sim.head_fighters(sim.hydra_stage("Normal", None)["stage"])
    hero, decay, torment = sim.fresh_copy(sim.team_fighters(team("Poisoner")) + heads)
    battle = hydra_sim.HydraBattle(sim, [hero, decay, torment], 1, record=False, focus=[])
    assert decay.counts_as_boss and not decay.is_boss
    assert battle_sim.Resolver(battle, hero, decay, None).value("relationTargetIsBoss") == 1.0
    assert battle_sim.Resolver(battle, hero, hero, None).value("relationTargetIsBoss") == 0.0
    assert battle_sim.Resolver(battle, hero, hero, None, related_producer=decay).value("relationProducerIsBoss") == 1.0
    assert battle_sim.Resolver(battle, hero, hero, None, related_producer=hero).value("relationProducerIsBoss") == 0.0


def test_activated_poison_on_a_head_meets_the_heads_detonation_cap(knowledge):
    # A head's own cap in the game's form (Titanic Endurance): 1,000 a tick, or 1,000 per turn left when activated.
    cap = {**effect("ChangeDamageMultiplier", "Owner",
                    "-(DMG_MUL-(!relatedEffectWasDetonated*1000+relatedEffectWasDetonated*"
                    "TotalTurnLeftForEffectOfKindOnOwner(ContinuousDamage5p)*1000))",
                    condition="ownerIsRelatedEffectTarget&&relatedStatusEffectTypeId==ContinuousDamage5p&&DMG_MUL>=1000"),
           "passive": True, "relation": {"effect_id": None, "kinds": [], "phases": ["BeforeDamageCalculated"]}}
    knowledge.raw["skills"]["2604"] = skill("Endurance [P]", targets=None, effects=[cap])
    knowledge.raw["champion_types"][-2]["skill_ids"].append(2604)
    (hero, decay, torment), battle = heads_and_battle(knowledge)
    decay.statuses += [battle_sim.Status("ContinuousDamage5p", 2, hero, False),
                       battle_sim.Status("ContinuousDamage5p", 3, hero, False)]
    detonate = effect("DetonateContinuousDamage", "AllEnemies")
    catalyst = battle_sim.Skill("A3", "Catalyst", 1, 0, 0, "AliveEnemies", [detonate],
                                description="Instantly activates all [Poison] debuffs on all enemies.")
    notes = []
    battle.apply_effect(detonate, battle_sim.SkillContext(hero, catalyst, decay), [hero], [decay], notes)
    assert notes == ["poison activation 5000"]  # 5 turns left x 1,000, not 5 x 5% of 60,000
    assert decay.hp == pytest.approx(decay.max_hp - 5000) and not decay.has("ContinuousDamage5p")


def test_fire_mark_on_a_head_is_not_a_hit_for_wraths_counter(knowledge):
    from test_battle_sim import FIRE_MARK_TYPES
    knowledge.raw.setdefault("status_effects", {}).update(FIRE_MARK_TYPES)
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    torment.statuses.append(battle_sim.Status("FireMark", 2, hero, False))
    notes = []
    lash = battle_sim.Skill("A2", "Lash", 2602, 3, 0, "AliveEnemies", [effect("Damage", "Target", "1*ATK")])
    battle.use_skill(torment, lash, notes)
    assert f"FireMark {round(torment.max_hp * 0.25)} on Head of Torment" in notes
    assert battle.hit_counter(torment).value == 0


def test_digestion_absorbed_damage_scores_for_the_champion_and_the_head(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    medic.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, medic)
    battle.receive(decay, poisoner, 400)
    assert decay.hp == decay.max_hp  # all of it into Digestion
    assert poisoner.damage_dealt == pytest.approx(400)
    assert battle.taken["Head of Decay"] == pytest.approx(400) and battle.hp_taken.get("Head of Decay", 0) == 0


def test_a_head_already_at_0_hp_absorbs_nothing_with_its_digestion(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    medic.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, medic)
    decay.hp = 0.0  # waiting for its hit's passives before it is decapitated
    battle.receive(decay, poisoner, 400)
    assert next(s for s in decay.statuses if s.name == "Digestion").value == pytest.approx(1000)
    assert poisoner.damage_dealt == 0 and battle.absorbed == 0


def test_a_shield_then_a_cocoon_then_digestion_take_damage_before_hp(knowledge):
    # A recorded fight: a hit on a digesting head emptied its Shield, then went into Digestion; poison on a digesting
    # head emptied its Cocoon, then went into Digestion.
    sim, battle, (poisoner, medic, tank, decay, torment) = devour_battle(knowledge)
    medic.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, medic)  # Digestion 1000
    decay.statuses += [battle_sim.Status("Cocoon", 4, decay, True, 200.0), battle_sim.Status("Shield", 2, decay, True, 100.0)]
    battle.receive(decay, poisoner, 1250)
    assert [s.name for s in decay.statuses] == ["Digestion"] and battle.digesting(decay)
    assert next(s for s in decay.statuses if s.name == "Digestion").value == pytest.approx(50)
    assert decay.hp == decay.max_hp and not medic.alive  # still inside
    assert battle.cocooned == pytest.approx(200) and battle.absorbed == pytest.approx(950)
    assert poisoner.damage_dealt == pytest.approx(1150)  # the Shield's 100 doesn't score


def test_a_hit_its_cocoon_absorbs_still_counts_for_wrath(knowledge):
    # A recorded fight: Vengeance after 19 hits on Wrath, 10 of them taken whole by its Cocoon.
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    torment.statuses.append(battle_sim.Status("Cocoon", 4, decay, True, 1e9))
    jab(battle, hero, torment)
    assert torment.hp == torment.max_hp and battle.hit_counter(torment).value == 1
    assert battle.cocooned > 0 and battle.taken["Head of Torment"] == pytest.approx(battle.cocooned)


def test_the_score_adds_absorbed_damage_to_hp_damage(knowledge):
    with_devour(knowledge)
    result = hydra_sim.simulate_hydra(knowledge, STATE, team("Tank", "Medic"), "Normal", runs=3, turn_limit=60)
    absorbed = result["devours"]["damage_absorbed"] + result["cocoon_absorbed_per_battle"]
    assert result["devours"]["damage_absorbed"] > 0
    assert result["damage"]["mean"] == pytest.approx(result["hp_damage"] + absorbed, abs=2)
    assert sum(result["damage_by_head"].values()) == pytest.approx(result["damage"]["mean"], abs=4)
    assert sum(result["hp_damage_by_head"].values()) == pytest.approx(result["hp_damage"], abs=4)


def burn_battle(knowledge):
    """Decay (100,000 MAX HP) holds the champion's HP Burn; Torment (60,000) carries Wrath's counter."""
    battle, (hero, decay, torment) = wrath_battle(knowledge)
    decay.stats["health"] = decay.hp = 100_000.0
    decay.statuses.append(battle_sim.Status("Burn", 2, hero, False))
    return battle, hero, decay, torment


def test_an_hp_burn_tick_hits_every_living_head_for_a_share_of_its_own_max_hp(knowledge):
    # Recorded fights: each tick hit the holder and every other living fighter on its side (all 4 Hydra heads), each
    # for 3% of its own MAX HP, never of the holder's.
    battle, hero, decay, torment = burn_battle(knowledge)
    notes = []
    battle.tick_statuses(decay, notes)
    assert decay.max_hp - decay.hp == pytest.approx(3000)
    assert torment.max_hp - torment.hp == pytest.approx(1800)
    assert hero.hp == hero.max_hp  # the holder's side only
    assert notes == ["HP Burn 4800"]
    assert hero.damage_dealt == pytest.approx(4800)  # all of it the Burn's placer's
    assert battle.taken == pytest.approx({"Head of Decay": 3000, "Head of Torment": 1800})
    # Damage over time on a head beside the holder isn't a hit for Wrath's counter, and only the holder has the Burn.
    assert battle.hit_counter(torment).value == 0
    assert [s.name for s in torment.statuses if s.name == "Burn"] == []


def test_each_head_an_hp_burn_reaches_takes_it_through_its_own_reduction_and_cocoon(knowledge):
    # A recorded Hydra fight: a head beside the holder with a Cocoon had the tick's 20,000 go into the Cocoon whole.
    battle, hero, decay, torment = burn_battle(knowledge)
    battle.sim.status_factors["SimpleStoneSkin"] = {"stone_skin": 0.5, "stone_skin_hp_burn": 0.2}
    torment.statuses.append(battle_sim.Status("SimpleStoneSkin", 2, torment, True))
    battle.tick_statuses(decay, [])
    assert decay.max_hp - decay.hp == pytest.approx(3000)  # the holder has no Stone Skin
    assert torment.max_hp - torment.hp == pytest.approx(360)  # 1,800 under Torment's own Stone Skin (20% for HP Burn)
    torment.hp = torment.max_hp
    torment.statuses = [battle_sim.Status("Cocoon", 4, torment, True, 1e9)]
    battle.tick_statuses(decay, [])
    assert torment.hp == torment.max_hp and battle.cocooned == pytest.approx(1800)
    assert battle.taken["Head of Torment"] == pytest.approx(360 + 1800)


def test_an_hp_burn_tick_leaves_out_a_dead_head(knowledge):
    battle, hero, decay, torment = burn_battle(knowledge)
    torment.alive, torment.hp = False, 0.0
    # Nothing of the tick goes to it, not even through a share of damage it still carried.
    torment.statuses = [battle_sim.Status("ShareDamage50", 2, decay, True)]
    notes = []
    battle.tick_statuses(decay, notes)
    assert decay.max_hp - decay.hp == pytest.approx(3000)
    assert notes == ["HP Burn 3000"] and battle.taken == pytest.approx({"Head of Decay": 3000})


def self_reviving_tank(knowledge, effects=SELF_REVIVE):
    """The Tank gets a skill that counts the turn starts while it is dead and revives it at the fourth."""
    knowledge.raw["skills"]["32"] = skill("Unbeatable [P]", targets=None, effects=effects)
    tank = next(t for t in knowledge.raw["champion_types"] if t["type_id"] == 3)
    tank["skill_ids"] = [31, 32]
    return devour_battle(knowledge)


def test_a_swallowed_champion_isnt_dead_so_its_count_of_turns_dead_stands_still(knowledge):
    # Recorded Hydra snapshots: a swallowed champion is devoured but not dead until digestion kills it.
    sim, battle, (poisoner, medic, tank, decay, torment) = self_reviving_tank(knowledge)
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    for _ in range(5):
        battle.fire(tank, battle_sim.TURN_START_PHASES, [])
    assert not tank.alive and tank.counters.get("hero:1", 0) == 0


def test_a_digested_champion_counts_its_turns_dead_but_its_own_revive_cant_reach_it(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = self_reviving_tank(knowledge)
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    for _ in range(3):
        battle.end_turn(decay)
    assert battle.devours[0]["outcome"] == "digested"
    for _ in range(4):
        battle.fire(tank, battle_sim.TURN_START_PHASES, [])
    assert tank.counters["hero:1"] == 4 and not tank.alive


def test_a_swallowed_champions_effects_that_run_while_dead_stay_quiet(knowledge):
    # The second count's condition always holds, so only the swallowed champion not being dead keeps it still.
    sim, battle, (poisoner, medic, tank, decay, torment) = self_reviving_tank(knowledge, WHILE_DEAD_SPLIT)
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    for _ in range(3):
        battle.fire(tank, battle_sim.TURN_START_PHASES, [])
    assert tank.counters.get("hero:4", 0) == 0 and tank.counters.get("hero:3", 0) == 0


def test_a_digested_champion_with_a_revive_of_itself_on_death_stays_dead(knowledge):
    sim, battle, (poisoner, medic, tank, decay, torment) = self_reviving_tank(knowledge, [UNKILLABLE])
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    for _ in range(3):
        battle.end_turn(decay)
    assert battle.devours[0]["outcome"] == "digested"
    assert not tank.alive and [death["champion"] for death in battle.deaths] == ["Tank"]


def test_digestion_sets_off_a_revive_of_others_on_death_but_a_swallowed_owner_isnt_dead(knowledge):
    # Assumed (no recorded fight had Pyre's owner swallowed): digestion kills, so the revive goes off then; while
    # swallowed its owner hasn't died, so an ally's death leaves it quiet.
    sim, battle, (poisoner, medic, tank, decay, torment) = self_reviving_tank(knowledge, [PYRE])
    tank.statuses.append(battle_sim.Status("HungerCounter", -1, decay, False, 0.0, special=True))
    swallow(battle, decay, tank)
    battle.die(medic, torment)
    assert not medic.alive
    for _ in range(3):
        battle.end_turn(decay)
    assert battle.devours[0]["outcome"] == "digested"
    assert medic.alive and not tank.alive
