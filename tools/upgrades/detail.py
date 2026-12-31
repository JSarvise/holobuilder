"""Identify the roster, skill focus and physical Connect deal behind a screen or plan."""

from __future__ import annotations

from collections import Counter
from typing import Any

import connect_exact
import row_detail

from hbuilder.domain.gates import resolve_team_gates
from hbuilder.domain.team import Team
from hbuilder.domain.unknown import is_known
from hbuilder.solver import parallel_refine as pr
from upgrades.ranks import character


def focus(team: Team, state: Any) -> str:
    """An active single-stat outfit leads. Otherwise require a majority of stat buffs."""
    votes: Counter[str] = Counter()
    for effect in resolve_team_gates(team, state):
        if effect.gate is not None and not effect.gate.fired:
            continue
        if not is_known(effect.skill.condition) or not is_known(effect.skill.magnitude):
            continue
        stat = effect.skill.effect_type
        if effect.family != "stat_up" or stat not in ("performance", "sense", "technique"):
            continue
        stat = "tech" if stat == "technique" else stat
        if effect.slot_kind == "costume":
            return stat
        if effect.slot_kind.lower() in ("active", "passive"):
            votes[stat] += 1
    return next((s for s, n in votes.items() if 2 * n > votes.total()), "mixed")


def key(leader: str, members: list[str]) -> str:
    return "/".join([leader, *sorted(members)])


def slots(state: dict) -> dict:
    return {cid: row.get("slots") or {} for cid, row in state.items()}


def song_deal(e: Any, obj: dict, team: Team, score: float, *, planned: bool = False) -> dict:
    """Replay only the selected board. Keep no deal unless its score matches exactly."""
    k = e.index[obj["song"]]
    refine: bool | int
    objective = obj["objective"]
    ctx = e.pool.ctx
    if planned:
        # The planner orders its members by position in the pool.
        ids = {c.id for c in team.members}
        members = tuple(c for c in e.reps if c.id in ids)
        team = Team(leader=team.leader, members=members)
        held = e.served_plan(k, team.leader.id, [c.id for c in members], e.assumptions, objective)
        if held is None:
            raise ValueError("the served plan is no longer available")
        if any(v.get("dealt") for v in held[0].values()):
            return {**slots(held[2]), **slots(held[0])}
        ctx = pr.plan_context(ctx, held[0], held[1])
        refine = False
    else:
        served, expected, ceiling = e.served_boards([team], (k,), objective)[0]
        if (ceiling if objective == "max" else expected) != score:
            raise ValueError("the winning board differs from the screen")
        refine, dealt = connect_exact.dealt_level(served)
        if dealt:
            plan = row_detail._dealt_plan(
                dict(e.built, ctx=ctx),
                e.charts[k],
                team.leader.id,
                [c.id for c in team.members],
                refine,
                objective,
            )
            if plan is None:
                raise ValueError("the winning board did not reproduce its Connect cards")
            return {**slots(plan[2]), **slots(plan[0])}
    detail = row_detail.leaf_detail(
        dict(e.built, ctx=ctx),
        team,
        chart=e.charts[k],
        refine=refine,
        max_order=objective == "max",
        panel=False,
    )
    if detail["song_max" if objective == "max" else "song_est"] != score:
        raise ValueError("the winning board did not reproduce its score")
    on_team = slots(detail["board_state"])
    bench = detail.get("bench_slots")
    if bench is None:
        # A captured card whose old socket contributes nothing can be reused on
        # the team. Its former position is not a second placement.
        used = {c for row in on_team.values() for c in row.values()}
        bench = {
            cid: {node: c for node, c in row.items() if c and c not in used}
            for cid, row in (ctx.bench_sockets or {}).items()
            if cid not in on_team
        }
    return {**bench, **on_team}


def placement(card: str, team: Team, deal: dict, before: dict, representatives: dict) -> dict | None:
    return placement_ids(card, [c.id for c in (team.leader, *team.members)], deal, before, representatives)


def placement_ids(
    card: str, roster: list[str], deal: dict, before: dict, representatives: dict
) -> dict | None:
    for cid, sockets in deal.items():
        for node, donor in sockets.items():
            if donor == card:
                displaced = before.get(cid, {}).get(node)
                board_card = next(
                    (item for item in roster if character(item) == cid),
                    representatives.get(cid),
                )
                return dict(
                    holomem=cid,
                    board_card=board_card,
                    node=node,
                    socket=int(node.split("-")[-1]),
                    displaced=displaced if displaced != card else None,
                )
    return None
