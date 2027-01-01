"""Every test here that runs the installer has a lock of its own, not the one a real installer takes, and leaves
this PC's File Explorer alone."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def installer_lock(monkeypatch):
    import installer

    monkeypatch.setattr(installer, "LOCK", f"holobuilder-tests-{os.getpid()}")
    monkeypatch.setattr(installer, "leave_folders", lambda d: None)


@pytest.fixture
def clock_of(monkeypatch):
    """`clock_of(module, sleep=...)`: the `time` that `module` sees, with those functions replaced. The rest of
    the process keeps the real one: a thread of another test that sleeps would move the replaced clock."""

    def replace(module, **functions):
        monkeypatch.setattr(module, "time", SimpleNamespace(**{**vars(time), **functions}))

    return replace
