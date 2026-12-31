"""Synchronous exact chart batches for independent board candidates."""

from __future__ import annotations

import argparse
import ctypes as C
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import notewalk

if TYPE_CHECKING:
    from hbuilder.domain.song import PreparedChartOutcome

I = C.c_int32
D = C.c_double
U = C.c_uint64
PI, PD, PU, PB = (C.POINTER(t) for t in (I, D, U, C.c_uint8))
HERE = Path(__file__).resolve().parent


class ChartJob(C.Structure):
    _fields_ = list(
        zip(
            "nt ti td rq nh hi hd notes times weights cues seconds constant rates nrates skill_up allowed fever fever_scale fever_coef".split(),
            (I, PI, PD, PD, I, PI, PD, I, PD, PD, PD, D, D, PD, I, D, PB, PB, D, D),
            strict=True,
        )
    )


class Result(C.Structure):
    _fields_ = [("total", D), ("order", I * 5), ("status", I)]


class Reach(C.Structure):
    _fields_ = [("socket", I), ("shape", I)]


class Layout(C.Structure):
    _fields_ = [
        ("nodes", I),
        ("sockets", I),
        ("cards", I),
        ("edges", I),
        ("offsets", PI),
        ("shape", PI),
        ("permil", PI),
        ("reach", C.POINTER(Reach)),
    ]

    @classmethod
    def build(
        cls,
        reaches: Sequence[Sequence[tuple[int, int]]],
        sockets: int,
        shape: Sequence[int],
        permil: Sequence[int],
    ) -> Layout:
        if len(shape) != len(permil):
            raise ValueError("each card needs a Connect shape and permil")
        # the edges as (socket, shape) int pairs, copied into the Reach array in one step
        flat: list[int] = []
        offsets = [0]
        for row in reaches:
            if len(set(row)) != len(row):
                raise ValueError("duplicate Connect reach")
            for socket, kind in row:
                flat += (socket, kind)
            offsets.append(len(flat) // 2)
        edges = len(flat) // 2
        return cls(
            len(reaches),
            sockets,
            len(shape),
            edges,
            (I * len(offsets))(*offsets),
            (I * len(shape))(*shape),
            (I * len(permil))(*permil),
            (Reach * edges).from_buffer_copy((I * len(flat))(*flat)) if edges else (Reach * 0)(),
        )

    def place(self, occupants: Sequence[int]) -> C.Array:
        if len(occupants) != self.sockets:
            raise ValueError("supply every socket, with -1 for an empty one")
        out = (D * self.nodes)()
        if load().hb_place(C.byref(self), (I * len(occupants))(*occupants), out):
            raise ValueError("invalid Connect placement or layout")
        return out


class Span(C.Structure):
    _fields_ = [("start", I), ("count", I)]


class Effect(C.Structure):
    _fields_ = [("node", I), ("value", D)]


class Active(C.Structure):
    _fields_ = [
        ("term", I),
        ("cd", Span),
        ("prob", Span),
        ("interval", D),
        ("manual_cd", D),
        ("base_probability", D),
        ("team_rate", D),
    ]


class Power(C.Structure):
    _fields_ = [(name, D) for name in ("power", "coefficient", "music", "perfect", "base_yellow")]


class Move(C.Structure):
    _fields_ = [
        ("outcomes", C.POINTER(ChartJob)),
        ("noutcomes", I),
        ("multiplier", PD),
        ("nodes", I),
        ("effects", C.POINTER(Effect)),
        ("neffects", I),
        ("singer", C.POINTER(Span)),
        ("singers", I),
        ("cap", D),
        ("active", C.POINTER(Active)),
        ("nactive", I),
        ("all_fire", I),
        ("host_rates", PD),
        ("power", C.POINTER(Power)),
    ]


class StatOp(C.Structure):
    _fields_ = [("node", I), ("kind", I), ("member_mask", I), ("stat_mask", I), ("value", D)]


class PowerBasis(C.Structure):
    _fields_ = [
        ("stats", D * 3 * 5),
        ("bases", D * 5),
        ("fixed", D),
        ("memory", D),
        ("grouping_cap", D),
        ("absolute", I),
        ("permyriad", I),
    ]

    def resolve(self, ops: C.Array, multipliers: C.Array) -> float | None:
        power = D()
        status = load().hb_board_power(
            ops, len(ops), multipliers, len(multipliers), C.byref(self), C.byref(power)
        )
        if status < 0:
            raise ValueError("inconsistent board power inputs")
        return None if status else power.value


def build(force: bool = False) -> Path:
    return notewalk.build(force)


@lru_cache(maxsize=1)
def load() -> C.CDLL:
    lib = C.CDLL(str(build()))
    lib.hb_score_batch_abi.argtypes = []
    lib.hb_score_batch_abi.restype = I
    if lib.hb_score_batch_abi() != 1:
        raise RuntimeError("unsupported score_batch ABI")
    lib.hb_place.argtypes = [C.POINTER(Layout), PI, PD]
    lib.hb_place.restype = I
    lib.hb_board_power.argtypes = [C.POINTER(StatOp), I, PD, I, C.POINTER(PowerBasis), PD]
    lib.hb_board_power.restype = I
    lib.hb_fold_score_batch.argtypes = [C.POINTER(Move), I, I, PD, PU, PU, C.POINTER(Result)]
    lib.hb_fold_score_batch.restype = I
    lib.hb_trial_open.argtypes = [C.POINTER(TrialProgram), PI, PB, C.POINTER(Result), PI]
    lib.hb_trial_open.restype = C.c_void_p
    lib.hb_trial_try.argtypes = [C.c_void_p, I, PI, PI, I, PI, PB, I, D, C.POINTER(Result)]
    lib.hb_trial_try.restype = I
    lib.hb_trial_measure.argtypes = [C.c_void_p, I, PI, PI, I, PI, PB, C.POINTER(D)]
    lib.hb_trial_measure.restype = I
    lib.hb_trial_trust.argtypes = [C.c_void_p, I, C.c_void_p]
    lib.hb_trial_trust.restype = None
    lib.hb_trial_memo_new.argtypes = []
    lib.hb_trial_memo_new.restype = C.c_void_p
    lib.hb_trial_memo_free.argtypes = [C.c_void_p]
    lib.hb_trial_memo_free.restype = None
    lib.hb_trial_keep.argtypes = [C.c_void_p]
    lib.hb_trial_keep.restype = I
    lib.hb_trial_state.argtypes = [C.c_void_p, PI, C.POINTER(Result)]
    lib.hb_trial_state.restype = None
    lib.hb_trial_counts.argtypes = [C.c_void_p, C.POINTER(C.c_int64)]
    lib.hb_trial_counts.restype = None
    lib.hb_trial_close.argtypes = [C.c_void_p]
    lib.hb_trial_close.restype = None
    lib.hb_trial_deal.argtypes = [C.c_void_p, C.POINTER(Deal), C.POINTER(DealResult)]
    lib.hb_trial_deal.restype = I
    lib.hb_trial_many.argtypes = [C.c_void_p, I, PI, PI, PI, I, D, PD, PI]
    lib.hb_trial_many.restype = I
    lib.hb_pool_state.argtypes = [C.POINTER(PoolTerms), C.POINTER(PoolPlan)]
    lib.hb_pool_state.restype = I
    lib.hb_pool_measure.argtypes = [C.POINTER(PoolTerms), C.POINTER(PoolPlan), I, PI, PI, I, PI, PB, PD]
    lib.hb_pool_measure.restype = I
    return lib


def pack(outcome: PreparedChartOutcome) -> ChartJob:
    from hbuilder.domain.song import SCORE_COEFFICIENT

    o = outcome
    n = len(o.times)
    rows, rider_q, hosts = o.spec
    if (
        not n
        or len(o.weights) != n
        or len(o.cues) != 5
        or (o.allowed is not None and (len(o.allowed) != 120 or not any(o.allowed)))
        or (o.fever is not None and len(o.fever.notes) != n)
        or any(len(row) not in (16, 17) for row in rows)
        or any(len(host) != 4 for host in hosts)
        or len(rider_q) != len(rows) * len(hosts)
    ):
        raise ValueError("inconsistent chart dimensions")
    nt, ti, td, rq, nh, hi, hd = notewalk._packed_spec(o.spec)
    times, cues = notewalk._chart_arrays(o.times, o.cues)
    fever = (None, 0.0, 0.0) if o.fever is None else notewalk._fever_args(o.fever)
    return ChartJob(
        nt,
        ti,
        td,
        rq,
        nh,
        hi,
        hd,
        n,
        times,
        notewalk._weights(o.weights)[1],
        cues,
        o.seconds,
        o.power * SCORE_COEFFICIENT * o.music / o.perfect * (1.0 + o.yellow),
        (D * len(o.rates))(*o.rates),
        len(o.rates),
        o.skill_up,
        None if o.allowed is None else notewalk._allowed_mask(o.allowed),
        *fever,
    )


def candidate(
    outcomes: Sequence[PreparedChartOutcome],
    *,
    multipliers: Sequence[float] = (),
    effects: Sequence[Effect] = (),
    singers: Sequence[Span] = (),
    cap: float = 0.0,
    active: Sequence[Active] = (),
    all_fire: bool = False,
    host_rates: Sequence[float] = (),
    power: Power | None = None,
) -> Move:
    """Prepare one candidate. Physical recipes override the corresponding resolved inputs."""
    from hbuilder.domain.song import SCORE_COEFFICIENT

    if not outcomes:
        raise ValueError("a candidate needs at least one resolved outcome")
    jobs = (ChartJob * len(outcomes))(*(pack(o) for o in outcomes))
    if active and any(job.nh != len(host_rates) for job in jobs):
        raise ValueError("supply every rider rate when folding ACTIVE terms")
    if singers and power is None:
        o = outcomes[0]
        power = Power(o.power, SCORE_COEFFICIENT, o.music, o.perfect, o.yellow)
    return Move(
        jobs,
        len(jobs),
        (D * len(multipliers))(*multipliers),
        len(multipliers),
        (Effect * len(effects))(*effects),
        len(effects),
        (Span * len(singers))(*singers),
        len(singers),
        cap,
        (Active * len(active))(*active),
        len(active),
        int(all_fire),
        (D * len(host_rates))(*host_rates),
        None if power is None else C.pointer(power),
    )


class MaxMove(list):
    """Candidates of one board whose answer is the best of theirs (`score`): the parts of a
    program whose outcomes differ in a rate the move holds once per ACTIVE. On an exact tie the
    earlier slot order wins, as in the exact scorer's walk."""


def best_of(results: Sequence[tuple[float, tuple[int, ...]] | None]) -> tuple[float, tuple[int, ...]] | None:
    """The highest total of `results`, the earliest slot order (`song._PERMUTATIONS`) on a tie;
    None when any is None."""
    from hbuilder.domain.song import _PERMUTATION_INDEX

    if any(r is None for r in results):
        return None
    return min(results, key=lambda r: (-r[0], _PERMUTATION_INDEX[r[1]]))  # type: ignore[index]


def score(moves: Sequence[Move | MaxMove]) -> list[tuple[float, tuple[int, ...]] | None]:
    """Exact total and permutation, or None for a candidate requiring the Python walk. A
    `MaxMove` answers the best of its candidates."""
    if not moves:
        return []
    if any(isinstance(m, MaxMove) for m in moves):
        flat = [part for m in moves for part in (m if isinstance(m, MaxMove) else (m,))]
        got = iter(score(flat))
        return [best_of([next(got) for _ in m]) if isinstance(m, MaxMove) else next(got) for m in moves]
    return _score([m for m in moves if isinstance(m, Move)])


def _score(moves: Sequence[Move]) -> list[tuple[float, tuple[int, ...]] | None]:
    capacity = max(m.outcomes[k].notes for m in moves for k in range(m.noutcomes))
    results = (Result * len(moves))()
    status = load().hb_fold_score_batch(
        (Move * len(moves))(*moves),
        len(moves),
        capacity,
        (D * capacity)(),
        (U * capacity)(),
        (U * capacity)(),
        results,
    )
    if status:
        raise ValueError("inconsistent board score batch")
    return [None if r.status else (r.total, tuple(r.order)) for r in results]


class TrialProgram(C.Structure):
    """`HbTrialProgram` (`score_trial.h`): a board program's move with its recipes."""

    _fields_ = [
        ("move", Move),
        ("ops", C.POINTER(StatOp)),
        ("nops", I),
        ("basis", C.POINTER(PowerBasis)),
        ("leader", C.POINTER(Effect)),
        ("nleader", I),
        ("skill", C.POINTER(Effect)),
        ("nskill0", I),
        ("nskill1", I),
        ("uncertain", PI),
        ("nuncertain", I),
        ("passive", I),
        ("layout", C.POINTER(Layout)),
    ]


class Deal(C.Structure):
    """`HbDeal` (`score_trial.h`): the exact Connect deal's search."""

    _fields_ = [
        ("nteam", I),
        ("team", PI),
        ("is_team", PB),
        ("nkinds", I),
        ("kind_start", PI),
        ("kind_cards", PI),
        ("card_kind", PI),
        ("passes", I),
        ("nrestore", I),
        ("restore", PI),
        ("restore_card", PI),
    ]


class DealResult(C.Structure):
    _fields_ = [("scored", I), ("restored", I), ("start", D), ("value", D)]


class TrialMemo:
    """What the walks of one board program gave, for its handles to answer from
    (`hb_trial_memo_new`)."""

    def __init__(self) -> None:
        self._lib = load()
        self.handle = self._lib.hb_trial_memo_new()
        if not self.handle:
            raise MemoryError("no memory for a trial memo")

    def __del__(self) -> None:
        if getattr(self, "handle", None):
            self._lib.hb_trial_memo_free(self.handle)
            self.handle = None


# `Trial.trial`'s answer when the trial is proven not above the floor it was given
BELOW = "below"


class _Changes:
    """The buffers a trial's changes are read from."""

    TRIES = 16

    def _make_room(self) -> None:
        self._sockets = (I * self.TRIES)()
        self._cards = (I * self.TRIES)()
        self._nodes = (I * self.TRIES)()
        self._bought = (C.c_uint8 * self.TRIES)()

    def _fill(self, sockets, nodes) -> None:
        """The changes into the buffers the library reads, longer ones when they do not fit."""
        ns, nn = len(sockets), len(nodes)
        if ns > len(self._sockets):
            self._sockets, self._cards = (I * ns)(), (I * ns)()
        if nn > len(self._nodes):
            self._nodes, self._bought = (I * nn)(), (C.c_uint8 * nn)()
        for i, (s, c) in enumerate(sockets):
            self._sockets[i] = s
            self._cards[i] = c
        for i, (n, b) in enumerate(nodes):
            self._nodes[i] = n
            self._bought[i] = 1 if b else 0


class Trial(_Changes):
    """A scored state of one board program and trials against it (`score_trial.h`): each
    trial's result is the batch's (`score`) on the move the state with the trial's changes
    makes. `keep()` makes the last exact trial the state. `held` keeps alive whatever the
    program points into."""

    def __init__(self, program: TrialProgram, occupants: Sequence[int], bought=None, held=()):
        lib = load()
        self._h = None
        self._held = (program, *held)
        self._lib = lib
        self._out = Result()
        err = I()
        occ = (I * max(1, len(occupants)))(*occupants)
        # one copy of the whole list: an array filled element by element costs more than the opening
        flags = (
            None
            if bought is None
            else (C.c_uint8 * max(1, len(bought))).from_buffer_copy(bytes(bought) or b"\0")
        )
        handle = lib.hb_trial_open(C.byref(program), occ, flags, C.byref(self._out), C.byref(err))
        if not handle:
            if err.value == -2:
                raise MemoryError("no memory for a trial handle")
            raise ValueError("invalid trial program or state")
        self._h = handle
        self.state = None if self._out.status else (self._out.total, tuple(self._out.order))
        self._make_room()
        self._pending: tuple[float, tuple[int, ...]] | None = None
        self._worth = D()
        self._memo: TrialMemo | None = None

    @property
    def parts(self) -> tuple[Trial, ...]:
        return (self,)

    def trial(self, sockets=(), nodes=(), floor: float | None = None):
        """The result of the state with `sockets` (`(socket, card or -1)`) and `nodes`
        (`(node, bought)`) changed, in order: `(total, order)`, None when the batch declines
        it, or `BELOW` when `floor` is given and the total is proven not above it. At most as
        many socket changes as sockets and node changes as nodes."""
        self._fill(sockets, nodes)
        ns, nn = len(sockets), len(nodes)
        out = self._out
        got = self._lib.hb_trial_try(
            self._h,
            ns,
            self._sockets,
            self._cards,
            nn,
            self._nodes,
            self._bought,
            0 if floor is None else 1,
            0.0 if floor is None else floor,
            C.byref(out),
        )
        if got < 0:
            raise ValueError("invalid trial")
        if got == 1:
            self._pending = None
            return BELOW
        self._pending = None if out.status else (out.total, tuple(out.order))
        return self._pending

    def most(self, sockets, floor: float) -> tuple[float, bool] | None:
        """What the state with `sockets` changed totals at most, and whether that is its exact total:
        the total, or `floor` where it is proven not above it. None when the batch declines it."""
        got = self.trial(sockets, floor=floor)
        if got is None:
            return None
        return (floor, False) if got is BELOW else (got[0], True)

    def measure(self, sockets=(), nodes=()) -> float | None:
        """What the state with those changes is worth (`hb_trial_measure`): in proportion to the
        score constant when only that moves, else the exact total; None when it is declined."""
        self._pending = None
        self._fill(sockets, nodes)
        got = self._lib.hb_trial_measure(
            self._h,
            len(sockets),
            self._sockets,
            self._cards,
            len(nodes),
            self._nodes,
            self._bought,
            C.byref(self._worth),
        )
        if got < 0:
            raise ValueError("invalid trial")
        return None if got else self._worth.value

    def trust(self, on: bool = True, memo: TrialMemo | None = None) -> None:
        """`hb_trial_trust`: bounded trials answered by the score constant alone, and by what a walk
        of the same terms gave (`memo`)."""
        self._memo = memo if on else None
        self._lib.hb_trial_trust(self._h, 1 if on else 0, None if self._memo is None else self._memo.handle)

    def keep(self) -> None:
        """The last exact trial becomes the state; ValueError when none waits (after a bounded
        trial, another `keep` or a `deal`)."""
        if self._lib.hb_trial_keep(self._h):
            raise ValueError("no exact trial to keep")
        self.state = self._pending

    def deal(
        self,
        team: Sequence[int],
        is_team: Sequence[bool],
        kinds: Sequence[Sequence[int]],
        passes: int,
        restore: Sequence[tuple[int, int]] = (),
        unlisted: Mapping[int, int] | None = None,
    ) -> tuple[list[int], DealResult] | None:
        """The exact Connect deal's search from the state (`hb_trial_deal`): `team` the team's
        sockets in search order, `is_team` per socket, `kinds` each card class's cards
        (ascending, strongest class first), `restore` `(socket, the account's card or -1)` in
        order. `unlisted`: `{card: its class}` of cards in no class's list, which no move picks
        (a card held in a socket outside `team` and `restore` stays there). `(the answer's cards
        per socket, its counts and values)`; None when the state itself is declined. The answer
        is the state afterwards (`state` too), and `keep()` has no trial to take until the next
        one."""
        layout = self._held[0].layout.contents
        if len(is_team) != layout.sockets:
            raise ValueError("say of every socket whether it is the team's")
        cards = layout.cards
        card_kind = [-1] * cards
        flat: list[int] = []
        start = [0]
        for k, pool in enumerate(kinds):
            for c in pool:
                card_kind[c] = k
            flat.extend(pool)
            start.append(len(flat))
        for c, k in (unlisted or {}).items():
            card_kind[c] = k
        arrays = (
            (I * max(1, len(team)))(*team),
            (C.c_uint8 * max(1, len(is_team)))(*(1 if t else 0 for t in is_team)),
            (I * len(start))(*start),
            (I * max(1, len(flat)))(*flat),
            (I * max(1, cards))(*card_kind),
            (I * max(1, len(restore)))(*(s for s, _ in restore)),
            (I * max(1, len(restore)))(*(c for _, c in restore)),
        )
        spec = Deal(
            len(team),
            arrays[0],
            arrays[1],
            len(kinds),
            arrays[2],
            arrays[3],
            arrays[4],
            passes,
            len(restore),
            arrays[5],
            arrays[6],
        )
        result = DealResult()
        got = self._lib.hb_trial_deal(self._h, C.byref(spec), C.byref(result))
        # the state is whatever the search stands on, and no trial waits for `keep`
        self._pending = None
        occupants = (I * max(1, len(is_team)))()
        self._lib.hb_trial_state(self._h, occupants, C.byref(self._out))
        self.state = None if self._out.status else (self._out.total, tuple(self._out.order))
        if got < 0:
            if got == -2:
                raise MemoryError("no memory for the deal's search")
            raise ValueError("invalid deal search")
        if got == 1:
            return None
        return list(occupants)[: len(is_team)], result

    def many(
        self, moves: Sequence[Sequence[tuple[int, int]]], first: int = -1, floor: float = 0.0
    ) -> tuple[int, list[float | None], int]:
        """`hb_trial_many`: the `moves` (each `(socket, card or -1)` changes) on the state. `first`
        -1: `(-1, each move's exact total or None when declined, moves scored)`. `first` 0: the
        first move above `floor`, 1: at least `floor`, becomes the state: `(its index or -1, [],
        moves scored)`. No trial waits for `keep` afterwards."""
        start = [0]
        sockets: list[int] = []
        cards: list[int] = []
        for move in moves:
            for s, c in move:
                sockets.append(s)
                cards.append(c)
            start.append(len(sockets))
        n = len(moves)
        totals = (D * max(1, n))()
        tried = I()
        got = self._lib.hb_trial_many(
            self._h,
            n,
            (I * len(start))(*start),
            (I * max(1, len(sockets)))(*sockets),
            (I * max(1, len(cards)))(*cards),
            first,
            floor,
            totals,
            C.byref(tried),
        )
        self._pending = None
        if got < -1:
            raise ValueError("invalid trial moves")
        if got >= 0:
            self._lib.hb_trial_state(self._h, None, C.byref(self._out))
            self.state = None if self._out.status else (self._out.total, tuple(self._out.order))
        values = [None if t != t else t for t in totals[:n]] if first < 0 else []
        return got, values, tried.value

    def counts(self) -> dict[str, int]:
        """How the trials were answered: the state's own move, replayed, walked, bounded,
        declined."""
        out = (C.c_int64 * 5)()
        self._lib.hb_trial_counts(self._h, out)
        return dict(zip(("same", "replayed", "walked", "bounded", "declined"), out, strict=True))

    def close(self) -> None:
        if self._h:
            self._lib.hb_trial_close(self._h)
            self._h = None

    def __enter__(self) -> Trial:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class PoolTerms(C.Structure):
    """`HbPool` (`score_trial.h`): the charts of a pool and its song bonus's terms."""

    _fields_ = [
        ("layout", C.POINTER(Layout)),
        ("charts", I),
        ("first", PI),
        ("share", PD),
        ("at", C.POINTER(PI)),
        ("terms", I),
        ("slope", PD),
        ("cap", PD),
        ("amount_at", PI),
        ("amount_node", PI),
        ("amount", PD),
        ("of_at", PI),
        ("of_term", PI),
        ("of_amount", PD),
    ]


class PoolPlan(C.Structure):
    """`HbPoolPlan` (`score_trial.h`)."""

    _fields_ = [
        ("handles", C.POINTER(C.c_void_p)),
        ("occupants", PI),
        ("bought", PB),
        ("multiplier", PD),
        ("supply", PD),
        ("bonus", D),
    ]


class Pool:
    """A pool's charts as the library reads them: `shares`, `parts` (how many handles each chart's
    program opens), `at` (each chart's index of the layout's nodes, -1 for none; None: the
    layout's own) and the song bonus's `terms`, `(slope, cap, [(node, amount)])` each."""

    def __init__(self, layout: Layout, shares, parts, at, terms=()) -> None:
        if any(not 0 <= node < layout.nodes for _slope, _cap, amounts in terms for node, _ in amounts):
            raise ValueError("a song bonus term names a node the board does not have")
        first = [0]
        for n in parts:
            first.append(first[-1] + n)
        self.layout, self.first = layout, first
        starts, flat = [0], []
        by_node: list[list] = [[] for _ in range(layout.nodes)]
        for t, (_slope, _cap, amounts) in enumerate(terms):
            flat += amounts
            starts.append(len(flat))
            for node, amount in amounts:
                by_node[node].append((t, amount))
        of_starts, of = [0], []
        for entries in by_node:
            of += entries
            of_starts.append(len(of))
        nodes = [None if a is None else (I * max(1, len(a)))(*a) for a in at]
        self.terms = PoolTerms(
            C.pointer(layout),
            len(parts),
            (I * len(first))(*first),
            (D * max(1, len(shares)))(*shares),
            (PI * max(1, len(nodes)))(*(PI() if a is None else C.cast(a, PI) for a in nodes)),
            len(terms),
            _doubles(slope for slope, _cap, _amounts in terms),
            _doubles(cap for _slope, cap, _amounts in terms),
            (I * len(starts))(*starts),
            _ints(node for node, _amount in flat),
            _doubles(amount for _node, amount in flat),
            (I * len(of_starts))(*of_starts),
            _ints(t for t, _amount in of),
            _doubles(amount for _t, amount in of),
        )
        self._held = nodes


def _doubles(values) -> C.Array:
    values = list(values)
    return (D * max(1, len(values)))(*values)


def _ints(values) -> C.Array:
    values = list(values)
    return (I * max(1, len(values)))(*values)


class PoolTrial(_Changes):
    """A plan on every chart of `pool`: `handles`, each chart's `Trial`s on the cards `occupants` and
    the nodes `bought`, and the changes tried on all of them at once. `bonus`: the pool's song
    bonus on the plan."""

    def __init__(self, pool: Pool, handles: Sequence[Trial], occupants: Sequence[int], bought: bytes) -> None:
        if (
            len(handles) != pool.first[-1]
            or len(bought) != pool.layout.nodes
            or len(occupants) != pool.layout.sockets
        ):
            raise ValueError("the plan is not of the pool's charts, nodes and sockets")
        if any(h._h is None for h in handles):
            raise ValueError("a handle of the plan is closed")
        self._lib = load()
        self._pool, self._handles = pool, handles
        self._plan = PoolPlan(
            (C.c_void_p * max(1, len(handles)))(*(h._h for h in handles)),
            _ints(occupants),
            (C.c_uint8 * max(1, len(bought))).from_buffer_copy(bought or b"\0"),
            (D * max(1, len(bought)))(),
            (D * max(1, pool.terms.terms))(),
        )
        self.bonus = 0.0
        if pool.terms.terms:
            _pool_said(self._lib.hb_pool_state(C.byref(pool.terms), C.byref(self._plan)))
            self.bonus = self._plan.bonus
        self._make_room()
        self._worth = D()

    def measure(self, sockets=(), nodes=()) -> float | None:
        """`Trial.measure` of the plan with those changes: the charts' by their shares, and the song
        bonus there; None when a chart declines it."""
        self._fill(sockets, nodes)
        got = self._lib.hb_pool_measure(
            self._pool.terms,
            self._plan,
            len(sockets),
            self._sockets,
            self._cards,
            len(nodes),
            self._nodes,
            self._bought,
            self._worth,
        )
        return None if _pool_said(got) else self._worth.value

    def close(self) -> None:
        """Let the handles go, before they are closed: a measure asked later is an invalid trial."""
        for k in range(len(self._handles)):
            self._plan.handles[k] = None
        self._handles = ()


def _pool_said(got: int) -> int:
    if got == -2:
        raise MemoryError("no memory for a pool's measure")
    if got < 0:
        raise ValueError("invalid trial")
    return got


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", action="store_true")
    print(build(parser.parse_args().build))
