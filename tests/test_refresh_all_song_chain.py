"""`refresh_all.py`'s song chain, and the staleness it is there to catch.

When the game ships new songs, every artefact derived about songs can stay
silent about them, in a chain where each link's failure looks like success:

* a stale Octo catalogue on disk does not NAME their charts;
* `chart_download.py` can only fetch assets the catalogue names, so it fetches
  nothing and reports every known chart verified;
* `songs.json` has no chart to point at, so it reports the old song count and means it;
* and the parsed chart cache is not rebuilt by a plain `build_charts.py` run,
  so even once the charts land the solver would go on scoring the old
  set — producing a number computed over content that no longer matches the disk.

That last one is the dangerous one, because it is the only link that stays
silent once the rest are in order. `chart_cache_state` exists to name it, and a
guard nobody has seen fail has not been tested. Both outcomes are driven here.

The four-chart allowance is not a fudge: the `m9999` tutorial difficulties carry
two SPECIAL cues instead of five and `build_chart_cache` skips them by design, so
the cache is expected to sit exactly four BELOW the file count, never equal to it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REFRESH_DIR = REPO_ROOT / "tools" / "refresh"
if str(REFRESH_DIR) not in sys.path:
    sys.path.insert(0, str(REFRESH_DIR))

import refresh_all  # noqa: E402


def _dumps(tmp_path, monkeypatch, *, sus: int, parsed: int | None, rules: int | None = None):
    import build_charts  # noqa: PLC0415

    record = {"r": build_charts.CHART_RULES if rules is None else rules}
    dumps = tmp_path / "dumps"
    (dumps / "charts_cdn").mkdir(parents=True)
    for i in range(sus):
        (dumps / "charts_cdn" / f"chart_m{i:04d}_expert.sus").write_text("x")
    if parsed is not None:
        (dumps / "lattice_charts.json").write_text(
            json.dumps({f"chart_m{i:04d}_expert": record for i in range(parsed)})
        )
    monkeypatch.setattr(refresh_all, "DUMPS", dumps)
    return dumps


def test_a_cache_that_has_caught_up_reports_current(tmp_path, monkeypatch):
    _dumps(tmp_path, monkeypatch, sus=728, parsed=724)  # 728 - 4 tutorials

    lines = refresh_all.chart_cache_state()

    assert any("728 .sus files" in line for line in lines)
    assert any("current" in line for line in lines)
    assert not any("STALE" in line for line in lines)


def test_a_cache_left_behind_by_new_charts_is_reported_STALE(tmp_path, monkeypatch):
    """The stale-cache shape: twenty charts land, the cache is not rebuilt."""
    _dumps(tmp_path, monkeypatch, sus=728, parsed=704)

    lines = refresh_all.chart_cache_state()

    stale = [line for line in lines if "STALE" in line]
    assert stale, "twenty new charts left the parsed cache behind and nothing said so"
    assert "704 parsed against 724 expected" in stale[0]
    assert "scoring the OLD chart set" in stale[0]
    # Naming the fix matters: this is the one link with no automatic rebuild.
    assert "build_charts.py --rebuild-caches" in stale[0]


def test_a_cache_built_under_older_chart_rules_is_reported_STALE(tmp_path, monkeypatch):
    """Same charts, but note and cue times from before the judgement-time rules."""
    _dumps(tmp_path, monkeypatch, sus=728, parsed=724, rules=1)

    lines = refresh_all.chart_cache_state()

    stale = [line for line in lines if "STALE" in line]
    assert stale and "724 of 724 charts were built under older chart rules" in stale[0]
    assert "build_charts.py --rebuild-caches" in stale[0]


def test_a_missing_cache_is_reported_rather_than_read_as_empty(tmp_path, monkeypatch):
    _dumps(tmp_path, monkeypatch, sus=10, parsed=None)

    lines = refresh_all.chart_cache_state()

    assert any("MISSING" in line for line in lines)


def test_the_song_chain_is_ordered_so_each_step_can_feed_the_next():
    """catalog names the charts -> charts downloads them -> songs points at them.

    Out of order, each step succeeds against the state the previous one has not
    produced yet, which is precisely how new songs stay invisible.
    """
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("catalog") < order.index("charts") < order.index("songs")

    steps = {s.name: s for s in refresh_all.STEPS}
    # The catalogue comes from the client's own install, not the network — the
    # distinction is what lets `--offline` still refresh it.
    assert steps["catalog"].network is False
    assert steps["songs"].network is False
    # The download is the one genuinely networked step in the chain.
    assert steps["charts"].network is True


def test_the_catalogue_is_refreshed_before_anything_fetches_an_asset_by_name():
    """card_art, charts and jackets all look a name up in the Octo catalogue.

    If card_art ran before the catalogue, a game update's new cards would fail as
    not-in-catalogue against the previous update's catalogue, while the songs
    fetched fine a few steps later.
    """
    order = [s.name for s in refresh_all.STEPS]
    for consumer in ("card_art", "charts", "jackets"):
        assert order.index("catalog") < order.index(consumer), consumer


def test_the_connect_table_is_rebuilt_before_the_board_that_resolves_against_it():
    """build_board resolves each socketed card in skilltree.json's card_connect.

    If nothing rebuilt that file, it would stay at an old card list and the
    first newer card socketed would make `board` fail outright.
    """
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("skilltree") < order.index("board") < order.index("board_export")
    assert {s.name: s for s in refresh_all.STEPS}["skilltree"].network is False


def test_the_level_curve_and_caps_are_rebuilt_once_the_new_cards_are_known():
    """collection.py restates a card at its real level through card_level_curve.json.

    If nothing rebuilt it, newly shipped cards would have no curve entry and the
    account basis would leave them at their maxed stats.
    """
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("master_index") < order.index("level_curve")
    assert order.index("master_index") < order.index("caps")
    steps = {s.name: s for s in refresh_all.STEPS}
    assert steps["level_curve"].network is False and steps["caps"].network is False


def test_the_exp_to_level_tables_are_fetched_before_the_account_is_read():
    """The account step turns exp into a level through the master's Card + CardLevel.

    Tables fetched once and never refreshed do not know newer cards, which then
    merge into the collection with no level at all -- and the auto Member
    Power-Up, a sum over every owned card's level, is then wrong on every deck.
    """
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("level_tables") < order.index("account")


def test_every_master_table_a_step_names_is_written_by_an_earlier_step():
    """A step that reads dumps/holodori/main_<T>.json finds it on a FIRST refresh only when an
    earlier master_json.py step writes T (holomem_rating reads Music, which song_meta writes after
    the songs: level_tables writes it early)."""
    import argparse
    import re

    args = argparse.Namespace(
        python="",
        force=False,
        account="main",
        merge_collection=True,
        account_only=False,
        dry_run_adds=False,
        connect_level="max",
    )
    built = [(s.name, s.build(args)[0]) for s in refresh_all.STEPS]
    written: dict[str, int] = {}
    for i, (_name, cmd) in enumerate(built):
        scripts = [a for a in cmd if a.endswith(".py")]
        if scripts and Path(scripts[0]).name == "master_json.py":
            for table in cmd[cmd.index(scripts[0]) + 1 :]:
                written.setdefault(table, i)
    late = []
    for i, (name, cmd) in enumerate(built):
        scripts = [a for a in cmd if a.endswith(".py")]
        if not scripts:
            continue
        for table in set(re.findall(r"main_([A-Za-z_]+)\.json", Path(scripts[0]).read_text("utf8"))):
            if written.get(table, len(built)) > i:
                late.append((name, table))
    assert late == []


def test_item_icons_is_a_soft_local_step_after_the_catalogue() -> None:
    """A new item's icon arrives with the refresh that brings the item (otherwise
    /inventory 404s until item_icons.py is run by hand). It reads the client's own cache
    (no network) and must never fail the refresh."""
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("catalog") < order.index("item_icons")
    assert order.index("gacha") < order.index("catalog") < order.index("gacha_art")
    step = {s.name: s for s in refresh_all.STEPS}["item_icons"]
    assert step.network is False and step.soft is True
    # soft = never fails the refresh: the icons, the event cutoffs + history, the pulls, the web's
    # pictures (Holowork's too), the Park scan's quest data (without it the scan only refuses to start), and the
    # Holomem Rating (read by one Optimizer goal only)
    assert sorted(s.name for s in refresh_all.STEPS if s.soft) == [
        "achievement_tables",
        "event_cutoffs",
        "event_emblems",
        "event_history",
        "gacha",
        "gacha_art",
        "holomem_rating",
        "holowork_tables",
        "item_icons",
        "member_icons",
        "outfit_icons",
        "park_export",
        "park_moves",
        "skill_icons",
        "ui_assets",
        "work_art",
    ]


def test_outfit_icons_is_a_soft_local_step_after_the_catalogue() -> None:
    """A new outfit's icon arrives with the refresh that brings its card, read from the client's
    own cache (the decrypted catalogue names it); a missing one never fails the refresh."""
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("catalog") < order.index("outfit_icons")
    step = {s.name: s for s in refresh_all.STEPS}["outfit_icons"]
    assert step.network is False and step.soft is True
    assert "outfit_icons" not in refresh_all.ACCOUNT_STEPS


def test_park_moves_runs_after_the_master_tables_and_is_not_an_account_step() -> None:
    """park_moves.json is built from the master (after master_index) and reaches the app with the
    content sync; the app's own refresh (--account-only) never builds it."""
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("master_index") < order.index("park_moves")
    assert "park_moves" not in refresh_all.ACCOUNT_STEPS


def test_the_achievements_page_tables_come_with_the_full_refresh() -> None:
    """Every master table the Achievements page reads is written by a master_json.py step, the
    page's own step is soft (an older master without one of them never fails the refresh), and
    it is shared content: the app's own refresh (--account-only) never builds it."""
    import argparse

    sys.path.insert(0, str(REPO_ROOT / "tools" / "web"))
    from hbweb import achievements  # noqa: PLC0415

    args = argparse.Namespace(
        python="",
        force=False,
        account="main",
        merge_collection=True,
        account_only=False,
        dry_run_adds=False,
        connect_level="max",
    )
    written = set()
    for s in refresh_all.STEPS:
        cmd = s.build(args)[0]
        scripts = [a for a in cmd if a.endswith(".py")]
        if scripts and Path(scripts[0]).name == "master_json.py":
            written.update(cmd[cmd.index(scripts[0]) + 1 :])
    assert set(achievements.REQUIRED_TABLES + achievements.OPTIONAL_TABLES) <= written
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("master_index") < order.index("achievement_tables")
    step = {s.name: s for s in refresh_all.STEPS}["achievement_tables"]
    assert step.soft is True
    assert "achievement_tables" not in refresh_all.ACCOUNT_STEPS


def test_the_holowork_page_tables_come_with_the_full_refresh_in_a_soft_step() -> None:
    """Every master table the Holowork page reads is written by a master_json.py step; its own
    tables live in a soft step (an older master without them never fails the refresh, nor the
    hard song_meta step) and are shared content the app's own refresh never builds."""
    import argparse

    sys.path.insert(0, str(REPO_ROOT / "tools" / "web"))
    from hbweb import holowork  # noqa: PLC0415

    args = argparse.Namespace(
        python="",
        force=False,
        account="main",
        merge_collection=True,
        account_only=False,
        dry_run_adds=False,
        connect_level="max",
    )
    by_step: dict[str, list[str]] = {}
    for s in refresh_all.STEPS:
        cmd = s.build(args)[0]
        scripts = [a for a in cmd if a.endswith(".py")]
        if scripts and Path(scripts[0]).name == "master_json.py":
            by_step[s.name] = cmd[cmd.index(scripts[0]) + 1 :]
    written = {t for tables in by_step.values() for t in tables}
    read = {
        p.name.removeprefix("main_").removesuffix(".json")
        for p in (
            holowork.WORK_PATH,
            holowork.RANK_PATH,
            holowork.MISSION_PROGRESS_PATH,
            holowork.SETTING_PATH,
            holowork.LANG_WORK_PATH,
            holowork.LANG_BAIT_PATH,
            holowork.WORK_DISPLAY_PATH,
        )
    }
    assert read <= written
    steps = {s.name: s for s in refresh_all.STEPS}
    for table in ("Work", "WorkEvaluationRank", "LangWork_Eng", "LangParkFishingBait_Eng", "WorkDisplay"):
        hosts = [name for name, tables in by_step.items() if table in tables]
        assert hosts and all(steps[name].soft for name in hosts), (table, hosts)
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("master_index") < order.index("holowork_tables")
    assert "holowork_tables" not in refresh_all.ACCOUNT_STEPS


def test_web_pictures_come_with_the_refresh() -> None:
    """A full refresh on a clean checkout must produce the holomem faces, board glyphs and park
    maps, not leave them to hand runs of their extractors. The faces must exist before
    board_export, which references them, and the faces need skilltree.json's member list."""
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("skilltree") < order.index("member_icons") < order.index("board_export")
    assert order.index("node_master") < order.index("skill_icons")
    step = {s.name: s for s in refresh_all.STEPS}
    assert step["member_icons"].network is False and step["skill_icons"].network is False
    assert "park_export" not in refresh_all.ACCOUNT_STEPS


def test_ui_sprites_come_after_the_item_thumbs_they_copy() -> None:
    order = [s.name for s in refresh_all.STEPS]
    assert order.index("item_icons") < order.index("ui_assets")
    assert {s.name: s for s in refresh_all.STEPS}["ui_assets"].network is False


def test_pictures_later_defers_only_picture_steps() -> None:
    """`--pictures-later` moves to the background only steps nothing scored reads."""
    assert set(refresh_all.PICTURE_STEPS) <= set(refresh_all.STEP_NAMES)
    assert not set(refresh_all.PICTURE_STEPS) & set(refresh_all.ACCOUNT_STEPS)
    assert not {"charts", "songs", "chart_lib", "account", "board", "cards"} & set(refresh_all.PICTURE_STEPS)
