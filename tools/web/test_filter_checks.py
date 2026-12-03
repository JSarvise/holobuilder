"""Requests no team can meet are answered before any search, in the player's words, and the
Holomem Rating run takes each song once (`ondemand.check_legal`, `hbweb.rating.parse_run`,
`rating_mode.ownership`)."""

from __future__ import annotations

from types import SimpleNamespace

import leaf_inputs  # noqa: F401 -- puts the kernels on the path before ondemand imports them
import ondemand
import pytest
import rating_mode


def _card(card_id: str, member: str) -> SimpleNamespace:
    return SimpleNamespace(id=card_id, member=member)


FIVE = [_card(f"c{k}", f"H{k}") for k in range(5)]


def test_a_pool_of_five_holomems_can_hold_a_team():
    ondemand.check_legal(FIVE, FIVE, ondemand.Filters())


def test_fewer_than_five_holomems_name_them_and_no_card_id():
    pool = FIVE[:3] + [_card("c9", "H0")]
    with pytest.raises(KeyError) as err:
        ondemand.check_legal(pool, pool, ondemand.Filters())
    text = str(err.value)
    assert "only 3 holomems can be members" in text and "H0, H1, H2" in text
    assert "c9" not in text


def test_no_overlap_with_a_required_card_of_every_leader_holomem_has_no_team():
    leaders = [_card("lead-a", "H0"), _card("lead-b", "H0")]
    filters = ondemand.Filters(no_leader_overlap=True, require=("c0",))
    with pytest.raises(KeyError, match="no legal team satisfies the filters"):
        ondemand.check_legal(FIVE, leaders, filters)
    # another holomem can still lead: a legal team may exist, the search decides
    ondemand.check_legal(FIVE, [*leaders, _card("lead-c", "H1")], filters)


def test_two_required_cards_of_one_holomem_name_the_conflict():
    pool = [*FIVE, _card("c0-other", "H0")]
    with pytest.raises(KeyError) as err:
        ondemand.check_legal(pool, pool, ondemand.Filters(require=("c0", "c0-other")))
    text = str(err.value)
    assert "two cards of H0" in text and "c0" not in text.replace("two cards", "")


def test_more_than_five_required_cards_never_fit():
    pool = [_card(f"c{k}", f"H{k}") for k in range(6)]
    with pytest.raises(KeyError, match="Must include holds 6 cards"):
        ondemand.check_legal(pool, pool, ondemand.Filters(require=tuple(c.id for c in pool)))


def test_filter_preview_names_the_pins_and_respects_the_account(monkeypatch):
    from hbweb import search

    catalog = [
        SimpleNamespace(id=f"card-{i:05}-5-test", member=f"H{i % 6}", costume_name=f"Outfit {i}")
        for i in range(8)
    ]
    ids = [c.id for c in catalog]
    monkeypatch.setattr(search, "load_inputs", lambda *args: (catalog, catalog[:6], None, None))
    monkeypatch.setattr(search.config, "read_json", lambda _path: {"trial": [ids[6]]})
    preview = search.filter_issues
    assert not preview({"require": [ids[6]]})
    assert preview({"require": [ids[0], ids[6]]})[0]["cards"] == [ids[0], ids[6]]
    assert len(preview({"require": ids[:6]})[0]["cards"]) == 6
    assert preview({"require": [ids[7]]})[0]["reason"] == "H1 / Outfit 7: not on your account."
    assert not preview({"basis": "maxed", "require": [ids[7]]})
    banned = preview({"leader_card": ids[0], "exclude": [ids[0]]})
    assert banned == [{"reason": "H0 / Outfit 0: banned.", "cards": [ids[0]], "leader": True}]


def test_rating_run_searches_each_song_once_in_the_order_asked(monkeypatch):
    from hbweb import rating as route

    pool = [{"music_id": m, "difficulty": "EXPERT", "level": 25} for m in ("m1", "m2", "m3")]
    monkeypatch.setattr(rating_mode, "song_pool", lambda *a, **k: (pool, []))
    monkeypatch.setattr(rating_mode, "holomem_names", lambda: {"chr-00001": "One"})
    monkeypatch.setattr(rating_mode, "rating_doc", lambda: None)
    monkeypatch.setattr(rating_mode, "current_per_song", lambda doc, chr_id: {})
    opts = route.parse_run({"holomem": "chr-00001", "mode": "one", "songs": ["m3", "m1", "m3", "m3", "m1"]})
    assert [s["music_id"] for s in opts["songs"]] == ["m3", "m1"]


def test_rating_each_tries_the_other_chart_with_auto_too(monkeypatch):
    """A team per song tries each song's other chart (`_contender`) whether the run is played
    by hand or with AUTO; only `chart_check: false` turns it off."""
    from hbweb import rating as route

    pool = [{"music_id": "m1", "difficulty": "EXPERT", "level": 26}]
    monkeypatch.setattr(rating_mode, "song_pool", lambda *a, **k: (pool, []))
    monkeypatch.setattr(rating_mode, "holomem_names", lambda: {"chr-00001": "One"})
    monkeypatch.setattr(rating_mode, "rating_doc", lambda: None)
    monkeypatch.setattr(rating_mode, "current_per_song", lambda doc, chr_id: {})
    monkeypatch.setattr(route, "_contender", lambda s, lv: {"contender": {"difficulty": "HARD", "level": 18}})
    for body, checked in (({}, True), ({"auto": True}, True), ({"auto": True, "chart_check": False}, False)):
        opts = route.parse_run({"holomem": "chr-00001", "mode": "each", "songs": ["m1"], **body})
        assert ("contender" in opts["songs"][0]) is checked, body


@pytest.mark.parametrize(
    ("doc", "want"),
    [
        (None, "unknown"),
        ({"ratings": {}}, "unknown"),
        ({"owned_songs": []}, "empty"),
        ({"owned_songs": ["m1"]}, "known"),
    ],
)
def test_owned_songs_known_empty_or_unknown(doc, want):
    assert rating_mode.ownership(doc) == want
