"""«My team»: Upgrades on a team the player gives, and the before / after of every action. Standard
library only: the web server parses a request with it, the engine and the report use it.

A request supplies a starting roster. Fill any empty positions through the
Optimizer, then compare the best legal distributions of those cards on both
sides of a purchase. Only a new card enlarges that set.

`canonical` writes a team in one form (members sorted by id, empty slots last, the locks renumbered
with them): the cache key of a team and the engine's job come from it, so two requests for the same
team share a result. A team with no card given is no team (None): the default search.

`contract` adds to each action of a result its team before and after the action and where the
card enters (`before`, `after`), in either mode.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Iterable, Mapping

SLOTS = 6  # the leader and five members
MEMBERS = 5
CARD_ID = re.compile(r"^card-\d{5}-\d-[a-z]+-\d{4}-\d{2}$")
LEADER_SLOT = 0


class TeamError(ValueError):
    """A team no request can hold."""


def holomem(card: str) -> str:
    """The holomem of a card id (`card-00006-5-...` -> `chr-00006`)."""
    return "chr-" + card.split("-")[1]


def canonical(raw: object) -> dict | None:
    """The team of a request in its one form, or None for no team (absent, or no card given).
    Raises TeamError on a team no request can hold: not the contract's shape, a card id that is
    not one, a card twice among the members, two members of one holomem, a lock on an empty or an
    unknown slot."""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise TeamError("team: not JSON") from None
        if raw is None:
            return None
    if not isinstance(raw, Mapping):
        raise TeamError("team: an object {leader, members, locked}")
    unknown = set(raw) - {"leader", "members", "locked"}
    if unknown:
        raise TeamError(f"team: unknown fields {sorted(unknown)}")
    leader = raw.get("leader")
    members = raw.get("members", [None] * MEMBERS)
    locked = raw.get("locked") or []
    if leader is not None and not isinstance(leader, str):
        raise TeamError("team: the leader is a card id or null")
    if not isinstance(members, list) or len(members) != MEMBERS:
        raise TeamError(f"team: members is a list of {MEMBERS} card ids or nulls")
    if not isinstance(locked, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) for i in locked
    ):
        raise TeamError("team: locked is a list of slot numbers (0 = leader, 1-5 = members)")
    leader = leader or None
    given: list[str] = []
    for m in members:
        if m is not None and not isinstance(m, str):
            raise TeamError("team: a member is a card id or null")
        if m:
            given.append(m)
    for c in ([leader] if leader else []) + given:
        if not CARD_ID.match(c):
            raise TeamError(f"team: {c!r} is not a card id")
    if len(set(given)) != len(given):
        raise TeamError("team: a card is twice among the members")
    chrs = [holomem(m) for m in given]
    if len(set(chrs)) != len(chrs):
        raise TeamError("team: two members of one holomem (a team's five members are five holomems)")
    slots = [leader, *members]
    for i in locked:
        if not 0 <= i < SLOTS:
            raise TeamError(f"team: no slot {i} (0 = leader, 1-5 = members)")
        if not slots[i]:
            raise TeamError(f"team: slot {i} is locked but empty")
    if leader is None and not given:
        return None
    locked_members = {slots[i] for i in locked if i != LEADER_SLOT}
    order = sorted(given)
    return {
        "leader": leader,
        "members": [*order, *([None] * (MEMBERS - len(order)))],
        "locked": sorted(
            ([LEADER_SLOT] if LEADER_SLOT in locked else []) + [1 + order.index(m) for m in locked_members]
        ),
    }


def given(team: Mapping) -> list[str]:
    """The members a team gives, in its order."""
    return [m for m in team["members"] if m]


def full(team: Mapping) -> bool:
    """Every slot has a starting card."""
    return bool(team["leader"]) and len(given(team)) == MEMBERS


def locked_cards(team: Mapping) -> tuple[str | None, set[str]]:
    """(the locked leader or None, the locked members)."""
    lead = team["leader"] if LEADER_SLOT in team["locked"] else None
    return lead, {team["members"][i - 1] for i in team["locked"] if i != LEADER_SLOT}


def filters(team: Mapping | None) -> dict:
    """The base search's filters (`ondemand.parse_filters`): the given leader leads, the given
    members are members. None: no filter, the default search."""
    if not team:
        return {}
    out: dict = {}
    if team["leader"]:
        out["leader_card"] = team["leader"]
    if given(team):
        out["require"] = given(team)
    return out


def allows(team: Mapping | None, leader: str, members: Iterable[str]) -> bool:
    """Whether an action may reach this team: the locked leader still leads, every locked member
    is still a member."""
    if not team:
        return True
    lead, kept = locked_cards(team)
    if lead is not None and leader != lead:
        return False
    return kept <= set(members)


def formations(start: list, locks: Mapping, extra: str | None = None) -> list[list]:
    """Legal outfits and member sets. Prefer the original roster on ties.

    The outfit may also play. No two members can be the same holomem.
    """
    leader, members = start
    ids = list(dict.fromkeys([leader, *members, *([extra] if extra else [])]))
    result = [start]
    for group in itertools.combinations(sorted(ids), MEMBERS):
        if len({holomem(c) for c in group}) != MEMBERS:
            continue
        for lead in ids:
            row = [lead, list(group)]
            if row != start and allows(locks, lead, group):
                result.append(row)
    return result


def on_reps(team: Mapping, dominated: Iterable[tuple[str, str]]) -> tuple[dict, dict[str, str]]:
    """The team with each card the engine's pool folds into an equal one (`collapse_pool`: same
    member features) replaced by that one, and the replacements. A card the pool does not hold is
    left as it is: the search then says it is not in the pool."""
    rep = dict(dominated)
    swapped = {c: rep[c] for c in [team["leader"], *given(team)] if c and c in rep}
    if not swapped:
        return dict(team), {}
    lead = team["leader"]
    _lead, kept = locked_cards(team)
    order = sorted(swapped.get(m, m) for m in given(team))
    locked = [LEADER_SLOT] if LEADER_SLOT in team["locked"] else []
    locked += [1 + order.index(swapped.get(m, m)) for m in kept]
    out = {
        "leader": swapped.get(lead, lead) if lead else None,
        "members": [*order, *([None] * (MEMBERS - len(order)))],
        "locked": sorted(locked),
    }
    return out, swapped


# --------------------------------------------------------------------------- before / after


def _aligned(before: list[str], after: list[str]) -> list[str]:
    """`after`'s members in `before`'s places: a card in both keeps its place, a card that comes
    in takes the place of one that leaves (in id order)."""
    keep = set(before) & set(after)
    incoming = iter(sorted(c for c in after if c not in keep))
    out = [c if c in keep else next(incoming, None) for c in before]
    return [c for c in out if c is not None] + list(incoming)


def contract(base_team: list, rec: Mapping) -> dict:
    """The `before` and `after` of one action on one objective (`report.evaluate`'s record `rec`):
    the base team, the team after the action with its members in the base's places, and where the
    card enters: `leader`, `member:<i>` (a place of `after.members`, from 0; with the card also
    leading when `after.leader` is it), `connect` (the card does not play: its gain is from outside
    the team) or None (no gain of its own: the common Power-Up, or none)."""
    leader, members = base_team[0], list(base_team[1])
    before = {"leader": leader, "members": members}
    card = rec.get("card")
    team = rec.get("team")
    where = rec.get("where")
    if team:
        a_lead, a_members = team[0], _aligned(members, list(team[1]))
    else:
        a_lead, a_members = leader, list(members)
    slot: str | None
    if team or where == "first_team":
        if card in a_members:
            slot = f"member:{a_members.index(card)}"
        elif card == a_lead:
            slot = "leader"
        else:
            slot = None
    elif where == "connect":
        slot = "connect"
    else:
        slot = None
    return {"before": before, "after": {"leader": a_lead, "members": a_members, "slot": slot}}
