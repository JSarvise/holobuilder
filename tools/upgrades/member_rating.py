"""One action across the charts credited to a single leader, keeping existing records."""

from __future__ import annotations

from collections.abc import Callable

import rating_mode
from hbweb.rating import _contender, _level

from hbuilder.domain.rating import rating_with, song_rating, top_songs
from upgrades import report


def selection(target: dict, level: int) -> list[dict]:
    """The Optimizer's playable songs and their alternate charts, nominal chart first."""
    person = target["holomem"]
    leader = rating_mode.holomem_names().get(person)
    if not leader:
        raise ValueError(f"unknown holomem {person}")
    songs, _ = rating_mode.song_pool(person, max_level=level, owned_only=True)
    if not songs:
        raise ValueError("No playable Rating song for this holomem at this level")
    result = []
    for song in songs:
        alternate = _contender(song, level).get("contender")
        for chart in [song, *([alternate] if alternate else [])]:
            music = song["music_id"]
            difficulty = chart["difficulty"]
            result.append(
                dict(
                    target,
                    song=music,
                    difficulty=difficulty,
                    leader_member=leader,
                    key=f"{target['key']}/{music}/{difficulty}",
                )
            )
    return result


def bars(best: dict[str, int]) -> dict[str, int]:
    """What each song has to reach to change a Rating whose songs are at `best`."""
    third = top_songs(best)[-1][1] if len(best) >= 3 else 0
    return {song: max(third, rating) for song, rating in best.items()}


def _song_rows(charts: list[dict], inputs: dict, name: str) -> list[dict]:
    by_song: dict[str, list[dict]] = {}
    for chart in charts:
        source = inputs[chart["key"]]["actions"][name]
        by_song.setdefault(chart["song"], []).append(
            dict(source, song=chart["song"], difficulty=chart["difficulty"])
        )
    rows = []
    for choices in by_song.values():
        # A tie in rating keeps the nominal chart, as in the Optimizer.
        start = max(choices, key=lambda a: song_rating(a["before_points"]))
        best = max(choices, key=lambda a: song_rating(a["after_points"]))
        row = dict(
            best,
            before=start["before"],
            before_points=start["before_points"],
            before_difficulty=start["difficulty"],
        )
        row["gain_points"] = row["after_points"] - row["before_points"]
        if start is not best:
            row["replaces"] = report.replacements(row)
        rows.append(row)
    before: dict[str, int] = {row["song"]: song_rating(row["before_points"]) for row in rows}
    need = bars(before)
    for row in rows:
        # A team is planned only where it could change the Rating: a song that ends under that can
        # have a better one, and its figure is the least the action gives.
        row["least"] = row.get("checked") == "plan" and song_rating(row["after_points"]) < need[row["song"]]
    return rows


def _rating(current: dict, charts: list[dict], inputs: dict, name: str, *, power: bool) -> int:
    scores: dict[str, int] = {}
    for chart in charts:
        row = inputs[chart["key"]]["actions"][name]
        score = row["before_points"]
        if power:
            score *= 1 + row["power_up_pct"] / 100
            if abs(score - round(score)) < 1e-8:
                score = round(score)
        music = chart["song"]
        scores[music] = max(scores.get(music, 0), song_rating(score))
    return rating_with(current, scores)


class Rating:
    def __init__(self, target: dict, settings: dict, emit: Callable[[dict], None]) -> None:
        self.target = target
        self.emit = emit
        self.focus = settings.get("focus")
        self.charts = selection(target, _level(settings.get("max_level")))
        self.gains: dict[str, int] = {}
        records = rating_mode.current_per_song(rating_mode.rating_doc(), target["holomem"])
        self.current = {music: record["rating"] for music, record in records.items()}
        self.pending: dict[tuple[str, str], dict] = {}

    def combine(self, evaluation: dict) -> dict:
        inputs = evaluation["objectives"]
        target = dict(self.target, actions={}, unit="rating", songs=len({c["song"] for c in self.charts}))
        actions: dict = {}
        errors = {
            name: row for obj in inputs.values() for name, row in obj["actions"].items() if "error" in row
        }
        target["actions"].update(errors)
        for name, info in evaluation["actions"].items():
            if name in errors:
                continue
            rows = _song_rows(self.charts, inputs, name)
            before = _rating(self.current, self.charts, inputs, name, power=False)
            power = _rating(self.current, self.charts, inputs, name, power=True)
            after = rating_with(self.current, {r["song"]: song_rating(r["after_points"]) for r in rows})
            featured = max(
                rows,
                key=lambda r: (
                    after
                    - rating_with(
                        self.current,
                        {
                            s["song"]: song_rating(s["before_points" if s is r else "after_points"])
                            for s in rows
                        },
                    ),
                    r["gain_points"],
                ),
            )
            target.update(base=before, base_served=before)
            if self.focus and featured["focus"] != self.focus:
                continue
            gain = after - before
            pu = min(gain, max(0, power - before))
            scale = 100 / before if before else 0
            row = {
                k: featured[k]
                for k in (
                    "kind",
                    "card",
                    "role",
                    "where",
                    "before",
                    "after",
                    "replaces",
                    "connect",
                    "focus",
                    "slot",
                    "rank",
                    "team",
                    "status",
                )
            }
            if any(r.get("checked") == "opening" for r in rows):
                row.update(checked="opening", status="provisional")
            elif all(r.get("checked") == "plan" for r in rows):
                row.update(checked="plan", status="confirmed")
            elif any("checked" in r for r in rows):
                row["checked"] = "full" if all(r.get("checked") == "full" for r in rows) else "swap"
            row.update(
                before_points=before,
                after_points=after,
                gain_points=gain,
                unit="rating",
                gain_pct=(gain - pu) * scale,
                gain_with_power_up_pct=gain * scale,
                own_pct=(gain - pu) * scale,
                power_up_pct=pu * scale,
                total_pct=gain * scale,
                featured_song=featured["song"],
                songs=[
                    {
                        k: song[k]
                        for k in (
                            "song",
                            "difficulty",
                            "before_difficulty",
                            "before_points",
                            "after_points",
                            "before",
                            "after",
                            "role",
                            "replaces",
                            "connect",
                            "least",
                        )
                    }
                    for song in rows
                ],
            )
            actions[name] = info
            target["actions"][name] = row
        return {"objectives": {self.target["key"]: target}, "actions": actions}

    def progress(self, event: dict) -> None:
        """A provisional and a planned total each require their own complete set of charts."""
        for stage in ("provisional", "confirmed"):
            if stage not in event:
                continue
            event = dict(event)
            partial = event.pop(stage)
            name = event["card"]
            key = stage, name
            inputs = self.pending.setdefault(key, {})
            inputs.update(partial["objectives"])
            if len(inputs) == len(self.charts):
                event[stage] = self.combine(dict(partial, objectives=self.pending.pop(key)))
                if stage == "provisional":
                    rows = event[stage]["objectives"][self.target["key"]]["actions"]
                    if name in rows:
                        self.gains[name] = rows[name]["gain_points"]
        self.emit(event)
