"""Capacitated Connect assignment on exact single-socket gains.

A stand-in of each class measures its gain without stealing a card from
another socket. Only the resulting physical assignments are eligible.
The score need not be additive, so the exact scorer judges every move.
"""

from __future__ import annotations

import dataclasses
import heapq
from collections.abc import Mapping, Sequence
from itertools import combinations

EMPTY = -1
_GRAIN = 1e-3


@dataclasses.dataclass
class _Shape:
    kinds: list
    opened: list
    home: dict
    reach: list
    stand: list


def _reach(layout, read: frozenset, kinds: Sequence[Sequence[int]], sockets: int) -> list[list[int]]:
    """Per socket, per class: the class's move there, a number shared by the classes whose cards
    reach the same nodes the score reads at the same permil, or EMPTY when they reach none (the
    socket left empty). Two classes with one number move the score alike: each node's multiplier
    is its cards' permils summed, and only the nodes the score reads count. `read`: those nodes."""
    hits: dict = {}
    for n in sorted(read):
        for i in range(layout.offsets[n], layout.offsets[n + 1]):
            r = layout.reach[i]
            hits.setdefault((r.socket, r.shape), []).append(n)
    out = []
    for s in range(sockets):
        seen: dict = {}
        row = []
        for pool in kinds:
            nodes = hits.get((s, layout.shape[pool[0]]))
            row.append(
                EMPTY if not nodes else seen.setdefault((tuple(nodes), layout.permil[pool[0]]), len(seen))
            )
        out.append(row)
    return out


class _OnScore:
    """`_OnHandle` with each trial scored by `score(occupants)` (None: declined)."""

    def __init__(self, score, occ: Sequence[int]) -> None:
        self.score, self.occ, self.scored = score, list(occ), 1
        self.value = score(self.occ)
        self.where = {c: s for s, c in enumerate(self.occ) if c >= 0}

    def _of(self, move) -> float | None:
        occ = list(self.occ)
        for s, c in move:
            occ[s] = c
        return self.score(occ)

    def values(self, moves: Sequence) -> list:
        self.scored += len(moves)
        return [self._of(m) for m in moves]

    def first(self, moves: Sequence, ties: bool = False) -> int:
        for i, move in enumerate(moves):
            self.scored += 1
            got = self._of(move)
            if got is not None and (got > self.value or (ties and got == self.value)):
                _apply(self, move)
                self.value = got
                return i
        return -1


def _apply(here, move) -> None:
    for s, _c in move:
        old = here.occ[s]
        if old >= 0 and here.where.get(old) == s:
            del here.where[old]
    for s, c in move:
        here.occ[s] = c
        if c >= 0:
            here.where[c] = s


class _Moves:
    """The moves of a deal's search on `here` (`_OnHandle`, `_OnScore`): the sockets that count
    (`active`: some class reaches a node the score reads from them), each class's moves there
    and the exact gain of each, alone (`rows`), and the moves that make an assignment of classes
    concrete (`concrete`)."""

    def __init__(self, here, shape: _Shape) -> None:
        self.here, self.shape = here, shape
        self.kind_of = {c: k for k, pool in enumerate(shape.kinds) for c in pool}
        self.active = [s for s in shape.opened if any(m != EMPTY for m in shape.reach[s])]
        self.loose = set(shape.opened) - set(self.active)  # sockets whose card moves nothing
        self.homes = set(shape.home.values())
        self.home_cls = {s: self.kind_of.get(shape.home.get(s, -1), EMPTY) for s in shape.opened}
        self.counts = [len(pool) for pool in shape.kinds]

    def cls(self, s: int) -> int:
        c = self.here.occ[s]
        return EMPTY if c < 0 else self.kind_of.get(c, EMPTY)

    def move_of(self, s: int, k: int) -> int:
        return EMPTY if k == EMPTY else self.shape.reach[s][k]

    def spare(self, k: int, s: int, taken) -> int | None:
        """A card of class k for socket s that no counting socket holds: the account's own for s,
        a free card no socket is home to, a free card, one a socket whose card moves nothing holds
        away from its home, then any of those."""
        here, home, loose = self.here, self.shape.home, self.loose
        pool = [c for c in self.shape.kinds[k] if c not in taken]
        mine = home.get(s, -1)
        if mine in pool and here.where.get(mine, -1) in (loose | {-1}):
            return mine
        for fits in (
            lambda c: c not in here.where and c not in self.homes,
            lambda c: c not in here.where,
            lambda c: here.where.get(c) in loose and home.get(here.where[c]) != c,
            lambda c: here.where.get(c) in loose,
        ):
            for c in pool:
                if fits(c):
                    return c
        return None

    def concrete(self, want: Mapping[int, int]) -> list | None:
        """The move giving each socket of `want` its class (EMPTY: none): spare cards, else
        cards of sockets in `want` that change away from the class (the account's own first); a
        card's former socket outside `want` is left empty."""
        here, home = self.here, self.shape.home
        change: dict = {}
        taken: set = set()
        for s, k in sorted(want.items()):
            if k == EMPTY:
                change[s] = -1
        for s, k in sorted(want.items()):
            if k == EMPTY:
                continue
            card = self.spare(k, s, taken)
            if card is None:
                given = [
                    c
                    for c in self.shape.kinds[k]
                    if c not in taken and here.where.get(c) in want and want[here.where[c]] != k
                ]
                card = home.get(s) if home.get(s) in given else next(iter(given), None)
            if card is None:
                return None
            taken.add(card)
            change[s] = card
        for s, card in list(change.items()):
            holder = here.where.get(card) if card >= 0 else None
            if holder is not None and holder != s and holder not in change:
                change[holder] = -1
        return sorted(change.items())

    def rows(self) -> tuple[list[dict], list[int]]:
        """Per counting socket, `{class or EMPTY: (exact gain of the class there alone, 1 for the
        account's own class, 1 for the class now)}` (a class that reaches nothing there is no
        option but EMPTY's own; one move shared by classes is measured once), and its class now.
        The assignment ranks the options by those three in turn (`_assign`)."""
        here, shape, stand = self.here, self.shape, self.shape.stand
        kinds = shape.kinds
        moves: list = []
        keys: list = []
        for s in self.active:
            now = self.move_of(s, self.cls(s))
            done = {now}
            for k in (EMPTY, *range(len(kinds))):
                m = self.move_of(s, k)
                if m in done:
                    continue
                done.add(m)
                if k == EMPTY:
                    moves.append([(s, -1)])
                else:
                    moves.append([(s, stand[k])])
                keys.append((s, m))
        values = here.values(moves)
        gain = {key: None if v is None else v - here.value for key, v in zip(keys, values, strict=True)}
        rows, now_cls = [], []
        for i, s in enumerate(self.active):
            k_now = self.cls(s)
            now = self.move_of(s, k_now)
            row = {}
            for k in (EMPTY, *range(len(kinds))):
                m = self.move_of(s, k)
                g = 0.0 if m == now else gain.get((s, m))
                if (k != EMPTY and m == EMPTY and k != k_now) or g is None:
                    continue
                row[k] = (g, int(k == self.home_cls[s]), int(k == k_now))
            rows.append(row)
            now_cls.append(k_now)
        return rows, now_cls

    def proposals(
        self, rows: Sequence[Mapping[int, tuple]], now_cls: Sequence[int], x: Sequence[int]
    ) -> list:
        """The assignment `x`'s change as moves, the whole then each connected part (a part takes
        the cards another gives up), the most measured gain first; a part that measures no gain
        is left out."""
        changed = [i for i in range(len(self.active)) if x[i] != now_cls[i]]
        if not changed:
            return []
        root = {i: i for i in changed}

        def find(i: int) -> int:
            while root[i] != i:
                i = root[i]
            return i

        for i in changed:
            for j in changed:
                if i < j and EMPTY not in (x[i], x[j]) and (x[i] == now_cls[j] or x[j] == now_cls[i]):
                    root[find(i)] = find(j)
        groups: dict = {}
        for i in changed:
            groups.setdefault(find(i), []).append(i)

        def promise(part: Sequence[int]) -> float:
            return sum(rows[i][x[i]][0] - rows[i][now_cls[i]][0] for i in part)

        parts = [changed] + (
            sorted(groups.values(), key=lambda p: (-promise(p), p[0])) if len(groups) > 1 else []
        )
        out = []
        for part in parts:
            if promise(part) > 0:
                move = self.concrete({self.active[i]: x[i] for i in part})
                if move is not None:
                    out.append(move)
        return out

    def assigned(self) -> tuple[list[dict], list[int], list]:
        """The measures, the classes now, and the best assignment's proposals (`proposals`)."""
        rows, now_cls = self.rows()
        return rows, now_cls, self.proposals(rows, now_cls, _assign(rows, self.counts))


def _improve(here, moves: _Moves) -> None:
    """The search from an empty deal. Every class (or none) is measured in every socket that
    counts, one exact trial per distinguishable move; the classes are assigned by those gains
    under each class's number of cards (`_assign`), and the whole reassignment, then each of its
    connected parts, is scored exactly. When none rises: the best single move that can take a
    free card (its gain is the measure's: exact), then each swap of two counting sockets' cards.
    Anything kept starts again from the measures."""
    active = moves.active
    while True:
        rows, now_cls, proposals = moves.assigned()
        if here.first(proposals) >= 0:
            continue
        # the single moves with a spare card, best first: each scores as its measure
        singles = []
        for i, s in enumerate(active):
            for k in rows[i]:
                rise = rows[i][k][0] - rows[i][now_cls[i]][0]
                if k != now_cls[i] and rise > 0 and (k == EMPTY or moves.spare(k, s, ()) is not None):
                    singles.append((-rise, s, k))
        single = [step for _g, s, k in sorted(singles) if (step := moves.concrete({s: k})) is not None]
        if here.first(single) >= 0:
            continue
        swaps = []
        for i, a in enumerate(active):
            for b in active[i + 1 :]:
                ca, cb = here.occ[a], here.occ[b]
                if ca == cb:
                    continue
                if moves.move_of(a, moves.cls(b)) == moves.move_of(a, moves.cls(a)) and moves.move_of(
                    b, moves.cls(a)
                ) == moves.move_of(b, moves.cls(b)):
                    continue
                swaps.append([(a, cb), (b, ca)])
        if here.first(swaps) < 0:
            return


def _assign(rows: Sequence[Mapping[int, tuple]], counts: Sequence[int]) -> list[int]:
    """The column of each row (a row's options: `{class or EMPTY: (gain, home, same)}`, home and
    same 0 or 1) with the most gain in all (in units of `_GRAIN`), then the most rows home, then
    the most rows same; at most `counts[k]` rows on class k and any number on EMPTY. A min-cost
    flow by successive shortest paths (Dijkstra with potentials) on integer weights that rank
    the three in turn, so that no rounding decides a tie."""
    m = len(rows) + 1  # sums of `same` stay below m, of `home * m` below m * m
    weight = [
        {k: round(g / _GRAIN) * m * m + home * m + same for k, (g, home, same) in row.items()} for row in rows
    ]
    cols = sorted({k for row in rows for k in row})
    col = {k: i for i, k in enumerate(cols)}
    top = max((v for row in weight for v in row.values()), default=0)
    n = 2 + len(rows) + len(cols)
    src, sink = 0, n - 1
    head: list[list[int]] = [[] for _ in range(n)]
    to: list[int] = []
    cap: list[int] = []
    cost: list[int] = []

    def edge(u: int, v: int, c: int, w: int) -> None:
        head[u].append(len(to))
        to.append(v)
        cap.append(c)
        cost.append(w)
        head[v].append(len(to))
        to.append(u)
        cap.append(0)
        cost.append(-w)

    for r, row in enumerate(weight):
        edge(src, 1 + r, 1, 0)
        for k in sorted(row):
            edge(1 + r, 1 + len(rows) + col[k], 1, top - row[k])
    for k in cols:
        edge(1 + len(rows) + col[k], sink, len(rows) if k == EMPTY else min(counts[k], len(rows)), 0)
    potential = [0] * n
    inf = float("inf")
    for _ in range(len(rows)):
        dist: list = [inf] * n
        prev = [-1] * n
        dist[src] = 0
        queue = [(0, src)]
        while queue:
            d, u = heapq.heappop(queue)
            if d > dist[u]:
                continue
            if u == sink:
                break
            for e in head[u]:
                if cap[e] > 0:
                    v = to[e]
                    nd = d + cost[e] + potential[u] - potential[v]
                    if nd < dist[v]:
                        dist[v] = nd
                        prev[v] = e
                        heapq.heappush(queue, (nd, v))
        if dist[sink] == inf:
            raise ValueError("no assignment fits the classes' counts")
        # Truncating at the settled sink distance preserves nonnegative
        # reduced costs. The common shift can be omitted for every vertex.
        for v in range(n):
            if dist[v] < dist[sink]:
                potential[v] += dist[v] - dist[sink]
        v = sink
        while v != src:
            e = prev[v]
            cap[e] -= 1
            cap[e ^ 1] += 1
            v = to[e ^ 1]
    out = []
    for r in range(len(rows)):
        out.append(next(cols[to[e] - 1 - len(rows)] for e in head[1 + r] if e % 2 == 0 and cap[e] == 0))
    return out


def _give_back(here, moves: _Moves) -> int:
    """The account's cards back where the score stays at least the deal's: each socket alone
    (its card back, or empty; the card's holder takes the socket's), again while one goes; then
    every socket at once; then two together. The cards given back."""
    opened, home = moves.shape.opened, moves.shape.home

    def back(move: dict, s: int) -> dict:
        occ = {t: move.get(t, here.occ[t]) for t in (*move, s)}
        mine = home.get(s, -1)
        out = dict(move)
        if mine >= 0:
            holder = next((t for t, c in move.items() if c == mine), None)
            if holder is None and here.where.get(mine) is not None and here.where[mine] not in move:
                holder = here.where[mine]
            if holder is not None and holder != s:
                out[holder] = occ[s]
        out[s] = mine
        return out

    kept = 0
    while True:
        start = kept
        for s in opened:
            if here.occ[s] != home.get(s, -1) and here.first([sorted(back({}, s).items())], ties=True) >= 0:
                kept += 1
        if kept != start:
            continue
        changed = [s for s in opened if here.occ[s] != home.get(s, -1)]
        if len(changed) > 1 and here.first([[(s, home.get(s, -1)) for s in changed]], ties=True) >= 0:
            return kept + 1
        pairs = [sorted(back(back({}, a), b).items()) for a, b in combinations(changed, 2)]
        if here.first(pairs, ties=True) < 0:
            return kept
        kept += 1


class _OnHandle:
    """The deal a search stands on, its trials on a handle: `occ` each socket's card (-1: none),
    `value` its score, `scored` the trials."""

    def __init__(self, handle, occ: Sequence[int], value: float, scored: int) -> None:
        self.h, self.occ, self.value, self.scored = handle, list(occ), value, scored
        self.where = {c: s for s, c in enumerate(self.occ) if c >= 0}

    def values(self, moves: Sequence) -> list:
        """Each move's exact score (None: declined), nothing kept."""
        if not moves:
            return []
        _got, values, tried = self.h.many(moves)
        self.scored += tried
        return values

    def first(self, moves: Sequence, ties: bool = False) -> int:
        """The first move that scores above the deal (at least, with `ties`) becomes it: its
        index, or -1."""
        if not moves:
            return -1
        got, _values, tried = self.h.many(moves, 1 if ties else 0, self.value)
        self.scored += tried
        if got >= 0:
            _apply(self, moves[got])
            self.value = self.h.state[0]
        return got


def improve(program, layout, kinds, opened, home, occ, value, *, bought=None, plain=False, counts=None):
    """Compete with the chain from empty `opened` sockets, so the first assignment
    can replace several incumbents even when every individual change loses.
    Compare real scores and changes after returning redundant cards.
    """
    import score_batch as batch  # noqa: PLC0415

    # Extend only the layout of the measurements. The solver and the
    # published deal continue to use just the physical cards.
    indices = [*range(layout.cards), *(pool[0] for pool in kinds)]
    count = len(indices)
    extended = batch.Layout(
        layout.nodes,
        layout.sockets,
        count,
        layout.edges,
        layout.offsets,
        (batch.I * count)(*(layout.shape[i] for i in indices)),
        (batch.I * count)(*(layout.permil[i] for i in indices)),
        layout.reach,
    )
    read = program.read_nodes()
    if bought is not None:
        read = frozenset(i for i in read if bought[i])
    shape = _Shape(
        kinds, opened, home, _reach(layout, read, kinds, layout.sockets), list(range(layout.cards, count))
    )

    def search(here):
        if here.value is None:
            return occ, value, 1, 0
        moves = _Moves(here, shape)
        _improve(here, moves)
        if here.value < value:
            return occ, value, here.scored, 0
        restored = _give_back(here, moves)
        if here.value == value:

            def distance(answer):
                changed = [s for s in opened if answer[s] != home.get(s, -1)]
                return len(changed), sum(s in home for s in changed), sum(answer[s] >= 0 for s in changed)

            if distance(here.occ) >= distance(occ):
                return occ, value, here.scored, 0
        return here.occ, here.value, here.scored, restored

    # a card in a socket this deal does not touch (a held one) stays there
    free = set(opened)
    start = [EMPTY if s in free else card for s, card in enumerate(occ)]
    if plain:

        def score(cards):
            values = extended.place(cards)
            if bought is not None:
                for i, active in enumerate(bought):
                    if not active:
                        values[i] = 0.0
            move = program.move(values)
            got = None if move is None else batch.score([move])[0]
            return None if got is None else got[0]

        return search(_OnScore(score, start))
    handle = program.trial(extended, start, bought)
    if handle is None:
        return occ, value, 0, 0
    with handle:
        if handle.state is None:
            return occ, value, 1, 0
        answer = search(_OnHandle(handle, start, handle.state[0], 1))
        if counts is not None:
            for key, n in handle.counts().items():
                counts[key] += n
        return answer
