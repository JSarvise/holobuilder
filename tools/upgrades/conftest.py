"""The engine's modules import the web server's and the refresh's by their plain names, as the
server's process does: every test file here finds them, whichever is loaded first."""

from __future__ import annotations

import sys

from hbuilder import paths

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))
