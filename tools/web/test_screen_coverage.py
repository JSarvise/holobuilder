"""Which Holomem Rating runs the team screen answers. The screen's order of teams was compared with the
search before it for the runs marked `True`, and for no other: a run that is not here, or a new option, goes
to that search until it is compared. The page takes every song where the screen answers and five elsewhere,
so both are asked the same.

Every option there is has its line in `ASSUMPTIONS`, `FILTERS`, `PLAY` and `SENT`: a new one fails here until
somebody writes down whether the screen takes it."""

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import ondemand
import pytest
import rating_mode

STATIC = Path(__file__).resolve().parent / "static"

PAGE = {
    "goal": "rating", "rmode": "each", "rsort": "max", "rsongs": "auto", "cards": "asis", "boards": "develop",
    "maxpoints": False, "infmats": False, "allinvited": False, "norefund": False, "maxresets": "-1",
    "resetgain": "0", "branches": "GBRY", "targets": [], "alevel": "account", "abloom": "account",
    "aspt": "account", "keephigher": False,
}  # fmt: skip
SOCKET = {"chr": "chr-00001", "socket": "S-001", "mode": "keep"}
NODE = {"chr": "chr-00001", "node": "G-001", "mode": "buy"}

RUNS = [
    ({}, True),
    ({"cards": "maxed"}, True),
    ({"branches": "GY"}, True),
    ({"maxpoints": True}, True),
    ({"allinvited": True}, True),
    ({"infmats": True}, True),
    ({"targets": [NODE]}, True),
    ({"targets": [{**NODE, "mode": "keep"}]}, True),
    ({"targets": [SOCKET]}, True),
    ({"cards": "whatif", "alevel": "max", "abloom": "5", "aspt": "4"}, True),
    ({"cards": "whatif", "alevel": "60", "abloom": "3", "keephigher": True}, True),
    # unlimited materials: with branches and a socket kept, not with a node asked for
    ({"infmats": True, "branches": "GY"}, True),
    ({"infmats": True, "targets": [SOCKET]}, True),
    ({"infmats": True, "targets": [NODE]}, False),
    ({"infmats": True, "targets": [SOCKET, {**NODE, "mode": "keep"}]}, False),
    # resets that are scarce: a cap on them, a gain asked of each, materials that do not come back
    ({"maxresets": "0"}, False),
    ({"maxresets": "20"}, False),
    ({"maxresets": "1000"}, False),
    ({"resetgain": "0.01"}, False),
    ({"resetgain": "0.2"}, False),
    ({"norefund": True}, False),
    ({"maxresets": "0", "branches": "GY", "maxpoints": True}, False),
    # with unlimited materials the page sends none of the three
    ({"infmats": True, "norefund": True, "resetgain": "0.2", "maxresets": "0"}, True),
    ({"boards": "asis"}, False),
    ({"rsort": "expected"}, False),
    ({"rmode": "one"}, False),
]

# each field of `Assumptions`: a value that is not its default, and whether the screen takes it
ASSUMPTIONS = {
    "level": ("max", True),
    "bloom": (5, True),
    "sp_training": (4, True),
    "keep_higher": (True, True),
    "boards": ("as_is", False),
    "max_points": (True, True),
    "infinite": (True, True),
    "all_invited": (True, True),
    "max_resets": (20, False),
    "no_refund": (True, False),
    "branches": ("GY", True),
    "targets": ((("chr-00001", "G-001", "buy"),), True),
    "reset_min_gain": (0.01, False),
    "sockets": ((("chr-00001", "S-001"),), True),
}
# the screen takes every one of `Filters`: they choose its leaders, its pool and what it must hold
FILTERS = {"leader_member", "leader_card", "no_leader_overlap", "require", "exclude", "members_five_star"}
# each part of a `play`, in its order: a request's fields that set it, and whether the screen takes it
PLAY = [
    ({"platform": "pc"}, True),
    ({"auto": True}, True),
    ({"multi": True}, False),
    ({"power_up": 2000}, True),
    ({"formation": {"permil": 50, "chr_ids": ["chr-00001"]}}, False),
]
# what the page sends: the fields of `Assumptions`, with the sockets among the targets
SENT = set(ASSUMPTIONS) - {"sockets"}

RUN = r"""
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const [dir, states] = process.argv.slice(1);
const piece = (file, from) => {
  const source = readFileSync(`${dir}/${file}`, 'utf8'), at = source.indexOf(from);
  if (at < 0) throw new Error(`${file}: ${from}`);
  return source.slice(at, source.indexOf('\n}', at) + 2).replace(/^export /gm, '');
};
const code = [
  'const status = { screen: true, screen_maxed: true };',
  piece('opt-util.js', 'export function effective'),
  piece('opt-score.js', 'export function assumptionsOf'),
  piece('opt-rating.js', 'export function songCount'),
  '({ effective, assumptionsOf, songCount })',
].join('\n');
const basisOf = S => (S.cards === 'maxed' ? 'maxed' : 'account');
const page = vm.runInNewContext(code, { basisOf });
const answer = S => ({ songs: page.songCount(S), assumptions: page.assumptionsOf(page.effective(S)) });
console.log(JSON.stringify(JSON.parse(states).map(answer)));
"""


def asked(states: list[dict]) -> list[dict]:
    """For each state of the page's options: how many songs it takes, and the assumptions it sends."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own modules cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", RUN, STATIC.as_posix(), json.dumps(states)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_the_page_and_the_server_agree_on_the_runs_the_screen_answers(monkeypatch):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    states = [{**PAGE, **change} for change, _covered in RUNS]
    for (change, covered), got, state in zip(RUNS, asked(states), states):
        assert got["songs"] == ("all" if covered else "5"), change
        if state["rmode"] == "one":
            continue  # one team for every song never asks the screen
        sent = got["assumptions"]
        a = None if sent is None else ondemand.parse_assumptions(sent)
        basis = "maxed" if sent is None else "account"
        play = ondemand.parse_play({}, fever=0.0)
        assert ondemand.screen_covers(basis, a, state["rsort"], play) is covered, change


def test_every_option_says_whether_the_screen_takes_it(monkeypatch):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    assert {f.name for f in dataclasses.fields(ondemand.Assumptions)} == set(ASSUMPTIONS)
    assert {f.name for f in dataclasses.fields(ondemand.Filters)} == FILTERS
    plain = ondemand.Assumptions(boards="plan")
    mobile = ondemand.parse_play({})
    assert ondemand.screen_covers("account", plain, "max", mobile)
    for name, (value, covered) in ASSUMPTIONS.items():
        assert value != getattr(plain, name), name
        a = dataclasses.replace(plain, **{name: value})
        assert ondemand.screen_covers("account", a, "max", mobile) is covered, name
    whole = {k: v for fields, _covered in PLAY for k, v in fields.items()}
    assert len(ondemand.parse_play(whole)) == len(PLAY)
    for fields, covered in PLAY:
        play = ondemand.parse_play(fields)
        assert play != mobile, fields
        assert ondemand.screen_covers("account", plain, "max", play) is covered, fields


def test_the_page_sends_no_option_without_a_line():
    assert set(asked([PAGE])[0]["assumptions"]) == SENT


@pytest.mark.parametrize("teams", [1, 3, 5, 6, 10])
def test_more_teams_than_the_page_asks_go_to_the_search_before(teams, monkeypatch):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)

    class Asked(Exception):
        pass

    def engine_for(_difficulty):
        raise Asked

    opts = {"basis": "maxed", "objective": "max", "play": ondemand.parse_play({}), "teams": teams}
    songs = [{"music_id": "m0001", "difficulty": "EXPERT"}]
    if teams <= 5:
        with pytest.raises(Asked):
            rating_mode._screened_songs(songs, opts, engine_for, None, None)
    else:
        assert rating_mode._screened_songs(songs, opts, engine_for, None, None) is None


def test_a_cap_taken_off_gives_every_song_back_and_a_chosen_count_stays():
    capped = {**PAGE, "maxresets": "20"}
    chosen = {**capped, "rsongs": "8"}
    assert [x["songs"] for x in asked([PAGE, capped, {**capped, "maxresets": "-1"}, chosen])] == [
        "all",
        "5",
        "all",
        "8",
    ]


@pytest.mark.parametrize("cap", [0, 1, 20, 1000])
def test_a_cap_on_the_resets_is_never_the_screens(cap):
    for more in ({}, {"infinite": True}, {"max_points": True}, {"branches": "G"}):
        a = ondemand.Assumptions(boards="plan", max_resets=cap, **more)
        assert not ondemand.screen_covers("account", a, "max", ("mobile", False, 0.0))
