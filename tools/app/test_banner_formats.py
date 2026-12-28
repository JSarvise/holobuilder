"""A gacha banner's picture reaches the page whether it is a PNG or a WEBP: on this PC's disk, in
the server's content, or already in the app's cache with no network. The content is a dict."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "web")]
import content_spec  # noqa: E402
import content_store as cst  # noqa: E402
from hbweb import config, gacha, static  # noqa: E402

GID = "gacha-pickup-normal-260101"
SIZE = {"png": (2048, 1024), "webp": (1280, 640)}  # a full-size PNG, and what gacha_art saves
MIME = {"png": "image/png", "webp": "image/webp"}


def picture(fmt: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", SIZE[fmt], (200, 40, 90, 255)).save(out, format=fmt.upper())
    return out.getvalue()


class Handler:
    """What `serve_gachaart` asks of a request, and the answer it gives."""

    def __init__(self, width: int = 0) -> None:
        self.width, self.answer = width, (0, b"", "")

    def query_width(self) -> int:
        return self.width

    def reply(self, status: int, body: bytes, ctype: str = "", cache: str | None = None) -> None:
        self.answer = (status, body, ctype)


def ask(name: str, width: int = 0) -> tuple[int, bytes, str]:
    h = Handler(width)
    gacha.serve_gachaart(h, f"{GID}/{name}")  # type: ignore[arg-type]
    return h.answer


@pytest.fixture
def install(tmp_path, monkeypatch):
    """An install with no banner on disk; `serve(files)` puts the server's content behind it."""
    art = tmp_path / "data" / "gacha" / "art"
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(config, "GACHA_ART_DIR", art)

    def serve(*formats: str) -> dict[str, bool]:
        online = {"yes": True}
        files = {f"data/gacha/art/{GID}/banner.{f}": picture(f) for f in formats}
        assert all(content_spec.kind_of(rel) == "lazy" for rel in files)
        objects = {f"objects/{cst._sha(b)[:2]}/{cst._sha(b)}": b for b in files.values()}

        def fetch(route: str) -> bytes:
            if not online["yes"]:
                raise OSError("no network")
            return objects[route]

        store = cst.ContentStore(tmp_path, fetch=fetch, store=tmp_path / "content")
        store._manifest = {
            "files": {
                rel: {"sha256": cst._sha(b), "size": len(b), "kind": "lazy"} for rel, b in files.items()
            }
        }
        monkeypatch.setattr(static, "CONTENT", store)
        return online

    return art, serve


def check(fmt: str) -> None:
    status, body, ctype = ask("banner")
    assert (status, body, ctype) == (200, picture(fmt), MIME[fmt])
    for width in (320, 640, 960, 1280):  # the widths the page asks for
        status, body, _ = ask("banner", width)
        with Image.open(io.BytesIO(body)) as im:
            assert status == 200 and im.size == (width, width // 2)


@pytest.mark.parametrize("fmt", ["png", "webp"])
def test_the_servers_banner_is_shown_then_kept_for_when_there_is_no_network(install, fmt):
    _, serve = install
    online = serve(fmt)
    check(fmt)
    online["yes"] = False
    check(fmt)


@pytest.mark.parametrize("fmt", ["png", "webp"])
def test_a_banner_on_disk_is_shown_whatever_format_the_server_holds(install, fmt):
    art, serve = install
    serve("webp" if fmt == "png" else "png")["yes"] = False
    (art / GID).mkdir(parents=True)
    (art / GID / f"banner.{fmt}").write_bytes(picture(fmt))
    check(fmt)


def test_no_banner_anywhere_is_a_404(install):
    _, serve = install
    serve()
    assert ask("banner")[0] == 404
