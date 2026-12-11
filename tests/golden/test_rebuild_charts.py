"""`sandbox.rebuild_charts`: when it runs the chart rebuild inside a sandbox, and how it fails."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox  # noqa: E402


def _box(tmp_path: Path, script: str, sus: bool = True) -> Path:
    box = tmp_path / "box"
    cdn = box / sandbox.CHART_SOURCES_REL
    cdn.mkdir(parents=True)
    if sus:
        (cdn / "m0001_04.sus").write_text("#00002:4\n", encoding="utf-8")
    golden = box / "tests" / "golden"
    golden.mkdir(parents=True)
    (golden / "rebuild_charts.py").write_text(script, encoding="utf-8")
    return box


def test_a_snapshot_without_sus_keeps_its_frozen_charts(tmp_path):
    box = _box(tmp_path, "raise SystemExit(5)\n", sus=False)
    log = tmp_path / "rebuild.log"
    assert sandbox.rebuild_charts(box, dict(os.environ), log) is False
    assert not log.exists(), "nothing ran"


def test_the_rebuild_runs_inside_the_sandbox_and_is_logged(tmp_path):
    script = "import os\nopen('ran.txt', 'w').write(os.getcwd())\nprint('charts.json abc')\n"
    box = _box(tmp_path, script)
    log = tmp_path / "rebuild.log"
    assert sandbox.rebuild_charts(box, dict(os.environ), log) is True
    assert Path((box / "ran.txt").read_text()).resolve() == box.resolve()
    assert "charts.json abc" in log.read_text(encoding="utf-8")


def test_a_failed_rebuild_stops_the_run(tmp_path):
    box = _box(tmp_path, "import sys\nprint('boom', file=sys.stderr)\nraise SystemExit(3)\n")
    log = tmp_path / "rebuild.log"
    with pytest.raises(RuntimeError, match="chart rebuild failed"):
        sandbox.rebuild_charts(box, dict(os.environ), log)
    assert "boom" in log.read_text(encoding="utf-8")


def test_the_chart_files_are_compared_by_difficulty(tmp_path):
    import json  # noqa: PLC0415

    import golden  # noqa: PLC0415

    dumps = tmp_path / sandbox.DUMPS_REL
    dumps.mkdir(parents=True)
    note = {"t": 1.0}
    charts = {
        "m0001/EASY": {"difficulty": "EASY", "notes": [note]},
        "m0001/EXPERT": {"difficulty": "EXPERT", "notes": [note, note]},
        "m0002/EASY": {"difficulty": "EASY", "notes": [note, note, note]},
    }
    for name in golden.CHART_FILES:
        (dumps / name).write_text(json.dumps({"charts": charts}), encoding="utf-8")
    first = golden.chart_build(tmp_path, True)
    assert first["rebuilt"] is True
    assert set(first["sha256"]) == set(golden.CHART_FILES)
    assert {d: (v["charts"], v["notes"]) for d, v in first["difficulties"].items()} == {
        "EASY": (2, 4),
        "EXPERT": (1, 2),
    }
    # an EASY note moved: EASY's digest changes, EXPERT's does not
    charts["m0002/EASY"]["notes"][0] = {"t": 1.5}
    (dumps / "charts_all.json").write_text(json.dumps({"charts": charts}), encoding="utf-8")
    second = golden.chart_build(tmp_path, True)
    assert second["difficulties"]["EASY"]["sha256"] != first["difficulties"]["EASY"]["sha256"]
    assert second["difficulties"]["EXPERT"] == first["difficulties"]["EXPERT"]
    assert second["sha256"]["charts_all.json"] != first["sha256"]["charts_all.json"]


def test_the_chart_case_is_compared_by_every_golden_diff(tmp_path):
    import json  # noqa: PLC0415

    import golden  # noqa: PLC0415

    doc = {
        "rebuilt": True,
        "sha256": {name: "0" * 64 for name in golden.CHART_FILES},
        "difficulties": {"EASY": {"charts": 1, "notes": 2, "sha256": "1" * 64}},
    }
    # nothing in it is a field the golden strips
    assert golden.normalise(doc) == doc
    a, b = tmp_path / "a", tmp_path / "b"
    for side in (a, b):
        side.mkdir()
        (side / "search_song_maxed.json").write_text("{}", encoding="utf-8")
        (side / f"{golden.CHART_CASE}.json").write_text(golden._canon(doc), encoding="utf-8")
    assert golden.diff(a, b) == []
    assert golden.diff(a, b, {"search_song_maxed"}) == []
    moved = json.loads(json.dumps(doc))
    moved["difficulties"]["EASY"]["sha256"] = "2" * 64
    (b / f"{golden.CHART_CASE}.json").write_text(golden._canon(moved), encoding="utf-8")
    for groups in (None, {"search_song_maxed"}):
        bad = golden.diff(a, b, groups)
        assert len(bad) == 1 and bad[0].startswith(f"{golden.CHART_CASE}.json: $.difficulties.EASY.sha256")
