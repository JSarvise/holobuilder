"""launcher + app_settings: the update verdict, the Settings checks and what reaches the server.
No window, no network."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))
import app_settings as st  # noqa: E402
import launcher  # noqa: E402


def test_update_verdict():
    remote = {"latest": "0.2.0", "min_version": "0.1.5"}
    assert launcher.update_state("0.2.0", remote) == "none"
    assert launcher.update_state("0.1.9", remote) == "available"
    assert launcher.update_state("0.1.4", remote) == "required"
    assert launcher.update_state("0.10.0", remote) == "none"  # numeric, not text, order
    assert launcher.update_state("dev", remote) == "dev"


def test_the_engine_keeps_its_port_unless_something_listens_on_it():
    import socket

    assert launcher.APP_PORT not in range(8731, 8752) and launcher.APP_PORT != 8799
    port = launcher.free_port()
    assert launcher.app_port(port) == port
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", port))
        taken.listen(1)
        other = launcher.app_port(port)
    assert other != port and other > 0


class _Engine:
    """A stand-in for the web server process: it listens on its port if it can bind it, else it
    has exited (as server.py does on a taken port)."""

    launches = iter(f"launch-{k}" for k in range(1000))

    def __init__(self, port: int, answering: dict):
        import socket

        self.launch = next(self.launches)
        self.sock = socket.socket()
        try:
            self.sock.bind(("127.0.0.1", port))
            self.sock.listen(1)
            self.code = None
            answering[port] = self.launch
        except OSError:
            self.sock.close()
            self.code = 2

    def poll(self):
        return self.code


def test_two_interleaved_starts_end_on_two_ports_each_with_its_own_engine(tmp_path, monkeypatch):
    port = launcher.free_port()
    monkeypatch.setattr(launcher, "APP_PORT", port)
    monkeypatch.setattr(launcher, "LOG", tmp_path / "server.log")
    # both copies pick the preferred port before either engine binds it
    assert launcher.app_port() == launcher.app_port() == port
    answering: dict[int, str] = {}
    engines: list[_Engine] = []

    def spawn(p, s, log):
        engines.append(_Engine(p, answering))
        return engines[-1]

    def launch_at(url):
        return answering.get(int(url.rsplit(":", 1)[1]))

    monkeypatch.setattr(launcher, "spawn_engine", spawn)
    monkeypatch.setattr(launcher, "engine_launch", launch_at)
    monkeypatch.setattr(launcher, "app_port", lambda: port)  # the choice made before either bound
    try:
        first, second = launcher.Api(), launcher.Api()
        url1 = first._start_server({})
        url2 = second._start_server({})
        assert url1 == f"http://127.0.0.1:{port}"
        assert url2 != url1
        assert first._server.launch == launch_at(url1) and second._server.launch == launch_at(url2)
        assert [e.code for e in engines] == [None, 2, None]  # the second copy's first engine exited
    finally:
        for e in engines:
            e.sock.close()


def test_an_engine_answering_for_another_launch_is_not_taken_for_its_own():
    import time

    class Proc:
        launch, n = "mine", 0

        def poll(self):
            self.n += 1
            return 2 if self.n > 3 else None

    # another engine ("theirs") answers on the port until this one exits: never "own"
    assert (
        launcher.wait_own_engine("http://127.0.0.1:1", Proc(), time.time() + 5, lambda url: "theirs")
        == "exited"
    )
    p = Proc()
    assert launcher.wait_own_engine("http://127.0.0.1:1", p, time.time() + 5, lambda url: "mine") == "own"


def test_settings_validation(tmp_path):
    cred = tmp_path / "C0FFEE"
    cred.write_bytes(b"\xef\xbb\xbf" + b"x" * 255)
    good = dict(st.DEFAULTS, credential_path=str(cred), server_token="t" * 64)
    assert st.validate(good) == {}
    assert "credential_path" in st.validate(dict(good, credential_path=""))
    small = tmp_path / "small"
    small.write_bytes(b"x" * 20)
    assert "not a credential" in st.validate(dict(good, credential_path=str(small)))["credential_path"]
    assert "region" in st.validate(dict(good, region="eu"))
    assert "server_url" in st.validate(dict(good, server_url="http://x"))


def test_env_carries_the_settings_and_never_reads_the_game():
    e = st.env(dict(st.DEFAULTS, credential_path="C:/c", region="jp", workers=6, cache_mb=0), base={})
    assert e["HB_NO_GAME"] == "1" and e["HB_APP_MODE"] == "1"
    assert e["HB_CREDENTIAL_FILE"] == "C:/c" and e["HB_ACCOUNT_HOST"] == "jp.game-hololive-dreams.com"
    assert e["HBUILDER_WORKERS"] == e["HBUILDER_WEB_WORKERS"] == "6"
    assert e["HB_CONTENT_CACHE_MB"] == "0"
    assert "HBUILDER_WORKERS" not in st.env(dict(st.DEFAULTS), base={})  # 0 = every thread
    off = st.env(dict(st.DEFAULTS), base={"HBUILDER_QUIET": "1", "HBUILDER_LOW_PRIORITY": "1"})
    # off by default, whatever the shell had
    assert off["HBUILDER_QUIET"] == off["HBUILDER_LOW_PRIORITY"] == "0"
    on = st.env(dict(st.DEFAULTS, quiet=True, low_priority=True), base={})
    assert on["HBUILDER_QUIET"] == on["HBUILDER_LOW_PRIORITY"] == "1"


def test_quiet_and_low_priority_are_on_or_off(tmp_path):
    good = dict(st.DEFAULTS, credential_path="", server_token="t" * 64)
    assert "quiet" not in st.validate(good) and "low_priority" not in st.validate(good)
    assert st.validate(dict(good, quiet="yes"))["quiet"] == "must be on or off"
    assert st.validate(dict(good, low_priority=1))["low_priority"] == "must be on or off"
    assert st.DEFAULTS["quiet"] is False and st.DEFAULTS["low_priority"] is False


def test_settings_from_before_quiet_mode_load_with_both_off(tmp_path, monkeypatch):
    """A settings file an older version wrote (no `quiet`, no `low_priority`) loads with both
    off, sends both off to the server, is valid, and saves them back off; turned on, they
    survive a save and a load."""
    monkeypatch.setattr(st, "SERVER_API", tmp_path / "server_api.json")  # save() writes it too
    old = {k: v for k, v in st.DEFAULTS.items() if k not in ("quiet", "low_priority")}
    path = tmp_path / "app_settings.json"
    path.write_text(json.dumps(dict(old, server_token="t" * 64, workers=6)), "utf8")
    s = st.load(path)
    assert s["quiet"] is False and s["low_priority"] is False and s["workers"] == 6
    assert not {"quiet", "low_priority"} & set(st.validate(s))
    e = st.env(s, base={})
    assert e["HBUILDER_QUIET"] == e["HBUILDER_LOW_PRIORITY"] == "0" and e["HBUILDER_WORKERS"] == "6"
    st.save(s, path)
    assert json.loads(path.read_text("utf8"))["quiet"] is False
    st.save(dict(s, quiet=True, low_priority=True), path)
    back = st.load(path)
    assert back["quiet"] is True and back["low_priority"] is True
    assert st.env(back, base={})["HBUILDER_QUIET"] == "1"


def test_park_scan_is_off_unless_turned_on(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "SERVER_API", tmp_path / "server_api.json")  # save() writes it too
    assert st.DEFAULTS["park_scan"] is False
    assert st.env(dict(st.DEFAULTS), base={})["HB_PARK_SCAN"] == "0"
    assert st.env(dict(st.DEFAULTS, park_scan=True), base={})["HB_PARK_SCAN"] == "1"
    cred = tmp_path / "C0FFEE"
    cred.write_bytes(b"x" * 255)
    good = dict(st.DEFAULTS, credential_path=str(cred), server_token="t" * 64)
    assert "park_scan" in st.validate(dict(good, park_scan="yes"))
    saved = st.save(dict(good, park_scan=True), tmp_path / "s.json")
    assert saved["park_scan"] is True and st.load(tmp_path / "s.json")["park_scan"] is True


def test_webview_cache_is_emptied_once_per_new_version(tmp_path):
    prof = tmp_path / "webview"
    cache = prof / "EBWebView" / "Default" / "Cache"
    keep = prof / "EBWebView" / "Default" / "Local Storage"
    for d in (cache, keep):
        d.mkdir(parents=True)
        (d / "f").write_text("x", "utf8")
    assert launcher.clear_webview_cache_after_update(prof, "0.1.59") is True
    assert not cache.exists() and (keep / "f").exists()  # localStorage stays
    cache.mkdir(parents=True)
    assert launcher.clear_webview_cache_after_update(prof, "0.1.59") is False
    assert cache.exists()  # same version: untouched
    assert launcher.clear_webview_cache_after_update(prof, "0.1.60") is True


def test_workers_setting_reaches_the_solver(monkeypatch):
    from hbuilder.solver import parallel

    monkeypatch.setenv("HBUILDER_WORKERS", "3")
    assert parallel.default_workers() == 3
    monkeypatch.setenv("HBUILDER_WORKERS", "")
    assert parallel.default_workers() >= 1


def _serve_versions(monkeypatch, docs, local="0.1.7"):
    """The server's version.json, one doc per check (signature accepted), for an app at `local`."""
    import io

    import signing

    seq = iter(docs)
    monkeypatch.setattr(
        launcher.urllib.request, "urlopen", lambda req, timeout=0: io.BytesIO(json.dumps(next(seq)).encode())
    )
    monkeypatch.setattr(signing, "verify", lambda data, sig, pub=None: None)
    monkeypatch.setattr(
        launcher.app_settings, "load", lambda: {"server_url": "https://x", "server_token": ""}
    )
    monkeypatch.setattr(launcher, "app_version", lambda: local)


def _page(api):
    calls = []

    class W:
        def evaluate_js(self, js):
            calls.append(js)

    api._window = W()
    return calls


def test_a_new_version_while_open_reaches_the_page(monkeypatch):
    """The update notice arrives with the app open, not only at start."""
    v8 = {"latest": "0.1.8", "min_version": "0.1.0", "notes": "n", "sig": "s"}
    _serve_versions(monkeypatch, [{"latest": "0.1.7", "min_version": "0.1.0", "sig": "s"}, v8, v8])
    api = launcher.Api()
    calls = _page(api)
    monkeypatch.setattr(api, "can_update", lambda: True)
    ticks = iter(range(3))
    monkeypatch.setattr(launcher.time, "sleep", lambda s: next(ticks))  # 3 polls, then StopIteration
    try:
        api._watch_updates()
    except StopIteration:
        pass
    assert len(calls) == 1 and "0.1.8" in calls[0]  # shown once, not on every poll
    assert api.pending_update()["latest"] == "0.1.8"
    monkeypatch.setattr(api, "can_update", lambda: False)  # a dev checkout never offers it
    assert api.pending_update() is None


def test_the_start_check_is_held_for_every_page(monkeypatch):
    """An optional update found by the start screen's check stays offered once the Optimizer
    opens: the pages read it from `pending_update` on load, with no poll needed."""
    _serve_versions(monkeypatch, [{"latest": "0.1.8", "min_version": "0.1.0", "notes": "n", "sig": "s"}])
    api = launcher.Api()
    monkeypatch.setattr(api, "can_update", lambda: True)
    assert api.pending_update() is None
    assert api.check_update()["state"] == "available"
    assert api.pending_update() == {"state": "available", "local": "0.1.7", "latest": "0.1.8", "notes": "n"}
    assert api.pending_update() is not None  # every page load, not once


def test_a_dismissed_notice_stays_hidden_until_a_newer_version(monkeypatch):
    v8 = {"latest": "0.1.8", "min_version": "0.1.0", "sig": "s"}
    v9 = {"latest": "0.1.9", "min_version": "0.1.0", "sig": "s"}
    _serve_versions(monkeypatch, [v8, v8, v9])
    api = launcher.Api()
    calls = _page(api)
    monkeypatch.setattr(api, "can_update", lambda: True)
    api.check_update()  # the start check
    assert api.dismiss_update() == {"ok": True}
    assert api.pending_update() is None  # on every page from now on
    ticks = iter(range(2))
    monkeypatch.setattr(launcher.time, "sleep", lambda s: next(ticks))
    try:
        api._watch_updates()  # 0.1.8 again, then 0.1.9
    except StopIteration:
        pass
    assert len(calls) == 1 and "0.1.9" in calls[0]
    assert api.pending_update()["latest"] == "0.1.9"


def test_no_update_and_no_server_offer_nothing(monkeypatch):
    _serve_versions(monkeypatch, [{"latest": "0.1.7", "min_version": "0.1.0", "sig": "s"}])
    api = launcher.Api()
    monkeypatch.setattr(api, "can_update", lambda: True)
    assert api.check_update()["state"] == "none" and api.pending_update() is None
    monkeypatch.setattr(
        launcher.urllib.request, "urlopen", lambda req, timeout=0: (_ for _ in ()).throw(OSError("offline"))
    )
    assert api.check_update()["state"] == "unknown" and api.pending_update() is None
    assert api.dismiss_update() == {"ok": True}  # nothing to dismiss is not an error


@pytest.mark.parametrize(
    "trouble", ["", "offline", "unsigned", "another exe", "names none", "no such program"]
)
def test_only_the_releases_own_installer_is_run(tmp_path, monkeypatch, trouble):
    """Anything else leaves the app open, with the exe that was there, and says where to get it."""
    import hashlib

    import setup_exe
    import signing

    new, old = b"MZ new", b"MZ old"
    exe = tmp_path / setup_exe.NAME
    exe.write_bytes(old)
    meta = {"latest": "0.3.1", "setup_url": "app/s.exe", "setup_sha256": hashlib.sha256(new).hexdigest()}
    if trouble == "names none":
        del meta["setup_sha256"]
    files = {"version.json": json.dumps({**meta, "sig": ""}).encode()}
    files["s.exe"] = b"MZ tampered" if trouble == "another exe" else new

    def urlopen(req, timeout=0):
        if trouble == "offline":
            raise OSError("offline")
        return io.BytesIO(files[req.full_url.rsplit("/", 1)[1]])

    ran: list = []

    def popen(cmd, **kw):
        if trouble == "no such program":
            raise FileNotFoundError("gone")
        ran.append(exe.read_bytes())

    def verify(data, sig):
        if trouble == "unsigned":
            raise signing.BadSignature("not ours")

    monkeypatch.setattr(launcher, "REPO", tmp_path / "app")
    monkeypatch.setattr(launcher.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(signing, "verify", verify)
    api = launcher.Api()
    stopped: list = []
    monkeypatch.setattr(api, "stop", lambda: stopped.append(1))
    got = api.update_now()
    if not trouble:
        assert got["ok"] and ran == [new] and stopped == [1]
        return
    assert not got["ok"] and ran == [] and stopped == []
    assert got["url"] == setup_exe.RELEASES_URL and "nothing was changed" in got["error"]
    assert exe.read_bytes() == (new if trouble == "no such program" else old)


def test_both_pages_show_what_update_now_answers():
    js = (HERE.parents[1] / "tools" / "web" / "static" / "hb-shell.js").read_text("utf8")
    for page in (js, (HERE / "ui" / "index.html").read_text("utf8")):
        after = page[page.index("update_now()") :]
        assert "r.error" in after and "r.url" in after and "_blank" in after


def test_the_shell_draws_the_notice_on_top_of_every_page():
    """hb-shell.js (on every page) puts the band first in <main> and its close button tells the
    launcher, which keeps it closed across pages; no per-page storage decides it."""
    js = (HERE.parents[1] / "tools" / "web" / "static" / "hb-shell.js").read_text("utf8")
    notice = js[js.index("window.hbUpdate = u =>") :]
    assert 'document.querySelector("main")' in notice and "host.prepend(el)" in notice
    assert "dismiss_update()" in notice and "update_now()" in notice
    assert "sessionStorage" not in js
    static = HERE.parents[1] / "tools" / "web" / "static"
    for page in (
        "optimizer",
        "event",
        "cards",
        "holoboard",
        "pulls",
        "parkview",
        "inventory",
        "achievements",
        "holowork",
    ):
        html = (static / f"{page}.html").read_text("utf8")
        assert '<script src="/hb-shell.js"></script>' in html and "<main" in html, page


def test_a_username_is_asked_only_when_the_server_says_one_is_missing(monkeypatch):
    import launcher as L

    api = L.Api()
    asked = []
    monkeypatch.setattr(api, "_emit", lambda **ev: asked.append(ev))
    for me in (
        {},
        {"status": "approved", "name": "x"},  # offline / older server
        {"status": "approved", "username": "nene"},  # already has one
        {"status": "revoked", "username": ""},
    ):
        monkeypatch.setattr(L, "server_me", lambda s, me=me: me)
        api._ask_username({})
    assert asked == []
    monkeypatch.setattr(L, "server_me", lambda s: {"status": "approved", "username": ""})
    monkeypatch.setattr(L, "server_set_username", lambda s, u: {"ok": u == "nene", "username": u})
    monkeypatch.setattr(L.app_settings, "load", lambda: {})
    import threading

    t = threading.Thread(target=api._ask_username, args=({},))
    t.start()
    for _ in range(100):
        if asked:
            break
        threading.Event().wait(0.01)
    assert asked[0] == {"step": "username", "state": "ask"}
    assert not api.set_username("x")["ok"] and t.is_alive()  # refused: still asking
    assert api.set_username("nene")["ok"]
    t.join(2)
    assert not t.is_alive() and asked[-1] == {"step": "username", "state": "done"}


def test_the_updater_is_started_without_pyinstallers_variables(monkeypatch):
    import launcher as L

    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\Temp\_MEI220522")
    monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
    monkeypatch.setenv("_MEIPASS2", r"C:\Temp\_MEI220522")
    monkeypatch.setenv("HB_KEEP_ME", "1")
    env = L.clean_env(reset=True)
    assert not [k for k in env if k.upper().startswith(("_PYI_", "_MEIPASS"))]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1" and env["HB_KEEP_ME"] == "1"
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in L.clean_env()


def test_an_unsigned_version_file_never_asks_for_an_update(monkeypatch):
    """Only the publisher's signature makes a version.json believable: an unsigned
    or altered one leaves the state 'unknown', never 'required'."""
    import io

    import signing

    def serve(doc):
        monkeypatch.setattr(
            launcher.urllib.request, "urlopen", lambda req, timeout=0: io.BytesIO(json.dumps(doc).encode())
        )

    monkeypatch.setattr(
        launcher.app_settings, "load", lambda: {"server_url": "https://x", "server_token": ""}
    )
    monkeypatch.setattr(launcher, "app_version", lambda: "0.1.0")
    serve({"latest": "9.9.9", "min_version": "9.9.9"})
    assert launcher.Api().check_update()["state"] == "unknown"
    serve({"latest": "9.9.9", "min_version": "9.9.9", "sig": "AAAA"})
    assert launcher.Api().check_update()["state"] == "unknown"
    monkeypatch.setattr(signing, "verify", lambda data, sig, pub=None: None)  # a valid signature
    serve({"latest": "9.9.9", "min_version": "9.9.9", "sig": "ok"})
    assert launcher.Api().check_update()["state"] == "required"


def test_diagnostics_hide_what_identifies_the_person(tmp_path, monkeypatch):
    """ "Copy diagnostics" text goes into public bug reports: no account file path,
    Steam ID, access key, Windows user folder or token-like run may reach it."""
    home = tmp_path / "Users" / "SomeName"
    cred = home / "AppData" / "cred"
    cred.parent.mkdir(parents=True)
    cred.write_bytes(b"x" * 255)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(launcher, "hardware", lambda: {"cores": 8, "threads": 16, "ram_gb": 32.0, "gpu": "G"})
    token = "Zm9vYmFyYmF6cXV4" * 4
    log = tmp_path / "server.log"
    log.write_text(f"start\nreading {cred}\nAuthorization: Bearer {token}\nlast line\n", "utf8")
    s = dict(st.DEFAULTS, credential_path=str(cred), steam_id="76561190000000000", server_token=token)
    text = launcher.diagnostics(s, engine="running", log=log)
    assert "account file set, exists" in text and "access key set" in text and "last line" in text
    assert "quiet off · low priority off" in text
    on = launcher.diagnostics(dict(s, quiet=True, low_priority=True), engine="running", log=log)
    assert "quiet on · low priority on" in on
    for secret in (str(cred), "SomeName", "76561190000000000", token):
        assert secret not in text


def test_the_settings_label_is_the_engines_own_number(monkeypatch):
    """The slider's "→ N" comes from the rule the engine starts its workers by
    (`parallel.choose_workers`), memory cap included, through `search_workers`; `boot` carries
    the number for the saved Settings."""
    from hbuilder.solver import parallel

    monkeypatch.setattr(launcher.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(parallel, "physical_cores", lambda: 8)
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: 8.0)  # holds 5
    api = launcher.Api.__new__(launcher.Api)
    cases = {(0, False): 5, (0, True): 5, (6, True): 6, (12, True): 8, (12, False): 12, ("x", True): 5}
    for (workers, quiet), expect in cases.items():
        assert api.search_workers(workers, quiet) == expect, (workers, quiet)
    for workers, quiet in ((0, False), (12, True), (6, True)):
        monkeypatch.setenv("HBUILDER_WORKERS", str(workers))
        monkeypatch.setenv(parallel.QUIET_ENV, "1" if quiet else "0")
        assert parallel.default_workers() == launcher.search_workers(workers, quiet)
    page = (Path(launcher.UI)).read_text("utf8")
    assert "pywebview.api.search_workers(" in page and "Math.min(" not in page
