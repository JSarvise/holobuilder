"""content_spec + publish: what goes to the server, and that a publish only adds. No network."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import content_spec as cs  # noqa: E402
import publish as pub  # noqa: E402

D = cs.D


def test_kind_of_sorts_sync_lazy_and_never_the_account():
    assert cs.kind_of(D + "charts.json") == "sync"
    assert cs.kind_of(D + "live2d/models/00031-nene-0001-00/x.moc3") == "lazy"
    assert cs.kind_of(D + "chibi/models/sdcos-00031-nene-0001-00.glb") == "lazy"
    assert cs.kind_of(D + "outfit_icons/img_cos_2d_thumb_00031-uniq-0105-00.webp") == "lazy"
    # the account never leaves the PC
    for rel in ("account_snapshot_main.json", "board_state.json", "card_params.json", "inventory.json"):
        assert cs.kind_of(D + rel) is None, rel
    assert cs.kind_of("state/account_credential.json") is None
    # skill_icons: the node glyphs, not the song jackets pulled next to them
    assert cs.kind_of(D + "skill_icons/img_skill_icon_tree_01.png") == "sync"
    assert cs.kind_of(D + "skill_icons/img_music_jacket_m0145.png") is None
    # half-written and backup files
    assert cs.kind_of(D + "charts.json.123.tmp") is None
    assert cs.kind_of(D + "live2d/models/a/.hidden") is None


def make_tree(root: Path) -> None:
    for rel, body in {
        D + "charts.json": b"charts",
        D + "board_state.json": b"mine",
        D + "live2d/index.json": b"{}",
        D + "live2d/models/a/model.moc3": b"moc",
        D + "live2d/models/a/tex.webp": b"moc",  # same bytes as model.moc3
        D + "skill_icons/img_music_jacket_m1.png": b"big",
    }.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)


def test_manifest_lists_only_the_spec_with_hashes(tmp_path):
    make_tree(tmp_path)
    m = pub.build_manifest(tmp_path, {}, now=0)
    assert sorted(m["files"]) == [
        D + "charts.json",
        D + "live2d/index.json",
        D + "live2d/models/a/model.moc3",
        D + "live2d/models/a/tex.webp",
    ]
    assert m["files"][D + "charts.json"] == {
        "sha256": pub.sha256_file(tmp_path / D / "charts.json"),
        "size": 6,
        "kind": "sync",
    }
    assert pub.summary(m) == {"sync": {"files": 2, "bytes": 8}, "lazy": {"files": 2, "bytes": 6}}
    assert m["id"] == "19700101T000000Z"


TREE, CARDS = D + "skilltree.json", D + "cards_enriched.json"
NODES = {"nodes": {"é": [1.5]}, "members": []}


def account_tree(root: Path) -> dict[str, bytes]:
    """The two published files that hold a publisher's account, as an older refresh leaves them."""
    (root / D).mkdir(parents=True, exist_ok=True)
    tree = {**NODES, "unlocked": {"chr-1": ["S-001"]}, "placed": {"chr-1": {}}}
    cards = [
        {"id": "held", "stats": {"total": 7}, "stats_max": {"total": 9}},
        {"id": "other", "stats": None, "stats_max": {"total": 8}},
    ]
    (root / TREE).write_text(json.dumps(tree), "utf-8")
    (root / CARDS).write_text(json.dumps(cards, indent=2), "utf-8")
    return {rel: (root / rel).read_bytes() for rel in (TREE, CARDS)}


def sent(root: Path, todo: dict[str, str]) -> dict[str, bytes]:
    buf = io.BytesIO()
    pub.write_tar(buf, root, todo)
    with tarfile.open(fileobj=io.BytesIO(buf.getvalue())) as tar:
        return {todo[m.name.split("/")[-1]]: tar.extractfile(m).read() for m in tar.getmembers()}


def test_the_publisher_s_account_stays_out_of_what_goes_up(tmp_path, monkeypatch):
    """Whatever the files on this PC hold, and whatever hash of them the cache remembers."""
    monkeypatch.setattr(pub, "_CHECKED_FILES", ())
    before = account_tree(tmp_path)
    cache = {}
    for rel in before:
        st = (tmp_path / rel).stat()
        cache[rel] = {"key": [st.st_size, st.st_mtime_ns], "sha256": pub.sha256_file(tmp_path / rel)}
    m = pub.build_manifest(tmp_path, cache)
    pub.check_manifest_inputs(tmp_path, m)
    got = sent(tmp_path, pub.missing_objects(m, set()))

    assert got[TREE] == json.dumps(NODES, ensure_ascii=False, separators=(",", ":")).encode()
    assert json.loads(got[CARDS]) == [
        {"id": "held", "stats": None, "stats_max": {"total": 9}},
        {"id": "other", "stats": None, "stats_max": {"total": 8}},
    ]
    for rel, body in got.items():
        entry = m["files"][rel]
        assert (entry["sha256"], entry["size"]) == (hashlib.sha256(body).hexdigest(), len(body))
    assert {rel: (tmp_path / rel).read_bytes() for rel in before} == before


def test_a_file_with_nothing_of_an_account_goes_up_as_it_is(tmp_path):
    account_tree(tmp_path)
    bodies = {TREE: b'{ "nodes": {} }\r\n', CARDS: b'[\r\n {"id": "a", "stats": null}, {"id": "b"}]'}
    for rel, body in bodies.items():
        (tmp_path / rel).write_bytes(body)
    assert sent(tmp_path, pub.missing_objects(pub.build_manifest(tmp_path, {}), set())) == bodies


@pytest.mark.parametrize(("rel", "said"), [(TREE, "unlocked, placed"), (CARDS, "stats")])
def test_an_account_that_would_still_go_up_is_refused(tmp_path, monkeypatch, rel, said):
    monkeypatch.setattr(pub, "_CHECKED_FILES", ())
    account_tree(tmp_path)
    monkeypatch.setitem(pub._ACCOUNT_PARTS, rel, lambda doc: False)
    with pytest.raises(ValueError, match=f"{Path(rel).name} would publish the account's {said}"):
        pub.check_manifest_inputs(tmp_path, pub.build_manifest(tmp_path, {}))


def test_a_file_rewritten_during_the_publish_is_not_sent_under_the_old_name(tmp_path, monkeypatch):
    monkeypatch.setattr(pub, "_CHECKED_FILES", ())
    account_tree(tmp_path)
    m = pub.build_manifest(tmp_path, {})
    (tmp_path / TREE).write_text(json.dumps({"nodes": {}, "members": ["new"]}), "utf-8")
    with pytest.raises(ValueError, match="changed"):
        sent(tmp_path, pub.missing_objects(m, set()))
    with pytest.raises(ValueError, match="changed"):
        pub.check_manifest_inputs(tmp_path, m)


def test_hash_cache_skips_unchanged_files(tmp_path, monkeypatch):
    make_tree(tmp_path)
    cache: dict = {}
    pub.build_manifest(tmp_path, cache)
    calls = []
    monkeypatch.setattr(pub, "sha256_file", lambda p: calls.append(p) or "x" * 64)
    pub.build_manifest(tmp_path, cache)
    assert calls == []  # nothing changed: nothing rehashed
    (tmp_path / D / "charts.json").write_bytes(b"charts v2")
    pub.build_manifest(tmp_path, cache)
    assert [p.name for p in calls] == ["charts.json"]


def test_only_missing_objects_are_sent_once_each(tmp_path):
    make_tree(tmp_path)
    m = pub.build_manifest(tmp_path, {})
    charts = m["files"][D + "charts.json"]["sha256"]
    todo = pub.missing_objects(m, remote={charts})
    assert charts not in todo
    assert len(todo) == 2  # index.json + one copy of the moc bytes
    buf = io.BytesIO()
    pub.write_tar(buf, tmp_path, todo)
    names = tarfile.open(fileobj=io.BytesIO(buf.getvalue())).getnames()
    assert sorted(names) == sorted(pub.object_name(s) for s in todo)
    assert all(n.startswith("objects/") and len(n.split("/")[-1]) == 64 for n in names)


def test_the_achievements_page_tables_are_synced_and_a_publish_without_them_still_works(tmp_path):
    """Every master export the Achievements page reads reaches the app with the sync; a publisher
    whose refresh has not written them yet still publishes everything else."""
    sys.path.insert(0, str(HERE.parent / "web"))
    from hbweb import achievements  # noqa: PLC0415

    for t in achievements.REQUIRED_TABLES + achievements.OPTIONAL_TABLES:
        assert cs.kind_of(D + f"holodori/main_{t}.json") == "sync", t
    make_tree(tmp_path)
    assert not any("holodori" in rel for rel in pub.build_manifest(tmp_path, {}, now=0)["files"])
    mission = tmp_path / D / "holodori" / "main_Mission.json"
    mission.parent.mkdir(parents=True)
    mission.write_bytes(b"[]")
    assert (
        pub.build_manifest(tmp_path, {}, now=0)["files"][D + "holodori/main_Mission.json"]["kind"] == "sync"
    )


def test_the_holowork_page_tables_are_synced():
    """Every master export the Holowork page reads reaches the app with the sync (an app without
    them yet shows the page's one-line message; an older app only stores them)."""
    sys.path.insert(0, str(HERE.parent / "web"))
    from hbweb import holowork  # noqa: PLC0415

    for path in (
        holowork.WORK_PATH,
        holowork.RANK_PATH,
        holowork.MISSION_PROGRESS_PATH,
        holowork.SETTING_PATH,
        holowork.LANG_WORK_PATH,
    ):
        assert cs.kind_of(D + f"holodori/{path.name}") == "sync", path.name
