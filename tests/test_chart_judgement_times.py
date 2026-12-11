"""The chart library puts notes and cues on the axis the client judges them on.

Three rules, each pinned against a small hand-written `.sus`:

* a SPECIAL cue is kept at the notes' precision and stored half a grid step before its chord,
  so the chord on the cue is inside `[cue, cue + duration)` and a note `duration` later is
  outside, whatever the double sum rounds to;
* a slide's end is judged 1/60 s before its chart time: on a window's opening it reads
  outside, on a window's end inside, and the notes are ordered (combo, flick indices) by that
  judgement time;
* only a channel-1 copy of a visible slide note of the same width is dropped; a channel-1 note
  on an invisible slide point or of another width is a real note, two cells on one tick and
  lane are one note, and any `'1'` among a position's attributes makes it a flick.
"""

from __future__ import annotations

import json
import sys
from bisect import bisect_left
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "refresh"))

import build_charts as bc  # noqa: E402
import chart_timeline as ct  # noqa: E402
import sus_parse as sp  # noqa: E402

# 120 BPM: a beat is 0.5 s and a 4-beat measure 2 s.
#   cues (#0B) at measure 2: 4.0, 4.4, 4.8, 5.2, 5.6
#   slide A, lane 2: start 2.0 (with its channel-1 copy), end 4.0 -- on the first cue
#   slide B, lane 4: start 4.0 (on the first cue), end 6.0 = first cue + 2 s
#   a flick tap on lane 3 at 2 + 2 * 191/192 = 3.989583, 10.4 ms before slide A's end
#   a tap on lane 6 at 6.0, on the first cue + 2 s
SUS = (
    "#BPM01:120\n#00008:01\n"
    "#0020B:0102030405\n"
    "#001320:14\n#002320:24\n#00112:14\n"
    "#002340:14\n#003340:24\n"
    "#00113:" + "00" * 191 + "14\n"
    "#00153:" + "00" * 191 + "10\n"
    "#00316:14\n"
)
SLIDE_A_END, SLIDE_B_START, SLIDE_B_END = 4.0, 4.0, 6.0
FLICK_TAP = round(2 + 2 * 191 / 192, 6)
TAP_AT_CUE_PLUS_2 = 6.0


def _cache(tmp_path, monkeypatch, text=SUS) -> dict:
    cdn = tmp_path / "charts_cdn"
    cdn.mkdir()
    (cdn / "chart_m0001_expert.sus").write_text(text, encoding="utf-8")
    monkeypatch.setattr(bc, "DUMPS", str(tmp_path))
    return bc.build_chart_cache()["chart_m0001_expert"]


def _window(times, start, duration):
    return times[bisect_left(times, start) : bisect_left(times, start + duration)]


def test_a_cue_keeps_the_notes_precision():
    # at 145 BPM a measure lasts 1.6551724... s: 4 decimals would put the cue at 1.6552, after
    # a note at 1.655172
    text = "#BPM01:145\n#00008:01\n#00111:11\n#0010B:01\n"
    (cue,) = [e["time"] for e in ct.events(text, sp.parse(text)) if e["channel"] == "0B"]
    assert ct.EVENT_TIME_DIGITS == 6
    assert cue == round(4 * 60 / 145, 6) == 1.655172


def test_a_cue_is_stored_half_a_grid_step_before_its_chord(tmp_path, monkeypatch):
    rec = _cache(tmp_path, monkeypatch)
    assert rec["cues"] == [c - bc.SPECIAL_CUE_LEAD for c in (4.0, 4.4, 4.8, 5.2, 5.6)]
    assert rec["r"] == bc.CHART_RULES
    times, cue = rec["t"], rec["cues"][0]
    window = _window(times, cue, 2.0)
    assert SLIDE_B_START in window  # the chord on the cue is inside
    assert TAP_AT_CUE_PLUS_2 not in window  # a tap exactly `duration` later is outside


def test_a_long_end_is_judged_a_60th_of_a_second_early(tmp_path, monkeypatch):
    rec = _cache(tmp_path, monkeypatch)
    times, cue = rec["t"], rec["cues"][0]
    end_a = round(SLIDE_A_END - bc.LONG_END_LEAD, 6)
    end_b = round(SLIDE_B_END - bc.LONG_END_LEAD, 6)
    assert end_a in times and end_b in times
    # what stays at 4.0 and 6.0 is slide B's start and the tap, not the two ends
    assert times.count(SLIDE_A_END) == 1 and times.count(SLIDE_B_END) == 1
    window = _window(times, cue, 2.0)
    assert end_a not in window  # an end on the window's opening reads outside it
    assert end_b in window  # an end on the window's end reads inside it
    assert times == sorted(times)


def test_notes_are_ordered_by_judgement_time(tmp_path, monkeypatch):
    rec = _cache(tmp_path, monkeypatch)
    times = rec["t"]
    end_a = round(SLIDE_A_END - bc.LONG_END_LEAD, 6)
    # slide A's end, 4.0 on the chart, now comes before the flick tap at 3.989583
    assert times.index(end_a) + 1 == times.index(FLICK_TAP)
    # the flick index follows the tap to its new position, and its weight carries that combo
    assert rec["f"] == [times.index(FLICK_TAP)]
    combo = times.index(FLICK_TAP) + 1
    assert rec["w"][times.index(FLICK_TAP)] == 1000 * (1.0 + bc.combo_coefficient(combo))


def test_without_the_leads_the_library_is_the_chart_order(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "LONG_END_LEAD", 0.0)
    monkeypatch.setattr(bc, "SPECIAL_CUE_LEAD", 0.0)
    rec = _cache(tmp_path, monkeypatch)
    assert rec["cues"] == [4.0, 4.4, 4.8, 5.2, 5.6]
    assert rec["t"].index(FLICK_TAP) + 1 == rec["t"].index(SLIDE_A_END)


# lane 2: a visible slide start (width 4) with its channel-1 copy, and a narrower channel-1 tap
# lane 5: an invisible slide point (type 5) with a channel-1 flick on it, written twice (types
#   1 and 2), its position carrying attributes '1' and '6'
D3 = (
    "#BPM01:120\n#00008:01\n"
    "#001320:14\n#002320:24\n#00112:14\n"
    "#001351:1454\n#002351:24\n#00115:0014\n#00115:0024\n#00155:0010\n#00155:0060\n"
    "#00212:3200\n"
)


def test_only_copies_of_visible_slide_notes_of_the_same_width_are_dropped():
    chart = sp.parse(D3)
    taps = [(n.time, n.lane, kind) for kind, n in sp.classify(chart) if kind in ("NORMAL", "FLICK")]
    # lane 2 at 2.0: the copy is gone; lane 2 at 4.0: a 2-wide tap on a 4-wide slide end stays;
    # lane 5 at 3.0: the tap on the invisible point stays, once, as a flick
    assert taps == [(3.0, 5, "FLICK"), (4.0, 2, "NORMAL")]


def test_a_position_with_several_attributes_is_a_flick_if_any_is():
    chart = sp.parse(D3)
    (tap,) = [n for kind, n in sp.classify(chart) if kind == "FLICK"]
    assert tap.attrs == frozenset({"1", "6"})
    assert sp.is_flick(tap)


# lane 2: a slide (width 4) with a start, a relay and an end, each copied on channel 1
RELAY = "#BPM01:120\n#00008:01\n#001320:14\n#002320:34\n#003320:24\n#00112:14\n#00212:14\n#00312:14\n"


def test_the_copy_of_a_slide_relay_is_dropped_too():
    chart = sp.parse(RELAY)
    kinds = [kind for kind, _n in sp.classify(chart)]
    assert "NORMAL" not in kinds and "FLICK" not in kinds
    assert kinds.count("LONG_RELAY") == 1


def test_the_flick_attribute_counts_wherever_it_sits_among_a_positions_attributes():
    # the same tap with its attributes written '6' then '1': still a flick
    chart = sp.parse("#BPM01:120\n#00008:01\n#00115:14\n#00155:60\n#00155:10\n")
    ((kind, tap),) = [(k, n) for k, n in sp.classify(chart) if k in ("NORMAL", "FLICK")]
    assert kind == "FLICK" and tap.attrs == frozenset({"1", "6"})


def test_a_lattice_built_under_older_rules_is_rebuilt(tmp_path, monkeypatch):
    cdn = tmp_path / "charts_cdn"
    cdn.mkdir()
    (cdn / "chart_m0001_expert.sus").write_text(SUS, encoding="utf-8")
    for i in range(4):  # the tutorial charts, which the cache skips by design
        (cdn / f"chart_m9999_{i}.sus").write_text("#TITLE tutorial\n", encoding="utf-8")
    lattice, coef = tmp_path / "lattice_charts.json", tmp_path / "music_coef.json"
    old = {"t": [1.0], "w": [1000.0], "cues": [1.0] * 5, "f": [], "h": 0, "fv": None}
    lattice.write_text(json.dumps({"chart_m0001_expert": old}), encoding="utf-8")
    coef.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(bc, "DUMPS", str(tmp_path))
    monkeypatch.setattr(bc, "CHART_CACHE", str(lattice))
    monkeypatch.setattr(bc, "MUSIC_CACHE", str(coef))
    monkeypatch.setattr(bc, "refresh_music_coefficients", lambda: [])

    assert bc.rebuild_caches_if_stale() is True
    rec = json.loads(lattice.read_text(encoding="utf-8"))["chart_m0001_expert"]
    assert rec["r"] == bc.CHART_RULES and rec["t"] != [1.0]
    assert coef.read_text(encoding="utf-8") == "{}"  # the coefficients are not rebuilt
    assert bc.rebuild_caches_if_stale() is False  # and now it is current
