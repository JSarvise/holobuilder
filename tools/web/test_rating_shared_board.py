"""A Holomem Rating team for every song on ONE board (`ondemand.Engine.search_merged` with a
`board_cast`): a row's detail -- `/api/row-detail` with the song the page shows, the search's own
`shared_board` and the row's `common_board` -- is the row's number on every chart, Expected and
Max. The setup is the one the row is rated on (`common_board.rating_setup`): within the wallet
the plan played as one setup, else the team's common setup; never a board of the shown song's
own, and nothing planned again for the detail.

Real data (the account's cards, boards and wallet, `charts_all.json`); SKIPS when it is
absent. Read-only (test_no_writes.py)."""

from __future__ import annotations

import pytest
from hbweb import search as routes  # first: it puts the web's modules on the path

HOLOMEM = "chr-00031"  # Momosuzu Nene: solo and group songs, so the cast has no common scope
LEADER = "card-00031-5-uniq-0105-00"
MEMBERS = (
    "card-00031-5-uniq-0105-00",
    "card-00034-5-uniq-0027-00",
    "card-03001-5-uniq-0033-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
)
# "My cards, upgraded" at level max, boards planned within the wallet (the page's default)
LEVERS = {
    "level": "max",
    "bloom": "account",
    "keep_higher": True,
    "sp_training": "4",
    "all_invited": False,
    "no_refund": False,
    "branches": "GBRY",
    "targets": [],
    "boards": "plan",
    "max_points": False,
    "infinite": False,
    "max_resets": None,
    "reset_min_gain": 0,
}


def _charts() -> tuple[tuple[str, ...], list[str]]:
    """A group song of hers, then a solo one (EXPERT): the board is planned for the first."""
    import leaf_inputs

    try:
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")).charts
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"charts_all.json absent: {exc}")
    sung = sorted(k for k, c in library.items() if k.endswith("/EXPERT") and HOLOMEM in (c.singers or ()))
    group = [k for k in sung if library[k].singer_type == "group"][:1]
    solo = [k for k in sung if library[k].singer_type == "solo"][:1]
    if not group or not solo:
        pytest.skip("no group and solo EXPERT chart of hers on disk")
    keys = (*group, *solo)
    return keys, [library[k].singer_type for k in keys]


@pytest.mark.parametrize("infinite", [False, True], ids=["planned-in-wallet", "developed"])
def test_a_shared_board_rows_detail_is_the_row_on_every_chart(infinite):
    import ondemand
    import rating_mode

    keys, types = _charts()
    levers = {**LEVERS, "infinite": infinite}
    a = ondemand.parse_assumptions(levers)
    assert a.replan is not infinite
    cast = rating_mode.one_board_cast(HOLOMEM, types)
    try:
        eng = ondemand.Engine(
            "account",
            rating_mode.ENGINE_DIFFICULTY,
            workers=1,
            assumptions=a,
            chart_keys=keys,
            board_cast=cast,
        )
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    try:
        try:
            # the team alone in the pool: the search is quick, the board and its scoring are not
            others = tuple(c.id for c in eng.reps if c.id not in {LEADER, *MEMBERS})
            doc = eng.search_merged(
                ondemand.Filters(leader_card=LEADER, require=MEMBERS, exclude=others),
                objective="expected",
                top=1,
                assumptions=a,
            )
        except KeyError as exc:
            pytest.skip(f"the team is not in this account's pool: {exc}")
    finally:
        eng.close()
    assert doc["shared_board"] == {"charts": list(keys), "cast": [HOLOMEM], "scope": ""}
    row = doc["rows"][0]
    cards = [row["leader"], *row["members"]]
    for c in row["charts"]:
        music, difficulty = c["key"].split("/")
        # the body the page sends for this song (opt-rating.js -> opt-score.js `after`)
        body = {
            "song": music,
            "difficulty": difficulty,
            "basis": "account-levelmax",
            "cards": cards,
            "refine": False,
            "assumptions": levers,
            "platform": "mobile",
            "auto": False,
            "shared_board": doc["shared_board"],
            "common_board": row["common_board"],
            "as_is": False,
        }
        got = routes.row_figures(routes.row_request(body), body)
        assert (got["song_est"], got["song_max"]) == (c["expected"], c["max"]), c["key"]
        # the setup is the row's: nothing planned for the song shown
        assert got["plan_song"] is None
        # ... and its Connect cards, card by card: the team's sockets and every bench socket
        setup = row["common_board"]
        filled = {c: v for c, v in setup["bench_slots"].items() if v}
        assert filled, "the test team's setup deals no bench card"
        assert {c: v for c, v in got["bench_slots"].items() if v} == filled
        assert {(p["chr"], p["socket"], p["card"]) for p in got["bench_sockets"]} == {
            (c, s, card) for c, v in filled.items() for s, card in v.items()
        }
        assert all(p["multiplier"] and p["multiplier"] > 1.0 for p in got["bench_sockets"])
        for chr_id, state in setup["team"].items():
            assert sorted(got["board_state"][chr_id]["nodes"]) == sorted(state["nodes"])
            assert got["board_state"][chr_id]["slots"] == state["slots"]
        if "bench_nodes" in setup:
            _plan_view_is_the_setup(cards, music, levers, got, setup)
        assert ("plan_optimal" in got) is (not infinite)


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_boards_as_they_are_play_hard_where_it_rates_higher_and_open_as_listed(objective):
    """One setup on the account's boards as they are: with a song's HARD in the search the row plays it
    where it scores higher, every other figure is the one it has without it, the rating only rises, and
    the detail the page asks for is the row on every chart it plays."""
    import ondemand
    import rating_mode

    holomem, leader = "chr-00027", "card-00027-5-uniq-0092-00"
    members = (
        "card-00002-5-uniq-0104-00",
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0107-00",
    )
    nominal = ("m0365/EXPERT", "m0095/EXPERT")
    levers = {**LEVERS, "boards": "as_is"}
    a = ondemand.parse_assumptions(levers)

    def searched(keys):
        try:
            eng = ondemand.Engine(
                "account",
                rating_mode.ENGINE_DIFFICULTY,
                workers=1,
                assumptions=a,
                chart_keys=keys,
                board_cast=frozenset({holomem}),
            )
        except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
            pytest.skip(f"account inputs absent: {exc}")
        try:
            others = tuple(c.id for c in eng.reps if c.id not in {leader, *members})
            filters = ondemand.Filters(leader_card=leader, require=members, exclude=others)
            return eng.search_merged(filters, objective=objective, top=1, assumptions=a)
        except KeyError as exc:
            pytest.skip(f"the team is not in this account's pool: {exc}")
        finally:
            eng.close()

    alone, doc = searched(nominal), searched((*nominal, "m0365/HARD", "m0095/HARD"))
    before, row = alone["rows"][0], doc["rows"][0]
    assert [c["key"] for c in row["charts"]] == ["m0365/HARD", "m0095/EXPERT"]
    assert row["charts"][1] == before["charts"][1]
    assert row["charts"][0][objective] > before["charts"][0][objective]
    assert row["rating"] > before["rating"]
    for c in row["charts"]:
        music, difficulty = c["key"].split("/")
        body = {
            "song": music,
            "difficulty": difficulty,
            "basis": "account",
            "cards": [row["leader"], *row["members"]],
            "refine": c["refined"],
            "assumptions": levers,
            "platform": "mobile",
            "auto": False,
            "shared_board": doc["shared_board"],
            "as_is": False,
            **({"objective": "max"} if objective == "max" else {}),
        }
        got = routes.row_figures(routes.row_request(body), body)
        assert (got["song_est"], got["song_max"]) == (c["expected"], c["max"]), c["key"]


class _Reply:
    """What a route needs of its request handler: the body it reads, the answer it gives."""

    def __init__(self, body: dict) -> None:
        self.body, self.status, self.doc = body, None, None

    def body_or_empty(self) -> dict:
        return self.body

    def reply_json(self, status: int, doc: dict) -> None:
        self.status, self.doc = status, doc

    def reply_error(self, exc: Exception) -> None:
        raise exc


def _plan_view_is_the_setup(cards, music, levers, detail, setup) -> None:
    """The plan view of a row within the wallet (`/api/board-plan-account`, the body the page
    sends: the detail's boards and bench cards, the row's setup): every board ends on the setup's
    nodes, and every socket the setup fills shows that card, or one that connects the same (the
    account's own card is kept where it is equivalent). No card is in two sockets."""
    from hbweb import basis, boardplan

    reply = _Reply(
        {
            "cards": cards,
            "song": music,
            "assumptions": levers,
            "board_state": detail["board_state"],
            "bench_slots": detail["bench_slots"],
            "common_board": setup,
        }
    )
    boardplan.serve_board_plan_account(reply)
    assert reply.status == 200, reply.doc
    doc = reply.doc
    assert doc["plan_optimal"] == setup.get("plan_optimal")
    groups = boardplan.connect_groups(basis.load_precompute())
    wanted = {**{c: v["slots"] for c, v in setup["team"].items()}, **setup["bench_slots"]}
    nodes = {**setup["bench_nodes"], **{c: v["nodes"] for c, v in setup["team"].items()}}
    shown: list[str] = []
    for c in doc["characters"]:
        plan = c.get("plan") or {}
        assert set(plan["optimised_nodes"]) - {"S-001"} == set(nodes[c["chr"]]) - {"S-001"}, c["chr"]
        placed = {s["socket"]: s["recommended_card"] for s in c["sockets"] if s.get("recommended_card")}
        shown.extend(placed.values())
        for socket, card in (wanted.get(c["chr"]) or {}).items():
            if card:
                assert placed.get(socket) == card or (
                    groups.get(card) is not None and groups.get(placed.get(socket)) == groups.get(card)
                ), (c["chr"], socket, card, placed.get(socket))
    assert len(shown) == len(set(shown))


def test_a_shared_board_names_only_its_own_charts():
    body = {
        "song": "m0099",
        "difficulty": "EXPERT",
        "cards": [LEADER, *MEMBERS],
        "shared_board": {"charts": "m0099/EXPERT", "cast": [HOLOMEM]},
    }
    with pytest.raises(Exception, match="shared_board"):
        routes.row_request(body)


@pytest.mark.parametrize(
    ("keys", "objective"),
    [
        (("m0022/EXPERT",), "expected"),
        (("m0303/EXPERT",), "max"),
        (("m0022/HARD", "m0303/EXPERT"), "max"),
    ],
)
def test_a_per_song_boards_detail_reproduces_both_served_figures(keys, objective):
    import ondemand

    leader = "card-00001-5-uniq-0000-00"
    members = (
        leader,
        "card-00002-5-uniq-0104-00",
        "card-00010-5-uniq-0010-00",
        "card-00011-5-uniq-0011-00",
        "card-00015-5-uniq-0003-00",
    )
    if not (ondemand.DUMPS / "charts_all.json").is_file():
        pytest.skip("needs the chart library")
    eng = ondemand.Engine("maxed", "EXPERT", workers=1, chart_keys=keys)
    try:
        others = tuple(c.id for c in eng.reps if c.id not in members)
        doc = eng.search_merged(
            ondemand.Filters(leader_card=leader, require=members, exclude=others),
            objective=objective,
            current={"other-song": 171},
            top=1,
        )
    finally:
        eng.close()
    row = doc["rows"][0]
    assert row["rating"] == 171 + sum(c["rating"] for c in row["charts"])
    for c in row["charts"]:
        music, difficulty = c["key"].split("/")
        body = {
            "song": music,
            "difficulty": difficulty,
            "basis": "maxed",
            "cards": [row["leader"], *row["members"]],
            "refine": c["refined"],
            "as_is": False,
            # the page sends a Max-ranked row's objective (opt-rating.js `plan_objective`)
            **({"objective": "max"} if objective == "max" else {}),
        }
        figures = routes.row_figures(routes.row_request(body), body)
        assert (figures["song_est"], figures["song_max"]) == (c["expected"], c["max"])


@pytest.mark.parametrize(
    ("boards", "objective"),
    [("as_is", "max"), ("as_is", "expected"), ("plan", "max"), ("plan", "expected")],
)
def test_one_team_on_per_song_boards_opens_as_it_is_listed(boards, objective):
    """One team for every song, each song on boards of its own (the account's as they are, or
    planned within the wallet): a row's detail, asked as the page asks it, is the row's Expected
    and Max on every chart. Ranked by Max, list and detail play the slot order that is best for
    the Max, on boards planned for the Max."""
    import ondemand
    import rating_mode

    keys, _types = _charts()
    levers = {**LEVERS, "boards": boards}
    a = ondemand.parse_assumptions(levers)
    assert a.replan is (boards == "plan")
    try:
        eng = ondemand.Engine(
            "account", rating_mode.ENGINE_DIFFICULTY, workers=1, assumptions=a, chart_keys=keys
        )
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    try:
        try:
            others = tuple(c.id for c in eng.reps if c.id not in {LEADER, *MEMBERS})
            doc = eng.search_merged(
                ondemand.Filters(leader_card=LEADER, require=MEMBERS, exclude=others),
                objective=objective,
                top=1,
                assumptions=a,
            )
        except KeyError as exc:
            pytest.skip(f"the team is not in this account's pool: {exc}")
    finally:
        eng.close()
    assert doc["one_board"] is False and doc["ranked_by"] == objective
    row = doc["rows"][0]
    assert len(row["charts"]) == len(keys)
    for c in row["charts"]:
        music, difficulty = c["key"].split("/")
        body = {
            "song": music,
            "difficulty": difficulty,
            "basis": "account-levelmax",
            "cards": [row["leader"], *row["members"]],
            "refine": c["refined"],
            "assumptions": levers,
            "platform": "mobile",
            "auto": False,
            "as_is": False,
            **({"objective": "max"} if objective == "max" else {}),
        }
        got = routes.row_figures(routes.row_request(body), body)
        assert (got["song_est"], got["song_max"]) == (c["expected"], c["max"]), c["key"]
        assert got["song_max"] >= got["song_est"]


def test_two_selections_planned_for_the_same_chart_keep_their_own_plans(monkeypatch):
    """ONE setup for every song is planned for one chart of the selection (here the group song)
    and judged on every chart selected. Two selections that share that chart are two plans: the
    second, searched after the first in one process, is carried none of the first's plans and is
    the row it is when searched alone."""
    import leaf_inputs
    import materials_plan
    import ondemand
    import rating_mode

    keys, _types = _charts()
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")).charts
    solos = sorted(
        k
        for k, c in library.items()
        if k.endswith("/EXPERT") and HOLOMEM in (c.singers or ()) and c.singer_type == "solo"
    )
    if len(solos) < 2:
        pytest.skip("fewer than two solo EXPERT charts of hers on disk")
    selections = [(keys[0], solos[0]), (keys[0], solos[1])]
    a = ondemand.parse_assumptions(LEVERS)
    carried: list = []
    plain = materials_plan.carried_plan

    def spied(*args):
        got = plain(*args)
        carried.append(got)
        return got

    monkeypatch.setattr(materials_plan, "carried_plan", spied)

    def searched(chart_keys):
        cast = rating_mode.one_board_cast(HOLOMEM, [library[k].singer_type for k in chart_keys])
        try:
            eng = ondemand.Engine(
                "account",
                rating_mode.ENGINE_DIFFICULTY,
                workers=1,
                assumptions=a,
                chart_keys=chart_keys,
                board_cast=cast,
            )
        except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
            pytest.skip(f"account inputs absent: {exc}")
        try:
            assert ondemand.shared_plan_chart(eng.chart_keys, eng.charts, cast) == keys[0]
            others = tuple(c.id for c in eng.reps if c.id not in {LEADER, *MEMBERS})
            try:
                doc = eng.search_merged(
                    ondemand.Filters(leader_card=LEADER, require=MEMBERS, exclude=others),
                    objective="max",
                    top=1,
                    assumptions=a,
                )
            except KeyError as exc:
                pytest.skip(f"the team is not in this account's pool: {exc}")
        finally:
            eng.close()
        row = doc["rows"][0]
        return {k: row[k] for k in ("leader", "members", "rating", "charts", "common_board")}

    monkeypatch.setattr(materials_plan, "_PLANS", {})
    searched(selections[0])
    del carried[:]
    warm = searched(selections[1])
    assert carried and all(plan is None for plan in carried)
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    cold = searched(selections[1])
    assert warm == cold


def test_a_shared_board_row_keeps_its_detail_with_the_deal_searched_by_the_rating(monkeypatch):
    """A row on ONE setup for every song is served with the
    deal searched by its rating: never a lower rating than without it, and the row's detail is
    still the row on every chart, Expected and Max, with the setup's cards card by card."""
    import connect_exact
    import ondemand
    import rating_mode

    keys, types = _charts()
    a = ondemand.parse_assumptions(LEVERS)
    cast = rating_mode.one_board_cast(HOLOMEM, types)
    docs = {}
    for on, extra in ((False, -1), (True, connect_exact.RATING_ROWS_EXTRA)):
        # one row asked: with -1 more no row's deal is searched
        monkeypatch.setattr(connect_exact, "RATING_ROWS_EXTRA", extra)
        try:
            eng = ondemand.Engine(
                "account",
                rating_mode.ENGINE_DIFFICULTY,
                workers=1,
                assumptions=a,
                chart_keys=keys,
                board_cast=cast,
            )
        except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
            pytest.skip(f"account inputs absent: {exc}")
        try:
            try:
                others = tuple(c.id for c in eng.reps if c.id not in {LEADER, *MEMBERS})
                docs[on] = eng.search_merged(
                    ondemand.Filters(leader_card=LEADER, require=MEMBERS, exclude=others),
                    objective="max",
                    top=1,
                    assumptions=a,
                )
            except KeyError as exc:
                pytest.skip(f"the team is not in this account's pool: {exc}")
        finally:
            eng.close()
    plain, row = docs[False]["rows"][0], docs[True]["rows"][0]
    assert row["rating"] >= plain["rating"]
    assert sum(c["max"] for c in row["charts"]) >= sum(c["max"] for c in plain["charts"])
    cards = [row["leader"], *row["members"]]
    for c in row["charts"]:
        music, difficulty = c["key"].split("/")
        body = {
            "song": music,
            "difficulty": difficulty,
            "basis": "account-levelmax",
            "cards": cards,
            "refine": False,
            "assumptions": LEVERS,
            "platform": "mobile",
            "auto": False,
            "shared_board": docs[True]["shared_board"],
            "common_board": row["common_board"],
            "as_is": False,
            # ranked by Max: the page asks the detail at the slot order best for the Max
            "objective": "max",
        }
        got = routes.row_figures(routes.row_request(body), body)
        assert (got["song_est"], got["song_max"]) == (c["expected"], c["max"]), c["key"]
        setup = row["common_board"]
        for chr_id, state in setup["team"].items():
            assert got["board_state"][chr_id]["slots"] == state["slots"]
        shown = [card for v in setup["team"].values() for card in v["slots"].values()]
        shown += [card for v in setup["bench_slots"].values() for card in v.values()]
        assert len(shown) == len(set(shown))  # each card in one socket


def test_a_shared_plan_is_judged_on_each_songs_first_chart(monkeypatch):
    """A song listed at both difficulties is planned on the first, as the search plans the team
    (`Engine.search_merged`); the leaf keeps every chart, to rate them all."""
    import dataclasses
    from types import SimpleNamespace

    import leaf_inputs
    import ondemand
    import row_detail

    from hbuilder.solver import parallel_refine

    @dataclasses.dataclass
    class Leaf:
        charts: tuple = ()
        board_per_chart: bool = True
        board_cast: object = None

    keys = ["m1/EXPERT", "m1/HARD", "m2/EXPERT", "m2/HARD"]
    library = {k: SimpleNamespace(music_id=k[:2], difficulty=k[3:]) for k in keys}
    monkeypatch.setattr(leaf_inputs, "chart_library", lambda path: SimpleNamespace(charts=library))
    monkeypatch.setattr(row_detail, "_leaf_inputs", lambda *_a: {"ctx": Leaf()})
    monkeypatch.setattr(ondemand, "shared_plan_chart", lambda *_a: "m1/EXPERT")
    monkeypatch.setattr(parallel_refine, "shared_sings", lambda ctx: None)
    built, chart, _song, _sings, judged = row_detail._shared_board(
        "account", "m2", "HARD", {"charts": keys}, None, None
    )
    assert judged == (0, 2) and chart is library["m2/HARD"]
    assert built["ctx"].charts == tuple(library.values())


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_a_frozen_blue_branch_is_planned_like_its_detail(monkeypatch, objective):
    """Each song on its own boards with the blue branch left out: the row's plan is the joint planner's,
    its detail makes the same one from nothing, and no board's blue nodes move."""
    import board_plan_solver
    import materials_plan
    import ondemand
    import rating_mode
    import row_detail

    keys, _types = _charts()
    a = ondemand.parse_assumptions({**LEVERS, "infinite": False, "branches": "GRY"})
    others_plan: list = []
    solve = board_plan_solver.solve_team_board

    def told(**kw):
        if kw.get("joint") is None:
            others_plan.append(kw.get("song"))
        return solve(**kw)

    monkeypatch.setattr(board_plan_solver, "solve_team_board", told)
    served: dict = {}
    plan_for = materials_plan.plan_for

    def kept(leader, members, song, opts, **kw):
        served[song] = plan_for(leader, members, song, opts, **kw)
        return served[song]

    monkeypatch.setattr(materials_plan, "plan_for", kept)
    try:
        eng = ondemand.Engine(
            "account", rating_mode.ENGINE_DIFFICULTY, workers=1, assumptions=a, chart_keys=keys
        )
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    try:
        others = tuple(c.id for c in eng.reps if c.id not in {LEADER, *MEMBERS})
        doc = eng.search_merged(
            ondemand.Filters(leader_card=LEADER, require=MEMBERS, exclude=others),
            objective=objective,
            top=1,
            assumptions=a,
        )
    except KeyError as exc:
        pytest.skip(f"the team is not in this account's pool: {exc}")
    finally:
        eng.close()
    row = doc["rows"][0]
    searched, account = dict(served), materials_plan._read("board_state.json")
    assert searched and not others_plan
    for key in keys:
        music, difficulty = key.split("/")
        materials_plan._PLANS.clear()
        whole, _optimal = row_detail.row_whole_plan(
            "account",
            music,
            difficulty,
            row["leader"],
            row["members"],
            assumptions=a,
            play=("mobile", False),
            objective=objective,
        )
        plan = searched[materials_plan.chart_song(music, difficulty)][2]
        assert {c: sorted(v["nodes"]) for c, v in whole.items()} == {
            c: sorted(v["nodes"]) for c, v in plan.items()
        }
        for c, v in whole.items():
            held = (account.get(c) or {}).get("nodes") or ()
            assert {n for n in v["nodes"] if n[0] == "B"} == {n for n in held if n[0] == "B"}, c
    assert not others_plan
