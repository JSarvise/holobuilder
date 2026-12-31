"""A team's boards and Connect cards bought at once from exact tables, for one chart.

`joint_plan.Planner` climbs from the account's own boards with integer programs. Here what each branch of a
board can give is a table (`kernel/teambuy.c`), the exact score is a product of a few sums of node amounts
(`kernel/score_factors.py`), and one search over the tables buys every board and deals every card, in a
twentieth of the time. The plan that comes out is held to the same standard as any other: the exact scorer
values it (`exact_exchange.ExactBoards`) and `joint_plan.check` goes over every rule of the request.

`Buyer` takes the planner's place in `board_plan_solver.solve_team_board` (`joint`). It buys without a price
on resets: a purchase starts from bare boards, and the nodes the account has go back wherever they cost the
plan nothing, in the place of a bought node that gives the same or beside them (`_kept`). A team, chart or
account the tables do not read raises `Declined`, and so does a plan that breaks a rule: the caller plans that
team with the joint planner. `Account` keeps what the teams of one account share.
"""

from __future__ import annotations

import copy
import heapq
import math
import threading
from collections.abc import Iterable, Mapping, Sequence
from types import SimpleNamespace
from typing import Any

import board_plan_fast as fast
import board_plan_solver as bps
import exact_exchange as ee
import joint_plan
import numpy as np
import teambuy as kernel
from board_curves import GREEN, ROOT, Sweep
from score_factors import Factors, Node, Unread, Walks

from hbuilder.domain.team import Team

SOCKET = {"B": "S-003", "Y": "S-004", "R": "S-002"}  # each arm's own, past the root
ARMS = "BYR"  # in the kernel's order, after the green one
COOLDOWNS = ("B-013", "B-020", "B-031")  # the order an arm's cooldown nodes are counted in
GENERATIONS = ("G-008", "G-011", "G-021")  # the green nodes that raise a generation, a bit each
CUBES = 20  # of the green material, a unit: every green node costs a multiple
GROUP_STEP = 25  # a generation node gives a multiple of this
CARD_REACH = 0.35  # of a leader's skill effect up, about what a card in her root or red socket reaches
SKILL_STEP = 0.2  # between the two skill effects a vector's W is worked out at
POWER_GUESS = 1.1  # of the bare power: where the first purchase takes its logarithms
# By the Expected the purchase needs the activation rates the plan will play with: it starts at RATE for every
# ACTIVE and is made PASSES times, each at the rates of the plan before
RATE, PASSES = 0.2, 3
# From a finished plan (`first`), one more purchase per ACTIVE with its rate moved to the other of these two
# ends, and, where one of them is better, TURNED - 1 more from there
LOW_RATE, HIGH_RATE, HALF_RATE, TURNED = 0.4, 0.56, 0.5, 3
# The reduced cost within which the joint purchase from a finished plan moves a column (`joint_plan.climb`'s
# `wider`): the plan from the tables is closer to the best than the joint planner's own, and a third of its
# `joint_plan.WIDER` finds the same
CHECKED = 100.0
MOST_ARMS = 100  # the arms' tables an account keeps, the last ones used


class Declined(ValueError):
    """The tables do not read this team or request, or the plan they bought breaks a rule of it."""


class _Shape:
    """An arm's nodes in the kernel's order."""

    def __init__(self, near: Mapping[str, Iterable[str]], nodes: Sequence[str]) -> None:
        sweep = Sweep(near, nodes)
        self.order = sweep.order
        self.at = {n: i for i, n in enumerate(sweep.order)}
        self.held = kernel.Sweep(sweep.start, sweep.prev, sweep.last)


class Account:
    """What the purchases of one account share, whatever the team and the chart: the arms' shapes and tables, what
    each class of Connect card reaches from each socket, and the boards off a team as the scorer reads them.

    One purchase at a time uses it (`lock`): the kernel writes the tables as it reads them."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self._shapes: dict[tuple, _Shape] = {}
        self._arms: dict[tuple, kernel.Arm | kernel.Green] = {}
        self._reach: dict[tuple, np.ndarray] = {}
        # a holomem's board as the leaf reads it, by its nodes (None: as captured)
        self._bench: dict[tuple[str, tuple[str, ...] | None], dict] = {}
        self._fixed: dict[tuple, dict] = {}  # `board_plan_fast._Static`'s boards, by what they depend on
        self._shared: SimpleNamespace | None = None
        # the classes of the cards that can move: `(area, permil, cards)`, the first no card at all
        self.classes: list[tuple[str | None, int, list[str]]] = []

    def static(self, plan) -> SimpleNamespace:
        """`board_plan_fast._Static`'s boards for the plan, each made once per account. Their node values are not
        the plan's: nothing here nor `joint_plan.check` reads them."""
        chars = [c for c in plan.all_chars if plan.graphs.get(c)]
        keys = {c: (c, c in plan.bench_set, plan.points.get(c)) for c in chars}
        new = [c for c in chars if keys[c] not in self._fixed]
        if new:
            some = copy.copy(plan)
            some.all_chars = new
            made = fast._Static(some)
            self._fixed.update((keys[c], made.boards[c]) for c in new)
        return SimpleNamespace(root=ROOT, boards={c: self._fixed[keys[c]] for c in chars})

    def like(self, boards: Mapping[str, Iterable[str]], team: set[str]) -> SimpleNamespace | None:
        """What `ExactBoards` may take from another team's (its `like`): the boards off the team and the cards."""
        import materials_plan  # noqa: PLC0415

        if self._shared is None:
            return None
        captured = materials_plan._read("board_state.json")
        want: dict[str, tuple[str, ...] | None] = dict.fromkeys(captured)
        want.update((c, tuple(sorted(nodes))) for c, nodes in boards.items() if c not in team)
        bench: dict = {}
        for c, nodes in sorted(want.items()):
            rows = self._bench.get((c, nodes))
            if rows is None:
                state = dict(captured.get(c, {}))
                if nodes is not None:
                    state["nodes"] = list(nodes)
                rows = self._bench[c, nodes] = materials_plan.bench_of({c: state})
            bench.update(rows)
        return SimpleNamespace(bench=bench, **vars(self._shared))

    def begin(self, exact: ee.ExactBoards) -> None:
        """Take what no team changes from the first team's scorer, before it holds any card."""
        if self._shared is not None:
            return
        from hbuilder.domain.board_plan import PlanCache  # noqa: PLC0415

        tree = exact.leaf.skilltree
        area = {c: tree["connect"][tree["card_connect"][c]]["area"] for c in exact.cards}
        kinds: dict[tuple[str, int], list[str]] = {}
        for cards in exact.by_kind.values():
            for card in cards:
                kinds.setdefault((area[card], int(exact.cards[card][1])), []).append(card)
        self.classes = [(None, 0, []), *((a, p, sorted(cards)) for (a, p), cards in sorted(kinds.items()))]
        if len(self.classes) > kernel.CLASSES:
            raise Declined(f"{len(self.classes)} classes of Connect card")
        self.lifts = np.array([permil for _area, permil, _cards in self.classes]) / 1000.0
        self.model = {m["chr"]: m["model"] for m in tree["members"]}
        self.places, self.extents = tree["models"], tree["extents"]
        self._shared = SimpleNamespace(
            parsed=PlanCache((), 0.0, 0.0), kind=exact.kind, by_kind=exact.by_kind, kinds=exact.kinds
        )

    def covered(self, model: str, socket: str, area: str) -> set[tuple[int, int]]:
        """The places a card of that shape reaches from the socket."""
        x, y = self.places[model][socket]
        return {(x + dx, y + dy) for dx, dy in self.extents[area]}

    def shape(self, letter: str, near: Mapping[str, Iterable[str]], nodes: Sequence[str]) -> _Shape:
        key = letter, tuple(nodes)
        if key not in self._shapes:
            self._shapes[key] = _Shape(near, nodes)
        return self._shapes[key]

    def reach(self, model: str, shape: _Shape, socket: str) -> np.ndarray:
        """Whether each class (row) reaches each node of the arm (column) from the socket."""
        key = model, id(shape), socket
        got = self._reach.get(key)
        if got is None:
            place = self.places[model]
            got = np.zeros((len(self.classes), len(shape.order)), bool)
            for c, (area, _permil, _cards) in enumerate(self.classes):
                if area is not None:
                    some = self.covered(model, socket, area)
                    got[c] = [tuple(place[n]) in some for n in shape.order]
            self._reach[key] = got
        return got

    def trim(self) -> None:
        """Drop the arms' tables past `MOST_ARMS`, the longest unused first."""
        for key in list(self._arms)[: max(0, len(self._arms) - MOST_ARMS)]:
            del self._arms[key]

    def arm(
        self,
        letter: str,
        model: str,
        shape: _Shape,
        points: np.ndarray,
        units: np.ndarray,
        base: np.ndarray,
        flat: np.ndarray,
        must: np.ndarray,
        more: np.ndarray | None,
        room: int,
    ) -> Any:
        """The arm's table, from those kept or made. `base`: what each node gives with no card; `flat`: the amount
        a card's lift rounds up on, per node (0: none); `more`: a second amount per node, of this team alone, whose
        arm is not kept and holds no more than `room` points."""
        key = letter, model, id(shape), *(a.tobytes() for a in (points, base, flat, must))
        got = self._arms.pop(key, None) if more is None else None
        if got is None:
            got = self._made(letter, model, shape, points, units, base, flat, must, more, room)
        if more is None:
            self._arms[key] = got
        return got

    def _made(self, letter, model, shape, points, units, base, flat, must, more, room):
        gain = np.tile(self.lifts[:, None], (1, len(base)))
        some = flat > 0
        if some.any():
            raised = np.ceil(flat[some] * (1 + self.lifts[:, None]) - 1e-9) - flat[some]
            gain[:, some] = raised / flat[some]
        root = np.where(self.reach(model, shape, ROOT), gain, 0) * base
        if letter == "G":
            mark = [1 << GENERATIONS.index(n) if n in GENERATIONS else 0 for n in shape.order]
            return kernel.Green(shape.held, int(points.sum()), points, units, base, root, mark, must)
        socket = SOCKET[letter]
        own = np.zeros((len(self.classes), len(base)))
        if socket in shape.at:
            own = np.where(self.reach(model, shape, socket), gain, 0) * base
        top = int(points.sum()) if more is None else min(int(points.sum()), room)
        arm = kernel.Arm(shape.held, top, shape.at.get(socket, -1), points, units, base, root, own, must)
        if more is not None:
            lift = self.lifts[:, None] * more
            sides = [
                np.where(self.reach(model, shape, x), lift, 0) if x in shape.at else np.zeros_like(lift)
                for x in (ROOT, socket)
            ]
            arm.more(more, *sides)
        return arm


# the one account whose tables this process keeps, and what its files and its leaf's cards said
_KEPT: list = [None, None]


def account(leaf) -> Account:
    """The `Account` of `leaf`: the one kept while the files still say what they said when the leaf was read
    from them (`RefineContext.made_from`) and its Connect cards lift as much (a request may put every card at
    another Bloom), or one of its own for a leaf that says nothing or is older."""
    import materials_plan  # noqa: PLC0415

    stamp = getattr(leaf, "made_from", None)
    if stamp is None or tuple(stamp) != materials_plan._plan_stamp():
        return Account()
    areas, shapes = leaf.skilltree["card_connect"], leaf.skilltree["connect"]
    cards = sorted((leaf.connect_cards or {}).items())
    key = tuple(stamp), tuple([(card, says, shapes[areas[card]]["area"]) for card, says in cards])
    if _KEPT[0] != key:
        _KEPT[:] = key, Account()
    return _KEPT[1]


class Buyer:
    """The plan of one team on one chart of `leaf`, as `joint_plan.Planner`: called with the plan's inputs it
    returns the whole plan (`{chr: {nodes, slots}}`), `value` its exact score and `deal` its cards.

    `first` (a `common_board.payload`): the team's finished plan. By the Expected the purchase goes on from its
    activation rates. It ends, by either, in the joint planner's from the best plan found (`joint_plan.climb`'s
    `wider`), and what that serves with as many of the account's own nodes as its points allow (`_tied`)."""

    # `board_plan_solver.solve_team_board` leaves out what only a purchase at node values reads
    by_tables = True

    def __init__(
        self,
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id: str,
        member_ids: Sequence[str],
        chart,
        *,
        by_max: bool,
        flow: bool = True,
        first: Mapping | None = None,
    ) -> None:
        self.leaf, self.by_id, self.tree_for, self.budget_for = leaf, by_id, tree_for, budget_for
        self.ids = (leader_id, *member_ids)
        self.chart, self.by_max, self.flow, self.first = chart, by_max, flow, first
        self.by_tables = first is None
        self.account = account(leaf)
        self.value: float | None = None
        self.deal: dict = {}

    def __call__(self, plan) -> dict | None:
        if plan.max_resets is not None or plan.reset_penalty or plan.constrained:
            raise Declined("the tables put no price on a reset and hold no node")
        given, plan = plan, _fresh(plan)
        try:
            with self.account.lock:
                whole, deal = self._bought(plan)
        except (Unread, kernel.Unread) as exc:
            raise Declined(str(exc)) from exc
        self.deal = deal
        if self.first is not None:
            whole = self._tied(*self._climbed(_fresh(given), whole))
        return {
            c: {"nodes": list(v["nodes"]), "slots": {s: k for (cc, s), k in self.deal.items() if cc == c}}
            for c, v in whole.items()
        }

    def _climbed(self, plan, whole: dict) -> tuple[dict, float]:
        """One joint purchase from the plan, and its exact score: `value` and `deal` become its own."""
        import materials_plan  # noqa: PLC0415

        state = materials_plan._read("board_state.json")
        q = joint_plan.JointPolish(
            plan, self.exact, state, self.chart.singers or (), self.flow, by_max=self.by_max
        )
        top = joint_plan.climb(q, plan, self.exact, whole, self.deal, plan.max_resets, wider=CHECKED)
        if top is None:
            raise Declined("the plan has no score")
        self.value, self.deal = float(top[1]), dict(top[3])
        return top[2], self.value

    def scored(self, whole: Mapping, deal: Mapping) -> float:
        """The exact score of a plan."""
        handle = self.exact.handle(whole, self.exact.pinned(whole, deal))
        if handle is None:
            raise Declined("the plan has no score")
        with handle:
            if handle.state is None:
                raise Declined("the plan has no score")
            return float(handle.state[0])

    # ------------------------------------------------------------------ the purchases
    def _bought(self, plan) -> tuple[dict, dict]:
        """The best plan the tables give: `({chr: {nodes}}, {(chr, socket): card})`; `value`, its exact score."""
        acc, by_id = self.account, self.by_id
        self.plan, self.static = plan, acc.static(plan)
        plan._fast_static = self.static  # what `joint_plan.check` reads of the boards
        start = {c: {"nodes": sorted(set(plan.owned.get(c) or ()) | {ROOT})} for c in plan.graphs}
        team = Team(leader=by_id[self.ids[0]], members=tuple(by_id[c] for c in sorted(self.ids[1:])))
        boards = {
            c: set(v["nodes"]) | set(self.static.boards[c]["nodes"] if c in self.static.boards else ())
            for c, v in start.items()
        }
        chars = {"chr-" + c.split("-")[1] for c in self.ids}
        like: Any = acc.like(boards, chars)
        self.exact = ee.ExactBoards(self.leaf, team, self.chart, self.tree_for, self.budget_for, boards, like)
        acc.begin(self.exact)
        self.exact.hold()
        acc.trim()
        self.factors = Factors(self.exact.program, self.exact.index)
        if self.first is not None and self.by_max:
            return self._stated(start)
        self._begin(start)
        if self.first is None:
            found = self._passes(1 if self.factors.fires else PASSES)
        else:
            found = self._turned(self._stated(start))
        self.sheets.clear()  # the arms of this team alone are given back
        whole, deal = self._kept(found[0]), found[1]
        self._check(whole, deal)
        self.value = self.scored(whole, deal)
        return whole, deal

    def _tied(self, whole: dict, before: float) -> dict:
        """The finished plan, worth `before`, with nodes of the account in the place of others that give the same.
        The exact scorer rounds, and may tell apart two nodes whose amounts are the same: the plan stays as it is
        if it loses."""
        same = self._kept(whole, self._worths(whole, self.deal))
        value = self.scored(same, self.deal)
        if value < before:
            return whole
        self._check(same, self.deal)
        self.value = value
        return same

    def _check(self, whole: Mapping, deal: Mapping) -> None:
        """Declines a plan that breaks a rule of the boards or the cards."""
        try:
            joint_plan.check(
                SimpleNamespace(exact=self.exact), self.plan, self.plan.max_resets, [], whole, deal
            )
        except joint_plan.IllegalPlan as exc:
            raise Declined(f"the plan breaks a rule: {exc}") from exc

    def _stated(self, start: Mapping) -> tuple[dict, dict]:
        """The finished plan (`first`)."""
        import materials_plan  # noqa: PLC0415

        from hbuilder.solver import common_board  # noqa: PLC0415

        assert self.first is not None
        whole = {**start, **materials_plan.stated_nodes(self.first)}
        return whole, dict(common_board.from_payload(self.first).deal)

    def _passes(self, times: int) -> tuple[dict, dict]:
        """The best of `times` purchases, each at the activation rates of the one before."""
        self.counts = [2 if self.team.b[i].digit >= 0 else 0 for i in range(len(self.chars))]
        actives = len(self.factors.cooldowns)
        found = self._purchases([0.0 if self.factors.fires else RATE] * actives, times)
        return found[0] if len(found) == 1 else self._best(found)[1]

    def _turned(self, plan: tuple[dict, dict]) -> tuple[dict, dict]:
        """The best plan from that one on. The passes settle on which ACTIVEs get the activation rate, and that
        depends on where they start: one purchase with each ACTIVE's rate moved to the other end, and more from
        the best of those."""
        timed = [self.team.b[i].digit >= 0 for i in range(len(self.chars))]
        held = [sum(n in plan[0][c]["nodes"] for n in COOLDOWNS) for c in self.chars]
        self.counts = [k if moves else 0 for k, moves in zip(held, timed, strict=True)]
        value = self.scored(*plan)
        now = self._rates(*plan)
        low, high = min(LOW_RATE, *now), max(HIGH_RATE, *now)
        found: list = []
        for i, rate in enumerate(now):
            found += self._purchases([*now[:i], high if rate < HALF_RATE else low, *now[i + 1 :]], 1)
        best, other = self._best(found)
        if best > value:
            found += self._purchases(self._rates(*other), TURNED - 1)
        best, other = self._best(found)
        return other if best > value else plan

    def _best(self, plans: Sequence[tuple[dict, dict]]) -> tuple[float, tuple[dict, dict]]:
        """The plan of highest exact score, the first on a tie, with it."""
        values = [self.scored(*plan) for plan in plans]
        top = max(values)
        return top, plans[values.index(top)]

    def _purchases(self, rates: Sequence[float], times: int) -> list[tuple[dict, dict]]:
        """`times` purchases, the first at the activation rates `rates` and each other at those of the plan before,
        from its cooldown nodes."""
        t, out = self.team, []
        for _time in range(times):
            if self.plan.should_stop is not None and self.plan.should_stop():
                raise bps.PlanStopped("the search was cancelled")
            for a, rate in enumerate(rates):
                t.rate0[a] = rate
            walks = Walks(self.factors, self.cooldowns, np.array(rates), t.s0)
            slope = np.zeros(len(walks.w))
            t.walk = kernel.address(walks.walk)
            t.moves, t.notes, t.unit = walks.moves.ctypes.data, walks.notes, walks.BIG
            t.w, t.slope = walks.w.ctypes.data, slope.ctypes.data
            bought = kernel.buy(t, self.factors.p0 * POWER_GUESS, self.counts)
            if bought is None:
                raise Declined("no purchase within the points and materials")
            t.s0 = bought.skill
            t.s1 = t.s0 + SKILL_STEP if self.most_skill else t.s0
            out.append(self._read(bought))
            if not self.factors.fires:
                rates = self._rates(*out[-1])
                self.counts = list(bought.k[: len(self.chars)])
        return out

    # ------------------------------------------------------------------ the kernel's input
    def _begin(self, start: Mapping) -> None:
        """The structure the purchases are made on: every board with its arms' tables."""
        f, boards, acc = self.factors, self.static.boards, self.account
        worth: dict[str, dict[tuple[str, str], float]] = {c: {} for c in boards}
        off = {(c, n) for c, v in start.items() if c not in boards for n in v["nodes"]}
        for kind, amounts in (("power", f.power), ("yellow", f.yellow), ("skill", f.skill)):
            for (c, n), value in amounts.items():
                if c in worth:
                    if value:
                        worth[c][kind, n] = value
                elif (c, n) in off:
                    raise Declined(f"a board off the plan counts: {c} {n}")
        cooled = self._cooled()
        self.lifted = self._lifted()
        letters = {c: self._letters(c, worth[c], c in cooled) for c in boards}
        self.chars = chars = sorted(boards, key=lambda c: (not letters[c], c))
        digits = [c for c in chars if c in cooled]
        slots = len(chars) + sum(map(len, letters.values()))
        if len(chars) > kernel.BOARDS or len(digits) > kernel.DIGITS or slots > kernel.SLOTS:
            raise Declined(f"{len(chars)} boards with {slots} sockets")
        if sum("Y" in v for v in letters.values()) > kernel.SINGERS:
            raise Declined("more boards with a song bonus than are weighed together")
        if not f.fires and f.leader and sum("R" in v for v in letters.values()) > 1:
            raise Declined("the red arms of two boards")
        self.team = t = kernel.Team()
        t.nb, t.nc, t.digits = len(chars), len(acc.classes), len(digits)
        t.armed = sum(bool(v) for v in letters.values())
        for i, (_area, _permil, cards) in enumerate(acc.classes):
            t.stock[i] = len(cards)
        t.cap, t.p0, t.p_real = f.cap, f.p0, f.p0
        groups = self._groups()
        self.sheets: dict[str, dict[str, Any]] = {}
        for i, c in enumerate(chars):
            b, board = t.b[i], boards[c]
            b.budget = board["budget"]
            if b.budget >= kernel.POINTS:
                raise Declined(f"{c}: a board of {b.budget} points")
            b.digit = digits.index(c) if c in digits else -1
            sheet = self.sheets[c] = {a: self._arm(c, a, worth[c]) for a in ("G", *letters[c])}
            if any(arm.top >= kernel.POINTS for arm, _shape in sheet.values()):
                raise Declined(f"{c}: a branch of {kernel.POINTS} points")
            if c in cooled and sheet["B"][0].counts != len(COOLDOWNS):
                raise Declined(f"{c}: a cooldown node that cannot be bought")
            b.green = sheet["G"][0].handle
            for j, a in enumerate(ARMS):
                b.arm[j] = sheet[a][0].handle if a in sheet else None
            for g, some in enumerate(groups):
                for held in range(8):
                    gives = (some.get((c, n), 0.0) for x, n in enumerate(GENERATIONS) if held >> x & 1)
                    b.group[held][g] = sum(gives)
        units = sum(sheet["G"][0].units for sheet in self.sheets.values())
        wallet = self.plan.wallet
        t.units = units if wallet is None else min(units, int(wallet[GREEN]) // CUBES)
        self._set_vectors(digits, cooled)
        self._set_actives()

    def _cooled(self) -> dict[str, set[str]]:
        """The cooldown nodes that move an ACTIVE, by holomem."""
        out: dict[str, set[str]] = {}
        for c, n in (key for amounts in self.factors.cooldowns for key in amounts):
            if n not in COOLDOWNS:
                raise Declined(f"a cooldown node of another place: {c} {n}")
            out.setdefault(c, set()).add(n)
        return out

    def _lifted(self) -> dict[str, dict[str, float]]:
        """By the Expected, the nodes of each holomem that raise her own ACTIVE's activation rate."""
        f = self.factors
        out: dict[str, dict[str, float]] = {}
        if f.fires:
            return {}
        for amounts in f.rates:
            for (c, n), value in amounts.items():
                if n[0] != "B":
                    raise Declined(f"an activation rate node of another place: {c} {n}")
                out.setdefault(c, {})[n] = value
        if len(f.leader) > 1 or any(n[0] != "R" for _c, n in f.leader):
            raise Declined(f"the leader's rate nodes: {sorted(f.leader)}")
        return out

    def _letters(self, c: str, worth: Mapping[tuple[str, str], float], cooled: bool) -> list[str]:
        """The arms of the board that give something, beside the green one."""
        kinds = {(kind, n[0]) for kind, n in worth}
        if kinds - {("power", "G"), ("power", "B"), ("yellow", "Y"), ("skill", "R"), ("power", "R")}:
            raise Declined(f"{c}: {sorted(kinds)}")
        leads = not self.factors.fires and any(c == k for k, _n in self.factors.leader)
        some = {
            "B": ("power", "B") in kinds or cooled or c in self.lifted,
            "Y": ("yellow", "Y") in kinds,
            "R": ("skill", "R") in kinds or ("power", "R") in kinds or leads,
        }
        return [a for a in ARMS if some[a]]

    def _groups(self) -> list[dict[Node, float]]:
        """What each set of members gets from the generation nodes, the members who get the same together."""
        f, t = self.factors, self.team
        found: list[dict[Node, float]] = []
        members: list[int] = []
        for amounts in f.group:
            if not amounts:
                continue
            if amounts in found:
                members[found.index(amounts)] += 1
            else:
                found.append(amounts)
                members.append(1)
        given = [(n, value) for amounts in found for (_c, n), value in amounts.items()]
        if (
            f.group_cap >= GROUP_STEP * kernel.PLACES
            or f.group_cap % GROUP_STEP
            or any(n not in GENERATIONS or v % GROUP_STEP for n, v in given)
        ):
            raise Declined("generation nodes of another place or size")
        t.ng, t.group_cap, t.group_step = len(found), f.group_cap, GROUP_STEP
        for g, n in enumerate(members):
            t.group_worth[g] = 3 * f.up * n  # the three stats of each
        return found

    def _set_vectors(self, digits: Sequence[str], cooled: Mapping[str, set[str]]) -> None:
        """What each vector of cooldown nodes (0 to 3 of each board, the first board the slowest) shortens
        every ACTIVE's cooldown by, and the skill effects W is worked out at."""
        t, f = self.team, self.factors
        names = [[(c, n) for n in COOLDOWNS if n in cooled[c]] for c in digits]
        vectors = 4 ** len(digits)
        counts = np.arange(vectors)[:, None] >> (2 * (len(digits) - 1 - np.arange(len(digits)))) & 3
        self.cooldowns = np.zeros((vectors, len(f.cooldowns)))
        for a, amounts in enumerate(f.cooldowns):
            for d, keys in enumerate(names):
                held = np.cumsum([0.0, *(amounts.get(key, 0.0) for key in keys)])
                if len(held) != len(COOLDOWNS) + 1:
                    raise Declined("a board with other cooldown nodes")
                self.cooldowns[:, a] += held[counts[:, d]]
        self.most_skill = sum(f.skill.values()) * (1 + float(self.account.lifts.max()) * CARD_REACH)
        t.s0 = 0.9 * self.most_skill
        t.s1 = t.s0 + SKILL_STEP if self.most_skill else t.s0

    def _set_actives(self) -> None:
        """By the Expected: which board's blue arm raises each ACTIVE's rate, and the leader's own rate node."""
        t, f = self.team, self.factors
        t.expected, t.actives, t.lead_node = not f.fires, len(f.cooldowns), -1
        for a, amounts in enumerate(f.rates):
            c = next((key[0] for key in amounts), None)
            t.blue_of[a] = self.chars.index(c) if c in self.chars and not f.fires else -1
        for (c, n), value in () if f.fires else f.leader.items():
            t.lead_node, t.lead_rate = self.sheets[c]["R"][1].at[n], value

    def _arm(self, c: str, letter: str, worth: Mapping[tuple[str, str], float]) -> tuple[Any, _Shape]:
        """The arm of holomem `c` as the kernel takes it, with its nodes' order."""
        acc, board = self.account, self.static.boards[c]
        part = [
            n
            for n in board["nodes"]
            if (n[0] == letter or n == SOCKET.get(letter)) and n not in board["fix0"]
        ]
        shape = acc.shape(letter, board["adj"], part)
        order = shape.order
        kind = "yellow" if letter == "Y" else "power"
        base = np.array([worth.get((kind, n), 0.0) for n in order])
        flat = np.zeros(len(order))
        if letter in "GR":
            flat[:] = [
                self.factors.flat.get((c, n), (0.0,))[0] if base[i] else 0.0 for i, n in enumerate(order)
            ]
        units = np.zeros(len(order), np.int32)
        if letter == "G":
            units[:] = [-(-board["mats"][n].get(GREEN, 0) // CUBES) for n in order]
        elif letter == "B":
            units[:] = [n in COOLDOWNS for n in order]
        more = None
        if letter == "B" and c in self.lifted:
            more = np.array([self.lifted[c].get(n, 0.0) for n in order])
        elif letter == "R":
            more = np.array([worth.get(("skill", n), 0.0) for n in order])
        points = np.array([board["pts"][n] for n in order], np.int32)
        must = np.array([n in board["fix1"] and n != ROOT for n in order], np.uint8)
        model, room = acc.model[c], board["budget"]
        return acc.arm(letter, model, shape, points, units, base, flat, must, more, room), shape

    # ------------------------------------------------------------------ the plan out of it
    def _read(self, bought: kernel.Plan) -> tuple[dict, dict]:
        """The purchase as `({chr: {nodes}}, {(chr, socket): card})`: each class's cards go to its slots in
        order, the last card first."""
        plan = self.plan
        whole = {
            c: {"nodes": [ROOT] if c in self.static.boards else sorted({*(plan.owned.get(c) or ()), ROOT})}
            for c in plan.graphs
        }
        left = [list(cards) for _area, _permil, cards in self.account.classes]
        deal: dict = {}
        for i, c in enumerate(self.chars):
            cls, sheet = bought.cls[i], self.sheets[c]
            green, shape = sheet["G"]
            bits = green.nodes(cls[0], bought.entry[i])
            nodes = {n for j, n in enumerate(shape.order) if bits >> j & 1} | {ROOT}
            put = {ROOT: cls[0]}
            for j, a in enumerate(ARMS, 1):
                if a not in sheet:
                    continue
                arm, shape = sheet[a]
                held = arm.nodes(cls[0], cls[j], bought.k[i] if a == "B" else 0, bought.p[i][j])
                nodes.update(n for n, some in zip(shape.order, held, strict=True) if some)
                put[SOCKET[a]] = cls[j]
            whole[c] = {"nodes": sorted(nodes)}
            for socket, k in put.items():
                if k and socket in nodes:
                    deal[c, socket] = left[k].pop()
        return whole, deal

    def _lifts(self, deal: Mapping, nodes: Iterable[Node]) -> dict[Node, float]:
        """What the cards of the deal multiply each of those nodes by, for the nodes they reach."""
        acc = self.account
        kind = {card: (area, permil) for area, permil, cards in acc.classes if area for card in cards}
        reached: dict[str, list[tuple[set, float]]] = {}
        for (c, socket), card in deal.items():
            area, permil = kind[card]
            reached.setdefault(c, []).append((acc.covered(acc.model[c], socket, area), 1 + permil / 1000))
        return {
            (c, n): by
            for c, n in nodes
            for some, by in reached.get(c, ())
            if tuple(acc.places[acc.model[c]][n]) in some
        }

    def _rates(self, whole: Mapping, deal: Mapping) -> list[float]:
        """What the boards of the plan add to each ACTIVE's activation rate."""
        f = self.factors
        lift = self._lifts(deal, [key for amounts in (*f.rates, f.leader) for key in amounts])
        held = {c: set(v["nodes"]) for c, v in whole.items()}

        def total(amounts: Mapping[Node, float]) -> float:
            return sum(v * lift.get((c, n), 1.0) for (c, n), v in amounts.items() if n in held.get(c, ()))

        lead = total(f.leader)
        return [total(amounts) + lead for amounts in f.rates]

    def _worths(self, whole: Mapping, deal: Mapping) -> dict[Node, tuple[float, ...]]:
        """What each node on one side alone, the account's or the plan's, gives under the cards of the deal: two that
        say the same are as good. A node that moves an ACTIVE's timing or rate, or holds a card, is not in it."""
        f = self.factors
        still = {key for amounts in (*f.cooldowns, *f.rates, f.leader, deal) for key in amounts}
        moved = {
            (c, n)
            for c, b in self.static.boards.items()
            for n in b["owned"].symmetric_difference(whole[c]["nodes"])
        }
        moved -= still
        lift = self._lifts(deal, moved)
        kinds = [amounts for amounts in (f.power, f.yellow, f.skill, *f.group) if amounts]
        out = {}
        for key in moved:
            by = lift.get(key, 1.0)
            if by != 1 and key[1][0] in "GR" and key in f.flat:
                flat = f.flat[key][0]
                by = math.ceil(flat * by - 1e-9) / flat
            out[key] = tuple([round(amounts[key] * by, 6) if key in amounts else 0.0 for amounts in kinds])
        return out

    def _kept(self, whole: Mapping, worths: Mapping[Node, tuple[float, ...]] | None = None) -> dict:
        """The plan with the account's own nodes back in it, as far as the points and materials allow and a path of
        held nodes reaches them, board by board and the cheapest first: a node off the plan is a reset. With `worths`
        (`_worths`), first in the place of a bought node, of any board, that gives the same; then over every board
        at once, first the one that takes the smallest part of what there is not enough of for all. A cooldown node
        of a member moves every ACTIVE's timing and stays out."""
        boards, wallet = self.static.boards, self.plan.wallet
        timed = {key for amounts in self.factors.cooldowns for key in amounts}
        held = {c: set(whole[c]["nodes"]) for c in boards}
        # a board's points under its holomem, beside the materials every board pays from
        left = {} if wallet is None else dict(wallet)

        def cost(c: str, n: str) -> dict[str, int]:
            points = {c: boards[c]["pts"][n]}
            return points if wallet is None else {**boards[c]["mats"][n], **points}

        for c, board in boards.items():
            points, prices = board["pts"], board["mats"]
            left[c] = board["budget"] - sum([points[n] for n in held[c]])
            for n in held[c] if wallet is not None else ():
                for what, k in prices[n].items():
                    left[what] -= k
        out = {(c, n) for c, b in boards.items() for n in b["owned"] - held[c] - b["fix0"]} - timed
        price = {key: cost(*key) for key in sorted(out)}
        bought: dict[tuple[float, ...], list[Node]] = {}
        wanted = {worths[key] for key in price if key in worths} if worths else set()
        for (c, n), gives in worths.items() if worths else ():
            if (
                gives in wanted
                and n in held[c]
                and n not in boards[c]["owned"]
                and n not in boards[c]["fix1"]
            ):
                bought.setdefault(gives, []).append((c, n))
        for some in bought.values():
            some.sort()

        def hold(key: Node) -> None:
            held[key[0]].add(key[1])
            for what, k in price.pop(key).items():
                left[what] -= k

        # whether nothing hangs from a bought node, while its board stays as it is
        free: dict[Node, bool] = {}
        moved = bool(bought)
        while moved:
            moved = False
            for key in [key for key in price if worths and worths.get(key) in bought]:
                c, n = key
                beside = [m for m in boards[c]["adj"][n] if m in held[c]]
                alike = bought[(worths or {})[key]] if beside else []
                lack = {what: k - left[what] for what, k in price[key].items() if k > left[what]}
                for given in alike:
                    on, off = given
                    back = cost(on, off) if lack else {}
                    if (on == c and beside == [off]) or any(
                        [back.get(what, 0) < k for what, k in lack.items()]
                    ):
                        continue
                    if given not in free:
                        free[given] = _joined(boards[on]["adj"], held[on], off)
                    if free[given]:
                        alike.remove(given)
                        held[on].remove(off)
                        for what, k in cost(on, off).items():
                            left[what] += k
                        hold(key)
                        free = {some: loose for some, loose in free.items() if some[0] not in (c, on)}
                        moved = True
                        break
        asked: dict[str, int] = {}
        for asks in price.values():
            for what, k in asks.items():
                asked[what] = asked.get(what, 0) + k
        short = {what: max(left[what], 1) for what, k in asked.items() if k > left[what]}

        place = {c: i for i, c in enumerate(boards)}

        def part(key: Node) -> tuple[float, float, Node]:
            if worths is None:
                return place[key[0]], boards[key[0]]["pts"][key[1]], key
            return (
                max([k / short[what] for what, k in price[key].items() if what in short], default=0.0),
                0,
                key,
            )

        # what cannot be paid now never can later, so each node waits only for a held one beside it
        near = [part((c, n)) for c, n in price if not held[c].isdisjoint(boards[c]["adj"][n])]
        heapq.heapify(near)
        while near:
            *_part, key = heapq.heappop(near)
            if key in price and all([left[what] >= k for what, k in price[key].items()]):
                hold(key)
                for m in boards[key[0]]["adj"][key[1]]:
                    if (key[0], m) in price:
                        heapq.heappush(near, part((key[0], m)))
        return {**whole, **{c: {"nodes": sorted(some)} for c, some in held.items()}}


def _joined(near: Mapping[str, Iterable[str]], nodes: set[str], but: str) -> bool:
    """Whether a path joins each of `nodes`, `but` aside, to the root without passing by it."""
    if sum([m in nodes for m in near[but]]) == 1:
        return True
    seen, todo = {ROOT, but}, [ROOT]
    while todo:
        new = [m for m in near[todo.pop()] if m in nodes and m not in seen]
        seen.update(new)
        todo += new
    return len(seen) == len(nodes)


def _fresh(plan) -> Any:
    """A copy of the plan's inputs without what another planner worked out on them."""
    out = copy.copy(plan)
    for name in ("_ctx", "_fast_static"):
        out.__dict__.pop(name, None)
    return out


def missing() -> str | None:
    """Why this process cannot buy from tables, or None."""
    return kernel.missing()
