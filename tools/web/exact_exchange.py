"""A team's board plan valued by the exact score the row is served at, for the joint planner
(`joint_plan`).

The fast planner (`board_plan_fast`) buys on an additive stand-in: what each node adds alone, on
the cards the account has in its Connect sockets. Two plans it ranks one way the exact score may
rank the other: a song bonus the plan's own cards already bring to its cap is worth nothing, a
node under a Connect card is worth more than its twin on another board, and the cooldown counts
pay together. Here a plan is measured AS IT IS SERVED:

* `ExactBoards`: the score program over every node a plan may hold, its cards dealt by that same
  score (`score_batch.Trial`), and the screen of joint cooldown vectors on it;
* `revalue`: every node valued again by the exact score around the plan and its cards, the fast
  planner's inputs for buying the boards again;
* `Polish`: one plan's exact value with its cards searched, its rank net of what the resets must
  earn, its members' Act levels, and the fast planner's constructions on the inputs measured
  around it; `joint_plan.JointPolish` searches from there.
"""

from __future__ import annotations

import copy
import dataclasses
import time
from collections.abc import Mapping, Sequence
from typing import Any

import tree_optimise as to

# What a song bonus past its cap is worth on a singer's board off the team while the plan is
# searched: its points are idle there, and with the cap covered by more nodes weaker cards do. More
# than a node of the account that adds nothing, far less than the smallest node of the song.
SPARE_BONUS = 30.0
# The boards `ExactBoards.screen` holds, each with its digest, before it starts again.
SCREEN_BOARDS = 4096


class ExactBoards:
    """The exact score of a team on one chart as a function of every board's nodes and Connect
    cards: a board program over ALL the nodes a plan may hold (team and bench) and a trial handle
    on any of its states."""

    # whether the song bonus is priced by the pool's terms (`pool_climb.PoolExact.price_bonus`)
    priced = False

    def __init__(
        self, leaf, team, chart, tree_for, budget_for, boards: Mapping, like: ExactBoards | None = None
    ) -> None:
        """`like`: the same team, boards and leaf on another chart; what no chart changes (the boards
        off the team, parsed, and the account's cards) is that one's."""
        import connect_exact  # noqa: PLC0415
        import materials_plan  # noqa: PLC0415
        import score_batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415

        from hbuilder.domain.board_plan import PlanCache  # noqa: PLC0415
        from hbuilder.solver.parallel_refine import board_from_state, song_cast  # noqa: PLC0415

        self.leaf, self.team, self.chart, self.cfg = leaf, team, chart, leaf.cfg
        self.tree_for, self.budget_for = tree_for, budget_for
        self.team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
        self.names = leaf.name_by_chr or {}
        self.cards = leaf.connect_cards or {}
        state = {c: {"nodes": sorted(n), "slots": {}} for c, n in boards.items() if c in self.team_chrs}
        # the boards off the team as the leaf reads them, and the cache that holds them parsed
        self.bench: Any = (
            like.bench
            if like is not None
            else materials_plan.bench_from_plan(
                {c: {"nodes": sorted(n)} for c, n in boards.items() if c not in self.team_chrs},
                self.team_chrs,
            )
        )
        self.parsed: Any = like.parsed if like is not None else PlanCache((), 0.0, 0.0)
        self.template, _placed = board_from_state(
            team,
            state,
            cfg=leaf.cfg,
            skilltree=leaf.skilltree,
            node_effect_ids=leaf.node_effect_ids,
            tree_for=tree_for,
            connect_cards=leaf.connect_cards,
            bench_characters=self.bench,
            name_by_chr=leaf.name_by_chr,
            sings=song_cast(chart) if chart is not None else False,
            use_slots=leaf.board_state_slots,
            bench_sockets=leaf.bench_sockets,
            bench_cache=self.parsed,
            placed=False,
        )
        self.program = BoardProgram(
            self.template,
            team,
            chart,
            leaf.cfg,
            absolute=bool(leaf.cfg.song_absolute_deck_power),
            pooled=True,
        )
        self.back = {name: c for c, name in self.names.items()}
        self.index = {
            (self.back[name], n): i for i, (name, n) in enumerate(self.program.keys) if name in self.back
        }
        # a socket is no scored node: the plan's boards say which there are
        sockets = sorted(
            (self.names[c], n)
            for c, ns in boards.items()
            if c in self.names
            for n in ns
            if n.startswith("S-")
        )
        self.atlas = SocketMap(
            self.program.keys,
            sockets,
            sorted(self.cards),
            leaf.skilltree,
            connect_exact._Levels(leaf.skilltree, self.cards),
        )
        self.socket = {(self.back[name], s): i for i, (name, s) in enumerate(self.atlas.sockets)}
        classes: Any = (
            connect_exact._classes(self.cards) if like is None else (like.kind, like.by_kind, like.kinds)
        )
        self.kind: Any = classes[0]
        self.by_kind: Any = classes[1]
        self.kinds: Any = classes[2]
        self.memo = score_batch.TrialMemo()
        # `screen`'s boards: {(holomem, nodes held, their multipliers): (board, digest)}
        self._screened: dict = {}
        # ...and the last screen's: (each program node's multiplier, each board's nodes, the boards,
        # their digests); a board is looked for again only where one of the first two differs
        self._under: tuple | None = None
        self._boardless = None  # the team's breakdown with no board (`_power_on`)
        self.card_at = {i: card for card, i in self.atlas.cards.items()}
        # the sockets whose cards no search moves (`hold`), those cards, and each card's class
        self.held: dict = {}
        self.kept: frozenset = frozenset()
        self.unlisted: dict = {}

    def hold(self) -> None:
        """Keep each card the leaf pins (`board_plan.PinnedConnectCards`) in its socket: the
        socket is dealt by no search and the card is in no class's pool, so no move takes it or
        puts another card there."""
        from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415

        pins = pinned_sockets(self.cards)
        self.held = {
            (c, s): card
            for c, sockets in pins.items()
            for s, card in sockets.items()
            if (c, s) in self.socket
        }
        self.kept = frozenset(card for sockets in pins.values() for card in sockets.values())
        self.by_kind = {k: [c for c in pool if c not in self.kept] for k, pool in self.by_kind.items()}
        self.unlisted = {
            self.atlas.cards[card]: self.kinds.index(self.kind[card])
            for card in sorted(self.kept)
            if card in self.atlas.cards
        }

    def pinned(self, whole: Mapping, deal: Mapping) -> dict:
        """`deal` with the held cards (`hold`) in their sockets where the plan `whole` opens
        them, and nowhere else."""
        if not self.held:
            return dict(deal)
        out = {k: card for k, card in deal.items() if k not in self.held and card not in self.kept}
        for (c, s), card in self.held.items():
            if c in whole and (s == to.ROOT or s in set(whole[c]["nodes"])):
                out[c, s] = card
        return out

    def leaf_deal(self, whole: Mapping) -> dict:
        """`{(chr, socket): card}`: the Connect deal the leaf makes on the plan `whole`."""
        import materials_plan  # noqa: PLC0415

        from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

        state = {c: {"nodes": list(v["nodes"]), "slots": {}} for c, v in whole.items() if c in self.team_chrs}
        ctx = dataclasses.replace(
            self.leaf,
            board_state=state,
            bench_characters=materials_plan.bench_from_plan(dict(whole), self.team_chrs),
            socket_bench=True,
        )
        developed = develop_team(ctx, self.team, self.tree_for, self.budget_for, self.chart)
        return {(p.chr, p.socket): p.card for p in developed.sockets}

    def bought(self, whole: Mapping):
        bought = [0] * len(self.program.keys)
        for c, entry in whole.items():
            for n in entry["nodes"]:
                i = self.index.get((c, n))
                if i is not None:
                    bought[i] = 1
        return bought

    def occupants(self, deal: Mapping) -> list[int]:
        """The card (its index, or -1) of each socket under `deal`."""
        cards = [-1] * len(self.atlas.sockets)
        for key, card in deal.items():
            cards[self.socket[key]] = self.atlas.cards[card]
        return cards

    def handle(self, whole: Mapping, deal: Mapping, *, uncapped: bool = False):
        """The handle on the plan `whole` (`{chr: {nodes}}`) with the cards `deal`
        (`{(chr, socket): card}`); None when the program declines every state. `uncapped`: with a
        song bonus no cap stops."""
        cap = self.program._cap
        try:
            if uncapped:
                self.program._cap = 10.0
            return self.program.trial(self.atlas.layout, self.occupants(deal), self.bought(whole))
        finally:
            self.program._cap = cap

    def multipliers(self, deal: Mapping):
        """Each template node's Connect multiplier under `deal`."""
        return self.atlas.place({(self.names[c], s): card for (c, s), card in deal.items()})

    def amount(self, key: tuple[str, str], kind: str) -> float:
        """What the node `key` gives of one effect family, without its card."""
        return sum(e.value for e in self.program._node_effects[self.index[key]] if e.kind == kind)

    def screen(
        self, whole: Mapping, deal: Mapping, shorten: Sequence[Mapping], mult=None
    ) -> list[float] | None:
        """The team's ESTIMATED score on the plan with each of `shorten`'s `{holomem: cooldown
        shortening}` (`screen_song_cooldown_variants`: one set-up for all of them, for ordering
        them); None with no screen kernel. `mult`: the nodes' Connect multipliers in place of
        `deal`'s."""
        from hbuilder.domain import song  # noqa: PLC0415
        from hbuilder.domain.board import BoardModel  # noqa: PLC0415

        if song._cooldown_screen_kernel() is None:
            return None
        boards, digests = self.boards_under(whole, self.multipliers(deal) if mult is None else mult)
        model = BoardModel(characters=boards, name_by_chr=self.template.name_by_chr, _digests=digests)
        cfg = dataclasses.replace(self.cfg, board=model)
        members, leader = tuple(self.team.members), self.team.leader
        power = self._power_on(cfg) if cfg.song_absolute_deck_power else None
        return song.screen_song_cooldown_variants(
            members, leader, self.chart, cfg, shorten, deck_power=power, auto=cfg.song_auto
        )

    def _power_on(self, cfg):
        """`overall_power_for` the team on `cfg`'s board. What no board moves is scored once and the
        board's stats put on it (`parallel_refine._mounted_power`), where the team's skills let it."""
        from hbuilder.domain.scoring import score_with_breakdown  # noqa: PLC0415
        from hbuilder.domain.song import overall_power_for  # noqa: PLC0415
        from hbuilder.solver.parallel_refine import _board_off, _mounted_power  # noqa: PLC0415

        mounted, power = _mounted_power(), None
        if mounted is not None:
            if self._boardless is None:
                self._boardless = score_with_breakdown(self.team, _board_off(self.cfg))
            power = mounted(self.team, cfg, self._boardless)
        return overall_power_for(tuple(self.team.members), self.team.leader, cfg) if power is None else power

    def boards_under(self, whole: Mapping, mult: Sequence[float]) -> tuple[dict, dict]:
        """`({holomem: board}, {holomem: its digest})` of the plan `whole` with the nodes'
        multipliers `mult`.

        A board is the same object, with the same digest, wherever its nodes and their
        multipliers are the same: the screens of one plan differ in a board or two (the rate
        cards of `joint_plan.couplings`), and the model takes a digest it is handed for its own
        board (`BoardModel._digests`), so only those boards are looked for and walked again."""
        import numpy as np  # noqa: PLC0415

        from hbuilder.domain.board import BoardDigest  # noqa: PLC0415

        template = self.template.characters
        now = np.array(mult, float)
        nodes = {}
        for name in template:
            entry = whole.get(self.back.get(name))
            nodes[name] = () if entry is None else tuple(entry["nodes"])
        if self._under is None:
            boards, digests, changed = {}, {}, set(template)
        else:
            were, before, boards, digests = self._under
            keys = self.program.keys
            changed = {keys[i][0] for i in np.flatnonzero(now != were)}
            changed.update(name for name, held in nodes.items() if held != before[name])
            boards, digests = dict(boards), dict(digests)
        if len(self._screened) > SCREEN_BOARDS:
            self._screened.clear()
        for name in template if len(changed) == len(template) else changed:
            board, chr_id, held = template[name], self.back.get(name), set(nodes[name])
            kept = tuple(n for n in board.nodes if n.node_id in held)
            given = tuple(mult[self.index[chr_id, n.node_id]] for n in kept)
            key = (name, tuple(n.node_id for n in kept), given)
            hit = self._screened.get(key)
            if hit is None:
                built = dataclasses.replace(
                    board,
                    nodes=tuple(
                        dataclasses.replace(n, connect_multiplier=m) for n, m in zip(kept, given, strict=True)
                    ),
                )
                hit = self._screened[key] = (built, BoardDigest(built))
            boards[name], digests[name] = hit
        self._under = (now, nodes, boards, digests)
        return boards, digests


def _reachable(values: Mapping) -> dict:
    """`{sum: nodes}`: one subset of the rate nodes `values` for each sum they can make."""
    reach: dict = {0: ()}
    for n in sorted(values):
        for s, subset in list(reach.items()):
            reach.setdefault(s + values[n], (*subset, n))
    return reach


def revalue(
    plan,
    exact: ExactBoards,
    whole: Mapping,
    deal: Mapping,
    spares: frozenset = frozenset(),
    every: bool = True,
):
    """`(static, act tables)`: the planner's inputs (`board_plan_fast._Static`) with every
    coefficient measured AROUND the plan `whole` and its cards: what each node adds (or, held,
    what the plan loses without it), the capped terms with their nodes' Connect multipliers, a
    team socket's worth, and each member board's rate levels at the cooldown count it has. None
    when the plan cannot be scored here. `spares`: off-team boards whose song bonuses are worth a
    little (`SPARE_BONUS`) past the cap too. `every` off: each member's table holds its own level
    alone, for a caller that reads the whole table from `Polish.levels`.

    A node is worth what it moves the score by in proportion to the score constant
    (`Trial.measure`): the exact total rounds every note up, and the step one small node lands on
    says little of its worth."""
    import board_plan_fast as fast  # noqa: PLC0415
    import board_plan_solver as bps  # noqa: PLC0415

    base = fast._static(plan)
    static = copy.copy(base)
    static.__dict__.pop("_packed", None)
    handle = exact.handle(whole, deal)
    if handle is None or handle.state is None:
        return None
    value = handle.state[0]
    mult = exact.multipliers(deal)
    held = {c: set(entry["nodes"]) for c, entry in whole.items()}
    keep_bonus = bps.TIE_BREAK + plan.reset_penalty
    target = {
        (c, n): bps.TARGET_BONUS
        for c, nodes in plan.targets.items()
        for n, mode in nodes.items()
        if mode == "buy" or n in set(plan.owned.get(c) or ())
    }
    member = set(plan.act_chars)

    # the capped terms: what each node gives with its card, and the slope measured by taking
    # every supplier off
    caps: list = []
    cap_of: dict = {}
    terms = [(t, bps.GROUPING_ALL_CAP, False) for t in plan.grouping_terms.values()]
    # a measure that prices the song bonus by the terms themselves (`pool_climb.PoolExact`)
    # is linear in each: its slope is the term's own
    priced = exact.priced
    terms += [(t, bps.SONG_YELLOW_CAP, priced) for t in plan.yellow_list]
    for term, cap, stated in terms:
        amounts = {}
        for (c, n), a in term["amounts"].items():
            if c in base.boards and n in base.boards[c]["coef"]:
                i = exact.index.get((c, n))
                amounts[(c, n)] = float(a) * (mult[i] if i is not None else 1.0)
        if not amounts:
            continue
        held_now = [k for k in amounts if k[1] in held.get(k[0], ()) and k in exact.index]
        total = sum(amounts[k] for k in held_now)
        slope = float(term["slope"])
        if held_now and total > 0 and not stated:
            off = handle.measure(nodes=[(exact.index[k], 0) for k in held_now])
            if off is not None:
                slope = max(0.0, (value - off) / min(cap, total))
        for k, a in amounts.items():
            cap_of.setdefault(k, []).append((len(caps), a))
        caps.append((slope, float(cap)))
    static.caps, static.cap_of = caps, cap_of

    where = {card: key for key, card in deal.items()}

    def opened(k: int) -> float:
        """What the best card adds in the empty socket `k`: one of each class that no socket
        holds, else one of the bench's."""
        best = 0.0
        for kind in exact.kinds:
            pool = exact.by_kind[kind]
            card = next((c for c in pool if c not in where), None) or next(
                (c for c in pool if where[c][0] not in exact.team_chrs), None
            )
            if card is None:
                continue
            moves = [(k, exact.atlas.cards[card])]
            if card in where:
                moves.append((exact.socket[where[card]], -1))
            got = handle.measure(sockets=moves)
            if got is not None:
                best = max(best, got - value)
        return best

    memo: dict = {}
    static.boards = {}
    tables: dict = {}
    for cid, s in base.boards.items():
        coef = {}
        mine = held.get(cid, set())
        acts = {*s["cds"], *s["probs"]} if cid in member else set()
        for n in s["nodes"]:
            if n == base.root:
                continue
            worth = 0.0
            i = exact.index.get((cid, n))
            if n.startswith("S-"):
                socket = exact.socket.get((cid, n))
                if socket is None or cid not in exact.team_chrs:
                    pass
                elif (cid, n) in deal:
                    got = handle.measure(sockets=[(socket, -1)])
                    worth = 0.0 if got is None else value - got
                elif n not in mine:
                    worth = opened(socket)
            elif i is not None and (cid, n) not in cap_of and n not in acts:
                has = n in mine
                # a green is worth the same on every board under the same multiplier
                key = (exact.program._node_effects[i], "" if n[0] == "G" else cid, has, mult[i], n)
                if key not in memo:
                    got = handle.measure(nodes=[(i, 0 if has else 1)])
                    memo[key] = 0.0 if got is None else ((value - got) if has else (got - value))
                worth = memo[key]
            if cid in spares and n[0] == "Y" and (cid, n) in cap_of:
                worth += SPARE_BONUS
            coef[n] = worth + target.get((cid, n), 0.0) + (keep_bonus if n in s["owned"] else -bps.TIE_BREAK)
        capn = {n: cap_of[cid, n] for n in s["nodes"] if (cid, n) in cap_of}
        static.boards[cid] = {
            **s,
            "coef": coef,
            "capn": capn,
            "worthy": {n for n, v in coef.items() if v > 1e-9} | set(capn) | set(s["cds"]) | set(s["probs"]),
        }
        if cid in member:
            probs = s["probs"]
            rates = {n for n in probs if n in mine}
            now = sum(probs[n] for n in rates)
            count = sum(1 for n in s["cds"] if n in mine)
            table = {(count, now): value}
            for p, subset in _reachable(probs).items() if every else ():
                if p == now:
                    continue
                changed = sorted(rates ^ set(subset))
                got = handle.measure(nodes=[(exact.index[cid, n], int(n in subset)) for n in changed])
                if got is not None:
                    table[count, p] = got
            tables[cid] = table
    handle.close()
    return static, tables


def _on(plan, static):
    """`plan` with other measured inputs (the planner's functions read them off the plan)."""
    other = copy.copy(plan)
    other._fast_static = static
    return other


class Polish:
    """One plan as the exact score sees it (`value`, `rank`, `levels`, `measured`), and the fast
    planner's constructions on the inputs measured around it (`_solve`)."""

    # a song of more credited singers than this has no bench socket of theirs searched
    SINGERS = 8

    # the plan there is: its boards, its cards and its exact value
    whole: dict
    deal: Mapping
    best: float
    # the planner's inputs measured around it (`revalue`)
    inputs: tuple
    seed: int = 1

    def __init__(self, plan, exact: ExactBoards, account: Mapping, singers=(), flow: bool = True) -> None:
        self.plan, self.exact, self.account = plan, exact, account
        # False: the Connect deal of a large problem stays the walk's (`connect_exact.refine`)
        self.flow = flow
        self.clock: dict = {"value": 0.0, "solve": 0.0, "deal": 0.0, "screen": 0.0}
        # the sockets whose cards are searched: the team's, and the song's few singers' (a card
        # there moves the song bonus)
        self.singers = sorted(singers) if len(singers) <= self.SINGERS else []
        self.searched = exact.team_chrs | set(self.singers)
        self.spares = frozenset(self.singers) - exact.team_chrs
        # the nodes the request asks for: bought, or the account's kept; a plan that holds one is
        # never left for a plan without it
        self.asked = {
            (c, n)
            for c, nodes in plan.targets.items()
            for n, mode in nodes.items()
            if mode == "buy" or n in set(plan.owned.get(c) or ())
        }

    def value(
        self,
        whole: Mapping,
        deal: Mapping,
        *,
        restore: bool = False,
        uncapped: bool = False,
        wide: bool = False,
    ) -> tuple[float, dict] | None:
        """`(exact value, cards)` of the plan `whole`, its cards searched from `deal` (those whose
        socket the plan still opens) by the exact score, on the sockets of `searched` or, `wide`, on
        every one. `restore`: at the same score the account's own cards go back to their sockets.
        `uncapped`: the value and the deal of a song bonus no cap stops."""
        import connect_exact as ce  # noqa: PLC0415

        t0 = time.perf_counter()
        ex = self.exact
        opened = {c: {n for n in v["nodes"] if n.startswith("S-")} for c, v in whole.items()}
        start = ex.pinned(whole, {k: card for k, card in deal.items() if k[1] in opened.get(k[0], ())})
        handle = ex.handle(whole, start, uncapped=uncapped)
        if handle is None:
            return None
        with handle:
            if handle.state is None:
                return None
            handle.trust(memo=ex.memo)
            live = sorted(k for k in ex.socket if k[1] in opened.get(k[0], ()) and k not in ex.held)
            back: list = []
            if restore:
                for k in live:
                    mine = ((self.account.get(k[0]) or {}).get("slots") or {}).get(k[1])
                    back.append((ex.socket[k], ex.atlas.cards.get(mine, -1) if mine is not None else -1))
            found = handle.deal(
                [ex.socket[k] for k in live if wide or k[0] in self.searched],
                [wide or ex.back[name] in self.searched for name, _s in ex.atlas.sockets],
                [[ex.atlas.cards[card] for card in ex.by_kind[k]] for k in ex.kinds],
                ce.PASSES,
                back,
                ex.unlisted or None,
            )
            if restore and found is not None:
                ce.refine(
                    handle,
                    found,
                    back,
                    {i: ex.cards[c] for c, i in ex.atlas.cards.items() if c not in ex.kept},
                    ex.program,
                    ex.atlas,
                    ex.bought(whole),
                    flow=self.flow,
                )
        self.clock["deal"] += time.perf_counter() - t0
        if found is None:
            return None
        final, result = found
        return result.value, {k: ex.card_at[final[i]] for k, i in ex.socket.items() if final[i] >= 0}

    def rank(self, value: float, whole: Mapping, deal: Mapping | None = None) -> tuple:
        """Charge every reset the configured minimum, including those in the starting plan."""
        from board_plan_solver import change_cost  # noqa: PLC0415

        cost = change_cost(
            whole,
            self.plan.owned,
            getattr(self.plan, "prices", {}),
            getattr(self, "account", {}),
            self.deal if deal is None else deal,
        )
        return (value - self.plan.reset_penalty * cost[0], *(-n for n in cost))

    def _solve(self, static, tables, warm=None, tries: int = 0, without=None) -> list:
        """The fast planner's constructions on those inputs (`without`: a node a board may not
        hold, `static` says so too): `[(objective, boards)]`."""
        import board_plan_fast as fast  # noqa: PLC0415

        t0 = time.perf_counter()
        base = fast._packed(self.plan)
        packed = None
        if base:
            packed = getattr(static, "_packed", None) if without is None else None
            if packed is None:
                packed = base.revalued(static, without)
                if without is None:
                    static._packed = packed
        found = fast.improved(_on(self.plan, static), tables, warm, tries, self.seed, packed)
        self.clock["solve"] += time.perf_counter() - t0
        return [(value, boards) for value, _kind, boards in found]

    def levels(self, cid: str) -> dict:
        """`{(cooldown count, rate): value}` of the member board `cid`, every level it can have, the
        rest of the plan as it is."""
        static = self.inputs[0].boards[cid]
        held = set(self.whole[cid]["nodes"])
        cds, probs, ex = sorted(static["cds"]), static["probs"], self.exact
        mine = [n for n in cds if n in held]
        order = [*mine, *(n for n in cds if n not in mine)]
        now = {n for n in (*cds, *probs) if n in held}
        table = {}
        handle = ex.handle(self.whole, self.deal)
        if handle is None:
            return {}
        with handle:
            if handle.state is None:
                return {}
            for k in range(len(cds) + 1):
                for p, subset in _reachable(probs).items():
                    changed = sorted(now ^ {*order[:k], *subset})
                    got = handle.measure(nodes=[(ex.index[cid, n], int(n not in now)) for n in changed])
                    if got is not None:
                        table[k, p] = got
        return table

    def check_stop(self) -> None:
        """Raises once the search that asked for the plan is cancelled."""
        if self.plan.should_stop is not None and self.plan.should_stop():
            import board_plan_solver as bps  # noqa: PLC0415

            raise bps.PlanStopped("the search was cancelled")

    def measured(self, whole: Mapping, deal: Mapping, rates: bool = True):
        """`revalue`, timed."""
        t0 = time.perf_counter()
        got = revalue(self.plan, self.exact, whole, deal, self.spares, rates)
        self.clock["value"] += time.perf_counter() - t0
        return got


def _keeps_pins(connect_cards, whole: Mapping, deal: Mapping) -> bool:
    """Whether `deal` keeps each card the leaf pins (`board_plan.PinnedConnectCards`) in its socket
    where the plan `whole` holds that socket, and nowhere else."""
    from hbuilder.domain.board_plan import ROOT_NODE, pinned_sockets  # noqa: PLC0415

    pins = pinned_sockets(connect_cards)
    if not pins:
        return True
    held = {
        (c, s): card
        for c, sockets in pins.items()
        for s, card in sockets.items()
        if c in whole and (s == ROOT_NODE or s in set(whole[c].get("nodes") or ()))
    }
    kept = {card for sockets in pins.values() for card in sockets.values()}
    return all(deal.get(k) == card for k, card in held.items()) and all(
        card not in kept or held.get(k) == card for k, card in deal.items()
    )
