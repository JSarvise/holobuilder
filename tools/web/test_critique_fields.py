"""The backend fields the pages need: the run-score quantiles of a row, the
ranking a searched leader's row carries, `plan_cost` / `song_est_as_is` on a row
detail, and `eta_s` / `best_so_far` on a job's progress events. Synthetic inputs only;
no network, no account files."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
for extra in (HERE, HERE / "kernel", HERE.parents[1] / "src", HERE.parent / "refresh"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import event_mode  # noqa: E402
import leaf_inputs  # noqa: E402
import row_detail  # noqa: E402
from job_progress import JobProgress  # noqa: E402


def test_quantile_fields_take_the_law_its_expectation_and_the_ceiling():
    law = {"available": True, "p10": 90, "p50": 100, "p90": 110, "expected_total": 100.5, "verified": True}
    assert row_detail.quantile_fields({"song_max": 120.0, "distribution": law}) == {
        "p10": 90,
        "p50": 100,
        "p90": 110,
        "song_max": 120.0,
        "dist_mean": 100.5,
        "dist_verified": True,
    }


def test_quantile_fields_are_empty_when_the_law_is_unavailable():
    assert row_detail.quantile_fields({"distribution": {"available": False}}) == {}
    assert row_detail.quantile_fields({}) == {}


def test_the_cache_version_moved_with_the_shape():
    assert leaf_inputs.VERSION == "two-stage-build-4"
    assert leaf_inputs.SETTINGS["ranking"]["size"] >= 10 and leaf_inputs.SETTINGS["alternatives"] >= 3


def test_search_song_rows_all_carry_a_ranking_led_by_their_own_set():
    pytest.importorskip("surrogate")
    if shutil.which("gcc") is None:
        pytest.skip("no gcc to build the screen")
    import test_two_stage as t2

    cards = t2._pool(24, seed=61)
    score, _sets, _calls = t2._scorer(cards, seed=62)
    leaders = t2._leaders(cards, seed=63)
    of = t2._leader_score(cards, score)
    base = SimpleNamespace(id="bare", member="Nobody", gate=None, flat=1.0, gated=1.0, sings=1.0)
    result = t2.two_stage.search_song(
        cards,
        leaders,
        lambda leader, sets: [of(leader, s) for s in sets],
        base_leader=base,
        gate_of=lambda l: l.gate,
        initial=800,
        step=300,
        triage_top=80,
        tier=30,
        max_searched=3,
    )
    assert {r["status"] for r in result["rows"]} == {"searched", "triage"}
    for row in result["rows"]:
        ranking = row["ranking"]
        assert ranking and len(ranking) <= 100
        assert ranking[0] == (row["best"], row["members"])
        assert [v for v, _s in ranking] == sorted((v for v, _s in ranking), reverse=True)


# ---------------------------------------------------------------------------
# plan_cost (row_detail)
# ---------------------------------------------------------------------------
PRICES = {
    "G-001": {"points": 2, "green": 30},
    "G-002": {"points": 3, "green": 40, "greenhex": 1},
    "R-001": {"points": 5, "red": 20},
    "Y-001": {"points": 1, "yellow": 5},
}


def test_plan_cost_counts_buys_resets_refunds_and_the_shortfall():
    planned = {"chr-1": {"nodes": ["S-001", "G-001", "G-002"]}, "chr-2": {"nodes": ["Y-001"]}}
    current = {"chr-1": ["S-001", "R-001", "G-001"], "chr-2": []}
    got = row_detail.plan_cost(
        planned,
        current,
        PRICES,
        wallet={"green": 10, "yellow": 100},
        hologold=5000,
        unspent_points={"chr-1": 0, "chr-2": 0},
        names={"chr-1": "A"},
    )
    one, two = got["per_character"]
    assert one["buy"] == ["G-002"] and one["reset"] == ["R-001"] and one["name"] == "A"
    assert (one["points_needed"], one["points_refunded"], one["points_shortfall"]) == (3, 5, 0)
    assert two["buy"] == ["Y-001"] and two["points_shortfall"] == 1
    assert got["materials"] == {"green": 40, "greenhex": 1, "yellow": 5}
    assert got["refund"] == {"red": 20}
    assert got["shortfall"] == {"green": 30, "greenhex": 1}
    assert (got["resets"], got["hologold"], got["hologold_shortfall"]) == (1, 1000, 0)
    assert got["affordable"] is False and got["buys"] == 2 and got["unpriced"] == 0


def test_plan_cost_never_reads_an_unmeasured_wallet_as_zero():
    got = row_detail.plan_cost({"chr-1": {"nodes": ["G-001", "X-404"]}}, {}, PRICES)
    assert got["wallet"] is None and got["shortfall"] is None and got["affordable"] is None
    assert got["hologold_wallet"] is None and got["hologold_shortfall"] is None
    assert got["per_character"][0]["points_shortfall"] is None and got["unpriced"] == 1


def test_an_affordable_plan_says_so():
    got = row_detail.plan_cost(
        {"chr-1": {"nodes": ["G-001"]}},
        {"chr-1": []},
        PRICES,
        wallet={"green": 30},
        hologold=0,
        unspent_points={"chr-1": 2},
    )
    assert got["shortfall"] == {} and got["affordable"] is True


def test_as_is_reports_an_unreadable_capture_instead_of_guessing(monkeypatch, tmp_path):
    monkeypatch.setattr(row_detail, "CAPTURED_BOARD", tmp_path / "missing.json")
    got = row_detail._as_is(None, None, None, None, None)
    assert got["song_est_as_is"] is None
    assert got["as_is"]["available"] is False and got["plan_cost"]["available"] is False


# ---------------------------------------------------------------------------
# eta_s / best_so_far (job_progress) and the event rows
# ---------------------------------------------------------------------------
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_eta_comes_from_the_rate_and_the_best_so_far_is_kept():
    out, clock = [], Clock()
    jp = JobProgress(out.append, clock=clock)
    jp({"type": "stage", "stage": "develop", "state": "active", "total": 4})
    clock.t = 2.0
    jp(
        {
            "type": "progress",
            "stage": "develop",
            "done": 1,
            "total": 4,
            "team": list("Labcde"),
            "optimised_us": 50,
            "song_est": 2_000_000,
        }
    )
    clock.t = 4.0
    jp(
        {
            "type": "progress",
            "stage": "develop",
            "done": 2,
            "total": 4,
            "team": list("Mabcde"),
            "song_est": 1_900_000,
        }
    )
    first, second = out[1], out[2]
    assert first["eta_s"] == 6.0 and first["eta_basis"] == "rate"
    assert second["eta_s"] == 4.0 and second["elapsed_s"] == 4.0
    assert second["best_so_far"]["cards"] == list("Labcde")
    assert second["best_so_far"]["value"] == 2_000_000 and second["best_so_far"]["metric"] == "song_est"
    assert second["best_so_far"]["provisional"] is True
    assert "eta_s" not in out[0]  # only progress events are enriched


def test_eta_is_null_without_a_measure_and_zero_when_complete():
    out, clock = [], Clock()
    jp = JobProgress(out.append, clock=clock)
    clock.t = 1.0
    jp({"type": "progress", "stage": "score_search", "evaluated": 500})
    assert out[-1]["eta_s"] is None and out[-1]["eta_basis"] is None
    assert out[-1]["best_so_far"] is None
    jp({"type": "progress", "stage": "search", "evaluated": 10})
    clock.t = 5.0
    jp({"type": "progress", "stage": "search", "evaluated": 25, "total": 100})
    assert out[-1]["eta_basis"] == "rate" and out[-1]["total"] == 100
    assert out[-1]["eta_s"] == 12.0
    jp({"type": "progress", "stage": "search", "evaluated": 100, "complete": True})
    assert out[-1]["eta_s"] == 0.0


def test_a_ready_best_so_far_is_carried_and_a_new_metric_replaces_the_old():
    out = []
    jp = JobProgress(out.append, clock=Clock())
    jp(
        {
            "type": "progress",
            "stage": "score_search",
            "evaluated": 1,
            "best_so_far": {"cards": ["a"], "value": 5.0, "metric": "score"},
        }
    )
    jp(
        {
            "type": "progress",
            "stage": "score_search",
            "evaluated": 2,
            "best_so_far": {"cards": ["b"], "value": 4.0, "metric": "score"},
        }
    )
    assert out[-1]["best_so_far"]["cards"] == ["a"]
    jp({"type": "progress", "stage": "develop", "done": 1, "total": 2, "team": ["c"], "optimised_us": 3})
    assert out[-1]["best_so_far"]["cards"] == ["c"] and out[-1]["best_so_far"]["metric"] == "unit_score"


def test_event_rows_take_the_quantiles_when_asked():
    law = {"available": True, "p10": 1, "p50": 2, "p90": 3, "expected_total": 2.0, "verified": True}
    row = {"score": 2}

    def fn(leader, members):
        return {"song_est": 2.0, "song_max": 4.0, "distribution": law}

    event_mode.add_row_detail(row, {}, "L", [], detail_fn=fn, max_order=False)
    assert (row["p10"], row["p50"], row["p90"], row["dist_verified"]) == (1, 2, 3, True)
    assert row["dist_mean"] == 2.0  # the law's `expected_total`
    plain = {"score": 2}
    event_mode.add_row_detail(plain, {}, "L", [], detail_fn=lambda l, m: {"song_est": 2.0}, max_order=False)
    assert "p10" not in plain
