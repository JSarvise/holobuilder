"""work_art.py: Holowork's covers, work icons and bait pictures, named by the master and taken
from the Octo catalogue (no game, no network: the fetch and the extraction are stand-ins)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import refresh_steps  # noqa: E402
import work_art as wa  # noqa: E402


def _export(folder: Path) -> Path:
    """The refresh's own master export: named fields."""
    folder.mkdir(parents=True, exist_ok=True)
    work = [{"id": f"w{n}", "data": {"id": f"w{n}", "assetId": f"work-00{n % 3 + 1}"}} for n in range(6)]
    bait = [
        {
            "id": "park_fishing_bait-008",
            "data": {"id": "park_fishing_bait-008", "thumb": "img_fishing_bait_thumb_bait-008"},
        }
    ]
    (folder / "main_Work.json").write_text(json.dumps(work), "utf-8")
    (folder / "main_ParkFishingBait.json").write_text(json.dumps(bait), "utf-8")
    return folder


def test_the_names_come_from_the_works_assets_and_the_bait_table(tmp_path):
    want = wa.wanted(_export(tmp_path / "holodori"))
    assert want == {
        "work-001.webp": ["img_work_thumb_work-001_lang-eng", "img_work_thumb_work-001"],
        "work-001_icon.webp": ["img_work_icon_work-001"],
        "work-002.webp": ["img_work_thumb_work-002_lang-eng", "img_work_thumb_work-002"],
        "work-002_icon.webp": ["img_work_icon_work-002"],
        "work-003.webp": ["img_work_thumb_work-003_lang-eng", "img_work_thumb_work-003"],
        "work-003_icon.webp": ["img_work_icon_work-003"],
        "bait-008.webp": ["img_fishing_bait_thumb_bait-008"],
        # no WorkDisplay: the board of area a01
        "head_area-a01.webp": ["img_work_head_area-a01"],
        "bg_area-a01.webp": ["img_work_bg_area-a01"],
    }


def test_the_board_pictures_come_from_every_area_workdisplay_names(tmp_path):
    folder = _export(tmp_path / "holodori")
    rows = [
        {
            "data": {
                "areaGroupingId": f"area_group-a0{n}",
                "headerAssetId": f"area-a0{n}",
                "backgroundAssetId": f"area-a0{n}",
            }
        }
        for n in (2, 1)
    ]
    (folder / "main_WorkDisplay.json").write_text(json.dumps(rows), "utf-8")
    assert wa.board_areas(folder) == ["area-a01", "area-a02"]
    want = wa.wanted(folder)
    assert want["head_area-a02.webp"] == ["img_work_head_area-a02"]
    assert want["bg_area-a01.webp"] == ["img_work_bg_area-a01"]


def test_the_header_and_background_keep_more_width_than_the_rest(tmp_path):
    from PIL import Image

    wide = Image.new("RGB", (3000, 100))
    for name, width in (("head_area-a01.webp", 2048), ("bg_area-a01.webp", 1600), ("work-001.webp", 1024)):
        wa._save_webp(wide, tmp_path / name)
        assert Image.open(tmp_path / name).width == width, name
    wa._save_webp(Image.new("RGB", (800, 100)), tmp_path / "head_area-a02.webp")
    assert Image.open(tmp_path / "head_area-a02.webp").width == 800  # never an upscale


def test_a_master_dump_with_numbered_fields_names_them_too(tmp_path):
    dump = tmp_path / "tables"
    dump.mkdir()
    (dump / "Work.json").write_text(
        json.dumps({"rows": [{"id": "w", "data": {"1": "w", "11": "work-005"}}]}), "utf-8"
    )
    (dump / "ParkFishingBait.json").write_text(
        json.dumps({"rows": [{"id": "b", "data": {"1": "b", "4": "img_fishing_bait_thumb_bait-001"}}]}),
        "utf-8",
    )
    # the export folder is empty: the dump answers
    want = wa.wanted((tmp_path / "holodori", dump))
    assert set(want) == {
        "work-005.webp",
        "work-005_icon.webp",
        "bait-001.webp",
        "head_area-a01.webp",
        "bg_area-a01.webp",
    }


def test_only_missing_pictures_are_fetched_and_a_failure_is_not_fatal(tmp_path, capsys):
    art = tmp_path / "work_art"
    art.mkdir()
    (art / "work-001.webp").write_bytes(b"old")
    want = {
        "work-001.webp": ["img_work_thumb_work-001_lang-eng"],
        "work-002.webp": ["img_work_thumb_work-002_lang-eng", "img_work_thumb_work-002"],
        "work-002_icon.webp": ["img_work_icon_work-002"],
        "bait-008.webp": ["img_fishing_bait_thumb_bait-008"],
    }
    asked: list[list[str]] = []

    def extract(bundle: Path, name: str):
        if name == "img_work_thumb_work-002_lang-eng":
            return None  # not in the bundle: the language-free name is tried next
        if name == "img_work_icon_work-002":
            raise ValueError("bad bundle")
        return f"IMG {name}"

    def save(img, dst: Path) -> None:
        dst.write_text(img, "utf-8")

    got = wa.ensure_art(want, art, fetch=asked.append, extract=extract, fetched=tmp_path, save=save)
    assert asked == [
        [
            "img_work_thumb_work-002_lang-eng",
            "img_work_thumb_work-002",
            "img_work_icon_work-002",
            "img_fishing_bait_thumb_bait-008",
        ]
    ]
    assert got == {
        "work-001.webp": "work-001.webp",
        "work-002.webp": "work-002.webp",
        "work-002_icon.webp": None,
        "bait-008.webp": "bait-008.webp",
    }
    assert (art / "work-001.webp").read_bytes() == b"old"
    assert (art / "work-002.webp").read_text("utf-8") == "IMG img_work_thumb_work-002"
    assert "bad bundle" in capsys.readouterr().out


def test_a_fetch_that_fails_is_a_printed_line(tmp_path, capsys):
    def fetch(names):
        raise OSError("offline")

    got = wa.ensure_art(
        {"work-001.webp": ["n"]}, tmp_path, fetch=fetch, extract=lambda b, n: None, fetched=tmp_path
    )
    assert got == {"work-001.webp": None} and "offline" in capsys.readouterr().out


def test_without_the_tables_the_step_skips_and_exits_0(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(wa, "MASTER_TABLES", (tmp_path,))
    assert wa.main([]) == 0
    assert "skipped" in capsys.readouterr().out


def test_the_refresh_runs_it_softly_after_the_tables_that_name_the_pictures():
    names = [s.name for s in refresh_steps.STEPS]
    step = next(s for s in refresh_steps.STEPS if s.name == "work_art")
    assert step.soft is True
    assert names.index("catalog") < names.index("holowork_tables") < names.index("work_art")
    assert {"ParkFishingBait", "WorkDisplay"} <= set(refresh_steps.HOLOWORK_TABLES)


def test_the_installed_app_receives_the_pictures():
    sys.path.insert(0, str(HERE.parent / "app"))
    import content_spec  # noqa: PLC0415

    assert content_spec.kind_of(content_spec.D + "work_art/work-003.webp") == "sync"
