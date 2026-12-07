"""The deck screen's Score Bonus lines for a TEAM the solver built.

`deck_panel.deck_panel` computes the panel's five Score Bonus lines (Active,
Outfit, Passive, Holomem Board, Special) from per-card integers. Its test
adapter (`tests/support/deck_panel_params.py`) fills those integers from a
CAPTURED server panel; this module fills them from the domain's own objects —
a `Team`, the `ScoringConfig` it is scored on (its board included) and the slot
order — so any hypothetical deck the optimiser proposes gets the split too.

Every number comes from the same resolution the scorer uses: the gates
(`gates.resolve_card_set_gates` / `resolve_leader_costume_skills`), the support
recipients (`song._support_state`, the per-member targeting the ranking
drivers use) and the board's own terms (`BoardModel.skill_effect_up_for`,
`uptime_for`). Nothing here re-derives what a card is worth.

Where this adapter follows a RULE rather than a measurement it says so:

* run-state overrides (LIFE / COMBO) are taken outright, a COMBO one with its
  base magnitude before t = 20 s — `deck_panel`'s own law (it matches the
  server's panels) and the test adapter's rule;
* the board's effect-up is the unconditional leader-scope term
  (`skill_effect_up_for`), the quantity `deck_panel_params` derives from the
  account's board, plus — with a song's `singers` — the singer-conditional
  reds (`conditional_skill_effect_up_for`), which the deck screen adds once a
  song whose credited singer holds one is chosen;
* a PASSIVE's Activation Rate UP reaches the qualifying members with the
  strongest ACTIVE, a tie going to the earlier SLOT SHOWN, the rule of a
  count-limited Score Support (`scoring.with_passive_activation_rates`, given
  the members in slot order), and is booked under the Passive line, apart from
  the board's own rate. The server's panels agree with those members on the
  decks captured, which do not separate the rule from others that pick the
  same cards (the lowest ids, the highest Performance or total parameter, the
  carrier plus the first other qualifier by slot);
* an ACTIVE's Score Support rider enters the Active line when its gate is met
  (`PanelCard.active_support_permil`); two such ACTIVEs on one team are priced
  by `deck_panel`'s sum, which no captured deck shows, and NAMED in
  `unmodelled`;
* activation-rate effects other than the board's, a PASSIVE rider's and a
  SPECIAL rider's (`special_rate_rider_permil`) have no field in `PanelCard`;
  a team carrying one is NAMED in `unmodelled` rather than silently priced.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from hbuilder.domain import targets
from hbuilder.domain.card import SlotRider
from hbuilder.domain.deck_panel import DeckPanel, PanelCard, deck_panel
from hbuilder.domain.gates import resolve_card_set_gates, resolve_leader_costume_skills
from hbuilder.domain.schema import STAT_NAMES
from hbuilder.domain.scoring import (
    _effective_magnitude,
    _fold_activation_rate_up,
    _pool_for,
    _resolve_skill,
    active_magnitude_by_card,
    leader_activation_rate,
    with_passive_activation_rates,
)
from hbuilder.domain.scoring_config import ScoringConfig
from hbuilder.domain.song import _PERMUTATIONS, SongChart, _support_state, _support_tie_outcomes
from hbuilder.domain.team import Team
from hbuilder.domain.unknown import is_known

__all__ = ["TeamPanel", "panel_cards_for_team", "slot_order_groups", "team_deck_panel"]

# The family a SPECIAL's activation-rate rider is transcribed as (data/cards.json).
_RATE_RIDER_FAMILY = "activation_rate_up"
# The family an ACTIVE's team-wide Score Support rider is transcribed as.
_SUPPORT_RIDER_FAMILY = "score_support"


def _permil(value: object) -> int:
    """A percentage-point magnitude (25.0 = +25 %) as whole permil."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return round(float(value) * 10.0)


def _seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return round(float(value))


@dataclass(frozen=True, slots=True)
class TeamPanel:
    """`panel` (the five lines) plus the per-card inputs it was computed from,
    in slot order, and the effects the model has no field for."""

    panel: DeckPanel
    cards: tuple[PanelCard, ...]
    card_ids: tuple[str, ...]
    unmodelled: tuple[str, ...]


def _active_fields(resolved, cfg: ScoringConfig, team_rate_up: float) -> dict:
    """The ACTIVE's magnitude / probability / cooldown / duration."""
    _rate, state, _missing = _resolve_skill(resolved, cfg, team_rate_up)
    slot = resolved.skill
    if state != "applied":
        return {}
    base = _permil(slot.magnitude)
    magnitude = _permil(_effective_magnitude(resolved))
    combo_base = None
    override = slot.override
    condition = getattr(override, "condition", None)
    if condition is not None and getattr(condition, "kind", None) == "run_state":
        # the panel takes a run-state override outright; a COMBO one starts at
        # its base magnitude (deck_panel's combo-gate onset law)
        magnitude = max(base, _permil(override.magnitude))
        if str(getattr(condition, "target", "")).lower() == "combo":
            combo_base = base
    tier = slot.probability_tier
    probability = cfg.probability_tiers.get(tier) if isinstance(tier, str) else None
    return {
        "magnitude_permil": magnitude,
        "probability_permil": round(float(probability) * 1000.0) if probability else 0,
        "cooldown_s": _seconds(slot.interval),
        "duration_s": _seconds(slot.duration),
        "combo_base_magnitude_permil": combo_base,
        "active_support_permil": _active_support_permil(resolved),
    }


def _active_support_permil(resolved) -> int:
    """The Score Support an ACTIVE grants everyone while it is live (its rider), 0
    when the rider's own gate is not met."""
    rider = resolved.skill.rider
    if not isinstance(rider, SlotRider) or rider.family != _SUPPORT_RIDER_FAMILY:
        return 0
    if not is_known(rider.condition) or (resolved.rider_gate is not None and not resolved.rider_gate.fired):
        return 0
    return _permil(rider.magnitude)


def _rider_permil(resolved) -> int:
    rider = resolved.skill.rider
    if not isinstance(rider, SlotRider) or rider.family != _RATE_RIDER_FAMILY:
        return 0
    if resolved.rider_gate is not None and not resolved.rider_gate.fired:
        return 0
    return _permil(rider.magnitude)


def panel_cards_for_team(
    team: Team,
    cfg: ScoringConfig,
    member_order: Sequence[str] | None = None,
    *,
    singers: Sequence[str] = (),
) -> TeamPanel:
    """The five `PanelCard`s of `team` on `cfg` (board included), in
    `member_order` (card ids; default: `team.members` order), and the panel.
    The order decides who a count-limited support, or a PASSIVE's Activation Rate UP,
    pays when the cards it ranks tie: the earlier slot (`slot_order_groups`). The
    order `team.members` come in decides nothing.
    `singers`: the chosen song's credited cast (chr ids or names); its singers'
    conditional skill effect-up joins every card's board effect-up."""
    members = tuple(team.members)
    by_id = {card.id: card for card in members}
    order = tuple(member_order) if member_order else tuple(c.id for c in members)
    if sorted(order) != sorted(by_id):
        raise ValueError(f"member_order {list(order)} is not a permutation of the members")
    members = tuple(by_id[cid] for cid in order)
    # a tied Activation Rate UP goes to the earlier slot shown, as a tied support does
    own_board = cfg.board
    cfg = with_passive_activation_rates(members, cfg, team.leader)
    gates = resolve_card_set_gates(members, cfg.run_state, team.leader)
    normal = [r for card in members for r in gates.normal_by_card_id[card.id]]
    lead_rate = leader_activation_rate(cfg, team.leader)
    team_rate_up = _fold_activation_rate_up(tuple(normal), cfg) + lead_rate
    active_rank = active_magnitude_by_card(normal)
    unmodelled: list[str] = []

    outfit = {cid: 0 for cid in by_id}
    passive = {cid: 0 for cid in by_id}
    special: dict[str, tuple[int, int, int]] = {}
    active: dict[str, dict] = {}

    def _give(bucket: dict, resolved, state: str) -> None:
        support_state, recipients = _support_state(resolved, members, cfg, state, active_rank)
        if support_state != "applied":
            return
        value = _permil(_effective_magnitude(resolved))
        for cid in recipients if recipients is not None else by_id:
            if cid in bucket:
                bucket[cid] += value

    for resolved in normal:
        pool = _pool_for(resolved)
        kind = resolved.skill.kind
        _rate, state, _missing = _resolve_skill(resolved, cfg, team_rate_up)
        if kind == "ACTIVE":
            active[resolved.card_id] = _active_fields(resolved, cfg, team_rate_up)
        elif kind == "SPECIAL":
            if pool == "support" and state == "applied":
                special[resolved.card_id] = (
                    _permil(_effective_magnitude(resolved)),
                    _seconds(resolved.skill.duration),
                    _rider_permil(resolved),
                )
        elif pool == "support":
            _give(passive, resolved, state)
        elif pool == "none" and state == "applied":
            unmodelled.append(f"{resolved.card_id} {kind} activation_rate")
    for costume in resolve_leader_costume_skills(team.leader, gates.aggregates, cfg.run_state):
        if _pool_for(costume) == "support":
            _rate, state, _missing = _resolve_skill(costume, cfg, team_rate_up)
            _give(outfit, costume, state)

    board = cfg.board
    board_up = 0
    if board is not None:
        effect_up = board.skill_effect_up_for(members, team.leader.member)
        if singers:
            effect_up += board.conditional_skill_effect_up_for(members, team.leader.member, singers)
        board_up = round(effect_up * 1000.0)

    carriers = [cid for cid in order if (active.get(cid) or {}).get("active_support_permil")]
    if len(carriers) > 1:
        unmodelled.append(f"{' + '.join(carriers)} ACTIVE score_support live together")

    cards: list[PanelCard] = []
    for cid in order:
        card = by_id[cid]
        act = active.get(cid) or {}
        spec = special.get(cid, (0, 0, 0))
        rate_up, shorten = board.uptime_for(card.member) if board is not None else (0.0, 0.0)
        # what the members' PASSIVEs added to this holomem's rate is the Passive line's
        own_rate = own_board.uptime_for(card.member)[0] if own_board is not None else 0.0
        passive_rate = round((rate_up - own_rate) * 1000.0)
        rate_up = own_rate
        # the leader's team-wide rate (R-064) is a per-position board term as well
        rate_up += lead_rate
        cards.append(
            PanelCard(
                magnitude_permil=act.get("magnitude_permil", 0),
                probability_permil=act.get("probability_permil", 0),
                cooldown_s=act.get("cooldown_s", 0) or 1,
                duration_s=act.get("duration_s", 0),
                outfit_effect_up_permil=outfit[cid],
                passive_effect_up_permil=passive[cid],
                board_effect_up_permil=board_up,
                board_probability_up_permil=round(rate_up * 1000.0),
                board_cooldown_shorten_permil=round(shorten * 1000.0),
                special_magnitude_permil=spec[0],
                special_duration_s=spec[1],
                special_rate_rider_permil=spec[2],
                combo_base_magnitude_permil=act.get("combo_base_magnitude_permil"),
                passive_probability_up_permil=passive_rate,
                active_support_permil=act.get("active_support_permil", 0),
            )
        )
    panel = deck_panel(cards)
    return TeamPanel(panel=panel, cards=tuple(cards), card_ids=order, unmodelled=tuple(unmodelled))


def _rate_recipients_by_order(normal, members, cfg, active_rank) -> list[tuple] | None:
    """Per slot order (`_PERMUTATIONS`), the members each fired PASSIVE Activation Rate UP
    of the team pays with the members in that order: `panel_cards_for_team`'s recipients
    (`scoring.with_passive_activation_rates`' selection). None without such a rider."""
    riders = [
        (r.card_id, r.skill.rider)
        for r in normal
        if r.skill.kind == "PASSIVE"
        and isinstance(r.skill.rider, SlotRider)
        and r.skill.rider.family == _RATE_RIDER_FAMILY
        and is_known(r.skill.rider.magnitude)
        and is_known(r.skill.rider.condition)
        and (r.rider_gate is None or r.rider_gate.fired)
    ]
    if not riders:
        return None
    return [
        tuple(
            targets.resolve_target_card_ids(
                rider.target,
                card_id,
                tuple(members[i] for i in permutation),
                STAT_NAMES,
                cfg.target_selection_model,
                cfg.target_under_supply,
                rank_values=active_rank,
            )
            for card_id, rider in riders
        )
        for permutation in _PERMUTATIONS
    ]


def slot_order_groups(team: Team, cfg: ScoringConfig) -> tuple[tuple[tuple[str, ...], ...], ...]:
    """The slot orders of `team` (card ids) grouped by the members its count-limited supports
    and its PASSIVE Activation Rate UPs pay: the panel is the same within a group and can
    differ between two. Empty when nothing is tied and the order decides nothing; the order
    `team.members` come in never does."""
    members = tuple(team.members)
    plain = cfg
    cfg = with_passive_activation_rates(members, cfg, team.leader)
    gates = resolve_card_set_gates(members, cfg.run_state, team.leader)
    normal = [r for card in members for r in gates.normal_by_card_id[card.id]]
    rate_up = _fold_activation_rate_up(tuple(normal), cfg) + leader_activation_rate(cfg, team.leader)
    active_rank = active_magnitude_by_card(normal)
    recipes: list = []
    for resolved in (
        *normal,
        *resolve_leader_costume_skills(team.leader, gates.aggregates, cfg.run_state),
    ):
        if _pool_for(resolved) != "support" or resolved.skill.kind == "SPECIAL":
            continue
        _rate, state, _missing = _resolve_skill(resolved, cfg, rate_up)
        paid = _support_state(resolved, members, cfg, state, active_rank)
        recipes.append((resolved, paid[0], len(recipes), paid[1]))
    outcomes = _support_tie_outcomes(members, recipes, active_rank) or ()
    # no rate is paid in any order when none is in this one: the gates and the number of
    # qualifiers are the same whatever the order
    rates = _rate_recipients_by_order(normal, members, cfg, active_rank) if cfg is not plain else None
    if len(outcomes) < 2 and rates is None:
        return ()
    groups: dict[tuple, list[tuple[str, ...]]] = {}
    for index, permutation in enumerate(_PERMUTATIONS):
        support = next((k for k, (_recipes, allowed) in enumerate(outcomes) if allowed[index]), None)
        key = (support, rates[index] if rates is not None else None)
        groups.setdefault(key, []).append(tuple(members[i].id for i in permutation))
    if len(groups) < 2:
        return ()
    return tuple(tuple(orders) for orders in groups.values())


def song_bonus_permil(cfg: ScoringConfig, chart: SongChart | None) -> Fraction:
    """`eff3`: the song's per-song board bonus in permil -- the same figure the song
    scorer uses: `BoardModel.song_score_bonus_for` over the song's own cast and
    scope (capped), or, on a whole-roster song with no credited cast, the pooled
    `all` bucket (`score_bonus_rate`). Exact, not rounded: the server's `eff3` is
    fractional (55.5). 0 without a chart or a board."""
    if chart is None or cfg.board is None:
        return Fraction(0)
    singers = getattr(chart, "singers", None)
    rate = (
        cfg.board.song_score_bonus_for(singers, scope=chart.singer_type)
        if singers
        else cfg.board.score_bonus_rate()
    )
    return Fraction(rate * 1000.0).limit_denominator(1000)


def team_deck_panel(
    team: Team,
    cfg: ScoringConfig,
    member_order: Sequence[str] | None = None,
    *,
    overall_power: float | None = None,
    chart: SongChart | None = None,
) -> TeamPanel:
    """`panel_cards_for_team` with the Unit Score filled from `overall_power`
    (the deck screen's Overall Power, an integer on the panel). With `chart`, the
    panel is the deck screen of that song: its singers' conditional effect-up is
    on every card and the Board line carries the song's per-song bonus
    (`deck_panel(song_bonus_permil=...)`). `overall_power` must then be the
    song's own Overall Power (`song.song_overall_power`)."""
    singers = tuple(getattr(chart, "singers", None) or ()) if chart is not None else ()
    got = panel_cards_for_team(team, cfg, member_order, singers=singers)
    if overall_power is None and chart is None:
        return got
    panel = deck_panel(
        got.cards, overall_power=round(overall_power or 0), song_bonus_permil=song_bonus_permil(cfg, chart)
    )
    return TeamPanel(panel=panel, cards=got.cards, card_ids=got.card_ids, unmodelled=got.unmodelled)
