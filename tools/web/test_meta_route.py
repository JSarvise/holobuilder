"""GET /api/meta -- the header strip's one line of provenance and capability.

`snapshot_mtime` (when the account was last read), `chart_count` (the library
the song tiles quote, never a hard-coded 181) and `solver_available` (whether
the exact HiGHS plan can run, so the button is disabled before the first click
instead of failing after it)."""

from __future__ import annotations

import json
import urllib.request

from hbweb import config


def test_meta_carries_provenance_and_capability(web_base):
    with urllib.request.urlopen(web_base + "/api/meta", timeout=60) as response:
        body = json.loads(response.read())
    assert "error" not in body, body
    assert "snapshot_mtime" in body  # None when no snapshot on disk, never absent
    assert isinstance(body["chart_count"], int)
    assert isinstance(body["solver_available"], bool)


def test_meta_reports_power_up_under_upgraded_cards(web_base):
    """Cards "Upgraded": the sheet shows the Member Power-Up the search scores with
    (every owned card at max level), not only the account's own."""
    from hbuilder.inputs import apply_collection, load_inputs

    cards, owned, _cfg, _prov = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
    _c, basis = apply_collection(
        cards, str(config.COLLECTION_PATH), owned_ids=[c.id for c in owned], maxed=False, assume_level="max"
    )
    want = basis.bonuses.power_up_permyriad
    with urllib.request.urlopen(web_base + "/api/meta?level=max&sp_training=4", timeout=120) as response:
        body = json.loads(response.read())
    assert "error" not in body, body
    assert body["assumed"]["power_up_permyriad"] == want
    assert body["assumed"]["power_up_permyriad"] >= body["power_up_permyriad"]


def test_meta_without_levers_has_no_assumed_figures(web_base):
    with urllib.request.urlopen(web_base + "/api/meta", timeout=60) as response:
        body = json.loads(response.read())
    assert body.get("assumed") is None


def test_meta_reports_the_maxed_account_bonuses(web_base):
    import ondemand

    want = ondemand.maxed_bonuses()
    with urllib.request.urlopen(web_base + "/api/meta?basis=maxed", timeout=120) as response:
        body = json.loads(response.read())
    assert body["assumed"] == {
        "power_up_permyriad": want.power_up_permyriad,
        "memory_permil": want.memory_permil,
    }


def test_an_answer_kept_by_a_page_is_dropped_by_a_refresh_a_version_or_a_model(monkeypatch):
    """The pages keep their last answer beside `answers_stamp` and show it only under the same one
    (opt-util.js `stash`/`unstash`; Compare's "Fill with the best")."""
    from hbweb import config, search

    now = search.answers_stamp("2026-12-01 10:00")
    assert now == search.answers_stamp("2026-12-01 10:00")
    assert now != search.answers_stamp("2026-12-02 10:00") != search.answers_stamp(None)
    monkeypatch.setattr(search, "MODEL_VERSION", "objective-v0.0")
    assert now != search.answers_stamp("2026-12-01 10:00")
    for name in ("opt-util.js", "vs-app.js"):
        script = (config.STATIC_DIR / name).read_text("utf-8")
        assert "answers_stamp" in script and "meta.snapshot_mtime" not in script.replace("M.snapshot", "")
