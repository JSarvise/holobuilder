"""`model_version`: the one string every certificate and optimize response
carries.

Two numbers are comparable only if their `inputs_hash` match, and the
`inputs_hash` recipe folds this string in, so bumping it invalidates every
older certificate on purpose. Bump it whenever a scoring decision or the
board-plan function changes; never for a refactor that reproduces the same
floats.

The current version's objective: a fixed board plan per (character, role,
budget, singer context), per-member support, mobile as the default platform
(FLICK 1050 permil; PC 1000), a leader outfit's `score_support` rider scored
as a second, always-on, team-wide support on its own gate (weight 1.0, occupancy
1.0, ACTIVE bucket of B), each chart's own factor K inside every note's ceiling,
a Multi Live run paying each fever note a separate `ceil(1.5 A)` on its awarded
integer `A`, weighed by `fever_weight / 1.5`, each ACTIVE check's chance truncated to the
client's whole permil (`scoring_models.MultiplicativeRateUp`), a Score Support carried by an
ACTIVE added to every permanent support while that ACTIVE's own check holds, a PASSIVE
Activation Rate UP tied at its cut paid to the earlier slot of the order scored, and a number over several charts
(In general; a Holomem Rating team on one board for every song) the score of ONE setup of the
account on all of them: the same nodes, counts and Connect cards on every chart
(`hbuilder.solver.common_board`), each song on the better of its HARD and EXPERT within the
level the player states, and a Highlight pool within the materials weighed by its draw.
"""

from __future__ import annotations

MODEL_VERSION = "objective-v2.9"

__all__ = ["MODEL_VERSION"]
