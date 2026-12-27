"""Every file the web server reads, and the one JSON reader.

Each route reads these as `config.X` when it runs, never as a copy taken at import, so a
test that points one of them at a fixture points every route at it.

The write prohibition: nothing under `tools/web/` may write `data/cards.json` or
`data/owned.json`. Their two constants here only ever reach read sinks
(`hbuilder.inputs.load_inputs`, `read_json`), and `tools/web/test_no_writes.py` walks the
package's AST to prove it. `COLLECTION_PATH` is the one file the package writes (the
collection editor's save, `collection.save_collection`).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from hbuilder import paths
from hbuilder.domain.catalogue import read_cards_document, read_ladder_document, valid_ladder
from hbuilder.inputs import (
    COLLECTION_CAPS_PATH,
    COLLECTION_CURVE_PATH,
    COLLECTION_POSTER_PATH,
    DEFAULT_BOARD_PATH,
    DEFAULT_CHARTS_PATH,
)

REPO_ROOT = paths.REPO
REFRESH_DIR = paths.REFRESH_DIR
DUMPS = paths.DUMPS

# ---------------------------------------------------------------------------
# The catalogue and the account. CARDS_PATH and OWNED_PATH are read-only.
# ---------------------------------------------------------------------------
CARDS_PATH = REPO_ROOT / "data" / "cards.json"
OWNED_PATH = REPO_ROOT / "data" / "owned.json"
# The ONE path anything under `tools/web/` may write. `state/` is not under the write
# prohibition (that names `data/cards.json` and `data/owned.json`), but `test_no_writes.py`
# still pins every filesystem mutation in the package to exactly this name.
COLLECTION_PATH = paths.STATE / "collection.json"
# The per-level skill rungs the solver scores from (`restate_card_skills`), so the
# collection editor shows each skill at the level a card's bloom bought.
LADDER_PATH = DUMPS / "skill_ladder.json"
# The account's captured boards (a repo-relative path, as `load_board_basis` takes it).
BOARD_PATH = DEFAULT_BOARD_PATH
# True ignores the captured board on the routes that would score it.
BOARD_DISABLED = False
# Every holomem's board as `User/Get` has it ({chr: {nodes, slots}}).
BOARD_STATE_PATH = DUMPS / "board_state.json"
# The collection editor's bounds: the level caps per rarity and the per-level multiplier curve.
CURVE_PATH = REPO_ROOT / COLLECTION_CURVE_PATH
CAPS_PATH = REPO_ROOT / COLLECTION_CAPS_PATH
# The board editor's inputs: the node table + the four model geometries, and the master
# rows the point costs (field 9) come from. Absent files give an editor that says so.
SKILLTREE_PATH = DUMPS / "skilltree.json"
NODE_MASTER_PATH = DUMPS / "master_SkillTreeNode.json"
# `{chr-id: unspent skill-tree points}` (`tree_budget.unspent_from_capture`): the editor's
# real budget rather than the 453 of a full board.
TREE_POINTS_PATH = DUMPS / "tree_points.json"
# `cards_enriched.json`: the game's own English outfit-skill text per card.
CARDS_ENRICHED_PATH = DUMPS / "cards_enriched.json"
# The account's items (`user_item_list`) and its snapshot (unspent board points).
INVENTORY_PATH = DUMPS / "inventory.json"
SNAPSHOT_PATH = DUMPS / "account_snapshot_main.json"
# Her records on every song, the songs the account owns and its ranks (`holomem_rating.py`).
HOLOMEM_RATING_PATH = DUMPS / "holomem_rating.json"
# The master exports (`main_<Table>.json`) the Achievements page reads by table name.
MASTER_JSON_DIR = paths.HOLODORI
# The game's own English item names: the holodori.best export, then the live Master/Get
# dump, which also names every item the game added since that export.
LANG_ITEM_PATH = paths.HOLODORI / "main_LangItem_Eng.json"
LIVE_LANG_ITEM_PATH = paths.MASTER_REPO / "data" / "tables" / "LangItem_Eng.json"
# `CharacterGrouping` fields 100/101 per generation (`gen_groups.py`): the card ribbon is a
# horizontal gradient between them, 100 at the left edge and 101 at the right.
GEN_GROUPS_PATH = DUMPS / "gen_groups.json"

# ---------------------------------------------------------------------------
# Songs. The charts are what a score is computed from; the titles and the Music master are
# display and filter labels only, so a missing label file can never change a number.
# ---------------------------------------------------------------------------
CHARTS_PATH = REPO_ROOT / DEFAULT_CHARTS_PATH
# Every difficulty (`build_charts.py --all-out`): EASY / NORMAL / HARD charts live only
# here; EXPERT is read from charts.json.
CHARTS_ALL_PATH = CHARTS_PATH.with_name("charts_all.json")
SONG_TITLES_PATH = paths.HOLODORI / "main_LangMusic_Eng.json"
# The songs' master rows: singer type, cast, cover/original, playing time.
MUSIC_PATH = paths.HOLODORI / "main_Music.json"
# Challenge Live's towers and stages (src/hbuilder/domain/live_tower.py).
TOWER_PATH = paths.HOLODORI / "main_LiveTower.json"
TOWER_STAGE_PATH = paths.HOLODORI / "main_LiveTowerStage.json"

# ---------------------------------------------------------------------------
# Events.
# ---------------------------------------------------------------------------
# The newest open event's bonus rows (every full refresh writes them).
EVENT_BONUS_PATH = DUMPS / "marathon_bonus.json"
# Every chapter's bonus rows ever read, kept after the chapter closes (`marathon_bonus.py`):
# the Event page's past events read their rules here, never the Optimizer.
EVENT_BONUS_ARCHIVE_PATH = DUMPS / "marathon_bonus_archive.json"
# The event's name, kind, times and banner (`event_art.py`).
EVENT_META_PATH = DUMPS / "event_meta.json"
EVENT_ART_DIR = DUMPS / "event_art"
# The game's event list as the full refresh last read it (`account_snapshot.py --refresh-events`).
EVENT_INFO_PATH = DUMPS / "event_info_live.bin"
# Holowork's covers, work icons and bait pictures (`work_art.py`).
WORK_ART_DIR = DUMPS / "work_art"
# Every event seen + the account's result (`event_history.py`).
EVENT_HISTORY_PATH = DUMPS / "event_history.json"
# The ranking-border store dumps/cutoffs/<region>/<chapter>.jsonl, appended to only by
# `event_cutoffs.py` / `tracker_pull.py`.
CUTOFFS_STORE_DIR = DUMPS / "cutoffs"
CUTOFFS_SYNC_SCRIPT = REFRESH_DIR / "event_cutoffs.py"
CUTOFFS_PULL_SCRIPT = REFRESH_DIR / "tracker_pull.py"
CUTOFFS_GRADE_PATH = paths.HOLODORI / "main_MarathonRankingGrade.json"
CUTOFFS_GRADE_LANG_PATH = paths.HOLODORI / "main_LangMarathonRankingGrade_Eng.json"
# The 24/7 tracker on the VPS, reached over SSH (`tracker_remote.json`) or over HTTPS
# through api.holobuilder.dev (`server_api.json`, which also carries the admin key).
CUTOFFS_REMOTE_CONFIG = paths.STATE / "tracker_remote.json"
SERVER_API_PATH = paths.STATE / "server_api.json"

# ---------------------------------------------------------------------------
# Account-side scripts the routes run as subprocesses (they own their own writes).
# ---------------------------------------------------------------------------
REFRESH_SCRIPT = REFRESH_DIR / "refresh_all.py"
# The gacha store is data/gacha/*.jsonl, appended to only by `gacha_sync.py`; the export
# (`gacha_export.py`) writes its HTML file itself and reports it on a `WROTE` line.
GACHA_STORE_DIR = REPO_ROOT / "data" / "gacha"
GACHA_ART_DIR = GACHA_STORE_DIR / "art"
GACHA_SYNC_SCRIPT = REFRESH_DIR / "gacha_sync.py"
GACHA_EXPORT_SCRIPT = REFRESH_DIR / "gacha_export.py"
# The Park export (`park_export.py`): the maps and where every named spot lands on them.
PARK_EXPORT_DIR = DUMPS / "park_export"
PARK_SPOTS_PATH = PARK_EXPORT_DIR / "park_spots.json"
# today's pick, written by the account refresh (account_snapshot.write_park_state)
PARK_STATE_PATH = DUMPS / "park_state.json"


def holowork_state_path(account: str) -> Path:
    """One account's Holowork slots, station levels and offer log (`holowork_log.state_path`,
    written by account_snapshot.write_holowork_state)."""
    return DUMPS / f"holowork_state.{account}.json"


# each card's server parameter (Card/GetParameters), Holowork's card power
CARD_PARAMS_PATH = DUMPS / "card_params.json"
# every Free Chat read mark the refreshes have seen (park_free_chat.update_log)
PARK_FREE_CHAT_LOG_PATH = DUMPS / "park_free_chat_log.json"
# "Scan all areas" (park_scan.py): what the last scan did; the once-per-game-day rule reads it
PARK_SCAN_SCRIPT = REFRESH_DIR / "park_scan.py"
PARK_SCAN_LAST_PATH = DUMPS / "park_scan_last.json"
# The scan is off unless this is "1" (the desktop app's Settings set it; `start` reads it
# from the environment)
PARK_SCAN_ENV = "HB_PARK_SCAN"

# ---------------------------------------------------------------------------
# Pages and assets.
# ---------------------------------------------------------------------------
STATIC_DIR = paths.WEB_DIR / "static"
# The card portraits (`<card-id>.webp`, gitignored), served from where they live;
# `--art-dir` points at another checkout's copy.
DEFAULT_ART_DIR = REPO_ROOT / "tools" / "explorer" / "cards_explorer_art"
# The game's typeface, LINE Seed Sans (Latin subset, ExtraBold: the one weight the card face uses).
FONT_PATH = paths.WEB_DIR / "fonts" / "line-seed-sans-xbd-latin.woff2"
# The node glyphs (`skill_icons.py`).
ICONS_DIR = DUMPS / "skill_icons"
# The card art (`img_card_<family>_<key>.webp`), keyed by card id minus `card-`.
CARD_IMAGES_DIR = DUMPS / "card_images"
# Each outfit's square icon, the one the game's outfit selector draws
# (`outfit_icons.py`: `img_cos_2d_thumb_<card id minus card- and its rarity>.webp`).
OUTFIT_ICONS_DIR = DUMPS / "outfit_icons"
# The card's own chrome (`card_images.py`): element badge, generation ribbon, rarity band,
# star, bloom flower.
CHROME_DIR = DUMPS / "card_chrome"
# The game's official UI sprites the page shell and components draw.
UI_OFFICIAL_DIR = DUMPS / "ui_official"
# Per-character round face icons (`member_icons/<chr>.png`).
MEMBER_ICONS_DIR = DUMPS / "member_icons"
# The game's item icons (`img_item_thumb_*`) and `index.json`'s item -> asset map.
ITEM_ICONS_DIR = DUMPS / "item_icons"
# Song jackets (`song_jackets.py`).
JACKETS_DIR = DUMPS / "song_jackets"
# The leaders' Live2D figures (`live2d_build.py`; models/, motions/, expressions/, index.json)
# and the Cubism Core runtime, which each PC downloads from Live2D's own CDN.
LIVE2D_DIR = DUMPS / "live2d"
LIVE2D_CORE = DUMPS / "live2d_runtime" / "live2dcubismcore.min.js"
# The holomems' 3D chibis for the progress runner (`chibi_build.py`).
CHIBI_DIR = DUMPS / "chibi"


def read_json(path: Path) -> Any | None:
    """A JSON file, or `None` when it is absent. Read mode only: `test_no_writes.py`
    names this reader as one of the package's read sinks."""
    if not path.is_file():
        return None
    if path == CARDS_PATH:
        return read_cards_document(path, ladder_path=LADDER_PATH)
    if path == LADDER_PATH:
        doc = read_ladder_document(path)
        return {**doc, "cards": valid_ladder(doc)} if doc is not None else None
    return json.loads(path.read_text(encoding="utf-8"))


class BoardStateError(ValueError):
    """`board_state.json` is there but cannot be read as the account's boards."""


def read_board_state(path: Path | None = None) -> dict[str, dict]:
    """The account's boards (`board_state.json`) as `{chr: {"nodes": [...], "slots": {...}}}`.

    No capture yet (the file absent, or empty: 0 bytes) is no board at all, and a holomem the
    capture lacks has none either; a holomem written in the older shape (its node list alone)
    has its nodes and no socket. A file that is there and cannot be read as boards (not JSON, a
    root or an entry of another type, a read error) raises `BoardStateError` naming the file:
    an empty board there would tell the player they own no node."""
    path = path or BOARD_STATE_PATH

    def bad(why: str) -> BoardStateError:
        return BoardStateError(f"{path.name} cannot be read ({why}): run Refresh to capture the boards again")

    try:
        if not path.is_file() or path.stat().st_size == 0:
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise bad(f"{type(exc).__name__}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise bad(f"not JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise bad(f"its root is a {type(raw).__name__}, not an object by holomem")
    boards: dict[str, dict] = {}
    for chr_id, entry in raw.items():
        if isinstance(entry, list):
            nodes, slots = entry, dict[str, Any]()
        elif isinstance(entry, dict):
            nodes, slots = entry.get("nodes") or [], entry.get("slots") or {}
        else:
            raise bad(f"{chr_id} is a {type(entry).__name__}")
        if not isinstance(nodes, list) or not all(isinstance(n, str) for n in nodes):
            raise bad(f"{chr_id}: its nodes are not a list of node ids")
        if not isinstance(slots, dict):
            raise bad(f"{chr_id}: its slots are not an object by socket")
        boards[chr_id] = {"nodes": list(nodes), "slots": {k: v for k, v in slots.items() if v}}
    return boards


MASTER_INDEX_PATH = DUMPS / "master_index.json"
# The master `Poster` table: how many posters the game has, the maxed basis's Memory Bonus.
POSTER_PATH = REPO_ROOT / COLLECTION_POSTER_PATH


# What brings the game's shared data (catalogue, songs, events, pictures) to a clone of the
# repository: the script at its top, which runs every step of the refresh.
FULL_REFRESH = "refresh.cmd" if sys.platform == "win32" else "./refresh.sh"


def app_mode() -> bool:
    """True in the desktop app, whose shared data comes from the holobuilder server."""
    return os.environ.get("HB_APP_MODE") == "1"


def missing_game_data() -> list[Path]:
    """The files an account refresh needs that only a full refresh writes, of those not on disk:
    the charts (a folder without them was never refreshed), the tables that turn a card's exp into
    its level, and the board tables. Without them the account would be read into cards without a
    level and no board."""
    need = [
        CHARTS_PATH,
        MASTER_JSON_DIR / "main_Card.json",
        MASTER_JSON_DIR / "main_CardLevel.json",
        SKILLTREE_PATH,
        NODE_MASTER_PATH,
    ]
    return [p for p in need if not p.is_file()]


def missing_search_inputs(*, account: bool, materials: bool) -> list[Path]:
    """The files a search cannot run without that are not on disk. Every basis reads the
    catalogue, the boards and the game's level and board tables. The maxed basis also reads the
    master `Poster` table (its Memory Bonus counts every poster the game has). The account basis
    reads the account instead (owned cards, collection, snapshot, boards as bought), the skill
    rungs its card levels buy and the master index its board prices are read through; boards
    planned within the account's materials read its inventory. A file whose absence would only
    drop a bonus is listed too: a score that silently changes is worse than a search that does
    not start. The charts are checked where they are read (`leaf_inputs.chart_library`)."""
    need = [
        CARDS_PATH,
        REPO_ROOT / BOARD_PATH,
        CAPS_PATH,
        CURVE_PATH,
        SKILLTREE_PATH,
        NODE_MASTER_PATH,
    ]
    if account:
        need += [OWNED_PATH, COLLECTION_PATH, SNAPSHOT_PATH, BOARD_STATE_PATH, LADDER_PATH, MASTER_INDEX_PATH]
    else:
        need.append(POSTER_PATH)
    if account and materials:
        need.append(INVENTORY_PATH)
    return [p for p in need if not p.is_file()]
