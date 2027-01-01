"""Whole-battle simulator: turn order, damage, ACC against RES, buffs and debuffs, cooldowns, and the boss's skills and
passives, played many times with a seeded random generator. Design and sources: apps/trogly/docs/BATTLE-SIM-DESIGN.md.

Turn order is the speed tune's (game code, checked in real fights). Damage, defence, hit types and resists come from
`battle_rules` (game code). Skill effects come from the game's own skill data in the knowledge file, with formulas and
conditions evaluated by `formula`. Whatever the simulator doesn't model is listed under `not_simulated` with a
coverage score per champion, so results never claim more than they check. Skill choice is code, not AI: the game's
auto-battle sense (no revive with nobody dead, no heal at full HP) plus optional per-champion presets. Stdlib only.
"""

from __future__ import annotations

import random
import re
import statistics
from dataclasses import dataclass, field
from typing import Any

import battle_rules as rules
import formula
from speed_tune import ONE, aura_applies, mul, to_raw

CLAN_BOSS_REGION = 401
CLAN_BOSS_TIERS = ["Easy", "Normal", "Hard", "Brutal", "Nightmare", "UltraNightmare"]
CLAN_BOSS_AREA = "AllianceBoss"
# The Demon Lord uses its skills by slot in the order A3, A2, A1 and repeats; both AoE skills have 3-turn cooldowns.
# The game data gives the cooldowns but no start cooldowns or order. The order was recorded every cycle on the kit
# whose A3 is Crash Through and A2 Belittle (Crushing Force A1); other Demon Lord variants are assumed to follow it.
CLAN_BOSS_PRIORITY = ["A3", "A2", "A1"]
DEFAULT_BOSS_TURN_LIMIT = 300
DEFAULT_RUNS = 10
MAX_RUNS = 500
MAX_TICKS = 2_000_000
TIMELINE_LIMIT = 400

HEAL_THRESHOLD = 0.8
STAT_KEYS = ("health", "attack", "defence", "speed", "resistance", "accuracy", "critical_chance", "critical_damage",
             "critical_heal", "ignore_defence")
# The stats a percent bonus takes as a share of the base stat (HP to ACC); the rest are fractions a percent adds to.
BASE_SCALED_STATS = STAT_KEYS[:6]
FORMULA_STATS = {"ATK": "attack", "DEF": "defence", "HP": "health", "SPD": "speed", "ACC": "accuracy", "RES": "resistance"}

# Stat buffs and debuffs: (stat, sign). The share is the number in the status name. A percent of the champion's battle
# stat, as measured for SPD (SPEED-TUNE-DESIGN.md); assumed the same for the other stats.
STAT_STATUSES = {
    "IncreaseAttack": ("attack", 1), "DecreaseAttack": ("attack", -1),
    "IncreaseDefence": ("defence", 1), "DecreaseDefence": ("defence", -1),
    "IncreaseSpeed": ("speed", 1), "DecreaseSpeed": ("speed", -1),
    "IncreaseAccuracy": ("accuracy", 1), "DecreaseAccuracy": ("accuracy", -1),
    "IncreaseResistance": ("resistance", 1), "DecreaseResistance": ("resistance", -1),
}
# Crit buffs and debuffs add or remove points: Increase C.RATE 30% is +0.30.
POINT_STATUSES = {
    "IncreaseCriticalChance": ("critical_chance", 1), "DecreaseCriticalChance": ("critical_chance", -1),
    "IncreaseCriticalDamage": ("critical_damage", 1), "DecreaseCriticalDamage": ("critical_damage", -1),
}
SKIP_TURN = {"Stun", "Freeze", "Sleep", "Fear1", "Fear2", "Petrification"}
# Fear and True Fear take their holder's turn only at their effect's chance (Battle.skips_turn).
FEAR = {"Fear1", "Fear2"}
POISON = {"ContinuousDamage5p": 0.05, "ContinuousDamage025p": 0.025}
HP_BURN_SHARE = 0.03
HEAL_OVER_TIME = {"ContinuousHeal15p": 0.15, "ContinuousHeal075p": 0.075}

# Formula names for groups of statuses: TargetHasEffectOfKind(StatusReduceDefence_KindId) and the like.
KIND_GROUPS = {
    "Stun_KindId": ("Stun",), "Freeze_KindId": ("Freeze",), "Sleep_KindId": ("Sleep",), "Provoke_KindId": ("Provoke",),
    "Fear_KindId": ("Fear1", "Fear2"), "Shield_KindId": ("Shield",), "BlockHeal_KindId": ("BlockHeal",),
    "BlockBuffs_KindId": ("BlockBuffs",), "BlockActiveSkills_KindId": ("BlockActiveSkills",), "Mark_KindId": ("Mark",),
    "Invisible_KindId": ("Invisible",), "StatusReduceDefence_KindId": ("DecreaseDefence",),
    "StatusIncreaseAttack_KindId": ("IncreaseAttack",), "StatusReduceSpeed_KindId": ("DecreaseSpeed",),
    "StatusReduceAttack_KindId": ("DecreaseAttack",), "StatusIncreaseDefence_KindId": ("IncreaseDefence",),
    "ContinuousDamage_KindId": ("ContinuousDamage",), "AoEContinuousDamage_KindId": ("Burn",), "Burn": ("Burn",),
    "ContinuousDamage5p": ("ContinuousDamage5p",), "ContinuousDamage025p": ("ContinuousDamage025p",),
    "HungerCounter_KindId": ("HungerCounter",), "Devoured_KindId": ("Devoured",), "Digestion_KindId": ("Digestion",),
    "LifeDrainOnDamage_KindId": ("LifeDrainOnDamage",), "StatusIncreaseSpeed_KindId": ("IncreaseSpeed",),
    "BlockDebuff_KindId": ("BlockDebuff",), "StoneSkin_KindId": ("SimpleStoneSkin", "ReflectiveStoneSkin"),
    # The statuses whose own effect is a StatusChangeDamageMultiplier (Wrath's Vengeance is BloodRage).
    "StatusChangeDamageMultiplier_KindId": ("BloodRage", "MinotaurIncreaseDamage"),
    "FireMark_KindId": ("FireMark",),
    "BlockDamage_KindId": ("BlockDamage",), "Unkillable_KindId": ("Unkillable",), "ReviveOnDeath_KindId": ("ReviveOnDeath",),
    "Taunt_KindId": ("Taunt",), "TimeBomb_KindId": ("TimeBomb",), "Cocoon_KindId": ("Cocoon",),
}
# Buffs that hold an amount of damage they take before HP, set when placed from the placing effect's formula (a Shield;
# the Hydra's Life Barrier is the Cocoon status, 0.2*TRG_HP of the head's MAX HP). A recorded Hydra fight shows a
# Shield emptied before Digestion and a Cocoon emptied before Digestion, never a Shield and a Cocoon on one hit: Shield
# before Cocoon is assumed. Damage a Cocoon absorbs scores as damage dealt; a Shield's doesn't (the same fight's result
# counted every Cocoon and Digestion point and no Shield point). A status placed again over one still standing keeps
# the larger amount (as a Shield does; assumed for Cocoon: the fight never placed one over another).
ABSORBING_STATUSES = ("Shield", "Cocoon")
SCORING_ABSORBERS = {"Cocoon"}
# Buffs no removal or steal takes: Life Barrier "cannot be removed or stolen" (Rotten Ward's text). Unlike special
# statuses they are still buffs (buff counts, the Mischief head's buff check).
UNREMOVABLE_STATUSES = {"Cocoon"}
# Control debuffs (relationAppliesControlEffect): Master Hexer's text lists them among those it won't extend.
CONTROL_STATUSES = {"Stun", "Freeze", "Sleep", "Provoke", "Fear1", "Fear2", "Petrification"}
# The scope prefix of an effect that applies once a turn per relation target (canUniqueApplyForRelationTargetCurrentTurn).
RELATION_TARGET_SCOPE = "relation:"
# A status's duration change as it is placed (EffectDurationModifier: Lasting Gifts, Master Hexer).
DURATION_KIND = "EffectDurationModifier"
DURATION_PHASE = "AfterStatusEffectToApplySelected"
# The phase of a status's own damage that goes off when its holder uses a skill (Fire Mark: 25% of the holder's MAX HP
# to itself, 5% to its allies, after any skill but A1).
STATUS_SKILL_DAMAGE_PHASE = "AfterSkillUsed"
STATUS_DAMAGE_TARGETS = {"OwnerAllies"}
# Effect kinds that roll their own chance: a blessing's cooldown starts only once that roll passes (SkillContext.went_off).
ROLLED_KINDS = {"Damage", "ApplyBuff", "ApplyDebuff", "IncreaseStamina", "ReduceStamina", "ExtraTurn", "DestroyStats",
                "PassiveReflectDamage", "DetonateContinuousDamage", "TransferDebuff", "ReduceCooldown",
                "IncreaseCooldown", "StealBuff", "RemoveBuff", "RemoveDebuff"}
# Debuff transfers (TransferDebuff). The effect data names only where the debuffs go; from whom and how many are only in
# the skill text ("transferring all debuffs from all allies to the target", "1 random debuff from this Champion to the
# target"). Other wordings (to this Champion, to a random enemy, from the ally with the most debuffs, "each hit") are
# reported as not simulated. Recorded Clan Boss fights (22 uses of Redemptive Fervor): every debuff left every ally,
# Masahiro included, Stun too, even when it then didn't land on the boss (immune, resisted, or the boss already at 10
# debuffs); the ones that landed kept their turns and named the transferring champion as their producer.
TRANSFER_TEXT = re.compile(r"(?<!each hit )transfer(?:s|ring)? (all debuffs|(?:an?|one|\d+) random debuffs?) from "
                           r"(this Champion|all allies) to (?:the|a) target", re.IGNORECASE)
TRANSFER_DESTINATIONS = {"Target", "RelationTarget"}
# Cooldown changes. Which skills they change is only in the text: one at random ("a random Skill", "one of the target's
# Skills at random", "1 random Skill of each ally"), a skill the text names ("the cooldown of this Champion's Holy Sword
# skill"), otherwise every skill but the A1 (also a set skill, whose knowledge entry has no text).
COOLDOWN_KINDS = {"ReduceCooldown", "IncreaseCooldown"}
ONE_SKILL_TEXT = re.compile(r"\b(?:a|1|one) random (?:active )?skill\b|\b(?:one|1) of\b[^.]*?\bskills?\b"
                            r"|\ba random ally\S* (?:active )?skill\b", re.IGNORECASE)
# A sentence that changes a cooldown (not one that only mentions one: "if a skill's cooldown was reset").
COOLDOWN_CHANGE_TEXT = re.compile(r"\b(?:decreas|increas|reset|reduc)\w* the cooldowns? (?:of|on)\b", re.IGNORECASE)
# "Decreases the cooldown of this Skill by 1 turn", "resets the cooldown of this skill": the skill being used.
THIS_SKILL_TEXT = re.compile(r"\b(?:decreas|increas|reset|reduc)\w* the cooldowns? (?:of|on) this skill\b", re.IGNORECASE)
# "decreasing the cooldown of that skill" (Phasing: an ally's skill in use): not simulated.
THAT_SKILL_TEXT = re.compile(r"\bthat skill\b", re.IGNORECASE)
# Skill sets whose text mixes wordings (Unfair Fight: one of the target's Skills, or all of them instead), or names one
# champion while the effect reaches all (Psychic Overload: the ally with the highest Turn Meter), are reported.
# A transfer tied to a hit at this phase ("Before attacking, ... transferring"): it happens before that hit (recorded:
# Redemptive Fervor's transfer came before its damage every time it landed).
BEFORE_HIT_PHASE = "BeforeEffectProcessed"
# Counterattacks. A passive one (Full Synchronization's 35%, the Retribution mastery, the Counterattack sets) rolls on
# each hit its condition accepts; the Counterattack buff's own effect (StatusCounterattack) counters every hit from an
# enemy's skill. Its holder then uses its A1 on the attacker once that enemy's skill is over. Recorded Clan Boss fights
# (574 counterattacks in 177 logged battles): always the default skill, never twice by one champion in one turn.
COUNTER_KIND = "PassiveCounterattack"
STATUS_COUNTER_KIND = "StatusCounterattack"
# The Counterattack buff's own effect names AfterEffectAppliedOnTarget for the Damage kind: the hit has landed on its
# holder. Read as one more hit phase for it alone (assumed: no recorded fight had the buff).
STATUS_COUNTER_PHASES = ["AfterDamageDealt"]
# A formula's code for the source of a skill (relatedSkillSource == Hero_Skill): a champion's or boss's own skill.
HERO_SKILL_SOURCE = "Hero_Skill"

# The shared Clever brain's damage-skill rules (Brains..cctor 0x182E1ADE0): score added when the target has the status.
CLEVER_TARGET_HAS = {
    "DecreaseDefence30": 15.0, "DecreaseDefence60": 30.0, "IncreaseDamageTaken15": 15.0, "IncreaseDamageTaken25": 30.0,
    "BlockHeal50p": 10.0, "BlockHeal100p": 20.0, "IncreaseDefence30": -15.0, "IncreaseDefence60": -30.0,
    "ReflectDamage15": -10.0, "ReflectDamage30": -20.0, "BlockDamage": -30.0,
}
CLEVER_ELEMENT = 40.0
CLEVER_DECISIVE_BLOW = 150.0
CLEVER_WASTED_HIT = -250.0
CLEVER_LOW_HP_FROM = 80.0

# Immunities the game describes in a boss's passive text ("Immune to [Stun], [Freeze] ..."), as status prefixes.
IMMUNITY_WORDS = {
    "[Stun]": ("Stun",), "[Freeze]": ("Freeze",), "[Sleep]": ("Sleep",), "[Decrease SPD]": ("DecreaseSpeed",),
    "[Provoke]": ("Provoke",), "[Fear]": ("Fear",), "[True Fear]": ("Fear",), "[Petrification]": ("Petrification",),
    "[Poison]": ("ContinuousDamage",), "[Block Active Skills]": ("BlockActiveSkills",),
    "Turn Meter reduction": ("__ReduceStamina",), "MAX HP destruction": ("__DestroyHp",),
}

SUPPORTED_KINDS = {"Damage", "ApplyBuff", "ApplyDebuff", "Heal", "Revive", "IncreaseStamina", "ReduceStamina", "ExtraTurn",
                   "RemoveDebuff", "RemoveBuff", "ReduceCooldown", "IncreaseCooldown", "ChangeDamageMultiplier",
                   "PassiveBlockDebuff", "PassiveBlockEffect", "AddIgnoredEffects", "ActionForVisualization",
                   "ChangeCalculatedDamage", "PassiveReflectDamage", "DetonateContinuousDamage", "DestroyStats",
                   "SetSpecificHeroCounter", "ExcludeHitType", "ChangeDefenceModifier", "PassiveChangeStats",
                   "SetHeroCounter", "ActivateSkill", "TransferDebuff", "StealBuff", COUNTER_KIND}
# Passive effects that do something when set off (the rest change damage or block effects, handled where those happen).
# A passive debuff transfer (Sleeping Sage, Sacrificial Servant) moves debuffs to its owner: not simulated, reported.
TRIGGERED_KINDS = SUPPORTED_KINDS - {"ChangeDamageMultiplier", "PassiveBlockDebuff", "PassiveBlockEffect", "AddIgnoredEffects",
                                     "ActionForVisualization", "ChangeCalculatedDamage", "ExcludeHitType",
                                     "ChangeDefenceModifier", "TransferDebuff"}
# A change to a hit's DEF modifier (Back to the Abyss's extra 25% on bosses, Helmsmasher, Slayer): the hit itself
# applies those in this phase (defence_changes), so they are never set off on their own.
DEFENCE_CHANGE_KIND = "ChangeDefenceModifier"
DEFENCE_CHANGE_PHASE = "BeforeDamageCalculated"
# The stat a PassiveChangeStats formula changes: the base stat it reads (Caustic Blood: -0.2*TRG_B_DEF).
CHANGED_STAT = re.compile(r"(?<![A-Z_])(?:TRG_)?B_([A-Z]+)")
# The cap on a champion's own stat growth, only in the text of one of its skills ("Each hit also increases this
# Champion's ATK by 5% (stacks up to 50%)", "increases this Champion's ATK and HP by 5% while in their Base Form
# (stacks up to 100%)"): the effect data (0.05*B_ATK*HeroCounterWithId(3)) has none.
OWN_STAT_TEXT = re.compile(r"increases this Champion\S* ((?:ATK|DEF|SPD|ACC|RES|HP)(?: and (?:ATK|DEF|SPD|ACC|RES|HP))*) "
                           r"by \d+%[^.]*?stacks up to (\d+)%", re.IGNORECASE)
# A hero counter in a formula: HeroCounterWithId(3).
HERO_COUNTER = re.compile(r"HeroCounterWithId\((\d+)\)")
# Set on a fighter once a SetHeroCounter couldn't tell which counter it sets: its hero counters are then not read.
UNKNOWN_HERO_COUNTER = "hero:unknown"
# ActivateSkill: the skill it uses is only in the text ("Activates Demonbreaker skill every fifth turn", "activates the
# Crack Armor skill", "activates the [Baneful Burst] skill"), without the article, possessive or brackets.
ACTIVATE_TEXT = re.compile(r"Activates (?:(?:the|a|an|his|her|their|its) )?\[?(.+?)\]? skill", re.IGNORECASE)
# The ActivateSkill targets that mean its owner uses the skill; others (an ally's skill, a random enemy's) are reported.
ACTIVATE_OWNER_TARGETS = {"Producer", "Owner"}
# Effect targets that are the effect's own owner (a mastery's stat change on its holder).
OWN_TARGETS = {"Producer", "Owner"}
# Battle phases (BattlePhaseId) a passive's relation names, grouped by the moment the simulator sets them off.
HIT_PHASES = {"AfterDamageCalculated", "AfterFinalDamageCalculated", "BeforeDamageDealt", "AfterDamageDealt",
              "AfterHealthReduced", "HealthReduced", "AfterEffectProcessedOnTarget", "AfterEffectProcessed",
              "SetDamageChallengeProgress"}
SKILL_PHASES = {"AfterSkillUsed", "AfterAllSkillsUsed", "AfterSkillEffectsProcessed"}
TURN_START_PHASES = {"BeforeTurnStarted", "AfterTurnStarted"}
TURN_END_PHASES = {"TurnFinished", "BeforeTurnFinished"}
BATTLE_START_PHASES = {"BattleStarted", "RoundStarted", "AfterRoundStarted"}
DEATH_PHASES = {"HeroDead", "AllHeroesDeathProcessed"}
# What a death sets off before it counts: every fighter's passives on this phase get their say, and their conditions
# pick who acts (ownerIsDead: the dead owner; didProducerDieThisTurn: Pyre's dead owner, while its own death is this
# turn's). A revive of the one dying saves it: no death (Battle.die).
REVIVE_ON_DEATH_PHASES = {"PassiveReviveOnDeathProcessing"}
HANDLED_PHASES = (HIT_PHASES | SKILL_PHASES | TURN_START_PHASES | TURN_END_PHASES | BATTLE_START_PHASES | DEATH_PHASES
                  | REVIVE_ON_DEATH_PHASES)
# A skill only available with a named champion on the team ("[Only available when Sinesha is on the same team.]"). Read
# for revives on death only (passives_for): Alika's and Skullcrown's went unused at a death with the skill ready, the
# partner missing, in 2 recorded fights. A dead partner still counts (Battle.passive_active).
PARTNER_TEXT = re.compile(r"\[Only available when (.+?) (?:is|are) on the same team\.?\]", re.IGNORECASE)
# A condition that asks whether its owner is dead (the name itself, not its negation). A kit effect with one on a turn's
# start or end goes on once its owner is dead (works_while_dead, Battle.fire): Unbeatable Wukong counts the turns since
# its owner died (producerIsDead); counter resets that ask it (Odin's Wisdom) run while dead too.
OWNER_DEAD_MARK = re.compile(r"(?<![!\w])(?:producerIsDead|ownerIsDead)(?!\w)")
DEAD_OWNER_PHASES = TURN_START_PHASES | TURN_END_PHASES
# A hero counter a formula counts up (HeroCounterWithId(1)+1), not one it resets (HeroCounterWithId(1)*0).
COUNTED_UP = re.compile(r"HeroCounterWithId\((\d+)\)\s*\+")
# A revive sets off, on the champion it brings back, the passives that name a revive in their relation on this phase
# (Unbeatable Wukong's counter reset, !producerIsDead), and the passive reviver's own passives tied to the revive effect
# (Unbeatable Wukong's 100% Turn Meter, Skull Brood's 50%).
REVIVE_KINDS = {"Revive", "ReviveOnDeath"}
# The revive a ReviveOnDeath status gives its holder when it dies (Battle.die): what a revive's listeners are told.
REVIVE_ON_DEATH = {"kind": "ReviveOnDeath", "id": None, "target": "Owner", "multiplier": None, "condition": None}
REVIVED_PHASE = "AfterEffectProcessedOnTarget"
# The phases on which a passive reviver's effects tied to its revive go off (after_revive): per revived champion, or
# once after the revive (Withstand's Block Damage and Abominable Snogryn's Turn Meter and Revive On Death, all on the
# reviver itself).
TIED_REVIVE_PHASES = {REVIVED_PHASE, "AfterEffectProcessed"}
# A mastery's id is its skill's id (BattleHero.ResolveSkills builds BattleSkill(hero, masteryId, SkillSource.Mastery)).
MASTERY_IDS = range(500000, 501000)
DEAD_TARGETS = {"AllDeadAllies", "RandomDeadAlly", "RandomRevivableAlly"}
RELATION_TARGETS = {"RelationTarget", "RelationTargetDuplicates"}
AOE_TARGETS = {"AllEnemies", "AllHeroes"}
# A RandomEnemy hit count above any wave's size means "every enemy once, in random order", not repeat hits: the game
# data uses 10, 15 and 20 only on skills whose text says so (Brutal Battering, Timeslip, Fulminous Ricochet), and
# 2 to 4 on "Attacks N times at random".
EACH_ENEMY_ONCE_COUNT = 6
DAMAGE_TAKEN_KINDS = {"IncreaseDamageTaken", "ReduceDamageTaken"}
# Passive damage changes, with the phase to assume when the knowledge file names none. ChangeDamageMultiplier changes the
# hit's base value (DMG_MUL) before anything multiplies it, ChangeCalculatedDamage the calculated damage
# (CALCULATED_DMG); both add their formula to it.
DAMAGE_CHANGE_KINDS = {"ChangeDamageMultiplier": "BeforeDamageCalculated", "ChangeCalculatedDamage": "AfterDamageCalculated"}
# In the order a hit goes through them. AfterFinalDamageCalculated comes last because its passives ask whether the damage
# about to land (DEALT_DMG) is lethal, which only holds once every other change is in.
DAMAGE_PHASES = ("BeforeDamageCalculated", "AfterDamageCalculated", "AfterFinalDamageCalculated")
# Damage taken changes a status's name implies, used only when the knowledge file lacks the status's own effect type.
FALLBACK_DAMAGE_TAKEN = {"IncreaseDamageTaken": 1, "ReduceDamageTaken": -1}
ENEMY_SKILL_TARGETS = {"AliveEnemies", "AllEnemies", "AliveEnemiesIncludeInvisible"}
ALLY_SKILL_TARGETS = {"AliveAllies", "AllAllies", "AliveAlliesExceptProducer", "AllAlliesExceptProducer"}
# A hit on a champion also sets off its teammates' passives, but only those whose condition asks whether the hit's
# target is their ally (Stoneguard: relationTargetIsAlly&&!ownerIsRelatedEffectTarget); the rest speak of their owner.
BYSTANDER_MARK = re.compile(r"(?<![!\w])relationTargetIsAlly(?!\w)")  # the name itself, not its negation
# A gate on Poison activation that only the skill text carries ("Instantly activates all [Poison] debuffs on enemies
# under 4 or more debuffs"): the effect data has no condition for it.
ACTIVATION_GATE = re.compile(r"activates all \[Poison\] debuffs on [^.]*?under (\d+) or more debuffs", re.IGNORECASE)
# The status whose own effect adds to Poison damage its holder takes (Poison Sensitivity: CALCULATED_DMG*0.25).
POISON_SENSITIVITY_KIND = "IncreasePoisoning"


# A condition that asks whether the passive's owner caused the hit (the name itself, not its negation): a change the
# owner makes to damage it deals. Blastproof's "!isOwnerProduceRelatedEffect" is about damage its owner takes.
OUTGOING_MARK = re.compile(r"(?<![!\w])isOwnerProduceRelatedEffect(?!\w)")
# A cap only the skill text carries ("(stacks up to 15%)"): the counters and counts in the effect data have none.
STACK_CAP = re.compile(r"stacks up to (\d+)%", re.IGNORECASE)
# A damage change that grows with a count (TargetCounterWithId, sameRelationProducerDamageCount, DEBUFF_COUNT, ...).
COUNT_MARK = re.compile(r"Count|_COUNT")
# Sentence ends in skill text: a full stop not inside a number (0.75%), or a line break.
# Not after a lone capital letter either: "C. DMG" is one sentence, but "... DEF." ends one.
TEXT_SENTENCE = re.compile(r"(?<!\d)(?<!\b[A-Z])\.(?!\d)|[\r\n]+")
# A sentence about damage: "damage", "DMG", "C. DMG".
DAMAGE_WORD = re.compile(r"\bdamage\b|\bDMG\b", re.IGNORECASE)
# DestroyStats: the text sentence that names the stat a skill decreases and its cap ("Each hit decreases the target's
# ATK by 5% (stacks up to 25%)"); the effect data has the per-hit amount (0.05*TRG_B_ATK) but no cap.
DESTROY_TEXT = re.compile(r"decreases the (?:target|enemy)\S* (ATK|DEF|SPD|ACC|RES) by \d+%[^.]*?stacks up to (\d+)%",
                          re.IGNORECASE)
DESTROY_STAT = re.compile(r"(?<![A-Z_])TRG_B_([A-Z]+)")
# ExcludeHitType: the hit type it takes away is only in the skill text ("Bosses ... cannot land a critical hit on this
# Champion").
NO_CRIT_TEXT = re.compile(r"cannot (?:land|inflict) (?:a )?critical hits?", re.IGNORECASE)
COUNTER_NAME = re.compile(r"TargetCounterWithId\((\w+)\)")
OTHER_HIT_TEXT = re.compile(r"\b(?:weak|strong|glancing|crushing|normal) hits?\b", re.IGNORECASE)


def stack_cap(description: str | None) -> float | None:
    """The share a skill's text caps a damage change's stacking at: the one cap in a sentence about damage ("All allies
    receive 1% less damage ... (stacks up to 15%)", "Damage reduction stacks up to 6% for each enemy"). None when no
    sentence, or more than one, is about damage: a cap on MAX HP or DEF (By Fire Be Healed) isn't the damage change's.
    A sentence that starts with the cap ("... 5% for each dead ally. Stacks up to 10%.") belongs to the one before."""
    sentences: list[str] = []
    for part in TEXT_SENTENCE.split(description or ""):
        if not part.strip():
            continue  # the gap between a full stop and a line break isn't a sentence
        if sentences and part.strip().lower().startswith("stacks up to"):
            sentences[-1] += ". " + part
        else:
            sentences.append(part)
    about_damage = [s for s in sentences if STACK_CAP.search(s) and DAMAGE_WORD.search(s)]
    found = [cap for sentence in about_damage for cap in STACK_CAP.findall(sentence)]
    return int(found[0]) / 100 if len(found) == 1 else None


def text_settings(effect: dict[str, Any], skill: dict[str, Any]) -> dict[str, Any]:
    """What a passive effect needs from its skill's text: a damage change's stacking cap (stack_cap) and the hit type an
    ExcludeHitType takes away (NO_CRIT_TEXT)."""
    settings: dict[str, Any] = {}
    description = skill.get("description") or ""
    if effect.get("kind") in DAMAGE_CHANGE_KINDS and COUNT_MARK.search(effect.get("multiplier") or ""):
        cap = stack_cap(description)
        if cap is not None:
            settings["stack_cap"] = cap
        elif STACK_CAP.search(description):
            settings["stack_cap_unclear"] = True  # the text caps something, but not clearly this change: reported
    if effect.get("kind") == "ExcludeHitType" and excludes_crits_only(skill):
        settings["excluded_hit"] = rules.CRITICAL
    if effect.get("kind") == "SetSpecificHeroCounter":
        settings["skill_counters"] = skill_counters(skill.get("effects") or [])
    if effect.get("kind") == "SetHeroCounter" and not HERO_COUNTER.search(effect.get("multiplier") or ""):
        settings["hero_counters"] = hero_counters(skill.get("effects") or [])
    if effect.get("kind") == "ActivateSkill":
        named = ACTIVATE_TEXT.search(description)
        if named:
            settings["activated_skill"] = named.group(1).strip()
    if effect.get("kind") in COOLDOWN_KINDS:
        settings["cooldown_text"] = description
    if effect.get("kind") == DURATION_KIND:
        extends = duration_scope(effect, description)
        if extends is not None:
            settings["extends"] = extends
    return settings


def duration_scope(effect: dict[str, Any], description: str) -> str | None:
    """Which statuses a duration change works on, "buff" or "debuff": the effect kind its relation names (Master Hexer:
    ApplyDebuff), else the one its text speaks of (Lasting Gifts: "extend the duration of any buff"). None when neither
    says."""
    kinds = set((effect.get("relation") or {}).get("kinds") or [])
    if kinds == {"ApplyBuff"}:
        return "buff"
    if kinds == {"ApplyDebuff"}:
        return "debuff"
    if kinds:
        return None
    words = {w.lower() for w in re.findall(r"\b(buffs?|debuffs?)\b", description, re.IGNORECASE)}
    found = {w.rstrip("s") for w in words}
    return found.pop() if len(found) == 1 else None


def ungated_steal(effect: dict[str, Any]) -> bool:
    """A passive buff steal whose relation names neither an effect kind nor an effect (Totem Warden: "each time a buff is
    placed on the enemy team", one steal for each type of buff placed at once; Joyful Song at turn start): what sets it
    off or limits it is only in the skill text, so it would go off after any effect of its phase. Not simulated;
    reported."""
    relation = effect.get("relation") or {}
    return effect.get("kind") == "StealBuff" and not relation.get("kinds") and relation.get("effect_id") is None


def cooldown_sentences(text: str) -> list[str]:
    """The sentences of a skill text that speak of cooldowns."""
    return [s for s in TEXT_SENTENCE.split(text) if "cooldown" in s.lower()]


def in_calculated_stats(effect: dict[str, Any]) -> bool:
    """A mastery's or blessing's PassiveChangeStats the calculated stats already hold: a fixed number on its owner with
    no condition (Keen Strike's 0.1, Elixir of Life's 3000), not one that depends on the battle (Swarm Smiter's
    aliveEnemiesCount*4)."""
    if not (effect.get("mastery") or effect.get("blessing")) or effect.get("kind") != "PassiveChangeStats":
        return False
    if effect.get("target") not in OWN_TARGETS or effect.get("condition"):
        return False
    try:
        float(str(effect.get("multiplier")).strip())
    except ValueError:
        return False
    return True


def own_battle_bonus(effect: dict[str, Any]) -> bool:
    """A mastery's or blessing's PassiveChangeStats on its owner that depends on the battle (Swarm Smiter, Spirit Haste,
    Charged Focus): not in the calculated stats and not simulated, so reported."""
    return (bool(effect.get("mastery") or effect.get("blessing")) and effect.get("kind") == "PassiveChangeStats"
            and effect.get("target") in OWN_TARGETS and not in_calculated_stats(effect))


def hero_counters(effects: list[dict[str, Any]]) -> list[str]:
    """The hero counter ids a skill's effects name (HeroCounterWithId(1)): what a SetHeroCounter with a literal formula
    in the same skill sets (Gloomwrecker's reset, multiplier "0", next to HeroCounterWithId(1)+removedEffectsCount)."""
    return sorted({found for e in effects for text in (e.get("multiplier"), e.get("condition"))
                   for found in HERO_COUNTER.findall(text or "")})


def per_hit_destroys(skill: "Skill", damage_effect: dict[str, Any] | None, kind: str = "DestroyStats") -> list[dict[str, Any]]:
    """A skill's own effects of `kind` (DestroyStats, SetHeroCounter) tied to one of its hit effects after damage is
    dealt (`damage_effect`, or any of them when None): the game runs those after each hit, before the skill's next hit
    (Back to the Abyss: "Each hit decreases the target's ATK ... Each hit also increases this Champion's ATK")."""
    damage_ids = {e.get("id") for e in skill.effects if e.get("kind") == "Damage" and e.get("id") is not None}
    if damage_effect is not None:
        damage_ids &= {damage_effect.get("id")}
    found = []
    for effect in skill.effects:
        relation = effect.get("relation") or {}
        if (effect.get("kind") == kind and not effect.get("passive") and relation.get("effect_id") in damage_ids
                and "AfterDamageDealt" in (relation.get("phases") or [])):
            found.append(effect)
    return found


def works_while_dead(effects: list[dict[str, Any]]) -> list[bool]:
    """Which of a skill's effects go on while its owner is dead, in order: those that ask, at a turn's start or end,
    whether their owner is dead (OWNER_DEAD_MARK), and the skill's effects on those phases whose condition reads a hero
    counter one of the first counts up (Unbeatable Wukong's revive at HeroCounterWithId(1)==4, counted by
    HeroCounterWithId(1)+1 under producerIsDead). Nothing else of the skill runs: Odin's Wisdom's count on every turn
    start has no condition, so a dead Odin neither counts nor reaches its Block Damage at 9."""
    def on_turn(e: dict[str, Any]) -> bool:
        return bool(set((e.get("relation") or {}).get("phases") or []) & DEAD_OWNER_PHASES)

    asking = [on_turn(e) and bool(OWNER_DEAD_MARK.search(e.get("condition") or "")) for e in effects]
    counted = {n for e, asks in zip(effects, asking) if asks for n in COUNTED_UP.findall(e.get("multiplier") or "")}
    return [asks or (on_turn(e) and bool(counted & set(HERO_COUNTER.findall(e.get("condition") or ""))))
            for e, asks in zip(effects, asking)]


def passive_cooldown(passive: dict[str, Any]) -> tuple[int, Any]:
    """A passive's cooldown and the key it counts down under (Fighter.passive_cooldowns): a blessing skill's, or a kit's
    revive on death (passives_for: Pyre, 5 turns once booked). 0 for the rest: other kit passives' cooldowns aren't
    simulated."""
    if passive.get("blessing_cooldown"):
        return int(passive["blessing_cooldown"]), passive["blessing_skill_id"]
    return int(passive.get("skill_cooldown") or 0), passive.get("cooldown_skill_id")


def hero_id(type_id: int) -> int:
    """The game's hero id for a champion type: the type id without its last digit (Valeria: type 10905, hero 10900)."""
    return type_id - type_id % 10


def is_revive_on_death(effect: dict[str, Any]) -> bool:
    return bool(set((effect.get("relation") or {}).get("phases") or []) & REVIVE_ON_DEATH_PHASES)


def skill_counters(effects: list[dict[str, Any]]) -> list[str]:
    """The counters a skill's formulas and conditions name (TargetCounterWithId(Skill105204Turns_Counter)): what a
    reset of that skill to a bare 0, which names none, can mean."""
    names: set[str] = set()
    for effect in effects:
        for text in (effect.get("multiplier"), effect.get("condition")):
            names.update(COUNTER_NAME.findall(text or ""))
    return sorted(names)


def excludes_crits_only(skill: dict[str, Any]) -> bool:
    """Whether a skill's one ExcludeHitType takes away critical hits. The effect data doesn't say which hit type, so the
    text must name critical hits (NO_CRIT_TEXT) and no other hit type, and the skill must have only one such effect:
    Demon Slayer's two (no crits on it, no weak hits of its own) can't be told apart and are reported instead."""
    description = skill.get("description") or ""
    count = sum(1 for e in skill.get("effects") or [] if e.get("kind") == "ExcludeHitType")
    return count == 1 and bool(NO_CRIT_TEXT.search(description)) and not OTHER_HIT_TEXT.search(description)


def asks_if_ally(condition: str | None) -> bool:
    """Whether a condition asks that a hit's target is the owner's ally (BYSTANDER_MARK)."""
    return bool(BYSTANDER_MARK.search(condition or ""))


def aimed_at_hit_target(passive: dict[str, Any]) -> bool:
    """A damage change aimed at the hit's target (RelationTarget) and tied to no one effect of its own skill: it speaks
    of whoever is hit, so a teammate's copy counts for a hit on its owner's ally. For My Sins (-1% per turn, condition
    !relationProducerIsAlly only) cut every champion's damage taken in two recorded Clan Boss fights, not only its
    owner's."""
    return passive.get("target") == "RelationTarget" and (passive.get("relation") or {}).get("effect_id") is None


# Skills whose text says only one copy on a team works ("If there are multiple Champions on the team with this skill,
# only one will activate"): the first living holder by slot runs it.
ONLY_ONE_TEXT = "only one will activate"


class BattleError(Exception):
    """A problem with the request the player or Claude can fix."""


def is_passive_skill(skill: dict[str, Any]) -> bool:
    """Passives are marked [P] in their name; internal ones (Clan Boss damage caps) have no target to pick instead."""
    effects = skill.get("effects") or []
    return ("[P]" in (skill.get("name") or "") or not skill.get("targets")
            or bool(effects) and all(e.get("passive") for e in effects))


def choosable(skill: "Skill", alive_enemies: list["Fighter"]) -> list["Fighter"]:
    """The living enemies a skill can choose as its target. Veil and Perfect Veil (Invisible kind) keep their holder
    from being chosen by an AliveEnemies skill; AliveEnemiesIncludeInvisible and AllEnemies ignore them. In recorded
    Clan Boss fights the Demon Lord never chose a champion under Perfect Veil, for its single-target Stun nor as the
    named target of its AoE skills, while its AoE hits and debuffs still landed on him. With every enemy hidden, any of
    them can be chosen (assumed: no recorded fight had all hidden)."""
    if skill.targets != "AliveEnemies":
        return alive_enemies
    return [e for e in alive_enemies if not e.has("Invisible")] or alive_enemies


def status_family(name: str) -> str:
    """'DecreaseDefence60' -> 'DecreaseDefence'; 'ContinuousDamage5p' -> 'ContinuousDamage'."""
    return re.sub(r"\d+p?$", "", name)


def status_share(name: str) -> float:
    """'DecreaseDefence60' -> 0.6; 'ReduceDamageTaken15' -> 0.15."""
    match = re.search(r"(\d+)p?$", name)
    return int(match.group(1)) / 100 if match else 0.0


@dataclass
class Status:
    name: str
    turns: int
    producer: "Fighter | None"
    buff: bool
    value: float = 0.0
    fresh: bool = False  # placed this turn on its own producer: doesn't count down at the end of this turn
    special: bool = False  # neither buff nor debuff (Hunger counter, Digestion): not counted, not removed by cleanses


@dataclass
class Skill:
    label: str
    name: str
    skill_id: int
    cooldown: int
    start_cooldown: int
    targets: str | None
    effects: list[dict[str, Any]]
    damage_bonus: float = 0.0
    chance_bonus: float = 0.0
    description: str = ""

    def kinds(self) -> set[str]:
        return {effect["kind"] for effect in self.effects}


@dataclass
class Fighter:
    name: str
    side: str
    slot: int
    type_id: int
    affinity: str | None
    rarity: int
    base: dict[str, float]
    stats: dict[str, float]
    skills: list[Skill]
    passives: list[dict[str, Any]]
    is_boss: bool = False
    priority: list[str] = field(default_factory=list)
    never: set[str] = field(default_factory=set)
    delays: dict[str, int] = field(default_factory=dict)
    immune: set[str] = field(default_factory=set)
    lifesteal: float = 0.0
    hp: float = 0.0
    stamina: int = 0
    cooldowns: dict[str, int] = field(default_factory=dict)
    statuses: list[Status] = field(default_factory=list)
    turns_taken: int = 0
    alive: bool = True
    damage_dealt: float = 0.0
    hp_raw: int = 0
    level: int = 0
    # A Hydra head at 0 HP stays up until the hit's own passives have run (Tide of Hope, Shed Head read CUR_HP==0).
    dies_after_hit: bool = False
    # A boss to skill conditions (targetIsBoss) that still loses HP and dies: a Hydra head. is_boss is the Clan Boss
    # and Chimera kind, whose HP never runs out. Stats that add damage to bosses are not simulated yet.
    counts_as_boss: bool = False
    # SetSpecificHeroCounter counters on this fighter, by name (For My Sins' Skill105204Turns_Counter).
    counters: dict[str, float] = field(default_factory=dict)
    # Stat points DestroyStats has taken from this fighter so far, by stat; already off `stats`.
    destroyed: dict[str, float] = field(default_factory=dict)
    # The awakening level (ownersDoubleAscendLevel): Brimstone's chance to place Fire Mark grows with it.
    awakening: int = 0
    # Turns left before a blessing skill with a cooldown, or a kit's revive on death, can go off again, by skill id.
    passive_cooldowns: dict[int, int] = field(default_factory=dict)
    # PassiveChangeStats on this fighter, by (owner, effect id): (owner, stat, amount). The latest value replaces the last.
    stat_changes: dict[tuple[int, Any], tuple["Fighter", str, float]] = field(default_factory=dict)

    @property
    def boss(self) -> bool:
        """Whether skill conditions treat this fighter as a boss."""
        return self.is_boss or self.counts_as_boss

    @property
    def max_hp(self) -> float:
        return self.stats["health"]

    def has(self, family: str) -> bool:
        return any(status_family(s.name) == family or s.name == family for s in self.statuses)

    def count_of(self, buff: bool) -> int:
        return sum(1 for s in self.statuses if s.buff == buff and not s.special)

    def stat(self, key: str) -> float:
        """The stat now: a percent status takes its share of the stat before any DestroyStats, so the two add (Decrease
        ATK 25% on a boss already down 25% leaves 50%, not 56%). In a recorded Clan Boss fight the Demon Lord's 23 hits
        under Decrease ATK 25%, with Back to the Abyss at its 25% cap, fit adding (median 1.03 of the fight's other
        capped hits) better than multiplying (0.92).
        A PassiveChangeStats from a living owner adds its amount on top, outside what the percent statuses take their
        share of, as DestroyStats does (assumed: Caustic Blood's -20% of the Demon Lord's base DEF with Decrease DEF 60%
        on is 1520 - 912 - 304. A recorded fight doesn't settle it: against their own hits without Decrease DEF,
        Xenomorph's 16 hits under both fit this 0.96 and 60% of the lowered DEF 1.06; Ezio's 19 hits 0.91 and 0.97)."""
        value = self.stats[key]
        whole = self.stats[key] + self.destroyed.get(key, 0.0)
        for status in self.statuses:
            family = status_family(status.name)
            if family in STAT_STATUSES and STAT_STATUSES[family][0] == key:
                value += whole * status_share(status.name) * STAT_STATUSES[family][1]
            elif family in POINT_STATUSES and POINT_STATUSES[family][0] == key:
                value += status_share(status.name) * POINT_STATUSES[family][1]
        value += sum(amount for owner, stat, amount in self.stat_changes.values() if stat == key and owner.alive)
        return max(value, 0.0)

    def speed_raw(self) -> int:
        return to_raw(self.stat("speed"))


@dataclass
class Tally:
    attempted: int = 0
    landed: int = 0
    resisted: int = 0
    missed_chance: int = 0
    blocked: int = 0


class Battle:
    """One battle. Built fresh for every run from the same fighter templates."""

    def __init__(self, sim: "Simulator", fighters: list[Fighter], seed: int, record: bool):
        self.sim = sim
        self.fighters = fighters
        self.rng = random.Random(seed)
        self.record = record
        self.timeline: list[dict[str, Any]] = []
        self.ticks = 0
        self.extra_turns: list[Fighter] = []
        self.tallies: dict[str, Tally] = {}
        self.hits: dict[str, int] = {}
        self.deaths: list[dict[str, Any]] = []
        self.turn_owner: Fighter | None = None
        self.unique_applied: set[tuple[str, Any, str]] = set()  # (owner, effect id, target) applied once this turn
        self.pending_deaths: list[tuple[Fighter, Fighter | None]] = []
        self.died_this_turn: list[Fighter] = []  # didProducerDieThisTurn
        self.reflecting = False  # reflected damage is landing: not a hit (does_not_count_as_hit)
        self.effect_uses: dict[tuple[str, Any], int] = {}  # (side, effect id): times it went off this battle
        # (target, dealer) object ids: hits the target has taken from that dealer (sameRelationProducerDamageCount).
        self.hits_taken: dict[tuple[int, int], int] = {}
        # Counterattacks waiting for the enemy skill that set them off to end: (counterer, the attacker).
        self.pending_counters: list[tuple[Fighter, Fighter | None]] = []
        self.countering: Fighter | None = None  # the champion whose counterattack is being played
        self.skill_depth = 0  # skill uses under way (an activated skill runs inside the one that activated it)
        # The skill the turn's owner chose, and how its own effects change its cooldown ("Decreases the cooldown of this
        # Skill by 1 turn"): applied once its cooldown starts after the use (take_turn).
        self.turn_skill: Skill | None = None
        self.own_cooldown_shift = 0

    # Passive effect kinds only one kind of encounter acts on (the Hydra's Hunger counters, the Chimera's Trials).
    encounter_kinds: frozenset[str] = frozenset()

    # Turn loop (speed tune rules)

    def next_actor(self) -> Fighter:
        if self.extra_turns:
            return self.extra_turns.pop(0)
        to_turn = self.sim.to_turn
        while True:
            self.ticks += 1
            if self.ticks > MAX_TICKS:
                raise BattleError("Nobody reached a turn; check the speeds.")
            top, team_at_top = -1, 0
            for fighter in self.fighters:
                if not fighter.alive:
                    continue
                fighter.stamina += mul(fighter.speed_raw(), self.sim.by_tick)
                if fighter.stamina >= top:
                    team_at_top = team_at_top if fighter.stamina == top else 0
                    top = fighter.stamina
                    team_at_top += fighter.side == "team"
            if top >= to_turn:
                side = "team" if team_at_top else "enemy"
                actor = next(f for f in self.fighters if f.alive and f.stamina == top and f.side == side)
                actor.stamina = 0
                return actor

    def run(self, boss_turn_limit: int) -> dict[str, Any]:
        boss = next(f for f in self.fighters if f.is_boss)
        start_notes: list[str] = []
        for fighter in self.fighters:
            self.fire(fighter, BATTLE_START_PHASES, start_notes)
        while True:
            team_alive = [f for f in self.fighters if f.side == "team" and f.alive]
            if not team_alive or not boss.alive or boss.turns_taken >= boss_turn_limit:
                break
            actor = self.next_actor()
            self.take_turn(actor)
        team = [f for f in self.fighters if f.side == "team"]
        return {
            "damage": round(sum(f.damage_dealt for f in team)),
            "by_champion": {f.name: round(f.damage_dealt) for f in team},
            "boss_turns": boss.turns_taken,
            "team_alive": sum(f.alive for f in team),
            "reached_limit": boss.turns_taken >= boss_turn_limit,
            "deaths": self.deaths,
            "tallies": self.tallies,
            "hits": self.hits,
        }

    def take_turn(self, actor: Fighter) -> None:
        actor.turns_taken += 1
        if actor.turns_taken > 1:
            for label in actor.cooldowns:
                actor.cooldowns[label] = max(actor.cooldowns[label] - 1, 0)
            for skill_id in actor.passive_cooldowns:
                actor.passive_cooldowns[skill_id] = max(actor.passive_cooldowns[skill_id] - 1, 0)
        entry: dict[str, Any] = {"tick": self.ticks, "who": actor.name, "turn": actor.turns_taken} if self.record else {}
        notes: list[str] = []
        self.turn_owner = actor
        self.unique_applied.clear()
        self.died_this_turn.clear()
        for fighter in self.fighters:
            self.fire(fighter, TURN_START_PHASES, notes)  # the dead too: an effect may work while its owner is dead
        self.tick_statuses(actor, notes)
        if not actor.alive:
            self.log(entry, "-", notes)
            return
        if self.skips_turn(actor):
            notes.append("skips the turn (crowd control)")
            self.end_turn(actor)
            self.log(entry, "-", notes)
            return
        skill = self.choose_skill(actor)
        if skill is not None:
            self.turn_skill, self.own_cooldown_shift = skill, 0
            self.use_skill(actor, skill, notes)
            self.turn_skill = None
            if skill.cooldown:
                actor.cooldowns[skill.label] = max(skill.cooldown + self.own_cooldown_shift, 0)
        for fighter in self.fighters:
            self.fire(fighter, TURN_END_PHASES, notes)
        self.settle_deaths()
        self.end_turn(actor)
        self.log(entry, f"{skill.label} {skill.name}" if skill else "-", notes)

    def skips_turn(self, actor: Fighter) -> bool:
        """Stun, Freeze, Sleep and Petrification take the turn. Fear and True Fear take it only at their status effect's
        chance (the game data's Fear effect on FearProcessing: 50%), one roll for the turn; the turn counts either way.
        Three recorded Hydra fights: 29 of the 65 champion turns that began under Fear or True Fear (and nothing else
        that skips a turn) went by without a skill."""
        names = {s.name for s in actor.statuses}
        if any(status_family(name) in SKIP_TURN or name in SKIP_TURN for name in names - FEAR):
            return True
        fears = names & FEAR
        if not fears:
            return False
        chance = max(self.fear_chance(name) for name in fears)
        return chance >= 1 or self.rng.random() < chance

    def fear_chance(self, name: str) -> float:
        """The chance a Fear status takes its holder's turn: its effect's chance, all of it when the data has none."""
        effect = (self.sim.status_types.get(name) or {}).get("effect") or {}
        chance = effect.get("chance") if effect.get("kind") == "Fear" else None
        return 1.0 if chance is None else float(chance)

    def log(self, entry: dict[str, Any], skill: str, notes: list[str]) -> None:
        if not self.record or len(self.timeline) >= TIMELINE_LIMIT:
            return
        entry["skill"] = skill
        entry["events"] = notes
        entry["hp"] = {f.name: round(100 * f.hp / f.max_hp) for f in self.fighters}
        self.timeline.append(entry)

    def end_turn(self, actor: Fighter) -> None:
        # A status counts down at the end of its holder's turn, except one the holder placed on itself this turn.
        kept = []
        for status in actor.statuses:
            if status.fresh:
                status.fresh = False
                kept.append(status)
                continue
            if status.turns < 0:
                kept.append(status)
                continue
            status.turns -= 1
            if status.turns > 0:
                kept.append(status)
        actor.statuses = kept

    def tick_statuses(self, actor: Fighter, notes: list[str]) -> None:
        """Poison, HP Burn, and heal over time act at the start of the holder's turn. Poison hits only its holder; an HP
        Burn tick hits the holder and every other living fighter on its side (burn_tick)."""
        for status in list(actor.statuses):
            if status.name in POISON:
                amount = actor.max_hp * POISON[status.name]
                dealt = self.receive_fixed(actor, status.producer, amount, related_status=status.name, scales_by_hp=False)
                notes.append(f"poison {round(dealt)}")
            elif status_family(status.name) == "Burn":
                notes.append(f"HP Burn {round(self.burn_tick(actor, status))}")
            elif status.name in HEAL_OVER_TIME:
                healed = self.heal(actor, actor.max_hp * HEAL_OVER_TIME[status.name])
                notes.append(f"heals {round(healed)}")
            self.settle_deaths()
            if not actor.alive:
                return

    def burn_tick(self, holder: Fighter, status: "Status") -> float:
        """One HP Burn tick at the start of its holder's turn: 3% of each reached fighter's own MAX HP to the holder and
        every other living fighter on the holder's side, in the battle's fighter order, each through its own status
        reduction (the kind AoEContinuousDamage has its own Stone Skin factor in DamageReductionByStatusEffects),
        damage caps, shields and Cocoon, all credited to the Burn's placer. Only the holder carries the Burn, so what
        asks "under an HP Burn" still reads the holder alone. Recorded fights: in 529 tick moments the hits reached
        exactly the holder's living side (a Hydra fight: all 4 heads at the 20,000 cap, a Cocoon taking a head's
        20,000 whole); 240 hits on a fighter other than the holder, with a MAX HP different from the holder's, were 3%
        of the fighter's own MAX HP, none 3% of the holder's. Returns the damage dealt over all of them."""
        dealt = 0.0
        for target in [f for f in self.fighters if f.side == holder.side]:
            if not target.alive:  # the dead, those fallen earlier in this tick included
                continue
            amount = target.max_hp * HP_BURN_SHARE * self.status_reduction(target, False, "AoEContinuousDamage")
            dealt += self.receive_fixed(target, status.producer, amount, related_status=status.name, scales_by_hp=True)
        return dealt

    # Skill choice (code, not AI)

    def choose_skill(self, actor: Fighter) -> Skill | None:
        ready = [s for s in actor.skills if actor.cooldowns.get(s.label, 0) == 0]
        if actor.has("Provoke") or actor.has("BlockActiveSkills"):
            return actor.skills[0] if actor.skills else None
        order = actor.priority or default_priority(actor.skills)
        for label in order:
            skill = next((s for s in ready if s.label == label), None)
            if skill is None or label in actor.never:
                continue
            if actor.turns_taken <= actor.delays.get(label, 0):
                continue
            if not self.worth_using(actor, skill):
                continue
            return skill
        return actor.skills[0] if actor.skills else None

    def worth_using(self, actor: Fighter, skill: Skill) -> bool:
        """The auto-battle sense the simulator applies: skip a skill whose only job would do nothing right now."""
        kinds = skill.kinds() - {"ActionForVisualization"}
        allies = [f for f in self.fighters if f.side == actor.side]
        if "Revive" in kinds and (kinds <= {"Revive", "Heal", "ApplyBuff", "RemoveDebuff"} or only_reaches_the_revived(skill)):
            # A revive with nothing else to do waits: its only other kinds heal, buff or cleanse, or every other effect
            # lands only on the allies it brings back (Glorious Return's Turn Meter and Shield; only_reaches_the_revived).
            # Recorded fights, revives of that second shape: with the revive ready and no ally dead, Melga (Glorious
            # Return) used another skill on all 95 such turns and Galapo (You've Much To Learn) on all 15; with an ally
            # to revive they used it on 14 of 16. In a recorded Hydra fight Melga also kept it while the only dead ally
            # was digested.
            if not any(self.can_be_revived(f) for f in allies):
                return False
        if kinds and kinds <= {"Heal", "ApplyBuff"} and any(e["kind"] == "Heal" for e in skill.effects):
            buff_names = [s["name"] for e in skill.effects for s in e.get("statuses") or []]
            if not buff_names and all(f.hp >= f.max_hp * HEAL_THRESHOLD for f in allies if f.alive):
                return False
        if kinds and kinds <= {"RemoveDebuff"} and not any(f.count_of(False) for f in allies if f.alive):
            return False
        return True

    # Effects

    def use_skill(self, actor: Fighter, skill: Skill, notes: list[str], target: Fighter | None = None) -> None:
        """Plays one skill use; `target` is the enemy a counterattack answers. Counterattacks its hits set off follow
        once the outermost skill use is over: in recorded Clan Boss fights the counter's hit came after every effect of
        the boss's skill, its Fire Mark damage included."""
        allies = [f for f in self.fighters if f.side == actor.side]
        enemies = [f for f in self.fighters if f.side != actor.side]
        chosen = target if target is not None else self.pick_target(actor, skill, allies, enemies)
        context = SkillContext(actor=actor, skill=skill, chosen=chosen)
        self.skill_depth += 1
        for effect in before_hit_order(skill.effects):
            if effect.get("passive"):
                continue
            hit = hit_before(effect, skill.effects)
            if hit is not None:
                # Its RelationTarget is the hit's target, not yet reached: the targets that hit is about to have.
                context.relation_targets = self.effect_targets(hit, context, allies, enemies) or []
            self.apply_effect(effect, context, allies, enemies, notes)
        if actor.alive:
            self.status_damage_after_skill(actor, skill, notes)
        if actor.alive:
            self.fire(actor, SKILL_PHASES, notes, kinds=skill.kinds(), other=chosen, trigger=context)
        self.skill_depth -= 1
        if self.skill_depth == 0 and self.pending_counters:
            self.counterattacks(notes)

    def queue_counter(self, owner: Fighter, effect: dict[str, Any], targets: list[Fighter], chance: float | None,
                      context: "SkillContext") -> None:
        """A counterattack effect past its condition: rolls its chance and, if it passes, books the owner's counter on
        the attacker. Each hit rolls on its own until one passes; then that champion has its counter for this skill
        and rolls no more (recorded Clan Boss fights: Ezio countered 19 of 27 Crash Throughs, 4 hits each, and 16 of
        29 Belittles, 2 hits, against 82% and 58% for a 35% roll per hit; at most one counter per champion per turn in
        574). A once-per-skill or once-per-turn mark in its condition (canUniqueApplyForSkill) is set when the counter
        is booked, not when a roll fails, so each hit keeps its roll until then."""
        if chance is not None and self.rng.random() >= chance:
            return
        attacker = targets[0] if targets else context.chosen
        self.pending_counters.append((owner, attacker))
        condition = effect.get("condition") or ""
        for scope, name in (("turn", "canUniqueApplyForTurn"), ("skill", "canUniqueApplyForSkill")):
            if name in condition:
                self.unique_applied.add((owner.name, effect.get("id"), scope))
        if "canUniqueApplyForTargetCurrentTurn" in condition and attacker is not None:
            self.unique_applied.add((owner.name, effect.get("id"), attacker.name))

    def counter_open(self, owner: Fighter) -> bool:
        """Whether a counterattack effect of the owner's may still go off: not while a counterattack is being played (a
        counterattack sets off no counterattack, whatever the effect's condition says) and not once the owner has its
        counter booked for this skill. Checked before the effect's condition, use count and roll."""
        return self.countering is None and not any(counterer is owner for counterer, _ in self.pending_counters)

    def counterattacks(self, notes: list[str]) -> None:
        """Plays the booked counterattacks, in the order they were booked: each champion uses its A1 on its attacker.
        A counter takes no turn: turn meter, cooldowns and turn counts stay as they are; the A1's own effects and the
        passives its hits set off work as on a turn (recorded: its Decrease DEF, Warmaster, Monster Hunter's turn
        meter), except what asks for its owner's turn (isOwnersTurn: Demonbreaker's extra turn didn't come). A
        champion under a turn-skipping debuff by then doesn't counter (Ezio never countered the Demon Lord's stunning A1
        in 19 hits, where a 35% roll would have given about 7), nor does a dead one (assumed)."""
        pending, self.pending_counters = self.pending_counters, []
        for counterer, attacker in pending:
            if not counterer.alive or attacker is None or not attacker.alive:
                continue
            if any(status_family(s.name) in SKIP_TURN or s.name in SKIP_TURN for s in counterer.statuses):
                continue
            skill = next((s for s in counterer.skills if s.label == "A1"), None)
            if skill is None:
                continue
            notes.append(f"{counterer.name} counterattacks")
            self.countering = counterer
            self.use_skill(counterer, skill, notes, target=attacker)
            self.countering = None
        self.pending_counters = []

    def status_damage_after_skill(self, actor: Fighter, skill: Skill, notes: list[str]) -> None:
        """Statuses on the actor whose own effect deals fixed damage when their holder uses a skill (phase
        STATUS_SKILL_DAMAGE_PHASE): Fire Mark deals (0.2*(ownerId==targetId)+0.05)*TRG_HP to its holder and the holder's
        allies after any skill but A1 (skillIsDefault). The damage is credited to the status's placer and goes through
        the target's damage changes for the status's own kind (the Demon Lord caps FireMark at 250,000). Recorded Clan
        Boss fights: one 250,000 line, credited to Brimstone's owner, on each A2 and A3 of the boss under Fire Mark, also
        while that owner was dead (credit after death is kept). It isn't a hit (receive_not_a_hit). Once the holder
        dies, its remaining statuses do nothing more."""
        for status in list(actor.statuses):
            if not actor.alive:
                return
            own = (self.sim.status_types.get(status.name) or {}).get("effect") or {}
            phases = (own.get("relation") or {}).get("phases") or []
            if STATUS_SKILL_DAMAGE_PHASE not in phases or not own.get("damage_params") or not own.get("multiplier"):
                continue
            if own.get("target") not in STATUS_DAMAGE_TARGETS:
                self.sim.miss(actor, f"{status.name}: damage on {own.get('target')}")
                continue
            context = SkillContext(actor=actor, skill=skill, chosen=None)
            for target in [f for f in self.fighters if f.side == actor.side and f.alive]:
                resolver = Resolver(self, actor, target, context)
                try:
                    if own.get("condition") and not formula.run(own["condition"], resolver):
                        continue
                    amount = formula.run(own["multiplier"], resolver)
                except (formula.Unsupported, formula.FormulaError) as error:
                    self.sim.miss(actor, f"{status.name}: formula uses {getattr(error, 'name', None) or 'unreadable text'}")
                    break
                producer = status.producer
                if producer is not None:
                    amount = self.passive_damage(producer, target, amount, None, scales_by_hp="TRG_HP" in own["multiplier"],
                                                 related_status=status.name, kind=own["kind"])
                dealt = self.receive_not_a_hit(target, producer, amount)
                notes.append(f"{status.name} {round(dealt)} on {target.name}")
            self.settle_deaths()

    # Passives

    def fire(self, owner: Fighter, phases: set[str], notes: list[str], kinds: set[str] | None = None,
             other: Fighter | None = None, related_effect: dict[str, Any] | None = None, as_target: bool = False,
             hit: str | None = None, trigger: "SkillContext | None" = None, dealt: float | None = None,
             relation_target: Fighter | None = None, bystander: bool = False, hit_value: float | None = None) -> None:
        """Sets off the owner's passive effects whose relation names one of `phases` (and, when it lists effect kinds,
        one of `kinds`): masteries, champion passives, and boss passives alike. Effects a passive causes don't set off
        further passives, and a unique effect happens once per triggering skill. `as_target`: the owner didn't cause
        what set it off; `other` then caused it (the relation producer). `relation_target` is the hit's target, and
        `bystander` marks a hit on a teammate of the owner (only BYSTANDER_MARK passives listen). A dead owner's passives
        stay quiet, except on a death (DEATH_PHASES, REVIVE_ON_DEATH_PHASES) and, at a turn's start or end, those that
        work while their owner is dead (while_dead, works_while_dead)."""
        dead_owner = False
        if not owner.alive and not phases & (DEATH_PHASES | REVIVE_ON_DEATH_PHASES):
            if not phases & DEAD_OWNER_PHASES or not self.is_dead(owner):
                return
            if not any(passive.get("while_dead") for passive in owner.passives):
                return
            dead_owner = True
        if trigger is not None and trigger.passive:
            return
        went_off: dict[int, int] = {}
        for passive in owner.passives + self.status_counters(owner):
            if dead_owner and not passive.get("while_dead"):
                continue
            cooldown, cooldown_id = passive_cooldown(passive)
            if cooldown and owner.passive_cooldowns.get(cooldown_id, 0) > 0:
                continue
            if passive["kind"] not in TRIGGERED_KINDS and passive["kind"] not in self.encounter_kinds:
                continue
            if bystander and not asks_if_ally(passive.get("condition")):
                continue
            if not self.passive_active(owner, passive):
                continue
            relation = passive.get("relation") or {}
            if not set(relation.get("phases") or []) & phases:
                continue
            wanted = set(relation.get("kinds") or [])
            # At a turn's start nothing has been used yet: a relation there that names only the passive's own kind
            # (the Heal set's Heal on BeforeTurnStarted) goes off as one naming none. In a recorded Clan Boss fight the
            # Heal set healed its owner by 3% of MAX HP 37 times over his 36 turns.
            own_kind_at_start = bool(phases & TURN_START_PHASES) and wanted == {passive["kind"]}
            if wanted and not wanted & (kinds or set()) and not own_kind_at_start:
                continue
            # A relation that names one effect fires only after that effect, not after any effect of its phase.
            if relation.get("effect_id") is not None and (related_effect or {}).get("id") != relation["effect_id"]:
                continue
            key = (owner.name, passive.get("id"))
            if passive.get("unique") and trigger is not None:
                if key in trigger.fired:
                    continue
                trigger.fired.add(key)
            skill = Skill("P", passive.get("skill_name") or "passive", 0, 0, 0, None, [passive],
                          chance_bonus=passive.get("chance_bonus") or 0.0)
            context = SkillContext(actor=owner, skill=skill, chosen=other, last_hit=hit, passive=True,
                                   owner_produces=not as_target, related_effect=related_effect, dealt=dealt,
                                   relation_target=relation_target, hit_value=hit_value,
                                   relation_targets=[relation_target] if relation_target is not None else [])
            allies = [f for f in self.fighters if f.side == owner.side]
            enemies = [f for f in self.fighters if f.side != owner.side]
            self.apply_effect(passive, context, allies, enemies, notes)
            # An effect with no condition and no tie to an effect of its own goes off on anything of its phase (a hit
            # on its owner included), so it is no sign the blessing went off and doesn't start the cooldown.
            if cooldown and context.went_off and (passive.get("condition") or relation.get("effect_id") is not None):
                went_off[cooldown_id] = int(cooldown)
        # A blessing skill's cooldown starts once one of its effects goes off: past its condition and its chance roll,
        # even if the target then resists the debuff (recorded Clan Boss fights: Brimstone's failed rolls left it ready
        # for the next hit; a roll that passed started the cooldown, Fire Mark placed or not). It is set after every
        # effect this trigger sets off has run, so effects of one skill on the same trigger all get their chance.
        owner.passive_cooldowns.update(went_off)

    def status_counters(self, owner: Fighter) -> list[dict[str, Any]]:
        """The Counterattack buff on the owner, as the passive counterattack its own effect (StatusCounterattack) is:
        no chance roll, the buff's condition (a hit from an enemy's skill), on each hit (STATUS_COUNTER_PHASES)."""
        found = []
        for status in owner.statuses:
            own = (self.sim.status_types.get(status.name) or {}).get("effect") or {}
            if own.get("kind") != STATUS_COUNTER_KIND:
                continue
            relation = dict(own.get("relation") or {})
            relation["phases"] = STATUS_COUNTER_PHASES
            found.append({**own, "kind": COUNTER_KIND, "relation": relation, "skill_name": status.name, "passive": True})
        return found

    def pick_target(self, actor: Fighter, skill: Skill, allies: list[Fighter], enemies: list[Fighter]) -> Fighter | None:
        alive_enemies = [e for e in enemies if e.alive]
        alive_allies = [a for a in allies if a.alive]
        if skill.targets in ENEMY_SKILL_TARGETS:
            if not alive_enemies:
                return None
            alive_enemies = choosable(skill, alive_enemies)
            # Champions hit the boss; the boss scores each living enemy with the Clever brain.
            return alive_enemies[0] if not actor.is_boss else self.clever_target(actor, skill, alive_enemies)
        if skill.targets in ALLY_SKILL_TARGETS:
            pool = [a for a in alive_allies if not (skill.targets.endswith("ExceptProducer") and a is actor)]
            if not pool:
                return None
            if "Heal" in skill.kinds():
                return min(pool, key=lambda a: (a.hp / a.max_hp, a.slot))
            return min(pool, key=lambda a: (a.stamina, a.slot))
        if skill.targets and "Dead" in skill.targets:
            dead = [a for a in allies if self.can_be_revived(a)]
            return dead[0] if dead else None
        return actor

    def can_be_revived(self, fighter: Fighter) -> bool:
        """A dead fighter a revive can reach; an encounter may hold some out of reach (the Hydra's swallowed ones)."""
        return not fighter.alive

    def is_dead(self, fighter: Fighter) -> bool:
        """Dead as the game's producerIsDead and ownerIsDead read it; an encounter may hold some out of play without
        killing them (the Hydra's swallowed ones)."""
        return not fighter.alive

    def after_revive(self, effect: dict[str, Any], context: "SkillContext", revived: list[Fighter],
                     notes: list[str]) -> None:
        """What a revive sets off on REVIVED_PHASE, for each champion it brought back, also when a passive or a
        ReviveOnDeath status revived it:
        - the revived champion's own passives that name a revive in their relation (Unbeatable Wukong's counter reset:
          !producerIsDead, after Revive or ReviveOnDeath). Recorded fights: Sun Wukong revived himself up to 3 times in
          one battle, each time 4 turn starts after his death, which needs the counter back at 0 after each revive;
        - when a passive revived it, the reviver's passives tied to the revive effect (relation effect_id), on the one
          it brought back (Unbeatable Wukong's MAX_STAMINA Turn Meter, 798044 on 798043; Skull Brood's and Reality
          Shift's 50% Turn Meter on the revived ally). An active skill's tied effects follow it in use_skill instead,
          except one flagged passive: use_skill skips those and nothing here fires them, so Iudex Artor's Turn Meter
          (970032, tied to the active revive 970031) never goes off (reported in the assumptions);
        - then once, when a passive revived anyone, the reviver's passives tied to the revive on AfterEffectProcessed
          (Withstand's Block Damage, Abominable Snogryn's 30% Turn Meter and Revive On Death on the self-revived owner:
          the snapshot after Abominable Snogryn's one recorded revive shows the Revive On Death buff)."""
        def on_phase(passive: dict[str, Any], phases: set[str]) -> bool:
            return (bool(phases & set((passive.get("relation") or {}).get("phases") or []))
                    and passive["kind"] in TRIGGERED_KINDS)

        reviver = context.actor
        tied_to = effect.get("id") if context.passive else None
        for target in revived:
            listeners = [(target, p) for p in target.passives if on_phase(p, {REVIVED_PHASE})
                         and p["relation"].get("effect_id") is None
                         and set(p["relation"].get("kinds") or []) & REVIVE_KINDS]
            if tied_to is not None:
                listeners += [(reviver, p) for p in reviver.passives
                              if on_phase(p, {REVIVED_PHASE}) and p["relation"].get("effect_id") == tied_to]
            for owner, passive in listeners:
                self.follow_revive(owner, passive, reviver, effect, [target], notes)
        if tied_to is None or not revived:
            return
        once = TIED_REVIVE_PHASES - {REVIVED_PHASE}
        for passive in reviver.passives:
            if on_phase(passive, once) and passive["relation"].get("effect_id") == tied_to:
                self.follow_revive(reviver, passive, reviver, effect, revived, notes)

    def follow_revive(self, owner: Fighter, passive: dict[str, Any], reviver: Fighter, effect: dict[str, Any],
                      revived: list[Fighter], notes: list[str]) -> None:
        """One passive a revive set off (after_revive), with the revived as its relation targets."""
        if not self.passive_active(owner, passive):
            return
        skill = Skill("P", passive.get("skill_name") or "passive", 0, 0, 0, None, [passive])
        follow = SkillContext(actor=owner, skill=skill,
                              chosen=revived[0] if owner is reviver else reviver, passive=True,
                              owner_produces=owner is reviver, related_effect=effect, relation_target=revived[0],
                              relation_targets=list(revived))
        allies = [f for f in self.fighters if f.side == owner.side]
        enemies = [f for f in self.fighters if f.side != owner.side]
        self.apply_effect(passive, follow, allies, enemies, notes)

    def apply_effect(self, effect: dict[str, Any], context: "SkillContext", allies: list[Fighter], enemies: list[Fighter],
                     notes: list[str]) -> None:
        kind = effect["kind"]
        actor = context.actor
        if kind not in SUPPORTED_KINDS:
            self.sim.miss(actor, f"{context.skill.name}: {kind} effect")
            return
        if kind == COUNTER_KIND and not self.counter_open(actor):
            return
        if kind == "ExcludeHitType" and not effect.get("excluded_hit"):
            # Only a passive whose text names the hit type it takes away is read (crit_excluded); an active skill's
            # (Asgardian Judgment, Cataclysm Smash) isn't simulated.
            self.sim.miss(actor, f"{context.skill.name}: ExcludeHitType effect")
            return
        if kind in ("ChangeDamageMultiplier", "PassiveBlockDebuff", "PassiveBlockEffect", "AddIgnoredEffects", "ActionForVisualization",
                    "ChangeCalculatedDamage", "ExcludeHitType", DEFENCE_CHANGE_KIND):
            return
        targets = self.effect_targets(effect, context, allies, enemies)
        if targets is None:
            self.sim.miss(actor, f"{context.skill.name}: {kind} on {effect.get('target')}")
            return
        if effect.get("condition"):
            passing = []
            for target in targets or [None]:
                try:
                    if formula.run(effect["condition"], Resolver(self, actor, target, context, effect=effect)):
                        passing.append(target)
                except formula.Unsupported as missing:
                    self.sim.miss(actor, f"{context.skill.name}: condition uses {missing.name}")
                    return
                except formula.FormulaError:
                    self.sim.miss(actor, f"{context.skill.name}: condition {effect['condition']}")
                    return
            targets = [t for t in passing if t is not None]
            if not targets and kind != "ExtraTurn":
                if kind == "Revive" and effect.get("id") is not None:
                    context.reached[effect["id"]] = []  # a revive that didn't go off reached no one (see below)
                return
            if kind == "ExtraTurn" and not passing:
                return
            if "canUniqueApplyForTurn" in effect["condition"] and kind != COUNTER_KIND:
                self.unique_applied.add((actor.name, effect.get("id"), "turn"))
            if "canUniqueApplyForSkill" in effect["condition"] and kind != COUNTER_KIND:
                self.unique_applied.add((actor.name, effect.get("id"), "skill"))
            if "canUniqueApplyForRelationTargetCurrentTurn" in effect["condition"]:
                # Each target the condition passed for, under the name the condition read (Resolver.relation_value).
                self.unique_applied.update((actor.name, effect.get("id"), RELATION_TARGET_SCOPE + (context.relation_target or t).name)
                                           for t in targets)
        self.count_use(actor, effect)
        chance = effect.get("chance")
        chance = None if chance is None else min(chance + context.skill.chance_bonus, 1.0)
        if kind not in ROLLED_KINDS:
            context.went_off = True  # past its condition; the kinds that roll their chance mark it after the roll
        if kind == "Damage":
            context.relation_targets = []
            if chance is not None and self.rng.random() >= chance:
                return
            context.went_off = True
            if "canUniqueApplyForTargetCurrentTurn" in (effect.get("condition") or ""):
                self.unique_applied.update((actor.name, effect.get("id"), t.name) for t in targets)
            for target in targets:
                self.deal_damage(effect, context, target, notes)
        elif kind == "DetonateContinuousDamage":
            self.activate_poisons(effect, context, targets, chance, notes)
        elif kind == "DestroyStats":
            if context.passive or effect not in per_hit_destroys(context.skill, None):
                self.destroy_stats(effect, context, targets, chance, notes)  # per-hit ones already ran in deal_damage
        elif kind == "SetSpecificHeroCounter":
            self.set_counter(effect, context, targets)
        elif kind == "PassiveChangeStats":
            self.change_stats(effect, context, targets)
        elif kind == "SetHeroCounter":
            if context.passive or effect not in per_hit_destroys(context.skill, None, kind):
                self.set_hero_counter(effect, context, targets, notes)  # per-hit ones already ran in deal_damage
        elif kind == "ActivateSkill":
            self.activate_skill(effect, context, notes)
        elif kind == COUNTER_KIND:
            self.queue_counter(actor, effect, targets, chance, context)
        elif kind == "PassiveReflectDamage":
            self.reflect(effect, context, targets, chance, allies, enemies, notes)
        elif kind in ("ApplyBuff", "ApplyDebuff"):
            # A debuff effect's count is how many it places, each rolled on its own ("places three 5% [Poison]
            # debuffs" is count 3; a recorded fight shows 1, 2 or 3 landing from it), for statuses that stack as
            # separate instances (stacks_apart). A status that merges into one gets one roll. On random enemies or
            # allies the count is how many of them (effect_targets). Buffs follow the same rule: only Continuous Heal
            # stacks apart in the game data (Siren's Kiss places 4).
            count = max(int(effect.get("count") or 1), 1)
            separate = effect.get("target") not in ("RandomEnemy", "RandomAlly")
            for target in targets:
                for status in effect.get("statuses") or []:
                    for _ in range(count if separate and self.sim.stacks_apart(status["name"]) else 1):
                        self.place_status(status, kind == "ApplyBuff", chance, context, target, notes)
        elif kind == "Heal":
            for target in targets:
                amount = self.value(effect, context, target)
                if amount is not None:
                    self.heal(target, amount)
        elif kind == "Revive":
            revived = []
            for target in targets:
                # can_be_revived: a revive aimed at its own owner (Unbeatable Wukong) can't reach one the Hydra holds.
                # One a Block Revive stops has still gone off (context.went_off): a passive's cooldown starts (fire).
                if self.can_be_revived(target) and not target.has("BlockRevive"):
                    share = self.value(effect, context, target)
                    target.alive = True
                    target.hp = max(1.0, share if share and share > 1 else target.max_hp * (share or 0.3))
                    target.statuses = []
                    revived.append(target)
                    notes.append(f"revives {target.name}")
            # What RelationTarget means to effects tied to the revive (Humble Savior's 50% Turn Meter): the allies it
            # brought back, none when no one was dead. Not the skill's chosen enemy: in a recorded Clan Boss fight the
            # Demon Lord's Turn Meter grew by its speed alone over each of 5 Humble Savior uses that revived no one.
            if effect.get("id") is not None:
                context.reached[effect["id"]] = revived
            self.after_revive(effect, context, revived, notes)
        elif kind in ("IncreaseStamina", "ReduceStamina"):
            # A steal (Thieving Jaws: half the target's Turn Meter, REL_TRG_STAMINA, then -CHANGED_STAMINA_AMOUNT to
            # its owner) gives the owner what the reduction took. A recorded Hydra fight: in each of 33 Thieving Jaws
            # uses the head gained what the champion whose buffs it stole lost, half of that champion's Turn Meter.
            # CHANGED_STAMINA_AMOUNT is the change of the effect the give-back's relation names: nothing when that one
            # didn't run (its condition failed: Coup de Grace on a stunned target, the other branch of a paired steal),
            # not known when it changed several fighters' meters or the relation names no effect. A relation naming an
            # effect container rather than an effect (Stoke the Flames: a negative id) finds no recorded change and
            # gives nothing, unchecked against the game.
            related = (effect.get("relation") or {}).get("effect_id")
            paired = context.stamina_changes.get(related, []) if related is not None else None
            changed = None if paired is None or len(paired) > 1 else sum(paired)
            changes: list[int] = []
            for target in targets:
                changes.append(0)
                if kind == "ReduceStamina" and "__ReduceStamina" in target.immune:
                    continue
                if chance is not None and self.rng.random() >= chance:
                    continue
                context.went_off = True
                if kind == "ReduceStamina" and self.resisted(actor, target, "Turn Meter reduction"):
                    continue
                relation = target.stamina if effect.get("target") == "RelationTarget" else None
                amount = stamina_change(effect.get("multiplier"), target.stamina, self.sim.to_turn, relation, changed)
                if amount is None:
                    self.sim.miss(actor, f"{context.skill.name}: turn meter formula {effect.get('multiplier')}")
                    continue
                before = target.stamina
                target.stamina = max(target.stamina + amount if kind == "IncreaseStamina" else target.stamina - amount, 0)
                changes[-1] = target.stamina - before
            if effect.get("id") is not None:
                context.stamina_changes[effect["id"]] = changes
        elif kind == "ExtraTurn":
            if chance is None or self.rng.random() < chance:
                context.went_off = True
                if actor not in self.extra_turns:
                    self.extra_turns.insert(0, actor)
                notes.append("extra turn")
        elif kind == "TransferDebuff":
            self.transfer_debuffs(effect, context, targets, chance, allies, enemies, notes)
        elif kind in ("ReduceCooldown", "IncreaseCooldown"):
            # Its chance is rolled like any other (recorded Clan Boss fights: Cycle of Magic's 5% went off 3 times in
            # 123 turn starts).
            if chance is not None and self.rng.random() >= chance:
                return
            context.went_off = True
            self.change_cooldowns(effect, context, targets)
        elif kind in ("RemoveDebuff", "RemoveBuff"):
            selected = self.selected_statuses(effect)
            for target in targets:
                # Its chance is rolled for each target, as a status's is (Condemn's 15%, Revelation's 75%).
                if chance is not None and self.rng.random() >= chance:
                    continue
                context.went_off = True
                removing = [s for s in target.statuses if s.buff == (kind == "RemoveBuff") and not s.special
                            and s.name not in UNREMOVABLE_STATUSES and (selected is None or s.name in selected)]
                limit = removal_count(effect, context.skill, len(removing))
                for status in removing[:limit]:
                    target.statuses.remove(status)
                    context.removed += 1
                    self.after_unapplied(effect, status, context, allies, enemies, notes)
        elif kind == "StealBuff":
            if context.passive and ungated_steal(effect):
                return  # reported as not simulated (Simulator.flag_unmodelled)
            self.steal_buffs(effect, context, targets, chance, notes)

    def destroy_stats(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter], chance: float | None,
                      notes: list[str]) -> None:
        """DestroyStats: takes stat points off the target for the rest of the battle (Back to the Abyss: 0.05*TRG_B_ATK,
        5% of the target's base ATK, per hit). The stat is the one the formula's TRG_B_ name reads; the cap comes from
        the sentence of the skill text that decreases that stat ("stacks up to 25%"), as a share of the base stat. One
        tied to a hit effect of its own skill (AfterDamageDealt) runs after each hit of it, from deal_damage, so the next
        hit of the same skill meets the lowered stat (per_hit_destroys). In two recorded Clan Boss fights the Demon
        Lord's hits shrank by 5% for each Back to the Abyss hit it had taken, to 75% after five, and stayed there.
        Without a stat or a cap the simulator can read, it is reported instead."""
        actor, skill = context.actor, context.skill
        stat = DESTROY_STAT.search(effect.get("multiplier") or "")
        key = FORMULA_STATS.get(stat.group(1)) if stat else None
        caps = {word.upper(): int(cap) / 100 for word, cap in DESTROY_TEXT.findall(skill.description or "")}
        cap = caps.get(stat.group(1)) if stat else None
        if key is None or key == "health" or cap is None:
            self.sim.miss(actor, f"{skill.name}: DestroyStats without a stat and cap the simulator can read")
            return
        for target in targets:
            if chance is not None and self.rng.random() >= chance:
                continue
            context.went_off = True
            amount = self.value(effect, context, target)
            if amount is None:
                return
            room = max(cap * target.base.get(key, 0.0) - target.destroyed.get(key, 0.0), 0.0)
            taken = min(max(amount, 0.0), room)
            target.destroyed[key] = target.destroyed.get(key, 0.0) + taken
            target.stats[key] -= taken
            notes.append(f"{target.name} {key} -{round(100 * target.destroyed.get(key, 0.0) / max(target.base.get(key, 1.0), 1.0))}%")

    def change_cooldowns(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter]) -> None:
        """ReduceCooldown and IncreaseCooldown on the skills COOLDOWN_KINDS describes, by the effect's turns (all of
        them for a reset of this skill). A change to the skill its owner is using this turn waits until that skill's
        cooldown starts (take_turn), or the change would be overwritten."""
        actor = context.actor
        sentences = [s for s in cooldown_sentences(effect.get("cooldown_text") or context.skill.description or "")
                     if COOLDOWN_CHANGE_TEXT.search(s)]
        one = [s for s in sentences if ONE_SKILL_TEXT.search(s)]
        own = [s for s in sentences if THIS_SKILL_TEXT.search(s)]
        rest = [s for s in sentences if s not in one and s not in own]
        why = None
        if any(THAT_SKILL_TEXT.search(s) for s in sentences):
            why = "the skill it changes is another champion's skill in use"
        elif (one and (own or rest)) or (own and rest):
            why = "its text mixes cooldown wordings that the effect data doesn't tell apart"
        elif one and effect.get("target") in ("AllAllies", "AllEnemies") and not re.search(r"\beach\b", " ".join(one), re.I):
            why = "its text names one champion, its effect all of them"
        elif own and (context.passive or context.skill not in actor.skills):
            why = "the skill it changes isn't one this simulator plays"
        elif own and context.skill is self.turn_skill and self.skill_depth > 1:
            why = "the skill in use this turn activated itself again"
        if why:
            self.sim.miss(actor, f"{context.skill.name}: {effect['kind']} ({why})")
            return
        turns = int(round(self.value(effect, context, actor) or 1))
        if own and re.search(r"\breset", " ".join(own), re.IGNORECASE):
            turns = max(context.skill.cooldown, 1)
        change = -turns if effect["kind"] == "ReduceCooldown" else turns
        for target in targets:
            others = [label for label in target.cooldowns if label != "A1"]
            if own:
                if target is not actor or context.skill.label not in others:
                    continue
                if context.skill is self.turn_skill:
                    self.own_cooldown_shift += change
                    continue
                labels = [context.skill.label]
            elif one:
                pool = [label for label in others if target.cooldowns[label] > 0 or effect["kind"] == "IncreaseCooldown"]
                labels = [self.rng.choice(pool)] if pool else []
            else:
                named = [s.label for s in target.skills if s.label in others and s.name
                         and any(s.name.lower() in sentence.lower() for sentence in sentences)]
                labels = named or others
            for label in labels:
                target.cooldowns[label] = max(target.cooldowns[label] + change, 0)

    def transfer_debuffs(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter],
                         chance: float | None, allies: list[Fighter], enemies: list[Fighter], notes: list[str]) -> None:
        """Moves debuffs from the transferring champion (or all its allies) to the enemy target, as TRANSFER_TEXT reads
        the skill text. One chance roll for the whole transfer. Each moved debuff leaves its holder whether or not it
        then lands: on the target it is placed like any debuff (immunities, ACC against RES, the debuff limit), with
        its turns left and the transferring champion as its producer. Nothing moves without one living enemy to take
        the debuffs; a transfer to several targets is reported."""
        actor = context.actor
        found = TRANSFER_TEXT.search(context.skill.description or "")
        if found is None or effect.get("target") not in TRANSFER_DESTINATIONS:
            self.sim.miss(actor, f"{context.skill.name}: TransferDebuff (the text names a source or destination the "
                                 "simulator doesn't read)")
            return
        recipients = [t for t in targets if t in enemies and t.alive]
        if len(recipients) > 1:
            # Thornchain Malison: a random debuff to each stunned target, one move per target; not simulated.
            self.sim.miss(actor, f"{context.skill.name}: TransferDebuff to several targets")
            return
        if not recipients:
            return  # nobody to take them (the hit killed the target): the debuffs stay where they are
        if chance is not None and self.rng.random() >= chance:
            return
        context.went_off = True
        amount, source = found.group(1).lower(), found.group(2).lower()
        givers = [a for a in allies if a.alive] if source == "all allies" else [actor]
        each = None if amount.startswith("all") else (int(amount.split()[0]) if amount[0].isdigit() else 1)
        moved: list[Status] = []
        for giver in givers:
            debuffs = [s for s in giver.statuses if not s.buff and not s.special]
            if each is not None:
                debuffs = self.rng.sample(debuffs, min(each, len(debuffs)))
            for status in debuffs:
                giver.statuses.remove(status)
                moved.append(status)
        for status in moved:
            # Not the team's own debuff placement: kept out of the debuff odds (tallies).
            self.place_status({"name": status.name, "turns": status.turns}, False, None, context, recipients[0], notes,
                              counted=False, moved=True)
        if moved:
            notes.append(f"transfers {len(moved)} debuffs")

    def set_counter(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter]) -> None:
        """SetSpecificHeroCounter: sets a named counter on each target to the effect's formula (For My Sins:
        TargetCounterWithId(Skill105204Turns_Counter)+1 on all allies at every turn's start). The counter's name is
        only in the formula; a reset to a bare 0 names none, so it clears exactly the counters its skill's formulas and
        conditions name (skill_counters; For My Sins: its turn and its revive counters), and no other."""
        text = effect.get("multiplier") or ""
        named = COUNTER_NAME.search(text)
        for target in targets:
            if named is None:
                names = effect.get("skill_counters")
                if names is None:
                    names = skill_counters(context.skill.effects)
                if text.strip() not in ("0", "0.0") or not names:
                    self.sim.miss(context.actor, f"{context.skill.name}: SetSpecificHeroCounter {text}")
                    return
                for name in names:
                    target.counters.pop(name, None)
                continue
            value = self.value(effect, context, target)
            if value is not None:
                target.counters[named.group(1)] = value

    def change_stats(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter]) -> None:
        """PassiveChangeStats from a champion's own kit: each time it is set off, the stat its formula reads the base of
        (CHANGED_STAT) changes on each target by the formula's value, replacing the last one (Caustic Blood, at every
        turn's start: -0.2*TRG_B_DEF on every enemy, times whether that enemy is under its owner's Poison). The change
        lasts while its owner lives (assumed). A mastery's or blessing's fixed bonus to its owner is already in the
        calculated stats; one on its owner that depends on the battle is reported (flag_unmodelled), and one on others
        (Temporal Chains: enemies' SPD) runs here."""
        if in_calculated_stats(effect) or own_battle_bonus(effect):
            return
        stat = CHANGED_STAT.search(effect.get("multiplier") or "")
        key = FORMULA_STATS.get(stat.group(1)) if stat else None
        if key is None or key == "health":
            self.sim.miss(context.actor, f"{context.skill.name}: PassiveChangeStats without a stat the simulator can read")
            return
        for target in targets:
            amount = self.value(effect, context, target)
            if amount is None:
                return
            cap = effect.get("stat_cap")
            if cap is not None:
                # The text's cap is a share of the same base the formula reads (B_ATK, or TRG_B_ATK on the owner
                # itself: the owner's battle ATK).
                owner = context.actor
                basis = (target.base.get(key, 0.0) if "TRG_B_" in (effect.get("multiplier") or "") and target is not owner
                         else owner.stats[key] + owner.destroyed.get(key, 0.0))
                amount = max(min(amount, cap * basis), -cap * basis)
            target.stat_changes[(id(context.actor), effect.get("id"))] = (context.actor, key, amount)

    def set_hero_counter(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter],
                         notes: list[str]) -> None:
        """SetHeroCounter: sets a numbered counter on each target (HeroCounterWithId(N), read on its holder) to the
        effect's formula, then sets off what reacts to it: the owner's PassiveChangeStats that name SetHeroCounter in
        their relation (Tholin's +5% ATK per Back to the Abyss hit, 0.05*B_ATK*HeroCounterWithId(3)) and the owner's
        passives tied to this effect's id (Evil's Nightmare: ActivateSkill once its turn counter reaches 5)."""
        named = HERO_COUNTER.search(effect.get("multiplier") or "")
        # A literal formula ("0": Gloomwrecker's reset at its turn's end) sets the one counter its skill's other
        # effects name; a hero skill's effects come without text settings, so they are read here.
        ids = [named.group(1)] if named else (effect["hero_counters"] if "hero_counters" in effect
                                              else hero_counters(context.skill.effects))
        if len(ids) != 1:
            # Without its counter the reset can't run, and the counter would only grow: its readers are left out.
            self.sim.miss(context.actor, f"{context.skill.name}: SetHeroCounter {effect.get('multiplier')} (which "
                                         "counter isn't known; what reads hero counters is left out)")
            for target in targets:
                target.counters[UNKNOWN_HERO_COUNTER] = 1.0
            return
        for target in targets:
            value = self.value(effect, context, target)
            if value is None:
                return
            target.counters[f"hero:{ids[0]}"] = value
        actor = context.actor
        allies = [f for f in self.fighters if f.side == actor.side]
        enemies = [f for f in self.fighters if f.side != actor.side]
        for passive in actor.passives:
            relation = passive.get("relation") or {}
            if passive["kind"] == "PassiveChangeStats" and "SetHeroCounter" in (relation.get("kinds") or []):
                # Its condition asks which skill set the counter (relationSkillId): the hero skill in `context`. A
                # counter a passive sets (Evil's Nightmare's turn count) isn't asked about (assumed: Tholin's names
                # only Back to the Abyss).
                if not context.passive:
                    self.apply_effect(passive, context, allies, enemies, notes)
            elif effect.get("id") is not None and relation.get("effect_id") == effect.get("id") and passive.get("passive"):
                follow = SkillContext(actor=actor, skill=Skill("P", passive.get("skill_name") or "passive", 0, 0, 0, None,
                                                               [passive]), chosen=None, passive=True, related_effect=effect)
                self.apply_effect(passive, follow, allies, enemies, notes)

    def activate_skill(self, effect: dict[str, Any], context: "SkillContext", notes: list[str]) -> None:
        """ActivateSkill: its owner uses the skill its text names (activated_skill: Evil's Nightmare's Demonbreaker) on
        top of its turn, without touching that skill's cooldown. In a recorded Clan Boss fight Tholin used Demonbreaker
        at the start of every fifth turn of his, then the turn's own skill."""
        actor = context.actor
        if effect.get("target") not in ACTIVATE_OWNER_TARGETS:
            self.sim.miss(actor, f"{context.skill.name}: ActivateSkill on {effect.get('target')}")
            return
        skill = next((s for s in actor.skills if s.name == effect.get("activated_skill")), None)
        if skill is None:
            self.sim.miss(actor, f"{context.skill.name}: ActivateSkill without a skill the simulator can find")
            return
        notes.append(f"activates {skill.label} {skill.name}")
        self.use_skill(actor, skill, notes)

    def crit_excluded(self, actor: Fighter, target: Fighter, effect: dict[str, Any]) -> bool:
        """ExcludeHitType at AfterDamageContextCreated: a living fighter's passive that takes critical hits away
        (NO_CRIT_TEXT) and whose condition holds for this hit. The condition is read as the game reads it, for every
        hit in the battle: Evil's Nightmare's `ownerIsRelatedEffectTarget&&...||relationProducerIsBoss||...` holds for
        any boss hit, on any of its owner's team. In two recorded Clan Boss fights the Demon Lord landed no critical hit
        on any champion while that champion's team had a living holder (none in 90 hits on a champion it had an affinity
        advantage on, 30% crit chance), and crit again once the holder was dead."""
        for owner in self.fighters:
            if not owner.alive:
                continue
            for passive in owner.passives:
                if passive["kind"] != "ExcludeHitType" or passive.get("excluded_hit") != rules.CRITICAL:
                    continue
                if not self.passive_active(owner, passive):
                    continue
                resolver = Resolver(self, owner, actor, None, related_effect=effect, related_producer=actor,
                                    owner_produces=owner is actor, relation_target=target)
                try:
                    if formula.run(passive.get("condition") or "1", resolver):
                        return True
                except formula.Unsupported as missing:
                    self.sim.miss(owner, f"passive {passive.get('skill_name')}: uses {missing.name}")
                except formula.FormulaError:
                    self.sim.miss(owner, f"passive {passive.get('skill_name')}: formula")
        return False

    def reflect(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter], chance: float | None,
                allies: list[Fighter], enemies: list[Fighter], notes: list[str]) -> None:
        """PassiveReflectDamage: fixed damage, not a hit (no DEF, hit type, roll or affinity; no passives of the
        dealer's or the target's react to it), credited to the passive's owner. DMG_MUL is the value of the hit that
        set it off before DEF and damage-taken changes (the HP it took when there is none). The target's own damage
        changes for the PassiveReflectDamage kind (the Clan Boss's caps) still apply. One reflecting onto all enemies
        reaches only those under an HP Burn its owner placed (Stoneguard's text; every reflect in a recorded fight came
        with the owner's Burn on the boss). Passives tied to the reflect's own effect id (Stoneguard's 3% MAX HP extra)
        follow each target it reaches."""
        actor = context.actor
        if effect.get("target") == "AllEnemies":
            targets = [t for t in targets
                       if any(status_family(s.name) == "Burn" and s.producer is actor for s in t.statuses)]
        text = effect.get("multiplier") or ""
        for target in targets:
            if not target.alive or (chance is not None and self.rng.random() >= chance):
                continue
            context.went_off = True
            try:
                value = context.hit_value if context.hit_value is not None else context.dealt
                amount = formula.run(text, Resolver(self, actor, target, context, damage=value or 0.0))
            except formula.Unsupported as missing:
                self.sim.miss(actor, f"{context.skill.name}: formula uses {missing.name}")
                return
            except formula.FormulaError:
                self.sim.miss(actor, f"{context.skill.name}: formula {text}")
                return
            amount = self.passive_damage(actor, target, amount, effect, scales_by_hp="TRG_HP" in text,
                                         kind=effect["kind"], dealer_changes=False)
            self.reflecting = True
            try:
                dealt = self.receive(target, actor, amount)
            finally:
                self.reflecting = False
            notes.append(f"{context.skill.name} {target.name} {round(dealt)}")
            for follow in actor.passives:
                relation = follow.get("relation") or {}
                if effect.get("id") is None or relation.get("effect_id") != effect.get("id"):
                    continue
                follow_context = SkillContext(
                    actor=actor, skill=Skill("P", follow.get("skill_name") or "passive", 0, 0, 0, None, [follow],
                                             chance_bonus=follow.get("chance_bonus") or 0.0),
                    chosen=target, relation_targets=[target], passive=True, related_effect=effect, dealt=dealt,
                    relation_target=target)
                self.apply_effect(follow, follow_context, allies, enemies, notes)
            self.settle_deaths()

    def selected_statuses(self, effect: dict[str, Any]) -> set[str] | None:
        """UnapplyMode Selected: only the statuses whose type ids StatusEffectTypeIds lists (a status id is its
        EffectType id); None when any buff or debuff can go. Selected without a StatusEffectTypeIds list selects any:
        Hidden Gun and Creeping Petrify ("steals all buffs") carry Selected with no list, and in a recorded Clan Boss
        fight each of their 4 uses on a buffed Demon Lord took its [Increase ATK]. A Selected removal with no list whose
        relation names statuses takes only those (Standstill: relation kinds Freeze, "removes the [Freeze] debuff").
        UnapplyMode AllExceptSelected: every status but those listed."""
        params = effect.get("params") or {}
        mode = params.get("UnapplyStatusEffectParams.UnapplyMode")
        if mode not in ("Selected", "AllExceptSelected"):
            return None
        ids = {int(i) for i in re.findall(r"\d+", str(params.get("UnapplyStatusEffectParams.StatusEffectTypeIds") or ""))}
        if mode == "AllExceptSelected":
            return {name for name, data in self.sim.status_types.items() if data.get("id") not in ids} if ids else None
        if not ids:
            named = set((effect.get("relation") or {}).get("kinds") or [])
            statuses = {name for name in self.sim.status_types if name in named or status_family(name) in named}
            return statuses or None
        return {name for name, data in self.sim.status_types.items() if data.get("id") in ids}

    def steal_buffs(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter], chance: float | None,
                    notes: list[str]) -> None:
        """StealBuff: takes buffs off each target as RemoveBuff does (Selected statuses, UnapplyStatusEffectParams.Count;
        its chance rolled for each target) and places them on the thief with the turns they had left (a [Shield] keeps
        what it had left to absorb). In a recorded Clan Boss fight Ezio and Geomancer stole the Demon Lord's [Increase
        ATK] 4 times: each time the boss had none left and the thief had it, for the turns the boss had left (2 or 1).
        Not rolled against RES (assumed: all 4 landed)."""
        actor = context.actor
        selected = self.selected_statuses(effect)
        for target in targets:
            if chance is not None and self.rng.random() >= chance:
                continue
            context.went_off = True
            taking = [s for s in target.statuses if s.buff and not s.special and s.name not in UNREMOVABLE_STATUSES
                      and (selected is None or s.name in selected)]
            for status in taking[:removal_count(effect, context.skill, len(taking))]:
                target.statuses.remove(status)
                context.removed += 1
                notes.append(f"steals {status.name} from {target.name}")
                if not actor.alive:
                    continue
                self.place_status({"name": status.name, "turns": status.turns}, True, None, context, actor, notes, moved=True)
                placed = next((s for s in actor.statuses if s.name == status.name), None)
                if placed is not None and status.value:
                    placed.value = max(placed.value, status.value)

    def after_unapplied(self, effect: dict[str, Any], status: "Status", context: "SkillContext", allies: list[Fighter],
                        enemies: list[Fighter], notes: list[str]) -> None:
        """Effects of the same skill tied to this removal (relation effect_id, phase AfterEffectUnappliedFromHero) run
        once per removed status of their type: the Chimera's Enemy of Mortality moves each Poison on it to every enemy
        this way. Their conditions only check that this removal caused it, so they are taken as met."""
        for follow in context.skill.effects:
            relation = follow.get("relation") or {}
            if relation.get("effect_id") != effect.get("id") or "AfterEffectUnappliedFromHero" not in (relation.get("phases") or []):
                continue
            if all(s["name"] != status.name for s in follow.get("statuses") or []):
                continue
            self.apply_effect({**follow, "condition": None}, context, allies, enemies, notes)

    def count_use(self, actor: Fighter, effect: dict[str, Any]) -> None:
        """Counts an effect that went off, for EffectUsedByAllyTeamCountWholeBattleWithId."""
        key = (actor.side, effect.get("id"))
        self.effect_uses[key] = self.effect_uses.get(key, 0) + 1

    def condition_holds(self, effect: dict[str, Any], context: "SkillContext", target: Fighter | None) -> bool:
        """The effect's condition for one target, for effects an encounter applies itself. A formula the simulator
        can't read counts as not holding and is reported."""
        if not effect.get("condition"):
            return True
        try:
            return bool(formula.run(effect["condition"], Resolver(self, context.actor, target, context)))
        except formula.Unsupported as missing:
            self.sim.miss(context.actor, f"{context.skill.name}: condition uses {missing.name}")
        except formula.FormulaError:
            self.sim.miss(context.actor, f"{context.skill.name}: condition {effect['condition']}")
        return False

    def effect_targets(self, effect: dict[str, Any], context: "SkillContext", allies: list[Fighter],
                       enemies: list[Fighter]) -> list[Fighter] | None:
        actor, chosen = context.actor, context.chosen
        target = effect.get("target")
        alive_allies = [a for a in allies if a.alive]
        alive_enemies = [e for e in enemies if e.alive]
        if (target == "RelationProducer" and context.passive and not context.owner_produces
                and chosen is not None and chosen is not actor):
            # A passive set off by someone else's effect (its owner or an ally was hit): that someone, the attacker.
            group = [chosen] if chosen.alive else []
        elif target in ("Producer", "RelationProducer", "Owner", "ActiveHero"):
            group = [actor]
        elif target in ("AllAllies", "OwnerAllies"):
            group = alive_allies
        elif target == "AllEnemies":
            group = alive_enemies
        elif target == "Target":
            group = [chosen] if chosen else []
        elif target in ("RelationTarget", "RelationTargetDuplicates") and (effect.get("relation") or {}).get("effect_id") in context.reached:
            group = list(context.reached[effect["relation"]["effect_id"]])
        elif target in ("RelationTarget", "RelationTargetDuplicates"):
            group = list(context.relation_targets) if context.relation_targets else ([chosen] if chosen else [])
        elif target == "RandomEnemy" and (effect.get("count") or 1) >= EACH_ENEMY_ONCE_COUNT:
            group = self.rng.sample(alive_enemies, len(alive_enemies))
        elif target == "RandomEnemy" and effect.get("kind") != "Damage" and (effect.get("count") or 1) > 1:
            # Statuses on N random enemies (Soulsuck Tendrils' Leech on 2, Swift Doom's Hex on 3): N different ones.
            group = self.rng.sample(alive_enemies, min(int(effect["count"]), len(alive_enemies)))
        elif target == "RandomEnemy":
            group = [self.rng.choice(alive_enemies)] if alive_enemies else []
        elif target == "RandomAlly" and effect.get("kind") != "Damage" and (effect.get("count") or 1) > 1:
            # N random allies (Intervene's Ally Protection on 2, Repent's Turn Meter on 3): N different ones.
            group = self.rng.sample(alive_allies, min(int(effect["count"]), len(alive_allies)))
        elif target == "RandomAlly":
            group = [self.rng.choice(alive_allies)] if alive_allies else []
        elif target == "MostInjuredAlly":
            group = [min(alive_allies, key=lambda a: (a.hp / a.max_hp, a.slot))] if alive_allies else []
        elif target == "MostInjuredEnemy":
            group = [min(alive_enemies, key=lambda e: (e.hp / e.max_hp, e.slot))] if alive_enemies else []
        elif target == "RandomEnemyWithMaxBuffsCount":
            most = max((e.count_of(True) for e in alive_enemies), default=0)
            group = [self.rng.choice([e for e in alive_enemies if e.count_of(True) == most])] if alive_enemies else []
        elif target in DEAD_TARGETS:
            # Picked among the dead a revive can reach (can_be_revived), so a random pick never lands on one out of
            # reach while another waits. A count above 1 is that many different allies: Glorious Return (count 2,
            # "Revives 2 random allies") brought back 2 at once in 3 recorded fights, and 1 when only 1 could be.
            # A revive of others by its dead owner (Pyre: exclude Producer) picks among the others only, so a random
            # pick never lands on the owner and comes up empty.
            dead = [a for a in allies if self.can_be_revived(a)
                    and not (effect.get("exclude") == "Producer" and a is actor)]
            count = int(effect.get("count") or 1)
            if target == "AllDeadAllies":
                group = dead
            elif count > 1:
                group = self.rng.sample(dead, min(count, len(dead)))
            else:
                group = [self.rng.choice(dead)] if dead else []
        elif target == "EnemyWithHighestStamina":
            group = [max(alive_enemies, key=lambda e: (e.stamina, -e.slot))] if alive_enemies else []
        elif target == "EnemyWithLowestStamina":
            group = [min(alive_enemies, key=lambda e: (e.stamina, e.slot))] if alive_enemies else []
        else:
            return None
        if effect.get("exclude") == "Producer":
            group = [g for g in group if g is not actor]
        elif effect.get("exclude") == "Target" and chosen is not None:
            group = [g for g in group if g is not chosen]
        return group

    def value(self, effect: dict[str, Any], context: "SkillContext", target: Fighter | None) -> float | None:
        text = effect.get("multiplier")
        if not text:
            return None
        try:
            # A set skill's effect carries its set count, which its formula reads (sameSkillCount: the Heal set's 3%
            # of MAX HP times the sets worn).
            passive = effect if "sameSkillCount" in text and "same_skill_count" in effect else None
            return formula.run(text, Resolver(self, context.actor, target, context, passive=passive))
        except formula.Unsupported as missing:
            self.sim.miss(context.actor, f"{context.skill.name}: formula uses {missing.name}")
        except formula.FormulaError:
            self.sim.miss(context.actor, f"{context.skill.name}: formula {text}")
        return None

    # Damage

    def clever_target(self, actor: Fighter, skill: Skill, candidates: list[Fighter]) -> Fighter | None:
        """The enemy an AI hero hits with a damage skill: UtilityAI.PickBestChoice (0x182E71750) sums every rule of the
        Clever brain for each target and takes the highest score, the first target on a tie. Rules for damage skills
        (IsDamage): "Basic Damage" HPPercDamage = PotentialDamage / MaxHealth x 100 as is; ElementRelation x40; the
        target's statuses (CLEVER_TARGET_HAS); "HP Percentage (with Shield)" 80 - (HP + shield) / MaxHealth x 100, 0 from
        80 up (b__402_2); "Decisive Blow" +150 when PotentialDamage > 1.2 x (HP + shield); "Is Wasted Hit On Unkillable
        Target" -250 when the target is Unkillable and PotentialDamage > 1.25 x HP (b__402_1). A skill without damage, or
        an AI hero's own region rules, aren't scored here: the pick is then random."""
        if not candidates:
            return None
        if "Damage" not in skill.kinds():
            return self.rng.choice(candidates)
        return max(candidates, key=lambda target: (self.clever_score(actor, skill, target), -candidates.index(target)))

    def clever_score(self, actor: Fighter, skill: Skill, target: Fighter) -> float:
        potential = self.potential_damage(actor, skill, target)
        shield = sum(s.value for s in target.statuses if s.name == "Shield" and s.value > 0)
        with_shield = target.hp + shield
        score = potential / target.max_hp * 100 if target.max_hp else 0.0
        score += CLEVER_ELEMENT * rules.element_relation(actor.affinity, target.affinity)
        score += sum(CLEVER_TARGET_HAS.get(s.name, 0.0) for s in target.statuses)
        share = with_shield / target.max_hp * 100 if target.max_hp else 0.0
        score += max(CLEVER_LOW_HP_FROM - share, 0.0)
        if potential > 1.2 * with_shield:
            score += CLEVER_DECISIVE_BLOW
        if target.has("Unkillable") and potential > 1.25 * target.hp:
            score += CLEVER_WASTED_HIT
        return score

    def potential_damage(self, actor: Fighter, skill: Skill, target: Fighter) -> float:
        """PotentialDamage (0x182E59330): the skill's damage effects summed, here with no roll and no passives, and as
        normal hits unless the effect sets its own hit type (the game's evaluator isn't decoded further)."""
        context = SkillContext(actor=actor, skill=skill, chosen=target)
        total = 0.0
        for effect in skill.effects:
            if effect.get("kind") != "Damage" or effect.get("passive"):
                continue
            try:
                base = self.value(effect, context, target)
            except Exception:  # noqa: BLE001 - a formula the estimate can't read only drops that effect from it
                base = None
            if base is None:
                continue
            params = effect.get("damage_params") or {}
            relation, hit = hit_settings(params, actor, target)
            amount = base * rules.damage_multipliers(
                relation, hit or rules.NORMAL, actor.stat("critical_damage"), skill.damage_bonus, 0.0,
                rules.stat_damage_modifier({}, {}, self.sim.area, actor.boss, target.boss), self.sim.constants)
            amount *= rules.defence_factor(target.stat("defence"), 0.0, defence_modifier(params, actor, target))
            total += amount * max(int(effect.get("count") or 1), 1)
        return total

    def deal_damage(self, effect: dict[str, Any], context: "SkillContext", target: Fighter, notes: list[str]) -> None:
        actor = context.actor
        hits = max(int(effect.get("count") or 1), 1)
        if effect.get("target") == "RandomEnemy" and hits >= EACH_ENEMY_ONCE_COUNT:
            hits = 1
        base = self.value(effect, context, target)
        if base is None:
            return
        context.relation_targets.append(target)
        params = effect.get("damage_params") or {}
        fixed = bool(params.get("is_fixed"))
        for _ in range(hits):
            if not target.alive or target.hp <= 0:
                break
            relation, hit = hit_settings(params, actor, target)
            if hit is None:
                crit_chance = actor.stat("critical_chance") + (params.get("increase_critical_hit_chance") or 0.0)
                hit = rules.hit_type(relation, crit_chance, self.rng, self.sim.constants,
                                     can_crit=not self.crit_excluded(actor, target, effect))
            context.last_hit = hit
            if actor.side == "team" and not fixed and not params.get("does_not_count_as_hit"):
                self.hits[hit] = self.hits.get(hit, 0) + 1
            # Passive changes to the base value come before Weaken and Strengthen: in recorded fights Warmaster's capped
            # hits are exactly 1.25x as large under Weaken 25%, which a cap applied after it would have hidden.
            scales = "TRG_HP" in (effect.get("multiplier") or "") or "TRG_B_HP" in (effect.get("multiplier") or "")
            amount = self.passive_damage(actor, target, base, effect, scales_by_hp=scales, kind=effect["kind"],
                                         phase="BeforeDamageCalculated")
            # The hit's value before damage-taken statuses, DEF and reductions (with the base-value passives in, so
            # Stoneguard's DMG_MUL/0.85 undoes its own cut): what a reflect's DMG_MUL reads. In a recorded fight the 15%
            # reflects averaged 3.3k while the hits took 4.2k HP each, so it isn't the HP lost.
            # A counterattack's own hits take the game's counterattack modifier (-25%). Recorded Clan Boss fights: Ezio's
            # counter A1 hit 0.67 to 0.68 of his A1 on his turns, with and without Decrease DEF on the boss; his
            # Warmaster on a counter (fixed, a passive's) was the same as on a turn.
            counter = self.sim.constants["counterattack_modifier"] if self.countering is actor and not context.passive else 0.0
            hit_value = amount * rules.damage_multipliers(
                relation, hit, actor.stat("critical_damage"), context.skill.damage_bonus, counter,
                rules.stat_damage_modifier({}, {}, self.sim.area, actor.boss, target.boss), self.sim.constants)
            amount = hit_value * self.status_multiplier(actor, target, effect, context)
            # A fixed hit (Warmaster, Giant Slayer) takes no DEF changes and rolls none: in a recorded Clan Boss fight
            # Warmaster's hits came to the same values from a dealer with Helmsmasher as from dealers without it.
            changes = 0.0 if fixed else self.defence_changes(effect, context, target)
            amount *= rules.defence_factor(target.stat("defence"), 0.0, defence_modifier(params, actor, target, changes))
            amount *= self.status_reduction(target, effect.get("target") in AOE_TARGETS, "Damage")
            if not fixed:
                amount *= rules.damage_roll(self.rng)
            for phase in DAMAGE_PHASES[1:]:
                amount = self.passive_damage(actor, target, amount, effect, scales_by_hp=scales, kind=effect["kind"], phase=phase)
            dealt = self.receive(target, actor, amount)
            if not fixed and not params.get("does_not_count_as_hit"):
                key = (id(target), id(actor))
                self.hits_taken[key] = self.hits_taken.get(key, 0) + 1
            if not context.passive:
                for tied in per_hit_destroys(context.skill, effect):
                    if not self.condition_holds(tied, context, target):
                        continue
                    chance = tied.get("chance")
                    chance = None if chance is None else min(chance + context.skill.chance_bonus, 1.0)
                    self.destroy_stats(tied, context, [target], chance, notes)
                for tied in per_hit_destroys(context.skill, effect, "SetHeroCounter"):
                    if self.condition_holds(tied, context, target):
                        self.set_hero_counter(tied, context, [actor], notes)
            if actor.lifesteal and dealt > 0:
                self.heal(actor, dealt * actor.lifesteal)
            label = context.skill.name if context.passive else ("crit" if hit == rules.CRITICAL else "hits")
            notes.append(f"{label} {target.name} {round(dealt)}")
            if not context.passive:
                self.fire(actor, HIT_PHASES, notes, kinds={effect["kind"]}, other=target, related_effect=effect, hit=hit,
                          trigger=context, dealt=dealt, relation_target=target, hit_value=hit_value)
                self.fire(target, HIT_PHASES, notes, kinds={effect["kind"]}, other=actor, related_effect=effect,
                          as_target=True, hit=hit, trigger=context, dealt=dealt, relation_target=target, hit_value=hit_value)
                for ally in self.teammates(target, actor):
                    self.fire(ally, HIT_PHASES, notes, kinds={effect["kind"]}, other=actor, related_effect=effect,
                              as_target=True, hit=hit, trigger=context, dealt=dealt, relation_target=target, bystander=True,
                              hit_value=hit_value)
            self.settle_deaths()

    def defence_changes(self, effect: dict[str, Any], context: "SkillContext", target: Fighter) -> float:
        """What ChangeDefenceModifier effects add to one hit's DEF modifier (phase DEFENCE_CHANGE_PHASE): the hit's own
        skill's effects tied to that hit effect (Back to the Abyss: another -25% when the target is a boss, so 50% in
        all as its text says), then the dealer's passives for the hit's effect kind (Helmsmasher: 50% chance of -25%;
        Slayer: -30% on AoE hits). Each needs its condition and its chance roll. In a recorded Clan Boss fight Back to
        the Abyss's first two hits, before anything else was on the boss, came to 0.99 and 1.18 of a crit with those
        ignores (Helmsmasher counted at its average). A formula the simulator can't read adds nothing and is reported."""
        actor = context.actor
        changes: list[tuple[dict[str, Any], str, float]] = []
        if effect.get("id") is not None and not context.passive:
            changes += [(e, context.skill.name, context.skill.chance_bonus) for e in context.skill.effects
                        if e.get("kind") == DEFENCE_CHANGE_KIND and not e.get("passive")
                        and (e.get("relation") or {}).get("effect_id") == effect["id"]]
        for passive in actor.passives:
            relation = passive.get("relation") or {}
            kinds = relation.get("kinds") or []
            if (passive["kind"] != DEFENCE_CHANGE_KIND or DEFENCE_CHANGE_PHASE not in (relation.get("phases") or [])
                    or (kinds and effect["kind"] not in kinds) or not self.passive_active(actor, passive)
                    or relation.get("effect_id") not in (None, effect.get("id"))):
                continue
            changes.append((passive, f"passive {passive.get('skill_name')}", passive.get("chance_bonus") or 0.0))
        total = 0.0
        for change, name, bonus in changes:
            resolver = Resolver(self, actor, target, context, related_effect=effect, related_producer=actor,
                                relation_target=target, passive=change if change.get("passive") else None)
            try:
                if change.get("condition") and not formula.run(change["condition"], resolver):
                    continue
                value = formula.run(change.get("multiplier") or "0", resolver)
            except formula.Unsupported as missing:
                self.sim.miss(actor, f"{name}: {DEFENCE_CHANGE_KIND} uses {missing.name}")
                continue
            except formula.FormulaError:
                self.sim.miss(actor, f"{name}: {DEFENCE_CHANGE_KIND} formula")
                continue
            chance = change.get("chance")
            if chance is not None and self.rng.random() >= min(chance + bonus, 1.0):
                continue
            total += value
        return total

    def teammates(self, target: Fighter, dealer: Fighter | None) -> list[Fighter]:
        """The living teammates of a hit's target, other than the target and the dealer: bystanders to the hit."""
        return [f for f in self.fighters if f.alive and f.side == target.side and f is not target and f is not dealer]

    def passive_active(self, owner: Fighter, passive: dict[str, Any]) -> bool:
        """False for a copy of an only-one-per-team skill (ONLY_ONE_TEXT) whose owner isn't its first living holder, and
        for a skill whose partner (PARTNER_TEXT, partner_ids) isn't on its owner's team. A dead partner counts: the text
        asks only that it be on the same team, and the data's own partner check (AllyTeamContainsHero) counted a dead
        one in a recorded fight (Cimmerian Connection revived Conan with Valeria dead). No recorded fight had a dead
        partner of a skill gated by its text."""
        partners = passive.get("partner_ids")
        if partners is not None and not any(f.side == owner.side and f.type_id in partners for f in self.fighters):
            return False
        if not passive.get("only_one"):
            return True
        holders = [f for f in self.fighters if f.side == owner.side and f.alive and any(
            p.get("only_one") and p.get("skill_name") == passive.get("skill_name") for p in f.passives)]
        return not holders or min(holders, key=lambda f: f.slot) is owner

    def status_multiplier(self, actor: Fighter, target: Fighter, effect: dict[str, Any], context: "SkillContext") -> float:
        """StatusChangeDamageMultiplierProcessor (0x182DDA400): every status on the target or the attacker whose own
        effect is a damage multiplier (Weaken, Strengthen, ...) multiplies the hit's base value by its formula when its
        condition holds, so several such statuses multiply. Block Damage skips them; here it leaves nothing to multiply."""
        factor = 1.0
        for holder, other in ((target, actor), (actor, target)):
            for status in holder.statuses:
                factor *= self.one_status_multiplier(status, holder, other, actor, effect, context)
        return factor

    def one_status_multiplier(self, status: Status, holder: Fighter, other: Fighter, actor: Fighter, effect: dict[str, Any],
                              context: "SkillContext") -> float:
        definition = self.sim.status_types.get(status.name)
        if definition is None:
            return self.sim.fallback_multiplier(status, holder is not actor)
        own = definition.get("effect") or {}
        if own.get("kind") not in rules.STATUS_MULTIPLIER_KINDS or not own.get("multiplier"):
            return 1.0
        kinds = (own.get("relation") or {}).get("kinds") or []
        if kinds and effect["kind"] not in kinds:
            return 1.0
        resolver = Resolver(self, holder, other, context, related_effect=effect, related_producer=actor,
                            owner_produces=holder is actor)
        condition = own.get("condition")
        try:
            if not condition:
                # Without a condition, a damage-taken status changes only the damage its holder takes.
                if own["kind"] not in DAMAGE_TAKEN_KINDS:
                    self.sim.miss(holder, f"{status.name}: {own['kind']} without a condition")
                    return 1.0
                if holder is actor:
                    return 1.0
            elif not formula.run(condition, resolver):
                return 1.0
            return formula.run(own["multiplier"], resolver)
        except (formula.Unsupported, formula.FormulaError) as error:
            self.sim.miss(holder, f"{status.name}: formula uses {getattr(error, 'name', None) or 'unreadable text'}")
            return self.sim.fallback_multiplier(status, holder is not actor)

    def status_reduction(self, target: Fighter, aoe: bool, kind: str) -> float:
        factor, missing = rules.status_reduction({s.name for s in target.statuses}, aoe, kind, self.sim.status_factors)
        for name in missing:
            self.sim.miss(target, f"{name}: damage factor isn't in the knowledge file")
        return factor

    def passive_damage(self, actor: Fighter, target: Fighter, amount: float, effect: dict[str, Any] | None,
                       scales_by_hp: bool, related_status: str | None = None, kind: str = "Damage",
                       phase: str | None = None, dealer_changes: bool = True, detonated: bool = False) -> float:
        """Passive damage changes (DAMAGE_CHANGE_KINDS): the dealer's on damage it deals (conditions that name
        isOwnerProduceRelatedEffect), then the target's on damage it takes (the rest), then those of the target's
        teammates whose condition asks whether the target is their ally (BYSTANDER_MARK: Stoneguard's 15% for allies)
        or that are aimed at the hit's target (aimed_at_hit_target: For My Sins). A change is the dealer's when its
        condition asks isOwnerProduceRelatedEffect itself (OUTGOING_MARK), not its negation. A change that grows with a
        count stops at its skill text's "stacks up to N%" (stack_cap).
        A passive whose relation lists effect kinds changes only those: a hit is Damage, Poison ContinuousDamage, HP
        Burn AoEContinuousDamage. `phase` runs only the changes of that phase (DAMAGE_PHASES) on the hit's value at that
        point; without it every change runs in one pass, for damage over time, which has nothing between the phases.
        `dealer_changes` False skips the dealer's own changes (reflected damage). On the receiving side the same change
        (same kind, formula, condition, kinds and phase) counts once per hit however many teammates carry it: each
        Hydra head's "all Hydra Heads take 10% less from AoE" is one 10%, not 10% per head (assumed from the game text;
        the recorded fights don't log the change and are too noisy to settle it)."""
        owners = [(actor, True, False)] if dealer_changes else []
        owners.append((target, False, False))
        owners += [(ally, False, True) for ally in self.teammates(target, actor)]
        taken: set[tuple[Any, ...]] = set()
        for owner, outgoing, bystander in owners:
            if owner is None:
                continue
            for passive in owner.passives:
                if passive["kind"] not in DAMAGE_CHANGE_KINDS or not passive.get("multiplier"):
                    continue
                if not self.passive_active(owner, passive):
                    continue
                if phase is not None and damage_phase(passive) != phase:
                    continue
                kinds = (passive.get("relation") or {}).get("kinds") or []
                if kinds and kind not in kinds:
                    continue
                condition = passive.get("condition") or "1"
                if bool(OUTGOING_MARK.search(condition)) != outgoing:
                    continue
                if bystander and not asks_if_ally(condition) and not aimed_at_hit_target(passive):
                    continue
                same = (passive["kind"], passive["multiplier"], condition, tuple(sorted(kinds)), damage_phase(passive))
                if not outgoing and same in taken:
                    continue
                resolver = Resolver(self, owner, target if outgoing else actor, None, damage=amount, related_effect=effect,
                                    related_status=related_status, scales_by_hp=scales_by_hp,
                                    related_producer=actor, owner_produces=outgoing, relation_target=target,
                                    detonated=detonated, passive=passive)
                try:
                    if formula.run(condition, resolver):
                        change = formula.run(passive["multiplier"], resolver)
                        cap = passive.get("stack_cap")
                        if cap is not None and COUNT_MARK.search(passive["multiplier"]):
                            # A change that grows with a count stops at the text's cap: For My Sins at 15% of the
                            # base value (two recorded Clan Boss fights fit a 15% cut from the 15th turn on).
                            change = max(min(change, cap * amount), -cap * amount)
                        amount += change
                        if not outgoing:
                            taken.add(same)
                except formula.Unsupported as missing:
                    self.sim.miss(owner, f"passive {passive.get('skill_name')}: uses {missing.name}")
                except formula.FormulaError:
                    self.sim.miss(owner, f"passive {passive.get('skill_name')}: formula")
        return max(amount, 0.0)

    def receive_fixed(self, target: Fighter, producer: Fighter | None, amount: float, related_status: str,
                      scales_by_hp: bool, detonated: bool = False) -> float:
        """Damage over time: no DEF, no hit type, no variance; the target's damage caps still apply. Poison
        Sensitivity on the target then adds its share of the capped damage (recorded Clan Boss fights: 5% ticks of
        50,000 became 62,500 under the 25% one). `detonated`: activated statuses (relatedEffectWasDetonated)."""
        kind = "AoEContinuousDamage" if status_family(related_status) == "Burn" else "ContinuousDamage"
        amount = self.passive_damage(producer, target, amount, None, scales_by_hp=scales_by_hp, related_status=related_status,
                                     kind=kind, detonated=detonated) if producer is not None else amount
        amount += self.sensitivity(target, producer, amount, kind, related_status)
        return self.receive(target, producer, amount)

    def sensitivity(self, target: Fighter, producer: Fighter | None, amount: float, kind: str, related_status: str) -> float:
        """What statuses on the target whose own effect is POISON_SENSITIVITY_KIND add to damage over time of a kind
        their relation names: their formula on the damage after the caps (CALCULATED_DMG, phase BeforeDamageDealt)."""
        added = 0.0
        for status in target.statuses:
            own = (self.sim.status_types.get(status.name) or {}).get("effect") or {}
            if own.get("kind") != POISON_SENSITIVITY_KIND or not own.get("multiplier"):
                continue
            kinds = (own.get("relation") or {}).get("kinds") or []
            if kinds and kind not in kinds:
                continue
            resolver = Resolver(self, target, producer, None, damage=amount, related_status=related_status,
                                related_producer=producer, owner_produces=False, relation_target=target)
            try:
                if formula.run(own.get("condition") or "1", resolver):
                    added += formula.run(own["multiplier"], resolver)
            except (formula.Unsupported, formula.FormulaError) as error:
                self.sim.miss(target, f"{status.name}: formula uses {getattr(error, 'name', None) or 'unreadable text'}")
        return added

    def activate_poisons(self, effect: dict[str, Any], context: "SkillContext", targets: list[Fighter],
                         chance: float | None, notes: list[str]) -> None:
        """DetonateContinuousDamage: every Poison on the target deals all its remaining ticks now and is removed. In
        recorded Clan Boss fights each activation was one damage line of (turns left summed over the Poisons) x the
        capped tick, Poison Sensitivity included, credited to the placer of the oldest Poison, and no Poison was left
        afterwards; HP Burns on the boss stayed. The game's caps read the same sum (TotalTurnLeftForEffectOfKindOnOwner
        when relatedEffectWasDetonated). A skill whose text names no [Poison] (Forest Fire activates HP Burn) is
        reported instead. ACTIVATION_GATE: the text's "under N or more debuffs", counted when the effect runs. A
        chance, when the effect has one, is rolled per target. The targets it reaches are what RelationTarget means to
        effects tied to it (Deadly Catalyst's Block Revive on those it killed)."""
        actor, text = context.actor, context.skill.description or ""
        if "[Poison]" not in text:
            self.sim.miss(actor, f"{context.skill.name}: DetonateContinuousDamage of statuses other than Poison")
            return
        gate = ACTIVATION_GATE.search(text)
        reached = context.reached.setdefault(effect["id"], []) if effect.get("id") is not None else []
        for target in targets:
            poisons = [s for s in target.statuses if s.name in POISON]
            if not target.alive or not poisons:
                continue
            if gate and target.count_of(False) < int(gate.group(1)):
                continue
            if chance is not None and self.rng.random() >= chance:
                continue
            context.went_off = True
            amount = sum(target.max_hp * POISON[s.name] * max(s.turns, 0) for s in poisons)
            first = poisons[0]
            dealt = self.receive_fixed(target, first.producer, amount, related_status=first.name, scales_by_hp=False,
                                       detonated=True)
            gone = {id(s) for s in poisons}
            target.statuses = [s for s in target.statuses if id(s) not in gone]
            reached.append(target)
            notes.append(f"poison activation {round(dealt)}")
            self.settle_deaths()

    def receive_not_a_hit(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        """Damage that isn't a hit and isn't damage over time either (a status's own damage: Fire Mark). Here it is
        received as any damage; encounters that count hits (the Hydra's Wrath) leave it out, as they do damage over
        time."""
        return self.receive(target, dealer, amount)

    def receive(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        if target.has("BlockDamage"):
            return 0.0
        amount = self.absorb(target, dealer, amount)
        protector = next((s for s in target.statuses if status_family(s.name) == "ShareDamage" and s.producer and s.producer.alive
                          and s.producer is not target), None)
        if protector is not None:
            shared = amount * status_share(protector.name)
            amount -= shared
            self.reduce_hp(protector.producer, dealer, shared)
        return self.reduce_hp(target, dealer, amount)

    def absorb(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        """The target's absorbing buffs (ABSORBING_STATUSES, in that order) take what they can of the damage; one emptied
        is removed. Returns the damage left for HP. A Cocoon's share scores for its dealer (score_absorbed). A fighter
        already down (0 HP, waiting for its hit's passives) absorbs nothing."""
        if not target.alive or target.hp <= 0:
            return amount
        for name in ABSORBING_STATUSES:
            holder = next((s for s in target.statuses if s.name == name), None)
            if holder is None or holder.value <= 0 or amount <= 0:
                continue
            absorbed = min(holder.value, amount)
            holder.value -= absorbed
            amount -= absorbed
            if name in SCORING_ABSORBERS:
                self.score_absorbed(target, dealer, absorbed, name)
            if holder.value <= 0:
                target.statuses.remove(holder)
        return amount

    def score_absorbed(self, target: Fighter, dealer: Fighter | None, amount: float, status: str) -> None:
        """Damage a status absorbed that the game still counts as dealt (Cocoon, the Hydra's Digestion)."""
        if dealer is not None and dealer.side != target.side and amount > 0:
            dealer.damage_dealt += amount

    def reduce_hp(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        if amount <= 0 or not target.alive:
            return 0.0
        floor = 1.0 if target.has("Unkillable") else 0.0
        if target.is_boss:
            floor = 0.0
        before = target.hp
        target.hp = max(target.hp - amount, floor)
        # Damage counts in full against the Clan Boss: the score is damage dealt, not HP lost.
        dealt = amount if target.is_boss else before - target.hp
        if dealer is not None and dealer.side != target.side:
            dealer.damage_dealt += dealt
        if target.hp <= 0 and not target.is_boss:
            if target.dies_after_hit:
                self.pending_deaths.append((target, dealer))
            else:
                self.die(target, dealer)
        if target.is_boss:
            target.hp = target.max_hp
        return dealt

    def encounter_value(self, name: str, owner: Fighter) -> float | None:
        """Formula names only one kind of encounter knows (the Chimera's Trials); None for the rest."""
        return None

    def encounter_call(self, name: str, args: list[Any], resolver: "Resolver") -> float | None:
        """Formula functions only one kind of encounter knows (Hunger counters, Trials); None for the rest."""
        return None

    def settle_deaths(self) -> None:
        """Kills the fighters whose death waited for their hit's passives (dies_after_hit), unless healed meanwhile."""
        pending, self.pending_deaths = self.pending_deaths, []
        for target, dealer in pending:
            if target.alive and target.hp <= 0:
                self.die(target, dealer)

    def die(self, target: Fighter, dealer: Fighter | None) -> None:
        revive = next((s for s in target.statuses if status_family(s.name) == "ReviveOnDeath"), None)
        if revive is not None:
            target.statuses = []
            target.hp = target.max_hp * 0.3
            # A revive as the data's relations name it (ReviveOnDeath): its listeners on the holder go off.
            context = SkillContext(actor=revive.producer or target, skill=Skill("P", revive.name, 0, 0, 0, None,
                                                                                [REVIVE_ON_DEATH]),
                                   chosen=target, passive=True)
            self.after_revive(REVIVE_ON_DEATH, context, [target], [])
            return
        target.alive = False
        target.hp = 0.0
        target.stamina = 0
        self.died_this_turn.append(target)
        # Revives on death (REVIVE_ON_DEATH_PHASES): the dying one's own first, then every other fighter's, its statuses
        # still on (a Block Revive stops its own). One that brings the dying one back saves it: in recorded fights none
        # of 10 passive self-revives was logged as a death.
        for fighter in [target] + [f for f in self.fighters if f is not target]:
            self.fire(fighter, REVIVE_ON_DEATH_PHASES, [], other=target, as_target=fighter is target)
        if target.alive:
            return
        target.statuses = []
        self.deaths.append({"champion": target.name, "boss_turn": self.boss_turns(), "by": dealer.name if dealer else None})
        for fighter in self.fighters:
            self.fire(fighter, DEATH_PHASES, [], kinds={"Damage"}, other=target, as_target=fighter is target)

    def boss_turns(self) -> int:
        return next((f.turns_taken for f in self.fighters if f.is_boss), 0)

    def heal(self, target: Fighter, amount: float) -> float:
        if not target.alive or amount <= 0 or target.has("BlockHeal"):
            return 0.0
        before = target.hp
        target.hp = min(target.hp + amount, target.max_hp)
        return target.hp - before

    # Buffs and debuffs

    def place_status(self, status: dict[str, Any], buff: bool, chance: float | None, context: "SkillContext",
                     target: Fighter, notes: list[str], counted: bool = True, moved: bool = False) -> None:
        """`moved`: a status taken from another holder (a transfer, a steal) keeps the turns it had left; no duration
        change of the one moving it applies."""
        name = status["name"]
        actor = context.actor
        # Debuff odds are reported for the player's team only, on enemies: the boss's own debuffs aren't counted, nor
        # (`counted`) debuffs a transfer moves, nor one a champion places on its own side (Wintry Wind's Freeze on its
        # revived owner).
        tally = (self.tallies.setdefault(name, Tally())
                 if not buff and actor.side == "team" and target.side != actor.side and counted else None)
        if tally:
            tally.attempted += 1
        if chance is not None and self.rng.random() >= chance:
            if tally:
                tally.missed_chance += 1
            return
        context.went_off = True
        if not buff:
            if any(name.startswith(prefix) for prefix in target.immune) or target.has("BlockDebuff"):
                if tally:
                    tally.blocked += 1
                return
            unresistable = (bool(status.get("unresistable_condition")) or target.side == actor.side
                            or "cannot be resisted" in (context.skill.description or ""))
            if not unresistable and rules.is_resisted(actor.stat("accuracy"), target.stat("resistance"), self.rng):
                if tally:
                    tally.resisted += 1
                notes.append(f"{target.name} resists {name}")
                return
            if target.count_of(False) >= self.sim.constants["max_applied_debuff_effects"]:
                return
            if tally:
                tally.landed += 1
        else:
            if target.has("BlockBuffs"):
                return
            if target.count_of(True) >= self.sim.constants["max_applied_buff_effects"]:
                return
        turns = int(status.get("turns") or 0)
        if turns > 0 and not moved:
            turns += self.duration_bonus(name, buff, context, target, notes)
        value = 0.0
        if name in ABSORBING_STATUSES:
            value = self.absorb_value(name, context, target)
        # HP Burn (stack_count 1) merges like any status that doesn't stack apart: recorded fights never showed two on one
        # fighter (2,621 fighter snapshots under a Burn, 52 placements onto a burning fighter); the Burn kept the longer
        # duration, and the one placed by another champion passed to the new placer.
        existing = next((s for s in target.statuses if s.name == name and not self.sim.stacks_apart(name)), None)
        # A counterattack's status on the champion whose turn it is skips that turn's countdown too: in recorded Clan
        # Boss fights Ezio's counter placed Decrease DEF 60% (2 turns) on the Demon Lord during its turn 15 times, and
        # the boss still had all 2 turns of it (3 with Master Hexer) at the next turn, one at 1 turn refreshed included.
        # So does any status placed or refreshed on the fighter whose turn it is, by anyone, the holder included. In three
        # recorded Hydra fights the Head of Torment's passive placed True Fear (1 turn) on a champion attacking it during
        # that champion's turn 81 times, and all 81 still had their turn after it (17 of them already had True Fear). In
        # recorded Clan Boss and Hydra fights a champion refreshing its own Perfect Veil in its turn kept both turns 140
        # times in 140, and its own Reduce Damage Taken at 1 turn went back to 2 or 3 in 20 of 21.
        on_turn_owner = target is self.turn_owner
        if existing is not None:
            existing.turns = max(existing.turns, turns)
            existing.value = max(existing.value, value)
            existing.producer = actor
            existing.fresh = existing.fresh or on_turn_owner
        else:
            # One placed during someone else's turn counts down at the end of its holder's next turn.
            target.statuses.append(Status(name, turns, actor, buff, value, fresh=on_turn_owner))
        notes.append(f"{name} on {target.name}")

    def duration_bonus(self, name: str, buff: bool, context: "SkillContext", target: Fighter, notes: list[str]) -> int:
        """Turns the placer's duration changes add to a status it places (EffectDurationModifier on
        AfterStatusEffectToApplySelected): each one whose scope (duration_scope) and condition fit rolls its chance on
        its own for each status placed. In a recorded Clan Boss fight Lasting Gifts (30%) left 18 of 62 [Strengthen]
        buffs Masahiro placed at 3 turns instead of 2, and Master Hexer (30%) 11 of 51 of Xenomorph's [Poison] debuffs
        at 3; Fire Mark, which Master Hexer's condition leaves out, kept its 2 turns all 6 times."""
        owner = context.actor
        bonus = 0
        for passive in owner.passives:
            if passive["kind"] != DURATION_KIND or DURATION_PHASE not in ((passive.get("relation") or {}).get("phases") or []):
                continue
            if passive.get("extends") != ("buff" if buff else "debuff") or not self.passive_active(owner, passive):
                continue
            if passive.get("condition"):
                try:
                    resolver = Resolver(self, owner, target, context, related_status=name, relation_target=target)
                    # The owner places this status, so it produced it, also from a passive set off by a hit on it.
                    resolver.owner_produces, resolver.related_producer = True, owner
                    if not formula.run(passive["condition"], resolver):
                        continue
                except (formula.Unsupported, formula.FormulaError):
                    self.sim.miss(owner, f"passive {passive.get('skill_name')}: condition {passive['condition']}")
                    continue
            chance = passive.get("chance")
            if chance is not None and self.rng.random() >= chance:
                continue
            try:
                extra = int(float(passive.get("multiplier") or 0))
            except ValueError:
                self.sim.miss(owner, f"passive {passive.get('skill_name')}: duration change {passive.get('multiplier')}")
                continue
            if extra:
                bonus += extra
                notes.append(f"{passive.get('skill_name')}: {name} +{extra} turn")
        return bonus

    def absorb_value(self, name: str, context: "SkillContext", target: Fighter) -> float:
        """What an absorbing buff (ABSORBING_STATUSES) holds as placed: the formula of the skill's effect placing it."""
        for effect in context.skill.effects:
            if effect["kind"] == "ApplyBuff" and any(s["name"] == name for s in effect.get("statuses") or []) and effect.get("multiplier"):
                return self.value(effect, context, target) or 0.0
        return 0.0

    def resisted(self, actor: Fighter, target: Fighter, what: str) -> bool:
        tally = self.tallies.setdefault(what, Tally()) if actor.side == "team" else Tally()
        tally.attempted += 1
        if rules.is_resisted(actor.stat("accuracy"), target.stat("resistance"), self.rng):
            tally.resisted += 1
            return True
        tally.landed += 1
        return False


def booked_bonuses(skill: dict[str, Any], skill_id: Any, levels: dict[str, Any]) -> list[dict[str, Any]]:
    """The level bonuses a champion's books unlock on a skill; with no skill levels known, all of them."""
    level = int(levels.get(str(skill_id), len(skill.get("level_bonuses") or []) + 1 if not levels else 1))
    return (skill.get("level_bonuses") or [])[: max(level - 1, 0)]


def damage_phase(passive: dict[str, Any]) -> str:
    """The phase a passive damage change runs in: the one its relation names, or its kind's when the knowledge file has none."""
    named = (passive.get("relation") or {}).get("phases") or []
    return next((phase for phase in DAMAGE_PHASES if phase in named), DAMAGE_CHANGE_KINDS[passive["kind"]])


def stamina_change(text: str | None, current: int, full: int, relation: int | None = None,
                   changed: int | None = None) -> int | None:
    """A Turn Meter effect's amount (raw): a share of a full meter, of the target's meter, of the relation target's
    (`relation`: given only when the effect's target is the relation target), or of the change the skill's latest Turn
    Meter effect made (`changed`, signed: a reduction is negative, so -CHANGED_STAMINA_AMOUNT gives back what it took).
    None when the formula is another shape or names a value it isn't given."""
    if not text:
        return None
    compact = text.replace(" ", "")
    for variable, basis in (("MAX_STAMINA", full), ("TRG_STAMINA", current), ("REL_TRG_STAMINA", relation),
                            ("CHANGED_STAMINA_AMOUNT", changed)):
        match = re.fullmatch(rf"(-)?(?:([\d.]+)\*)?{variable}(?:\*([\d.]+))?", compact)
        if match:
            if basis is None:
                return None
            amount = mul(basis, to_raw(float(match.group(2) or match.group(3) or 1)))
            return -amount if match.group(1) else amount
    return None


def hit_settings(params: dict[str, Any], actor: Fighter, target: Fighter) -> tuple[int, str | None]:
    """DamageCalculator.SetHitModifiers: the affinity relation and hit type an effect's damage_params give its hits; the
    hit type is None when it has to be rolled. Fixed damage is always a neutral, normal hit. Otherwise a relation or hit
    type of the effect's own replaces the real one, each without changing the other."""
    if params.get("is_fixed"):
        return 0, rules.NORMAL
    relation = params.get("element_relation")
    if relation is None:
        relation = rules.element_relation(actor.affinity, target.affinity)
    return relation, params.get("hit_type")


def defence_modifier(params: dict[str, Any], actor: Fighter, target: Fighter, changes: float = 0.0) -> float:
    """DamageContext's constructor, for a Damage effect: the effect's own change to the target's DEF, then less the
    attacker's IGNORE DEF when the target is on the other team (BattleHero.IsEnemyTo). The setter keeps each of the two
    results between -1 (all DEF ignored) and 0, so an effect can't raise DEF and take back part of the IGNORE DEF.
    `changes`: what ChangeDefenceModifier effects add later in the hit (Battle.defence_changes), through the same
    setter (assumed: the game code for that step isn't read)."""
    def clamp(value: float) -> float:
        return min(max(value, -1.0), 0.0)

    own = clamp(params.get("defence_modifier") or 0.0)
    modifier = clamp(own - actor.stats.get("ignore_defence", 0.0)) if actor.side != target.side else own
    return clamp(modifier + changes) if changes else modifier


def removal_count(effect: dict[str, Any], skill: Skill, present: int) -> int:
    """How many buffs or debuffs a RemoveBuff / RemoveDebuff takes: UnapplyStatusEffectParams.Count when the knowledge
    file has it (0 or less meaning all; assumed), else all when the skill's text says "all", else one. The effect's own
    count is the times it runs, always 1 in the game data, not the number removed."""
    count = (effect.get("params") or {}).get("UnapplyStatusEffectParams.Count")
    if count is not None:
        return present if int(count) <= 0 else min(int(count), present)
    text = (skill.description or "").lower()
    return present if re.search(r"remov\w* all\b", text) else min(1, present)


def hit_before(effect: dict[str, Any], effects: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The hit of the same skill a debuff transfer goes off before (relation phase BeforeEffectProcessed), if any."""
    relation = effect.get("relation") or {}
    if effect.get("kind") != "TransferDebuff" or BEFORE_HIT_PHASE not in (relation.get("phases") or []):
        return None
    return next((e for e in effects if e.get("kind") == "Damage" and e.get("id") is not None
                 and e.get("id") == relation.get("effect_id")), None)


def before_hit_order(effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A skill's effects in play order: a debuff transfer tied to a hit before it comes just ahead of that hit."""
    early = [e for e in effects if hit_before(e, effects) is not None]
    ordered: list[dict[str, Any]] = []
    for effect in effects:
        if any(e is effect for e in early):
            continue
        ordered += [e for e in early if hit_before(e, effects) is effect]
        ordered.append(effect)
    return ordered


def only_reaches_the_revived(skill: Skill) -> bool:
    """Whether every effect of the skill but its revives lands only on the allies a revive brought back: aimed at
    RelationTarget (or RelationTargetDuplicates) with its relation naming a revive, or an effect so tied (Glorious
    Return's Turn Meter and Shield). An effect on its producer or on all allies (Lifestream's Extra Turn and buffs, Rise
    From Ash's Extra Turn) is not tied, even when its relation names the revive."""
    tied_ids = {e["id"] for e in skill.effects if e["kind"] == "Revive" and e.get("id") is not None}
    tied: list[dict[str, Any]] = []
    grown = True
    while grown:
        grown = False
        for e in skill.effects:
            if e["kind"] == "Revive" or any(e is t for t in tied):
                continue
            if e.get("target") in RELATION_TARGETS and (e.get("relation") or {}).get("effect_id") in tied_ids:
                tied.append(e)
                if e.get("id") is not None:
                    tied_ids.add(e["id"])
                grown = True
    return all(e["kind"] in ("Revive", "ActionForVisualization") or any(e is t for t in tied) for e in skill.effects)


def default_priority(skills: list[Skill]) -> list[str]:
    """Newest cooldown skill first (A4, A3, A2), revives after the other cooldown skills, then A1."""
    revives = {s.label for s in skills if "Revive" in s.kinds()}
    return [s.label for s in sorted(skills, key=lambda s: (s.cooldown == 0, s.label in revives, -int(s.label[1:])))]


@dataclass
class SkillContext:
    actor: Fighter
    skill: Skill
    chosen: Fighter | None
    relation_targets: list[Fighter] = field(default_factory=list)
    last_hit: str | None = None
    passive: bool = False  # a passive's effect: it doesn't set off further passives
    owner_produces: bool = True  # the passive's owner caused what set it off (False: it was on the receiving end)
    related_effect: dict[str, Any] | None = None
    fired: set[tuple[str, Any]] = field(default_factory=set)  # unique passive effects already set off by this skill
    removed: int = 0  # buffs or debuffs this skill has removed so far (removedEffectsCount)
    # Targets an effect other than a hit reached, by its effect id: what RelationTarget means to effects tied to it
    # (Deadly Catalyst's Block Revive follows its Poison activation, not its hit).
    reached: dict[Any, list[Fighter]] = field(default_factory=dict)
    dealt: float | None = None  # a hit-phase passive: the damage of the hit that set it off (DEALT_DMG)
    relation_target: Fighter | None = None  # a hit-phase passive: the target of the hit that set it off
    hit_value: float | None = None  # a hit-phase passive: that hit's value before DEF and damage-taken changes
    went_off: bool = False  # an effect got past its condition and chance roll: starts a blessing's cooldown
    # The Turn Meter changes (raw, signed) each of the skill's Turn Meter effects made, by effect id: one per fighter it
    # reached, 0 for one it resisted or missed (CHANGED_STAMINA_AMOUNT of an effect related to it).
    stamina_changes: dict[Any, list[int]] = field(default_factory=dict)


class Resolver:
    """Gives the game's formula names their values for one effect: the dealer (owner), the target, the skill."""

    def __init__(self, battle: Battle, owner: Fighter, target: Fighter | None, context: SkillContext | None,
                 damage: float | None = None, related_effect: dict[str, Any] | None = None, related_status: str | None = None,
                 scales_by_hp: bool = False, related_producer: Fighter | None = None, owner_produces: bool = True,
                 relation_target: Fighter | None = None, detonated: bool = False,
                 passive: dict[str, Any] | None = None, effect: dict[str, Any] | None = None):
        self.battle = battle
        # The effect whose condition this is, when known: once-a-turn effects are recorded under its id (unique_key).
        self.effect = effect
        # The passive effect whose formula this is, when known (its set's sameSkillCount).
        self.passive = passive
        # Damage from activated (detonated) statuses: relatedEffectWasDetonated, which the Clan Boss's caps read.
        self.detonated = detonated
        # The target of the hit or effect that set a passive off, when known; else the Resolver's target stands in.
        self.relation_target = relation_target
        self.owner = owner
        self.target = target
        self.context = context
        self.damage = damage
        self.related_effect = related_effect
        self.related_status = related_status
        self.scales_by_hp = scales_by_hp
        self.related_producer = related_producer
        self.owner_produces = owner_produces
        if context is not None:
            self.related_effect = related_effect if related_effect is not None else context.related_effect
            self.owner_produces = owner_produces and context.owner_produces
            # A passive set off on its owner's receiving end: the one who caused it is the relation producer.
            if self.related_producer is None and context.passive and not context.owner_produces:
                self.related_producer = context.chosen
            if self.relation_target is None:
                self.relation_target = context.relation_target

    def value(self, name: str) -> float:
        owner, target = self.owner, self.target
        if name in FORMULA_STATS:
            return owner.stat(FORMULA_STATS[name]) if name != "HP" else owner.max_hp
        if name.startswith("B_") and name[2:] in FORMULA_STATS and name != "B_HP":
            # The owner's own base stat: its battle stat before statuses and stat changes, as the percent statuses take
            # their share of. Tholin's 0.05*B_ATK per Back to the Abyss hit (capped at 50%) fit a recorded Clan Boss
            # fight's 56 hits as 5% of his 4,771 battle ATK (median 1.18 of the prediction early, 1.24 from the cap
            # on); as 5% of his 1,674 calculated base it left the hits growing to 1.58 of it.
            key = FORMULA_STATS[name[2:]]
            return owner.stats[key] + owner.destroyed.get(key, 0.0)
        if name.startswith("TRG_") and target is not None:
            key = name[4:]
            if key in FORMULA_STATS:
                return target.stat(FORMULA_STATS[key]) if key != "HP" else target.max_hp
            if key == "B_HP":
                return target.base.get("health", target.max_hp)
            if key.startswith("B_") and key[2:] in FORMULA_STATS and target is owner:
                return self.value(key)  # a formula's owner as its own target: the same stat as its B_ name
            if key.startswith("B_") and key[2:] in FORMULA_STATS:
                return target.base.get(FORMULA_STATS[key[2:]], 0.0)
            if key == "HP_PERC":
                return target.hp / target.max_hp  # a share, 0 to 1, as the game data compares it (HP_PERC>0.5)
            if key == "CUR_HP":
                return target.hp
            if key == "DSTR_HP":
                return 0.0  # MAX HP destruction isn't simulated, so nothing is ever destroyed
            if key == "STAMINA":
                return target.stamina / ONE
            if key == "BUFF_COUNT":
                return target.count_of(True)
            if key == "DEBUFF_COUNT":
                return target.count_of(False)
        simple = {
            "CUR_HP": lambda: owner.hp,
            "HP_PERC": lambda: owner.hp / owner.max_hp,
            "MAX_STAMINA": lambda: self.battle.sim.to_turn / ONE,
            "OWNERS_TURN_NUMBER": lambda: owner.turns_taken,
            "DMG_MUL": lambda: self.damage if self.damage is not None else 0.0,
            "isCritical": lambda: float(self.context is not None and self.context.last_hit == rules.CRITICAL),
            "isOwnersTurn": lambda: float(self.battle.turn_owner is None or self.battle.turn_owner is owner),
            "isAllyTurn": lambda: float(self.battle.turn_owner is not None and self.battle.turn_owner is not owner
                                        and self.battle.turn_owner.side == owner.side),
            "relatedEffectWasDetonated": lambda: float(self.detonated),
            "relatedEffectWasRedirected": lambda: 0.0,
            "reletionEffectScalesByTargetHp": lambda: float(self.scales_by_hp),
            "isOwnerProduceRelatedEffect": lambda: float(self.owner_produces),
            # A teammate's passive set off by a hit on another ally is on neither end of it.
            "ownerIsRelatedEffectTarget": lambda: float(self.relation_target is owner if self.relation_target is not None
                                                        else not self.owner_produces),
            "REL_PRODUCER_RARITY": lambda: float(self.related_producer.rarity if self.related_producer else 0),
            "relatedEffectId": lambda: float((self.related_effect or {}).get("id") or 0),
            "relatedStatusEffectTypeId": lambda: float(status_code(self.related_status)) if self.related_status else 0.0,
            "relationAppliesControlEffect": lambda: float(self.related_status in CONTROL_STATUSES),
            "aliveEnemiesCount": lambda: sum(1 for f in self.battle.fighters if f.side != owner.side and f.alive),
            "deadAlliesCount": lambda: sum(1 for f in self.battle.fighters if f.side == owner.side and not f.alive),
            "producerIsDead": lambda: float(self.battle.is_dead(owner)),
            "ownerIsDead": lambda: float(self.battle.is_dead(owner)),
            "didProducerDieThisTurn": lambda: float(any(f is owner for f in self.battle.died_this_turn)),
            # The owner's whole team, the dead included (Headsman's Return: "3 or fewer total Champions on the team").
            "AllyTeamMembersCount": lambda: float(sum(1 for f in self.battle.fighters if f.side == owner.side)),
            "targetIsBoss": lambda: float(target is not None and target.boss),
            "CALCULATED_DMG": lambda: self.damage if self.damage is not None else 0.0,
            "DEALT_DMG": lambda: self.dealt(),
            "BUFF_COUNT": lambda: float(owner.count_of(True)),
            "DEBUFF_COUNT": lambda: float(owner.count_of(False)),
            "removedEffectsCount": lambda: float(self.context.removed if self.context is not None else 0),
            "enemiesWithoutBuffsCount": lambda: float(sum(1 for f in self.battle.fighters
                                                          if f.side != owner.side and f.alive and not f.count_of(True))),
            "ownersLevel": lambda: float(owner.level),
            "producerIsRelatedEffectTarget": lambda: self.value("ownerIsRelatedEffectTarget"),
            "relatedEffectIsAoe": lambda: float((self.related_effect or {}).get("target") in AOE_TARGETS),
            "relationDamageIsNotHit": lambda: float(self.related_status is not None),
            "relationProducerIsBoss": lambda: float(self.related_producer is not None and self.related_producer.boss),
            "RelationProducerBuffCount": lambda: self.call("RelationProducerBuffCount", []),
            # The simulator plays no ally attacks (TeamAttack), so no hit comes from one. Counterattacks it plays: a
            # passive's hit belongs to one while it is being played (passives go off as the hit lands).
            "effectThatCausedRelationSkillKindId": lambda: 0.0,
            "TeamAttack_KindId": lambda: float(status_code("TeamAttack_KindId")),
            "relatedEffectIsInCounterattack": lambda: float(self.battle.countering is not None),
            "isAlreadyCounterattack": lambda: float(self.battle.countering is not None),
            "relatedSkillSource": lambda: self.skill_source(),
            HERO_SKILL_SOURCE: lambda: float(status_code(HERO_SKILL_SOURCE)),
            "canUniqueApplyForTurn": lambda: float(self.unique_key("turn") not in self.battle.unique_applied),
            # Once per skill use; the set clears every turn, and the passives using it fire at most once per turn.
            "canUniqueApplyForSkill": lambda: float(self.unique_key("skill") not in self.battle.unique_applied),
            "heroKilledByProducer": lambda: float(target is not None and not target.alive),
            "sameRelationProducerDamageCount": lambda: self.hits_from_producer(),
            "sameSkillCount": lambda: self.same_skill_count(),
            "relationProducerIsMinion": lambda: self.producer_is_minion(),
            "ownersDoubleAscendLevel": lambda: float(owner.awakening),
            "ownerId": lambda: self.fighter_id(owner, "ownerId"),
            "targetId": lambda: self.fighter_id(target, "targetId"),
            # The skill whose use set off a status's own effect (Fire Mark): who used it, and whether it is A1.
            "skillProducerId": lambda: self.fighter_id(self.used_skill_context("skillProducerId").actor, "skillProducerId"),
            "skillIsDefault": lambda: float(self.used_skill_context("skillIsDefault").skill.label == "A1"),
            # Of the skill uses an effect causes, the simulator plays counterattacks only (no ally attacks).
            "skillCausedByEffect": lambda: float(self.battle.countering is not None),
            "relationSkillId": lambda: float(self.used_skill_context("relationSkillId").skill.skill_id),
            # A hero skill's effect, or any effect a passive reacts to (Swift Justice: a Stun it placed), set this off,
            # so there is a relation; with no skill use and no such effect (a turn's start) there is none.
            "thereIsNoRelation": lambda: float(self.related_effect is None
                                               and (self.context is None or self.context.passive)),
        }
        if name in simple:
            return simple[name]()
        relation = self.relation_value(name)
        if relation is not None:
            return relation
        own = self.battle.encounter_value(name, owner)
        if own is not None:
            return own
        if name in KIND_GROUPS or name in POISON:
            return float(status_code(name))
        raise formula.Unsupported(name)

    def relation_value(self, name: str) -> float | None:
        """Names about the hit or effect that set a passive off. The Resolver's target is that effect's target: a
        passive's RelationTarget, or the hit's target when a damage passive is weighed."""
        owner = self.owner
        if name == "canUniqueApplyForTargetCurrentTurn":
            # Keyed by the effect's own target, as apply_effect records it.
            if self.target is None:
                raise formula.Unsupported(name)
            return float(self.unique_key(self.target.name) not in self.battle.unique_applied)
        target = self.relation_target if self.relation_target is not None else self.target
        if name == "canUniqueApplyForRelationTargetCurrentTurn":
            # Once a turn for each target of the hits that set it off (Monster Hunter's 5% Turn Meter: in a recorded Clan
            # Boss fight it went off once in each of Tholin's turns with an AoE hit on the boss, 21 times, also in turns
            # with two AoE skills or a skill hitting twice), as apply_effect records it.
            if target is None:
                raise formula.Unsupported(name)
            return float(self.unique_key(RELATION_TARGET_SCOPE + target.name) not in self.battle.unique_applied)
        if name in ("relationTargetIsAlly", "relationTargetIsBoss", "REL_TRG_HP", "REL_TRG_CUR_HP", "targetIsDying",
                    "relationTargetIsDead"):
            if target is None:
                raise formula.Unsupported(name)
            if name == "relationTargetIsAlly":
                return float(target.side == owner.side)
            if name == "relationTargetIsBoss":
                return float(target.boss)
            if name == "REL_TRG_HP":
                return target.max_hp
            if name == "REL_TRG_CUR_HP":
                return target.hp
            return float(not target.alive or target.hp <= 0)  # targetIsDying, relationTargetIsDead
        if name == "RelationTargetCocoonValue":
            # What the relation target's Cocoon still holds (Yannica's Elven Judgment adds 15% of it to her hit).
            if target is None:
                raise formula.Unsupported(name)
            return sum(s.value for s in target.statuses if s.name == "Cocoon" and s.value > 0)
        if name == "relationProducerIsAlly":
            producer = self.related_producer or (owner if self.owner_produces else None)
            if producer is None:
                raise formula.Unsupported(name)
            return float(producer.side == owner.side)
        return None

    def fighter_id(self, fighter: Fighter | None, name: str) -> float:
        """A fighter's id in formulas (`name`: ownerId, targetId, skillProducerId): its place in the battle, from 1."""
        if fighter is None:
            raise formula.Unsupported(name)
        return float(next(index for index, f in enumerate(self.battle.fighters, start=1) if f is fighter))

    def used_skill_context(self, name: str) -> SkillContext:
        """The skill use a status's own effect reacts to (for the formula name `name`); a passive's stand-in skill is
        not one."""
        if self.context is None or self.context.passive:
            raise formula.Unsupported(name)
        return self.context

    def skill_source(self) -> float:
        """relatedSkillSource for a passive set off by an effect of a skill use (a hit): that skill is a champion's or
        boss's own (Hero_Skill). An effect of a passive (a reflect's follow-up, a mastery's hit) isn't told apart."""
        if (self.context is None or not self.context.passive or self.related_effect is None
                or self.related_effect.get("passive")):
            raise formula.Unsupported("relatedSkillSource")
        return float(status_code(HERO_SKILL_SOURCE))

    def hits_from_producer(self) -> float:
        """sameRelationProducerDamageCount: the hits the owner took from this hit's dealer before this one (Delay
        Death: 0.75% less per hit)."""
        if self.related_producer is None:
            raise formula.Unsupported("sameRelationProducerDamageCount")
        return float(self.battle.hits_taken.get((id(self.owner), id(self.related_producer)), 0))

    def same_skill_count(self) -> float:
        """sameSkillCount: how many times the owner has this set skill, one per complete set (Defiant's 2-piece -15%
        from AoE: two sets of 2, -30%)."""
        count = (self.passive or {}).get("same_skill_count")
        if count is None:
            raise formula.Unsupported("sameSkillCount")
        return float(count)

    def producer_is_minion(self) -> float:
        """relationProducerIsMinion: no champion and no boss is a minion; other enemies aren't told apart."""
        producer = self.related_producer
        if producer is None or (producer.side != "team" and not producer.boss):
            raise formula.Unsupported("relationProducerIsMinion")
        return 0.0

    def dealt(self) -> float:
        """DEALT_DMG: the damage of the hit that set off a hit-phase passive."""
        if self.context is None or self.context.dealt is None:
            raise formula.Unsupported("DEALT_DMG")
        return float(self.context.dealt)

    def unique_key(self, scope: str) -> tuple[str, Any, str]:
        """The key an effect that applies once per turn (per target, or per turn as a whole) is recorded under: the id of
        the effect whose condition this is, as apply_effect records it (else the skill's first effect: a passive's own)."""
        if self.effect is not None:
            effect_id = self.effect.get("id")
        else:
            effect_id = self.context.skill.effects[0].get("id") if self.context and self.context.skill.effects else None
        return (self.owner.name, effect_id, scope)

    def call(self, name: str, args: list[Any]) -> float:
        def has(fighter: Fighter | None, kind: Any) -> float:
            families = KIND_GROUPS.get(str(kind))
            if fighter is None or families is None:
                raise formula.Unsupported(f"{name}({kind})")
            return float(any(status_family(s.name) in families or s.name in families for s in fighter.statuses))

        if name == "TargetHasEffectOfKind":
            return has(self.target, args[0])
        if name == "RelationTargetHasEffectOfKind":
            return has(self.relation_target if self.relation_target is not None else self.target, args[0])
        if name in ("ProducerHasEffectOfKind", "OwnerHasEffectOfKind"):
            return has(self.owner, args[0])
        if name == "RelationProducerHasEffectOfKind":
            return has(self.related_producer or (self.target if not self.owner_produces else self.owner), args[0])
        if name in ("AllyTeamContainsHero", "AllyTeamHeroCountWithId"):
            # A hero id is its champion's type id without the last digit (AllyTeamContainsHero(10900) is Valeria, type
            # 10905); the owner and the dead count. A recorded fight: Cimmerian Connection (AllyTeamContainsHero(10900))
            # revived Conan with Valeria on his team, dead.
            try:
                wanted = int(float(args[0]))
            except (TypeError, ValueError, IndexError):
                raise formula.Unsupported(name) from None
            count = sum(1 for f in self.battle.fighters if f.side == self.owner.side and hero_id(f.type_id) == wanted)
            return float(count > 0) if name == "AllyTeamContainsHero" else float(count)
        if name == "TargetHasEffectOfType":
            if self.target is None:
                raise formula.Unsupported(name)
            return float(any(s.name == str(args[0]) for s in self.target.statuses))
        if name == "EffectsAppliedOnTargetCountOfKind":
            families = KIND_GROUPS.get(str(args[0]))
            if self.target is None or families is None:
                raise formula.Unsupported(f"{name}({args[0]})")
            return float(sum(1 for s in self.target.statuses if status_family(s.name) in families or s.name in families))
        if name == "RelationProducerBuffCount":
            producer = self.related_producer or (self.target if not self.owner_produces else self.owner)
            if producer is None:
                raise formula.Unsupported(name)
            return float(producer.count_of(True))
        if name == "TotalTurnLeftForEffectOfKindOnOwner":
            families = KIND_GROUPS.get(str(args[0]))
            if families is None:
                raise formula.Unsupported(f"{name}({args[0]})")
            return float(sum(max(s.turns, 0) for s in self.owner.statuses if status_family(s.name) in families or s.name in families))
        if name == "HeroCounterWithId":
            # A numbered counter on the formula's owner (SetHeroCounter's target is its producer). Once a reset couldn't
            # tell which counter it sets, none of the owner's are trusted.
            if UNKNOWN_HERO_COUNTER in self.owner.counters:
                raise formula.Unsupported(name)
            return float(self.owner.counters.get(f"hero:{int(self.argument(args[0]))}", 0.0))
        if name == "TargetHasEffectOfKindPlacedByProducer":
            # The owner's own status of that kind on the target (Caustic Blood's Poison, Creeping Petrify's HP Burn).
            families = KIND_GROUPS.get(str(args[0]))
            if self.target is None or families is None:
                raise formula.Unsupported(f"{name}({args[0]})")
            return float(any((status_family(s.name) in families or s.name in families) and s.producer is self.owner
                             for s in self.target.statuses))
        if name == "RelationAppliesEffectOfKind":
            # The status being placed (a duration change's related status) is of that kind.
            families = KIND_GROUPS.get(str(args[0]))
            if self.related_status is None or families is None:
                raise formula.Unsupported(f"{name}({args[0]})")
            return float(status_family(self.related_status) in families or self.related_status in families)
        if name == "ABS":
            return abs(float(args[0]))
        if name == "TargetCounterWithId":
            # The counter on the effect's target. In a damage change (a passive's own Resolver) that is the champion hit,
            # whose counter For My Sins reads; everywhere else it is the Resolver's target, the effect's own target
            # (Losan's counter is set and checked on the attacker, not on the champion it hit).
            damage_change = self.passive is not None and self.relation_target is not None
            holder = self.relation_target if damage_change else self.target
            if holder is None:
                raise formula.Unsupported(name)
            return float(holder.counters.get(str(args[0]), 0.0))
        if name == "EffectUsedByAllyTeamCountWholeBattleWithId":
            return float(self.battle.effect_uses.get((self.owner.side, int(self.argument(args[0]))), 0))
        if name == "EnemyTeamAppliedEffectsTotalCountOfKind":
            families = KIND_GROUPS.get(str(args[0]))
            if families is None:
                raise formula.Unsupported(f"{name}({args[0]})")
            return float(sum(1 for f in self.battle.fighters if f.side != self.owner.side for s in f.statuses
                             if status_family(s.name) in families or s.name in families))
        own = self.battle.encounter_call(name, args, self)
        if own is not None:
            return own
        raise formula.Unsupported(name)

    def argument(self, arg: Any) -> float:
        """A call's argument: numbers come as they are, names (heroIdWithHungerCounter) are looked up."""
        return float(arg) if isinstance(arg, (int, float)) else self.value(str(arg))


def status_code(name: str) -> int:
    """A stable number standing in for a status kind in formula comparisons (relatedStatusEffectTypeId==X)."""
    return sum((index + 1) * ord(char) for index, char in enumerate(name))


class Simulator:
    """Builds fighters from the knowledge file and the account, runs battles, and sums them up."""

    def __init__(self, knowledge: Any, roster: dict[str, Any]):
        self.knowledge = knowledge
        self.roster = roster
        battle = knowledge.raw.get("battle") or {}
        self.by_tick = to_raw(battle.get("stamina_by_tick") or 0.07)
        self.to_turn = to_raw(battle.get("stamina_to_turn") or 100)
        self.constants, self.assumed_constants = rules.gameplay_constants(battle)
        self.status_types: dict[str, dict[str, Any]] = knowledge.raw.get("status_effects") or {}
        self.status_factors = {name: (d.get("damage_factors") or {}) for name, d in self.status_types.items()}
        self.status_types_error: str | None = knowledge.raw.get("status_effects_error")
        self.fallback_statuses: set[str] = set()
        self.area = CLAN_BOSS_AREA
        self.missing: dict[str, set[str]] = {}
        self.notes: list[str] = []

    def fallback_multiplier(self, status: Status, on_target: bool) -> float:
        """Weaken or Strengthen without its effect type in the knowledge file: the share in its name, on damage taken."""
        sign = FALLBACK_DAMAGE_TAKEN.get(status_family(status.name))
        if sign is None or not on_target:
            return 1.0
        self.fallback_statuses.add(status.name)
        return 1 + sign * status_share(status.name)

    def stacks_apart(self, name: str) -> bool:
        """Whether copies of a status sit side by side rather than merge into one: its type's stack_count above 1 in
        the game data (Poison and Bomb 10, HP Burn 1). Without status types, Poison only."""
        own = (self.status_types.get(name) or {}).get("effect") or {}
        if own.get("stack_count") is not None:
            return int(own["stack_count"]) > 1
        return name in POISON

    def miss(self, fighter: Fighter, what: str) -> None:
        self.missing.setdefault(fighter.name, set()).add(what)

    # Clan Boss

    def clan_boss_stage(self, difficulty: str, affinity: str) -> dict[str, Any]:
        region = next((r for r in self.knowledge.raw.get("regions") or [] if r.get("id") == CLAN_BOSS_REGION), None)
        if region is None:
            raise BattleError("The knowledge file has no Clan Boss. Run refresh_knowledge with RAID open.")
        tier = next((t for t in CLAN_BOSS_TIERS if t.lower() == difficulty.replace(" ", "").replace("-", "").lower()), None)
        if tier is None:
            raise BattleError(f"Unknown Clan Boss difficulty '{difficulty}'. Use one of: {', '.join(CLAN_BOSS_TIERS)}.")
        stages = [s for stages in region["difficulties"].values() for s in stages]
        group = [s for s in stages if (s["number"] - 1) // 4 == CLAN_BOSS_TIERS.index(tier)]
        for stage in group:
            enemy = stage["enemies"][0]
            if (self.knowledge.types.get(enemy["type_id"]) or {}).get("affinity", "").lower() == affinity.lower():
                return {"stage": stage, "tier": tier}
        raise BattleError(f"No {affinity} Clan Boss at {tier}. Affinities: Void, Magic, Force, Spirit.")

    def boss_fighter(self, stage: dict[str, Any], stats_override: dict[str, float] | None) -> Fighter:
        enemy = stage["enemies"][0]
        boss_type = self.knowledge.types.get(enemy["type_id"]) or {}
        stats = dict(stats_override or enemy.get("stats") or {})
        if not stats:
            raise BattleError("This knowledge file has no boss stats yet (it predates the battle simulator). Run "
                              "refresh_knowledge with RAID open; the Agent must be able to read the game (run it the same "
                              "way as refresh_account).")
        for key in STAT_KEYS:
            stats.setdefault(key, 0.0)
        skills = self.skills_for(boss_type, {}, enemy.get("name") or "Boss")
        fighter = Fighter(boss_type.get("name") or "Boss", "enemy", 1, enemy["type_id"], boss_type.get("affinity"),
                          rarity_number(boss_type.get("rarity")), dict(stats), dict(stats), skills,
                          self.passives_for(boss_type), is_boss=True, priority=list(CLAN_BOSS_PRIORITY))
        fighter.immune = self.immunities(boss_type)
        fighter.base["health"] = (boss_type.get("base_stats") or {}).get("health", stats["health"]) * 15
        return fighter

    def immunities(self, champion_type: dict[str, Any]) -> set[str]:
        immune: set[str] = set()
        for skill_id in champion_type.get("skill_ids") or []:
            description = (self.knowledge.skills.get(str(skill_id)) or {}).get("description") or ""
            # Only the "Immune to ..." sentences: the same text often names statuses it merely weakens.
            sentences = re.findall(r"immune to[^.]*", description, flags=re.IGNORECASE)
            for word, families in IMMUNITY_WORDS.items():
                if any(word in sentence for sentence in sentences):
                    immune.update(families)
        return immune

    # Player's team

    def team_fighters(self, team: list[dict[str, Any]], max_size: int = 5) -> list[Fighter]:
        if not team:
            raise BattleError("Give the team's champions, leader first.")
        if len(team) > max_size:
            raise BattleError(f"A team here has at most {max_size} champions.")
        members = []
        for slot, entry in enumerate(team, start=1):
            entry = entry if isinstance(entry, dict) else {"champion": str(entry)}
            members.append((slot, entry, self.roster_champion(str(entry.get("champion") or ""))))
        leader_type = self.knowledge.types.get(members[0][2]["type_id"]) or {}
        auras = [a for a in leader_type.get("leader_skills") or [] if aura_applies(a, self.area)]
        area_bonuses = self.area_bonuses()
        fighters = []
        for slot, entry, champion in members:
            champion_type = self.knowledge.types.get(champion["type_id"]) or {}
            calculated = champion.get("calculated_stats") or {}
            total = dict(calculated.get("precise") or calculated.get("total") or {})
            base = dict(calculated.get("base") or {})
            if "speed" not in total or "health" not in total:
                raise BattleError(f"{champion['name']} has no calculated stats. Refresh the account first.")
            for aura in auras:
                key = aura_stat(aura.get("stat"))
                if key is None or not aura_reaches(aura, champion_type):
                    continue
                total[key] = total.get(key, 0) + (aura["amount"] if aura.get("absolute") else base.get(key, 0) * aura["amount"])
            for key, bonus in area_bonuses.items():
                total[key] = total.get(key, 0) + area_bonus_amount(key, bonus, base)
            for key in STAT_KEYS:
                total.setdefault(key, 0.0)
            skills = self.skills_for(champion_type, champion.get("skill_levels") or {}, champion["name"])
            fighter = Fighter(champion["name"], "team", slot, champion["type_id"], champion_type.get("affinity"),
                              rarity_number(champion_type.get("rarity")), base, total, skills,
                              self.passives_for(champion_type, champion.get("skill_levels") or {})
                              + self.mastery_passives(champion) + self.set_passives(champion)
                              + self.blessing_passives(champion))
            fighter.awakening = int(champion.get("awakening_level") or 0)
            fighter.priority = self.labels(fighter, entry.get("priority"))
            fighter.never = set(self.labels(fighter, entry.get("never"), add_a1=False))
            fighter.delays = {label: int(turns) for label, turns in (entry.get("delay") or {}).items()}
            # Older knowledge files have no set skills; Lifesteal's 30% then stands in for its skill.
            fighter.lifesteal = 0.3 if not self.knowledge.raw.get("set_skills") and any(
                s.get("active") and s.get("name") == "Lifesteal" for s in calculated.get("sets") or []) else 0.0
            self.flag_unmodelled(fighter, champion, champion_type)
            fighters.append(fighter)
        return fighters

    def area_bonuses(self) -> dict[str, dict[str, Any]]:
        """The account's area bonuses (observatory) for this fight's area: stat -> {value, absolute}. The account data
        holds the level per stat and location, the knowledge file the value per level (its area_bonuses table)."""
        levels = (self.roster.get("area_bonuses") or {}).get(self.area) or {}
        levels = {stat: int(level) for stat, level in levels.items() if level}
        if not levels:
            return {}
        table = (self.knowledge.raw.get("area_bonuses") or {}).get(self.area)
        if table is None:
            self.missing.setdefault("Area bonus", set()).add(
                f"{self.area} area bonus ({', '.join(sorted(levels))}): this knowledge file predates area bonus values; "
                "run refresh_knowledge")
            return {}
        bonuses = {}
        for stat, level in levels.items():
            key, values = aura_stat(stat), table.get(stat) or []
            if key is None or level > len(values):
                self.missing.setdefault("Area bonus", set()).add(f"{self.area} {stat} area bonus level {level}")
                continue
            bonuses[key] = values[level - 1]
        return bonuses

    def roster_champion(self, reference: str) -> dict[str, Any]:
        key = reference.strip().lower()
        if not key:
            raise BattleError("Each team member needs a champion name or id.")
        champions = self.roster.get("champions") or []
        match = next((c for c in champions if str(c.get("id")) == key), None)
        if match:
            return match
        named = [c for c in champions if (c.get("name") or "").lower() == key] or [
            c for c in champions if key in (c.get("name") or "").lower()]
        if not named:
            raise BattleError(f"No owned champion called '{reference}'.")
        if len({c["name"] for c in named}) > 1:
            raise BattleError(f"'{reference}' matches {', '.join(sorted({c['name'] for c in named})[:8])}. Use the full name.")
        return sorted(named, key=lambda c: (-c.get("stars", 0), -c.get("level", 0), -c.get("awakening_level", 0)))[0]

    def labels(self, fighter: Fighter, requested: list[str] | None, add_a1: bool = True) -> list[str]:
        if not requested:
            return []
        known = {s.label for s in fighter.skills}
        by_name = {s.name.lower(): s.label for s in fighter.skills}
        order = []
        for item in requested:
            text = str(item).strip()
            label = text.upper() if text.upper() in known else by_name.get(text.lower())
            if not label:
                raise BattleError(f"{fighter.name} has no skill '{item}'. Skills: {', '.join(f'{s.label} {s.name}' for s in fighter.skills)}.")
            order.append(label)
        if add_a1 and "A1" not in order:
            order.append("A1")
        return order

    def skills_for(self, champion_type: dict[str, Any], levels: dict[str, Any], owner: str) -> list[Skill]:
        skills, index = [], 0
        for skill_id in champion_type.get("skill_ids") or []:
            skill = self.knowledge.skills.get(str(skill_id))
            if not skill or not skill.get("name") or is_passive_skill(skill):
                continue
            index += 1
            bonuses = booked_bonuses(skill, skill_id, levels)
            booked = sum(int(round(b["value"])) for b in bonuses if b["type"] == "Cooldown")
            skills.append(Skill(
                f"A{index}", skill["name"], int(skill_id), max((skill.get("cooldown") or 0) - booked, 0),
                int(skill.get("start_cooldown") or 0), skill.get("targets"), skill.get("effects") or [],
                damage_bonus=sum(b["value"] for b in bonuses if b["type"] == "Damage"),
                chance_bonus=sum(b["value"] for b in bonuses if b["type"] == "EffectChance"),
                description=skill.get("description") or ""))
        return skills

    def passives_for(self, champion_type: dict[str, Any], levels: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """A kit's passive effects. With a champion's skill `levels`, each carries its skill's booked EffectChance
        (Caustic Blood booked: 25% + 10% + 15%), as an active skill does; without them (bosses) none."""
        passives = []
        for skill_id in champion_type.get("skill_ids") or []:
            skill = self.knowledge.skills.get(str(skill_id)) or {}
            passive_skill = bool(skill) and is_passive_skill(skill)
            only_one = ONLY_ONE_TEXT in (skill.get("description") or "").lower()
            bonus = 0.0 if levels is None else sum(
                b["value"] for b in booked_bonuses(skill, skill_id, levels) if b["type"] == "EffectChance")
            effects = skill.get("effects") or []
            for effect, while_dead in zip(effects, works_while_dead(effects)):
                if passive_skill or effect.get("passive"):
                    passives.append({**effect, **text_settings(effect, skill), "skill_name": skill.get("name"),
                                     "only_one": only_one, "chance_bonus": bonus, "while_dead": while_dead,
                                     **self.revive_on_death_settings(effect, skill, skill_id, levels)})
        # A stat change that grows on the owner takes its cap from whichever skill's text names it (OWN_STAT_TEXT).
        caps = {stat.upper(): int(cap) / 100 for skill_id in champion_type.get("skill_ids") or []
                for stats, cap in OWN_STAT_TEXT.findall((self.knowledge.skills.get(str(skill_id)) or {}).get("description") or "")
                for stat in re.split(r" and ", stats, flags=re.IGNORECASE)}
        for passive in passives:
            stat = CHANGED_STAT.search(passive.get("multiplier") or "") if passive["kind"] == "PassiveChangeStats" else None
            # Toshiro's growth reads TRG_B_ATK on himself (target Producer): his own stat too.
            own = stat and (not stat.group(0).startswith("TRG_") or passive.get("target") in OWN_TARGETS)
            if own and stat.group(1) in caps:
                passive["stat_cap"] = caps[stat.group(1)]
        return passives

    def revive_on_death_settings(self, effect: dict[str, Any], skill: dict[str, Any], skill_id: Any,
                                 levels: dict[str, Any] | None) -> dict[str, Any]:
        """A revive on death's skill cooldown, less the cooldown its books take off (Pyre: 6, 5 booked), and the
        champion its text says must be on the team (PARTNER_TEXT; partner_ids, the type ids of that name). Recorded
        fights: 11 of the 12 such revives that went off put their skill on its full cooldown in the snapshot after
        (Pyre 5, Unkillable 3 in 5, Withstand 8, Unbending 5, Abominable Snogryn 3, Cimmerian Connection 3 in 2). Giving
        All's one stayed at 0 for the 14 turns its owner then lay dead; it still gets its cooldown here, as no field of
        the data sets it apart from the rest (assumptions). None went off at the 8 deaths of holders with the skill on
        cooldown."""
        if not is_revive_on_death(effect):
            return {}
        settings: dict[str, Any] = {}
        booked = 0 if levels is None else sum(int(round(b["value"])) for b in booked_bonuses(skill, skill_id, levels)
                                              if b["type"] == "Cooldown")
        cooldown = max(int(skill.get("cooldown") or 0) - booked, 0)
        if cooldown:
            settings.update(skill_cooldown=cooldown, cooldown_skill_id=int(skill_id))
        partner = PARTNER_TEXT.search(skill.get("description") or "")
        if partner:
            name = partner.group(1).strip().lower()
            settings["partner_ids"] = {type_id for type_id, kind in self.knowledge.types.items()
                                       if (kind.get("name") or "").lower() == name}
        return settings

    def mastery_passives(self, champion: dict[str, Any]) -> list[dict[str, Any]]:
        """The champion's masteries that do something in battle: each is a skill with the mastery's id."""
        passives = []
        for mastery in champion.get("masteries") or []:
            skill = self.knowledge.skills.get(str(mastery))
            for effect in (skill or {}).get("effects") or []:
                passives.append({**effect, **text_settings(effect, skill or {}),
                                 "skill_name": (skill or {}).get("name") or f"Mastery {mastery}", "mastery": str(mastery)})
        return passives

    def set_passives(self, champion: dict[str, Any]) -> list[dict[str, Any]]:
        """Skills the champion's complete artifact sets grant: a plain set's once its pieces are on, a series set's for the
        highest piece count reached. A plain set's skill counts once per complete set (sameSkillCount: 4 Defiant
        pieces are two sets); a series set's once."""
        set_skills = self.knowledge.raw.get("set_skills") or {}
        passives = []
        for item in (champion.get("calculated_stats") or {}).get("sets") or []:
            pieces = int(item.get("pieces") or 0)
            granted = [g for g in set_skills.get(item.get("set") or "") or [] if g["pieces"] <= pieces]
            if not granted or not item.get("active"):
                continue
            chosen = granted[-1:] if item.get("series") else granted[:1]
            for grant in chosen:
                skill = self.knowledge.skills.get(str(grant["skill_id"])) or {}
                count = 1 if item.get("series") else max(pieces // max(int(grant["pieces"]), 1), 1)
                for effect in skill.get("effects") or []:
                    passives.append({**effect, "skill_name": f"{item.get('name')} set", "set": item.get("set"),
                                     "same_skill_count": count})
        return passives

    def blessing_passives(self, champion: dict[str, Any]) -> list[dict[str, Any]]:
        """The blessing's skill for the highest awakening grade the champion has reached that grants one (assumed: the
        game builds the blessing skill server-side, so the grade rule isn't read from code)."""
        grades = (self.knowledge.raw.get("blessing_skills") or {}).get(str(champion.get("blessing_id") or ""))
        reached = [g for g in grades or [] if g["grade"] <= int(champion.get("awakening_level") or 0)]
        if not reached:
            return []
        skill_id = int(reached[-1]["skill_id"])
        skill = self.knowledge.skills.get(str(skill_id)) or {}
        name = skill.get("name") or f"Blessing {champion.get('blessing_id')}"
        # One skill may serve every grade, its effects split by ownersDoubleAscendLevel (Brimstone: 15% to 100%).
        return [{**effect, "skill_name": name, "blessing": True, "blessing_skill_id": skill_id,
                 "blessing_cooldown": int(skill.get("cooldown") or 0)} for effect in skill.get("effects") or []]

    def flag_unmodelled(self, fighter: Fighter, champion: dict[str, Any], champion_type: dict[str, Any]) -> None:
        for passive in fighter.passives:
            kind = passive["kind"]
            if passive.get("stack_cap_unclear"):
                self.miss(fighter, f"passive {passive.get('skill_name')}: stacking cap (the text's cap isn't clearly this "
                                   "damage change's; left uncapped)")
            if kind in ("ChangeDamageMultiplier", "ChangeCalculatedDamage", "PassiveBlockDebuff", "PassiveBlockEffect"):
                continue
            if kind == "ExcludeHitType" and passive.get("excluded_hit"):
                continue
            if in_calculated_stats(passive):
                continue  # its stat bonus is already in the calculated stats
            if own_battle_bonus(passive):
                self.miss(fighter, f"passive {passive.get('skill_name')}: PassiveChangeStats (a stat bonus that depends "
                                   "on the battle)")
                continue
            phases = set((passive.get("relation") or {}).get("phases") or [])
            if kind == DEFENCE_CHANGE_KIND and DEFENCE_CHANGE_PHASE in phases:
                continue  # read by each hit (Battle.defence_changes)
            if kind == DURATION_KIND and DURATION_PHASE in phases and passive.get("extends"):
                continue  # read as each status is placed (Battle.duration_bonus)
            if ungated_steal(passive):
                self.miss(fighter, f"passive {passive.get('skill_name')}: StealBuff (what sets it off or limits it is "
                                   "only in the skill text)")
                continue
            if kind == "ActivateSkill" and passive.get("target") not in ACTIVATE_OWNER_TARGETS:
                self.miss(fighter, f"passive {passive.get('skill_name')}: ActivateSkill on {passive.get('target')}")
                continue
            if kind == "ActivateSkill" and not any(s.name == passive.get("activated_skill") for s in fighter.skills):
                self.miss(fighter, f"passive {passive.get('skill_name')}: ActivateSkill (its text names no skill of the kit)")
                continue
            if kind in TRIGGERED_KINDS and phases & HANDLED_PHASES:
                continue
            if kind in TRIGGERED_KINDS and not phases:
                why = "no trigger in this knowledge file"
            elif kind in TRIGGERED_KINDS:
                # A part on a phase the simulator doesn't play (For My Sins' reset between Rounds): only that part.
                why = f"{kind} on {', '.join(sorted(phases))} (that phase isn't simulated)"
            else:
                why = kind
            self.miss(fighter, f"passive {passive.get('skill_name')}: {why}")
        set_skills = self.knowledge.raw.get("set_skills") or {}
        for item in (champion.get("calculated_stats") or {}).get("sets") or []:
            if not (item.get("active") and item.get("skill_effect")):
                continue
            if not set_skills and item.get("name") != "Lifesteal":
                self.miss(fighter, f"{item.get('name')} set effect (this knowledge file predates set skills; run refresh_knowledge)")
            elif set_skills and not set_skills.get(item.get("set") or ""):
                self.miss(fighter, f"{item.get('name')} set effect")
        if champion.get("blessing_id") and not self.knowledge.raw.get("blessing_skills"):
            self.miss(fighter, "blessing (this knowledge file predates blessing skills; run refresh_knowledge)")
        masteries = [str(m) for m in champion.get("masteries") or []]
        if masteries and not any(m in self.knowledge.skills for m in masteries):
            self.miss(fighter, "masteries (this knowledge file predates their export; run refresh_knowledge)")

    # Runs

    def fresh_copy(self, templates: list[Fighter]) -> list[Fighter]:
        fighters = []
        for template in templates:
            fighter = Fighter(**{**template.__dict__, "stats": dict(template.stats), "base": dict(template.base),
                                 "cooldowns": {s.label: s.start_cooldown for s in template.skills}, "statuses": [],
                                 "hp": template.stats["health"], "stamina": 0, "turns_taken": 0, "alive": True,
                                 "damage_dealt": 0.0, "counters": {}, "destroyed": {}, "passive_cooldowns": {},
                                 "stat_changes": {}})
            fighters.append(fighter)
        return fighters

    def coverage(self, fighter: Fighter) -> float:
        effects = [e for s in fighter.skills for e in s.effects] + fighter.passives
        if not effects:
            return 1.0
        missing = self.missing.get(fighter.name, set())
        unsupported = sum(1 for e in effects if e["kind"] not in SUPPORTED_KINDS)
        flagged = len(missing)
        return round(max(0.0, 1 - (unsupported + 0.5 * flagged) / (len(effects) + 0.5 * flagged)), 2)


def aura_stat(stat: str | None) -> str | None:
    return {"Health": "health", "Attack": "attack", "Defence": "defence", "Speed": "speed", "Resistance": "resistance",
            "Accuracy": "accuracy", "CriticalChance": "critical_chance", "CriticalDamage": "critical_damage",
            "IgnoreDefence": "ignore_defence"}.get(stat or "")


def area_bonus_amount(key: str, bonus: dict[str, Any], base: dict[str, Any]) -> float:
    """An area bonus as stat points: absolute values add as they are; a percent value is a share of the base stat for
    HP, ATK, DEF, SPD, RES and ACC, and adds as it is for the fractional stats (C.RATE, C.DMG, ignore DEF), the same
    rule as the champion's other stat bonuses (Great Hall, blessings)."""
    value = float(bonus.get("value") or 0)
    if bonus.get("absolute") or key not in BASE_SCALED_STATS:
        return value
    return float(base.get(key, 0)) * value


def aura_reaches(aura: dict[str, Any], champion_type: dict[str, Any]) -> bool:
    if aura.get("affinity") and champion_type.get("affinity") != aura["affinity"]:
        return False
    if aura.get("faction") and champion_type.get("faction") != aura["faction"]:
        return False
    return True


def rarity_number(rarity: str | None) -> int:
    return {"Common": 1, "Uncommon": 2, "Rare": 3, "Epic": 4, "Legendary": 5, "Mythical": 6}.get(rarity or "", 0)


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(int(round(share * (len(ordered) - 1))), len(ordered) - 1)
    return ordered[index]


def simulate_clan_boss(knowledge: Any, roster: dict[str, Any], team: list[dict[str, Any]], difficulty: str = "Nightmare",
                       affinity: str = "Void", runs: int = DEFAULT_RUNS, seed: int = 1,
                       boss_turn_limit: int = DEFAULT_BOSS_TURN_LIMIT, boss_stats: dict[str, float] | None = None,
                       label: str | None = None) -> dict[str, Any]:
    """Plays one team against the Clan Boss `runs` times (seeds seed..seed+runs-1) and sums up the results."""
    sim = Simulator(knowledge, roster)
    found = sim.clan_boss_stage(difficulty, affinity)
    boss = sim.boss_fighter(found["stage"], boss_stats)
    team_templates = sim.team_fighters(team)
    runs = max(1, min(int(runs or DEFAULT_RUNS), MAX_RUNS))
    results, timeline = [], []
    for run in range(runs):
        fighters = sim.fresh_copy(team_templates + [boss])
        battle = Battle(sim, fighters, seed + run, record=run == 0)
        results.append(battle.run(boss_turn_limit))
        if run == 0:
            timeline = battle.timeline
    damages = [r["damage"] for r in results]
    tallies: dict[str, Tally] = {}
    for result in results:
        for name, tally in result["tallies"].items():
            total = tallies.setdefault(name, Tally())
            for key in ("attempted", "landed", "resisted", "missed_chance", "blocked"):
                setattr(total, key, getattr(total, key) + getattr(tally, key))
    hits: dict[str, int] = {}
    for result in results:
        for name, count in result["hits"].items():
            hits[name] = hits.get(name, 0) + count
    per_champion = {f.name: round(statistics.mean(r["by_champion"][f.name] for r in results)) for f in team_templates}
    return {
        "team": label or " / ".join(f.name for f in team_templates),
        "encounter": f"Clan Boss {found['tier']} {affinity.title()}",
        "boss": {"name": boss.name, "affinity": boss.affinity, **{k: round(v, 2) for k, v in boss.stats.items() if v}},
        "runs": runs,
        "seed": seed,
        "damage": {
            "mean": round(statistics.mean(damages)),
            "min": min(damages),
            "p10": round(percentile(damages, 0.1)),
            "median": round(statistics.median(damages)),
            "p90": round(percentile(damages, 0.9)),
            "max": max(damages),
        },
        "per_run": damages,
        "boss_turns": {"mean": round(statistics.mean(r["boss_turns"] for r in results), 1),
                       "min": min(r["boss_turns"] for r in results), "max": max(r["boss_turns"] for r in results)},
        "reached_turn_limit": sum(r["reached_limit"] for r in results),
        "damage_by_champion": per_champion,
        "first_death": summarize_deaths(results),
        "debuffs": {name: {"attempted": t.attempted, "landed": t.landed, "resisted": t.resisted,
                           "chance_failed": t.missed_chance, "boss_immune": t.blocked,
                           "resist_rate": round(t.resisted / max(t.attempted - t.missed_chance - t.blocked, 1), 3)}
                    for name, t in sorted(tallies.items())},
        "hit_types": hits,
        "champions": [{
            "champion": f.name,
            "slot": f.slot,
            "affinity": f.affinity,
            "stats": {k: round(f.stats[k], 2) for k in ("health", "attack", "defence", "speed", "accuracy", "resistance",
                                                         "critical_chance", "critical_damage")},
            "skills": [{"skill": f"{s.label} {s.name}", "cooldown": s.cooldown or None} for s in f.skills],
            "priority": f.priority or default_priority(f.skills),
            "coverage": sim.coverage(f),
        } for f in team_templates],
        "timeline": timeline,
        "not_simulated": {name: sorted(items) for name, items in sorted(sim.missing.items())},
        "assumed": assumptions(sim),
    }


def summarize_deaths(results: list[dict[str, Any]]) -> dict[str, Any]:
    firsts = [r["deaths"][0] for r in results if r["deaths"]]
    if not firsts:
        return {"runs_with_a_death": 0}
    return {"runs_with_a_death": len(firsts), "earliest_boss_turn": min(d["boss_turn"] for d in firsts),
            "most_often": statistics.mode(d["champion"] for d in firsts)}


def assumptions(sim: Simulator) -> list[str]:
    notes = [
        "Turn order, damage, DEF, hit types, and resist chances follow the game's code (build 2026-10-19).",
        "The Demon Lord uses A3, A2, A1 in turn (the order of recorded fights; the game data has no start cooldowns) "
        "and picks targets with the Clever brain (damage as a share of HP, affinity, kills, debuffs); the fight ends after its "
        f"{DEFAULT_BOSS_TURN_LIMIT}th turn or when the team is dead. Assumed until checked against logged fights.",
        "Stat buffs and debuffs change the stat by their share of the champion's battle stat (measured for SPD). A stat "
        "decrease that lasts the battle (DestroyStats, Back to the Abyss) adds to them rather than shrinking their share: "
        "assumed, from 23 recorded Demon Lord hits under Decrease ATK that fit adding better (1.03 against 0.92).",
        "Weaken, Strengthen, and other damage-multiplying statuses use each status's own formula from the game and "
        "multiply the hit's base value (game code). Freeze, Invisible against AoE, Stone Skin, and Petrification reduce "
        "damage as the game's DamageReductionByStatusEffects does.",
        "A skill aimed at living enemies (AliveEnemies) doesn't choose a target under Veil or Perfect Veil; its AoE hits "
        "and debuffs still land on them (recorded Clan Boss fights). With every enemy hidden it chooses among all of "
        "them (assumed).",
        "Poison is 5% or 2.5% of max HP at the start of the holder's turn, before the boss's damage caps. An HP Burn "
        "tick at the start of its holder's turn hits the holder and every other living fighter on its side for 3% of "
        "each one's own max HP, each through its own damage caps, shields and Cocoon, credited to the Burn's placer "
        "(recorded fights: all 4 Hydra heads at the 20,000 cap per tick; wave enemies each at 3% of their own max HP). "
        "A fighter holds one HP Burn at most: a new one merges into it, keeping the longer duration. An HP Burn "
        "activated by a skill (one tick out of turn) isn't simulated.",
        "Activating Poison (DetonateContinuousDamage) deals each Poison's remaining ticks at once, capped as one, and "
        "removes them, credited to the placer of the oldest Poison (recorded Clan Boss fights). A gate the skill text "
        "names (Da Vinci's Design: enemies under 4 or more debuffs) is applied from the text; the effect data doesn't "
        "carry it and no recorded activation had fewer than 4.",
        "Passives, masteries included, fire on the battle phases the game's data gives them (after a hit, after a skill, "
        "at turn start or end, on a death); effects they cause don't set off further passives. Artifact set skills run "
        "the same way when the knowledge file has them, and so do blessing skills (the skill for the highest awakening "
        "grade reached; assumed).",
        "A blessing with a cooldown (Brimstone, 4 turns) starts it when one of its effects passes its condition and its "
        "chance roll, landed or resisted; a failed roll leaves it ready for the next hit. It counts down at the start "
        "of its owner's turns, like a skill's (recorded Clan Boss fights).",
        "Fire Mark's own effect deals 25% of its holder's MAX HP to the holder (5% to its allies) after each skill but "
        "A1, credited to its placer even after the placer has died; it isn't a hit. The Demon Lord caps it at 250,000. "
        "In recorded Clan Boss fights each A2 and A3 of the boss under Fire Mark lost exactly 250,000, also while "
        "Brimstone's owner was dead.",
        "A hit also sets off the passives of the target's teammates whose condition asks whether the target is their "
        "ally (Stoneguard's 15% less damage and its reflect), and its teammates' damage changes aimed at whoever is hit "
        "(For My Sins); other passives of a bystander don't react to it.",
        "Some limits are only in the skill text and are read from it: a stacking cap (\"stacks up to 15%\") on a damage "
        "change that grows with a count, the cap and stat of a stat decrease (Back to the Abyss: ATK, 25%), and a "
        "passive that keeps enemies from landing critical hits (Evil's Nightmare).",
        "Reflected damage (PassiveReflectDamage) is fixed, not a hit, and credited to its owner; the Clan Boss's caps "
        "still apply. A reflect onto all enemies reaches only those under an HP Burn its owner placed: Stoneguard's "
        "text says so and a recorded fight showed reflects only while the Geomancer's Burn was on the boss; the effect "
        "data doesn't carry this gate.",
        "A damage change several teammates carry in the same form (the Hydra heads' 10% less from AoE) counts once per "
        "hit, and of a skill only one copy on a team may run (Stoneguard) only the first living holder's works.",
        "A kit's stat change (PassiveChangeStats: Caustic Blood's -20% DEF) adds to the stat on top of the percent "
        "buffs and debuffs, which take their share of the unchanged stat, and ends when its owner dies. A champion's "
        "own B_ATK in such a formula (Tholin's +5% per Back to the Abyss hit, up to the text's 50%) is its battle ATK "
        "before statuses, which fit a recorded Clan Boss fight; the calculated base ATK didn't.",
        "Effects that change a hit's DEF modifier (Back to the Abyss's extra 25% on bosses, Helmsmasher, Slayer) add "
        "to the hit's own ignore-DEF, kept between 0 and all DEF ignored.",
        "Counterattacks (Full Synchronization, Retribution, Counterattack sets and buff) roll on each hit their condition "
        "accepts until one passes, at most one per champion per enemy skill; after that skill the champion uses its A1 "
        "on the attacker without taking a turn, unless dead or stunned (recorded Clan Boss fights). Its debuffs on the "
        "boss don't count down at the end of the boss's turn they land in (recorded). The Counterattack buff counters "
        "every hit from an enemy's skill (assumed from the game data; no recorded fight had it). Counter rolls draw on "
        "the battle's one random stream, so a team with a counter source plays different seeded runs than before "
        "counters were simulated. A counter goes straight at its attacker: nothing redirects it (Mischief's redirect, "
        "Provoke; unverified).",
        "A debuff transfer (Redemptive Fervor: all debuffs from all allies to the target) reads its source and count "
        "from the skill text. Every moved debuff leaves its holder, then lands on the enemy like any debuff: immunities, "
        "ACC against RES, the 10-debuff limit; it keeps its turns and the transferring champion becomes its producer "
        "(recorded Clan Boss fights). One chance roll for the whole transfer, one resist roll per moved debuff, allies "
        "in slot order, and a moved debuff the target already has keeping the longer duration are assumed. Nothing "
        "moves when no living enemy is left to take the debuffs (assumed). Moved debuffs don't count in the debuff "
        "odds. A transfer to the transferring champion itself, to a random enemy, to several targets, from one chosen "
        "ally, or on each hit isn't simulated.",
        "An effect that reduces or raises cooldowns rolls its chance (Cycle of Magic: 5%; recorded Clan Boss fights). "
        "Which skills it changes comes from the text: one at random (\"a random Skill\", \"one of the target's Skills "
        "at random\"), the skill it names, the skill being used (\"this skill\"; a reset leaves it ready once its "
        "cooldown starts), otherwise every skill but the A1. A decrease picks among skills on cooldown, an increase "
        "among all (assumed). A set skill has no text in the knowledge file, so it changes every skill (assumed). A "
        "text that mixes these wordings (Unfair Fight), names one champion where the effect reaches all (Psychic "
        "Overload), or changes another champion's skill in use (Phasing) is reported as not simulated.",
        "A buff steal (Hidden Gun, Creeping Petrify) moves the buffs to the thief with the turns they had left "
        "(recorded Clan Boss fights); it isn't rolled against RES (assumed: every recorded steal landed). A steal's or "
        "a removal's chance is rolled for each target, as a status's is (assumed). Duration "
        "changes (Lasting Gifts, Master Hexer) roll their chance for each buff or debuff their owner places, except "
        "those their condition leaves out; a moved or stolen status keeps its turns (assumed).",
        "A revive skill waits until an ally it can revive is dead (in the Hydra, not a swallowed or digested one) when "
        "its other effects are all heals, buffs or debuff removals, or all land only on the allies it brings back "
        "(Glorious Return's Turn Meter and Shield). A revive skill with any other effect is used on cooldown (Humble "
        "Savior's attack; Lifestream's and Rise From Ash's Extra Turn for their user). Back With A Bang's text also "
        "activates Timit the Fool's Kegs of Dread when Timit is on the team and alive; the knowledge file's effects "
        "lack that branch, so it isn't simulated and the skill waits for a dead ally like the others. A random "
        "revive picks among the allies it can reach, as many different ones as its count (recorded Hydra fights). In "
        "one recorded Hydra fight Melga kept Glorious Return for a turn with an ally to revive and every skill ready; "
        "that wait isn't simulated.",
        "A dead champion's passives stay quiet, except effects that ask at a turn's start or end whether their owner "
        "is dead, and the same skill's effects on those phases that read a hero counter those count up (Unbeatable "
        "Wukong counts the turn starts, any side's, and revives its owner at the fourth with full HP and Turn Meter; in "
        "recorded fights all 44 of Sun Wukong's revives came 4 turn starts after his death, up to 3 in one battle). A "
        "revive, a ReviveOnDeath status's included, sets off the revived champion's own passives that name a revive on "
        "AfterEffectProcessedOnTarget (Unbeatable Wukong's count reset); a passive revive also sets off its owner's "
        "passives tied to it, on the revived (Skull Brood's Turn Meter). In the Hydra a swallowed champion isn't dead "
        "and doesn't count; a digested one counts but no revive reaches it (assumed: no recorded fight had Sun Wukong "
        "swallowed). Unbeatable Wukong's reset when Death Hold denies a revive isn't simulated, nor are other passives "
        "a revive sets off on the champion who revived someone else, nor an active revive's tied effect flagged "
        "passive (Iudex Artor's Turn Meter after his revive).",
        "A death first sets off every fighter's revives on death (PassiveReviveOnDeathProcessing), the dying one's "
        "first; their conditions pick who acts. Pyre revives a random other dead ally with full HP when its owner is "
        "killed, while its owner's death is this turn's (so also an ally killed later in that turn), then waits out "
        "its skill's booked cooldown on its owner's turns. Only one recorded fight had Pyre: it went off once, as its "
        "owner was killed with 3 others dead, and brought one back at full HP, no statuses, Turn Meter from 0. A "
        "revive of the dying one itself (Unkillable's shape) saves it: no death; in recorded fights 10 such revives "
        "came with no death logged, and none of these revives went off at 8 deaths with the skill on cooldown. 11 of "
        "12 recorded ones put the skill on its full cooldown; Giving All's one left it at 0 while its owner lay dead "
        "14 turns. The simulator still gives Giving All its cooldown, as nothing in the data sets it apart (Pyre, also "
        "a revive of others, took its own), so an ally killed later in the turn Marichka died isn't revived again "
        "here. One recorded case each: a stunned owner's revive still goes off (Giving All); a partner the data's "
        "condition names counts while dead (Cimmerian Connection with Valeria dead). Assumed, with no recorded case: a "
        "partner named only in the skill text counts while dead too. Also assumed, with no recorded case: a Block "
        "Revive on the dying one stops its own revive but still starts the cooldown (as a resisted debuff does for "
        "blessings), so that owner stays dead; "
        "a Revive On Death buff saves its holder before any of these; digestion kills (a digested owner's revive of "
        "others goes off, its revive of itself can't reach it), and a swallowed owner isn't dead. A skill's text "
        "naming a partner on the team is read only for these revives; other kit passives' cooldowns aren't "
        "simulated.",
    ]
    if sim.fallback_statuses:
        notes.append("This knowledge file predates the export of status effect types, so "
                     f"{', '.join(sorted(sim.fallback_statuses))} used the share in the status's name. "
                     "Run refresh_knowledge to use the game's formulas.")
    if sim.status_types_error:
        notes.append(f"The Agent couldn't read status effect types ({sim.status_types_error}).")
    if sim.assumed_constants:
        notes.append("This knowledge file predates the export of the game's hit and affinity constants; defaults are used "
                     f"for {', '.join(sim.assumed_constants)}. Run refresh_knowledge to use the game's values.")
    if not has_damage_params(sim.knowledge):
        notes.append("This knowledge file predates the export of damage settings. Fixed hits such as Warmaster and Giant "
                     "Slayer are treated as ordinary ones, which can crit (they read high). Skills that ignore DEF, always "
                     "crit or add crit chance lose that (they read low). Run refresh_knowledge to use the game's settings.")
    return notes


def has_damage_params(knowledge: Any) -> bool:
    """Whether the knowledge file carries damage_params. The export leaves them out of ordinary hits, so one effect that
    has them shows the Agent could read them."""
    return any(effect.get("damage_params") for skill in (knowledge.raw.get("skills") or {}).values()
               for effect in skill.get("effects") or [])
