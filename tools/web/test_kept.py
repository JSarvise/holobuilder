"""Results kept between searches (`kept`): what is read back is what was kept, type by
type, or nothing; a broken file, another code's file and a folder that cannot be written are
misses; the folder stays under its limit by letting go of the least recently used."""

from __future__ import annotations

import json
import os
import random
import threading

import kept
import pytest

PLAN = (
    ("digest-1", "digest-2"),
    (
        {"chr-00001": {"nodes": ["S-001", "R-014"], "slots": {"S-001": "card-00001-5-a-0000-00"}}},
        {"chr-00002": {"nodes": [], "level": 31, "bonus": 0.125}},
        {"chr-00001": {"nodes": ["S-001", "R-014"]}, "chr-00002": {"nodes": ["S-001"]}},
    ),
    False,
    {("chr-00001", 2): 3, 7: [1.5, None, True]},
)


def _store(tmp_path, code="code-a", **more) -> kept.Kept:
    return kept.Kept(tmp_path / "kept", code, **more)


# ------------------------------------------------------------------------- exact values
@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        0,
        -(2**70),
        0.1 + 0.2,
        5e-324,
        float("inf"),
        "texto ñ 日本",
        [],
        (),
        (1,),
        [1, (2, [3, (4,)])],
        {"a": 1, "b": {"c": (1, 2)}},
        {1: "one", (2, 3): "pair", "__t": "a key that looks like a tag"},
        {"z": 1, "a": 2},
        frozenset({"chr-00001", "chr-00002"}),
        {3, 1, 2},
        PLAN,
    ],
)
def test_a_value_comes_back_equal_and_of_the_same_types(value):
    back = kept.decode(json.loads(json.dumps(kept.encode(value))))
    assert kept.same(back, value)
    assert back == value


def test_a_nan_comes_back_a_nan():
    back = kept.decode(json.loads(json.dumps(kept.encode((float("nan"), 1.0)))))
    assert back[0] != back[0] and kept.same(back, (float("nan"), 1.0))


def test_same_tells_the_types_json_loses_apart():
    assert not kept.same(1, 1.0)
    assert not kept.same(1, True)
    assert not kept.same((1, 2), [1, 2])
    assert not kept.same({"a": 1, "b": 2}, {"b": 2, "a": 1})  # the order a mapping is read in
    assert not kept.same({"1": 0}, {1: 0})
    assert kept.same({1, 2}, {2, 1})


def test_a_mapping_keeps_the_order_of_its_keys(tmp_path):
    store = _store(tmp_path)
    value = {"z": 1, "a": {"y": 1, "b": 2}}
    assert store.put("plan", "k", value)
    assert list(store.get("plan", "k")[1]) == ["z", "a"]
    assert list(store.get("plan", "k")[1]["a"]) == ["y", "b"]


@pytest.mark.parametrize("value", [object(), b"bytes", 1 + 2j, {"a": {1.5, object()}}, range(3)])
def test_a_value_with_no_exact_form_is_not_kept(tmp_path, value):
    store = _store(tmp_path)
    assert store.put("plan", "k", value) is False
    assert store.get("plan", "k") == (False, None)


def test_a_subclass_is_not_kept_as_its_base(tmp_path):
    class Levels(dict):
        pass

    store = _store(tmp_path)
    assert store.put("plan", "k", Levels(a=1)) is False


# ------------------------------------------------------------------------- the store
def test_a_result_is_read_back_by_its_key_alone(tmp_path):
    store = _store(tmp_path)
    key = ["stamp", "card-1", ("card-2", "card-3"), "m0342", '{"objective": "max"}']
    assert store.get("plan", key) == (False, None)
    assert store.put("plan", key, PLAN)
    found, back = _store(tmp_path).get("plan", key)  # another process of the same code
    assert found and kept.same(back, PLAN)
    for other in (
        ["stamp2", *key[1:]],
        [*key[:2], ("card-3", "card-2"), *key[3:]],  # the members in another order
        [*key[:2], ["card-2", "card-3"], *key[3:]],  # a list is not the tuple
        [*key[:3], "m0342/HARD", key[4]],
        [*key[:4], '{"objective": "expected"}'],
    ):
        assert store.get("plan", other) == (False, None)
    assert store.get("score", key) == (False, None)  # another kind of result


@pytest.mark.parametrize("odd", ["\ud800", "card-\udfff-1"])
def test_text_no_file_can_hold_is_a_miss_and_is_not_kept(tmp_path, odd):
    store = _store(tmp_path)
    # a lone surrogate has no UTF-8: in a key, and in a value
    assert store.get("plan", ["stamp", odd]) == (False, None)
    assert store.put("plan", ["stamp", odd], PLAN) is False
    assert store.put("plan", ["stamp", "card-1"], {"name": odd}) is False
    assert store.get("plan", ["stamp", "card-1"]) == (False, None)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_a_value_that_would_not_read_back_as_it_is_is_not_kept(tmp_path, monkeypatch):
    store = _store(tmp_path)
    exact = kept.encode
    # a form that loses what a tuple is: what is read back is a list, not the value
    monkeypatch.setattr(kept, "encode", lambda value: list(value) if type(value) is tuple else exact(value))
    assert store.put("plan", ["stamp", "card-1"], ("card-2", "card-3")) is False
    monkeypatch.setattr(kept, "encode", exact)
    assert store.get("plan", ["stamp", "card-1"]) == (False, None)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    assert store.put("plan", ["stamp", "card-1"], ("card-2", "card-3")) is True


def test_a_none_kept_is_told_from_nothing_kept(tmp_path):
    store = _store(tmp_path)
    assert store.put("plan", "unfunded", None)
    assert store.get("plan", "unfunded") == (True, None)


def test_another_code_reads_nothing_of_this_one(tmp_path):
    assert _store(tmp_path, "code-a").put("plan", "k", PLAN)
    assert _store(tmp_path, "code-b").get("plan", "k") == (False, None)
    assert _store(tmp_path, "code-a").get("plan", "k")[0]


def _only_file(tmp_path) -> str:
    files = [
        os.path.join(folder, name)
        for folder, _dirs, names in os.walk(tmp_path / "kept")
        for name in names
        if name.endswith(kept.SUFFIX)
    ]
    assert len(files) == 1
    return files[0]


@pytest.mark.parametrize("damage", ["cut", "flip", "empty", "grown", "text", "other"])
def test_a_broken_file_is_a_miss_and_is_written_again(tmp_path, damage):
    store = _store(tmp_path)
    assert store.put("plan", "k", PLAN)
    path = _only_file(tmp_path)
    data = open(path, "rb").read()
    if damage == "other":
        # a whole, valid file of another key in this key's place
        assert store.put("plan", "another key", ["another plan"])
        files = [
            os.path.join(folder, name)
            for folder, _dirs, names in os.walk(tmp_path / "kept")
            for name in names
            if os.path.join(folder, name) != path
        ]
        data = open(files[0], "rb").read()
        broken = data
    else:
        broken = {
            "cut": data[: len(data) // 2],
            "flip": data[:50] + bytes([data[50] ^ 1]) + data[51:],
            "empty": b"",
            "grown": data + b"\0",
            "text": b"not a kept result at all",
        }[damage]
    with open(path, "wb") as fh:
        fh.write(broken)
    assert store.get("plan", "k") == (False, None)
    assert store.put("plan", "k", PLAN)
    found, back = store.get("plan", "k")
    assert found and kept.same(back, PLAN)


def test_a_folder_that_cannot_be_written_keeps_nothing_and_raises_nothing(tmp_path):
    blocked = tmp_path / "kept"
    blocked.write_text("a file where the folder would be")
    store = kept.Kept(blocked, "code-a")
    assert store.put("plan", "k", PLAN) is False
    assert store.get("plan", "k") == (False, None)
    assert kept.trim(blocked, 10)["files"] == 0


def test_writers_of_one_key_leave_one_whole_result(tmp_path):
    stores = [_store(tmp_path) for _ in range(8)]
    errors: list = []

    def write(store) -> None:
        try:
            for _ in range(40):
                store.put("plan", "k", PLAN)
                found, back = store.get("plan", "k")
                if found and not kept.same(back, PLAN):
                    errors.append(back)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(s,)) for s in stores]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert kept.same(_store(tmp_path).get("plan", "k")[1], PLAN)
    assert not [n for _f, _d, names in os.walk(tmp_path / "kept") for n in names if n.endswith(".tmp")]


# ------------------------------------------------------------------------- the limit
def test_trim_lets_go_of_the_least_recently_used_first(tmp_path):
    store = _store(tmp_path)
    rng = random.Random(7)
    paths = {}
    for k in range(20):
        blob = "".join(rng.choice("abcdefghijklmnop") for _ in range(4000))
        assert store.put("plan", k, blob)
        paths[k] = store._key("plan", k)[1]
        os.utime(paths[k], (1_000_000 + k, 1_000_000 + k))  # written one after another
    os.utime(paths[0], (2_000_000, 2_000_000))  # the oldest, read again since
    size = sum(os.path.getsize(p) for p in paths.values())
    left = kept.trim(tmp_path / "kept", size // 2, keep=store.folder)
    assert left["bytes"] <= size // 2 * 4 // 5 and left["removed"] > 0
    gone = [k for k, p in paths.items() if not os.path.exists(p)]
    assert gone == list(range(1, 1 + len(gone)))  # 1, 2, 3...: never the one read again
    assert store.get("plan", 0)[0] and store.get("plan", 19)[0]
    # under the limit nothing goes
    assert kept.trim(tmp_path / "kept", size, keep=store.folder)["removed"] == 0


def test_trim_removes_another_codes_results_and_stray_files(tmp_path):
    old, new = _store(tmp_path, "code-old"), _store(tmp_path, "code-new")
    assert old.put("plan", "k", PLAN) and new.put("plan", "k", PLAN)
    stray = os.path.join(os.path.dirname(new._key("plan", "k")[1]), "tmpabc.tmp")
    fresh = os.path.join(os.path.dirname(new._key("plan", "k")[1]), "tmpdef.tmp")
    for path in (stray, fresh):
        with open(path, "wb") as fh:
            fh.write(b"half a result")
    os.utime(stray, (1_000_000, 1_000_000))
    left = kept.trim(tmp_path / "kept", 10**9, keep=new.folder)
    assert left["removed"] == 2 and not os.path.exists(old.folder) and not os.path.exists(stray)
    assert os.path.exists(fresh)  # a writer may still be at it
    assert new.get("plan", "k")[0] and _store(tmp_path, "code-old").get("plan", "k") == (False, None)


def test_trim_touches_nothing_a_store_did_not_make(tmp_path):
    # the folder named for the store may hold anything else: a wrong path must cost nothing
    root = tmp_path / "kept"
    store = _store(tmp_path)
    assert store.put("plan", "k", PLAN)
    other = root / "documents" / "deep"
    other.mkdir(parents=True)
    looks_like_a_code = root / ("ab" * 8)
    looks_like_a_code.mkdir()
    mine = [root / "notes.txt", other / "thesis.kept.bak", other / "old.tmp", looks_like_a_code / "photo.jpg"]
    for path in mine:
        path.write_bytes(b"x" * 5000)
        os.utime(path, (1_000_000, 1_000_000))
    kept.trim(root, 1, keep=store.folder)  # a limit nothing fits in
    assert all(path.exists() for path in mine)
    assert not os.path.exists(store._key("plan", "k")[1])


def test_a_result_read_again_is_marked_as_used(tmp_path):
    store = _store(tmp_path)
    store.put("plan", "k", PLAN)
    path = store._key("plan", "k")[1]
    os.utime(path, (1_000_000, 1_000_000))
    store.get("plan", "k")
    assert os.path.getmtime(path) > 1_000_000


# ------------------------------------------------------------------------- check mode
def test_check_mode_answers_nothing_and_tells_a_result_that_differs(tmp_path, capsys):
    _store(tmp_path).put("plan", "k", PLAN)
    store = _store(tmp_path, check=True)
    assert store.get("plan", "k") == (False, None)
    assert store.put("plan", "k", PLAN) and not store.mismatches
    assert store.put("plan", "k", (*PLAN[:2], True, PLAN[3]))
    assert len(store.mismatches) == 1 and "kept result differs" in capsys.readouterr().err
    assert [n for n in os.listdir(tmp_path / "kept") if n.startswith("mismatch-")]
    # what was kept stays as it was
    assert kept.same(_store(tmp_path).get("plan", "k")[1], PLAN)


# ------------------------------------------------------------------------- this process's store
def test_the_environment_names_the_store_of_a_process(tmp_path, monkeypatch):
    for name in (kept.ENV_FOLDER, kept.ENV_CODE, kept.ENV_CHECK):
        monkeypatch.delenv(name, raising=False)
    assert kept.active() is None
    store = kept.start(tmp_path / "kept", "code-a")
    assert store is kept.active() and store.code == "code-a" and not store.check
    monkeypatch.setenv(kept.ENV_CHECK, "1")
    assert kept.active().check
    assert kept.start(None, "code-a") is None and kept.ENV_FOLDER not in os.environ


def test_a_folder_named_off_is_no_store(monkeypatch):
    monkeypatch.setenv(kept.ENV_FOLDER, kept.OFF)
    monkeypatch.setenv(kept.ENV_CODE, "code-a")
    assert kept.active() is None and not os.path.exists(kept.OFF)


def test_a_folder_for_one_run_is_new_and_the_one_a_dead_process_left_goes(tmp_path, monkeypatch):
    monkeypatch.setattr(kept.tempfile, "tempdir", str(tmp_path))
    gone, living, other = tmp_path / "hbkept-111-abc", tmp_path / "hbkept-222-abc", tmp_path / "hbplans-111-x"
    for folder in (gone, living, other):
        (folder / "inside").mkdir(parents=True)
    registered = []
    monkeypatch.setattr(kept.atexit, "register", lambda *a, **k: registered.append((a, k)))
    folder = kept.for_this_run(lambda pid: pid != 111)
    assert os.path.isdir(folder) and os.path.dirname(folder) == str(tmp_path)
    assert os.path.basename(folder).startswith(f"hbkept-{os.getpid()}-")
    assert not gone.exists() and living.is_dir() and other.is_dir()
    # it goes with the process
    ((remove, path), options) = registered[0]
    remove(path, **options)
    assert not os.path.exists(folder)
