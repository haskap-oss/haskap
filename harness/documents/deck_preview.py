# harness/documents/deck_preview.py
# Purpose: Haskap's light slide preview: draws each slide of a PowerPoint deck (.pptx) as a PNG
#   picture, and reads each slide's text, with the standard library only.
# Used by: run confined by harness.documents.decks (a copy, with charts.py beside it as
#   haskap_doc_charts.py: [python, -I, -S, -B, haskap_deck_preview.py], the request as JSON on
#   stdin); tests/documents/test_deck_preview.py.
#
# It is a preview, not PowerPoint: it draws what a deck's slides are made of closely enough to
# see the layout and read the words, and nothing more. Drawn: the background (the slide's, its
# layout's or its master's: a solid colour or a gradient's first stop), the shapes of the
# layout and master that are not placeholders, then the slide's shapes in order: rectangles,
# rounded rectangles, ellipses, triangles, diamonds, lines and free-form outlines (the shape's
# own path), filled and outlined with their colours (theme colours and their light and shade
# changes resolved); text in its box, wrapped, aligned and anchored, at its size, colour and
# weight, with the stroke font of harness.documents.charts (ASCII; any other character is drawn
# as a box); tables, cell by cell; pictures stored as PNG, scaled into their frames (any other
# picture, and a chart, as a labelled grey box). Not drawn: rotation, effects, gradients beyond
# their first stop, pictures' cropping, and fonts.
#
# Every file it opens is untrusted: the container is checked before it is read (its number of
# parts, their unpacked size, their compression ratio), an XML part declaring a document type is
# refused, and the process lowers its own limits first (CPU seconds, memory, largest file, no
# new processes), as harness.documents.driver does.
#
# The request: {"path": <the .pptx>, "out": <folder for slide-NN.png>, "width": px,
#   "max_slides": int, "limits": [cpu s, memory MB, file MB]}. The answer is the last line on
# stdout: RESULT_MARK and JSON {"ok", "error", "slides": [{"n", "file", "text"}], "count",
# "width", "height"}.

from __future__ import annotations

import json
import math
import os
import posixpath
import signal
import struct
import sys
import traceback
import zipfile
import zlib
from itertools import pairwise

RESULT_MARK = "HASKAP_DECK_RESULT "
MAX_ZIP_ENTRIES = 20_000
MAX_ZIP_TOTAL = 512 * 1024 * 1024
MAX_RATIO = 200
MAX_PART_BYTES = 32 * 1024 * 1024
MAX_SLIDES = 60
MAX_PICTURE_PIXELS = 1_200_000          # a PNG picture larger than this is drawn as a box
MAX_TEXT = 4000                         # characters of one slide's text kept
DEFAULT_WIDTH = 960

NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}
_P, _A, _R = (f"{{{NS[k]}}}" for k in ("p", "a", "r"))
_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
# Characters the stroke font lacks, drawn as their nearest ASCII.
_ASCII = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                        "–": "-", "—": "-", "•": "-", "…": "...",
                        " ": " ", "·": "-", "−": "-", "×": "x"})
_PRESET_COLOURS = {"black": "000000", "white": "FFFFFF", "red": "FF0000", "green": "008000",
                   "blue": "0000FF", "yellow": "FFFF00", "gray": "808080", "grey": "808080",
                   "orange": "FFA500", "purple": "800080"}


class Refused(Exception):
    pass


# Lowers this process's limits ([cpu seconds, memory MB, largest file MB]); no core files and
# no new processes.
def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 120, 2048, 64
    signal.signal(signal.SIGXCPU, lambda *_: os._exit(128 + signal.SIGXCPU))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024), (resource.RLIMIT_CORE, 0),
                         (resource.RLIMIT_NPROC, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


def _charts():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import haskap_doc_charts as charts
    except ImportError:  # run from Haskap's tree (tests)
        from harness.documents import charts
    return charts


# ------------------------------------------------------------------ the container

# The deck's parts, read with the checks above.
class Package:
    def __init__(self, path: str):
        try:
            self.z = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise Refused(f"It is not a slide deck container ({exc}).") from None
        infos = self.z.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise Refused(f"It holds more than {MAX_ZIP_ENTRIES} parts.")
        if sum(i.file_size for i in infos) > MAX_ZIP_TOTAL:
            raise Refused(f"Its parts unpack to more than {MAX_ZIP_TOTAL >> 20} MB.")
        for i in infos:
            if i.file_size > 1 << 20 and i.file_size > MAX_RATIO * max(1, i.compress_size):
                raise Refused(f"Its part {i.filename} is compressed suspiciously far.")
        self.names = {i.filename for i in infos}
        self._xml: dict = {}

    # Returns: The bytes of part name (at most MAX_PART_BYTES), or None when it has none.
    def data(self, name: str) -> bytes | None:
        if name not in self.names:
            return None
        info = self.z.getinfo(name)
        if info.file_size > MAX_PART_BYTES:
            return None
        with self.z.open(info) as fh:
            return fh.read(MAX_PART_BYTES + 1)[:MAX_PART_BYTES]

    # Returns: Part name parsed as XML (cached), or None when it is missing.
    # Errors: Refused for a part declaring a document type, or one that is not XML.
    def xml(self, name: str):
        import xml.etree.ElementTree as ET

        if name in self._xml:
            return self._xml[name]
        raw = self.data(name)
        root = None
        if raw is not None:
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise Refused(f"Its {name} declares a document type; it is not read.")
            try:
                root = ET.fromstring(raw)
            except ET.ParseError as exc:
                raise Refused(f"Its {name} is not well-formed XML ({exc}).") from None
        self._xml[name] = root
        return root

    # Returns: The relationships of part name: {id: (type's last word, target part)}.
    def rels(self, name: str) -> dict:
        folder, base = posixpath.split(name)
        root = self.xml(posixpath.join(folder, "_rels", base + ".rels"))
        out = {}
        for r in (root if root is not None else []):
            target = r.get("Target") or ""
            if r.get("TargetMode") == "External":
                continue
            full = posixpath.normpath(posixpath.join(folder, target)) if not target.startswith(
                "/") else target.lstrip("/")
            out[r.get("Id")] = ((r.get("Type") or "").rsplit("/", 1)[-1], full)
        return out

    # Returns: The first related part of type kind ("slideLayout", "slideMaster", "theme").
    def related(self, name: str, kind: str) -> str:
        return next((t for k, t in self.rels(name).values() if k == kind), "")


# ------------------------------------------------------------------ colours

# The theme's colour scheme: {"dk1": "000000", ...}, with bg1/tx1/bg2/tx2 mapped.
def theme_colours(pkg: Package, master: str) -> dict:
    out = {"dk1": "000000", "lt1": "FFFFFF", "dk2": "1F1F1F", "lt2": "EEEEEE"}
    theme = pkg.xml(pkg.related(master, "theme")) if master else None
    scheme = theme.find(".//a:clrScheme", NS) if theme is not None else None
    for c in (scheme if scheme is not None else []):
        tag = c.tag.split("}")[-1]
        v = c.find("a:srgbClr", NS)
        s = c.find("a:sysClr", NS)
        if v is not None and v.get("val"):
            out[tag] = v.get("val")
        elif s is not None and s.get("lastClr"):
            out[tag] = s.get("lastClr")
    out.update({"bg1": out["lt1"], "tx1": out["dk1"], "bg2": out["lt2"], "tx2": out["dk2"],
                "phClr": out["dk1"]})
    return out


def _hex(rgb) -> str:
    return "#" + "".join(f"{int(v):02x}" for v in rgb)


def _hls(rgb):
    import colorsys

    return colorsys.rgb_to_hls(*(v / 255 for v in rgb))


# Returns: ((r, g, b), alpha) of a colour element's parent (a:solidFill and the like), or
#   None when it names none.
def colour(el, scheme: dict):
    if el is None:
        return None
    for c in el:
        tag = c.tag.split("}")[-1]
        if tag == "srgbClr":
            hexv = c.get("val") or ""
        elif tag == "schemeClr":
            hexv = scheme.get(c.get("val") or "", "000000")
        elif tag == "sysClr":
            hexv = c.get("lastClr") or "000000"
        elif tag == "prstClr":
            hexv = _PRESET_COLOURS.get(c.get("val") or "", "000000")
        else:
            continue
        try:
            rgb = [int(hexv[i:i + 2], 16) for i in (0, 2, 4)]
        except ValueError:
            return None
        alpha = 1.0
        for m in c:
            name, val = m.tag.split("}")[-1], m.get("val")
            try:
                v = int(val) / 100000
            except (TypeError, ValueError):
                continue
            if name == "alpha":
                alpha = v
            elif name in ("lumMod", "lumOff"):
                import colorsys

                h, ll, s = _hls(rgb)
                ll = ll * v if name == "lumMod" else min(1.0, ll + v)
                rgb = [round(x * 255) for x in colorsys.hls_to_rgb(h, ll, s)]
            elif name == "tint":
                rgb = [round(x + (255 - x) * (1 - v)) for x in rgb]
            elif name == "shade":
                rgb = [round(x * v) for x in rgb]
        return tuple(max(0, min(255, x)) for x in rgb), max(0.0, min(1.0, alpha))
    return None


# Returns: The fill of a shape's properties (spPr, bgPr, tcPr): ((r, g, b), alpha), or None
#   for no fill. A gradient is drawn as its first stop.
def fill_of(props, scheme: dict):
    if props is None:
        return None
    solid = props.find("a:solidFill", NS)
    if solid is not None:
        return colour(solid, scheme)
    grad = props.find("a:gradFill/a:gsLst/a:gs", NS)
    if grad is not None:
        return colour(grad, scheme)
    return None


# ------------------------------------------------------------------ the canvas

# The slide's raster: the charts module's (its text and lines) with filled rectangles and
# polygons of its own.
def _canvas_class(charts):
    class Canvas(charts.Raster):
        def __init__(self, width: int, height: int):
            self.w, self.h = width, height
            self.px = bytearray(b"\xff" * (width * height * 3))

        # Blends (r, g, b) at alpha into the pixels from x0 to x1 (excluded) of row y.
        def span(self, y: int, x0: int, x1: int, rgb, alpha: float) -> None:
            x0, x1 = max(0, x0), min(self.w, x1)
            if x1 <= x0 or not 0 <= y < self.h:
                return
            j0, j1 = (y * self.w + x0) * 3, (y * self.w + x1) * 3
            if alpha >= 0.998:
                self.px[j0:j1] = bytes(rgb) * (x1 - x0)
                return
            px = self.px
            for j in range(j0, j1, 3):
                for k in range(3):
                    px[j + k] = int(px[j + k] + (rgb[k] - px[j + k]) * alpha + 0.5)

        def fill_rect(self, x0, y0, x1, y1, rgb, alpha=1.0) -> None:
            for y in range(max(0, round(y0)), min(self.h, round(y1))):
                self.span(y, round(x0), round(x1), rgb, alpha)

        # Fills the polygons (lists of points; even-odd) with (r, g, b) at alpha.
        def fill_polygons(self, polys, rgb, alpha=1.0) -> None:
            edges = []
            for pts in polys:
                for a, b in pairwise([*pts, pts[0]] if pts else []):
                    if a[1] != b[1]:
                        edges.append((a, b))
            if not edges:
                return
            ys = [p[1] for e in edges for p in e]
            for y in range(max(0, math.floor(min(ys))), min(self.h, math.ceil(max(ys)))):
                cy = y + 0.5
                xs = sorted(a[0] + (cy - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                            for a, b in edges if (a[1] <= cy < b[1]) or (b[1] <= cy < a[1]))
                for xa, xb in zip(xs[::2], xs[1::2], strict=False):
                    self.span(y, round(xa), round(xb), rgb, alpha)

        # Strokes the polyline pts (closed when closed) w pixels wide.
        def stroke(self, pts, w, rgb, closed=False) -> None:
            cover: dict = {}
            seq = [*pts, pts[0]] if closed and pts else pts
            for a, b in pairwise(seq):
                self.segment(cover, *a, *b, max(0.5, w / 2))
            self.blend(cover, _hex(rgb))

        def draw_text(self, x, y, text, size, rgb, bold) -> None:
            cover: dict = {}
            self.text(cover, x, y, text, size, "start", bold)
            self.blend(cover, _hex(rgb))

        # Draws a decoded picture (width, height, rows of (r, g, b, a)) into the box.
        def picture(self, pic, x0, y0, x1, y1) -> None:
            pw, ph, rows = pic
            bw, bh = max(1, round(x1 - x0)), max(1, round(y1 - y0))
            for yy in range(bh):
                y = round(y0) + yy
                if not 0 <= y < self.h:
                    continue
                row = rows[min(ph - 1, yy * ph // bh)]
                for xx in range(bw):
                    x = round(x0) + xx
                    if not 0 <= x < self.w:
                        continue
                    r, g, b, a = row[min(pw - 1, xx * pw // bw)]
                    if a == 0:
                        continue
                    j = (y * self.w + x) * 3
                    if a == 255:
                        self.px[j:j + 3] = bytes((r, g, b))
                    else:
                        f = a / 255
                        for k, v in enumerate((r, g, b)):
                            self.px[j + k] = int(self.px[j + k] + (v - self.px[j + k]) * f)

    return Canvas


# Returns: A PNG picture decoded as (width, height, rows of (r, g, b, a)), or None for one it
#   does not decode (interlaced, 16-bit, too large, broken).
def decode_png(data: bytes):
    if not data or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, palette, trns = 8, [], [], b""
    w = h = depth = ctype = interlace = None
    while pos + 8 <= len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if tag == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body[:13])
        elif tag == b"PLTE":
            palette = [tuple(body[i:i + 3]) for i in range(0, len(body) - 2, 3)]
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
    if not w or not h or depth != 8 or interlace or w * h > MAX_PICTURE_PIXELS:
        return None
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if bpp is None:
        return None
    try:
        raw = zlib.decompress(b"".join(idat), bufsize=(w * bpp + 1) * h)
    except zlib.error:
        return None
    stride = w * bpp
    if len(raw) < (stride + 1) * h:
        return None
    rows, prev = [], bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif f != 0:
            return None
        prev = line
        if ctype == 2:
            px = [(line[i], line[i + 1], line[i + 2], 255) for i in range(0, stride, 3)]
        elif ctype == 6:
            px = [tuple(line[i:i + 4]) for i in range(0, stride, 4)]
        elif ctype == 0:
            px = [(v, v, v, 255) for v in line]
        elif ctype == 4:
            px = [(line[i], line[i], line[i], line[i + 1]) for i in range(0, stride, 2)]
        else:
            px = [(*(palette[v] if v < len(palette) else (0, 0, 0)),
                   trns[v] if v < len(trns) else 255) for v in line]
        rows.append(px)
    return w, h, rows


# ------------------------------------------------------------------ shapes

# Where a shape's coordinates (EMU) land in pixels: x * sx + tx, y * sy + ty.
class Place:
    def __init__(self, sx, sy, tx, ty):
        self.sx, self.sy, self.tx, self.ty = sx, sy, tx, ty

    def pt(self, x, y):
        return x * self.sx + self.tx, y * self.sy + self.ty

    # Returns: The place of a group's children, from its a:xfrm (off, ext, chOff, chExt).
    def child(self, xfrm):
        if xfrm is None:
            return self
        off, ext = _pair(xfrm, "a:off", "x", "y"), _pair(xfrm, "a:ext", "cx", "cy")
        coff, cext = _pair(xfrm, "a:chOff", "x", "y"), _pair(xfrm, "a:chExt", "cx", "cy")
        kx = ext[0] / cext[0] if cext[0] else 1.0
        ky = ext[1] / cext[1] if cext[1] else 1.0
        return Place(self.sx * kx, self.sy * ky,
                     self.tx + self.sx * (off[0] - coff[0] * kx),
                     self.ty + self.sy * (off[1] - coff[1] * ky))


def _pair(el, path, a, b):
    e = el.find(path, NS) if el is not None else None
    try:
        return (int(e.get(a)), int(e.get(b))) if e is not None else (0, 0)
    except (TypeError, ValueError):
        return (0, 0)


def _ph(sp):
    ph = sp.find("./*/p:nvPr/p:ph", NS)
    return None if ph is None else (ph.get("type") or "body", ph.get("idx") or "")


# Returns: The a:xfrm of shape sp, or of the placeholder it inherits from in layouts (each a
#   parsed part's root), or None.
def _xfrm(sp, inherited):
    x = sp.find("p:spPr/a:xfrm", NS)
    if x is None:
        x = sp.find("p:xfrm", NS)
    if x is not None or _ph(sp) is None:
        return x
    kind, idx = _ph(sp)
    for root in inherited:
        for other in root.iter(f"{_P}sp"):
            o = _ph(other)
            if o and ((idx and o[1] == idx) or o[0] == kind):
                found = other.find("p:spPr/a:xfrm", NS)
                if found is not None:
                    return found
    return None


# Returns: The polygons (pixel points) of a preset or custom geometry in box (x0, y0, x1, y1).
def outline(sp_pr, box):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    geom = sp_pr.find("a:prstGeom", NS) if sp_pr is not None else None
    cust = sp_pr.find("a:custGeom", NS) if sp_pr is not None else None
    if cust is not None:
        return _custom(cust, box)
    prst = geom.get("prst") if geom is not None else "rect"
    if prst in ("ellipse", "circle"):
        return [[(x0 + w / 2 + w / 2 * math.cos(t * math.pi / 32),
                  y0 + h / 2 + h / 2 * math.sin(t * math.pi / 32)) for t in range(64)]]
    if prst in ("roundRect", "round2SameRect", "snipRoundRect"):
        r = min(w, h) * 0.16667
        pts = []
        for cx, cy, a0 in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90),
                           (x0 + r, y0 + r, 180)):
            pts += [(cx + r * math.cos(math.radians(a0 + k * 15)),
                     cy + r * math.sin(math.radians(a0 + k * 15))) for k in range(7)]
        return [pts]
    if prst == "triangle":
        return [[(x0 + w / 2, y0), (x1, y1), (x0, y1)]]
    if prst == "rtTriangle":
        return [[(x0, y0), (x1, y1), (x0, y1)]]
    if prst == "diamond":
        return [[(x0 + w / 2, y0), (x1, y0 + h / 2), (x0 + w / 2, y1), (x0, y0 + h / 2)]]
    if prst in ("line", "straightConnector1", "bentConnector2", "bentConnector3"):
        return [[(x0, y0), (x1, y1)]]
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]


# Returns: A custom geometry's paths as pixel polygons, each path scaled from its own w/h
#   into box; curves flattened, arcs drawn as their chord.
def _custom(cust, box):
    x0, y0, x1, y1 = box
    out = []
    for path in cust.findall("a:pathLst/a:path", NS):
        try:
            pw, ph = float(path.get("w") or 0), float(path.get("h") or 0)
        except ValueError:
            continue
        kx = (x1 - x0) / pw if pw else 0
        ky = (y1 - y0) / ph if ph else 0

        def at(pt, kx=kx, ky=ky):
            try:
                return x0 + float(pt.get("x")) * kx, y0 + float(pt.get("y")) * ky
            except (TypeError, ValueError):
                return x0, y0

        cur: list = []
        for cmd in path:
            tag = cmd.tag.split("}")[-1]
            pts = [at(p) for p in cmd.findall("a:pt", NS)]
            if tag == "moveTo" and pts:
                if len(cur) > 1:
                    out.append(cur)
                cur = [pts[0]]
            elif tag == "lnTo" and pts:
                cur.append(pts[0])
            elif tag in ("cubicBezTo", "quadBezTo") and pts and cur:
                start = cur[-1]
                ctrl = [start, *pts]
                for k in range(1, 9):
                    t = k / 8
                    pts_t = ctrl
                    while len(pts_t) > 1:
                        pts_t = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1])
                                 for a, b in pairwise(pts_t)]
                    cur.append(pts_t[0])
            elif tag == "close" and len(cur) > 1:
                out.append(cur)
                cur = [cur[0]]
        if len(cur) > 1:
            out.append(cur)
    return out


# Draws one slide part's shape tree (its spTree) onto canvas at place; text goes to texts.
# skip_placeholders leaves out placeholders (a layout's or master's, drawn only on slides).
def draw_tree(ctx, tree, place: Place, *, skip_placeholders: bool) -> None:
    for el in tree:
        tag = el.tag.split("}")[-1]
        if tag == "grpSp":
            draw_tree(ctx, el, place.child(el.find("p:grpSpPr/a:xfrm", NS)),
                      skip_placeholders=skip_placeholders)
        elif tag in ("sp", "cxnSp"):
            if skip_placeholders and _ph(el) is not None:
                continue
            draw_shape(ctx, el, place)
        elif tag == "pic":
            draw_picture(ctx, el, place)
        elif tag == "graphicFrame":
            draw_frame(ctx, el, place)


def _box(xfrm, place: Place):
    if xfrm is None:
        return None
    (x, y), (cx, cy) = _pair(xfrm, "a:off", "x", "y"), _pair(xfrm, "a:ext", "cx", "cy")
    (x0, y0), (x1, y1) = place.pt(x, y), place.pt(x + cx, y + cy)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def draw_shape(ctx, sp, place: Place) -> None:
    sp_pr = sp.find("p:spPr", NS)
    box = _box(_xfrm(sp, ctx["inherited"]), place)
    if box is None:
        return
    polys = outline(sp_pr, box)
    fill = fill_of(sp_pr, ctx["scheme"])
    if fill is None and sp_pr is not None and sp_pr.find("a:noFill", NS) is None:
        style = sp.find("p:style/a:fillRef", NS)
        fill = colour(style, ctx["scheme"]) if style is not None and style.get("idx") != "0" \
            else None
    closed = [p for p in polys if len(p) > 2]
    if fill is not None and closed:
        ctx["canvas"].fill_polygons(closed, fill[0], fill[1])
    ln = sp_pr.find("a:ln", NS) if sp_pr is not None else None
    line = colour(ln.find("a:solidFill", NS), ctx["scheme"]) if ln is not None else None
    if line is not None:
        try:
            w = int(ln.get("w") or 12700) * ctx["scale"]
        except ValueError:
            w = 1.0
        for p in polys:
            ctx["canvas"].stroke(p, max(1.0, w), line[0], closed=len(p) > 2)
    body = sp.find("p:txBody", NS)
    if body is not None:
        draw_text(ctx, body, box)


# Returns: The text of a paragraph's runs (line breaks as newlines).
def _para_text(p) -> str:
    out = []
    for r in p:
        tag = r.tag.split("}")[-1]
        if tag in ("r", "fld"):
            out.append("".join(t.text or "" for t in r.findall("a:t", NS)))
        elif tag == "br":
            out.append("\n")
    return "".join(out)


# Draws a text body (txBody) in box, and keeps its text.
def draw_text(ctx, body, box) -> None:
    charts, canvas, scale = ctx["charts"], ctx["canvas"], ctx["scale"]
    bp = body.find("a:bodyPr", NS)

    def inset(name, default):
        try:
            return int(bp.get(name)) * scale if bp is not None and bp.get(name) else \
                default * scale
        except ValueError:
            return default * scale

    x0 = box[0] + inset("lIns", 91440)
    x1 = box[2] - inset("rIns", 91440)
    y0 = box[1] + inset("tIns", 45720)
    y1 = box[3] - inset("bIns", 45720)
    fit = bp.find("a:normAutofit", NS) if bp is not None else None
    try:
        shrink = int(fit.get("fontScale")) / 100000 if fit is not None and fit.get(
            "fontScale") else 1.0
    except ValueError:
        shrink = 1.0
    wrap = bp is None or bp.get("wrap") != "none"
    lines = []          # (text, size px, rgb, bold, align)
    for p in body.findall("a:p", NS):
        text = _para_text(p)
        ctx["text"].append(text)
        first = next((r for r in p.findall("a:r", NS) if "".join(
            t.text or "" for t in r.findall("a:t", NS)).strip()), None)
        rpr = first.find("a:rPr", NS) if first is not None else None
        if rpr is None:
            rpr = p.find("a:endParaRPr", NS)
        try:
            pt = int(rpr.get("sz")) / 100 if rpr is not None and rpr.get("sz") else 18.0
        except ValueError:
            pt = 18.0
        size = max(4.0, pt * 12700 * scale * shrink)
        col = colour(rpr.find("a:solidFill", NS), ctx["scheme"]) if rpr is not None else None
        rgb = col[0] if col else tuple(int(ctx["scheme"]["tx1"][i:i + 2], 16) for i in (0, 2, 4))
        bold = rpr is not None and rpr.get("b") in ("1", "true")
        ppr = p.find("a:pPr", NS)
        align = (ppr.get("algn") if ppr is not None else None) or "l"
        if ppr is not None and ppr.find("a:buChar", NS) is not None and text.strip():
            text = "- " + text
        for part in (text.translate(_ASCII).split("\n") or [""]):
            words, cur = part.split(" "), ""
            for wd in words:
                trial = f"{cur} {wd}" if cur else wd
                if wrap and cur and charts.text_width(trial, size) > max(10, x1 - x0):
                    lines.append((cur, size, rgb, bold, align))
                    cur = wd
                else:
                    cur = trial
            lines.append((cur, size, rgb, bold, align))
    height = sum(s * 1.2 for _t, s, *_ in lines)
    anchor = (bp.get("anchor") if bp is not None else None) or "t"
    y = y0 if anchor == "t" else (y1 - height if anchor == "b" else (y0 + y1 - height) / 2)
    for text, size, rgb, bold, align in lines:
        y += size * 1.2
        if not text.strip() or y - size > canvas.h:
            continue
        width = charts.text_width(text, size)
        x = x0 if align in ("l", "just", "dist") else (
            x1 - width if align == "r" else (x0 + x1 - width) / 2)
        canvas.draw_text(x, y - size * 0.25, text, size, rgb, bold)


def _placeholder(ctx, box, label: str) -> None:
    c = ctx["canvas"]
    c.fill_rect(*box, (217, 217, 214))
    pts = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
    c.stroke(pts, 1, (150, 150, 145), closed=True)
    size = max(8.0, min(18.0, (box[3] - box[1]) / 4))
    w = ctx["charts"].text_width(label, size)
    c.draw_text((box[0] + box[2] - w) / 2, (box[1] + box[3] + size * 0.6) / 2, label, size,
                (90, 90, 86), False)


def draw_picture(ctx, pic, place: Place) -> None:
    box = _box(pic.find("p:spPr/a:xfrm", NS), place)
    if box is None:
        return
    blip = pic.find("p:blipFill/a:blip", NS)
    target = ctx["rels"].get(blip.get(f"{_R}embed")) if blip is not None else None
    decoded = None
    if target and ctx["budget"][0] > 0:
        data = ctx["pkg"].data(target[1])
        decoded = decode_png(data) if data else None
        if decoded is not None:
            ctx["budget"][0] -= decoded[0] * decoded[1]
    if decoded is None:
        _placeholder(ctx, box, "picture")
    else:
        ctx["canvas"].picture(decoded, *box)


def draw_frame(ctx, frame, place: Place) -> None:
    box = _box(frame.find("p:xfrm", NS), place)
    if box is None:
        return
    tbl = frame.find("a:graphic/a:graphicData/a:tbl", NS)
    if tbl is None:
        _placeholder(ctx, box, "chart" if frame.find(".//{*}chart") is not None else "object")
        return
    cols = []
    for g in tbl.findall("a:tblGrid/a:gridCol", NS):
        try:
            cols.append(int(g.get("w") or 0) * ctx["scale"])
        except ValueError:
            cols.append(0)
    y = box[1]
    for tr in tbl.findall("a:tr", NS):
        try:
            h = int(tr.get("h") or 0) * ctx["scale"]
        except ValueError:
            h = 0
        x = box[0]
        cells = tr.findall("a:tc", NS)
        heights = []
        for k, tc in enumerate(cells):
            w = cols[k] if k < len(cols) else 0
            cell = (x, y, x + w, y + max(h, 1))
            fill = fill_of(tc.find("a:tcPr", NS), ctx["scheme"])
            if fill is not None:
                ctx["canvas"].fill_rect(*cell, fill[0], fill[1])
            ctx["canvas"].stroke([(cell[0], cell[1]), (cell[2], cell[1]), (cell[2], cell[3]),
                                  (cell[0], cell[3])], 1, (190, 190, 186), closed=True)
            body = tc.find("a:txBody", NS)
            if body is not None:
                draw_text(ctx, body, cell)
            heights.append(h)
            x += w
        y += max(heights or [h])


# ------------------------------------------------------------------ the deck

def _background(pkg, parts, scheme):
    for part in parts:
        root = pkg.xml(part) if part else None
        bg = root.find("p:cSld/p:bg", NS) if root is not None else None
        if bg is None:
            continue
        fill = fill_of(bg.find("p:bgPr", NS), scheme)
        if fill is None and bg.find("p:bgRef", NS) is not None:
            fill = colour(bg.find("p:bgRef", NS), scheme)
        if fill is not None:
            return fill[0]
    return (255, 255, 255)


# Returns: The answer: each slide drawn as out/slide-NN.png at width pixels, with its text.
def render(req: dict) -> dict:
    charts = _charts()
    path, out = str(req.get("path") or ""), str(req.get("out") or "")
    if not path or not out:
        raise Refused("Say which deck and where its pictures go.")
    width = max(160, min(1920, int(req.get("width") or DEFAULT_WIDTH)))
    most = max(1, min(MAX_SLIDES, int(req.get("max_slides") or MAX_SLIDES)))
    pkg = Package(path)
    pres = pkg.xml("ppt/presentation.xml")
    if pres is None:
        raise Refused("It has no ppt/presentation.xml, so it is not a PowerPoint deck.")
    cx, cy = _pair(pres, "p:sldSz", "cx", "cy")
    cx, cy = cx or 12192000, cy or 6858000
    height = max(90, round(width * cy / cx))
    scale = width / cx
    rels = pkg.rels("ppt/presentation.xml")
    order = [rels.get(s.get(f"{_R}id"), ("", ""))[1]
             for s in pres.findall("p:sldIdLst/p:sldId", NS)]
    order = [s for s in order if s in pkg.names]
    Canvas = _canvas_class(charts)
    os.makedirs(out, exist_ok=True)
    slides, budget = [], [MAX_PICTURE_PIXELS * 4]
    for n, part in enumerate(order[:most], 1):
        layout = pkg.related(part, "slideLayout")
        master = pkg.related(layout, "slideMaster") if layout else ""
        scheme = theme_colours(pkg, master)
        canvas = Canvas(width, height)
        canvas.fill_rect(0, 0, width, height, _background(pkg, (part, layout, master), scheme))
        inherited = [r for r in (pkg.xml(layout) if layout else None,
                                 pkg.xml(master) if master else None) if r is not None]
        ctx = {"pkg": pkg, "charts": charts, "canvas": canvas, "scale": scale,
               "scheme": scheme, "text": [], "inherited": inherited, "budget": budget}
        root = pkg.xml(part)
        if root is None:
            continue
        place = Place(scale, scale, 0.0, 0.0)
        if root.get("showMasterSp") not in ("0", "false"):
            for under in (master, layout):
                tree = pkg.xml(under).find("p:cSld/p:spTree", NS) if under and pkg.xml(
                    under) is not None else None
                if tree is not None:
                    ctx["rels"] = pkg.rels(under)
                    draw_tree(ctx, tree, place, skip_placeholders=True)
        ctx["text"] = []
        ctx["rels"] = pkg.rels(part)
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is not None:
            draw_tree(ctx, tree, place, skip_placeholders=False)
        name = f"slide-{n:02d}.png"
        with open(os.path.join(out, name), "wb") as fh:
            fh.write(canvas.png())
        text = "\n".join(t for t in ctx["text"] if t.strip())[:MAX_TEXT]
        slides.append({"n": n, "file": name, "text": text})
    return {"ok": True, "slides": slides, "count": len(order), "width": width,
            "height": height}


def handle(req: dict) -> dict:
    try:
        return render(req)
    except Refused as exc:
        return {"ok": False, "error": str(exc)}
    except MemoryError:
        return {"ok": False, "error": "It needed more memory than its limit."}
    except RecursionError:
        return {"ok": False, "error": "It is nested too deeply to draw."}
    except Exception as exc:  # noqa: BLE001 - an untrusted file may break any reader
        return {"ok": False, "error": f"It could not be drawn ({type(exc).__name__}: "
                                      f"{str(exc)[:300]}).",
                "trace": traceback.format_exc().splitlines()[-4:]}


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    _limit(req.get("limits"))
    sys.setrecursionlimit(5000)
    answer = handle(req)
    sys.stdout.write(RESULT_MARK + json.dumps(answer, default=str) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
