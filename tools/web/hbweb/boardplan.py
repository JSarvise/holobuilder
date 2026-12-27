"""Planned boards drawn as the board export: `POST /api/board-doc` (a team's six boards
with a given developed board overlaid) and `POST /api/board-plan-account` (the whole
account's planned boards for a team, as holodori.best shows them).

Both build the board-export/v0 document (`board_export.build`, through
`precompute_optimisations`), overlay the plan as to_buy / to_sell / optimised_nodes,
place the sockets the plan chose, and mark what changes. Read-only.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

import board_values

from hbweb import basis, config

if TYPE_CHECKING:
    from types import ModuleType

    from hbweb.router import Handler


def _maxed_complete_state(precompute, team: dict, ids: list, bench_slots: dict | None = None) -> dict:
    """A maxed account: EVERY holomem's target, against the account's real boards, so the
    player sees what to unlock and what it costs. Only what scores for THIS team: per
    holomem the nodes `leaf_inputs.maxed_bench_targets(team)` names (greens that reach a
    team card, per-song yellows, a team singer's conditional reds, socketed Connect cards);
    a team holomem also its row's planned board -- the row's plan is ONE song's, the union
    covers the songs she sings (solo AND group yellows); each plus the cheapest path from
    the account's boards and what the account already holds (a maxed account resets nothing).
    `bench_slots` (`{chr: {socket: card}}`, the row detail's): the bench's Connect cards as
    the row dealt them with its own (`row_detail._bench_slots`), instead of the bench's."""
    import leaf_inputs  # noqa: PLC0415

    targets = leaf_inputs.maxed_bench_targets(ids)
    for chr_id, slots in (bench_slots or {}).items():
        if chr_id in targets and chr_id not in team and isinstance(slots, dict):
            dealt = {str(k): str(v) for k, v in slots.items() if v}
            # a socket the deal filled is part of the target, as the bench's own are
            target = set(targets[chr_id]["nodes"]) - set(targets[chr_id]["slots"]) | set(dealt)
            targets[chr_id] = {"nodes": sorted(target), "slots": dealt}
    now = precompute.board_export.build(gain=False, pool=1, scenario=basis.SCENARIO_BY_BASIS["maxed"])
    state = {}
    for ch in now.get("characters", []):
        c = ch["chr"]
        nodes = {n["id"]: n for n in ch.get("nodes", [])}
        extra = set((targets.get(c) or {}).get("nodes") or [])
        if c in team:  # its sockets are its row's
            extra = {i for i in extra if not i.startswith("S-")}
        want = set((team.get(c) or {}).get("nodes") or []) | extra
        owned = {i for i, n in nodes.items() if n.get("state") == "owned"}
        reach = set()
        for i in want:
            reach |= set((nodes.get(i) or {}).get("unlock_path") or []) | {i}
        slots = (team.get(c) or targets.get(c) or {}).get("slots") or {}
        state[c] = {"nodes": sorted(owned | reach), "slots": dict(slots)}
    return state


def over_points(doc: Mapping, budget: int) -> list[dict]:
    """The boards of `doc` whose planned nodes cost more than `budget` points, as
    `{chr, name, points}`. A maxed account's complete board (`_maxed_complete_state`) keeps
    every node the account already holds, since it resets nothing, so an account that
    bought nodes off the scoring paths can need more points than a max-level holomem holds."""
    return [
        {"chr": c["chr"], "name": c.get("name") or c["chr"], "points": c["plan"]["point_cost"]}
        for c in doc.get("characters", [])
        if (c.get("plan") or {}).get("point_cost") is not None and c["plan"]["point_cost"] > budget
    ]


def serve_board_doc(h: Handler) -> None:
    """`POST /api/board-doc {board_state, cards, basis, budget, assumptions?}` — the
    board-export/v0 doc for the six characters of a team with a GIVEN
    developed board overlaid (`_apply_plan`: to_buy / to_sell /
    optimised_nodes / slots) — build + overlay + sockets from the given
    slots, NO optimisation call. Fetched lazily when a row's board section
    is opened. `budget`: "real" (points.granted) | "max" (what a max-level holomem
    holds, `basis.maxed_account_budget`) | int flat cap (at most the whole tree) —
    `point_budget` is labelled by that kind, never "453 / 97". `assumptions`: the search's
    account levers, whose bloom the Connect cards' levels follow."""
    body = h.body_or_empty()
    board_state = body.get("board_state")
    if not isinstance(board_state, dict) or not board_state:
        h.reply_json(400, {"error": "need a non-empty 'board_state' {chr: {nodes, slots}}"})
        return
    ids = [str(c) for c in (body.get("cards") or []) if c]
    basis_name = basis.parse_basis(body.get("basis"))
    try:
        flat_budget = basis.parse_budget(body.get("budget"))
        if flat_budget is None and basis_name == basis.MAXED_ACCOUNT_BASIS:
            flat_budget = basis.maxed_account_budget()
    except basis.MaxedAccountUnavailable as exc:
        h.reply_json(503, {"error": str(exc)})
        return
    precompute = basis.load_precompute()
    if precompute is None or not hasattr(precompute, "board_export"):
        h.reply_json(
            503,
            {
                "error": (
                    "could not import board_export via precompute_optimisations "
                    "(needs the packages of requirements.txt; setup.cmd or setup.sh installs them)."
                )
            },
        )
        return
    try:
        # the team's sockets are the plan's; one it left empty keeps the account's card
        # when the plan uses that card nowhere (`settle_slots`)
        state = {
            c: {"nodes": list((st or {}).get("nodes") or []), "slots": dict((st or {}).get("slots") or {})}
            for c, st in board_state.items()
            if isinstance(st, dict)
        }
        complete = bool(body.get("complete")) and basis_name == "maxed"
        if complete:
            bench_slots = body.get("bench_slots")
            state = _maxed_complete_state(
                precompute, state, ids, bench_slots if isinstance(bench_slots, dict) else None
            )
            flat_budget = basis.maxed_account_budget()
        levers = body.get("assumptions")
        assumed = None
        if isinstance(levers, dict):
            import ondemand  # noqa: PLC0415

            assumed = ondemand.parse_assumptions(levers)
        if not complete:
            settle_slots(
                state,
                config.read_board_state(),
                set(state),
                connect_groups(precompute, assumed),
            )
        doc = board_doc_for(precompute, state, ids, basis_name, flat_budget, assumptions=assumed)
        if complete:
            doc["over_points"] = over_points(doc, flat_budget)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 — report as JSON, never HTML 500
        h.reply_error(exc)
        return
    h.reply_json(200, doc)


def serve_board_test(h: Handler) -> None:
    """`POST /api/board-test` — one holomem's board edited in the page's test mode against
    the account's, scored (`board_trial.build`). Read-only: the edit lives in the request."""
    import board_trial  # noqa: PLC0415

    try:
        h.reply_json(200, board_trial.build(h.body_or_empty()))
    except board_trial.BoardTrialError as exc:
        h.reply_json(exc.code, {"error": exc.message})
    except Exception as exc:  # noqa: BLE001 — report as JSON, never HTML 500
        h.reply_error(exc)


def _plan_account_state(body: Mapping, whole: Mapping, captured: Mapping) -> tuple[dict, set]:
    """`(state, chosen)`: the plan's boards with the account's sockets, the row's own
    six boards (`board_state`) over them, and the bench sockets the detail re-chose
    (`bench_slots`, `row_detail._bench_slots`); `chosen` = the boards whose sockets
    the plan re-chose."""
    state = {
        chr_id: {
            "nodes": list((plan or {}).get("nodes") or []),
            "slots": dict((captured.get(chr_id) or {}).get("slots") or {}),
        }
        for chr_id, plan in whole.items()
    }
    for chr_id, st in (body.get("board_state") or {}).items():
        if isinstance(st, dict):
            state[chr_id] = {"nodes": list(st.get("nodes") or []), "slots": dict(st.get("slots") or {})}
    chosen = {c for c, st in (body.get("board_state") or {}).items() if isinstance(st, dict)}
    for chr_id, slots in (body.get("bench_slots") or {}).items():
        if isinstance(slots, dict) and chr_id in state:
            state[chr_id]["slots"] = {str(k): str(v) for k, v in slots.items() if v}
            chosen.add(chr_id)
    return state, chosen


def serve_board_plan_account(h: Handler) -> None:
    """`POST /api/board-plan-account {cards: [leader, m1..m5], song?, difficulty?, assumptions,
    board_state?, common_board?, row?, power_up?}` — the WHOLE account's planned Holomem Boards for a team,
    as holodori.best shows them: every holomem's target board, not only the six. With a
    `common_board` that has `bench_nodes` (an In general or a Highlight row's setup, or the boards
    off the team a row's detail states), the boards are those and nothing is planned. With
    `row` (the row's own `/api/row-detail` body), the plan is the row's: the one its detail
    scores (`row_detail.row_whole_plan`). With neither, the plan this process holds for the team
    and `song` (a row just opened), else the one a search of `song` makes for it; boards
    with no limit (`Assumptions.replan`) are planned by no wallet and have none.

    The plans are made under the request's board levers
    (`ondemand.Assumptions.plan_opts`); the team's six boards are the row's own
    (`board_state`, the boards its score was computed on) when given. Answers the
    board-export doc of every character with the plan overlaid (to_buy / to_sell /
    optimised_nodes), `changed` = the holomems whose board moves. Read-only."""
    import materials_plan  # noqa: PLC0415
    import ondemand  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    body = h.body_or_empty()
    ids = [str(c) for c in (body.get("cards") or []) if c]
    if len(ids) != 6:
        h.reply_json(400, {"error": "need 'cards': [leader, five members]"})
        return
    try:
        a = ondemand.parse_assumptions(body.get("assumptions"))
    except (TypeError, ValueError) as exc:
        h.reply_json(400, {"error": f"bad assumptions: {exc}"})
        return
    try:
        power_up = basis.parse_power_up(body)
    except basis.HttpError as exc:
        h.reply_json(exc.code, exc.obj)
        return
    if a.boards != "plan":
        h.reply_json(400, {"error": "boards as they are: there is no plan to show"})
        return
    precompute = basis.load_precompute()
    if precompute is None or not hasattr(precompute, "board_export"):
        h.reply_json(503, {"error": "could not import board_export via precompute_optimisations"})
        return
    try:
        # a plan asked without its row's objective is the expectation's (a team opened outside a
        # search); a row states its own (`search.row_request`)
        opts = materials_plan.power_up_opts(a.plan_opts(body.get("objective") or "expected"), power_up)
        common = body.get("common_board") if isinstance(body.get("common_board"), dict) else None
        if common is not None and isinstance(common.get("bench_nodes"), dict):
            # a row within the wallet that states its boards off the team: its plan is those and
            # its six (`board_state`), nothing planned again
            whole = {str(c): {"nodes": list(v or ())} for c, v in common["bench_nodes"].items()}
            for chr_id, st in (common.get("team") or {}).items():
                whole[str(chr_id)] = {"nodes": list((st or {}).get("nodes") or ())}
            optimal = common.get("plan_optimal")
        elif isinstance(body.get("row"), dict) and a.replan:
            # the row's own plan: the one its detail scores, with the row's leaf, judge and
            # objective (a plan made again here without them is another plan, and its bench
            # under the row's six boards is a setup nobody planned)
            from hbweb import search  # noqa: PLC0415

            req = search.row_request(body["row"])
            if req["ids"] != ids or req["assumptions"] is None or req["assumptions"].key() != a.key():
                raise ValueError("row: not the row of this plan (its cards or its options differ)")
            whole, optimal = row_detail.row_whole_plan(
                req["basis"],
                req["song"],
                req["difficulty"],
                ids[0],
                ids[1:],
                assumptions=req["assumptions"],
                play=req["play"],
                shared_board=req.get("shared"),
                objective=req["objective"],
            )
        else:
            song = body.get("song") or None
            if song is None or not a.replan:
                h.reply_json(
                    400,
                    {
                        "error": "no plan to show: a plan needs a song, and a limit on what the boards may hold"
                    },
                )
                return
            music, _, named = str(song).partition("/")
            difficulty = str(named or body.get("difficulty") or "EXPERT").upper()
            chart_song = materials_plan.chart_song(music, difficulty)
            held = materials_plan.held_plan(ids[0], ids[1:], chart_song, opts)
            if held is not None:
                if held[1] is None:
                    raise row_detail.NoPlan(materials_plan.UNFUNDED)
                whole = held[1][2]
                # False: a solve of the plan stopped on the solver's node limit
                optimal = materials_plan.plan_optimal(ids[0], ids[1:], chart_song, opts)
            else:
                whole, optimal = row_detail.row_whole_plan(
                    "account",
                    music,
                    difficulty,
                    ids[0],
                    ids[1:],
                    assumptions=a,
                    play=None if power_up is None else ondemand.parse_play({"power_up": power_up}),
                    objective=opts["objective"],
                )
        captured = config.read_board_state()
        state, chosen = _plan_account_state(body, whole, captured)
        settle_slots(state, captured, chosen, connect_groups(precompute, a))
        flat = basis.maxed_account_budget() if a.max_points else None
        doc = board_doc_for(precompute, state, ids, "account", flat, assumptions=a)
        team = {"chr-" + c.split("-")[1] for c in ids}
        doc["team_chrs"] = sorted(team)
        doc["changed"] = sorted(
            c["chr"]
            for c in doc.get("characters", [])
            if (c.get("plan") or {}).get("to_buy")
            or (c.get("plan") or {}).get("to_sell")
            or (c.get("plan") or {}).get("socket_changes")
        )
        doc["assumptions"] = a.describe()
        doc["plan_optimal"] = optimal
    except row_detail.NoPlan as exc:
        h.reply_json(422, {"error": str(exc)})
        return
    except Exception as exc:  # noqa: BLE001
        h.reply_error(exc)
        return
    h.reply_json(200, doc)


def settle_slots(state: dict, captured: Mapping, chosen: set, group_of: Mapping | None = None) -> None:
    """Make `state`'s socket map one the account can hold, in place. `chosen`: the boards
    whose sockets the plan re-chose; every other board keeps the account's cards.
    - `group_of` (card -> its Connect shape and permil): the matching names a placement
      by the lowest unused id of an interchangeable group, so a socket already holding
      an EQUIVALENT card would read as a swap that changes nothing. The account's card is
      kept there instead (the plan's id goes where the account's card was planned, if
      anywhere) -- the same multipliers, no move shown;
    - a card the plan placed is taken off any board that kept it (one card, one socket);
    - a socket the plan left empty keeps the account's card when the plan uses that card
      nowhere and still owns the socket: the matching only places a card where it adds
      score, so an empty socket there means "nothing to gain", not "take the card out"
      (no move shown for it). A socket the plan resets loses its card."""
    if group_of:
        where = {
            card: (c, sock)
            for c in chosen
            for sock, card in ((state.get(c) or {}).get("slots") or {}).items()
        }
        for chr_id in sorted(chosen):
            slots = (state.get(chr_id) or {}).get("slots") or {}
            for sock in list(slots):
                card = slots[sock]  # read now: an earlier swap may have changed this socket
                now = ((captured.get(chr_id) or {}).get("slots") or {}).get(sock)
                if (
                    not now
                    or now == card
                    or group_of.get(now) is None
                    or group_of.get(now) != group_of.get(card)
                ):
                    continue
                if now in where:  # the plan put the account's card elsewhere
                    oc, osock = where[now]
                    state[oc]["slots"][osock] = card
                    where[card] = (oc, osock)
                else:
                    where.pop(card, None)
                slots[sock] = now
                where[now] = (chr_id, sock)
    used = {card for c in chosen for card in ((state.get(c) or {}).get("slots") or {}).values()}
    for chr_id, entry in state.items():
        if chr_id not in chosen:
            entry["slots"] = {k: v for k, v in (entry.get("slots") or {}).items() if v not in used}
    for chr_id in chosen:
        entry = state.get(chr_id)
        if entry is None:
            continue
        slots = entry.setdefault("slots", {})
        owned = {"S-001", *(entry.get("nodes") or ())}  # the root is free on every board
        for socket, card in ((captured.get(chr_id) or {}).get("slots") or {}).items():
            # only a socket the plan still owns can keep a card (a reset S-004 cannot)
            if card and socket not in slots and card not in used and socket in owned:
                slots[socket] = card
                used.add(card)


# the groups by the bloom the cards are assumed at, each with the moment it was read
_CONNECT_GROUPS: dict = {}


def connect_groups(precompute: ModuleType | None, assumptions: object = None) -> dict:
    """card id -> (shape, permil) of the account's Connect cards (`connect_cards_for`), the
    key two cards are interchangeable by, at the bloom `assumptions` (`ondemand.Assumptions`) states:
    the level the score counts each card at (two cards alike on the account may not be at bloom 5).
    Re-read at most once a minute."""
    bloom = getattr(assumptions, "bloom", "account")
    key = None if bloom == "account" else (bloom, bool(getattr(assumptions, "keep_higher", False)))
    held = _CONNECT_GROUPS.get(key)
    if held is None or time.monotonic() - held[1] > 60:
        try:
            if precompute is None:
                cards = {}
            elif key is None:
                cards = precompute.connect_cards_for("account")
            else:
                cards = precompute.connect_cards_for("account", assume_bloom=key[0], keep_higher_bloom=key[1])
        except Exception:  # noqa: BLE001 - without it a socket simply shows the plan's id
            cards = {}
        held = ({k: (tuple(map(tuple, v[0])), v[1]) for k, v in cards.items()}, time.monotonic())
        _CONNECT_GROUPS[key] = held
    return held[0]


def socket_changes(doc: dict) -> None:
    """Mark every socket of the doc with what the plan does to it (`change`: "add" an
    empty socket gets a card, "remove" its card comes off, "swap" another card goes in;
    absent = unchanged) and count them per holomem (`plan.socket_changes`), comparing the
    account's card (`placed_card`) with the plan's (`recommended_card`)."""
    for c in doc.get("characters", []):
        n = 0
        for sock in c.get("sockets", []) or []:
            now, then = sock.get("placed_card") or None, sock.get("recommended_card") or None
            change = None if now == then else "add" if not now else "remove" if not then else "swap"
            if change:
                sock["change"] = change
                n += 1
            else:
                sock.pop("change", None)
        if c.get("plan") is not None:
            c["plan"]["socket_changes"] = n


def _place_sockets(doc: dict, overlay: Mapping, names: Mapping) -> None:
    """Fold the GIVEN placements onto each character's socket list (no optimiser call),
    naming the account's card and the recommended one."""
    for c in doc["characters"]:
        slots = (overlay.get(c["chr"]) or {}).get("slots") or {}
        for sock in c.get("sockets", []) or []:
            if sock.get("placed_card"):
                now = names.get(sock["placed_card"]) or {}
                sock["placed_card_name"] = now.get("name") or sock["placed_card"]
                sock["placed_card_member"] = now.get("member") or ""
            cid = slots.get(sock.get("socket"))
            if cid:
                info = names.get(cid) or {}
                sock["recommended_card"] = cid
                sock["recommended_card_name"] = info.get("name") or cid
                sock["recommended_card_member"] = info.get("member") or ""


def panel_connect_collection(basis_name: str, assumptions: object = None) -> tuple[dict, bool]:
    """`(collection, maxed)` for the panel's Connect levels: the ones the score uses
    (`precompute.connect_cards_for`). A maxed basis has every card at level 2; on the account
    the levels follow the assumed bloom (bloom 5 = level 2, as in game), else the collection's."""
    collection = config.read_json(config.COLLECTION_PATH) or {}
    if basis_name in ("maxed", basis.MAXED_ACCOUNT_BASIS):
        return collection, True
    bloom = getattr(assumptions, "bloom", "account")
    if bloom != "account" and collection:
        from hbuilder.inputs import _override_collection_levels  # noqa: PLC0415

        collection = _override_collection_levels(
            collection, None, bloom, keep_higher_bloom=bool(getattr(assumptions, "keep_higher", False))
        )
    return collection, False


def board_doc_for(
    precompute: ModuleType,
    board_state: dict,
    ids: list,
    basis_name: str,
    flat_budget: int | None,
    assumptions: object = None,
) -> dict:
    """The board-export/v0 doc of the characters in `board_state` (+ `ids`' own) with that
    state overlaid as the plan (`_apply_plan`: to_buy / to_sell / optimised_nodes), its
    sockets the GIVEN placements, node values annotated. No optimisation call."""
    scenario = basis.SCENARIO_BY_BASIS.get(basis_name, "account")
    doc = precompute.board_export.build(
        gain=False, pool=1, scenario=scenario, board_state=config.read_board_state()
    )
    wanted = set(board_state)
    if ids:
        wanted |= {"chr-" + c.split("-")[1] for c in ids if "-" in c}
    doc["characters"] = [c for c in doc.get("characters", []) if c["chr"] in wanted]
    overlay = {
        chr_id: {"nodes": list((st or {}).get("nodes") or []), "slots": dict((st or {}).get("slots") or {})}
        for chr_id, st in board_state.items()
    }
    precompute._apply_plan(doc, overlay)
    precompute._annotate_plan_budget(doc, char_level="current")
    if flat_budget is not None:
        for c in doc["characters"]:
            if c.get("plan"):
                c["plan"]["point_budget"] = flat_budget
    names = precompute._card_names() if hasattr(precompute, "_card_names") else {}
    _place_sockets(doc, overlay, names)
    socket_changes(doc)
    doc["for_team"] = ids
    doc["plan_included"] = True
    # node values + Connect ranges/boosts (the page prints the game's numbers)
    collection, connect_maxed = panel_connect_collection(basis_name, assumptions)
    board_values.annotate(
        doc,
        config.read_json(config.SKILLTREE_PATH) or {},
        collection,
        maxed=connect_maxed,
    )
    doc["engine"] = "given"
    doc["budget"] = "real" if flat_budget is None else flat_budget
    doc["budget_kind"] = "real" if flat_budget is None else "flat"
    return doc
