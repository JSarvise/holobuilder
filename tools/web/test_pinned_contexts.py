"""A pinned request builds every leaf, pool and deal on the pinned sockets (`ondemand.build_inputs`,
the one place an account leaf is made): in each mode -- a song by the expectation and by the Max,
Event Song, Event Pt Multi, Holomem Rating one, In general, Highlight, Every song and Challenge Live
-- every context made (`RefinePool`, `plan_context`, `evaluate`, `develop_team`) and every deal
(`board_plan.board_model_from_plan`, `common_deal.deal_problem`, `connect_exact.deal` /
`setup_deal`) carries the request's pins, and every figure a row publishes is the one its purchase
scores with them. On the account's own files; SKIPS without them."""

from __future__ import annotations

import dataclasses
import sys
import threading

import pytest
from test_pinned_sockets import BENCH_PIN, LEADER, MEMBERS, PLAN, TEAM_PIN, _keep

SONG = "m0334"


@pytest.fixture(scope="module")
def asked():
    import materials_plan
    import ondemand

    try:
        state = materials_plan._read("board_state.json")
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    a = ondemand.parse_assumptions({**PLAN, "targets": _keep(TEAM_PIN, BENCH_PIN)})
    pins = a.pinned()
    if not state or set(pins) != {TEAM_PIN[0], BENCH_PIN[0]}:
        pytest.skip("the account holds no card in the pinned sockets")
    return a


class Watch:
    """Every context and deal made while it is on, with the pins each carries; a deal inside a
    pinned leaf's own free attempt (`board_model_from_plan` on `connect_cards.free`) belongs to it."""

    def __init__(self, pins: dict) -> None:
        self.pins = pins
        self.seen: dict[str, int] = {}
        self.missing: list[str] = []
        self.local = threading.local()

    def check(self, where: str, cards, ctx=None) -> bool:
        from hbuilder.domain.board_plan import pinned_sockets

        self.seen[where] = self.seen.get(where, 0) + 1
        held = pinned_sockets(cards)
        if held == self.pins:
            return True
        if ctx is not None and getattr(ctx, "board_state_slots", False) and not ctx.plan_singer_bench:
            # the boards as they are (`build_inputs` with `boards: as_is`): every card stays where
            # the account has it and nothing is dealt
            return False
        if getattr(self.local, "inside", 0):
            return False
        frame = sys._getframe(2)
        self.missing.append(f"{where} from {frame.f_code.co_filename}:{frame.f_lineno} holds {held}")
        return False


def _wrap(monkeypatch, owner, name: str, wrapper) -> None:
    """Replace `owner.name` and every module's own binding of that same function."""
    original = getattr(owner, name)
    new = wrapper(original)
    for module in list(sys.modules.values()):
        try:
            if getattr(module, name, None) is original:
                monkeypatch.setattr(module, name, new)
        except Exception:  # noqa: BLE001, S112 - a module that refuses attribute reads
            continue
    if getattr(owner, name) is original:
        monkeypatch.setattr(owner, name, new)


@pytest.fixture
def watch(monkeypatch, asked):
    import connect_exact

    from hbuilder.domain import board_plan, common_deal
    from hbuilder.solver import parallel_refine as pr

    w = Watch(asked.pinned())

    def on_ctx(where, position=0):
        def wrapper(original):
            def watched(*args, **kwargs):
                ctx = args[position] if len(args) > position else kwargs.get("ctx")
                w.check(where, getattr(ctx, "connect_cards", None), ctx)
                return original(*args, **kwargs)

            return watched

        return wrapper

    original_init = pr.RefinePool.__init__

    def init(self, ctx, *args, **kwargs):
        w.check("RefinePool", getattr(ctx, "connect_cards", None), ctx)
        original_init(self, ctx, *args, **kwargs)

    monkeypatch.setattr(pr.RefinePool, "__init__", init)
    _wrap(monkeypatch, pr, "plan_context", on_ctx("plan_context"))
    _wrap(monkeypatch, pr, "evaluate", on_ctx("evaluate"))
    _wrap(monkeypatch, pr, "develop_team", on_ctx("develop_team"))
    _wrap(monkeypatch, connect_exact, "deal", on_ctx("connect_exact.deal"))
    _wrap(monkeypatch, connect_exact, "setup_deal", on_ctx("connect_exact.setup_deal"))
    _wrap(monkeypatch, connect_exact, "setup_repair", on_ctx("connect_exact.setup_repair"))

    def model(original):
        def watched(*args, **kwargs):
            if kwargs.get("fixed_slots") is not None:
                return original(*args, **kwargs)
            pinned = w.check("board_model_from_plan", kwargs.get("connect_cards"))
            w.local.inside = getattr(w.local, "inside", 0) + (1 if pinned else 0)
            try:
                return original(*args, **kwargs)
            finally:
                w.local.inside -= 1 if pinned else 0

        return watched

    def problem(original):
        def watched(*args, **kwargs):
            cards = args[5] if len(args) > 5 else kwargs.get("connect_cards")
            w.check("deal_problem", cards)
            return original(*args, **kwargs)

        return watched

    _wrap(monkeypatch, board_plan, "board_model_from_plan", model)
    _wrap(monkeypatch, common_deal, "deal_problem", problem)
    return w


# --------------------------------------------------------------------------- each mode, end to end
def _drained(job) -> dict:
    from test_plan_objective import _drain

    return _drain(job)


def _song(a, objective: str) -> list[dict]:
    import ondemand
    import row_detail

    e = ondemand.Engine("account", "EXPERT", workers=1, assumptions=a)
    try:
        answer = e.search(
            SONG,
            ondemand.Filters(leader_card=LEADER, require=MEMBERS),
            assumptions=a,
            top=1,
            need=1,
            objective=objective,
        )
    finally:
        e.close()
    row = (answer.get("ranking") or answer["rows"])[0]
    detail = row_detail.two_stage_detail(
        "account",
        SONG,
        "EXPERT",
        row["leader"],
        row["members"],
        assumptions=a,
        as_is=False,
        objective=objective,
    )
    return [{"served": (row["best"], row["song_max"]), "detail": (detail["song_est"], detail["song_max"])}]


def _event(a, objective: str, multi: bool, song: str = SONG, top: int = 1) -> list[dict]:
    import event_mode
    from hbweb import jobs
    from test_plan_objective import EVENT

    raw = {
        "event": EVENT,
        "song": song,
        "difficulty": "EXPERT",
        "objective": objective,
        "rank": "expected",
        "workers": 1,
        "boosts": 3,
        "top": top,
        "basis": "account",
        "certify": False,
        "multi": multi,
        "leader_card": LEADER,
        "require": list(MEMBERS),
        "assumptions": {**PLAN, "targets": _keep(TEAM_PIN, BENCH_PIN)},
    }
    opts = event_mode.parse_event_body(raw)
    opts.update(difficulty="EXPERT", max_level=None)
    job = jobs.Job(job_id=f"pinned-{objective}-{multi}")
    jobs.run_event_job(job, opts)
    rows = _drained(job)["rows"]
    assert rows and not any(r.get("detail_error") for r in rows)
    return rows


def _rating(a) -> list[dict]:
    import ondemand
    import rating_mode
    from hbweb import rating

    opts = rating.parse_run(
        {
            "holomem": "chr-00002",
            "mode": "one",
            "one_board": True,
            "owned_only": True,
            "max_level": 30,
            "song_count": 2,
            "teams": 1,
            "objective": "expected",
            "basis": "account",
            "leader_card": LEADER,
            "require": list(MEMBERS),
            "assumptions": {**PLAN, "targets": _keep(TEAM_PIN, BENCH_PIN)},
            "chart_check": True,
        }
    )
    engines: list = []

    def engine_for(*key):
        difficulty = rating_mode.ENGINE_DIFFICULTY if len(key) == 2 else key[0]
        extra = {"chart_keys": key[0], "board_cast": key[1]} if len(key) == 2 else {}
        e = ondemand.Engine(
            "account", difficulty, workers=1, assumptions=opts["assumptions"], play=opts["play"], **extra
        )
        engines.append(e)
        return e

    try:
        return rating_mode.run_one_team(opts, engine_for=engine_for, emit=lambda _: None)["rows"]
    finally:
        for e in engines:
            e.close()


def _few_levels() -> tuple[int, int]:
    import leaf_inputs

    library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
    for level in range(40, 0, -1):
        if 2 <= len([c for c in library.up_to(level) if c.difficulty_level >= level]) <= 3:
            return level, level
    pytest.skip("no level with two or three songs")


def _general(a, setup: str) -> list[dict]:
    import ondemand
    from hbweb import jobs

    levels = _few_levels()
    engines: list = []

    def engine_for(_basis, difficulty):
        e = ondemand.Engine("account", difficulty, workers=1, assumptions=a, levels=levels)
        engines.append(e)
        return e

    opts = {
        "song": "",
        "basis": "account",
        "difficulty": "EXPERT",
        "objective": "expected",
        "top": 1,
        "filters": ondemand.Filters(leader_card=LEADER, require=MEMBERS),
        "assumptions": a,
        "levels": levels,
        "max_level": None,
        "setup": setup,
        "clears": None,
        "play": ondemand.parse_play({}),
    }
    job = jobs.Job(job_id=f"pinned-general-{setup}")
    try:
        jobs.run_search_job(job, opts, engine_for=engine_for)
        payload = _drained(job)
    finally:
        for e in engines:
            e.close()
    return payload.get("ranking") or payload["rows"]


def _challenge(a) -> list[dict]:
    """A Challenge Live stage of one song (one of the pinned charts), searched as `POST /api/tower/run` searches it."""
    import ondemand
    from hbweb import jobs, tower

    from hbuilder.domain import live_tower

    stage = live_tower.Stage("pinned", 1, (SONG,), 2_440_000)
    opts = {
        "tower": live_tower.Tower("pinned", "PERMANENT", stages=(stage,)),
        "stage": stage,
        "charts": {SONG: [f"{SONG}/EXPERT"]},
        "min_chance": 0.0,
        "sort": "chance",
        "top": 1,
        "basis": "account",
        "assumptions": a,
        "filters": ondemand.Filters(leader_card=LEADER, require=MEMBERS),
        "play": ondemand.parse_play({}),
    }
    engines: list = []

    def engine_for(o):
        keys = tuple(k for ks in o["charts"].values() for k in ks)
        e = ondemand.Engine(
            "account",
            tower.ENGINE_DIFFICULTY,
            workers=1,
            assumptions=o["assumptions"],
            play=o["play"],
            chart_keys=keys,
            fixed_boards=o.get("fixed_boards"),
        )
        engines.append(e)
        return e

    job = jobs.Job(job_id="pinned-challenge")
    try:
        tower.run_job(job, opts, engine_for=engine_for)
        payload = _drained(job)
    finally:
        for e in engines:
            e.close()
    return payload["ranking"]


MODES = {
    "song-expected": lambda a: _song(a, "expected"),
    "song-max": lambda a: _song(a, "max"),
    "event-song": lambda a: _event(a, "event_song", False),
    "event-multi": lambda a: _event(a, "event_points", True),
    "rating-one": _rating,
    "in-general": lambda a: _general(a, "common"),
    "every-song": lambda a: _general(a, "song"),
    "highlight": lambda a: _event(a, "event_song", False, song="highlight"),
    "challenge": _challenge,
}


@pytest.mark.parametrize("mode", sorted(MODES))
def test_every_context_and_deal_of_a_pinned_request_carries_the_pins(mode, asked, watch):
    rows = MODES[mode](asked)
    assert rows
    assert watch.missing == [], "\n".join(watch.missing[:20])
    # the watch saw the request's contexts and its deals
    assert watch.seen.get("evaluate", 0) + watch.seen.get("develop_team", 0) > 0, watch.seen
    assert watch.seen.get("board_model_from_plan", 0) + watch.seen.get("deal_problem", 0) > 0, watch.seen


# --------------------------------------------------------------------------- published figures
@pytest.fixture
def scored_again(monkeypatch, asked):
    """Each pool batch that scores purchases scored again on its context's cards pinned from the
    request (`board_plan.pin_connect_cards` on the free cards): `[(call, published, with the pins)]`."""
    from hbuilder.domain.board_plan import pin_connect_cards
    from hbuilder.solver import parallel_refine as pr

    pins = asked.pinned()
    calls: list = []

    def again(name):
        original = getattr(pr.RefinePool, name)

        def watched(pool, teams, charts, refine, planned, *rest, **kw):
            got = original(pool, teams, charts, refine, planned, *rest, **kw)
            if any(planned):
                cards = getattr(pool.ctx.connect_cards, "free", pool.ctx.connect_cards)
                ctx = dataclasses.replace(pool.ctx, connect_cards=pin_connect_cards(cards, pins))
                with pr.RefinePool(ctx, workers=1) as other:
                    calls.append((name, got, original(other, teams, charts, refine, planned, *rest, **kw)))
            return got

        return watched

    for name in ("batch_ceiling", "batch_both", "batch_split"):
        monkeypatch.setattr(pr.RefinePool, name, again(name))
    return calls


@pytest.mark.parametrize("exact", [True, False], ids=["exact", "reference"])
@pytest.mark.parametrize("objective", ["expected", "max"])
def test_a_pinned_songs_row_publishes_what_its_purchase_scores_with_the_pins(
    objective, exact, asked, scored_again, monkeypatch
):
    """The pinned request: Score of m0334/EXPERT by the expectation and by the Max, Nene's and Luna's
    S-004 pinned; the row, its detail and its purchase scored with the pins agree, with the exact
    deal and on the reference path (`HB_CONNECT_EXACT=0`)."""
    import connect_exact

    monkeypatch.setattr(connect_exact, "ENABLED", exact)
    (row,) = _song(asked, objective)
    assert row["served"] == row["detail"]
    assert scored_again and all(published == pinned for _n, published, pinned in scored_again), scored_again


def test_pinned_event_rows_without_a_detail_publish_what_their_purchase_scores_with_the_pins(
    asked, scored_again, monkeypatch
):
    """Event Song's rows past the ones developed in the job (no detail), and Event Pt Multi's row, on the
    reference path: each figure is its purchase's with the pins."""
    import connect_exact
    import event_mode

    monkeypatch.setattr(connect_exact, "ENABLED", False)
    monkeypatch.setattr(event_mode, "DETAIL_ROWS", 1)
    _event(asked, "event_song", False, top=3)
    _event(asked, "event_points", True)
    assert {n for n, _g, _p in scored_again} >= {"batch_ceiling", "batch_split"}, scored_again
    assert all(published == pinned for _n, published, pinned in scored_again), scored_again


def test_a_pinned_context_scores_the_same_in_the_workers(asked):
    """The pinned Connect cards cross to the workers whole (`PinnedConnectCards` through the context
    file): two workers score a planned team as one process does, and not as the free cards do."""
    import materials_plan
    import ondemand

    from hbuilder.domain.board_plan import pinned_sockets
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    built = ondemand.build_inputs(asked, "EXPERT")
    ctx = built["ctx"]
    assert pinned_sockets(ctx.connect_cards) == asked.pinned()
    state = materials_plan._read("board_state.json")
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    planned = (
        {c: {"nodes": list(state[c]["nodes"]), "slots": {}} for c in team_chrs if c in state},
        materials_plan.bench_of({c: v for c, v in state.items() if c not in team_chrs}),
    )
    free = dataclasses.replace(ctx, connect_cards=ctx.connect_cards.free)
    got = {}
    for name, leaf, workers in (("pinned-2", ctx, 2), ("pinned-1", ctx, 1), ("free-1", free, 1)):
        with pr.RefinePool(leaf, workers=workers) as pool:
            team = Team(leader=pool._by_id[LEADER], members=tuple(pool._by_id[m] for m in MEMBERS))
            got[name] = pool.batch_both([team], [[0]], [0], [planned])
    assert got["pinned-2"] == got["pinned-1"] != got["free-1"]
