"""`POST /api/board-plan-account {cards, song?, assumptions, board_state?}` — the whole
account's planned Holomem Boards for a team (every holomem, not just the six on the team),
the doc the Optimizer's board viewer draws. Skips when the gitignored dumps are absent.
    python -m pytest tools/web/test_board_plan_account_route.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

_STATIC = Path(__file__).resolve().parent / "static"

_TEAM = [
    "card-03001-5-uniq-0033-00",
    "card-00034-5-uniq-0027-00",
    "card-00031-5-uniq-0025-00",
    "card-00023-5-uniq-0019-00",
    "card-00030-4-cmmn-0000-00",
    "card-03009-4-cmmn-0000-00",
]


def _post(url, obj):
    req = urllib.request.Request(
        url, data=json.dumps(obj).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.mark.parametrize(
    "body",
    [
        {"cards": _TEAM[:5], "assumptions": {"boards": "plan"}},
        {"cards": _TEAM, "assumptions": {"boards": "as_is"}},
        {"cards": _TEAM, "assumptions": {"boards": "rebuilt"}},
    ],
)
def test_bad_requests_are_refused(web_base, body):
    status, doc = _post(web_base + "/api/board-plan-account", body)
    assert status == 400 and doc.get("error")


def test_every_holomem_comes_back_with_the_plan_overlaid(web_base):
    status, doc = _post(
        web_base + "/api/board-plan-account",
        {"cards": _TEAM, "song": "m0342", "assumptions": {"boards": "plan", "infinite": True}},
    )
    if status == 503:
        pytest.skip("skilltree/master/board_export dumps absent")
    assert status == 200, doc
    chrs = {c["chr"] for c in doc["characters"]}
    team = {"chr-" + c.split("-")[1] for c in _TEAM}
    assert team <= chrs and len(chrs) > len(team)  # the bench too, not only the six
    assert set(doc["team_chrs"]) == team
    for c in doc["characters"]:
        plan = c.get("plan") or {}
        nodes = {n["id"] for n in c.get("nodes") or []}
        assert set(plan.get("to_buy") or []) <= nodes and set(plan.get("to_sell") or []) <= nodes
    assert set(doc["changed"]) <= chrs


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_a_row_planned_within_the_wallet_is_shown_on_its_own_plan(web_base, objective):
    """The page sends the row's own detail request with the plan view (`row`): every board the
    view shows is the plan the detail scored -- for a row ranked by Max, the plan made for the
    Max -- so what it buys and resets is what the detail's cost counts."""
    import ondemand
    import row_detail

    levers = {
        "level": "max",
        "bloom": "account",
        "keep_higher": True,
        "sp_training": "4",
        "all_invited": False,
        "no_refund": False,
        "branches": "GBRY",
        "targets": [],
        "boards": "plan",
        "max_points": False,
        "infinite": False,
        "max_resets": None,
        "reset_min_gain": 0,
    }
    cards = [
        "card-00031-5-uniq-0105-00",
        "card-00031-5-uniq-0105-00",
        "card-00034-5-uniq-0027-00",
        "card-03001-5-uniq-0033-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0038-00",
    ]
    row = {
        "song": "m0342",
        "difficulty": "EXPERT",
        "basis": "account",
        "cards": cards,
        "refine": False,
        "assumptions": levers,
        "platform": "mobile",
        "auto": False,
        **({"objective": "max"} if objective == "max" else {}),
    }
    status, fig = _post(web_base + "/api/row-detail", row)
    if status != 200:
        pytest.skip(f"the row cannot be opened on this install: {fig}")
    status, doc = _post(
        web_base + "/api/board-plan-account",
        {
            "cards": cards,
            "song": "m0342",
            "assumptions": levers,
            "board_state": fig["board_state"],
            "bench_slots": fig.get("bench_slots"),
            "row": row,
        },
    )
    assert status == 200, doc
    whole, _optimal = row_detail.row_whole_plan(
        "account",
        "m0342",
        "EXPERT",
        cards[0],
        cards[1:],
        assumptions=ondemand.parse_assumptions(levers),
        play=("mobile", False),
        objective=objective,
    )
    shown = {c["chr"]: c for c in doc["characters"]}
    for chr_id, entry in whole.items():
        plan = shown[chr_id].get("plan") or {}
        assert set(plan.get("optimised_nodes") or ()) - {"S-001"} == set(entry["nodes"]) - {"S-001"}, chr_id
    # ... and its resets are the ones the detail's cost counts
    cost = fig["plan_cost"]
    assert cost["affordable"] is True
    assert sum(len((c.get("plan") or {}).get("to_sell") or ()) for c in doc["characters"]) == cost["resets"]
    # the Event page sends the boards off the team its detail states: the same view, nothing planned
    stated = {"bench_nodes": fig["bench_nodes"], "plan_optimal": fig["plan_optimal"]}
    body = {
        "cards": cards,
        "song": "m0342",
        "assumptions": levers,
        "board_state": fig["board_state"],
        "bench_slots": fig.get("bench_slots"),
        "common_board": stated,
    }
    status, same = _post(web_base + "/api/board-plan-account", body)
    assert status == 200 and same == doc
    # a request that is not this row's is refused, never answered with another plan
    status, bad = _post(
        web_base + "/api/board-plan-account",
        {"cards": cards, "song": "m0342", "assumptions": {**levers, "no_refund": True}, "row": row},
    )
    assert status != 200 and bad.get("error")


# the pages' own detail code in Node: what each asks the server for a row's board panel
_PANEL_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const score = fs.readFileSync(process.argv[1], 'utf8'), event = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(process.argv[3]);
const rowPlan = (score.match(/^export const rowPlan = .*$/m) || [''])[0].replace('export ', '');
const shared = re => score.match(re)[0].replace('export ', '');
const fromScore = shared(/^export function fromRowDetail\([\s\S]*?^\}/m);
const boardDoc = `${score.match(/^const boardDoc = .*$/m)[0]} ${shared(/^export function boardDocs\([\s\S]*?^\}/m)}`;
const songDetail = event.match(/^async function songDetail\([\s\S]*?^\}/m)[0];
(async () => {
  const out = [];
  for (const c of cases) {
    const asked = [];
    const page = {
      postJSON: async (url, body) => { asked.push([url, body]); return url === '/api/row-detail' ? c.detail : {}; },
      assumptionsOf: () => c.assumptions, eventAssumptions: () => c.assumptions, basisOf: () => 'account', baseOf: () => ({}),
      isMaxed: () => false, isEP: () => false, multiOn: () => false, maxRank: () => c.objective === 'max', poolKeys: () => [],
      withDistribution: async () => {}, repaint() {}, HL_POOL: 'pool',
    };
    const det = {}, cards = ['L', 'a', 'b', 'c', 'd', 'e'];
    if (c.page === 'score') {
      det.body = { song: 'm1', cards, objective: c.objective };
      Object.assign(page, { det, cards, d: c.detail, T: { commonBoard: c.common || null } });
      await vm.runInNewContext(`${rowPlan}; ${fromScore}; ${boardDoc}; det.fig = fromRowDetail(d);
        boardDoc({ ctx: { S: { song: 'm1' } } }, T, 0, det, d.board_state, cards)`, page);
    } else {
      const r = { leader: { id: 'L' }, members: cards.slice(1).map(id => ({ id })), ...(c.common ? { common_board: c.common } : {}) };
      Object.assign(page, { det, r, c: { S: { song: 'm1' }, res: { difficulty: 'EXPERT' }, ctx: {} } });
      await vm.runInNewContext(`${rowPlan}; ${songDetail}; songDetail(c, r, 0, det)`, page);
    }
    await new Promise(r => setImmediate(r));
    out.push({ err: det.err || null, off: !!det.offTeam, asked: asked.filter(a => a[0].startsWith('/api/board')) });
  }
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.parametrize("objective", ["expected", "max"])
@pytest.mark.parametrize("page", ["score", "event"])
def test_the_panel_shows_the_plan_the_row_is_scored_on_or_the_team_alone(page, objective):
    """The account's boards in a team's detail are the ones its score counts: the boards off the team
    its detail states, with nothing planned apart. With unlimited materials a detail states none, so
    the page asks for no plan and draws the team's six boards (Event too, whatever the ranking)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the pages' code cannot be run here")
    team = {"chr-1": {"nodes": ["S-001", "B-002"], "slots": {}}}
    off = {"chr-9": ["S-001", "G-004"]}
    detail = {"board_state": team, "song_est": 1, "bench_slots": {}}
    within = {"boards": "plan", "infinite": False}
    cases = [
        {"assumptions": within, "detail": {**detail, "bench_nodes": off, "plan_optimal": True}},
        # one setup for every song, or for a Highlight pool, bought within the materials
        {
            "assumptions": within,
            "detail": {**detail, "bench_nodes": off, "plan_optimal": False},
            "common": {"team": team, "bench_nodes": off},
        },
        {"assumptions": {"boards": "plan", "infinite": True}, "detail": detail},
        {"assumptions": {"boards": "plan", "infinite": True}, "detail": detail, "common": {"team": team}},
        {"assumptions": {"boards": "as_is"}, "detail": detail},
        # a song opened on a plan of its own, on a row that carries a setup
        {
            "assumptions": within,
            "detail": {**detail, "bench_nodes": off, "song_setup": {"own": True, "planned": True}},
            "common": {"team": team, "bench_nodes": off},
        },
        # every card maxed: the Event page draws no board panel
        {"assumptions": None, "detail": detail},
    ]
    out = subprocess.run(
        [
            node,
            "-e",
            _PANEL_RUN,
            str(_STATIC / "opt-score.js"),
            str(_STATIC / "opt-event.js"),
            json.dumps([{**c, "page": page, "objective": objective} for c in cases]),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    assert all(g["err"] is None for g in got), got
    plans = [[b for url, b in g["asked"] if url == "/api/board-plan-account"] for g in got]
    assert [len(p) for p in plans] == [1, 1, 0, 0, 0, 1, 0]
    drawn = [sum(url == "/api/board-doc" for url, _ in g["asked"]) for g in got]
    assert drawn == ([1] * 7 if page == "score" else [1, 1, 1, 1, 0, 1, 0])
    assert [g["off"] for g in got] == [False, False, True, True, False, False, False]
    own, setup = plans[0][0], plans[1][0]
    if page == "score":  # the row's own request: the server answers the plan its detail scores
        assert own["row"]["objective"] == objective and "common_board" not in own
        assert "row" in plans[5][0] and "common_board" not in plans[5][0]
    else:
        assert own["common_board"] == {"bench_nodes": off, "plan_optimal": True}
    assert setup["common_board"] == {"bench_nodes": off, "plan_optimal": False}


def test_a_connect_card_is_kept_only_where_it_connects_the_same_at_the_assumed_bloom(web_base):
    """The panel keeps the account's card in a socket where the plan's connects the same; with the cards
    assumed at bloom 5 that is judged at their level there. Two cards alike on the account, not at bloom
    5 (a 5-star one gains more): the panel shows the plan's card, on both routes."""
    from hbweb import basis, boardplan, config

    precompute = basis.load_precompute()
    captured = config.read_json(config.BOARD_STATE_PATH) or {}
    import ondemand

    assumed = {"boards": "plan", "bloom": 5}
    now, then = (boardplan.connect_groups(precompute, a) for a in (None, ondemand.parse_assumptions(assumed)))
    held = {
        (c, socket): card
        for c, v in captured.items()
        for socket, card in (v.get("slots") or {}).items()
        if card in now and "chr-" + card.split("-")[1] != c
    }
    found = next(
        (
            (chr_id, socket, card, other)
            for (chr_id, socket), card in sorted(held.items())
            for other in sorted(now)
            if other not in held.values() and now[other] == now[card] and then[other] != then[card]
        ),
        None,
    )
    if found is None:
        pytest.skip("no two Connect cards of this account part at bloom 5")
    chr_id, socket, card, other = found
    state = {chr_id: {"nodes": captured[chr_id]["nodes"], "slots": {socket: other}}}
    bench = {c: v["nodes"] for c, v in captured.items() if c != chr_id}

    def shown(route, levers):
        body = {"cards": _TEAM, "board_state": state, "basis": "account", "assumptions": levers}
        if route == "/api/board-plan-account":
            body["common_board"] = {"bench_nodes": bench}
        status, doc = _post(web_base + route, body)
        assert status == 200, doc
        board = next(c for c in doc["characters"] if c["chr"] == chr_id)
        return next(s["recommended_card"] for s in board["sockets"] if s["socket"] == socket)

    for route in ("/api/board-doc", "/api/board-plan-account"):
        assert shown(route, assumed) == other
        assert shown(route, {"boards": "plan"}) == card
