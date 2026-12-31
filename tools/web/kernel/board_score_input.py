"""Compile physical board operations once for a fixed team, valuation and song."""

from __future__ import annotations

import copy
import ctypes as C
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

import numpy as np
import score_batch as batch

from hbuilder.domain import board, song
from hbuilder.domain.scoring import score_with_breakdown
from hbuilder.domain.scoring_config import ScoringConfig
from hbuilder.domain.team import Team

# each board cell the sockets reach, by skill tree (held, so its id stays its own), sockets and
# card shapes, the last set only (about 1 MB each): a plan's judge calls share their sockets and
# would build it again for each
_HITS: dict = {}


def _hits(skilltree: dict, members: dict, sockets: tuple, shapes: dict) -> dict:
    """`{(holomem, x, y): [(socket index, shape), ...]}`: the cells each socket's card reaches,
    per shape. Read only: the lists are shared by every map built from the same sockets."""
    key = (id(skilltree), sockets, tuple(shapes.items()))
    held = _HITS.get(key)
    if held is not None and held[0] is skilltree:
        return held[1]
    hits: dict = defaultdict(list)
    for i, (name, socket) in enumerate(sockets):
        x, y = members[name][socket]
        for area, shape in shapes.items():
            for dx, dy in skilltree["extents"][area]:
                hits[name, x + dx, y + dy].append((i, shape))
    found = dict(hits)
    # the server judges in threads: another one may clear the table between two statements here,
    # so the answer is the local dict, never a read back
    if _HITS:
        _HITS.clear()
    _HITS[key] = (skilltree, found)
    return found


class SocketMap:
    """Reach geometry for a fixed set of unlocked sockets and eligible account cards."""

    def __init__(
        self,
        node_keys: Sequence[tuple[str, str]],
        sockets: Sequence[tuple[str, str]],
        card_ids: Sequence[str],
        skilltree: dict,
        levels,
    ):
        self.cards = {card: i for i, card in enumerate(card_ids)}
        self.sockets = tuple(sockets)
        if len(set(sockets)) != len(sockets) or len(self.cards) != len(card_ids):
            raise ValueError("socket and card IDs must be unique")
        members = {m["name"]: skilltree["models"][m["model"]] for m in skilltree["members"]}
        shapes: dict[str, int] = {}
        card_shapes, permils = [], []
        for card in card_ids:
            effect = skilltree["connect"][skilltree["card_connect"][card]]
            card_shapes.append(shapes.setdefault(effect["area"], len(shapes)))
            level, _ = levels.for_card(card)
            permils.append(int(effect["levels"][level - 1]["v"]))
        hits = _hits(skilltree, members, self.sockets, shapes)
        reaches = [hits.get((name, *members[name][node]), ()) for name, node in node_keys]
        self.layout = batch.Layout.build(reaches, len(sockets), card_shapes, permils)

    def place(self, slots: dict[tuple[str, str], str]) -> C.Array:
        if not slots.keys() <= set(self.sockets):
            raise ValueError("placement uses a socket outside the unlocked set")
        occupants = [self.cards[slots[key]] if key in slots else -1 for key in self.sockets]
        return self.layout.place(occupants)


class DealScores:
    """The exact scores of `programs` under placements of `atlas`'s cards, each worked out once per what
    the program sees of the placement.

    Between two placements a program (its team, chart, objective and boards fixed) differs only in its
    nodes' multipliers; a node's multiplier comes from the cards that reach it, by their shape and permil,
    and a score reads some nodes only (`BoardProgram.read_nodes`). A program's key is therefore, for each
    socket some card of which reaches a node read, the kind of the card there (its shape and permil), or
    0 where that card reaches none. Equal keys: equal multipliers on every node read, the same score."""

    # the scores kept per program, some 200 bytes each: past them the program's memory starts again
    MOST = 20_000

    def __init__(self, atlas: SocketMap, programs: Sequence[BoardProgram]) -> None:
        layout = atlas.layout
        self.atlas, self.programs = atlas, list(programs)
        self._sockets = frozenset(atlas.sockets)
        kinds: dict = {}
        self._kind = {
            card: kinds.setdefault((layout.shape[i], layout.permil[i]), len(kinds) + 1)
            for card, i in atlas.cards.items()
        }
        if len(kinds) > 255:
            raise ValueError("too many kinds of Connect card for a placement key")
        by_shape: dict = defaultdict(list)
        for (shape, _permil), k in kinds.items():
            by_shape[shape].append(k)
        # per program: its sockets, and per socket and kind of card the kind, or 0 where it reaches nothing
        self._seen = []
        for program in self.programs:
            seen = np.zeros((len(atlas.sockets), len(kinds) + 1), dtype=np.uint8)
            for node in program.read_nodes():
                for e in range(layout.offsets[node], layout.offsets[node + 1]):
                    hit = layout.reach[e]
                    for k in by_shape[hit.shape]:
                        seen[hit.socket, k] = k
            at = np.flatnonzero(seen.any(axis=1))
            self._seen.append((at, np.arange(len(at)), seen[at]))
        self._known: list[dict] = [{} for _ in self.programs]
        # `stand`: a trial handle per program on the placement stood on, and that placement
        self._trials: list = []
        self._standing: list[int] = []

    def stand(self, slots: dict[tuple[str, str], str]) -> bool:
        """`slots` becomes the placement `ceilings` compares others with. False when a program
        cannot be tried from it (`BoardProgram.trial`)."""
        cards = self._occupants(slots)
        if not self._trials:
            trials = [program.trial(self.atlas.layout, cards) for program in self.programs]
            if any(t is None or t.state is None for t in trials):
                return False
            self._trials = trials
        else:
            changes = self._changes(cards)
            for t in self._trials if changes else ():
                if t.trial(changes) is None:
                    return False
                t.keep()
        self._standing = cards
        return True

    def ceilings(self, slots: dict[tuple[str, str], str], standing: Sequence[float]) -> list[float] | None:
        """Each program's score of the placement `slots`, or its `standing` one (its score of the
        placement stood on) where the bound of a trial proves the score not above it: never less than
        the score. None when any declines the placement."""
        out = []
        changes = self._changes(self._occupants(slots))
        for known, key, trial, floor in zip(self._known, self.keys(slots), self._trials, standing):
            score = known.get(key)
            if score is None:
                got = trial.most(changes, floor)
                if got is None:
                    return None
                score, exact = got
                if exact:
                    self._hold(known, key, score)
            out.append(score)
        return out

    def _occupants(self, slots: dict[tuple[str, str], str]) -> list[int]:
        return [self.atlas.cards[slots[s]] if s in slots else -1 for s in self.atlas.sockets]

    def _changes(self, cards: list[int]) -> list[tuple[int, int]]:
        return [(s, c) for s, (c, was) in enumerate(zip(cards, self._standing, strict=True)) if c != was]

    def _hold(self, known: dict, key: bytes, score: float) -> None:
        if len(known) >= self.MOST:
            known.clear()
        known[key] = score

    def keys(self, slots: dict[tuple[str, str], str]) -> list[bytes]:
        """Each program's key of the placement `slots`."""
        if not slots.keys() <= self._sockets:
            raise ValueError("placement uses a socket outside the unlocked set")
        if len(set(slots.values())) != len(slots):
            raise ValueError("placement uses a card twice")
        kinds = np.array([self._kind[slots[s]] if s in slots else 0 for s in self.atlas.sockets], np.intp)
        return [seen[row, kinds[at]].tobytes() for at, row, seen in self._seen]

    def __call__(self, slots: dict[tuple[str, str], str]) -> list[float] | None:
        """Each program's score of the placement `slots`; None when any declines it."""
        keys = self.keys(slots)
        new = [i for i, key in enumerate(keys) if key not in self._known[i]]
        if new:
            values = self.atlas.place(slots)
            moves = [self.programs[i].move(values) for i in new]  # type: ignore[arg-type]
            if any(m is None for m in moves):
                return None
            got = batch.score([m for m in moves if m is not None])
            if any(g is None for g in got):
                return None
            for i, g in zip(new, got):
                self._hold(self._known[i], keys[i], g[0])  # type: ignore[index]
        return [known[key] for known, key in zip(self._known, keys)]


class BoardProgram:
    """One template of possible nodes, in their scoring order. Zero disables a node.

    The template and every selection must preserve character and per-character node
    order. Resolve a new program for a new team, chart, objective or forced order.
    An unsupported candidate returns None so the planner can use its exact scorer.
    A song with no credited cast (a whole-roster one) has its bonus summed over every board, as
    `BoardModel.score_bonus_rate` does; `pooled` False declines such a song.

    A PASSIVE Activation Rate UP tied at its cut pays different members in different slot
    orders (`PreparedChartOutcome.member_rates`), and one compiled program holds one rate per
    ACTIVE. The program is then one part per set of those rates, each over the orders that
    pay so; a move or a trial is the best of the parts (`score_batch.MaxMove`, `_MaxTrial`),
    as the exact scorer's best of the 120 orders whatever the board. With one set it is that
    part's own move and trial.
    """

    def __init__(
        self,
        template: board.BoardModel,
        team: Team,
        chart: song.SongChart,
        cfg: ScoringConfig,
        *,
        absolute: bool,
        only_order: Sequence[str] | None = None,
        pooled: bool = True,
    ):
        if team.leader is None:
            raise ValueError("board planning requires a leader")
        leader, members = team.leader, team.members
        plain = replace(cfg, board=board.BoardModel(characters={}))
        power = song.overall_power_for(members, leader, plain) if absolute else None
        outcomes = song.prepare_chart_outcomes(
            members, leader, chart, plain, deck_power=power, auto=cfg.song_auto, only_order=only_order
        )
        groups: dict[tuple, list] = {}
        for v in outcomes or ():
            groups.setdefault(v.member_rates, []).append(v)
        self.outcomes = outcomes
        parts = [tuple(group) for group in groups.values()] if len(groups) > 1 else [outcomes]
        first = _Part(template, team, chart, cfg, plain, absolute, pooled, parts[0])
        self._parts = [first]
        for part in parts[1:]:
            self._parts.append(
                first.sibling(part) or _Part(template, team, chart, cfg, plain, absolute, pooled, part)
            )

    def __getattr__(self, name: str):
        # the compiled fields of the program (`keys`, `_ops`, `_uncertain`, ...): its first part's,
        # the template's own in every part
        if name == "_parts":
            raise AttributeError(name)
        return getattr(self._parts[0], name)

    def __setattr__(self, name: str, value) -> None:
        # a field set on the program (`_cap` for a bound, `_uncertain`) is set on every part
        if name in ("_parts", "outcomes"):
            object.__setattr__(self, name, value)
        else:
            for part in self._parts:
                setattr(part, name, value)

    def read_nodes(self) -> frozenset[int]:
        """The template nodes whose multiplier the score reads, in any part."""
        return frozenset().union(*(part.read_nodes() for part in self._parts))

    def multipliers(self, model: board.BoardModel) -> list[float] | None:
        return self._parts[0].multipliers(model)

    def move(self, values: Sequence[float]) -> batch.Move | batch.MaxMove | None:
        """The part's move, or the best of the parts' (None when any declines)."""
        if len(self._parts) == 1:
            return self._parts[0].move(values)
        moves = [part.move(values) for part in self._parts]
        if any(m is None for m in moves):
            return None
        return batch.MaxMove(moves)

    def trial(self, layout: batch.Layout, occupants: Sequence[int], bought: Sequence[bool] | None = None):
        """The part's `batch.Trial`, or one over every part that answers their best."""
        if len(self._parts) == 1:
            return self._parts[0].trial(layout, occupants, bought)
        handles = [part.trial(layout, occupants, bought) for part in self._parts]
        if any(h is None for h in handles):
            for h in handles:
                if h is not None:
                    h.close()
            return None
        return _MaxTrial(handles)


class _MaxTrial:
    """`batch.Trial` over the parts of one program, each on the same cards and nodes: every
    answer is the best of the parts' (`batch.best_of`), declined when a part declines. The
    exact Connect deal is searched on each part and the best answer taken, since the best of
    the parts' optima is the optimum of their best."""

    def __init__(self, handles: list) -> None:
        self._h = self.parts = handles
        self._pending = False

    @property
    def state(self):
        return batch.best_of([h.state for h in self._h])

    def trial(self, sockets=(), nodes=(), floor: float | None = None):
        got = [h.trial(sockets, nodes, floor) for h in self._h]
        self._pending = False
        if any(g is None for g in got):
            return None
        exact = [g for g in got if g is not batch.BELOW]
        if not exact or (floor is not None and max(g[0] for g in exact) <= floor):
            return batch.BELOW
        # a part proven below the floor is walked too, so that every part holds the trial to keep
        for i, g in enumerate(got):
            if g is batch.BELOW:
                got[i] = self._h[i].trial(sockets, nodes)
        if any(g is None for g in got):
            return None
        self._pending = True
        return batch.best_of(got)

    def most(self, sockets, floor: float) -> tuple[float, bool] | None:
        self._pending = False
        got = [h.most(sockets, floor) for h in self._h]
        if any(g is None for g in got):
            return None
        best = max(g[0] for g in got)
        return best, any(exact and value == best for value, exact in got)

    def measure(self, sockets=(), nodes=()) -> float | None:
        self._pending = False
        got = [h.measure(sockets, nodes) for h in self._h]
        return None if any(g is None for g in got) else max(got)

    def trust(self, on: bool = True, memo: batch.TrialMemo | None = None) -> None:
        # a memo holds what one program's walks gave: one per part, kept with the caller's memo
        if memo is not None:
            parts = getattr(memo, "parts", None)
            if parts is None or len(parts) != len(self._h):
                parts = memo.parts = [batch.TrialMemo() for _ in self._h]  # type: ignore[attr-defined]
        for i, h in enumerate(self._h):
            h.trust(on, None if memo is None else memo.parts[i])  # type: ignore[attr-defined]

    def keep(self) -> None:
        if not self._pending:
            raise ValueError("no exact trial to keep")
        for h in self._h:
            h.keep()
        self._pending = False

    def _occupants(self, h) -> list[int]:
        layout = h._held[0].layout.contents
        occupants = (C.c_int32 * max(1, layout.sockets))()
        h._lib.hb_trial_state(h._h, occupants, C.byref(h._out))
        return list(occupants)[: layout.sockets]

    def _move_to(self, h, occupants: list[int]) -> bool:
        """`h` on the cards `occupants`: False when it declines them."""
        now = self._occupants(h)
        changes = [(s, c) for s, (c, was) in enumerate(zip(occupants, now, strict=True)) if c != was]
        if not changes:
            return h.state is not None
        if h.trial(sockets=changes) is None:
            return False
        h.keep()
        return True

    def deal(self, team, is_team, kinds, passes: int, restore=(), unlisted=None):
        self._pending = False
        found = [h.deal(team, is_team, kinds, passes, restore, unlisted) for h in self._h]
        if any(f is None for f in found):
            return None
        best = max(range(len(found)), key=lambda i: found[i][1].value)
        cards, result = found[best]
        for i, h in enumerate(self._h):
            if i != best and not self._move_to(h, cards):
                return None
        out = batch.DealResult(
            sum(f[1].scored for f in found),
            sum(f[1].restored for f in found),
            max(f[1].start for f in found),
            self.state[0] if self.state is not None else result.value,
        )
        return cards, out

    def many(self, moves, first: int = -1, floor: float = 0.0):
        self._pending = False
        runs = [h.many(moves, -1) for h in self._h]
        tried = sum(r[2] for r in runs)
        values = [
            None if any(r[1][k] is None for r in runs) else max(r[1][k] for r in runs)
            for k in range(len(moves))
        ]
        if first < 0:
            return -1, values, tried
        for k, v in enumerate(values):
            if v is not None and (v > floor if first == 0 else v >= floor):
                for h in self._h:
                    if h.trial(sockets=moves[k]) is None:
                        return -1, [], tried
                    h.keep()
                return k, [], tried
        return -1, [], tried

    def counts(self) -> dict[str, int]:
        total: dict[str, int] = {}
        for h in self._h:
            for k, v in h.counts().items():
                total[k] = total.get(k, 0) + v
        return total

    def close(self) -> None:
        for h in self._h:
            h.close()

    def __enter__(self) -> _MaxTrial:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class _Part:
    """`BoardProgram` compiled over outcomes that share one rate per ACTIVE."""

    # `_jobs_with`: the jobs it copies, and the copy of each skill effect up met
    _jobs_at: tuple[C.Array, dict[float, C.Array]] | None = None

    def __init__(
        self, template, team: Team, chart, cfg: ScoringConfig, plain, absolute: bool, pooled: bool, outcomes
    ):
        leader, members = team.leader, team.members
        self.outcomes = outcomes
        nodes = [(name, n) for name, cb in template.characters.items() for n in cb.nodes]
        self.keys = tuple((name, n.node_id) for name, n in nodes)
        self._node_effects = tuple(n.effects for _, n in nodes)
        if len(set(self.keys)) != len(self.keys):
            raise ValueError("duplicate node in physical board template")
        self._index = {key: i for i, key in enumerate(self.keys)}
        self._characters = set(template.characters)
        self._available = bool(self.outcomes and cfg.activation_rate_model.name == "multiplicative")
        if not self._available or self.outcomes is None:
            return
        o = self.outcomes[0]
        # one set of ACTIVE sources for every outcome
        self._available = all(
            v.active_sources == o.active_sources
            and v.rider_rates == o.rider_rates
            and v.member_rates == o.member_rates
            for v in self.outcomes
        )
        singers = set(template._holomem_names(chart.singers))
        self._cap = board.SONG_ALL_CAP_PERMIL / 1000
        self._basis = batch.PowerBasis()
        self._basis.absolute = int(absolute)
        self._basis.fixed = o.fixed_stat_sum
        self._basis.grouping_cap = board.GROUPING_ALL_CAP
        if absolute:
            breakdown = score_with_breakdown(team, plain)
            self._basis.fixed = breakdown.overall_power_stat_sum
            self._basis.memory = breakdown.memory_bonus or 0
            self._basis.bases[:] = breakdown.power_up_bases
            self._basis.permyriad = (cfg.account.power_up_permyriad or 0) if cfg.account else 0
        for i, card in enumerate(members):
            self._basis.stats[i][:] = [card.stat(stat) for stat in board.STAT_NAMES]
        self._all_fire = cfg.active_all_fire
        self._leader_rate: list[tuple[int, float]] = []
        self._skill: tuple[list, list] = ([], [])
        self._uncertain: set[int] = set()
        by_kind: dict = defaultdict(list)
        stats = []
        team_names = {c.member for c in (*members, leader)}
        for name, cb in template.characters.items():
            for node in cb.nodes:
                index = self._index[name, node.node_id]
                for e in node.effects:
                    kind = e.kind
                    if kind == "song_score_bonus":
                        if (e.song_scope or "all") == (chart.singer_type if chart.singers else "all"):
                            by_kind[name, kind].append((index, e.value))
                        continue
                    if kind in ("cooldown_shorten", "activation_rate_up"):
                        if not e.conditional:
                            if e.scope == "leader" and name == leader.member:
                                self._leader_rate.append((index, e.value))
                            elif e.scope == "member" and name in team_names:
                                by_kind[name, kind].append((index, e.value))
                            else:
                                continue
                            if o.active_elsewhere:
                                self._uncertain.add(index)
                        continue
                    if kind == "ignored" or (e.conditional and name not in singers):
                        continue
                    mask = sum(
                        1 << i for i, c in enumerate(members) if board._reaches_one(e, name, leader.member, c)
                    )
                    if not mask:
                        continue
                    if kind == "skill_effect_up":
                        self._skill[int(e.conditional)].append((index, e.value))
                    elif kind in ("stat", "rate"):
                        stat_mask = 7 if e.stat == "all" else 1 << board.STAT_NAMES.index(e.stat)
                        if board._is_grouping_all(e) and not e.conditional:
                            op = 1
                        else:
                            op = (
                                (3 if e.conditional else 0) if kind == "stat" else (4 if e.conditional else 2)
                            )
                        stats.append(batch.StatOp(index, op, mask, stat_mask, e.value))
                    else:
                        self._uncertain.add(index)
        self._ops = (batch.StatOp * len(stats))(*stats)
        self._by_kind = by_kind
        self._credited = [
            [p for name in names for p in by_kind.get((name, "song_score_bonus"), ())]
            # no credited cast: `BoardModel.score_bonus_rate`, one running sum over every board
            for names in (
                [[name] for name in singers] if chart.singers or not pooled else [template.characters]
            )
        ]
        if not pooled:
            self._available &= bool(chart.singers)
        self._members = tuple(card.member for card in members)
        self._compile()

    def sibling(self, outcomes) -> _Part | None:
        """This part over other `outcomes` of the same program, what does not depend on the members'
        rates shared: the nodes, the power and the effects by kind. None where the outcomes differ in
        more than that."""
        mine, o = (self.outcomes or [None])[0], outcomes[0]
        if (
            not self._available
            or mine is None
            or (o.fixed_stat_sum, bool(o.active_elsewhere))
            != (mine.fixed_stat_sum, bool(mine.active_elsewhere))
            or any(
                v.active_sources != o.active_sources
                or v.rider_rates != o.rider_rates
                or v.member_rates != o.member_rates
                for v in outcomes
            )
        ):
            return None
        part = copy.copy(self)
        part.outcomes = outcomes
        part._compile()
        return part

    def _compile(self) -> None:
        """The arrays that read the outcomes' ACTIVE sources, rates and jobs."""
        assert self.outcomes
        o, by_kind = self.outcomes[0], self._by_kind
        effects: list[batch.Effect] = []

        def span(pairs):
            start = len(effects)
            effects.extend(batch.Effect(node, value) for node, value in pairs)
            return batch.Span(start, len(effects) - start)

        singer_spans = [span(pairs) for pairs in self._credited]
        self._active = []
        # the members' PASSIVE rates as the outcomes were scored with them, on the plain board
        passive = dict(zip(self._members, o.member_rates, strict=True))
        self._passive_node = False
        for term, name, interval, manual, base, rate in o.active_sources:
            prob = list(by_kind.get((name, "activation_rate_up"), ()))
            add = passive.get(name, 0)
            if add:
                prob.append((len(self.keys), add))
                self._passive_node = True
            self._active.append(
                batch.Active(
                    term,
                    span(by_kind.get((name, "cooldown_shorten"), ())),
                    span(prob),
                    interval,
                    manual,
                    base,
                    rate,
                )
            )
        self._effects = (batch.Effect * len(effects))(*effects)
        self._singers = (batch.Span * len(singer_spans))(*singer_spans)
        self._rates = (batch.D * len(o.rider_rates))(*o.rider_rates)
        self._jobs = (batch.ChartJob * len(self.outcomes))(*(batch.pack(v) for v in self.outcomes))

    def read_nodes(self) -> frozenset[int]:
        """The template nodes whose multiplier the score reads: a stat op's, an effect's (singer
        bonus, cooldown, activation), the leader's rate, a skill effect up, and a node that
        declines when bought. A Connect card reaching none of them cannot move the score."""
        skill = getattr(self, "_skill", ((), ()))
        nodes = {op.node for op in getattr(self, "_ops", ())} | {
            e.node for e in getattr(self, "_effects", ())
        }
        nodes |= {i for i, _ in getattr(self, "_leader_rate", ())} | {i for i, _ in (*skill[0], *skill[1])}
        nodes |= getattr(self, "_uncertain", set())
        return frozenset(n for n in nodes if n < len(self.keys))

    def multipliers(self, model: board.BoardModel) -> list[float] | None:
        """Encode an already assembled candidate, declining foreign or reordered nodes."""
        values = [0.0] * len(self.keys)
        previous = -1
        for name, cb in model.characters.items():
            if name not in self._characters:
                return None
            for n in cb.nodes:
                i = self._index.get((name, n.node_id), -1)
                if i <= previous or n.effects != self._node_effects[i]:
                    return None
                previous = i
                values[i] = n.connect_multiplier
        return values

    def trial(self, layout: batch.Layout, occupants: Sequence[int], bought: Sequence[bool] | None = None):
        """A `batch.Trial` on this program with the Connect cards `occupants` (a card index of
        `layout` or -1 per socket) and the nodes `bought` (None: every node): each trial scores
        as `batch.score([self.move(values)])` on the state's values with the trial's changes
        (a node not bought at zero). None when this program declines every move."""
        if not self._available or self.outcomes is None:
            return None
        nodes = len(self.keys)
        if layout.nodes != nodes:
            raise ValueError("the layout covers another template")
        o = self.outcomes[0]
        block = batch.Power(0.0, song.SCORE_COEFFICIENT, o.music, o.perfect, 0.0)
        active = (batch.Active * len(self._active))(*self._active)
        leader = (batch.Effect * len(self._leader_rate))(*(batch.Effect(i, v) for i, v in self._leader_rate))
        skill_pairs = [*self._skill[0], *self._skill[1]]
        skill = (batch.Effect * len(skill_pairs))(*(batch.Effect(i, v) for i, v in skill_pairs))
        uncertain = sorted(self._uncertain)
        unsure = (batch.I * len(uncertain))(*uncertain)
        move = batch.Move(
            self._jobs,
            len(self._jobs),
            None,
            nodes + int(self._passive_node),
            self._effects,
            len(self._effects),
            self._singers,
            len(self._singers),
            self._cap,
            active,
            len(active),
            self._all_fire,
            self._rates,
            C.pointer(block),
        )
        program = batch.TrialProgram(
            move,
            self._ops,
            len(self._ops),
            C.pointer(self._basis),
            leader,
            len(leader),
            skill,
            len(self._skill[0]),
            len(self._skill[1]),
            unsure,
            len(uncertain),
            int(self._passive_node),
            C.pointer(layout),
        )
        held = (self, layout, block, active, leader, skill, unsure)
        return batch.Trial(program, occupants, bought, held)

    def _jobs_with(self, skill_up: float) -> C.Array:
        """Every outcome's job at this skill effect up. A move only reads its jobs, so those of one
        value are built once and shared: moves differ in it by the few Connect cards that reach it."""
        if self._jobs_at is None or self._jobs_at[0] is not self._jobs:
            self._jobs_at = (self._jobs, {})
        made = self._jobs_at[1]
        jobs = made.get(skill_up)
        if jobs is None:
            jobs = (batch.ChartJob * len(self._jobs))(*self._jobs)
            for job in jobs:
                job.skill_up = skill_up
            if len(made) >= 32:
                made.clear()
            made[skill_up] = jobs
        return jobs

    def move(self, values: Sequence[float]) -> batch.Move | None:
        """Borrow a dense double array or copy a sequence. Keep borrowed values
        immutable until scoring finishes. Zero means that the node is unbought.
        """
        if len(values) != len(self.keys):
            raise ValueError("supply every node's physical multiplier")
        if not self._available or any(values[i] for i in self._uncertain):
            return None
        if isinstance(values, C.Array) and values._type_ is batch.D:
            mu = values
            if self._passive_node:
                mu = (batch.D * (len(values) + 1))()
                C.memmove(mu, values, C.sizeof(values))
                mu[len(values)] = 1.0
        elif self._passive_node:
            mu = (batch.D * (len(values) + 1))(*values, 1.0)
        else:
            mu = (batch.D * len(values))(*values)
        power = self._basis.resolve(self._ops, mu)
        if power is None:
            return None
        assert self.outcomes
        o = self.outcomes[0]
        block = batch.Power(power, song.SCORE_COEFFICIENT, o.music, o.perfect, 0.0)

        # BoardDigest adds in physical order, then joins cast and unconditional halves.
        def fold(pairs):
            total = 0.0
            for i, value in pairs:
                total += values[i] * value
            return total

        leader_rate = fold(self._leader_rate)
        active = (batch.Active * len(self._active))(*self._active)
        for a in active:
            a.team_rate += leader_rate
        skill_up = fold(self._skill[0]) + fold(self._skill[1])
        jobs = self._jobs_with(skill_up)
        return batch.Move(
            jobs,
            len(jobs),
            mu,
            len(mu),
            self._effects,
            len(self._effects),
            self._singers,
            len(self._singers),
            self._cap,
            active,
            len(active),
            self._all_fire,
            self._rates,
            C.pointer(block),
        )
