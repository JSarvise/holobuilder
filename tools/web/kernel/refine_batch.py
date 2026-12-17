"""Batch exact chart walks for successive physical boards of one refinement."""

import array
import ctypes
from collections.abc import Iterable, Sequence

import score_batch as batch
from board_score_input import BoardProgram

from hbuilder.domain.board import BoardEffect, BoardModel, CharacterBoard
from hbuilder.domain.scoring_config import ScoringConfig
from hbuilder.domain.song import SongChart
from hbuilder.domain.team import Team


class RefineScores:
    def __init__(self, team: Team, charts: Sequence[SongChart], cfg: ScoringConfig) -> None:
        self.team, self.charts, self.cfg = team, charts, cfg
        self.programs: list[BoardProgram] | None = None
        self.names: tuple[str, ...] = ()
        self.parts: dict[tuple[str, int], tuple[CharacterBoard, bytes | None]] = {}
        self.indices: dict[str, dict[str, tuple[int, tuple[BoardEffect, ...]]]] = {}
        self.name_by_chr: dict[str, str] = {}

    def _moves(self, model: BoardModel | None) -> list[batch.Move] | None:
        if type(model) is not BoardModel or not self.charts:
            return None
        if self.programs is None:
            self.programs = [
                BoardProgram(model, self.team, chart, self.cfg, absolute=self.cfg.song_absolute_deck_power)
                for chart in self.charts
            ]
            self.names = tuple(model.characters)
            self.name_by_chr = dict(model.name_by_chr)
            self.indices = {
                name: {node.node_id: (i, node.effects) for i, node in enumerate(part.nodes)}
                for name, part in model.characters.items()
            }
        if tuple(model.characters) != self.names or model.name_by_chr != self.name_by_chr:
            return None
        blocks = []
        for name, part in model.characters.items():
            key = (name, id(part))
            if key not in self.parts:
                index = self.indices[name]
                values = array.array("d", [0.0]) * len(index)
                previous = -1
                for node in part.nodes:
                    i, effects = index.get(node.node_id, (-1, ()))
                    if i <= previous or node.effects != effects:
                        self.parts[key] = (part, None)
                        return None
                    previous = i
                    values[i] = node.connect_multiplier
                self.parts[key] = (part, values.tobytes())
            block = self.parts[key][1]
            if block is None:
                return None
            blocks.append(block)
        mu = (batch.D * len(self.programs[0].keys)).from_buffer_copy(b"".join(blocks))
        moves = []
        for program in self.programs:
            move = program.move(mu)
            if move is None:
                return None
            moves.append(move)
        return moves

    def score(self, model: BoardModel | None) -> list[float] | None:
        moves = self._moves(model)
        if moves is None:
            return None
        results = batch.score(moves)
        values = [r[0] for r in results if r is not None]
        return values if len(values) == len(results) else None

    def prefix(self, models: Iterable[BoardModel | None], threshold: float, scale: float) -> list[float]:
        import cdvar

        if len(self.charts) != 1:
            return []
        fn = getattr(cdvar.load(), "hb_refine_prefix", None)
        if fn is None:
            return []
        moves = []
        for model in models:
            one = self._moves(model)
            # the prefix kernel walks plain candidates: a best-of-parts one is scored on its own
            if one is None or isinstance(one[0], batch.MaxMove):
                break
            moves.append(one[0])
        if not moves:
            return []
        d, u = ctypes.c_double, ctypes.c_uint64
        n = moves[0].outcomes[0].notes
        values = (d * len(moves))()
        got = fn(
            batch.load().hb_fold_score_batch,
            (batch.Move * len(moves))(*moves),
            len(moves),
            n,
            threshold,
            scale,
            (d * n)(),
            (u * n)(),
            (u * n)(),
            values,
        )
        return list(values[:got])
