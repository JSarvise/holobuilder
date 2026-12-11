"""Challenge Live, one stage: the teams that clear it and how likely each is to
(`POST /api/tower/run`, `hbweb/tower.py`; the contract is `TOWER-API.md`).

The searches are the Optimizer's own (`ondemand.Engine`), run on the stage's charts with the
stage's formation bonus in the score (`ScoringConfig.formation`): every figure of a search is then
already the score the stage compares with its target. What this module adds is what a stage asks
beyond a ranking by one figure:

* which charts to search. Every song is looked at briefly first (`LOOK`), and the teams found are
  scored on every chart of it within the player's level: those are the first answers. The charts
  are then searched whole from the most promising down, and one is left when the best its look
  found, `LOOK_MARGIN` added, stays below the best found by the expectation, by the Max and by the
  low percentile alike, and its chance of the target below the best chance. That is a check, not a
  proof: the margin is wider than what a whole search has been measured to add to a look. A chart
  that is left still answers with its look's teams;
* the law of the run (`song_distribution`) of every candidate, hence the chance of the target and
  of each later stage's, the floor and the percentiles. A candidate comes from the ranking by the
  expectation and the best of each number of bonus members, at the slot order best for either
  figure, and from the ranking by the Max when no team is likely enough: a target in the upper
  tail is reached by the teams with the highest top. The candidates are compared on a coarse law
  (`COARSE`) and the rows served on the full one (`FINE`);
* the Unit Score of the team as it would be played, the song chosen, against what the stage asks
  to start: a team can start on one song of a stage and not on another. It decides which teams CAN play, never which play better: an ineligible team is only shown when no
  other is left.
"""

from __future__ import annotations

import bisect
import dataclasses
import functools
import itertools
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hbuilder.domain import live_tower
from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    import threading

    from ondemand import Assumptions, Engine, Filters

    from hbuilder.solver.parallel_refine import RefineContext

# the rows each search hands over: its best by the figure it ranks by
SEARCH_ROWS = 200
# of those, the ones whose law is worked out, by each figure...
LAW_ROWS = 60
# ...and by the expectation within each number of bonus members, which the two rankings can
# crowd out: the bonus moves the Unit Score too, so a team short of it needs one with more
LAW_ROWS_PER_BONUS = 12
# A song's first look: one round of the team search in place of as many as it takes to settle...
LOOK = {"max_rounds": 1, "climb_rounds": 1}
# ...its best teams, worked out on every chart of the song...
LOOK_ROWS = 12
# ...and how far above its look a chart's whole search is allowed to land when one is left
LOOK_MARGIN = 0.03
# ...and one of a song none of whose charts is planned yet, against the planned ones by what the
# boards as they are gave: a plan moves one song against another by more than that (up to 15 % of the
# expectation on 19 songs of five stages), and the charts of one song alike (none of them gained over
# 2 % more than the one planned first)
SONG_MARGIN = 0.20
# The scores a law holds before it groups them in bins (`run_score_distribution`'s `cap`). On the
# coarse one a chance is off by 2e-4 at the most measured and takes a tenth of the time
COARSE, FINE = 20_000, 400_000
# the teams that cannot start, worked out when no other is left
UNABLE_ROWS = 12
ROWS = 20
# two chances are one, for the order, when they agree to these decimals
CHANCE_DIGITS = 4

OBJECTIVES = ("expected", "max")
SORTS = ("chance", "floor", "expected", "max", "cost")
CLASSES = ("ineligible", "impossible", "certain", "likely", "possible")
# under this chance a target is above the middle of every team's runs, where their tops decide
UPPER_HALF = 0.5
# the climb by the Unit Score: the teams whose swaps a round tries, and the sets tried under every
# leader
UNIT_CLIMB: dict[str, Any] = {"neighbours": 2, "polish": 3, "rounds": 12, "pair_moves": 10}
UNIT_CHUNK = 12  # teams a worker's task
# ...and, where no team can start on planned boards either, the best of each number of bonus members on
# each song that are planned for it
UNIT_PLANS = 4
# what a chart is compared with another by, before either is searched whole...
PROMISE = ("expected", "p10", "max")
# ...and by the chance of the target were every score of its runs higher: by each of so many steps
RAISE_STEP, RAISES = 0.01, 70


# ------------------------------------------------------------------ one team's figures


def reach(law: Sequence[tuple[float, float]], target: float) -> float:
    """P(score >= target) of a law `[(score, probability)]`, 1.0 and 0.0 only where it is so."""
    total = math.fsum(p for _v, p in law)
    return math.fsum(p for v, p in law if v >= target) / total


def raised(law: Sequence[tuple[float, float]], target: float) -> tuple[float, ...]:
    """P(score >= target) of `law`, its scores ascending, as it is and were each of them higher by
    every step up to `RAISES` of `RAISE_STEP`, compounded."""
    values = [v for v, _p in law]
    tail = [0.0, *itertools.accumulate(p for _v, p in reversed(law))][::-1]
    return tuple(
        min(1.0, tail[bisect.bisect_left(values, target / (1.0 + RAISE_STEP) ** k)] / tail[0])
        for k in range(RAISES + 1)
    )


def chance_at(near: Sequence[float], factor: float) -> float:
    """The chance `raised` gives with the scores `factor` times higher: the step at or above it."""
    step = math.ceil(math.log(max(factor, 1.0)) / math.log(1.0 + RAISE_STEP) - 1e-9)
    return near[step] if step < len(near) else 1.0


def may_lead(mine: Mapping[str, Any], rivals: Iterable[Mapping[str, Any]], factor: float) -> bool:
    """Whether a chart known by `mine` (`StageRun.note`), its scores `factor` times higher, would be
    as likely to reach the target as the likeliest of `rivals`. Where the chances say the same, the
    low percentile tells them apart, as in the answer (`order_key`)."""
    known = [r for r in rivals if "near" in r]
    if "near" not in mine or not known:
        return False
    best = max(round(r["near"][0], CHANCE_DIGITS) for r in known)
    chance = round(chance_at(mine["near"], factor), CHANCE_DIGITS)
    low = max(r.get("p10", 0.0) for r in known if round(r["near"][0], CHANCE_DIGITS) == best)
    return chance > best or (chance == best and mine.get("p10", 0.0) * factor >= low)


def classify(
    can_start: bool, floor: float, top: float, chance: float, target: float, min_chance: float
) -> str:
    """What a team is on a stage (`CLASSES`), the first that holds. `certain` and `impossible`
    are read off the ends of the law, which are exact, never off a chance that rounds to 1 or 0."""
    if not can_start:
        return "ineligible"
    if top < target:
        return "impossible"
    if floor >= target:
        return "certain"
    return "likely" if chance >= min_chance else "possible"


def card_cost_note(assumptions: Assumptions | None) -> str | None:
    if assumptions is not None and any(
        v != "account" for v in (assumptions.level, assumptions.bloom, assumptions.sp_training)
    ):
        return "Raising cards is not counted in the cost."
    return None


def stages_ahead(tower: live_tower.Tower, stage: live_tower.Stage) -> tuple[live_tower.Stage, ...]:
    """The stages a score could also reach: those after `stage`, up to the first that must be
    played, that one included (a route plays it next)."""
    out = []
    for later in tower.stages:
        if later.number <= stage.number:
            continue
        out.append(later)
        if later.must_play:
            break
    return tuple(out)


def unit_total(unit: int, permil: int) -> int:
    """What a stage compares with the Unit Score it asks for: the deck screen's, its bonus added."""
    return unit + live_tower.unit_bonus(unit, permil)


def unit_figures(stage: live_tower.Stage, unit: int, permil: int) -> dict[str, Any]:
    """The stage's Unit Score check of a team. `unit` is the deck screen's with the song chosen: the
    boards' bonuses for that song count."""
    total = unit_total(unit, permil)
    return {
        "base": unit,
        "bonus": live_tower.unit_bonus(unit, permil),
        "total": total,
        "need": max(0, stage.unit_b),
        "grade": stage.unit_grade(total),
        "can_start": stage.can_start(total),
    }


@dataclass(frozen=True)
class Ask:
    """What a batch of teams is worked out for (`score_setup`)."""

    stage: live_tower.Stage
    targets: tuple[int, ...]  # the scores whose chance is wanted
    cap: int  # `COARSE` or `FINE`
    # a team that reaches the stage's target with this chance at its first slot order is not tried
    # at the other
    enough: float
    unable: bool  # also the law of a team that cannot start
    compiled: bool  # the server has `song_distribution.MERGE_KERNEL` on; a worker starts without
    # what its runs would do, for a team that cannot start: its chart is compared by it
    promise: bool = False


def score_setup(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader id, member ids, chart index, refine level, planned boards or None, objectives,
    Ask[, generation])` -> `(index, {objective: figures} or None, why not)`: one team on one chart as
    the search serves it, in an engine's worker (`materials_plan.dispatch`'s contract).

    The board is the row's own (`parallel_refine.develop_team`, the plan's when it has one), the
    slot order the one each objective plays, as the row's detail works both out
    (`row_detail.two_stage_detail`). Several objectives are for boards that do not depend on it: one
    develop, and one law when both play the same order. The law is kept whole only here: the chance
    of each target and the percentiles are what travels."""
    import materials_plan  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    from hbuilder.domain import song_distribution  # noqa: PLC0415
    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import develop_team, plan_context  # noqa: PLC0415

    index, leader_id, member_ids, chart_index, refine, planned, objectives, ask, *rest = item
    try:
        wanted = [obj.received(obj.ORDER, o) for o in objectives]
        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, "the search was cancelled"
        if ask.compiled and song_distribution.MERGE_KERNEL is None:
            import lawmerge  # noqa: PLC0415

            lawmerge.enable()
        chart = leaf.charts[chart_index]
        cache = materials_plan._plan_cache_of(leaf, by_id, local) if leaf.use_plan_cache else None
        ctx: RefineContext = dataclasses.replace(leaf, charts=(chart,))
        if planned is not None:
            ctx = plan_context(ctx, planned[0], planned[1])
            cache = None
        team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
        developed = develop_team(
            ctx, team, tree_for, budget_for, chart, plan_cache=cache, refine=refine, objective=wanted[0]
        )
        cfg = dataclasses.replace(ctx.cfg, board=developed.board)
        out: dict[str, dict] = {}
        for objective in wanted:
            fig = row_detail.figures(team, chart, cfg, max_order=objective.by_max)
            unit = unit_score(team, chart, cfg, fig["member_order"])
            # the order best for the figure is not always one the stage lets start
            stuck = not ask.stage.can_start(unit_total(unit, cfg.formation_permil(team.members)))
            other = order_to_start(team, chart, cfg, ask.stage, by_max=objective.by_max) if stuck else None
            if other is not None:
                fig = row_detail.figures(team, chart, cfg, at_order=other)
                unit = unit_score(team, chart, cfg, other)
            same = next((f for f in out.values() if f["order"] == fig["member_order"]), None)
            out[str(objective)] = got = same or {
                **_run_figures(team, chart, cfg, fig, unit, ask),
                "fixed_order": other is not None,
                # the boards it is played on, and the Connect cards a plan moves off the team
                "board_state": row_detail.board_state_of(developed),
                "bench_slots": row_detail.planned_bench_slots(ctx, team, developed, planned),
            }
            if got["reach"] is not None and got["reach"][ask.stage.clear_score] >= ask.enough:
                break
        return index, out, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row less, not a dead search
        return index, None, f"{type(exc).__name__}: {exc}"


def unit_score(team, chart, cfg, order: Sequence[str]) -> int:
    """The Unit Score the deck screen shows for `team` in `order` with the song of `chart` chosen."""
    from hbuilder.domain.deck_panel_team import team_deck_panel  # noqa: PLC0415
    from hbuilder.domain.song import song_overall_power  # noqa: PLC0415

    power = song_overall_power(team.members, team.leader, cfg, chart)
    return team_deck_panel(team, cfg, order, overall_power=power, chart=chart).panel.unit_score


def order_to_start(team, chart, cfg, stage: live_tower.Stage, *, by_max: bool) -> tuple[str, ...] | None:
    """The slot order best for the expectation (`by_max`: for the Max) of those whose Unit Score lets
    the team start `stage`; None when there is none. The Unit Score depends on the order only where a
    skill pays one of two tied members, so one order of each case is worked out."""
    from hbuilder.domain.deck_panel_team import slot_order_groups  # noqa: PLC0415
    from hbuilder.domain.song_rank import score_team_orders  # noqa: PLC0415

    permil = cfg.formation_permil(team.members)
    able = [
        order
        for orders in slot_order_groups(team, cfg)
        if stage.can_start(unit_total(unit_score(team, chart, cfg, orders[0]), permil))
        for order in orders
    ]
    if not able:
        return None
    worth = score_team_orders(team, chart, dataclasses.replace(cfg, active_all_fire=True) if by_max else cfg)
    return max(able, key=worth.__getitem__)


def unit_totals(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, [(leader id, member ids)], chart indices[, generation])` -> `(index, totals or None, why
    not)`: of each team, what a stage compares with the Unit Score it asks for (`unit_total`) with the
    song of each chart chosen, at the slot order it is highest in. No note is played. A worker's task,
    as `score_setup`."""
    import materials_plan  # noqa: PLC0415

    from hbuilder.domain.deck_panel_team import slot_order_groups  # noqa: PLC0415
    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

    index, teams, chart_indices, *rest = item
    try:
        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        cache = materials_plan._plan_cache_of(leaf, by_id, local) if leaf.use_plan_cache else None
        out: list[tuple[int, ...]] = []
        for leader_id, member_ids in teams:
            if should_stop is not None and should_stop():
                return index, None, "the search was cancelled"
            team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
            totals = []
            for chart in (leaf.charts[at] for at in chart_indices):
                developed = develop_team(
                    leaf, team, tree_for, budget_for, chart, plan_cache=cache, refine=False
                )
                cfg = dataclasses.replace(leaf.cfg, board=developed.board)
                orders = [g[0] for g in slot_order_groups(team, cfg)] or [tuple(member_ids)]
                unit = max(unit_score(team, chart, cfg, order) for order in orders)
                totals.append(unit_total(unit, cfg.formation_permil(team.members)))
            out.append(tuple(totals))
        return index, out, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - as `score_setup`
        return index, None, f"{type(exc).__name__}: {exc}"


def _run_figures(team, chart, cfg, fig: Mapping, unit: int, ask: Ask) -> dict[str, Any]:
    """The run's law at the order and power of `fig` (`row_detail.figures`), `unit` its Unit Score
    there (`unit_score`): `reach` None, and no law, for a team that cannot start unless it is asked."""
    from hbuilder.domain.song_distribution import run_score_distribution  # noqa: PLC0415

    order = fig["member_order"]
    permil = cfg.formation_permil(team.members)
    out: dict[str, Any] = {
        "order": order,
        "expected": fig["song_est"],
        "max": fig["song_max"],
        "permil": permil,
        "unit": unit,
        "reach": None,
    }
    left = not ask.unable and not ask.stage.can_start(unit_total(unit, permil))
    if left and not ask.promise:
        return out
    law = run_score_distribution(
        team.members, team.leader, chart, cfg, order, fig["deck_power"], cap=ask.cap, keep_law=True
    )
    out["near"] = raised(law["law"], ask.stage.clear_score)
    if left:
        return {**out, "p10": law["p10"]}
    return {
        **out,
        "floor": law["min"],
        **{p: law[p] for p in ("p10", "p50", "p90")},
        # the law's chance of each target; the ends are exact even where its body is binned
        "reach": {t: reach(law["law"], t) for t in ask.targets},
        "exact": law["exact"],
        "bin_width": law["bin_width"],
        # the law and the row are of one board, order and power
        "verified": law["expected_total"] == fig["song_est"] and law["max"] == fig["song_max"],
    }


def sockets_moved(now: Mapping[str, Mapping], then: Mapping[str, Mapping]) -> int:
    """The Connect sockets whose card differs between two states of the boards."""

    def cards(state: Mapping[str, Mapping]) -> dict[tuple[str, str], str]:
        return {(c, s): card for c, e in state.items() for s, card in (e.get("slots") or {}).items() if card}

    a, b = cards(now), cards(then)
    return sum(1 for socket in a.keys() | b.keys() if a.get(socket) != b.get(socket))


def plan_spending(
    whole: Mapping, figures: Mapping, ctx: RefineContext, assumptions
) -> tuple[dict[str, Any], dict[str, dict]]:
    """`(what a row's plan takes from the account as it is now, the account's boards after it)`: the
    nodes it buys and resets, their Hologold and materials, net of what a reset gives back, and the
    Connect sockets whose card changes. The plan's own view counts them the same way
    (`row_detail._whole_plan_cost`, `boardplan.settle_slots`)."""
    import row_detail  # noqa: PLC0415
    from hbweb import basis, boardplan, config  # noqa: PLC0415

    bill = row_detail._whole_plan_cost(whole, ctx)
    if not bill.get("available"):
        raise ValueError(f"the cost of the plan is unknown: {bill.get('reason')}")
    back = {} if assumptions.no_refund else bill["refund"]
    captured = config.read_json(config.BOARD_STATE_PATH) or {}
    state, chosen = boardplan._plan_account_state(figures, whole, captured)
    boardplan.settle_slots(
        state, captured, chosen, boardplan.connect_groups(basis.load_precompute(), assumptions)
    )
    after = {**captured, **state}
    net = {item: bill["materials"].get(item, 0) - back.get(item, 0) for item in bill["materials"] | back}
    spent = {
        "resets": bill["resets"],
        "hologold": bill["hologold"],
        "buys": bill["buys"],
        "points": bill["points"],
        # negative: the resets give back more of it than the plan spends
        "materials": {item: qty for item, qty in sorted(net.items()) if qty},
        "connect": sockets_moved(captured, after),
    }
    return spent, after


# ------------------------------------------------------------------ the stage's answer


@dataclass
class StageRun:
    """One search of a stage: what was asked, and the candidates worked out so far."""

    tower: live_tower.Tower
    stage: live_tower.Stage
    min_chance: float
    sort: str = "chance"
    top: int = ROWS
    # how many rows of every other order the answer also has (`by_other_orders`)
    each_order: int = 0
    # `row_key` -> its row
    rows: dict[tuple, dict] = field(default_factory=dict)
    # ...and what it takes to work it out again (`_Part.work_out`)
    work: dict[tuple, tuple] = field(default_factory=dict)
    # ...and, on boards planned within the materials, every board of the account after its plan
    boards: dict[tuple, dict[str, dict]] = field(default_factory=dict)
    # ...and those whose full law could not be worked out: they stay on the coarse one, which they say
    stuck: set[tuple] = field(default_factory=set)
    # boards -> chart -> the best of each of `PROMISE`, and of `raised`, of any team that can start
    best: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    # ...and any team at all, what a chart is known by while none that can start is found on it: the
    # low percentile and the chances only of those whose law was worked out
    reached: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    # song -> its charts, hardest first: `{difficulty, level, searched}`
    charts: dict[str, dict[str, dict]] = field(default_factory=dict)
    unable: int = 0  # teams that cannot start, not worked out any further
    # the charts and teams whose Max reaches the target and that cannot start: the stage's Unit
    # Score is what stops them
    blocked: set[tuple] = field(default_factory=set)
    # what the search by the Unit Score did (`_Part.by_unit`); None: it was not needed
    unit_search: dict[str, Any] | None = None
    # ...and the best it found of each number of bonus members on each song: (song, leader, members)
    unit_teams: list[tuple[str, str, tuple[str, ...]]] = field(default_factory=list)
    # number of bonus members -> the highest Unit Score, its bonus added, of a team on planned boards
    planned_units: dict[int, dict[str, Any]] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    # what a search of the stage says once for every row: its basis, its notes
    said: dict[str, Any] = field(default_factory=dict)

    @property
    def ahead(self) -> tuple[live_tower.Stage, ...]:
        return stages_ahead(self.tower, self.stage)

    @property
    def targets(self) -> tuple[int, ...]:
        return tuple(dict.fromkeys((self.stage.clear_score, *(s.clear_score for s in self.ahead))))

    def has(self, chart, row: Mapping) -> bool:
        """Whether the team of `row` is worked out on `chart`, on any boards."""
        team = (chart.music_id, chart.difficulty, row["leader"], frozenset(row["members"]))
        return any(key[: len(team)] == team for key in self.rows)

    def add(
        self,
        row: Mapping,
        chart,
        objective: str,
        got: Mapping,
        assumptions: Assumptions | None = None,
        cost: Mapping | None = None,
        cap: int = FINE,
    ) -> tuple:
        """The search's `row` on `chart` with its figures (`score_setup`, on a law of `cap` scores), on
        the boards of `assumptions`, and what its plan spends when they are planned within the
        materials (`plan_spending`). Returns its key (`row_key`)."""
        stage = self.stage
        unit = unit_figures(stage, got["unit"], got["permil"])
        can_start = unit.pop("can_start")
        chance = got["reach"][stage.clear_score]
        names = dict(zip(row["members"], row["member_names"], strict=True))
        order = list(got["order"])
        made = {
            **row,
            "members": order,
            "member_names": [names[m] for m in order],
            "member_order": order,
            # true: another order scores more and its Unit Score is not enough to start
            "fixed_order": got["fixed_order"],
            "best": got["expected"],
            "song_max": got["max"],
            **{p: got[p] for p in ("p10", "p50", "p90")},
            "song": chart.music_id,
            "difficulty": chart.difficulty,
            "level": chart.difficulty_level,
            # the figure whose slot order and plan the row plays: its detail asks for the same
            "objective": objective,
            # the levers its boards are of: a stage planned within the materials also answers with
            # the account's boards as they are, which cost nothing
            "assumptions": dataclasses.asdict(assumptions) if assumptions is not None else None,
            **({"cost": dict(cost)} if cost is not None else {}),
            "tower": {
                "permil": got["permil"],
                "unit": unit,
                "can_start": can_start,
                "score": {k: got[k] for k in ("floor", "p10", "p50", "p90", "expected", "max")},
                "chance": chance,
                "exact": got["exact"],
                "bin_width": got["bin_width"],
                # what its chances are read off: "coarse" while it is only compared with others
                "law": "exact" if got["exact"] else "fine" if cap >= FINE else "coarse",
                "ahead": [
                    {
                        "number": s.number,
                        "clear_score": s.clear_score,
                        "must_play": s.must_play,
                        "chance": got["reach"][s.clear_score],
                    }
                    for s in self.ahead
                ],
                "class": classify(
                    can_start, got["floor"], got["max"], chance, stage.clear_score, self.min_chance
                ),
            },
        }
        key = row_key(made)
        self.rows[key] = made
        self.note(key[-1], _chart_key(chart), got, can_start)
        return key

    def note(self, boards: str, key: str, got: Mapping, can_start: bool) -> None:
        """What a team's figures say of chart `key` (`PROMISE`, `raised`)."""
        for known in (self.reached, self.best) if can_start else (self.reached,):
            held = known.setdefault(boards, {}).setdefault(key, {})
            for name in PROMISE:
                if name in got:
                    held[name] = max(held.get(name, 0.0), got[name])
            if "near" in got:
                held["near"] = tuple(map(max, held.get("near", got["near"]), got["near"]))

    def note_unit(self, key: str, row: Mapping, got: Mapping) -> None:
        """The highest Unit Score on planned boards (`planned_units`), with the figures of one more team."""
        count = got["permil"] // self.stage.bonus_permil if got["permil"] else 0
        total = unit_total(got["unit"], got["permil"])
        if count not in self.planned_units or total > self.planned_units[count]["best"]:
            self.planned_units[count] = {
                "bonus_members": count,
                "best": total,
                "song": key.split("/")[0],
                "leader": row["leader"],
                "members": list(got["order"]),
            }

    def known(self, boards: str) -> dict[str, dict[str, Any]]:
        """What each chart is known to give on `boards`: by the teams that can start on it, or by any
        where none can."""
        return {**self.reached.get(boards, {}), **self.best.get(boards, {})}

    def falls_short(self, boards: str, key: str, margin: float, among: Iterable[str]) -> bool:
        """Whether the best known of chart `key`, `margin` added, is below the best of the charts
        `among` by every figure of `PROMISE` and by the chance of the target (`may_lead`). A chart
        nothing is known of does not."""
        mine = self.known(boards).get(key)
        # a chart is left for one that a team can start on, while there is one
        others = self.best.get(boards) or self.reached.get(boards) or {}
        rivals = [others[k] for k in among if k in others]
        tops = {n: max((r.get(n, 0.0) for r in rivals), default=0.0) for n in PROMISE}
        if mine is None or not any(tops.values()) or may_lead(mine, rivals, 1.0 + margin):
            return False
        return all(mine[name] * (1.0 + margin) < tops[name] for name in PROMISE if name in mine)

    def outplanned(self, boards: str, key: str, done: Sequence[str]) -> bool:
        """Whether chart `key` is not worth a plan on `boards` after those of `done`: what the boards
        as they are gave on it, raised by what the plans raised its song's other charts by, stays
        `LOOK_MARGIN` below the best planned by every figure of `PROMISE` and by the chance of the
        target (`may_lead`). Before any chart of its song is planned, the same boards are compared,
        with `SONG_MARGIN`. While no team can start on `boards` no chart is left: each song is planned
        for itself, so the plan of another may reach the Unit Score, whatever it scores."""
        now, then, able = self.known("as_is"), self.known(boards), self.best.get(boards) or {}
        mine = now.get(key)
        planned = [k for k in done if k in able and k in now]
        if mine is None or not planned:
            return False
        song = key.split("/")[0]
        kin = [k for k in done if k in then and k in now and k.split("/")[0] == song]
        if kin:
            rivals = [able[k] for k in planned]
            gain = {
                n: max(
                    (then[k][n] / now[k][n] for k in kin if then[k].get(n) and now[k].get(n)), default=None
                )
                for n in PROMISE
            }
            margin = 1.0 + LOOK_MARGIN
        else:
            rivals, gain, margin = [now[k] for k in planned], dict.fromkeys(PROMISE, 1.0), 1.0 + SONG_MARGIN
        if any(g is None for n, g in gain.items() if n in mine):
            return False
        if may_lead(mine, rivals, max(g for g in gain.values() if g is not None) * margin):
            return False
        return all(
            mine[n] * gain[n] * margin < max(r.get(n, 0.0) for r in rivals) for n in PROMISE if n in mine
        )

    @property
    def able(self) -> bool:
        """Whether a team found can start."""
        return any(r["tower"]["can_start"] for r in self.rows.values())

    @property
    def chance(self) -> float:
        """The best chance of the teams found that can start."""
        return max((r["tower"]["chance"] for r in self.rows.values() if r["tower"]["can_start"]), default=0.0)

    def ranked(self, sort: str = "") -> tuple[list[dict], bool]:
        """`(the rows in the order asked for, or in that of `sort`, whether none of them can start)`.
        A team served at its two slot orders is one row, the first of them; on the account's boards
        and on planned ones it is two, since one costs and the other does not."""
        rows = sorted(self.rows.values(), key=lambda r: order_key(r, sort or self.sort, self.min_chance))
        able = [r for r in rows if r["tower"]["can_start"]]
        out, seen = [], set()
        for row in able or rows:
            song, difficulty, leader, members, _objective, boards = row_key(row)
            team = (song, difficulty, leader, members, boards)
            if team not in seen:
                seen.add(team)
                out.append(row)
        return out, bool(rows) and not able

    def shown(self) -> tuple[list[dict], list[dict], list[dict], bool]:
        """`(the whole ranking, the rows of it to show, the first row of each chart those have none of,
        whether no team can start)`."""
        ranking, ineligible = self.ranked()
        charts = {(r["song"], r["difficulty"]) for r in ranking[: self.top]}
        others: dict[tuple, dict] = {}
        for row in ranking[self.top :]:
            chart = (row["song"], row["difficulty"])
            if chart not in charts:
                others.setdefault(chart, row)
        return ranking, ranking[: self.top], list(others.values()), ineligible

    def by_other_orders(self) -> list[dict]:
        """The first `each_order` rows of every order but the one asked for, without those `shown`
        has: the strongest teams and the planned ones can all be past its end when enough others are
        certain enough for nothing."""
        if not self.each_order:
            return []
        _ranking, rows, others, _none = self.shown()
        seen = {row_key(r) for r in (*rows, *others)}
        out = []
        for sort in (s for s in SORTS if s != self.sort):
            for row in self.ranked(sort)[0][: self.each_order]:
                if row_key(row) not in seen:
                    seen.add(row_key(row))
                    out.append(row)
        return out

    def _detail_rows(self, rows: list[dict]) -> list[dict]:
        """Carry the purchased nodes and socket placements used by each planned play into its detail."""
        if not self.boards:
            return rows
        from tower_options import stated  # noqa: PLC0415

        out = []
        for row in rows:
            boards = self.boards.get(row_key(row))
            if boards is not None:
                row = {**row, **stated(row, boards)}
            out.append(row)
        return out

    def payload(self) -> dict[str, Any]:
        ranking, rows, others, ineligible = self.shown()
        counts = dict.fromkeys(CLASSES, 0)
        for row in self.rows.values():
            counts[row["tower"]["class"]] += 1
        counts["ineligible"] += self.unable
        return {
            **self.said,
            "scope": "tower",
            "tower": self.tower.id,
            "stage": self.stage.number,
            "clear_score": self.stage.clear_score,
            "min_chance": self.min_chance,
            "sort": self.sort,
            "songs": [
                {"song": song, "charts": [dict(c) for c in charts.values()]}
                for song, charts in self.charts.items()
            ],
            # true: no team found reaches the Unit Score, and the rows are of those that do not
            "only_ineligible": ineligible,
            # teams left out that could reach the target, were their Unit Score enough to start
            "blocked": len(self.blocked),
            # ...and what was tried for one that can
            "unit_search": self.unit_search
            and {**self.unit_search, "planned": [self.planned_units[n] for n in sorted(self.planned_units)]},
            "classes": counts,
            "ranking_size": len(ranking),
            "ranking": self._detail_rows(rows),
            # the first row of each chart `ranking` has none of: one strong chart can fill it alone,
            # and an easier one that clears as well is worth seeing
            "other_charts": self._detail_rows(others),
            "other_orders": self._detail_rows(self.by_other_orders()),
            "failed": self.failed[:10],
        }


def row_key(row: Mapping) -> tuple:
    """`(song, difficulty, leader, members as a set, objective, whose boards)`: a row of a stage's
    answer, by what makes it one."""
    boards = (row["assumptions"] or {}).get("boards", "")
    team = (row["leader"], frozenset(row["members"]))
    return (row["song"], row["difficulty"], *team, row["objective"], boards)


def _chart_key(chart) -> str:
    return f"{chart.music_id}/{chart.difficulty}"


def order_key(row: Mapping, sort: str, min_chance: float) -> tuple:
    """Where a row stands, smallest first. By `chance`, the teams that reach the chance the player
    accepts come first, the cheapest of them first (what is certain enough needs no more spent on
    it), then the others by their chance. Chances that say the same are told apart by how low the
    run falls when it goes badly, its low percentile and its floor. Every order ends by the team
    itself, so equal rows keep one order from one answer to the next."""
    t = row["tower"]
    score, chance = t["score"], t["chance"]
    price = cost_key(row)
    team = (row["song"], row["difficulty"], row["leader"], *row["members"])
    last = (-round(chance, CHANCE_DIGITS), -score["p10"], -score["floor"], price, -score["expected"], *team)
    if sort == "chance":
        enough = chance >= min_chance
        return (not enough, price if enough else (), *last)
    if sort == "cost":
        return (price, *last)
    return (-score[sort], *last)


def cost_key(row: Mapping) -> tuple:
    """A row's cost as it is compared: fewer boards reset, then fewer materials, then fewer Connect
    cards moved. Boards as they are cost nothing."""
    cost = row.get("cost") or {}
    return (cost.get("resets") or 0, sum((cost.get("materials") or {}).values()), cost.get("connect") or 0)


# ------------------------------------------------------------------ the search


def candidates(ranking: Sequence[Mapping], permil_of: Callable[[Mapping], int]) -> list[Mapping]:
    """The rows of a chart's ranking to work out: its best `LAW_ROWS` and, by the expectation, the
    best of each number of bonus members."""
    picked = {(r["leader"], frozenset(r["members"])): r for r in ranking[:LAW_ROWS]}
    taken: dict[int, int] = {}
    for row in sorted(ranking, key=lambda r: -r["best"]):
        permil = permil_of(row)
        taken[permil] = taken.get(permil, 0) + 1
        if taken[permil] <= LAW_ROWS_PER_BONUS:
            picked.setdefault((row["leader"], frozenset(row["members"])), row)
    return list(picked.values())


def figures_of(
    eng: Engine, tasks: Iterable[Sequence[Any]], cancel
) -> dict[int, tuple[dict | None, str | None]]:
    """`score_setup` over `tasks` in the engine's workers, by their index."""
    import materials_plan  # noqa: PLC0415
    import ondemand  # noqa: PLC0415

    got = {
        index: (fig, why)
        for index, fig, why in materials_plan.dispatch(eng.pool, tasks, cancel, task=score_setup)
    }
    if cancel is not None and cancel.is_set():
        raise ondemand.Cancelled()
    return got


def run_stage(
    run: StageRun,
    charts: Mapping[str, Sequence[str]],
    filters: Filters,
    assumptions: Assumptions | None,
    *,
    engine: Engine,
    emit: Callable[[dict], None],
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """The stage's answer (`StageRun.payload`) on the boards of `assumptions`, added to what `run`
    already holds. `charts`: `{song: its charts' keys, hardest first}`, all of them the engine's.
    `partial` carries the answer so far after every step; a cancel raises (`ondemand.Cancelled`)
    and the last `partial` is what was found.

    Boards planned within the materials cannot be looked at briefly, since each plan is most of a
    search: their charts are taken by what the account's boards as they are gave there, so `run`
    has been through those first."""
    part = _Part(run, charts, filters, assumptions, engine, emit, cancel)
    if not part.replan:
        for number, song in enumerate(charts, 1):
            part.look(song, number)
        if not run.able:
            part.by_unit()
    # with none that can start on boards a search can be told of, better scores change nothing
    if run.able or part.replan:
        part.search_all("expected")
    if run.blocked and run.unit_search is None and not part.replan:
        part.by_unit()
    if part.replan and not run.able:
        part.plan_by_unit()
    # the teams of the highest top: asked for, or needed for a target only the upper half of a run
    # reaches. With none that can start it is the Unit Score that is missing, not the top.
    if run.sort == "max" or (run.able and run.chance < min(run.min_chance, UPPER_HALF)):
        part.search_all("max")
    part.finish()
    return run.payload()


class _Part:
    """A stage's search on one engine, its boards of one kind (`run_stage`)."""

    def __init__(self, run, charts, filters, assumptions, engine, emit, cancel) -> None:
        self.run, self.charts, self.filters, self.assumptions = run, charts, filters, assumptions
        self.engine, self.emit, self.cancel = engine, emit, cancel
        self.boards = assumptions.boards if assumptions is not None else ""
        self.replan = assumptions is not None and assumptions.replan
        # boards as they are do not depend on the figure: a team can play either slot order
        self.as_is = self.boards == "as_is"
        self.found: list[tuple[str, tuple[str, ...]]] = []  # teams a look found, to start the next from
        # what the teams scored, by chart and figure: a look's are not scored again by the whole search
        self.scores: dict[tuple[str, str], dict] = {}
        self.number = {song: k for k, song in enumerate(charts, 1)}
        self.holomems = run.stage.formation or (0, ())
        for song, keys in charts.items():
            for key in keys:
                chart = engine.charts[engine.index[key]]
                run.charts.setdefault(song, {}).setdefault(
                    key,
                    {"difficulty": chart.difficulty, "level": chart.difficulty_level, "searched": False},
                )

    def permil_of(self, row: Mapping) -> int:
        permil, holomems = self.holomems
        return permil * sum(1 for m in row["members"] if "chr-" + m.split("-")[1] in holomems)

    def partial(self) -> None:
        self.emit({"type": "partial", "payload": self.run.payload()})

    def teams(self, key: str, objective: str, **kw) -> list[Mapping]:
        """The ranking of one search of chart `key`."""
        song = key.split("/")[0]
        where = {"song": self.number[song], "songs": len(self.charts), "chart": key}
        where["phase"] = "look" if "effort" in kw else "search"

        def say(event: dict) -> None:
            told = event.get("type") == "progress"
            self.emit({**event, "stage": "search", "tower": where} if told else event)

        got = self.engine.search(
            key,
            self.filters,
            emit=say,
            cancel=self.cancel,
            assumptions=self.assumptions,
            objective=objective,
            scores=self.scores.setdefault((key, objective), {}),
            # each answer chooses what the stage searches next: the search's own, as it is alone
            extras=False,
            **kw,
        )
        self.run.failed += got.get("materials_failed") or []
        self.run.said = {
            k: got[k] for k in ("basis_id", "basis", "assumptions", "notes", "filters", "play") if k in got
        }
        if note := card_cost_note(self.assumptions):
            self.run.said["notes"] = [*self.run.said.get("notes", ()), note]
        return got["ranking"]

    def look(self, song: str, number: int) -> None:
        """A brief search of the song's hardest chart, its best teams worked out on every chart."""
        hardest, *easier = self.charts[song]
        ranking = self.teams(hardest, "expected", effort=LOOK, start=self.found, top=LOOK_ROWS)
        rows = ranking[:LOOK_ROWS]
        self.found += [(r["leader"], tuple(r["members"])) for r in rows]
        self.work_out("expected", [(hardest, r) for r in rows], promise=True)
        if number == 1:
            self.partial()  # the first answer, before the easier charts
        # on another chart the team is on its plain board, and every figure is `work_out`'s
        plain = {"refined": False, "best_plain": None}
        self.work_out("expected", [(key, {**r, **plain}) for key in easier for r in rows], promise=True)
        self.partial()

    def search_all(self, objective: str) -> None:
        """Every chart that can still give the best team, searched whole for `objective`, the most
        promising first."""
        # what each chart is known to give: on these boards, or before they are planned
        basis = "as_is" if self.replan else self.boards
        left = [key for keys in self.charts.values() for key in keys]
        done: list[str] = []
        name = "max" if objective == "max" else "expected"
        while left:
            known = self.run.known(basis)
            key = max(left, key=lambda k: (known.get(k) or {}).get(name, 0.0))
            left.remove(key)
            if self.replan:
                if self.run.outplanned(self.boards, key, done):
                    continue
            elif self.run.falls_short(basis, key, LOOK_MARGIN, known):
                continue
            # the top alone is looked for: a chart whose top stays that far under the target has none
            top = (known.get(key) or {}).get("max", math.inf)
            if (objective, self.run.sort, self.replan) == ("max", "chance", False):
                if top * (1.0 + LOOK_MARGIN) < self.run.stage.clear_score:
                    continue
            rows = candidates(self.teams(key, objective, top=SEARCH_ROWS), self.permil_of)
            self.work_out(objective, [(key, r) for r in rows])
            self.run.charts[key.split("/")[0]][key]["searched"] = True
            done.append(key)
            self.partial()

    def by_unit(self) -> None:
        """Teams that can start, for a stage whose Unit Score stops those the searches find: climbs
        (`joint_search.climb`) by the Unit Score with its bonus until it is enough, and by the
        expectation from there. One for each song, on its most promising chart, since the boards'
        bonuses for a song are in the Unit Score with it chosen; and for each number of bonus members,
        since a swap that changes it is a worse team before it is a better one. Each starts from the
        teams found that have as many, or from the strongest cards. The best that can start on a song
        are worked out on every chart of it. A climb tries a change or two at a time: that it finds
        none does not say the account has none."""
        import joint_search  # noqa: PLC0415
        import materials_plan  # noqa: PLC0415
        import ondemand  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        run, eng, need = self.run, self.engine, max(0, self.run.stage.unit_b)
        pool, usable = ondemand.candidates(eng.reps, self.filters)
        leaders = ondemand.matching_leaders(usable, self.filters)
        position = {c.id: k for k, c in enumerate(pool)}
        lpos = {c.id: k for k, c in enumerate(leaders)}
        known = run.known(self.boards)
        # the Unit Score does not depend on the chart, only on its song
        ats = [
            eng.index[max(keys, key=lambda k: (known.get(k) or {}).get("expected", 0.0))]
            for keys in self.charts.values()
        ]
        units: dict[tuple, tuple[int, ...]] = {}  # what a team has on each song

        def score(number: int, pairs: Sequence[tuple[int, tuple[int, ...]]]) -> list[float]:
            fresh = [p for p in pairs if p not in units]
            named = [(leaders[li].id, tuple(pool[i].id for i in s)) for li, s in fresh]
            chunks = [named[k : k + UNIT_CHUNK] for k in range(0, len(named), UNIT_CHUNK)]
            tasks = [(k, chunk, ats) for k, chunk in enumerate(chunks)]
            got = {
                k: (totals, why)
                for k, totals, why in materials_plan.dispatch(eng.pool, tasks, self.cancel, task=unit_totals)
            }
            if self.cancel is not None and self.cancel.is_set():
                raise ondemand.Cancelled()
            found: list[tuple[int, ...]] = []
            for k in range(len(chunks)):
                part, why = got[k]
                if part is None:
                    raise RuntimeError(f"the Unit Score of a team: {why}")
                found += part
            units.update(zip(fresh, found, strict=True))
            totals = [units[p][number] for p in pairs]
            able = [k for k, total in enumerate(totals) if total >= need]
            teams = [Team(leaders[pairs[k][0]], tuple(pool[i] for i in pairs[k][1])) for k in able]
            worth = eng.pool.batch_score(teams, chart_indices=(ats[number],)) if teams else []
            out = [float(total) for total in totals]
            for k, value in zip(able, worth, strict=True):
                out[k] = need + float(value)
            return out

        def allowed(count: int, li: int, s: tuple[int, ...]) -> bool:
            if len(bonus.intersection(s)) != count:
                return False
            return not self.filters.no_leader_overlap or all(pool[i].member != leaders[li].member for i in s)

        bonus = {i for i, c in enumerate(pool) if "chr-" + c.id.split("-")[1] in self.holomems[1]}
        require = tuple(position[m] for m in self.filters.require)
        strongest = sorted(range(len(pool)), key=lambda i: (-pool[i].stats.total(), i))

        def strong(count: int) -> tuple[int, ...] | None:
            """The strongest cards of five holomems, the required ones and `count` of the bonus in."""
            picked = list(require)
            for i in strongest:
                have = sum(1 for j in picked if j in bonus)
                room = count - have if i in bonus else (5 - count) - (len(picked) - have)
                if len(picked) < 5 and room > 0 and pool[i].member not in {pool[j].member for j in picked}:
                    picked.append(i)
            held = sum(1 for i in picked if i in bonus)
            return tuple(sorted(picked)) if (len(picked), held) == (5, count) else None

        seen = (
            *self.found,
            *((r["leader"], tuple(r["members"])) for r in run.rows.values()),
            *((leader, tuple(members)) for _key, leader, members in run.blocked),
        )
        start = sorted(
            {
                (lpos[leader], tuple(sorted(position[m] for m in members)))
                for leader, members in seen
                if leader in lpos and all(m in position for m in members)
            }
        )
        rows = []
        with eng.lock:
            for number, (song, keys) in enumerate(self.charts.items()):
                where = {"song": number + 1, "songs": len(self.charts), "chart": keys[0], "phase": "unit"}
                self.emit({"type": "progress", "stage": "search", "tower": where})
                able: list[tuple[float, int, tuple[int, ...]]] = []
                for count in range(6):
                    these = [(li, s) for li, s in start if len(bonus.intersection(s)) == count]
                    if (made := strong(count)) is not None:
                        these += [(li, made) for li in range(len(leaders))]
                    if these:
                        climbed = joint_search.climb(
                            pool,
                            leaders,
                            functools.partial(score, number),
                            these,
                            require=require,
                            allowed=functools.partial(allowed, count),
                            **UNIT_CLIMB,
                        )
                        able += [r for r in climbed["ranking"] if units[r[1], r[2]][number] >= need]
                        most = sorted(climbed["ranking"], key=lambda r: -units[r[1], r[2]][number])
                        run.unit_teams += [
                            (song, leaders[li].id, tuple(pool[i].id for i in s))
                            for _v, li, s in most[:UNIT_PLANS]
                        ]
                able.sort(key=lambda r: (-r[0], r[1], r[2]))
                singers = eng.charts[ats[number]].singers or ()
                rows += [
                    (key, ondemand.plain_row(leaders[li], [pool[i] for i in s], value, singers))
                    for value, li, s in able[:LOOK_ROWS]
                    for key in keys
                ]
        if not units:
            return
        songs = list(self.charts)
        best: dict[int, dict[str, Any]] = {}
        for (li, s), totals in units.items():
            count, top = len(bonus.intersection(s)), max(totals)
            if count not in best or top > best[count]["best"]:
                best[count] = {
                    "bonus_members": count,
                    "best": top,
                    "song": songs[totals.index(top)],
                    "leader": leaders[li].id,
                    "members": [pool[i].id for i in s],
                }
        by_bonus = [best[count] for count in sorted(best)]
        run.unit_search = {
            "boards": self.boards,
            "tried": len(units),
            "able": sum(max(totals) >= need for totals in units.values()),
            "need": need,
            # the highest Unit Score with its bonus of those tried, whose it is and on which song...
            **{k: v for k, v in max(by_bonus, key=lambda b: b["best"]).items() if k != "bonus_members"},
            # ...and of each number of bonus members
            "by_bonus": by_bonus,
        }
        self.work_out("expected", rows)
        self.partial()

    def plan_by_unit(self) -> None:
        """The teams of the highest Unit Score on the account's boards (`by_unit`), each planned for its
        song: the searches choose by the score the teams they plan."""
        import ondemand  # noqa: PLC0415

        eng, known = self.engine, self.run.known("as_is")
        by_difficulty: dict[str, list[tuple]] = {}
        for song, leader, members in dict.fromkeys(self.run.unit_teams):
            key = max(self.charts[song], key=lambda k: (known.get(k) or {}).get("expected", 0.0))
            by_difficulty.setdefault(eng.charts[eng.index[key]].difficulty, []).append((key, leader, members))
        rows = []
        for teams in by_difficulty.values():
            values = eng.planned_values(teams, self.assumptions, "expected", self.cancel, own_chart=True)
            for (key, leader, members), value in zip(teams, values or ()):
                if value is not None:
                    cards = [eng.by_id[m] for m in members]
                    singers = eng.charts[eng.index[key]].singers or ()
                    rows.append((key, ondemand.plain_row(eng.by_id[leader], cards, value, singers)))
        self.work_out("expected", rows)
        self.partial()

    def work_out(self, objective: str, rows: Sequence[tuple[str, Mapping]], *, promise: bool = False) -> None:
        """The figures of the teams `rows` (`(chart, the search's row)`), found by `objective`, into
        the stage's answer. `promise`: what the runs of those that cannot start would do, too."""
        todo: list[tuple] = []
        for key, row in rows:
            plan = None
            if self.replan:
                # on the very plan its search served it on; without it there is no board to score
                plan = self.engine.served_plan(
                    self.engine.index[key], row["leader"], row["members"], self.assumptions, objective
                )
                if plan is None:
                    self.run.failed.append(f"{row['leader_name']}: its plan is no longer held")
                    continue
            todo.append((key, row, plan, OBJECTIVES if self.as_is else (objective,)))
        unable = self._figures(todo, COARSE, unable=False, promise=promise)
        if unable and not self.run.able:
            self._figures(unable[:UNABLE_ROWS], COARSE, unable=True)
            unable = unable[UNABLE_ROWS:]
        self.run.unable += len(unable)

    def score_on(self, state: dict[str, dict], rows: Sequence[tuple[str, Mapping]]) -> None:
        """The teams `rows` (`(chart, row)`) on the boards of `state` (`{chr: {nodes, slots}}` of every
        holomem), each board and each Connect card where it says, in place of the account's own."""
        import materials_plan  # noqa: PLC0415
        import ondemand  # noqa: PLC0415

        bench: Mapping | None = materials_plan.bench_of(state)
        if self.assumptions is not None and self.assumptions.bloom != "account":
            bench = ondemand.bench_at_bloom(self.assumptions, self.engine.built["ctx"], state, bench)
        todo: list[tuple] = []
        for key, row in rows:
            holomems = {"chr-" + c.split("-")[1] for c in (row["leader"], *row["members"])}
            team = {c: {**state.get(c, {"nodes": [], "slots": {}}), "dealt": True} for c in holomems}
            todo.append((key, {**row, "refined": False}, (team, bench, {}), OBJECTIVES))
        self._figures(todo, COARSE, unable=False)

    def finish(self) -> None:
        """The rows to show on their full law, until every one that has it is."""

        def shown() -> list[dict]:
            _ranking, rows, others, _none = self.run.shown()
            return [*rows, *others, *self.run.by_other_orders()]

        while self.refine(shown()):
            pass

    def refine(self, rows: Iterable[Mapping]) -> bool:
        """Work out on the full law those of `rows` that are on these boards and on the coarse one.
        Whether there were any. One that fails is not tried again (`StageRun.stuck`)."""
        run = self.run
        coarse = run.work.keys() - run.stuck
        keys = [k for k in map(row_key, rows) if k[-1] == self.boards and k in coarse]
        if keys:
            self._figures([run.work[k] for k in keys], FINE, unable=True)
            run.stuck |= run.work.keys() & keys
        return bool(keys)

    def _figures(
        self, todo: Sequence[tuple], cap: int, *, unable: bool, promise: bool = False
    ) -> list[tuple]:
        """`todo` (`(chart, row, plan, objectives)`) worked out with a law of `cap` scores into the
        answer. Returns those that cannot start, left without one unless `unable`. `promise`: their
        runs are still known by the chart (`StageRun.note`)."""
        from hbuilder.domain import song_distribution  # noqa: PLC0415

        run = self.run
        ask = Ask(
            run.stage,
            run.targets,
            cap,
            # by the Max a row plays the order of its Max; a row worked out again, the one it has
            run.min_chance if run.sort != "max" else math.inf,
            unable,
            song_distribution.MERGE_KERNEL is not None,
            promise,
        )
        tasks = [
            (
                k,
                row["leader"],
                tuple(row["members"]),
                self.engine.index[key],
                row.get("refined") or False,
                plan,
                objectives,
                ask,
            )
            for k, (key, row, plan, objectives) in enumerate(todo)
        ]
        left = []
        for k, (figures, why) in sorted(figures_of(self.engine, tasks, self.cancel).items()):
            key, row, plan, _objectives = todo[k]
            if figures is None:
                run.failed.append(f"{row['leader_name']}: {why}")
                continue
            if self.replan:
                for got in figures.values():
                    run.note_unit(key, row, got)
            if all(got["reach"] is None for got in figures.values()):
                left.append(todo[k])
                for got in figures.values():
                    run.note(self.boards, key, got, can_start=False)
                if any(got["max"] >= run.stage.clear_score for got in figures.values()):
                    run.blocked.add((key, row["leader"], frozenset(row["members"])))
            for played, got in figures.items():
                if got["reach"] is None:
                    continue
                cost = after = None
                if self.replan and plan is not None:
                    cost, after = plan_spending(plan[2], got, self.engine.built["ctx"], self.assumptions)
                chart = self.engine.charts[self.engine.index[key]]
                at = run.add(row, chart, played, got, self.assumptions, cost, cap)
                if after is not None:
                    run.boards[at] = after
                if cap == FINE or got["exact"]:
                    run.work.pop(at, None)
                else:
                    run.work[at] = (key, row, plan, (played,))
        return left
