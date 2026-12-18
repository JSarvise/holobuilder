"""Holowork rules (`hbuilder.domain.holowork`) on synthetic master rows."""

from __future__ import annotations

import datetime
import math

import pytest

from hbuilder.domain import holowork as hw

JST = datetime.timezone(datetime.timedelta(hours=9))


def _ms(y: int, mo: int, d: int, h: int, mi: int = 0, tz: datetime.tzinfo = JST) -> int:
    return int(datetime.datetime(y, mo, d, h, mi, tzinfo=tz).timestamp() * 1000)


def _work(wid: str, rewards: list[tuple[str, int]], stars: int = 5, minutes: int = 600) -> dict:
    return {
        "id": wid,
        "data": {
            "id": wid,
            "difficulty": stars,
            "requiredMinutes": minutes,
            "bonusCharacterIds": ["chr-00001", "chr-00002"],
            "characterBonusCoefficientPermilUp": 100,
            "workEvaluationRankGroupId": "evaluation-rank_03_05_item-skill_tree_allmember",
            "obtainableRewards": [
                {"resourceType": "ResourceType_RESOURCE_TYPE_ITEM", "resourceId": i, "quantity": str(q)}
                for i, q in rewards
            ],
        },
    }


GREEN = "work-slot-3-grp-advent-facility-lv05-rank_05-item-skill_tree_allmember"
YELLOW = "work-slot-3-grp-advent-facility-lv05-rank_05-item-skill_tree_content"
ROWS = [
    _work(
        GREEN,
        [
            ("item-skill_tree_allmember-1", 7),
            ("item-skill_tree_allmember-1", 23),
            ("item-skill_tree_allmember-2", 3),
            ("item-mini_game_bet_coin", 147),
            ("item-mini_game_bet_coin", 442),
        ],
    ),
    _work(YELLOW, [("item-skill_tree_content-1", 7), ("item-skill_tree_content-1", 23)]),
    {"id": "not-a-work", "data": {"id": "not-a-work"}},
]
RANK_ROWS = [
    {
        "data": {
            "groupId": "evaluation-rank_03_05_item-skill_tree_allmember",
            "type": f"WorkEvaluationRankType_WORK_EVALUATION_RANK_TYPE_{letter}",
            "threshold": str(t),
        }
    }
    for letter, t in (("C", 68500), ("B", 97500), ("A", 113500), ("S", 158000))
]


# ---------------------------------------------------------------- clock


def test_boundaries_are_05_11_17_23_japan_time():
    assert hw.last_refresh_ms(_ms(2026, 12, 16, 4, 59)) == _ms(2026, 12, 15, 23)
    assert hw.last_refresh_ms(_ms(2026, 12, 16, 5, 0)) == _ms(2026, 12, 16, 5)
    assert hw.last_refresh_ms(_ms(2026, 12, 16, 10, 59)) == _ms(2026, 12, 16, 5)
    assert hw.next_refresh_ms(_ms(2026, 12, 16, 17, 30)) == _ms(2026, 12, 16, 23)
    # in UTC the same boundaries are 20, 02, 08 and 14
    utc = datetime.UTC
    assert hw.next_refresh_ms(_ms(2026, 12, 16, 1, 0, utc)) == _ms(2026, 12, 16, 2, 0, utc)


def test_boundary_between_is_half_open():
    b = _ms(2026, 12, 16, 11)
    assert hw.boundary_between(b - 1, b)
    assert not hw.boundary_between(b, b + hw.HOUR_MS)


# ---------------------------------------------------------------- master


def test_parse_offers_reads_low_and_high_and_skips_foreign_ids():
    offers = hw.parse_offers(ROWS)
    assert set(offers) == {GREEN, YELLOW}
    green = offers[GREEN]
    assert (green.slot, green.group, green.station_level, green.stars, green.minutes) == (
        3,
        "advent",
        5,
        5,
        600,
    )
    by_item = {r.item: r for r in green.rewards}
    assert (by_item["item-skill_tree_allmember-1"].low, by_item["item-skill_tree_allmember-1"].high) == (
        7,
        23,
    )
    # an item listed once has a low quantity of 0 (the master leaves 0 out)
    assert (by_item["item-skill_tree_allmember-2"].low, by_item["item-skill_tree_allmember-2"].high) == (0, 3)
    assert green.colour == "green" and offers[YELLOW].colour == "yellow"
    assert hw.colour_twin(green, offers) is offers[YELLOW]


def test_thresholds_and_rank():
    thr = hw.parse_thresholds(RANK_ROWS)["evaluation-rank_03_05_item-skill_tree_allmember"]
    assert thr == {"D": 0, "C": 68500, "B": 97500, "A": 113500, "S": 158000}
    assert hw.rank_of(68499, thr) == "D"
    assert hw.rank_of(68500, thr) == "C"
    assert hw.rank_of(157999, thr) == "A"
    assert hw.rank_of(158000, thr) == "S"


# ---------------------------------------------------------------- power


# A made-up card: stats 1,234 / 2,003 / 1,500; the boards add 50 flat and 3 % to Performance,
# 12 flat and 2 % to Sense; Memory Bonus 64 permil, Member Power-Up 500 permyriad.
STATS = (1_234, 2_003, 1_500)
FLAT = {"performance": 50.0, "sense": 12.0}
RATE = {"performance": 0.03, "sense": 0.02}
R, P = 64, 500
# per stat, one ceiling over Memory Bonus and rate together:
# ceil(1234 * 1.094) + 50 = 1350 + 50; ceil(2003 * 1.064) = 2132; ceil(1500 * 1.084) + 12 = 1626 + 12
JOINT = 1_400 + 2_132 + 1_638


def test_a_cards_power_rounds_memory_bonus_and_board_rate_up_together_then_raises_it_all():
    got = hw.card_work_power(STATS, FLAT, RATE, R, P)
    assert got == pytest.approx(JOINT * 1.05, abs=1e-9)
    # separate ceilings would give 1234 + 50 + ceil(78.976) + ceil(37.02) = 1401 for Performance
    separate = (1_234 + 50 + 79 + 38) + (2_003 + 129) + (1_500 + 12 + 96 + 30)
    assert separate == JOINT + 1
    # the Member Power-Up raises the Memory Bonus too, with no ceiling of its own
    assert got != JOINT + round(sum(STATS) * R / 1000)
    assert hw.card_work_power(STATS, {}, {}, 0, 0) == sum(STATS)


def test_without_the_boards_terms_the_reported_parameters_give_it_within_one_per_stat():
    reported = [1_234 + 50 + 38, 2_003, 1_500 + 12 + 30]  # stat + flat + ceil(rate * stat)
    approx = hw.approximate_card_work_power(reported, STATS, R, P)
    assert abs(approx - JOINT * 1.05) <= 3 * 1.05


def test_prime_members_raise_the_whole_team_with_one_ceiling():
    """The cards' unrounded power is summed, raised by ten percent per Prime Member and rounded
    up once."""
    card = hw.card_work_power(STATS, FLAT, RATE, R, P)  # 5,428.5
    assert hw.team_power([card, card]) == 10_857  # rounded up per card it would be 10,858
    assert hw.team_power([card, card], 1, 100) == 11_943  # 10,857 * 1.1 = 11,942.7
    assert hw.team_power([card, card], 2, 100) == 13_029  # 10,857 * 1.2 = 13,028.4
    assert hw.team_power([100_000], 1, 100) == 110_001  # float32(1.1) is a hair over 1.1
    assert hw.team_power([100_000], 0, 100) == hw.team_power([100_000], 1, 0) == 100_000
    assert hw.team_power([60_000, 60_000.01]) == 120_001
    assert hw.team_power([60_000, 60_000.001]) == 120_000  # the sum is a float32: steps of 1/128
    assert hw.prime_factor(2, 100) == pytest.approx(1.2, abs=1e-7)


def test_a_sum_of_decimal_fractions_is_not_raised_by_its_binary_error():
    # 0.1 + 0.2 is 0.30000000000000004 in binary: 1000.3 is what it means
    assert hw.team_power([1000.1, 0.2]) == 1001
    assert hw.team_power([999.7, 0.1, 0.2]) == 1000


def test_the_least_sum_reaches_a_threshold_and_a_hair_less_does_not():
    for threshold in (1, 41_000, 64_000, 158_000, 230_000):
        for primes in range(6):
            s = hw.least_sum_for(threshold, primes, 100)
            assert hw.team_power([s], primes, 100) >= threshold
            assert hw.team_power([math.nextafter(s, 0.0)], primes, 100) < threshold
    # without a Prime Member a sum a fraction below the threshold rounds up to it
    assert 63_999 < hw.least_sum_for(64_000, 0, 100) < 63_999.01  # float32 steps of 1/256
    assert hw.least_sum_for(0, 3, 100) == 0


# ---------------------------------------------------------------- rewards


def test_node_categories_follow_the_item_category_not_the_named_item():
    nodes = {
        "Y-010": {
            "e": {"t": "Work", "v": 40, "tgt": "skill_tree_character-work-item-item-skill_tree_card-1"}
        },
        "Y-008": {"e": {"t": "Work", "v": 50, "tgt": "skill_tree_character-work-item-item-card_level_up"}},
        "Y-012": {
            "e": {
                "t": "Work",
                "v": 40,
                "tgt": "skill_tree_character-work-item-item-card_limit_break-attribute_1-1",
            }
        },
        "G-024": {"e": {"t": "mini game", "v": 5, "tgt": "all-chase"}},
    }
    cats = hw.node_categories(nodes)
    assert cats == {"Y-010": ("cube", 40), "Y-008": ("lesson", 50), "Y-012": ("training", 40)}
    assert hw.holomem_bonus(["Y-010", "Y-008", "G-024"], cats) == {"cube": 40, "lesson": 50}


CUBE_NODES = {"Y-010": ("cube", 40), "Y-013": ("cube", 80), "Y-021": ("cube", 40), "Y-028": ("cube", 40)}


def test_a_connect_over_a_holowork_node_raises_it_as_the_game_shows():
    """Nene's Y-010 (+4 %) under a level-1 `leader_area-002` card in S-004 (+2200 permil) reads
    12.8 % in the game: 40 x 3.2 = 128."""
    assert hw.connected_permil(40, 2200) == 128
    assert hw.holomem_bonus(["Y-010"], CUBE_NODES, {"Y-010": 2200}) == {"cube": 128}
    # with every cube node: 128 + 80 + 40 + 40
    assert hw.holomem_bonus(list(CUBE_NODES), CUBE_NODES, {"Y-010": 2200}) == {"cube": 288}


def test_without_a_connect_the_bonus_is_the_nodes_alone():
    assert hw.holomem_bonus(list(CUBE_NODES), CUBE_NODES) == {"cube": 200}
    assert hw.holomem_bonus(list(CUBE_NODES), CUBE_NODES, {}) == {"cube": 200}
    # a Connect over a node the holomem lacks, or over a node of no Holowork category, adds nothing
    assert hw.holomem_bonus(["Y-013"], CUBE_NODES, {"Y-010": 2200, "B-001": 2200}) == {"cube": 80}
    assert hw.connected_permil(40, 0) == 40


def test_the_connect_rounding_is_one_parameter():
    """50 x 1.55 = 77.5 and 30 x 1.55 = 46.5: only a Lesson Pt node can fall between two permil."""
    lesson = {"Y-008": ("lesson", 50), "Y-017": ("lesson", 30)}
    connect = {"Y-008": 550, "Y-017": 550}
    assert hw.CONNECT_ROUNDING == "ceil" and hw.CONNECT_SCOPE == "node"
    assert hw.holomem_bonus(lesson, lesson, connect) == {"lesson": 78 + 47}
    assert hw.holomem_bonus(lesson, lesson, connect, rounding="floor") == {"lesson": 77 + 46}
    assert hw.holomem_bonus(lesson, lesson, connect, scope="sum") == {"lesson": 124}
    assert hw.holomem_bonus(lesson, lesson, connect, rounding="floor", scope="sum") == {"lesson": 124}
    assert hw.holomem_bonus(["Y-008"], lesson, connect, scope="sum") == {"lesson": 78}
    with pytest.raises(ValueError):
        hw.holomem_bonus(["Y-008"], lesson, connect, rounding="half")
    with pytest.raises(ValueError):
        hw.holomem_bonus(["Y-008"], lesson, connect, scope="item")


def test_a_raised_bonus_reaches_the_rewards():
    green = hw.parse_offers(ROWS)[GREEN]
    plain = hw.expected_rewards(green, "S", hw.holomem_bonus(list(CUBE_NODES), CUBE_NODES))
    raised = hw.expected_rewards(green, "S", hw.holomem_bonus(list(CUBE_NODES), CUBE_NODES, {"Y-010": 2200}))
    # 23 x 1.2 = 27.6 -> 28; 23 x 1.288 = 29.62 -> 30
    assert plain["item-skill_tree_allmember-1"] == 28
    assert raised["item-skill_tree_allmember-1"] == 30


def test_expected_rewards_round_up_per_item():
    green = hw.parse_offers(ROWS)[GREEN]
    got = hw.expected_rewards(green, "S", {"cube": 280})
    # 23 * 1.28 = 29.44 -> 30; 3 * 1.28 = 3.84 -> 4; coins carry no cube bonus
    assert got == {
        "item-skill_tree_allmember-1": 30,
        "item-skill_tree_allmember-2": 4,
        "item-mini_game_bet_coin": 442,
    }
    d = hw.expected_rewards(green, "D", {})
    assert d["item-skill_tree_allmember-1"] == 7 and d["item-skill_tree_allmember-2"] == 0
    assert hw.expected_rewards(green, "B", {})["item-skill_tree_allmember-1"] == 15


def test_objective_weights():
    assert hw.parse_weights(None) == {"green": 1.0}
    assert hw.parse_weights("yellow") == {"yellow": 1.0}
    assert hw.parse_weights("green:2, red:1, purple:3, blue:-1") == {"green": 2.0, "red": 1.0}
    q = {"item-skill_tree_allmember-1": 30, "item-skill_tree_allmember-2": 4, "item-skill_tree_content-1": 10}
    assert abs(hw.objective_value(q, {"green": 1.0}) - (30 + 4 * hw.HEXA_WEIGHT)) < 1e-9
    assert abs(hw.objective_value(q, {"green": 1.0, "yellow": 0.5}) - (35 + 4 * hw.HEXA_WEIGHT)) < 1e-9


# ---------------------------------------------------------------- achievements


def test_next_milestone_and_its_value():
    rows = [
        {
            "data": {
                "missionId": "mission-achievement-chr-00002-increment_work_finish_count",
                "threshold": str(t),
                "rewards": [{"resourceId": "item-skill_tree_allmember-1", "quantity": str(q)}],
            }
        }
        for t, q in ((50, 30), (1, 20), (30, 30))
    ]
    thresholds = hw.parse_achievement_thresholds(rows)
    assert [t for t, _ in thresholds["chr-00002"]] == [1, 30, 50]
    progress = hw.achievement_progress(
        [{"mission_id": "mission-achievement-chr-00002-increment_work_finish_count", "progress": 49}]
    )
    ms = hw.next_milestones(progress, thresholds)["chr-00002"]
    assert (ms.threshold, ms.remaining) == (50, 1)
    assert hw.milestone_value(ms, {"green": 1.0}) == 30
    assert hw.milestone_value(ms, {"yellow": 1.0}) == 0
    # a holomem with no progress yet aims at the first step
    assert hw.next_milestones({}, thresholds)["chr-00002"].threshold == 1


# ---------------------------------------------------------------- wait or start


def _choice(now: int, **kw) -> hw.WaitChoice:
    base = dict(
        duration_ms=10 * hw.HOUR_MS,
        value_good=30.0,
        value_bad=0.0,
        current_good=False,
        rolled_ms=now - hw.HOUR_MS,
        p_good=0.5,
        visit_every_ms=hw.HOUR_MS,
        window_ms=48 * hw.HOUR_MS,
    )
    base.update(kw)
    return hw.wait_or_start(now, **base)


def test_a_worthless_offer_is_left_when_the_change_is_close():
    now = _ms(2026, 12, 16, 10)  # one hour before the 11:00 change
    c = _choice(now)
    assert c.next_change_ms == _ms(2026, 12, 16, 11)
    assert c.advice == "wait" and c.wait > c.start


def test_the_wanted_colour_is_started():
    now = _ms(2026, 12, 16, 10)
    assert _choice(now, current_good=True).advice == "start"


def test_certain_colours_decide_alone():
    now = _ms(2026, 12, 16, 10)
    # the next draw is never good: waiting gains nothing
    assert _choice(now, p_good=0.0, value_bad=5.0).advice == "start"
    # the next draw is always good and the change is an hour away
    assert _choice(now, p_good=1.0, value_bad=5.0).advice == "wait"


def test_a_far_change_and_a_valued_offer_start_now():
    now = _ms(2026, 12, 16, 11, 5)  # just after a change: the next one is ~6 h away
    assert _choice(now, value_bad=20.0, visit_every_ms=6 * hw.HOUR_MS).advice == "start"


def _at_the_data(now: int, visits: list[int], **kw) -> hw.WaitChoice:
    """The player back at the given times and at the end of each work; the window ends when a
    work started at the next change would end."""
    duration = kw.pop("duration_ms", 10 * hw.HOUR_MS)
    window = hw.next_refresh_ms(now) + duration - now
    return _choice(now, duration_ms=duration, window_ms=window, visits=visits, **kw)


def test_with_the_visits_the_data_gives_a_worthless_offer_waits_for_the_change():
    now = _ms(2026, 12, 16, 10)
    c = _at_the_data(now, [_ms(2026, 12, 16, 11)])
    assert c.advice == "wait" and c.wait == pytest.approx(0.5 * 30.0)


def test_a_work_started_now_is_collected_when_it_ends():
    """11:05, a two-hour offer worth 20 (the other colour 30), the next change at 17:00: the work
    ends at 13:05 and the player is back then, not at 17:00: works at 11:05, 13:05 and 15:05, and
    the one at 17:05 counts 115 of its 120 minutes in the window that ends at 19:00. Each new
    draw is started whatever its colour: 25 on average."""
    now = _ms(2026, 12, 16, 11, 5)
    c = _at_the_data(now, [_ms(2026, 12, 16, 17)], duration_ms=2 * hw.HOUR_MS, value_bad=20.0)
    assert c.advice == "start" and c.start == pytest.approx(20.0 + 25.0 + 25.0 + 25.0 * 115 / 120)


def test_a_visit_that_brings_no_new_offer_changes_nothing():
    """A running work ending at 10:30 brings the player back before the change: the offer is
    the same, so the choice is too."""
    now = _ms(2026, 12, 16, 10)
    change = _ms(2026, 12, 16, 11)
    alone = _at_the_data(now, [change], value_bad=5.0)
    both = _at_the_data(now, [change, _ms(2026, 12, 16, 10, 30)], value_bad=5.0)
    assert (both.start, both.wait) == pytest.approx((alone.start, alone.wait))


def test_the_colour_chance_is_an_even_draw():
    assert hw.P_GOOD == 0.5


def test_a_work_id_tells_slot_group_station_level_and_stars():
    assert hw.work_id_parts("work-slot-5-grp-holox-facility-lv05-rank_04") == (5, "holox", 5, 4)
    assert hw.work_id_parts("work-slot-1-grp-gen_1-facility-lv03-rank_03-item-skill_tree_card") == (
        1,
        "gen_1",
        3,
        3,
    )
    assert hw.work_id_parts("slot-5") is None


def _offer(wid: str, rewards: list[tuple[str, int, int]]) -> hw.Offer:
    rows = [(item, q) for item, low, high in rewards for q in (low, high)]
    return hw.parse_offers([_work(wid, rows)])[wid]


# Rank S offers with the lineup's summed node bonus, and what the game paid for each.
PAID = [
    (
        "work-slot-1-grp-holox-facility-lv05-rank_03-item-skill_tree_leader",
        [("item-skill_tree_leader-1", 6, 19), ("item-skill_tree_leader-2", 0, 1)],
        {"cube": 320},
        {"item-skill_tree_leader-1": 26, "item-skill_tree_leader-2": 2},
    ),
    (
        "work-slot-2-grp-holox-facility-lv05-rank_04-item-card_level_up",
        [("item-card_level_up", 9126, 27382)],
        {"lesson": 340},
        {"item-card_level_up": 36692},
    ),
    (
        "work-slot-3-grp-holox-facility-lv05-rank_04-item-skill_tree_allmember",
        [
            ("item-skill_tree_allmember-1", 7, 23),
            ("item-skill_tree_allmember-2", 0, 2),
            ("item-mini_game_bet_coin", 98, 295),
        ],
        {},
        {"item-skill_tree_allmember-1": 23, "item-skill_tree_allmember-2": 2, "item-mini_game_bet_coin": 295},
    ),
    (
        "work-slot-3-grp-holox-facility-lv05-rank_04-item-skill_tree_allmember",
        [
            ("item-skill_tree_allmember-1", 7, 23),
            ("item-skill_tree_allmember-2", 0, 2),
            ("item-mini_game_bet_coin", 98, 295),
        ],
        {"cube": 1108},
        {"item-skill_tree_allmember-1": 49, "item-skill_tree_allmember-2": 5, "item-mini_game_bet_coin": 295},
    ),
    (
        "work-slot-5-grp-holox-facility-lv05-rank_04",
        [("park_fishing_bait-008", 1, 4)],
        {},
        {"park_fishing_bait-008": 4},
    ),
]


@pytest.mark.parametrize(
    ("wid", "rewards", "bonus", "paid"), PAID, ids=["red", "lesson", "green", "green-connect", "fishing"]
)
def test_rank_s_rewards_match_what_the_game_paid(wid, rewards, bonus, paid):
    assert hw.expected_rewards(_offer(wid, rewards), "S", bonus) == paid


def test_a_training_reward_raised_by_eight_percent():
    chat = _offer(
        "work-slot-4-grp-holox-facility-lv05-rank_04-item-card_limit_break-attribute_1",
        [("item-card_limit_break-attribute_1-1", 23, 71), ("item-card_limit_break-attribute_1-2", 3, 11)],
    )
    got = hw.expected_rewards(chat, "S", {"training": 80})
    # 11 * 1.08 = 11.88 -> 12, as the game paid
    assert got["item-card_limit_break-attribute_1-2"] == 12
    # 71 * 1.08 = 76.68 -> 77; the game paid 76 for this one, and the rule that gives 76 here
    # and rounds up everywhere else is not known: the model keeps rounding up
    assert got["item-card_limit_break-attribute_1-1"] == 77


def _hexa_offer(low, high):
    return _offer(
        "work-slot-3-grp-holox-facility-lv05-rank_04-item-skill_tree_allmember",
        [("item-skill_tree_allmember-1", 7, 23), ("item-skill_tree_allmember-2", low, high)],
    )


def test_a_hexa_shows_a_range_from_the_lowest_base_seen():
    offer = _hexa_offer(0, 2)
    bonus = {"cube": 1322}
    item = "item-skill_tree_allmember-2"
    # 1 * 2.322 -> 3 up to 2 * 2.322 -> 5
    assert hw.expected_hexa_low(offer, "S", bonus) == {item: 3}
    assert hw.expected_rewards(offer, "S", bonus)[item] == 5
    # no bonus: 1 to 2; the cube is not a Hexa
    assert hw.expected_hexa_low(offer, "S", {}) == {item: 1}


def test_a_hexa_with_base_zero_to_one_has_a_single_figure():
    offer = _hexa_offer(0, 1)
    item = "item-skill_tree_allmember-2"
    assert hw.expected_hexa_low(offer, "S", {"cube": 320}) == {
        item: hw.expected_rewards(offer, "S", {"cube": 320})[item]
    }
