---
name: clan-quests
description: Pick which RAID Shadow Legends clan quests to take this week for the most reward at the lowest cost to the player's account ("which clan quests should I take", "best clan quests this week", "what clan quests can I do", "is this clan quest worth it", "how close is the clan to the weekly quest goal"). Use for any question about the clan quest pool, the weekly clan quest limit, or clan quest rewards.
---

# Clan quests

1. **Call `clan_quest_plan`.** Pass `difficulties` only when the player limits the tiers (for example "only Basic and
   Normal"); use the tier names the tool reports. It reads this week's pool from the running game and checks each quest against the
   account, the battle journal, and the knowledge export. Use `refresh` false only when the game isn't running; then
   say the pool is from the last saved read and how old it is (`data`).
2. **Answer in this order:**
   - **Slots.** Weekly limit, quests already taken this week, slots left, and when the pool refreshes. If no slots are
     left, say so first and show the runners-up only as this pool's alternatives. If slots are unknown (`slots_left`
     null), say so, quote `weekly.recommended_are`, and pass on the tool's note about updating the Agent.
   - **The set.** `recommended` is a set chosen together: lead with `set_why`, which runs serve which goals, and
     `total_battles` with `total_battles_why` (shared runs count once; when a pick's count is unknown, the total is
     only the known part: say so). Then each pick: its text, difficulty, reward, `battles_needed` with
     `battles_needed_why` (say "unknown" with the reason when it is null; an estimate from the journal is an
     estimate), cost class, what it costs (per resource), its `bonuses` (other clan quests,
     dailies, events, tournaments, Clan vs Clan the same runs advance, with their dates), and the tool's reason. When
     a bonus is a tournament or event with a window, tell the player to do those runs inside it. Call the cost class
     and the bonus mapping Trogly heuristics, not game numbers. Tournament team conditions that are only in the
     event's name (for example "Condition: Epics") aren't checked: say so when a pick needs a fixed team.
   - **Close calls.** Two or three runners-up, and the excluded quests only when the player asks or a quest they
     named was excluded (give the tool's reason).
   - **Clan goal.** The clan's weekly progress toward its quest goal, from `weekly`.
3. **The player's preferences.** When `player_preferences` is not empty, quote each note's topic and its preference
   lines (not the whole note). For each pick, say when it goes against one: use the pick's `preference_flags`, plus
   your own reading of the note for anything the flags don't cover (`preferences_applied` says which preferences the
   ranking already applies). Don't drop or swap a pick on your own; say what the trade-off is.
4. **Quote the tool's `notes`**, such as an assumed weekly limit, an older Agent, or rewards that are flat per
   difficulty, each in one line.
5. **Names and gaps.** Use the tier and place names the tool gives; don't translate Basic/Normal/Hard or region codes
   into other names. If `unmapped` lists dailies, events or Clan vs Clan groups, say in one line that Trogly couldn't
   match them, so they may add bonuses it didn't count.
6. **Unknown costs stay unknown.** Where the tool reports a cost as unknown, say what is unknown and why. Never fill in
   energy, keys, tokens, silver, or rank-up fodder from memory, and never upgrade "likely" or "unknown" feasibility to
   "yes".
7. **Follow-ups.** "Can I do quest X?": find it in the answer (recommended, runners-up, others, or excluded) and
   give its feasibility evidence. "Which team for it?":
   hand over to the matching skill (`team-for-stage`, `arena-team`, `clan-boss-sim`) with the quest's area and goal.

Trogly only reads the game. Taking or claiming quests is done by the player in the game.
