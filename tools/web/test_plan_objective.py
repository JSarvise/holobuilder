"""The objective a run asks for reaches every phase of its boards (`hbuilder.solver.objective`).

For each modality that plans boards within the account's materials, one team is pinned and the
modality's own route is run for the expectation and for the Max, in this process (one worker),
under `objective.trace()`:

* every phase the route goes through -- the teams it plans and their screen, the purchase of
  nodes, the Connect deal, the refinement, the slot order its figures are read at and the order
  of its rows -- is told the objective asked for, and no phase is told another one;
* on the same team and wallet, the plan made for the Max has a Max at least as high as the plan
  made for the expectation, and the plan made for the expectation an expectation at least as
  high; the teams are chosen where the two objectives buy different boards, so the two plans
  differ and each wins its own figure;
* the row's figures are those of its own `/api/row-detail`, asked as the page asks it: the
  expectation and the Max at one slot order, the objective's (in Multi Live its split too);
* the Connect deal of one setup for every song is searched by the figure the row is rated by:
  the batch gives the setup's own deal the leaf's score for the objective on every chart.

Real data (the account's cards, boards and wallet, the charts and the event bundle); SKIPS when
it is absent. Read-only (test_no_writes.py). About a minute per modality."""

from __future__ import annotations

import pytest
from hbweb import search as routes  # first: it puts the web's modules on the path

from hbuilder.solver import objective as obj

PLAN = {
    "level": "account",
    "bloom": "account",
    "keep_higher": False,
    "sp_training": "account",
    "all_invited": False,
    "no_refund": False,
    "branches": "GBRY",
    "targets": [],
    "boards": "plan",
    "max_points": False,
    "infinite": False,
    "max_resets": None,
    "reset_min_gain": 0.01,
}
PLAY = {"difficulty": "EXPERT", "platform": "mobile", "auto": False}

# Score (m0342) and Event Song Score (m0405): a team whose activation-chance nodes are worth
# something to the expectation and nothing to the Max
SCORE_SONG = "m0342"
SCORE_TEAM = (
    "card-00006-4-cmmn-0000-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0038-00",
    ),
)
EVENT = "marathon_event-normal-010-chapter-01"
EVENT_SONG = "m0405"
# the slot order best for the Max is not the expectation's on this team's plan for the Max, so a
# figure read at the wrong one shows (`_check_detail`'s `apart`)
EVENT_TEAM = (
    "card-04003-5-uniq-0044-00",
    (
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-00034-5-uniq-0027-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0038-00",
    ),
)
# Holomem Rating, Tokoyami Towa: Shallow Shadow (its HARD within the level) and a second song
RATING = {"holomem": "chr-00027", "max_level": 30, "owned_only": True, "songs": ["m0365", "m0095"]}
RATING_TEAM = (
    "card-00027-5-uniq-0092-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00031-5-uniq-0105-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0107-00",
        "card-04003-5-uniq-0044-00",
    ),
)
EVERY_PHASE = set(obj.PHASES)


def _phases(seen) -> dict[str, set]:
    out: dict[str, set] = {}
    for phase, got in seen:
        out.setdefault(phase, set()).add(got)
    return out


def _check_trace(seen, objective: str, phases: set[str]) -> None:
    """Every phase of `phases` was told `objective`, and nothing was told another objective."""
    got = _phases(seen)
    missing = phases - set(got)
    assert not missing, f"phases never told the objective: {sorted(missing)}"
    wrong = {phase: sorted(v) for phase, v in got.items() if v != {objective}}
    assert not wrong, f"phases told another objective than {objective!r}: {wrong}"


def _check_property(figures: dict[str, tuple[float, float]]) -> None:
    """`{objective: (expectation, Max)}` of one team's two plans: each plan wins its own figure,
    and the two plans are not the same plan."""
    (e_exp, m_exp), (e_max, m_max) = figures["expected"], figures["max"]
    assert m_max >= m_exp, f"the plan for the Max has a lower Max: {figures}"
    assert e_exp >= e_max, f"the plan for the expectation has a lower expectation: {figures}"
    assert m_max > m_exp and e_exp > e_max, f"the two objectives served the same board: {figures}"


def _check_detail(row: dict, objective: str, song: str, cards, want: dict, *, apart=False, **more) -> None:
    """The row's own detail, as the page asks it, gives the figures the row is served with
    (`want`: the detail's field -> the row's value, whole points). `apart`: on that board the
    expectation is higher at its own slot order than at the Max's, or the check would pass
    whichever order the row was read at."""
    import row_detail

    figures, own = row_detail.figures, []

    def watched(team, chart, cfg, **kw):
        own.append(row_detail.score_team_on_chart(team, chart, cfg).total_score)
        return figures(team, chart, cfg, **kw)

    body = {
        "song": song,
        "basis": "account",
        "cards": list(cards),
        "assumptions": PLAN,
        "refine": False,
        "as_is": False,
        "objective": objective,
        **PLAY,
        **more,
    }
    if row.get("member_order"):
        body["member_order"] = row["member_order"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(row_detail, "figures", watched)
        got = routes.row_figures(routes.row_request(body), body)
    assert {k: round(got[k]) for k in want} == {k: round(v) for k, v in want.items()}, (objective, song)
    assert not apart or own[0] > got["song_est"], "both slot orders give the same: the team proves nothing"


def _watch_deals(monkeypatch) -> list[tuple[list, list]]:
    """Every `connect_exact.setup_deal` of this process: `(the batch's figure of the setup's own
    deal on each chart, the leaf's figure for the objective there)`."""
    import connect_exact
    import row_detail
    import score_batch

    from hbuilder.solver.parallel_refine import MAX, evaluate

    solve, score, seen = connect_exact.setup_deal, score_batch.score, []

    def watched(ctx, by_id, tree_for, budget_for, leader_id, member_ids, data, records, by_max, account=None):
        first: list = []

        def recorded(moves):
            got = score(moves)
            if not first:  # the deal the setup came with is scored before any other
                first.extend(None if g is None else g[0] for g in got)
            return got

        with monkeypatch.context() as m:
            m.setattr(score_batch, "score", recorded)
            out = solve(
                ctx, by_id, tree_for, budget_for, leader_id, member_ids, data, records, by_max, account
            )
        if first:
            leaf = evaluate(
                row_detail.common_context(ctx, data, member_ids, leader_id),
                by_id,
                tree_for,
                budget_for,
                (leader_id, tuple(member_ids), None, False, MAX if by_max else False),
                plan_cache=None,
                per_chart=True,
            )
            seen.append((first, list(leaf)))
        return out

    monkeypatch.setattr(connect_exact, "setup_deal", watched)
    return seen


def _others(reps, team) -> tuple[str, ...]:
    leader, members = team
    return tuple(c.id for c in reps if c.id not in {leader, *members})


def _drain(job) -> dict:
    events = []
    while True:
        e = job.events.get(timeout=1800)
        events.append(e)
        if e["type"] == "end":
            break
    result = next((e for e in events if e["type"] == "result"), None)
    if result is None:
        errors = [e.get("message") for e in events if e["type"] == "error"]
        if any("not in this pool" in str(m) or "absent" in str(m) or "missing" in str(m) for m in errors):
            pytest.skip(f"inputs absent: {errors}")
        raise AssertionError(f"the job ended without a result: {errors}")
    return result["payload"]


@pytest.fixture(scope="module")
def assumptions():
    import ondemand

    return ondemand.parse_assumptions(PLAN)


def test_score_on_a_song_plans_every_phase_for_the_objective(assumptions):
    """Score on one song, boards within the materials (`Engine.search`)."""
    import ondemand

    try:
        eng = ondemand.Engine("account", "EXPERT", workers=1, assumptions=assumptions)
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    leader, members = SCORE_TEAM
    figures = {}
    try:
        if any(c not in eng.by_id for c in (leader, *members)):
            pytest.skip("the team is not in this account's pool")
        filters = ondemand.Filters(leader_card=leader, require=members, exclude=_others(eng.reps, SCORE_TEAM))
        for objective in ("expected", "max"):
            with obj.trace() as seen:
                got = eng.search(SCORE_SONG, filters, objective=objective, assumptions=assumptions, top=1)
            _check_trace(seen, objective, EVERY_PHASE)
            row = got["ranking"][0]
            figures[objective] = (row["best"], row["song_max"])
            want = {"song_est": row["best"], "song_max": row["song_max"]}
            _check_detail(row, objective, SCORE_SONG, (row["leader"], *row["members"]), want)
    finally:
        eng.close()
    _check_property(figures)


def test_in_general_plans_every_phase_for_the_objective(assumptions, compiled_kernels):
    """Every song within the materials (`Engine.search` with no song): one purchase and one setup a row
    for the objective, each song at whichever of its two charts the row is worth more on, and with a
    setup per song never less than on the one."""
    import ondemand
    import song_table

    try:
        eng = ondemand.Engine("account", "EXPERT", workers=1, assumptions=assumptions)
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    leader, members = SCORE_TEAM
    figures = {}
    try:
        if any(c not in eng.by_id for c in (leader, *members)):
            pytest.skip("the team is not in this account's pool")
        filters = ondemand.Filters(leader_card=leader, require=members, exclude=_others(eng.reps, SCORE_TEAM))
        asked = {"assumptions": assumptions, "top": 1}
        for objective in ("expected", "max"):
            figure = "song_max" if objective == "max" else "best"
            with obj.trace() as seen:
                plain = eng.search(None, filters, objective=objective, **asked)
            _check_trace(seen, objective, EVERY_PHASE)
            row = plain["ranking"][0]
            assert "played" not in row and row["common_board"]["bench_nodes"]
            figures[objective] = (row["best"], row["song_max"])
            # the level the player clears: some songs at their other chart, none worth less for it
            both = eng.search(None, filters, objective=objective, clears=40, **asked)["ranking"][0]
            at = {"expected": "expected", "max": "max"}[objective]
            pairs = list(zip(both["per_chart"][at], row["per_chart"][at]))
            assert both["played"] and all(a >= b for a, b in pairs)
            assert {int(k) for k in both["played"]} == {k for k, (a, b) in enumerate(pairs) if a > b}
            assert both["common_board"] == row["common_board"] and both[figure] > row[figure]
            # each song on its own Connect cards over the same purchases
            own = eng.search(None, filters, objective=objective, clears=40, setup="song", **asked)
            assert own["setup"] == "song"
            own = own["ranking"][0]
            # the row on its one setup, with the charts that average is taken on
            assert own["common"] == {
                "expected": both["best"],
                "max": both["song_max"],
                "played": both["played"],
            }
            assert own["own_songs"] and own[figure] > both[figure]
            assert all(a >= b for a, b in zip(own["per_chart"][at], both["per_chart"][at]))
            # a song of the row opened as the page opens it, at the chart the row plays it on: the team
            # planned for that song, never below the list's figure
            keys = {str(k): key for k, key in enumerate(plain["chart_keys"])} | own["played"]
            for k in (next(iter(own["played"])), "0"):
                song, difficulty = keys[k].split("/")
                body = {
                    "song": song,
                    "difficulty": difficulty,
                    "basis": "account",
                    "cards": [own["leader"], *own["members"]],
                    "assumptions": PLAN,
                    "as_is": False,
                    "objective": objective,
                    "refine": "common",
                    "common_board": own["common_board"],
                    "setup": "song",
                    **{x: v for x, v in PLAY.items() if x != "difficulty"},
                }
                with obj.trace() as seen:
                    got = routes.row_figures(routes.row_request(body), body)
                _check_trace(seen, objective, {obj.PURCHASE, obj.CONNECT, obj.ORDER})
                value = got["song_max" if objective == "max" else "song_est"]
                assert value >= own["per_chart"][at][int(k)]
                assert got["song_setup"]["planned"] is (value > own["per_chart"][at][int(k)])
            assert song_table.nodes_change(assumptions) is False
    finally:
        eng.close()
    _check_property(figures)


@pytest.mark.parametrize("multi", [False, True], ids=["solo", "multi"])
def test_event_song_score_plans_every_phase_for_its_sort(multi):
    """Event Song Score on the event song, boards within the materials, sorted by the expected
    score or by Max (`jobs.run_event_job`, the event page's route)."""
    import event_mode
    from hbweb import jobs

    figures = {}
    for rank, objective in ((None, "expected"), ("max", "max")):
        body = {
            "objective": "event_song",
            "song": EVENT_SONG,
            "event": EVENT,
            "boosts": 3,
            "top": 1,
            "basis": "account",
            "assumptions": PLAN,
            "certify": False,
            "workers": 1,
            "multi": multi,
            "leader_card": EVENT_TEAM[0],
            "require": list(EVENT_TEAM[1]),
            **PLAY,
            **({"rank": rank} if rank else {}),
        }
        try:
            opts = event_mode.parse_event_body(body)
        except Exception as exc:  # noqa: BLE001 - no event bundle on this install
            pytest.skip(f"event inputs absent: {exc}")
        # what the route adds (`hbweb.event`): the song's chart and no level cap
        opts.update(difficulty=PLAY["difficulty"], max_level=None)
        job = jobs.Job(job_id=f"objective-{rank}-{multi}")
        with obj.trace() as seen:
            jobs.run_event_job(job, opts)
            payload = _drain(job)
        row = payload["rows"][0]
        # the rows are pinned: the leader and her members are the team's, the rest excluded
        assert row["leader"]["id"] == EVENT_TEAM[0]
        assert sorted(c["id"] for c in row["members"]) == sorted(EVENT_TEAM[1])
        _check_trace(seen, objective, EVERY_PHASE)
        figures[objective] = (row["score"], row["song_max"])
        want = {"song_est": row["score"], "song_max": row["song_max"]}
        if multi:
            want.update(song_est_solo=row["song_est_solo"], multi_score=row["multi_score"])
        cards = (row["leader"]["id"], *(c["id"] for c in row["members"]))
        _check_detail(row, objective, EVENT_SONG, cards, want, apart=objective == "max", multi=multi)
    _check_property(figures)


@pytest.mark.parametrize("one_board", [True, False], ids=["one-setup", "per-song"])
def test_rating_one_team_plans_every_phase_for_the_objective(monkeypatch, one_board):
    """Holomem Rating, one team for every song (`hbweb.rating.run_job`): on ONE setup for every
    song, or each song on its own board with every song's other chart tried with the team."""
    from hbweb import jobs
    from hbweb import rating as rating_routes

    monkeypatch.setenv("HBUILDER_WEB_WORKERS", "1")
    leader, members = RATING_TEAM
    figures = {}
    deals = _watch_deals(monkeypatch)
    for objective in ("expected", "max"):
        body = {
            **RATING,
            "mode": "one",
            "one_board": one_board,
            "objective": objective,
            "teams": 1,
            "basis": "account",
            "assumptions": PLAN,
            "leader_card": leader,
            "require": list(members),
            **PLAY,
        }
        try:
            opts = rating_routes.parse_run(body)
        except Exception as exc:  # noqa: BLE001 - no rating inputs on this install
            pytest.skip(f"rating inputs absent: {exc}")
        job = jobs.Job(job_id=f"objective-{objective}-{one_board}")
        deals.clear()
        with obj.trace() as seen:
            rating_routes.run_job(job, opts)
            payload = _drain(job)
        row = payload["rows"][0]
        assert row["leader"] == leader and sorted(row["members"]) == sorted(members)
        _check_trace(seen, objective, EVERY_PHASE)
        figures[objective] = {c["key"]: (float(c["expected"]), float(c["max"])) for c in row["charts"]}
        assert bool(deals) is one_board
        for batch, leaf in deals:
            assert batch == leaf, f"the deal is searched by another figure than the {objective}"
        board = (
            {"shared_board": payload["shared_board"], "common_board": row["common_board"]}
            if one_board
            else {}
        )
        for c in row["charts"]:
            want = {"song_est": c["expected"], "song_max": c["max"]}
            at = {"difficulty": c["difficulty"], "refine": c["refined"], **board}
            _check_detail(row, objective, c["music_id"], (leader, *row["members"]), want, **at)
    # each objective may play a song at another of its charts: compared on the charts both play
    both = sorted(set(figures["expected"]) & set(figures["max"]))
    assert both, figures
    _check_property(
        {
            objective: (
                sum(figures[objective][k][0] for k in both),
                sum(figures[objective][k][1] for k in both),
            )
            for objective in figures
        }
    )
