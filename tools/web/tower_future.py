"""Compare the forward route with boards bought early for demanding later stages."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from threading import Event
from typing import TYPE_CHECKING, cast

import ondemand
import tower_mode
import tower_options
from tower_paid import RouteWays, State, Walk

from hbuilder.domain.live_tower import Stage
from hbuilder.domain.tower_route import Option, Policy, RouteResult, ScoreTails

if TYPE_CHECKING:
    from tower_plan import Book, Emit, EngineFor

type Menus = dict[int, dict[Option, dict]]


class FutureWalk(Walk):
    """Keep the forward setup or install a later stage's layout, then reuse it or advance again."""

    def __init__(
        self, base: Walk, menus: Menus, ranks: Mapping[tower_options.Boards, int], opts: Mapping
    ) -> None:
        super().__init__(base.ways, opts, base.start.account)
        self.menus, self.ranks = menus, ranks
        self.apply = base.apply

    def options(self, stage: Stage, state: State) -> Iterator[Option]:
        before = state.account.boards
        active = self.ranks.get(before, 0)
        for option, row in self.menus.get(stage.number, {}).items():
            layout = cast(tower_options.Setup, option.setup).boards
            if layout is None or self.ranks.get(layout, 0) < active:
                continue
            if self.apply(state, option) is not None:
                actual = self.ways.offer(stage, state.account, option, row)
                if actual is not None and actual.eligible:
                    assert isinstance(actual.scores, ScoreTails)
                    q = dict(actual.scores.points)[stage.clear_score]
                    self.best[stage.number] = max(self.best.get(stage.number, 0), q)
                    yield actual


def forward_menu(walk: Walk, route: Mapping | None) -> Menus:
    """The forward route is replayable on its stated team and bench at every step."""
    menus = {}
    for step in (route or {}).get("steps", ()):
        row = step["row"]
        common = row["common_board"]
        state = {
            ch: {"nodes": nodes, "slots": common["bench_slots"].get(ch, {})}
            for ch, nodes in common["bench_nodes"].items()
        }
        state.update(common["team"])
        stage = walk.opts["tower"].stage(step["stage"])
        op = walk.ways._option(stage, row, tower_options.freeze(state))
        menus[stage.number] = {op: row}
    return menus


def stage_layout(
    ways: RouteWays,
    stage: Stage,
    cached: dict[tuple, tower_mode.StageRun],
    cancel: Event,
    engine_for: EngineFor,
    emit: Emit,
) -> tuple[dict, tower_options.Boards] | None:
    """Price the strongest playable funded setup found by the single-stage search."""
    from hbweb import tower  # noqa: PLC0415

    plan_key = ("future", ways.assumptions.key(), stage.number)
    if plan_key not in cached:

        def progress(e: dict) -> None:
            if e.get("type") == "progress":
                emit({**e, "stage": "refine", "tower": {"phase": "future", "stage": stage.number}})

        cached[plan_key] = tower.search_stage(ways._opts(stage), progress, cancel, engine_for=engine_for)
        tower_options.discard_unscored(cached[plan_key])
    run = cached[plan_key]
    candidates = [r for k, r in run.rows.items() if k in run.boards and r["tower"]["can_start"]]
    if not candidates:
        return None
    lead = max(candidates, key=lambda r: r["tower"]["chance"])
    if tower_mode.row_key(lead) not in run.work:
        return lead, tower_options.freeze(run.boards[tower_mode.row_key(lead)])
    with ways._part(stage, run, planned=True) as part:
        while candidates:
            row = max(candidates, key=lambda r: r["tower"]["chance"])
            key = tower_mode.row_key(row)
            if key not in run.work:
                return row, tower_options.freeze(run.boards[key])
            if not part.refine([row]) or key in run.work:
                candidates.remove(row)
                continue
            candidates = [run.rows[tower_mode.row_key(r)] for r in candidates]
    return None


def fixed_row(ways: RouteWays, stage: Stage, boards: tower_options.Boards, anchor: Mapping) -> dict | None:
    """Verify the best screened team on this layout before offering to install it."""
    from tower_paid import _seeds  # noqa: PLC0415
    from tower_plan import _lineup  # noqa: PLC0415

    layout = ways.layouts
    assert layout is not None
    raw = layout.book.runs[stage.number]
    seeds = _seeds(raw, ways.min_chance, layout.book.units.get(stage.number))
    sources = []
    for row in seeds:
        if "member_names" not in row:
            cards = layout.engine.by_id
            row = {**row, **_lineup(cards[row["leader"]], [cards[m] for m in row["members"]])}
        sources.append(row)
    for song, charts in ways.charts[stage.number].items():
        if charts:
            sources.append({**anchor, "song": song, "difficulty": charts[0].split("/")[1]})
    rows = layout.rows(stage, boards, sources)
    keys = [
        (stage.number, boards, f"{r['song']}/{r['difficulty']}", (r["leader"], frozenset(r["members"])))
        for r in rows
    ]
    state, bench, _, _ = layout.prepare(boards)
    while keys:
        k = max(keys, key=lambda k: layout.laws[k][0]["tower"]["chance"])
        row, fine = layout.laws[k]
        if fine:
            return {**row, **tower_options.stated(row, state)}
        layout.score(boards, state, bench, {k: layout.pairs[k]}, tower_mode.FINE)
        if k in layout.failed or not layout.laws[k][0]["tower"]["can_start"]:
            keys.remove(k)
    return None


def compare(
    walk: Walk,
    book: Book,
    forward: Mapping | None,
    gaps: Sequence[int],
    blocker: int | None,
    emit: Emit,
    cancel: Event,
    engine_for: EngineFor,
) -> Iterator[tuple[FutureWalk | None, dict]]:
    """Yield the menu including each new layout, with its verified stage chances."""
    opts, ways = walk.opts, cast(RouteWays, walk.ways)
    first = min(gaps)
    late = [s for s in opts["stages"] if s.number > first]
    if not late:
        return
    hardest = max(late, key=lambda s: (s.unit_b, s.clear_score, s.number))
    targets = sorted({n for n in (blocker, hardest.number, opts["to"]) if n and n > first})
    menus, ranks = forward_menu(walk, forward), {}
    for s in opts["stages"]:
        run = ways.runs[s.number]
        free = [
            r
            for k, r in run.rows.items()
            if k not in run.boards and k not in run.work and r["tower"]["can_start"]
        ]
        if free:
            free_row = max(free, key=lambda r: r["tower"]["chance"])
            menus.setdefault(s.number, {})[ways._option(s, free_row, ways.start)] = free_row
    for n in targets:
        if cancel.is_set():
            raise ondemand.Cancelled()
        stage = opts["tower"].stage(n)
        # A feasible route already has verified layouts for its difficult stages.
        options = walk.verified.get(n, {}) if blocker is None else {}
        existing = [
            (o.setup.boards, r)
            for o, r in options.items()
            if isinstance(o.setup, tower_options.Setup)
            and o.setup.boards
            and r["tower"]["chance"] >= opts["min_chance"]
        ]
        if existing:
            boards, anchor = max(existing, key=lambda pair: pair[1]["tower"]["chance"])
        else:
            found = stage_layout(ways, stage, book.board_plans, cancel, engine_for, emit)
            if found is None:
                yield None, {"stage": n, "eligible": False, "unit_required": stage.unit_b}
                continue
            anchor, boards = found
        if boards == ways.start or boards in ranks:
            continue
        ranks[boards] = n
        tested = []
        for s in opts["stages"]:
            if s.number < first:
                continue
            if cancel.is_set():
                raise ondemand.Cancelled()
            row = fixed_row(ways, s, boards, anchor)
            if s == stage and (not row or anchor["tower"]["chance"] > row["tower"]["chance"]):
                row = anchor
            q = row["tower"]["chance"] if row else None
            tested.append({"stage": s.number, "chance": q})
            if row and q:
                op = ways._option(s, row, boards)
                menus.setdefault(s.number, {})[op] = row
        yield (
            FutureWalk(walk, menus, ranks, opts),
            {
                "stage": n,
                "eligible": True,
                "buy_from": first,
                "stages": tested,
                "unit_required": stage.unit_b,
                "clear_score": stage.clear_score,
            },
        )


def results(walk: FutureWalk, cancel: Event, minimum: float, target: int) -> RouteResult[State] | None:
    stages = [s for s in walk.opts["stages"] if s.number <= target]
    trial = FutureWalk(
        walk, walk.menus, walk.ranks, {**walk.opts, "min_chance": minimum, "to": target, "stages": stages}
    )
    best = None
    for result in trial.solve(cancel):
        if cancel.is_set():
            raise ondemand.Cancelled()
        if result.routes:
            best = result
    if minimum == walk.opts["min_chance"] and target == walk.opts["to"]:
        walk.best = trial.best
    return best


def finish(
    walk: Walk,
    book: Book,
    payload: dict,
    shown: dict[Policy, dict],
    gaps: Sequence[int],
    names: Mapping,
    emit: Emit,
    cancel: Event,
    engine_for: EngineFor,
) -> dict:
    from tower_paid import distinct_routes  # noqa: PLC0415

    from hbuilder.domain.tower_route import named_policies  # noqa: PLC0415

    opts = walk.opts
    floor = opts["min_chance"]
    target = opts["to"]
    free = next((r for r in payload["routes"] if "No spending" in r["names"]), None)
    prefixes = [r for r in payload["routes"] if r["reaches"] < target]
    prior = max(prefixes, key=lambda r: r["reaches"], default=None)
    forward = next((r for r in payload["routes"] if r["reaches"] == target), prior)
    initial_reasons = {b["stage"]: b["reason"] for b in payload.get("blockers", ())}
    blocker = min(initial_reasons, default=None)
    checks = []
    for trial, check in compare(walk, book, forward, gaps, blocker, emit, cancel, engine_for):
        checks.append(check)
        p = {**payload, "future_plans": list(checks)}
        if trial is not None:
            complete = results(trial, cancel, floor, target)
            if complete:
                for r in complete.routes:
                    if r.policy is not None:
                        shown[r.policy] = trial.show(r, names)
            elif not shown:
                # Keep the requested floor for the prefix. A lower floor is a separate choice.
                relaxed = results(trial, cancel, 0, target) if floor else None
                if relaxed:
                    safest = max(relaxed.routes, key=lambda r: r.metrics.min_first_try)
                    if safest.metrics.min_first_try > p.get("risk_alternative", {}).get("min_chance", 0):
                        p["risk_alternative"] = trial.show(safest, names)
                if opts["skips"] == "none":
                    through = next(
                        (
                            s.number
                            for s in opts["stages"]
                            if not trial.best.get(s.number) or trial.best[s.number] < floor
                        ),
                        target + 1,
                    )
                    for s in reversed(opts["stages"]):
                        if s.number >= through or s.number == target:
                            continue
                        if prior and s.number < prior["reaches"]:
                            break
                        part = results(trial, cancel, floor, s.number)
                        if part:
                            candidate = {**trial.show(part.routes[0], names), "names": ("Furthest reached",)}
                            if (
                                prior is None
                                or s.number > prior["reaches"]
                                or _price(candidate) < _price(prior)
                            ):
                                prior = candidate
                            break
        if shown:
            p["routes"] = distinct_routes(
                [{**shown[r.policy], "names": r.names} for r in named_policies(shown) if r.policy is not None]
            )
            for key in ("risk_alternative", "reason", "blockers"):
                p.pop(key, None)
        else:
            p["routes"] = [prior] if prior else []
            if prior and opts["skips"] == "none":
                blocked = next(s for s in opts["stages"] if s.number > prior["reaches"])
                failures = [b for b in p.get("blockers", ()) if b["stage"] >= blocked.number]
                chances = [
                    x["chance"]
                    for c in checks
                    for x in c.get("stages", ())
                    if x["stage"] == blocked.number and x["chance"] is not None
                ]
                if chances:
                    q = max(chances)
                    why = f"Stage {blocked.number} requires {blocked.clear_score:,}. The best team tested on a future stage's boards reaches it with {q:.2%} chance. The route requires {floor:.2%}."
                    if q >= floor:
                        why += " No tested sequence could pay for all the steps at that chance."
                else:
                    why = initial_reasons.get(
                        blocked.number, f"No affordable continuation was found at stage {blocked.number}."
                    )
                    if any(x["stage"] == blocked.number for c in checks for x in c.get("stages", ())):
                        why += f" None of the teams tested on the future layouts met the Unit Score requirement of {blocked.unit_b:,}."
                if alternative := p.get("risk_alternative"):
                    why += f" A route to stage {target} was found with a {alternative['min_chance']:.2%} minimum."
                p["reason"] = why
                p["blockers"] = [
                    {"stage": blocked.number, "reason": why, "stage_search_finished": False},
                    *(b for b in failures if b["stage"] > blocked.number),
                ]
        if free and free not in p["routes"]:
            p["routes"].append(free)
        payload = p
        emit({"type": "partial", "payload": p})
    return payload


def _price(route: Mapping) -> tuple:
    c = route["cost"]
    return (
        c["resets"],
        c["hologold"],
        sum(max(0, v["quantity"]) for v in c["materials"]),
        c["connect_changes"],
        c["card_changes"],
        route["expected_plays"],
    )
