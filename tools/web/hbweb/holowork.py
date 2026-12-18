"""The Holowork page: `GET /api/holowork`, the account's slots with a lineup for each free one
and, where the slot offers two colours, whether to start it now or wait for the next change.

Inputs, all read-only: the account snapshot (`account_snapshot_main.json`: the account it
read, its cards with their level and bloom, boards and achievements), that account's Holowork
document (`dumps/holowork_state.<account>.json`, written by
`account_snapshot.write_holowork_state`), what each card's power needs (`PowerInputs`: the
level curve, the captured boards' file and the collection's Memory Bonus and Member Power-Up),
the card parameters read from that account (`dumps/card_params.json`, for the power without
the boards' file), `skilltree.json` (node effects and names, and the Connect range and permil
of the cards in the account's board sockets, which raise the Holowork nodes they cover:
`connect_permil`) and the master tables. A snapshot that names no account, or a missing
Holowork read, is a first-class `available: false` that names the refresh.

Every figure needs its own inputs. Without them it is left out and the missing datum is named:
no lineup without the cards' power and the account's boards, no power or rank for a lineup with
a card of unknown power, no rank without every threshold of the offer's group, no reward a node
can raise without the boards, no milestone without the achievement progress.

Start or wait is weighed until a work started at the next offer change would end, with the
player back at each offer change and when the slot's own work ends, and a new offer of a
two-colour slot as likely in either colour (`hw.P_GOOD`). The end of a work in another slot
brings no new offer to this one, so it does not enter its choice.

Query: `objective` (`green`, `yellow`, `red`, `blue` or a mix such as `green:2,yellow:1`;
green by default).
"""

from __future__ import annotations

import dataclasses
import os
import time
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import board_values

from hbuilder import paths
from hbuilder.domain import holowork as hw
from hbweb import config, inventory

if TYPE_CHECKING:
    from hbuilder.domain.collection import AccountBonuses, StatBasis
    from hbweb.router import Handler

WORK_PATH = paths.HOLODORI / "main_Work.json"
RANK_PATH = paths.HOLODORI / "main_WorkEvaluationRank.json"
MISSION_PROGRESS_PATH = paths.HOLODORI / "main_MissionProgress.json"
SETTING_PATH = paths.HOLODORI / "main_Setting.json"
LANG_WORK_PATH = paths.HOLODORI / "main_LangWork_Eng.json"
LANG_GROUP_PATH = paths.HOLODORI / "main_LangCharacterGrouping_Eng.json"
LANG_BAIT_PATH = paths.HOLODORI / "main_LangParkFishingBait_Eng.json"
WORK_DISPLAY_PATH = paths.HOLODORI / "main_WorkDisplay.json"
# The offer board's area when WorkDisplay names none (the area every account starts in).
DEFAULT_AREA = "area-a01"

# A milestone this close is listed on its own.
NEAR_MILESTONE = 3


def _now_ms() -> int:
    return int(time.time() * 1000)


def _query(h: Handler) -> dict[str, str]:
    raw = h.path.split("?", 1)[1] if "?" in h.path else ""
    return {k: v[-1] for k, v in urllib.parse.parse_qs(raw).items()}


def _setting() -> tuple[int, int]:
    rows = config.read_json(SETTING_PATH) or []
    data = (rows[0].get("data") if rows and isinstance(rows[0], dict) else None) or {}
    reset = int(data.get("resetTimingHour") or hw.DEFAULT_RESET_HOUR)
    interval = int(data.get("workSlotResetIntervalHours") or hw.DEFAULT_INTERVAL_HOURS)
    return reset, interval if 0 < interval <= 24 else hw.DEFAULT_INTERVAL_HOURS


# The game's fifth slot, Fishing, is missing from masters that predate it (no `ls-work-slot-5`,
# no Work rows): its name stands in until the master carries it.
SLOT_FALLBACK = {5: "Fishing"}


def _slot_names() -> dict[int, str]:
    out = {}
    for row in config.read_json(LANG_WORK_PATH) or []:
        d = row.get("data") or {}
        lid = str(d.get("id") or "")
        if lid.startswith("ls-work-slot-") and lid.rsplit("-", 1)[-1].isdigit():
            out[int(lid.rsplit("-", 1)[-1])] = str(d.get("text") or "")
    return out


def _group_names() -> dict[str, str]:
    """{offer group (`gen_1`): the game's English name (`Gen 1`)}, from `la-grp-<group>`."""
    out = {}
    for row in config.read_json(LANG_GROUP_PATH) or []:
        d = row.get("data") or {}
        lid = str(d.get("id") or "")
        if lid.startswith("la-grp-") and d.get("text"):
            out[lid.removeprefix("la-grp-")] = str(d["text"])
    return out


def card_holomem(card_id: str) -> str | None:
    parts = card_id.split("-")
    return f"chr-{parts[1]}" if len(parts) > 2 and parts[0] == "card" else None


@dataclasses.dataclass(frozen=True)
class PowerInputs:
    """What the cards' Holowork power needs besides the snapshot (`hw.card_work_power`)."""

    # card id -> Performance, Technique and Sense at the snapshot's level and bloom, no boards
    stats: Mapping[str, tuple[int, int, int]]
    # card id -> the boards' (flat, rate) with no leader; None without the boards' file
    terms: Mapping[str, tuple[Mapping[str, float], Mapping[str, float]]] | None
    memory_permil: int | None  # the account's Memory Bonus
    power_up_permyriad: int | None  # the account's Member Power-Up
    # why every card's power is only an estimate, as the page says it; empty when it is exact
    estimated: tuple[str, ...] = ()


def card_powers(
    inputs: PowerInputs | None, card_params: list[Mapping[str, Any]], owned: set[str]
) -> tuple[dict[str, float], set[str], list[str]]:
    """Each owned card's power, the cards whose power is approximate, and what is missing.

    With the boards' terms the power is exact, unless `inputs.estimated` says why it is not.
    Without the boards' file it comes from the card's parameters as the server reports them
    (`hw.approximate_card_work_power`), and is marked so. Without the Memory Bonus or the
    Member Power-Up no card has a power."""
    if inputs is None or not inputs.stats:
        return {}, set(), ["Card power: run Refresh."]
    memory, power_up = inputs.memory_permil, inputs.power_up_permyriad
    notes = []
    if memory is None:
        notes.append("Memory Bonus: set the posters in Collection.")
    if power_up is None:
        notes.append("Member Power-Up: set it in Collection.")
    if memory is None or power_up is None:
        return {}, set(), notes
    params = {str(c.get("id")): c for c in card_params}
    out: dict[str, float] = {}
    from_params: set[str] = set()
    for card_id in sorted(owned):
        stats = inputs.stats.get(card_id)
        if stats is None:
            continue
        if inputs.terms is not None:
            terms = inputs.terms.get(card_id)
            if terms is not None:
                out[card_id] = hw.card_work_power(stats, terms[0], terms[1], memory, power_up)
            continue
        reported = [(params.get(card_id) or {}).get(k) for k in ("stat3", "stat4", "stat5")]
        if all(isinstance(v, int) and not isinstance(v, bool) for v in reported):
            out[card_id] = hw.approximate_card_work_power(reported, stats, memory, power_up)  # type: ignore[arg-type]
            from_params.add(card_id)
    if from_params:
        notes.append("Holomem Board file missing: power estimated. Run Refresh.")
    if not out:
        notes.append("Card power: run Refresh.")
        return out, set(), notes
    if inputs.estimated:
        notes.extend(inputs.estimated)
        return out, set(out), notes
    return out, from_params, notes


def build(
    *,
    now_ms: int,
    weights: Mapping[str, float],
    state: Mapping[str, Any] | None,
    offers: Mapping[str, hw.Offer],
    thresholds: Mapping[str, Mapping[str, int]],
    card_params: list[Mapping[str, Any]],
    snapshot: Mapping[str, Any],
    skilltree: Mapping[str, Any],
    mission_rows: list[Mapping[str, Any]],
    reset_hour: int = hw.DEFAULT_RESET_HOUR,
    interval_hours: int = hw.DEFAULT_INTERVAL_HOURS,
    slot_names: Mapping[int, str] | None = None,
    item_names: Mapping[str, str] | None = None,
    group_names: Mapping[str, str] | None = None,
    catalogue: Mapping[str, Mapping[str, Any]] | None = None,
    solve: Any = None,
    power: PowerInputs | None = None,
) -> dict:
    """The page's document. `catalogue` is `data/cards.json` by card id (each member is drawn as
    its card); `solve` is `holowork_plan.assign` (injected for the tests); `power` is what the
    cards' power needs (`card_powers`)."""
    account = snapshot.get("_account")
    if not account:
        return {"available": False, "reason": "The account is not identified yet: run Refresh."}
    if not state:
        return {"available": False, "reason": "No Holowork data yet: run Refresh."}
    if state.get("account") != account:
        return {"available": False, "reason": "The Holowork data is another account's: run Refresh."}
    if not state.get("slots"):
        return {"available": False, "reason": "This account has no Holowork slots yet."}
    slot_names = slot_names or {}
    item_names = item_names or {}
    group_names = group_names or {}
    names = {m["chr"]: m.get("name") or m["chr"] for m in skilltree.get("members") or [] if m.get("chr")}

    # only the parameters read from this account, of cards its snapshot holds
    owned = {str(c.get("card_id")) for c in snapshot.get("cards") or [] if isinstance(c, Mapping)}
    card_params = [c for c in card_params if c.get("account") == account and str(c.get("id")) in owned]
    catalogue = catalogue or {}
    held = {str(c.get("card_id")): c for c in snapshot.get("cards") or [] if isinstance(c, Mapping)}
    power_of_card, approximate, missing = card_powers(power, card_params, owned)
    best: dict[str, tuple[float, str]] = {}
    for card_id, p in power_of_card.items():
        chr_id = card_holomem(card_id)
        if chr_id and p > best.get(chr_id, (-1.0, ""))[0]:
            best[chr_id] = (p, card_id)

    boards = snapshot.get("boards")
    if not isinstance(boards, list):
        missing.append("Holomem Board progress: run Refresh.")
    if not thresholds:
        missing.append(_master_missing(RANK_PATH))
    progress = snapshot.get("missions")
    if not isinstance(progress, list):
        missing.append("Achievement progress: run Refresh.")
    boards_known = isinstance(boards, list)
    plannable = bool(power_of_card) and boards_known

    categories = hw.node_categories(skilltree.get("nodes") or {})
    unlocked: dict[str, list[str]] = {
        b["character_id"]: list(b.get("released_ids") or []) for b in boards or [] if b.get("character_id")
    }
    covers: dict[str, dict[str, list[str]]] = {}
    connect, connect_missing = connect_permil(
        skilltree, boards if boards_known else [], held, set(categories), covers
    )
    missing.extend(connect_missing)
    bonus = {
        chr_id: hw.holomem_bonus(nodes, categories, connect.get(chr_id)) for chr_id, nodes in unlocked.items()
    }

    # only holomems the account owns can work, with or without their card's power read; one
    # without a progress row has finished none
    holomems = {c for c in (card_holomem(cid) for cid in owned) if c}
    milestones = {
        c: m
        for c, m in hw.next_milestones(
            hw.achievement_progress(progress if isinstance(progress, list) else []),
            hw.parse_achievement_thresholds(mission_rows),
        ).items()
        if c in holomems and isinstance(progress, list)
    }
    milestone_units = {c: hw.milestone_value(m, weights) for c, m in milestones.items()}
    # each colour above the last one on, the part of each share it pays: the fifth place never
    # takes it
    last_on = min((w for w in weights.values() if w > 0), default=0.0)
    milestone_guard = {
        colour: {c: hw.milestone_value(m, {colour: w}) for c, m in milestones.items()}
        for colour, w in weights.items()
        if w > last_on
    }

    last_change = hw.last_refresh_ms(now_ms, reset_hour, interval_hours)
    slots: list[dict] = []
    busy: set[str] = set()  # in a slot, at work or waiting to be collected
    working: set[str] = set()
    for raw in state["slots"]:
        offer = offers.get(str(raw.get("work_id") or ""))
        end = int(raw.get("end_time") or 0)
        if end:
            status = "working" if now_ms < end else "finished"
            members = {c for c in (card_holomem(cid) for cid in raw.get("card_ids") or []) if c}
            busy.update(members)
            if status == "working":
                working.update(members)
        elif int(raw.get("last_updated_time") or 0) < last_change:
            status = "stale"
        else:
            status = "free"
        if offer is None and status == "free":
            status = "unknown"
        slots.append({"raw": raw, "offer": offer, "status": status, "end_ms": end or None})

    def member(chr_id: str, card_id: str, offer: hw.Offer | None) -> dict:
        prime = bool(offer and chr_id in offer.bonus_characters)
        cube = bonus.get(chr_id, {}).get("cube", 0) if _pays_cubes(offer) else 0
        paid = _paid_category(offer)
        card, mine = catalogue.get(card_id) or {}, held.get(card_id) or {}
        return {
            "chr": chr_id,
            "name": names.get(chr_id, chr_id),
            "card_id": card_id,
            # the card's power, unrounded; a Prime Member raises the whole team's (`_lineup`)
            "power": power_of_card.get(card_id),
            "estimated": card_id in approximate,
            "prime": prime,
            "cube_permil": cube if boards_known else None,
            # the bonus of the holomem's Holowork nodes on what this offer pays
            "node_permil": bonus.get(chr_id, {}).get(paid, 0) if boards_known and paid else None,
            # the card as the game draws it in a lineup: its art, type, rarity, Bloom and level
            "title": card.get("title"),
            "type": card.get("type"),
            "rarity": card.get("rarity"),
            "level": mine.get("level"),
            "bloom": mine.get("bloom"),
        }

    cubes = cube_equivalents(offers)

    def ranked(o: hw.Offer | None) -> bool:
        return o is not None and _complete(thresholds, o.rank_group)

    free = [s for s in slots if s["status"] == "free" and ranked(s["offer"])] if plannable else []

    def problem(s: dict, planned: hw.Offer) -> Any:
        """The slot planned for `planned`, open to every holomem not at work, with the Prime
        Members of the slot's current offer."""
        current: hw.Offer = s["offer"]
        power = {c: p for c, (p, _cid) in best.items() if c not in busy}
        thr = thresholds[planned.rank_group]
        return _problem(
            int(s["raw"].get("slot") or 0),
            planned,
            power,
            thr,
            weights,
            bonus,
            cubes,
            prime=frozenset(current.bonus_characters),
            prime_permil=current.bonus_permil,
        )

    def lineups() -> dict[int, list[str]] | None:
        problems = [problem(s, s["planned"]) for s in free]
        if not problems:
            return {}
        return solve(problems, milestone_units, milestone_guard) if solve else None

    # Every slot is planned for its own offer, or for its other colour when that colour is
    # possible and worth waiting for (its holomems are kept for it). Waiting is judged with the
    # lineup the slot would get for the other colour from every holomem not at work, the ones the
    # other slots contest included: it does not depend on the plan, so the plan is solved once.
    for s in free:
        s["planned"] = s["offer"]
    waiting = []
    for s in free if solve else []:
        twin = hw.colour_twin(s["offer"], offers)
        if twin is None or not ranked(twin) or _chance(twin) <= 0:
            continue
        number = int(s["raw"].get("slot") or 0)
        alone = (solve([problem(s, twin)], milestone_units, milestone_guard) or {}).get(number, [])
        team = [member(c, best[c][1], s["offer"]) for c in alone]
        pick = (
            _choice(
                now_ms,
                int(s["raw"].get("last_updated_time") or 0),
                s["offer"],
                offers,
                team,
                thresholds,
                bonus,
                weights,
                reset_hour,
                interval_hours,
            )
            if team
            else None
        )
        if pick and pick["advice"] == "wait" and pick["other"] > pick["here"]:
            waiting.append(s)
    for s in waiting:
        s["planned"] = hw.colour_twin(s["offer"], offers)
    plan = lineups()
    out_slots = []
    for s in slots:
        raw, offer = s["raw"], s["offer"]
        number = int(raw.get("slot") or 0)
        doc: dict[str, Any] = {
            "slot": number,
            "name": slot_names.get(number) or SLOT_FALLBACK.get(number) or f"Slot {number}",
            "status": s["status"],
            "end_ms": s["end_ms"],
            "rolled_ms": int(raw.get("last_updated_time") or 0) or None,
            "offer": _offer_doc(offer, names, item_names, group_names)
            if offer
            else _id_doc(str(raw.get("work_id") or ""), group_names),
        }
        if s["status"] in ("working", "finished"):
            team = [
                member(holomem, cid, offer)
                for cid in raw.get("card_ids") or []
                if (holomem := card_holomem(cid)) is not None
            ]
        elif s["status"] == "free" and plan is not None:
            team = [member(c, best[c][1], offer) for c in plan.get(number, [])]
        else:
            team = []
        doc["team"] = team
        if team and s.get("planned") is not None and s["planned"] is not offer:
            doc["planned_for"] = s["planned"].colour
        notes = []
        if team and s["offer"] is None:
            notes.append("Not in the local master data: no forecast.")
        if offer and not ranked(offer):
            notes.append("Rank thresholds missing.")
        if any(m["power"] is None for m in team):
            notes.append("Card power missing.")
        # a node of the account's boards may raise the reward: without the boards it is unknown
        sure = boards_known or offer is None or not any(hw.item_category(r.item) for r in offer.rewards)
        if offer and team and not sure:
            notes.append("Board bonus missing.")
        if notes:
            doc["missing"] = " ".join(notes)
        if offer and team and ranked(offer) and all(m["power"] is not None for m in team):
            _score(doc, offer, team, thresholds, bonus, weights, item_names, rewards=sure)
        if s["status"] == "free" and ranked(offer) and team and "missing" not in doc:
            doc["choice"] = _choice(
                now_ms,
                int(raw.get("last_updated_time") or 0),
                offer,
                offers,
                team,
                thresholds,
                bonus,
                weights,
                reset_hour,
                interval_hours,
            ) or {"advice": "start"}  # one colour, or both pay the same: nothing to wait for
        out_slots.append(doc)

    placed = {c["chr"]: d["slot"] for d in out_slots if d["status"] == "free" for c in d["team"]}
    near = sorted(
        (m for m in milestones.values() if m.remaining <= NEAR_MILESTONE and m.character not in busy),
        key=lambda m: (m.remaining, -hw.objective_value(dict(m.rewards), weights)),
    )

    def step(m: hw.Milestone) -> dict:
        return {
            "chr": m.character,
            "name": names.get(m.character, m.character),
            "progress": m.progress,
            "threshold": m.threshold,
            "remaining": m.remaining,
            "rewards": [{"item": i, "name": item_names.get(i) or i, "quantity": q} for i, q in m.rewards],
            "slot": placed.get(m.character),
        }

    return {
        "available": True,
        "captured_at": state.get("_captured_at"),
        "now_ms": now_ms,
        "last_change_ms": last_change,
        "next_change_ms": hw.next_refresh_ms(now_ms, reset_hour, interval_hours),
        "objective": dict(weights),
        "solver": None if plan is not None else "The lineup solver (highspy) is unavailable.",
        "missing": missing,
        "slots": out_slots,
        "milestones": [step(m) for m in near],
        # every owned holomem's next step, the ones at work included: the page orders and trims it
        "achievements": [
            {**step(m), "working": m.character in working}
            for m in sorted(milestones.values(), key=lambda m: (m.remaining, m.character))
        ],
        "offers_logged": len(state.get("offers") or []),
        "board_nodes": _board_nodes(categories, best, unlocked, names, connect, covers)
        if boards_known
        else None,
    }


def connect_permil(
    skilltree: Mapping[str, Any],
    boards: Any,
    cards: Mapping[str, Mapping[str, Any]],
    nodes: set[str] | None = None,
    covers: dict[str, dict[str, list[str]]] | None = None,
) -> tuple[dict[str, dict[str, int]], list[str]]:
    """`{holomem: {node id: Connect permil}}` from the cards the account has in its board
    sockets, and what could not be resolved.

    Each board row of the snapshot pairs `connected_node_ids` (the sockets) with
    `connected_card_ids` by position, as the board refresh does (`board_state.json`'s `slots`).
    A card's range and permil come from `skilltree.json` (`board_values.connect_cards`): its
    Connect level is 2 at bloom 5 on a 4★/5★ card, read from the snapshot's own cards, else 1; a
    card the snapshot does not hold is taken as level 1, and said so.
    The permil of every socket covering a node is summed, as the client sums them. Only nodes in
    `nodes` (when given) are kept. A socket whose card, shape or position the files do not give
    adds nothing, and the datum is named. `covers`, when given, receives `{holomem: {socket: the
    nodes of `nodes` its card covers}}`."""
    by_model = skilltree.get("models") or {}
    model_of = {
        m.get("chr"): m.get("model") for m in skilltree.get("members") or [] if isinstance(m, Mapping)
    }
    # the snapshot leaves out a bloom of 0, as it leaves out every zero
    blooms = {cid: {"bloom": int(c.get("bloom") or 0)} for cid, c in cards.items()}
    catalogue = board_values.connect_cards(skilltree, {"cards": blooms}, maxed=False)
    out: dict[str, dict[str, int]] = {}
    unresolved = assumed = False
    for b in boards or []:
        if not isinstance(b, Mapping) or not b.get("character_id"):
            continue
        chr_id = str(b["character_id"])
        sockets = list(b.get("connected_node_ids") or [])
        placed = list(b.get("connected_card_ids") or [])
        if not sockets:
            continue
        positions = by_model.get(model_of.get(chr_id))
        if len(sockets) != len(placed) or not positions:
            unresolved = True
            continue
        for socket, card_id in zip(sockets, placed, strict=True):
            info = catalogue.get(card_id)
            where = positions.get(socket)
            if info is None or where is None:
                unresolved = True
                continue
            covered = [
                n
                for n in board_values.covered_nodes(positions, where, info["cells"])
                if nodes is None or n in nodes
            ]
            if covered and info["level_basis"] != "account":
                assumed = True
            if covered and covers is not None:
                covers.setdefault(chr_id, {})[str(socket)] = covered
            for n in covered:
                row = out.setdefault(chr_id, {})
                row[n] = row.get(n, 0) + int(info["permil"])
    notes = []
    if unresolved:
        notes.append("Connect of some board sockets unknown: Holowork node bonus without it. Run Refresh.")
    if assumed:
        notes.append("Connect level of a socketed card unknown: taken as level 1. Run Refresh.")
    return out, notes


def _board_nodes(
    categories: Mapping[str, tuple[str, int]],
    owned: Mapping[str, Any],
    unlocked: Mapping[str, list[str]],
    names: Mapping[str, str],
    connect: Mapping[str, Mapping[str, int]] | None = None,
    covers: Mapping[str, Mapping[str, list[str]]] | None = None,
) -> dict:
    """The Holowork nodes of the boards: each node's category and bonus, each category's
    maximum per holomem from the nodes alone, and for every holomem the account owns the nodes
    it holds and the ones it lacks, its bonus with the Connect of its sockets, the Connect
    permil on each node it holds and the sockets whose card covers them (`sockets`: socket ->
    those nodes). The page protects them through the Optimizer's secondary targets, a socket
    by keeping its card there."""
    top: dict[str, int] = {}
    for cat, permil in categories.values():
        top[cat] = top.get(cat, 0) + permil
    holomems: list[dict[str, Any]] = []
    for chr_id in owned:
        have = set(unlocked.get(chr_id) or ())
        held = sorted(n for n in categories if n in have)
        raised = {n: p for n, p in ((connect or {}).get(chr_id) or {}).items() if n in held and p}
        sockets = {
            s: kept
            for s, nodes in sorted(((covers or {}).get(chr_id) or {}).items())
            if (kept := sorted(n for n in nodes if n in held))
        }
        holomems.append(
            {
                "chr": chr_id,
                "name": names.get(chr_id, chr_id),
                "bonus": hw.holomem_bonus(held, categories, raised),
                "nodes": held,
                "missing": sorted(n for n in categories if n not in have),
                **({"connect": raised} if raised else {}),
                **({"sockets": sockets} if sockets else {}),
            }
        )
    holomems.sort(key=lambda h: (*(-h["bonus"].get(c, 0) for c in ("cube", "lesson", "training")), h["name"]))
    return {
        "max": top,
        "nodes": {n: {"category": c, "permil": p} for n, (c, p) in sorted(categories.items())},
        "holomems": holomems,
    }


def _master_missing(path: Any) -> str:
    """How to get a master table back: the desktop app downloads them when it starts, a
    checkout reads them in Refresh."""
    fix = "restart the app to download it" if os.environ.get("HB_APP_MODE") == "1" else "run Refresh"
    return f"Game data missing ({path.name}): {fix}."


def _complete(thresholds: Mapping[str, Mapping[str, int]], group: str) -> bool:
    """Every rank of the group has its threshold, as the master gives each group."""
    return all(r in thresholds.get(group, {}) for r in hw.RANKS)


def _chance(offer: hw.Offer) -> float:
    """The chance that a new offer of the slot comes in `offer`'s colour."""
    return hw.P_GOOD if offer.colour in ("green", "red") else 1.0 - hw.P_GOOD


# What a slot without cubes pays counts as a fifth place below the colours, each of its Cube
# equivalents at this share of the last colour switched on.
FIFTH_SHARE = 0.5


def cube_equivalents(offers: Mapping[str, hw.Offer]) -> dict[tuple[int, int], float]:
    """`{(station level, stars): Cubes}`: the mean Cube quantity at S of the master's coloured
    offers of that level and stars, also under `(0, stars)` for any level. An offer without cubes
    is worth that many Cubes at S in the fifth place, its items sharing it evenly."""
    got: dict[tuple[int, int], list[int]] = {}
    for o in offers.values():
        if o.colour is None:
            continue
        for rw in o.rewards:
            if hw.item_colour(rw.item) == (o.colour, "cube") and rw.high > 0:
                got.setdefault((o.station_level, o.stars), []).append(rw.high)
                got.setdefault((0, o.stars), []).append(rw.high)
    return {k: sum(v) / len(v) for k, v in got.items()}


def _problem(
    slot: int,
    offer: hw.Offer,
    power: dict[str, float],
    thr: Mapping[str, int],
    weights: Mapping[str, float],
    bonus: Mapping[str, Mapping[str, int]],
    cubes: Mapping[tuple[int, int], float] | None = None,
    *,
    prime: frozenset[str] = frozenset(),
    prime_permil: int = 0,
) -> Any:
    """The slot as `holowork_plan` solves it: the items of `offer` the objective values, each
    raised by the node bonus of its category as `hw.expected_rewards` raises it. An offer
    without cubes pays the fifth place (`cube_equivalents`); the materials of every colour
    ranked above the last one switched on are guarded against it. `power` is each holomem's
    card power; each of `prime` in the lineup raises the team's by `prime_permil`."""
    import holowork_plan  # noqa: PLC0415 -- tools/web is on sys.path in the server

    on = [w for w in weights.values() if w > 0]
    last = min(on, default=0.0)
    items = []
    categories = set()
    for rw in offer.rewards:
        units = hw.objective_value({rw.item: 1}, weights)
        if units > 0:
            category = hw.item_category(rw.item)
            categories.add(category)
            colour = hw.item_colour(rw.item)
            guarded = colour is not None and float(weights.get(colour[0], 0.0)) > last
            items.append(holowork_plan.item(units, rw, category is not None, guarded=guarded))
    paid = [rw for rw in offer.rewards if rw.high > 0]
    worth = (cubes or {}).get((offer.station_level, offer.stars)) or (cubes or {}).get((0, offer.stars))
    if offer.colour is None and paid and worth and last > 0:
        # raised by the node bonus of its category (Lesson Pt, Training), as the page pays it
        for rw in paid:
            units = FIFTH_SHARE * last * worth / (len(paid) * rw.high)
            category = hw.item_category(rw.item)
            if category is not None:
                categories.add(category)
            items.append(holowork_plan.item(units, rw, category is not None, fifth=True))
    # an offer pays the items of one node category at most (cubes, Lesson Pt or Training)
    (category,) = categories or {None}
    return holowork_plan.SlotProblem(
        slot=slot,
        power=power,
        thresholds=thr,
        items=items,
        bonus={c: bonus.get(c, {}).get(category, 0) if category else 0 for c in power},
        prime=prime,
        prime_permil=prime_permil,
    )


def _offer_doc(
    offer: hw.Offer, names: Mapping[str, str], item_names: Mapping[str, str], group_names: Mapping[str, str]
) -> dict:
    """The offer as the page shows it. Its Prime Members (the game's term) are the holomems of
    its group, named as the game names the group; each in a lineup adds `bonus_permil` to the
    team's power."""
    return {
        "id": offer.id,
        "asset": offer.asset or None,
        "stars": offer.stars,
        "station_level": offer.station_level,
        "hours": offer.minutes / 60,
        "colour": offer.colour,
        "group": offer.group,
        "group_name": group_names.get(offer.group),
        "bonus_permil": offer.bonus_permil,
        "prime": [{"chr": c, "name": names.get(c, c)} for c in offer.bonus_characters],
        "rewards": [
            {"item": r.item, "name": item_names.get(r.item) or r.item, "low": r.low, "high": r.high}
            for r in offer.rewards
        ],
    }


def _id_doc(work_id: str, group_names: Mapping[str, str]) -> dict:
    """An offer the master data lacks, as far as its id tells: stars and group, no rewards."""
    parts = hw.work_id_parts(work_id)
    if parts is None:
        return {"id": work_id or None}
    _, group, level, stars = parts
    return {
        "id": work_id,
        "stars": stars,
        "station_level": level,
        "group": group,
        "group_name": group_names.get(group),
    }


def _paid_category(offer: hw.Offer | None) -> str | None:
    """The Holowork node category (cube, lesson, training) the offer's rewards fall in, if any."""
    for r in offer.rewards if offer else ():
        cat = hw.item_category(r.item)
        if cat:
            return cat
    return None


def _pays_cubes(offer: hw.Offer | None) -> bool:
    return offer is not None and any(hw.item_category(r.item) == "cube" for r in offer.rewards)


def _lineup(
    team: list[dict], bonus: Mapping[str, Mapping[str, int]], prime_permil: int = 0
) -> tuple[int, dict[str, int]]:
    """The lineup's power (its cards' unrounded power, raised by `prime_permil` for each Prime
    Member, rounded up once) and its summed node bonus per category."""
    power = hw.team_power((m["power"] for m in team), sum(1 for m in team if m.get("prime")), prime_permil)
    summed: dict[str, int] = {}
    for m in team:
        for cat, v in bonus.get(m["chr"], {}).items():
            summed[cat] = summed.get(cat, 0) + v
    return power, summed


def _score(
    doc: dict[str, Any],
    offer: hw.Offer,
    team: list[dict],
    thresholds: Mapping[str, Mapping[str, int]],
    bonus: Mapping[str, Mapping[str, int]],
    weights: Mapping[str, float],
    item_names: Mapping[str, str],
    rewards: bool = True,
) -> None:
    """The lineup's power and rank and, when `rewards`, what it pays."""
    power, summed = _lineup(team, bonus, offer.bonus_permil)
    thr = thresholds[offer.rank_group]
    rank = hw.rank_of(power, thr)
    nxt = next((r for r in hw.RANKS[hw.RANKS.index(rank) + 1 :] if r in thr), None)
    doc.update({"power": power, "rank": rank, "next_rank": {"rank": nxt, "power": thr[nxt]} if nxt else None})
    if any(m.get("estimated") for m in team):
        doc["power_estimated"] = True
    if rewards:
        got = hw.expected_rewards(offer, rank, summed)
        hexa_low = hw.expected_hexa_low(offer, rank, summed)
        doc.update(
            {
                "bonus_permil": summed,
                "rewards": [
                    {"item": i, "name": item_names.get(i) or i, "quantity": q}
                    | ({"low": hexa_low[i]} if i in hexa_low and hexa_low[i] < q else {})
                    for i, q in got.items()
                ],
                "value": round(hw.objective_value(got, weights), 3),
            }
        )


def _choice(
    now_ms: int,
    rolled_ms: int,
    offer: hw.Offer,
    offers: Mapping[str, hw.Offer],
    team: list[dict],
    thresholds: Mapping[str, Mapping[str, int]],
    bonus: Mapping[str, Mapping[str, int]],
    weights: Mapping[str, float],
    reset_hour: int,
    interval: int,
) -> dict | None:
    """Start or wait, for a slot whose offer comes in two colours: weighed until a work started
    at the next offer change would end, the player back at each offer change and when the work
    ends."""
    twin = hw.colour_twin(offer, offers)
    if twin is None:
        return None
    power, summed = _lineup(team, bonus, offer.bonus_permil)

    if not (_complete(thresholds, twin.rank_group) and _complete(thresholds, offer.rank_group)):
        return None

    def units(o: hw.Offer) -> float:
        thr = thresholds[o.rank_group]
        return hw.objective_value(hw.expected_rewards(o, hw.rank_of(power, thr), summed), weights)

    here, there = units(offer), units(twin)
    if abs(here - there) < 1e-9:
        return None
    good, bad = (offer, twin) if here > there else (twin, offer)
    duration = offer.minutes * 60_000
    following = hw.next_refresh_ms(now_ms, reset_hour, interval)
    until = following + duration
    changes = range(following, until + 1, interval * hw.HOUR_MS)
    c = hw.wait_or_start(
        now_ms,
        duration_ms=duration,
        value_good=max(here, there),
        value_bad=min(here, there),
        current_good=here > there,
        rolled_ms=rolled_ms,
        p_good=_chance(good),
        window_ms=until - now_ms,
        reset_hour=reset_hour,
        interval_hours=interval,
        visits=list(changes),
    )
    return {
        "advice": c.advice,
        "until_ms": until,
        "hours": offer.minutes / 60,
        "start": round(c.start, 2),
        "wait": round(c.wait, 2),
        "next_change_ms": c.next_change_ms,
        "chance": _chance(good),
        "here": round(here, 2),
        "other_colour": good.colour if good is not offer else bad.colour,
        "other": round(there, 2),
    }


def _item_name(lang: Mapping[str, str], item: str) -> str:
    """The game's English name of an item (`la-item-<id without "item-">-name`), or of a
    Fishing bait (`la-park_fishing_bait-NNN-name`), else its id."""
    return lang.get(f"la-item-{item.removeprefix('item-')}-name") or lang.get(f"la-{item}-name") or item


def _board_art() -> dict[str, str]:
    """The offer board's pictures in dumps/work_art (`work_art.py`): the header strip and the
    background of the first area WorkDisplay lists, else area a01."""
    rows = [r.get("data") or {} for r in config.read_json(WORK_DISPLAY_PATH) or [] if isinstance(r, Mapping)]
    rows.sort(key=lambda d: str(d.get("areaGroupingId") or ""))
    first = rows[0] if rows else {}
    head = str(first.get("headerAssetId") or DEFAULT_AREA)
    back = str(first.get("backgroundAssetId") or head)
    return {"head": f"head_{head}.webp", "bg": f"bg_{back}.webp"}


def _lang(path: Any) -> dict[str, str]:
    """`{lang id: English text}` of a `main_Lang*_Eng.json` table."""
    out = {}
    for row in config.read_json(path) or []:
        d = row.get("data") if isinstance(row, Mapping) else None
        if isinstance(d, Mapping) and d.get("id") and d.get("text"):
            out[str(d["id"])] = str(d["text"])
    return out


UPPER_BOUND_NOTE = (
    "Holomem Board file assumes the highest Connect levels: power estimated. Set the blooms in Collection."
)
PARTIAL_POWER_UP_NOTE = "Member Power-Up: some cards' levels are unknown: power estimated. Run Refresh."


def snapshot_power_up(levels: StatBasis, snapshot: Mapping[str, Any]) -> tuple[int, bool] | None:
    """The Member Power-Up the snapshot's cards earn at their levels
    (`derived_member_power_up_permyriad`, over every card the account holds), and whether
    every card counted; None without the curve's ladder. A level the card's ladder does not
    list is unknown, not a level that earns nothing: the card does not count."""
    from hbuilder.domain.collection import CardState, derived_member_power_up_permyriad  # noqa: PLC0415

    states: dict[str, CardState] = {}
    for c in snapshot.get("cards") or []:
        if not isinstance(c, Mapping):
            continue
        card_id, level = str(c.get("card_id")), c.get("level")
        entry = levels.cards.get(card_id)
        ladder = levels.power_up_permyriad.get(entry[0]) if entry else None
        listed = (
            isinstance(level, int) and not isinstance(level, bool) and ladder is not None and level in ladder
        )
        states[card_id] = CardState(card_id, level if listed else None, None, None, None, None, "manual")
    derived = derived_member_power_up_permyriad(levels, states, list(states))
    return None if derived is None else (derived.permyriad, derived.exact)


def resolve_power_inputs(
    snapshot: Mapping[str, Any],
    levels: StatBasis | None,
    bonuses: AccountBonuses | None,
    board_terms: Callable[[str], tuple[Mapping[str, float], Mapping[str, float]] | None] | None,
    *,
    board_upper_bound: bool = False,
) -> PowerInputs:
    """`PowerInputs` for the snapshot's cards from what `power_inputs` read: their stats at the
    snapshot's level and bloom, the boards' terms of a card (None without the boards' file)
    and the collection's bonuses. A Member Power-Up the collection leaves to `"auto"` is the
    one the snapshot's own cards earn, as the server counts it; a board whose Connect levels
    are an upper bound, or a Power-Up without every card's level, makes every power an
    estimate."""
    stats: dict[str, tuple[int, int, int]] = {}
    for c in snapshot.get("cards") or []:
        level = c.get("level") if isinstance(c, Mapping) else None
        if levels is None or not isinstance(level, int):
            continue
        got = levels.stats_at(str(c.get("card_id")), level, int(c.get("bloom") or 0))
        if got is not None:
            stats[str(c.get("card_id"))] = got
    estimated: list[str] = []
    memory = power_up = None
    if bonuses is not None:
        memory, power_up = bonuses.memory_permil, bonuses.power_up_permyriad
        if bonuses.power_up_permyriad_is_auto:
            derived = snapshot_power_up(levels, snapshot) if levels is not None else None
            power_up = None if derived is None else derived[0]
            if derived is not None and not derived[1]:
                estimated.append(PARTIAL_POWER_UP_NOTE)
    terms = None
    if board_terms is not None:
        terms = {cid: pair for cid in stats if (pair := board_terms(cid)) is not None}
        if board_upper_bound:
            estimated.append(UPPER_BOUND_NOTE)
    return PowerInputs(stats, terms, memory, power_up, tuple(estimated))


def power_inputs(snapshot: Mapping[str, Any]) -> PowerInputs:
    """`resolve_power_inputs` over the level curve, the collection's bonuses
    (`basis.apply_basis`) and the captured boards' file (`BoardModel._terms`, no leader), with
    that file's `basis` (`"upper-bound"` when a Connect level came from a maxed default). An
    input that cannot be read is left out, and `card_powers` names it."""
    from hbuilder.domain.board import BoardError  # noqa: PLC0415
    from hbuilder.domain.collection import CollectionError, stat_basis_from_mapping  # noqa: PLC0415
    from hbuilder.inputs import _LoadFailure, load_board_basis, load_inputs  # noqa: PLC0415
    from hbweb import basis  # noqa: PLC0415

    curve = config.read_json(config.CURVE_PATH)
    levels = stat_basis_from_mapping(curve) if curve else None
    bonuses = None
    cards: tuple = ()
    try:
        cards, owned, cfg, _prov = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
        _restated, collection, _cfg, _scn = basis.apply_basis(cards, owned, cfg, "account")
        bonuses = collection.bonuses
    except (_LoadFailure, CollectionError):
        pass
    try:
        board = load_board_basis(config.BOARD_PATH).model
        doc = config.read_json(Path(config.BOARD_PATH)) if board is not None else None
    except (BoardError, ValueError):
        board, doc = None, None
    upper_bound = isinstance(doc, Mapping) and doc.get("basis") == "upper-bound"
    by_id = {c.id: c for c in cards}

    def board_terms(card_id: str) -> tuple[Mapping[str, float], Mapping[str, float]] | None:
        card = by_id.get(card_id)
        return None if board is None or card is None else board._terms(card, None)  # noqa: SLF001

    return resolve_power_inputs(
        snapshot, levels, bonuses, None if board is None else board_terms, board_upper_bound=upper_bound
    )


def serve_holowork(h: Handler) -> None:
    q = _query(h)
    weights = hw.parse_weights(q.get("objective"))
    reset_hour, interval = _setting()
    try:
        import holowork_plan  # noqa: PLC0415

        solve = holowork_plan.assign
        import highspy  # noqa: F401, PLC0415
    except ImportError:
        solve = None
    lang = {**_lang(LANG_BAIT_PATH), **inventory.item_lang()}
    item_names: dict[str, str] = {}
    offers = hw.parse_offers(config.read_json(WORK_PATH) or [])
    for o in offers.values():
        for r in o.rewards:
            item_names.setdefault(r.item, _item_name(lang, r.item))
    rows = config.read_json(MISSION_PROGRESS_PATH) or []
    for steps in hw.parse_achievement_thresholds(rows).values():
        for _t, rewards in steps:
            for item, _q in rewards:
                item_names.setdefault(item, _item_name(lang, item))
    snapshot = config.read_json(config.SNAPSHOT_PATH) or {}
    account = snapshot.get("_account")
    doc = build(
        now_ms=_now_ms(),
        weights=weights,
        state=config.read_json(config.holowork_state_path(str(account))) if account else None,
        offers=offers,
        thresholds=hw.parse_thresholds(config.read_json(RANK_PATH) or []),
        card_params=config.read_json(config.CARD_PARAMS_PATH) or [],
        snapshot=snapshot,
        skilltree=config.read_json(config.SKILLTREE_PATH) or {},
        mission_rows=rows,
        reset_hour=reset_hour,
        interval_hours=interval,
        slot_names=_slot_names(),
        item_names=item_names,
        group_names=_group_names(),
        catalogue={
            str(c.get("id")): c for c in (config.read_json(config.CARDS_PATH) or {}).get("cards") or []
        },
        solve=solve,
        power=power_inputs(snapshot),
    )
    if doc.get("available"):
        doc["board_art"] = _board_art()
    h.reply_json(200, doc)
