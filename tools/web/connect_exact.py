"""The Connect cards of a planned team, chosen by the score the row is served at.

The leaf deals the cards of a plan with a matching on a linear surrogate (each card's lift of
the Unit Score where it sits), the same deal whatever the row is ranked by. Here the deal is
searched with the row's own exact score instead: every candidate deal is scored on the plan's
very boards by the exact board score batch (`kernel/score_batch`), and a change is kept only
when that score rises.

The search works on card CLASSES (cards of one reach and one permil are interchangeable): for
each socket of the team, a card of every other class is tried there -- a card no socket holds,
else one taken from the bench, else one swapped with another socket of the team -- and kept when
the score is higher. Then, at the same exact score, every socket that can goes back to the card
the account has in it (fewer cards to move in game).

`HB_CONNECT_EXACT=0` turns it off: the leaf's deal stands.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping, Sequence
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


def deal(
    ctx,
    team,
    chart,
    tree_for,
    budget_for,
    whole: Mapping,
    account: Mapping | None = None,
    info: dict | None = None,
) -> dict | None:
    """`{(chr, socket): card}` for `team` on the plan `ctx` holds (`board_state`, the bench,
    `socket_bench`), scored as `ctx.cfg` scores it on `chart`; None when no deal beats the
    leaf's own (or the batch cannot score this board: the leaf's deal stands).

    `whole`: the plan's every board (`{chr: {nodes}}`), for the sockets it unlocks. `account`:
    the cards the account has in its sockets (`{chr: {slots}}`), kept wherever the score is the
    same. `info` receives what the search did."""
    try:
        import score_batch as batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415
    except ImportError:
        return None
    from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

    cards = ctx.connect_cards or {}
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
    scored = 0

    def value(candidate: Mapping) -> float | None:
        nonlocal scored
        scored += 1
        move = program.move(atlas.place({(names[c], s): card for (c, s), card in candidate.items()}))
        got = None if move is None else batch.score([move])[0]
        return None if got is None else got[0]

    if TRIAL == "0":
        return _search(value, team, names, cards, unlocked, first, account, info, lambda: scored)
    native_info: dict = {}
    got = _native(program, atlas, team, names, cards, unlocked, first, account, native_info)
    if TRIAL == "check":
        plain_info: dict = {}
        plain = _search(value, team, names, cards, unlocked, first, account, plain_info, lambda: scored)
        trials = native_info.pop("trials", None)
        if got != plain or native_info != plain_info:
            raise AssertionError(
                f"the trial handle's deal {got!r} {native_info!r} differs from the batch's {plain!r} {plain_info!r}"
            )
        native_info["trials"] = trials
    if info is not None:
        info.update(native_info)
    return got


def _native(program, atlas, team, names, cards, unlocked, first, account, info) -> dict | None:
    """`_search` as one search on a trial handle (`score_batch.Trial.deal`): the same trials in
    the same order, kept by the same rules, each scored on the handle."""
    index = {key: i for i, key in enumerate(atlas.sockets)}
    occupants = [-1] * len(atlas.sockets)
    for (c, s), card in first.items():
        occupants[index[names[c], s]] = atlas.cards[card]
    handle = program.trial(atlas.layout, occupants)
    if handle is None:
        return None
    with handle:
        team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
        back = {name: c for c, name in names.items()}
        order = sorted((back[name], s) for name, s in unlocked if back[name] in team_chrs)
        _kind, by_kind, kinds = _classes(cards)
        restore: list = []
        if account is not None:
            for chr_id, s in sorted((back[name], s) for name, s in unlocked):
                mine = ((account.get(chr_id) or {}).get("slots") or {}).get(s)
                restore.append(
                    (index[names[chr_id], s], atlas.cards.get(mine, -1) if mine is not None else -1)
                )
        found = handle.deal(
            [index[names[c], s] for c, s in order],
            [back[name] in team_chrs for name, _s in atlas.sockets],
            [[atlas.cards[card] for card in by_kind[k]] for k in kinds],
            PASSES,
            restore,
        )
        info["trials"] = handle.counts()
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
    return current if result.value > result.start else None


def _search(value, team, names, cards, unlocked, first, account, info, scored) -> dict | None:
    """`deal`'s search from the leaf's deal `first`, one batch call per candidate:
    `value(deal)` scores a deal (None: declined) and `scored()` counts the deals scored."""
    start = value(first)
    if start is None:
        return None
    team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
    back = {name: c for c, name in names.items()}
    sockets = sorted((back[name], s) for name, s in unlocked if back[name] in team_chrs)
    kind = {c: (repr(shape), int(permil)) for c, (shape, permil) in cards.items()}
    by_kind: dict = {}
    for card in sorted(cards):
        by_kind.setdefault(kind[card], []).append(card)
    kinds = sorted(by_kind, key=lambda k: (-k[1], k[0]))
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
    if account is not None and current != first:
        opened = {(back[name], s) for name, s in unlocked}
        current, score, kept = _restored(current, score, opened, account, cards, value)
    if info is not None:
        info.update(
            scored=scored(),
            start=start,
            value=score,
            changed=sum(1 for k in set(current) | set(first) if current.get(k) != first.get(k)),
            restored=kept,
        )
    return current if score > start else None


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
):
    """`(team board state, bench, whole plan) -> (team board state, bench)` with the plan's
    Connect cards chosen by `leaf`'s exact score and stated, for `materials_plan.plan_for`; None
    when the exact deal is off or the leaf scores more than one chart (one deal serves one
    chart's cast). The whole plan receives every socket's card (`slots`), the bench's too.
    `improver` (`exact_exchange.Improver`): the plan it made already has its cards, searched with
    its nodes; they are stated as they are."""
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
            chosen = deal(ctx, team, charts[0], tree_for, budget_for, whole, account)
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
    current, kept = dict(current), 0
    for socket in sorted(set(opened) | set(current)):
        mine = ((account.get(socket[0]) or {}).get("slots") or {}).get(socket[1])
        if mine is None or mine not in cards or current.get(socket) == mine:
            continue
        trial = _with_card(current, socket, mine)
        got = value(trial)
        if got is not None and got >= best:
            current, best, kept = trial, got, kept + 1
    return current, best, kept


def given_back(deal: Mapping, account: Mapping, opened, linear, value, best: float) -> tuple[dict, float]:
    """`(deal, its value)` with as many sockets of `opened` as can be left as the account has them
    (`account`, `{socket: card}`: its card back there, or the socket empty where it has none), at an
    exact value (`value(deal)`) of at least `best`, the deal's own. Every change leaves fewer sockets
    different from the account's.

    `linear(deal)` is the model's cheap value: a change that lowers it is not tried. The others are made
    together and scored once; only where the exact value falls are they made by halves, so a check is
    spent on the few that cost something and not on each one."""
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
            if mine is None:
                trial = {k: card for k, card in start.items() if k != socket}
            else:
                trial = _with_card(start, socket, mine)
            floor = linear_of(start)
            if linear_of(trial) >= floor - 1e-9 * max(1.0, abs(floor)):
                start = trial
        return start

    current = dict(deal)

    def settle(sockets: Sequence) -> None:
        nonlocal current, best
        trial = after(current, sockets)
        if trial == current:
            return
        key = tuple(sorted(trial.items()))
        if key not in known:
            known[key] = value(trial)
        if known[key] >= best:
            current, best = trial, known[key]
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
    the value is the same."""
    try:
        import score_batch as batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415
    except ImportError:
        return None
    import row_detail  # noqa: PLC0415

    from hbuilder.domain import rating  # noqa: PLC0415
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

    sctx = row_detail.common_context(ctx, data, member_ids, leader_id)
    cards, names = sctx.connect_cards or {}, sctx.name_by_chr or {}
    if not cards or not names or not charts:
        return None
    board = cb.from_payload(data)
    stated = {key: card for key, card in board.deal}
    if any(card not in cards for card in stated.values()) or any(c not in names for c, _s in stated):
        return None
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
    open_team = sorted(
        (names[c], n) for c, nodes in board.nodes.items() if c in names for n in nodes if n.startswith("S")
    )
    bench_open = {c: set(v or {}) for c, v in (sctx.bench_sockets or {}).items() if c not in team_chrs}
    for c, v in (data.get("bench_nodes") or {}).items():
        bench_open[c] = {n for n in v if n.startswith("S")}
    unlocked = sorted(
        set(open_team)
        | {(names[c], s) for c, v in bench_open.items() if c in names for s in v}
        | {(names[c], s) for c, s in stated}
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
        return None
    kind, by_kind, kinds = _classes(cards)
    back = {name: c for c, name in names.items()}
    sockets = sorted((back[name], s) for name, s in open_team)
    current, best = dict(stated), start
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
                got = score(trial)
                if got is not None and got > best:
                    current, best, moved = trial, got, True
        if not moved:
            break
    if account is not None and current != stated:
        opened = {(back[name], s) for name, s in unlocked}
        current, best, _kept = _restored(current, best, opened, account, cards, score)
    if not best > start:
        return None
    # the setup with the new deal, and its numbers by the leaf that serves the row
    new = {key: (dict(value) if isinstance(value, Mapping) else value) for key, value in data.items()}
    new["team"] = {
        c: {**entry, "slots": {s: card for (owner, s), card in sorted(current.items()) if owner == c}}
        for c, entry in data["team"].items()
    }
    bench = set(data.get("bench_slots") or {}) | {c for c, _s in current if c not in team_chrs}
    new["bench_slots"] = {
        c: {s: card for (owner, s), card in sorted(current.items()) if owner == c} for c in sorted(bench)
    }
    before, _played = value_of(*leaf(sctx))
    expected, maxima = leaf(row_detail.common_context(ctx, new, member_ids, leader_id))
    value, played = value_of(expected, maxima)
    if not value > before:
        return None
    return value, expected, maxima, played, new


def rating_deal(item: Sequence, local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, the setup's payload, records, by Max[, generation])` ->
    `(index, setup_deal's answer or None, reason)`. Worker and one-worker pool as
    `materials_plan.plan_and_score`."""
    index, leader_id, member_ids, data, records, by_max, *rest = item
    try:
        import materials_plan  # noqa: PLC0415

        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, "the search was cancelled"
        got = setup_deal(
            leaf,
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
