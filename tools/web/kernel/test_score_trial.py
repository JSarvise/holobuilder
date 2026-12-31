"""The trial handle (`score_trial.h`) against the batch: every exact trial equals
`batch.score([program.move(values)])` on the state with the trial's changes, and every bounded
trial is not above its floor, along random walks of card, swap and node changes on real teams,
the real board and real charts."""

from __future__ import annotations

import dataclasses
import itertools
import math
import random
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import score_batch as batch  # noqa: E402
from board_score_input import BoardProgram, _Part  # noqa: E402
from test_notewalk import _random_team, _real_inputs  # noqa: E402

from hbuilder.domain.team import Team  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="requires kernel compiler")


def _layout(rng: random.Random, nodes: int, sockets: int, cards: int) -> batch.Layout:
    """A random Connect geometry: each node reached from a few sockets, each reach one of three
    shapes; cards of those shapes at the game's permils."""
    reaches = []
    for _ in range(nodes):
        hits = {(rng.randrange(sockets), rng.randrange(3)) for _ in range(rng.choice((0, 1, 1, 2, 3)))}
        reaches.append(sorted(hits))
    shape = [rng.randrange(3) for _ in range(cards)]
    permil = [rng.choice((150, 300, 550, 800, 1200)) for _ in range(cards)]
    return batch.Layout.build(reaches, sockets, shape, permil)


def _reference(program: BoardProgram, layout: batch.Layout, occupants, bought):
    values = list(layout.place(occupants))
    for i, on in enumerate(bought):
        if not on:
            values[i] = 0.0
    move = program.move(values)
    return None if move is None else batch.score([move])[0]


def _change(rng: random.Random, occ: list[int], bought: list[int], cards: int):
    """A random trial: a card put in a socket (taken from the socket that held it, which gets
    the displaced card, as `connect_exact._with_card` moves cards), a card taken out, a swap,
    or nodes sold and bought."""
    sockets: list[tuple[int, int]] = []
    nodes: list[tuple[int, int]] = []
    kind = rng.random()
    if kind < 0.6:
        s, card = rng.randrange(len(occ)), rng.randrange(cards)
        holder = occ.index(card) if card in occ else None
        sockets.append((s, card))
        if holder is not None and holder != s:
            sockets.append((holder, occ[s]))
    elif kind < 0.7:
        sockets.append((rng.randrange(len(occ)), -1))
    elif kind < 0.8:
        a, b = rng.sample(range(len(occ)), 2)
        sockets += [(a, occ[b]), (b, occ[a])]
    else:
        for n in rng.sample(range(len(bought)), min(len(bought), rng.choice((1, 1, 2, 4)))):
            nodes.append((n, 1 - bought[n]))
    new_occ, new_bought = list(occ), list(bought)
    for s, c in sockets:
        new_occ[s] = c
    for n, b in nodes:
        new_bought[n] = b
    return sockets, nodes, new_occ, new_bought


def test_trials_equal_the_batch_along_random_walks_on_real_teams():
    cfg, cards, charts = _real_inputs()
    rng = random.Random(53031)
    names = sorted(charts.music_ids)
    totals = {"same": 0, "replayed": 0, "walked": 0, "bounded": 0, "declined": 0}
    teams = exact = bounded = 0
    for i in range(400):
        chart = charts.get(rng.choice(names), rng.choice(("HARD", "EXPERT")))
        if chart is None:
            continue
        members, leaders = _random_team(rng, cards)
        team = Team(leaders[0], members)
        basis = dataclasses.replace(cfg, active_all_fire=bool(i % 3 == 0))
        program = BoardProgram(basis.board, team, chart, basis, absolute=i % 2 == 0)
        n = len(program.keys)
        if not n:
            continue
        if i % 5 == 0:
            # a node the batch cannot score: the move is declined while it is bought
            program._uncertain = {*program._uncertain, rng.randrange(n)}
        sockets, ncards = rng.randrange(4, 14), rng.randrange(3, 20)
        layout = _layout(rng, n, sockets, ncards)
        occ = [-1] * sockets
        for s, card in enumerate(rng.sample(range(ncards), min(sockets, ncards))):
            if rng.random() < 0.8:
                occ[s] = card
        bought = [1 if rng.random() < 0.9 else 0 for _ in range(n)]
        handle = program.trial(layout, occ, bought)
        if handle is None:
            continue
        with handle:
            assert handle.state == _reference(program, layout, occ, bought)
            teams += 1
            for _step in range(60):
                trial_sockets, nodes, new_occ, new_bought = _change(rng, occ, bought, ncards)
                if len(set(c for c in new_occ if c >= 0)) != sum(c >= 0 for c in new_occ):
                    continue
                floor = None
                if handle.state is not None and rng.random() < 0.6:
                    floor = handle.state[0] + rng.choice((0.0, 0.0, -1.0, 1.0, 1000.0))
                got = handle.trial(trial_sockets, nodes, floor)
                expected = _reference(program, layout, new_occ, new_bought)
                if got is batch.BELOW:
                    assert floor is not None and expected is not None and expected[0] <= floor
                    bounded += 1
                    continue
                assert got == expected, (i, _step, trial_sockets, nodes)
                exact += 1
                if rng.random() < 0.4:
                    handle.keep()
                    occ, bought = new_occ, new_bought
                    assert handle.state == expected
            for k, v in handle.counts().items():
                totals[k] += v
        if teams >= 60 and all(totals.values()):
            break
    assert teams >= 60 and exact and bounded
    # every way a trial is answered was exercised
    assert all(totals.values()), totals


def test_a_trial_with_no_change_is_the_state_and_a_bad_trial_is_refused():
    cfg, cards, charts = _real_inputs()
    rng = random.Random(7)
    handle = None
    for music in sorted(charts.music_ids):
        chart = charts.get(music, "EXPERT")
        if chart is None or not chart.singers:
            continue
        members, leaders = _random_team(rng, cards)
        program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
        layout = _layout(rng, len(program.keys), 6, 8)
        handle = program.trial(layout, [0, 1, 2, -1, -1, 3])
        if handle is not None and handle.state is not None:
            break
    assert handle is not None and handle.state is not None
    with handle:
        assert handle.trial() == handle.state
        assert handle.counts()["same"] == 1
        with pytest.raises(ValueError):
            handle.trial([(3, 0)])  # a card in two sockets: socket 0 holds card 0
        with pytest.raises(ValueError):
            handle.keep()  # a refused trial is not kept
        with pytest.raises(ValueError):
            handle.trial([(6, 0)])  # no socket 6
        state = handle.state
        moves = [[], [(0, 4)], [(1, 0), (0, 1)]]
        expected = [None if (v := handle.trial(m)) is None else v[0] for m in moves]
        assert handle.many(moves) == (-1, expected, 3)
        assert handle.state == state
        with pytest.raises(ValueError):
            handle.keep()
        assert handle.many(moves[:1], 0, state[0]) == (-1, [], 1)
        assert handle.many(moves, 1, state[0]) == (0, [], 1)
        assert handle.state == state
        with pytest.raises(ValueError):
            handle.many([[(3, 0)]])


def test_seven_socket_local_search_against_all_class_assignments(monkeypatch):
    """Two real charts, seven cards of equal permil but different shapes.
    Compare to all feasible placements, including holes, with no exact finish."""
    from types import SimpleNamespace as NS

    sys.path.insert(0, str(HERE.parent))
    import connect_exact as ce

    monkeypatch.setattr(ce, "EXACT_DEALS", 0)
    monkeypatch.setattr(ce, "BEAM", 0)
    cfg, cards, charts = _real_inputs()
    rng = random.Random(9301)
    names = {f"chr-{i}": f"N{i}" for i in range(7)}
    role = NS(leader=NS(id="card-0"), members=[NS(id=f"card-{i}") for i in range(1, 6)])
    unlocked = sorted((name, "S") for name in names.values())
    deck = {f"c{i}": (int(i >= 4), 550) for i in range(7)}
    done = 0
    for music in sorted(charts.music_ids):
        chart = charts.get(music, "EXPERT")
        if chart is None or not chart.singers:
            continue
        members, leaders = _random_team(rng, cards)
        program = BoardProgram(
            cfg.board,
            Team(leaders[0], members),
            chart,
            dataclasses.replace(cfg, active_all_fire=bool(done)),
            absolute=True,
        )
        reaches = [[(rng.randrange(7), rng.randrange(2))] for _ in program.keys]
        layout = batch.Layout.build(reaches, 7, [k for k, _ in deck.values()], [550] * 7)
        atlas = NS(sockets=unlocked, cards={c: i for i, c in enumerate(deck)}, layout=layout)
        info: dict = {}
        answer = ce._native(program, atlas, role, names, deck, unlocked, {}, {}, info)
        if "value" not in info:
            continue
        best = (0.0, -7)
        for choices in itertools.product((-1, 0, 1), repeat=7):
            if choices.count(0) > 4 or choices.count(1) > 3:
                continue
            pools = {-1: iter([-1] * 7), 0: iter(range(4)), 1: iter(range(4, 7))}
            score = _reference(program, layout, [next(pools[k]) for k in choices], [1] * len(reaches))
            if score is not None:
                best = max(best, (score[0], choices.count(-1) - 7))
        assert (info["value"], -len(answer or {})) == best
        done += 1
        if done == 2:
            break
    assert done == 2


def test_the_deal_s_search_on_the_handle_is_the_python_search_on_the_batch():
    """`hb_trial_deal` against `connect_exact._search` scoring every candidate with the batch:
    the same answer, value, trials counted and cards put back, on real teams with random
    geometries, leaf deals and account cards."""
    from types import SimpleNamespace as NS

    sys.path.insert(0, str(HERE.parent))
    import connect_exact as ce

    cfg, cards, charts = _real_inputs()
    rng = random.Random(5303)
    names_all = sorted(charts.music_ids)
    searched = moved = restored = stayed = 0
    for _i in range(300):
        chart = charts.get(rng.choice(names_all), "EXPERT")
        if chart is None:
            continue
        members, leaders = _random_team(rng, cards)
        program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
        if not program.keys:
            continue
        chrs = [f"chr-{n:04d}" for n in range(1, rng.randrange(7, 10))]
        names = {c: f"N{c[-2:]}" for c in chrs}
        role = NS(leader=NS(id="x-0001-a"), members=tuple(NS(id=f"x-{n:04d}-a") for n in range(2, 7)))
        unlocked = sorted((names[c], f"S-{k}") for c in chrs for k in range(1, rng.randrange(2, 4)))
        ncards = rng.randrange(4, 16)
        ids = [f"card{n:02d}" for n in range(ncards)]
        layout = _layout(rng, len(program.keys), len(unlocked), ncards)
        deck = {card: (f"shape{layout.shape[i]}", layout.permil[i]) for i, card in enumerate(ids)}
        back = {name: c for c, name in names.items()}
        keys = [(back[name], s) for name, s in unlocked]
        first = {
            k: card
            for k, card in zip(rng.sample(keys, min(len(keys), ncards)), rng.sample(ids, ncards))
            if rng.random() < 0.7
        }
        account = {
            c: {
                "slots": {
                    s: rng.choice([*ids, "elsewhere"]) for cc, s in keys if cc == c and rng.random() < 0.6
                }
            }
            for c in chrs
        }
        atlas = NS(sockets=tuple(unlocked), cards={card: i for i, card in enumerate(ids)}, layout=layout)
        scored = [0]

        def value(candidate, scored=scored, layout=layout, program=program, names=names, unlocked=unlocked):
            scored[0] += 1
            occ = [-1] * len(unlocked)
            for (c, s), card in candidate.items():
                occ[unlocked.index((names[c], s))] = int(card[4:])
            move = program.move(layout.place(occ))
            got = None if move is None else batch.score([move])[0]
            return None if got is None else got[0]

        plain_info: dict = {}
        plain = ce._search(
            value,
            role,
            names,
            deck,
            unlocked,
            first,
            account,
            plain_info,
            lambda scored=scored: scored[0],
            program=program,
            atlas=atlas,
        )
        native_info: dict = {}
        native = ce._native(program, atlas, role, names, deck, unlocked, first, account, native_info)
        native_info.pop("trials", None)
        assert native == plain and native_info == plain_info
        if "value" in plain_info:
            answer = first if plain is None else plain
            home = ce._home(sorted(keys), account, deck, first)
            changed = [s for s in keys if answer.get(s) != home.get(s)]
            assert value(answer) == plain_info["value"]
            for n in (1, 2):
                for undo in itertools.permutations(changed, n):
                    alternative = answer
                    for socket in undo:
                        alternative = ce._put_back(alternative, home, socket)
                    result = value(alternative)
                    assert result is None or result < plain_info["value"]
        searched += 1
        moved += plain is not None
        restored += bool(plain_info.get("restored"))
        if plain is not None:
            # the search again from its answer: mostly a deal that does not move, on an account
            # with cards to put back, where nothing is put back
            again_info: dict = {}
            scored[0] = 0
            again = ce._search(
                value,
                role,
                names,
                deck,
                unlocked,
                plain,
                account,
                again_info,
                lambda scored=scored: scored[0],
                program=program,
                atlas=atlas,
            )
            native_info = {}
            assert (
                ce._native(program, atlas, role, names, deck, unlocked, plain, account, native_info) == again
            )
            native_info.pop("trials", None)
            assert native_info == again_info
            stayed += again is None and any(c >= 0 for _s, c in _restorable(atlas, account, names))
        if searched >= 40 and moved >= 10 and restored and stayed >= 5:
            break
    assert searched >= 40 and moved >= 10 and restored and stayed >= 5


def _restorable(atlas, account, names):
    back = {name: c for c, name in names.items()}
    return [
        (i, atlas.cards.get(((account.get(back[name]) or {}).get("slots") or {}).get(s), -1))
        for i, (name, s) in enumerate(atlas.sockets)
    ]


def _f32(v: float) -> float:
    import ctypes

    return ctypes.c_float(v).value


def _chance(base: float, rate: float) -> float:
    """`notewalk.c`'s `chance`, in single precision where it is."""
    up = _f32(rate * 1000.0)
    x = _f32(_f32(1000.0 + up) * _f32(base * 1000.0))
    return min(1.0, float(int(_f32(x / 1000.0))) / 1000.0)


def _synthetic(
    spec,
    weights,
    rates,
    flat,
    effects=(),
    active=(),
    host_rates=(),
    music=1.0,
    perfect=1.0,
    cues=(12.0, 33.0, 55.0, 88.0, 110.0),
    fever=None,
):
    """A `BoardProgram` of one node (index 0) on a hand-made chart outcome: the node adds `flat`
    times its multiplier to member 0's first stat (the song's power, 10 without it), and carries
    `effects` (`batch.Effect`, the ACTIVE rows' spans index them). The score constant is the power
    times the score coefficient times `music` over `perfect`."""
    from hbuilder.domain.song import PreparedChartOutcome

    n = len(weights)
    times = tuple(float(i) for i in range(1, n + 1))
    outcome = PreparedChartOutcome(
        spec,
        times,
        tuple(weights),
        cues,
        times[-1],
        0.0,
        music,
        perfect,
        0.0,
        tuple(rates),
        0.0,
        None,
        fever,
        (),
        tuple(host_rates),
        0.0,
        False,
    )
    part = _Part.__new__(_Part)
    part.outcomes = [outcome]
    part.keys = (("A", "N-1"),)
    part._available = True
    part._uncertain = set()
    part._passive_node = False
    basis = batch.PowerBasis()
    basis.fixed, basis.absolute, basis.grouping_cap = 10.0, 0, 1e9
    part._basis = basis
    part._ops = (batch.StatOp * 1)(batch.StatOp(0, 0, 1, 1, flat))
    part._leader_rate = []
    part._skill = ([], [])
    part._active = list(active)
    part._effects = (batch.Effect * max(1, len(effects)))(*effects)
    part._singers = (batch.Span * 1)()
    part._cap = 1.0
    part._all_fire = False
    part._rates = (batch.D * max(1, len(host_rates)))(*host_rates)
    part._jobs = (batch.ChartJob * 1)(batch.pack(outcome))
    program = BoardProgram.__new__(BoardProgram)
    program._parts = [part]
    program.outcomes = part.outcomes
    return program


def _one_socket(permils):
    """One node reached from one socket; card k at `permils[k]`."""
    return batch.Layout.build([[(0, 0)]], 1, [0] * len(permils), list(permils))


def test_the_replay_keeps_the_walk_s_rounding_order():
    """`ceil(constant * weight * factor)` multiplies left to right: with weights of 0.1 and a
    factor of 3, `(c * 0.1) * 3` and `c * (0.1 * 3)` land on either side of an integer for some
    constants, so a replay that groups the product otherwise scores those notes one higher."""
    from hbuilder.domain.song import SCORE_COEFFICIENT

    # no member terms: every note's factor is 1 + the score rates (2.0); perfect undoes the
    # coefficient, so the constant is the power, an integer
    k_ = SCORE_COEFFICIENT
    program = _synthetic(((), (), ()), [0.1] * 40, [2.0], flat=50.0, perfect=k_)
    permils = list(range(25, 3001, 25))
    layout = _one_socket(permils)
    differ = 0
    with program.trial(layout, [-1]) as handle:
        for k, permil in enumerate(permils):
            got = handle.trial([(0, k)])
            assert got == _reference(program, layout, [k], [1])
            c = (10.0 + math.ceil(50.0 * ((1000 + permil) / 1000.0))) * k_ * 1.0 / k_
            differ += math.ceil(c * 0.1 * 3.0) != math.ceil(c * (0.1 * 3.0))
        assert handle.counts()["replayed"] == len(permils)
    assert differ  # the case the order decides is there


def test_a_bound_needs_every_note_non_decreasing_in_the_constant():
    """A negative factor makes a lower constant score higher: no bound is proven there."""
    program = _synthetic(((), (), ()), [1.0] * 30, [-3.0], flat=50.0)
    layout = _one_socket([2000])
    with program.trial(layout, [0]) as handle:
        floor = handle.state[0]
        got = handle.trial([(0, -1)], floor=floor)
        assert got is not batch.BELOW and got == _reference(program, layout, [-1], [1])
        assert got[0] > floor


def test_a_rider_s_boosted_chance_moving_alone_is_a_new_walk():
    """An activation-rate node whose change leaves the ACTIVE's own chance where it was but moves
    the chance a rider boosts it to: the trial is walked anew, not replayed."""
    base, team_rate, host = 0.46, 0.02, 0.13
    pick = None
    for step in range(1, 4000):
        v = step / 100000.0
        for permil in (150, 300, 550, 800, 1200):
            m = (1000 + permil) / 1000.0
            r1, r2 = team_rate + v, team_rate + v * m
            p1, p2 = _chance(base, r1), _chance(base, r2)
            b1, b2 = _chance(base, r1 + host), _chance(base, r2 + host)
            if p1 == p2 and 0 < p1 < 1 and b1 != b2 and b1 > p1 and b2 > p2:
                pick = (v, permil)
                break
        if pick:
            break
    assert pick is not None
    v, permil = pick
    row = (2, 0, 0, 1, 0, 0, -1, 0, 0, 1, 0.53, base, 29.0, 4.0, 0.0, 0.0)
    spec = ((row,), (-1.0,), ((2, 1, 0, 11.0),))
    active = [batch.Active(0, batch.Span(0, 0), batch.Span(0, 1), 29.0, 0.0, base, team_rate)]
    from hbuilder.domain.song import SCORE_COEFFICIENT

    # a constant of 10000: a rider's occupancy shows in every note it reaches
    program = _synthetic(
        spec,
        [1.1] * 150,
        [],
        flat=0.0,
        effects=[batch.Effect(0, v)],
        active=active,
        host_rates=[host],
        music=1000.0,
        perfect=SCORE_COEFFICIENT,
    )
    layout = _one_socket([permil])
    with program.trial(layout, [-1]) as handle:
        got = handle.trial([(0, 0)])
        assert got == _reference(program, layout, [0], [1])
        assert handle.counts()["walked"] == 1
        # the riders' occupancy is all that moved, and it moves the score
        assert got != handle.state


def test_the_leader_s_rate_and_both_skill_folds_follow_the_node():
    """The node is also the leader's activation rate and a skill-effect-up of each kind: every
    trial's ACTIVE chance and stacked rate follow its multiplier, as the batch's move folds them."""
    from hbuilder.domain.song import SCORE_COEFFICIENT

    base = 0.46
    active_row = (2, 0, 0, 1, 0, 0, -1, 0, 0, 1, 0.53, base, 29.0, 4.0, 0.0, 0.0)
    always_row = (0, 1, 0, 0, 0, 0, -1, 0, 0, 1, 0.3, 1.0, 0.0, 0.0, 0.0, 0.0)
    spec = ((active_row, always_row), (), ())
    active = [batch.Active(0, batch.Span(0, 0), batch.Span(0, 0), 29.0, 0.0, base, 0.02)]
    program = _synthetic(
        spec, [1.1] * 150, [], flat=20.0, active=active, music=1000.0, perfect=SCORE_COEFFICIENT
    )
    program._leader_rate = [(0, 0.04)]
    program._skill = ([(0, 0.02)], [(0, 0.05)])
    permils = [150, 300, 550, 800, 1200, 2000]
    layout = _one_socket(permils)
    with program.trial(layout, [-1]) as handle:
        assert handle.state == _reference(program, layout, [-1], [1])
        seen = {handle.state}
        for k in range(len(permils)):
            got = handle.trial([(0, k)])
            assert got == _reference(program, layout, [k], [1])
            seen.add(got)
        assert len(seen) == len(permils) + 1


def test_walk_and_flow_ignore_the_same_unbought_node(monkeypatch):
    from types import SimpleNamespace as NS

    sys.path.insert(0, str(HERE.parent))
    import connect_exact as ce

    monkeypatch.setattr(ce, "EXACT_DEALS", 0)
    monkeypatch.setattr(ce, "BEAM", 0)
    program = _synthetic(((), (), ()), [1.0] * 20, [], flat=50.0)
    layout = _one_socket([550])
    opened = [("A", "S-001")]
    atlas = NS(sockets=opened, cards={"X": 0}, layout=layout)
    role = NS(leader=NS(id="card-1"), members=[])
    info: dict = {}
    got = ce._native(
        program, atlas, role, {"chr-1": "A"}, {"X": (0, 550)}, opened, {}, {}, info, bought=[False]
    )
    assert got is None
    assert info["value"] == _reference(program, layout, [-1], [False])[0]
    assert info["value"] < _reference(program, layout, [0], [True])[0]
    # One initial state per search and one trial each on the walk and donor pass. No flow
    # measurement is needed for an effect on an unbought node.
    assert info["scored"] == 4


def test_a_team_past_the_walk_s_terms_is_declined_as_the_batch_declines_it():
    """More member terms than the walk's masks hold: the batch declines the move (status 1, the
    caller's exact fallback), and so does the handle, on its state and on every trial."""
    always_row = (0, 1, 0, 0, 0, 0, -1, 0, 0, 1, 0.01, 1.0, 0.0, 0.0, 0.0, 0.0)
    rows = (always_row,) * 65
    program = _synthetic((rows, (), ()), [1.0] * 20, [], flat=5.0)
    layout = _one_socket([550])
    assert _reference(program, layout, [-1], [1]) is None
    with program.trial(layout, [-1]) as handle:
        assert handle.state is None
        assert handle.trial([(0, 0)]) is None
        assert handle.deal([0], [True], [[0]], 3) is None


def test_a_multi_live_fever_section_replays_and_bounds_like_the_batch():
    """A fever section (`song.FeverBonus`): each note there also pays `ceil(coefficient x A)`,
    summed apart and weighed by the scale, in the replay's fixed notes and its slot regions
    alike; a bounded trial is not above its floor."""
    from hbuilder.domain.song import SCORE_COEFFICIENT, FeverBonus

    special = (3, 2, 0, 1, 0, 0, 1, 0, 0, 1, 0.4, 1.0, 0.0, 8.0, 0.0, 0.0)
    fever = FeverBonus(tuple(40 <= i < 100 for i in range(150)), 30.0, 0.05)
    program = _synthetic(
        ((special,), (), ()),
        [1.1] * 150,
        [0.1],
        flat=50.0,
        music=10.0,
        perfect=SCORE_COEFFICIENT,
        fever=fever,
    )
    permils = list(range(25, 2001, 25))
    layout = _one_socket(permils)
    bounded = 0
    with program.trial(layout, [10]) as handle:
        floor = handle.state[0]
        for k in range(len(permils)):
            got = handle.trial([(0, k)], floor=floor)
            expected = _reference(program, layout, [k], [1])
            if got is batch.BELOW:
                assert expected[0] <= floor
                bounded += 1
            else:
                assert got == expected
        counts = handle.counts()
    assert bounded and counts["replayed"]


def test_a_trial_that_moves_only_skill_up_replays_each_mask_s_factor():
    """The node is a skill-effect-up and nothing else that the walk's terms read: every trial
    keeps the state's live masks and recomputes their factors, and scores as the batch."""
    from hbuilder.domain.song import SCORE_COEFFICIENT

    always_row = (0, 1, 0, 0, 0, 0, -1, 0, 0, 1, 0.3, 1.0, 0.0, 0.0, 0.0, 0.0)
    special = (3, 2, 0, 1, 0, 0, 1, 0, 0, 1, 0.4, 1.0, 0.0, 8.0, 0.0, 0.0)
    program = _synthetic(
        ((always_row, special), (), ()),
        [1.1] * 150,
        [0.05],
        flat=0.0,
        music=1000.0,
        perfect=SCORE_COEFFICIENT,
    )
    program._skill = ([(0, 0.02)], [(0, 0.05)])
    permils = [150, 300, 550, 800, 1200, 2000]
    layout = _one_socket(permils)
    with program.trial(layout, [-1]) as handle:
        seen = {handle.state}
        for k in range(len(permils)):
            got = handle.trial([(0, k)])
            assert got == _reference(program, layout, [k], [1])
            seen.add(got)
        assert len(seen) == len(permils) + 1
        assert handle.counts()["replayed"] == len(permils) and handle.counts()["walked"] == 0


def test_a_board_without_nodes_scores_and_deals_as_the_batch_does():
    """An account with no board node the score reads: the program has no node at all, the batch
    scores it, and so does the handle -- its state, a card put in a socket that reaches nothing,
    and the deal's search, which finds nothing better than where it starts."""
    cfg, cards, charts = _real_inputs()
    rng = random.Random(5330)
    empty = dataclasses.replace(cfg.board, characters={})
    checked = 0
    for music in sorted(charts.music_ids):
        chart = charts.get(music, "EXPERT")
        if chart is None or not chart.singers:
            continue
        members, leaders = _random_team(rng, cards)
        basis = dataclasses.replace(cfg, active_all_fire=bool(checked % 2))
        program = BoardProgram(empty, Team(leaders[0], members), chart, basis, absolute=True)
        assert not program.keys
        for sockets in (0, 2):
            layout = batch.Layout.build([], sockets, [0, 0], [300, 550])
            expected = _reference(program, layout, [-1] * sockets, [])
            handle = program.trial(layout, [-1] * sockets)
            if handle is None:
                assert expected is None
                continue
            with handle:
                assert handle.state == expected
                if expected is None:
                    continue
                if sockets:
                    assert handle.trial([(0, 1)]) == expected
                    assert handle.trial([(0, 1)], floor=expected[0]) == expected
                restore = [(s, -1) for s in range(sockets)]
                found = handle.deal(range(sockets), [True] * sockets, [[1], [0]], 3, restore)
                assert found is not None and found[1].start == found[1].value == expected[0]
                assert found[0] == [-1] * sockets and handle.state == expected
                checked += 1
        if checked >= 12:
            break
    assert checked >= 12


def test_after_a_deal_the_state_is_its_answer_and_no_trial_waits_for_keep():
    """The search ends on a candidate it turned down: `keep()` must not take it. The state, its
    score and the next trials are the answer's, and a trial made before the search is gone too."""
    cfg, cards, charts = _real_inputs()
    rng = random.Random(5331)
    names = sorted(charts.music_ids)
    moved = 0
    for _i in range(200):
        chart = charts.get(rng.choice(names), "EXPERT")
        if chart is None or not chart.singers:
            continue
        members, leaders = _random_team(rng, cards)
        program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
        layout = _layout(rng, len(program.keys), 6, 10)
        every = [1] * len(program.keys)
        pools: dict = {}
        for card in range(10):
            pools.setdefault((layout.permil[card], layout.shape[card]), []).append(card)
        kinds = [pools[k] for k in sorted(pools, reverse=True)]
        handle = program.trial(layout, [-1] * 6)
        if handle is None:
            continue
        with handle:
            if handle.state is None:
                continue
            before = handle.state
            assert handle.trial([(0, 0)]) is not None  # a trial that would wait for keep
            found = handle.deal(range(6), [True] * 6, kinds, 3)
            assert found is not None
            answer = _reference(program, layout, found[0], every)
            assert handle.state == answer and answer[0] == found[1].value
            with pytest.raises(ValueError):
                handle.keep()
            assert handle.state == answer and handle.trial() == answer
            # and the handle goes on from the answer
            occ = list(found[0])
            free = next(c for c in range(10) if c not in occ)
            occ[2] = free
            got = handle.trial([(2, free)])
            assert got == _reference(program, layout, occ, every)
            handle.keep()
            assert handle.state == got
            with pytest.raises(ValueError):
                handle.deal(range(6), [True] * 5, kinds, 3)  # a socket left out
            # a search refused before it starts leaves the state, and nothing for keep either
            assert handle.trial([(2, -1)]) is not None
            with pytest.raises(ValueError):
                handle.deal(range(6), [True] * 6, kinds[1:], 3)  # cards of no class
            with pytest.raises(ValueError):
                handle.keep()
            assert handle.state == got and handle.trial() == got
            moved += answer != before
        if moved >= 10:
            break
    assert moved >= 10


def test_a_measure_is_the_state_in_proportion_to_the_constant_or_the_exact_total():
    """`Trial.measure` along random changes on real teams: the exact total when the walk moves; the
    state's total in proportion to the score constant when only that does -- within the rounding of
    the notes of the exact one -- and never a trial `keep` could take. `trust`: a bounded trial
    that does not raise the constant is below whatever the walk's factors are."""
    cfg, cards, charts = _real_inputs()
    rng = random.Random(53044)
    names = sorted(charts.music_ids)
    close = exact = below = 0
    for i in range(300):
        chart = charts.get(rng.choice(names), "EXPERT")
        if chart is None:
            continue
        members, leaders = _random_team(rng, cards)
        team = Team(leaders[0], members)
        program = BoardProgram(cfg.board, team, chart, cfg, absolute=True)
        n = len(program.keys)
        if not n:
            continue
        layout = _layout(rng, n, 6, 9)
        occ = [0, 1, 2, -1, -1, -1]
        handle = program.trial(layout, occ, [1] * n)
        if handle is None or handle.state is None:
            continue
        with handle:
            total = handle.state[0]
            for _step in range(20):
                nodes = [(k, 0) for k in rng.sample(range(n), min(n, rng.choice((1, 2, 5))))]
                before = handle.counts()["bounded"]
                worth = handle.measure(nodes=nodes)
                measured = handle.counts()["bounded"] > before
                with pytest.raises(ValueError):
                    handle.keep()
                got = handle.trial(nodes=nodes)
                assert (worth is None) == (got is None)
                if got is None or worth is None:
                    continue
                if measured:
                    # every note is rounded up once, and once more in a rider's span
                    assert abs(worth - got[0]) <= 4 * len(chart.notes) + 1
                    close += 1
                else:
                    assert worth == got[0]
                    exact += 1
                if measured and worth <= total:
                    handle.trust()
                    assert handle.trial(nodes=nodes, floor=total) is batch.BELOW
                    handle.trust(False)
                    assert got[0] <= total
                    below += 1
        if close > 200 and exact > 50 and below > 100:
            break
    assert close > 200 and exact > 50 and below > 100


def test_a_song_with_no_credited_cast_scores_every_board_s_bonus():
    """A whole-roster song: the program gives the number of the scorer, whose bonus is one running sum
    over every board under the cap, and declines the song only when asked to (`pooled` False)."""
    from hbuilder.domain.song import overall_power_for, score_song_detailed

    cfg, cards, charts = _real_inputs()
    rng = random.Random(8)
    songs = [
        c for m in sorted(charts.music_ids) if (c := charts.get(m, "EXPERT")) is not None and not c.singers
    ]
    if not songs:
        pytest.skip("no whole-roster song in the charts")
    seen = 0
    for i in range(40):
        chart = songs[i % len(songs)]
        members, leaders = _random_team(rng, cards)
        team = Team(leaders[0], members)
        plain = BoardProgram(cfg.board, team, chart, cfg, absolute=True, pooled=False)
        assert plain.move(plain.multipliers(cfg.board)) is None
        program = BoardProgram(cfg.board, team, chart, cfg, absolute=True)
        move = program.move(program.multipliers(cfg.board))
        if move is None:
            continue
        got = batch.score([move])[0]
        if got is None:
            continue
        power = overall_power_for(members, leaders[0], cfg)
        want = score_song_detailed(members, (leaders[0],), chart, cfg, deck_power=power)[0]
        assert got[0] == want.total_score
        seen += 1
    assert seen >= 10


def test_a_memo_answers_only_trials_that_are_below_their_floor():
    """The walks of one program remembered between its handles (`TrialMemo`): a bounded trial whose
    terms some walk had is answered from it, and every trial it answers is below its floor."""
    cfg, cards, charts = _real_inputs()
    rng = random.Random(53045)
    names = sorted(charts.music_ids)
    answered = walked = 0
    for _i in range(200):
        chart = charts.get(rng.choice(names), "EXPERT")
        if chart is None:
            continue
        members, leaders = _random_team(rng, cards)
        program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
        n = len(program.keys)
        acts = [
            i
            for i, effects in enumerate(program._node_effects)
            if any(e.kind in ("cooldown_shorten", "activation_rate_up") for e in effects)
        ]
        if not n or not acts:
            continue
        layout = _layout(rng, n, 6, 9)
        memo = batch.TrialMemo()
        for _handle in range(2):
            handle = program.trial(layout, [0, 1, 2, -1, -1, -1], [1] * n)
            if handle is None or handle.state is None:
                break
            with handle:
                handle.trust(memo=memo)
                total = handle.state[0]
                for _step in range(25):
                    nodes = [(k, 0) for k in {rng.choice(acts), *rng.sample(range(n), 2)}]
                    floor = total * rng.choice((1.0, 0.99, 0.9999))
                    got = handle.trial(nodes=nodes, floor=floor)
                    if got is batch.BELOW:
                        exact = handle.trial(nodes=nodes)
                        assert exact is not None and exact[0] <= floor
                        answered += 1
                    walked += handle.counts()["walked"] > 0
        if answered > 200 and walked:
            break
    assert answered > 200 and walked


def test_a_tied_passive_rate_s_trials_and_deal_are_the_best_of_its_parts():
    """A PASSIVE Activation Rate UP tied at its cut makes the program one part per set of
    rates (`BoardProgram`). Its handle answers each trial, `many` and `measure` as the best of
    the parts, equal to the batch on the move of the same state (`_reference`, whose best of
    the parts the exact scorer is checked against in `test_score_batch`); its deal ends on the
    best part's answer, worth at least what every part's own deal finds."""
    from test_notewalk import _tied_rate_teams

    cfg, cards, charts = _real_inputs()
    rng = random.Random(81)
    exact = bounded = dealt = trusted = chosen = 0
    for members, leaders in _tied_rate_teams(rng, cards, 6):
        for music_id in ("m0001", "m0342"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
            assert len(program._parts) > 1
            n = len(program.keys)
            sockets, ncards = 8, 10
            layout = _layout(rng, n, sockets, ncards)
            occ = [c if rng.random() < 0.8 else -1 for c in rng.sample(range(ncards), sockets)]
            bought = [1 if rng.random() < 0.9 else 0 for _ in range(n)]
            handle = program.trial(layout, occ, bought)
            if handle is None:
                # a part the batch declines
                continue
            with handle:
                assert handle.state == _reference(program, layout, occ, bought)
                for _step in range(40):
                    trial_sockets, nodes, new_occ, new_bought = _change(rng, occ, bought, ncards)
                    if len(set(c for c in new_occ if c >= 0)) != sum(c >= 0 for c in new_occ):
                        continue
                    floor = None
                    if handle.state is not None and rng.random() < 0.5:
                        floor = handle.state[0] + rng.choice((0.0, -1.0, 1000.0))
                    expected = _reference(program, layout, new_occ, new_bought)
                    if floor is not None and not nodes:
                        # the best of the parts, or a floor above it that no part passes
                        most = handle.most(trial_sockets, floor)
                        assert (most is None) == (expected is None)
                        if most is not None and expected is not None:
                            assert most[0] == expected[0] if most[1] else most[0] == floor >= expected[0]
                    got = handle.trial(trial_sockets, nodes, floor)
                    if got is batch.BELOW:
                        assert floor is not None and expected is not None and expected[0] <= floor
                        bounded += 1
                        continue
                    assert got == expected
                    exact += 1
                    if rng.random() < 0.4:
                        handle.keep()
                        occ, bought = new_occ, new_bought
                        assert handle.state == expected
                moves = [[(0, -1)], [(1, occ[0]), (0, occ[1])], []]
                totals = []
                for m in moves:
                    o = list(occ)
                    for s, c in m:
                        o[s] = c
                    ref = _reference(program, layout, o, bought)
                    totals.append(None if ref is None else ref[0])
                assert handle.many(moves)[1] == totals
                worth = handle.measure(sockets=moves[0])
                # in proportion to the score constant: within the rounding of the notes
                assert (worth is None) == (totals[0] is None)
                assert worth is None or abs(worth - totals[0]) <= 4 * len(chart.notes) + 1
                # trusted: a bounded trial may be answered by each part's constant and memo
                handle.trust(memo=batch.TrialMemo())
                for _step in range(20):
                    trial_sockets, nodes, new_occ, new_bought = _change(rng, occ, bought, ncards)
                    if len(set(c for c in new_occ if c >= 0)) != sum(c >= 0 for c in new_occ):
                        continue
                    if handle.state is None:
                        break
                    floor = handle.state[0] + rng.choice((0.0, -1.0))
                    got = handle.trial(trial_sockets, nodes, floor)
                    expected = _reference(program, layout, new_occ, new_bought)
                    if got is batch.BELOW:
                        assert expected is not None and expected[0] <= floor
                        trusted += 1
                    else:
                        assert got == expected
                handle.trust(False)
                # `first` >= 0: the first move at least the floor becomes the state of every part
                scored = [k for k, t in enumerate(totals) if t is not None]
                if scored:
                    level = totals[scored[-1]]
                    want = next(k for k in scored if totals[k] >= level)
                    assert handle.many(moves, 1, level)[0] == want
                    for s, c in moves[want]:
                        occ[s] = c
                    assert handle.state == _reference(program, layout, occ, bought)
                    chosen += 1
                pools: dict = {}
                for card in range(ncards):
                    pools.setdefault((layout.permil[card], layout.shape[card]), []).append(card)
                kinds = [pools[key] for key in sorted(pools, reverse=True)]
                found = handle.deal(range(sockets), [True] * sockets, kinds, 2)
            if found is None:
                continue
            cards_at, result = found
            answer = _reference(program, layout, cards_at, bought)
            assert answer is not None and result.value == answer[0]
            for part in program._parts:
                with part.trial(layout, occ, bought) as alone:
                    own = alone.deal(range(sockets), [True] * sockets, kinds, 2)
                    assert own is None or own[1].value <= result.value
            dealt += 1
    assert exact >= 50 and dealt >= 3 and chosen >= 3 and trusted >= 1


def test_the_parts_of_a_program_are_the_ones_built_alone(monkeypatch):
    """The parts after the first share what does not read their outcomes (`_Part.sibling`): the same
    compiled arrays, and the same scores, as with every part built whole."""
    from test_notewalk import _tied_rate_teams

    cfg, cards, charts = _real_inputs()
    rng = random.Random(83)
    made: list = []
    sibling = _Part.sibling

    def counted(self, outcomes):
        made.append(sibling(self, outcomes))
        return made[-1]

    compared = 0
    for members, leaders in _tied_rate_teams(rng, cards, 6):
        for music_id in ("m0001", "m0342"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            ask = (cfg.board, Team(leaders[0], members), chart, cfg)
            with monkeypatch.context() as m:
                m.setattr(_Part, "sibling", counted)
                shared = BoardProgram(*ask, absolute=True)
            with monkeypatch.context() as m:
                m.setattr(_Part, "sibling", lambda self, outcomes: None)
                whole = BoardProgram(*ask, absolute=True)
            assert len(shared._parts) == len(whole._parts) > 1
            for a, b in zip(shared._parts, whole._parts, strict=True):
                assert a.keys == b.keys and a.outcomes == b.outcomes and a._available == b._available
                assert a._passive_node == b._passive_node and a._uncertain == b._uncertain
                for name in ("_effects", "_ops"):
                    assert bytes(getattr(a, name)) == bytes(getattr(b, name)), name
                assert [bytes(x) for x in a._active] == [bytes(x) for x in b._active]
            for _ in range(20):
                values = [rng.choice((0.0, 100.0, 350.0)) for _ in shared.keys]
                moves = [p.move(values) for p in (shared, whole)]
                assert (moves[0] is None) == (moves[1] is None)
                if moves[0] is not None:
                    got, want = (batch.score([move])[0] for move in moves)
                    assert got == want
                    compared += got is not None
    assert compared >= 50 and any(part is not None for part in made)


def test_the_tied_rate_handle_takes_every_argument_of_the_trial_handle():
    """`_MaxTrial` (a program split by a tied PASSIVE Activation Rate UP) stands in for
    `batch.Trial` wherever a caller holds a trial handle: every public method has the same
    parameters, in the same order, with the same defaults, and there is a `state`."""
    import inspect

    from board_score_input import _MaxTrial

    public = sorted(
        n
        for n, v in vars(batch.Trial).items()
        if callable(v) and (not n.startswith("_") or n in ("__enter__", "__exit__"))
    )
    assert {"deal", "trial", "measure", "keep", "many", "trust", "counts", "close"} <= set(public)
    for name in public:
        ours = inspect.signature(getattr(_MaxTrial, name)).parameters.values()
        theirs = inspect.signature(getattr(batch.Trial, name)).parameters.values()
        assert [(p.name, p.kind, p.default) for p in ours] == [(p.name, p.kind, p.default) for p in theirs], (
            name
        )
    assert hasattr(_MaxTrial, "state")


def test_a_tied_passive_rate_s_deal_holds_a_card_no_class_lists():
    """The exact Connect deal on a program split by a tied PASSIVE Activation Rate UP, with a held
    card (`unlisted`, as `connect_exact._native` and `exact_exchange` pass it, pins or none): the
    card stays in its socket, the answer is the batch's best of the parts on its cards, and the
    search that `connect_exact.deal` runs answers on that handle."""
    from types import SimpleNamespace as NS

    from test_notewalk import _tied_rate_teams

    sys.path.insert(0, str(HERE.parent))
    import connect_exact as ce

    cfg, cards, charts = _real_inputs()
    rng = random.Random(121)
    dealt = native = 0
    for members, leaders in _tied_rate_teams(rng, cards, 4):
        for music_id in ("m0001", "m0342"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            program = BoardProgram(cfg.board, Team(leaders[0], members), chart, cfg, absolute=True)
            assert len(program._parts) > 1
            n = len(program.keys)
            sockets, ncards = 7, 8
            layout = _layout(rng, n, sockets, ncards)
            bought = [1] * n
            # card 0 held in socket 0, outside the sockets dealt and in no class's list
            pools: dict = {}
            for card in range(1, ncards):
                pools.setdefault((layout.permil[card], layout.shape[card]), []).append(card)
            order = sorted(pools, reverse=True)
            kinds = [pools[key] for key in order]
            held = (layout.permil[0], layout.shape[0])
            if held not in pools:
                kinds.append([])
                order.append(held)
            # nothing held (`{}` from `connect_exact._native`, None from `exact_exchange`): every
            # card in its class, every socket dealt; then card 0 held
            every_kind = [sorted({0, *pool}) if key == held else pool for key, pool in zip(order, kinds)]
            asked = [
                (occ, range(sockets), every_kind, unlisted)
                for occ in ([-1] * sockets,)
                for unlisted in ({}, None)
            ]
            asked.append(([0] + [-1] * (sockets - 1), range(1, sockets), kinds, {0: order.index(held)}))
            for occ, team, classes, unlisted in asked:
                handle = program.trial(layout, occ, bought)
                if handle is None:
                    break
                with handle:
                    found = handle.deal(team, [True] * sockets, classes, 2, (), unlisted)
                if found is None:
                    continue
                cards_at, result = found
                if unlisted:
                    assert cards_at[0] == 0 and cards_at.count(0) == 1
                assert (result.value,) == _reference(program, layout, cards_at, bought)[:1]
                dealt += 1
            # the same through the search `connect_exact.deal` runs on a handle, card 0 held
            names = {f"chr-{i}": f"N{i}" for i in range(sockets)}
            role = NS(leader=NS(id="card-0"), members=[NS(id=f"card-{i}") for i in range(1, 6)])
            every = {f"c{i}": (layout.shape[i], layout.permil[i]) for i in range(ncards)}
            atlas = NS(
                sockets=sorted((name, "S") for name in names.values()),
                cards={c: i for i, c in enumerate(every)},
                layout=layout,
            )
            info: dict = {}
            answer = ce._native(
                program,
                atlas,
                role,
                names,
                {c: v for c, v in every.items() if c != "c0"},
                [(f"N{i}", "S") for i in range(1, sockets)],
                {("chr-0", "S"): "c0"},
                {},
                info,
                held={"c0": every["c0"]},
            )
            if "value" not in info:
                continue
            assert answer is None or ("chr-0", "S") not in answer or answer[("chr-0", "S")] == "c0"
            native += 1
    assert dealt >= 8 and native >= 2
