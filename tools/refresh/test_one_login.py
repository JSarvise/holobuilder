"""One refresh is one Auth/Login: the button's refresh, the full one and the sync button, each run
through the real `refresh_all.main` and the real `main` of every step that reads the account,
against a fake game server that takes only the token of the last login and counts them. No network,
no account file; every store is a temporary folder."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import account_snapshot as A  # noqa: E402
import event_cutoffs  # noqa: E402
import gacha_store as gs  # noqa: E402
import gacha_sync  # noqa: E402
import gacha_wire as gw  # noqa: E402
import holomem_rating  # noqa: E402
import inventory_snapshot  # noqa: E402
import refresh_all  # noqa: E402
import refresh_steps  # noqa: E402

TOKEN = "SECRET-TOKEN"
LIVE = b"\x0a\x09" + b"\x1a\x07" + b"\x0a\x05gacha"  # List{gacha_groups{gachas{gacha_id: "gacha"}}}
PULL = b"\x0a\x0b" + b"\x0a\x01A" + b"\x12\x04card" + b"\x18\x07"  # ListHistory{histories{A, card, 7}}
RATES = b"\x0a\x02\x08\x05"  # normal{rarity: 5}
ENDED = {"grpc-status": "16", "grpc-message": "GAME_AUTH_TOKEN_INVALID"}


class Game:
    """The server: one session per credential, the last login's."""

    def __init__(self):
        self.logins: list[bytes] = []
        self.calls: list[tuple[str, str | None]] = []
        self.current: dict[bytes, str] = {}
        self.login_error: Exception | None = None
        self.before = lambda path: None  # what happens in the game before a call is answered

    def login(self, host, cred, ident, mv):
        self.logins.append(cred)
        if self.login_error:
            raise self.login_error
        self.current[cred] = f"{TOKEN}-{cred.decode()}-{len(self.logins)}"
        return self.current[cred]

    def call(self, host, path, body, *, token=None, **kw):
        self.before(path)
        self.calls.append((path, token))
        if token not in self.current.values():
            return {}, dict(ENDED), b""
        answer = {
            gw.LIST: LIVE,
            gw.HISTORY: PULL,
            gw.NORMAL_PROB: RATES,
            gw.SELECT_PROB: RATES,
            "/rpc.api.User/Get": b"userdata",
        }.get(path, b"")
        return {}, {"grpc-status": "0"}, answer

    def own_logins(self) -> int:
        return self.logins.count(b"own")


@pytest.fixture
def game(monkeypatch, tmp_path):
    g = Game()
    for k in (*A.SESSION_ENV, A.SESSION_USERDATA_ENV, A.SESSION_FAILED_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(
        A, "load_credential", lambda acc: ("us.x", b"own") if acc == "main" else (f"{acc}.x", acc.encode())
    )
    monkeypatch.setattr(A, "client_headers", lambda acc: [])
    monkeypatch.setattr(A, "fetch_master_version", lambda host, ident: "mv")
    monkeypatch.setattr(A, "in_maintenance", lambda account="main": False)
    monkeypatch.setattr(A, "login", g.login)
    monkeypatch.setattr(A, "call", g.call)
    for name in ("frame", "seal", "unseal"):
        monkeypatch.setattr(A, name, lambda b: b)
    monkeypatch.setattr(A, "unframe", lambda d: [d])
    # what the account's steps make of a User/Get is theirs to test: here, that they got one
    snap = {"_collections": 1, "_account": "a", "cards": [{"card_id": "c"}]}
    monkeypatch.setattr(
        A, "decode_snapshot", lambda blob: snap if blob == b"userdata" else pytest.fail("blob")
    )
    for name in ("identify", "write_park_state", "write_holowork_state", "refresh_board_state"):
        monkeypatch.setattr(A, name, lambda *a, **k: None)
    monkeypatch.setattr(A, "resolve_levels", lambda s: 0)
    monkeypatch.setattr(A, "merge_collection", lambda s: True)
    monkeypatch.setattr(A, "diff_against_collection", lambda s: None)

    def reads(path):
        def read(host, token, ident, mv, **kw):
            _rh, tr, _d = A.call(host, path, b"", token=token)
            if tr["grpc-status"] != "0":
                raise RuntimeError(f"{path} rejected: grpc-status {tr['grpc-status']}")

        return read

    monkeypatch.setattr(A, "refresh_card_params", reads("/rpc.api.Card/GetParameters"))
    monkeypatch.setattr(A, "refresh_event_info", reads("/rpc.api.Event/ListEventInfo"))
    monkeypatch.setattr(A, "DUMPS", tmp_path)
    monkeypatch.setattr(A, "STATE", tmp_path / "state")
    monkeypatch.setattr(inventory_snapshot, "DUMPS", tmp_path)
    monkeypatch.setattr(inventory_snapshot, "OUT", tmp_path / "inventory.json")
    monkeypatch.setattr(
        inventory_snapshot, "items_from_userdata", lambda b: [{"item_id": "i", "quantity": 1}]
    )
    music = tmp_path / "music.json"
    music.write_text("[]")
    monkeypatch.setattr(holomem_rating, "MUSIC_JSON", music)
    monkeypatch.setattr(holomem_rating, "DUMPS", tmp_path)
    monkeypatch.setattr(holomem_rating, "OUT", tmp_path / "rating.json")
    monkeypatch.setattr(holomem_rating, "rating_songs", lambda m: [])
    monkeypatch.setattr(holomem_rating, "rated_holomems", lambda s: [])
    monkeypatch.setattr(holomem_rating, "decode_userdata", lambda b: (["song"], {}))
    monkeypatch.setattr(
        holomem_rating, "read_ranking", lambda h, t, i, m, _: reads("/rpc.api.Music/Rank")(h, t, i, m)
    )
    monkeypatch.setattr(event_cutoffs, "parse_event_info", lambda blob: [])
    monkeypatch.setattr(event_cutoffs.time, "sleep", lambda s: None)
    return g


SCRIPTS = {"account_snapshot", "inventory_snapshot", "holomem_rating", "gacha_sync", "event_cutoffs"}


@pytest.fixture
def run(monkeypatch, tmp_path, game):
    """`run(args)` -> (exit code, output) of `refresh_all.main(args)`. The steps that read the
    account run their own `main`, here, with the environment their process would get; the others
    are only noted in `run.steps`."""
    store = tmp_path / "gacha"
    steps: list[tuple[str, dict]] = []

    def child(cmd, env, cwd):
        script = Path(next(a for a in cmd if a.endswith((".py", ".ps1"))))
        steps.append((script.stem, env))
        if script.stem not in SCRIPTS or "--art-only" in cmd:
            return 0, ""
        argv = [str(script), *cmd[cmd.index(str(script)) + 1 :]]
        if script.stem == "gacha_sync":
            argv += ["--store", str(store)]
        out = io.StringIO()
        out.reconfigure = lambda **kw: None
        with monkeypatch.context() as m, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            m.setattr(sys, "argv", argv)
            for k, v in env.items():
                m.setenv(k, v)
            try:
                code = importlib.import_module(script.stem).main()
            except SystemExit as exc:
                code = exc.code
            except Exception as exc:  # noqa: BLE001 -- the process would end with a traceback
                print(f"{type(exc).__name__}: {exc}")
                code = 1
        assert TOKEN not in out.getvalue()  # whole, not only the last lines the refresh repeats
        return int(code or 0), out.getvalue()

    monkeypatch.setenv("HB_MASTER_NO_FETCH", "1")  # what `--offline` sets, put back afterwards
    monkeypatch.setattr(event_cutoffs, "STORE", tmp_path / "cutoffs")
    monkeypatch.setattr(refresh_all, "_run", child)
    monkeypatch.setattr(refresh_all, "missing_keys", lambda names: False)
    monkeypatch.setattr(refresh_all, "pictures_busy", lambda: None)
    monkeypatch.setattr(refresh_all, "hold_pictures_lock", lambda: None)
    monkeypatch.setattr(refresh_all, "start_pictures", lambda py, names, offline: f"later: {names}")
    monkeypatch.setattr(refresh_all, "probe_table", lambda args: _NoProbes())
    monkeypatch.setattr(refresh_all, "catalogue_records", lambda: {})
    monkeypatch.setattr(refresh_all, "catalogue_guard", lambda before: ([], False))
    monkeypatch.setattr(refresh_all, "owned_guard", lambda before: ([], False))
    monkeypatch.setattr(refresh_all, "merge_owned", lambda account: ([], False))
    monkeypatch.setattr(refresh_all, "hand_merge_report", lambda account: ([], False))

    def go(*args):
        out = io.StringIO()
        out.reconfigure = lambda **kw: None
        before = dict(os.environ)
        with contextlib.redirect_stdout(out):
            code = refresh_all.main(list(args))
        assert dict(os.environ) == before  # the token goes to the steps, never to this process
        assert TOKEN not in out.getvalue()
        return code, out.getvalue()

    go.steps, go.store = steps, store
    return go


class _NoProbes(dict):
    def __missing__(self, key):
        return lambda: refresh_all.Snap(key, Path(key), exists=False)


BUTTON = ("--merge-collection", "--account-only")
FULL = ("--merge-collection", "--pictures-later")
READS = ["account_snapshot", "inventory_snapshot", "holomem_rating", "gacha_sync", "event_cutoffs"]


@pytest.mark.parametrize("args", [BUTTON, FULL], ids=["button", "full"])
def test_a_refresh_logs_in_once_and_reads_the_account_and_the_pulls(run, game, args):
    code, out = run(*args)
    assert code == 0, out
    assert game.logins == [b"own"]
    assert sum(path == "/rpc.api.User/Get" for path, _ in game.calls) == 1
    assert len(gs.read_jsonl(run.store / gs.PULLS)) == 1
    # back to back, right behind the last step they need; nobody is signed in before them
    names = [name for name, _env in run.steps]
    first = names.index("account_snapshot")
    assert names[first : first + 5] == READS
    assert all(TOKEN not in str(env) for name, env in run.steps if name not in READS)
    assert out.index("the game can be opened again") < out.index("[run ] board ")


def test_the_buttons_answer_holds_the_pulls_and_no_token(run, game, monkeypatch):
    monkeypatch.syspath_prepend(str(refresh_all.REPO / "tools" / "web"))
    from hbweb import admin, config, scripts  # noqa: PLC0415

    monkeypatch.setenv("HB_APP_MODE", "1")
    monkeypatch.setattr(config, "read_json", lambda path: None)
    monkeypatch.setattr(scripts, "run_recon_script", lambda h, script, tag, args: run(*args))
    replies = []
    handler = type("Handler", (), {"reply_json": lambda self, code, obj: replies.append((code, obj))})()
    admin.refresh(handler)
    game.login_error = RuntimeError("login rejected")
    admin.refresh(handler)
    (code, read), (_code, refused) = replies
    assert (code, read["returncode"], read["gacha"]["returncode"]) == (200, 0, 0)
    assert read["gacha"]["summary"]["pulls"] == 1 and "note" not in read
    assert refused["returncode"] == 1 and refused["gacha"]["error"] == "login rejected"
    assert TOKEN not in json.dumps(replies) and game.logins == [b"own"] * 2  # one per press


def test_the_login_waits_for_the_first_step_that_needs_it(run, game, monkeypatch):
    seen = []
    real = refresh_all._run

    def child(cmd, env, cwd):
        seen.append((next(Path(a).stem for a in cmd if a.endswith((".py", ".ps1"))), len(game.logins)))
        return real(cmd, env, cwd)

    monkeypatch.setattr(refresh_all, "_run", child)
    run(*FULL)
    order = dict(seen)
    assert order["master_index_live"] == 0 and order["account_snapshot"] == 1


def test_guests_have_their_own_login_after_the_users_reads(run, game, tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "ranking_accounts.json").write_text("{}")
    assert run(*FULL)[0] == 0
    assert game.logins == [b"own", b"as", b"jp"]


def test_the_player_back_in_the_game_before_the_pulls_costs_no_login(run, game):
    def player_opens_the_game(path):
        if path == gw.HISTORY:
            game.current[b"own"] = "the game's own"

    game.before = player_opens_the_game
    code, out = run(*BUTTON)
    assert code == 0, out  # the account was read
    assert game.own_logins() == 1
    assert (
        f"Pulls not read: {gacha_sync.SESSION_ENDED}" in out
        and "  gacha         WARN exit 1" in out
        and "  account       ok" in out
    )
    assert not run.store.exists()  # nothing written


def test_the_player_back_during_the_rate_tables_keeps_the_pulls(run, game):
    def player_opens_the_game(path):
        if path == gw.SELECT_PROB:
            game.current[b"own"] = "the game's own"

    game.before = player_opens_the_game
    code, out = run(*BUTTON)
    assert code == 0 and "  gacha         ok" in out and game.own_logins() == 1
    assert len(gs.read_jsonl(run.store / gs.PULLS)) == 1
    assert gs.read_jsonl(run.store / gs.RATES) == []  # no half-read table


def test_a_refused_login_is_tried_once_and_every_step_says_why(run, game, monkeypatch):
    game.login_error = RuntimeError("login rejected: grpc-status 16 NOPE")
    code, out = run(*BUTTON)
    assert code == 1 and game.logins == [b"own"]
    monkeypatch.syspath_prepend(str(refresh_all.REPO / "tools" / "app"))
    from launcher import account_failure  # noqa: PLC0415 -- what the app's start screen shows

    shown = "\n".join(account_failure(out.splitlines()))
    assert "login rejected: grpc-status 16 NOPE" in shown and "FAILED" in shown
    assert "Pulls not read: login rejected: grpc-status 16 NOPE" in out
    assert "opened again" not in out


def test_a_failed_user_get_leaves_the_steps_the_token(run, game, monkeypatch):
    real, failed = A.fetch_userdata, []

    def once(*args):
        if not failed:
            failed.append(1)
            raise RuntimeError("User/Get rejected: grpc-status 13")
        return real(*args)

    monkeypatch.setattr(A, "fetch_userdata", once)
    code, out = run(*BUTTON)
    assert code == 0 and game.logins == [b"own"], out


@pytest.mark.parametrize("step", refresh_all.SESSION_STEPS)
def test_a_single_step_logs_in_once(run, game, step):
    assert run("--only", step)[0] == 0
    assert game.logins == [b"own"]


@pytest.mark.parametrize("args", [("--skip", ",".join(refresh_all.SESSION_STEPS)), ("--offline",)])
def test_a_run_that_reads_no_account_never_logs_in(run, game, args):
    run(*args)
    assert game.logins == []


def _sync(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["gacha_sync.py", *args])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **kw: None, raising=False)
    code = gacha_sync.main()
    out = capsys.readouterr().out
    assert TOKEN not in out
    return code, out


def test_the_sync_on_its_own_logs_in_once(game, monkeypatch, capsys, tmp_path):
    code, out = _sync(monkeypatch, capsys, "--no-art", "--store", str(tmp_path / "g"))
    assert code == 0 and game.logins == [b"own"]
    summary = json.loads(out.splitlines()[-1].removeprefix("SUMMARY "))
    assert (summary["pulls"], summary["banners"], summary["rates"]) == (1, 1, 1)


def test_the_sync_ended_by_another_sign_in_says_so_and_does_not_log_in_again(
    game, monkeypatch, capsys, tmp_path
):
    game.before = lambda path: game.current.clear() if path == gw.LIST else None
    code, out = _sync(monkeypatch, capsys, "--no-art", "--store", str(tmp_path / "g"))
    assert code == 1 and game.logins == [b"own"] and not (tmp_path / "g").exists()
    assert json.loads(out.splitlines()[-1].removeprefix("SUMMARY ")) == {"error": gacha_sync.SESSION_ENDED}


def test_the_sync_in_maintenance_ends_with_its_own_code(game, monkeypatch, capsys):
    def maintenance(host, ident):
        raise A.GameMaintenance("IN_MAINTENANCE")

    monkeypatch.setattr(A, "fetch_master_version", maintenance)
    code, out = _sync(monkeypatch, capsys, "--no-art")
    assert code == 3 and game.logins == [] and "maintenance" in out.splitlines()[-1]


def test_the_art_alone_asks_for_the_last_syncs_banners_without_a_login(game, monkeypatch, capsys, tmp_path):
    import gacha_art

    asked = []
    monkeypatch.setattr(gacha_art, "ensure_art", lambda ids, art_dir: asked.append(ids) or {})
    rows = [{"gacha_id": g, "synced_at": t} for g, t in (("old", 1), ("a", 2), ("b", 2))]
    gs.append_jsonl(tmp_path / gs.COUNTERS, rows)
    (tmp_path / gs.ALIASES).write_text(json.dumps({"closed": {"gacha_id": "c"}}))
    code, out = _sync(monkeypatch, capsys, "--art-only", "--store", str(tmp_path))
    assert code == 0 and asked == [["a", "b"], ["c"]]
    assert game.logins == [] and "SUMMARY" not in out  # the refresh's block is the sync's own
    assert _sync(monkeypatch, capsys, "--art-only", "--store", str(tmp_path / "none"))[0] == 0


def test_no_other_step_reaches_the_users_login():
    """A new step whose script logs in has to join SESSION_STEPS, or it would sign the player out
    a second time. The guests of event_cutoffs go through the same call with their own name."""
    reaches = set()
    for step in refresh_steps.STEPS:
        args = refresh_all.argparse.Namespace(
            python="py", account="main", merge_collection=True, account_only=False, force=False
        )
        args.dry_run_adds, args.connect_level = False, "auto"
        cmd = step.build(args)[0]
        script = next((Path(a) for a in cmd if a.endswith(".py")), None)
        text = script.read_text("utf8") if script else ""
        if any(w in text for w in (".session(", ".login(", "= login(", "import login")):
            if not {"--art-only", "--write-moves"} & set(cmd):  # these end before any login
                reaches.add(step.name)
    assert reaches == set(refresh_all.SESSION_STEPS)
    names = [s.name for s in refresh_steps.STEPS]
    first = names.index("account")
    assert tuple(names[first : first + 5]) == refresh_all.SESSION_STEPS
    assert not set(refresh_steps.PICTURE_STEPS) & set(refresh_all.SESSION_STEPS)
