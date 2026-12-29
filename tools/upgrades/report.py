"""The engine's raw figures (`engine.Run.doc`) turned into gains: per objective and action, how
much the account's best score rises and where. Standard library only.

A gain has two parts, each clipped at 0:

- the account part: the base #1 team re-scored with the action (`unchanged` row 0) over the base,
  less the common Power-Up every new 5-star gives (`power_up_common_pct`, shown apart). For a new
  card that does not play, it is what the card adds from outside the team: its Connect socket;
- the team part: the best team with the card over the best team without it (`candidates`). For a
  bloom, a base row that already plays the card is a team with the card: re-scored with the bloom it
  can overtake the base #1, and that rise is the bloom's team part, not lost between the two parts.

Account and team parts add up to the best score the action reaches (any row, any swap) over the
base, once: row 0 is the account part's, every other team the team part's.

For account results with a wallet pass the numbers above all come from that pass.
The screen chooses proposals, never a fallback score. Older results confirmed only
a leader gain on one song through the materials plan, whatever its size: its team
part is the plan's (`plan.team_pct`). The best member team is kept apart from the best leader team,
and the gain is the larger of the confirmed leader's and the member's. Without a plan figure, or
with one that does not confirm it, the member team counts, or else only the account part; the page
shows where the figure comes from (`where`) with the leader team the screen proposed kept apart
(`leader_team`). With unlimited materials (the maxed base, `leader_plan` false) the screen already
scores every team on its best boards: a leader gain counts as screened (`UNLIMITED`).

The team part is measured from the best team without the card, never from below the base, so the
parts never add up to more than the score the action reaches over the base (`team_part`).
"""

from __future__ import annotations

import math

# where a gain comes from
LEADER = "leader"
LEADER_MEMBER = "leader_member"
MEMBER = "member"
CONNECT = "connect"  # the card does not play: the account part (its Connect socket)
FIRST_TEAM = "first_team"  # a bloom of a card the base #1 already plays
POWER_UP = "power_up"  # nothing but the common Power-Up
NONE = "none"

# a leader gain's standing on one song
CONFIRMED = "confirmed"  # the materials plan confirms it
NOT_CONFIRMED = "not_confirmed"  # the plan was asked and does not confirm it
UNCHECKED = "unchecked"  # not among the leaders the plan was asked about
COMMON_SETUP = "common_setup"  # In general: measured on the common setup, no plan
UNLIMITED = "unlimited"  # unlimited materials: the screen's boards are the plan's, nothing to confirm


def where_of(slot: str) -> tuple[str, int | None]:
    """(where, slot number from 1) of a swap's slot code (`L`, `M<i>`, `LM<i>`)."""
    if slot == "L":
        return LEADER, None
    if slot.startswith("LM"):
        return LEADER_MEMBER, int(slot[2:]) + 1
    return MEMBER, int(slot[1:]) + 1


def plays(kind: str, card: str, row: list) -> bool:
    """Whether a base row (`[leader, members, ...]`) already plays the card of a bloom."""
    return kind == "bloom" and (row[0] == card or card in row[1])


def candidates(kind: str, card: str, rows: list, unchanged: list, swaps: list) -> tuple[float, list[list]]:
    """(the best team without the card, every team with it) of one variant on one objective.

    Without the card: the unchanged rows re-scored with the action, row 0 always among them (its
    rise is the account part). With the card: the swaps (`[value, base row, slot, leader,
    members]`), then, for a bloom, every other unchanged row that plays the card, written as a swap
    of its own row (slot `L` if the card leads it, else `M<i>` at its place in the sorted members).
    A team in both lists is counted once: the swap comes first and wins a tie."""
    ref: list[float] = []
    with_card = [list(w) for w in swaps]
    for i, v in unchanged:
        i = int(i)
        if i == 0 or i >= len(rows) or not plays(kind, card, rows[i]):
            ref.append(v)
            continue
        leader, members = rows[i][0], sorted(rows[i][1])
        slot = "L" if leader == card else f"M{members.index(card)}"
        with_card.append([v, i, slot, leader, members])
    return (max(ref) if ref else -math.inf), with_card


def team_part(with_card: float, without: float, base: float) -> float:
    """The team part of a gain in points: the best team with the card over the best team without
    it, never measured from below the base. When every team without the card falls under the base
    the fall is the account part's (clipped at 0), and the two parts still add up to no more than
    the best score the action reaches over the base."""
    return max(0.0, with_card - max(without, base))


def best(with_card: list[list], slots: str = "") -> list | None:
    """The best team with the card, of slots starting with `slots` (`M`: a member, `L`: the card
    leads); the first of equal ones."""
    got = [w for w in with_card if str(w[2]).startswith(slots)] if slots else with_card
    return max(got, key=lambda w: w[0]) if got else None


MEMBER_CHOICES = 2


def role(card: str, leader: str, members: list) -> str:
    """A swap's actual roles can differ from its slot code for a standing bloom."""
    return ("L" if card == leader else "") + ("M" if card in members else "")


def role_limit(key: str) -> int:
    return MEMBER_CHOICES if "M" in key else 1


def contenders(name: str, base: dict, scr: dict, song: bool) -> list[list]:
    """Keep the strongest distinct teams per role, including losses on the screen."""
    kind, card = name.split(":", 1)
    side = scr["unchanged" if song else "common_unchanged"]
    swaps = scr["best_swaps" if song else "common_swaps"]
    _, rows = candidates(kind, card, base["rows"], side, swaps)
    counts: dict[str, int] = {}
    seen: set[tuple] = set()
    result = []
    for row in sorted(rows, key=lambda x: -x[0]):
        lead, members = row[3:5]
        key = (lead, tuple(members))
        kind_key = role(card, lead, members)
        if key not in seen and counts.get(kind_key, 0) < role_limit(kind_key):
            counts[kind_key] = counts.get(kind_key, 0) + 1
            result.append(row)
            seen.add(key)
    return result


def role_of(card: str, original: list, roster: list) -> tuple[str, int | None]:
    leader, members = roster
    if card in members:
        before = original[1]
        replaced = [i for i, c in enumerate(before) if c not in members]
        incoming = sorted(c for c in members if c not in before)
        slot = before.index(card) if card in before else replaced[incoming.index(card)]
        return (LEADER_MEMBER if leader == card else MEMBER), slot + 1
    return (LEADER if card == leader else CONNECT), None


def plan_error(plan: dict, key: str, name: str) -> str | None:
    issue = (
        plan.get("error")
        or plan.get("selection_errors", {}).get(key)
        or plan.get("failures", {}).get(key, {}).get(name)
    )
    if issue:
        return issue
    # Older results used an action-wide error. A complete other selection is independent.
    cards = plan.get("cards", {})
    return None if name in cards.get(key, {}) else cards.get("errors", {}).get(name)


def wallet_action(
    rec: dict, base: dict, scr: dict, rows: list, song: bool, threshold: float, pu_score: float
) -> None:
    """Compare the planned alternatives and the original team on the same simulated account.

    The last row is the original team after the action. Its gain is the account
    part. A replacement gets only what beats both that team and the original
    plan. A losing proposal is recorded separately and never returned as a win.
    """
    b = base["plan_best"]
    first = base["plan_team"]
    full = scr.get("full")
    rec["checked"] = scr.get("checked") or ("full" if full else "swap")
    if full and full[2] > max(r[2] for r in rows):
        rows = [*rows[:-1], full] if full[:2] == first else [full, *rows]
    kind, card = rec["kind"], rec["card"]
    proposals = contenders(f"{kind}:{card}", base, scr, song)
    # A reordering that does not play the acquired card may still be best.
    # Treat that as an account effect and keep the actual winning roster.
    off = [r for r in rows[:-1] if r[0] != card and card not in r[1]]
    same = max([rows[-1], *off], key=lambda r: r[2])
    unchanged = same[2]
    selected = max((r for r in rows[:-1] if r not in off), key=lambda row: row[2], default=None)
    score = max(unchanged, selected[2]) if selected else unchanged
    team = team_part(score, unchanged, b)
    account = max(0.0, unchanged - b)
    pu = min(account, max(0.0, pu_score - b)) if kind == "new" else 0.0
    rest = account - pu
    points = scr.get("plan_points", pu_score) - pu_score
    rank = min(rest, max(0.0, points))
    plays_first = plays(kind, card, first)
    placements = scr.get("plan_details", {})
    original_key = "/".join([same[0], *sorted(same[1])])
    donor = placements.get(original_key, {}).get("connect")
    # A re-plan can improve the deal without using the new card at all.
    connect = 0.0 if plays_first or (not donor and (original_key in placements or not team)) else rest - rank
    where = (
        FIRST_TEAM
        if plays_first and rest
        else CONNECT
        if connect
        else "rank"
        if rank
        else POWER_UP
        if pu
        else NONE
    )
    slot = None
    roster = same[:2] if same != rows[-1] and unchanged > b else None
    if team and selected:
        roster = selected[:2]
        proposal = next((p for p in proposals if p[3:5] == roster), None)
        where, slot = role_of(card, first, roster)
        if proposal and "starting" not in base:
            rec["from_base_row"] = int(proposal[1]) + 1
            if (where == LEADER_MEMBER) == str(proposal[2]).startswith("LM"):
                where, slot = where_of(proposal[2])
    total = max(0.0, score - b)
    info = dict(
        base=b,
        unchanged=unchanged,
        with_card=score,
        team_pct=100 * team / b,
        total_pct=100 * (score - b) / b,
        confirmed=bool(total and (team or not selected)),
    )
    if selected:
        info.update(
            candidate=selected[2],
            candidate_pct=100 * (selected[2] - b) / b,
            vs_unchanged_pct=100 * (selected[2] / unchanged - 1) if unchanged else None,
        )
    if where in (LEADER, LEADER_MEMBER):
        rec["leader"] = CONFIRMED
    rec.update(
        account_pct=100 * account / b,
        power_up_pct=100 * pu / b,
        rest_pct=100 * rest / b,
        team_pct=100 * team / b,
        total_pct=100 * total / b,
        own_pct=100 * (total - pu) / b,
        team_gain=(total if where == FIRST_TEAM else team) / b >= threshold,
        team=roster,
        where=where,
        slot=slot,
        gain_pct=100 * (total - pu) / b,
        gain_with_power_up_pct=100 * total / b,
        connect_pct=100 * connect / b,
        replan_pct=100 * (0 if plays_first else rest - rank - connect) / b,
        points_pct=100 * points / b,
        rank_pct=100 * rank / b,
        plan=info,
    )


def describe(rec: dict, base: dict, scr: dict, ranks: dict) -> None:
    """Attach the winning roster after confirmation and any fallback to the member."""
    first = base["rows"][0][:2]
    planned = rec.get("leader") == CONFIRMED and rec["where"] in (LEADER, LEADER_MEMBER)
    before = base.get("plan_team", first) if planned else first
    if base.get("wallet"):
        before = base["plan_team"]
    leader, members = rec.get("team") or before
    card = rec["card"]
    details = scr.get("plan_details" if base.get("wallet") else "details", {})
    info = details.get("/".join([leader, *sorted(members)]), {})
    connect = scr.get("plan_connect") if planned and not base.get("wallet") else info.get("connect")
    slot = (
        "leader"
        if leader == card
        else f"member:{members.index(card)}"
        if card in members
        else "connect"
        if connect
        else None
    )
    rec.update(
        before=dict(leader=before[0], members=before[1]),
        after=dict(leader=leader, members=members, slot=slot),
        focus=info.get("focus", "mixed"),
        connect=connect,
    )
    if rec["focus"] == "mixed":
        rec["focus_status"] = "UNKNOWN"
    ids = {card, leader, *members, before[0], *before[1]}
    people = {"chr-" + cid.split("-")[1] for cid in ids if "-" in cid}
    if connect:
        people.add(connect["holomem"])
    rec["rank"] = {cid: data for cid, data in {**ranks, **scr.get("rank", {})}.items() if cid in people}


def replacements(rec: dict) -> dict:
    before, after = rec["before"], rec["after"]
    return dict(
        leader=before["leader"] if before["leader"] != after["leader"] else None,
        members=[member for member in before["members"] if member not in after["members"]],
        connect=(rec.get("connect") or {}).get("displaced"),
    )


def absolute(rec: dict, base: float, provisional: bool) -> None:
    """Describe the change from the actual winning roster, independent of display order."""
    after = rec["after"]
    card = rec["card"]
    donor = rec.get("connect") or {}
    where = rec["where"]
    if card == after["leader"]:
        position = LEADER_MEMBER if card in after["members"] else LEADER
    elif card in after["members"]:
        position = MEMBER
    elif donor and rec.get("connect_pct", 0) > 0:
        position = CONNECT
    elif rec.get("rank_pct", 0) > 0:
        position = "rank"
    elif rec.get("replan_pct", 0) > 0:
        position = "replan"
    elif rec.get("power_up_pct", 0) > 0:
        position = POWER_UP
    else:
        position = NONE if where == CONNECT else where
    score = rec.get("plan", {}).get("with_card")
    if score is None or not math.isclose(
        max(0.0, score - base), base * rec["gain_with_power_up_pct"] / 100, abs_tol=1e-8
    ):
        score = base + base * rec["gain_with_power_up_pct"] / 100
        if abs(score - round(score)) < 1e-8:
            score = round(score)
    score = max(base, score)
    rec.update(
        status="provisional" if provisional else "confirmed",
        unit="score",
        before_points=base,
        after_points=score,
        gain_points=score - base,
        role=position,
        replaces=replacements(rec),
    )


def publish(
    out: dict, objective: dict, name: str, rec: dict, base: dict, scr: dict, raw: dict, collection: dict
) -> None:
    """Apply the focus to the winning team and list each matching action once."""
    cid, kind = rec["card"], rec["kind"]
    describe(rec, base, scr, raw.get("rank", {}))
    absolute(rec, objective["base"], bool(raw.get("provisional")) or rec.get("checked") == "opening")
    if rec.get("checked") == "opening":
        if "leader" in rec:
            rec["leader"] = UNCHECKED
        rec["plan"]["confirmed"] = False
    if raw.get("focus") and rec["focus"] != raw["focus"]:
        return
    objective["actions"][name] = rec
    if name not in out["actions"]:
        info: dict = {"card": cid, "kind": kind}
        if kind == "bloom":
            change = (raw.get("bloom_changes") or {}).get(cid)
            if change is None:  # results kept before the engine named the change
                st = (collection.get("cards") or {}).get(cid)
                st = st if isinstance(st, dict) else {}
                bloom = st.get("bloom") if isinstance(st.get("bloom"), int) else None
                change = {
                    "from": bloom,
                    "to": None if bloom is None else bloom + 1,
                    "level": st.get("level"),
                }
            info["bloom"] = [change["from"], change["to"]]
            info["level"] = change["level"]
        out["actions"][name] = info


def evaluate(raw: dict, objectives: list[dict], threshold: float, collection: dict) -> dict:
    """Per objective and variant: the base, the raw figures of the screen, the clipped parts and
    where the gain comes from."""
    out: dict = {"objectives": {}, "actions": {}}
    pu_fixed = raw.get("fixed_power_up", False)
    leader_plan = raw.get("leader_plan", True)
    for o in objectives:
        key = o["key"]
        d = raw["difficulties"].get(o["difficulty"])
        if not d or key not in d.get("bases", {}):
            continue
        base = d["bases"][key]
        song = bool(o["song"])
        if song:
            b = max(base["screen_values"])
            pu_ref = base["screen_values"][0]
        else:
            b = max(base["common_values"])
            pu_ref = base["common_values"][base["common_head"].index(0)]
        pu_abs = 0.0 if pu_fixed else max(0.0, d.get("pu_control", {}).get(key, pu_ref) - pu_ref)
        first = base["rows"][0]
        screen_base = b
        wallet = base.get("wallet")
        if wallet and base.get("plan_best"):
            b = pu_ref = base["plan_best"]
            first = [*base["plan_team"], b]
            pu_abs = max(0.0, base.get("plan_pu", b) - b)
        o_rec: dict = {
            "key": key,
            "song": o["song"],
            "difficulty": o["difficulty"],
            "objective": o["objective"],
            "base": b,
            "base_served": first[2],
            "base_team": [first[0], first[1]],
            "power_up_common_pct": 100 * pu_abs / b,
            "power_up": {"account": d.get("power_up"), "with_one_5": d.get("power_up_with_one")},
            "actions": {},
        }
        if raw.get("provisional") and "plan_focus" in base:
            # Show the real reference while the gain is still an estimate.
            o_rec.update(base=base["plan_best"], base_served=base["plan_best"], base_team=base["plan_team"])
        if "starting" in base:
            o_rec["given_team"] = base["starting"]
            o_rec["given_score"] = base.get("given_score", b)
            o_rec["free_pct"] = 100 * (b / o_rec["given_score"] - 1) if o_rec["given_score"] else 0
        if "songs" in base:
            o_rec["songs"] = base["songs"]
        plan = d.get("plan", {})
        picks = d.get("confirm", {}).get(key, {})
        for name, r in d.get("variants", {}).items():
            kind, cid = name.split(":", 1)
            if "error" in r:
                o_rec["actions"][name] = {"error": r["error"], "kind": kind, "card": cid}
                continue
            scr = r["objectives"].get(key)
            if scr is None:
                continue
            side = scr["unchanged"] if song else scr["common_unchanged"]
            unchanged = dict((int(i), v) for i, v in side)
            swaps = scr["best_swaps"] if song else scr["common_swaps"]
            u1 = unchanged.get(0, float("nan"))
            u_max = max(unchanged.values())
            u_ref, with_card = candidates(kind, cid, base["rows"], side, swaps)
            top = best(with_card)
            reached = max(u_max, top[0] if top else -math.inf)
            rec: dict = {
                "kind": kind,
                "card": cid,
                "power_up": r["power_up"],
                "raw": {
                    "u1_pct": 100 * (u1 / screen_base - 1),
                    "best_unchanged_pct": 100 * (u_max / screen_base - 1),
                    "best_swap_pct": 100 * (top[0] / screen_base - 1) if top else None,
                    "s50_pct": 100 * (reached / screen_base - 1),
                },
            }
            if not song:
                order_b = max(base["screen_values"])
                ou = [v for _i, v in scr["unchanged"]]
                ob = scr["best_swaps"][0][0] if scr["best_swaps"] else -math.inf
                rec["raw"]["s50_order_pct"] = 100 * (max(max(ou), ob) / order_b - 1)
                rec["refined"] = scr.get("refined_n")
            if wallet:
                planned = plan.get("cards", {}).get(key, {}).get(name)
                error = plan_error(plan, key, name)
                if (
                    error
                    or not base.get("plan_best")
                    or not planned
                    or any(v is None for _, _, v in planned)
                    or planned[-1][:2] != base["plan_team"]
                    or (kind == "new" and "plan_pu" not in base)
                ):
                    o_rec["actions"][name] = dict(error=error or "no confirmed plan", kind=kind, card=cid)
                    continue
                wallet_action(
                    rec, base, scr, planned, song, threshold, base["plan_pu"] if kind == "new" else b
                )
                publish(out, o_rec, name, rec, base, scr, raw, collection)
                continue
            account = max(0.0, u1 - b)
            team = team_part(top[0], u_ref, b) if top else 0.0
            where = None
            slot = None
            team_ids = None
            if team > 0 and top:
                where, slot = where_of(top[2])
                team_ids = [top[3], top[4]]
                rec["from_base_row"] = int(top[1]) + 1
            pu = pu_abs if kind == "new" else 0.0
            connect = max(0.0, account - pu)
            own = connect + team
            rec.update(
                {
                    "account_pct": 100 * account / b,
                    "power_up_pct": 100 * min(pu, account) / b,
                    "rest_pct": 100 * connect / b,
                    "team_pct": 100 * team / b,
                    "total_pct": 100 * (account + team) / b,
                    "own_pct": 100 * own / b,
                    "team_gain": team / b >= threshold,
                    "team": team_ids,
                }
            )
            plays_first = cid == first[0] or cid in first[1]
            # where the account part comes from, when the team part does not place the card
            account_where = (
                (FIRST_TEAM if kind == "bloom" and plays_first else CONNECT)
                if connect / b >= 1e-5
                else POWER_UP
                if pu > 0
                else NONE
            )
            rec["where"] = where or account_where
            rec["slot"] = slot
            # the best member team, apart from the leader ones: the alternative to a leader the plan
            # does not confirm
            alt = best(with_card, "M") if song else None
            alt_team = team_part(alt[0], u_ref, b) if alt else 0.0
            if song and name in picks:
                pb = [v for _l, _m, v in plan.get("base", {}).get(key, []) if v is not None]
                pc = plan.get("cards", {}).get(key, {}).get(name, [])
                pv = [v for _l, _m, v in pc if v is not None]
                asked_unchanged = len(pc) > 1
                if asked_unchanged and pc[1][2] is None:
                    # the team without the card has no plan figure: no comparison with the base alone
                    rec["plan"] = {"error": "no plan figure for the team without the card"}
                elif pb and pv:
                    base_plan = max(pb)
                    swap_plan = pc[0][2]
                    unch_plan = pc[1][2] if asked_unchanged else None
                    team_plan = max(0.0, swap_plan - max(base_plan, unch_plan or 0.0)) if swap_plan else 0.0
                    rec["plan"] = {
                        "base": base_plan,
                        "with_card": max(pv),
                        "team_pct": 100 * team_plan / base_plan,
                        "total_pct": 100 * (max(pv) / base_plan - 1),
                        "confirmed": team_plan / base_plan >= threshold,
                    }
                else:
                    rec["plan"] = {"error": "no plan figure"}
            # The headline gain. A leader gain in a song counts only through the board plan, whatever
            # its size: with a confirming plan figure the team part is the plan's; otherwise only the
            # account part counts and the per-song figure stays in `leader_no_plan_pct`.
            gain = rec["own_pct"]
            if rec["where"] in (LEADER, LEADER_MEMBER) and song and not leader_plan:
                rec["leader"] = UNCHECKED if raw.get("provisional") else UNLIMITED
            elif rec["where"] in (LEADER, LEADER_MEMBER) and (song or rec["team_gain"]):
                p = rec.get("plan")
                rec["leader"] = (
                    CONFIRMED
                    if p and p.get("confirmed")
                    else NOT_CONFIRMED
                    if p
                    else UNCHECKED
                    if song
                    else COMMON_SETUP
                )
                if song:
                    rec["leader_no_plan_pct"] = rec["own_pct"]
                    confirmed = bool(p and p.get("confirmed"))
                    plan_team = (p.get("team_pct") or 0.0) if p and confirmed else 0.0
                    gain = rec["rest_pct"] + plan_team
                    rec["team_gain"] = confirmed
                    if not confirmed or 100 * alt_team / b > plan_team:
                        # the leader does not count, or the member team gains more: keep the
                        # leader team the screen proposed apart from the figure
                        rec["leader_team"] = rec["team"]
                        rec["leader_total_pct"] = rec["total_pct"]
                        if alt_team > 0 and alt:
                            rec["where"], rec["slot"] = where_of(alt[2])
                            rec["team"] = [alt[3], alt[4]]
                            rec["from_base_row"] = int(alt[1]) + 1
                            rec["team_pct"] = 100 * alt_team / b
                            rec["own_pct"] = rec["rest_pct"] + rec["team_pct"]
                            rec["total_pct"] = rec["account_pct"] + rec["team_pct"]
                            rec["team_gain"] = alt_team / b >= threshold
                            gain = rec["own_pct"]
                        else:
                            # the figure is the account part alone: say where that comes from
                            rec["team"] = None
                            rec["slot"] = None
                            rec["where"] = account_where
                            rec["total_pct"] = rec["account_pct"]
            if rec["where"] == FIRST_TEAM:
                rec["team_gain"] = gain / 100 >= threshold
            rec["gain_pct"] = gain
            rec["gain_with_power_up_pct"] = gain + rec["power_up_pct"]
            # the part of the gain that rests on moving Connect cards freely: the account part of a
            # card that does not play in the base #1 (a bloom of a card it plays is that card's own)
            rec["connect_pct"] = rec["rest_pct"] if kind == "new" or not plays_first else 0.0
            # Signed movement of the fixed roster after Power-Up, before adding
            # the donor. Clip the displayed shares to the gain that survives.
            pu_score = d.get("pu_control", {}).get(key, pu_ref) if kind == "new" else pu_ref
            points = scr.get("points_control", pu_score) - pu_score
            rec["points_pct"] = 100 * points / b
            rec["rank_pct"] = min(rec["rest_pct"], max(0.0, rec["points_pct"]))
            rec["connect_pct"] = max(0.0, rec["connect_pct"] - rec["rank_pct"])
            if rec["where"] == CONNECT and rec["rank_pct"] and not rec["connect_pct"]:
                rec["where"] = "rank"
            publish(out, o_rec, name, rec, base, scr, raw, collection)
        out["objectives"][key] = o_rec
    return out


def ranked(o_rec: dict) -> list[tuple[str, dict]]:
    acts = [(n, r) for n, r in o_rec["actions"].items() if "error" not in r]
    return sorted(acts, key=lambda x: (-x[1]["gain_pct"], -x[1]["own_pct"], x[0]))
