"""Pinned sockets (a Secondary target `{chr, socket, mode: "keep"}`): the card the account has in
that socket stays there in every Connect deal of a re-plan, team or bench, and no other socket takes
it. The request (`ondemand.parse_assumptions`, `Assumptions.plan_opts`), the leaf's deal
(`board_plan.board_model_from_plan`) and its compiled paths (the same answer), the common deal
(`common_deal.deal_problem` / `solve`), the exact deal (`connect_exact.deal`, its trial handle and
the batch alike), the planner, Highlight, a setup per song, the reference path and Challenge Live,
on the account's own files. A pin the free deal already keeps changes nothing, and a socket target
on an empty socket pins nothing."""

from __future__ import annotations

import dataclasses

import pytest

LEADER = "card-00002-5-uniq-0104-00"
MEMBERS = (
    "card-00002-5-uniq-0104-00",
    "card-00019-5-uniq-0108-00",
    "card-00031-5-uniq-0105-00",
    "card-00034-5-uniq-0027-00",
    "card-03006-5-uniq-0038-00",
)
PLAN = {
    "level": "account",
    "bloom": "account",
    "sp_training": "account",
    "branches": "GBRY",
    "boards": "plan",
}


# --------------------------------------------------------------------------- the request
def test_a_socket_target_parses_apart_from_the_node_targets_and_round_trips():
    import ondemand

    raw = {
        **PLAN,
        "targets": [
            {"chr": "chr-00031", "node": "B-013", "mode": "buy"},
            {"chr": "chr-00031", "socket": "S-004", "mode": "keep"},
        ],
    }
    a = ondemand.parse_assumptions(raw)
    assert a.targets == (("chr-00031", "B-013", "buy"),)
    assert a.sockets == (("chr-00031", "S-004"),)
    assert a.replan
    doc = ondemand.assumptions_doc(a)
    assert [list(s) for s in doc["sockets"]] == [["chr-00031", "S-004"]]
    # what a row's detail sends back reads as the same assumptions
    assert ondemand.parse_assumptions({**doc, "sockets": [list(s) for s in doc["sockets"]]}) == a
    for bad in (
        {"chr": "chr-00031", "socket": "S-004", "mode": "buy"},
        {"chr": "chr-00031", "socket": "B-004"},
    ):
        with pytest.raises(ValueError):
            ondemand.parse_assumptions({**PLAN, "targets": [bad]})


def test_without_a_socket_target_the_request_is_as_before():
    import ondemand

    a = ondemand.parse_assumptions(
        {**PLAN, "targets": [{"chr": "chr-00031", "node": "B-013", "mode": "keep"}]}
    )
    assert a.sockets == ()
    assert "sockets" not in ondemand.assumptions_doc(a)
    assert "sockets" not in a.plan_opts("expected")
    assert a.key() == (*a.engine_key(), "None", False, "GBRY", a.targets, 0.0)


def _account_boards() -> dict:
    """The account's `board_state.json`, or a skip where this checkout has none."""
    import materials_plan

    try:
        state = materials_plan._read("board_state.json")
    except OSError as exc:
        pytest.skip(f"the account's boards are not on this checkout: {exc!r}")
    if not state:
        pytest.skip("the account's boards are not on this checkout")
    return state


def test_a_pinned_socket_names_the_accounts_card_and_stays_bought():
    import materials_plan
    import ondemand

    state = _account_boards()
    chr_id, socket, card = _held_socket(state, "S-004")
    a = ondemand.parse_assumptions({**PLAN, "targets": [{"chr": chr_id, "socket": socket, "mode": "keep"}]})
    opts = a.plan_opts("expected")
    assert opts["sockets"] == {chr_id: {socket: card}}
    assert opts["targets"][chr_id][socket] == "hold"
    assert "sockets" in materials_plan._NOT_SOLVER_OPTS
    empty = next(
        (
            (c, s)
            for c, v in state.items()
            for s in ("S-002", "S-003", "S-004")
            if s in (v.get("nodes") or ()) and not (v.get("slots") or {}).get(s)
        ),
        None,
    )
    if empty is not None:
        b = ondemand.parse_assumptions(
            {**PLAN, "targets": [{"chr": empty[0], "socket": empty[1], "mode": "keep"}]}
        )
        assert "sockets" not in b.plan_opts("expected")


def _held_socket(state, socket):
    for chr_id, entry in sorted(state.items()):
        card = (entry.get("slots") or {}).get(socket)
        if card and socket in (entry.get("nodes") or ()):
            return chr_id, socket, card
    pytest.skip(f"no board of the account holds a card in {socket}")


# --------------------------------------------------------------------------- the engine
TEAM_PIN = ("chr-00031", "S-004")  # a team board's socket (card-00031-5-uniq-0105-00)
BENCH_PIN = ("chr-00028", "S-004")  # a board off the team


@pytest.fixture(scope="module")
def account():
    import leaf_inputs
    import materials_plan
    import ondemand

    from hbuilder.solver import parallel_refine as pr

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions({"boards": "plan"}), "EXPERT")
        state = materials_plan._read("board_state.json")
        charts = tuple(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"))
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    chart = next(c for c in charts if c.music_id == built["ctx"].charts[0].music_id)
    leaf = dataclasses.replace(built["ctx"], charts=(chart,), refine_activation=False)
    pins: dict = {}
    for chr_id, socket in (TEAM_PIN, BENCH_PIN):
        card = ((state.get(chr_id) or {}).get("slots") or {}).get(socket)
        if not card:
            pytest.skip(f"the account holds no card in {chr_id} {socket}")
        pins.setdefault(chr_id, {})[socket] = card
    if any(c not in {x.id for x in leaf.cards} for c in (LEADER, *MEMBERS)):
        pytest.skip("the account lacks the test team's card")
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    team_state = {c: {"nodes": list(state[c]["nodes"]), "slots": {}} for c in team_chrs if c in state}
    bench = materials_plan.bench_of({c: v for c, v in state.items() if c not in team_chrs})
    with pr.RefinePool(leaf, workers=1) as pool:
        from hbuilder.domain.team import Team

        side = (pool._by_id, pool._tree_for, pool._budget_for)
        team = Team(leader=pool._by_id[LEADER], members=tuple(pool._by_id[m] for m in MEMBERS))
        yield dataclasses.make_dataclass(
            "Account", ["leaf", "chart", "pins", "team", "team_state", "bench", "side", "state"]
        )(leaf, chart, pins, team, team_state, bench, side, state)


def _deal(sockets) -> dict:
    return {(p.chr, p.socket): p.card for p in sockets}


def _held_once(deal: dict, pins: dict) -> None:
    for chr_id, held in pins.items():
        for socket, card in held.items():
            assert deal.get((chr_id, socket)) == card, (chr_id, socket)
            assert [k for k, v in deal.items() if v == card] == [(chr_id, socket)], card


def test_the_leafs_deal_keeps_each_pinned_card_in_its_socket_team_and_bench(account):
    import connect_exact
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    a = account
    by_id, tree_for, budget_for = a.side
    ids = (LEADER, MEMBERS, None)
    free_ctx = pr.plan_context(a.leaf, a.team_state, a.bench)
    free = _deal(pr.develop_team(free_ctx, a.team, *a.side[1:], a.chart).sockets)
    # without the pins the deal moves them: the test team's member's S-004 card goes elsewhere
    assert any(free.get((c, s)) != card for c, held in a.pins.items() for s, card in held.items())
    pinned_leaf = materials_plan.pinned_leaf(a.leaf, {"sockets": a.pins})
    assert materials_plan.pinned_leaf(a.leaf, {"sockets": a.pins}) is pinned_leaf
    ctx = pr.plan_context(pinned_leaf, a.team_state, a.bench)
    developed = pr.develop_team(ctx, a.team, *a.side[1:], a.chart)
    deal = _deal(developed.sockets)
    _held_once(deal, a.pins)
    value = pr.evaluate(ctx, by_id, tree_for, budget_for, ids, plan_cache=None)
    # the deal stated scores as the pinned leaf scored it: the pinned cards' multipliers are the ones applied
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    state, bench = connect_exact.stated(
        a.leaf, {c: dict(v) for c, v in a.team_state.items()}, a.bench, deal, team_chrs
    )
    stated = pr.evaluate(
        pr.plan_context(a.leaf, state, bench), by_id, tree_for, budget_for, ids, plan_cache=None
    )
    assert stated == value


def test_with_pins_the_compiled_paths_give_the_pythons_answer(account):
    import os

    import materials_plan
    from hbweb import router

    from hbuilder.domain import board_plan as bp
    from hbuilder.solver import parallel_refine as pr

    a = account
    by_id = a.side[0]
    leaf = dataclasses.replace(a.leaf, joint_connect=True)
    pinned = materials_plan.pinned_leaf(leaf, {"sockets": a.pins})
    seams = ("CONNECT_KERNEL", "BOARD_KERNEL", "JOINT_KERNEL", "JOINT_MATCHING")
    envs = (bp.CONNECT_KERNEL_ENV, bp.BOARD_KERNEL_ENV, bp.JOINT_KERNEL_ENV, bp.JOINT_MATCHING_ENV)
    saved = ({s: getattr(bp, s) for s in seams}, {e: os.environ.get(e) for e in envs})
    router._enable_kernels()
    if bp._connect_kernel() is None or bp._joint_kernel() is None:
        pytest.skip("the compiled Connect kernels are not built here")
    caches = {name: pr.new_plan_cache(ctx, by_id) for name, ctx in (("free", leaf), ("pinned", pinned))}

    def both():
        out = {}
        for name, ctx in (("free", leaf), ("pinned", pinned)):
            d = pr.develop_team(ctx, a.team, *a.side[1:], a.chart, plan_cache=caches[name])
            out[name] = (d.optimised_us, sorted(_deal(d.sockets).items()))
        return out

    try:
        compiled = both()
        for s in seams:
            setattr(bp, s, None)
        for e in envs:
            os.environ.pop(e, None)
        bp._ENV_KERNELS.clear()
        python = both()
    finally:
        for s, v in saved[0].items():
            setattr(bp, s, v)
        for e, v in saved[1].items():
            if v is not None:
                os.environ[e] = v
        bp._ENV_KERNELS.clear()
    assert compiled == python
    _held_once(dict(compiled["pinned"][1]), a.pins)
    assert compiled["free"][1] != compiled["pinned"][1]


@pytest.mark.parametrize("pinned", [False, True])
def test_the_joint_deal_names_every_open_pin_once_and_scores_as_it_is_stated(
    pinned_case, monkeypatch, pinned
):
    """The joint deal (the team's and the bench's cards in one matching): every pinned socket the
    boards open holds its card, once -- a pin that lifts nothing too (every bench card of the
    account pinned, most of them on boards no green of theirs reaches) -- and the deal it
    delivers, stated card by card on the boards it was dealt on, scores what the leaf scored.
    Without pins the same re-score."""
    import connect_exact
    import materials_plan

    from hbuilder.domain import board_plan as bp
    from hbuilder.solver import parallel_refine as pr

    r = pinned_case
    by_id, tree_for, budget_for = r.side
    ids = (LEADER, MEMBERS, None)
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    every = getattr(r.leaf.connect_cards, "free", r.leaf.connect_cards)
    chart = next((c for c in r.charts if c.music_id == "m0384"), r.charts[0])
    pins: dict = {}
    if pinned:
        pins = {c: dict(v) for c, v in r.pins.items()}
        for c, v in sorted(r.state.items()):
            for s, card in sorted((v.get("slots") or {}).items()):
                if c not in team_chrs and card in every and s in (v.get("nodes") or ()):
                    pins.setdefault(c, {})[s] = card
        assert sum(len(v) for v in pins.values()) > 10
    free = dataclasses.replace(r.leaf, connect_cards=every, charts=(chart,))
    leaf = materials_plan.pinned_leaf(dataclasses.replace(free, joint_connect=True), {"sockets": pins})
    joints: list = []
    joint = bp._board_model_joint
    monkeypatch.setattr(bp, "_board_model_joint", lambda *x, **kw: joints.append(1) or joint(*x, **kw))

    def run():
        developed = pr.develop_team(
            leaf, r.team, *r.side[1:], chart, plan_cache=pr.new_plan_cache(leaf, by_id)
        )
        deal = _deal(developed.sockets)
        value = pr.evaluate(leaf, by_id, tree_for, budget_for, ids, plan_cache=pr.new_plan_cache(leaf, by_id))
        nodes = {
            "chr-" + card.id.split("-")[1]: {"nodes": sorted(developed.plan.per_character[card.id].selected)}
            for card in (r.team.leader, *r.team.members)
        }
        state, bench = connect_exact.stated(free, nodes, free.bench_characters, deal, team_chrs)
        stated = pr.evaluate(
            pr.plan_context(free, state, bench), by_id, tree_for, budget_for, ids, plan_cache=None
        )
        return sorted(deal.items()), value, stated

    # the compiled joint and the Python one, each checked on its own
    arms = _compiled_and_python(run) or (run(),)
    assert joints, "the joint deal did not run"
    for deal, value, stated in arms:
        _held_once(dict(deal), pins)
        assert stated == value
    assert arms[0] == arms[-1]


def _compiled_and_python(run):
    """`(run() with every compiled Connect path, run() with none)`; None when they are not built."""
    import os

    from hbweb import router

    from hbuilder.domain import board_plan as bp

    seams = ("CONNECT_KERNEL", "BOARD_KERNEL", "JOINT_KERNEL", "JOINT_MATCHING")
    envs = (bp.CONNECT_KERNEL_ENV, bp.BOARD_KERNEL_ENV, bp.JOINT_KERNEL_ENV, bp.JOINT_MATCHING_ENV)
    saved = ({s: getattr(bp, s) for s in seams}, {e: os.environ.get(e) for e in envs})
    router._enable_kernels()
    if bp._board_kernel() is None:
        return None
    try:
        compiled = run()
        for s in seams:
            setattr(bp, s, None)
        for e in envs:
            os.environ.pop(e, None)
        bp._ENV_KERNELS.clear()
        python = run()
    finally:
        for s, v in saved[0].items():
            setattr(bp, s, v)
        for e, v in saved[1].items():
            if v is not None:
                os.environ[e] = v
        bp._ENV_KERNELS.clear()
    return compiled, python


@pytest.mark.parametrize("joint", [False, True])
@pytest.mark.parametrize("seed", range(12))
def test_with_random_pins_the_compiled_leaf_gives_the_pythons_answer_bit_for_bit(
    pinned_case, seed, joint, monkeypatch
):
    """The compiled leaf solves the reduced problem itself (the pinned sockets out of the
    matching, the pinned cards out of the pool, their lift out of the cap's room): random pin
    sets, mostly on the team's boards and always one whose card covers Song nodes (lifting the
    song its holomem sings), on the pinned case's charts, by the Expected and the Max, half of them
    under a cap low enough to bind, give the plain path's model -- the figures, the deal and the
    screen's value -- to the bit. `joint`: the team's and the bench's cards in one matching, on
    the song's pinned bench."""
    import random

    import materials_plan

    from hbuilder.domain import board_plan as bp
    from hbuilder.solver import parallel_refine as pr

    r = pinned_case
    by_id = r.side[0]
    rng = random.Random(seed)
    every = getattr(r.leaf.connect_cards, "free", r.leaf.connect_cards)
    held = sorted(
        (c, s, card)
        for c, v in r.state.items()
        for s, card in (v.get("slots") or {}).items()
        if card in every and s in (v.get("nodes") or ())
    )
    chart = r.charts[seed // 2 % len(r.charts)]
    singers = set(getattr(chart, "singers", ()) or ())
    team = [h for h in held if h[0] in TEAM_CHRS and h[:2] != TEAM_PIN]
    bench = [h for h in held if h[0] not in TEAM_CHRS and h[0] not in singers]
    # the singers' off-team boards, whose yellows the song pays: pinned on each, with others
    picked = [h for h in held if h[:2] == TEAM_PIN or (h[0] in singers and h[0] not in TEAM_CHRS)]
    picked += rng.sample(team, rng.randint(0, len(team))) + rng.sample(
        bench, rng.randint(0, min(8, len(bench)))
    )
    pins: dict = {}
    for c, s, card in picked:
        pins.setdefault(c, {})[s] = card
    # each chart under its cap and under a cap that binds (`chart` above)
    base = dataclasses.replace(r.leaf, connect_cards=every, charts=(chart,), joint_connect=joint)
    leaf = pr.objective_leaf(
        materials_plan.pinned_leaf(base, {"sockets": pins}), "max" if seed % 3 == 1 else "expected"
    )
    assert bp.pinned_sockets(leaf.connect_cards) == pins
    if seed % 2:
        monkeypatch.setattr(bp, "SONG_ALL_CAP_PERMIL", 20)
    ids = (LEADER, MEMBERS, None)
    used: list = []
    lifts: list = []
    kernel, pin_sockets, joint_kernel = bp._board_model_by_kernel, bp._pin_sockets, bp._joint_kernel

    def by_kernel(*args, **kw):
        got = kernel(*args, **kw)
        used.append(bool(kw.get("pinned")) and got is not None)
        return got

    def by_joint_kernel():
        compiled = joint_kernel()
        if compiled is None:
            return None

        def run(*args, **kw):
            got = compiled(*args, **kw)
            used.append(got is not None)
            return got

        return run

    def lifted(*args, **kw):
        got = pin_sockets(*args, **kw)
        lifts.append(got[3])
        return got

    monkeypatch.setattr(bp, "_board_model_by_kernel", by_kernel)
    monkeypatch.setattr(bp, "_joint_kernel", by_joint_kernel)
    benches: list = []
    joint_bench = bp.joint_bench
    monkeypatch.setattr(
        bp, "joint_bench", lambda *a, **kw: benches.append(joint_bench(*a, **kw)) or benches[-1]
    )
    monkeypatch.setattr(bp, "_pin_sockets", lifted)

    def run():
        d = pr.develop_team(leaf, r.team, *r.side[1:], chart, plan_cache=pr.new_plan_cache(leaf, by_id))
        screen = pr.evaluate(leaf, by_id, *r.side[1:], ids, plan_cache=pr.new_plan_cache(leaf, by_id))
        return d.optimised_us, sorted(_deal(d.sockets).items()), screen

    got = _compiled_and_python(run)
    if got is None:
        pytest.skip("the compiled Connect kernels are not built here")
    compiled, python = got
    assert any(used), "the compiled leaf never took the pins"
    kept = {card for sockets in pins.values() for card in sockets.values()}
    assert bool(benches) == joint
    for jb in benches:
        # the song's pinned bench: no row at a pinned socket, no pinned card in a group
        assert not {(c, s) for c, sockets in pins.items() for s in sockets} & set(jb.rows)
        assert not any(kept & set(g[2]) for g in jb.groups)
    if chart.music_id == "m0384":  # TEAM_PIN's holomem sings it
        assert any(lifts), "no pinned card lifted a Song node"
    assert compiled == python
    # a pinned card is in its own socket or, where the plan leaves that socket shut, nowhere
    where = {card: (c, s) for c, sockets in pins.items() for s, card in sockets.items()}
    assert all(where.get(card, key) == key for key, card in compiled[1])


def test_the_common_deal_holds_the_pins_out_of_its_rows_and_puts_them_in_every_deal(account):
    import materials_plan

    from hbuilder.domain.common_deal import solve
    from hbuilder.solver import common_board as cb

    a = account
    nodes = {c: frozenset(v["nodes"]) for c, v in a.team_state.items()}
    shares = cb.chart_shares(a.leaf.charts)
    leaf = dataclasses.replace(a.leaf, bench_characters=a.bench)
    free = cb.deal_problem_for(leaf, a.team, nodes, shares)
    problem = cb.deal_problem_for(
        materials_plan.pinned_leaf(leaf, {"sockets": a.pins}), a.team, nodes, shares
    )
    keys = {(c, s) for c, held in a.pins.items() for s in held}
    cards = {card for held in a.pins.values() for card in held.values()}
    assert keys <= set(free.rows) and not keys & set(problem.rows)
    assert set(problem.rows) == set(free.rows) - keys
    assert not any(cards & set(g[2]) for g in problem.groups)
    assert problem.pinned == {(c, s): card for c, held in a.pins.items() for s, card in held.items()}
    # the pinned team card covers Song nodes: their lift is paid like a bought yellow
    assert sum(problem.base.values()) >= sum(free.base.values())
    _held_once(solve(problem).deal, a.pins)


def test_the_exact_deal_moves_every_card_but_the_pinned_ones(account):
    import connect_exact
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    a = account
    ctx = pr.plan_context(materials_plan.pinned_leaf(a.leaf, {"sockets": a.pins}), a.team_state, a.bench)
    whole = {c: {"nodes": list(v["nodes"])} for c, v in a.state.items()}
    info: dict = {}
    got = connect_exact.deal(ctx, a.team, a.chart, *a.side[1:], whole, a.state, info)
    if got is None:
        pytest.skip("the board score batch is not built here")
    _held_once(got, a.pins)


def test_a_plan_within_the_materials_serves_the_pinned_cards_and_keeps_their_sockets(account):
    import materials_plan
    import ondemand

    a = account
    targets = [{"chr": c, "socket": s, "mode": "keep"} for c, held in a.pins.items() for s in held]
    asked = ondemand.parse_assumptions({**PLAN, "targets": targets})
    opts = materials_plan.judged_opts(asked.plan_opts("expected"), asked, "EXPERT", a.leaf)
    index, value, team_state, why, _held = materials_plan.plan_and_score(
        (0, LEADER, MEMBERS, a.chart.music_id, None, opts), (a.leaf, *a.side, None)
    )
    assert why is None and value is not None
    plan = materials_plan.held_plan(LEADER, MEMBERS, a.chart.music_id, opts)
    whole = plan[1][2]
    for chr_id, held in a.pins.items():
        for socket, card in held.items():
            assert socket in whole[chr_id]["nodes"]
            assert whole[chr_id]["slots"].get(socket) == card
            assert [
                (c, s) for c, v in whole.items() for s, x in (v.get("slots") or {}).items() if x == card
            ] == [(chr_id, socket)]
    assert team_state[TEAM_PIN[0]]["slots"][TEAM_PIN[1]] == a.pins[TEAM_PIN[0]][TEAM_PIN[1]]


def test_the_native_deal_search_gives_the_pythons_answer_with_pins(account, monkeypatch):
    import connect_exact
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    a = account
    # "check": the trial handle's search and the batch's, compared deal for deal and count for count
    monkeypatch.setattr(connect_exact, "TRIAL", "check")
    ctx = pr.plan_context(materials_plan.pinned_leaf(a.leaf, {"sockets": a.pins}), a.team_state, a.bench)
    whole = {c: {"nodes": list(v["nodes"])} for c, v in a.state.items()}
    got = connect_exact.deal(ctx, a.team, a.chart, *a.side[1:], whole, a.state, {})
    if got is None:
        pytest.skip("the board score batch is not built here")
    _held_once(got, a.pins)


def test_a_pin_the_free_deal_already_keeps_gives_the_free_model(account):
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    a = account
    free_ctx = pr.plan_context(a.leaf, a.team_state, a.bench)
    free = pr.develop_team(free_ctx, a.team, *a.side[1:], a.chart)
    deal = _deal(free.sockets)
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    held: dict = {}
    for (chr_id, socket), card in sorted(deal.items()):
        if chr_id in team_chrs and socket != "S-001" and not held:
            held.setdefault(chr_id, {})[socket] = card
    bench = [(c, s, card) for (c, s), card in sorted(deal.items()) if c not in team_chrs]
    trivial = {**held, **({bench[0][0]: {bench[0][1]: bench[0][2]}} if bench else {})}
    assert trivial
    pinned = pr.develop_team(
        pr.plan_context(materials_plan.pinned_leaf(a.leaf, {"sockets": trivial}), a.team_state, a.bench),
        a.team,
        *a.side[1:],
        a.chart,
    )
    assert pinned.optimised_us == free.optimised_us
    assert _deal(pinned.sockets) == deal


# --------------------------------------------------------------------------- the pinned cases
PINNED_CHARTS = ("m0384/EXPERT", "m0334/EXPERT", "m0365/HARD", "m0095/EXPERT")
TEAM_CHRS = frozenset("chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS))


def _flat(state: dict, bench: dict | None = None) -> dict:
    out = {(c, s): x for c, v in state.items() for s, x in (v.get("slots") or {}).items() if x}
    out.update({(c, s): x for c, v in (bench or {}).items() for s, x in v.items() if x})
    return out


def _keep(*sockets) -> list[dict]:
    return [{"chr": c, "socket": s, "mode": "keep"} for c, s in sockets]


@pytest.fixture(scope="module")
def pinned_case():
    import types

    import leaf_inputs
    import materials_plan
    import ondemand

    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    try:
        state = materials_plan._read("board_state.json")
        asked = ondemand.parse_assumptions({**PLAN, "targets": _keep(TEAM_PIN, BENCH_PIN)})
        built = ondemand.build_inputs(asked, "EXPERT")
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
        charts = tuple(library.charts[k] for k in PINNED_CHARTS)
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    pins = asked.pinned()
    if set(pins) != {TEAM_PIN[0], BENCH_PIN[0]}:
        pytest.skip("the account holds no card in the pinned sockets")
    if any(c not in {x.id for x in built["ctx"].cards} for c in (LEADER, *MEMBERS)):
        pytest.skip("the account lacks the test team's card")
    leaf = dataclasses.replace(built["ctx"], charts=charts, refine_activation=False)
    with pr.RefinePool(leaf, workers=1) as pool:
        side = (pool._by_id, pool._tree_for, pool._budget_for)
        team = Team(leader=pool._by_id[LEADER], members=tuple(pool._by_id[m] for m in MEMBERS))
        yield types.SimpleNamespace(
            asked=asked,
            built=built,
            leaf=leaf,
            charts=charts,
            side=side,
            team=team,
            pins=pins,
            state=state,
            local=(leaf, *side, None),
        )


def test_a_highlight_setup_with_pins_is_planned_and_keeps_them(pinned_case):
    """In general and Highlight give the account's cards back around the pinned ones."""
    import materials_plan
    import pool_board

    r = pinned_case
    keys = [f"{c.music_id}/{c.difficulty}" for c in r.charts[:2]]
    opts = materials_plan.judged_opts(
        materials_plan.first_opts(r.asked.plan_opts("expected")),
        r.asked,
        "highlight",
        r.leaf,
        charts=keys,
        common_order=True,
    )
    _index, _settled, board, error = pool_board.plan_pool(
        (0, LEADER, MEMBERS, opts, (0, 1), (), True, "expected"), r.local
    )
    assert error is None and board is not None
    _held_once(_flat(board["team"], board["bench_slots"]), r.pins)


def test_a_pinned_socket_stays_in_the_plan_whatever_other_targets_ask(pinned_case):
    """A pinned socket is a constraint of the planner: no sum of Buy targets refunds it."""
    import materials_plan
    import ondemand

    from hbuilder.domain import board_plan as bp
    from hbuilder.solver import parallel_refine as pr

    r = pinned_case
    chr_id, socket = BENCH_PIN
    card = r.pins[chr_id][socket]
    model = r.leaf.skilltree["models"][bp.model_for_character(r.leaf.skilltree, chr_id)]
    reds = sorted(n for n in model if n.startswith("R-") and n not in r.state[chr_id]["nodes"])[:48]
    asked = ondemand.parse_assumptions(
        {
            **PLAN,
            "targets": [*_keep(BENCH_PIN), *({"chr": chr_id, "node": n, "mode": "buy"} for n in reds)],
        }
    )
    for objective in ("max", "expected"):
        first = materials_plan.plan_for(
            LEADER, MEMBERS, "m0384", materials_plan.first_opts(asked.plan_opts(objective))
        )
        assert first is not None and socket in first[2][chr_id]["nodes"], objective
    for objective in ("max", "expected"):
        opts = materials_plan.judged_opts(asked.plan_opts(objective), asked, "EXPERT", r.leaf)
        _index, _score, _state, why, held = materials_plan.plan_and_score(
            (0, LEADER, MEMBERS, "m0384", (0,), opts), r.local
        )
        assert why is None and held and held[1], objective
        team_state, bench, whole = held[1]
        assert socket in whole[chr_id]["nodes"], objective
        deal = _flat(whole)
        if not deal:
            # no deal beat the leaf's own: the one served is the leaf's on the plan
            leaf = materials_plan.objective_leaf(r.leaf, opts)
            ctx = dataclasses.replace(leaf, board_state=team_state, bench_characters=bench, socket_bench=True)
            deal = _deal(pr.develop_team(ctx, r.team, *r.side[1:], r.charts[0]).sockets)
        _held_once(deal, {chr_id: {socket: card}})


MOVED_PIN = ("chr-00031", "S-001")  # a team root whose card the free improvement moves on m0384


def test_a_pin_the_free_improvement_moves_is_held_and_loses_nothing_to_the_reference(
    pinned_case, monkeypatch
):
    """Where the exact improvement (`exact_exchange.Improver`) moves a pinned card, the plan is
    improved again with the card held: the plan keeps it, and ends no lower than the plan made
    without the improvement."""
    import exact_exchange
    import materials_plan
    import ondemand

    r = pinned_case
    card = ((r.state.get(MOVED_PIN[0]) or {}).get("slots") or {}).get(MOVED_PIN[1])
    if not card:
        pytest.skip("the account holds no card in that socket")
    asked = ondemand.parse_assumptions({**PLAN, "targets": _keep(MOVED_PIN)})
    opts = materials_plan.judged_opts(asked.plan_opts("expected"), asked, "EXPERT", r.leaf)
    item = (0, LEADER, MEMBERS, "m0384", (0,), opts)
    held: list = []
    hold = exact_exchange.ExactBoards.hold
    monkeypatch.setattr(exact_exchange.ExactBoards, "hold", lambda self: (held.append(1), hold(self))[1])
    # each call plans anew: a plan held for the same request would answer the second one
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    _i, score, _state, why, got = materials_plan.plan_and_score(item, r.local)
    assert why is None and got and got[1] and held
    _held_once(_flat(got[1][2]), {MOVED_PIN[0]: {MOVED_PIN[1]: card}})
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setattr(materials_plan, "_improver", lambda *_a, **_k: None)
    _i, reference, _state, why, again = materials_plan.plan_and_score(item, r.local)
    assert why is None and again and again[1] is not got[1]
    _held_once(_flat(again[1][2]), {MOVED_PIN[0]: {MOVED_PIN[1]: card}})
    assert score >= reference


def test_every_song_deals_each_song_with_the_pins_in_the_list_and_the_detail(pinned_case):
    import materials_plan
    import song_table

    from hbuilder.solver import common_board as cb

    r = pinned_case
    nodes = {c: frozenset(v["nodes"]) for c, v in r.state.items() if c in TEAM_CHRS}
    bench_nodes = {c: frozenset(v["nodes"]) for c, v in r.state.items() if c not in TEAM_CHRS}
    pinned = materials_plan.pinned_leaf(r.leaf, r.asked.plan_opts("expected"))
    got = cb.solve_deal(pinned, r.team, cb.Purchase(nodes), cb.chart_shares(r.charts))
    board = cb.CommonBoard.of(nodes, got.deal)
    data = cb.payload(board, bench_nodes=bench_nodes)
    figures = cb.judge(r.leaf, *r.side, (LEADER, MEMBERS), board, "expected", both=True)
    _index, listed, error = song_table.songs_task(
        (0, LEADER, MEMBERS, data, "expected", False, figures, None, r.pins), r.local
    )
    assert error is None
    for i, chart in enumerate(r.charts):
        mine, _moved = song_table.song_board(r.built, chart, LEADER, MEMBERS, "expected", data, r.asked)
        _held_once(_flat(mine["team"], mine["bench_slots"]), r.pins)
        (legal,) = cb.song_setups(
            pinned, *r.side, r.team, board, "expected", None, nodes_too=False, boards=True, chart_indices=[i]
        )
        assert (listed or {}).get(i) == (legal.figures if legal is not None else None), chart.music_id


def test_an_off_team_board_with_nothing_scorable_keeps_its_pinned_card(pinned_case):
    import connect_exact
    import materials_plan

    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    r = pinned_case
    target = ("chr-00011", "S-001")
    card = ((r.state.get(target[0]) or {}).get("slots") or {}).get(target[1])
    if not card or target[0] in TEAM_CHRS:
        pytest.skip("the account holds no card on that off-team root")
    pins = {target[0]: {target[1]: card}}
    # the re-plan takes every node off that board but its root: it lifts nothing for the team
    whole = {c: {"nodes": ["S-001"] if c == target[0] else v["nodes"]} for c, v in r.state.items()}
    bench = materials_plan.bench_from_plan(whole, set(TEAM_CHRS))
    ctx = pr.plan_context(
        materials_plan.pinned_leaf(r.leaf, {"sockets": pins}),
        {c: v for c, v in whole.items() if c in TEAM_CHRS},
        bench,
    )
    developed = pr.develop_team(ctx, r.team, *r.side[1:], r.charts[0])
    _held_once(_deal(developed.sockets), pins)
    found = connect_exact.deal(ctx, r.team, r.charts[0], *r.side[1:], whole, r.state)
    if found is not None:
        _held_once(found, pins)
    nodes = {c: frozenset(v["nodes"]) for c, v in whole.items() if c in TEAM_CHRS}
    opened = {c: frozenset(v["nodes"]) for c, v in whole.items()}
    common = cb.solve_deal(ctx, r.team, cb.Purchase(nodes, bench, opened), cb.chart_shares(r.charts))
    _held_once(common.deal, pins)


def test_the_reference_path_keeps_the_pins_in_the_detail_and_in_challenge(pinned_case, monkeypatch):
    """With the exact deal off (`HB_CONNECT_EXACT=0`) the plan states no cards: the row's detail and a
    Challenge Live row deal them on the pinned leaf."""
    import connect_exact
    import materials_plan
    import ondemand
    import row_detail
    import tower_mode
    import tower_teams

    from hbuilder.domain import live_tower

    r = pinned_case
    monkeypatch.setattr(connect_exact, "ENABLED", False)
    asked = ondemand.parse_assumptions({**PLAN, "targets": _keep(TEAM_PIN)})
    team_pin = {TEAM_PIN[0]: r.pins[TEAM_PIN[0]]}
    detail = row_detail.two_stage_detail(
        "account", "m0334", "EXPERT", LEADER, MEMBERS, assumptions=asked, as_is=False, objective="expected"
    )
    _held_once(_flat(detail["board_state"], detail.get("bench_slots")), team_pin)
    stage = live_tower.Stage("test", 80, (r.charts[0].music_id,), 2440000)
    opts = materials_plan.judged_opts(r.asked.plan_opts("expected"), r.asked, "EXPERT", r.leaf)
    # the pins come from the plan options, whatever the caller's Ask says
    ask = tower_mode.Ask(stage, (stage.clear_score,), tower_mode.COARSE, 1.1, True, True)
    _i, plan, paid, _current, error = tower_teams.purchase(
        (0, LEADER, MEMBERS, "m0384/EXPERT", 0, opts, "expected", ask, None, False), r.local
    )
    assert error is None and plan and paid
    row = paid["expected"]
    _held_once(_flat(row["board_state"], row["bench_slots"]), r.pins)
    _cost, settled = tower_mode.plan_spending(plan[2], row, r.leaf, r.asked)
    _held_once(_flat(settled), r.pins)


def test_a_socket_target_on_an_empty_socket_changes_nothing():
    import ondemand

    state = _account_boards()
    empty = next(
        (
            (c, s)
            for c, v in sorted(state.items())
            for s in ("S-002", "S-003", "S-004")
            if s in (v.get("nodes") or ()) and not (v.get("slots") or {}).get(s)
        ),
        None,
    )
    if empty is None:
        pytest.skip("every bought socket of the account holds a card")
    for base in (PLAN, {**PLAN, "infinite": True}):
        free = ondemand.parse_assumptions(base)
        asked = ondemand.parse_assumptions({**base, "targets": _keep(empty)})
        assert asked.pinned() == {}
        assert asked.key() == free.key()
        assert asked.replan == free.replan
        assert (asked.notes(), asked.describe()) == (free.notes(), free.describe())
        for objective in ("expected", "max"):
            assert asked.plan_opts(objective) == free.plan_opts(objective)


def test_a_pin_the_free_search_already_keeps_changes_neither_the_song_nor_rating_one():
    """A trivial pin: the free answer already holds it, so the pinned one is the same."""
    import ondemand
    import rating_mode
    from hbweb import rating, router

    router._enable_kernels()
    state = _account_boards()
    socket = ("chr-00019", "S-001")
    card = ((state.get(socket[0]) or {}).get("slots") or {}).get(socket[1])
    if not card:
        pytest.skip("the account holds no card in the pinned socket")
    filters = ondemand.Filters(leader_card=LEADER, require=MEMBERS)
    song: dict = {}
    for name, targets in (("free", []), ("pinned", _keep(socket))):
        a = ondemand.parse_assumptions({"boards": "plan", "infinite": False, "targets": targets})
        try:
            engine = ondemand.Engine("account", "EXPERT", workers=1, assumptions=a)
        except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
            pytest.skip(f"the account inputs are not available here: {exc!r}")
        try:
            answer = engine.search("m0384", filters, assumptions=a, top=1, need=1, objective="expected")
            row = (answer.get("ranking") or answer["rows"])[0]
            planned = engine.served_plan(engine.index["m0384"], row["leader"], row["members"], a, "expected")
            song[name] = (row["best"], row["song_max"], _flat(planned[2]).get(socket))
        finally:
            engine.close()
    assert song["free"] == song["pinned"] and song["free"][2] == card

    one: dict = {}
    for name, targets in (("free", []), ("pinned", _keep(socket))):
        opts = rating.parse_run(
            {
                "holomem": "chr-00002",
                "mode": "one",
                "one_board": True,
                "owned_only": True,
                "max_level": 30,
                "song_count": 2,
                "teams": 1,
                "objective": "expected",
                "basis": "account",
                "leader_card": LEADER,
                "require": list(MEMBERS),
                "assumptions": {"boards": "plan", "targets": targets},
                "chart_check": True,
            }
        )
        engines: list = []

        def engine_for(*key, opts=opts, engines=engines):
            difficulty = rating_mode.ENGINE_DIFFICULTY if len(key) == 2 else key[0]
            extra = {"chart_keys": key[0], "board_cast": key[1]} if len(key) == 2 else {}
            e = ondemand.Engine(
                "account", difficulty, workers=1, assumptions=opts["assumptions"], play=opts["play"], **extra
            )
            engines.append(e)
            return e

        try:
            row = rating_mode.run_one_team(opts, engine_for=engine_for, emit=lambda _: None)["rows"][0]
        finally:
            for e in engines:
                e.close()
        one[name] = (row["best"], row["song_max"], row["rating"])
    assert one["free"] == one["pinned"]


def test_a_challenge_row_without_socket_targets_publishes_no_sockets():
    import ondemand
    from test_tower_mode import CHART, _got, _run, _search_row

    run = _run()
    run.add(
        _search_row("L", "a", "b"),
        CHART,
        "expected",
        _got("ab"),
        ondemand.parse_assumptions({"boards": "as_is"}),
    )
    assert "sockets" not in run.payload()["ranking"][0]["assumptions"]


# --------------------------------------------------------------------------- a reduced deal
def test_a_reduced_search_holds_the_pinned_cards_in_every_deal_it_scores_and_in_its_answer():
    """Two cards of one reach: the stronger is pinned on a bench root, the weaker may go to the
    team's socket. The search of what is left scores every deal with the pinned card in place,
    the exact finish of a small problem too, and answers with it."""
    import types

    import connect_exact

    fixed, active = ("chr-00002", "S-001"), ("chr-00001", "S-001")
    held = {fixed: "fixed"}
    scored: list = []

    def score(deal):
        scored.append(dict(deal))
        assert deal.get(fixed) == "fixed", deal
        return {"free": 1}.get(deal.get(active), 0) + 2

    team = types.SimpleNamespace(leader=types.SimpleNamespace(id="card-00001-5-uniq-0000-00"), members=())
    got = connect_exact._search(
        score,
        team,
        {"chr-00001": "A", "chr-00002": "B"},
        {"free": (((0, 1),), 100)},
        [("A", "S-001")],
        dict(held),
        None,
        {},
        lambda: len(scored),
        held=held,
    )
    assert got == {active: "free", fixed: "fixed"}
    assert len(scored) > 2


RATING_CHARTS = ("m0023/EXPERT", "m0073/EXPERT", "m0073/HARD")


def _rating_leaf(r):
    import leaf_inputs

    library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
    return dataclasses.replace(r.leaf, charts=tuple(library.charts[k] for k in RATING_CHARTS))


def _setup_of(got, data) -> dict:
    board = got[-1] if got else data
    return _flat(board["team"], board.get("bench_slots"))


def _walks(monkeypatch) -> list:
    """The card pool of each walk `connect_exact.setup_deal` makes."""
    import connect_exact

    walks: list = []
    walk = connect_exact._walk
    monkeypatch.setattr(connect_exact, "_walk", lambda *a: (walks.append(frozenset(a[2])), walk(*a))[1])
    return walks


def test_a_bench_pin_the_rating_deal_moves_with_two_cards_stays_in_its_socket(pinned_case, monkeypatch):
    """Two Connect cards of the account: the bench root's card is pinned, where the deal without
    the pin moves it to the team; the Rating deal walks once, without it, and keeps it where it
    is."""
    import connect_exact
    import materials_plan

    r = pinned_case
    pin = ("chr-00011", "S-001")
    card = ((r.state.get(pin[0]) or {}).get("slots") or {}).get(pin[1])
    if not card or pin[0] in TEAM_CHRS:
        pytest.skip("the account holds no card on that off-team root")
    ctx = _rating_leaf(r)
    every = getattr(ctx.connect_cards, "free", ctx.connect_cards)
    pins = {pin[0]: {pin[1]: card}}
    for owner in ("chr-00031", "chr-00019", "chr-00002"):
        other = r.state[owner]["slots"]["S-001"]
        slim = dataclasses.replace(
            ctx,
            connect_cards={card: every[card], other: every[other]},
            bench_sockets={pin[0]: {pin[1]: card}},
            bench_characters={},
        )
        data = {
            "team": {c: {"nodes": list(r.state[c]["nodes"]), "slots": {}} for c in sorted(TEAM_CHRS)},
            "bench_slots": {pin[0]: {pin[1]: card}},
            "bench_nodes": {pin[0]: ["S-001"]},
        }
        walks = _walks(monkeypatch)
        got = connect_exact.setup_deal(
            materials_plan.pinned_leaf(slim, {"sockets": pins}),
            *r.side,
            LEADER,
            list(MEMBERS),
            data,
            {},
            False,
            r.state,
        )
        assert walks == [frozenset({other})], walks
        _held_once(_setup_of(got, data), pins)


def _roots_but(r, ctx, donor: str) -> tuple[dict, dict]:
    """`(pins, setup)`: every root card of the account pinned but `donor`'s, whose root is left
    empty; each team board holds its root and the owned nodes next to it that its card does
    not cover (`donor`'s all of them)."""
    from hbuilder.domain import board_plan as bp

    every = getattr(ctx.connect_cards, "free", ctx.connect_cards)
    pins = {
        c: {"S-001": v["slots"]["S-001"]}
        for c, v in r.state.items()
        if c != donor and (v.get("slots") or {}).get("S-001") in every
    }
    team: dict = {}
    for c in sorted(TEAM_CHRS):
        model = ctx.skilltree["models"][bp.model_for_character(ctx.skilltree, c)]
        x, y = model["S-001"][:2]
        offsets = every[r.state[c]["slots"]["S-001"]][0]
        nodes = ["S-001"]
        for n in r.state[c]["nodes"]:
            if n in model and not n.startswith("S-"):
                dx, dy = model[n][0] - x, model[n][1] - y
                if abs(dx) + abs(dy) == 1 and (c == donor or (dx, dy) not in offsets):
                    nodes.append(n)
        team[c] = {"nodes": nodes, "slots": dict(pins.get(c, {}))}
    setup = {
        "team": team,
        "bench_slots": {c: dict(s) for c, s in pins.items() if c not in TEAM_CHRS},
        "bench_nodes": {c: ["S-001"] for c in r.state if c not in TEAM_CHRS},
    }
    return pins, setup


def test_fifty_three_pinned_roots_stay_in_the_rating_deal_and_in_a_songs_deal(pinned_case, monkeypatch):
    """Every root card pinned but one team root's: the Rating deal, one walk on what is left,
    keeps all of them, and so does a song's exact deal, native and reference alike
    (`TRIAL` "0" and "check": the trial handle gives the reference's answer)."""
    import connect_exact
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    r = pinned_case
    ctx = _rating_leaf(r)
    pins, data = _roots_but(r, ctx, "chr-00031")
    if len(pins) < 10:
        pytest.skip("the account has too few root cards")
    pinned = materials_plan.pinned_leaf(ctx, {"sockets": pins})
    walks = _walks(monkeypatch)
    got = connect_exact.setup_deal(pinned, *r.side, LEADER, list(MEMBERS), data, {}, False, r.state)
    kept = {card for held in pins.values() for card in held.values()}
    assert len(walks) == 1 and walks[0] and not walks[0] & kept, "one walk, on the cards left"
    _held_once(_setup_of(got, data), pins)

    whole = {
        **{c: {"nodes": v["nodes"]} for c, v in data["team"].items()},
        **{c: {"nodes": v} for c, v in data["bench_nodes"].items()},
    }
    bench = materials_plan.bench_from_plan(whole, set(TEAM_CHRS))
    cctx = pr.plan_context(pinned, {c: v for c, v in whole.items() if c in TEAM_CHRS}, bench)
    first = _deal(pr.develop_team(cctx, r.team, *r.side[1:], ctx.charts[0]).sockets)
    _held_once(first, pins)
    for trial in ("0", "check"):
        monkeypatch.setattr(connect_exact, "TRIAL", trial)
        found = connect_exact.deal(cctx, r.team, ctx.charts[0], *r.side[1:], whole, r.state, {})
        _held_once(first if found is None else found, pins)


def test_a_setup_that_leaves_a_pinned_socket_empty_gets_the_pinned_card_back(pinned_case):
    """The Rating deal holds every pin whose socket the setup opens, a socket its stated setup left
    empty too: the walk deals no other card there, and the answer is the pinned deal even when the
    stated one scores more."""
    import connect_exact
    import materials_plan

    r = pinned_case
    ctx = _rating_leaf(r)
    pins, data = _roots_but(r, ctx, "chr-00031")
    if len(pins) < 10:
        pytest.skip("the account has too few root cards")
    emptied = next(c for c in sorted(TEAM_CHRS) if c in pins and "S-001" in data["team"][c]["slots"])
    data["team"][emptied]["slots"].pop("S-001")
    pinned = materials_plan.pinned_leaf(ctx, {"sockets": pins})
    got = connect_exact.setup_deal(pinned, *r.side, LEADER, list(MEMBERS), data, {}, False, r.state)
    assert got is not None
    _held_once(_setup_of(got, data), pins)


def _swapped_roots(r, ctx) -> tuple[dict, dict]:
    """`(pins, setup)`: `_roots_but`'s, with two pinned team roots' cards swapped -- a setup
    that breaks two pins."""
    import copy

    pins, data = _roots_but(r, ctx, "chr-00031")
    a, b = [c for c in sorted(TEAM_CHRS) if c in pins][:2]
    broken = copy.deepcopy(data)
    broken["team"][a]["slots"]["S-001"] = pins[b]["S-001"]
    broken["team"][b]["slots"]["S-001"] = pins[a]["S-001"]
    return pins, broken


@pytest.mark.parametrize("was", ["tie", "loss"])
@pytest.mark.parametrize("by_max", [False, True])
@pytest.mark.parametrize("exact", [False, True])
def test_a_rating_row_whose_setup_breaks_a_pin_is_served_on_its_repair_whatever_it_is_worth(
    pinned_case, monkeypatch, exact, by_max, was
):
    """`Engine._rating_deals` with a row whose setup breaks two pins, worth as much as its repair
    or more: the repair replaces it all the same -- searched with the exact deal on, as it is
    with it off -- and so does the other setup of the row (`own`). What the row serves
    (`setups[row]`: its value, figures, chart per song, board and the `common_board` payload)
    is one setup, the one the leaf scores, holding every pin."""
    import types

    import connect_exact
    import materials_plan
    import ondemand

    from hbuilder.solver import common_board as cb

    r = pinned_case
    ctx = _rating_leaf(r)
    pins, broken = _swapped_roots(r, ctx)
    if len(pins) < 10:
        pytest.skip("the account has too few root cards")
    pinned = materials_plan.pinned_leaf(ctx, {"sockets": pins})
    by_id = r.side[0]
    fixed = connect_exact.setup_repair(pinned, *r.side, LEADER, list(MEMBERS), broken, {}, by_max, r.state)
    assert fixed is not None
    _held_once(_setup_of(fixed, broken), pins)
    # a loss no deal of the repaired setup can make up
    value = fixed[0] if was == "tie" else fixed[0] * 10
    row = (0, (1, 2, 3, 4, 5))

    def stated(v):
        return cb.RatingSetup(cb.from_payload(broken), (), v, (), (), {}, 1, 1, 0), broken

    setups = {row: stated(value)}
    own = {row: stated(value * 10)}
    local = (ctx, *r.side, None)
    monkeypatch.setattr(connect_exact, "ENABLED", exact)
    monkeypatch.setattr(
        materials_plan, "dispatch", lambda _p, tasks, _c, task: [task(t, local) for t in tasks]
    )
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.pool = types.SimpleNamespace(ctx=ctx)
    leaders = [by_id[LEADER]]
    pool = [by_id[LEADER], *(by_id[m] for m in MEMBERS)]
    engine._rating_deals(setups, [row], leaders, pool, {}, by_max, 1, None, own, pins)
    for setup, payload in [setups[row], *own.values()]:
        deal = _flat(payload["team"], payload["bench_slots"])
        _held_once(deal, pins)
        assert dict(setup.board.deal) == deal
        again = connect_exact.setup_repair(
            pinned, *r.side, LEADER, list(MEMBERS), payload, {}, by_max, r.state
        )
        assert again is not None and again[4] is payload
        assert (setup.value, setup.expected, setup.maxima, dict(setup.played)) == (
            again[0],
            tuple(again[1]),
            tuple(again[2]),
            dict(again[3]),
        )
    if not exact:
        assert setups[row][0].value == fixed[0] and setups[row][1] == fixed[4]


@pytest.mark.parametrize("fails", ["search", "both"])
def test_a_rating_row_whose_repair_fails_is_repaired_again_or_left_out(pinned_case, monkeypatch, fails):
    """The exact deal of two rows whose setups break pins fails (the native batch does not load):
    each row is repaired again as it is, by the leaf alone. Where that fails too, a row with
    another setup that keeps the pins (`own`) is served on it, and one without is left out with
    its reason -- the others are served, the search does not fail."""
    import types

    import connect_exact
    import materials_plan
    import ondemand

    from hbuilder.solver import common_board as cb

    r = pinned_case
    ctx = _rating_leaf(r)
    pins, broken = _swapped_roots(r, ctx)
    if len(pins) < 10:
        pytest.skip("the account has too few root cards")
    pinned = materials_plan.pinned_leaf(ctx, {"sockets": pins})
    by_id = r.side[0]
    fixed = connect_exact.setup_repair(pinned, *r.side, LEADER, list(MEMBERS), broken, {}, False, r.state)
    assert fixed is not None
    a, b = (0, (1, 2, 3, 4, 5)), (1, (1, 2, 3, 4, 5))
    setups = {
        c: (cb.RatingSetup(cb.from_payload(broken), (), 1e9, (), (), {}, 1, 1, 0), broken) for c in (a, b)
    }
    clean = cb.RatingSetup(
        cb.from_payload(fixed[4]), (), fixed[0], tuple(fixed[1]), tuple(fixed[2]), dict(fixed[3]), 1, 1, 0
    )
    own = {a: (clean, fixed[4])}

    def unloadable(*_args, **_kw):
        raise OSError("the native score library does not load")

    monkeypatch.setattr(connect_exact, "setup_deal", unloadable)
    if fails == "both":
        monkeypatch.setattr(connect_exact, "setup_repair", unloadable)
    local = (ctx, *r.side, None)
    monkeypatch.setattr(connect_exact, "ENABLED", True)
    monkeypatch.setattr(
        materials_plan, "dispatch", lambda _p, tasks, _c, task: [task(t, local) for t in tasks]
    )
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.pool = types.SimpleNamespace(ctx=ctx)
    leaders = [by_id[LEADER], by_id[LEADER]]
    pool = [by_id[LEADER], *(by_id[m] for m in MEMBERS)]
    dropped = engine._rating_deals(setups, [a, b], leaders, pool, {}, False, 2, None, own, pins)
    if fails == "search":
        assert dropped == {} and set(setups) == {a, b}
    else:
        assert set(dropped) == {b} and "does not load" in dropped[b] and set(setups) == {a}
    for setup, payload in setups.values():
        _held_once(_flat(payload["team"], payload["bench_slots"]), pins)
        assert payload == fixed[4] and setup.value == fixed[0] and setup.expected == tuple(fixed[1])


def test_a_pinned_root_of_a_board_that_states_no_node_is_held(pinned_case):
    """A team board stated with no node (`{"nodes": [], "slots": {}}`) still opens its root: a pin
    there is held, by the repair and by the Rating deal."""
    import connect_exact
    import materials_plan

    r = pinned_case
    ctx = _rating_leaf(r)
    pins, data = _roots_but(r, ctx, "chr-00031")
    if len(pins) < 10:
        pytest.skip("the account has too few root cards")
    bare = next(c for c in sorted(TEAM_CHRS) if c in pins)
    data["team"][bare] = {"nodes": [], "slots": {}}
    pinned = materials_plan.pinned_leaf(ctx, {"sockets": pins})
    fixed, broken = connect_exact.pinned_setup(pinned, data, LEADER, MEMBERS)
    assert broken and fixed["team"][bare]["slots"] == {"S-001": pins[bare]["S-001"]}
    got = connect_exact.setup_deal(pinned, *r.side, LEADER, list(MEMBERS), data, {}, False, r.state)
    assert got is not None
    _held_once(_setup_of(got, data), pins)


def _bench_pin_broken(r, how: str) -> tuple[dict, dict]:
    """`(setup, broken)`: a common setup dealt on the pinned case's leaf, and the same with the
    bench pin's socket emptied (`how` "empty") or its card on another off-team board ("moved")."""
    import copy

    import materials_plan

    from hbuilder.solver import common_board as cb

    nodes = {c: frozenset(v["nodes"]) for c, v in r.state.items() if c in TEAM_CHRS}
    bench_nodes = {c: frozenset(v["nodes"]) for c, v in r.state.items() if c not in TEAM_CHRS}
    pinned = materials_plan.pinned_leaf(r.leaf, r.asked.plan_opts("expected"))
    got = cb.solve_deal(pinned, r.team, cb.Purchase(nodes), cb.chart_shares(r.charts))
    data = cb.payload(cb.CommonBoard.of(nodes, got.deal), bench_nodes=bench_nodes)
    chr_id, socket = BENCH_PIN
    card = r.pins[chr_id][socket]
    assert data["bench_slots"][chr_id][socket] == card
    broken = copy.deepcopy(data)
    del broken["bench_slots"][chr_id][socket]
    if how == "moved":
        other, at = next(
            (c, s) for c, v in sorted(broken["bench_slots"].items()) if c != chr_id for s in sorted(v) if v[s]
        )
        broken["bench_slots"][other][at] = card
    return data, broken


@pytest.mark.parametrize("board", ["bench", "team"])
def test_an_earlier_setup_that_does_not_buy_a_pinned_socket_needs_a_new_plan(pinned_case, board):
    """A setup planned before the pin was asked whose purchase leaves the pinned socket unbought
    (the bench pin's board re-planned without it, or the team pin's board): no deal gives the
    socket back, so the In general, per-song and Highlight details refuse it and ask for a new
    plan rather than serve the board without the pinned card."""
    import materials_plan
    import row_detail

    r = pinned_case
    data, _broken = _bench_pin_broken(r, "empty")
    chr_id, socket = BENCH_PIN if board == "bench" else TEAM_PIN
    old = {k: (dict(v) if isinstance(v, dict) else v) for k, v in data.items()}
    if board == "bench":
        old["bench_nodes"] = {
            **data["bench_nodes"],
            chr_id: [n for n in data["bench_nodes"][chr_id] if n != socket],
        }
        old["bench_slots"] = {
            **data["bench_slots"],
            chr_id: {s: c for s, c in data["bench_slots"][chr_id].items() if s != socket},
        }
    else:
        entry = data["team"][chr_id]
        old["team"] = {
            **data["team"],
            chr_id: {
                **entry,
                "nodes": [n for n in entry["nodes"] if n != socket],
                "slots": {s: c for s, c in entry["slots"].items() if s != socket},
            },
        }
    pinned = materials_plan.pinned_leaf(r.leaf, r.asked.plan_opts("expected"))
    with pytest.raises(ValueError, match="needs a new plan"):
        row_detail.pinned_common(pinned, old, MEMBERS, LEADER)
    for song_setup in (False, True):
        with pytest.raises(ValueError, match="needs a new plan"):
            row_detail.two_stage_detail(
                "account",
                "m0384",
                "EXPERT",
                LEADER,
                MEMBERS,
                assumptions=r.asked,
                as_is=False,
                common_board=old,
                song_setup=song_setup,
                objective="expected",
            )
    with pytest.raises(ValueError, match="needs a new plan"):
        row_detail.pool_detail(
            "account",
            [c.music_id for c in r.charts[:2]],
            "EXPERT",
            LEADER,
            MEMBERS,
            assumptions=r.asked,
            common_board=old,
            objective="expected",
        )


@pytest.mark.parametrize("how", ["empty", "moved"])
def test_an_earlier_setups_detail_puts_the_bench_pin_back_in_general_per_song_and_in_highlight(
    pinned_case, how
):
    """A row's detail on a setup that breaks the bench pin (served before the pin was asked): the
    In general detail, the one on the song's own setup and the Highlight one score and publish the
    setup with the pinned card back in its socket and nowhere else -- the figures those of that
    repaired setup."""
    import materials_plan
    import row_detail

    r = pinned_case
    data, broken = _bench_pin_broken(r, how)
    pinned = materials_plan.pinned_leaf(r.leaf, r.asked.plan_opts("expected"))
    repaired = row_detail.pinned_common(pinned, broken, MEMBERS, LEADER)
    _held_once(_flat(repaired["team"], repaired["bench_slots"]), r.pins)
    with pytest.raises(ValueError, match="pinned card"):
        row_detail.common_bench(pinned, broken, r.team)

    def detail(common, song_setup=False):
        return row_detail.two_stage_detail(
            "account",
            "m0384",
            "EXPERT",
            LEADER,
            MEMBERS,
            assumptions=r.asked,
            as_is=False,
            common_board=common,
            song_setup=song_setup,
            objective="expected",
        )

    def published(out) -> dict:
        return _flat(out["board_state"], out.get("bench_slots"))

    general, want = detail(broken), detail(repaired)
    _held_once(published(general), r.pins)
    assert (general["song_est"], general["song_max"], general["bench_slots"]) == (
        want["song_est"],
        want["song_max"],
        want["bench_slots"],
    )
    own = detail(broken, song_setup=True)
    _held_once(published(own), r.pins)
    songs = [c.music_id for c in r.charts[:2]]
    pool = [
        row_detail.pool_detail(
            "account",
            songs,
            "EXPERT",
            LEADER,
            MEMBERS,
            assumptions=r.asked,
            common_board=c,
            objective="expected",
        )
        for c in (broken, repaired)
    ]
    _held_once(published(pool[0]), r.pins)
    assert (pool[0]["song_est"], pool[0].get("song_max"), pool[0]["bench_slots"]) == (
        pool[1]["song_est"],
        pool[1].get("song_max"),
        pool[1]["bench_slots"],
    )


def test_an_event_rows_detail_on_the_reference_path_keeps_the_pins(pinned_case, monkeypatch):
    """Event Song Score with the exact deal off (`HB_CONNECT_EXACT=0`): the plan states no
    cards, and the row's detail deals them around the pinned sockets, team and bench."""
    import connect_exact
    import event_mode
    from hbweb import jobs
    from test_plan_objective import EVENT, _drain

    r = pinned_case
    monkeypatch.setattr(connect_exact, "ENABLED", False)
    raw = {
        "event": EVENT,
        "song": "m0334",
        "difficulty": "EXPERT",
        "objective": "event_song",
        "rank": "expected",
        "workers": 1,
        "boosts": 3,
        "top": 1,
        "basis": "account",
        "certify": False,
        "multi": False,
        "leader_card": LEADER,
        "require": list(MEMBERS),
        "assumptions": {**PLAN, "targets": _keep(TEAM_PIN, BENCH_PIN)},
    }
    opts = event_mode.parse_event_body(raw)
    opts.update(difficulty="EXPERT", max_level=None)
    job = jobs.Job(job_id="event-pins")
    jobs.run_event_job(job, opts)
    row = _drain(job)["rows"][0]
    assert not row.get("detail_error"), row.get("detail_error")
    _held_once(_flat(row.get("board_state") or {}, row.get("bench_slots")), r.pins)


def test_a_detail_whose_deal_moves_a_pin_is_not_served(pinned_case):
    """The check every detail passes (`row_detail.check_pins`): a deal with a pinned card in
    another socket, or another card in a pinned socket, raises."""
    import types

    import row_detail

    from hbuilder.domain.board_plan import SocketPlacement

    r = pinned_case
    chr_id, socket = TEAM_PIN
    card = r.pins[chr_id][socket]
    plan = types.SimpleNamespace(per_character={})
    ctx = types.SimpleNamespace(socket_bench=False, bench_sockets=None)

    def bt(*placed):
        return types.SimpleNamespace(
            plan=plan,
            sockets=[
                SocketPlacement(chr=c, socket=s, card=x, multiplier=1.0, value=0.0) for c, s, x in placed
            ],
        )

    pins = {chr_id: {socket: card}}
    row_detail.check_pins(ctx, r.team, bt((chr_id, socket, card)), pins)
    with pytest.raises(ValueError):
        row_detail.check_pins(ctx, r.team, bt(("chr-04002", "S-001", card)), pins)
    with pytest.raises(ValueError):
        row_detail.check_pins(ctx, r.team, bt((chr_id, socket, "another-card")), pins)
    # the same check on a served deal (a song's setup, `song_table.song_board`)
    row_detail.check_deal_pins({(chr_id, socket): card}, pins)
    with pytest.raises(ValueError):
        row_detail.check_deal_pins({("chr-04002", "S-001"): card}, pins)
    with pytest.raises(ValueError):
        row_detail.check_deal_pins({(chr_id, socket): "another-card"}, pins)
