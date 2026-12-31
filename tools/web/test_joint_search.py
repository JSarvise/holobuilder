"""The joint (leader, members) search (`joint_search.py`).

Held to what makes it safe and useful, on synthetic pools small enough to
brute-force every (leader, set) pair: every score it returns is the exact
scorer's, it finds the true best team, the filters (`require`, `allowed`, a
pinned leader list) hold for every reported team, and it is deterministic.
Recall on a real account (agreement with `two_stage.search_song`) needs real
data and is not tested here.
"""

from __future__ import annotations

import itertools
import math
import random
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
for extra in (HERE, HERE / "kernel"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")

import joint_search  # noqa: E402

TYPES = ["Cute", "Cool", "Pure"]
GENERATIONS = ["Myth", "3期生", "holoX", "ReGLOSS", "ID1"]


def _world(count: int, seed: int):
    """Cards (some characters with two skins), a gate per card, and an exact
    score of (leader, set): a product over the members, type/generation gates,
    pair synergies, the leader's gated boost, a leader-character x set term no
    model feature explains, and noise."""
    rng = random.Random(seed)
    holomems = max(6, count * 3 // 4)
    cards = [
        SimpleNamespace(
            id=f"card-{i:03d}",
            member=f"Chr{i % holomems}",
            type=rng.choice(TYPES),
            generations=frozenset(rng.sample(GENERATIONS, rng.choice([1, 1, 2]))),
            strength=rng.uniform(0.6, 1.4),
            boost=rng.uniform(0.0, 0.3),
            gate=rng.choice(
                [None, ("type", rng.choice(TYPES), 3), ("generation", rng.choice(GENERATIONS), 2)]
            ),
        )
        for i in range(count)
    ]
    synergy = {p: rng.choice([0.0, 0.0, 0.0, 0.08, 0.2]) for p in itertools.combinations(range(count), 2)}
    affinity = {(li, i): rng.uniform(-0.04, 0.04) for li in range(count) for i in range(count)}

    def fires(gate, s):
        kind, target, need = gate
        if kind == "type":
            return sum(cards[i].type == target for i in s) >= need
        return sum(target in cards[i].generations for i in s) >= need

    def exact(li: int, s) -> float:
        value = 100_000.0
        for i in s:
            value *= cards[i].strength
        for kind in TYPES:
            if sum(cards[i].type == kind for i in s) >= 3:
                value *= 1.25
        for pair in itertools.combinations(s, 2):
            value *= 1.0 + synergy[pair]
        leader = cards[li]
        if leader.gate is None or fires(leader.gate, s):
            value *= 1.0 + leader.boost
        for i in s:
            value *= 1.0 + affinity[(li, i)]
        value *= 1.0 + 0.02 * math.sin(li * 31 + sum((k + 1) * 7919 * i for k, i in enumerate(s)))
        return float(math.ceil(value))

    calls: list[list] = []

    def score_pairs(pairs):
        calls.append(list(pairs))
        return [exact(li, s) for li, s in pairs]

    legal = [s for s in itertools.combinations(range(count), 5) if len({cards[i].member for i in s}) == 5]
    return cards, exact, score_pairs, legal, calls


def _gate_of(card):
    return card.gate


def _truth(cards, exact, legal, leaders, ok=lambda li, s: True):
    return max((exact(li, s), li, s) for li in leaders for s in legal if ok(li, s))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_finds_the_true_best_team_and_every_score_is_exact(seed):
    cards, exact, score_pairs, legal, _calls = _world(18, seed)
    out = joint_search.search(
        cards, cards, score_pairs, gate_of=_gate_of, seed=seed, initial_sets=300, step=200, polish=10
    )
    best_value, best_li, best_set = _truth(cards, exact, legal, range(len(cards)))
    assert out["ranking"][0][0] == best_value
    assert (out["ranking"][0][1], out["ranking"][0][2]) == (best_li, best_set)
    for value, li, s in out["ranking"]:
        assert value == exact(li, s)
        assert len({cards[i].member for i in s}) == 5
    # far fewer than every pair
    assert out["stats"]["exact_evals"] < 0.5 * len(legal) * len(cards)


def test_five_required_cards_are_one_set_scored_under_every_leader_and_nothing_else():
    """Every member pinned leaves one legal set: it is scored under each allowed leader, as the
    polish of a whole search would, and no other set is scored at all."""
    cards, exact, score_pairs, legal, _calls = _world(18, 6)
    five = legal[40]
    asked: list = []

    def counting(pairs):
        asked.extend(pairs)
        return score_pairs(pairs)

    out = joint_search.search(
        cards, cards, counting, gate_of=_gate_of, require=five[::-1], allowed=lambda li, _s: li not in (3, 8)
    )
    leaders = [li for li in range(len(cards)) if li not in (3, 8)]
    assert sorted(asked) == [(li, five) for li in leaders]
    truth = sorted(((exact(li, five), li, five) for li in leaders), key=lambda r: (-r[0], r[1], r[2]))
    assert out["ranking"] == truth
    assert out["stats"]["exact_evals"] == len(leaders) and out["stats"]["legal_sets"] == 1


def test_required_cards_are_in_every_reported_team_and_the_best_of_them_is_found():
    cards, exact, score_pairs, legal, _calls = _world(18, 4)
    require = (2, 7)
    out = joint_search.search(
        cards, cards, score_pairs, gate_of=_gate_of, require=require, initial_sets=300, step=200, polish=10
    )
    assert all(set(require) <= set(s) for _v, _li, s in out["ranking"])
    best = _truth(cards, exact, legal, range(len(cards)), lambda li, s: set(require) <= set(s))
    assert out["ranking"][0][0] == best[0]


def test_allowed_filter_and_a_pinned_leader_list():
    cards, exact, score_pairs, legal, _calls = _world(18, 5)

    def no_overlap(li, s):
        return all(cards[i].member != cards[li].member for i in s)

    out = joint_search.search(
        cards, cards, score_pairs, gate_of=_gate_of, allowed=no_overlap, initial_sets=300, step=200, polish=10
    )
    assert all(no_overlap(li, s) for _v, li, s in out["ranking"])
    assert out["ranking"][0][0] == _truth(cards, exact, legal, range(len(cards)), no_overlap)[0]

    pinned = [cards[3]]  # one leader: index 0 of `leaders`
    out = joint_search.search(
        cards,
        pinned,
        lambda pairs: [exact(3, s) for _li, s in pairs],
        gate_of=_gate_of,
        initial_sets=300,
        step=200,
        polish=10,
    )
    assert {li for _v, li, _s in out["ranking"]} == {0}
    assert out["ranking"][0][0] == max(exact(3, s) for s in legal)


def test_deterministic_and_scores_each_pair_once():
    cards, _exact, score_pairs, _legal, calls = _world(16, 6)
    a = joint_search.search(
        cards, cards, score_pairs, gate_of=_gate_of, seed=9, initial_sets=200, step=150, polish=5
    )
    pairs = [p for batch in calls for p in batch]
    assert len(pairs) == len(set(pairs)) == a["stats"]["exact_evals"]
    b = joint_search.search(
        cards, cards, score_pairs, gate_of=_gate_of, seed=9, initial_sets=200, step=150, polish=5
    )
    assert a["ranking"] == b["ranking"]


def test_a_non_finite_score_is_refused():
    cards, _exact, _score_pairs, _legal, _calls = _world(12, 7)
    with pytest.raises(ValueError):
        joint_search.search(
            cards,
            cards,
            lambda pairs: [float("nan")] * len(pairs),
            gate_of=_gate_of,
            initial_sets=50,
            step=50,
        )


@pytest.mark.parametrize("count, seed", [(20, 8), (24, 15), (28, 2), (28, 5), (28, 12)])
def test_every_set_among_the_best_teams_was_scored_under_every_leader(count, seed):
    # the climb's swaps keep the leader; a set it reaches must still be tried under
    # every leader, or the served team can carry the wrong one (e.g. a set served
    # under a leader 0.75 % worse than its best). A short search, so the climb is
    # what finds the best sets: each of these seeds exposes the failure
    cards, _exact, score_pairs, _legal, _calls = _world(count, seed)
    polish = 4
    out = joint_search.search(
        cards,
        cards,
        score_pairs,
        gate_of=_gate_of,
        seed=seed,
        initial_sets=60,
        step=40,
        polish=polish,
        max_rounds=2,
    )
    leaders_of: dict = {}
    for _v, li, s in out["ranking"]:
        leaders_of.setdefault(s, set()).add(li)
    for _v, _li, s in out["ranking"][:polish]:
        assert leaders_of[s] == set(range(len(cards))), s


@pytest.mark.parametrize("count, seed", [(20, 2), (24, 4), (28, 2)])
def test_the_best_sets_of_a_second_order_are_scored_under_every_leader_too(count, seed):
    # a set the search's own order ranks low has the few leaders the model chose for it: the team only the
    # second order ranks high would be served under one of those, or not at all
    cards, exact, score_pairs, _legal, _calls = _world(count, seed)
    polish = 4

    def also(li, s):
        return exact(li, s) * (1.0 + 0.3 * random.Random(repr(s)).random())

    def tried(**kw):
        out = joint_search.search(
            cards,
            cards,
            score_pairs,
            gate_of=_gate_of,
            seed=seed,
            initial_sets=60,
            step=40,
            polish=polish,
            max_rounds=2,
            **kw,
        )
        leaders_of: dict = {}
        for _v, li, s in out["ranking"]:
            leaders_of.setdefault(s, set()).add(li)
        second = sorted(out["ranking"], key=lambda r: (-also(r[1], r[2]), r[1], r[2]))
        assert all(v == exact(li, s) for v, li, s in out["ranking"])
        return [
            all(len(leaders_of[s]) == len(cards) for _v, _li, s in ranking[:polish])
            for ranking in (out["ranking"], second)
        ]

    assert tried() == [True, False]
    assert tried(also=also) == [True, True]


def test_climb_scores_exactly_improves_on_its_start_and_tries_every_leader_on_its_best_sets():
    cards, exact, score_pairs, legal, _calls = _world(20, 9)
    rng = random.Random(9)
    start = [(rng.randrange(len(cards)), s) for s in rng.sample(legal, 6)]
    out = joint_search.climb(cards, cards, score_pairs, start, neighbours=3, polish=4, rounds=10)
    ranking = out["ranking"]
    assert all(v == exact(li, s) for v, li, s in ranking)
    assert ranking == sorted(ranking, key=lambda r: (-r[0], r[1], r[2]))
    assert ranking[0][0] > max(exact(li, s) for li, s in start)
    leaders_of: dict = {}
    for _v, li, s in ranking:
        leaders_of.setdefault(s, set()).add(li)
    for _v, _li, s in ranking[:4]:
        assert leaders_of[s] == set(range(len(cards)))
    # the filters hold for every reported pair
    out = joint_search.climb(
        cards, cards, score_pairs, start, require=(start[0][1][0],), neighbours=3, polish=4
    )
    assert all(start[0][1][0] in s for _v, _li, s in out["ranking"])


@pytest.mark.parametrize("count, seed", [(20, 2), (20, 24), (24, 23), (24, 24)])
def test_a_gated_leader_is_tried_where_its_gate_would_fire(count, seed):
    # a leader whose outfit needs 2 cards of a RARE generation and then boosts a lot:
    # random sets almost never fire it, so the model learns it as weak, and a one-card
    # swap never fires it. The gate repair scores the best sets made to fire it
    # (on real data such a leader can lead very few scored teams and still own the
    # true #1). Each case fails without the repair
    cards, exact, score_pairs, legal, _calls = _world(count, seed)
    for i in (count - 1, count - 2):
        cards[i].generations = frozenset({"RARE"})
    cards[0].gate, cards[0].boost = ("generation", "RARE", 2), 0.9
    out = joint_search.search(
        cards,
        cards,
        score_pairs,
        gate_of=_gate_of,
        seed=seed,
        initial_sets=60,
        step=40,
        polish=4,
        max_rounds=2,
        gate_samples=0,
    )
    assert out["ranking"][0][0] == _truth(cards, exact, legal, range(len(cards)))[0]


STATS = ("performance", "technique", "sense")
STAT_GENERATIONS = ["A", "B", "C", "D", "E", "F"]


def _stat_world(count: int, seed: int):
    """Cards with three stats, each strongest in one; every leader's outfit raises one stat
    (+m x the set's share of it) behind a gate. Most outfits raise technique behind an easy
    type gate; leader 0's raises performance by 135 % and needs the two cards of a RARE
    generation, which are strong in performance too: its best sets are a region the other
    leaders value less."""
    rng = random.Random(seed)
    holomems = max(8, count * 4 // 5)
    cards = []
    for i in range(count):
        lean = rng.choice(STATS)
        stats = {s: rng.uniform(3000, 5000) + (2500 if s == lean else 0) for s in STATS}
        cards.append(
            SimpleNamespace(
                id=f"card-{i:03d}",
                member=f"Chr{i % holomems}",
                type=rng.choice(TYPES + ["Happy"]),
                generations=frozenset([rng.choice(STAT_GENERATIONS)]),
                strength=rng.uniform(0.85, 1.15),
                stats=SimpleNamespace(**stats, total=lambda stats=stats: sum(stats.values())),
                outfit=("technique", 0.8, ("type", rng.choice(TYPES + ["Happy"]), 2)),
            )
        )
    for i in (count - 1, count - 2):
        cards[i].generations = frozenset({"RARE"})
        cards[i].stats.performance += 2500
    cards[0].outfit = ("performance", 1.35, ("generation", "RARE", 2))
    synergy = {p: rng.choice([0.0] * 6 + [0.05]) for p in itertools.combinations(range(count), 2)}

    def fires(gate, s):
        kind, target, need = gate
        return (
            sum((cards[i].type == target) if kind == "type" else (target in cards[i].generations) for i in s)
            >= need
        )

    def exact(li: int, s) -> float:
        value = 100_000.0
        for i in s:
            value *= cards[i].strength
        for pair in itertools.combinations(s, 2):
            value *= 1.0 + synergy[pair]
        stat, boost, gate = cards[li].outfit
        if fires(gate, s):
            total = sum(cards[i].stats.total() for i in s)
            value *= 1.0 + boost * sum(getattr(cards[i].stats, stat) for i in s) / total
        return float(math.ceil(value))

    legal = [s for s in itertools.combinations(range(count), 5) if len({cards[i].member for i in s}) == 5]
    return cards, exact, legal


def _stat_tilt(cards):
    """The outfit tilt `ondemand.outfit_tilt` gives a real pool, on this world's cards."""
    by_stat: dict = {}

    def tilt_of(leader):
        stat = leader.outfit[0]
        if stat not in by_stat:
            by_stat[stat] = tuple(0.45 * (getattr(c.stats, stat) / c.stats.total() - 1 / 3) for c in cards)
        return by_stat[stat]

    return tilt_of


@pytest.mark.parametrize("count, seed", [(20, 16), (24, 4), (24, 27), (28, 5)])
def test_a_leader_whose_region_no_other_leader_shares_is_seeded_and_climbed(count, seed):
    # leader 0 raises performance and needs a rare generation pair: the model learns her
    # from sets other leaders chose, the screen never proposes her region and the gate
    # repair keeps the other leaders' members. Each case fails without `tilt_of` (the
    # search serves a team 0.3-9 % below the true best); with it the region is seeded
    # (gate forced, members leaning to performance) and climbed
    cards, exact, legal = _stat_world(count, seed)
    truth = max((exact(li, s), li, s) for li in range(len(cards)) for s in legal)
    assert truth[1] == 0
    out = joint_search.search(
        cards,
        cards,
        lambda pairs: [exact(li, s) for li, s in pairs],
        gate_of=lambda c: c.outfit[2],
        tilt_of=_stat_tilt(cards),
        seed=seed,
        initial_sets=60,
        step=40,
        polish=4,
        max_rounds=2,
        gate_samples=0,
    )
    assert out["ranking"][0][0] == truth[0]
    assert all(v == exact(li, s) for v, li, s in out["ranking"])
    assert out["stats"]["region_seeds"] > 0


def test_the_screen_predicts_a_set_as_its_scan_ranks_it():
    # the region seeds are built on `Screen.predict`; it must be the value the scan orders by
    import surrogate

    cards, exact, _score_pairs, legal, _calls = _world(16, 3)
    rng = random.Random(3)
    sets = rng.sample(legal, 300)
    screen = surrogate.Screen(cards)
    screen.fit(sets, [math.log(exact(rng.randrange(len(cards)), s)) for s in sets])
    best, predictions, _legal = screen.best(25)
    for s, p in zip(best, predictions):
        assert screen.predict(s) == pytest.approx(p, rel=0, abs=1e-9)


def test_paired_swaps_reach_a_team_two_swaps_away_that_no_single_swap_improves():
    # cards 8 and 9 pay only together (each alone costs): a one-swap climb from
    # (0,1,2,3,4) never takes either step. Real teams show it too: swapping two cards at
    # once (3,959,021 -> 3,991,755) where neither single swap helps
    cards = [SimpleNamespace(id=f"c{i}", member=f"H{i}") for i in range(12)]
    leaders = cards[:1]

    def value(s):
        v = 100.0 + sum(0.1 * i for i in s if i < 8)
        if 8 in s and 9 in s:
            v += 30.0
        elif 8 in s or 9 in s:
            v -= 0.01
        return v

    def score_pairs(pairs):
        return [value(s) for _li, s in pairs]

    start = [(0, (0, 1, 2, 3, 4))]
    plain = joint_search.climb(cards, leaders, score_pairs, start, neighbours=1, polish=1)
    assert not {8, 9} <= set(plain["ranking"][0][2])
    paired = joint_search.climb(cards, leaders, score_pairs, start, neighbours=1, polish=1, pair_moves=20)
    best = paired["ranking"][0]
    assert {8, 9} <= set(best[2]) and best[0] == max(value(s) for s in itertools.combinations(range(12), 5))


def test_search_song_with_a_many_scorer_gives_the_same_rows_in_one_call_per_round():
    """`score.many([(leader, sets), ...])`, when the scorer has it, scores every leader's
    sets of a round in ONE call; the rows are the ones of the per-leader calls."""
    import two_stage  # noqa: PLC0415

    cards, exact, _score_pairs, _legal, _calls = _world(16, 4)
    index = {id(c): k for k, c in enumerate(cards)}
    single: list = []
    grouped: list = []

    def per_leader(leader, sets):
        sets = list(sets)
        single.append(len(sets))
        return [exact(index[id(leader)], s) for s in sets]

    def plain(leader, sets):
        return per_leader(leader, sets)

    def with_many(leader, sets):
        return per_leader(leader, sets)

    def many(groups):
        groups = [(leader, list(sets)) for leader, sets in groups]
        grouped.append(len(groups))
        return [[exact(index[id(leader)], s) for s in sets] for leader, sets in groups]

    with_many.many = many
    options = dict(gate_of=_gate_of, seed=5, initial_sets=200, step=150, polish=5)
    a = joint_search.search_song(cards, cards, plain, **options)
    calls_plain = len(single)
    single.clear()
    b = joint_search.search_song(cards, cards, with_many, **options)
    assert single == [] and grouped, "the many path made every call"
    assert len(grouped) < calls_plain
    assert [(r["position"], r["best"], r["members"], r["ranking"]) for r in a["rows"]] == [
        (r["position"], r["best"], r["members"], r["ranking"]) for r in b["rows"]
    ]

    def counts(stats):
        return {k: v for k, v in stats.items() if "seconds" not in k}

    assert counts(a["stats"]) == counts(b["stats"])
    # the event objective's wrapper passes `many` through with the objective applied
    bonus = [(10 * (k % 3), 5 * (k % 2)) for k in range(len(cards))]
    for objective in ("score", "event_points"):
        w_plain = two_stage.objective_scorer(plain, bonus, objective)
        w_many = two_stage.objective_scorer(with_many, bonus, objective)
        assert not hasattr(w_plain, "many") and hasattr(w_many, "many")
        sets = [(0, 1, 2, 3, 4), (1, 2, 3, 4, 5)]
        assert w_many.many([(cards[0], sets), (cards[1], sets[:1])]) == [
            w_plain(cards[0], sets),
            w_plain(cards[1], sets[:1]),
        ]


def _class_world(count: int, seed: int):
    """Outfits raise performance (every third card's) or technique, technique a little more, so
    the leaders that score best on most sets raise technique. Some performance cards carry a
    skill that raises their own performance: weak anywhere else, the best under a performance
    outfit."""
    rng = random.Random(seed)
    cards = []
    for i in range(count):
        strong = "performance" if i % 3 == 0 else "technique"
        stats = {s: rng.uniform(3000, 4000) + (3000 if s == strong else 0) for s in STATS}
        own = 0.9 if strong == "performance" and rng.random() < 0.6 else 0.0
        cards.append(
            SimpleNamespace(
                id=f"card-{i:03d}",
                member=f"Chr{i}",
                type=rng.choice(TYPES),
                generations=frozenset(["G"]),
                strength=rng.uniform(0.95, 1.05) * (0.965 if own else 1.0),
                stats=SimpleNamespace(**stats, total=lambda stats=stats: sum(stats.values())),
                outfit=(strong, 0.8 if strong == "performance" else 0.9, None),
                own=own,
            )
        )

    def exact(li: int, s) -> float:
        value = 100_000.0
        for i in s:
            value *= cards[i].strength
        stat, boost, _gate = cards[li].outfit
        total = sum(cards[i].stats.total() for i in s)
        raised = sum(
            getattr(cards[i].stats, stat) * (1.0 + (cards[i].own if stat == "performance" else 0.0))
            for i in s
        )
        return float(math.ceil(value * (1.0 + boost * raised / total)))

    return cards, exact


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_every_leader_class_is_searched_in_every_round(seed):
    # the leaders that score best overall raise technique; a search that scores each proposed set
    # under the leaders best overall never scores a set under a performance outfit after its
    # first sample, and the performance sets stay where the screen first put them. With the
    # classes, every round scores new sets under the leaders of BOTH classes, as many proposed
    # for one as for the other, and the performance class's sets under performance leaders
    cards, exact = _class_world(30, seed)
    marks: list[int] = []
    calls: list = []

    def score_pairs(pairs):
        calls.append(list(pairs))
        return [exact(li, s) for li, s in pairs]

    out = joint_search.search(
        cards,
        cards,
        score_pairs,
        gate_of=lambda c: c.outfit[2],
        tilt_of=_stat_tilt(cards),
        seed=seed,
        initial_sets=60,
        step=40,
        polish=4,
        max_rounds=3,
        gate_samples=0,
        neighbours=0,
        on_round=lambda record: marks.append(len(calls)),
    )
    assert out["stats"]["classes"] == 2
    assert len(marks) >= 3  # round 0 and at least two more
    for first, last in zip(marks, marks[1:]):
        proposed = calls[first]  # a round's first batch is its proposals
        by_class = {"performance": set(), "technique": set()}
        for li, s in proposed:
            by_class[cards[li].outfit[0]].add(s)
        assert len(by_class["performance"]) >= 20 and len(by_class["technique"]) >= 20
        assert last > first


def test_a_screen_group_counts_as_a_kind_and_a_scan_bias_leaves_the_model_as_it_was():
    import surrogate

    rng = random.Random(11)
    cards = [
        SimpleNamespace(
            member=f"Chr{i % 20}", type=rng.choice(TYPES), generations=frozenset([rng.choice("XYZ")])
        )
        for i in range(24)
    ]
    groups = [i % 3 if i % 4 else None for i in range(24)]
    legal = [s for s in itertools.combinations(range(24), 5) if len({cards[i].member for i in s}) == 5]
    sets = rng.sample(legal, 300)
    # a set scores more with three or more cards of group 0: only the group says so
    values = [10.0 + 0.3 * (sum(groups[i] == 0 for i in s) >= 3) + rng.uniform(-0.01, 0.01) for s in sets]
    plain = surrogate.Screen(cards)
    grouped = surrogate.Screen(cards, groups=groups)
    assert grouped.fit(sets, values) < 0.5 * plain.fit(sets, values)
    before = [grouped.predict(s) for s in sets[:40]]
    assert max(abs(a - b) for a, b in zip(grouped.predict_many(sets[:40]), before)) < 1e-9
    best, predicted, _legal = grouped.best(30, sets[:50])
    assert predicted == pytest.approx([grouped.predict(s) for s in best], abs=1e-9)
    bias = [0.5 if i == 7 else 0.0 for i in range(24)]
    biased, biased_predicted, _legal = grouped.best(30, sets[:50], card_bias=bias)
    assert all(7 in s for s in biased)
    assert biased_predicted == sorted(biased_predicted, reverse=True)
    # the bias was for that scan only
    assert [grouped.predict(s) for s in sets[:40]] == before
    assert grouped.best(30, sets[:50])[0] == best
