"""The optimiser on demand: one song's best teams searched when asked, no cache.

A new card or song is data and needs no rebuild:

* an `Engine` per (basis, difficulty) keeps a `RefinePool` over every chart of that difficulty
  alive between requests (pool start and leaf inputs, ~2 s, are paid once; a refresh changes
  the inputs' key and the next request rebuilds it);
* a request runs `joint_search.search` — the leader chosen inside the search — on the song's
  own chart (`chart_indices=(song,)`), then re-scores the best teams with the activation
  refinement;
* the last answer for the same song and filters is kept in memory as seeds for the next
  request (a hint: every number served is computed in this request). Nothing here writes to
  disk.

`payload` carries `scope`, `ranking`, `rows`, ...; `state` is always "fresh".
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from numbers import Integral
from typing import TYPE_CHECKING, Any

from hbuilder import paths

if str(paths.REFRESH_DIR) not in sys.path:
    sys.path.insert(0, str(paths.REFRESH_DIR))
DUMPS = paths.DUMPS

import chart_check  # noqa: E402
import joint_search  # noqa: E402
import leaf_inputs  # noqa: E402
import song_table  # noqa: E402
import two_stage  # noqa: E402

from hbuilder.domain import song as song_domain  # noqa: E402
from hbuilder.domain.collection import parse_power_up  # noqa: E402
from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT  # noqa: E402
from hbuilder.solver import members_first  # noqa: E402
from hbuilder.solver import objective as obj  # noqa: E402
from hbuilder.solver.parallel import default_workers  # noqa: E402
from hbuilder.solver.parallel_refine import IDLE_CLOSE_S, SEARCH, RefinePool, SharedPool  # noqa: E402

if TYPE_CHECKING:
    from hbuilder.domain.card import Card
    from hbuilder.domain.collection import AccountBonuses
    from hbuilder.solver.parallel_refine import RefineContext

# The served ranking with the activation refinement is the best REFINE_HEAD teams of the
# search, every one refined, in refined order (~0.04 s a team). Refining only a few near the
# best would serve the rest at plain values beside refined ones (refinement gains 0-3.3 %,
# mean ~0.5 %; plain teams ranked in the 50s-70s can refine into the top 10).
# They are chosen from the search's best COUNTS_FUNNEL (30 a worker) by a cheap estimate of
# their frequency node counts, not by the plain value (`_count_funnel`)
COUNTS_FUNNEL = 480
REFINE_HEAD = 100
# Refined teams within COUNTS_MARGIN of the best (at most COUNTS_HEAD, two per worker) are
# refined again over every combination of the members' activation-frequency node counts
# (level 2, `board_refine.refine_cooldown_counts`, ~0.5 s a team): two members each dropping a
# frequency node can gain where either drop alone loses, which move-by-move refinement never
# reaches. Its gain on 16 top teams of four songs is 0-1.26 %, hence the margin.
COUNTS_HEAD = 32
COUNTS_MARGIN = 0.015
# Every row served gets level 2 as well, and so does every refined team below the last row served
# by at most COUNTS_ROWS_MARGIN (`counted_rows`): level 2 gains up to ~1.4 % on rows far below the
# best, so a row served at level 1 shows less than its board is worth and in another place, beside
# rows served at their best. On 14 searches (EXPERT and HARD, account and maxed) a margin of 2 % is
# the smallest that serves the same 50, 20 and 5 rows as level 2 for every refined team; 3 % keeps
# room, and for 50 rows reaches nearly every refined team anyway
COUNTS_ROWS_MARGIN = 0.03
# On one song with planned boards (from scratch, or re-planned within the materials after the
# search) the search ranks every team by the LENS (`parallel_refine.lens_value`): the plain
# develop plus its best single-member frequency count drop. The plain value buys every
# frequency node and ranks some teams up to ~5 % low, so the set screen and leader model never
# propose them (holodori.best's #1 on m0001 ranks 1,754th by the plain value; the lens finds it
# on 3 of 3 seeds). The lens only orders: each served row is the refinement's value, its exact
# plain value or its exact plan within the materials
LENS_SEARCH = True
RANKING = 50  # teams served, best first (a true top N)
# a leader's next teams served with its best one (`rows[k]["alternatives"]`)
ALTERNATIVES = 4
# objective Max (Sort by Max, Holomem Rating): every served team is served on the board with
# the highest Max among the plain develop and the two activation refinements (level 1, level 2 =
# also the frequency counts), each chosen for the song's own chart, and the rows ranked by it. A
# team the plain Max ranks low can top the list on its best board (m0459 maxed: 4,818,851 from
# a team ranked by its plain develop below the expected search's best, 4,807,812). The best 100
# of the plain order get their best boards, not only the 50 served: a team the plain Max puts
# 52nd-57th can top the list on its board (5 of 21 #1s lost across repeats and filters, maxed)
MAX_BOARDS_HEAD = 100
ROWS = 8  # per-leader rows (each leader's best), the secondary view
HINTS = 20  # pairs kept per (song, filters) as the next request's seeds
# A one-song search (boards not re-planned) also serves EXTRA teams beside its own: the rows served
# before for the same request, those served under other filters that meet its own, and those served
# for the same request on the song's other chart. The search settles in one region, and a filter
# the #1 meets, a repeat or the other chart can send it to another where the #1 is never proposed.
# The extras never steer the search (its seeds stay its own hints), so every team the search alone
# would serve is still served at the same value, and they are worked out beside its head (refined,
# or given their best boards), not in its place: no row can be lower than the search alone serves.
# The newest HELD_REQUESTS requests' rows are kept per engine.
HELD_REQUESTS = 256
# By Max the search also climbs (`joint_search.climb`, on the search's own value) from its best
# SERVED_CLIMB rows, and the teams it finds above the last row shown join the rows as extras: the
# #1 can sit one swap away, never proposed (20 of 25 #1s that fell below the best known team
# reached it, none lower)
SERVED_CLIMB = 3
# The rows a one-song search served, per (basis, difficulty, request), for the same request on the
# song's other chart (its extras): the best team on EXPERT is a strong one on HARD. The newest
# SERVED_ACROSS_HELD requests are kept.
SERVED_ACROSS_HELD = 256
# The best boards of the newest BOARDS_HELD (team, chart, objective) per engine: a team's boards
# depend only on the team, its chart and the engine's pool, and the rows served before (the extras,
# a repeat's head) are given theirs again request after request
BOARDS_HELD = 20_000
_SERVED_ACROSS: dict[tuple, list[tuple[str, tuple[str, ...]]]] = {}
_SERVED_ACROSS_LOCK = threading.Lock()
_BOARDS_HELD_LOCK = threading.Lock()
# an engine's `held` (the rows its one-song requests served): two searches may end at once
_HELD_LOCK = threading.Lock()
# merged (Holomem Rating) searches: the rows served, and the teams re-planned song by song
# within the materials when each song keeps its own board (each costs one plan per song)
MERGED_ROWS = 5
MERGED_MAX_ROWS = 10  # the largest Rating request, independent of the displayed prefix
# In general (no song): the search ranks by the mean over this many charts
# (`two_stage.chart_sample`); the best GENERAL_RESCORE teams are then scored on every chart and
# only those full means are served
GENERAL_SAMPLE = 6
# ... except on a maxed account, where every singer node bought makes a team score ~4 % more
# on a song one of its holomems sings: 6 note-spread charts there never score the true #1
GENERAL_SAMPLE_BY_BASIS = {"maxed": 16}
# Bases whose single-difficulty In general search uses a FITTED sample
# (`two_stage.fitted_chart_sample`): SAMPLE_TRAIN random legal teams, scored on every chart once
# per engine, pick the FITTED_SAMPLE charts whose mean best tracks each team's full mean; a hill
# climb (`joint_search.climb`) then runs on the first GENERAL_WIDE of that selection from the
# search's best CLIMB_START teams (two tiers, like holodori.best's 2 / 6 pseudo-maps). On maxed
# EXPERT 8 fitted charts put every run within 0.08 % of the best known team in 16-19 s (6 leave
# some ~1 % low; 16 note-spread charts take 60-87 s). Not used with a level range (0/5 runs,
# the note sample 4/5, measured when a range took every chart of any difficulty in it) nor on
# the account (same answer, 29 s instead of 12 s)
GENERAL_FITTED = frozenset({"maxed"})
FITTED_SAMPLE = 8
GENERAL_WIDE = 24
CLIMB_START = 20
CLIMB_POLISH = 10
CLIMB_RESCORE = 100
# independent searches merged In general on the two-tier sample (maxed; each from its own
# seed; the song search and the account keep one). With the settle below, 2 starts reach the
# best known team in 5 of 6 seeds (40-58 s), 1 start in 3 of 6 (26-41 s)
GENERAL_STARTS = 2
# In general, after the full re-score: the climb again from its best SETTLE_FROM teams
# (on the wide sample), and its best SETTLE_RESCORE new teams re-scored on every chart
SETTLE_FROM = 3
SETTLE_RESCORE = 20
# ...and two-card moves: the best this many one-swaps of the climb's best team, paired
SETTLE_PAIR_MOVES = 20
# In general, the sample and wide-sample values a request has already scored are kept for the
# request and not sent to the workers again: each start and each climb keeps its own record of
# what it scored, and the second start asks again for 17-42 % of its teams, the settle for 95 %
# of the climb's. A team's score is a pure function of the team, so the numbers are the same
REQUEST_MEMO = True
SAMPLE_TRAIN = 300
SAMPLE_SEED = 20261022
GENERAL_RESCORE = 200
# ... and, whatever their place among those, the best LEADER_RESCORE teams of every leader whose
# best team is within LEADER_RESCORE_MARGIN of the sample's best. The sample orders one
# leader's own teams 0.2-0.6 % off the mean over every chart: a leader's best team by every
# chart stood 5th to 9th among her own by the sample (four leaders, three seeds), and below
# the sample's best 200 once the teams of two or three leaders fill them. A search with the
# leader pinned re-scores her best 200; this keeps the head of each leader's list in the
# unpinned search too
LEADER_RESCORE = 12
LEADER_RESCORE_MARGIN = 0.02
# In general is served on ONE setup of the account for every chart (`common_board`: the team's
# nodes and every socket's card, team and bench, the same on every chart), the setup a player
# keeps. Its candidates are the best COMMON_FUNNEL re-scored teams by the plain mean (the 20 best
# by their setup sit as deep as #96 there). Each gets a quick estimate of its setup's mean
# (`common_board.quick_common`: the setup made with one deal, its counts chosen and judged on
# COMMON_SAMPLE note-spread charts), and `common_board.adaptive_head` solves them in that order
# (`RefinePool.batch_common`) until the next one cannot reach the served rows.
# The bound `B / estimate - 1 <= COMMON_RATIO` the cut assumes for every candidate: the largest
# measured on two exhaustive maxed domains (252 teams, +0.91 %) plus 0.25 %. Under it the rows
# served are the best by B among the candidates; a candidate above it can be missed, and a team
# that is not a candidate is not looked at.
COMMON_RATIO = 0.0116
# The cut solves at least this many beyond the rows served
COMMON_EXTRA = 10
COMMON_FUNNEL = 200
COMMON_SAMPLE = 24
# A team's common setup (In general: `solve_setup`, or within the wallet the better of its two
# plans; a Holomem Rating team: `rating_setup`) is the same whenever the same team is asked on the
# same engine for the same objective (within the wallet: with the same plan and plan options; a
# rating: with the same records): half a second to several seconds of a worker each. An engine keeps this many, so a search asked again, or with another filter, solves
# only the teams it has not served yet.
SETUPS_HELD = 2048
# the refinement level of a row served on its common setup (`refined`)
COMMON = "common"
# In general the search scores a team on a chart SAMPLE, and a leader's score moves with the
# songs her holomem sings: a leader whose songs the sample holds scores more on it, against the
# mean over every chart, than one whose songs it leaves out (up to 1.7 % between two leaders on
# 16 of 185 charts, several times the gap between the best teams), so the search would settle
# on the leaders the sample happens to favour. That bias is the leader's own: the log of a
# team's full mean over its sample mean is a leader term plus a member-set term to within
# 0.04 % (268 teams). So each leader's sample scores are scaled by her factor, measured once
# per engine and sample on LEADER_REFERENCE random member sets scored under every leader on
# the sample and on every chart (`Engine.leader_factors`). Only what the search ranks by
# changes: every served number is a mean over every chart
LEADER_REFERENCE = 3
# In general the joint search seeds every leader region (`joint_search.search`'s `tilt_of`):
# an outfit that raises one stat leans its leader's best sets towards the members strong in
# that stat. A card's tilt is its share of the stat around the even third, at the log gain
# of a +100 % boost on a fifth of the set (0.75 / 5), times 3 so the seed leans into the stat;
# the exact leaf judges every seed
OUTFIT_TILT = 3 * 0.75 / 5
OUTFIT_STATS = ("performance", "technique", "sense")
# Boards planned within the account's own materials: the search's best this many teams are
# re-planned exactly within the wallet and re-scored (`materials_plan.py`). The ranking served
# is the re-planned teams: 20 shown plus room for a team the wallet cannot plan
REPLAN_CANDIDATES = 24
# In general, the best this many teams of the full re-score get one purchase within the wallet for
# every song (`Engine._general_within_materials`). That order is not the served one: of the ten best rows
# by the expectation one entered 35th, of the seven best by the Max one 35th; 24 teams lose up to 1.4 % at
# the seventh row by the Max, and 96 change no row above those
GENERAL_WALLET_TEAMS = 36
# In general, the best rows that say which songs are worth trying at their other chart
OTHER_CHART_SCREEN = 8
# In general with a setup per song: the rows worked out, best first by their one setup, for the RANKING
# served (the best by one were 13th by the other, and ten of fifty past the 55th place)
SONG_SETUP_TEAMS = 100
# ... plus the best this many teams led by a card whose holomem SINGS the song, wherever the
# quick plan put them: the exact plan buys the singer's own song-score nodes, which the quick
# plan values badly (a singer-led team can sit at the leaf's #190 and re-plan +8 % to the
# served #4)
SINGER_CANDIDATES = 4
# ... chosen from this many of the search's best, re-ranked first with the activation
# refinement: the plain leaf orders them badly against the exact plan (Spearman ~0.37 on a
# song's best 96; 0.71 refined, 3 s), since the plan's cooldown staircase adds +2.1 % on
# average and up to +7.5 % depending on the team
REPLAN_SCREEN = 96
# ... and, when the search ranks by the count lens, the same pick made on the PLAIN order of the
# teams it scored too (`lens_both`: both values from one evaluation; no second search): the exact
# plan gets the union, so a team the plain order would have planned is not lost to the lens
LENS_UNION = True
# Re-planned teams use the board planner's first plan; the best this many (the rows the
# Optimizer page lists) are re-planned again with its other
# candidates (`materials_plan.refine_rows`). A lower row keeps its first plan (a candidate adds
# up to 0.18 % on a song, 1.9 % off a song). Off a song, where that lift is largest, every
# re-planned team gets them, one task per candidate behind the first plans, so the workers
# stay busy to the end
SHOWN_ROWS = 20
# The planner valuing its nodes on the cards at the request's levers (level, bloom, SP
# training) instead of the account's own: off, it changed no served Max for the better on the
# measured Rating run (the leaf that serves the row judges every candidate plan either way).
PLAN_LEVERS = False
# A caller that reads only its best `need` rows (`Engine.search`): the rows whose first plan is
# within this share of the `need`-th best one get the planner's other candidates, the rest keep
# their first plan (`materials_plan.plan_and_refine`'s `margin`).
REFINE_MARGIN = 0.01
# ...and before any first plan, a SCREENING plan for every candidate (a third of a first plan's
# cost: `board_plan_solver`'s `reference`); only the teams whose screening value is within this
# share of the `need`-th best one get a first plan. Measured on the 11 searches of a Rating run
# (386 teams): at 2 % the served #1 is kept in 11 of 11 and 32 of the 33 rows of the top three,
# with 7.7 of ~35 teams planned in full. None: no screen.
SCREEN_MARGIN: float | None = 0.02
# By the team screen (`Engine.screen`): on boards that are not re-planned within the materials (the
# maxed account, unlimited cubes) its first this many teams of a chart are played on their best boards
# (`Engine._max_boards`) and the best of those served
SCREEN_BOARDS = 12
# ...and on boards planned within the materials, beside the rows asked for, the teams within this share
# of the last of them: the screen buys each board at one price, so its order of teams a few tenths of
# a percent apart is not the order of their plans. The share decides, and the number only bounds the
# work: over 352 charts of 30 holomems, five in its place plans one team in twenty less and has two
# third rows worse
SCREEN_SPARE, SCREEN_SPARE_GAP = 12, 0.005
# ...and on a request of one song (Score), the best team of each of the screen's first this many leaders,
# wherever it is among the teams: the page may list one team per leader ("Unique leaders in results"),
# and the search before it never served more leaders than these
SCREEN_LEADERS = 10
# The most rows per song it was compared with the search before it for, which are the most the page asks
SCREEN_ROWS = 5


def is_five_star(card_id: str) -> bool:
    """The id's 3rd segment is the rarity (`card-00001-5-uniq-...`)."""
    parts = str(card_id).split("-")
    return len(parts) > 2 and parts[2] == "5"


def alternative(t: Mapping) -> dict:
    """A leader's next team, as its best one's alternative (`rows[k]["alternatives"]`). A team on
    its common setup (an In general row) is served there as `ranking` serves it: the same number
    and the setup it is played on. A song's team is served at its plain value (its board is
    developed again when it is opened)."""
    out = {"members": t["members"], "member_names": t.get("member_names")}
    if t.get("common_board") is not None:
        out.update(best=t["best"], refined=t["refined"], common_board=t["common_board"])
        if t.get("song_max") is not None:
            out["song_max"] = t["song_max"]
    else:
        out.update(best=t.get("best_plain") or t["best"], refined=False)
    if "plan_optimal" in t:
        out["plan_optimal"] = t["plan_optimal"]
    return out


def shared_plan_chart(chart_keys: Sequence[str], charts: Sequence, cast) -> str:
    """The chart key ONE board for every chart (`Engine.search_merged` with a `board_cast`) is
    planned for within the materials: the first chart of the scope the cast's songs share,
    else the first chart. Planned for a song, the singer's own nodes are valued (with no
    song the plan ignores them); the plan is judged on every chart."""
    scope = getattr(cast, "scope", "")
    return next((k for k, c in zip(chart_keys, charts) if scope and c.singer_type == scope), chart_keys[0])


def replan_pick(
    ranked: list, sings: Callable[[Any], bool], n: int = REPLAN_CANDIDATES, extra: int = SINGER_CANDIDATES
) -> list[int]:
    """Positions in `ranked` (best first) that get the exact board plan: the first `n`, then
    the best `extra` more whose leader sings the song (`sings(item)`), in ranking order."""
    head = list(range(min(n, len(ranked))))
    more = [k for k in range(len(head), len(ranked)) if sings(ranked[k])][:extra]
    return head + more


def ranks_by_lens(assumptions: Assumptions | None, *, by_max: bool) -> bool:
    """Whether a search of one song ranks by the count lens (`LENS_SEARCH`): the boards it
    scores leave a frequency count to choose (not the boards as they are), and it ranks the
    expectation (`by_max`: each team's Max, on its plain develop)."""
    return LENS_SEARCH and not by_max and (assumptions is None or assumptions.boards != "as_is")


def count_funnel(pool, teams: Sequence, chart_indices, order: Callable[[int, float], float]):
    """The REFINE_HEAD teams to refine of a lens search's best `teams`, best first, as
    `[(position in teams, plain value)]`: ordered by `order(position, value)` on the better of
    each team's plain value and its count screen, both from one develop."""
    both: list[tuple[float, float]] = pool.batch_score(
        teams, chart_indices=chart_indices, refine_activation="screen_both"
    )
    value = [order(k, max(float(screen), float(plain))) for k, (plain, screen) in enumerate(both)]
    head = sorted(range(len(teams)), key=lambda k: (-value[k], k))[:REFINE_HEAD]
    return [(k, float(both[k][0])) for k in head]


def counted_rows(values: Sequence[float], ks: Iterable[int], rows: int, margin: float) -> set[int]:
    """Of the positions `ks` of a refined head (`values`, before level 2), the ones level 2 has to
    reach for the best `rows` of them to be served on their best boards: the best `rows`, and the
    ones below the last of those by at most `margin`, which level 2 can lift among them. One pass
    is enough: level 2 only raises a value, so the last row served after it is no lower and a team
    below the floor stays below every row served."""
    order = sorted(ks, key=lambda k: (-float(values[k]), k))
    if not order or rows <= 0:
        return set()
    floor = float(values[order[min(rows, len(order)) - 1]]) * (1.0 - margin)
    return set(order[:rows]) | {k for k in order if float(values[k]) >= floor}


def leader_heads(
    ranking: Sequence[tuple[float, int, tuple[int, ...]]],
    per_leader: int = LEADER_RESCORE,
    margin: float = LEADER_RESCORE_MARGIN,
) -> list[tuple[int, tuple[int, ...]]]:
    """The best `per_leader` (leader index, set) pairs of every leader whose best team is within
    `margin` of the best of `ranking` ((value, leader index, set), best first), in ranking
    order."""
    if not ranking:
        return []
    floor = (1.0 - margin) * ranking[0][0]
    taken: dict[int, int] = {}
    out = []
    for value, li, s in ranking:
        count = taken.get(li, 0)
        if count == 0 and value < floor:
            taken[li] = per_leader  # her best team is too far: none of hers
        elif count < per_leader:
            taken[li] = count + 1
            out.append((li, s))
    return out


def outfit_tilt(pool: Sequence[Card]) -> Callable[[object], tuple[float, ...] | None]:
    """`tilt_of(leader)` for `joint_search.search` over `pool`: an outfit that raises one stat
    (`stat_up` of performance, technique or sense) adds OUTFIT_TILT x (the card's share of
    that stat - 1/3) to each card; any other outfit, None. One tuple per stat, shared by every
    leader whose outfit raises it."""
    by_stat: dict[str, tuple[float, ...]] = {}

    def tilt_of(leader):
        skill = getattr(leader, "costume_skill", None)
        stat = getattr(skill, "effect_type", None)
        if skill is None or getattr(skill, "family", None) != "stat_up" or stat not in OUTFIT_STATS:
            return None
        if stat not in by_stat:
            by_stat[stat] = tuple(
                OUTFIT_TILT * (getattr(c.stats, stat) / c.stats.total() - 1.0 / 3) for c in pool
            )
        return by_stat[stat]

    return tilt_of


def candidates(reps: Iterable[Card], filters: Filters) -> tuple[list, list]:
    """(member pool, leader candidates) of a search: banned cards out of both; with the 5-star
    switch the MEMBERS are 5-star only while any rarity may lead (an outfit leader is not
    part of the card-pool filter)."""
    excluded = set(filters.exclude)
    usable = [c for c in reps if c.id not in excluded]
    pool = [c for c in usable if not filters.members_five_star or is_five_star(c.id)]
    return pool, usable


def matching_leaders(usable: Sequence[Card], filters: Filters) -> list[Card]:
    return [
        c
        for c in usable
        if (not filters.leader_card or c.id == filters.leader_card)
        and (not filters.leader_member or c.member == filters.leader_member)
    ]


def legal_issues(
    pool: Sequence[Card], leaders: Sequence[Card], filters: Filters
) -> Iterable[tuple[str, list[str]]]:
    """Reasons no team can exist, with the pins to mark in the options sheet."""
    by_id = {c.id: c for c in pool}
    ids = list(dict.fromkeys(filters.require))
    required = [by_id[c].member for c in ids if c in by_id]
    twice = sorted({m for m in required if required.count(m) > 1})
    if twice:
        yield (
            f"Must include holds two cards of {', '.join(twice)}: a team's five members are five "
            "different holomems, so only one of those cards can be in it",
            [c for c in ids if c in by_id and by_id[c].member in twice],
        )
    if len(ids) > 5:
        yield f"Must include holds {len(ids)} cards: a team has five members", ids
    holomems = sorted({c.member for c in pool})
    if len(holomems) < 5:
        yield (
            f"only {len(holomems)} holomems can be members with these filters "
            f"({', '.join(holomems) or 'none'}): a team needs five different ones",
            list(filters.exclude),
        )
    if filters.no_leader_overlap and required:
        if leaders and all(c.member in required for c in leaders):
            members = {c.member for c in leaders}
            yield (
                "no legal team satisfies the filters: No leader overlap excludes a required holomem",
                [c for c in ids if c in by_id and by_id[c].member in members],
            )


def plain_row(leader: Card, members: Sequence[Card], value: float, singers: Collection[str]) -> dict:
    """A team as a search's ranking row, on its plain develop. `singers`: the song's, by chr id."""
    return {
        "leader": leader.id,
        "leader_name": f"{leader.member} / {leader.costume_name}",
        "sings": "chr-" + leader.id.split("-")[1] in singers,
        "status": "searched",
        "best": value,
        "best_plain": None,
        "members": [c.id for c in members],
        "member_names": [c.member for c in members],
        "member_order": None,
        "refined": False,
        "p10": None,
        "p50": None,
        "p90": None,
        "song_max": None,
        "dist_mean": None,
        "dist_verified": None,
    }


def check_legal(pool: Sequence[Card], leaders: Sequence[Card], filters: Filters) -> None:
    """Reject impossible filters before drawing a search sample."""
    for reason, _ids in legal_issues(pool, leaders, filters):
        raise KeyError(reason)


def screen_covers(basis: str, assumptions: Assumptions | None, objective: str, play: tuple) -> bool:
    """Whether the team screen can propose the teams of a request (`Engine.screen`): by the Max, one
    run played for the player's own score, on boards that are planned (within the materials, with
    unlimited ones, or the maxed account's). Boards as they are, the expected score, a Multi run and
    a formation bonus have no tables. Boards whose resets are capped or paid for are left out too
    (`_resets_free`), and unlimited materials with nodes asked for (`Assumptions.targets`), where a third
    row was 0.25 % below that of the search before it. The page takes the same rule (`opt-rating.js`, `songCount`)."""
    return (
        obj.parse(objective).by_max
        and (
            basis == "maxed"
            if assumptions is None
            else assumptions.boards == "plan"
            and _resets_free(assumptions)
            and not (assumptions.infinite and assumptions.targets)
        )
        and not (len(play) > 2 and play[2])
        and play_extras(play)[1] is None
        and not os.environ.get("HBUILDER_NO_KERNEL")
    )


def _resets_free(a: Assumptions) -> bool:
    """Whether a plan may reset any node at no price: no cap on the resets, no gain asked of each and,
    within the materials, what a node cost given back. The screen puts one price on a reset for the
    whole account, and where resets are scarce that is not what each team's plan pays: it has the
    best teams up to 2 % below its third one, out of `SCREEN_SPARE_GAP`."""
    return a.max_resets is None and (a.infinite or not (a.no_refund or a.reset_min_gain))


def _screen_note(why: object) -> None:
    """Why a search by the Max runs without the team screen, in the server's log."""
    print(f"team screen: {why}; the search before it answers", file=sys.stderr, flush=True)


class Unplanned(KeyError):
    """None of a song's teams could be planned within the materials."""


class Unfunded(Unplanned):
    """The wallet funds no plan for any of the teams asked, and no plan failed for another reason."""


class Cancelled(Exception):
    pass


def memoised(
    score: Callable[[list], list], memo: dict | None, cancel: threading.Event | None = None
) -> Callable[[list], list]:
    """`score` (a list of `(leader index, set)` pairs -> their values, in order) answering
    from `memo` the pairs it has already scored and sending only the others, each once; None
    leaves `score` as it is. The values are the floats `score` returned for those pairs."""
    if memo is None:
        return score

    def scored(pairs: list) -> list:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        todo = list(dict.fromkeys(p for p in pairs if p not in memo))
        if todo:
            memo.update(zip(todo, score(todo)))
        return [memo[p] for p in pairs]

    return scored


class SearchRounds:
    """`joint_search.search`'s `on_round` for an answer made of `starts` searches run one after
    another (`GENERAL_STARTS`): each round becomes one `progress` event. With more than one
    start the event says which search it belongs to (`start` of `starts`) and its `evaluated`
    counts the teams of the searches before it too: each search numbers its rounds and its
    teams from zero, which on the page read as the same search running again."""

    def __init__(self, emit: Callable[[dict], None] | None, starts: int = 1) -> None:
        self.emit = emit
        self.starts = max(1, int(starts))
        self.start = 1
        self._before = 0  # teams scored by the searches already finished
        self._pairs = 0  # teams scored so far by the one running

    def next_start(self) -> None:
        """The search running has finished and another one begins."""
        self.start += 1
        self._before += self._pairs
        self._pairs = 0

    def __call__(self, record: Mapping) -> None:
        self._pairs = int(record["pairs"])
        if not self.emit:
            return
        event = {
            "type": "progress",
            "stage": "search",
            "round": record["round"],
            "evaluated": self._before + self._pairs,
            "best_so_far": None
            if record["best"] is None
            else {"value": record["best"], "metric": "song_est"},
        }
        if self.starts > 1:
            event["start"], event["starts"] = self.start, self.starts
        self.emit(event)


@dataclasses.dataclass
class Filters:
    """What the page lets the user pin. Card ids; empty = no constraint."""

    leader_member: str = ""  # the leader must be this holomem
    leader_card: str = ""  # ... or exactly this card
    no_leader_overlap: bool = False  # the leader's holomem not among the members
    require: tuple[str, ...] = ()  # these cards must be members
    exclude: tuple[str, ...] = ()  # these cards are not used at all
    # "5-star only" (the page's Card pool): the five MEMBERS are 5-star cards; the leader slot is
    # any rarity (an outfit).
    members_five_star: bool = False

    def key(self) -> tuple:
        return (
            self.leader_member,
            self.leader_card,
            self.no_leader_overlap,
            tuple(sorted(self.require)),
            tuple(sorted(self.exclude)),
            self.members_five_star,
        )


@dataclasses.dataclass(frozen=True)
class Assumptions:
    """What the answer assumes about the user's account, one switch per lever (modelled on
    holodori.best's optimizer options): the account as it is by default, every assumption an
    explicit switch.

    Cards: `level` "account" | an int | "max", `bloom` "account" | an int,
    `sp_training` "account" | 0..4 (holodori.best's "Assumed SP Training": the limit
    break, i.e. each card's level cap by rarity); `keep_higher` = holodori.best's "do
    not delevel / debloom" (a card above an assumption keeps its own).

    Boards: `boards` "as_is" (each character's nodes as captured, nothing
    planned) | "plan" (each team's boards planned from scratch: a full reset,
    points refunded). With "plan": `max_points` (every character at max level,
    `leaf_inputs.maxed_budget()` points), `infinite` (cubes / hexas ignored; off-team idle
    points on green), `all_invited` (a character with no points plans at that grant),
    `max_resets` (cap on owned nodes the plan may reset; None = no cap; each
    costs 1,000 Hologold), `no_refund` (a reset returns no materials), `branches`
    (only these of G/B/R/Y are bought or reset; the rest stay as owned) and
    `targets` (`(chr, node, "buy" | "keep")`: bought if the budget allows / kept
    only when owned), `sockets` (`(chr, socket)`: the card the account has in that socket
    stays there, `board_plan.PinnedConnectCards`), `reset_min_gain` (percent of the team's score a reset must
    earn to be made, 0 = resets are free; within the account's materials only). Every
    option but max_points / all_invited / infinite is a constraint the search's quick plan
    does not model: the best REPLAN_CANDIDATES teams are then re-planned exactly under them
    (`materials_plan.py`) and ranked on those boards."""

    level: object = "account"
    bloom: object = "account"
    sp_training: object = "account"
    keep_higher: bool = False
    boards: str = "as_is"
    max_points: bool = False
    infinite: bool = False
    all_invited: bool = False
    max_resets: object = None
    no_refund: bool = False
    branches: str = "GBRY"
    targets: tuple = ()
    reset_min_gain: float = 0.0
    sockets: tuple = ()

    @property
    def materials(self) -> bool:
        """Boards planned within the account's own materials."""
        return self.boards == "plan" and not self.infinite

    @property
    def replan(self) -> bool:
        """The best teams are re-planned exactly (a constraint the quick plan lacks)."""
        return self.boards == "plan" and (
            not self.infinite
            or self.max_resets is not None
            or self.branches != "GBRY"
            or bool(self.targets)
            or bool(self.pinned())
        )

    def plan_opts(self, objective: str) -> dict:
        """`board_plan_solver.solve_team_board` keyword options of this plan, made for
        `objective` (`hbuilder.solver.objective`: "expected" or "max"; anything else raises)."""
        targets: dict = {}
        for chr_id, node, mode in self.targets:
            targets.setdefault(chr_id, {})[node] = mode
        pins = self.pinned()
        for chr_id, held in pins.items():
            # a socket bought on the board stays bought while its card is kept there: a constraint
            # of the plan, never a priority other targets can outweigh
            for socket in held:
                if socket != "S-001":
                    targets.setdefault(chr_id, {})[socket] = "hold"
        levers = (self.level, self.bloom, self.sp_training, self.keep_higher)
        return {
            "objective": obj.parse(objective),
            "char_level": "max" if self.max_points else "current",
            "resources": "infinite" if self.infinite else "inventory",
            "max_resets": self.max_resets,
            "branches": self.branches,
            "targets": targets,
            "no_refund": self.no_refund and not self.infinite,
            "all_invited": self.all_invited,
            "reset_min_gain": 0.0 if self.infinite else self.reset_min_gain / 100.0,
            # the pinned sockets, never passed to the planner (`materials_plan.pinned_leaf`)
            **({"sockets": pins} if pins else {}),
            # the cards the plan values its nodes on; absent on the account's own cards
            **(
                {"levers": levers}
                if PLAN_LEVERS and levers != ("account", "account", "account", False)
                else {}
            ),
        }

    def pinned(self) -> dict[str, dict[str, str]]:
        """`{chr: {socket: card}}`: the card the account has today in each socket `sockets` names
        (`board_state.json`); a socket the account leaves empty pins nothing."""
        if not self.sockets:
            return {}
        import materials_plan  # noqa: PLC0415

        state = materials_plan._read("board_state.json") or {}
        out: dict[str, dict[str, str]] = {}
        for chr_id, socket in self.sockets:
            card = (((state.get(chr_id) or {}).get("slots")) or {}).get(socket)
            if card:
                out.setdefault(chr_id, {})[socket] = str(card)
        return out

    def key(self) -> tuple:
        return (
            *self.engine_key(),
            str(self.max_resets),
            self.no_refund,
            self.branches,
            self.targets,
            self.reset_min_gain,
        )

    def leaf_pins(self) -> dict[str, dict[str, str]]:
        """The sockets every leaf built under these assumptions deals around (`build_inputs`):
        `pinned` on boards that are planned, none on the boards as they are (nothing is dealt)."""
        return self.pinned() if self.boards == "plan" else {}

    def engine_key(self) -> tuple:
        """The levers the engine's leaf is built from (`build_inputs`), the pinned cards with
        them (each leaf deals around them). The plan's other options (resets, refund, branches,
        targets, a reset's minimum gain) only shape the re-plan within the materials, which each
        search runs with its own: one engine serves them all, its workers' context identical
        byte for byte."""
        # the cards the sockets pin, not the sockets asked: an empty one pins nothing
        pins = tuple(sorted((c, s, card) for c, held in self.leaf_pins().items() for s, card in held.items()))
        return (
            str(self.level),
            str(self.bloom),
            str(self.sp_training),
            self.keep_higher,
            self.boards,
            self.max_points,
            self.infinite,
            self.all_invited,
            *((pins,) if pins else ()),
        )

    def notes(self, planned: int | None = None, *, screened: int | None = None) -> list[str]:
        """What the search did under these assumptions; `planned`: how many teams it planned, where it
        does not pick them as the Score search does; `screened`: how many, where they are the team
        screen's (`Engine.screen`)."""
        out = []
        if self.replan:
            what = []
            if self.materials:
                what.append(
                    "within your cubes and hexas (a reset "
                    + ("refunds nothing" if self.no_refund else "refunds what it takes off")
                    + ")"
                )
            if self.max_resets is not None:
                what.append(f"at most {self.max_resets} resets")
            if self.reset_min_gain and self.materials:
                what.append(f"a reset only where it earns {self.reset_min_gain:g} % of the score")
            if self.branches != "GBRY":
                what.append("only the " + "/".join(self.branches) + " branches changed")
            if self.targets:
                what.append(f"{len(self.targets)} secondary target(s)")
            if pins := self.pinned():
                what.append(f"{sum(len(v) for v in pins.values())} socket(s) kept")
            if screened is not None:
                how = ", ".join(what)
                return [
                    f"The best {screened} teams of the search were planned {how} and are ranked on those boards."
                ]
            teams = (
                f"The best {REPLAN_CANDIDATES} teams of the search (picked from its "
                f"best {REPLAN_SCREEN} with their activation nodes chosen jointly)"
                if planned is None
                else f"{planned} team(s) of the search"
            )
            out.append(
                f"{teams} were re-planned "
                + ", ".join(what)
                + " and are ranked on those boards; the search itself "
                "did not see these constraints, so a team that only shines without "
                "them may sit lower."
            )
        return out

    def describe(self) -> str:
        """The basis in words."""
        if self.level == "account" and self.bloom == "account" and self.sp_training == "account":
            cards = "your cards as they are"
        else:
            parts = (
                ([f"level {self.level}"] if self.level != "account" else [])
                + ([f"bloom {self.bloom}"] if self.bloom != "account" else [])
                + ([f"SP training {self.sp_training}"] if self.sp_training != "account" else [])
            )
            cards = "your cards at " + ", ".join(parts) + (" (higher ones kept)" if self.keep_higher else "")
        if self.boards == "as_is":
            boards = "your Holomem Boards exactly as they are"
        else:
            extra = []
            if not self.infinite:
                extra.append("within your cubes and hexas" + (" (no refund)" if self.no_refund else ""))
            else:
                extra.append("unlimited cubes and hexas")
            if self.all_invited:
                extra.append("every holomem invited")
            if self.max_resets is not None:
                extra.append(f"at most {self.max_resets} resets")
            if self.reset_min_gain and not self.infinite:
                extra.append(f"each reset earning {self.reset_min_gain:g} %")
            if self.branches != "GBRY":
                extra.append("only " + "/".join(self.branches) + " changed")
            if self.targets:
                extra.append(f"{len(self.targets)} target node(s)")
            if pins := self.pinned():
                extra.append(f"{sum(len(v) for v in pins.values())} socket(s) kept")
            boards = (
                "each team's boards planned from scratch with "
                + (
                    f"every character's max points ({leaf_inputs.maxed_budget()})"
                    if self.max_points
                    else "each character's own points"
                )
                + ", "
                + ", ".join(extra)
            )
        return f"{cards}; {boards}"


def parse_assumptions(raw: Mapping | None) -> Assumptions:
    """`Assumptions` from a request body's `assumptions` object; ValueError on a bad lever."""
    raw = raw or {}

    def lever(v, lo, hi):
        if v in (None, "", "account"):
            return "account"
        if v == "max":
            return "max"
        n = int(v)
        if not lo <= n <= hi:
            raise ValueError(f"{n} is outside {lo}..{hi}")
        return n

    boards = str(raw.get("boards") or "as_is")
    if boards not in ("as_is", "plan"):
        raise ValueError("boards must be 'as_is' or 'plan'")
    bloom = lever(raw.get("bloom"), 0, 5)
    if bloom == "max":
        bloom = 5
    sp = lever(raw.get("sp_training"), 0, 4)
    if sp == "max":
        sp = 4
    resets = raw.get("max_resets")
    if resets in (None, "", -1, "-1"):
        resets = None
    else:
        resets = int(resets)
        if resets < 0:
            raise ValueError("max_resets must be >= 0 (or -1 / absent for no cap)")
    gain = raw.get("reset_min_gain")
    gain = 0.0 if gain in (None, "") else float(gain)
    if not 0.0 <= gain <= 5.0:
        raise ValueError("reset_min_gain must be a percent in 0..5")
    branches = "".join(b for b in "GBRY" if b in str(raw.get("branches") or "GBRY").upper())
    if not branches:
        raise ValueError("branches must name at least one of G, B, R, Y")
    targets = []
    sockets = []
    for t in raw.get("sockets") or ():
        # `dataclasses.asdict` of `Assumptions.sockets` ([chr, socket]), which a row's detail sends back
        if not isinstance(t, (list, tuple)) or len(t) != 2:
            raise ValueError(f"bad socket {t!r}: need [chr-..., S-...]")
        sockets.append(_socket_target(str(t[0] or ""), str(t[1] or ""), "keep", t))
    for t in raw.get("targets") or ():
        # a target as the page sends it ({"chr", "node", "mode"}) or as an answer publishes it
        # (`dataclasses.asdict` of `Assumptions.targets`: [chr, node, mode]), which a row's detail sends
        # back; a socket target ({"chr", "socket", "mode": "keep"}) keeps that socket's card
        if isinstance(t, Mapping) and t.get("socket") is not None:
            sockets.append(
                _socket_target(
                    str(t.get("chr") or ""), str(t.get("socket") or ""), str(t.get("mode") or "keep"), t
                )
            )
            continue
        if isinstance(t, Mapping):
            chr_id, node, mode = (
                str(t.get("chr") or ""),
                str(t.get("node") or ""),
                str(t.get("mode") or "buy"),
            )
        elif isinstance(t, (list, tuple)) and len(t) == 3:
            chr_id, node, mode = (str(x or "") for x in t)
        else:
            raise ValueError(f"bad target {t!r}: need chr-..., node, mode buy|keep")
        if not chr_id.startswith("chr-") or not node or mode not in ("buy", "keep"):
            raise ValueError(f"bad target {t!r}: need chr-..., node, mode buy|keep")
        targets.append((chr_id, node, mode))
    return Assumptions(
        level=lever(raw.get("level"), 1, 80),
        bloom=bloom,
        sp_training=sp,
        keep_higher=bool(raw.get("keep_higher")),
        boards=boards,
        max_points=bool(raw.get("max_points")),
        infinite=bool(raw.get("infinite")),
        all_invited=bool(raw.get("all_invited")),
        max_resets=resets,
        no_refund=bool(raw.get("no_refund")),
        branches=branches,
        targets=tuple(sorted(set(targets))),
        reset_min_gain=gain,
        sockets=tuple(sorted(set(sockets))),
    )


def assumptions_doc(a: Assumptions) -> dict:
    """`a` as an answer publishes it (`dataclasses.asdict`, which `parse_assumptions` reads back);
    no pinned socket, no `sockets` key."""
    doc = dataclasses.asdict(a)
    if not doc.get("sockets"):
        doc.pop("sockets", None)
    return doc


def _socket_target(chr_id: str, socket: str, mode: str, raw: object) -> tuple[str, str]:
    """`(chr, socket)` of a socket target; ValueError unless it names a holomem, a socket and
    "keep" (the only mode a socket has)."""
    if not chr_id.startswith("chr-") or not socket.startswith("S-") or mode != "keep":
        raise ValueError(f"bad socket target {raw!r}: need chr-..., socket S-..., mode keep")
    return chr_id, socket


def _card_levers(ns, a: Assumptions):
    """`ns` with `a`'s card levers as `leaf_inputs.build_account` reads them."""
    if a.level != "account":
        ns.assume_level = a.level
    if a.bloom != "account":
        ns.assume_bloom = a.bloom
    if a.sp_training != "account":
        ns.assume_limit_break = a.sp_training
    ns.keep_higher_level = ns.keep_higher_bloom = a.keep_higher
    return ns


def account_bonuses(a: Assumptions) -> AccountBonuses | None:
    """The account's Memory / Member Power-Up bonuses under `a`'s card levers: the
    `cfg.account` the leaf of `build_inputs` scores with, without building the leaf.
    Raising every card's level raises the Member Power-Up, so the account's own
    figure is not the one an "Upgraded cards" search uses."""
    _cards, _owned, cfg = leaf_inputs.account_cards_and_cfg(_card_levers(leaf_inputs._namespace(), a))
    return cfg.account


def maxed_bonuses() -> AccountBonuses | None:
    """The Memory / Member Power-Up bonuses of the Maxed account basis: every card in the
    game owned at max level (the roster's power-up ceiling) and every poster the game has,
    as its leaf scores (`apply_collection(maxed=True)`)."""
    from hbuilder.inputs import apply_collection, load_inputs  # noqa: PLC0415

    cards, _owned, _cfg, _prov = load_inputs(leaf_inputs.CARDS_PATH, None)
    _cards, basis = apply_collection(cards, None, owned_ids=[], maxed=True)
    return basis.bonuses


def bench_at_bloom(
    assumptions: Assumptions | None, ctx: RefineContext, state: Mapping, bench: Mapping | None
) -> Mapping | None:
    """The stated socket placements on the owned cards at their assumed bloom."""
    if assumptions is None or assumptions.bloom == "account":
        return bench
    from hbuilder.domain.board_plan import bench_with_placements  # noqa: PLC0415

    return bench_with_placements(
        bench or {},
        ctx.name_by_chr or {},
        ctx.skilltree,
        ctx.connect_cards or {},
        {ch: entry.get("slots") or {} for ch, entry in state.items()},
    )


def build_inputs(
    a: Assumptions,
    difficulty: str,
    song: str = "m0334",
    *,
    split_key: Callable[[Card], Hashable] | None = None,
    fixed_boards: str | None = None,
) -> dict:
    """The leaf inputs of the user's account under `a` (the shape of
    `leaf_inputs.leaf_inputs`) -- shared by the engine, the event search and
    the row detail so a row is re-developed on the very leaf that ranked it.
    `split_key`: `leaf_inputs.build_account`'s (the event search keeps cards with
    different event bonuses apart). The context states what the account's files said before the
    first of them was read (`RefineContext.made_from`); one on boards the request gives
    (`fixed_boards`) is not the files' and states nothing."""
    made_from = files_stamp() if fixed_boards is None else None
    built = _account_inputs(a, difficulty, song, split_key=split_key, fixed_boards=fixed_boards)
    return dict(built, ctx=dataclasses.replace(built["ctx"], made_from=made_from))


def files_stamp() -> tuple | None:
    """What the account's files say now (`materials_plan._plan_stamp`), for a context about to be
    read from them; None when they cannot be read."""
    import materials_plan  # noqa: PLC0415

    try:
        return materials_plan._plan_stamp()
    except Exception:  # noqa: BLE001 - a context that states nothing shares nothing
        return None


def _account_inputs(
    a: Assumptions,
    difficulty: str,
    song: str,
    *,
    split_key: Callable[[Card], Hashable] | None,
    fixed_boards: str | None,
) -> dict:
    """`build_inputs`, the context without its stamp."""
    import json as _json  # noqa: PLC0415

    ns = _card_levers(leaf_inputs._namespace(song, difficulty), a)
    if a.boards == "as_is":
        state = _json.loads(
            fixed_boards if fixed_boards is not None else (DUMPS / "board_state.json").read_text("utf-8")
        )
        built = leaf_inputs.build_account(ns, bench="captured", board_state=state, split_key=split_key)
        ctx = built["ctx"]
        if fixed_boards is not None:
            import materials_plan  # noqa: PLC0415

            ctx = dataclasses.replace(
                ctx, bench_characters=materials_plan.bench_of(state), bench_sockets=bench_sockets_of(state)
            )
        # Each socket keeps its card. Bloom changes the effects that card covers.
        bench = bench_at_bloom(a, ctx, state, ctx.bench_characters)
        return dict(built, ctx=dataclasses.replace(ctx, board_state_slots=True, bench_characters=bench))
    built = leaf_inputs.build_account(
        ns,
        flat_budget=leaf_inputs.maxed_budget() if a.max_points else None,
        bench="infinite" if a.infinite else "captured",
        split_key=split_key,
    )
    if a.all_invited and not a.max_points:
        # a holomem with no board points (not invited) plans at the max-level grant
        ctx = built["ctx"]
        top = leaf_inputs.maxed_budget()
        granted = {c: int(ctx.granted.get(c) or 0) or top for c in ctx.name_by_chr}
        built = dict(built, ctx=dataclasses.replace(ctx, granted=granted))
    # the generation greens' cap in the per-character plans: each chain valued at the
    # room the OTHER boards (this leaf's bench) leave under 900 (`board_plan.grouping_room`)
    from hbuilder.domain import board_plan as _bp  # noqa: PLC0415

    ctx = built["ctx"]
    captured = _json.loads((DUMPS / "board_state.json").read_text(encoding="utf-8"))
    if not a.infinite:
        if a.bloom != "account":
            ctx = dataclasses.replace(
                ctx, bench_characters=bench_at_bloom(a, ctx, captured, ctx.bench_characters)
            )
        # with the account's materials, a node priced in an item the account holds none of
        # (the Red Star Cube of R-064) is not bought by any plan (`gate_unheld_materials`);
        # inventory.json is in the engine's key, so a refresh that brings one rebuilds it
        ctx = dataclasses.replace(ctx, skilltree=_gate_unheld(ctx.skilltree, ctx.node_master))
    room = _bp.grouping_room(ctx.skilltree, ctx.bench_characters, ctx.name_by_chr)
    supply = _bp.grouping_supply(ctx.skilltree, ctx.bench_characters, ctx.name_by_chr)
    built = dict(
        built,
        ctx=dataclasses.replace(
            ctx,
            skilltree={**ctx.skilltree, _bp.GROUPING_ROOM_KEY: room, _bp.GROUPING_SUPPLY_KEY: supply},
            # every board is planned, so a song's off-team singers' too (their yellows pay
            # on it; the materials re-plan plans them, `board_plan.singer_bench_characters`)
            plan_singer_bench=True,
            bench_sockets=bench_sockets_of(captured),
        ),
    )
    # the one place an account leaf is made: every context drawn from it (an engine's pools, a
    # plan's, a detail's) deals around the sockets the request pins
    pins = a.leaf_pins()
    if pins:
        import materials_plan  # noqa: PLC0415

        built = dict(built, ctx=materials_plan.pinned_leaf(built["ctx"], {"sockets": pins}))
    return built


def _gate_unheld(skilltree: Mapping, node_master) -> Mapping:
    """`skilltree` with the nodes the account's wallet cannot pay at all gated
    (`board_node_values.gate_unheld_materials`); as it is when the wallet is unknown."""
    import tree_optimise as to  # noqa: PLC0415

    from hbuilder.domain.board_node_values import gate_unheld_materials  # noqa: PLC0415

    held, _source = to.balance_from_disk()
    if held is None or not node_master:
        return skilltree
    gated, _ids = gate_unheld_materials(skilltree, node_master, held)
    return gated


def bench_sockets_of(state: Mapping) -> dict:
    """`board_plan.bench_sockets_from_state` (kept under this name for its callers)."""
    from hbuilder.domain.board_plan import bench_sockets_from_state  # noqa: PLC0415

    return bench_sockets_from_state(state)


class Engine:
    """The leaf of one (basis, difficulty[, assumptions]), alive between requests.
    With `assumptions` the basis is the user's account under them (`build_inputs`)."""

    # (platform, auto, fever weight): how the run is played (`parse_play`)
    play: tuple = ("mobile", False, 0.0)
    # the level cap of an In general search (`ChartLibrary.up_to`); None: one difficulty
    max_level: int | None = None

    def __init__(
        self,
        basis: str,
        difficulty: str,
        workers: int | None = None,
        assumptions: Assumptions | None = None,
        levels: tuple[int, int] | None = None,
        play: tuple = ("mobile", False, 0.0),
        chart_keys: tuple[str, ...] | None = None,
        board_cast: frozenset | None = None,
        max_level: int | None = None,
        fixed_boards: str | None = None,
    ) -> None:
        if song_domain.NOTE_WALK_KERNEL is None and not os.environ.get("HBUILDER_NO_KERNEL"):
            _warn_reference()
        self.basis = basis
        self.play = full_play(play)
        self.assumptions = assumptions
        self.difficulty = leaf_inputs._difficulty(difficulty)
        # In general "From a level" [lo, hi]: each song at its hardest chart up to hi
        # (`ChartLibrary.up_to`), kept when that chart is lo or harder; one chart per song
        # (In general only; `difficulty` then only names the leaf's nominal chart)
        self.levels = tuple(levels) if levels else None
        # the hardest level the player clears: each song at its hardest chart within it
        # (`ChartLibrary.up_to`, the Holomem Rating's rule; In general only, as `levels`)
        self.max_level = int(max_level) if max_level is not None else None
        # a fixed list of charts (`"<music>/<DIFFICULTY>"`, any difficulty), indexed by those
        # keys: the songs one Holomem Rating team is searched for (`search_merged`)
        self.chart_keys = tuple(chart_keys) if chart_keys else None
        # one board for all of them, planned for this cast (`RefineContext.board_cast`);
        # None: each chart on the boards of its own singer context (`board_per_chart`)
        self.board_cast = board_cast
        t0 = time.perf_counter()
        # before any file is read, the charts further down included
        made_from = files_stamp() if fixed_boards is None else None
        built = (
            build_inputs(assumptions, self.difficulty, fixed_boards=fixed_boards)
            if assumptions is not None
            else leaf_inputs.leaf_inputs(basis, self.difficulty)
        )
        self.mf = members_first
        path = leaf_inputs.charts_path(self.difficulty)
        if self.chart_keys:
            library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))  # charts_all.json
            missing = [k for k in self.chart_keys if k not in library.charts]
            if missing:
                raise KeyError(f"no chart on disk for {', '.join(missing)}")
            self.charts = tuple(library.charts[k] for k in self.chart_keys)
            self.index = {k: i for i, k in enumerate(self.chart_keys)}
        elif self.levels:
            # [lo, hi]: each song at its hardest chart up to hi (the level the player clears),
            # kept when that chart is lo or harder -- one chart per song, the one played
            lo, hi = self.levels
            library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))  # charts_all.json
            self.charts = tuple(c for c in library.up_to(hi) if c.difficulty_level >= lo)
            if not self.charts:
                raise KeyError(f"no song has a chart of level {lo} to {hi}")
            self.index = {chart.music_id: k for k, chart in enumerate(self.charts)}
        elif self.max_level is not None:
            library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))  # charts_all.json
            self.charts = library.up_to(self.max_level)
            if not self.charts:
                raise KeyError(f"no song has a chart of level {self.max_level} or under")
            self.index = {chart.music_id: k for k, chart in enumerate(self.charts)}
        else:
            self.charts = leaf_inputs.chart_library(path).at(self.difficulty)
            self.index = {chart.music_id: k for k, chart in enumerate(self.charts)}
        if self.play[2] and any(c.fever is None for c in self.charts):
            # a chart file built before the fever section was read cannot score a Multi run
            raise KeyError("the chart file has no fever sections: update the game data, then search again")
        digests = leaf_inputs.chart_digests(path, self.difficulty)
        if assumptions is not None:
            # any input file moving (a refresh) changes the account basis' key
            self.key = account_key(self.difficulty)
        else:
            _songs, key = leaf_inputs.keys_for(built["reference_key"], digests, basis, self.difficulty)
            self.key = with_every_chart(key)
        self.built = built
        self.reps = list(built["reps"])
        self.by_id = built["by_id"]
        ctx = dataclasses.replace(
            with_play(built["ctx"], self.play),
            charts=tuple(self.charts),
            board_per_chart=board_cast is None,
            board_cast=board_cast,
            made_from=made_from,
        )
        self.workers = workers or default_workers()
        # the server's one set of workers (`shared_pool`): an engine adds its context to
        # them instead of a worker per core of its own
        # (kept between searches: each search leases the workers, `acquire` / `release`)
        self.pool = RefinePool(ctx, workers=self.workers, shared=shared_pool(self.workers), leased=False)
        self.pool.__enter__()
        self.lock = threading.Lock()
        self.hints: dict[tuple, list[tuple[str, tuple[str, ...]]]] = {}
        # the teams each one-song request served, its next requests' extras (`_extra_pairs`)
        self.held: dict[tuple, list[tuple[str, tuple[str, ...]]]] = {}
        self.boards_held: dict[tuple, tuple[bool | int, float, float]] = {}
        # when the account's files were written, as the last search found them (`refreshed`)
        self.written: tuple | None = None
        self.started_seconds = time.perf_counter() - t0
        self.closed = False
        # the searches holding this engine (`engine()` counts one in, `release` one out): a
        # close while one runs leaves the pool to the last of them
        self._users = 0
        self._users_lock = threading.Lock()
        self._sample: tuple[int, ...] | None = None
        self._wide: tuple[int, ...] = ()
        self._counts_charts: tuple[int, ...] | None = None  # `_common_sample`
        self._leader_factors: dict[tuple, dict[str, float]] = {}  # by objective and sample
        # In general's songs at their other chart: `{those charts' keys: their pool}` (`_other_charts`)
        self._others: dict[tuple, Any] = {}
        # the common setups this engine has solved, by what decides them (`SETUPS_HELD`)
        self._setups: dict = {}
        self._factor_full: dict[str, list[float]] = {}  # `leader_factors`' every-chart means
        # the team screen's tables of the last assumptions asked (`_screen_tables`)
        self._screened: tuple[tuple | None, Any] | None = None

    def _run_steps(self, steps, cancel):
        """Drive a search written in steps (`_search_steps`, `_within_materials_steps`) alone:
        each `materials_plan.Funnel` it yields is run on the pool, and its answer returned."""
        return self._run_steps_together([steps], cancel)[0]

    def _run_steps_together(self, steps, cancel, progress=None) -> list:
        """`_run_steps` for several of them, their funnels in ONE dispatch
        (`materials_plan.run_funnels`, `progress` its own): each answers as it does alone, and no
        worker waits for the last plan of one while the next has plans to make."""
        import materials_plan  # noqa: PLC0415

        answers: list = [None] * len(steps)
        going = list(range(len(steps)))
        while going:
            funnels = {}
            for k in going:
                try:
                    funnels[k] = next(steps[k])
                except StopIteration as stop:
                    answers[k] = stop.value
            if funnels:
                materials_plan.run_funnels(self.pool, list(funnels.values()), cancel, progress)
            going = list(funnels)
        return answers

    def _judged_opts(self, a, objective, chart_indices, own_chart: bool = False) -> dict:
        """The options a plan within the materials is made and held under, judged on those charts
        (`materials_plan.judged_opts`). `own_chart`: the one chart is a search of its own, not a
        part of a merged one."""
        import materials_plan  # noqa: PLC0415

        # One plan judged on several charts of an engine on a list of charts (one setup for every
        # song of a Holomem Rating): the plan's song names one of them, so the list goes in the
        # judge's key. The row's detail states the same list (`row_detail._wallet_plan`).
        selected = getattr(self, "chart_keys", None) and len(chart_indices) > 1
        # ...and a song searched on its own on such an engine is judged at its chart's difficulty,
        # the one its row's detail is asked at, not at the one the engine was built from
        alone = own_chart and getattr(self, "chart_keys", None)
        return materials_plan.judged_opts(
            a.plan_opts(objective),
            a,
            self.charts[chart_indices[0]].difficulty if alone else self.difficulty,
            self.pool.ctx,
            self.levels if self.max_level is None else ["up to", self.max_level],
            materials_plan.charts_key(self.charts) if selected else None,
        )

    def served_plan(
        self, at: int, leader_id: str, member_ids: Sequence[str], a: Assumptions, objective: str
    ) -> tuple[dict, dict, dict] | None:
        """`(team boards, off-team bench, the whole plan)` a search of chart `at` within the
        materials served the team on (`materials_plan.plan_for`'s answer, held by this process);
        None when it is no longer held."""
        import materials_plan  # noqa: PLC0415

        chart = self.charts[at]
        held = materials_plan.held_plan(
            leader_id,
            member_ids,
            materials_plan.chart_song(chart.music_id, chart.difficulty),
            self._judged_opts(a, objective, (at,), own_chart=True),
        )
        return None if held is None else held[1]

    def _within_materials(self, a, ranking, leaders, pool, song, chart_indices, cancel, *args, **kw):
        """`_within_materials_steps`, its plans run here and now."""
        return self._run_steps(
            self._within_materials_steps(a, ranking, leaders, pool, song, chart_indices, cancel, *args, **kw),
            cancel,
        )

    def _within_materials_steps(
        self,
        a,
        ranking,
        leaders,
        pool,
        song,
        chart_indices,
        cancel,
        progress=None,
        also=None,
        *,
        always: Sequence[tuple[int, tuple[int, ...]]] = (),
        rating_out: tuple | None = None,
        objective: str,
        need: int | None = None,
        own_chart: bool = False,
        named: bool = False,
    ):
        """The best REPLAN_CANDIDATES distinct teams re-planned within the
        wallet and re-scored on those boards (`materials_plan.plan_and_score`, in
        the engine's workers). `also`: a second ranking whose own pick joins the first's
        (`LENS_UNION`). `rating_out` (`(records, a dict)`; a Holomem Rating
        team for every song): each re-planned row is then served on ONE setup for the rating
        (`materials_plan.rating_on_plan`), its value that setup's, and the dict gets
        `{(leader index, members): (common_board.RatingSetup, its payload)}`; a row that cannot
        have one is not served. Returns `(ranking of the re-planned teams, best
        first, [why a team could not be planned], {(leader index, members): whether
        every solve of that team's plan ended by itself}, {(leader index, members): (team board
        state, bench) it is served on})`.

        `objective` (`hbuilder.solver.objective`, required): every plan is made, judged and dealt
        for it, and each value in the ranking is its team's figure for it on its plan: with "max"
        the Max at the slot order that is best for it, a Holomem Rating setup's rating by the Max.
        The teams to plan are the ranking's, whatever the objective: with boards re-planned within
        the materials a search ranks them by the expectation (`_search_steps`).
        `need`: the caller reads only its best `need` rows; the planner's other candidates then
        go to those and to the rows within `REFINE_MARGIN` of them, not to `SHOWN_ROWS`.
        `own_chart`: `_judged_opts`'. `named`: the teams are the team screen's, few and close: each
        gets its plan, with no screening plan before it. `always`: teams `(leader index, members)`
        planned as the rows shown are, wherever they rank.

        A generator: it yields the `materials_plan.Funnel` of its plans for the caller to run
        (alone, `_within_materials`, or with other searches' in one dispatch, `search_many`)
        and goes on once it has run."""
        import materials_plan  # noqa: PLC0415

        objective = obj.received(obj.CANDIDATES, objective)
        opts = self._judged_opts(a, objective, chart_indices, own_chart)
        # every team on the planner's first plan; its other candidates below, for the rows
        # shown on a song and for every row off a song (`SHOWN_ROWS`)
        first = materials_plan.first_opts(opts)
        singers = set(self.charts[self.index[song]].singers or ()) if song in self.index else set()
        # the planner's id of the chart the leaf scores (`materials_plan.chart_song`): a HARD
        # chart's plan is valued on HARD (an engine on a list of charts indexes them
        # "<music>/<DIFFICULTY>"; "Up to level" mixes difficulties)
        if song:
            chart = self.charts[self.index[song]] if song in self.index else None
            song = materials_plan.chart_song(song, chart.difficulty if chart is not None else None)

        def sings(r):
            return "chr-" + leaders[r[1]].id.split("-")[1] in singers

        cands = [ranking[k] for k in replan_pick(ranking, sings)]
        if also:
            have = {c[1:] for c in cands}
            cands += [r for r in (also[k] for k in replan_pick(also, sings)) if r[1:] not in have]
        # each with the plan this process already holds for it (`carried_plan`): a filter
        # or option toggle re-plans mostly the teams the previous search planned
        items = [
            (
                k,
                leaders[li].id,
                tuple(pool[i].id for i in s),
                song,
                chart_indices,
                first,
                materials_plan.carried_plan(leaders[li].id, tuple(pool[i].id for i in s), song, first),
            )
            for k, (_v, li, s) in enumerate(cands)
        ]
        items = materials_plan.longest_first(items, singers)
        # by its own index, never by position: the list is not in index order
        item_of = {it[0]: it for it in items}
        got: dict[int, float] = {}
        optimal: dict = {}
        held_of: dict = {}
        failed: list[str] = []
        reasons: set = set()

        def on_plan(out):
            index, value, _state, reason, held = out
            if value is None:
                failed.append(f"{leaders[cands[index][1]].member}: {reason}")
                reasons.add(reason)
            else:
                got[index] = value
                held_of[index] = held
                optimal[cands[index][1:]] = None if held is None else held[2] is False
                materials_plan.remember(*item_of[index][1:4], item_of[index][5], held)

        # the rows shown (the best SHOWN_ROWS on a song, all of them off a song) re-planned
        # with the planner's other candidates (only ever higher), each row's as soon as it
        # is sure to be shown
        screened: dict = {}
        funnel = materials_plan.Funnel(
            items,
            opts=opts,
            shown=(min(need, SHOWN_ROWS) if need else SHOWN_ROWS) if song else len(items),
            rank=lambda k, value: (-value, cands[k][1], cands[k][2]),
            progress=progress,  # a real count: the page's ETA is a rate
            on_plan=on_plan,
            margin=REFINE_MARGIN if need and song else None,
            # a caller that reads few rows: a screening plan first, a first plan for the teams near them
            screen_margin=SCREEN_MARGIN if need and song and not named else None,
            screened=screened,
            always={k for k, r in enumerate(cands) if r[1:] in set(always)},
        )
        yield funnel
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        refined = funnel.refined()
        failed += [f"{leaders[cands[k][1]].member}: {why}" for k, why in sorted(funnel.missed.items())]
        funnel_log = os.environ.get("HB_PLAN_FUNNEL")
        if funnel_log:
            # diagnostics: each planned row's first-plan value and the value it is served at
            record = {
                "song": song,
                "objective": obj.of(opts),
                "need": need,
                "candidates": len(items),
                "screened": {str(k): v for k, v in sorted(screened.items())},
                "rows": [
                    {
                        "k": k,
                        "leader": item_of[k][1],
                        "members": list(item_of[k][2]),
                        "sample": float(cands[k][0]),
                        "first": float(got[k]),
                        "final": float(refined[k][0]) if k in refined else None,
                    }
                    for k in sorted(got)
                ],
            }
            import board_plan_solver  # noqa: PLC0415

            board_plan_solver.log_line(funnel_log, record)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        # the options the row's detail asks for its plan with: at the difficulty of the row's chart, for
        # a song on boards of its own among the charts of a merged search too; one setup for every
        # song (`rating_out`), at the engine's
        served = opts
        if rating_out is None and len(chart_indices) == 1:
            served = self._judged_opts(a, objective, chart_indices, own_chart=True)
        for index in got:
            # the plan each row is served on, under this search's judge: the row's detail
            # opens on it, and a request with other levers plans its own
            if index in refined:
                got[index], _state, held_of[index] = refined[index]
                optimal[cands[index][1:]] = held_of[index][2] is False
            materials_plan.remember(*item_of[index][1:4], served, held_of[index])
        if rating_out is not None and got:
            # a Holomem Rating team for every song: each re-planned row on ONE setup, the plan
            # played as one, ranked by the rating (`rating_on_plan`)
            records, setups_out = rating_out
            # a row whose very plan this engine already solved for these records and objective
            # is not solved again (`SETUPS_HELD`)
            rated: dict = {}
            held_key: dict = {}
            for k in sorted(got):
                if held_of.get(k) is None or held_of[k][1] is None:
                    continue
                held_key[k] = self._plan_setup_key(
                    "rating", a, objective, *item_of[k][1:3], held_of[k][1], tuple(sorted(records.items()))
                )
                known = self._held_setup(held_key[k])
                if known is not None:
                    rated[k] = known
            rating_tasks = [
                (
                    k,
                    *item_of[k][1:3],
                    held_of[k][1],
                    tuple(sorted(records.items())),
                    objective,
                    # with pinned sockets, the plan options that name them (`rating_on_plan`)
                    {"targets": opts.get("targets"), "sockets": opts["sockets"]}
                    if opts.get("sockets")
                    else opts.get("targets"),
                )
                for k in sorted(held_key)
                if k not in rated
            ]
            for index, setup, data, reason in materials_plan.dispatch(
                self.pool, rating_tasks, cancel, task=materials_plan.rating_on_plan
            ):
                if setup is None:
                    failed.append(f"{leaders[cands[index][1]].member}: {reason}")
                    reasons.add(reason)
                else:
                    data["plan_optimal"] = optimal.get(cands[index][1:])
                    rated[index] = (setup, data)
                    self._hold_setup(held_key[index], rated[index])
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            got = {k: rated[k][0].value for k in got if k in rated}
            for k in got:
                setups_out[cands[k][1:]] = rated[k]
        # each value is its plan's figure for the objective (a Rating setup's rating by it)
        obj.received(obj.RANK, objective)
        out = sorted(
            ((got[k], li, s) for k, (_v, li, s) in enumerate(cands) if k in got),
            key=lambda r: (-r[0], r[1], r[2]),
        )
        if not out:
            error = Unfunded if reasons == {materials_plan.UNFUNDED} else Unplanned
            raise error("no team could be planned within your materials: " + "; ".join(failed[:3]))
        boards = {
            cands[k][1:]: (held_of[k][1][0], held_of[k][1][1])
            for k in got
            if held_of.get(k) is not None and len(held_of[k]) > 1 and held_of[k][1] is not None
        }
        return out, failed, optimal, boards

    def _general_within_materials(self, a, ranking, leaders, pool, objective, cancel, progress):
        """In general's best GENERAL_WALLET_TEAMS teams, each on ONE purchase within the wallet and ONE
        setup for every chart, made for `objective` (`materials_plan.pool_and_score`, in the engine's
        workers): `(ranking by their mean, [why a team could not be planned], {(leader index, members):
        whether every solve of its plan ended by itself}, {(leader index, members): its
        `common_board.payload`})`. A team this engine already solved under these plan options is not
        solved again (`SETUPS_HELD`)."""
        import materials_plan  # noqa: PLC0415

        objective = obj.received(obj.CANDIDATES, objective)
        opts = materials_plan.judged_opts(
            a.plan_opts(objective),
            a,
            self.difficulty,
            self.pool.ctx,
            self.levels if self.max_level is None else ["up to", self.max_level],
        )
        cands = list(ranking[:GENERAL_WALLET_TEAMS])
        ids = [(leaders[li].id, tuple(pool[i].id for i in s)) for _v, li, s in cands]
        keys = [("general", COMMON, str(objective), *team, a.key()) for team in ids]
        got = {k: self._setups[key] for k, key in enumerate(keys) if key in self._setups}
        todo = [k for k in range(len(cands)) if k not in got]
        failed: list[str] = []
        tasks = [(k, *ids[k], opts, self._common_sample()) for k in todo]
        for done, (k, mean, data, reason) in enumerate(
            materials_plan.dispatch(self.pool, tasks, cancel, task=materials_plan.pool_and_score), 1
        ):
            if mean is None:
                failed.append(f"{leaders[cands[k][1]].member}: {reason}")
            else:
                got[k] = (mean, data)
                self._hold_setup(keys[k], got[k])
            if progress is not None:
                progress(done, len(tasks))
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if not got:
            raise KeyError("no team could be planned within your materials: " + "; ".join(failed[:3]))
        obj.received(obj.RANK, objective)
        out = sorted(((got[k][0], *cands[k][1:]) for k in got), key=lambda r: (-r[0], r[1], r[2]))
        boards = {cands[k][1:]: got[k][1] for k in got}
        return out, failed, {team: data["plan_optimal"] for team, data in boards.items()}, boards

    def _ceilings(
        self,
        served,
        leaders,
        pool,
        chart_indices,
        on_refined,
        planned_boards,
        cancel,
        replan: bool,
        known: Mapping | None = None,
        both: bool = False,
    ):
        """Each served row's `song_max`: the run score if every ACTIVE fires, at the slot
        order its expectation plays, on the board its expectation is served on (refined,
        re-planned within the materials, as they are, or the plain develop) -- the top of
        the row's run law, what the detail shows as Max and the page sorts by Max. One pass
        in the workers; a row whose board cannot be rebuilt keeps None. `known`: the ceilings
        already measured on the board a row is served on (its level-2 refinement), kept.
        `both`: boards planned for the Max. The row plays the slot order that is best when
        every ACTIVE fires, so its `song_max` is that order's all-fire score (the value its plan
        was judged by) and its expectation (`best`) is read off the same board at that order."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        obj.received(obj.ORDER, obj.Objective.MAX if both else obj.Objective.EXPECTED)
        lpos = {c.id: k for k, c in enumerate(leaders)}
        position = {c.id: k for k, c in enumerate(pool)}
        keys, teams, refine, planned = [], [], [], []
        for row in served:
            li = lpos.get(row["leader"])
            if li is None or not all(m in position for m in row["members"]):
                continue
            s = tuple(sorted(position[m] for m in row["members"]))
            if known and (li, s) in known:
                row["song_max"] = float(known[(li, s)])
                continue
            if replan:
                board = planned_boards.get((li, s))
                if board is None:
                    continue
            else:
                board = None
            keys.append(row)
            teams.append(Team(leader=leaders[li], members=tuple(pool[i] for i in s)))
            refine.append(on_refined.get((li, s), 0))
            planned.append(board)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if both:
            pairs = self.pool.batch_both(teams, [chart_indices] * len(teams), refine, planned, max_order=True)
            for row, (expected, value) in zip(keys, pairs):
                row["best"], row["song_max"] = float(expected), float(value)
            return
        for row, value in zip(keys, self.pool.batch_ceiling(teams, chart_indices, refine, planned)):
            row["song_max"] = float(value)

    def _count_funnel(self, ranking, leaders, pool, chart_indices, lens: bool = False):
        """The REFINE_HEAD teams to refine, chosen from the search's best COUNTS_FUNNEL by a
        cheap estimate of their frequency node counts chosen (`parallel_refine.
        count_screen_value`, ~5 ms a team) rather than by the plain value, which buys every
        frequency node and so ranks some teams up to ~5 % low. Each keeps its plain value.
        `lens`: the ranking's values are the search's lens (`LENS_SEARCH`), so each team's
        plain value is scored here too, with its count screen, in one develop."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        funnel = list(ranking[:COUNTS_FUNNEL])
        if lens:
            teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for _v, li, s in funnel]
            head = count_funnel(self.pool, teams, chart_indices, lambda _k, value: value)
            return [(plain, funnel[k][1], funnel[k][2]) for k, plain in head]
        if len(funnel) <= REFINE_HEAD:
            return funnel
        teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for _v, li, s in funnel]
        screened = self.pool.batch_score(
            teams,
            chart_indices=chart_indices,
            refine_activation="screen",  # type: ignore[arg-type]
        )
        order = sorted(range(len(funnel)), key=lambda k: (-max(float(screened[k]), float(funnel[k][0])), k))
        return [funnel[k] for k in order[:REFINE_HEAD]]

    def _common_sample(self) -> tuple[int, ...]:
        """The charts a common setup's counts are screened on and its quick estimate is judged on:
        COMMON_SAMPLE note-spread charts of the engine's (all of them when it has no more), the
        same for every search of this engine."""
        if self._counts_charts is None:
            if len(self.charts) <= COMMON_SAMPLE:
                self._counts_charts = tuple(range(len(self.charts)))
            else:
                by_obj = {id(c): k for k, c in enumerate(self.charts)}
                self._counts_charts = tuple(
                    by_obj[id(c)] for c in two_stage.chart_sample(self.charts, COMMON_SAMPLE)
                )
        return self._counts_charts

    def _held_setup(self, key):
        """The setup this engine already solved for `key` (`SETUPS_HELD`), or None."""
        return self._setups.get(key)

    @staticmethod
    def _plan_setup_key(kind: str, a, objective, leader_id: str, member_ids, planned, *more) -> tuple:
        """The `SETUPS_HELD` key of a re-planned row's setup on every chart (COMMON): the objective,
        the team, its plan (the team's boards and every board bought) and the plan options it was made
        under -- one engine serves every set of plan options (`Assumptions.engine_key`)."""
        import json  # noqa: PLC0415

        plan = json.dumps([planned[0], planned[2]], sort_keys=True, default=str)
        return (kind, COMMON, str(objective), leader_id, tuple(member_ids), a.key(), *more, plan)

    def _setups_of(self, keys: Sequence[tuple], solve: Callable[[list[int]], Iterable]) -> list:
        """The setups of `keys`, in order: the ones this engine holds and, for the others,
        `solve(their positions)`'s, held from now on. Every held one is read before the first
        new one is held: holding drops the oldest entries (`SETUPS_HELD`), which may be the very
        ones this call found."""
        got = {k: self._setups[key] for k, key in enumerate(keys) if key in self._setups}
        new = [k for k in range(len(keys)) if k not in got]
        for k, value in zip(new, solve(new)):
            got[k] = value
            self._hold_setup(keys[k], value)
        return [got[k] for k in range(len(keys))]

    def _rating_deals(
        self,
        setups: dict,
        cands,
        leaders,
        pool,
        current,
        by_max: bool,
        top: int,
        cancel,
        own: dict,
        pins: Mapping | None = None,
        failed: list[str] | None = None,
    ) -> dict:
        """The Connect cards of the best rows' setups searched by the rating each is served at
        (`connect_exact.setup_deal`, in the workers): `setups[(leader index, set)]` becomes the
        setup with the better deal, its value, per-chart figures and payload. The rows are the
        `top` best by their present value and `connect_exact.RATING_ROWS_EXTRA` more; a row
        whose deal is not beaten keeps its own (every row when the exact deal is off).

        `own`: `{(leader index, set): (RatingSetup, payload)}`, another setup of some of them
        (the counts screened on the Max). The best of those are dealt too, and a row is served
        on the one worth more once both are: never below what it is worth without them. `pins`:
        the pinned sockets (`Assumptions.pinned`), whose cards every deal keeps where they are.
        A setup whose deal breaks one (`connect_exact.pinned_setup`), of any row, is replaced by
        its repaired deal (searched where the row is dealt, else as it is: `setup_repair`) whatever
        that is worth; one whose repair fails is tried once more as it is (`setup_repair`, the leaf
        alone). One still not repaired is dropped from `own`; in `setups` the row takes its `own`
        setup where that one holds the pins, else the row is left out. Returns `{row: why}` of the
        rows left out (none without pins); the caller serves the others. `failed` receives, for each
        row that keeps its own deal because the search of another one failed, `"<leader>: <reason>"`."""
        import connect_exact  # noqa: PLC0415
        import materials_plan  # noqa: PLC0415

        from hbuilder.solver import common_board as cb  # noqa: PLC0415

        # the rows to deal, as (the setups they are of, the row)
        head = [
            (held, c)
            for held in (setups, own)
            for c in sorted((c for c in cands if c in held), key=lambda c: (-held[c][0].value, c[0], c[1]))[
                : top + connect_exact.RATING_ROWS_EXTRA
            ]
        ]
        searched = len(head)
        why: dict = {}

        def breaks(held, c) -> bool:
            li, s = c
            try:
                return connect_exact.pinned_setup(
                    pinned, held[c][1], leaders[li].id, [pool[i].id for i in s]
                )[1]
            except ValueError as exc:  # a setup no deal can repair (it refunds a pinned socket)
                why[(id(held), c)] = str(exc)
                return True

        broken: set = set()
        if pins:
            pinned = materials_plan.pinned_leaf(self.pool.ctx, {"sockets": pins})
            broken = {(id(held), c) for held in (setups, own) for c in cands if c in held and breaks(held, c)}
            # every other row whose setup breaks a pin: its deal repaired, as it is
            dealt = {(id(held), c) for held, c in head}
            head += [
                (held, c)
                for held in (setups, own)
                for c in cands
                if (id(held), c) in broken and (id(held), c) not in dealt
            ]

        def deal(rows: list, searched: int) -> None:
            tasks = [
                (
                    k,
                    leaders[li].id,
                    tuple(pool[i].id for i in s),
                    held[(li, s)][1],
                    dict(current),
                    by_max,
                    pins or {},
                    k < searched,
                )
                for k, (held, (li, s)) in enumerate(rows)
            ]
            if not tasks:
                return
            for index, got, reason in materials_plan.dispatch(
                self.pool, tasks, cancel, task=connect_exact.rating_deal
            ):
                held, c = rows[index]
                repair = (id(held), c) in broken
                if got is None:
                    if repair:
                        why[(id(held), c)] = reason or "no repaired deal"
                    elif reason and failed is not None:
                        failed.append(f"{leaders[c[0]].member}: {reason}")
                    continue
                value, expected, maxima, played, data = got
                was = held[c][0]
                # a deal that breaks a pin never wins: its repair replaces it whatever it is worth
                if not repair and not value > was.value:
                    continue
                broken.discard((id(held), c))
                board = cb.from_payload(data, was.board.bench, was.board.bench_open)
                held[c] = (
                    dataclasses.replace(
                        was,
                        board=board,
                        value=value,
                        expected=tuple(expected),
                        maxima=tuple(maxima),
                        played=dict(played),
                    ),
                    data,
                )

        deal(head, searched)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        dropped: dict = {}
        if pins:
            # a repair that failed (the batch cannot score, a worker raised): once more as it is,
            # by the leaf alone
            deal([(held, c) for held in (setups, own) for c in cands if (id(held), c) in broken], 0)
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            # what is served keeps every pin: a setup left unrepaired is never served
            for c in [c for c in own if (id(own), c) in broken or breaks(own, c)]:
                del own[c]
            for c in cands:
                if c in setups and ((id(setups), c) in broken or breaks(setups, c)):
                    if c in own:
                        setups[c] = own.pop(c)
                    else:
                        dropped[c] = why.get((id(setups), c), "its setup was not repaired")
                        del setups[c]
        for c, setup in own.items():
            if c in setups and setup[0].value > setups[c][0].value:
                setups[c] = setup
        return dropped

    def _hold_setup(self, key, value) -> None:
        while len(self._setups) >= SETUPS_HELD:
            del self._setups[next(iter(self._setups))]
        self._setups[key] = value

    def _common_funnel(self, ranking, leaders, pool, rows: int, objective):
        """`(chosen, values, boards)` of In general on one setup per team made for `objective`: the best COMMON_FUNNEL
        teams of `ranking` in the order of their quick estimate (`RefinePool.batch_quick`), solved
        by `common_board.adaptive_head` until the next one cannot reach the `rows`-th value found
        (under `COMMON_RATIO`); `chosen` as `(plain value, leader index, set)`, `values` their
        exact means on their common setup, `boards` `{(leader index, set): its
        `common_board.payload`}`."""
        from hbuilder.domain.team import Team  # noqa: PLC0415
        from hbuilder.solver.common_board import adaptive_head, payload  # noqa: PLC0415

        funnel = [(float(v), li, s) for v, li, s in ranking[:COMMON_FUNNEL]]
        screen = self._common_sample()

        def team_of(k: int):
            _v, li, s = funnel[k]
            return Team(leader=leaders[li], members=tuple(pool[j] for j in s))

        def key_of(kind: str, k: int) -> tuple:
            _v, li, s = funnel[k]
            return (kind, COMMON, str(objective), leaders[li].id, tuple(pool[j].id for j in s))

        # the first deal of the teams estimated here, which their full solve starts from: kept for
        # this call only (a team whose estimate is held solves it again, the same deal)
        first: dict[int, Any] = {}

        def estimate(new: list[int]) -> list[float]:
            got = self.pool.batch_quick([team_of(k) for k in new], screen, objective)
            first.update((k, deal) for k, (_value, deal) in zip(new, got))
            return [float(value) for value, _deal in got]

        if len(funnel) <= rows + COMMON_EXTRA:
            quick = [v for v, _li, _s in funnel]  # every one is solved: no order to find
        else:
            # the estimates this engine has not made yet (`SETUPS_HELD`)
            quick = self._setups_of([key_of("quick", k) for k in range(len(funnel))], estimate)
        estimates = [(quick[k], *funnel[k]) for k in range(len(funnel))]
        solved: dict = {}

        def solve(chunk: list[int]) -> list[float]:
            # the teams this engine has not solved yet (`SETUPS_HELD`)
            held = self._setups_of(
                [key_of("general", i) for i in chunk],
                lambda new: [
                    (mean, payload(board, counts))
                    for mean, board, counts in self.pool.batch_common(
                        [team_of(chunk[n]) for n in new],
                        objective,
                        screen,
                        [first.pop(chunk[n], None) for n in new],
                    )
                ],
            )
            out = []
            for i, (mean, data) in zip(chunk, held):
                solved[i] = data
                out.append(mean)
            return out

        got = adaptive_head(
            [e for e, _v, _li, _s in estimates],
            solve,
            rows,
            COMMON_RATIO,
            minimum=rows + COMMON_EXTRA,
            batch=max(1, self.workers),
        )
        order = sorted(got, key=lambda i: (-got[i], i))
        chosen = [(estimates[i][1], estimates[i][2], estimates[i][3]) for i in order]
        values = [got[i] for i in order]
        boards = {(estimates[i][2], estimates[i][3]): solved[i] for i in order}
        return chosen, values, boards

    def _count_cooldowns(
        self, chosen, teams, refined, chart_indices, own: int | None = None, rows: int = RANKING
    ):
        """The refined teams within COUNTS_MARGIN of the best (at most COUNTS_HEAD), and those
        the best `rows` served are drawn from (`counted_rows`), refined once more at level 2
        (every combination of the members' frequency node counts), so that every row served is
        on the better of its two refinements, ranked by it.
        Returns the values, the level-2 ones where they are higher, each team's level, and
        `{chosen index: ceiling}` for the teams served at level 2 (measured on that board).
        `own`: the first `own` teams are the search's own head and the rest extras
        (`_extra_pairs`); the head's are chosen among themselves, as without the extras (each of
        them gets level 2 whenever it would without them), and the extras' among all."""
        refined = list(refined)
        levels = [1] * len(refined)
        ceilings: dict[int, float] = {}
        if not refined or not COUNTS_HEAD:
            return refined, levels, ceilings
        values = [max(float(v), float(plain)) for (plain, _li, _s), v in zip(chosen, refined)]
        own = len(values) if own is None or own <= 0 else min(own, len(values))

        def near_of(ks: range, floor: float) -> list[int]:
            return sorted((k for k in ks if values[k] >= floor), key=lambda k: (-values[k], k))[:COUNTS_HEAD]

        near = near_of(range(own), max(values[:own]) * (1.0 - COUNTS_MARGIN))
        near += near_of(range(own, len(values)), max(values) * (1.0 - COUNTS_MARGIN))
        # ...and the rows served: the head's chosen among themselves too, so that each of them
        # gets level 2 whenever it would without the extras
        served = counted_rows(values, range(own), rows, COUNTS_ROWS_MARGIN)
        served |= counted_rows(values, range(len(values)), rows, COUNTS_ROWS_MARGIN)
        near += sorted(served.difference(near), key=lambda k: (-values[k], k))
        counted = self.pool.batch_score_and_ceiling([teams[k] for k in near], chart_indices, 2)
        for k, (v, top) in zip(near, counted):
            if float(v) > float(refined[k]):
                refined[k] = v
                levels[k] = 2
                ceilings[k] = top
        return refined, levels, ceilings

    def refreshed(self, written: tuple) -> None:
        """The account's files as a search finds them (`materials_plan.account_written`). Written
        again since the last search and saying the same -- a refresh of the same account, which
        leaves this engine's key where it is -- the engine stays with what it worked out: its
        plans, its setups, its tables. What its searches left for the next ones to start from goes
        (the hints and the rows served), so the search after a refresh answers as the first search
        of an engine does, whether or not the refresh found anything new."""
        if self.written is not None and written != self.written:
            self.hints.clear()
            with _HELD_LOCK:
                self.__dict__.setdefault("held", {}).clear()
        self.written = written

    def _hold(self, key: tuple, teams: list[tuple[str, tuple[str, ...]]]) -> None:
        """Keep the teams a one-song request served for the next requests' extras (`_extra_pairs`):
        the newest HELD_REQUESTS requests."""
        with _HELD_LOCK:
            held = self.__dict__.setdefault("held", {})
            held.pop(key, None)
            held[key] = teams
            while len(held) > HELD_REQUESTS:
                del held[next(iter(held))]

    def _extra_pairs(
        self, song, key: tuple, lpos, position, require, allowed
    ) -> list[tuple[int, tuple[int, ...]]]:
        """The teams a one-song request (`key`, the search's hint key) may serve beside its own, as
        (leader index, sorted member positions): the rows served before for it, those served for
        it on the song's other chart, and those served for the song under other filters (the same
        plan options and objective). Only teams its filters allow: its leaders and pool, its
        required cards and no leader overlap."""
        with _HELD_LOCK:
            held = self.__dict__.setdefault("held", {})
            own = list(held.get(key, ()))
            others = [teams for k, teams in held.items() if k != key and k[0] == song and k[2:] == key[2:]]
        out: dict[tuple[int, tuple[int, ...]], None] = {}

        def add(teams) -> None:
            for leader, members in teams:
                if leader not in lpos or not all(m in position for m in members):
                    continue
                pair = (lpos[leader], tuple(sorted(position[m] for m in members)))
                if all(i in pair[1] for i in require) and (allowed is None or allowed(*pair)):
                    out[pair] = None

        add(own)
        with _SERVED_ACROSS_LOCK:
            across = [
                teams
                for (basis, diff, k), teams in _SERVED_ACROSS.items()
                if basis == self.basis and diff != self.difficulty and k == key
            ]
        for teams in across:
            add(teams)
        for teams in others:
            add(teams)
        return list(out)

    def _climbed(
        self, served, leaders, pool, score_pairs, chart_indices, require, allowed, cancel, low: float
    ) -> list:
        """The rows of a one-song search by Max (best first, on their best boards) with the teams a
        climb (`joint_search.climb`, on the search's own value `score_pairs`) from the best
        SERVED_CLIMB of them finds. When one it finds is worth more by that value than the weakest
        row shown, those not among the rows and worth `low` or more (the weakest of the head given
        its best boards) get theirs too, the best MAX_BOARDS_HEAD, and join the rows. Only teams
        the filters allow."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        lpos = {c.id: k for k, c in enumerate(leaders)}
        position = {c.id: k for k, c in enumerate(pool)}
        pairs = [
            (lpos[r["leader"]], tuple(sorted(position[m] for m in r["members"])))
            for r in served
            if r["leader"] in lpos and all(m in position for m in r["members"])
        ]
        if not pairs[:SERVED_CLIMB]:
            return served
        score = memoised(score_pairs, {}, cancel)
        floor = min(score(pairs[:SHOWN_ROWS]))
        got = joint_search.climb(pool, leaders, score, pairs[:SERVED_CLIMB], require=require, allowed=allowed)
        have = set(pairs)
        found = sorted(
            (
                (v, li, s)
                for v, li, s in got["ranking"]
                if (li, s) not in have
                and v >= low
                and all(i in s for i in require)
                and (allowed is None or allowed(li, s))
            ),
            key=lambda r: (-r[0], r[1], r[2]),
        )
        if not any(v > floor for v, _li, _s in found):
            return served
        new = [(li, s) for _v, li, s in found[:MAX_BOARDS_HEAD]]
        teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in new]
        singers = set(self.charts[chart_indices[0]].singers or ())
        added = []
        for (li, s), value, (level, e, c) in zip(new, score(new), self._max_boards(teams, chart_indices)):
            row = plain_row(leaders[li], [pool[i] for i in s], value, singers)
            row["best"], row["song_max"], row["refined"] = e, c, level
            added.append(row)
        return sorted(
            served + added, key=lambda t: -(t["song_max"] if t["song_max"] is not None else t["best"])
        )

    def _screen_for_replan(self, ranking, leaders, pool, chart_indices, also=None):
        """The search's best REPLAN_SCREEN teams re-ranked by their score with the
        activation nodes chosen jointly (each keeps the better of the two), so the
        REPLAN_CANDIDATES the exact plan gets are the ones its staircase favours.
        Only the order changes: the served numbers are the re-planned ones. `also`: a
        second ranking of the same teams (the plain order of a lens search), screened in the
        same batch; then both screened rankings are returned."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        heads = [ranking[:REPLAN_SCREEN]] + ([also[:REPLAN_SCREEN]] if also else [])
        keys = list(dict.fromkeys((li, s) for head in heads for _v, li, s in head))
        teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in keys]
        refined = dict(
            zip(keys, self.pool.batch_score(teams, chart_indices=chart_indices, refine_activation=True))
        )

        def screened(full, head):
            head = sorted(
                ((max(float(v), float(refined[(li, s)])), li, s) for v, li, s in head),
                key=lambda r: (-r[0], r[1], r[2]),
            )
            return head + list(full[REPLAN_SCREEN:])

        out = [screened(full, head) for full, head in zip((ranking, also), heads)]
        return (out[0], out[1]) if also else out[0]

    def acquire(self) -> Engine:
        """One more search holds this engine (`engine()` takes it for its caller)."""
        with self._users_lock:
            self._users += 1
        # the shared workers are not replaced while a search runs on them
        self.pool.lease()
        return self

    def release(self) -> None:
        """A search is done with this engine; the last one out of a closed engine closes its
        pool."""
        with self._users_lock:
            if self._users == 0:
                return  # not held: nothing to give back
            self._users -= 1
            last = self.closed and self._users == 0
        self.pool.unlease()
        if last:
            self._close_pools()

    def close(self) -> None:
        """Retire the engine. A search still running on it keeps its workers, context file and
        plan store until it ends (`release`): closing them under it would leave it to finish
        in one process, its workers unable to read a context file already deleted."""
        with self._users_lock:
            if self.closed:
                return
            self.closed = True
            busy = self._users > 0
        if not busy:
            self._close_pools()

    def _close_pools(self) -> None:
        for pool in getattr(self, "_others", {}).values():
            pool.close()
        self.pool.__exit__(None, None, None)

    # ------------------------------------------------------------------ sample
    def general_sample(
        self, *, emit: Callable[[dict], None] | None = None, cancel: threading.Event | None = None
    ) -> tuple[int, ...]:
        """The In general search's chart sample (indices into `self.charts`).
        A GENERAL_FITTED basis with one difficulty: the first FITTED_SAMPLE of the
        GENERAL_WIDE fitted charts (all kept in `self._wide`, for the climb), fitted
        once per engine (`two_stage.fitted_chart_sample` on SAMPLE_TRAIN random teams
        scored on every chart, ~8 s on 16 workers; kept for the engine's life, which
        a refresh ends). Otherwise the note-spread `two_stage.chart_sample` and no
        climb. The sample is fitted on the expectation for either objective: it depends on the
        engine alone, whichever search asks first."""
        if self._sample is not None:
            return self._sample
        if self.basis not in GENERAL_FITTED or self.levels or self.max_level is not None:
            by_obj = {id(c): k for k, c in enumerate(self.charts)}
            count = GENERAL_SAMPLE_BY_BASIS.get(self.basis, GENERAL_SAMPLE)
            self._sample = tuple(by_obj[id(c)] for c in two_stage.chart_sample(self.charts, count))
            self._wide = ()
            return self._sample
        import random  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        rng = random.Random(SAMPLE_SEED)
        holomems = [c.member for c in self.reps]
        teams = sorted(
            (
                Team(leader=rng.choice(self.reps), members=tuple(self.reps[i] for i in s))
                for s in two_stage.random_legal_sets(holomems, SAMPLE_TRAIN, rng)
            ),
            key=lambda t: t.leader.id,
        )
        scores: list[list[float]] = []
        step = max(1, len(teams) // 6)
        for at in range(0, len(teams), step):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            with self.lock:
                scores += self.pool.batch_score_per_chart(teams[at : at + step], refine_activation=SEARCH)
            if emit:
                emit(
                    {
                        "type": "progress",
                        "stage": "search",
                        "sub": "sample",
                        "done": len(scores),
                        "total": len(teams),
                    }
                )
        wide = tuple(two_stage.fitted_chart_sample(scores, max(GENERAL_WIDE, FITTED_SAMPLE)))
        self._wide, self._sample = wide, wide[:FITTED_SAMPLE]
        return self._sample

    def leader_factors(
        self, chart_indices: Sequence[int], objective: str, *, cancel: threading.Event | None = None
    ) -> dict[str, float]:
        """`{leader card id: factor}` for the chart sample `chart_indices`: how the leader's
        mean over every chart relates to her mean over the sample, against the average
        leader (see LEADER_REFERENCE), each the mean of `objective`'s figure. Measured once per
        engine, objective and sample; empty when the sample is every chart."""
        charts = tuple(chart_indices)
        if len(set(charts)) >= len(self.charts):
            return {}
        objective = obj.parse(objective)
        key = (str(objective), charts)
        got = self._leader_factors.get(key)
        if got is not None:
            return got
        import random  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        rng = random.Random(SAMPLE_SEED + 1)
        sets = two_stage.random_legal_sets([c.member for c in self.reps], LEADER_REFERENCE, rng)
        teams = [
            Team(leader=leader, members=tuple(self.reps[i] for i in s)) for leader in self.reps for s in sets
        ]
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        with self.lock:
            # the teams depend on the engine only (its cards, SAMPLE_SEED), not on the sample:
            # their means over every chart serve every sample's factors
            full = self._factor_full.get(str(objective))
            if full is None:
                full = self._factor_full[str(objective)] = self._search_values(teams, None, objective)
            part = self._search_values(teams, charts, objective)
        logs: dict[str, list[float]] = {}
        for team, f, p in zip(teams, full, part):
            if f > 0 and p > 0:
                logs.setdefault(team.leader.id, []).append(math.log(float(f) / float(p)))
        means = {lid: sum(v) / len(v) for lid, v in logs.items() if len(v) == len(sets)}
        centre = sum(means.values()) / len(means) if means else 0.0
        factors = {lid: math.exp(m - centre) for lid, m in means.items()}
        self._leader_factors[key] = factors
        return factors

    def _search_values(self, teams, chart_indices, objective, refine: str | None = SEARCH) -> list[float]:
        """Each team's mean of `objective`'s figure over `chart_indices` (None: every chart): the
        expectation, or the Max at the slot order best for it. `refine`: SEARCH, the value a search
        over several charts orders by; None, the plain develop with the bench's cards dealt."""
        by_max = {"ceiling": True, "max_order": True} if obj.parse(objective).by_max else {}
        return self.pool.batch_score(
            teams,
            chart_indices=chart_indices,
            refine_activation=refine,  # type: ignore[arg-type]
            **by_max,
        )

    def _other_charts(self, clears: int) -> tuple[dict[int, int], Any]:
        """`({chart index: position in the pool's charts}, pool)`: every song of this engine with
        another chart worth trying within the level the player clears (`ChartLibrary.contender`), and
        a pool on those charts in the engine's own workers. Kept for the engine's life."""
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))  # charts_all.json
        at: dict[int, int] = {}
        others: list = []
        for k, c in enumerate(self.charts):
            alt = library.contender(c.music_id, c.difficulty, clears)
            if alt is not None:
                at[k] = len(others)
                others.append(alt)
        key = tuple(song_table.chart_key(c) for c in others)
        with self.lock:
            if others and key not in self._others:
                self._others[key] = RefinePool(
                    dataclasses.replace(self.pool.ctx, charts=tuple(others), plan_store=None),
                    workers=self.workers,
                    shared=self.pool.shared,
                    leased=False,
                ).__enter__()
        return at, self._others.get(key)

    def _others_on(self, rows, tables, objective, clears: int, cancel) -> tuple[dict[int, int], list, Any]:
        """`({chart index: position of its other chart}, [{position: figures}] one per row, their pool)`:
        the songs worth trying at their other chart and each row's figures there, on the setup it is
        served on. Only the charts one of the best OTHER_CHART_SCREEN rows comes near on are scored on
        every row (`chart_check.worth_scoring`)."""
        at, pool = self._other_charts(clears)
        if not at or not rows:
            return {}, [{} for _ in rows], pool
        figure = int(obj.parse(objective).by_max)
        head = self._song_figures(rows[:OTHER_CHART_SCREEN], objective, cancel, pool)
        offset = len(self.charts)  # an other chart's index: after every song's own
        worth = chart_check.worth_scoring(
            {k: offset + p for k, p in at.items()},
            [
                {**{k: t[k][figure] for k in at}, **{offset + p: other[p][figure] for p in at.values()}}
                for t, other in zip(tables, head)
            ],
        )
        chosen = sorted(at[k] for k in worth)
        rest = self._song_figures(rows[len(head) :], objective, cancel, pool, chosen) if chosen else []
        scored = [{p: t[p] for p in chosen} for t in head] + [
            dict(zip(chosen, t)) for t in rest or [[] for _ in rows[len(head) :]]
        ]
        return {k: at[k] for k in worth}, scored, pool

    @staticmethod
    def _play_best(table: list, others: Mapping[int, int], there: Mapping[int, tuple], figure: int) -> dict:
        """`{chart index: position}` of the songs `table`'s row is worth more on at their other chart, by
        its `figure`, whatever the gain: the average adds the songs up (`chart_check.best_charts`). The
        table takes their figures."""
        offset = len(table)
        value = {k: v[figure] for k, v in enumerate(table)}
        value.update({offset + p: v[figure] for p, v in there.items()})
        played = chart_check.best_charts(offset, {k: offset + p for k, p in others.items()}, value)
        moved = {k: p - offset for k, p in enumerate(played) if p >= offset}
        for k, p in moved.items():
            table[k] = there[p]
        return moved

    def _own_setups(self, rows, tables, objective, a, cancel, pool=None, charts=None) -> list[dict]:
        """`[{position: (expectation, Max)}]`, one per row: the songs it is worth more on with a setup of
        their own than on its common one, whose figures `tables` are (`song_table.songs_task`). A row
        this engine already worked out is not solved again (`SETUPS_HELD`)."""
        import materials_plan  # noqa: PLC0415

        nodes_too = song_table.nodes_change(a)
        on = None if pool is None else tuple(song_table.chart_key(pool.ctx.charts[p]) for p in charts)
        keys = [
            (
                "songs",
                str(objective),
                r["leader"],
                tuple(r["members"]),
                a.key() if a is not None else None,
                on,
            )
            for r in rows
        ]
        got = {k: self._setups[key] for k, key in enumerate(keys) if key in self._setups}
        pins = a.pinned() if a is not None else {}
        tasks = [
            (
                k,
                r["leader"],
                tuple(r["members"]),
                r["common_board"],
                objective,
                nodes_too,
                tables[k],
                charts,
                pins,
            )
            for k, r in enumerate(rows)
            if k not in got
        ]
        for k, own, reason in materials_plan.dispatch(
            pool or self.pool, tasks, cancel, task=song_table.songs_task
        ):
            if own is None:
                if cancel is not None and cancel.is_set():
                    break
                raise RuntimeError(f"{rows[k]['leader_name']}: {reason}")
            got[k] = own
            self._hold_setup(keys[k], own)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        return [got[k] for k in range(len(rows))]

    def _fill_general(self, served, objective, clears: int | None, per_song: bool, a, cancel) -> None:
        """Each In general row's two averages and its table of songs, both figures at the slot order of
        `objective`: on its one setup, or (`per_song`) each song on the better of that one and its own.
        With `clears` each song is at whichever of its two charts the row is worth more on."""
        figure = int(obj.parse(objective).by_max)
        tables = self._song_figures(served, objective, cancel)
        others, there, pool = (
            self._others_on(served, tables, objective, clears, cancel)
            if clears
            else ({}, [{}] * len(served), None)
        )
        # no pool, no other chart to play (`others` is empty)
        other_charts = pool.ctx.charts if pool is not None else ()
        own: list[dict] | None = None
        own_there: list[dict] = []
        if per_song and served and served[0].get("common_board") is not None:
            own = self._own_setups(served, tables, objective, a, cancel)
            if others:
                at = sorted(others.values())
                known = [[t[p] for p in at] for t in there]
                found = self._own_setups(served, known, objective, a, cancel, pool, at)
                own_there = [{at[k]: pair for k, pair in f.items()} for f in found]
        for k, (row, table) in enumerate(zip(served, tables)):
            if own is not None:
                # the same row on one setup, for what its own setups add
                one = list(table)
                on_one = self._play_best(one, others, there[k], figure)
                row["setup"] = "song"
                row["common"] = dict(zip(("expected", "max"), song_table.means(one)))
                if on_one:
                    # its own choice of charts: a song may be worth more at the other one on this setup only
                    row["common"]["played"] = {
                        str(i): song_table.chart_key(other_charts[p]) for i, p in on_one.items()
                    }
                row["own_songs"] = len(own[k])
                for i, pair in own[k].items():
                    table[i] = pair
                if own_there:
                    there[k] = {**there[k], **own_there[k]}
            own_figures = list(table)
            moved = self._play_best(table, others, there[k], figure)
            if moved:
                row["played"] = {str(i): song_table.chart_key(other_charts[p]) for i, p in moved.items()}
                # each of those songs: the level of the chart it is played at and the figures of its
                # own chart, on the same setup (what the other chart gains for this team)
                row["moved"] = {
                    str(i): {
                        "level": other_charts[p].difficulty_level,
                        "own": [float(v) for v in own_figures[i]],
                    }
                    for i, p in moved.items()
                }
            expected, top_mean = song_table.means(table)
            if figure or moved or own is not None:
                row["best"] = expected
            row["song_max"] = top_mean
            row["per_chart"] = song_table.per_chart(table)

    def _song_figures(
        self, rows: Sequence[dict], objective, cancel, pool=None, charts: Sequence[int] | None = None
    ) -> list[list[tuple[float, float]]]:
        """Each In general row's `song_table.figures`: the expectation and the Max on every chart of
        this engine (or of `pool`, or of its `charts`), at the slot order of `objective`, on the row's
        common setup (within the wallet too) or on the boards as they are."""
        import materials_plan  # noqa: PLC0415

        tasks = [
            (k, r["leader"], tuple(r["members"]), r.get("common_board"), objective, charts)
            for k, r in enumerate(rows)
        ]
        got: dict = {}
        for index, table, reason in materials_plan.dispatch(
            pool or self.pool, tasks, cancel, task=song_table.figures_task
        ):
            if table is None:
                if cancel is not None and cancel.is_set():
                    break
                raise RuntimeError(f"{rows[index]['leader_name']}: {reason}")
            got[index] = table
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        return [got[k] for k in range(len(rows))]

    def _max_boards(self, teams, chart_indices) -> list[tuple[bool | int, float, float]]:
        """Per team `(level, expectation, Max)` on the board whose Max is highest: the plain
        develop (False), the activation refinement (True) or that and the frequency counts (2),
        each refined for `chart_indices` (`batch_score_and_ceiling`) on the Max itself
        (`parallel_refine.refined_team`); a tie keeps the lower level."""
        return self._best_boards(teams, chart_indices, "max")

    def _best_boards(self, teams, chart_indices, objective: str) -> list[tuple[bool | int, float, float]]:
        """`_max_boards`, the board chosen by the Max or (`objective` "expected") by the
        expectation: the number a one-song search serves a team at, the better of its plain and
        refined boards. A tie keeps the lower level."""
        objective = obj.received(obj.ORDER, objective)
        if not teams:
            return []
        # each team's boards are its own (one task per team): the ones worked out before are kept
        keys = [
            (str(objective), tuple(chart_indices), t.leader.id, tuple(m.id for m in t.members)) for t in teams
        ]
        held = self.__dict__.setdefault("boards_held", {})
        with _BOARDS_HELD_LOCK:
            got = {k: held[k] for k in keys if k in held}
        new = list(dict.fromkeys(k for k in keys if k not in got))
        if new:
            first = {k: t for k, t in zip(keys, teams)}
            for k, out in zip(new, self._work_boards([first[k] for k in new], chart_indices, objective)):
                got[k] = out
            with _BOARDS_HELD_LOCK:
                for k in new:
                    held[k] = got[k]
                while len(held) > BOARDS_HELD:
                    del held[next(iter(held))]
        return [got[k] for k in keys]

    def _work_boards(self, teams, chart_indices, objective) -> list[tuple[bool | int, float, float]]:
        """`_best_boards` worked out."""
        levels = (False, True, 2)
        at = 2 if objective.by_max else 1
        # by the Max, every board at the slot order that is best for it (its expectation there)
        best_order = objective == "max"
        per_team = (
            self.pool.batch_board_levels(teams, chart_indices[0], max_order=best_order)
            if len(chart_indices) == 1
            else zip(
                *(
                    self.pool.batch_score_and_ceiling(teams, chart_indices, level, max_order=best_order)
                    for level in levels
                )
            )
        )
        return [
            max(((level, *pair) for level, pair in zip(levels, scores)), key=lambda t: t[at])
            for scores in per_team
        ]

    def served_max(
        self, song: str, leader_id: str, member_ids: Sequence[str], assumptions: Assumptions | None = None
    ) -> float | None:
        """The Max a search with objective max serves for this one team on `song`, on the board
        its best rows are served on (`_max_boards`). None when a search would serve
        the team on another board (the account's: re-planned within the materials or its
        boards as they are), the song is not this engine's or a card is not in its pool; then
        only a search pinned to the team answers. Three evaluations of one team (a fraction of a
        second) where a pinned search scores its sample and rounds (~2,500 teams) for the same
        figure."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        a = self.assumptions if assumptions is None else assumptions
        if a is not None or song not in self.index:
            return None
        try:
            team = Team(leader=self.by_id[leader_id], members=tuple(self.by_id[m] for m in member_ids))
        except KeyError:
            return None
        return self._max_boards([team], (self.index[song],))[0][2]

    def served_value(
        self,
        song: str,
        leader_id: str,
        member_ids: Sequence[str],
        assumptions: Assumptions | None,
        objective: str,
        cancel: threading.Event | None = None,
    ) -> float | None:
        """`served_max` for either objective: the number a one-song search serves this team at
        (expected: the best expectation over its plain and refined boards; max: the best Max),
        or None where only a search pinned to the team answers (the account's boards, a song or
        card this engine lacks). Equal to that pinned search's on 16 of 16 teams (8 songs,
        maxed), at 0.1-0.6 s instead of 0.8-1.6 s."""
        objective = obj.parse(objective)
        a = self.assumptions if assumptions is None else assumptions
        if a is not None and a.replan and song in self.index:
            return self._planned_value(song, leader_id, member_ids, a, objective, cancel)
        if objective == "max":
            return self.served_max(song, leader_id, member_ids, assumptions)
        from hbuilder.domain.team import Team  # noqa: PLC0415

        if a is not None or song not in self.index:
            return None
        try:
            team = Team(leader=self.by_id[leader_id], members=tuple(self.by_id[m] for m in member_ids))
        except KeyError:
            return None
        return self._best_boards([team], (self.index[song],), "expected")[0][1]

    def planned_results(
        self,
        teams: Sequence[tuple[str, str, Sequence[str]]],
        assumptions: Assumptions | None,
        objective: str,
        cancel: threading.Event | None = None,
    ) -> list[dict | None]:
        """Each `(song, leader id, member ids)` re-planned within the materials for that song's
        chart, FOR `objective`, and served on that plan (`_planned`): `{"expected", "max",
        "board_state"}`, the figures and the team's board state of the SAME plan (by the Max, both
        read at the slot order best for the Max), in order, their plans solved together in the
        workers. None off a re-plan, for a song this engine lacks, or when the team cannot be
        planned."""
        a = self.assumptions if assumptions is None else assumptions
        out: list[dict | None] = [None] * len(teams)
        if a is None or not a.replan:
            return out
        at = [k for k, (song, _leader, _members) in enumerate(teams) if song in self.index]
        steps = [
            self._planned_steps(*teams[k], a, with_max=True, objective=objective, cancel=cancel) for k in at
        ]
        for k, got in zip(at, self._run_steps_together(steps, cancel)):
            out[k] = got if got is not None and got.get("max") is not None else None
        return out

    def _planned(self, *args, cancel: threading.Event | None = None, **kw) -> dict | None:
        """`_planned_steps`, its plans run here and now."""
        return self._run_steps(self._planned_steps(*args, cancel=cancel, **kw), cancel)

    def _planned_steps(
        self,
        song: str,
        leader_id: str,
        member_ids: Sequence[str],
        a: Assumptions,
        *,
        with_max: bool,
        objective: str,
        cancel: threading.Event | None = None,
    ):
        """The team planned for `song`'s chart (`_within_materials` on that one team, its plan's
        other candidates included, as a search pinned to it plans and serves it) and scored on
        that plan: `{"expected", "board_state"}` and, `with_max`, its `"max"` on the same board
        (None when the plan holds no board). None when a card is not in the pool or the wallet
        cannot fund a plan. A generator, as `_within_materials_steps`."""
        from hbuilder.domain.team import Team  # noqa: PLC0415

        pool, usable = candidates(self.reps, Filters())
        position = {c.id: k for k, c in enumerate(pool)}
        leader = next((c for c in usable if c.id == leader_id), None)
        if leader is None or not all(m in position for m in member_ids):
            return None
        s = tuple(sorted(position[m] for m in member_ids))
        chart_indices = (self.index[song],)
        try:
            ranked, _failed, _optimal, planned = yield from self._within_materials_steps(
                a, [(0.0, 0, s)], [leader], pool, song, chart_indices, cancel, objective=objective
            )
        except Unfunded:
            return None
        if not ranked:
            return None
        board = planned.get((0, s))
        out: dict = {"expected": float(ranked[0][0]), "board_state": board[0] if board is not None else None}
        objective = obj.received(obj.ORDER, objective)
        if objective.by_max:
            # planned for the Max: the ranking's value is the Max, the expectation is read
            # off the same board
            if board is None:
                return None
            # both at the slot order best for the Max, as the search serves a row planned for it
            # (`_ceilings`' `both`)
            team = Team(leader=leader, members=tuple(pool[i] for i in s))
            expected, value = self.pool.batch_both([team], [chart_indices], [0], [board], max_order=True)[0]
            out["expected"], out["max"] = float(expected), float(value)
        elif with_max:
            team = Team(leader=leader, members=tuple(pool[i] for i in s))
            out["max"] = (
                None
                if board is None
                else float(self.pool.batch_ceiling([team], chart_indices, [0], [board])[0])
            )
        return out

    def _planned_value(
        self,
        song: str,
        leader_id: str,
        member_ids: Sequence[str],
        a: Assumptions,
        objective: str,
        cancel: threading.Event | None = None,
    ) -> float | None:
        """`served_value` on boards re-planned within the materials (`_planned`): the team's
        expectation, or its Max on the same board."""
        got = self._planned(
            song, leader_id, member_ids, a, with_max=objective == "max", objective=objective, cancel=cancel
        )
        if got is None:
            return None
        return got["max"] if objective == "max" else got["expected"]

    def planned_values(
        self,
        teams: Sequence[tuple[str, str, Sequence[str]]],
        assumptions: Assumptions | None,
        objective: str,
        cancel: threading.Event | None = None,
        own_chart: bool = False,
        failed: dict[int, str] | None = None,
    ) -> list[float | None] | None:
        """`served_value` for several `(song, leader id, member ids)` re-planned within the
        materials, their plans solved TOGETHER in the workers (one batch: each team's first plan
        and its other candidates, as `_planned` solves them one team at a time); the same
        figures, in order, None for a team that cannot be planned. None off a re-plan. `own_chart`:
        each plan is the one a search of its chart alone serves (`served_plan`); the charts are then
        of one difficulty. `failed` receives, by a team's place in `teams`, why its plan failed, or a
        better one of it did (its figure is then its first plan's): a team the wallet funds no plan
        for is not among them."""
        import materials_plan  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        a = self.assumptions if assumptions is None else assumptions
        if a is None or not a.replan:
            return None
        objective = obj.parse(objective)
        at = next((self.index[song] for song, _leader, _members in teams if song in self.index), None)
        if at is None:
            return [None] * len(teams)
        opts = self._judged_opts(a, objective, (at,), own_chart)
        first = materials_plan.first_opts(opts)
        items, team_of = [], {}
        for k, (song, leader_id, member_ids) in enumerate(teams):
            members = tuple(member_ids)
            if song not in self.index or leader_id not in self.by_id:
                continue
            if not all(m in self.by_id for m in members):
                continue
            chart = self.charts[self.index[song]]
            plan_song = materials_plan.chart_song(song, chart.difficulty)
            carried = materials_plan.carried_plan(leader_id, members, plan_song, first)
            items.append((k, leader_id, members, plan_song, (self.index[song],), first, carried))
            team_of[k] = Team(leader=self.by_id[leader_id], members=tuple(self.by_id[m] for m in members))
        got: dict = {}
        held_of: dict = {}
        lost: dict = {}

        def on_plan(out):
            index, value, _state, reason, held = out
            if value is not None:
                got[index], held_of[index] = float(value), held
            elif reason != materials_plan.UNFUNDED:
                lost[index] = reason

        refined = materials_plan.plan_and_refine(
            self.pool,
            items,
            opts=opts,
            shown=len(items),
            rank=lambda k, value: (-value, k),
            cancel=cancel,
            on_plan=on_plan,
            missed=lost,
        )
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if failed is not None:
            failed.update(sorted(lost.items()))
        item_of = {it[0]: it for it in items}
        for k in got:
            if k in refined:
                got[k], _state, held_of[k] = refined[k]
            materials_plan.remember(*item_of[k][1:4], opts, held_of[k])
        values: list[float | None] = [None] * len(teams)
        if not objective.by_max:
            for k, value in got.items():
                values[k] = float(value)
            return values
        boards = {
            k: (held_of[k][1][0], held_of[k][1][1])
            for k in got
            if held_of.get(k) is not None and len(held_of[k]) > 1 and held_of[k][1] is not None
        }
        keys = sorted(boards)
        pairs = self.pool.batch_both(
            [team_of[k] for k in keys],
            [item_of[k][4] for k in keys],
            [0] * len(keys),
            [boards[k] for k in keys],
            # at the slot order best for the Max, as `_planned` and the search read it
            max_order=obj.received(obj.ORDER, objective).by_max,
        )
        for k, (_expected, value) in zip(keys, pairs):
            values[k] = float(value)
        return values

    # ------------------------------------------------------------------ search
    def search(
        self,
        song: str | None,
        filters: Filters | None = None,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel: threading.Event | None = None,
        top: int = RANKING,
        seed: int = 20261016,
        assumptions: Assumptions | None = None,
        objective: str,
        need: int | None = None,
        clears: int | None = None,
        setup: str = "common",
        effort: Mapping[str, Any] | None = None,
        start: Sequence[tuple[str, Sequence[str]]] = (),
        scores: dict | None = None,
        extras: bool = True,
        screened: bool = False,
    ) -> dict:
        """One search (`_search_steps`), its board plans run as it reaches them; on one song by Max
        (boards not re-planned) it climbs from its best rows too (`climb`). `extras` False: the
        search's own answer, with no extras (`_extra_pairs`) and no climb, for a caller whose next
        steps are chosen from each answer (Challenge Live): there a better row in one answer can
        change what the next step searches.

        `screened` (one song by Max): the teams come from the team screen where it covers the request
        (`screen`), planned and served with neither extras nor climb: both rank teams by the plain
        board's value, another scale than the screen's."""

        def answer(**teams) -> dict:
            return self._run_steps(
                self._search_steps(
                    song,
                    filters,
                    emit=emit,
                    cancel=cancel,
                    top=top,
                    seed=seed,
                    assumptions=assumptions,
                    objective=objective,
                    need=need,
                    clears=clears,
                    setup=setup,
                    effort=effort,
                    start=start,
                    scores=scores,
                    **teams,
                ),
                cancel,
            )

        if screened and song in self.index:
            chart = self.charts[self.index[song]]
            t0 = time.perf_counter()
            teams = self.screen(
                {song: chart},
                filters,
                assumptions=assumptions,
                objective=objective,
                keep=RANKING,
                cancel=cancel,
                led=SCREEN_LEADERS,
            )
            took = time.perf_counter() - t0
            if teams is not None:
                try:
                    got = answer(proposed=teams[song])
                    got["timings"]["search"] = round(took, 2)
                    return got
                except Unplanned as exc:  # no plan for any of them
                    _screen_note(exc)
        return answer(climb=extras, extras=extras)

    def screen(
        self,
        charts: Mapping[Hashable, Any],
        filters: Filters | None = None,
        *,
        assumptions: Assumptions | None = None,
        objective: str,
        keep: int,
        cancel: threading.Event | None = None,
        told: Callable[[Hashable], None] | None = None,
        led: int = 0,
    ) -> dict[Hashable, list[tuple[float, str, tuple[str, ...]]]] | None:
        """Each chart's teams by the team screen (`team_screen.propose`), best first, as `(its
        value, leader id, member ids)`: what `search_many`'s `proposed` takes. At least `keep` of
        them when the filters allow as many. The charts are any of the game's, of either
        difficulty. None when the screen does not cover the request (`screen_covers`), its kernel is
        missing, it cannot read a card, or a chart gets no team: the search answers without it.
        `led`: the best team of each of the first `led` leaders is among them too, after the others.

        `told(key)`: that chart's tables are about to be made."""
        a = self.assumptions if assumptions is None else assumptions
        if not screen_covers(self.basis, a, objective, self.play):
            return None
        import team_screen  # noqa: PLC0415

        filters = filters or Filters()
        pool, usable = candidates(self.reps, filters)
        leaders = matching_leaders(usable, filters)
        at = {c.id: k for k, c in enumerate(self.reps)}
        inside = {c.id for c in pool}
        if not leaders or any(c not in inside for c in filters.require):
            return None  # the search says what is wrong with the request
        check_legal(pool, leaders, filters)

        def check() -> None:
            if cancel is not None and cancel.is_set():
                raise Cancelled()

        try:
            tables = self._screen_tables(a, objective)
            replan = a is not None and a.replan
            how: dict[str, Any] = dict(
                leaders=[at[c.id] for c in leaders if c.costume_skill is not None or len(leaders) == 1],
                pool=[at[c.id] for c in pool],
                must=[at[c] for c in filters.require],
                apart=filters.no_leader_overlap,
                keep=keep + SCREEN_SPARE if replan else max(keep, SCREEN_BOARDS),
                # with nothing to pay for, many more teams come close to the best
                effort=team_screen.NORMAL if tables.curves.wallet is not None else team_screen.WIDE,
                threads=self.workers,
                check=check,
                led=led,
            )
            if len({c.member for c in leaders}) == 1:
                found = team_screen.propose(tables, charts, told=told, **how)
            else:
                found = {}
                for key, chart in charts.items():
                    if told is not None:
                        told(key)
                    found[key] = team_screen.propose_led(tables, chart, **how)
        except (RuntimeError, team_screen.Unreadable) as exc:
            _screen_note(exc)
            return None
        if not all(found.values()):
            _screen_note("no team on " + ", ".join(str(k) for k, teams in found.items() if not teams))
            return None
        if replan:
            for teams in found.values():
                least = teams[min(keep, len(teams)) - 1].value * (1 - SCREEN_SPARE_GAP)
                heads = {p.leader: p for p in reversed(teams)}.values() if led else ()
                teams[keep:] = [p for p in teams[keep:] if p.value >= least or p in heads]
        ids = [c.id for c in self.reps]
        return {
            key: [(p.value, ids[p.leader], tuple(ids[m] for m in p.members)) for p in teams]
            for key, teams in found.items()
        }

    def _screen_tables(self, a: Assumptions | None, objective: str) -> Any:
        """The team screen's reading of this account under `a` (`team_screen.AccountTables`), kept
        for the next request with the same options."""
        import materials_plan  # noqa: PLC0415
        import team_screen  # noqa: PLC0415

        key = None if a is None else a.key()
        with self.lock:
            if self._screened is None or self._screened[0] != key:
                asked = a or Assumptions(boards="plan", infinite=True, max_points=True, all_invited=True)
                opts = asked.plan_opts(objective)
                plan = team_screen.plan_inputs(
                    [c.id for c in self.reps],
                    {k: v for k, v in opts.items() if k not in materials_plan._NOT_SOLVER_OPTS},
                    maxed=a is None,
                )
                if plan is None:
                    raise team_screen.Unreadable("the board planner could not read the account")
                leaf = materials_plan.objective_leaf(self.pool.ctx, opts)
                self._screened = key, team_screen.AccountTables(leaf, plan, self.reps)
            return self._screened[1]

    def search_many(
        self,
        songs: Sequence[str],
        filters: Filters | None = None,
        *,
        cancel: threading.Event | None = None,
        top: int = RANKING,
        assumptions: Assumptions | None = None,
        objective: str,
        need: int | None = None,
        progress: Callable[[dict], None] | None = None,
        proposed: Mapping[str, Sequence[tuple[float, str, Sequence[str]]]] | None = None,
    ) -> list[dict]:
        """`search` for several songs, their board plans within the materials run TOGETHER: each
        song's teams are searched first, one song after another, then every song's plans go to
        the workers in one dispatch (`materials_plan.run_funnels`), and each answer is served.
        A search alone leaves most workers idle between the steps of its plans; together the
        songs fill them. Each task is the one its own search would run, with the rows served
        before beside its own (`_extra_pairs`), in `songs`' order. There is no climb (`search`'s
        by Max): it would add one per song to the costliest mode, so by Max a song searched
        alone can serve more.

        `progress` is told where the batch is, since no song is done before the last step:
        `{"phase": "search", "done": k, "total": n, "song": id}` as song k's teams start being
        searched, `{"phase": "plans", "done": d, "total": t}` after each board plan task that
        comes back, and `{"phase": "answers", ...}` (as "search") as song k's answer starts
        being put together. It changes nothing of the answers.

        `proposed`: each song's teams (`screen`), in place of its own search: they are planned and
        served as the teams a search finds are."""
        import materials_plan  # noqa: PLC0415

        songs = list(songs)

        def tell(phase: str, done: int, total: int, song: str | None = None) -> None:
            if progress is not None:
                progress({"phase": phase, "done": done, "total": total, **({"song": song} if song else {})})

        steps = [
            self._search_steps(
                song,
                filters,
                cancel=cancel,
                top=top,
                assumptions=assumptions,
                objective=objective,
                need=need,
                proposed=None if proposed is None else proposed[song],
            )
            for song in songs
        ]
        answers: list = [None] * len(steps)
        waiting: dict = {}
        for k, step in enumerate(steps):
            tell("search", k, len(steps), songs[k])
            try:
                waiting[k] = next(step)
            except StopIteration as stop:
                answers[k] = stop.value
        while waiting:
            materials_plan.run_funnels(
                self.pool,
                list(waiting.values()),
                cancel,
                None if progress is None else lambda done, total: tell("plans", done, total),
            )
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            going: dict = {}
            for at, k in enumerate(waiting):
                tell("answers", at, len(waiting), songs[k])
                try:
                    going[k] = steps[k].send(None)
                except StopIteration as stop:
                    answers[k] = stop.value
            waiting = going
        return answers

    def _search_steps(
        self,
        song: str | None,
        filters: Filters | None = None,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel: threading.Event | None = None,
        top: int = RANKING,
        seed: int = 20261016,
        assumptions: Assumptions | None = None,
        objective: str,
        need: int | None = None,
        clears: int | None = None,
        setup: str = "common",
        effort: Mapping[str, Any] | None = None,
        start: Sequence[tuple[str, Sequence[str]]] = (),
        scores: dict | None = None,
        climb: bool = False,
        extras: bool = True,
        proposed: Sequence[tuple[float, str, Sequence[str]]] | None = None,
    ):
        """A search, as a generator that yields the `materials_plan.Funnel` of its board plans
        within the materials (when it has them) and returns its answer: `search` runs it
        alone, `search_many` several together.

        `assumptions`: this search's (default the engine's); they may differ from the
        engine's only in what `Assumptions.engine_key` leaves out. `need`: the caller reads
        only the best `need` rows (`_within_materials`). `clears` (In general): the hardest level the
        player clears, stated by the request: each row then plays a song at its other chart within it
        where its setup is worth more there (`_best_charts`); None: every song at its own chart.
        `setup` (In general): "common", the row's one setup on every song; "song", each song on the
        better of that one and its own (`common_board.song_setups`), the rows ranked by that.
        `effort` (one song): how far the team search goes, `joint_search.search`'s own options in
        place of its defaults. `start`: teams (leader id, member ids) it scores first, with those of
        the last answer. `scores` (one song): what this search has scored, for another one of the same
        song, filters, assumptions and objective to answer from: the caller's dict, filled here.
        `climb` (one song by Max, boards not re-planned): the teams a climb from the best rows finds
        join them (SERVED_CLIMB). `extras` False: none of the teams served before join them.
        `proposed` (one song by Max): the teams `(value, leader id, member ids)` to plan and serve,
        best first (`screen`), in place of the ones the search would find.

        `objective` "max": on one song the search ranks every team by its Max, the run score
        if every ACTIVE fires, on the plain develop (no activation refinement: it chooses the
        nodes for the expectation); the rows come sorted by Max, each with its expectation
        on the same board. A high-score ranking keeps a player's best run, which a team with
        more chance-driven skills reaches more often than its expectation says. In general it is
        the average Max, one song one vote, on one setup for every song made for it (within the
        wallet, on a purchase planned and dealt for it), or on the boards as they are."""
        objective = obj.parse(objective)
        by_max = objective.by_max
        a = self.assumptions if assumptions is None else assumptions
        if (a is None) != (self.assumptions is None) or (
            a is not None and a.engine_key() != self.assumptions.engine_key()  # type: ignore[union-attr]
        ):
            raise ValueError("these assumptions are scored on another engine")
        replan = a is not None and a.replan
        # objective Max with the boards re-planned within the materials: a team's plan moves its
        # Max far more than its plain develop shows (m0161 on the account: +10 % for a team the
        # plain Max left out of the teams planned, the served #1 1.3 % below the expected
        # search's), so the search picks the teams to plan as the expected search does and only
        # the rows are ranked and served by Max
        search_by_max = by_max and not replan
        searched = obj.Objective.MAX if search_by_max else obj.Objective.EXPECTED
        filters = filters or Filters()
        general = not song
        # the pool and its filters first: a request no team can meet is answered before the
        # In general chart sample is drawn
        pool, usable = candidates(self.reps, filters)
        position = {c.id: k for k, c in enumerate(pool)}
        missing = [c for c in filters.require if c not in position]
        if missing:
            raise KeyError(
                f"required cards not in this pool: {missing}"
                + (" (Card pool is 5-star only)" if filters.members_five_star else "")
            )
        require = [position[c] for c in filters.require]
        leaders = matching_leaders(usable, filters)
        if not leaders:
            raise KeyError("no card in the pool matches the leader filter")
        check_legal(pool, leaders, filters)
        if general:
            chart = None
            chart_indices = self.general_sample(emit=emit, cancel=cancel)
            sample = [self.charts[k] for k in chart_indices]
        else:
            if song not in self.index:
                raise KeyError(f"no {self.difficulty} chart for {song!r}")
            chart = self.charts[self.index[song]]
            chart_indices = (self.index[song],)
        allowed = None
        if filters.no_leader_overlap:

            def allowed(li, s, leaders=leaders, pool=pool):
                return all(pool[i].member != leaders[li].member for i in s)

        lpos = {c.id: k for k, c in enumerate(leaders)}
        # the plan's options too: a search seeded by another option's teams would not be
        # the one that option gets on an engine of its own
        hint_key = (song, filters.key(), a.key() if a is not None else None) + (("max",) if by_max else ())
        # the song's singers lead with every proposed set (`joint_search`'s `always`): the
        # screen learns each set under its best leader, so a singer whose teams rank a few
        # % lower would be scored on a handful of sets and her own best sets never proposed
        # under her (a singer-filtered search can find a team above the unfiltered #1)
        sing = set((chart.singers or ()) if chart is not None else ())
        always = [k for k, c in enumerate(leaders) if "chr-" + c.id.split("-")[1] in sing]
        seeds = [
            (lpos[l], tuple(sorted(position[m] for m in ms)))
            for l, ms in (*self.hints.get(hint_key, ()), *start)
            if l in lpos and all(m in position for m in ms)
        ]
        # the teams served before that this request may serve beside its own (one song, boards not
        # re-planned): never its seeds, so its own answer stays what it would be without them
        extra_pairs = (
            []
            if general or replan or not extras or proposed is not None
            else self._extra_pairs(song, hint_key, lpos, position, require, allowed)
        )

        from hbuilder.domain.team import Team  # noqa: PLC0415

        # boards as they are (nothing to plan) or re-planned within the materials after the
        # search: no frequency count to choose on the board the search develops
        as_is = a is not None and (a.boards == "as_is" or a.replan)
        # ...but a search whose best teams are re-planned within the materials still ranks by
        # the lens: the exact plan chooses each team's counts, and the plain value would keep a
        # team that only shines with fewer frequency nodes out of the teams it plans (m0342:
        # a #1 0.85 % higher, the same #1 on four other songs, the same time). Boards as they
        # are have no count to choose
        lens = not general and ranks_by_lens(a, by_max=search_by_max)

        # a lens search re-planned within the materials keeps each team's plain value too, for
        # the plain order's pick (`LENS_UNION`)
        plain_of: dict | None = {} if lens and replan and LENS_UNION else None
        plain_order: list | None = None

        def score_pairs(pairs):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in pairs]
            if search_by_max and not general:
                # a ranking by Max: each team's Max, at the slot order that is best for it
                return self._search_values(teams, chart_indices, searched, refine=None)
            if plain_of is not None:
                both = self.pool.batch_score(
                    teams,
                    chart_indices=chart_indices,
                    refine_activation="lens_both",  # type: ignore[arg-type]
                )
                plain_of.update(zip(pairs, (float(p) for p, _b in both)))
                return [float(b) for _p, b in both]
            if general:
                # several charts: the search only orders, on the cheap value (SEARCH)
                values = self._search_values(teams, chart_indices, searched)
            else:
                values = self.pool.batch_score(
                    teams,
                    chart_indices=chart_indices,
                    refine_activation="lens" if lens else None,  # type: ignore[arg-type]
                )
            if factors:
                values = [float(v) * factors.get(leaders[li].id, 1.0) for v, (li, _s) in zip(values, pairs)]
            return values

        # In general the starts share what they scored (`REQUEST_MEMO`); on one song, the searches
        # the caller gives the same `scores` (else its own, for its extras and its climb), unless
        # each team's plain value is needed too
        shared = (
            ({} if REQUEST_MEMO else None)
            if general
            else (scores if scores is not None else {})
            if plain_of is None
            else None
        )
        score_pairs = memoised(score_pairs, shared, cancel)

        # In general each leader's sample scores are scaled by her own factor (LEADER_REFERENCE);
        # one leader needs none
        factors: dict[str, float] = {}
        wide_factors: dict[str, float] = {}
        if general and len(leaders) > 1:
            factors = self.leader_factors(chart_indices, searched, cancel=cancel)
            if len(self._wide) > len(chart_indices):
                wide_factors = self.leader_factors(self._wide, searched, cancel=cancel)
        # In general on the two-tier (fitted) sample the answer merges GENERAL_STARTS searches
        starts = GENERAL_STARTS if general and len(self._wide) > len(chart_indices) else 1
        on_round = SearchRounds(emit, starts)

        # every leader region is seeded (`outfit_tilt`), In general and on one song alike: on
        # one song the gate repair alone misses whole regions (Lui / Ocean Elegance's holoX set
        # on m0155, +1.0 %)
        tilt_of = outfit_tilt(pool)
        t0 = time.perf_counter()
        found: dict[str, Any]
        with self.lock:
            if proposed is not None:
                teams_of = ((v, lpos[l], tuple(sorted(position[m] for m in ms))) for v, l, ms in proposed)
                found = {"ranking": sorted(teams_of, key=lambda r: (-r[0], r[1], r[2])), "stats": {}}
            else:
                found = joint_search.search(
                    pool,
                    leaders,
                    score_pairs,
                    gate_of=self.mf.gate_of,
                    require=require,
                    allowed=allowed,
                    seeds=seeds,
                    always=always,
                    seed=seed,
                    on_round=on_round,
                    tilt_of=tilt_of,
                    **(effort or {}),
                )
            ranking = found["ranking"]
            # the extras the search did not rank, with the search's own value
            have = {(li, s) for _v, li, s in ranking}
            fresh = [p for p in extra_pairs if p not in have]
            extra_rows = [(float(v), li, s) for v, (li, s) in zip(score_pairs(fresh), fresh)] if fresh else []
            if starts > 1:
                # In general on the two-tier (fitted) sample: further independent starts,
                # merged. One search settles in one region of teams and the best can sit four
                # members away, never proposed; separate seeds settle on different sets
                merged = {(li, s): v for v, li, s in ranking}
                extra: Any
                for extra in range(1, starts):
                    on_round.next_start()
                    more = joint_search.search(
                        pool,
                        leaders,
                        score_pairs,
                        gate_of=self.mf.gate_of,
                        require=require,
                        allowed=allowed,
                        seed=seed + 104729 * extra,
                        on_round=on_round,
                        tilt_of=tilt_of,
                    )
                    merged.update({(li, s): v for v, li, s in more["ranking"]})
                ranking = sorted(
                    ((v, li, s) for (li, s), v in merged.items()), key=lambda r: (-r[0], r[1], r[2])
                )
            search_seconds = time.perf_counter() - t0
            if not ranking:
                raise KeyError("no legal team satisfies the filters")
            if emit:
                emit({"type": "progress", "stage": "refine", "evaluated": 0})
            level1_ceilings: dict[int, float] = {}  # chosen index -> its level-1 ceiling
            common_boards: dict = {}  # (leader index, set) -> its common setup (`common_board.payload`)
            if general:
                # the climb on the wide sample, from the search's best teams; its
                # best go to the full re-score first, then the search's own order
                wide = tuple(self._wide)
                climbed: dict = {"ranking": [], "stats": {"evals": 0}}
                if len(wide) > len(chart_indices):

                    def score_wide(pairs):
                        if cancel is not None and cancel.is_set():
                            raise Cancelled()
                        teams = [
                            Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in pairs
                        ]
                        values = self._search_values(teams, wide, searched)
                        if wide_factors:
                            values = [
                                float(v) * wide_factors.get(leaders[li].id, 1.0)
                                for v, (li, _s) in zip(values, pairs)
                            ]
                        return values

                    # the climb and the settle below share what they scored (`REQUEST_MEMO`)
                    score_wide = memoised(score_wide, {} if REQUEST_MEMO else None, cancel)
                    climbed = joint_search.climb(
                        pool,
                        leaders,
                        score_wide,
                        [(li, s) for _v, li, s in ranking[:CLIMB_START]],
                        polish=CLIMB_POLISH,
                        require=require,
                        allowed=allowed,
                    )
                # the climb's best CLIMB_RESCORE AND the search's own best GENERAL_RESCORE:
                # a climb scores hundreds of swaps, and letting them fill the re-score
                # would push the search's #1 out (a repeat seeded with the first answer
                # could serve a lower team)
                order = list(
                    dict.fromkeys(
                        [(li, s) for _v, li, s in climbed["ranking"][:CLIMB_RESCORE]]
                        + [(li, s) for _v, li, s in ranking[:GENERAL_RESCORE]]
                        + (leader_heads(ranking) if len(leaders) > 1 else [])
                    )
                )
                # every chart: the samples only chose the candidates; the served
                # numbers are the full means (plain leaf, board rebuilt per chart)
                cands = [(None, li, s) for li, s in order]
                teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for _v, li, s in cands]
                full = self._search_values(teams, None, searched, refine=None)
                sample_rank = {(li, s): k for k, (_v, li, s) in enumerate(cands, 1)}
                ranking = sorted(
                    ((float(v), li, s) for (_p, li, s), v in zip(cands, full)),
                    key=lambda r: (-r[0], r[1], r[2]),
                )
                if len(wide) > len(chart_indices) and SETTLE_FROM:
                    # SETTLE: the climb swapped the best teams by the wide sample, which does
                    # not order them as every chart does, so the full re-score's #1 may never
                    # have had its swaps tried. Climb again from the full re-score's best and
                    # re-score its best on every chart
                    settled = joint_search.climb(
                        pool,
                        leaders,
                        score_wide,
                        [(li, s) for _v, li, s in ranking[:SETTLE_FROM]],
                        neighbours=SETTLE_FROM,
                        polish=SETTLE_FROM,
                        require=require,
                        allowed=allowed,
                        pair_moves=SETTLE_PAIR_MOVES,
                    )
                    have = {(li, s) for _v, li, s in ranking}
                    extra = [(li, s) for _v, li, s in settled["ranking"] if (li, s) not in have][
                        :SETTLE_RESCORE
                    ]
                    if extra:
                        values = self._search_values(
                            [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in extra],
                            None,
                            searched,
                            refine=None,
                        )
                        for k, ((li, s), v) in enumerate(zip(extra, values), len(cands) + 1):
                            sample_rank[(li, s)] = k
                            ranking.append((float(v), li, s))
                        ranking.sort(key=lambda r: (-r[0], r[1], r[2]))
                chosen, refined, levels, counted_ceilings = [], [], [], {}
                if not as_is and not replan:
                    # ONE setup of the account for every chart: each row's number is its common
                    # board's (within the wallet the re-plan serves its own, `_within_materials`)
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    chosen, refined, common_boards = self._common_funnel(
                        ranking, leaders, pool, max(top, RANKING), objective
                    )
                    levels = [COMMON] * len(chosen)
            else:
                # the refinement: the best teams with their activation nodes chosen jointly; no
                # activation refinement on a board that is not the one served (`as_is` above)
                chosen = (
                    []
                    if as_is or search_by_max
                    else self._count_funnel(ranking, leaders, pool, chart_indices, lens=lens)
                )
                # the search's own head first, as it is without extras; then the extras that rank
                # with it, refined beside it
                own = len(chosen)
                if chosen and extra_rows:
                    taken = {(li, s) for _v, li, s in chosen}
                    value = {(li, s): v for v, li, s in ranking}
                    low = min(value[(li, s)] for _v, li, s in chosen)
                    beside = sorted(
                        (r for r in extra_rows if (r[1], r[2]) not in taken and r[0] >= low),
                        key=lambda r: (-r[0], r[1], r[2]),
                    )
                    if beside:
                        chosen = chosen + self._count_funnel(beside, leaders, pool, chart_indices, lens=lens)
                teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for _v, li, s in chosen]
                if teams and not replan:
                    # each refined team's ceiling from the same develop: the rows served on
                    # their level-1 board take it (`_ceilings`' known) instead of developing
                    # that board again (a re-planned row is served on another board)
                    both = self.pool.batch_score_and_ceiling(teams, chart_indices, True)
                    refined = [e for e, _c in both]
                    level1_ceilings = {k: c for k, (_e, c) in enumerate(both)}
                elif teams:
                    refined = self.pool.batch_score(
                        teams, chart_indices=chart_indices, refine_activation=True
                    )
                else:
                    refined = []
                # every row served on its best board (a re-planned row is served on its plan: only
                # the head near the best gets level 2 there, as before)
                refined, levels, counted_ceilings = self._count_cooldowns(
                    chosen, teams, refined, chart_indices, own, rows=0 if replan else max(top, RANKING)
                )
                if replan and plain_of:
                    plain_order = sorted(
                        ((plain_of[(li, s)], li, s) for _v, li, s in ranking if (li, s) in plain_of),
                        key=lambda r: (-r[0], r[1], r[2]),
                    )
                    ranking, plain_order = self._screen_for_replan(
                        ranking, leaders, pool, chart_indices, also=plain_order
                    )
                elif replan and proposed is None:
                    ranking = self._screen_for_replan(ranking, leaders, pool, chart_indices)
        # the page may list one team per leader: on the screen's teams, the best of each of the first
        # `SCREEN_LEADERS` is planned and served whatever its place (a caller that reads its `need` best
        # rows lists them as they are)
        heads: list = []
        if proposed is not None and need is None:
            heads = list({li: (v, li, s) for v, li, s in reversed(ranking)}.values())
            heads = sorted(heads, key=lambda r: (-r[0], r[1], r[2]))[:SCREEN_LEADERS]
        t_refine = time.perf_counter() - t0 - search_seconds
        # a row on its common setup is served at that setup's number, below its plain one or not:
        # the plain one is a board per song
        better = {
            (li, s): float(v) if level == COMMON else max(float(v), plain)
            for (plain, li, s), v, level in zip(chosen, refined, levels)
        }
        # the rows served on their REFINED board, with the refinement level the value was
        # served at (a refinement that found nothing better leaves the row on the plain
        # develop's)
        on_refined = {
            (li, s): levels[k]
            for k, ((plain, li, s), v) in enumerate(zip(chosen, refined))
            if float(v) >= plain or levels[k] == COMMON
        }
        materials_failed: list[str] = []
        plan_optimal: dict | None = None  # set when the boards were re-planned
        planned_boards: dict = {}  # (leader index, set) -> its re-planned board
        t_replan = time.perf_counter()
        if replan:
            if emit:
                emit({"type": "progress", "stage": "refine", "evaluated": 0, "sub": "materials"})
            told = (
                (
                    lambda k, n: emit(
                        {"type": "progress", "stage": "refine", "sub": "materials", "done": k, "total": n}
                    )
                )
                if emit
                else None
            )
            if general:
                ranking, materials_failed, plan_optimal, common_boards = self._general_within_materials(
                    a, ranking, leaders, pool, objective, cancel, told
                )
            else:
                (
                    ranking,
                    materials_failed,
                    plan_optimal,
                    planned_boards,
                ) = yield from self._within_materials_steps(
                    a,
                    ranking,
                    leaders,
                    pool,
                    song,
                    chart_indices,
                    cancel,
                    also=heads or plain_order,
                    always=[(li, s) for _v, li, s in heads],
                    progress=told,
                    objective=objective,
                    need=need,
                    own_chart=True,
                    named=proposed is not None,
                )
            better = {}
        t_replan = time.perf_counter() - t_replan
        singers = set((chart.singers or ()) if chart is not None else ())

        def team(value, li, s):
            leader = leaders[li]
            members = [pool[i] for i in s]
            ref = better.get((li, s))
            row = plain_row(leader, members, value, singers)
            if ref is not None:
                # the refinement level the value was served at: True (1) moves the
                # activation nodes one at a time, 2 also tried every frequency count;
                # In general, COMMON: one setup for every chart (`common_board`)
                level = on_refined.get((li, s), 1)
                row.update(best=ref, best_plain=value, refined=True if level == 1 else level)
            if plan_optimal is not None:
                # False: a solve of this team's plan stopped on the solver's node limit
                row["plan_optimal"] = plan_optimal.get((li, s))
            common = common_boards.get((li, s))
            if common is not None:
                # the setup the number is played on (`common_board.payload`): the team's boards
                # (nodes and sockets) and the card in every bench socket, the same on every chart;
                # the detail and an export score it as it is (a re-planned row's too)
                row["common_board"] = common
                row["refined"] = COMMON
            return row

        # refined: only the refined head, so every served value is on the same basis
        served = [team(v, li, s) for v, li, s in (chosen if better else ranking)]
        served.sort(key=lambda t: -t["best"])
        # a setup per song orders the rows its own way, and a one-song search by Max takes the best
        # MAX_BOARDS_HEAD of its plain order to the best boards: more rows are worked out than served
        max_head = MAX_BOARDS_HEAD if search_by_max and not general else 0
        cut = max(top, RANKING, max_head, SONG_SETUP_TEAMS if general and setup == "song" else 0)
        served = served[:cut]
        t_ceiling = time.perf_counter()
        # The Max head gets its ceiling together with its best board below.
        n_head = min(max_head, len(served))
        # by Max, the weakest of the head by the search's value: a team below it gets no best boards
        low = served[n_head - 1]["best"] if n_head else -math.inf
        if heads and not replan:
            # a leader's best team below the cut gets its best boards with the head
            listed = {(lpos[r["leader"]], tuple(sorted(position[m] for m in r["members"]))) for r in served}
            past = [team(v, li, s) for v, li, s in heads if (li, s) not in listed]
            served[n_head:n_head] = past
            n_head += len(past)
        if extra_rows and not better:
            # the extras beside rows served at their search value (refined ones are in `chosen`):
            # by Max those that rank with the head get their best boards with it (at most as many)
            listed = {(lpos[r["leader"]], tuple(sorted(position[m] for m in r["members"]))) for r in served}
            beside = [
                team(v, li, s)
                for v, li, s in sorted(extra_rows, key=lambda r: (-r[0], r[1], r[2]))
                if (li, s) not in listed and (v >= low or not search_by_max)
            ][: max_head if search_by_max else None]
            if search_by_max:
                served[n_head:n_head] = beside
                n_head += len(beside)
            else:
                served = sorted(served + beside, key=lambda t: -t["best"])[:cut]
        if not general and served:
            # the level-2 rows' ceilings were measured with their expectation (one develop)
            known = {
                (li, s): counted_ceilings[k]
                for k, (_plain, li, s) in enumerate(chosen)
                if k in counted_ceilings and on_refined.get((li, s)) == 2
            }
            # ...and the level-1 rows' with their level-1 expectation
            known.update(
                {
                    (li, s): level1_ceilings[k]
                    for k, (_plain, li, s) in enumerate(chosen)
                    if k in level1_ceilings and on_refined.get((li, s)) == 1
                }
            )
            self._ceilings(
                served[n_head:],
                leaders,
                pool,
                chart_indices,
                on_refined,
                planned_boards,
                cancel,
                replan,
                known,
                # a ranking by Max (boards planned for the Max, or not planned within the
                # materials): each row plays the order best for the Max, and its expectation
                # comes off its board at that order with its Max
                both=by_max,
            )
            if by_max and replan:
                # a row whose plan holds no board has only the plan's Max, not its expectation:
                # it is not served with one figure in the place of the other
                served = [r for r in served if r["song_max"] is not None]
        if general:
            # each row's two averages, from its table of songs; by the Max both at the order of the
            # Max, as a one-song row reads them
            self._fill_general(served, objective, clears, setup == "song", a, cancel)
            served.sort(key=lambda t: -(t["song_max"] if by_max else t["best"]))
            served = served[: max(top, RANKING)]
        if by_max and served:
            if not replan and not general:
                # the search's values are the plain develop's Max; the best rows on the board
                # whose Max is highest (`_max_boards`), the others' expectation on the plain one
                teams = [
                    Team(
                        leader=leaders[lpos[r["leader"]]],
                        members=tuple(pool[position[m]] for m in r["members"]),
                    )
                    for r in served
                ]
                for row, (level, e, c) in zip(served, self._max_boards(teams[:n_head], chart_indices)):
                    row["best"], row["song_max"], row["refined"] = e, c, level
                # the rows past the head have their Max and their expectation already, off the
                # plain develop at the order best for the Max (`_ceilings`' `both`)
            served.sort(key=lambda t: -(t["song_max"] if t["song_max"] is not None else t["best"]))
            if climb and search_by_max and not general:
                served = self._climbed(
                    served, leaders, pool, score_pairs, chart_indices, require, allowed, cancel, low
                )
            rest = served[max(top, RANKING) :]
            served = served[: max(top, RANKING)]
            if heads:
                listed_leaders = {r["leader"] for r in served}
                best_of = {r["leader"]: r for r in reversed(rest)}
                served += [r for r in rest if r["leader"] not in listed_leaders and r is best_of[r["leader"]]]
        t_ceiling = time.perf_counter() - t_ceiling
        # each leader's best team, with its next sets as alternatives
        by_leader: dict[str, list[dict]]
        rows, by_leader = [], {}
        for t in served:
            by_leader.setdefault(t["leader"], []).append(t)
        for ts in by_leader.values():
            head = {k: v for k, v in ts[0].items() if k != "per_chart"}  # `ranking` carries it
            head["alternatives"] = [alternative(t) for t in ts[1 : 1 + ALTERNATIVES]]
            rows.append(head)
        rows.sort(key=lambda t: -((t["song_max"] or t["best"]) if by_max else t["best"]))
        # the next request's seeds: the search's best
        self.hints[hint_key] = [
            (leaders[li].id, tuple(pool[i].id for i in s)) for _v, li, s in ranking[:HINTS]
        ]
        if not general and not replan:
            # ... and the extras of the next ones (`_extra_pairs`): those and every row served
            self._hold(
                hint_key,
                list(
                    dict.fromkeys(self.hints[hint_key] + [(t["leader"], tuple(t["members"])) for t in served])
                ),
            )
            with _SERVED_ACROSS_LOCK:
                _SERVED_ACROSS.pop((self.basis, self.difficulty, hint_key), None)
                _SERVED_ACROSS[(self.basis, self.difficulty, hint_key)] = [
                    (t["leader"], tuple(t["members"])) for t in served[:SHOWN_ROWS]
                ]
                while len(_SERVED_ACROSS) > SERVED_ACROSS_HELD:
                    del _SERVED_ACROSS[next(iter(_SERVED_ACROSS))]
        stats = found["stats"]
        extra = {}
        # In general on one setup per team for the rows served (`_common_funnel`)
        counted = general and bool(common_boards)
        if general:
            first = (lpos[served[0]["leader"]], tuple(sorted(position[m] for m in served[0]["members"])))
            extra = {
                "charts": len(self.charts),
                # the chart each figure of a row's `per_chart` is on
                "chart_keys": [song_table.chart_key(c) for c in self.charts],
                "levels": list(self.levels) if self.levels else None,
                **({"max_level": self.max_level} if self.max_level is not None else {}),
                "sample": [
                    f"{c.music_id}/{c.difficulty}"
                    if self.levels or self.max_level is not None
                    else c.music_id
                    for c in sample
                ],
                "rescored": len(ranking),
                # where the served #1 stood in the sample's order (1 = the sample agreed)
                "best_sample_rank": sample_rank.get(first),
            }
        # the boards a mean is taken on: the account's boards as they are ("Optimize Holomem
        # Boards" off), or one common setup per team (the same nodes and Connect cards on every
        # song); a song search's board is its song's
        per_song = (
            "on your Holomem Boards as they are"
            if a is not None and a.boards == "as_is"
            else "each song on the Connect cards best for it, over the same purchases"
            if counted and setup == "song" and replan
            else "each song on the Holomem Boards best for it"
            if counted and setup == "song"
            else "on one common board for every song: the same nodes and Connect cards, team and bench"
            if counted
            else "the board rebuilt per song"
        )
        averaged = "mean Max (every Active fires)" if by_max else "mean score"
        import materials_plan  # noqa: PLC0415

        # what went wrong with the workers during this search (each batch finished anyway)
        take = getattr(self.pool, "take_warnings", None)
        warnings = take() if take is not None else []
        return {
            **extra,
            **({"warnings": warnings} if warnings else {}),
            "scope": "general" if general else "song",
            "song": song or None,
            "certified": False,
            "state": "fresh",
            "basis_id": self.basis,
            "basis": (a.describe() if a is not None else leaf_inputs.basis_text(self.basis)),
            "assumptions": assumptions_doc(a) if a else None,
            "notes": a.notes(
                screened=None if proposed is None else len(plan_optimal or ()) + len(materials_failed)
            )
            if a
            else [],
            "difficulty": self.difficulty,
            "written": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "objective": (
                (
                    f"{averaged} over every song at its hardest chart up to level {self.levels[1]}, "
                    f"the charts of level {self.levels[0]} or more ({len(self.charts)} charts), {per_song}"
                )
                if general and self.levels
                else (
                    f"{averaged} over every song at its hardest chart up to level {self.max_level} "
                    f"({len(self.charts)} charts), {per_song}"
                )
                if general and self.max_level is not None
                else f"{averaged} over every {self.difficulty} chart, {per_song}"
                if general
                else f"Max (every Active fires) on this song's {self.difficulty} chart"
                if by_max
                else f"expected score on this song's {self.difficulty} chart"
            )
            + (
                f" in Multi Live: score + {self.play[2]:g} x the score inside the fever section, each "
                "note's bonus rounded up on its own (the player's contribution to the room's MULTI SCORE), "
                "the fever assumed to succeed"
                if self.play[2]
                else ""
            ),
            "method": (
                "joint leader + members search on a chart sample, run for this request "
                "(no cache); the best teams re-scored on every chart"
                + (
                    ", the best of them on one common board each (nodes, activation-frequency counts "
                    "and Connect cards chosen for every song at once)"
                    if counted
                    else ""
                )
                if general
                else "joint leader + members search, run for this request "
                "(no cache); the best teams re-scored with the activation refinement"
            ),
            "on_demand": True,
            # only a search with a setup per song says so
            **({"setup": "song"} if general and any(r.get("setup") for r in served) else {}),
            # only a search by Max says so: the answer by the expectation is unchanged
            **({"ranked_by": objective} if by_max else {}),
            "play": play_payload(self.play),
            "singers": sorted(singers),
            "singer_type": getattr(chart, "singer_type", None),
            "leaders": len(leaders),
            "searched_leaders": len(leaders),
            "legal_sets": stats.get("legal_sets"),
            "exact_evals": stats.get("exact_evals"),
            "seconds": round(time.perf_counter() - t0, 2),
            # `replan`: the exact plans within the materials, most of a search that has
            # them (about two thirds of the time); `refine` stops before them
            "timings": {
                "search": round(search_seconds, 2),
                "refine": round(t_refine, 2),
                "replan": round(t_replan, 2),
                "ceiling": round(t_ceiling, 2),
                "engine_start": round(self.started_seconds, 2),
            },
            "seeded": len(seeds),
            "filters": dataclasses.asdict(filters),
            "materials_failed": materials_failed,
            **materials_plan.partial(materials_failed),
            "build": {"running": False},
            "rows": rows[:ROWS],
            # past the last row, the best teams of the leaders with none above it
            "ranking": served[:top] + (served[max(top, RANKING) :] if heads else []),
            "ranking_size": len(served),
        }

    # ------------------------------------------------------------ merged (Holomem Rating)
    def search_merged(
        self,
        filters: Filters | None = None,
        *,
        current: Mapping[str, int] | None = None,
        objective: str,
        emit: Callable[[dict], None] | None = None,
        cancel: threading.Event | None = None,
        top: int = MERGED_ROWS,
        seed: int = 20261016,
        assumptions: Assumptions | None = None,
    ) -> dict:
        """ONE team for every chart of this engine (`chart_keys`: one chart per song), ranked
        by the holomem's rating once each song is played with it (`rating.merged_value`: her
        best three songs, each at `ceil(score / 5000)`, kept above `current`'s records; the
        mean score breaks a tie). `objective` "max" rates each chart by its Max (every ACTIVE
        fires), "expected" by its expectation.

        Boards: as the engine plans them (one board for every song with `board_cast`, else
        each song on its own) or, within the materials, re-planned: one plan for every song
        with `board_cast`, else one plan per song for the teams selected within the wallet."""
        from hbuilder.domain import rating  # noqa: PLC0415
        from hbuilder.domain.team import Team  # noqa: PLC0415
        from hbuilder.solver.common_board import played_charts  # noqa: PLC0415

        if not self.chart_keys:
            raise ValueError("a merged search needs an engine on a list of charts")
        objective = obj.parse(objective)
        a = self.assumptions if assumptions is None else assumptions
        if (a is None) != (self.assumptions is None) or (
            a is not None and a.engine_key() != self.assumptions.engine_key()  # type: ignore[union-attr]
        ):
            raise ValueError("these assumptions are scored on another engine")
        by_max = objective.by_max
        replan = a is not None and a.replan
        filters = filters or Filters()
        chart_indices = tuple(range(len(self.charts)))
        music_ids = [c.music_id for c in self.charts]
        # each song's first chart, the one the search ranks the teams on; a second chart of a song
        # (its other difficulty, with one board for every song) is rated on the served setups
        first_of: dict[str, int] = {}
        for k, music_id in enumerate(music_ids):
            first_of.setdefault(music_id, k)
        lens_indices = tuple(sorted(first_of.values()))
        lens_music = [music_ids[k] for k in lens_indices]
        current = dict(current or {})
        pool, usable = candidates(self.reps, filters)
        position = {c.id: k for k, c in enumerate(pool)}
        missing = [c for c in filters.require if c not in position]
        if missing:
            raise KeyError(f"required cards not in this pool: {missing}")
        require = [position[c] for c in filters.require]
        leaders = matching_leaders(usable, filters)
        if not leaders:
            raise KeyError("no card in the pool matches the leader filter")
        check_legal(pool, leaders, filters)
        allowed = None
        if filters.no_leader_overlap:

            def allowed(li, s, leaders=leaders, pool=pool):
                return all(pool[i].member != leaders[li].member for i in s)

        lpos = {c.id: k for k, c in enumerate(leaders)}

        if len(chart_indices) == 1 and self.board_cast is None and not replan:
            chart_key = self.chart_keys[0]
            result = self.search(
                chart_key,
                filters,
                objective=objective,
                assumptions=a,
                seed=seed,
                emit=emit,
                cancel=cancel,
                top=RANKING,
            )
            rows = []
            for row in result["ranking"]:
                score = row["song_max"] if by_max else row["best"]
                total = rating.merged_value([score], music_ids, current)
                rows.append(
                    {
                        **row,
                        "rating": rating.merged_rating(total),
                        "board_state": None,
                        "charts": [
                            {
                                "key": chart_key,
                                "expected": row["best"],
                                "max": row["song_max"],
                                "rating": rating.song_rating(score),
                                "refined": row["refined"],
                            }
                        ],
                    }
                )
            rows.sort(
                key=lambda r: (
                    -r["rating"],
                    -(r["song_max"] if by_max else r["best"]),
                    lpos[r["leader"]],
                    tuple(sorted(position[c] for c in r["members"])),
                )
            )
            return {
                **{
                    key: result[key]
                    for key in (
                        "basis_id",
                        "basis",
                        "assumptions",
                        "notes",
                        "play",
                        "filters",
                        "materials_failed",
                        "leaders",
                        "legal_sets",
                        "exact_evals",
                        "seconds",
                        "timings",
                    )
                },
                "scope": "merged",
                "charts": [chart_key],
                "ranked_by": objective,
                "one_board": False,
                "shared_board": None,
                "rows": rows[:top],
            }

        def team_of(li, s):
            return Team(leader=leaders[li], members=tuple(pool[i] for i in s))

        def value(scores):
            return rating.merged_value(scores, music_ids, current)

        def lens_value(scores):
            return rating.merged_value(scores, lens_music, current)

        def score_pairs(pairs):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            # by the Max, each chart's Max at the slot order best for it
            per = self.pool.batch_score_per_chart(
                [team_of(li, s) for li, s in pairs], lens_indices, ceiling=by_max, max_order=by_max
            )
            return [lens_value(p) for p in per]

        hint_key = ("merged", self.chart_keys, filters.key(), a.key() if a is not None else None, objective)
        seeds = [
            (lpos[l], tuple(sorted(position[m] for m in ms)))
            for l, ms in self.hints.get(hint_key, ())
            if l in lpos and all(m in position for m in ms)
        ]
        t0 = time.perf_counter()
        with self.lock:
            found = joint_search.search(
                pool,
                leaders,
                score_pairs,
                gate_of=self.mf.gate_of,
                require=require,
                allowed=allowed,
                seeds=seeds,
                seed=seed,
                on_round=SearchRounds(emit, 1),
                tilt_of=outfit_tilt(pool),
            )
            ranking = found["ranking"]
            if not ranking:
                raise KeyError("no legal team satisfies the filters")
            search_seconds = time.perf_counter() - t0
            # (leader index, set) -> the board each chart is served on: None (planned by the
            # engine), one (team board state, bench) for every chart, or one per chart
            boards: dict[tuple, list] = {}
            failed: list[str] = []
            notes: list[str] = []
            # ONE board for every song: each served team on its setup for the rating
            # (`common_board.rating_setup`), `{(leader index, set): (RatingSetup, payload)}`
            setups: dict[tuple, tuple] = {}
            # (leader index, set) -> whether each of its plans within the materials ended by itself
            plan_flags: dict[tuple, list] = {}
            t_replan = time.perf_counter()
            if a is not None and a.replan:
                if emit:
                    emit({"type": "progress", "stage": "refine", "evaluated": 0, "sub": "materials"})
                if self.board_cast is not None:
                    rep = shared_plan_chart(self.chart_keys, self.charts, self.board_cast)
                    # the setup is bought, dealt and rated for the objective: the representative
                    # chart's plan judged by it, then the rating of the setup on every chart
                    _out, failed, opt, planned = self._within_materials(
                        a,
                        ranking,
                        leaders,
                        pool,
                        rep,
                        lens_indices,
                        cancel,
                        rating_out=(current, setups),
                        objective=objective,
                    )
                    notes.append(
                        f"{len(setups)} teams have one setup for every song planned under your constraints."
                    )
                    for key in setups:
                        boards[key] = [planned.get(key)] * len(self.charts)
                        plan_flags[key] = [opt.get(key)]
                else:
                    import materials_plan  # noqa: PLC0415

                    head = ranking[:REPLAN_CANDIDATES]
                    if len(head) > MERGED_MAX_ROWS:
                        selected = materials_plan.screen_rating_teams(
                            self.pool,
                            [team_of(li, s) for _, li, s in head],
                            self.chart_keys,
                            # under the judge of the final pass: a screening plan is held with
                            # the Connect cards that judge chose for it
                            materials_plan.judged_opts(
                                a.plan_opts(objective),
                                a,
                                self.difficulty,
                                self.pool.ctx,
                                self.levels if self.max_level is None else ["up to", self.max_level],
                            ),
                            value,
                            MERGED_MAX_ROWS,
                            cancel,
                            failed,
                        )
                        if cancel is not None and cancel.is_set():
                            raise Cancelled()
                        notes.append(
                            f"Screened the first {len(head)} of {len(ranking)} search candidates "
                            "by rating on provisional boards under your constraints."
                        )
                        head = [head[i] for i in selected]
                    notes.append(f"Planned {len(head)} teams on each chart under your constraints.")
                    per_chart: dict[tuple, list] = {}

                    def told(done: int, total: int, emit=emit) -> None:
                        emit(
                            {
                                "type": "progress",
                                "stage": "refine",
                                "sub": "materials",
                                "done": done,
                                "total": total,
                            }
                        )

                    # ranked by Max, each song's boards are planned for the Max
                    steps = [
                        self._within_materials_steps(
                            a, head, leaders, pool, chart_key, (k,), cancel, objective=objective
                        )
                        for k, chart_key in enumerate(self.chart_keys)
                    ]
                    answers = self._run_steps_together(steps, cancel, told if emit else None)
                    for k, (_out, why, opt, planned) in enumerate(answers):
                        failed += why
                        for key, board in planned.items():
                            per_chart.setdefault(key, [None] * len(self.charts))[k] = board
                            plan_flags.setdefault(key, []).append(opt.get(key))
                    boards = {key: bs for key, bs in per_chart.items() if all(b is not None for b in bs)}
                if not boards:
                    raise KeyError("no team could be planned within your materials: " + "; ".join(failed[:3]))
                cands = [(li, s) for _v, li, s in ranking if (li, s) in boards]
                if self.board_cast is not None:
                    cands = [c for c in cands if c in setups]
            else:
                # The shared board was already searched at its served value. Keep the rows
                # and all the seeds for the next search, even for a short response.
                head_size = MERGED_MAX_ROWS * 3 if self.board_cast is None else max(top, HINTS)
                cands = [(li, s) for _v, li, s in ranking[:head_size]]
            teams = [team_of(li, s) for li, s in cands]
            # boards as they are buy and move nothing: the captured boards are the one setup,
            # scored as they are
            if self.board_cast is not None and not replan and (a is None or a.boards != "as_is"):
                from hbuilder.solver.common_board import payload as common_payload  # noqa: PLC0415

                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                records = tuple(sorted(current.items()))

                def solved(of: list) -> dict:
                    keys = [
                        (
                            "rating",
                            COMMON,
                            str(objective),
                            leaders[li].id,
                            tuple(pool[i].id for i in members),
                            records,
                        )
                        for li, members in of
                    ]
                    # the teams this engine has not solved for these records and this objective
                    held = self._setups_of(
                        keys,
                        lambda new: [
                            (setup, common_payload(setup.board, setup.counts))
                            for setup in self.pool.batch_rating(
                                [team_of(*of[k]) for k in new],
                                current,
                                by_max,
                                start_cast=self.board_cast,
                            )
                        ],
                    )
                    return dict(zip(of, held))

                setups.update(solved(cands))
            if setups:
                dropped = self._rating_deals(
                    setups,
                    cands,
                    leaders,
                    pool,
                    current,
                    by_max,
                    top,
                    cancel,
                    {},
                    a.pinned() if a is not None else {},
                    failed,
                )
                if dropped:
                    # a row whose setup cannot keep the pins is not served; the others are
                    keep = [k for k, c in enumerate(cands) if c not in dropped]
                    if not keep:
                        raise ValueError(
                            "no Rating row keeps the pinned sockets: "
                            + "; ".join(sorted({str(v) for v in dropped.values()}))[:500]
                        )
                    notes.append(
                        f"{len(dropped)} team{'s' if len(dropped) > 1 else ''} left out: "
                        f"{'their setups' if len(dropped) > 1 else 'its setup'} cannot keep the pinned sockets."
                    )
                    cands = [cands[k] for k in keep]
                    teams = [teams[k] for k in keep]
            t_replan = time.perf_counter() - t_replan

            # every candidate's per-chart expectation and Max, each on the board it is served on;
            # ranked by the Max, the Max at the slot order best for it
            def per_chart_scores(ceiling: bool) -> list[list[float]]:
                if not replan:
                    return self.pool.batch_score_per_chart(
                        teams, chart_indices, ceiling=ceiling, max_order=by_max
                    )
                columns = [
                    self.pool.batch_score_per_chart(
                        teams, (k,), ceiling=ceiling, planned=[boards[c][k] for c in cands], max_order=by_max
                    )
                    for k in chart_indices
                ]
                return [[col[i][0] for col in columns] for i in range(len(teams))]

            # each chart's figures at the slot order of the objective (a setup's, as it was rated)
            obj.received(obj.ORDER, objective)
            levels = []
            if setups:
                expected = [list(setups[c][0].expected) for c in cands]
                maxima = [list(setups[c][0].maxima) for c in cands]
            elif self.board_cast is None and not replan and (a is None or a.boards != "as_is"):
                for j in chart_indices:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    levels.append(self._best_boards(teams, (j,), objective))
                expected = [[col[i][1] for col in levels] for i in range(len(teams))]
                maxima = [[col[i][2] for col in levels] for i in range(len(teams))]
            elif by_max and self.board_cast is None:
                # each song on boards of its own, ranked by Max: the song is played at the slot
                # order that is best for the Max, its expectation read at that order
                columns = []
                for k in chart_indices:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    columns.append(
                        self.pool.batch_both(
                            teams,
                            [(k,)] * len(teams),
                            [False] * len(teams),
                            [boards[c][k] if replan else None for c in cands],
                            max_order=True,
                        )
                    )
                expected = [[col[i][0] for col in columns] for i in range(len(teams))]
                maxima = [[col[i][1] for col in columns] for i in range(len(teams))]
            else:
                expected = per_chart_scores(False)
                maxima = per_chart_scores(True)

        # the chart each song is played at: its best on the row's setup, or on the boards as they
        # are (with one board for every song a song may have its two difficulties here)
        played_at = [
            [at[m] for m in first_of]
            for at in (
                setups[c][0].played
                if setups
                else played_charts(maxima[k] if by_max else expected[k], music_ids)
                for k, c in enumerate(cands)
            )
        ]

        def row_value(k):
            if setups:
                return setups[cands[k]][0].value
            rated = maxima[k] if by_max else expected[k]
            return rating.merged_value([rated[j] for j in played_at[k]], list(first_of), current)

        ranked = sorted(range(len(cands)), key=lambda k: (-row_value(k), cands[k][0], cands[k][1]))
        self.hints[hint_key] = [
            (leaders[cands[k][0]].id, tuple(pool[i].id for i in cands[k][1])) for k in ranked[:HINTS]
        ]
        rows = []
        for k in ranked[:top]:
            li, s = cands[k]
            rated = maxima[k] if by_max else expected[k]
            v = row_value(k)
            played = played_at[k]
            rows.append(
                {
                    "leader": leaders[li].id,
                    "leader_name": f"{leaders[li].member} / {leaders[li].costume_name}",
                    "members": [pool[i].id for i in s],
                    "member_names": [pool[i].member for i in s],
                    "rating": rating.merged_rating(v),
                    "best": sum(expected[k][j] for j in played) / len(played),
                    "song_max": sum(maxima[k][j] for j in played) / len(played),
                    "charts": [
                        {
                            "key": self.chart_keys[j],
                            "expected": float(expected[k][j]),
                            "max": float(maxima[k][j]),
                            "rating": rating.song_rating(rated[j]),
                            "refined": levels[j][k][0] if levels else False,
                        }
                        for j in played
                    ],
                    "board_state": (
                        [boards[(li, s)][j][0] if boards[(li, s)][j] is not None else None for j in played]
                        if replan and not setups
                        else None
                    ),
                }
            )
            if setups:
                # the ONE setup every song is rated on (`common_board.payload`): the detail and an
                # export score it as it is
                rows[-1]["common_board"] = setups[cands[k]][1]
            if replan:
                # False: a solve of one of the row's plans stopped on the solver's node limit; None:
                # one is not known
                flags = plan_flags.get(cands[k], [None])
                rows[-1]["plan_optimal"] = (
                    False if False in flags else True if all(f is True for f in flags) else None
                )
        import materials_plan  # noqa: PLC0415

        return {
            "scope": "merged",
            "charts": list(self.chart_keys),
            "ranked_by": objective,
            "one_board": self.board_cast is not None,
            # what a row's detail (`/api/row-detail`) sends back to be shown on its ONE board
            # rather than on a board of the song's own
            "shared_board": (
                {
                    "charts": list(self.chart_keys),
                    "cast": sorted(self.board_cast),
                    "scope": getattr(self.board_cast, "scope", ""),
                }
                if self.board_cast is not None
                else None
            ),
            "basis_id": self.basis,
            "basis": (a.describe() if a is not None else leaf_inputs.basis_text(self.basis)),
            "assumptions": assumptions_doc(a) if a else None,
            "notes": notes,
            "play": play_payload(self.play),
            "filters": dataclasses.asdict(filters),
            "materials_failed": failed,
            **materials_plan.partial(failed),
            "leaders": len(leaders),
            "legal_sets": found["stats"].get("legal_sets"),
            "exact_evals": found["stats"].get("exact_evals"),
            "seconds": round(time.perf_counter() - t0, 2),
            "timings": {"search": round(search_seconds, 2), "replan": round(t_replan, 2)},
            "rows": rows,
        }


_ENGINES: dict[tuple, Engine] = {}
_ENGINES_LOCK = threading.Lock()
# live engines kept at once (each holds a worker per core); the least recently
# used one is closed when another is needed
MAX_ENGINES = 2

_SHARED: dict[int, SharedPool] = {}
_SHARED_LOCK = threading.Lock()


def shared_pool(workers: int | None) -> SharedPool | None:
    """The server's worker processes for `workers` (None for one: in-process), started on
    first use and kept: every engine and the event search run their contexts on them
    (`parallel_refine.SharedPool`), so two engines cost one worker per core, not two."""
    if workers is None or workers <= 1:
        return None
    with _SHARED_LOCK:
        held = _SHARED.get(workers)
        if held is None:
            _warn_workers(workers)
            held = _SHARED[workers] = SharedPool(
                workers, idle_close_s=IDLE_CLOSE_S, on_recycle=_log_recycle, on_idle=_log_idle
            )
        return held


def _log_idle(held_gb: float | None, seconds: float) -> None:
    """The server log's line for the worker processes ended with nothing to do (`SharedPool`)."""
    size = "memory unread" if held_gb is None else f"the server and they held {held_gb:.2f} GB"
    print(
        f"search workers closed after {IDLE_CLOSE_S / 60:.0f} min without a search: {size} "
        f"(ended in {seconds:.2f} s); the next search starts them again",
        flush=True,
    )


def _log_recycle(held_gb: float | None, discarded: int, seconds: float) -> None:
    """The server log's line for a replacement of the worker processes (`SharedPool`)."""
    size = "memory unread" if held_gb is None else f"a worker held {held_gb:.2f} GB"
    print(
        f"search workers replaced between searches: {size} after {discarded} discarded engine contexts "
        f"(ended in {seconds:.2f} s)",
        flush=True,
    )


def _warn_workers(workers: int) -> None:
    """Say in the server log when more workers were asked for (HBUILDER_WEB_WORKERS,
    HBUILDER_WORKERS) than this machine's memory is counted to hold. The number asked for is
    kept: it is the user's own setting, and a worker is replaced before it grows without end."""
    from hbuilder.solver.parallel import WORKER_RAM_GB, physical_ram_gb, ram_workers  # noqa: PLC0415

    ram = physical_ram_gb()
    fit = ram_workers(ram)
    if fit is not None and workers > fit:
        print(
            f"warning: {workers} search workers were asked for; this machine's {ram:.0f} GB of memory "
            f"is counted to hold {fit} (about {WORKER_RAM_GB} GB each). Searches may run out of "
            "memory: set HBUILDER_WORKERS (the app's Settings) to a lower number if they do.",
            flush=True,
        )


@functools.lru_cache(maxsize=1)
def _warn_reference() -> None:
    """Say, once, that this process searches on the Python reference. The server turns the compiled
    kernels on when it starts (`hbweb.router._enable_kernels`) and starts no search without them, but
    a script that builds an engine has to do it itself: the answers are the same, so only the clock
    would tell. `HBUILDER_NO_KERNEL` asks for the reference on purpose."""
    print(
        "warning: the compiled kernels are off and searches take several times longer: call "
        "hbweb.router._enable_kernels() first, or set HBUILDER_NO_KERNEL=1 to say it is meant.",
        file=sys.stderr,
        flush=True,
    )


def account_state_digest() -> str:
    """What the account's files say beyond the scoring key (`leaf_inputs.today_keys`), in one
    digest: every file a board plan is made from (`materials_plan._plan_stamp`) -- the boards as
    they stand (sockets and nodes), the materials the re-plan spends, each holomem's unspent board
    points, the owned cards with their levels and curves, the master's tables. An engine holds
    plans, setups and the team screen's tables made from them, so a refresh that moved only one
    of those leaves it on stale inputs. Each is digested by its content, and the wallet and the
    snapshot by the part a plan reads: the time of the capture and the items no board costs move
    with every refresh, and an engine made from the same account is the same engine."""
    import materials_plan  # noqa: PLC0415

    return hashlib.sha256("\n".join(materials_plan._plan_stamp()).encode()).hexdigest()


_BASIS_KEYS: dict[str, tuple[float, str | None]] = {}
# the key re-reads and digests the input files (~0.5 s): recomputed at most this often
_BASIS_KEY_TTL = 20.0


def with_every_chart(key: str) -> str:
    """`key` with the whole chart file (`charts_all.json`) in it. The in-general key digests the
    charts of one difficulty; an engine with a level cap, a level range or named charts scores
    others too, and a change to one of those has to retire it as well."""
    return hashlib.sha256(f"{key}\ncharts={leaf_inputs.every_chart_digest()}".encode()).hexdigest()


def basis_key(basis: str, difficulty: str) -> str | None:
    """Today's key of `basis`'s inputs (`leaf_inputs.today_keys`, the in-general key), or None
    when they cannot be read: an engine is rebuilt when it moves."""
    now = time.monotonic()
    slot = f"{basis}/{difficulty}"
    held = _BASIS_KEYS.get(slot)
    if held is not None and now - held[0] < _BASIS_KEY_TTL:
        return held[1]
    try:
        key = with_every_chart(leaf_inputs.today_keys(basis, difficulty)[1])
    except Exception:  # noqa: BLE001 - "cannot vouch" keeps the engine in hand
        return None
    _BASIS_KEYS[slot] = (now, key)
    return key


def account_key(difficulty: str) -> str | None:
    """Today's key of the account's inputs (None when unreadable)."""
    try:
        base = with_every_chart(leaf_inputs.today_keys("account", difficulty)[1])
    except Exception:  # noqa: BLE001 - "cannot vouch" keeps the engine in hand
        return None
    try:
        state = account_state_digest()
    except Exception:  # noqa: BLE001 - as above
        return None
    return hashlib.sha256(f"{base}\nstate={state}".encode()).hexdigest()


def engine(
    basis: str,
    difficulty: str,
    *,
    workers: int | None = None,
    current_key: Callable[[], str | None] | None = None,
    assumptions: Assumptions | None = None,
    levels: tuple[int, int] | None = None,
    play: tuple = ("mobile", False, 0.0),
    chart_keys: tuple[str, ...] | None = None,
    board_cast: frozenset | None = None,
    max_level: int | None = None,
    fixed_boards: str | None = None,
) -> Engine:
    """The live engine of (basis, difficulty[, assumptions]), rebuilt when the
    inputs' key moved (`current_key()` -> today's key, or None when it cannot
    be read: then the engine in hand is kept). The caller holds it (`Engine.acquire`) and
    must `release()` it when its search is done; an engine retired meanwhile (a newer key, or
    the oldest of MAX_ENGINES) closes its pool only then."""
    difficulty = leaf_inputs._difficulty(difficulty)
    # the plan's options that shape only the re-plan share one engine (`engine_key`)
    slot = (
        basis,
        difficulty,
        assumptions.engine_key() if assumptions is not None else None,
        tuple(levels) if levels else None,
        full_play(play),
        tuple(chart_keys) if chart_keys else None,
        (tuple(sorted(board_cast)), getattr(board_cast, "scope", "")) if board_cast is not None else None,
        max_level,
        fixed_boards,
    )
    with _ENGINES_LOCK:
        held = _ENGINES.pop(slot, None)
        if held is not None and current_key is not None:
            today = current_key()
            if today is not None and today != held.key:
                held.close()
                held = None
        if held is None or held.closed:
            while len(_ENGINES) >= MAX_ENGINES:
                oldest = next(iter(_ENGINES))
                _ENGINES.pop(oldest).close()
            held = Engine(
                basis,
                difficulty,
                workers=workers,
                assumptions=assumptions,
                levels=levels,
                play=play,
                chart_keys=chart_keys,
                board_cast=board_cast,
                max_level=max_level,
                fixed_boards=fixed_boards,
            )
        _ENGINES[slot] = held  # re-inserted last: most recently used
        if assumptions is not None:
            try:
                import materials_plan  # noqa: PLC0415

                held.refreshed(materials_plan.account_written())
            except Exception:  # noqa: BLE001 - files that cannot be read: nothing is known to have moved
                pass
        return held.acquire()


PLATFORMS = ("mobile", "pc")


def parse_play(body: Mapping, fever: float = FEVER_BONUS_COEFFICIENT) -> tuple:
    """`(platform, auto, fever weight)` of a request: how the run is played. `platform` picks
    the LiveNote PERFECT column; `auto` an AUTO run; `"multi": true` a Multi Live run whose
    fever succeeds, scored as `S + fever x F` (`ScoringConfig.fever_weight`): by default the
    player's contribution to the room's MULTI SCORE. A `fever_weight` in (0, 1.5] names
    another weight (Event Points in Multi Live, `marathon.multi_points_fever_weight`).
    Two parts more, each there only when the request states it (`play_extras`): `power_up`, a Member
    Power-Up set by hand (permyriad, `ScoringConfig.member_power_up`), and `formation` (`{"permil",
    "chr_ids"}`, as a Challenge Live row states it), `ScoringConfig.formation`."""
    platform = str(body.get("platform") or "").lower()
    weight = body.get("fever_weight")
    if (
        isinstance(weight, bool)
        or not isinstance(weight, (int, float))
        or not 0 < weight <= FEVER_BONUS_COEFFICIENT
    ):
        weight = fever
    formation = parse_formation(body.get("formation"))
    power_up = parse_power_up(body.get("power_up"))
    return (
        platform if platform in PLATFORMS else "mobile",
        body.get("auto") is True,
        float(weight) if body.get("multi") is True else 0.0,
        *([power_up] if power_up is not None else []),
        *([formation] if formation else []),
    )


def parse_formation(raw: Any) -> tuple[int, tuple[str, ...]] | None:
    """`ScoringConfig.formation` from `{"permil": int, "chr_ids": [...]}`; None without a bonus."""
    if raw is None:
        return None
    permil = raw.get("permil") if isinstance(raw, Mapping) else None
    ids = raw.get("chr_ids") if isinstance(raw, Mapping) else None
    if isinstance(permil, bool) or not isinstance(permil, int) or permil < 0 or not isinstance(ids, list):
        raise ValueError("formation must be {permil: a whole number, chr_ids: [holomem ids]}")
    return (permil, tuple(sorted({str(c) for c in ids}))) if permil and ids else None


def play_extras(play) -> tuple[int | None, tuple | None]:
    """`(the hand-set Member Power-Up, a Challenge Live stage's bonus)` of a `play`, None for the one
    it does not have: after the fever weight, a whole number is the first and a pair the second, also
    as another number type or JSON gives them back. Anything else is refused (`TypeError`): dropped,
    the run would be scored as one nobody asked for."""
    power_up, formation = None, None
    for part in tuple(play)[3:]:
        if isinstance(part, (tuple, list)):
            permil, ids = part
            formation = (int(permil), tuple(ids))
        elif isinstance(part, Integral) and not isinstance(part, bool):
            power_up = int(part)
        else:
            raise TypeError(f"not a part of a play: {part!r}")
    return power_up, formation


def without_formation(play) -> tuple:
    """`play` without a Challenge Live stage's bonus: what every stage of a route shares."""
    return tuple(x for x in play if not isinstance(x, (tuple, list)))


def full_play(play) -> tuple:
    """`play` as `(platform, auto, fever weight)`, plus what it has of `play_extras`; a two-part
    `(platform, auto)` is a solo run."""
    platform, auto, *rest = tuple(play)
    return (
        str(platform),
        bool(auto),
        float(rest[0]) if rest else 0.0,
        *(x for x in play_extras(play) if x is not None),
    )


def play_payload(play) -> dict:
    """How a run was played, as an answer reports it (a solo run as it always has)."""
    platform, auto, fever, *_extras = full_play(play)
    power_up, formation = play_extras(play)
    out: dict = {"platform": platform, "auto": auto}
    if fever:
        out.update(multi=True, fever_weight=fever)
    if power_up is not None:
        out["power_up"] = power_up
    if formation:
        out["formation"] = {"permil": formation[0], "chr_ids": list(formation[1])}
    return out


def with_play(ctx: RefineContext, play) -> RefineContext:
    """`ctx` (a `RefineContext`) scored for `play` (`parse_play`). AUTO sets BOTH halves, as
    `hbweb.basis.auto_premise` does for the other routes: the AUTO judgement column (a
    note scores like a GREAT, ~80 % of manual) AND `run_state.combo = 0`,
    since on AUTO the combo never accumulates and a `combo >= N` override never fires.
    The on-demand and event searches must honour the page's Auto toggle, or every AUTO
    request is ranked as a manual run. A Multi run weighs the fever section's notes. A hand-set
    Member Power-Up replaces the leaf's, on the account's cards and on the maxed ones alike."""
    platform, auto, fever, *_extras = full_play(play)
    power_up, formation = play_extras(play)
    cfg = dataclasses.replace(ctx.cfg, platform=platform, fever_weight=fever, formation=formation)
    cfg = cfg.with_member_power_up(power_up)
    if auto:
        cfg = dataclasses.replace(cfg, song_auto=True, run_state=dataclasses.replace(cfg.run_state, combo=0))
    return dataclasses.replace(ctx, cfg=cfg)


def parse_filters(body: Mapping) -> Filters:
    def ids(v) -> tuple[str, ...]:
        if isinstance(v, str):
            v = [x for x in v.split(",") if x]
        return tuple(str(x) for x in (v or []) if x)

    return Filters(
        leader_member=str(body.get("leader_member") or ""),
        leader_card=str(body.get("leader_card") or ""),
        no_leader_overlap=bool(body.get("no_leader_overlap")),
        require=ids(body.get("require")),
        exclude=ids(body.get("exclude")),
        members_five_star=str(body.get("pool") or "").lower() == "5star",
    )
