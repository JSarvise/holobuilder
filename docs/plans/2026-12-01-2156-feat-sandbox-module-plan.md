---
title: Sandbox Module - Plan
type: feat
date: 2026-12-01
topic: sandbox-module
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-brainstorm
execution: code
---

# Sandbox Module - Plan

## Goal Capsule

**Objective:** A player can see what their own team scores, and what any change to it would score, without running a search, and can tell how much of a run comes down to single skill procs.

**Product authority:** The decisions in this Product Contract, made with the user in dialogue. The ideas behind them are in `docs/ideation/2026-12-01-sandbox-module-ideation.html` (I1–I4).

**Means:** a new read-only scoring route for one team that reuses Compare's parsing and the domain scorers (KTD1), with a forced-window option added to the exact distribution (KTD3), behind a new `/sandbox` page (KTD8).

**Authority:** Product Contract first, then the Planning Contract's KTDs, then the units. A unit that conflicts with an R-ID loses.

**Stop conditions:** stop and report if scoring at a chosen order cannot reproduce the best-order total for the best order, or if forcing every window to fire cannot reproduce Max (AE5). Either means the forced or ordered path disagrees with the scorer, which the "a speed-up never changes a result" rule forbids.

**Execution profile:** one pull request (the user asked for one PR, and nothing in the project's instructions requires a split). Built and shipped hands-off through `lfg`: implement, simplify, review, open the PR, watch CI.

**Open blockers:** None.

**Product Contract preservation:** Product Contract unchanged, except Outstanding Questions, whose planning questions are now answered in the Planning Contract.

## Product Contract

### Summary

Sandbox is a new page nested under Optimizer. It opens on the team you last used there, lets you swap any card in and edit level, bloom and SP training, and scores the result live: Expected on the focused song and on all songs, Unit Score, Overall Power, and the current slot order. It shows how your order compares to the best of the 120. It lets you pin any skill window to always fire or always miss and see where that run lands on the exact score distribution. It also ranks which procs matter most, and collapses into a card laid out for a single screenshot.

### Problem Frame

Today the Optimizer only shows teams its search found, and Compare needs two teams and can change only level and bloom. A player who wants to know what *their* team scores, or what one more bloom on one card would add, has no direct way to ask. The slot order is always shown as the computed best, never one the player chose, so they cannot see what their own order costs. Proc luck appears only as a p10–p90 line. After a disappointing run, nothing tells the player whether a single missed proc explains it or the team is simply weaker. Other rhythm-game calculators show an expected score only; none was found that answers "this run without that proc".

### Key Decisions

- **Its own page, nested under Optimizer in the nav rail.** It keeps Sandbox's settings separate and leaves the Optimizer untouched. Governs R1, R3. (session-settled: user-directed — chosen over a fourth goal inside the Optimizer page and over rebuilding Compare as the host: a goal would force the Optimizer's shared options to split, and reworking Compare changes a page that already works)
- **Opens on the last team used.** Governs R4, R5. (session-settled: user-directed — chosen over a deck picker that opens on deck 1 and over always opening deck 1: the player returns to what they were working on)
- **Any catalogue card can be swapped in, unowned ones marked.** This lets a player test a banner card before pulling. Governs R6, R27. (session-settled: user-directed — chosen over owned cards only)
- **Sandbox keeps its own song settings.** Governs R3. (session-settled: user-directed — chosen over sharing the Optimizer's saved settings and over fixed defaults: the player can try other assumptions without touching the Optimizer, accepting that the two pages may then disagree)
- **"Follow best order" can follow this song's best or the all-songs best.** Governs R15. (session-settled: user-directed — chosen over following only this song's best and over following only the all-songs best: the game keeps one order for every song, but the all-songs best is slow to compute)
- **Proc pins stay on their window number across edits.** Governs R23. (session-settled: user-directed — chosen over clearing the affected card's pins and over clearing all pins on any edit: pins are rarely lost, accepting that a pin can move to a different moment when a card's windows move)
- **Each window takes both a guaranteed-fire and a guaranteed-miss pin.** Governs R19. (session-settled: user-directed — the first draft named only "what if this proc didn't happen"; the user asked for both directions)
- **Board-node editing comes later; boards are the account's own.** It takes the heaviest piece out of the first version. Governs R8. (session-settled: user-directed — chosen over full board editing in this work)
- **Sharing is a screenshot-ready card, not a saved file.** Governs R27, R28. (session-settled: user-directed — chosen over saving and sharing scenarios as browser drafts and `.hbteam` files, removed for now)
- **One plan covers the page, the proc sandbox, the proc ranking and the summary card.** (session-settled: user-directed — chosen over a core-first plan with the proc tools in a later brainstorm)
- **A "Load saved deck" list sits next to "last team used".** Without it the deck-screen success criterion cannot be checked, and nothing in the account data marks which saved deck is current. Governs R5.
- **Sandbox's settings start as a copy of the Optimizer's on the first visit.** The two pages then agree until the player changes one. Governs R3.

### Requirements

**Page**

- R1. Sandbox is its own page, reached from a nav-rail entry shown under Optimizer.
- R2. The page follows the Optimizer's team detail: the hero Expected tile, the Unit Score and Overall Power tiles, and the member strip. It has no list of ranked teams.
- R3. Sandbox has its own song picker and its own options: the hardest level the player clears, only owned songs, platform, Score for AUTO, and Multi Live (FEVER). On the first visit these start as a copy of the Optimizer's settings.

**Team and editing**

- R4. Sandbox opens on the last team the player had there, kept in the browser. On the first visit it opens on the first saved in-game deck.
- R5. A "Load saved deck" list replaces the team with any saved in-game deck at the account's values.
- R6. Any card in the catalogue can be swapped into any slot, including the leader. An unowned card starts at level 1, bloom 0 and SP training 0, and is tagged "Not owned".
- R7. Each card's level, bloom and SP training can be edited within the card's limits. Each edited field shows the account's value and has a reset, and a Reset all restores the loaded team.
- R8. Scoring uses the account's Holomem Boards as they are now; this work offers no node editing.
- R9. Sandbox writes nothing to the account data or the server. Its team and settings live only in the browser.

**Headline figures**

- R10. The page shows Expected on the focused song, Expected on all songs, Unit Score, Overall Power and the current slot order. Each figure shows its change against the loaded team at the account's values.
- R11. After each edit, the focused song's Expected, Unit Score and Overall Power update first. Expected on all songs updates after them and shows "updating…" until its new value lands.
- R12. A sorted per-song strip under Expected on all songs shows each song's Expected, so the player can see which songs an edit moved.

**Slot order**

- R13. The five members can be dragged to any slot order, and every figure reflects the order shown.
- R14. With "Follow best order" off, every figure is scored at the player's order, not at the best of the 120 orders.
- R15. "Follow best order" is on by default and offers two targets, this song and all songs, defaulting to this song. While it is on, the strip takes the best order for the chosen target after each edit. Dragging a member turns it off and pins the player's order.
- R16. For the focused song, an order ladder shows the player's order's rank among the 120 orders and its gap to the best, groups orders within 0.1 % of each other, and shows each drop slot's score change while a member is being dragged.
- R17. The order panel names the single order with the best average across all songs and each song's cost of playing it. One click applies it.

**Proc sandbox (focused song only)**

- R18. The page shows the focused song's skill timeline with every ACTIVE window and its chance.
- R19. Each ACTIVE window can be pinned to a guaranteed fire or a guaranteed miss. Pinning it again in the same direction returns it to its normal chance. Fire and miss pins can be mixed across windows.
- R20. Shortcuts pin all of one card's windows, or every ACTIVE window, to fire or to miss at once.
- R21. With any pin set, the page recomputes the exact score distribution under the pins and draws it over the normal one. A marker gives the pinned run's typical score and its percentile among normal runs (for example "2.31M · p23").
- R22. A Floor / Expected / Max band beside the hero score places the pinned run in context. Floor is every ACTIVE missing; Max is every ACTIVE firing.
- R23. A pin belongs to a card and a window number, and stays across edits, order changes and song changes. Its label shows the window's current time. A pin whose window number no longer exists is dropped with a short note.
- R24. Pins change only the focused song's figures. Expected on all songs always assumes normal chances.

**Proc ranking**

- R25. A "Rank procs" button lists every ACTIVE window on the focused song by what its miss costs, its chance times the score difference between firing and missing. Selecting a row pins that window to miss.
- R26. The ranking runs only on request. After any edit, pin or song change it shows as out of date until run again.

**Summary card**

- R27. A Summary toggle collapses the page into one fixed-width card that fits a single screenshot. It holds the song; the six cards in order with level, bloom and SP training; Expected (song and all songs), Unit Score, Overall Power; and the order's gap to the best. Edited values are marked, unowned cards keep their tag, and any proc pin adds its marker with a small distribution.
- R28. The summary card appears only once every figure on it has its final value.

### Key Flows

- F1. Edit a team. **Trigger:** the player opens Sandbox. **Steps:** the last team loads (R4) with its figures (R10); the player swaps a card or raises a bloom (R6, R7); the focused song's figures update, then all songs (R11); the per-song strip shows which songs moved (R12). **Covers R4, R6, R7, R10–R12.**
- F2. Check a missed proc. **Trigger:** a run felt unlucky. **Steps:** the player picks the song (R3); presses Rank procs (R25) or finds the window on the timeline (R18); pins it to miss (R19); reads the marker and band (R21, R22). **Covers R18–R22, R25.**
- F3. Fix the slot order. **Trigger:** the player wants one order for every song. **Steps:** switches Follow best order to all songs (R15), or reads the all-songs order and applies it (R17); drags one member to try a variant and reads the ladder gap (R13, R16). **Covers R13, R15–R17.**
- F4. Share. **Trigger:** the player wants to post the team. **Steps:** turns on Summary (R27); the card appears once every figure has landed (R28); the player takes a screenshot. **Covers R27, R28.**

### Acceptance Examples

- AE1. **Covers R23.** A miss pin on Suisei's window 3; the player raises her bloom and her skill's cooldown shortens. The pin stays on window 3, now at its new time, and the label shows that time.
- AE2. **Covers R23, R24.** A fire pin on window 9 of a card; the player switches to a shorter song where that card has 7 windows. The pin is dropped with a note; pins on windows that still exist stay. Expected on all songs never moved.
- AE3. **Covers R6, R27.** The player swaps in an unowned banner card. It appears at level 1, bloom 0, SP training 0, tagged "Not owned"; raising it to max is allowed; on the summary card it still reads "Not owned".
- AE4. **Covers R14, R15.** Follow best order is on (this song). The player drags slot 2 to slot 4: the switch turns off and every figure is scored at the dragged order. Turning the switch back on returns the strip to this song's best.
- AE5. **Covers R19, R21, R22.** Every ACTIVE window pinned to fire gives exactly Max. Every window pinned to miss gives exactly Floor.
- AE6. **Covers R11, R28.** The player edits a level and immediately turns on Summary. The card waits while Expected on all songs is "updating…" and appears once it lands.

### Success Criteria

- Loading a saved deck (R5) with no edits shows the same Unit Score and Overall Power as that deck on the game's deck screen.
- The same team with the same settings shows identical figures in Sandbox, in Compare, and in the Optimizer with Optimize Holomem Boards off.
- Pinning every window to fire reproduces Max and pinning every window to miss reproduces Floor (AE5).

### Scope Boundaries

**Deferred for later:**

- Holomem Board node and socket editing in Sandbox.
- Saving and sharing scenarios as files or links (browser drafts and `.hbteam` scenarios).
- Upgrade suggestions ("what to level next") and per-edit attribution of score changes.
- "Explain my run" (enter a real score, get the likely missed procs) and target-score views (runs needed to reach X).
- A response-time target: live updating is expected (R11), but it is not a pass/fail criterion.
- Sharing the tile and member-strip markup between the Optimizer and Sandbox (Sandbox copies it for now, KTD9).

**Not in this work:**

- Any change to the Optimizer's search, its list of ranked teams, or Compare's two-team view, beyond what R1 needs in the nav rail and what the shared card restatement needs for SP training.

### Dependencies / Assumptions

- The account data holds the saved in-game decks, but nothing marks which deck the player currently plays, and no web code reads the decks yet (`tools/refresh/account_snapshot.py:1060-1061`).
- Compare's figures are scored at the best of the 120 orders. A requested order is used only for the Score Bonus split and board rebuilds (`tools/web/compare_view.py:1232-1262`), so R14 needs scoring at a chosen order (`src/hbuilder/domain/song_rank.py:67`).
- Compare's per-card overrides accept only level and bloom, and a level override maxes the card's SP training (`tools/web/compare_view.py:134-150`, `:342-344`). The Optimizer applies SP training through its own path (`tools/web/ondemand.py:584-585`, `tools/web/inputs.py:412-433`).
- The nav rail is one flat list with no nested entries (`tools/web/static/hb-shell.js:6-20`).
- The exact distribution has no way to force a window today. It walks each window as its own fired / not-fired split (`src/hbuilder/domain/song_distribution.py:486-493`) in pure Python, with no C mirror. A SPECIAL that covers an ACTIVE's check adds a rider key for each covered window, all naming the same host skill, which the timeline-to-pin mapping must keep apart.
- Scoring all 120 orders costs about 100 single scores (`src/hbuilder/domain/song_rank.py:112-115`). That is affordable for one song but slow across every song, which is why R11 and R17 let the all-songs figures arrive later. The all-songs best order already exists for one fixed team (`tools/web/row_detail.py:1066`).
- The timeline draws each ACTIVE window with its chance and has no click handling today (`tools/web/static/hb-timeline.js`).

### Outstanding Questions

None remain for the product. The planning questions this section held are answered in the Planning Contract: leader outfit (KTD6), how the two pins are set (KTD7), the nested rail entry (KTD8), pinning a window that a SPECIAL rider also covers (KTD3), and the route shape (KTD1).

### Sources / Research

- Ideation: `docs/ideation/2026-12-01-sandbox-module-ideation.html`.
- Optimizer team detail and setlist: `tools/web/static/opt-score.js:450` (setlist), `:600-640` (tiles), `:633` (order note).
- Score model: `docs/score-model.md` §5.1 (ACTIVE windows and chance), §7 (slot order), §8 (distribution, Max).
- External: Raidbots' advice to show concrete alternatives as deltas rather than abstract weights, and to recompute everything after a change (support.raidbots.com, "Beware of stat weights").

## Planning Contract

### Key Technical Decisions

- KTD1. **A sibling route, `POST /api/sandbox`, in a new `tools/web/sandbox_view.py`.** It reuses Compare's `parse_assumptions`, `build_teams`, `OverrideContext` and the captured board (`tools/web/compare_view.py:227-284`, `:954-987`, `:1107-1117`), plus the domain scorers. It does not add a one-team mode to Compare: Compare's parser requires exactly two teams (`:153-198`), and its answer carries two-team diff code. The module is named `sandbox_view` because an unrelated `tests/golden/sandbox.py` already exists. Governs R9–R26.
- KTD2. **Scoring at the player's order uses `score_song_detailed(..., only_order=order)`.** This is the single-order path that `song_rank.score_team_ceiling` already uses (`src/hbuilder/domain/song.py:1211-1214`). It avoids `score_team_at_order`, which walks all 120 orders (`src/hbuilder/domain/song_rank.py:67-88`). The 120-order ladder uses `score_team_orders` (`:112`), for the focused song only. The all-songs best order reuses `row_detail._common_order` with equal weights (`tools/web/row_detail.py:1066`). Governs R13–R17.
- KTD3. **Pins enter the exact distribution as a `forced` map on `run_score_distribution`.** The map is applied to the sweep's per-window chance (`src/hbuilder/domain/song_distribution.py:405`, read at `:487`).
  - A pin is addressed as (card id, timeline window number). The domain maps it to sweep keys by owner card and window start, not by index: one ACTIVE can split into two terms, and windows that cover no note have no key.
  - A miss pin also zeroes the rider keys covering that same window: the rider whose host is that skill (`rider_base`) and whose covered window at the current slot order is the pinned one. Riders on the skill's other windows are left alone.
  - A window or rider with a 100 % chance sits in the fixed bits, not among the random keys (`:361-366`). A miss pin moves the pinned window and its covering rider out of the fixed bits on that window's notes, so that Floor is exact.
  - The unpinned expectation (`expected_total`) stays unchanged. Governs R19–R22.
- KTD4. **SP training joins the shared override path.** `_parse_override` accepts `sp` (0–4). `OverrideContext.override` sets `limit_break` to it after the level step, instead of forcing "max" (`tools/web/compare_view.py:134-150`, `:342-344`). SP training only caps the level (`src/hbuilder/domain/collection.py:305-315`), and `resolve_card_state` clamps a level above the cap. Compare sends no `sp`, so it behaves as today. Governs R7.
- KTD5. **Slow figures are separate requests, not jobs.** The page asks for the focused song first (`mode: "song"`), then for all songs (`mode: "across"`), and for the ranking only when its button is pressed (`mode: "rank"`). The page drops any answer older than the latest edit. This mirrors the Optimizer's second request for its distribution (`tools/web/static/opt-score.js:757-760`). The server is threaded (`tools/web/hbweb/router.py:260`), so a slow across request does not block the song request. Governs R11, R26.
- KTD6. **The leader card comes from the deck's outfit.** A saved deck stores its leader as a holomem plus an outfit id (`tools/refresh/account_snapshot.py:1047-1061`). The decks reader resolves the outfit id to its card through the Costume master's leader-skill id, the same inversion the card build uses (`tools/refresh/build_cards_dataset.py:174-182`). If the outfit maps to no catalogue card, the reader uses that holomem's best owned card and marks the leader "Outfit not found". The leader's outfit is then edited like any other card, through the card picker (R6). Governs R4, R5.
- KTD7. **A click pins a window to fire and a right-click pins it to miss.** A small menu offers the same two choices for keyboard and touch. Repeating the same choice clears the pin, per R19. Governs R19.
- KTD8. **The nav rail gets a `sub` flag.** `SECTIONS` gains `{id: "sandbox", …, sub: true}` right after Optimizer, rendered indented, and Optimizer stays highlighted while Sandbox is open (`tools/web/static/hb-shell.js:6-21`). The page is `tools/web/static/sandbox.html`, served at `/sandbox` with no server change (`tools/web/hbweb/static.py:204-208`). Governs R1.
- KTD9. **The page's own modules are prefixed `sb-`** (`sb-app.js`, `sb-detail.js`, `sb-procs.js`), following the `opt-` / `vs-` / `hbd-` convention. The Optimizer's detail tiles are private to its module (`opt-score.js:573-653`), so `sb-detail.js` builds its own tile and member-strip markup with the same structure and CSS classes, and the Optimizer is not touched. The page stacks, top to bottom: the hero Expected with the Floor / Expected / Max band and the side tiles; the member strip with its edit fields; the order panel and ladder; the per-song strip; the timeline and distribution; the proc ranking. The Summary toggle sits in the page header. Governs R2.

### High-Level Technical Design

The page holds one scenario in the browser and asks the server for figures in three independent requests. Each answer is checked against the scenario's edit counter before it is drawn.

```mermaid
flowchart LR
  subgraph Browser["sandbox page (browser only, R9)"]
    S["scenario: 6 cards + overrides,<br/>order or follow target,<br/>pins, song, options"]
  end
  S -- "mode: song (every edit)" --> R["POST /api/sandbox"]
  S -- "mode: across (every edit, later)" --> R
  S -- "mode: rank (button)" --> R
  D["GET /api/decks"] --> S
  C["GET /api/collection"] --> S
  R --> P["Compare helpers:<br/>parse, build_teams,<br/>OverrideContext (+sp), captured board"]
  P --> Q1["song: only_order score,<br/>120-order ladder, timeline,<br/>forced distribution, band, panel"]
  P --> Q2["across: per-chart totals,<br/>common best order"]
  P --> Q3["rank: per-window<br/>fire / miss sweeps"]
```

Pins follow the rules in R19 and R23:

```mermaid
stateDiagram-v2
  [*] --> Normal
  Normal --> Fire: click
  Normal --> Miss: right-click
  Fire --> Normal: click
  Miss --> Normal: right-click
  Fire --> Miss: right-click
  Miss --> Fire: click
  Fire --> Dropped: window number gone
  Miss --> Dropped: window number gone
```

### Assumptions

- The first visit opens the saved deck with the lowest holomem id, deck number 1. The account data marks no deck as current, and R4's "first saved deck" needs a single rule.
- With no `hb.sandbox` settings stored, the page copies the keys it shares with the Optimizer from `hb.optimizer` (R3).
- An unowned card is sent with level 1, bloom 0 and SP training 0 explicitly. Otherwise `OverrideContext` falls back to the collection's default, which is usually max (`tools/web/compare_view.py:323-341`).
- The deltas in R10 come from the loaded team at account values, sent as one `mode: "song"` and one `mode: "across"` request. This baseline is fetched on load and again whenever the focused song or a song setting changes. Edits to cards, order or pins reuse it.
- The all-songs best order (R17) weights every song in the song settings equally.
- Pinning applies to ACTIVE windows only. SPECIAL cues are fixed by the chart (`docs/score-model.md` §5.2) and are never pinned.
- The ranking (R25) scores each window as its chance × (Expected when it fires − Expected when it misses). Both figures come from forced sweeps, two per window, run in one request at a small `cap` so the ranking takes seconds, not a minute.

### Sequencing

U1 and U2 are independent domain and server changes, so they come first. U3 builds on both. U4–U7 then build the page in order: the shell and team, then the figures and order, then the procs, then the summary card.

## Implementation Units

### U1. Forced windows in the exact distribution

**Goal:** The exact run-score distribution can be computed with any set of ACTIVE windows forced to fire or to miss.

**Requirements:** R19, R20, R21, R22; AE5. Implements KTD3.

**Dependencies:** none.

**Files:**
- Modify: `src/hbuilder/domain/song_distribution.py`
- Test: `tests/test_song_distribution.py`. This seam uses a hand-built fixture chart. It catches mapping and rider errors, but not real-chart shapes such as combo splits, which U3's route test covers.

**Approach:**
1. Add a keyword-only `forced` parameter: a map from (card id, window start in seconds) to fire or miss. With no map, nothing changes.
2. After the sweep is built, resolve each forced entry to its random keys by owner card and window start. Fire sets the chance to 1. Miss sets it to 0 and also zeroes the rider keys covering that window only (KTD3).
3. When a window or its covering rider is in the fixed bits (100 % chance) and the window is forced to miss, take them out of the fixed bits for its notes.
4. Report any forced entry that matched no window, so the caller can drop that pin (R23).
5. Add a helper that returns each card's ACTIVE window starts as the timeline lists them. The route uses it to turn (card, window number) into (card, start).

**Patterns to follow:** the existing `pace` / `keep_law` keyword options on `run_score_distribution`, and the `_chart()` fixture and `score_team_ceiling` comparisons in `tests/test_song_distribution.py:62-121`.

**Test scenarios:**
- Covers AE5. Forcing every ACTIVE window to fire gives a law whose min, max and mean all equal `score_team_ceiling` at the same order.
- Covers AE5. Forcing every window to miss gives a law with zero spread, whose value equals the score with every ACTIVE chance set to 0.
- Forcing one window to miss lowers the mean, and `expected_total` still equals the unforced call's.
- A forced entry whose start matches no window comes back in the unmatched list and changes nothing.
- A miss on a host that has a rider also removes the rider's contribution: the mean equals a hand-computed expectation on the fixture chart.
- When one SPECIAL covers two windows of the same ACTIVE, a miss pin on one of them leaves the other window's rider contribution unchanged.
- Forcing a 100 %-chance window to miss lowers the min, which that window held up while it was fixed.
- A fire on one window and a miss on another window of the same card both take effect.

**Verification:** The existing distribution tests still pass unchanged, and the new tests pass.

### U2. SP training in the shared override path

**Goal:** A per-card SP training value can be set through Compare's override path, for Sandbox and Compare alike.

**Requirements:** R7. Implements KTD4.

**Dependencies:** none.

**Files:**
- Modify: `tools/web/compare_view.py`
- Test: `tools/web/test_compare_route.py`. This real-server seam catches parse and clamp behaviour. Like the rest of that file, it skips when the dumps are absent.

**Approach:**
1. `_parse_override` accepts an optional integer `sp` from 0 to 4 and answers any other value with a 400.
2. `OverrideContext.override` takes `sp`. When it is given, the method sets `limit_break` to it after the level step. Without `sp`, the method keeps today's "max" behaviour.

**Patterns to follow:** the existing `level` / `bloom` validation in `_parse_override` (`tools/web/compare_view.py:134-150`).

**Test scenarios:**
- A card whose SP-0 level cap is below 80 scores lower with `{level: 80, sp: 0}` than with `{level: 80}`, because the first is clamped to the cap.
- `sp: 5` and `sp: "x"` are refused with a 400 whose message names `sp`.
- A request with no `sp` gives the same figures as before, so Compare is unchanged.

**Verification:** The Compare route tests pass, including the new cases.

### U3. The Sandbox route and the decks reader

**Goal:** The server answers one team's figures at a chosen or best order, its figures across all songs, its proc ranking, and the account's saved decks.

**Requirements:** R4, R5, R9–R12, R14–R17, R21, R22, R24–R26. Implements KTD1, KTD2, KTD5, KTD6.

**Dependencies:** U1, U2.

**Files:**
- Create: `tools/web/sandbox_view.py`
- Modify:
  - `tools/web/hbweb/search.py`: the handler
  - `tools/web/hbweb/router.py`: `POST /api/sandbox` and `GET /api/decks`
  - `tools/web/hbweb/collection.py`: the decks reader, beside the card list
- Test: `tools/web/test_sandbox_route.py`. This real-server seam uses the `maxed` basis and skips on the endpoint's 503 when the dumps are absent, as `test_compare_route.py` does.

**Approach:**
1. The request body carries:
   - `team`: six card ids
   - `overrides`: six entries, each `null` or `{level, bloom, sp}`
   - either `order` (five member ids) or `follow` (`"song"` or `"all"`)
   - `pins`: a list of `{card, window, state}`
   - `song` and the song settings (R3's keys)
   - `mode`
2. Build the team and its configs with Compare's helpers, on the captured board (KTD1).
3. `mode: "song"` answers:
   - the best order (or the given `order`) and Expected at it, via `only_order` (KTD2)
   - the 120-order ladder for this song: rank, gap, and orders grouped within 0.1 % (R16)
   - Max at the order, and Floor (every ACTIVE forced to miss)
   - `row_detail.unit_score_block` at the order: Unit Score, Overall Power and the panel
   - the timeline
   - when pins are set: the forced and normal distributions, the pinned run's mean and its percentile on the normal law, and any pins that were dropped
4. `mode: "across"` answers every song's Expected at the one order the scenario uses, their mean, and the all-songs best order with each song's cost of it (R12, R17). The order used is the given `order`, this song's best when following this song, or the all-songs best order when following all songs (R13, R15).
5. `mode: "rank"` answers, for every ACTIVE window on the song, its chance × (Expected with it forced to fire − Expected with it forced to miss), sorted (R25). These sweeps pass a small `cap` (about 2,000) to `run_score_distribution`: only their means are read, and binning keeps the mean exact.
6. `GET /api/decks` returns the saved decks from the account snapshot, grouped by holomem and deck number. Each deck has its leader card resolved per KTD6 and its five members in position order.
7. Errors: an unknown card, a bad order or a malformed pin (bad state, non-integer window) gets a 400 with a message. A pin whose card is not in the team comes back in the dropped list, like a window number that no longer exists (R23). Missing dumps get a 503, as in Compare.

**Patterns to follow:** `build_compare` (`tools/web/compare_view.py:1024-1290`), the error mapping in `search.compare` (`tools/web/hbweb/search.py:645-655`), and the snapshot readers in `tools/web/hbweb/gacha.py:68` and `inventory.py:163`.

**Test scenarios:**
- Song mode with `follow: "song"` returns the same Expected and order as `/api/compare` in song mode for the same team (success criterion: matches Compare).
- Song mode with the best order given explicitly returns the same Expected as following it.
- Song mode at a worse order returns a lower Expected, equal to that order's entry in the ladder.
- The ladder has 120 entries, and the player's rank and gap match the entry for their order.
- Covers AE5. With every window pinned to fire, the pinned mean equals Max. With every window pinned to miss, it equals Floor.
- Covers AE2. A pin whose window number exceeds the card's window count on this song comes back as dropped, and the other pins still apply.
- Covers R24. Across mode ignores pins: the same request gives the same mean with and without pins.
- Across mode with `follow: "all"` returns the order with the highest mean of the 120, and every song's cost of it is ≥ 0.
- Rank mode returns one row per ACTIVE window, sorted by cost, highest first.
- Covers AE3. An unowned card with `{level: 1, bloom: 0, sp: 0}` scores below the same card with no override.
- A bad order (four ids, or an id that is not in the team) is refused with a 400.
- `GET /api/decks` returns decks with five member card ids each, and either a leader card id or the "Outfit not found" marker.

**Verification:** The route tests pass, and `test_no_writes.py` still passes with the new modules.

### U4. Page shell, nav entry, team loading and editing

**Goal:** `/sandbox` opens on the last team used. The player can load a saved deck, swap in any card, and edit level, bloom and SP training.

**Requirements:** R1, R3, R4, R5, R6, R7, R8, R9; AE3. Implements KTD6, KTD8, KTD9.

**Dependencies:** U3.

**Files:**
- Create: `tools/web/static/sandbox.html`, `tools/web/static/sb-app.js`, `tools/web/static/sandbox.css`
- Modify:
  - `tools/web/static/hb-shell.js` and `tools/web/static/hb.css`: the indented `sub` entry
  - `tools/web/test_no_stale_pages.py`: add `/sandbox`
- Test: `tools/web/test_js_syntax.py` covers the new files automatically, and `tools/web/test_no_stale_pages.py` catches a missing page. Behaviour is checked in the browser, since U4 has no server logic of its own.

**Approach:**
1. Add the rail entry per KTD8.
2. Settings live in `localStorage "hb.sandbox"`, seeded from `hb.optimizer` on the first visit. The options sheet holds R3's settings and is built like the Optimizer's sheet (`tools/web/static/optimizer.html:84-260`). The song is picked with `openSongPicker` (`tools/web/static/hb-songpick.js:50`).
3. The scenario (team, overrides, order or follow target, pins, song) is saved to `localStorage` on every change and restored on load (R4). When none is stored, the page loads the first deck from `GET /api/decks` (see Assumptions). With no saved decks, it opens an empty team with the card picker open. A stored team naming a card the catalogue no longer has falls back to the first deck, with a one-line note.
4. "Load saved deck" lists the decks, grouped by holomem (R5).
5. The card picker follows Compare's (`tools/web/static/vs-app.js:242-298`) and takes its list from `GET /api/collection`. It has owned and all filters. An unowned card gets level 1, bloom 0, SP training 0 and a "Not owned" tag (R6).
6. Each card has level, bloom and SP training fields, bounded by `level_caps_by_limit_break` and `max_bloom`. An edited field shows the account value and a reset, and Reset all restores the loaded team (R7).

**Patterns to follow:** the picker and override fields in `vs-app.js`, and the settings load and save in `opt-app.js` (`:17-66`).

**Test expectation:** none in pytest beyond the syntax and page tests, because this unit is UI wiring over U3's tested route. It is checked in the browser: open the page, load a deck, swap in an unowned card, edit fields, reload, and see the same team.

**Verification:** `/sandbox` opens from the rail and keeps its team across a reload, and every edit field respects the card's limits.

### U5. Headline figures and the order panel

**Goal:** The page shows the four figures and the order, updated live. It adds the deltas, the per-song strip, the draggable order, the follow switch and the ladder.

**Requirements:** R2, R10, R11, R12, R13, R14, R15, R16, R17; AE4, AE6. Implements KTD2, KTD5, KTD9.

**Dependencies:** U3, U4.

**Files:**
- Create: `tools/web/static/sb-detail.js`
- Modify: `tools/web/static/sandbox.css`
- Test: `test_js_syntax.py` runs automatically. The figures come from U3's tested route, and the layout is checked in the browser.

**Approach:**
1. Build the tiles and member strip in `sb-detail.js`, copying the structure and classes of the Optimizer's (`tools/web/static/opt-score.js:550-609`), in the page order KTD9 sets.
2. On each scenario change, bump an edit counter and send `mode: "song"`, then `mode: "across"`. Draw an answer only if its counter is still current. Expected on all songs and the per-song strip (R12) show "updating…" while their request is in flight (R11). A failed request (400 or 503) shows its message on the figures it affects, keeps their last values greyed, and offers a retry.
3. The deltas compare against the baseline the Assumptions describe, refetched when the song or a song setting changes.
4. The members can be dragged, or moved one slot with the arrow keys when focused. Either pins the order and turns follow off (R14, R15). The follow switch offers its two targets. While a member is being dragged, each drop slot shows its delta, read from the ladder (R16).
5. The order panel shows the ladder summary and the all-songs best order, which one click applies (R17).

**Patterns to follow:** the Optimizer's detail block (`tools/web/static/opt-score.js:573-653`) and its order note (`:624-628`).

**Test expectation:** checked in the browser.
- Covers AE4: drag slot 2 to slot 4, and see follow turn off and the figures change.
- Covers AE6: make an edit, then open Summary while "updating…" shows.

**Verification:** The four figures match Compare for the same team, the Optimizer page looks unchanged, and a stale answer never overwrites a newer one.

### U6. Proc sandbox and proc ranking

**Goal:** The player can pin windows on the timeline, see the pinned distribution with its marker and band, and rank the procs.

**Requirements:** R18, R19, R20, R21, R22, R23, R24, R25, R26; AE1, AE2, AE5. Implements KTD3, KTD7.

**Dependencies:** U3, U5.

**Files:**
- Create: `tools/web/static/sb-procs.js`
- Modify: `tools/web/static/hb-timeline.js`. Add `data-card` and `data-w` to the window spans and an opt-in `onPin` option. Callers that do not pass the option see no change.
- Test: `test_js_syntax.py` runs automatically. U1 and U3's tests prove the pin behaviour, and the click wiring is checked in the browser.

**Approach:**
1. `hb-timeline.js` tags each ACTIVE window span with its card and window number. With an `onPin` option, it handles click (fire), right-click (miss) and the small menu (KTD7). Each window span is focusable, and Enter opens the menu. Pinned windows are drawn in their state's colour plus a fire or miss mark, and each label shows the window's time (R23).
2. Shortcuts pin all of one card's windows, or every window, to fire or to miss (R20).
3. Pins are part of the scenario, keyed by card and window number, and are sent with `mode: "song"`. A pin the answer reports as dropped is removed with a short note (R23).
4. The distribution chart overlays the normal and pinned histograms with the marker label ("2.31M · p23"). The Floor / Expected / Max band sits beside the hero score (R21, R22).
5. "Rank procs" sends `mode: "rank"` and lists the rows, and clicking a row pins that window to miss (R25). After any edit, pin or song change, the list is greyed out as out of date and shows a Re-run button (R26). Greyed rows stay clickable and keep their order, and a row whose window is already pinned to miss shows as pinned.

**Patterns to follow:** the Optimizer's run panel and histogram (`runPanel`, `tools/web/static/opt-score.js:641-644`), and `render` in `hb-timeline.js` (`:305-349`).

**Test expectation:** checked in the browser.
- Covers AE1: raise a pinned card's bloom, and see the pin stay on the same window number with its new time.
- Covers AE5: pin every window to fire, and read Max.

**Verification:** The Optimizer's timeline still renders and responds to hover as before, and the pinned marker matches the route's numbers.

### U7. Summary card

**Goal:** One toggle collapses the page into a fixed-width card that fits a single screenshot.

**Requirements:** R27, R28; AE3, AE6.

**Dependencies:** U5, U6.

**Files:**
- Modify: `tools/web/static/sb-detail.js`, `tools/web/static/sandbox.css`
- Test: `test_js_syntax.py` runs automatically, and the layout is checked in the browser.

**Approach:**
1. A Summary toggle renders the card from the current answers. The card holds the song, the six faces in order with level, bloom and SP training, the four figures, and the order gap.
2. Edited values are marked, and unowned cards keep their tag. When pins are set, the card adds the marker and a small histogram (R27).
3. The card shows a waiting state until every figure on it has its final value (R28).

**Patterns to follow:** `HBCard.face` (`tools/web/static/hb-card.js:26`) and the tiles from U5.

**Test expectation:** checked in the browser. Covers AE6: turning on Summary during "updating…" waits, then shows the card.

**Verification:** The card fits one screenshot at the default window width, even with long names, and never shows a stale figure.

## Verification Contract

- Run `python -m pytest -q -p no:cacheprovider`, CI's test job.
  - New tests: `tests/test_song_distribution.py` (U1), `tools/web/test_compare_route.py` (U2) and `tools/web/test_sandbox_route.py` (U3).
  - `tools/web/test_js_syntax.py`, `test_no_writes.py` and `test_no_stale_pages.py` cover the new files.
  - The route tests skip without the gitignored dumps, so run them on a checkout that has the data.
- Run `ruff check .`, `ruff format --check .` and `mypy`, CI's lint job.
- In the browser, start the server, open `/sandbox`, and walk through F1–F4 and AE1–AE6. Then check that `/optimizer` and `/versus` look and score as before.

## Definition of Done

- Every unit's tests and verification pass, and CI's test and lint jobs are green.
- The three Success Criteria hold:
  - A loaded saved deck matches the game's deck screen. This is checked by hand on the user's account.
  - Sandbox matches Compare, and the Optimizer with boards off.
  - All-fire reproduces Max and all-miss reproduces Floor.
- The Optimizer and Compare pages are unchanged, both visually and in their numbers.
- No experimental or abandoned code is left in the diff, and nothing is written outside the browser's storage.
