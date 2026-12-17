"""`POST /api/board-test`: the Holomem Board page's test mode, scored. Read-only.

The page edits one holomem's board in memory (nodes, the card in each socket, the
Connect level of each card) and asks what it changes. The answer compares two boards
built the same way, so the only difference is the edit:

* real: the account's boards (`board_state.json`), converted by `build_board.build` with
  each socket card's Connect level from its bloom (the refresh's `--connect-level auto`);
* test: the same boards with the edited holomem's nodes and sockets, and the levels the
  page chose for the cards it names. A card placed in the test that another board holds
  comes off that board (a card sits in one socket on the account).

Any catalogue card with a Connect effect may be placed, owned or not. With a team (leader +
five members, the account's cards), both boards are scored through the compare route's own
pieces (`compare_view.panel_lines`, `row_detail.figures`): the deck screen's Unit Score,
Overall Power and Board line, each card's board stats, and with a song the Expected and
Max scores. Nothing is written: no state, no dumps, no settings.

Request::

    {"chr": "chr-00045", "nodes": ["G-001", ...], "slots": {"S-002": "card-..." | null},
     "levels": {"card-...": 1 | 2}, "team": [leader, m1..m5] | [],
     "song": "m0334" | "", "difficulty": "EXPERT"}
"""

from __future__ import annotations

import copy
import dataclasses
import math
import sys
from collections.abc import Mapping
from typing import Any

from hbweb import basis as basis_mod
from hbweb import config

# `build_board` lives with the refresh scripts, as for `materials_plan`
if str(config.REFRESH_DIR) not in sys.path:
    sys.path.insert(0, str(config.REFRESH_DIR))

SOCKETS = ("S-001", "S-002", "S-003", "S-004")
STATS = ("performance", "technique", "sense")


class BoardTrialError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse(body: Mapping, skilltree: Mapping) -> dict:
    """The request, checked against the skill tree; BoardTrialError(400) names what is wrong."""
    chr_id = str(body.get("chr") or "")
    members = {m["chr"] for m in skilltree.get("members") or []}
    if chr_id not in members:
        raise BoardTrialError(400, f"unknown holomem {chr_id!r}")
    nodes_raw = body.get("nodes")
    if not isinstance(nodes_raw, list):
        raise BoardTrialError(400, "need 'nodes': a list of node ids")
    known = set(skilltree.get("nodes") or {}) | set(SOCKETS)
    nodes = sorted({str(n) for n in nodes_raw})
    bad = [n for n in nodes if n not in known]
    if bad:
        raise BoardTrialError(400, f"unknown node id(s): {bad[:5]}")
    card_connect = skilltree.get("card_connect") or {}
    slots: dict[str, str] = {}
    raw_slots = body.get("slots") or {}
    if not isinstance(raw_slots, Mapping):
        raise BoardTrialError(400, "'slots' must be {socket: card id}")
    for sock, card in raw_slots.items():
        if sock not in SOCKETS:
            raise BoardTrialError(400, f"unknown socket {sock!r}")
        if not card:
            continue
        if str(card) not in card_connect:
            raise BoardTrialError(400, f"{card}: no Connect effect in the catalogue")
        if sock != "S-001" and sock not in nodes:
            raise BoardTrialError(400, f"{sock} holds a card but is not unlocked")
        slots[sock] = str(card)
    if len(set(slots.values())) != len(slots):
        raise BoardTrialError(400, "a card can sit in one socket only")
    levels: dict[str, int] = {}
    raw_levels = body.get("levels") or {}
    if not isinstance(raw_levels, Mapping):
        raise BoardTrialError(400, "'levels' must be {card id: 1 | 2}")
    connect = skilltree.get("connect") or {}
    for card, level in raw_levels.items():
        effect = connect.get(card_connect.get(str(card))) or {}
        top = len(effect.get("levels") or [])
        if not top:
            raise BoardTrialError(400, f"{card}: no Connect effect in the catalogue")
        if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= top:
            raise BoardTrialError(400, f"{card}: Connect level must be 1..{top}")
        levels[str(card)] = level
    team = [str(c) for c in (body.get("team") or []) if c]
    if team and len(team) != 6:
        raise BoardTrialError(400, "need 'team': [leader, five members] or nothing")
    song = str(body.get("song") or "")
    difficulty = str(body.get("difficulty") or "EXPERT").upper()
    return {
        "chr": chr_id,
        "nodes": nodes,
        "slots": slots,
        "levels": levels,
        "team": team,
        "song": song,
        "difficulty": difficulty,
    }


def trial_state(real: Mapping, req: Mapping) -> tuple[dict, list[dict]]:
    """`(state, moved)`: the account's boards with the edited holomem's, and the cards the
    edit took off another board (`{card, chr, socket}`)."""
    state = copy.deepcopy(dict(real))
    placed = set(req["slots"].values())
    moved = []
    for chr_id, entry in state.items():
        if chr_id == req["chr"]:
            continue
        slots = dict((entry or {}).get("slots") or {})
        for sock, card in list(slots.items()):
            if card in placed:
                moved.append({"card": card, "chr": chr_id, "socket": sock})
                del slots[sock]
        if isinstance(entry, dict):
            entry["slots"] = slots
    state[req["chr"]] = {"nodes": list(req["nodes"]), "slots": dict(req["slots"])}
    return state, moved


def board_model(state: Mapping, skilltree: Mapping, card_levels: Mapping[str, int] | None = None):
    """The scoring `BoardModel` of `state`, converted as the refresh converts the account's
    (`build_board.build`, levels from each card's bloom), `card_levels` winning."""
    import build_board  # noqa: PLC0415

    from hbuilder.domain.board import board_from_mapping  # noqa: PLC0415
    from hbuilder.domain.collection import caps_by_rarity_from_mapping  # noqa: PLC0415

    caps = config.read_json(config.CAPS_PATH)
    document, _report, problems = build_board.build(
        dict(state),
        dict(skilltree),
        config.read_json(config.NODE_MASTER_PATH) or [],
        level=None,
        collection=config.read_json(config.COLLECTION_PATH) or {},
        caps_by_rarity=caps_by_rarity_from_mapping(caps) if caps else None,
        card_levels=card_levels,
    )
    return board_from_mapping(document, source="<board test>"), problems


def card_board_stats(model, card, leader_holomem: str | None) -> dict[str, int]:
    """What the boards add to one card's stats: per stat, flat plus `ceil(rate * stat)`, the
    terms `BoardModel.power_bonus_for` sums."""
    flat, rate = model._terms(card, leader_holomem)
    return {s: int(flat.get(s, 0.0) + math.ceil(rate.get(s, 0.0) * card.stat(s))) for s in STATS}


def _team_scores(req: Mapping, models: Mapping[str, Any]) -> dict:
    """Per board (`real`, `test`): the deck screen's lines, each card's board stats and, with a
    song, the Expected and Max scores of `req["team"]`."""
    import compare_view  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    from hbuilder.domain.collection import CollectionError  # noqa: PLC0415
    from hbuilder.domain.song import load_charts  # noqa: PLC0415
    from hbuilder.inputs import _LoadFailure, load_inputs  # noqa: PLC0415

    chart = None
    if req["song"]:
        charts_file = basis_mod.charts_path(req["difficulty"])
        library = load_charts(str(charts_file))
        chart = library.get(req["song"], req["difficulty"]) if library is not None else None
        if chart is None:
            raise BoardTrialError(400, f"song {req['song']!r}: no {req['difficulty']} chart on disk")
    try:
        raw_cards, owned, cfg, _prov = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
        cfg = dataclasses.replace(cfg, board=None)
        cards, _cb, cfg, _scenario = basis_mod.apply_basis(raw_cards, owned, cfg, "account")
    except _LoadFailure as exc:
        raise BoardTrialError(503, f"input data error (exit {exc.exit_code})") from exc
    except CollectionError as exc:
        raise BoardTrialError(400, f"CollectionError: {exc}") from exc
    ctx = compare_view.OverrideContext(basis_name="account", assume_level=None, assume_bloom=None)
    spec = {"label": "A", "cards": req["team"], "overrides": [None] * 6}
    try:
        team = compare_view.build_teams([spec], {c.id: c for c in cards}, {c.id: c for c in raw_cards}, ctx)[
            0
        ]["team"]
    except compare_view.CompareError as exc:
        raise BoardTrialError(exc.code, exc.message.replace("team A: ", "")) from exc
    cfg_off = dataclasses.replace(cfg, board=None)
    out: dict[str, Any] = {}
    for key, model in models.items():
        cfg_board = dataclasses.replace(cfg, board=model)
        panel = compare_view.panel_lines(team, cfg_board, cfg_off, chart=chart)
        row: dict[str, Any] = {
            "unit_score": panel["unit_score"],
            "overall_power": panel["overall_power"],
            "board_power": panel["board"],
            "cards": [
                {"id": c.id, "member": c.member, "board": card_board_stats(model, c, team.leader.member)}
                for c in (team.leader, *team.members)
            ],
        }
        if chart is not None:
            fig = row_detail.figures(team, chart, cfg_board)
            row["song_est"] = fig["song_est"]
            row["song_max"] = fig["song_max"]
            row["member_order"] = fig["member_order"]
        out[key] = row
    return out


def build(body: Mapping) -> dict:
    """The response document (module docstring). Raises BoardTrialError for a typed answer."""
    skilltree = config.read_json(config.SKILLTREE_PATH)
    if not skilltree:
        raise BoardTrialError(503, f"{config.SKILLTREE_PATH.name} is not on disk")
    req = parse(body, skilltree)
    try:
        real_state = config.read_board_state()
    except config.BoardStateError as exc:
        raise BoardTrialError(500, str(exc)) from exc
    state, moved = trial_state(real_state, req)
    real_model, _ = board_model(real_state, skilltree)
    test_model, problems = board_model(state, skilltree, req["levels"])
    out: dict[str, Any] = {"chr": req["chr"], "moved": moved, "problems": problems}
    if req["team"]:
        out["team"] = req["team"]
        out["song"] = req["song"] or None
        out["difficulty"] = req["difficulty"] if req["song"] else None
        out.update(_team_scores(req, {"real": real_model, "test": test_model}))
    return out
