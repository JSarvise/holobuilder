"""Screen bonus-member substitutions for several stages together on their actual charts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from itertools import batched
from threading import Event

import materials_plan
import ondemand

from hbuilder.domain.card import Card
from hbuilder.domain.live_tower import Stage
from hbuilder.solver.parallel_refine import evaluate

# A climb settles in two to four rounds; the limit only bounds one that keeps finding a little more.
CLIMB_ROUNDS = 6

type Roster = tuple[str, tuple[str, ...]]
type Play = tuple[Stage, str, Roster]
type Ratings = dict[Play, tuple[float, float]]


def _judge(item: tuple, local: tuple | None = None) -> tuple:
    chunk, *generation = item
    leaf, by_id, tree, budget, stop = materials_plan._leaf_side(local, generation[0] if generation else None)
    contexts = {}
    found = []
    for i, play, (leader, members), at in chunk:
        if stop and stop():
            break
        if play not in contexts:
            contexts[play] = ondemand.with_play(leaf, play)
        pair = evaluate(contexts[play], by_id, tree, budget, (leader, members, (at,), False, "both"))
        found.append((i, pair))
    return tuple(found)


def _rated(engine, play: tuple, entries: Iterable[Play], cancel: Event) -> dict[Play, tuple[float, float]]:
    entries = list(dict.fromkeys(entries))
    jobs = [
        (i, (*play, stage.formation) if stage.formation else play, roster, engine.index[chart])
        for i, (stage, chart, roster) in enumerate(entries)
    ]
    chunks = [(group,) for group in batched(jobs, 12)]
    scores = {
        entries[i]: pair
        for group in materials_plan.dispatch(engine.pool, chunks, cancel, task=_judge)
        for i, pair in group
    }
    if cancel.is_set():
        raise ondemand.Cancelled()
    return scores


def _picks(scores: Mapping[Play, tuple[float, float]], count: int) -> list[Play]:
    # A ceiling much higher than the mean can signal a lineup that relies on rare skill rolls.
    # Use this only to order candidates. The route checks the actual score distribution.
    return list(
        dict.fromkeys(
            k
            for weight in (0.5, 0.0, 1.0)
            for k in sorted(
                scores,
                key=lambda k: (-(scores[k][0] - weight * (scores[k][1] - scores[k][0])), k[1:]),
            )[:count]
        )
    )


def shortlist(engine, play: tuple, entries: Sequence[Play], cancel: Event, cache: Ratings) -> set[Play]:
    by_stage: dict[Stage, dict] = {}
    by_bonus: dict[tuple[Stage, int], dict] = {}
    missing = [k for k in entries if k not in cache]
    if missing:
        cache.update(_rated(engine, play, missing, cancel))
    for k in entries:
        pair = cache[k]
        by_stage.setdefault(k[0], {})[k] = pair
        stage, _, (_, members) = k
        bonus = stage.team_permil("chr-" + m.split("-")[1] for m in members)
        by_bonus.setdefault((stage, bonus), {})[k] = pair
    kept = {k for scores in by_stage.values() for k in _picks(scores, 2)}
    # A weaker song score at a higher bonus may be the only way through the Unit Score gate.
    kept.update(min(group, key=lambda k: (-group[k][0], k[1:])) for group in by_bonus.values())
    return kept


def _featured(pool: Iterable[Card]) -> dict[str, list[Card]]:
    strongest: dict[str, list[Card]] = {}
    for card in sorted(pool, key=lambda c: (-c.stats.total(), c.id)):
        per = strongest.setdefault("chr-" + card.id.split("-")[1], [])
        if len(per) < 2:
            per.append(card)
    return strongest


def neighbours(engine, play: tuple, best: Sequence[Play], filters, cancel: Event) -> dict[int, set[Roster]]:
    """Climb from the plays `best`, each on its own chart: one member or the leader at a time, from
    the best of all that has been scored, until no change improves it. The teams it went through,
    by stage."""
    pool, usable = ondemand.candidates(engine.reps, filters)
    leaders = ondemand.matching_leaders(usable, filters)
    required = set(filters.require)
    frontier = list(dict.fromkeys(best))
    out: dict[int, set[Roster]] = {}
    grouped: dict[Stage, dict] = {}
    climbed: set[Play] = set()
    for _ in range(CLIMB_ROUNDS):
        edits: list[Play] = []
        for stage, chart, (leader, members) in frontier:
            edits.append((stage, chart, (leader, members)))
            cast = {engine.by_id[m].member for m in members}
            for old in members:
                if old in required:
                    continue
                used = cast - {engine.by_id[old].member}
                if filters.no_leader_overlap:
                    used.add(engine.by_id[leader].member)
                for card in pool:
                    if card.id != old and card.member not in used:
                        team = (leader, tuple(sorted(card.id if m == old else m for m in members)))
                        edits.append((stage, chart, team))
            for c in leaders:
                if c.member in cast and filters.no_leader_overlap:
                    continue
                edits.append((stage, chart, (c.id, members)))
        climbed.update(frontier)
        fresh = [e for e in edits if e not in grouped.get(e[0], ())]
        for k, pair in _rated(engine, play, fresh, cancel).items():
            grouped.setdefault(k[0], {})[k] = pair
        tops = [k for scores in grouped.values() for k in _picks(scores, 1)]
        for stage, _, roster in tops:
            out.setdefault(stage.number, set()).add(roster)
        frontier = [k for k in tops if k not in climbed]
        if not frontier:
            break
    return out


def strengthen(
    engine,
    play: tuple,
    stages: Sequence[Stage],
    charts: Mapping,
    teams: Iterable[Roster],
    filters,
    cancel: Event,
) -> dict[int, set[Roster]]:
    """Better teams for `stages`, from those that did best on any stage of the route.

    Stages with the same bonus members often share their best team, and the one found where the
    search insisted may be better than a stage's own. So every team is tried on every chart of every
    stage, and the local changes start from the best of them there."""
    teams = list(dict.fromkeys(teams))
    entries = [
        (stage, chart, roster)
        for stage in stages
        for keys in charts[stage.number].values()
        for chart in keys
        for roster in teams
    ]
    by_stage: dict[Stage, dict] = {}
    for k, pair in _rated(engine, play, entries, cancel).items():
        by_stage.setdefault(k[0], {})[k] = pair
    starts = [k for scores in by_stage.values() for k in _picks(scores, 1)]
    out = neighbours(engine, play, starts, filters, cancel)
    for stage, _, roster in starts:
        out.setdefault(stage.number, set()).add(roster)
    return out


def _moves(rosters: Sequence[Roster], candidates: Sequence, stage: Stage, engine, filters) -> set[Roster]:
    found = set()
    bonus = set(stage.bonus_chr_ids)
    for leader, members in rosters:
        cast = {engine.by_id[m].member for m in members}
        for card in candidates:
            if card.member in cast or (
                filters.no_leader_overlap and card.member == engine.by_id[leader].member
            ):
                continue
            for old in members:
                if old not in filters.require and "chr-" + old.split("-")[1] not in bonus:
                    found.add((leader, tuple(sorted(card.id if m == old else m for m in members))))
    return found


def specialists(
    engine: ondemand.Engine,
    stages: Sequence[Stage],
    charts: Mapping,
    filters: ondemand.Filters,
    play: tuple,
    anchors: Sequence[Roster],
    cancel: Event,
) -> dict[int, set[Roster]]:
    """Keep promising lineups at each attainable number of featured members.

    Every promotion replaces one non-featured member. Score the alternatives on one
    available chart per stage and keep the best by expectation and by ceiling for the
    next swap. The route subsequently checks actual Unit Score and score laws on its songs.
    """
    pool, _ = ondemand.candidates(engine.reps, filters)
    strongest = _featured(pool)
    stages = [s for s in stages if charts[s.number]]
    out: dict[int, set[Roster]] = {s.number: set() for s in stages}
    frontier = {s.number: list(anchors) for s in stages}
    candidates = {s.number: [c for ch in s.bonus_chr_ids for c in strongest.get(ch, ())] for s in stages}
    at = {
        s.number: max(
            (keys[0] for keys in charts[s.number].values()),
            key=lambda k: engine.charts[engine.index[k]].difficulty_level,
        )
        for s in stages
    }
    while any(frontier.values()):
        items = (
            (s, at[s.number], roster)
            for s in stages
            for roster in sorted(_moves(frontier[s.number], candidates[s.number], s, engine, filters))
        )
        values: dict[int, list[tuple[tuple[float, float], Roster]]] = {s.number: [] for s in stages}
        for (stage, _, roster), scores in _rated(engine, play, items, cancel).items():
            values[stage.number].append((scores, roster))
        for n, rows in values.items():
            winners = (
                [max(rows, key=lambda x: (x[0][j], x[0][1 - j], x[1]))[1] for j in (0, 1)] if rows else []
            )
            frontier[n] = list(dict.fromkeys(winners))
            out[n].update(frontier[n])
    return out
