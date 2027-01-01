"""The modules of `tools/refresh`, imported by name as the code under test imports them.

There is one copy of each in the process. A second one in `sys.modules` would leave a test that holds the
first replacing functions nobody calls."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

REFRESH = Path(__file__).resolve().parents[2] / "tools" / "refresh"


def load(name: str) -> ModuleType:
    if str(REFRESH) not in sys.path:
        sys.path.insert(0, str(REFRESH))
    return importlib.import_module(name)
