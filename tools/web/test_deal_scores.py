"""The Rating deal scores each chart once per what the chart reads of a placement (`DealScores`): the
same numbers, bit for bit, as every placement scored, and wrong ones as soon as the key lacks a part."""

from __future__ import annotations

import dataclasses
import random

import pytest

PLAN = {
    "level": "account",
    "bloom": "account",
    "sp_training": "account",
    "branches": "GBRY",
    "boards": "plan",
}
CHARTS = ("m0023/EXPERT", "m0073/EXPERT", "m0073/HARD", "m0384/EXPERT", "m0158/EXPERT")
TEAMS, DEALS = 3, 200


@pytest.fixture(scope="module")
def account():
    """`(leaf, its sides, teams)`: random teams of the account's 5-star cards, one of their members a
    singer of the charts where the account has one."""
    import leaf_inputs
    import ondemand

    from hbuilder.solver import parallel_refine as pr

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions(PLAN), "EXPERT")
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
        charts = tuple(library.charts[k] for k in CHARTS)
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    leaf = dataclasses.replace(built["ctx"], charts=charts, refine_activation=False)
    by_holomem: dict = {}
    for card in leaf.cards:
        if card.id.split("-")[2] == "5":
            by_holomem.setdefault(card.id.split("-")[1], card.id)
    if len(by_holomem) < 5:
        pytest.skip("the account has too few 5-star cards")
    rng = random.Random(109)
    sings = {c for chart in charts for c in chart.singers or ()}
    singers = [by_holomem[h] for h in sorted(by_holomem) if "chr-" + h in sings]
    teams = []
    for i in range(TEAMS):
        members = singers[i : i + 1]
        members += rng.sample([c for c in sorted(by_holomem.values()) if c not in members], 5 - len(members))
        teams.append((members[-1], sorted(members)))
    with pr.RefinePool(leaf, workers=1) as pool:
        yield leaf, (pool._by_id, pool._tree_for, pool._budget_for), teams


def _setup(leaf, team, only=None) -> dict:
    """Every node of the members' boards, so that a deal can reach every kind of effect (or their
    sockets and the nodes `only`, `{(holomem's name, node)}`), and a card in the root of the first
    boards off the team."""
    from hbuilder.domain import board_plan as bp

    mine = sorted({"chr-" + c.split("-")[1] for c in (team[0], *team[1])})
    others = [c for c in sorted(leaf.name_by_chr) if c not in mine]
    cards = iter(sorted(leaf.connect_cards))
    team_nodes = {
        c: [
            n
            for n in sorted(leaf.skilltree["models"][bp.model_for_character(leaf.skilltree, c)])
            if only is None or n.startswith("S-") or (leaf.name_by_chr[c], n) in only
        ]
        for c in mine
    }
    return {
        "team": {c: {"nodes": nodes, "slots": {}} for c, nodes in team_nodes.items()},
        "bench_slots": {c: {"S-001": next(cards)} for c in others[:30]},
        "bench_nodes": {c: ["S-001"] for c in others},
    }


def _dealt(monkeypatch, account, team, by_max: bool, spoil=None, only=None) -> list:
    """The Rating's value of `DEALS` random deals, each a few cards from the last, as the deal's walk
    is given it. `spoil(scores)`: what a test takes out of the key."""
    import board_score_input
    import connect_exact

    leaf, side, _teams = account
    values: list = []

    def walk(value, sockets, cards, first, start, home, opened):
        rng = random.Random(7)
        ids = sorted(cards)
        now = dict(first)
        for _ in range(DEALS):
            for _ in range(rng.randrange(1, 4)):
                # most of them into the team's boards, the only ones a card's reach can count on
                socket = rng.choice(sockets if rng.random() < 0.8 else opened)
                now = connect_exact._with_card(now, socket, rng.choice(ids))
            values.append(value(now))
        return first, start, 0

    made = board_score_input.DealScores.__init__

    def init(self, atlas, programs):
        made(self, atlas, programs)
        if spoil is not None:
            spoil(self)

    with monkeypatch.context() as m:
        m.setattr(connect_exact, "_walk", walk)
        m.setattr(board_score_input.DealScores, "__init__", init)
        connect_exact.setup_deal(leaf, *side, team[0], list(team[1]), _setup(leaf, team, only), {}, by_max)
    assert len(values) == DEALS and None not in values
    return values


def _forgetful(scores) -> None:
    """Every placement scored: no key is ever a known one."""

    class Nothing(dict):
        def __contains__(self, key) -> bool:
            return False

    scores._known = [Nothing() for _ in scores.programs]


@pytest.mark.parametrize("by_max", [False, True])
def test_the_scores_kept_are_the_ones_every_placement_gets(account, monkeypatch, by_max):
    import score_batch

    score, asked = score_batch.score, [0]

    def counted(moves):
        asked[0] += len(moves)
        return score(moves)

    monkeypatch.setattr(score_batch, "score", counted)
    for team in account[2]:
        asked[0] = 0
        every, all_asked = _dealt(monkeypatch, account, team, by_max, _forgetful), asked[0]
        asked[0] = 0
        assert _dealt(monkeypatch, account, team, by_max) == every
        assert asked[0] < all_asked
        # with a memory of a few scores, started again and again
        monkeypatch.setattr("board_score_input.DealScores.MOST", 3)
        assert _dealt(monkeypatch, account, team, by_max) == every
        monkeypatch.undo()
        monkeypatch.setattr(score_batch, "score", counted)


def _nothing_read(scores) -> None:
    """The key without any node: no socket is told from another."""
    scores._seen = [(at[:0], row[:0], seen[:0]) for at, row, seen in scores._seen]


def _one_permil(scores) -> None:
    """The key with the reach of each card alone, not its permil."""
    layout, first = scores.atlas.layout, {}
    for card, i in scores.atlas.cards.items():
        scores._kind[card] = first.setdefault(layout.shape[i], scores._kind[card])


def _one_chart(scores) -> None:
    """One memory for every chart."""
    scores._known = [scores._known[0]] * len(scores.programs)
    scores._seen = [scores._seen[0]] * len(scores.programs)


@pytest.mark.parametrize("spoil", [_one_permil, _one_chart, _nothing_read])
def test_a_key_without_the_permil_the_chart_or_the_nodes_gives_wrong_scores(account, monkeypatch, spoil):
    """Otherwise the test above would not see the part missing."""
    team = account[2][0]
    assert _dealt(monkeypatch, account, team, False, spoil) != _dealt(
        monkeypatch, account, team, False, _forgetful
    )


# what a board's node can do for a score, each read by the program on its own
EFFECTS = {
    "a stat": lambda e: e.kind in ("stat", "rate"),
    "the song bonus": lambda e: e.kind == "song_score_bonus",
    "a member's cooldown": lambda e: e.kind == "cooldown_shorten",
    "a member's activation rate": lambda e: e.kind == "activation_rate_up" and e.scope == "member",
    "the leader's activation rate": lambda e: e.kind == "activation_rate_up" and e.scope == "leader",
    "the skill effect": lambda e: e.kind == "skill_effect_up",
}


@pytest.mark.parametrize("effect", EFFECTS)
def test_every_kind_of_node_is_in_the_key(account, monkeypatch, effect):
    """On boards that hold nodes of one kind alone the deals move the score, and the scores kept are
    still every placement's: a program that forgot to say it reads them would keep one score."""
    import board_score_input

    leaf, side, teams = account
    # cards of a wide reach: some of these nodes are out of the reach of every card of today
    wide = {
        area: [(x, y) for x in range(-r, r + 1) for y in range(-r, r + 1)]
        for r, area in enumerate(sorted(leaf.skilltree["extents"]), 4)
    }
    leaf = dataclasses.replace(leaf, skilltree={**leaf.skilltree, "extents": wide})
    account = leaf, side, teams
    held: dict = {}
    made = board_score_input.DealScores.__init__

    def init(self, atlas, programs):
        made(self, atlas, programs)
        for part in programs[0]._parts:
            held.update(zip(part.keys, part._node_effects))

    moved = False
    for team in teams:
        held.clear()
        with monkeypatch.context() as m:
            m.setattr(board_score_input.DealScores, "__init__", init)
            _dealt(monkeypatch, account, team, False)
        only = {k for k, effects in held.items() if any(map(EFFECTS[effect], effects))}
        every = _dealt(monkeypatch, account, team, False, _forgetful, only)
        assert _dealt(monkeypatch, account, team, False, None, only) == every
        moved |= len(set(every)) > 1
    assert moved, "no deal moves the score: the case proves nothing"
