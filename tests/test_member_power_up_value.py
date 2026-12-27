"""A Member Power-Up set by hand: what is accepted, and the one place a scoring config takes it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hbuilder.domain.collection import AccountBonuses, CollectionError, parse_power_up
from hbuilder.domain.scoring_config import load_scoring_config

CFG = load_scoring_config(Path(__file__).resolve().parents[1] / "config.json")


@pytest.mark.parametrize(("raw", "read"), [(None, None), ("", None), (0, 0), (977, 977), (5000, 5000)])
def test_a_whole_permyriad_up_to_the_cap_is_read_and_nothing_means_the_derived_one(raw, read):
    assert parse_power_up(raw) == read


@pytest.mark.parametrize("raw", [-1, 5001, 9.77, 977.0, float("nan"), True, False, "977", "abc", [977], {}])
def test_anything_else_is_refused(raw):
    with pytest.raises(CollectionError):
        parse_power_up(raw)


def test_without_a_value_the_config_is_the_same_object():
    assert CFG.with_member_power_up(None) is CFG


@pytest.mark.parametrize("value", [0, 1234, 5000])
def test_the_value_replaces_the_rate_and_nothing_else_of_the_account(value):
    own = replace(CFG, account=AccountBonuses(power_up_permyriad=963, power_up_permyriad_is_auto=True))
    cfg = own.with_member_power_up(value)
    assert cfg.account == replace(own.account, power_up_permyriad=value, power_up_permyriad_is_auto=False)
    assert cfg == replace(own, account=cfg.account, member_power_up=value)


def test_a_config_without_an_account_takes_it_too():
    assert CFG.account is None
    assert CFG.with_member_power_up(0).account.power_up_permyriad == 0
