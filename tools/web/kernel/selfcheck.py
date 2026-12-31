"""Call every compiled kernel once on a small made-up case and compare it with the Python it stands
for. A library that loads can still be the wrong one (other sources, a damaged download): this is
what tells, on any PC, with no game data.

    python tools/web/kernel/selfcheck.py      one line per kernel; exit 1 when one is wrong

The tests beside this file compare the kernels on thousands of cases; `build_app.py` runs this one
inside the package it has just built, where there is no pytest.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
import random
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _folder in (REPO / "src", REPO / "tools" / "refresh", HERE):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import cbuild  # noqa: E402


class Mismatch(AssertionError):
    """A kernel answered something else than the Python it replaces."""


def _same(got, want, what: str) -> None:
    if got != want:
        raise Mismatch(f"{what}: {got!r} is not the reference's {want!r}")


# ---------------------------------------------------------------- a team on a chart
def _team_and_chart(seed: int):
    """Six cards of the catalogue, each with an activation-frequency node, and a chart of 240 notes."""
    from hbuilder.domain.board import BoardEffect, BoardModel, BoardNode, CharacterBoard
    from hbuilder.domain.loader import load_cards
    from hbuilder.domain.scoring_config import load_scoring_config
    from hbuilder.domain.song import ChartNote, SongChart

    rng = random.Random(seed)
    cards = [c for c in load_cards(REPO / "data" / "cards.json") if "-5-" in c.id]
    picked: list = []
    for card in rng.sample(cards, len(cards)):
        if card.member not in {c.member for c in picked}:
            picked.append(card)
        if len(picked) == 6:
            break
    times = sorted(rng.uniform(1.0, 119.0) for _ in range(240))
    chart = SongChart(
        "m-selfcheck",
        "EXPERT",
        28,
        1000,
        tuple(ChartNote(time=t, perfect_permil=1000, flick=rng.random() < 0.2) for t in times),
        (20.0, 42.0, 63.0, 84.0, 105.0),
    )
    cooldown = BoardEffect(
        family="live_active_skill_cool_time_shorten_permil_up",
        kind="cooldown_shorten",
        stat="",
        value=0.05,
        scope="member",
    )
    board = BoardModel(
        characters={
            c.member: CharacterBoard(holomem=c.member, nodes=(BoardNode("B-000", (cooldown,)),))
            for c in picked
        }
    )
    cfg = dataclasses.replace(load_scoring_config(REPO / "config.json"), board=board)
    return tuple(picked[1:]), picked[0], chart, cfg


def check_notewalk() -> None:
    import notewalk

    from hbuilder.domain import song

    calls = []

    def walk(*args, **kwargs):
        calls.append("walk")
        return notewalk.walk(*args, **kwargs)

    def score_chart(*args, **kwargs):
        calls.append("chart")
        return notewalk.score_chart(*args, **kwargs)

    kept = song.NOTE_WALK_KERNEL, song.CHART_KERNEL
    try:
        for seed in range(4):
            members, leader, chart, cfg = _team_and_chart(seed)
            answers = []
            for walk_kernel, chart_kernel in ((None, False), (walk, False), (walk, score_chart)):
                song.NOTE_WALK_KERNEL, song.CHART_KERNEL = walk_kernel, chart_kernel  # type: ignore[assignment]
                scored = song.score_song_detailed(members, (leader,), chart, cfg)[0]
                answers.append((scored.total_score, scored.member_order))
            _same(answers[1], answers[0], "the note walk")
            _same(answers[2], answers[0], "the chart scorer")
    finally:
        song.NOTE_WALK_KERNEL, song.CHART_KERNEL = kept
    if {"walk", "chart"} - set(calls):
        raise Mismatch("the note walk was not called")


def check_cdvar() -> None:
    import cdvar

    from hbuilder.domain import song

    answered = []
    direct = cdvar.load().hd_cdvar

    def screen(spec):
        out = cdvar.screen(spec)
        answered.append(out is not None)
        # the same structure screened again is recorded, then answered from the record
        # (`hd_cdvar_planned`): the same doubles as the direct screen, at another rate too
        other = dict(spec, active_d=[v * 0.5 if i % 8 == 0 else v for i, v in enumerate(spec["active_d"])])
        for s in (spec, spec, other, spec):
            if cdvar.screen(s) != cdvar._run(direct, s):
                raise Mismatch("the cooldown screen from its record")
        return out

    kept = song.COOLDOWN_SCREEN_KERNEL
    try:
        song.COOLDOWN_SCREEN_KERNEL = screen
        for seed in range(4):
            members, leader, chart, cfg = _team_and_chart(seed)
            variants = [{m.member: 0.05 * k for m in members} for k in range(3)]
            exact = [
                s.total_score
                for s in song.score_song_cooldown_variants(members, leader, chart, cfg, variants)
            ]
            near = song.screen_song_cooldown_variants(members, leader, chart, cfg, variants)
            if any(abs(a / e - 1) > 1e-3 for a, e in zip(near, exact, strict=True)):
                raise Mismatch(f"the cooldown screen: {near} is not near {exact}")
    finally:
        song.COOLDOWN_SCREEN_KERNEL = kept
    if not any(answered):
        raise Mismatch("the cooldown screen answered no case")


# ---------------------------------------------------------------- boards
def check_connect() -> None:
    import connect

    from hbuilder.domain import board_plan as bp
    from hbuilder.domain.board import BoardEffect

    members, leader, _chart, _cfg = _team_and_chart(1)
    rng = random.Random(7)

    def effect(stat: str, value: float) -> BoardEffect:
        return BoardEffect(family="f", kind="stat", stat=stat, value=value, scope="member")

    inputs = []
    for card in (leader, *members):
        nodes = [f"R-{k:03d}" for k in range(1, 7)]
        recipes = tuple(
            (n, None, (effect(rng.choice(("performance", "technique", "sense")), rng.choice((25.0, 50.0))),))
            for n in nodes
        )
        entries = tuple(
            (socket, rng.choice((300, 900, 1500)), tuple(rng.sample(nodes, 3)), group)
            for socket in ("S-001", "S-002", "S-003")
            for group in (("cc-a1", "cc-a2"), ("cc-b1",), ("cc-c1", "cc-c2"))
        )
        plan = bp.AssembledPlan(nodes=(), model_id="m", entries=entries, needed=tuple(nodes))
        inputs.append(("chr-" + card.id.split("-")[1], plan, recipes, card is leader, card, 0.0))
    scalars: dict = {
        "overall_power": 412_345.0,
        "bonus_permil": 310.0,
        "k_constant": 2.03734,
        "active_pool_rate": 0.4,
    }
    answered = []

    def assign(*args, **kwargs):
        out = connect.assign(*args, **kwargs)
        answered.append(out is not None)
        return out

    kept = bp.CONNECT_KERNEL
    try:
        bp.CONNECT_KERNEL = None
        want = bp._cached_connect_assignment(inputs, members, **scalars)
        bp.CONNECT_KERNEL = assign
        got = bp._cached_connect_assignment(inputs, members, **scalars)
    finally:
        bp.CONNECT_KERNEL = kept
    _same(got, want, "the Connect assignment")
    if answered != [True] or not want[1]:
        raise Mismatch("the Connect assignment placed nothing")
    check_board_nodes()
    check_common_deal()


def check_board_nodes() -> None:
    import connect

    from hbuilder.domain import board_optimizer as bo
    from hbuilder.domain.skilltree import ROOT_NODE, SkillTree, TreeNode, neighbours

    rng = random.Random(5)
    names = [ROOT_NODE, *(f"{b}-{k:03d}" for b in "BGR" for k in range(1, 21))]
    cells = [(x, y) for x in range(8) for y in range(8)]
    nodes = {
        n: TreeNode(n, n[0], 0 if n == ROOT_NODE else rng.randrange(1, 4), rng.choice((None, 10, 20)))
        for n in names
    }
    tree = SkillTree(nodes, {}, neighbours(dict(zip(names, cells))))
    values = {n: rng.choice((0.0, 0.1, 0.2, 7.5)) for n in names}
    prefer = frozenset(rng.sample(names, 20))
    for budget in (0, 9, 40, 200):
        asked = (tree, {ROOT_NODE}, 0, 0.0, budget, values)
        terms: dict = {"player_level": 15, "prefer": prefer, "forbid": frozenset(names[5:8])}
        _same(connect.choose_nodes(*asked, **terms), bo.choose_nodes(*asked, **terms), "the board's nodes")
    paths = tree, {ROOT_NODE}, set(names[:50]), names
    _same(connect.cheapest_paths(*paths), bo.cheapest_paths(*paths), "the cheapest paths")


def check_common_deal() -> None:
    import connect

    from hbuilder.domain import common_deal as cd

    rng = random.Random(9)
    boards = [f"chr-{k:05d}" for k in range(1, 7)]
    rows = tuple((chr_id, socket) for chr_id in boards for socket in ("S-001", "S-002", "S-003"))
    groups = tuple((((0, j),), 500, tuple(f"card-{j}-{u}" for u in range(1 + j % 3))) for j in range(6))
    problem = cd.DealProblem(
        rows=rows,
        groups=groups,
        plain=tuple(tuple(rng.choice((0.0, 600.0, 646.7)) for _ in groups) for _ in rows),
        lift=tuple(
            tuple(
                {s: rng.choice((10.0, 20.0, 33.3)) for s in cd.SCOPES if rng.random() < 0.3} for _ in groups
            )
            for _ in rows
        ),
        covered=tuple(tuple(("Y-001",) for _ in groups) for _ in rows),
        base={(chr_id, s): rng.choice((20.0, 55.0)) for chr_id in boards for s in cd.SCOPES},
        contexts=(
            cd.DealContext(frozenset(boards[:3]), "group", 0.4),
            cd.DealContext(frozenset(boards[3:4]), "solo", 0.35),
            cd.DealContext(frozenset(), "all", 0.25),
        ),
        unit=3.3,
        incumbent={rows[0]: "card-0-0", rows[4]: "card-2-1"},
    )
    want, got = cd.bisected(problem, cd.DEAL_ROUNDS), connect.deal(problem, cd.DEAL_ROUNDS)
    _same(got, want, "the common deal")
    _same(list(got[0]), list(want[0]), "the order of the common deal")
    if want[5] < 2 or not want[0]:
        raise Mismatch("the common deal was not bisected")


def check_jointmatch() -> None:
    import jointmatch

    from hbuilder.domain.joint_matching import JointMatching

    rng = random.Random(11)
    weights = [[rng.random() * 9 for _ in range(6)] for _ in range(40)]
    capacities = [rng.randint(1, 8) for _ in range(6)]
    ours, theirs = jointmatch.CJointMatching(weights, capacities), JointMatching(weights, capacities)
    _same(ours.state(), (theirs.u, theirs.v, theirs.col_of_row), "the joint matching")
    changes = {row: [rng.random() * 9 for _ in range(6)] for row in (3, 17, 31)}
    _same(
        ours.solve(changes).assignment(), theirs.solve(changes).assignment(), "the joint matching re-solved"
    )


def check_planfast() -> None:
    import board_plan_fast as fast
    import tree_optimise as to

    root = to.ROOT
    nodes = ("R-001", "R-002", "R-003", "R-004")
    links = {root: ("R-001", "R-002"), "R-001": ("R-002", "R-003"), "R-002": ("R-004",)}
    graph: dict[str, set] = {n: set() for n in (root, *nodes)}
    for a, others in links.items():
        for b in others:
            graph[a].add(b)
            graph[b].add(a)
    plan = SimpleNamespace(
        graphs={"chr-1": {n: sorted(v) for n, v in graph.items()}},
        prices={n: {"points": p} for n, p in zip(nodes, (1, 1, 1, 2), strict=True)},
        owned={"chr-1": ["R-001", "R-002", "R-003"]},
        charged_free=lambda _chr, _node: False,
        oracle=SimpleNamespace(scenario="full-collection-maxed"),
        targets={},
        reset_penalty=0.0,
        all_chars=["chr-1"],
        team_chars=["chr-1"],
        bench_set=set(),
        bench_chars=[],
        song_mode=False,
        constrained=False,
        branches="GBRY",
        values=dict(zip(nodes, (5.0, 5.0, 20.0, 30.0), strict=True)),
        leader_chr="chr-1",
        member_chrs=set(),
        singers=frozenset(),
        yellow_keys=set(),
        yellow_list=[],
        grouping_terms={},
        points={"chr-1": 3},
        act_kind={},
        act_value={},
        wallet=None,
        max_resets=None,
        clock={},
        statuses=[],
    )
    ours: list = []
    theirs: list = []
    want, _evals = fast._constructions(plan, None, None, "plan", theirs)
    got = fast._native(plan, None, None, "plan", ours)
    if got is None:
        raise Mismatch("the board planner's core did not answer")
    _same((got, ours), (want, theirs), "the board planner")
    if not want:
        raise Mismatch("the board planner built nothing")


# ---------------------------------------------------------------- the search
def check_surrogate() -> None:
    import surrogate

    kinds = ("Cute", "Pure", "Happy")
    cards = [
        SimpleNamespace(member=f"m{i}", type=kinds[i % 3], generations=frozenset({f"g{i % 4}"}))
        for i in range(9)
    ]
    legal = list(itertools.combinations(range(len(cards)), 5))
    rng = random.Random(5)
    worth = [rng.random() for _ in cards]
    screen = surrogate.Screen(cards)  # type: ignore[arg-type]
    taught = rng.sample(legal, 60)
    screen.fit(taught, [sum(worth[i] for i in s) / 10 for s in taught])
    sets, values, count = screen.best(5)
    _same(count, len(legal), "the team screen's count")
    ranked = sorted((-screen.predict(s), s) for s in legal)[:5]
    _same(sets, [s for _v, s in ranked], "the team screen's ranking")
    if any(abs(v + r) > 1e-9 for v, (r, _s) in zip(values, ranked, strict=True)):
        raise Mismatch("the team screen's values are not its model's")


def check_lawmerge() -> None:
    import lawmerge

    from hbuilder.domain import song_distribution as sd

    rng = random.Random(3)
    a, b = ({rng.randrange(-5000, 5000): rng.random() * 1e-3 for _ in range(200)} for _ in range(2))
    for width, cap in ((1, 400_000), (7, 60)):
        args = (a, 0.375, 120, b, 0.625, 900, 4_000_000, width, cap)
        (law, got_width), (want, want_width) = lawmerge.merge(*args), sd.merge_laws(*args)
        _same((list(law.items()), got_width), (list(want.items()), want_width), "the law merge")


def check_teamscreen() -> None:
    """Every team of a small pool, and one connected purchase of a small board."""
    import ctypes

    import teamscreen as ts
    import teamscreen_ref as ref

    rng = random.Random(8)
    cards, notes = 7, 64
    kept: list = []

    def array(kind, values):
        kept.append((kind * len(values))(*values))
        return kept[-1]

    made = (ts.Card * cards)()
    for i, c in enumerate(made):
        c.chr, c.type, c.gen[:] = i, i % 3, [i % 2, -1, -1, -1]
        c.stat[:] = [rng.randint(4000, 9000) for _ in range(3)]
        c.rank, c.passive_what, c.passive = 50 + i, i % 6 - 1, 0.14
        c.passive_gate, c.to_kind, c.to_value, c.to_count = ts.Gate(1, i % 3, 2), 1, i % 3, 2
        c.outfit_what, c.outfit = 3, 0.15
        c.power[:] = c.kept_power[:] = [4000 - 900 * k for k in range(ts.LEVELS)]
    w = ts.World(notes=notes, lanes=notes, gens=2, card=made)
    w.weight = array(ctypes.c_float, [1 + i % 3 * 0.05 for i in range(notes)])
    active = [
        0.55 if (n + 5 * row) % (17 - k) < 7 else 0.0
        for row in range(cards)
        for k in range(ts.LEVELS)
        for n in range(notes)
    ]
    w.active = array(ctypes.c_float, active)
    w.cue_from = array(ctypes.c_int, [3, 14, 25, 36, 47])
    w.cue_to = array(ctypes.c_int, [at + 6 + i % 4 for i in range(cards) for at in (3, 14, 25, 36, 47)])
    w.cue = array(ctypes.c_float, [0.5 + i * 0.05 for i in range(cards) for _ in range(5)])
    w.group, w.flat = array(ctypes.c_double, [300.0] * 12), array(ctypes.c_double, [1000.0] * 12)
    w.base, w.up, w.unit, w.cap, w.weight_sum = 9000.0, 1.03, 0.01, 0.1, 67.2
    lead = [(0.0, -1, 0), *((500.0 * i, 0, i) for i in range(ts.LEVELS))]
    w.lead = (ts.Lead * len(lead))(*(ts.Lead(p, (0.05, 0, 0), 0.2, 0, with_, k) for p, with_, k in lead))
    kept.append(w.lead)
    w.lead_from = array(ctypes.c_int, [0] + [len(lead)] * cards)
    found, _count = ts.search(w, [0], range(cards), starts=2, kicks=8, slack=0.1, seed=5, room=8)
    best = max(
        (ref.evaluate(w, 0, m, k)[0], m, k)
        for m in itertools.combinations(range(cards), 5)
        for k in [ts.settled(w, 0, m)[1]]
    )
    _same(found[0][2], best[1], "the team screen's best team")
    if abs(found[0][0] - best[0]) > 1e-9 * best[0]:
        raise Mismatch("the team screen's value is not the reference's")


def small_purchase(seed: int, boards=("GBY", "GB", "G"), yellow_socket: int = -1):
    """Three small boards (`boards`: the arms of each, `yellow_socket`: the yellow arm's node that holds a card,
    -1 for none) to buy with three Connect cards of two classes, for `teambuy`: `(the team, what each board can
    be, W per vector of cooldown nodes, the cards of each class)`.
    What a board can be: every legal state of it, `(units, power, bonus, cooldown nodes, cards of each class)`."""
    import numpy as np
    import teambuy as tb

    rng = random.Random(seed)
    lifts, stock = (0.0, 0.35, 0.2), (0, 1, 2)
    shapes = {  # an arm's nodes in order: each one's earlier neighbours, and which one is its socket
        "G": ([[], [0], [1], [1], [3]], -1),
        "B": ([[], [0], [1], [2], [3]], 2),
        "Y": ([[], [0], [1]], yellow_socket),
    }

    def swept(prev):
        last = [max([i, *(j for j, p in enumerate(prev) if i in p)]) for i in range(len(prev))]
        return tb.Sweep(np.cumsum([0, *map(len, prev)]), [j for p in prev for j in p], last)

    team, ways, held = tb.Team(), [], []
    team.nb, team.nc, team.digits, team.armed = 3, 3, 2, 2
    team.stock[:3] = stock
    team.p0 = team.p_real = 4000.0
    team.cap, team.group_step = 0.1, 1.0
    for b, letters in enumerate(boards):
        budget, arms = rng.randint(7, 11), {}
        for a in letters:
            prev, socket = shapes[a]
            n = len(prev)
            points = np.array([0, *(rng.randint(1, 3) for _ in prev[1:])])
            counts = [rng.randint(1, 3) if a == "G" else int(a == "B" and i != socket) for i in range(1, n)]
            units = np.array([0, *counts])
            top = 0.05 if a == "Y" else 300.0
            base = np.array([0.0, *(rng.uniform(top / 5, top) for _ in prev[1:])])
            by_root = np.array([[lift * x * (i % 2) for i, x in enumerate(base)] for lift in lifts])
            by_own = np.array(
                [[lift * x * (i == (3 if n > 3 else 2)) for i, x in enumerate(base)] for lift in lifts]
            )
            must = np.zeros(n, np.uint8)
            top = int(points.sum())
            arm = (
                tb.Green(swept(prev), top, points, units, base, by_root, must, must)
                if a == "G"
                else tb.Arm(
                    swept(prev), top, socket, points, units, base, by_root, by_own * (socket >= 0), must
                )
            )
            arms[a] = arm, prev, socket, points, units, base, by_root, by_own
        board = team.b[b]
        board.budget, board.digit = budget, b if "B" in letters else -1
        board.green = arms["G"][0].handle
        for j, a in enumerate("BY"):
            board.arm[j] = arms[a][0].handle if a in arms else None
        held.append(arms)
        ways.append(_board_ways(arms, budget, len(lifts)))
    team.units = rng.randint(6, 12)
    w = np.array([1.0 + 0.01 * i + rng.uniform(0, 0.02) for i in range(16)])
    slope = np.zeros(16)
    team.w, team.slope = w.ctypes.data, slope.ctypes.data
    team.held = held, w, slope  # what it points to
    return team, ways, w, stock


def _board_ways(arms: dict, budget: int, classes: int) -> list:
    """Every legal state of one board of `small_purchase`, but those no better than another in anything."""
    found: dict = {}
    for root in range(classes):
        parts = []
        for a, (_arm, prev, socket, points, units, base, by_root, by_own) in arms.items():
            some = []
            for bits in range(1 << (len(prev) - 1)):
                held = [True, *(bool(bits >> i & 1) for i in range(len(prev) - 1))]
                if any(h and p and not any(held[j] for j in p) for h, p in zip(held, prev, strict=True)):
                    continue
                for own in range(classes) if socket >= 0 and held[socket] else (0,):
                    gives = float((base + by_root[root] + by_own[own])[held].sum())
                    some.append((a, int(points[held].sum()), int(units[held].sum()), gives, own))
            parts.append(some)
        for one in itertools.product(*parts):
            if sum(x[1] for x in one) > budget:
                continue
            by = {x[0]: x for x in one}
            cards = [0] * classes
            for c in (root, *(x[4] for x in one)):
                cards[c] += c > 0
            power = sum(x[3] for x in one if x[0] != "Y")
            bonus = by["Y"][3] if "Y" in by else 0.0
            now = found.setdefault((by["G"][2], by["B"][2] if "B" in by else 0, tuple(cards)), [])
            if not any(p >= power and y >= bonus for p, y in now):
                now[:] = [(p, y) for p, y in now if p > power or y > bonus] + [(power, bonus)]
    return [(units, p, y, k, cards) for (units, k, cards), some in found.items() for p, y in some]


def best_purchase(team, ways, w, stock) -> float:
    """The highest product any legal purchase of `small_purchase` reaches."""
    best = 0.0
    for x, y, z in itertools.product(*ways):
        if x[0] + y[0] + z[0] > team.units or any(
            x[4][c] + y[4][c] + z[4][c] > stock[c] for c in range(1, len(stock))
        ):
            continue
        power = team.p0 + x[1] + y[1] + z[1]
        best = max(best, power * (1 + min(x[2] + y[2] + z[2], team.cap)) * w[4 * x[3] + y[3]])
    return best


def check_teambuy() -> None:
    """A purchase of three small boards against every legal one."""
    import teambuy as tb

    case = small_purchase(3)
    got = tb.buy(case[0], 1.1 * case[0].p0, [2, 2, 0])
    want = best_purchase(*case)
    if got is None or abs(math.exp(got.value / 1e6) - want) > 1e-6 * want:
        raise Mismatch(f"the team purchase: {got and math.exp(got.value / 1e6)} is not the best, {want}")


CHECKS: dict[str, Callable[[], None]] = {
    "notewalk": check_notewalk,
    "connect": check_connect,
    "surrogate": check_surrogate,
    "cdvar": check_cdvar,
    "jointmatch": check_jointmatch,
    "lawmerge": check_lawmerge,
    "planfast": check_planfast,
    "teamscreen": check_teamscreen,
    "teambuy": check_teambuy,
}


def run() -> dict[str, str]:
    """{kernel: "" when it answered as the Python does, else what went wrong}."""
    out = {}
    for name in cbuild.SHIPPED:
        try:
            CHECKS[name]()
            out[name] = ""
        except Exception as exc:  # noqa: BLE001 -- the failure is the answer
            out[name] = f"{type(exc).__name__}: {exc}"
    return out


def main() -> int:
    found = run()
    for name, problem in found.items():
        print(f"{name:<11} {problem or 'ok'}")
    return 1 if any(found.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
