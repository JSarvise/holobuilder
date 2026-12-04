"""Incremental board purchases for a route, starting at its installed nodes and wallet."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from itertools import chain

import tower_options
from hbweb import boardplan

from hbuilder.domain.live_tower import Stage
from hbuilder.domain.tower_route import Option


def _connected(nodes: set[str], graph: Mapping[str, set[str]], root: str) -> bool:
    seen, pending = {root}, [root]
    while pending:
        for neighbour in graph.get(pending.pop(), ()):
            if neighbour in nodes and neighbour not in seen:
                seen.add(neighbour)
                pending.append(neighbour)
    return nodes <= seen


def proposals(
    account: tower_options.Account,
    target: tower_options.Boards,
    row: Mapping,
    graphs: Mapping,
    prices: Mapping,
    groups: Mapping | None,
    assumptions,
    remaining: int | None,
) -> Iterator[tower_options.Boards]:
    """Offer legal prefixes toward a scored layout, keeping off-team nodes in place."""
    import tree_optimise as tree  # noqa: PLC0415

    before = tower_options.thaw(account.boards)
    desired = tower_options.thaw(target)
    team = list(dict.fromkeys("chr-" + card.split("-")[1] for card in (row["leader"], *row["members"])))
    root = tree.ROOT
    emitted = {account.boards}

    def layouts(state, moved):
        for deal in (False, True):
            after = {c: {"nodes": list(v["nodes"]), "slots": dict(v["slots"])} for c, v in state.items()}
            for c in moved:
                entry = after[c]
                slots = desired.get(c, {}).get("slots", {}) if deal else before.get(c, {}).get("slots", {})
                entry["slots"] = {s: card for s, card in slots.items() if s == root or s in entry["nodes"]}
            boardplan.settle_slots(after, before, set(moved), groups)
            frozen = tower_options.freeze(after)
            if frozen not in emitted:
                emitted.add(frozen)
                yield frozen

    start = {c: {"nodes": set(v["nodes"]), "slots": v["slots"]} for c, v in before.items()}
    for c in team:
        start.setdefault(c, {"nodes": set(), "slots": {}})
    yield from layouts(start, team)
    # Reset caps are search budgets. Every resulting transition is billed against the
    # actual route state, including its Hologold, materials and cumulative reset limit.
    for cap in sorted({min(limit, remaining) if remaining is not None else limit for limit in (0, 1, 4)}):
        state = {c: {**v, "nodes": set(v["nodes"])} for c, v in start.items()}
        wallet = dict(account.materials)
        points = dict(account.points)
        for c in team:
            points[c] = points.get(c, 0) - sum(prices.get(n, {}).get("points", 0) for n in state[c]["nodes"])
        removed = added = 0
        for c in team:
            wanted = set(desired.get(c, {}).get("nodes", ()))
            nodes = state[c]["nodes"]
            graph = graphs.get(c, {})
            branch = "R" if c == team[0] else "B"
            kept = {root, *(n for ch, n, mode in assumptions.targets if ch == c and mode == "keep")}
            while True:
                frontier = tree.frontier(nodes, graph) & wanted
                bought = False
                for n in sorted(frontier, key=lambda n: (not n.startswith(branch), not n.startswith("S"), n)):
                    if n not in prices:
                        continue
                    price = prices[n]
                    drop: list[str] = []
                    refund: Counter = Counter()
                    for old in sorted(nodes - wanted - kept, reverse=True):
                        if points[c] + refund["points"] >= price.get("points", 0):
                            break
                        if removed + len(drop) >= cap:
                            break
                        if old not in prices or not _connected(
                            (nodes - set(drop) - {old}) | {root}, graph, root
                        ):
                            continue
                        drop.append(old)
                        refund.update(prices[old])
                    if points[c] + refund["points"] < price.get("points", 0):
                        continue
                    if drop and n not in tree.frontier(nodes - set(drop), graph):
                        continue
                    back = {} if assumptions.no_refund else refund
                    if not assumptions.infinite and any(
                        wallet.get(k, 0) + back.get(k, 0) < v for k, v in price.items() if k != "points"
                    ):
                        continue
                    nodes.difference_update(drop)
                    nodes.add(n)
                    points[c] += refund["points"] - price.get("points", 0)
                    for k in price.keys() | back.keys():
                        if k != "points":
                            wallet[k] = wallet.get(k, 0) + back.get(k, 0) - price.get(k, 0)
                    removed += len(drop)
                    added += 1
                    if added & (added - 1) == 0:
                        yield from layouts(state, team)
                    bought = True
                    break
                if not bought:
                    break
        yield from layouts(state, team)

    # A complete team-only switch permits any affordable reset count. The bench's
    # nodes stay installed and a Connect card moving onto the team leaves its old socket.
    for cast in ([team[0]], team):
        state = {
            **start,
            **{c: {**start[c], "nodes": set(desired[c]["nodes"])} for c in cast if c in desired},
        }
        yield from layouts(state, cast)


def assess(
    ways: tower_options.StageWays,
    stage: Stage,
    account: tower_options.Account,
    remaining: int | None,
    templates: Sequence[tuple[Mapping, tower_options.Boards]],
    seeds: Sequence[Mapping],
) -> dict[Option, dict]:
    """Rebuild candidate purchases from this wallet and score the affordable layouts in batches."""
    if not templates:
        return {}
    import materials_plan  # noqa: PLC0415
    import ondemand  # noqa: PLC0415
    import tower_mode  # noqa: PLC0415
    import tree_optimise as tree  # noqa: PLC0415
    from tower_plan import _bonus_variants, _lineup  # noqa: PLC0415

    from hbuilder.domain import song_distribution  # noqa: PLC0415

    prices, groups = ways._market()
    run = tower_mode.StageRun(ways.tower, stage, ways.min_chance)
    with ways._part(stage, run, planned=False) as part:
        eng = part.engine
        graphs = tree._graphs(eng.built["ctx"].skilltree)
        bench_cache = {}
        attempts = {}
        # A template suggests useful nodes. Every buy, reset and Connect placement is
        # rebuilt from the route's actual incoming boards and paid from that wallet.
        for row, target in templates:
            inherited = list(seeds)
            if account.team is not None:
                leader, members = account.team
                base = _lineup(eng.by_id[leader], [eng.by_id[m] for m in sorted(members)])
                pool, _ = ondemand.candidates(eng.reps, ways.filters)
                variants = _bonus_variants(
                    eng, base, stage, sorted(pool, key=lambda c: -c.stats.total()), ways.filters
                )
                nearby = sorted(variants, key=lambda team: tower_options.card_changes(account.team, team))
                inherited.extend({**row, **v} for v in (base, *(variants[k] for k in nearby[:1])))
            for candidate in (row, *inherited):
                chart = f"{candidate['song']}/{candidate['difficulty']}"
                team = {"chr-" + c.split("-")[1] for c in (candidate["leader"], *candidate["members"])}
                for boards in chain(
                    (account.boards,),
                    proposals(
                        account, target, candidate, graphs, prices, groups, ways.assumptions, remaining
                    ),
                ):
                    key = (chart, candidate["leader"], frozenset(candidate["members"]), boards)
                    if key in attempts:
                        continue
                    paid = tower_options.bill(account, boards, prices, groups, **ways._levers)
                    if paid is None:
                        continue
                    installed, cost = paid
                    if remaining is not None and cost["resets"] > remaining:
                        continue
                    if installed.boards != boards:
                        boards = installed.boards
                        key = (*key[:3], boards)
                        if key in attempts:
                            continue
                    attempts[key] = (candidate, team, cost)

        def score(keys, cap):
            ask = tower_mode.Ask(
                stage, run.targets, cap, ways.min_chance, False, song_distribution.MERGE_KERNEL is not None
            )
            jobs = []
            for i, key in enumerate(keys):
                row, team, _ = attempts[key]
                boards = key[-1]
                bench_key = tuple(b for b in boards if b[0] not in team)
                state = tower_options.thaw(boards)
                if bench_key not in bench_cache:
                    bench_cache[bench_key] = ondemand.bench_at_bloom(
                        ways.assumptions, eng.built["ctx"], state, materials_plan.bench_of(state)
                    )
                fixed = {c: {**v, "dealt": True} for c, v in state.items() if c in team}
                plan = (fixed, bench_cache[bench_key], {})
                jobs.append(
                    (
                        i,
                        row["leader"],
                        tuple(row["members"]),
                        eng.index[key[0]],
                        False,
                        plan,
                        tower_mode.OBJECTIVES,
                        ask,
                    )
                )
            found = []
            for i, (figs, why) in tower_mode.figures_of(eng, jobs, ways.cancel).items():
                key = keys[i]
                row, _, cost = attempts[key]
                if figs is None:
                    tower_options.warn_team(stage, f"{key[0]} {row['leader']}: {why}")
                    continue
                for obj, fig in figs.items():
                    if fig["reach"] is None:
                        continue
                    at = run.add(row, eng.charts[eng.index[key[0]]], obj, fig, part.assumptions, cap=cap)
                    made = run.rows[at]
                    if made["tower"]["can_start"]:
                        found.append((key, made, cost))
            return found

        # Keep a sample at each cost for each lineup, including its cheapest and most
        # developed boards. The route retains its full planned layouts separately.
        by_team: dict[tuple, list[tuple]] = {}
        for key in attempts:
            by_team.setdefault(key[:3], []).append(key)
        sample: list[tuple] = []
        for group in by_team.values():

            def cost_order(k):
                cost = attempts[k][2]
                return cost["resets"], sum(max(0, v) for v in cost["materials"].values()), cost["connect"]

            ordered = sorted(group, key=cost_order)
            sample.extend(dict.fromkeys(ordered[round(i * (len(ordered) - 1) / 7)] for i in range(8)))
        coarse = score(sample, tower_mode.COARSE)
        able = [s for s in coarse if s[1]["tower"]["chance"] >= ways.min_chance - tower_options.COARSE_ERROR]

        def price(s):
            _, row, cost = s
            return cost["resets"], sum(cost["materials"].values()), cost["connect"], -row["tower"]["chance"]

        keys = dict.fromkeys(k for k, _, _ in sorted(able, key=price)[:3])
        if account.team:
            least_edits = sorted(
                able,
                key=lambda s: (
                    tower_options.card_changes(account.team, (s[1]["leader"], s[1]["members"])),
                    price(s),
                ),
            )
            keys.update(dict.fromkeys(k for k, _, _ in least_edits[:2]))
        keys.update(
            dict.fromkeys(k for k, _, _ in sorted(coarse, key=lambda s: -s[1]["tower"]["chance"])[:2])
        )
        fine = score(list(keys), tower_mode.FINE)
        # A layout that costs more at its source can cost less from another route branch.
        out = {}
        for key, made, _ in fine:
            boards = key[-1]
            row = {**made, **tower_options.stated(made, tower_options.thaw(boards))}
            out[ways._option(stage, row, boards)] = row
        return out
