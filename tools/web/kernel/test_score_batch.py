"""The public batch and physical placement interfaces against independent board and chart walks."""

from __future__ import annotations

import dataclasses
import itertools
import random
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import notewalk  # noqa: E402
import score_batch as batch  # noqa: E402
from board_score_input import BoardProgram, DealScores, SocketMap  # noqa: E402
from test_notewalk import _random_team, _real_inputs  # noqa: E402

from hbuilder.domain import board, song  # noqa: E402
from hbuilder.domain.team import Team  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="requires kernel compiler")


def test_socket_move_swap_and_overlapping_reach():
    layout = batch.Layout.build([[(0, 0), (1, 1)], [(0, 1)], [(1, 0)]], 2, [0, 1], [550, 1200])
    assert list(layout.place([0, 1])) == [2.75, 1, 1]
    assert list(layout.place([1, 0])) == [1, 2.2, 1.55]
    assert list(layout.place([-1, 0])) == [1, 1, 1.55]
    with pytest.raises(ValueError):
        layout.place([1, 1])
    assert batch.score([]) == []


def test_placements_with_one_key_give_the_nodes_read_the_same_multipliers():
    """`DealScores`: the key tells apart every placement that moves a node the program reads, and a
    card that reaches none of them leaves it as it is."""
    rng = random.Random(109)
    sockets = [("a", f"S-{i:03}") for i in range(6)]
    shape, permil = [0, 0, 1, 1, 2, 2], [550, 550, 550, 1200, 1200, 700]
    repeats = 0
    for _ in range(40):
        reaches = [
            sorted({(rng.randrange(6), rng.randrange(3)) for _ in range(rng.randrange(4))}) for _ in range(12)
        ]
        atlas = SocketMap.__new__(SocketMap)
        atlas.cards = {f"c{i}": i for i in range(6)}
        atlas.sockets = tuple(sockets)
        atlas.layout = batch.Layout.build(reaches, 6, shape, permil)
        nodes = [frozenset(rng.sample(range(12), k)) for k in (0, 2, 4)]
        scores = DealScores(atlas, [SimpleNamespace(read_nodes=lambda n=n: n) for n in nodes])
        seen: list[dict] = [{} for _ in nodes]
        for _ in range(60):
            cards = rng.sample([*atlas.cards, None, None, None], 6)
            slots = {s: c for s, c in zip(sockets, cards) if c}
            values = atlas.place(slots)
            for held, read, key in zip(seen, nodes, scores.keys(slots)):
                got = tuple(values[i] for i in sorted(read))
                repeats += key in held
                assert held.setdefault(key, got) == got
        assert len(seen[0]) == 1  # a program that reads no node sees one placement
    assert repeats > 3000


def test_a_placement_key_without_sockets_and_what_it_refuses():
    """No socket open gives an empty key; a socket that is not open and a card in two sockets are
    refused as `place` does, known key or not."""
    atlas = SocketMap.__new__(SocketMap)
    atlas.cards, atlas.sockets = {"c": 0}, ()
    program = SimpleNamespace(read_nodes=lambda: frozenset({0}))
    atlas.layout = batch.Layout.build([[]], 0, [0], [550])
    assert DealScores(atlas, [program]).keys({}) == [b""]
    atlas.sockets = (("a", "S-001"),)
    atlas.layout = batch.Layout.build([[(0, 0)]], 1, [0], [550])
    scores = DealScores(atlas, [program])
    scores._known[0][scores.keys({})[0]] = 1.0
    assert scores({}) == [1.0]
    with pytest.raises(ValueError, match="outside the unlocked set"):
        scores({("a", "S-002"): "c"})
    atlas.cards, atlas.sockets = {"c": 0, "d": 1}, (("a", "S-001"), ("a", "S-002"))
    atlas.layout = batch.Layout.build([[(0, 0), (1, 0)]], 2, [0, 0], [550, 550])
    scores = DealScores(atlas, [program])
    scores._known[0][scores.keys({("a", "S-001"): "c", ("a", "S-002"): "d"})[0]] = 1.0
    with pytest.raises(ValueError, match="twice"):
        scores({("a", "S-001"): "c", ("a", "S-002"): "c"})


def test_rate_cooldown_rider_and_earliest_legal_tie():
    from hbuilder.domain.scoring_models import MultiplicativeRateUp

    row = (2, 0, 0, 1, 0, 0, -1, 0, 0, 1, 0.53, 0.46, 29.0, 4.0, 0.0, 0.0)
    host = ((2, 1, 0, 11.0),)
    times = tuple(float(i) for i in range(1, 151))
    weights = (1.1,) * len(times)
    cues = (12.0, 33.0, 55.0, 88.0, 110.0)
    perms = tuple(itertools.permutations(range(5)))
    masks = [tuple(p[0] == i for p in perms) for i in reversed(range(5))]
    base = song.PreparedChartOutcome(
        ((row,), (-1.0,), host),
        times,
        weights,
        cues,
        times[-1],
        103.0,
        1.3,
        136.0,
        0.02,
        (),
        0.14,
        None,
        None,
        (),
        (),
        103.0,
        False,
    )
    moves, expected = [], []
    for all_fire, mult in itertools.product((False, True), (1.0, 1.55, 2.2)):
        rate = 0.02 + 0.07 * mult
        p = 1.0 if all_fire else MultiplicativeRateUp().apply(0.46, rate)
        boosted = MultiplicativeRateUp().apply(0.46, rate + 0.13)
        q = (boosted - p) / (1.0 - p) if 0 < p < 1 and boosted > p else -1.0
        interval = 29 / (1 + (0.025 + 0.06 * mult))
        variant = (*row[:11], p, interval, *row[13:])
        outcomes = [dataclasses.replace(base, allowed=m) for m in masks]
        moves.append(
            batch.candidate(
                outcomes,
                multipliers=[mult],
                effects=[batch.Effect(0, 0.06), batch.Effect(0, 0.07)],
                active=[batch.Active(0, batch.Span(0, 1), batch.Span(1, 1), 29, 0.025, 0.46, 0.02)],
                all_fire=all_fire,
                host_rates=[0.13],
            )
        )
        answers = [
            notewalk.score_chart(
                ((variant,), (q,), host),
                times,
                weights,
                cues,
                times[-1],
                103 * song.SCORE_COEFFICIENT * 1.3 / 136 * 1.02,
                (),
                0.14,
                m,
            )
            for m in masks
        ]
        expected.append(min(answers, key=lambda x: (-x[0], x[1])))
    assert batch.score(moves) == expected


def test_exact_walk_on_real_teams_and_board_variants(monkeypatch):
    cfg, cards, charts = _real_inputs()
    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", notewalk.walk)
    monkeypatch.setattr(song, "CHART_KERNEL", False)
    rng = random.Random(52153)
    chart = charts.get("m0112", "EXPERT")
    if chart is None:
        chart = charts.get(sorted(charts.music_ids)[0], "EXPERT")
    assert chart is not None
    accepted = ties = riders = 0
    for i in range(150):
        members, leaders = _random_team(rng, cards)
        leader = leaders[0]
        team = Team(leader, members)
        basis = dataclasses.replace(cfg, active_all_fire=bool(i % 2))
        physical = basis.board
        absolute = (i // 2) % 2 == 0
        power = song.overall_power_for(members, leader, basis) if absolute else None
        expected = song.score_song_detailed(members, (leader,), chart, basis, deck_power=power)[0]
        order = tuple([c.id for c in members].index(cid) for cid in expected.member_order)
        outcomes = song.prepare_chart_outcomes(members, leader, chart, basis, deck_power=power)
        if not outcomes:
            continue
        answer = batch.score([batch.candidate(outcomes)])[0]
        if answer is None:
            continue
        assert answer == (expected.total_score, order)
        ties += len(outcomes) > 1
        riders += bool(outcomes[0].rider_rates)
        if i < 10:
            program = BoardProgram(physical, team, chart, basis, absolute=absolute)
            mask = program.multipliers(physical)
            move = program.move(mask)
            if move is not None:
                assert batch.score([move])[0] == answer
                accepted += 1
        if i >= 10 and ties and riders and accepted:
            break
    assert accepted and ties and riders


def _without(
    template: board.BoardModel, rng: random.Random, names: set[str], share: float
) -> board.BoardModel:
    """`template` with about `share` of the nodes of `names`' boards taken out, the order kept."""
    return board.BoardModel(
        characters={
            name: dataclasses.replace(
                cb, nodes=tuple(n for n in cb.nodes if name not in names or rng.random() >= share)
            )
            for name, cb in template.characters.items()
        },
        name_by_chr=template.name_by_chr,
    )


def test_a_tied_passive_rate_scores_every_board_as_the_exact_scorer(monkeypatch):
    """A PASSIVE Activation Rate UP tied at its cut pays different members in different
    orders, and the order that wins moves with the board. The board program holds one part
    per set of rates and answers the best of them, so on every board drawn from its template
    its move gives the exact scorer's total and order, also where the winning
    rates are not those of the template's best order (the trials: `test_score_trial`)."""
    from test_notewalk import _tied_rate_teams

    cfg, cards, charts = _real_inputs()
    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", notewalk.walk)
    monkeypatch.setattr(song, "CHART_KERNEL", False)
    rng = random.Random(20261216)
    checked = moved = 0
    mixed: list = []
    for members, leaders in _tied_rate_teams(rng, cards, 8):
        leader = leaders[0]
        names = {c.member for c in (*members, leader)}
        ids = [c.id for c in members]
        for music_id in ("m0001", "m0342"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            program = BoardProgram(cfg.board, Team(leader, members), chart, cfg, absolute=True)
            assert len({o.member_rates for o in program.outcomes}) > 1
            template_rates = None
            for k in range(6):
                model = cfg.board if k == 0 else _without(cfg.board, rng, names, 0.15 * k)
                cfg_m = dataclasses.replace(cfg, board=model)
                power = song.overall_power_for(members, leader, cfg_m)
                expected = song.score_song_detailed(members, (leader,), chart, cfg_m, deck_power=power)[0]
                order = tuple(ids.index(cid) for cid in expected.member_order)
                at = song._PERMUTATION_INDEX[order]
                rates = next(o.member_rates for o in program.outcomes if o.allowed is None or o.allowed[at])
                values = program.multipliers(model)
                assert values is not None
                move = program.move(values)
                if move is None:
                    continue
                assert batch.score([move])[0] == (expected.total_score, order)
                mixed.append(move)
                if template_rates is None:
                    template_rates = rates
                moved += rates != template_rates
                checked += 1
    assert checked >= 20 and moved >= 1
    # one list mixing best-of-parts moves and plain ones (each part alone) answers, in order,
    # what each gives alone
    moves = [m for move in mixed[:6] for m in (move, *move)]
    assert isinstance(moves[0], batch.MaxMove) and not isinstance(moves[1], batch.MaxMove)
    assert batch.score(moves) == [batch.score([m])[0] for m in moves]


def test_integer_stat_ceiling_group_cap_and_cast():
    basis = batch.PowerBasis()
    basis.stats[0][:] = (1234, 1111, 999)
    basis.grouping_cap = board.GROUPING_ALL_CAP
    basis.fixed, basis.absolute, basis.permyriad, basis.memory = 7000, 1, 1250, 17
    basis.bases[:] = [1400] * 5
    raw = [(0, 0, 1, 1, 50), (0, 1, 1, 7, 710), (1, 2, 1, 1, 0.03), (1, 4, 1, 1, 0.06)]
    ops = (batch.StatOp * len(raw))(*(batch.StatOp(*r) for r in raw))
    from math import ceil

    from hbuilder.domain.collection import member_power_up

    for x, y in [(0, 0), (1.55, 1.25), (1, 1)]:
        plain = ceil(50 * x) + 3 * min(ceil(710 * x), board.GROUPING_ALL_CAP) + ceil(0.03 * y * 1234)
        cast = ceil((0.03 * y + 0.06 * y) * 1234) - ceil(0.03 * y * 1234)
        earned = member_power_up([1400 + plain + cast, *([1400] * 4)], 1250)
        assert basis.resolve(ops, (batch.D * 2)(x, y)) == 7000 + plain + 17 + earned + cast


def test_physical_team_to_singer_bench_swap_against_board_and_python_walk(monkeypatch):
    cfg, cards, charts = _real_inputs()
    chart = next(
        c
        for music in sorted(charts.music_ids)
        if (c := charts.get(music, "EXPERT")) is not None and c.singers
    )
    singer = cfg.board._holomem_names(chart.singers)[0]
    members, leaders = _random_team(random.Random(7), [c for c in cards if c.member != singer])
    team = Team(leaders[0], members)
    owner = members[0].member
    flat = board.BoardEffect("stat", "stat", "all", 50, "member")
    yellow = board.BoardEffect(
        "song_score_bonus", "song_score_bonus", "", 0.02, "account", song_scope=chart.singer_type
    )
    keys = ((owner, "R-001"), (singer, "Y-001"))

    def model(team_multiplier, bench_multiplier):
        chars = {
            name: board.CharacterBoard(name, (board.BoardNode(node, (effect,), factor),))
            for (name, node), effect, factor in zip(
                keys, (flat, yellow), (team_multiplier, bench_multiplier), strict=True
            )
        }
        return board.BoardModel(characters=chars, name_by_chr=cfg.board.name_by_chr)

    sockets = [(owner, "S-001"), (singer, "S-001")]
    geometry = dict(
        members=[dict(name=n, model=n) for n in (singer, owner)],
        models={owner: {"S-001": (2, 2), "R-001": (3, 2)}, singer: {"S-001": (2, 2), "Y-001": (3, 2)}},
        card_connect={"a": "left", "b": "right"},
        connect={"left": dict(area="l", levels=[{"v": 550}]), "right": dict(area="r", levels=[{"v": 1200}])},
        extents={"l": [(-1, 0)], "r": [(1, 0)]},
    )
    mapping = SocketMap(keys, sockets, ("a", "b"), geometry, SimpleNamespace(for_card=lambda card: (1, "")))
    pr = BoardProgram(model(1, 1), team, chart, cfg, absolute=True)
    monkeypatch.setattr(song, "CHART_KERNEL", False)
    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", notewalk.walk)
    moves, expected = [], []
    for occupants, multipliers in [(("a", "b"), (1, 2.2)), (("b", "a"), (2.2, 1)), ((None, "b"), (1, 2.2))]:
        slots = {key: card for key, card in zip(sockets, occupants, strict=True) if card}
        values = mapping.place(slots)
        assert tuple(values) == multipliers
        move = pr.move(values)
        assert move is not None
        moves.append(move)
        variant = dataclasses.replace(cfg, board=model(*multipliers))
        assert (
            variant.board.song_score_bonus_for(chart.singers, scope=chart.singer_type)
            == 0.02 * multipliers[1]
        )
        power = song.overall_power_for(members, team.leader, variant)
        ref = song.score_song_detailed(members, (team.leader,), chart, variant, deck_power=power)[0]
        expected.append((ref.total_score, tuple([c.id for c in members].index(x) for x in ref.member_order)))
    assert expected[0] != expected[1] and batch.score(moves) == expected
