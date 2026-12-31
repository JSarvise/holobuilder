"""A test that runs on the server's compiled kernels leaves the process as it found it."""

from __future__ import annotations

import os
import re
from pathlib import Path

from support import kernels

REPO = Path(__file__).resolve().parents[2]


def _hooks() -> list:
    return [getattr(module, name) for module, names in kernels.HOOKS for name in names]


def test_the_servers_kernels_are_on_inside_and_everything_is_put_back(monkeypatch):
    from hbweb import router  # noqa: F401 - loading the server sets a variable of its own, once

    monkeypatch.setenv("HB_LENS_LEAVES", "0")  # a value of the test's own, kept by the server too
    monkeypatch.delenv("HB_NATIVE_LENS", raising=False)
    hooks, env = _hooks(), dict(os.environ)
    with kernels.as_the_server():
        assert os.environ["HB_NATIVE_LENS"] == "1" and os.environ["HB_LENS_LEAVES"] == "0"
        os.environ["HB_LENS_LEAVES"] = "1"
        os.environ.pop("PATH")
    assert _hooks() == hooks and dict(os.environ) == env


def test_no_test_turns_the_servers_kernels_on_by_hand():
    """What `_enable_kernels()` sets lasts for the process: `support.kernels.as_the_server` puts it back."""
    call = re.compile(r"router\._enable_kernels\(\)")
    tests = [p for d in ("tests", "tools") for g in ("test_*.py", "conftest.py") for p in (REPO / d).rglob(g)]
    assert [
        p.name for p in tests if p != Path(__file__).resolve() and call.search(p.read_text("utf-8"))
    ] == []
