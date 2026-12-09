"""A skill gated on the deck's leader: "When Gen 5 is the Leader" (`leader_generation`).

The master's `LiveSkillTrigger` type DECK_LEADER_CHARACTER_GROUPING names a CharacterGrouping
and no threshold; its English text reads "When Gen 5 is the Leader,". Two cards of the
master carry it on their PASSIVE (`tests/fixtures/leader_gate/`):
Yukihana Lamy 0125 (All Stats UP 35 % to self when the leader is Gen 5) and Hakui Koyori
0124 (Score Support 25 % to self when the leader is holoX).

The gate reads the leader holomem's generations, whether or not her card is also a member,
and never the members' counts. Every scorer that shares the member half between leaders
batches the leaders by the gates they satisfy (`gates.leader_gate_key`), so a batch answers
what one leader at a time answers."""

from __future__ import annotations

import copy
import dataclasses
import itertools
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import pytest
from support.builders import make_card, make_skill

from hbuilder.domain.card import Card, Stats
from hbuilder.domain.collection import restate_card_skills
from hbuilder.domain.gates import (
    LeaderGateError,
    RunState,
    leader_gate_key,
    leader_gate_targets,
    resolve_card_set_gates,
    resolve_team_gates,
)
from hbuilder.domain.loader import load_cards
from hbuilder.domain.schema import validate_card
from hbuilder.domain.scoring import score_card_set, score_fast, score_with_breakdown
from hbuilder.domain.scoring_config import load_scoring_config
from hbuilder.domain.song import (
    ChartNote,
    OverallPower,
    SongChart,
    overall_power_for,
    score_song_detailed,
)
from hbuilder.domain.song_chart import load_charts
from hbuilder.domain.song_distribution import run_expected_total
from hbuilder.domain.song_rank import score_team_ceiling
from hbuilder.domain.team import Team

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests/fixtures/leader_gate"
REFRESH = REPO / "tools/refresh"
if str(REFRESH) not in sys.path:
    sys.path.insert(0, str(REFRESH))

import import_to_cards as itc  # noqa: E402
import skills  # noqa: E402

LAMY = "card-00030-5-uniq-0125-00"
KOYORI = "card-00037-5-uniq-0124-00"
RUN = RunState(life=1000, combo=1000)


@pytest.fixture(scope="module")
def new() -> dict[str, Card]:
    return {c.id: c for c in load_cards(FIXTURE / "cards.json")}


def _card(
    card_id: str, member: str, generation: str, *, type_: str = "Cute", outfit: str | None = None
) -> Card:
    """A 5-star-like card: an ACTIVE, a SPECIAL and, as a leader, a team-wide stat outfit."""
    return make_card(
        card_id,
        member=member,
        generations=frozenset({generation}),
        type_=type_,
        stats=Stats(performance=8000, technique=7000, sense=6000),
        active=make_skill("ACTIVE", magnitude=100.0, duration=9.0, interval=25.0, probability_tier="Medium"),
        special=make_skill("SPECIAL", family="score_support", magnitude=90.0, duration=10.0),
        costume_skill=None
        if outfit is None
        else make_skill("COSTUME", family="stat_up", effect_type=outfit, magnitude=80.0),
    )


# four members of no Gen 5 and no holoX, and leaders of several generations
OTHERS = tuple(
    _card(f"m{i}", f"Member {i}", generation, type_=type_)
    for i, (generation, type_) in enumerate(
        (("0期生", "Cute"), ("1期生", "Pure"), ("Myth", "Happy"), ("ID1", "Cute"))
    )
)
GEN5_MEMBERS = tuple(_card(f"g{i}", f"Gen5 {i}", "5期生") for i in range(4))


@pytest.fixture(scope="module")
def lamy_team(new):
    """Lamy 0125 with four members of no Gen 5 and no holoX, and five leaders: a Gen 5 one
    outside the team, a non-Gen 5 one, Lamy's own card (leader and member), a holoX one,
    and a second Gen 5 one with another outfit."""
    lamy = new[LAMY]
    members = (lamy, *OTHERS)
    leaders = {
        "gen5": _card("L-gen5", "Leader Gen5", "5期生", outfit="performance"),
        "other": _card("L-other", "Leader Other", "2期生", outfit="performance"),
        "self": lamy,
        "holox": _card("L-holox", "Leader holoX", "holoX", outfit="technique"),
        "gen5_b": _card("L-gen5b", "Leader Gen5 B", "5期生", outfit="sense"),
    }
    return members, leaders


def _passive(resolved, card_id):
    return next(r for r in resolved if r.card_id == card_id and r.slot_kind == "PASSIVE")


def _cfg():
    return load_scoring_config(REPO / "config.json")


def _chart() -> SongChart:
    return SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=1.0 + 2.0 * i, perfect_permil=1000) for i in range(60)),
        special_cues=(10.0, 30.0, 50.0, 70.0, 90.0),
    )


# --------------------------------------------------------------------------- data


def test_the_two_cards_load_with_the_leader_gate_and_nothing_unknown(new):
    assert new[LAMY].skill("PASSIVE").condition.kind == "leader_generation"
    assert new[LAMY].skill("PASSIVE").condition.target == "5期生"
    assert new[KOYORI].skill("PASSIVE").condition.target == "holoX"
    for card in new.values():
        assert card.unknown_fields() == ()
        assert leader_gate_targets(card) == (next(iter(card.generations)),)


def test_the_on_disk_condition_has_a_generation_and_no_count():
    doc = json.loads((FIXTURE / "cards.json").read_text("utf-8"))
    record = next(r for r in doc["cards"] if r["id"] == LAMY)
    assert record["skills"]["PASSIVE"]["condition"] == {"kind": "leader_generation", "target": "5期生"}
    assert validate_card(record, 0) == []
    with_count = copy.deepcopy(record)
    with_count["skills"]["PASSIVE"]["condition"]["count"] = 1
    assert any("count" in e for e in validate_card(with_count, 0))
    unknown = copy.deepcopy(record)
    unknown["skills"]["PASSIVE"]["condition"]["target"] = "grp-gen_5"
    assert any("not a known generation" in e for e in validate_card(unknown, 0))


def test_every_leader_grouping_trigger_of_the_master_is_read():
    master = json.loads((FIXTURE / "master_leader_trigger.json").read_text("utf-8"))
    triggers = master["LiveSkillTrigger"]
    assert len(triggers) == 16
    for row in triggers:
        gate = skills.parse_gate(row["groupId"])
        assert gate["kind"] == "leader_generation"
        assert gate["target"] == row["characterGroupingId"]
        if gate["target"] in itc.GENERATION_BY_GROUP:
            assert itc._condition(gate) == {
                "kind": "leader_generation",
                "target": itc.GENERATION_BY_GROUP[gate["target"]],
            }
        else:
            # grp-indonesia, the three ID generations together, has no generation name: reported
            assert gate["target"] == "grp-indonesia"
            with pytest.raises(ValueError, match="unmapped gate"):
                itc._condition(gate)
    texts = {r["id"]: r["text"] for r in master["LangGeneratedLiveSkillTrigger_Eng"]}
    assert texts[
        "la-generated-live_skill_trigger-deck_leader_character_grouping-grp-gen_5.1-description"
    ] == ("When Gen 5 is the Leader,")


def test_the_master_groupings_hold_the_two_cards(new):
    """The gate's grouping is the card's own generation: Lamy (chr-00030) is in grp-gen_5,
    Koyori (chr-00037) in grp-holox, the groupings `GENERATION_BY_GROUP` names 5期生 and
    holoX, the generations the two cards carry."""
    master = json.loads((FIXTURE / "master_leader_trigger.json").read_text("utf-8"))
    groupings = {g["id"]: set(g["characterIds"]) for g in master["CharacterGrouping"]}
    for card_id, grouping in ((LAMY, "grp-gen_5"), (KOYORI, "grp-holox")):
        assert "chr-" + card_id.split("-")[1] in groupings[grouping]
        assert new[card_id].generations == {itc.GENERATION_BY_GROUP[grouping]}


def test_the_extracted_cards_import_to_the_fixture():
    """The two cards as the refresh extracted them (the gate then unread, kind "unknown"),
    re-read by the extractor's `parse_gate`, translate to the fixture with no loss and no
    untranslated slot; the old extraction is refused, never guessed."""
    enriched = json.loads((FIXTURE / "cards_enriched.json").read_text("utf-8"))
    with pytest.raises(ValueError, match="unmapped gate"):
        itc.to_records(copy.deepcopy(enriched))

    def reread(node):
        if isinstance(node, dict):
            gate = node.get("gate")
            if isinstance(gate, dict) and gate.get("kind") == "unknown":
                node["gate"] = skills.parse_gate(gate["raw"])
            for value in node.values():
                reread(value)
        elif isinstance(node, list):
            for value in node:
                reread(value)

    reread(enriched)
    records, _review, loss = itc.to_records(enriched)
    assert loss == {"costume_name_unknown": [], "target_unmapped": []}
    for card, record in zip(enriched, records, strict=True):
        assert itc.untranslated(card, record) == []
    fixture = json.loads((FIXTURE / "cards.json").read_text("utf-8"))["cards"]
    assert records == fixture


def test_the_game_text_counts_a_leader_gate():
    """ "When Leader is Gen 5" is a gate in the game's own text: a slot that drops it is
    reported (`import_to_cards.untranslated`)."""
    enriched = json.loads((FIXTURE / "cards_enriched.json").read_text("utf-8"))
    card = next(c for c in enriched if c["id"] == LAMY)
    fixture = json.loads((FIXTURE / "cards.json").read_text("utf-8"))["cards"]
    record = copy.deepcopy(next(r for r in fixture if r["id"] == LAMY))
    record["skills"]["PASSIVE"]["condition"] = {"kind": "ungated"}
    assert any(r.startswith("PASSIVE: the game's text names 1 gate") for r in itc.untranslated(card, record))


# --------------------------------------------------------------------------- resolution


def test_the_gate_holds_when_the_leader_is_of_the_generation(lamy_team):
    members, leaders = lamy_team
    for name, fires in (("gen5", True), ("gen5_b", True), ("self", True), ("other", False), ("holox", False)):
        resolved = resolve_team_gates(Team(leader=leaders[name], members=members), RUN)
        gate = _passive(resolved, LAMY).gate
        assert gate.fired is fires, name
        assert gate.actual_count == int(fires)
        assert gate.predicate.dimension == "leader_generation"


def test_the_members_never_satisfy_it(new, lamy_team):
    """Four Gen 5 members do not open it under a leader of another generation."""
    _members, leaders = lamy_team
    team = (new[LAMY], *GEN5_MEMBERS)
    resolved = resolve_team_gates(Team(leader=leaders["other"], members=team), RUN)
    assert _passive(resolved, LAMY).gate.fired is False
    resolved = resolve_team_gates(Team(leader=leaders["gen5"], members=team), RUN)
    assert _passive(resolved, LAMY).gate.fired is True


def test_a_leader_gate_needs_the_leader(lamy_team):
    members, _leaders = lamy_team
    with pytest.raises(LeaderGateError):
        resolve_card_set_gates(members, RUN)
    with pytest.raises(LeaderGateError):
        leader_gate_key(members, None)
    # a set without one resolves without a leader, as it always did
    plain = (*members[1:], GEN5_MEMBERS[0])
    assert leader_gate_key(plain, None) == ()
    resolve_card_set_gates(plain, RUN)


def test_the_key_groups_leaders_by_the_gates_they_open(lamy_team):
    members, leaders = lamy_team
    keys = {name: leader_gate_key(members, leader) for name, leader in leaders.items()}
    assert keys["gen5"] == keys["gen5_b"] == keys["self"] == (True,)
    assert keys["other"] == keys["holox"] == (False,)


# --------------------------------------------------------------------------- scoring


def _bare(card: Card, generations: frozenset[str]) -> Card:
    """`card` without its outfit and with `generations`: two leaders that differ only in
    the generation."""
    return dataclasses.replace(
        card, id=card.id + "-as-" + "-".join(sorted(generations)), costume_skill=None, generations=generations
    )


def test_the_passive_is_paid_only_under_its_leader(lamy_team):
    members, leaders = lamy_team
    cfg = _cfg()
    off = _bare(leaders["other"], frozenset({"0期生"}))
    on = _bare(leaders["other"], frozenset({"5期生"}))
    b_off = score_with_breakdown(Team(leader=off, members=members), cfg)
    b_on = score_with_breakdown(Team(leader=on, members=members), cfg)
    p_off = next(c for c in b_off.contributions if c.card_id == LAMY and c.slot_kind == "PASSIVE")
    p_on = next(c for c in b_on.contributions if c.card_id == LAMY and c.slot_kind == "PASSIVE")
    assert (p_off.state, p_on.state) == ("gate_not_met", "applied")
    assert p_on.rate == pytest.approx(0.35) and p_on.target_card_ids == (LAMY,)
    lamy = members[0]
    assert b_on.effective_stat_sum - b_off.effective_stat_sum == pytest.approx(0.35 * lamy.stat_sum())
    assert b_on.total_score > b_off.total_score


def test_koyori_supports_her_own_active_under_a_holox_leader(new, lamy_team):
    koyori = new[KOYORI]
    members = (koyori, *OTHERS)
    leader = lamy_team[1]["other"]
    off = _bare(leader, frozenset({"0期生"}))
    on = _bare(leader, frozenset({"holoX"}))
    cfg = _cfg()
    b_on = score_with_breakdown(Team(leader=on, members=members), cfg)
    support = next(c for c in b_on.contributions if c.card_id == KOYORI and c.slot_kind == "PASSIVE")
    assert support.state == "applied" and support.pool == "support"
    assert support.target_card_ids == (KOYORI,)
    assert score_fast(Team(leader=on, members=members), cfg) > score_fast(
        Team(leader=off, members=members), cfg
    )
    chart = _chart()
    s_on = score_song_detailed(members, (on,), chart, cfg)[0].total_score
    s_off = score_song_detailed(members, (off,), chart, cfg)[0].total_score
    assert s_on > s_off


def test_score_card_set_batches_leaders_by_their_gates(lamy_team):
    members, leaders = lamy_team
    cfg = _cfg()
    order = tuple(leaders.values()) + tuple(reversed(tuple(leaders.values())))
    batch = score_card_set(members, order, cfg)
    assert [s.leader_id for s in batch] == [c.id for c in order]
    for leader, got in zip(order, batch, strict=True):
        assert got.total_score == score_card_set(members, (leader,), cfg)[0].total_score
        assert got.total_score == score_fast(Team(leader=leader, members=members), cfg)


@pytest.mark.parametrize("power", ["pool", "overall"])
def test_the_song_scorer_batches_leaders_by_their_gates(lamy_team, power):
    members, leaders = lamy_team
    cfg = _cfg()
    chart = _chart()
    order = tuple(leaders.values())
    deck_power = (lambda ldr: overall_power_for(members, ldr, cfg)) if power == "overall" else None
    batch = score_song_detailed(members, order, chart, cfg, deck_power=deck_power)
    alone = [
        score_song_detailed(members, (leader,), chart, cfg, deck_power=deck_power)[0] for leader in order
    ]
    assert batch == tuple(alone)
    by_name = dict(zip(leaders, batch, strict=True))
    assert by_name["gen5"].deck_power > by_name["other"].deck_power or power == "pool"


def test_a_kept_team_setup_is_not_served_to_a_leader_of_other_gates(lamy_team):
    """`team_setup` holds the member half; a later call whose leaders open other gates must
    build its own, not read the first one's."""
    members, leaders = lamy_team
    cfg = _cfg()
    chart = _chart()
    held: dict = {}
    for name in ("gen5", "other", "self", "holox", "gen5_b", "other"):
        got = score_song_detailed(members, (leaders[name],), chart, cfg, team_setup=held)
        assert got == score_song_detailed(members, (leaders[name],), chart, cfg), name


def test_the_max_and_the_distribution_read_the_leader(lamy_team):
    """Max (`score_team_ceiling`, every ACTIVE fires) and the run law's expectation
    (`run_expected_total`) are the walk's own figures at the row's order, per leader."""
    members, leaders = lamy_team
    cfg = _cfg()
    chart = _chart()
    ceilings = {}
    for name in ("gen5", "other"):
        leader = leaders[name]
        best = score_song_detailed(members, (leader,), chart, cfg)[0]
        team = Team(leader=leader, members=members)
        assert run_expected_total(
            members, leader, chart, cfg, best.member_order, best.deck_power
        ) == pytest.approx(best.total_score, rel=1e-12)
        ceilings[name] = score_team_ceiling(
            team, chart, cfg, best.member_order, deck_power=OverallPower.fixed(best.deck_power)
        )
    assert ceilings["gen5"] > ceilings["other"]


def test_real_charts_score_alike_in_a_batch_and_alone(lamy_team):
    library = load_charts(REPO / "tools/recon/proxy/dumps/charts.json")
    if library is None:
        pytest.skip("no charts.json in this checkout")
    members, leaders = lamy_team
    cfg = _cfg()
    order = tuple(leaders.values())
    for music_id in ("m0001", "m0342", "m0405"):
        chart = library.get(music_id, "EXPERT")
        if chart is None:
            continue
        batch = score_song_detailed(members, order, chart, cfg)
        assert batch == tuple(score_song_detailed(members, (ldr,), chart, cfg)[0] for ldr in order), music_id


def test_lamys_outfit_raises_at_most_two_gen5_members(new):
    """Lamy 0125's outfit (4+ Happy): All Stats UP 50 % to 2 Gen 5 members, plus a Score
    Support rider. Each Gen 5 member raises the score by the same step up to two; a third
    adds nothing."""
    lamy = new[LAMY]
    gen5 = [_card(f"g{i}", f"Happy Gen5 {i}", "5期生", type_="Happy") for i in range(3)]
    others = [_card(f"o{i}", f"Happy Myth {i}", "Myth", type_="Happy") for i in range(5)]
    cfg = _cfg()
    scores = [score_fast(Team(leader=lamy, members=(*gen5[:k], *others[: 5 - k])), cfg) for k in range(4)]
    step = scores[1] - scores[0]
    assert step > 0
    assert scores[2] - scores[1] == pytest.approx(step, rel=1e-9)
    assert scores[3] == scores[2]


def test_the_joint_search_finds_a_team_whose_best_leader_only_a_leader_gate_explains(new):
    """A pool whose best team is Lamy 0125 under the only Gen 5 leader, whose outfit is the
    weakest: the leader model, fitted on the outfits, ranks that leader last on every set,
    and `joint_search.leaders_for` still scores each set holding Lamy under her. The answer
    is the exhaustive optimum, and every score is the exact one."""
    import itertools
    import shutil

    if shutil.which("gcc") is None:
        pytest.skip("no gcc to build the screen")
    web = REPO / "tools/web"
    for extra in (web, web / "kernel"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    import joint_search

    lamy = new[LAMY]
    pool = [
        lamy,
        *(
            dataclasses.replace(
                _card(f"p{i}", f"Pool {i}", generation, type_=type_),
                stats=Stats(performance=8000 + 97 * i, technique=7000 + 53 * i, sense=6000 + 31 * i),
            )
            for i, (generation, type_) in enumerate(
                (
                    ("0期生", "Cute"),
                    ("1期生", "Pure"),
                    ("Myth", "Happy"),
                    ("ID1", "Cute"),
                    ("2期生", "Pure"),
                    ("3期生", "Happy"),
                    ("4期生", "Cute"),
                    ("ReGLOSS", "Pure"),
                )
            )
        ),
    ]
    gen5 = _card("L-gen5", "Leader Gen5", "5期生", outfit="performance")
    gen5 = dataclasses.replace(gen5, costume_skill=dataclasses.replace(gen5.costume_skill, magnitude=60.0))
    leaders = [
        _card("L-a", "Leader A", "0期生", outfit="performance"),
        _card("L-b", "Leader B", "1期生", outfit="technique"),
        _card("L-c", "Leader C", "Myth", outfit="sense"),
        gen5,
    ]
    cfg = _cfg()

    def exact(li: int, s: tuple[int, ...]) -> float:
        return score_fast(Team(leader=leaders[li], members=tuple(pool[i] for i in s)), cfg)

    truth = max(
        (exact(li, s), li, s)
        for li in range(len(leaders))
        for s in itertools.combinations(range(len(pool)), 5)
    )
    assert truth[1] == 3 and 0 in truth[2]  # the premise: Lamy under the Gen 5 leader
    out = joint_search.search(
        pool,
        leaders,
        lambda pairs: [exact(li, s) for li, s in pairs],
        seed=7,
        initial_sets=40,
        step=40,
        leader_samples=1,
        # no polish, climb or diverse pass, which score a set under every leader: only
        # `leaders_for` decides which leaders a set is scored under
        polish=0,
        climb_rounds=0,
        diverse=0,
        gate_repair=0,
    )
    assert out["ranking"][0] == truth
    for value, li, s in out["ranking"]:
        assert value == exact(li, s)


def test_two_leaders_wearing_one_leader_gated_outfit_are_scored_apart():
    """An outfit gated on the leader reads the leader's own generations: two outside leaders
    wearing it, one of Gen 5 and one not, score apart in a batch as they do alone."""
    from hbuilder.domain.card import GateCondition

    outfit = make_skill(
        "COSTUME",
        family="stat_up",
        effect_type="performance",
        magnitude=80.0,
        condition=GateCondition(kind="leader_generation", target="5期生", count=1),
    )
    gen5 = dataclasses.replace(_card("L-g5", "Leader Gen5", "5期生"), costume_skill=outfit)
    other = dataclasses.replace(_card("L-o", "Leader Other", "2期生"), costume_skill=outfit)
    members = (*OTHERS, _card("m-x", "Member X", "3期生"))
    cfg = _cfg()
    for order in ((gen5, other), (other, gen5)):
        batch = score_card_set(members, order, cfg)
        alone = tuple(score_card_set(members, (ldr,), cfg)[0] for ldr in order)
        assert batch == alone
        assert [s.total_score for s in batch] == [
            score_fast(Team(leader=ldr, members=members), cfg) for ldr in order
        ]
    on, off = (score_fast(Team(leader=ldr, members=members), cfg) for ldr in (gen5, other))
    assert on > off


def test_the_joint_search_scores_a_gated_set_under_several_leaders_of_the_generation(new):
    """Leaders of one generation differ in their outfits, and the leader model's ranking of
    them may be wrong: every set holding Lamy 0125 the search scores is scored under the
    best-ranked `GATE_LEADERS_PER_GENERATION` Gen 5 leaders, here all three, whose weak
    outfits the model ranks below the others on every set."""
    import shutil

    if shutil.which("gcc") is None:
        pytest.skip("no gcc to build the screen")
    web = REPO / "tools/web"
    for extra in (web, web / "kernel"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    import joint_search

    assert joint_search.GATE_LEADERS_PER_GENERATION >= 3
    lamy = new[LAMY]
    pool = [
        lamy,
        *(
            dataclasses.replace(
                _card(f"p{i}", f"Pool {i}", generation),
                stats=Stats(performance=8000 + 97 * i, technique=7000 + 53 * i, sense=6000 + 31 * i),
            )
            for i, generation in enumerate(
                ("0期生", "1期生", "Myth", "ID1", "2期生", "3期生", "4期生", "ReGLOSS")
            )
        ),
    ]

    def leader(name: str, generation: str, outfit: str, magnitude: float) -> Card:
        card = _card(f"L-{name}", f"Leader {name}", generation, outfit=outfit)
        return dataclasses.replace(
            card, costume_skill=dataclasses.replace(card.costume_skill, magnitude=magnitude)
        )

    leaders = [
        leader("a", "0期生", "performance", 90.0),
        leader("b", "1期生", "technique", 90.0),
        leader("c", "Myth", "sense", 90.0),
        leader("g1", "5期生", "performance", 40.0),
        leader("g2", "5期生", "technique", 35.0),
        leader("g3", "5期生", "sense", 30.0),
    ]
    gen5 = {3, 4, 5}
    cfg = _cfg()
    scored: dict[tuple[int, ...], set[int]] = {}

    def score_pairs(pairs):
        out = []
        for li, s in pairs:
            scored.setdefault(s, set()).add(li)
            out.append(score_fast(Team(leader=leaders[li], members=tuple(pool[i] for i in s)), cfg))
        return out

    joint_search.search(
        pool,
        leaders,
        score_pairs,
        seed=1,
        initial_sets=15,
        leader_samples=1,
        step=40,
        polish=0,
        neighbours=0,
        climb_rounds=0,
        diverse=0,
        gate_repair=0,
    )
    with_lamy = [s for s in scored if 0 in s]
    assert with_lamy
    for s in with_lamy:
        assert gen5 <= scored[s], (s, sorted(scored[s]))


def test_challenge_live_seeds_a_pinned_gated_card_under_a_leader_that_opens_its_gate(new):
    """The Challenge Live route seeds each roster under its strongest legal leader. With Lamy
    0125 pinned and a stronger leader outside Gen 5, the same members are seeded under the
    strongest Gen 5 leader too, so her PASSIVE is not off in every seed."""
    from types import SimpleNamespace

    web = REPO / "tools/web"
    for extra in (web, web / "kernel"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    import tower_plan

    lamy = new[LAMY]

    def card(n: int, generation: str, total: int) -> Card:
        return dataclasses.replace(
            _card(f"card-{n:05d}-5-uniq-9{n:03d}-00", f"Holomem {n}", generation),
            stats=Stats(performance=total, technique=0, sense=0),
        )

    others = [
        card(n, g, 30000 - 100 * n) for n, g in enumerate(("0期生", "1期生", "Myth", "ID1", "2期生", "3期生"))
    ]
    weak_gen5 = card(40, "5期生", 1000)
    reps = [lamy, *others, weak_gen5]
    filters = tower_plan.ondemand.Filters(require=(LAMY,), no_leader_overlap=True)
    engine = SimpleNamespace(reps=reps)
    seeds = tower_plan._seeds(engine, [SimpleNamespace(bonus_chr_ids=())], filters)
    leaders = [leader for leader, members in seeds if LAMY in members]
    assert leaders[0] == others[0].id  # the strongest legal leader still comes first
    assert weak_gen5.id in leaders
    # without a leader gate among the members, nothing is added
    plain = tower_plan._seeds(
        SimpleNamespace(reps=[*others, weak_gen5]),
        [SimpleNamespace(bonus_chr_ids=())],
        tower_plan.ondemand.Filters(no_leader_overlap=True),
    )
    assert len(plain) == 1


def test_the_two_stage_triage_keeps_the_sets_a_leader_gate_pays_under_its_leader(new):
    """The two-stage triage short-lists sets found under a proxy leader. Eleven cards like
    Lamy 0125 without her PASSIVE and with a little more Sense rank every set holding her
    low under a proxy outside Gen 5; the one Gen 5 leader is still triaged on the sets
    holding her, and the served best team is the exhaustive optimum."""
    import itertools
    import shutil

    if shutil.which("gcc") is None:
        pytest.skip("no gcc to build the screen")
    web = REPO / "tools/web"
    for extra in (web, web / "kernel"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    import two_stage

    lamy = new[LAMY]
    clones = [
        dataclasses.replace(
            lamy,
            id=f"card-{100 + i:05d}-5-uniq-9{i:03d}-00",
            member=f"Clone {i}",
            generations=frozenset({"0期生"}),
            skills=tuple(None if s is not None and s.kind == "PASSIVE" else s for s in lamy.skills),
            stats=dataclasses.replace(lamy.stats, sense=lamy.stats.sense + 100 + i),
        )
        for i in range(11)
    ]
    cards = [lamy, *clones]
    leaders = [_card(f"L{i}", f"Leader {i}", "1期生") for i in range(12)]
    leaders.append(_card("L-gen5", "Leader Gen5", "5期生"))
    proxy = _card("L-proxy", "Leader Proxy", "2期生")
    cfg = _cfg()
    memo: dict = {}

    def exact(leader: Card, s: tuple[int, ...]) -> float:
        key = (leader.id, s)
        if key not in memo:
            memo[key] = score_fast(Team(leader=leader, members=tuple(cards[i] for i in s)), cfg)
        return memo[key]

    out = two_stage.search_song(
        cards, leaders, lambda leader, sets: [exact(leader, s) for s in sets], base_leader=proxy
    )
    truth = max(
        (exact(leader, s), leader.id)
        for leader in leaders
        for s in itertools.combinations(range(len(cards)), 5)
    )
    assert truth[1] == "L-gen5"
    assert out["rows"][0]["best"] == truth[0]


def test_members_first_tiers_give_a_leader_the_sets_whose_leader_gate_she_opens(new):
    """`members_first.candidate_tiers` re-scores, per real leader, the sets that can matter
    to her: with the sets holding Lamy 0125 last in the proxy's order, a Gen 5 leader is
    given the first K of them, and a leader of another generation is not."""
    from hbuilder.solver import members_first as mf

    lamy = new[LAMY]
    pool = [lamy, *OTHERS, *(_card(f"x{i}", f"Extra {i}", "3期生") for i in range(3))]
    tables = mf.tabulate(pool)

    def with_lamy(i: int) -> bool:
        return 0 in tables.flat[5 * i : 5 * i + 5]

    order = sorted(range(tables.n), key=lambda i: (with_lamy(i), i))  # Lamy's sets last
    k = 4
    lamy_sets = [i for i in order if with_lamy(i)][:k]
    gen5 = _card("L-gen5", "Leader Gen5", "5期生")
    other = _card("L-other", "Leader Other", "2期生")
    assert set(lamy_sets) <= set(mf.candidate_indices(order, tables, gen5, k))
    assert not set(lamy_sets) & set(mf.candidate_indices(order, tables, other, k))


@pytest.fixture(scope="module")
def both_team(new):
    """Lamy 0125 and Koyori 0124 together with three members of neither group, and four
    leaders, one per pair of gate readings: Gen 5, holoX, both (a synthetic holomem of the
    two) and neither."""
    members = (new[KOYORI], new[LAMY], *OTHERS[:3])
    leaders = (
        _card("L-gen5", "Leader Gen5", "5期生", outfit="performance"),
        _card("L-holox", "Leader holoX", "holoX", outfit="performance"),
        dataclasses.replace(
            _card("L-both", "Leader Both", "5期生", outfit="performance"),
            generations=frozenset({"5期生", "holoX"}),
        ),
        _card("L-none", "Leader None", "2期生", outfit="performance"),
    )
    return members, leaders


def test_lamy_and_koyori_together_read_four_gate_pairs_and_a_batch_answers_each(both_team):
    """The four leaders read the two gates four different ways, so a batch splits into four
    parts: every batch answers what each leader alone does, in both card-set and song
    scoring (with the Overall Power each leader's gates give), and the four answers differ (a key that merged two readings would fail)."""
    members, leaders = both_team
    assert len({leader_gate_key(members, leader) for leader in leaders}) == 4
    cfg = _cfg()
    chart = _chart()
    for order in (leaders, leaders[::-1], leaders[1:] + leaders[:1]):
        sets = score_card_set(members, order, cfg)
        assert sets == tuple(score_card_set(members, (ldr,), cfg)[0] for ldr in order)
        assert [s.total_score for s in sets] == [
            score_fast(Team(leader=ldr, members=members), cfg) for ldr in order
        ]
        songs = score_song_detailed(members, order, chart, cfg)
        assert songs == tuple(score_song_detailed(members, (ldr,), chart, cfg)[0] for ldr in order)
    totals = [score_song_detailed(members, (ldr,), chart, cfg)[0].total_score for ldr in leaders]
    assert len(set(totals)) == 4
    assert max(totals) == totals[2] and min(totals) == totals[3]  # both gates open, then none


def test_the_distribution_reads_the_leader_and_not_a_member(both_team):
    """`song_distribution` resolves the leader gates on its own leader: with Koyori 0124 (a
    holoX card) first among the members and a leader of each reading, its expected total
    equals the scorer's, at a fixed Overall Power."""
    members, leaders = both_team
    assert members[0].id == KOYORI
    cfg = _cfg()
    chart = _chart()
    power = OverallPower.fixed(30000)
    for leader in leaders:
        best = score_song_detailed(members, (leader,), chart, cfg, deck_power=power)[0]
        got = run_expected_total(members, leader, chart, cfg, best.member_order, best.deck_power)
        assert got == pytest.approx(best.total_score, rel=1e-12), leader.id


@pytest.mark.parametrize("second_holox,costume", [(False, 0), (True, 0), (True, 0.1), (True, 0.25)])
def test_koyori_active_score_support_law(new, second_holox, costume):
    from hbuilder.domain.song_distribution import run_score_distribution
    from hbuilder.domain.song_rank import score_team_at_order

    koyori = new[KOYORI]
    koyori = dataclasses.replace(
        koyori, skills=tuple(s if s and s.kind == "ACTIVE" else None for s in koyori.skills)
    )
    other = make_card(
        "other",
        member="Other",
        generations=frozenset({"holoX" if second_holox else "Myth"}),
        active=make_skill("ACTIVE", magnitude=150.0, duration=18.0, interval=20.0, probability_tier="Medium"),
    )
    special = make_card(
        "special",
        member="Special",
        special=make_skill("SPECIAL", family="score_support", magnitude=80.0, duration=15.0),
    )
    members = (special, koyori, other, make_card("m3", member="M3"), make_card("m4", member="M4"))
    leader = make_card(
        "leader",
        member="Leader",
        generations=frozenset({"holoX"}),
        costume_skill=make_skill("COSTUME", family="score_support", magnitude=100 * costume),
    )
    team = Team(leader=leader, members=members)
    order = tuple(c.id for c in members)
    times = (25.0, 28.0, 37.0)
    chart = SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=t, perfect_permil=1000) for t in times),
        special_cues=(25.0, 50.0, 60.0, 70.0, 80.0),
    )
    cfg = dataclasses.replace(_cfg(), probability_tiers={"High": 0.5, "Medium": 0.25, "Low": 0.1})
    power = 2000.37
    scale = power * 2.3 / len(times)
    law = defaultdict(float)
    expected = [0.0] * len(times)
    for k, other_fires in itertools.product((False, True), repeat=2):
        mass = 0.5 * (0.25 if other_fires else 0.75)
        paid = 0
        for i, t in enumerate(times):
            live = k and 28 <= t < 37
            # the outfit's permanent support and the ACTIVE's own boost add
            boost = costume + (0.15 if live and second_holox else 0.0)
            ratio = max(1.1 if live else 0.0, 1.5 if other_fires else 0.0) * (1 + boost + 0.8)
            expected[i] += mass * ratio
            paid += math.ceil(scale * (1 + ratio))
        law[paid] += mass
    got = run_score_distribution(members, leader, chart, cfg, order, power, keep_law=True)
    assert dict(got["law"]) == dict(law)
    expectation = sum(math.ceil(scale * (1 + ratio)) for ratio in expected)
    assert got["expected_total"] == expectation
    assert score_team_at_order(team, chart, cfg, order, deck_power=OverallPower.fixed(power)) == expectation
    assert score_team_ceiling(team, chart, cfg, order, deck_power=OverallPower.fixed(power)) == max(law)
    assert score_fast(team, cfg) == score_card_set(members, (leader,), cfg)[0].total_score


def _at_bloom(card: Card, bloom: int, **level_1: tuple[float, float | None, float | None]) -> Card:
    """`card` with the skill levels `bloom` buys (`restate_card_skills`). `KIND=(magnitude,
    override magnitude, rider magnitude)` is that slot's level-1 row, which differs from the
    catalogue's level 2 in those magnitudes alone."""
    ladder = {}
    for skill in card.skills:
        if skill is None:
            continue
        magnitude, override, rider = level_1[skill.kind]
        ladder[skill.kind] = {
            1: dataclasses.replace(
                skill,
                magnitude=magnitude,
                override=skill.override
                if override is None
                else dataclasses.replace(skill.override, magnitude=override),
                rider=skill.rider if rider is None else dataclasses.replace(skill.rider, magnitude=rider),
            ),
            2: skill,
        }
    return restate_card_skills(card, bloom, ladder)[0]


def test_koyori_active_support_adds_to_a_score_support_outfit_as_the_game_shows(new, monkeypatch):
    """A run the game displays skill by skill: leader Tokoyami Towa in 0092's outfit (Score
    Support 25 % to all with 2+ Cute) over a board worth 26 % of skill effect-up, members
    Himemori Luna 0121, Shishiro Botan 0093, Takane Lui 0029, Tokoyami Towa 0092 and Koyori
    0124, each card at a bloom whose skill levels are the ones the run plays.

    The game shows Luna's ACTIVE (Score UP 140 %) under her 120 % SPECIAL at +250, and at +264
    while Koyori's ACTIVE is live with its Score Support 10 %: 1.40 x 1.79 = 2.506 and
    1.40 x 1.89 = 2.646, the support being board 0.26 + outfit 0.25 + Botan's PASSIVE to Luna
    0.08 + SPECIAL 1.20, and Koyori's 0.10 on top of them. Were the outfit and Koyori's support
    to compete for one maximum, the display would stay at +250."""
    from hbuilder.domain import board as board_model
    from hbuilder.domain import song
    from hbuilder.inputs import default_paths

    catalogue = {card.id: card for card in load_cards(REPO / default_paths().cards)}
    # the lowest bloom that gives each card the levels the run shows: ACTIVE 2 from bloom 1,
    # SPECIAL 2 from bloom 3, PASSIVE 2 from bloom 4
    luna = _at_bloom(
        catalogue["card-00028-5-uniq-0121-00"],
        1,
        ACTIVE=(115.0, None, None),
        SPECIAL=(60.0, 120.0, None),
        PASSIVE=(13.0, None, 14.0),
    )
    botan = _at_bloom(
        catalogue["card-00032-5-uniq-0093-00"],
        1,
        ACTIVE=(55.0, 105.0, None),
        SPECIAL=(100.0, None, 35.0),
        PASSIVE=(8.0, None, None),
    )
    lui = _at_bloom(
        catalogue["card-00036-5-uniq-0029-00"],
        0,
        ACTIVE=(50.0, 95.0, None),
        SPECIAL=(95.0, None, None),
        PASSIVE=(24.0, None, None),
    )
    towa = _at_bloom(
        catalogue["card-00027-5-uniq-0092-00"],
        3,
        ACTIVE=(55.0, 105.0, None),
        SPECIAL=(100.0, None, 35.0),
        PASSIVE=(32.0, None, None),
    )
    koyori = _at_bloom(
        new[KOYORI], 0, ACTIVE=(95.0, None, 10.0), SPECIAL=(95.0, None, None), PASSIVE=(19.0, None, None)
    )
    assert [s.magnitude for s in luna.skills] == [60.0, 140.0, 13.0]  # SPECIAL, ACTIVE, PASSIVE
    assert [s.magnitude for s in lui.skills] == [95.0, 50.0, 24.0]
    without = dataclasses.replace(
        koyori,
        skills=tuple(
            dataclasses.replace(s, rider=None) if s is not None and s.kind == "ACTIVE" else s
            for s in koyori.skills
        ),
    )
    assert (towa.costume_skill.rider.family, towa.costume_skill.rider.magnitude) == ("score_support", 25.0)
    # the six Score Support nodes of the leader's board, one of them under a Connect of +1500 permil
    red = "skill_tree_effect-live_active_skill_effect_up_permil_up-{}-skill_tree_effect_target-all-set_live_leader"
    board = board_model.board_from_mapping(
        {
            "characters": {
                towa.member: [
                    {"node": node, "effects": [red.format(permil)], "connect_multiplier": connect}
                    for node, permil, connect in (
                        ("R-032", 20, 1.0),
                        ("R-034", 40, 1.0),
                        ("R-049", 40, 2.5),
                        ("R-051", 40, 1.0),
                        ("R-053", 30, 1.0),
                        ("R-061", 30, 1.0),
                    )
                ]
            }
        }
    )
    # every ACTIVE check succeeds: the display is of the skills that fired
    cfg = dataclasses.replace(_cfg(), board=board, active_all_fire=True)
    # one note at 28.5 s: inside Luna's window [22, 29) and Koyori's [28, 37), under the SPECIAL
    # of the first cue
    chart = SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=(ChartNote(time=28.5, perfect_permil=1000),),
        special_cues=(25.0, 50.0, 60.0, 70.0, 80.0),
    )
    power = OverallPower.fixed(10000.0)

    def shown(koyori_card: Card) -> tuple[int, int]:
        members = (luna, botan, lui, towa, koyori_card)
        assert board.skill_effect_up_for(members, towa.member) == pytest.approx(0.26)
        rows: dict = {}
        (score,) = score_song_detailed(members, (towa,), chart, cfg, deck_power=power, note_rows=rows)
        (row,) = rows[towa.id]
        assert row.actives[0] == (luna.id, 1.4, 1.0)  # the ACTIVE the note is paid at
        assert (koyori_card.id, 0.95, 1.0) in row.actives
        assert sorted(row.boosts) == sorted([(luna.id, 1.2), (botan.id, 0.08), (towa.id, 0.25)])
        assert score.total_score == row.expected_value == math.ceil(row.base_value * (1 + row.skill_rate))
        # what the display adds to Luna's 140: the whole percent of 1.40 x support
        return round(1000 * (row.skill_rate - 1.4)) // 10, row.expected_value

    with_support, without_support = shown(koyori), shown(without)
    assert (with_support[0], without_support[0]) == (264, 250)

    # the compiled walk pays the same note: alone, and under the compiled chart step
    kernel_dir = REPO / "tools" / "web" / "kernel"
    if str(kernel_dir) not in sys.path:
        sys.path.insert(0, str(kernel_dir))
    try:
        import notewalk

        notewalk.load()
    except Exception:  # noqa: BLE001
        pytest.skip("no note-walk kernel here")
    answered: list[str] = []

    def recording(kernel):
        def call(*args, **kwargs):
            answer = kernel(*args, **kwargs)
            if answer is not None:
                answered.append(kernel.__name__)
            return answer

        return call

    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", recording(notewalk.walk))
    for chart_kernel, name in ((False, "walk"), (recording(notewalk.score_chart), "score_chart")):
        monkeypatch.setattr(song, "CHART_KERNEL", chart_kernel)
        for koyori_card, (_display, paid) in ((koyori, with_support), (without, without_support)):
            answered.clear()
            (score,) = score_song_detailed(
                (luna, botan, lui, towa, koyori_card), (towa,), chart, cfg, deck_power=power
            )
            assert answered and set(answered) == {name}
            assert score.total_score == paid
