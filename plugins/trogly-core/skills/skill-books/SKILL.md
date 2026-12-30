---
name: skill-books
description: Recommend which RAID Shadow Legends champion skills to spend skill tomes (skill books) on, whether to spend them now or hold them for a skill-up tournament, event, or Clan vs Clan, and what it would take to fully book a champion who could beat a boss the player is stuck on ("who should I book", "which champion gets my legendary tomes", "should I use my skill books now", "save tomes for the tournament", "how many tomes do I need to max X", "I'm stuck on this boss, who should I build and book"). Use for any question about skill tomes or booking champions.
---

# Skill books

1. **Call `skill_book_plan`.** Pass `rarity` when the player names a tome rarity ("my legendary tomes"). Use `refresh`
   false only when the game isn't running; then say the answer is from the last saved reads.
2. **Lead with timing, priorities and stuck.**
   - **Timing.** From `timing.verdict`:
     - `spend_now`: a live event, tournament, or Clan vs Clan pays points for skill-ups. Name it and its end time.
     - `hold`: one is scheduled ahead. Name it and its start time (or say the start is unknown), and tell the player
       to save tomes until then.
     - `no_event`: nothing known pays. Say to hold for the next skill-up tournament unless a book unlocks content now.
     - `unknown`: there is no event read. Say so, and say a refresh with RAID open fixes it.
   - **Priorities.** The player's open goals in order (`priorities`) and the place each names (`encounter`, null
     when the goal names none). Number goals from 1 for the player: `priority` 0 is goal #1, the main focus.
   - **Stuck.** Each `stuck` row: the place and the stage's `label`, losses, last attempt, and whether it ties to a
     goal (`priority`; null = not a goal). Arena fights are never listed. Say plainly when a stuck boss isn't a goal.
3. **When a stuck row or a top priority names a boss or stage, find who could answer it.** Call trogly-knowledge
   `team_candidates` for that location and stage with `min_stars` 1, so low-star champions the player hasn't built
   show up (for Doom Tower, `doom_tower_status` first for the floor's stage, then `team_candidates`). Pick owned
   champions whose kits answer that boss, including ones the player isn't using or hasn't built (low level, few
   stars, in storage).
4. **Call `skill_book_plan` again** with `refresh` false (the first call just read the game), `focus_champions`
   (those names or ids) and `focus_label` (the boss or place, such as "Doom Tower"). If any row's `set_affordable`
   is false, lead with that: the owned tomes can't fully book the whole set, so quote the "Focus set" line from
   `notes` (`focus_totals` has the numbers) and say which champion to book first. `full_books_affordable_now` is
   each champion on its own. Then present `focus` as "what it takes", easiest first: each row's `reason` (rank-ups,
   levels, tomes vs owned), awakening level, `copy` when the player owns more than one (it names the copy's id), and
   per skill the books left and the bonuses they unlock (`next_bonuses`). Quote `focus_priority.note`: when the
   boss isn't among the open goals, say the investment ranks below priority work.
5. **Then the normal book-now list.**
   - **Stock.** Tomes owned per rarity, and tomes needed to max the considered champions (`tomes_needed`,
     `considered_rule`). If stock is null, say it is unknown and why (`stock_note`). Never assume a count.
   - **Book now.** The top `recommendations`: champion (level, stars, and `copy` when set), skill, level/max level,
     the next book's bonus, which tome it uses, and the tool's reason. Group by tome rarity when the player didn't
     name one.
   - **Later.** A short line on the top `later` picks: champions with books left that aren't in use yet.
6. **Quote the tool's `notes`, `warnings`, and `scoring`** in one line each. Call the scores Trogly heuristics, not game
   numbers.
7. **Game rules come from the tools.** One tome of the champion's rarity buys one skill level. Never add cooldowns,
   bonuses, or boss mechanics from memory; use `next_bonus`, `next_bonuses`, and the trogly-knowledge kit data.
8. **Follow-ups.** "Is champion X worth booking?": find X in `recommendations` or `later` (call again with a higher
   `limit` if needed), or call with `focus_champions` [X]. If X is missing, say whether it is in storage, below Rare,
   or fully booked.
