"""Holomem board budgets from the snapshot and the achievement ladder.

Training is a points scenario. It does not change any playable card, spend materials,
or award EXP for a tier the account had already reached.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from hbweb import achievements

from hbuilder import paths

LEVELS = "absolute_card_level_sum_by_card_id"
TRAIN = "increment_card_level_limit_break_count"
BEST_TRAIN = "absolute_card_level_limit_break"
BLOOMS = "increment_card_upgrade_potential_count"
BEST_BLOOM = "absolute_card_upgrade_potential"
RANK = "absolute_character_level"
UNIQUE = "absolute_card_get_unique_count"
GET = "increment_card_get_count"
COSTUME = "absolute_costume_get_count"


def character(card: str) -> str:
    return "chr-" + card.split("-")[1]


def project(h: dict, levels: achievements.Levels, progress: dict[str, int]) -> int:
    """Close rank rewards to a fixed point, always recalculating from the observed EXP."""
    rank = h["rank"]
    while True:
        targets = {**progress, RANK: rank}
        exp = h["exp"] + sum(
            tier["exp"]
            for mission in h["achievements"]
            for tier in mission["tiers"]
            if mission["kind"] in targets and mission["progress"] < tier["t"] <= targets[mission["kind"]]
        )
        new = levels.rank(exp)
        if new == rank:
            return rank
        rank = new


class Ranks:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.base: dict[str, dict] = {}
        self.training: dict[str, dict] = {}
        self.levels: dict[str, achievements.Levels] = {}
        self.people: dict[str, dict] = {}
        self.costumes: set[str] = set()
        self.cards: dict[str, dict] = {}
        self.warning = ""
        try:
            self._read()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.base.clear()
            self.warning = f"Holomem Rank projection unavailable ({exc})."
            if self.mode == "reachable":
                self.warning += " Keeping current points."

    def _read(self) -> None:
        snapshot = json.loads((paths.DUMPS / "account_snapshot_main.json").read_bytes())
        tables = {k: achievements.table(k) for k in (*achievements.REQUIRED_TABLES, "Card", "CardLevelLimit")}
        if not all(tables.values()) or not all(snapshot.get(k) for k in ("characters", "missions", "cards")):
            raise ValueError("missing achievements or card data")
        groups: dict[str, list] = defaultdict(list)
        for row in tables["CharacterLevel"] or []:
            groups[row["data"]["groupId"]].append(row["data"])
        groups_by_id = {r["id"]: r["data"].get("characterLevelGroupId") for r in tables["Character"] or []}
        caps: dict[str, tuple[int, int]] = {}
        for row in tables["CardLevelLimit"] or []:
            d = row["data"]
            g = d["groupId"]
            caps[g] = max(caps.get(g, (0, 0)), (int(d["levelLimit"]), int(d.get("limitBreakCount", 0))))
        self.cards = {r["id"]: r["data"] for r in tables["Card"] or []}
        for entry in snapshot["cards"]:
            data = self.cards[entry["card_id"]]
            cid = data["characterId"]
            if data.get("rewardCostumeId"):
                self.costumes.add(data["rewardCostumeId"])
            level, lb = caps[data["cardLevelLimitGroupId"]]
            target = self.training.setdefault(cid, {LEVELS: 0, TRAIN: 0, BEST_TRAIN: 0})
            target[LEVELS] += level
            target[TRAIN] += lb
            target[BEST_TRAIN] = max(target[BEST_TRAIN], lb)
        holomems = achievements.build(snapshot, tables)["holomems"]
        if len(holomems) != len(snapshot["characters"]):
            raise ValueError("incomplete character data")
        for h in holomems:
            cid = h["id"]
            group = groups_by_id[cid]
            if not groups.get(group):
                raise ValueError("missing character level group")
            levels = self.levels[cid] = achievements.Levels(groups[group])
            self.people[cid] = h
            reachable = project(h, levels, self.training.get(cid, {}))
            selected = {"mine": h["rank"], "reachable": reachable, "all50": 50}[self.mode]
            pts = levels.points[selected]
            self.base[cid] = dict(
                mine=h["rank"],
                reachable=reachable,
                after=selected,
                points_before=pts,
                points_after=pts,
                estimate=self.mode == "reachable",
            )

    def for_action(self, change: tuple[str, str] | None, states: dict[str, Any]) -> dict[str, dict]:
        if not change or self.mode != "reachable" or not self.base:
            return self.base
        kind, card = change
        cid = character(card)
        if cid not in self.base:
            return self.base
        h = self.people[cid]
        target = dict(self.training.get(cid, {}))
        now = {m["kind"]: m["progress"] for m in h["achievements"]}
        if kind == "new":
            costume = self.cards.get(card, {}).get("rewardCostumeId")
            for key, delta in (
                (UNIQUE, 1),
                (GET, 1),
                (COSTUME, int(bool(costume and costume not in self.costumes))),
                (LEVELS, 80),
                (TRAIN, 4),
            ):
                target[key] = max(target.get(key, 0), now.get(key, 0)) + delta
            target[BEST_TRAIN] = max(4, target.get(BEST_TRAIN, 0))
        else:
            target[BLOOMS] = now.get(BLOOMS, 0) + 1
            target[BEST_BLOOM] = states[card].bloom + 1
        after = project(h, self.levels[cid], target)
        return {
            **self.base,
            cid: dict(self.base[cid], after=after, points_after=self.levels[cid].points[after]),
        }

    def grants(self, current: dict, change: tuple[str, str] | None, states: dict) -> dict:
        if self.mode != "reachable":
            return current
        ranks = self.for_action(change, states)
        return {**current, **{c: v["points_after"] for c, v in ranks.items()}}
