"""`HB_STATE_DIR`: a process may read a private copy of the state folder. Without the variable
every module reads the checkout's own `state/` exactly as before; with it, every module that reads
the state reads the private folder instead."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

PROBE = r"""
import json, sys
from pathlib import Path
repo = Path(sys.argv[1])
sys.path[:0] = [str(repo / p) for p in ("src", "tools/web", "tools/refresh")]
from hbuilder import paths
from hbweb import config
import leaf_inputs, board_plan_solver
print(json.dumps({
    "state": str(paths.STATE),
    "web_collection": str(config.COLLECTION_PATH),
    "leaf_collection": str(leaf_inputs.COLLECTION_PATH),
    "stamped": [r for r in board_plan_solver._STAMPED if r.startswith("state/")],
}))
"""


def _probe(env_state: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "HB_STATE_DIR"}
    if env_state is not None:
        env["HB_STATE_DIR"] = env_state
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", PROBE, str(REPO)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        cwd=str(REPO),
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_without_the_variable_the_state_is_the_checkouts():
    got = _probe(None)
    state = REPO / "state"
    assert Path(got["state"]) == state
    assert Path(got["web_collection"]) == state / "collection.json"
    assert Path(got["leaf_collection"]) == state / "collection.json"


def test_an_empty_variable_changes_nothing():
    assert Path(_probe("")["state"]) == REPO / "state"


def test_with_the_variable_every_reader_reads_the_private_folder(tmp_path):
    private = tmp_path / "state"
    private.mkdir()
    got = _probe(str(private))
    assert Path(got["state"]) == private
    assert Path(got["web_collection"]) == private / "collection.json"
    assert Path(got["leaf_collection"]) == private / "collection.json"


def test_the_plan_stamp_follows_the_state_folder(tmp_path, monkeypatch):
    """The board plan's cache stamp reads the collection where the process reads it."""
    sys.path[:0] = [str(REPO / "tools" / "refresh")]
    try:
        import board_plan_solver  # noqa: PLC0415

        from hbuilder import content_stamp, paths  # noqa: PLC0415
    finally:
        sys.path.remove(str(REPO / "tools" / "refresh"))
    stamped = [r for r in board_plan_solver._STAMPED if r.startswith("state/")]
    if not stamped:
        return
    (tmp_path / stamped[0][len("state/") :]).write_text("{}")
    monkeypatch.setattr(paths, "STATE", tmp_path)
    after = board_plan_solver._account_stamp()
    index = list(board_plan_solver._STAMPED).index(stamped[0])
    assert after[index] == content_stamp.of_file(tmp_path / stamped[0][len("state/") :])
