"""The rail's Holowork icon is the game's own (`ui_999_ico_work`): the refresh's `ui_assets` step
extracts it with the other UI sprites listed in `ui_assets.json`, the app receives it from the
server, and the rail falls back to the previous icon while a refresh has not extracted it."""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ui_assets  # noqa: E402

REPO = HERE.parents[1]
SPEC = json.loads((HERE / "ui_assets.json").read_text("utf-8"))
WORK = "ui_official/nav/ui_999_ico_work.png"


def _unitypy(bundles: dict[str, dict[str, bytes]]) -> types.SimpleNamespace:
    """A stand-in for UnityPy over `{bundle file: {sprite name: png bytes}}`, with the calls
    `ui_assets.extract` makes."""

    class Obj:
        def __init__(self, name: str, data: bytes) -> None:
            self.type = types.SimpleNamespace(name="Sprite")
            self.name, self.data = name, data

        def peek_name(self) -> str:
            return self.name

        def read(self):
            data = self.data
            return types.SimpleNamespace(
                image=types.SimpleNamespace(save=lambda p: Path(p).write_bytes(data))
            )

    def load(path: str):
        return types.SimpleNamespace(
            objects=[Obj(n, d) for n, d in bundles.get(os.path.basename(path), {}).items()]
        )

    return types.SimpleNamespace(load=load, config=types.SimpleNamespace())


def test_the_holowork_icon_is_extracted_with_the_other_ui_sprites(tmp_path, monkeypatch):
    assert SPEC["sprites"][WORK] == "ui_999_ico_work"
    aa, dumps = tmp_path / "aa", tmp_path / "dumps"
    aa.mkdir()
    bundles = {
        "nav.bundle": {"ui_999_ico_work": b"work", "ui_999_ico_work_shadow": b"shadow"},
        "other.bundle": {"ui_999_ico_sync": b"sync"},
    }
    for name in bundles:
        (aa / name).write_bytes(b"")
    monkeypatch.setitem(sys.modules, "UnityPy", _unitypy(bundles))
    monkeypatch.setattr(ui_assets, "DUMPS", str(dumps))
    monkeypatch.setattr(ui_assets.paths, "aa_dir", lambda: str(aa))
    want, _ = ui_assets.plan({"sprites": {WORK: SPEC["sprites"][WORK]}, "copies": {}}, False)
    assert ui_assets.extract(want) == {"ui_999_ico_work"}
    assert (dumps / WORK).read_bytes() == b"work"
    assert sorted(p.name for p in (dumps / "ui_official" / "nav").iterdir()) == ["ui_999_ico_work.png"]


def test_the_holowork_icon_reaches_the_installed_app():
    sys.path.insert(0, str(REPO / "tools" / "app"))
    import content_spec  # noqa: PLC0415

    assert content_spec.kind_of(content_spec.D + WORK) == "sync"


def test_the_rail_draws_it_and_keeps_the_previous_icon_while_it_is_missing():
    shell = (REPO / "tools" / "web" / "static" / "hb-shell.js").read_text("utf-8")
    line = next(x for x in shell.splitlines() if 'id: "holowork"' in x)
    assert 'icon: "nav/ui_999_ico_work.png"' in line and 'fallback: "nav/ui_999_ico_sync.png"' in line
    assert "ico(s.fallback || s.icon)" in shell and "probe.onload" in shell
    assert "ui_official/nav/ui_999_ico_sync.png" in SPEC["sprites"]


def test_the_holowork_rank_sprites_are_extracted_and_reach_the_installed_app():
    """The Holowork atlas's rank circles, gauges and score plates come with the next refresh."""
    import content_spec  # noqa: PLC0415

    ranks = [f"ui_900_{kind}_{r}" for kind in ("circle", "gauge") for r in "dcbas"]
    for name in [*ranks, "ui_900_score_bg", "ui_900_score_bg_s"]:
        out = f"ui_official/work/{name}.png"
        assert SPEC["sprites"][out] == name
        assert content_spec.kind_of(content_spec.D + out) == "sync"


def test_the_holowork_star_and_difficulty_plates_are_extracted_and_reach_the_installed_app():
    """Holowork's own star draws an offer's stars; the difficulty plates are extracted and
    synced with it."""
    import content_spec  # noqa: PLC0415

    plates = [f"ui_900_thm_lv_bg_{s}_{x}" for s in ("landscape_s", "landscape_m", "vertical") for x in "abc"]
    for name in ["ui_900_img_star", *plates]:
        out = f"ui_official/work/{name}.png"
        assert SPEC["sprites"][out] == name
        assert content_spec.kind_of(content_spec.D + out) == "sync"


def test_an_offers_stars_are_text_until_the_games_star_loads():
    js = (REPO / "tools" / "web" / "static" / "hw-app.js").read_text("utf8")
    css = (REPO / "tools" / "web" / "static" / "holowork.css").read_text("utf8")
    assert 'whenLoaded("/ui/work/ui_900_img_star.png", "hw-star")' in js
    assert '<b>★${o.stars}</b>${"<i></i>".repeat(o.stars)}' in js
    assert (
        ".hw-slot .hw-stars i{display:none;" in css and ".hw-star .hw-slot .hw-stars i{display:block}" in css
    )
