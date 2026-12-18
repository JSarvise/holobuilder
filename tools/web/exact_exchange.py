"""A team's board plan improved by the exact score the row is served at.

The fast planner (`board_plan_fast`) buys on an additive stand-in: what each node adds alone, on
the cards the account has in its Connect sockets. Two plans it ranks one way the exact score may
rank the other: a song bonus the plan's own cards already bring to its cap is worth nothing, a
node under a Connect card is worth more than its twin on another board, and the cooldown counts
pay together. `Polish` starts from a plan and goes on from the plan AS IT IS SERVED:

* every node is valued again by the exact score around the plan and its cards (`revalue`), and
  the boards are bought again on those values by the fast planner's compiled core, which then
  clears a part of them and buys it again, many times (`planfast`, `tries`);
* a song bonus bought on a board of the team or of a singer comes off with what hangs from it, the
  board's points go to what else pays there, and the cards are dealt again: another card may cover
  the cap without it (`bans`);
* where a singer of the song is in the team, its board is also filled the other ways: with a closed
  socket and the nodes its card multiplies, with another Act level (`starts`); once nothing else is
  found, with another card in a socket and the nodes THAT card multiplies (`recarded`);
* every joint vector of cooldown counts is screened on the plan as it stands, and the boards are
  bought again around the best of them (`joint`); once nothing else is found, the best plan on
  other counts is valued again around itself and bought again from there (`beyond`);
* the boards are bought again with a dearer reset, for the same score with more of the account's
  nodes left in place (`spare`). Higher scores that lost on reset cost get their own attempts
  to return nodes before the final comparison (`cheaper`);
* the cards of the plans that came close are searched too (`dealt`), one more song bonus lets a
  strong card go elsewhere (`extras`), and the deal is searched again from other deals (`redealt`).

Each candidate is scored exactly, its cards searched by that same score (`score_batch.Trial`), and
stands only when it is better: a higher score net of what the resets must earn, or the same one
with fewer nodes of the account taken off.
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import time
from collections.abc import Mapping, Sequence

import tree_optimise as to

# What a song bonus past its cap is worth on a singer's board off the team while the plan is
# searched: its points are idle there, and with the cap covered by more nodes weaker cards do. More
# than a node of the account that adds nothing, far less than the smallest node of the song.
SPARE_BONUS = 30.0


class ExactBoards:
    """The exact score of a team on one chart as a function of every board's nodes and Connect
    cards: a board program over ALL the nodes a plan may hold (team and bench) and a trial handle
    on any of its states."""

    def __init__(self, leaf, team, chart, tree_for, budget_for, boards: Mapping) -> None:
        import connect_exact  # noqa: PLC0415
        import materials_plan  # noqa: PLC0415
        import score_batch  # noqa: PLC0415
        from board_score_input import BoardProgram, SocketMap  # noqa: PLC0415

        from hbuilder.solver.parallel_refine import develop_team  # noqa: PLC0415

        self.leaf, self.team, self.chart, self.cfg = leaf, team, chart, leaf.cfg
        self.tree_for, self.budget_for = tree_for, budget_for
        self.team_chrs = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
        self.names = leaf.name_by_chr or {}
        self.cards = leaf.connect_cards or {}
        state = {c: {"nodes": sorted(n), "slots": {}} for c, n in boards.items() if c in self.team_chrs}
        bench = materials_plan.bench_from_plan(
            {c: {"nodes": sorted(n)} for c, n in boards.items() if c not in self.team_chrs}, self.team_chrs
        )
        ctx = dataclasses.replace(leaf, board_state=state, bench_characters=bench, socket_bench=False)
        template = develop_team(ctx, team, tree_for, budget_for, chart).board
        assert template is not None
        self.template = template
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
        self.kind, self.by_kind, self.kinds = connect_exact._classes(self.cards)
        self.memo = score_batch.TrialMemo()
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

    def handle(self, whole: Mapping, deal: Mapping, *, uncapped: bool = False):
        """The handle on the plan `whole` (`{chr: {nodes}}`) with the cards `deal`
        (`{(chr, socket): card}`); None when the program declines every state. `uncapped`: with a
        song bonus no cap stops."""
        bought = self.bought(whole)
        occupants = [-1] * len(self.atlas.sockets)
        for key, card in deal.items():
            occupants[self.socket[key]] = self.atlas.cards[card]
        cap = self.program._cap
        try:
            if uncapped:
                self.program._cap = 10.0
            return self.program.trial(self.atlas.layout, occupants, bought)
        finally:
            self.program._cap = cap

    def multipliers(self, deal: Mapping):
        """Each template node's Connect multiplier under `deal`."""
        return self.atlas.place({(self.names[c], s): card for (c, s), card in deal.items()})

    def amount(self, key: tuple[str, str], kind: str) -> float:
        """What the node `key` gives of one effect family, without its card."""
        return sum(e.value for e in self.program._node_effects[self.index[key]] if e.kind == kind)

    def screen(self, whole: Mapping, deal: Mapping, shorten: Sequence[Mapping]) -> list[float] | None:
        """The team's ESTIMATED score on the plan with each of `shorten`'s `{holomem: cooldown
        shortening}` (`screen_song_cooldown_variants`: one set-up for all of them, for ordering
        them); None with no screen kernel."""
        from hbuilder.domain import song  # noqa: PLC0415
        from hbuilder.domain.board import BoardModel  # noqa: PLC0415

        if song._cooldown_screen_kernel() is None:
            return None
        mult = self.multipliers(deal)
        boards = {}
        for name, board in self.template.characters.items():
            chr_id = self.back.get(name)
            held = set(whole[chr_id]["nodes"]) if chr_id in whole else set()
            boards[name] = dataclasses.replace(
                board,
                nodes=tuple(
                    dataclasses.replace(n, connect_multiplier=mult[self.index[chr_id, n.node_id]])
                    for n in board.nodes
                    if n.node_id in held
                ),
            )
        model = BoardModel(characters=boards, name_by_chr=self.template.name_by_chr)
        cfg = dataclasses.replace(self.cfg, board=model)
        members, leader = tuple(self.team.members), self.team.leader
        power = song.overall_power_for(members, leader, cfg) if cfg.song_absolute_deck_power else None
        return song.screen_song_cooldown_variants(
            members, leader, self.chart, cfg, shorten, deck_power=power, auto=cfg.song_auto
        )


def _reachable(values: Mapping) -> dict:
    """`{sum: nodes}`: one subset of the rate nodes `values` for each sum they can make."""
    reach: dict = {0: ()}
    for n in sorted(values):
        for s, subset in list(reach.items()):
            reach.setdefault(s + values[n], (*subset, n))
    return reach


def revalue(plan, exact: ExactBoards, whole: Mapping, deal: Mapping, spares: frozenset = frozenset()):
    """`(static, act tables)`: the planner's inputs (`board_plan_fast._Static`) with every
    coefficient measured AROUND the plan `whole` and its cards: what each node adds (or, held,
    what the plan loses without it), the capped terms with their nodes' Connect multipliers, a
    team socket's worth, and each member board's rate levels at the cooldown count it has. None
    when the plan cannot be scored here. `spares`: off-team boards whose song bonuses are worth a
    little (`SPARE_BONUS`) past the cap too.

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
    terms = [(t, bps.GROUPING_ALL_CAP) for t in plan.grouping_terms.values()]
    terms += [(t, bps.SONG_YELLOW_CAP) for t in plan.yellow_list]
    for term, cap in terms:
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
        if held_now and total > 0:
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
            for p, subset in _reachable(probs).items():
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
    """One plan improved by the exact score: its nodes and its Connect cards move together."""

    # the steps kept at most; a plan is done when no move finds a better one
    ROUNDS = 10
    # how many times a solve buys the best plan again in part (`board_plan_fast._Model.search`)
    TRIES = 30
    # how far below the best plan, as a fraction of it, a candidate may be on the cards as they
    # are for its cards to be searched: one that leaves the cards alone, one that counts on them
    SAME, NEAR, FAR = 0.0, 0.0015, 0.03
    # the joint cooldown vectors bought around: the estimates within this fraction of the
    # plan's own, the best so many
    JOINT, VECTORS = 0.008, 16
    # the first of those vectors, bought with `TRIES` too (other counts want other nodes), and the
    # plans on other counts that are valued again around themselves (`beyond`)
    TRIED, BEYOND = 2, 1
    # the candidates of one step that are scored exactly, and those of a step that leaves the cards
    # as they are: every note rounds up, so plans of nearly one value may score hundreds apart, and
    # each costs about a millisecond
    SCORED, TOLD = 4, 24
    # the points a song bonus may cost to be bought past the cap (`extras`), and what makes a solve
    # take it: more than any node is worth, less than a target of the request
    EXTRA, WANTED = 6, 1.0e6
    # the plans kept of each way to fill a singer's board, and the steps each is improved by (`starts`)
    STARTS, LEAD = 1, 1
    # the other cards tried on a singer's board in the team, those whose nodes add the most to the song
    # bonus first, and the plans kept of what is bought for each (`recarded`)
    CARDS, BOUGHT = 3, 2
    # a song of more credited singers than this has no bench socket of theirs searched
    SINGERS = 8
    # what a reset costs more, as fractions of the plan's value, where the same score is looked
    # for with fewer of them
    SPARE = (6e-5, 2e-5, 4e-6)

    # the plan there is: its boards, its cards and its exact value
    whole: dict
    deal: Mapping
    best: float
    # the planner's inputs measured around it (`revalue`)
    inputs: tuple
    seed: int = 1
    # the best plans on other cooldown counts (`joint`)
    others: list
    # the plans already scored, and those that were on the cards as they are (`dealt`)
    seen: set
    waiting: list
    # Share these candidates with the other starts, even when a cheaper
    # start wins and the rest of that search is thrown away.
    deferred: dict[int, tuple] | None = None

    def __init__(self, plan, exact: ExactBoards, account: Mapping, singers=(), flow: bool = True) -> None:
        self.plan, self.exact, self.account = plan, exact, account
        # False: the Connect deal of a large problem stays the walk's (`connect_exact.refine`)
        self.flow = flow
        self.log: list = []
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

    # ------------------------------------------------------------ a plan's exact value
    def value(
        self,
        whole: Mapping,
        deal: Mapping,
        *,
        restore: bool = False,
        floor: float | None = None,
        above: float | None = None,
        uncapped: bool = False,
        wide: bool = False,
    ) -> tuple[float, dict] | None:
        """`(exact value, cards)` of the plan `whole`, its cards searched from `deal` (those whose
        socket the plan still opens) by the exact score, on the sockets of `searched` or, `wide`, on
        every one. `floor`: not above it on the cards as they are, or above `above`, they are not
        searched. `restore`: at the same score the account's own cards go back to their sockets.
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
            total = handle.state[0]
            if floor is not None and (total <= floor or (above is not None and total > above)):
                self.clock["deal"] += time.perf_counter() - t0
                return total, start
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

    def resets(self, whole: Mapping) -> int:
        owned, root = self.plan.owned, to.ROOT
        return sum(
            1 for c, v in whole.items() for n in set(owned.get(c) or ()) - set(v["nodes"]) if n != root
        )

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

    def remember(self, rank: tuple, score: float, whole: dict, deal: Mapping) -> None:
        """Retain the best feasible purchase at each reset count for a cheaper retry."""
        if self.deferred is None:
            return
        count = -rank[1]
        previous = self.deferred.get(count)
        if previous is None or rank > previous[0]:
            self.deferred[count] = (rank, score, whole, deal)

    def keeps(self, whole: Mapping) -> bool:
        """Whether `whole` holds every node asked for that the plan there is holds."""
        return all(
            n in whole[c]["nodes"] for c, n in self.asked if c in whole and n in self.whole[c]["nodes"]
        )

    def missing(self, whole: Mapping) -> set:
        """The nodes asked for that `whole` does not hold and a plan may: on a board it plans, not
        out of its reach."""
        import board_plan_fast as fast  # noqa: PLC0415

        boards = fast._static(self.plan).boards
        return {
            (c, n)
            for c, n in self.asked
            if c in boards
            and n in boards[c]["nodes"]
            and n not in boards[c]["fix0"]
            and n not in whole[c]["nodes"]
        }

    def completed(self) -> bool:
        """The first plan with every node asked for: itself, or the boards bought again in part until
        they fit (`TRIES`; a node asked for is worth more there than anything else). False when they
        do not: that is for the planner that solves the whole purchase at once."""
        import board_plan_fast as fast  # noqa: PLC0415

        if not self.missing(self.whole):
            return True
        measured = self.measured(self.whole, self.deal)
        if measured is None:
            return False
        static, tables = measured
        for warm in (self.whole, None):
            for _value, boards in self._solve(static, tables, warm, self.TRIES):
                whole = {
                    c: {"nodes": boards[c]["nodes"] if c in boards else v["nodes"]}
                    for c, v in self.whole.items()
                }
                if self.missing(whole) or fast.violations(_on(self.plan, static), tables, boards):
                    continue
                got = self.value(whole, self.deal)
                if got is not None:
                    self.whole, (self.best, self.deal) = whole, got
                    return True
        return False

    # ------------------------------------------------------------ one step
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

    def _step(
        self,
        tag: str,
        options: Sequence[tuple],
        static,
        tables,
        reach: float,
        wide: bool = False,
        scored: int = SCORED,
        fewer_than: int | None = None,
    ) -> bool:
        """The plans `(estimate, name, boards[, tables])` scored, the best `scored` estimates first;
        the best of them stands when it is better than the plan there is. `wide`: their cards are
        searched on every socket, from the plan's and from the leaf's own deal.
        With `fewer_than` the caller is exploring a separate branch and wants
        the best cheaper successor even if it is only an intermediate step."""
        import board_plan_fast as fast  # noqa: PLC0415

        best, here = None, self.rank(self.best, self.whole) if fewer_than is None else ()
        for estimate, name, boards, *own in sorted(options, key=lambda o: (-o[0], str(o[1]))):
            if not scored:
                break
            whole = {
                c: {"nodes": boards[c]["nodes"] if c in boards else v["nodes"]} for c, v in self.whole.items()
            }
            key = tuple((c, tuple(whole[c]["nodes"])) for c in sorted(whole))
            if key in self.seen:
                continue
            if fewer_than is not None and self.resets(whole) >= fewer_than:
                continue
            self.seen.add(key)
            if not self.keeps(whole):
                continue
            scored -= 1
            dearer = self.plan.reset_penalty * max(0, self.resets(whole) - self.resets(self.whole))
            # better as the cards are, or too far below: scored as it stands
            got = self.value(
                whole,
                self.deal,
                floor=self.best + dearer - reach * self.best,
                above=self.best + dearer if reach <= self.NEAR else None,
                wide=wide,
            )
            if wide:
                again = self.value(whole, self.exact.leaf_deal(whole), wide=True)
                got = max((g for g in (got, again) if g is not None), key=lambda g: g[0], default=None)
            if got is None:
                continue
            rank = self.rank(got[0], whole, got[1])
            if rank > here or reach == self.SAME or (self.deferred is not None and got[0] > self.best):
                if fast.violations(_on(self.plan, static), own[0] if own else tables, boards):
                    continue
                self.remember(rank, got[0], whole, got[1])
            self.log.append((f"{tag} {name}", round(estimate), got[0], -rank[1], rank > here))
            if rank > here:
                best, here = (*got, whole), rank
            elif reach == self.SAME:
                self.waiting.append((rank, whole))
        if best is None:
            return False
        self.best, self.deal, self.whole = best
        return True

    def dealt(self) -> bool:
        """The best plans scored on the cards as they were, their cards searched too."""
        here = self.rank(self.best, self.whole)
        near = [w for w in self.waiting if w[0][0] > here[0] - self.NEAR * self.best]
        near.sort(key=lambda w: (-w[0][0], -w[0][1]))
        self.waiting = []
        best = None
        for _rank, whole in near[: self.SCORED]:
            got = self.value(whole, self.deal)
            if got is None:
                continue
            rank = self.rank(got[0], whole, got[1])
            self.remember(rank, got[0], whole, got[1])
            self.log.append(("dealt", 0, got[0], -rank[1], rank > here))
            if rank > here:
                best, here = (*got, whole), rank
        if best is None:
            return False
        self.best, self.deal, self.whole = best
        return True

    # ------------------------------------------------------------ the moves
    def again(self) -> bool:
        """The boards bought again on the values measured around the plan, from empty boards and from
        the plan itself."""
        static, tables = self.inputs
        found = [("new", *f) for f in self._solve(static, tables, None, self.TRIES)]
        found += [("from it", *f) for f in self._solve(static, tables, self.whole, self.TRIES)]
        options = [(value, f"{how} {k}", boards) for k, (how, value, boards) in enumerate(found)]
        return self._step("again", options, static, tables, self.SAME, scored=self.TOLD)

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

    def starts(self) -> bool:
        """Other plans to start from, where a singer of the song is in the team. On that board whole
        branches are alternatives: the song bonuses with the socket and the card that multiply them, the
        cooldown and rate branch, the reds. A node of one branch alone, valued around a plan that holds
        another, does not pay. So the board's nodes are valued with all of them held and the best cards
        in its sockets, every Act level it can have is valued, and the boards are bought again with each
        closed socket of it as a must; every such plan is then bought again on its own values, and the
        best of them is the plan to go on from."""
        import board_plan_fast as fast  # noqa: PLC0415

        mine = [cid for cid in self.singers if cid in self.exact.team_chrs]
        if not mine:
            return False
        self.inputs = self.measured(self.whole, self.deal)
        if self.inputs is None:
            return False
        static, tables = self.inputs
        found: dict = {}
        for cid in mine:
            if cid not in static.boards:
                continue
            self.check_stop()
            b = static.boards[cid]
            acts = {*b["cds"], *b["probs"]} - set(self.whole[cid]["nodes"])
            full = {**self.whole, cid: {"nodes": sorted(set(b["nodes"]) - b["fix0"] - acts | {to.ROOT})}}
            dealt = self.value(full, self.deal)
            rich = dealt and self.measured(full, dealt[1])
            if not rich:
                continue
            own = {**tables, cid: self.levels(cid)} if cid in tables else tables
            closed = sorted(
                s
                for s in b["nodes"]
                if s.startswith("S-") and s not in self.whole[cid]["nodes"] and s not in b["fix0"]
            )
            for must in [(), *((s,) for s in closed)]:
                other = copy.copy(static)
                other.__dict__.pop("_packed", None)
                coef = {
                    n: v + (self.WANTED if n in must else 0.0) for n, v in rich[0].boards[cid]["coef"].items()
                }
                other.boards = {**static.boards, cid: {**rich[0].boards[cid], "coef": coef}}
                # from empty boards, and from the plan (a wallet may pay for nothing else)
                for warm in (None, self.whole):
                    for _value, boards in self._solve(other, own, warm, self.TRIES)[: self.STARTS]:
                        whole = {
                            c: {"nodes": boards[c]["nodes"] if c in boards else v["nodes"]}
                            for c, v in self.whole.items()
                        }
                        key = tuple((c, tuple(whole[c]["nodes"])) for c in sorted(whole))
                        if key in self.seen or key in found or not self.keeps(whole):
                            continue
                        if not fast.violations(_on(self.plan, other), own, boards):
                            found[key] = (f"{cid} {' '.join(must)}", whole)
        best = self
        for name, whole in found.values():
            self.check_stop()
            got = self.value(whole, self.deal, wide=True)
            if got is None:
                continue
            trial = copy.copy(self)
            trial.seen, trial.waiting, trial.others = set(), [], []
            trial.whole, (trial.best, trial.deal) = whole, got
            if trial.deferred is not None:
                trial.remember(trial.rank(trial.best, whole), trial.best, whole, trial.deal)
            for k in range(self.LEAD):
                trial.seed = 1 + k
                trial.inputs = trial.measured(trial.whole, trial.deal)
                if trial.inputs is None or not trial.again():
                    break
            better = trial.rank(trial.best, trial.whole) > best.rank(best.best, best.whole)
            self.log.append((f"start {name}", round(got[0]), trial.best, self.resets(trial.whole), better))
            if better:
                best = trial
        self.whole, self.best, self.deal = best.whole, best.best, best.deal
        return best is not self

    def other_cards(self, cid: str) -> list[tuple[float, str, str]]:
        """`(what it adds to the song bonus, socket, card)`, most first: for each open socket of the
        board `cid` and each set of the board's song bonuses that a card multiplies from it, the
        strongest card that is in no socket of the searched boards. The set that the card there
        multiplies is left out: the search of the cards has seen those with the plan as it is. What a
        card adds counts every bonus of its set, held or not."""
        static, ex = self.inputs[0], self.exact
        now = ex.multipliers(self.deal)
        base = {}
        for n, terms in static.boards[cid]["capn"].items():
            i = ex.index.get((cid, n))
            if n[0] == "Y" and i is not None:
                base[n] = sum(amount for _term, amount in terms) / now[i]
        where = {card: key for key, card in self.deal.items()}

        def reached(socket: str, card: str) -> dict:
            alone = ex.multipliers({(cid, socket): card})
            return {n: alone[ex.index[cid, n]] - 1.0 for n in base if alone[ex.index[cid, n]] > 1.0}

        out = []
        for c, socket in sorted(ex.socket):
            if c != cid or socket not in self.whole[cid]["nodes"] or (c, socket) in ex.held:
                continue
            here = self.deal.get((cid, socket))
            seen = {frozenset(reached(socket, here)) if here is not None else frozenset(), frozenset()}
            for kind in ex.kinds:  # the strongest first
                card = next((k for k in ex.by_kind[kind] if k not in where), None) or next(
                    (k for k in ex.by_kind[kind] if where[k][0] not in self.searched), None
                )
                if card is None:
                    continue
                more = reached(socket, card)
                if frozenset(more) in seen:
                    continue
                seen.add(frozenset(more))
                out.append((sum(base[n] * more[n] for n in sorted(more)), socket, card))
        return sorted(out, key=lambda o: (-o[0], o[1], o[2]))

    def recarded(self) -> bool:
        """Another card in a socket of a singer's board in the team together with the nodes it
        multiplies. A plan and its cards hold each other in place: the boards are bought on what the
        nodes are worth under the cards there are, and the cards are searched on the nodes there are,
        so a card of another reach, whose nodes are not bought, and its nodes, which the card there
        does not multiply, each look worse alone. The nodes are valued with the other card in, the
        boards bought again on that, and the plan scored from the same cards."""
        import board_plan_fast as fast  # noqa: PLC0415
        import connect_exact as ce  # noqa: PLC0415

        best, here = None, self.rank(self.best, self.whole)
        for cid in self.singers:
            if cid not in self.exact.team_chrs or cid not in self.inputs[0].boards:
                continue
            for _more, socket, card in self.other_cards(cid)[: self.CARDS]:
                self.check_stop()
                deal = ce._with_card(self.deal, (cid, socket), card)
                measured = self.measured(self.whole, deal)
                if measured is None:
                    continue
                static, tables = measured
                for estimate, boards in self._solve(static, tables, self.whole, self.TRIES)[: self.BOUGHT]:
                    whole = {
                        c: {"nodes": boards[c]["nodes"] if c in boards else v["nodes"]}
                        for c, v in self.whole.items()
                    }
                    if not self.keeps(whole) or fast.violations(_on(self.plan, static), tables, boards):
                        continue
                    got = self.value(whole, deal)
                    if got is None:
                        continue
                    rank = self.rank(got[0], whole, got[1])
                    self.remember(rank, got[0], whole, got[1])
                    name = f"card {cid} {socket} {card}"
                    self.log.append((name, round(estimate), got[0], -rank[1], rank > here))
                    if rank > here:
                        best, here = (*got, whole), rank
        if best is None:
            return False
        self.best, self.deal, self.whole = best
        return True

    def check_stop(self) -> None:
        """Raises once the search that asked for the plan is cancelled."""
        if self.plan.should_stop is not None and self.plan.should_stop():
            import board_plan_solver as bps  # noqa: PLC0415

            raise bps.PlanStopped("the search was cancelled")

    def measured(self, whole: Mapping, deal: Mapping):
        """`revalue`, timed."""
        t0 = time.perf_counter()
        got = revalue(self.plan, self.exact, whole, deal, self.spares)
        self.clock["value"] += time.perf_counter() - t0
        return got

    def anew(self) -> bool:
        """`again` on another sequence of tries, once nothing else is found."""
        self.seed += self.ROUNDS
        return self.again()

    def beyond(self) -> bool:
        """The best plans `joint` found on other cooldown counts, bought on the values of this plan's
        counts: each valued again around itself, and the boards bought again from there."""
        for _estimate, vec, boards, _step in self.others:
            whole = {
                c: {"nodes": boards[c]["nodes"] if c in boards else v["nodes"]} for c, v in self.whole.items()
            }
            measured = self.measured(whole, self.deal)
            if measured is None:
                continue
            static, tables = measured
            solved = self._solve(static, tables, whole, self.TRIES)
            found = [(value, f"{vec} {k}", bought) for k, (value, bought) in enumerate(solved)]
            if self._step("beyond", found, static, tables, self.NEAR):
                return True
        return False

    def bans(self) -> bool:
        """A song bonus a team board bought comes off with what hangs from it, the points go to what
        else pays there, and the cards are dealt again."""
        import board_plan_fast as fast  # noqa: PLC0415

        static, tables = self.inputs
        model = fast._Model(_on(self.plan, static), tables)
        model.load(self.whole)
        options = []
        for cid in dict.fromkeys(self.plan.team_chars):
            b = model.boards.get(cid)
            if b is None:
                continue
            for n in sorted(b.capn):
                if n[0] != "Y" or n not in b.sel or n in b.fix1:
                    continue
                unit = model._arm(b, n)
                if not unit:
                    continue
                # the terms count as covered by the rest: their caps are what the rest gives
                gone: dict = {}
                for m in sorted(unit):
                    for i, a in b.capn.get(m, ()):
                        gone[i] = gone.get(i, 0.0) + a
                other = copy.copy(static)
                other.__dict__.pop("_packed", None)
                other.caps = [
                    (slope, min(cap, max(0.0, model.caps[i][2] - gone[i])) if i in gone else cap)
                    for i, (slope, cap) in enumerate(static.caps)
                ]
                mine = static.boards[cid]
                other.boards = {**static.boards, cid: {**mine, "fix0": mine["fix0"] | {n}}}
                warm = {
                    c: {"nodes": sorted(set(v["nodes"]) - unit) if c == cid else v["nodes"]}
                    for c, v in self.whole.items()
                }
                start = fast._Model(_on(self.plan, other), tables)
                start.load(self.whole)
                before = start.objective()
                for value, boards in self._solve(other, tables, warm, without=(cid, n))[:1]:
                    if value > before:
                        options.append((value - before, f"{cid} {n}", boards))
        return self._step("without", options, static, tables, self.FAR)

    def extras(self) -> bool:
        """One song bonus more than the cap needs on a team board, and the cards dealt again, the
        bench's sockets too: a strong card that covered the cap may pay more elsewhere."""
        import board_plan_fast as fast  # noqa: PLC0415

        static, tables = self.inputs
        model = fast._Model(_on(self.plan, static), tables)
        model.load(self.whole)
        options = []
        for cid in dict.fromkeys(self.plan.team_chars):
            b = model.boards.get(cid)
            if b is None:
                continue
            for n, path in sorted(model.paths(b).items()):
                if n[0] != "Y" or n not in b.capn or sum(b.pts[m] for m in path) > self.EXTRA:
                    continue
                other = copy.copy(static)
                other.__dict__.pop("_packed", None)
                mine = static.boards[cid]
                wanted = {**mine["coef"], n: mine["coef"][n] + self.WANTED}
                other.boards = {**static.boards, cid: {**mine, "coef": wanted}}
                for value, boards in self._solve(other, tables, self.whole)[:1]:
                    if n in boards[cid]["nodes"]:
                        options.append((value - self.WANTED, f"{cid} {n}", boards))
        return self._step("with", options, static, tables, self.FAR, wide=True)

    def charges(self, cid: str) -> list[float]:
        """What each cooldown count of the member board `cid` costs against the one it has: the points
        of the nodes it adds (the cheapest first, with their paths) or gives back, at the most that a
        point buys on the board now."""
        import board_plan_fast as fast  # noqa: PLC0415

        static, tables = self.inputs
        model = fast._Model(_on(self.plan, static), tables)
        model.load(self.whole)
        b = model.boards[cid]
        cds = static.boards[cid]["cds"]
        acts = {*cds, *static.boards[cid]["probs"]}
        paths = model.paths(b)
        rate = 0.0
        for n, path in sorted(paths.items()):
            points = sum(b.pts[m] for m in path)
            if n in acts or not points or acts & set(path):
                continue
            rate = max(rate, (model.value_of(b, path) or 0.0) / points)
        held = sorted(b.pts[n] for n in cds if n in b.sel)
        ways = sorted(sum(b.pts[m] for m in paths[n]) for n in cds if n not in b.sel and n in paths)
        ways += [b.budget] * (len(cds) - len(held) - len(ways))
        down = [-sum(held[k:]) for k in range(len(held))]
        return [rate * p for p in (*down, 0, *itertools.accumulate(ways))]

    def joint(self) -> bool:
        """Every joint vector of cooldown counts screened on the plan as it is served, and the
        boards bought again around those near the best."""
        static, tables = self.inputs
        self.others = []
        ex, chars = self.exact, sorted(tables)
        mult = ex.multipliers(self.deal)
        worth, now = {}, []
        for cid in chars:
            cds = sorted(static.boards[cid]["cds"])
            mine = [n for n in cds if n in self.whole[cid]["nodes"]]
            now.append(len(mine))
            given = [
                mult[ex.index[cid, n]] * ex.amount((cid, n), "cooldown_shorten")
                for n in (*mine, *(n for n in cds if n not in mine))
            ]
            worth[cid] = [sum(given[:k]) for k in range(len(cds) + 1)]
        vectors = list(itertools.product(*(range(len(worth[c])) for c in chars)))
        t0 = time.perf_counter()
        values = ex.screen(
            self.whole, self.deal, [{ex.names[c]: worth[c][k] for c, k in zip(chars, v)} for v in vectors]
        )
        self.clock["screen"] += time.perf_counter() - t0
        if not values:
            return False
        here = values[vectors.index(tuple(now))]
        charge = [self.charges(cid) for cid in chars]
        near = []
        for v, vec in zip(values, vectors):
            # net of what its points buy elsewhere: a vector of fewer nodes leaves points to spend
            net = v - sum(c[k] for c, k in zip(charge, vec))
            if vec != tuple(now) and net > here * (1.0 - self.JOINT):
                near.append((-net, vec, here - v))
        options = []
        for i, (_net, vec, loss) in enumerate(sorted(near)[: self.VECTORS]):
            step = {c: {(k, p): v for (_k, p), v in tables[c].items()} for c, k in zip(chars, vec)}
            tries = self.TRIES if i < self.TRIED else 0
            for value, boards in self._solve(static, step, self.whole, tries)[:1]:
                options.append((value - loss, vec, boards, step))
        self.others = sorted(options, key=lambda o: (-o[0], o[1]))[: self.BEYOND]
        return self._step("counts", options, static, tables, self.NEAR)

    def spare(self, *, fewer_than: int | None = None) -> bool:
        """The boards bought again with a dearer reset: the same score, or a higher one, with more
        of the account's nodes left in place."""
        static, tables = self.inputs
        options = []
        # with a minimum gain a reset the price is tried off too: the inputs' is a stand-in, and
        # whether the resets of a plan earn it is for the exact score to say
        prices = [(f"{share:g}", share * self.best) for share in self.SPARE]
        if self.plan.reset_penalty:
            prices.append(("free", -self.plan.reset_penalty))
        for name, extra in prices:
            other = copy.copy(static)
            other.__dict__.pop("_packed", None)
            other.boards = {
                c: {**s, "coef": {n: v + extra if n in s["owned"] else v for n, v in s["coef"].items()}}
                for c, s in static.boards.items()
            }
            for value, boards in self._solve(other, tables, self.whole, self.TRIES):
                # on the plan's own price again, to be compared with one another
                kept = sum(len(static.boards[c]["owned"] & set(v["nodes"])) for c, v in boards.items())
                options.append((value - extra * kept, name, boards))
        return self._step(
            "spare", options, static, tables, self.SAME, scored=self.TOLD, fewer_than=fewer_than
        )

    def cheaper(self) -> None:
        """Give a higher gross score that lost on reset price its own spare steps.

        The cheaper plan's estimates can miss a way to keep the dearer
        plan's score and return a node. Compare each improvement with
        the incumbent using the same reset price throughout.
        """
        if not self.deferred:
            return
        here = self.rank(self.best, self.whole)
        for count, (_, score, whole, deal) in sorted(self.deferred.items()):
            if count <= -here[1] or score <= self.best or not self.keeps(whole):
                continue
            trial = copy.copy(self)
            trial.deferred = None
            trial.seen, trial.waiting = set(), []
            trial.best, trial.whole, trial.deal = score, whole, deal
            trial.seed = 1
            winner = None
            best_rank = here
            while count:
                trial.check_stop()
                trial.inputs = trial.measured(trial.whole, trial.deal)
                if trial.inputs is None or not trial.spare(fewer_than=count):
                    break
                rank = trial.rank(trial.best, trial.whole)
                count = -rank[1]
                if rank > best_rank:
                    best_rank = rank
                    winner = trial.best, trial.whole, trial.deal
                elif count <= -here[1]:
                    break
            if winner is None:
                continue
            trial.best, trial.whole, trial.deal = winner
            trial.finish()
            rank = trial.rank(trial.best, trial.whole)
            if rank > here:
                self.best, self.whole, self.deal = trial.best, trial.whole, trial.deal
                here = rank

    def redealt(self, leaf: Mapping | None = None) -> bool:
        """The cards searched again from two other deals of the plan: the leaf's, which deals the
        bench's sockets too, and the best one with a song bonus no cap stops, from which the search
        takes the cards the cap makes idle."""
        t0 = time.perf_counter()
        seeds = [("leaf", self.exact.leaf_deal(self.whole) if leaf is None else leaf)]
        self.clock["deal"] += time.perf_counter() - t0
        if self.singers:
            over = self.value(self.whole, self.deal, uncapped=True)
            if over is not None:
                seeds.append(("uncapped", over[1]))
        moved = False
        for name, start in seeds:
            got = self.value(self.whole, start, wide=True)
            if got is not None:
                self.log.append((f"redealt {name}", 0, got[0], self.resets(self.whole), got[0] > self.best))
                if got[0] > self.best:
                    self.best, self.deal = got
                    moved = True
        return moved

    def trim(self) -> None:
        """The song bonuses `SPARE_BONUS` bought past the cap come off, the outermost first, while the
        exact score stays the same: nothing is bought that adds nothing."""
        import board_plan_fast as fast  # noqa: PLC0415

        handle = self.exact.handle(self.whole, self.deal)
        if handle is None or handle.state is None:
            return
        static = fast._static(self.plan)
        with handle:
            for cid in sorted(self.spares & set(static.boards)):
                b, held = static.boards[cid], set(self.whole[cid]["nodes"])
                # what stays: a card's socket and what the request asks for
                sockets = {s for c, s in self.deal if c == cid} | {n for c, n in self.asked if c == cid}
                while True:
                    outer = [
                        n
                        for n in sorted(held - b["owned"] - b["fix1"] - sockets)
                        if n[0] == "Y" and sum(m in held for m in b["adj"][n]) == 1
                    ]
                    gone = None
                    for n in outer:
                        i = self.exact.index.get((cid, n))
                        got = handle.state if i is None else handle.trial(nodes=[(i, 0)])
                        if got is not None and got[0] >= self.best:
                            if i is not None:
                                handle.keep()
                                self.best = got[0]
                            gone = n
                            break
                    if gone is None:
                        break
                    held.discard(gone)
                self.whole[cid] = {"nodes": sorted(held)}

    def run(self, whole: Mapping, deal: Mapping) -> tuple[float, dict, dict] | None:
        """`(value, plan, cards)` of the best plan found from `whole` and `deal`; None when the
        plan cannot be scored here or a node asked for does not fit in it."""
        import board_plan_fast as fast  # noqa: PLC0415

        self.whole = {c: {"nodes": sorted(v["nodes"])} for c, v in whole.items()}
        self.seen = {tuple((c, tuple(self.whole[c]["nodes"])) for c in sorted(self.whole))}
        got = self.value(self.whole, deal)
        if got is None:
            return None
        self.waiting, self.others = [], []
        self.best, self.deal = got
        self.log.append(("start", 0, self.best, self.resets(self.whole), True))
        self.check_stop()
        if not self.completed():
            return None
        if self.plan.reset_penalty:
            self.deferred = {}
            self.remember(self.rank(self.best, self.whole), self.best, self.whole, self.deal)
        self.starts()
        moves = (
            self.again,
            self.bans,
            self.joint,
            self.spare,
            self.dealt,
            self.extras,
            self.redealt,
            self.anew,
            self.beyond,
            self.recarded,
        )
        for k in range(self.ROUNDS):
            # another sequence each step: the tries that found nothing are not made again
            self.seed = 1 + k
            self.check_stop()
            measured = self.measured(self.whole, self.deal)
            if measured is None:
                break
            self.inputs = measured
            if not any(move() for move in moves):
                break
        self.finish()
        self.cheaper()
        # every step asks this of its candidates; a plan that breaks the request, or lacks a node asked
        # for, is never answered
        if fast.violations(self.plan, None, self.whole) or self.missing(self.whole):
            return None
        return self.best, self.whole, self.deal

    def finish(self) -> None:
        """Trim unneeded purchases and score the final socket assignments."""
        # the leaf deals otherwise on the plan with nothing past the cap
        self.trim()
        leaf = self.exact.leaf_deal(self.whole)
        self.redealt(leaf)
        # A joint move of a singer's card and its nodes can strand the wide
        # walk. Also try the leaf directly on those purchases, with the same
        # donor, cycle and return trials as the incumbent.
        starts = [self.deal]
        if self.exact.team_chrs.intersection(self.singers) and leaf != self.deal:
            starts.append(leaf)
        for start in starts:
            got = self.value(self.whole, start, restore=True)
            if got is not None and self.rank(got[0], self.whole, got[1]) > self.rank(self.best, self.whole):
                self.best, self.deal = got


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


class Improver:
    """`solve_team_board`'s `improve` for one team on one chart of `leaf`: the plan it is given goes
    through `Polish`. `board` is the plan it made, every board with its cards (`slots`), and `deal`
    those cards, for the plan's dealer to state (`connect_exact.dealer`); `board` None when the
    plan could not be scored here: the plan is then made without it.

    With cards the leaf pins (`board_plan.PinnedConnectCards`) the plan goes through `Polish` once,
    with the pinned sockets and cards held (`ExactBoards.hold`): the reduced problem."""

    def __init__(
        self, leaf, by_id, tree_for, budget_for, leader_id, member_ids, chart, account, flow: bool = True
    ) -> None:
        self.leaf, self.by_id, self.tree_for, self.budget_for = leaf, by_id, tree_for, budget_for
        self.ids = (leader_id, *member_ids)
        self.chart, self.account, self.flow = chart, account, flow
        self.board: dict | None = None
        self.deal: dict = {}

    def __call__(self, plan, board: Mapping) -> Mapping:
        import board_plan_fast as fast  # noqa: PLC0415

        from hbuilder.domain.board_plan import pinned_sockets  # noqa: PLC0415
        from hbuilder.domain.team import Team  # noqa: PLC0415

        by_id = self.by_id
        team = Team(leader=by_id[self.ids[0]], members=tuple(by_id[c] for c in self.ids[1:]))
        static = fast._static(plan)
        exact = ExactBoards(
            self.leaf,
            team,
            self.chart,
            self.tree_for,
            self.budget_for,
            {
                c: set(v["nodes"]) | set(static.boards[c]["nodes"] if c in static.boards else ())
                for c, v in board.items()
            },
        )
        leaf = exact.leaf_deal(board)
        if pinned_sockets(self.leaf.connect_cards):
            exact.hold()
        polish = Polish(plan, exact, self.account, self.chart.singers or (), self.flow)
        found = polish.run(board, leaf)
        plan.clock["polish"] = {**polish.clock, "steps": len(polish.log)}
        if found is None or not _keeps_pins(self.leaf.connect_cards, found[1], found[2]):
            return board
        _value, whole, deal = found
        self.deal = deal
        cards: dict = {}
        for (c, s), card in sorted(self.deal.items()):
            cards.setdefault(c, {})[s] = card
        self.board = {c: {"nodes": list(v["nodes"]), "slots": cards.get(c, {})} for c, v in whole.items()}
        return self.board
