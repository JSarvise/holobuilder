"""The Holomem Board page with a capture that is not complete: `GET /api/board` and then
`POST /api/board-doc` of the boards it gave (what `static/hbd-app.js` does) both answer, with
an empty board where the capture has none, never a 500. The capture is a copy in a temporary
folder; the account's own file is only read."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest
from hbweb import config

REAL = config.BOARD_STATE_PATH


def _get(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.status, json.loads(r.read())


def _post(url, obj):
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


@pytest.fixture(scope="module")
def captured():
    """The account's capture, `{chr: {nodes, slots}}`, or a skip without it."""
    if not REAL.is_file():
        pytest.skip("board_state.json absent (gitignored dumps)")
    raw = json.loads(REAL.read_text(encoding="utf-8"))
    boards = {c: e for c, e in raw.items() if isinstance(e, dict) and e.get("nodes")}
    if len(boards) < 2:
        pytest.skip("the capture has fewer than two boards")
    return boards


def _variants(captured):
    one = max(captured, key=lambda c: len(captured[c]["nodes"]))
    return one, {
        "empty": b"",
        "absent": None,
        "lists": json.dumps({c: e["nodes"] for c, e in captured.items()}).encode("utf-8"),
        "missing": json.dumps({c: e for c, e in captured.items() if c != one}).encode("utf-8"),
    }


@pytest.mark.parametrize("kind", ["empty", "absent", "lists", "missing"])
def test_the_board_page_reads_and_draws_an_incomplete_capture(
    web_base, captured, kind, tmp_path, monkeypatch
):
    one, variants = _variants(captured)
    path = tmp_path / "board_state.json"
    if variants[kind] is not None:
        path.write_bytes(variants[kind])
    monkeypatch.setattr(config, "BOARD_STATE_PATH", path)

    status, board = _get(web_base + "/api/board")
    assert status == 200, board
    if not board.get("available"):
        pytest.skip(f"the board data is not on disk: {board.get('reason')}")
    chars = board["characters"]
    edited = {c for c, b in chars.items() if b["source"] == "edited"}
    if kind in ("empty", "absent"):
        assert all(b["nodes"] == [] and b["source"] in ("empty", "edited") for b in chars.values())
    elif kind == "lists":
        for c, e in captured.items():
            if c in chars and c not in edited:
                assert (chars[c]["nodes"], chars[c]["slots"]) == (e["nodes"], {}), c
    else:
        if one not in edited:
            assert (chars[one]["nodes"], chars[one]["source"]) == ([], "empty")
        other = next(c for c in captured if c != one and c not in edited)
        assert chars[other]["nodes"] == captured[other]["nodes"]

    state = {c: {"nodes": b["nodes"], "slots": b["slots"]} for c, b in chars.items()}
    status, doc = _post(web_base + "/api/board-doc", {"board_state": state, "cards": [], "basis": "account"})
    if status == 503:
        pytest.skip(f"the board document needs dumps absent here: {doc.get('error')}")
    assert status == 200, doc
    drawn = {c["chr"]: c for c in doc["characters"]}
    assert set(drawn) == set(state)
    for c, b in state.items():
        owned = {n["id"] for n in drawn[c]["nodes"] if n["state"] == "owned"} - {"S-001"}
        assert owned <= set(b["nodes"]), c
        assert sorted(drawn[c]["plan"]["optimised_nodes"]) == sorted(b["nodes"]), c
    if kind in ("empty", "absent") or (kind == "missing" and one not in edited):
        assert not {n["id"] for n in drawn[one]["nodes"] if n["state"] == "owned"} - {"S-001"}


CORRUPT = {
    "truncated": b'{"chr-00001": {"nodes": ["G-001", "G-0',
    "root": b"[1]",
    "entry": b'{"chr-00001": 3}',
    "nodes": b'{"chr-00001": {"nodes": "G-001"}}',
}


def test_no_capture_is_no_board_and_a_corrupt_one_is_an_error(tmp_path, monkeypatch):
    assert config.read_board_state(tmp_path / "absent.json") == {}
    empty = tmp_path / "empty.json"
    empty.write_bytes(b"")
    assert config.read_board_state(empty) == {}
    older = tmp_path / "older.json"
    older.write_bytes(
        b'{"chr-a": ["B-001"], "chr-b": {"nodes": ["G-001"], "slots": {"S-001": "c", "S-002": null}}}'
    )
    assert config.read_board_state(older) == {
        "chr-a": {"nodes": ["B-001"], "slots": {}},
        "chr-b": {"nodes": ["G-001"], "slots": {"S-001": "c"}},
    }
    for kind, body in CORRUPT.items():
        path = tmp_path / f"{kind}.json"
        path.write_bytes(body)
        with pytest.raises(config.BoardStateError, match=f"{path.name} cannot be read"):
            config.read_board_state(path)
    # a read error (the file locked, no permission) is an error too, never an empty board
    locked = tmp_path / "locked.json"
    locked.write_bytes(b"{}")
    real = type(locked).read_text

    def refuse(self, *a, **k):
        if self == locked:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(type(locked), "read_text", refuse)
    with pytest.raises(config.BoardStateError, match="PermissionError"):
        config.read_board_state(locked)


@pytest.mark.parametrize("kind", sorted(CORRUPT))
def test_the_board_page_says_a_corrupt_capture_cannot_be_read(web_base, kind, tmp_path, monkeypatch):
    path = tmp_path / "board_state.json"
    path.write_bytes(CORRUPT[kind])
    monkeypatch.setattr(config, "BOARD_STATE_PATH", path)
    try:
        status, board = _get(web_base + "/api/board")
    except urllib.error.HTTPError as exc:
        status, board = exc.code, json.loads(exc.read() or b"{}")
    if status == 200 and not board.get("available"):
        pytest.skip(f"the board data is not on disk: {board.get('reason')}")
    assert status == 500 and "board_state.json cannot be read" in board["error"], board
    state = {"chr-00001": {"nodes": [], "slots": {}}}
    status, doc = _post(web_base + "/api/board-doc", {"board_state": state, "cards": [], "basis": "account"})
    if status == 503:
        pytest.skip(f"the board document needs dumps absent here: {doc.get('error')}")
    assert status == 500 and "board_state.json cannot be read" in doc["error"], doc


def test_the_editor_s_budget_is_the_document_s(web_base, captured, tmp_path, monkeypatch):
    """Without `tree_points.json` (nothing writes it now) the editor's Pt budget of a holomem is the
    granted Pt of its board document: spent on its capture plus what the snapshot says is unspent."""
    monkeypatch.setattr(config, "TREE_POINTS_PATH", tmp_path / "tree_points.json")
    status, board = _get(web_base + "/api/board")
    assert status == 200, board
    if not board.get("available"):
        pytest.skip(f"the board data is not on disk: {board.get('reason')}")
    chars = board["characters"]
    state = {c: {"nodes": b["nodes"], "slots": b["slots"]} for c, b in chars.items() if c in captured}
    status, doc = _post(web_base + "/api/board-doc", {"board_state": state, "cards": [], "basis": "account"})
    if status == 503:
        pytest.skip(f"the board document needs dumps absent here: {doc.get('error')}")
    assert status == 200, doc
    granted = {c["chr"]: c["points"]["granted"] for c in doc["characters"]}
    checked = [c for c in state if granted.get(c) is not None and chars[c]["source"] == "captured"]
    assert checked
    for c in checked:
        assert chars[c]["budget"] == granted[c], c


def test_an_account_never_refreshed_draws_the_tree_with_its_points_unknown(web_base, tmp_path, monkeypatch):
    """No `board_state.json` and no `account_snapshot_main.json` (the app before its first
    Refresh): the editor and the board document both answer, every board empty and its Pt
    unknown (`None`), never a 500 for the missing snapshot."""
    from hbweb import basis

    monkeypatch.setattr(config, "BOARD_STATE_PATH", tmp_path / "board_state.json")
    monkeypatch.setattr(config, "SNAPSHOT_PATH", tmp_path / "account_snapshot_main.json")
    monkeypatch.setattr(config, "TREE_POINTS_PATH", tmp_path / "tree_points.json")
    precompute = basis.load_precompute()
    if precompute is None or not hasattr(precompute, "board_export"):
        pytest.skip("the board document's packages are not installed here")
    to = precompute.board_export.to
    # the snapshot read as the refresh reads it, from a folder that does not have it
    monkeypatch.setattr(to, "_character_points", lambda: to._load(tmp_path / "account_snapshot_main.json"))

    status, board = _get(web_base + "/api/board")
    assert status == 200, board
    if not board.get("available"):
        pytest.skip(f"the board data is not on disk: {board.get('reason')}")
    chars = board["characters"]
    assert all(b["nodes"] == [] and b["budget"] is None for c, b in chars.items() if b["source"] != "edited")
    state = {c: {"nodes": b["nodes"], "slots": b["slots"]} for c, b in chars.items()}
    status, doc = _post(web_base + "/api/board-doc", {"board_state": state, "cards": [], "basis": "account"})
    if status == 503:
        pytest.skip(f"the board document needs dumps absent here: {doc.get('error')}")
    assert status == 200, doc
    assert {c["chr"] for c in doc["characters"]} == set(state)
    for c in doc["characters"]:
        assert c["points"]["granted"] is None and c["points"]["unspent"] is None, c["chr"]
        assert c["plan"]["point_budget"] is None, c["chr"]
