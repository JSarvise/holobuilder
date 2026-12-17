"""The Achievements page's master tables in the refresh: every one has a schema message, and a
master that lacks one writes the others and fails only that soft step. Synthetic rows, no master.
"""

from __future__ import annotations

import json
import sys

import master_json
import refresh_steps


def test_every_achievement_table_has_a_message_in_the_schema():
    schema = master_json.load_schema()
    for t in refresh_steps.ACHIEVEMENT_TABLES:
        assert master_json.message_for(t, schema), t
    assert master_json.message_for("LangMission_Eng", schema) == "Lang"


def test_a_master_without_one_table_writes_the_others_and_the_step_stays_soft(tmp_path, monkeypatch):
    def render(table, renderer=None):
        if table == "Mission":
            raise KeyError("Mission: no such table in this master")
        return [{"id": f"{table}-1", "data": {"id": f"{table}-1"}}]

    monkeypatch.setattr(master_json, "OUT", tmp_path)
    monkeypatch.setattr(master_json, "render", render)
    monkeypatch.setattr(master_json.paths, "REPO", tmp_path.parent)
    monkeypatch.setattr(sys, "argv", ["master_json.py", *refresh_steps.ACHIEVEMENT_TABLES])
    assert master_json.main() == 1
    written = sorted(p.name for p in tmp_path.glob("main_*.json"))
    assert written == sorted(f"main_{t}.json" for t in refresh_steps.ACHIEVEMENT_TABLES if t != "Mission")
    assert (
        json.loads((tmp_path / "main_MissionProgress.json").read_text("utf8"))[0]["id"] == "MissionProgress-1"
    )
    step = next(s for s in refresh_steps.STEPS if s.name == "achievement_tables")
    assert step.soft is True


def test_an_empty_table_does_not_stop_the_tables_after_it(tmp_path, monkeypatch):
    """`Work` read with no rows is refused, and `WorkEvaluationRank` and `LangWork_Eng`, after it
    in the same run, are still written."""

    def render(table, renderer=None):
        return [] if table == "Work" else [{"id": f"{table}-1", "data": {"id": f"{table}-1"}}]

    monkeypatch.setattr(master_json, "OUT", tmp_path)
    monkeypatch.setattr(master_json, "render", render)
    monkeypatch.setattr(master_json.paths, "REPO", tmp_path.parent)
    monkeypatch.setattr(sys, "argv", ["master_json.py", *refresh_steps.HOLOWORK_TABLES])
    assert refresh_steps.HOLOWORK_TABLES[0] == "Work"
    assert master_json.main() == 1
    written = sorted(p.name for p in tmp_path.glob("main_*.json"))
    assert written == sorted(f"main_{t}.json" for t in refresh_steps.HOLOWORK_TABLES if t != "Work")
