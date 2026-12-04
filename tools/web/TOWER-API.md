# Challenge Live: HTTP API (backend contract)

The game's client calls the mode "LiveTower". Rules and table shapes:
`src/hbuilder/domain/live_tower.py`; routes: `tools/web/hbweb/tower.py`. The evidence for each
rule is in `docs/dev/research/challenge-live/`.

Nothing assumes how many towers, stages, songs or bonus members there are, which stages must be
played, or what they pay: all of it is read from `main_LiveTower.json` and
`main_LiveTowerStage.json` (written by the refresh). A rule the game has not confirmed is a
parameter, and a page says when a figure rests on one (`rules[].status`).

| method | path | what |
|---|---|---|
| GET | `/api/tower` | every tower, its stages, the songs they use, the account's progress |
| POST | `/api/tower/run` | search one stage: a job (`/events/<id>`, `/cancel/<id>`) |
| POST | `/api/tower/route` | plan the way up to a goal stage: a job like the one above |

## GET /api/tower

```json
{"available": true, "jobs": ["run", "route"], "route_boards": ["as_is", "plan"],
 "songs": {"m0047": {"music_id": "m0047", "title": "ALiCE&u", "singer": "Ayunda Risu",
                     "singer_type": "solo", "characters": ["chr-03001"], "jacket": "/jacket/m0047",
                     "charts": [{"difficulty": "HARD", "level": 17, "notes": 639}]}},
 "towers": [{"id": "live_tower-default-001", "kind": "PERMANENT",
             "start_ms": 1795554000000, "end_ms": null, "cleared": 79,
             "stages": [{"number": 80, "clear_score": 2440000, "songs": ["m0047"],
                         "bonus_permil": 200,
                         "bonus_members": [{"chr_id": "chr-03001", "name": "Ayunda Risu", "icon": "/chricon/chr-03001"}],
                         "must_play": true,
                         "unit": {"s": 2478000, "a": 1911000, "b": 1470000},
                         "rewards": [{"kind": "STONE_TOTAL", "id": "", "name": "Star Cubes",
                                      "quantity": 200, "icon": "/itemicon/img_resource_thumb_stonefree"}]}]}],
 "rules": [{"id": "skip_count", "status": "UNKNOWN", "text": "How many stages a high score skips."}]}
```

- Without the tables: `{"available": false, "reason": "...", "towers": [], "rules": []}`, still a 200.
- `jobs`: which of the two searches below this server runs. A page offers only those.
- `cleared`: the last stage the account has cleared, from its achievements' own counter; `null`
  when they do not say. The page then asks, and lets the player correct it either way.
- `bonus_permil` is what ONE card of a bonus holomem adds. A team's bonus is the sum over its five
  members; the leader adds nothing unless their card is also one of the five.
- `unit.b` is the Unit Score the stage asks for, compared with the team's Unit Score with the song
  chosen PLUS its bonus, `base * permil // 1000`. `a` and `s` only grade it.

## POST /api/tower/run

The body is `/api/search`'s (`assumptions`, filters, `play`) without `song`, `difficulty` and
`objective`, plus:

| field | default | what |
|---|---|---|
| `tower`, `stage` | the first tower, its next stage | which stage |
| `songs` | every song of the stage | a subset of it |
| `max_level` | none | the hardest level the player clears. Every chart within it competes: a lower difficulty is searched when it can do better, with no threshold |
| `min_chance` | 0.9 | the chance the player accepts, 0..1. It decides each row's `class` and what `sort: "chance"` is enough of |
| `sort` | `"chance"` | `chance`, `floor`, `expected`, `max`, `cost` |
| `top` | 20 | rows (up to 200) |

Without `assumptions` the account is taken as it is: its cards, its boards, its Connect cards. The
stage's bonus is always the stage's own; a body's `formation` is ignored here.

202 `{job_id, opts}`. Events are the search job's: `plan`, `stage`, `progress`, then `partial`
(`{payload}`, the answer so far, after every step), `result` (`{payload, elapsed_ms}`),
`cancelled` / `error`, `end`.

A `progress` event is the Optimizer's, with `tower: {song, songs, chart, phase}`: which of the
stage's songs it is on, its chart, and whether it is a first `look`, a whole `search` or the one by the Unit Score (`unit`).

How it goes: a brief look at every song, whose best teams are worked out on each of its charts (the
first answer), then whole searches from the most promising chart down. When none of those teams can
start, teams are searched by their Unit Score instead, and the charts go on only if one can. With boards planned within
the materials (or under any lever that plans them again) the account's boards as they are go first,
through all of that, and the plans after: one answer holds both, the free teams and the planned ones.

`payload`: `{tower, stage, clear_score, min_chance, sort, songs: [...searched], ranking: [row]}`,
with `only_ineligible`, `blocked` (teams left out for their Unit Score alone: their Max reaches the
target), `unit_search`, `classes` (the candidates of each class, before one row a team is kept),
`ranking_size`, `other_charts` (the first row of each chart that has none in `ranking`), `other_orders` (the first
rows of every other `sort` that neither of them has, so the answer can be put in another order without a
new search; a team may be there in its other slot order), `failed` and, from the Optimizer's answer, `basis_id`, `basis`, `assumptions`,
`notes`, `filters` and `play`. `unit_search` is null, or, when no team
found can start or some are `blocked`, what was tried for one that can: `{boards, tried, able, need,
best, song, leader, members, by_bonus, planned}`, climbs by the Unit Score with its bonus, one for each
song and number of bonus members, over `tried` teams of which `able` reach `need` on some song, and
the highest found with its song and team. `by_bonus` is the highest of each number of bonus members,
`[{bonus_members, best, song, leader, members}]`. `able` 0 means none was FOUND, not that the account has
none. It is of the boards the teams were on (`boards`); boards planned within the materials are not climbed.
When none can start on those either, the highest of the climbs are planned each for its song, and
`planned` is `by_bonus` of the highest of every team on planned boards (empty without them).
`songs[]` is `{song, charts: [{difficulty, level, searched}]}`:
`searched` false is a chart whose look stayed more than 3 % below the best of the stage by the
expectation, the low percentile and the Max alike, and whose chance of the target, with its scores 3 %
higher, stays below the best one; its rows are the look's teams. With boards planned
within the materials, a song with none of its charts planned is left at 20 %, and a chart of one that
has by its look raised by what the plans raised that song; while no team can start on planned boards
none is left. A row is a `/api/search` ranking row (leader, members in slot order, board plan, costs, resets, Connect
changes, export) with its own `song`, `difficulty`, `level`, and:

```json
"tower": {"permil": 400,
          "unit": {"base": 1441992, "bonus": 576796, "total": 2018788, "need": 1470000, "grade": "A"},
          "score": {"floor": 0, "p10": 0, "p50": 0, "p90": 0, "expected": 0, "max": 0},
          "chance": 0.93,
          "ahead": [{"number": 81, "clear_score": 2450000, "must_play": false, "chance": 0.91}],
          "class": "likely",
          "can_start": true, "exact": false, "bin_width": 10, "law": "fine"}
```

- `members` and `member_order` are the slot order every figure is of.
- `objective` (`expected` | `max`): whose slot order and board plan the row plays. `/api/row-detail`,
  the board plan and the export take the row with its own `song`, `difficulty`, `objective` and
  **`assumptions`** (the payload's are the request's; a row on the account's boards says so in its
  own), and **`formation: payload.play.formation`**, or their figures are of a run without the
  bonus. `.hbteam` files keep it (`hbteam.REQUEST_KEYS`).
- `cost` (boards planned within the materials only): `{resets, hologold, buys, points, materials,
  connect}`, what the row's plan takes from the account as it is. `materials` is net: a negative
  amount is one the resets give back. Without it the row costs nothing.
- The order. `sort: "chance"`: the rows that reach `min_chance` first, the cheapest of them first;
  then by chance, and where two chances agree to 0.01 % by `p10`, then `floor`. `cost` compares
  resets, then materials, then `connect` (sockets whose card changes).
- `unit.base` is the deck screen's Unit Score with the row's song chosen, at the row's slot order, and
  `can_start` is `unit.total >= unit.need`. A team may start on one song of the stage and not on another.
- `fixed_order: true`: another slot order scores more, and with it the Unit Score is not enough to start
  (a support that pays one of two tied members pays the one in the earlier slot). `/api/row-detail` takes it
  with `member_order` and gives the figures at that order.
- `exact: false`: the law's scores were grouped in bins of `bin_width` points to be held; its two
  ends stay exact, a chance in between is off by what a shift of a few bins makes.
- `law`: `exact` (no bins), `fine` (about 10 points) or `coarse` (about 100 points, 2e-4 of chance at
  the most measured). The rows of a `partial` may be `coarse`. Those of the `result`, `other_charts`
  and `other_orders` included, are not, but for one whose full law could not be worked out (`failed` says why).
- `refined: "common"` with a `common_board` is a row on boards stated whole, those an earlier stage of a
  route leaves in place: `/api/row-detail` scores it on them, sent back as it came.

- Every figure is of the BOOSTED score: the bonus multiplies each note before it is rounded up, as
  in the game. A score multiplied afterwards is not the same number.
- `chance`: of reaching the target in one play, from the exact distribution of the run, with every
  note hit as the search assumes. That two plays are independent is an assumption: the server
  sends a new seed for each.
- `ahead`: the chance of also reaching each later stage's target, up to the first that must be
  played. It is NOT the chance of skipping it: how the game decides that is not known.
- `class`, the first that holds: `ineligible` (Unit Score under `need`), `impossible`
  (`max` < target), `certain` (`floor` >= target), `likely` (`chance` >= `min_chance`),
  `possible`.
- An ineligible team stays out of the ranking unless nothing else is left; the payload then says it.

## POST /api/tower/route

`src/hbuilder/domain/tower_route.py` plans over the teams the stage search finds. The body is
`/api/tower/run`'s without `stage`, `songs`, `sort` and `top`, plus:

| field | default | what |
|---|---|---|
| `cleared` | the account's | the last stage cleared: after a real play, send the new one to plan again |
| `to` | the last stage | the goal, cleared by the route |
| `min_chance` | 0.9 | the least chance each played stage must have |
| `skips` | `"none"` | `"none"`: every stage is played, what is certain. `"by_target"`: a play also clears each next stage whose target it reaches, up to the first that must be played. The second is a HYPOTHESIS and the page says so |
| `rewards` | `false` | whether what the stages pay can be spent further up |

202 `{job_id, opts}`; the same events, each `partial` a better answer than the last, and a
cancelled job keeps the last one. `payload`:

```json
{"tower": "live_tower-default-001", "cleared": 79, "to": 90, "min_chance": 0.9,
 "skips": "none", "rewards": false, "complete": false,
 "assumptions": ["Attempts are independent draws from the supplied score law."],
 "routes": [{
   "names": ["Lowest cost", "Balanced"], "reaches": 90,
   "left": {"hologold": 3200, "materials": []},
   "expected_plays": 11.4, "min_chance": 0.9, "finish_by": [0.0, 0.0, 0.31],
   "cost": {"resets": 0, "hologold": 0, "connect_changes": 0, "team_changes": 4, "materials": []},
   "steps": [{"stage": 80, "clears": [80], "chance": 0.93, "same_setup": false, "reorder": false,
              "change": {}, "board_state": {}, "bench_slots": {}, "cost": {}, "row": {}}]}]}
```

- `routes` offers up to four policies to the goal, labelled `Lowest cost`, `Safest`,
  `Fewest plays` and `Balanced`. A funded search can also offer a `No spending` route
  with `reaches < to`: its steps meet the requested probability through that earlier stage.
  `Fewest plays` compares expected plays rounded to two decimal places. `Safest` compares
  the probability of finishing by the deadline, then the lowest first-attempt probability,
  both at the displayed tenth of a percent. Exactly zero and exactly one have separate ranks.
  Ties use the same spending order as `Lowest cost`. The underlying metrics keep full precision.
  If nothing reaches the goal, `reason` and `blockers` describe the missing continuation.
  With skips disabled, `Furthest reached` gives the affordable steps verified beyond the
  no-spending route when the search still falls short of its goal.
- `steps` gives the most likely way up in play order. `clears` lists the played stage and any
  skipped stages. A route's `min_chance` is the lowest first-attempt clear probability across
  all reachable steps of its policy. With skips enabled, a less likely landing can determine
  that minimum even when the displayed steps all have higher chances. Each `row` is a `/api/tower/run` row in the slot order scored on that stage.
  `same_setup` is true when the preceding step used the same lineup in the same order.
  `reorder` is true when just the slot order changes. Both flags are false on the first step.
  Reordering the same five members under the same leader costs zero team changes.
- The `route_boards` property of `GET /api/tower` lists the accepted `assumptions.boards` values.
  `as_is` uses current boards.
  `plan` first tries those boards, then plans purchases for shortlisted teams on stages
  that block progress or limit the current route's reliability. Cards use their captured levels by
  default. The owned cards accept the stage search's `level`, `bloom`, `sp_training` and
  `keep_higher` levers before the first stage and throughout the policy. Costs for the card
  upgrades are excluded. Starting boards, socket placements and wallet come from the captured account.
  Purchased boards and their installed Connect cards carry forward. The planner checks the
  wallet before each change. A later refund can finance subsequent stages.
- `max_resets` limits the sum of resets along each possible sequence. `no_refund` turns off
  material refunds. With `infinite`, materials and Hologold are accounted for without a
  spending limit. `max_points` assumes maximum character-level board points. The charge
  for moving Connect cards in the game is unconfirmed. By default rewards stay unspent.
  With `rewards: true`, item rewards enter the wallet after the corresponding stage clears,
  including stages cleared by a skip. Initial plans supply candidate node and socket targets.
  On a later stage the search also builds affordable purchases from the boards, cards and
  wallet left by earlier stages. It tries team-only purchases, unchanged sockets and a
  limited number of resets. The shortlisted layouts are checked with the stage score law.
- `board_checks` records the targeted stages, their Unit Score and song-score requirements,
  the number of planned rows evaluated and the highest chance and ceiling among eligible
  planned teams on the starting account. Later steps use their actual remaining wallet
  and their inherited boards. Blockers distinguish those reachable states from a stage tested
  on its own.
  `incremental_layouts` and `incremental_best_chance` describe the verified incremental
  alternatives at the incoming states searched.
- Progress phases `screen_layouts` and `verify_layouts` score a purchased layout across
  the charts leading to the next unresolved stage. The solver compares coarse laws, verifies
  every branch of a selected policy and recomputes the route before sending it.
  A captured law is reusable when both the team and its effective off-team board bonuses match.
- After a funded route reaches the goal, the search tries stronger teams on the three least
  reliable steps of its lowest-cost policy. Each team uses the boards and bench installed at
  that step. A verified improvement triggers another route comparison and a partial result.
- `future_plans` lists layouts prepared for later stages and tested from the first stage
  that needs a purchase. Each entry names the stage the layout was designed for, the first
  stage where it can be bought (`buy_from`), and the strongest verified chance tested on
  that layout at each subsequent stage (`null` means no eligible team was found there).
  An entry with `eligible: false` found no eligible funded setup for its target.
  The route compares its existing purchases with keeping each future layout and switching
  to a later one. It charges every switch against the wallet available at that step.
- If the requested minimum leaves the goal out of reach, `routes` can contain a prefix.
  An optional `risk_alternative` has the same shape as a full route and records a funded
  policy reaching the original goal at a lower minimum. Its `min_chance` gives the verified minimum for that policy.
  The search compares the named candidates retained at the relaxed threshold. Other affordable
  policies may have a higher minimum. The first blocker's `reason` gives the reported chance too.
- `cost.card_changes` counts a replaced leader and each member card coming in. A new slot
  order costs zero, as does choosing the first lineup. `Fewest card changes` favours a shared
  core across the route. Each step's `row.common_board` states the complete setup and order
  for row detail, including off-team nodes and Connect slots.
- The shared-team pass screens lineups on their charts by mean and ceiling and tries member
  and leader substitutions on the stages still below the requested chance. It checks Unit Score
  before computing a score distribution. A smaller distribution ranks candidates.
  Before it publishes a route, the job confirms each team
  on every possible landing with the full stage scorer, including landings outside the displayed
  sequence. A distribution that already enumerated all outcomes needs no second calculation.
- Route and step `cost` contain `resets`, `hologold`, `connect_changes`, `team_changes`,
  and `materials`, a list of `{id, name, icon, quantity}`. Quantities are net purchases,
  so a refund can give a negative value. Route cost sums the displayed sequence.
  `left` gives the remaining Hologold and the remaining quantities of the materials that
  sequence used or returned.
- Each step's `change` is relative to the preceding boards or, at the first step, today's
  boards. `buy` and `reset` map character IDs to node-ID lists. `connect` is a list of
  `{chr_id, node_id, from, to}` with nullable card IDs. Empty sections are omitted.
  Changes include characters on the bench. `board_state` and `bench_slots` describe the
  installed setup in the shape used by `/api/row-detail`.
- `finish_by[n]`: the chance of reaching the goal in at most n plays, failures included.
- `complete`: every combination of the teams GIVEN to the planner was considered. It never means
  that no better route exists, and a page must not say "optimal".
