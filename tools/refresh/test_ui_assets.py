"""ui_assets.json: every picture the pages draw from /chrome/ and /ui/ has a source."""

from __future__ import annotations

import json
import os
import re
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ui_assets  # noqa: E402

REPO = HERE.parents[1]
SPEC = json.loads((HERE / "ui_assets.json").read_text("utf-8"))


def test_spec_shape():
    assert len(SPEC["sprites"]) > 200 and SPEC["copies"]
    for out, sprite in SPEC["sprites"].items():
        assert out.startswith(("card_chrome/", "ui_official/")) and out.endswith(".png"), out
        assert sprite and "/" not in sprite and os.path.splitext(os.path.basename(out))[0] == sprite
    for out, src in SPEC["copies"].items():
        assert out.startswith("ui_official/items/") and src.startswith("item_icons/")


def test_every_static_ui_path_the_pages_name_has_a_source():
    """A literal `/ui/<dir>/<file>` or `/chrome/<dir>/<file>` in the pages must be producible."""
    have = {out.split("/", 1)[1] for out in [*SPEC["sprites"], *SPEC["copies"]]}
    static = REPO / "tools" / "web" / "static"
    wanted = set()
    for f in static.iterdir():
        if f.suffix in (".js", ".html", ".css"):
            text = f.read_text("utf-8", errors="replace")
            text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S)  # examples in comments
            wanted |= set(re.findall(r"/(?:ui|chrome)/([a-z_]+/[A-Za-z0-9_.-]+\.(?:png|webp))", text))
    missing = sorted(w for w in wanted if w not in have)
    assert not missing, missing


def test_plan_skips_files_already_there(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_assets, "DUMPS", str(tmp_path))
    spec = {"sprites": {"card_chrome/a/x.png": "x", "card_chrome/a/y.png": "y"}, "copies": {}}
    (tmp_path / "card_chrome" / "a").mkdir(parents=True)
    (tmp_path / "card_chrome" / "a" / "x.png").write_bytes(b"png")
    want, _ = ui_assets.plan(spec, everything=False)
    assert want == {"y": ["card_chrome/a/y.png"]}
    assert set(ui_assets.plan(spec, everything=True)[0]) == {"x", "y"}


STAT_SPRITES = {
    f"ui_official/stat/ui_999_ico_{stat}{shade}.png"
    for stat in ("performance", "technique", "sense")
    for shade in ("", "_shadow")
}


def _fake_unitypy(sprites: dict[str, dict[str, bytes]]) -> types.SimpleNamespace:
    """A stand-in for UnityPy over `{bundle file: {sprite name: png bytes}}`: the calls
    `extract` makes (load, objects, type.name, peek_name, read().image.save)."""

    class Image:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def save(self, path: str) -> None:
            Path(path).write_bytes(self.data)

    class Obj:
        def __init__(self, name: str, data: bytes) -> None:
            self.type = types.SimpleNamespace(name="Sprite")
            self.name, self.data = name, data

        def peek_name(self) -> str:
            return self.name

        def read(self):
            return types.SimpleNamespace(image=Image(self.data))

    def load(path: str):
        content = sprites.get(os.path.basename(path), {})
        return types.SimpleNamespace(objects=[Obj(n, d) for n, d in content.items()])

    return types.SimpleNamespace(load=load, config=types.SimpleNamespace())


def test_the_stat_icons_are_extracted_into_ui_official_stat(tmp_path, monkeypatch):
    """Performance, Technique and Sense: the game's own icons (sprites `ui_999_ico_<stat>`
    and their shadows), written to dumps/ui_official/stat/ from a stand-in bundle."""
    assert STAT_SPRITES <= set(SPEC["sprites"])
    aa, dumps = tmp_path / "aa", tmp_path / "dumps"
    aa.mkdir()
    bundles = {
        "stat.bundle": {os.path.splitext(os.path.basename(o))[0]: o.encode() for o in STAT_SPRITES},
        "other.bundle": {"ui_999_ico_unrelated": b"x"},
    }
    for name in [*bundles, "notes.txt"]:
        (aa / name).write_bytes(b"")
    monkeypatch.setitem(sys.modules, "UnityPy", _fake_unitypy(bundles))
    monkeypatch.setattr(ui_assets, "DUMPS", str(dumps))
    monkeypatch.setattr(ui_assets.paths, "aa_dir", lambda: str(aa))

    want, _ = ui_assets.plan({"sprites": {o: SPEC["sprites"][o] for o in STAT_SPRITES}, "copies": {}}, False)
    found = ui_assets.extract(want)
    assert found == {SPEC["sprites"][o] for o in STAT_SPRITES}
    for out in STAT_SPRITES:
        assert (dumps / out).read_bytes() == out.encode()
    assert not (dumps / "ui_official" / "stat" / "ui_999_ico_unrelated.png").exists()


def test_the_stat_icons_reach_the_installed_app():
    """Everything under dumps/ui_official/ is synced content: the app receives the stat
    icons from the server with the rest of the UI sprites."""
    sys.path.insert(0, str(REPO / "tools" / "app"))
    import content_spec  # noqa: PLC0415

    for out in STAT_SPRITES:
        assert content_spec.kind_of(content_spec.D + out) == "sync", out
