"""`GET /api/holowork`: lineups for the free slots, the wait-or-start choice and the near
achievement steps, on synthetic data held in memory."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from hbweb import config
from hbweb import holowork as route

from hbuilder.domain import holowork as hw

REFRESH = Path(__file__).resolve().parent.parent / "refresh"
if str(REFRESH) not in sys.path:
    sys.path.insert(0, str(REFRESH))

import holowork_log  # noqa: E402 -- the refresh's writer builds the state the route reads

HOUR = hw.HOUR_MS
ACCT = "acct-x"  # the account the snapshot read (`account_snapshot.identify`)
# 10:00 JST: the last change was at 05:00, the next is at 11:00
NOW = 1_797_382_800_000
LAST_CHANGE = hw.last_refresh_ms(NOW)

GREEN = "work-slot-3-grp-holox-facility-lv05-rank_05-item-skill_tree_allmember"
YELLOW = "work-slot-3-grp-holox-facility-lv05-rank_05-item-skill_tree_content"
RED = "work-slot-1-grp-holox-facility-lv03-rank_03-item-skill_tree_leader"
BLUE = "work-slot-1-grp-holox-facility-lv03-rank_03-item-skill_tree_card"
GAMING = "work-slot-2-grp-holox-facility-lv03-rank_03-item-card_level_up"
CHAT = "work-slot-4-grp-holox-facility-lv02-rank_02-item-card_limit_break-attribute_1"


def _work(wid: str, stars: int, minutes: int, group: str, rewards: list[tuple[str, int]]) -> dict:
    return {
        "data": {
            "id": wid,
            "difficulty": stars,
            "requiredMinutes": minutes,
            "bonusCharacterIds": ["chr-00060", "chr-00061"],
            "characterBonusCoefficientPermilUp": 100,
            "workEvaluationRankGroupId": group,
            "obtainableRewards": [{"resourceId": i, "quantity": str(q)} for i, q in rewards],
        }
    }


def _ranks(group: str, c: int, b: int, a: int, s: int) -> list[dict]:
    return [
        {
            "data": {
                "groupId": group,
                "type": f"WorkEvaluationRankType_WORK_EVALUATION_RANK_TYPE_{k}",
                "threshold": str(v),
            }
        }
        for k, v in (("C", c), ("B", b), ("A", a), ("S", s))
    ]


OFFERS = hw.parse_offers(
    [
        _work(GREEN, 5, 600, "r3", [("item-skill_tree_allmember-1", 7), ("item-skill_tree_allmember-1", 23)]),
        _work(YELLOW, 5, 600, "r3", [("item-skill_tree_content-1", 7), ("item-skill_tree_content-1", 23)]),
        _work(RED, 3, 480, "r1", [("item-skill_tree_leader-1", 6), ("item-skill_tree_leader-1", 19)]),
        _work(BLUE, 3, 480, "r1", [("item-skill_tree_card-1", 6), ("item-skill_tree_card-1", 19)]),
        _work(GAMING, 3, 480, "r2", [("item-card_level_up", 1000), ("item-card_level_up", 3000)]),
        _work(
            CHAT,
            2,
            600,
            "r4",
            [("item-card_limit_break-attribute_1-1", 2), ("item-card_limit_break-attribute_1-1", 8)],
        ),
    ]
)
THRESHOLDS = hw.parse_thresholds(
    _ranks("r3", 68500, 97500, 113500, 158000)
    + _ranks("r1", 41500, 46500, 54000, 64000)
    + _ranks("r2", 41500, 46500, 54000, 64000)
    + _ranks("r4", 41500, 50500, 64000, 73500)
)


def _split(total: int) -> tuple[int, int, int]:
    return (total // 3, total // 3, total - 2 * (total // 3))


# twelve holomems: chr-00050..61, one card each, 30k to 41k power (their stats with no board
# bonus, no Memory Bonus and no Member Power-Up)
CARDS = [
    {
        "id": f"card-000{50 + i}-4-uniq-0000-00",
        "total": 30_000 + 1_000 * i,
        **dict(zip(("stat3", "stat4", "stat5"), _split(30_000 + 1_000 * i), strict=True)),
        "account": ACCT,
    }
    for i in range(12)
]
LEVEL = 40
# what every snapshot of the account carries: its name and its cards with their levels
IDENT = {"_account": ACCT, "cards": [{"card_id": c["id"], "level": LEVEL} for c in CARDS]}


def _power(cards=CARDS, *, board: bool = True, memory: int | None = 0, power_up: int | None = 0):
    """What the cards' power needs: each card's stats summing to its `total`, the boards adding
    nothing (or no boards' file)."""
    stats = {c["id"]: _split(c["total"]) for c in cards}
    return route.PowerInputs(
        stats=stats,
        terms={cid: ({}, {}) for cid in stats} if board else None,
        memory_permil=memory,
        power_up_permyriad=power_up,
    )


NODES = {
    "Y-010": {"e": {"t": "Work", "v": 40, "tgt": "skill_tree_character-work-item-item-skill_tree_card-1"}},
    "Y-013": {"e": {"t": "Work", "v": 80, "tgt": "skill_tree_character-work-item-item-skill_tree_card-1"}},
}
SKILLTREE = {
    "nodes": NODES,
    "members": [{"chr": f"chr-000{50 + i}", "name": f"Member {50 + i}"} for i in range(12)],
}
# chr-00050 and chr-00051 (the two weakest) carry cube nodes
SNAPSHOT = {
    **IDENT,
    "boards": [
        {"character_id": "chr-00050", "released_ids": ["Y-010", "Y-013"]},
        {"character_id": "chr-00051", "released_ids": ["Y-010"]},
    ],
    "missions": [{"mission_id": "mission-achievement-chr-00052-increment_work_finish_count", "progress": 49}],
}
MISSIONS = [
    {
        "data": {
            "missionId": "mission-achievement-chr-00052-increment_work_finish_count",
            "threshold": str(t),
            "rewards": [{"resourceId": "item-skill_tree_allmember-1", "quantity": str(q)}],
        }
    }
    for t, q in ((30, 30), (50, 30), (100, 30))
]


def _state(
    *,
    gaming_working: bool = True,
    stale_chat: bool = True,
    gaming_end: int = NOW + 3 * HOUR,
    gaming_card: str = "card-00061-4-uniq-0000-00",
) -> dict:
    slots = [
        {"work_slot_number": 1, "work_id": RED, "last_updated_time": LAST_CHANGE + 60_000},
        {"work_slot_number": 3, "work_id": YELLOW, "last_updated_time": LAST_CHANGE + 60_000},
        {
            "work_slot_number": 4,
            "work_id": CHAT,
            "last_updated_time": LAST_CHANGE - HOUR if stale_chat else LAST_CHANGE + 1,
        },
    ]
    if gaming_working:
        slots.append(
            {
                "work_slot_number": 2,
                "work_id": GAMING,
                "last_updated_time": LAST_CHANGE - 2 * HOUR,
                "end_time": gaming_end,
                "card_ids": [gaming_card],
            }
        )
    # the `User/Get` rows go through the refresh's writer, so the route reads its real format
    doc = holowork_log.merge(None, holowork_log.normalise_slots(slots), [], "2026-12-16T08:00:00+09:00")
    return {**doc, "account": ACCT}


def _build(weights: str = "green", **kw) -> dict:
    holowork_plan = pytest.importorskip("holowork_plan")
    pytest.importorskip("highspy")
    args = dict(
        now_ms=NOW,
        weights=hw.parse_weights(weights),
        state=_state(),
        offers=OFFERS,
        thresholds=THRESHOLDS,
        card_params=CARDS,
        snapshot=SNAPSHOT,
        skilltree=SKILLTREE,
        mission_rows=MISSIONS,
        solve=holowork_plan.assign,
    )
    args.update(kw)
    args.setdefault("power", _power(args["card_params"]))
    return route.build(**args)


def _slot(doc: dict, n: int) -> dict:
    return next(s for s in doc["slots"] if s["slot"] == n)


def test_no_holowork_read_names_the_refresh():
    doc = route.build(
        now_ms=NOW,
        weights={"green": 1.0},
        state=None,
        offers={},
        thresholds={},
        card_params=[],
        snapshot=IDENT,
        skilltree={},
        mission_rows=[],
    )
    assert doc == {"available": False, "reason": "No Holowork data yet: run Refresh."}


def test_a_holowork_read_of_another_account_is_not_shown():
    doc = _build(snapshot={**SNAPSHOT, "_account": "acct-y"})
    assert doc == {"available": False, "reason": "The Holowork data is another account's: run Refresh."}
    assert _build()["available"] is True
    empty = holowork_log.merge(None, [], [], "2026-12-16T08:00:00+09:00")
    doc = _build(state={**empty, "account": ACCT})
    assert doc == {"available": False, "reason": "This account has no Holowork slots yet."}


def test_without_an_identified_account_nothing_is_shown():
    """Two reads that name no account are nobody's: neither is attributed nor planned."""
    unnamed = {k: v for k, v in SNAPSHOT.items() if k != "_account"}
    state = {k: v for k, v in _state().items() if k != "account"}
    doc = _build(snapshot=unnamed, state=state)
    assert doc == {"available": False, "reason": "The account is not identified yet: run Refresh."}


def test_card_parameters_of_another_account_are_not_planned_with():
    """The snapshot and the Holowork read are this account's (one card); the parameters are
    another account's eleven cards, as after a refresh whose `Card/GetParameters` failed."""
    mine = {**IDENT, "cards": [{"card_id": CARDS[0]["id"]}]}
    theirs = [{**c, "account": "acct-y"} for c in CARDS]
    # without the boards' file the power comes from the parameters
    doc = _build(snapshot={**SNAPSHOT, **mine}, card_params=theirs, power=_power(board=False))
    assert "Card power: run Refresh." in doc["missing"]
    assert all(_slot(doc, n)["team"] == [] for n in (1, 3))
    # this account's stamp on a card its snapshot does not hold is not enough either
    doc = _build(snapshot={**SNAPSHOT, **mine}, card_params=CARDS[1:], power=_power(board=False))
    assert "Card power: run Refresh." in doc["missing"]
    assert all(_slot(doc, n)["team"] == [] for n in (1, 3))


def test_slot_states():
    doc = _build()
    assert _slot(doc, 2)["status"] == "working"
    assert _slot(doc, 4)["status"] == "stale" and _slot(doc, 4)["team"] == []
    assert _slot(doc, 1)["status"] == "free" and _slot(doc, 3)["status"] == "free"
    assert doc["next_change_ms"] == LAST_CHANGE + 6 * HOUR


def test_free_slots_get_distinct_holomems_and_the_working_one_is_kept_out():
    doc = _build()
    used = [m["chr"] for n in (1, 3) for m in _slot(doc, n)["team"]]
    assert len(used) == len(set(used))
    assert all(len(_slot(doc, n)["team"]) <= 5 for n in (1, 3))
    assert "chr-00061" not in used  # working in slot 2
    assert [m["chr"] for m in _slot(doc, 2)["team"]] == ["chr-00061"]


def test_the_cube_slots_reach_s_and_take_the_node_carriers():
    doc = _build()
    rec, sing = _slot(doc, 3), _slot(doc, 1)
    assert rec["rank"] == "S" and rec["power"] >= 158000
    assert sing["rank"] == "S" and sing["power"] >= 64000
    carriers = {m["chr"] for n in (1, 3) for m in _slot(doc, n)["team"] if m["cube_permil"]}
    assert carriers == {"chr-00050", "chr-00051"}


def test_the_cube_bonus_shows_only_on_slots_that_pay_cubes():
    state = _state()
    gaming = next(s for s in state["slots"] if s["slot"] == 2)
    gaming["card_ids"] = ["card-00050-4-uniq-0000-00"]  # a cube node carrier, on training material
    doc = _build(state=state)
    assert [m["cube_permil"] for m in _slot(doc, 2)["team"]] == [0]


def test_a_prime_member_raises_the_whole_teams_power_by_ten_percent():
    doc = _build()
    for n in (1, 3):
        slot = _slot(doc, n)
        cards = [m["power"] for m in slot["team"]]
        primes = sum(m["prime"] for m in slot["team"])
        assert slot["power"] == hw.team_power(cards, primes, 100)
    members = [m for n in (1, 3) for m in _slot(doc, n)["team"]]
    prime = [m for m in members if m["prime"]]
    assert prime and all(m["chr"] == "chr-00060" for m in prime)
    # a member shows its card's power; the Prime bonus is the team's
    assert prime[0]["power"] == 41_000 - 1_000


def test_a_card_without_its_stats_has_no_power():
    doc = _build(power=_power([]))
    assert "Card power: run Refresh." in doc["missing"]
    assert all(_slot(doc, n)["team"] == [] for n in (1, 3))
    assert _build(power=None)["missing"][0] == "Card power: run Refresh."


@pytest.mark.parametrize(
    ("memory", "power_up", "note"),
    [
        (None, 0, "Memory Bonus: set the posters in Collection."),
        (0, None, "Member Power-Up: set it in Collection."),
    ],
)
def test_without_the_account_bonuses_no_power_is_made_up(memory, power_up, note):
    doc = _build(power=_power(memory=memory, power_up=power_up))
    assert note in doc["missing"]
    assert all(_slot(doc, n)["team"] == [] for n in (1, 3))
    assert "rank" not in _slot(doc, 1)


def test_the_cards_power_is_the_exact_formula_and_unrounded():
    card = CARDS[0]["id"]
    terms = {card: ({"performance": 50.0}, {"sense": 0.02})}
    inputs = route.PowerInputs({card: (1_234, 2_003, 1_500)}, terms, 64, 500)
    power, approximate, notes = route.card_powers(inputs, [], {card})
    assert power == {card: hw.card_work_power((1_234, 2_003, 1_500), *terms[card], 64, 500)}
    assert approximate == set() and notes == []


def test_without_the_boards_file_the_power_is_estimated_and_says_so():
    doc = _build(power=_power(board=False))
    assert "Holomem Board file missing: power estimated. Run Refresh." in doc["missing"]
    rec = _slot(doc, 3)
    assert rec["team"] and all(m["estimated"] for m in rec["team"]) and rec["power_estimated"] is True
    assert "power_estimated" not in _slot(_build(), 3)
    assert not any(m["estimated"] for m in _slot(_build(), 3)["team"])


# a made-up level curve: two cards of one group, 4 permyriad of Member Power-Up at level 20
CURVE = {
    "level_mult": {"g": {"20": 1000, "40": 1500}},
    "bloom_permil_by_group": {"p": [0, 0, 50, 50, 50, 150]},
    "cards": {
        c["id"]: {"level_group": "g", "potential_group": "p", "ratio_permil": [300, 400, 300]}
        for c in CARDS[:2]
    },
    "power_up_permyriad": {"g": {"20": 4, "40": 6}},
}


def _levels():
    from hbuilder.domain.collection import stat_basis_from_mapping  # noqa: PLC0415

    return stat_basis_from_mapping(CURVE)


def _bonuses(power_up: int | None = None, *, auto: bool = False):
    from hbuilder.domain.collection import AccountBonuses  # noqa: PLC0415

    return AccountBonuses(posters=0, power_up_permyriad=power_up, power_up_permyriad_is_auto=auto)


SNAP20 = {"cards": [{"card_id": c["id"], "level": 20} for c in CARDS[:2]]}


def test_a_board_whose_connect_levels_are_an_upper_bound_gives_estimated_power():
    inputs = route.resolve_power_inputs(
        SNAP20, _levels(), _bonuses(0), lambda _cid: ({}, {}), board_upper_bound=True
    )
    assert inputs.estimated == (route.UPPER_BOUND_NOTE,)
    power, approximate, notes = route.card_powers(inputs, [], {c["id"] for c in CARDS[:2]})
    assert len(power) == 2 and approximate == set(power) and route.UPPER_BOUND_NOTE in notes
    exact = route.resolve_power_inputs(SNAP20, _levels(), _bonuses(0), lambda _cid: ({}, {}))
    assert exact.estimated == () and route.card_powers(exact, [], set(power))[1] == set()


def test_the_boards_files_basis_reaches_the_power(tmp_path, monkeypatch):
    board = tmp_path / "board.json"
    board.write_text(json.dumps({"basis": "upper-bound", "characters": {}}), encoding="utf-8")
    for name in ("CURVE_PATH", "CARDS_PATH", "OWNED_PATH"):
        monkeypatch.setattr(config, name, tmp_path / f"absent-{name}.json")
    monkeypatch.setattr(config, "BOARD_PATH", board)
    assert route.power_inputs(SNAP20).estimated == (route.UPPER_BOUND_NOTE,)
    board.write_text(json.dumps({"basis": "actual", "characters": {}}), encoding="utf-8")
    assert route.power_inputs(SNAP20).estimated == ()


def test_an_automatic_power_up_is_what_the_snapshots_cards_earn():
    """The collection's own derivation counts the cards in owned.json; the server counts the
    account's cards at their levels, which is the snapshot."""
    owned_stale = _bonuses(0, auto=True)  # owned.json without the cards: 0 derived
    inputs = route.resolve_power_inputs(SNAP20, _levels(), owned_stale, lambda _cid: ({}, {}))
    assert inputs.power_up_permyriad == 8 and inputs.estimated == ()
    at40 = {"cards": [{"card_id": CARDS[0]["id"], "level": 40}, {"card_id": CARDS[1]["id"], "level": 20}]}
    assert route.resolve_power_inputs(at40, _levels(), owned_stale, None).power_up_permyriad == 10
    # a typed Power-Up is the player's statement and stays
    assert route.resolve_power_inputs(SNAP20, _levels(), _bonuses(557), None).power_up_permyriad == 557


def test_an_automatic_power_up_without_every_cards_level_is_an_estimate():
    snapshot = {"cards": [*SNAP20["cards"], {"card_id": "card-unknown-to-the-curve", "level": 20}]}
    inputs = route.resolve_power_inputs(snapshot, _levels(), _bonuses(None, auto=True), lambda _cid: ({}, {}))
    assert inputs.power_up_permyriad == 8 and inputs.estimated == (route.PARTIAL_POWER_UP_NOTE,)
    power, approximate, _notes = route.card_powers(inputs, [], {c["id"] for c in CARDS[:2]})
    assert approximate == set(power) and len(power) == 2
    assert (
        route.resolve_power_inputs(snapshot, None, _bonuses(None, auto=True), None).power_up_permyriad is None
    )


def test_a_level_the_curve_does_not_list_leaves_the_power_up_an_estimate():
    """The curve lists levels 20 and 40: a card at 41 earns an unknown share, not nothing."""
    snapshot = {"cards": [{"card_id": CARDS[0]["id"], "level": 20}, {"card_id": CARDS[1]["id"], "level": 41}]}
    assert route.snapshot_power_up(_levels(), snapshot) == (4, False)
    inputs = route.resolve_power_inputs(snapshot, _levels(), _bonuses(None, auto=True), lambda _cid: ({}, {}))
    assert inputs.power_up_permyriad == 4 and inputs.estimated == (route.PARTIAL_POWER_UP_NOTE,)
    power, approximate, notes = route.card_powers(inputs, [], {c["id"] for c in CARDS[:2]})
    assert power and approximate == set(power) and route.PARTIAL_POWER_UP_NOTE in notes
    assert route.snapshot_power_up(_levels(), SNAP20) == (8, True)


def test_a_yellow_offer_with_a_green_objective_is_left_for_the_change():
    doc = _build()
    choice = _slot(doc, 3)["choice"]
    assert choice["advice"] == "wait" and choice["here"] == 0 and choice["other_colour"] == "green"
    assert choice["next_change_ms"] == LAST_CHANGE + 6 * HOUR
    # the same yellow is what a yellow objective wants
    assert _slot(_build("yellow"), 3)["choice"]["advice"] == "start"


def test_a_near_achievement_step_is_listed_and_placed():
    doc = _build()
    (m,) = doc["milestones"]
    assert (m["chr"], m["progress"], m["threshold"], m["remaining"]) == ("chr-00052", 49, 50, 1)
    assert m["slot"] in (1, 3)


def test_start_or_wait_is_weighed_to_the_end_of_a_work_started_at_the_next_change():
    """No chance nor return time to set: Recording's ten-hour offer is weighed until 11:00 + 10 h,
    and a slot with nothing to wait for is simply started."""
    doc = _build()
    choice = _slot(doc, 3)["choice"]
    assert choice["until_ms"] == LAST_CHANGE + 6 * HOUR + 10 * HOUR and choice["hours"] == 10
    assert not {"p_green", "visit_hours", "assumptions"} & set(doc)
    # Singing's red against blue is a choice too; a slot of one colour only starts
    one_colour = {k: v for k, v in OFFERS.items() if k != BLUE}
    assert _slot(_build("red", offers=one_colour), 1)["choice"] == {"advice": "start"}


def test_route_without_data_answers_available_false(web_base, monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOT_PATH", Path("Z:/no/such/account_snapshot_main.json"))
    with urllib.request.urlopen(f"{web_base}/api/holowork?objective=yellow", timeout=30) as r:
        doc = json.loads(r.read())
    assert doc["available"] is False and "Refresh" in doc["reason"]


def test_holowork_page_is_served(web_base):
    with urllib.request.urlopen(f"{web_base}/holowork", timeout=30) as r:
        html = r.read().decode("utf8")
    assert '<nav class="rail" data-page="holowork">' in html and "/hw-app.js" in html


def test_a_slot_offering_the_unwanted_colour_is_planned_for_the_wanted_one():
    doc = _build()
    assert _slot(doc, 3)["planned_for"] == "green"
    assert "planned_for" not in _slot(_build("yellow"), 3)
    assert doc["last_change_ms"] == LAST_CHANGE


def test_milestones_count_only_owned_holomems():
    snapshot = dict(SNAPSHOT)
    snapshot["missions"] = SNAPSHOT["missions"] + [
        {"mission_id": "mission-achievement-chr-09999-increment_work_finish_count", "progress": 49}
    ]
    missions = MISSIONS + [
        {
            "data": {
                "missionId": "mission-achievement-chr-09999-increment_work_finish_count",
                "threshold": "50",
                "rewards": [{"resourceId": "item-skill_tree_allmember-1", "quantity": "30"}],
            }
        }
    ]
    doc = _build(snapshot=snapshot, mission_rows=missions)
    assert [m["chr"] for m in doc["milestones"]] == ["chr-00052"]


def test_every_owned_holomems_next_achievement_step_is_listed_beside_the_near_ones():
    def steps(chr_id: str, *pairs: tuple[int, int]) -> list[dict]:
        mission = f"mission-achievement-{chr_id}-increment_work_finish_count"
        return [
            {
                "data": {
                    "missionId": mission,
                    "threshold": str(t),
                    "rewards": [{"resourceId": "item-skill_tree_allmember-1", "quantity": str(q)}],
                }
            }
            for t, q in pairs
        ]

    snapshot = dict(SNAPSHOT)
    snapshot["missions"] = SNAPSHOT["missions"] + [
        {"mission_id": "mission-achievement-chr-00061-increment_work_finish_count", "progress": 2}
    ]
    # chr-00061 works in Gaming; chr-00053 has no progress row (no work finished)
    missions = MISSIONS + steps("chr-00061", (1, 20), (5, 20)) + steps("chr-00053", (1, 20))
    doc = _build(snapshot=snapshot, mission_rows=missions)
    # the near list leaves out the one at work
    assert {m["chr"] for m in doc["milestones"]} == {"chr-00052", "chr-00053"}
    got = {m["chr"]: m for m in doc["achievements"]}
    assert set(got) == {"chr-00052", "chr-00053", "chr-00061"}
    new, busy = got["chr-00053"], got["chr-00061"]
    assert (new["progress"], new["threshold"], new["working"]) == (0, 1, False)
    assert (busy["remaining"], busy["working"], busy["slot"]) == (3, True, None)
    assert [(r["item"], r["quantity"]) for r in busy["rewards"]] == [("item-skill_tree_allmember-1", 20)]
    # the near list holds the same entries, without the at-work flag
    for near in doc["milestones"]:
        assert {**near, "working": False} == got[near["chr"]]


def test_item_names_drop_the_item_prefix():
    lang = {"la-item-skill_tree_allmember-1-name": "Green Cube"}
    assert route._item_name(lang, "item-skill_tree_allmember-1") == "Green Cube"
    assert route._item_name(lang, "item-unknown") == "item-unknown"


def test_an_impossible_colour_keeps_no_holomems(monkeypatch):
    """Were green never to come (p = 0): Recording keeps its yellow offer and no lineup waits for
    green, so the red Singing offer gets the strong holomems and reaches S (19 red Cubes)."""
    monkeypatch.setattr(hw, "P_GOOD", 0.0)
    doc = _build(
        "green:4,red:1",
        card_params=CARDS[-5:],
        state=_state(gaming_working=False),
        snapshot={**IDENT, "boards": [], "missions": []},
        mission_rows=[],
    )
    sing, rec = _slot(doc, 1), _slot(doc, 3)
    assert "planned_for" not in rec
    assert sing["rank"] == "S"
    assert {r["item"]: r["quantity"] for r in sing["rewards"]}["item-skill_tree_leader-1"] == 19


def test_a_possible_colour_worth_waiting_for_keeps_its_holomems():
    doc = _build("green:4,red:1", card_params=CARDS[-5:], state=_state(gaming_working=False))
    rec = _slot(doc, 3)
    assert rec["planned_for"] == "green" and rec["choice"]["advice"] == "wait" and rec["team"]


def test_without_the_rank_thresholds_no_rank_nor_lineup_is_made_up(monkeypatch):
    doc = _build(thresholds={})
    assert doc["available"] is True
    for n in (1, 2, 3):
        s = _slot(doc, n)
        assert "rank" not in s and "rewards" not in s and "choice" not in s
    assert _slot(doc, 1)["team"] == [] and _slot(doc, 3)["team"] == []
    assert all(_slot(doc, n)["missing"] for n in (1, 2, 3))
    fix = route.config.FULL_REFRESH  # the page's Refresh reads the account only
    assert f"Game data missing (main_WorkEvaluationRank.json): run {fix}." in doc["missing"]
    monkeypatch.setenv("HB_APP_MODE", "1")
    doc = _build(thresholds={})
    assert (
        "Game data missing (main_WorkEvaluationRank.json): restart the app to download it." in doc["missing"]
    )


def test_an_offer_whose_threshold_group_is_missing_gets_no_lineup():
    doc = _build(thresholds={k: v for k, v in THRESHOLDS.items() if k != "r1"})
    sing, rec = _slot(doc, 1), _slot(doc, 3)
    assert "rank" not in sing and sing["team"] == [] and sing["missing"]
    assert rec["team"] and rec["rank"] and "missing" not in rec


def test_board_progress_comes_from_the_account_only():
    """A snapshot without boards gets no node bonus from anywhere else (the content's own
    `skilltree.json` names another account's nodes): no lineup, and the datum is named."""
    other = {**SKILLTREE, "unlocked": {"chr-00060": ["Y-010", "Y-013"], "chr-00059": ["Y-013"]}}
    doc = _build(snapshot={**IDENT, "missions": []}, skilltree=other)
    assert all(not m["cube_permil"] for s in doc["slots"] for m in s["team"])
    assert _slot(doc, 1)["team"] == [] and _slot(doc, 3)["team"] == []
    assert "Holomem Board progress: run Refresh." in doc["missing"]
    # with the account's boards read, an account without nodes has no bonus
    doc = _build(snapshot={**IDENT, "boards": [], "missions": []}, skilltree=other)
    assert doc["missing"] == [] and _slot(doc, 1)["team"]
    assert all(m["cube_permil"] == 0 for s in doc["slots"] for m in s["team"])


def test_without_card_power_or_achievements_the_missing_datum_is_named():
    doc = _build(card_params=[])
    assert "Card power: run Refresh." in doc["missing"] and _slot(doc, 3)["team"] == []
    doc = _build(snapshot={**IDENT, "boards": SNAPSHOT["boards"]})
    assert "Achievement progress: run Refresh." in doc["missing"] and doc["milestones"] == []


def _one_card(weights: str) -> dict:
    """10:00 JST, one holomem, Singing red and Recording yellow free, green and red as likely as
    yellow and blue at the next change (11:00)."""
    return _build(
        weights,
        card_params=CARDS[-1:],
        state=_state(gaming_working=False),
        snapshot={**IDENT, "boards": [], "missions": []},
        mission_rows=[],
    )


def test_a_slot_the_first_plan_leaves_empty_can_still_wait_for_its_colour():
    """Green is worth 100 and red 1: the one holomem would bring 10 in red now, and 700 in the
    green that comes at 11:00. It is kept for green."""
    doc = _one_card("green:100,red:1")
    sing, rec = _slot(doc, 1), _slot(doc, 3)
    assert sing["team"] == [] and rec["planned_for"] == "green"
    assert [m["chr"] for m in rec["team"]] == ["chr-00061"]
    assert rec["choice"]["advice"] == "wait" and rec["choice"]["other"] == 700


def test_a_colour_not_worth_waiting_for_leaves_the_holomem_where_it_pays():
    doc = _one_card("green:1,red:100")
    sing, rec = _slot(doc, 1), _slot(doc, 3)
    assert [m["chr"] for m in sing["team"]] == ["chr-00061"] and sing["rank"]
    assert rec["team"] == [] and "planned_for" not in rec


def test_a_working_slot_shows_no_figure_its_inputs_do_not_give():
    """Gaming works with chr-00061: without its card's power, no power, rank or reward; the
    members and the end time stay."""
    doc = _build(card_params=[])
    gaming = _slot(doc, 2)
    assert [m["chr"] for m in gaming["team"]] == ["chr-00061"] and gaming["team"][0]["power"] is None
    assert gaming["end_ms"] and gaming["missing"] == "Card power missing."
    assert not {"power", "rank", "rewards", "value"} & set(gaming)


def test_without_the_boards_a_reward_a_node_can_raise_is_left_out():
    state = _state()
    rec = next(s for s in state["slots"] if s["slot"] == 3)
    rec.update({"end_time": NOW + 3 * HOUR, "card_ids": ["card-00050-4-uniq-0000-00"]})
    doc = _build(state=state, snapshot={**IDENT, "missions": []})
    working = _slot(doc, 3)
    assert working["status"] == "working" and working["rank"] == "D" and working["power"] == 30_000
    assert "rewards" not in working and working["missing"] == "Board bonus missing."
    assert working["team"][0]["cube_permil"] is None
    # Gaming's Lesson Pt has nodes of its own: left out too, with its rank
    assert "rewards" not in _slot(doc, 2) and _slot(doc, 2)["rank"]


def test_a_threshold_group_without_every_rank_gives_no_rank():
    """The master gives every group its D, C, B, A and S: a group with D alone is incomplete."""
    thresholds = {**THRESHOLDS, "r2": {"D": 0}}
    gaming = _slot(_build(thresholds=thresholds), 2)
    assert gaming["missing"] == "Rank thresholds missing." and "rank" not in gaming


def test_an_offer_names_its_prime_members_by_the_games_group_name():
    """The group in the work id (`grp-holox`) is the offer's Prime Members, named from
    `la-grp-<group>`; without the name the page shows the group id."""
    offer = _slot(_build(group_names={"holox": "holoX"}), 3)["offer"]
    assert offer["group"] == "holox" and offer["group_name"] == "holoX" and offer["bonus_permil"] == 100
    assert _slot(_build(), 3)["offer"]["group_name"] is None


def test_group_names_come_from_the_games_language_table(tmp_path, monkeypatch):
    lang = tmp_path / "main_LangCharacterGrouping_Eng.json"
    rows = [
        {"id": "la-grp-gen_1", "data": {"id": "la-grp-gen_1", "text": "Gen 1"}},
        {"id": "la-grp-gamers", "data": {"id": "la-grp-gamers", "text": "GAMERS"}},
        {"id": "la-other", "data": {"id": "la-other", "text": "Other"}},
    ]
    lang.write_bytes(json.dumps(rows).encode())
    monkeypatch.setattr(route, "LANG_GROUP_PATH", lang)
    assert route._group_names() == {"gen_1": "Gen 1", "gamers": "GAMERS"}


def test_waiting_says_how_likely_the_wanted_colour_is():
    """Recording offers yellow and green is wanted: the next offer is green at the even draw."""
    choice = _slot(_build(), 3)["choice"]
    assert choice["other_colour"] == "green" and choice["chance"] == hw.P_GOOD == 0.5


def test_every_owned_holomem_lists_the_holowork_nodes_it_holds_and_lacks():
    """Y-010 (+4 %) and Y-013 (+8 %) raise cubes: chr-00050 holds both, chr-00051 one, the rest
    none. The page protects what each holds through the Optimizer's targets."""
    got = _build()["board_nodes"]
    assert got["max"] == {"cube": 120}
    assert got["nodes"] == {
        "Y-010": {"category": "cube", "permil": 40},
        "Y-013": {"category": "cube", "permil": 80},
    }
    first, second, third = got["holomems"][:3]
    assert first == {
        "chr": "chr-00050",
        "name": "Member 50",
        "bonus": {"cube": 120},
        "nodes": ["Y-010", "Y-013"],
        "missing": [],
    }
    assert second["chr"] == "chr-00051" and second["nodes"] == ["Y-010"] and second["missing"] == ["Y-013"]
    assert third["bonus"] == {} and third["nodes"] == [] and len(got["holomems"]) == 12


def test_without_the_boards_no_holowork_node_is_listed():
    snapshot = {k: v for k, v in SNAPSHOT.items() if k != "boards"}
    assert _build(snapshot=snapshot)["board_nodes"] is None


FISHING = "work-slot-5-grp-holox-facility-lv05-rank_04"


def _with_fishing(**fishing) -> dict:
    state = _state()
    rows = [{"work_slot_number": 5, "work_id": FISHING, **fishing}]
    extra = holowork_log.merge(None, holowork_log.normalise_slots(rows), [], "2026-12-16T08:00:00+09:00")
    return {**state, "slots": state["slots"] + extra["slots"]}


def test_an_offer_the_master_lacks_shows_what_its_id_tells_and_no_forecast():
    working = _with_fishing(
        last_updated_time=LAST_CHANGE - HOUR, end_time=NOW + HOUR, card_ids=["card-00060-4-uniq-0000-00"]
    )
    s = _slot(_build(state=working, group_names={"holox": "holoX"}), 5)
    assert s["name"] == "Fishing" and s["status"] == "working" and s["end_ms"] == NOW + HOUR
    assert s["offer"] == {
        "id": FISHING,
        "stars": 4,
        "station_level": 5,
        "group": "holox",
        "group_name": "holoX",
    }
    assert [m["chr"] for m in s["team"]] == ["chr-00060"]
    assert "rewards" not in s and "rank" not in s and "no forecast" in s["missing"]

    free = _slot(_build(state=_with_fishing(last_updated_time=LAST_CHANGE + 1)), 5)
    assert free["status"] == "unknown" and free["team"] == [] and free["offer"]["stars"] == 4


def test_a_slot_the_language_table_names_keeps_that_name():
    doc = _build(state=_with_fishing(last_updated_time=LAST_CHANGE + 1), slot_names={5: "Fishing Trip"})
    assert _slot(doc, 5)["name"] == "Fishing Trip"
    assert _slot(doc, 1)["name"] == "Slot 1"


def test_a_fishing_offer_in_the_master_shows_its_bait_and_coins():
    fishing = hw.parse_offers(
        [
            _work(
                FISHING,
                4,
                480,
                "r2",
                [
                    ("park_fishing_bait-008", 1),
                    ("park_fishing_bait-008", 4),
                    ("item-mini_game_fishing_coin", 676),
                    ("item-mini_game_fishing_coin", 2030),
                ],
            )
        ]
    )
    finished = _with_fishing(
        last_updated_time=LAST_CHANGE - 9 * HOUR,
        end_time=NOW - HOUR,
        card_ids=["card-00060-4-uniq-0000-00", "card-00059-4-uniq-0000-00"],
    )
    names = {"park_fishing_bait-008": "Seaweed", "item-mini_game_fishing_coin": "Fishing Coin"}
    s = _slot(_build(state=finished, offers={**OFFERS, **fishing}, item_names=names), 5)
    assert s["status"] == "finished" and s["name"] == "Fishing" and s["offer"]["hours"] == 8
    assert [r["name"] for r in s["offer"]["rewards"]] == ["Seaweed", "Fishing Coin"]
    # the two strongest cards pass r2's S (64,000): the high quantities, no node raises them
    assert s["rank"] == "S"
    assert {r["item"]: r["quantity"] for r in s["rewards"]} == {
        "park_fishing_bait-008": 4,
        "item-mini_game_fishing_coin": 2030,
    }


def test_bait_is_named_from_its_own_language_table():
    lang = {"la-park_fishing_bait-008-name": "Seaweed", "la-item-mini_game_bet_coin-name": "Bet Coin"}
    assert route._item_name(lang, "park_fishing_bait-008") == "Seaweed"
    assert route._item_name(lang, "item-mini_game_bet_coin") == "Bet Coin"


def test_each_member_is_the_card_the_game_puts_in_the_slot():
    working = "card-00061-4-uniq-0000-00"
    snapshot = {
        **SNAPSHOT,
        "cards": [
            {"card_id": c["id"], "level": 80, "bloom": 3} if c["id"] == working else {"card_id": c["id"]}
            for c in CARDS
        ],
    }
    catalogue = {working: {"id": working, "title": "Night Deck", "type": "Cute", "rarity": "4★"}}
    s = _slot(_build(snapshot=snapshot, catalogue=catalogue), 2)
    m = s["team"][0]
    assert m["card_id"] == working
    assert (m["title"], m["type"], m["rarity"], m["level"], m["bloom"]) == ("Night Deck", "Cute", "4★", 80, 3)
    # Gaming pays Lesson Pt: the holomem's Lesson nodes, none here
    assert m["node_permil"] == 0 and m["cube_permil"] == 0


def test_a_member_shows_the_bonus_of_its_nodes_on_what_the_offer_pays():
    doc = _build()
    carriers = {m["chr"]: m for n in (1, 3) for m in _slot(doc, n)["team"]}
    for chr_id, permil in (("chr-00050", 120), ("chr-00051", 40)):
        if chr_id in carriers:
            assert carriers[chr_id]["node_permil"] == permil
    assert any(c in carriers for c in ("chr-00050", "chr-00051"))


def _status(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def test_the_works_pictures_are_served_from_the_refreshed_folder(web_base, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORK_ART_DIR", tmp_path)
    (tmp_path / "work-003.webp").write_bytes(b"RIFF....WEBP")
    assert _status(web_base + "/workart/work-003.webp") == (200, b"RIFF....WEBP")
    assert _status(web_base + "/workart/work-004.webp")[0] == 404
    assert _status(web_base + "/workart/..%2Fsecret.webp")[0] == 404
    assert _status(web_base + "/workart/x.png")[0] == 404


def test_an_offer_names_its_pictures():
    row = _work(GREEN, 5, 600, "r3", [("item-skill_tree_allmember-1", 23)])
    row["data"]["assetId"] = "work-003"
    offer = hw.parse_offers([row])[GREEN]
    assert offer.asset == "work-003"
    assert route._offer_doc(offer, {}, {}, {})["asset"] == "work-003"
    # a master without the field: no picture is asked for
    assert route._offer_doc(OFFERS[GREEN], {}, {}, {})["asset"] is None


def test_the_offer_board_is_the_first_area_workdisplay_lists_else_a01(tmp_path, monkeypatch):
    path = tmp_path / "main_WorkDisplay.json"
    monkeypatch.setattr(route, "WORK_DISPLAY_PATH", path)
    assert route._board_art() == {"head": "head_area-a01.webp", "bg": "bg_area-a01.webp"}
    rows = [
        {
            "data": {
                "areaGroupingId": "area_group-a02",
                "headerAssetId": "area-a02",
                "backgroundAssetId": "area-a02",
            }
        },
        {
            "data": {
                "areaGroupingId": "area_group-a01",
                "headerAssetId": "area-a01",
                "backgroundAssetId": "area-a03",
            }
        },
    ]
    path.write_text(json.dumps(rows), "utf-8")
    assert route._board_art() == {"head": "head_area-a01.webp", "bg": "bg_area-a03.webp"}


def test_achievements_need_the_card_owned_not_its_power():
    """Without chr-00052's card parameters the account still owns the card and the snapshot
    still counts its finished works: its achievement step is listed, only unplaced."""
    doc = _build(card_params=[c for c in CARDS if "00052" not in c["id"]])
    got = {m["chr"]: m for m in doc["achievements"]}
    assert (got["chr-00052"]["progress"], got["chr-00052"]["threshold"]) == (49, 50)
    assert [m["chr"] for m in doc["milestones"]] == ["chr-00052"]


def test_a_finished_work_left_to_collect_is_not_working():
    """Slot 2 ended with chr-00052 in it and is waiting to be collected: the slot says so and
    chr-00052's achievement step does not read Working."""
    doc = _build(state=_state(gaming_end=NOW - 1, gaming_card=CARDS[2]["id"]))
    assert _slot(doc, 2)["status"] == "finished"
    got = {m["chr"]: m for m in doc["achievements"]}
    assert got["chr-00052"]["working"] is False


def test_the_fifth_place_keeps_the_achievement_value_the_tie_break_reaches():
    """Twelve holomems for Blue Singing and Gaming, J, K and L with less of a Green achievement
    share than the rest. The plan without the fifth place breaks its ties towards more of that
    share; the plan with it keeps at least as much."""
    holowork_plan = pytest.importorskip("holowork_plan")
    pytest.importorskip("highspy")
    power = {c: {"K": 12_000, "L": 24_000}.get(c, 14_000) for c in "BJIFKCDHEALG"}
    share = {c: {"J": 4.0, "K": 0.0, "L": 3.2}.get(c, 16.0) for c in power}
    bonus = {"K": {"cube": 200}}
    weights = hw.parse_weights("green:8,yellow:4,red:2,blue:1")
    sing = {"D": 0, "C": 41_500, "B": 46_500, "A": 54_000, "S": 64_000}
    game = {"D": 0, "C": 60_000, "B": 65_000, "A": 70_000, "S": 80_000}
    slots = [(1, BLUE, sing), (2, GAMING, game)]

    def plan(cubes):
        problems = [
            route._problem(n, OFFERS[w], dict(power), thr, weights, bonus, cubes) for n, w, thr in slots
        ]
        got = holowork_plan.assign(problems, share, {"green": share})
        assert got is not None
        return sum(share[c] for team in got.values() for c in team)

    cubes = route.cube_equivalents({k: OFFERS[k] for k in (BLUE, RED, GAMING)})
    assert plan(cubes) >= plan(None) == 148


def test_the_solver_gets_the_achievement_shares_of_the_colours_above_the_last():
    """chr-00052's next step pays Green Cubes: with Green above Blue, its share is guarded; with
    Green the last colour on, nothing is."""
    holowork_plan = pytest.importorskip("holowork_plan")
    seen = []

    def spy(slots, milestone=None, guarded=None):
        seen.append(guarded)
        return holowork_plan.assign(slots, milestone, guarded)

    _build("green:8,yellow:4,red:2,blue:1", solve=spy)
    assert seen and all(set(g) == {"green", "yellow", "red"} and g["green"]["chr-00052"] > 0 for g in seen)
    assert all(g["yellow"]["chr-00052"] == 0 for g in seen)
    seen.clear()
    _build("red:8,green:4", solve=spy)
    assert seen and all(set(g) == {"red"} and g["red"]["chr-00052"] == 0 for g in seen)


# A board with geometry: chr-00050's S-004 holds a `leader_area-002` 5★ card, whose range (the
# three cells above the socket) covers Y-010 and not Y-013, as on the game's tree-model-001.
CONNECT_CARD = "card-00004-5-uniq-0005-00"
LEADER_AREA_002 = (
    "skill_tree_connect_effect-skill_tree_effect_up-skill_tree_connect_effect_extent-leader_area-002-rare_5"
)
GEOMETRY = {
    "models": {"tree-model-001": {"S-004": [7, 0], "Y-009": [7, 1], "Y-010": [7, 2], "Y-013": [5, 3]}},
    "extents": {"leader_area-002": [[0, 1], [0, 2], [0, 3]]},
    "connect": {
        LEADER_AREA_002: {"area": "leader_area-002", "rare": "rare_5", "levels": [{"v": 2200}, {"v": 2700}]}
    },
    "card_connect": {CONNECT_CARD: LEADER_AREA_002},
}


def _socketed(bloom: int | None = 0, card: str = CONNECT_CARD) -> tuple[dict, dict]:
    """The skilltree with its geometry and the snapshot with `card` in chr-00050's S-004."""
    skilltree = {
        **SKILLTREE,
        **GEOMETRY,
        "members": [{**m, "model": "tree-model-001"} for m in SKILLTREE["members"]],
    }
    boards = [dict(b) for b in SNAPSHOT["boards"]]
    boards[0].update({"connected_node_ids": ["S-004"], "connected_card_ids": [card]})
    # a bloom of 0 is left out, as the snapshot leaves it out; None: a card the snapshot lacks
    held = [{"card_id": card, "level": 1, **({"bloom": bloom} if bloom else {})}] if bloom is not None else []
    return skilltree, {**SNAPSHOT, "boards": boards, "cards": [*SNAPSHOT["cards"], *held]}


def _holomem(doc: dict, chr_id: str) -> dict:
    return next(h for h in doc["board_nodes"]["holomems"] if h["chr"] == chr_id)


def test_a_connect_over_a_holowork_node_raises_the_holomems_bonus():
    """Y-010 (40) under +2200 permil is 128, the game's 12.8 %; with Y-013 (80), 208."""
    skilltree, snapshot = _socketed()
    doc = _build(skilltree=skilltree, snapshot=snapshot)
    one = _holomem(doc, "chr-00050")
    assert one["bonus"] == {"cube": 208} and one["connect"] == {"Y-010": 2200}
    assert _holomem(doc, "chr-00051")["bonus"] == {"cube": 40}
    assert "connect" not in _holomem(doc, "chr-00051")
    assert not any("Connect" in m for m in doc["missing"])


def test_each_holomem_names_the_sockets_whose_card_raises_its_holowork_nodes():
    """What Protect keeps with the nodes: chr-00050's S-004 covers Y-009 and Y-010, and only
    Y-010 is a Holowork node it holds."""
    skilltree, snapshot = _socketed()
    doc = _build(skilltree=skilltree, snapshot=snapshot)
    assert _holomem(doc, "chr-00050")["sockets"] == {"S-004": ["Y-010"]}
    assert "sockets" not in _holomem(doc, "chr-00051")
    # without a card in the socket there is nothing to keep
    assert "sockets" not in _holomem(_build(skilltree=skilltree), "chr-00050")
    covers: dict = {}
    cards = {c["card_id"]: c for c in snapshot["cards"]}
    route.connect_permil(skilltree, snapshot["boards"], cards, None, covers)
    assert covers == {"chr-00050": {"S-004": ["Y-009", "Y-010"]}}


def test_a_connect_at_bloom_5_is_level_2():
    skilltree, snapshot = _socketed(bloom=5)
    assert _holomem(_build(skilltree=skilltree, snapshot=snapshot), "chr-00050")["bonus"] == {"cube": 228}


def test_without_a_card_in_the_socket_the_nodes_count_alone():
    skilltree, _ = _socketed()
    assert _holomem(_build(skilltree=skilltree), "chr-00050")["bonus"] == {"cube": 120}


def test_a_socketed_card_the_snapshot_lacks_is_level_1_and_says_so():
    skilltree, snapshot = _socketed(bloom=None)
    doc = _build(skilltree=skilltree, snapshot=snapshot)
    assert _holomem(doc, "chr-00050")["bonus"] == {"cube": 208}
    assert any("Connect level" in m for m in doc["missing"])


def test_a_socket_the_files_cannot_resolve_adds_nothing_and_says_so():
    # a card with no Connect effect in skilltree.json
    skilltree, snapshot = _socketed(card="card-00099-5-uniq-0000-00")
    doc = _build(skilltree=skilltree, snapshot=snapshot)
    assert _holomem(doc, "chr-00050")["bonus"] == {"cube": 120}
    assert any("Connect of some board sockets" in m for m in doc["missing"])
    # an older skilltree.json without the boards' geometry
    _, snapshot = _socketed()
    doc = _build(snapshot=snapshot)
    assert _holomem(doc, "chr-00050")["bonus"] == {"cube": 120}
    assert any("Connect of some board sockets" in m for m in doc["missing"])


def test_the_raised_bonus_reaches_the_planner_the_chip_and_the_rewards():
    """The planner gets chr-00050's cube bonus with its Connect, and the yellow Recording it
    puts it in shows that bonus and pays by it: at D, 7 x 1.208 = 8.456 -> 9 (8 without)."""
    skilltree, snapshot = _socketed()
    seen: list = []

    def solve(problems, _units, _guard):
        seen.extend(problems)
        return {p.slot: ["chr-00050"] for p in problems if p.slot == 3}

    pytest.importorskip("holowork_plan")
    doc = _build("yellow", skilltree=skilltree, snapshot=snapshot, solve=solve)
    # every problem of slot 3 that pays something the objective values (the green twin weighed
    # for waiting pays nothing yellow, so no category and no bonus)
    assert {p.bonus["chr-00050"] for p in seen if p.slot == 3 and p.items} == {208}
    s = _slot(doc, 3)
    (m,) = s["team"]
    assert m["chr"] == "chr-00050" and m["node_permil"] == 208 and m["cube_permil"] == 208
    assert s["rank"] == "D" and s["bonus_permil"] == {"cube": 208}
    offer = OFFERS[YELLOW]
    assert {r["item"]: r["quantity"] for r in s["rewards"]} == hw.expected_rewards(offer, "D", {"cube": 208})
    assert hw.expected_rewards(offer, "D", {"cube": 208})["item-skill_tree_content-1"] == 9
    assert hw.expected_rewards(offer, "D", {"cube": 120})["item-skill_tree_content-1"] == 8


def test_connect_permil_reads_the_sockets_of_the_snapshots_boards():
    skilltree, snapshot = _socketed(bloom=5)
    cards = {c["card_id"]: c for c in snapshot["cards"]}
    got, notes = route.connect_permil(skilltree, snapshot["boards"], cards)
    assert got == {"chr-00050": {"Y-009": 2700, "Y-010": 2700}} and notes == []
    # only the Holowork nodes, when asked
    got, _ = route.connect_permil(skilltree, snapshot["boards"], cards, {"Y-010", "Y-013"})
    assert got == {"chr-00050": {"Y-010": 2700}}
    # sockets and cards are paired by position: lists of different lengths are not guessed
    boards = [{**snapshot["boards"][0], "connected_card_ids": []}]
    got, notes = route.connect_permil(skilltree, boards, cards)
    assert got == {} and len(notes) == 1


def test_the_bonus_command_prints_each_raised_node_as_the_game_shows_it():
    import holowork_bonus  # noqa: PLC0415

    skilltree, snapshot = _socketed()
    lines = holowork_bonus.report(snapshot, skilltree)
    assert lines[0] == "rounding=ceil scope=node"
    assert "Member 50 (chr-00050)" in lines and "Member 51 (chr-00051)" not in lines
    assert "  S-004 card-00004-5-uniq-0005-00 leader_area-002 Lv1 (account) +2200 permil" in lines
    assert "  Y-010 cube 40 (4.0%) x3.2 -> 128 (12.8%)" in lines
    assert "  Y-013 cube 80 (8.0%)" in lines
    assert "  bonus cube 20.8% (nodes alone 12.0%)" in lines
    assert "Member 51 (chr-00051)" in holowork_bonus.report(snapshot, skilltree, every=True)
