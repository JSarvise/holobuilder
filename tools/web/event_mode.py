"""Event Points mode for the web server: the event chapter open now (the one whose
window holds the current time, `marathon.pick_chapter`),
which cards and songs carry its bonus, and the account-basis search that ranks
teams by Event Points (or Event Song Score) instead of by score.

Three pieces, each a pure function of what it is handed so the tests can stub
the leaf:

- `event_payload`  — `GET /api/event`: the event's bonus rows grouped for a page,
  and the account's own bonus cards (live / song permil, level, bloom).
- `songs_payload`  — `GET /api/event/songs`: songs ranked by the song-length
  multiplier `L` (team-independent), an ESTIMATE (`LENGTH_FORMULA`).
- `search_event`   — the search behind `POST /api/event/run`:
    A. the two-stage search by score (its best score is `S_max`);
    B. the same search fed the event objective (`two_stage.objective_scorer`);
    C. a bound: a team beating B's best `f*` needs `E > E_min` (Event Points) or
       `P > P_min` (Event Song Score); every legal member set above it is counted
       and, when there are few enough, exact-scored under B's top leaders.
  `run_account_search` wires it to the real account basis (every owned rarity,
  real level / bloom / boards — on an account the best bonus carriers may be 4★/3★),
  or, with `basis: "maxed"` (the page's Maxed account), to the 5★
  catalogue maxed: every event card is a 5★, at bloom 5 the strongest carrier.

Rules (marathon.py): E = live rows summed per card, summed over the
five MEMBERS; P = song rows, MAX over the members; the leader slot adds nothing.
Whether P lifts Event Pt is not known, so Event Points stay on the raw score.

Nothing here writes a file.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import random
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

_SRC = str(Path(__file__).resolve().parents[2] / "src")  # this checkout's hbuilder
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
import plan_cut  # noqa: E402
import search_steps  # noqa: E402

from hbuilder import paths  # noqa: E402

if str(paths.REFRESH_DIR) not in sys.path:
    sys.path.insert(0, str(paths.REFRESH_DIR))

from hbuilder.domain import marathon as mar  # noqa: E402
from hbuilder.domain.collection import parse_power_up  # noqa: E402
from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hbuilder.domain.card import Card
    from hbuilder.domain.song import SongChart
    from hbuilder.solver.parallel_refine import RefineContext

EVENT_OBJECTIVES = ("event_points", "event_song")
# the pins the Score search takes too (`ondemand.parse_filters`)
FILTER_KEYS = ("leader_member", "leader_card", "no_leader_overlap", "require", "exclude")
DEFAULT_OBJECTIVE = "event_points"
DEFAULT_BOOSTS = 3
DEFAULT_TOP = 10
CERTIFY_LIMIT = 400_000
SEED = 20261013

# --- the song-length multiplier L -------------------------------------------------
# 50 free seconds, then a slope of 10/29 % a second. The master's Setting does not carry the
# constants; a result screen fixes them: Shallow Shadow (123 s, 3 boosts) shows +31 %. The
# boost term (300/200/200 permil for 1/2/3 boosts, 0 at 4+) is not in the master either, but
# the +31 % needs it. L is computed by the server; the client never does.
LENGTH_FREE_SECONDS = 50
LENGTH_SLOPE = (10, 29)  # percent per second, as an exact fraction
LENGTH_BOOST_UP = {1: 300, 2: 200, 3: 200}
LENGTH_FORMULA = (
    "L = 1000 + 10*ceil((sec - 50) * 10/29 * (1 + up/1000)); L = 1000 when "
    "sec <= 50; up = 300/200/200 permil for 1/2/3 boosts, 0 at 4+; sec = "
    "Music.playingSeconds (checked on Shallow Shadow, 123 s: +31 %)"
)
EP_SCORE_NOTE = (
    "Event Points use the raw score: whether the song bonus P lifts Event Pt is "
    "not known (holodori.best assumes it does)."
)


# --- Highlight ---------------------------------------------------------------------
# The multi Live pick "Highlight" (client enum LiveMultiMusicSelectionType.PICKUP = 3) draws a
# random whole song among every song sung by one of the chapter's Event Bonus holomems (its
# character-only live rows), group songs included. Its L is the length formula's for a
# HIGHLIGHT_SECONDS song whatever is drawn: +54 % at 1 boost, +50 % at 2-3, +42 % at 4+ (result
# screens show "Highlight Bonus +42%"). The bonus is rounded to a whole percent, so 169 s and
# 170 s give the same L. The draw favours the chapter's event songs (the client does not show
# the weights): they are taken to share 55 % of the draws and the rest of the pool the other
# 45 % (`marathon.HIGHLIGHT_EVENT_SHARE`, `marathon.highlight_weights`), so a team's expected score is that weighted mean of its
# score over the pool's charts.
HIGHLIGHT = "highlight"
HIGHLIGHT_SECONDS = 170
# What a team's Event Points add to its score, as a score: `marathon.event_objective`, times what it divides by
POINTS_PLUS = 120 * 15_000
# Highlight on a sample (the Score search's In general recipe; the default, opts["hl_sample"]
# False turns it off): the search ranks by the mean over HIGHLIGHT_SAMPLE of the pool's charts
# (`two_stage.chart_sample`), then its best HIGHLIGHT_RESCORE teams are scored on every chart
# of the pool and re-ranked. On 4 setups the served top 5-10 matches the full-pool search in
# about half the time (e.g. 160 -> 89 s).
HIGHLIGHT_SAMPLE = 6
HIGHLIGHT_RESCORE = 200
# Event Points on planned boards: the best row of each of this many of the best sets of members goes
# with them, so a set the plan lifts far is not left out for having none among those teams
HIGHLIGHT_SETS = 120
# the search's best teams that say which pool songs are worth scoring on their other chart too
# (`chart_check.worth_scoring`); every team then plays each song at its own better chart
HIGHLIGHT_SCREEN = 8
# a refined row's choice of charts (`_refine_rows`): the boards refined on one choice can make
# another song worth more at its other chart, and the boards refined on that one can again, so
# the choice is redone on each new set's boards, at most this many rounds
REFINE_CHOICE_ROUNDS = 4
HIGHLIGHT_NOTES = (
    "Highlight: a random whole song of the event holomems' songs; the chapter's event songs "
    "are taken to come up 55 % of the time (sharing it equally) and the other songs of the pool "
    "the other 45 %, equally (a pool of event songs only, or with none, is drawn uniformly); "
    "each team is ranked by that weighted MEAN of its score over every chart of the pool, "
    "and its length bonus is a 170 s song's whatever song is drawn (+54 % at 1 boost, +50 % at "
    "2-3, +42 % at 4+; seen in game at 3, 4 and 10 boosts, 1 boost from a player's report).",
    "Highlight: no Event Song Score bonus is counted (P = 0, assumed: the pick is not the "
    "event's bonus song set; Event Points use the raw score anyway).",
)


def is_highlight(song: object) -> bool:
    return str(song or "").strip().lower() == HIGHLIGHT


def event_holomems(event: mar.MarathonEvent) -> list[str]:
    """The chapter's Event Bonus holomems: its live rows naming a character and no card."""
    out: list[str] = []
    for row in event.rows_for(mar.LIVE_CHANNEL):
        if row.character_id and row.card_id is None and row.character_id not in out:
            out.append(row.character_id)
    return out


def _bonus_songs(event: mar.MarathonEvent) -> list[str]:
    """The songs the chapter's song-score bonus rows name, in row order."""
    out: list[str] = []
    for row in event.rows_for(mar.MUSIC_CHANNEL):
        if row.music_id and row.music_id not in out:
            out.append(row.music_id)
    return out


def chapter_songs(raw: Mapping, event: mar.MarathonEvent) -> list[str]:
    """Every song of the chapter, as the server lists them (`marathon_bonus.py`'s
    `event_songs`; a song without a song-score bonus row still earns Event Pt), then any
    song a bonus row names that the list lacks."""
    listed = [str(m) for m in (raw.get("event_songs") or {}).get(event.name) or ()]
    return listed + [m for m in _bonus_songs(event) if m not in listed]


def highlight_pool(
    holomems: Sequence[str], music_rows: Sequence[Mapping], charted: Sequence[str] | set | None = None
) -> tuple[list[str], list[str]]:
    """`(pool, skipped)`: every song (`main_Music` rows, `characterIds`) one of `holomems`
    sings, group songs included, sorted by music id. A song with no chart in `charted` (the
    charts on disk at the difficulty) goes to `skipped` instead; `charted` None keeps all."""
    want = set(holomems)
    pool: list[str] = []
    skipped: list[str] = []
    for data in music_rows:
        music_id = str((data or {}).get("id") or "")
        if not music_id or not want & set((data or {}).get("characterIds") or ()):
            continue
        (pool if charted is None or music_id in charted else skipped).append(music_id)
    return sorted(set(pool)), sorted(set(skipped))


def highlight_context(
    ctx: RefineContext,
    library: Iterable[SongChart],
    pool_ids: Sequence[str],
    event_songs: Iterable[str] = (),
    others: Sequence[SongChart] = (),
) -> tuple[RefineContext, tuple[SongChart, ...], list[str]]:
    """`(ctx, pool charts, lost ids)`: the leaf context scoring every chart of the pool and
    only those, a board per chart (a batch with no `chart_indices` is then the draw's MEAN
    over them, `RefinePool.batch_score`: the chapter's `event_songs` weighted as
    `highlight_weights` says). `lost`: pool songs `library` has no chart for. `others`: pool
    songs' other charts (`pool_contenders`), in the context after the pool's own: every evaluation
    then names the charts it plays, one a song, and the draw weighs those."""
    by_music = {c.music_id: c for c in library}
    charts = tuple(by_music[m] for m in pool_ids if m in by_music)
    lost = [m for m in pool_ids if m not in by_music]
    events = set(event_songs)
    every = (*charts, *others)
    flags = tuple(c.music_id in events for c in every)
    weighted = mar.highlight_weights(flags[: len(charts)]) is not None
    draw = (mar.HIGHLIGHT_EVENT_SHARE, flags) if weighted else None
    return dataclasses.replace(ctx, charts=every, board_per_chart=True, chart_draw=draw), charts, lost


def pool_contenders(
    charts: Sequence[SongChart], max_level: int | None, fever: float = 0.0
) -> list[SongChart]:
    """The other charts of each pool song worth trying, within the level the player clears and with
    the run's `fever` weight (`ChartLibrary.contenders`, the one-song check's own). The pool is
    scored without them when they cannot be read: an extra never costs the answer."""
    import leaf_inputs  # noqa: PLC0415

    try:
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
        return [
            other for c in charts for other in library.contenders(c.music_id, c.difficulty, max_level, fever)
        ]
    except Exception:  # noqa: BLE001 -- logged; every song stays on its own chart
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        return []


def play_pool(
    rows: Sequence[dict],
    reps: Sequence[Card],
    pool: Any,
    charts: Sequence[SongChart],
    others: Sequence[SongChart],
    by_max: bool = False,
) -> dict[int, tuple[int, ...]]:
    """Each of `rows` (best first) at the chart of each pool song that is worth more to ITS team: its
    `played` (indices into the context's charts, `charts` then `others`: `highlight_context`) and its
    `score`, the draw's mean over them. The best HIGHLIGHT_SCREEN rows say which songs are worth scoring
    twice; the choice is on each team's exact figures. A song's charts share their cast, so a team's
    board is the same on both, and all are scored together, as charts of one pool. Returns the songs worth
    scoring at other charts too, with those charts' indices. `by_max` (a search by Max): every figure, and so each
    song's chart, is the Max (every ACTIVE fires, at the slot order best for it)."""
    import chart_check  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415

    teams = [Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"])) for r in rows]
    own = {c.music_id: k for k, c in enumerate(charts)}
    other_at: dict[int, tuple[int, ...]] = {}
    for j, c in enumerate(others, len(charts)):
        other_at[own[c.music_id]] = (*other_at.get(own[c.music_id], ()), j)
    asked = sorted({*other_at, *chart_check.others_of(other_at)})
    figure = {"ceiling": True, "max_order": True} if by_max else {}
    screen = [
        dict(zip(asked, values))
        for values in pool.batch_score_per_chart(teams[:HIGHLIGHT_SCREEN], asked, **figure)
    ]
    other_at = chart_check.worth_scoring(other_at, screen)
    play_charts(rows, reps, pool, len(charts), other_at, by_max)
    return other_at


def play_charts(
    rows: Sequence[dict],
    reps: Sequence[Card],
    pool: Any,
    count: int,
    other_at: Mapping[int, Sequence[int]],
    by_max: bool = False,
) -> None:
    """Each of `rows` at the best of each pool song's charts for its team (`play_pool`), `other_at` the
    songs worth scoring at other charts of the pool's `count`: its `played`, its `score` and its `pool_both`."""
    import chart_check  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights  # noqa: PLC0415

    teams = [Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"])) for r in rows]
    figure = {"ceiling": True, "max_order": True} if by_max else {}
    asked = [*range(count), *chart_check.others_of(other_at)]
    for r, values in zip(rows, pool.batch_score_per_chart(teams, asked, **figure)):
        value = dict(zip(asked, values))
        r["played"] = chart_check.best_charts(count, other_at, value)
        r["score"] = chart_mean([value[k] for k in r["played"]], draw_weights(pool.ctx, r["played"]))
        # each song scored on other charts too: (its own chart's score, the other's), as chosen
        r["pool_both"] = chart_check.own_and_other(other_at, value, r["played"])


def highlight_sample(charts: Sequence[SongChart], event_songs: Iterable[str], count: int) -> list[SongChart]:
    """The `count` charts a Highlight search ranks on (`two_stage.chart_sample`): with the
    draw weighted (`highlight_weights`), each group gets the slots of its share (at least one
    each), so the sample's weighted mean stands for the pool's; otherwise one plain sample."""
    import two_stage  # noqa: PLC0415

    events = set(event_songs)
    flags = [c.music_id in events for c in charts]
    if mar.highlight_weights(flags) is None:
        return two_stage.chart_sample(charts, count)
    ev = [c for c, f in zip(charts, flags) if f]
    rest = [c for c, f in zip(charts, flags) if not f]
    k = min(len(ev), max(1, min(count - 1, round(count * mar.HIGHLIGHT_EVENT_SHARE))))
    picked = {id(c) for c in two_stage.chart_sample(ev, k) + two_stage.chart_sample(rest, count - k)}
    return [c for c in charts if id(c) in picked]


def pool_weights(pool_ids: Sequence[str], event_songs: Iterable[str]) -> list[float]:
    """Each pool song's chance in the draw, in order (`highlight_weights`; uniform when it
    gives None)."""
    events = set(event_songs)
    w = mar.highlight_weights([m in events for m in pool_ids])
    return w if w is not None else [1.0 / len(pool_ids)] * len(pool_ids) if pool_ids else []


class EventRequestError(ValueError):
    """A bad request body — the route answers 400 with this message."""


def _ceil_div(num: int, den: int) -> int:
    return -(-num // den)


def length_permil_estimate(seconds: float | int | None, boosts: int) -> int | None:
    """`L` in permil for a song of `seconds` played with `boosts` (`LENGTH_FORMULA`)."""
    if seconds is None:
        return None
    sec = int(seconds)
    if sec <= LENGTH_FREE_SECONDS:
        return 1000
    up = LENGTH_BOOST_UP.get(int(boosts), 0)
    num, den = LENGTH_SLOPE
    pct = _ceil_div((sec - LENGTH_FREE_SECONDS) * num * (1000 + up), den * 1000)
    return 1000 + 10 * pct


# --- request parsing ----------------------------------------------------------
def parse_event_body(body: Mapping) -> dict:
    """`{objective, song, boosts, holopass, workers, top, event}` or EventRequestError.
    `difficulty` is resolved by the server's own parser (same 400 as every route)."""
    if not isinstance(body, Mapping):
        raise EventRequestError("the body must be a JSON object")
    objective = body.get("objective", DEFAULT_OBJECTIVE)
    if objective in (None, ""):
        objective = DEFAULT_OBJECTIVE
    if objective not in EVENT_OBJECTIVES:
        raise EventRequestError(f"unknown objective {objective!r}; one of {list(EVENT_OBJECTIVES)}")
    song = str(body.get("song") or "").strip()
    if not song:
        raise EventRequestError("'song' (a music id such as m0342, or 'highlight') is required")
    # Multi Live: with Event Song Score, the ranking is the player's contribution to the
    # room's MULTI SCORE (score + the fever section's bonuses), which has no song bonus
    # and so is defined on a Highlight pool too; with Event Points, the Event Pt of a Live
    # whose room MULTI SCORE carries that contribution (`room_others`: the other players'
    # MULTI SCORE, else 0: the player's own part)
    multi = body.get("multi") is True
    room_others = body.get("room_others")
    if room_others in (None, ""):
        room_others = None
    elif isinstance(room_others, bool) or not isinstance(room_others, int) or room_others < 0:
        raise EventRequestError(f"'room_others' must be an integer >= 0, got {room_others!r}")
    if is_highlight(song):
        song = HIGHLIGHT
    boosts = body.get("boosts", DEFAULT_BOOSTS)
    if boosts is None:
        boosts = DEFAULT_BOOSTS
    if isinstance(boosts, bool) or not isinstance(boosts, int) or not 1 <= boosts <= 10:
        raise EventRequestError(f"'boosts' must be an integer 1..10, got {boosts!r}")
    holopass = body.get("holopass", True)
    if holopass is None:
        holopass = True
    if not isinstance(holopass, bool):
        raise EventRequestError(f"'holopass' must be true or false, got {holopass!r}")
    workers = body.get("workers")
    if workers is not None and (isinstance(workers, bool) or not isinstance(workers, int) or workers < 1):
        raise EventRequestError(f"'workers' must be a positive integer, got {workers!r}")
    top = body.get("top", DEFAULT_TOP)
    if isinstance(top, bool) or not isinstance(top, int):
        raise EventRequestError(f"'top' must be an integer, got {top!r}")
    event = body.get("event")
    if event is not None and not isinstance(event, str):
        raise EventRequestError("'event' must be an event key string")
    certify = body.get("certify", False)
    if not isinstance(certify, bool):
        raise EventRequestError(f"'certify' must be true or false, got {certify!r}")
    # the Score search's levers (`ondemand.Assumptions`, `ondemand.Filters`), checked
    # here and kept as plain JSON (the job echoes its opts); absent -> the default
    # account basis (`run_account_search`)
    assumptions = body.get("assumptions")
    if assumptions is not None:
        import ondemand  # noqa: PLC0415

        if not isinstance(assumptions, Mapping):
            raise EventRequestError("'assumptions' must be an object")
        try:
            ondemand.parse_assumptions(assumptions)
        except (TypeError, ValueError) as exc:
            raise EventRequestError(f"bad assumptions: {exc}") from exc
        assumptions = dict(assumptions)
    # "maxed": the page's Maxed account (every card in the game at max level and bloom, every
    # holomem at max level with a complete board) -- the account levers do not apply to it
    basis = str(body.get("basis") or "account")
    if basis not in ("account", "maxed"):
        raise EventRequestError(f"'basis' must be 'account' or 'maxed', got {basis!r}")
    if basis == "maxed" and assumptions is not None:
        raise EventRequestError("'assumptions' are the account's levers: not with basis 'maxed'")
    try:
        power_up = parse_power_up(body.get("power_up"))
    except ValueError as exc:
        raise EventRequestError(str(exc)) from exc
    filters = {k: body.get(k) for k in FILTER_KEYS if body.get(k) not in (None, "", [], False)}
    # Sort by Max (Event Song Score): the teams ranked by their Max (every Active fires), as the
    # Score goal's Sort by Max ranks; in Multi Live the Max of the MULTI SCORE contribution. On a
    # Highlight pool, the draw's mean of each song's Max
    rank = "max" if body.get("rank") == "max" and objective == "event_song" else "expected"
    return {
        "objective": objective,
        "rank": rank,
        "song": song,
        "boosts": boosts,
        "holopass": holopass,
        **(
            {"point_options": True}
            if objective == "event_points" and body.get("point_options") is True
            else {}
        ),
        "basis": basis,
        "workers": workers,
        "top": max(1, min(50, top)),
        "event": event or None,
        "certify": certify,
        "assumptions": assumptions,
        "filters": filters,
        # how the run is played (`ondemand.parse_play`): the page's Platform and Auto
        "platform": "pc" if str(body.get("platform") or "").lower() == "pc" else "mobile",
        "auto": body.get("auto") is True,
        **({"power_up": power_up} if power_up is not None else {}),
        "multi": multi,
        "room_others": room_others if multi and objective == "event_points" else None,
    }


def contribution_mode(opts: Mapping) -> bool:
    """Whether a run ranks by the MULTI SCORE contribution: Event Song Score in Multi Live.
    Its value is `score + 1.5 F`: the fever bonus and no song bonus (the room's MULTI SCORE
    carries the in-live score; the song bonus is applied to the event record only)."""
    return bool(opts.get("multi")) and opts.get("objective") == "event_song"


def multi_points_mode(opts: Mapping) -> bool:
    """Whether a run ranks by Event Points in Multi Live (`marathon.event_objective`'s room
    terms, the fever weighted by `marathon.multi_points_fever_weight`)."""
    return bool(opts.get("multi")) and opts.get("objective") == "event_points"


def request_fever(opts: Mapping, event_key: str | None) -> float:
    """The fever weight a run is scored with (`ScoringConfig.fever_weight`), 0 in solo: the whole
    bonus for the MULTI SCORE contribution, the event's own weight for Event Points."""
    if contribution_mode(opts):
        return FEVER_BONUS_COEFFICIENT
    if multi_points_mode(opts):
        return mar.multi_points_fever_weight(mar.multi_divisor(event_key or _current_event_key()))
    return 0.0


def row_split(
    rows: Sequence[dict],
    reps: Sequence[Card],
    pool: Any,
    charts: Sequence[int],
    weight: float,
    planned: Mapping[int, tuple] | None = None,
    with_max: bool = True,
    *,
    max_order: bool,
    replanned: bool = True,
) -> None:
    """A Multi Live row's figures from ONE develop of its board (`RefinePool.batch_split`),
    at the slot order its weighted value plays on each chart (`max_order`, a row ranked by Max:
    the order best for the Max): `song_max` (every ACTIVE fires; `with_max`),
    `song_solo` (the score without the fever weight) and `multi_score`, the contribution to
    the room's MULTI SCORE (`S + 1.5 F`, 1.5 F = the fever section's bonuses); means over `charts`
    on a Highlight pool. On the board each row is served on (`row_ceilings`: a re-planned
    search's rows on their own plan, a row without one skipped; not `replanned`, one without a plan
    is on its develop). Rows already holding them are skipped."""
    from hbuilder.domain.team import Team  # noqa: PLC0415

    todo = [
        r
        for r in rows
        if r.get("song_solo") is None and (planned is None or planned.get(id(r)) is not None or not replanned)
    ]
    teams = [Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"])) for r in todo]
    # the level each row was served at (`row_ceilings`): a Max search serves level-2 boards
    refine = [2 if r.get("refined") == 2 else 1 if r.get("refined") else 0 for r in todo]
    boards = [None if planned is None else planned.get(id(r)) for r in todo]
    for r, (e, top, solo) in zip(todo, pool.batch_split(teams, charts, refine, boards, max_order=max_order)):
        if with_max:
            r["song_max"] = float(top)
        r["song_solo"] = float(solo)
        # the fever part from the split's own expectation (the row's score, on the same board)
        r["multi_score"] = float(solo) + FEVER_BONUS_COEFFICIENT * (float(e) - float(solo)) / weight


# --- GET /api/event -------------------------------------------------------------
def _chr_of(card_id: str) -> str:
    parts = str(card_id).split("-")
    return f"chr-{parts[1]}" if len(parts) > 1 else str(card_id)


def card_label(card: Card) -> str:
    return f"{card.member} / {card.costume_name} ({card.rarity})"


def _rarity_int(rarity) -> int | None:
    head = str(rarity or "")[:1]
    return int(head) if head.isdigit() else None


def card_object(
    card_id: str,
    card: Card | None,
    *,
    state: Mapping | None,
    owned: bool,
    live_permil: int,
    song_permil: int,
    **extra: Any,
) -> dict:
    """THE card shape every route here returns (the page draws a card face from it)."""
    state = state or {}
    out = {
        "id": card_id,
        "member": getattr(card, "member", None),
        "costume_name": getattr(card, "costume_name", None),
        "chr": _chr_of(card_id),
        "type": getattr(card, "type", None),
        "rarity": _rarity_int(getattr(card, "rarity", None)),
        "level": state.get("level"),
        "bloom": state.get("bloom"),
        "limit_break": state.get("limit_break"),
        "owned": owned,
        "live_permil": live_permil,
        "song_permil": song_permil,
        "name": card_label(card) if card is not None else card_id,
    }
    out.update(extra)
    return out


# --- the event's name, kind, times and banner (event_art.py -> dumps/event_meta.json) ----
EVENT_META_KEYS = ("title", "kind_label", "starts_at", "ends_at", "art", "logo")


def event_meta_fields(meta: Mapping | None, key: str, art_dir: Path | None) -> dict:
    """`{title, kind_label, starts_at, ends_at, art, logo}` for the event chapter `key`.

    Every value is null when `meta` has no entry for the event. `art` / `logo` are URLs under
    `/eventart/` and only when the file is on disk in `art_dir` (a read, never a write)."""
    out: dict = dict.fromkeys(EVENT_META_KEYS)
    entry = chapter = None
    for ev in (meta or {}).get("events") or []:
        chapters = ev.get("chapters") or []
        hit = next((c for c in chapters if c.get("id") == key), None)
        if hit is not None or (ev.get("event_id") and key.startswith(ev["event_id"] + "-")):
            entry, chapter = ev, hit
            break
    if entry is None:
        return out
    out["title"] = (chapter or {}).get("title") or entry.get("title")
    out["kind_label"] = entry.get("kind_label")
    out["starts_at"] = entry.get("starts_at")
    out["ends_at"] = (chapter or {}).get("ends_at") or entry.get("ends_at")
    for field, kind in (("art", "banner"), ("logo", "logo")):
        name = (entry.get("art") or {}).get(kind)
        if (
            name
            and art_dir is not None
            and "/" not in name
            and "\\" not in name
            and (Path(art_dir) / name).is_file()
        ):
            out[field] = f"/eventart/{name}"
    return out


def event_payload(
    raw: Mapping,
    event: mar.MarathonEvent,
    *,
    open_keys: Sequence[str],
    cards_by_id: Mapping[str, Any],
    owned_ids: Sequence[str],
    collection: Mapping[str, Mapping],
    titles: Mapping[str, str],
    chr_names: Mapping[str, str],
    meta: Mapping | None = None,
    art_dir: Path | None = None,
    singers: Mapping[str, str] | None = None,
    music_meta: Mapping[str, Mapping] | None = None,
) -> dict:
    """The current event's bonus rows, grouped for a page, and the account's bonus cards.
    `meta` / `art_dir`: `dumps/event_meta.json` + `dumps/event_art/` (`event_art.py`), which
    fill the event's title, kind, times and banner; absent, those stay null. `singers` /
    `music_meta` (music id -> its `main_Music` row): each event song's singers and whether
    it is a group or a solo song, for `songs`."""
    owned = set(owned_ids)
    blooms = {k: (v or {}).get("bloom") for k, v in collection.items()}
    live_rows = event.rows_for(mar.LIVE_CHANNEL)
    music = event.rows_for(mar.MUSIC_CHANNEL)
    song_ids = _bonus_songs(event)
    listed = chapter_songs(raw, event)

    def permils(card_id: str) -> tuple[int, dict[str, int]]:
        card = cards_by_id.get(card_id)
        if card is None:
            return 0, {}
        bloom = blooms.get(card_id) if card_id in owned else None
        live = mar._card_permil(card, live_rows, bloom=bloom, music_id=None)
        songs = {m: p for m in song_ids if (p := mar._card_permil(card, music, bloom=bloom, music_id=m))}
        return live, songs

    def card_brief(card_id: str, **extra) -> dict:
        live, songs = permils(card_id)
        return card_object(
            card_id,
            cards_by_id.get(card_id),
            state=collection.get(card_id) if card_id in owned else None,
            owned=card_id in owned,
            live_permil=live,
            song_permil=max(songs.values(), default=0),
            song_permil_by_music=songs,
            **extra,
        )

    holomems, bonus_cards, attributes = [], [], []
    rarity_bloom: dict[str, dict[str, int]] = {}
    for row in event.rows_for(mar.LIVE_CHANNEL):
        if row.card_id is not None:
            bonus_cards.append(card_brief(row.card_id, permil=row.permil))
        elif row.character_id is not None:
            holomems.append(
                {
                    "character_id": row.character_id,
                    "name": chr_names.get(row.character_id, row.character_id),
                    "permil": row.permil,
                }
            )
        elif row.rarity is not None:
            rarity_bloom.setdefault(str(row.rarity), {})[str(row.bloom)] = row.permil
        elif row.attribute is not None:
            attributes.append({"attribute": row.attribute, "permil": row.permil})
    music_rows = []
    for row in music:
        entry: dict[str, Any] = {
            "music_id": row.music_id,
            "title": titles.get(row.music_id or "", row.music_id),
            "permil": row.permil,
        }
        if row.card_id is not None:
            entry["card"] = card_brief(row.card_id)
        elif row.character_id is not None:
            entry.update(
                character_id=row.character_id, name=chr_names.get(row.character_id, row.character_id)
            )
        music_rows.append(entry)

    mine = []
    for card_id in owned_ids:
        if card_id not in cards_by_id:
            continue
        entry = card_brief(card_id)
        if entry["live_permil"] or entry["song_permil"]:
            mine.append(entry)
    mine.sort(key=lambda r: (-r["live_permil"], -r["song_permil"], r["id"]))
    key = event.name
    return {
        "available": True,
        "event": {
            "key": key,
            **event_meta_fields(meta, key, art_dir),
            "chapter": key.rsplit("chapter-", 1)[1] if "chapter-" in key else None,
        },
        "open_events": list(open_keys),
        # the chapters of THIS event (a Spotlight event has one per holomem, run in turn):
        # the page's chapter tabs, each with its window and whether it is running now
        "chapters": event_chapters(meta, key, open_keys, raw),
        "fetched_at": raw.get("live_fetched_at"),
        "live": {
            "holomems": holomems,
            "cards": bonus_cards,
            "rarity_bloom": rarity_bloom,
            "attributes": attributes,
        },
        "music": music_rows,
        "event_songs": listed,
        # each event song: its singers, group / solo, and whether a card lifts its score
        "songs": [
            {
                "music_id": m,
                "title": titles.get(m, m),
                "singer": (singers or {}).get(m, ""),
                "singer_type": singer_type((music_meta or {}).get(m)),
                "song_bonus": m in song_ids,
            }
            for m in listed
        ],
        "owned_bonus_cards": mine,
        "rules": {
            "E": "live rows summed per card, summed over the 5 members (leader adds nothing)",
            "P": "song rows of the played song, MAX over the 5 members",
            "event_points": EP_SCORE_NOTE,
        },
    }


def singer_type(music_row: Mapping | None) -> str | None:
    """`main_Music`'s `musicSingerType` as `solo` / `group` / ... (None when unknown)."""
    raw = str((music_row or {}).get("musicSingerType") or "")
    return raw.rsplit("_TYPE_", 1)[-1].lower() if "_TYPE_" in raw else None


# --- GET /api/event/past ---------------------------------------------------------
def _past_meta(entry: Mapping) -> dict:
    """An `event_history` / `event_archive` event as `event_meta.json`'s shape (one event),
    so `event_meta_fields` and `event_chapters` read it."""
    chapters = entry.get("chapters") or {}
    rows = chapters.values() if isinstance(chapters, Mapping) else chapters
    return {
        "events": [
            {
                "event_id": entry.get("event_id"),
                "title": entry.get("title"),
                "kind_label": entry.get("kind_label"),
                "starts_at": entry.get("starts_at"),
                "ends_at": entry.get("ends_at"),
                "art": entry.get("art") or ({"banner": entry["banner"]} if entry.get("banner") else {}),
                "chapters": [
                    {
                        "id": ch.get("chapter_id"),
                        "number": int(ch.get("number") or 0) or None,
                        "title": ch.get("title"),
                        "ends_at": ch.get("ends_at"),
                    }
                    for ch in rows
                    if ch.get("chapter_id")
                ],
            }
        ]
    }


def past_event_payload(
    entry: Mapping,
    archive: Mapping | None,
    chapter_key: str | None = None,
    *,
    cards_by_id: Mapping[str, Any],
    owned_ids: Sequence[str],
    collection: Mapping[str, Mapping],
    titles: Mapping[str, str],
    chr_names: Mapping[str, str],
    art_dir: Path | None = None,
    singers: Mapping[str, str] | None = None,
    music_meta: Mapping[str, Mapping] | None = None,
) -> dict:
    """One event on record, for the Event page's past-event view: its name, banner, chapters
    and, when `marathon_bonus_archive.json` kept them, one chapter's bonus rules in the shape
    of `event_payload`. Read-only, and apart from the open event: nothing here is what the
    Optimizer or `/api/event` read. `owned_bonus_cards` stays empty (today's collection
    against old rules would read as that event's result). Raises LookupError for a chapter
    the event does not have."""
    meta = _past_meta(entry)
    keys = sorted(c["id"] for c in meta["events"][0]["chapters"])
    if not keys:
        raise LookupError(f"no chapter of {entry.get('event_id')!r} is on record")
    chosen = chapter_key or keys[0]
    if chosen not in keys:
        raise LookupError(f"{entry.get('event_id')!r} has no chapter {chosen!r}")
    archived = (archive or {}).get("chapters") or {}
    # every archived chapter of this event: each chapter tab's face (its holomem)
    raw_all = {"groups": [g for k in keys for g in (archived.get(k) or {}).get("groups") or []]}
    got = archived.get(chosen)
    if got and got.get("groups"):
        raw = {
            "current_group_ids": [g["group_id"] for g in got["groups"]],
            "groups": got["groups"],
            "event_songs": {chosen: list(got.get("event_songs") or [])},
            "live_fetched_at": got.get("fetched_at"),
        }
        _raw, event, _keys = bundle_from_raw(raw, chosen)
        out = event_payload(
            raw,
            event,
            open_keys=[],
            cards_by_id=cards_by_id,
            owned_ids=owned_ids,
            collection=collection,
            titles=titles,
            chr_names=chr_names,
            meta=meta,
            art_dir=art_dir,
            singers=singers,
            music_meta=music_meta,
        )
        out["rules_on_record"] = True
    else:
        out = {
            "available": True,
            "event": {
                "key": chosen,
                **event_meta_fields(meta, chosen, art_dir),
                "chapter": chosen.rsplit("chapter-", 1)[1] if "chapter-" in chosen else None,
            },
            "fetched_at": None,
            "live": {"holomems": [], "cards": [], "rarity_bloom": {}, "attributes": []},
            "music": [],
            "event_songs": [],
            "songs": [],
            "rules_on_record": False,
        }
    out["past"] = True
    out["event_id"] = entry.get("event_id")
    out["open_events"] = []
    out["owned_bonus_cards"] = []
    out["chapters"] = event_chapters(meta, chosen, [], raw_all)
    return out


# --- GET /api/event/songs -------------------------------------------------------
def songs_payload(
    music_rows: Sequence[Mapping],
    *,
    titles: Mapping[str, str],
    boosts: int,
    event: mar.MarathonEvent | None,
    charted: Mapping[str, int] | None,
    singers: Mapping[str, str] | None = None,
    difficulty: str = "EXPERT",
    picks: Mapping[str, str] | None = None,
) -> dict:
    """Songs ranked by the L estimate (team-independent), longest bonus first. `picks`
    (`{music id: difficulty}`, a level cap's): each song's own chart, `charted` its notes."""
    event_songs: dict[str, list[str]] = {}
    if event is not None:
        for row in event.rows_for(mar.MUSIC_CHANNEL):
            if row.music_id:
                # a row names a card or a holomem; one that names neither still makes it an event song
                holder = row.card_id or row.character_id
                cards_of_song = event_songs.setdefault(row.music_id, [])
                if holder:
                    cards_of_song.append(holder)
    songs: list[dict[str, Any]] = []
    for data in music_rows:
        music_id = str(data.get("id") or "")
        if not music_id:
            continue
        seconds = data.get("playingSeconds")
        length = length_permil_estimate(seconds, boosts)
        remarks = []
        if music_id in event_songs:
            remarks.append(f"event song: Event Song Score bonus for {len(event_songs[music_id])} card(s)")
        if seconds is not None and int(seconds) <= LENGTH_FREE_SECONDS:
            remarks.append(f"<= {LENGTH_FREE_SECONDS} s: no length bonus")
        if charted is not None and music_id not in charted:
            remarks.append(
                "no chart on disk at this difficulty: cannot be searched"
                if picks is None
                else "every chart is above the level cap: cannot be searched"
            )
        songs.append(
            {
                "music_id": music_id,
                "title": titles.get(music_id, music_id),
                "singer": (singers or {}).get(music_id, ""),
                "notes": None if charted is None else charted.get(music_id),
                "seconds": seconds,
                "length_permil": length,
                "event_song": music_id in event_songs,
                "event_song_cards": event_songs.get(music_id, []),
                "chart_available": None if charted is None else music_id in charted,
                **({"difficulty": picks.get(music_id)} if picks is not None else {}),
                "note": "; ".join(remarks),
            }
        )
    songs.sort(key=lambda s: (-(s["length_permil"] or 0), -(s["seconds"] or 0), s["music_id"]))
    for rank, song in enumerate(songs, 1):
        song["rank"] = rank
    return {
        "boosts": boosts,
        "difficulty": difficulty,
        "length_multiplier_estimated": True,
        "formula": LENGTH_FORMULA,
        "note": (
            "Ranked by L alone; real Event Pt also depends on the team's score, but "
            "weakly (the 120 floor dominates)."
        ),
        "songs": songs,
    }


# --- the search ------------------------------------------------------------------
class EventCancelled(Exception):
    """Raised from inside the scorer when the job's cancel flag is set."""


def _aggregate(bonus: Sequence[tuple[int, int]], members: Sequence[int]) -> tuple[int, int]:
    return (sum(bonus[i][0] for i in members), max(bonus[i][1] for i in members))


def sets_above(
    values: Sequence[int], hol: Sequence[str], threshold: float, *, use_max: bool, limit: int
) -> tuple[list[tuple[int, ...]], bool]:
    """Every legal member set (5 distinct holomems) whose sum (or max) of `values`
    exceeds `threshold`; `(sets, overflowed)` — overflowed when more than `limit`.
    Carriers (value > 0) first, then filled with plain cards. A set made only of
    plain cards has value 0, so it qualifies only when `threshold < 0`, which this
    reports as an overflow (every legal set would qualify)."""
    if threshold < 0:
        return [], True
    n = len(values)
    carriers = [i for i in range(n) if values[i] > 0]
    plain = [i for i in range(n) if values[i] <= 0]
    above: list[tuple[int, ...]] = []
    for k in range(5, 0, -1):
        for core in itertools.combinations(carriers, k):
            agg = max(values[i] for i in core) if use_max else sum(values[i] for i in core)
            if agg <= threshold:
                continue
            names = {hol[i] for i in core}
            if len(names) != k:
                continue
            for fill in itertools.combinations(plain, 5 - k):
                if len(names | {hol[i] for i in fill}) == 5:
                    above.append(tuple(sorted(core + fill)))
                    if len(above) > limit:
                        return above, True
    return above, False


def level_2_rows(top: int) -> int:
    """The rows shown whose boards `_refine_rows` raises to level 2 (with the teams just below them)
    for a request of `top` rows: at least plan_cut.SEARCH_HEAD. Level 2 reorders the rows, so choosing it for
    the rows asked for would make a shorter list another answer, not the first rows of a longer one
    up to the most rows the page shows."""
    return max(top, plan_cut.SEARCH_HEAD.first)


# a Highlight search by Max with boards per song (Multi Live without a pool setup): the rows its
# rescore hands on. Refining each row's boards for the Max reorders them far more than for the
# expectation, so a head of `plan_cut.SEARCH_HEAD` loses the #1 a longer list finds; 50 (the API's largest
# `top`) gives the same #1 as refining every rescored row (200) in the measured pools, in half to two
# thirds of its time
HL_MAX_REFINE_HEAD = 50


def served_request(opts: Mapping, event: Any) -> tuple:
    """What an event search's values depend on but its pins and the chart's difficulty: the request its
    served teams are held under (`search_steps.ServedTeams`)."""
    fields = {
        k: opts.get(k)
        for k in (
            "assumptions",
            "objective",
            "rank",
            "song",
            "boosts",
            "holopass",
            "point_options",
            "platform",
            "auto",
            "power_up",
            "multi",
            "room_others",
            "max_level",
        )
    }
    return (
        opts.get("basis"),
        "event",
        getattr(event, "name", None),
        opts.get("event"),
        json.dumps(fields, sort_keys=True, default=str),
    )


def search_event(
    *,
    reps: Sequence,
    leaders: Sequence,
    score: Callable,
    bonus: Sequence[tuple[int, int]],
    objective: str,
    base_leader: object,
    always: Sequence = (),
    gate_of: Callable[[Any], tuple | None] | None = None,
    top: int = DEFAULT_TOP,
    certify_limit: int = CERTIFY_LIMIT,
    seed: int = SEED,
    on_stage: Callable[[str, str, dict], None] | None = None,
    search_options: Mapping | None = None,
    engine: str = "joint",
    certify: bool = True,
    room: Mapping | None = None,
    set_rows: int = 0,
) -> dict:
    """A / B / C on one song. `score(leader, sets) -> raw scores` (cancel by raising
    from it); `bonus[i] = (live permil, song permil)` of pool card i. Returns the
    candidate rows (leader, members, raw score, E, P, objective, source) best
    first, and the bound block.

    `engine` "joint" (the default: the leader chosen inside one
    search, `joint_search.search_song`, ~5 s a search on the account) or
    "two_stage" (the base search + leader triage + per-leader searches).
    `certify` False skips C's exact check of every set above the threshold (the
    threshold is still reported; on m0342 the check is 37,350 sets, 61 s).
    `room`: Event Points in Multi Live (`marathon.event_objective`'s `multi_divisor` and
    `room_rest`), the same constants for every value of the search. `set_rows` (the joint engine): the
    best row of each of that many of the best sets of members too, wherever it ranks; `leader_best` in the
    answer: each leader's best value of the search, by card id."""
    import two_stage  # noqa: PLC0415

    room = dict(room or {})

    if objective not in EVENT_OBJECTIVES:
        raise ValueError(f"unknown objective {objective!r}")
    stage = on_stage or (lambda *_a: None)
    hol = tuple(c.member for c in reps)
    if engine == "joint":
        import joint_search  # noqa: PLC0415

        def run_search(scorer):
            # no forced singers: the leader model finds them (on 5 songs: same best team,
            # 1/3 of the evaluations)
            return joint_search.search_song(
                reps, leaders, scorer, gate_of=gate_of, seed=seed, **dict(search_options or {})
            )
    elif engine == "two_stage":
        common = dict(
            base_leader=base_leader,
            always=list(always),
            gate_of=gate_of,
            margin=0.04,
            triage_top=300,
            tier=100,
            seed=seed,
            **dict(search_options or {}),
        )

        def run_search(scorer):
            return two_stage.search_song(reps, leaders, scorer, **common)
    else:
        raise ValueError(f"unknown engine {engine!r}")

    def value_of(raw: float, members) -> tuple[int, int, float]:
        e, p = _aggregate(bonus, members)
        return e, p, mar.event_objective(raw, objective=objective, live_permil=e, song_permil=p, **room)

    raw_cache: dict[tuple[str, tuple[int, ...]], float] = {}

    def raw_score(leader, members) -> float:
        key = (leader.id, tuple(members))
        if key not in raw_cache:
            raw_cache[key] = float(score(leader, [tuple(members)])[0])
        return raw_cache[key]

    def row(leader, members, raw, source, status=None) -> dict:
        e, p, value = value_of(raw, members)
        return {
            "leader": leader,
            "members": tuple(members),
            "score": raw,
            "live_permil": e,
            "song_permil": p,
            "objective": value,
            "source": source,
            "status": status,
        }

    def recording(leader, sets):
        sets = list(sets)
        values = score(leader, sets)
        for members, value in zip(sets, values):
            raw_cache.setdefault((leader.id, tuple(members)), float(value))
        return values

    if getattr(score, "many", None) is not None:

        def recording_many(groups):
            groups = [(leader, list(sets)) for leader, sets in groups]
            values_by_group = score.many(groups)
            for (leader, sets), values in zip(groups, values_by_group):
                for members, value in zip(sets, values):
                    raw_cache.setdefault((leader.id, tuple(members)), float(value))
            return values_by_group

        recording.many = recording_many  # type: ignore[attr-defined]

    # A: by score (S_max for the bound, and the naive re-sort as candidates). Only
    # when certifying: S_max is what the bound needs, and B already ranks by the
    # objective itself.
    a_rows: list[dict] = []
    a = None
    if certify:
        t0 = time.perf_counter()
        stage("score_search", "active", {})
        a = run_search(score)
        for r in a["rows"]:
            for value, members in r.get("ranking") or [(r["best"], r["members"])]:
                raw_cache.setdefault((r["leader"].id, tuple(members)), float(value))
                a_rows.append(row(r["leader"], members, float(value), "score_search", r["status"]))
        a_rows.sort(key=lambda r: -r["objective"])
        stage(
            "score_search",
            "done",
            {
                "best_score": max(r["score"] for r in a_rows),
                "seconds": time.perf_counter() - t0,
                "exact_evals": a["stats"]["exact_evals"],
            },
        )

    # B: the objective inside the search
    t0 = time.perf_counter()
    stage("event_search", "active", {})
    wrapped = two_stage.objective_scorer(recording, bonus, objective, room)
    b = run_search(wrapped)
    if engine == "joint":
        # the true top teams across leaders (a leader may hold several)
        flat = sorted(
            (
                (value, r["position"], r["leader"], members)
                for r in b["rows"]
                for value, members in r["ranking"]
            ),
            key=lambda t: (-t[0], t[1], t[3]),
        )
        # the singers' best teams below that head too, so the exact re-plan can reach
        # them (`plan_cut.SEARCHED`): the quick plan ranks a singer-led team low and
        # the re-plan lifts it most (the singer extras of the event re-plan can only come
        # from these rows)
        singing = {id(c) for c in always}
        handed = plan_cut.SEARCH_HEAD.rows(top).pick(flat, sings=lambda t: id(t[2]) in singing)
        picked = [(*flat[k][2:], "searched") for k in handed]
        leader_best: dict[str, float] = {}
        first_of: dict[tuple[int, ...], Card] = {}
        for value, _p, leader, members in flat:
            leader_best.setdefault(leader.id, float(value))
            if set_rows:
                first_of.setdefault(tuple(members), leader)
        held = {tuple(members) for _leader, members, _status in picked}
        more_sets = [
            (leader, members, "searched")
            for members, leader in list(first_of.items())[:set_rows]
            if members not in held
        ]
    else:
        picked = [(r["leader"], r["members"], r["status"]) for r in b["rows"][: level_2_rows(top)]]
        leader_best, more_sets = {}, []
    b_rows = [
        row(leader, members, raw_score(leader, members), "event_search", status)
        for leader, members, status in picked
    ]
    # the best score is the search's own rows': the other sets' are there to be planned
    best_score = max([r["score"] for r in a_rows] + [r["score"] for r in b_rows])
    b_rows += [
        row(leader, members, raw_score(leader, members), "event_search", status)
        for leader, members, status in more_sets
    ]
    b_rows.sort(key=lambda r: -r["objective"])
    stage(
        "event_search",
        "done",
        {
            "seconds": time.perf_counter() - t0,
            "exact_evals": b["stats"]["exact_evals"],
            "leaders_searched": b["stats"]["searched"],
        },
    )

    # C: the bound
    t0 = time.perf_counter()
    stage("bound", "active", {})
    best = b_rows[0] if not a_rows or b_rows[0]["objective"] >= a_rows[0]["objective"] else a_rows[0]
    s_max = max(best_score, best["score"])
    f_star = best["objective"]
    if objective == "event_points":
        # the base at E = 0 (solo: 120 + S/15000)
        threshold = 1000.0 * f_star / mar.event_objective(s_max, objective=objective, **room) - 1000.0
        values = [b_[0] for b_ in bonus]
        name = "e_min"
    else:
        threshold = 1000.0 * f_star / s_max - 1000.0 if s_max > 0 else -1.0
        values = [b_[1] for b_ in bonus]
        name = "p_min"
    # the pins hold in the bound as in the search: a set without a required card, or a
    # leader whose holomem is among the members under No leader overlap, is no answer
    # (otherwise such a set could be served #1 and marked "Checked")
    require = tuple((search_options or {}).get("require") or ())
    allowed = (search_options or {}).get("allowed")
    lpos = {id(l): k for k, l in enumerate(leaders)}
    if certify:
        above, overflow = sets_above(
            values, hol, threshold, use_max=objective == "event_song", limit=certify_limit
        )
        if require:
            above = [s for s in above if all(i in s for i in require)]
    else:
        above, overflow = [], False
    bound_rows = []
    cand_leaders = {r["leader"].id: r["leader"] for r in b_rows[:8]}
    cand_leaders.setdefault(best["leader"].id, best["leader"])
    if not overflow and above:
        topc = None
        for leader in cand_leaders.values():
            mine = (
                above
                if allowed is None or id(leader) not in lpos
                else [s for s in above if allowed(lpos[id(leader)], s)]
            )
            for start in range(0, len(mine), 20_000):
                chunk = mine[start : start + 20_000]
                for members, value in zip(chunk, wrapped(leader, chunk)):
                    if topc is None or value > topc[0]:
                        topc = (value, leader, members)
        if topc is not None:
            bound_rows.append(row(topc[1], topc[2], raw_score(topc[1], topc[2]), "bound"))
    certified = certify and not overflow
    bound = {
        "requested": certify,
        "objective": objective,
        name: threshold,
        "threshold": threshold,
        "f_star": f_star,
        "s_max": s_max,
        "sets_above": len(above) if certify and not overflow else None,
        "overflow": overflow,
        "certify_limit": certify_limit,
        "leaders_checked": sorted(cand_leaders) if not overflow and above else [],
        "improved": bool(bound_rows and bound_rows[0]["objective"] > f_star),
        "certified": certified,
        "assumptions": [
            f"S_max = {s_max:,.0f}, the best score the score search found, is the true best "
            "score on this song (a searched, not proven, maximum)",
            "the best team's leader is one of the leaders exact-scored above the bound "
            "(the event search's top leaders and the best team's own)",
        ],
        "seconds": time.perf_counter() - t0,
    }
    stage("bound", "done", {"sets_above": bound["sets_above"], "certified": certified})

    # merge: one row per (leader, members), best objective first
    merged: dict[tuple[str, tuple[int, ...]], dict] = {}
    for r in b_rows + bound_rows + a_rows[: level_2_rows(top)]:
        key = (r["leader"].id, r["members"])
        if key not in merged:
            merged[key] = r
    rows = sorted(merged.values(), key=lambda r: (-r["objective"], -r["score"]))
    return {
        "rows": rows,
        "best_score": best_score,
        "leader_best": leader_best,
        # the search's own teams, best first at its order: without the rows of the other sets
        "handed": [(leader.id, tuple(members)) for leader, members, _status in picked],
        # the raw score of every team scored, by leader id and members
        "scored": raw_cache,
        "bound": bound,
        "stats": {**({"score_search": a["stats"]} if a else {}), "event_search": b["stats"]},
    }


def point_options(
    bases: Sequence[int | None], seconds: int | float | None, solo: Sequence[int | None] | None = None
) -> list[dict]:
    """Whole points for each boost count, HoloPass off then on, in the served team order; with
    `solo` (Event Points in Multi Live: each row's solo Live base) those as `points_solo` too."""

    def of(bases_: Sequence[int | None], boosts: int, length: int | None, holopass: bool) -> list:
        return [
            mar.event_points(None, None, base=base, boosts=boosts, length_permil=length, holopass=holopass)
            if base is not None and length is not None
            else None
            for base in bases_
        ]

    options = []
    for boosts in range(1, 11):
        length = length_permil_estimate(seconds, boosts)
        for holopass in (False, True):
            options.append(
                {
                    "boosts": boosts,
                    "holopass": holopass,
                    "length_permil": length,
                    "points": of(bases, boosts, length, holopass),
                    **({"points_solo": of(solo, boosts, length, holopass)} if solo is not None else {}),
                }
            )
    return options


def event_points_for(body: Mapping) -> dict:
    """`POST /api/event/points {score, live_permil, boosts, length_permil, holopass,
    multi_score?}` -> `{event_points, event_points_base, multi}`: one team's Event Pt per
    Live, solo or -- with the room's MULTI SCORE the player types in -- multi
    (`marathon.event_points_base`, checked on 3 multi Lives). EventRequestError on a bad
    field."""
    if not isinstance(body, Mapping):
        raise EventRequestError("the body must be a JSON object")

    def whole(name, lo, hi=None, default=None):
        v = body.get(name, default)
        if isinstance(v, bool) or not isinstance(v, int) or v < lo or (hi is not None and v > hi):
            raise EventRequestError(
                f"'{name}' must be an integer >= {lo}"
                + (f" and <= {hi}" if hi is not None else "")
                + f", got {v!r}"
            )
        return v

    score = whole("score", 0)
    live = whole("live_permil", 0)
    boosts = whole("boosts", 1, 10, DEFAULT_BOOSTS)
    length = whole("length_permil", 1000)
    multi = body.get("multi_score")
    multi = None if multi in (None, "", 0) else whole("multi_score", 0)
    holopass = body.get("holopass", True)
    if not isinstance(holopass, bool):
        raise EventRequestError(f"'holopass' must be true or false, got {holopass!r}")
    # the room term's divisor follows the event's kind (`marathon.multi_divisor`): the event
    # the page shows, else the server's current one
    divisor = mar.multi_divisor(body.get("event") or _current_event_key())
    base = mar.event_points_base(score, live, multi, divisor)
    return {
        "event_points": mar.event_points(
            score,
            live,
            boosts=boosts,
            length_permil=length,
            holopass=holopass,
            multi_score=multi,
            divisor=divisor,
        ),
        "event_points_base": base,
        **(
            {"point_options": point_options([base], HIGHLIGHT_SECONDS)}
            if body.get("highlight") is True
            else {}
        ),
        "multi": multi is not None,
        "multi_divisor": divisor,
    }


def _current_event_key() -> str | None:
    """The chapter open now at the last refresh (`bundle_from_raw`'s choice), or None."""
    try:
        return load_event_bundle(paths.DUMPS / "marathon_bonus.json")[1].name
    except Exception:  # noqa: BLE001 - no event file: the relay default
        return None


def shown_points_base(r: Mapping, room: Mapping | None = None) -> int | None:
    """The whole Event Pt base a served row shows (`marathon.event_points_base`): a solo Live's
    on its score, or with `room` (Event Points in Multi Live) a Multi Live's in that room, on the
    row's own score and MULTI SCORE contribution (`row_split`) plus the other players'
    `room_rest`. None for a Multi Live row without its split."""
    e = r["live_permil"]
    if not room:
        return mar.event_points_base(round(r["score"]), e)
    if r.get("song_solo") is None or r.get("multi_score") is None:
        return None
    return mar.event_points_base(
        round(r["song_solo"]),
        e,
        round(r["multi_score"]) + round(room["room_rest"]),
        room["multi_divisor"],
    )


def order_by_shown_points(rows: list[dict], room: Mapping | None = None) -> None:
    """Event Points: `rows` (the served ones) in the order of the Event Pt they show, the
    continuous `objective` breaking ties. The search ranks on `objective`, a Multi Live row's
    figure comes from its split (`row_split`, another develop of the same board, each part
    rounded): the two can cross by a few points, and the list follows the figure it shows. The
    whole base orders every boost count and HoloPass setting alike (the points grow with it)."""
    rows.sort(
        key=lambda r: (
            -(b if (b := shown_points_base(r, room)) is not None else -1),
            -float(r["objective"]),
        )
    )


def order_by_shown_song_score(rows: list[dict], *, by_max: bool) -> None:
    """Event Song Score: `rows` (the served ones) in the order of the score they show, of their Max with
    `by_max`, the continuous `objective` breaking ties. The game rounds a Live's score before its bonus
    and the result up (`marathon.event_song_score`), so two teams within a point or two can cross."""

    def shown(r: Mapping) -> int:
        value = r.get("song_max") if by_max else r["score"]
        return -1 if value is None else mar.event_song_score(round(value), r["song_permil"])

    rows.sort(key=lambda r: (-shown(r), -float(r["objective"])))


def row_payload(
    rank: int,
    r: Mapping,
    *,
    reps: Sequence,
    bonus_of: Callable,
    card_state: Callable[[str], Mapping],
    boosts: int,
    length_permil: int | None,
    holopass: bool,
    room: Mapping | None = None,
) -> dict:
    """One ranked team, as the page reads it. `room` (Event Points in Multi Live): the row is
    ranked on `V = S + c F` (`marathon.event_objective`), and its Event Pt are a Multi Live's on
    the same terms (`shown_points_base`): its own score `S` and MULTI SCORE contribution
    (`song_solo`, `multi_score`, `row_split`) plus the other players' MULTI SCORE `room_rest`
    (0 unless the request names one: the player's own part). A solo Live's Event Pt on `S` come
    as `event_points_solo`; the page's Multi Live calculator reads a room the player types. A row
    without its split has no Event Pt."""

    def card(c, counts: bool) -> dict:
        live, song = bonus_of(c)
        return card_object(
            c.id, c, state=card_state(c.id), owned=True, live_permil=live, song_permil=song, counts=counts
        )

    raw = round(r["score"])
    e, p = r["live_permil"], r["song_permil"]
    # the score a solo Live's Event Pt are read on: the row's own, without the fever weight, in Multi Live
    own: int | None = raw if not room else None if r.get("song_solo") is None else round(r["song_solo"])
    base = shown_points_base(r, room)

    def points(b: int | None) -> int | None:
        if length_permil is None or b is None:
            return None
        return mar.event_points(
            None, None, base=b, boosts=boosts, length_permil=length_permil, holopass=holopass
        )

    out = {
        "rank": rank,
        "leader": card(r["leader"], False),
        "members": [card(reps[i], True) for i in r["members"]],
        "score": raw,
        "live_permil": e,
        "song_permil": p,
        "objective": r["objective"],
        "event_points_base": base,
        "event_points": points(base),
        **(
            {
                "event_points_solo_base": None if own is None else mar.event_points_base(own, e),
                "event_points_solo": None if own is None else points(mar.event_points_base(own, e)),
            }
            if room
            else {}
        ),
        "event_song_score": mar.event_song_score(raw, p),
        "source": r["source"],
        "status": r.get("status"),
        # the refinement level the row is served at: True (1), or 2 (the frequency counts too)
        # the refinement level, or one of `connect_exact.DEALT`
        "refined": r["refined"]
        if r.get("refined") == 2 or isinstance(r.get("refined"), str)
        else bool(r.get("refined")),
    }
    if "plan_optimal" in r:
        out["plan_optimal"] = r["plan_optimal"]
    if r.get("song_solo") is not None:
        # a Multi Live row's own score and MULTI SCORE contribution (`row_split`)
        out["song_est_solo"] = float(r["song_solo"])
        out["multi_score"] = float(r["multi_score"])
    if r.get("song_max") is not None:
        # the row's Max (`row_ceilings`) and its Event Song Score
        out["song_max"] = float(r["song_max"])
        out["event_song_score_max"] = mar.event_song_score(round(r["song_max"]), p)
    return out


def played_figure(payload: Mapping, row: Mapping, rank: str) -> int | None:
    """What the player gets from a served row, in the whole points the game counts: its Event
    Song Score (`rank` "max": of its Max; in Multi Live the MULTI SCORE contribution) or its Event
    Pt per Live -- in Multi Live, the Event Pt of a Live in the answer's room (`multi_points`).
    Two charts of a song are compared on it: the ranking's `objective` has no ceilings."""
    if payload.get("objective") != "event_points":
        return row.get("event_song_score_max" if rank == "max" else "event_song_score")
    room = payload.get("multi_points")
    if not room:
        points = row.get("event_points")
        return row.get("event_points_base") if points is None else points
    if row.get("song_est_solo") is None:
        return None
    base = mar.event_points_base(
        round(row["song_est_solo"]),
        row["live_permil"],
        round(row["multi_score"]) + room["others"],
        room["divisor"],
    )
    if payload.get("length_permil") is None:
        return base
    return mar.event_points(
        None,
        None,
        base=base,
        boosts=payload["boosts"],
        length_permil=payload["length_permil"],
        holopass=payload["holopass"],
    )


# rows that also get the run-score quantiles (p10/p50/p90)
QUANTILE_ROWS = 1
# rows re-developed inside the job (the rest on demand by the page)
DETAIL_ROWS = 3


def add_row_detail(
    row: dict,
    built: Mapping,
    leader: Card,
    members: Sequence,
    *,
    detail_fn: Callable | None = None,
    with_distribution: bool = False,
    refine: bool | int = False,
    whole_plan: Mapping | None = None,
    max_order: bool,
) -> None:
    """Fill a row with its slot order, deck power, ceiling, board state and Unit
    Score panel (`row_detail.leaf_detail`, the event leaf; with its activation nodes
    re-chosen when the row was `refine`d: True, or 2 with the frequency counts too;
    `max_order`, a row ranked by Max: at the slot order best for the Max). A failure
    leaves the row as it was and says why (`detail_error`). `whole_plan`: the row's plan within
    the materials, every board (`{chr: {nodes, slots}}`); when it states its Connect cards the
    bench's are the plan's own, card by card, as the Score search's detail shows them. The nodes it has
    off the team go with the row (`bench_nodes`)."""
    try:
        if detail_fn is None:
            import row_detail  # noqa: PLC0415

            from hbuilder.domain.team import Team  # noqa: PLC0415

            team = Team(leader=leader, members=tuple(members))
            got = row_detail.leaf_detail(
                built,
                team,
                refine=refine,
                want_distribution=with_distribution,
                max_order=max_order,
            )
            stated = getattr(built["ctx"], "board_state", None) or {}
            if whole_plan is not None and any(v.get("dealt") for v in stated.values()):
                bench = {c: v.get("slots") or {} for c, v in whole_plan.items()}
                got.update(row_detail.common_bench(built["ctx"], {"bench_slots": bench}, team))
            if whole_plan is not None:
                got["bench_nodes"] = row_detail.bench_nodes(whole_plan, team)
        else:
            got = detail_fn(leader, members)
    except Exception as exc:  # noqa: BLE001 — a detail is optional, the row is not
        row["detail_error"] = f"{type(exc).__name__}: {exc}"
        return
    panel = got.get("panel") or {}
    split = got.get("score_bonus") or {}
    row.update(
        {
            "member_order": got.get("member_order"),
            "deck_power": got.get("deck_power"),
            "song_max": got.get("song_max") if got.get("song_max") is not None else row.get("song_max"),
            "board_state": got.get("board_state"),
            "bench_slots": got.get("bench_slots"),
            # within the materials, the boards off the team too
            **({"bench_nodes": got["bench_nodes"]} if got.get("bench_nodes") is not None else {}),
            "unit_score": split.get("unit_score")
            if split.get("unit_score") is not None
            else panel.get("unit_score"),
            "overall_power": panel.get("overall_power"),
            "score_bonus": split or None,
            "detail_matches": (
                round(got["song_est"]) == row.get("score") if got.get("song_est") is not None else None
            ),
        }
    )
    if got.get("distribution"):
        # p10/p50/p90 / dist_mean / dist_verified of the exact run-score law (~0.5 s a row)
        import row_detail  # noqa: PLC0415

        row.update({k: v for k, v in row_detail.quantile_fields(got).items() if k != "song_max"})
    if row.get("event_song_score_max") is not None and row.get("song_max") is not None:
        # the detail's own Max (the same board): the Event Song Score follows it
        row["event_song_score_max"] = mar.event_song_score(round(row["song_max"]), row["song_permil"])


def row_ceilings(
    rows: Sequence[dict],
    reps: Sequence[Card],
    pool: Any,
    planned: Mapping[int, tuple] | None,
    *,
    max_order: bool,
) -> None:
    """Each row's `song_max`: the run score if every ACTIVE fires, at the slot order its
    expectation plays, on the board it is served on -- the activation refinement it was
    served at (`refined`), or its own plan within the materials (`planned[id(row)]`, the
    `(team board state, bench)` of a re-planned search; a row without one keeps none). One
    pass in the pool's workers (`RefinePool.batch_ceiling`, as the Score search's
    `ondemand.Engine._ceilings`), on the context's one chart. `max_order` (rows ranked by Max):
    at the slot order best for the Max, the row's `score` (its expectation) read at that order
    too (`RefinePool.batch_both`)."""
    from hbuilder.domain.team import Team  # noqa: PLC0415

    keys, teams, refine, boards = [], [], [], []
    for r in rows:
        board = None if planned is None else planned.get(id(r))
        if planned is not None and board is None:
            continue
        keys.append(r)
        teams.append(Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"])))
        refine.append(2 if r.get("refined") == 2 else 1 if r.get("refined") else 0)
        boards.append(board)
    search_steps.give_max(pool, keys, teams, (0,), refine, boards, by_max=max_order, name="score")


def rows_on_own_plan(rows: Sequence[dict], top: int, rank_max: bool, every: bool) -> Sequence[dict]:
    """The re-planned rows whose own plan is read to serve them (`_replan_rows`'s `plans`): the
    detail's rows; with a Max or a Multi Live split (`every`) the rows shown too; ranked by Max,
    every re-planned row: the Max order is not the expected one, so a row below the rows shown
    by its expectation can rank among them by its Max."""
    if rank_max:
        return rows
    return rows[: max(DETAIL_ROWS, top) if every else DETAIL_ROWS]


def rows_by_max(
    rows: Sequence[dict],
    reps: Sequence[Card],
    pool: Any,
    *,
    top: int,
    rank_max: bool,
    rerank: bool,
    planned: Mapping[int, tuple] | None,
    objective: str,
    room: Mapping | None = None,
) -> list[dict]:
    """The rows with their Max (`row_ceilings`): the rows shown, or ranked by Max (`rank_max`)
    every row, before the cut to the rows shown, so a shorter list is the first rows of a longer
    one. `rerank`: the rows the search did not rank by Max itself (re-planned within the
    materials) ranked by the event objective on their Max, a row without one after the rest
    and a tie in the order they came."""
    ceiled = rows if rank_max else rows[:top]
    row_ceilings([r for r in ceiled if r.get("song_max") is None], reps, pool, planned, max_order=rank_max)
    out = list(rows)
    if rerank:
        for r in out:
            if r.get("song_max") is not None:
                r["objective"] = mar.event_objective(
                    float(r["song_max"]),
                    objective=objective,
                    live_permil=r["live_permil"],
                    song_permil=r["song_permil"],
                    **(room or {}),
                )
        out.sort(key=lambda r: (r.get("song_max") is None, -float(r["objective"])))
    return out


def takes_screen(opts: Mapping, assumptions: Any, play: tuple) -> bool:
    """Whether a request takes its teams from the Score search's team screen (`_screened_rows`): Event
    Song Score of one song by Max, where the screen covers its boards and its play
    (`ondemand.screen_covers`: not the boards as they are, a Multi Live, nor resets capped or paid
    for). Everything else is `search_event`'s: also a request that
    names the whole team, which has nothing to choose, and a proof, which is of that search (within the
    materials there is none). The filters of leaders and cards are the screen's too."""
    import ondemand  # noqa: PLC0415

    replan = assumptions is not None and assumptions.replan
    return (
        opts["objective"] == "event_song"
        and opts.get("rank") == "max"
        and not is_highlight(opts["song"])
        and len(ondemand.parse_filters(opts.get("filters") or {}).require) < 5
        and (replan or not opts.get("certify"))
        and ondemand.screen_covers(opts.get("basis") or "account", assumptions, "max", play)
    )


def _screened_rows(
    screen: Any,
    song: str,
    chart: SongChart,
    filters: Any,
    bonus: Sequence[tuple[int, int]],
    cancel: threading.Event,
) -> list[dict] | None:
    """The teams of a one-song Event Song Score search by Max from the Score search's own team
    screen (`screen`, an `ondemand.TeamScreen`), the song bonus of the cards in their values, as
    `search_event`'s rows, best first; their `score` is the screen's, which only orders them. None
    where the screen does not answer (`TeamScreen.screen`): the search does."""
    import ondemand  # noqa: PLC0415

    reps = screen.reps
    try:
        found = screen.screen(
            {song: chart},
            filters,
            assumptions=screen.assumptions,
            objective="max",
            keep=ondemand.RANKING,
            cancel=cancel,
            bonus={c.id: song_permil / 1000 for c, (_live, song_permil) in zip(reps, bonus)},
        )
    except ondemand.Cancelled:
        raise EventCancelled() from None
    if found is None:
        return None
    at = {c.id: k for k, c in enumerate(reps)}
    rows = []
    for value, leader, cards in found[song]:
        members = tuple(sorted(at[c] for c in cards))
        live, song_bonus = _aggregate(bonus, members)
        rows.append(
            {
                "leader": reps[at[leader]],
                "members": members,
                "score": value / (1 + song_bonus / 1000),
                "live_permil": live,
                "song_permil": song_bonus,
                "objective": value,
                "source": "screen",
                "status": "searched",
            }
        )
    return rows


# --- the real account basis -------------------------------------------------------
def _goal(rows, reps, bonus, objective, pool, room=None) -> search_steps.Goal:
    """The steps after a search for the event: a team is its position in `rows`, and a score is worth its
    event objective."""
    from hbuilder.domain.team import Team  # noqa: PLC0415

    return search_steps.Goal(
        pool,
        lambda k: Team(leader=rows[k]["leader"], members=tuple(reps[i] for i in rows[k]["members"])),
        lambda score, k: _worth(rows[k], score, bonus, objective, room),
    )


def _ranking(rows) -> list[tuple]:
    return [(r["score"], k) for k, r in enumerate(rows)]


def _found_row(leader, members, score: float, bonus, objective, room, source: str) -> dict:
    """A team as a row of the search (`search_event`), whatever found it (`source`)."""
    live, song = _aggregate(bonus, members)
    row = {
        "leader": leader,
        "members": members,
        "score": score,
        "live_permil": live,
        "song_permil": song,
        "source": source,
        "status": "searched",
    }
    return {**row, "objective": _worth(row, score, bonus, objective, room)}


def _lens_rows(rows, extra, reps, bonus, objective, pool, room=None):
    """The rows to refine of a search that ranked by the count lens (`ondemand.ranks_by_lens`), each at
    its plain value, best first, its own and then those of `extra` that rank with them, and how many are
    its own (`search_steps.Goal.to_refine`)."""
    every = [*rows, *extra]
    goal = _goal(every, reps, bonus, objective, pool, room)
    ranking = _ranking(every)
    head, own = goal.to_refine(ranking[: len(rows)], ranking[len(rows) :], [0], len(rows))
    out = [{**every[k], "score": plain, "objective": goal.worth(plain, k)} for plain, k in head]
    return [
        r for part in (out[:own], out[own:]) for r in sorted(part, key=lambda r: -float(r["objective"]))
    ], own


def _rows_to_plan(rows, plain, reps, bonus, objective, pool, singers, room=None):
    """The rows of a search by the lens that get their boards planned (`search_steps.to_plan`): the best in its
    order and in that of their `plain` scores (by leader id and members), both once
    `search_steps.Goal.before_plans` re-ranks them."""
    goal = _goal(rows, reps, bonus, objective, pool, room)
    plainly = [(plain[r["leader"].id, r["members"]], k) for k, r in enumerate(rows)]
    plainly.sort(key=lambda r: (-goal.worth(*r), r[1]))
    rankings = goal.before_plans(_ranking(rows), plainly, chart_indices=[0])
    picked = search_steps.to_plan(*rankings, sings=lambda r: _chr_of(rows[r[1]]["leader"].id) in singers)
    return [rows[k] for _v, k in picked]


def _beside(screen, chart, near, filters, bonus, objective, cancel, *, by_max: bool, room=None) -> list[dict]:
    """The rows a search of one song may have passed over (`ondemand.TeamScreen.beside`), best first by what
    their cheap value is worth for the event. `near`: its best rows. `screen`: the account's, whose cards are
    the search's own."""
    import ondemand  # noqa: PLC0415

    reps = screen.reps
    at = {c.id: k for k, c in enumerate(reps)}
    live, song = zip(*bonus) if bonus else ((), ())
    try:
        found = screen.beside(
            chart,
            [(r["leader"].id, tuple(reps[i].id for i in r["members"])) for r in near],
            filters,
            by_max=by_max,
            cancel=cancel,
            bonus={c.id: b / 1000 for c, b in zip(reps, song)} if objective == "event_song" else None,
            points=(POINTS_PLUS, [b / 1000 for b in live]) if objective == "event_points" else None,
        )
    except ondemand.Cancelled:
        return []  # the plans end with it, and their caller says so
    rows = [
        _found_row(
            reps[at[leader]], tuple(sorted(at[c] for c in cards)), value, bonus, objective, room, "screen"
        )
        for value, leader, cards in found
    ]
    return sorted(rows, key=lambda r: -float(r["objective"]))


def _max_rows(
    rows: list,
    reps: Sequence,
    leaders: Sequence,
    bonus: Sequence[tuple[int, int]],
    objective: str,
    pool: Any,
    score: Callable,
    head: int,
    room: Mapping | None = None,
    *,
    plain_only: bool = False,
    boards: dict | None = None,
    extra: Sequence[tuple[int, tuple[int, ...]]] = (),
    climb: bool = False,
    require: Sequence[int] = (),
    allowed: Callable[[int, tuple[int, ...]], bool] | None = None,
    scored: Mapping[tuple[str, tuple[int, ...]], float] | None = None,
) -> list:
    """The rows of a search of one song by Max (`row["score"]` its Max on the plain develop), each on its
    board with the highest Max (`search_steps.Goal.by_max`, its best `head` rows and any below, a singer's):
    its `song_max` that Max, its `score` the expectation on that board, both at the slot order best for the
    Max, ranked by the event objective on the Max. `plain_only`: the plain develop alone, for boards as they
    are or a certified answer. `extra`: the teams served before (`search_steps.SERVED`), and `climb`: with those a
    climb from the best rows finds, on the search's value, the event objective on `score(leader, sets)`, the
    raw plain Max; `scored`: what the search already scored so (`search_event`), by leader id and members.
    `boards` receives the refined boards (`_refined_rows`)."""
    import ondemand  # noqa: PLC0415
    import two_stage  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415

    position = {c.id: k for k, c in enumerate(leaders)}
    own = {(position[r["leader"].id], tuple(r["members"])): r for r in rows}
    ranking = [(float(r["objective"]), *team) for team, r in own.items()]
    ranking.sort(key=lambda r: -r[0])
    valued = two_stage.objective_scorer(score, bonus, objective, room)

    known = scored or {}

    def valued_pairs(pairs):
        keys = [(leaders[li].id, s) for li, s in pairs]
        fresh = by_leader([p for p, key in zip(pairs, keys) if key not in known])
        return [goal.worth(known[key], *p) if key in known else fresh[p] for p, key in zip(pairs, keys)]

    def by_leader(pairs):
        sets_of: dict[int, list[tuple[int, ...]]] = {}
        for li, s in pairs:
            sets_of.setdefault(li, []).append(s)
        groups = [(leaders[li], sets) for li, sets in sets_of.items()]
        # every leader's in one batch for the workers
        many = getattr(valued, "many", None) or (lambda groups: [valued(*group) for group in groups])
        return {
            (li, s): float(v)
            for (li, sets), got in zip(sets_of.items(), many(groups))
            for s, v in zip(sets, got)
        }

    def developed(teams):
        per: Sequence
        if plain_only:
            per = [(pair,) for pair in pool.batch_score_and_ceiling(teams, [0], False, max_order=True)]
        elif boards is None:
            per = pool.batch_board_levels(teams, 0, max_order=True)
        else:
            stated = pool.batch_board_levels(teams, 0, max_order=True, stated=True)
            for t, levels in zip(teams, stated):
                ids = t.leader.id, tuple(m.id for m in t.members)
                boards.update(((*ids, level), board) for level, (_pair, board) in enumerate(levels) if level)
            per = [tuple(level[0] for level in levels) for levels in stated]
        return search_steps.best_boards(per, by_max=True)

    score_pairs = ondemand.memoised(valued_pairs, {})
    goal = search_steps.Goal(
        pool,
        lambda li, s: Team(leader=leaders[li], members=tuple(reps[i] for i in s)),
        lambda value, _li, s: _worth({"members": s}, value, bonus, objective, room),
    )
    out = []
    for (li, s), (level, e, c), source in goal.by_max(
        ranking,
        developed,
        score_pairs,
        head=head,
        also=[tuple(team) for _v, *team in ranking[head:]],
        extra=extra,
        find=(
            lambda pairs, low: search_steps.climbed(reps, leaders, score_pairs, pairs, require, allowed, low)
        )
        if climb
        else None,
    ):
        row = own.get((li, s)) or _found_row(leaders[li], s, float(e), bonus, objective, room, source)
        figures = {"score": float(e), "song_max": float(c), "refined": level}
        out.append({**row, **figures, "objective": goal.worth(float(c), li, s)})
    return out


def _deal_rows(
    rows: list,
    reps: Sequence,
    bonus: Sequence[tuple[int, int]],
    objective: str,
    pool: Any,
    n: int,
    room: Mapping | None = None,
    *,
    rank_max: bool,
    with_max: bool,
    boards: Mapping | None = None,
    cancel: Any = None,
) -> tuple[list, dict[int, tuple]]:
    """The best `n` rows of a search of one song on the Connect cards their own score chooses for the
    boards each is served on (`connect_exact.deal_rows`), as the Score search's
    (`ondemand.Engine._deal_served`), re-ranked by the event objective; a row they give nothing keeps
    its own. `rank_max`: by the Max, at the slot order best for it. `with_max`: their Max too. `boards`: the
    refined ones a search has already (`_refined_rows`), not developed again. Also `{id(row): (team board
    state, bench, every board)}` of the rows they serve, in the shape of a plan within the materials."""
    import connect_exact  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import BOTH_MAX  # noqa: PLC0415

    aim = obj.received(obj.CONNECT, obj.Objective.MAX if rank_max else obj.Objective.EXPECTED)
    head = rows[:n]
    levels = [2 if r.get("refined") == 2 else bool(r.get("refined")) for r in head]
    asked = [
        (r["leader"].id, tuple(reps[i].id for i in r["members"]), level) for r, level in zip(head, levels)
    ]
    found = connect_exact.deal_rows(
        pool,
        [(*key, (boards or {}).get(key)) for key in asked],
        0,
        aim,
        BOTH_MAX if rank_max else "both",
        cancel,
    )
    out, plans = [], {}
    for r, level, got in zip(head, levels, found):
        board = level, r["score"], r.get("song_max")
        better = search_steps.dealt(board, got and got[0], by_max=rank_max)
        if better is not None:
            refined, e, c = better
            r = {
                **r,
                "score": e,
                **({"song_max": c} if with_max or rank_max else {}),
                "refined": refined,
                "objective": _worth(r, c if rank_max else e, bonus, objective, room),
            }
            plans[id(r)] = got[1]
        out.append(r)
    out.sort(key=lambda r: -float(r["objective"]))
    return out + list(rows[n:]), plans


def _refined_rows(
    rows: list,
    reps,
    bonus,
    objective,
    pool,
    n: int,
    room,
    shown: int,
    with_max: bool,
    boards: dict | None,
    own: int | None = None,
) -> list:
    """The best `n` rows of a search of one song by the expected score, each on the best of its boards
    (`search_steps.Goal.refined`, the best `shown` rows drawn from those with the frequency counts chosen too),
    re-ranked by the event objective. `own`: the rows from there on are teams served before, beside the
    search's. A refined row is marked `refined`, its level, so its detail is computed on the same leaf.
    `with_max`: with its Max, from the same develop. `boards` receives the refined boards by leader id, member
    ids and level, for the deal of the rows shown (`_deal_rows`)."""

    def develop(teams, level):
        if boards is None:
            return pool.batch_score_and_ceiling(teams, [0], level)
        got = pool.batch_stated(teams, 0, level)
        boards.update(
            ((t.leader.id, tuple(m.id for m in t.members), level), board)
            for t, (_pair, board) in zip(teams, got)
        )
        return [pair for pair, _board in got]

    goal = _goal(rows, reps, bonus, objective, pool, room)
    out = [
        {
            **rows[k],
            "score": value,
            "refined": 2 if level == 2 else True,
            "objective": goal.worth(value, k),
            **({"song_max": top} if with_max else {}),
        }
        if level
        else rows[k]
        for k, (level, value, top) in enumerate(goal.refined(_ranking(rows[:n]), develop, shown, own))
    ]
    out.sort(key=lambda r: -float(r["objective"]))
    return out + list(rows[n:])


def _refine_rows(rows, reps, bonus, objective, pool, n, room=None, own_charts=None, other_at=None):
    """The best `n` rows of a Highlight pool re-scored with the activation nodes chosen jointly for its
    songs (`refine_activation`), each keeping the better of its two scores, and re-ranked by the event
    objective. A refined row is marked `refined` so its detail is computed on the same leaf.
    `own_charts`: a pool whose rows each play their own charts (`played`, `play_pool`), the songs of
    `other_at` (song -> its other charts) worth playing at any: `_refine_choice`."""
    from hbuilder.domain.team import Team  # noqa: PLC0415

    head = rows[:n]
    teams = [Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"])) for r in head]

    def better(r, value):
        """`r` served at `value` on its refined board, when that is higher."""
        if float(value) <= float(r["score"]):
            return r
        worth = _worth(r, float(value), bonus, objective, room)
        return {**r, "score": float(value), "refined": True, "objective": worth}

    if own_charts is None:
        out = [better(r, v) for r, v in zip(head, pool.batch_score(teams, refine_activation=True))]
    else:
        out = list(head)
        for k, tried in enumerate(_refine_choice(head, teams, pool, tuple(own_charts), other_at or {})):
            # the first sets tried first: a later one is kept only when it is worth more
            for on, (value, both, _top) in tried.items():
                row = better(out[k], value)
                if row is not out[k]:
                    out[k] = {**row, "played": on, "pool_both": both}
    out.sort(key=lambda r: -float(r["objective"]))
    return out + list(rows[n:])


def _refine_choice(head, teams, pool, own_charts, other_at, *, by_max=False, level=1) -> list[dict]:
    """For each of a pool's `head` rows (each played at its `played` charts, `play_pool`), the chart
    sets tried with the activation nodes refined on them: `{played charts: (the draw's mean there,
    pool_both, the mean of the other figure)}`, in the order tried, the row's `played` and the songs'
    own charts (`own_charts`) first. A set's boards are refined on it alone, and each song of
    `other_at` (song -> its other charts) is scored at all its charts on its board, so the song is
    played at the one worth most there (`chart_check.best_charts`, a tie keeping its own); its pair in the
    set's `pool_both` is of the charts the set plays, not of that choice. When that choice is another
    set, the boards are refined on it in turn, until a set is chosen on its own boards or was tried
    already, for at most REFINE_CHOICE_ROUNDS rounds: a refinement is not monotone, so the row keeps
    the set of the highest mean
    (`_refine_rows`). The figure is the expectation (the other one its Max at that order); `by_max`:
    the Max at the slot order best for it, on boards refined for it (the other one the expectation at
    that order). `level`: the refinement (`refine_level`; 0 the plain develop)."""
    import chart_check  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import chart_mean, draw_weights  # noqa: PLC0415

    def scored(on):
        """`on` (one chart a song) and the charts left of each song of `other_at`."""
        return (*on, *sorted(c for k, js in other_at.items() for c in (k, *js) if c != on[k]))

    tried: list[dict] = [{} for _ in head]
    pending = list(
        dict.fromkeys((k, on) for k, r in enumerate(head) for on in (tuple(r["played"]), own_charts))
    )
    for _round in range(REFINE_CHOICE_ROUNDS):
        pending = [(k, on) for k, on in pending if on not in tried[k]]
        if not pending:
            break
        got = pool.batch_both_per_chart(
            [teams[k] for k, _on in pending],
            [scored(on) for _k, on in pending],
            [on for _k, on in pending],
            [level] * len(pending),
            max_order=by_max,
        )
        chosen = []
        for (k, on), pairs in zip(pending, got):
            value = {i: (top if by_max else e) for i, (e, top) in zip(scored(on), pairs)}
            other = {i: (e if by_max else top) for i, (e, top) in zip(scored(on), pairs)}
            weights = draw_weights(pool.ctx, on)
            mean = chart_mean([value[i] for i in on], weights)
            tried[k][on] = (
                mean,
                chart_check.own_and_other(other_at, value, on),
                chart_mean([other[i] for i in on], weights),
            )
            chosen.append((k, chart_check.best_charts(len(own_charts), other_at, value)))
        pending = list(dict.fromkeys(chosen))
    return tried


def _max_pool_rows(rows, bonus, objective, pool, teams, levels, room=None, own_charts=None, other_at=None):
    """The rows of a Highlight search by Max (`row["score"]` the Max mean the search ranked by), each
    on the board with the highest Max mean among the plain develop and its activation refinement for
    the Max on the pool (`levels`: (False,) for boards as they are), each song at its chart with the
    higher Max there when it has two (`own_charts`/`other_at`, `_refine_choice`): its `song_max` that
    mean, its `score` the expectation on the same boards at the same slot orders, ranked by the event
    objective on the Max. A tie keeps the plain develop and the charts tried first. `teams[k]` is
    `rows[k]`'s team."""
    out = []
    if own_charts is None:
        every = tuple(range(len(pool.ctx.charts)))
        per = [
            pool.batch_both(
                teams, [every] * len(teams), [level] * len(teams), [None] * len(teams), max_order=True
            )
            for level in levels
        ]
        best = [
            max(
                (
                    (level, e, top, r.get("played"), r.get("pool_both"))
                    for level, (e, top) in zip(levels, pairs)
                ),
                key=lambda t: t[2],
            )
            for r, *pairs in zip(rows, *per)
        ]
    else:
        best = [None] * len(rows)
        for level in levels:
            tried = _refine_choice(
                rows, teams, pool, tuple(own_charts), other_at or {}, by_max=True, level=level
            )
            for k, sets in enumerate(tried):
                for on, (top, both, e) in sets.items():
                    if best[k] is None or top > best[k][2]:
                        best[k] = (level, e, top, on, both)
    for r, (level, e, top, played, both) in zip(rows, best):
        out.append(
            {
                **r,
                "score": float(e),
                "song_max": float(top),
                "refined": level,
                **({"played": played, "pool_both": both} if played is not None else {}),
                "objective": _worth(r, float(top), bonus, objective, room),
            }
        )
    out.sort(key=lambda r: -float(r["objective"]))
    return out


def _replan_rows(
    cands,
    reps,
    bonus,
    objective,
    song,
    assumptions,
    pool,
    check,
    progress=None,
    singers=frozenset(),
    cancel=None,
    difficulty="EXPERT",
    room=None,
    *,
    plan_objective,
    plans: dict | None = None,
    beside: Callable[[], Sequence[dict]] | None = None,
    screened: bool = False,
):
    """The rows `cands` re-planned exactly under `assumptions`
    (`search_steps.Goal.plans` in the pool's workers: a set `cancel` stops the plans), re-scored on that
    board and re-sorted by the objective.
    Returns `(rows, [why a row could not be planned])`; a row that cannot be planned is dropped
    (the account cannot reach its board).

    `plan_objective` (`hbuilder.solver.objective`, required): what every plan is bought, dealt
    and judged for -- "max" for Event Song Score ranked by Max, then each row's `song_max` is
    the Max its plan was judged by and its `score` the expectation on that plan, both at the
    slot order best for the Max; "expected" otherwise (Event Points rank the expectation of the
    event leaf's value). `plans` receives each row's plan as it was served, `(team board state,
    bench, whole plan)`, under `id(row)`: its detail opens on that very plan. `beside`: the rows that
    more teams to plan are chosen from (`search_steps.Beside`), best first by their `objective`;
    `screened`: they and `cands` are the team screen's."""
    import materials_plan  # noqa: PLC0415
    import ondemand as _od  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415

    plan_objective = obj.received(obj.CANDIDATES, plan_objective)

    opts = materials_plan.judged_opts(
        assumptions.plan_opts(plan_objective), assumptions, difficulty, pool.ctx
    )
    rows, ranking = list(cands), _ranking(cands)
    goal = _goal(rows, reps, bonus, objective, pool, room)

    def named() -> list[tuple]:
        """`beside`'s teams as the goal names them: their place in `rows`, which the new ones join."""
        at = {(r["leader"].id, r["members"]): k for k, r in enumerate(rows)}
        found = []
        for r in beside() if beside is not None else ():
            k = at.setdefault((r["leader"].id, r["members"]), len(rows))
            if k == len(rows):
                rows.append(r)
            found.append((float(r["objective"]), k))
        return found

    more = None if beside is None else search_steps.Beside(named, screened=screened)
    funnel = goal.plans(ranking, song, None, opts, singers, progress=progress, beside=more)
    if progress is not None:
        progress(0, len(cands))
    materials_plan.run_funnels(pool, [funnel], cancel)
    check()  # a cancel returns early: raise it here
    served = {ranking[at][1]: (out[1], out[4]) for at, out in sorted(funnel.got.items())}
    failed = [f"{rows[ranking[at][1]]['leader'].member}: {reason}" for at, reason in funnel.failed]
    # planned for the Max, a row's plan value is its Max: its expectation is read off the same
    # board at the same slot order
    name = "song_max" if plan_objective.by_max else "score"
    figures: list[dict] = [{} for _k in served]
    if plan_objective.by_max:
        search_steps.give_max(
            pool,
            figures,
            [goal.team_of(k) for k in served],
            (0,),
            [0] * len(served),
            [held[1][:2] for _value, held in served.values()],
            by_max=True,
            name="score",
        )
    # ranked by the event objective on each plan's figure for `plan_objective`
    obj.received(obj.RANK, plan_objective)
    out = []
    for (k, (value, held)), at in zip(served.items(), figures):
        live, bonus_ = _aggregate(bonus, rows[k]["members"])
        row = {**rows[k], **at, name: float(value), "live_permil": live, "song_permil": bonus_}
        # plan_optimal False: a solve of the row's plan stopped on the solver's node limit
        row.update(source="replanned", plan_optimal=held[2] is False, objective=goal.worth(float(value), k))
        out.append(row)
        if plans is not None:
            plans[id(row)] = held[1]
    out.sort(key=lambda r: -r["objective"])
    if not out:
        raise _od.Unplanned("no team could be planned under these board options: " + "; ".join(failed[:3]))
    return out, failed


def _cut(rows, singers, cut=plan_cut.SEARCHED) -> list[dict]:
    """The rows (best first) that get their boards planned: the best, and those led by one of `singers`."""
    return [rows[k] for k in cut.pick(rows, sings=lambda r: _chr_of(r["leader"].id) in singers)]


def _pool_plan_opts(assumptions, plan_objective, cfg) -> dict | None:
    """A pool plan's options (`pool_board.plan_pool`) under `assumptions`, scored with `cfg`; None: the
    leaf's own boards."""
    import materials_plan  # noqa: PLC0415

    if assumptions is None or not assumptions.replan:
        return None
    return materials_plan.first_opts(
        materials_plan.power_up_opts(assumptions.plan_opts(plan_objective), cfg.member_power_up)
    )


def _pool_item(k, row, reps, opts, songs, other_at, common_order, plan_objective) -> tuple:
    """`pool_board.plan_pool`'s item of `row`, on the charts it plays (`play_charts`; else `songs`)."""
    return (
        k,
        row["leader"].id,
        tuple(reps[i].id for i in row["members"]),
        opts,
        row.get("played") or songs,
        tuple((k, tuple(js)) for k, js in sorted(other_at.items())),
        common_order,
        plan_objective,
    )


def _worth(row, value, bonus, objective, room) -> float:
    """The event objective of `row` at the score `value`."""
    e, p = _aggregate(bonus, row["members"])
    return mar.event_objective(value, objective=objective, live_permil=e, song_permil=p, **(room or {}))


def _pool_row(row, settled, setup, bonus, objective, pool, room, opts, by_max=False) -> dict:
    """`row` on its setup for the whole pool (`pool_board.plan_pool`'s `settled` and `setup`)."""
    e, p = _aggregate(bonus, row["members"])
    # the expectation at the row's order and charts (by Max: read there, `settled.mean` the Max)
    expected = settled.expected if by_max else settled.mean
    out = dict(
        row,
        score=expected,
        played=settled.played,
        pool_both={k: (own, other) for k, own, other in settled.both},
        member_order=list(settled.order),
        common_board=setup,
        live_permil=e,
        song_permil=p,
        source="replanned" if opts is not None else row["source"],
        refined=False,
        objective=mar.event_objective(
            settled.mean, objective=objective, live_permil=e, song_permil=p, **(room or {})
        ),
    )
    if by_max:
        out["song_max"] = settled.mean
    if "plan_optimal" in setup:
        out["plan_optimal"] = setup["plan_optimal"]
    if settled.solo is not None:
        # in Multi Live, as `row_split` gives them: the score without the fever weight, the MULTI
        # SCORE contribution and the Max, at the row's one order
        weight = pool.ctx.cfg.fever_weight
        out["song_solo"], out["song_max"] = settled.solo, settled.top
        out["multi_score"] = settled.solo + FEVER_BONUS_COEFFICIENT * (expected - settled.solo) / weight
    return out


def _on_the_pool(items, row_of, bonus, objective, pool, check, cancel, room, opts, by_max, progress, **picks):
    """The rows of `items` (`_pool_item`), each on ONE setup for the whole pool (`pool_board.plan_pool`), those
    shown on their second plan (`materials_plan.Funnel`; `picks`: its `follow` and `to_come`), ranked by the
    event objective: `(rows, [why a team could not be planned])`. `row_of(index)`: the row of an item."""
    import materials_plan  # noqa: PLC0415
    import pool_board  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415

    def rank(k, value):
        return -_worth(row_of(k), value, bonus, objective, room), k

    funnel = materials_plan.Funnel(
        items,
        task=pool_board.plan_pool,
        second=plan_cut.SECOND,
        rank=rank,
        on_plan=lambda _answer: check(),
        progress=progress,
        **picks,
    )
    materials_plan.run_funnels(pool, [funnel], cancel)
    check()  # a cancel returns early: raise it here
    failed = [f"{row_of(k)['leader'].member}: {why}" for k, why in funnel.failed]
    got = funnel.got
    if not got:
        raise KeyError("no team could be planned under these board options: " + "; ".join(failed[:3]))
    obj.received(obj.RANK, "max" if by_max else "expected")
    return [
        _pool_row(row_of(k), got[k][4], got[k][2], bonus, objective, pool, room, opts, by_max)
        for k in sorted(got, key=lambda k: rank(k, got[k][1]))
    ], failed


def _plan_pool_rows(
    rows,
    reps,
    bonus,
    objective,
    assumptions,
    pool,
    check,
    songs,
    other_at,
    *,
    progress,
    singers,
    cancel,
    room,
    cut=plan_cut.SEARCHED,
    common_order=False,
    by_max=False,
):
    """The candidate rows of a Highlight search, each on ONE setup for
    the whole pool (`pool_board.plan_pool`: boards, Connect cards and slot order, with each song at the
    chart worth more to the team there), ranked by the event objective on it. Returns `(rows, [why a row
    could not be planned])`, as `_replan_rows`. `songs`: the pool's own charts in its context; `other_at`:
    the other charts of those worth scoring on several (`play_pool`). `by_max` (rows ranked by Max): every
    setup made for the Max, each row ranked by its Max (`song_max`), its `score` the expectation at the
    same order and charts."""
    import chart_check  # noqa: PLC0415
    import materials_plan  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415

    cands = _cut(rows, singers, cut)
    objective_for_plan = obj.received(obj.CANDIDATES, "max" if by_max else "expected")
    opts = _pool_plan_opts(assumptions, objective_for_plan, pool.ctx.cfg)
    if opts is not None and common_order:
        eligible = [pool.ctx.charts[i] for i in (*songs, *chart_check.others_of(other_at))]
        opts = materials_plan.judged_opts(
            opts,
            assumptions,
            "highlight",
            pool.ctx,
            charts=[f"{c.music_id}/{c.difficulty}" for c in eligible],
            common_order=True,
        )
    items = [
        _pool_item(k, r, reps, opts, songs, other_at, common_order, objective_for_plan)
        for k, r in enumerate(cands)
    ]
    progress(0, len(items))
    return _on_the_pool(
        items, cands.__getitem__, bonus, objective, pool, check, cancel, room, opts, by_max, progress
    )


def _own_first(rows, handed) -> list[dict]:
    """`rows` with the search's own (`handed`, their keys) before the other sets' rows. Those are worth no
    more, so only ties move: the first rows say which charts every team is scored at (`play_pool`)."""
    own = set(handed)
    return sorted(rows, key=lambda r: (r["leader"].id, r["members"]) not in own)


def _plain_picks(rows, handed, singing, singers, head) -> list[dict]:
    """The rows of a Highlight search that `_plan_pool_rows` plans when no other sets' rows are among them.
    `handed` holds the keys (leader id, members) of the search's own teams in the order it cuts them: the
    best `head` and the best of the leaders `singing` below. `rows` are in the order they are picked in,
    which can part from that one between teams worth the same."""
    sing = {c.id for c in singing}
    kept = {handed[k] for k in plan_cut.SEARCH_HEAD.rows(head).pick(handed, sings=lambda key: key[0] in sing)}
    return _cut([r for r in rows if (r["leader"].id, r["members"]) in kept], singers)


def _plan_pool_sets(
    rows,
    reps,
    leaders,
    bonus,
    objective,
    assumptions,
    pool,
    check,
    songs,
    other_at,
    quick_rows,
    *,
    searched,
    leader_best,
    allowed,
    progress,
    singers,
    cancel,
    room,
    held=(),
):
    """The rows of a Highlight search by Event Points whose boards are planned for the account
    (`Assumptions.replan`), each on ONE setup for the
    whole pool as `_plan_pool_rows` serves it, the teams planned picked by their set of members
    (`set_lift`): some of `rows` (quick values, best first) and teams the search did not hand on, the
    sets that could reach the rows shown under every leader of `leaders` that `allowed(leader index, set)`
    takes (None: every one). `quick_rows(rows)` gives those their quick value on the pool, the one `rows`
    have. `searched` holds the value the search gave each of `rows` (by leader id and members) and
    `leader_best` the best it gave each leader (by id) on any set: a leader is worth no more on another,
    so one who could not reach the rows shown with it is not scored.
    `held`: some of `rows` that are all planned, the few more picked among `rows` as their answers come
    (where a plan is slow: more plans cost more than they find).
    Returns `(rows, [why a team could not be planned])`; the same rows in the same order whichever plan
    ends first and on any number of worker processes."""
    import set_lift  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415

    plan_objective = obj.received(obj.CANDIDATES, "expected")
    opts = _pool_plan_opts(assumptions, plan_objective, pool.ctx.cfg)
    position = {c.id: k for k, c in enumerate(leaders)}
    row_of = {}
    for r in sorted(rows, key=lambda r: -float(r["objective"])):
        row_of.setdefault((position[r["leader"].id], tuple(r["members"])), r)

    def other_leaders():
        """The teams of the sets still open under the leaders no row has them with, and their quick values."""
        at_most = {}
        for members, (head, _members) in picks.open_sets().items():
            # the search's values are on its sample of the pool: the set's best row says what they are on
            # it all
            whole = picks.quick[head, members] / searched[leaders[head].id, members]
            for k, leader in enumerate(leaders):
                if (k, members) not in row_of and (allowed is None or allowed(k, members)):
                    at_most[k, members] = whole * leader_best.get(leader.id, math.inf)
        more = [
            {
                "leader": leaders[k],
                "members": members,
                "score": 0.0,
                "live_permil": e,
                "song_permil": p,
                "objective": 0.0,
                "source": "event_search",
                "status": "searched",
            }
            for k, members in picks.within_reach(at_most)
            for e, p in [_aggregate(bonus, members)]
        ]
        if more:
            quick_rows(more)
        check()
        by_pair = {(position[r["leader"].id], r["members"]): r for r in more}
        row_of.update(by_pair)
        return {pair: float(r["objective"]) for pair, r in by_pair.items()}

    picks = set_lift.SetLift(
        {pair: float(r["objective"]) for pair, r in row_of.items()},
        {k for k, c in enumerate(leaders) if _chr_of(c.id) in singers},
        [(position[r["leader"].id], tuple(r["members"])) for r in held],
        None if held else other_leaders,
    )

    def items(pairs):
        first = len(picks.picks) - len(pairs)
        return [
            _pool_item(first + k, row_of[pair], reps, opts, songs, other_at, False, plan_objective)
            for k, pair in enumerate(pairs)
        ]

    def row_at(k):
        return row_of[picks.picks[k]]

    def answered(result):
        # the picks are learnt from the first plans alone, whatever a row's second one is worth
        k, value, *_rest = result
        worth = None if value is None else _worth(row_at(k), value, bonus, objective, room)
        return items(picks.answer(k, worth))

    progress(0, picks.most)
    return _on_the_pool(
        items(picks.first()),
        row_at,
        bonus,
        objective,
        pool,
        check,
        cancel,
        room,
        opts,
        False,
        progress,
        follow=answered,
        to_come=lambda: picks.most - len(picks.picks),
    )


def _chart_song(song: str, difficulty: str) -> str:
    """`materials_plan.chart_song` (imported when used: it is the server side's)."""
    import materials_plan  # noqa: PLC0415

    return materials_plan.chart_song(song, difficulty) or song


def detail_inputs(built: Mapping, planned: tuple | None) -> Mapping:
    """The leaf inputs a row's detail is read on: `built`, or for a row re-planned within the
    materials `built` on the row's own plan (`(team board state, bench)`), as the Score search's
    detail does. The plan is scored as the row was (`parallel_refine.plan_context`): the Connect
    cards it states stay where it states them, and only a plan that states none is dealt here.
    The sockets `built` pins (`row_detail.with_pins`) stay pinned on the row's plan."""
    if planned is None:
        return built
    from hbuilder.solver.parallel_refine import plan_context  # noqa: PLC0415

    return dict(built, ctx=plan_context(built["ctx"], planned[0], planned[1]))


class _AtBloom(dict):
    """A `blooms` mapping that reads every card at one bloom (the maxed basis)."""

    def __init__(self, bloom: int) -> None:
        super().__init__()
        self.bloom = bloom

    def get(self, _key, _default=None):
        return self.bloom


def run_account_search(
    opts: Mapping,
    *,
    emit: Callable[[dict], None],
    cancel: threading.Event,
    event: mar.MarathonEvent,
    collection: Mapping[str, Mapping],
    song_info: Mapping,
    workers: int | None = None,
    detail_rows: int = DETAIL_ROWS,
) -> dict:
    """The job body: the answer of `_account_search`, by its own search when none of the teams the team
    screen proposed can be planned. The first try has let its workers go by then."""
    import ondemand  # noqa: PLC0415

    search = partial(
        _account_search,
        opts,
        emit=emit,
        cancel=cancel,
        event=event,
        collection=collection,
        song_info=song_info,
        workers=workers,
        detail_rows=detail_rows,
    )
    try:
        return search(screened=True)
    except ondemand.Unplanned:
        pass
    return search(screened=False)


def _account_search(
    opts: Mapping,
    *,
    emit: Callable[[dict], None],
    cancel: threading.Event,
    event: mar.MarathonEvent,
    collection: Mapping[str, Mapping],
    song_info: Mapping,
    workers: int | None,
    detail_rows: int,
    screened: bool,
) -> dict:
    """Build the account basis for the song, run `search_event` on a
    RefinePool, and return the result payload, its first `detail_rows` rows with their detail.
    One song's Event Song Score by Max takes its teams from the Score search's team screen where it
    covers the request (`_screened_rows`; `screened` False: never), and no search of its own.
    Raises EventCancelled on cancel, and `ondemand.Unplanned` when none of the screen's teams has a plan."""
    import leaf_inputs  # noqa: PLC0415
    import two_stage  # noqa: PLC0415

    from hbuilder.solver import members_first as mf  # noqa: PLC0415

    song, difficulty, objective = opts["song"], opts["difficulty"], opts["objective"]
    highlight = is_highlight(song)
    pool_ids: list[str] = []
    pool_skipped: list[str] = []
    # the chapter's event songs, which the Highlight draw favours (`highlight_weights`)
    event_songs = [str(m) for m in song_info.get("event_songs") or ()]
    # Highlight under a level cap: the hardest level the player clears (`ChartLibrary.up_to`)
    max_level = opts.get("max_level") if highlight else None
    if highlight:
        # the pool of the chapter's holomems (`highlight_pool`); `song_info` carries the
        # music rows and the charts on disk at this difficulty (the server's reads)
        pool_ids, pool_skipped = highlight_pool(
            event_holomems(event), song_info.get("music_rows") or (), song_info.get("charted")
        )
        if not pool_ids:
            raise KeyError(f"Highlight: no song of the event holomems has a chart at {difficulty} on disk")
    # the song the leaf is built on (Highlight: the pool's first, its charts swapped in below)
    build_song = pool_ids[0] if highlight else song
    # the planner's id of the chart a row's board is planned for (`materials_plan.chart_song`):
    # a HARD song's plan is valued on HARD
    plan_song = song if highlight else _chart_song(song, difficulty)
    blooms: dict[str, Any] = {k: (v or {}).get("bloom") for k, v in collection.items()}
    cache: dict[str, tuple[int, int]] = {}

    contribution = contribution_mode(opts)
    # Event Points in Multi Live: ranked on V = S + c F (c from the event's room divisor), the
    # player's own part of the room: the other players' MULTI SCORE is 0 unless the request
    # names one (`room_others`); the page's Multi Live calculator reads a real room
    multi_points = multi_points_mode(opts)
    divisor = mar.multi_divisor(event.name)
    fever_weight = request_fever(opts, event.name)
    room: dict = (
        {"multi_divisor": divisor, "room_rest": float(opts.get("room_others") or 0)} if multi_points else {}
    )

    def bonus_of(card) -> tuple[int, int]:
        if card.id not in cache:
            # Highlight: no song-score bonus (P = 0, HIGHLIGHT_NOTES)
            e, p = mar.card_bonus_table([card], event, blooms=blooms, music_id=None if highlight else song)[0]
            # the MULTI SCORE contribution carries no song bonus
            cache[card.id] = (e, 0 if contribution else p)
        return cache[card.id]

    def check():
        if cancel.is_set():
            raise EventCancelled()

    t_start = time.perf_counter()
    emit({"type": "stage", "stage": "build", "state": "active"})
    import connect_exact  # noqa: PLC0415
    import ondemand  # noqa: PLC0415

    # the Score search's levers: the account as it is by default, each assumption a
    # switch (`ondemand.Assumptions`); no `assumptions` -> the default basis: each team's
    # boards planned on its real points, bench as captured
    raw_a = opts.get("assumptions")
    assumptions = ondemand.parse_assumptions(raw_a) if raw_a is not None else None
    if assumptions is not None and assumptions.bloom != "account":
        # an assumed bloom reaches the Event Bonus too, not only the score: a bonus row
        # gated on bloom matches the card's bloom (at bloom 5, 73 of 117 owned cards on
        # one account have another live bonus than at their real bloom). The same
        # override the search's cards and /api/card-states use; `bonus_of` reads it.
        from hbuilder.inputs import _override_collection_levels  # noqa: PLC0415

        assumed = _override_collection_levels(
            {"cards": dict(collection)}, None, assumptions.bloom, keep_higher_bloom=assumptions.keep_higher
        )
        blooms = {k: (v or {}).get("bloom") for k, v in (assumed.get("cards") or {}).items()}
    maxed = opts.get("basis") == "maxed"
    if maxed:
        # the maxed basis (as the Score page's Maxed account): every 5-star card of the game at
        # max level and BLOOM 5 -- so every card's Event Bonus is read at bloom 5 -- and every
        # holomem's complete board. Its pool keeps one card per feature set; a card collapsed
        # into another that carries a different Event Bonus is put back, as `split_key` does
        blooms = _AtBloom(5)
        built = dict(leaf_inputs.leaf_inputs("maxed", difficulty, build_song))
        by_id = built["by_id"]
        back = [
            by_id[d]
            for d, rep in built.get("dominated") or ()
            if d in by_id and rep in by_id and bonus_of(by_id[d]) != bonus_of(by_id[rep])
        ]
        built["reps"] = sorted([*built["reps"], *back], key=lambda c: c.id)
    elif assumptions is not None:
        built = ondemand.build_inputs(assumptions, difficulty, build_song, split_key=bonus_of)
    else:
        built = leaf_inputs.build_account(
            leaf_inputs._namespace(build_song, difficulty), bench="captured", split_key=bonus_of
        )
    check()
    # scored for how the run is played: Auto = the AUTO column AND no combo (`ondemand.with_play`)
    play = (
        opts.get("platform") or "mobile",
        bool(opts.get("auto")),
        fever_weight,
        *([opts["power_up"]] if opts.get("power_up") is not None else []),
    )
    built = dict(built, ctx=ondemand.with_play(built["ctx"], play))
    proxy, chart = built["proxy"], built["chart"]
    singers = tuple(chart.singers or ())
    pool_charts: tuple = ()
    pool_others: list = []  # pool songs' other charts, after the pool's own in the context
    pool_other_at: dict = {}  # a song worth scoring at other charts too -> those (`play_pool`)
    if highlight:
        # every chart of the pool in the leaf's context, a board per chart: a batch with
        # no chart_indices scores the draw's MEAN over them (`RefinePool.batch_score`), as
        # the Score search's In general does (`ondemand.Engine`)
        # a level cap: each pool song at its hardest chart within it (`ChartLibrary.up_to`)
        library = (
            leaf_inputs.chart_library(leaf_inputs.charts_path(difficulty)).at(difficulty)
            if max_level is None
            else leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")).up_to(max_level)
        )
        ctx, pool_charts, lost = highlight_context(built["ctx"], library, pool_ids, event_songs)
        pool_skipped = sorted(set(pool_skipped) | set(lost))
        pool_others = pool_contenders(pool_charts, max_level, fever_weight) if opts.get("pool_check") else []
        if pool_others:
            ctx, pool_charts, _lost = highlight_context(
                built["ctx"], library, pool_ids, event_songs, pool_others
            )
        if not pool_charts:
            raise KeyError(
                f"Highlight: no chart of the pool loads at {difficulty}"
                if max_level is None
                else f"Highlight: no pool song has a chart of level {max_level} or under"
            )
        built = dict(built, ctx=ctx)
        singers = tuple(dict.fromkeys(s for c in pool_charts for s in (c.singers or ())))
    ctx_draw = built["ctx"].chart_draw is not None
    # Highlight on a sample: the search's charts (indices into the pool), None = every chart
    hl_sample = None
    if highlight and opts.get("hl_sample", True) and len(pool_charts) > HIGHLIGHT_SAMPLE:
        at = {id(c): k for k, c in enumerate(pool_charts)}
        hl_sample = tuple(at[id(c)] for c in highlight_sample(pool_charts, event_songs, HIGHLIGHT_SAMPLE))
    # the pins (`ondemand.Filters`): banned cards leave the pool, the leader filters
    # narrow the leaders, required cards are forced in, no-overlap is a legality rule
    filters = ondemand.parse_filters(opts.get("filters") or {})
    excluded = set(filters.exclude)
    reps = [c for c in built["reps"] if c.id not in excluded]
    hol = tuple(c.member for c in reps)
    position = {c.id: k for k, c in enumerate(reps)}
    missing = [c for c in filters.require if c not in position]
    if missing:
        raise KeyError(f"required cards not in this pool: {missing}")
    leaders = ondemand.matching_leaders(reps, filters)
    if not leaders:
        raise KeyError("no card in the pool matches the leader filter")
    ondemand.check_legal(reps, leaders, filters)
    search_options: dict = {}
    if filters.require:
        search_options["require"] = [position[c] for c in filters.require]
    if filters.no_leader_overlap:

        def allowed(li, s, leaders=leaders, pool=reps):
            return all(pool[i].member != leaders[li].member for i in s)

        search_options["allowed"] = allowed
    singing = [c for c in leaders if _chr_of(c.id) in singers]
    bonus = [bonus_of(c) for c in reps]
    emit(
        {
            "type": "stage",
            "stage": "build",
            "state": "done",
            "pool": len(reps),
            "carriers": sum(b[0] > 0 for b in bonus),
            "song_carriers": sum(b[1] > 0 for b in bonus),
            "notes": (
                round(sum(len(c.notes) for c in pool_charts) / len(pool_charts))
                if highlight
                else len(chart.notes)
            ),
            **({"charts": len(pool_charts)} if highlight else {}),
            "seconds": round(time.perf_counter() - t_start, 1),
        }
    )

    from hbuilder.solver.parallel import default_workers  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import RefinePool  # noqa: PLC0415

    evaluated = [0]
    best: list[dict | None] = [None]
    last = [time.monotonic()]
    current = ["score_search"]

    def on_stage(name: str, state: str, info: dict) -> None:
        current[0] = name
        emit(dict({"type": "stage", "stage": name, "state": state}, **info))

    # on the server's workers (`ondemand.shared_pool`), not a pool started per run
    with RefinePool(
        built["ctx"],
        workers=workers,
        shared=ondemand.shared_pool(workers or default_workers()),
        on_fallback=lambda line: print(f"  ! {line}", flush=True),
    ) as pool:
        sampled = [hl_sample is not None]
        # the charts a whole pool is scored on while it is searched, as indices: its songs' own. None:
        # every chart of the context
        own_charts = tuple(range(len(pool_charts))) if pool_others else None
        # the search scores Max instead of the expectation (`search_by_max` below)
        by_max = [False]
        # ... or each team's count lens (`lens` below); its plain score is kept too where boards are
        # planned within the materials
        by_lens = [False]
        plain_of: dict[tuple[str, tuple[int, ...]], float] = {}

        def batch(teams):
            # on the sample the search only orders (SEARCH); every chart: the served score
            if sampled[0]:
                from hbuilder.solver.parallel_refine import SEARCH  # noqa: PLC0415

                if by_max[0]:
                    # a Highlight search by Max orders by the sample's Max
                    return pool.batch_score(
                        teams,
                        chart_indices=hl_sample,
                        refine_activation=SEARCH,  # type: ignore[arg-type]
                        ceiling=True,
                        max_order=True,
                    )
                return pool.batch_score(teams, chart_indices=hl_sample, refine_activation=SEARCH)  # type: ignore[arg-type]
            if by_lens[0] and replan:
                both = pool.batch_score(teams, chart_indices=[0], refine_activation="lens_both")  # type: ignore[arg-type]
                for t, (plain, _lens) in zip(teams, both):
                    plain_of[t.leader.id, tuple(position[c.id] for c in t.members)] = float(plain)
                return [float(by_count) for _plain, by_count in both]
            if by_lens[0]:
                return pool.batch_score(teams, chart_indices=[0], refine_activation="lens")  # type: ignore[arg-type]
            # a search by Max scores each team's Max, at the slot order best for it (`by_max` below)
            return pool.batch_score(teams, chart_indices=own_charts, ceiling=by_max[0], max_order=by_max[0])

        def score(leader, sets):
            check()
            sets = list(sets)
            out = mf.score_sets(leader, reps, sets, batch)
            evaluated[0] += len(sets)
            for value, members in zip(out, sets):
                if best[0] is None or float(value) > best[0]["value"]:
                    best[0] = {
                        "cards": [leader.id, *[reps[i].id for i in members]],
                        "value": float(value),
                        "metric": "score",
                        "stage": current[0],
                    }
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                # `best_so_far`: the best RAW score scored so far (provisional; the
                # event objective re-ranks it) -- job_progress adds eta_s / elapsed
                emit(
                    {
                        "type": "progress",
                        "stage": current[0],
                        "evaluated": evaluated[0],
                        "best_so_far": dict(best[0]) if best[0] else None,
                    }
                )
            check()
            return out

        def score_many(groups):
            """`score` for several leaders' sets at once: ONE batch for the workers
            (a score is a function of its team alone, so the values are the ones
            `score` gives each group), the bookkeeping in group order."""
            from hbuilder.domain.team import Team  # noqa: PLC0415

            check()
            groups = [(leader, list(sets)) for leader, sets in groups]
            teams = [
                Team(leader=leader, members=tuple(reps[k] for k in idx))
                for leader, sets in groups
                for idx in sets
            ]
            flat = list(batch(teams)) if teams else []
            out, at = [], 0
            for leader, sets in groups:
                values = flat[at : at + len(sets)]
                at += len(sets)
                out.append(values)
                evaluated[0] += len(sets)
                for value, members in zip(values, sets):
                    if best[0] is None or float(value) > best[0]["value"]:
                        best[0] = {
                            "cards": [leader.id, *[reps[i].id for i in members]],
                            "value": float(value),
                            "metric": "score",
                            "stage": current[0],
                        }
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                emit(
                    {
                        "type": "progress",
                        "stage": current[0],
                        "evaluated": evaluated[0],
                        "best_so_far": dict(best[0]) if best[0] else None,
                    }
                )
            check()
            return out

        score.many = score_many  # type: ignore[attr-defined]

        # boards planned within the materials: one song's are its own chart's plan, a Highlight
        # team's one setup for the whole pool (`pool_replan`, after the quick search)
        within = assumptions is not None and assumptions.replan
        screens = screened and takes_screen(opts, assumptions, play)

        def warm_up():
            """The workers started, with the account in them. Its teams are none of the search's: they are
            not counted among those scored, nor told."""
            check()
            mf.score_sets(proxy, reps, two_stage.random_legal_sets(hol, 64, random.Random(0)), batch)

        if not screens:
            warm_up()
        own_pool_score = highlight and objective == "event_song" and not contribution
        replan = within and not highlight
        pool_replan = (highlight and within) or own_pool_score
        pool_cut = plan_cut.SEARCHED.rows(opts["top"] if own_pool_score else 0)
        # Event Points: the teams planned are picked by set, among all the rows handed on
        by_sets = highlight and within and objective == "event_points"
        # whether the bound's exact check ("Prove it", `certify`) can run on this search, and
        # why not: the page offers it only where it runs
        certify_why = (
            "a Highlight pool has no one song to bound"
            if highlight
            else "the boards re-planned within your materials are not bounded"
            if replan
            else "a Multi Live ranking has no bonus to bound the teams by"
            if contribution or multi_points
            else None
        )
        # Event Song Score on one song: every served row gets its Max (a Highlight pool's rows
        # carry theirs when ranked by it, `hl_max`; Event Points are not ranked by a best run)
        with_max = objective == "event_song" and not highlight
        # Sort by Max: ranked by each team's Max (in Multi Live, of the contribution: the search's
        # scorer carries the fever weight). The search scores Max unless the boards are
        # re-planned within the materials (a plan moves the Max more than the plain develop
        # shows: the teams to plan are picked as by the expected score, and every re-planned
        # row is then ranked by its Max on its own plan)
        rank_max = with_max and opts.get("rank") == "max"
        # what the boards within the materials are planned, dealt and judged for: the Max when
        # the rows are ranked by it, else the expectation of the event leaf's value
        plan_objective = "max" if rank_max else "expected"
        search_by_max = rank_max and not replan
        # Highlight sorted by Max: the draw's mean of each song's Max. A search by Max whatever the
        # boards: the head is scored and rescored by it on the pool, each row then served on its
        # board (or its one setup for the pool) made for the Max, ranked by it before the cut
        hl_max = highlight and objective == "event_song" and opts.get("rank") == "max"
        by_max[0] = search_by_max or hl_max
        # a contribution has no bonus to bound the sets by; the bound has no room term
        certify = (
            bool(opts.get("certify"))
            and not replan
            and not highlight
            and not contribution
            and not multi_points
        )
        # one song on boards that are not as they are: the search ranks by the count lens, as the
        # Score search does (`ondemand.ranks_by_lens`). A bound is proved on the plain develop
        lens = not highlight and not certify and ondemand.ranks_by_lens(assumptions, by_max=search_by_max)
        # the rows a search by the lens hands on, no leader's cut before: all of them where the teams to
        # plan are picked in the plain order too, which can want one the lens ranks low
        lens_rows = sys.maxsize if replan else ondemand.COUNTS_FUNNEL
        if lens:
            search_options["per_leader"] = lens_rows
        if lens and replan:
            # every leader is tried on the best sets of the plain order too
            search_options["also"] = lambda li, s: _worth(
                {"members": s}, plain_of[leaders[li].id, s], bonus, objective, room
            )
        # one song on boards not re-planned also serves the teams served before (`search_steps.SERVED`)
        request = None if highlight or replan else served_request(opts, event)
        if request is not None:
            import materials_plan  # noqa: PLC0415

            search_steps.SERVED.refreshed(materials_plan.account_written())
        proposed = screen = None

        def account_screen() -> ondemand.TeamScreen:
            return ondemand.TeamScreen(
                "maxed" if maxed else "account", assumptions, play, reps, pool, pool.workers
            )

        if screens:
            t_screen = time.perf_counter()
            on_stage("event_search", "active", {})
            screen = account_screen()
            with ThreadPoolExecutor(
                1
            ) as beside:  # the screen does not need the workers: they start meanwhile
                warm = beside.submit(warm_up)
                proposed = _screened_rows(screen, song, chart, filters, bonus, cancel)
            warm.result()
            if proposed is not None:
                on_stage("event_search", "done", {"seconds": time.perf_counter() - t_screen})
        if proposed is not None:
            # with neither the teams served before nor a climb: both rank by the plain board's value,
            # another scale than the screen's
            request = None
            certify_why = certify_why or (
                "the teams of this answer come from the Score search's team screen, which bounds none"
            )
            found: dict = {"rows": proposed, "bound": None, "stats": {}}
        else:
            by_lens[0] = lens
            if assumptions is not None and assumptions.boards == "as_is" and not certify:
                import held_boards  # noqa: PLC0415

                worth: dict[str, Any] = {}
                if objective == "event_song":
                    worth["bonus"] = [song_permil / 1000 for _live, song_permil in bonus]
                elif objective == "event_points":
                    # its points as a score: `marathon.event_objective`, times what a score is divided by
                    worth["points"] = POINTS_PLUS, [live / 1000 for live, _song in bonus]
                search_options["given"] = lambda: held_boards.proposed(
                    pool.ctx,
                    hl_sample or own_charts or range(len(pool.ctx.charts)),
                    reps,
                    leaders,
                    by_max=by_max[0],
                    require=search_options.get("require") or (),
                    apart=filters.no_leader_overlap,
                    threads=pool.workers,
                    check=check,
                    **worth,
                )
            found = search_event(
                reps=reps,
                leaders=leaders,
                score=score,
                bonus=bonus,
                objective=objective,
                room=room,
                base_leader=proxy,
                always=singing,
                gate_of=mf.gate_of,
                top=(
                    lens_rows
                    if lens
                    else HIGHLIGHT_RESCORE
                    if sampled[0] or pool_others or by_sets
                    else pool_cut.first
                    if own_pool_score
                    # by Max the best boards reorder them: as many as get theirs (`_max_rows`)
                    else max(opts["top"], search_steps.MAX_BOARDS_HEAD)
                    if search_by_max and not certify
                    else opts["top"]
                ),
                on_stage=on_stage,
                certify=certify,
                search_options=search_options,
                set_rows=HIGHLIGHT_SETS if by_sets else 0,
            )
        # what the search found, before its rows are scored on the whole pool: `_plan_pool_sets`
        searched = (
            {(r["leader"].id, r["members"]): float(r["objective"]) for r in found["rows"]} if by_sets else {}
        )
        rescored = sampled[0] or bool(pool_others)
        pinned = search_options.get("require") or ()
        legal = search_options.get("allowed")
        certified = bool((found.get("bound") or {}).get("certified"))
        before = (
            []
            # a certified answer is the search's alone: its bound covers every other team
            if request is None or certified
            else search_steps.allowed_pairs(
                search_steps.SERVED.beside(request, difficulty, filters.key()), leaders, reps, pinned, legal
            )
        )
        served_before: list = []
        own_rows = None  # the rows from there on are teams served before
        if before and not search_by_max:
            # ... those the search did not rank, with its own value (by Max, `_max_rows` values them)
            ranked = {(r["leader"].id, r["members"]) for r in found["rows"]}
            fresh = [(leaders[li], s) for li, s in before if (leaders[li].id, s) not in ranked]
            values = score_many([(leader, [s]) for leader, s in fresh]) if fresh else []
            served_before = [
                _found_row(leader, s, float(value), bonus, objective, room, "served")
                for (leader, s), (value,) in zip(fresh, values)
            ]
        # a Highlight search by Max rescores its head by the Max too
        by_max[0] = hl_max
        by_lens[0] = False
        if lens and not replan:
            # the lens only orders: every row is served at its own board's value
            check()
            found["rows"], own_rows = _lens_rows(
                found["rows"], served_before, reps, bonus, objective, pool, room
            )
            found["best_score"] = max(float(r["score"]) for r in found["rows"])
        elif served_before:
            goal = _goal(served_before, reps, bonus, objective, pool, room)
            low = min(float(r["objective"]) for r in found["rows"])
            near = goal.beside(low, _ranking(served_before))[: search_steps.REFINE_HEAD]
            own_rows = len(found["rows"])
            found["rows"] = [*found["rows"], *(served_before[k] for _v, k in near)]

        def with_objective(rows_: list[dict]) -> None:
            for r in rows_:
                r["objective"] = mar.event_objective(
                    float(r["score"]),
                    objective=objective,
                    live_permil=r["live_permil"],
                    song_permil=r["song_permil"],
                    **room,
                )

        def on_the_pool(rows_: list[dict]) -> None:
            """`rows_` with their score on every song of the pool, each at the chart the team plays it at
            (`play_pool`), and their objective."""
            if pool_others:
                play_charts(rows_, reps, pool, len(pool_charts), pool_other_at, by_max=hl_max)
            else:
                values = score_many([(r["leader"], [tuple(r["members"])]) for r in rows_])
                for r, (raw,) in zip(rows_, values):
                    r["score"] = float(raw)
            with_objective(rows_)

        if sampled[0] or pool_others:
            # the sample only chose the candidates: each is scored on every chart of the
            # pool, and that full mean is what is ranked and served
            on_stage("rescore", "active", {"teams": len(found["rows"])})
            sampled[0] = False
            if pool_others:
                # ... with each song at whichever of its charts is worth more to the team
                first = _own_first(found["rows"], found["handed"]) if by_sets else found["rows"]
                pool_other_at = play_pool(first, reps, pool, pool_charts, pool_others, by_max=hl_max)
                with_objective(found["rows"])
            else:
                on_the_pool(found["rows"])
            check()
            found["rows"].sort(key=lambda r: -r["objective"])
            # then the rows the unsampled search hands on (`search_event`): the head, whatever
            # number of rows is shown (`plan_cut.SEARCH_HEAD`), and the singer-led rows below it -- the
            # refine below takes REFINE_HEAD of them; by Max on boards per song, the wider head
            # its refinement needs (HL_MAX_REFINE_HEAD)
            head = plan_cut.SEARCHED.first if pool_replan else HL_MAX_REFINE_HEAD if hl_max else 0
            sing = {id(c) for c in singing}
            # (the teams planned by set are picked among them all)
            if not by_sets:
                handed_on = plan_cut.SEARCH_HEAD.rows(max(opts["top"], head))
                found["rows"] = [
                    found["rows"][k]
                    for k in handed_on.pick(found["rows"], sings=lambda r: id(r["leader"]) in sing)
                ]
            on_stage("rescore", "done", {})
        by_max[0] = False
        planned: dict[int, tuple[dict, dict]] = {}
        # each of those rows' whole plan: its detail shows the bench's Connect cards from it
        whole_plans: dict[int, dict] = {}
        served_plans: dict[int, tuple] = {}
        replan_failed: list[str] = []
        teams_planned = None  # how many teams had their boards planned
        as_is = assumptions is not None and assumptions.boards == "as_is"
        # one song on boards nothing is bought for: the rows shown are dealt on the boards refined here
        deals = not highlight and not replan and connect_exact.deals(assumptions)
        dealt_here = deals and bool(getattr(getattr(pool, "ctx", None), "connect_cards", None))
        boards: dict = {}  # the refined ones, by leader id, member ids and level
        if replan:
            # boards planned for the account: the best rows re-planned exactly, re-scored
            # on that plan, re-ranked by the event objective (the Score search's
            # `_within_materials`, on the event's own leaf)
            on_stage("replan", "active", {})
            if proposed is None:
                found["best_score"] = max(plain_of.values())
                near = found["rows"][: search_steps.REPLAN_SCREEN]
                found["rows"] = _rows_to_plan(
                    found["rows"], plain_of, reps, bonus, objective, pool, singers, room
                )
                if screen is None:
                    screen = account_screen()
                others: Callable | None = partial(
                    _beside,
                    screen,
                    chart,
                    near,
                    filters,
                    bonus,
                    objective,
                    cancel,
                    by_max=rank_max,
                    room=room,
                )
            else:
                found["rows"], others = _cut(proposed, singers), partial(list, proposed)
            if search_steps.one_team(leaders, pinned):
                others = None
            check()
            try:
                found["rows"], replan_failed = _replan_rows(
                    found["rows"],
                    reps,
                    bonus,
                    objective,
                    plan_song,
                    assumptions,
                    pool,
                    check,
                    progress=lambda k, n: emit(
                        {"type": "progress", "stage": "replan", "done": k, "total": n}
                    ),
                    singers=frozenset(singers),
                    cancel=cancel,
                    difficulty=difficulty,
                    room=room,
                    plan_objective=plan_objective,
                    plans=served_plans,
                    beside=others,
                    screened=proposed is not None,
                )
            except ondemand.Unplanned as exc:
                if proposed is None:
                    raise KeyError(*exc.args) from None  # the answer: there is no other search to ask
                raise
            teams_planned = len(found["rows"])
            found["bound"] = None
            # the rows served on their own plan: the detail's, and every row's ceiling (or Multi
            # Live split) below. Ranked by Max, every re-planned row: the Max order is not the
            # expected one, so a row below the rows shown by its expectation can rank among
            # them by its Max. Every row has the plan it was served on (`_replan_rows`)
            for r in rows_on_own_plan(found["rows"], opts["top"], rank_max, with_max or bool(fever_weight)):
                state, bench, whole_plans[id(r)] = served_plans[id(r)]
                planned[id(r)] = (state, bench)
            on_stage("replan", "done", {"failed": len(replan_failed)})
        # `bound` is always a dict (search_event builds it with certify off too): only
        # a CERTIFIED answer keeps the leaf its bound was proved on. Testing the dict
        # itself would skip this refine on every event search (it is worth +0.86 % on
        # m0020's #1, the Score goal's #1 under the same options)
        elif search_by_max:
            # each row on its board with the highest Max, its expectation on that board, with the teams
            # served before for this request and those a climb from the best of them all finds
            on_stage("refine", "active", {})
            by_max[0] = True
            try:
                found["rows"] = _max_rows(
                    found["rows"],
                    reps,
                    leaders,
                    bonus,
                    objective,
                    pool,
                    score,
                    max(opts["top"], search_steps.MAX_BOARDS_HEAD),
                    room,
                    plain_only=as_is or certified,
                    boards=boards if dealt_here else None,
                    extra=before,
                    climb=request is not None and not certified,
                    require=pinned,
                    allowed=legal,
                    scored=found.get("scored"),
                )
            finally:
                by_max[0] = False
            check()
            on_stage("refine", "done", {})
        elif hl_max and not pool_replan:
            # a Highlight search by Max without one setup for the pool (Multi Live, boards not planned
            # within the materials): every row handed on, on its boards with the highest Max mean, its
            # expectation there; boards as they are have nothing to refine
            from hbuilder.domain.team import Team  # noqa: PLC0415

            on_stage("refine", "active", {})
            found["rows"] = _max_pool_rows(
                found["rows"],
                bonus,
                objective,
                pool,
                [
                    Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"]))
                    for r in found["rows"]
                ],
                (False,) if as_is else (False, True),
                room,
                own_charts=own_charts,
                other_at=pool_other_at,
            )
            check()
            on_stage("refine", "done", {})
        elif (
            not as_is
            # every row handed on is planned below: no board of their own to refine
            and not pool_replan
            and not certified
        ):
            # boards planned without a wallet limit: the activation nodes are still chosen
            # for THIS song (the Score search does the same); boards
            # as they are have nothing to choose, and a certified answer keeps the leaf its
            # bound was proved on

            on_stage("refine", "active", {})
            refined_head = max(opts["top"], search_steps.REFINE_HEAD)
            found["rows"] = (
                _refine_rows(
                    found["rows"],
                    reps,
                    bonus,
                    objective,
                    pool,
                    refined_head,
                    room,
                    own_charts=own_charts,
                    other_at=pool_other_at,
                )
                if highlight
                else _refined_rows(
                    found["rows"],
                    reps,
                    bonus,
                    objective,
                    pool,
                    refined_head if own_rows is None else len(found["rows"]),
                    room,
                    shown=level_2_rows(opts["top"]),
                    with_max=with_max,
                    boards=boards if dealt_here else None,
                    own=own_rows,
                )
            )
            check()
            on_stage("refine", "done", {})
        elif own_rows is not None:
            found["rows"].sort(key=lambda r: -float(r["objective"]))
        if deals and not certified:
            # the rows shown (`level_2_rows`), and those close enough to pass one of them
            found["rows"], dealt = _deal_rows(
                found["rows"],
                reps,
                bonus,
                objective,
                pool,
                level_2_rows(opts["top"]) + ondemand.DEAL_EXTRA,
                room,
                rank_max=rank_max,
                with_max=with_max,
                boards=boards,
                cancel=cancel,
            )
            check()
            for key, (state, bench, whole) in dealt.items():
                planned[key], whole_plans[key] = (state, bench), whole
        if pool_replan:
            # The quick boards choose the teams. Each row is served on its setup for the whole pool.
            on_stage("replan", "active", {})
            songs = tuple(range(len(pool_charts)))
            shared: dict = dict(
                progress=lambda k, n: emit({"type": "progress", "stage": "replan", "done": k, "total": n}),
                singers=frozenset(singers),
                cancel=cancel,
                room=room,
            )
            if by_sets:
                # under a reset cap only the exact solver plans, several times slower: every team the
                # quick values alone choose, and a few more
                slow = assumptions is not None and assumptions.max_resets is not None
                handed, own_head = found["handed"] if slow else [], level_2_rows(opts["top"])
                if rescored:
                    # its rows were scored again on the pool: a wider head, cut at that order
                    own = set(handed)
                    keys = [(r["leader"].id, r["members"]) for r in found["rows"]]
                    handed, own_head = [k for k in keys if k in own], max(own_head, plan_cut.SEARCHED.first)
                held = _plain_picks(found["rows"], handed, singing, singers, own_head) if slow else ()
                found["rows"], replan_failed = _plan_pool_sets(
                    found["rows"],
                    reps,
                    leaders,
                    bonus,
                    objective,
                    assumptions,
                    pool,
                    check,
                    songs,
                    pool_other_at,
                    on_the_pool,
                    searched=searched,
                    leader_best=found.get("leader_best") or {},
                    allowed=search_options.get("allowed"),
                    held=held,
                    **shared,
                )
            else:
                found["rows"], replan_failed = _plan_pool_rows(
                    found["rows"],
                    reps,
                    bonus,
                    objective,
                    assumptions,
                    pool,
                    check,
                    songs,
                    pool_other_at,
                    cut=pool_cut,
                    common_order=own_pool_score,
                    by_max=hl_max,
                    **shared,
                )
            teams_planned = len(found["rows"])
            if own_pool_score:
                found["best_score"] = found["rows"][0]["score"]
            on_stage("replan", "done", {"failed": len(replan_failed)})
        if with_max:
            # every served row's Max (`row_ceilings`), so the page can rank by it
            on_stage("ceiling", "active", {"teams": len(found["rows"]) if rank_max else opts["top"]})
            found["rows"] = rows_by_max(
                found["rows"],
                reps,
                pool,
                top=opts["top"],
                rank_max=rank_max,
                rerank=rank_max and not search_by_max,
                planned=planned if replan else None,
                objective=objective,
                room=room,
            )
            check()
            on_stage("ceiling", "done", {})
        if fever_weight:
            # Multi Live: each served row's own score and MULTI SCORE contribution (and Max)
            # at the slot order and board it is served on, a Highlight pool's as its mean
            on_stage("split", "active", {"teams": min(len(found["rows"]), opts["top"])})
            charts_of = tuple(range(len(pool_charts))) if highlight else (0,)
            split_on = planned if replan or planned else None

            def split_shown():
                # a pool's rows each on the charts they play
                groups: dict = {}
                for r in found["rows"][: opts["top"]]:
                    groups.setdefault(r.get("played") or charts_of, []).append(r)
                for charts_, rows_ in groups.items():
                    row_split(
                        rows_,
                        reps,
                        pool,
                        charts_,
                        fever_weight,
                        split_on,
                        # a Highlight row ranked by Max holds the Max it was ranked by
                        contribution and not hl_max,
                        max_order=rank_max or hl_max,
                        replanned=replan,
                    )

            split_shown()
            check()
            on_stage("split", "done", {})

    seconds = None if highlight else song_info.get("seconds")
    length = length_permil_estimate(HIGHLIGHT_SECONDS if highlight else seconds, opts["boosts"])

    def card_state(card_id: str) -> Mapping:
        return collection.get(card_id) or {}

    if request is not None:
        search_steps.SERVED.hold(
            request,
            difficulty,
            filters.key(),
            [
                (r["leader"].id, [reps[i].id for i in r["members"]])
                for r in found["rows"][: max(opts["top"], ondemand.RANKING)]
            ],
        )
    if objective == "event_points":
        # the served rows in the order of the Event Pt they show (`order_by_shown_points`)
        served = found["rows"][: opts["top"]]
        order_by_shown_points(served, room)
        found["rows"][: opts["top"]] = served
    elif objective == "event_song":
        served = found["rows"][: opts["top"]]
        order_by_shown_song_score(served, by_max=rank_max or hl_max)
        found["rows"][: opts["top"]] = served
    rows = [
        row_payload(
            k,
            r,
            reps=reps,
            bonus_of=bonus_of,
            card_state=card_state,
            boosts=opts["boosts"],
            length_permil=length,
            holopass=opts["holopass"],
            room=room,
        )
        for k, r in enumerate(found["rows"][: opts["top"]], 1)
    ]
    if pool_others:
        # the pool songs each row plays at their other chart (its detail is asked with them)
        for row, r in zip(rows, found["rows"]):
            row["pool_charts"] = {
                c.music_id: c.difficulty
                for c in (built["ctx"].charts[k] for k in r["played"] if k >= len(pool_charts))
            }
            # ... and what each of those scores there and at its own chart, for this team
            both = r.get("pool_both") or {}
            row["pool_moved"] = {
                pool_charts[k].music_id: {"played": both[k][1], "own": both[k][0]}
                for k in both
                if pool_charts[k].music_id in row["pool_charts"]
            }
    for row, r in zip(rows, found["rows"]):
        if r.get("common_board") is not None:
            # the one setup the row is served on (`pool_board`): its detail and its `.hbteam` score it
            row.update(common_board=r["common_board"], member_order=r["member_order"])
    # ONE number set per row (row_detail): each shown team re-developed on the leaf that scored
    # it (plain, no activation refinement — the event leaf) for its slot order, board, deck
    # power and Unit Score panel. Only the first `detail_rows` here (~3-4 s a row, one process);
    # the page asks /api/row-detail for any other row. Highlight: a row's detail is one
    # chart's, so none
    n_detail = 0 if highlight else min(len(rows), detail_rows)
    # a re-plan's details deal around the sockets the request pins
    import materials_plan  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    detailed = row_detail.with_pins(
        built, assumptions.pinned() if assumptions is not None and assumptions.replan else {}
    )
    emit({"type": "stage", "stage": "detail", "state": "active", "total": n_detail})
    for k, (row, r) in enumerate(zip(rows[:n_detail], found["rows"][:n_detail])):
        check()
        add_row_detail(
            row,
            detail_inputs(detailed, planned.get(id(r))),
            r["leader"],
            [reps[i] for i in r["members"]],
            with_distribution=k < QUANTILE_ROWS,
            refine=connect_exact.dealt_level(r.get("refined"))[0],
            whole_plan=whole_plans.get(id(r)),
            # a row ranked by Max plays the slot order best for the Max
            max_order=rank_max,
        )
        emit({"type": "progress", "stage": "detail", "done": k + 1, "total": n_detail})
    emit({"type": "stage", "stage": "detail", "state": "done"})
    titles = song_info.get("titles") or {}
    highlight_block = None
    highlight_notes: list[str] = []
    other_of: dict[str, list] = {}  # a pool song -> its other charts some served row plays it at
    for c in pool_others:
        if any(row["pool_charts"].get(c.music_id) == c.difficulty for row in rows):
            other_of.setdefault(c.music_id, []).append(c)
    if highlight:
        highlight_block = {
            "holomems": event_holomems(event),
            "length_permil": length,
            "pool": [
                {
                    "music_id": c.music_id,
                    "title": titles.get(c.music_id, c.music_id),
                    "singer": (song_info.get("singers") or {}).get(c.music_id, ""),
                    "notes": len(c.notes),
                    "difficulty": c.difficulty,
                    "level": c.difficulty_level,
                    "event_song": c.music_id in event_songs,
                    "weight": w,
                    # the other charts some served row plays it at (`pool_charts`)
                    **(
                        {
                            "others": [
                                {"difficulty": o.difficulty, "level": o.difficulty_level}
                                for o in other_of[c.music_id]
                            ]
                        }
                        if c.music_id in other_of
                        else {}
                    ),
                }
                for c, w in zip(pool_charts, pool_weights([c.music_id for c in pool_charts], event_songs))
            ],
            "skipped": [{"music_id": m, "title": titles.get(m, m)} for m in pool_skipped],
            "draw": (
                f"the event songs {round(mar.HIGHLIGHT_EVENT_SHARE * 100)} % (equally), the rest equally (assumed)"
                if ctx_draw
                else "uniform (assumed)"
            ),
            "event_share": mar.HIGHLIGHT_EVENT_SHARE if ctx_draw else None,
            **({"max_level": max_level} if max_level is not None else {}),
            "score": "weighted mean over the pool's charts" if ctx_draw else "mean over the pool's charts",
        }
        highlight_notes = list(HIGHLIGHT_NOTES) + [
            f"Highlight pool: {len(pool_charts)} songs "
            + (f"at {difficulty}" if max_level is None else f"up to level {max_level}")
            + (
                (
                    "; skipped (no chart at this difficulty on disk): "
                    if max_level is None
                    else "; skipped (every chart above the level, or none on disk): "
                )
                + ", ".join(titles.get(m, m) for m in pool_skipped)
                if pool_skipped
                else ""
            )
            + ".",
            *(
                ["Highlight: each team plays each song at whichever of its charts is worth more to it."]
                if other_of
                else []
            ),
            "Highlight: a row's detail (slot order, board, Unit Score panel, skill uptime) is the "
            "team on one pool song, chosen in the row; the score at the top is the mean over the pool.",
        ]
        if hl_sample is not None:
            highlight_notes.append(
                f"Highlight: the search ranked by the {'weighted ' if ctx_draw else ''}mean over "
                f"{len(hl_sample)} songs of the pool, "
                f"then its best {HIGHLIGHT_RESCORE} teams were scored on all {len(pool_charts)}; the "
                "ranking shown is that full mean"
                + (
                    "."
                    if own_pool_score
                    else " (checked: the same top teams as searching every song, in about half the time)."
                )
            )
        if within:
            highlight_notes.append(
                "Highlight: each team's boards, Connect cards and slot order are one setup for the whole "
                "pool, planned within your materials and scored on every song."
            )
        elif own_pool_score:
            highlight_notes.append(
                "Each team plays the whole pool on one Holomem Board setup, Connect deal and slot order."
            )
        if opts.get("certify"):
            highlight_notes.append("Highlight: the bound's certification is per song and was not run.")
    return {
        "event": event.name,
        "objective": objective,
        # Event Song Score in Multi Live: every value is the MULTI SCORE contribution
        **({"multi": True, "fever_weight": FEVER_BONUS_COEFFICIENT} if contribution else {}),
        # Event Points in Multi Live: the fever weight the rows were scored with, the room
        # divisor and the other players' MULTI SCORE every Event Pt is read with
        **(
            {
                "multi_points": {
                    "fever_weight": fever_weight,
                    "divisor": divisor,
                    "others": round(room["room_rest"]),
                    "others_typed": opts.get("room_others") is not None,
                }
            }
            if multi_points
            else {}
        ),
        "song": song,
        "highlight": highlight_block,
        # Highlight under a level cap (`ChartLibrary.up_to`); absent: every song at `difficulty`
        **({"max_level": max_level} if max_level is not None else {}),
        "song_info": (
            {
                "music_id": HIGHLIGHT,
                "title": "Highlight",
                "seconds": None,
                "singer": "",
                "notes": round(sum(len(c.notes) for c in pool_charts) / len(pool_charts)),
                "charts": len(pool_charts),
            }
            if highlight
            else {
                "music_id": song,
                "title": song_info.get("title") or song,
                "seconds": seconds,
                "singer": song_info.get("singer") or "",
                "notes": len(chart.notes),
            }
        ),
        "difficulty": difficulty,
        "boosts": opts["boosts"],
        "holopass": opts["holopass"],
        "basis": (
            "Maxed account: every five-star card in the game at max level and bloom 5, "
            "every holomem at max level with its Holomem Board complete"
            if maxed
            else assumptions.describe()
            if assumptions is not None
            else "account: every owned card at its real level and bloom, real board points"
        ),
        "assumption_notes": (
            assumptions.notes(teams_planned, screened=proposed is not None) if assumptions is not None else []
        )
        + [f"Could not be re-planned: {line}" for line in replan_failed[:5]],
        **materials_plan.partial(replan_failed),
        "pool": len(reps),
        "dominated": len(built.get("dominated") or []),
        "seconds_song": seconds,
        "length_permil": length,
        "length_multiplier_estimated": not highlight,
        "length_formula": (
            f"Highlight: {LENGTH_FORMULA.split(';')[0]} with sec = {HIGHLIGHT_SECONDS}"
            if highlight
            else LENGTH_FORMULA
        ),
        "notes": highlight_notes
        + [
            EP_SCORE_NOTE,
            "Event Pt per play = ceil(ceil((120 + score/15000 [+ room MULTI SCORE/60000 on a "
            "Point Rally or Score Challenge event, /75000 on a Spotlight one, in multi])"
            "(1 + E/1000)) x boost count "
            "x L x (2 with HoloPass)); boost counts 8,16,24,30,37,42,46,50,53,56 (from "
            "game results; the multi term from 3 exact Lives, its divisor by event kind assumed).",
        ],
        "rows": rows,
        # the first teams on the song's other charts, where the check has several to choose from
        **(
            {"others_quick": quick}
            if (quick := _others_quick(opts, built, found["rows"], reps, bonus, objective, room))
            else {}
        ),
        # (the screen's teams have a score once they are served)
        "best_score": found.get("best_score") or max(float(r["score"]) for r in found["rows"]),
        "bound": found["bound"],
        "certify": {"available": certify_why is None, "why": certify_why},
        "stats": {
            k: {kk: vv for kk, vv in v.items() if isinstance(vv, (int, float, str))}
            for k, v in found["stats"].items()
        },
        "elapsed_s": round(time.perf_counter() - t_start, 1),
    }


def _others_quick(
    opts: Mapping,
    built: Mapping,
    rows: Sequence[Mapping],
    reps: Sequence[Card],
    bonus: Sequence[tuple[int, int]],
    objective: str,
    room: Mapping,
) -> dict[str, float]:
    """`{difficulty: figure}` of the best of `rows`' first teams on the other charts the request's check
    may try (`opts["contender"]`'s `others`), by the figure the rows are ranked by: the event `objective` at
    each team's own `bonus` (`_worth`; `chart_check.quick_figures`). Empty with one or none, or where they
    cannot be scored: the check then values the team on each."""
    names = (opts.get("contender") or {}).get("others") or ()
    if not names:
        return {}
    import chart_check  # noqa: PLC0415
    import leaf_inputs  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415

    try:
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
        charts = [library.get(opts["song"], d) for d in names]
        teams = [
            Team(leader=r["leader"], members=tuple(reps[i] for i in r["members"]))
            for r in rows[: chart_check.QUICK_TEAMS]
        ]
        figures = chart_check.quick_figures(
            built["ctx"],
            teams,
            charts,
            opts.get("rank") == "max",
            lambda k, score: _worth(rows[k], score, bonus, objective, room),
        )
    except Exception:  # noqa: BLE001 -- logged; the answer stands
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        return {}
    return dict(zip(names, figures))


def chapter_windows(meta: Mapping | None) -> dict[str, tuple[int, int]]:
    """`{chapter id: (start_ms, end_ms)}` from `event_meta.json`: a chapter starts when the
    one before it ends (the first at the event's start) -- a Spotlight event's chapters run
    one after the other, each with its own holomem, bonuses, song and ranking."""
    import datetime as _dt  # noqa: PLC0415

    def ms(iso):
        try:
            return int(_dt.datetime.fromisoformat(str(iso)).timestamp() * 1000)
        except (TypeError, ValueError):
            return None

    out: dict[str, tuple[int, int]] = {}
    for ev in (meta or {}).get("events") or []:
        start = ms(ev.get("starts_at"))
        for ch in sorted(ev.get("chapters") or [], key=lambda c: c.get("number") or 0):
            end = ms(ch.get("ends_at"))
            if ch.get("id") and start is not None and end is not None:
                out[ch["id"]] = (start, end)
                start = end + 1000
    return out


def event_chapters(
    meta: Mapping | None, key: str, open_keys: Sequence[str], raw: Mapping | None = None
) -> list[dict]:
    """`[{key, number, title, chr, starts_at_ms, ends_at_ms, now, open}]` for the chapters of
    the event `key` belongs to, in order (`chapter_windows` gives the windows). `chr` is the
    chapter's Event Bonus holomem (its live group's character-only row) -- the face the page
    shows on the chapter's tab."""
    face: dict[str, str] = {}
    for group in (raw or {}).get("groups") or []:
        if group.get("kind") != "live":
            continue
        for row in group.get("rows") or []:
            if row.get("character_id") and not row.get("card_id"):
                face.setdefault(mar._event_key(group.get("group_id", "")), row["character_id"])
    import time as _time  # noqa: PLC0415

    event_id = key.rsplit("-chapter-", 1)[0]
    windows = chapter_windows(meta)
    now = int(_time.time() * 1000)
    out = []
    for ev in (meta or {}).get("events") or []:
        if ev.get("event_id") != event_id:
            continue
        for ch in sorted(ev.get("chapters") or [], key=lambda c: c.get("number") or 0):
            w = windows.get(ch.get("id"))
            out.append(
                {
                    "key": ch.get("id"),
                    "number": ch.get("number"),
                    "title": ch.get("title"),
                    "chr": face.get(ch.get("id")),
                    "starts_at_ms": w[0] if w else None,
                    "ends_at_ms": w[1] if w else None,
                    "now": bool(w and w[0] <= now <= w[1]),
                    "open": ch.get("id") in open_keys,
                }
            )
    return out


def bundle_from_raw(
    raw: Mapping,
    event_key: str | None = None,
    *,
    windows: Mapping[str, tuple[int, int]] | None = None,
    now_ms: int | None = None,
) -> tuple[Mapping, mar.MarathonEvent, list[str]]:
    """`(raw, MarathonEvent, open keys)` from marathon_bonus.json's parsed content:
    the chapter `event_key` names, or `marathon.pick_chapter`'s choice among the open
    ones. Raises `SchemaError` when nothing is open."""
    keys = sorted({mar._event_key(g) for g in raw.get("current_group_ids") or []})
    if not keys:
        raise mar.SchemaError("no event is open at the last refresh (current_group_ids is empty)")
    chosen = event_key or mar.pick_chapter(keys, windows, now_ms)
    if chosen not in keys:
        raise mar.SchemaError(f"event {chosen!r} is not open; open: {keys}")
    rows: dict[str, list] = {}
    for group in raw.get("groups") or []:
        if mar._event_key(group.get("group_id", "")) != chosen:
            continue
        channel = mar._KIND_CHANNEL.get(group.get("kind"))
        if channel is None:
            continue
        for row in group.get("rows") or []:
            rows.setdefault(channel, []).append(
                mar.MarathonBonusRow(
                    permil=int(row["permil"]),
                    character_id=row.get("character_id"),
                    card_id=row.get("card_id"),
                    rarity=row.get("rarity"),
                    bloom=row.get("bloom"),
                    music_id=row.get("music_id"),
                    attribute=row.get("attribute"),
                )
            )
    event = mar.MarathonEvent(name=chosen, rows_by_channel={k: tuple(v) for k, v in rows.items()})
    return raw, event, keys


def load_event_bundle(
    path: Path, event_key: str | None = None
) -> tuple[Mapping, mar.MarathonEvent, list[str]]:
    """`(raw json, MarathonEvent, open keys)` or raises FileNotFoundError / SchemaError.
    Without `event_key`, the chapter open NOW (`event_meta.json` beside it gives the windows)."""
    import time as _time  # noqa: PLC0415

    meta_path = Path(path).parent / "event_meta.json"
    try:
        windows = chapter_windows(json.loads(meta_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        windows = {}
    return bundle_from_raw(
        json.loads(Path(path).read_text(encoding="utf-8")),
        event_key,
        windows=windows,
        now_ms=int(_time.time() * 1000),
    )
