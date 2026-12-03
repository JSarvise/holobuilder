import random

import pytest
from test_joint_kernel import maxed as maxed

from hbuilder.domain import board_image

connect = pytest.importorskip("connect")


@pytest.fixture
def image(tmp_path, monkeypatch):
    board_image.create(str(tmp_path))
    monkeypatch.setenv("HB_BOARD_IMAGE", "check")
    mapped = board_image.Image(str(tmp_path))
    monkeypatch.setattr(board_image, "active", mapped)
    monkeypatch.setattr(connect, "_packs", {})
    yield mapped
    connect._packs.clear()
    mapped.close()


def test_readonly_arrays_give_the_same_connect_assignments(image):
    from test_connect import _both, _team

    rng = random.Random(138)
    seen = dict(calls=0, declined=0, placed=0)
    for _ in range(32):
        inputs, members, scalars = _team(rng)
        ref, result = _both(inputs, members, scalars, seen)
        assert ref == result
    assert seen["placed"] and seen["declined"] == 0
    assert image.counts["", "binding", "published"] > 0


def test_readonly_arrays_give_the_same_joint_deals(image, maxed, monkeypatch):
    import test_joint_kernel

    test_joint_kernel.test_the_compiled_joint_deal_is_the_python_one_bit_for_bit(maxed, monkeypatch)
    assert image.counts["", "binding", "published"] > 0
