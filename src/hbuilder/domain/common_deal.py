"""One Connect deal for every chart a team is ranked on: the common deal.

A deal puts each Connect card of the account in at most one socket, of the team's boards or the
bench's. Valued linearly at the team's board-off point (`board_node_values`), a card in a socket
is worth what the bought nodes its shape covers there are worth times its permil. Two kinds of
node behave differently over many charts:

- every node but a yellow is worth the same on every chart (a stat, a rate, a skill effect up,
  an activation rate), and a leader's singer-conditional red on the charts she sings;
- a yellow pays only on the charts whose cast sings it at its scope, and the song bonus of a
  chart is capped (`SONG_ALL_CAP_PERMIL`) per cast and singer type: per CONTEXT.

So over a set of charts grouped by context, with each context's share of the mean (its charts'
score once the song bonus is taken out, `solver.common_board.context_shares`), the deal's value is

    plain(z) + sum_k share_k * c * min(lift_k(z), room_k)

where `lift_k` is the permil the deal's cards add to the yellows context `k` pays, `room_k` what
its cap leaves above the yellows bought without Connect, and `c` the value of one permil of song
bonus (`overall_power * (1 + bonus) * K`, one constant for every board). That is a matching with
one concave cap per context. `solve` relaxes the caps with one multiplier `lam_k` in [0, 1] each:

    L(lam) = max_z [ plain(z) + sum_k share_k * c * lam_k * lift_k(z) ] + sum_k share_k * c * (1 - lam_k) * room_k

Because `min(a, b) <= lam * a + (1 - lam) * b`, every `L(lam)` is an upper bound of the linear
deal value (the BOUND reported), and the inner problem is one matching
(`board_plan._joint_matching_class`, the compiled one when loaded). With one context `lam` is the
yellow scale `board_plan._joint_assignment` bisects; here each context bisects its own. The deal
kept is the best one found by its capped linear value (`worth`); the gap to the bound is that of
the linear model only, not of the exact score, which only the scorer gives.
"""

from __future__ import annotations

import dataclasses
import functools
import math
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from hbuilder.domain.board import SONG_ALL_CAP_PERMIL, parse_effect_id
from hbuilder.domain.board_node_values import (
    all_fire_recipes,
    bench_node_values,
    bench_yellow_pays,
    compile_node_recipes,
    power_node_values,
    yellow_scope,
)
from hbuilder.domain.board_plan import (
    INCUMBENT_TIE,
    ROOT_NODE,
    SocketPlacement,
    SongCast,
    _effect_string_for,
    _env_kernel,
    _joint_matching_class,
    _placements_from_matched,
    model_for_character,
    pinned_sockets,
    unpinned_cards,
)
from hbuilder.domain.card import Card

SCOPES = ("solo", "group", "all")
# Rounds of the multipliers' bisection; a context's interval halves every round it binds
DEAL_ROUNDS = 16
# A lift counts as within its room up to this many permil (float sums of shape products)
ROOM_EPS = 1e-9
# Sweeps of `improve` over the rows (single moves, then swaps); and the least gain it keeps
IMPROVE_PASSES = 4
IMPROVE_EPS = 1e-9


def _chr(card: Card) -> str:
    return "chr-" + card.id.split("-")[1]


@dataclass(frozen=True)
class DealContext:
    """One chart context: its singers (chr ids; empty for a song of the whole cast), its singer
    type and its share of the mean."""

    singers: frozenset[str]
    scope: str
    share: float

    @functools.cached_property
    def _cast(self) -> SongCast:
        return SongCast(self.singers, self.scope)

    def pays(self, chr_id: str, scope: str) -> bool:
        """Whether this context's song bonus counts the `scope` yellows of `chr_id`'s board, as
        the scorer counts them (`BoardModel.song_score_bonus_for`; `bench_yellow_pays`)."""
        return bench_yellow_pays(scope, chr_id, self._cast)


@dataclass(frozen=True)
class DealProblem:
    """The deal's layout and linear values.

    `rows`: every open socket `(chr, socket)`; `groups`: the Connect cards as `(shape offsets,
    permil, id-sorted cards)`; `plain[i][j]`: what group `j` in row `i` adds through nodes worth
    the same on every chart of its kind (non-yellows, a leader's conditional reds already weighted
    by the shares of the contexts she sings); `lift[i][j]`: `{scope: permil}` it adds to that
    board's yellows of each scope; `covered[i][j]`: the bought nodes its shape covers there;
    `base`: `{(chr, scope): permil}` of the yellows bought without Connect; `contexts`; `unit`:
    `c`, the value of one permil of song bonus on one chart; `incumbent`: `(chr, socket) -> card`
    a tie keeps; `pinned`: `(chr, socket) -> card` held out of the deal (no row, no group), their
    yellow lift in `base`, and part of every deal `solve` returns."""

    rows: tuple[tuple[str, str], ...]
    groups: tuple[tuple[tuple[tuple[int, int], ...], int, tuple[str, ...]], ...]
    plain: tuple[tuple[float, ...], ...]
    lift: tuple[tuple[Mapping[str, float], ...], ...]
    covered: tuple[tuple[tuple[str, ...], ...], ...]
    base: Mapping[tuple[str, str], float]
    contexts: tuple[DealContext, ...]
    unit: float
    incumbent: Mapping[tuple[str, str], str]
    pinned: Mapping[tuple[str, str], str] = dataclasses.field(default_factory=dict)

    def rooms(self) -> list[float]:
        """Each context's room under its cap, in permil (the bought yellows it pays summed in
        `base` order)."""
        _by_key, by_ctx = _payers(self)
        out = []
        for k in range(len(self.contexts)):
            paid = set(by_ctx[k])
            bought = sum(p for key, p in self.base.items() if key in paid)
            out.append(max(0.0, SONG_ALL_CAP_PERMIL - bought))
        return out


@dataclass(frozen=True)
class DealResult:
    """`deal`: `{(chr, socket): card}`; `worth`: its capped linear value; `bound`: the least
    `L(lam)` seen, an upper bound of every deal's capped linear value; `lifts` / `rooms`: per
    context, in `problem.contexts` order; `rounds`: matchings solved."""

    deal: dict[tuple[str, str], str]
    worth: float
    bound: float
    lifts: tuple[float, ...]
    rooms: tuple[float, ...]
    rounds: int


def _yellow_of(
    skilltree: Mapping, node_id: str, chr_id: str, node_effect_ids: Mapping[str, list[str]]
) -> tuple[str, float] | None:
    """`(scope, permil)` of a yellow song-bonus node on `chr_id`'s board, None for any other."""
    scope = yellow_scope(skilltree, node_id, chr_id)
    if scope is None:
        return None
    effstr = _effect_string_for(skilltree, node_id, chr_id, node_effect_ids)
    try:
        effect = parse_effect_id(effstr, branch="Y") if effstr else None
    except Exception:  # noqa: BLE001 - an effect the scorer does not read pays nothing
        return None
    if effect is None or effect.kind != "song_score_bonus":
        return None
    return scope, effect.value * 1000.0


def _card_groups(connect_cards: Mapping[str, tuple[Sequence[Sequence[int]], int]]) -> tuple:
    grouped: dict[tuple, list[str]] = {}
    for card_id, (offsets, permil) in connect_cards.items():
        grouped.setdefault((tuple(tuple(o) for o in offsets), permil), []).append(card_id)
    return tuple(sorted(((o, p, tuple(sorted(ids))) for (o, p), ids in grouped.items()), key=lambda g: g[2]))


class _Account:
    """What a deal problem reads of the account's tables alone: each board's compiled nodes, its yellows
    and the nodes every card group covers in each of its sockets. Worked out once a board."""

    def __init__(self, skilltree: Mapping, node_effect_ids: Mapping, connect_cards: Mapping) -> None:
        self.asked = (skilltree, node_effect_ids, connect_cards)
        self.skilltree, self.node_effect_ids = skilltree, node_effect_ids
        self.nodes = {"nodes": skilltree["nodes"]}
        self.groups = _card_groups(unpinned_cards(connect_cards))  # type: ignore[arg-type]
        self._recipes: dict[str, tuple] = {}
        self._yellows: dict[tuple[str, str], tuple[str, float] | None] = {}
        self._sockets: dict[str, dict[str, tuple[tuple[str, ...], ...]]] = {}

    def recipes(self, chr_id: str) -> tuple:
        got = self._recipes.get(chr_id)
        if got is None:
            got = compile_node_recipes(self.node_effect_ids, self.nodes["nodes"], chr_id)
            self._recipes[chr_id] = got
        return got

    def yellow(self, node: str, chr_id: str) -> tuple[str, float] | None:
        key = (node, chr_id)
        if key not in self._yellows:
            self._yellows[key] = _yellow_of(self.skilltree, node, chr_id, self.node_effect_ids)
        return self._yellows[key]

    def sockets(self, chr_id: str) -> dict[str, tuple[tuple[str, ...], ...]]:
        """`{socket: the nodes under each group's shape there}`, sorted; empty for a board without a root."""
        got = self._sockets.get(chr_id)
        if got is None:
            model = (self.skilltree.get("models", {}) or {}).get(
                model_for_character(self.skilltree, chr_id) or "", {}
            )
            got = {}
            if ROOT_NODE in model:
                node_at = {tuple(p): n for n, p in model.items()}
                for socket in sorted(s for s in model if s.startswith("S")):
                    x, y = model[socket]
                    got[socket] = tuple(
                        tuple(node for dx, dy in offsets if (node := node_at.get((x + dx, y + dy))))
                        for offsets, _permil, _ids in self.groups
                    )
            self._sockets[chr_id] = got
        return got


@dataclass
class _Board:
    """One board of a deal problem, with the nodes bought on it: its non-yellow nodes' values, its bought
    yellows, their permil by scope and, per socket, the row of every card group (`DealProblem`)."""

    values: Mapping[str, float]
    selected: frozenset[str]
    yellows: Mapping[str, tuple[str, float]]
    base: Mapping[tuple[str, str], float]
    rows: dict[str, tuple] = dataclasses.field(default_factory=dict)


class _TeamPoint:
    """The boards of one team valued at one point (`deal_problem`'s arguments of the same names), kept
    while its deals are solved one after another: they differ in the shares and in few boards."""

    def __init__(self, account: _Account, asked: tuple, leader: Card, members: tuple[Card, ...]) -> None:
        self.account, self.asked, self.leader, self.members = account, asked, leader, members
        self._values: dict[tuple, dict[str, float]] = {}
        self._boards: dict[tuple, _Board] = {}

    def of(self, account: _Account, asked: tuple, leader: Card, members: tuple[Card, ...]) -> bool:
        return (
            self.account is account
            and self.asked == asked
            and self.leader is leader
            and len(self.members) == len(members)
            and all(a is b for a, b in zip(self.members, members))
        )

    def _node_values(self, chr_id: str, own: Card | None, is_leader: bool, sings: float) -> dict:
        """The board's nodes but the yellows: `own`'s on a team board (the leader's with `sings`, the
        share of the charts her conditional reds pay on), a bench board's without a card."""
        account = self.account
        overall_power, bonus_permil, k_constant, active_pool_rate, all_fire = self.asked
        recipes = account.recipes(chr_id)
        if all_fire:
            recipes = all_fire_recipes(recipes)
        common = dict(
            member_cards=self.members,
            bonus_permil=bonus_permil,
            overall_power=overall_power,
            k_constant=k_constant,
            skilltree=account.nodes,
            model_id="",
            own_chr=chr_id,
            recipes=recipes,
        )
        if own is None:
            bench = bench_node_values(account.node_effect_ids, cast=None, **common)  # type: ignore[arg-type]
            return {n: v for n, v in bench.items() if account.yellow(n, chr_id) is None}
        common.update(is_leader=is_leader, own_card=own, active_pool_rate=active_pool_rate, song_scope="solo")
        off = power_node_values(account.node_effect_ids, singer_weight=0.0, **common)  # type: ignore[arg-type]
        on = (
            power_node_values(account.node_effect_ids, singer_weight=1.0, **common)  # type: ignore[arg-type]
            if is_leader
            else off
        )
        return {
            n: off.get(n, 0.0) + sings * (on.get(n, 0.0) - off.get(n, 0.0))
            for n in set(off) | set(on)
            if account.yellow(n, chr_id) is None
        }

    def board(
        self, chr_id: str, selected: frozenset[str], own: Card | None, is_leader: bool, sings: float
    ) -> _Board:
        valued = (chr_id, None if own is None else own.id, is_leader, sings if is_leader else 0.0)
        got = self._boards.get((valued, selected))
        if got is None:
            values = self._values.get(valued)
            if values is None:
                values = self._values[valued] = self._node_values(chr_id, own, is_leader, sings)
            yellows: dict[str, tuple[str, float]] = {}
            base: dict[tuple[str, str], float] = {}
            for n in sorted(selected):
                y = self.account.yellow(n, chr_id)
                if y is not None:
                    yellows[n] = y
                    base[(chr_id, y[0])] = base.get((chr_id, y[0]), 0.0) + y[1]
            got = self._boards[(valued, selected)] = _Board(values, selected, yellows, base)
        return got

    def row(self, chr_id: str, board: _Board, socket: str) -> tuple:
        """`(plain, lift, covered)` of every card group in `socket` (`DealProblem`)."""
        got = board.rows.get(socket)
        if got is None:
            p_row, l_row, c_row = [], [], []
            shapes = self.account.sockets(chr_id)[socket]
            for (_offsets, permil, _ids), shape in zip(self.account.groups, shapes):
                cov = tuple(node for node in shape if node in board.selected)
                gain = 0.0
                up: dict[str, float] = {}
                for n in cov:
                    y = board.yellows.get(n)
                    if y is None:
                        gain += board.values.get(n, 0.0) * permil / 1000.0
                    else:
                        up[y[0]] = up.get(y[0], 0.0) + y[1] * permil / 1000.0
                p_row.append(gain)
                l_row.append(up)
                c_row.append(cov)
            got = board.rows[socket] = (tuple(p_row), tuple(l_row), tuple(c_row))
        return got


# The last accounts and team points asked, newest last, found by the identity of what they were made
# from (which they hold, so an id is never another object's). A team's deals follow one another, so two
# points are enough; a server plans rows of a few accounts' assumptions side by side
_ACCOUNTS: list[_Account] = []
_ACCOUNTS_HELD = 4
_POINTS: list[_TeamPoint] = []
_POINTS_HELD = 2


def _account_of(skilltree: Mapping, node_effect_ids: Mapping, connect_cards: Mapping) -> _Account:
    asked = (skilltree, node_effect_ids, connect_cards)
    for held in reversed(_ACCOUNTS[:]):
        if all(a is b for a, b in zip(held.asked, asked)):
            return held
    made = _Account(*asked)
    _ACCOUNTS[:] = [*_ACCOUNTS[1 - _ACCOUNTS_HELD :], made]
    return made


def _point_of(account: _Account, asked: tuple, leader: Card, members: tuple[Card, ...]) -> _TeamPoint:
    for held in reversed(_POINTS[:]):
        if held.of(account, asked, leader, members):
            return held
    made = _TeamPoint(account, asked, leader, members)
    _POINTS[:] = [*_POINTS[1 - _POINTS_HELD :], made]
    return made


def deal_problem(
    leader: Card,
    members: Sequence[Card],
    team_nodes: Mapping[str, AbstractSet[str]],
    bench_nodes: Mapping[str, AbstractSet[str]],
    bench_open: Mapping[str, AbstractSet[str]],
    connect_cards: Mapping[str, tuple[Sequence[Sequence[int]], int]],
    contexts: Sequence[DealContext],
    *,
    skilltree: Mapping,
    node_effect_ids: Mapping[str, list[str]],
    overall_power: float,
    bonus_permil: float,
    k_constant: float,
    active_pool_rate: float,
    all_fire: bool = False,
    incumbent: Mapping[tuple[str, str], str] | None = None,
) -> DealProblem:
    """The deal of a team over `contexts`: the team's boards with `team_nodes` (chr -> bought
    nodes), every other board with `bench_nodes` and its unlocked sockets `bench_open`, valued
    at the team's board-off point (`overall_power`, `bonus_permil`, `k_constant`,
    `active_pool_rate`, the develop's linearisation point). `all_fire`: every ACTIVE fires (the Max),
    where a higher activation rate adds nothing to a Score UP, so its nodes are worth nothing to a card."""
    members = tuple(members)
    pins = pinned_sockets(connect_cards)
    account = _account_of(skilltree, node_effect_ids, connect_cards)
    asked = (overall_power, bonus_permil, k_constant, active_pool_rate, all_fire)
    point = _point_of(account, asked, leader, members)
    team_chrs = {_chr(c) for c in (leader, *members)}
    member_by_chr = {_chr(m): m for m in members}
    # the leader's singer-conditional reds pay on the solo / group charts her holomem sings
    leader_chr = _chr(leader)
    sings_share = sum(k.share for k in contexts if leader_chr in k.singers and k.scope in ("solo", "group"))
    boards: dict[str, _Board] = {}
    open_sockets: dict[str, frozenset[str]] = {}
    for card, is_leader in [(leader, True), *[(m, False) for m in members]]:
        chr_id = _chr(card)
        if chr_id in boards or chr_id not in team_nodes:
            continue
        own = member_by_chr.get(chr_id, card) if is_leader else card
        bought = frozenset(team_nodes[chr_id])
        boards[chr_id] = point.board(chr_id, bought, own, is_leader, sings_share)
        open_sockets[chr_id] = frozenset({ROOT_NODE} | {n for n in bought if n.startswith("S")})
    for chr_id in sorted(bench_nodes):
        if chr_id in team_chrs:
            continue
        bought = frozenset(bench_nodes[chr_id])
        boards[chr_id] = point.board(chr_id, bought, None, False, 0.0)
        open_sockets[chr_id] = frozenset(
            {ROOT_NODE} | {n for n in bought if n.startswith("S")} | set(bench_open.get(chr_id, ()))
        )
    base: dict[tuple[str, str], float] = {}
    for board in boards.values():
        base.update(board.base)
    rows: list[tuple[str, str]] = []
    plain: list[tuple[float, ...]] = []
    lift: list[tuple[Mapping[str, float], ...]] = []
    covered_rows: list[tuple[tuple[str, ...], ...]] = []
    pinned: dict[tuple[str, str], str] = {}
    models = skilltree.get("models", {}) or {}
    for chr_id in sorted(boards):
        board = boards[chr_id]
        for socket in account.sockets(chr_id):
            if socket not in open_sockets[chr_id]:
                continue
            held = (pins.get(chr_id) or {}).get(socket)
            if held is not None and held in connect_cards:
                # held as it is: its yellows are paid like the bought ones, outside the deal
                pinned[(chr_id, socket)] = held
                offsets, permil = connect_cards[held]
                model = models[model_for_character(skilltree, chr_id) or ""]
                node_at = {tuple(p): n for n, p in model.items()}
                sx, sy = model[socket]
                for dx, dy in offsets:
                    y = board.yellows.get(node_at.get((sx + dx, sy + dy), ""))
                    if y is not None:
                        base[(chr_id, y[0])] = base.get((chr_id, y[0]), 0.0) + y[1] * permil / 1000.0
                continue
            p_row, l_row, c_row = point.row(chr_id, board, socket)
            rows.append((chr_id, socket))
            plain.append(p_row)
            lift.append(l_row)
            covered_rows.append(c_row)
    unit = overall_power * (1.0 + bonus_permil / 1000.0) * k_constant / 1000.0
    return DealProblem(
        rows=tuple(rows),
        groups=account.groups,
        plain=tuple(plain),
        lift=tuple(lift),
        covered=tuple(covered_rows),
        base=base,
        contexts=tuple(contexts),
        unit=unit,
        incumbent=dict(incumbent or {}),
        pinned=pinned,
    )


# id(problem) -> (the problem, its payers): a problem is read many times (its rooms, each worth,
# the polish) and never changes; the problem is held so its id cannot be reused. Only while it is
# being solved: a problem holds a table of every socket and card group, and none is asked again
# once its deal is made, so a few are kept, not one per team
_PAYERS: dict = {}
_PAYERS_HELD = 4


def _payers(problem: DealProblem) -> tuple[dict[tuple[str, str], list[int]], list[list[tuple[str, str]]]]:
    """`{(chr, scope): contexts that pay it}` and, per context, the `(chr, scope)` it pays."""
    hit = _PAYERS.get(id(problem))
    if hit is not None and hit[0] is problem:
        return hit[1]
    if len(_PAYERS) >= _PAYERS_HELD:
        _PAYERS.clear()
    _PAYERS[id(problem)] = (problem, out := _payers_of(problem))
    return out


def _payers_of(problem: DealProblem) -> tuple[dict[tuple[str, str], list[int]], list[list[tuple[str, str]]]]:
    keys = {(c, s) for c, _sock in problem.rows for s in SCOPES} | set(problem.base)
    by_key: dict[tuple[str, str], list[int]] = {}
    by_ctx: list[list[tuple[str, str]]] = [[] for _ in problem.contexts]
    for key in sorted(keys):
        for k, ctx in enumerate(problem.contexts):
            if ctx.pays(*key):
                by_key.setdefault(key, []).append(k)
                by_ctx[k].append(key)
    return by_key, by_ctx


def _lifts(problem: DealProblem, matched: Mapping[int, int], by_key) -> list[float]:
    out = [0.0] * len(problem.contexts)
    for i, j in matched.items():
        chr_id = problem.rows[i][0]
        for scope, permil in problem.lift[i][j].items():
            for k in by_key.get((chr_id, scope), ()):
                out[k] += permil
    return out


def worth(problem: DealProblem, matched: Mapping[int, int]) -> float:
    """The capped linear value of a matching (`row -> group`)."""
    by_key, _ = _payers(problem)
    lifts = _lifts(problem, matched, by_key)
    rooms = problem.rooms()
    total = sum(problem.plain[i][j] for i, j in matched.items())
    for k, ctx in enumerate(problem.contexts):
        total += ctx.share * problem.unit * min(lifts[k], rooms[k])
    return total


def improve(problem: DealProblem, matched: Mapping[int, int], passes: int = IMPROVE_PASSES) -> dict[int, int]:
    """`matched` (`row -> group`) improved on its capped linear value (`worth`) by single moves,
    each kept only when the value rises by more than a float's noise: a row given a card of a
    group with one left, moved to another such group, emptied, or two rows' groups swapped.
    Rows in order, groups in order: deterministic. A local optimum, not a proof. Last, a socket
    `problem.incumbent` leaves empty keeps its card only if the card is worth something there."""
    by_key, _ = _payers(problem)
    rooms = problem.rooms()
    shares = [k.share * problem.unit for k in problem.contexts]
    cur = dict(matched)
    lifts = _lifts(problem, cur, by_key)
    used = [0] * len(problem.groups)
    for j in cur.values():
        used[j] += 1
    caps = [len(g[2]) for g in problem.groups]
    row_ctx = []
    for i, (chr_id, _socket) in enumerate(problem.rows):
        touched: dict[int, None] = {}
        for scope in SCOPES:
            for k in by_key.get((chr_id, scope), ()):
                touched[k] = None
        row_ctx.append(tuple(touched))

    lift_memo: dict[tuple[int, int], dict[int, float]] = {}
    empty: dict[int, float] = {}

    def lift_of(i: int, j: int | None) -> dict[int, float]:
        if j is None:
            return empty
        hit = lift_memo.get((i, j))
        if hit is not None:
            return hit
        out: dict[int, float] = {}
        chr_id = problem.rows[i][0]
        for scope, permil in problem.lift[i][j].items():
            for k in by_key.get((chr_id, scope), ()):
                out[k] = out.get(k, 0.0) + permil
        lift_memo[(i, j)] = out
        return out

    # no card adds more than its uncapped lift, nor is worth less than its plain value where it is
    # taken from: most moves are no gain by these two alone
    most = [
        [
            plain + sum(v * shares[k] for k, v in lift_of(i, j).items()) if up else plain
            for j, (plain, up) in enumerate(zip(problem.plain[i], problem.lift[i]))
        ]
        for i in range(len(problem.rows))
    ]

    def hopeless(most_gained: float, least_lost: float, wanted: float) -> bool:
        return most_gained - least_lost <= wanted - 1e-6 * (1.0 + most_gained)

    def delta(changes: list[tuple[int, int | None, int | None]]) -> float:
        """The value change of moving each row `i` from group `a` to `b` (None: no card)."""
        d = 0.0
        moved: dict[int, float] = {}
        for i, a, b in changes:
            d += (problem.plain[i][b] if b is not None else 0.0) - (
                problem.plain[i][a] if a is not None else 0.0
            )
            for k, v in lift_of(i, b).items():
                moved[k] = moved.get(k, 0.0) + v
            for k, v in lift_of(i, a).items():
                moved[k] = moved.get(k, 0.0) - v
        for k, v in moved.items():
            if v:
                d += shares[k] * (min(lifts[k] + v, rooms[k]) - min(lifts[k], rooms[k]))
        return d

    def apply(changes: list[tuple[int, int | None, int | None]]) -> None:
        for i, a, b in changes:
            for k, v in lift_of(i, a).items():
                lifts[k] -= v
            for k, v in lift_of(i, b).items():
                lifts[k] += v
            if a is not None:
                used[a] -= 1
                del cur[i]
            if b is not None:
                used[b] += 1
                cur[i] = b

    n = len(problem.rows)
    for _ in range(max(0, passes)):
        gained = False
        for i in range(n):
            a = cur.get(i)
            best_d, best_b = IMPROVE_EPS, None
            options: list[int | None] = [None] if a is not None else []
            options += [j for j in range(len(caps)) if j != a and used[j] < caps[j]]
            lost = problem.plain[i][a] if a is not None else 0.0
            for b in options:
                if hopeless(most[i][b] if b is not None else 0.0, lost, best_d):
                    continue
                d = delta([(i, a, b)])
                if d > best_d:
                    best_d, best_b = d, (b,)
            if best_b is not None:
                apply([(i, a, best_b[0])])
                gained = True
        for i in range(n):
            for r in range(i + 1, n):
                a, b = cur.get(i), cur.get(r)
                if a == b:
                    continue
                gained_at_most = (most[i][b] if b is not None else 0.0) + (
                    most[r][a] if a is not None else 0.0
                )
                lost = (problem.plain[i][a] if a is not None else 0.0) + (
                    problem.plain[r][b] if b is not None else 0.0
                )
                if hopeless(gained_at_most, lost, IMPROVE_EPS):
                    continue
                if delta([(i, a, b), (r, b, a)]) > IMPROVE_EPS:
                    apply([(i, a, None), (r, b, None)])
                    apply([(i, None, b), (r, None, a)])
                    gained = True
        if not gained:
            break
    # one sweep: a card taken out only raises what the others are worth
    for i in range(n):
        a = cur.get(i)
        if a is not None and problem.rows[i] not in problem.incumbent:
            if delta([(i, a, None)]) >= -IMPROVE_EPS:
                apply([(i, a, None)])
    return cur


def bisected(
    problem: DealProblem, rounds: int
) -> tuple[dict[int, int], float, float, tuple[float, ...], tuple[float, ...], int]:
    """The matching (`row -> group`) kept by the multipliers' bisection (see the module docstring), its
    capped linear value and the rest of a `DealResult`: the bound, the lifts, the rooms and the rounds."""
    by_key, _by_ctx = _payers(problem)
    rooms = problem.rooms()
    n_ctx = len(problem.contexts)
    unit = problem.unit
    lam = [1.0] * n_ctx
    lo = [0.0] * n_ctx
    hi = [math.inf] * n_ctx  # until the context's lift passes its room
    caps = [len(g[2]) for g in problem.groups]
    matching_class = _joint_matching_class()
    best: tuple[float, dict[int, int]] | None = None
    bound = math.inf
    done = 0
    owns = [problem.incumbent.get(row) for row in problem.rows]
    # each row's `(group, plain value, lift by scope, whether the account has a card of it there)`
    cells = [
        [
            (j, plain, tuple(up.items()), own in problem.groups[j][2])
            for j, (plain, up) in enumerate(zip(problem.plain[i], problem.lift[i]))
        ]
        for i, own in enumerate(owns)
    ]
    lifted = [[cell for cell in row if cell[2]] for row in cells]
    weights: list[list[float]] = [[0.0] * len(caps) for _ in problem.rows]
    matching: Any = None
    first: dict[int, int] | None = None
    for _ in range(max(1, rounds)):
        # a round changes only the cells that cover a yellow: only their rows are matched again
        changes: dict[int, list[float]] = {}
        scales: dict[str, dict[str, float]] = {}
        for i, (chr_id, _socket) in enumerate(problem.rows):
            asked = cells[i] if matching is None else lifted[i]
            if not asked:
                continue
            scale = scales.get(chr_id)
            if scale is None:
                scale = scales[chr_id] = {
                    s: sum(problem.contexts[k].share * lam[k] for k in by_key.get((chr_id, s), ()))
                    for s in SCOPES
                }
            row = list(weights[i])
            for j, plain, up, held in asked:
                # `unit` times the sum, never added term by term: the rounding settles the ties
                paid = scale[up[0][0]] * up[0][1] if len(up) == 1 else sum([scale[s] * p for s, p in up])
                w = plain + unit * paid
                row[j] = w * (1.0 + INCUMBENT_TIE) if held and w > 0 else w
            if matching is None or row != weights[i]:
                changes[i] = weights[i] = row
        matching = matching_class(weights, caps) if matching is None else matching.solve(changes)
        matched = {i: j for i, j in matching.assignment().items() if weights[i][j] > 0}  # type: ignore[attr-defined]
        if first is None:
            first = matched
        done += 1
        lifts = _lifts(problem, matched, by_key)
        value = sum(problem.plain[i][j] for i, j in matched.items())
        # the matching's own optimum over the weights it solved: those weights are >= the
        # relaxation's (the incumbent tie only raises them), so this is >= max_z of it
        relaxed = sum(weights[i][j] for i, j in matched.items())
        dual = relaxed + sum(
            problem.contexts[k].share * problem.unit * (1.0 - lam[k]) * rooms[k] for k in range(n_ctx)
        )
        bound = min(bound, dual)
        capped = value + sum(
            problem.contexts[k].share * problem.unit * min(lifts[k], rooms[k]) for k in range(n_ctx)
        )
        if best is None or capped > best[0] + 1e-9:
            best = (capped, dict(matched))
        moved = False
        for k in range(n_ctx):
            if problem.contexts[k].share <= 0:
                continue
            if lifts[k] > rooms[k] + ROOM_EPS:
                hi[k] = lam[k]
                if lo[k] >= hi[k]:
                    lo[k] = 0.0  # it had room at this value until the others' multipliers fell
            else:
                lo[k] = lam[k]
            nxt = (lo[k] + hi[k]) / 2.0 if hi[k] <= 1.0 else 1.0
            if hi[k] - lo[k] > 1e-3 and nxt != lam[k]:
                lam[k] = nxt
                moved = True
        if not moved:
            break
    assert best is not None and first is not None
    # the moves may end higher from the uncapped matching, though it is the worse deal to start from:
    # both are polished, and the bisection's is kept where it is worth more
    matched = improve(problem, first)
    capped = worth(problem, matched)
    if best[1] != first:
        other = improve(problem, best[1])
        value = worth(problem, other)
        if value > capped + IMPROVE_EPS * (1.0 + abs(capped)):
            matched, capped = other, value
    return matched, capped, bound, tuple(_lifts(problem, matched, by_key)), tuple(rooms), done


# The compiled `bisected`, injected by the caller (the domain imports no kernel), and the variable a
# spawned process finds it by. It answers None for a problem over its limits
DEAL_KERNEL: Callable | None = None
DEAL_KERNEL_ENV = "HBUILDER_DEAL_KERNEL"


def solve(problem: DealProblem, rounds: int = DEAL_ROUNDS) -> DealResult:
    """The deal of `problem` (`bisected`) with its cards named."""
    kernel = DEAL_KERNEL if DEAL_KERNEL is not None else _env_kernel(DEAL_KERNEL_ENV)
    answer = None if kernel is None else kernel(problem, rounds)
    matched, capped, bound, lifts, rooms, done = bisected(problem, rounds) if answer is None else answer
    triples = [
        (
            problem.plain[i][j] + 1e-12,
            problem.rows[i][0],
            problem.rows[i][1],
            problem.groups[j][1],
            problem.covered[i][j],
            problem.groups[j][2],
        )
        for i, j in sorted(matched.items())
    ]
    _mults, placements = _placements_from_matched(triples, incumbent=problem.incumbent)
    deal = {(p.chr, p.socket): p.card for p in placements if isinstance(p, SocketPlacement) and p.card}
    deal.update(problem.pinned)
    return DealResult(
        deal=deal,
        worth=capped,
        bound=bound,
        lifts=lifts,
        rooms=rooms,
        rounds=done,
    )
