"""In general on the Upgrades page, from the engine's command line to the answer it writes: the teams are planned by
the real task on one setup for every song, as the page asks for it (`every`). `general` at one difficulty is another
question, which has no plan.

The whole run needs the account's data."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from hbuilder import paths
from hbuilder.errors import MissingInput

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

pytest.importorskip("upgrades.engine")

from hbweb import jobs, upgrades  # noqa: E402 - after the folders are on the path

# the engine's own `main`, with fewer teams planned in each search
FEW_TEAMS = """
import sys
sys.path[:0] = sys.argv[1].split("|")
import plan_cut
plan_cut.GENERAL = plan_cut.SEARCHED = plan_cut.LISTED = plan_cut.Cut(3)
from upgrades import run
raise SystemExit(run.main(sys.argv[2:]))
"""


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_in_general_runs_to_its_end(tmp_path, objective):
    """The best team and one new card on it, each on a plan of its own: the base worth something, the card's gain
    confirmed, no warning."""
    try:
        jobs.require_search_inputs("account", materials=True)
    except MissingInput as exc:
        pytest.skip(str(exc))
    out = tmp_path / "answer.json"
    folders = "|".join(map(str, (paths.SRC, paths.TOOLS, paths.WEB_DIR, paths.REFRESH_DIR)))
    asked = ["--objectives", f"every:EXPERT:{objective}", "--limit", "1", "--blooms", "no", "--fresh"]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", HB_KEPT="off")
    env.pop("HB_STATE_DIR", None)
    run = subprocess.run(
        [sys.executable, "-c", FEW_TEAMS, folders, *asked, "--work", str(tmp_path), "--out", str(out)],
        cwd=paths.REPO,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    events = [
        json.loads(x[len(upgrades.MARK) :]) for x in run.stdout.splitlines() if x.startswith(upgrades.MARK)
    ]
    assert [e["message"] for e in events if e["type"] == "error"] == []
    assert run.returncode == 0 and events[-1]["type"] == "done", run.stderr[-2000:]
    doc = json.loads(out.read_text("utf-8"))
    ((key, answer),) = doc["evaluation"]["objectives"].items()
    assert key == f"every/EXPERT/{objective}"
    assert not doc["warnings"] and not doc["not_scored"]
    assert answer["base"] > 0
    assert [row["status"] for row in answer["actions"].values()] == ["confirmed"]
