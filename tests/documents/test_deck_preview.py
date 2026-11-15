# tests/documents/test_deck_preview.py
# Purpose: Checks Haskap's light slide preview (harness.documents.deck_preview, run confined by
#   harness.documents.decks): each slide of a deck drawn as a PNG with its background, filled
#   shapes, words, table and PNG picture where they are, its text read, a preview made once per
#   deck version, and a container that is not a deck, or a zip bomb, refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The deck is written here by hand (the parts PowerPoint and python-pptx write), so the test
# needs nothing installed. The pictures are decoded with the preview's own PNG reader.

from __future__ import annotations

import io
import json
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

from harness.documents import deck_preview, decks

P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
RELS = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
T = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
EMU = 12700 * 72  # one inch


def _png(w: int, h: int, rgb: tuple) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(
            ">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _sp(x, y, w, h, fill="", text="", prst="rect", size=2400, colour="000000"):
    fill_xml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else "<a:noFill/>"
    body = (f'<p:txBody><a:bodyPr anchor="ctr"/><a:p><a:pPr algn="ctr"/><a:r><a:rPr sz="{size}" '
            f'b="1"><a:solidFill><a:srgbClr val="{colour}"/></a:solidFill></a:rPr><a:t>{text}'
            '</a:t></a:r></a:p></p:txBody>') if text else ""
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="s"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            f'<a:prstGeom prst="{prst}"><a:avLst/></a:prstGeom>{fill_xml}</p:spPr>{body}</p:sp>')


def _slide(shapes: str, bg: str = "") -> str:
    bg_xml = (f'<p:bg><p:bgPr><a:solidFill><a:srgbClr val="{bg}"/></a:solidFill><a:effectLst/>'
              '</p:bgPr></p:bg>') if bg else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?><p:sld {P}><p:cSld>{bg_xml}<p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            f'<p:grpSpPr/>{shapes}</p:spTree></p:cSld></p:sld>')


TABLE = (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="5" name="t"/><p:cNvGraphicFramePr/>'
         f'<p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="{EMU}" y="{3 * EMU}"/>'
         f'<a:ext cx="{4 * EMU}" cy="{EMU}"/></p:xfrm><a:graphic><a:graphicData uri="t"><a:tbl>'
         f'<a:tblGrid><a:gridCol w="{2 * EMU}"/><a:gridCol w="{2 * EMU}"/></a:tblGrid>'
         f'<a:tr h="{EMU}"><a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>Q1</a:t></a:r></a:p>'
         '</a:txBody><a:tcPr><a:solidFill><a:srgbClr val="00AA00"/></a:solidFill></a:tcPr></a:tc>'
         '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>42</a:t></a:r></a:p></a:txBody><a:tcPr/>'
         '</a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
PICTURE = (f'<p:pic><p:nvPicPr><p:cNvPr id="6" name="p"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
           f'<p:blipFill><a:blip r:embed="rIdImg"/></p:blipFill><p:spPr><a:xfrm>'
           f'<a:off x="{7 * EMU}" y="{3 * EMU}"/><a:ext cx="{2 * EMU}" cy="{2 * EMU}"/></a:xfrm>'
           '<a:prstGeom prst="rect"/></p:spPr></p:pic>')


# Returns: A two-slide 10 x 5.625 inch deck as bytes: a dark title slide with an orange
#   ellipse, and a white slide with a blue box, a table and a green PNG picture.
def make_deck(extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    extra = extra or {}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as whole:
        z = _Skipping(whole, extra)
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types"/>')
        z.writestr("ppt/presentation.xml", (
            f'<?xml version="1.0"?><p:presentation {P}><p:sldIdLst>'
            '<p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/></p:sldIdLst>'
            f'<p:sldSz cx="{10 * EMU}" cy="{int(5.625 * EMU)}"/></p:presentation>'))
        z.writestr("ppt/_rels/presentation.xml.rels", (
            f'<?xml version="1.0"?><Relationships {RELS}>'
            f'<Relationship Id="rId1" Type="{T}slide" Target="slides/slide1.xml"/>'
            f'<Relationship Id="rId2" Type="{T}slide" Target="slides/slide2.xml"/>'
            '</Relationships>'))
        z.writestr("ppt/slides/slide1.xml", _slide(
            _sp(EMU, EMU, 8 * EMU, 2 * EMU, text="Haskap berries", size=4000, colour="FFFFFF")
            + _sp(4 * EMU, int(3.5 * EMU), 2 * EMU, EMU, fill="FF8800", prst="ellipse"),
            bg="102040"))
        z.writestr("ppt/slides/slide2.xml", _slide(
            _sp(EMU, int(0.5 * EMU), 3 * EMU, 2 * EMU, fill="2050C0", text="Hardy",
                colour="FFFFFF") + TABLE + PICTURE))
        z.writestr("ppt/slides/_rels/slide2.xml.rels", (
            f'<?xml version="1.0"?><Relationships {RELS}>'
            f'<Relationship Id="rIdImg" Type="{T}image" Target="../media/image1.png"/>'
            '</Relationships>'))
        z.writestr("ppt/media/image1.png", _png(20, 20, (0, 200, 0)))
        for name, data in extra.items():
            whole.writestr(name, data)
    return buf.getvalue()


# A zip being written that leaves out the parts given in place of the usual ones.
class _Skipping:
    def __init__(self, z, extra):
        self.z, self.extra = z, extra

    def writestr(self, name, data):
        if name not in self.extra:
            self.z.writestr(name, data)


def _pixel(png: Path, x: int, y: int) -> tuple:
    _w, _h, rows = deck_preview.decode_png(png.read_bytes())
    return rows[y][x][:3]


def _check(answer: dict, out: Path) -> None:
    assert answer["ok"], answer
    assert answer["count"] == 2 and [s["file"] for s in answer["slides"]] == [
        "slide-01.png", "slide-02.png"]
    assert (answer["width"], answer["height"]) == (960, 540)
    one, two = out / "slide-01.png", out / "slide-02.png"
    # 96 pixels an inch: the background, the ellipse's middle, the box, the table's cell and
    # the picture, each where the deck put it.
    assert _pixel(one, 20, 20) == (0x10, 0x20, 0x40)
    assert _pixel(one, 480, 384) == (0xFF, 0x88, 0x00)
    assert _pixel(two, 100, 60) == (0x20, 0x50, 0xC0)
    assert _pixel(two, 250, 370) == (0x00, 0xAA, 0x00)
    assert _pixel(two, 760, 380) == (0, 200, 0)
    assert _pixel(two, 940, 20) == (255, 255, 255)
    # Words are drawn: the title's band has white pixels on the dark background.
    _w, _h, rows = deck_preview.decode_png(one.read_bytes())
    assert any(rows[y][x][:3] == (255, 255, 255)
               for y in range(150, 230) for x in range(300, 660))
    assert answer["slides"][0]["text"] == "Haskap berries"
    assert answer["slides"][1]["text"].split("\n") == ["Hardy", "Q1", "42"]


def test_the_preview_draws_each_slide_where_the_deck_puts_things(tmp_path):
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(make_deck())
    out = tmp_path / "out"
    _check(deck_preview.handle({"path": str(deck), "out": str(out)}), out)


def test_a_container_that_is_not_a_deck_or_a_bomb_is_refused(tmp_path):
    (tmp_path / "a.pptx").write_bytes(b"PK not really")
    got = deck_preview.handle({"path": str(tmp_path / "a.pptx"), "out": str(tmp_path / "o")})
    assert not got["ok"] and "not a slide deck" in got["error"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ppt/presentation.xml", b"<a/>" + b" " * (8 << 20))
    (tmp_path / "b.pptx").write_bytes(buf.getvalue())
    got = deck_preview.handle({"path": str(tmp_path / "b.pptx"), "out": str(tmp_path / "o")})
    assert not got["ok"] and "suspiciously" in got["error"]
    doc = make_deck({"ppt/slides/slide1.xml": '<!DOCTYPE x [<!ENTITY a "b">]><p:sld/>'})
    (tmp_path / "c.pptx").write_bytes(doc)
    got = deck_preview.handle({"path": str(tmp_path / "c.pptx"), "out": str(tmp_path / "o")})
    assert not got["ok"] and "document type" in got["error"]


def _confined_ok() -> bool:
    from harness.runtime import confine_check

    try:
        confine_check.require_confined("check")
    except Exception:  # noqa: BLE001 - confinement unavailable here
        return False
    return True


@pytest.mark.skipif(not _confined_ok(), reason="confinement is unavailable here")
def test_the_confined_preview_is_made_once_per_deck_version(tmp_path):
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(make_deck())
    out = tmp_path / "previews"
    got = decks.preview(deck, out)
    _check(got, out)
    assert got["sha256"] == decks.digest(deck)
    assert json.loads((out / "slides.json").read_text()) == got
    stamp = (out / "slide-01.png").stat().st_mtime_ns
    assert decks.preview(deck, out) == got
    assert (out / "slide-01.png").stat().st_mtime_ns == stamp
    # A changed deck is drawn again.
    deck.write_bytes(make_deck({"docProps/app.xml": "<x/>"}))
    assert decks.preview(deck, out)["sha256"] != got["sha256"]


@pytest.mark.skipif(not _confined_ok(), reason="confinement is unavailable here")
def test_the_run_page_shows_a_recorded_decks_slides(tmp_path):
    import hashlib

    from harness.ui import result_view

    run = tmp_path / "run"
    (run / "outputs").mkdir(parents=True)
    data = make_deck()
    (run / "outputs" / "deck.pptx").write_bytes(data)
    (run / "audit.jsonl").write_text(json.dumps({
        "event": "adapter_finished", "entry_id": "ppt-master", "entry_point": "make-deck",
        "outputs": [{"name": "deck", "kind": "deck", "path": "outputs/deck.pptx",
                     "sha256": hashlib.sha256(data).hexdigest()}]}) + "\n")
    (row,) = result_view.results(run)
    assert row["viewer"] == "slides" and row["intact"] is True
    status, got = result_view.slides_of(run, 0)
    assert status == 200 and got["count"] == 2 and "not PowerPoint's exact" in got["note"]
    assert [s["text"] for s in got["slides"]] == ["Haskap berries", "Hardy\nQ1\n42"]
    status, png = result_view.slide_picture(run, 0, 2)
    assert status == 200 and png[:8] == b"\x89PNG\r\n\x1a\n"
    assert result_view.slide_picture(run, 0, 3)[0] == 404
    # A deck changed after the run recorded it is not drawn.
    (run / "outputs" / "deck.pptx").write_bytes(make_deck({"docProps/app.xml": "<x/>"}))
    assert result_view.slides_of(run, 0)[0] == 409


@pytest.mark.skipif(not _confined_ok(), reason="confinement is unavailable here")
def test_the_reviewer_is_shown_each_slide_and_its_words(tmp_path):
    from harness.checks import review

    deck = tmp_path / "deck.pptx"
    deck.write_bytes(make_deck())
    shown, text, images = review.material(
        [{"name": "deck", "kind": "deck", "node": "make", "path": str(deck)}], True, [])
    assert [m for m, _ in images] == ["image/png", "image/png"]
    assert shown[0].picture and shown[0].facts["slides"] == 2
    assert "pictures 1 to 2" in text and "Slide 2:\nHardy\nQ1\n42" in shown[0].text
    # A model that takes no pictures still reads the words.
    _shown, text, images = review.material(
        [{"name": "deck", "kind": "deck", "node": "make", "path": str(deck)}], False, [])
    assert images == [] and "Haskap berries" in text


def test_a_deck_result_is_checked_to_be_a_powerpoint_deck(tmp_path):
    from harness.workflow import artifacts

    good = tmp_path / "a.pptx"
    good.write_bytes(make_deck())
    assert artifacts.check_file("deck", good) == ""
    (tmp_path / "b.pptx").write_bytes(b"%PDF-1.7 not a deck")
    assert "not a ZIP container" in artifacts.check_file("deck", tmp_path / "b.pptx")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w/>")
        z.writestr("[Content_Types].xml", "<Types/>")
    (tmp_path / "c.pptx").write_bytes(buf.getvalue())
    assert "no ppt/presentation.xml" in artifacts.check_file("deck", tmp_path / "c.pptx")
    good.rename(tmp_path / "a.key")
    assert "expected .pptx" in artifacts.check_file("deck", tmp_path / "a.key")
    assert artifacts.step_output_problem("deck") == ""
