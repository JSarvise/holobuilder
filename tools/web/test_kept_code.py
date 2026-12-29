"""The code results are kept under moves with everything that makes a result besides its key, and
with nothing else; and the server's store is in the checkout's own data, under a cap."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kept  # noqa: E402
import kept_code  # noqa: E402

from hbuilder import paths  # noqa: E402

ENV = {"HBUILDER_WORKERS": "16"}


@pytest.fixture
def repo(tmp_path):
    """A checkout with a source of each kind and a compiled library."""
    files = {
        "src/hbuilder/VERSION": "0.3.12\n",
        "src/hbuilder/solver/refine.py": "A = 1\n",
        "tools/web/materials_plan.py": "B = 2\n",
        "tools/refresh/board_plan_solver.py": "C = 3\n",
        "tools/upgrades/engine.py": "D = 4\n",
        "tools/web/kernel/planfast.c": "int f(void) { return 1; }\n",
        "tools/web/kernel/score_trial.h": "#define N 4\n",
        "tools/web/kernel/planfast.dll": "the library",
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return tmp_path


def code(repo, environ=ENV) -> str:
    return kept_code.code_id(repo, environ)


@pytest.mark.parametrize(
    "rel",
    [
        "src/hbuilder/VERSION",
        "src/hbuilder/solver/refine.py",
        "tools/web/materials_plan.py",
        "tools/refresh/board_plan_solver.py",
        "tools/upgrades/engine.py",
        "tools/web/kernel/planfast.c",
        "tools/web/kernel/score_trial.h",
        "tools/web/kernel/planfast.dll",
    ],
)
def test_the_code_moves_with_each_file_a_result_is_made_by(repo, rel):
    before = code(repo)
    (repo / rel).write_bytes((repo / rel).read_bytes() + b"x")
    assert code(repo) != before


@pytest.mark.parametrize(
    "rel",
    ["src/hbuilder/solver/new.py", "tools/web/kernel/prebuilt/planfast.dll", "tools/web/kernel/libnew.so"],
)
def test_the_code_moves_with_a_source_or_a_library_more(repo, rel):
    before = code(repo)
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_bytes(b"new")
    assert code(repo) != before


def test_the_code_moves_when_a_source_is_gone_or_named_otherwise(repo):
    before = code(repo)
    (repo / "tools/web/materials_plan.py").rename(repo / "tools/web/materials.py")
    renamed = code(repo)
    (repo / "tools/web/materials.py").unlink()
    assert len({before, renamed, code(repo)}) == 3


@pytest.mark.parametrize(
    "rel",
    [
        "tools/web/test_materials_plan.py",
        "tools/web/__pycache__/materials_plan.cpython-313.pyc",
        "src/hbuilder/tests/helper.py",
        "tools/web/static/optimizer.html",
        "tools/web/README.md",
        "tools/recon/proxy/dumps/kept/aa/plan.kept",
        "docs/notes.py",
    ],
)
def test_the_code_stays_with_what_makes_no_result(repo, rel):
    before = code(repo)
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_bytes(b"anything")
    assert code(repo) == before


def test_the_code_is_the_same_for_either_line_ending(repo):
    before = code(repo)
    path = repo / "tools/web/materials_plan.py"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert code(repo) == before


@pytest.mark.parametrize(
    "change",
    [
        {"HBUILDER_WORKERS": "1"},
        {"HBUILDER_NO_KERNEL": "1"},
        {"HB_FAST_DEPTH": "3"},
        {"HB_NATIVE_LENS": "0"},
        {"HB_A_SWITCH_OF_TOMORROW": "1"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_the_code_moves_with_a_switch_of_the_environment(repo, change):
    assert code(repo, {**ENV, **change}) != code(repo)


@pytest.mark.parametrize(
    "name",
    [
        "HB_KEPT",
        "HB_KEPT_CHECK",
        "HB_SESSION_TOKEN",
        "HB_API_TOKEN",
        "HB_SETUP_TOKEN",
        "HB_CREDENTIAL_FILE",
        "HB_GAME_KEYS",
        "HB_ACCOUNT_HOST",
        "HB_SERVER_URL",
        "HB_APP_MODE",
        "HB_SOME_NEW_SECRET",
        "HBUILDER_QUIET",
        "PATH",
        "USERNAME",
    ],
)
def test_the_code_reads_no_secret_nor_where_things_are(repo, name):
    assert code(repo, {**ENV, name: "one"}) == code(repo, {**ENV, name: "another"}) == code(repo)
    assert name not in dict(kept_code.switches({**ENV, name: "one"}))


def test_the_code_moves_with_the_interpreter_and_the_numeric_packages(repo, monkeypatch):
    before = code(repo)
    monkeypatch.setattr(kept_code, "_version_of", lambda package: "9.9.9" if package == "numpy" else "1.0")
    packages = code(repo)
    monkeypatch.setattr(kept_code.sys, "version_info", (3, 99, 0, "final", 0))
    assert len({before, packages, code(repo)}) == 3


def test_this_checkouts_code_is_one_digest_any_process_gets():
    first = kept_code.code_id()
    assert len(first) == 64 and kept_code.code_id() == first
    rels = [rel for rel, _path in kept_code._sources(paths.REPO)]
    for needed in (
        "src/hbuilder/content_stamp.py",
        "tools/web/kept.py",
        "tools/web/materials_plan.py",
        "tools/refresh/board_plan_solver.py",
        "tools/refresh/tree_optimise.py",
        "tools/web/kernel/planfast.c",
        "tools/web/kernel/teamscreen.c",
    ):
        assert needed in rels
    assert not [rel for rel in rels if "/test_" in rel or "__pycache__" in rel]


# ------------------------------------------------------------------------- the server's store
@pytest.fixture
def server(tmp_path, monkeypatch):
    for name in (kept.ENV_FOLDER, kept.ENV_CODE, kept.ENV_CHECK):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, "DUMPS", tmp_path / "dumps")
    monkeypatch.setattr(kept_code, "code_id", lambda: "code-of-this-checkout")
    trims: list = []
    done = threading.Event()

    def trim(root, limit, keep=None):
        trims.append((root, limit, keep))
        done.set()
        return {}

    monkeypatch.setattr(kept, "trim", trim)
    monkeypatch.setattr(kept_code, "_STOP", threading.Event())
    kept_code._STOP.set()  # one pass of the cap's thread, then it ends
    yield trims, done
    kept.start(None, "")


def test_the_store_is_in_the_checkouts_own_data_under_its_code_and_cap(server, tmp_path):
    trims, done = server
    store = kept_code.start()
    assert store is kept.active() and store.code == "code-of-this-checkout"
    assert Path(store.root) == tmp_path / "dumps" / "kept" and Path(store.root).is_dir()
    assert done.wait(5) and trims == [(store.root, kept_code.LIMIT_BYTES, store.folder)]
    # the processes this one starts get the same store
    assert os.environ[kept.ENV_FOLDER] == store.root and os.environ[kept.ENV_CODE] == store.code
    assert not list(Path(store.root).iterdir())  # naming it leaves nothing behind


def test_off_keeps_nothing(server, monkeypatch, tmp_path):
    monkeypatch.setenv(kept.ENV_FOLDER, kept.OFF)
    assert kept_code.start() is None and kept.active() is None
    assert not (tmp_path / "dumps").exists()


def test_a_folder_named_by_the_environment_is_the_store(server, monkeypatch, tmp_path):
    monkeypatch.setenv(kept.ENV_FOLDER, str(tmp_path / "elsewhere"))
    monkeypatch.setenv(kept.ENV_CODE, "a-code-named")
    store = kept_code.start()
    assert Path(store.root) == tmp_path / "elsewhere" and store.code == "a-code-named"


def test_where_the_folder_cannot_be_written_results_are_kept_for_the_run(
    server, monkeypatch, tmp_path, capsys
):
    (tmp_path / "dumps").write_text("a file where the folder would be", encoding="utf-8")
    monkeypatch.setattr(kept, "for_this_run", lambda alive: str(tmp_path / "of-this-run"))
    store = kept_code.start()
    assert Path(store.root) == tmp_path / "of-this-run" and store.code == "code-of-this-checkout"
    assert "kept for this run only" in capsys.readouterr().err
    assert store.put("plan", "k", ("a", 1)) and store.get("plan", "k") == (True, ("a", 1))
