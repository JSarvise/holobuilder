"""`GET /cardart/outfit/<card id>`: the square icon of the card's outfit (`outfit_icons.py`).

Found by the card id without its rarity, from the local directory or, on an installed app, from
the content server through the app's store (`hbweb.static.CONTENT.lazy`). A miss is a 404 and
the page shows the card's portrait instead. The icons here are made by the test."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from hbweb import config, static
from PIL import Image

OWNED = "card-00031-5-uniq-0105-00"  # its outfit: 00031-uniq-0105-00
REMOTE = "card-00031-4-cmmn-0000-00"  # an icon only the content server has
ABSENT = "card-00031-3-nrml-0025-00"


def _webp(size: int = 512) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (size, size), (200, 120, 160, 255)).save(out, "WEBP")
    return out.getvalue()


class _Store:
    """The app's content store, for paths under the checkout that are not on disk."""

    def __init__(self, objects: dict[str, Path | bytes]):
        self.objects, self.asked = objects, []

    def lazy(self, rel: str):
        self.asked.append(rel)
        return self.objects.get(rel)

    def entry(self, rel: str):
        return {} if rel in self.objects else None


@pytest.fixture()
def web(tmp_path, monkeypatch, serve_web):
    local = tmp_path / "local"
    local.mkdir()
    body = _webp()
    (local / "img_cos_2d_thumb_00031-uniq-0105-00.webp").write_bytes(body)
    monkeypatch.setattr(config, "OUTFIT_ICONS_DIR", local)
    with serve_web() as base:
        yield base, body


def _get(url: str) -> tuple[int, bytes, str]:
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            return response.status, response.read(), response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as error:
        return error.code, b"", ""


def test_an_outfit_icon_is_found_by_the_card_id_without_its_rarity(web):
    base, body = web
    assert _get(f"{base}/cardart/outfit/{OWNED}") == (200, body, "image/webp")
    status, small, _ = _get(f"{base}/cardart/outfit/{OWNED}?w=64")
    assert status == 200 and Image.open(io.BytesIO(small)).size == (64, 64)
    # no icon for that outfit: a 404, and the page shows the card's portrait instead
    assert _get(f"{base}/cardart/outfit/{ABSENT}")[0] == 404
    # only a card id's own shape reaches the directory
    for bad in ("card-00031-uniq-0105-00", "..%2F..%2Fsecret", f"{OWNED}.webp", "card-00031-5-uniq-0105-00x"):
        assert _get(f"{base}/cardart/outfit/{bad}")[0] == 400, bad


def test_an_installed_app_gets_the_icon_from_the_content_server(tmp_path, monkeypatch, serve_web):
    """The app has no extracted icons: the route asks the store for the published path."""
    icons = config.REPO_ROOT / "dumps-absent-for-this-test" / "outfit_icons"
    assert not icons.exists()
    cached = tmp_path / "object"
    cached.write_bytes(_webp())
    rel = lambda cid: f"dumps-absent-for-this-test/outfit_icons/img_cos_2d_thumb_{cid}.webp"  # noqa: E731
    store = _Store({rel("00031-uniq-0105-00"): cached, rel("00031-cmmn-0000-00"): b"raw-bytes"})
    monkeypatch.setattr(config, "OUTFIT_ICONS_DIR", icons)
    monkeypatch.setattr(static, "CONTENT", store)
    with serve_web() as base:
        status, small, _ = _get(f"{base}/cardart/outfit/{OWNED}?w=64")
        assert status == 200 and Image.open(io.BytesIO(small)).size == (64, 64)  # the cached object, scaled
        assert _get(f"{base}/cardart/outfit/{REMOTE}?w=64")[:2] == (200, b"raw-bytes")  # cache off: as served
        assert _get(f"{base}/cardart/outfit/{ABSENT}")[0] == 404  # not published either
    assert rel("00031-nrml-0025-00") in store.asked
