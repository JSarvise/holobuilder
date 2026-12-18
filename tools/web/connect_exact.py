"""The Connect cards of a planned team, chosen by the score the row is served at.

The leaf deals the cards of a plan with a matching on a linear surrogate (each card's lift of
the Unit Score where it sits), the same deal whatever the row is ranked by. Here the deal is
searched with the row's own exact score instead: every candidate deal is scored on the plan's
very boards by the exact board score batch (`kernel/score_batch`), and a change is kept only
when that score rises.

A class is the full reach and permil together. Even for identical cards the
donors need separate trials. The initial walk is followed by swaps and short
cycles, returns and chains through the reserve. Small assignment spaces are
enumerated by class, including unused cards and empty sockets. A bounded
beam explores additional assignments in compact problems above that budget.
Larger problems also try a fresh capacitated assignment on measured gains.

`HB_CONNECT_EXACT=0` turns it off: the leaf's deal stands.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from itertools import combinations
from math import comb
from typing import Any

ENABLED = os.environ.get("HB_CONNECT_EXACT", "1") != "0"
# passes over the team's sockets; the search stops at the first pass that changes nothing
PASSES = 3
# how a deal is scored: "1" on a trial handle (`score_batch.Trial`: each candidate scored
# against the deal the search stands on, recomputing only what its cards move), "0" one batch
# call per candidate, "check" both, raising where they differ
TRIAL = os.environ.get("HB_CONNECT_TRIAL", "1")


class _Levels:
    """`SocketMap`'s `levels`: each card at the Connect level whose permil the leaf holds for it."""

    def __init__(self, skilltree: Mapping, cards: Mapping) -> None:
        self._tree, self._cards = skilltree, cards

    def for_card(self, card: str) -> tuple[int, None]:
        permil = int(self._cards[card][1])
        steps = self._tree["connect"][self._tree["card_connect"][card]]["levels"]
        return next(i + 1 for i, step in enumerate(steps) if int(step["v"]) == permil), None


def _bought(keys, names, whole) -> list[bool]:
    """Keep the assembled bench nodes on boards outside the purchase plan."""
    planned = {names[c]: set(entry["nodes"]) for c, entry in whole.items() if c in names}
    return [name not in planned or node in planned[name] for name, node in keys]


def deal(
    ctx,
    team,
    chart,
    tree_for,
    budget_for,
    whole: Mapping,
    account: Mapping | None = None,
    info: dict | None = None,
    flow: bool = True,
) -> dict | None:
    """`{(chr, socket): card}` for `team` on the plan `ctx` holds (`board_state`, the bench,
    `socket_bench`), scored as `ctx.cfg` scores it on `chart`; None when no deal beats the
    leaf's own (or the batch cannot score this board: the leaf's deal stands).

    `whole`: the plan's every board (`{chr: {nodes}}`), for the sockets it unlocks. `account`:
    the cards the account has in its sockets (`{chr: {slots}}`), kept wherever the score is the
    same. `info` receives what the search did. `flow` False: a problem too large to enumerate
    keeps the walk's deal, without the capacitated assignment (`connect_flow`). With pinned
    sockets (`board_plan.PinnedConnectCards`) the deal keeps every pinned card where it is: the
    search runs once, on the reduced problem, with the open pinned sockets out of the sockets it
    deals and every pinned card out of the cards it moves (`_without_pins`)."""
    try:
        import score_batch as batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415
    except ImportError:
        return None
    from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

    cards = every = ctx.connect_cards or {}
    names = ctx.name_by_chr or {}
    if not cards or not names:
        return None
    developed = develop_team(ctx, team, tree_for, budget_for, chart)
    first = {(p.chr, p.socket): p.card for p in developed.sockets}
    program = BoardProgram(
        developed.board, team, chart, ctx.cfg, absolute=bool(ctx.cfg.song_absolute_deck_power)
    )
    unlocked = sorted(
        (names[c], n)
        for c, entry in whole.items()
        if c in names
        for n in entry["nodes"]
        if n.startswith("S-")
    )
    open_sockets = set(unlocked)
    if any((names.get(c), s) not in open_sockets for c, s in first) or any(
        card not in cards for card in first.values()
    ):
        return None
    atlas = SocketMap(program.keys, unlocked, sorted(cards), ctx.skilltree, _Levels(ctx.skilltree, cards))
    bought = _bought(program.keys, names, whole)
    scored = 0

    def value(candidate: Mapping) -> float | None:
        nonlocal scored
        scored += 1
        values = atlas.place({(names[c], s): card for (c, s), card in candidate.items()})
        for i, active in enumerate(bought):
            if not active:
                values[i] = 0.0
        move = program.move(values)
        got = None if move is None else batch.score([move])[0]
        return None if got is None else got[0]

    singers = getattr(chart, "singers", ()) or ()

    def search(cards, unlocked, first, account, info, held=None) -> dict | None:
        nonlocal scored
        scored = 0
        if TRIAL == "0":
            return _search(
                value,
                team,
                names,
                cards,
                unlocked,
                first,
                account,
                info,
                lambda: scored,
                singers,
                program,
                atlas,
                bought,
                flow,
                held,
            )
        native_info: dict = {}
        got = _native(
            program,
            atlas,
            team,
            names,
            cards,
            unlocked,
            first,
            account,
            native_info,
            singers,
            bought,
            flow,
            {card: every[card] for card in every if card not in cards},
        )
        if TRIAL == "check":
            plain_info: dict = {}
            plain = _search(
                value,
                team,
                names,
                cards,
                unlocked,
                first,
                account,
                plain_info,
                lambda: scored,
                singers,
                program,
                atlas,
                bought,
                flow,
                held,
            )
            trials = native_info.pop("trials", None)
            if got != plain or native_info != plain_info:
                raise AssertionError(
                    f"the trial handle's deal {got!r} {native_info!r} differs from the batch's {plain!r} {plain_info!r}"
                )
            native_info["trials"] = trials
        if info is not None:
            info.update(native_info)
        return got

    pins = pinned_sockets(cards)
    if not pins:
        return search(cards, unlocked, first, account, info)
    back = {name: c for c, name in names.items()}
    held = {
        (c, s): card
        for c, sockets in pins.items()
        for s, card in sockets.items()
        if (names.get(c), s) in open_sockets
    }
    kept = {card for sockets in pins.values() for card in sockets.values()}
    # the deal around the pins, from the leaf's (which holds them) or with them put back
    start = {**{k: card for k, card in first.items() if k not in held and card not in kept}, **held}
    got = search(
        _without_pins(cards, kept),
        [u for u in unlocked if (back[u[0]], u[1]) not in held],
        start,
        _unpinned_account(account, held),
        info,
        held,
    )
    # a deal that does not hold every pin is never answered: the start holds them
    if got is None or not _keeps_pins(got, held, kept):
        return start if start != first else None
    return got


def _keeps_pins(deal: Mapping, held: Mapping, kept: AbstractSet) -> bool:
    """Whether `deal` holds each pinned card of an open socket there (`held`) and no pinned card
    (`kept`) anywhere else."""
    return all(deal.get(k) == card for k, card in held.items()) and all(
        card not in kept or held.get(k) == card for k, card in deal.items()
    )


def _without_pins(cards: Mapping, kept: AbstractSet) -> dict:
    """The cards a deal may move: `cards` but the pinned ones (`kept`)."""
    return {k: v for k, v in cards.items() if k not in kept}


def _unpinned_account(account: Mapping | None, held: Mapping) -> dict | None:
    """`account` (`{chr: {slots}}`) without the sockets and cards `held` keeps in place."""
    if account is None:
        return None
    kept = set(held.values())
    return {
        c: {
            **entry,
            "slots": {
                s: card
                for s, card in (entry.get("slots") or {}).items()
                if (c, s) not in held and card not in kept
            },
        }
        for c, entry in account.items()
        if isinstance(entry, Mapping)
    }


def _setup_opened(ctx, data: Mapping, board, team_chrs: AbstractSet[str], pins: Mapping) -> set:
    """The sockets a common setup (`common_board.payload` `data`, `board` its `CommonBoard`) opens,
    as `(chr, socket)`: the team boards' bought sockets, the off-team boards' (the account's
    unlocked ones, or those its `bench_nodes` buys), every socket it states a card in, and the
    root of any of those boards where `pins` pins it (a board's root is open whatever it buys)."""
    from hbuilder.domain.skilltree import ROOT_NODE  # noqa: PLC0415

    bench_open = {c: set(v or {}) for c, v in (ctx.bench_sockets or {}).items() if c not in team_chrs}
    for c, v in (data.get("bench_nodes") or {}).items():
        bench_open[str(c)] = {str(n) for n in v if str(n).startswith("S")}
    opened = {(c, n) for c, nodes in board.nodes.items() for n in nodes if n.startswith("S")}
    opened |= {(c, s) for c, v in bench_open.items() for s in v}
    opened |= {key for key, _card in board.deal}
    opened |= {(c, ROOT_NODE) for c in (*board.nodes, *bench_open) if ROOT_NODE in (pins.get(c) or {})}
    return opened


def _setup_held(opened: AbstractSet, pins: Mapping, cards: Mapping) -> tuple[dict, set]:
    """`(held, kept)` of a setup opening `opened`: each pinned card whose socket it opens, in that
    socket (`{(chr, socket): card}`), and every pinned card."""
    held = {
        (c, s): card
        for c, sockets in pins.items()
        for s, card in sockets.items()
        if (c, s) in opened and card in cards
    }
    return held, {card for sockets in pins.values() for card in sockets.values()}


def _with_deal(data: Mapping, deal: Mapping, team_chrs: AbstractSet[str]) -> dict:
    """The setup `data` (`common_board.payload`) with the Connect deal `deal` (`{(chr, socket):
    card}`) in place of its own; every off-team board it names stays named."""
    new = {key: (dict(value) if isinstance(value, Mapping) else value) for key, value in data.items()}
    new["team"] = {
        c: {**entry, "slots": {s: card for (owner, s), card in sorted(deal.items()) if owner == c}}
        for c, entry in data["team"].items()
    }
    bench = set(data.get("bench_slots") or {}) | {c for c, _s in deal if c not in team_chrs}
    new["bench_slots"] = {
        c: {s: card for (owner, s), card in sorted(deal.items()) if owner == c} for c in sorted(bench)
    }
    return new


def pinned_setup(ctx, data: Mapping, leader_id: str, member_ids: Sequence[str]) -> tuple[Mapping, bool]:
    """`(the setup, whether its deal broke a pin)`: a common setup (`common_board.payload`) whose
    deal keeps the pins the Connect cards of `ctx` hold (`board_plan.PinnedConnectCards`) as it
    is, else with its deal repaired -- each pinned card in its socket where the setup opens it,
    no pinned card anywhere else and no other card in a pinned socket (the sockets so emptied
    stay empty). `data` itself without a pin.

    Raises ValueError where the setup's purchase does not buy a pinned socket the account has
    bought (a team board's `nodes`, or an off-team board its `bench_nodes` re-plans without it):
    no deal gives that socket back, the setup needs a new plan."""
    from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415
    from hbuilder.domain.skilltree import ROOT_NODE  # noqa: PLC0415
    from hbuilder.solver import common_board as cb  # noqa: PLC0415

    pins = pinned_sockets(getattr(ctx, "connect_cards", None))
    if not pins:
        return data, False
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
    board = cb.from_payload(data)
    bought: dict[str, AbstractSet[str]] = {
        str(c): {str(n) for n in v} for c, v in (data.get("bench_nodes") or {}).items()
    }
    bought.update(board.nodes)
    refunded = sorted(
        (c, s)
        for c, sockets in pins.items()
        for s, card in sockets.items()
        if s != ROOT_NODE and c in bought and s not in bought[c] and card in (ctx.connect_cards or {})
    )
    if refunded:
        where = ", ".join(f"{c} {s}" for c, s in refunded)
        raise ValueError(f"the setup does not buy the pinned socket {where}: it needs a new plan")
    stated = dict(board.deal)
    held, kept = _setup_held(_setup_opened(ctx, data, board, team_chrs, pins), pins, ctx.connect_cards or {})
    if _keeps_pins(stated, held, kept):
        return data, False
    deal = {key: card for key, card in stated.items() if key not in held and card not in kept}
    return _with_deal(data, {**deal, **held}, team_chrs), True


def _native(
    program,
    atlas,
    team,
    names,
    cards,
    unlocked,
    first,
    account,
    info,
    singers=(),
    bought=None,
    flow=True,
    held: Mapping | None = None,
) -> dict | None:
    """`_search` as one search on a trial handle (`score_batch.Trial.deal`): the same trials in
    the same order, kept by the same rules, each scored on the handle. `held`: the cards (`card
    -> (shape, permil)`) that stay in sockets outside `unlocked`, in no class the search moves."""
    index = {key: i for i, key in enumerate(atlas.sockets)}
    occupants = [-1] * len(atlas.sockets)
    for (c, s), card in first.items():
        occupants[index[names[c], s]] = atlas.cards[card]
    handle = program.trial(atlas.layout, occupants, bought)
    if handle is None:
        return None
    with handle:
        team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)} | set(singers)
        back = {name: c for c, name in names.items()}
        order = sorted((back[name], s) for name, s in unlocked if back[name] in team_chrs)
        _kind, by_kind, kinds = _classes(cards)
        opened = sorted((back[name], s) for name, s in unlocked)
        home = _home(opened, account, cards, first)
        restore = [(index[names[c], s], atlas.cards.get(home.get((c, s)), -1)) for c, s in opened]
        pools = [[atlas.cards[card] for card in by_kind[k]] for k in kinds]
        # a held card is of its own class, listed in no pool: no move takes it
        unlisted = {}
        for card, (shape, permil) in sorted((held or {}).items()):
            k = (repr(shape), int(permil))
            if k not in kinds:
                kinds = [*kinds, k]
                pools.append([])
            unlisted[atlas.cards[card]] = kinds.index(k)
        found = handle.deal(
            [index[names[c], s] for c, s in order],
            [back[name] in team_chrs for name, _s in atlas.sockets],
            pools,
            PASSES,
            restore,
            unlisted,
        )
        info["trials"] = handle.counts()
        if found is not None:
            refine(
                handle,
                found,
                restore,
                {i: cards[c] for c, i in atlas.cards.items() if c in cards},
                program,
                atlas,
                bought=bought,
                counts=info["trials"],
                flow=flow,
            )
    if found is None:
        return None
    final, result = found
    by_index = {i: card for card, i in atlas.cards.items()}
    current = {
        (back[name], s): by_index[final[i]] for i, (name, s) in enumerate(atlas.sockets) if final[i] >= 0
    }
    info.update(
        scored=result.scored,
        start=result.start,
        value=result.value,
        changed=sum(1 for k in set(current) | set(first) if current.get(k) != first.get(k)),
        restored=result.restored,
    )
    return _answer(current, result.value, first, result.start, home)


# At most the work of the six-card, six-socket case with distinct cards.
EXACT_DEALS = 13_327
BEAM = 32


def _fits(slots: int, capacities: Sequence[int]) -> bool:
    """Count partial injections of classes, with their physical multiplicities."""
    # Even one class with this many cards gives at least 2**k choices.
    limit = min(slots, sum(capacities))
    if limit >= EXACT_DEALS.bit_length():
        return False
    ways = [1] + [0] * limit
    for capacity in capacities:
        for i in range(limit, -1, -1):
            if not ways[i]:
                continue
            for extra in range(1, min(capacity, limit - i) + 1):
                ways[i + extra] += ways[i] * comb(slots - i, extra)
        if sum(ways) > EXACT_DEALS:
            return False
    return True


def _enumerate(opened, groups, current, best, home, value) -> tuple:
    """Score each distinct assignment once. Within a class, keep every
    original occupant possible before assigning the other physical cards."""
    # Keep the incumbent on a full tie. Between new winners preserve the
    # empty-first, then ascending physical card order of the socket walk.
    cost: tuple[tuple, tuple] = (_distance(current, home), ())

    def visit(i: int, choices: list, remaining: list) -> None:
        nonlocal current, best, cost
        if choices:
            # Assign the matching home cards first, then any unused copies.
            trial = {k: home[k] for k, g in choices if home.get(k) in groups[g]}
            used = set(trial.values())
            for k, g in choices:
                if k not in trial:
                    card = next(c for c in groups[g] if c not in used)
                    trial[k] = card
                    used.add(card)
        else:
            trial = {}
        score = value(trial)
        if score is not None and score >= best:
            changes = (_distance(trial, home), tuple((k in trial, trial.get(k)) for k in opened))
            if score > best or changes < cost:
                current, best, cost = trial, score, changes
        for j in range(i, len(opened)):
            for g, count in enumerate(remaining):
                if count:
                    remaining[g] -= 1
                    choices.append((opened[j], g))
                    visit(j + 1, choices, remaining)
                    choices.pop()
                    remaining[g] += 1

    visit(0, [], [len(g) for g in groups])
    return current, best


def _beam(opened, cards, current, best, home, value) -> tuple:
    """Build short assignments from either end. Keep several prefixes so a
    temporary loss can buy a better combination beyond swaps and chains."""
    seen: dict = {}
    choices = [None, *sorted(cards)]
    cost = _distance(current, home)
    for order in (opened, opened[::-1]):
        beam: list[dict] = [{}]
        for socket in order:
            ranked = []
            for deal in beam:
                for card in choices:
                    if card is not None and card in deal.values():
                        continue
                    trial = deal if card is None else {**deal, socket: card}
                    key = tuple(trial.get(s) for s in opened)
                    if key not in seen:
                        seen[key] = value(trial)
                    score = seen[key]
                    if score is None:
                        continue
                    changes = _distance(trial, home)
                    if score > best or (score == best and changes < cost):
                        current, best, cost = trial, score, changes
                    ranked.append((-score, changes, trial))
            ranked.sort(key=lambda t: t[:2])
            beam = [t[2] for t in ranked[:BEAM]]
    current, best, _ = _restore(current, best, opened, home, value)
    return current, best


def _compact(slots: int, cards: int) -> bool:
    return bool(BEAM) and slots * cards <= 100 and max(slots, cards) <= 16


def _finish(opened, cards, current, best, home, value) -> tuple:
    if min(len(opened), len(cards)) < EXACT_DEALS.bit_length():
        groups = list(_classes(cards)[1].values())
        if _fits(len(opened), [len(g) for g in groups]):
            return _enumerate(opened, groups, current, best, home, value)
    if _compact(len(opened), len(cards)):
        return _beam(opened, cards, current, best, home, value)
    return current, best


def _flow_needed(slots: int, cards: Mapping) -> bool:
    if _compact(slots, len(cards)):
        return False
    return min(slots, len(cards)) >= EXACT_DEALS.bit_length() or not _fits(
        slots, [len(g) for g in _classes(cards)[1].values()]
    )


def _flow(program, atlas, cards, opened, home, final, score, *, bought=None, plain=False, counts=None):
    import connect_flow  # noqa: PLC0415

    _, groups, order = _classes(cards)
    return connect_flow.improve(
        program,
        atlas.layout,
        [groups[k] for k in order],
        opened,
        home,
        final,
        score,
        bought=bought,
        plain=plain,
        counts=counts,
    )


def refine(handle, found, restore, cards, program, atlas, bought=None, counts=None, flow=True) -> None:
    """Finish the native walk by class assignment or a small-space search. `flow` False: a
    problem too large to enumerate keeps the walk's deal."""
    final, result = found
    opened = [s for s, _ in restore]
    home = {s: card for s, card in restore if card >= 0}
    if _flow_needed(len(opened), cards):
        if not flow:
            return
        final[:], result.value, extra, kept = _flow(
            program, atlas, cards, opened, home, final, result.value, bought=bought, counts=counts
        )
        result.scored += extra
        result.restored += kept
        return
    current = {s: final[s] for s in opened if final[s] >= 0}

    def value(trial):
        result.scored += 1
        got = handle.trial([(s, trial.get(s, -1)) for s in opened])
        return None if got is None else got[0]

    better, result.value = _finish(opened, cards, current, result.value, home, value)
    for s in opened:
        final[s] = better.get(s, -1)
    if counts is not None:
        counts.update(handle.counts())


def _search(
    value,
    team,
    names,
    cards,
    unlocked,
    first,
    account,
    info,
    scored,
    singers=(),
    program=None,
    atlas=None,
    bought=None,
    flow=True,
    held: Mapping | None = None,
) -> dict | None:
    """`deal`'s search from the leaf's deal `first`, one batch call per candidate:
    `value(deal)` scores a deal (None: declined) and `scored()` counts the deals scored. `held`:
    the cards (`{(chr, socket): card}`) that stay where they are, outside `unlocked` and `cards`:
    the search moves the rest, every deal it scores holds them, and so does its answer."""
    held = dict(held or {})
    if held:
        whole_value = value
        first = {k: card for k, card in first.items() if k not in held}

        def value(deal):
            return whole_value({**deal, **held})

    start = value(first)
    if start is None:
        return None
    team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)} | set(singers)
    back = {name: c for c, name in names.items()}
    sockets = sorted((back[name], s) for name, s in unlocked if back[name] in team_chrs)
    opened = sorted((back[name], s) for name, s in unlocked)
    home = _home(opened, account, cards, first)
    current, score, kept = _walk(value, sockets, cards, first, start, home, opened)
    extra = 0
    if flow and program is not None and _flow_needed(len(opened), cards):
        keys = [(back[n], s) for n, s in atlas.sockets]
        index = {k: i for i, k in enumerate(keys)}
        by_index = {i: c for c, i in atlas.cards.items()}
        final, score, extra, restored = _flow(
            program,
            atlas,
            {i: cards[c] for i, c in by_index.items() if c in cards},
            [index[k] for k in opened],
            {index[s]: atlas.cards[c] for s, c in home.items()},
            [atlas.cards.get({**current, **held}.get(k), -1) for k in keys],
            score,
            bought=bought,
            plain=True,
        )
        current = {keys[i]: by_index[c] for i, c in enumerate(final) if c >= 0 and keys[i] not in held}
        kept += restored
    if info is not None:
        info.update(
            scored=scored() + extra,
            start=start,
            value=score,
            changed=sum(1 for k in set(current) | set(first) if current.get(k) != first.get(k)),
            restored=kept,
        )
    got = _answer(current, score, first, start, home)
    return {**got, **held} if held and got is not None else got


def _home(opened, account, cards, first) -> dict:
    if account is None:
        return dict(first)
    home: dict = {}
    seen: set = set()
    for c, s in opened:
        card = ((account.get(c) or {}).get("slots") or {}).get(s)
        if card in cards and card not in seen:
            home[c, s] = card
            seen.add(card)
    return home


def _distance(deal, home) -> tuple:
    changed = [s for s in set(home) | set(deal) if home.get(s) != deal.get(s)]
    return len(changed), sum(s in home for s in changed), sum(s in deal for s in changed)


def _answer(current, score, first, start, home) -> dict | None:
    if score > start or (score == start and _distance(current, home) < _distance(first, home)):
        return current
    return None


def _walk(value, sockets, cards, first, start, home, opened) -> tuple:
    kind, by_kind, kinds = _classes(cards)
    team_chrs = {c for c, _ in sockets}
    current, score = dict(first), start
    for _pass in range(PASSES):
        moved = False
        for socket in sockets:
            for k in kinds:
                here = current.get(socket)
                if here is not None and kind[here] == k:
                    continue
                held = {card: key for key, card in current.items()}
                pool = by_kind[k]
                pick = (
                    next((c for c in pool if c not in held), None)
                    or next((c for c in pool if held[c][0] not in team_chrs), None)
                    or next((c for c in pool if held[c] != socket), None)
                )
                if pick is None:
                    continue
                trial = _with_card(current, socket, pick)
                got = value(trial)
                if got is not None and got > score:
                    current, score, moved = trial, got, True
        if not moved:
            break
    kept = 0
    while True:
        before = score
        for socket in opened:
            for k in kinds:
                free_tried = False
                for card in by_kind[k]:
                    if kind.get(current.get(socket)) == k:
                        break
                    if card not in current.values():
                        if free_tried:
                            continue
                        free_tried = True
                    trial = _with_card(current, socket, card)
                    got = value(trial)
                    if got is not None and got > score:
                        current, score = trial, got
        if score > before:
            continue
        for a, b in combinations(sockets, 2):
            for c in opened:
                if c[0] in team_chrs and c <= b:
                    continue
                x, y, z = (current.get(key) for key in (a, b, c))
                if len({kind.get(card) for card in (x, y, z)}) < 3:
                    continue
                for rotation in ((y, z, x), (z, x, y)):
                    trial = dict(current)
                    for key, card in zip((a, b, c), rotation):
                        if card is None:
                            trial.pop(key, None)
                        else:
                            trial[key] = card
                    got = value(trial)
                    if got is not None and got > score:
                        current, score = trial, got
                        break
        current, score, count = _restore(current, score, opened, home, value)
        kept += count
        if score > before:
            continue
        # This region always fits the exact budget, even with no duplicates.
        # Preserve its pre-chain incumbent for the final tie break.
        if max(len(opened), len(cards)) <= 6:
            current, score = _finish(opened, cards, current, score, home, value)
            return current, score, kept
        # A chain through the reserve replaces two socket occupants and
        # releases a card. Neither a swap nor a closed cycle can do this.
        occupied = set(current.values())
        for a in opened:
            for b in opened:
                if a == b or (a[0] not in team_chrs and b[0] not in team_chrs):
                    continue
                x, y = current.get(a), current.get(b)
                if x is None or kind[x] == kind.get(y):
                    continue
                for k in (None, *kinds):
                    if k == kind[x]:
                        continue
                    fill = None if k is None else next((c for c in by_kind[k] if c not in occupied), None)
                    if k is not None and fill is None:
                        continue
                    trial = dict(current)
                    trial[b] = x
                    if fill is None:
                        del trial[a]
                    else:
                        trial[a] = fill
                    got = value(trial)
                    if got is not None and got > score:
                        current, score = trial, got
                        occupied = set(current.values())
                        break
        if score == before:
            current, score = _finish(opened, cards, current, score, home, value)
            return current, score, kept


def stated(ctx, team_state: Mapping, bench: Mapping, cards_in: Mapping, team_chrs: set) -> tuple[dict, dict]:
    """`(team board state, bench)` of a plan with its Connect cards STATED (`cards_in`,
    `{(chr, socket): card}`): the team's boards name their cards and are marked `dealt`
    (`parallel_refine.plan_context` then scores them as stated), the bench's boards carry
    their cards' multipliers (`board_plan.bench_with_placements`)."""
    from hbuilder.domain.board_plan import bench_with_placements  # noqa: PLC0415

    slots: dict[str, dict[str, str]] = {}
    for (chr_id, socket), card in cards_in.items():
        slots.setdefault(chr_id, {})[socket] = card
    state: dict[str, Any] = {
        c: {"nodes": list(v["nodes"]), "slots": dict(slots.get(c, {})), "dealt": True}
        for c, v in team_state.items()
    }
    placed = bench_with_placements(
        bench or {}, ctx.name_by_chr or {}, ctx.skilltree, ctx.connect_cards or {}, slots, team_chrs
    )
    return state, placed


def dealer(
    leaf,
    by_id,
    tree_for,
    budget_for,
    leader_id: str,
    member_ids,
    chart_indices=None,
    account=None,
    improver=None,
    flow=True,
):
    """`(team board state, bench, whole plan) -> (team board state, bench)` with the plan's
    Connect cards chosen by `leaf`'s exact score and stated, for `materials_plan.plan_for`; None
    when the exact deal is off or the leaf scores more than one chart (one deal serves one
    chart's cast). The whole plan receives every socket's card (`slots`), the bench's too.
    `improver` (`exact_exchange.Improver`): the plan it made already has its cards, searched with
    its nodes; they are stated as they are. `flow`: `deal`'s."""
    if not ENABLED:
        return None
    charts = leaf.charts if chart_indices is None else tuple(leaf.charts[i] for i in chart_indices)
    if len(charts) != 1:
        return None
    from hbuilder.domain.team import Team  # noqa: PLC0415

    team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}

    def deal_plan(team_state: Mapping, bench: Mapping, whole: Mapping) -> tuple[Mapping, Mapping]:
        ctx = dataclasses.replace(leaf, board_state=team_state, bench_characters=bench, socket_bench=True)
        if improver is not None and whole is improver.board:
            chosen = improver.deal
        else:
            chosen = deal(ctx, team, charts[0], tree_for, budget_for, whole, account, flow=flow)
        if chosen is None:
            return team_state, bench
        for chr_id, entry in whole.items():
            entry["slots"] = {s: card for (c, s), card in sorted(chosen.items()) if c == chr_id}
        return stated(leaf, team_state, bench, chosen, team_chrs)

    return deal_plan


# Holomem Rating, one setup for every song: the rows beyond those served whose deal is searched
# too (a deal moves neighbouring rows by about as much, so a row just below can pass one above)
RATING_ROWS_EXTRA = 2


def _classes(cards: Mapping) -> tuple[dict, dict, list]:
    """`(card -> its class, class -> its cards by id, the classes strongest first)`: cards of one
    reach and one permil are interchangeable."""
    kind = {c: (repr(shape), int(permil)) for c, (shape, permil) in cards.items()}
    by_kind: dict = {}
    for card in sorted(cards):
        by_kind.setdefault(kind[card], []).append(card)
    return kind, by_kind, sorted(by_kind, key=lambda k: (-k[1], k[0]))


def _with_card(now: Mapping, socket: tuple, card: str) -> dict:
    """`now` with `card` in `socket`: taken from the socket that held it, which gets the card
    `socket` had (or none)."""
    trial = dict(now)
    holder = next((k for k, held in now.items() if held == card), None)
    displaced = now.get(socket)
    trial[socket] = card
    if holder is not None and holder != socket:
        if displaced is not None:
            trial[holder] = displaced
        else:
            del trial[holder]
    return trial


def _restored(current: Mapping, best: float, opened, account: Mapping, cards: Mapping, value) -> tuple:
    """`current` with each card the account has in a socket put back in it wherever the deal's
    exact value (`value(deal)`) stays at least `best`: at the same value, fewer cards to move in
    game. Every socket the plan opens (`opened`) is tried, one the deal left empty too -- the card
    it held went to another socket, and may go back. `(the deal, its value, cards put back)`."""
    keys = sorted(set(opened) | set(current))
    home = _home(keys, account, cards, current)
    return _restore(dict(current), best, keys, home, value)


def _put_back(current, home, socket) -> dict:
    if socket in home:
        return _with_card(current, socket, home[socket])
    trial = dict(current)
    trial.pop(socket, None)
    return trial


def _restore(current, best, opened, home, value) -> tuple:
    kept = 0
    while True:
        start = kept
        for socket in opened:
            if current.get(socket) == home.get(socket):
                continue
            trial = _put_back(current, home, socket)
            got = value(trial)
            if got is not None and got >= best:
                current, best, kept = trial, got, kept + 1
        if kept != start:
            continue
        changed = [s for s in opened if current.get(s) != home.get(s)]
        if len(changed) > 1:
            got = value(home)
            if got is not None and got >= best:
                return dict(home), got, kept + 1
        for a, b in combinations(changed, 2):
            trial = _put_back(_put_back(current, home, a), home, b)
            got = value(trial)
            if got is not None and got >= best:
                current, best, kept = trial, got, kept + 1
                break
        else:
            return current, best, kept


def given_back(
    deal: Mapping,
    account: Mapping,
    opened,
    linear,
    value,
    best: float,
    *,
    complete: bool = False,
    shortlist: int | None = None,
) -> tuple[dict, float]:
    """`(deal, its value)` with as many sockets of `opened` as can be left as the account has them
    (`account`, `{socket: card}`: its card back there, or the socket empty where it has none), at an
    exact value (`value(deal)`) of at least `best`, the deal's own. Every change leaves fewer sockets
    different from the account's.

    First group the likely ties by the cheap linear value, splitting a losing group in halves.
    For a served plan (`complete`), finish with exact trials of the remaining changes, including
    those the linear projection rejected. A large shared repertoire can limit
    these extra trials to the most promising single returns and pairs. The
    projection only proposes moves; the full repertoire still accepts them."""
    refused: set = set()
    known: dict = {tuple(sorted(deal.items())): best}
    worth: dict = {}

    def linear_of(d: Mapping) -> float:
        key = tuple(sorted(d.items()))
        if key not in worth:
            worth[key] = linear(d)
        return worth[key]

    def after(start: dict, sockets: Sequence) -> dict:
        for socket in sockets:
            mine = account.get(socket)
            if start.get(socket) == mine:
                continue
            trial = _put_back(start, account, socket)
            floor = linear_of(start)
            if linear_of(trial) >= floor - 1e-9 * max(1.0, abs(floor)):
                start = trial
        return start

    current = dict(deal)

    def exact(trial: dict) -> float:
        key = tuple(sorted(trial.items()))
        if key not in known:
            known[key] = value(trial)
        return known[key]

    def settle(sockets: Sequence) -> None:
        nonlocal current, best
        trial = after(current, sockets)
        if trial == current:
            return
        score = exact(trial)
        if score >= best:
            current, best = trial, score
        elif len(sockets) == 1:
            refused.add(sockets[0])
        else:
            half = len(sockets) // 2
            settle(sockets[:half])
            settle(sockets[half:])

    while True:
        # a card that goes back may let another: again until nothing moves
        start = current
        settle([s for s in sorted(opened) if s not in refused and start.get(s) != account.get(s)])
        if current == start:
            if complete:
                changes = [s for s in sorted(opened) if current.get(s) != account.get(s)]
                if shortlist is None or len(changes) <= shortlist:
                    kept, score, _ = _restore(current, best, sorted(opened), account, exact)
                    return kept, score
                # Linear ties can differ after the per-note ceilings. Score the
                # closest individual returns and their combinations, and always
                # try the whole account. An accepted move starts another pass.
                near = sorted(changes, key=lambda s: -linear_of(_put_back(current, account, s)))[:shortlist]
                proposals = [dict(account)]
                for s in near:
                    proposals.append(_put_back(current, account, s))
                for a, b in combinations(near, 2):
                    proposals.append(_put_back(_put_back(current, account, a), account, b))
                for candidate in proposals:
                    score = exact(candidate)
                    if score > best or (
                        score == best and _distance(candidate, account) < _distance(current, account)
                    ):
                        current, best = candidate, score
                if current != start:
                    refused.clear()
                    continue
            return current, best


def setup_deal(
    ctx,
    by_id: Mapping,
    tree_for,
    budget_for,
    leader_id: str,
    member_ids: list,
    data: Mapping,
    records: Mapping,
    by_max: bool,
    account: Mapping | None = None,
) -> tuple | None:
    """A common setup (`common_board.payload`, `data`) with its Connect cards searched by the
    rating it is served at: `(value, each chart's expectation, each chart's Max, the chart each
    song is played at, the setup's payload with the new deal)`, or None when no deal beats the
    setup's own (or the batch cannot score its board).

    The value is `rating.merged_value` of each song's best chart on the setup, by the expectation
    or with `by_max` by the Max at the slot order best for it (each chart's expectation then read
    at that order too) -- the number the row is ranked by. Every deal is scored on the setup's ONE board by the exact board score batch, a
    program per chart; the answer's numbers are the leaf's own on the new setup, and it is given
    only when they are higher. `account`: the cards the account has in its sockets, kept wherever
    the value is the same.

    A setup whose deal breaks a pin of `ctx` (`pinned_setup`) is searched from its repaired deal,
    and the answer is always given: the best deal found, or the repaired one, whatever it is worth."""
    return _setup_deal(
        ctx, by_id, tree_for, budget_for, leader_id, member_ids, data, records, by_max, account, search=True
    )


def setup_repair(
    ctx,
    by_id: Mapping,
    tree_for,
    budget_for,
    leader_id: str,
    member_ids: list,
    data: Mapping,
    records: Mapping,
    by_max: bool,
    account: Mapping | None = None,
) -> tuple | None:
    """`setup_deal`'s answer for the setup with its deal kept as it is, nothing searched, but
    repaired where it breaks a pin of `ctx` (`pinned_setup`): the leaf's numbers on that setup,
    always given (None only when the setup has no Connect card or chart to score)."""
    return _setup_deal(
        ctx, by_id, tree_for, budget_for, leader_id, member_ids, data, records, by_max, account, search=False
    )


def _setup_deal(
    ctx,
    by_id: Mapping,
    tree_for,
    budget_for,
    leader_id: str,
    member_ids: list,
    data: Mapping,
    records: Mapping,
    by_max: bool,
    account: Mapping | None,
    *,
    search: bool,
) -> tuple | None:
    import row_detail  # noqa: PLC0415

    from hbuilder.domain import rating  # noqa: PLC0415
    from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415
    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver import common_board as cb  # noqa: PLC0415
    from hbuilder.solver import objective as obj  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import EXPECTED_AT_MAX, MAX, develop_team, evaluate  # noqa: PLC0415

    obj.received(obj.CONNECT, obj.Objective.MAX if by_max else obj.Objective.EXPECTED)
    charts = list(ctx.charts)
    music = [c.music_id for c in charts]
    songs = list(dict.fromkeys(music))
    team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
    # a deal that breaks a pin is never kept: the search starts from the repaired one, and the
    # answer is given whatever it is worth
    data, broken = pinned_setup(ctx, data, leader_id, member_ids)
    always = broken or not search

    # by the Max, both figures at the slot order best for it (`common_board.judge`'s `max_order`)
    flags = (EXPECTED_AT_MAX, MAX) if by_max else (False, True)

    def leaf(stated) -> tuple[list[float], list[float]]:
        ids = (leader_id, tuple(member_ids))
        expected = evaluate(
            stated,
            by_id,
            tree_for,
            budget_for,
            (*ids, None, False, flags[0]),
            plan_cache=None,
            per_chart=True,
        )
        maxima = evaluate(
            stated,
            by_id,
            tree_for,
            budget_for,
            (*ids, None, False, flags[1]),
            plan_cache=None,
            per_chart=True,
        )
        return [float(v) for v in expected], [float(v) for v in maxima]

    def value_of(expected, maxima) -> tuple[float, dict]:
        rated = maxima if by_max else expected
        played = cb.played_charts(rated, music)
        return rating.merged_value([rated[played[m]] for m in songs], songs, records), played

    def answer(new: Mapping) -> tuple:
        expected, maxima = leaf(row_detail.common_context(ctx, new, member_ids, leader_id))
        value, played = value_of(expected, maxima)
        return value, expected, maxima, played, new

    sctx = row_detail.common_context(ctx, data, member_ids, leader_id)
    cards, names = sctx.connect_cards or {}, sctx.name_by_chr or {}
    if not cards or not names or not charts:
        return None
    if not search:
        return answer(data)
    try:
        import score_batch as batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415
    except ImportError:
        return answer(data) if always else None
    board = cb.from_payload(data)
    stated = {key: card for key, card in board.deal}
    if any(card not in cards for card in stated.values()) or any(c not in names for c, _s in stated):
        return answer(data) if always else None
    developed = develop_team(sctx, team, tree_for, budget_for, charts[0])
    absolute = bool(sctx.cfg.song_absolute_deck_power)
    programs = [BoardProgram(developed.board, team, chart, sctx.cfg, absolute=absolute) for chart in charts]
    # by the Max: each chart's all-fire run, at the slot order best for it
    all_fire = (
        [
            BoardProgram(
                developed.board,
                team,
                chart,
                dataclasses.replace(sctx.cfg, active_all_fire=True),
                absolute=absolute,
            )
            for chart in charts
        ]
        if by_max
        else None
    )
    pins = pinned_sockets(cards)
    open_team = sorted(
        (names[c], n) for c, nodes in board.nodes.items() if c in names for n in nodes if n.startswith("S")
    )
    unlocked = sorted(
        {(names[c], s) for c, s in _setup_opened(sctx, data, board, team_chrs, pins) if c in names}
    )
    atlas = SocketMap(
        programs[0].keys, unlocked, sorted(cards), sctx.skilltree, _Levels(sctx.skilltree, cards)
    )

    def score(deal: Mapping) -> float | None:
        values = atlas.place({(names[c], s): card for (c, s), card in deal.items()})
        moves = [p.move(values) for p in (all_fire if all_fire is not None else programs)]
        if any(m is None for m in moves):
            return None
        got = batch.score(moves)
        if any(g is None for g in got):
            return None
        rated = [g[0] for g in got]
        played = cb.played_charts(rated, music)
        return rating.merged_value([rated[played[m]] for m in songs], songs, records)

    start = score(stated)
    if start is None:
        return answer(data) if always else None
    back = {name: c for c, name in names.items()}
    sockets = sorted((back[name], s) for name, s in open_team)
    opened = sorted((back[name], s) for name, s in unlocked)
    if not pins:
        home = _home(opened, account, cards, stated)
        current, best, _ = _walk(score, sockets, cards, stated, start, home, opened)
    else:
        # the walk once, on the reduced problem: the other sockets and cards, every deal scored
        # with the pinned cards where they are (each pin whose socket the setup opens)
        held, kept = _setup_held(set(opened), pins, cards)
        free = _without_pins(cards, kept)
        rest = [k for k in opened if k not in held]
        first = {k: card for k, card in stated.items() if k not in held and card not in kept}
        home = _home(rest, _unpinned_account(account, held), free, first)

        def held_score(deal: Mapping) -> float | None:
            return score({**deal, **held})

        begin = held_score(first)
        if begin is None:
            return answer(data) if always else None
        current, best, _ = _walk(
            held_score, [k for k in sockets if k not in held], free, first, begin, home, rest
        )
        current = {**current, **held}
        # a deal that does not hold every pin is never answered
        if not _keeps_pins(current, held, kept):
            return answer(data) if always else None
    if not always and _answer(current, best, stated, start, home) is None:
        return None
    # the setup with the new deal, and its numbers by the leaf that serves the row
    new = _with_deal(data, current, team_chrs)
    if always:
        # the repaired setup itself where the leaf rates it above the deal the walk found
        got = answer(new)
        if current != stated:
            plain = answer(data)
            if plain[0] > got[0]:
                return plain
        return got
    before, _played = value_of(*leaf(sctx))
    got = answer(new)
    if _answer(current, got[0], stated, before, home) is None:
        return None
    return got


def rating_deal(item: Sequence, local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, the setup's payload, records, by Max, the pinned sockets
    (`{chr: {socket: card}}`), whether to search the deal[, generation])` -> `(index, the answer
    of setup_deal, or of setup_repair when not searched, or None, reason)`. Worker and one-worker
    pool as `materials_plan.plan_and_score`."""
    index, leader_id, member_ids, data, records, by_max, pins, search, *rest = item
    try:
        import materials_plan  # noqa: PLC0415

        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, "the search was cancelled"
        got = (setup_deal if search else setup_repair)(
            materials_plan.pinned_leaf(leaf, {"sockets": pins}),
            by_id,
            tree_for,
            budget_for,
            leader_id,
            list(member_ids),
            data,
            dict(records),
            bool(by_max),
            materials_plan._read("board_state.json"),
        )
        return index, got, None
    except Exception as exc:  # noqa: BLE001 - a row whose deal cannot be searched keeps its own
        return index, None, f"{type(exc).__name__}: {exc}"
