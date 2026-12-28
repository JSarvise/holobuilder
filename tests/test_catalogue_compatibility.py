"""Content shared by different installed app versions."""

import copy
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from hbuilder import paths
from hbuilder.domain.catalogue import Skipped, card_records_by_id, extension, read_ladder_document
from hbuilder.domain.collection import skill_ladder_from_mapping
from hbuilder.domain.loader import load_cards
from hbuilder.domain.schema import SchemaError
from hbuilder.inputs import _LoadFailure, apply_collection, default_paths, load_inputs

sys.path[:0] = [str(paths.REFRESH_DIR), str(paths.APP_DIR), str(paths.WEB_DIR)]
import card_append  # noqa: E402
import import_to_cards  # noqa: E402
import publish  # noqa: E402
import skills  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures/leader_gate"


@pytest.fixture
def imported(tmp_path):
    cards = tmp_path / default_paths().cards
    ladder = tmp_path / paths.DUMPS_REL / "skill_ladder.json"
    for path in (cards, ladder):
        path.parent.mkdir(parents=True)
    cards.write_bytes(card_append.encode({"schema_version": "2", "cards": []}))

    def read_gate(obj):
        if obj.get("kind") == "unknown" and "raw" in obj:
            return skills.parse_gate(obj["raw"])
        return obj

    source = json.loads((FIXTURE / "cards_enriched.json").read_bytes(), object_hook=read_gate)
    records, _, _ = import_to_cards.to_records(source)
    steps, missing = import_to_cards.to_skill_ladder(source)
    assert not missing
    ordinary = {**records[0], "id": "ordinary", "skills": {k: None for k in records[0]["skills"]}}
    ordinary["skills"]["ACTIVE"] = records[0]["skills"]["ACTIVE"]
    steps["cards"]["ordinary"] = {"ACTIVE": dict.fromkeys(("1", "2"), ordinary["skills"]["ACTIVE"])}
    draft = ladder.with_name("draft.json")
    draft.write_bytes(card_append.encode({"schema_version": "2", "cards": [*records, ordinary]}))
    import_to_cards.append_skill_ladder(ladder, steps, [*records, ordinary], cards_path=cards)
    result = card_append.apply_additions(cards, draft)
    assert result.added == sorted([c["id"] for c in records] + ["ordinary"]), result.rejections
    return cards, ladder


def test_refresh_routes_cards_and_rungs_and_preserves_old_loader(imported, tmp_path):
    cards, ladder = imported
    assert [c["id"] for c in json.loads(cards.read_bytes())["cards"]] == ["ordinary"]
    assert list(json.loads(ladder.read_bytes())["cards"]) == ["ordinary"]
    ids = {c.id for c in load_cards(FIXTURE / "cards.json")}
    assert {c["id"] for c in json.loads(extension(cards).read_bytes())["cards"]} == ids
    assert set(json.loads(extension(ladder).read_bytes())["cards"]) == ids
    assert {c.id for c in load_cards(cards)} == ids | {"ordinary"}
    assert set(skill_ladder_from_mapping(read_ladder_document(ladder))) == ids | {"ordinary"}
    publish.check_catalogue_floor(tmp_path, "0.3.1")


def test_refresh_writes_both_faces_for_new_extension_cards(imported, tmp_path, monkeypatch):
    import card_art_sync as art
    import gacha_export
    import octo_fetch
    from PIL import Image

    cards, _ = imported
    for key in ("ART_DIR", "FETCHED", "ASSETS", "NATIVE", "IMAGES"):
        folder = tmp_path / key
        folder.mkdir()
        monkeypatch.setattr(art, key, folder)
    monkeypatch.setattr(art, "CARDS", cards)
    for _, suffix in art.FAMILIES:
        (art.ART_DIR / f"ordinary{suffix}").write_bytes(b"existing")
    new = sorted(c["id"] for c in json.loads(extension(cards).read_bytes())["cards"])
    (art.ART_DIR / f"{new[0]}.sq.webp").touch()
    assert art.missing_ids() == new

    def fetch(names):
        for name in names:
            (art.FETCHED / f"{name}.bundle").write_bytes(b"fixture")

    landscapes = [f"img_card_full_{cid[5:]}" for cid in new]
    monkeypatch.setattr(octo_fetch, "catalog", lambda: ("fixture", dict.fromkeys(landscapes), None))
    monkeypatch.setattr(octo_fetch, "fetch", fetch)
    monkeypatch.setattr(art, "_texture", lambda name: (Image.new("RGBA", (16, 16)), None))
    assert art.sync(art.missing_ids()) == 0
    assert not art.missing_ids()
    for name in landscapes:
        with Image.open(art.IMAGES / (name + ".webp")) as im:
            assert im.format == "WEBP"
    for cid in new:
        for family, suffix in art.FAMILIES:
            with Image.open(art.ART_DIR / (cid + suffix)) as im:
                assert im.format == "WEBP"
            assert (art.NATIVE / family / "16x16" / f"{family}_{cid[5:]}.png").is_file()
    monkeypatch.setattr(gacha_export, "EXPLORER_ART", art.ART_DIR)
    view = {"banners": [{"cards": [{"card_id": cid} for cid in new]}]}
    assert set(gacha_export.collect_thumbs(view, tmp_path / "card_images")) == set(new)


def _real_stats_doc(cards):
    return {
        "schema_version": "2",
        "cards": cards,
        "provenance": {
            "card_count": len(cards),
            "mode": "B",
            "stats_basis": "real",
            "generated_at": "fixture",
            "stats_source": "stats",
            "skills_source": "skills",
            "skills_source_sha256": "fixture",
        },
    }


@pytest.fixture
def release_archive(monkeypatch):
    root = subprocess.run(
        ["git", "-C", str(paths.REPO), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if root.returncode:
        pytest.skip("0.3.1 source history unavailable in this checkout")
    checkout = Path(root.stdout.strip())
    archive = subprocess.run(
        ["git", "-C", str(checkout), "archive", "--format=zip", "0d42a8a9", "src/hbuilder"],
        capture_output=True,
    )
    if archive.returncode:
        pytest.skip("0.3.1 source history unavailable in this checkout")
    monkeypatch.setattr(paths, "REPO", checkout)
    return archive.stdout


def test_released_031_actually_loads_refresh_output(imported, tmp_path, release_archive):
    cards, ladder = imported
    cards.write_bytes(card_append.encode(_real_stats_doc([])))
    extension(cards).write_bytes(card_append.encode(_real_stats_doc([])))
    result = card_append.apply_additions(cards, ladder.with_name("draft.json"))
    assert len(result.added) == 3
    publish.check_release_readers(tmp_path, "0.3.1")
    with zipfile.ZipFile(io.BytesIO(release_archive)) as z:
        z.extractall(tmp_path / "release")
    script = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hbuilder.domain.loader import load_cards, card_provenance_of
from hbuilder.domain.collection import skill_ladder_from_mapping
assert card_provenance_of(Path(sys.argv[2])).card_count == 1
assert [c.id for c in load_cards(Path(sys.argv[2]))] == ['ordinary']
assert set(skill_ladder_from_mapping(json.loads(Path(sys.argv[3]).read_bytes()))) == {'ordinary'}
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", script, str(tmp_path / "release/src"), *map(str, imported)],
        check=True,
        cwd=tmp_path,
    )


def test_promotion_runbook_covers_legacy_sync_after_failed_version_check(imported, tmp_path, release_archive):
    cards, _ = imported
    guide = paths.REPO / "docs/dev/release.md"
    if not guide.exists():
        pytest.skip("release runbook unavailable in this checkout")
    instructions = " ".join(guide.read_text("utf8").split())
    assert "indefinitely" in instructions and "version request fails can still sync" in instructions
    cards.write_bytes(extension(cards).read_bytes())
    with pytest.raises(ValueError, match="leader_generation"):
        publish.check_release_readers(tmp_path, "0.3.1")


def test_bad_card_and_rung_are_logged_without_losing_valid_siblings(imported, tmp_path, caplog):
    cards, ladder = imported
    doc = json.loads(extension(cards).read_bytes())
    broken = doc["cards"][0]
    broken["skills"]["PASSIVE"]["condition"] = {"kind": "future"}
    extension(cards).write_bytes(card_append.encode(doc))
    owned = tmp_path / "owned.json"
    owned.write_text(json.dumps({"schema_version": "2", "owned": ["ordinary", broken["id"]]}))
    all_cards, owned_cards, _, _ = load_inputs(cards, owned)
    assert len(all_cards) == 2 and [c.id for c in owned_cards] == ["ordinary"]
    levels = read_ladder_document(ladder)
    slot = copy.deepcopy(levels["cards"]["ordinary"]["ACTIVE"]["2"])
    slot["condition"] = {"kind": "type", "target": "Pure", "count": 1, "future": True}
    levels["cards"]["ordinary"]["ACTIVE"]["1"] = slot
    skipped = Skipped()
    parsed = skill_ladder_from_mapping(levels, skipped=skipped)
    assert set(parsed["ordinary"]["ACTIVE"]) == {2}
    assert skipped.blocks_level("ordinary", "ACTIVE", 1)
    assert broken["id"] in caplog.text and "future" in caplog.text


def test_stale_extension_loses_to_promoted_base(imported, caplog):
    cards, ladder = imported
    card = json.loads(cards.read_bytes())["cards"][0]
    extra = json.loads(extension(cards).read_bytes())
    extra["cards"].append({**card, "member": "stale"})
    extension(cards).write_bytes(card_append.encode(extra))
    base_levels = json.loads(ladder.read_bytes())["cards"]
    extra_levels = json.loads(extension(ladder).read_bytes())
    extra_levels["cards"]["ordinary"] = {}
    extension(ladder).write_bytes(card_append.encode(extra_levels))
    assert {c.id: c.member for c in load_cards(cards)}["ordinary"] == card["member"]
    assert card_records_by_id(cards)["ordinary"]["member"] == card["member"]
    assert read_ladder_document(ladder)["cards"]["ordinary"] == base_levels["ordinary"]
    assert "ordinary" in caplog.text and "duplicate" in caplog.text


def test_metadata_reads_the_base_while_the_extension_is_incomplete(imported, caplog):
    cards, _ = imported
    extension(cards).write_bytes(b"{")
    assert set(card_records_by_id(cards)) == {"ordinary"}
    assert "cards_next.json" in caplog.text


def test_extension_names_in_launcher_and_exported_teams(imported, monkeypatch):
    import hbteam
    import launcher
    import precompute_optimisations

    cards, _ = imported
    monkeypatch.setattr(paths, "DATA", cards.parent)
    monkeypatch.setattr(paths, "REPO", cards.parent.parent)
    monkeypatch.setattr(precompute_optimisations, "_CARD_NAMES", None)
    records = json.loads(extension(cards).read_bytes())["cards"]
    expected = {c["id"]: c["member"] for c in records}
    assert {h["card"]: h["name"] for h in launcher.holomems()} == expected
    assert {r["id"]: r["holomem"] for r in hbteam.team_of({"cards": list(expected)}, {})} == expected
    assert {cid: precompute_optimisations._card_names()[cid]["member"] for cid in expected} == expected


def test_planner_drops_invalid_owned_card(imported, tmp_path, caplog, monkeypatch):
    from types import SimpleNamespace

    import tree_optimise as planner

    cards, _ = imported
    doc = json.loads(extension(cards).read_bytes())
    bad = doc["cards"][0]
    bad["skills"]["PASSIVE"]["condition"] = {"kind": "future"}
    extension(cards).write_bytes(card_append.encode(doc))
    (tmp_path / default_paths().owned).write_text(
        json.dumps({"schema_version": "2", "owned": ["ordinary", bad["id"]]})
    )
    monkeypatch.setattr(planner, "REPO", tmp_path)
    monkeypatch.setattr(planner, "_load", lambda _: {"members": []})
    monkeypatch.setattr(
        planner,
        "apply_collection",
        lambda cards, *args, **kw: (cards, SimpleNamespace(path=None, bonuses=None)),
    )
    assert [c.id for c in planner.Oracle(pool_size=5).pool] == ["ordinary"]
    assert bad["id"] in caplog.text


@pytest.mark.parametrize("missing", ["catalogue", "ladder", "rung"])
def test_partial_download_keeps_only_usable_owned_cards(imported, tmp_path, missing, caplog):
    cards, ladder = imported
    cid = json.loads(extension(cards).read_bytes())["cards"][0]["id"]
    if missing == "rung":
        rows = json.loads(extension(ladder).read_bytes())
        del rows["cards"][cid]["PASSIVE"]["1"]
        extension(ladder).write_bytes(card_append.encode(rows))
    else:
        extension(cards if missing == "catalogue" else ladder).unlink()
    owned = tmp_path / default_paths().owned
    owned.write_text(json.dumps({"schema_version": "2", "owned": [cid, "ordinary"]}))
    pool, mine, _, _ = load_inputs(cards, owned)
    assert cid not in {c.id for c in pool}
    assert [c.id for c in mine] == ["ordinary"]
    assert cid in caplog.text


def test_noncanonical_rung_blocks_its_numeric_level(imported):
    _, ladder = imported
    levels = read_ladder_document(ladder)
    slots = levels["cards"]["ordinary"]["ACTIVE"]
    slots["01"] = slots["2"]
    skipped = Skipped()
    skill_ladder_from_mapping(levels, skipped=skipped)
    assert skipped.blocks_level("ordinary", "ACTIVE", 1)


def test_ungated_operator_is_unscorable(imported):
    cards, _ = imported
    doc = json.loads(cards.read_bytes())
    doc["cards"][0]["skills"]["ACTIVE"]["condition"] = {"kind": "ungated", "operator": "lte"}
    cards.write_bytes(card_append.encode(doc))
    assert "ordinary" not in {c.id for c in load_cards(cards)}


@pytest.mark.parametrize("file,label", [(0, "cards_next"), (1, "skill_ladder_next")])
def test_extension_invalidates_secondary_caches(imported, tmp_path, monkeypatch, file, label):
    import board_plan_solver
    import certificate
    import master_cache

    monkeypatch.setattr(paths, "REPO", tmp_path)
    monkeypatch.setattr(master_cache, "_game_cache_path", lambda name: None)
    digests = dict.fromkeys(certificate.REFERENCE_KEY_LINES, "base")

    def keys(per):
        return (
            certificate.reference_key(per),
            certificate.enumeration_key(per, "chart"),
            board_plan_solver._account_stamp(),
        )

    previous = keys({**digests, label: "ext"})
    extension(imported[file]).unlink()
    assert [a != b for a, b in zip(previous, keys(digests))] == [True, True, True]


@pytest.mark.parametrize("dry", [True, False])
def test_publish_refuses_floor_violation_before_upload(imported, tmp_path, monkeypatch, capsys, dry):
    cards, _ = imported
    cards.write_bytes(extension(cards).read_bytes())
    extension(cards).write_bytes(card_append.encode({"schema_version": "2", "cards": []}))
    monkeypatch.setattr(publish, "REPO", tmp_path)
    monkeypatch.setattr(publish, "ssh_target", lambda: "fixture")
    monkeypatch.setattr(publish, "ssh", lambda *_: b"fixture")
    monkeypatch.setattr(publish.release_channel, "read", lambda _: {"min_version": "0.3.1"})
    assert publish.main(["--dry-run"] if dry else []) == 1
    message = capsys.readouterr().err
    assert "cards.json" in message and "leader_generation" in message and "0.3.1" in message


def test_ladder_alone_can_exceed_the_publish_floor(imported, tmp_path):
    _, ladder = imported
    ladder.write_bytes(extension(ladder).read_bytes())
    extension(ladder).write_bytes(card_append.encode({"schema_version": 1, "cards": {}}))
    with pytest.raises(ValueError, match=r"skill_ladder.json.*leader_generation.*0.3.1"):
        publish.check_catalogue_floor(tmp_path, "0.3.1")


def test_a_second_refresh_keeps_both_catalogues_and_ladders_byte_identical(imported):
    cards, ladder = imported
    files = (cards, extension(cards), ladder, extension(ladder))
    before = [p.read_bytes() for p in files]
    draft = ladder.with_name("draft.json")
    records = json.loads(draft.read_bytes())["cards"]
    import_to_cards.append_skill_ladder(ladder, read_ladder_document(ladder), records, cards_path=cards)
    assert not card_append.apply_additions(cards, draft).wrote
    assert [p.read_bytes() for p in files] == before


@pytest.mark.parametrize("file", [0, 1])
def test_guard_requires_empty_extensions_after_promotion(imported, tmp_path, file):
    cards, ladder = imported
    for p in (cards, ladder):
        doc = json.loads(extension(p).read_bytes())
        doc["cards"].clear()
        extension(p).write_bytes(card_append.encode(doc))
    extension(imported[file]).unlink()
    with pytest.raises(ValueError, match=extension(imported[file]).name):
        publish.check_catalogue_floor(tmp_path, "0.3.2")


def test_standalone_add_waits_for_all_levels_and_routes_with_the_ladder(imported):
    cards, ladder = imported
    draft = ladder.with_name("standalone.json")
    record = {**json.loads(cards.read_bytes())["cards"][0], "id": "future-at-level-one"}
    draft.write_bytes(card_append.encode({"schema_version": "2", "cards": [record]}))
    held = card_append.apply_additions(cards, draft)
    assert held.added == [] and [r.card_id for r in held.rejections] == [record["id"]]
    slot = copy.deepcopy(record["skills"]["ACTIVE"])
    slot["condition"] = {"kind": "leader_generation", "target": "holoX"}
    import_to_cards.append_skill_ladder(
        ladder,
        {
            "schema_version": 1,
            "cards": {record["id"]: {"ACTIVE": {"1": slot, "2": record["skills"]["ACTIVE"]}}},
        },
        [record],
        cards_path=cards,
    )
    assert card_append.apply_additions(cards, draft).added == [record["id"]]
    assert record["id"] in json.loads(extension(ladder).read_bytes())["cards"]
    assert record in json.loads(extension(cards).read_bytes())["cards"]


def test_publish_rejects_split_card_and_levels(imported, tmp_path):
    cards, ladder = imported
    doc = json.loads(ladder.read_bytes())
    extension_doc = json.loads(extension(ladder).read_bytes())
    extension_doc["cards"]["ordinary"] = doc["cards"].pop("ordinary")
    for p, d in [(ladder, doc), (extension(ladder), extension_doc)]:
        p.write_bytes(card_append.encode(d))
    with pytest.raises(ValueError, match="ordinary"):
        publish.check_catalogue_floor(tmp_path, "0.3.1")


def test_publication_checks_real_stat_provenance(imported, tmp_path):
    cards, _ = imported
    for path in (cards, extension(cards)):
        doc = _real_stats_doc(json.loads(path.read_bytes())["cards"])
        doc["provenance"]["card_count"] = 0
        path.write_bytes(card_append.encode(doc))
    with pytest.raises(SchemaError, match="card_count"):
        publish.check_catalogue_floor(tmp_path, "0.3.1")


def test_manifest_cannot_omit_a_sync_extension(imported, tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "REPO", tmp_path)
    monkeypatch.setattr(publish, "ssh_target", lambda: "fixture")
    monkeypatch.setattr(publish, "ssh", lambda *_: b"fixture")
    monkeypatch.setattr(publish.release_channel, "read", lambda _: {"min_version": "0.3.1"})
    monkeypatch.setattr(publish, "write_client_version", lambda: None)
    monkeypatch.setattr(publish, "HASH_CACHE", tmp_path / "cache")
    monkeypatch.setattr(publish, "remote_objects", lambda _: set())
    build = publish.build_manifest

    def incomplete(*args):
        manifest = build(*args)
        del manifest["files"]["data/cards_next.json"]
        return manifest

    monkeypatch.setattr(publish, "build_manifest", incomplete)
    assert publish.main(["--dry-run"]) == 1


def test_a_publish_goes_through_with_the_account_in_the_local_files(imported, tmp_path, monkeypatch):
    """Publishing at the start of an event needs no refresh first, and rewrites nothing here."""
    _, ladder = imported
    tree, cards = ladder.with_name("skilltree.json"), ladder.with_name("cards_enriched.json")
    tree.write_text('{"nodes": {}, "unlocked": {"chr-1": ["S-001"]}, "placed": {}}')
    cards.write_text('[{"id": "a", "stats": {"total": 1}}]')
    before = tree.read_bytes(), cards.read_bytes()
    monkeypatch.setattr(publish, "REPO", tmp_path)
    monkeypatch.setattr(publish, "ssh_target", lambda: "fixture")
    monkeypatch.setattr(publish, "ssh", lambda *_: b"fixture")
    monkeypatch.setattr(publish.release_channel, "read", lambda _: {"min_version": "0.3.1"})
    monkeypatch.setattr(publish, "check_release_readers", lambda *_: None)
    monkeypatch.setattr(publish, "write_client_version", lambda: None)
    monkeypatch.setattr(publish, "HASH_CACHE", tmp_path / "cache")
    monkeypatch.setattr(publish, "remote_objects", lambda _: set())
    assert publish.main(["--dry-run"]) == 0
    assert (tree.read_bytes(), cards.read_bytes()) == before
    tree.write_text("{")
    assert publish.main(["--dry-run"]) == 1


def test_invalid_synced_chart_fails_the_publish_guard(imported, tmp_path):
    _, ladder = imported
    ladder.with_name("charts.json").write_text('{"charts":[]}')
    with pytest.raises(ValueError, match="charts"):
        publish.check_catalogue_floor(tmp_path, "0.3.1")


def test_missing_rows_between_catalogue_and_account_load_do_not_pay_maxed_skills(
    imported, tmp_path, monkeypatch
):
    cards, ladder = imported
    loaded = load_cards(cards)
    monkeypatch.setattr(paths, "REPO", tmp_path)
    extension(ladder).unlink()
    document = {
        "schema_version": "collection-1",
        "card_default": "unknown",
        "cards": {c.id: {"bloom": 0, "level": 1, "limit_break": 0} for c in loaded},
    }
    restated, _ = apply_collection(loaded, str(tmp_path / "collection.json"), document=document)
    assert [c.id for c in restated] == ["ordinary"]


@pytest.mark.parametrize("missing", ["ordinary", "typo"])
def test_missing_owned_id_in_complete_sync_is_an_error(imported, tmp_path, monkeypatch, missing):
    cards, ladder = imported
    if missing == "ordinary":
        doc = json.loads(cards.read_bytes())
        doc["cards"].clear()
        cards.write_bytes(card_append.encode(doc))
    owned = tmp_path / default_paths().owned
    owned.write_text(json.dumps({"schema_version": "2", "owned": [missing]}))
    with pytest.raises(_LoadFailure) as error:
        load_inputs(cards, owned)
    assert isinstance(error.value.__cause__, SchemaError)
    assert error.value.__cause__.card_id == missing
    diagnostic = _diagnostics(cards, ladder, monkeypatch)
    assert "Catalogue error:" in diagnostic and missing in diagnostic
    if missing == "ordinary":
        with pytest.raises(ValueError, match=missing):
            publish.check_catalogue_floor(tmp_path, "0.3.1")


def _diagnostics(cards, ladder, monkeypatch):
    import launcher

    monkeypatch.setattr(paths, "DATA", cards.parent)
    monkeypatch.setattr(paths, "DUMPS", ladder.parent)
    monkeypatch.setattr(launcher, "hardware", lambda: dict(cores=2, threads=2, ram_gb=8, gpu=""))
    return launcher.diagnostics({}, engine="offline", log=cards.with_suffix(".log"))


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("damaged", [False, True])
def test_incomplete_sync_counts_missing_owned_ids(imported, tmp_path, monkeypatch, index, damaged):
    cards, ladder = imported
    extra = extension(imported[index])
    if damaged:
        extra.write_bytes(b"{")
    else:
        extra.unlink()
    owned = tmp_path / default_paths().owned
    owned.write_text(json.dumps({"schema_version": "2", "owned": ["ordinary", "not-downloaded"]}))
    _, mine, _, _ = load_inputs(cards, owned)
    assert [c.id for c in mine] == ["ordinary"]
    # A missing ladder also blocks the two known extension cards.
    expected = 1 if index == 0 else 3
    assert f"Catalogue skipped: {expected} cards" in _diagnostics(cards, ladder, monkeypatch)


def test_half_downloaded_promotion_never_pays_lamys_maxed_passive(imported, tmp_path, monkeypatch):
    from promote_catalogue import stage

    cards, ladder = imported
    promoted = tmp_path / "promotion"
    stage(cards, ladder, promoted, "0.3.2")
    for path in (cards, extension(cards), extension(ladder)):
        path.write_bytes((promoted / path.name).read_bytes())
    cid = "card-00030-5-uniq-0125-00"
    ladder.with_name("card_level_curve.json").write_text(
        json.dumps(
            {
                "cards": {
                    cid: {"level_group": "test", "potential_group": "test", "ratio_permil": [1000] * 3}
                },
                "level_mult": {"test": {"1": 1000}},
                "bloom_permil_by_group": {"test": [0] * 6},
            }
        )
    )
    owned = tmp_path / default_paths().owned
    owned.write_text(json.dumps({"schema_version": "2", "owned": ["ordinary", cid]}))
    monkeypatch.setattr(paths, "REPO", tmp_path)
    document = {"schema_version": "collection-1", "cards": {cid: {"bloom": 3, "level": 1, "limit_break": 0}}}

    def passive_at_bloom_three():
        _, mine, _, _ = load_inputs(cards, owned)
        restated, _ = apply_collection(mine, str(tmp_path / "collection.json"), document=document)
        return {c.id: c.skill("PASSIVE").magnitude for c in restated if c.id == cid}

    assert passive_at_bloom_three() == {}
    assert "Catalogue skipped: 2 cards" in _diagnostics(cards, ladder, monkeypatch)
    ladder.write_bytes((promoted / ladder.name).read_bytes())
    assert passive_at_bloom_three() == {cid: 26.0}
