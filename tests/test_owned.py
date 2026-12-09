"""`owned.json` resolution (SCHM-05, SCHM-06). Covers `load_cards`'s
duplicate-id/empty-array behavior and `load_owned`'s duplicate/unknown-id
rejection and order-independent resolution."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from support.builders import FIXTURE_CARDS_PATH, FIXTURE_OWNED_PATH

from hbuilder.domain.loader import load_cards, load_owned
from hbuilder.domain.schema import SCHEMA_VERSION, SchemaError

CARDS_PATH = FIXTURE_CARDS_PATH
OWNED_PATH = FIXTURE_OWNED_PATH
REPO_ROOT = Path(__file__).resolve().parent.parent


def _minimal_card(card_id: str) -> dict:
    """A minimal cards.json record satisfying every required field, with no
    skills — just enough to pass `validate_card`."""
    return {
        "id": card_id,
        "member": "Test Member",
        "generation": ["5期生"],
        "type": "Happy",
        "rarity": "SSR",
        "costume_name": "Test Costume",
        "stats": {"performance": 1, "technique": 1, "sense": 1},
        "skills": {"SPECIAL": None, "ACTIVE": None, "PASSIVE": None},
        "costume_skill": None,
    }


def _write_json(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def cards():
    return load_cards(CARDS_PATH)


# --- load_cards: duplicate ids and empty collections -----------------------


def test_duplicate_card_id_raises_schema_error_naming_id(tmp_path):
    doc = {
        "schema_version": SCHEMA_VERSION,
        "cards": [_minimal_card("dup_01"), _minimal_card("dup_01")],
    }
    path = _write_json(tmp_path / "cards.json", doc)
    with pytest.raises(SchemaError) as excinfo:
        load_cards(path)
    assert "dup_01" in str(excinfo.value)


def test_empty_cards_array_returns_empty_tuple_without_raising(tmp_path):
    doc = {"schema_version": SCHEMA_VERSION, "cards": []}
    path = _write_json(tmp_path / "cards.json", doc)
    assert load_cards(path) == ()


# --- load_owned: duplicates, unknown ids, empties, order independence ------


def test_duplicate_owned_id_raises_schema_error_naming_id(tmp_path, cards):
    doc = {"schema_version": SCHEMA_VERSION, "owned": ["nene_01", "nene_01"]}
    path = _write_json(tmp_path / "owned.json", doc)
    with pytest.raises(SchemaError) as excinfo:
        load_owned(path, cards)
    assert "nene_01" in str(excinfo.value)


def test_unknown_owned_id_without_an_incomplete_sync_is_an_error(tmp_path, cards):
    doc = {"schema_version": SCHEMA_VERSION, "owned": ["does_not_exist"]}
    path = _write_json(tmp_path / "owned.json", doc)
    with pytest.raises(SchemaError, match="does_not_exist"):
        load_owned(path, cards)


def test_empty_owned_array_returns_empty_tuple_without_raising(tmp_path, cards):
    doc = {"schema_version": SCHEMA_VERSION, "owned": []}
    path = _write_json(tmp_path / "owned.json", doc)
    assert load_owned(path, cards) == ()


def test_load_owned_returns_cards_json_order_regardless_of_owned_json_order(tmp_path, cards):
    ids = [card.id for card in cards]

    forward_doc = {"schema_version": SCHEMA_VERSION, "owned": ids}
    forward_path = _write_json(tmp_path / "owned_forward.json", forward_doc)

    reverse_doc = {"schema_version": SCHEMA_VERSION, "owned": list(reversed(ids))}
    reverse_path = _write_json(tmp_path / "owned_reverse.json", reverse_doc)

    forward_result = load_owned(forward_path, cards)
    reverse_result = load_owned(reverse_path, cards)

    assert forward_result == reverse_result
    assert [card.id for card in forward_result] == ids
