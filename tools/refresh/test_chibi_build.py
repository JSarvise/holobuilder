"""chibi_build: the textures the web's chibis are drawn with."""

import io
from types import SimpleNamespace

import pytest

chibi_build = pytest.importorskip("chibi_build")
Image = pytest.importorskip("PIL.Image")


@pytest.mark.parametrize("size", [chibi_build.TEX_SIZE, 2 * chibi_build.TEX_SIZE])
def test_a_texture_keeps_its_colour_where_it_is_transparent(size):
    """The game's hair is opaque and its texture's alpha is 0 in places: they are drawn, and not black."""
    colour = Image.merge(
        "RGB", [Image.linear_gradient("L").rotate(turn).resize((size, size)) for turn in (0, 90, 180)]
    )
    img = colour.copy()
    alpha = Image.new("L", (size, size), 255)
    alpha.paste(0, (0, 0, size // 2, size))
    img.putalpha(alpha)
    out = Image.open(io.BytesIO(chibi_build.webp_of(SimpleNamespace(image=img)))).convert("RGBA")
    assert out.size == (chibi_build.TEX_SIZE,) * 2
    want = colour.resize(out.size)
    for at in ((x, y) for x in (40, 130, 210, 400) for y in (60, 256, 450)):
        *rgb, a = out.getpixel(at)
        assert a == (0 if at[0] < 256 else 255), at
        assert all(abs(x - y) <= 8 for x, y in zip(rgb, want.getpixel(at))), (at, rgb, want.getpixel(at))
