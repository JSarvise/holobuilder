"""The Achievements page: `GET /api/achievements`, every holomem's Holomem Rank and the
achievements that raise it, from the account snapshot and the master exports.

A holomem's rank comes from its EXP, and the EXP comes only from its own achievements: every
tier of a holomem achievement (`MissionProgress.rewardCharacterExpQuantity`) adds to that
holomem, and `CharacterLevel` turns the total into the rank and the Holomem Board points.
Each tier is `done` (claimed), `claim` (reached, reward not yet received), `open`, or
`blocked` when the game does not hold the content it asks for yet (cards, outfits, solo
songs, training and bloom stages, board nodes the rank's points can pay for).

"What to do first" is two lists: the holomems that rank up with the fewest Lives as Leader on
their own song (every Live adds one play to the general and the song count; a clear at the
song's level also completes the "clear a song at Lv X or higher" tiers it covers), and the
units whose rank total is closest to its next reward.

Absent inputs are a first-class `{available: False}` naming what to run, never a 500.
"""

from __future__ import annotations

import datetime
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hbweb import config

if TYPE_CHECKING:
    from hbweb.router import Handler

ACHIEVEMENT_CATEGORY = "MissionCategoryType_MISSION_CATEGORY_TYPE_ACHIEVEMENT"
TYPE_PREFIX = "MissionType_MISSION_TYPE_"
STONE = "ResourceType_RESOURCE_TYPE_STONE_TOTAL"
SOLO = "MusicSingerType_MUSIC_SINGER_TYPE_SOLO"
UNIT_SUM = "absolute_character_level_sum"

# The tables the page cannot work without, and the ones that only add names and ceilings.
REQUIRED_TABLES = ("Mission", "MissionProgress", "CharacterLevel", "Character")
OPTIONAL_TABLES = (
    "LangMission_Eng",
    "CharacterGrouping",
    "LangCharacterGrouping_Eng",
    "Music",
    "LangMusic_Eng",
    "MusicDifficulty",
    "Card",
    "Costume",
    "CardLevelLimit",
    "CardPotential",
    "SkillTreeNode",
)

# Mission type -> the player action that advances it (the page's groups).
ACTION = {
    "increment_live_play_count": "live",
    "increment_live_clear_count": "live",
    "increment_live_highest_score": "score",
    "absolute_live_deck_evaluation_value": "score",
    "absolute_music_highest_score_rating": "score",
    "absolute_card_level_sum_by_card_id": "members",
    "increment_card_level_limit_break_count": "members",
    "absolute_card_level_limit_break": "members",
    "increment_card_upgrade_potential_count": "members",
    "absolute_card_upgrade_potential": "members",
    "absolute_skill_tree_release_count": "members",
    "increment_card_get_count": "pulls",
    "absolute_card_get_unique_count": "pulls",
    "absolute_costume_get_count": "pulls",
    "absolute_music_release_count_by_character_id": "songs",
    "absolute_park_emotion_get_count": "park",
    "absolute_park_talk_free_unique_count": "park",
    "increment_combo_card_game_same_category_three_card_count": "park",
    "increment_work_finish_count": "park",
    "absolute_character_level": "rank",
    "increment_character_get_count": "rank",
}
BOARD_COUNT = "absolute_skill_tree_release_count"
LIVE_PLAYS = "increment_live_play_count"
LIVE_CLEARS = "increment_live_clear_count"


# ---------------------------------------------------------------------------
# Reading.
# ---------------------------------------------------------------------------
def table(name: str) -> list[dict] | None:
    """`main_<name>.json` from the master exports, or None when absent."""
    rows = config.read_json(config.MASTER_JSON_DIR / f"main_{name}.json")
    return rows if isinstance(rows, list) else None


def lang(rows: Iterable[Mapping] | None) -> dict[str, str]:
    """{lang id: English text} from a `Lang*_Eng` export."""
    return {_s(r.get("id")): (r.get("data") or {}).get("text", "") for r in rows or []}


def received_thresholds(value: Any) -> list[int] | None:
    """The thresholds whose reward the account received, from a snapshot `missions` row.

    The refresh writes a list of integers. Older refreshes wrote the packed varints as text
    decoded as UTF-8 with replacement, one string per protobuf segment (a list of strings when
    the field came in several): such a string round-trips exactly unless a byte was replaced (a
    value of 128 or more), and then the list is unknown (None)."""
    if value is None:
        return []
    if isinstance(value, list):
        out: list[int] = []
        for part in value:
            got = None if isinstance(part, list) else received_thresholds(part)
            if got is None:
                return None
            out += got
        return out
    if isinstance(value, int):
        return [value]
    if not isinstance(value, str) or "�" in value:
        return None
    raw = value.encode("utf-8")
    out, i = [], 0
    while i < len(raw):
        v = shift = 0
        while True:
            if i >= len(raw):
                return None
            b = raw[i]
            i += 1
            v |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        out.append(v)
    return out


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _s(v: Any) -> str:
    """A master id as a dict key ("" when absent)."""
    return "" if v is None else str(v)


def _first(v: Any) -> str | None:
    if isinstance(v, list):
        return str(v[0]) if v else None
    return str(v) if v else None


def mission_kind(data: Mapping) -> str:
    t = str(data.get("type") or "")
    return t[len(TYPE_PREFIX) :].lower() if t.startswith(TYPE_PREFIX) else t.lower()


# ---------------------------------------------------------------------------
# The model.
# ---------------------------------------------------------------------------
class Levels:
    """One `CharacterLevel` group: cumulative EXP and the board points granted per rank."""

    def __init__(self, rows: Iterable[Mapping]):
        self.rows = sorted(
            (_int(d.get("level")), _int(d.get("exp")), _int(d.get("skillTreePointQuantity"))) for d in rows
        )
        self.points: dict[int, int] = {}
        acc = 0
        for lv, _, pts in self.rows:
            acc += pts
            self.points[lv] = acc

    def rank(self, exp: int) -> int:
        return max((lv for lv, e, _ in self.rows if exp >= e), default=1)

    def exp_at(self, rank: int) -> int | None:
        return next((e for lv, e, _ in self.rows if lv == rank), None)

    def granted_at(self, rank: int) -> int:
        return next((p for lv, _, p in self.rows if lv == rank), 0)


def content_caps(tables: Mapping[str, list[dict] | None]) -> dict[str, Counter]:
    """Per mission kind, {chr: the highest progress the game's content allows}."""
    caps: dict[str, Counter] = {}
    cards = tables.get("Card")
    if cards:
        lb_top: dict[str, int] = defaultdict(int)
        lv_top: dict[str, int] = defaultdict(int)
        for r in tables.get("CardLevelLimit") or []:
            d = r.get("data") or {}
            g = _s(d.get("groupId"))
            lb_top[g] = max(lb_top[g], _int(d.get("limitBreakCount")))
            lv_top[g] = max(lv_top[g], _int(d.get("levelLimit")))
        pot_top: dict[str, int] = defaultdict(int)
        for r in tables.get("CardPotential") or []:
            d = r.get("data") or {}
            g = _s(d.get("groupId"))
            pot_top[g] = max(pot_top[g], _int(d.get("upgradeCount")))
        n_cards: Counter = Counter()
        train: Counter = Counter()
        bloom: Counter = Counter()
        level_sum: Counter = Counter()
        for r in cards:
            d = r.get("data") or {}
            c = d.get("characterId")
            n_cards[c] += 1
            train[c] += lb_top.get(_s(d.get("cardLevelLimitGroupId")), 0)
            bloom[c] += pot_top.get(_s(d.get("cardPotentialGroupId")), 0)
            level_sum[c] += lv_top.get(_s(d.get("cardLevelLimitGroupId")), 0)
        caps["absolute_card_get_unique_count"] = n_cards
        if tables.get("CardLevelLimit"):
            caps["increment_card_level_limit_break_count"] = train
            caps["absolute_card_level_sum_by_card_id"] = level_sum
        if tables.get("CardPotential"):
            caps["increment_card_upgrade_potential_count"] = bloom
    if tables.get("Costume"):
        caps["absolute_costume_get_count"] = Counter(
            (r.get("data") or {}).get("characterId") for r in tables["Costume"] or []
        )
    if tables.get("Music"):
        solo: Counter = Counter()
        for r in tables["Music"] or []:
            d = r.get("data") or {}
            if d.get("musicSingerType") == SOLO:
                for c in d.get("characterIds") or []:
                    solo[c] += 1
        caps["absolute_music_release_count_by_character_id"] = solo
    return caps


def node_costs(rows: Iterable[Mapping] | None) -> list[int]:
    """Every board node's point cost, cheapest first (one per node group)."""
    cost: dict[str, int] = {}
    for r in rows or []:
        d = r.get("data") or {}
        cost[_s(d.get("groupId"))] = _int(d.get("consumptionSkillTreePointQuantity"))
    return sorted(cost.values())


def nodes_for(points: int, costs: list[int]) -> int:
    """How many nodes `points` can pay for at best (the cheapest ones, paths ignored)."""
    n = spent = 0
    for c in costs:
        if spent + c > points:
            break
        spent += c
        n += 1
    return n


def holomem_state(
    chr_id: str,
    exp: int,
    missions: list[Mapping],
    progress: Mapping[str, Mapping],
    tiers: Mapping[str, list[tuple[int, int]]],
    levels: Levels,
    caps: Mapping[str, Counter],
    costs: list[int] | None,
    song_level: Mapping[str, int],
    texts: Mapping[str, str],
    songs: Mapping[str, str],
    progress_known: bool = True,
) -> dict[str, Any]:
    """One holomem: rank, EXP, and every achievement tier with its state.

    A tier is `done`, `claim` (reached, its reward not received), `unknown` (reached, or not
    known to be reached, and nothing says whether its reward was received), `blocked` (beyond
    what the game's content allows today) or `open`. Without the snapshot's achievement progress
    (`progress_known` false) only the rank, the EXP and the content's limits are known: the
    counts and the Lives are None."""
    rank = levels.rank(exp)
    next_exp = levels.exp_at(rank + 1)
    rows: list[dict[str, Any]] = []
    song = None
    claims_unknown = 0
    for m in missions:
        d = m.get("data") or {}
        kind = mission_kind(d)
        mid = _s(m.get("id") or d.get("id"))
        if kind == LIVE_PLAYS and _first(d.get("targetIds1")):
            song = _first(d.get("targetIds1"))
        u = progress.get(mid) or {}
        prog = _int(u.get("progress"))
        got = received_thresholds(u.get("reward_received_thresholds"))
        if got is None:
            claims_unknown += 1
        cap = caps[kind].get(chr_id) if kind in caps else None
        out_tiers: list[dict[str, Any]] = []
        for th, e in tiers.get(mid, []):
            if not progress_known:
                state = "blocked" if cap is not None and th > cap else "unknown"
            elif prog >= th:
                state = "unknown" if got is None else "claim" if th not in got else "done"
            elif cap is not None and th > cap:
                state = "blocked"
            else:
                state = "open"
            out_tiers.append({"t": th, "exp": e, "state": state})
        rows.append(
            {
                "id": mid,
                "kind": kind,
                "action": ACTION.get(kind, "other"),
                "text": texts.get(d.get("descriptionLangId") or "", "")
                or texts.get(d.get("nameLangId") or "", ""),
                "song": songs.get(_first(d.get("targetIds1")) or "") if kind == LIVE_PLAYS else None,
                "min_lv": _int(_first(d.get("targetIds2"))) if kind == LIVE_CLEARS else None,
                "progress": prog if progress_known else None,
                "tiers": out_tiers,
                "order": _int(d.get("order")),
            }
        )
    rows.sort(key=lambda r: r["order"])

    # The board-count tiers need the points of the rank the rest of the content allows,
    # which they raise in turn: iterate to the fixed point.
    def reachable(r: Mapping[str, Any]) -> int:
        return sum(t["exp"] for t in r["tiers"] if t["state"] != "blocked")

    if costs:
        rest = sum(reachable(r) for r in rows if r["kind"] != BOARD_COUNT)
        allowed = -1
        board_rows = [r for r in rows if r["kind"] == BOARD_COUNT]
        n_nodes = 0
        while True:
            n_nodes = nodes_for(levels.points.get(levels.rank(rest + max(allowed, 0)), 0), costs)
            now = sum(t["exp"] for r in board_rows for t in r["tiers"] if t["t"] <= n_nodes)
            if now == allowed:
                break
            allowed = now
        # beyond the nodes the content can pay for: an open tier, and a tier whose progress was
        # not read (one the account reached cannot be beyond them)
        unread = "open" if progress_known else "unknown"
        for r in board_rows:
            for t in r["tiers"]:
                if t["state"] in ("open", unread) and t["t"] > n_nodes:
                    t["state"] = "blocked"

    by_action: Counter = Counter()
    blocked = done = total = claim = unknown = claim_exp = unknown_exp = 0
    for r in rows:
        for t in r["tiers"]:
            total += 1
            if t["state"] == "open":
                by_action[r["action"]] += t["exp"]
            elif t["state"] == "blocked":
                blocked += t["exp"]
            elif t["state"] == "claim":
                claim += 1
                claim_exp += t["exp"]
            elif t["state"] == "unknown":
                unknown += 1
                unknown_exp += t["exp"]
            else:
                done += 1
    ceiling = levels.rank(sum(reachable(r) for r in rows))
    slv = song_level.get(song or "", 0)

    def lives_needed(with_clears: bool, maybe_claimed: int = 0) -> int | None:
        """Lives to the next rank once the rewards to claim are claimed (`AchievementReceive
        Reward` answers with the holomem's EXP and level-up results, so the EXP comes with the
        claim): 0 when claiming is enough. `maybe_claimed` counts the EXP of reached tiers
        whose claim is unknown as still to claim."""
        if next_exp is None or not progress_known:
            return None
        need = next_exp - exp - claim_exp - maybe_claimed
        if need <= 0:
            return 0
        # Each Live adds one to every play count and, cleared at the song's top level, to
        # every clear count whose minimum level it meets: a tier falls once its gap is covered.
        steps = [
            (t["t"] - r["progress"], t["exp"])
            for r in rows
            if r["kind"] == LIVE_PLAYS
            or (with_clears and r["kind"] == LIVE_CLEARS and r["min_lv"] is not None and r["min_lv"] <= slv)
            for t in r["tiers"]
            if t["state"] == "open"
        ]
        for n in range(1, 1001):
            gain = sum(e for gap, e in steps if gap <= n)
            if gain >= need:
                return n
        return None

    plays_only = lives_needed(False)
    with_clear = lives_needed(True)
    # a reached tier whose claim is unknown may still hold its EXP: the Lives are then between
    # `lives_low` (all of it to claim) and `lives` (all of it already received)
    lives_low = lives_needed(True, unknown_exp) if progress_known else None
    return {
        "id": chr_id,
        "exp": exp,
        "rank": rank,
        "rank_exp": levels.exp_at(rank) or 0,
        "next_exp": next_exp,
        "points_next": levels.granted_at(rank + 1) if next_exp is not None else 0,
        "ceiling_rank": ceiling,
        "done": done if progress_known else None,
        "claim": claim if progress_known else None,
        "unknown": unknown,
        "claim_exp": claim_exp,
        "total": total,
        "claims_unknown": claims_unknown,
        "pending": dict(by_action),
        "blocked_exp": blocked,
        "song": songs.get(song or "") or song,
        "song_lv": slv or None,
        "lives": with_clear,
        "lives_low": lives_low,
        "lives_need_clear": with_clear is not None and with_clear != plays_only,
        "achievements": rows,
    }


def build(snapshot: Mapping, tables: Mapping[str, list[dict] | None]) -> dict[str, Any]:
    """The page's payload from the snapshot and the master tables (all present that exist)."""
    chars = {_s(r.get("id")): r.get("data") or {} for r in tables["Character"] or []}
    level_groups: dict[str, list[Mapping]] = defaultdict(list)
    for r in tables["CharacterLevel"] or []:
        d = r.get("data") or {}
        level_groups[_s(d.get("groupId"))].append(d)
    tiers: dict[str, list[tuple[int, int]]] = defaultdict(list)
    stones: dict[tuple[str, int], int] = {}
    for r in tables["MissionProgress"] or []:
        d = r.get("data") or {}
        mid, th = _s(d.get("missionId") or r.get("mission_id")), _int(d.get("threshold"))
        tiers[mid].append((th, _int(d.get("rewardCharacterExpQuantity"))))
        stones[(mid, th)] = sum(
            _int(x.get("quantity")) for x in d.get("rewards") or [] if x.get("resourceType") == STONE
        )
    for k in tiers:
        tiers[k].sort()
    per_chr: dict[str, list[Mapping]] = defaultdict(list)
    unit_missions: dict[str, str] = {}
    for r in tables["Mission"] or []:
        d = r.get("data") or {}
        if d.get("categoryType") != ACHIEVEMENT_CATEGORY:
            continue
        if d.get("characterId"):
            per_chr[d["characterId"]].append(r)
        elif mission_kind(d) == UNIT_SUM and _first(d.get("targetIds1")):
            unit_missions[_first(d.get("targetIds1")) or ""] = _s(r.get("id") or d.get("id"))
    texts = lang(tables.get("LangMission_Eng"))
    song_titles: dict[str, str] = {}
    if tables.get("Music") is not None:
        mt = lang(tables.get("LangMusic_Eng"))
        song_titles = {
            _s(r.get("id")): mt.get(_s((r.get("data") or {}).get("titleLangId")), _s(r.get("id")))
            for r in tables["Music"] or []
        }
    song_level: dict[str, int] = defaultdict(int)
    for r in tables.get("MusicDifficulty") or []:
        d = r.get("data") or {}
        sid = _s(d.get("musicId"))
        song_level[sid] = max(song_level[sid], _int(d.get("difficultyLevel")))
    caps = content_caps(tables)
    costs = node_costs(tables.get("SkillTreeNode")) or None
    # A snapshot without the field (written before the refresh read achievements) says nothing
    # about them: only what `characters` gives is shown.
    progress_known = isinstance(snapshot.get("missions"), list)
    progress = {_s(m.get("mission_id")): m for m in snapshot.get("missions") or []}

    holomems = []
    ranks: dict[str, int] = {}
    for c in snapshot.get("characters") or []:
        cid = _s(c.get("character_id"))
        info = chars.get(cid)
        if not info or cid not in per_chr:
            continue
        levels = Levels(
            level_groups.get(_s(info.get("characterLevelGroupId"))) or next(iter(level_groups.values()), [])
        )
        h = holomem_state(
            cid,
            _int(c.get("exp")),
            per_chr[cid],
            progress,
            tiers,
            levels,
            caps,
            costs,
            song_level,
            texts,
            song_titles,
            progress_known,
        )
        h["name"] = info.get("shortNameEng") or cid
        h["color"] = "#" + str(info.get("color1") or "8C8BB8")
        h["order"] = _int(info.get("order"))
        ranks[cid] = h["rank"]
        holomems.append(h)
    holomems.sort(key=lambda h: h["order"])

    units = []
    group_names = lang(tables.get("LangCharacterGrouping_Eng"))
    for r in tables.get("CharacterGrouping") or []:
        d = r.get("data") or {}
        uid = _s(r.get("id"))
        umid = unit_missions.get(uid)
        if not umid:
            continue
        members = [m for m in d.get("characterIds") or [] if m in ranks]
        total = sum(ranks[m] for m in members)
        nxt = next((th for th, _ in tiers.get(umid, []) if th > total), None)
        units.append(
            {
                "id": uid,
                "name": group_names.get(_s(d.get("nameLangId")), uid),
                "members": members,
                "sum": total,
                "next": nxt,
                "gap": None if nxt is None else nxt - total,
                "gems": stones.get((umid, nxt), 0) if nxt is not None else 0,
            }
        )
    units.sort(key=lambda u: (u["gap"] is None, u["gap"] or 0, u["name"]))

    return {
        "available": True,
        "rank_total": sum(ranks.values()),
        "progress_known": progress_known,
        "done": sum(h["done"] for h in holomems) if progress_known else None,
        "claim": sum(h["claim"] for h in holomems) if progress_known else None,
        "unknown": sum(h["unknown"] for h in holomems),
        "total": sum(h["total"] for h in holomems),
        "claims_unknown": sum(h["claims_unknown"] for h in holomems),
        "holomems": holomems,
        "units": units,
    }


def payload() -> dict[str, Any]:
    snap_path: Path = config.SNAPSHOT_PATH
    snapshot = config.read_json(snap_path)
    if not isinstance(snapshot, dict) or not snapshot.get("characters"):
        return {
            "available": False,
            "reason": "No account read yet: press Refresh.",
        }
    tables = {t: table(t) for t in (*REQUIRED_TABLES, *OPTIONAL_TABLES)}
    missing = [t for t in REQUIRED_TABLES if not tables[t]]
    if missing:
        fix = (
            "press Refresh, or restart the app to download it"
            if config.app_mode()
            else f"run {config.FULL_REFRESH}"
        )
        return {
            "available": False,
            "reason": "Game data missing (" + ", ".join(f"main_{t}.json" for t in missing) + f"): {fix}.",
        }
    out = build(snapshot, tables)
    try:
        ts = snap_path.stat().st_mtime
        out["refreshed_at"] = datetime.datetime.fromtimestamp(ts, datetime.UTC).isoformat()
    except OSError:
        out["refreshed_at"] = None
    return out


def serve_achievements(h: Handler) -> None:
    """`GET /api/achievements`."""
    try:
        h.reply_json(200, payload())
    except Exception as exc:  # noqa: BLE001
        h.reply_error(exc)
