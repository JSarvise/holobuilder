"""The Upgrades engine: which action improves the account the most, and where.

An action is a new 5-star card (at level 80, limit break 4, bloom 0) or one bloom step of an
owned card. Per difficulty:

1. The base engine, built as the server builds the account basis (kernels on, the default
   workers), runs one search per objective (top 50); every base row is re-scored on one
   yardstick (one song: the best of its boards, `Engine._best_boards`; In general: the search's
   order value, `_search_values`, and the common setup, `batch_common`, for the head).
2. The common Power-Up control: the base #1 re-scored with the account's bonuses plus one new
   5-star, nothing else changed.
3. Per action, a view of the base account (`Account.view`: the cards, Power-Up, Connect pool and
   plan reference recomputed for the action, without rebuilding the engine)
   and on it the screen
   (`Screen`): the base teams unchanged and the card swapped into them.
4. The account's teams and controls are confirmed within the materials (`boards: plan`), each card on an
   engine built with its own collection.

The screen scores exactly every distinct swap of a one-song objective. In General it orders the
swaps by the search's cheap order value, scaled by each base row's exact / cheap ratio, and
scores the best `k_general` exactly; the unchanged side is the common head and the base #1. On
a one-song objective the unchanged side is row 0 and the best `k_unchanged` rows by the estimate.

Two bases, the Optimizer's: `account` ("My cards", the account as it is, boards planned within
its levels and materials) and `maxed` ("My cards maxed": the Optimizer's upgraded cards at level and
bloom Max, boards planned at Max Holomem Board Pt with unlimited materials, `MAXED`). On `maxed`
a new card enters at that state too, and a bloom is no action: the base already has every bloom.

Every song uses the Optimizer's level-capped chart set and checks alternate charts on the
same common board. The fixed-difficulty mean remains available through the CLI. A projected
rank changes the board grants, including the idle boards, independently of the card levers.

The raw figures (`Run.doc`) are turned into gains by `report.evaluate`.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import leaf_inputs as li
import ondemand as od
import search_steps
from hbweb import basis, songs

from hbuilder import content_stamp, paths
from hbuilder.domain import board_plan
from hbuilder.domain.card import Card
from hbuilder.domain.catalogue import Skipped, read_cards_document
from hbuilder.domain.collection import (
    POWER_UP_AUTO,
    CardState,
    caps_by_rarity_from_mapping,
    collection_stats,
    connect_bonus_level,
    stat_basis_from_mapping,
)
from hbuilder.domain.team import Team, TeamError
from hbuilder.inputs import (
    COLLECTION_CAPS_PATH,
    COLLECTION_CURVE_PATH,
    COLLECTION_LADDER_PATH,
    apply_collection,
    load_inputs,
)
from hbuilder.solver import common_board
from hbuilder.solver import parallel_refine as pr
from upgrades import detail, eta, optimizer, ranks, report, workers
from upgrades import team as myteam
from upgrades.views import Delta

SEED = 20261016  # `Engine.search`'s default
TOP = 50
ALL_SLOTS = 10  # every slot on the base top 10, the card as leader on the rest of the top 50
NEW_ENTRY = {"level": 80, "bloom": 0, "limit_break": 4}
# the materials-plan confirmation's options (the Optimizer's "Optimize Holomem Boards" with the
# account's own levels and materials)
PLAN = {
    "level": "account",
    "bloom": "account",
    "keep_higher": False,
    "sp_training": "account",
    "all_invited": False,
    "no_refund": False,
    "branches": "GBRY",
    "targets": [],
    "boards": "plan",
    "max_points": False,
    "infinite": False,
    "max_resets": None,
}
BASES = ("account", "maxed")
# "My cards maxed": the Optimizer's "My cards, upgraded" at level and bloom Max, its boards planned
# at Max Holomem Board Pt with unlimited materials. A level assumption also lifts each card's limit
# break to its rarity's top, so level Max is the rarity's cap.
MAXED = {**PLAN, "level": "max", "bloom": "max", "max_points": True, "infinite": True}
clock = time.perf_counter


@dataclass(frozen=True)
class Developed(od.Assumptions):
    """Options whose teams are served on the boards a search develops for them, with no plan: `maxed`
    compares every card's actions on those boards, and a joint plan of each would take a multiple of its time."""

    @property
    def replan(self) -> bool:
        return False


def developed(a: Any) -> Developed:
    return Developed(**{f.name: getattr(a, f.name) for f in fields(od.Assumptions)})


def screen_assumptions(base: str) -> Any:
    """The assumptions the base engine and its searches run under: none on `account` (the leaf the
    page has always screened on), the Optimizer's on `maxed`, its boards developed (`Developed`)."""
    if base not in BASES:
        raise ValueError(f"unknown base {base!r}")
    return None if base == "account" else developed(od.parse_assumptions(MAXED))


def plan_assumptions(base: str) -> Any:
    """The assumptions a team's gain is confirmed under (`Run.confirm_plan`)."""
    if base not in BASES:
        raise ValueError(f"unknown base {base!r}")
    return od.parse_assumptions(PLAN) if base == "account" else screen_assumptions(base)


def assumptions_at(base: str, rank: str) -> Any:
    """`plan_assumptions` with the board points of `rank`: every board at the top one is an option of
    the Optimizer's own (`max_points`); the points of a reachable rank are each holomem's
    (`Ranked`, `set_budget`)."""
    return od.parse_assumptions({**PLAN, "max_points": True}) if rank == "all50" else plan_assumptions(base)


@dataclass(frozen=True)
class Ranked(od.Assumptions):
    """An account's options with the board points each holomem would have. They are part of the
    options, so everything made under them (a plan, the team screen's tables) reads them, and
    whatever is held or kept by the options is told apart by them."""

    grants: tuple[tuple[str, int], ...] = ()

    def plan_opts(self, objective: str) -> dict:
        opts = super().plan_opts(objective)
        level = workers.ProjectedLevel(opts["char_level"])
        level.grants = dict(self.grants)
        return {**opts, "char_level": level}

    def engine_key(self) -> tuple:
        return (*super().engine_key(), self.grants)


def ranked(a: Any, granted: dict) -> Ranked:
    """`a` with the board points `granted`."""
    own = {f.name: getattr(a, f.name) for f in fields(od.Assumptions)}
    return Ranked(**own, grants=tuple(sorted((c, int(p)) for c, p in granted.items())))


def card_levers(a: Any) -> dict:
    """The card levers of `a` as `apply_collection` takes them, read by the server's own
    `ondemand._card_levers` (what `leaf_inputs` builds the base's cards with); {} for none."""
    if a is None:
        return {}
    ns = od._card_levers(SimpleNamespace(), a)
    out = {
        k: getattr(ns, k) for k in ("assume_level", "assume_bloom", "assume_limit_break") if hasattr(ns, k)
    }
    out["keep_higher_level"] = bool(getattr(ns, "keep_higher_level", False))
    out["keep_higher_bloom"] = bool(getattr(ns, "keep_higher_bloom", False))
    return out


class Cancelled(Exception):
    """The run was asked to stop."""


@dataclass(frozen=True)
class Settings:
    """How much is computed. The defaults are the measured configuration."""

    k_general: int = 20  # In general: swaps scored exactly, best by the estimate
    skip_general: float | None = 0.01  # In general: no common setup below the unchanged #1 by this
    k_unchanged: int | None = 5  # one song: row 0 and the best N unchanged rows by the estimate
    margin_general: float = 0.005  # In general: swaps this close to the #1 get the common setup
    min_refine: int = 3
    cap_refine: int = 40
    general_head: int = 5
    threshold: float = 0.001  # a team gain below this fraction counts as none
    plan: bool = True
    plan_base: int = 3
    concurrency: int = 2  # variants screened at once on the shared workers
    recycle_every: int = 30  # the shared workers are replaced after this many variants
    gc_every: int = 4


@dataclass
class Job:
    objectives: list[dict]  # {song, difficulty, objective, key}
    new: list[str]  # new 5-star cards, in order
    blooms: bool = True
    only_blooms: list[str] | None = None
    blooms_cap: int | None = None
    settings: Settings = field(default_factory=Settings)
    base: str = "account"  # bases of the Optimizer
    rank: str = "mine"
    focus: str | None = None
    max_level: int | None = None
    # «My team» (`team.canonical`): every objective is computed on this team; None, the best team
    team: dict | None = None
    # Filled by the rating aggregator as the last chart of each action arrives.
    rating_gains: dict[str, int] | None = None
    rating_combine: Callable[[dict], dict] | None = None
    shortlist: bool = False

    @property
    def difficulties(self) -> list[str]:
        out: list[str] = []
        for o in self.objectives:
            if o["difficulty"] not in out:
                out.append(o["difficulty"])
        return out


def objective_key(song: str, difficulty: str, objective: str) -> str:
    return f"{song or 'general'}/{difficulty}/{objective}"


# --------------------------------------------------------------------------- views


_POOL_LOCK = threading.Lock()


def seed_doc(ctx: Any) -> dict | None:
    """The plan reference of a result's record: its cards and the Power-Up it plans with."""
    ref = ctx.plan_cache_seed
    if ref is None:
        return None
    return {"leader": ref[0], "members": list(ref[1]), "power_up": ctx.cfg.account.power_up_permyriad}


def pool_for(base_pool: Any, ctx: Any) -> Any:
    """A RefinePool on the base's shared workers whose context file holds only the changes."""
    with _POOL_LOCK:
        original = pr._new_context_file

        def compact(c: Any, image_folder: str | None = None) -> str:
            if len(c.cards) != len(base_pool.ctx.cards):
                raise ValueError("a view must keep the base's card positions")
            changes = dict(
                positions=[(i, x) for i, x in enumerate(c.cards) if x != base_pool.ctx.cards[i]],
                account=c.cfg.account,
                granted=c.granted,
                flat_budget=c.flat_budget,
                plan_singer_bench=c.plan_singer_bench,
                **(
                    {"bench_characters": c.bench_characters, "bench_sockets": c.bench_sockets}
                    if c.bench_characters is not base_pool.ctx.bench_characters
                    else {}
                ),
                connect_cards=c.connect_cards,
                plan_cache_seed=c.plan_cache_seed,
                made_from=c.made_from,
            )
            return original(Delta(base_pool._ctx_file, changes))

        pool = pr.RefinePool(ctx, shared=base_pool.shared, leased=False)
        pr._new_context_file = compact  # type: ignore[assignment]
        try:
            pool.__enter__()
        finally:
            pr._new_context_file = original
        return pool


def fresh_view(e: Any) -> Any:
    view = copy.copy(e)
    view.deals = {}
    view.lock = threading.Lock()
    view._users_lock = threading.Lock()
    # what the base's searches left is worth the base's account
    for k in ("hints", "held", "boards_held", "developed_held", "deals_held", "dealt_held"):
        setattr(view, k, {})
    for k in ("_others", "_setups", "_leader_factors", "_factor_full"):
        setattr(view, k, {})
    return view


def _is_auto(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() == POWER_UP_AUTO


def resolved_states(doc: dict, ids: list[str]) -> dict[str, CardState]:
    """Each owned card's level, bloom and limit break as the domain resolves them from `doc`
    (symbolic values, `card_default`, the game's caps), the bloom's maximum included."""

    def read(rel: str) -> dict | None:
        p = paths.REPO / rel
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None

    curve, caps = read(COLLECTION_CURVE_PATH), read(COLLECTION_CAPS_PATH)
    _stats, report = collection_stats(
        list(ids),
        doc,
        caps_by_rarity_from_mapping(caps) if caps else None,
        stat_basis_from_mapping(curve) if curve else None,
    )
    return dict(report.states)


_UNCHANGED = object()


class Account:
    """The account as the private state folder holds it, and the collection of each variant."""

    def __init__(self, levers: dict | None = None) -> None:
        self.ranks: ranks.Ranks | None = None
        self.levers = dict(levers or {})  # the base's card levers (`card_levers`), on every variant
        self.doc = json.loads(li.COLLECTION_PATH.read_bytes())
        self.catalog, owned, *_ = load_inputs(li.CARDS_PATH, li.OWNED_PATH)
        self.ids = [c.id for c in owned]
        if self.doc.get("trial"):
            raise ValueError("the engine's collection still holds trial cards")
        # the catalogue records the loader leaves out (a schema it does not know, a skill ladder
        # the extension lacks): no action can name them, and the result says how many there are
        self.skipped = Skipped()
        read_cards_document(li.CARDS_PATH, skipped=self.skipped)
        curve = paths.REPO / COLLECTION_CURVE_PATH
        self.curve_ids = set(json.loads(curve.read_bytes()).get("cards") or {}) if curve.is_file() else set()
        # without an exported ladder every card keeps the catalogue's skill levels, the account's
        # own cards included: a state of the whole run, not of one action
        self.has_ladder = (paths.REPO / COLLECTION_LADDER_PATH).is_file()
        self._states: dict[str, CardState] | None = None
        self._inputs: dict[tuple[str, str] | None, tuple] = {}

    @property
    def states(self) -> dict[str, CardState]:
        if self._states is None:
            self._states = resolved_states(self.doc, self.ids)
        return self._states

    def document(self, change: tuple[str, str] | None) -> dict:
        """The collection document of the account with `change`: the one every reader of the
        variant gets, the screen's inputs and the plan's private state alike.

        A bloom keeps the account's Power-Up. The derivation reads each owned card's level and
        whether the collection states it, never its bloom, and writing out an inherited entry at
        its resolved level (`bloomed_entry`) would make it stated and so change the count. With
        `"auto"`, the bloomed document carries the base's figure, or no figure when the base's is
        not derivable; a figure the player block states stays as it is."""
        entries = dict(self.doc.get("cards") or {})
        trial: list[str] = []
        doc = dict(self.doc)
        if change and change[0] == "new":
            entries[change[1]] = dict(NEW_ENTRY)
            trial = [change[1]]
        elif change and change[0] == "bloom":
            entries[change[1]] = bloomed_entry(entries.get(change[1]), self.states[change[1]])
            player = doc.get("player")
            if isinstance(player, dict) and _is_auto(player.get("power_up_permyriad")):
                doc["player"] = dict(player, power_up_permyriad=self.base_power_up())
        return dict(doc, cards=entries, trial=trial)

    def base_power_up(self) -> int | None:
        """The account's Power-Up as its own document derives it (`None`: not derivable)."""
        bonuses = self.inputs(None)[2]
        return None if bonuses is None else bonuses.power_up_permyriad

    def inputs(self, change: tuple[str, str] | None) -> tuple:
        """The cards, owned ids, bonuses and collection basis of the account with `change`
        (its `document`)."""
        got = self._inputs.get(change)
        if got is not None:
            return got
        doc = self.document(change)
        ids = self.ids + doc["trial"]
        cards, basis_ = apply_collection(
            self.catalog, str(li.COLLECTION_PATH), document=doc, owned_ids=ids, **self.levers
        )
        got = self._inputs[change] = (cards, ids, basis_.bonuses, basis_)
        return got

    def check(self, change: tuple[str, str]) -> str | None:
        """Why the action `change` cannot be scored, or None: its card's resolved level and
        bloom (for a bloom, also its maximum), its three stats from the level curve at that state,
        its skill ladder at that bloom (when the ladder is exported), and for a new card a
        Power-Up the account can derive as it derives its own. Without one of them the collection
        keeps the catalogue's maxed figures for the card, and the gain would be of another card."""
        kind, card = change
        if kind == "bloom":
            now = self.states.get(card)
            if now is None or now.bloom is None or now.level is None:
                return "its level or bloom is not known"
            if now.max_bloom is None:
                return "its maximum bloom is not known"
        state = resolved_states(self.document(change), [card]).get(card)
        if state is None or not state.known:
            return "its level or bloom is not known"
        if card not in self.curve_ids:
            return "it has no row in the level curve"
        cards, _ids, bonuses, basis_ = self.inputs(change)
        if card in basis_.not_restated:
            return f"the level curve does not give its stats at level {state.level}, bloom {state.bloom}"
        if card not in {c.id for c in cards} or (self.has_ladder and card in basis_.skills_unavailable):
            return "its skill ladder has no row at its bloom"
        base = self.inputs(None)[2]
        if (
            kind == "new"
            and base is not None
            and base.power_up_permyriad is not None
            and (bonuses is None or bonuses.power_up_permyriad is None)
        ):
            return "the account's Power-Up is not derivable with it"
        return None

    def view(
        self,
        base: Any,
        change: tuple[str, str] | None,
        *,
        account: Any = _UNCHANGED,
        planning: dict | None = None,
        made_from: tuple | None = None,
    ) -> Any:
        """The base engine seen as the account with `change`. `account`: only the bonuses
        replaced, with the projected grants when a change is given. The roster,
        skills and available donors of a control stay the base's.

        `made_from`: what the account's files say with the document `planning` in place (`stamp_with`).
        A change that is in no file states nothing: no plan of it is kept for, or read from, another
        process, where it would pass for the base's (`RefineContext.made_from`)."""
        e = fresh_view(base)
        ctx = replace(base.pool.ctx, made_from=made_from)
        if change and self.ranks is not None and self.ranks.mode == "reachable":
            grants = self.ranks.grants(ctx.granted, change, self.states)
            if grants != ctx.granted:
                ctx = projected_bench(replace(ctx, granted=grants), {ranks.character(change[1])})
        if account is not _UNCHANGED:
            e.pool = pool_for(base.pool, replace(ctx, cfg=replace(ctx.cfg, account=account)))
            return e
        if planning is None:
            cards, ids, bonuses, _report = self.inputs(change)
        else:
            ids = self.ids + planning["trial"]
            cards, resolved = apply_collection(
                self.catalog, str(li.COLLECTION_PATH), document=planning, owned_ids=ids, **self.levers
            )
            bonuses = resolved.bonuses
        by_id = {c.id: c for c in cards}
        reps, _dropped = li.collapse_pool([by_id[i] for i in ids], li.feature_key)
        order = sorted(reps, key=lambda c: (-li._total(c), c.id))
        singers = base.built["chart"].singers or ()
        proxy = li.mf.bare_leader(next(c for c in order if "chr-" + c.id.split("-")[1] not in singers))
        e.reps = reps
        cards = (*cards, proxy)
        e.by_id = {c.id: c for c in cards}
        if planning is not None:
            # Like the wallet leaf, derive donors from the physical collection
            # entries, including any inherited states and the trial entry.
            connect = li._load_precompute().connect_cards_for("account")
        else:
            connect = {k: v for k, v in (ctx.connect_cards or {}).items() if k in ids}
        if change:
            card = change[1]
            tree = ctx.skilltree
            if card in tree["card_connect"]:
                effect = tree["connect"][tree["card_connect"][card]]
                bloom = self.levers.get("assume_bloom")
                if bloom is None:
                    bloom = self.document(change)["cards"][card]["bloom"]
                lvl = connect_bonus_level(bloom, card.split("-")[2])
                if lvl is not None:
                    connect[card] = (
                        tuple(map(tuple, tree["extents"][effect["area"]])),
                        int(effect["levels"][lvl - 1]["v"]),
                    )
        seed = li.account_seed(reps)
        vctx = replace(
            ctx,
            cards=cards,
            cfg=replace(ctx.cfg, account=bonuses),
            connect_cards=dict(sorted(connect.items())),
            plan_cache_seed=(seed[0].id, tuple(c.id for c in seed[1:])),
        )
        if change and change[0] == "bloom" and self.ranks is not None and self.ranks.mode != "mine":
            # A bloom can change the level of a donor the bench already holds.
            holders = {cid for cid, slots in (ctx.bench_sockets or {}).items() if change[1] in slots.values()}
            if holders and not self.levers:
                vctx = projected_bench(vctx, holders)
        if planning is not None:
            e.key = od.account_key(e.difficulty)
            e.built = dict(base.built, ctx=vctx, cards=cards, by_id=e.by_id, reps=reps, proxy=proxy)
            e.pool = pr.RefinePool(vctx, workers=1).__enter__()
        else:
            e.pool = pool_for(base.pool, vctx)
        return e


# --------------------------------------------------------------------------- scoring


def team_of(e: Any, leader: str, members: Any) -> Team | None:
    try:
        return Team(leader=e.by_id[leader], members=tuple(e.by_id[m] for m in members))
    except (KeyError, TeamError):
        return None


def python_score(e: Any, song: str, objective: str, teams: list) -> list[float]:
    """One song: the value a one-song search serves a team at (its best board). In general: the
    value the search orders by (before the common setup)."""
    if not teams:
        return []
    if song:
        got = e.served_boards(teams, (e.index[song],), objective)
        return [float(t[2] if objective == "max" else t[1]) for t in got]
    return [float(v) for v in e._search_values(teams, None, objective)]


def best_scores(
    e: Any,
    song: str,
    objective: str,
    teams: list,
    kinds: list,
    limit: Callable[[Any], int],
    rises: tuple[float, float],
) -> list[float | None]:
    """`python_score` of the teams that can be among the `limit(kind)` best of their kind (`kinds`, one a
    team), None for the rest. The boards of every team are scored first: a deal of Connect cards takes as
    long as they do and raises every team by about the same, `rises` the least and the most seen (dealt /
    developed). A team is dealt while the largest rise would take it past the best of its kind: those
    already dealt, or before any is, what the least rise makes of them."""
    at = 2 if objective == "max" else 1
    boards = [float(t[at]) for t in e._best_boards(teams, (e.index[song],), objective)]
    out: list[float | None] = [None] * len(teams)
    least, most = rises
    groups: dict[Any, list[int]] = {}
    for i in sorted(range(len(teams)), key=lambda i: -boards[i]):
        groups.setdefault(kinds[i], []).append(i)
    while True:
        now = []
        for kind, group in groups.items():
            n = min(limit(kind), len(group))
            dealt = sorted((v for i in group if (v := out[i]) is not None), reverse=True)
            floor = dealt[n - 1] if len(dealt) >= n else boards[group[n - 1]] * least
            now += [
                i
                for k, i in enumerate(group)
                if out[i] is None and (boards[i] * most >= floor or (not dealt and k < n))
            ]
        if not now:
            return out
        for i, value in zip(now, python_score(e, song, objective, [teams[i] for i in now]), strict=True):
            out[i] = value
            most = max(most, value / boards[i])


def common(e: Any, objective: str, teams: list) -> list[float]:
    """In general: each team's mean on its own common setup (the value a search serves)."""
    if not teams:
        return []
    got = e.pool.batch_common(teams, objective, e._common_sample(), [None] * len(teams))
    rows = []
    for team, (mean, board, counts) in zip(teams, got, strict=True):
        members = [m.id for m in team.members]
        e.deals[detail.key(team.leader.id, members)] = board.slots()
        if e.clears:
            rows.append(
                dict(
                    leader=team.leader.id,
                    leader_name=team.leader.member,
                    members=members,
                    best=mean,
                    common_board=common_board.payload(board, counts),
                )
            )
    if rows:
        # The same alternate-chart check and per-song tie rule as a served Optimizer row.
        e._fill_general(rows, objective, e.clears, False, e.assumptions, None)
        return [float(r["song_max" if objective == "max" else "best"]) for r in rows]
    return [float(m) for m, _board, _counts in got]


def search(
    e: Any,
    song: str,
    objective: str,
    cancel: threading.Event | None = None,
    assumptions: Any = None,
    filters: dict | None = None,
) -> tuple[list, float]:
    """The base rows of one objective: the search's top TOP. `filters` (`ondemand.parse_filters`):
    a «My team» request's given cards (`team.filters`); none, the best teams of the account."""
    t0 = clock()
    e.acquire()
    try:
        res = e.search(
            song,
            od.parse_filters(filters or {}),
            top=TOP,
            objective=objective,
            seed=SEED,
            start=[],
            clears=e.clears if not song else None,
            **({"cancel": cancel} if cancel is not None else {}),
            **({"assumptions": assumptions} if assumptions is not None else {}),
        )
    except od.Cancelled:
        raise Cancelled from None
    finally:
        e.release()
    value = "song_max" if objective == "max" else "best"
    rows = [[r["leader"], sorted(r["members"]), float(r[value])] for r in res.get("ranking") or []]
    return rows, clock() - t0


def proposals(card: str, base_rows: list) -> list[tuple[int, str, str, list[str]]]:
    """(base index, slot, leader, members) with the card swapped in: every slot, as leader and
    leader + member on the top ALL_SLOTS, as leader on the rest."""
    out = []
    for i, (leader, members, *_r) in enumerate(base_rows):
        out.append((i, "L", card, sorted(members)))
        if i >= ALL_SLOTS:
            continue
        for s in range(5):
            ms = list(members)
            ms[s] = card
            out.append((i, f"M{s}", leader, sorted(ms)))
            out.append((i, f"LM{s}", card, sorted(ms)))
    return out


class Screen:
    """The screen of every variant of one difficulty, on the base engine `engine`."""

    def __init__(
        self,
        engine: Any,
        settings: Settings,
        exact: Callable[..., list[float]],
        locks: dict | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.exact = exact  # the Optimizer's board scores
        self.locks = locks  # «My team»: a swap never moves a locked card (`team.allows`)
        self.ratios_held: dict[str, list[float]] = {}
        self.sample: Any = None
        self.lock = threading.Lock()

    def _sample(self) -> Any:
        with self.lock:
            if self.sample is None:
                self.sample = self.engine.general_sample()
            return self.sample

    def cheap(self, e: Any, obj: dict, teams: list) -> list[float]:
        """The search's cheap value: one song, the count lens on its chart; In general, the order
        value on the base engine's In general sample."""
        if not teams:
            return []
        if obj["song"]:
            return [
                float(v)
                for v in e.pool.batch_score(
                    teams, chart_indices=(e.index[obj["song"]],), refine_activation="lens"
                )
            ]
        return [float(v) for v in e._search_values(teams, self._sample(), obj["objective"])]

    def ratios(self, obj: dict, base: dict) -> list[float]:
        """exact / cheap of every base row on the base account (the base engine)."""
        key = obj["key"]
        with self.lock:
            held = self.ratios_held.get(key)
        if held is not None:
            return held
        with self.lock:
            if key not in self.ratios_held:
                eng = self.engine
                teams = [team_of(eng, r[0], r[1]) for r in base["rows"]]
                if obj["song"]:
                    vals = self.cheap(eng, obj, [t for t in teams if t is not None])
                else:
                    if self.sample is None:
                        self.sample = eng.general_sample()
                    vals = [
                        float(v)
                        for v in eng._search_values(
                            [t for t in teams if t is not None], self.sample, obj["objective"]
                        )
                    ]
                it = iter(vals)
                exact = iter(base["screen_values"])
                out = []
                for t in teams:
                    out.append(next(exact) / next(it) if t is not None else float("nan"))
                self.ratios_held[key] = out
            return self.ratios_held[key]

    def rises(self, obj: dict, base: dict) -> tuple[float, float]:
        """One song: the least and the most the Connect deal of a base row raises its boards' score."""
        eng, at = self.engine, 2 if obj["objective"] == "max" else 1
        teams = [t for r in base["rows"] if (t := team_of(eng, r[0], r[1])) is not None]
        boards = eng._best_boards(teams, (eng.index[obj["song"]],), obj["objective"])
        seen = [v / b[at] for v, b in zip(base["screen_values"], boards, strict=True)]
        return min(seen), max(seen)

    def run(self, e: Any, obj: dict, card: str, base: dict, *, new: bool = True) -> dict:
        st = self.settings
        song, objective = obj["song"], obj["objective"]
        rows = base["rows"]
        t0 = clock()
        r = self.ratios(obj, base)
        unchanged = [(i, team_of(e, r_[0], r_[1])) for i, r_ in enumerate(rows)]
        unchanged = [(i, t) for i, t in unchanged if t is not None]
        chosen = unchanged
        ku = st.k_unchanged
        if ku is not None and song:
            # row 0 (the account part), the best `ku` by the estimate, and every row that already
            # plays the card (a bloom): with the bloom such a row is a team with the card, and the
            # best of them can overtake the base #1 (`report.candidates`)
            c_u = self.cheap(e, obj, [t for _i, t in unchanged])
            est_u = [c * r[i] for c, (i, _t) in zip(c_u, unchanged, strict=True)]
            top = sorted(range(len(unchanged)), key=lambda j: (-est_u[j], j))[:ku]
            keep = {unchanged[j][0] for j in top} | {0}
            keep |= {i for i, row in enumerate(rows) if row[0] == card or card in row[1]}
            chosen = [(i, t) for i, t in unchanged if i in keep]
        elif ku is not None:
            # In general the unchanged side served is the common setup of the head; its order
            # values are needed only for the head and the base #1 (the near-swaps floor)
            keep = set(base["common_head"]) | {base["first"]}
            chosen = [(i, t) for i, t in unchanged if i in keep]
        # a song's teams get their Connect cards dealt, those with the card and without it in one go
        dealt = bool(song and getattr(e, "_deals", None) and e._deals((e.index[song],)))
        u_vals = [] if dealt else self.exact(e, song, objective, [t for _i, t in chosen])
        exhaustive = "starting" in base and (base.get("unlimited") or not st.plan)
        proposed = proposals(card, rows) if exhaustive or "starting" not in base else []
        if "starting" in base:
            # Screen all legal ways the action can play, including changes of
            # outfit. Only an acquisition can add an ID to the starting set.
            for roster in myteam.formations(base["starting"], base["locks"], card if new else None):
                lead, ms = roster
                if lead == card or card in ms:
                    role, slot = report.role_of(card, rows[0][:2], roster)
                    code = (
                        "L"
                        if slot is None
                        else ("LM" if role == report.LEADER_MEMBER else "M") + str(slot - 1)
                    )
                    proposed.append((0, code, lead, ms))
        if "holomem" in obj:
            proposed = [w for w in proposed if ranks.character(w[2]) == obj["holomem"]]
        swaps = [(w, team_of(e, w[2], w[3])) for w in proposed if myteam.allows(self.locks, w[2], w[3])]
        swaps = [(w, t) for w, t in swaps if t is not None]
        n_swaps = len(swaps)
        # identical teams once: the representative is the lowest (base row, slot), the order
        # ties are broken in; the estimate uses the best ratio among the rows it comes from
        scale: dict = {}
        groups: dict = {}
        for w, t in swaps:
            assert t is not None
            key = (t.leader.id, tuple(sorted(x.id for x in t.members)))
            groups.setdefault(key, []).append((w, t))
        swaps = [min(g, key=lambda x: (x[0][0], x[0][1])) for g in groups.values()]
        swaps.sort(key=lambda x: (x[0][0], x[0][1]))
        for g in groups.values():
            rep = min(g, key=lambda x: (x[0][0], x[0][1]))
            scale[id(rep[1])] = max(r[w[0]] for w, _t in g)
        # one song: every distinct swap scored exactly (no cheap order is trusted there)
        k = len(swaps) if song or exhaustive else st.k_general
        wallet = bool(song or obj.get("key", "").startswith("every/")) and not base.get("unlimited")
        if k >= len(swaps):
            sel = list(range(len(swaps)))
        else:
            c_vals = self.cheap(e, obj, [t for _w, t in swaps])
            est = [c * scale.get(id(t), r[w[0]]) for c, (w, t) in zip(c_vals, swaps, strict=True)]
            by_estimate = sorted(range(len(swaps)), key=lambda j: (-est[j], j))
            chosen_ids = set(by_estimate[:k])
            if wallet:
                remaining = {role: report.role_limit(role) for role in ("L", "LM", "M")}
                for j in by_estimate:
                    leader, members = swaps[j][0][2:4]
                    role = report.role(card, leader, members)
                    if remaining.get(role, 0):
                        chosen_ids.add(j)
                        remaining[role] -= 1
            sel = sorted(chosen_ids)
        picked = [swaps[j] for j in sel]
        if dealt:
            # what the report reads: row 0, the best row that plays the card and the best of the rest; of
            # the swaps, the best of each role and of each place of the card in the base's row
            kinds: list[tuple] = [
                ("row", None if i == 0 else report.role(card, rows[i][0], rows[i][1])) for i, _t in chosen
            ]
            kinds += [(str(w[1])[:1], report.role(card, w[2], w[3])) for w, _t in picked]
            scored = best_scores(
                e,
                song,
                objective,
                [t for _k, t in (*chosen, *picked)],
                kinds,
                lambda kind: report.role_limit(kind[1] or ""),
                self.rises(obj, base),
            )
            of_rows, of_swaps = scored[: len(chosen)], scored[len(chosen) :]
            chosen = [x for x, v in zip(chosen, of_rows, strict=True) if v is not None]
            picked = [x for x, v in zip(picked, of_swaps, strict=True) if v is not None]
            u_vals, s_vals = ([v for v in vs if v is not None] for vs in (of_rows, of_swaps))
        else:
            s_vals = self.exact(e, song, objective, [t for _w, t in picked])
        side: dict = {"unchanged": [[i, v] for (i, _t), v in zip(chosen, u_vals, strict=True)]}
        ranked = sorted(zip(s_vals, picked, strict=True), key=lambda x: (-x[0], x[1][0][0], x[1][0][1]))
        out: dict = {
            "unchanged": side["unchanged"],
            "swaps_n": n_swaps,
            "distinct_n": len(swaps),
            "exact_n": len(sel),
            "best_swaps": [[v, *w] for v, (w, _t) in ranked[:10]],
        }
        # the best member swap, kept past the cut of ten: a leader the plan does not confirm gives
        # way to it (`report.evaluate`)
        member = next((x for x in ranked if str(x[1][0][1]).startswith("M")), None)
        if member is not None and member not in ranked[:10]:
            v, (w, _t) = member
            out["best_swaps"].append([v, *w])
        # Keep each role's candidates even below the screen cutoff.
        nominated = []
        if wallet:
            remaining = {role: report.role_limit(role) for role in ("L", "LM", "M")}
            for score, (w, t) in ranked:
                role = report.role(card, w[2], w[3])
                if remaining.get(role, 0):
                    nominated.append((score, w, t))
                    remaining[role] -= 1
                    if [score, *w] not in out["best_swaps"]:
                        out["best_swaps"].append([score, *w])
        if not song:
            u_by = dict(side["unchanged"])
            ref = u_by.get(base["first"], max(u_by.values()) if u_by else 0.0)
            floor = ref * (1 - st.margin_general)
            skip = st.skip_general
            far = skip is not None and (not ranked or ranked[0][0] < ref * (1 - skip))
            # a skip by the order values: none refined on Expected; on Max the best `min_refine`
            # still are, as the order mean does not bound the common setup's there
            least = st.min_refine if not far or objective == "max" else 0
            near = [
                (v, w, t) for j, (v, (w, t)) in enumerate(ranked) if (not far and v >= floor) or j < least
            ][: st.cap_refine]
            if exhaustive:
                near = [(v, w, t) for v, (w, t) in ranked]
            for item in nominated:
                if item not in near:
                    near.append(item)
            # the unchanged head on the common setup: row 0 is the account part; the others count
            # only against a team with the card (a refined swap, or a head row the bloomed card
            # already plays), so with neither only row 0 is evaluated
            head = [i for i in base["common_head"] if i in u_by]
            if not near and not any(i != 0 and (rows[i][0] == card or card in rows[i][1]) for i in head):
                head = [i for i in head if i == 0]
            teams = dict(unchanged)
            vals = common(e, objective, [teams[i] for i in head] + [t for _v, _w, t in near])
            out["common_unchanged"] = [[i, v] for i, v in zip(head, vals, strict=False)]
            out["common_swaps"] = [[v, *w] for v, (_s, w, _t) in zip(vals[len(head) :], near, strict=True)]
            out["refined_n"] = len(near)
            out["skipped"] = far
        out["seconds"] = clock() - t0
        return out


# --------------------------------------------------------------------------- gains (ordering)


def leader_picks(res: dict, bases: dict, objs: list[dict], settings: Settings) -> dict:
    """The teams for the wallet pass, including the original roster in every action.

    Keep the strongest proposals for every role irrespective of gain. A bloom
    on a standing team needs a plan even when there was no swap. The last roster
    is the control, replaced by the winning base plan once it is known.
    """
    picks: dict = {}
    if not settings.plan:
        return picks
    for obj in objs:
        key = obj["key"]
        if not obj["song"] and not key.startswith("every/"):
            continue
        base = bases[key]
        first = base["rows"][0][:2]
        picks[key] = {}
        for name, r in res.items():
            if "error" in r or key not in r.get("objectives", {}):
                continue
            scr = r["objectives"][key]
            candidates = report.contenders(name, base, scr, bool(obj["song"]))
            proposals = [row[3:5] for row in candidates]
            if "plan_focus" in base:
                # A change in the bench can put an existing lineup ahead without
                # fielding the new card. Compare its screen delta on its own base.
                field = "unchanged" if obj["song"] else "common_unchanged"
                refs = (
                    dict(enumerate(base["screen_values"]))
                    if obj["song"]
                    else dict(zip(base["common_head"], base["common_values"], strict=True))
                )
                best = max(scr[field], key=lambda pair: base["rows"][pair[0]][2] * pair[1] / refs[pair[0]])
                other = base["rows"][best[0]][:2]
                if other != first and other not in proposals:
                    proposals.append(other)
            picks[key][name] = [*proposals, first]
    return picks


# what a run records per difficulty besides its objectives (`Run._engine`): a slice carries it, for
# a request whose objectives are all held
SHARED = ("power_up", "seed", "connect_n", "reps_n", "base_view_same")


def slice_of(raw: dict, diff: str, key: str) -> dict | None:
    """What a run computed for one objective of one difficulty, to be held by a later request
    (`Run.held`): its base, every variant's figures on it, its Power-Up control (with the card it
    was taken with) and its plan answers. None when the run has no base for it."""
    rec = (raw.get("difficulties") or {}).get(diff) or {}
    if key not in (rec.get("bases") or {}):
        return None
    plan = rec.get("plan") or {}
    planned = "error" not in plan and key not in plan.get("selection_errors", {})
    answers = plan.get("cards") or {}
    failed = {**(answers.get("errors") or {}), **plan.get("failures", {}).get(key, {})}
    control = rec.get("pu_control_card")
    return {
        "difficulty": {k: rec[k] for k in SHARED if k in rec},
        "base": rec["bases"][key],
        "pu_control": [control, rec["pu_control"][key]] if key in (rec.get("pu_control") or {}) else None,
        "variants": {
            name: {
                "power_up": r["power_up"],
                "objective": r["objectives"][key],
                "seconds": (r.get("seconds_by") or {}).get(key),
            }
            for name, r in (rec.get("variants") or {}).items()
            if "error" not in r and key in (r.get("objectives") or {})
        },
        "plan_base": (plan.get("base") or {}).get(key) if planned else None,
        # A later roster or its deal may have failed after a score was recorded.
        "plan_cards": {name: rows for name, rows in (answers.get(key) or {}).items() if name not in failed}
        if planned
        else {},
    }


def held_variant(name: str, objs: list[dict], held: dict) -> dict:
    """A variant's record from the held slices that have it, in the order of `objs`."""
    r: dict = {"objectives": {}, "seconds_by": {}}
    for o in objs:
        v = (held.get(o["key"]) or {}).get("variants", {}).get(name)
        if v is not None:
            r["power_up"] = v["power_up"]
            r["objectives"][o["key"]] = v["objective"]
            r["seconds_by"][o["key"]] = v["seconds"]
    return r


def joined(was: dict | None, r: dict, order: list[dict]) -> dict:
    """A variant's held record and the one just screened, as one, in the order of `order`. A
    failure is the variant's whole record."""
    if "error" in r or not was or not was.get("objectives"):
        return r
    objectives = {**was["objectives"], **r["objectives"]}
    seconds = {**was["seconds_by"], **r["seconds_by"]}
    out = dict(r)
    out["objectives"] = {o["key"]: objectives[o["key"]] for o in order if o["key"] in objectives}
    out["seconds_by"] = {o["key"]: seconds.get(o["key"]) for o in order if o["key"] in objectives}
    return out


def scorable(account: Any, changes: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """The actions the account can score, in order, and the others by name with the reason
    (`Account.check`): those are left out of the screen and counted in the result's warnings."""
    ok: list[tuple[str, str]] = []
    left: dict[str, str] = {}
    for change in changes:
        why = account.check(change)
        if why is None:
            ok.append(change)
        else:
            left[f"{change[0]}:{change[1]}"] = why
    return ok, left


def bloomed_entry(entry: object, state: CardState) -> dict:
    """A card's collection entry one bloom up from its resolved state. A dict entry keeps what it
    sets and inherits the rest as before; a symbolic or absent one is written out at its resolved
    level and limit break."""
    if state.bloom is None:
        raise ValueError(f"{state.card_id}: its bloom is not known")
    if isinstance(entry, dict):
        return dict(entry, bloom=state.bloom + 1)
    return {"level": state.level, "bloom": state.bloom + 1, "limit_break": state.limit_break}


def bloom_change(account: Any, card: str) -> dict:
    """The bloom a variant simulates: from, to, and the card's level."""
    st = account.states[card]
    return {"from": st.bloom, "to": st.bloom + 1, "level": st.level}


def blooms_undetermined(account: Any, bases: dict, job: Job) -> list[str]:
    """Owned cards of a base top-50 team whose bloom, level or maximum bloom is unknown: no bloom
    to propose (`blooms_for`), and an omission the result counts (`Account.check` gives why)."""
    if not job.blooms or job.base != "account":
        return []
    seen: set[str] = set()
    for b in bases.values():
        for r in b["rows"]:
            seen.update([r[0], *r[1]])
    states = account.states
    out = []
    for c in sorted(seen):
        st = states.get(c)
        if c in account.ids and (st is None or st.bloom is None or st.level is None or st.max_bloom is None):
            out.append(c)
    if job.only_blooms is not None:
        out = [c for c in out if c in job.only_blooms]
    return out


def blooms_for(account: Any, bases: dict, job: Job) -> list[str]:
    """Owned cards below their maximum bloom (both known, as the domain resolves them) that play
    in a base top-50 team of any objective: the 5-stars first, each group by id. A cap counts for
    each objective apart, so the blooms tried on one are the same whichever others are asked for with
    it; the charts of a Rating are one objective."""
    if not job.blooms or job.base != "account":
        return []
    states = account.states

    def open_(c: str) -> bool:
        st = states.get(c)
        return (
            c in account.ids
            and st is not None
            and st.bloom is not None
            and st.max_bloom is not None
            and st.bloom < st.max_bloom
        )

    def order(cards: Iterable[str]) -> list[str]:
        return sorted(cards, key=lambda c: ("-5-" not in c, c))

    rating = any("holomem" in o for o in job.objectives)
    played = [{c for r in b["rows"] for c in (r[0], *r[1])} for b in bases.values()]
    out: set[str] = set()
    for seen in [set().union(*played)] if rating else played:
        mine = order(c for c in seen if open_(c) and (job.only_blooms is None or c in job.only_blooms))
        out.update(mine[: job.blooms_cap] if job.blooms_cap else mine)
    return order(out)


# --------------------------------------------------------------------------- the run


class UpgradeEngine(od.Engine):
    deals: dict
    clears: int | None = None
    proposal_seeds: dict | None = None

    def _within_materials_steps(
        self, a: Any, ranking: list, leaders: list, pool: list, song: str, *args: Any, **kwargs: Any
    ) -> Any:
        """Retain the unplanned search head without changing what the Optimizer plans."""
        if self.proposal_seeds is not None and song:
            key = (song, self.difficulty)
            if len(ranking) > len(self.proposal_seeds.get(key, [])):
                self.proposal_seeds[key] = [
                    [leaders[l].id, sorted(pool[i].id for i in s), float(v)] for v, l, s in ranking[:120]
                ]
        return super()._within_materials_steps(a, ranking, leaders, pool, song, *args, **kwargs)

    def planned_every(self, leader: str, members: list, objective: str, cancel: threading.Event) -> tuple:
        """One wallet purchase and common setup, served on the best chart of each song."""
        import materials_plan  # noqa: PLC0415

        ids = set(members)
        order = tuple(c.id for c in self.reps if c.id in ids)
        if len(order) != len(members):
            raise ValueError("the proposed roster is unavailable in the planner")
        opts = self._judged_opts(self.assumptions, objective, ())
        tasks = [(0, leader, order, opts, self._common_sample())]
        got = list(
            materials_plan.dispatch(self.pool, tasks, cancel, task=materials_plan.pool_and_score, settle=True)
        )
        if cancel.is_set():
            raise Cancelled
        _, mean, board, reason, _ = got[0]
        if mean is None:
            raise ValueError(reason)
        row = dict(
            leader=leader, leader_name=self.by_id[leader].member, members=order, best=mean, common_board=board
        )
        self._fill_general([row], objective, self.clears, False, self.assumptions, cancel)
        self.last_board = board
        score = row["song_max" if objective == "max" else "best"]
        return float(score), {**board["bench_slots"], **detail.slots(board["team"])}

    def on_board(self, obj: dict, roster: list, board: Any, cancel: threading.Event) -> float:
        """Serve the original purchase again with this account's Power-Up."""
        leader, members = roster
        order = tuple(c.id for c in self.reps if c.id in members)
        objective = obj["objective"]
        maximum = objective == "max"
        if obj["song"]:
            team = team_of(self, leader, order)
            assert team is not None
            scores = self.pool.batch_both(
                [team], [(self.index[obj["song"]],)], [0], [board], max_order=maximum
            )
            return scores[0][int(maximum)]
        row = dict(leader=leader, members=order, common_board=board)
        table = self._song_figures([row], objective, cancel)[0]
        if self.clears:
            others, there, _ = self._others_on([row], [table], objective, self.clears, cancel)
            self._play_best(table, others, there[0], int(maximum))
        return float(od.song_table.means(table)[int(maximum)])

    def _other_charts(self, clears: int) -> Any:
        # A concurrent variant temporarily installs a compact context writer for its
        # own pool. An alternate-chart pool always needs its own complete context.
        with _POOL_LOCK:
            return super()._other_charts(clears)

    def _judged_opts(self, a: Any, *args: Any, **kwargs: Any) -> dict:
        """On an engine with the points of a rank every plan is made with them, whatever options it
        is asked under."""
        mine = self.assumptions
        if isinstance(mine, Ranked) and not isinstance(a, Ranked):
            a = ranked(a, dict(mine.grants))
        return super()._judged_opts(a, *args, **kwargs)


def build(
    diff: str, assumptions: Any = None, *, clears: int | None = None, workers: int | None = None
) -> Any:
    cap = songs.parse_max_level({"max_level": clears}) if clears else None
    eng = UpgradeEngine(
        "account",
        diff,
        workers=workers or basis.web_workers(),
        play=("mobile", False),
        assumptions=assumptions,
        max_level=cap,
    )
    eng.clears = clears
    eng.deals = {}
    # each engine is of an account of its own: no other one's teams beside its searches'
    eng.served = search_steps.ServedTeams()
    return eng


def projected_bench(ctx: Any, characters: set[str]) -> Any:
    """Rebuild off-team greens on the account reference at the projected grants.

    The same idle board is available to every roster. A song can specialize its
    singers further. Keep the captured donor only where the socket is still open.
    """
    helper = pr.RefinePool(ctx, workers=1)
    cache = pr.new_plan_cache(ctx, helper._by_id)
    bench = dict(ctx.bench_characters or {})
    sockets = dict(ctx.bench_sockets or {})
    cards = {ranks.character(c.id): c for c in ctx.cards if c.id.startswith("card-")}
    changed = {}
    for cid in sorted(characters & cards.keys()):
        card = cards[cid]
        tree = helper._tree_for(card)
        if tree is None:
            continue
        plan = cache.plan_for(
            card,
            board_plan.PLAN_ROLE_BENCH,
            helper._budget_for(card),
            False,
            tree=tree,
            node_effect_ids=ctx.node_effect_ids,
            skilltree=ctx.skilltree,
        )
        rows = []
        for node in sorted(plan.selected):
            effect = board_plan._effect_string_for(ctx.skilltree, node, cid, ctx.node_effect_ids)
            if effect:
                rows.append(dict(node=node, effects=[effect], connect_multiplier=1.0))
        changed[ctx.name_by_chr[cid]] = rows
        held = sockets.get(cid, {})
        sockets[cid] = {
            node: held.get(node)
            for node in sorted({"S-001", *(n for n in plan.selected if n.startswith("S-"))})
        }
    bench.update(
        board_plan.bench_with_placements(
            changed, ctx.name_by_chr, ctx.skilltree, ctx.connect_cards or {}, sockets
        )
    )
    return replace(ctx, bench_characters=bench, bench_sockets=sockets)


def set_budget(eng: Any, account: Account, change: tuple[str, str] | None = None) -> None:
    projection = account.ranks
    if projection is None or projection.mode == "mine" or eng.pool.ctx.flat_budget is not None:
        return
    ctx = eng.pool.ctx
    if projection.mode == "all50":
        ctx = replace(ctx, flat_budget=li.maxed_budget())
    else:
        if not projection.base:
            return
        ctx = replace(ctx, granted=projection.grants(ctx.granted, change, account.states))
        if eng.assumptions is not None:
            eng.assumptions = ranked(eng.assumptions, ctx.granted)
    if eng.assumptions is None:
        ctx = projected_bench(ctx, set(ctx.name_by_chr))
    _replace_budget(eng, ctx)


def _replace_budget(eng: Any, ctx: Any) -> None:
    old = eng.pool
    # The wallet plan buys the whole bench jointly with the team's boards. A budget is in no file: a
    # plan made with it is shared (`RefineContext.made_from`) only when its options state the budget.
    stated = isinstance(getattr(eng, "assumptions", None), Ranked)
    ctx = replace(ctx, plan_singer_bench=True, made_from=ctx.made_from if stated else None)
    eng.pool = pr.RefinePool(ctx, workers=eng.workers, shared=old.shared, leased=False).__enter__()
    old.close()
    eng.built = dict(eng.built, ctx=ctx, granted=ctx.granted)


def recycle_workers() -> None:
    """Replace the shared pool's worker processes now (nothing runs on them between chunks):
    `SharedPool._checkpoint` with its memory test answered yes. The next task starts new ones,
    which load the contexts again from their files."""
    for shared in list(od._SHARED.values()):
        test = shared._should_recycle
        shared._should_recycle = lambda _sizes: True  # type: ignore[method-assign,assignment]
        try:
            shared._checkpoint()
        finally:
            shared._should_recycle = test  # type: ignore[method-assign]


def prepare_process(settings: Settings) -> None:
    """Before any engine starts its workers: their settings (`upgrades.workers`), through the
    shared pool's initializer and the environment the workers inherit."""
    os.environ[workers.INTERN_IDENTITY] = "1"
    if settings.gc_every > 1:
        os.environ[workers.GC_EVERY] = str(int(settings.gc_every))
    pr._init_shared = workers.init_shared
    pr._init_image_worker = workers.init_image_worker


def _quote(e: Any, a: Any, ask: tuple, cancel: threading.Event) -> tuple:
    """Price a roster and carry its actual deal back from the same process."""
    leader, members, obj = ask
    if obj["song"]:
        value = e.served_value(obj["song"], leader, members, a, obj["objective"], cancel=cancel)
        if value is None or not isinstance(e, UpgradeEngine):
            return value, None, None
    else:
        value, deal = e.planned_every(leader, members, obj["objective"], cancel)
    team = team_of(e, leader, members)
    assert team is not None
    if obj["song"]:
        deal = detail.song_deal(e, obj, team, value, planned=True)
    return value, deal, detail.focus(team, e.pool.ctx.cfg.run_state)


def _base_quote(e: Any, a: Any, ask: tuple, cancel: threading.Event) -> tuple:
    """Return the original purchase for its Power-Up replay in the parent."""
    value, deal, focus = _quote(e, a, ask, cancel)
    if deal is None:
        return value, deal, focus, None
    leader, members, obj = ask
    if not obj["song"]:
        return value, deal, focus, e.last_board
    order = [c.id for c in e.reps if c.id in members]
    held = e.served_plan(e.index[obj["song"]], leader, order, a, obj["objective"])
    if held is None:
        raise ValueError("the original board could not be retained")
    return value, deal, focus, held[:2]


@dataclass
class PlanBatch:
    diff: str
    assumptions: Any
    clears: int | None
    document: bytes
    grants: dict
    asks: dict = field(default_factory=dict)
    original: bytes = b""
    capture: bool = False
    replay: Any = None
    opening: bool = False

    def add(self, obj: dict, roster: list) -> tuple:
        leader, members = roster
        key = (obj["key"], leader, tuple(members))
        self.asks[key] = (leader, members, obj)
        return key


def stamp_with(made_from: tuple | None, was: bytes, now: bytes) -> tuple | None:
    """What the account's files said (`made_from`, digests of each) had the collection been `now`
    where it was `was`. The other files stay as the base read them: once one of them is written
    again, the stamp is no longer the files' and a plan made on it is not shared."""
    if made_from is None:
        return None
    before, after = content_stamp.of_bytes(was), content_stamp.of_bytes(now)
    return tuple(after if x == before else x for x in made_from)


_worker_leaf: tuple[tuple, Any, Account] | None = None


def _wallet_view(batch: PlanBatch) -> Any:
    """One template per process and private run. Only Mine's card levers and
    captured bench are shared. Each question gets its own optimizer caches,
    resolved account, representative pool, donor levels and point budget.
    """
    global _worker_leaf
    key = (li.COLLECTION_PATH, batch.original, batch.diff, batch.assumptions, batch.clears)
    if _worker_leaf is None or _worker_leaf[0] != key:
        if _worker_leaf is not None:
            _worker_leaf[1].close()
            _worker_leaf = None
        li.COLLECTION_PATH.write_bytes(batch.original)
        account = Account(card_levers(batch.assumptions))
        base = build(batch.diff, batch.assumptions, clears=batch.clears, workers=1)
        _worker_leaf = key, base, account
    _, base, account = _worker_leaf
    li.COLLECTION_PATH.write_bytes(batch.document)
    made_from = stamp_with(base.pool.ctx.made_from, batch.original, batch.document)
    return account.view(base, None, planning=json.loads(batch.document), made_from=made_from)


def _price(batch: PlanBatch, cancel: threading.Event, local: bool = False) -> dict:
    if local and batch.original:
        e = _wallet_view(batch)
    else:
        li.COLLECTION_PATH.write_bytes(batch.document)
        opts: dict = {"workers": 1} if local else {}
        if batch.clears is not None:
            opts["clears"] = batch.clears
        e = build(batch.diff, batch.assumptions, **opts)
    try:
        if batch.grants:
            ctx = replace(e.pool.ctx, granted={**e.pool.ctx.granted, **batch.grants})
            e.assumptions = ranked(batch.assumptions, ctx.granted)
            _replace_budget(e, ctx)
        if batch.replay is not None:
            (entry,) = batch.asks.items()
            token, (leader, members, obj) = entry
            score, deal, _ = _quote(e, batch.assumptions, (leader, members, obj), cancel)
            fixed = e.on_board(obj, [leader, members], batch.replay, cancel)
            return {token: (score, deal, fixed)}
        if batch.opening:
            from upgrades.shortlist import opening_quote  # noqa: PLC0415

            return {key: opening_quote(e, batch.assumptions, ask, cancel) for key, ask in batch.asks.items()}
        quote = _base_quote if batch.capture else _quote
        return {key: quote(e, batch.assumptions, ask, cancel) for key, ask in batch.asks.items()}
    finally:
        e.close()


def price_batch(batch: PlanBatch, folder: Path) -> dict:
    """A shared server worker runs one single-process engine on its own private file.

    The planner and its stamps read paths.STATE, the leaf also holds its resolved
    filename. Restore both before accepting any other kind of task in this worker.
    """
    from hbweb import router  # noqa: PLC0415

    original = paths.STATE, li.COLLECTION_PATH
    try:
        state = folder / str(os.getpid())
        state.mkdir(parents=True, exist_ok=True)
        paths.STATE, li.COLLECTION_PATH = state, state / "collection.json"
        router._enable_kernels()
        return _price(batch, threading.Event(), local=True)
    finally:
        paths.STATE, li.COLLECTION_PATH = original


@dataclass(frozen=True, order=True)
class SongOrder:
    """Hints for the waiting list only. They never change nominations or scores."""

    singer: bool
    starting: bool
    aligned: bool
    bloom: bool
    strength: int
    appearances: int

    def priority(self, base: dict, scr: dict, name: str) -> float:
        # A fixed Power-Up floor hides close calls. Compare the playing teams
        # themselves and allow some room for a different allocation of boards.
        card = name.split(":", 1)[1]
        value = max(base["screen_values"])
        leader = base["rows"][0][0]
        margin = 0.02
        if self.bloom:
            # Even a worse unchanged team can reflect a reshuffle of donors.
            margin = 0.04 if dict(scr["unchanged"])[0] < value else 0.01
        best = 0.0
        for score, _, _, lead, members in report.contenders(name, base, scr, True):
            weight = score / value
            if self.singer and lead == card:
                weight += 0.03
            elif self.aligned and lead == leader and card in members:
                weight += margin
            best = max(best, weight)
        return best


def song_queue(
    catalog: tuple[Card, ...], singers: set[str], rows: list, changes: list[tuple[str, str]]
) -> dict[tuple[str, str], SongOrder]:
    """Bring potential leaders and replacements for the current lineup to the screen early."""
    cards = {c.id: c for c in catalog}
    leader, members = rows[0][:2]
    costume = cards[leader].costume_skill
    attr = costume.effect_type if costume is not None else ""
    result = {}
    for kind, card in changes:
        stats = cards[card].stats
        strength = cards[card].stat(attr) if attr in ("performance", "sense", "technique") else 0
        result[kind, card] = SongOrder(
            kind == "new" and ranks.character(card) in singers,
            card in members,
            strength == max(stats.performance, stats.sense, stats.technique),
            kind == "bloom",
            strength,
            sum(card in row[1] for row in rows),
        )
    return result


def plan_priority(name: str, items: list, rec: dict) -> float:
    """Order work by the sum of the screen's positive deltas, before any wallet claims."""
    total = 0.0
    for obj, _teams in items:
        key = obj["key"]
        b = rec["bases"][key]
        scr = rec["variants"][name]["objectives"][key]
        side = scr["unchanged" if obj["song"] else "common_unchanged"]
        values = b["screen_values" if obj["song"] else "common_values"]
        priced = report.contenders(name, b, scr, bool(obj["song"]))
        best = max(dict(side)[0], priced[0][0] if priced else 0)
        total += max(0.0, best / max(values) - 1)
    return total


def unchanged_bloom(account: Account, card: str, roster: list) -> bool:
    """On a fixed team an off-team bloom can only change a donor or account bonuses.

    Exclude even other cards of the same performer (pool dominance). The caller
    checks the point grants separately. Physical donor IDs stay identical.
    """
    if any(ranks.character(c) == ranks.character(card) for c in (roster[0], *roster[1])):
        return False
    state = account.states[card]
    if state.bloom is None:
        return False
    rarity = card.split("-")[2]
    return (
        connect_bonus_level(state.bloom, rarity) == connect_bonus_level(state.bloom + 1, rarity)
        # Only the resolved bonus matters. The bloomed document freezes a
        # derived Power-Up, so its metadata can differ from the original's.
        and account.base_power_up() == account.inputs(("bloom", card))[2].power_up_permyriad
    )


class Run:
    """One run of the engine: `doc` holds the raw figures, rewritten as they come.

    `emit(event)` receives progress events; `cancel` stops the run between variants (and the
    base searches)."""

    _overlap = False

    def __init__(
        self,
        job: Job,
        work: Path,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel: threading.Event | None = None,
        prior: dict | None = None,
        held: dict | None = None,
    ) -> None:
        self.job = job
        # (difficulty, objective key) -> that objective's slice of an earlier run (`slice_of`)
        self.held = held or {}
        self.work = work
        self._planned_bases: dict[str, optimizer.Answer] = {}
        self.proposal_seeds: dict | None = None
        self.emit = emit or (lambda _event: None)
        self._emit_lock = threading.Lock()
        self.cancel = cancel or threading.Event()
        self.assumptions = screen_assumptions(job.base)
        self.account = Account(card_levers(self.assumptions))
        self.ranks = ranks.Ranks("all50" if job.base == "maxed" else job.rank)
        self.account.ranks = self.ranks
        if self.ranks.mode == "reachable":
            os.environ["HB_UPGRADES_PROJECTED"] = "1"
            workers.install_budgets()
        self.representatives: dict[str, str] = {}
        for cid in sorted(self.account.ids):
            self.representatives.setdefault(ranks.character(cid), cid)
        # the time left, from this run's stage times and, before a stage is timed, `prior`'s
        # (`eta.prior_of` of the last kept run of this base); a held objective is no work left (the
        # pairs a held slice lacks, a few blooms, are not counted)
        self.prior = prior or {}
        todo = [o for o in job.objectives if (o["difficulty"], o["key"]) not in self.held]
        self.eta = eta.Eta(
            todo,
            job.difficulties,
            prior=self.prior,
            plan=job.settings.plan and plan_assumptions(job.base).replan,
        )
        self._lock = threading.Lock()
        self.doc: dict = {
            "base": job.base,
            "focus": job.focus,
            "rank_warning": self.ranks.warning,
            "rank": self.ranks.base,
            "difficulties": {},
            "fixed_power_up": not isinstance(
                (self.account.doc.get("player") or {}).get("power_up_permyriad", "auto"), str
            ),
            "native": True,
            "catalogue_skipped": sorted(self.account.skipped.cards),
            # Whether the screen needs a materials plan: on `maxed` the materials are
            # unlimited, the screen already scores every team on its best boards, and the plan has
            # nothing to confirm (`Assumptions.replan`)
            "leader_plan": plan_assumptions(job.base).replan,
        }
        self.done = 0
        self.total = 0

    def _check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled

    def _start_screen(self, diff: str, n: int) -> None:
        """The screen of `n` variants begins: its count and its clock. The clock starts here, not
        at the first variant done: the screen's rate is the time since now over the variants done,
        and from the first variant's own event it would read about 0 s for all of them."""
        with self._lock:
            self.eta.screen_total(n)
        self._progress("screen", diff)

    def _progress(self, stage: str, diff: str, **extra: Any) -> None:
        with self._lock:
            self.eta.at(stage, diff)
            # before its count is known, a difficulty screens the new cards and as many blooms as
            # the last run of this base did
            blooms = self.prior.get("blooms_n", 0) if self.job.blooms and self.job.base == "account" else 0
            left = self.eta.left(new_variants=len(self.job.new) + blooms)
        self.emit(
            {
                "type": "progress",
                "stage": stage,
                "difficulty": diff,
                "done": extra["plan_done"] if stage == "plan" else self.done,
                "total": extra["plan_total"] if stage == "plan" else self.total,
                "eta_s": None if left is None else round(left, 1),
                **extra,
            }
        )

    def run(self) -> dict:
        if self.job.shortlist:
            from upgrades.shortlist import Shortlist  # noqa: PLC0415

            return Shortlist(self).calculate()
        t0 = clock()
        groups = {d: [o for o in self.job.objectives if o["difficulty"] == d] for d in self.job.difficulties}
        if "holomem" in self.job.objectives[0]:
            # The same action must be priced on every chart, even when a bloom
            # is nominated only by a different difficulty.
            streams = [self._difficulty(diff, objs) for diff, objs in groups.items()]
            try:
                all_bases = {k: v for stream in streams for k, v in next(stream).items()}
                for stream in streams:
                    self._check()
                    stream.send(all_bases)
                for stream in streams:
                    self._check()
                    next(stream, None)
            finally:
                for stream in streams:
                    stream.close()
        else:
            for diff, objs in groups.items():
                self._check()
                self.run_difficulty(diff, objs)
        self._check()
        self._verify_head()
        obj = self.job.objectives[0]
        if (
            len(self.job.objectives) == 1
            and obj["song"]
            and "holomem" not in obj
            and self.job.base == "account"
            and not self.job.team
            and self.job.settings.plan
            and not self.held
        ):
            self._check()
            self._today(obj, self.doc["difficulties"][obj["difficulty"]]["times"])
        self._check()  # asked while the last step finished: no result
        self.doc["seconds"] = clock() - t0
        return self.doc

    def _today(self, obj: dict, times: dict) -> None:
        """Search on the captured boards without purchases: no action is measured against it."""
        diff = obj["difficulty"]
        started = clock()
        try:
            assumptions = od.parse_assumptions({"boards": "as_is"})
            eng = build(diff, assumptions)
            try:
                rows, _ = search(eng, obj["song"], obj["objective"], self.cancel, assumptions)
                if rows:
                    self.doc["today_points"] = rows[0][2]
            finally:
                eng.close()
        except (Cancelled, od.Cancelled):
            raise Cancelled from None
        except Exception as exc:  # noqa: BLE001 -- this comparison is independent of the action prices
            times["today_error"] = f"{type(exc).__name__}: {exc}"
        times["today_s"] = clock() - started

    def _verify_head(self) -> None:
        """Check the leading actions with the unconstrained search on the changed account.

        A search is not an upper bound. Keep a better served swap, including
        the revalued original lineup, when the free search misses that team.
        """
        job = self.job
        charts = job.objectives
        rating = "holomem" in charts[0]
        groups = [charts] if rating else [[o] for o in charts if self._planned(o)]
        for group in groups:
            if not self._planned(group[0]):
                continue
            started_head = None
            runs = 0
            while True:
                self._check()
                result = report.evaluate(self.doc, group, job.settings.threshold, self.account.doc)
                if job.rating_combine:
                    result = job.rating_combine(result)
                obj = next(iter(result["objectives"].values()), None)
                if not obj:
                    break
                candidates = [n for n, r in obj["actions"].items() if "gain_points" in r]
                candidates.sort(key=lambda n: -obj["actions"][n]["gain_points"])
                head = candidates[:5]
                todo = [n for n in head if obj["actions"][n].get("checked") != "full"]
                if not todo:
                    break
                if started_head is None:
                    started_head = clock()
                    self._progress(
                        "plan",
                        group[0]["difficulty"],
                        verification=True,
                        plan_done=len(head) - len(todo),
                        plan_total=len(head),
                        eta_s=None,
                    )
                name = todo[0]
                kind, card = name.split(":", 1)
                started = clock()
                try:
                    answers = self._wallet_search(group, (kind, card))
                except (Cancelled, od.Cancelled):
                    raise
                except Exception as exc:  # noqa: BLE001 -- preserve the other completed actions
                    for chart in group:
                        plan = self.doc["difficulties"][chart["difficulty"]]["plan"]
                        error = f"{type(exc).__name__}: {exc}"
                        plan.setdefault("failures", {}).setdefault(chart["key"], {})[name] = error
                        plan["cards"].setdefault("errors", {})[name] = error
                    continue
                runs += 1
                times = self.doc["difficulties"][group[0]["difficulty"]]["times"]
                times.setdefault("verification", {})[name] = clock() - started
                partial: dict = {}
                for chart in group:
                    key, diff = chart["key"], chart["difficulty"]
                    rec = self.doc["difficulties"][diff]
                    variant = rec["variants"][name]
                    scr = variant["objectives"][key]
                    answer = answers[key]
                    winner = answer.rows[0]
                    scr["full"] = winner
                    if winner[2] > max(r[2] for r in rec["plan"]["cards"][key][name]):
                        lead, members = winner[:2]
                        scr.setdefault("plan_details", {})[detail.key(lead, members)] = dict(
                            focus=answer.focus,
                            connect=detail.placement_ids(
                                card,
                                [lead, *members],
                                answer.deal,
                                rec["bases"][key]["plan_deal"],
                                self.representatives,
                            ),
                        )
                    partial[diff] = dict(rec, variants={name: variant})
                update = report.evaluate(
                    dict(self.doc, difficulties=partial), group, job.settings.threshold, self.account.doc
                )
                self._progress(
                    "plan",
                    group[0]["difficulty"],
                    card=name,
                    confirmed=update,
                    verification=True,
                    plan_done=len(head) - len(todo) + 1,
                    plan_total=len(head),
                    eta_s=round((clock() - started_head) * (len(todo) - 1) / runs, 1),
                )

    def grants(self, change: tuple[str, str] | None = None) -> dict[str, int]:
        """The board points a plan is asked with in place of the account's, before or after an action:
        none but at a reachable rank, which an action can raise for its own holomem."""
        if self.job.rank != "reachable":
            return {}
        if change is None:
            return {c: v["points_before"] for c, v in self.ranks.base.items()}
        after = self.ranks.for_action(change, self.account.states)
        return {c: v["points_after"] for c, v in after.items()}

    def raised(self, change: tuple[str, str]) -> bool:
        """Whether the action takes its holomem to a higher rank than she would reach without it."""
        if self.job.rank != "reachable":
            return False
        after = self.ranks.for_action(change, self.account.states)
        return any(v["points_before"] != v["points_after"] for v in after.values())

    def _wallet_search(self, objs: list[dict], change: tuple[str, str] | None = None) -> dict:
        """A fresh Optimizer search of this private collection, including its material limits."""
        a = assumptions_at(self.job.base, self.job.rank)
        original = li.COLLECTION_PATH.read_bytes()

        def engine_for(diff: str) -> Any:
            cap = None if objs[0]["song"] else self.job.max_level or songs.MAX_LEVEL_CAP
            eng = build(diff, a, clears=cap)
            eng.proposal_seeds = self.proposal_seeds
            set_budget(eng, self.account, change)
            return eng

        try:
            if change is not None:
                li.COLLECTION_PATH.write_bytes(json.dumps(self.account.document(change)).encode())
            if "holomem" in objs[0]:
                return optimizer.rating(
                    objs,
                    engine_for,
                    self.cancel,
                    lambda c: self._progress("base", c["difficulty"], chart=c) if change is None else None,
                )
            (obj,) = objs
            eng = engine_for(obj["difficulty"])
            try:
                return {obj["key"]: optimizer.search(eng, obj, self.cancel)}
            finally:
                eng.close()
        finally:
            if change is not None:
                li.COLLECTION_PATH.write_bytes(original)

    def _planned(self, obj: dict) -> bool:
        return bool(
            self.job.settings.plan
            and self.doc["leader_plan"]
            and not self.job.team
            and (obj["song"] or obj["key"].startswith("every/"))
        )

    def _engine(self, diff: str, rec: dict, every: bool) -> Any:
        """The base engine of `diff`, and what the result records of it."""
        self._progress("build", diff)
        t0 = clock()
        eng = build(
            diff, self.assumptions, clears=(self.job.max_level or songs.MAX_LEVEL_CAP) if every else None
        )
        set_budget(eng, self.account)
        ctx = eng.pool.ctx
        rec["engine_s"] = rec["times"]["build_s"] = rec.get("engine_s", 0.0) + (clock() - t0)
        self.eta.built(rec["engine_s"])
        rec["power_up"] = ctx.cfg.account.power_up_permyriad
        rec["seed"] = seed_doc(ctx)
        rec["connect_n"] = len(ctx.connect_cards or {})
        rec["reps_n"] = len(eng.reps)
        v0 = self.account.view(eng, None)
        rec["base_view_same"] = bool(
            v0.pool.ctx.cfg.account == ctx.cfg.account
            and list((v0.pool.ctx.connect_cards or {}).items()) == list((ctx.connect_cards or {}).items())
            and v0.pool.ctx.plan_cache_seed == ctx.plan_cache_seed
            and [c.id for c in v0.reps] == [c.id for c in eng.reps]
        )
        v0.close()
        return eng

    def run_difficulty(self, diff: str, objs: list[dict]) -> None:
        for _ in self._difficulty(diff, objs):
            pass

    def _difficulty(self, diff: str, objs: list[dict]) -> Any:
        """One difficulty: the base searches, the screen of every variant and the plans. What a
        held slice of an objective (`slice_of`) already has is taken from it: its base, its
        variants, its Power-Up control and its plan answers; the engine is built only when
        something is left to compute."""
        job, st = self.job, self.job.settings
        rec = self.doc["difficulties"].setdefault(diff, {})
        held = {o["key"]: self.held[(diff, o["key"])] for o in objs if (diff, o["key"]) in self.held}
        rec["held"] = [o["key"] for o in objs if o["key"] in held]
        times = rec["times"] = eta.times_of({"times": {"base_s": {}}}, objs)
        bases = rec.setdefault("bases", {})
        for key, sl in held.items():
            bases[key] = sl["base"]
        engines: dict[bool, Any] = {}

        def engine_for(obj: dict) -> Any:
            every = obj["key"].startswith("every/")
            if every not in engines:
                engines[every] = self._engine(diff, rec, every)
            return engines[every]

        try:
            for obj in objs:
                key = obj["key"]
                if key in bases:
                    continue
                self._check()
                eng = engine_for(obj)
                self._progress("base", diff, objective=key)
                t_base = clock()
                answer = None
                if self._planned(obj):
                    if key not in self._planned_bases:
                        group = job.objectives if "holomem" in obj else [obj]
                        self._planned_bases.update(self._wallet_search(group))
                    answer = self._planned_bases[key]
                    rows, secs = answer.rows, clock() - t_base
                else:
                    rows, secs = search(
                        eng,
                        obj["song"],
                        obj["objective"],
                        self.cancel,
                        self.assumptions,
                        self._team_filters(eng, rec),
                    )
                if not rows:
                    raise ValueError(f"No teams for {key}")
                starting = None
                if job.team and (obj["song"] or key.startswith("every/")):
                    starting = rows[0][:2]
                    rows = [[*starting, rows[0][2]]]
                teams = [team_of(eng, r[0], r[1]) for r in rows]
                vals = python_score(eng, obj["song"], obj["objective"], [t for t in teams if t is not None])
                b: dict = {"rows": rows, "search_s": secs, "screen_values": vals, "first": 0}
                if answer is not None:
                    b.update(
                        plan_best=rows[0][2],
                        plan_team=rows[0][:2],
                        plan_deal=answer.deal,
                        plan_focus=answer.focus,
                    )
                if not obj["song"]:
                    # the served #1 is the best on its common setup; the head of the order values
                    # is re-scored on the common setup in every variant (the unchanged side)
                    by_order = sorted(range(len(vals)), key=lambda i: -vals[i])
                    head = sorted(set([0, *range(min(st.general_head, len(rows)))]) | set(by_order[:3]))
                    b["common_head"] = head
                    b["common_values"] = common(eng, obj["objective"], [teams[i] for i in head])
                if obj["song"]:
                    assert teams[0] is not None
                    b["deal"] = detail.song_deal(eng, obj, teams[0], vals[0])
                else:
                    b["deal"] = eng.deals[detail.key(rows[0][0], rows[0][1])]
                    if eng.clears:
                        b["songs"] = len(eng.charts)
                if not self.doc["leader_plan"]:
                    b["unlimited"] = True
                if starting:
                    b["starting"] = starting
                    b["locks"] = self._locks(rec)
                    b["formations"] = myteam.formations(starting, b["locks"])
                    if not self.doc["leader_plan"] or not st.plan:
                        self._free_base(eng, obj, b)
                bases[key] = b
                times["base_s"][key] = clock() - t_base
                with self._lock:
                    self.eta.base_done(obj, times["base_s"][key])
            nominations = (yield bases) or bases
            variants, rec["not_evaluable"] = scorable(
                self.account,
                [("new", c) for c in job.new]
                + [("bloom", c) for c in blooms_for(self.account, nominations, job)]
                + [("bloom", c) for c in blooms_undetermined(self.account, nominations, job)],
            )
            # the common Power-Up: the bonuses of the account plus one new 5-star, nothing else
            control = next((c for kind, c in variants if kind == "new"), None)
            rec["pu_control_card"] = control
            rec["pu_control"] = {}
            for key, sl in held.items():
                pc = sl.get("pu_control")
                if control is not None and pc and pc[0] == control:
                    rec["pu_control"][key] = pc[1]
            pu_todo = [o for o in objs if o["key"] not in rec["pu_control"]] if control is not None else []
            # per variant, the objectives no held slice has it for
            todo = []
            for change in variants:
                name = f"{change[0]}:{change[1]}"
                need = [o for o in objs if name not in (held.get(o["key"]) or {}).get("variants", {})]
                if need:
                    todo.append((change, need))
            for _change, needed in todo:
                for obj in needed:
                    engine_for(obj)
            if not engines and not pu_todo:
                rec.update(next(iter(held.values()))["difficulty"])
            if control is not None:
                bonuses = self.account.inputs(("new", control))[2]
                rec["power_up_with_one"] = bonuses.power_up_permyriad
            if pu_todo:
                for obj in pu_todo:
                    vp = self.account.view(engine_for(obj), None, account=bonuses)
                    b = bases[obj["key"]]
                    t = team_of(vp, b["rows"][0][0], b["rows"][0][1])
                    rec["pu_control"][obj["key"]] = (
                        python_score(vp, obj["song"], obj["objective"], [t])[0]
                        if obj["song"]
                        else common(vp, obj["objective"], [t])[0]
                    )
                    vp.close()
            rec["pu_control"] = {
                o["key"]: rec["pu_control"][o["key"]] for o in objs if o["key"] in rec["pu_control"]
            }
            rec["blooms"] = [c for kind, c in variants if kind == "bloom"]
            changes = self.doc.setdefault("bloom_changes", {})
            for c in rec["blooms"]:
                changes[c] = bloom_change(self.account, c)
            res = rec.setdefault("variants", {})
            for change in variants:
                res[f"{change[0]}:{change[1]}"] = held_variant(f"{change[0]}:{change[1]}", objs, held)
            self.total += len(todo)
            self._start_screen(diff, len(todo))
            t_screen = clock()
            if todo:
                ahead = self._screen_all(diff, engines, bases, todo, res, objs)
                if ahead:
                    held.update(ahead)
            times["screen_s"] = clock() - t_screen
        finally:
            for eng in engines.values():
                eng.close()
        if "holomem" in objs[0]:
            # Finish every chart's screen before pricing the aggregate rating head.
            yield {}
        if st.plan and self.doc.get("leader_plan", True):
            rec["confirm"] = leader_picks(res, bases, objs, st)
            for key in rec["confirm"]:
                bases[key]["wallet"] = True
            try:
                t_plan = clock()
                times["plan_engines"] = self.confirm_plan(diff, objs, held)
                times["plan_s"] = clock() - t_plan
            except (Cancelled, od.Cancelled):
                raise Cancelled from None
            except Exception as exc:  # noqa: BLE001 -- the failed plan is reported, with no screen fallback
                rec.setdefault("plan", {})["error"] = f"{type(exc).__name__}: {exc}"
                rec["plan"]["trace"] = traceback.format_exc()[-2000:]

    def _details(self, eng: Any, v: Any, obj: dict, change: tuple[str, str], base: dict, scr: dict) -> None:
        kind, card = change
        rows = base["rows"]
        song = obj["song"]
        side = scr["unchanged" if song else "common_unchanged"]
        swaps = scr["best_swaps" if song else "common_swaps"]
        without, candidates = report.candidates(kind, card, rows, side, swaps)
        b = max(base["screen_values" if song else "common_values"])
        # A leader on a song can give way to the best member or the original team.
        # Save those alternatives before closing the view and its common setups.
        selected = [(rows[0][0], rows[0][1], dict(side)[0])]
        for slot in ("", "M") if song else ("",):
            best = report.best(candidates, slot)
            if best and report.team_part(best[0], without, b):
                selected.append((best[3], best[4], best[0]))
        details = scr["details"] = {}
        for leader, members, score in selected:
            key = detail.key(leader, members)
            if key in details:
                continue
            team = team_of(v, leader, members)
            assert team is not None
            deal = detail.song_deal(v, obj, team, score) if song else v.deals[key]
            details[key] = dict(
                focus=detail.focus(team, v.pool.ctx.cfg.run_state),
                connect=detail.placement(card, team, deal, base["deal"], self.representatives),
            )
        if self.ranks.mode == "reachable":
            cid = ranks.character(card)
            rank = self.ranks.for_action(change, self.account.states).get(cid)
            if rank:
                scr["rank"] = {cid: rank}
            if v.pool.ctx.granted != eng.pool.ctx.granted:
                # The account control includes Power-Up and the new point grant, but no
                # new donor or upgraded skill. Its difference from the PU control is rank.
                vp = self.account.view(eng, change, account=v.pool.ctx.cfg.account)
                try:
                    first = team_of(vp, *rows[0][:2])
                    scr["points_control"] = (
                        python_score(vp, song, obj["objective"], [first])[0]
                        if song
                        else common(vp, obj["objective"], [first])[0]
                    )
                finally:
                    vp.close()

    def _free_base(self, eng: Any, obj: dict, b: dict) -> None:
        """On the unlimited basis the ordinary screen already uses the served boards."""
        teams = [team_of(eng, *t) for t in b["formations"]]
        values = (
            python_score(eng, obj["song"], obj["objective"], teams)
            if obj["song"]
            else common(eng, obj["objective"], teams)
        )
        i = max(range(len(values)), key=values.__getitem__)
        b["given_score"] = values[0]
        b["rows"] = [[*b["formations"][i], values[i]]]
        if obj["song"]:
            b["screen_values"] = [values[i]]
            winner = teams[i]
            assert winner is not None
            b["deal"] = detail.song_deal(eng, obj, winner, values[i])
        else:
            b["common_values"] = [values[i]]
            b["screen_values"] = python_score(eng, "", obj["objective"], [teams[i]])
            b["deal"] = eng.deals[detail.key(*b["formations"][i])]

    def _team_filters(self, eng: Any, rec: dict) -> dict | None:
        """«My team»: the base search's filters on this engine's pool, with each team card the pool
        folds into an equal one replaced by it (`team.on_reps`, recorded in `rec["team"]`); the
        locks the screen keeps are those of that team. None without a team."""
        if "holomem" in self.job.objectives[0]:
            return {"leader_member": self.job.objectives[0]["leader_member"]}
        if self.job.team is None:
            return None
        if "team" not in rec:
            on, swapped = myteam.on_reps(self.job.team, eng.built.get("dominated") or ())
            rec["team"] = {"asked": self.job.team, "on_pool": on, "replaced": swapped}
        return myteam.filters(rec["team"]["on_pool"])

    def _locks(self, rec: dict) -> dict | None:
        return None if self.job.team is None else rec["team"]["on_pool"]

    def _head_plan(self, diff: str, obj: dict, rec: dict, held: dict) -> dict:
        """Price the current head in isolation, using the same planner as the final pass.

        The reader keeps its screen base. Only the private worker processes change the
        collection, including for the Power-Up replay. An interrupted quote is never held.
        """
        run = copy.copy(self)
        run._overlap = True
        run.eta = eta.Eta([obj], [diff])
        run.emit = lambda _event: None
        run.doc = dict(self.doc, difficulties={diff: rec})
        key = obj["key"]
        rec["confirm"] = leader_picks(rec["variants"], rec["bases"], [obj], self.job.settings)
        rec["bases"][key]["wallet"] = True
        run._confirm_selection(diff, [obj], held)
        rows = {}
        for name, variant in rec["variants"].items():
            if report.plan_error(rec["plan"], key, name):
                raise ValueError("the head plan needs a retry")
            partial = dict(run.doc, difficulties={diff: dict(rec, variants={name: variant})})
            rows[name] = report.evaluate(partial, [obj], self.job.settings.threshold, self.account.doc)
        return rows

    def _screen_all(
        self,
        diff: str,
        engines: dict[bool, Any],
        bases: dict,
        todo: list[tuple[tuple[str, str], list[dict]]],
        res: dict,
        order: list[dict],
    ) -> dict:
        """Each variant of `todo` screened on the objectives it lists; its figures join what
        `res` already holds of it (from held slices), in the order of the objectives `order`."""
        st = self.job.settings
        rec = self.doc["difficulties"][diff]
        for eng in engines.values():
            self._team_filters(eng, rec)  # every base held: the team's cards on this pool still
        screens = {k: Screen(eng, st, python_score, self._locks(rec)) for k, eng in engines.items()}

        def one(item: tuple[tuple[str, str], list[dict]]) -> dict:
            change, objs = item
            name = f"{change[0]}:{change[1]}"
            t1 = clock()
            if self.cancel.is_set():
                return {"error": "cancelled"}
            try:
                r: dict = {"objectives": {}, "seconds_by": {}}
                for is_every, eng in engines.items():
                    needed = [obj for obj in objs if obj["key"].startswith("every/") == is_every]
                    if not needed:
                        continue
                    v = self.account.view(eng, change)
                    v.acquire()
                    try:
                        r["power_up"] = v.pool.ctx.cfg.account.power_up_permyriad
                        for obj in needed:
                            key = obj["key"]
                            t_obj = clock()
                            scr = screens[is_every].run(v, obj, change[1], bases[key], new=change[0] == "new")
                            self._details(eng, v, obj, change, bases[key], scr)
                            r["objectives"][key] = scr
                            r["seconds_by"][key] = clock() - t_obj
                    finally:
                        v.release()
                        v.close()
                r["seconds"] = clock() - t1
            except (Cancelled, od.Cancelled):
                raise Cancelled from None
            except Exception as exc:  # noqa: BLE001 -- one bad card must not lose the run
                r = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]}
            with self._lock:
                self.done += 1
                self.eta.variant_done(r.get("seconds_by") or {})
            extra: dict = {}
            if "error" not in r:
                # The screen and its baseline have the same freedom. A wallet result
                # later replaces both, including a change to the original team.
                wallet = self.doc["leader_plan"] and st.plan
                screen_bases = {o["key"]: dict(bases[o["key"]], wallet=False) for o in objs}
                snapshot = dict(
                    self.doc,
                    leader_plan=False,
                    provisional=wallet,
                    difficulties={diff: dict(rec, bases=screen_bases, variants={name: r})},
                )
                extra["provisional" if wallet else "confirmed"] = report.evaluate(
                    snapshot, objs, st.threshold, self.account.doc
                )
            with self._emit_lock:
                self._progress("screen", diff, variant=name, card=name, **extra)
            return r

        # Get the leading holomem and the starting team's blooms on screen first.
        # Keep the canonical insertion order in res for the plan's stable tie breaks.
        if len(order) == 1:
            leader, members = bases[order[0]["key"]]["rows"][0][:2]
            todo = sorted(
                todo,
                key=lambda item: (
                    ranks.character(item[0][1]) != ranks.character(leader),
                    item[0][1] not in members,
                ),
            )
        conc = max(1, st.concurrency)
        every = st.recycle_every or len(todo) or 1
        later = diff != self.job.difficulties[0] and bool(st.recycle_every)
        # A cold single-song request can price the best action seen so far without
        # waiting for all variants. Reuse completed answers like a held slice.
        overlap = (
            len(self.job.objectives) == 1
            and order[0]["song"]
            and not self.held
            and not self.job.team
            and self.doc["leader_plan"]
            and rec.get("power_up_with_one") is not None
            and st.plan
            and st.plan_base > 1
            and len(bases[order[0]["key"]]["rows"]) > 1
            and len(todo) > 12
            and (basis.web_workers() or od.default_workers()) >= 8
        )
        obj = order[0]
        key = obj["key"]
        queue: dict[tuple[str, str], SongOrder] = {}
        if overlap:
            eng = engines[False]
            singers = set(eng.charts[eng.index[obj["song"]]].singers or ())
            queue = song_queue(
                self.account.catalog, singers, bases[key]["rows"], [change for change, _ in todo]
            )
            todo.sort(key=lambda item: queue[item[0]], reverse=True)
        priority: dict[str, float] = {}
        pending: Future | None = None
        active: dict = {}
        ready: dict = {}
        held: dict = {}
        offset = 0

        def collect() -> None:
            nonlocal pending, offset, overlap
            if pending is None:
                return
            try:
                rows = pending.result()
            except (Cancelled, od.Cancelled):
                raise Cancelled from None
            except Exception as exc:  # noqa: BLE001 -- retry in the ordinary pass
                rec["times"]["head_retry"] = f"{type(exc).__name__}: {exc}"
                overlap = False
                return
            finally:
                pending = None
            ready.update(active["variants"])
            plan = active["plan"]
            if not held:
                held[key] = dict(plan_base=plan["base"][key], plan_cards={}, head_focus=active["head_focus"])
            held[key]["head_base"] = active["bases"][key]
            held[key]["plan_cards"].update(plan["cards"][key])
            reused = active.get("times", {}).get("reused_names", {}).get(key, [])
            if reused:
                times = rec["times"]
                times.setdefault("reused_names", {}).setdefault(key, []).extend(reused)
                times["reused_controls"] = times.get("reused_controls", 0) + len(reused)
            for name, row in rows.items():
                offset += 1
                with self._emit_lock:
                    self._progress(
                        "screen", diff, card=name, confirmed=row, plan_done=offset, plan_total=len(todo)
                    )

        with ThreadPoolExecutor(1) as planner:
            for start in range(0, len(todo), every):
                self._check()
                chunk = todo[start : start + every]
                if start or later:
                    recycle_workers()
                with ThreadPoolExecutor(conc) as ex:
                    for (change, _objs), r in zip(chunk, ex.map(one, chunk), strict=True):
                        name = f"{change[0]}:{change[1]}"
                        res[name] = joined(res.get(name), r, order)
                        if not overlap or "error" in r:
                            continue
                        if pending is not None and pending.done():
                            collect()
                        priority[name] = queue[change].priority(bases[key], r["objectives"][key], name)
                        if pending is not None or not overlap or not 4 <= self.done <= len(todo) - 12:
                            continue
                        # Start one immediately. Once the controls are available,
                        # two six-question actions fit together on a full pool.
                        width = 2 if held and (basis.web_workers() or od.default_workers()) >= 12 else 1
                        best = sorted(priority, key=priority.__getitem__, reverse=True)[:width]
                        for item in best:
                            del priority[item]
                        base = active["bases"][key] if held else bases[key]
                        active = dict(
                            bases={key: dict(base)},
                            variants={n: copy.deepcopy(res[n]) for n in best},
                            power_up=rec["power_up"],
                            power_up_with_one=rec["power_up_with_one"],
                        )
                        pending = planner.submit(self._head_plan, diff, obj, active, held)
            collect()
        self._check()
        if held:
            bases[key].update(held[key].pop("head_base"))
            res.update(ready)
        return held

    def confirm_plan(self, diff: str, objs: list[dict], held: dict | None = None) -> int:
        """Confirm the screen and controls on each distinct chart selection."""
        songs_only = [obj for obj in objs if obj["song"]]
        every = [obj for obj in objs if obj["key"].startswith("every/")]
        total = 0
        for group in (songs_only, every):
            if not group:
                continue
            try:
                total += self._confirm_selection(diff, group, held)
            except (Cancelled, od.Cancelled):
                raise
            except Exception as exc:  # noqa: BLE001 -- preserve the other selection
                rec = self.doc["difficulties"][diff]
                plan = rec.setdefault("plan", {"base": {}, "cards": {}})
                for obj in group:
                    plan.setdefault("selection_errors", {})[obj["key"]] = f"{type(exc).__name__}: {exc}"
        return total

    def _team_base(
        self, diff: str, a: Any, asks: list[tuple], original: bytes, clears: int | None
    ) -> list[tuple]:
        """Price the legal starting arrangements once, in parallel across
        the server pool. Return them in nomination order to preserve ties.
        """
        grants = self.grants()
        count = min(len(asks), basis.web_workers() or od.default_workers())
        batches = [PlanBatch(diff, a, clears, original, grants, capture=True) for _ in range(count)]
        order = []
        for i, (leader, members, obj) in enumerate(asks):
            order.append(batches[i % count].add(obj, [leader, members]))
        answers: dict = {}
        for _, chunk in self._dispatch_plans(batches, original):
            if isinstance(chunk, Exception):
                raise chunk
            answers.update(chunk)
        return [answers[key] for key in order]

    def _confirm_selection(self, diff: str, objs: list[dict], held: dict | None) -> int:
        """Teams re-planned within the materials (`boards: plan`): the base side
        on the base engine, then a batch per distinct collection and point budget.
        Server workers share a template across their local account views.
        Returns the number of base and variant batches, including views.

        The plan is the base's (`plan_assumptions`): within the account's materials on `account`,
        at Max Holomem Board Pt with unlimited materials on `maxed`. An answer a held slice has
        (`held`: the base side of its objective, a card's teams on it) is taken from it, and an
        engine is built only for what is left to ask."""
        held = held or {}
        rec = self.doc["difficulties"][diff]
        picks = rec.get("confirm", {})
        if not any(picks.get(o["key"]) for o in objs):
            return 0
        a = assumptions_at(self.job.base, self.job.rank)

        def planner() -> Any:
            if objs[0]["song"]:
                return build(diff, a)
            return build(diff, a, clears=self.job.max_level or songs.MAX_LEVEL_CAP)

        original = li.COLLECTION_PATH.read_bytes()
        plan = rec.setdefault("plan", {"base": {}, "cards": {}})
        t0 = clock()
        base_focus = {k: v["head_focus"] for k, v in held.items() if "head_focus" in v}
        base_todo = []
        boards: dict = {}
        for obj in objs:
            key = obj["key"]
            if not picks.get(key):
                continue
            got = (held.get(key) or {}).get("plan_base")
            base = rec["bases"][key]
            if "plan_focus" in base:
                plan["base"][key] = base["rows"]
                base_focus[key] = base["plan_focus"]
                if key in self._planned_bases:
                    boards[key] = self._planned_bases[key].board
            elif got is not None:
                plan["base"][key] = got
            else:
                base_todo.append(obj)
        if self._overlap and not base_todo:
            rec["head_focus"] = base_focus[objs[0]["key"]]

        offset = sum(len(v["plan_cards"]) for v in held.values() if "head_focus" in v)
        names = {name for obj in objs for name in picks.get(obj["key"], {})}
        self._progress("plan", diff, plan_done=offset, plan_total=len(names))
        clears = None if objs[0]["song"] else self.job.max_level or songs.MAX_LEVEL_CAP
        if base_todo:
            asks: list[tuple] = []
            for obj in base_todo:
                b = rec["bases"][obj["key"]]
                for leader, members, *_ in b.get("formations", b["rows"][: self.job.settings.plan_base]):
                    asks.append((leader, members, obj))
            if len(asks) > 1 and (self.job.team or (basis.web_workers() or od.default_workers()) > 1):
                answers_base = self._team_base(diff, a, asks, original, clears)
            else:
                eng = planner()
                try:
                    if self.job.rank == "reachable":
                        set_budget(eng, self.account)
                    answers_base = []
                    for item in asks:
                        self._check()
                        answers_base.append(_base_quote(eng, a, item, self.cancel))
                    self._check()
                finally:
                    eng.close()
            for (leader, members, obj), (v, deal, focus, board) in zip(asks, answers_base, strict=True):
                key = obj["key"]
                if isinstance(v, Exception):
                    raise v
                plan["base"].setdefault(key, []).append([leader, members, v])
                if v is not None and deal is not None:
                    base = rec["bases"][key]
                    if base.get("starting") == [leader, members]:
                        base["given_score"] = v
                    if v > base.get("plan_best", 0):
                        base["plan_best"] = v
                        base["plan_team"] = [leader, members]
                        base["plan_deal"], base_focus[key] = deal, focus
                        boards[key] = board
            if self._overlap:
                rec["head_focus"] = base_focus[objs[0]["key"]]
            plan["base_s"] = clock() - t0
            with self._lock:
                self.eta.plan_engine_done(plan["base_s"])
        cards: dict[str, list] = {}
        for obj in objs:
            for name, teams in (picks.get(obj["key"]) or {}).items():
                base = rec["bases"][obj["key"]]
                if base.get("wallet"):
                    if not base.get("plan_team"):
                        raise ValueError(f"No base plan for {obj['key']}")
                    control = base["plan_team"]
                    nominees = [t for t in teams[:-1] if t != control]
                    # A bloom on the supplied team also needs a fixed-roster
                    # control, even when a free rearrangement wins the base.
                    start = base.get("starting")
                    if start and start != control and start not in nominees:
                        kind, card = name.split(":", 1)
                        if report.plays(kind, card, start):
                            nominees.append(start)
                    teams[:] = [*nominees, control]
                got = ((held.get(obj["key"]) or {}).get("plan_cards") or {}).get(name)
                if got is not None and [[t[0], t[1]] for t in got] == [[t[0], t[1]] for t in teams]:
                    plan["cards"].setdefault(obj["key"], {})[name] = got
                else:
                    cards.setdefault(name, []).append((obj, teams))

        with self._lock:
            self.eta.plan_total((1 if base_todo else 0) + len(cards))

        def controls(targets: list[dict]) -> dict:
            # The common Power-Up alone, with the original donors, grants and skills.
            doc = self.account.document(None)
            doc["player"] = dict(doc.get("player") or {}, power_up_permyriad=rec["power_up_with_one"])
            if self._overlap:
                (target,) = targets
                key = target["key"]
                base = rec["bases"][key]
                data = json.dumps(doc).encode()
                batch = PlanBatch(diff, a, clears, data, self.grants(), replay=boards[key])
                token = batch.add(target, base["plan_team"])
                for _, chunk in self._dispatch_plans([batch], original):
                    if isinstance(chunk, Exception):
                        raise chunk
                    score, deal, fixed = chunk[token]
                    base["plan_pu_fixed"] = fixed
                    base["plan_pu_replanned"] = score
                    base["plan_pu_deal"] = base["plan_deal"] if fixed >= score else deal
                    return {key: max(score, fixed)}
                raise ValueError("missing Power-Up replay")
            try:
                li.COLLECTION_PATH.write_bytes(json.dumps(doc).encode("utf-8"))
                e = planner()
                try:
                    if self.job.rank == "reachable":
                        set_budget(e, self.account)
                    result = {}
                    for obj in targets:
                        self._check()
                        key = obj["key"]
                        base = rec["bases"][key]
                        roster = base["plan_team"]
                        score, deal, _ = _quote(e, a, (*roster, obj), self.cancel)
                        if isinstance(score, Exception):
                            raise score
                        if score is None:
                            raise ValueError("no plan for the account control")
                        fixed = e.on_board(obj, roster, boards[key], self.cancel)
                        base["plan_pu_fixed"] = fixed
                        base["plan_pu_replanned"] = score
                        base["plan_pu_deal"] = base["plan_deal"] if fixed >= score else deal
                        result[key] = max(score, fixed)
                    return result
                finally:
                    e.close()
            finally:
                li.COLLECTION_PATH.write_bytes(original)

        pu_todo = [
            obj
            for obj in objs
            if rec["bases"][obj["key"]].get("wallet")
            and "plan_pu" not in rec["bases"][obj["key"]]
            and (self._overlap or any(name.startswith("new:") for name in picks.get(obj["key"], {})))
        ]
        if pu_todo:
            for key, value in controls(pu_todo).items():
                rec["bases"][key]["plan_pu"] = value
        # The document and grants belong to the batch. Within one selection the
        # chart cap, assumptions and input snapshot are fixed. Keep physical IDs
        # in both the collection and roster: they break ties in Connect.
        groups: dict[tuple, int] = {}
        batches: list[PlanBatch] = []
        answers: dict[int, dict | Exception] = {}
        requests: dict[str, dict] = {}
        needs: dict[str, set[int]] = {}
        ordered = (
            sorted(cards, key=lambda n: -plan_priority(n, cards[n], rec))
            if rec.get("variants")
            else list(cards)
        )
        if "holomem" in objs[0] and self.job.rating_gains:
            gains = self.job.rating_gains
            ordered.sort(key=lambda name: -gains.get(name, 0))

        def group(doc: dict, grants: dict) -> int:
            data = json.dumps(doc).encode()
            key = (data, tuple(sorted(grants.items())))
            if key not in groups:
                groups[key] = len(batches)
                batches.append(
                    PlanBatch(
                        diff,
                        a,
                        clears,
                        data,
                        grants,
                        original=original if self.job.base == "account" else b"",
                    )
                )
            return groups[key]

        for name in ordered:
            kind, card = name.split(":", 1)
            change = (kind, card)
            grants = self.grants(change)
            raised = self.raised(change)
            pending = needs[name] = set()
            asks_by_key = requests[name] = {}
            control_id = None
            if raised:
                doc = self.account.document(None)
                if kind == "new":
                    doc["player"] = dict(doc.get("player") or {}, power_up_permyriad=rec["power_up_with_one"])
                control_id = group(doc, grants)
                pending.add(control_id)
            for obj, teams in cards[name]:
                key = obj["key"]
                base = rec["bases"][key]
                pts = None
                if control_id is not None:
                    pts = (control_id, batches[control_id].add(obj, base["plan_team"]))
                roster_refs: list = []
                for roster in teams:
                    if (
                        kind == "bloom"
                        and not raised
                        and key in base_focus
                        and roster == base.get("plan_team")
                        and unchanged_bloom(self.account, card, roster)
                    ):
                        roster_refs.append(None)
                        times = rec.setdefault("times", {})
                        times.setdefault("reused_names", {}).setdefault(key, []).append(name)
                        times["reused_controls"] = times.get("reused_controls", 0) + 1
                        continue
                    variant = self.account.document(change)
                    if kind == "new" and "power_up_with_one" in rec:
                        variant["player"] = dict(
                            variant.get("player") or {}, power_up_permyriad=rec["power_up_with_one"]
                        )
                    idx = group(variant, grants)
                    pending.add(idx)
                    roster_refs.append((idx, batches[idx].add(obj, roster)))
                asks_by_key[key] = (pts, roster_refs)

        with self._lock:
            self.eta.plan_total(
                len(self.eta.engines) + len(cards), parallel=basis.web_workers() or od.default_workers()
            )

        def answer(ref: tuple) -> tuple:
            idx, token = ref
            result = answers[idx]
            if isinstance(result, Exception):
                raise result
            return result[token]

        def accept(name: str) -> None:
            card = name.split(":", 1)[1]
            for obj, teams in cards[name]:
                key = obj["key"]
                base = rec["bases"][key]
                pts, refs = requests[name][key]
                values = []
                info = {}
                floor = None
                if name.startswith("new:") and "plan_pu" in base:
                    floor = (base["plan_pu"], base["plan_pu_deal"])
                if pts:
                    points, point_deal, _ = answer(pts)
                    if points is None:
                        raise ValueError("no plan for the point control")
                    if not floor or points > floor[0]:
                        floor = (points, point_deal)
                for (leader, members), ref in zip(teams, refs, strict=True):
                    value, deal, focus = (
                        answer(ref) if ref else (base["plan_best"], base["plan_deal"], base_focus[key])
                    )
                    if value is None:
                        raise ValueError(f"No plan for {key}")
                    if (
                        floor
                        and name.startswith("new:")
                        and [leader, members] == base["plan_team"]
                        and value < floor[0]
                    ):
                        value, deal = floor
                    values.append([leader, members, value])
                    if deal is not None:
                        info[detail.key(leader, members)] = dict(
                            focus=focus,
                            connect=detail.placement_ids(
                                card, [leader, *members], deal, base["plan_deal"], self.representatives
                            ),
                        )
                if info or pts:
                    scr = rec["variants"][name]["objectives"][key]
                    if info:
                        scr["plan_details"] = info
                    if pts:
                        assert floor is not None
                        scr["plan_points"] = floor[0]
                plan["cards"].setdefault(key, {})[name] = values

        count = offset
        start = clock()

        def publish() -> None:
            nonlocal count, start
            for name in ordered:
                if name not in needs:
                    continue
                if not needs[name].issubset(answers):
                    break
                del needs[name]
                self._check()
                try:
                    accept(name)
                except (Cancelled, od.Cancelled):
                    raise Cancelled from None
                except Exception as exc:  # noqa: BLE001 -- keep independent answers
                    message = f"{type(exc).__name__}: {exc}"
                    for obj, _ in cards[name]:
                        plan.setdefault("failures", {}).setdefault(obj["key"], {})[name] = message
                    if len(self.job.objectives) == 1:
                        plan["cards"].setdefault("errors", {})[name] = message
                count += 1
                now = clock()
                with self._lock:
                    self.eta.plan_engine_done(now - start)
                start = now
                extra: dict = {}
                if rec.get("variants") and not any(
                    report.plan_error(plan, o["key"], name) for o, _ in cards[name]
                ):
                    selected = [o for o, _ in cards[name]]
                    partial = dict(
                        self.doc, difficulties={diff: dict(rec, variants={name: rec["variants"][name]})}
                    )
                    extra["confirmed"] = report.evaluate(
                        partial, selected, self.job.settings.threshold, self.account.doc
                    )
                self._progress(
                    "plan", diff, card=name, plan_done=count, plan_total=len(cards) + offset, **extra
                )

        publish()
        # Use spare workers on disjoint questions from the same collection.
        chunks: list[PlanBatch] = []
        parents = []
        left = []
        size = basis.web_workers() or od.default_workers()
        width = max(1, size // max(1, len(batches)))
        for idx, batch in enumerate(batches):
            n = min(width, (len(batch.asks) + 5) // 6)
            if (idx == 0 or self._overlap) and size > 1:
                n = min(size, len(batch.asks))
            parts: list[dict] = [dict() for _ in range(n)]
            for j, (token, ask) in enumerate(batch.asks.items()):
                parts[j % n][token] = ask
            chunks.extend(replace(batch, asks=part) for part in parts)
            parents.extend([idx] * n)
            left.append(n)
        partial_answers: dict[int, dict | Exception] = {}
        for part, result in self._dispatch_plans(chunks, original):
            idx = parents[part]
            current = partial_answers.setdefault(idx, {})
            if isinstance(result, Exception):
                partial_answers[idx] = result
            elif isinstance(current, dict):
                current.update(result)
            left[idx] -= 1
            if left[idx] == 0:
                answers[idx] = partial_answers.pop(idx)
                publish()
        self._check()
        return int(bool(base_todo)) + len(chunks)

    def _dispatch_plans(
        self, batches: list[PlanBatch], original: bytes
    ) -> Iterator[tuple[int, dict | Exception]]:
        """One process per active collection, bounded by the server's existing worker budget."""
        if not batches:
            return
        result: dict | Exception
        size = basis.web_workers() or od.default_workers()
        shared = od.shared_pool(size)
        if shared is not None:
            shared.lease()
        try:
            pool = shared.pool() if shared is not None else None
            if pool is None and self._overlap:
                raise ValueError("screen overlap needs a process pool")
            if pool is None:
                for i, batch in enumerate(batches):
                    self._check()
                    try:
                        result = _price(batch, self.cancel)
                    except (Cancelled, od.Cancelled):
                        raise Cancelled from None
                    except Exception as exc:  # noqa: BLE001 -- per-batch failure
                        result = exc
                    finally:
                        li.COLLECTION_PATH.write_bytes(original)
                    yield i, result
                return
            pending: dict = {}
            pos = 0
            while pending or pos < len(batches):
                self._check()
                while pos < len(batches) and len(pending) < size:
                    pending[pos] = pool.apply_async(price_batch, (batches[pos], self.work / "plans"))
                    pos += 1
                done = [i for i, job in pending.items() if job.ready()]
                if not done:
                    next(iter(pending.values())).wait(0.05)
                    continue
                for i in done:
                    job = pending.pop(i)
                    try:
                        result = job.get()
                    except Exception as exc:  # noqa: BLE001 -- propagate the error to affected actions
                        result = exc
                    yield i, result
        finally:
            if shared is not None:
                shared.unlease()
