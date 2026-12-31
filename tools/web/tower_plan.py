"""Account-board Challenge Live routes, shared team scoring and targeted stage searches."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache, partial
from typing import Any

import materials_plan
import ondemand
import tower_mode
import tower_route_pool
from hbweb import jobs
from hbweb import tower as api
from job_progress import JobProgress
from tower_options import card_changes as card_distance
from tower_options import discard_unscored, warn_team

from hbuilder.domain import live_tower, song_distribution
from hbuilder.domain.card import Card
from hbuilder.domain.gates import leader_gate_targets
from hbuilder.domain.team import MEMBER_COUNT
from hbuilder.domain.tower_route import Cost, Option, Policy, RoutePlanner, ScoreTails

# Cheap statistical seeds and the best teams from earlier searches share the same score path.
SEED_SHORTLIST = 3
REFINED_TEAMS = 3
ROUTE_BEAM = 4
ROUTE_OPTIONS = 24
# One small search supplies a leader and core members to carry across the whole segment.
FIRST_LOOK = {
    **tower_mode.LOOK,
    "initial_sets": 96,
    "leader_samples": 2,
    "gate_samples": 2,
    "step": 64,
    "polish": 3,
    "neighbours": 2,
    "gate_repair": 2,
    "diverse": 3,
    "diverse_anchors": 1,
}
# A stage whose best team fails more often than this is worth a closer look at other teams.
STEADY = 0.99
type Roster = tuple[str, tuple[str, ...]]
type Emit = Callable[[dict], None]
type EngineFor = Callable[[Mapping], ondemand.Engine]


def parse(body: Mapping) -> dict:
    if not isinstance(body, Mapping):
        raise ValueError("the body must be an object")
    tower = api._pick_tower(body)
    last = tower.stages[-1].number
    cleared = api._whole(body, "cleared", 0, last)
    if cleared is None:
        cleared = live_tower.cleared_stage(api._missions(), tower.id)
    if cleared is None:
        raise ValueError("Set the last stage cleared. Your account does not report it.")
    target = api._whole(body, "to", tower.stages[0].number, last)
    target = last if target is None else target
    if tower.stage(target) is None or cleared and tower.stage(cleared) is None:
        raise ValueError("The goal and the last stage cleared must belong to this tower.")
    skips = body.get("skips", "none")
    if skips not in ("by_target", "none"):
        raise ValueError("skips must be none or by_target")
    rewards = body.get("rewards", False)
    if not isinstance(rewards, bool):
        raise ValueError("rewards must be true or false")
    # Ignore the single-stage controls even if a caller reuses its stage request.
    player = {k: v for k, v in body.items() if k not in ("stage", "songs", "sort", "top", "formation")}
    first = live_tower.next_stage(tower, cleared) or tower.stages[-1]
    opts = api.parse_run({**player, "stage": first.number}, allow_empty_charts=True)
    assumptions = opts["assumptions"]
    if player.get("basis", "account") != "account" or assumptions is None:
        raise ValueError("Route planning uses your current account. Select your owned cards.")
    stages = [s for s in tower.stages if cleared < s.number <= target]
    charts = {s.number: api._charts(s, player, allow_empty=True) for s in stages}
    return {
        **opts,
        "play": ondemand.without_formation(opts["play"]),
        "stages": stages,
        "stage_charts": charts,
        "cleared": cleared,
        "to": target,
        "skips": skips,
        "rewards": rewards,
        "max_level": api._whole(player, "max_level", 1, api.songs.MAX_LEVEL_CAP),
    }


def shown(opts: Mapping) -> dict:
    return {
        "tower": opts["tower"].id,
        **{k: opts[k] for k in ("cleared", "to", "min_chance", "skips", "rewards")},
    }


@dataclass
class Book:
    runs: dict[int, tower_mode.StageRun] = field(default_factory=dict)
    ratings: tower_route_pool.Ratings = field(default_factory=dict)
    board_plans: dict[tuple, tower_mode.StageRun] = field(default_factory=dict)
    weak_searches: dict[tuple, tuple[dict, ...]] = field(default_factory=dict)
    purchases: dict[tuple, dict] = field(default_factory=dict)
    layout_laws: dict[tuple, tuple[dict, bool]] = field(default_factory=dict)
    teams: dict[Roster, dict] = field(default_factory=dict)
    core: Roster | None = None
    specialists: dict[int, dict[Roster, dict]] = field(default_factory=dict)
    searched: set[int] = field(default_factory=set)
    # A rejected team needs its Unit Score for the blocker, and no song-score law.
    units: dict[int, dict[tuple, int]] = field(default_factory=dict)
    # Stages whose best teams have been changed card by card.
    steadied: set[int] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def rejected(self, stage: int, chart: str, roster: Roster, unit: int) -> None:
        by_team = self.units.setdefault(stage, {})
        key = (chart, roster)
        by_team[key] = max(unit, by_team.get(key, 0))


@lru_cache(maxsize=6)
def _book(
    account: str,
    tower: live_tower.Tower,
    filters: tuple,
    play: tuple,
    cap: int | None,
    chance: float,
    cards: tuple,
) -> Book:
    return Book()


def _roster(row: Mapping) -> Roster:
    return row["leader"], tuple(sorted(row["members"]))


def _lineup(leader: Card, members: Collection[Card]) -> dict:
    return {
        "leader": leader.id,
        "leader_name": f"{leader.member} / {leader.costume_name}",
        "members": [c.id for c in members],
        "member_names": [c.member for c in members],
        "refined": False,
    }


_WINNER_LOCK = threading.Lock()


@lru_cache(maxsize=6)
def _winners(
    account: str, tower: live_tower.Tower, filters: tuple, play: tuple, assumptions: tuple
) -> dict[int, dict[Roster, dict]]:
    return {}


def remember(opts: Mapping, account: str | None, ranking: Sequence[dict]) -> None:
    """Keep distinct stage winners to try on other songs and stages under the same settings."""
    if not account:
        return
    with _WINNER_LOCK:
        by_stage = _winners(
            account,
            opts["tower"],
            opts["filters"].key(),
            ondemand.without_formation(opts["play"]),
            opts["assumptions"].key(),
        )
        by_stage[opts["stage"].number] = {_roster(r): r for r in ranking[:REFINED_TEAMS]}


def _gate_leaders(
    members: Collection[Card], leaders: Sequence[Card], filters: ondemand.Filters, leader: Card
) -> list[Card]:
    """The first of `leaders` (strongest first) that may lead `members` for each generation
    their leader gates name ("When Gen 5 is the Leader") and `leader` does not open: the
    strongest legal leader need not turn a member's PASSIVE on. Empty without such a gate."""
    gens = [
        g
        for g in dict.fromkeys(g for c in members if isinstance(c, Card) for g in leader_gate_targets(c))
        if g not in leader.generations
    ]
    used = {c.member for c in members}
    out: list[Card] = []
    for gen in gens:
        pick = next(
            (
                c
                for c in leaders
                if gen in c.generations and not (filters.no_leader_overlap and c.member in used)
            ),
            None,
        )
        if pick is not None and pick not in out:
            out.append(pick)
    return out


def _seeds(
    engine: ondemand.Engine, stages: Sequence[live_tower.Stage], filters: ondemand.Filters
) -> dict[Roster, dict]:
    """Strong owned members, with a second roster for each stage's bonus characters."""
    pool, usable = ondemand.candidates(engine.reps, filters)
    leaders = ondemand.matching_leaders(usable, filters)
    ondemand.check_legal(pool, leaders, filters)
    owned = {c.id: c for c in pool}
    pins = [owned[k] for k in dict.fromkeys(filters.require) if k in owned]
    if len(pins) != len(set(filters.require)):
        raise ValueError("A required member is unavailable with these card filters.")
    leaders = sorted(leaders, key=lambda c: (-c.stats.total(), c.id))
    teams = {}
    for bonus in dict.fromkeys([(), *(s.bonus_chr_ids for s in stages)]):
        ranked = sorted(
            pool, key=lambda c: ("chr-" + c.id.split("-")[1] not in bonus, -c.stats.total(), c.id)
        )
        for leader in leaders:
            members = list(pins)
            used = {c.member for c in members}
            if filters.no_leader_overlap:
                if leader.member in used:
                    continue
                used.add(leader.member)
            for card in ranked:
                if len(members) == MEMBER_COUNT:
                    break
                if card.member not in used:
                    members.append(card)
                    used.add(card.member)
            if len(members) == MEMBER_COUNT:
                row = _lineup(leader, members)
                teams[_roster(row)] = row
                for gated in _gate_leaders(members, leaders, filters, leader):
                    row = _lineup(gated, members)
                    teams[_roster(row)] = row
                break
    return teams


def _bonus_variants(
    engine: ondemand.Engine, base: dict, stage: live_tower.Stage, pool: Sequence, filters: ondemand.Filters
) -> dict[Roster, dict]:
    """Keep the winning leader and core, trying one more bonus holomem at a time."""
    leader = engine.by_id[base["leader"]]
    original = sorted((engine.by_id[k] for k in base["members"]), key=lambda c: -c.stats.total())
    fixed = {c.member: c for c in original if c.id in filters.require}
    bonus: dict[str, Card] = {}
    for c in pool:
        if (
            "chr-" + c.id.split("-")[1] in stage.bonus_chr_ids
            and c.member not in fixed
            and (not filters.no_leader_overlap or c.member != leader.member)
        ):
            bonus.setdefault(c.member, c)
    choices = list(bonus.values())
    variants = {}
    leaders: list[Card] | None = None
    for count in range(1, min(len(choices), MEMBER_COUNT - len(fixed)) + 1):
        members = dict(fixed)
        for c in (*choices[:count], *original):
            members.setdefault(c.member, c)
            if len(members) == MEMBER_COUNT:
                break
        row = _lineup(leader, members.values())
        variants[_roster(row)] = row
        # a bonus member whose leader gate the winning leader does not open: the same lineup
        # under the strongest legal leader that does
        if any(isinstance(c, Card) and leader_gate_targets(c) for c in members.values()):
            if leaders is None:
                _, usable = ondemand.candidates(engine.reps, filters)
                leaders = sorted(
                    ondemand.matching_leaders(usable, filters), key=lambda c: (-c.stats.total(), c.id)
                )
            for gated in _gate_leaders(members.values(), leaders, filters, leader):
                row = _lineup(gated, members.values())
                variants[_roster(row)] = row
    return variants


def score_team(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """Score one shared roster with this stage's formation in the normal stage scorer."""
    play, task, *generation = item
    leaf, by_id, tree, budget, stop = materials_plan._leaf_side(local, generation[0] if generation else None)
    # Captured boards come straight from the account. They need no purchase-plan cache.
    stage_leaf = replace(ondemand.with_play(leaf, play), use_plan_cache=False)
    return tower_mode.score_setup(task, local=(stage_leaf, by_id, tree, budget, stop))


type Evaluation = tuple[tower_mode.StageRun, str, dict, str]


def _batch(
    opts: Mapping,
    book: Book,
    engine: ondemand.Engine,
    evaluations: list[Evaluation],
    cap: int,
    cancel: threading.Event,
    on_row: Callable[[int, tower_mode.StageRun, float], None],
) -> None:
    tasks = []
    for i, (run, key, row, objective) in enumerate(evaluations):
        stage = run.stage
        ask = tower_mode.Ask(
            stage,
            run.targets,
            cap,
            opts["min_chance"],
            unable=False,
            compiled=song_distribution.MERGE_KERNEL is not None,
        )
        play = (*opts["play"], stage.formation) if stage.formation else opts["play"]
        tasks.append(
            (
                play,
                (
                    i,
                    row["leader"],
                    tuple(row["members"]),
                    engine.index[key],
                    row.get("refined", False),
                    None,
                    ("expected", "max")
                    if objective == "expected" and cap == tower_mode.COARSE
                    else (objective,),
                    ask,
                ),
            )
        )
    for done, (i, figures, why) in enumerate(
        tower_mode.dispatch_laws(engine.pool, tasks, cancel, task=score_team, fine=cap == tower_mode.FINE), 1
    ):
        run, key, row, requested = evaluations[i]
        if cancel.is_set():
            raise ondemand.Cancelled()
        if figures is None:
            warn_team(run.stage, f"{key} {row['leader']} ({requested}): {why}")
            if cap == tower_mode.FINE:
                song, difficulty = key.split("/")
                at = tower_mode.row_key(
                    {
                        **row,
                        "song": song,
                        "difficulty": difficulty,
                        "objective": requested,
                        "assumptions": {"boards": opts["assumptions"].boards},
                    }
                )
                run.rows.pop(at, None)
                run.work.pop(at, None)
            on_row(done, run, 0)
            continue
        chance = 0.0
        for objective, got in figures.items():
            if got["reach"] is None:
                book.rejected(
                    run.stage.number,
                    key,
                    _roster(row),
                    tower_mode.unit_total(got["unit"], got["permil"]),
                )
                continue
            at = run.add(row, engine.charts[engine.index[key]], objective, got, opts["assumptions"], cap=cap)
            if cap == tower_mode.FINE or got["exact"]:
                run.work.pop(at, None)
            else:
                run.work[at] = (key, row, None, (objective,))
            chance = max(chance, got["reach"][run.stage.clear_score])
        on_row(done, run, chance)
    if cancel.is_set():
        raise ondemand.Cancelled()


def _score(
    book: Book,
    opts: Mapping,
    engine: ondemand.Engine,
    emit: Emit,
    cancel: threading.Event,
    first_route: Callable[[], None] | None = None,
    shortlist: bool = False,
    stages: Sequence[live_tower.Stage] | None = None,
) -> None:
    seeds = _seeds(engine, opts["stages"], opts["filters"])
    if not seeds:
        raise ValueError("No owned team satisfies the leader and member filters.")
    shared = {
        **seeds,
        **{k: r for group in book.specialists.values() for k, r in group.items()},
        **book.teams,
    }
    members, _ = ondemand.candidates(engine.reps, opts["filters"])
    members.sort(key=lambda c: (-c.stats.total(), c.id))
    pending: list[tuple[int, Evaluation]] = []
    awaiting = set()
    for stage in opts["stages"] if stages is None else stages:
        run = book.runs.setdefault(
            stage.number, tower_mode.StageRun(opts["tower"], stage, opts["min_chance"])
        )

        def strength(key, stage=stage):
            _, members = key
            bonus = stage.team_permil("chr-" + m.split("-")[1] for m in members)
            return (1000 + bonus) * sum(engine.by_id[m].stats.total() for m in members)

        # Always try the common account lineup, plus stage specialists and winners from searches.
        chosen = dict.fromkeys(
            [
                *sorted(shared, key=strength, reverse=True)[:SEED_SHORTLIST],
                next(iter(seeds)),
                *sorted(book.teams, key=strength, reverse=True)[:REFINED_TEAMS],
            ]
        )
        # A lineup found on one stage can keep its best cards while changing just enough
        # members to qualify on the next stage. Pins and the chosen leader carry across.
        base = max(book.teams.values(), key=lambda r: r.get("best", 0), default=next(iter(seeds.values())))
        if book.core is None:
            book.core = _roster(base)
        chosen[_roster(base)] = None
        chosen.update(dict.fromkeys(book.specialists.get(stage.number, {})))
        variants = _bonus_variants(engine, base, stage, members, opts["filters"])
        shared.update(variants)
        chosen.update(dict.fromkeys(variants))
        if not any(
            r["tower"]["can_start"]
            and r["tower"]["chance"] > 0
            and r["tower"]["chance"] >= opts["min_chance"]
            for r in run.rows.values()
        ):
            awaiting.add(stage.number)
        first_index = len(pending)
        for chart_key in (
            key
            for keys in opts["stage_charts"][stage.number].values()
            for key in (keys if shortlist else keys[:1])
        ):
            # Cheap chart scores can pick an easier difficulty with a more reliable run.
            at = engine.index[chart_key]
            chart = engine.charts[at]
            for key in chosen:
                row = shared[key]
                if run.has(chart, row) or (chart_key, key) in book.units.get(stage.number, {}):
                    continue
                pending.append((len(pending) - first_index, (run, chart_key, row, "expected")))

    def progress(done: int, run: tower_mode.StageRun, chance: float) -> None:
        if first_route and run.stage.number in awaiting and chance > 0 and chance >= opts["min_chance"]:
            awaiting.remove(run.stage.number)
            if not awaiting:
                first_route()
        emit(
            {
                "type": "progress",
                "stage": "teams",
                "done": done,
                "total": len(ordered),
                "tower": {"stage": run.stage.number, "best": run.chance},
            }
        )

    # Give every stage a first attempt before evaluating any stage's second candidate.
    ordered = [item for _, item in sorted(pending, key=lambda pair: pair[0])]
    if shortlist and ordered:
        entries = [(run.stage, chart, _roster(row)) for run, chart, row, _ in ordered]
        keep = tower_route_pool.shortlist(engine, opts["play"], entries, cancel, book.ratings)
        if book.core is not None:
            near: dict[tuple[live_tower.Stage, int], tower_route_pool.Play] = {}
            for entry in entries:
                stage, _, roster = entry
                mean, ceiling = book.ratings[entry]
                distance = card_distance(book.core, roster)
                if ceiling >= stage.clear_score and distance <= 2:
                    k = (stage, distance)
                    if k not in near or mean > book.ratings[near[k]][0]:
                        near[k] = entry
            keep.update(near.values())
        ordered = [item for item, k in zip(ordered, entries, strict=True) if k in keep]
    _batch(opts, book, engine, ordered, tower_mode.COARSE, cancel, progress)


def _option(stage: live_tower.Stage, row: Mapping) -> Option:
    t = row["tower"]
    tails = {stage.clear_score: t["chance"], **{a["clear_score"]: a["chance"] for a in t["ahead"]}}
    setup = _roster(row)
    return Option(
        row["song"], row["difficulty"], setup, ScoreTails(tuple(sorted(tails.items()))), t["can_start"]
    )


def _reason(
    stage: live_tower.Stage, rows: Sequence[Mapping], min_chance: float, seen_unit: int | None = None
) -> str:
    if not rows and seen_unit is None:
        return f"Stage {stage.number}: no tested team has a score on its charts."
    eligible = [r for r in rows if r["tower"]["can_start"]]
    if not eligible:
        best = max([r["tower"]["unit"]["total"] for r in rows] + [seen_unit or 0])
        return f"Stage {stage.number}: the best Unit Score tested on your starting boards is {best:,}, short of {stage.unit_b:,} by {stage.unit_b - best:,}."
    top = max(r["tower"]["score"]["max"] for r in eligible)
    if top < stage.clear_score:
        return f"Stage {stage.number}: the highest possible score among eligible teams tested is {int(top):,}. The target is {stage.clear_score:,}."
    chance = max(r["tower"]["chance"] for r in eligible)
    return f"Stage {stage.number}: eligible teams tested reach {stage.clear_score:,} with at most {chance:.2%} chance. The requested minimum is {min_chance:.2%}."


def _apply(previous: Hashable | None, option: Option) -> tuple[Hashable, Cost]:
    return option.setup, Cost(
        team_changes=int(previous is not None and previous != option.setup),
        card_changes=card_distance(previous, option.setup),
    )


def show_route(route, state, row_for, same_boards) -> dict:
    steps: list[dict] = []
    for node, landing in route.policy.likely_steps() if route.policy else ():
        row = row_for(node, state)
        same_team = bool(steps) and node.cost.team_changes == 0 and same_boards(state, node.installed)
        reorder = same_team and row["members"] != steps[-1]["row"]["members"]
        steps.append(
            {
                "stage": node.stage.number,
                "clears": [node.stage.number, *landing.skipped],
                "chance": node.first_try,
                "same_setup": same_team and not reorder,
                "reorder": reorder,
                "change": {},
                "cost": asdict(node.cost),
                "row": row,
            }
        )
        state = landing.state
    return {
        "reaches": steps[-1]["clears"][-1] if steps else None,
        "names": route.names,
        "steps": steps,
        "cost": asdict(route.likely_cost()),
        "expected_plays": route.metrics.expected_plays,
        "min_chance": route.metrics.min_first_try,
        "finish_by": route.metrics.finish_by,
    }


def _answer(
    opts: Mapping,
    book: Book,
    cancel: threading.Event,
    known: list[Policy] | None = None,
    *,
    pending: set[tuple[int, tuple]] | None = None,
    fine_only: bool = False,
    verify_stage: int | None = None,
    first_policy_only: bool = False,
) -> tuple[dict, dict[int, str]]:
    rows: dict[tuple[int, Option], dict] = {}
    options = {}
    blocked = {}
    witnesses: dict[int, dict] = {}
    for stage in opts["stages"]:
        run = book.runs.get(stage.number)
        candidates = (
            sorted(
                (r for k, r in run.rows.items() if not fine_only or k not in run.work),
                key=lambda r: tower_mode.order_key(r, "chance", opts["min_chance"]),
            )
            if run
            else []
        )
        # Identical installed team and score tails produce identical transitions whatever the song.
        unique: dict[tuple, Option] = {}
        for row in candidates:
            t = row["tower"]
            if not t["can_start"] or not t["chance"] or t["chance"] < opts["min_chance"]:
                continue
            option = _option(stage, row)
            unique.setdefault((option.setup, option.scores), option)
            rows.setdefault((stage.number, option), row)
        if pending is not None and run and run.work and (not unique or stage.number == verify_stage):
            eligible = [r for r in candidates if r["tower"]["can_start"]]
            if eligible and (
                unique or max(r["tower"]["score"]["max"] for r in eligible) >= stage.clear_score
            ):
                witnesses[stage.number] = max(
                    eligible, key=lambda r: (r["tower"]["chance"], r["tower"]["score"]["max"])
                )
        if opts["skips"] == "none":
            # With a single landing the most reliable chart of the same installed lineup
            # dominates every less reliable chart. Keep the actual highest probability.
            best: dict[Hashable, Option] = {}
            for opt in unique.values():
                old = best.get(opt.setup)
                if (
                    old is None
                    or rows[stage.number, opt]["tower"]["chance"] > rows[stage.number, old]["tower"]["chance"]
                ):
                    best[opt.setup] = opt
            options[stage.number] = tuple(best.values())
        else:
            options[stage.number] = tuple(unique.values())
        if not unique:
            blocked[stage.number] = (
                _reason(
                    stage,
                    candidates,
                    opts["min_chance"],
                    max(book.units.get(stage.number, {}).values(), default=None),
                )
                if opts["stage_charts"][stage.number]
                else f"Stage {stage.number}: no chart is available within your level limit."
            )
    span = len(opts["stages"])
    # Even a lineup only used once may keep more cards from the previous team.
    uses = Counter(setup for group in options.values() for setup in {opt.setup for opt in group})
    limited = False
    for number, group in options.items():
        # Bound the subsequent policy products on stages with many distinct skip laws.
        # Retain shared lineups among the strongest alternatives to the most reliable ones.
        selected = list(group)
        if len(selected) > ROUTE_OPTIONS:
            selected = list(
                dict.fromkeys(
                    [
                        *selected[: ROUTE_OPTIONS // 2],
                        *sorted(selected, key=lambda o: card_distance(book.core, o.setup))[:2],
                        *(o for o in selected if uses[o.setup] > 1),
                        *selected,
                    ]
                )
            )[:ROUTE_OPTIONS]
            limited = True
        options[number] = tuple(selected)
    planner = RoutePlanner(
        opts["tower"],
        opts["to"],
        lambda s, _: options[s.number],
        _apply,
        plays=max(1, span * 3),
        min_chance=opts["min_chance"],
        beam=ROUTE_BEAM,
        skip_rule=live_tower.skips_by_target if opts["skips"] == "by_target" else live_tower.no_skips,
    )
    result = planner.plan(opts["cleared"], None, cancelled=cancel.is_set, known_policies=known or ())
    if cancel.is_set():
        raise ondemand.Cancelled()
    if known is not None:
        known[:] = [r.policy for r in result.routes if r.policy is not None]
    if pending is not None:
        # Metrics combine every possible landing, including branches outside the displayed path.
        visit = [r.policy for r in result.routes if r.policy is not None]
        if first_policy_only:
            visit = visit[:1]
        seen: set[Policy] = set()
        needed_rows = list(witnesses.items()) if not result.routes else []
        while visit:
            node = visit.pop()
            if node in seen:
                continue
            seen.add(node)
            n = node.stage.number
            if book.runs[n].work:
                needed_rows.append((n, rows[n, node.option]))
            visit.extend(o.following for o in node.outcomes if o.following is not None)
        for n, row in needed_rows:
            k = tower_mode.row_key(row)
            if k in book.runs[n].work:
                pending.add((n, k))
    routes = [
        show_route(r, None, lambda n, _: rows[n.stage.number, n.option], lambda *_: True)
        for r in result.routes
    ]
    for route in routes:
        if not route["steps"]:
            route["reaches"] = opts["cleared"]
    notes = [
        "A retry keeps your team. We assume each play rolls its skills independently.",
        "Your boards and Connect cards stay as they are. Changing the slot order is free.",
        "The first lineup is free.",
    ]
    if note := tower_mode.card_cost_note(opts["assumptions"]):
        notes.extend(("Your chosen card upgrades apply from the first stage.", note))
    if opts["skips"] == "by_target":
        notes.append(
            "Skips assume that reaching the next stage’s score clears it. The game’s rule is unconfirmed."
        )
    if opts["rewards"]:
        notes.append("You keep the rewards. This route makes no purchases.")
    if any(not row["tower"]["exact"] for row in rows.values()):
        notes.append("Some teams’ chances use grouped score outcomes.")
    payload = {
        **shown(opts),
        "complete": result.complete
        and not limited
        and all(not book.runs[s.number].work for s in opts["stages"] if s.number in book.runs),
        "routes": routes,
        "assumptions": notes,
    }
    if not routes:
        payload["reason"] = next(
            iter(blocked.values()), "No tested team can continue from every possible landing."
        )
        payload["blockers"] = [
            {"stage": n, "reason": why, "stage_search_finished": n in book.searched}
            for n, why in blocked.items()
        ]
    return payload, blocked


def _focus(opts: Mapping, book: Book, payload: Mapping, blocked: Mapping) -> live_tower.Stage | None:
    """Search a missing continuation first, otherwise the least reliable or changed setup."""
    if not payload["routes"]:
        if opts["skips"] == "none":
            missing = [s for s in opts["stages"] if s.number in blocked]
            if any(not opts["stage_charts"][s.number] for s in missing):
                return None

            def closest_chance(stage):
                run = book.runs.get(stage.number)
                return max((r["tower"]["chance"] for r in run.rows.values()), default=0.0) if run else 0.0

            # Search the largest remaining gap first. A team found on another stage can
            # still repair one whose own search has already finished.
            return min(
                (s for s in missing if s.number not in book.searched), key=closest_chance, default=None
            )
        # A failed mandatory stage blocks every policy. A skippable stage may be rescued
        # by a stronger score on its predecessor.
        for stage in opts["stages"]:
            if stage.number not in blocked:
                continue
            if stage.number not in book.searched and opts["stage_charts"][stage.number]:
                return stage
            if stage.must_play or stage == opts["stages"][0]:
                return None
        if opts["skips"] == "by_target":
            for stage in opts["stages"]:
                if (
                    opts["stage_charts"][stage.number]
                    and stage.number not in book.searched
                    and any(
                        s.number in blocked and not s.must_play
                        for s in tower_mode.stages_ahead(opts["tower"], stage)
                    )
                ):
                    return stage
        return None
    steps = payload["routes"][0]["steps"]
    trouble = sorted(
        (
            s
            for s in steps
            if s["stage"] not in book.searched and (s["chance"] < 1 or s["cost"]["team_changes"])
        ),
        key=lambda s: (s["chance"], -s["cost"]["team_changes"], s["stage"]),
    )
    return opts["tower"].stage(trouble[0]["stage"]) if trouble else None


def _strengthen(
    opts: Mapping,
    book: Book,
    engine: ondemand.Engine,
    emit: Emit,
    cancel: threading.Event,
) -> None:
    """Look for a steadier team on the stages that may still fail, from the best of every stage."""
    weak = [
        s
        for s in opts["stages"]
        if s.number not in book.steadied
        and opts["stage_charts"][s.number]
        and book.runs[s.number].chance < STEADY
    ]
    teams = []
    for stage in opts["stages"]:
        rows = sorted(
            (r for r in book.runs[stage.number].rows.values() if r["tower"]["can_start"]),
            key=lambda r: (r["tower"]["chance"], r["tower"]["score"]["expected"]),
            reverse=True,
        )
        teams += list(dict.fromkeys(map(_roster, rows)))[:2]
    if not weak or not teams:
        return
    found = tower_route_pool.strengthen(
        engine, opts["play"], weak, opts["stage_charts"], teams, opts["filters"], cancel
    )
    for n, rosters in found.items():
        book.specialists.setdefault(n, {}).update(
            {k: _lineup(engine.by_id[k[0]], [engine.by_id[m] for m in k[1]]) for k in sorted(rosters)}
        )
    book.steadied.update(s.number for s in weak)
    _score(book, opts, engine, emit, cancel, shortlist=True, stages=weak)


def _free_prefix(opts, book, gaps, verify, cancel):
    """Verify a single free policy up to the first gap while the board search is pending."""
    first = min(gaps)
    stages = [s for s in opts["stages"] if s.number < first]
    if not stages:
        return None
    prefix = {**opts, "stages": stages, "to": stages[-1].number}
    pending: set[tuple[int, tuple]] = set()
    trial, _ = _answer(prefix, book, cancel, pending=pending, first_policy_only=True)
    if not trial["routes"]:
        return None
    if pending:
        verify(pending)
    confirmed, _ = _answer(prefix, book, cancel, fine_only=True)
    return {**confirmed["routes"][0], "names": ("No spending",)} if confirmed["routes"] else None


class _GapFilled(Exception):
    """The stage has given the route the continuation it needed."""


def _refine(
    opts: Mapping,
    book: Book,
    stage: live_tower.Stage,
    engine_for: EngineFor,
    emit: Emit,
    cancel: threading.Event,
    update: Callable[[], None],
    missing: bool,
) -> None:
    charts = opts["stage_charts"][stage.number]
    play = (*opts["play"], stage.formation) if stage.formation else opts["play"]
    eng = engine_for({**opts, "charts": charts, "play": play})
    try:
        run = tower_mode.StageRun(opts["tower"], stage, opts["min_chance"])
        stored = book.runs[stage.number]
        before = 0

        def merge_rows() -> None:
            for key, row in run.rows.items():
                t = row["tower"]
                if not t["can_start"]:
                    book.rejected(
                        stage.number,
                        row["song"] + "/" + row["difficulty"],
                        _roster(row),
                        t["unit"]["total"],
                    )
                    continue
                if key in stored.rows and key not in stored.work:
                    continue
                stored.rows[key] = row
                if key in run.work:
                    stored.work[key] = run.work[key]
                else:
                    stored.work.pop(key, None)

        def progress(event: dict) -> None:
            nonlocal before
            if event.get("type") == "progress":
                emit(
                    {
                        **event,
                        "stage": "refine",
                        "tower": {"stage": stage.number, "best": max(run.chance, stored.chance)},
                    }
                )
            elif event.get("type") == "partial" and len(run.rows) != before:
                before = len(run.rows)
                merge_rows()
                winners = event["payload"]["ranking"][:REFINED_TEAMS]
                book.teams.update((_roster(row), row) for row in winners)
                update()
                if missing and any(
                    r["tower"]["can_start"]
                    and r["tower"]["chance"] > 0
                    and r["tower"]["chance"] >= opts["min_chance"]
                    for k, r in stored.rows.items()
                    if k not in stored.work
                ):
                    raise _GapFilled

        tower_mode.run_stage(
            run, charts, opts["filters"], opts["assumptions"], engine=eng, emit=progress, cancel=cancel
        )
        discard_unscored(run)
        for key in run.stuck:
            if key in stored.work:
                stored.rows.pop(key, None)
                stored.work.pop(key, None)
        merge_rows()
        book.searched.add(stage.number)
    except _GapFilled:
        pass
    finally:
        eng.release()


def search(
    opts: Mapping, emit: Emit, cancel: threading.Event, *, engine_for: EngineFor = api._engine
) -> dict:
    """Find routes on a shared pool before committing to a full stage search."""
    paid = opts if opts["assumptions"].boards == "plan" else None
    if paid:
        opts = {**paid, "assumptions": api.as_they_are(paid["assumptions"])}
    key = ondemand.account_key(api.ENGINE_DIFFICULTY)
    book = (
        _book(
            key,
            opts["tower"],
            opts["filters"].key(),
            opts["play"],
            opts["max_level"],
            opts["min_chance"],
            opts["assumptions"].key(),
        )
        if key
        else Book()
    )
    while not book.lock.acquire(timeout=0.25):
        if cancel.is_set():
            raise ondemand.Cancelled()
    engine: ondemand.Engine | None = None
    try:
        if cancel.is_set():
            raise ondemand.Cancelled()
        if not opts["stages"]:
            return _answer(opts, book, cancel)[0]
        if key:
            with _WINNER_LOCK:
                prior = _winners(
                    key, opts["tower"], opts["filters"].key(), opts["play"], opts["assumptions"].key()
                )
                for stage in opts["stages"]:
                    book.teams.update(prior.get(stage.number, {}))
        # A cache hit can give the page a route before even leasing the chart workers.
        payload: dict = {}
        blocked: dict[int, str] = {}
        known: list[Policy] = []
        free_prefix = None

        def verify(pending: set[tuple[int, tuple]]) -> None:
            assert engine is not None
            evaluations = []
            for n, key in pending:
                run = book.runs[n]
                chart, row, _, (objective,) = run.work[key]
                evaluations.append((run, chart, row, objective))
            _batch(opts, book, engine, evaluations, tower_mode.FINE, cancel, lambda *_: None)

        def publish(verify_stage: int | None = None) -> None:
            nonlocal payload, blocked
            updated = None
            if engine is not None:
                if not payload.get("routes"):
                    first: set[tuple[int, tuple]] = set()
                    preview, _ = _answer(opts, book, cancel, pending=first, first_policy_only=True)
                    if preview["routes"] and first:
                        verify(first)
                        confirmed, _ = _answer(opts, book, cancel, known, fine_only=True)
                        if confirmed["routes"]:
                            payload = confirmed
                            emit({"type": "partial", "payload": payload})
                while any(book.runs[s.number].work for s in opts["stages"] if s.number in book.runs):
                    pending: set[tuple[int, tuple]] = set()
                    trial = list(known)
                    preview, gaps = _answer(
                        opts, book, cancel, trial, pending=pending, verify_stage=verify_stage
                    )
                    if not pending:
                        known[:] = trial
                        if not preview["routes"]:
                            # Unit Score and maximum score are exact even when the law is binned.
                            # Only displayed probability blockers require the fine distribution.
                            updated, blocked = preview, gaps
                        break
                    verify(pending)
            if updated is None:
                updated, blocked = _answer(opts, book, cancel, known, fine_only=True)
            if engine is None and not updated["routes"]:
                return
            if updated != payload:
                payload = updated
                emitted = (
                    {**payload, "routes": [free_prefix]} if free_prefix and not payload["routes"] else payload
                )
                emit({"type": "partial", "payload": emitted})

        if all(s.number in book.runs for s in opts["stages"]):
            publish()
        if cancel.is_set():
            raise ondemand.Cancelled()
        charts = {k: v for group in opts["stage_charts"].values() for k, v in group.items()}
        if not charts:
            return _answer(opts, book, cancel)[0]
        first = opts["stages"][0]
        play = (*opts["play"], first.formation) if first.formation else opts["play"]
        engine = engine_for({**opts, "charts": charts, "play": play})
        emit({"type": "stage", "stage": "teams", "state": "active"})
        first_charts = opts["stage_charts"][first.number]
        if not book.teams and first_charts:
            chart = next(iter(first_charts.values()))[0]
            found = engine.search(
                chart,
                opts["filters"],
                assumptions=opts["assumptions"],
                cancel=cancel,
                emit=lambda e: (
                    emit({**e, "stage": "teams", "tower": {"stage": first.number, "best": 0.0}})
                    if e.get("type") == "progress"
                    else None
                ),
                objective="expected",
                effort=FIRST_LOOK,
                top=tower_mode.LOOK_ROWS,
                # its rows choose the teams every stage starts from: the search's own, as it is alone
                extras=False,
            )
            book.teams.update((_roster(r), r) for r in found["ranking"][:REFINED_TEAMS])
        _score(book, opts, engine, emit, cancel, first_route=publish, shortlist=True)
        preview, gaps_by_stage = _answer(opts, book, cancel)
        if paid and opts["skips"] == "none" and gaps_by_stage:
            free_prefix = _free_prefix(opts, book, gaps_by_stage, verify, cancel)
            if free_prefix:
                # The first blocker is provisional until the specialists have searched it.
                number = min(gaps_by_stage)
                why = f"Stage {number}: still looking for a team that meets your minimum."
                emit(
                    {
                        "type": "partial",
                        "payload": {
                            **preview,
                            "complete": False,
                            "routes": [free_prefix],
                            "reason": why,
                            "blockers": [{"stage": number, "stage_search_finished": False, "reason": why}],
                        },
                    }
                )
        gaps = [s for s in opts["stages"] if s.number in gaps_by_stage and s.number not in book.specialists]
        if not preview["routes"] and gaps:
            starters = book.teams or _seeds(engine, opts["stages"], opts["filters"])
            anchors = sorted(starters, key=lambda k: -starters[k].get("best", 0))[:2]
            picks = tower_route_pool.specialists(
                engine, gaps, opts["stage_charts"], opts["filters"], opts["play"], anchors, cancel
            )
            for n, rosters in picks.items():
                book.specialists[n] = {
                    k: _lineup(engine.by_id[k[0]], [engine.by_id[m] for m in k[1]]) for k in sorted(rosters)
                }
            _score(book, opts, engine, emit, cancel, first_route=publish, shortlist=True, stages=gaps)
            preview, gaps_by_stage = _answer(opts, book, cancel)
            gaps = [s for s in gaps if s.number in gaps_by_stage]
            close: list[tower_route_pool.Play] = []
            for stage in gaps:
                rows = sorted(
                    book.runs[stage.number].rows.values(),
                    key=lambda r: (r["tower"]["chance"], r["tower"]["score"]["expected"]),
                    reverse=True,
                )
                by_team: dict[Roster, str] = {}
                for row in rows:
                    by_team.setdefault(_roster(row), f"{row['song']}/{row['difficulty']}")
                close.extend((stage, chart, team) for team, chart in list(by_team.items())[:2])
            if not preview["routes"] and close:
                moves = tower_route_pool.neighbours(engine, opts["play"], close, opts["filters"], cancel)
                book.steadied.update(s.number for s in gaps)
                for n, rosters in moves.items():
                    book.specialists[n].update(
                        {
                            k: _lineup(engine.by_id[k[0]], [engine.by_id[m] for m in k[1]])
                            for k in sorted(rosters)
                        }
                    )
                _score(book, opts, engine, emit, cancel, first_route=publish, shortlist=True, stages=gaps)
        publish()
        _strengthen(opts, book, engine, emit, cancel)
        publish()
        if paid:
            import tower_paid  # noqa: PLC0415

            if (
                opts["skips"] == "none"
                and blocked
                and (
                    free_prefix is None
                    or any(free_prefix["reaches"] < s.number < min(blocked) for s in opts["stages"])
                )
            ):
                free_prefix = _free_prefix(opts, book, blocked, verify, cancel) or free_prefix
                if free_prefix:
                    emit({"type": "partial", "payload": {**payload, "routes": [free_prefix]}})
            emit({"type": "stage", "stage": "teams", "state": "done"})
            emit({"type": "stage", "stage": "refine", "state": "active"})

            return tower_paid.search(
                paid, book, payload, known, verify, engine_for, emit, cancel, common_engine=engine
            )
        _score(book, opts, engine, emit, cancel, first_route=publish)
        publish()
        emit({"type": "stage", "stage": "teams", "state": "done"})
        emit({"type": "stage", "stage": "refine", "state": "active"})
        # Give a feasible portfolio one targeted refinement per run. A missing route
        # gets as many searches as necessary to establish or repair a blocking stage.
        while (stage := _focus(opts, book, payload, blocked)) is not None:
            already_viable = bool(payload["routes"])
            number = stage.number
            _refine(opts, book, stage, engine_for, emit, cancel, partial(publish, number), number in blocked)
            _score(book, opts, engine, emit, cancel)
            publish()
            if already_viable:
                break
        return payload
    finally:
        try:
            if engine is not None:
                engine.release()
        finally:
            book.lock.release()


def run_job(job: jobs.Job, opts: Mapping) -> None:
    import row_detail  # noqa: PLC0415
    import tower_options  # noqa: PLC0415
    import tower_paid  # noqa: PLC0415

    @lru_cache(maxsize=1)
    def captured():
        return tower_options.freeze(row_detail.boards_if_captured()), row_detail._account_holdings()[2]

    best: dict[int, float] = {}

    def send(event):
        tower = event.get("tower", {})
        if event.get("type") == "progress" and (number := tower.get("stage")) is not None:
            best[number] = max(best.get(number, 0), tower.get("best", 0))
            event = {**event, "tower": {**tower, "best": best[number]}}
        payload = event.get("payload")
        if payload and payload["routes"]:
            routes = payload["routes"]
            if any("left" not in r for r in routes):
                boards, gold = captured()
                routes = [r if "left" in r else tower_paid.free_detail(r, boards, gold) for r in routes]
            event = {**event, "payload": {**payload, "routes": tower_paid.distinct_routes(routes)}}
        job.events.put(event)

    emit = JobProgress(send)
    start = time.monotonic()
    try:
        emit(
            {
                "type": "plan",
                "opts": shown(opts),
                "stages": [
                    {"id": "teams", "label": "Score shared teams"},
                    {"id": "refine", "label": "Improve difficult stages"},
                ],
            }
        )
        with row_detail.one_reading():
            payload = search(opts, emit, job.cancel)
            emit(
                {"type": "result", "payload": payload, "elapsed_ms": round(1000 * (time.monotonic() - start))}
            )
    except ondemand.Cancelled:
        emit({"type": "cancelled"})
    except Exception as exc:  # noqa: BLE001 - all search failures terminate the event stream
        logging.getLogger(__name__).exception("Challenge Live route search failed")
        emit({"type": "error", "message": str(exc)})
    finally:
        job.done = True
        emit({"type": "end"})
