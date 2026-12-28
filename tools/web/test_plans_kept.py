"""A board plan solved once is kept for every process and every mode that plans through
`materials_plan.plan_for` (`kept`): asked where the plan would be solved, under the whole
key it is held under and what the account's files say. Each thing a plan depends on, changed,
solves it again; a plan kept is answered as its solve left it.
"""

from __future__ import annotations

import os

import kept
import materials_plan
import pytest

LEADER, MEMBERS, SONG = (
    "card-00001-5-a-0000-00",
    ["card-00002-5-b-0000-00", "card-00003-5-c-0000-00"],
    "m0020",
)
OPTS = {"objective": "expected", "judge": '["a", "EXPERT", "mobile"]', "max_resets": None}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A store, a stamp that a test moves, and a solver that counts its solves."""
    import board_plan_solver

    for name in (kept.ENV_FOLDER, kept.ENV_CODE, kept.ENV_CHECK):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(kept.ENV_FOLDER, str(tmp_path / "kept"))
    monkeypatch.setenv(kept.ENV_CODE, "code-a")
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    stamp = ["files as they are"]
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: tuple(stamp))
    solved: list = []
    statuses: list = []

    def solve(**k):
        solved.append(k)
        k["statuses"].extend(statuses)
        if k.get("levels_out") is not None:
            k["levels_out"].update({"chr-00001": 3, ("act", 2): [1, 2]})
        plan = {"chr-00001": {"nodes": ["S-001", f"R-{len(solved):03d}"]}, "chr-00009": {"nodes": ["S-001"]}}
        if k.get("judge") is not None:
            k["judge"](plan)
        return plan

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda plan, team: {"chr-00009": {"level": 30}})

    class World:
        pass

    w = World()
    w.stamp, w.solved, w.statuses, w.folder = stamp, solved, statuses, tmp_path / "kept"
    return w


def another_process(monkeypatch) -> None:
    """What another process, or this server started again, holds of the plans: nothing."""
    monkeypatch.setattr(materials_plan, "_PLANS", {})


def ask(leader=LEADER, members=MEMBERS, song=SONG, opts=OPTS, **more):
    # by default the leaf of a context read from the files as they are now
    more.setdefault("made_from", materials_plan._plan_stamp())
    return materials_plan.plan_for(leader, members, song, opts, **more)


def test_a_plan_solved_once_is_answered_to_another_process(world, monkeypatch):
    scored: dict = {}
    first = ask(judge=lambda state, bench: 1234.5, scored=scored)
    assert len(world.solved) == 1 and scored == {"score": 1234.5}
    another_process(monkeypatch)
    scored = {}
    again = ask(judge=lambda state, bench: pytest.fail("a kept plan is not judged again"), scored=scored)
    assert len(world.solved) == 1
    assert kept.same(again, first) and again is not first
    assert scored == {"score": 1234.5}  # as its solve stated it
    # and it is held from then on, as a plan solved here is
    assert materials_plan.held_plan(LEADER, MEMBERS, SONG, OPTS)[1] is again
    assert materials_plan.plan_optimal(LEADER, MEMBERS, SONG, OPTS) is True
    assert materials_plan.carried_plan(LEADER, MEMBERS, SONG, OPTS)[1] is again


def test_a_plan_with_no_judge_states_no_score(world, monkeypatch):
    ask()
    another_process(monkeypatch)
    scored: dict = {}
    ask(scored=scored)
    assert scored == {} and len(world.solved) == 1


@pytest.mark.parametrize(
    "other",
    [
        {"leader": "card-00004-5-d-0000-00"},
        {"members": list(reversed(MEMBERS))},  # the same team, its members in another order
        {"members": [MEMBERS[0], "card-00005-5-e-0000-00"]},
        {"song": "m0020/HARD"},
        {"song": None},
        {"opts": {**OPTS, "objective": "max"}},
        {"opts": {**OPTS, "judge": '["a", "EXPERT", "pc"]'}},
        {"opts": {**OPTS, "max_resets": 10}},
        {"opts": materials_plan.first_opts(OPTS)},
        {"opts": {k: v for k, v in OPTS.items() if k != "judge"}},
    ],
)
def test_a_plan_of_another_key_is_solved(world, monkeypatch, other):
    ask()
    another_process(monkeypatch)
    ask(**other)
    assert len(world.solved) == 2
    another_process(monkeypatch)
    ask(**other)
    ask()
    assert len(world.solved) == 2  # each kept under its own


def test_a_plan_is_solved_again_once_the_accounts_files_say_something_else(world, monkeypatch):
    first = ask()
    world.stamp[0] = "a refresh read another account"
    another_process(monkeypatch)
    again = ask()
    assert len(world.solved) == 2 and not kept.same(again, first)
    # the account as it was: its plan is the one kept for it
    world.stamp[0] = "files as they are"
    another_process(monkeypatch)
    assert kept.same(ask(), first) and len(world.solved) == 2


def test_another_code_solves_its_own(world, monkeypatch):
    ask()
    another_process(monkeypatch)
    monkeypatch.setenv(kept.ENV_CODE, "code-b")
    ask()
    assert len(world.solved) == 2


def test_with_no_store_every_process_solves(world, monkeypatch):
    monkeypatch.delenv(kept.ENV_FOLDER)
    ask()
    another_process(monkeypatch)
    ask()
    assert len(world.solved) == 2 and not world.folder.exists()


def test_a_plan_a_solve_did_not_finish_by_itself_is_not_kept(world, monkeypatch):
    world.statuses.append("kNodeLimit")
    ask()
    assert materials_plan.plan_optimal(LEADER, MEMBERS, SONG, OPTS) is False
    another_process(monkeypatch)
    ask()
    assert len(world.solved) == 2


def test_a_team_the_wallet_cannot_fund_is_kept_as_such(world, monkeypatch):
    import board_plan_solver

    monkeypatch.setattr(board_plan_solver, "solve_team_board", lambda **k: world.solved.append(k))
    assert ask() is None
    another_process(monkeypatch)
    assert ask() is None and len(world.solved) == 1
    assert materials_plan.held_plan(LEADER, MEMBERS, SONG, OPTS)[1] is None


def test_a_first_plan_comes_back_with_its_act_levels(world, monkeypatch):
    first = materials_plan.first_opts(OPTS)
    ask(opts=first)
    held = materials_plan.held_plan(LEADER, MEMBERS, SONG, first)
    another_process(monkeypatch)
    ask(opts=first)
    again = materials_plan.held_plan(LEADER, MEMBERS, SONG, first)
    assert len(world.solved) == 1 and len(again) == 4
    assert kept.same(again, held) and again[3] == {"chr-00001": 3, ("act", 2): [1, 2]}


def test_a_joint_plan_comes_back_as_its_solve_left_it(world, monkeypatch):
    import connect_exact

    class Joint:
        leaf, deal, value = None, None, 4321.25

    monkeypatch.setattr(connect_exact, "stated", lambda leaf, state, bench, deal, team: (state, bench))
    first = materials_plan.first_opts(OPTS)
    scored: dict = {}
    plan = ask(opts=first, joint=Joint(), scored=scored)
    held = materials_plan.held_plan(LEADER, MEMBERS, SONG, first)
    another_process(monkeypatch)
    again_scored: dict = {}
    again = ask(opts=first, joint=Joint(), scored=again_scored)
    assert len(world.solved) == 1 and kept.same(again, plan)
    assert again_scored == scored == {"score": 4321.25}
    # a joint plan is held without Act levels, first or not
    assert len(held) == 3 and kept.same(materials_plan.held_plan(LEADER, MEMBERS, SONG, first), held)


def test_a_leaf_read_before_the_files_moved_neither_keeps_its_plan_nor_is_answered(world, monkeypatch):
    # a search under way when a refresh reads another account: its leaf judges for the old one,
    # the planner reads the new one's files
    old, new = ("files as they are",), ("a refresh read another account",)
    world.stamp[0] = new[0]
    ask(made_from=old, judge=lambda state, bench: 111.0, scored={})
    assert len(world.solved) == 1 and not [p for p in world.folder.rglob("*") if p.is_file()]
    # the next search, on a leaf read from the new files, solves and judges its own
    another_process(monkeypatch)
    scored: dict = {}
    mine = ask(made_from=new, judge=lambda state, bench: 222.0, scored=scored)
    assert len(world.solved) == 2 and scored == {"score": 222.0}
    # and a leaf of the old account still under way is not answered with the new one's
    another_process(monkeypatch)
    scored = {}
    theirs = ask(made_from=old, judge=lambda state, bench: 111.0, scored=scored)
    assert len(world.solved) == 3 and scored == {"score": 111.0} and not kept.same(theirs, mine)
    # the new account's plan is still its own
    another_process(monkeypatch)
    scored = {}
    assert kept.same(ask(made_from=new, scored=scored), mine) and scored == {"score": 222.0}
    assert len(world.solved) == 3


def test_a_caller_that_names_no_leaf_shares_nothing(world, monkeypatch):
    ask(made_from=None)
    another_process(monkeypatch)
    ask(made_from=None)
    assert len(world.solved) == 2 and not [p for p in world.folder.rglob("*") if p.is_file()]
    # nor is it answered with a plan a leaf of these files kept
    another_process(monkeypatch)
    ask()
    another_process(monkeypatch)
    ask(made_from=None)
    assert len(world.solved) == 4


def test_a_plan_whose_files_moved_while_it_was_solved_is_not_kept(world, monkeypatch):
    import board_plan_solver

    def solve(**k):
        world.solved.append(k)
        world.stamp[0] = "a refresh came while the plan was being solved"
        return {"chr-00001": {"nodes": ["S-001"]}}

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    ask()
    for stamp in ("files as they are", "a refresh came while the plan was being solved"):
        world.stamp[0] = stamp
        another_process(monkeypatch)
        ask()
    assert len(world.solved) == 3


def test_a_kept_file_cut_short_is_solved_again(world, monkeypatch):
    first = ask()
    files = [os.path.join(f, n) for f, _d, names in os.walk(world.folder) for n in names]
    assert len(files) == 1
    with open(files[0], "r+b") as fh:
        fh.truncate(40)
    another_process(monkeypatch)
    again = ask()
    assert len(world.solved) == 2 and not kept.same(again, first)
    another_process(monkeypatch)
    assert kept.same(ask(), again) and len(world.solved) == 2


def test_the_store_is_asked_only_where_a_plan_would_be_solved(world, monkeypatch):
    ask()
    another_process(monkeypatch)
    # what this process holds is its own: nothing is taken from the store to answer these
    assert materials_plan.held_plan(LEADER, MEMBERS, SONG, OPTS) is None
    assert materials_plan.carried_plan(LEADER, MEMBERS, SONG, OPTS) is None
    assert materials_plan.plan_optimal(LEADER, MEMBERS, SONG, OPTS) is None
    assert materials_plan.held_plan(LEADER, list(reversed(MEMBERS)), SONG, OPTS) is None


class Nameless:
    pass


@pytest.mark.parametrize(
    "value",
    [Nameless(), {"m0342", "m0365"}, frozenset({"G", "B"}), range(3), 1 + 2j, b"bytes"],
    ids=lambda v: type(v).__name__,
)
def test_options_json_has_no_exact_text_for_are_not_a_key(world, monkeypatch, value):
    # their text in the plan's own key is their `str`: another per process for a set, the same
    # for two long arrays
    opts = {**OPTS, "reference": value}
    ask(opts=opts)
    another_process(monkeypatch)
    ask(opts=opts)
    assert len(world.solved) == 2 and not world.folder.exists()


def test_options_of_tuples_and_numbers_are_a_key(world, monkeypatch):
    opts = {**OPTS, "levers": ("account", "max", 4, False, 1250), "song_pool": {"S-001": [0.5, 1e-9]}}
    ask(opts=opts)
    another_process(monkeypatch)
    ask(opts=opts)
    assert len(world.solved) == 1


def test_check_mode_solves_and_compares(world, monkeypatch):
    ask()
    another_process(monkeypatch)
    monkeypatch.setenv(kept.ENV_CHECK, "1")
    ask()  # the second solve of the fake solver makes another plan: told
    assert len(world.solved) == 2 and len(kept.active().mismatches) == 1


# ------------------------------------------------------------------ any sequence of requests
_TEAMS = [
    (LEADER, MEMBERS),
    (LEADER, list(reversed(MEMBERS))),
    ("card-00004-5-d-0000-00", MEMBERS),
    (LEADER, [MEMBERS[0], "card-00005-5-e-0000-00"]),
]
_SONGS = [SONG, "m0020/HARD", "m0342", None]
_ASKED = [
    OPTS,
    {**OPTS, "objective": "max"},
    {**OPTS, "judge": '["a", "HARD", "pc"]'},
    {**OPTS, "max_resets": 10},
    materials_plan.first_opts(OPTS),
    {k: v for k, v in OPTS.items() if k != "judge"},  # a caller with no judge
]
_ACCOUNTS = ["files as they are", "a material spent", "a card raised"]


def _pure_world(world, monkeypatch) -> None:
    """A solver whose plan, score and status are the same whenever the same plan is asked of the
    same files, as the real one's are."""
    import hashlib

    import board_plan_solver

    def solve(**k):
        world.solved.append(k)
        asked = {n: v for n, v in k.items() if n not in ("should_stop", "statuses", "judge", "levels_out")}
        text = repr((sorted(asked.items(), key=repr), tuple(world.stamp))).encode()
        seed = int.from_bytes(hashlib.sha256(text).digest()[:4], "big")
        k["statuses"].append("kNodeLimit" if seed % 7 == 0 else "kOptimal")
        if k.get("levels_out") is not None:
            k["levels_out"].update({"chr-00001": seed % 5, ("act", 2): [seed % 3, 2]})
        if seed % 11 == 0:
            return None  # a team the wallet cannot fund
        plan = {"chr-00001": {"nodes": ["S-001", f"R-{seed % 64:03d}"]}, "chr-00009": {"nodes": [seed % 9]}}
        if k.get("judge") is not None:
            k["judge"](plan)
        return plan

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)


def _sequence(seed: int, steps: int = 80) -> list:
    import random

    rng = random.Random(seed)
    out: list = []
    for _ in range(steps):
        kind = rng.choices(["ask", "process", "same", "other"], [12, 3, 2, 1])[0]
        if kind == "ask":
            out.append(
                ("ask", rng.randrange(len(_TEAMS)), rng.randrange(len(_SONGS)), rng.randrange(len(_ASKED)))
            )
        elif kind == "other":
            out.append(("other", rng.randrange(len(_ACCOUNTS))))
        else:
            out.append((kind,))
    return out


def _answers(world, monkeypatch, sequence: list) -> list:
    """What each request of the sequence is answered with, from a server just started on the
    first account."""
    world.stamp[0] = _ACCOUNTS[0]
    another_process(monkeypatch)
    out = []
    for step in sequence:
        if step[0] == "process":  # another worker, or the app opened again
            another_process(monkeypatch)
        elif step[0] == "other":  # a refresh that read something else
            world.stamp[0] = _ACCOUNTS[step[1]]
        elif step[0] == "ask":
            (leader, members), song, opts = _TEAMS[step[1]], _SONGS[step[2]], _ASKED[step[3]]
            scored: dict = {}
            judge = (lambda state, bench: float(len(repr(state)))) if "judge" in opts else None
            plan = materials_plan.plan_for(leader, members, song, opts, judge=judge, scored=scored)
            held = materials_plan.held_plan(leader, members, song, opts)
            assert held is not None  # a plan asked is held, solved or not
            out.append((plan, scored, held[1:], materials_plan.plan_optimal(leader, members, song, opts)))
    return out


@pytest.mark.parametrize("seed", range(24))
def test_any_sequence_of_requests_is_answered_as_with_no_store(world, monkeypatch, seed):
    """Requests drawn at random among teams, songs and options, with other processes, refreshes
    of the same account and of another between them: every answer -- the plan, its score, what is
    held and whether it is complete -- is the one a server that keeps nothing gives, on a store
    that starts empty and on the one that run leaves."""
    _pure_world(world, monkeypatch)
    sequence = _sequence(seed)
    folder = os.environ[kept.ENV_FOLDER]
    monkeypatch.delenv(kept.ENV_FOLDER)
    expected = _answers(world, monkeypatch, sequence)
    without = len(world.solved)
    assert not world.folder.exists()
    monkeypatch.setenv(kept.ENV_FOLDER, folder)
    cold = _answers(world, monkeypatch, sequence)
    with_store = len(world.solved) - without
    hot = _answers(world, monkeypatch, sequence)
    again = len(world.solved) - without - with_store
    for name, got in (("an empty store", cold), ("the store that run left", hot)):
        assert len(got) == len(expected)
        for at, (a, b) in enumerate(zip(got, expected)):
            assert kept.same(a, b), f"request {at} on {name}: {a} != {b}"
    assert again <= with_store <= without  # and never more solves than with none


def test_a_context_states_what_the_files_said_before_they_were_read(monkeypatch):
    import dataclasses

    import ondemand

    @dataclasses.dataclass(frozen=True)
    class Leaf:
        cards: tuple = ()
        made_from: tuple | None = None

    said = ["as they were"]
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: (said[0],))

    def read(a, difficulty, song, *, split_key, fixed_boards):
        # a refresh writes while the files are being read
        said[0] = "as the refresh left them"
        return {"ctx": Leaf(), "reps": []}

    monkeypatch.setattr(ondemand, "_account_inputs", read)
    built = ondemand.build_inputs(None, "EXPERT")
    assert built["ctx"].made_from == ("as they were",) and built["reps"] == []
    # boards the request gives are not the files': the context states nothing
    said[0] = "as they were"
    assert ondemand.build_inputs(None, "EXPERT", fixed_boards="{}")["ctx"].made_from is None

    def unreadable():
        raise OSError("no such file")

    monkeypatch.setattr(materials_plan, "_plan_stamp", unreadable)
    assert ondemand.build_inputs(None, "EXPERT")["ctx"].made_from is None


def _asked_with(monkeypatch) -> list:
    """`plan_for` stood in for: what each caller tells it of the files its leaf was read from."""
    seen: list = []

    def plan_for(*a, **k):
        seen.append(k.get("made_from", "not told"))
        return None  # a team the wallet cannot fund: the caller goes no further

    monkeypatch.setattr(materials_plan, "plan_for", plan_for)
    return seen


def test_a_plan_and_score_task_plans_with_what_its_leaf_says_of_the_files(monkeypatch):
    from types import SimpleNamespace

    from hbuilder.solver import parallel_refine as pr

    seen = _asked_with(monkeypatch)
    for part in ("_joint", "leaf_judge", "_dealer"):  # the plan's judge and dealers: not asked here
        monkeypatch.setattr(materials_plan, part, lambda *a, **k: None)
    item = (0, LEADER, tuple(MEMBERS), SONG, None, {"objective": "expected"}, None, None)
    # in a worker process, on the worker's own leaf
    monkeypatch.setattr(
        pr, "_CTX", SimpleNamespace(made_from=("as the worker's leaf read them",)), raising=False
    )
    assert materials_plan.plan_and_score(item)[3] == materials_plan.UNFUNDED
    # in the server process (a pool of one worker), on the leaf it is given
    local = (SimpleNamespace(made_from=("as the server's leaf read them",)), {}, None, None, None)
    assert materials_plan.plan_and_score(item, local)[3] == materials_plan.UNFUNDED
    assert seen == [("as the worker's leaf read them",), ("as the server's leaf read them",)]


def test_a_setup_for_every_chart_plans_with_what_its_leaf_says_of_the_files(monkeypatch):
    from types import SimpleNamespace

    import hbuilder.domain.team as team

    seen = _asked_with(monkeypatch)
    monkeypatch.setattr(team, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members))
    monkeypatch.setattr(materials_plan, "setup_pool", lambda *a, **k: [])
    monkeypatch.setattr(materials_plan, "_pool_climb", lambda *a, **k: None)
    leaf = SimpleNamespace(made_from=("as the leaf read them",))
    by_id = {card: card for card in (LEADER, *MEMBERS)}
    opts = {"objective": "expected"}
    assert materials_plan.pool_setup(LEADER, MEMBERS, opts, leaf, by_id, None, None, None) is None
    assert seen == [("as the leaf read them",)]


def test_the_leaf_a_plan_for_the_max_is_judged_on_says_of_the_files_what_its_own_does():
    import dataclasses

    @dataclasses.dataclass(frozen=True)
    class Cfg:
        active_all_fire: bool = False

    @dataclasses.dataclass(frozen=True)
    class Leaf:
        cfg: Cfg
        made_from: tuple | None = None

    leaf = Leaf(Cfg(), ("as the leaf read them",))
    judged = materials_plan.objective_leaf(leaf, {"objective": "max"})
    assert judged is not leaf and judged.made_from == ("as the leaf read them",)
