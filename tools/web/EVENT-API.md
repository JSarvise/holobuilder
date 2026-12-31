# Event Points mode — HTTP API (backend contract)

Logic in `tools/web/event_mode.py`; routes in `tools/web/hbweb/event.py`. Everything uses the
**event chapter open now** in `tools/recon/proxy/dumps/marathon_bonus.json` (written by every
refresh, `Event/ListEventInfo`): the one whose window holds the current time
(`marathon.pick_chapter`; a Spotlight event lists all its chapters at once), unless
`event=<key>` is given.

Rules the numbers follow (`src/hbuilder/domain/marathon.py`):

- `E` (Event Points bonus) = live rows summed per card, **summed over the 5 members**. The leader adds nothing.
- `P` (Event Song Score bonus) = rows of the played song, **MAX over the 5 members**.
- Event Points are computed on the **raw score**: whether `P` lifts Event Pt is not known.
- The song-length multiplier `L` is an **estimate** (the server computes it; this is a fitted formula).
- Searches use the **account basis**: every owned card (all rarities) at its real level and bloom, real board points.

## Routes

| method | path | what |
|---|---|---|
| GET | `/event` | the page (`static/event.html`) |
| GET | `/api/event[?event=<key>]` | current event + bonus rows + your bonus cards. 503 `{available:false,error}` if no `marathon_bonus.json` / nothing open |
| GET | `/api/event/past?event=<event id>[&chapter=<chapter id>]` | a past event for the page's past-event view (below). 400 without `event`; 404 for an event or chapter not on record |
| GET | `/eventart/<name>.webp[?w=N]` | an event banner / logo (`dumps/event_art/`, written by `event_art.py`); 404 when absent or the name is not `[A-Za-z0-9_-]+.webp` |
| GET | `/api/event/songs[?boosts=3&difficulty=EXPERT]` | every song ranked by `L` (team-independent). 400 on boosts outside 1..10 or unknown difficulty |
| POST | `/api/event/run` | start the search job. 202 `{job_id, account, plan, opts}`; 400 on bad body; 503 if no event file |
| GET | `/events/<job_id>` | the job's event stream (SSE, `data: {json}` frames, `: keepalive` comments) — shared with `/api/search` |
| POST | `/cancel/<job_id>` | cancel. 200 `{job_id, cancelling:true}`; the stream then emits `cancelled` + `end` |

## The card object (every card everywhere in this API)

```json
{"id": "card-00030-4-cmmn-0000-00", "member": "Yukihana Lamy", "costume_name": "Dreamy Drop",
 "chr": "chr-00030", "type": "Happy", "rarity": 4, "level": 60, "bloom": 2, "limit_break": 3,
 "owned": true, "live_permil": 370, "song_permil": 0, "name": "Yukihana Lamy / Dreamy Drop (4★)"}
```

- `type` is the card's attribute as in `data/cards.json`; `rarity` is the int 3/4/5.
- `level` / `bloom` / `limit_break` come from `state/collection.json`; `null` for a card you do not own.
- `live_permil`: the card's whole live bonus (sum of every matching live row — holomem + card + rarity×bloom).
- `song_permil`: in `/api/event`, the largest song bonus of the card over the event songs (see
  `song_permil_by_music: {music_id: permil}`); in a job row, the bonus on the searched song.
- Extra keys by context: `permil` (the single row's own value, in `live.cards`), `song_permil_by_music`
  (in `/api/event`), `counts` (in job rows: `false` for the leader — its bonus does not count).

## GET /api/event

```json
{"available": true,
 "event": {"key": "marathon_event-normal-007-chapter-01", "title": "Neon Sunshine Festival",
           "kind_label": "Point Rally Event",
           "starts_at": "2026-10-15T03:00:00+00:00", "ends_at": "2026-10-17T10:59:59+00:00",
           "art": "/eventart/marathon_event-normal-007.webp",
           "logo": "/eventart/marathon_event-normal-007_logo.webp", "chapter": "01"},
 "open_events": ["marathon_event-normal-006-chapter-01", "marathon_event-normal-007-chapter-01"],
 "fetched_at": 1792065362.15,
 "live": {
   "holomems": [{"character_id": "chr-00023", "name": "Houshou Marine", "permil": 300}],
   "cards": [{"id": "card-00023-5-uniq-0085-00", "...card object...": "", "permil": 300}],
   "rarity_bloom": {"3": {"1": 10, "2": 10, "3": 20, "4": 20, "5": 30},
                    "4": {"1": 60, "...": 0}, "5": {"1": 150, "...": 0}},
   "attributes": []},
 "music": [{"music_id": "m0354", "title": "...", "permil": 100, "card": {"...card object...": ""}}],
 "event_songs": ["m0354"],
 "owned_bonus_cards": [{"...card object...": "", "song_permil_by_music": {}}],
 "rules": {"E": "...", "P": "...", "event_points": "..."}}
```

- `title`, `kind_label`, `starts_at`, `ends_at`, `art`, `logo` come from `dumps/event_meta.json`
  (`tools/refresh/event_art.py`, the refresh's `event_art` step; sources in
  `event_art.py`'s docstring). `title` = the event poster's English name in the master (the text the
  logo draws); `kind_label` = `EventInfo.name` off the wire ("Point Rally Event" / "Score Challenge
  Event"); times are ISO 8601 UTC from the wire (`ends_at` = the chapter's end; the exchange stays open
  later). `art` = the 2:1 key-visual banner with the logo and kind printed on it (<= 1280 px WEBP);
  `logo` = the transparent title logo alone. Each is `null` when its source is missing (no meta file,
  no master row, or the file is not on disk) -- never invented.
- `owned_bonus_cards`: every owned card with a non-zero live or song bonus, sorted by `live_permil`
  desc, then `song_permil` desc, then id.
- A `music` row keyed on a holomem instead of a card carries `character_id` + `name` instead of `card`.

## GET /api/event/songs

```json
{"boosts": 3, "difficulty": "EXPERT", "length_multiplier_estimated": true,
 "formula": "L = 1000 + 10*ceil((sec - 50) * 10/29 * (1 + up/1000)); L = 1000 when sec <= 50; ...",
 "note": "Ranked by L alone; ...",
 "songs": [{"rank": 1, "music_id": "m0131", "title": "KANADE", "singer": "Otonose Kanade",
            "notes": 867, "seconds": 166, "length_permil": 1480, "event_song": false,
            "event_song_cards": [], "chart_available": true, "note": ""}]}
```

`notes` is the note count at `difficulty` (`null` if no chart file); `chart_available:false` means the
song cannot be searched at that difficulty. `note` is a short remark (event song, <= 90 s, no chart).

## POST /api/event/run

Body (all optional except `song`):

```json
{"objective": "event_points", "song": "m0342", "difficulty": "EXPERT",
 "boosts": 3, "holopass": true, "workers": 16, "top": 10, "event": null}
```

- `objective`: `"event_points"` (default) | `"event_song"`. Anything else -> 400.
- `boosts`: int 1..10 (default 3), else 400. `holopass`: bool (default true), else 400.
- `difficulty`: EASY | NORMAL | HARD | EXPERT (default), unknown -> 400.
- `top`: rows returned, clamped 1..50 (default 10). Up to 20 (the page's 5 / 10 / 20) it is only
  the cut: the search hands on the same head (`plan_cut.SEARCH_HEAD`, 20 rows). On boards bought within the
  materials a named song's search plans the same teams for any `top` (`plan_cut.SEARCHED`, in the order of
  the lens and in that of the plain score), and on a Highlight the rows that get a second plan are the same
  for any `top` (`plan_cut.SECOND`), so the rows of a shorter list are the first rows
  of a longer one. A named song within the materials returns no more rows than it plans, 56 at most,
  whatever `top` asks for. Elsewhere, above 20 the search refines (and on a Highlight re-plans) the
  `top` rows asked for, so those rows are not promised to extend the list of 20.
- `multi`: Multi Live. With `event_song` the rows rank by the MULTI SCORE contribution
  (`score + 1.5 F`, no song bonus); with `event_points` by the Event Pt of a multi Live
  (`room_others`: the other players' MULTI SCORE, else 0: the player's own part of the room, the
  fever weighted by `marathon.multi_points_fever_weight`). Each row's `event_points` are that
  figure and the rows are served in its order; `event_points_solo` is a solo Live's.
- With `song: "highlight"`, `objective: "event_song"` and FEVER off, each row ranks by
  the draw-weighted mean of its own Expected score on one board setup and slot order.
  Highlight assumes a Song Score Bonus of zero. A named song uses its own bonus rows.
- `rank`: `"max"` ranks `event_song` by each team's Max (every Active fires; in Multi Live the Max
  of the contribution), anything else by the expected value; `event_points` always ranks by the
  expected value. On one song the teams come from the Score search's team screen, the song bonus in
  their values (`ondemand.TeamScreen`; rows with `source` `"screen"` or `"replanned"`), and each is
  ranked by its Max on its own boards. Where the screen does not cover the request
  (`ondemand.screen_covers`), the event search answers: without a re-plan it scores the Max; with
  boards re-planned within the materials it picks the teams to plan by the expected value. On a
  Highlight pool a row's Max is the
  draw-weighted mean of each song's Max, each song at the chart with the higher Max; the search
  scores the Max throughout, every pool setup is planned for it, and each row carries `song_max`
  and `event_song_score_max` beside its expected `score` on the same setup and slot order.
- `power_up`: a Member Power-Up set by hand, in permyriad (977 = 9.77 %, 0..5000), scored instead of the
  derived one on any basis. Absent, null or "" -> the derived one; anything else -> 400.
- `assumptions`: the Score search's account levers, the same object as
  `POST /api/search` (`ondemand.parse_assumptions`: cards level / bloom / SP training /
  keep higher; boards `as_is` | `plan` with max points, unlimited materials, every holomem
  invited, reset cap, no refund, branches, targets). A bad lever -> 400. Absent -> the default
  basis (each team's boards planned on its real points, bench as captured);
  the page always sends it (default: the account as it is). A board constraint the quick plan
  lacks re-plans exactly the best 24 rows (and up to 4 singer-led ones) of each of the search's two
  orders, the lens and the plain score (stage `replan`, rows `source: "replanned"`); the bound is then not
  computed (`bound: null`). `assumption_notes[]` says what was assumed and how many teams were planned.
- `leader_member`, `leader_card`, `no_leader_overlap`, `require[]`, `exclude[]`: the Score
  search's pins (`ondemand.parse_filters`), echoed under `opts.filters`.
- `max_level`: the hardest level the player clears. On a Highlight pool, each song at its hardest
  chart within it; on one song it bounds the other chart below (the song's own chart is
  `difficulty`). Absent: any.
- `chart_check`: `false` leaves the song's other chart unchecked (below). On a Highlight pool, with a
  `max_level`, each row plays each pool song at whichever of its two charts is worth more to its team,
  whatever the gain: `rows[].pool_charts` names the songs it plays at their other chart (`{music_id:
  difficulty}`) and `highlight.pool[].other` that chart's level; `false` keeps every song on its own.
- Highlight with boards planned within the materials (any board constraint of `assumptions`): the song is
  drawn after the team is set, so each of the best 24 rows is served on ONE setup for the whole pool
  (`pool_board.py`): one purchase, one Connect deal and one slot order. `rows[].common_board` is that
  setup (the shape of an In general row's, with its slot `order`) and `rows[].member_order` the order.
  The row's score is the pool's mean on it: `/api/row-detail` with that `common_board` gives the same
  number, for the whole pool (`pool`) and, added up by each song's weight, song by song. Boards without
  such a constraint, or as they are, are also served on one setup for Highlight Event Song Score
  with FEVER off. Other Highlight objectives keep the per-song setups on those bases.

202 answer: `{"job_id": "...", "account": "...", "plan": [{"id","label","detail"}], "opts": {...resolved...}}`. `account` is the account the
search was asked on (`about.account_stamp`: cards, boards, Board Points and materials). A request about
the answer (`/api/row-detail`, `/api/board-doc`, `/api/board-plan-account`, `/api/resources`,
`/api/compare`, `/api/export-team`) names it in the header `X-HB-Account` and gets 409 once the
account on disk is another one.

### Stream events (`/events/<job_id>`)

```
{"type":"plan","stages":[{"id":"build",...},{"id":"score_search",...},{"id":"event_search",...},{"id":"bound",...}],"opts":{...}}
{"type":"stage","stage":"build","state":"active"}
{"type":"stage","stage":"build","state":"done","pool":114,"carriers":75,"song_carriers":0,"notes":1157,"seconds":0.3}
{"type":"stage","stage":"score_search","state":"active"}
{"type":"progress","stage":"score_search","evaluated":120000,"elapsed_s":12.0,"stage_s":11.7,
 "eta_s":null,"eta_basis":null,
 "best_so_far":{"cards":["leader","m1","m2","m3","m4","m5"],"value":1500000.0,"metric":"score",
                "stage":"score_search","provisional":true}}   (about once a second; eta_s stays
                null here — the search's length is not known in advance; best_so_far is the best
                RAW score scored so far, the event objective re-ranks it)
{"type":"stage","stage":"score_search","state":"done","best_score":1500000.0,"seconds":24.1,"exact_evals":...}
{"type":"stage","stage":"event_search","state":"active"} ... "done" with "leaders_searched"
{"type":"stage","stage":"bound","state":"active"} ... "done" with "sets_above","certified"
{"type":"result","payload":{...},"elapsed_ms":61000}
{"type":"chart","check":{...},"payload":{...}|null,"elapsed_ms":82000}   (one song whose other chart is worth trying)
{"type":"end"}
```

`chart` is the Score search's own check (`jobs._check_chart`, `chart_check.py`), after the answer:
the song's other chart (HARD for an EXPERT pick, EXPERT for a HARD one, within `max_level`;
`opts.contender` of the 202 names it, null when there is none, on a Highlight pool and with
`certify`). The #1 team is searched there pinned, with the same request; near enough, the whole
search runs there. `check`: `{difficulty, level, other, other_level, objective, probe, searched,
other_best, gain, better, wins, estimate}` (`estimate`: a gain under 0.5 %); `gain` is on what the player gets (Event Pt or Event Song Score
as the game counts them, whole points; in Multi Live Event Points, the Event Pt of a Live in the
first answer's room, `multi_points.others`), and negative when the picked chart gives more; with
`searched` false only the #1 team was scored there, and the gain is that team's on both charts.
With `point_options`, `point_verdicts` is `{gain, better, wins, estimate}` at each of them. `payload` is the other chart's whole answer when it
gives more (`better`), with its `difficulty` and this `chart_check`; `wins` from +0.5 %
(`CHART_MIN_GAIN`), and only then does the page change to it by itself. A failed check:
`{other, error}`, no payload.

Failure: `{"type":"error","message":"..."}` then `end`. Cancel: `{"type":"cancelled","elapsed_ms":...}` then `end`.

### `result.payload`

```json
{"event": "marathon_event-normal-007-chapter-01", "objective": "event_points", "song": "m0342",
 "song_info": {"music_id": "m0342", "title": "We are GAMERS !!!!", "seconds": 166,
               "singer": "hololive GAMERS", "notes": 1157},
 "difficulty": "EXPERT", "boosts": 3, "holopass": true,
 "basis": "account: every owned card at its real level and bloom, real board points",
 "pool": 114, "dominated": 0, "length_permil": 1480,
 "length_multiplier_estimated": true, "length_formula": "...",
 "notes": ["Event Points use the raw score: ...", "Event Pt per play = ..."],
 "rows": [{"rank": 1,
           "leader": {"...card object...": "", "counts": false},
           "members": [{"...card object...": "", "counts": true}],
           "score": 1234567, "live_permil": 1520, "song_permil": 0,
           "objective": 489.1,
           "event_points_base": 490, "event_points": 34810, "event_song_score": 1234567,
           "source": "event_search", "status": "searched",
           "member_order": ["card-..."], "deck_power": 281463.0, "song_max": 1400000.0,
           "board_state": {"chr-...": {"nodes": ["..."], "slots": {}}},
           "unit_score": 1415240, "overall_power": 281463.0,
           "score_bonus": {"lines": [{"key": "active", "label": "Active Skill", "permil": 685}],
                           "score_bonus_permil": 1468, "unit_score": 1415240},
           "detail_matches": true,
           "p10": 1310000, "p50": 1350000, "p90": 1390000, "dist_mean": 1352000.0,
           "dist_verified": true}],          (quantiles of the exact run law: first 8 rows)
 "best_score": 1300000.0,
 "bound": {"objective": "event_points", "e_min": 1430.2, "threshold": 1430.2,
           "f_star": 489.1, "s_max": 1300000.0, "sets_above": 1234, "overflow": false,
           "certify_limit": 400000, "leaders_checked": ["card-..."], "improved": false,
           "certified": true,
           "assumptions": ["S_max = ... is the true best score on this song (searched, not proven)",
                           "the best team's leader is one of the leaders exact-scored above the bound"],
           "seconds": 14.0},
 "stats": {"score_search": {...}, "event_search": {...}},
 "elapsed_s": 61.0}
```

- `objective`: the continuous ranking value — Event Points: `(120 + S/15000)(1 + E/1000)`;
  Event Song: `S(1 + P/1000)`.
- `event_points`: Event Pt per play = `ceil(event_points_base x provide(boosts) x L x (2 if holopass))`
  with the `L` estimate (`null` if the song has no `playingSeconds`). `provide(boosts)` is the
  master's `marathon_score_provide_count` for the boosts spent, **not** the boost count itself:
  8, 16, 24, 30, 37, 42, 46, 50, 53, 56 for boosts 1..10 (`marathon.live_stamina_score`).
  Worked check against a live run (m0131, boosts 3, HoloPass): base 604 x 24 x 1.480 x 2
  = 42,908.16 -> **42,909**, the server's `event_points` exactly (`marathon.event_points` gives the
  same). Reading "boost count" as the 3 boosts would give 5,364, 8x too low. `event_song_score` = `ceil(S(1 + P/1000))`.
- Row detail: each shown row is re-developed on the event leaf (plain, no
  activation refinement) for its slot order `member_order`, `deck_power`, `song_max`,
  `board_state` and Unit Score panel (`unit_score`, `overall_power`, `score_bonus` — the
  five Score Bonus lines). `detail_matches` says the re-developed figure equals `score`;
  on a failure the row carries `detail_error` instead. Stream: a `stage` `detail` runs
  after the search. `POST /api/row-detail` with `refine:false` returns the same figures
  plus timeline / distribution for any row.
- `source`: `event_search` (B), `score_search` (A, the naive re-sort) or `bound` (C found it).
  `status`: `searched` / `triage` (two-stage row kind), `null` for `bound`.
- `bound`: for `event_song` the key is `p_min` instead of `e_min`. `certified:false` with
  `overflow:true` means too many sets lie above the bound to enumerate (`sets_above: null`).
  `certified` is always conditional on the two `assumptions`. `null` when the boards are re-planned
  within the materials and when the teams come from the Score search's team screen
  (`event_mode.takes_screen`): neither has a bound.
- `certify`: `{"available": bool, "why": str | null}` — whether `certify: true` runs the bound's
  exact check on this search; it does not on Highlight, with boards re-planned within the
  materials, on a Multi Live ranking, or when the teams come from the Score search's team screen:
  Event Song Score of one song by Max, on the maxed account or with unlimited materials (`why` says
  which). The page offers "Prove it" only when `available`. `certify: true` on such a request of the
  screen's is answered by the event's own search and its check, not by the screen: its list can be a
  lower one.

## Not in scope

The Optimizer's `/api/search` does NOT take `objective`: it ranks by score. Event Points and Event
Song Score rankings are `/api/event/run`, on the account basis (a bonus counts only on the cards the
account owns, at their real levels).

## Cutoffs — ranking borders per region + prediction

Logic in `tools/web/cutoffs_view.py`; the store
(`tools/recon/proxy/dumps/cutoffs/<region>/<chapter>.jsonl`) is written only by
`tools/refresh/event_cutoffs.py`.

| method | path | what |
|---|---|---|
| GET | `/api/event/cutoffs?region=us\|as\|jp[&chapter=<id>][&kind=<kind>][&at=<ms>]` | stored borders + prediction. Default region `us`, newest chapter, first kind (`points`, else `total`). `at`: the chapter as it stood then (only the reads made by then; the forecast from the chapters ended by then); the body echoes `at`. 400 on a bad region or `at`; 503 `{available:false, region, error}` when that region was never synced |

### The poller

The server starts a local poller (`tools/web/cutoffs_poller.py`) that re-reads the borders
every 5 min; `HBUILDER_CUTOFFS_POLL_MIN=<min>` sets the interval and `=0` turns it off. Each
cycle runs `event_cutoffs.py --region all` — **never `--self`** — so every region is read with
its own **guest** account and the user's account is never used by it (with the VPS tracker
configured it runs `tracker_pull.py` instead). A guest refused `DATE_CHANGED` gets one
`Home/Login` (the client's daily login, guest-only) and a retry. 12 requests per cycle at
1 req/s (144/h at the default 5 min). All regions failing doubles the wait (cap 60 min); no
open chapter → 60 min.

### GET /api/event/cutoffs — response

```json
{"available": true, "region": "us", "regions": {"us": true, "as": true, "jp": true},
 "event_id": "marathon_event-normal-007", "event_name": "Point Rally Event",
 "chapter_id": "marathon_event-normal-007-chapter-01", "chapters": ["…"],
 "kind": "points", "kinds": ["points"],
 "start_time": 1792033200000, "end_time": 1792234799000, "reveal_time": 1792292400000,
 "now": 1792076000000, "ended": false, "elapsed_fraction": 0.2126,
 "captured_at": 1792075887983, "age_s": 112, "snapshots": 1,
 "self": {"rank": 1385, "score": 415427, "out_of_range": false, "captured_at": 1792075887983},
 "tiers": [
  {"rank": 1000, "grade_id": "marathon_ranking_grade-diamond", "grade_name": "Diamond",
   "color1": "CB94FA", "color2": "853EEF",
   "score": 558196, "captured_at": 1792075887983, "filled": true,
   "previous": null, "rate_per_hour": null,
   "series": [[1792075887983, 558196]],
   "prediction": {"method": "pace", "final": 2636146, "low": 2636146, "high": 2636146,
                  "plus_minus": 0, "confidence": "low",
                  "points": [[1792075887983, 558196], "… 25 points to end_time"], "band": [],
                  "inputs": {"elapsed_fraction": 0.2117, "rate_avg_per_hour": 47074,
                             "rate_recent_per_hour": null},
                  "note": "pace extrapolation from the average pace only …"}}
 ]}
```

- All times are **epoch milliseconds** (the game's own unit). `tiers` is in reward order (best
  first), one row per reward tier of THIS region (JP's tiers differ from US/AS).
- `score: null, filled: false`: the server returned no border for that rank (fewer players than
  the rank) — draw it as "not full yet". A tier at **1,598** appears to be the
  everybody-who-played floor (inferred), not a meaningful pace.
- `previous` / `rate_per_hour`: the read before the latest one and the per-hour change between
  them (`null` with a single read). This is NOT a fixed "last hour" delta: reads are only as
  frequent as the poller's interval or a hand-run `event_cutoffs.py`.
- `self`: the user's latest rank on this ranking, `null` unless an `event_cutoffs.py --self` run covered this region.
- `prediction` (`null` when the tier has no border, and for a Song Score / Total Score ranking
  with neither a usual final nor a past curve read this early): `method` `pace` | `template` | `final`;
  `final` / `low` / `high` / `plus_minus` = (high − low)/2; `points` = 25 `[t, v]` from the latest
  read to `end_time` (dashed line); `band` = `[t, lo, hi]` (shaded area; **empty when there is
  only one estimate — draw no band rather than invent one**); `confidence` `low` | `rough` |
  `medium` | `final`; `note` = one human sentence to show under the chart. The pace method
  under-predicts the end-of-event sprint by construction; show its `note`. A `template`
  forecast's `inputs.band_from` is `misses` (the band is how far earlier forecasts at the same
  point of a chapter missed, `inputs.misses` of them) or `floor` (too few on record yet).
  `inputs.usual_final` is what this border usually ends at (Total Score: the chapter's songs times
  the last event's final per song; a song, or a relay's Event Pt below Top 1,000: the latest chapters' final;
  `null` for the other Event Pt borders) and `inputs.reading_weight` (0 to 1) how much of the forecast is the
  border as read, the rest being that usual final: near 0 just after a border fills, near 1 at the
  end. `inputs.templates` counts the past curves already read at this point of their chapter (0: the
  usual final alone).

## GET /api/event/top — the top 100 of a chapter

`GET /api/event/top?region=us[&chapter=<id>][&kind=<k>][&uid=<public id>][&past=1][&at=<ms>]`. Read from
`dumps/cutoffs/<region>/<chapter>.top.jsonl`, which only the **24/7 tracker** writes
(`tools/refresh/event_tracker.py` on the VPS, pulled in by `tracker_pull.py`; with
`state/tracker_remote.json` present the server's poller runs the pull instead of
`event_cutoffs.py`). 400 on a bad region; 503 `{available:false,error}` when no board is stored.

`{region, chapter_id, event_id, event_name, chapter_number, start_time, end_time, now, kind,
captured_at, final, reads, first_read, chapters[{chapter_id, chapter_number}], rows[], player?}`.
Each row: `{rank, score, uid, name, gain_1h, rank_1h, reads_with_gain_1h, last_gain_at, pace_h}`
— `gain_1h`/`rank_1h` are null when the read an hour earlier did not have that player in the top
100 (`rank_1h` > 0 = climbed); `reads_with_gain_1h` counts READS that moved, not Lives (two Lives
between two reads count once); `pace_h` is Event Pt per hour from the oldest read inside the last
3 h, null under an hour of reads. With `uid`, `player = {uid, series: [[captured_at, score]]}`
while that player was in the top 100. Pure computation: `tools/web/top_view.py`.

**On demand:** each request (without `uid`) renews a 5-min viewer lease on the
VPS tracker for that region (`tracker_pull.py --watch <region>`, in the background, at most once per
50 s per region): while a lease holds the tracker reads that board every 5 min; with none it is not
read at all (the borders, every region, every 5 min regardless). The page re-asks every minute while it is
visible. `watching: true` in the body (also on the 503) says a lease was asked for. `past=1`
(a past event's board) asks for no lease. `at`: the board as it stood then.

## GET /api/event/history — every event on record

Pure read of `tools/recon/proxy/dumps/event_history.json`, which the refresh's `event_history` step
builds ADDITIVELY (an event once seen is never dropped) from three local sources: `event_meta.json`
(title, dates, banner, archived while the game lists the event), the cutoff store (the user's rank,
`self_points.jsonl` Event Pt from `Marathon/Top`, final borders) and the emblems the user holds
(`User/Get` `user_emblem_list`: the tier of events older than the stored reads). `{events: []}` before the
first build. Opened from the Event page's banner.

```
{events: [ {event_id, title, kind_label, starts_at, ends_at, banner,      // newest first
            chapters: [ {chapter_id, number, title, ranking: "points"|"total",
                         rank, outside, final, read_at, event_pt,
                         reached: {grade_id, grade_name, color1} | null,
                         from_emblem,                                      // tier only, no rank
                         borders: [{rank, grade_id, grade_name, color1, score|null}],
                         borders_final} ]} ]}
```

## GET /api/event/past — one past event

`GET /api/event/past?event=<event id>[&chapter=<chapter id>]`: the Event page's past-event view
(`/event?event=<event id>`). The event's name, kind, dates, banner and chapters come from the
event history (`GET /api/event/history`'s build); one chapter's bonus rules (default: the first)
from `dumps/marathon_bonus_archive.json`, which `marathon_bonus.py` keeps at every refresh (the
game lists only the open events, so a chapter is archived while it is listed and kept after).
Same shape as `GET /api/event`, plus `past: true`, `event_id` and `rules_on_record` (false: the
rules of that event were never read; `live`, `music` and `songs` are then empty);
`owned_bonus_cards` is always empty and `open_events` too. Nothing here is what `/api/event`,
`/api/event/run` or the Optimizer read. The rest of the view is the usual routes with
`chapter=<id>`: `/api/event/cutoffs` (and `at` to replay it) and `/api/event/top?past=1`.
