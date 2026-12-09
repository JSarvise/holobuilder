"""Copy team (`opt-score.js`, `copy`): the text is the configuration the row is served on. A row
on one setup for every song copies that setup -- each team board's nodes, the card in every
socket, team and bench, and within the wallet every bench board's nodes -- so two setups of one
team never copy as the same text; any other row copies what its detail scored: the slot order it
plays, its boards and its Connect cards. The page's own handler is run in Node, with a clipboard
that records what it is given; without Node the handler cannot be run and the test says so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const handler = src.match(/^function copy\([\s\S]*?^\}/m)[0];
const lines = src.match(/^export function setupLines\([\s\S]*?^\}/m)[0].replace('export ', '');
const copied = [];
// the row's detail as the page holds it once it has arrived (`detail` on the test's row)
const run = vm.runInNewContext(lines + '; (' + handler + ')', {
  fmt: String, toast(text) { if (!/^(Team copied|Couldn't copy)$/.test(text)) copied.push('toast: ' + text); },
  shownDetail: (S, T) => T.detail || {},
  navigator: { clipboard: { writeText(text) { copied.push(text); return Promise.resolve(); } } },
});
// as the page holds them: the search's cards and the whole catalogue, each a Map by card id
const luna = { id: 'card-00028-5-uniq-0121-00', member: 'Himemori Luna', costume_name: 'Regal Fluff Pastel' };
const sora = { id: 'card-00001-5-uniq-0000-00', member: 'Tokino Sora', costume_name: 'Bench Outfit' };
const found = new Map([[luna.id, luna]]), catalogue = new Map([[luna.id, luna], [sora.id, sora]]);
const cardOf = id => found.get(id) || catalogue.get(id) || null;
const ctx = { song: () => null, D: { cards: catalogue } };
for (const row of JSON.parse(process.argv[2])) {
  run({ ctx, res: { cards: found }, rows: [row], cardOf }, 0);
}
console.log(JSON.stringify(copied));
"""


def _copied(rows: list) -> list[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's copy handler cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / "opt-score.js"), json.dumps(rows)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def _row(bench_card: str, nodes: list[str], bench_nodes: dict | None = None) -> dict:
    board = {} if bench_nodes is None else {"bench_nodes": bench_nodes}
    return {
        "source": "cached",
        "kind": "across",
        "leader": "card-00028-5-uniq-0121-00",
        "members": ["card-00028-5-uniq-0121-00", "m2", "m3", "m4", "m5"],
        "expected": 4264092,
        "commonBoard": {
            "team": {"chr-00028": {"nodes": nodes, "slots": {"S-001": "card-00001-5-uniq-0000-00"}}},
            "bench_slots": {"chr-00001": {"S-002": bench_card}, "chr-00002": {}},
            "counts": {},
            **board,
        },
    }


def test_two_setups_of_one_team_copy_as_different_texts():
    base = _row("card-A", ["S-001", "B-002"])
    one, other_card, other_nodes, plain = _copied(
        [
            base,
            _row("card-B", ["S-001", "B-002"]),
            _row("card-A", ["S-001", "B-003"]),
            {k: v for k, v in base.items() if k != "commonBoard"},
        ]
    )
    assert len({one, other_card, other_nodes}) == 3
    # the team, then its boards' nodes and every socket's card, team and bench, by name
    assert one.startswith("Every song · team #1 · 4264092\nLeader: Regal Fluff Pastel (Himemori Luna)")
    assert "Himemori Luna: 2 nodes: B-002 S-001" in one
    assert "Connect: S-001 Bench Outfit (Tokino Sora)" in one
    assert "Tokino Sora: S-002 card-A" in one and "chr-00002" not in one
    # a row with no setup of its own copies its team alone, as before
    assert "Holomem Boards" not in plain and one.startswith(plain)
    assert "Bench Holomem Boards" not in one


def test_a_row_ranked_by_its_average_max_copies_that_figure():
    """An every-song row of a search by Max leads with its average Max; made for the expectation,
    the same row copies its average, whatever its second figure is."""
    row = {**_row("card-A", ["S-001", "B-002"]), "max": 4700000}
    expected, by_max = _copied([row, {**row, "objective": "max"}])
    assert expected.startswith("Every song · team #1 · 4264092\n")
    assert by_max.startswith("Every song · team #1 · Average Max 4700000\n")
    assert expected.splitlines()[1:] == by_max.splitlines()[1:]


def test_a_row_with_a_setup_per_song_copies_what_its_detail_is_on():
    """One song: its figure, its slot order and its own boards and cards, the bench's nodes with them (the
    row's one setup where the song has none better). "Every song, one setup": that setup and its own
    average. Nothing until the detail is there."""
    order = ["m5", "m4", "m3", "m2", "card-00028-5-uniq-0121-00"]
    fig = {
        "value": 2900000,
        "song_max": 3100000,
        "member_order": order,
        "board_state": {"chr-00028": {"nodes": ["S-001"], "slots": {"S-001": "card-Z"}}},
        "bench_slots": {"chr-00001": {"S-002": "card-Y"}},
        "bench_nodes": {"chr-00001": ["S-001", "Y-004"]},
    }
    row = {
        **_row("card-A", ["S-001", "B-002"]),
        "setup": "song",
        "common": {"expected": 4100000, "max": 4500000},
    }

    def on(song, own, **more):
        return {**row, "detail": {"song": song, "fig": {**fig, "own": own}, **more}}

    planned = {"own": True, "planned": True}
    waiting, failed, own, hard, same, one, by_max = _copied(
        [
            row,
            {**row, "detail": {"song": "m0007", "err": "no chart"}},
            on("m0007", planned),
            on("m0007", planned, body={"difficulty": "HARD"}),
            on("m0007", {"own": False}),
            on("one", None),
            {**on("m0007", planned), "objective": "max"},
        ]
    )
    assert waiting == "toast: Wait for the team's details to load, then copy"
    assert failed == "toast: This team's details could not be read: nothing was copied"
    assert own.startswith("m0007 · team #1 · Expected 2900000 · Max 3100000\n") and hard.startswith(
        "m0007 (Hard) · team #1 · "
    )
    assert [line.split(" (")[0] for line in own.split("\n")[2:4]] == ["1. m5", "2. m4"]
    assert "S-001 card-Z" in own and "S-002 card-Y" in own and "Tokino Sora: 2 nodes: S-001 Y-004" in own
    assert "one setup for every song" not in own and "B-002" not in own
    assert same.startswith("m0007 · ") and "Himemori Luna: 2 nodes: B-002 S-001" in same
    assert one.startswith("Every song, one setup · team #1 · 4100000\n") and "1. " not in one
    assert "Himemori Luna: 2 nodes: B-002 S-001" in one and "card-Z" not in one
    assert by_max.startswith("m0007 · team #1 · Max 3100000 · Expected 2900000\n")


def test_a_setup_within_the_wallet_copies_the_bench_boards_nodes():
    """A row planned within the wallet names every bench board's nodes (`bench_nodes`): the
    same setup with one bench node less to buy is another text."""
    bought = {"chr-00001": ["S-001", "Y-004", "B-002"], "chr-00002": ["S-001"]}
    less = {"chr-00001": ["S-001", "B-002"], "chr-00002": ["S-001"]}
    one, other = _copied(
        [_row("card-A", ["S-001", "B-002"], bought), _row("card-A", ["S-001", "B-002"], less)]
    )
    assert one != other
    assert (
        "Bench Holomem Boards:\n  Tokino Sora: 3 nodes: B-002 S-001 Y-004\n  chr-00002: 1 nodes: S-001" in one
    )
    assert "  Tokino Sora: 2 nodes: B-002 S-001" in other


def _song_row(detail: dict | None) -> dict:
    """A song's row as the list holds it (the search's member order, no setup of its own), with
    the detail the page has for it."""
    return {
        "source": "cached",
        "kind": "song",
        "leader": "card-00028-5-uniq-0121-00",
        "members": ["m1", "m2", "m3", "m4", "m5"],
        "ordered": False,
        "expected": 3000000,
        **({} if detail is None else {"detail": detail}),
    }


def test_a_songs_row_copies_the_order_boards_and_cards_its_detail_scored():
    """The detail plays another slot order than the list's and scores the row on its own boards
    and Connect cards: the text is the detail's, so the copied team is the one that scores the
    row's number. Until the detail has arrived nothing is copied, and nothing either when it
    could not be read: the list's order is never copied."""
    fig = {
        "member_order": ["m3", "m1", "m2", "m5", "m4"],
        "board_state": {
            "chr-00028": {"nodes": ["S-001", "B-002"], "slots": {"S-001": "card-00001-5-uniq-0000-00"}}
        },
        "bench_slots": {"chr-00001": {"S-002": "card-A"}, "chr-00002": {}},
    }
    other = {**fig, "bench_slots": {"chr-00001": {"S-002": "card-B"}}}
    served, other_cards, waiting, failed = _copied(
        [_song_row({"fig": fig}), _song_row({"fig": other}), _song_row(None), _song_row({"err": "no detail"})]
    )
    assert served.split("\n")[2:7] == ["1. m3 ()", "2. m1 ()", "3. m2 ()", "4. m5 ()", "5. m4 ()"]
    assert "\nHolomem Boards:\nHimemori Luna: 2 nodes: B-002 S-001" in served
    assert "  Connect: S-001 Bench Outfit (Tokino Sora)" in served
    assert "Bench Connect cards:\n  Tokino Sora: S-002 card-A" in served and "chr-00002" not in served
    assert other_cards != served and "S-002 card-B" in other_cards
    assert waiting == "toast: Wait for the team's details to load, then copy"
    assert failed == "toast: This team's slot order could not be read: nothing was copied"


@pytest.mark.parametrize("multi", [False, True])
def test_a_songs_row_names_its_figures_the_one_it_is_ranked_by_first(multi):
    """A song searched by Max copies its Max, named, then its Expected; one searched by the
    expectation the other way round. The Max is the detail's, as the page shows it."""
    fig = {"member_order": ["m1", "m2", "m3", "m4", "m5"], "board_state": {}, "song_max": 3400000}
    row = {**_song_row({"fig": fig}), "max": 3399999, "multi": multi}
    expected, by_max = _copied([row, {**row, "objective": "max"}])
    what = "MULTI SCORE contribution " if multi else ""
    assert expected.split("\n")[0] == f"Every song · team #1 · Expected {what}3000000 · Max 3400000"
    assert by_max.split("\n")[0] == f"Every song · team #1 · Max {what}3400000 · Expected 3000000"
    assert expected.split("\n")[1:] == by_max.split("\n")[1:]


def test_an_every_song_row_keeps_its_own_team_whatever_song_its_detail_shows():
    """An every-song row's detail is the team on ONE song: its slot order is that song's, so the
    row copies its own team and its one setup."""
    row = _row("card-A", ["S-001", "B-002"])
    detail = {
        "fig": {"member_order": ["m5", "m4", "m3", "m2", "card-00028-5-uniq-0121-00"], "board_state": {}}
    }
    plain, shown = _copied([row, {**row, "detail": detail}])
    assert plain == shown and "Holomem Boards: one setup for every song" in shown


EVENT_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const score = fs.readFileSync(process.argv[1], 'utf8'), event = fs.readFileSync(process.argv[2], 'utf8');
const lines = score.match(/^export function setupLines\([\s\S]*?^\}/m)[0].replace('export ', '');
const figure = event.match(/^function poolFigure\([\s\S]*?^\}/m)[0];
const handler = event.match(/^function copy\([\s\S]*?^\}/m)[0];
const exporter = event.match(/^function exportTeam\([\s\S]*?^\}/m)[0];
const rows = JSON.parse(process.argv[3]);
const copied = [];
const keyOf = r => r.leader.id + '|' + r.members.map(m => m.id).sort().join(',');
// the page's own map of details, by row key: each test row's `detail`
const details = new Map(rows.filter(r => r.detail).map(r => [keyOf(r), r.detail]));
const page = {
  fmt: String, details, keyOf,
  toast(text) { if (!/^(Team copied|Couldn't copy)$/.test(text)) copied.push('toast: ' + text); },
  isHighlight: song => song === 'highlight', isEP: S => S.goal === 'event_points', multiOn: S => !!S.multi, chartName: (_ctx, res) => res.chart,
  pointIndex: S => S.boosts,
  navigator: { clipboard: { writeText(text) { copied.push(text); return Promise.resolve(); } } },
  exportFile: (body, shown) => { files.push([shown.mode, shown.headline, shown.score]); },
};
const files = [];
page.headline = vm.runInNewContext('(' + event.match(/^function headline\([^\n]+/m)[0] + ')', page);
const run = vm.runInNewContext(lines + '; ' + figure + '; (' + handler + ')', page);
const save = vm.runInNewContext(figure + '; (' + exporter + ')', page);
const catalogue = new Map([['card-00001-5-uniq-0000-00', { id: 'card-00001-5-uniq-0000-00', member: 'Tokino Sora', costume_name: 'Bench Outfit' }]]);
for (const [i, row] of rows.entries()) {
  const c = { ctx: { song: () => ({ title: 'A Song' }), D: { cards: catalogue } }, S: { song: row.highlight ? 'highlight' : 'm0001', boosts: 1, goal: row.contribution || row.event_song_score ? 'event_song' : 'event_points', multi: !!row.contribution }, res: { chart: 'Hard 18' }, rows, byMax: !!row.byMax };
  run(c, i);
  if (row.detail && row.detail.fig) { details.get(keyOf(row)).body = row.detail.body || {}; save(c, i); } else files.push(null);
}
console.log(JSON.stringify([copied, files]));
"""


def _event_row(ids: str = "m", **over) -> dict:
    card = {
        "id": "card-00028-5-uniq-0121-00",
        "member": "Himemori Luna",
        "costume_name": "Regal Fluff Pastel",
    }
    members = [
        {"id": f"{ids}{k}", "member": f"Member {k}", "costume_name": f"Outfit {k}"} for k in range(1, 6)
    ]
    return {
        "leader": card,
        "members": members,
        "score": 2640479,
        "event_points": 2640479,
        "member_order": None,
        **over,
    }


def test_an_event_row_copies_the_order_boards_and_cards_its_detail_scored():
    """The Event page's own `copy` (`opt-event.js`): the slot order is the detail's before the
    row's, the boards and Connect cards are the detail's (or the row's own, served with it), and
    a Highlight row keeps the pool's order and copies no board of one song."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's copy handler cannot be run here")
    boards = {"chr-00028": {"nodes": ["S-001", "B-002"], "slots": {"S-001": "card-00001-5-uniq-0000-00"}}}
    fig = {
        "member_order": ["m3", "m1", "m2", "m5", "m4"],
        "board_state": boards,
        "bench_slots": {"chr-00001": {"S-002": "card-A"}},
    }
    # the whole pool on one setup: its own mean, not the list's (2640479), and its Event Pt
    pooled = {
        "pool": {"song_est": 2600000.4, "song_est_solo": 2500000.4, "multi_score": 2610000.4},
        "pointOptions": [{"points": [1]}, {"points": [777]}],
    }
    X, Y, Z = ([f"{c}{k}" for k in (3, 1, 2, 5, 4)] for c in "xyz")
    rows = [
        _event_row(member_order=["m5", "m4", "m3", "m2", "m1"], detail={"fig": fig}),
        _event_row("n", member_order=["n5", "n4", "n3", "n2", "n1"], board_state=boards, bench_slots={}),
        _event_row(member_order=["m2", "m1", "m3", "m4", "m5"], detail={"fig": fig}, highlight=True),
        _event_row(
            "w",
            detail={"fig": {**fig, "member_order": ["w3", "w1", "w2", "w5", "w4"], **pooled}},
            highlight=True,
        ),
        # the same row ranked by the MULTI SCORE contribution, and before its Event Pt are read
        _event_row("x", detail={"fig": {**fig, "member_order": X, **pooled}}, highlight=True, contribution=1),
        _event_row(
            "y", detail={"fig": {**fig, "member_order": Y, **pooled, "pointOptions": None}}, highlight=True
        ),
        # a row with its own setup for the pool is listed on it: the list's figure is the setup's
        _event_row(
            "z",
            detail={"fig": {**fig, "member_order": Z, **pooled}},
            highlight=True,
            common_board={"team": boards},
        ),
        # a row served without its detail (below the rows the search details), before it arrives
        _event_row("p"),
        _event_row("q", detail={"err": "no detail"}),
        _event_row(
            "s",
            highlight=True,
            event_song_score=2640479,
            event_points=777,
            member_order=[f"s{k}" for k in range(1, 6)],
            common_board={"team": boards},
            detail={"song": "m0342", "fig": {"value": 2700000.1}},
        ),
        # ranked by Max: the whole pool's Max on its one setup, the row's own Max, a pool song's Max
        _event_row(
            "u",
            detail={
                "fig": {
                    **fig,
                    "member_order": [f"u{k}" for k in range(1, 6)],
                    "pool": {**pooled["pool"], "song_max": 2650000.4},
                }
            },
            highlight=True,
            contribution=1,
            byMax=True,
        ),
        _event_row(
            "v",
            highlight=True,
            event_song_score=2640479,
            event_song_score_max=2690001,
            member_order=[f"v{k}" for k in range(1, 6)],
            common_board={"team": boards},
            detail={"song": "m0342", "fig": {"value": 2700000.1, "song_max": 2800000.2}},
            byMax=True,
        ),
    ]
    out = subprocess.run(
        [node, "-e", EVENT_RUN, str(STATIC / "opt-score.js"), str(STATIC / "opt-event.js"), json.dumps(rows)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    copied, files = json.loads(out.stdout)
    detail, own, one_song, highlight, contribution, early, setup, waiting, failed, solo, by_max, row_max = (
        copied
    )
    # the figure copied is the one of the setup copied
    figure = lambda text: text.split("\n")[0].split(" · ")[1:]  # noqa: E731
    assert figure(highlight) == ["Event Pt team #4", "777"]
    assert figure(contribution) == ["MULTI SCORE contribution team #5", "2610000"]
    assert figure(early) == ["Event Pt team #6", "mean score 2500000"]
    assert figure(setup) == ["Event Pt team #7", "2640479"] and "one setup for the whole pool" in setup
    assert figure(solo) == ["Event Song Score team #10", "2640479"]
    assert files[9] == ["Event Song Score", 2700000, 2700000]
    # ranked by Max: the Max is copied and filed, the expectation stays the file's score
    assert figure(by_max) == ["MULTI SCORE contribution (Max) team #11", "2650000"]
    assert files[10] == ["MULTI SCORE contribution (Max)", 2650000, 2600000]
    assert figure(row_max) == ["Event Song Score (Max) team #12", "2690001"]
    assert files[11] == ["Event Song Score (Max)", 2800000, 2700000]
    # the file of the same row carries that figure too
    assert files[3] == ["Event Pt", 777, 2600000]
    assert files[4] == ["MULTI SCORE contribution", 2610000, 2600000]
    assert files[5] == ["Mean score", 2500000, 2600000]
    assert files[6] == ["Event Pt", 2640479, 2640479]
    names = lambda text: [line.split(". ", 1)[1].split(" (")[0] for line in text.split("\n")[2:7]]  # noqa: E731
    # the song names the chart the rows are on: after the Hard check they may be Hard's
    assert detail.startswith("A Song (Hard 18) ·")
    assert detail.split("\n")[1] == "Leader: Regal Fluff Pastel (Himemori Luna)"
    assert names(detail) == ["Outfit 3", "Outfit 1", "Outfit 2", "Outfit 5", "Outfit 4"]
    assert "\nHolomem Boards:\nHimemori Luna: 2 nodes: B-002 S-001" in detail
    assert "  Connect: S-001 Bench Outfit (Tokino Sora)" in detail
    assert "Bench Connect cards:\n  Tokino Sora: S-002 card-A ()" in detail
    # nothing is copied for a row with neither: never the list's order with numbers
    assert waiting == "toast: Wait for the team's details to load, then copy"
    assert failed == "toast: This team's slot order could not be read: nothing was copied"
    # no detail yet: the order and the boards the row itself was served with
    assert names(own) == ["Outfit 5", "Outfit 4", "Outfit 3", "Outfit 2", "Outfit 1"]
    assert "Himemori Luna: 2 nodes: B-002 S-001" in own and "Bench Connect cards" not in own
    # Highlight with boards per song: never the team's cards alone, nor one song's boards; the whole
    # pool's detail is copied with its order and its boards
    assert one_song == "toast: Choose The whole pool in the team's details, then copy"
    assert (
        highlight.startswith("Highlight · Event Pt team #4 · 777\n")
        and "Himemori Luna: 2 nodes: B-002 S-001" in highlight
    )
    assert names(highlight) == ["Outfit 3", "Outfit 1", "Outfit 2", "Outfit 5", "Outfit 4"]


def _rebuilt(text: str) -> tuple[dict, dict]:
    """`({chr: nodes}, {chr: {socket: card}})` a player gets by following a copied text. The test's cards
    and holomems have no name of their own, so the text carries their ids."""
    nodes: dict = {}
    slots: dict = {}
    where = board = ""
    for line in text.split("\n"):
        if line.endswith(":") and not line.startswith(" "):
            where = line
        elif line.startswith("Bench Connect cards") or line.startswith("Bench Holomem Boards"):
            where = line
        elif ": one setup for " in line:
            where = "Holomem Boards:"
        elif " nodes: " in line and where in ("Holomem Boards:", "Bench Holomem Boards:"):
            board, count, listed = line.strip().split(": ", 2)
            nodes[board] = listed.split(" ")
            assert count == f"{len(nodes[board])} nodes"
        elif line.startswith("  Connect: ") or (where == "Bench Connect cards:" and line.startswith("  ")):
            if not line.startswith("  Connect: "):
                board = line.strip().split(": ", 1)[0]
            listed = line.split(": ", 1)[1].split(", ")
            slots[board] = {x.split(" ")[0]: x.split(" ")[1] for x in listed}
    return nodes, slots


SETUP = {
    "team": {
        "chr-00002": {"nodes": ["B-002", "R-003", "S-001"], "slots": {"S-001": "card-a", "S-004": "card-b"}},
        "chr-00019": {"nodes": ["B-001"], "slots": {}},
    },
    "bench_slots": {"chr-00012": {"S-001": "card-c"}, "chr-00023": {}},
    "bench_nodes": {
        "chr-00012": ["G-001", "Y-001"],
        "chr-00023": [f"Y-00{k}" for k in range(1, 10)],
    },
    "counts": {},
}


@pytest.mark.parametrize("page", ["highlight", "event", "event row", "score", "rating", "general"])
def test_a_copied_text_rebuilds_every_board_of_the_row_on_and_off_the_team(page):
    """Within the materials a row's score needs what its plan buys off the team too (here a yellow the
    player asked for and nine on a bench singer): following the text gives every board's nodes and
    every socket's card, on the Highlight and In general rows that carry their setup -- before any
    detail has come -- and on one song's, from the detail or from the row the search served whole."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's copy handler cannot be run here")
    order = ["m3", "m1", "m2", "m5", "m4"]
    served = {
        "member_order": order,
        "board_state": SETUP["team"],
        "bench_slots": SETUP["bench_slots"],
        "bench_nodes": SETUP["bench_nodes"],
    }
    if page in ("highlight", "event", "event row"):
        row = {
            "highlight": _event_row(
                common_board={**SETUP, "order": order}, member_order=order, highlight=True
            ),
            "event": _event_row(detail={"fig": served}),
            "event row": _event_row(**served),
        }[page]
        out = subprocess.run(
            [
                node,
                "-e",
                EVENT_RUN,
                str(STATIC / "opt-score.js"),
                str(STATIC / "opt-event.js"),
                json.dumps([row]),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=True,
        )
        (text,), _files = json.loads(out.stdout)
        assert [line.split(" (")[0] for line in text.split("\n")[2:4]] == ["1. Outfit 3", "2. Outfit 1"]
    else:
        # a Holomem Rating team for every song: its setup is the row's, its order the detail's
        song_row = _song_row({"fig": {"member_order": order} if page == "rating" else served})
        row = {
            "score": song_row,
            "rating": {**song_row, "commonBoard": SETUP},
            "general": {**_row("", []), "commonBoard": SETUP},
        }[page]
        (text,) = _copied([row])
    nodes, slots = _rebuilt(text)
    boards = {c: b["nodes"] for c, b in SETUP["team"].items()} | SETUP["bench_nodes"]
    assert nodes == boards
    held = {c: b["slots"] for c, b in SETUP["team"].items()} | SETUP["bench_slots"]
    assert {c: {s: card for s, card in v.items()} for c, v in slots.items()} == {
        c: v for c, v in held.items() if v
    }


PAGES_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const read = file => fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
const score = read(process.argv[1]), event = read(process.argv[2]);
const input = JSON.parse(process.argv[3]);
const lines = score.match(/^export function setupLines\([\s\S]*?^\}/m)[0].replace('export ', '');
// the pages' own code: the rows a Score search and a Holomem Rating answer are listed as, and
// each page's copy handler
const rowsOf = score.slice(score.indexOf('function rowsOf('), score.indexOf('function gotChart('));
const ratingRows = score.match(/^  const rows = ranking\.map\(r => \(\{[\s\S]*?^  \}\)\);/m)[0];
const copyScore = score.match(/^function copy\([\s\S]*?^\}/m)[0];
const copyEvent = event.match(/^function copy\([\s\S]*?^\}/m)[0];
const figure = event.match(/^function poolFigure\([\s\S]*?^\}/m)[0];
let out = [];
const held = new Map();
const keyOf = r => r.leader.id + '|' + r.members.map(m => m.id).sort().join(',');
const page = {
  fmt: String, assumptionsOf: () => null, teamKey: (l, m) => [l, ...m].join(','), chartName: () => 'Expert 26',
  toast(text) { if (!/^(Team copied|Couldn't copy)$/.test(text)) out.push('toast: ' + text); },
  navigator: { clipboard: { writeText(text) { out.push(text); return Promise.resolve(); } } },
  shownDetail: (S, T) => held.get(T.key) || {}, details: held, keyOf,
  headline: (S, r) => r.score, isHighlight: () => false, isEP: () => true, multiOn: () => false,
};
const ctx = { S: {}, song: () => ({ title: 'A Song' }), D: { cards: new Map() } };
const doc = { ranking: input.ranking, scope: 'song', ranked_by: 'max', difficulty: 'EXPERT', variant: 'one:max' };
const listed = {
  score: vm.runInNewContext(rowsOf + '; rowsOf(ctx, doc)', { ...page, ctx, doc }),
  rating: vm.runInNewContext('(function (ranking, doc, boards) {' + ratingRows + ' return rows; })', page)(input.ranking, doc, 'develop'),
};
const press = vm.runInNewContext(lines + '; (' + copyScore + ')', page);
const pressEvent = vm.runInNewContext(lines + '; ' + figure + '; (' + copyEvent + ')', page);
const answer = {};
for (const name of ['score', 'rating', 'event']) {
  const rows = name === 'event' ? input.event : listed[name];
  const all = () => { out = []; rows.forEach((row, i) => name === 'event'
    ? pressEvent({ ctx, S: { song: 'm0001' }, rows, byMax: false }, i)
    : press({ ctx, res: { doc, cards: new Map() }, rows, cardOf: () => null }, i)); return out; };
  held.clear();
  const before = all();
  for (const row of rows) held.set(name === 'event' ? keyOf(row) : row.key, { fig: input.detail });
  answer[name] = { rows: rows.length, before, after: all() };
}
console.log(JSON.stringify(answer));
"""


def test_copy_pressed_before_the_detail_copies_nothing_on_any_page():
    """Copy team pressed while the row's detail is still on its way, on the Score list, on a
    Holomem Rating answer and on the Event list (the pages' own row builders and handlers, run
    in Node): nothing reaches the clipboard, whatever order the list itself holds. Once the
    detail is there the same press copies the detail's slot order."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's copy handler cannot be run here")
    members = ["m1", "m2", "m3", "m4", "m5"]
    search = {"leader": "card-00028-5-uniq-0121-00", "best": 1.0, "song_max": 2.0, "refined": False}
    boards = {"chr-00028": {"nodes": ["S-001"], "slots": {}}}
    ranking = [
        {**search, "members": members, "member_order": None},
        # the list's own order (the search's) is not the detail's either
        {**search, "members": members[::-1], "member_order": ["m2", "m1", "m3", "m4", "m5"]},
        # one setup for every song (Holomem Rating, One team): the setup alone is not the order
        {
            **search,
            "members": members,
            "member_order": None,
            "difficulty": "HARD",
            "common_board": {"team": boards},
        },
    ]
    played = ["m3", "m1", "m2", "m5", "m4"]
    event = [
        {
            "leader": {"id": "card-00028-5-uniq-0121-00", "member": "Himemori Luna", "costume_name": "Regal"},
            "members": [{"id": m, "member": m.upper(), "costume_name": m} for m in order],
            "score": 1,
            "member_order": None,
        }
        for order in (members, members[::-1])
    ]
    out = subprocess.run(
        [
            node,
            "-e",
            PAGES_RUN,
            str(STATIC / "opt-score.js"),
            str(STATIC / "opt-event.js"),
            json.dumps(
                {
                    "ranking": ranking,
                    "event": event[:1],
                    "detail": {"member_order": played, "board_state": boards, "bench_slots": {}},
                }
            ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    assert {name: page["rows"] for name, page in got.items()} == {"score": 3, "rating": 3, "event": 1}
    for name, page in got.items():
        assert page["before"] == ["toast: Wait for the team's details to load, then copy"] * page["rows"], (
            name
        )
        assert len(page["after"]) == page["rows"], name
        for text in page["after"]:
            copied = [line.split(". ", 1) for line in text.split("\n")[2:7]]
            assert [n for n, _ in copied] == ["1", "2", "3", "4", "5"], name
            assert [who.split(" ")[0] for _, who in copied] == played, (name, text)
            assert "Holomem Boards" in text, name


SONGS_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const score = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const code = [/^export function fromRowDetail\([\s\S]*?^\}/m, /^async function perSongDetail\([\s\S]*?^\}/m, /^const SONG_FIELDS = .*$/m,
  /^async function finishSong\([\s\S]*?^\}/m, /^const songsOf = [\s\S]*?\}\;$/m, /^const ONE_SETUP = .*$/m].map(re => score.match(re)[0].replace(/^export /, '')).join('\n');
const asked = [];
const page = {
  postJSON: (url, body) => new Promise((ok, bad) => asked.push({ song: body.song, ok, bad })),
  basisOf: () => 'account', tsBasis: () => 'account', playOf: () => ({}), assumptionsOf: () => null, refineOf: r => r,
  boardDoc: async (c, T, i, det) => { det.doc = det.acct = {}; }, withDistribution: async det => { det.fig.distribution = {}; }, repaint() {},
};
const { perSongDetail, songsOf } = vm.runInNewContext(`${code}; ({ perSongDetail, songsOf })`, page);
(async () => {
  const songs = ['m1', 'm2', 'm3'].map(music_id => ({ music_id, difficulty: 'EXPERT' }));
  const ctx = { S: {}, D: { songs } }, T = { leader: 'L', members: [], chartKeys: ['m1/EXPERT', 'm2/HARD'], setup: 'song', plansSong: true };
  const det = {}, tick = () => new Promise(r => setImmediate(r));
  const open = song => { det.song = song; perSongDetail({ ctx }, T, 0, det); };
  // m1 left for m2 and opened again: two requests of m1, and the first fails after the second answered
  open('m1'); open('m2'); open('m1');
  asked[2].ok({ song_est: 20, song_max: 30, timeline: {} }); await tick();
  asked[0].bad(new Error('too late')); asked[1].ok({ song_est: 1, song_max: 1, timeline: {} }); await tick();
  const first = { err: det.err, value: det.fig && det.fig.value, asked: asked.map(a => a.song) };
  // another song and back: the first is there as it was, nothing asked again
  open('m2'); asked[3].ok({ song_est: 40, song_max: 50, timeline: {} }); await tick(); open('m1'); await tick();
  console.log(JSON.stringify({ first, again: det.fig.value, asked: asked.length, opened: [...det.opened.entries()], songs: songsOf(ctx, T).map(s => s.music_id), all: songsOf(ctx, {}).length }));
})();
"""


def test_a_song_opened_twice_keeps_the_last_answer_and_only_the_averages_songs_open():
    """Every song's detail (`perSongDetail`): an answer or a failure of a request that is no longer the
    row's last one changes nothing, though its song is on screen again; a song already open is not asked
    for again; and the songs offered are those of the row's average."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    out = subprocess.run(
        [node, "-e", SONGS_RUN, str(STATIC / "opt-score.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    assert got["first"] == {"err": None, "value": 20, "asked": ["m1", "m2", "m1"]}
    assert got["again"] == 20 and got["asked"] == 4
    assert got["opened"] == [
        ["m1/EXPERT", {"expected": 20, "max": 30}],
        ["m2/HARD", {"expected": 40, "max": 50}],
    ]
    assert got["songs"] == ["m1", "m2"] and got["all"] == 3


NAMES_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const score = fs.readFileSync(process.argv[1], 'utf8'), event = fs.readFileSync(process.argv[2], 'utf8');
const lines = score.match(/^export function setupLines\([\s\S]*?^\}/m)[0].replace('export ', '');
const copyScore = score.match(/^function copy\([\s\S]*?^\}/m)[0];
const copyEvent = event.match(/^function copy\([\s\S]*?^\}/m)[0];
const figure = event.match(/^function poolFigure\([\s\S]*?^\}/m)[0];
const catalogue = new Map(JSON.parse(process.argv[3]).map(c => [c.id, c]));
const copied = [];
const base = { fmt: String, toast() {}, shownDetail: (S, T) => T.detail || {},
  navigator: { clipboard: { writeText(text) { copied.push(text); return Promise.resolve(); } } } };
const ids = ['card-L', 'card-A', 'card-B', 'card-C', 'card-D', 'card-E'];
vm.runInNewContext(lines + '; (' + copyScore + ')', { ...base })({ ctx: { song: () => null, D: { cards: catalogue } },
  res: { cards: new Map() }, rows: [{ source: 'cached', kind: 'across', leader: ids[0], members: ids.slice(1), expected: 1 }],
  cardOf: id => catalogue.get(id) || null }, 0);
// the Event page's row carries its cards without a title: the catalogue's names them
const bare = id => { const { title, ...c } = catalogue.get(id); return c; };
const page = { ...base, details: new Map(), keyOf: () => 'k', isHighlight: () => false, isEP: () => true, multiOn: () => false,
  chartName: () => 'Hard 18', pointIndex: S => S.boosts };
page.headline = vm.runInNewContext('(' + event.match(/^function headline\([^\n]+/m)[0] + ')', page);
const row = { leader: bare(ids[0]), members: ids.slice(1).map(bare), member_order: ids.slice(1), board_state: {}, score: 1, event_points: 1 };
vm.runInNewContext(lines + '; ' + figure + '; (' + copyEvent + ')', page)({ ctx: { song: () => ({ title: 'A Song' }), D: { cards: catalogue } },
  S: { song: 'm0001', boosts: 1, goal: 'event_points' }, res: { chart: 'Hard 18' }, rows: [row], byMax: false }, 0);
console.log(JSON.stringify(copied));
"""


def test_copy_names_members_by_their_card_and_the_leader_by_her_outfit():
    """A member is named by her card's own name (the catalogue's `title`), the leader by her
    outfit; a card the catalogue gives no title falls back to its outfit."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's copy handler cannot be run here")
    cards = [
        {
            "id": "card-L",
            "member": "Shiori Novella",
            "costume_name": "Velvet Noir",
            "title": "Archived Night Pool",
        },
        {
            "id": "card-A",
            "member": "Momosuzu Nene",
            "costume_name": "Outdoor Vibe",
            "title": "Vibrant Shower of Fallen Gold",
        },
        {
            "id": "card-B",
            "member": "Usada Pekora",
            "costume_name": "Obsidian Lace",
            "title": "Whimsical Steps, Dressed to Shine",
        },
        {
            "id": "card-C",
            "member": "Robocosan",
            "costume_name": "Cloud-Padded Tartan",
            "title": "Autumn Date with High-Spec Me",
        },
        {
            "id": "card-D",
            "member": "Pavolia Reine",
            "costume_name": "Vibrant Peafowl",
            "title": "The Breeze of Ginkgo Trees",
        },
        {"id": "card-E", "member": "Anya Melfissa", "costume_name": "Dreamy Breeze Ease"},
    ]
    out = subprocess.run(
        [
            node,
            "-e",
            NAMES_RUN,
            str(STATIC / "opt-score.js"),
            str(STATIC / "opt-event.js"),
            json.dumps(cards),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    score, event = json.loads(out.stdout)
    for text in (score, event):
        assert "Leader: Velvet Noir (Shiori Novella)" in text
        assert "Archived Night Pool" not in text
        assert "Vibrant Shower of Fallen Gold (Momosuzu Nene)" in text
        assert "Whimsical Steps, Dressed to Shine (Usada Pekora)" in text
        assert "Outdoor Vibe" not in text and "Obsidian Lace" not in text
        assert "Dreamy Breeze Ease (Anya Melfissa)" in text
