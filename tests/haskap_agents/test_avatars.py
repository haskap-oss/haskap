# tests/haskap_agents/test_avatars.py
# Purpose: Checks agents' pictures (harness.haskap_agents.avatars and its routes): a PNG, JPEG or
#   WebP is kept as a centre-square SIDE-pixel PNG with nothing else (no metadata), mode 0600; a
#   file that is not one, too large or with too many pixels is refused in plain words; Remove
#   takes it away; the routes serve it and refuse Haskap and agents that do not exist.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import io
import os
import stat

import pytest
from PIL import Image, PngImagePlugin

from harness.haskap_agents import avatars
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture


def _image(fmt: str, size=(300, 200), meta: bool = False) -> bytes:
    out = io.BytesIO()
    im = Image.new("RGB", size, (200, 30, 90))
    if meta and fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "secret note")
        im.save(out, format=fmt, pnginfo=info)
    else:
        im.save(out, format=fmt)
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_a_picture_is_kept_as_a_small_plain_png(fmt):
    ver = avatars.save("critic", _image(fmt, meta=True))
    data = avatars.read("critic")
    assert ver and ver == avatars.version("critic")
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "PNG" and im.size == (avatars.SIDE, avatars.SIDE)
        assert "Comment" not in im.info
    assert b"secret note" not in data
    path = avatars._path("critic")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert avatars.remove("critic") and avatars.read("critic") is None and avatars.version("critic") == ""


def test_what_is_not_a_picture_is_refused():
    gif = io.BytesIO()
    Image.new("RGB", (10, 10)).save(gif, format="GIF")
    for raw, why in ((b"", "empty"), (b"not an image", "could not be read"),
                     (gif.getvalue(), "PNG, JPEG or WebP"),
                     (b"x" * (avatars.MAX_BYTES + 1), "at most")):
        with pytest.raises(avatars.AvatarRefused, match=why):
            avatars.save("critic", raw)
    with pytest.raises(avatars.AvatarRefused, match="pixels"):
        avatars.save("critic", _image("PNG", size=(avatars.MAX_SIDE + 1, 1)))
    with pytest.raises(avatars.AvatarRefused):
        avatars.save("../escape", _image("PNG"))


def test_the_routes_save_serve_and_remove_it(ui):  # noqa: F811
    data = "data:image/png;base64," + base64.b64encode(_image("PNG")).decode()
    st, out = call(ui, "POST", "/api/agents/critic/avatar", {"data": data})
    assert st == 200 and out["ok"] and out["avatar"]
    assert call(ui, "POST", "/api/agents/haskap/avatar", {"data": data})[0] == 404
    assert call(ui, "POST", "/api/agents/nobody/avatar", {"data": data})[0] == 404
    st, out = call(ui, "POST", "/api/agents/critic/avatar", {"data": "%%%"})
    assert st == 400 and out["error"]
    st, out = call(ui, "POST", "/api/agents/critic/avatar", {"remove": True})
    assert st == 200 and out["avatar"] == ""
    assert avatars.read("critic") is None
