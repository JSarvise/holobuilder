"""Search a Challenge Live stage with shared song candidates and chart-specific board purchases."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import itertools
import json
import math
import queue
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import joint_search
import materials_plan
import ondemand
import tower_mode as tm
from hbweb import basis, boardplan, config

from hbuilder.domain import song_distribution
from hbuilder.domain.team import Team
from hbuilder.solver.parallel_refine import worker_pids

if TYPE_CHECKING:
    from ondemand import Assumptions

Roster = tuple[str, tuple[str, ...]]
# A team bought again with the walk's deal (`StageTeams.chain_fallback`) misses the target at most
# this many times as often as its chart's best: further down, the walk would have to remove more
# than a fifth of its misses to overtake the best, several times what it does on the charts measured.
CHAIN_MISS = 1.25
LAW_FIELDS = ("floor", "p10", "p50", "p90", "reach", "exact", "bin_width", "verified")
PLAN_SCREEN = 4096
NO_BOARD_PLAN = materials_plan.NO_BOARD_PLAN


def physical_order(key: str, leader: str, members: tuple[str, ...], got: Mapping) -> tuple:
    """Every input that can distinguish the played row within this stage's fixed assumptions."""
    boards = json.dumps([got["board_state"], got.get("bench_slots")], sort_keys=True)
    return (
        key,
        leader,
        members,
        tuple(got["order"]),
        got["unit"],
        got["permil"],
        got["expected"],
        got["max"],
        boards,
    )


class StageScores:
    """Request-local scores of ordered rosters on one planning engine's unchanged leaf."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.tables: dict[tuple, dict] = defaultdict(dict)
        self.hits = self.misses = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.pool, name)

    def batch_score(
        self,
        teams: Sequence[Team],
        chart_indices: Sequence[int] | None = None,
        refine_activation: str | bool | int | None = None,
        ceiling: bool = False,
        max_order: bool = False,
    ) -> list:
        table = self.tables[
            tuple(chart_indices) if chart_indices is not None else None, refine_activation, ceiling, max_order
        ]
        keys = [(team.leader.id, tuple(m.id for m in team.members)) for team in teams]
        missing = {key: team for key, team in zip(keys, teams, strict=True) if key not in table}
        self.misses += len(missing)
        self.hits += len(keys) - len(missing)
        if missing:
            values = self.pool.batch_score(
                list(missing.values()), chart_indices, refine_activation, ceiling, max_order
            )
            table.update(zip(missing, values, strict=True))
        return [table[key] for key in keys]


class _CurrentStop(threading.Event):
    def __init__(self, stage_cancel: threading.Event | None):
        super().__init__()
        self.stage_cancel = stage_cancel

    def is_set(self) -> bool:
        return super().is_set() or (self.stage_cancel is not None and self.stage_cancel.is_set())


def prefer_challengers(part: tm._Part, possible: Iterable[tuple]) -> bool:
    """Choose the witness frontier when it costs at most the ordinary ranking's first round."""
    run = part.run
    fresh = run.work.keys() - run.stuck - part.held_laws.keys()
    _, rows, others, _ = run.shown()
    head = {
        tm.row_key(row)
        for row in itertools.chain(rows, others, run.by_other_orders())
        if row.get("cost") is not None
    }
    return len(fresh.intersection(possible)) <= len(fresh.intersection(head))


@dataclasses.dataclass(frozen=True)
class NominationLimits:
    song_pool: int
    activation: int | None
    plain: int
    song_trials: int
    purchases: int


# Chance favours a broad song bank. Max compares purchases across the two objectives
# and reserves an additional purchase on each destination for that comparison.
BY_CHANCE = NominationLimits(song_pool=160, activation=32, plain=5, song_trials=12, purchases=2)
BY_MAX = NominationLimits(song_pool=100, activation=None, plain=3, song_trials=16, purchases=3)


def song_pool(part: tm._Part, key: str) -> tuple:
    eng, filters = part.engine, part.filters
    pool, usable = ondemand.candidates(eng.reps, filters)
    if not pool:
        raise KeyError("no cards in the pool")
    leaders = ondemand.matching_leaders(usable, filters)
    if not leaders:
        raise KeyError("no card in the pool matches the leader filter")
    ondemand.check_legal(pool, leaders, filters)
    positions = {c.id: i for i, c in enumerate(pool)}
    required = [positions[c] for c in filters.require]
    at = eng.index[key]
    singers = set(eng.charts[at].singers or ())
    plain = {}

    def score(pairs):
        teams = [Team(leaders[lid], tuple(pool[i] for i in members)) for lid, members in pairs]
        both = eng.pool.batch_score(teams, chart_indices=(at,), refine_activation="lens_both")
        plain.update((pair, values[0]) for pair, values in zip(pairs, both, strict=True))
        return [v for _plain, v in both]

    def allowed(leader, members):
        return all(pool[i].member != leaders[leader].member for i in members)

    with eng.lock:
        ranking = joint_search.search(
            pool,
            leaders,
            ondemand.memoised(score, {}, part.cancel),
            gate_of=eng.mf.gate_of,
            require=required,
            allowed=allowed if filters.no_leader_overlap else None,
            always=[i for i, c in enumerate(leaders) if "chr-" + c.id.split("-")[1] in singers],
            seed=20261016,
            tilt_of=ondemand.outfit_tilt(pool),
        )["ranking"]
    size = (BY_MAX if part.run.sort == "max" else BY_CHANCE).song_pool
    picks = [(lid, members) for _, lid, members in ranking[:size]]
    picks.extend(sorted(plain, key=lambda pair: (-plain[pair], pair))[:size])
    return leaders, pool, list(dict.fromkeys(picks))


def nominate(part: tm._Part, keys: list[str]) -> tuple[dict, dict, list[Roster]]:
    eng = part.engine
    limits = BY_MAX if part.run.sort == "max" else BY_CHANCE
    leaders, cards, pairs = song_pool(part, keys[0])
    if not pairs:
        raise KeyError("no legal team satisfies the filters")
    teams = [Team(leaders[li], tuple(cards[i] for i in members)) for li, members in pairs]
    ids = {pair: (t.leader.id, tuple(m.id for m in t.members)) for pair, t in zip(pairs, teams, strict=True)}
    indices = tuple(eng.index[key] for key in keys)
    max_scores = eng.pool.batch_both_per_chart(
        teams, [indices] * len(teams), [(indices[0],)] * len(teams), [False] * len(teams), max_order=True
    )
    plans: dict = {}
    promise = {}
    anchor = []
    for col, key in enumerate(keys):
        if part.cancel is not None and part.cancel.is_set():
            raise ondemand.Cancelled()
        both = eng.pool.batch_score(teams, chart_indices=(indices[col],), refine_activation="lens_both")
        plain, lens = [
            sorted(
                ((v[side], *pair) for pair, v in zip(pairs, both, strict=True)),
                key=lambda row: (-row[0], row[1], row[2]),
            )
            for side in (0, 1)
        ]
        # The independent search screens its two heads by joint activation choices before buying.
        screened, also = eng._screen_for_replan(
            lens[: limits.activation], leaders, cards, (indices[col],), also=plain[: limits.activation]
        )
        head = [ids[li, ms] for _, li, ms in screened[:4]]
        head.extend(ids[li, ms] for _, li, ms in also[: limits.plain])
        top = sorted(range(len(pairs)), key=lambda i: -max_scores[i][col][1])
        plans[key] = {
            "expected": list(dict.fromkeys(head)),
            "max": list(dict.fromkeys([*head[:3], *[ids[pairs[i]] for i in top[:3]]])),
        }
        promise[key] = screened[0][0]
        if col == 0:
            anchor = [ids[li, ms] for _, li, ms in screened[: limits.song_trials]]
    for i, roster in enumerate(anchor):
        picks = plans[keys[i % len(keys)]]["expected"]
        if roster not in picks:
            picks.append(roster)
    return plans, promise, list(ids.values())


def purchase(item: tuple, local: tuple | None = None) -> tuple:
    """One roster's purchase, Connect assignments and verified figures on its destination chart."""
    i, leader, members, key, at, opts, objective, ask, free, both, *rest = item
    generation = rest[0] if rest else None
    # the plan is made around the sockets its options pin, and its cards are dealt around them too
    pins = tuple(
        sorted((c, s, card) for c, held in (opts.get("sockets") or {}).items() for s, card in held.items())
    )
    if pins:
        ask = dataclasses.replace(ask, pins=pins)
    current = None
    free_error = None
    if free is not None:
        _, current, free_error = tm.score_setup(
            (
                i,
                leader,
                members,
                at,
                False,
                free,
                tm.OBJECTIVES,
                dataclasses.replace(ask, cap=tm.FINE, unable=False, gate_first=True),
                generation,
            ),
            local,
        )
    if objective == "current":
        return i, None, None, current, free_error
    why: str | None = NO_BOARD_PLAN

    def first(out) -> None:
        nonlocal why
        if out[1] is None and out[3] != materials_plan.UNFUNDED:
            why = out[3] or why

    funnel = materials_plan.Funnel(
        [(0, leader, members, materials_plan.chart_song(key), (at,), materials_plan.first_opts(opts), None)],
        opts=opts,
        shown=1,
        rank=lambda _idx, value: -value,
        on_plan=first,
    )
    pending = funnel.start()
    alternatives = {}
    while pending:
        task, args = pending.pop()
        result = task((*args, generation), local)
        if task is materials_plan.refine_and_score:
            _, name, value, board, limited = result
            if value is not None and not limited:
                # The native funnel keeps its initial board on a tie. Only improvements
                # need a second physical board in the request's cache.
                alternatives[name] = (value, board) if value > funnel.got[0][0] else (None, None)
        pending.extend(funnel.more(task, result) or ())
    plan = paid = None
    if funnel.got:
        refined = funnel.refined()
        held = refined[0][2] if refined else funnel.got[0][1]
        plan = held[1]
        if any(board is plan for _, board in alternatives.values()):
            # Refinement requests all alternatives for the same initial purchase. The
            # winning board suffices to replay the ranking of its completed alternatives.
            alternatives = {
                name: (value, board) if board is plan else (None, None)
                for name, (value, board) in alternatives.items()
            }
        objectives = (objective, "max" if objective == "expected" else "expected") if both else (objective,)
        _, paid, why = tm.score_setup(
            (i, leader, members, at, False, plan, objectives, ask, generation), local
        )
        # a better board of it that failed: the team keeps the figures of the one it has
        why = why or funnel.missed.get(0)
        # A destination search may also need the first, unrefined purchase to rank its head.
        plan = (*plan, (funnel.got[0], alternatives))
    return i, plan, paid, current, why or free_error


class StageTeams:
    def __init__(self, part: tm._Part, current: Assumptions, current_engine: Callable | None = None):
        self.part = copy.copy(part)
        self.run = part.run
        self.eng = copy.copy(part.engine)
        self.eng.pool = StageScores(part.engine.pool)
        self.part.engine = self.eng
        self.current = current
        self.current_engine = current_engine
        self.current_rows: queue.SimpleQueue = queue.SimpleQueue()
        self.free_charts: set[str] = set()
        self.stop_current = _CurrentStop(part.cancel)
        self.state = config.read_json(config.BOARD_STATE_PATH) or {}
        self.groups = boardplan.connect_groups(basis.load_precompute(), part.assumptions)
        self.bench: Mapping | None = materials_plan.bench_of(self.state)
        if current.bloom != "account":
            self.bench = ondemand.bench_at_bloom(current, self.eng.built["ctx"], self.state, self.bench)
        self.played: set[tuple] = set()
        self.free: set[tuple] = set()
        self.plans: dict = defaultdict(dict)
        self.laws: dict[tuple, dict] = {}
        self.purchases: dict[tuple, tuple] = {}
        self.pending: dict[str, list] = defaultdict(list)
        self.pending_tasks: list[tuple] = []
        self.collecting = False
        self.probability: dict[str, float] = {}
        self.can_start: set[tuple] = set()
        self.reported: set[tuple[str, bool, bool]] = set()
        self.failed: set[str] = set()
        self.unplanned: set[str] = set()
        self.ask = tm.Ask(
            self.run.stage,
            self.run.targets,
            tm.FINE,
            math.inf if self.run.sort == "max" else self.run.min_chance,
            True,
            song_distribution.MERGE_KERNEL is not None,
            near=False,
            projected=True,
            pins=tm.pins_of(part.assumptions),
        )

    def status(self, key: str) -> dict:
        return self.run.charts[key.split("/")[0]][key]

    def finish(self, key: str) -> None:
        status = self.status(key)
        status["searched"] = key not in self.failed and (key not in self.unplanned or status["planned"])
        status["status"] = "complete" if status["searched"] else "failed"

    def current_board(self, roster: Roster) -> tuple:
        leader, members = roster
        chars = {"chr-" + card.split("-")[1] for card in (leader, *members)}
        return {c: {**self.state.get(c, {}), "dealt": True} for c in chars}, self.bench, {}

    def current_candidates(self, banks: dict[str, list[Roster]]) -> None:
        nominations: dict[str, list[Roster]] = {}
        for song, rosters in banks.items():
            if self.part.cancel is not None and self.part.cancel.is_set():
                raise ondemand.Cancelled()
            keys = self.part.charts[song]
            teams = [Team(self.eng.by_id[lid], tuple(self.eng.by_id[m] for m in ms)) for lid, ms in rosters]
            at = self.eng.index[keys[0]]
            scores = self.eng.pool.batch_both(
                teams,
                [(at,)] * len(teams),
                [False] * len(teams),
                [self.current_board(r)[:2] for r in rosters],
            )
            expected = sorted(range(len(rosters)), key=lambda i: (-scores[i][0], i))
            peak = sorted(expected, key=lambda i: -scores[i][1])
            by_bonus: dict[int, int] = {}
            for i in expected:
                permil = self.eng.built["ctx"].cfg.formation_permil(teams[i].members)
                by_bonus.setdefault(permil, i)
            choices = list(dict.fromkeys(rosters[i] for i in [*expected[:12], *peak[:3], *by_bonus.values()]))
            nominations.update((key, choices) for key in keys)
        self.evaluate(nominations, "current")

    def search_current(self) -> tm.StageRun:
        run = self.run
        free = tm.StageRun(run.tower, run.stage, run.min_chance, run.sort, run.top, each_order=run.each_order)

        def verified(row, chart, played, got):
            self.current_rows.put((row, chart, played, got))

        assert self.current_engine is not None
        engine = self.current_engine()
        try:
            tm.run_stage(
                free,
                self.part.charts,
                self.part.filters,
                self.current,
                engine=engine,
                emit=lambda _event: None,
                cancel=self.stop_current,
                verified=verified,
            )
            return free
        finally:
            engine.release()

    def drain_current(self) -> None:
        while True:
            try:
                entry = self.current_rows.get_nowait()
            except queue.Empty:
                return
            if entry is not None:
                self.publish_current(entry)

    def publish_current(self, entry: tuple) -> None:
        row, chart, played, got = entry
        state = {**self.state, **got["board_state"]}
        self.run.add(row, chart, played, got, self.current, state=state)
        key = chart.music_id + "/" + chart.difficulty
        identity = (key, row["leader"], frozenset(row["members"]))
        if self.run.stage.can_start(tm.unit_total(got["unit"], got["permil"])):
            self.can_start.add(identity)
            self.run.blocked.discard(identity)
        if key not in self.free_charts:
            self.free_charts.add(key)
            self.part.partial()

    def evaluate(self, nominations: dict[str, list[Roster]], objective: str) -> None:
        tasks: list[tuple] = []
        for rank in range(max(map(len, nominations.values()), default=0)):
            for key, rosters in nominations.items():
                if rank >= len(rosters):
                    continue
                leader, members = roster = rosters[rank]
                if (
                    (key, roster, objective) in self.played
                    or objective == "current"
                    and (key, roster) in self.free
                ):
                    continue
                self.played.add((key, roster, objective))
                at = self.eng.index[key]
                opts = (
                    {}
                    if objective == "current"
                    else self.eng._judged_opts(self.part.assumptions, objective, (at,), own_chart=True)
                )
                free: tuple | None = None
                if self.current_engine is None and (key, roster) not in self.free:
                    self.free.add((key, roster))
                    free = self.current_board(roster)
                ask = (
                    self.ask
                    if not self.reported or objective == "current"
                    else dataclasses.replace(self.ask, cap=PLAN_SCREEN, enough=math.inf)
                )
                tasks.append((len(tasks), leader, members, key, at, opts, objective, ask, free, rank < 2))
        self.publish(self.verified_purchases(tasks))
        if not self.collecting:
            self.confirm()

    def confirm(self) -> None:
        """Publish the orders shortlisted across the purchases and re-purchases for one objective."""
        self.publish(self.confirm_pending())

    def publish(self, results: Iterable[tuple]) -> None:
        for task, plan, paid, current, why in results:
            self.drain_current()
            _, leader, members, key, at, _, objective, *_ = task
            chart = self.eng.charts[at]
            row = ondemand.plain_row(
                self.eng.by_id[leader], [self.eng.by_id[m] for m in members], 0, chart.singers or ()
            )
            if why:
                self.run.failed.append(f"{key} {leader}: {why}")
                # neither is mended by searching again: the chart is whole on the plans of its other teams
                if why == NO_BOARD_PLAN or why in materials_plan.CONTRADICTED:
                    self.unplanned.add(key)
                else:
                    self.failed.add(key)
            purchase_state = None
            identity = (key, leader, frozenset(members))
            stored = False
            for figures, assumptions in ((current, self.current), (paid, self.part.assumptions)):
                for played, got in (figures or {}).items():
                    if got["reach"] is None:
                        self.run.unable += 1
                        if got["max"] >= self.run.stage.clear_score and identity not in self.can_start:
                            self.run.blocked.add(identity)
                        continue
                    if not got.get("verified"):
                        self.run.failed.append(f"{key} {leader}: {materials_plan.LAW_DISAGREES}")
                        self.unplanned.add(key)
                        continue
                    cost = None
                    state = None
                    total = tm.unit_total(got["unit"], got["permil"])
                    if self.run.stage.can_start(total):
                        self.can_start.add(identity)
                        self.run.blocked.discard(identity)
                    elif got["max"] >= self.run.stage.clear_score and identity not in self.can_start:
                        self.run.blocked.add(identity)
                    if figures is paid:
                        self.laws[physical_order(key, leader, members, got)] = {f: got[f] for f in LAW_FIELDS}
                        self.run.note_unit(key, row, got)
                        status = self.status(key)
                        status["best_unit"] = max(status.get("best_unit", 0), total)
                        if purchase_state is None:
                            purchase_state = tm.plan_spending(
                                plan[2],
                                got,
                                self.eng.built["ctx"],
                                assumptions,
                                captured=self.state,
                                groups=self.groups,
                            )
                        cost, state = purchase_state
                        self.plans[key, objective][leader, members] = plan[:2]
                        self.status(key).update(planned=True, status="searching")
                        if self.run.stage.can_start(total):
                            self.probability[key] = max(
                                self.probability.get(key, 0), got["reach"][self.run.stage.clear_score]
                            )
                    else:
                        state = {**self.state, **got["board_state"]}
                    witnessed = {**row, "purchase_objective": objective} if figures is paid else row
                    self.run.add(witnessed, chart, played, got, assumptions, cost, tm.FINE, state)
                    stored = True
            progress = (key, self.status(key)["planned"], key in self.probability)
            if stored and progress not in self.reported:
                self.reported.add(progress)
                self.part.partial()
        if self.part.cancel is not None and self.part.cancel.is_set():
            raise ondemand.Cancelled()

    def verified_purchases(self, tasks: list[tuple]) -> Iterator[tuple]:
        """Publish exact orders immediately and judge nominated binned orders at full precision."""
        offset = len(self.pending_tasks)
        self.pending_tasks.extend(tasks)
        cancel = self.part.cancel
        if tasks and (tasks[0][7].cap == tm.FINE or any(t[8] is not None for t in tasks)):
            # Full laws: each batch is bought within the process's memory admission and
            # published in task order once its laws are returned.
            bought: Iterable[tuple] = itertools.chain.from_iterable(
                sorted(
                    tm.dispatch_laws(self.eng.pool, batch, cancel, task=purchase, fine=True),
                    key=lambda result: result[0],
                )
                for batch in itertools.batched(tasks, tm.fine_workers())
            )
        else:
            bought = materials_plan.dispatch(self.eng.pool, tasks, cancel, task=purchase)
        for i, plan, paid, current, why in bought:
            _, lid, members, key, _at, _opts, objective, ask, *_ = tasks[i]
            if plan is not None and len(plan) == 4:
                (value, first), alternatives = plan[3]
                song = materials_plan.chart_song(key)
                if first[2] is False:
                    token = (lid, members, song)
                    for opts, saved in (
                        (materials_plan.first_opts(_opts), (value, first, {})),
                        (_opts, (value, first, alternatives)),
                    ):
                        self.purchases[(*token, json.dumps(opts, sort_keys=True, default=str))] = saved
                    # The engine only carries its most recent held plans into a new search.
                    while len(self.purchases) > materials_plan._PLANS_HELD:
                        self.purchases.pop(next(iter(self.purchases)))
                plan = plan[:3]
            if not paid or ask.cap == tm.FINE:
                yield tasks[i], plan, paid, current, why
                continue
            ready = {}
            self.plans[key, objective][lid, members] = plan[:2]
            for played, got in paid.items():
                total = tm.unit_total(got["unit"], got["permil"])
                self.run.note_unit(key, {"leader": lid}, got)
                self.status(key)["best_unit"] = max(total, self.status(key).get("best_unit", 0))
                identity = (key, lid, frozenset(members))
                if self.run.stage.can_start(total):
                    self.can_start.add(identity)
                    self.run.blocked.discard(identity)
                elif got["max"] >= self.run.stage.clear_score and identity not in self.can_start:
                    self.run.blocked.add(identity)
                law = self.laws.get(physical_order(key, lid, members, got))
                if got["exact"]:
                    ready[played] = got
                elif law is not None:
                    ready[played] = {**got, **law}
                else:
                    self.pending[key].append((offset + i, played, plan, got))
            yield tasks[i], plan, ready, current, why

    def confirm_pending(self) -> Iterator[tuple]:
        tasks, self.pending_tasks = self.pending_tasks, []
        pending, self.pending = self.pending, defaultdict(list)
        judges: list[tuple] = []
        work = {}
        matched: dict[tuple, list] = {}
        for key in dict.fromkeys(t[3] for t in tasks):
            candidates = pending.get(key)
            if not candidates:
                continue
            picks = self.confirm_orders(key, candidates)
            for i, played, plan, got in picks:
                if (i, played) in work:
                    continue
                work[i, played] = plan
                _, leader, members, _key, at, *_ = tasks[i]
                identity = physical_order(key, leader, members, got)
                if identity not in matched:
                    matched[identity] = []
                    judges.append((len(judges), leader, members, at, False, plan, (played,), self.ask))
                matched[identity].append((i, played, got))
        groups = list(matched.items())
        for batch in itertools.batched(judges, tm.fine_workers()):
            figures = sorted(
                tm.dispatch_laws(self.eng.pool, batch, self.part.cancel, task=tm.score_setup, fine=True),
                key=lambda result: result[0],
            )
            for j, paid, why in figures:
                fine = next(iter(paid.values())) if paid else None
                identity, matches = groups[j]
                if fine and physical_order(identity[0], identity[1], identity[2], fine) != identity:
                    why, fine = materials_plan.OTHER_ORDER, None
                for i, played, got in matches:
                    result = {played: {**got, **{f: fine[f] for f in LAW_FIELDS}}} if fine else None
                    yield tasks[i], work[i, played], result, None, why

    def confirm_orders(self, key: str, candidates: list[tuple]) -> list[tuple]:
        """Nominate eligible orders by chance, exact scores and cost within a chart."""
        eligible = [
            r for r in candidates if self.run.stage.can_start(tm.unit_total(r[3]["unit"], r[3]["permil"]))
        ]
        by_chance = sorted(eligible, key=lambda r: (-r[3]["reach"][self.run.stage.clear_score], r[0], r[1]))
        previous = [
            r
            for r in self.run.rows.values()
            if (r["song"] + "/" + r["difficulty"]) == key
            and r.get("cost") is not None
            and r["tower"]["can_start"]
        ]
        picks = (
            []
            if self.probability.get(key) == 1.0
            else [
                r
                for r in by_chance
                if r[3]["max"] >= self.run.stage.clear_score or key not in self.probability
            ][:3]
        )
        for metric in ("expected", "max"):
            if eligible:
                best = max(eligible, key=lambda r: (r[3][metric], -r[0]))
                if all(best[3][metric] > r["tower"]["score"][metric] for r in previous):
                    picks.append(best)
        if not eligible and not previous:
            picks.append(max(candidates, key=lambda r: (tm.unit_total(r[3]["unit"], r[3]["permil"]), -r[0])))
        if sufficient := [
            r for r in eligible if r[3]["reach"][self.run.stage.clear_score] >= self.run.min_chance
        ]:

            def spending(record):
                _, _, plan, got = record
                cost, _ = tm.plan_spending(
                    plan[2],
                    got,
                    self.eng.built["ctx"],
                    self.part.assumptions,
                    captured=self.state,
                    groups=self.groups,
                )
                return (
                    tm.cost_key({"cost": cost}),
                    -got["reach"][self.run.stage.clear_score],
                    record[0],
                    record[1],
                )

            picks.append(min(sufficient, key=spending))
        return picks

    def refine(self, keys: Sequence[str], objective: str) -> None:
        """Nominate other teams by a physical purchase already evaluated for this song."""
        extra: dict = {}
        for key in keys:
            if self.part.cancel is not None and self.part.cancel.is_set():
                raise ondemand.Cancelled()
            song = key.split("/")[0]
            options: dict[Roster, tuple] = {}
            for source in ("max", "expected") if objective == "max" else ("expected",):
                for sibling in self.part.charts[song]:
                    for roster, board in self.plans[sibling, source].items():
                        if (key, roster, objective) not in self.played:
                            options.setdefault(roster, board)
            if not options:
                continue
            teams = [Team(self.eng.by_id[lid], tuple(self.eng.by_id[m] for m in ms)) for lid, ms in options]
            pairs = self.eng.pool.batch_both(
                teams,
                [(self.eng.index[key],)] * len(teams),
                [False] * len(teams),
                list(options.values()),
                max_order=objective == "max",
            )
            ordered = sorted(
                zip(options, pairs, strict=True),
                key=lambda pair: (-pair[1][int(objective == "max")], pair[0]),
            )
            count = (BY_MAX if self.run.sort == "max" else BY_CHANCE).purchases
            picks = [roster for roster, _ in ordered[:count]]
            if objective == "expected" and len(picks) == count:
                # An Expected purchase can also be the best physical board for Max.
                peak = min(ordered, key=lambda pair: (-pair[1][1], pair[0]))[0]
                picks = list(dict.fromkeys([*picks[:-1], peak, *picks]))[:count]
            extra[key] = picks
        self.evaluate(extra, objective)

    def find_gate_teams(self, order: Sequence[str]) -> None:
        missing = [k for k in order if k not in self.probability]
        if missing:
            groups = {s: [k for k in keys if k in missing] for s, keys in self.part.charts.items()}
            groups = {s: keys for s, keys in groups.items() if keys}
            fallback = tm._Part(
                self.run,
                groups,
                self.part.filters,
                self.part.assumptions,
                self.eng,
                self.part.emit,
                self.part.cancel,
            )
            fallback.by_unit(nominate_only=True)
            self.evaluate(
                {
                    k: [(lid, ms) for s, lid, ms in self.run.unit_teams if s == k.split("/")[0]]
                    for k in missing
                },
                "expected",
            )

    def max_nominees(self, key: str, initial: list[Roster]) -> list[Roster]:
        rosters = {(lid, frozenset(members)): (lid, members) for lid, members in self.plans[key, "expected"]}
        paid = [
            r
            for r in self.run.rows.values()
            if (r["song"] + "/" + r["difficulty"]) == key
            and r["tower"]["can_start"]
            and r.get("cost") is not None
        ]
        if not paid:
            return initial
        lead = max(
            paid, key=lambda r: (r["tower"]["score"]["max"], r["tower"]["chance"], r["leader"], r["members"])
        )
        best = [lead]
        if self.run.sort != "max":
            best.append(max(paid, key=lambda r: (r["tower"]["chance"], r["best"], r["leader"], r["members"])))
        witnesses = [rosters[r["leader"], frozenset(r["members"])] for r in best]
        return list(dict.fromkeys([*witnesses, *initial]))

    def share_trials(self, primary: dict[str, list[Roster]]) -> dict[str, list[Roster]]:
        # Buy the head on every chart. Other nominees shared by siblings get one initial
        # purchase on their highest-ranked destination, then compete for a new purchase on the others.
        head = 2 if self.run.sort == "max" else 4
        chosen = {}
        for key, items in primary.items():
            limit = head
            if self.probability.get(key, 0) < self.run.min_chance:
                # Until the requested chance is witnessed, keep more of this chart's own orders.
                limit = 4 if self.run.sort == "max" else len(items)
            chosen[key] = items[:limit]
        for siblings in self.part.charts.values():
            keys = [key for key in siblings if key in primary]
            seen = {team for key in keys for team in chosen[key]}
            for rank in range(head, max((len(primary[key]) for key in keys), default=0)):
                for key in keys:
                    if rank < len(primary[key]):
                        team = primary[key][rank]
                        if team not in seen:
                            chosen[key].append(team)
                            seen.add(team)
        return chosen

    def search(self) -> None:
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tower-current")
        try:
            self.search_with_current(executor)
        finally:
            self.stop_current.set()
            executor.shutdown(wait=True, cancel_futures=True)
            self.drain_current()

    def chain_fallback(self) -> None:
        """With the stage sorted by chance: the bought teams that can start, close to their chart's
        best chance (`CHAIN_MISS`) where it is short of 1, bought again with their Connect deal kept
        as the walk leaves it (`connect_flow` off), a row of its own where its chance of the target
        is higher. The flow's deal scores more by the plan's objective, not by the chance of the
        target, and on a few charts the walk's deal reaches the target more often. Each purchase is
        played again in every slot order its rows were played in: the best chance that admitted it
        can be the other objective's order."""
        if self.run.sort != "chance":
            return
        held: dict[tuple, float] = {}
        played_in: dict[tuple, set[str]] = defaultdict(set)
        for row in self.run.rows.values():
            if row.get("cost") is None or not row["tower"]["can_start"] or row["tower"]["law"] == "coarse":
                continue
            identity = (
                row["song"] + "/" + row["difficulty"],
                row["leader"],
                tuple(row.get("assembly") or row["members"]),
                row.get("purchase_objective") or row["objective"],
            )
            held[identity] = max(held.get(identity, -1.0), row["tower"]["chance"])
            played_in[identity].add(row["objective"])
        best: dict[str, float] = {}
        for identity, chance in held.items():
            best[identity[0]] = max(best.get(identity[0], -1.0), chance)
        tasks: list[tuple] = []
        # every order is judged: the first one reaching the stage's chance does not end the purchase
        ask = dataclasses.replace(self.ask, enough=math.inf)
        for key, leader, members, objective in held:
            miss = 1.0 - best[key]
            if miss <= 0.0 or 1.0 - held[key, leader, members, objective] > CHAIN_MISS * miss:
                continue
            at = self.eng.index[key]
            opts = {
                **self.eng._judged_opts(self.part.assumptions, objective, (at,), own_chart=True),
                "connect_flow": False,
            }
            both = bool(played_in[key, leader, members, objective] - {objective})
            tasks.append((len(tasks), leader, members, key, at, opts, objective, ask, None, both))
        clear = self.run.stage.clear_score
        better = []
        for task, plan, paid, current, why in self.verified_purchases(tasks):
            _, leader, members, key, _at, _opts, objective, *_ = task
            bar = held[key, leader, members, objective]
            kept = {
                played: got
                for played, got in (paid or {}).items()
                if got["reach"] is not None
                and got.get("verified")
                and self.run.stage.can_start(tm.unit_total(got["unit"], got["permil"]))
                and got["reach"][clear] > bar
            }
            # the purchase it repeats stands: what fails here is a deal that could have been better
            lost = why if materials_plan.partial([why or materials_plan.NO_BOARD_PLAN]) else None
            if kept or lost:
                better.append((task, plan, kept, None, lost))
        self.publish(better)

    def buy_current_winners(self) -> None:
        """Buy the strongest verified current-board teams on the chart that nominated them."""
        groups: dict[str, list[dict]] = defaultdict(list)
        for row in self.run.rows.values():
            if row["tower"]["source"] == "current":
                groups[row["song"] + "/" + row["difficulty"]].append(row)
        picks: dict[str, dict[str, list[Roster]]] = {"expected": {}, "max": {}}
        bought = {(k, lid, frozenset(ms), objective) for k, (lid, ms), objective in self.played}
        for key, rows in groups.items():
            eligible = [r for r in rows if r["tower"]["can_start"]] or rows
            eligible.sort(key=lambda r: (r["leader"], r["assembly"]), reverse=True)
            for objective, best in zip(
                ("expected", "expected", "max"), tm.chart_winners(eligible), strict=True
            ):
                roster = (best["leader"], tuple(best["assembly"]))
                identity = (key, roster[0], frozenset(roster[1]), objective)
                if identity not in bought:
                    picks[objective].setdefault(key, []).append(roster)
                    bought.add(identity)
        for objective, charts in picks.items():
            self.evaluate(charts, objective)

    def chart_steps(self, steps, cancel):
        """Drive the chart search with already completed tasks from this stage's purchases."""
        try:
            funnel = next(steps)
            while True:
                self.run_purchase_funnel(funnel, cancel)
                funnel = steps.send(None)
        except StopIteration as finished:
            return finished.value

    def run_purchase_funnel(self, funnel, cancel):
        # Every task comes from this funnel. Feed cache hits back through the
        # same ranking and refinement decisions as a result from a worker.
        def missing(tasks):
            pending = list(tasks)
            fresh = []
            for task, item in pending:
                if cancel is not None and cancel.is_set():
                    raise ondemand.Cancelled()
                i, lid, members, song, _, opts, first, *rest = item
                saved = self.purchases.get(
                    (lid, tuple(members), song, json.dumps(opts, sort_keys=True, default=str))
                )
                if saved is not None:
                    value, held, alternatives = saved
                    same = first == held
                    if task is materials_plan.plan_and_score and (
                        same or first is None and held[0] == materials_plan._plan_stamp()
                    ):
                        pending.extend(funnel.more(task, (i, value, held[1][0], None, held)) or ())
                        continue
                    if task is materials_plan.refine_and_score and same and rest[0] in alternatives:
                        name = rest[0]
                        pending.extend(funnel.more(task, (i, name, *alternatives[name], False)) or ())
                        continue
                fresh.append((task, item))
            return fresh

        adapter = SimpleNamespace(
            start=lambda: missing(funnel.start()), more=lambda task, out: missing(funnel.more(task, out))
        )
        materials_plan.run_funnels(self.eng.pool, [adapter], cancel)

    def buy_chart_heads(self, native: tm.StageRun) -> None:
        """Retain the destination search's verified winners alongside the song and free winners."""
        native.planned_source = self.run.planned_source
        native.rank_distinct_purchases = False
        best: dict[tuple, tuple] = {}
        failures = len(native.failed)

        def known(key, row, got):
            return self.laws.get(physical_order(key, row["leader"], tuple(row["members"]), got))

        def witness(at, got):
            row = native.rows[at]
            key = "/".join(at[:2])
            self.run.note_unit(key, row, got)
            if not row["tower"]["can_start"]:
                return
            self.can_start.add((key, row["leader"], frozenset(row["members"])))
            self.run.blocked.discard((key, row["leader"], frozenset(row["members"])))
            status = self.status(key)
            status["best_unit"] = max(status.get("best_unit", 0), row["tower"]["unit"]["total"])
            identity = physical_order(key, row["leader"], tuple(row["assembly"]), got)
            self.laws[identity] = {f: got[f] for f in LAW_FIELDS}
            values = (row["tower"]["chance"], got["expected"], got["max"])
            for metric, value in enumerate(values):
                group = (*at[:2], metric)
                if group not in best or value > best[group][0]:
                    best[group] = (value, at, row, native.boards[at])

        def publish():
            for _, at, row, state in best.values():
                key = at
                if old := self.run.rows.get(at):
                    if all(old[k] == row[k] for k in ("members", "assembly", "tower")):
                        continue
                    # The same purchased nodes can score differently in another assembly or order.
                    alternative = json.dumps(
                        [row["plan_id"], row["assembly"], row["members"], row["tower"]["score"]],
                        sort_keys=True,
                    )
                    row = {**row, "plan_id": hashlib.sha256(alternative.encode()).hexdigest()}
                    key = tm.row_key(row)
                self.run.rows[key] = {**row, "purchase_objective": row["objective"]}
                self.run.boards[key] = state
                self.status("/".join(at[:2]))["planned"] = True

        def finish_witnesses(part: tm._Part) -> None:
            # The destination search contributes three verified maxima per chart.
            # Resolve every eligible remaining board whose exact scores or possible
            # chance could improve one of the figures already verified in either search.
            limits: dict[tuple[str, str], list[float]] = {}
            for row in self.run.rows.values():
                if row["tower"]["can_start"] and row["tower"]["law"] != "coarse":
                    chart = (row["song"], row["difficulty"])
                    held = limits.setdefault(chart, [-1.0, -1.0, -1.0])
                    for j, v in enumerate((row["tower"]["chance"], row["best"], row["song_max"])):
                        held[j] = max(held[j], v)
            for (song, difficulty, metric), (value, *_rest) in best.items():
                held = limits.setdefault((song, difficulty), [-1.0, -1.0, -1.0])
                held[metric] = max(held[metric], value)
            left = []

            def can_improve(key, row):
                ceiling = int(row["song_max"] >= native.stage.clear_score)
                challengers = (ceiling, row["best"], row["song_max"])
                return any(
                    v > max(limits.get(key[:2], (-1, -1, -1))[i], best.get((*key[:2], i), (-1,))[0])
                    for i, v in enumerate(challengers)
                )

            for key in native.work:
                row = native.rows[key]
                if row.get("cost") is not None and row["tower"]["can_start"] and can_improve(key, row):
                    left.append((key, row))
            if not prefer_challengers(part, (key for key, _ in left)):
                part.finish()
                return
            left.sort(key=lambda pair: -pair[1]["tower"]["chance"])
            for batch in itertools.batched(left, tm.fine_workers()):
                picks = [row for key, row in batch if can_improve(key, row)]
                if picks:
                    part.refine(picks)
            # The ranking shown does not depend on which close was chosen.
            part.refine_shown()

        def emit(event):
            if event["type"] == "partial":
                publish()
                self.part.partial()
            else:
                self.part.emit(event)

        # Share the engine's immutable inputs, actual pool and search caches. Only this
        # search gets the stage's completed purchase tasks as its funnel driver.
        engine = copy.copy(self.eng)
        engine.hints = dict(getattr(self.eng, "hints", {}))
        engine._run_steps = self.chart_steps
        try:
            tm.run_stage(
                native,
                self.part.charts,
                self.part.filters,
                self.part.assumptions,
                engine=engine,
                emit=emit,
                cancel=self.part.cancel,
                known_law=known,
                paid_witness=witness,
                finish_witnesses=finish_witnesses,
            )
        finally:
            publish()
            self.run.failed.extend(native.failed[failures:])

    def search_with_current(self, executor: ThreadPoolExecutor) -> None:
        choices = {}
        promise = {}
        banks = {}
        free = None
        assumptions = self.part.assumptions
        notes = list(assumptions.notes())
        if note := tm.card_cost_note(assumptions):
            notes.append(note)
        self.run.said.update(
            basis_id=self.eng.basis,
            basis=assumptions.describe(),
            notes=notes,
            assumptions=ondemand.assumptions_doc(assumptions),
            filters=dataclasses.asdict(self.part.filters),
            play=ondemand.play_payload(self.eng.play),
        )
        for keys in self.part.charts.values():
            for key in keys:
                self.status(key).update(planned=False, status="pending")
        self.part.partial()
        songs = sorted(
            (keys for keys in self.part.charts.values() if keys),
            key=lambda ks: -self.eng.charts[self.eng.index[ks[0]]].difficulty_level,
        )
        pooled = self.current_engine is not None and bool(worker_pids(getattr(self.eng.pool, "_pool", None)))
        next_bank = None
        for pos, keys in enumerate(songs):
            self.part.emit(
                {
                    "type": "progress",
                    "stage": "search",
                    "tower": {
                        "song": self.part.number[keys[0].split("/")[0]],
                        "songs": len(self.part.charts),
                        "chart": keys[0],
                    },
                }
            )
            noms, values, bank = next_bank.result() if next_bank is not None else nominate(self.part, keys)
            if self.current_engine is None:
                banks[keys[0].split("/")[0]] = bank
            choices.update(noms)
            promise.update(values)
            if pooled and pos + 1 < len(songs):
                # The next song can use idle workers while the current song verifies its first orders.
                next_bank = executor.submit(nominate, self.part, songs[pos + 1])
            self.evaluate(
                {k: noms[k]["expected"][:1] for k in sorted(keys, key=lambda k: -values[k])}, "expected"
            )
            if pooled and pos == len(songs) - 2:
                free = executor.submit(self.search_current)
        if pooled and free is None:
            free = executor.submit(self.search_current)
        order = sorted(choices, key=lambda k: -promise[k])
        for objective in tm.OBJECTIVES:
            self.collecting = True
            keys = [
                k
                for k in order
                if objective == "expected"
                or self.run.sort == "max"
                or k in self.probability
                and self.probability[k] < min(self.run.min_chance, tm.UPPER_HALF)
            ]
            primary = {k: choices[k][objective] for k in keys}
            if objective == "max":
                primary = {k: self.max_nominees(k, candidates) for k, candidates in primary.items()}
            self.evaluate(self.share_trials(primary), objective)
            self.refine(keys, objective)
            self.collecting = False
            self.confirm()
            if objective == "expected":
                self.find_gate_teams(order)
                if self.current_engine is None:
                    self.current_candidates(banks)
            self.part.partial()
        if self.current_engine is not None:
            if free is None:
                current_run = self.search_current()
            else:
                free.add_done_callback(lambda _: self.current_rows.put(None))
                for entry in iter(self.current_rows.get, None):
                    self.publish_current(entry)
                current_run = free.result()
            self.drain_current()
            self.run.failed.extend(current_run.failed)
            self.run.unable += current_run.unable
            self.run.blocked.update(current_run.blocked - self.can_start)
        else:
            current_run = tm.StageRun(
                self.run.tower,
                self.run.stage,
                self.run.min_chance,
                self.run.sort,
                self.run.top,
                each_order=self.run.each_order,
            )
        self.buy_current_winners()
        self.plans.clear()
        self.buy_chart_heads(current_run)
        self.chain_fallback()
        for key in order:
            self.finish(key)
        self.part.partial()


def search_stage_teams(part: tm._Part, current: Assumptions, current_engine: Callable | None = None) -> None:
    try:
        StageTeams(part, current, current_engine).search()
    except ondemand.Cancelled:
        for charts in part.run.charts.values():
            for status in charts.values():
                if status.get("status") in ("pending", "searching"):
                    status["status"] = "cancelled"
        part.partial()
        raise
