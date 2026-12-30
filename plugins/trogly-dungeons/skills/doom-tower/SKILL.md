---
name: doom-tower
description: Report where the player is in RAID Shadow Legends Doom Tower and help them past a stuck floor or boss ("doom tower", "where am I in doom tower", "what floor am I stuck on", "help me beat doom tower floor 57", "secret rooms", "doom tower reset", "when does the rotation end"). Use for any question about Doom Tower progress, rotations, secret rooms, keys, or a team for a tower floor.
---

# Doom Tower

## 1. Read the tower

Call `doom_tower_status`.

- Pass `stuck=True` when the player says they are stuck or asks for help beating a floor. Otherwise leave `stuck`
  empty: memory cannot tell whether the player is stuck.
- Use `refresh` false only when the game is not running. Then say the read is from the last saved read and give its
  age (`read_at`). Show anything in `warnings`.

## 2. Report it

Report, in this order:

- **Stale read first.** If `secret_room_advice.recommendation` is `refresh_needed`, lead with it: the read is stale or
  the rotation has ended. Say so, tell the player to open the game and ask again, and give no farm advice.
- **Reset warning next.** Otherwise, if `secret_room_advice.reset_warning` is true, lead the whole answer with the
  warning and the list of open secret rooms (difficulty and room), whatever else was asked. Refer to a room by its
  `stage_id` when its `room` is null.
- **Rotation and time left.** `rotation.code`, `days_left` and `hours_left`. When `ends_at_derived` is true, say the
  end time is worked out from when the rotation started and how long it lasts, not read from the game.
- **Per difficulty.** Highest floor cleared, the next floor and what is on it (its waves, or its boss), and the
  highest boss floor already cleared (the best one to farm). If a difficulty has `floor_map_known` false, say the
  floor map could not be matched (see `missing`) and that its farmable boss floor is unknown.
- **Open secret rooms.** The ones not yet passed, per difficulty. Use `stage_id` when `room` is null.
- **Keys.** Gold and silver held.

Write "not read" for anything listed in `missing`, with its reason. Never fill a gap from memory.

## 3. Apply the strategy

This is the plugin's Doom Tower strategy. `secret_room_advice.recommendation` and `reason` apply it; state the
recommendation and why.

- If `stuck_source` is `tower_complete`, say every difficulty is done, so the tower is treated as stuck.
- `farm_secret_rooms`: either the player is stuck with rooms open, or the reset warning fired. Name the open rooms
  and quote `reason`.
- `spend_silver_keys`: name the farmable boss floor (`farmable_boss_floors`, per difficulty). If the value for a
  difficulty is `{"unknown": true, ...}`, the floor is unknown (the floor map did not match, see `missing`): quote its
  `reason`. If it is null, no boss floor is cleared in that difficulty yet. Never name a floor in either case.
- `progress`: keep climbing and leave secret rooms until stuck or the reset is close; quote `reason`.
- `no_farmable_boss`: say the player is stuck and holds silver keys, but has cleared no boss floor to spend them on.
- `nothing_open`: say no secret room is open and no silver keys are held.

- Do not do secret rooms while still progressing up the floors.
- When hard stuck on a wave floor or a boss floor, farm the open secret rooms (they give silver keys). Then spend the
  silver keys on the highest boss floor that can be farmed.
- Always clear the open secret rooms before the rotation resets.

Do not state reward amounts or key costs. The tools are the source of game facts, and they do not give these.

## 4. Team for a floor

When the player is stuck or asks for a team:

1. **Delegate to the `dungeon-scout` subagent.** Pass it:
   - place = the rotation code (`rotation.code`, for example DoomTower1; it is `find_stage`'s `location`), so the
     rotation resolves. If `rotation` is
     null, the status has no floor data either: ask the player for the floor number and the enemy names they see,
     and pass place "Doom Tower" with those, so the scout's lineup flow picks the rotation.
   - stage = `stage_number` of the floor (`next_floor.stage_number`, unless the player names another floor). This is
     the stage number `find_stage` expects, not `stage_id`.
   - the difficulty
   - the enemy names from that floor's `waves` (for a boss floor, `boss.wave_enemies` and `boss.name`) as a backup
   - any champions the player wants included or left out, and whether to save the team

   If `stage_number` is null, say "not read" for that floor and do not guess a number. Relay the scout's answer.
2. **Offer more teams.** Offer one for each open secret room (`open_unpassed[]`, they are stages too) and one for the
   highest farmable boss floor (`highest_boss_floor_cleared`). For a secret room, pass place = `rotation.code`, stage =
   that entry's `stage_number`, and the difficulty only: room entries carry no enemy names. For the farmable boss
   floor, pass the same three plus its enemy names as backup. Refer to a secret room by `room`, or by `stage_id` when
   `room` is null. If `stage_number` is null, say "not read" and do not guess. Run these only when the player agrees.
3. **Write the report and save the team** by following steps 2 to 4 of the `team-for-stage` skill (gear follow-up,
   report from its `report-template.md`, index line, `teams` save, follow-ups). Use the file name
   `reports/teams/doom-tower-<difficulty>-<floor>-r<n>.md`, where `r<n>` is `r` plus the last digit of
   `rotation.code`, for example `doom-tower-hard-57-r2.md`. For a secret room use `room<number>` in place of the
   floor, for example `doom-tower-hard-room1-r1.md`; use the `stage_id` when `room` is null. Lowercase, hyphens, no
   spaces.

Never explain boss mechanics or pick champions from memory. Use the tools.
