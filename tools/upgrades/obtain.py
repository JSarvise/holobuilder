"""Where a card can be pulled: the banners open at an instant, from the account's gacha sync
(`data/gacha`: `rates.jsonl`, `banners.jsonl`, `snapshots/<sync>.json`), and each card's chance
in one ten-pull (9 ordinary slots + 1 fixed slot) from that sync's published table. Standard
library only.

The engine orders its new cards by `origin_of` at the last sync (`origins(gacha, None)`); the page
shows the banners open now.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

STANDARD = "gacha-common-normal-001"
SCALE = 10_000_000  # published probabilities are parts per ten million

EVENT = "event"  # featured on an open banner other than the standard one
PICK = "pick"  # one of the cards the player can choose on an open "Take your pick!" banner
STANDARD_POOL = "standard"
OPEN_POOL = "open_pool"  # in an open banner's pool, not featured
CATALOGUE = "catalogue"  # on no open banner
ORIGIN_RANK = {EVENT: 0, PICK: 1, STANDARD_POOL: 2, OPEN_POOL: 3, CATALOGUE: 4}


def jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_bytes().splitlines() if x.strip()]


def odds(slots: list[tuple[int, int]]) -> tuple[float, float]:
    """(chance of at least one, expected copies) for pairs of (slot count, published
    probability in parts per ten million)."""
    if any(n < 0 or not 0 <= w <= SCALE for n, w in slots):
        raise ValueError("invalid count or weight")
    mean = sum(n * w for n, w in slots) / SCALE
    if any(n and w == SCALE for n, w in slots):
        return 1.0, mean
    log_miss = math.fsum(n * math.log1p(-w / SCALE) for n, w in slots if n)
    return -math.expm1(log_miss), mean


def table(banner: dict, result: dict) -> tuple[str, dict[str, int], dict[str, int]]:
    """(status, ordinary slot weights, fixed slot weights) of a banner's published table, checked
    against its listing (featured cards, a selection banner's choice)."""
    pick = banner["type"] == 2
    data = result["card_select" if pick else "normal"]
    if "error" in data:
        return "error", {}, {}
    selected = banner.get("card_select", {}).get("selected_card_ids", [])
    expected = set(selected if pick else banner.get("pickup_card_ids", []))
    incomplete = pick and not selected
    slots: list[dict[str, int]] = []
    for key in ("normal", "fixed"):
        groups = data[key]
        total = sum(g["ppm"] for g in groups)
        if total != (9_900_000 if incomplete else SCALE):
            raise ValueError("a table whose groups do not add up")
        weights = {}
        raised = set()
        for g in groups:
            if not 0 <= g["ppm"] - sum(c["ppm"] for c in g["cards"]) < len(g["cards"]):
                raise ValueError("a group whose cards do not add up")
            for c in g["cards"]:
                cid = c["card_id"]
                if cid in weights or not 0 <= c["ppm"] <= SCALE:
                    raise ValueError("a card twice or out of range")
                weights[cid] = c["ppm"]
                if c.get("is_rate_up"):
                    raised.add(cid)
        if raised != expected:
            raise ValueError("featured cards that are not the listing's")
        slots.append(weights)
    if incomplete:
        return "unselected", {}, {}
    return "selected" if pick else "normal", slots[0], slots[1]


def origins(gacha: Path, now: float | None) -> dict:
    """The banners open at `now` (unix seconds; None: the last sync), from the last sync at or
    before it, and per 5-star card the ways to pull it.

    A way with `pick` is a card the player can choose on a "Take your pick!" banner and has not
    chosen there. The banner's table is the one of its present choice, or is incomplete while there
    is none, so the way has no chance (`p_10`, `e_10` None)."""
    rates = jsonl(gacha / "rates.jsonl")
    out: dict = {"instant": None, "banners": [], "cards": {}}
    if not rates:
        return out
    syncs = sorted({r["synced_at"] for r in rates})
    before = [s for s in syncs if now is None or s <= now]
    latest = max(before) if before else syncs[0]
    instant = latest if now is None else now
    out["instant"] = instant
    out["sync"] = latest
    windows = {b["gacha_id"]: b for b in jsonl(gacha / "banners.jsonl")}
    snap = gacha / "snapshots" / f"{latest}.json"
    if snap.is_file():
        listing = [g for grp in json.loads(snap.read_bytes())["list"]["gacha_groups"] for g in grp["gachas"]]
    else:
        listing = [{**(b.get("raw") or {}), **b} for b in windows.values()]
    by_id = {r["gacha_id"]: r for r in rates if r["synced_at"] == latest}
    for g in listing:
        gid = g["gacha_id"]
        w = windows.get(gid, {})
        start, end = w.get("start_time"), w.get("end_time")
        if (start and start > instant * 1000) or (end and end < instant * 1000):
            continue
        b = dict(g, pickup_card_ids=g.get("pickup_card_ids") or w.get("pickup_card_ids") or [])
        info: dict = {
            "gacha_id": gid,
            "name": g.get("name") or w.get("name") or gid,
            "end": end / 1000 if end else None,
            "standard": gid == STANDARD,
            "featured": [],
            "status": None,
        }
        row = by_id.get(gid)
        normal: dict = {}
        fixed: dict = {}
        if row is None:
            info["status"] = "no table"
        else:
            try:
                status, normal, fixed = table(b, row)
                info["status"] = status
            except (ValueError, KeyError, TypeError):
                info["status"] = "invalid table"
        pickable: list[str] = []
        if b.get("type") == 2:
            select = b.get("card_select") or {}
            featured = list(select.get("selected_card_ids") or [])
            pickable = [c for c in select.get("selectable_card_ids") or [] if c not in featured]
        else:
            featured = list(b["pickup_card_ids"])
        info["featured"] = featured
        info["pickable"] = pickable
        out["banners"].append(info)
        for cid, wn in normal.items():
            if cid.split("-")[2] != "5" or cid in pickable:
                continue
            p, mean = odds([(9, wn), (1, fixed.get(cid, 0))])
            out["cards"].setdefault(cid, []).append(
                {
                    "gacha_id": gid,
                    "banner": info["name"],
                    "featured": cid in featured,
                    "pick": False,
                    "standard": info["standard"],
                    "p_10": p,
                    "e_10": mean,
                    "end": info["end"],
                }
            )
        for cid in [*featured, *pickable]:
            if cid in pickable or cid not in normal:
                out["cards"].setdefault(cid, []).append(
                    {
                        "gacha_id": gid,
                        "banner": info["name"],
                        "featured": cid in featured,
                        "pick": cid in pickable,
                        "standard": False,
                        "p_10": None,
                        "e_10": None,
                        "end": info["end"],
                    }
                )
    return out


def last_featured(gacha: Path, now: float) -> dict[str, dict]:
    """Per card, the last banner that featured it and had closed by `now` (unix seconds): its name,
    start and end (unix seconds). Of two banners with the same end (a "Take your pick!" banner and
    its plain twin) the plain one names it."""
    out: dict[str, dict] = {}
    for b in jsonl(gacha / "banners.jsonl"):
        end = b.get("end_time")
        if not end or end > now * 1000:
            continue
        start = b.get("start_time")
        for cid in b.get("pickup_card_ids") or []:
            prev = out.get(cid)
            if prev is None or end / 1000 > prev["end"] or (end / 1000 == prev["end"] and b.get("type") != 2):
                out[cid] = {
                    "banner": b.get("name") or b.get("gacha_id"),
                    "start": start / 1000 if start else None,
                    "end": end / 1000,
                }
    return out


def origin_of(card: str, orig: dict) -> tuple[str, dict | None]:
    """(origin, the best way to pull it): featured on an open non-standard banner, else a card to
    choose on an open banner, else the standard banner, else an open banner's pool, else none."""
    ways = orig["cards"].get(card) or []
    featured = [w for w in ways if w["featured"] and not w["standard"]]
    if featured:
        return EVENT, max(featured, key=lambda w: w["p_10"] or 0.0)
    pick = [w for w in ways if w.get("pick")]
    if pick:
        return PICK, pick[0]
    std = [w for w in ways if w["standard"]]
    if std:
        return STANDARD_POOL, std[0]
    if ways:
        return OPEN_POOL, max(ways, key=lambda w: w["p_10"] or 0.0)
    return CATALOGUE, None


def bloom_of(card: str, orig: dict) -> dict:
    """How a bloom of an owned card is obtained: `copy`, the best way to pull another copy on the
    banners open now (None: on none of them), and `stone`, whether a Bloom Stone serves (5-star
    cards only). What each bloom takes is not in the data."""
    return {"copy": origin_of(card, orig)[1], "stone": card.split("-")[2] == "5"}


def new_cards(catalogue: list[dict], owned: set[str], orig: dict) -> list[str]:
    """Every 5-star the account does not own, ordered by origin then id."""
    new = [
        c["id"]
        for c in catalogue
        if c["id"].split("-")[2] == "5" and c["id"] not in owned and c.get("member")
    ]
    new.sort(key=lambda c: (ORIGIN_RANK[origin_of(c, orig)[0]], c))
    return new
