---
name: trogly-status
description: One status report for the player's RAID Shadow Legends account - highest dungeon stages cleared, win rates and clear times per team, Hydra, Chimera and Clan Boss records, Doom Tower floors, and open goals. Use for "where am I", "my status", "my progress", "what's my highest dungeon", "how often does my team beat Fire Knight 5", "which team clears Dragon hard fastest", or any question about records and clear rates.
---

# Account status

Answer from the `trogly` tools only. Never fill a stage, rate, or time from memory of RAID in general.

## 1. Gather

Run these, in this order:

1. `refresh_account` if the game is open and the data is over about 30 minutes old (it also imports battles).
   Otherwise `import_battles`, so the records include the latest fights.
2. `encounter_records`. For a full status leave the filters empty. For one fight, filter: `region` matches part of
   the game's region code or name, which can differ from what players call a dungeon; `encounter` takes a kind
   (`hydra`, `chimera`, `clan_boss`, `arena`) or one encounter (`hydra:hard`). If a `region` filter finds nothing, call
   again without it and pick the stage from the labels; don't guess region names. Pass `by_team=True` when the
   question is about which team or how reliably.
3. For a full status also: `account_summary`, `goals` (list, open), and trogly-knowledge `doom_tower_status` (with
   `refresh` false when the game is not running). If trogly-knowledge isn't installed, skip Doom Tower and say that
   plugin is needed for it.

## 2. Report

A full status, short sections in this order:

- **Dungeons.** From `highest_cleared`: per dungeon and difficulty, the highest stage won (use `label`). Add the win
  rate and average win time for that stage from `encounters`.
- **Bosses.** Highest Hydra and Chimera difficulty won or finished, with best team damage. Clan Boss: fights and best
  damage only; the journal can't tell its difficulty.
- **Doom Tower.** Per difficulty the highest floor cleared and the next boss floor, plus open secret rooms and keys,
  following the trogly-dungeons doom-tower skill's reporting rules when it is installed.
- **Arena.** Wins and losses per kind, if any were recorded.
- **Goals.** Open goals, one line each.
- **Account.** Level and power from `account_summary`, one line.

A question about one fight or team: give the encounter's label, then per team (from `teams`) fights, win rate,
average and fastest win time, and the champions. Lead with the most reliable team that has enough fights.

## 3. Rules

- **Small samples.** When an entry has `too_few`, give the counts ("2 wins from 3 fights"), not a percentage, and say
  it is too few to call a rate.
- **Say what's missing.** Quote the tool's `notes`: records only cover fights since the journal started (give the
  date), and Trogly doesn't record whether a fight was on auto, so never say "on auto". Only `stage:` encounters have
  a `label`. When a stage's `label` is null, name it by its encounter; say the stage map isn't loaded only when the
  notes say `knowledge.json` is missing.
- **Nothing recorded** for a mode means "no fights recorded", not "not cleared".
- **Read-only.** Suggest what to try in game; never claim Trogly changed anything.
- **Save on request.** If the player wants to keep a team for an encounter, offer `teams` save (see trogly-ledger).
