"""Batch Challenge Live charts for an inherited layout on one already-leased account engine."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

import materials_plan
import ondemand
import tower_mode
import tower_options

from hbuilder.domain import song_distribution
from hbuilder.domain.board import parse_effect_id


@lru_cache(maxsize=2048)
def matters_off_team(effect_id: str, branch: str) -> bool:
    effect = parse_effect_id(effect_id, branch=branch)
    return effect.conditional or effect.kind == "song_score_bonus" or effect.scope not in ("member", "leader")


def bench_terms(bench: Mapping) -> dict:
    """Ordered potentially active effects of a holder who neither leads nor plays."""
    return {
        name: tuple(
            (effect, node.get("connect_multiplier", 1.0))
            for node in nodes
            for effect in node["effects"]
            if matters_off_team(effect, node["node"][:1])
        )
        for name, nodes in bench.items()
    }


class LayoutScores:
    def __init__(self, engine, opts, ways, book, gaps, emit, cancel):
        self.engine, self.opts, self.ways, self.book = engine, opts, ways, book
        self.gaps, self.emit, self.cancel = gaps, emit, cancel
        self.laws = book.layout_laws
        self.failed: set[tuple] = set()
        self.pairs: dict[tuple, tuple] = {}
        self.same: dict[tuple, set] = {}
        self.captured_key: dict[tuple, tuple] = {}
        self.layouts: dict[tuple, tuple] = {}
        self.baseline = tower_options.thaw(ways.start)
        self.bench = self._bench(self.baseline)
        self.base_effects = bench_terms(self.bench)

    def _bench(self, state):
        bench = materials_plan.bench_of(state)
        return ondemand.bench_at_bloom(self.ways.assumptions, self.engine.built["ctx"], state, bench)

    def prepare(self, boards):
        if boards not in self.layouts:
            state = tower_options.thaw(boards)
            bench = self._bench(state)
            changed = {c for c in state.keys() | self.baseline.keys() if state.get(c) != self.baseline.get(c)}
            effects = bench_terms(bench)
            off = {
                c
                for c in effects.keys() | self.base_effects.keys()
                if effects.get(c, ()) != self.base_effects.get(c, ())
            }
            self.layouts[boards] = state, bench, changed, off
        return self.layouts[boards]

    def rows(self, stage, boards, extra):
        from tower_paid import _nearest, _seeds  # noqa: PLC0415

        end = next((n for n in self.gaps if n >= stage.number), self.opts["to"])
        state, bench, changed, off = self.prepare(boards)
        todo, groups = {}, {}
        for s in self.opts["stages"]:
            if not stage.number <= s.number <= end:
                continue
            sources = list(extra if s == stage else self.ways._picked(s, self.ways.runs[s.number]))
            raw = self.book.runs[s.number]
            sources.extend(_seeds(raw, self.ways.min_chance))
            if self.ways.core and (nearest := _nearest(raw, self.ways.core, self.ways.min_chance)):
                sources.append(nearest)
            group = groups[s.number] = {}
            for row in sources:
                chart = f"{row['song']}/{row['difficulty']}"
                roster = (row["leader"], frozenset(row["members"]))
                k = s.number, boards, chart, roster
                if k in self.failed or k in group:
                    continue
                cast = {"chr-" + card.split("-")[1] for card in (row["leader"], *row["members"])}
                group[k] = self.pairs[k] = (s, chart, row, cast)
                names = {self.engine.built["ctx"].name_by_chr.get(c, c) for c in cast}
                if not (changed & cast or off - names):
                    base = s.number, self.ways.start, chart, roster
                    self.captured_key[k] = base
                    self.same.setdefault(base, set()).add(k)
                    if base in self.laws and self.laws[base][1]:
                        self.laws[k] = self.laws[base]
                if k in self.laws:
                    continue
                rk = tower_mode.row_key(row)
                if rk in raw.rows and k in self.captured_key:
                    self.laws[k] = raw.rows[rk], rk not in raw.work
                else:
                    todo[k] = group[k]
        self.score(boards, state, bench, todo, tower_mode.COARSE)
        # A blocker needs a verified witness immediately. Passing layouts are provisional
        # until a policy selects them, so an unused branch never pays for a fine law.
        group = groups[stage.number]
        while True:
            eligible = [k for k in group if k not in self.failed and self.laws[k][0]["tower"]["can_start"]]
            if not eligible:
                break
            best = max(eligible, key=lambda k: self.laws[k][0]["tower"]["chance"])
            row, confirmed = self.laws[best]
            if (
                confirmed
                or row["tower"]["chance"] >= self.ways.min_chance
                or row["tower"]["score"]["max"] < stage.clear_score
            ):
                break
            self.score(boards, state, bench, {best: group[best]}, tower_mode.FINE)
        out = []
        for k in groups[stage.number]:
            if k in self.failed:
                continue
            row, confirmed = self.laws[k]
            if row["tower"]["can_start"]:
                out.append({**row, **tower_options.stated(row, state)})
        return out

    def confirm(self, start, routes) -> bool:
        """Verify every branch a selected policy could play, then invalidate its provisional options."""
        todo: dict[tuple, dict] = {}
        seen = set()
        stack = [(r.policy, start) for r in routes if r.policy is not None]
        while stack:
            node, previous = stack.pop()
            board = previous.account.boards
            visit = node, board
            if visit in seen:
                continue
            seen.add(visit)
            op = node.option
            if op.setup.boards is None:
                key = (
                    node.stage.number,
                    board,
                    f"{op.song}/{op.difficulty}",
                    (op.setup.leader, frozenset(op.setup.members)),
                )
                if key in self.pairs and key not in self.failed and not self.laws[key][1]:
                    todo.setdefault(board, {})[key] = self.pairs[key]
            stack.extend((out.following, out.state) for out in node.outcomes if out.following is not None)
        for board, tasks in todo.items():
            state, bench, _, _ = self.prepare(board)
            self.score(board, state, bench, tasks, tower_mode.FINE)
            for n, *_ in tasks:
                self.ways.ways.pop((n, board), None)
        return bool(todo)

    def installed_row(self, stage, boards, row):
        """Re-score a planned play after its purchased layout retained a different Connect card."""
        chart = f"{row['song']}/{row['difficulty']}"
        key = (stage.number, boards, chart, (row["leader"], tuple(row["members"]), row["objective"]))
        state, bench, _, _ = self.prepare(boards)
        if key in self.failed:
            return None
        if key not in self.laws:
            cast = {"chr-" + card.split("-")[1] for card in (row["leader"], *row["members"])}
            self.score(boards, state, bench, {key: (stage, chart, row, cast)}, tower_mode.FINE)
        if key in self.failed:
            return None
        result = self.laws[key][0]
        return {**result, **tower_options.stated(result, state)} if result["tower"]["can_start"] else None

    def score(self, boards, state, bench, pending: Mapping, cap):
        if self.cancel.is_set():
            raise ondemand.Cancelled()
        if not pending:
            return
        from hbweb import tower  # noqa: PLC0415
        from tower_plan import score_team  # noqa: PLC0415

        keys = list(pending)
        tasks = []
        asked = tower.as_they_are(self.ways.assumptions)
        for i, (stage, chart, row, cast) in enumerate(pending.values()):
            run = self.ways.runs[stage.number]
            plan: tuple = (
                {c: {**state.get(c, {"nodes": [], "slots": {}}), "dealt": True} for c in cast},
                bench,
                {},
            )
            ask = tower_mode.Ask(
                stage,
                run.targets,
                cap,
                self.ways.min_chance,
                False,
                song_distribution.MERGE_KERNEL is not None,
            )
            objectives = (
                tower_mode.OBJECTIVES
                if cap == tower_mode.COARSE
                else (self.laws.get(keys[i], (row, False))[0]["objective"],)
            )
            task = (
                i,
                row["leader"],
                tuple(row["members"]),
                self.engine.index[chart],
                False,
                plan,
                objectives,
                ask,
            )
            play = (*self.opts["play"], stage.formation) if stage.formation else self.opts["play"]
            tasks.append((play, task))
        phase = "screen_layouts" if cap == tower_mode.COARSE else "verify_layouts"
        stage = pending[keys[0]][0]
        self.emit(
            {
                "type": "progress",
                "stage": "refine",
                "tower": {"phase": phase, "stage": stage.number, "best": self.ways.runs[stage.number].chance},
                "total": len(tasks),
            }
        )
        received = set()
        for i, figs, why in tower_mode.dispatch_laws(
            self.engine.pool, tasks, self.cancel, task=score_team, fine=cap == tower_mode.FINE
        ):
            if self.cancel.is_set():
                raise ondemand.Cancelled()
            received.add(i)
            key = keys[i]
            stage, chart, row, _ = pending[key]
            if figs is None:
                tower_options.warn_team(stage, f"{chart} {row['leader']}: {why}")
                self.failed.add(key)
                self.laws.pop(key, None)
                continue
            fresh = tower_mode.StageRun(self.ways.tower, stage, self.ways.min_chance)
            for obj, fig in figs.items():
                if fig["reach"] is not None:
                    fresh.add(row, self.engine.charts[self.engine.index[chart]], obj, fig, asked, cap=cap)
            if not fresh.rows:
                self.laws[key] = {**row, "tower": {"can_start": False, "chance": 0.0}}, True
                continue
            best = max(fresh.rows.values(), key=lambda r: r["tower"]["chance"])
            self.laws[key] = best, cap == tower_mode.FINE or best["tower"]["exact"]
            if self.laws[key][1] and key in self.captured_key:
                base = self.captured_key[key]
                self.laws[base] = self.laws[key]
                for alias in self.same[base]:
                    self.laws[alias] = self.laws[key]
                    self.ways.ways.pop(alias[:2], None)
        if self.cancel.is_set():
            raise ondemand.Cancelled()
        if len(received) != len(tasks):
            raise RuntimeError("The route scorer returned an incomplete batch.")
