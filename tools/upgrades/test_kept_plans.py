"""The plans kept on disk (`tools/web/kept.py`), as Upgrades uses them: a plan solved once for an
account serves every run on it, and an action never reads the plan of the account without it, nor
leaves its own where the account's is looked for."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import SimpleNamespace as NS
from typing import Any

import pytest

from hbuilder import paths
from upgrades import engine, proposals, run, views

LEADER, MEMBERS, SONG = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020"
OPTS = {"objective": "expected", "judge": "[]"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """An account in files of its own, a store, and a solver that says what it read."""
    import board_plan_solver
    import kept
    import materials_plan

    state, dumps = tmp_path / "state", tmp_path / paths.DUMPS_REL
    state.mkdir()
    dumps.mkdir(parents=True)
    monkeypatch.setattr(paths, "REPO", tmp_path)
    monkeypatch.setattr(paths, "STATE", state)
    monkeypatch.setattr(materials_plan, "DUMPS", dumps)
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setenv(kept.ENV_FOLDER, str(tmp_path / "kept"))
    monkeypatch.setenv(kept.ENV_CODE, "code")
    monkeypatch.delenv(kept.ENV_CHECK, raising=False)
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda plan, team: {})
    collection, boards = state / "collection.json", dumps / "board_state.json"
    collection.write_bytes(document(bloom=1))
    boards.write_text(json.dumps({"chr-00001": {"nodes": ["S-001"]}}))
    solved: list = []

    def solve(**k):
        k["statuses"].append("kOptimal")
        bloom = json.loads(collection.read_bytes())["cards"][MEMBERS[0]]["bloom"]
        solved.append((bloom, json.loads(boards.read_text())["chr-00001"]["nodes"]))
        return {"chr-00001": {"nodes": [*solved[-1][1], f"bloom {bloom}"]}}

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)

    def ask(made_from, opts=OPTS) -> list:
        """The plan as a process that holds none gets it, on a leaf made from `made_from`."""
        materials_plan._PLANS.clear()
        out = materials_plan.plan_for(LEADER, MEMBERS, SONG, opts, made_from=made_from)
        assert out is not None
        return out[2]["chr-00001"]["nodes"]

    return NS(collection=collection, boards=boards, solved=solved, ask=ask, stamp=materials_plan._plan_stamp)


def document(bloom: int) -> bytes:
    return json.dumps({"cards": {MEMBERS[0]: {"bloom": bloom}}}).encode()


def test_an_action_never_reads_the_plan_of_the_account_without_it(world):
    base, action = document(bloom=1), document(bloom=2)
    account = world.stamp()
    assert world.ask(account) == ["S-001", "bloom 1"]
    assert world.ask(account) == ["S-001", "bloom 1"] and len(world.solved) == 1

    # the bloom, in the collection the plan reads: what its account says is what its files say
    world.collection.write_bytes(action)
    bloomed = engine.stamp_with(account, base, action)
    assert bloomed == world.stamp() != account
    assert world.ask(bloomed) == ["S-001", "bloom 2"] and len(world.solved) == 2
    assert world.ask(bloomed) == ["S-001", "bloom 2"] and len(world.solved) == 2
    # an account that still says it is the one without the bloom shares nothing, either way
    assert world.ask(account) == ["S-001", "bloom 2"] and len(world.solved) == 3

    # the account again: its own plan, not the bloom's
    world.collection.write_bytes(base)
    assert world.ask(account) == ["S-001", "bloom 1"] and len(world.solved) == 3


def test_a_node_more_on_a_board_is_another_account(world):
    base, action = document(bloom=1), document(bloom=2)
    account = world.stamp()
    world.ask(account)
    world.boards.write_text(json.dumps({"chr-00001": {"nodes": ["S-001", "R-001"]}}))
    # an engine started before the node was unlocked keeps nothing for the new boards
    assert world.ask(account) == ["S-001", "R-001", "bloom 1"]
    world.collection.write_bytes(action)
    assert engine.stamp_with(account, base, action) != world.stamp()
    world.collection.write_bytes(base)
    assert world.ask(world.stamp()) == ["S-001", "R-001", "bloom 1"] and len(world.solved) == 3


def test_the_first_purchase_of_a_team_is_kept_apart_from_its_plan(world):
    import materials_plan

    account = world.stamp()
    world.ask(account)
    world.ask(account, materials_plan.first_opts(OPTS))
    world.ask(account, materials_plan.opening_opts(OPTS))
    assert len(world.solved) == 3
    world.ask(account, materials_plan.opening_opts(OPTS))
    assert len(world.solved) == 3


@dataclass
class Context:
    """The fields of a `RefineContext` a changed account replaces."""

    cards: tuple = ("a", "b")
    cfg: Any = None
    granted: Any = None
    plan_singer_bench: bool = False
    plan_store: Any = None
    made_from: tuple | None = ("the account's files",)


@dataclass
class Config:
    account: int = 1


def test_a_change_no_file_states_is_not_the_accounts(monkeypatch):
    """Contexts changed in memory, in this process and as a worker rebuilds them."""
    base = Context(cfg=Config())
    monkeypatch.setattr(views, "resident", lambda path: base)
    sent = views.Delta("file", dict(positions=[(1, "c")], account=2, made_from=None))
    rebuild, args = sent.__reduce__()
    ctx = rebuild(*args)
    assert (ctx.cards, ctx.cfg.account, ctx.made_from) == (("a", "c"), 2, None)

    class Pool:
        shared = None

        def __init__(self, ctx, **k):
            self.ctx = ctx

        def __enter__(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(engine.pr, "RefinePool", Pool)
    eng = NS(pool=Pool(base), workers=1, built={})
    engine._replace_budget(eng, replace(base, granted={"chr-00001": 99}))
    assert eng.pool.ctx.made_from is None and eng.pool.ctx.granted == {"chr-00001": 99}


def test_a_run_reads_the_users_own_collection_when_it_leaves_nothing_out(tmp_path, monkeypatch):
    """The Optimizer's plans are of the files' bytes: the private copy keeps them, unless a trial card
    or one the account does not own has to go."""
    from upgrades import cache

    monkeypatch.setattr(cache, "owned_ids", lambda repo: {"mine"})
    (tmp_path / "state").mkdir()
    path = tmp_path / "state" / "collection.json"
    for i, (doc, same) in enumerate(
        [
            ({"cards": {"mine": {}}}, True),
            ({"cards": {"mine": {}}, "trial": []}, True),
            ({"cards": {"mine": {}}, "trial": ["new"]}, False),
            ({"cards": {"mine": {}, "not mine": {}}}, False),
        ]
    ):
        path.write_bytes(json.dumps(doc, indent=4).encode())
        state, copied = run.private_state(tmp_path / str(i), tmp_path)
        data = (state / "collection.json").read_bytes()
        assert (data == path.read_bytes()) == same
        assert copied == {"cards": {"mine": {}}, "trial": []}
        assert dict(json.loads(data), trial=[]) == copied


def _at_rank(points: dict | None) -> dict:
    """The options a plan is asked under with the board points of a rank, or the account's (None)."""
    a = engine.plan_assumptions("account")
    if points is not None:
        a = engine.ranked(a, points)
    return dict(a.plan_opts("max"), judge=json.dumps(a.key()))


def test_a_plan_of_one_rank_is_never_read_at_another(world):
    account, lower, higher = world.stamp(), {"chr-00001": 60}, {"chr-00001": 70}
    every = [None, lower, higher, {**lower, "chr-00002": 10}]
    for i, points in enumerate(every):
        world.ask(account, _at_rank(points))
        assert len(world.solved) == i + 1
    all50 = engine.assumptions_at("account", "all50")
    world.ask(account, dict(all50.plan_opts("max"), judge=json.dumps(all50.key())))
    assert len(world.solved) == len(every) + 1
    # and the same rank reads its own
    for points in every:
        world.ask(account, _at_rank(points))
    assert len(world.solved) == len(every) + 1


def test_the_options_of_a_rank_say_its_points_to_the_solver_and_nothing_else_changes():
    a = engine.plan_assumptions("account")
    at = engine.ranked(a, {"chr-00002": 7, "chr-00001": 60})
    mine, theirs = a.plan_opts("max"), at.plan_opts("max")
    assert theirs == mine and theirs["char_level"].grants == {"chr-00001": 60, "chr-00002": 7}
    assert at.key() != a.key() and at.key() == engine.ranked(a, {"chr-00001": 60, "chr-00002": 7}).key()
    assert engine.ranked(at, {"chr-00001": 61}).grants == (("chr-00001", 61),)


def test_a_budget_the_options_state_keeps_what_the_files_say(monkeypatch):
    class Pool:
        shared = None

        def __init__(self, ctx, **k):
            self.ctx = ctx

        def __enter__(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(engine.pr, "RefinePool", Pool)
    base = Context(cfg=Config())
    points = {"chr-00001": 99}
    at = engine.ranked(engine.plan_assumptions("account"), points)
    for assumptions, said in ((at, base.made_from), (engine.plan_assumptions("account"), None)):
        eng = NS(pool=Pool(base), workers=1, built={}, assumptions=assumptions)
        engine._replace_budget(eng, replace(base, granted=points))
        assert eng.pool.ctx.made_from == said


def test_no_account_changed_in_memory_says_it_is_the_one_of_the_files(monkeypatch):
    """A view of an action, what its workers are sent, and the contexts of the proposals."""
    base = Context(cfg=Config(), granted={"chr-00001": 60})
    eng = NS(pool=NS(ctx=base), reps=[])
    made = []

    def pool_for(_base, ctx, *_):
        made.append(ctx.made_from)
        return NS(ctx=ctx)

    monkeypatch.setattr(engine, "fresh_view", lambda _: NS())
    monkeypatch.setattr(engine, "pool_for", pool_for)
    account = object.__new__(engine.Account)
    account.ranks = None
    account.view(eng, ("bloom", "a"), None, account=2)
    account.view(eng, ("bloom", "a"), None, account=2, made_from=("the action's files",))
    assert made == [None, ("the action's files",)]

    monkeypatch.setattr(proposals, "additions", lambda *_: {})
    monkeypatch.setattr(engine.li, "maxed_budget", lambda: 99)
    eng.pool.ctx = replace(base, cards=())
    search = proposals.Search(eng, account, [], lambda: None)
    assert search.ctx.made_from is None
    full = search._filled(NS(ctx=eng.pool.ctx))
    assert full.ctx.granted == {"chr-00001": 99} and full.ctx.made_from is None


@pytest.mark.parametrize("said", [None, ("the action's files",)])
def test_a_views_workers_are_told_what_its_files_say(monkeypatch, said):
    """Left out of what they are sent, they would keep what the base's files say."""
    fields = dict(
        flat_budget=None,
        bench_characters=None,
        bench_sockets=None,
        connect_cards=None,
        plan_cache_seed=None,
        use_plan_cache=False,
    )
    base = NS(cards=("a",), cfg=Config(), granted={}, plan_singer_bench=False, plan_store=None, **fields)
    ctx = NS(**{**vars(base), "cards": ("b",)}, made_from=said)
    sent = []

    class Pool:
        def __init__(self, ctx, **_):
            self.ctx = ctx

        def __enter__(self):
            engine.pr._new_context_file(self.ctx)
            return self

    monkeypatch.setattr(engine.pr, "_new_context_file", lambda delta, *_: sent.append(delta) or "file")
    monkeypatch.setattr(engine.pr, "RefinePool", type("Pool", (Pool,), {"_with_store": None}))
    engine.pool_for(NS(ctx=base, shared=None, _ctx_file="base"), ctx, None, None)
    (delta,) = sent
    assert delta.__reduce__()[1][1]["made_from"] == said
