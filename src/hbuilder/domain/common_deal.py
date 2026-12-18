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
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from hbuilder.domain.board import SONG_ALL_CAP_PERMIL, parse_effect_id
from hbuilder.domain.board_node_values import (
    bench_node_values,
    bench_yellow_pays,
    power_node_values,
    yellow_scope,
)
from hbuilder.domain.board_plan import (
    INCUMBENT_TIE,
    ROOT_NODE,
    SocketPlacement,
    SongCast,
    _effect_string_for,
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
    incumbent: Mapping[tuple[str, str], str] | None = None,
) -> DealProblem:
    """The deal of a team over `contexts`: the team's boards with `team_nodes` (chr -> bought
    nodes), every other board with `bench_nodes` and its unlocked sockets `bench_open`, valued
    at the team's board-off point (`overall_power`, `bonus_permil`, `k_constant`,
    `active_pool_rate`, the develop's linearisation point)."""
    members = tuple(members)
    models = skilltree.get("models", {}) or {}
    pins = pinned_sockets(connect_cards)
    groups = _card_groups(unpinned_cards(connect_cards))  # type: ignore[arg-type]
    team_chrs = {_chr(c) for c in (leader, *members)}
    member_by_chr = {_chr(m): m for m in members}
    # the leader's singer-conditional reds pay on the solo / group charts her holomem sings
    leader_chr = _chr(leader)
    sings_share = sum(k.share for k in contexts if leader_chr in k.singers and k.scope in ("solo", "group"))
    values: dict[str, dict[str, float]] = {}
    selected: dict[str, frozenset[str]] = {}
    open_sockets: dict[str, frozenset[str]] = {}
    for card, is_leader in [(leader, True), *[(m, False) for m in members]]:
        chr_id = _chr(card)
        if chr_id in values or chr_id not in team_nodes:
            continue
        own = member_by_chr.get(chr_id, card) if is_leader else card
        kw = dict(
            is_leader=is_leader,
            own_card=own,
            member_cards=members,
            bonus_permil=bonus_permil,
            overall_power=overall_power,
            k_constant=k_constant,
            active_pool_rate=active_pool_rate,
            skilltree={"nodes": skilltree["nodes"]},
            model_id="",
            own_chr=chr_id,
            song_scope="solo",
        )
        off = power_node_values(node_effect_ids, singer_weight=0.0, **kw)  # type: ignore[arg-type]
        on = power_node_values(node_effect_ids, singer_weight=1.0, **kw) if is_leader else off  # type: ignore[arg-type]
        values[chr_id] = {
            n: off.get(n, 0.0) + sings_share * (on.get(n, 0.0) - off.get(n, 0.0))
            for n in set(off) | set(on)
            if _yellow_of(skilltree, n, chr_id, node_effect_ids) is None
        }
        selected[chr_id] = frozenset(team_nodes[chr_id])
        open_sockets[chr_id] = frozenset({ROOT_NODE} | {n for n in team_nodes[chr_id] if n.startswith("S")})
    for chr_id in sorted(bench_nodes):
        if chr_id in team_chrs:
            continue
        bench = bench_node_values(
            node_effect_ids,
            member_cards=members,
            bonus_permil=bonus_permil,
            overall_power=overall_power,
            k_constant=k_constant,
            skilltree={"nodes": skilltree["nodes"]},
            model_id="",
            own_chr=chr_id,
            cast=None,
        )
        values[chr_id] = {
            n: v for n, v in bench.items() if _yellow_of(skilltree, n, chr_id, node_effect_ids) is None
        }
        selected[chr_id] = frozenset(bench_nodes[chr_id])
        open_sockets[chr_id] = frozenset(
            {ROOT_NODE}
            | {n for n in bench_nodes[chr_id] if n.startswith("S")}
            | set(bench_open.get(chr_id, ()))
        )
    base: dict[tuple[str, str], float] = {}
    yellows: dict[str, dict[str, tuple[str, float]]] = {}
    for chr_id, nodes in selected.items():
        ys = yellows.setdefault(chr_id, {})
        for n in sorted(nodes):
            y = _yellow_of(skilltree, n, chr_id, node_effect_ids)
            if y is not None:
                ys[n] = y
                base[(chr_id, y[0])] = base.get((chr_id, y[0]), 0.0) + y[1]
    rows: list[tuple[str, str]] = []
    plain: list[tuple[float, ...]] = []
    lift: list[tuple[Mapping[str, float], ...]] = []
    covered_rows: list[tuple[tuple[str, ...], ...]] = []
    pinned: dict[tuple[str, str], str] = {}
    for chr_id in sorted(selected):
        model = models.get(model_for_character(skilltree, chr_id) or "", {})
        if ROOT_NODE not in model:
            continue
        pos_to_node = {tuple(p): n for n, p in model.items()}
        for socket in sorted(s for s in model if s.startswith("S")):
            if socket not in open_sockets[chr_id]:
                continue
            held = (pins.get(chr_id) or {}).get(socket)
            if held is not None and held in connect_cards:
                # held as it is: its yellows are paid like the bought ones, outside the deal
                pinned[(chr_id, socket)] = held
                offsets, permil = connect_cards[held]
                sx, sy = model[socket]
                for dx, dy in offsets:
                    node = pos_to_node.get((sx + dx, sy + dy))
                    y = yellows[chr_id].get(node) if node and node in selected[chr_id] else None
                    if y is not None:
                        base[(chr_id, y[0])] = base.get((chr_id, y[0]), 0.0) + y[1] * permil / 1000.0
                continue
            sx, sy = model[socket]
            p_row, l_row, c_row = [], [], []
            for offsets, permil, _ids in groups:
                cov = tuple(
                    node
                    for dx, dy in offsets
                    if (node := pos_to_node.get((sx + dx, sy + dy))) and node in selected[chr_id]
                )
                gain = 0.0
                up: dict[str, float] = {}
                for n in cov:
                    y = yellows[chr_id].get(n)
                    if y is None:
                        gain += values[chr_id].get(n, 0.0) * permil / 1000.0
                    else:
                        up[y[0]] = up.get(y[0], 0.0) + y[1] * permil / 1000.0
                p_row.append(gain)
                l_row.append(up)
                c_row.append(cov)
            rows.append((chr_id, socket))
            plain.append(tuple(p_row))
            lift.append(tuple(l_row))
            covered_rows.append(tuple(c_row))
    unit = overall_power * (1.0 + bonus_permil / 1000.0) * k_constant / 1000.0
    return DealProblem(
        rows=tuple(rows),
        groups=groups,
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


def solve(problem: DealProblem, rounds: int = DEAL_ROUNDS) -> DealResult:
    """The deal kept by the multipliers' bisection (see the module docstring)."""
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
        lifts=tuple(_lifts(problem, matched, by_key)),
        rooms=tuple(rooms),
        rounds=done,
    )
