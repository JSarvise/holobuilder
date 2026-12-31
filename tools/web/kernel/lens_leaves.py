"""Batch the prepared outcomes of independent lens leaves in worker input order."""

import array
import ctypes as C
import struct
import threading
from functools import lru_cache

import cdvar
import notewalk

from hbuilder.domain import song
from hbuilder.domain.board import (
    _GENERATION_BY_GROUPING,
    _GROUPING_KEY,
    GROUPING_ALL_CAP,
    SONG_ALL_CAP_PERMIL,
    STAT_NAMES,
    BoardModel,
    _is_grouping_all,
)
from hbuilder.domain.collection import member_power_up

I = C.c_int32
D = C.c_double
PD = C.POINTER(D)
_row = struct.Struct("=10i9d")
_orders = bytes(i for p in song._PERMUTATIONS for i in p)


@lru_cache(maxsize=160)
def _recipients(group, places):
    fn = cdvar.load().hb_lens_recipients
    fn.argtypes = [C.c_char_p, I, I, C.POINTER(C.c_uint8)]
    fn.restype = None
    out = (C.c_uint8 * 120)()
    fn(_orders, group, places, out)
    return bytes(out)


def _tie_groups(members, recipes, tied):
    columns = [_recipients(sum(1 << i for i in group), places) for _, _, _, group, places in tied]
    flags = {}
    for p, masks in enumerate(zip(*columns, strict=True)):
        if masks not in flags:
            flags[masks] = [False] * 120
        flags[masks][p] = True
    outcomes = []
    for masks, allowed in flags.items():
        outcome = list(recipes)
        for mask, (k, resolved, above, _, _) in zip(masks, tied, strict=True):
            r, state, idx, _ = recipes[k]
            paid = above | frozenset(c.id for i, c in enumerate(members) if mask & (1 << i))
            outcome[k] = (r, state, idx, song._support_targets(resolved, paid))
        outcomes.append((outcome, tuple(allowed)))
    return tuple(outcomes)


class Leaf(C.Structure):
    _fields_ = [
        ("terms", C.c_char_p),
        ("nterms", I),
        ("notes", I),
        ("variants", I),
        ("nrates", I),
        ("times", PD),
        ("prefix", PD),
        ("cues", PD),
        ("cooldowns", PD),
        ("rates", PD),
        ("before_yellow", D),
        ("yellow", D * 2),
        ("cap", D),
        ("skill_up", D),
        ("allowed", C.POINTER(C.c_uint8)),
        ("plain", cdvar._PlainWalk),
        ("out", PD),
        ("status", I),
        ("host", I),
        ("gate", I),
        ("combo", I),
        ("duration", D),
        ("rider_q", PD),
    ]


@lru_cache(maxsize=1)
def function():
    fn = cdvar.load().hb_lens_leaves
    fn.argtypes = [C.POINTER(Leaf), I]
    fn.restype = None
    return fn


@lru_cache(maxsize=1)
def _power_kernel():
    fn = cdvar.load().hb_lens_board_power
    fn.argtypes = [PD, PD, D, PD]
    fn.restype = D
    return fn


_addend = struct.Struct("=dQii")
_base_rate = struct.Struct("=dii")
_SCOPES = {"account": 0, "member": 1, "leader": 2, "grouping": 3}
_STATS = {stat: i for i, stat in enumerate((*STAT_NAMES, _GROUPING_KEY))}
_groups: dict[str, int] = {}
_groups_lock = threading.Lock()


class _Addends(C.Structure):
    _fields_ = [("flat", D * 12), ("addends", C.c_char_p), ("grouped", I), ("count", I)]


class _BaseCard(C.Structure):
    _fields_ = [("flat", D * 4), ("rates", C.c_char_p), ("count", C.c_int64)]


class _Packed:
    """A record the kernel reads and its address. A pickle carries nothing of it: it is packed
    again where it is loaded."""

    __slots__ = ("address", "record")

    def __init__(self, record):
        self.address, self.record = C.addressof(record), record

    def __reduce__(self):
        return type(None), ()


def _group_bits(names):
    """`names` as a mask, a bit per group: a board names it by its token and a card by the token
    or the name on display (`board._reaches`)."""
    mask = 0
    for given in names:
        name = _GENERATION_BY_GROUPING.get(given, given)
        bit = _groups.get(name)
        if bit is None:
            with _groups_lock:
                bit = _groups.setdefault(name, len(_groups))
        mask |= 1 << bit
    return mask


def _packed_board(digest):
    """The address of a digest's stat effects as `BoardAddends`, kept on the digest."""
    kept = digest.packed
    if kept is None:
        flat, grouped, rates = [0.0] * 12, [], []
        for effect in digest.stat_effects:
            if effect.conditional or effect.kind not in ("stat", "rate"):
                continue
            scope, groups = _SCOPES[effect.scope], 0
            if scope == 3:
                groups = _group_bits((effect.grouping,))
            if _is_grouping_all(effect):
                stats = (3,)
            else:
                stats = (0, 1, 2) if effect.stat == "all" else (_STATS[effect.stat],)
            for stat in stats:
                if effect.kind == "rate":
                    rates.append(_addend.pack(effect.value, groups, scope, stat))
                elif scope == 3:
                    grouped.append(_addend.pack(effect.value, groups, scope, stat))
                else:
                    flat[scope * 4 + stat] += effect.value
        addends = b"".join((*grouped, *rates))
        record = _Addends((D * 12)(*flat), addends, len(grouped), len(grouped) + len(rates))
        kept = digest.packed = _Packed(record)
    return kept.address


def _packed_base(base, card, card_key):
    """The address of a base's sums for one card as `BaseCard`, kept on the base."""
    kept = base.packed.get(card_key)
    if kept is None:
        total, _count, boards = base.terms(card, card_key)
        rates = [
            _base_rate.pack(value, place, _STATS[stat]) for place, _, ops in boards for stat, value in ops
        ]
        record = _BaseCard((D * 4)(*(total.get(stat, 0.0) for stat in _STATS)), b"".join(rates), len(rates))
        kept = base.packed[card_key] = _Packed(record)
    return kept.address


@lru_cache(maxsize=1)
def _sums_kernel():
    fn = cdvar.load().hb_lens_board_sums
    fn.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p, I, D, PD]
    fn.restype = D
    return fn


_team_held: tuple = (None,)  # the last team whose boards were summed, and its rows


def _team_rows(team):
    """`(team, card keys, holomem -> its members as bits, stats, groups)`, kept for the last team:
    a team is scored on one board per singer context."""
    global _team_held
    held = _team_held
    if held[0] is not team:
        own: dict[str, int] = {}
        for i, card in enumerate(team.members):
            own[card.member] = own.get(card.member, 0) | 1 << i
        held = _team_held = (
            team,
            [(card.id, card.member, frozenset(card.generations)) for card in team.members],
            own,
            array.array("d", [card.stat(stat) for card in team.members for stat in STAT_NAMES]),
            array.array("Q", [_group_bits(card.generations) for card in team.members]),
        )
    return held


_NO_BASE = _Packed(_BaseCard())  # nothing summed beforehand


def _board_power(team, board, shares):
    """The board's Overall Power for the team, summed in C over the model's base, or board by board
    when it has none; the members' parts go to `shares`. The flat values are whole
    (`BoardModel._flat_exact`)."""
    _team, keys, own, stats, groups = _team_rows(team)
    base, digests, special = board._base, board._digests, board._base_special
    before, leader = {} if base is None else base.digests, team.leader.member
    if base is None:
        changed = [(holomem, i) for i, (holomem, d) in enumerate(digests.items()) if d.stat_effects]
        cards = array.array("q", [_NO_BASE.address] * len(team.members))
    else:
        changed = list(special.items())
        if leader not in special and leader in base.index:
            changed.append((leader, base.index[leader]))
            changed.sort(key=lambda change: change[1])
        cards = array.array(
            "q", [_packed_base(base, card, key) for card, key in zip(team.members, keys, strict=True)]
        )
    rows = array.array("q")
    for holomem, place in changed:
        old = before.get(holomem)
        rows.extend(
            (
                place,
                own.get(holomem, 0),
                holomem == leader,
                0 if old is None else _packed_board(old),
                _packed_board(digests[holomem]),
            )
        )
    return _sums_kernel()(
        cards.buffer_info()[0],
        stats.buffer_info()[0],
        groups.buffer_info()[0],
        rows.buffer_info()[0],
        len(changed),
        GROUPING_ALL_CAP,
        shares,
    )


def mounted_power(team, cfg, off):
    """Reapply board buckets to deck-screen stat subtotals whose skills ignore uptime."""
    board = cfg.board
    if (
        type(board) is not BoardModel
        or len(team.members) != 5
        or (team.leader.costume_skill is not None and team.leader.costume_skill.kind != "COSTUME")
        or off.power_up_bases is None
        or off.overall_power_stat_sum is None
        or any(c.pool == "stat" and c.slot_kind not in ("PASSIVE", "costume") for c in off.contributions)
    ):
        return None
    shares = (D * 5)()
    if board._flat_exact:
        power = _board_power(team, board, shares)
    else:
        rows = []
        for card in team.members:
            flat, rates = board._terms(card, team.leader.member)
            for stat in STAT_NAMES:
                rows.extend((flat.get(stat, 0.0), rates.get(stat, 0.0), card.stat(stat)))
        power = _power_kernel()(cdvar._doubles(rows), cdvar._doubles([0.0] * 5), GROUPING_ALL_CAP, shares)
    total = off.overall_power_stat_sum + power
    bases = tuple(base + delta for base, delta in zip(off.power_up_bases, shares, strict=True))
    permyriad = cfg.account.power_up_permyriad if cfg.account is not None else None
    total += off.memory_bonus or 0
    total += member_power_up(bases, permyriad) or 0
    return song.OverallPower(total, bases, tuple(c.id for c in team.members), permyriad)


def prepare(team, chart, cfg, power, variants):
    if cfg.board is None:
        return None
    resolved = song.prepare_lens_outcomes(
        team.members, team.leader, chart, cfg, power, _tie_groups, changing_cooldowns=bool(variants)
    )
    if resolved is None:
        return None
    outcomes, note_times, note_weights, perfect, fever_bonus, chart_power, rates, skill, yellow_total = (
        resolved
    )
    members = tuple(c.member for c in team.members)
    plain_cd = tuple(cfg.board.uptime_for(h)[1] for h in members)
    cooldowns = cdvar._doubles((*song._variant_cooldowns(tuple(variants), members, plain_cd), *plain_cd))
    count = len(variants) + 1
    leaves = []
    weights = note_weights if fever_bonus is None else song._screen_weights(note_weights, fever_bonus)
    times, prefix = cdvar._chart_arrays(note_times, weights)
    _, cues = notewalk._chart_arrays(note_times, chart.special_cues)
    _, w, *_ = notewalk._weights(note_weights)
    fever = (None, 0.0, 0.0) if fever_bonus is None else notewalk._fever_args(fever_bonus)
    cast = set(cfg.board._holomem_names(chart.singers))
    yellow = (yellow_total, 0.0)
    if 0 < len(cast) <= 2:
        parts = [cfg.board._song_score_bonus_by_holomem.get(h, {}).get(chart.singer_type, 0.0) for h in cast]
        yellow = (parts[0], parts[1] if len(parts) == 2 else 0.0)
    for (terms, rider_q, hosts), sources, allowed in outcomes:
        rows = b"".join(_row.pack(*row, *sources.get(i, (0.0, 0.0))) for i, row in enumerate(terms))
        host = hosts[0] if hosts else (-1, 0, 0, 0.0)
        leaves.append(
            Leaf(
                rows,
                len(terms),
                len(note_times),
                count,
                len(rates),
                times,
                prefix,
                cues,
                cooldowns,
                cdvar._doubles(rates),
                chart_power
                * song.SCORE_COEFFICIENT
                * song.run_coefficient(chart, team.members, cfg)
                / perfect,
                (D * 2)(*yellow),
                SONG_ALL_CAP_PERMIL / 1000,
                skill,
                None if allowed is None else notewalk._allowed_mask(allowed),
                cdvar._PlainWalk(w, None, None, None, *fever),
                None,
                0,
                *host,
                cdvar._doubles(rider_q),
            )
        )
    lift = 0.0 if fever_bonus is None else fever_bonus.scale * song.FEVER_SCREEN_BIAS * sum(fever_bonus.notes)
    return leaves, lift


def score(prepared):
    records = [leaf for item in prepared if item is not None for leaf in item[0]]
    batch = (Leaf * len(records))(*records)
    if records:
        # A prepared leaf is read-only. Independent callers can score the same
        # recipes concurrently; only the records copied into this call carry scratch.
        capacity = max(leaf.notes for leaf in records)
        base = (D * capacity)()
        extra, bits = (C.c_uint64 * capacity)(), (C.c_uint64 * capacity)()
        outputs = [(D * leaf.variants)() for leaf in records]
        for leaf, output in zip(batch, outputs, strict=True):
            leaf.plain.base, leaf.plain.extra, leaf.plain.bits = base, extra, bits
            leaf.out = output
        function()(batch, len(records))
    pos = 0
    results = []
    for item in prepared:
        if item is None:
            results.append(None)
            continue
        leaves, lift = item
        group = batch[pos : pos + len(leaves)]
        pos += len(leaves)
        if any(leaf.status for leaf in group):
            results.append(None)
            continue
        n = group[0].variants - 1
        best = min(group, key=lambda leaf: (-leaf.out[n], tuple(leaf.plain.order)))
        results.append(
            (
                best.out[n],
                tuple(best.plain.order),
                [max(leaf.out[v] for leaf in group) + lift for v in range(n)],
            )
        )
    return results
