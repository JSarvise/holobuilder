# Optimizer options

Every option of the Optimizer's **Options** panel, in the panel's order. Generated from
the page itself (`tools/oss/options_glossary.py`): the wording is the app's own.

## Event *(Event goal only)*

- **Event goal**: Choices: Event Points (default); Event Song Score.
- **Live Boost** *(Event Points only)*
- **HoloPass** *(Event Points only)*: Choices: On (default); Off.

## Holomem Rating *(rating)*

- **Search**: Choices: A team per song (default) — The best team for each song; One team for every song — The team that raises your rating the most over her songs.
- **Holomem Boards of the one team**: Choices: One setup for every song (default) — Nothing to reset or move between songs; A setup per song — Between songs you reset nodes (1,000 Hologold each) and move Connect cards.
- **Rank by**: Choices: Max (default) — Every Active Skill fires: the ranking keeps your best run; Expected — An average run.
- **Songs to search**: All of them, 20 at most, for a team per song by Max. It starts at 5 where each song takes longer: one team for every song, Expected, boards that are not optimized, resets with a limit, a minimum gain or no refund, or secondary targets with unlimited cubes. Choices: 3; 5; 8; All (default).
- **Teams per song**: Choices: 1; 3 (default); 5.
- **Only songs you own** (switch)

> The songs searched are her best by chart; tick others in the list.

## Cards

- **Which cards**: Choices: My cards (default) — Your cards at their real level, bloom and SP training; My cards, upgraded — Your cards at a level, bloom or SP training you choose; Maxed account — Every 5★ card at max level and bloom, complete Holomem Boards, no material limit.
- **Level**: Choices: Real; 20; 30; 40; 50; 60; 70; Max.
- **Bloom**: Choices: Real; 0; 1; 2; 3; 4; 5.
- **SP training**: SP Train: each card's level cap by rarity. Choices: Real; 0; 1; 2; 3; 4.
- **Do not lower cards** (switch): A card already above these values keeps its own.
- **Member Power-Up**: Worked out from the level of every card you have. Type another one to search with it; each Cards choice keeps its own.
- **Card pool** *(Score goal only)*: Choices: All (default); 5★ only.
- **Platform**: Choices: Mobile (default); PC.

## Holomem Boards

- **Optimize Holomem Boards** (switch): Off: every team plays on your boards as they are now.
- **Max Holomem Board Pt** (switch): Every holomem at level 50.
- **Every holomem invited** (switch): A holomem you have not invited plans at max level.
- **Unlimited Cubes and Hexas** (switch): Off: boards are planned within the cubes and hexas you hold.
- **Don't refund resets** (switch): A reset returns no cubes or hexas.
- **Resets allowed (1,000 Hologold each)**: Choices: No limit; 0; 5; 10; 20; 50.
- **Minimum gain per reset**: A node is reset only if that raises this team's score by at least this much (0.05 % of 2.4M is 1,200 points). A reset node is lost for your other teams too. Choices: Nothing (resets are free); 0.01 % of the score; 0.05 % of the score; 0.2 % of the score.
- **Branches the plan may change**: Choices: Green (default); Blue (default); Red (default); Yellow (default).
- **Secondary targets**: Choices: Choose on the board.

## Song: in general *(Score goal only)*

- **Charts averaged**: Each song is played at its hardest chart up to your level. Choices: Every song (default); From a level.
- **From level**: Leaves out the songs whose chart is easier than this.

## Leader

- **Holomem**: Choices: Any holomem.
- **Outfit**: Choices: The best outfit she has.
- **No leader overlap** (switch): No member card of the leader’s own holomem.

## Pinned cards

- **Must include**
- **Ban**

## Search

- **Rank by** *(Score goal only)*: Choices: Expected (default); Max.
- **Teams to show** *(Score goal only)*: Choices: 3; 5 (default); 10; 20.
- **Rank by** *(event_song)*: Choices: Expected (default); Max.
- **Teams to show** *(Event goal only)*: Choices: 5 (default); 10; 20.
- **Score for AUTO** (switch): Notes score like a GREAT and combo-gated skills stay at their base value.
- **Multi Live (FEVER)** (switch) *(score event_song event_points)*: Ranks teams for a room whose fever succeeds, by what they add to its MULTI SCORE or by its Event Pt. The Event Pt shown count only your own part of the room; the Multi Live calculator adds the others'.
