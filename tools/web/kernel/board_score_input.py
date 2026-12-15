"""Compile physical board operations once for a fixed team, valuation and song."""

from __future__ import annotations

import ctypes as C
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

import score_batch as batch

from hbuilder.domain import board, song
from hbuilder.domain.scoring import score_with_breakdown, with_passive_activation_rates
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


class BoardProgram:
    """One template of possible nodes, in their scoring order. Zero disables a node.

    The template and every selection must preserve character and per-character node
    order. Resolve a new program for a new team, chart, objective or forced order.
    An unsupported candidate returns None so the planner can use its exact scorer.
    `pooled`: a song with no credited cast is scored too, its bonus summed over every board;
    without it such a song is declined.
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
        pooled: bool = False,
    ):
        if team.leader is None:
            raise ValueError("board planning requires a leader")
        leader, members = team.leader, team.members
        plain = replace(cfg, board=board.BoardModel(characters={}))
        power = song.overall_power_for(members, leader, plain) if absolute else None
        self.outcomes = song.prepare_chart_outcomes(
            members, leader, chart, plain, deck_power=power, auto=cfg.song_auto, only_order=only_order
        )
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
        self._available = all(
            v.active_sources == o.active_sources and v.rider_rates == o.rider_rates for v in self.outcomes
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
        effects: list[batch.Effect] = []

        def span(pairs):
            start = len(effects)
            effects.extend(batch.Effect(node, value) for node, value in pairs)
            return batch.Span(start, len(effects) - start)

        if chart.singers or not pooled:
            self._available &= bool(chart.singers)
            singer_spans = [span(by_kind[name, "song_score_bonus"]) for name in singers]
        else:
            # no credited cast: `BoardModel.score_bonus_rate`, one running sum over every board
            singer_spans = [
                span([p for name in template.characters for p in by_kind.get((name, "song_score_bonus"), ())])
            ]
        self._active = []
        passive = with_passive_activation_rates(members, plain, leader)
        self._passive_node = False
        for term, name, interval, manual, base, rate in o.active_sources:
            prob = list(by_kind[name, "activation_rate_up"])
            add = passive.board.uptime_for(name)[0] if passive.board else 0
            if add:
                prob.append((len(self.keys), add))
                self._passive_node = True
            self._active.append(
                batch.Active(
                    term, span(by_kind[name, "cooldown_shorten"]), span(prob), interval, manual, base, rate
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

    def move(self, values: Sequence[float]) -> batch.Move | None:
        """Borrow a dense double array or copy a sequence. Keep borrowed values
        immutable until scoring finishes. Zero means that the node is unbought.
        """
        if len(values) != len(self.keys):
            raise ValueError("supply every node's physical multiplier")
        if not self._available or any(values[i] for i in self._uncertain):
            return None
        if isinstance(values, C.Array) and values._type_ is batch.D and not self._passive_node:
            mu = values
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
        jobs = (batch.ChartJob * len(self._jobs))(*self._jobs)
        for job in jobs:
            job.skill_up = skill_up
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
