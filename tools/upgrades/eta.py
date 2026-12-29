"""How long an Upgrades run still takes, from measurements. Standard library only.

A run is, per difficulty: the base engine (`build`), one search per objective (`base`), the screen
of every variant (`screen`) and the board plans of its actions (`plan`: the base side,
then one engine per card). Each stage's cost comes from this run as soon as the stage has been
timed: the variants screened so far give the screen's rate, the plans made so far each plan's
time. Before that it comes from the last kept run of the same base (`prior_of`), per kind of
objective (one song, Every song or the fixed-difficulty mean), so a run of other songs still has one. A cost neither gives is
unknown, and so is the time left (`left` is None).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable


def kind(obj: dict) -> str:
    return "song" if obj["song"] else "every" if obj["key"].startswith("every/") else "general"


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def stage_rest(expected: float, elapsed: float) -> float:
    """What is left of a stage expected to take `expected` s after `elapsed` s: never under a
    fifth of it while it overruns, fading as it does (the Optimizer's `pace`)."""
    if expected <= 0:
        return 0.0
    return max(expected - elapsed, expected * 0.2 * math.exp(-(elapsed - expected) / expected))


def times_of(rec: dict, objs: list[dict]) -> dict:
    """A difficulty's stage times as the engine records them (`rec["times"]`), with what `prior_of`
    needs to scale them: the kind of each objective."""
    t = dict(rec.get("times") or {})
    t["kinds"] = {o["key"]: kind(o) for o in objs}
    return t


def prior_of(raw: dict | None) -> dict:
    """The per-unit costs of a kept run (`Run.doc`): one engine build, one search per kind, one
    variant's screen per objective kind (summed over the threads) with the screen's parallelism,
    one plan engine, and plan engines per song objective."""
    if not raw:
        return {}
    build: list[float] = []
    base: dict[str, list[float]] = {}
    var: dict[str, list[float]] = {}
    par: list[float] = []
    plan_e: list[float] = []
    per_song: list[float] = []
    blooms: list[int] = []
    for d in (raw.get("difficulties") or {}).values():
        t = d.get("times") or {}
        kinds = t.get("kinds") or {}
        if t.get("build_s") is not None:
            build.append(t["build_s"])
        blooms.append(len(d.get("blooms") or []))
        for key, s in (t.get("base_s") or {}).items():
            if key in kinds:
                base.setdefault(kinds[key], []).append(s)
        busy = 0.0
        for r in (d.get("variants") or {}).values():
            for key, s in (r.get("seconds_by") or {}).items():
                if key in kinds:
                    var.setdefault(kinds[key], []).append(s)
                    busy += s
        if t.get("screen_s") and busy:
            par.append(busy / t["screen_s"])
        engines = t.get("plan_engines") or 0
        if engines and t.get("plan_s") is not None:
            plan_e.append(t["plan_s"] / engines)
        songs = sum(1 for k in kinds.values() if k in ("song", "every"))
        if songs and t.get("plan_s") is not None:
            per_song.append(engines / songs)
    out: dict = {}
    if build:
        out["build_s"] = _mean(build)
    out["base_s"] = {k: _mean(v) for k, v in base.items()}
    out["variant_s"] = {k: _mean(v) for k, v in var.items()}
    if par:
        out["parallel"] = _mean(par)
    if plan_e:
        out["plan_engine_s"] = _mean(plan_e)
    if per_song:
        out["plan_engines_per_song"] = _mean(per_song)
    if blooms:
        out["blooms_n"] = round(sum(blooms) / len(blooms))
    return out


class Eta:
    """The time left of one run: the engine tells it where the run is (`at`) and what each stage
    took (`base_done`, `variant_done`, `plan_engine_done`); `left()` adds up what is still to come."""

    def __init__(
        self,
        objectives: list[dict],
        difficulties: list[str],
        *,
        prior: dict | None = None,
        plan: bool = True,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.prior = prior or {}
        self.plan = plan
        self.clock = clock
        self.diffs = list(difficulties)
        self.objs = {d: [o for o in objectives if o["difficulty"] == d] for d in self.diffs}
        self.diff = self.diffs[0] if self.diffs else None
        self.stage = "build"
        self.t_stage = clock()
        self.build: list[float] = []
        self.base: dict[str, list[float]] = {}
        self.based: set[str] = set()
        self.var: dict[str, list[float]] = {}
        self.busy = 0.0
        self.variants: tuple[int, int | None] = (0, None)  # (done, total) of this difficulty's screen
        self.engines: list[float] = []
        self.t_engine = self.t_stage  # when the search or plan engine under way started
        self.parallel_start = 0
        self.parallel_width = 1
        self.plan_n: int | None = None  # this difficulty's plan engines, once known

    # ------------------------------------------------------------------ where the run is
    def at(self, stage: str, diff: str) -> None:
        if (stage, diff) != (self.stage, self.diff):
            if stage == "build" and diff != self.diff:
                self.based, self.variants, self.plan_n, self.engines = set(), (0, None), None, []
            self.stage, self.diff, self.t_stage = stage, diff, self.clock()
            self.t_engine = self.t_stage

    def built(self, seconds: float) -> None:
        self.build.append(seconds)

    def base_done(self, obj: dict, seconds: float) -> None:
        self.base.setdefault(kind(obj), []).append(seconds)
        self.based.add(obj["key"])
        self.t_engine = self.clock()  # the next search starts about now

    def screen_total(self, total: int) -> None:
        self.variants = (0, total)

    def variant_done(self, seconds_by: dict[str, float]) -> None:
        kinds = {o["key"]: kind(o) for o in self.objs.get(self.diff or "", [])}
        for key, s in seconds_by.items():
            if key in kinds:
                self.var.setdefault(kinds[key], []).append(s)
                self.busy += s
        done, total = self.variants
        self.variants = (done + 1, total)

    def plan_total(self, engines: int, *, parallel: int = 1) -> None:
        self.plan_n = engines
        self.parallel_start = len(self.engines)
        self.parallel_width = parallel

    def plan_engine_done(self, seconds: float) -> None:
        self.engines.append(seconds)
        self.t_engine = self.clock()

    # ------------------------------------------------------------------ costs
    def _build(self) -> float | None:
        return _mean(self.build) if self.build else self.prior.get("build_s")

    def _base(self, k: str) -> float | None:
        live = self.base.get(k)
        return _mean(live) if live else (self.prior.get("base_s") or {}).get(k)

    def _variant(self, objs: list[dict]) -> float | None:
        """One variant's wall time on these objectives: the per-objective cost of each kind over
        the screen's parallelism."""
        cost = 0.0
        for o in objs:
            live = self.var.get(kind(o))
            c = _mean(live) if live else (self.prior.get("variant_s") or {}).get(kind(o))
            if c is None:
                return None
            cost += c
        par = self.prior.get("parallel")
        return cost / par if par else None

    def _plan_engine(self) -> float | None:
        return _mean(self.engines) if self.engines else self.prior.get("plan_engine_s")

    def _plan(self, objs: list[dict], engines: int | None) -> float | None:
        songs = sum(1 for o in objs if kind(o) in ("song", "every"))
        if not self.plan or not songs:
            return 0.0
        if engines is None:
            per = self.prior.get("plan_engines_per_song")
            if per is None:
                return None
            engines = round(per * songs)
        if engines == 0:
            return 0.0
        e = self._plan_engine()
        return None if e is None else e * engines

    # ------------------------------------------------------------------ the time left
    def left(self, new_variants: int | None = None) -> float | None:
        """Seconds still to go, or None when a stage still to come has no measured cost.
        `new_variants`: the variants a difficulty screens when its count is not known yet."""
        if self.diff is None:
            return None
        now = self.clock() - self.t_stage
        order = ("build", "base", "screen", "plan")
        here = order.index(self.stage) if self.stage in order else 0
        total = 0.0
        for d in self.diffs[self.diffs.index(self.diff) :]:
            objs = self.objs[d]
            first = d == self.diff
            for i, stage in enumerate(order):
                if first and i < here:
                    continue
                cur = first and i == here
                if stage == "build":
                    c = self._build()
                    if c is None:
                        return None
                    total += stage_rest(c, now) if cur else c
                elif stage == "base":
                    for o in objs:
                        if first and o["key"] in self.based:
                            continue
                        c = self._base(kind(o))
                        if c is None:
                            return None
                        total += c
                    if cur:
                        # only the search under way has run part of its time
                        total = max(0.0, total - (self.clock() - self.t_engine))
                elif stage == "screen":
                    done, n = self.variants if first else (0, None)
                    n = n if n is not None else new_variants
                    if cur and done and n is not None:
                        # this screen's own rate
                        total += now / done * max(0, n - done)
                        continue
                    v = self._variant(objs)
                    if v is None or n is None:
                        return None
                    total += stage_rest(v * n, now) if cur else v * n
                else:
                    if cur and self.plan_n is not None and self.engines:
                        todo = max(0, self.plan_n - len(self.engines))
                        samples = self.engines
                        if self.parallel_width > 1:
                            # The base and controls run before the workers. Wait for one
                            # wave before extrapolating their aggregate throughput.
                            samples = samples[self.parallel_start :]
                            if todo and len(samples) < self.parallel_width:
                                return None
                        e = _mean(samples) or 0.0
                        since = self.clock() - self.t_engine
                        total += stage_rest(e, since) + e * (todo - 1) if todo else 0.0
                        continue
                    c = self._plan(objs, self.plan_n if first else None)
                    if c is None:
                        return None
                    total += stage_rest(c, now) if cur else c
        return max(0.0, total)
