"""Every test here that runs the installer has a lock of its own, not the one a real installer takes, and leaves
this PC's File Explorer alone."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def installer_lock(monkeypatch):
    import installer

    monkeypatch.setattr(installer, "LOCK", f"holobuilder-tests-{os.getpid()}")
    monkeypatch.setattr(installer, "leave_folders", lambda d: None)
