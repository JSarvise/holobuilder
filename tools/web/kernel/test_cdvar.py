"""The cooldown screen (`cdvar.c`, `song.screen_song_cooldown_variants`) orders frequency-count
variants as the exact scorer does.

It is an estimate by design (runs of notes, the per-note `ceil` taken at its mean), so it is
held to a tolerance, not `==`: every variant within 0.01 % of `score_song_cooldown_variants`'
total, and the same best variant. Without a kernel the screen IS the exact totals. Real
teams and charts on the maxed basis; skipped without the catalogue's derived data.
"""

from __future__ import annotations

import dataclasses
import random
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
for extra in (HERE, HERE.parent):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from hbuilder import paths  # noqa: E402

pytestmark = [
    pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the kernel"),
    pytest.mark.skipif(
        not (paths.DUMPS / "charts.json").exists(),
        reason="needs the catalogue's derived data (dumps/, gitignored)",
    ),
]


@pytest.fixture(scope="module", autouse=True)
def _kernels_put_back():
    """These tests turn the screen's kernel on: the next file finds the process as this one did."""
    from support import kernels

    with kernels.put_back():
        yield


@pytest.fixture(scope="module")
def leaf():
    import leaf_inputs

    from hbuilder.domain.song import load_charts
    from hbuilder.solver.parallel_refine import new_plan_cache

    built = leaf_inputs.leaf_inputs("maxed", "EXPERT")
    charts = load_charts(str(leaf_inputs.charts_path("EXPERT"))).at("EXPERT")
    return built, {c.music_id: c for c in charts}, new_plan_cache(built["ctx"], built["by_id"])


def _cases(leaf, song: str, teams: int, seed: int, extra=None, chart=None):
    """`teams` random teams of the leaf's representatives on `song`, each with its planned board,
    deck power and cooldown variants; `extra`: a card put in every team as its first member;
    `chart`: the chart to score on instead of `song`'s EXPERT one."""
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.song import overall_power_for
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    built, charts, cache = leaf
    chart = charts[song] if chart is None else chart
    ctx = dataclasses.replace(built["ctx"], charts=(chart,))
    by_id, reps = built["by_id"], list(built["reps"])
    if extra is not None:
        by_id = {**by_id, extra.id: extra}
        reps = [c for c in reps if c.member != extra.member]
    pool = pr.RefinePool(ctx, workers=1)
    sings = SongCast(frozenset(chart.singers), chart.singer_type)
    rng = random.Random(seed)
    out = []
    while len(out) < teams:
        picked = rng.sample(reps, 6)
        if extra is not None:
            picked[1] = extra
        if len({c.member for c in picked[1:]}) < 5:
            continue
        team = Team(leader=picked[0], members=tuple(picked[1:]))
        ctx_d = pr._with_singer_bench(ctx, by_id, pool._tree_for, pool._budget_for, cache, sings)
        board = pr._cached_board(ctx_d, team, pool._tree_for, pool._budget_for, cache, sings)
        cfg = dataclasses.replace(ctx.cfg, board=board)
        unit, have = pr._cooldown_counts(team, board)
        if not have:
            continue
        full = {h: unit[h] * have[h] for h in have}
        variants = [full] + [{**full, h: unit[h] * c} for h in have for c in range(have[h])]
        out.append((team, chart, cfg, overall_power_for(tuple(team.members), team.leader, cfg), variants))
    return out


@pytest.mark.parametrize("song", ["m0001", "m0342", "m0155"])
def test_native_lens_leaves_match_all_variants_and_ordinary_order(leaf, song, monkeypatch):
    _lens_leaves_match(_cases(leaf, song, 12, 157), monkeypatch)


@pytest.mark.parametrize("difficulty", ["EXPERT", "EASY"])
def test_native_lens_leaves_split_a_combo_gated_special(leaf, difficulty, monkeypatch):
    """Ririka 0128's SPECIAL (85 %, 175 % with 100+ combo, `tests/fixtures/special_combo`) on
    m0001: on EXPERT the first cue has 66 notes behind it and the rest over 100, on EASY every
    cue has fewer than 100. The lens leaves split it by cue as the scorer and the screen do
    (`song._combo_split`)."""
    import leaf_inputs
    import lens_leaves

    from hbuilder.domain import song as domain_song
    from hbuilder.domain.loader import load_cards

    (gated,) = load_cards(HERE.parents[2] / "tests/fixtures/special_combo/cards.json")
    chart = domain_song.load_charts(str(leaf_inputs.charts_path(difficulty))).get("m0001", difficulty)
    cases = _cases(leaf, "m0001", 12, 128, extra=gated, chart=chart)

    split = 0
    for team, chart, cfg, power, variants in cases:
        outcomes = domain_song.prepare_lens_outcomes(
            team.members,
            team.leader,
            chart,
            cfg,
            power,
            lens_leaves._tie_groups,
            changing_cooldowns=bool(variants),
        )
        if outcomes is None:  # a team the lens leaves decline (the exact scorer takes it)
            continue
        rows = [row for spec, _sources, _allowed in outcomes[0] for row in spec[0]]
        split += any(row[0] == 3 and row[7] for row in rows)
    assert split > 0
    _lens_leaves_match(cases, monkeypatch)


def test_native_lens_leaves_take_a_tied_passive_rate_outcome_by_outcome(leaf, monkeypatch):
    """Luna 0121 with four random Cute members, kept when her PASSIVE Activation Rate UP ties
    at its cut and the lens takes the team, each handed in two orders: the lens leaves carry
    one outcome per recipients split, each allowed its own orders
    (`scoring.passive_activation_rate_outcomes`), and match the exact scorer and its screen."""
    import lens_leaves

    from hbuilder.domain import scoring
    from hbuilder.domain import song as domain_song
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.song import overall_power_for
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    built, charts, cache = leaf
    by_id, reps = built["by_id"], list(built["reps"])
    luna = by_id["card-00028-5-uniq-0121-00"]
    cute = [c for c in reps if c.type == "Cute" and c.member != luna.member]
    chart = charts["m0001"]
    ctx = dataclasses.replace(built["ctx"], charts=(chart,))
    pool = pr.RefinePool(ctx, workers=1)
    sings = SongCast(frozenset(chart.singers), chart.singer_type)
    rng = random.Random(1216)
    cases = []
    tries = 0
    while len(cases) < 8 and tries < 400:
        tries += 1
        rest = rng.sample(cute, 4)
        if len({c.member for c in rest}) < 4:
            continue
        members = (luna, *rest)
        leader = rng.choice([c for c in reps if c.member not in {m.member for m in members}])
        if len(scoring.passive_activation_rate_outcomes(members, ctx.cfg, leader)) < 2:
            continue
        team = Team(leader=leader, members=members)
        ctx_d = pr._with_singer_bench(ctx, by_id, pool._tree_for, pool._budget_for, cache, sings)
        board = pr._cached_board(ctx_d, team, pool._tree_for, pool._budget_for, cache, sings)
        cfg = dataclasses.replace(ctx.cfg, board=board)
        unit, have = pr._cooldown_counts(team, board)
        full = {h: unit[h] * have[h] for h in have}
        variants = [full] + [{**full, h: unit[h] * c} for h in have for c in range(have[h])]
        for given in (members, (*rest[::-1], luna)):
            power = overall_power_for(given, leader, cfg)
            held = domain_song.prepare_lens_outcomes(
                given, leader, chart, cfg, power, lens_leaves._tie_groups, changing_cooldowns=True
            )
            if held is None:  # a team the lens leaves decline (two SPECIAL riders, ...)
                break
            assert len({allowed for _spec, _sources, allowed in held[0]}) == len(held[0]) > 1
            cases.append((Team(leader=leader, members=given), chart, cfg, power, variants))
    assert len(cases) >= 6
    _lens_leaves_match(cases, monkeypatch)


def _lens_leaves_match(cases, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import cdvar
    import lens_leaves

    from hbuilder.domain.scoring import score_with_breakdown
    from hbuilder.domain.song import score_song_and_screen, score_song_detailed

    assert cdvar.enable()
    monkeypatch.setenv("HB_NATIVE_LENS", "1")
    prepared = [lens_leaves.prepare(*case) for case in cases]
    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(lens_leaves.score, (prepared, prepared))
    assert left == right
    covered = 0
    for (team, chart, cfg, power, variants), item, result in zip(
        cases, prepared, lens_leaves.score(prepared), strict=True
    ):
        off = score_with_breakdown(team, dataclasses.replace(cfg, board=None))
        mounted = lens_leaves.mounted_power(team, cfg, off)
        if mounted is not None:
            assert mounted == power
        if result is None:
            continue
        plain, estimates = score_song_and_screen(
            team.members, team.leader, chart, cfg, variants, deck_power=power
        )
        expected = (
            plain.total_score,
            tuple([c.id for c in team.members].index(i) for i in plain.member_order),
            estimates,
        )
        assert result == expected
        assert lens_leaves.score([item]) == [expected]
        without_moves = lens_leaves.prepare(team, chart, cfg, power, ())
        if without_moves is not None:
            ordinary = score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power)[0]
            assert lens_leaves.score([without_moves]) == [
                (
                    ordinary.total_score,
                    tuple([c.id for c in team.members].index(v) for v in ordinary.member_order),
                    [],
                )
            ]
        covered += 1
    assert covered > 0


def test_native_lens_recipient_cut_preserves_slot_order():
    import itertools

    import lens_leaves

    orders = tuple(itertools.permutations(range(5)))
    for group in range(1, 32):
        for places in range(1, group.bit_count() + 1):
            expected = bytes(
                sum(1 << i for i in [m for m in order if group & (1 << m)][:places]) for order in orders
            )
            assert lens_leaves._recipients(group, places) == expected


@pytest.mark.parametrize("song", ["m0001", "m0342", "m0155"])
def test_the_screen_is_within_a_hundredth_of_a_percent_and_picks_the_same_variant(leaf, song):
    import cdvar

    from hbuilder.domain import song as song_mod

    assert cdvar.enable()
    kernel_used = []
    real = song_mod._cooldown_screen_spec

    def spy(*a, **k):
        spec = real(*a, **k)
        kernel_used.append(spec is not None)
        return spec

    song_mod._cooldown_screen_spec = spy
    try:
        for team, chart, cfg, power, variants in _cases(leaf, song, 12, 7):
            exact = [
                s.total_score
                for s in song_mod.score_song_cooldown_variants(
                    team.members, team.leader, chart, cfg, variants, deck_power=power
                )
            ]
            est = song_mod.screen_song_cooldown_variants(
                team.members, team.leader, chart, cfg, variants, deck_power=power
            )
            for e, a in zip(exact, est):
                assert abs(a / e - 1) < 1e-4, (team, e, a)
            assert max(range(len(exact)), key=exact.__getitem__) == max(range(len(est)), key=est.__getitem__)
            plain, screened = song_mod.score_song_and_screen(
                team.members, team.leader, chart, cfg, variants, deck_power=power
            )
            assert screened == est
            assert (
                plain
                == song_mod.score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power)[0]
            )
    finally:
        song_mod._cooldown_screen_spec = real
    assert kernel_used and all(kernel_used)


@pytest.mark.parametrize("weight", [1.5, 0.25])
@pytest.mark.parametrize("song", ["m0342", "m0405"])
def test_in_multi_live_the_screen_stays_within_a_hundredth_of_a_percent(leaf, song, weight):
    """A Multi Live run pays each fever note's bonus `ceil(1.5 A)` on its awarded integer; the
    screen folds it into the note weights linearly with its mean ceiling: the same tolerance and
    the same best variant as solo, and no bias of the signed error against the exact totals."""
    import cdvar

    from hbuilder.domain import song as song_mod

    assert cdvar.enable()
    if song not in leaf[1]:
        pytest.skip(f"{song} is not in the chart file")
    errors = []
    for team, chart, cfg, power, variants in _cases(leaf, song, 8, 11):
        cfg = dataclasses.replace(cfg, fever_weight=weight)
        exact = [
            s.total_score
            for s in song_mod.score_song_cooldown_variants(
                team.members, team.leader, chart, cfg, variants, deck_power=power
            )
        ]
        est = song_mod.screen_song_cooldown_variants(
            team.members, team.leader, chart, cfg, variants, deck_power=power
        )
        for e, a in zip(exact, est):
            assert abs(a / e - 1) < 1e-4, (team, e, a)
            errors.append(a / e - 1)
        assert max(range(len(exact)), key=exact.__getitem__) == max(range(len(est)), key=est.__getitem__)
    assert abs(sum(errors) / len(errors)) < 2e-5, sum(errors) / len(errors)


@pytest.mark.parametrize("music", ["m0405", "m0112"])
def test_native_lens_preserves_plain_order_and_every_frequency_variant(leaf, music, monkeypatch):
    import cdvar

    from hbuilder.domain import song

    assert cdvar.enable()
    native = cdvar.screen_with_plain
    covered = []

    def observed(*args):
        result = native(*args)
        if result is not None:
            covered.append(result)
        return result

    monkeypatch.setattr(cdvar.screen, "with_plain", observed)
    for team, chart, cfg, power, variants in _cases(leaf, music, 8, 17):
        args = (team.members, team.leader, chart, cfg, variants)
        monkeypatch.setenv("HB_NATIVE_LENS", "0")
        reference = song.score_song_and_screen(*args, deck_power=power)
        monkeypatch.setenv("HB_NATIVE_LENS", "check")
        assert song.score_song_and_screen(*args, deck_power=power) == reference
    assert covered
    monkeypatch.setattr(cdvar.screen, "with_plain", lambda *args: None)
    assert song.score_song_and_screen(*args, deck_power=power) == reference


def test_refinement_prefix_stops_at_first_strict_gain_or_unsupported_board(leaf):
    import cdvar
    from refine_batch import RefineScores

    from hbuilder.domain import song

    assert cdvar.enable()
    for team, chart, cfg, power, _ in _cases(leaf, "m0405", 12, 29):
        scorer = RefineScores(team, (chart,), dataclasses.replace(cfg, board=None))
        answer = scorer.score(cfg.board)
        if answer is None:
            continue
        expected = song.score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power)[0]
        assert answer == [expected.total_score]
        value = expected.total_score * 0.75
        assert scorer.prefix([cfg.board] * 3, value, 0.75) == [value] * 3
        assert scorer.prefix([cfg.board] * 3, value - 1, 0.75) == [value]
        assert scorer.prefix([cfg.board, None, cfg.board], value, 0.75) == [value]
        break
    else:
        pytest.fail("no supported board in the fixture")


@pytest.mark.parametrize("song", ["m0001", "m0342", "m0155"])
def test_one_layout_for_every_variant_gives_each_variants_own_doubles(leaf, song):
    """`hd_cdvar` numbers the terms once for every variant and keeps one memo of the pool
    across them; `hd_cdvar_each` numbers each variant's terms as the scorer emits them and
    empties the memo between variants. Every total must be the same double, on the
    single-member drops the search's lens screens and on every combination of the members'
    counts (`ChartCounts`' full screen: hundreds of variants, the memo emptied as it fills)."""
    import itertools

    import cdvar

    from hbuilder.domain import song as song_mod
    from hbuilder.solver import parallel_refine as pr

    assert cdvar.enable()
    specs = []
    real = song_mod._cooldown_screen_spec

    def spy(*a, **k):
        spec = real(*a, **k)
        if spec is not None:
            specs.append(spec)
        return spec

    song_mod._cooldown_screen_spec = spy
    try:
        for team, chart, cfg, power, variants in _cases(leaf, song, 6, 13):
            unit, have = pr._cooldown_counts(team, cfg.board)
            every = [
                {h: unit[h] * c for h, c in zip(have, combo)}
                for combo in itertools.product(*(range(have[h] + 1) for h in have))
            ]
            for vs in (variants, every):
                song_mod.screen_song_cooldown_variants(
                    team.members, team.leader, chart, cfg, vs, deck_power=power
                )
    finally:
        song_mod._cooldown_screen_spec = real
    assert specs and any(s["variants"] >= 64 for s in specs)
    for spec in specs:
        shared, each = cdvar.screen(spec), cdvar.screen_each(spec)
        assert shared is not None and shared == each


def test_screens_that_differ_in_the_terms_values_alone_give_hd_cdvar_s_doubles(leaf):
    """Screens of one team that differ in its terms' values alone (an ACTIVE's activation rate,
    a rider's: the rate cards of one plan) share their structure, and from the second in a row
    `screen` answers from a record of it (`hd_cdvar_planned`). Every total must be the double
    `hd_cdvar` gives: on rates up and down, a rider's at zero, back and forth between two
    structures, on every combination of the members' counts."""
    import itertools
    import random

    import cdvar

    from hbuilder.domain import song as song_mod
    from hbuilder.solver import parallel_refine as pr

    assert cdvar.enable()
    direct = cdvar.load().hd_cdvar
    specs = []
    real = song_mod._cooldown_screen_spec

    def spy(*a, **k):
        spec = real(*a, **k)
        if spec is not None:
            specs.append(spec)
        return spec

    song_mod._cooldown_screen_spec = spy
    try:
        for team, chart, cfg, power, _variants in _cases(leaf, "m0342", 4, 29):
            unit, have = pr._cooldown_counts(team, cfg.board)
            every = [
                {h: unit[h] * c for h, c in zip(have, combo)}
                for combo in itertools.product(*(range(have[h] + 1) for h in have))
            ]
            song_mod.screen_song_cooldown_variants(
                team.members, team.leader, chart, cfg, every, deck_power=power
            )
    finally:
        song_mod._cooldown_screen_spec = real
    assert specs and any(s["variants"] >= 64 for s in specs)
    rng = random.Random(5)
    recorded = 0
    for spec in specs:
        family = [spec]
        for _ in range(4):
            ad = [
                min(1.0, v * rng.choice((0.5, 0.9, 1.1, 1.5))) if i % 8 == 0 else v
                for i, v in enumerate(spec["active_d"])
            ]
            rq = [q if q < 0.0 else q * rng.choice((0.0, 0.8, 1.2)) for q in spec["rider_q"]]
            family.append(dict(spec, active_d=ad, rider_q=rq))
        for s in (*family, *reversed(family), specs[0], spec):
            assert cdvar.screen(s) == cdvar._run(direct, s)
        recorded += bool(cdvar._held.plans)
    assert recorded


def _every_count_specs(leaf, songs, teams: int, seed: int) -> list[dict]:
    """The kernel specs the screen builds for `teams` random teams on each of `songs`, on every
    combination of the members' counts and on the search's single-member drops."""
    import itertools

    from hbuilder.domain import song as song_mod
    from hbuilder.solver import parallel_refine as pr

    specs: list[dict] = []
    real = song_mod._cooldown_screen_spec

    def spy(*a, **k):
        spec = real(*a, **k)
        if spec is not None:
            specs.append(spec)
        return spec

    song_mod._cooldown_screen_spec = spy
    try:
        for song in songs:
            for team, chart, cfg, power, variants in _cases(leaf, song, teams, seed):
                unit, have = pr._cooldown_counts(team, cfg.board)
                every = [
                    {h: unit[h] * c for h, c in zip(have, combo)}
                    for combo in itertools.product(*(range(have[h] + 1) for h in have))
                ]
                for vs in (variants, every):
                    song_mod.screen_song_cooldown_variants(
                        team.members, team.leader, chart, cfg, vs, deck_power=power
                    )
    finally:
        song_mod._cooldown_screen_spec = real
    return specs


def _changed(spec: dict, field: str, at: int, value) -> dict:
    seq = list(spec[field])
    seq[at] = value
    return dict(spec, **{field: tuple(seq) if type(spec[field]) is tuple else seq})


def _one_input_changed(spec: dict, rng: random.Random):
    """`(what, spec with one input changed, structural)` for every input of `hd_cdvar_planned`.
    A structural input is one the plan's walk is a function of (`cdvar._structure`, the plan's
    own copy in C): its change must find no answer in the plan. Any other is a value of a term,
    which the plan takes from the spec it replays."""
    picks = lambda n, k=3: rng.sample(range(n), min(n, k))  # noqa: E731
    out = []
    times, weights = spec["times"], spec["note_weights"]
    apart = [i for i in range(len(times) - 1) if times[i] < times[i + 1]]
    for i in rng.sample(apart, min(len(apart), 3)):
        out.append((f"times[{i + 1}]", _changed(spec, "times", i + 1, (times[i] + times[i + 1]) / 2), True))
    for i in picks(len(weights)):
        out.append((f"note_weights[{i}]", _changed(spec, "note_weights", i, weights[i] * 1.5 + 1.0), True))
    out.append(("song_seconds", dict(spec, song_seconds=spec["song_seconds"] * 0.75), True))
    cd = spec["cd"]
    for i in picks(len(cd)):
        out.append((f"cd[{i}]", _changed(spec, "cd", i, cd[i] + 0.05), True))
    if spec["variants"] > 1:
        out.append(("variants", dict(spec, variants=spec["variants"] - 1, cd=list(cd[: len(cd) - 5])), True))
    ad = spec["active_d"]
    for a in picks(len(ad) // 8, 4):
        for j in range(8):
            v = ad[8 * a + j]
            new = (v * 0.5 if v > 0.5 else min(1.0, v * 1.5 + 0.01)) if j == 0 else v * 1.25 + 0.01
            out.append((f"active_d[{a}][{j}]", _changed(spec, "active_d", 8 * a + j, new), j in (1, 2, 3)))
        out.append((f"active_d[{a}][0]=0", _changed(spec, "active_d", 8 * a, 0.0), False))
    fd = spec["fixed_d"]
    for i in picks(len(fd), 6):
        out.append((f"fixed_d[{i}]", _changed(spec, "fixed_d", i, fd[i] * 1.3 + 0.001), False))
    rq = spec["rider_q"]
    for i in picks(len(rq), 6):
        if rq[i] < 0.0:
            out.append((f"rider_q[{i}] on", _changed(spec, "rider_q", i, 0.4), True))
        else:
            out.append((f"rider_q[{i}]", _changed(spec, "rider_q", i, rq[i] * 0.8 + 0.01), False))
            out.append((f"rider_q[{i}]=0", _changed(spec, "rider_q", i, 0.0), False))
            out.append((f"rider_q[{i}] off", _changed(spec, "rider_q", i, -1.0), True))
    for i in picks(len(spec["rider_host"])):
        out.append((f"rider_host[{i}]", _changed(spec, "rider_host", i, -1), True))
    hd = spec["host_d"]
    for i in picks(len(hd), 4):
        out.append((f"host_d[{i}]", _changed(spec, "host_d", i, hd[i] + 0.25), True))
    hi = spec["host_i"]
    for i in [i for i in range(len(hi)) if i % 6 and hi[i] == 1][:2]:
        out.append((f"host_i[{i}]", _changed(spec, "host_i", i, 0), True))
    fi = spec["fixed_i"]
    for f in [f for f in range(len(fi) // 17) if fi[17 * f + 5] != 1][:2]:
        out.append((f"fixed_i[{f}] dropped", _changed(spec, "fixed_i", 17 * f + 5, 1), True))
    for field, wide in (("fixed_i", 17), ("active_i", 10)):  # a term's head: bucket, kind, owner, recipients
        rows = spec[field]
        for t in picks(len(rows) // wide, 4):
            # the first int past the head: a fixed term always live or by its slot's windows, an ACTIVE's member
            past = rows[wide * t + 5]
            past = (past + 1) % 5 if field == "active_i" else 0 if past else 2
            out.append((f"{field}[{t}][5]", _changed(spec, field, wide * t + 5, past), True))
            for j, new in enumerate((rows[wide * t] + 1, 1 - rows[wide * t + 1], rng.randrange(5))):
                out.append((f"{field}[{t}][{j}]", _changed(spec, field, wide * t + j, new), False))
            paid = _changed(spec, field, wide * t + 3, 1)
            out.append(
                (f"{field}[{t}] paid to", _changed(paid, field, wide * t + 4, rng.randrange(32)), False)
            )
        for t in picks(len(rows) // wide, 2):
            out.append(
                (f"{field}[{t}][6]", _changed(spec, field, wide * t + 6, rows[wide * t + 6] + 1), True)
            )
    rates = spec["score_rates"]
    for i in picks(len(rates)):
        out.append((f"score_rates[{i}]", _changed(spec, "score_rates", i, rates[i] * 1.1 + 0.01), False))
    out.append(("constant", dict(spec, constant=spec["constant"] * 1.01), False))
    out.append(("skill_effect_up", dict(spec, skill_effect_up=spec["skill_effect_up"] + 0.1), False))
    order = spec["order"]
    pairs = [i for i in range(0, len(order) - 2, 2) if order[i : i + 2] != order[i + 2 : i + 4]]
    for i in pairs[:2]:
        swapped = [*order[:i], *order[i + 2 : i + 4], *order[i : i + 2], *order[i + 4 :]]
        out.append((f"order swap {i // 2}", dict(spec, order=swapped), True))
    if len(set(spec["costume"])) > 1:
        out.append(("costume", dict(spec, costume=list(reversed(spec["costume"]))), True))
    allowed = spec.get("allowed")
    if allowed is None:
        some = [rng.random() < 0.7 for _ in range(120)]
        out.append(("allowed set", dict(spec, allowed=some), False))
    else:
        i = rng.randrange(120)
        out.append((f"allowed[{i}]", _changed(spec, "allowed", i, not allowed[i]), False))
        out.append(("allowed none", {k: v for k, v in spec.items() if k != "allowed"}, False))
    return out


def test_a_plan_answers_only_its_own_structure_and_then_hd_cdvar_s_doubles(leaf):
    """A plan (`hd_cdvar_planned`, recorded on one spec) asked about a spec with one input changed:
    a change of a term's value (a rate, a magnitude, an occupancy, a rider's rate, the bucket rates,
    the scoring constant), of its head (its bucket, kind, owner and recipients) or of the allowed
    orders is answered with the doubles `hd_cdvar` gives that spec; a change of anything the walk is
    a function of (the chart, the cooldowns, an ACTIVE's lattice, which riders and hosts there are,
    where the terms stand, their order) finds no answer, so the
    screen takes `hd_cdvar`. So do the specs of other teams and other variant lists. The plan
    answers in C alone, without `cdvar._structure`: the C side is the one that must refuse, and a
    plan is unchanged by what it is asked. `cdvar._structure`, which the plans are kept by, tells
    the same specs apart."""
    import ctypes

    import cdvar

    assert cdvar.enable()
    lib = cdvar.load()
    direct, planned = lib.hd_cdvar, lib.hd_cdvar_planned
    specs = _every_count_specs(leaf, ("m0342", "m0001", "m0155"), 3, 41)
    rng = random.Random(43)
    picked = rng.sample(specs, min(len(specs), 10))
    with_allowed = dict(picked[0], allowed=[rng.random() < 0.6 for _ in range(120)])
    picked.append(with_allowed)
    assert any(s["rider_q"] for s in picked) and any(s["variants"] >= 64 for s in picked)
    asked = refused = 0
    for spec in picked:
        handle = ctypes.c_void_p()
        first = cdvar._run(planned, spec, plan=handle)
        assert handle.value, "a plan is recorded"
        assert first == cdvar._run(direct, spec)
        plan = cdvar._Plan(handle.value)
        here = ctypes.c_void_p(plan.handle)
        cases = _one_input_changed(spec, rng)
        cases += [(f"other spec {j}", other, None) for j, other in enumerate(rng.sample(specs, 6))]
        for what, other, structural in cases:
            got = cdvar._run(planned, other, plan=here)
            asked += 1
            if structural is None:
                if cdvar._structure(other) != cdvar._structure(spec):
                    assert got is cdvar._NO_PLAN, what
                    refused += 1
                else:
                    assert got == cdvar._run(direct, other), what
            elif structural:
                assert got is cdvar._NO_PLAN, what
                assert cdvar._structure(other) != cdvar._structure(spec), what
                refused += 1
            else:
                assert got is not cdvar._NO_PLAN, what
                assert cdvar._structure(other) == cdvar._structure(spec), what
                assert got == cdvar._run(direct, other), what
        assert cdvar._run(planned, spec, plan=here) == first
    assert refused and asked > refused


def test_the_outcomes_of_a_recipients_tie_are_screened_from_one_plan(leaf):
    """A screen of a team with a recipients tie asks for each outcome in turn (`song._score_song`),
    the same terms paid to other members under other orders: the second is recorded, and every later
    one, of either, is answered from that one plan with `hd_cdvar`'s doubles."""
    import cdvar

    assert cdvar.enable()
    direct, held = cdvar.load().hd_cdvar, cdvar._held
    rng = random.Random(61)
    specs = [s for s in _every_count_specs(leaf, ("m0342", "m0155"), 3, 59) if s["variants"] >= 64]
    assert specs
    split = 0
    for spec in specs:
        flags = [rng.random() < 0.5 for _ in range(120)]
        outcomes = []
        for members, allowed in ((0b00011, flags), (0b00101, [not a for a in flags])):
            fixed = list(spec["fixed_i"])
            for f in range(len(fixed) // 17):
                fixed[17 * f + 3 : 17 * f + 5] = 1, members
            outcomes.append(dict(spec, fixed_i=fixed, allowed=allowed))
        held.plans.clear()
        held.last = None
        want = [cdvar._run(direct, o) for o in outcomes]
        split += want[0] != want[1]
        assert [cdvar.screen(o) for o in outcomes] == want
        assert len(held.plans) == 1, "the second outcome is recorded"
        plan = held.plans[0][1]
        for rate in (0.5, 0.9):
            ad = [v * rate if i % 8 == 0 else v for i, v in enumerate(spec["active_d"])]
            for o in outcomes:
                there = dict(o, active_d=ad)
                assert cdvar.screen(there) == cdvar._run(direct, there)
        assert [p for _key, p in held.plans] == [plan]
    assert split, "who is paid is worth something"


def test_each_thread_holds_its_own_last_two_plans_and_frees_the_others(leaf, monkeypatch):
    """`cdvar.screen` keeps a thread's plans to itself (`threading.local`), holds at most
    `PLANS_HELD` of them, the latest first, and frees the ones it lets go and those of a thread
    that ends. Every screen gives `hd_cdvar`'s doubles, also when the structures `screen` keys its
    plans by collide (the C side refuses, the stale plan is dropped)."""
    import gc
    import threading

    import cdvar

    assert cdvar.enable()
    direct = cdvar.load().hd_cdvar
    live = [0]
    made = [0]
    lock = threading.Lock()

    class Counted(cdvar._Plan):
        __slots__ = ()

        def __init__(self, handle: int) -> None:
            super().__init__(handle)
            with lock:
                live[0] += 1
                made[0] += 1

        def __del__(self) -> None:
            with lock:
                live[0] -= 1
            super().__del__()

    monkeypatch.setattr(cdvar, "_Plan", Counted)
    specs = _every_count_specs(leaf, ("m0342",), 4, 47)
    cdvar._held.plans.clear()  # this thread's own, of the teams with a recipients tie among them
    cdvar._held.last = None
    by_key: dict = {}
    for s in specs:
        by_key.setdefault(cdvar._structure(s), s)
    roots = list(by_key.values())
    assert len(roots) >= 4

    def family(spec, rng):
        out = [spec]
        for _ in range(3):
            ad = [
                min(1.0, v * rng.choice((0.5, 1.5))) if i % 8 == 0 else v
                for i, v in enumerate(spec["active_d"])
            ]
            rq = [q if q < 0.0 else q * rng.choice((0.0, 0.8, 1.2)) for q in spec["rider_q"]]
            out.append(dict(spec, active_d=ad, rider_q=rq))
        return out

    wrong: list = []
    most = [0]

    def run(seed: int) -> None:
        rng = random.Random(seed)
        mine = rng.sample(roots, 3)
        sequence = [s for root in mine for s in family(root, rng)]
        sequence += [s for s in family(mine[0], rng)]
        for s in sequence:
            if cdvar.screen(s) != cdvar._run(direct, s):
                wrong.append(seed)
            with lock:
                most[0] = max(most[0], len(cdvar._held.plans))

    threads = [threading.Thread(target=run, args=(seed,)) for seed in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    gc.collect()
    assert not wrong
    assert made[0] >= 4 * 3, "each thread records the structures it meets twice in a row"
    assert most[0] == cdvar.PLANS_HELD
    assert live[0] == 0, "a thread's plans are freed with it"

    def in_main(sequence) -> None:
        for s in sequence:
            assert cdvar.screen(s) == cdvar._run(direct, s)

    rng = random.Random(53)
    cdvar._held.plans.clear()
    cdvar._held.last = None
    gc.collect()
    base = live[0]
    a, b, c = (family(r, rng) for r in roots[:3])
    in_main([*a[:2], *b[:2], *c[:2]])
    assert [k for k, _ in cdvar._held.plans] == [cdvar._structure(c[0]), cdvar._structure(b[0])]
    assert live[0] - base == cdvar.PLANS_HELD, "the plan let go is freed"
    in_main([b[2], c[3], b[1]])
    assert [k for k, _ in cdvar._held.plans] == [cdvar._structure(b[0]), cdvar._structure(c[0])]
    monkeypatch.setattr(cdvar, "_structure", lambda spec: ())
    cdvar._held.plans.clear()
    cdvar._held.last = None
    in_main([*a[:2], b[0], b[1], c[0], a[3], c[2]])
    assert len(cdvar._held.plans) <= 1
    cdvar._held.plans.clear()
    cdvar._held.last = None
    gc.collect()
    assert live[0] == base


def test_without_a_kernel_the_screen_is_the_exact_totals(leaf, monkeypatch):
    from hbuilder.domain import song as song_mod

    monkeypatch.setattr(song_mod, "COOLDOWN_SCREEN_KERNEL", None)
    monkeypatch.setenv(song_mod.COOLDOWN_SCREEN_KERNEL_ENV, "")
    for team, chart, cfg, power, variants in _cases(leaf, "m0342", 4, 11):
        exact = [
            s.total_score
            for s in song_mod.score_song_cooldown_variants(
                team.members, team.leader, chart, cfg, variants, deck_power=power
            )
        ]
        assert (
            song_mod.screen_song_cooldown_variants(
                team.members, team.leader, chart, cfg, variants, deck_power=power
            )
            == exact
        )


def test_a_tuple_of_variants_screened_again_gives_the_same_doubles(leaf):
    """The screen builds the variants' per-member cooldowns once per tuple of variants and
    board cooldowns (`song._variant_cooldowns`), and the kernel's C array of them once per
    tuple (`cdvar`): a tuple screened again, on its board or on one with another cooldown for
    a member the variants leave out, gives the doubles of the same variants as a new list."""
    import cdvar

    from hbuilder.domain import song as song_mod

    assert cdvar.enable()
    for team, chart, cfg, power, variants in _cases(leaf, "m0342", 4, 17):
        left_out = next(iter(variants[0]))
        own = cfg.board.uptime_for(left_out)[1]
        other = dataclasses.replace(cfg, board=cfg.board.with_cooldowns({left_out: own / 2 if own else 0.05}))
        partial = tuple({h: v for h, v in d.items() if h != left_out} for d in variants)
        for held in (tuple(variants), partial):
            for c in (cfg, other, cfg):
                fresh = song_mod.screen_song_cooldown_variants(
                    team.members, team.leader, chart, c, [dict(d) for d in held], deck_power=power
                )
                for _again in range(2):
                    assert (
                        song_mod.screen_song_cooldown_variants(
                            team.members, team.leader, chart, c, held, deck_power=power
                        )
                        == fresh
                    )


def test_the_boards_of_a_team_are_summed_in_c_as_the_model_sums_them():
    """`hb_lens_board_sums` over random boards: some of the base's replaced, some new, a leader in
    either or in none, members with a board of their own, groups named both ways, and rates whose
    sum depends on the order they are added in."""
    import pickle
    import random
    from types import SimpleNamespace

    import cdvar
    import lens_leaves

    from hbuilder.domain.board import (
        _GENERATION_BY_GROUPING,
        _GROUPING_KEY,
        GROUPING_ALL_CAP,
        STAT_NAMES,
        BoardBase,
        BoardDigest,
        BoardEffect,
        BoardModel,
        BoardNode,
        CharacterBoard,
    )

    assert cdvar.enable()
    rng = random.Random(51)
    tokens = list(_GENERATION_BY_GROUPING)[:4]

    def effect():
        kind = rng.choice(("stat", "stat", "rate"))
        scope = rng.choice(("account", "member", "leader", "grouping"))
        return BoardEffect(
            family="f",
            kind=kind,
            stat=rng.choice((*STAT_NAMES, "all")),
            value=float(rng.randint(1, 400)) if kind == "stat" else rng.randint(1, 60) / 1000,
            scope=scope,
            grouping=rng.choice(tokens) if scope == "grouping" else None,
            conditional=rng.random() < 0.1,
        )

    def digest():
        nodes = tuple(
            BoardNode(node_id=f"R-{i:03}", effects=(effect(),), connect_multiplier=1.0)
            for i in range(rng.choice((0, 3, 25)))
        )
        return BoardDigest(CharacterBoard("", nodes))

    capped = 0
    for _ in range(300):
        names = [f"h{i}" for i in range(9)]
        bench = {name: digest() for name in names[:6]}
        base = BoardBase(bench)
        replaced = rng.sample(names[:6], rng.randint(0, 4))
        mine = {name: digest() if name in replaced else kept for name, kept in bench.items()}
        mine |= {name: digest() for name in names[6 : rng.randint(6, 9)]}
        model = BoardModel(characters={n: d.board for n, d in mine.items()}, _digests=mine, _base=base)
        assert model._base is base
        members = tuple(
            SimpleNamespace(
                id=f"c{i}",
                member=rng.choice(names),
                generations=tuple(rng.sample([*tokens, *_GENERATION_BY_GROUPING.values()][:8], 2)),
                stat={stat: rng.randint(1000, 9000) for stat in STAT_NAMES}.__getitem__,
            )
            for i in range(5)
        )
        team = SimpleNamespace(members=members, leader=SimpleNamespace(member=rng.choice([*names, "none"])))
        rows, groups = [], []
        for card in members:
            key = (card.id, card.member, frozenset(card.generations))
            flat, rates = model._terms_over_base(card, key, team.leader.member)
            groups.append(flat.get(_GROUPING_KEY, 0.0))
            for stat in STAT_NAMES:
                rows.extend((flat.get(stat, 0.0), rates.get(stat, 0.0), card.stat(stat)))
        capped += max(groups) > GROUPING_ALL_CAP
        want, got = (lens_leaves.D * 5)(), (lens_leaves.D * 5)()
        total = lens_leaves._power_kernel()(
            cdvar._doubles(rows), cdvar._doubles(groups), GROUPING_ALL_CAP, want
        )
        plain = BoardModel(characters=model.characters, _digests=mine)
        assert plain._base is None
        for board in (model, plain):
            assert lens_leaves._board_power(team, board, got) == total
            assert list(got) == list(want)
        assert total == model.power_bonus_for(members, team.leader.member)
    assert capped > 10
    # what was packed stays behind when a board travels to another process
    assert any(d.packed is not None for d in mine.values())
    assert all(d.packed is None for d in pickle.loads(pickle.dumps(mine)).values())
