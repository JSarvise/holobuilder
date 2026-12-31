"""Challenge Live routes that carry the player's boards and remaining wallet between stages."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from threading import Event
from typing import TYPE_CHECKING

import ondemand
import tower_mode
import tower_options
import tower_purchases
from hbweb import inventory
from tower_layouts import LayoutScores

from hbuilder.domain import live_tower
from hbuilder.domain.tower_route import (
    Cost,
    Option,
    Policy,
    Route,
    RoutePlanner,
    RouteResult,
    ScoreTails,
    displayed_chance,
    displayed_plays,
    named_policies,
)

if TYPE_CHECKING:
    from tower_plan import Book, Emit, EngineFor


@dataclass(frozen=True)
class State:
    account: tower_options.Account
    resets: int = 0


class RouteWays(tower_options.StageWays):
    """All transitions of this route are priced against the same captured account."""

    @cached_property
    def market(self):
        return super()._market()

    def _market(self):
        return self.market

    core: tuple | None = None
    layouts: LayoutScores | None = None

    def _installed_row(self, stage, boards, row):
        if self.layouts is None:
            return super()._installed_row(stage, boards, row)
        return self.layouts.installed_row(stage, boards, row)

    def _on(self, stage, account, rows):
        if self.layouts is None:
            return super()._on(stage, account, rows)
        return self.layouts.rows(stage, account.boards, rows)

    def _ways(self, stage, account):
        offered = super()._ways(stage, account)
        if self.layouts is None or account.boards != self.start:
            return offered
        rows = self.rows[stage.number, account.boards]
        if (
            any(r["tower"]["chance"] >= self.min_chance for r in rows.values())
            or self.layouts.book.runs[stage.number].chance < self.min_chance
        ):
            return offered
        for r in self.layouts.rows(stage, account.boards, ()):
            o = self._option(stage, r, None)
            if o not in rows:
                offered.append(o)
                rows[o] = r
        return offered

    def _picked(self, stage, run):
        picked = list(super()._picked(stage, run))
        if self.core:
            row = _nearest(run, self.core, self.min_chance)
            if row and row not in picked:
                picked.append(row)
        return picked


def _nearest(run, core, minimum):
    return min(
        (
            r
            for r in run.rows.values()
            if r["tower"]["can_start"]
            and r["tower"]["chance"] >= minimum
            and tower_mode.row_key(r) not in run.boards
        ),
        key=lambda r: (tower_options.card_changes(core, (r["leader"], r["members"])), -r["tower"]["chance"]),
        default=None,
    )


def collect(state: State, cleared: tuple[live_tower.Stage, ...]) -> State:
    wallet = Counter(dict(state.account.materials))
    gold = state.account.hologold
    for stage in cleared:
        for reward in stage.rewards:
            if reward.kind == "ITEM":
                if reward.item_id == "item-gold":
                    gold += reward.quantity
                else:
                    wallet[reward.item_id] += reward.quantity
    return replace(
        state, account=replace(state.account, materials=tuple(sorted(wallet.items())), hologold=gold)
    )


def change(before: tower_options.Boards, after: tower_options.Boards) -> dict:
    if before == after:
        return {}
    old, new = tower_options.thaw(before), tower_options.thaw(after)
    buy, reset, connect = {}, {}, []
    for ch in sorted(old.keys() | new.keys()):
        a, b = old.get(ch, {}), new.get(ch, {})
        was, now = set(a.get("nodes", ())), set(b.get("nodes", ()))
        if now - was:
            buy[ch] = sorted(now - was)
        if was - now:
            reset[ch] = sorted(was - now)
        left, right = a.get("slots", {}), b.get("slots", {})
        for slot in sorted(left.keys() | right.keys()):
            if left.get(slot) != right.get(slot):
                connect.append({"chr_id": ch, "node_id": slot, "from": left.get(slot), "to": right.get(slot)})
    return {k: v for k, v in (("buy", buy), ("reset", reset), ("connect", connect)) if v}


def materials(quantities: Iterable[tuple[str, int]], names: Mapping) -> list[dict]:
    return [
        {"id": k, "name": names.get(f"la-{k}-name"), "icon": f"/itemicon/{k}", "quantity": v}
        for k, v in sorted(quantities)
    ]


def board_detail(step: dict, installed: tower_options.Boards) -> None:
    row = step["row"]
    stated = tower_options.stated(row, tower_options.thaw(installed))
    detail = stated["common_board"]
    detail["order"] = list(row.get("member_order") or row["members"])
    step["row"] = {**row, **stated}
    step.update(board_state=detail["team"], bench_slots=detail["bench_slots"])


def distinct_routes(routes):
    """At the same displayed play count, retain meaningful reliability and cost trade-offs."""
    resources = sorted({item["id"] for r in routes for item in r["cost"]["materials"]})
    picked: dict[tuple, list] = {}
    for r in routes:
        interval = tuple(
            next((i for i, p in enumerate(r["finish_by"]) if p >= q), float("inf")) for q in (0.1, 0.9)
        )
        chance = r["min_chance"]
        cost = r["cost"]
        amounts = {item["id"]: item["quantity"] for item in cost["materials"]}
        # percent() also distinguishes a guaranteed clear from >99.9%, and zero from <0.1%.
        figures = (
            -displayed_chance(chance),
            -displayed_chance(r["finish_by"][-1]),
            *interval,
            cost["resets"],
            cost["hologold"],
            *(amounts.get(k, 0) for k in resources),
            cost["connect_changes"],
            cost["team_changes"],
            cost.get("card_changes", 0),
        )
        plays = displayed_plays(r["expected_plays"])
        group = picked.setdefault((r["reaches"], plays), [])
        labels = list(r.get("names", ()))
        for prior, _, kept in group:
            if all(a <= b for a, b in zip(prior, figures, strict=True)):
                kept.extend(n for n in labels if n not in kept)
                break
        else:
            for entry in group.copy():
                prior, _, kept = entry
                if all(a <= b for a, b in zip(figures, prior, strict=True)):
                    group.remove(entry)
                    labels.extend(n for n in kept if n not in labels)
            group.append((figures, r, labels))
    return [
        {**r, "names": tuple(labels)} if labels else r for group in picked.values() for _, r, labels in group
    ]


def free_detail(route: Mapping, boards: tower_options.Boards, gold: int | None) -> dict:
    enriched = {**route, "steps": [], "left": {"hologold": gold, "materials": []}}
    for step in route["steps"]:
        step = {**step, "change": {}}
        board_detail(step, boards)
        enriched["steps"].append(step)
    return enriched


class Walk:
    def __init__(self, ways: tower_options.StageWays, opts: Mapping, start: tower_options.Account):
        self.ways, self.opts, self.start = ways, opts, State(start)
        self.limit = opts["assumptions"].max_resets
        self.best: dict[int, float] = {}
        self.rejected: Counter[int] = Counter()
        self.apply = lru_cache(maxsize=4096)(self._install)
        self.verified: dict[int, dict[Option, dict]] = {}
        self.arrivals: dict[int, dict[State, tuple[float, dict | None]]] = {}

    def _install(self, state: State, option: Option) -> tuple[State, Cost] | None:
        applied = self.ways.apply(state.account, option)
        if applied is None:
            return None
        account, cost = applied
        resets = state.resets + cost.resets
        if self.limit is not None and resets > self.limit:
            return None
        return State(account, resets), cost

    def options(self, stage: live_tower.Stage, state: State) -> Iterator[Option]:
        self.best.setdefault(stage.number, 0.0)
        arrivals = self.arrivals.setdefault(stage.number, {})
        arrivals.setdefault(state, (0.0, None))
        offered = list(self.ways.options(stage, state.account))
        extra = self.verified.get(stage.number)
        if extra:
            for candidate, row in extra.items():
                actual = self.ways.offer(stage, state.account, candidate, row)
                if actual is not None and actual not in offered:
                    offered.append(actual)
        if extra:

            def priority(o):
                installed = self.apply(state, o)
                q = dict(o.scores.points)[stage.clear_score]
                if installed is None:
                    return (True,)
                cost = installed[1]
                return (
                    False,
                    q < self.opts["min_chance"],
                    cost.resets,
                    cost.hologold,
                    sum(max(0, v) for _, v in cost.materials),
                    cost.connect_changes,
                    cost.card_changes,
                    -q,
                )

            offered.sort(key=priority)
        for o in offered:
            if not o.eligible:
                continue
            assert isinstance(o.scores, ScoreTails)
            q = dict(o.scores.points)[stage.clear_score]
            if self.apply(state, o) is None:
                self.rejected[stage.number] += 1
                continue
            self.best[stage.number] = max(self.best[stage.number], q)
            if (
                isinstance(o.setup, tower_options.Setup)
                and hasattr(self.ways, "rows")
                and (o.setup.boards is None or o.setup.boards == state.account.boards)
            ):
                if q > arrivals[state][0]:
                    arrivals[state] = q, self.ways.row_for(stage, state.account, o)
            yield o

    def solve(self, cancel: Event) -> Iterator[RouteResult[State]]:
        opts = self.opts
        planner = RoutePlanner(
            opts["tower"],
            opts["to"],
            self.options,
            self.apply,
            plays=max(1, len(opts["stages"]) * 3),
            min_chance=opts["min_chance"],
            beam=5,
            skip_rule=live_tower.skips_by_target if opts["skips"] == "by_target" else live_tower.no_skips,
            collect=collect if opts["rewards"] else None,
        )
        return planner.improve(opts["cleared"], self.start, cancelled=cancel.is_set)

    def show(self, route: Route[State], names: Mapping) -> dict:
        from tower_plan import show_route  # noqa: PLC0415

        def row(node, before):
            return self.ways.row_for(node.stage, before.account, node.option)

        data = show_route(route, self.start, row, lambda a, b: a.account.boards == b.account.boards)
        current = self.start.account
        touched: set[str] = set()
        assert route.policy is not None
        for step, (node, landing) in zip(data["steps"], route.policy.likely_steps(), strict=True):
            installed = node.installed.account
            step["change"] = change(current.boards, installed.boards)
            step["cost"]["materials"] = materials(node.cost.materials, names)
            touched.update(k for k, v in node.cost.materials if v)
            board_detail(step, installed.boards)
            current = landing.state.account
        data["cost"]["materials"] = materials(route.likely_cost().materials, names)
        # the boards the first `change` is told against, of every holomem a step changes: a page
        # follows the changes from these, never from another copy of the account
        changed = {
            chr_id
            for step in data["steps"]
            for part in ("buy", "reset")
            for chr_id in step["change"].get(part, {})
        } | {m["chr_id"] for step in data["steps"] for m in step["change"].get("connect", ())}
        start = tower_options.thaw(self.start.account.boards)
        data["start"] = {c: start.get(c, {"nodes": [], "slots": {}}) for c in sorted(changed)}
        data["left"] = {
            "hologold": current.hologold,
            "materials": materials(((k, dict(current.materials).get(k, 0)) for k in touched), names),
        }
        return data

    def confirmed(self, cancel):
        while True:
            for result in self.solve(cancel):
                layouts = getattr(self.ways, "layouts", None)
                if layouts is not None and layouts.confirm(self.start, result.routes):
                    self.best.clear()
                    self.rejected.clear()
                    self.arrivals.clear()
                    break
                yield result
            else:
                return


def board_plans(
    opts: Mapping,
    stage: live_tower.Stage,
    seeds: Sequence[Mapping],
    emit: Emit,
    cancel: Event,
    engine_for: EngineFor,
) -> tower_mode.StageRun:
    """Re-plan only the shortlisted teams on their own charts using the stage scorer."""
    asked = opts["assumptions"]
    charts: dict[str, list[str]] = {}
    for row in seeds:
        chart = f"{row['song']}/{row['difficulty']}"
        if chart not in charts.setdefault(row["song"], []):
            charts[row["song"]].append(chart)
    run = tower_mode.StageRun(opts["tower"], stage, opts["min_chance"])
    if not charts:
        return run
    play = (*opts["play"], stage.formation) if stage.formation else opts["play"]
    eng = engine_for({**opts, "charts": charts, "play": play, "assumptions": asked})
    try:
        from tower_plan import _lineup  # noqa: PLC0415

        seeds = [
            r
            if "member_names" in r
            else {**r, **_lineup(eng.by_id[r["leader"]], [eng.by_id[m] for m in r["members"]])}
            for r in seeds
        ]
        part = tower_mode._Part(run, charts, opts["filters"], asked, eng, emit, cancel)
        for row in seeds:
            chart = f"{row['song']}/{row['difficulty']}"
            pinned = replace(opts["filters"], leader_card=row["leader"], require=tuple(row["members"]))
            found = eng.search(
                chart, pinned, assumptions=asked, objective="expected", top=1, cancel=cancel, extras=False
            )
            part.work_out("expected", [(chart, r) for r in found["ranking"][:1]])
        part.finish()
        tower_options.discard_unscored(run)
        return run
    finally:
        eng.release()


def _seeds(run: tower_mode.StageRun, minimum: float, rejected: Mapping | None = None) -> list[Mapping]:
    seen = set()
    rows: list[Mapping] = []
    for r in sorted(run.rows.values(), key=lambda r: tower_mode.order_key(r, "chance", minimum)):
        key = (r["leader"], frozenset(r["members"]))
        if key not in seen:
            seen.add(key)
            rows.append(r)
        if len(rows) == 2:
            break
    for (chart, (leader, members)), _ in sorted((rejected or {}).items(), key=lambda it: -it[1]):
        if len(rows) == 2:
            break
        if (leader, frozenset(members)) not in seen:
            song, difficulty = chart.split("/")
            rows.append(
                {
                    "song": song,
                    "difficulty": difficulty,
                    "leader": leader,
                    "members": list(members),
                    "objective": "expected",
                    "assumptions": {"boards": "as_is"},
                }
            )
            seen.add((leader, frozenset(members)))
    return rows


def improve_stage(opts, stage, boards, chart, ways, emit, cancel, engine_for, incumbent=1.0):
    """Search for teams on the installed boards, including all off-team nodes and Connect slots."""
    from hbweb import tower  # noqa: PLC0415

    charts = opts["stage_charts"][stage.number]
    asked = tower.as_they_are(opts["assumptions"])
    args = {**ways._opts(stage), "assumptions": asked}
    fixed = tower_options.thaw(boards)
    if boards != ways.start:
        args["fixed_boards"] = json.dumps(fixed, sort_keys=True)
    eng = engine_for(args)
    try:
        run = tower_mode.StageRun(opts["tower"], stage, opts["min_chance"], top=3)
        part = tower_mode._Part(run, charts, opts["filters"], asked, eng, emit, cancel)
        # Try the installed route's chart and each song's hardest allowed chart, then
        # give the strongest of those charts the stage search's full expected-score effort.
        screens = dict.fromkeys([chart, *(keys[0] for keys in charts.values() if keys)])
        for key in screens:
            rows = part.teams(key, "expected", effort=tower_mode.LOOK, top=tower_mode.LOOK_ROWS)
            part.work_out("expected", [(key, r) for r in rows])
        reported = 0
        for full in (False, True):
            if full:
                head = run.ranked()[0]
                if not head:
                    return
                key = f"{head[0]['song']}/{head[0]['difficulty']}"
                rows = part.teams(key, "expected", top=tower_mode.LOOK_ROWS)
                part.work_out("expected", [(key, r) for r in rows])
            part.finish()
            tower_options.discard_unscored(run, reported)
            reported = len(run.failed)
            verified = tuple(
                {**r, **tower_options.stated(r, fixed)}
                for r in run.ranked()[0][: run.top]
                if tower_mode.row_key(r) not in run.work and r["tower"]["can_start"]
            )
            yield verified
            if any(
                1 / incumbent - 1 / r["tower"]["chance"] >= 0.01 for r in verified if r["tower"]["chance"]
            ):
                return
    finally:
        eng.release()


def search(
    opts: Mapping,
    book: Book,
    baseline: dict,
    policies: Sequence[Policy],
    verify: Callable[[set[tuple[int, tuple]]], None],
    engine_for: EngineFor,
    emit: Emit,
    cancel: Event,
    common_engine=None,
) -> dict:
    """Keep the free incumbent and add only board plans targeted at actual gaps or weak stages."""
    start = tower_options.account_now(opts["assumptions"])
    minimum = opts["min_chance"]
    pending = set()
    gaps = [b["stage"] for b in baseline.get("blockers", ())]
    for s in opts["stages"]:
        run = book.runs[s.number]
        if (
            common_engine is not None
            and gaps
            and opts["skips"] == "none"
            and (
                s.number >= min(gaps)
                or any(
                    r["tower"]["can_start"] and r["tower"]["chance"] >= minimum
                    for k, r in run.rows.items()
                    if k not in run.work
                )
            )
        ):
            continue
        for r in _seeds(run, minimum):
            key = tower_mode.row_key(r)
            if key in run.work and r["tower"]["can_start"] and r["tower"]["score"]["max"] >= s.clear_score:
                pending.add((s.number, key))
        if getattr(book, "core", None):
            nearest = _nearest(run, book.core, minimum)
            if nearest and tower_mode.row_key(nearest) in run.work:
                pending.add((s.number, tower_mode.row_key(nearest)))
    if pending:
        verify(pending)
    runs = {
        s.number: replace(
            book.runs[s.number],
            rows={k: r for k, r in book.runs[s.number].rows.items() if k not in book.runs[s.number].work},
            boards={},
            work={},
        )
        for s in opts["stages"]
    }
    ways = RouteWays(
        opts["tower"],
        opts["stage_charts"],
        opts["filters"],
        opts["assumptions"],
        opts["play"],
        minimum,
        limit=4,
        cancel=cancel,
        engine_for=engine_for,
        runs=runs,
        start=start.boards,
    )
    names = inventory.item_lang()
    ways.core = getattr(book, "core", None)
    if common_engine is not None:
        ways.layouts = LayoutScores(common_engine, opts, ways, book, sorted(gaps), emit, cancel)
    baseline_routes = list(baseline["routes"])

    def free(r):
        state = State(start)
        if opts["rewards"]:
            state = collect(
                state, tuple(opts["tower"].stage(n) for step in r["steps"] for n in step["clears"])
            )
        return free_detail(r, start.boards, state.account.hologold)

    shown = {p: free(r) for p, r in zip(policies, baseline_routes, strict=True)}
    requested = opts["assumptions"]
    notes = [a for a in baseline["assumptions"] if not a.startswith(("Your boards", "You keep the rewards"))]
    notes += [
        "Each board purchase carries over to the next stage.",
        "Each difficult stage also tries purchases from the boards and wallet it inherits.",
        "Connect changes count moved cards. Any in-game fee is unknown.",
    ]
    if requested.no_refund:
        notes.append("Resets return no materials.")
    if requested.max_resets is not None:
        notes.append(f"Up to {requested.max_resets} resets across the whole route.")
    if requested.max_points:
        notes.append("Board points assume maximum character level.")
    if requested.infinite:
        notes.append("Materials and Hologold are unlimited. Costs are still shown.")
    if opts["rewards"]:
        notes.append("Cleared stages add their rewards to your wallet.")
    else:
        notes.append("Stage rewards stay unspent.")
    payload = {**baseline, "assumptions": notes, "complete": False}
    checks: dict[int, dict] = {}
    fallback = None
    funded_prefix = None
    if not baseline_routes and gaps and opts["skips"] == "none":
        from tower_plan import _answer  # noqa: PLC0415

        prefix = [s for s in opts["stages"] if s.number < min(gaps)]
        if prefix:
            early, _ = _answer(
                {**opts, "stages": prefix, "to": prefix[-1].number}, book, cancel, fine_only=True
            )
            if early["routes"]:
                fallback = {**free(early["routes"][0]), "names": ("No spending",)}
                payload["routes"] = [fallback]
                emit({"type": "partial", "payload": payload})
    if not gaps and baseline_routes:
        steps = sorted(baseline_routes[0]["steps"], key=lambda s: (s["chance"], s["stage"]))
        gaps = [s["stage"] for s in steps[:1]]

    def publish(walk, number, stage):
        nonlocal payload, funded_prefix
        for result in walk.confirmed(cancel):
            if cancel.is_set():
                raise ondemand.Cancelled()
            for route in result.routes:
                p = route.policy
                if p is None:
                    continue
                spent = p.metrics.cost
                changes_boards = bool(
                    spent.resets
                    or spent.hologold
                    or spent.connect_changes
                    or any(v for _, v in spent.materials)
                )
                if changes_boards and any(
                    f.metrics.expected_plays <= p.metrics.expected_plays
                    and f.metrics.min_first_try >= p.metrics.min_first_try
                    for f in policies
                ):
                    continue
                shown[p] = walk.show(route, names)
            chosen = named_policies(shown)
            current = {
                **payload,
                "board_checks": list(checks.values()),
                "routes": distinct_routes(
                    [{**shown[r.policy], "names": r.names} for r in chosen if r.policy is not None]
                ),
            }
            if chosen:
                current.pop("reason", None)
                current.pop("blockers", None)
            else:
                failures = {b["stage"]: b for b in payload.get("blockers", ())}
                if number not in walk.best and checks[number]["best_chance"] is not None:
                    q = checks[number]["best_chance"]
                    if q >= minimum:
                        failures.pop(number, None)
                    else:
                        failures[number] = {
                            "stage": number,
                            "stage_search_finished": False,
                            "reason": f"Stage {number}: the best planned team tested from your starting boards reaches {stage.clear_score:,} with {q:.2%} chance. The minimum is {minimum:.2%}.",
                        }
                for n, q in walk.best.items():
                    if q > 0 and q >= minimum:
                        failures.pop(n, None)
                        continue
                    if q or walk.rejected[n]:
                        needed = opts["tower"].stage(n).clear_score
                        why = f"Stage {n}: the best affordable team tested reaches {needed:,} with {q:.2%} chance. The minimum is {minimum:.2%}."
                        if walk.rejected[n]:
                            why += " Some setups exceed the remaining budget."
                        failures[n] = {"stage": n, "reason": why, "stage_search_finished": False}
                current["blockers"] = [failures[n] for n in sorted(failures)]
                current["reason"] = next(
                    (b["reason"] for b in current["blockers"]),
                    "No affordable continuation was found for every landing.",
                )
                if opts["skips"] == "none":
                    through = opts["cleared"]
                    for s in opts["stages"]:
                        if not walk.best.get(s.number) or walk.best[s.number] < minimum:
                            break
                        through = s.number
                    prior = max(
                        (r["reaches"] for r in (fallback, funded_prefix) if r), default=opts["cleared"]
                    )
                    awaiting_next_plan = any(n > number for n in gaps) and walk.best.get(number, 0) >= minimum
                    if prior < through < opts["to"] and not awaiting_next_plan:
                        prefix = Walk(
                            ways,
                            {
                                **opts,
                                "stages": [s for s in opts["stages"] if s.number <= through],
                                "to": through,
                            },
                            start,
                        )
                        prefix.verified = walk.verified
                        for part in prefix.confirmed(cancel):
                            if part.routes:
                                funded_prefix = {
                                    **prefix.show(part.routes[0], names),
                                    "names": ("Furthest reached",),
                                }
                                break
                if funded_prefix is not None:
                    current["routes"].append(funded_prefix)
            if fallback is not None:
                current["routes"].append(fallback)
            if current != payload:
                payload = current
                emit({"type": "partial", "payload": payload})

    walk = Walk(ways, opts, start)
    if gaps and not baseline_routes:
        for _ in walk.solve(cancel):
            if cancel.is_set():
                raise ondemand.Cancelled()
    for number in gaps:
        if cancel.is_set():
            raise ondemand.Cancelled()
        stage = opts["tower"].stage(number)
        assert stage is not None
        seeds = _seeds(book.runs[number], minimum, book.units.get(number))
        key = (requested.key(), number, tuple(tower_mode.row_key(r) for r in seeds))
        emit(
            {
                "type": "progress",
                "stage": "refine",
                "tower": {
                    "stage": number,
                    "phase": "boards",
                    "best": max(walk.best.get(number, 0), book.runs[number].chance),
                },
            }
        )
        if key not in book.board_plans:
            book.board_plans[key] = board_plans(
                {**opts, "assumptions": ways.assumptions}, stage, seeds, lambda _: None, cancel, engine_for
            )
        found = book.board_plans[key]
        verified = [r for k, r in found.rows.items() if k not in found.work]
        eligible = [r for r in verified if r["tower"]["can_start"]]
        checks[number] = {
            "stage": number,
            "clear_score": stage.clear_score,
            "unit_required": max(0, stage.unit_b),
            "plans": len({k for k in found.boards if k not in found.work}),
            "best_chance": max((r["tower"]["chance"] for r in eligible), default=None),
            "best_max_score": max((r["tower"]["score"]["max"] for r in eligible), default=None),
        }
        runs[number].rows.update(
            {k: r for k, r in found.rows.items() if k in found.boards and k not in found.work}
        )
        runs[number].boards.update(found.boards)
        for held in [k for k in ways.ways if k[0] == number]:
            ways.ways.pop(held)
            ways.rows.pop(held, None)
        templates = [
            (r, tower_options.freeze(found.boards[k]))
            for k, r in found.rows.items()
            if k in found.boards and k not in found.work
        ]
        # Try the inherited wallet that has spent least and the boards closest to clearing.
        arrived = walk.arrivals.get(number, {})
        sources: dict[tuple, State] = {}
        if arrived:
            for state in (
                min(arrived, key=lambda a: (a.resets, -arrived[a][0])),
                max(arrived, key=lambda a: (arrived[a][0], -a.resets)),
            ):
                sources.setdefault((state.account.boards, state.account.materials, state.resets), state)
        else:
            sources[()] = walk.start
        extra = walk.verified.setdefault(number, {})
        for state in sources.values():
            remaining = None if walk.limit is None else walk.limit - state.resets
            previous = arrived.get(state, (0.0, None))[1]
            inherited = [previous] if previous is not None and state.account.boards != start.boards else []
            cache_key = (
                key,
                state.account.boards,
                state.account.materials,
                state.account.hologold,
                state.account.team,
                remaining,
                tuple(tower_mode.row_key(r) for r in inherited),
            )
            if cache_key not in book.purchases:
                book.purchases[cache_key] = tower_purchases.assess(
                    ways, stage, state.account, remaining, templates, inherited
                )
            extra.update(book.purchases[cache_key])
        checks[number]["incremental_layouts"] = len({o.setup for o in extra})
        checks[number]["incremental_best_chance"] = max(
            (r["tower"]["chance"] for r in extra.values()), default=None
        )
        emit(
            {
                "type": "progress",
                "stage": "refine",
                "tower": {
                    "stage": number,
                    "phase": "boards",
                    "best": max(
                        checks[number]["incremental_best_chance"] or 0,
                        checks[number]["best_chance"] or 0,
                        book.runs[number].chance,
                        walk.best.get(number, 0),
                    ),
                },
            }
        )
        walk.best.clear()
        walk.rejected.clear()
        walk.arrivals.clear()
        publish(walk, number, stage)
        if (
            opts["skips"] == "none"
            and number in walk.best
            and (walk.best[number] < minimum or not walk.best[number])
        ):
            # Later purchases cannot pay for or improve a mandatory step already blocked.
            break
    if shown:
        incumbent = named_policies(shown)[0].policy
        assert incumbent is not None
        weak = sorted(
            (node for node, _ in incumbent.likely_steps() if node.first_try < 1),
            key=lambda node: (node.first_try, node.stage.number),
        )
        for node in weak[:3]:
            if cancel.is_set():
                raise ondemand.Cancelled()
            stage = node.stage
            boards = node.installed.account.boards if isinstance(node.installed, State) else start.boards
            chart = f"{node.option.song}/{node.option.difficulty}"
            key = (requested.key(), stage.number, boards, chart, node.first_try)

            def progress(event, number=stage.number):
                if event.get("type") == "progress":
                    emit(
                        {
                            **event,
                            "stage": "refine",
                            "tower": {
                                "stage": number,
                                "phase": "teams",
                                "best": max(walk.best.get(number, 0), book.runs[number].chance),
                            },
                        }
                    )

            progress({"type": "progress"})
            rounds = (
                (book.weak_searches[key],)
                if key in book.weak_searches
                else improve_stage(
                    opts, stage, boards, chart, ways, progress, cancel, engine_for, node.first_try
                )
            )
            checked: dict[Option, dict] = {}
            for rows in rounds:
                for row in rows:
                    checked[ways._option(stage, row, boards)] = row
                extras = walk.verified.setdefault(stage.number, {})
                improved = {o: r for o, r in checked.items() if r["tower"]["chance"] > node.first_try}
                if improved.keys() - extras.keys():
                    extras.update(improved)
                    publish(walk, stage.number, stage)
            book.weak_searches[key] = tuple(checked.values())
    if ways.layouts is not None and gaps:
        import tower_future  # noqa: PLC0415

        payload = tower_future.finish(walk, book, payload, shown, gaps, names, emit, cancel, engine_for)
    return payload
