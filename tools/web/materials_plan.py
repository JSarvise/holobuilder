"""Each team's Holomem Boards planned EXACTLY, for the on-demand search.

Each result team's boards are planned together, within the cubes / hexas the account has,
counting what a reset would refund (and, optionally, a cap on how many owned nodes the
plan may reset: each costs 1,000 Hologold in game). With "Assume infinite cubes and hexas"
(the same option the community tool holodori.best offers) the plan is the same one with no
wallet. The search's leaf plans each board by itself on POINTS only, so this is a second
stage after the search:

* the search ranks teams with boards planned on points (materials assumed);
* the best few are re-planned EXACTLY by
  `board_plan_solver.solve_team_board` (one joint MILP over the team's boards and
  the off-team boards' green, the shared cube/hexa wallet, if any, as constraints), and each
  is re-scored by the exact leaf on THAT board (`RefineContext.board_state`), the
  off-team boards as that plan leaves them.

The work runs inside the engine's RefinePool workers (`plan_and_score`), which
already hold the leaf context, or in the server process when the pool has one worker;
the solver is recon-side (`highspy`), imported on first use. Nothing here writes a file.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, wait
from functools import partial as partial_of
from typing import TYPE_CHECKING, Any, NamedTuple

import plan_cut

from hbuilder import paths
from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    import threading
    from concurrent.futures import Future

    from ondemand import Assumptions
    from plan_cut import Cut

    from hbuilder.domain.card import Card
    from hbuilder.domain.team import Team
    from hbuilder.solver.common_board import CommonBoard
    from hbuilder.solver.parallel_refine import RefineContext, RefinePool

if str(paths.REFRESH_DIR) not in sys.path:
    sys.path.insert(0, str(paths.REFRESH_DIR))
DUMPS = paths.DUMPS

_FILES: dict = {}


def _read(name: str):
    """A dumps file, re-read when it changed on disk (a refresh rewrites board_state.json
    while the server and its workers live on: a plain cache would serve the old boards)."""
    path = DUMPS / name
    stamp = path.stat().st_mtime_ns
    held = _FILES.get(name)
    if held is None or held[0] != stamp:
        held = _FILES[name] = (stamp, json.loads(path.read_text(encoding="utf-8")))
    return held[1]


def bench_from_plan(solved: dict, team_chrs: set[str]) -> dict:
    """The off-team boards as the plan leaves them, as a `board.json` `characters`
    mapping (what the leaf's `bench_characters` reads): the captured state with
    every planned off-team board replaced (`precompute_optimisations.nominal_bench_purchase`
    does the same around a nominal team)."""
    state = {k: dict(v) for k, v in _read("board_state.json").items()}
    for chr_id, plan in solved.items():
        if chr_id not in team_chrs:
            state[chr_id] = {**state.get(chr_id, {}), "nodes": plan["nodes"]}
    return bench_of(state)


def bench_of(state: dict) -> dict:
    """The boards of `state` (`{chr: {nodes, slots}}`, `board_state.json`'s shape) as the `characters`
    of a `board.json`, what the leaf reads the boards off the team from."""
    import build_board  # noqa: PLC0415

    from hbuilder.domain.collection import caps_by_rarity_from_mapping  # noqa: PLC0415

    collection = json.loads((paths.STATE / "collection.json").read_text("utf-8"))
    document, _report, _problems = build_board.build(
        state,
        _read("skilltree.json"),
        _read("master_SkillTreeNode.json"),
        level=None,
        collection=collection,
        caps_by_rarity=caps_by_rarity_from_mapping(_read("card_caps.json")),
    )
    return document.get("characters") or {}


# what `bench_from_plan` reads besides the planner's own inputs (`_plan_stamp`), and what the
# leaf that judges a plan is built from besides them: the boards as the leaf takes them and the
# master's tables of character levels, songs and posters
_PLAN_INPUTS = (
    "board_state.json",
    "skilltree.json",
    "master_SkillTreeNode.json",
    "card_caps.json",
    "board.json",
    "holodori/main_CharacterLevel.json",
    "holodori/main_Music.json",
    "holodori/main_Poster.json",
)
_PLANS: dict = {}
# a search holds each re-planned row's plan (~28 on a song): enough for many searches, so going back
# to an option (A -> B -> A), or to another platform or Auto, finds its plans held (~53 KB a plan,
# ~27 MB in all)
_PLANS_HELD = 512
# `opts["candidates"] = FIRST`: of the planner's candidates the first alone (`first_opts`)
FIRST = "first"
# A solve that ended by itself -- HiGHS at its optimum, the fast planner at the end of its
# constructions -- against one the node limit stopped (`board_plan_solver.MILP_NODES`), whose
# plan is the best the solver had found then. Both are the same on any machine and under any
# load (a limit on work, not on time). `plan_optimal` in an answer says which of the two a plan
# is: false for one a solve of which stopped on the node limit. It is NOT a proof that no better
# plan exists: the fast planner's constructions end on a plan that a MILP can beat.
COMPLETE = ("kOptimal", "kFast")
# what a plan holds besides `Assumptions.plan_opts()`, never passed to the planner itself
# `connect_flow` False: the plan's Connect deal keeps the walk's for problems too large to
# enumerate (`connect_exact.refine`), a plan of its own under its own key; `sockets` the pinned
# sockets, which the leaf that judges and deals the plan holds (`pinned_leaf`); `opening` a screening
# plan (`opening_opts`); `first` the first plan a second one is made from (`_made_from`); `planner` who
# buys the plan, where it is not `joint_plan` (`table_opts`)
_NOT_SOLVER_OPTS = ("candidates", "judge", "connect_flow", "sockets", "opening", "first", "planner")
TABLES = "tables"  # `opts["planner"]` of a plan bought from tables (`team_buy.Buyer`)


def chart_song(music_id: str | None, difficulty: str | None = None) -> str | None:
    """The planner's song id for a run of `music_id` at `difficulty`: the bare music id for
    EXPERT (or no difficulty), else `"<music>/<DIFFICULTY>"`. The planner values every node
    and Act level on that chart (`tree_optimise.Oracle`), and the id is part of every plan's
    key, so a HARD run's plan is never an EXPERT one's. An id that already names its chart
    keeps it."""
    if not music_id:
        return music_id
    music, _, named = str(music_id).partition("/")
    wanted = (named or difficulty or "EXPERT").upper()
    return music if wanted == "EXPERT" else f"{music}/{wanted}"


def first_opts(opts: dict) -> dict:
    """Plan options for the planner's first candidate alone. A plan of its own (its own key)."""
    return {**opts, "candidates": FIRST}


def opening_opts(opts: dict) -> dict:
    """Plan options for a SCREENING plan of a team on one chart: the first purchase of the plan the
    team would be served on (`joint_plan.OPENING`), by the same planner on the same options. A plan
    of its own under its own key, never a served one."""
    return {**first_opts(opts), "opening": True}


def table_opts(opts: dict) -> dict:
    """Plan options for a plan bought from tables (`team_buy.Buyer`). A plan of its own under its own key: a team
    may have one of each planner."""
    return {**opts, "planner": TABLES}


def longest_first(items: Sequence[Sequence[Any]], singers: set[str]) -> list:
    """`items` (one song's plans, as `dispatch` takes them) with the longest to make first, so that
    none of them starts in the last wave; nothing else depends on the order, each result goes by its
    index. `singers`: the holomems who sing the song.

    A singing leader's plan takes about twice another's. Under a reset cap what a plan takes is
    decided by how far the boards of its members are from it, and those that hold the fewest blue
    nodes are the farthest."""
    if not items or items[0][5].get("max_resets") is None:
        return sorted(items, key=lambda it: "chr-" + it[1].split("-")[1] not in singers)
    held = {
        c: sum(n.startswith("B-") for n in b.get("nodes") or ()) for c, b in _read("board_state.json").items()
    }
    return sorted(items, key=lambda it: sum(held.get("chr-" + c.split("-")[1], 0) for c in (it[1], *it[2])))


def screen_rating_teams(
    pool: RefinePool,
    teams: Sequence[Team],
    charts: Sequence[str],
    opts: dict,
    value: Callable[[Sequence[float]], float],
    limit: int,
    cancel: threading.Event | None,
    failed: list[str] | None = None,
) -> list[int]:
    """Pick teams by their merged rating on provisional feasible boards: one screening plan per
    team and chart (`opening_opts`).
    `opts`: the plan options with the judge of the pool's leaf (`judged_opts`), as the final
    pass states them, its objective included: each provisional plan is bought and judged for
    it, and each team is rated by the figure its plan was judged by (`plan_and_score`: the Max
    at the slot order best for it, or the expectation). A provisional plan is never served: the
    teams picked are planned again. `failed` receives, for each team not picked because a plan of it
    failed, `"<leader>: <reason>"`."""
    obj.received(obj.CANDIDATES, obj.of(opts))
    screen = opening_opts(opts)
    # every chart's plans in one batch: chart by chart, workers wait for the last plan of each
    items = [
        ((i, k), t.leader.id, tuple(c.id for c in t.members), chart_song(chart), (k,), screen)
        for k, chart in enumerate(charts)
        for i, t in enumerate(teams)
    ]
    got: dict[tuple[int, int], float] = {}
    broken: dict[int, str] = {}
    for at, judged, _state, reason, held in dispatch(pool, items, cancel):
        if held is not None and judged is not None:
            got[at] = judged
        elif reason and reason != UNFUNDED:
            broken[at[0]] = f"{teams[at[0]].leader.member}: {reason}"
    if cancel is not None and cancel.is_set():
        return []
    scores = [[got[i, k] for k in range(len(charts)) if (i, k) in got] for i in range(len(teams))]
    # A failed provisional plan can still get a full solve if there is room.
    order = sorted(
        range(len(teams)),
        key=lambda i: -value(scores[i]) if len(scores[i]) == len(charts) else float("inf"),
    )
    if failed is not None:
        failed += [broken[i] for i in order[limit:] if i in broken]
    return order[:limit]


def charts_key(charts) -> list[str]:
    """A selection of charts as a plan's key names it: each chart's "<music>/<DIFFICULTY>", in
    order of name (the same selection listed in another order is the same selection)."""
    return sorted(f"{c.music_id}/{c.difficulty}" for c in charts)


def power_up_opts(opts: dict, power_up: int | None) -> dict:
    """`opts` with a Member Power-Up set by hand (`ScoringConfig.member_power_up` of the leaf), for the
    planner to value its nodes at the power the leaf scores with: a fifth part of the card levers
    (`tree_optimise.Oracle`), and so of the plan's key. `opts` itself when it is the account's own."""
    if power_up is None:
        return opts
    cards = (*(opts.get("levers") or ("account", "account", "account", False)),)[:4]
    return {**opts, "levers": (*cards, power_up)}


def judged_opts(
    opts: dict,
    assumptions: Assumptions,
    difficulty: str,
    leaf: RefineContext,
    levels: object = None,
    charts: Sequence[str] | None = None,
    *,
    common_order: bool = False,
) -> dict:
    """`opts` with what the judge that picks among the planner's candidates (`leaf_judge`)
    is built from, beyond the account files: the account levers, the difficulty, how the
    run is played (on the leaf's own config) and the level ranges. Held under these, a plan
    is never served to a request whose leaf would have picked another one.

    `charts` (`charts_key`): the selection of charts the judge scores, when the plan's song
    does not say it -- one setup for every song of a Holomem Rating is planned for ONE chart of
    the selection and judged on all of them, and two selections may share that chart."""
    cfg = leaf.cfg
    return {
        **power_up_opts(opts, cfg.member_power_up),
        "judge": json.dumps(
            [
                assumptions.key(),
                str(difficulty),
                cfg.platform,
                bool(cfg.song_auto),
                cfg.run_state.combo,
                levels,
                # a Multi run's fever weight; absent on a solo run, so its key is unchanged
                *([cfg.fever_weight] if getattr(cfg, "fever_weight", 0.0) else []),
                # a Challenge Live stage's bonus; absent on any other run
                *([{"formation": list(formation)}] if (formation := cfg.formation) else []),
                # the judge's selection of charts; absent when the plan's song is the judge's chart
                *([{"charts": list(charts)}] if charts else []),
                *([{"common_order": leaf.chart_draw}] if common_order else []),
            ],
            default=str,
        ),
    }


def _plan_stamp() -> tuple:
    """What every file a held plan was made from says: the planner's account inputs
    (`board_plan_solver._account_stamp`: catalogue, owned cards, collection, config, the
    boards, wallet, levels and master tables) and what `bench_from_plan` reads, as digests of
    their content. A refresh that reads another account moves it, and a plan made from the old
    one is not served; one that writes the same account again leaves it, and the plans stay."""
    import board_plan_solver as bps  # noqa: PLC0415

    from hbuilder import content_stamp  # noqa: PLC0415

    files = [DUMPS / n for n in _PLAN_INPUTS] + [paths.STATE / "collection.json"]
    return bps._account_stamp() + tuple(content_stamp.of_file(p) for p in files)


def account_written() -> tuple:
    """When each file `_plan_stamp` reads was last written: it moves with every refresh of the
    account, also with one that reads the same account again and leaves the stamp as it was."""
    import board_plan_solver as bps  # noqa: PLC0415

    from hbuilder import content_stamp  # noqa: PLC0415

    files = [*bps._account_files(), *(DUMPS / n for n in _PLAN_INPUTS), paths.STATE / "collection.json"]
    return content_stamp.written(files)


def plan_for(
    leader_id: str,
    member_ids: Sequence[str],
    song: str | None,
    opts: dict,
    should_stop: Callable[[], bool] | None = None,
    judge: Callable[[dict, dict], float] | None = None,
    scored: dict | None = None,
    parallel: bool = False,
    whole_judge: Callable[[dict, dict], float] | None = None,
    dealer: Callable[[dict, dict, dict], tuple] | None = None,
    joint: Any = None,
    made_from: tuple | None = None,
    given: list | None = None,
) -> tuple[dict, dict, dict] | None:
    """`(team board state, off-team bench characters, the whole plan {chr: {nodes}})`
    of the plan within the wallet, or None when the wallet cannot fund one. The
    whole plan matters for its cost: a from-scratch plan resets EVERY board (the
    off-team ones keep only their green), and those refunds fund the team.

    Held per process for the same team, song, options and account files: opening a
    row would otherwise solve this ~12 s plan twice, for /api/row-detail and again for
    /api/board-plan-account. Callers only read it.

    `judge(team_state, bench) -> score`: the caller's own score of a plan (`leaf_judge`); the
    planner's candidate plans are rated by it (`board_plan_solver.solve_team_board`), so the
    plan kept is the one that scores best where it is reported. A held plan is returned as
    held, whoever solved it. `scored` (a dict) receives `"score"`: the judge's score of the
    plan returned, when this call judged it (not for a held plan). `parallel`: the planner's
    second and third candidates solve in two threads (a caller waiting on one plan; the
    search's workers already fill the cores). With `first_opts` the plan is the planner's
    first candidate alone. A caller with a judge passes
    `judged_opts` (a plan another leaf picked is another plan). `whole_judge(whole plan, bench)`:
    instead of `judge`, a judge that reads the whole plan (`{chr: {nodes}}`, the bench's boards
    and sockets included), e.g. one Connect deal for the team and the bench on it
    (`pool_setup`). `joint` (`_joint`): the plan is the joint planner's, its
    cards stated and its score the joint planner's own (`joint_plan.Planner`); no candidate follows
    it. `opts` states the plan's objective (`objective.of`; missing raises): the
    planner buys for it, and a plan held for another objective is another plan.

    `made_from`: what the account's files said when the leaf the judge, the dealer and the joint
    planner work on was read from them (`RefineContext.made_from`). The plan is asked to the
    store the processes share, and kept in it, only while the files still say that: the planner
    reads the files as they are now, and a leaf read before a refresh judges for the account
    it was read from, so its plan is neither that account's nor the new one's. None (a caller
    that names no leaf): the plan is this process's alone.

    `given` (a list) receives the entry answered, as `held_plan` finds it while the files stay as they
    are: a caller that serves the plan has it though they are written while it is solved."""
    obj.received(obj.PURCHASE, obj.of(opts))
    key = _plan_key(leader_id, member_ids, song, opts)
    stamp = _plan_stamp()
    shared = made_from is not None and tuple(made_from) == stamp
    given = [] if given is None else given
    held = held_plan(leader_id, member_ids, song, opts)
    if held is not None:
        given.append(held)
        return held[1]
    made = _kept_plan(key, stamp, opts) if shared else None
    if made is not None:
        # the plan a solve of this very key made from these very files, in whatever process:
        # held and answered as that solve left it
        entry, score = made
        _hold(key, entry)
        given.append(entry)
        if scored is not None and score is not None:
            scored["score"] = score
        return entry[1]
    import board_plan_solver as bps  # noqa: PLC0415

    statuses: list[str] = []
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
    rate = None
    # each judgement's (plan, bench, score, team state), in order: the candidates' and, before
    # them, those the fast planner asks for while it solves (`board_plan_fast.solve`)
    judged: list = []
    if judge is not None or whole_judge is not None:

        def rate(board):
            bench = bench_from_plan(board, team_chrs)
            state = {c: v for c, v in board.items() if c in team_chrs}
            if whole_judge is not None:
                value = whole_judge(board, bench)
            else:
                assert judge is not None
                if dealer is not None:
                    # the plan's Connect cards chosen by the judge's own score and stated
                    # (`connect_exact.dealer`): the plan is judged, held and served with them
                    state, bench = dealer(state, bench, board)
                value = judge(state, bench)
            judged.append((board, bench, value, state))
            return value

    def solve(**joined):
        return bps.solve_team_board(
            **_solver_args(leader_id, member_ids, song, opts),
            should_stop=should_stop,
            statuses=statuses,
            judge=rate,
            parallel_candidates=parallel,
            candidates=opts.get("candidates", "all"),
            **joined,
        )

    solved = None
    if joint is not None:
        solved = solve(joint=joint)
        out = None
        if solved is not None:
            out = _dealt_out(joint, solved, team_chrs)
            if scored is not None:
                scored["score"] = joint.value
        entry = (stamp, out, any(s not in COMPLETE for s in statuses))
        given.append(entry)
        _hold(key, entry)
        if shared:
            _keep_plan(key, entry, None if out is None else joint.value, opts)
        return out
    solved = solve()
    # a plan any of whose solves stopped on the node limit is not proven optimal: held here,
    # but flagged so `plan_and_score` never carries it into a search, and every answer that
    # uses it says so (`plan_optimal` false)
    limited = any(s not in COMPLETE for s in statuses)
    if solved is None:
        out = None
    else:
        # the LAST judgement of the plan returned: the planner may have asked about that very
        # plan while it solved, before it spent the leftovers on it
        kept = next(
            ((bench, value, state) for board, bench, value, state in reversed(judged) if board is solved),
            None,
        )
        out = (
            kept[2] if kept else {c: v for c, v in solved.items() if c in team_chrs},
            kept[0] if kept else bench_from_plan(solved, team_chrs),
            solved,
        )
        if kept and scored is not None:
            scored["score"] = kept[1]
    entry = (stamp, out, limited)
    given.append(entry)
    _hold(key, entry)
    if shared:
        _keep_plan(key, entry, kept[1] if out is not None and kept else None, opts)
    return out


def _solver_args(leader_id, member_ids, song, opts) -> dict:
    """What `board_plan_solver.solve_team_board` is asked for a team's plan. `opts`: `Assumptions.plan_opts()`
    (char_level, resources, max_resets, branches, targets, no_refund, all_invited)."""
    return {
        "scenario": "account",
        "song": song,
        "pool": 1,
        "for_team": [leader_id, *member_ids],
        "develop_bench": True,
        "include_sockets": False,
        **{k: v for k, v in opts.items() if k not in _NOT_SOLVER_OPTS},
    }


def _dealt_out(joint, solved: dict, team_chrs: set[str]) -> tuple[dict, dict, dict]:
    """`plan_for`'s answer of the whole plan `solved` with the cards `joint` states."""
    import connect_exact  # noqa: PLC0415

    state, bench = connect_exact.stated(
        joint.leaf,
        {c: v for c, v in solved.items() if c in team_chrs},
        bench_from_plan(solved, team_chrs),
        joint.deal,
        team_chrs,
    )
    return state, bench, solved


def hold_stated(
    leader_id: str, member_ids: Sequence[str], song: str | None, opts: dict, leaf, served
) -> None:
    """Hold a plan made somewhere else (`served`: `joint_plan.Stated`'s) as the one `plan_for` would make for
    the same arguments, `leaf` the plan's (`objective_leaf`). `joint_plan.IllegalPlan` for one that is not
    well formed or breaks a rule of the request on this account: nothing is held."""
    import board_plan_solver as bps  # noqa: PLC0415
    import joint_plan  # noqa: PLC0415

    joint = joint_plan.Stated(leaf, served)
    solved = bps.solve_team_board(**_solver_args(leader_id, member_ids, song, opts), joint=joint)
    if solved is None:
        raise joint_plan.IllegalPlan("this account has no plan for the team")
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
    entry = (_plan_stamp(), _dealt_out(joint, solved, team_chrs), not joint.optimal)
    remember(leader_id, member_ids, song, opts, entry)


def _plan_key(leader_id, member_ids, song, opts) -> tuple:
    return (leader_id, tuple(member_ids), song, json.dumps(opts, sort_keys=True, default=str))


def _kept_key(key: tuple, stamp: tuple, opts: dict) -> list | None:
    """A plan's key in the store the processes share (`kept`): the one it is held
    under here, with the members in the order asked, and what the account's files say
    (`_plan_stamp`). None for options JSON has no exact text for: the text `_plan_key` gives
    those is their `str`, which may differ between two processes for the same value (a set)
    or be the same for two values (an array shown in part)."""
    try:
        text = json.dumps(opts, sort_keys=True)
    except (TypeError, ValueError):
        return None
    if text != key[3]:
        return None
    return [list(stamp), key[0], list(key[1]), key[2], text]


def _kept_plan(key: tuple, stamp: tuple, opts: dict) -> tuple | None:
    """`(the entry `plan_for` holds, the score it stated)` of the plan a solve of this key made
    from the account's files as they are, kept by whichever process solved it; None when none
    is kept. Asked only where `plan_for` would solve: a plan is the same whoever solves it, so
    the answer is the solve's own, or the better one made again from it (`plan_again`)."""
    import kept  # noqa: PLC0415

    store = kept.active()
    name = None if store is None else _kept_key(key, stamp, opts)
    if store is None or name is None:
        return None
    found, made = store.get(AGAIN, name)
    again = (True,) if found else ()
    if not found:
        found, made = store.get("plan", name)
    if not found:
        return None
    try:
        out, score = made
    except (TypeError, ValueError):
        return None
    if out is not None and not (isinstance(out, tuple) and len(out) == 3):
        return None
    return (stamp, out, False, *again), score


# a kept plan that is a team's second one (`plan_again`), under the key of its first
AGAIN = "plan again"
# The rows of one song that get it: those a page shows unless asked for more, and the ones below them it can
# lift past the last of those
SHOWN = plan_cut.Cut(5, 0.0005, 3)


# ... and by the expected score where the plans are bought from tables (`table_opts`): a first plan there is
# further from the best of its team
SHOWN_EXPECTED = plan_cut.Cut(5, 0.0025, 5)


# how many teams are bought from tables at once at most, whatever workers there are
TABLES_AT_ONCE = 16


def shown(rows: int | None, opts: Mapping | None = None) -> Cut:
    """`SHOWN`, or what the plans with the options `opts` have in its place, for a caller that reads only its
    best `rows` (None: a page's)."""
    tables = opts is not None and opts.get("planner") == TABLES
    cut = SHOWN_EXPECTED if tables and not obj.of(opts).by_max else SHOWN  # type: ignore[arg-type]
    return cut if rows is None else dataclasses.replace(cut, first=min(rows, cut.first))


def _keep_plan(key: tuple, entry: tuple, score: float | None, opts: dict, kind: str = "plan") -> None:
    """Keep a plan just solved for the other processes and the next searches (`_kept_plan`):
    only one every solve of which ended by itself (`COMPLETE`), the same plan when solved
    again, and only while the account's files still say what they said when its solve began."""
    import kept  # noqa: PLC0415

    store = kept.active()
    if store is None or entry[2] is not False:
        return
    name = _kept_key(key, entry[0], opts)
    if name is None or _plan_stamp() != entry[0]:
        return
    store.put(kind, name, (entry[1], None if score is None else float(score)))


def _hold(key, entry) -> None:
    _PLANS.pop(key, None)
    if len(_PLANS) >= _PLANS_HELD:
        _PLANS.pop(next(iter(_PLANS)))
    _PLANS[key] = entry


def _loose(opts_json: str) -> str:
    """A plan's options without its judge (`judged_opts`), but for a Challenge Live stage's bonus: a
    plan chosen for one is not the team's plan anywhere else."""
    opts = json.loads(opts_json)
    judge = json.loads(opts.pop("judge", "[]"))
    bonus = [part for part in judge if isinstance(part, dict) and "formation" in part]
    return json.dumps({**opts, **({"bonus": bonus} if bonus else {})}, sort_keys=True, default=str)


# why a team has no plan when nothing failed: what the account holds does not buy one
UNFUNDED = "the wallet cannot fund a plan for this team"
# ... and why when the search was stopped before it had one
CANCELLED = "the search was cancelled"
# ... or when no board plan of it was found (`tower_teams.purchase`)
NO_BOARD_PLAN = "no board plan for the team"
# ... or when its own figures contradict each other (`tower_teams`): the same search again finds the same
LAW_DISAGREES = "the law disagrees with the verified order"
OTHER_ORDER = "the confirmed law belongs to a different physical order"
CONTRADICTED = (LAW_DISAGREES, OTHER_ORDER)
# ... every other reason is a failure: the team, or a better board of it, was never looked at


def partial(failed: Iterable[str]) -> dict:
    """What an answer says about its own gaps, from its `"<name>: <reason>"` lines (`materials_failed`):
    `{"partial": how many another search may recover, "unscored": how many it would not}`
    (`CONTRADICTED`), each only when there is one. A team the account has no plan for is not a gap."""
    lines = [line for line in failed if not line.endswith((UNFUNDED, CANCELLED, NO_BOARD_PLAN))]
    unscored = sum(line.endswith(CONTRADICTED) for line in lines)
    counts = {"partial": len(lines) - unscored, "unscored": unscored}
    return {name: n for name, n in counts.items() if n}


def held_plan(leader_id: str, member_ids: Sequence[str], song: str | None, opts: dict) -> tuple | None:
    """`(stamp, plan_for(...), limited)` as this process holds it from the account
    files as they are now (`_plan_stamp`), or None: a worker hands it back so the server's
    row detail does not solve the same plan again. The same team, song and options
    (`judged_opts`: the same judge too). A team asked in another member order gets the
    plan held under the order it was solved in: a row opens in its slot order, the search
    held the row's plan in the search's. A caller with no judge (the account's board plan for the row on screen)
    takes the team's latest plan, of those judged without a Challenge Live stage's bonus."""
    stamp = _plan_stamp()
    key = _plan_key(leader_id, member_ids, song, opts)
    held = _PLANS.get(key)
    if held is None or held[0] != stamp:
        team = (key[0], frozenset(key[1]), key[2])
        loose = "judge" not in opts and opts.get("candidates") != FIRST
        want = _loose(key[3]) if loose else key[3]
        held = next(
            (
                entry
                for k, entry in reversed(_PLANS.items())
                if entry[0] == stamp
                and (k[0], frozenset(k[1]), k[2]) == team
                and (_loose(k[3]) if loose else k[3]) == want
            ),
            None,
        )
    return held


def plan_optimal(leader_id: str, member_ids: Sequence[str], song: str | None, opts: dict) -> bool | None:
    """Whether every solve of the plan this process holds for the team ended by itself
    (`COMPLETE`: the same plan when solved again), False when one stopped on the solver's time
    limit; None when no plan is held. True does not say the plan is the best one there is."""
    held = held_plan(leader_id, member_ids, song, opts)
    return None if held is None or len(held) < 3 else held[2] is False


def carried_plan(leader_id: str, member_ids: Sequence[str], song: str | None, opts: dict) -> tuple | None:
    """The plan this process holds for the team, to hand to a worker with the task
    (`plan_and_score`'s 7th item), or None. Only one every solve of which ended by itself
    (`COMPLETE`): a plan stopped on the node limit is solved again by the worker, whose
    answers then carry its flag (`plan_optimal` false). Carrying complete plans saves
    re-solving them when a filtered search follows an unfiltered one (about a fifth of
    the worker time). The plan travels under its whole key, its judge included."""
    held = held_plan(leader_id, member_ids, song, opts)
    return held if held is not None and len(held) >= 3 and held[2] is False else None


def remember(
    leader_id: str, member_ids: Sequence[str], song: str | None, opts: dict, entry: tuple | None
) -> None:
    """Hold a plan a worker solved (`held_plan` there), while the account files are
    the ones it was solved from."""
    if entry is not None and entry[0] == _plan_stamp():
        _hold(_plan_key(leader_id, member_ids, song, opts), entry)


def pool_setup(
    leader_id: str,
    member_ids: Sequence[str],
    opts: dict,
    leaf: RefineContext,
    by_id: Mapping[str, Card],
    tree_for: Callable[..., Any],
    budget_for: Callable[..., Any],
    plan_cache: Any,
    *,
    screen_charts: Sequence[int] | None = None,
    should_stop: Callable[[], bool] | None = None,
    score_board: Callable[[CommonBoard], Sequence[float]] | None = None,
) -> tuple[Any, tuple[dict, dict, dict], bool | None] | None:
    """`(common_board.CommonSetup, the plan (team state, bench, whole), whether its solves ended by
        themselves)`: ONE purchase within the wallet and ONE setup on it for every chart of `leaf`, for
        the objective of `opts`; None when the wallet cannot fund one.

        The planner (`plan_for`, no song of its own) values every node on the pool (`setup_pool`) and its
        plans are judged by their common Connect deal over the whole purchase, team and bench, on every
        chart (`common_board.common_deal`). The deal is then solved again on the exact scores and the
        members' frequency counts chosen for every chart (`common_board.solve_setup`), keeping each node
        the account already holds: a count the plan bought is not bought, one the account holds stays
        (dropping it would be a reset). All of it on the deal's first round; its bisection
        (`common_deal.solve`) is then tried on the boards chosen and served only where the exact mean is
        higher, since what it improves is a linear model. Last, every socket that can be is left as the
    account has it (`_given_back`). The mean is the leaf's own (`RefineContext.chart_draw`)."""
    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver import common_board as cb  # noqa: PLC0415

    team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
    objective = obj.of(opts)
    leaf = objective_leaf(leaf, opts)
    opts, first = _made_from(opts)
    side = (by_id, tree_for, budget_for)

    def judge_whole(whole: dict, bench: dict) -> float:
        purchase = plan_purchase(leader_id, member_ids, ({}, bench, whole), leaf, opts.get("targets"))
        return cb.common_deal(
            leaf, *side, team, purchase, objective, passes=1, rounds=1, score_board=score_board
        ).mean

    pooled = {**opts, "song_pool": setup_pool(leaf, *side, team, plan_cache, objective)}
    joint = _pool_climb(leaf, by_id, tree_for, budget_for, leader_id, member_ids, pooled, first)
    planned = plan_for(
        leader_id,
        member_ids,
        None,
        pooled,
        should_stop=should_stop,
        whole_judge=judge_whole,
        joint=joint,
        made_from=getattr(leaf, "made_from", None),
    )
    if planned is None:
        return None
    purchase = plan_purchase(leader_id, member_ids, planned, leaf, opts.get("targets"))
    memo = cb.SetupMemo()
    got = cb.solve_setup(
        leaf,
        *side,
        team,
        purchase,
        objective,
        screen_charts=screen_charts,
        verify=PLAN_VERIFY,
        rounds=1,
        memo=memo,
        score_board=score_board,
    )
    kept = dataclasses.replace(purchase, nodes=got.board.nodes)
    dealt = cb.common_deal(
        leaf, *side, team, kept, objective, start=got.board, passes=1, memo=memo, score_board=score_board
    )
    # `dealt` is the deal served from here on: its scores are the ones the cards are given back on
    got = dataclasses.replace(got, board=dealt.board, mean=dealt.mean, dealt=dealt)
    got = _given_back(got, leaf, side, team, objective, memo, score_board)
    return got, planned, plan_optimal(leader_id, member_ids, None, pooled)


def _pool_climb(leaf, by_id, tree_for, budget_for, leader_id, member_ids, pooled, first=None):
    """`pool_climb.PoolClimb` of a pool's plan on the charts it is valued on (`setup_pool`'s sample,
    `board_plan_solver.pool_shares`), or None: no chart of the sample in `leaf`."""
    import board_plan_solver as bps  # noqa: PLC0415
    import pool_climb  # noqa: PLC0415

    by_song = {str(chart_song(c.music_id, c.difficulty)): c for c in leaf.charts}
    charts = [(by_song[s], share) for s, share in bps.pool_shares(pooled["song_pool"]) if s in by_song]
    if not charts:
        return None
    # the charts the cooldown counts are screened on, spread over the pool as every sample of it is
    import two_stage  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import draw_weights  # noqa: PLC0415

    counted: list = []
    if len(leaf.charts) > len(charts):
        keep = {id(c) for c in two_stage.chart_sample(leaf.charts, POOL_COUNT_CHARTS)}
        at = [i for i, c in enumerate(leaf.charts) if id(c) in keep]
        counted = list(zip([leaf.charts[i] for i in at], draw_weights(leaf, at) or [1.0] * len(at)))
    return pool_climb.PoolClimb(
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        charts,
        _read("board_state.json"),
        flow=pooled.get("connect_flow", True),
        by_max=obj.of(pooled).by_max,
        counted=counted,
        common=True,
        first=first,
    )


def _charts_climb(
    leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart_indices, charts, opts, first=None
):
    """`pool_climb.PoolClimb` of a plan judged on a few charts (a Holomem Rating setup for every
    song): every chart exactly, its own song bonus included, weighted as the leaf's mean."""
    import pool_climb  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import draw_weights  # noqa: PLC0415

    weights = draw_weights(leaf, chart_indices) or [1.0] * len(charts)
    return pool_climb.PoolClimb(
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        list(zip(charts, weights)),
        _read("board_state.json"),
        flow=opts.get("connect_flow", True),
        by_max=obj.of(opts).by_max,
        priced=False,
        first=first,
    )


def _given_back(
    got: Any,
    leaf: RefineContext,
    side: tuple[Any, Any, Any],
    team: Team,
    objective,
    memo: Any,
    score_board: Callable[[CommonBoard], Sequence[float]] | None = None,
) -> Any:
    """`got` (`common_board.CommonSetup`) with every Connect card moved for nothing back where the
    account has it (`connect_exact.given_back`): the same boards and counts, fewer sockets to change in
    game, and the mean of that deal on every chart of `leaf` for `objective`, never a lower one."""
    import connect_exact  # noqa: PLC0415

    from hbuilder.domain.common_deal import worth  # noqa: PLC0415
    from hbuilder.solver import common_board as cb  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights  # noqa: PLC0415

    board, weights = got.board, draw_weights(leaf)
    ids = (team.leader.id, tuple(m.id for m in team.members))

    def mean_of(deal: Mapping) -> float:
        stated = dataclasses.replace(board, deal=tuple(sorted(deal.items())))
        figures = (
            score_board(stated) if score_board else cb.judge(leaf, *side, ids, stated, objective, memo=memo)
        )
        return chart_mean(figures, weights)

    model = cb.assembled(leaf, *side, team, board)
    shares = cb.context_shares(leaf.charts, got.dealt.scores, model, weights)
    problem = cb.deal_problem_for(leaf, team, board.nodes, shares, board.bench, board.bench_open)
    group_of = {card: j for j, (_offsets, _permil, ids_) in enumerate(problem.groups) for card in ids_}
    row_of = {row: i for i, row in enumerate(problem.rows)}
    whole = dict(board.deal)
    # the pinned sockets (`DealProblem.pinned`) are no row of the problem and their cards in no
    # group: they stay in every deal tried, outside what is given back
    held = {s: card for s, card in whole.items() if s not in row_of or card not in group_of}
    deal = {s: card for s, card in whole.items() if s not in held}
    account = {s: card for s, card in problem.incumbent.items() if s in row_of and card in group_of}
    kept, mean = connect_exact.given_back(
        deal,
        account,
        row_of,
        lambda d: worth(problem, {row_of[s]: group_of[card] for s, card in d.items()}),
        lambda d: mean_of({**d, **held}),
        mean_of(whole),
        complete=True,
        # A return in a shared setup costs one full evaluation across every
        # chart. Keep exhaustive undo trials on small pools.
        shortlist=3 if len(leaf.charts) > POOL_PLAN_CHARTS else None,
    )
    if kept == deal:
        return got
    kept = {**kept, **held}
    return dataclasses.replace(
        got, board=dataclasses.replace(board, deal=tuple(sorted(kept.items()))), mean=mean
    )


# The songs one purchase for many charts is valued on: each node, grouping and Act level costs a
# scoring per song. Songs with a cast: one of the whole cast would weigh a sixth of the plan where
# it is a few of the charts (its yellows are a term of their own)
POOL_PLAN_CHARTS = 6

# The charts of a pool the members' cooldown counts are screened on (`pool_climb.PoolCounts`): how
# the ACTIVEs fall on a chart's notes is each chart's own, and a few do not speak for the rest
POOL_COUNT_CHARTS = 64


def setup_pool(leaf: RefineContext, by_id, tree_for, budget_for, team: Team, plan_cache, objective) -> list:
    """The planner's `song_pool` (`common_board.context_song_pool`) of one purchase for every chart of
    `leaf`, the leaf of `objective` (`objective_leaf`), in its own mean (`RefineContext.chart_draw`):
    each singer context's yellows at what a permil of its bonus is worth to the team, the whole cast's
    included, and the POOL_PLAN_CHARTS songs everything else is valued on. The worth is read on the
    team's quick setup, its boards planned from its points alone (no plan within the wallet is
    needed first)."""
    import two_stage  # noqa: PLC0415

    from hbuilder.solver import common_board as cb  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import draw_weights  # noqa: PLC0415

    weights = draw_weights(leaf)
    nodes = cb.planned_union(leaf, team, tree_for, budget_for, plan_cache)
    first = cb.solve_deal(leaf, team, cb.Purchase(nodes), cb.chart_shares(leaf.charts, weights), rounds=1)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    board = cb.CommonBoard.of(nodes, first.deal)
    scores = cb.judge(leaf, by_id, tree_for, budget_for, ids, board, objective)
    at = {id(c): k for k, c in enumerate(leaf.charts)}
    sung = [c for c in leaf.charts if c.singers] or list(leaf.charts)
    if leaf.chart_draw is None:
        sample = two_stage.chart_sample(sung, POOL_PLAN_CHARTS)
        shares = [1.0 / len(sample)] * len(sample)
    else:
        flags = leaf.chart_draw[1]
        event = [c for c in sung if flags[at[id(c)]]]
        rest = [c for c in sung if not flags[at[id(c)]]]
        k = min(len(event), max(1, round(POOL_PLAN_CHARTS * leaf.chart_draw[0]))) if event else 0
        picked = two_stage.chart_sample(event, k) if k else []
        picked += two_stage.chart_sample(rest, POOL_PLAN_CHARTS - k) if rest else []
        sample = sorted(picked, key=lambda c: at[id(c)])
        small = cb.on_charts(leaf, [at[id(c)] for c in sample])
        shares = draw_weights(small) or [1.0 / len(sample)] * len(sample)
    return cb.context_song_pool(
        leaf.charts,
        scores,
        first.song_bonus,
        weights=weights,
        whole_cast=sorted(_read("board_state.json")),
        valued={str(chart_song(c.music_id, c.difficulty)): w for c, w in zip(sample, shares)},
    )


# The counts combinations verified on a plan's setup (`common_board.solve_setup`'s `verify`)
PLAN_VERIFY = 3


def plan_purchase(
    leader_id: str,
    member_ids: Sequence[str],
    planned: tuple[dict, dict, dict],
    leaf: RefineContext,
    targets: Mapping[str, Mapping[str, str]] | None = None,
) -> Any:
    """The `common_board.Purchase` of a plan within the wallet (`plan_for`'s `(team state, bench,
    whole plan)`): the team's bought nodes, the plan's off-team boards with the sockets they buy
    unlocked, and every node kept that the account holds on the team's boards (no reset beyond the
    plan's own) or that the request asks to buy or keep (the plan options' `targets`)."""
    from hbuilder.solver import common_board as cb  # noqa: PLC0415

    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
    _state, bench, whole = planned
    bench_open = {c: frozenset(v or {}) for c, v in (leaf.bench_sockets or {}).items() if c not in team_chrs}
    bench_open.update(
        {
            c: frozenset(n for n in v["nodes"] if n.startswith("S"))
            for c, v in whole.items()
            if c not in team_chrs
        }
    )
    nodes = {c: frozenset(v["nodes"]) for c, v in whole.items() if c in team_chrs}
    owned = _read("board_state.json")
    keep = {
        c: frozenset((owned.get(c) or {}).get("nodes") or ()) | frozenset((targets or {}).get(c) or ())
        for c in nodes
    }
    return cb.Purchase(nodes, bench, bench_open, keep)


def rating_on_plan(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, the row's plan (team state, bench, whole), records,
    objective, plan options[, generation])` -> `(index, common_board.RatingSetup or None,
    common_board.payload or None, reason)`: a Holomem Rating row within the wallet on ONE setup for
    every song, ranked by the rating (`common_board.rating_setup`) by `objective`: a set of the leaf's
    charts is solved as the plan played as one setup on those charts (`plan_purchase`: nothing bought
    beyond the plan, no node the account holds dropped, the sockets the options pin held; its deal and
    counts for the objective), every candidate rated on every chart, by the Max at the slot order best
    for it. Worker and one-worker pool as `plan_and_score`."""
    index, leader_id, member_ids, planned, records, objective, opts, *rest = item
    try:
        by_max = obj.received(obj.RANK, objective).by_max
        from hbuilder.domain.team import Team  # noqa: PLC0415
        from hbuilder.solver import common_board as cb  # noqa: PLC0415

        leaf, by_id, tree_for, budget_for, should_stop = _leaf_side(local, rest[0] if rest else None)
        if should_stop is not None and should_stop():
            return index, None, None, CANCELLED
        leaf = pinned_leaf(leaf, opts)
        ids = (leader_id, tuple(member_ids))
        each = dataclasses.replace(leaf, board_cast=None, board_per_chart=True)
        memo = cb.SetupMemo()  # one team on one plan: its boards scored and assembled once
        memo.universe = {memo.kind(each): each, memo.kind(leaf): leaf}

        team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
        purchase = plan_purchase(leader_id, member_ids, planned, leaf, opts.get("targets"))
        objective = obj.received(obj.ORDER, objective)

        def solve(charts):
            sub = dataclasses.replace(each, charts=tuple(leaf.charts[i] for i in charts))
            got = cb.solve_setup(
                sub,
                by_id,
                tree_for,
                budget_for,
                team,
                purchase,
                objective,
                passes=cb.RATING_PASSES,
                verify=PLAN_VERIFY,
                memo=memo,
            )
            return got.board, got.counts

        def rate(board):
            # ranked by the Max, each chart plays the slot order best for the Max, both figures there
            both = cb.judge(leaf, by_id, tree_for, budget_for, ids, board, objective, both=True, memo=memo)
            return [e for e, _top in both], [top for _e, top in both]

        setup = cb.rating_setup([c.music_id for c in leaf.charts], dict(records), by_max, solve, rate)
        team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
        bench_nodes = {c: frozenset(v["nodes"]) for c, v in planned[2].items() if c not in team_chrs}
        return index, setup, cb.payload(setup.board, setup.counts, bench_nodes), None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row note, not a dead search
        return index, None, None, f"{type(exc).__name__}: {exc}"


# the plan cache of a pool with no worker processes, by its leaf
_LOCAL_CACHE: list = []


def _plan_cache_of(leaf: RefineContext, by_id: Mapping[str, Card], local: tuple | None) -> Any:
    """The plan cache a task on `leaf` reads: its worker's, or in this process one per leaf."""
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    if local is None:
        return pr._worker_plan_cache()
    if not _LOCAL_CACHE or _LOCAL_CACHE[0] is not leaf:
        _LOCAL_CACHE[:] = [leaf, pr.new_plan_cache(leaf, by_id)]
    return _LOCAL_CACHE[1]


def pool_and_score(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, plan options, screen chart indices[, generation])` -> `(index,
    mean or None, common_board.payload or None, reason, None)`: an In general row within the wallet on ONE
    purchase and ONE setup for every chart (`pool_setup`), for the options' objective. The options may
    ask for the row's second plan (`second_plan`): without a mean or a reason, its first one stays.
    Worker and one-worker pool as `plan_and_score`."""
    index, leader_id, member_ids, opts, screen, *rest = item
    try:
        from hbuilder.solver import common_board as cb  # noqa: PLC0415

        obj.received(obj.CONNECT, obj.of(opts))
        leaf, by_id, tree_for, budget_for, should_stop = _leaf_side(local, rest[0] if rest else None)
        if should_stop is not None and should_stop():
            return index, None, None, CANCELLED, None
        got = pool_setup(
            leader_id,
            member_ids,
            opts,
            leaf,
            by_id,
            tree_for,
            budget_for,
            _plan_cache_of(leaf, by_id, local),
            screen_charts=screen,
            should_stop=should_stop,
        )
        if got is None:
            return index, None, None, UNFUNDED, None
        setup, planned, optimal = got
        team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
        bench_nodes = {c: frozenset(v["nodes"]) for c, v in planned[2].items() if c not in team_chrs}
        data = cb.payload(setup.board, setup.counts, bench_nodes)
        data["plan_optimal"] = optimal
        if not better_than_first(opts, float(setup.mean), data):
            return index, None, None, None, None
        return index, float(setup.mean), data, None, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row note, not a dead search
        return index, None, None, f"{type(exc).__name__}: {exc}", None


def leaf_judge(
    leaf: RefineContext,
    by_id: Mapping[str, Card],
    tree_for: Callable[..., Any],
    budget_for: Callable[..., Any],
    leader_id: str,
    member_ids: Sequence[str],
    chart_indices: Sequence[int] | None = None,
) -> Callable[[dict, dict], float]:
    """`plan_for`'s judge on a ranking leaf: a plan scored as `plan_and_score` scores a row --
    the team's boards and the off-team bench from the plan, root sockets chosen with the
    team's, `parallel_refine.evaluate` on the leaf's charts."""
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    def judge(team_state, bench):
        ctx = pr.plan_context(leaf, team_state, bench)
        return float(
            pr.evaluate(
                ctx,
                by_id,
                tree_for,
                budget_for,
                (leader_id, tuple(member_ids), chart_indices),
                plan_cache=None,
            )
        )

    return judge


def _joint_plans(opts: Mapping, song: str | None) -> bool:
    """Whether a plan with these options, judged on one chart, is the joint planner's
    (`joint_plan`): every plan on a song of its own, a screening one too (`opening_opts`)."""
    return bool(song) and not opts.get("song_pool")


def _joint(leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart_indices, opts, song, first=None):
    """`joint_plan.Planner` of a plan judged by `leaf` (the objective's, `objective_leaf`) on one
    chart, `pool_climb.PoolClimb` on several (`first`: the first plan's payload, of a second one), or
    None where another planner answers it (`_joint_plans`)."""
    if not _joint_plans(opts, song):
        return None
    charts = leaf.charts if chart_indices is None else tuple(leaf.charts[i] for i in chart_indices)
    if len(charts) > 1:
        return _charts_climb(
            leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart_indices, charts, opts, first
        )
    if len(charts) != 1:
        return None
    import joint_plan  # noqa: PLC0415

    obj.received(obj.PURCHASE, obj.of(opts))
    obj.received(obj.PURCHASE, _judged_by(leaf))
    by_max = obj.of(opts).by_max
    if opts.get("planner") == TABLES:
        import team_buy  # noqa: PLC0415

        side = (leaf, by_id, tree_for, budget_for, leader_id, member_ids, charts[0])
        return team_buy.Buyer(*side, by_max=by_max, flow=opts.get("connect_flow", True), first=first)
    return joint_plan.Planner(
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        charts[0],
        _read("board_state.json"),
        flow=opts.get("connect_flow", True),
        by_max=by_max,
        opening=bool(opts.get("opening")),
        first=first,
    )


def _dealer(leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart_indices, opts):
    """`connect_exact.dealer` for a plan judged by `leaf` (already the objective's,
    `objective_leaf`), or None: more than one chart."""
    import connect_exact  # noqa: PLC0415

    # the deal is chosen by `leaf`'s score: the objective's (`objective_leaf`)
    obj.received(obj.CONNECT, obj.of(opts))
    return connect_exact.dealer(
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        chart_indices,
        _read("board_state.json"),
        flow=(opts or {}).get("connect_flow", True),
    )


def objective_leaf(leaf: RefineContext, opts: Mapping) -> RefineContext:
    """`leaf` as a plan with `opts` is judged (`parallel_refine.objective_leaf`): with the objective
    "max" the judge's score of a candidate plan is its Max at the slot order best for it -- the
    figure the plan's own valuation was built on (`board_plan_solver`'s `objective`). With
    "expected": `leaf` itself. Options without an objective raise (`objective.of`). The sockets
    the options pin stay as they are in every deal of it (`pinned_leaf`)."""
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    objective = obj.of(opts)
    leaf = pinned_leaf(leaf, opts)
    return pr.objective_leaf(leaf, objective) if objective.by_max else leaf


# (id(leaf), its pinned cards) -> (leaf, the leaf with them): one leaf per pin set
_PINNED_LEAVES: dict = {}


def pinned_leaf(leaf: RefineContext, opts: Mapping | None) -> RefineContext:
    """`leaf` with the sockets `opts["sockets"]` pins (`{chr: {socket: card}}`,
    `ondemand.Assumptions.pinned`) held as they are: its Connect cards a
    `board_plan.PinnedConnectCards`. `leaf` itself without a pin."""
    from hbuilder.domain.board_plan import pin_connect_cards  # noqa: PLC0415

    if not (opts or {}).get("sockets"):
        return leaf
    cards = pin_connect_cards(leaf.connect_cards, (opts or {}).get("sockets"))
    if cards is leaf.connect_cards:
        return leaf
    key = (id(leaf), id(cards))
    hit = _PINNED_LEAVES.get(key)
    if hit is None or hit[0] is not leaf:
        if len(_PINNED_LEAVES) > 32:
            _PINNED_LEAVES.clear()
        hit = _PINNED_LEAVES[key] = (leaf, dataclasses.replace(leaf, connect_cards=cards))
    return hit[1]


def _judged_by(leaf) -> obj.Objective:
    """The objective a judge on `leaf` scores for: the Max on an all-fire leaf, else the
    expectation (what `objective_leaf` made of the plan's options)."""
    cfg = getattr(leaf, "cfg", None)
    return obj.Objective.MAX if getattr(cfg, "active_all_fire", False) else obj.Objective.EXPECTED


def _leaf_side(local, generation):
    """`(leaf, by_id, tree_for, budget_for, should_stop)` of a task: a RefinePool worker's own
    (`local` None; it stops once the parent stops `generation`), or the one-worker pool's
    in-process helpers."""
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    if local is not None:
        return local
    should_stop = (lambda: pr.stopped(generation)) if generation is not None else None
    return pr._CTX, pr._BY_ID, pr._tree_for, pr._budget_for, should_stop


def plan_and_score(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, song, chart_indices, plan options[, carried plan[,
    generation]])` -> `(index, score or None, team board state or None, reason, the held
    plan for `remember`)`: a score always with the plan it was read on, also when the account's files
    are written while it is solved. In a RefinePool worker (`local` None) the leaf context is the
    worker's own (`_CTX`) and the generation is `dispatch`'s: once the parent stops it the
    plan stops before its next MILP. A pool of one worker has no worker processes and runs
    it in the server process with `local = (ctx, by_id, tree_for, budget_for, should_stop)`,
    the pool's in-process helpers. A carried plan (`carried_plan` in the parent) is the one
    `plan_for` would solve again from the same account files: it is held here and used."""
    index, leader_id, member_ids, song, chart_indices, opts, *rest = item
    carried = rest[0] if rest else None
    generation = rest[1] if len(rest) > 1 else None
    try:
        from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

        leaf, by_id, tree_for, budget_for, should_stop = _leaf_side(local, generation)
        leaf = objective_leaf(leaf, opts)
        # the candidates' judge, as it scores
        obj.received(obj.PURCHASE, _judged_by(leaf))
        if should_stop is not None and should_stop():
            return index, None, None, CANCELLED, None
        opts, first = _made_from(opts)
        if carried is not None and carried[0] == _plan_stamp():
            _hold(_plan_key(leader_id, member_ids, song, opts), carried)
        scored: dict = {}
        given: list = []
        side = (leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart_indices)
        joint = _joint(*side, opts, song, first)
        planned = plan_for(
            leader_id,
            member_ids,
            song,
            opts,
            should_stop=should_stop,
            judge=leaf_judge(*side),
            scored=scored,
            dealer=_dealer(*side, opts),
            joint=joint,
            made_from=getattr(leaf, "made_from", None),
            given=given,
        )
        if planned is None:
            stopped = should_stop is not None and should_stop()
            return index, None, None, CANCELLED if stopped else UNFUNDED, None
        team_state, bench, _whole = planned
        # the plan's own judge is this very evaluation; a held plan is evaluated here
        value = scored.get("score")
        if value is None:
            # the bench's root sockets chosen with the team's (each card once, account-wide),
            # or the plan's own cards when it states them
            ctx = pr.plan_context(leaf, team_state, bench)
            value = pr.evaluate(
                ctx,
                by_id,
                tree_for,
                budget_for,
                (leader_id, tuple(member_ids), chart_indices),
                plan_cache=None,
            )
        return index, float(value), team_state, None, given[0]
    # SystemExit too: it would end the worker, and `imap_unordered` waits for a lost task
    # forever -- a search that never returns and cannot be cancelled
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row note, not a dead search
        return index, None, None, f"{type(exc).__name__}: {exc}", None


def plan_again(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """A team's second plan on one song (`second_plan`), as `plan_and_score` answers: without a score
    or a reason, its first one stays. The plan it answers has a fourth item: whether it was made from
    the account's files as they are, for a row served on it to keep (`Funnel`)."""
    index, value, state, reason, held = plan_and_score(item, local)
    if value is None or not better_than_first(item[5], value, {"team": held[1][2]}):
        return index, None, None, reason, None
    made_from = getattr(_leaf_side(local, None)[0], "made_from", None)
    return index, value, state, None, (*held[:3], made_from is not None and tuple(made_from) == held[0])


def bought_again(item: Sequence[Any], value: float, whole: Mapping, local: tuple) -> tuple | None:
    """The second plan (`plan_again`) of the team `item` whose first, `whole`, is worth `value`: `plan_for`'s
    answer, held and kept in the first's place as a search does for a row it serves (`Funnel`). None where
    the first one stays."""
    index, leader_id, member_ids, song, charts, opts = item
    again = {**opts, "first": (value, {"team": whole})}
    _index, best, _state, reason, held = plan_again(
        (index, leader_id, member_ids, song, charts, again), local
    )
    if reason:
        logging.getLogger(__name__).warning("%s keeps its first plan: %s", leader_id, reason)
    if best is None:
        return None
    remember(leader_id, member_ids, song, opts, held)
    if held[3]:
        _keep_plan(_plan_key(leader_id, member_ids, song, opts), held, best, opts, AGAIN)
    return held[1]


def plan_and_rate(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, plan options, song, chart_indices, records[, generation])` ->
    `(index, value or None, common_board.payload or None, reason, common_board.RatingSetup or None)`: a
    Holomem Rating row within the wallet, its plan (`plan_and_score`, for `song` judged on
    `chart_indices`) played as ONE setup on every song (`rating_on_plan`), at that setup's rating.
    The options may ask for the row's second plan (`second_plan`)."""
    index, leader_id, member_ids, opts, song, chart_indices, records, *generation = item
    made = plan_and_score((index, leader_id, member_ids, song, chart_indices, opts, None, *generation), local)
    _index, value, _state, reason, held = made
    if value is None or held is None or held[1] is None:
        return index, None, None, reason, None
    _index, setup, data, reason = rating_on_plan(
        (index, leader_id, member_ids, held[1], records, obj.of(opts), opts, *generation), local
    )
    if setup is None:
        return index, None, None, reason, None
    data["plan_optimal"] = held[2] is False
    if not better_than_first(opts, setup.value, data):
        return index, None, None, None, None
    return index, setup.value, data, None, setup


def second_plan(opts: dict | None, value: float, data: Mapping) -> dict | None:
    """The options of a team's second plan for several charts, made from its first (`data`, the
    `common_board.payload` it is served on, worth `value`): the whole purchase, every board and card in
    one MILP, where the first was bought with the fast planner alone. None under a reset cap, where the
    first plan is the whole purchase already (`pool_climb.PoolClimb`). Boards nothing is bought for
    (`opts` None) have a second plan too, their Connect cards dealt again (`pool_board.plan_pool`)."""
    if opts is None:
        return {"first": (value, data)}
    return None if opts.get("max_resets") is not None else {**opts, "first": (value, data)}


def opts_text(opts: dict) -> str:
    """Plan options as text, a second plan's naming its first by a digest (`_made_from`)."""
    return json.dumps(_made_from(opts)[0], sort_keys=True, default=str)


def _made_from(opts: dict) -> tuple[dict, Mapping | None]:
    """`(the options a plan is held under, the payload it starts from or None)`: a second plan's
    (`second_plan`) name the first by a digest, so it is a plan of its own wherever it is held."""
    first = opts.get("first")
    if first is None:
        return opts, None
    text = json.dumps(first, sort_keys=True).encode()
    return {**opts, "first": hashlib.blake2s(text).hexdigest()}, first[1]


def better_than_first(opts: Mapping, value: float, data: Mapping) -> bool:
    """Whether a plan worth `value` on the setup `data` is served: always a first one, and a second one
    (`second_plan`) when it has more of the nodes asked for than the first, or as many and is worth more. One
    bought from tables needs only be worth as much: it holds more of the account's own nodes (`team_buy`)."""
    first = opts.get("first")
    if first is None:
        return True
    import board_plan_solver as bps  # noqa: PLC0415

    targets = opts.get("targets")
    before = (bps.targets_met(targets, stated_nodes(first[1])), first[0])
    now = (bps.targets_met(targets, stated_nodes(data)), value)
    return now > before or (now == before and opts.get("planner") == TABLES)


def stated_nodes(data: Mapping) -> dict[str, dict]:
    """The nodes of every board a `common_board.payload` states, team and bench (`{chr: {nodes}}`)."""
    boards = {c: {"nodes": list(v["nodes"])} for c, v in data["team"].items()}
    return {**{c: {"nodes": list(v)} for c, v in (data.get("bench_nodes") or {}).items()}, **boards}


class Funnel:
    """The board plans of ONE search as tasks that follow from each other, for `run_funnels` to
    run -- alone, or together with other searches' funnels so that no worker waits while one
    search is between two of its steps. The tasks and their inputs do not depend on what else
    runs beside them, so neither does the answer.

    Every team of `items` gets its plan from `task`: `plan_and_score` (one song), or a task of a setup
    for several charts (`pool_and_score`, `plan_and_rate`, `pool_board.plan_pool`), whose items have the
    plan options in fourth place. All of them answer `(index, value or None, what the plan holds, why
    there is none, ...)`.

    `second` (`plan_cut.SECOND`): the rows it takes by their first plan get the second plan of a
    setup for several charts (`second_plan`), and are served on the better of the two. A row's starts
    as soon as it is certain to be among the `first` of them -- fewer than those can still rank
    above it: those planned above it plus every plan not back yet (a failed plan only drops out) -- so
    the workers a finished first wave leaves idle take them while the last first plans run.

    The plans of one song (`plan_and_score`) have a second one by themselves (`plan_again`), for the rows of
    `SHOWN` unless `second` says others (`shown`). A search of one song ends on them, so while it runs
    alone the best rows so far get theirs as soon as no more first plans than those are out (`early`): a row
    that the last ones put out of the cut is served on its first plan, whatever its second one gave.

    `follow(answer)`: more items a first plan brings; `to_come()`: how many more they may be.

    `beside()`: more items (`search_steps.Beside`), asked for once `named` is done: at the start, or when
    `run_funnels` says so (`arrived`), whatever is out then. `to_come()` says how many they may be at most. They
    take nothing from `items`: whatever cut takes the best rows (`second`, `screen`) takes those it would take
    among `items` alone as well, so a team is never served on a lesser plan because of another; and one without
    a plan is only logged, not in `failed`: the answer without it is whole.

    A plan bought from tables (`table_opts`) that failed, first or second, or is worth more than `most(index)`
    says a plan of that team can be (None: nothing says) is not served: the team starts again without the
    tables, as in a request they do not cover, and `declined` says why. For a second one that is once every
    second plan of the cut is back, and only in the cut: the answer does not depend on which ends first.

    With a `screen` (`plan_cut.PROVISIONAL`, for a caller that reads only its `first` best rows of one song):

    1. every team gets a screening plan (`opening_opts`), judged as a plan is;
    2. the teams it takes by their screening value, and those whose screening plan failed, get
       their plan.

    A team the screen leaves out gets no plan and is not served. The screen is an
    approximation: its margin is a measured recall, not a bound.

    `rank(index, value)`: a planned row's sort key, lowest first, its first figure what the row is worth
    with the sign changed. `on_plan(answer)`: each first plan's, as it is accepted. `progress(done,
    total)` counts every task (`total` estimated until the rows shown are known). `screened` (a dict)
    receives each team's screening value by index.

    `got`: the answer each team is served on, by index. `answers`: every plan's, `(its item, the
    answer)`. `failed`: `(index, why)` of the teams without a plan, then of the rows whose second one
    failed (they keep their first). A wider purchase of one song (`plan_again`) that fails is only logged:
    the request asks for the plan the row keeps."""

    def __init__(
        self,
        items: Sequence[Sequence[Any]],
        *,
        rank: Callable[[Any, float], Any],
        task: Callable[..., tuple] | None = None,
        second: Cut | None = None,
        follow: Callable[[tuple], Sequence[Sequence[Any]]] | None = None,
        to_come: Callable[[], int] | None = None,
        beside: Callable[[], Sequence[Sequence[Any]]] | None = None,
        named: Future | None = None,
        on_plan: Callable[[tuple], None] | None = None,
        progress: Callable[[int, int], None] | None = None,
        screen: Cut | None = None,
        screened: dict | None = None,
        most: Callable[[Any], float | None] | None = None,
    ) -> None:
        self.items = list(items)
        self.item_of = {it[0]: it for it in self.items}
        self.task, self.again = task or plan_and_score, task or plan_again
        self.early = task is None
        self.second = SHOWN if task is None and second is None else second
        self.taken: set = set()  # the rows the cut takes, once every first plan is back
        self.rank, self.follow, self.to_come = rank, follow, to_come
        self.beside, self.named, self.own = beside, named, {it[0] for it in self.items}
        self.added: set = set()  # the items `beside` brought
        self.on_plan, self.progress = on_plan, progress
        self.screen = screen if screen is not None and len(self.items) > screen.first + 1 else None
        self.screened = screened
        self.first: dict = {}
        self.seconds: dict = {}
        self.lost: dict = {}  # index -> why it has no plan
        self.started: dict = {}  # index -> its second plan's item
        self.pending = 0  # first plans not back yet
        self.done = self.known = 0
        self.stage = "plans"
        self.waiting = 0  # screens not back yet
        self.values: dict = {}
        self.unscreened: set = set()  # the teams whose screening plan failed
        self.most = most
        self.declined: dict = {}  # index -> why its plan from tables is not served
        self.refused: dict = {}  # index -> the same of a second plan, until its row is known to be in the cut

    @property
    def got(self) -> dict:
        seconds = {k: out for k, out in self.seconds.items() if k in self.taken and out[1] is not None}
        return {**self.first, **seconds}

    @property
    def answers(self) -> list:
        return [
            (of[k], out)
            for of, back in ((self.item_of, self.first), (self.started, self.seconds))
            for k, out in back.items()
        ]

    @property
    def failed(self) -> list:
        seconds = [] if self.task is plan_and_score else [(k, o[3]) for k, o in self.seconds.items() if o[3]]
        return [(k, why) for k, why in sorted(self.lost.items()) + sorted(seconds) if k not in self.added]

    @property
    def coming(self) -> Future | None:
        """What says that the items beside the first ones can be asked for (`arrived`); None: none are to come."""
        return self.named if self.beside is not None else None

    def start(self) -> list:
        """The tasks to begin with."""
        if self.named is None or self.named.done():
            self._beside()
        if self.screen is None:
            self.pending = self.known = len(self.items)
            return [(self.task, it) for it in self.items]
        self.stage, self.waiting = "screens", len(self.items)
        self.known = 2 * len(self.items)
        return [self._opening(it) for it in self.items]

    def _opening(self, it: Sequence[Any]) -> tuple:
        """The task of the screening plan of an item."""
        return self.task, (*it[:5], opening_opts(it[5]), None)

    def arrived(self) -> list:
        """The tasks that follow from `coming` being done."""
        brought = self._beside()
        if self.stage == "screens":
            self.waiting += len(brought)
            self.known += 2 * len(brought)
            return [self._opening(it) for it in brought] or self._screened()
        self.pending += len(brought)
        follow = [(self.task, it) for it in brought] + self._seconds()
        self.known += len(follow)
        if self.progress and self.done == self.known:  # no answer is left to say that none came
            self.progress(self.done, self.known)
        return follow

    def more(self, _task, out) -> list:
        """The tasks that follow from the answer `out`."""
        self.done += 1
        why = self._refused(out)
        if out[0] in self.started:
            if why is not None:
                self.refused[out[0]], out = why, (out[0], None, None, why, None)
            self.seconds[out[0]] = out
            if why is None and self.task is plan_and_score and out[3] and out[3] != CANCELLED:
                leader_id = self.started[out[0]][1]
                logging.getLogger(__name__).warning("%s keeps its first plan: %s", leader_id, out[3])
            self._serve(out[0])
            follow = self._settled()
            self.known += len(follow)
        elif why is not None:
            follow = [self._without_tables(out[0], why)]
            self.known += 1
        elif self.stage == "screens":
            follow = self._screen_back(out)
        else:
            self.pending -= 1
            follow = self._accept(out)
            self.known += len(follow)
        if self.progress:
            due = (
                min(self.second.first, len(self.items))
                if self.second and self.pending and not self.started
                else 0
            )
            self.progress(self.done, max(self.known + self._to_come() + due, self.done))
        return follow

    def _refused(self, out) -> str | None:
        """Why the plan from tables of the answer `out` is not served; None: it is, or it is no such plan."""
        if self.task is not plan_and_score or out[3] == CANCELLED:
            return None
        if self.item_of[out[0]][5].get("planner") != TABLES:
            return None
        most = self.most(out[0]) if self.most is not None and out[1] is not None else None
        if most is not None and out[1] > most:
            return f"a plan worth {out[1]:.0f}, more than its ceiling of {most:.0f}"
        return out[3]

    def _settled(self) -> list:
        """Once every plan of the cut is back, the tasks of the rows in it whose second plan was refused."""
        if self.pending or self._to_come() or self.started.keys() & self.taken - self.seconds.keys():
            return []
        return [
            self._without_tables(k, self.refused.pop(k)) for k in sorted(self.refused.keys() & self.taken)
        ]

    def _without_tables(self, k, why: str) -> tuple:
        """The task that plans the team again without the tables, whichever of its two plans was refused."""
        index, leader_id, member_ids, song, charts, opts = self.item_of[k][:6]
        self.declined[k] = why
        plain = {name: value for name, value in opts.items() if name != "planner"}
        held = carried_plan(leader_id, member_ids, song, plain)
        self.item_of[k] = (index, leader_id, member_ids, song, charts, plain, held)
        if self.started.pop(k, None) is not None:
            del self.first[k], self.seconds[k]
            self.pending += 1
        return self.task, self.item_of[k]

    def _to_come(self) -> int:
        """How many more items there may be at most."""
        return self.to_come() if self.to_come is not None and (self.pending or self.beside is not None) else 0

    def _lose(self, k, why: str) -> None:
        self.lost[k] = why
        if k in self.added and why != CANCELLED:
            leader_id = self.item_of[k][1]
            logging.getLogger(__name__).warning("%s, planned beside the search's own: %s", leader_id, why)

    def _accept(self, out) -> list:
        """A first plan's answer: told to the caller, the teams it brings and the second plans it
        makes certain."""
        if self.on_plan:
            self.on_plan(out)
        if out[1] is not None:
            self.first[out[0]] = out
        else:
            self._lose(out[0], out[3])
        brought = list(self.follow(out)) if self.follow is not None else []
        self._join(brought)
        self.own.update(it[0] for it in brought)
        self.pending += len(brought)
        return [(self.task, it) for it in brought] + self._seconds()

    def _beside(self) -> list:
        """The items beside the first ones."""
        if self.beside is None:
            return []
        brought = list(self.beside())
        self.beside = self.to_come = None
        self.added = {it[0] for it in brought}
        self._join(brought)
        return brought

    def _join(self, brought: Sequence[Sequence[Any]]) -> None:
        self.items += brought
        self.item_of.update((it[0], it) for it in brought)

    def _seconds(self) -> list:
        """The second plans of the rows now certain to get one."""
        if self.second is None:
            return []
        keys = {k: self.rank(k, out[1]) for k, out in self.first.items()}
        order = sorted(keys, key=keys.__getitem__)
        due = self.pending + self._to_come()
        most = self.second.first
        # the best of the first items get theirs whatever `beside` brings
        head = [k for k in order if k in self.own]

        def taken(ranked: list) -> list:
            return [ranked[i] for i in self.second.pick(ranked, lambda k: -keys[k][0])]  # type: ignore[union-attr]

        if not due:
            now = list(dict.fromkeys(taken(order) + taken(head)))
            self.taken = set(now)
            for k in now:
                self._serve(k)
        else:
            both = len(self.own) < len(self.items) or self.beside is not None
            left = sum(k not in self.first and k not in self.lost for k in self.own) if both else due
            if not left:
                now = taken(head)
            elif self.early:
                now = head[:most] if left <= most else []
            else:
                # while plans are out, the rows none of them can put out of the first ones
                now = head[: max(0, most - left)]
            if both and self.early and due <= most:
                now = list(dict.fromkeys(now + order[:most]))
        new: list = []
        for k in now:
            if k in self.started:
                continue
            item = self._second_of(self.item_of[k], self.first[k])
            if item is not None:
                self.started[k] = item
                new.append((self.again, item))
        return new or ([] if due else self._settled())

    def _serve(self, k) -> None:
        """Hold and keep the second plan of a row of one song, once it is back and the row is in the cut."""
        out = self.seconds.get(k)
        if self.task is not plan_and_score or k not in self.taken or out is None or out[1] is None:
            return
        if self.on_plan:
            self.on_plan(out)
        _index, leader_id, member_ids, song, _charts, opts = self.item_of[k][:6]
        if out[4][3]:
            _keep_plan(_plan_key(leader_id, member_ids, song, opts), out[4], out[1], opts, AGAIN)

    def _second_of(self, it, out) -> tuple | None:
        """The item of the second plan of the row planned from `it` to the answer `out`; None: it has none."""
        if self.task is not plan_and_score:
            opts = second_plan(it[3], float(out[1]), out[2])
            return None if opts is None else (*it[:3], opts, *it[4:])
        *team, song, charts, opts = it[:6]
        held = out[4]
        # a plan another planner made, on several charts, or that is a second one already
        if not _joint_plans(opts, song) or (charts is not None and len(charts) != 1) or len(held) > 3:
            return None
        opts = {**opts, "first": (float(out[1]), {"team": held[1][2]})}
        return (*team, song, charts, opts, None)

    def _screen_back(self, out) -> list:
        index, value, _state, reason, _held = out
        self.waiting -= 1
        if value is not None:
            self.values[index] = float(value)
        elif reason == UNFUNDED:
            self._lose(index, reason)
        else:
            self.unscreened.add(index)
        return self._screened()

    def _screened(self) -> list:
        """The plans of the teams the screen takes, once every screening plan there is to come is back."""
        if self.waiting or self.beside is not None:
            return []
        values = self.values
        if self.screened is not None:
            self.screened.update(values)
        ranked = sorted(values, key=lambda k: self.rank(k, values[k]))
        assert self.screen is not None
        chosen = set(self.unscreened)
        for rows in (ranked, [k for k in ranked if k in self.own]):
            chosen.update(rows[i] for i in self.screen.pick(rows, values.__getitem__))
        self.own &= chosen
        fresh = [it for it in self.items if it[0] in chosen]
        self.stage, self.pending = "plans", len(fresh)
        self.known = self.done + len(fresh)
        return [(self.task, it) for it in fresh]


def run_funnels(
    pool: RefinePool,
    funnels: Sequence[Funnel],
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    known: Callable[[Callable, Sequence[Any]], tuple | None] | None = None,
) -> None:
    """Run every funnel's tasks in ONE dispatch on `pool` (`_dispatch_tasks`): the tasks of
    several searches share the workers, each result going back to its own funnel. On a cancel
    this returns early, as `dispatch` does. `progress(done, total)` is told after each task that
    comes back: how many have, and how many are known so far (a task may bring others).
    `known(task, item)`: the answer the caller already holds for that task, or None: it goes back to
    the funnel as a worker's does, and nothing is sent. A funnel whose teams beside are not named yet
    (`Funnel.coming`) holds back no other one, nor its own plans. Where the plans are bought from tables, no
    more than `TABLES_AT_ONCE` run together."""
    funnels = list(funnels)
    tables = any(
        it[5].get("planner") == TABLES for f in funnels if f.task is plan_and_score for it in f.items
    )
    if len(funnels) > 1:
        # a plan made for a row that is not served in the end would take a worker from the other searches
        for funnel in funnels:
            funnel.early = False

    def unknown(which: int, pairs: Iterable) -> list:
        waiting, out = list(pairs), []
        while waiting:
            task, it = waiting.pop(0)
            answer = known(task, it) if known is not None else None
            if answer is not None:
                waiting += funnels[which].more(task, answer)
            else:
                out.append((task, ((which, it[0]), *it[1:])))
        return out

    def more(task, out) -> list:
        which, index = out[0]
        added = unknown(which, funnels[which].more(task, (index, *out[1:])))
        total[0] += len(added)
        return added

    def arrived(which: int) -> list:
        added = unknown(which, funnels[which].arrived())
        total[0] += len(added)
        return added

    pending = [pair for which, funnel in enumerate(funnels) for pair in unknown(which, funnel.start())]
    total = [len(pending)]
    arrivals = [
        (funnel.coming, partial_of(arrived, which))
        for which, funnel in enumerate(funnels)
        if funnel.coming is not None
    ]
    most = TABLES_AT_ONCE if tables else None
    try:
        for done, _pair in enumerate(
            _dispatch_tasks(pool, pending, cancel, more, arrivals=arrivals, most=most), 1
        ):
            if progress is not None:
                progress(done, max(total[0], done))
    finally:
        # one line for all of them: an account short of a material may have every plan refused
        refused = [
            (f.item_of[k][1], why) for f in funnels for k, why in sorted({**f.refused, **f.declined}.items())
        ]
        if refused:
            logging.getLogger(__name__).warning(
                "%d teams with a plan from tables that is not served, the first led by %s: %s",
                len(refused),
                *refused[0],
            )


def dispatch(
    pool: RefinePool,
    items: Iterable[Sequence[Any]],
    cancel: threading.Event | None = None,
    task: Callable[..., tuple] | None = None,
    *,
    settle: bool = False,
    more: Callable[[tuple], Iterable[Sequence[Any]]] | None = None,
) -> Iterator[tuple]:
    """`plan_and_score` over `items` in the engine's `RefinePool` `pool`, yielding each
    result as it completes. At most one task per worker process is in flight, the next
    submitted as one finishes, in `items` order -- the throughput of `imap_unordered`, but
    a set `cancel` (a threading.Event, polled every half second) stops it: no queued task
    is started, and the running ones stop before their next MILP (`pool.stop_through`;
    otherwise a cancelled search's plans keep running and the next search waits up to
    ~70 s behind them). On cancel this simply returns; the caller raises its
    own Cancelled. Each item gets the carried plan slot (None) when it lacks one, and
    this batch's generation.

    A pool of one worker (`pool._pool` None) plans here, one item after another, with the
    pool's own in-process helpers: the same `plan_and_score` on the same inputs, so the
    same numbers. A set `cancel` stops before the next item and before the next MILP.
    `task`: another task with the same contract (its items complete).
    `settle`: on a cancel or a failure, return only once no task of it is running in a worker,
    for a caller that holds memory for them until then. `more(result)`: further items of `task`
    a result brings, queued after those waiting."""
    task = task or plan_and_score
    if task is plan_and_score:
        items = [(*it[:6], it[6] if len(it) > 6 else None) for it in items]
    then = None if more is None else lambda _task, out: [(task, it) for it in more(out)]
    for _task, out in _dispatch_tasks(pool, [(task, it) for it in items], cancel, then, settle=settle):
        yield out


def _retire_workers(pool, workers) -> None:
    """End every worker process of `workers`, the pool's group, and return once all of them have
    exited: nothing sent to them runs any more. A shared pool (`SharedPool`) retires them as it
    does when it replaces them, and starts others for the next task; a pool of its own is ended
    for good, and `pool` plans in this process from then on."""
    shared = getattr(workers, "_shared", None)
    if shared is None:
        workers.terminate()
        workers.join()
        pool._pool = None
        return
    from hbuilder.solver.parallel_refine import WorkerDied, _Retiring  # noqa: PLC0415

    with shared._swap:
        with shared._lock:
            real, shared._real = shared._real, None
            out, shared._out = list(shared._out.values()), {}
            shared._draining = []
        shared._retire()
        if real is not None:
            unended = shared._retiring
            shared._retiring = _Retiring(real, counted=False)
            shared._retire()
            shared._retiring = shared._retiring or unended
    for reply in out:
        reply.settle(False, WorkerDied("the worker processes were replaced while this task was out"))
    import time  # noqa: PLC0415

    while True:
        with shared._swap:
            if shared._retire():
                return
        time.sleep(0.5)


def _dispatch_tasks(pool, pending, cancel=None, more=None, *, settle=False, arrivals=(), most=None):
    """`dispatch`'s engine over `(task, item)` pairs, yielding `(task, result)` as each
    completes. `more(task, result)` may return further pairs, queued after those waiting.

    The tasks sent are one batch (`pool.new_generation`), and a cancel stops that batch alone
    (`pool.stop_through`): the plans of another search on the same pool, begun before this one
    or after, run on. A caller that stops reading on a cancel leaves its batch stopped too.

    `arrivals`: `(future, call)`, `call()` giving further pairs once its future is done: waited for as the
    answers are, so neither the other tasks nor a cancel wait for one. An error in `call` or in `more` stops
    the batch and is raised.

    When the pool's worker processes are not there to take a task (`WorkersUnavailable`: a
    shared pool's that could not start), the tasks not accepted run here, one after another,
    as with a pool of one worker; those a worker accepted before are waited for and answer
    once. The pool reports it (`_warn`). `most`: how many tasks are out at once at most, with more workers too.

    With `settle`, a cancel or a failure returns once no task sent runs in a worker. While
    every worker process is there, that is once each has answered. Once one has ended, or the
    pool answers for one that did (`WorkerDied`), an answer no longer says a task has ended:
    the whole group of worker processes is retired (`_retire_workers`) before it returns."""
    import queue  # noqa: PLC0415

    pending = list(pending)
    arrivals = list(arrivals)
    workers = pool._pool
    if workers is None:
        yield from _serial_tasks(pool, pending, cancel, more, arrivals)
        return
    from hbuilder.solver.parallel_refine import WorkerDied, WorkersUnavailable, worker_pids  # noqa: PLC0415

    generation = pool.new_generation()
    done: queue.Queue = queue.Queue()
    in_flight = 0
    unavailable = False

    def refused(exc) -> None:
        line = (
            f"the search's worker processes are not available ({exc}); "
            "its boards are planned in a single process"
        )
        warn = getattr(pool, "_warn", None)
        # said once a search, however many times it dispatches
        if warn is not None and line not in getattr(pool, "warnings", ()):
            warn(line)

    def watched() -> frozenset[int]:
        """The processes the next tasks go to: a worker that dies takes its task's answer with it, and
        without watching them the wait has no end."""
        nonlocal unavailable
        start = getattr(workers, "start_workers", None)
        if start is not None:
            # a shared pool may have no processes: started before a task goes out, so that
            # the ones it goes to are the ones watched
            try:
                start()
            except WorkersUnavailable as exc:
                unavailable = True
                refused(exc)
        return worker_pids(workers)

    pids = watched()
    limit = max(1, int(getattr(workers, "_processes", 0) or len(pending) or 1))
    limit = limit if most is None else min(limit, most)

    def wait_running(died: bool = False) -> None:
        """With `settle`: until no task sent runs in a worker (`died`: a worker has ended)."""
        nonlocal in_flight
        if not settle:
            return
        while in_flight and not died:
            if worker_pids(workers) != pids:
                died = True
                break
            try:
                got = done.get(timeout=0.5)
            except queue.Empty:
                continue
            if isinstance(got, _Arrival):
                continue
            in_flight -= 1
            died = isinstance(got, WorkerDied)
        if died:
            _retire_workers(pool, workers)
            in_flight = 0

    def following(call, *args) -> list:
        """The pairs `call` gives; its error is the batch's."""
        try:
            return list(call(*args))
        except BaseException:
            pool.stop_through(generation)
            wait_running()
            raise

    for future, call in arrivals:
        future.add_done_callback(lambda _future, call=call: done.put(_Arrival(call)))
    while pending or in_flight or arrivals:
        while pending and in_flight < limit and not unavailable:
            task, it = pending.pop(0)
            # on the pool's own context (a shared pool's worker activates it first)
            submit = getattr(pool, "submit", None)
            try:
                if submit is not None:
                    submit(
                        task,
                        (*it, generation),
                        callback=lambda out, task=task: done.put((task, out)),
                        error_callback=done.put,
                    )
                else:
                    workers.apply_async(
                        task,
                        ((*it, generation),),
                        callback=lambda out, task=task: done.put((task, out)),
                        error_callback=done.put,
                    )
            except WorkersUnavailable as exc:
                pending.insert(0, (task, it))
                unavailable = True
                refused(exc)
                break
            in_flight += 1
        if not in_flight and (unavailable or not arrivals):
            break
        while True:
            if cancel is not None and cancel.is_set():
                pool.stop_through(generation)
                wait_running()
                return
            try:
                got = done.get(timeout=0.5)
                break
            except queue.Empty:
                # with no task out, a worker that ends takes no answer with it
                if in_flight and worker_pids(workers) != pids:
                    pool.stop_through(generation)
                    wait_running(died=True)
                    raise WorkerDied(
                        "a worker process ended while it planned boards for this search: run it again"
                    ) from None
                continue
        if isinstance(got, _Arrival):
            arrivals = [a for a in arrivals if a[1] is not got.call]
            pending += following(got.call)
            if not in_flight:
                pids = watched()
            continue
        in_flight -= 1
        if isinstance(got, BaseException):
            if isinstance(got, WorkerDied) or settle:
                # the pool answered for a worker that ended: the search's other plans stop too
                pool.stop_through(generation)
            wait_running(died=isinstance(got, WorkerDied))
            raise got
        task, out = got
        if more is not None:
            pending += following(more, task, out)
        try:
            yield task, out
        except GeneratorExit:
            # the caller reads no further: on a cancel, the plans still out are its own to stop
            if in_flight and cancel is not None and cancel.is_set():
                pool.stop_through(generation)
            raise
    if pending or arrivals:
        # what the workers did not take
        yield from _serial_tasks(pool, pending, cancel, more, arrivals)


class _Arrival(NamedTuple):
    """In the queue of `_dispatch_tasks`' answers: the future of this `call` (`arrivals`) is done."""

    call: Callable[[], Sequence]


def _serial_tasks(pool, pending, cancel=None, more=None, arrivals=()):
    """`_dispatch_tasks` in this process, one task after another, with the pool's own
    in-process helpers. A set `cancel` stops before the next task and before the next MILP."""
    arrivals = list(arrivals)
    stop = cancel.is_set if cancel is not None else None
    local = (pool.ctx, pool._by_id, pool._tree_for, pool._budget_for, stop)
    while pending or arrivals:
        if cancel is not None and cancel.is_set():
            return
        ready = next((a for a in arrivals if a[0].done()), None)
        if ready is not None:
            arrivals.remove(ready)
            pending += ready[1]()
            continue
        if not pending:
            wait([future for future, _call in arrivals], timeout=0.5, return_when=FIRST_COMPLETED)
            continue
        task, it = pending.pop(0)
        out = task(it, local)
        if more is not None:
            pending += more(task, out)
        yield task, out
