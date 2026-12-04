"""Challenge Live ("LiveTower" in the game's client): its towers, stages and rules.

A tower is a list of stages. A stage offers a few songs and is cleared by reaching its target
score in ANY one of them; a cleared stage cannot be played again. Everything that varies (how
many towers and stages, songs, targets, bonuses, rewards, which stages must be played) is read
from the master tables and nothing here assumes today's values.

The rules, and how each is known (`RULES`; evidence in docs/dev/research/challenge-live/):

  * the Unit Score gate compares the UNIT SCORE WITH THE SONG CHOSEN, PLUS THE BONUS, with the
    stage's B threshold; the screen shows that base and the bonus apart;
  * every card of a bonus holomem raises the bonus by the stage's permil, summed over the five;
  * the bonus multiplies each note's score before the note is rounded up, so the score has to be
    walked with it: the finished score times the bonus is not the game's number;
  * a score well above the target may skip stages, never past one that must be played. How many
    it skips is NOT known: `skip_rule` is a parameter of whoever plans, never a fact.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# the mission the game counts the cleared stages of a tower with: `<prefix><tower id>-<step>`
CLEAR_COUNT_MISSION = "absolute_live_tower_stage_clear_count-"


@dataclass(frozen=True)
class Reward:
    kind: str  # the ResourceType without its prefix: "ITEM", "STONE_TOTAL"...
    item_id: str  # "" when the kind says it all
    quantity: int


@dataclass(frozen=True)
class Stage:
    tower_id: str
    number: int
    song_ids: tuple[str, ...]
    clear_score: int
    bonus_chr_ids: tuple[str, ...] = ()
    bonus_permil: int = 0  # of ONE card of a bonus holomem
    must_play: bool = False  # a higher stage's score never skips it
    unit_s: int = 0
    unit_a: int = 0
    unit_b: int = 0  # the Unit Score the stage asks for, bonus included
    rewards: tuple[Reward, ...] = ()

    def team_permil(self, chr_ids: Iterable[str]) -> int:
        """The bonus of a team, from its five members' characters."""
        return self.bonus_permil * sum(1 for c in chr_ids if c in self.bonus_chr_ids)

    @property
    def formation(self) -> tuple[int, tuple[str, ...]] | None:
        """`ScoringConfig.formation` of a run of this stage; None when it has no bonus."""
        if self.bonus_permil <= 0 or not self.bonus_chr_ids:
            return None
        return self.bonus_permil, tuple(sorted(set(self.bonus_chr_ids)))

    def can_start(self, unit_total: int) -> bool:
        """Whether the game lets a team start (`unit_total` with its bonus). A stage without a
        B threshold asks for none."""
        return self.unit_b <= 0 or unit_total >= self.unit_b

    def unit_grade(self, unit_total: int) -> str | None:
        """S, A or B (`unit_total` with bonus); None under B, or when the stage grades nothing."""
        if self.unit_b <= 0:
            return None
        for grade, need in (("S", self.unit_s), ("A", self.unit_a), ("B", self.unit_b)):
            if unit_total >= need:
                return grade
        return None


@dataclass(frozen=True)
class Tower:
    id: str
    kind: str  # "PERMANENT" | "EVENT" | ...
    start_ms: int = 0
    end_ms: int = 0  # 0: it has no end
    priority: int = 0
    stages: tuple[Stage, ...] = field(default=())

    def stage(self, number: int) -> Stage | None:
        return next((s for s in self.stages if s.number == number), None)


def unit_bonus(unit: int, permil: int) -> int:
    """The "+N" the game shows under a Unit Score: whole points, rounded down."""
    return unit * permil // 1000 if unit > 0 and permil > 0 else 0


def next_stage(tower: Tower, cleared: int) -> Stage | None:
    """The stage to play after clearing up to `cleared`; None at the top."""
    return next((s for s in tower.stages if s.number > cleared), None)


# What a score clears: (tower, stage played, score) -> the last stage number cleared, or None.
SkipRule = Callable[[Tower, Stage, int], "int | None"]


def no_skips(_tower: Tower, stage: Stage, score: int) -> int | None:
    """Only the stage played: what is certain."""
    return stage.number if score >= stage.clear_score else None


def skips_by_target(tower: Tower, stage: Stage, score: int) -> int | None:
    """A HYPOTHESIS of how many stages a score skips: each following stage whose own target it
    also reaches, up to the first that must be played. The game says only that a score far above
    the target "may skip stages"."""
    if score < stage.clear_score:
        return None
    last = stage.number
    for s in tower.stages:
        if s.number <= stage.number:
            continue
        if s.must_play or score < s.clear_score:
            break
        last = s.number
    return last


@dataclass(frozen=True)
class Rule:
    id: str
    status: str  # ATTESTED | MEASURED | INFERRED | UNKNOWN (docs/dev/KNOWLEDGE.md)
    text: str


RULES: tuple[Rule, ...] = (
    Rule("any_song", "ATTESTED", "Reaching the target in any one of the stage's songs clears it."),
    Rule("no_replay", "ATTESTED", "A cleared stage cannot be played again."),
    Rule("must_play", "ATTESTED", "Rainbow stages cannot be skipped."),
    Rule("skip_rewards", "ATTESTED", "Skipped stages pay their rewards."),
    Rule(
        "unit_gate",
        "ATTESTED",
        "A team needs the stage's Unit Score to start, with the song chosen and its bonus included.",
    ),
    Rule("score_bonus", "ATTESTED", "Each bonus member raises every note's score before it is rounded."),
    Rule("skip_count", "UNKNOWN", "How many stages a high score skips."),
    Rule("connect_moves", "UNKNOWN", "Whether moving a Connect card between plays is free."),
)


def _enum(value: Any, prefix: str) -> str:
    text = str(value or "")
    return text.split(prefix, 1)[1] if prefix in text else text


def _stage(row: Mapping) -> Stage:
    d = row.get("data") or {}
    return Stage(
        tower_id=str(d.get("liveTowerId") or ""),
        number=int(d.get("number") or 0),
        song_ids=tuple(d.get("musicIds") or ()),
        clear_score=int(d.get("clearScore") or 0),
        bonus_chr_ids=tuple(d.get("bonusCharacterIds") or ()),
        bonus_permil=int(d.get("bonusCharacterScoreUpPermilUp") or 0),
        must_play=bool(d.get("isSkipDisabled")),
        unit_s=int(d.get("liveDeckEvaluationValueBenchmarkThresholdS") or 0),
        unit_a=int(d.get("liveDeckEvaluationValueBenchmarkThresholdA") or 0),
        unit_b=int(d.get("liveDeckEvaluationValueBenchmarkThresholdB") or 0),
        rewards=tuple(
            Reward(
                kind=_enum(r.get("resourceType"), "RESOURCE_TYPE_"),
                item_id=str(r.get("resourceId") or ""),
                quantity=int(r.get("quantity") or 0),
            )
            for r in d.get("clearRewards") or ()
        ),
    )


def load_towers(tower_rows: Sequence[Mapping], stage_rows: Sequence[Mapping]) -> list[Tower]:
    """The towers of `main_LiveTower.json` + `main_LiveTowerStage.json`, the game's order
    (priority, then id), each with its stages by number. A tower without stages is left out."""
    by_tower: dict[str, list[Stage]] = {}
    for row in stage_rows:
        stage = _stage(row)
        by_tower.setdefault(stage.tower_id, []).append(stage)
    out = []
    for row in tower_rows:
        d = row.get("data") or {}
        stages = by_tower.get(str(d.get("id") or ""))
        if stages:
            out.append(
                Tower(
                    id=str(d["id"]),
                    kind=_enum(d.get("type"), "LIVE_TOWER_TYPE_"),
                    start_ms=int(d.get("startTime") or 0),
                    end_ms=int(d.get("endTime") or 0),
                    priority=int(d.get("priority") or 0),
                    stages=tuple(sorted(stages, key=lambda s: s.number)),
                )
            )
    return sorted(out, key=lambda t: (t.priority, t.id))


def cleared_stage(missions: Iterable[Mapping], tower_id: str) -> int | None:
    """The stages of `tower_id` the account has cleared, from its achievements' own counter;
    None when the account has none (no tower played, or an older snapshot)."""
    counts = [
        int(m.get("progress") or 0)
        for m in missions
        if f"{CLEAR_COUNT_MISSION}{tower_id}-" in str(m.get("mission_id") or "")
    ]
    return max(counts, default=None)
