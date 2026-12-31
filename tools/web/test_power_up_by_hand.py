"""A Member Power-Up set by hand (`power_up`, permyriad) in every request the Optimizer makes.

Two promises: a request without one is the request it was (same play, same options, same keys), and a
request with one is scored with it on every route, on the account's cards and on a Maxed account's,
with an answer of its own."""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import certificate
import event_mode
import hbteam
import materials_plan
import ondemand
import pytest

from hbuilder.domain.scoring_config import load_scoring_config

HERE = Path(__file__).resolve().parent
CFG = load_scoring_config(HERE.parents[1] / "config.json")
_ACCOUNT = (ondemand.DUMPS / "board_state.json").exists()
needs_account = pytest.mark.skipif(not _ACCOUNT, reason="needs the account's data (gitignored)")
BAD = [-1, 5001, 9.77, True, "abc"]
STAGE = (200, ("chr-00001",))

TEAM = [
    "card-00031-5-uniq-0105-00",
    "card-00031-5-uniq-0105-00",
    "card-00034-5-uniq-0027-00",
    "card-03001-5-uniq-0033-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
]


def _ctx():
    return dataclasses.make_dataclass("Ctx", [("cfg", object)])(CFG)


def _post(url, obj):
    req = urllib.request.Request(
        url, data=json.dumps(obj).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# -- nothing set: nothing moves ------------------------------------------------
@pytest.mark.parametrize("body", [{}, {"power_up": None}, {"power_up": ""}])
def test_without_a_value_every_key_is_the_one_it_was(body):
    play = ondemand.parse_play(body)
    assert play == ("mobile", False, 0.0) == ondemand.full_play(play)
    assert ondemand.play_payload(play) == {"platform": "mobile", "auto": False}
    cfg = ondemand.with_play(_ctx(), play).cfg
    assert cfg == CFG and "member_power_up" not in json.loads(certificate.cfg_json(cfg))
    opts = ondemand.parse_assumptions({"level": "max"}).plan_opts("expected")
    assert materials_plan.power_up_opts(opts, None) is opts
    event = event_mode.parse_event_body({"song": "m0342", **body})
    assert "power_up" not in event and event == event_mode.parse_event_body({"song": "m0342"})


# -- a value: read, applied, and kept apart ------------------------------------
def test_the_play_carries_it_beside_a_stage_bonus():
    play = ondemand.parse_play({"power_up": 0, "formation": {"permil": STAGE[0], "chr_ids": list(STAGE[1])}})
    assert play == ("mobile", False, 0.0, 0, STAGE) == ondemand.full_play(play)
    # a route drops the stage's bonus, never the player's Power-Up, and adds the next stage's
    assert ondemand.without_formation(play) == ("mobile", False, 0.0, 0)
    assert ondemand.play_extras((*ondemand.without_formation(play), STAGE)) == (0, STAGE)
    assert ondemand.play_payload(play)["power_up"] == 0
    cfg = ondemand.with_play(_ctx(), play).cfg
    assert cfg.account.power_up_permyriad == 0 and cfg.formation == STAGE


@pytest.mark.parametrize("value", [0, 1234, 5000])
def test_a_play_read_back_from_json_or_with_another_number_type_is_the_same_one(value):
    np = pytest.importorskip("numpy")
    play = ondemand.parse_play(
        {"power_up": value, "formation": {"permil": STAGE[0], "chr_ids": list(STAGE[1])}}
    )
    for again in (
        json.loads(json.dumps(play)),
        (*play[:3], np.int64(value), STAGE),
        (*play[:3], STAGE, value),
    ):
        full = ondemand.full_play(again)
        assert full == play and hash(full) == hash(play) and type(full[3]) is int
        assert ondemand.play_payload(again) == ondemand.play_payload(play)
        assert ondemand.full_play(ondemand.without_formation(again)) == play[:4]


@pytest.mark.parametrize("part", [True, False, 12.5, "977"])
def test_a_part_a_play_cannot_have_is_refused_and_never_dropped(part):
    with pytest.raises(TypeError, match="play"):
        ondemand.full_play(("mobile", False, 0.0, part))


def test_two_values_never_share_a_key():
    plays = [ondemand.parse_play(b) for b in ({}, {"power_up": 0}, {"power_up": 977}, {"power_up": 978})]
    assert len({ondemand.full_play(p) for p in plays}) == 4  # the engine's slot
    cfgs = [ondemand.with_play(_ctx(), p).cfg for p in plays]
    assert len({certificate.cfg_json(c) for c in cfgs}) == 4
    opts = ondemand.parse_assumptions({}).plan_opts("expected")
    plans = [materials_plan.power_up_opts(opts, c.member_power_up) for c in cfgs]
    assert len({materials_plan._plan_key("L", ("M",), "m0342", p) for p in plans}) == 4
    bodies = [{}, {"power_up": 0}, {"power_up": 977}, {"power_up": 978}]
    event = SimpleNamespace(name="event")
    served = {
        event_mode.served_request(event_mode.parse_event_body({"song": "m0342", **b}), event) for b in bodies
    }
    assert len(served) == 4


def test_the_event_and_the_exported_file_name_it():
    assert event_mode.parse_event_body({"song": "m0342", "power_up": 977})["power_up"] == 977
    for raw in BAD:
        with pytest.raises(event_mode.EventRequestError):
            event_mode.parse_event_body({"song": "m0342", "power_up": raw})
    assert "power_up" in hbteam.REQUEST_KEYS


@needs_account
@pytest.mark.parametrize("basis", ["account", "upgraded", "maxed"])
def test_every_card_choice_scores_with_it(basis):
    if basis == "maxed":
        import leaf_inputs

        ctx = leaf_inputs.leaf_inputs("maxed", "EXPERT")["ctx"]
    else:
        levers = {"level": "max", "bloom": 5} if basis == "upgraded" else {}
        ctx = ondemand.build_inputs(ondemand.parse_assumptions(levers), "EXPERT")["ctx"]
    own = ctx.cfg.account
    played = ondemand.with_play(ctx, ondemand.parse_play({"power_up": 1234})).cfg.account
    assert own.power_up_permyriad != 1234
    assert played == dataclasses.replace(own, power_up_permyriad=1234, power_up_permyriad_is_auto=False)
    assert ondemand.with_play(ctx, ondemand.parse_play({})).cfg.account == own


@needs_account
def test_the_planner_values_its_nodes_at_the_same_rate():
    import tree_optimise as to

    levers = ("account", "account", "account", False)
    own, typed = (
        to.Oracle(pool_size=1, scenario="account", quiet=True, levers=at) for at in (levers, (*levers, 1234))
    )
    assert typed.base_cfg.account.power_up_permyriad == 1234 != own.base_cfg.account.power_up_permyriad
    assert own.base_cfg.member_power_up is None


# -- the routes ----------------------------------------------------------------
ROUTES = {
    "/api/search": {"song": "m0342", "basis": "account", "assumptions": {}},
    "/api/event/run": {"objective": "event_points", "song": "m0342"},
    "/api/rating/run": {"holomem": "chr-00001", "mode": "each", "owned_only": False},
    "/api/row-detail": {"song": "m0342", "basis": "account", "cards": TEAM},
    "/api/timeline": {"song": "m0342", "basis": "account", "cards": TEAM},
    "/api/compare": {"teams": [TEAM, TEAM], "basis": "account", "board": "off"},
    "/api/board-plan-account": {"cards": TEAM, "song": "m0342", "assumptions": {"boards": "plan"}},
}


@needs_account
@pytest.mark.parametrize("route", ROUTES)
def test_a_value_out_of_range_is_refused(web_base, route):
    for raw in BAD:
        status, doc = _post(web_base + route, {**ROUTES[route], "power_up": raw})
        assert status == 400 and "ower" in doc["error"], (raw, status, doc)


@pytest.mark.parametrize("raw", BAD)
def test_the_reader_challenge_live_and_the_searches_share_refuses_it_too(raw):
    with pytest.raises(ValueError, match="ower"):
        ondemand.parse_play({"power_up": raw, "formation": {"permil": 200, "chr_ids": ["chr-00001"]}})


@needs_account
@pytest.mark.parametrize("basis", ["account", "maxed"])
def test_a_team_scores_more_with_a_higher_rate_and_the_same_with_its_own(web_base, basis):
    def detail(**extra):
        body = {"song": "m0342", "difficulty": "EXPERT", "basis": basis, "cards": TEAM, "refine": False}
        status, doc = _post(web_base + "/api/row-detail", {**body, **extra})
        if status != 200:
            pytest.skip(f"the row cannot be opened on this install: {doc}")
        return doc

    with urllib.request.urlopen(web_base + "/api/meta" + ("?basis=maxed" if basis == "maxed" else "")) as r:
        meta = json.loads(r.read())
    own = (meta["assumed"] if basis == "maxed" else meta)["power_up_permyriad"]
    plain, same, zero, high = detail(), detail(power_up=own), detail(power_up=0), detail(power_up=5000)
    assert plain["song_est"] == same["song_est"] and plain["panel"] == same["panel"]
    assert zero["song_est"] < plain["song_est"] < high["song_est"]
    assert zero["panel"]["power_up"] == 0 < plain["panel"]["power_up"] < high["panel"]["power_up"]


@needs_account
def test_the_comparison_scores_with_it_and_says_so(web_base):
    def headline(**extra):
        status, doc = _post(web_base + "/api/compare", {**ROUTES["/api/compare"], **extra})
        assert status == 200, doc
        return doc["teams"][0]["score"]["headline"], doc["assumptions"].get("power_up")

    (own, none), (high, said) = headline(), headline(power_up=5000)
    assert none is None and said == 5000 and high > own


def test_a_challenge_live_stage_reads_it_beside_its_own_bonus(monkeypatch):
    from hbweb import tower

    stage = SimpleNamespace(number=1, formation=STAGE)
    monkeypatch.setattr(tower, "_pick_stage", lambda _body: (SimpleNamespace(id="t"), stage))
    monkeypatch.setattr(tower, "_charts", lambda *_a, **_k: {"m0342": ["m0342/EXPERT"]})
    assert tower.parse_run({"power_up": 1234})["play"] == ("mobile", False, 0.0, 1234, STAGE)
    assert tower.parse_run({})["play"] == ("mobile", False, 0.0, STAGE)


def test_every_stage_of_a_route_keeps_it_and_takes_its_own_bonus(monkeypatch):
    import tower_options
    import tower_route_pool

    play = ondemand.parse_play({"power_up": 1234, "formation": {"permil": 100, "chr_ids": ["chr-00009"]}})
    fields = dict.fromkeys(("tower", "min_chance", "limit", "assumptions", "filters"))
    route = SimpleNamespace(**fields, play=play, charts={1: {}, 2: {}})
    asked = [
        tower_options.StageWays._opts(route, SimpleNamespace(number=n, formation=bonus))["play"]
        for n, bonus in ((1, STAGE), (2, None))
    ]
    assert asked == [("mobile", False, 0.0, 1234, STAGE), ("mobile", False, 0.0, 1234)]
    # the leaf a worker process builds for each of them
    monkeypatch.setattr(
        tower_route_pool,
        "evaluate",
        lambda leaf, *_: (leaf.cfg.account.power_up_permyriad, leaf.cfg.formation),
    )
    local = _ctx(), {}, None, None, None
    work = tuple((k, at, ("lead", ()), 0) for k, at in enumerate(asked))
    assert tower_route_pool._judge((work,), local) == ((0, (1234, STAGE)), (1, (1234, None)))


@needs_account
def test_a_holomem_rating_reads_it(web_base):
    from hbweb import rating

    body = ROUTES["/api/rating/run"]
    assert rating.parse_run({**body, "power_up": 1234})["play"] == ("mobile", False, 0.0, 1234)
    assert rating.parse_run(body)["play"] == ("mobile", False, 0.0)


# -- the page --------------------------------------------------------------------
def test_the_page_keeps_one_value_per_card_choice_and_sends_the_shown_one():
    """`test_power_up_field.cjs` runs the options sheet's field and the requests built from it."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the pages' code cannot be run here")
    out = subprocess.run(
        [node, str(HERE / "test_power_up_field.cjs"), str(HERE / "static")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
