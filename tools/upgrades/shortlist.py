"""Plan the leading upgrades first, retaining cheaper estimates for the other actions."""

from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter as clock
from time import time
from typing import Any

import materials_plan as mp
import ondemand as od
import rating_mode
import team_screen

from hbuilder.domain.rating import RATING_DENOMINATOR, song_rating
from hbuilder.solver import objective
from upgrades import detail, member_rating, obtain, proposals, report, screened
from upgrades import engine as en

HEAD = 10
MARGIN = 0.0081
# What a first purchase can add to an action's gain on a chart of a Rating, and what refining its teams
# can (under 0.1 % in 99 of 100 charts): an action further below a song's bar is left out of that chart.
CHART_SLACK = 0.01
# How far below the best a team of the team screen is bought for (`proposals.Purchases`): its value is
# already on bought boards, but the base shows little of an account with few cards, and a kind of leader can
# come out half a percent low. With every team within 1.4 % bought in eight songs and nine Ratings, from
# 0.6 % on it loses one winner of 1,381, by 0.05 % on one chart of a Rating.
SCREEN_MARGIN = 0.007
# How far below what counts on a chart the quick search of an action can end and still be searched deeper.
DEEPER = 0.015
# The teams of the screen, on each chart, whose cards are offered a bloom.
BLOOM_TEAMS = 50
# What leaves a run without the team screen, and not without an answer: no kernel, no memory for it, a skill
# it cannot read.
NO_SCREEN = RuntimeError, MemoryError, team_screen.Unreadable


def without_the_screen(why: Exception) -> None:
    print(f"upgrades: {why}; every action is searched without the screen", file=sys.stderr, flush=True)


def opening_quote(e: Any, a: Any, ask: tuple, cancel: threading.Event) -> tuple:
    """A first purchase in the action's own wallet. A full quote uses a separate plan key."""
    lead, members, obj = ask
    song = obj["song"]
    index = e.index[song]
    indices = (index,)
    options = mp.opening_opts(e._judged_opts(a, objective.parse(obj["objective"]), indices, True))
    order = tuple(c.id for c in e.reps if c.id in members)
    if len(order) != len(members):
        raise ValueError("A proposed member is unavailable")
    chart = mp.chart_song(song, e.charts[index].difficulty)
    item = (0, lead, order, chart, indices, options, None)
    _, value, _, reason, held = next(mp.dispatch(e.pool, [item], cancel))
    if value is None or held is None:
        raise ValueError(reason or "No opening plan was retained")
    state, _, whole = held[1]
    deal = {**detail.slots(whole), **detail.slots(state)}
    team = en.team_of(e, lead, members)
    assert team is not None
    return value, deal, detail.focus(team, e.pool.ctx.cfg.run_state)


def within(rows: list, bar: float) -> list:
    """The purchases close enough to `bar` for their whole plan to pass it. The margin is empirical."""
    return [r for r in sorted(rows, key=lambda t: -t[2]) if r[2] * (1 + MARGIN) >= bar]


def priorities(ranked: list[str], origins: dict) -> list[str]:
    """The overall leaders and the leading three available on the current banners or by stone."""
    available = []
    for name in ranked:
        kind, card = name.split(":")
        stone = kind == "bloom" and obtain.bloom_of(card, origins)["stone"]
        if stone or obtain.origin_of(card, origins)[0] != obtain.CATALOGUE:
            available.append(name)
            if len(available) == 3:
                break
    return list(dict.fromkeys(ranked[:HEAD] + available))


def _in_place(out: dict, n: str, x: str) -> dict:
    """The plans of the action `n` with the card of `x` in the sockets where `n`'s was."""
    old, new = n.split(":")[1], x.split(":")[1]

    def swap(deal: dict) -> dict:
        return {c: {k: new if v == old else v for k, v in sockets.items()} for c, sockets in deal.items()}

    return {ask: (score, swap(deal or {}), focus) for ask, (score, deal, focus) in out.items()}


class Shortlist:
    def __init__(self, run: en.Run) -> None:
        self.run = run
        self.job = run.job
        self.charts = self.job.objectives
        self.first = self.charts[0]
        self.rating = "holomem" in self.first
        self.original = en.li.COLLECTION_PATH.read_bytes()
        self.a = en.assumptions_at(self.job.base, self.job.rank)
        self.names: list[str] = []
        self.bases: dict[str, dict] = {}
        self.documents: dict[str, bytes] = {}
        self.phases: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self.bars: dict[str, int] = {}
        self.effects: dict[str, str] = {}  # the Connect effect of each new card that has one
        self.casts: dict[str, set[str]] = {}  # the singers of each chart
        self.purchases = proposals.Purchases(self._sings)
        self.screen: screened.Screen | None = None
        self.heads: dict[Any, screened.Found] = {}  # the base's teams on the screen
        self.on_screen = proposals.Purchases(self._sings, SCREEN_MARGIN)
        self.books = [self.on_screen, self.purchases]  # an action is in one of them
        self.connects: dict[str, str] = {}  # the Connect effect of every card that has one
        self.raised: dict[str, tuple[str, int]] = {}  # the holomem an action takes further, her points
        self.doc = run.doc

    def _rec(self, obj: dict) -> dict:
        return self.doc["difficulties"][obj["difficulty"]]

    def _scr(self, obj: dict, n: str) -> dict:
        return self._rec(obj)["variants"][n]["objectives"][obj["key"]]

    def _rows(self, obj: dict, n: str) -> list:
        return self._rec(obj)["plan"]["cards"][obj["key"]][n]

    def _floor(self, obj: dict, n: str) -> float:
        b = self.bases[obj["key"]]
        return b["plan_pu"] if n.startswith("new:") else b["plan_best"]

    def _base(self) -> None:
        run = self.run
        run.proposal_seeds = {}
        run._progress("base", self.first["difficulty"])
        # the base's plans are the workers' and leave this process idle: it reads the account meanwhile
        with ThreadPoolExecutor(1, thread_name_prefix="upgrades-look") as beside:
            look = beside.submit(self._look)
            answers = run._wallet_search(self.charts)
            times: dict[str, Any] = {}
            if not self.rating:
                run._today(self.first, times)  # the workers are free until the account is read
            look.result()
        for obj in self.charts:
            k = obj["key"]
            answer = answers[k]
            first = answer.rows[0]
            self.bases[k] = dict(
                rows=answer.rows,
                plan_best=first[2],
                plan_team=first[:2],
                plan_deal=answer.deal,
                plan_focus=answer.focus,
                wallet=True,
                first=0,
                screen_values=[first[2]],
            )
        account = run.account
        # the base plans only the leading teams of the screen; a bloom can matter in any of them
        seen = self.bases | {
            f"screen/{k}": dict(rows=[[*team, v] for v, team in found[:BLOOM_TEAMS]])
            for k, found in self.heads.items()
        }
        variants, skipped = en.scorable(
            account,
            [("new", i) for i in self.job.new]
            + [
                ("bloom", i)
                for i in en.blooms_for(account, seen, self.job)
                + en.blooms_undetermined(account, seen, self.job)
            ],
        )
        self.names = [f"{kind}:{card}" for kind, card in variants]
        blooms = [card for kind, card in variants if kind == "bloom"]
        self.doc["bloom_changes"] = {c: en.bloom_change(account, c) for c in blooms}
        control = next((c for c in variants if c[0] == "new"), None)
        power = account.base_power_up()
        extra = account.inputs(control)[2].power_up_permyriad if control else power
        for diff in self.job.difficulties:
            keys = [obj["key"] for obj in self.charts if obj["difficulty"] == diff]
            self.doc["difficulties"][diff] = dict(
                times=times if diff == self.first["difficulty"] else {},
                bases={k: self.bases[k] for k in keys},
                power_up=power,
                power_up_with_one=extra,
                not_evaluable=skipped,
                blooms=blooms,
                variants={
                    n: dict(power_up=extra if n.startswith("new:") else power, objectives={})
                    for n in self.names
                },
                plan=dict(base={k: self.bases[k]["rows"] for k in keys}, cards={k: {} for k in keys}),
            )
        if control:
            # One control with just the level bonus. All actions keep this feasible floor.
            doc = account.document(None)
            doc["player"] = dict(doc.get("player") or {}, power_up_permyriad=extra)
            data = json.dumps(doc).encode()
            batches = []
            for obj in self.charts:
                k = obj["key"]
                batch = en.PlanBatch(
                    obj["difficulty"],
                    self.a,
                    None,
                    data,
                    run.grants(),
                    original=self.original,
                    replay=answers[k].board,
                )
                batch.add(obj, self.bases[k]["plan_team"])
                batches.append(batch)
            for i, out in run._dispatch_plans(batches, self.original):
                if isinstance(out, Exception):
                    raise out
                score, deal, fixed = next(iter(out.values()))
                b = self.bases[self.charts[i]["key"]]
                b.update(plan_pu=max(score, fixed), plan_pu_deal=deal if score > fixed else b["plan_deal"])

    def _engine(self, diff: str) -> Any:
        engine = en.build(diff, self.a)
        en.set_budget(engine, self.run.account)
        return engine

    def _raise(self, n: str) -> tuple[str, int] | None:
        """The holomem an action takes to a higher rank and the board points she then has."""
        kind, card = n.split(":")
        if n not in self.raised and self.run.raised((kind, card)):
            holomem = en.ranks.character(card)
            self.raised[n] = holomem, self.run.grants((kind, card))[holomem]
        return self.raised.get(n)

    def _look(self) -> None:
        """Read the account, the new cards and every possible bloom into the team screen, when it answers
        for this run: a Rating or one song, by the Max. An action whose card it cannot read is left out of
        it, for `_search_each`."""
        account, first = self.run.account, self.first
        if not first["song"] or first["objective"] != "max":
            return
        if self.job.base != "account":
            return
        engine = self._engine(first["difficulty"])
        engine.acquire()
        try:
            if not screened.covers(engine, first["objective"]):
                return
            held = {"": dict(rows=[[c.id, []] for c in engine.reps])}
            changes, _ = en.scorable(
                account,
                [("new", i) for i in self.job.new]
                + [("bloom", i) for i in en.blooms_for(account, held, self.job)],
            )
            new = proposals.additions(account, [f"new:{i}" for kind, i in changes if kind == "new"])
            extra = {}
            for kind, i in changes:
                card = new[i] if kind == "new" else next(c for c in account.inputs((kind, i))[0] if c.id == i)
                if team_screen.reads([card]):
                    extra[f"{kind}:{i}"] = card
            table, leader = rating_mode.chart_table(), first.get("leader_member")
            screen = screened.Screen(
                engine,
                extra,
                {c["key"]: table[c["song"]][c["difficulty"]] for c in self.charts},
                first["objective"],
                leads=lambda c: not leader or c.member == leader,
                points={n: at[1] for n in extra if (at := self._raise(n))},
                threads=en.basis.web_workers() or od.default_workers(),
                check=self.run._check,
            )
            self.heads = screen.base()
            self.connects = dict(engine.pool.ctx.skilltree["card_connect"])
        except NO_SCREEN as exc:
            without_the_screen(exc)
            return
        finally:
            engine.release()
            engine.close()
        self.screen = screen
        for c in self.charts:
            self.casts[c["key"]] = set(table[c["song"]][c["difficulty"]].singers or ())

    def _search(self) -> None:
        self.run._progress("screen", self.first["difficulty"])
        if self.rating:
            self.bars = self._bars()
        rest = self.names
        if self.screen:
            try:
                rest = self._search_screen()
            except NO_SCREEN as exc:
                without_the_screen(exc)
                self.screen = None
        self.counts.update(screened=len(self.names) - len(rest), searched=len(rest))
        if rest:
            self._search_each(rest)

    def _search_screen(self) -> list[str]:
        """The teams of every action on the screen, quickly on all the charts and again, deeper, where
        the action comes near counting. The actions it has no table or no team for are returned.
        Nothing is recorded until the screen has answered everything, so that a failure leaves none of it."""
        screen = self.screen
        assert screen is not None
        keys = {c["key"]: c for c in self.charts}
        refs = {k: screen.value(k, proposals.pair(self.bases[k]["plan_team"])) for k in keys}
        if min(refs.values()) <= 0:
            return self.names  # nothing to measure the actions by
        found = screen.actions([(k, n) for k in keys for n in self.names if n in screen.at], screened.QUICK)
        names = [n for n in self.names if all(found.get((k, n)) for k in keys)]
        near = [
            (k, n)
            for k, c in keys.items()
            for n in names
            if found[k, n][0][0] / refs[k] * self.bases[k]["plan_best"] * (1 + DEEPER) >= self._bar(c, n)
        ]
        deeper = screen.actions(near, screened.DEEP)
        for ask, more in deeper.items():
            best = {team: v for v, team in found[ask]}
            for v, team in more:
                best[team] = max(v, best.get(team, v))
            found[ask] = [(v, t) for t, v in sorted(best.items(), key=lambda x: (-x[1], x[0]))]
        own = [(k, proposals.pair(row), row[2]) for k in keys for row in self.bases[k]["rows"]]
        values = [screen.value(k, team) for k, team, _ in own]
        for (k, team, planned), value in zip(own, values, strict=True):
            if value > 0:
                self.on_screen.base(k, team, value, value, planned)
        for k, c in keys.items():
            for n in names:
                rows = [[lead, list(ms), v] for v, (lead, ms) in found[k, n]]
                full = {team: v for v, team in found[k, n]} if (k, n) in deeper else None
                self._propose(c, n, rows, full, self.on_screen)
        done = set(names)
        return [n for n in self.names if n not in done]

    def _search_each(self, names: list[str]) -> None:
        """The teams of each action by a search of its own (`proposals.Search`)."""
        run = self.run
        seeds = run.proposal_seeds
        assert seeds is not None
        if self.heads:
            seeds = {
                (c["song"], c["difficulty"]): [[*team, v] for v, team in self.heads[c["key"]]]
                for c in self.charts
            }
        first = self.first
        rows = seeds.get((first["song"], first["difficulty"])) or self.bases[first["key"]]["rows"]
        if self.rating:
            rows = rows[:18] + [rs[j] for j in range(10) for rs in seeds.values() if j < len(rs)]
        slack = 1 + 2 * CHART_SLACK
        result: dict[str, proposals.Rows] = {}
        full: dict[str, dict[proposals.Pair, float]] = {}
        for diff in self.job.difficulties:
            engine = self._engine(diff)
            engine.acquire()
            try:
                self.connects = engine.pool.ctx.skilltree["card_connect"]
                search = proposals.Search(
                    engine,
                    run.account,
                    names,
                    run._check,
                    first.get("leader_member"),
                    dict(at for n in names if n.startswith("new:") and (at := self._raise(n))),
                )
                if not result:
                    result, full = search.search(first["song"], rows)
                if self.rating:
                    charts = [c for c in self.charts if c["difficulty"] == diff]
                    values, fulls = search.per_chart(
                        charts, result, self.bases, lambda c, n, gain: self._counts(c, n, gain * slack)
                    )
                else:
                    charts = [first]
                    values, fulls = {first["key"]: result}, {first["key"]: full}
                for c in charts:
                    planned = {proposals.pair(r): r[2] for r in self.bases[c["key"]]["rows"]}
                    self.casts[c["key"]] = set(engine.charts[engine.index[c["song"]]].singers or ())
                    for team, (before, top) in search.owned(c, self.bases[c["key"]]["rows"]).items():
                        self.purchases.base(c["key"], team, before, top, planned[team])
                for key, by_name in values.items():
                    obj = next(c for c in charts if c["key"] == key)
                    for n, rs in by_name.items():
                        # elsewhere no team of the action can change the Rating
                        self._propose(obj, n, rs, fulls[key].get(n), self.purchases)
            finally:
                engine.release()
                engine.close()

    def _propose(
        self,
        obj: dict,
        n: str,
        rows: list,
        full: dict[proposals.Pair, float] | None,
        book: proposals.Purchases,
    ) -> None:
        """Record the teams of an action on a chart, and offer them to `book` for a first purchase when
        `full`, their scores on full boards, is given."""
        key, card = obj["key"], n.split(":")[1]
        base = self.bases[key]
        control = base["plan_team"]
        side = [r for r in rows if r[:2] != control]
        effect = self.connects.get(card)
        donor = effect is not None
        if effect is not None and n.startswith("new:"):
            self.effects[n] = effect
        reprice = donor if n.startswith("new:") else not en.unchanged_bloom(self.run.account, card, control)
        reprice = reprice or self._raise(n) is not None
        rec = self._rec(obj)
        rec["variants"][n]["objectives"][key] = dict(
            checked="opening",
            unchanged=[[0, base["plan_best"]]],
            best_swaps=[],
            proposals=side,
            reprice=reprice,
            plan_details={detail.key(*control): dict(focus=base["plan_focus"], connect=None)},
        )
        if self.job.rank == "reachable":
            holomem, ranks = en.ranks.character(card), self.run.ranks
            reached = ranks.for_action((n.split(":")[0], card), self.run.account.states).get(holomem)
            if reached:
                rec["variants"][n]["objectives"][key]["rank"] = {holomem: reached}
        rec["plan"]["cards"][key][n] = [[*control, self._floor(obj, n)]]
        if full is not None:
            book.offer(key, n, side, full, self._bar(obj, n))

    def _request(self, n: str, obj: dict, rows: list, opening: bool) -> en.PlanBatch:
        kind, card = n.split(":")
        if n not in self.documents:
            self.documents[n] = json.dumps(self.run.account.document((kind, card))).encode()
        batch = en.PlanBatch(
            obj["difficulty"],
            self.a,
            None,
            self.documents[n],
            self.run.grants((kind, card)),
            original=self.original,
            opening=opening,
        )
        for row in rows:
            batch.add(obj, row[:2])
        return batch

    def _save(self, n: str, obj: dict, out: dict, whole: bool) -> None:
        k = obj["key"]
        b = self.bases[k]
        current = self._rows(obj, n)
        prices = {detail.key(*t[:2]): t for t in current}
        info = self._scr(obj, n)["plan_details"]
        for (_, l, ms), (score, deal, focus) in out.items():
            if score is None:
                raise ValueError(f"No plan for {k}")
            ro = [l, list(ms)]
            key = detail.key(*ro)
            if ro == b["plan_team"]:
                if whole:
                    self._scr(obj, n)["control"] = score
                if score <= self._floor(obj, n):
                    continue
            placed = detail.placement_ids(
                n.split(":")[1], [l, *ms], deal, b["plan_deal"], self.run.representatives
            )
            if ro == b["plan_team"] and not placed and self._raise(n):
                # the same team with the card nowhere on it: what it gains is the higher rank's
                self._scr(obj, n)["plan_points"] = score
            prices[key] = [*ro, score]
            info[key] = dict(focus=focus, connect=placed)
        control = prices.pop(detail.key(*b["plan_team"]))
        # A tie must not depend on which worker finished first.
        order = self._scr(obj, n)["proposals"]
        keys = [detail.key(*r[:2]) for r in order]
        current[:] = [*(prices[k] for k in keys if k in prices), control]

    def _publish(self, n: str, opening: bool, done: int, total: int) -> None:
        raw = dict(
            self.doc,
            difficulties={
                d: dict(rec, variants={n: rec["variants"][n]}) for d, rec in self.doc["difficulties"].items()
            },
        )
        ev = report.evaluate(raw, self.charts, self.job.settings.threshold, self.run.account.doc)
        if any("error" in o["actions"].get(n, {}) for o in ev["objectives"].values()):
            return
        stage = "screen" if opening else "plan"
        self.run.done, self.run.total = done, total
        self.run._progress(
            stage,
            self.first["difficulty"],
            card=n,
            plan_done=done,
            plan_total=total,
            **{"provisional" if opening else "confirmed": ev},
        )

    def _price(
        self,
        asks: dict[str, list],
        opening: bool,
        alike: dict[tuple[str, tuple], list[str]] | None = None,
        turn: int = 1,
    ) -> None:
        """On each chart, the base team's plan with the first action of a group of `alike` estimates the
        others of the group. `turn`: which round of first purchases it is. The first one, of examples,
        shows no action yet, and those after the second only better ones already shown."""
        followers = {(k, names[0]): names[1:] for (k, _), names in (alike or {}).items()}
        if not opening:
            self.run._progress("plan", self.first["difficulty"], plan_done=0, plan_total=len(asks))
        batches = []
        jobs = []
        waiting: dict[str, int] = dict.fromkeys(asks, 0)
        for n, questions in asks.items():
            for obj, rows, first in questions:
                size = 5 if first else 1
                for j in range(0, len(rows), size):
                    batches.append(self._request(n, obj, rows[j : j + size], first))
                    names = [n]
                    if rows[j][:2] == self.bases[obj["key"]]["plan_team"]:
                        names += [x for x in followers.get((obj["key"], n), ()) if x in asks]
                    jobs.append((names, obj, not first))
                    for x in names:
                        waiting[x] += 1

        count = 0

        def finish(n: str) -> None:
            nonlocal count
            count += 1
            if not opening:
                for c in self.charts:
                    self._scr(c, n)["checked"] = "plan"
            if turn == 1:
                self._publish(n, opening, count, len(asks))
            elif turn > 1:
                self._publish(n, opening, len(self.names), len(self.names))

        for n, left in waiting.items():
            if not left:
                finish(n)
        stage = "opening" if opening else "plan"
        self.counts[stage] = self.counts.get(stage, 0) + sum(len(batch.asks) for batch in batches)
        for i, out in self.run._dispatch_plans(batches, self.original):
            names, obj, whole = jobs[i]
            n = names[0]
            try:
                if isinstance(out, Exception):
                    raise out
                self._save(n, obj, out, whole)
                for x in names[1:]:
                    self._save(x, obj, _in_place(out, n, x), False)
            except (od.Cancelled, en.Cancelled):
                raise
            except Exception as exc:
                self._rec(obj)["plan"].setdefault("failures", {}).setdefault(obj["key"], {})[n] = str(exc)
            for x in names:
                waiting[x] -= 1
                if not waiting[x]:
                    finish(x)

    def _bars(self) -> dict[str, int]:
        """What each song of a Rating has to reach to change it."""
        best: dict[str, int] = {}
        for c in self.charts:
            best[c["song"]] = max(best.get(c["song"], 0), song_rating(self.bases[c["key"]]["plan_best"]))
        return member_rating.bars(best)

    def _counts(self, c: dict, n: str, gain: float) -> bool:
        """Whether an action whose best team scores `gain` times the base's can change the Rating on
        this chart."""
        return song_rating(self._floor(c, n) * max(1, gain)) >= self.bars[c["song"]]

    def _bar(self, c: dict, n: str) -> float:
        """What a team of the action has to reach on a chart, on the base's scale: the base's plan, or
        in a Rating what would change it."""
        best = self.bases[c["key"]]["plan_best"]
        if not self.rating:
            return best
        return (self.bars[c["song"]] - 1) * RATING_DENOMINATOR * best / self._floor(c, n)

    def _sings(self, key: str, team: proposals.Pair) -> bool:
        """Whether the team's leader is one of the singers of a chart."""
        return f"chr-{team[0].split('-')[1]}" in self.casts[key]

    def _first_purchases(self, picks: list, turn: int) -> None:
        """Ask for the first purchase of the teams `picks` and learn from them. The second round, the
        first shown, also plans the base's own team with each action that changes it."""
        rows = {
            (c["key"], n): {proposals.pair(r): r for r in self._scr(c, n)["proposals"]}
            for c in self.charts
            for n in self.names
        }
        chosen: dict[tuple[str, str], list] = {}
        for key, n, team in picks:
            chosen.setdefault((key, n), []).append(rows[key, n][team])
        asks: dict[str, list] = {}
        alike: dict[tuple[str, tuple], list[str]] = {}
        for n in self.names:
            for c in self.charts:
                b, scr = self.bases[c["key"]], self._scr(c, n)
                mine = chosen.get((c["key"], n), [])
                new = not scr.get("opened") and (
                    bool(mine) or (turn == 1 and (not self.rating or self._counts(c, n, 1 + CHART_SLACK)))
                )
                if new:
                    scr["opened"] = bool(mine) or scr["reprice"]
                if turn and scr.get("opened") and scr["reprice"] and not scr.get("asked"):
                    scr["asked"] = True
                    # On one song the base's own team is planned whole at once, as what a card adds to
                    # it alone can lie under what a first purchase leaves out. Outside the team a new
                    # card is its Connect effect and the rank it brings: one plan estimates every card
                    # with the same ones.
                    rank = self._raise(n)
                    same = self.effects.get(n, "" if rank and n.startswith("new:") else n), rank
                    group = alike.setdefault((c["key"], same), [])
                    group.append(n)
                    if group[0] == n:
                        asks.setdefault(n, []).append((c, [[*b["plan_team"], b["plan_best"]]], self.rating))
                if mine:
                    asks.setdefault(n, []).append((c, mine, True))
        if turn == 1:
            asks = {n: asks.get(n, []) for n in self.names}
        self._price(asks, True, alike, turn)
        for key, n, team in picks:
            c = next(c for c in self.charts if c["key"] == key)
            price = next((r[2] for r in self._rows(c, n)[:-1] if proposals.pair(r) == team), None)
            if price is not None:  # one that could not be planned teaches nothing
                book = next(b for b in self.books if (key, n, team) in b.where)
                book.bought(key, n, team, price)

    def _openings(self) -> None:
        books = [b for b in self.books if b.teams]

        def close() -> list:
            return [pick for b in books for pick in b.close()]

        self._first_purchases([pick for b in books for pick in b.examples()], 0)
        self._first_purchases(close(), 1)
        turn = 2
        while picks := close():
            self._first_purchases(picks, turn)
            turn += 1
        self.counts["rounds"] = turn
        for c in self.charts:
            for n in self.names:
                scr = self._scr(c, n)
                scr.pop("asked", None)
                if self.rating and "opened" not in scr:
                    # An empirical chart screen, never used to remove a song from the base.
                    self.doc["rating_screened"] = self.doc.get("rating_screened", 0) + 1

    def _head(self) -> dict[str, list]:
        if not self.names:
            return {}

        def best(n: str, c: dict) -> float:
            return max(r[2] for r in self._rows(c, n))

        evaluation = report.evaluate(self.doc, self.charts, self.job.settings.threshold, self.run.account.doc)
        if self.rating:
            assert self.job.rating_combine is not None
            evaluation = self.job.rating_combine(evaluation)
        totals = next(iter(evaluation["objectives"].values()))["actions"]
        ranked = sorted(
            (n for n in totals if "error" not in totals[n]),
            key=lambda n: (-totals[n]["after_points"], n.split(":")[1]),
        )
        if not ranked:
            return {}
        chosen = priorities(ranked, self.origins)
        if not self.rating:
            bar = best(ranked[min(HEAD, len(ranked)) - 1], self.first)
            chosen.extend(
                n
                for n in ranked
                if n not in chosen
                and best(n, self.first) * (1 + MARGIN) >= bar
                and (
                    best(n, self.first) > self._floor(self.first, n)
                    or any(t[2] * (1 + MARGIN) >= bar for t in self._rows(self.first, n)[:-1])
                )
            )
        asks = {}
        for n in chosen:
            if totals[n].get("checked") == "plan":
                continue
            asks[n] = self._questions(n)
        return asks

    def _questions(self, n: str) -> list:
        """The plans that make an estimate final, for the head and for a row the player opens: on each
        chart the teams whose first purchase is close to the best, and the base's own team if the
        action changes it."""
        questions = []
        for obj in self.charts:
            scr = self._scr(obj, n)
            if self.rating and not scr.get("opened"):
                continue
            rows = self._rows(obj, n)
            quotes = [t for t in within(rows, max(r[2] for r in rows)) if t is not rows[-1]]
            if scr["reprice"] and "control" not in scr:
                quotes.append(rows[-1])
            questions.append((obj, quotes, False))
        return questions

    def _confirm(self, asks: dict[str, list]) -> None:
        for n in asks:
            for c in self.charts:
                # The final comparison contains completed purchases only.
                b, scr, floor = self.bases[c["key"]], self._scr(c, n), self._floor(c, n)
                key = detail.key(*b["plan_team"])
                kept = scr.get("control", 0) > floor
                self._rows(c, n)[:] = [[*b["plan_team"], scr["control"] if kept else floor]]
                scr["plan_details"] = {
                    key: scr["plan_details"][key] if kept else dict(focus=b["plan_focus"], connect=None)
                }
        self._price(asks, False)
        self._ranks_alone(asks)

    def _ranks_alone(self, asks: dict[str, list]) -> None:
        """Where a confirmed action's best is the base's own team with the card in a Connect socket and
        its holomem at a higher rank, plan it with the rank alone, to tell the two parts apart."""
        jobs, batches = [], []
        for n in asks:
            change = (n.split(":")[0], n.split(":")[1])
            for c in self.charts if self._raise(n) else ():
                rows, scr, b = self._rows(c, n), self._scr(c, n), self.bases[c["key"]]
                control = rows[-1]
                held = scr["plan_details"].get(detail.key(*control[:2]), {})
                if not held.get("connect") or control[2] < max(r[2] for r in rows):
                    continue
                doc = self.run.account.document(None)
                if change[0] == "new":
                    power = self._rec(c)["power_up_with_one"]
                    doc["player"] = dict(doc.get("player") or {}, power_up_permyriad=power)
                batch = en.PlanBatch(
                    c["difficulty"],
                    self.a,
                    None,
                    json.dumps(doc).encode(),
                    self.run.grants(change),
                    original=self.original,
                )
                batch.add(c, b["plan_team"])
                batches.append(batch)
                jobs.append((n, c, scr))
        if not jobs:
            return
        for i, out in self.run._dispatch_plans(batches, self.original):
            n, c, scr = jobs[i]
            if isinstance(out, Exception):  # the figure stands; only its parts are not told apart
                continue
            score = next(iter(out.values()))[0]
            scr["plan_points"] = max(self._floor(c, n), score or 0)
        self.counts["ranks"] = self.counts.get("ranks", 0) + len(batches)
        for n in dict.fromkeys(n for n, _, _ in jobs):
            self._publish(n, False, len(asks), len(asks))

    def confirm(self, saved: dict, n: str) -> dict:
        self.doc = self.run.doc = saved["raw"]
        # Rating filters the aggregate, never the individual charts.
        self.doc["focus"] = self.job.focus
        self.bases = {k: b for rec in self.doc["difficulties"].values() for k, b in rec["bases"].items()}
        self._confirm({n: self._questions(n)})
        return self.doc

    def _plan(self) -> None:
        self.origins = obtain.origins(en.paths.REPO / "data/gacha", time())
        # A completed plan can move an estimate into either leading group.
        while asks := self._head():
            self.run._check()
            self._confirm(asks)

    def calculate(self) -> dict:
        start = clock()
        self.doc.update(shortlist=True, phases=self.phases, purchases=self.counts)
        for stage, work in [
            ("base", self._base),
            ("search", self._search),
            ("opening", self._openings),
            ("plan", self._plan),
        ]:
            self.run._check()
            at = clock()
            work()
            self.phases[stage] = clock() - at
        self.doc["seconds"] = clock() - start
        return self.doc
