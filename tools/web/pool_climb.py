"""The joint planner's climb (`joint_plan.climb`) for a pool of charts: one plan measured by the exact
score of every chart of the pool's sample, each weighted by its share.

`materials_plan.pool_setup` values a plan on a sample of the pool (`setup_pool`: up to
`POOL_PLAN_CHARTS` charts and their shares, `board_plan_solver.pool_shares`). Here that same sample
is the measure: `PoolExact` is `exact_exchange.ExactBoards` over several charts, the weighted sum of
one board program per chart, and `PoolPolish` searches one Connect deal for all of them. The climb
measures around the plan it has built (`revalue`, the members' Act tables), buys again and judges
every step on the weighted exact score, as it does on one chart.

What the sample cannot say is read on the pool itself:

* the members' cooldown counts (`PoolCounts`): when each ACTIVE fires against a chart's notes is that
  chart's own, so a vector of counts good on a few charts may lose on the rest. Every vector is
  screened on the pool's charts once, around the first plan, and its value there replaces the
  sample's in every measure of the climb;
* the Connect cards (`PoolPolish.common`): each round's plan is dealt again with the pool's one deal,
  as the served setup is (`common_board.solve_deal`).

A team's plan is bought in one of two ways. Without a reset cap its first one buys with the fast planner
alone, which moves one node or path at a time with the cards where they are: enough to order the teams
of a search. The rows shown get a second plan from there (`first`): every board and card bought once in
one MILP (`joint_plan._purchases`), which ends higher, and the fast planner's rounds from what it
buys. The MILP is not bought again around that plan, as one chart's is: it takes as long as the first
one and adds hundredths of what that one does. Under a cap the fast planner falls short and the first
plan buys with the MILP itself, round after round.
"""

from __future__ import annotations

import copy
import dataclasses
import time
from collections.abc import Mapping, Sequence
from typing import Any

import exact_exchange as ee
import joint_plan as jp

# The callbacks a MILP of a pool's climb is stopped after: a pool's purchase is a model of a sample,
# and what a longer search of it finds does not raise the plan
CALLS = 200


class PoolHandle:
    """The trial handles of one plan on every chart of a `PoolExact`: the state and every measure
    are the weighted sum of the charts' own scores without their song bonus (None when any chart
    declines), plus the pool's song bonus terms on the plan (`PoolExact.price_bonus`)."""

    def __init__(self, pool: PoolExact, handles: list, occupants: Sequence[int], bought: bytes) -> None:
        import score_batch  # noqa: PLC0415

        self.pool, self.handles = pool, handles
        self.trial = score_batch.PoolTrial(
            pool.judge(), [part for h in handles for part in h.parts], occupants, bought
        )
        states = [h.state for h in handles]
        self.state: Any = (
            None
            if any(s is None for s in states)
            else (sum(w * s[0] for (w, _ex), s in zip(pool.parts, states) if s) + self.trial.bonus, ())
        )
        self.measure: Any = self.trial.measure

    def trust(self, on: bool = True, memo=None) -> None:
        for (_w, ex), h in zip(self.pool.parts, self.handles):
            h.trust(on, memo=ex.memo)

    def close(self) -> None:
        self.trial.close()  # it reads the handles
        self.measure = None
        for h in self.handles:
            h.close()

    def __enter__(self) -> PoolHandle:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class PoolExact:
    """`ExactBoards` of one team on several charts, weighted: the boards, sockets and cards are the
    heaviest chart's (the same on every chart: one plan, one deal), the scores the weighted sum."""

    # the heaviest chart's own, set in `__init__`
    leaf: Any
    team: Any
    index: Any
    socket: Any
    card_at: Any

    def __init__(self, parts: Sequence[tuple[float, ee.ExactBoards]]) -> None:
        total = sum(w for w, _ex in parts)
        self.parts = [(w / total, ex) for w, ex in sorted(parts, key=lambda p: -p[0])]
        lead = self.parts[0][1]
        self.lead = lead
        for name in (
            "leaf", "team", "cfg", "tree_for", "budget_for", "team_chrs", "names", "cards", "template",
            "program", "back", "index", "atlas", "socket", "kind", "by_kind", "kinds", "memo", "card_at",
        ):  # fmt: skip
            setattr(self, name, getattr(lead, name))
        self.chart = lead.chart
        for _w, ex in self.parts:
            if ex.atlas.sockets != lead.atlas.sockets or ex.atlas.cards != lead.atlas.cards:
                raise ValueError("the pool's charts do not share their sockets and cards")
        # each chart's node index of the lead's (-1: the node is no term of that chart)
        self.at = []
        for _w, ex in self.parts:
            mine = {key: i for i, key in enumerate(ex.program.keys)}
            self.at.append([mine.get(key, -1) for key in lead.program.keys])
        # the charts whose nodes are the lead's, in its order
        self.alike = frozenset(id(ex) for _w, ex in self.parts if ex.program.keys == lead.program.keys)
        # `judge`, by the charts it holds: a copy with fewer of them (`PoolPolish.levels`) has its own
        self._judges: dict = {}
        self.held: dict = {}
        self.kept: frozenset = frozenset()
        self.unlisted: dict = {}
        # the pool's song bonus terms (`price_bonus`): `[(slope, cap, [(node, amount)])]`
        self.yellow: list = []
        self.priced = False

    def price_bonus(self, terms: Sequence[Mapping], cap: float) -> None:
        """Value the song bonus as the pool does (`common_board.context_song_pool`): no chart of
        the sample scores its own song bonus, and each of `terms` (`{"slope", "amounts"}`, one per
        singer context of the whole pool, `board_plan_solver.plan.yellow_list`) adds its slope per
        permil of its singers' yellow, each node's with its Connect multiplier, up to `cap`."""
        self.yellow = []
        self.priced = True
        self._judges = {}
        for term in terms:
            amounts = [(self.index[k], float(a)) for k, a in term["amounts"].items() if k in self.index]
            if amounts:
                self.yellow.append((float(term["slope"]), float(cap), amounts))

    def judge(self):
        """The pool as `score_batch.PoolTrial` reads it: these charts and song bonus terms."""
        import score_batch  # noqa: PLC0415

        key = tuple((w, id(ex)) for w, ex in self.parts)
        held = self._judges.get(key)
        if held is None:
            held = self._judges[key] = score_batch.Pool(
                self.lead.atlas.layout,
                [w for w, _ex in self.parts],
                [len(ex.program._parts) for _w, ex in self.parts],
                [None if id(ex) in self.alike else at for (_w, ex), at in zip(self.parts, self.at)],
                self.yellow,
            )
        return held

    def hold(self) -> None:
        for _w, ex in self.parts:
            ex.hold()
        lead = self.lead
        self.held, self.kept, self.by_kind, self.unlisted = lead.held, lead.kept, lead.by_kind, lead.unlisted

    def pinned(self, whole: Mapping, deal: Mapping) -> dict:
        return self.lead.pinned(whole, deal)

    def leaf_deal(self, whole: Mapping) -> dict:
        return self.lead.leaf_deal(whole)

    def bought(self, whole: Mapping):
        return self.lead.bought(whole)

    def multipliers(self, deal: Mapping):
        return self.lead.multipliers(deal)

    def amount(self, key: tuple[str, str], kind: str) -> float:
        return self.lead.amount(key, kind)

    def handle(self, whole: Mapping, deal: Mapping, *, uncapped: bool = False) -> PoolHandle | None:
        handles: list = []
        lead = self.lead
        occupants, bought = lead.occupants(deal), bytes(lead.bought(whole))
        for _w, ex in self.parts:
            cap = ex.program._cap
            mine = bought if id(ex) in self.alike else ex.bought(whole)
            try:
                if self.priced:
                    # the song bonus is the pool's terms (`bonus`), not the sample's own
                    ex.program._cap = 0.0
                elif uncapped:
                    ex.program._cap = 10.0
                h = ex.program.trial(ex.atlas.layout, occupants, mine)
            finally:
                ex.program._cap = cap
            if h is None:
                for other in handles:
                    other.close()
                return None
            handles.append(h)
        return PoolHandle(self, handles, occupants, bought)

    def screen(
        self, whole: Mapping, deal: Mapping, shorten: Sequence[Mapping], mult=None
    ) -> list[float] | None:
        total: list[float] | None = None
        for (w, ex), at in zip(self.parts, self.at):
            own = None
            if mult is not None:
                own = list(ex.multipliers(deal))
                for i, j in enumerate(at):
                    if j >= 0:
                        own[j] = mult[i]
            got = ex.screen(whole, deal, shorten, own)
            if got is None:
                return None
            total = [w * g for g in got] if total is None else [t + w * g for t, g in zip(total, got)]
        return total

    def value_of(self, whole: Mapping, deal: Mapping, *, uncapped: bool = False) -> float | None:
        """The weighted exact value of the plan with exactly these cards."""
        h = self.handle(whole, deal, uncapped=uncapped)
        if h is None:
            return None
        with h:
            return None if h.state is None else h.state[0]


class PoolPolish(jp.JointPolish):
    """`JointPolish` on a `PoolExact`: a plan's cards are ONE deal for every chart, the better of the
    heaviest chart's own deal search and the deal it starts from on the weighted exact score."""

    calls = CALLS
    exact: Any  # a `PoolExact`
    # the vectors' change with the rate cards moves no pool's plan and costs half its capped time
    couple = False

    def levels(self, cid: str) -> dict:
        """The member's level table, screened on the heaviest chart of the sample alone and moved so
        that the plan's own level reads its exact value on every chart."""
        ex = self.exact
        if len(ex.parts) == 1:
            table = super().levels(cid)
            return table if self.counts is None else self._on_pool(cid, table, self.whole)
        sub = copy.copy(ex)
        sub.parts = [(1.0, ex.parts[0][1])]
        sub.at = ex.at[:1]
        if self.shifted is None or self.shifted[0] is not self.inputs or self.shifted[1] != self.deal:
            # one shift for every board: the inputs are one plan's (`joint_plan.rates` takes cards off it)
            now, part = ex.value_of(self.whole, self.deal), sub.value_of(self.whole, self.deal)
            self.shifted = (self.inputs, dict(self.deal), None if now is None or part is None else now - part)
        shift = self.shifted[2]
        if shift is None:
            return {}
        self.exact = sub
        try:
            table = super().levels(cid)
        finally:
            self.exact = ex
        table = {k: v + shift for k, v in table.items()}
        return table if self.counts is None else self._on_pool(cid, table, self.whole)

    def value(
        self,
        whole: Mapping,
        deal: Mapping,
        *,
        restore: bool = False,
        uncapped: bool = False,
        wide: bool = False,
    ) -> tuple[float, dict] | None:
        import connect_exact as ce  # noqa: PLC0415

        if restore:
            # the served setup gives the cards back itself (`materials_plan._given_back`)
            return self.best, dict(deal)
        t0 = time.perf_counter()
        ex = self.exact
        opened = {c: {n for n in v["nodes"] if n.startswith("S-")} for c, v in whole.items()}
        start = ex.pinned(whole, {k: card for k, card in deal.items() if k[1] in opened.get(k[0], ())})
        live = sorted(k for k in ex.socket if k[1] in opened.get(k[0], ()) and k not in ex.held)
        team = [ex.socket[k] for k in live if wide or k[0] in self.searched]
        is_team = [wide or ex.back[name] in self.searched for name, _s in ex.atlas.sockets]
        kinds = [[ex.atlas.cards[card] for card in ex.by_kind[k]] for k in ex.kinds]
        keys = sorted(ex.socket, key=lambda k: ex.socket[k])
        found: list[dict] = [start]
        lead = ex.lead
        h = lead.handle(whole, start, uncapped=uncapped)
        if h is not None:
            got = None
            with h:
                if h.state is not None:
                    h.trust(memo=lead.memo)
                    got = h.deal(team, is_team, kinds, ce.PASSES, [], ex.unlisted or None)
            if got is not None:
                occ = got[0]
                found.append({k: ex.card_at[occ[ex.socket[k]]] for k in keys if occ[ex.socket[k]] >= 0})
        best = None
        seen: list = []
        for cards in found:
            if cards in seen:
                continue
            seen.append(cards)
            v = ex.value_of(whole, cards, uncapped=uncapped)
            if v is not None and (best is None or v > best[0]):
                best = (v, cards)
        self.clock["deal"] += time.perf_counter() - t0
        return None if best is None else (best[0] + self.moved(whole), best[1])

    # the pool's counts (`PoolCounts`) and its own Connect deal (`PoolDeal`); None: the sample's alone
    counts: PoolCounts | None = None
    shifted: tuple | None = None  # the round's inputs, the cards, what the sample adds to `levels`' charts
    dealer: PoolDeal | None = None

    def moved(self, whole: Mapping) -> float:
        """What the pool adds to the sample's value of the counts `whole` holds."""
        return 0.0 if self.counts is None else self.counts.of(whole)

    def measured(self, whole: Mapping, deal: Mapping, rates: bool = True):
        got = super().measured(whole, deal, rates)
        if got is None or self.counts is None:
            return got
        static, held = got
        return static, {c: self._on_pool(c, t, whole) for c, t in held.items()}

    def _on_pool(self, cid: str, table: Mapping, whole: Mapping) -> dict:
        assert self.counts is not None
        return {(k, p): v + self.counts.of(whole, cid, k) for (k, p), v in table.items()}

    def screened(self, chars: Sequence[str], worth: Mapping) -> dict:
        """`joint_plan.vectors`' estimates on the sample, each with what the pool adds to its counts."""
        if self.counts is None:
            return dict(worth)
        return {v: x + self.counts.at(chars, v) for v, x in worth.items()}

    def common(self, whole: Mapping, deal: Mapping) -> tuple[float, dict] | None:
        """The plan with the pool's one Connect deal, searched from there (`value`)."""
        if self.dealer is None:
            return None
        t0 = time.perf_counter()
        cards = self.dealer(whole)
        self.clock["common"] = self.clock.get("common", 0.0) + time.perf_counter() - t0
        return None if cards == deal else self.value(whole, cards)


class PoolCounts:
    """What each vector of the members' cooldown counts is worth on the pool beyond what the sample
    says, relative to the plan it is measured around: `(pool(v) - pool(now)) - (sample(v) -
    sample(now))`, both the cooldown screen's (`joint_plan.vectors`)."""

    def __init__(self, q, static, charts: Sequence[tuple]) -> None:
        self.chars = sorted(c for c in q.plan.act_chars if c in static.boards)
        self.cds = {c: frozenset(static.boards[c]["cds"]) for c in self.chars}
        self.extra: dict = {}
        tables: dict = {c: {} for c in self.chars}
        small = jp.vectors(q, static, tables) if len(self.chars) > 1 else None
        if small is None:
            return
        wide = copy.copy(q)
        wide.exact = _Screens(q.exact, charts)
        big = jp.vectors(wide, static, tables)
        if big is None:
            return
        now = self.held(q.whole)
        base = big[1][now] - small[1][now]
        self.extra = {v: big[1][v] - x - base for v, x in small[1].items()}

    def held(self, whole: Mapping) -> tuple[int, ...]:
        return tuple(sum(n in self.cds[c] for n in whole[c]["nodes"]) for c in self.chars)

    def of(self, whole: Mapping, cid: str | None = None, count: int = 0) -> float:
        """The vector `whole` holds, with `count` on the board `cid` in place of its own."""
        if not self.extra:
            return 0.0
        v = self.held(whole)
        if cid is not None:
            v = tuple(count if c == cid else k for c, k in zip(self.chars, v))
        return self.extra.get(v, 0.0)

    def at(self, chars: Sequence[str], v: Sequence[int]) -> float:
        if not self.extra:
            return 0.0
        by = dict(zip(chars, v))
        return self.extra.get(tuple(by[c] for c in self.chars), 0.0)


class _Screens:
    """An `ExactBoards` whose `screen` is the weighted mean over `charts` (`[(chart, weight)]`), from
    one assembled board: only the board and the team's set-up are shared, each chart is walked."""

    def __init__(self, exact, charts: Sequence[tuple]) -> None:
        self._exact, self._charts = exact, charts

    def __getattr__(self, name):
        return getattr(self._exact, name)

    def screen(
        self, whole: Mapping, deal: Mapping, shorten: Sequence[Mapping], mult=None
    ) -> list[float] | None:
        from hbuilder.domain import song  # noqa: PLC0415
        from hbuilder.domain.board import BoardModel  # noqa: PLC0415

        lead = self._exact.lead
        if song._cooldown_screen_kernel() is None:
            return None
        mult = lead.multipliers(deal) if mult is None else mult
        boards = {}
        for name, board in lead.template.characters.items():
            chr_id = lead.back.get(name)
            held = set(whole[chr_id]["nodes"]) if chr_id in whole else set()
            boards[name] = dataclasses.replace(
                board,
                nodes=tuple(
                    dataclasses.replace(n, connect_multiplier=mult[lead.index[chr_id, n.node_id]])
                    for n in board.nodes
                    if n.node_id in held
                ),
            )
        model = BoardModel(characters=boards, name_by_chr=lead.template.name_by_chr)
        cfg = dataclasses.replace(lead.cfg, board=model)
        members, leader = tuple(lead.team.members), lead.team.leader
        power = song.overall_power_for(members, leader, cfg) if cfg.song_absolute_deck_power else None
        setup: dict = {}
        total = sum(w for _c, w in self._charts)
        out = [0.0] * len(shorten)
        for chart, w in self._charts:
            got = song.screen_song_cooldown_variants(
                members, leader, chart, cfg, shorten, deck_power=power, auto=cfg.song_auto, team_setup=setup
            )
            share = w / total
            for i, v in enumerate(got):
                out[i] += share * v
        return out


class PoolDeal:
    """The pool's one Connect deal of a plan, team and bench (`common_board.solve_deal`), on the
    charts' weights: the deal the served setup starts from."""

    def __init__(self, leaf, team, ids: Sequence[str], sockets: Mapping) -> None:
        from hbuilder.solver import common_board as cb  # noqa: PLC0415
        from hbuilder.solver.parallel_refine import draw_weights  # noqa: PLC0415

        self.leaf, self.team, self.ids, self.sockets = leaf, team, ids, sockets
        self.shares = cb.chart_shares(leaf.charts, draw_weights(leaf))
        self.team_chrs = {"chr-" + c.split("-")[1] for c in ids}

    def __call__(self, whole: Mapping) -> dict:
        import materials_plan  # noqa: PLC0415

        from hbuilder.solver import common_board as cb  # noqa: PLC0415

        bench = materials_plan.bench_from_plan(dict(whole), self.team_chrs)
        purchase = materials_plan.plan_purchase(
            self.ids[0], self.ids[1:], ({}, bench, dict(whole)), self.leaf
        )
        found = cb.solve_deal(self.leaf, self.team, purchase, self.shares, rounds=1).deal
        return {k: card for k, card in found.items() if k in self.sockets}


class PoolClimb:
    """The joint plan of one team for a pool (`board_plan_solver.solve_team_board`'s `joint`, off a
    song): the climb on the weighted exact score of the pool's sample `charts` (`[(chart, share)]`).
    `counted`: the charts the cooldown counts are screened on (`PoolCounts`), none when `charts`
    are the whole pool; `common`: whether the plans are dealt with the pool's one deal; `first`: the
    setup of the team's first plan (`common_board.payload`), which a second one starts from."""

    def __init__(
        self,
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        charts: Sequence[tuple],
        account,
        flow: bool = True,
        *,
        by_max: bool,
        priced: bool = True,
        counted: Sequence[tuple] = (),
        common: bool = False,
        first: Mapping | None = None,
    ) -> None:
        self.first = first
        # `solve_team_board` values the pool's nodes and plans its round 0 for the start
        self.seeded = first is None
        self.leaf, self.by_id, self.tree_for, self.budget_for = leaf, by_id, tree_for, budget_for
        self.ids = (leader_id, *member_ids)
        self.charts, self.account, self.flow, self.by_max = list(charts), account, flow, by_max
        self.counted, self.common = list(counted), common
        # the song bonus priced by the pool's terms (`PoolExact.price_bonus`): a sample of a larger
        # pool; off, each chart scores its own (the charts are the whole pool)
        self.priced = priced
        self.value: float | None = None
        self.deal: dict = {}

    def __call__(self, plan) -> dict | None:
        import board_plan_fast as fast  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        plan = copy.copy(plan)
        plan.__dict__.pop("_ctx", None)
        static = fast._static(plan)
        start = {c: {"nodes": sorted(set(plan.owned.get(c) or ()) | {jp.ROOT})} for c in plan.graphs}
        by_id = self.by_id
        team = Team(leader=by_id[self.ids[0]], members=tuple(by_id[c] for c in sorted(self.ids[1:])))
        boards = {
            c: set(v["nodes"]) | set(static.boards[c]["nodes"] if c in static.boards else ())
            for c, v in start.items()
        }
        parts: list = []
        for chart, share in self.charts:
            like = parts[0][1] if parts else None
            parts.append(
                (share, ee.ExactBoards(self.leaf, team, chart, self.tree_for, self.budget_for, boards, like))
            )
        exact = PoolExact(parts)
        exact.hold()
        if self.priced:
            import board_plan_solver as bps  # noqa: PLC0415

            exact.price_bonus(plan.yellow_list, bps.SONG_YELLOW_CAP)
        singers = sorted({s for chart, _share in self.charts for s in (chart.singers or ())})
        q = PoolPolish(plan, exact, self.account, singers, self.flow, by_max=self.by_max)
        q.quick = plan.max_resets is None and self.first is None
        if q.quick or self.first is not None:
            q.ring = ("fast",)  # a second plan is one whole purchase, and what the fast planner adds to it
        if self.common:
            q.dealer = PoolDeal(self.leaf, exact.team, self.ids, exact.socket)
        begin = start
        seed = getattr(plan, "seed", None)
        if seed:
            # the fast planner's first plan on the pool's own node values (`seeded`), whenever the
            # exact sample scores it: even below the account's boards, the climb from it ends
            # higher than the climb from them
            whole = {
                c: {"nodes": sorted(seed[c]["nodes"]) if c in seed else v["nodes"]} for c, v in start.items()
            }
            if exact.value_of(whole, {}) is not None:
                begin = whole
        if self.first is not None:
            import materials_plan  # noqa: PLC0415

            from hbuilder.solver import common_board as cb  # noqa: PLC0415

            begin = {**start, **materials_plan.stated_nodes(self.first)}
            deal = dict(cb.from_payload(self.first).deal)
        else:
            deal = q.dealer(begin) if q.dealer is not None else exact.leaf_deal(begin)
        if self.counted:
            q.whole, q.deal = begin, deal
            q.counts = PoolCounts(q, static, self.counted)
        top = jp.climb(q, plan, exact, begin, deal, plan.max_resets)
        if top is None:
            return None
        self.value, self.deal = float(top[1]), dict(top[3])
        return {
            c: {"nodes": list(v["nodes"]), "slots": {s: k for (cc, s), k in top[3].items() if cc == c}}
            for c, v in top[2].items()
        }
