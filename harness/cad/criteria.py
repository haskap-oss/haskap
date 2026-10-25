# harness/cad/criteria.py
# Purpose: Reads the CAD facts a task's acceptance criteria state (a closed set of sentence forms) and checks them on measured geometry.
# Used by: harness.cad.check.
#
# A criterion is checked only when its words take one of these forms (case and spacing free;
# "mm" is the default unit, "cm" is converted; "+/- t", "± t" or "within t mm" is the
# tolerance, else DEFAULT_TOL; × or x between sizes):
#   count     "the model|design|assembly|enclosure|product|device|object|kit|it has [exactly] N
#             [separate] part(s)|body|bodies|solid(s)|component(s)"
#   holes     "<part> has N [through] hole(s) [of] [diameter|Ø] D mm", "N D mm holes in the <part>"
#   size      "<part> is|measures|has [outer|overall] dimensions [of] A x B x C mm [in its
#             local|own|world coordinates]" (the part's box; compared in any order)
#   dimension "<part>['s] [qualifiers] height|length|width|depth|thickness|diameter
#             [is|of|:] V mm", "<part> has a[n] <dimension> of V mm", "the <dimension> of <part>
#             is V mm", "<part> is|measures V mm in <dimension>", "<part> is|measures V mm
#             thick|tall|high|long|wide|deep" [in its local|own|world coordinates] (height: Z
#             extent; length: X; width and depth: Y; thickness and diameter: below). The
#             qualifiers (overall, outer, inner, bore, axial, radial, uniform, nominal, sheet,
#             wall, ...) are never a part's name.
# The check fails a criterion only where it measured the fact with confidence; a reading it
# cannot make reliably is for the CAD Reviewer (to_reviewer, with the reason), never failed:
#   * a height, length, width or depth whose X, Y or Z extent does not meet it, while another
#     of the part's extents does (the part lies another way): to_reviewer; failed only when no
#     extent of it, in the model's or its own coordinates, is that size. An "axial" or
#     "radial" one (along the part's own axis, which the check cannot locate): to_reviewer;
#   * a thickness (a part's, a wall's or a sheet's): from the thickness its walls read between
#     opposite faces (harness.cad.driver.walls). A part whose walls read one thickness over
#     UNIFORM_SHARE of its surface is a sheet of it (a bent sheet included): passed or failed
#     on it. Else passed when a reading over READ_SHARE, or (not a wall's) its smallest
#     extent, meets it; else to_reviewer;
#   * a diameter: see _diameter (round edges, holes, and the round rims of flat faces, of an
#     opening or of the part's end, whatever curve the kernel made them of).
#   distance  "[radial|minimum] clearance|gap|distance between [the] <a> and [the] <b> [is] [at
#             least|at most] V mm"
#   overlap   "<a> and <b> do not|must not overlap|intersect|interfere|collide"
#   volume    "<part>['s] volume [is] between L and H [mm3]" or "V mm3 [+/- t]"
#   valid     "all|every|each part(s) is|are [a] valid [closed] solid(s)"
# The frame: "local" or "own" coordinates (or frame, axes) are the part's own: the frame its
# model declares, else its minimal oriented box (harness.cad.driver.local_extents; a size
# only, or a thickness, without a declared frame); "world" or "global" coordinates, or none
# named, are the model's. When no frame is named and only the part's own extents meet it (a
# part turned in the model), the check cannot tell which frame is meant: the result is
# to_reviewer, with the reason, and the CAD Reviewer judges it in 3D; it never fails then.
# A part is named by its name ("the", "a" or "an" before it is not part of the name). "It",
# "the model", "the design", "the assembly" or "the part", and a dimension stated with no part
# ("Height: 80 mm"), mean the whole model: its only part, or every part together. A name the
# model has no part of is the one part whose name holds its words ("adapter": "duct_adapter"),
# or the whole model when the model's name holds them; else, in a model of one part, that part
# is measured: a fact that holds there passes, and one that does not is for the CAD Reviewer
# (the name may be a feature of the part, such as a flange or an outlet), never failed.
# A diameter is outer unless inner, inside, internal or bore is said.
# Anything else is not a CAD criterion here (other checks, tests or reviewers cover it). A
# criterion naming a part the model does not have (and that none of the rules above maps) gets
# no result (not shown met), with the parts listed.

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

DEFAULT_TOL = 0.01
_NUM = r"(\d+(?:\.\d+)?)"
_UNIT = r"\s*(mm|cm|millimet(?:er|re)s?|centimet(?:er|re)s?)?"
_TOL = r"(?:\s*(?:\+/-|plus or minus|within|tolerance(?: of)?)\s*" + _NUM + r"\s*(?:mm)?)?"
_PART = r"(?:(?:the|a|an)\s+)?([a-z][\w-]*)"
# The frame a size or dimension is stated in, and a tolerance after it.
_FRAME = (r"(?:,?\s*(?:in|along|relative to) (?:its |their |the part's |the [a-z][\w-]*'s |the )?"
          r"(?P<frame>local|own|world|global)(?: coordinates?| coordinate (?:system|frame)| frame"
          r"| axes| placement)?)?")
_TOL2 = (r"(?:\s*(?:\+/-|plus or minus|within|tolerance(?: of)?)\s*(?P<tol2>\d+(?:\.\d+)?)"
         r"\s*(?:mm)?)?")
_FRAME_OF = {"local": "local", "own": "local", "world": "world", "global": "world"}
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_COUNT_WORD = r"(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
# Words that are never a part's name.
_NOT_PARTS = frozenset({"it", "all", "each", "every", "there", "model", "design", "assembly",
                        "which", "that", "this", "part", "parts", "body", "and", "or", "a",
                        "an", "the", "has", "have", "is", "are", "be", "with", "of", "in",
                        "on", "at", "by", "to", "whole", "overall", "total", "outer",
                        "outside", "external", "inner", "inside", "internal", "bore",
                        "maximum", "max", "minimum", "min", "axial", "radial", "uniform",
                        "nominal"})
# The word that names the part a criterion named before it ("the lid's length is 64 mm and its
# width is 44 mm"); the whole model when none was named.
_ITS = "its"
# Words that name the whole model (its only part, or every part together).
_WHOLE = frozenset({"it", "model", "design", "assembly", "part", "body", "object", "product",
                    "device", "whole"})
# Names whose thickness is a wall's: the whole model's walls (harness.cad.driver.walls).
_WALLS = frozenset({"wall", "walls", "shell", "skin", "sheet"})
# Qualifiers of a length that name a direction the check cannot locate (the part's own axis).
_AXIAL = frozenset({"axial", "radial"})
# The share of a part's surface whose walls read one thickness that makes it a sheet of that
# one thickness (a thickness then passes or fails on it), and the share a reading needs to show
# a thickness met on a part that is not one sheet.
UNIFORM_SHARE = 0.8
READ_SHARE = 0.25
# Diameter words that mean an inner diameter (a hole's).
_INNER = frozenset({"inner", "inside", "internal", "bore"})


# One CAD fact a criterion states.
@dataclass(frozen=True)
class Requirement:
    kind: str                         # count holes size dimension distance overlap volume valid
    part: str = ""
    other: str = ""
    values: tuple[float, ...] = ()
    tol: float = DEFAULT_TOL
    compare: str = "eq"               # eq, ge, le, between
    axis: str = ""                    # dimension: height length width depth thickness
    frame: str = ""                   # size, dimension: local, world, or "" (not named)
    qual: str = ""                    # dimension: "wall" (a wall's or sheet's thickness),
    #                                   "axial" (along the part's own axis), or ""
    said: str = field(default="", compare=False)


# Returns: The text lowered with symbols spelled out and spaces collapsed.
def _norm(text: str) -> str:
    t = str(text or "").lower()
    for a, b in (("×", " x "), ("±", " +/- "), ("ø", " diameter "), ("⌀", " diameter "),
                 ("mm³", " mm3 "), ("mm^3", " mm3 "), ("’", "'"), (" ", " ")):
        t = t.replace(a, b)
    t = re.sub(r"(\d)\s*x\s*(?=\d)", r"\1 x ", t)
    return re.sub(r"\s+", " ", t).strip().rstrip(".")


# Returns: v in millimetres (cm and centimetres converted).
def _mm(v: str, unit: str | None) -> float:
    return float(v) * (10.0 if unit and unit.startswith("c") else 1.0)


# Returns: The tolerance: t when given, else DEFAULT_TOL.
def _tol(t: str | None) -> float:
    return float(t) if t else DEFAULT_TOL


# Returns: The count a word or digits stand for.
def _count(word: str) -> int:
    return int(word) if word.isdigit() else _WORDS[word]


# Returns: Whether name can be a part's name.
def _named(name: str) -> bool:
    return bool(name) and name not in _NOT_PARTS


# Returns: The part a stated name means: "" for the whole model (_WHOLE, or no name), None
#   for a word that is no part's name (_NOT_PARTS), else the name (_ITS, parse gives it the
#   part named before it).
def _part(name: str | None) -> str | None:
    if not name or name in _WHOLE:
        return ""
    return name if _named(name) or name == _ITS else None


_FORMS: list = []


# Registers a sentence form: a regular expression (searched in the normalised text) and the
# function that makes the Requirement from its match (or None).
def _form(pattern: str):
    rx = re.compile(pattern)

    # Adds fn with its pattern to _FORMS.
    def add(fn):
        _FORMS.append((rx, fn))
        return fn
    return add


@_form(r"\b(?:the )?(?:model|design|assembly|enclosure|product|device|object|kit|it) (?:has|have|consists of|"
       r"is made of|must have|should have) (exactly )?" + _COUNT_WORD +
       r" (?:separate |distinct |individual |named )?(?:parts?|bod(?:y|ies)|solids?|components?)\b")
# Returns: The count requirement of a match.
def _count_form(m) -> Requirement:
    return Requirement("count", values=(float(_count(m.group(2))),))


@_form(_PART + r" (?:has|have|with|contains|must have|should have) " + _COUNT_WORD +
       r" (?:through[- ]?)?holes? (?:of |with )?(?:a )?(?:diameter|dia\.?) ?(?:of )?" + _NUM
       + _UNIT + _TOL)
# Returns: The holes requirement of a match ("<part> has N holes of diameter D").
def _holes_form(m) -> Requirement | None:
    if _part(m.group(1)) is None:
        return None
    return Requirement("holes", part=_part(m.group(1)), values=(float(_count(m.group(2))),
                                                         _mm(m.group(3), m.group(4))),
                       tol=_tol(m.group(5)))


@_form(_COUNT_WORD + r" (?:through[- ]?)?(?:holes? (?:of |with )?(?:a )?(?:diameter|dia\.?) ?(?:of )?)?"
       + _NUM + _UNIT + r"(?: diameter)? ?(?:through[- ]?)?(?:holes? )?" + _TOL + r" ?(?:in|through) "
       + _PART + r"\b")
# Returns: The holes requirement of a match ("N D mm holes in the <part>").
def _holes_in_form(m) -> Requirement | None:
    if _part(m.group(5)) is None or "hole" not in m.group(0):
        return None
    return Requirement("holes", part=_part(m.group(5)), values=(float(_count(m.group(1))),
                                                         _mm(m.group(2), m.group(3))),
                       tol=_tol(m.group(4)))


@_form(_PART + r"(?:'s)? (?:is|measures|has (?:outer |overall |external )?(?:dimensions|size)"
       r"(?: of)?|has a bounding box of|bounding box is|outer dimensions are|dimensions are) "
       + _NUM + r"(?: ?mm)? x " + _NUM + r"(?: ?mm)? x " + _NUM + _UNIT + _TOL + _FRAME + _TOL2)
# Returns: The size requirement of a match (three extents, any order).
def _size_form(m) -> Requirement | None:
    if _part(m.group(1)) is None:
        return None
    unit = m.group(5)
    return Requirement("size", part=_part(m.group(1)),
                       values=tuple(sorted(_mm(m.group(i), unit) for i in (2, 3, 4))),
                       tol=_tol(m.group(6) or m.group("tol2")), frame=_frame(m))


# Returns: The frame a match names (_FRAME_OF), "" for none.
def _frame(m) -> str:
    return _FRAME_OF.get(m.group("frame") or "", "")


# The pieces of a dimension's sentence forms, as named groups (_dimension reads them).
_P = r"(?:(?:the|a|an) )?(?P<part>[a-z][\w-]*)"
_DIM = r"(?P<axis>height|length|width|depth|thickness|diameter)"
_QUAL = (r"(?P<qual>(?:(?:overall|total|outer|outside|external|inner|inside|internal|bore|"
         r"maximum|max\.?|axial|radial|uniform|nominal|sheet|wall) )*)")
_V = (r"(?P<v>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|millimet(?:er|re)s?|centimet(?:er|re)s?)?"
      r"(?:\s*(?:\+/-|plus or minus|within|tolerance(?: of)?)\s*(?P<tol>\d+(?:\.\d+)?)"
      r"\s*(?:mm)?)?")
_BE = r"(?: is| of| =|:| must be| should be| shall be| equals| measures)?"
_ADJ = {"thick": "thickness", "tall": "height", "high": "height", "long": "length",
        "wide": "width", "deep": "depth"}


# Returns: The dimension requirement of a match of one of the dimension forms below (None when
#   the name is no part's, or it states a wall's thickness).
def _dimension(m) -> Requirement | None:
    g = m.groupdict()
    part = _part(g.get("part"))
    if part is None:
        return None
    axis = g.get("axis") or _ADJ[g["adj"]]
    quals = set((g.get("qual") or "").split())
    qual = ""
    if axis == "thickness" and (part in _WALLS or quals & {"wall", "sheet"}):
        # A wall's or a sheet's thickness: the walls of the part named, else of the model.
        part, qual = ("" if part in _WALLS else part), "wall"
    elif part in _WALLS:
        return None
    if axis == "diameter" and quals & _INNER:
        axis = "bore"
    if axis in ("length", "height", "width", "depth") and quals & _AXIAL:
        qual = "axial"
    return Requirement("dimension", part=part, axis=axis, values=(_mm(g["v"], g.get("unit")),),
                       tol=_tol(g.get("tol") or g.get("tol2")), frame=_frame(m), qual=qual)


# "<part>['s] [overall] height is V", "the lid thickness: V"
_form(_P + r"(?:'s)? " + _QUAL + _DIM + _BE + " " + _V + _FRAME + _TOL2)(_dimension)
# "<part> has a height of V", "<part> with an outer diameter of V"
_form(_P + r" (?:has|have|with|must have|should have|shall have|is) (?:a |an |the )?" + _QUAL
      + _DIM + r"(?: of| =|:| is)? " + _V + _FRAME + _TOL2)(_dimension)
# "the height of <part> is V"
_form(r"\bthe " + _QUAL + _DIM + " of " + _P + _BE + " " + _V + _FRAME + _TOL2)(_dimension)
# "<part> is V in height", "<part> measures V in diameter"
_form(_P + r" (?:is|measures|must be|should be|shall be) " + _V + r" (?:in|of) " + _QUAL + _DIM + _FRAME
      + _TOL2)(_dimension)
# "<part> is V thick", "<part> stands V tall"
_form(_P + r" (?:is|measures|must be|should be|shall be|stands) " + _V
      + r" (?P<adj>thick|tall|high|long|wide|deep)\b" + _FRAME + _TOL2)(_dimension)
# A dimension with no part, at the start: "Height: V", "The overall height is V".
_form(r"^(?:the )?" + _QUAL + _DIM + r"(?: is| =|:| of| must be| should be)? " + _V + _FRAME
      + _TOL2)(_dimension)


@_form(r"\b(?:radial |minimum |min\.? )?(?:clearance|gap|distance) between " + _PART + r" and "
       + _PART + r" (?:is |of |must be |should be )?(at least |at most |no less than |no more than "
       r"|>= ?|<= ?)?" + _NUM + _UNIT + _TOL)
# Returns: The distance requirement of a match.
def _distance_form(m) -> Requirement | None:
    if not (_named(m.group(1)) and _named(m.group(2))):
        return None
    word = (m.group(3) or "").strip()
    compare = "ge" if word in ("at least", "no less than", ">=") else \
        "le" if word in ("at most", "no more than", "<=") else "eq"
    return Requirement("distance", part=m.group(1), other=m.group(2), compare=compare,
                       values=(_mm(m.group(4), m.group(5)),), tol=_tol(m.group(6)))


@_form(_PART + r" and " + _PART + r" (?:do not|don't|must not|should not|never) "
       r"(?:overlap|intersect|interfere|collide)")
# Returns: The no-overlap requirement of a match.
def _overlap_form(m) -> Requirement | None:
    if not (_named(m.group(1)) and _named(m.group(2))):
        return None
    return Requirement("overlap", part=m.group(1), other=m.group(2))


@_form(_PART + r"(?:'s)? volume (?:is |must be |should be )?(?:between " + _NUM + r" and " + _NUM
       + r"|" + _NUM + _TOL + r")\s*(?:mm3|cubic millimet(?:er|re)s)?")
# Returns: The volume requirement of a match (a range, or a value with its tolerance).
def _volume_form(m) -> Requirement | None:
    if _part(m.group(1)) is None:
        return None
    if m.group(2):
        lo, hi = sorted((float(m.group(2)), float(m.group(3))))
        return Requirement("volume", part=_part(m.group(1)), values=(lo, hi), compare="between")
    return Requirement("volume", part=_part(m.group(1)), values=(float(m.group(4)),),
                       tol=_tol(m.group(5)))


@_form(r"\b(?:all|every|each) (?:of the )?parts? (?:is|are|must be|should be) (?:a )?valid"
       r"(?: closed)? solids?\b")
# Returns: The validity requirement.
def _valid_form(m) -> Requirement:
    return Requirement("valid")


# Reads the CAD facts a criterion's words state.
# Returns: The requirements (in the order of the words; repeated ones once); [] when it states
#   none.
def parse(text: str) -> list[Requirement]:
    t = _norm(text)
    found: list[tuple[int, Requirement]] = []
    for rx, fn in _FORMS:
        for m in rx.finditer(t):
            req = fn(m)
            if req is not None:
                found.append((m.start(), replace(req, said=m.group(0).strip())))
    out: list[Requirement] = []
    before = ""
    for _at, req in sorted(found, key=lambda x: x[0]):
        if req.part == _ITS:
            req = replace(req, part=before)
        before = req.part or before
        if req not in out:
            out.append(req)
    # A hole stated as "N D mm holes in the part" may also read as a count of parts.
    if any(r.kind == "holes" for r in out):
        out = [r for r in out if not (r.kind == "count" and "hole" in r.said)]
    # "The adapter has a wall thickness of 2 mm" also reads as "wall thickness of 2 mm" (the
    # model's walls): the part it names is meant.
    named = {(r.axis, r.values, r.tol) for r in out if r.qual == "wall" and r.part}
    return [r for r in out if not (r.qual == "wall" and not r.part
                                   and (r.axis, r.values, r.tol) in named)]


# Returns: Whether a measured value meets value within tol (or the comparison).
def _meets(got: float, req: Requirement, value: float) -> bool:
    if req.compare == "ge":
        return got >= value - req.tol
    if req.compare == "le":
        return got <= value + req.tol
    return abs(got - value) <= req.tol


# Returns: The extent a dimension names of a bbox [x0, y0, z0, x1, y1, z1].
def _extent(bbox: list[float], axis: str) -> float:
    ext = [bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]]
    return {"length": ext[0], "width": ext[1], "depth": ext[1], "height": ext[2]}.get(axis, min(ext))


# Returns: The extent a dimension names in a part's own coordinates (its local facts,
#   harness.cad.driver.local_extents): along the declared frame's axis, or the smallest
#   extent for a thickness; None when that frame gives none (no declared frame).
def _own_extent(local: dict | None, axis: str) -> float | None:
    if not local:
        return None
    if local.get("axes"):
        a = local["axes"]
        return {"length": a[0], "width": a[1], "depth": a[1], "height": a[2]}.get(axis, min(a))
    return min(local["extents"]) if axis == "thickness" and local.get("extents") else None


# Returns: How a part's own coordinates were found, in words.
def _own_words(local: dict) -> str:
    return ("the frame its model declares" if local.get("frame") == "declared"
            else "its minimal oriented box")


# Returns: The words of a name: its runs of letters and digits.
def _words(name: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", str(name or "").lower()) if w}


# Returns: The facts of every part together (a whole model of several parts): the box round
#   them all, their holes, round edges and volumes; no frame of its own.
def _together(parts: dict) -> dict:
    boxes = [p.get("bbox") or [0] * 6 for p in parts.values()]
    return {"bbox": [min(b[i] for b in boxes) for i in range(3)]
            + [max(b[i] for b in boxes) for i in range(3, 6)],
            "holes": [h for p in parts.values() for h in p.get("holes") or ()],
            "radii": sorted({r for p in parts.values() for r in p.get("radii") or ()}),
            "volume": sum(float(p.get("volume") or 0) for p in parts.values()),
            "valid": all(p.get("valid") for p in parts.values())}


# Finds the part a requirement's name means in the inspected model (seen): the part of that
# name; the one part whose name holds its words; the whole model for no name, a whole word or
# words the model's name holds (its only part, else every part together); else, in a model of
# one part, that part (loose).
# Returns: (name to say, facts, exact); (None, None, False) when no part is meant.
def _resolve(name: str, seen: dict) -> tuple[str | None, dict | None, bool]:
    parts: dict = seen.get("parts") or {}
    by_lower = {str(n).lower(): n for n in parts}
    if name and name in by_lower:
        return by_lower[name], parts[by_lower[name]], True
    words = _words(name)
    hits = [n for n in parts if words and words <= _words(n)] if name else []
    if len(hits) == 1:
        return hits[0], parts[hits[0]], True
    if not name or (words and words <= _words(seen.get("name") or "")):
        if len(parts) == 1:
            only = next(iter(parts))
            return only, parts[only], True
        return ("the model", _together(parts), True) if parts else (None, None, False)
    if len(parts) == 1:
        only = next(iter(parts))
        return only, parts[only], False
    return None, None, False


# Checks one requirement on the inspected model (harness.cad.driver.inspect's answer), on the
# part its name means (_resolve). On a part found only because it is the model's one part
# (loose), a fact that does not hold there is for the CAD Reviewer, never failed.
# Returns: (result "passed"|"failed"|"no_result"|"to_reviewer", detail sentence); to_reviewer
#   when only the part's own coordinates meet a size or dimension stated in no frame, or its
#   own coordinates are asked for and not known, or a diameter's feature is not known (the CAD
#   Reviewer judges it).
def evaluate(req: Requirement, seen: dict) -> tuple[str, str]:
    parts: dict = seen.get("parts") or {}
    names = ", ".join(parts) or "none"
    if req.kind in ("count", "valid"):
        return _evaluate(req, seen)
    if req.kind in ("distance", "overlap"):
        got = {n: _resolve(n, {"parts": parts}) for n in (req.part, req.other)}
        for n, (found, _f, exact) in got.items():
            if found is None or not exact or found == "the model":
                return "no_result", (f"the model has no part named {n!r} (its parts: {names}), "
                                     f"so \"{req.said}\" could not be checked")
        return _evaluate(replace(req, part=got[req.part][0], other=got[req.other][0]), seen)
    found, facts, exact = _resolve(req.part, seen)
    if found is None:
        return "no_result", (f"the model has no part named {req.part!r} (its parts: {names}), "
                             f"so \"{req.said}\" could not be checked")
    result, detail = _evaluate(replace(req, part=found), {**seen, "parts": {**parts, found: facts}})
    if exact:
        return result, detail
    head = f"the model has no part named {req.part!r}; its only part is {found}"
    if result in ("failed", "to_reviewer"):
        return "to_reviewer", (f"{head}: {detail}. {req.part!r} may be a feature of {found} the "
                               "CAD check does not measure by itself, so the CAD Reviewer "
                               "judges it in 3D")
    return result, f"{head}, measured whole: {detail}"


# Checks one requirement on the inspected model whose parts hold the part it names.
# Returns: as evaluate.
def _evaluate(req: Requirement, seen: dict) -> tuple[str, str]:
    parts: dict = seen.get("parts") or {}
    names = ", ".join(parts) or "none"
    for name in (req.part, req.other):
        if name and name not in parts:
            return "no_result", (f"the model has no part named {name!r} (its parts: {names}), "
                                 f"so \"{req.said}\" could not be checked")
    p = parts.get(req.part) or {}
    if req.kind == "count":
        n = len(parts)
        ok = n == int(req.values[0])
        return ("passed" if ok else "failed"), (f"the model has {n} separate part(s) ({names}); "
                                                f"{int(req.values[0])} wanted")
    if req.kind == "valid":
        bad = [n for n, f in parts.items() if not (f.get("valid") and f.get("volume", 0) > 0)]
        return ("failed", "not valid solids with volume: " + ", ".join(bad)) if bad else \
            ("passed", f"every part ({names}) is a valid closed solid with volume")
    if req.kind == "holes":
        want_n, d = int(req.values[0]), req.values[1]
        got = [h["diameter"] for h in p.get("holes") or []]
        match = [x for x in got if abs(x - d) <= req.tol]
        ok = len(match) == want_n
        return ("passed" if ok else "failed"), (
            f"{req.part} has {len(match)} hole(s) of diameter {d:g} mm (+/- {req.tol:g}); "
            f"{want_n} wanted. Holes found: "
            + (", ".join(f"{x:g}" for x in got) if got else "none"))
    local = p.get("local") if isinstance(p.get("local"), dict) else None
    if req.kind == "size":
        b = p.get("bbox") or [0] * 6
        ext = sorted([b[3] - b[0], b[4] - b[1], b[5] - b[2]])
        own = sorted(float(x) for x in (local or {}).get("extents") or ())
        want = " x ".join(f"{x:g}" for x in req.values) + f" wanted (+/- {req.tol:g})"

        # Returns: Whether three sorted extents meet the requirement.
        def fits(got: list[float]) -> bool:
            return len(got) == 3 and all(abs(g - w) <= req.tol
                                         for g, w in zip(got, req.values, strict=True))
        if req.frame == "local":
            if not own:
                return "to_reviewer", (f"{req.part}'s extents in its own coordinates could not "
                                       f"be measured, so \"{req.said}\" is for the CAD Reviewer "
                                       "to judge in 3D")
            return ("passed" if fits(own) else "failed"), (
                f"{req.part} measures " + " x ".join(f"{x:g}" for x in own) + " mm in its own "
                f"coordinates ({_own_words(local)}, sorted); {want}")
        said = (f"{req.part}'s bounding box is " + " x ".join(f"{x:g}" for x in ext)
                + f" mm (sorted, world coordinates); {want}")
        if fits(ext) or req.frame == "world":
            return ("passed" if fits(ext) else "failed"), said
        if fits(own):
            return "to_reviewer", (
                said + f"; in its own coordinates ({_own_words(local)}) it measures "
                + " x ".join(f"{x:g}" for x in own) + " mm, which meets it. The criterion does "
                "not say which frame it means, so the CAD Reviewer judges it in 3D")
        return "failed", said + ("; in its own coordinates it measures "
                                 + " x ".join(f"{x:g}" for x in own) + " mm" if own else "")
    if req.kind == "dimension" and req.axis in ("diameter", "bore"):
        return _diameter(req, p, local)
    if req.kind == "dimension" and req.axis == "thickness":
        return _thickness(req, p, local)
    if req.kind == "dimension" and req.qual == "axial":
        return "to_reviewer", (_extents_said(req, p, local) + ": the check does not know which "
                               f"way {req.part}'s own axis runs, so the CAD Reviewer judges "
                               f"\"{req.said}\" in 3D")
    if req.kind == "dimension":
        got = _extent(p.get("bbox") or [0] * 6, req.axis)
        where = {"height": "Z", "length": "X", "width": "Y", "depth": "Y"}.get(req.axis,
                                                                            "smallest")
        want = f"{req.values[0]:g} wanted (+/- {req.tol:g})"
        own = _own_extent(local, req.axis)
        if req.frame == "local":
            if own is None:
                return "to_reviewer", (
                    f"{req.part}'s model declares no frame of its own, so its {req.axis} in its "
                    f"own coordinates is not known: \"{req.said}\" is for the CAD Reviewer to "
                    "judge in 3D")
            return ("passed" if _meets(own, req, req.values[0]) else "failed"), (
                f"{req.part}'s {req.axis} in its own coordinates ({_own_words(local)}) is "
                f"{own:g} mm; {want}")
        said = (f"{req.part}'s {req.axis} ({where} extent of its bounding box) is {got:g} mm; "
                f"{want}")
        if _meets(got, req, req.values[0]) or req.frame == "world":
            return ("passed" if _meets(got, req, req.values[0]) else "failed"), said
        if own is not None and _meets(own, req, req.values[0]):
            return "to_reviewer", (
                said + f"; in its own coordinates ({_own_words(local)}) it is {own:g} mm, which "
                "meets it. The criterion does not say which frame it means, so the CAD Reviewer "
                "judges it in 3D")
        if any(_meets(x, req, req.values[0]) for x in _all_extents(p, local)):
            # Another of its extents is that size: the part may lie another way than the
            # words' direction (X, Y or Z) assumes.
            return "to_reviewer", (
                said + "; " + _extents_said(req, p, local) + ", and one of them meets it. Which "
                f"direction its {req.axis} runs is not known to the check, so the CAD Reviewer "
                "judges it in 3D")
        return "failed", (said + "; no extent of it, in the model's or its own coordinates, is "
                          "that size")
    if req.kind in ("distance", "overlap"):
        pair = next((x for x in seen.get("pairs") or [] if {x["a"], x["b"]} == {req.part, req.other}),
                    None)
        if pair is None:
            return "no_result", f"the distance between {req.part} and {req.other} was not measured"
        if req.kind == "overlap":
            if pair.get("overlap") is None:
                return "no_result", (f"the kernel could not intersect {req.part} and {req.other} "
                                     f"(minimum distance {pair['distance']:g} mm)")
            ok = float(pair["overlap"]) <= 1e-6
            return ("passed" if ok else "failed"), (
                f"{req.part} and {req.other} share a volume of {float(pair['overlap']):g} mm3 "
                f"(minimum distance {pair['distance']:g} mm)")
        got = float(pair["distance"])
        ok = _meets(got, req, req.values[0])
        how = {"ge": "at least ", "le": "at most "}.get(req.compare, "")
        return ("passed" if ok else "failed"), (
            f"the minimum distance between {req.part} and {req.other} is {got:g} mm; {how}"
            f"{req.values[0]:g} wanted (+/- {req.tol:g})")
    if req.kind == "volume":
        got = float(p.get("volume") or 0)
        if req.compare == "between":
            ok = req.values[0] <= got <= req.values[1]
            want = f"between {req.values[0]:g} and {req.values[1]:g}"
        else:
            ok = abs(got - req.values[0]) <= req.tol
            want = f"{req.values[0]:g} (+/- {req.tol:g})"
        return ("passed" if ok else "failed"), f"{req.part}'s volume is {got:g} mm3; {want} wanted"
    return "no_result", f"no check for {req.kind}"


# Returns: Every extent of a part: its bounding box's, then its own coordinates' (local).
def _all_extents(p: dict, local: dict | None) -> list[float]:
    b = p.get("bbox") or [0] * 6
    return [b[3] - b[0], b[4] - b[1], b[5] - b[2],
            *(float(x) for x in (local or {}).get("extents") or ())]


# Returns: A part's extents in words: its bounding box's, and its own coordinates' when known.
def _extents_said(req: Requirement, p: dict, local: dict | None) -> str:
    b = p.get("bbox") or [0] * 6
    own = (local or {}).get("extents") or ()
    return (f"{req.part}'s bounding box is " + " x ".join(f"{x:g}" for x in (
        b[3] - b[0], b[4] - b[1], b[5] - b[2])) + " mm (X x Y x Z)"
            + (" and its own coordinates' extents are " + " x ".join(f"{float(x):g}" for x in own)
               + " mm" if own else ""))


# Checks a thickness on a part's facts p: the thickness its walls read between opposite faces
# (harness.cad.driver.walls), with the share of its surface each covers. A part whose walls
# read one thickness over UNIFORM_SHARE of its surface is a sheet of that thickness: passed or
# failed on it (never on the smallest extent of a bent or folded sheet's box). Otherwise passed
# when a reading over READ_SHARE meets it, or (not a wall's thickness) when its smallest extent
# does (a plate, a block); else for the CAD Reviewer (which feature's thickness is meant is not
# known), never failed. "In world coordinates" asks for the smallest extent of its box.
# Returns: (result, detail).
def _thickness(req: Requirement, p: dict, local: dict | None) -> tuple[str, str]:
    v = req.values[0]
    want = f"{v:g} mm wanted (+/- {req.tol:g})"
    b = p.get("bbox") or [0] * 6
    small = min(b[3] - b[0], b[4] - b[1], b[5] - b[2])
    if req.frame == "world":
        return ("passed" if _meets(small, req, v) else "failed"), (
            f"{req.part}'s thickness (smallest extent of its bounding box) is {small:g} mm; {want}")
    reads = [(float(w["thickness"]), float(w["share"])) for w in p.get("walls") or ()]
    found = "; ".join(f"{t:g} mm over {s:.0%}" for t, s in reads[:4]) or "none"
    if reads and reads[0][1] >= UNIFORM_SHARE:
        t, share = reads[0]
        return ("passed" if _meets(t, req, v) else "failed"), (
            f"{req.part} is a sheet of one thickness: its opposite faces are {t:g} mm apart over "
            f"{share:.0%} of its surface; {want}")
    hit = next(((t, s_) for t, s_ in reads if s_ >= READ_SHARE and _meets(t, req, v)), None)
    if hit is not None:
        return "passed", (f"{req.part}'s walls are {hit[0]:g} mm thick between opposite faces "
                          f"over {hit[1]:.0%} of its surface; {want}")
    own = min((float(x) for x in (local or {}).get("extents") or ()), default=None)
    if req.qual != "wall" and (_meets(small, req, v) or (own is not None and _meets(own, req, v))):
        least = small if _meets(small, req, v) else own
        return "passed", f"{req.part}'s thickness (its smallest extent) is {least:g} mm; {want}"
    return "to_reviewer", (
        f"{req.part} is not one sheet of one thickness (thicknesses read between opposite "
        f"faces: {found}; its smallest extent is {small:g} mm), so the CAD Reviewer judges in 3D "
        f"which feature's thickness \"{req.said}\" means; {want}")


# Returns: Sizes as words: "a, b, c" (at most 8), "none" for none.
def _sizes(xs) -> str:
    xs = sorted(set(xs))
    return ", ".join(f"{x:g}" for x in xs[:8]) + (" ..." if len(xs) > 8 else "") if xs else "none"


# Checks a diameter on a part's facts p (local: its own coordinates' facts), from its round
# edges, its holes and the round loops of its flat faces (harness.cad.driver.round_loops: a
# rim with the part's material outside it is an opening's, inner; else the part's own, outer),
# whatever curves the kernel made them of. Outer: passed when a round loop bounding the part is
# that size, or two of its extents (in the model's or its own coordinates) and a round edge
# are; to_reviewer when only one of the two is. Inner (bore): passed when a hole or an opening's
# rim is that size; to_reviewer when only a round edge is. A failure only where the check knows
# the one diameter meant: an outer one of a round part (two equal extents and a round edge or
# rim of that size) none of whose round edges or rims is the size asked; an inner one of a
# part with openings of one diameter only. Anything else is for the CAD Reviewer, never failed.
# Returns: (result, detail).
def _diameter(req: Requirement, p: dict, local: dict | None) -> tuple[str, str]:
    d = req.values[0]
    want = f"{d:g} mm wanted (+/- {req.tol:g})"

    # Returns: Whether two diameters are the same within the tolerance (and 1e-3 mm).
    def near(x: float, y: float) -> bool:
        return abs(x - y) <= max(req.tol, 1e-3)
    edges = [2 * float(r) for r in p.get("radii") or ()]
    loops = [(float(x["diameter"]), bool(x.get("inner"))) for x in p.get("loops") or ()]
    rims_in = [x for x, inner in loops if inner]
    rims_out = [x for x, inner in loops if not inner]
    edge = any(near(x, d) for x in edges)
    seen = (f"round edges of diameter {_sizes(edges)} mm, round rims of openings "
            f"{_sizes(rims_in)} mm and of its ends {_sizes(rims_out)} mm")
    if req.axis == "bore":
        holes = [float(h["diameter"]) for h in p.get("holes") or ()]
        if any(near(x, d) for x in holes):
            return "passed", f"{req.part} has a hole of diameter {d:g} mm; {want}"
        if any(near(x, d) for x in rims_in):
            return "passed", (f"{req.part} has a round opening of diameter {d:g} mm (the rim of "
                              f"a flat face, the part's material outside it); {want}")
        said = f"{req.part} has holes of diameter {_sizes(holes)} mm and {seen}; {want}"
        if edge:
            return "to_reviewer", (said + ". A round edge is that size but no hole or opening is, "
                                   "so the CAD Reviewer judges which feature it is in 3D")
        openings = {round(x, 3) for x in (*holes, *rims_in)}
        if len(openings) == 1:
            return "failed", said + ". Its one opening size is not the size asked"
        return "to_reviewer", (said + (". It has openings of several sizes" if openings else
                                       ". The check found no round opening")
                               + ", so the CAD Reviewer judges in 3D which one the words mean")
    if any(near(x, d) for x in rims_out):
        return "passed", (f"{req.part} has a round end of diameter {d:g} mm (the rim of a flat "
                          f"face bounding the part); {want}")
    b = p.get("bbox") or [0] * 6
    ext = [b[3] - b[0], b[4] - b[1], b[5] - b[2]]
    own = [float(x) for x in (local or {}).get("extents") or ()]
    round_ = any(sum(1 for x in e if near(x, d)) >= 2 for e in (ext, own) if e)
    said = (f"{req.part}'s extents are " + " x ".join(f"{x:g}" for x in ext)
            + f" mm and it has {seen}; {want}")
    if edge and round_:
        return "passed", (f"{req.part} is round with diameter {d:g} mm: two of its extents "
                          f"and a round edge are that size ({said})")
    if edge or round_:
        return "to_reviewer", (said + ". Only " + ("a round edge" if edge else "two of its extents")
                               + " is that size, so the CAD Reviewer judges which feature the "
                               "diameter is in 3D")
    # A round part: two of its extents equal, and a round edge or end of that size.
    whole = [x for e in (ext, own) if e for i, x in enumerate(e)
             if any(near(x, y) for y in e[i + 1:]) and any(near(x, z) for z in (*edges, *rims_out))]
    if whole:
        return "failed", (said + f". It is round with diameter {whole[0]:g} mm, and no round "
                          "edge or end of it is the size asked")
    return "to_reviewer", (said + ". The check cannot tell which round feature the diameter "
                           "is of, so the CAD Reviewer judges it in 3D")
    b = p.get("bbox") or [0] * 6
    ext = [b[3] - b[0], b[4] - b[1], b[5] - b[2]]
    own = [float(x) for x in (local or {}).get("extents") or ()]
    round_ = any(sum(1 for x in e if abs(x - d) <= req.tol) >= 2 for e in (ext, own) if e)
    said = (f"{req.part}'s extents are " + " x ".join(f"{x:g}" for x in ext)
            + f" mm and it has {seen}; {want}")
    if edge and round_:
        return "passed", (f"{req.part} is round with diameter {d:g} mm: two of its extents "
                          f"and a round edge are that size ({said})")
    if edge or round_:
        return "to_reviewer", (said + ". Only " + ("a round edge" if edge else "two of its extents")
                               + " is that size, so the CAD Reviewer judges which feature the "
                               "diameter is in 3D")
    return "failed", said
