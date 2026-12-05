"""Read the base catalogue and its optional extension, with per-record diagnostics."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hbuilder import paths

from .schema import SKILL_SLOT_KINDS, SchemaError, validate_card, validate_document, validate_skill_slot


@dataclass
class Skipped:
    cards: set[str] = field(default_factory=set)
    extension_ids: set[str] = field(default_factory=set)
    rungs: set[tuple[str, str, str]] = field(default_factory=set)
    incomplete_sync: bool = False

    def blocks_level(self, card_id: str, kind: str, level: int | None) -> bool:
        return any((card_id, k, v) in self.rungs for k, v in (("*", "*"), (kind, "*"), (kind, str(level))))


def extension(path: Path) -> Path:
    return path.with_stem(path.stem + "_next")


def card_records_by_id(path: Path) -> dict[str, dict]:
    """Names and asset ids from both catalogues, independent of skill levels. The base wins."""
    records: dict[str, dict] = {}
    for source in (path, extension(path)):
        if source != path and not source.is_file():
            continue
        try:
            doc = json.loads(source.read_bytes())
        except (OSError, ValueError) as exc:
            if source == path:
                raise
            logging.getLogger(__name__).warning("Skipping %s: %s", source, exc)
            continue
        rows = doc.get("cards", doc) if isinstance(doc, dict) else doc
        entries: Iterable[tuple[str, dict]]
        if isinstance(rows, dict):
            entries = rows.items()
        elif isinstance(rows, list):
            entries = ((row["id"], row) for row in rows if isinstance(row, dict) and "id" in row)
        else:
            logging.getLogger(__name__).warning("Skipping %s: invalid card list", source)
            continue
        for cid, record in entries:
            if isinstance(cid, str) and isinstance(record, dict):
                records.setdefault(cid, record)
    return records


def _reject(reason: str, strict: bool, card_id: str) -> None:
    if strict:
        raise SchemaError(reason, card_id=card_id, field=reason.split(":", 1)[0])
    logging.getLogger(__name__).warning("Skipping %s: %s", card_id, reason)


def with_records(doc: dict, records: list[dict]) -> dict:
    result = {**doc, "cards": records}
    if isinstance(doc.get("provenance"), dict):
        result["provenance"] = {**doc["provenance"], "card_count": len(records)}
    return result


def _stat_source(doc: dict) -> dict | None:
    block = doc.get("provenance")
    return {k: v for k, v in block.items() if k != "card_count"} if isinstance(block, dict) else None


def ladder_gap(card: dict, rows: dict | None) -> str | None:
    """The first skill whose two bloom levels have not arrived with this card."""
    if rows is None:
        return "missing skill ladder"
    for kind, slot in card["skills"].items():
        if slot is not None:
            levels = rows.get(kind, {})
            for level in ("1", "2"):
                if not levels.get(level):
                    return f"missing {kind}.{level} skill ladder row"
            if levels["2"] != slot:
                return f"{kind}.2 differs from the catalogue skill"
    return None


def _read_cards(path: Path) -> dict:
    doc = json.loads(path.read_bytes())
    if errors := validate_document(doc):
        raise SchemaError(errors[0], field=errors[0].split(":", 1)[0])
    return doc


def _read_ladder(path: Path) -> dict:
    doc = json.loads(path.read_bytes())
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("cards"), dict):
        raise ValueError(f"{path.name}: invalid skill ladder schema_version or cards object")
    return doc


def _read_extension(
    base: Path, read: Callable[[Path], dict], strict: bool, skipped: Skipped | None = None
) -> dict | None:
    path = extension(base)
    try:
        return read(path)
    except (OSError, ValueError, SchemaError) as exc:
        if strict and not isinstance(exc, FileNotFoundError):
            raise
        if not isinstance(exc, FileNotFoundError):
            logging.getLogger(__name__).warning("Skipping %s: %s", path.name, exc)
        if skipped is not None:
            skipped.incomplete_sync = True
        return None


def read_cards_document(
    path: Path,
    *,
    skipped: Skipped | None = None,
    strict: bool = False,
    include_next: bool = True,
    ladder_path: Path | None = None,
) -> dict:
    header = _read_cards(path)
    files = [(path, header)]
    next_levels: dict = {}
    all_levels: dict | None = None
    if include_next and path.name == "cards.json":
        extra = _read_extension(path, _read_cards, strict, skipped)
        if extra is not None:
            files.append((extension(path), extra))
        if not strict:
            ladder_path = ladder_path or path.parent.parent / paths.DUMPS_REL / "skill_ladder.json"
            base_levels = _read_ladder(ladder_path) if ladder_path.is_file() else None
            extra_levels = _read_extension(ladder_path, _read_ladder, strict, skipped)
            if extra_levels is not None:
                next_levels = valid_ladder(extra_levels, skipped=skipped)
            if base_levels is not None:
                all_levels = {**next_levels, **valid_ladder(base_levels, skipped=skipped)}
            elif extra_levels is not None or extension(ladder_path).exists():
                all_levels = next_levels
    records: list[dict] = []
    base_ids: set[str] = set()
    for source, doc in files:
        if strict and _stat_source(doc) != _stat_source(header):
            raise SchemaError("catalogue extensions must share the base stat provenance")
        seen: set[str] = set()
        for index, record in enumerate(doc["cards"]):
            cid = record.get("id") if isinstance(record, dict) else None
            if isinstance(cid, str):
                if cid in seen:
                    raise SchemaError(f"id: card id '{cid}' appears more than once", card_id=cid, field="id")
                seen.add(cid)
                if cid in base_ids:
                    _reject("duplicate catalogue id in extension; using base record", strict, cid)
                    continue
            label = cid if isinstance(cid, str) else f"{source.name}[{index}]"
            try:
                errors = validate_card(record, index)
                if source != path and _stat_source(doc) != _stat_source(header):
                    errors.append("extension stat provenance differs from the base")
                if not errors and source != path and not strict:
                    gap = ladder_gap(record, next_levels.get(record["id"]))
                    if gap:
                        errors.append(gap)
                if not errors and all_levels is not None and not all_levels.get(record["id"]):
                    errors.append("missing skill ladder rows")
            except (TypeError, ValueError, OverflowError) as exc:
                errors = [str(exc)]
            if errors:
                _reject(errors[0], strict, label)
                if skipped is not None:
                    skipped.cards.add(label)
            else:
                records.append(record)
                if source != path and skipped is not None:
                    skipped.extension_ids.add(record["id"])
        if source == path:
            base_ids = seen
    return with_records(header, records)


def valid_ladder(
    raw: Mapping, *, skipped: Skipped | None = None, strict: bool = False
) -> dict[str, dict[str, dict[str, Any]]]:
    if (
        not isinstance(raw, Mapping)
        or raw.get("schema_version") != 1
        or not isinstance(raw.get("cards"), Mapping)
    ):
        raise ValueError("invalid skill ladder schema_version or cards object")
    cards: dict[str, dict[str, dict[str, Any]]] = {}

    def reject(cid: str, kind: str, level: str, reason: str) -> None:
        _reject(f"{kind}.{level}: {reason}", strict, cid)
        if skipped is not None:
            skipped.rungs.add((cid, kind, level))

    for cid, kinds in raw["cards"].items():
        by_kind = cards[cid] = {}
        if not isinstance(kinds, dict):
            reject(cid, "*", "*", "expected skill slots")
            continue
        for kind, levels in kinds.items():
            if kind not in SKILL_SLOT_KINDS or not isinstance(levels, dict):
                reject(
                    cid,
                    kind if kind in SKILL_SLOT_KINDS else "*",
                    "*",
                    f"unknown slot or invalid levels for {kind}",
                )
                continue
            for level, record in levels.items():
                rejected_level = "*"
                try:
                    number = int(level)
                    rejected_level = str(number)
                    if number < 1 or str(number) != str(level):
                        raise ValueError("invalid skill level")
                    errors = validate_skill_slot(record, cid, kind)
                except (TypeError, ValueError, OverflowError) as exc:
                    errors = [str(exc)]
                if errors:
                    reject(cid, kind, rejected_level, f"level {level!r}: {errors[0]}")
                elif record is not None:
                    by_kind.setdefault(kind, {})[str(level)] = record
    return cards


def read_ladder_document(path: Path, *, strict: bool = False) -> dict | None:
    other = _read_extension(path, _read_ladder, strict)
    if not path.is_file():
        return None if strict else other
    raw = _read_ladder(path)
    if other is not None:
        duplicates = raw["cards"].keys() & other["cards"].keys()
        for cid in sorted(duplicates):
            _reject("duplicate skill ladder id in extension; using base rows", strict, cid)
        raw["cards"] = {**other["cards"], **raw["cards"]}
    return raw
