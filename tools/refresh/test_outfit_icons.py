"""outfit_icons.py: each card's outfit key, and an extraction that only adds (no install, no network)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import octo_fetch  # noqa: E402
import outfit_icons as oi  # noqa: E402

REPO = HERE.parents[1]


def test_the_outfit_is_the_card_id_without_its_rarity():
    assert oi.outfit_key("card-00031-5-uniq-0105-00") == "00031-uniq-0105-00"
    assert oi.outfit_key("card-00027-4-cmmn-0000-00") == "00027-cmmn-0000-00"
    assert oi.outfit_key("card-04013-3-nrml-0083-00") == "04013-nrml-0083-00"
    assert oi.icon_name("card-00031-5-uniq-0105-00") == "img_cos_2d_thumb_00031-uniq-0105-00"
    for bad in ("card-00031-uniq-0105-00", "00031-5-uniq-0105-00", "card-0003-5-uniq-0105-00", "card-../x"):
        assert oi.outfit_key(bad) is None, bad


def test_every_catalogue_card_has_an_outfit_key():
    cards = REPO / "data" / "cards.json"
    if not cards.is_file():
        pytest.skip("no catalogue in this checkout")
    ids = [c["id"] for c in json.loads(cards.read_bytes())["cards"]]
    assert ids and all(oi.outfit_key(cid) for cid in ids)
    assert len({oi.outfit_key(cid) for cid in ids}) == len(ids)  # one outfit per card


class _Image:
    def __init__(self, name: str):
        self.name = name

    def convert(self, _mode: str):
        return self

    def save(self, path, _fmt, **_kw):
        Path(path).write_bytes(self.name.encode())


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    names = {f"img_cos_2d_thumb_0003{i}-uniq-0105-00": f"{i:032x}" for i in range(4)}
    cache = tmp_path / "cache"
    cache.mkdir()
    local = {}
    for name, md5 in list(names.items())[:3]:  # the game has shown three of the four
        (cache / md5).write_bytes(name.encode())
        local[md5] = str(cache / md5)
    monkeypatch.setattr(oi, "OUT", tmp_path / "outfit_icons")
    monkeypatch.setattr(oi, "FETCHED", tmp_path / "octo_fetched")
    monkeypatch.setattr(oi, "catalogue_names", lambda: dict(names))
    monkeypatch.setattr(octo_fetch, "local_cache_index", lambda: local)
    monkeypatch.setattr(
        octo_fetch, "_from_local", lambda idx, md5: Path(idx[md5]).read_bytes() if md5 in idx else None
    )
    monkeypatch.setattr(oi, "_texture", lambda body, name: _Image(name) if body == name.encode() else None)
    fetched = []
    monkeypatch.setattr(octo_fetch, "fetch", lambda todo: fetched.extend(todo))
    return names, fetched


def test_writes_what_the_cache_holds_and_lists_the_rest(fake):
    names, fetched = fake
    written, have, misses = oi.build()
    assert (written, have) == (3, 0)
    assert [n for n, _ in misses] == [sorted(names)[3]] and "--fetch" in misses[0][1]
    assert fetched == []  # offline unless asked
    assert sorted(p.stem for p in oi.OUT.glob("*.webp")) == sorted(names)[:3]
    assert not list(oi.OUT.glob(".*"))  # no temporary file left


def test_a_second_run_keeps_what_is_there_and_never_removes(fake):
    names, _ = fake
    oi.build()
    stray = oi.OUT / "img_cos_2d_thumb_09999-uniq-0001-00.webp"  # an outfit the catalogue dropped
    stray.write_bytes(b"x")
    kept = (oi.OUT / (sorted(names)[0] + ".webp")).stat().st_mtime_ns
    written, have, _ = oi.build()
    assert (written, have) == (0, 3)
    assert stray.is_file()
    assert (oi.OUT / (sorted(names)[0] + ".webp")).stat().st_mtime_ns == kept


def test_fetch_asks_the_cdn_only_for_what_the_cache_lacks(fake):
    names, fetched = fake
    oi.build(fetch=True)
    assert fetched == [sorted(names)[3]]


def test_status_writes_nothing(fake):
    _, fetched = fake
    written, have, misses = oi.build(status=True)
    assert (written, have, len(misses)) == (0, 0, 4)
    assert not oi.OUT.exists() and fetched == []


def test_a_fetched_bundle_is_used_only_when_its_md5_is_the_catalogues(fake):
    names, _ = fake
    last = sorted(names)[3]
    oi.FETCHED.mkdir()
    (oi.FETCHED / (last + ".bundle")).write_bytes(last.encode())  # md5 is not the catalogue's
    assert oi.build()[0] == 3
    names[last] = hashlib.md5(last.encode()).hexdigest()  # now it is
    written, have, misses = oi.build()
    assert (written, have, misses) == (1, 3, [])


def test_an_icon_that_cannot_be_saved_is_reported_and_leaves_no_temporary_file(fake, monkeypatch):
    def broken(self, path, _fmt, **_kw):
        Path(path).write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(_Image, "save", broken)
    written, _, misses = oi.build()
    assert written == 0 and sum(why.startswith("not saved") for _, why in misses) == 3
    assert not list(oi.OUT.iterdir())


def test_no_catalogue_is_said_and_not_counted_as_done(fake, monkeypatch, capsys):
    monkeypatch.setattr(oi, "catalogue_names", lambda: {})
    monkeypatch.setattr(sys, "argv", ["outfit_icons.py"])
    assert oi.main() == 0
    assert "no outfit icon checked" in capsys.readouterr().out
    assert not oi.OUT.exists()


def test_without_the_game_the_step_says_so_and_succeeds(fake, monkeypatch, capsys):
    monkeypatch.setenv("HB_NO_GAME", "1")
    monkeypatch.setattr(octo_fetch, "local_cache_index", lambda: {})
    monkeypatch.setattr(sys, "argv", ["outfit_icons.py"])
    assert not oi.game_cache_readable()
    assert oi.main() == 0
    out = capsys.readouterr().out
    assert "no game install" in out and out.count("MISS") == 4


def test_the_script_runs_without_a_game_install():
    env = {**os.environ, "HB_NO_GAME": "1"}
    run = subprocess.run(
        [sys.executable, str(HERE / "outfit_icons.py"), "--status"], env=env, capture_output=True, text=True
    )
    assert run.returncode == 0, run.stdout + run.stderr
