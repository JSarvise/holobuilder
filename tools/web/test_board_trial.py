"""`POST /api/board-test`, the Holomem Board page's test mode: the request's checks, the edited
account state, the Connect level a test names, the scores of an unchanged edit, and that a
call writes nothing.

    python -m pytest tools/web/test_board_trial.py
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request

import board_trial
import pytest
from hbweb import config

from hbuilder.domain.board import board_from_mapping

# One tree model: S-001 at (0, 0) reaches R-001 and G-001; S-002 at (5, 0) reaches R-002.
_SKILLTREE = {
    "members": [
        {"chr": "chr-00001", "name": "Alpha", "model": "tree-model-001"},
        {"chr": "chr-00002", "name": "Beta", "model": "tree-model-001"},
    ],
    "models": {
        "tree-model-001": {
            "S-001": [0, 0],
            "R-001": [0, 1],
            "G-001": [0, 2],
            "S-002": [5, 0],
            "R-002": [5, 1],
        }
    },
    "nodes": {"R-001": {}, "G-001": {}, "R-002": {}},
    "extents": {"test_area-001": [[0, 1], [0, 2]]},
    "connect": {
        "connect-test": {"area": "test_area-001", "rare": "rare_5", "levels": [{"v": 1400}, {"v": 2000}]}
    },
    "card_connect": {
        "card-00009-5-uniq-0001-00": "connect-test",
        "card-00008-5-uniq-0002-00": "connect-test",
    },
}
_ACCOUNT_EFFECT = "skill_tree_effect-all_parameter_up-5-skill_tree_effect_target-all-always"
_NODE_MASTER = [
    {"group_id": "G-001", "number": "1", "data": {"1": ["G-001"], "2": [1], "6": [_ACCOUNT_EFFECT]}},
    {"group_id": "R-001", "number": "1", "data": {"1": ["R-001"], "2": [1], "6": [_ACCOUNT_EFFECT]}},
]
_CARD = "card-00009-5-uniq-0001-00"
_OTHER = "card-00008-5-uniq-0002-00"


def _req(**over):
    body = {"chr": "chr-00001", "nodes": ["G-001", "S-002"], "slots": {"S-001": _CARD}, "levels": {}}
    body.update(over)
    return body


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"chr": "chr-09999"}, "unknown holomem"),
        ({"nodes": "G-001"}, "list of node ids"),
        ({"nodes": ["X-404"]}, "unknown node"),
        ({"slots": {"S-009": _CARD}}, "unknown socket"),
        ({"slots": {"S-001": "card-00007-4-cmmn-0000-00"}}, "no Connect effect"),
        ({"slots": {"S-003": _CARD}}, "not unlocked"),
        ({"slots": {"S-001": _CARD, "S-002": _CARD}}, "one socket only"),
        ({"levels": {_CARD: 3}}, "level must be 1..2"),
        ({"levels": {_CARD: True}}, "level must be 1..2"),
        ({"team": ["a", "b"]}, "five members"),
    ],
)
def test_a_bad_request_is_refused_with_its_reason(over, words):
    with pytest.raises(board_trial.BoardTrialError) as exc:
        board_trial.parse(_req(**over), _SKILLTREE)
    assert exc.value.code == 400 and words in exc.value.message


def test_any_catalogue_card_may_sit_in_an_unlocked_socket():
    req = board_trial.parse(_req(slots={"S-001": _CARD, "S-002": _OTHER}, levels={_OTHER: 2}), _SKILLTREE)
    assert req["slots"] == {"S-001": _CARD, "S-002": _OTHER} and req["levels"] == {_OTHER: 2}


def test_the_edit_replaces_one_board_and_takes_its_cards_off_the_others():
    real = {
        "chr-00001": {"nodes": ["G-001"], "slots": {}},
        "chr-00002": {"nodes": ["R-001"], "slots": {"S-001": _CARD}},
    }
    req = board_trial.parse(_req(), _SKILLTREE)
    state, moved = board_trial.trial_state(real, req)
    assert state["chr-00001"] == {"nodes": ["G-001", "S-002"], "slots": {"S-001": _CARD}}
    assert state["chr-00002"]["slots"] == {}
    assert moved == [{"card": _CARD, "chr": "chr-00002", "socket": "S-001"}]
    assert real["chr-00002"]["slots"] == {"S-001": _CARD}  # the account's state is untouched


def test_a_level_the_test_names_wins_over_the_accounts_bloom():
    """Bloom 0 puts the card at Connect level 1 (x2.4); the test's level 2 makes it x3.0."""
    import build_board  # noqa: PLC0415  (on sys.path through board_trial)

    state = {"chr-00001": {"nodes": ["G-001", "R-001"], "slots": {"S-001": _CARD}}}
    collection = {"card_default": "max", "cards": {_CARD: {"level": 1, "bloom": 0}}}

    def multiplier(card_levels):
        doc, _report, problems = build_board.build(
            state, _SKILLTREE, _NODE_MASTER, level=None, collection=collection, card_levels=card_levels
        )
        assert not problems
        board_from_mapping(doc)  # the solver's own parser accepts it
        return {r["node"]: r["connect_multiplier"] for r in doc["characters"]["Alpha"]}

    assert multiplier(None) == {"G-001": 2.4, "R-001": 2.4}
    assert multiplier({_CARD: 2}) == {"G-001": 3.0, "R-001": 3.0}
    assert multiplier({_OTHER: 2}) == {"G-001": 2.4, "R-001": 2.4}


# ---------------------------------------------------------------------------- the route
def _post(url, obj):
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _account():
    """A holomem with a captured board, its board, and a team of owned cards: or skip."""
    tree = config.read_json(config.SKILLTREE_PATH)
    try:
        boards = config.read_board_state()
    except config.BoardStateError:
        boards = {}
    if not tree or not boards:
        pytest.skip("skilltree.json / board_state.json absent (gitignored dumps)")
    chr_id = max(boards, key=lambda c: len(boards[c].get("nodes") or []))
    owned = (config.read_json(config.OWNED_PATH) or {}).get("owned") or []
    cards = {c["id"]: c for c in (config.read_json(config.CARDS_PATH) or {}).get("cards", [])}
    team, seen = [], set()
    for cid in sorted(owned):
        member = (cards.get(cid) or {}).get("member")
        if member and member not in seen and cid.split("-")[2] in ("4", "5"):
            seen.add(member)
            team.append(cid)
        if len(team) == 6:
            break
    return tree, chr_id, boards[chr_id], team


def _fingerprint() -> dict[str, str]:
    """Every file the app keeps the account and its settings in, by content."""
    paths = [
        *(config.REPO_ROOT / "state").rglob("*"),
        *(config.REPO_ROOT / "data").glob("*.json"),
        *config.DUMPS.glob("*.json"),
    ]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths) if p.is_file()}


def test_the_route_refuses_a_bad_body(web_base):
    status, body = _post(web_base + "/api/board-test", {"chr": "chr-09999", "nodes": []})
    assert status in (400, 503), body
    assert "error" in body


def test_an_unchanged_board_scores_the_same_and_nothing_is_written(web_base):
    tree, chr_id, board, team = _account()
    before = _fingerprint()
    slots = dict(board.get("slots") or {})
    status, body = _post(
        web_base + "/api/board-test",
        {
            "chr": chr_id,
            "nodes": list(board.get("nodes") or []),
            "slots": slots,
            "team": team if len(team) == 6 else [],
        },
    )
    assert status == 200, body
    assert body["moved"] == []
    if len(team) == 6:
        for key in ("unit_score", "overall_power", "board_power"):
            assert body["test"][key] == body["real"][key], key
        assert body["test"]["cards"] == body["real"]["cards"]
    assert _fingerprint() == before


def test_a_higher_connect_level_never_scores_less(web_base):
    tree, chr_id, board, team = _account()
    if len(team) != 6:
        pytest.skip("no six owned 4*/5* cards of distinct holomems")
    # the team's leader edits her own board: S-001 holds a Connect card, at level 1 then 2
    leader_chr = "chr-" + team[0].split("-")[1]
    boards = config.read_board_state()
    own = boards.get(leader_chr) or {"nodes": [], "slots": {}}
    card = (own.get("slots") or {}).get("S-001") or next(iter(tree["card_connect"]))
    body = {"chr": leader_chr, "nodes": list(own.get("nodes") or []), "slots": {"S-001": card}, "team": team}
    s1, low = _post(web_base + "/api/board-test", {**body, "levels": {card: 1}})
    s2, high = _post(web_base + "/api/board-test", {**body, "levels": {card: 2}})
    assert s1 == 200 and s2 == 200, (low, high)
    assert high["test"]["unit_score"] >= low["test"]["unit_score"]
    assert high["real"] == low["real"]  # the real board does not move with the test's levels


# ------------------------------------------------- a catalogue card the account does not have
_FIXTURE = config.REPO_ROOT / "tests" / "fixtures" / "board_test" / "baelz_0129.json"
_BAELZ_CARD = "card-04012-5-uniq-0129-00"


def test_a_card_the_account_lacks_reaches_its_range_at_the_level_chosen(tmp_path, monkeypatch):
    """Hakos Baelz's card 0129 (leader_area-004: the three cells above the socket) on her S-002,
    with the nodes in its range unlocked: each covered node at x3.0 on Lv 1 and x3.5 on Lv 2."""
    import build_board  # noqa: PLC0415  (on sys.path through board_trial)

    tree = config.read_json(config.SKILLTREE_PATH)
    if not tree or not any(m["chr"] == "chr-04012" for m in tree.get("members") or []):
        pytest.skip("skilltree.json absent or without Hakos Baelz")
    fixture = json.loads(_FIXTURE.read_text("utf-8"))
    for key in ("card_connect", "connect", "extents"):
        tree.setdefault(key, {}).update(fixture[key])
    path = tmp_path / "skilltree.json"
    path.write_text(json.dumps(tree), "utf-8")
    monkeypatch.setattr(config, "SKILLTREE_PATH", path)

    covered = ["R-021", "R-049", "R-050"]
    body = {"chr": "chr-04012", "nodes": ["S-002", *covered], "slots": {"S-002": _BAELZ_CARD}}
    req = board_trial.parse({**body, "levels": {_BAELZ_CARD: 2}}, tree)
    assert req["slots"] == {"S-002": _BAELZ_CARD} and req["levels"] == {_BAELZ_CARD: 2}

    def multipliers(level):
        state = {"chr-04012": {"nodes": body["nodes"], "slots": body["slots"]}}
        doc, _report, problems = build_board.build(
            state,
            tree,
            config.read_json(config.NODE_MASTER_PATH) or [],
            level=None,
            card_levels={_BAELZ_CARD: level},
        )
        assert not problems
        return {r["node"]: r["connect_multiplier"] for r in doc["characters"]["Hakos Baelz"]}

    assert multipliers(1) == dict.fromkeys(covered, 3.0)
    assert multipliers(2) == dict.fromkeys(covered, 3.5)
    if config.read_json(config.NODE_MASTER_PATH):
        out = board_trial.build({**body, "levels": {_BAELZ_CARD: 2}})
        assert out["chr"] == "chr-04012" and out["problems"] == []
