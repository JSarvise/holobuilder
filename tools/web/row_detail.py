"""ONE number set per row: the figures a detail view shows for a ranked team,
computed on the row's own basis.

A ranked row is (team, board, slot order) scored by one leaf. Its detail views — the Unit
Score panel, the Score Bonus split, the timeline, the run distribution — must not be
recomputed by routes that each build their own board and deck power (the same team on the
same song would read three different scores). This module is the one place those figures
are produced, from ONE board:

* `figures(team, chart, cfg_board)` — the song figures (estimate, ceiling,
  slot order, deck power) through `song_rank.score_team_on_chart`, the ranker's
  own entry point (Overall Power by default — never the bare modelled pool);
* `unit_score_block(team, cfg_board, cfg_off, order)` — the Overall Power lines
  (`compare_view.panel_lines`) and the five Score Bonus lines
  (`deck_panel_team`), in the row's slot order;
* `distribution(...)` — the exact run-score law (`song_distribution`) at the
  row's deck power and slot order, with its expectation checked against the
  row's own figure (`verified`);
* `board_from_state(...)` — a `{chr: {nodes, slots}}` board state rebuilt into
  the SAME `BoardModel` the develop assembled (`board_model_from_plan` with the
  basis' Connect cards, bench and cast names), not a `build_board` rebuild at
  Connect level 1 without the bench;
* `two_stage_detail(...)` — a searched / event row re-developed on ITS leaf
  (`parallel_refine.develop_team`), so the row gets a board, a slot order and
  every figure above.

READ-ONLY: nothing here writes a file.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

_SRC = str(Path(__file__).resolve().parents[2] / "src")  # this checkout's hbuilder
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
from hbuilder import paths  # noqa: E402

for _p in (paths.REFRESH_DIR, paths.WEB_DIR / "kernel"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hbuilder.domain.deck_panel_team import team_deck_panel  # noqa: E402
from hbuilder.domain.song import overall_power_for, song_overall_power  # noqa: E402
from hbuilder.domain.song import timeline as song_timeline  # noqa: E402
from hbuilder.domain.song_distribution import run_score_distribution  # noqa: E402
from hbuilder.domain.song_rank import score_team_ceiling, score_team_notes, score_team_on_chart  # noqa: E402
from hbuilder.domain.team import Team  # noqa: E402

if TYPE_CHECKING:
    from ondemand import Assumptions

    from hbuilder.domain.board_refine import BoardOptimisedTeam
    from hbuilder.domain.scoring_config import ScoringConfig
    from hbuilder.domain.song import SongChart

SCORE_BONUS_LINES = (
    ("active", "Active Skill"),
    ("outfit", "Outfit Skill"),
    ("passive", "Passive Skill"),
    ("board", "Holomem Board Bonus"),
    ("special", "Special Skill"),
)


def _chr(card) -> str:
    return "chr-" + card.id.split("-")[1]


# ---------------------------------------------------------------------------
# the song figures
# ---------------------------------------------------------------------------
def figures(
    team: Team,
    chart: SongChart,
    cfg_board: ScoringConfig,
    *,
    cfg_off: ScoringConfig | None = None,
    max_order: bool = False,
    at_order: Sequence[str] | None = None,
) -> dict:
    """`song_est`, `song_max` (every ACTIVE fires), `song_off` (board off, when
    `cfg_off` is given), `member_order`, `deck_power` — all through the
    ranker's own `score_team_on_chart`. `max_order` (a row on a board planned for the Max):
    the row plays the slot order that is best when every ACTIVE fires; `song_max` is that
    order's all-fire score and `song_est` the expectation at the same order, as the search
    serves the row (`RefinePool.batch_both(max_order=True)`). `at_order`: the slot order the row
    states (a Highlight pool's setup plays one order on every song), both figures at it."""
    from hbuilder.domain.song_rank import score_team_at_order  # noqa: PLC0415

    est = score_team_on_chart(team, chart, cfg_board)
    if at_order is not None:
        order = tuple(at_order)
        mx = score_team_ceiling(team, chart, cfg_board, order)
        est_total = score_team_at_order(team, chart, cfg_board, order)
    elif max_order:
        best = score_team_on_chart(team, chart, dataclasses.replace(cfg_board, active_all_fire=True))
        order = tuple(best.member_order)
        mx = best.total_score
        est_total = score_team_at_order(team, chart, cfg_board, order)
    else:
        order = tuple(est.member_order)
        # the ceiling AT the row's own slot order: the top of the row's run law
        mx = score_team_ceiling(team, chart, cfg_board, order)
        est_total = est.total_score
    out = {
        "song_est": est_total,
        "song_max": mx,
        "member_order": list(order),
        "deck_power": est.deck_power,
        "deck_power_basis": "server" if cfg_board.song_absolute_deck_power else "modelled",
    }
    if cfg_off is not None:
        out["song_off"] = score_team_on_chart(team, chart, cfg_off).total_score
    if cfg_board.fever_weight:
        out.update(multi_figures(team, chart, cfg_board, order, est_total))
    return out


def multi_figures(
    team: Team, chart: SongChart, cfg_board: ScoringConfig, member_order: Sequence[str], weighted: float
) -> dict:
    """A Multi row's split: `weighted` (`S + w x F`, what the row was ranked by) into the
    player's own score `S` and `F`, the fever section's bonuses over 1.5 (each note there pays
    `ceil(1.5 x its score)`, `song.FeverBonus`), both at the row's own slot order and board, and
    `multi_score`, the player's contribution to the room's MULTI SCORE when the fever succeeds
    (`S + 1.5 F`: the score plus the bonuses)."""
    from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT  # noqa: PLC0415
    from hbuilder.domain.song_rank import score_team_at_order  # noqa: PLC0415

    weight = cfg_board.fever_weight
    plain = score_team_at_order(team, chart, dataclasses.replace(cfg_board, fever_weight=0.0), member_order)
    fever = (weighted - plain) / weight
    return {
        "fever_weight": weight,
        "song_est_solo": plain,
        "fever_score": fever,
        "multi_score": plain + FEVER_BONUS_COEFFICIENT * fever,
    }


# The columns of a row's note-by-note breakdown (`note_breakdown`, the export's CSV).
NOTE_COLUMNS = (
    "note",
    "time_s",
    "combo",
    "judgement",
    "combo_bonus",
    "base_value",
    "active",
    "active_multiplier",
    "active_chance",
    "other_actives",
    "boosts",
    "skill_rate",
    "expected_value",
)
# A Multi Live row's breakdown adds the fever section's bonus on each note.
FEVER_NOTE_COLUMN = "fever_bonus"


def note_breakdown(team: Team, chart: SongChart, cfg_board: ScoringConfig) -> dict:
    """The row's score note by note at its best slot order (`song_rank.score_team_notes`):
    `columns` (`NOTE_COLUMNS`, plus `FEVER_NOTE_COLUMN` in Multi Live) and one row per note. `base_value` is the note with no
    skill, `skill_rate` the expected multiplier at that instant, `expected_value` =
    ceil(base_value x (1 + skill_rate)) and, in Multi Live, `fever_bonus` = ceil(1.5 x it) on a
    fever note; `active` / `active_multiplier` / `active_chance`
    the strongest ACTIVE score-up live at the note and the chance it fired, the others in
    `other_actives` ("holomem xmultiplier @chance"), the live SPECIAL boosts in `boosts`.
    `total` is the sum of `expected_value` plus the fever weight over 1.5 times the sum of
    `fever_bonus`, and `verified` says it equals the row's Expected (`score_team_on_chart`)."""
    from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT  # noqa: PLC0415

    score, rows = score_team_notes(team, chart, cfg_board)
    name = {c.id: c.member for c in (team.leader, *team.members)}

    def who(card_id) -> str:
        return name.get(card_id, card_id or "")

    out = []
    for r in rows:
        top = r.actives[0] if r.actives else None
        out.append(
            [
                r.index + 1,
                r.time,
                r.combo,
                r.judgement,
                r.combo_bonus,
                r.base_value,
                who(top[0]) if top else "",
                top[1] if top else 0.0,
                top[2] if top else 0.0,
                "; ".join(f"{who(o)} x{m:.4g} @{p:.4g}" for o, m, p in r.actives[1:]),
                "; ".join(f"{who(o)} +{b:.4g}" for o, b in r.boosts),
                r.skill_rate,
                r.expected_value,
                *((r.fever_bonus,) if cfg_board.fever_weight else ()),
            ]
        )
    total = sum(r.expected_value for r in rows)
    if cfg_board.fever_weight:
        total = total + cfg_board.fever_weight / FEVER_BONUS_COEFFICIENT * sum(r.fever_bonus for r in rows)
    return {
        "columns": [*NOTE_COLUMNS, *((FEVER_NOTE_COLUMN,) if cfg_board.fever_weight else ())],
        "rows": out,
        "total": total,
        "member_order": list(score.member_order),
        "verified": total == score_team_on_chart(team, chart, cfg_board).total_score,
    }


# ---------------------------------------------------------------------------
# the Unit Score panel + Score Bonus split
# ---------------------------------------------------------------------------
def score_bonus_lines(
    team: Team,
    cfg_board: ScoringConfig,
    member_order: Sequence[str] | None = None,
    *,
    overall_power: float | None = None,
    chart: SongChart | None = None,
) -> dict:
    """The deck screen's five Score Bonus lines for `team` on `cfg_board`, in
    `member_order`. Integers in permil, as the game shows them (x 0.1 %). With
    `chart`, the Board line includes that song's per-song (singers') bonus, as the
    deck screen shows it once a song is chosen."""
    got = team_deck_panel(team, cfg_board, member_order, overall_power=overall_power, chart=chart)
    p = got.panel
    return {
        "song": song_board_bonus(team, cfg_board, chart),
        "lines": [
            {"key": key, "label": label, "permil": getattr(p, key)} for key, label in SCORE_BONUS_LINES
        ],
        "score_bonus_permil": p.score_bonus_permil,
        "unit_score": p.unit_score if overall_power is not None else None,
        "member_order": list(got.card_ids),
        "unmodelled": list(got.unmodelled),
        "model": "hbuilder.domain.deck_panel (the server's panel rules: Active line exact on all 847 "
        "captured decks, total exact on 92.4 % of them)",
    }


def song_board_bonus(team: Team, cfg_board: ScoringConfig, chart: SongChart | None) -> dict | None:
    """What the boards add on THIS song only (how much extra yellow or red bonus the song
    gets): the YELLOW song score bonus -- each singer's board,
    Connect multipliers included, then the 100-permil cap; on a whole-roster song with no
    credited cast, the pooled `all` bucket -- and the RED singer-conditional terms (R-002
    Score Support, R-044/062/063 Overall Power), which pay only when their holomem sings
    and their scope reaches the team. `red_power` is the whole Overall Power they add:
    the Holomem Board power plus the Member Power-Up paid on it. None without a chart or a
    board."""
    board = getattr(cfg_board, "board", None)
    if board is None or chart is None:
        return None
    from hbuilder.domain.board import SONG_ALL_CAP_PERMIL  # noqa: PLC0415

    singers = tuple(getattr(chart, "singers", None) or ())
    if not singers:
        pooled = 1000 * board.score_bonus_rate()
        return {
            "scope": "all",
            "singers": [],
            "yellow_permil": round(pooled, 1),
            "yellow_uncapped_permil": round(pooled, 1),
            "yellow_cap_permil": SONG_ALL_CAP_PERMIL,
            "yellow_by_singer": [],
            "red_support_permil": 0,
            "red_power": 0,
            "leader_sings": False,
        }
    scope = getattr(chart, "singer_type", "") or "all"
    raw = board.song_score_bonus_by_singer(singers, scope=scope)
    uncapped = sum(raw.values())
    leader = team.leader.member
    members = tuple(team.members)
    red_power = 0.0
    if board.conditional_stat_power_for(members, leader, singers):
        red_power = (
            song_overall_power(members, team.leader, cfg_board, chart)
            - overall_power_for(members, team.leader, cfg_board).value
        )
    return {
        "scope": scope,
        "singers": sorted(raw),
        "yellow_permil": round(1000 * min(uncapped, SONG_ALL_CAP_PERMIL / 1000.0), 1),
        "yellow_uncapped_permil": round(1000 * uncapped, 1),
        "yellow_cap_permil": SONG_ALL_CAP_PERMIL,
        "yellow_by_singer": [{"holomem": h, "permil": round(1000 * v, 1)} for h, v in raw.items()],
        "red_support_permil": round(1000 * board.conditional_skill_effect_up_for(members, leader, singers)),
        "red_power": round(red_power),
        "leader_sings": leader in raw,
    }


def unit_score_block(
    team: Team,
    cfg_board: ScoringConfig,
    cfg_off: ScoringConfig,
    member_order: Sequence[str] | None = None,
    chart: SongChart | None = None,
) -> dict:
    """`{"panel": Overall Power lines (compare_view.panel_lines), "score_bonus":
    the five-line split}` on the row's board and slot order."""
    import compare_view  # noqa: PLC0415 — compare_view imports server lazily

    panel = compare_view.panel_lines(team, cfg_board, cfg_off, chart=chart)
    panel.pop("_bd", None)
    split = score_bonus_lines(
        team, cfg_board, member_order, overall_power=panel.get("overall_power"), chart=chart
    )
    return {"panel": panel, "score_bonus": split}


# ---------------------------------------------------------------------------
# the run distribution
# ---------------------------------------------------------------------------
def distribution(
    team: Team,
    chart: SongChart,
    cfg_board: ScoringConfig,
    member_order: Sequence[str],
    deck_power: float,
    row_score: float | None = None,
    keep_law: bool = False,
    pace: bool = False,
) -> dict:
    """The exact law of the run score on the row's basis. `verified` says the law's terms,
    with each note's ceiling taken at its expected rate (`expected_total`), rebuild the row's
    figure exactly: the law and the row share one board, order and deck power. The law's own
    `mean` is E[SUM ceil], tens of points from that figure; `below_score` is the share of
    runs under the row's figure. `keep_law`: the whole
    law too (`law`: every score with its chance), for `song_distribution.best_of_n`.
    `pace`: the score pace of the runs in each bar too (`song_distribution.score_pace`)."""
    try:
        law = run_score_distribution(
            team.members,
            team.leader,
            chart,
            cfg_board,
            member_order,
            deck_power,
            keep_law=keep_law,
            pace=pace,
            score=row_score,
        )
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}
    law["available"] = True
    if row_score is not None:
        law["row_score"] = row_score
        law["verified"] = law["expected_total"] == row_score
    law["premise"] = (
        "AUTO" if cfg_board.song_auto else "full-perfect"
    ) + "; the only randomness is the ACTIVE activation roll"
    return law


def quantile_fields(got: dict) -> dict:
    """The row fields taken from a `leaf_detail(..., want_distribution=True)`
    result: `p10`/`p50`/`p90` of the exact run-score law, `song_max` (every
    ACTIVE fires), `dist_mean` and `dist_verified`. `dist_mean` is the law's
    `expected_total` (the scorer's own expectation rebuilt from the law's terms, each note's
    ceiling taken at its expected rate), not its `mean` (the mean of the run scores); and
    `dist_verified` says that `expected_total` == the re-developed row's `song_est`. Empty when
    the law is unavailable."""
    law = got.get("distribution") or {}
    if not law.get("available"):
        return {}
    return {
        "p10": law.get("p10"),
        "p50": law.get("p50"),
        "p90": law.get("p90"),
        "song_max": got.get("song_max"),
        "dist_mean": law.get("expected_total"),
        "dist_verified": law.get("verified"),
    }


def detail(
    team: Team,
    chart: SongChart | None,
    cfg_board: ScoringConfig,
    cfg_off: ScoringConfig,
    *,
    want_distribution: bool = False,
    want_timeline: bool = False,
    member_order: Sequence[str] | None = None,
    keep_law: bool = False,
    pace: bool = False,
    max_order: bool = False,
    at_order: Sequence[str] | None = None,
) -> dict:
    """Every figure of one row from ONE board (`cfg_board`). `chart=None` is
    the song-agnostic Unit Score row. `max_order`, `at_order`: `figures`'."""
    out: dict[str, Any] = {}
    order = list(member_order) if member_order else None
    if chart is not None:
        fig = figures(team, chart, cfg_board, cfg_off=cfg_off, max_order=max_order, at_order=at_order)
        out.update(fig)
        if order and sorted(order) == sorted(fig["member_order"]):
            out["member_order_requested"] = order
            out["member_order_requested_matches"] = order == fig["member_order"]
        order = fig["member_order"]
    out.update(unit_score_block(team, cfg_board, cfg_off, order, chart=chart))
    if chart is not None and want_timeline:
        out["timeline"] = song_timeline(tuple(team.members), chart, cfg_board, tuple(order), team.leader)  # type: ignore[arg-type]
    if chart is not None and want_distribution:
        out["distribution"] = distribution(
            team,
            chart,
            cfg_board,
            order,  # type: ignore[arg-type]
            out["deck_power"],
            row_score=out["song_est"],
            keep_law=keep_law,
            pace=pace,
        )
    return out


# ---------------------------------------------------------------------------
# a board state rebuilt into the develop's own BoardModel
# ---------------------------------------------------------------------------
# lives in the solver (the leaf scores boards as they are); re-exported here
from hbuilder.solver.parallel_refine import board_from_state  # noqa: E402,F401


def _bench_slots(ctx, team, sockets) -> dict | None:
    """`{chr: {socket: card}}` the plan gives every off-team board whose sockets it
    re-chose (`RefineContext.socket_bench` with `bench_sockets`), or None when the
    bench keeps the account's cards.

    A row whose Connect cards were dealt together with the bench's
    (`RefineContext.joint_connect`, its `sockets` then name bench sockets too) re-chose only
    the bench sockets that reach this team: every other one keeps its card unless the deal
    moved that card elsewhere, so the map is the whole bench with each card once."""
    bench = getattr(ctx, "bench_sockets", None)
    if not bench:
        return None
    team_chrs = {_chr(c) for c in (team.leader, *team.members)}
    socket_bench = getattr(ctx, "socket_bench", False)
    joint = not socket_bench and any(p.chr not in team_chrs for p in sockets)
    if not socket_bench and not joint:
        return None
    out: dict = {c: {} for c in bench if c not in team_chrs}
    for p in sockets:
        if p.chr in out:
            out[p.chr][p.socket] = p.card
    if joint:
        used = {p.card for p in sockets}
        for chr_id in sorted(out):
            for socket, card in sorted((bench.get(chr_id) or {}).items()):
                if card and socket not in out[chr_id] and card not in used:
                    out[chr_id][socket] = card
                    used.add(card)
    return out


def planned_bench_slots(ctx, team: Team, bt: BoardOptimisedTeam, planned: Sequence | None) -> dict | None:
    """`{chr: {socket: card}}` of the sockets off the team a row's boards re-chose, as its detail
    states them: the plan's own where it names its cards (`common_bench`), else those the develop
    dealt (`_bench_slots`). `planned`: the `(team boards, off-team bench, whole plan)` of a row
    planned within the materials."""
    if planned is not None and any(v.get("dealt") for v in planned[0].values()):
        slots = {c: v.get("slots") or {} for c, v in planned[2].items()}
        return common_bench(ctx, {"bench_slots": slots}, team)["bench_slots"]
    return _bench_slots(ctx, team, bt.sockets)


def with_pins(built: Mapping, pins: Mapping | None) -> Mapping:
    """`built` dealing around the sockets `pins` pins (`{chr: {socket: card}}`): its context holds
    them (`materials_plan.pinned_leaf`) and the inputs carry them (`"pins"`) for the check every
    detail passes (`check_pins`). `built` itself without pins."""
    if not pins:
        return built
    import materials_plan  # noqa: PLC0415

    return dict(built, ctx=materials_plan.pinned_leaf(built["ctx"], {"sockets": pins}), pins=dict(pins))


def check_pins(ctx, team: Team, bt: BoardOptimisedTeam, pins: Mapping | None) -> None:
    """Raises unless the developed team's Connect deal keeps the pins (`{chr: {socket: card}}`):
    no pinned card in another socket, no other card in a pinned socket, and each pinned card in
    its socket where the deal deals that socket (the team's open sockets, and the bench's when
    the bench is dealt with them). Every detail checks it before it is served. `pins` empty: the
    ones the context's Connect cards hold (`board_plan.PinnedConnectCards`), if any."""
    if not pins:
        from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415

        pins = pinned_sockets(getattr(ctx, "connect_cards", None))
    if not pins:
        return
    from hbuilder.domain.board_plan import ROOT_NODE, _keeps_pins  # noqa: PLC0415

    team_chrs = {_chr(c) for c in (team.leader, *team.members)}
    dealt: dict = {}
    if getattr(ctx, "socket_bench", False):
        for chr_id, sockets in (getattr(ctx, "bench_sockets", None) or {}).items():
            if chr_id not in team_chrs:
                dealt[chr_id] = {ROOT_NODE, *sockets}
    for card in (team.leader, *team.members):
        cplan = bt.plan.per_character.get(card.id)
        if cplan is not None:
            dealt[_chr(card)] = {ROOT_NODE, *cplan.selected}
    if not _keeps_pins(bt.sockets, pins, dealt):
        raise ValueError("the detail's Connect deal moved a pinned card")


def check_deal_pins(deal: Mapping[tuple[str, str], str], pins: Mapping | None) -> None:
    """Raises if a served deal (`{(chr, socket): card}`) moves a pinned card (`{chr: {socket:
    card}}`) to another socket or puts another card in a pinned socket."""
    if not pins:
        return
    from hbuilder.domain.board_plan import SocketPlacement, _keeps_pins  # noqa: PLC0415

    placements = [SocketPlacement(c, socket, card, 1.0, 0.0) for (c, socket), card in deal.items()]
    if not _keeps_pins(placements, pins, {}):
        raise ValueError("the served Connect deal moved a pinned card")


def board_state_of(bt: BoardOptimisedTeam) -> dict:
    """`{chr: {nodes, slots}}` of a developed team — the server's own
    `_board_state_of` shape (the plan's nodes, the REAL Connect placements)."""
    slots_by_chr: dict[str, dict[str, str]] = {}
    for p in bt.sockets:
        slots_by_chr.setdefault(p.chr, {})[p.socket] = p.card
    state: dict = {}
    for card in (bt.team.leader, *bt.team.members):
        cplan = bt.plan.per_character.get(card.id)
        if cplan is None:
            continue
        state[_chr(card)] = {"nodes": sorted(cplan.selected), "slots": slots_by_chr.get(_chr(card), {})}
    return state


# ---------------------------------------------------------------------------
# a two-stage / event row, on its own leaf
# ---------------------------------------------------------------------------
_LEAF_CACHE: dict[tuple, tuple[float, tuple, dict]] = {}
_LEAF_TTL = 120.0
# leaves held at once: a detail on a shared board reads the song's leaf and the engine's
_LEAF_HELD = 3


def _chart_song(song: str, difficulty: str | None = None) -> str:
    """`materials_plan.chart_song` (imported when used: it is the server side's)."""
    import materials_plan  # noqa: PLC0415

    return materials_plan.chart_song(song, difficulty) or song


def _leaf_inputs(
    basis: str, song: str | None, difficulty: str, assumptions=None, play: tuple | None = None
) -> dict:
    """The two-stage builder's own leaf inputs for `basis` on `song` (cached a
    couple of minutes per (basis, song, difficulty), and only while the account files they
    were read from are unchanged: ~0.3 s to build), scored for
    `play` (`ondemand.parse_play`: platform, AUTO, fever weight) as the search that ranked the row.
    `song` None: the builders' own nominal song, the leaf an engine is built on. The sockets
    `assumptions` pin keep their cards in every deal of the leaf (`materials_plan.pinned_leaf`),
    and the inputs carry them (`"pins"`) for every detail read on them (`leaf_detail`)."""
    built = _leaf_inputs_cached(basis, song, difficulty, assumptions)
    pins = assumptions.pinned() if assumptions is not None else {}
    if pins:
        built = dict(with_pins(built, pins))
    if play is None:
        return built
    import ondemand  # noqa: PLC0415

    return dict(built, ctx=ondemand.with_play(built["ctx"], tuple(play)))  # type: ignore[arg-type]


def _leaf_inputs_cached(basis: str, song: str | None, difficulty: str, assumptions=None) -> dict:
    import time  # noqa: PLC0415

    import board_plan_solver as bps  # noqa: PLC0415
    import leaf_inputs  # noqa: PLC0415

    key = (basis, song, difficulty, assumptions.key() if assumptions is not None else None)
    # a refresh rewrites the boards, cards and collection: inputs read before it are not served
    # (a detail opened right after a refresh would show the old boards' figures)
    stamp = bps._account_stamp()
    held = _LEAF_CACHE.pop(key, None)
    if held is not None and time.monotonic() - held[0] < _LEAF_TTL and held[1] == stamp:
        _LEAF_CACHE[key] = held  # the most recently used last
        return held[2]
    nominal = () if song is None else (song,)
    if assumptions is not None:
        import ondemand  # noqa: PLC0415

        built = ondemand.build_inputs(assumptions, difficulty, *nominal)
    else:
        built = leaf_inputs.leaf_inputs(basis, difficulty, *nominal)
    while len(_LEAF_CACHE) >= _LEAF_HELD:
        del _LEAF_CACHE[next(iter(_LEAF_CACHE))]
    _LEAF_CACHE[key] = (time.monotonic(), stamp, built)
    return built


def leaf_detail(
    built: Mapping,
    team: Team,
    *,
    refine: bool | int = False,
    want_distribution: bool = False,
    want_timeline: bool = False,
    member_order: Sequence[str] | None = None,
    panel: bool = True,
    chart: SongChart | None = None,
    as_is: bool = False,
    keep_law: bool = False,
    want_notes: bool = False,
    pace: bool = False,
    sings=None,
    max_order: bool = False,
    at_order: Sequence[str] | None = None,
) -> dict:
    """`team` re-developed on a two-stage leaf (`built`: a `leaf_inputs` /
    `leaf_inputs.build_account` result) on `chart` (default `built["chart"]`) and
    every figure from that one board (`panel=False`: the song figures only, plus
    the run law when `want_distribution`). `as_is` adds `song_est_as_is` (the
    team on the account's boards as captured) and `plan_cost` (`_as_is`). `sings`:
    `develop_team`'s (the ONE board several charts share, `parallel_refine.shared_sings`)."""
    from hbuilder.solver.parallel_refine import RefinePool, develop_team, new_plan_cache  # noqa: PLC0415

    chart = chart if chart is not None else built["chart"]
    # a request that pins sockets has every detail dealt around them, and checked
    built = with_pins(built, built.get("pins"))
    ctx = dataclasses.replace(built["ctx"], charts=(chart,))
    with RefinePool(ctx, workers=1) as helper:
        cache = new_plan_cache(ctx, helper._by_id) if ctx.use_plan_cache else None
        bt = develop_team(
            ctx,
            team,
            helper._tree_for,
            helper._budget_for,
            chart,
            plan_cache=cache,
            refine=refine,
            sings=sings,
            # a row ranked by the Max has its activation nodes chosen for it
            objective="max" if max_order else "expected",
        )
        budget = {_chr(c): helper._budget_for(c) for c in (team.leader, *team.members)}
        helper_tree_for = helper._tree_for
    check_pins(ctx, team, bt, built.get("pins"))
    cfg_board = dataclasses.replace(ctx.cfg, board=bt.board)
    cfg_off = dataclasses.replace(ctx.cfg, board=None)
    if panel:
        out = detail(
            team,
            chart,
            cfg_board,
            cfg_off,
            want_distribution=want_distribution,
            want_timeline=want_timeline,
            member_order=member_order,
            keep_law=keep_law,
            pace=pace,
            max_order=max_order,
            at_order=at_order,
        )
    else:
        out = figures(team, chart, cfg_board, max_order=max_order, at_order=at_order)
        if want_distribution:
            out["distribution"] = distribution(
                team,
                chart,
                cfg_board,
                out["member_order"],
                out["deck_power"],
                row_score=out["song_est"],
                keep_law=keep_law,
                pace=pace,
            )
    if want_notes:
        notes = note_breakdown(team, chart, cfg_board)
        # it is walked at the slot order best for the Expected Score: a row that plays another one
        # (ranked by Max, or a fixed order for a whole Highlight draw) has no breakdown of its own
        if list(notes["member_order"]) == list(out["member_order"]):
            out["notes"] = notes
    if as_is:
        out.update(_as_is(ctx, team, chart, helper_tree_for, bt))
    by_id = {c.id: c for c in (team.leader, *team.members)}
    out.update(
        {
            "leaf": "two-stage leaf: plan cache seeded from the basis' nominal team"
            + (
                ", activation-frequency nodes chosen on this chart"
                if refine == "counts"
                else ", activation nodes refined on this chart"
                if refine
                else ""
            ),
            # the refinement level, as a searched row carries it (True = 1, 2, "counts" for an
            # In general row, or False)
            "refined": refine if refine in (2, "counts") else bool(refine),
            "board_state": board_state_of(bt),
            # the bench's root sockets the plan chose with the team's (`RefineContext.socket_bench`)
            "bench_sockets": [
                {
                    "chr": p.chr,
                    "holomem": (ctx.name_by_chr or {}).get(p.chr),
                    "socket": p.socket,
                    "card": p.card,
                    "multiplier": round(p.multiplier, 3),
                    "value": round(p.value, 1),
                }
                for p in bt.sockets
                if p.chr not in {_chr(c) for c in (team.leader, *team.members)}
            ],
            # with `socket_bench` every unlocked bench socket was re-chosen: its WHOLE map
            # (a socket the plan leaves empty is absent), so the board view can show what moves
            "bench_slots": _bench_slots(ctx, team, bt.sockets),
            "points": {
                c: sum(p.spent for cid, p in bt.plan.per_character.items() if _chr(by_id[cid]) == c)
                for c in budget
            },
            "points_max": budget,
        }
    )
    return out


# ---------------------------------------------------------------------------
# "as it is" against "after the plan"
# ---------------------------------------------------------------------------
CAPTURED_BOARD = paths.DUMPS / "board_state.json"
INVENTORY = paths.DUMPS / "inventory.json"
# Hologold per board node taken off (`main_Setting.skillTreeResetConsumptionGoldQuantity`;
# the reset refunds the node's materials), counted per node as the MILP's `max_resets` does
# (`board_plan_solver.py`).
RESET_HOLOGOLD = 1000
START_NODE = "S-001"


def plan_cost(
    planned: Mapping[str, Any],
    current: Mapping[str, Sequence[str]],
    prices: Mapping[str, Mapping[str, int]],
    *,
    wallet: Mapping[str, int] | None = None,
    hologold: int | None = None,
    unspent_points: Mapping[str, int] | None = None,
    names: Mapping[str, str] | None = None,
) -> dict:
    """What moving the team's boards from `current` (`{chr: [nodes]}`, the
    account as captured) to `planned` (`{chr: {"nodes": [...]}}`, the row's
    board) costs, against what the account holds.

    Per character: `buy` (planned, not owned), `reset` (owned, not planned --
    each one `RESET_HOLOGOLD`, its materials and points refunded), and the
    board points the buys need against the points the resets give back plus
    the character's unspent points. Totals: `materials` needed, `refund`,
    `wallet`, `shortfall` (positive entries only: needed - refund - wallet),
    `resets`, `hologold` (+ `hologold_wallet`, `hologold_shortfall`),
    `affordable`. A wallet / point figure nobody measured stays `None`, never
    0. Nodes without a price are counted in `unpriced`."""
    names = names or {}
    per_character: list[dict[str, Any]] = []
    need: dict[str, int] = {}
    refund: dict[str, int] = {}
    resets = 0
    unpriced = 0

    def add(nodes, into) -> int:
        nonlocal unpriced
        points = 0
        for nid in nodes:
            price = prices.get(nid)
            if price is None:
                unpriced += 1
                continue
            for item, qty in price.items():
                if item == "points":
                    points += int(qty)
                else:
                    into[item] = into.get(item, 0) + int(qty)
        return points

    for chr_id, entry in planned.items():
        nodes = entry.get("nodes") if isinstance(entry, Mapping) else entry
        want = set(nodes or ()) - {START_NODE}
        owned = set(current.get(chr_id) or ()) - {START_NODE}
        buy, reset = sorted(want - owned), sorted(owned - want)
        pts_need = add(buy, need)
        pts_back = add(reset, refund)
        resets += len(reset)
        unspent = None if unspent_points is None else unspent_points.get(chr_id)
        short = None if unspent is None else max(0, pts_need - pts_back - int(unspent))
        per_character.append(
            {
                "chr": chr_id,
                "name": names.get(chr_id),
                "buy": buy,
                "reset": reset,
                "points_needed": pts_need,
                "points_refunded": pts_back,
                "points_unspent": unspent,
                "points_shortfall": short,
            }
        )
    shortfall = None
    if wallet is not None:
        shortfall = {item: need[item] - refund.get(item, 0) - int(wallet.get(item, 0)) for item in need}
        shortfall = {k: v for k, v in shortfall.items() if v > 0}
    gold = resets * RESET_HOLOGOLD
    points_known = all(c["points_shortfall"] is not None for c in per_character)
    return {
        "per_character": per_character,
        "buys": sum(len(c["buy"]) for c in per_character),
        "points": sum(c["points_needed"] for c in per_character),
        "points_refunded": sum(c["points_refunded"] for c in per_character),
        "materials": need,
        "refund": refund,
        "wallet": dict(wallet) if wallet is not None else None,
        "shortfall": shortfall,
        "resets": resets,
        "hologold": gold,
        "hologold_wallet": hologold,
        "hologold_shortfall": None if hologold is None else max(0, gold - int(hologold)),
        "affordable": (
            None
            if shortfall is None or hologold is None or not points_known
            else not shortfall
            and gold <= int(hologold)
            and not any(c["points_shortfall"] for c in per_character)
        ),
        "unpriced": unpriced,
        "reset_rule": f"{RESET_HOLOGOLD} Hologold per node taken off, its materials and points "
        "refunded (the game's own master value, per node)",
    }


_PRICES: dict | None = None


class _Reading:
    """What `one_reading` holds of the account's files, for the threads of one request."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.boards: dict | None = None
        self.holdings: tuple | None = None


# the request's reading; None outside one
_READING: ContextVar[_Reading | None] = ContextVar("account_reading", default=None)


@contextlib.contextmanager
def one_reading() -> Iterator[None]:
    """Within it this thread, and those it starts with `share_reading`, read the account's captured
    boards and holdings from the disk once: a request that prices many plans takes them all against
    the same account. The next request reads them again, so it has what a refresh wrote in between."""
    token = _READING.set(_Reading())
    try:
        yield
    finally:
        _READING.reset(token)


def share_reading() -> Callable[[], object]:
    """What a thread this one starts calls first (an executor's `initializer`) to go on with this
    one's `one_reading`."""
    return functools.partial(_READING.set, _READING.get())


def captured_boards() -> dict:
    """The account's boards as captured (`board_state.json`); raises when unreadable."""
    held = _READING.get()
    if held is None:
        return json.loads(CAPTURED_BOARD.read_text("utf-8"))
    with held.lock:
        if held.boards is None:
            held.boards = json.loads(CAPTURED_BOARD.read_text("utf-8"))
        return held.boards


def boards_if_captured() -> dict:
    """`captured_boards`, none before the account's first capture."""
    try:
        return captured_boards() or {}
    except FileNotFoundError:
        return {}


def _account_holdings() -> tuple:
    """`(node prices, cube/hexa wallet, Hologold, unspent points per chr,
    reason)` from the captured on-disk state; each `None` when unreadable."""
    held = _READING.get()
    if held is None:
        return _read_holdings()
    with held.lock:
        if held.holdings is not None:
            return held.holdings
        got = _read_holdings()
        if got[-1] is None:  # a part that could not be read is asked for again
            held.holdings = got
        return got


def _read_holdings() -> tuple:
    global _PRICES
    import tree_optimise as to  # noqa: PLC0415

    reasons = []
    if _PRICES is None:
        try:
            _PRICES = to._prices()
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"node prices: {exc}")
    wallet = gold = unspent = None
    try:
        wallet, _source = to.balance_from_disk()
    except Exception as exc:  # noqa: BLE001
        reasons.append(f"wallet: {exc}")
    try:
        items = json.loads(INVENTORY.read_text("utf-8")).get("items") or {}
        gold = int(items["item-gold"]) if "item-gold" in items else None
    except (OSError, ValueError) as exc:
        reasons.append(f"hologold: {exc}")
    try:
        unspent = to._character_points()
    except Exception as exc:  # noqa: BLE001 - a missing snapshot is a reason, not a failure
        reasons.append(f"board points: {exc}")
    return _PRICES, wallet, gold, unspent, "; ".join(reasons) or None


def _as_is(ctx, team: Team, chart, tree_for, bt) -> dict:
    """`song_est_as_is` -- the team scored on the account's boards AS CAPTURED
    (`board_state.json`, assembled by `board_from_state` like the develop's own
    board) -- and `plan_cost` of the row's planned boards against that capture
    and the wallet. Each half fails on its own into `{available: False}`."""
    out: dict[str, Any] = {}
    try:
        current = json.loads(CAPTURED_BOARD.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        reason = f"{CAPTURED_BOARD.name} unreadable ({exc}); run refresh_all.py"
        return {
            "song_est_as_is": None,
            "as_is": {"available": False, "reason": reason},
            "plan_cost": {"available": False, "reason": reason},
        }
    try:
        board, _placements = board_from_state(
            team,
            current,
            cfg=ctx.cfg,
            skilltree=ctx.skilltree,
            node_effect_ids=ctx.node_effect_ids,
            tree_for=tree_for,
            connect_cards=ctx.connect_cards,
            bench_characters=ctx.bench_characters,
            name_by_chr=ctx.name_by_chr,
            sings=chart is not None and _chr(team.leader) in tuple(chart.singers or ()),
            use_slots=True,
            placed=False,
        )
        now = score_team_on_chart(team, chart, dataclasses.replace(ctx.cfg, board=board))
        out["song_est_as_is"] = now.total_score
        out["as_is"] = {
            "available": True,
            "song_est": now.total_score,
            "member_order": list(now.member_order),
            "board": "the team's characters on their boards as captured "
            f"({CAPTURED_BOARD.name}); the other characters as the basis "
            "models them",
        }
    except Exception as exc:  # noqa: BLE001
        out["song_est_as_is"] = None
        out["as_is"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    try:
        prices, wallet, gold, unspent, reason = _account_holdings()
        if prices is None:
            raise ValueError(reason or "node prices unavailable")
        names = {_chr(c): c.member for c in (team.leader, *team.members)}
        cost = plan_cost(
            board_state_of(bt),
            {k: (v or {}).get("nodes") or [] for k, v in current.items()},
            prices,
            wallet=wallet,
            hologold=gold,
            unspent_points=unspent,
            names=names,
        )
        cost["available"] = True
        if reason:
            cost["partial"] = reason
        out["plan_cost"] = cost
    except Exception as exc:  # noqa: BLE001
        out["plan_cost"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    return out


def _whole_plan_cost(whole_plan: Mapping, ctx) -> dict:
    """`plan_cost` of a plan over EVERY board (`materials_plan.plan_for`), only
    the characters whose board changes listed."""
    try:
        current = captured_boards()
        prices, wallet, gold, unspent, reason = _account_holdings()
        if prices is None:
            raise ValueError(reason or "node prices unavailable")
        cost = plan_cost(
            {c: {"nodes": v.get("nodes") or []} for c, v in whole_plan.items()},
            {k: (v or {}).get("nodes") or [] for k, v in current.items()},
            prices,
            wallet=wallet,
            hologold=gold,
            unspent_points=unspent,
            names=dict(ctx.name_by_chr or {}),
        )
        cost["per_character"] = [c for c in cost["per_character"] if c["buy"] or c["reset"]]
        cost["available"] = True
        cost["whole_account"] = True
        if reason:
            cost["partial"] = reason
        return cost
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _common_cost(common_board: Mapping, ctx) -> dict:
    """`plan_cost` of the setup a row carries (`common_board.payload` with `bench_nodes`): every board."""
    whole = {str(c): {"nodes": list(v)} for c, v in common_board["bench_nodes"].items()}
    whole.update({str(c): {"nodes": list(v.get("nodes") or ())} for c, v in common_board["team"].items()})
    return _whole_plan_cost(whole, ctx)


class NoPlan(ValueError):
    """The wallet cannot fund a plan for the team asked."""


# One detail buys a plan from tables at a time: the first of its two purchases is held under the row's key while the
# second is made, and another request for the row would be answered with it
_BUYING = Lock()


def _wallet_plan(
    built: Mapping,
    leader_id: str,
    member_ids: Sequence[str],
    plan_song: str,
    assumptions: Assumptions,
    judge_difficulty: str,
    judge_charts,
    objective: str,
    override: Mapping[str, Any] | None = None,
    served: Mapping[str, Any] | None = None,
    refused: list | None = None,
    tables: bool = False,
) -> tuple[tuple, bool | None, bool]:
    """`(materials_plan.plan_for's answer, whether its solves ended by themselves, whether it is the
    plan made for the Max)`: a row's plan WITHIN THE WALLET, as the search planned and judged
    it -- its candidates rated by the row's leaf (`materials_plan.leaf_judge`), a plan the
    search already holds reused as it is (held under its judge too: a plan picked on another
    leaf is not this one), for the row's `objective` (required), its Connect cards chosen as the
    search chose them (`connect_exact`). Raises `NoPlan` when the wallet cannot fund a plan.
    `override`: plan options in place of the row's own (`reset_price`). `served`: the plan the row was
    served on somewhere else (`two_stage_detail`'s `served_plan`), held here as this search's own when it
    keeps the rules of the request; else the row is planned here and `refused` receives why. `tables`: the
    row's plan was bought from tables (`materials_plan.table_opts`); where they decline the team here, it is
    planned without them. One bought here, for a chart or an account no search has planned the team on, is
    bought twice as a search buys the rows it serves: the first purchase alone resets boards for nodes the
    account already has elsewhere."""
    import materials_plan  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import RefinePool  # noqa: PLC0415

    for_max = obj.parse(objective).by_max
    opts = materials_plan.judged_opts(
        {**assumptions.plan_opts(objective), **(override or {})},
        assumptions,
        judge_difficulty,
        built["ctx"],
        # one setup for every chart of a selection: the selection is the judge's, as the search
        # that planned the row states it (`ondemand.Engine._within_materials_steps`)
        charts=materials_plan.charts_key(built["ctx"].charts)
        if judge_charts is not None and len(judge_charts) > 1
        else None,
    )
    if tables:
        opts = materials_plan.table_opts(opts)
    if served is not None:
        import joint_plan  # noqa: PLC0415

        leaf = materials_plan.objective_leaf(built["ctx"], opts)
        try:
            materials_plan.hold_stated(leader_id, list(member_ids), plan_song, opts, leaf, served)
        except joint_plan.IllegalPlan as exc:
            if refused is not None:
                refused.append(str(exc))

    def plan(how: dict) -> tuple | None:
        with RefinePool(built["ctx"], workers=1) as helper:
            side = (
                materials_plan.objective_leaf(built["ctx"], how),
                built["by_id"],
                helper._tree_for,
                helper._budget_for,
                leader_id,
                member_ids,
                judge_charts,
            )
            joint = materials_plan._joint(*side, how, plan_song)
            made = materials_plan.plan_for(
                leader_id,
                list(member_ids),
                plan_song,
                how,
                judge=materials_plan.leaf_judge(*side),
                parallel=True,
                dealer=materials_plan._dealer(*side, how),
                joint=joint,
                made_from=built["ctx"].made_from,
            )
            if made is None or not getattr(joint, "by_tables", False) or joint.value is None:
                return made  # no plan, another planner's, or one held already
            item = (0, leader_id, list(member_ids), plan_song, judge_charts, how)
            return materials_plan.bought_again(item, joint.value, made[2], (*side[:4], None)) or made

    if tables:
        import board_plan_solver  # noqa: PLC0415

        # whatever stops the purchase, as in a search: the row is there, and the joint planner answers it
        try:
            with _BUYING:
                planned, why = plan(opts), materials_plan.UNFUNDED
        except board_plan_solver.PlanStopped:
            raise
        except Exception as exc:  # noqa: BLE001
            planned, why = None, f"{type(exc).__name__}: {exc}"
        if planned is None:
            print(f"row detail: {leader_id}, planned without the tables: {why}", file=sys.stderr, flush=True)
            opts = {name: value for name, value in opts.items() if name != "planner"}
            planned = plan(opts)
    else:
        planned = plan(opts)
    if planned is None:
        raise NoPlan(materials_plan.UNFUNDED)
    return planned, materials_plan.plan_optimal(leader_id, list(member_ids), plan_song, opts), for_max


def _planned_is_better(
    built: Mapping,
    chart: SongChart,
    leader_id: str,
    member_ids: Sequence[str],
    plan_song: str,
    assumptions: Assumptions,
    judge_difficulty: str,
    objective: str,
    listed: Mapping,
) -> bool:
    """Whether the plan a search of this song makes for the team within the wallet (`_wallet_plan`,
    held for the detail that asks for it next) is the one to serve an In general row with a setup per
    song on, against `listed`, the setup its list took the song's figures on: what the request asks to
    buy or keep first, as inside each plan, then the figure of `objective`. A wallet that funds no plan
    leaves the list's."""
    import board_plan_solver as bps  # noqa: PLC0415
    import song_table  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import (  # noqa: PLC0415
        BOTH_MAX,
        RefinePool,
        evaluate,
        plan_context,
    )

    by_max = obj.parse(objective).by_max
    ctx = dataclasses.replace(built["ctx"], charts=(chart,), board_per_chart=True, board_cast=None)
    with RefinePool(ctx, workers=1) as helper:
        side = (helper._by_id, helper._tree_for, helper._budget_for)
        try:
            planned, _optimal, _for_max = _wallet_plan(
                built, leader_id, member_ids, plan_song, assumptions, judge_difficulty, None, objective
            )
        except ValueError:
            return False
        (theirs,) = song_table.figures(ctx, *side, leader_id, member_ids, objective, listed)
        (ours,) = evaluate(
            plan_context(ctx, planned[0], planned[1]),
            *side,
            (leader_id, tuple(member_ids), None, False, BOTH_MAX if by_max else "both"),
            plan_cache=None,
            per_chart=True,
        )
    nodes = {c: {"nodes": v} for c, v in (listed.get("bench_nodes") or {}).items()}
    nodes.update({c: {"nodes": v.get("nodes") or ()} for c, v in listed["team"].items()})
    targets = assumptions.plan_opts(objective)["targets"]
    return (bps.targets_met(targets, planned[2]), ours[by_max]) > (
        bps.targets_met(targets, nodes),
        theirs[by_max],
    )


def _dealt_plan(built: Mapping, chart, leader_id: str, member_ids, level, objective) -> tuple | None:
    """`connect_exact.developed_plan` of a row on the leaf `built`, as its search dealt it."""
    import connect_exact  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import RefinePool, new_plan_cache  # noqa: PLC0415

    ctx = dataclasses.replace(built["ctx"], charts=(chart,))
    with RefinePool(ctx, workers=1) as helper:
        return connect_exact.developed_plan(
            ctx,
            helper._by_id,
            helper._tree_for,
            helper._budget_for,
            leader_id,
            tuple(member_ids),
            chart,
            objective,
            level,
            plan_cache=new_plan_cache(ctx, helper._by_id) if ctx.use_plan_cache else None,
        )


def row_whole_plan(
    basis: str,
    song: str,
    difficulty: str,
    leader_id: str,
    member_ids: Sequence[str],
    *,
    assumptions: Assumptions,
    play: tuple[str, bool] | None = None,
    shared_board: Mapping | None = None,
    objective: str,
    planner: str | None = None,
) -> tuple[dict, bool | None]:
    """`(the whole plan {chr: {nodes, slots}}, whether its solves ended by themselves)` of a row
    planned within the wallet: the very plan `two_stage_detail` scores for the same row (the
    same leaf, judge, objective and `planner`), for a view of every board it buys and resets."""
    plan_song, judge_difficulty, judge_charts = _chart_song(song, difficulty), difficulty, None
    if shared_board is not None:
        built, _chart, plan_song, _sings, judge_charts = _shared_board(
            basis, song, difficulty, shared_board, assumptions, play
        )
        judge_difficulty = _rating_engine_difficulty()
    else:
        built = _leaf_inputs(basis, song, difficulty, assumptions, play)
    planned, optimal, _for_max = _wallet_plan(
        built,
        leader_id,
        member_ids,
        plan_song,
        assumptions,
        judge_difficulty,
        judge_charts,
        objective,
        tables=_from_tables(planner, basis, assumptions, play),
    )
    return planned[2], optimal


def _from_tables(planner: str | None, basis: str, assumptions: Assumptions | None, play) -> bool:
    """Whether a row whose search says its plan was bought by `planner` is asked for as one bought from tables:
    only where a search would buy it so (`ondemand.buys_from_tables`)."""
    import materials_plan  # noqa: PLC0415
    import ondemand  # noqa: PLC0415

    return planner == materials_plan.TABLES and ondemand.buys_from_tables(basis, assumptions, play or ())


def two_stage_detail(
    basis: str,
    song: str,
    difficulty: str,
    leader_id: str,
    member_ids: Sequence[str],
    *,
    refine: bool | int | str = False,
    want_distribution: bool = False,
    want_timeline: bool = False,
    member_order: Sequence[str] | None = None,
    as_is: bool = True,
    assumptions: Assumptions | None = None,
    want_reset_price: bool = False,
    play: tuple[str, bool] | None = None,
    keep_law: bool = False,
    want_notes: bool = False,
    pace: bool = False,
    shared_board: Mapping | None = None,
    common_board: Mapping | None = None,
    song_setup: bool = False,
    fixed_order: bool = False,
    served_plan: Mapping | None = None,
    want_plan: bool = False,
    objective: str,
    planner: str | None = None,
) -> dict:
    """A searched (or event, `refine=False`) row re-developed on the leaf that
    ranked it, with every figure from that one board. `refine`: the refinement level the
    row was ranked at (`parallel_refine.refine_level`: True or 1, or 2), or with the Connect cards
    its own score chose on that develop, one of `connect_exact.DEALT`.

    `common_board` (an In general row's `common_board`, `common_board.payload`): the row is ONE
    setup of the account for every song; the figures are `song`'s chart's on that setup as it is
    stated (`common_board.stated_context`), nothing developed or re-planned, so they are the
    numbers the row's mean was taken over. A Highlight row's (`pool_board`) also names its slot
    `order`, the same on every song.
    `song_setup` (an In general row with a setup per song): the figures are on `song`'s own setup,
    worked out again from the common one (`song_table.song_board`), and `song_setup` in the answer is
    that setup and the Connect cards it moves. On boards planned for the account (`Assumptions.replan`)
    the team is planned here for `song` as a search of it plans it, and served on that plan
    (`song_setup`'s `planned`) where it is better than the list's (`_planned_is_better`).
    `assumptions` (`ondemand.Assumptions`): the on-demand search's account levers
    instead of a fixed `basis` -- the same leaf that ranked the row. `play`: how the
    run is played (platform, AUTO), as the search was asked.

    `shared_board` (a merged search's `shared_board`: `{"charts", "cast", "scope"}`): the
    row is ONE board for every chart of `charts`, the Holomem Rating team for every song
    (`ondemand.Engine.search_merged` with a `board_cast`). The board is that search's, on
    its engine's leaf: planned within the wallet for its plan chart
    (`ondemand.shared_plan_chart`) and judged on every chart, else developed for the cast
    (`parallel_refine.shared_sings`); the figures are `song`'s chart's on it.

    `objective` (required) "max": the row is of a search ranked by Max; its plan within the wallet
    is then the one made and judged for the Max, as that search planned it (a shared board's
    too), and every figure is read at the slot order best for the Max -- a common setup's or a
    shared board's as stated. `fixed_order`: at `member_order`, whatever the figure's best order (a
    Challenge Live row whose best order has not the Unit Score to start).

    `planner` (the row's own): who bought its plan within the wallet, where it is not `joint_plan`.

    `want_plan`: the answer also has `served_plan`, the plan within the wallet its figures are read on; given
    back as `served_plan`, the row is read on it and not on the plan this process would solve, which is
    another one where the search bought again from its first (`materials_plan.plan_again`). One that breaks
    a rule of the request is not used: the row is planned here, and `plan_refused` says why."""
    import connect_exact  # noqa: PLC0415

    from hbuilder.solver import objective as obj  # noqa: PLC0415

    by_max = obj.parse(objective).by_max
    chart = None
    sings = None
    judge_charts = None
    # the planner's id of the row's chart (`materials_plan.chart_song`): a HARD row's plan is
    # valued on HARD, as the search planned it
    plan_song, judge_difficulty = _chart_song(song, difficulty), difficulty
    if shared_board is not None:
        built, chart, plan_song, sings, judge_charts = _shared_board(
            basis, song, difficulty, shared_board, assumptions, play
        )
        judge_difficulty = _rating_engine_difficulty()
        # the merged search scores the plain develop (no activation refinement)
        refine = False
    else:
        built = _leaf_inputs(basis, song, difficulty, assumptions, play)
    base = built
    for_max = False
    own_setup = None
    if common_board is not None:
        # the setup as the request's pins keep it: its figures and its bench are that one's
        common_board = pinned_common(built["ctx"], common_board, member_ids, leader_id)
    if common_board is not None and song_setup:
        import song_table  # noqa: PLC0415

        common_board, own_setup = song_table.song_board(
            built, chart or built["chart"], leader_id, member_ids, objective, common_board, assumptions
        )
        planned_better = (
            assumptions is not None
            and assumptions.replan
            and _planned_is_better(
                built,
                built["chart"],
                leader_id,
                member_ids,
                plan_song,
                assumptions,
                judge_difficulty,
                objective,
                common_board,
            )
        )
        own_setup["planned"] = planned_better
        if planned_better:
            # the row of a search of this song: its plan, its cost and its cards, read below
            own_setup.update(own=True, nodes=True, moved=[])
            common_board, refine = None, False
    if common_board is not None:
        built = dict(built, ctx=common_context(built["ctx"], common_board, member_ids, leader_id))
        refine = False
    refused: list[str] = []
    wallet_plan: dict[str, Any] | None = None  # the plan within the wallet, as `served_plan` gives it
    if common_board is None and assumptions is not None and assumptions.replan:
        # the row was ranked on its plan WITHIN THE WALLET (`materials_plan`): the
        # same plan, the same off-team boards, scored by the same leaf
        from hbuilder.solver.parallel_refine import plan_context  # noqa: PLC0415

        planned, optimal, for_max = _wallet_plan(
            built,
            leader_id,
            member_ids,
            plan_song,
            assumptions,
            judge_difficulty,
            judge_charts,
            objective,
            served=served_plan,
            refused=refused,
            tables=_from_tables(planner, basis, assumptions, play),
        )
        built = dict(built, ctx=plan_context(built["ctx"], planned[0], planned[1]))
        whole_plan = planned[2]
        wallet_plan = {"whole": planned[2], "optimal": optimal is True}
        # a plan that states its Connect cards: the bench's are the plan's own, card by card
        stated_cards = any(v.get("dealt") for v in planned[0].values())
        # a planned board is scored on each chart's own cast, as the search scores it
        sings = None
    else:
        whole_plan = optimal = None  # type: ignore[assignment]
        stated_cards = False
    by_id = built["by_id"]
    missing = [c for c in (leader_id, *member_ids) if c not in by_id]
    if missing:
        raise KeyError(f"not in this basis' pool: {missing}")
    served_at = refine
    refine, dealt = connect_exact.dealt_level(refine)
    if dealt and whole_plan is None and shared_board is None:
        from hbuilder.solver.parallel_refine import plan_context  # noqa: PLC0415

        plan = _dealt_plan(built, chart or built["chart"], leader_id, member_ids, refine, objective)
        if plan is not None:
            # the row's develop with every Connect card stated, scored as the search scored it
            built = dict(built, ctx=plan_context(built["ctx"], plan[0], plan[1]))
            whole_plan, stated_cards = plan[2], True
    team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
    out = leaf_detail(
        built,
        team,
        refine=refine,
        want_distribution=want_distribution,
        want_timeline=want_timeline,
        member_order=member_order,
        chart=chart,
        as_is=as_is,
        keep_law=keep_law,
        want_notes=want_notes,
        pace=pace,
        # a row ranked by Max plays the order that is best for the Max: on the plan made for
        # the Max, on its developed board when nothing is planned within the materials, and on
        # boards stated whole (a common setup, a shared board) as the search rated them
        max_order=by_max,
        sings=sings,
        # a Highlight pool's setup states its slot order too (`pool_board`)
        at_order=(common_board or {}).get("order") or (member_order if fixed_order else None),
    )
    if dealt and whole_plan is not None:
        out["refined"] = served_at
    if shared_board is not None or plan_song != song:
        # the chart the board was planned for (a shared board's song; a chart other than
        # EXPERT): the whole-account plan view re-plans it
        out["plan_song"] = plan_song if whole_plan is not None and not dealt else None
    if whole_plan is not None and not dealt:
        out["plan_optimal"] = optimal  # False: a solve stopped on the solver's node limit
        out["bench_nodes"] = bench_nodes(whole_plan, team)
    if whole_plan is not None and stated_cards:
        out.update(
            common_bench(
                built["ctx"], {"bench_slots": {c: v.get("slots") or {} for c, v in whole_plan.items()}}, team
            )
        )
    if as_is and common_board is not None and common_board.get("bench_nodes") is not None:
        # a common row within the wallet: the cost of the setup it carries, every board (the
        # team's nodes and the plan's off-team ones), the same for every song
        out["plan_cost"] = _common_cost(common_board, built["ctx"])
    if common_board is not None:
        # the detail scored the setup as stated, with nothing dealt: the bench's Connect cards
        # are the setup's own, card by card
        out.update(common_bench(built["ctx"], common_board, team))
    if own_setup is not None:
        out["song_setup"] = own_setup
    if common_board is not None and "plan_optimal" in common_board:
        # False: a solve of the plan the setup is bought from stopped on the solver's node limit
        out["plan_optimal"] = common_board["plan_optimal"]
    if refused:
        out["plan_refused"] = refused[0]
    if as_is and whole_plan is not None:
        # the cost of the WHOLE plan: its off-team resets are refunds the team spends
        out["plan_cost"] = _whole_plan_cost(whole_plan, built["ctx"])
        if want_plan and wallet_plan is not None:
            out["served_plan"] = wallet_plan
        if want_reset_price and (out["plan_cost"].get("resets") or 0) > 0:
            out["reset_price"] = reset_price(
                base,
                team,
                plan_song,
                assumptions,  # type: ignore[arg-type]
                refine=refine,
                # a row planned for the Max is priced on its Max, as it is ranked
                current=(out["plan_cost"]["resets"], out["song_max"] if for_max else out["song_est"]),
                chart=chart,
                for_max=for_max,
                plan=functools.partial(
                    _wallet_plan,
                    base,
                    leader_id,
                    member_ids,
                    plan_song,
                    assumptions,  # type: ignore[arg-type]
                    judge_difficulty,
                    judge_charts,
                    objective,
                ),
            )
    return out


def bench_nodes(whole: Mapping, team: Team) -> dict[str, list[str]]:
    """`{chr: nodes}` of every board off the team in a plan within the materials (`{chr: {"nodes"}}`,
    every board): what a row's score needs there beside its six boards, in the shape of a
    `common_board.payload`'s."""
    team_chrs = {_chr(c) for c in (team.leader, *team.members)}
    return {c: sorted(v.get("nodes") or ()) for c, v in sorted(whole.items()) if c not in team_chrs}


def common_bench(ctx, data: Mapping, team: Team) -> dict:
    """`bench_slots` and `bench_sockets` of a row on its common setup (`common_board.payload`):
    the card the setup puts in every off-team socket. `bench_slots` is the whole bench (`{chr:
    {socket: card}}`, a board with no card `{}`), as the board view takes it; `bench_sockets`
    lists each card with its multiplier (`1 + permil / 1000` of the card). With `bench_nodes` in the
    setup (bought within the wallet) those off-team boards' nodes too. Raises if the setup's
    deal breaks a pin `ctx` holds (`connect_exact.pinned_setup`)."""
    team_chrs = {_chr(c) for c in (team.leader, *team.members)}
    if "team" in data:
        import connect_exact  # noqa: PLC0415

        if connect_exact.pinned_setup(ctx, data, team.leader.id, [m.id for m in team.members])[1]:
            raise ValueError("the setup's Connect deal moved a pinned card")
    slots = {
        str(c): {str(s): str(card) for s, card in (v or {}).items() if card}
        for c, v in (data.get("bench_slots") or {}).items()
        if str(c) not in team_chrs
    }
    whole: dict[str, dict[str, str]] = {
        c: {} for c in (getattr(ctx, "bench_sockets", None) or {}) if c not in team_chrs
    }
    whole.update(slots)
    cards = ctx.connect_cards or {}
    names = ctx.name_by_chr or {}
    return {
        **({"bench_nodes": data["bench_nodes"]} if data.get("bench_nodes") is not None else {}),
        "bench_slots": dict(sorted(whole.items())),
        "bench_sockets": [
            {
                "chr": c,
                "holomem": names.get(c),
                "socket": socket,
                "card": card,
                "multiplier": round(1.0 + cards[card][1] / 1000.0, 3) if card in cards else None,
                "value": None,
            }
            for c in sorted(slots)
            for socket, card in sorted(slots[c].items())
        ],
    }


def common_context(ctx, data: Mapping, member_ids: Sequence[str], leader_id: str):
    """`ctx` with a row's common setup stated (`common_of`, `stated_context`)."""
    from hbuilder.solver import common_board as cb  # noqa: PLC0415

    return cb.stated_context(ctx, common_of(ctx, data, member_ids, leader_id))


def pinned_common(ctx, data: Mapping, member_ids: Sequence[str], leader_id: str) -> Mapping:
    """A row's common setup (`common_board.payload`) with its deal keeping the pins the Connect
    cards of `ctx` hold: repaired where it breaks one (`connect_exact.pinned_setup`), a setup the
    row was served on before the pins were asked included. `data` itself without a pin."""
    import connect_exact  # noqa: PLC0415

    return connect_exact.pinned_setup(ctx, data, leader_id, member_ids)[0]


def common_of(ctx, data: Mapping, member_ids: Sequence[str], leader_id: str):
    """The `CommonBoard` of a row's `common_board.payload`: the team's boards and every socket's
    card as the row names them; a payload with `bench_nodes`
    (a plan within the wallet that re-planned bench boards) brings those boards too, built as the
    plan builds them (`materials_plan.bench_from_plan`), with the sockets they buy unlocked. The
    deal as `data` states it: a caller that serves a setup repairs it first (`pinned_common`)."""
    from hbuilder.solver import common_board as cb  # noqa: PLC0415

    bench = bench_open = None
    if data.get("bench_nodes"):
        import materials_plan  # noqa: PLC0415

        team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
        nodes = {str(c): [str(n) for n in v] for c, v in data["bench_nodes"].items()}
        bench = materials_plan.bench_from_plan({c: {"nodes": v} for c, v in nodes.items()}, team_chrs)
        bench_open = {
            c: frozenset(v or {}) for c, v in (ctx.bench_sockets or {}).items() if c not in team_chrs
        }
        for c, v in nodes.items():
            bench_open[c] = frozenset(n for n in v if n.startswith("S"))
    return cb.from_payload(data, bench, bench_open)


def _rating_engine_difficulty() -> str:
    import rating_mode  # noqa: PLC0415

    return rating_mode.ENGINE_DIFFICULTY


def _shared_board(
    basis: str, song: str, difficulty: str, shared: Mapping, assumptions, play
) -> tuple[dict, SongChart, str, Any, tuple[int, ...]]:
    """`(leaf, chart, plan song, sings, judge charts)` of a row on ONE board for several
    charts (`two_stage_detail`'s `shared_board`), built as the merged search's engine is:
    its leaf at the engine's difficulty, every chart from `charts_all.json`, the board cast,
    one board for all of them. `chart`: `song`'s chart among them; `sings`: the cast the
    board is developed for; the plan's judge scores each song's first chart, the one the search
    ranks and plans the team on (`Engine.search_merged`): its other difficulty is only rated."""
    import leaf_inputs  # noqa: PLC0415
    import ondemand  # noqa: PLC0415

    from hbuilder.domain.board_plan import SongCast  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import shared_sings  # noqa: PLC0415

    keys = tuple(str(k) for k in shared.get("charts") or ())
    if not keys:
        raise ValueError("shared_board names no chart")
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")).charts  # charts_all.json
    missing = [k for k in keys if k not in library]
    if missing:
        raise KeyError(f"no chart on disk for {', '.join(missing)}")
    key = f"{song}/{difficulty}"
    if key not in keys:
        raise ValueError(f"{key} is not one of the shared board's charts")
    charts = tuple(library[k] for k in keys)
    cast = SongCast(frozenset(str(c) for c in shared.get("cast") or ()), str(shared.get("scope") or ""))
    built = _leaf_inputs(basis, None, _rating_engine_difficulty(), assumptions, play)
    ctx = dataclasses.replace(built["ctx"], charts=charts, board_per_chart=False, board_cast=cast)
    plan_song = _chart_song(ondemand.shared_plan_chart(keys, charts, cast))
    first_of: dict[str, int] = {}
    for k, c in enumerate(charts):
        first_of.setdefault(c.music_id, k)
    return (
        dict(built, ctx=ctx),
        charts[keys.index(key)],
        plan_song,
        shared_sings(ctx),
        tuple(sorted(first_of.values())),
    )


# ---------------------------------------------------------------------------
# a Highlight row on the WHOLE pool: one board, one slot order
# ---------------------------------------------------------------------------
def _pool_songs(
    songs: Sequence[str], difficulty: str, max_level: int | None
) -> tuple[list[str], dict[str, SongChart]]:
    """`(music ids, {music id: its chart})` of a Highlight pool: each song at its hardest chart up to
    `max_level` (`ChartLibrary.up_to`; None: at `difficulty`), or at the chart its entry names
    (`"<music>/<DIFFICULTY>"`: the search played it at its other one). A song with no such chart is
    left out, never taken at another."""
    import leaf_inputs  # noqa: PLC0415

    named = dict(s.split("/", 1) for s in songs if "/" in s)
    every = (
        leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")) if named or max_level is not None else None
    )
    library = (
        leaf_inputs.chart_library(leaf_inputs.charts_path(difficulty)).at(difficulty)
        if max_level is None
        else every.up_to(max_level)  # type: ignore[union-attr]
    )
    by_music = {c.music_id: c for c in library if c.music_id not in named}
    for music_id, chart_difficulty in named.items():
        chart = every.get(music_id, chart_difficulty)  # type: ignore[union-attr]
        if chart is not None:
            by_music[music_id] = chart
    return [s.split("/", 1)[0] for s in songs], by_music


def _pool_weights(charts: Sequence, event_songs: Sequence[str]) -> list[float]:
    """Each chart's chance in the Highlight draw (`marathon.highlight_weights`: the chapter's
    `event_songs` favoured), uniform when it gives None."""
    from hbuilder.domain.marathon import highlight_weights  # noqa: PLC0415

    events = set(event_songs)
    w = highlight_weights([c.music_id in events for c in charts])
    return w if w is not None else [1.0 / len(charts)] * len(charts)


def _pool_multi_figures(
    team: Team, charts: Sequence, cfg_board: ScoringConfig, order, weighted: float, weights: Sequence[float]
) -> dict:
    """`multi_figures` for a pool row: its mean over the pool (the draw's, `weights`) split at
    the row's one slot order and board."""
    from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT  # noqa: PLC0415
    from hbuilder.domain.song_rank import score_team_at_order  # noqa: PLC0415

    weight = cfg_board.fever_weight
    cfg_plain = dataclasses.replace(cfg_board, fever_weight=0.0)
    plain = sum(w * score_team_at_order(team, c, cfg_plain, order) for c, w in zip(charts, weights))
    fever = (weighted - plain) / weight
    return {
        "fever_weight": weight,
        "song_est_solo": plain,
        "fever_score": fever,
        "multi_score": plain + FEVER_BONUS_COEFFICIENT * fever,
    }


def _common_order(
    team: Team, charts: Sequence, cfg_board, weights: Sequence[float], stated: Sequence[str] | None = None
) -> tuple[tuple[str, ...], float, list]:
    """The ONE slot order with the best mean over `charts` on `cfg_board`, each chart
    weighted by its chance in the draw (`weights`, adding up to 1; `song_rank.score_team_orders`,
    the scorer's reference walk: exact), that mean, and `[(music_id, total at that order, the
    chart's own best)]`. Ties: the first order the walk reaches, as the scorer's own
    tie-break. `stated`: the order the row's setup plays, which is then the one."""
    from hbuilder.domain.song_rank import score_team_orders  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean  # noqa: PLC0415

    if stated is not None:
        import pool_board  # noqa: PLC0415

        scorer, order = pool_board.Scorer(team, cfg_board), tuple(stated)
        rows = [(c.music_id, scorer.score(c, order).total_score, scorer.score(c).total_score) for c in charts]
        # added as the search adds the row's mean (`parallel_refine.chart_mean`)
        uniform = all(w == weights[0] for w in weights)
        return order, chart_mean([at for _m, at, _own in rows], None if uniform else weights), rows

    per = [(c.music_id, score_team_orders(team, c, cfg_board)) for c in charts]
    sums: dict = {}
    for (_m, totals), w in zip(per, weights):
        for order, total in totals.items():
            sums[order] = sums.get(order, 0.0) + w * total
    best = None
    for order, total in sums.items():
        if best is None or total > sums[best]:
            best = order
    return best, sums[best], [(m, tot[best], max(tot.values())) for m, tot in per]  # type: ignore[return-value,index]


def _pool_max_order(
    team: Team, charts: Sequence, cfg_board, weights: Sequence[float], stated: Sequence[str] | None = None
) -> tuple[tuple[str, ...], float, float, list]:
    """`_common_order` for a row ranked by Max: the ONE slot order with the best mean of the Max (every
    ACTIVE fires) over `charts` (`stated`: the row's own), that Max mean, the expectation's mean there
    and `[(music_id, the expectation at that order, the chart's own best expectation)]`, each mean the
    draw's (`weights`), as `pool_board.settle(by_max=True)` adds them."""
    import pool_board  # noqa: PLC0415

    from hbuilder.domain.song_rank import score_team_orders  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean  # noqa: PLC0415

    fires = dataclasses.replace(cfg_board, active_all_fire=True)
    if stated is not None:
        order = tuple(stated)
        tops = [score_team_ceiling(team, c, cfg_board, order) for c in charts]
    else:
        per = [score_team_orders(team, c, fires) for c in charts]
        sums: dict = {}
        for totals, w in zip(per, weights):
            for at, total in totals.items():
                sums[at] = sums.get(at, 0.0) + w * total
        walked: tuple[str, ...] | None = None
        for at, total in sums.items():  # ties: the first order the walk reaches
            if walked is None or total > sums[walked]:
                walked = at
        assert walked is not None
        order = walked
        tops = [totals[order] for totals in per]
    scorer = pool_board.Scorer(team, cfg_board)
    rows = [(c.music_id, scorer.score(c, order).total_score, scorer.score(c).total_score) for c in charts]
    uniform = all(w == weights[0] for w in weights)
    drawn = None if uniform else weights
    return order, chart_mean(tops, drawn), chart_mean([at for _m, at, _own in rows], drawn), rows


def pool_detail(
    basis: str,
    songs: Sequence[str],
    difficulty: str,
    leader_id: str,
    member_ids: Sequence[str],
    *,
    assumptions: Assumptions | None = None,
    refine: bool = True,
    play: tuple[str, bool] | None = None,
    event_songs: Sequence[str] = (),
    max_level: int | None = None,
    common_board: Mapping | None = None,
    objective: str,
) -> dict:
    """The Highlight pool's "whole pool" view of a row: the best team order in general
    and boards optimised for the whole pool, rather than per song. The song is drawn
    after the team is set, so ONE board and ONE slot order play every song. Returns the
    mean over `songs` at the slot order best summed over them, on the board that
    maximises that mean among:

    * a row carrying its setup (`common_board`, `pool_board.plan_pool`): that board and slot order,
      so the mean is the row's own score;
    * boards as they are: the account's, the only one;
    * developed boards: each singer context's develop (the boards the search scores the
      pool on) and, with `refine`, the best of them with its activation nodes re-chosen
      on the score summed over the WHOLE pool (`develop_refined_team`).

    The best of these candidates, not a proof of the best board; every score is exact. On a
    23-song pool (account, developed boards, top 3 rows) the refined board at the one order
    is +0.3..+1.9 % over the search's per-song mean, the unrefined candidates -4.1..-6.1 %.

    Every mean and sum over the pool is the draw's: the chapter's `event_songs` weighted as
    the search weights them (`_pool_weights`). `max_level`: each song at its hardest chart
    up to that level (`ChartLibrary.up_to`), as the search took it; None: at `difficulty`. A song the
    search played at its other chart is named with it (`"<music>/<DIFFICULTY>"`).

    `objective` (required) "max", a row ranked by Max: the slot order and the board are the ones with
    the best mean of the Max (every ACTIVE fires), served as `song_max`, `song_est` the expectation
    there (`_pool_max_order`)."""

    from hbuilder.solver import objective as obj  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import (  # noqa: PLC0415
        RefinePool,
        develop_refined_team,
        develop_team,
        objective_leaf,
        song_cast,
    )

    songs = [str(s) for s in songs if s]
    if not songs:
        raise ValueError("no pool songs")
    songs, by_music = _pool_songs(songs, difficulty, max_level)
    built = _leaf_inputs(basis, songs[0], difficulty, assumptions, play)
    charts = [by_music[m] for m in songs if m in by_music]
    if not charts:
        raise ValueError(f"no chart of the pool loads at {difficulty}")
    weights = _pool_weights(charts, event_songs)
    by_id = built["by_id"]
    missing = [c for c in (leader_id, *member_ids) if c not in by_id]
    if missing:
        raise KeyError(f"not in this basis' pool: {missing}")
    team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
    team_chrs = {_chr(c) for c in (team.leader, *team.members)}
    # the pool's singer contexts on this team (the search's board key), commonest first
    key_of = lambda c: (frozenset(team_chrs & set(c.singers or ())), c.singer_type)  # noqa: E731
    rep_of: dict = {}
    for c in charts:
        rep_of.setdefault(key_of(c), c)
    reps = [rep_of[k] for k, _n in Counter(key_of(c) for c in charts).most_common()]
    ctx0 = built["ctx"]
    cands: list[tuple[str, Any, Any, Any]] = []  # (label, plan song, ctx, developed team)
    with RefinePool(ctx0, workers=1) as helper:
        tree_for, budget_for = helper._tree_for, helper._budget_for
        if common_board is not None:
            common_board = pinned_common(ctx0, common_board, member_ids, leader_id)
            ctx = common_context(ctx0, common_board, member_ids, leader_id)
            cands.append(
                (
                    "one setup for the whole pool, planned within your materials"
                    if "bench_nodes" in common_board
                    else "one setup for the whole pool",
                    None,
                    ctx,
                    develop_team(ctx, team, tree_for, budget_for, None, sings=False),
                )
            )
        elif assumptions is not None and assumptions.replan:
            raise ValueError("a Highlight row planned within the materials needs its common_board")
        elif ctx0.board_state is not None:
            cands.append(
                (
                    "your boards as they are",
                    None,
                    ctx0,
                    develop_team(ctx0, team, tree_for, budget_for, None, objective=objective),
                )
            )
        else:
            seen: set = set()
            for rep in reps:
                bt = develop_team(
                    dataclasses.replace(ctx0, charts=(rep,)),
                    team,
                    tree_for,
                    budget_for,
                    rep,
                    refine=False,
                    objective=objective,
                )
                key = json.dumps(board_state_of(bt), sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    cands.append(("the board developed for one song of the pool", rep.music_id, ctx0, bt))
            if refine:
                # the pool's score by what the row is ranked by, which its activation nodes are chosen on
                cfg_ranked = objective_leaf(ctx0, objective).cfg

                def pool_sum(board):
                    cfg_b = dataclasses.replace(cfg_ranked, board=board)
                    return sum(
                        w * score_team_on_chart(team, c, cfg_b).total_score for c, w in zip(charts, weights)
                    )

                top = max(cands, key=lambda cd: pool_sum(cd[3].board))
                bt = develop_refined_team(
                    team,
                    ctx0.cfg,
                    pool_sum,
                    sings=song_cast(by_music[top[1]]),
                    tree_for=tree_for,
                    budget_for=budget_for,
                    node_effect_ids=ctx0.node_effect_ids,
                    skilltree=ctx0.skilltree,
                    connect_cards=ctx0.connect_cards,
                    bench_characters=ctx0.bench_characters,
                    name_by_chr=ctx0.name_by_chr,
                    plan_cache=None,
                    bench_sockets=ctx0.bench_sockets,
                    all_fire=obj.parse(objective).by_max,
                )[0]
                cands = [
                    top,
                    (
                        "a board developed for the pool, its activation nodes chosen on every song",
                        top[1],
                        ctx0,
                        bt,
                    ),
                ]
        budget = {_chr(c): budget_for(c) for c in (team.leader, *team.members)}
    by_max = obj.parse(objective).by_max
    best = None
    song_max: float | None = None
    for label, song, ctx, bt in cands:
        cfg_board = dataclasses.replace(ctx.cfg, board=bt.board)
        stated = (common_board or {}).get("order")
        if by_max:
            order, ranked, mean, per = _pool_max_order(team, charts, cfg_board, weights, stated)
        else:
            order, mean, per = _common_order(team, charts, cfg_board, weights, stated)
            ranked = mean
        if best is None or ranked > best[0]:
            best = (ranked, label, mean, order, per, song, ctx, bt, cfg_board)
    ranked, label, mean, order, per, song, ctx, bt, cfg_board = best  # type: ignore[misc]
    check_pins(ctx, team, bt, built.get("pins"))
    if by_max:
        song_max = ranked
    cfg_off = dataclasses.replace(ctx.cfg, board=None)
    out: dict[str, Any] = {
        "pool": True,
        "song_est": mean,
        "member_order": list(order),
        "per_song": [
            {"music_id": m, "score": s, "own_order_best": b, "weight": w}
            for (m, s, b), w in zip(per, weights)
        ],
        "own_order_mean": sum(w * b for (_m, _s, b), w in zip(per, weights)),
        "board_from": label,
        "plan_song": song if ctx0.board_state is None and common_board is None else None,
        "candidates": len(cands),
        "charts": len(charts),
        "lost": [m for m in songs if m not in by_music],
        **({"song_max": song_max} if song_max is not None else {}),
    }
    if cfg_board.fever_weight:
        out.update(_pool_multi_figures(team, charts, cfg_board, order, mean, weights))
    out.update(unit_score_block(team, cfg_board, cfg_off, list(order), chart=None))
    by_card = {c.id: c for c in (team.leader, *team.members)}
    out.update(
        {
            "board_state": board_state_of(bt),
            "bench_slots": _bench_slots(ctx, team, bt.sockets),
            "points": {
                c: sum(p.spent for cid, p in bt.plan.per_character.items() if _chr(by_card[cid]) == c)
                for c in budget
            },
            "points_max": budget,
        }
    )
    if common_board is not None:
        out.update(common_bench(ctx, common_board, team))
        if "bench_nodes" in common_board:
            out["plan_optimal"] = common_board.get("plan_optimal")
            out["plan_cost"] = _common_cost(common_board, ctx)
    return out


# the plans `reset_price` compares the row's own with: (label, plan option overrides)
RESET_PRICE_POINTS = (
    ("No resets", {"max_resets": 0, "reset_min_gain": 0.0}),
    ("Each reset earns 0.2 %", {"max_resets": None, "reset_min_gain": 0.002}),
    ("Each reset earns 0.05 %", {"max_resets": None, "reset_min_gain": 0.0005}),
)


def reset_price(
    built: Mapping,
    team: Team,
    song: str,
    assumptions: Assumptions,
    *,
    refine: bool | int,
    current: tuple[int, float],
    chart: SongChart | None = None,
    for_max: bool,
    plan: Callable[..., tuple[tuple, bool | None, bool]],
) -> dict:
    """What the row's resets BUY: the same team re-planned within the wallet with
    fewer resets (none; only those earning 0.2 % / 0.05 % of the score each), every
    plan scored by the same leaf as the row. `current` = the row's `(resets, score)`.
    `song`: the song the plans are made for; `chart`: the chart they are scored on
    (default the leaf's own: a shared board is planned for one song, scored on another).
    Rather than a reset COUNT cap, this shows the price of each step, so the
    user can see that the last resets often buy almost nothing (e.g. one m0342
    team: 64 resets 1,909,985; 45 at 0.05 % -0.43 %; 0 resets -6.8 %). `for_max`: the row
    is ranked by Max on a plan made for the Max; every plan here is made for it too and
    scored by its Max. `plan(override=options)`: the row's own plan (`_wallet_plan`) with other
    options. Every point is planned that way: a plan with no judge (`plan_for` alone) is another
    planner's, and the difference would read as the price of the resets."""
    points: list[dict[str, Any]] = [
        {
            "label": "This plan",
            "resets": int(current[0]),
            "score": float(current[1]),
            "hologold": int(current[0]) * RESET_HOLOGOLD,
        }
    ]
    base = assumptions.plan_opts("max" if for_max else "expected")
    for label, override in RESET_PRICE_POINTS:
        opts = {**base, **override}
        if opts == base:
            continue
        optimal: bool | None
        try:
            planned, optimal, _for_max = plan(override=override)
        except ValueError:  # the wallet cannot fund it
            planned, optimal = None, None
        if planned is None:
            points.append(
                {
                    "label": label,
                    "resets": None,
                    "score": None,
                    "hologold": None,
                    "reason": "the wallet cannot fund it",
                }
            )
            continue
        from hbuilder.solver.parallel_refine import plan_context  # noqa: PLC0415

        b = dict(built, ctx=plan_context(built["ctx"], planned[0], planned[1]))
        est = leaf_detail(b, team, refine=refine, as_is=False, chart=chart, max_order=for_max)[
            "song_max" if for_max else "song_est"
        ]
        current_state = json.loads(CAPTURED_BOARD.read_text("utf-8"))
        n = sum(
            len(
                set((current_state.get(c) or {}).get("nodes") or ())
                - set(v.get("nodes") or ())
                - {START_NODE}
            )
            for c, v in planned[2].items()
        )
        points.append(
            {
                "label": label,
                "resets": n,
                "score": float(est),
                "hologold": n * RESET_HOLOGOLD,
                "plan_optimal": optimal,
            }
        )
    points.sort(key=lambda r: (r["resets"] is None, -(r["resets"] or 0)))
    return {
        "points": points,
        "basis": "each plan re-solved within your cubes and hexas and scored by the row's own leaf",
    }


def load_ranks(holo: Path) -> dict:
    """The grade thresholds from the master (`main_LiveDeckEvaluationRank.json`
    for the Unit Score, `main_LiveScoreEvaluationRank.json` for a song score,
    by group; songs name their group in `main_Music.json`), all under `holo`
    (`dumps/holodori`)."""

    def read(name):
        try:
            return json.loads((holo / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    deck = read("main_LiveDeckEvaluationRank.json")
    score = read("main_LiveScoreEvaluationRank.json")
    music = read("main_Music.json")
    if not deck or not score:
        return {
            "available": False,
            "reason": "dumps/holodori/main_Live*EvaluationRank.json not on disk (run refresh_all.py)",
        }

    def grade(letter: str, plus: int) -> str:
        return letter if not plus else (f"{letter}+" if plus == 1 else f"{letter}+{plus}")

    unit: list[dict[str, Any]] = []
    for r in deck:
        d = r.get("data") or {}
        letter = str(d.get("type") or "").rsplit("_", 1)[-1]
        plus = int(r.get("plus") or 0)
        unit.append(
            {
                "grade": grade(letter, plus),
                "letter": letter,
                "plus": plus,
                "threshold": int(d.get("threshold") or 0),
                "order": int(d.get("order") or 0),
            }
        )
    unit.sort(key=lambda g: g["order"])
    groups: dict[str, list] = {}
    for r in score:
        d = r.get("data") or {}
        letter = str(d.get("evaluationRankType") or "").rsplit("_", 1)[-1]
        plus = int(r.get("plus") or 0)
        groups.setdefault(str(r.get("group_id")), []).append(
            {
                "grade": grade(letter, plus),
                "letter": letter,
                "plus": plus,
                "threshold": int(d.get("score") or 0),
            }
        )
    for rows in groups.values():
        rows.sort(key=lambda g: g["threshold"])
    single: Counter[str] = Counter()
    exceptions: dict[str, str] = {}
    for m in music or []:
        g = (m.get("data") or {}).get("singleLiveScoreEvaluationRankGroupId") or m.get(
            "singleLiveScoreEvaluationRankGroupId"
        )
        if g:
            single[g] += 1
    default_single = single.most_common(1)[0][0] if single else "live_score_rank-s001"
    for m in music or []:
        d = m.get("data") or m
        g = d.get("singleLiveScoreEvaluationRankGroupId")
        mid = d.get("id") or m.get("id")
        if g and g != default_single and mid:
            exceptions[str(mid)] = g
    return {
        "available": True,
        "unit_score": unit,
        "song": {"default_group": default_single, "groups": groups, "exceptions": exceptions},
        "source": "master main_LiveDeckEvaluationRank.json / main_LiveScoreEvaluationRank.json "
        "; a song's group is Music.singleLiveScoreEvaluationRankGroupId",
        "rule": "a grade applies at score >= threshold; the lowest grade has threshold 0",
    }
