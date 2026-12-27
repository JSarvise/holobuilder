"""The page's refresh button must bring `state/collection.json` with it, read the account and the
pulls only, with one login, and say when a clone needs its full refresh or the pulls were not read.

The refresh button runs the collection merge, so `state/collection.json`
reflects the account's state. A bare `refresh_all.py` from the command line
does not merge unless asked to.

Why it matters: a refresh WITHOUT the merge leaves the collection stale while
every derived dump moves forward. The solver then goes on scoring a card (e.g.
Luna 5*, `card-00028-5-uniq-0023-00`) at **level 1** while the account has her
at **70** — so the tool's best-team answer silently cannot recommend her. A
staleness probe that only compared the SET of card ids would not notice,
because she is already in the set.

The merge is the single authorised writer (`account_snapshot.py
--merge-collection` -> `collection_from_snapshot`): it guesses nothing, every
value is the account's own read back from `User/Get`, and it backs up the file before every
merge (`dumps/collection_backups/`). The button only decides WHO invokes it.

    python -m pytest tools/web/test_refresh_merges_collection.py
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from hbweb import admin, config, gacha, scripts

REPO = Path(__file__).resolve().parents[2]


def test_the_refresh_route_passes_merge_collection():
    """A structural check on the source, deliberately: `admin.refresh` shells out to
    a subprocess that spends the account credential, so a test that RAN it would
    hit the live game. What can be checked without the network is that the argv
    the handler builds carries the flag."""
    source = (REPO / "tools" / "web" / "hbweb" / "admin.py").read_text(encoding="utf-8")
    refresh = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "refresh"
    )
    calls = [
        node
        for node in ast.walk(refresh)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "scripts.run_recon_script"
    ]
    assert len(calls) == 1, "refresh must start refresh_all.py through run_recon_script"
    assert ast.unparse(calls[0].args[1]) == "config.REFRESH_SCRIPT"
    assert config.REFRESH_SCRIPT.name == "refresh_all.py"
    # ...and it must reach the subprocess, not merely appear in a comment: the flag is a
    # string in the list bound to the argv the call passes.
    argv_name = ast.unparse(calls[0].args[3])
    bound = [
        node.value
        for node in ast.walk(refresh)
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == [argv_name]
    ]
    assert bound and isinstance(bound[0], ast.List), "could not find the subprocess argv in refresh"
    flags = [elt.value for elt in bound[0].elts if isinstance(elt, ast.Constant)]
    assert "--merge-collection" in flags, (
        "the refresh button must merge the account into state/collection.json; "
        "without it the solver keeps scoring stale card levels and says nothing"
    )


def test_refresh_all_still_defaults_the_flag_OFF_for_the_command_line():
    """The button runs the merge; the command line does not by default. A bare
    `python refresh_all.py` must NOT write the account's collection, so the
    exception stays one explicit caller rather than becoming the default."""
    source = (REPO / "tools" / "refresh" / "refresh_all.py").read_text(encoding="utf-8")
    marker = 'ap.add_argument(\n        "--merge-collection",'
    block = source.split(marker, 1)
    assert len(block) == 2, "could not find the --merge-collection argparse block"
    flag = block[1].split(")", 1)[0]
    assert 'action="store_true"' in flag
    assert "default=True" not in flag


NOW = 1_800_000_000.0
ACCOUNT_ARGS = ["--merge-collection", "--account-only"]


def refresh_output(verdict="ok (3s)", summary='{"pulls": 1}'):
    """What `refresh_all.py` prints of its gacha step, and its closing table."""
    return (
        f"[run ] gacha -- your pulls\n       | SUMMARY {summary}\n       -> {verdict}\n"
        f"\nSUMMARY\n  account       ok (4s)\n  gacha         {verdict}\n  gacha_art     ok (0s)\nall steps ok\n"
    )


OK = refresh_output()


class _Reply:
    """The handler, as far as `admin.refresh` uses it."""

    def reply_json(self, code, obj):
        self.code, self.obj = code, obj


class _Lock:
    def __init__(self, taken=False):
        self.taken, self.log = taken, []

    def acquire(self, blocking=True):
        assert blocking is False  # a page never waits behind a sync
        if not self.taken:
            self.log.append("acquired")
        return not self.taken

    def release(self):
        self.log.append("released")

    def locked(self):
        return self.log[-1:] == ["acquired"]


class _Folder:
    """A cutoff store holding `metas`, and the event list last read at `read_at`."""

    def __init__(self, metas=(), read_at=NOW):
        self.metas, self.read_at, self.asked = list(metas), read_at, None

    def glob(self, pattern):
        self.asked = pattern
        return self.metas

    def stat(self):
        return SimpleNamespace(st_mtime=self.read_at)


@pytest.fixture
def press(monkeypatch):
    """`press(...)` -> (the reply, the scripts started): one press of the button with these files on
    disk and `refresh_all.py` ending as given."""

    def go(*, app=False, code=0, out=OK, missing=(), held=(), metas=(), read_at=NOW, groups=()):
        started = []

        def run(h, script, tag, args=None, python=None):
            started.append((script.name, args))
            return code, out

        docs = {
            config.SNAPSHOT_PATH: {"cards": list(held)},
            config.CARDS_PATH: {"cards": [{"id": "card-a"}]},
            config.CARDS_ENRICHED_PATH: [{"id": "card-a"}, {"id": "card-refused"}],
            config.EVENT_BONUS_PATH: {"groups": [{"group_id": g} for g in groups]},
        }
        monkeypatch.setenv("HB_APP_MODE", "1") if app else monkeypatch.delenv("HB_APP_MODE", raising=False)
        monkeypatch.setenv("HB_ACCOUNT_HOST", "as.example")
        monkeypatch.setattr(config, "FULL_REFRESH", "refresh.cmd")
        monkeypatch.setattr(config, "missing_game_data", lambda: list(missing))
        monkeypatch.setattr(config, "read_json", lambda p: p if isinstance(p, dict) else docs[p])
        folder = _Folder(metas, read_at)
        monkeypatch.setattr(config, "CUTOFFS_STORE_DIR", folder)
        monkeypatch.setattr(config, "EVENT_INFO_PATH", folder)
        monkeypatch.setattr(admin.time, "time", lambda: NOW)
        monkeypatch.setattr(scripts, "run_recon_script", run)
        h = _Reply()
        admin.refresh(h)
        assert folder.asked in (None, "as/*.meta.json")  # the account's own region
        return h, started

    return go


@pytest.mark.parametrize("app", [True, False])
def test_the_button_reads_the_account_and_the_pulls_in_one_run(press, app):
    h, started = press(app=app, held=[{"card_id": "card-a", "level": 1}])
    assert started == [("refresh_all.py", ACCOUNT_ARGS)]
    assert (h.code, h.obj["returncode"]) == (200, 0)
    assert h.obj["gacha"] == {"returncode": 0, "summary": {"pulls": 1}}
    assert "note" not in h.obj


@pytest.mark.parametrize("app", [True, False])
def test_pulls_not_read_are_said_and_the_account_stays_refreshed(press, app):
    out = refresh_output("WARN exit 1 (1s; soft step, the refresh goes on)", '{"error": "signed out"}')
    h, _started = press(app=app, out=out)
    assert (h.code, h.obj["returncode"], h.obj["note"]) == (200, 0, "Pulls not read: signed out.")
    assert h.obj["gacha"] == {"returncode": 1, "summary": None, "error": "signed out"}
    # with the clone's own note after it, and a step that ended without a word
    both = press(out=out, held=[{"card_id": "card-new"}])[0].obj["note"]
    assert both == "Pulls not read: signed out. New cards: run refresh.cmd."
    h, _started = press(app=app, out="  gacha         WARN exit 9 (1s; soft)\n")
    assert h.obj["note"] == "Pulls not read: the gacha step ended with exit code 9."


def test_the_sync_buttons_lock_is_held_during_the_refresh_and_free_after_it(press, monkeypatch):
    held = []
    monkeypatch.setattr(config, "missing_game_data", list)
    real = gacha.refresh_block
    monkeypatch.setattr(gacha, "refresh_block", lambda *a: held.append(gacha.SYNC_LOCK.locked()) or real(*a))
    lock = _Lock()
    monkeypatch.setattr(gacha, "SYNC_LOCK", lock)
    press()
    assert lock.log == ["acquired", "released"] and held == [False]


def test_a_sync_already_running_keeps_the_pulls_to_itself(press, monkeypatch):
    lock = _Lock(taken=True)
    monkeypatch.setattr(gacha, "SYNC_LOCK", lock)
    h, started = press(out="  gacha         skipped (--skip)\n")
    assert started == [("refresh_all.py", [*ACCOUNT_ARGS, "--skip", "gacha,gacha_art"])]
    assert h.obj["returncode"] == 0 and "already running" in h.obj["gacha"]["error"]
    assert "note" not in h.obj and lock.log == []  # never released: it is the sync's


@pytest.mark.parametrize("app", [True, False])
@pytest.mark.parametrize("code", [1, 3, 4])
def test_a_failure_comes_out_whole(press, app, code):
    h, _started = press(app=app, code=code, out="!! exit 1\nDATE_CHANGED\n")
    assert (h.code, h.obj["returncode"], h.obj["stdout"]) == (200, code, "!! exit 1\nDATE_CHANGED\n")
    assert "error" in h.obj["gacha"]
    assert ("note" in h.obj) == (code == 1)  # maintenance and no constants say it all themselves


def test_a_clone_without_game_data_is_told_before_any_login(press):
    h, started = press(missing=[config.CHARTS_PATH])
    assert started == [] and h.code == 503
    assert h.obj == {"error": "No game data on this PC yet: run refresh.cmd."}
    assert press(app=True, missing=[config.CHARTS_PATH])[1]  # the app's comes from its server


@pytest.mark.parametrize("card", [{"card_id": "card-new", "level": 1}, {"card_id": "card-a"}])
def test_a_card_the_catalogue_or_the_level_tables_lack_asks_for_the_full_refresh(press, card):
    assert press(held=[card])[0].obj["note"] == "New cards: run refresh.cmd."
    assert press(held=[card], code=1)[0].obj["note"] == "New cards: run refresh.cmd."
    assert "note" not in press(held=[card], code=3)[0].obj  # nothing was read
    assert "note" not in press(held=[card], app=True)[0].obj


def test_a_card_the_full_refresh_could_not_add_does_not_ask_for_it_again(press):
    assert "note" not in press(held=[{"card_id": "card-refused", "level": 1}])[0].obj


def test_an_event_started_since_the_last_full_refresh_asks_for_it(press):
    ch = {
        "chapter_id": "e-012-chapter-01",
        "start_time": (NOW - 60) * 1000,
        "chapter_end_time": (NOW + 60) * 1000,
    }
    before, note = NOW - 3600, "New event: run refresh.cmd."
    assert press(metas=[ch], read_at=before)[0].obj["note"] == note
    assert "note" not in press(metas=[ch], read_at=before, app=True)[0].obj
    # the full refresh ran since it started, or already had its bonuses, or it has ended
    assert "note" not in press(metas=[ch], read_at=NOW)[0].obj
    assert "note" not in press(metas=[ch], read_at=before, groups=["bonus-e-012-chapter-01"])[0].obj
    ended = {**ch, "chapter_end_time": (NOW - 1) * 1000}
    assert "note" not in press(metas=[ended], read_at=before)[0].obj
    both = press(metas=[ch], read_at=before, held=[{"card_id": "card-new"}])[0].obj["note"]
    assert both == "New cards and new event: run refresh.cmd."


@pytest.mark.parametrize("error", [ValueError, RuntimeError])
def test_a_note_that_fails_leaves_the_answer_as_it_is(press, monkeypatch, error):
    def fails():
        raise error("unreadable")

    monkeypatch.setattr(admin, "_new_cards", fails)
    h, _started = press(code=1, out="the step's own error")
    assert (h.code, h.obj["returncode"], h.obj["stdout"]) == (200, 1, "the step's own error")
    assert h.obj["note"] == "Pulls not read: the refresh stopped before the pulls were read."


def test_missing_game_data_names_what_only_a_full_refresh_writes(monkeypatch, tmp_path):
    names = ("charts.json", "skilltree.json", "nodes.json")
    for const, name in zip(("CHARTS_PATH", "SKILLTREE_PATH", "NODE_MASTER_PATH"), names, strict=True):
        monkeypatch.setattr(config, const, tmp_path / name)
    monkeypatch.setattr(config, "MASTER_JSON_DIR", tmp_path)
    assert {p.name for p in config.missing_game_data()} == {
        *names,
        "main_Card.json",
        "main_CardLevel.json",
    }
