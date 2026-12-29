"""Where an Upgrades result is kept, and the key it is kept under. Standard library only: the web
server reads results with it, the engine process writes them.

A result depends on the account (owned cards, their collection, boards, materials), the
catalogue, the open banners (through the order of the new cards: the first one is the Power-Up
control), the charts, the master's prices, the code it runs and the request (objectives and
settings). Its key hashes all of them, so a refresh, a collection edit or a banner that changes
that order makes a new key and the result is computed again; a gacha sync that leaves the order as
it was does not.

Each objective's part of a result is also kept on its own (a slice), under the same inputs and
code, the request's settings and that objective alone: the figures of an objective do not depend on
the other objectives asked with it, so a request that changes one song reuses the others' slices
and computes only what they lack.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

from upgrades import obtain

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DUMPS_REL = "tools/recon/proxy/dumps"
FOLDER_NAME = "upgrades"
KEEP = 8  # results kept; the oldest go first
# one objective's part of a result (`engine.slice_of`), reused by a later request that asks for it
# again with other objectives; the oldest go first
SLICES = "objectives"
KEEP_SLICES = 64

# every input the engine reads (the analyser's file-access log), relative to the checkout
ACCOUNT_FILES = (
    "config.json",
    "data/cards.json",
    "data/cards_next.json",
    "data/owned.json",
    "state/collection.json",
)
DUMPS_FILES = (
    "charts.json",
    "charts_all.json",
    "holomem_rating.json",
    "holodori/main_Music.json",
    "skilltree.json",
    "board.json",
    "board_state.json",
    "master_SkillTreeNode.json",
    "skill_ladder.json",
    "skill_ladder_next.json",
    "card_caps.json",
    "card_level_curve.json",
    "account_snapshot_main.json",
    "inventory.json",
    "holodori/main_CharacterLevel.json",
    "holodori/main_Character.json",
    "holodori/main_Mission.json",
    "holodori/main_MissionProgress.json",
    "holodori/main_Card.json",
    "holodori/main_CardLevelLimit.json",
    "holodori/main_SkillTreeNode.json",
    "holodori/main_LangItem_Eng.json",
    # where the board prices come from: the master's index, which names the price table by its
    # file, size and seed. A copy of it is kept only when it matches the index (the game's own, or
    # the one downloaded again when no local copy decrypts, which a run's plan may do), so the
    # index alone says which prices a result read: a copy appearing mid-run is no new input
    "master_index.json",
)
GACHA = "data/gacha"
# the code a result comes from, besides the engine's own: the model and the solver, the search
# and the materials planner it calls, the kernels' sources (tests are no part of it)
CODE = (
    ("src/hbuilder", ("*.py", "VERSION")),
    ("tools/upgrades", ("*.py",)),
    ("tools/web", ("*.py",)),
    ("tools/web/hbweb", ("achievements.py", "songs.py", "upgrades.py", "rating.py", "search.py")),
    ("tools/web/kernel", ("*.py", "*.c", "*.h")),
    ("tools/refresh", ("*.py",)),
)
_DIGESTS: dict[tuple, str] = {}


def folder(repo: Path = REPO) -> Path:
    return repo / DUMPS_REL / FOLDER_NAME


def code_files(repo: Path = REPO) -> list[Path]:
    """Every file of the code a result comes from (`CODE`); `src/hbuilder` with its subfolders."""
    out: set[Path] = set()
    for folder, patterns in CODE:
        base = repo / folder
        for pattern in patterns:
            found = base.rglob(pattern) if folder == "src/hbuilder" else base.glob(pattern)
            out.update(p for p in found if p.is_file() and not p.name.startswith("test_"))
    return sorted(out)


def code_digest(repo: Path = REPO) -> str:
    """The code a result comes from: a change to any of it is a new result. Read again only when
    a file's size or time changes (the page asks for the key every few seconds)."""
    files = code_files(repo)
    stamp = tuple((p.as_posix(), p.stat().st_size, p.stat().st_mtime_ns) for p in files)
    if stamp not in _DIGESTS:
        h = hashlib.sha256()
        for p in files:
            rel = p.relative_to(repo).as_posix()
            h.update(rel.encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n"))
        _DIGESTS.clear()
        _DIGESTS[stamp] = h.hexdigest()
    return _DIGESTS[stamp]


def _file_digest(h: hashlib._Hash, path: Path, label: str) -> None:
    h.update(b"\0" + label.encode() + b"\0")
    if not path.is_file():
        h.update(b"absent")
        return
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)


def collection_document(raw: dict, owned_ids: set[str]) -> dict:
    """The collection the engine runs on: no trial cards ("Try as owned"), no entry for a card
    the account does not own."""
    return dict(raw, trial=[], cards={k: v for k, v in (raw.get("cards") or {}).items() if k in owned_ids})


def owned_ids(repo: Path = REPO) -> set[str]:
    """The account's cards; none on a PC that has not read an account yet."""
    path = repo / "data" / "owned.json"
    owned = json.loads(path.read_bytes()) if path.is_file() else []
    return set(owned["owned"] if isinstance(owned, dict) else owned)


def checkout_collection(repo: Path = REPO) -> dict:
    """The checkout's collection as the engine runs on it (`collection_document`)."""
    path = repo / "state" / "collection.json"
    raw = json.loads(path.read_bytes()) if path.is_file() else {}
    return collection_document(raw, owned_ids(repo))


def inputs_digest(repo: Path = REPO, collection: dict | None = None) -> str:
    """One hash of every input file (the collection as the engine runs on it: `collection`, the
    copy a run made, else the checkout's)."""
    h = hashlib.sha256()
    for rel in ACCOUNT_FILES:
        if rel == "state/collection.json":
            doc = checkout_collection(repo) if collection is None else collection
            h.update(b"\0" + rel.encode() + b"\0" + json.dumps(doc, sort_keys=True).encode())
            continue
        _file_digest(h, repo / rel, rel)
    for name in DUMPS_FILES:
        _file_digest(h, repo / DUMPS_REL / name, name)
    h.update(b"\0new\0" + json.dumps(new_cards(repo)).encode())
    return h.hexdigest()


def new_cards(repo: Path = REPO) -> list[str]:
    """The new cards the engine runs, in its order: every 5-star the account does not own, by
    origin on the banners of the last gacha sync, then id. The catalogue is the one the engine
    scores: the base and its extension (`cards_next.json`), the records the loader admits."""
    from hbuilder.domain.catalogue import read_cards_document  # noqa: PLC0415

    path = repo / "data" / "cards.json"
    if not path.is_file():
        return []
    catalogue = read_cards_document(path)["cards"]
    return obtain.new_cards(catalogue, owned_ids(repo), obtain.origins(repo / GACHA, None))


BASES = ("account", "maxed")
RANKS = ("mine", "reachable", "all50")
FOCUSES = ("performance", "sense", "tech")


def request_settings(
    *,
    plan: bool = True,
    cards: str | None = None,
    blooms: str | None = None,
    limit: int | None = None,
    base: str = "account",
    rank: str = "mine",
    focus: str | None = None,
    max_level: int | None = None,
    team: dict | None = None,
) -> dict:
    """What a request sets besides its objectives (the page's: the defaults, its base and «My
    team»). The engine's own constants are part of its code; how many variants run at once changes
    no number. `team` is the canonical team (`team.canonical`); without one the settings, and so
    every key, are those of a request that never knew of teams."""
    if base not in BASES:
        raise ValueError(f"unknown base {base!r}")
    if rank not in RANKS:
        raise ValueError(f"unknown rank {rank!r}")
    if focus is not None and focus not in FOCUSES:
        raise ValueError(f"unknown focus {focus!r}")
    out: dict = {
        "plan": plan,
        "cards": cards,
        "blooms": blooms,
        "limit": limit,
        "base": base,
        "rank": "all50" if base == "maxed" else rank,
        "focus": focus,
        "max_level": max_level,
    }
    if team is not None:
        out["team"] = team
    return out


def base_of(doc: dict) -> str:
    """The base a kept result was computed on."""
    return str((doc.get("settings") or {}).get("base") or "account")


def request_key(objectives: list[dict], settings: dict) -> str:
    body = json.dumps({"objectives": objectives, "settings": settings}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def reading(repo: Path = REPO, collection: dict | None = None) -> tuple[str, str]:
    """The inputs and the code as one read of them sees them: the digests every key of a run is
    derived from, and what the run compares at its end before it keeps anything."""
    return inputs_digest(repo, collection), code_digest(repo)


def key_of(read_: tuple[str, str], objectives: list[dict], settings: dict) -> str:
    """The key of a result of `objectives` under one `reading`."""
    h = hashlib.sha256()
    for part in (*read_, request_key(objectives, settings)):
        h.update(part.encode() + b"\0")
    return h.hexdigest()[:32]


def key(objectives: list[dict], settings: dict, repo: Path = REPO, collection: dict | None = None) -> str:
    """The key of a result for these inputs; `collection`: the collection a run copied, in place
    of the checkout's."""
    return key_of(reading(repo, collection), objectives, settings)


def result_path(k: str, repo: Path = REPO) -> Path:
    return folder(repo) / f"{k}.json"


def read(k: str, repo: Path = REPO) -> dict | None:
    path = result_path(k, repo)
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_bytes())
        return None if incomplete(doc) else doc
    except (OSError, ValueError):
        return None


def team_of(doc: dict) -> dict | None:
    """The team a kept result was computed on (None: the best team)."""
    return (doc.get("settings") or {}).get("team")


ANY = "any"  # `latest(team=ANY)`: a result of any team


def latest(repo: Path = REPO, *, base: str | None = None, team: object = None) -> dict | None:
    """The newest result kept, whatever its key (a stale one is shown as stale); with `base`, the
    newest of that base (a result of the other base is never shown for this one). Of the best team
    (`team` None) or of that team: a «My team» result is never shown for the best team, nor one
    team's for another; `ANY`, of any team."""
    found = sorted(folder(repo).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in found:
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if incomplete(doc):
            continue
        if (base is None or base_of(doc) == base) and (team == ANY or team_of(doc) == team):
            return doc
    return None


def write(k: str, doc: dict, repo: Path = REPO) -> Path:
    """`doc` under key `k`, in one step (a reader never sees half a file); the oldest results
    beyond KEEP are removed."""
    target = result_path(k, repo)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    os.replace(tmp, target)
    held = sorted(target.parent.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in held[KEEP:]:
        old.unlink(missing_ok=True)
    return target


def slice_key(objective: dict, settings: dict, repo: Path = REPO, collection: dict | None = None) -> str:
    """The key of one objective's slice: the result key's inputs and code, the request's settings
    and that objective alone."""
    return key_of(reading(repo, collection), [objective], settings)


def read_slice(k: str, repo: Path = REPO) -> dict | None:
    path = folder(repo) / SLICES / f"{k}.json"
    try:
        return json.loads(path.read_bytes()) if path.is_file() else None
    except (OSError, ValueError):
        return None


def write_slice(k: str, doc: dict, repo: Path = REPO) -> Path:
    """One objective's slice under key `k`, in one step; the oldest beyond KEEP_SLICES go."""
    target = folder(repo) / SLICES / f"{k}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    os.replace(tmp, target)
    held = sorted(target.parent.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in held[KEEP_SLICES:]:
        old.unlink(missing_ok=True)
    return target


def failures(raw: dict, evaluation: dict) -> list[str]:
    """Execution errors, separate from expected catalogue and account omissions."""
    errors = []
    for diff, rec in raw.get("difficulties", {}).items():
        for name, variant in rec.get("variants", {}).items():
            if "error" in variant:
                errors.append(f"{diff} {name}: {variant['error']}")
        plan = rec.get("plan") or {}
        if "error" in plan:
            errors.append(f"{diff}: plan: {plan['error']}")
        for key, message in plan.get("selection_errors", {}).items():
            errors.append(f"{key}: plan: {message}")
        for key, by_card in plan.get("failures", {}).items():
            errors.extend(f"{key} plan {n}: {message}" for n, message in by_card.items())
        if not plan.get("failures"):
            errors.extend(
                f"{diff} plan {n}: {e}" for n, e in (plan.get("cards") or {}).get("errors", {}).items()
            )
    if not errors:
        for key, obj in evaluation.get("objectives", {}).items():
            errors.extend(
                f"{key} {n}: {a['error']}" for n, a in obj.get("actions", {}).items() if "error" in a
            )
    return errors


def incomplete(doc: dict) -> bool:
    return bool(doc.get("incomplete") or failures(doc.get("raw") or {}, doc.get("evaluation") or {}))


def focused(objectives: list[dict], settings: dict, key: str, repo: Path = REPO) -> dict | None:
    """A filtered view of a complete Any result from exactly this input snapshot."""
    focus = settings.get("focus")
    if not focus:
        return None
    snapshot = reading(repo)
    if key_of(snapshot, objectives, settings) != key:
        return None
    source = read(key_of(snapshot, objectives, dict(settings, focus=None)), repo)
    if source is None:
        return None
    ev = source["evaluation"]
    rows = {
        k: dict(o, actions={n: a for n, a in o["actions"].items() if a.get("focus") == focus})
        for k, o in ev["objectives"].items()
    }
    kept = {n for o in rows.values() for n in o["actions"]}
    return dict(
        source,
        key=key,
        settings=settings,
        raw=dict(source.get("raw") or {}, focus=focus),
        evaluation=dict(objectives=rows, actions={n: a for n, a in ev["actions"].items() if n in kept}),
    )


def confirmable(
    key: str, objectives: list[dict], settings: dict, name: str, repo: Path = REPO
) -> dict | None:
    """The saved result to extend, including an unsaved focus view of the same snapshot."""
    doc = read(key, repo) or focused(objectives, settings, key, repo)
    if not doc or doc.get("key") != key or not doc.get("raw", {}).get("shortlist"):
        return None
    for obj in doc["evaluation"]["objectives"].values():
        if obj["actions"].get(name, {}).get("checked") == "opening":
            return doc
    return None


def publish(
    k: str, doc: dict, parts: dict[str, dict], repo: Path, cancel: threading.Event, out: Path | None = None
) -> Path | None:
    """Stage complete files, replace the result last and undo any interrupted slice writes."""
    if incomplete(doc):
        raise ValueError("incomplete Upgrades result")
    target = out or result_path(k, repo)
    slices = folder(repo) / SLICES
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path | None] = {}
    temps = []

    def stage(dest: Path, body: bytes) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".tmp", delete=False) as f:
            p = Path(f.name)
            temps.append(p)
            f.write(body)
        return p

    committed = False
    try:
        for dest, part in [*((slices / f"{sk}.json", sl) for sk, sl in parts.items()), (target, doc)]:
            if cancel.is_set():
                return None
            staged[dest] = stage(dest, json.dumps(part, ensure_ascii=False).encode())
        for dest, tmp in staged.items():
            previous = stage(dest, dest.read_bytes()) if dest.is_file() else None
            if cancel.is_set():
                return None
            os.replace(tmp, dest)
            backups[dest] = previous
        if cancel.is_set():
            return None
        committed = True
    finally:
        if not committed:
            for dest, prev in reversed(backups.items()):
                if prev is None:
                    dest.unlink(missing_ok=True)
                else:
                    os.replace(prev, dest)
        for temp in temps:
            temp.unlink(missing_ok=True)
    for where, keep in [(slices, KEEP_SLICES), *([] if out else [(folder(repo), KEEP)])]:
        try:
            held = sorted(where.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in held[keep:]:
                path.unlink(missing_ok=True)
        except OSError:
            pass  # Concurrent readers can delay pruning until the next publication.
    return target
