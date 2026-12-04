import os
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

from hbuilder.domain import board_image
from hbuilder.solver import parallel_refine as pr


def test_physical_rows_keep_order_and_expose_readonly_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("HB_BOARD_IMAGE", "check")
    board_image.create(str(tmp_path))
    a, b = (board_image.Image(str(tmp_path)) for _ in range(2))
    try:
        rows = (("S-001", 130, ("A", "B"), ("x",)), ("S-002", 200, ("B",), ("y",)))
        first = a.rows("geometry", rows)
        second = b.rows("geometry", rows)
        assert first == second == pickle.loads(pickle.dumps(first)) == rows
        assert second.codes.readonly
        assert b.counts["", "geometry", "shared"] == 1
        for change in (rows[::-1], (("S-001", 131, ("A", "B"), ("x",)), rows[1])):
            assert b.rows("geometry", change) == change
        b.scope = b"other chart and cast"
        assert b.rows("geometry", rows) == rows
        assert b.counts["", "geometry", "published"] == 3
    finally:
        a.close()
        b.close()


def test_crashed_owner_never_reuses_image_and_next_sweep_reclaims_it(tmp_path):
    script = """
import os
from hbuilder.domain import board_image
from hbuilder.solver import parallel_refine as pr
folder = pr._new_store_dir()
board_image.create(folder)
image = board_image.Image(folder)
image.record('geometry', b'previous')
print(folder, flush=True)
os._exit(23)
"""
    src = str(Path(board_image.__file__).parents[2])
    env = dict(os.environ, PYTHONPATH=src, TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path))
    run = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, timeout=30)
    assert run.returncode == 23, run.stderr
    left = Path(os.fsdecode(run.stdout).strip())
    assert left.parent == tmp_path and left.is_dir()
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    board_image.create(str(fresh))
    image = board_image.Image(str(fresh))
    try:
        assert image.db.execute("SELECT count(*) FROM records").fetchone() == (0,)
        with pytest.raises(TypeError):
            image.record("geometry", b"new")[0] = 0
        assert pr.sweep_stale_temp(str(tmp_path)) == [str(left)]
        assert not left.exists() and fresh.exists()
    finally:
        image.close()
