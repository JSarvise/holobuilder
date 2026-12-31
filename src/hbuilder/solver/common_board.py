"""One setup of the whole account for every chart a team is ranked on: the common board.

A per-chart evaluation (`RefineContext.board_per_chart`) develops the team's boards for each
singer context and deals every Connect card again for each chart's cast, so its mean is a mean
of charts played on different setups. A `CommonBoard` states ONE setup -- the team's boards'
nodes and the card in every socket, team and bench -- and `judge` scores it on every chart on
that one assembled board: the number a player who keeps that setup gets on those charts.

The setup reaches a chart only through what the scorer reads of a board (`BoardModel`): the
per-card stats, the skill effect up, the members' cooldowns and activation rates, which do not
depend on the chart, and the song bonus and the leader's singer-conditional terms, which depend
on the chart's cast and singer type only. So one assembly serves every chart, and charts that
share a cast and a singer type (`chart_contexts`) see the same board terms.

Nothing here is planned or dealt: a `CommonBoard` is taken as stated, the way an account's
boards are (`board_from_state` with `use_slots`), its bench boards' multipliers set by the cards
it names (`board_plan.bench_with_placements`).
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from hbuilder.domain.board import SONG_ALL_CAP_PERMIL, BoardModel
from hbuilder.domain.board_plan import ROOT_NODE, bench_with_placements
from hbuilder.domain.card import Card
from hbuilder.domain.skilltree import SkillTree
from hbuilder.domain.team import Team
from hbuilder.solver import objective as obj

# A chart's board context: its singers and its singer type (`SongChart.singer_type`)
ContextKey = tuple[frozenset[str], str]
# `((chr id, socket), card id)`
Placement = tuple[tuple[str, str], str]


def _chr(card: Card) -> str:
    return "chr-" + card.id.split("-")[1]


@dataclasses.dataclass(frozen=True)
class CommonBoard:
    """One stated setup: `nodes`, the team's boards' bought nodes (`chr -> nodes`); `deal`, the
    card in every filled socket of the team's boards AND the bench's, sorted, each card at most
    once; `bench`, the off-team boards' nodes as `bench_characters` rows (name-keyed, the
    multipliers in them are replaced by the deal's), None for the context's own bench;
    `bench_open`, each off-team board's unlocked sockets (`chr -> sockets`), None for the
    context's own (`ctx.bench_sockets`): a plan that resets bench boards states its own."""

    nodes: Mapping[str, frozenset[str]]
    deal: tuple[Placement, ...]
    bench: Mapping[str, Sequence[Mapping]] | None = None
    bench_open: Mapping[str, frozenset[str]] | None = None

    @classmethod
    def of(
        cls,
        nodes: Mapping[str, Sequence[str] | frozenset[str]],
        deal: Mapping[tuple[str, str], str],
        bench: Mapping[str, Sequence[Mapping]] | None = None,
        bench_open: Mapping[str, Sequence[str] | frozenset[str]] | None = None,
    ) -> CommonBoard:
        """A board from plain mappings; empty cards are dropped."""
        return cls(
            nodes={c: frozenset(v) for c, v in sorted(nodes.items())},
            deal=tuple(sorted((key, card) for key, card in deal.items() if card)),
            bench=bench,
            bench_open=None
            if bench_open is None
            else {c: frozenset(v) for c, v in sorted(bench_open.items())},
        )

    def slots(self) -> dict[str, dict[str, str]]:
        """`{chr: {socket: card}}` of every filled socket, team and bench."""
        out: dict[str, dict[str, str]] = {}
        for (chr_id, socket), card in self.deal:
            out.setdefault(chr_id, {})[socket] = card
        return out

    def team_state(self) -> dict[str, dict[str, Any]]:
        """The team's boards as a board state (`{chr: {"nodes", "slots"}}`), the shape
        `board_from_state` and a `.hbteam` take."""
        slots = self.slots()
        return {
            chr_id: {"nodes": sorted(nodes), "slots": dict(sorted(slots.get(chr_id, {}).items()))}
            for chr_id, nodes in self.nodes.items()
        }


@dataclasses.dataclass(frozen=True)
class Purchase:
    """What a setup is made from: the team boards' bought `nodes` (`chr -> nodes`), the off-team
    boards and their unlocked sockets (`CommonBoard`'s `bench` and `bench_open`, None for the
    context's own) and `keep`, the nodes a board may not lose (what an account holds: dropping one
    is a reset). The maxed basis buys every context's plan (`planned_union`); within the wallet it
    is one plan's purchase."""

    nodes: Mapping[str, frozenset[str]]
    bench: Mapping[str, Sequence[Mapping]] | None = None
    bench_open: Mapping[str, frozenset[str]] | None = None
    keep: Mapping[str, frozenset[str]] = dataclasses.field(default_factory=dict)


def stated_context(ctx: Any, board: CommonBoard) -> Any:
    """`ctx` (a `RefineContext`) with `board` stated: the team's boards are the board state
    (their sockets as they are, `board_state_slots`), every bench board's Connect multipliers
    are the deal's, nothing is dealt or refined, and several charts share ONE board
    (`board_per_chart` off, song-agnostic assembly: the charts' casts enter only the scorer)."""
    team_chrs = frozenset(board.nodes)
    bench = bench_with_placements(
        board.bench if board.bench is not None else (ctx.bench_characters or {}),
        ctx.name_by_chr or {},
        ctx.skilltree,
        ctx.connect_cards or {},
        board.slots(),
        team_chrs,
    )
    return dataclasses.replace(
        ctx,
        board_state=board.team_state(),
        board_state_slots=True,
        bench_characters=bench,
        socket_bench=False,
        joint_connect=False,
        refine_activation=False,
        board_per_chart=False,
        board_cast=None,
        plan_singer_bench=False,
    )


@dataclasses.dataclass
class SetupMemo:
    """What ONE team's setups have already cost, for a caller that solves many setups of that
    team over sets of the same charts (`solve_rating`: 93 solves give some 30 distinct boards).
    One team, one bench and one `keep` per memo: a board is told apart by its nodes and deal.

    `scores`: a board's exact figure on a chart (per kind of context and objective, alone or both);
    `screens`: its counts screen on each chart; `deals`: the deal solved for a set of nodes, context
    shares and objective, with each context's song bonus under it. Numbers only: no assembled board
    and no deal problem is kept (a worker's memory is what one team's memo holds at its most). `universe` (`{kind: a context with every
    chart the sets are drawn from}`): a board is then scored on all of them the first time it is
    asked for any, one assembly instead of one per set that holds it."""

    universe: dict = dataclasses.field(default_factory=dict)
    scores: dict = dataclasses.field(default_factory=dict)
    screens: dict = dataclasses.field(default_factory=dict)
    deals: dict = dataclasses.field(default_factory=dict)

    @staticmethod
    def board(board: CommonBoard) -> tuple:
        return tuple(sorted((c, tuple(sorted(v))) for c, v in board.nodes.items())), board.deal

    @staticmethod
    def kind(ctx: Any) -> tuple:
        """How `ctx` develops a stated board: per chart, or once for its cast."""
        return bool(ctx.board_per_chart), ctx.board_cast


def judge(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team_ids: tuple[str, Sequence[str]],
    board: CommonBoard,
    objective: obj.Objective | str,
    *,
    chart_indices: Sequence[int] | None = None,
    both: bool = False,
    memo: SetupMemo | None = None,
) -> list[Any]:
    """The team on `board` on each chart of `ctx` (or each one at `chart_indices`), in order: the
    figure of `objective` at the slot order best for it -- the expectation, or the Max (every
    ACTIVE fires), which is the expectation of the all-fire leaf (`parallel_refine.objective_leaf`).
    `both`: `(expectation, Max)`, both at that objective's order. ONE board assembled for every
    chart; a mean over them is `parallel_refine.chart_mean`. `memo`: a chart the board was already
    scored on is not scored again."""
    from hbuilder.solver.parallel_refine import BOTH_MAX, evaluate, objective_leaf  # noqa: PLC0415

    leader, members = team_ids
    objective = obj.parse(objective)
    flag: bool | str = (BOTH_MAX if objective.by_max else "both") if both else False

    def figures(source: Any, indices: Sequence[int]) -> list[Any]:
        # with `both` the evaluation fires every ACTIVE itself for the Max, on the plain leaf
        leaf = objective_leaf(source, obj.Objective.EXPECTED if both else objective)
        # the slot order the figures are read at, as the evaluation is asked it
        at_max = flag == BOTH_MAX or (not both and leaf.cfg.active_all_fire)
        obj.received(obj.ORDER, obj.Objective.MAX if at_max else obj.Objective.EXPECTED)
        return evaluate(
            stated_context(leaf, board),
            by_id,
            tree_for,
            budget_for,
            (leader, tuple(members), tuple(indices), False, flag),
            plan_cache=None,
            per_chart=True,
        )

    idx = list(range(len(ctx.charts))) if chart_indices is None else list(chart_indices)
    if memo is None:
        return figures(ctx, idx)
    held = memo.scores.setdefault((memo.kind(ctx), memo.board(board), objective, both), {})
    missing = [i for i in idx if id(ctx.charts[i]) not in held]
    if missing:
        # every chart the sets are drawn from at once (`SetupMemo.universe`)
        whole = memo.universe.get(memo.kind(ctx))
        source, ask = (ctx, missing) if whole is None else (whole, list(range(len(whole.charts))))
        for i, value in zip(ask, figures(source, ask)):
            held[id(source.charts[i])] = value
    return [held[id(ctx.charts[i])] for i in idx]


def assembled(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    board: CommonBoard,
) -> BoardModel:
    """The one `BoardModel` `judge` scores every chart on."""
    from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

    stated = stated_context(ctx, board)
    return develop_team(stated, team, tree_for, budget_for, None, sings=False).board  # type: ignore[return-value]


def problems(
    ctx: Any,
    team: Team,
    board: CommonBoard,
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
) -> list[str]:
    """What makes `board` not a setup the account can hold, as messages (empty: none):

    - a team board whose nodes do not form one component with the root, or cost more points
      than the character has;
    - a card that is not a Connect card of the account, or that sits in two sockets;
    - a socket that is not open: on a team board, the free root or a bought socket; on a bench
      board, the root, a socket its nodes buy or a socket the account's bench has unlocked
      (`ctx.bench_sockets`).

    Materials are the plan's (a plan within the wallet counts them once account-wide); a stated
    setup is checked for its shape only."""
    out: list[str] = []
    cards = {_chr(c): c for c in (team.leader, *team.members)}
    for chr_id, nodes in sorted(board.nodes.items()):
        card = cards.get(chr_id)
        tree = tree_for(card) if card is not None else None
        if card is None or tree is None:
            out.append(f"{chr_id}: not a board of the team")
            continue
        chosen = set(nodes) | {ROOT_NODE}
        stray = sorted(chosen - set(tree.reachable(chosen)))
        if stray:
            out.append(f"{chr_id}: nodes not connected to the root: {', '.join(stray)}")
        cost = tree.cost_of(chosen - {ROOT_NODE})
        if cost > budget_for(card):
            out.append(f"{chr_id}: {cost} points over the budget of {budget_for(card)}")
    connect = ctx.connect_cards or {}
    seen: dict[str, tuple[str, str]] = {}
    bench_nodes: dict[str, frozenset[str]] = {}
    names = ctx.name_by_chr or {}
    bench_rows = board.bench if board.bench is not None else (ctx.bench_characters or {})
    for chr_id, name in names.items():
        bench_nodes[chr_id] = frozenset(str(e.get("node")) for e in bench_rows.get(name, ()) if e.get("node"))
    unlocked = (
        dict(board.bench_open)
        if board.bench_open is not None
        else {c: frozenset(s for s in (v or {})) for c, v in (ctx.bench_sockets or {}).items()}
    )
    for (chr_id, socket), card_id in board.deal:
        if card_id not in connect:
            out.append(f"{chr_id} {socket}: {card_id} is not a Connect card of the account")
        if card_id in seen:
            other = seen[card_id]
            out.append(f"{card_id} in two sockets: {other[0]} {other[1]} and {chr_id} {socket}")
        seen[card_id] = (chr_id, socket)
        if socket == ROOT_NODE:
            continue
        if chr_id in board.nodes:
            if socket not in board.nodes[chr_id]:
                out.append(f"{chr_id} {socket}: a team socket that is not bought")
        elif socket not in bench_nodes.get(chr_id, frozenset()) and socket not in unlocked.get(
            chr_id, frozenset()
        ):
            out.append(f"{chr_id} {socket}: a bench socket that is not open")
    return out


def developed_board(
    ctx: Any,
    team: Team,
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    plan_cache: Any,
    chart: Any,
    *,
    several: bool = True,
    off_point: list | None = None,
    plans: dict | None = None,
    sings: Any = None,
) -> CommonBoard:
    """The setup a plain develop gives one chart, stated: the team's planned nodes and every
    socket's card of the board assembled for the chart -- the team's, and the bench's as the
    develop leaves them (dealt with `ctx.joint_connect`, else the account's own cards). `several`: planned as an evaluation of several charts plans it (the team's own
    singers of the chart as the plan's key, assembled for the chart's whole cast), else as a
    one-chart evaluation (the whole cast for both). `off_point` / `plans`: `_planned_board`'s,
    kept by the caller for one team. `sings`: the singer context to develop for instead (the ONE
    board an evaluation of several charts develops, `parallel_refine.shared_sings`), as
    `develop_team` develops it."""
    from hbuilder.domain.board_plan import SongCast  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import _planned_board  # noqa: PLC0415

    team_chrs = frozenset(_chr(c) for c in (team.leader, *team.members))
    cast = SongCast(frozenset(chart.singers or ()), chart.singer_type or "")
    key = SongCast(team_chrs & frozenset(chart.singers or ()), chart.singer_type or "") if several else cast
    placements: list = []
    if ctx.board_state is not None or sings is not None:
        # boards as they are, or a stated purchase (a plan within the wallet): `evaluate`'s
        # develop of that state, the sockets dealt for the plan's key as it deals them
        from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

        developed = develop_team(
            ctx,
            team,
            tree_for,
            budget_for,
            chart,
            plan_cache=plan_cache,
            sings=key if sings is None else sings,
        )
        plan = developed.plan
        placements = list(developed.sockets)
    else:
        plan, _board, assemble = _planned_board(
            ctx, team, tree_for, budget_for, plan_cache, key, off_point, cast, plans
        )
        assemble(plan, placements)
    return stated_plan(ctx, team, plan, placements)


def stated_plan(ctx: Any, team: Team, plan: Any, placements: Sequence[Any]) -> CommonBoard:
    """A team's plan (`TeamBoardPlan`) and the cards its assembly placed (`SocketPlacement`s), stated."""
    team_chrs = frozenset(_chr(c) for c in (team.leader, *team.members))
    # one board per holomem, the leader's plan first (`board_model_from_plan` assembles that one)
    nodes: dict[str, frozenset[str]] = {}
    for card in (team.leader, *team.members):
        bp = plan.per_character.get(card.id)
        if bp is not None and _chr(card) not in nodes:
            nodes[_chr(card)] = frozenset(bp.selected)
    deal = {(p.chr, p.socket): p.card for p in placements if p.card}
    if not ctx.socket_bench:
        # every other bench socket keeps the card the account holds there, unless the develop
        # moved that card (`row_detail._bench_slots`); with `socket_bench` the develop dealt
        # every unlocked bench socket, so one it left out holds nothing
        used = set(deal.values())
        for chr_id, held in sorted((ctx.bench_sockets or {}).items()):
            if chr_id in team_chrs:
                continue
            for socket, card in sorted((held or {}).items()):
                if card and (chr_id, socket) not in deal and card not in used:
                    deal[(chr_id, socket)] = card
                    used.add(card)
    return CommonBoard.of(nodes, deal)


def union_nodes(boards: Sequence[CommonBoard]) -> dict[str, frozenset[str]]:
    """Every team board's nodes bought by any of `boards`."""
    out: dict[str, set[str]] = {}
    for board in boards:
        for chr_id, nodes in board.nodes.items():
            out.setdefault(chr_id, set()).update(nodes)
    return {c: frozenset(v) for c, v in sorted(out.items())}


def chart_contexts(charts: Sequence[Any]) -> dict[ContextKey, tuple[int, ...]]:
    """`{(singers, singer type): indices of the charts}`: the charts that see the same board terms
    from any one setup, in first-chart order."""
    out: dict[ContextKey, list[int]] = {}
    for i, chart in enumerate(charts):
        out.setdefault((frozenset(chart.singers or ()), chart.singer_type or ""), []).append(i)
    return {k: tuple(v) for k, v in out.items()}


def context_song_bonus(board: BoardModel, key: ContextKey) -> float:
    """The song bonus `Y` (a rate) every chart of the context `key` scores on `board`."""
    singers, scope = key
    if not singers:
        return board.score_bonus_rate()
    return board.song_score_bonus_for(singers, scope=scope)


def context_shares(
    charts: Sequence[Any],
    scores: Sequence[float],
    board: BoardModel | Mapping[ContextKey, float],
    weights: Sequence[float] | None = None,
) -> dict[ContextKey, float]:
    """`{context: share}`, summing to 1: each context's part of the mean once its song bonus is
    taken out, `G_k = sum over its charts of w_c * score_c / (1 + Y_k)`, over the sum of them.

    Every note of a chart is scaled by `(1 + Y)` inside its own ceiling, so the mean over the
    charts of one setup is `sum_k (1 + Y_k) * G_k` up to less than one point per note: a context's
    share is what a unit of its song bonus is worth, relative to the others, the weight its
    yellows carry in a deal made for every chart. `board`: the assembled board, or each context's
    song bonus (a rate) already known (`deal_song_bonus`)."""
    w = list(weights) if weights is not None else [1.0] * len(charts)
    if len(scores) != len(charts) or len(w) != len(charts):
        raise ValueError("one score and one weight per chart")
    g: dict[ContextKey, float] = {}
    for key, idx in chart_contexts(charts).items():
        known = board.get(key) if isinstance(board, Mapping) else None
        y = known if known is not None else context_song_bonus(board, key)  # type: ignore[arg-type]
        y = min(y, SONG_ALL_CAP_PERMIL / 1000.0)
        g[key] = sum(w[i] * scores[i] for i in idx) / (1.0 + y)
    total = sum(g.values())
    if total <= 0:
        return {k: 0.0 for k in g}
    return {k: v / total for k, v in g.items()}


def team_point(ctx: Any, team: Team) -> tuple[float, float, float]:
    """`(overall power, score bonus permil, bare ACTIVE pool)` of the team with no board: the
    point every one of its boards is valued at (`parallel_refine._planned_board`'s)."""
    from hbuilder.domain.scoring import deck_screen_unit_score, score_with_breakdown  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import _board_off  # noqa: PLC0415

    bd = score_with_breakdown(team, _board_off(ctx.cfg))
    ds = deck_screen_unit_score(bd)
    return ds.overall_power, ds.score_bonus_permil, bd.active_pool / (1.0 + bd.combined_support_rate)


def deal_problem_for(
    ctx: Any,
    team: Team,
    nodes: Mapping[str, frozenset[str]],
    shares: Mapping[ContextKey, float],
    bench: Mapping[str, Sequence[Mapping]] | None = None,
    bench_open: Mapping[str, frozenset[str]] | None = None,
    incumbent: Mapping[tuple[str, str], str] | None = None,
) -> Any:
    """`common_deal.deal_problem` of `team` with `nodes` over the contexts of `shares`, on
    `ctx`'s bench (or `bench`), its unlocked sockets and its Connect cards; a tie keeps the card
    the bench holds, or `incumbent`'s."""
    from hbuilder.domain.board_plan import UNIT_SCORE_K, _incumbent_of  # noqa: PLC0415
    from hbuilder.domain.common_deal import DealContext, deal_problem  # noqa: PLC0415

    rows = bench if bench is not None else (ctx.bench_characters or {})
    names = ctx.name_by_chr or {}
    bench_nodes = {
        chr_id: frozenset(str(e.get("node")) for e in rows.get(name, ()) if e.get("node"))
        for chr_id, name in names.items()
        if name in rows
    }
    if bench_open is None:
        bench_open = {c: frozenset(v or {}) for c, v in (ctx.bench_sockets or {}).items()}
    power, bonus, pool = team_point(ctx, team)
    return deal_problem(
        team.leader,
        team.members,
        nodes,
        bench_nodes,
        bench_open,
        ctx.connect_cards or {},
        [DealContext(singers=k[0], scope=k[1], share=s) for k, s in shares.items()],
        skilltree=ctx.skilltree,
        node_effect_ids=ctx.node_effect_ids,
        overall_power=power,
        bonus_permil=bonus,
        k_constant=UNIT_SCORE_K,
        active_pool_rate=pool,
        all_fire=bool(ctx.cfg.active_all_fire),
        incumbent=_incumbent_of(ctx.bench_sockets) if incumbent is None else incumbent,
    )


def deal_song_bonus(problem: Any, lifts: Sequence[float]) -> dict[ContextKey, float]:
    """Each context's song bonus (a rate) under a deal of `problem` (`common_deal.DealProblem`)
    whose cards lift the contexts' yellows by `lifts` permil: the bought yellows it pays plus the
    lift, capped. The scorer's sum (`BoardModel.song_score_bonus_for`), without assembling."""
    out: dict[ContextKey, float] = {}
    for k, ctx in enumerate(problem.contexts):
        bought = sum(p for (c, scope), p in problem.base.items() if ctx.pays(c, scope))
        out[(ctx.singers, ctx.scope)] = min(SONG_ALL_CAP_PERMIL, bought + lifts[k]) / 1000.0
    return out


def planned_union(
    ctx: Any,
    team: Team,
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    plan_cache: Any,
) -> dict[str, frozenset[str]]:
    """The nodes of ONE board per team holomem that serves every singer context of `ctx.charts`:
    one plan per distinct context of the team (its own singers of a chart and the chart's singer
    type, the key a per-chart evaluation plans with), from the plan cache, nothing assembled. A
    chart's whole cast changes only how a board is assembled (its Connect deal), never its plan.

    The plans are joined context by context, the context with the most charts first, and a
    board takes a context's plan only while the joined nodes still cost no more than its points:
    on the maxed basis every board takes all of them (the union of a board's plans fits its 361
    points with 26 to spare at the least), on an account whose plans spend every point a board
    keeps its commonest context's plan and what fits beside it. Two root-connected sets join into
    a root-connected one. `ctx` is the objective's leaf: on the Max's
    they are the Max's plans, whichever the cache handed in holds."""
    from hbuilder.domain.board_plan import SongCast, cached_team_plan  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import made_for_max  # noqa: PLC0415

    plan_cache = plan_cache.valued(made_for_max(ctx))
    team_chrs = frozenset(_chr(c) for c in (team.leader, *team.members))
    charts_of: dict[Any, int] = {}
    for c in ctx.charts:
        key = SongCast(team_chrs & frozenset(c.singers or ()), c.singer_type or "")
        charts_of[key] = charts_of.get(key, 0) + 1
    cards = {_chr(c): c for c in (*team.members, team.leader)}  # the leader's card wins its holomem
    out: dict[str, set[str]] = {}
    for key in sorted(charts_of, key=lambda k: (-charts_of[k], sorted(k), k.scope)):
        plan = cached_team_plan(
            team.leader,
            team.members,
            cache=plan_cache,
            tree_for=tree_for,
            budget_for=budget_for,
            node_effect_ids=ctx.node_effect_ids,
            skilltree=ctx.skilltree,
            sings=key,
        )
        seen: set[str] = set()
        for card in (team.leader, *team.members):
            bp = plan.per_character.get(card.id)
            chr_id = _chr(card)
            if bp is None or chr_id in seen:
                continue
            seen.add(chr_id)
            joined = out.get(chr_id, set()) | set(bp.selected)
            tree = tree_for(cards[chr_id])
            if chr_id not in out or (
                tree is not None and tree.cost_of(joined - {ROOT_NODE}) <= budget_for(cards[chr_id])
            ):
                out[chr_id] = joined
    return {c: frozenset(v) for c, v in sorted(out.items())}


class SolvedDeal(NamedTuple):
    """One deal of a set of nodes on one set of context shares (`common_deal.solve`): the cards,
    their capped linear value, the bound on it and each context's song bonus under them."""

    deal: Mapping[tuple[str, str], str]
    worth: float
    bound: float
    song_bonus: Mapping[ContextKey, float]


def solve_deal(
    ctx: Any,
    team: Team,
    purchase: Purchase,
    shares: Mapping[ContextKey, float],
    rounds: int | None = None,
    incumbent: Mapping[tuple[str, str], str] | None = None,
) -> SolvedDeal:
    """The deal of `purchase` for the contexts of `shares` (a tie keeps `incumbent`'s card). The problem itself (its tables of every
    socket and card group) is not kept."""
    from hbuilder.domain.common_deal import DEAL_ROUNDS, solve  # noqa: PLC0415

    problem = deal_problem_for(
        ctx, team, purchase.nodes, shares, purchase.bench, purchase.bench_open, incumbent
    )
    result = solve(problem, DEAL_ROUNDS if rounds is None else rounds)
    return SolvedDeal(result.deal, result.worth, result.bound, deal_song_bonus(problem, result.lifts))


def chart_shares(charts: Sequence[Any], weights: Sequence[float] | None = None) -> dict[ContextKey, float]:
    """`{context: its part of the charts}` (of their `weights`, when they have any): the shares a
    deal starts from before any exact score."""
    if weights is None:
        return {k: len(idx) / len(charts) for k, idx in chart_contexts(charts).items()}
    return {k: sum(weights[i] for i in idx) for k, idx in chart_contexts(charts).items()}


def on_charts(ctx: Any, positions: Sequence[int]) -> Any:
    """`ctx` on the charts at `positions`, its draw (`RefineContext.chart_draw`) with them."""
    draw = ctx.chart_draw
    if draw is not None:
        draw = (draw[0], tuple(draw[1][i] for i in positions))
    return dataclasses.replace(ctx, charts=tuple(ctx.charts[i] for i in positions), chart_draw=draw)


@dataclasses.dataclass(frozen=True)
class CommonDeal:
    """`common_deal`'s answer: the board, its exact mean (`judge`), each chart's score, the deal's
    capped linear value and the bound on it (`common_deal.DealResult`), and every round tried as
    `(exact mean, linear worth, bound)`."""

    board: CommonBoard
    mean: float
    scores: tuple[float, ...]
    worth: float
    bound: float
    tried: tuple[tuple[float, float, float], ...]


def common_deal(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    purchase: Purchase,
    objective: obj.Objective | str,
    *,
    start: CommonBoard | None = None,
    first_deal: SolvedDeal | None = None,
    passes: int = 2,
    rounds: int | None = None,
    memo: SetupMemo | None = None,
    score_board: Callable[[CommonBoard], Sequence[float]] | None = None,
) -> CommonDeal:
    """ONE Connect deal for `purchase` on every chart of `ctx`, team and bench, for `objective`.
    The mean it is made for is the context's: one chart one vote, or its draw's weights
    (`RefineContext.chart_draw`).

    The contexts' shares come from the charts' exact scores on a board: `start`'s (a stated
    setup, e.g. a context's own develop on these nodes) or, without one, the charts' weights
    alone. Each pass solves the deal on those shares (`common_deal.solve`), scores it exactly on
    every chart (`judge`) and takes the shares again from those scores; the deal served is the best
    exact mean among `start` and the passes'. `first_deal`: the first pass already solved, for
    this purchase on the charts' weights (`quick_common`'s; not with a `start`). `memo`: a deal
    already solved for these nodes and shares, and a board already scored on a chart, are taken
    from it."""
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights, objective_leaf  # noqa: PLC0415

    objective = obj.received(obj.CONNECT, objective)
    # what a card is worth to the deal is the objective's, as each board's score is (`judge`)
    dealt_on = objective_leaf(ctx, objective)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    charts, weights = ctx.charts, draw_weights(ctx)
    nodes, bench, bench_open = purchase.nodes, purchase.bench, purchase.bench_open
    tried: list[tuple[float, float, float]] = []
    best: CommonDeal | None = None
    judged: dict[tuple, tuple[float, ...]] = {}

    def scored(board: CommonBoard) -> tuple[float, ...]:
        if score_board is not None:
            return tuple(score_board(board))
        return tuple(judge(ctx, by_id, tree_for, budget_for, ids, board, objective, memo=memo))

    def mean_of(scores: Sequence[float]) -> float:
        return sum(scores) / len(scores) if weights is None else chart_mean(scores, weights)

    if start is not None:
        scores = scored(start)
        model = assembled(ctx, by_id, tree_for, budget_for, team, start)
        shares = context_shares(charts, scores, model, weights)
        best = CommonDeal(start, mean_of(scores), scores, math.nan, math.nan, ())
    else:
        shares = chart_shares(charts, weights)
    nodes_key = tuple(sorted((c, tuple(sorted(v))) for c, v in nodes.items()))
    for k in range(max(1, passes)):
        asked = (
            nodes_key,
            tuple(sorted((tuple(sorted(key[0])), key[1], v) for key, v in shares.items())),
            rounds,
            objective.by_max,
        )
        solved = memo.deals.get(asked) if memo is not None else None
        if solved is None and k == 0 and start is None:
            solved = first_deal
        if solved is None:
            solved = solve_deal(dealt_on, team, purchase, shares, rounds)
            if memo is not None:
                memo.deals[asked] = solved
        board = CommonBoard.of(nodes, solved.deal, bench, bench_open)
        # a pass that deals the cards as one already judged scores what that one scored
        known = judged.get(board.deal)
        scores = known if known is not None else scored(board)
        judged[board.deal] = scores
        mean = mean_of(scores)
        tried.append((mean, solved.worth, solved.bound))
        if best is None or mean > best.mean:
            best = CommonDeal(board, mean, scores, solved.worth, solved.bound, ())
        shares = context_shares(charts, scores, solved.song_bonus, weights)
    assert best is not None
    return dataclasses.replace(best, tried=tuple(tried))


@dataclasses.dataclass(frozen=True)
class CommonCounts:
    """`common_counts`' answer: the board at the counts served, its exact mean, the members'
    counts (`(card id, count)`, the plain board's when none scored higher), the screen's top
    combinations as `(estimated weighted sum over the screened charts, counts)` and each one
    verified as `(counts, exact mean)`."""

    board: CommonBoard
    mean: float
    counts: tuple[tuple[str, int], ...]
    screened: tuple[tuple[float, tuple[int, ...]], ...]
    verified: tuple[tuple[tuple[int, ...], float], ...]


def common_counts(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    board: CommonBoard,
    objective: obj.Objective | str,
    *,
    screen_charts: Sequence[int] | None = None,
    verify: int = 3,
    plain_mean: float | None = None,
    keep: Mapping[str, frozenset[str]] | None = None,
    memo: SetupMemo | None = None,
    score_board: Callable[[CommonBoard], Sequence[float]] | None = None,
) -> CommonCounts:
    """The members' activation-frequency node counts kept on EVERY chart, for `board`.

    Every combination of the counts the members' boards reach by dropping frequency nodes
    (`board_refine.cooldown_count_axes`, as `ChartCounts` takes them) is estimated on each chart
    of `screen_charts` (all of them by default) from the one assembled board
    (`song.score_song_and_screen`) and the estimates summed; the best `verify` combinations are
    then scored exactly on every chart with their own boards (`judge`). The counts served are
    the best exact mean, the plain board's included, so never below it. No socket reaches a
    frequency node, so the deal stays as it is: the boards differ only in those nodes.

    `keep` (`chr -> nodes`): nodes a board may not lose, e.g. those an account already holds
    (dropping one is a reset, 1,000 Hologold a node): only the counts that keep them are tried.
    The exact means (`plain_mean`'s too) are `judge`'s for `objective`; the screen that picks the
    combinations to verify estimates it too, on the objective's leaf (`parallel_refine.objective_leaf`)
    whichever one `ctx` is. `memo`: the board's screen on a chart and a board's score on a chart, once
    each."""
    import itertools  # noqa: PLC0415

    from hbuilder.domain.board_optimizer import BoardPlan  # noqa: PLC0415
    from hbuilder.domain.board_plan import TeamBoardPlan  # noqa: PLC0415
    from hbuilder.domain.board_refine import cooldown_count_axes  # noqa: PLC0415
    from hbuilder.domain.song import overall_power_for, score_song_and_screen  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import (  # noqa: PLC0415
        _cooldown_nodes,
        chart_mean,
        draw_weights,
        objective_leaf,
    )

    objective = obj.received(obj.REFINE, objective)
    ctx = objective_leaf(ctx, objective)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    cards = {c.id: c for c in (team.leader, *team.members)}
    per: dict[str, BoardPlan] = {}
    for card in (team.leader, *team.members):
        nodes = board.nodes.get(_chr(card))
        tree = tree_for(card)
        if nodes is None or tree is None or card.id in per:
            continue
        per[card.id] = BoardPlan(
            selected=frozenset(nodes), spent=tree.cost_of(set(nodes) - {ROOT_NODE}), value=0.0
        )
    plan = TeamBoardPlan(total_gain=0.0, per_character=per)
    axes = cooldown_count_axes(
        plan,
        cards,
        tree_for=tree_for,
        budget_for=budget_for,
        cooldown_nodes=_cooldown_nodes(ctx.skilltree),
        member_ids=frozenset(m.id for m in team.members),
        drops_only=True,
    )

    def mean_of(stated: CommonBoard) -> float:
        figures = (
            score_board(stated)
            if score_board is not None
            else judge(ctx, by_id, tree_for, budget_for, ids, stated, objective, memo=memo)
        )
        return chart_mean(figures, draw_weights(ctx))

    mean0 = plain_mean if plain_mean is not None else mean_of(board)
    start = tuple(
        next(k for k, (count, _sel) in enumerate(states) if count == here) for _cid, states, here in axes
    )
    if not axes:
        return CommonCounts(board, mean0, (), (), ())
    holomems = [cards[card_id].member for card_id, _states, _here in axes]

    def allowed(card_id: str, states: Sequence[tuple[int, frozenset[str]]], top: int) -> list[int]:
        held = (keep or {}).get(_chr(cards[card_id]), frozenset()) & board.nodes.get(
            _chr(cards[card_id]), frozenset()
        )
        return [k for k in range(top + 1) if held <= states[k][1]]

    combos = tuple(
        itertools.product(*(allowed(card_id, states, k) for (card_id, states, _here), k in zip(axes, start)))
    )
    chosen = range(len(ctx.charts)) if screen_charts is None else screen_charts
    asked, weights = [ctx.charts[i] for i in chosen], draw_weights(ctx, chosen)
    # each chart's screen of this board: `memo`'s when it holds them all (the board is then not
    # assembled at all), else made here
    screens: dict[int, Sequence[float]] = (
        memo.screens.setdefault((memo.board(board), objective.by_max), {}) if memo is not None else {}
    )
    if any(id(chart) not in screens for chart in asked):
        model = assembled(ctx, by_id, tree_for, budget_for, team, board)
        own = [model.uptime_for(h)[1] for h in holomems]
        unit = [o / here for o, (_cid, _states, here) in zip(own, axes)]
        variants = [
            {
                h: (o if k == k0 else u * states[k][0])
                for h, o, u, (_cid, states, _here), k, k0 in zip(holomems, own, unit, axes, combo, start)
            }
            for combo in combos
        ]
        cfg = dataclasses.replace(ctx.cfg, board=model)
        power = (
            overall_power_for(tuple(team.members), team.leader, cfg) if cfg.song_absolute_deck_power else None
        )
        setup: dict = {}
        # with a memo, every chart its sets are drawn from at once: the model is built once a
        # board and not kept
        whole = memo.universe.get(memo.kind(ctx)) if memo is not None else None
        for chart in asked if whole is None else whole.charts:
            if id(chart) not in screens:
                _score, screens[id(chart)] = score_song_and_screen(
                    team.members, team.leader, chart, cfg, variants, deck_power=power, team_setup=setup
                )
    totals = [0.0] * len(combos)
    for k, chart in enumerate(asked):
        for c, v in enumerate(screens[id(chart)]):
            totals[c] += v if weights is None else v * weights[k]
    order = sorted(range(len(combos)), key=lambda c: (-totals[c], c))
    screened = tuple((totals[c], combos[c]) for c in order[: max(verify, 1) * 4])
    best = (mean0, start, board)
    verified: list[tuple[tuple[int, ...], float]] = []
    for c in order[:verify]:
        combo = combos[c]
        if combo == start:
            verified.append((combo, mean0))
            continue
        at: dict[str, frozenset[str]] = dict(board.nodes)
        for (card_id, states, _here), k in zip(axes, combo):
            at[_chr(cards[card_id])] = frozenset(states[k][1])
        trial = dataclasses.replace(board, nodes=dict(sorted(at.items())))
        mean = mean_of(trial)
        verified.append((combo, mean))
        if mean > best[0]:
            best = (mean, combo, trial)
    counts = tuple((card_id, states[k][0]) for (card_id, states, _here), k in zip(axes, best[1]))
    return CommonCounts(best[2], best[0], counts, screened, tuple(verified))


@dataclasses.dataclass(frozen=True)
class CommonSetup:
    """`solve_setup`'s answer: the board, its exact mean over `ctx.charts`, the members' counts, the
    deal before the counts were chosen (its board, mean and each chart's score) and the seconds
    each stage took (`deal`, `counts`)."""

    board: CommonBoard
    mean: float
    counts: tuple[tuple[str, int], ...]
    dealt: CommonDeal
    seconds: Mapping[str, float]


def solve_setup(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    purchase: Purchase,
    objective: obj.Objective | str,
    *,
    first_deal: SolvedDeal | None = None,
    start: CommonBoard | None = None,
    screen_charts: Sequence[int] | None = None,
    passes: int = 2,
    verify: int = 2,
    rounds: int | None = None,
    memo: SetupMemo | None = None,
    score_board: Callable[[CommonBoard], Sequence[float]] | None = None,
) -> CommonSetup:
    """ONE setup of the account for `team` on every chart of `ctx`, made of `purchase` for
    `objective`: one Connect deal for its nodes (`common_deal`, from `start` or `first_deal`), then
    the members' frequency counts (`common_counts`, screened on `screen_charts`, all by default; the
    best `verify` of the screen verified: 2 gave what 3 gives on 20 of the top 20 maxed rows, 1 lost
    up to 0.03 % on one), never dropping a node of `purchase.keep`. The default scorer is `judge`.
    `rounds`: the deal's (`common_deal.solve`), its own number by default.
    `memo`: the team's `SetupMemo`, for a caller that solves many sets of the same charts.
    `score_board`: each song's score under the caller's play conditions, in draw order. Its
    weighted mean chooses both the deal and the counts when the songs share a slot order."""
    import time  # noqa: PLC0415

    t0 = time.perf_counter()
    dealt = common_deal(
        ctx,
        by_id,
        tree_for,
        budget_for,
        team,
        purchase,
        objective,
        start=start,
        first_deal=first_deal,
        passes=passes,
        rounds=rounds,
        memo=memo,
        score_board=score_board,
    )
    t1 = time.perf_counter()
    counted = common_counts(
        ctx,
        by_id,
        tree_for,
        budget_for,
        team,
        dealt.board,
        objective,
        screen_charts=screen_charts,
        verify=verify,
        plain_mean=dealt.mean,
        keep=purchase.keep,
        memo=memo,
        score_board=score_board,
    )
    t2 = time.perf_counter()
    return CommonSetup(
        board=counted.board,
        mean=counted.mean,
        counts=counted.counts,
        dealt=dealt,
        seconds={"deal": t1 - t0, "counts": t2 - t1},
    )


@dataclasses.dataclass(frozen=True)
class SongSetup:
    """One song's own setup (`song_setups`): the chart's `(expectation, Max)` on it, the members'
    counts, and the board when it was asked for."""

    figures: tuple[float, float]
    counts: tuple[tuple[str, int], ...] = ()
    board: CommonBoard | None = None


def song_setups(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    common: CommonBoard,
    objective: obj.Objective | str,
    plan_cache: Any,
    *,
    moves: str,
    common_figures: Sequence[tuple[float, float]] | None = None,
    chart_indices: Sequence[int] | None = None,
    boards: bool = False,
) -> list[SongSetup | None]:
    """The setup each chart of `ctx` (or each one at `chart_indices`) is worth more on than `common`, by
    the objective: None where `common` is already the best, so a chart is never below it.

    `moves` is what may change from a song to the next. "cards": the ones in the sockets, over `common`'s
    own nodes, team and bench, one deal for each singer context. "nodes": the team's boards, the ones
    planned for the chart's singers, dealt for its cast with the bench, and the members' frequency counts
    that chart's (`_planned_songs`). "either": the better of the two. A song's setup depends on the song,
    the team and `common` alone: the one a list is served on is the one its detail works out again.
    `common_figures`: `judge`'s pairs of `common` on the charts asked, when the caller has them.
    `boards`: each setup's `CommonBoard` too."""
    from hbuilder.solver.parallel_refine import objective_leaf  # noqa: PLC0415

    objective = obj.received(obj.CONNECT, objective)
    by_max = int(objective.by_max)
    ctx = objective_leaf(ctx, objective)
    side = (by_id, tree_for, budget_for)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    asked = list(range(len(ctx.charts))) if chart_indices is None else list(chart_indices)
    if common_figures is None:
        common_figures = judge(ctx, *side, ids, common, objective, chart_indices=asked, both=True)
    # solved in one order whoever asks (a list names its members in the pool's, a detail in the
    # slots'), read in the caller's
    solved = dataclasses.replace(team, members=tuple(sorted(team.members, key=lambda c: c.id)))
    out: list[SongSetup | None] = [None] * len(asked)
    contexts = chart_contexts([ctx.charts[i] for i in asked]) if moves != "nodes" else {}
    for key, positions in contexts.items():
        sub = on_charts(ctx, [asked[p] for p in positions])
        purchase = Purchase(common.nodes, common.bench, common.bench_open)
        # a tie leaves the card where the common setup has it: a card moves where the song gains
        dealt = solve_deal(sub, solved, purchase, {key: 1.0}, incumbent=dict(common.deal))
        board = CommonBoard.of(common.nodes, dealt.deal, common.bench, common.bench_open)
        if board.deal == common.deal:
            continue
        for p, figures in zip(positions, judge(sub, *side, ids, board, objective, both=True)):
            if figures[by_max] > common_figures[p][by_max]:
                out[p] = SongSetup(figures, board=board if boards else None)
    if moves != "cards":
        best = [pair if own is None else own.figures for pair, own in zip(common_figures, out)]
        floor = [pair[by_max] for pair in best]
        planned = _planned_songs(ctx, tree_for, budget_for, team, plan_cache, asked, floor, boards)
        out = [own or dealt for own, dealt in zip(planned, out)]
    return out


def _planned_songs(
    ctx: Any,
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    plan_cache: Any,
    asked: Sequence[int],
    floor: Sequence[float],
    boards: bool,
) -> list[SongSetup | None]:
    """`song_setups` where the nodes change too, on `ctx`, the leaf of the objective: each singer
    context's plan dealt for its cast, the bench's cards with the team's, and on each chart the counts
    chosen for it (`parallel_refine.ChartCounts`: every combination estimated, the best verified on its
    own board). The boards are assembled with their cards named, so that a stated one is the same."""
    from hbuilder.domain.board_plan import SongCast  # noqa: PLC0415
    from hbuilder.domain.song import overall_power_for, score_song_detailed  # noqa: PLC0415
    from hbuilder.domain.song_rank import score_team_at_order, score_team_ceiling  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import (  # noqa: PLC0415
        ChartCounts,
        _plan_values_or_none,
        _planned_board,
        player_level,
    )

    if ctx.bench_sockets:
        ctx = dataclasses.replace(ctx, joint_connect=True)
    in_order = dataclasses.replace(team, members=tuple(sorted(team.members, key=lambda c: c.id)))
    chrs = frozenset(_chr(c) for c in (team.leader, *team.members))
    by_max = bool(ctx.cfg.active_all_fire)
    off_point: list = []
    plans: dict = {}
    setups: dict = {}
    shared: dict = {"axes_memo": {}, "respend_memo": {}, "variants_memo": {}, "team_setup": setups}
    out: list[SongSetup | None] = [None] * len(asked)
    for (singers, scope), positions in chart_contexts([ctx.charts[i] for i in asked]).items():
        powers: dict = {}  # this context's boards, freed with it

        def power_of(cfg: Any, powers: dict = powers) -> Any:
            if not cfg.song_absolute_deck_power:
                return None
            held = powers.get(id(cfg.board))
            if held is None or held[0] is not cfg.board:
                held = (cfg.board, overall_power_for(tuple(in_order.members), in_order.leader, cfg))
                powers[id(cfg.board)] = held
            return held[1]

        plan, _unnamed, assemble = _planned_board(
            ctx,
            in_order,
            tree_for,
            budget_for,
            plan_cache,
            SongCast(chrs & singers, scope),
            off_point,
            SongCast(singers, scope),
            plans,
        )

        def named(p: Any, assemble: Callable = assemble) -> Any:
            return assemble(p, [])

        plain = dataclasses.replace(ctx.cfg, board=named(plan))
        chooser = ChartCounts(
            in_order,
            plain,
            plan,
            named,
            tree_for=tree_for,
            budget_for=budget_for,
            skilltree=ctx.skilltree,
            power_of=power_of,
            values_for=_plan_values_or_none(ctx, in_order, plan, plan_cache),
            player_level=player_level(ctx.cfg),
            **shared,
        )
        for p in positions:
            chart = ctx.charts[asked[p]]
            choice = chooser.choose(chart)
            if not choice.served > floor[p]:
                continue
            cfg, served = plain, plan
            counts: tuple[tuple[str, int], ...] = ()
            if choice.counts is not None:
                cfg = chooser.config_at(choice.counts, choice.respent)
                assert cfg is not None  # the board its score was read on
                served = chooser.plan_at(choice.counts, choice.respent)
                counts = tuple(
                    (cid, states[k][0]) for (cid, states, _here), k in zip(chooser.axes, choice.counts)
                )
            # both figures at the slot order best for the objective, the members in the caller's order
            best = score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power_of(cfg))[0]
            order, power = best.member_order, power_of(cfg)
            if by_max:
                fires = dataclasses.replace(cfg, active_all_fire=False)
                expected = score_team_at_order(team, chart, fires, order, deck_power=power)
                figures = (expected, best.total_score)
            else:
                figures = (
                    best.total_score,
                    score_team_ceiling(team, chart, cfg, order, deck_power=power),
                )
            board = None
            if boards:
                placements: list = []
                assemble(served, placements)
                board = stated_plan(ctx, team, served, placements)
            out[p] = SongSetup(figures, counts, board)
        setups.clear()  # each context's boards are its own
    return out


def quick_common(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    plan_cache: Any,
    sample: Sequence[int],
    objective: obj.Objective | str,
) -> tuple[float, SolvedDeal]:
    """`(a quick estimate of the mean `solve_setup` gives `team` on its planned union, its first
    deal)`, to order candidates by: the common setup made in one go -- the nodes every singer
    context's plan buys, ONE deal on the contexts' chart shares (no pass on the exact scores) -- with
    the members' counts chosen for the charts at `sample`, and that setup's exact mean on those
    charts only. About half a full solve, which starts from the same deal (`first_deal`). On two
    exhaustive maxed domains (252 teams, by the expectation) the full mean was between 0.12 % under
    and 0.91 % over it, against 0 to 1.8 % under the per-chart counts estimate it replaces."""
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights, objective_leaf  # noqa: PLC0415

    ids = (team.leader.id, tuple(m.id for m in team.members))
    leaf = objective_leaf(ctx, objective)
    purchase = Purchase(planned_union(leaf, team, tree_for, budget_for, plan_cache))
    first = solve_deal(leaf, team, purchase, chart_shares(ctx.charts, draw_weights(ctx)))
    board = CommonBoard.of(purchase.nodes, first.deal)
    small = on_charts(ctx, sample)
    plain = chart_mean(judge(small, by_id, tree_for, budget_for, ids, board, objective), draw_weights(small))
    counted = common_counts(
        small, by_id, tree_for, budget_for, team, board, objective, verify=2, plain_mean=plain
    )
    return float(counted.mean), first


def context_song_pool(
    charts: Sequence[Any],
    scores: Sequence[float],
    song_bonus: Mapping[ContextKey, float],
    *,
    weights: Sequence[float] | None = None,
    whole_cast: Sequence[str] = (),
    valued: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """The plan solver's `song_pool` for one board on every chart: one entry per singer context,
    `{"singers", "singer_type", "slope"}`, its slope the mean's gain per permil of that context's
    song bonus (`sum over its charts of w * score / (1000 * (1 + Y))`; `weights`: each chart's part
    of the mean, one vote each by default). `whole_cast`: every holomem with a board, the singers of
    a song of the whole cast (its `all` yellows); without them those songs' yellows are not valued.

    `valued`: `{the planner's song id: its share}`, adding up to 1: the songs every other node, Act
    level and grouping is valued on (`board_plan_solver.pool_shares`), entries of their own with no
    slope. Without them every other node keeps its song-agnostic value."""
    out = []
    for (singers, scope), idx in chart_contexts(charts).items():
        y = min(song_bonus.get((singers, scope), 0.0), SONG_ALL_CAP_PERMIL / 1000.0)
        worth = (
            sum(scores[i] for i in idx) / (1000.0 * (1.0 + y)) / len(charts)
            if weights is None
            else sum(weights[i] * scores[i] for i in idx) / (1000.0 * (1.0 + y))
        )
        if singers and scope in ("solo", "group"):
            out.append({"singers": sorted(singers), "singer_type": scope, "slope": worth})
        elif not singers and whole_cast:
            out.append({"singers": sorted(whole_cast), "singer_type": "all", "slope": worth})
    out += [{"music_id": song, "share": share, "slope": 0.0} for song, share in (valued or {}).items()]
    return out


def adaptive_head(
    estimates: Sequence[float],
    solve: Callable[[list[int]], list[float]],
    n: int,
    ratio: float,
    *,
    minimum: int,
    batch: int = 16,
) -> dict[int, float]:
    """`{candidate index: B}` of the candidates `solve` was asked for: in the order of `estimates`
    (best first; an estimate of each candidate's mean, e.g. the counts funnel's), `batch` at a
    time, at least `minimum`, until the next candidate cannot reach the `n` best B found so far:
    `estimate * (1 + ratio) < the n-th B`.

    `ratio` is the bound `B / estimate - 1 <= ratio` assumed for every candidate. Under that
    bound the `n` best by B among ALL the candidates are among those solved (every one left out
    is below the n-th B found, and the n-th B only rises). The bound itself is measured, not
    proved: a candidate above it can be missed. Nothing is said about teams that are not
    candidates."""
    order = sorted(range(len(estimates)), key=lambda i: (-estimates[i], i))
    got: dict[int, float] = {}
    k = 0
    while k < len(order):
        if len(got) >= max(n, minimum):
            nth = sorted(got.values(), reverse=True)[n - 1]
            if estimates[order[k]] * (1.0 + ratio) < nth:
                break
        # the first chunk reaches the minimum at once: one round trip to the workers, not several
        size = max(1, batch, minimum - len(got))
        chunk = order[k : k + size]
        for i, value in zip(chunk, solve(chunk)):
            got[i] = value
        k += len(chunk)
    return got


# A set of songs of a rating is dealt in ONE pass (the contexts' chart shares): its deal is then
# the one of every set with the same contexts in the same proportions, solved once a team
# (`SetupMemo`), and the best of a team's 93 candidates did not move (6 of 6 teams, maxed and
# upgraded cards, by Max; a third less time). In general keeps two: one pass lost up to 0.16 % of
# a team's mean there and changed a row of a top 50.
RATING_PASSES = 1


@dataclasses.dataclass(frozen=True)
class RatingSetup:
    """`rating_setup`'s answer: the setup served (its board and counts), its value
    (`rating.merged_value` over the songs, each at its best chart on that setup), each chart's
    expectation and Max on it, the chart each song is played at, and the work: setups solved,
    candidates rated and sets of two or three songs solved."""

    board: CommonBoard
    counts: tuple[tuple[str, int], ...]
    value: float
    expected: tuple[float, ...]
    maxima: tuple[float, ...]
    played: Mapping[str, int]
    solved: int
    rated: int
    subsets: int


def played_charts(rated: Sequence[float], music_ids: Sequence[str]) -> dict[str, int]:
    """`{music id: the index of its chart that scores highest in `rated`}`, the first of equals:
    a holomem's rating keeps each song's best difficulty."""
    out: dict[str, int] = {}
    for i, music_id in enumerate(music_ids):
        if music_id not in out or rated[i] > rated[out[music_id]]:
            out[music_id] = i
    return out


def rating_setup(
    music_ids: Sequence[str],
    current: Mapping[str, int],
    by_max: bool,
    solve: Callable[[tuple[int, ...]], tuple[CommonBoard, tuple[tuple[str, int], ...]]],
    rate: Callable[[CommonBoard], tuple[Sequence[float], Sequence[float]]],
    *,
    start: Sequence[tuple[CommonBoard, tuple[tuple[str, int], ...]]] = (),
) -> RatingSetup:
    """ONE setup for a holomem's rating over the songs of `music_ids` (each chart's song; a song
    may have two charts, its difficulties), ranked by what the rating is: `rating.merged_value`
    of each song's best chart, the expectation or with `by_max` the Max, above `current`'s
    records (`{music id: rating}`, any song of the holomem).

    The rating sees only its best `AGGREGATION_MUSIC_COUNT` songs, each above its record, so it
    is the best over the sets `S` of at most that many songs of `(the new ratings of S) + (the
    best records off S)`; for one `S` the setup that maximises the sum of its songs' scores is
    within `|S| - 1` rating points of the best one for `S` (each song's rating is its score over
    5000 rounded up). So the candidates are: the setups of `start` (stated as they are), the
    setup `solve` gives every song, each song's own (`solve` on its chart alone) and the setup of
    every set of two or three songs (at most 92 solves for 8 songs). Each candidate is rated
    exactly on every chart (`rate(board)` -> each chart's expectation and Max) and the best
    value is served; the first of equals is kept, so a start is never lost to an equal.

    What is served is the best of those candidates, exactly rated: never below a start, the
    setup of every song or any set's own setup. No set is left out on a bound: a setup solved for
    one set can rate higher through other songs than those songs' own setups do (`solve` is a
    heuristic, and it maximises what it is asked, not the rating), which a bound per song misses.
    With `solve` exact for the sum of a set's scores, the served rating would be within
    `|S| - 1` of the best one over every setup; that step is not guaranteed.

    `solve(chart indices)` -> `(board, counts)`: a common setup for those charts. A set's songs
    are solved at the chart the better of the starts and the setup of every song plays each at,
    so no set depends on another."""
    import itertools  # noqa: PLC0415

    from hbuilder.domain import rating  # noqa: PLC0415

    obj.received(obj.RANK, obj.Objective.MAX if by_max else obj.Objective.EXPECTED)
    songs = list(dict.fromkeys(music_ids))
    size = rating.AGGREGATION_MUSIC_COUNT
    work = {"solved": 0, "rated": 0}
    best: list[RatingSetup] = []

    def candidate(board: CommonBoard, counts: tuple) -> None:
        work["rated"] += 1
        expected, maxima = rate(board)
        rated = list(maxima if by_max else expected)
        played = played_charts(rated, music_ids)
        value = rating.merged_value([rated[played[m]] for m in songs], songs, current)
        if not best or value > best[0].value:
            best[:] = [
                RatingSetup(board, tuple(counts), value, tuple(expected), tuple(maxima), played, 0, 0, 0)
            ]

    def solved(charts: tuple[int, ...]) -> tuple[CommonBoard, tuple]:
        work["solved"] += 1
        return solve(charts)

    for board, counts in start:
        candidate(board, counts)
    first = (
        tuple(sorted(best[0].played.values()))
        if best
        else tuple(sorted(played_charts([0.0] * len(music_ids), music_ids).values()))
    )
    candidate(*solved(first))
    # the chart each song is solved at from here on: fixed, so the sets do not depend on one another
    at = dict(best[0].played)
    # each song alone, then every set of two or three songs (every song is `first`)
    sets = [s for k in range(1, min(size, len(songs) - 1) + 1) for s in itertools.combinations(songs, k)]
    tried = 0
    for subset in sets:
        tried += len(subset) > 1
        candidate(*solved(tuple(sorted(at[m] for m in subset))))
    return dataclasses.replace(best[0], solved=work["solved"], rated=work["rated"], subsets=tried)


def solve_rating(
    ctx: Any,
    by_id: Mapping[str, Card],
    tree_for: Callable[[Card], SkillTree | None],
    budget_for: Callable[[Card], int],
    team: Team,
    plan_cache: Any,
    current: Mapping[str, int],
    by_max: bool,
    *,
    start_cast: Any = None,
    verify: int = 2,
) -> RatingSetup:
    """`rating_setup` for `team` on the charts of `ctx` (one or two per song, `music_id` naming
    the song): a set of charts is solved by `solve_setup` on its planned union (each singer
    context's plan, one deal, the counts; judged by the Max with `by_max`) and every candidate rated
    by `judge` on every chart, expectation and Max.
    `start_cast`: also rate the ONE board an evaluation of several charts develops for that cast
    (`developed_board` with `sings`), stated."""
    from hbuilder.solver.parallel_refine import objective_leaf  # noqa: PLC0415

    ids = (team.leader.id, tuple(m.id for m in team.members))
    each = dataclasses.replace(ctx, board_cast=None, board_per_chart=True)
    # the sets share charts and most of their boards: nothing of this team is done twice
    memo = SetupMemo()
    memo.universe = {memo.kind(each): each, memo.kind(ctx): ctx}

    objective = obj.Objective.MAX if by_max else obj.Objective.EXPECTED

    def solve(charts: tuple[int, ...]) -> tuple[CommonBoard, tuple[tuple[str, int], ...]]:
        sub = dataclasses.replace(each, charts=tuple(ctx.charts[i] for i in charts))
        got = solve_setup(
            sub,
            by_id,
            tree_for,
            budget_for,
            team,
            Purchase(planned_union(objective_leaf(sub, objective), team, tree_for, budget_for, plan_cache)),
            objective,
            verify=verify,
            passes=RATING_PASSES,
            memo=memo,
        )
        return got.board, got.counts

    def rate(board: CommonBoard) -> tuple[list[float], list[float]]:
        # ranked by the Max, each chart is played at the slot order best for the Max and both
        # figures are read there
        both = judge(ctx, by_id, tree_for, budget_for, ids, board, objective, both=True, memo=memo)
        return [e for e, _top in both], [top for _e, top in both]

    start = []
    if start_cast is not None:
        leaf = objective_leaf(ctx, objective)
        board = developed_board(leaf, team, tree_for, budget_for, plan_cache, ctx.charts[0], sings=start_cast)
        start.append((board, ()))
    return rating_setup([c.music_id for c in ctx.charts], current, by_max, solve, rate, start=start)


def payload(
    board: CommonBoard,
    counts: Sequence[tuple[str, int]] = (),
    bench_nodes: Mapping[str, frozenset[str]] | None = None,
) -> dict[str, Any]:
    """`board` as JSON a row carries and a detail or a `.hbteam` sends back (`from_payload`):
    the team's boards (`team_state`), the card in every bench socket, the members' frequency
    counts, and, for a plan that re-planned bench boards, those boards' nodes."""
    out: dict[str, Any] = {
        "team": board.team_state(),
        "bench_slots": {
            c: dict(sorted(v.items())) for c, v in sorted(board.slots().items()) if c not in board.nodes
        },
        "counts": {card: int(n) for card, n in counts},
    }
    if bench_nodes is not None:
        out["bench_nodes"] = {c: sorted(v) for c, v in sorted(bench_nodes.items())}
    return out


def from_payload(
    data: Mapping[str, Any],
    bench: Mapping[str, Sequence[Mapping]] | None = None,
    bench_open: Mapping[str, frozenset[str]] | None = None,
) -> CommonBoard:
    """The `CommonBoard` a `payload` states; `bench` / `bench_open`: the off-team boards' rows and
    unlocked sockets built from its `bench_nodes` (the caller has the board builder), None for the
    context's own bench. Raises ValueError on a malformed payload."""
    team = data.get("team")
    slots = data.get("bench_slots") or {}
    if not isinstance(team, Mapping) or not isinstance(slots, Mapping):
        raise ValueError("common_board: {team: {chr: {nodes, slots}}, bench_slots: {chr: {socket: card}}}")
    nodes = {str(c): frozenset(str(n) for n in (v or {}).get("nodes") or ()) for c, v in team.items()}
    deal: dict[tuple[str, str], str] = {}
    for c, v in team.items():
        for socket, card in ((v or {}).get("slots") or {}).items():
            if card:
                deal[(str(c), str(socket))] = str(card)
    for c, v in slots.items():
        for socket, card in (v or {}).items():
            if card:
                deal[(str(c), str(socket))] = str(card)
    return CommonBoard.of(nodes, deal, bench, bench_open)
