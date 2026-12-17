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
