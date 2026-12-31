"""Boards as they are, assembled over a cache's parsed bench (`board_from_state`'s `bench_cache`).

The account's ~50 bench boards are the same for every team, so the leaf takes them from the
worker's `PlanCache` instead of parsing them for each team. The model must be the one the plain
parse builds: the same boards in the same order, the same digests and floats. A new bench mapping
is a new entry: a board that changed is never served from an older mapping.

Real dumps (skilltree, master, charts, catalogue, the account's board state); skips when they are
absent."""

from __future__ import annotations

import copy
import dataclasses
import itertools

import pytest

TEAMS = 6
CHARTS = 3


@pytest.fixture(scope="module")
def account():
    import sys
    from pathlib import Path

    kernel = str(Path(__file__).resolve().parent / "kernel")  # `ondemand` imports `surrogate` from there
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    import ondemand

    from hbuilder.solver import parallel_refine as pr

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions({"boards": "as_is"}), "EXPERT")
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    ctx = built["ctx"]
    if ctx.board_state is None or not ctx.bench_characters or not ctx.board_state_slots:
        pytest.skip("the account has no board state here")
    pool = pr.RefinePool(ctx, workers=1)
    return ctx, pool


def _teams(ctx, count):
    """Teams of six distinct characters from the account's cards, most of them with a board in the
    state (each replaces its bench entry in place)."""
    from hbuilder.domain.team import Team

    stated = set(ctx.board_state)
    by_chr: dict[str, list] = {}
    for card in sorted(ctx.cards, key=lambda c: c.id):
        by_chr.setdefault("chr-" + card.id.split("-")[1], []).append(card)
    chrs = sorted(by_chr, key=lambda c: (c not in stated, c))
    teams = []
    for start in range(0, len(chrs) - 5, 3):
        picked = chrs[start : start + 6]
        cards = [by_chr[c][(start // 3) % len(by_chr[c])] for c in picked]
        teams.append(Team(leader=cards[0], members=tuple(cards[1:])))
        if len(teams) == count:
            break
    if not teams:
        pytest.skip("the account has too few characters")
    return teams


def _state_board(ctx, pool, team, bench, cache, *, socket_bench=False, use_slots=True, placed=True):
    from hbuilder.solver.parallel_refine import board_from_state

    return board_from_state(
        team,
        ctx.board_state,
        cfg=ctx.cfg,
        skilltree=ctx.skilltree,
        node_effect_ids=ctx.node_effect_ids,
        tree_for=pool._tree_for,
        connect_cards=ctx.connect_cards,
        bench_characters=bench,
        name_by_chr=ctx.name_by_chr,
        sings=False,
        use_slots=use_slots,
        socket_bench=socket_bench,
        bench_sockets=ctx.bench_sockets,
        bench_cache=cache,
        placed=placed,
    )


def _assert_same_model(plain, cached, team):
    """`cached` is `plain`: equal fields, the same board order, a digest per board of that very
    board, and bit-identical stat terms, Overall Power and Unit Score for every card and leader."""
    assert cached == plain
    assert list(cached.characters) == list(plain.characters)
    for name, board in plain.characters.items():
        assert cached.characters[name] == board
    assert list(cached._digests) == list(cached.characters)
    for name, digest in cached._digests.items():
        assert digest.board is cached.characters[name]
    cards = (team.leader, *team.members)
    for leader in (None, team.leader.member, team.members[0].member):
        assert cached.power_bonus_for(team.members, leader) == plain.power_bonus_for(team.members, leader)
        for card in cards:
            key = (leader, card.id, card.member, frozenset())
            assert cached._terms(card, leader) == plain._terms(card, leader), key


def _unit_score(team, cfg, board):
    from hbuilder.domain.score_breakdown import deck_screen_unit_score
    from hbuilder.domain.scoring import score_with_breakdown

    return deck_screen_unit_score(
        score_with_breakdown(team, dataclasses.replace(cfg, board=board))
    ).unit_score


def test_the_cached_bench_builds_the_plain_model(account):
    """On the account's own state, each team's model over the cache's bench is the plain parse's,
    and it is built over the cache's `BoardBase` (the bench's boards are the cache's objects)."""
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    cache = new_plan_cache(ctx, pool._by_id)
    bench = ctx.bench_characters
    for team in _teams(ctx, TEAMS):
        plain, plain_sockets = _state_board(ctx, pool, team, bench, None)
        cached, cached_sockets = _state_board(ctx, pool, team, bench, cache)
        assert cached_sockets == plain_sockets
        assert plain._base is None
        assert cached._base is cache.bench_base(bench)
        team_names = {c.member for c in (team.leader, *team.members)}
        shared = cache.bench_boards(bench)
        reused = [n for n in cached.characters if n in shared and n not in team_names]
        assert reused and all(cached.characters[n] is shared[n] for n in reused)
        _assert_same_model(plain, cached, team)
        assert _unit_score(team, ctx.cfg, cached) == _unit_score(team, ctx.cfg, plain)


@pytest.mark.parametrize("use_slots", (True, False))
def test_the_model_alone_is_the_one_with_its_placements(account, use_slots):
    """A caller that takes no placements (`placed` off) gets the same model, the sockets as they are
    or dealt; with them as they are nothing is valued to report them."""
    from hbuilder.domain import board_plan
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    cache = new_plan_cache(ctx, pool._by_id)
    for team in _teams(ctx, TEAMS):
        whole, placements = _state_board(ctx, pool, team, ctx.bench_characters, cache, use_slots=use_slots)
        with pytest.MonkeyPatch.context() as patch:
            if use_slots:
                patch.setattr(board_plan, "power_node_values", None)
            alone, none = _state_board(
                ctx, pool, team, ctx.bench_characters, cache, use_slots=use_slots, placed=False
            )
        assert placements and none == []
        _assert_same_model(whole, alone, team)


def test_a_character_missing_from_the_bench_is_appended_as_in_the_plain_parse(account):
    """A team character the bench lacks goes last, as `board_from_mapping` puts it."""
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    cache = new_plan_cache(ctx, pool._by_id)
    team = _teams(ctx, 1)[0]
    gone = team.members[0].member
    if gone not in ctx.bench_characters:
        pytest.skip("the test team's member has no bench entry")
    bench = {name: rows for name, rows in ctx.bench_characters.items() if name != gone}
    plain, _ = _state_board(ctx, pool, team, bench, None)
    cached, _ = _state_board(ctx, pool, team, bench, cache)
    assert list(plain.characters)[-1] == gone or gone not in plain.characters
    _assert_same_model(plain, cached, team)


def test_a_team_board_is_parsed_once_for_its_nodes_and_cards(account, monkeypatch):
    """The teams that share a holomem on the same nodes and cards share her parsed board; other nodes
    or other cards are another board, the plain parse's; and the cache drops the oldest."""
    from hbuilder.domain import board_plan
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    monkeypatch.setattr(board_plan, "_STATED_BOARDS_MAX", 8)
    cache = new_plan_cache(ctx, pool._by_id)
    team = _teams(ctx, 1)[0]
    name, chr_id = team.leader.member, "chr-" + team.leader.id.split("-")[1]
    state = ctx.board_state
    bare = {**state, chr_id: {**state[chr_id], "slots": {}}}
    fewer = {**state, chr_id: {**state[chr_id], "nodes": [n for n in state[chr_id]["nodes"] if n != "G-001"]}}
    first = _state_board(ctx, pool, team, ctx.bench_characters, cache)[0]
    assert "G-001" in state[chr_id]["nodes"]
    for changed in (state, fewer, bare, state):
        now = dataclasses.replace(ctx, board_state=changed)
        plain = _state_board(now, pool, team, ctx.bench_characters, None)[0]
        held = _state_board(now, pool, team, ctx.bench_characters, cache)[0]
        _assert_same_model(plain, held, team)
        same = plain.characters[name] == first.characters[name]
        assert (held.characters[name] is first.characters[name]) == same and same == (changed is state)
    for other in _teams(ctx, TEAMS):
        _state_board(ctx, pool, other, ctx.bench_characters, cache)
        assert len(cache._stated) <= 8


def test_a_changed_bench_is_never_served_from_the_older_one(account):
    """A new mapping with one board changed (a Connect multiplier, a node dropped) gives the plain
    parse of the new mapping, not the model the older mapping gave; the comparison sees the change."""
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    cache = new_plan_cache(ctx, pool._by_id)
    team = _teams(ctx, 1)[0]
    team_names = {c.member for c in (team.leader, *team.members)}
    old = ctx.bench_characters
    before, _ = _state_board(ctx, pool, team, old, cache)
    name = next(
        n
        for n, rows in old.items()
        if n not in team_names and any(r.get("effects") for r in rows) and len(rows) > 1
    )
    for change in ("multiplier", "dropped"):
        bench = copy.deepcopy(dict(old))
        if change == "multiplier":
            row = next(r for r in bench[name] if r.get("effects"))
            row["connect_multiplier"] = float(row.get("connect_multiplier", 1.0)) + 0.5
        else:
            bench[name] = bench[name][1:]
        plain, _ = _state_board(ctx, pool, team, bench, None)
        cached, _ = _state_board(ctx, pool, team, bench, cache)
        _assert_same_model(plain, cached, team)
        assert cached != before
        assert cached.characters[name] != before.characters[name]
    again, _ = _state_board(ctx, pool, team, old, cache)
    _assert_same_model(before, again, team)


def test_a_bench_the_matching_re_sockets_is_parsed_as_it_comes_out(account):
    """With `socket_bench` the team's matching re-assigns bench sockets and rewrites those boards:
    the cache's bench is not used there, and the model is the plain one."""
    from hbuilder.solver.parallel_refine import new_plan_cache

    ctx, pool = account
    cache = new_plan_cache(ctx, pool._by_id)
    for team in _teams(ctx, 2):
        plain, plain_sockets = _state_board(
            ctx, pool, team, ctx.bench_characters, None, socket_bench=True, use_slots=False
        )
        cached, cached_sockets = _state_board(
            ctx, pool, team, ctx.bench_characters, cache, socket_bench=True, use_slots=False
        )
        assert cached_sockets == plain_sockets
        _assert_same_model(plain, cached, team)


def test_the_leaf_scores_the_same_with_and_without_the_plan_cache(account):
    """`evaluate` on boards as they are: with the plan cache (its bench reused) the very floats of
    the plain leaf, per chart, by the expectation and by the Max."""
    import leaf_inputs

    from hbuilder.solver import parallel_refine as pr

    ctx, pool = account
    charts = tuple(
        itertools.islice(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"), CHARTS)
    )
    ctx = dataclasses.replace(ctx, charts=charts)
    cache = pr.new_plan_cache(ctx, pool._by_id)
    for team in _teams(ctx, 3):
        ids = (team.leader.id, tuple(m.id for m in team.members))
        for selection in ((), (None, False, "both")):
            args = (ctx, pool._by_id, pool._tree_for, pool._budget_for, (*ids, *selection))
            plain = pr.evaluate(*args, per_chart=True)
            cached = pr.evaluate(*args, plan_cache=cache, per_chart=True)
            assert cached == plain
