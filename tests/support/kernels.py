"""The compiled kernels in a test: on as the server runs them, and everything put back after.

`hbweb.router._enable_kernels` and each kernel's `enable()` set module globals and environment
variables of the whole process. A test that leaves one behind changes the path the next file's tests
take, whichever file that is: the battery shares the files out among its processes.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

from hbuilder.domain import board_optimizer, board_plan, common_deal, song, song_distribution

HOOKS = (
    (song, ("NOTE_WALK_KERNEL", "CHART_KERNEL", "COOLDOWN_SCREEN_KERNEL")),
    (board_plan, ("CONNECT_KERNEL", "BOARD_KERNEL", "JOINT_KERNEL", "JOINT_MATCHING")),
    (board_optimizer, ("NODES_KERNEL", "PATHS_KERNEL")),
    (common_deal, ("DEAL_KERNEL",)),
    (song_distribution, ("MERGE_KERNEL",)),
)


@contextlib.contextmanager
def put_back() -> Iterator[None]:
    """Every kernel hook and the whole environment are, at the end, as they were at the start."""
    held = [(module, name, getattr(module, name)) for module, names in HOOKS for name in names]
    env = dict(os.environ)
    try:
        yield
    finally:
        for module, name, value in held:
            setattr(module, name, value)
        for name in set(os.environ) - set(env):
            del os.environ[name]
        os.environ.update(env)


@contextlib.contextmanager
def as_the_server() -> Iterator[None]:
    """The compiled kernels on as the server has them, for this block only."""
    from hbweb import router  # noqa: PLC0415 - only the web tests have it on their path

    with put_back():
        router._enable_kernels()
        yield
