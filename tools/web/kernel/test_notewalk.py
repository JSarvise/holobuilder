"""The compiled note-walk kernel must equal the Python reference, to the bit.

`hd_pool` is `scoring._score_up_pool` for one set of live terms. Random term
sets are generated in the shapes the per-song path really produces (two buckets,
ratio and boost populations, team-wide and count-targeted supports, repeated
magnitudes so the stable sort matters) and compared with `==`, never `approx`.
"""

from __future__ import annotations

import random
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the kernel")

import notewalk  # noqa: E402

from hbuilder.domain.scoring_config import load_scoring_config  # noqa: E402
from hbuilder.domain.song import _ratio_at, _Term  # noqa: E402

REPO = HERE.parents[2]
MEMBERS = ("m0", "m1", "m2", "m3", "m4")
MAGNITUDES = (0.0, 0.11, 0.3, 0.3, 0.45, 0.6, 0.65, 0.95, 1.1, 1.35)
OCCUPANCIES = (0.0, 0.37, 0.46, 0.55, 0.61, 1.0, 1.0)


def _random_terms(rng: random.Random) -> list[_Term]:
    terms = []
    for _ in range(rng.randint(0, 12)):
        is_boost = rng.random() < 0.45
        owner = rng.choice((*MEMBERS, "leader-card", None))
        targets = None
        if is_boost and rng.random() < 0.4:
            targets = frozenset(rng.sample(MEMBERS, rng.randint(0, 3)))
        terms.append(
            _Term(
                bucket=rng.choice(("ACTIVE", "SPECIAL")),
                magnitude=rng.choice(MAGNITUDES) * rng.choice((1.0, 1.0, 0.7)),
                occupancy=rng.choice(OCCUPANCIES),
                is_boost=is_boost,
                windows=None,
                special_member=None,
                special_duration=0.0,
                owner=owner,
                targets=targets,
            )
        )
    return terms


def test_pool_is_bit_identical_to_the_python_score_up_pool():
    cfg = load_scoring_config(REPO / "config.json")
    assert cfg.active_stacking_model.name == "max"
    lib = notewalk.load()
    rng = random.Random(20261013)
    checked = nonzero = targeted = 0
    for _ in range(20000):
        terms = _random_terms(rng)
        effect_up = rng.choice((0.0, 0.0, 0.02, 0.221, 0.251))
        packed = notewalk.pack_terms(terms, MEMBERS)
        live = (1 << len(terms)) - 1 if rng.random() < 0.5 else rng.getrandbits(len(terms) or 1)
        chosen = [t for bit, t in enumerate(terms) if live >> bit & 1]
        expected = _ratio_at(
            [t for t in chosen if not t.is_boost], [t for t in chosen if t.is_boost], cfg, effect_up
        )
        got = lib.hd_pool(packed, len(terms), live, effect_up)
        assert got == expected, (terms, live, effect_up, got, expected)
        checked += 1
        nonzero += expected != 0.0
        targeted += any(t.is_boost and t.targets is not None for t in chosen)
    # The comparison must have had something to disagree about.
    assert checked == 20000 and nonzero > 5000 and targeted > 3000


def test_active_score_supports_share_their_owners_rolls():
    cfg = load_scoring_config(REPO / "config.json")
    terms = [
        _Term("ACTIVE", 1.1, 0.55, False, None, None, 0.0, "m0", active_boost=0.15),
        _Term("ACTIVE", 0.9, 0.37, False, None, None, 0.0, "m1", active_boost=0.25),
        _Term("ACTIVE", 1.5, 0.46, False, None, None, 0.0, "m2"),
        _Term("SPECIAL", 0.8, 1.0, True, None, None, 0.0),
        _Term("ACTIVE", 0.1, 1.0, True, None, None, 0.0),
        _Term("ACTIVE", 0.3, 1.0, True, None, None, 0.0, targets=frozenset({"m2"})),
    ]
    lib = notewalk.load()
    packed = notewalk.pack_terms(terms, MEMBERS)
    for mask in range(1 << len(terms)):
        live = [t for i, t in enumerate(terms) if mask >> i & 1]
        assert lib.hd_pool(packed, len(terms), mask, 0.07) == _ratio_at(
            [t for t in live if not t.is_boost], [t for t in live if t.is_boost], cfg, 0.07
        )


# sha256 of the 20000 pools of `test_pool_is_bit_identical_to_the_python_score_up_pool`, as
# '<d' bytes, recorded from the Windows build (MinGW gcc): the Linux build gives the same bits.
POOL_FINGERPRINT = "74011ab389d7e02bfb5a96483f478c7a7e92dc2fd123bb0bf55cee37064385df"


def test_pool_bits_are_the_same_on_every_platform():
    import hashlib
    import struct

    lib = notewalk.load()
    rng = random.Random(20261013)
    digest = hashlib.sha256()
    for _ in range(20000):
        terms = _random_terms(rng)
        effect_up = rng.choice((0.0, 0.0, 0.02, 0.221, 0.251))
        packed = notewalk.pack_terms(terms, MEMBERS)
        live = (1 << len(terms)) - 1 if rng.random() < 0.5 else rng.getrandbits(len(terms) or 1)
        digest.update(struct.pack("<d", lib.hd_pool(packed, len(terms), live, effect_up)))
    assert digest.hexdigest() == POOL_FINGERPRINT


def test_the_library_name_cannot_shadow_the_module():
    import cbuild

    assert cbuild.library(HERE, "notewalk", "win32").name == "notewalk.dll"
    assert cbuild.library(HERE, "notewalk", "linux").name == "libnotewalk.so"  # not notewalk.so


def test_a_build_leaves_no_partial_file(tmp_path):
    import cbuild

    src = tmp_path / "k.c"
    src.write_text("double one(void) { return 1.0; }\n")
    out = cbuild.build(src, cbuild.library(tmp_path, "k"), "test")
    beside = [out.name + ".sources"] if cbuild.BY_CONTENT else []
    assert out.is_file() and sorted(p.name for p in tmp_path.iterdir()) == sorted(["k.c", out.name, *beside])
    assert cbuild.build(src, out, "test") == out  # current: not rebuilt


def test_py_sum_matches_cpython_compensated_sum():
    """`sum()` over floats is Neumaier-compensated since CPython 3.12; a plain
    left fold differs on exactly the inputs below, and the kernel must not."""
    cfg = load_scoring_config(REPO / "config.json")
    lib = notewalk.load()
    targets = frozenset(MEMBERS)
    boosts = [
        _Term("SPECIAL", m, 1.0, True, None, None, 0.0, None, targets)
        for m in (0.1, 0.2, 0.3, 1e-17, 0.7, 0.1)
    ]
    # The premise: on these values the two summations really do differ.
    naive = 0.0
    for boost in boosts:
        naive += boost.magnitude
    assert naive != sum(boost.magnitude for boost in boosts)
    ratio = _Term("ACTIVE", 0.65, 0.55, False, None, None, 0.0, "m2", None)
    terms = [ratio, *boosts]
    expected = _ratio_at([ratio], boosts, cfg, 0.0)
    got = lib.hd_pool(notewalk.pack_terms(terms, MEMBERS), len(terms), (1 << len(terms)) - 1, 0.0)
    assert got == expected


def _real_inputs():
    import dataclasses

    from hbuilder.domain.board import load_board
    from hbuilder.domain.loader import load_cards
    from hbuilder.domain.song import load_charts

    charts_path = REPO / "tools/recon/proxy/dumps/charts.json"
    board_path = REPO / "tools/recon/proxy/dumps/board.json"
    if not (charts_path.exists() and board_path.exists()):
        pytest.skip("dumps/ is gitignored; no real charts or board here")
    cfg = load_scoring_config(REPO / "config.json")
    cfg = dataclasses.replace(cfg, board=load_board(str(board_path)))
    cards = [c for c in load_cards(REPO / "data/cards.json") if "-5-" in c.id]
    charts = load_charts(charts_path)
    return cfg, cards, charts


def _random_team(rng, cards):
    while True:
        members = tuple(rng.sample(cards, 5))
        if len({c.member for c in members}) == 5:
            return members, tuple(rng.sample(cards, 3))


def test_the_whole_song_score_is_bit_identical_with_the_kernel_injected():
    """End to end, on real cards, the real board and real charts: every leader's
    total AND the winning slot order must be equal with and without the kernel."""
    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    rng = random.Random(20261013)
    used = 0
    seen = {"calls": 0, "declined": 0}

    def counting(*args, **kwargs):
        seen["calls"] += 1
        out = notewalk.walk(*args, **kwargs)
        seen["declined"] += out is None
        return out

    try:
        # the walk alone: the chart kernel (which walks without this adapter) off
        song.CHART_KERNEL = False
        for music_id in ("m0334", "m0321", "m0129"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            for _ in range(120):
                members, leaders = _random_team(rng, cards)
                song.NOTE_WALK_KERNEL = None
                expected = song.score_song_detailed(members, leaders, chart, cfg)
                song.NOTE_WALK_KERNEL = counting
                got = song.score_song_detailed(members, leaders, chart, cfg)
                assert [(g.total_score, g.member_order, g.deck_power) for g in got] == [
                    (e.total_score, e.member_order, e.deck_power) for e in expected
                ], (music_id, [c.id for c in members])
                used += 1
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used >= 240
    # The kernel must actually have run, not declined its way to a pass.
    assert seen["calls"] > used and seen["declined"] == 0, seen


def test_the_chart_kernel_is_bit_identical_to_the_python_per_chart_step():
    """The chart kernel (`score_chart`: the terms placed on the chart, the riders, the masks,
    the cover ranges and the walk in one call) against the Python per-chart step with the walk
    compiled: every leader's total, slot order and power equal, on real cards, the real board
    and charts of every kind of song; it must have run on the teams, not declined them, and
    met the shapes that matter (SPECIAL riders, combo-gated overrides, recipients ties)."""
    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    rng = random.Random(20261114)
    seen = {"calls": 0, "declined": 0}

    def counting(*args, **kwargs):
        seen["calls"] += 1
        out = notewalk.score_chart(*args, **kwargs)
        seen["declined"] += out is None
        return out

    shapes = {"riders": 0, "combo": 0, "ties": 0}
    used = 0
    music_ids = sorted(charts.music_ids)
    try:
        song.NOTE_WALK_KERNEL = notewalk.walk
        for music_id in rng.sample(music_ids, 12):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            for _ in range(40):
                members, leaders = _random_team(rng, cards)
                song.CHART_KERNEL = False
                expected = song.score_song_detailed(members, leaders, chart, cfg)
                song.CHART_KERNEL = counting
                held: dict = {}
                got = song.score_song_detailed(members, leaders, chart, cfg, team_setup=held)
                assert [(g.total_score, g.member_order, g.deck_power) for g in got] == [
                    (e.total_score, e.member_order, e.deck_power) for e in expected
                ], (music_id, [c.id for c in members], [c.id for c in leaders])
                used += 1
                setup = next(v for k, v in held.items() if k != "shared")
                rows = [row for spec in setup[4].values() if spec for row in spec[0]]
                shapes["riders"] += any(spec and spec[2] for spec in setup[4].values())
                shapes["combo"] += any(row[7] for row in rows)
                shapes["ties"] += setup[2][-1] is not None
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used >= 400
    assert seen["calls"] >= used and seen["declined"] <= seen["calls"] // 50, seen
    assert all(shapes.values()), shapes


def test_two_riders_on_one_check_are_bit_identical_in_the_chart_kernel():
    """Two SPECIAL riders that can cover the same ACTIVE window in some slot order: the chart
    kernel counts the stronger one alone, as `song._strongest_riders` does, and never declines."""
    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    rng = random.Random(20261224)
    specials = [(c, c.skill("SPECIAL")) for c in cards]
    riders = [c for c, s in specials if s and getattr(s.rider, "family", None) == "activation_rate_up"]
    others = [c for c in cards if c.skill("ACTIVE")]
    shared = {"now": False}
    share_a_check = song._riders_share_a_check

    def watching(terms):
        out = share_a_check(terms)
        shared["now"] |= out
        return out

    answers: list = []

    def kernel(*args, **kwargs):
        answers.append(notewalk.score_chart(*args, **kwargs))
        return answers[-1]

    met = {"m0180": 0, "m0193": 0}
    try:
        song._riders_share_a_check = watching
        song.NOTE_WALK_KERNEL = notewalk.walk
        for music_id in ("m0180", "m0193"):  # cues closer together than a SPECIAL lasts
            chart = charts.get(music_id, "EXPERT")
            for _ in range(400):
                if chart is None or met[music_id] >= 20:
                    break
                members = (*rng.sample(riders, 2), *rng.sample(others, 3))
                if len({c.member for c in members}) != 5:
                    continue
                leaders = tuple(rng.sample(cards, 2))
                shared["now"] = False
                song.CHART_KERNEL = False
                expected = song.score_song_detailed(members, leaders, chart, cfg)
                if not shared["now"]:
                    continue
                answers.clear()
                song.CHART_KERNEL = kernel
                got = song.score_song_detailed(members, leaders, chart, cfg)
                assert answers and None not in answers, (music_id, [c.id for c in members])
                assert [(g.total_score, g.member_order, g.deck_power) for g in got] == [
                    (e.total_score, e.member_order, e.deck_power) for e in expected
                ], (music_id, [c.id for c in members], [c.id for c in leaders])
                met[music_id] += 1
    finally:
        song._riders_share_a_check = share_a_check
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert min(met.values()) >= 10, met


@pytest.mark.parametrize("weight", [1.5, 0.25])
def test_multi_live_fever_is_bit_identical_in_the_walk_and_the_chart_kernel(weight):
    """A Multi Live run (`ScoringConfig.fever_weight`: 1.5 the room's contribution, 0.25 the
    Event Points weight): the fever section's bonus on each awarded integer, in the separable
    walk, the coupled walk and the chart kernel, against the pure Python walk; total, slot
    order and power equal, and each kernel must have run."""
    import dataclasses

    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    cfg = dataclasses.replace(cfg, fever_weight=weight)
    rng = random.Random(20261127)
    seen = {"walk": 0, "general": 0, "walk_declined": 0, "chart": 0, "chart_declined": 0}

    def walking(*args, **kwargs):
        seen["general" if kwargs.get("general") else "walk"] += 1
        assert kwargs.get("fever") is not None
        out = notewalk.walk(*args, **kwargs)
        seen["walk_declined"] += out is None
        return out

    def charting(*args, **kwargs):
        seen["chart"] += 1
        assert kwargs.get("fever") is not None
        out = notewalk.score_chart(*args, **kwargs)
        seen["chart_declined"] += out is None
        return out

    used = 0
    try:
        for music_id in ("m0405", "m0342", "m0386", "m0334"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None or chart.fever is None:
                continue
            for _ in range(40):
                members, leaders = _random_team(rng, cards)
                song.NOTE_WALK_KERNEL, song.CHART_KERNEL = None, False
                expected = song.score_song_detailed(members, leaders, chart, cfg)
                song.NOTE_WALK_KERNEL = walking
                walked = song.score_song_detailed(members, leaders, chart, cfg)
                song.CHART_KERNEL = charting
                charted = song.score_song_detailed(members, leaders, chart, cfg)
                want = [(e.total_score, e.member_order, e.deck_power) for e in expected]
                assert [(g.total_score, g.member_order, g.deck_power) for g in walked] == want
                assert [(g.total_score, g.member_order, g.deck_power) for g in charted] == want
                used += 1
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used >= 120
    assert seen["walk"] > used and seen["walk_declined"] == 0, seen
    assert seen["general"] > 0, seen  # the coupled walk met too
    assert seen["chart"] >= used and seen["chart_declined"] <= seen["chart"] // 50, seen


def test_leader_gated_passives_are_bit_identical_in_the_walk_and_the_chart_kernel():
    """The two cards whose PASSIVE is gated on the leader's generation ("When Gen 5 is the
    Leader": Lamy 0125, All Stats UP to self; "When holoX is the Leader": Koyori 0124, Score
    Support to self, `tests/fixtures/leader_gate`) in real teams under leaders that open the
    gate and leaders that do not, scored as one batch: the walk and the chart kernel against
    the pure Python walk, every leader's total, slot order and power equal; each kernel ran."""
    from hbuilder.domain import song
    from hbuilder.domain.gates import leader_gate_key
    from hbuilder.domain.loader import load_cards

    cfg, cards, charts = _real_inputs()
    gated = load_cards(REPO / "tests/fixtures/leader_gate/cards.json")
    rng = random.Random(20261205)
    seen = {"walk": 0, "walk_declined": 0, "chart": 0, "chart_declined": 0}

    def walking(*args, **kwargs):
        seen["walk"] += 1
        out = notewalk.walk(*args, **kwargs)
        seen["walk_declined"] += out is None
        return out

    def charting(*args, **kwargs):
        seen["chart"] += 1
        out = notewalk.score_chart(*args, **kwargs)
        seen["chart_declined"] += out is None
        return out

    used = mixed = 0
    try:
        for music_id in ("m0001", "m0342", "m0405", "m0334"):
            chart = charts.get(music_id, "EXPERT")
            if chart is None:
                continue
            for _ in range(30):
                card = rng.choice(gated)
                others = [c for c in cards if c.member != card.member]
                while True:
                    rest = tuple(rng.sample(others, 4))
                    if len({c.member for c in rest}) == 4:
                        break
                members = tuple(rng.sample((card, *rest), 5))
                pool = [c for c in cards if c.member not in {m.member for m in members}]
                opening = [c for c in pool if card.generations & c.generations]
                leaders = (*rng.sample(opening, 2), *rng.sample(pool, 2), card)
                mixed += len({leader_gate_key(members, ldr) for ldr in leaders}) > 1
                song.NOTE_WALK_KERNEL, song.CHART_KERNEL = None, False
                expected = song.score_song_detailed(members, leaders, chart, cfg)
                song.NOTE_WALK_KERNEL = walking
                walked = song.score_song_detailed(members, leaders, chart, cfg)
                song.CHART_KERNEL = charting
                charted = song.score_song_detailed(members, leaders, chart, cfg, team_setup={})
                want = [(e.total_score, e.member_order, e.deck_power) for e in expected]
                assert [(g.total_score, g.member_order, g.deck_power) for g in walked] == want
                assert [(g.total_score, g.member_order, g.deck_power) for g in charted] == want
                used += 1
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used >= 90 and mixed == used
    assert seen["walk"] > 0 and seen["walk_declined"] == 0, seen
    assert seen["chart"] >= used and seen["chart_declined"] <= seen["chart"] // 50, seen


@pytest.mark.parametrize(
    ("auto", "combo", "base", "threshold"),
    [(False, 100, 85.0, 100), (True, 0, 85.0, 100), (False, 0, 85.0, 100), (False, 100, 0.0, 120)],
)
def test_a_combo_gated_special_is_bit_identical_in_the_walk_and_the_chart_kernel(
    auto, combo, base, threshold
):
    """Ririka 0128's SPECIAL (85 %, 175 % with 100+ combo, `tests/fixtures/special_combo`) in
    real teams on seven charts, split by the combo at each cue (`song._combo_split`): the walk
    and the chart kernel against the pure Python walk, every leader's total, slot order and
    power equal, each kernel ran. On AUTO, or with no combo at all, the static gate stands and
    nothing is split. The record with a 0 % base and a 120-combo gate (closed under the static
    premise of 100) still takes 175 % where the chart's combo reaches 120.

    The gate's edges do not depend on where a chart's cues fall: a second pass sets the gate to
    the notes behind the chart's own cues, so one cue sits exactly at it, every cue reaches it,
    some do and none does."""
    import dataclasses
    from bisect import bisect_left

    from hbuilder.domain import song
    from hbuilder.domain.loader import load_cards
    from hbuilder.domain.scoring_config import RunState

    cfg, cards, charts = _real_inputs()
    every = REPO / "tools/recon/proxy/dumps/charts_all.json"
    if not every.exists():
        pytest.skip("dumps/ is gitignored; no charts of every difficulty here")
    charts = song.load_charts(every)
    cfg = dataclasses.replace(cfg, song_auto=auto, run_state=RunState(life=cfg.run_state.life, combo=combo))
    import json

    from hbuilder.domain.card import card_from_record

    record = json.loads((REPO / "tests/fixtures/special_combo/cards.json").read_text(encoding="utf-8"))[
        "cards"
    ][0]
    record["skills"]["SPECIAL"]["magnitude"] = base
    record["skills"]["SPECIAL"]["override"]["condition"]["count"] = threshold
    gated = card_from_record(record)
    (fixture,) = load_cards(REPO / "tests/fixtures/special_combo/cards.json")
    assert (base, threshold) != (85.0, 100) or gated == fixture
    rng = random.Random(20261215)
    seen = {"walk": 0, "walk_declined": 0, "chart": 0, "chart_declined": 0, "split": 0}

    def walking(*args, **kwargs):
        seen["walk"] += 1
        out = notewalk.walk(*args, **kwargs)
        seen["walk_declined"] += out is None
        return out

    def charting(*args, **kwargs):
        seen["chart"] += 1
        out = notewalk.score_chart(*args, **kwargs)
        seen["chart_declined"] += out is None
        return out

    def judge(chart, card, teams):
        """`teams` random teams with `card`, scored the three ways on `chart`: they agree."""
        nonlocal used
        others = [c for c in cards if c.member != card.member]
        for _ in range(teams):
            while True:
                rest = tuple(rng.sample(others, 4))
                if len({c.member for c in rest}) == 4:
                    break
            members = tuple(rng.sample((card, *rest), 5))
            pool = [c for c in cards if c.member not in {m.member for m in members}]
            leaders = tuple(rng.sample(pool, 3))
            song.NOTE_WALK_KERNEL, song.CHART_KERNEL = None, False
            expected = song.score_song_detailed(members, leaders, chart, cfg)
            song.NOTE_WALK_KERNEL = walking
            walked = song.score_song_detailed(members, leaders, chart, cfg)
            song.CHART_KERNEL = charting
            held: dict = {}
            charted = song.score_song_detailed(members, leaders, chart, cfg, team_setup=held)
            want = [(e.total_score, e.member_order, e.deck_power) for e in expected]
            assert [(g.total_score, g.member_order, g.deck_power) for g in walked] == want
            assert [(g.total_score, g.member_order, g.deck_power) for g in charted] == want
            setup = next(v for k, v in held.items() if k != "shared")
            rows = [row for spec in setup[4].values() if spec for row in spec[0]]
            seen["split"] += any(row[0] == 3 and row[7] for row in rows)
            used += 1

    def gated_at(count: int):
        edited = json.loads(json.dumps(record))
        edited["skills"]["SPECIAL"]["override"]["condition"]["count"] = count
        return card_from_record(edited)

    used = 0
    walked_charts = []
    edges: set[str] = set()
    try:
        for music_id, difficulty in (
            ("m0001", "EASY"),
            ("m0002", "EASY"),
            ("m0001", "NORMAL"),
            ("m0012", "HARD"),
            ("m0001", "EXPERT"),
            ("m0002", "EXPERT"),
            ("m0021", "EXPERT"),
        ):
            chart = charts.get(music_id, difficulty)
            assert chart is not None, (music_id, difficulty)
            walked_charts.append(chart)
            judge(chart, gated, 8)
        assert used == 56
        # the gate's edges, on the chart with the most distinct cue positions
        chart = max(walked_charts, key=lambda c: len(set(c.special_cues)))
        times = tuple(n.time for n in chart.notes)
        behind = sorted({bisect_left(times, cue) for cue in chart.special_cues})
        assert len(behind) >= 2, behind
        for count in (behind[0], behind[1], behind[-1], behind[-1] + 1):
            reached = [b >= count for b in behind]
            edges.add("all" if all(reached) else "none" if not any(reached) else "some")
            if count in behind:
                edges.add("at")
            judge(chart, gated_at(count), 4)
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used == 72 and edges == {"all", "some", "none", "at"}, (used, edges)
    assert seen["walk"] > 0 and seen["walk_declined"] == 0, seen
    assert seen["chart"] >= used and seen["chart_declined"] <= seen["chart"] // 50, seen
    # the SPECIAL is split by cue on the manual premise only
    assert seen["split"] == (used if combo > 0 and not auto else 0), seen


def test_a_spawned_worker_picks_the_kernel_up_from_the_environment():
    """A pool on Windows spawns fresh interpreters: the module attribute set in
    the parent is not there, the environment is. Checked in a real child."""
    import os
    import subprocess

    from hbuilder.domain import song

    notewalk.load()
    code = (
        "from hbuilder.domain import song;"
        "k = song._note_walk_kernel();"
        "print('KERNEL', None if k is None else k.__name__, song.NOTE_WALK_KERNEL)"
    )
    env = dict(os.environ, PYTHONPATH=str(REPO / "src"))
    env[song.NOTE_WALK_KERNEL_ENV] = f"{HERE / 'notewalk.py'}:walk"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert "KERNEL walk None" in out.stdout, (out.stdout, out.stderr)

    env[song.NOTE_WALK_KERNEL_ENV] = f"{HERE / 'no_such_file.py'}:walk"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert "KERNEL None None" in out.stdout and "could not be loaded" in out.stderr, (out.stdout, out.stderr)

    # the chart kernel, the same way (`enable` sets both)
    code = "from hbuilder.domain import song; k = song._chart_kernel(); print('CHART', None if k is None else k.__name__)"
    env[song.CHART_KERNEL_ENV] = f"{HERE / 'notewalk.py'}:score_chart"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert "CHART score_chart" in out.stdout, (out.stdout, out.stderr)


def test_threads_walking_the_same_chart_at_once_get_the_serial_scores():
    """The web server scores in threads, and the walk runs with the GIL released
    (CDLL): two threads on the same chart must not share scratch arrays. If they
    did, four concurrent /api/row-detail calls on one song would return totals
    from 1.87M to 3.50M for a team whose score is 3.43M, and 'Not verified' runs."""
    import threading

    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    chart = charts.get("m0334", "EXPERT")
    if chart is None:
        pytest.skip("m0334 EXPERT is not in the library")
    rng = random.Random(23)
    teams = [_random_team(rng, cards) for _ in range(24)]
    # the walk alone, then the chart kernel (its windows and terms on the stack)
    for chart_kernel in (False, notewalk.score_chart):
        try:
            song.NOTE_WALK_KERNEL = notewalk.walk
            song.CHART_KERNEL = chart_kernel
            serial = [song.score_song_detailed(m, l, chart, cfg)[0].total_score for m, l in teams]
            got: dict[tuple[int, int], float] = {}

            def run(worker: int, got: dict = got) -> None:
                for k, (m, l) in enumerate(teams):
                    got[(worker, k)] = song.score_song_detailed(m, l, chart, cfg)[0].total_score

            threads = [threading.Thread(target=run, args=(w,)) for w in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            song.NOTE_WALK_KERNEL = None
            song.CHART_KERNEL = None
        assert all(got[(w, k)] == serial[k] for w in range(6) for k in range(len(teams))), chart_kernel


def _tied_rate_teams(rng, cards, wanted: int):
    """Real teams whose PASSIVE Activation Rate UP ties at its cut (Ririka 0128 from
    `tests/fixtures/special_combo` with four Pure tied at 120; Luna 0121 with random Cute
    teammates, kept when the cut falls in a tie), each with three leaders."""
    from hbuilder.domain import scoring
    from hbuilder.domain.loader import load_cards

    cfg, _cards, _charts = _real_inputs()
    by_id = {c.id: c for c in cards}
    (ririka,) = load_cards(REPO / "tests/fixtures/special_combo/cards.json")
    pure = tuple(
        by_id[f"card-{s}-00"]
        for s in ("00013-5-uniq-0002", "03005-5-uniq-0084", "00002-5-uniq-0104", "00023-5-uniq-0085")
    )
    teams = [((ririka, *pure), tuple(rng.sample(cards, 3)))]
    luna = by_id["card-00028-5-uniq-0121-00"]
    # without a leader gate: the outcomes are asked without a leader (the extended catalogue has one)
    cute = [c for c in cards if c.type == "Cute" and c.member != luna.member and not c.leader_gate_targets]
    tries = 0
    while len(teams) < wanted and tries < 20000:
        tries += 1
        rest = rng.sample(cute, 4)
        if len({c.member for c in rest}) < 4:
            continue
        members = tuple(rng.sample((luna, *rest), 5))
        if len(scoring.passive_activation_rate_outcomes(members, cfg)) > 1:
            teams.append((members, tuple(rng.sample(cards, 3))))
    return teams


def test_a_tied_passive_rate_is_bit_identical_in_the_walk_and_the_chart_kernel():
    """A PASSIVE Activation Rate UP tied at its cut, scored outcome by outcome over each
    one's own orders (`scoring.passive_activation_rate_outcomes`): the walk and the chart
    kernel against the pure Python walk, every leader's total, slot order and power equal,
    with the members handed in two orders; each kernel ran."""
    from hbuilder.domain import song

    cfg, cards, charts = _real_inputs()
    rng = random.Random(20261216)
    teams = _tied_rate_teams(rng, cards, 12)
    assert len(teams) >= 6
    seen = {"walk": 0, "walk_declined": 0, "chart": 0, "chart_declined": 0}

    def walking(*args, **kwargs):
        seen["walk"] += 1
        out = notewalk.walk(*args, **kwargs)
        seen["walk_declined"] += out is None
        return out

    def charting(*args, **kwargs):
        seen["chart"] += 1
        out = notewalk.score_chart(*args, **kwargs)
        seen["chart_declined"] += out is None
        return out

    used = 0
    try:
        for music_id, difficulty in (("m0004", "EASY"), ("m0001", "EXPERT"), ("m0342", "EXPERT")):
            chart = charts.get(music_id, difficulty)
            if chart is None:
                continue
            for members, leaders in teams:
                for given in (members, members[::-1]):
                    song.NOTE_WALK_KERNEL, song.CHART_KERNEL = None, False
                    expected = song.score_song_detailed(given, leaders, chart, cfg)
                    song.NOTE_WALK_KERNEL = walking
                    walked = song.score_song_detailed(given, leaders, chart, cfg)
                    song.CHART_KERNEL = charting
                    charted = song.score_song_detailed(given, leaders, chart, cfg, team_setup={})
                    want = [(e.total_score, e.member_order, e.deck_power) for e in expected]
                    assert [(g.total_score, g.member_order, g.deck_power) for g in walked] == want
                    assert [(g.total_score, g.member_order, g.deck_power) for g in charted] == want
                    used += 1
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used >= 36
    assert seen["walk"] > 0 and seen["walk_declined"] == 0, seen
    assert seen["chart"] >= used and seen["chart_declined"] == 0, seen


def test_the_walk_scores_any_spans_as_a_note_by_note_sum():
    """The walk cuts the notes into runs and pieces: random spans, also overlapping across three
    slots or more, solo and in Multi Live, every order or some, with values past what an int32
    holds, against each order added up note by note in Python."""
    import dataclasses
    import itertools
    import math

    from hbuilder.domain.song import FeverBonus

    cfg = load_scoring_config(REPO / "config.json")
    lib = notewalk.load()
    rng = random.Random(20261225)
    orders = list(itertools.permutations(range(5)))
    deep = large = 0
    for _ in range(150):
        terms = [dataclasses.replace(t, special_member=rng.randrange(5)) for t in _random_terms(rng)]
        count = rng.choice((1, 2, 7, 40, 90))
        weights = tuple(rng.choice((1.0, 1.1, rng.uniform(0, 3))) for _ in range(count))
        special = rng.sample(range(len(terms)), rng.randint(0, len(terms)))
        cover = {b: [tuple(sorted(rng.choices(range(count + 1), k=2))) for _ in range(5)] for b in special}
        windows = [
            (b, (tuple(sorted(rng.choices(range(count + 1), k=2))),))
            for b in range(len(terms))
            if b not in cover
        ]
        constant = rng.choice((1234.5, rng.uniform(1, 5e4), 3e9))
        rates = (0.1, rng.random())
        low, high = sorted(rng.choices(range(count + 1), k=2))
        fever = rng.choice((None, FeverBonus(tuple(low <= i < high for i in range(count)), 0.25, 1.5)))
        allowed = rng.choice((None, [rng.random() < 0.3 for _ in orders]))
        packed = notewalk.pack_terms(terms, MEMBERS)
        known: dict = {}

        def note(
            i, live, packed=packed, terms=terms, known=known, rates=rates, constant=constant, weights=weights
        ):
            if live not in known:
                known[live] = sum([*rates, lib.hd_pool(packed, len(terms), live, 0.02)])
            return math.ceil(constant * weights[i] * (1.0 + known[live]))

        best = None
        for index, order in enumerate(orders):
            if allowed is not None and not allowed[index]:
                continue
            total = bonus = 0.0
            for i in range(count):
                live = sum(1 << b for b, ((a, z),) in windows if a <= i < z)
                for b in special:
                    a, z = cover[b][order.index(terms[b].special_member)]
                    if a <= i < z:
                        live |= 1 << b
                value = note(i, live)
                total += value
                if fever is not None and fever.notes[i]:
                    bonus += math.ceil(fever.coefficient * value)
            if fever is not None:
                total += fever.scale * bonus
            if best is None or total > best[0]:
                best = (total, order)
        got = notewalk.walk(
            weights, (0, windows), constant, terms, rates, 0.02, special, cover, MEMBERS, cfg,
            general=True, allowed=allowed, fever=fever,
        )  # fmt: skip
        assert got == best
        deep += any(
            sum(any(cover[b][s][0] <= i < cover[b][s][1] for b in special) for s in range(5)) > 2
            for i in range(count)
        )
        large += constant == 3e9
    assert deep > 40 and large > 20, (deep, large)


@pytest.mark.parametrize("fever", [0.0, 0.25])
def test_every_orders_total_is_the_python_walks(fever):
    """`score_team_orders`: the 120 totals from the chart kernel against the Python walk's, by the
    expectation and with every ACTIVE firing, on teams with and without a tie that splits the
    orders; also with the team's setup kept from one chart to the next."""
    import dataclasses

    from hbuilder.domain import song
    from hbuilder.domain.song_rank import score_team_orders
    from hbuilder.domain.team import Team

    cfg, cards, charts = _real_inputs()
    rng = random.Random(20261226)
    seen = {"calls": 0, "declined": 0}

    def counting(*args, **kwargs):
        seen["calls"] += 1
        assert kwargs["orders"] == []
        out = notewalk.score_chart(*args, **kwargs)
        seen["declined"] += out is None
        return out

    pool = [charts.get(m, "EXPERT") for m in rng.sample(sorted(charts.music_ids), 6)]
    teams = [_random_team(rng, cards) for _ in range(20)] + _tied_rate_teams(rng, cards, 6)
    used = 0
    try:
        song.NOTE_WALK_KERNEL = notewalk.walk
        for (members, leaders), all_fire in ((t, f) for t in teams for f in (False, True)):
            ranked = dataclasses.replace(cfg, active_all_fire=all_fire, fever_weight=fever)
            team, held = Team(leader=leaders[0], members=members), {}
            for chart in filter(None, pool):
                song.CHART_KERNEL = False
                want = score_team_orders(team, chart, ranked)
                song.CHART_KERNEL = counting
                got = score_team_orders(team, chart, ranked, team_setup=held)
                assert list(got.items()) == list(want.items()), chart.music_id
                used += 1
    finally:
        song.NOTE_WALK_KERNEL = None
        song.CHART_KERNEL = None
    assert used > 200 and seen["calls"] >= used and seen["declined"] <= seen["calls"] // 50, seen


def test_every_orders_total_with_a_kept_setup_follows_the_leader():
    """`score_team_orders(team_setup=...)`: the setup kept from one leader's team gives another
    leader over the same members her own Overall Power."""
    from hbuilder.domain.song_rank import score_team_orders
    from hbuilder.domain.team import Team

    cfg, cards, charts = _real_inputs()
    rng = random.Random(19780428)
    chart = charts.get("m0342", "EXPERT")
    moved = 0
    for _ in range(3):
        members, leaders = _random_team(rng, cards)
        held: dict = {}
        got = [
            score_team_orders(Team(leader=leader, members=members), chart, cfg, team_setup=held)
            for leader in leaders
        ]
        want = [score_team_orders(Team(leader=leader, members=members), chart, cfg) for leader in leaders]
        assert got == want
        moved += len({max(totals.values()) for totals in want}) > 1
    assert moved
