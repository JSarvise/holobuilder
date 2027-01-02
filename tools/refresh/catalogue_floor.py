"""Published skill vocabularies used by the content writer and publisher."""

from __future__ import annotations

from dataclasses import dataclass

import schema_031  # Immutable schema shipped at 0d42a8a9.


@dataclass(frozen=True)
class Vocabulary:
    conditions: frozenset[str]
    families: frozenset[str]
    targets: frozenset[str]
    active_support: bool

    def slot_problem(self, kind: str, slot: dict | None) -> str | None:
        if not slot:
            return None
        rider = slot.get("rider") or {}
        if kind == "ACTIVE" and rider.get("family") == "score_support" and not self.active_support:
            return "ACTIVE score_support rider"
        for effect in (slot, rider, slot.get("override") or {}):
            family = effect.get("family")
            if family is not None and family not in self.families:
                return f"family {family}"
            condition = effect.get("condition")
            if condition and condition.get("kind") not in self.conditions:
                return f"condition {condition.get('kind')}"
            target = effect.get("target")
            if target and target.get("kind") not in self.targets:
                return f"target {target.get('kind')}"
        return None

    def card_problem(self, card: dict) -> str | None:
        if not self.active_support:
            legacy_errors = schema_031.validate_card(card, 0)
            if legacy_errors:
                return legacy_errors[0]
        for kind, slot in {**card["skills"], "COSTUME": card["costume_skill"]}.items():
            if problem := self.slot_problem(kind, slot):
                return f"{kind}: {problem}"
        return None

    def ladder_problem(self, kinds: dict) -> str | None:
        for kind, levels in kinds.items():
            for level, record in levels.items():
                if not self.active_support:
                    legacy_errors = schema_031.validate_skill_slot(record, "ladder", kind)
                    if legacy_errors:
                        return legacy_errors[0]
                if problem := self.slot_problem(kind, record):
                    return f"{kind}.{level}: {problem}"
        return None


_CLASSIC = Vocabulary(
    frozenset({"ungated", "generation", "type", "run_state"}),
    frozenset(
        {
            "score_support",
            "conditional_score_up",
            "stat_up",
            "activation_rate_up",
            "life_recovery",
            "judgment_enhancement",
        }
    ),
    frozenset({"self", "all", "type", "generation"}),
    False,
)
_LEADER = Vocabulary(_CLASSIC.conditions | {"leader_generation"}, _CLASSIC.families, _CLASSIC.targets, True)
VERSIONS = {
    **{f"0.1.{patch}": _CLASSIC for patch in range(63)},
    **{f"0.2.{patch}": _CLASSIC for patch in range(24)},
    "0.3.0": _CLASSIC,
    "0.3.1": _CLASSIC,
    "0.3.2": _LEADER,
    "0.3.3": _LEADER,
    "0.3.4": _LEADER,
    "0.3.5": _LEADER,
    "0.3.6": _LEADER,
    "0.3.7": _LEADER,
    "0.3.8": _LEADER,
    "0.3.9": _LEADER,
    "0.3.10": _LEADER,
    "0.3.11": _LEADER,
    "0.3.12": _LEADER,
    "0.3.13": _LEADER,
    "0.3.14": _LEADER,
    "0.3.15": _LEADER,
    "0.3.16": _LEADER,
    "0.3.17": _LEADER,
}
BASE_VERSION = "0.3.1"


def vocabulary(version: str) -> Vocabulary:
    try:
        return VERSIONS[version]
    except KeyError:
        raise ValueError(f"unknown catalogue compatibility floor {version!r}") from None
