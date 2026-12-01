"""`POST /api/sandbox` -- one hand-built team's figures, at the player's slot order or at
the best one, without a search.

READS ONLY (tools/web/test_no_writes.py). It reuses Compare's parsing, catalogue loading,
per-card overrides and captured board (`compare_view`), and the domain scorers, so a team
scores here exactly as it does in Compare.

Request body::

    {"mode": "song" | "across" | "rank",
     "team": [leader, m1..m5],
     "overrides": [null | {"level": int, "bloom": int, "sp": int 0..4}] * 6,
     "order": [5 member ids]  |  "follow": "song" | "all",     # order wins; default "song"
     "pins": [{"card": id, "window": int >= 1, "state": "fire" | "miss"}],
     "song": "m0334", "difficulty", "basis", "assume_level", "assume_bloom",
     "platform", "uptime_model", "auto", "multi", "max_level", "min_level"}

`song` scores the focused song at the order (Expected, Max, Floor, the 120-order ladder,
Unit Score and Overall Power, the timeline, and the run law under the pins); `across` plays
every song of the song settings at that one order and names the order best on average;
`rank` prices each ACTIVE window's miss on the focused song. Pins change only `song`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

import compare_view
import row_detail
from compare_view import CompareError

from hbuilder.domain.board import BoardError
from hbuilder.domain.song import SongError, overall_power_for, score_song_detailed, timeline
from hbuilder.domain.song_distribution import run_score_distribution
from hbuilder.domain.song_rank import (
    score_team_at_order,
    score_team_ceiling,
    score_team_on_chart,
    score_team_orders,
)
from hbuilder.domain.team import MEMBER_COUNT

MODES = ("song", "across", "rank")
FOLLOW = ("song", "all")
PIN_STATES = {"fire": True, "miss": False}
# orders this close to the one above them share a group on the ladder
LADDER_GROUP = 0.001
# the ranking reads only each forced run's mean, which binning keeps
RANK_CAP = 2000


# ---------------------------------------------------------------------------
# request parsing
# ---------------------------------------------------------------------------
def _parse_order(raw: object, member_ids: list[str]) -> tuple[str, ...]:
    order = tuple(str(c) for c in raw) if isinstance(raw, list) else ()
    if len(order) != MEMBER_COUNT or sorted(order) != sorted(member_ids):
        raise CompareError(400, f"'order' must list the team's {MEMBER_COUNT} members once each")
    return order


def _parse_pins(raw: object) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CompareError(400, "'pins' must be a list of {card, window, state}")
    pins = []
    for pin in raw:
        window = pin.get("window") if isinstance(pin, Mapping) else None
        if (
            not isinstance(pin, Mapping)
            or not isinstance(pin.get("card"), str)
            or isinstance(window, bool)
            or not isinstance(window, int)
            or window < 1
            or pin.get("state") not in PIN_STATES
        ):
            raise CompareError(
                400, f"bad pin {pin!r}: needs a card id, a window number from 1 and a state 'fire' or 'miss'"
            )
        pins.append({"card": pin["card"], "window": window, "state": pin["state"]})
    return pins


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------
def _at_order(team, chart, cfg, order, setup: dict) -> tuple[float, float]:
    """`(total, deck_power)` of the team played at `order`: the one-order walk
    (`only_order`), the total that order gets in the full walk; the full walk itself when
    the one order cannot be walked alone (as `score_team_ceiling` does)."""
    power = overall_power_for(tuple(team.members), team.leader, cfg) if cfg.song_absolute_deck_power else None
    got = score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg,
        deck_power=power,
        auto=cfg.song_auto,
        team_setup=setup,
        only_order=order,
    )
    if got and tuple(got[0].member_order) == order and got[0].total_score != float("-inf"):
        return got[0].total_score, got[0].deck_power
    return score_team_at_order(team, chart, cfg, order), score_team_on_chart(team, chart, cfg).deck_power


def _common(team, charts, cfg) -> dict:
    """The one order with the best mean over `charts` (equal weights), and each song's
    cost of playing it instead of its own best."""
    order, _mean, per = row_detail._common_order(team, charts, cfg, [1 / len(charts)] * len(charts))
    by_id = {c.music_id: c for c in charts}
    return {
        "order": list(order),
        "mean": sum(total for _m, total, _best in per) / len(per),
        "songs": [
            {
                "music_id": m,
                "difficulty": by_id[m].difficulty,
                "expected": total,
                "song_best": best,
                "cost": best - total,
            }
            for m, total, best in per
        ],
    }


def _ladder(totals: dict) -> list[dict]:
    """Every order by total, best first: rank, gap to the best, and a group number shared
    by orders within 0.1 % of the group's top."""
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])
    best = ranked[0][1]
    out, group, top = [], 0, best
    for rank, (order, total) in enumerate(ranked, 1):
        if total < top * (1 - LADDER_GROUP):
            group, top = group + 1, total
        out.append({"order": list(order), "total": total, "rank": rank, "gap": best - total, "group": group})
    return out


def _windows(drawing: dict) -> dict[str, list[dict]]:
    """Each member's ACTIVE windows as the timeline lists them; window N is item N-1."""
    return {lane["card_id"]: lane["active"] for lane in drawing["lanes"]}


def _percentile(law: list, score: float) -> float:
    """The share of normal runs scoring at most `score`, in percent."""
    return round(100 * sum(p for v, p in law if v <= score), 1)


def _pinned(team, chart, cfg, order, power, drawing, pins) -> dict:
    """The run law under the pins over the normal one. A pin whose card is not a member,
    or whose window number is past that card's windows on this song, is dropped; a pin on
    a window that scores nothing (e.g. it lies past the last note) is kept and listed as
    inert."""
    windows = _windows(drawing)
    forced: dict = {}
    applied, dropped = [], []
    for pin in pins:
        lane = windows.get(pin["card"])
        if lane is None:
            dropped.append({**pin, "reason": "card not in the team"})
        elif pin["window"] > len(lane):
            dropped.append({**pin, "reason": f"the card has {len(lane)} windows on this song"})
        else:
            start = lane[pin["window"] - 1]["start"]
            forced[pin["card"], start] = PIN_STATES[pin["state"]]
            applied.append({**pin, "start": start})
    members = tuple(team.members)
    law = run_score_distribution(members, team.leader, chart, cfg, order, power, forced=forced)
    unmatched = set(law.pop("unmatched"))
    normal = run_score_distribution(members, team.leader, chart, cfg, order, power, keep_law=True)
    full = normal.pop("law")
    return {
        "applied": applied,
        "dropped": dropped,
        "inert": [p for p in applied if (p["card"], p["start"]) in unmatched],
        "mean": law["mean"],
        "percentile": _percentile(full, law["mean"]),
        "distribution": law,
        "normal": normal,
    }


def _floor(team, chart, cfg, order, power, drawing) -> float:
    """The run with every ACTIVE window missing."""
    forced = {(card, w["start"]): False for card, ws in _windows(drawing).items() for w in ws}
    return run_score_distribution(tuple(team.members), team.leader, chart, cfg, order, power, forced=forced)[
        "mean"
    ]


def _rank(team, chart, cfg, order, power, drawing) -> list[dict]:
    """Each ACTIVE window's chance x (mean when it fires - mean when it misses), highest first."""
    rows = []
    for card, ws in _windows(drawing).items():
        for n, w in enumerate(ws, 1):
            fire, miss = (
                run_score_distribution(
                    tuple(team.members),
                    team.leader,
                    chart,
                    cfg,
                    order,
                    power,
                    cap=RANK_CAP,
                    forced={(card, w["start"]): state},
                )["mean"]
                for state in (True, False)
            )
            chance = w["probability"]
            rows.append(
                {
                    "card": card,
                    "window": n,
                    "start": w["start"],
                    "chance": chance,
                    "fire": fire,
                    "miss": miss,
                    "cost": chance * (fire - miss),
                }
            )
    return sorted(rows, key=lambda r: -r["cost"])


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build_sandbox(body: Mapping) -> dict:
    """The response document. Raises CompareError for a typed HTTP answer."""
    mode = body.get("mode")
    if mode not in MODES:
        raise CompareError(400, f"'mode' must be one of {list(MODES)}")
    ids = [str(c).strip() for c in body.get("team") or []] if isinstance(body.get("team"), list) else []
    if len(ids) != MEMBER_COUNT + 1:
        raise CompareError(
            400, f"need {MEMBER_COUNT + 1} card ids in 'team' (leader + {MEMBER_COUNT} members)"
        )
    ov_raw = body.get("overrides")
    ov_raw = ov_raw if isinstance(ov_raw, list) else []
    overrides = [compare_view._parse_override(o) for o in ov_raw[: MEMBER_COUNT + 1]]
    overrides += [None] * (MEMBER_COUNT + 1 - len(overrides))
    pins = _parse_pins(body.get("pins"))
    follow = body.get("follow") or "song"
    if body.get("order") is None and follow not in FOLLOW:
        raise CompareError(400, f"'follow' must be one of {list(FOLLOW)}")

    A = compare_view.parse_assumptions({**body, "board": "captured", "across": False})
    chart, _none, _difficulty = compare_view.load_song_charts(A)
    if chart is None and (mode != "across" or (body.get("order") is None and follow == "song")):
        raise CompareError(400, "need a 'song'")
    charts: list = []
    if mode == "across" or (body.get("order") is None and follow == "all"):
        _chart, charts, _difficulty = compare_view.load_song_charts(
            compare_view.parse_assumptions({**body, "song": "", "across": True})
        )

    raw_cards, cards, _basis, cfg, ma_scenario = compare_view.load_scoring_inputs(A)
    ctx = compare_view.OverrideContext(
        basis_name=A["basis"], assume_level=A["assume_level"], assume_bloom=A["assume_bloom"]
    )
    spec = {"label": "sandbox", "cards": ids, "overrides": overrides}
    (built,) = compare_view.build_teams([spec], {c.id: c for c in cards}, {c.id: c for c in raw_cards}, ctx)
    team = built["team"]
    cfg_off = dataclasses.replace(cfg, board=None)
    cfg_team = dataclasses.replace(cfg, board=compare_view.captured_board(ma_scenario))

    try:
        best = score_team_on_chart(team, chart, cfg_team) if chart is not None else None
        common = _common(team, charts, cfg_team) if charts else None
        if body.get("order") is not None:
            order, source = _parse_order(body["order"], [m.id for m in team.members]), "given"
        elif follow == "all":
            order, source = tuple(common["order"]), "all"  # type: ignore[index]
        else:
            order, source = tuple(best.member_order), "song"  # type: ignore[union-attr]
        out = {"mode": mode, "order": list(order), "order_source": source, "slots": built["slots"]}
        if mode == "across":
            out.update(_across(team, charts, cfg_team, order, common))  # type: ignore[arg-type]
            return out
        assert chart is not None and best is not None  # a song was required above
        expected, power = _at_order(team, chart, cfg_team, order, {})
        drawing = timeline(team.members, chart, cfg_team, order, team.leader)
        if mode == "rank":
            out["rows"] = _rank(team, chart, cfg_team, order, power, drawing)
            return out
        ladder = _ladder(score_team_orders(team, chart, cfg_team))
        mine = next(e for e in ladder if tuple(e["order"]) == order)
        out.update(
            {
                "music_id": chart.music_id,
                "difficulty": chart.difficulty,
                "expected": expected,
                "deck_power": power,
                "best": {"order": list(best.member_order), "expected": best.total_score},
                "rank": mine["rank"],
                "gap": mine["gap"],
                "ladder": ladder,
                "max": score_team_ceiling(team, chart, cfg_team, order),
                "floor": _floor(team, chart, cfg_team, order, power, drawing),
                "unit_score": row_detail.unit_score_block(team, cfg_team, cfg_off, order, chart),
                "timeline": drawing,
            }
        )
        if pins:
            out["pins"] = _pinned(team, chart, cfg_team, order, power, drawing, pins)
        return out
    except (BoardError, SongError, ValueError) as exc:
        raise CompareError(400, f"{type(exc).__name__}: {exc}") from exc


def _across(team, charts, cfg, order, common) -> dict:
    """Every song at the one order, their mean, and the order best on average."""
    if tuple(common["order"]) == order:
        songs = [{k: s[k] for k in ("music_id", "difficulty", "expected")} for s in common["songs"]]
    else:
        setup: dict = {}
        songs = [
            {
                "music_id": c.music_id,
                "difficulty": c.difficulty,
                "expected": _at_order(team, c, cfg, order, setup)[0],
            }
            for c in charts
        ]
    return {
        "songs": songs,
        "mean": sum(s["expected"] for s in songs) / len(songs),
        "best_order": common,
    }
