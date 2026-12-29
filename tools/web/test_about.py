"""No search starts without the compiled kernels, and every page says why."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

SEARCHES = (
    "/api/search",
    "/api/rating/run",
    "/api/event/run",
    "/api/tower/run",
    "/api/tower/route",
    "/api/upgrades/run",
)


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def post(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def launched(monkeypatch):
    """The jobs the routes would start, none of them run."""
    from hbweb import jobs

    started: list = []

    def launch(runner, opts, name):
        started.append(name)
        return jobs.Job(job_id="x")

    monkeypatch.setattr(jobs, "launch", launch)
    return started


def test_every_route_that_starts_a_search_is_stopped_without_the_kernels(web_base, launched, monkeypatch):
    from hbweb import about

    monkeypatch.setattr(about, "MISSING", {"cdvar": "no gcc on PATH"})
    for route in SEARCHES:
        code, doc = post(web_base + route, {"song": ""})
        assert code == 503 and doc["kernels"] == ["cdvar"], route
        assert "none starts" in doc["error"], route
    assert launched == []
    assert get(web_base + "/api/app")["problem"] == doc["error"]


def test_with_every_kernel_a_search_goes_on(web_base, launched):
    code, doc = post(web_base + "/api/search", {"song": ""})
    assert code == 202 and launched == ["search"]
    assert get(web_base + "/api/app")["problem"] is None


def test_every_route_that_starts_a_job_is_guarded():
    """A new search route cannot be left out: the modules that launch jobs are these."""
    from hbweb import about, config, router

    launching = {
        p.stem
        for p in (config.REPO_ROOT / "tools" / "web" / "hbweb").glob("*.py")
        if "jobs.launch(" in p.read_text("utf-8")
    }
    assert launching == {"search", "rating", "event", "tower", "upgrades"}
    for route in SEARCHES:
        assert router.POST_ROUTES[route].__qualname__ == "needs_kernels.<locals>.guarded"
        assert router.POST_ROUTES[route].__code__ is about.needs_kernels(lambda h: None).__code__


def test_the_check_names_what_is_missing_and_the_python_path_can_be_asked_for(monkeypatch, capsys):
    from hbweb import about

    monkeypatch.setattr(about, "MISSING", {})
    monkeypatch.setattr(
        about.cbuild,
        "load_all",
        lambda names=(): {} if names is about.cbuild.OPTIONAL else {"planfast": "gone"},
    )
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    assert about.check_kernels() == {"planfast": "gone"}
    assert "planfast: gone" in capsys.readouterr().err
    monkeypatch.setenv("HBUILDER_NO_KERNEL", "1")
    assert about.check_kernels() == {} and about.problem() is None


def test_a_kernel_searches_do_without_is_named_and_stops_none(monkeypatch, capsys):
    from hbweb import about

    monkeypatch.setattr(about, "MISSING", {})
    monkeypatch.setattr(about, "ABSENT", {})
    monkeypatch.setattr(
        about.cbuild,
        "load_all",
        lambda names=(): {"teamscreen": "gone"} if names is about.cbuild.OPTIONAL else {},
    )
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    assert about.check_kernels() == {} and about.problem() is None
    assert about.ABSENT == {"teamscreen": "gone"} and not about.screens_teams()
    said = capsys.readouterr().err
    assert "teamscreen is missing (gone)" in said and "slower" in said


def test_what_to_do_depends_on_the_copy(monkeypatch, tmp_path):
    from hbweb import about

    monkeypatch.setattr(about.paths, "APP_DIR", tmp_path)
    assert "update.cmd" in about._remedy("win32")
    assert "gcc" in about._remedy("linux")
    (tmp_path / "VERSION").write_text("0.3.0", "utf8")
    assert "holobuilder-setup.exe" in about._remedy("win32")


def test_the_app_has_no_news_page(web_base):
    """The notes of a version are on GitHub and in the update banner, not in the app."""
    assert get(web_base + "/api/app").keys() == {"version", "kernels", "problem", "data", "refreshing"}
    for url in ("/whats-new", "/api/whats-new"):
        with pytest.raises(urllib.error.HTTPError) as gone:
            urllib.request.urlopen(web_base + url, timeout=30)
        assert gone.value.code == 404, url
