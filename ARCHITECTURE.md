# Architecture

holobuilder answers one question: *which leader and five members score the most, with the cards
this account really has?* Everything else feeds that answer or shows it.

```
 the game's install + the game's servers
        │  tools/refresh/refresh_all.py   (one command, about 30 steps)
        ▼
 tools/recon/proxy/dumps/   data/cards.json   data/owned.json   state/collection.json
        │  read by
        ▼
 src/hbuilder        the model: cards, skill gates, scoring, Holomem Boards, searches
        │  called by                         ▲ same results, faster
        ▼                                    │
 tools/web           searches + server  ── tools/web/kernel/*.c
        │  http://127.0.0.1:8731
        ▼
 tools/web/static    the pages (Optimizer, Upgrades, Event, Challenge Live, Collection, Holomem Board,
                     Gacha, Park, Holowork, Inventory, Achievements)
        ▲
        │  started by either
 tools/local   setup / refresh / start, from a clone on a PC with the game (Windows or Linux)
 tools/app     the Windows desktop app: installer, launcher, signed updates, its server
```

One rule runs through all of it: **a speed-up never changes a result.** The C kernels are
compiled with flags that keep floating point bit-identical to the Python they replace, tests
compare the two, and a golden harness (`tests/golden/`) replays whole searches and compares
every number.

## The data: `tools/refresh`

`refresh_all.py` runs every step in order and prints what changed; the step table (what each
step runs, and which need the network or the account) is `refresh_steps.py`. Each step is one
script and can be run alone. Everything lands in `tools/recon/proxy/dumps/` (the data folder,
several GB, never in git), except the card catalogue (`data/cards.json`, to which new cards are
only ever **appended**) and the owned list (`data/owned.json`, also append-only).

| Steps | What they make |
|---|---|
| `master_index`, `level_tables`, `node_master` | the game's master tables, decoded to JSON |
| `account`, `inventory`, `board` | your account: cards with level, bloom and SP training, board nodes bought, items, the Park's day and every Free Chat read so far |
| `cards`, `import`, `add_cards` | the card catalogue |
| `charts`, `songs`, `chart_lib` | every song's notes and timing (`dumps/charts.json`) |
| `card_art`, `jackets`, `live2d`, `chibi`, `*_icons`, `park_export` | the pictures the pages draw |
| `event_*` | open events, bonuses, borders and history |

Reading the game's API needs the client's payload seed, which is not in this repository: the
refresh finds it in the PC's own game install ([docs/dev/game-keys.md](docs/dev/game-keys.md)).

## The model: `src/hbuilder`

Standard library only, no network. Every path the project uses comes from `paths.py`; the inputs
every scorer needs are read by `inputs.py`.

| Module (`domain/`) | What it does |
|---|---|
| `card.py`, `team.py`, `schema.py`, `loader.py` | cards and teams as values; the `cards.json` contract |
| `collection.py` | a card's stats from its level, bloom and SP training (the game's 32-bit formulas) |
| `gates.py`, `targets.py` | when a skill applies, and to whom |
| `scoring.py`, `score_breakdown.py` | a team's song-agnostic value and the deck screen's Unit Score |
| `song_chart.py`, `song.py` | a chart, and a team's score on it note by note (`score_song_detailed`) |
| `song_distribution.py` | the exact distribution of a run's score |
| `board.py`, `skilltree.py` | Holomem Boards: what nodes give, and the board as an editable selection |
| `board_node_values.py`, `board_plan.py`, `board_refine.py` | boards planned for a team: node values, the plan and its assembly, the refinements |
| `deck_panel.py`, `deck_panel_team.py` | the deck screen's Unit Score Details panel |
| `marathon.py` | event bonuses and Event Points |

The score model, formula by formula with the function behind each: [docs/score-model.md](docs/score-model.md).

`solver/` holds the search pieces that are not web-specific: `members_first.py` (members first,
leader second), `parallel_refine.py` (the exact per-song score across worker processes),
`common_board.py` (one setup of boards and Connect cards for several songs) and `objective.py`
(whether a search works for the Expected Score or for the Max).

## The searches and the server: `tools/web`

- `ondemand.py` runs a search when the Optimizer asks: it builds the inputs (`leaf_inputs.py`),
  searches leader and members together (`joint_search.py`, or `two_stage.py`: a fitted screen
  proposes member sets and the exact scorer decides), plans boards within your materials when
  asked (`materials_plan.py`) and scores the final rows exactly. `chart_check.py` decides when
  another difficulty of a song is worth a search, and `song_table.py` takes an Every song row song by song.
- `event_mode.py`: the same for events (`pool_board.py`: one setup for a Highlight draw);
  `rating_mode.py`: Holomem Rating; `row_detail.py`: everything a row's details show;
  `compare_view.py`: `POST /api/compare`, teams scored side by side under one set of
  assumptions (the Optimizer's "Now" figure). (Some routes keep older page names:
  Collection `/cards`, Gacha `/pulls`, Holomem Board `/holoboard`, Park `/parkview`.)
- `hbweb/tower.py`: the Challenge Live towers as the game's tables give them; the rules of a
  stage are in `src/hbuilder/domain/live_tower.py`. The page is `static/challenge.html`:
  `cl-tower.js` draws the tower, `cl-flow.js` the songs, `cl-search.js` asks for a stage's teams
  (`cl-run.js` follows the job, `cl-teams.js` draws them, `cl-detail.js` their boards and skill
  timing), `cl-route.js` for the route to a goal, and `cl-math.js` holds what the page works out by
  itself. `opt-options.js` is the options sheet that the Optimizer and this page share.
- `tools/upgrades`: the Upgrades page's engine. `run.py` runs it in a process of its own on a private
  copy of the state folder: `engine.py` scores the account with each new 5★ card or bloom,
  `shortlist.py` plans the boards of the ones that may matter, `report.py` turns the scores into gains and
  `obtain.py` says how each card is obtained. `cache.py` keeps a result under everything it was
  made from. The page asks for it through `hbweb/upgrades.py`.
- `kernel/`: the C kernels (`notewalk.c` the note walk, `cdvar.c` cooldown variants, `connect.c`
  Connect sockets, board assembly, the choice of a board's nodes and the Connect deal many charts share, `jointmatch.c` the team and bench Connect matching re-solved
  per team, `surrogate.c` the screen, `lawmerge.c` the merge of two run-score laws, `planfast.c`
  the constructive board planner, `teamscreen.c` the team screen by the Max, `teambuy.c` a team's
  boards and cards bought from exact tables). `cbuild.py` holds the list of them and decides which library
  is loaded: the one in `prebuilt/` (Windows x64, made with the app and the public repository) when
  it was compiled from exactly the sources on disk, else one compiled here with gcc. The server
  starts no search without them (`hbweb/about.py`), except those in `cbuild.OPTIONAL`: without
  `teamscreen` the searches that use it run on the engine before it, slower, and the server's log
  says so; without `teambuy` the boards are planned by `joint_plan.py`. `selfcheck.py` calls each one.
- `team_screen.py`: proposes teams by the Max, one song played for the player's own score. Each
  card carries the values of the boards it could buy (`board_curves.py`, from the planner's own
  tables), so the cards, the leader and the boards are chosen together in `teamscreen.c`
  (`teamscreen_ref.py` is the same in Python). The planner then plans the proposed teams' boards
  and the served score ranks them. A song's Score, Event Song Score of a song and Holomem Rating by
  the Max use it (`ondemand.TeamScreen`; an event's also looks for teams with each card that gives its
  bonus), and so does Upgrades (`tools/upgrades/screened.py`).
  `ondemand.screen_covers` says which runs it answers; with resets that are capped or paid for
  it does not order the teams well enough and the search answers. Holomem Rating asks it which of a holomem's songs count
  (`rating_mode.songs_to_search`): with the resets free it plans the screen's teams on every song,
  by the expected score in the order `team_expected.py` gives them; with a cap on the resets, and
  for one team, it searches the first five songs by the screen's values.
- `team_buy.py`: buys a team's five boards, the singers' and the Connect cards at once, for one chart, with the
  resets free. What each branch of a board can give under each class of Connect card is a table, the exact
  score is a product of a few sums of node amounts (`kernel/score_factors.py`), and `kernel/teambuy.c` searches
  the tables. The plan is scored and checked as every other one (`joint_plan.check`); a team, song or request
  the tables do not read is `Declined`, and `joint_plan.py` plans it. Holomem Rating with a team per song buys
  this way, by the Max and by the expected score; `ondemand.buys_from_tables` says for which requests. A row
  carries who bought its plan (`planner`), and its detail opens on that one.
- `held_boards.py`: the same tables for the boards as they are, where nothing is planned. They tell a
  team's Max and its expected score a hundredth of a percent off on average and up to half a percent
  at a single team, on one chart or on the mean of several, so every search on those boards (Score, Event, Highlight, In general, a song's Rating,
  Challenge Live) scores exactly only the few hundred teams they propose. Multi Lives and the Rating
  of several songs with one team still search the way `joint_search.py` does.
- `hbweb/`: the HTTP server (standard library). `router.py` maps each request to a feature module
  (`search`, `event`, `board`, `boardplan`, `collection`, `songs`, `gacha`, `park`, `upgrades`, `inventory`,
  `admin`, `static`); searches run as jobs (`jobs.py`) that stream progress to the page.
  `server.py` is the entry point.
- The board planner is `tools/refresh/board_plan_solver.py`. A plan is built by
  `board_plan_fast.py` (with `planfast.c`) and, for the Expected Score of one song, improved move by
  move on the team's exact score (`exact_exchange.py`; `connect_exact.py` places the Connect cards).
  An integer program solved with HiGHS answers what the builder does worse or cannot take: a limit on
  resets, branches or refunds held back, and the plans the exact score turns down. Where one set of
  boards serves several songs, the best teams of a search get a second plan from it, the whole
  purchase at once (`materials_plan.Funnel`), and each keeps the better of its two. For one song on maxed
  boards or with unlimited materials, `connect_exact.py` places the Connect cards of the best teams, each
  by its own score.

The server writes only the collection file; downloads and caches go through
`tools/app/content_store.py` (a test enforces this).

## Running from a clone: `tools/local`

`run_local.py` is what `setup`, `refresh` and `start` (`.cmd` on Windows, `.sh` on Linux) call.
It does what the desktop app does before reading an account, with the PC's own game install in
place of the server: it finds the account file and the region (on Linux inside Proton's prefix),
writes the client profile, finds the game's build constants in the install
(`tools/refresh/game_keys.py --find`), and runs `refresh_all.py` and `server.py` with those
settings. Guide: [docs/run-locally.md](docs/run-locally.md).

## The desktop app: `tools/app` (Windows)

- `installer.py` → `holobuilder-setup.exe`: installs a private Python and the app.
- `launcher.py`: checks for a signed update, syncs the shared data, reads the account, starts the
  server and opens the window.
- `content_store.py`: downloads the shared data by content hash, against a manifest signed with
  the release key (`signing.py`, Ed25519).
- `server/hb_auth.py`: the server side (sign-in, per-PC access keys, admin).

Serving your own installer: [docs/self-hosting.md](docs/self-hosting.md).

## Tests and checks

`python -m pytest` runs everything (`tests/` plus the `test_*.py` files beside the code); tests
that need game data are skipped until a refresh has built it, and none may write into the real
`state/` or `dumps/` (`tests/support/write_guard.py`). `ruff check`, `ruff format --check` and
`mypy` (configured in `pyproject.toml`; `pip install -r requirements-dev.txt`) run in CI with the
tests on Windows and Linux.
