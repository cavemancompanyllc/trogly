"""Alliance Hydra battles on the whole-battle simulator: four heads at once, a turn limit, and the player's own focus
order. Design and status: Feature #759 (story #761); the engine is `battle_sim`.

The score is the damage the team deals to the heads (necks included), as the game's result counts it: HP damage plus
what the heads' Cocoons (Decay's Life Barrier) and Digestion absorb; a Shield's absorbed damage doesn't count. A head
that reaches 0 HP is decapitated after the hit's own passives run (Tide of Hope heals the team). Its Shed Head passive
turns it into the hero variant its Transformation names (the neck); the neck's GrowHydraHead skill later replaces it with
a fresh head (GrowHydraHeadProcessor, 0x182DC3D10): a head type not standing, its own with GrowSelfProbability and each
other with an equal share of the rest (NewHeadSetup, 0x182DB6750). Knowledge files without hero variants keep a
decapitated head down.

Devour (build 2026-10-19). Ravening places a Hunger counter on one champion when none has one
(PlaceHungerCounterProcessor, 0x182DD2050): the first time on the champion with the most CRIT DMG, later at random
weighted 10 + round((CRIT DMG% - 50) * 0.2), skipping the champions spat out most recently
(IterationsBetweenDevouring of them). Each Ravening head's own turn sets it one lower; a Feast head that isn't
digesting uses Feast on the champion whose counter is at 0 (HydraReadyToEatAndTargetReadyToDevouring, 0x182E58790).
Devour (0x182DC1080) clears the champion's buffs and debuffs, empties its turn meter, takes it out of the battle, and
gives the head Digestion: DigestionStrengthFormula of damage it absorbs, for DigestionLifetimeFormula turns. Damage
that empties it spits the champion out (DigestionRemovingProcessor, cause Destroyed); running out of turns kills it
(cause Expired). A head that dies or turns into its neck releases the champion when the Devoured status is linked to
its producer (StatusEffectParams.UnapplyWhenProducerDied, UnapplyAllEffects 0x182E0F820). Knowledge files without the
digestion formulas leave Feast and Ravening out.

Wrath (build 2026-10-19 data). Spite Lash places the HydraHitCounter status on the head; the status's own effect adds 1
for every hit on its holder (BeforeDamageDealt; not damage over time, relationDamageIsNotHit; not while it has
BloodRage, the Vengeance buff). After a hit, SetHydraHitCounter takes 15 off a counter at 15 or more and sets off
Vengeance: BloodRage (its damage x4), Block Debuffs and Reflect Damage 15% on the head for 1 turn, then a 3x ATK hit on
every champion. Death Throes: a Wrath head at 0 HP hits every other head (5x ATK, 10x and a 25% Leech under Vengeance).

Mischief. Its ChangeSkillTarget passive (BeforeSkillProcessed, 75%) sends a champion's skill aimed at it to a random
other head, when the skill has a damage effect on its chosen target and the head isn't Hexed (Mark_KindId).
"""

from __future__ import annotations

import statistics
from typing import Any

import battle_sim as sim_core
import formula
from battle_sim import Battle, BattleError, Fighter, Resolver, Simulator, Status, Tally, percentile, rarity_number

HYDRA_AREA = "Hydra"
# AllianceHydraDifficultyLevel, in stage order within each season.
HYDRA_DIFFICULTIES = ["Normal", "Hard", "Brutal", "Nightmare"]
HYDRA_TEAM_SIZE = 6
# Used only when the knowledge file has no Hydra turn limit (BattleSettings.SpecificMaxTurnsInBattleByArea).
ASSUMED_TURN_LIMIT = 300
# Head skills the simulator leaves out, and why. Feast and Ravening are left out only when the knowledge file lacks
# Devour's digestion formulas (DEVOUR_SKIPS).
SKIPPED_HEAD_SKILLS: dict[str, str] = {}
DEVOUR_SKIPS = {
    "Feast": "Devour: this knowledge file has no digestion formulas (run refresh_knowledge)",
    "Ravening [P]": "Hunger counters: they only matter for Feast",
}
# PlaceHungerCounterProcessor.Weight: a champion's chance to get the Hunger counter.
HUNGER_BASE_WEIGHT = 10
HUNGER_CRIT_DAMAGE_WEIGHT = 0.2
# Used only when the knowledge file lacks PlaceHungerCounterParams.IterationsBetweenDevouring.
ASSUMED_DEVOUR_GAP = 1
# Each head's AI brain (Brains.HydraHead*Convolutions), by head type id range: Decay = Heal, Torment = Ghost,
# Blight = Poison, Suffering = Tank, Mischief = Thief, Wrath = Berserk. The type id also names the affinity.
HEAD_BRAINS = ((26040, 26070, "Heal"), (26080, 26110, "Ghost"), (26120, 26150, "Poison"), (26160, 26190, "Tank"),
               (26200, 26230, "Thief"), (26240, 26270, "Berserk"))
# Wrath's hit counter status, and the buff that stops it counting (the HydraHitCounter status's own condition).
HIT_COUNTER = "HydraHitCounter"
VENGEANCE = "BloodRage"


class HydraSimulator(Simulator):
    """Builds the heads of one Hydra season and difficulty, and the necks they turn into."""

    def __init__(self, knowledge: Any, roster: dict[str, Any]):
        super().__init__(knowledge, roster)
        self.area = HYDRA_AREA
        self.variants = {v["id"]: v for v in knowledge.raw.get("hero_variants") or []}
        self.head_templates: list[Fighter] = []
        self.devour = False
        # Whether a head that dies or transforms lets its champion go: the Devoured status's link to its producer.
        devoured = ((self.status_types.get("Devoured") or {}).get("effect") or {}).get("params") or {}
        flags = [devoured.get(f"StatusEffectParams.{name}") for name in ("UnapplyWhenProducerDied",
                                                                        "UnapplyWhenProducerBossDied")]
        self.release_assumed = all(flag is None for flag in flags)
        self.release_on_head_death = self.release_assumed or "true" in flags

    def skipped_skills(self, head_type: dict[str, Any]) -> dict[str, str]:
        """The head's skills left out: Feast and Ravening too unless Feast's Devour has its digestion formulas."""
        effects = [e for i in head_type.get("skill_ids") or [] for e in (self.knowledge.skills.get(str(i)) or {}).get("effects") or []]
        if any(e["kind"] == "Devour" and "DevourParams.DigestionLifetimeFormula" in (e.get("params") or {}) for e in effects):
            self.devour = True
            return dict(SKIPPED_HEAD_SKILLS)
        return {**SKIPPED_HEAD_SKILLS, **DEVOUR_SKIPS}

    def neck_variant(self, head: Fighter) -> dict[str, Any] | None:
        """The variant the head's Shed Head passive (a Transformation) turns it into, when the knowledge file has it."""
        for passive in head.passives:
            if passive["kind"] == "Transformation":
                variant_id = (passive.get("params") or {}).get("TransformationParams.VariantId")
                if variant_id is not None:
                    return self.variants.get(int(variant_id))
        return None

    def neck_fighter(self, head: Fighter, variant: dict[str, Any]) -> Fighter:
        """The head's neck: the variant's skills, and its stats from the head's (StatsMultiplier per stat, or the
        variant's own base stats; how ResolveOwnVariantStats combines them is assumed)."""
        stats = dict(head.stats)
        multiplier = variant.get("stats_multiplier") or {}
        for stat, factor in multiplier.items():
            key = sim_core.aura_stat(stat)
            if key and factor:
                stats[key] = stats[key] * factor
        if not multiplier:
            for stat, value in (variant.get("base_stats") or {}).items():
                key = sim_core.aura_stat(stat)
                if key and value:
                    stats[key] = value
        kit = {"skill_ids": variant.get("skill_ids") or []}
        name = f"{head.name} neck"
        neck = Fighter(name, "enemy", head.slot, head.type_id, head.affinity, head.rarity, dict(stats), stats,
                       self.skills_for(kit, {}, name), self.passives_for(kit), level=head.level, dies_after_hit=True)
        neck.immune = set(head.immune)
        neck.counts_as_boss = head.counts_as_boss  # assumed: the neck is the same slot's hero
        neck.cooldowns = {s.label: s.start_cooldown for s in neck.skills}
        neck.hp = neck.max_hp
        return neck

    def hydra_stage(self, difficulty: str, season: int | None) -> dict[str, Any]:
        regions = sorted((r for r in self.knowledge.raw.get("regions") or [] if r.get("area") == HYDRA_AREA),
                         key=lambda r: r["id"])
        if not regions:
            raise BattleError("The knowledge file has no Hydra. Run refresh_knowledge with RAID open.")
        if season is None:
            region = regions[-1]
        else:
            region = next((r for r in regions if r["code"].endswith(f"Season{int(season)}")), None)
            if region is None:
                raise BattleError(f"No Hydra season {season}. Seasons: 1 to {len(regions)}.")
        tier = next((t for t in HYDRA_DIFFICULTIES if t.lower() == difficulty.strip().lower()), None)
        if tier is None:
            raise BattleError(f"Unknown Hydra difficulty '{difficulty}'. Use one of: {', '.join(HYDRA_DIFFICULTIES)}.")
        stages = sorted((s for group in region["difficulties"].values() for s in group), key=lambda s: s["number"])
        index = HYDRA_DIFFICULTIES.index(tier)
        if index >= len(stages):
            raise BattleError(f"Hydra season {region['code']} has no {tier} stage.")
        return {"stage": stages[index], "tier": tier, "season": region["code"].replace("AllianceHydra", "")}

    def head_fighters(self, stage: dict[str, Any]) -> list[Fighter]:
        heads = []
        # The stage has a boss but flags no slot as it: every head counts as the boss to skills (recorded Hydra fights
        # only ever run Warmaster's targetIsBoss branch on heads).
        all_bosses = bool(stage.get("has_boss")) and not any(enemy.get("is_boss") for enemy in stage["enemies"])
        for slot, enemy in enumerate(stage["enemies"], start=1):
            head_type = self.knowledge.types.get(enemy["type_id"]) or {}
            stats = dict(enemy.get("stats") or {})
            if not stats:
                raise BattleError("This knowledge file has no Hydra head stats. Run refresh_knowledge with RAID open.")
            for key in sim_core.STAT_KEYS:
                stats.setdefault(key, 0.0)
            name = enemy.get("name") or head_type.get("name") or f"Head {slot}"
            skipped = self.skipped_skills(head_type)
            skills = [s for s in self.skills_for(head_type, {}, name) if s.name not in skipped]
            passives = [p for p in self.passives_for(head_type) if p.get("skill_name") not in skipped]
            for skill_name, why in skipped.items():
                if any((self.knowledge.skills.get(str(i)) or {}).get("name") == skill_name for i in head_type.get("skill_ids") or []):
                    self.miss_named(name, f"{skill_name}: {why}")
            fighter = Fighter(name, "enemy", slot, enemy["type_id"], head_type.get("affinity"),
                              rarity_number(head_type.get("rarity")), dict(stats), dict(stats), skills, passives,
                              level=int(enemy.get("level") or 0), dies_after_hit=True)
            fighter.counts_as_boss = all_bosses or bool(enemy.get("is_boss"))
            fighter.immune = self.immunities(head_type)
            # Feast is used only on a champion whose Hunger counter is at 0 (HydraBattle.choose_skill), never by order.
            fighter.never = {s.label for s in skills if "Devour" in s.kinds()}
            heads.append(fighter)
        self.head_templates = heads
        if not any("slot_bonus" in enemy for enemy in stage["enemies"]):
            for head in heads:
                self.miss_named(head.name, "its own HP, ATK, DEF, SPD, RES and ACC changes (this knowledge file "
                                           "predates them, so every head has the stage's base stats; run refresh_knowledge)")
        if not self.variants:
            for head in heads:
                self.miss_named(head.name, "neck and regrowth (this knowledge file predates hero variants; run "
                                           "refresh_knowledge)")
        return heads

    def miss_named(self, name: str, what: str) -> None:
        self.missing.setdefault(name, set()).add(what)

    def turn_limit(self) -> tuple[int, bool]:
        """The Hydra turn limit from the knowledge file, and whether it had to be assumed."""
        limits = (self.knowledge.raw.get("battle") or {}).get("turn_limits") or {}
        if limits.get(HYDRA_AREA):
            return int(limits[HYDRA_AREA]), False
        return ASSUMED_TURN_LIMIT, True


class HydraBattle(Battle):
    """One Hydra battle: champions hit the first standing head in the focus order, else pick as on auto (auto_target);
    heads pick champions with the Clever brain."""

    encounter_kinds = frozenset({"PlaceHungerCounter", "SetHungerCounter", "ApplyCounter", "SetHydraHitCounter"})

    def __init__(self, sim: HydraSimulator, fighters: list[Fighter], seed: int, record: bool, focus: list[str]):
        super().__init__(sim, fighters, seed, record)
        self.focus = [name.lower() for name in focus]
        self.turn_count = 0
        self.decapitations: list[dict[str, Any]] = []
        self.taken: dict[str, float] = {}  # the team's damage to each head: HP, Cocoon and Digestion (the game's result)
        self.hp_taken: dict[str, float] = {}  # of which HP
        self.swallowed: list[tuple[Fighter, Fighter]] = []  # (head, the champion it is digesting)
        self.digested: set[str] = set()
        self.spat_out: dict[str, int] = {}  # champion: the battle turn it was last spat out
        self.devours: list[dict[str, Any]] = []
        self.absorbed = 0.0  # the team's damage Digestion absorbed
        self.cocooned = 0.0  # the team's damage Cocoons absorbed
        self.feast_target: Fighter | None = None
        self.vengeances: list[dict[str, Any]] = []
        self.redirects = 0
        self.over_time = False  # damage over time is landing: not a hit for Wrath's counter

    def take_turn(self, actor: Fighter) -> None:
        self.turn_count += 1
        super().take_turn(actor)

    def boss_turns(self) -> int:
        return self.turn_count

    def run(self, turn_limit: int) -> dict[str, Any]:
        start_notes: list[str] = []
        for fighter in self.fighters:
            self.fire(fighter, sim_core.BATTLE_START_PHASES, start_notes)
        while self.turn_count < turn_limit:
            if not any(f.alive for f in self.fighters if f.side == "team"):
                break
            if not any(f.alive for f in self.fighters if f.side == "enemy"):
                break
            self.take_turn(self.next_actor())
        team = [f for f in self.fighters if f.side == "team"]
        return {
            "damage": round(sum(f.damage_dealt for f in team)),
            "by_champion": {f.name: round(f.damage_dealt) for f in team},
            "by_head": {name: round(amount) for name, amount in self.taken.items()},
            "hp_by_head": {name: round(amount) for name, amount in self.hp_taken.items()},
            "cocooned": round(self.cocooned),
            "turns": self.turn_count,
            "team_alive": sum(f.alive for f in team),
            "reached_limit": self.turn_count >= turn_limit,
            "decapitations": self.decapitations,
            "devours": self.devours,
            "absorbed": round(self.absorbed),
            "vengeances": self.vengeances,
            "redirects": self.redirects,
            "deaths": self.deaths,
            "tallies": self.tallies,
            "hits": self.hits,
        }

    # Devour

    def hunger_counter(self, fighter: Fighter) -> Status | None:
        return next((s for s in fighter.statuses if s.name == "HungerCounter"), None)

    def hunger_holder(self) -> Fighter | None:
        return next((f for f in self.fighters if f.side == "team" and f.alive and self.hunger_counter(f)), None)

    def digesting(self, head: Fighter) -> bool:
        return any(s.name == "Digestion" for s in head.statuses)

    def held(self, champion: Fighter) -> bool:
        """Swallowed or digested: out of reach of revives (ReviveProcessor checks IsDevoured)."""
        return champion.name in self.digested or any(victim is champion for _, victim in self.swallowed)

    def encounter_value(self, name: str, owner: Fighter) -> float | None:
        if name == "heroIdWithHungerCounter":
            holder = self.hunger_holder()
            return float(self.fighters.index(holder) + 1) if holder else 0.0
        if name == "hydraHitCounterStackCount":
            counter = self.hit_counter(owner)
            return counter.value if counter else 0.0
        return super().encounter_value(name, owner)

    def encounter_call(self, name: str, args: list[Any], resolver: Resolver) -> float | None:
        if name == "GetHungerCounterValueOnHero":
            index = int(resolver.argument(args[0])) - 1
            hero = self.fighters[index] if 0 <= index < len(self.fighters) else None
            counter = self.hunger_counter(hero) if hero else None
            return counter.value if counter else 0.0
        return super().encounter_call(name, args, resolver)

    def place_hunger(self, effect: dict[str, Any], context: sim_core.SkillContext, notes: list[str]) -> None:
        """Ravening's PlaceHungerCounter: a counter of the effect's value on the victim hunger_victim picks."""
        head = context.actor
        if not self.condition_holds(effect, context, None):
            return
        value = self.value(effect, context, None)
        if value is None:
            return
        first = not self.effect_uses.get((head.side, effect.get("id")))
        victim = self.hunger_victim(effect, first)
        if victim is None:
            return
        self.count_use(head, effect)
        victim.statuses.append(Status("HungerCounter", -1, head, False, float(int(value)), special=True))
        notes.append(f"Hunger counter {int(value)} on {victim.name}")

    def hunger_victim(self, effect: dict[str, Any], first: bool) -> Fighter | None:
        """PlaceHungerCounterProcessor's pick among the champions in the battle, the most recently spat out left out."""
        gap = int((effect.get("params") or {}).get("PlaceHungerCounterParams.IterationsBetweenDevouring", ASSUMED_DEVOUR_GAP))
        present = [f for f in self.fighters if f.side == "team" and f.alive]
        recent = sorted((f for f in present if f.name in self.spat_out), key=lambda f: -self.spat_out[f.name])[:gap]
        ready = [f for f in present if f not in recent] or recent[-1:]
        if len(ready) <= 1:
            return ready[0] if ready else None
        if first:
            top = max(f.stat("critical_damage") for f in ready)
            return self.rng.choice([f for f in ready if f.stat("critical_damage") >= top - 1e-9])
        weights = [max(HUNGER_BASE_WEIGHT + round((f.stat("critical_damage") * 100 - 50) * HUNGER_CRIT_DAMAGE_WEIGHT), 0)
                   for f in ready]
        return self.rng.choices(ready, weights=weights)[0] if sum(weights) > 0 else self.rng.choice(ready)

    def set_hunger(self, effect: dict[str, Any], context: sim_core.SkillContext) -> None:
        """Ravening's SetHungerCounter on its head's own turn: the counter's value less one, never below 0."""
        holder = self.hunger_holder()
        if holder is None or not self.condition_holds(effect, context, holder):
            return
        value = self.value(effect, context, holder)
        if value is None:
            return
        self.count_use(context.actor, effect)
        self.hunger_counter(holder).value = float(max(int(value), 0))

    def devour(self, effect: dict[str, Any], context: sim_core.SkillContext, notes: list[str]) -> None:
        """Feast's Devour on the champion the head chose: the first of Feast's Devour effects whose condition holds
        swallows it; the rest find the head digesting and do nothing."""
        head, victim = context.actor, context.chosen
        if victim is None or not victim.alive or self.digesting(head) or not self.condition_holds(effect, context, victim):
            return
        params = effect.get("params") or {}
        resolver = Resolver(self, head, victim, context)
        try:
            turns = int(formula.run(params["DevourParams.DigestionLifetimeFormula"], resolver))
            strength = float(formula.run(params["DevourParams.DigestionStrengthFormula"], resolver))
        except KeyError:
            self.sim.miss(head, "Feast: digestion formulas aren't in this knowledge file")
            return
        except formula.Unsupported as missing:
            self.sim.miss(head, f"Feast: digestion formula uses {missing.name}")
            return
        except formula.FormulaError:
            self.sim.miss(head, "Feast: digestion formula")
            return
        self.count_use(head, effect)
        victim.statuses = []
        victim.stamina = 0
        victim.alive = False
        self.extra_turns = [f for f in self.extra_turns if f is not victim]
        head.statuses.append(Status("Digestion", turns, head, False, strength, fresh=True, special=True))
        self.swallowed.append((head, victim))
        self.devours.append({"head": head.name, "champion": victim.name, "turn": self.turn_count, "outcome": "inside"})
        notes.append(f"devours {victim.name} (digestion {round(strength)} for {turns} turns)")

    def release(self, head: Fighter, outcome: str) -> Fighter | None:
        """Lets the head's champion go (spat out, or freed with its head), or kills it (digested)."""
        pair = next((p for p in self.swallowed if p[0] is head), None)
        if pair is None:
            return None
        self.swallowed.remove(pair)
        victim = pair[1]
        entry = next(d for d in reversed(self.devours) if d["champion"] == victim.name and d["outcome"] == "inside")
        entry["outcome"] = outcome
        entry["ended"] = self.turn_count
        if outcome == "digested":
            self.digested.add(victim.name)
            victim.alive = True  # die() below records the death
            self.die(victim, head)
            return victim
        victim.alive = True
        victim.stamina = 0
        if outcome == "spat out":
            self.spat_out[victim.name] = self.turn_count
        return victim

    # Wrath

    def hit_counter(self, fighter: Fighter) -> Status | None:
        return next((s for s in fighter.statuses if s.name == HIT_COUNTER), None)

    def apply_counter(self, effect: dict[str, Any], context: sim_core.SkillContext) -> None:
        """Spite Lash's ApplyCounter: the counter on the head at the start of the battle (RoundStarted), and on a Wrath
        head as it grows (HydraHeadGrown, producerIsRelatedEffectTarget). A head that has one keeps its count."""
        if not any(s["name"] == HIT_COUNTER for s in effect.get("statuses") or []):
            self.sim.miss(context.actor, f"{context.skill.name}: ApplyCounter of another status")
            return
        head = context.actor if effect.get("target") == "Owner" else context.chosen
        if head is not context.actor or self.hit_counter(head) is not None:
            return
        head.statuses.append(Status(HIT_COUNTER, -1, head, False, 0.0, special=True))

    def set_hit_counter(self, effect: dict[str, Any], context: sim_core.SkillContext, notes: list[str]) -> None:
        """SetHydraHitCounter after a hit: at 15 or more, 15 comes off and the effects tied to it (Vengeance: BloodRage,
        Block Debuffs, Reflect Damage on the head, then a hit on every champion) go off."""
        head = context.actor
        counter = self.hit_counter(head)
        if counter is None or not self.condition_holds(effect, context, head):
            return
        value = self.value(effect, context, head)
        if value is None:
            return
        self.count_use(head, effect)
        counter.value = float(max(int(value), 0))
        self.vengeances.append({"head": head.name, "turn": self.turn_count})
        notes.append(f"{head.name}: Vengeance")
        self.fire(head, {"AfterEffectProcessed"}, notes, kinds={effect["kind"]}, related_effect=effect)

    # Mischief

    def redirect(self, actor: Fighter, skill: sim_core.Skill, chosen: Fighter) -> Fighter:
        """Mischief's ChangeSkillTarget (BeforeSkillProcessed): a champion's skill aimed at the head, with a damage effect
        on its chosen target, goes to a random other standing head at the passive's chance, unless the head is Hexed."""
        passive = next((p for p in chosen.passives if p["kind"] == "ChangeSkillTarget"), None)
        if passive is None or actor.side != "team" or chosen.has("Mark"):
            return chosen
        if not hits_its_target(skill):
            return chosen
        others = [f for f in self.fighters if f.side == chosen.side and f.alive and f is not chosen]
        chance = passive.get("chance")
        if not others or (chance is not None and self.rng.random() >= chance):
            return chosen
        self.redirects += 1
        return self.rng.choice(others)

    def receive_fixed(self, target: Fighter, producer: Fighter | None, amount: float, related_status: str,
                      scales_by_hp: bool, detonated: bool = False) -> float:
        self.over_time = True
        try:
            return super().receive_fixed(target, producer, amount, related_status, scales_by_hp, detonated)
        finally:
            self.over_time = False

    def receive_not_a_hit(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        """A status's own damage (Fire Mark) isn't a hit: like damage over time, Wrath's counter doesn't count it."""
        self.over_time = True
        try:
            return super().receive_not_a_hit(target, dealer, amount)
        finally:
            self.over_time = False

    def choose_skill(self, actor: Fighter) -> sim_core.Skill | None:
        feast = next((s for s in actor.skills if "Devour" in s.kinds()), None)
        if feast is not None and not self.digesting(actor) and not actor.has("Provoke") and not actor.has("BlockActiveSkills"):
            holder = self.hunger_holder()
            if holder is not None and self.hunger_counter(holder).value <= 0:
                self.feast_target = holder
                return feast
        if head_brain(actor) == "Thief" and not self.thief_may_steal(actor):
            # HydraHeadThiefConvolutions: A2 scores -1000 without a buff on the head, and -2000 more when its only
            # buff is Share Damage, so the head uses A1.
            skipped = {s.label for s in actor.skills if s.label == "A2"} - actor.never
            actor.never |= skipped
            try:
                return super().choose_skill(actor)
            finally:
                actor.never -= skipped
        return super().choose_skill(actor)

    @staticmethod
    def thief_may_steal(head: Fighter) -> bool:
        buffs = [s for s in head.statuses if s.buff and not s.special]
        return bool(buffs) and not (len(buffs) == 1 and sim_core.status_family(buffs[0].name) == "ShareDamage")

    def end_turn(self, actor: Fighter) -> None:
        digesting = self.digesting(actor)
        super().end_turn(actor)
        if digesting and not self.digesting(actor):
            self.release(actor, "digested")  # Digestion ran out of turns (cause Expired): the champion dies

    def can_be_revived(self, fighter: Fighter) -> bool:
        """A swallowed or digested champion is out of reach: in a recorded fight Glorious Return revived the one dead
        champion that wasn't digested, with 2 digested ones dead beside it, twice."""
        return super().can_be_revived(fighter) and not self.held(fighter)

    def is_dead(self, fighter: Fighter) -> bool:
        """A swallowed champion isn't dead: recorded Hydra snapshots mark it devoured but not dead until its digestion
        kills it, so a skill that counts the turns its owner is dead (Unbeatable Wukong) doesn't count them inside a head
        (assumed; no recorded fight had it swallowed). A digested one is dead but out of a revive's reach."""
        return super().is_dead(fighter) and not any(victim is fighter for _, victim in self.swallowed)

    def pick_target(self, actor: Fighter, skill: sim_core.Skill, allies: list[Fighter], enemies: list[Fighter]) -> Fighter | None:
        if "Devour" in skill.kinds():
            return self.feast_target
        if actor.side == "enemy" and head_brain(actor) == "Heal" and skill.label == "A3" \
                and skill.targets in sim_core.ALLY_SKILL_TARGETS:
            # HydraHeadHealConvolutions: A3 scores -1000 on any ally but the most injured (lowest HP%, necks left out).
            pool = [a for a in allies if a.alive and not a.name.endswith(" neck")
                    and not (skill.targets.endswith("ExceptProducer") and a is actor)]
            if pool:
                return min(pool, key=lambda a: (a.hp / a.max_hp, a.slot))
        if skill.targets not in sim_core.ENEMY_SKILL_TARGETS:
            return super().pick_target(actor, skill, allies, enemies)
        alive = [e for e in enemies if e.alive]
        if not alive:
            return None
        alive = sim_core.choosable(skill, alive)
        if actor.side == "enemy":
            # Heads score champions with the shared Clever brain (Battle.clever_target).
            return self.clever_target(actor, skill, alive)
        provoke = next((s for s in actor.statuses if sim_core.status_family(s.name) == "Provoke" and s.producer
                        and s.producer.alive), None)
        if provoke is not None:
            return provoke.producer
        for name in self.focus:
            head = next((e for e in alive if e.name.lower() == name), None)
            if head is not None:
                return self.redirect(actor, skill, head)
        return self.redirect(actor, skill, self.auto_target(actor, skill, alive))

    def auto_target(self, actor: Fighter, skill: sim_core.Skill, heads: list[Fighter]) -> Fighter:
        """The head a champion on auto picks when no focus head stands. A skill with a damage effect on its chosen
        target goes to a head that is digesting a champion, and otherwise (or among several digesting heads) to the
        head the shared Clever brain scores best (Battle.clever_target: affinity, debuffs, HP under 80%), as the heads
        score champions. Any other skill (AoE damage, buffs, debuffs on every head) names the first standing head.
        Seven recorded Hydra fights, four teams: the Clever pick (or Mischief's redirect away from it) matched 121 of
        177 single-target choices, and 146 of 177 with the digesting rule; the first standing head matched 46. The
        digesting head took 40 of 44 such choices (the other 4: Mischief digesting, redirected). AoE skills named the
        first standing head 106 times in 114. The other 31 single-target picks stay unexplained (hydra_assumptions)."""
        if not hits_its_target(skill):
            return heads[0]
        digesting = [head for head in heads if self.digesting(head)]
        return self.clever_target(actor, skill, digesting or heads)

    def receive(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        """A hit (not damage over time, not reflected damage) on a head with Wrath's counter adds 1 to it, unless the head
        has Vengeance; a hit its Cocoon absorbs counts too (a recorded Hydra fight: Vengeance after 19 hits, 10 of them
        taken whole by the Cocoon). The damage then goes through absorb."""
        counter = self.hit_counter(target) if not (self.over_time or self.reflecting) and target.alive else None
        if counter is not None and not any(s.name == VENGEANCE for s in target.statuses):
            counter.value += 1
        return super().receive(target, dealer, amount)

    def absorb(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        """After a Shield and a Cocoon (Battle.absorb), a digesting head's Digestion absorbs damage (DigestionProcessor,
        an AbsorbDamageProcessor); once it is empty the champion inside is spat out (cause Destroyed). The recorded
        fight puts Digestion last: a hit emptied a Shield, then went into Digestion; poison emptied a Cocoon, then went
        into Digestion. Digestion's absorbed damage scores, as the game's result counts it."""
        amount = super().absorb(target, dealer, amount)
        digestion = next((s for s in target.statuses if s.name == "Digestion"), None)
        if digestion is not None and amount > 0 and target.alive and target.hp > 0:  # a head already down absorbs nothing
            absorbed = min(digestion.value, amount)
            digestion.value -= absorbed
            amount -= absorbed
            self.score_absorbed(target, dealer, absorbed, "Digestion")
            if digestion.value <= 0:
                target.statuses.remove(digestion)
                self.release(target, "spat out")
        return amount

    def score_absorbed(self, target: Fighter, dealer: Fighter | None, amount: float, status: str) -> None:
        super().score_absorbed(target, dealer, amount, status)
        if target.side == "enemy" and dealer is not None and dealer.side == "team" and amount > 0:
            self.taken[target.name] = self.taken.get(target.name, 0.0) + amount
            if status == "Digestion":
                self.absorbed += amount
            else:
                self.cocooned += amount

    def reduce_hp(self, target: Fighter, dealer: Fighter | None, amount: float) -> float:
        dealt = super().reduce_hp(target, dealer, amount)
        if target.side == "enemy" and dealer is not None and dealer.side == "team":
            self.taken[target.name] = self.taken.get(target.name, 0.0) + dealt
            self.hp_taken[target.name] = self.hp_taken.get(target.name, 0.0) + dealt
        return dealt

    def die(self, target: Fighter, dealer: Fighter | None) -> None:
        if target.side != "enemy":
            super().die(target, dealer)
            return
        # The head's Digestion goes with it (cause RemovedByProcessor: no kill, no spit); its champion leaves only if the
        # Devoured status is linked to its producer.
        if self.sim.release_on_head_death:
            self.release(target, "freed")
        target.alive = False
        target.hp = 0.0
        target.statuses = []
        target.stamina = 0
        if target.name.endswith(" neck"):
            return
        self.decapitations.append({"head": target.name, "turn": self.turn_count, "by": dealer.name if dealer else None})
        variant = self.sim.neck_variant(target)
        if variant is not None:
            self.fighters.append(self.sim.neck_fighter(target, variant))

    def apply_effect(self, effect: dict[str, Any], context: sim_core.SkillContext, allies: list[Fighter],
                     enemies: list[Fighter], notes: list[str]) -> None:
        if effect["kind"] == "Transformation":
            return  # Shed Head: the neck replaces the head when it dies (die above)
        if effect["kind"] == "PlaceHungerCounter":
            self.place_hunger(effect, context, notes)
            return
        if effect["kind"] == "SetHungerCounter":
            self.set_hunger(effect, context)
            return
        if effect["kind"] == "Devour":
            self.devour(effect, context, notes)
            return
        if effect["kind"] == "ApplyCounter":
            self.apply_counter(effect, context)
            return
        if effect["kind"] == "SetHydraHitCounter":
            self.set_hit_counter(effect, context, notes)
            return
        if effect["kind"] != "GrowHydraHead":
            super().apply_effect(effect, context, allies, enemies, notes)
            return
        neck = context.actor
        grown = self.grow_head(neck, effect)
        if grown is not None:
            notes.append(f"{neck.name} grows {grown.name}")

    def grow_head(self, neck: Fighter, effect: dict[str, Any]) -> Fighter | None:
        """GrowHydraHeadProcessor: kill the neck, add a fresh head chosen by NewHeadSetup's odds."""
        standing = {f.type_id for f in self.fighters if f.side == "enemy" and f.alive and not f.name.endswith(" neck")}
        candidates = [t for t in self.sim.head_templates if t.type_id not in standing]
        if not candidates:
            return None
        own = next((t for t in candidates if t.type_id == neck.type_id), None)
        grow_self = float((effect.get("params") or {}).get("GrowHydraHeadParams.GrowSelfProbability", 1.0))
        others = [t for t in candidates if t is not own]
        weights = [grow_self if t is own else (1.0 - grow_self) / max(len(candidates) - 1, 1) for t in candidates]
        if own is None and others:
            weights = [1.0 / len(others)] * len(others)
        chosen = self.rng.choices(candidates, weights=weights)[0] if sum(weights) > 0 else candidates[0]
        neck.alive = False
        neck.hp = 0.0
        head = self.sim.fresh_copy([chosen])[0]
        self.fighters.append(head)
        for fighter in self.fighters:
            if fighter.alive:
                self.fire(fighter, {"HydraHeadGrown"}, [], kinds={"GrowHydraHead"}, other=head)
        return head


def hits_its_target(skill: sim_core.Skill) -> bool:
    """The skill has a damage effect on its chosen target (not only AoE damage, not a passive's)."""
    return any(e["kind"] == "Damage" and e.get("target") == "Target" and not e.get("passive") for e in skill.effects)


def head_brain(fighter: Fighter) -> str | None:
    """The head's AI brain from its type id; necks run their variant's brain, not the head's."""
    if fighter.side != "enemy" or fighter.name.endswith(" neck"):
        return None
    return next((kind for low, high, kind in HEAD_BRAINS if low <= (fighter.type_id or 0) <= high), None)


def simulate_hydra(knowledge: Any, roster: dict[str, Any], team: list[dict[str, Any]], difficulty: str = "Normal",
                   season: int | None = None, focus: list[str] | None = None, runs: int = sim_core.DEFAULT_RUNS,
                   seed: int = 1, turn_limit: int | None = None, label: str | None = None) -> dict[str, Any]:
    """Plays one team against the Hydra `runs` times (seeds seed..seed+runs-1) and sums up the results."""
    sim = HydraSimulator(knowledge, roster)
    found = sim.hydra_stage(difficulty, season)
    heads = sim.head_fighters(found["stage"])
    team_templates = sim.team_fighters(team, max_size=HYDRA_TEAM_SIZE)
    limit, assumed_limit = (int(turn_limit), False) if turn_limit else sim.turn_limit()
    order = list(focus or [])
    unknown = [name for name in order if not any(h.name.lower() == name.lower() for h in heads)]
    if unknown:
        raise BattleError(f"No head called {', '.join(unknown)} here. Heads: {', '.join(h.name for h in heads)}.")
    runs = max(1, min(int(runs or sim_core.DEFAULT_RUNS), sim_core.MAX_RUNS))
    results, timeline = [], []
    for run in range(runs):
        fighters = sim.fresh_copy(team_templates + heads)
        battle = HydraBattle(sim, fighters, seed + run, record=run == 0, focus=order)
        results.append(battle.run(limit))
        if run == 0:
            timeline = battle.timeline
    damages = [r["damage"] for r in results]
    tallies: dict[str, Tally] = {}
    for result in results:
        for name, tally in result["tallies"].items():
            total = tallies.setdefault(name, Tally())
            for key in ("attempted", "landed", "resisted", "missed_chance", "blocked"):
                setattr(total, key, getattr(total, key) + getattr(tally, key))
    decapitations: dict[str, list[int]] = {}
    for result in results:
        for cut in result["decapitations"]:
            decapitations.setdefault(cut["head"], []).append(cut["turn"])
    return {
        "team": label or " / ".join(f.name for f in team_templates),
        "encounter": f"Hydra {found['season']} {found['tier']}",
        "heads": [{"head": h.name, "affinity": h.affinity, "level": h.level,
                   **{k: round(v, 2) for k, v in h.stats.items() if v}} for h in heads],
        "focus": order,
        "runs": runs,
        "seed": seed,
        "turn_limit": limit,
        "damage": {
            "mean": round(statistics.mean(damages)),
            "min": min(damages),
            "p10": round(percentile(damages, 0.1)),
            "median": round(statistics.median(damages)),
            "p90": round(percentile(damages, 0.9)),
            "max": max(damages),
        },
        "per_run": damages,
        "turns": {"mean": round(statistics.mean(r["turns"] for r in results), 1),
                  "min": min(r["turns"] for r in results), "max": max(r["turns"] for r in results)},
        "reached_turn_limit": sum(r["reached_limit"] for r in results),
        "damage_by_champion": {f.name: round(statistics.mean(r["by_champion"][f.name] for r in results))
                               for f in team_templates},
        "damage_by_head": {name: round(statistics.mean(r["by_head"].get(name, 0) for r in results))
                           for name in dict.fromkeys([h.name for h in heads] + [n for r in results for n in r["by_head"]])},
        # The HP part of the damage: what Cocoons and Digestion absorbed left out.
        "hp_damage": round(statistics.mean(sum(r["hp_by_head"].values()) for r in results)),
        "hp_damage_by_head": {name: round(statistics.mean(r["hp_by_head"].get(name, 0) for r in results))
                              for name in dict.fromkeys([h.name for h in heads] + [n for r in results for n in r["by_head"]])},
        "cocoon_absorbed_per_battle": round(statistics.mean(r["cocooned"] for r in results)),
        "decapitations": {head: {"runs": len(turns), "mean_turn": round(statistics.mean(turns), 1)}
                          for head, turns in decapitations.items()},
        "devours": devour_summary(results, runs) if sim.devour else None,
        "wrath_vengeance_per_battle": round(sum(len(r["vengeances"]) for r in results) / runs, 2),
        "mischief_redirects_per_battle": round(sum(r["redirects"] for r in results) / runs, 2),
        "first_death": sim_core.summarize_deaths(results),
        "debuffs": {name: {"attempted": t.attempted, "landed": t.landed, "resisted": t.resisted,
                           "chance_failed": t.missed_chance, "immune": t.blocked,
                           "resist_rate": round(t.resisted / max(t.attempted - t.missed_chance - t.blocked, 1), 3)}
                    for name, t in sorted(tallies.items())},
        "champions": [{
            "champion": f.name,
            "slot": f.slot,
            "affinity": f.affinity,
            "stats": {k: round(f.stats[k], 2) for k in ("health", "attack", "defence", "speed", "accuracy", "resistance",
                                                         "critical_chance", "critical_damage")},
            "skills": [{"skill": f"{s.label} {s.name}", "cooldown": s.cooldown or None} for s in f.skills],
            "priority": f.priority or sim_core.default_priority(f.skills),
            "coverage": sim.coverage(f),
        } for f in team_templates],
        "timeline": timeline,
        "not_simulated": {name: sorted(items) for name, items in sorted(sim.missing.items())},
        "assumed": hydra_assumptions(sim, assumed_limit, limit, season is None),
    }


def devour_summary(results: list[dict[str, Any]], runs: int) -> dict[str, Any]:
    """How often heads swallowed champions per battle, how each swallow ended, and the damage digestion soaked up."""
    devours = [d for r in results for d in r["devours"]]
    outcomes = {name: round(sum(d["outcome"] == name for d in devours) / runs, 2)
                for name in ("spat out", "digested", "freed", "inside")}
    by_champion: dict[str, float] = {}
    for d in devours:
        by_champion[d["champion"]] = by_champion.get(d["champion"], 0) + 1 / runs
    return {
        "per_battle": round(len(devours) / runs, 2),
        "outcomes_per_battle": outcomes,
        "by_champion": {name: round(count, 2) for name, count in sorted(by_champion.items(), key=lambda p: -p[1])},
        "first_turn": round(statistics.mean(min(d["turn"] for d in r["devours"]) for r in results if r["devours"]), 1)
        if any(r["devours"] for r in results) else None,
        "damage_absorbed": round(statistics.mean(r["absorbed"] for r in results)),
    }


def hydra_assumptions(sim: HydraSimulator, assumed_limit: bool, limit: int, default_season: bool) -> list[str]:
    notes = [
        "Turn order, damage, DEF, hit types, resist chances, and the heads' own passives (AoE damage cut, MAX HP "
        "damage caps, immunities) follow the game's code and data (build 2026-10-19).",
        ("A decapitated head becomes its neck, which regrows a fresh head (its own, or another head not standing) "
         "with the game's odds when its grow skill comes off cooldown; the neck's stats from the variant are assumed."
         if sim.variants else
         "A decapitated head stays down for the rest of the battle: this knowledge file has no hero variants (necks), "
         "so long battles read low. Run refresh_knowledge."),
        devour_note(sim),
        "Champions attack the first standing head in the focus order; with no focus head standing they pick as on auto "
        "in recorded fights: a single-target attack goes to a head digesting a champion, otherwise to the head the "
        "game's shared Clever brain scores best (affinity, debuffs, HP under 80%), and an AoE skill names the first "
        "standing head. This matched 146 of 177 recorded single-target picks; the other 31 are unexplained, mostly "
        "Torment against Wrath with close scores. They include 3 picks of a neck: champions hit a neck 3 times out of "
        "3 though Clever scored a head higher, so scoring necks like heads (assumed) misses those picks. On a Clever "
        "tie the earlier head in battle order wins (recorded near ties: 23 of 28). The simulator puts a regrown head "
        "and a neck after the heads already standing; in the recorded list a regrown head comes last, but a neck "
        "keeps its head's place, so once a head becomes a neck the first standing head and the tie order can differ "
        "from the game's. A Provoked champion attacks its provoker. Mischief sends 75% of single-target attacks "
        "aimed at it to a random other head unless it is Hexed. Heads use their skills newest-first with their own AI "
        "rules from the game's code (Mischief uses A2 only with a buff other than Share Damage on it; Decay's A3 goes "
        "to the most injured head), and pick which champion to hit with the game's shared Clever brain scoring "
        "(damage estimated as normal hits).",
        "The score counts damage the heads' Cocoons (Decay's Life Barrier, 20% of the head's MAX HP for 4 turns) and "
        "Digestion absorb, as the game's result does; a Shield's doesn't. Damage empties a Shield, then a Cocoon, then "
        "Digestion, then takes HP (Shield before Digestion and Cocoon before Digestion are recorded; Shield before "
        "Cocoon is assumed). A Cocoon can't be removed or stolen; one placed over another keeps the larger amount "
        "(assumed). Leech, Lifesteal and the like heal from the HP part of a hit only, so a hit a Cocoon or Digestion "
        "absorbs whole heals nothing (assumed).",
        "Wrath counts every hit on it, those its Cocoon absorbs too (not poison or HP Burn, not while under "
        "Vengeance); at 15 it takes Vengeance "
        "and hits every champion. A decapitated Wrath hits the other heads (Death Throes); that damage is the head's, "
        "so it isn't counted in the team's score (assumed).",
        "An HP Burn tick on a head hits every living head, each at its own cap (recorded: all 4 heads at 20,000). A "
        "neck is a living fighter on the heads' side, so the tick reaches it too (assumed: no recorded tick had a "
        "neck standing).",
        f"The battle ends after {limit} turns by anyone, when every head is down, or when the team is dead"
        + (" (turn limit assumed: this knowledge file has none for Hydra)." if assumed_limit else "."),
    ]
    if default_season:
        notes.append("Season: the knowledge file doesn't say which Hydra season is live, so the last one is used. "
                     "Pass season to pick another.")
    return notes + sim_core.assumptions(sim)[2:]


def devour_note(sim: HydraSimulator) -> str:
    if not sim.devour:
        return "Feast never swallows anyone: this knowledge file has no digestion formulas (run refresh_knowledge)."
    release = ("A head that dies or turns into its neck frees the champion inside (assumed: this knowledge file doesn't "
               "say whether Devoured is linked to its head)." if sim.release_assumed else
               "A head that dies or turns into its neck frees the champion inside." if sim.release_on_head_death else
               "A head that dies or turns into its neck keeps its champion for the rest of the battle (Devoured isn't "
               "linked to its head).")
    return ("Feast follows the game's code: Ravening's Hunger counter (the champion with the most CRIT DMG first, then "
            "weighted by CRIT DMG) counts down on each Ravening head's turn, and a head that isn't digesting swallows "
            "the champion at 0. Digestion absorbs damage on the head (it scores, as in the game's result) until it "
            "breaks and the champion is spat out, or runs out of turns and the champion dies. " + release + " A "
            "swallowed or digested champion can't be revived: in a recorded fight Glorious Return, which revives 2, "
            "brought back only the one dead champion that wasn't digested, twice.")
