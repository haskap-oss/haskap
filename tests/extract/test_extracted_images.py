# tests/extract/test_extracted_images.py
# Purpose: Images made ready for a model as the pinned Codex does (harness.extract.images): the
#   sizes its limits give, a small image kept byte for byte and a large one scaled, what is no
#   whole image refused, the same through the program an agent's jail runs, the image sent whole
#   where there is no Pillow, and what an image takes of the context window.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import sys

import pytest
from PIL import Image

from harness.extract import images
from harness.extract.responses_agent import _item_tokens, approx_tokens

HIGH, ORIGINAL = (2048, 2500), (6000, 10_000)
SIZES = {"PNG": (40, 30), "JPEG": (64, 48), "WEBP": (50, 50), "GIF": (33, 20)}


# Returns: An image file of ``kind`` and ``size``.
def _file(kind: str, size: tuple[int, int], mode: str = "RGB", **how) -> bytes:
    made = io.BytesIO()
    Image.linear_gradient("L").resize(size).convert(mode).save(made, kind, **how)
    return made.getvalue()


# (Each size as the pinned Codex gave it.)
@pytest.mark.parametrize("size, limits, want", [
    ((4000, 3000), ORIGINAL, (3669, 2752)), ((4000, 3000), HIGH, (1824, 1368)),
    ((7000, 100), ORIGINAL, (6000, 86)), ((7000, 100), HIGH, (2048, 29)),
    ((2560, 1440), ORIGINAL, (2560, 1440)), ((2560, 1440), HIGH, (2048, 1152)),
    ((1, 1), HIGH, (1, 1))])
def test_an_image_is_scaled_to_the_size_codex_gives_it(size, limits, want):
    assert images.target_size(*size, *limits) == want


# Through Pillow here, and through the program on this interpreter.
@pytest.mark.parametrize("own_process", [False, True])
def test_an_image_within_the_budget_is_kept_and_a_larger_one_scaled(own_process):
    program = images.program(images.__file__)[0] if own_process else ()
    for kind in ("PNG", "JPEG", "WEBP"):
        data = _file(kind, SIZES[kind])
        assert images.prepare(data, HIGH, program) == (images.MIME[kind], data)
    mime, made = images.prepare(_file("GIF", SIZES["GIF"]), HIGH, program)
    im = Image.open(io.BytesIO(made))
    assert (mime, im.format, im.mode, im.size) == ("image/png", "PNG", "RGBA", SIZES["GIF"])
    for kind, mode in (("PNG", "RGBA"), ("JPEG", "RGB")):
        mime, made = images.prepare(_file(kind, (3000, 1000)), HIGH, program)
        im = Image.open(io.BytesIO(made))
        assert (mime, im.format, im.mode) == (images.MIME[kind], kind, mode)
        assert im.size == images.target_size(3000, 1000, *HIGH) == images.size_of(made)


def test_a_scaled_image_keeps_its_exif():
    exif = Image.Exif()
    exif[0x0112] = 6
    _mime, made = images.prepare(_file("JPEG", (3000, 1000), exif=exif), HIGH)
    assert Image.open(io.BytesIO(made)).getexif()[0x0112] == 6


@pytest.mark.parametrize("own_process", [False, True])
def test_what_is_no_whole_image_is_refused(own_process):
    program = images.program(images.__file__)[0] if own_process else ()
    for data in (b"", b"words\n", _file("BMP", (20, 20)), _file("PNG", (300, 300))[:200],
                 b"\x89PNG\r\n\x1a\n"):
        with pytest.raises(images.InvalidImage):
            images.prepare(data, HIGH, program)


# No Pillow: the program cannot start, or has none.
@pytest.mark.parametrize("program", [["/nonexistent/python"],
                                     [sys.executable, "-c", "raise SystemExit(1)"]])
def test_without_pillow_an_image_is_sent_whole_and_a_damaged_png_refused(program):
    large = _file("PNG", (3000, 1000))
    assert images.prepare(large, HIGH, program) == ("image/png", large)
    for kind, size in SIZES.items():
        data = _file(kind, size)
        assert images.size_of(data) == size
        assert images.prepare(data, HIGH, program) == (images.MIME[kind], data)
    damaged = bytearray(large)
    damaged[len(large) // 2] ^= 0xFF
    for data in (large[:-30], bytes(damaged), b"words\n", b"\xff\xd8\xff"):
        with pytest.raises(images.InvalidImage):
            images.prepare(data, HIGH, program)


def test_an_image_counts_by_its_size_and_never_by_its_data():
    url = images.data_url("image/png", _file("PNG", (640, 330)))
    assert images.tokens(url, original=True) == 20 * 11
    assert images.tokens(url, original=False) == images.RESIZED_TOKENS
    assert images.tokens("data:image/png;base64,!", original=True) == images.RESIZED_TOKENS
    big = images.data_url("image/png", _file("PNG", (6000, 6000)))
    assert images.tokens(big, original=True) == images.MOST_ORIGINAL_TOKENS
    item = {"type": "function_call_output", "call_id": "c", "output": [
        {"type": "input_text", "text": "x" * 400}, {"type": "input_image", "image_url": url}]}
    assert 100 + 220 < _item_tokens(item, original=True) < 100 + 220 + 50
    text = {**item, "output": "x" * 400}
    assert _item_tokens(text, original=True) == approx_tokens(
        '{"type":"function_call_output","call_id":"c","output":"' + "x" * 400 + '"}')


def test_two_pictures_are_the_same_by_what_they_show():
    a, b = _file("JPEG", (200, 100), quality=85), _file("JPEG", (200, 100), quality=95)
    assert a != b and images.same_image(images.data_url("image/jpeg", a),
                                        images.data_url("image/jpeg", b))
    other = io.BytesIO()
    Image.new("RGB", (200, 100), "red").save(other, "JPEG")
    assert not images.same_image(images.data_url("image/jpeg", a),
                                 images.data_url("image/jpeg", other.getvalue()))
    assert not images.same_image(images.data_url("image/jpeg", a),
                                 images.data_url("image/png", a))
