"""`GET /api/tower`: the stages with their names, and the account's progress."""

from __future__ import annotations

import json

from hbweb import config, tower

TOWERS = [{"data": {"id": "t", "type": "LiveTowerType_LIVE_TOWER_TYPE_PERMANENT", "startTime": "7"}}]
STAGES = [
    {
        "data": {
            "liveTowerId": "t",
            "number": 1,
            "musicIds": ["m9001"],
            "clearScore": "710000",
            "bonusCharacterIds": ["chr-90001"],
            "bonusCharacterScoreUpPermilUp": 100,
            "clearRewards": [
                {"resourceType": "ResourceType_RESOURCE_TYPE_STONE_TOTAL", "quantity": "100"},
                {
                    "resourceType": "ResourceType_RESOURCE_TYPE_ITEM",
                    "resourceId": "item-unnamed",
                    "quantity": "4",
                },
            ],
            "isSkipDisabled": True,
            "liveDeckEvaluationValueBenchmarkThresholdB": "427000",
        }
    }
]


def _point(monkeypatch, tmp_path, **files):
    for name in ("TOWER_PATH", "TOWER_STAGE_PATH", "SNAPSHOT_PATH"):
        path = tmp_path / f"{name}.json"
        if name in files:
            path.write_text(json.dumps(files[name]), encoding="utf-8")
        monkeypatch.setattr(config, name, path)


def test_without_the_tables_it_says_so(monkeypatch, tmp_path):
    _point(monkeypatch, tmp_path)
    got = tower._payload()
    assert got["available"] is False
    assert got["reason"]
    assert got["towers"] == []


def test_a_stage_with_what_the_page_shows(monkeypatch, tmp_path):
    mission = "mission-achievement-common-absolute_live_tower_stage_clear_count-t-0001"
    snapshot = {"missions": [{"mission_id": mission, "progress": 1}]}
    _point(monkeypatch, tmp_path, TOWER_PATH=TOWERS, TOWER_STAGE_PATH=STAGES, SNAPSHOT_PATH=snapshot)
    got = tower._payload()
    (one,) = got["towers"]
    assert (one["kind"], one["start_ms"], one["end_ms"], one["cleared"]) == ("PERMANENT", 7, None, 1)
    (stage,) = one["stages"]
    assert stage["unit"] == {"s": 0, "a": 0, "b": 427000}
    assert stage["must_play"] is True
    assert stage["bonus_members"][0]["icon"] == "/chricon/chr-90001"
    assert [(r["name"], r["quantity"]) for r in stage["rewards"]] == [("Star Cubes", 100), (None, 4)]
    # a song the tables do not name keeps its id, and one without charts offers none
    assert got["songs"]["m9001"]["title"] == "m9001"
    assert got["songs"]["m9001"]["charts"] == []


def test_it_names_the_searches_this_server_runs(monkeypatch):
    from hbweb import router  # noqa: PLC0415

    monkeypatch.setattr(router, "POST_ROUTES", {"/api/search": None})
    assert tower.supported_jobs() == []
    monkeypatch.setattr(router, "POST_ROUTES", {"/api/tower/run": None, "/api/tower/route": None})
    assert tower.supported_jobs() == ["run", "route"]


def test_the_route_answers_with_or_without_the_tables(web_base):
    import urllib.request  # noqa: PLC0415

    with urllib.request.urlopen(f"{web_base}/api/tower", timeout=30) as response:
        assert response.status == 200
        assert "available" in json.loads(response.read().decode("utf-8"))


def test_a_good_body_starts_a_job():
    """The launch itself: no search runs, the runner only says it was called."""
    import threading  # noqa: PLC0415

    started, replies, ran = [], [], threading.Event()

    class Asked:
        def read_json_body(self):
            return {"stage": 1}

        def reply_json(self, code, payload):
            replies.append((code, payload))

    def runner(job, opts):
        started.append(opts)
        job.done = True
        job.events.put({"type": "end"})
        ran.set()

    tower._start(Asked(), dict, runner, dict)
    ((code, payload),) = replies
    assert (code, payload["opts"], bool(payload["job_id"])) == (202, {"stage": 1}, True)
    assert ran.wait(10)
    assert started == [{"stage": 1}]
