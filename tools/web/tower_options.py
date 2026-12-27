"""Challenge Live, for a route over several stages: a few varied ways to play a stage from a given
state of the account, and what each one leaves of it. They are `hbuilder.domain.tower_route`'s
`Options` and `Apply`, on real searches:

    ways = StageWays(tower, charts, filters, assumptions, play)
    planner = RoutePlanner(tower, goal, ways.options, ways.apply, plays=40)
    planner.plan(cleared, account_now())

A stage is searched once, from the account as it is (`hbweb.tower.search_stage`): its teams on the
boards as they stand and, when `assumptions` plans them, on boards bought within the materials. From
any other state of the account:

* the teams found are scored again on THAT state's boards, where they cost nothing;
* a planned setup is the same setup: its boards are stated whole, so its law does not depend on where
  the account comes from, only what it costs to get there does (`apply`). It stays within reach from
  any state those plans lead to, since a reset gives back every material and point of its node and
  spends Hologold alone: `apply` refuses what the state cannot pay.

What it does not do: plan again from a later state. Materials earned on the way (a stage's rewards)
pay for the plans found, they do not make new ones.

The levers of the plans hold for the whole route, at every step (`bill`): with `no_refund` a reset gives
back its points and no materials; with `infinite` materials and Hologold limit nothing and are still
counted; with `max_points` every holomem has the points of the highest level (`account_now`), which is
not the real account. `max_resets` is a total of the route: each step says its resets and the planner
adds them up.

What each way is worth is read off a fine or an exact law whenever its chance reaches `min_chance`
(`StageWays.min_chance`, to be the least a route accepts); a way below it may keep the coarse law, and its
row says so (`tower.law`). `row_for` gives the row of a way, for a page to show it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import ondemand
import tower_mode

from hbuilder.domain import live_tower
from hbuilder.domain.tower_route import Cost, Option, ScoreTails

if TYPE_CHECKING:
    import threading

    from ondemand import Assumptions, Filters

# the ways handed over per stage: the first of each order a player may prefer, and the best team of
# each song and number of bonus members
WAYS = 12
# what the coarse law can be off by, with room (`tower_mode.COARSE`)
COARSE_ERROR = 0.001
# a limit on the resets no plan reaches: it has a plan of unlimited materials made whole
NO_CAP = 100_000
ORDERS = ("chance", "cost", "floor", "expected", "max")

# every holomem's board: `(chr, its nodes, ((socket, card), ...))`, in order of holomem
type Boards = tuple[tuple[str, frozenset[str], tuple[tuple[str, str], ...]], ...]


def warn_team(stage: live_tower.Stage, detail: str) -> None:
    logging.getLogger(__name__).warning("Stage %s skipped a team: %s", stage.number, detail)


def discard_unscored(run: tower_mode.StageRun, since: int = 0) -> None:
    for detail in run.failed[since:]:
        warn_team(run.stage, detail)
    for k in run.stuck:
        run.rows.pop(k, None)
        run.work.pop(k, None)
        run.boards.pop(k, None)
        run.current_boards.pop(k, None)


def freeze(state: Mapping[str, Mapping]) -> Boards:
    """`{chr: {nodes, slots}}` (`board_state.json`'s shape) as a hashable whole."""
    return tuple(
        (
            chr_id,
            frozenset(entry.get("nodes") or ()),
            tuple(sorted((s, c) for s, c in (entry.get("slots") or {}).items() if c)),
        )
        for chr_id, entry in sorted(state.items())
    )


def thaw(boards: Boards) -> dict[str, dict]:
    return {c: {"nodes": sorted(nodes), "slots": dict(slots)} for c, nodes, slots in boards}


@dataclass(frozen=True)
class Account:
    """What persists from one stage to the next: the boards, what is left to spend and the team
    in the deck (its slot order is free)."""

    boards: Boards
    materials: tuple[tuple[str, int], ...]
    hologold: int
    # the Holomem Board points each holomem has in all, spent or not
    points: tuple[tuple[str, int], ...]
    team: tuple[str, frozenset[str]] | None = None


@dataclass(frozen=True)
class Setup:
    """A team in slot order, and the boards it is played on: None, those the account has."""

    leader: str
    members: tuple[str, ...]
    boards: Boards | None = None


def account_now(assumptions: Assumptions | None = None) -> Account:
    """The account as captured, with the points `assumptions` gives its holomems (`max_points`,
    `all_invited`). ValueError when a part of it is not known."""
    import row_detail  # noqa: PLC0415
    from hbweb import config  # noqa: PLC0415

    prices, wallet, gold, unspent, reason = row_detail._account_holdings()
    boards = config.read_json(config.BOARD_STATE_PATH)
    if not boards or prices is None or wallet is None or gold is None or unspent is None:
        raise ValueError(f"the account's boards or materials are not known: {reason or 'refresh it'}")
    frozen = freeze(boards)
    points = {c: unspent.get(c, 0) + _points(nodes, prices) for c, nodes, _slots in frozen}
    if assumptions is not None and (assumptions.max_points or assumptions.all_invited):
        import leaf_inputs  # noqa: PLC0415

        top = leaf_inputs.maxed_budget()
        points = {c: top if assumptions.max_points or held <= 0 else held for c, held in points.items()}
    return Account(frozen, tuple(sorted(wallet.items())), gold, tuple(sorted(points.items())))


def _points(nodes: Iterable[str], prices: Mapping[str, Mapping[str, int]]) -> int:
    return sum(int((prices.get(n) or {}).get("points", 0)) for n in nodes)


def card_changes(previous, following) -> int:
    """Leader replacements plus new member cards. Moving a member between slots is free."""
    if previous is None:
        return 0
    return int(previous[0] != following[0]) + len(set(following[1]).difference(previous[1]))


def install(
    account: Account,
    setup: Setup,
    prices: Mapping[str, Mapping[str, int]],
    group_of: Mapping | None = None,
    *,
    refunds: bool = True,
    limited: bool = True,
) -> tuple[Account, Cost] | None:
    """The account once `setup` is in place and what that takes, its materials net (a negative amount is
    one the resets give back); None when it cannot pay it (`bill`)."""
    team = (setup.leader, frozenset(setup.members))
    changed = int(account.team is not None and account.team != team)
    cards = card_changes(account.team, team)
    if setup.boards is None or setup.boards == account.boards:
        return dataclasses.replace(account, team=team), Cost(team_changes=changed, card_changes=cards)
    paid = bill(account, setup.boards, prices, group_of, refunds=refunds, limited=limited)
    if paid is None:
        return None
    after, spent = paid
    cost = Cost(
        tuple(spent["materials"].items()),
        spent["hologold"],
        spent["resets"],
        spent["connect"],
        changed,
        cards,
    )
    return dataclasses.replace(after, team=team), cost


def bill(
    account: Account,
    boards: Boards,
    prices: Mapping[str, Mapping[str, int]],
    group_of: Mapping | None = None,
    *,
    refunds: bool = True,
    limited: bool = True,
) -> tuple[Account, dict[str, Any]] | None:
    """The account once its boards are `boards`, and a row's `cost` (`tower_mode.plan_spending`) of going
    there from where it is; None when it cannot pay it. `prices`: what each board node costs; `group_of`:
    the Connect cards that are interchangeable (`boardplan.connect_groups`), so one equal to the card a
    socket has is no change. Without `refunds` a reset gives its points back and no materials. Without
    `limited` materials and Hologold are counted and never run out, so what the account holds stays."""
    import row_detail  # noqa: PLC0415
    from hbweb import boardplan  # noqa: PLC0415

    now, then = thaw(account.boards), thaw(boards)
    boardplan.settle_slots(then, now, set(then), group_of)
    total = dict(account.points)
    cost = row_detail.plan_cost(
        then,
        {c: entry["nodes"] for c, entry in now.items()},
        prices,
        wallet=dict(account.materials),
        hologold=account.hologold,
        unspent_points={c: total.get(c, 0) - _points(entry["nodes"], prices) for c, entry in now.items()}
        | {c: total.get(c, 0) for c in then.keys() - now.keys()},
    )
    if cost["unpriced"] or any(c["points_shortfall"] for c in cost["per_character"]):
        return None
    need, back = cost["materials"], cost["refund"] if refunds else {}
    net = {item: need.get(item, 0) - back.get(item, 0) for item in sorted(need | back)}
    held, gold = dict(account.materials), account.hologold
    if limited:
        held |= {item: held.get(item, 0) - qty for item, qty in net.items()}
        gold -= cost["hologold"]
        if gold < 0 or any(held[item] < 0 for item in net):
            return None
    after = dataclasses.replace(
        account, boards=freeze({**now, **then}), materials=tuple(sorted(held.items())), hologold=gold
    )
    return after, {
        **{name: cost[name] for name in ("resets", "hologold", "buys", "points")},
        "materials": {item: qty for item, qty in net.items() if qty},
        "connect": tower_mode.sockets_moved(now, then),
    }


def varied(rows: Sequence[Mapping], min_chance: float, limit: int = WAYS) -> list[Mapping]:
    """At most `limit` of a stage's rows that can start and reach its target, unlike each other: the
    first by each order, then the most likely of each song, chart, boards and number of bonus
    members, then the next ones by the first order."""
    able = [r for r in rows if r["tower"]["can_start"] and r["tower"]["chance"] > 0]
    if not able:
        return []
    by = {o: sorted(able, key=lambda r: tower_mode.order_key(r, o, min_chance)) for o in ORDERS}
    picked: dict[tuple, Mapping] = {}

    def take(row: Mapping) -> None:
        song, difficulty, leader, members, plan, _objective, boards = tower_mode.row_key(row)
        if len(picked) < limit:
            picked.setdefault((song, difficulty, leader, members, plan, boards), row)

    for order in ORDERS:
        take(by[order][0])
    kinds = set()
    for row in by["chance"]:
        kind = (row["song"], row["difficulty"], tower_mode.row_key(row)[-1], row["tower"]["permil"])
        if kind not in kinds:
            kinds.add(kind)
            take(row)
    for row in by["chance"]:
        take(row)
    return list(picked.values())


@dataclass
class StageWays:
    """`Options` and `Apply` of a route over `tower` (the module's note). `charts`: each stage's
    `{song: its charts' keys, hardest first}`; `play`: `ondemand.parse_play`'s, without a bonus, which
    is each stage's own. Deterministic: the same stage and state give the same ways again."""

    tower: live_tower.Tower
    charts: Mapping[int, Mapping[str, Sequence[str]]]
    filters: Filters
    assumptions: Assumptions
    play: tuple
    min_chance: float = 0.9
    limit: int = WAYS
    emit: Callable[[dict], None] = lambda event: None
    cancel: threading.Event | None = None
    engine_for: Callable[[Mapping], Any] | None = None
    # what the stages already searched gave, and the ways of each state asked for
    runs: dict[int, tower_mode.StageRun] = field(default_factory=dict)
    ways: dict[tuple[int, Boards], list[Option]] = field(default_factory=dict)
    # ...and the row of each
    rows: dict[tuple[int, Boards], dict[Option, dict]] = field(default_factory=dict)
    # the boards the searches are of
    start: Boards = field(default_factory=lambda: account_now().boards)
    offered: dict[tuple[int, Boards, Option], dict] = field(default_factory=dict, init=False)
    rescored: dict[tuple, dict | None] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        # boards bought with materials that never run out are planned whole, as the others are: the
        # search's own develop of a team says nothing of the rest of the account
        if self.assumptions.infinite and not self.assumptions.replan:
            self.assumptions = dataclasses.replace(self.assumptions, max_resets=NO_CAP)

    def options(self, stage: live_tower.Stage, account: Account) -> Iterator[Option]:
        """The ways to play `stage` from `account`, the most preferable first."""
        key = (stage.number, account.boards)
        if key not in self.ways:
            self.ways[key] = self._ways(stage, account)
        candidates, rows = self.ways[key], self.rows[key]
        for option in candidates:
            if (actual := self.offer(stage, account, option, rows[option])) is not None:
                yield actual

    def offer(self, stage: live_tower.Stage, account: Account, option: Option, row: dict) -> Option | None:
        """Bind the law and order to the boards this wallet would actually install."""
        setup = option.setup
        assert isinstance(setup, Setup)
        if setup.boards is not None and setup.boards != account.boards:
            applied = self.apply(account, option)
            if applied is not None and applied[0].boards != setup.boards:
                boards = applied[0].boards
                key = (
                    stage.number,
                    boards,
                    option.song,
                    option.difficulty,
                    setup.leader,
                    setup.members,
                    row["objective"],
                )
                if key not in self.rescored:
                    self.rescored[key] = self._installed_row(stage, boards, row)
                corrected = self.rescored[key]
                if corrected is None:
                    return None
                row = corrected
                option = self._option(stage, row, boards)
        self.offered[stage.number, account.boards, option] = row
        return option

    def _installed_row(self, stage: live_tower.Stage, boards: Boards, row: Mapping) -> dict | None:
        state = thaw(boards)
        run = tower_mode.StageRun(self.tower, stage, self.min_chance)
        with self._part(stage, run, planned=False) as part:
            part.score_on(state, [(f"{row['song']}/{row['difficulty']}", row)])
            part.refine(list(run.rows.values()))
        able = [r for k, r in run.rows.items() if k not in run.work and r["tower"]["can_start"]]
        if not able:
            return None
        best = max(able, key=lambda r: r["tower"]["chance"])
        return {**best, **stated(best, state)}

    def apply(self, account: Account, option: Option) -> tuple[Account, Cost] | None:
        return install(account, option.setup, *self._market(), **self._levers)  # type: ignore[arg-type]

    def row_for(self, stage: live_tower.Stage, account: Account, option: Option) -> dict:
        """The row of a way `options` gave for `stage` from `account`: a `/api/tower/run` row, to show as
        one. Its `cost` is of going there from `account`, not from the account as captured, and a team
        on the boards `account` has costs nothing. Where those are not the captured ones the row states
        them whole (`common_board`), so its detail is of the same boards. KeyError when the way is not
        one of those. ValueError when `account` cannot pay it."""
        row = dict(self.offered[stage.number, account.boards, option])
        row.pop("cost", None)
        boards = option.setup.boards  # type: ignore[attr-defined]
        if boards is not None and boards != account.boards:
            prices, groups = self._market()
            paid = bill(account, boards, prices, groups, **self._levers)
            if paid is None:
                raise ValueError("the account cannot pay this plan")
            row["cost"] = paid[1]
        return row

    @property
    def _levers(self) -> dict[str, bool]:
        return {"refunds": not self.assumptions.no_refund, "limited": not self.assumptions.infinite}

    def _market(self) -> tuple[Mapping, Mapping | None]:
        """What each board node costs, and the Connect cards that are interchangeable."""
        import row_detail  # noqa: PLC0415
        from hbweb import basis, boardplan  # noqa: PLC0415

        prices = row_detail._account_holdings()[0]
        return prices, boardplan.connect_groups(basis.load_precompute(), self.assumptions)

    def _opts(self, stage: live_tower.Stage) -> dict[str, Any]:
        bonus = stage.formation
        return {
            "tower": self.tower,
            "stage": stage,
            "charts": self.charts[stage.number],
            "min_chance": self.min_chance,
            "sort": "chance",
            "top": self.limit,
            "basis": "account",
            "assumptions": self.assumptions,
            "filters": self.filters,
            "play": (*ondemand.without_formation(self.play), *([bonus] if bonus else [])),
        }

    def run_of(self, stage: live_tower.Stage) -> tower_mode.StageRun:
        """The stage's search, from the account as it is."""
        from hbweb import tower  # noqa: PLC0415

        if stage.number not in self.runs:
            self.runs[stage.number] = tower.search_stage(
                self._opts(stage), self.emit, self.cancel, engine_for=self.engine_for
            )
            discard_unscored(self.runs[stage.number])
        return self.runs[stage.number]

    def _ways(self, stage: live_tower.Stage, account: Account) -> list[Option]:
        run = self.run_of(stage)
        rows = self._picked(stage, run)
        out: dict[Option, dict] = {}
        planned = [r for r in rows if tower_mode.row_key(r) in run.boards]
        stands = [r for r in rows if tower_mode.row_key(r) not in run.boards]
        if account.boards != self.start:
            stands = self._on(stage, account, rows)
        for row in stands:
            out[self._option(stage, row, None)] = dict(row)
        for row in planned:
            out[self._option(stage, row, freeze(run.boards[tower_mode.row_key(row)]))] = dict(row)
        self.rows[stage.number, account.boards] = out
        return sorted(out, key=lambda o: tower_mode.order_key(out[o], "chance", self.min_chance))

    def _picked(self, stage: live_tower.Stage, run: tower_mode.StageRun) -> list[Mapping]:
        """The stage's varied rows, on the full law: working one out again can change which they are,
        and one that has none is not among them."""
        while True:
            rows = varied([r for k, r in run.rows.items() if k not in run.stuck], self.min_chance, self.limit)
            coarse = [r for r in rows if tower_mode.row_key(r) in run.work]
            if not coarse:
                return rows
            boards = tower_mode.row_key(coarse[0])[-1]
            with self._part(stage, run, planned=boards != "as_is") as part:
                part.refine(coarse)

    @contextlib.contextmanager
    def _part(
        self, stage: live_tower.Stage, run: tower_mode.StageRun, *, planned: bool
    ) -> Iterator[tower_mode._Part]:
        """The search of `stage` on its engine, on planned boards or on those there are, to score in."""
        from hbweb import tower  # noqa: PLC0415

        opts = self._opts(stage)
        if not planned:
            opts["assumptions"] = tower.as_they_are(self.assumptions)
        eng = (self.engine_for or tower._engine)(opts)
        before = len(run.failed)
        try:
            yield tower_mode._Part(
                run, opts["charts"], self.filters, opts["assumptions"], eng, self.emit, self.cancel
            )
        finally:
            eng.release()
            discard_unscored(run, before)

    def _option(self, stage: live_tower.Stage, row: Mapping, boards: Boards | None) -> Option:
        t = row["tower"]
        tails = {stage.clear_score: t["chance"], **{a["clear_score"]: a["chance"] for a in t["ahead"]}}
        return Option(
            row["song"],
            row["difficulty"],
            Setup(row["leader"], tuple(row["members"]), boards),
            ScoreTails(tuple(sorted(tails.items()))),
            t["can_start"],
        )

    def _on(self, stage: live_tower.Stage, account: Account, rows: Sequence[Mapping]) -> list[Mapping]:
        """The teams of `rows` on the boards `account` has, each on its own chart: those that can end
        in a route on the full law, and every one stating its boards."""
        fresh = tower_mode.StageRun(self.tower, stage, self.min_chance, top=self.limit)
        state = thaw(account.boards)
        with self._part(stage, fresh, planned=False) as part:
            part.score_on(state, [(f"{r['song']}/{r['difficulty']}", r) for r in rows])
            part.refine(
                [r for r in fresh.rows.values() if r["tower"]["chance"] >= self.min_chance - COARSE_ERROR]
            )
        return [
            {**r, **stated(r, state)}
            for r in fresh.ranked()[0]
            if r["tower"]["can_start"] and tower_mode.row_key(r) not in fresh.stuck
        ]


def stated(row: Mapping, state: Mapping[str, Mapping]) -> dict[str, Any]:
    """What a row on the boards of `state` carries for its detail to be of them: a setup stated whole,
    as a row on one setup for every song does (`common_board.payload`)."""
    team = {"chr-" + c.split("-")[1] for c in (row["leader"], *row["members"])}
    return {
        "refined": "common",
        "common_board": {
            "team": {c: state.get(c) or {"nodes": [], "slots": {}} for c in sorted(team)},
            "bench_slots": {c: dict(v.get("slots") or {}) for c, v in state.items() if c not in team},
            "bench_nodes": {c: list(v.get("nodes") or ()) for c, v in state.items() if c not in team},
            "counts": {},
        },
    }
