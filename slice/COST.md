# Slice build cost, first measurement (2026-11-25)

The plan (tech.md, Phase 2) asks for cost per finished minute. This is the first data
point. Read it as a floor for agent-built gray-box work, not for the shipped game.

## Measured (established, from timestamps and file counts)

| Item | Value |
| --- | --- |
| Agent wall-clock, first file to signed builds | about 36 minutes (21:53 to 22:29 UTC) |
| Code | 5,779 lines: core rules 1,938, presentation 2,712, tests 441, content tools 688 |
| Content | 32 dialogues, 4,290 words, 3 fights, 2 tile maps, 5 world-map nodes |
| Art | none new: reused the device-test gray box |
| Compute and tokens | not measured in this session |
| Human review rounds | 0 so far |

## Play length (hypothesis: a bot time model, not a person)

The bot plays 4 personas x 4 seeds and charges 200 words a minute, 4 s a choice,
25 s a booking, 6 s a fight action and 15 s a menu. 16 of 16 runs finished M1 and M2.

| Persona | Family | Act 0 | Day Zero | Act 1 | Total |
| --- | --- | --- | --- | --- | --- |
| talker | 2.5 | 26.0 | 7.3 | 5.6 | 41.5 |
| fighter | 2.5 | 26.5 | 7.5 | 7.4 | 43.9 |
| go kit | 2.5 | 27.3 | 7.5 | 6.4 | 43.7 |
| skeptic | 1.0 | 24.9 | 7.2 | 6.4 | 39.4 |
| Design budget | 5 | 85 | 8 | 52 | 150 |

## What it says

- Cost: about 36 agent minutes for about 40 bot minutes of play, near 1 agent-hour
  per hour of gray-box play. Confidence: low. One sample, the bot's minutes are
  likely short of a real player's, and target art, review and fixes are not in it.
- Both acts are outside the pacing band. Act 1 runs 6 to 7 minutes against 52; Act 0
  runs 25 to 27 against 85. Day Zero is in band. The slice needs about 3.5x its
  Act 0 content and 8x its Act 1 content to reach band, so the cost per finished
  minute will rise as content, not code, becomes the bulk.
- Variance is low: every persona got the same M1 end on every seed (All Home). Either
  M1 is too easy or the bot's route is too fixed; real play will tell.
- The Go Kit persona ends with a running Rig but only 2 of 7 Bedrock, against 5 to 6
  for the talker and fighter: the vehicle competes with the fridge card, as intended.

## Next measurement

Prime's real play report (summary screen, Copy report) gives minutes per segment.
Fitting the bot's time model to that is the plan's mitigation for "bots pass pacing
that people miss".

## Second measurement (2026-12-01): bot balance pass

The bot now walks the Act 0 street (0.16 s a tile, 2 s a tap), plays each week's
orange "!" task and the scene after each fight, and adds a fifth persona, **bedrock**,
which books whatever the fridge card names next. It also checks replay determinism
and two Bedrock and Bets gates: the bedrock persona meets 7 of 7 in 9 to 13 blocks,
and every persona finishes M1 and M2. 5 personas x 20 seeds, 100 of 100 runs pass.

| Persona | Act 0 before | Act 0 now | Act 1 before | Act 1 now | Bedrock at Day Zero | Profile at Day Zero |
| --- | --- | --- | --- | --- | --- | --- |
| talker | 24.8 | 35.9 | 5.6 | 5.6 | 7 | 24 (was 9) |
| fighter | 25.3 | 37.0 | 8.9 | 7.9 | 6 | 24 (was 9) |
| go kit | 26.1 | 37.2 | 7.1 | 6.1 | 6 (was 3) | 24 (was 9) |
| skeptic | 24.0 | 27.6 | 6.4 | 6.4 | 2 | 10 (was 7) |
| bedrock (new) | - | 35.0 | - | 5.2 | 7, in 10 blocks | 19 |
| Design | 85 | 85 | 52 | 52 | 7 in 9 to 13 blocks | near 20 for a Bedrock family |

Most of the Act 0 gain is measurement, not new play: the old bot skipped the street.
Both acts are still short of band (Act 0 at about 42%, Act 1 at about 11%), and no
number change closes that honestly. The gap is content: M1 and M2 run about 6
minutes against f4.md's 24 and 18.

Rule changes in this pass, each from a design line the slice had missed:
- A household that first reaches Trust 2 joins the Circle and knows the plan:
  Profile +3 (prep90.md). A Bedrock family now lands near Profile 20, so the
  Noticed knocks in Act 1 can fire as written.
- Family Buy-in averages the four other members, not the hero (mechanics.md).
- Bot only: past the end of a persona's plan, an empty block takes the fridge
  card's pick (prep90.md), instead of another Sunday Dinner.

Still off design, left for a decision: Buy-in reaches All In (75+) for every persona
by Day Zero, because Sunday Dinner (+6, no weekly limit in prep90.md) outruns every
cost. M1 ends All Home in 100 of 100 runs, partly because of that and partly because
the bot's route is the fastest one. Fights against the hungry end in about 3 rounds,
which fits that archetype's "first Wound" end but sits under loops.md's 4 to 6.
