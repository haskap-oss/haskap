# tests/cad/test_cad_criteria_words.py
# Purpose: Checks that Haskap's CAD check reads the natural ways a person states a part's height, width, length, thickness or diameter, and finds the part the words mean.
# Used by: pytest (scripts/run_tests.py collects it).
#
# harness.cad.criteria on its own: the sentences are read (parse) and checked (evaluate) on
# measured facts given here as the CAD driver reports them (bounding box, round edges, holes),
# so no CAD tools run. tests/cad/test_cad_check.py checks the same rules on real geometry.

from __future__ import annotations

import pytest

from harness.cad import criteria

# (sentence, the requirements read: (part, axis, value, tolerance) each).
DIMENSIONS = [
    ("The adapter has a height of 80 mm.", [("adapter", "height", 80.0, 0.01)]),
    ("The adapter has an overall height of 80 mm +/- 0.5.", [("adapter", "height", 80.0, 0.5)]),
    ("The adapter is 80 mm tall.", [("adapter", "height", 80.0, 0.01)]),
    ("The adapter is 80 mm high.", [("adapter", "height", 80.0, 0.01)]),
    ("The adapter measures 80 mm in height.", [("adapter", "height", 80.0, 0.01)]),
    ("The adapter's height is 80 mm.", [("adapter", "height", 80.0, 0.01)]),
    ("The adapter height: 80 mm.", [("adapter", "height", 80.0, 0.01)]),
    ("The height of the adapter is 8 cm.", [("adapter", "height", 80.0, 0.01)]),
    ("Height: 80 mm.", [("", "height", 80.0, 0.01)]),
    ("The overall height is 80 mm.", [("", "height", 80.0, 0.01)]),
    ("It is 80 mm tall.", [("", "height", 80.0, 0.01)]),
    ("The model has a height of 80 mm.", [("", "height", 80.0, 0.01)]),
    ("The plate has a width of 40 mm.", [("plate", "width", 40.0, 0.01)]),
    ("The plate is 40 mm wide.", [("plate", "width", 40.0, 0.01)]),
    ("The plate's length is 120 mm.", [("plate", "length", 120.0, 0.01)]),
    ("The plate is 120 mm long.", [("plate", "length", 120.0, 0.01)]),
    ("The plate has a thickness of 3 mm.", [("plate", "thickness", 3.0, 0.01)]),
    ("The plate is 3 mm thick.", [("plate", "thickness", 3.0, 0.01)]),
    ("The plate must be 3 mm thick.", [("plate", "thickness", 3.0, 0.01)]),
    ("The shaft has a diameter of 10 mm.", [("shaft", "diameter", 10.0, 0.01)]),
    ("The shaft is 10 mm in diameter.", [("shaft", "diameter", 10.0, 0.01)]),
    ("The shaft's diameter is 10 mm.", [("shaft", "diameter", 10.0, 0.01)]),
    ("The shaft is Ø10 mm.", [("shaft", "diameter", 10.0, 0.01)]),
    ("The outlet has an outer diameter of 75 mm.", [("outlet", "diameter", 75.0, 0.01)]),
    ("The pulley has a bore diameter of 8 mm.", [("pulley", "bore", 8.0, 0.01)]),
    ("The pulley has an inner diameter of 8 mm.", [("pulley", "bore", 8.0, 0.01)]),
    ("The lid's length is 64 mm and its width is 44 mm.",
     [("lid", "length", 64.0, 0.01), ("lid", "width", 44.0, 0.01)]),
    ("The base is 30 mm tall and the lid is 3 mm thick.",
     [("base", "height", 30.0, 0.01), ("lid", "thickness", 3.0, 0.01)]),
    # A wall's or a sheet's thickness: the walls of the part named, else of the model (read
    # between opposite faces, never as the part's smallest extent).
    ("The adapter has a wall thickness of 2 mm.", [("adapter", "thickness", 2.0, 0.01)]),
    ("The adapter has a nominal wall thickness of 2 mm +/- 0.1 mm through the transition.",
     [("adapter", "thickness", 2.0, 0.1)]),
    ("The bracket has a uniform sheet thickness of 1.5 mm +/- 0.1 mm.",
     [("bracket", "thickness", 1.5, 0.1)]),
    ("The wall is 2 mm thick.", [("", "thickness", 2.0, 0.01)]),
    ("The walls are 2 mm thick.", []),
    # Qualifiers are never a part's name.
    ("The adapter has an overall axial length of 80 mm +/- 0.1 mm.",
     [("adapter", "length", 80.0, 0.1)]),
    ("The adapter has an inner diameter of 75 mm +/- 0.1 mm at the round outlet.",
     [("adapter", "bore", 75.0, 0.1)]),
]


# Each phrasing of a dimension is read as the same fact, with the part it names ("the", "a",
# "an" and "has a ... of" are never taken for a part's name), the whole model for "it", "the
# model" or no name, and nothing for a wall's thickness.
@pytest.mark.parametrize("said, wanted", DIMENSIONS, ids=[s for s, _ in DIMENSIONS])
def test_a_dimension_is_read_however_it_is_worded(said, wanted):
    got = [(r.part, r.axis, r.values[0], r.tol) for r in criteria.parse(said)
           if r.kind == "dimension"]
    assert got == wanted
    assert all(r.part not in ("a", "an", "the", "has") for r in criteria.parse(said))


ADAPTER = {"bbox": [0, 0, 0, 124, 79, 80], "radii": [2.0, 35.5, 37.5], "holes": [],
           "volume": 54303.0, "valid": True}
SHAFT = {"bbox": [-5, -5, 0, 5, 5, 100], "radii": [5.0], "holes": [], "volume": 7854.0,
         "valid": True}
PULLEY = {"bbox": [-20, -20, 0, 20, 20, 12], "radii": [4.0, 20.0],
          "holes": [{"diameter": 8.0}], "volume": 14000.0, "valid": True}
BOX = {"base": {"bbox": [0, 0, 0, 60, 40, 30], "holes": [], "radii": []},
       "top_lid": {"bbox": [0, 0, 30, 60, 40, 33], "holes": [{"diameter": 6.0}], "radii": [3.0]}}

# Facts as the CAD driver measured two real models a CAD Builder made (synthetic copies of
# their shape): a Z bracket bent from a 1.5 mm sheet, 25 mm wide (its box 58.5 x 25 x 40 mm,
# its minimal oriented box diagonal), with a 4.5 mm hole in each outer leg; and a hollow duct
# adapter lofted from a rectangle to a circle, 80 mm tall, with a 3 mm flange and a round outlet
# 75 mm inside and 79 mm outside (the loft's circles are freeform curves, not circle edges).
Z_SHEET = {"bbox": [0, 0, 0, 58.5, 25, 40], "radii": [1.5, 2.25, 3.0],
           "holes": [{"diameter": 4.5}, {"diameter": 4.5}],
           "walls": [{"thickness": 1.5, "share": 0.920938}, {"thickness": 25.0, "share": 0.056}],
           "loops": [{"diameter": 4.5, "inner": True}],
           "local": {"extents": [24.047639, 25.0, 67.291897], "frame": "oriented"},
           "volume": 3517.36, "valid": True}
LOFTED = {"bbox": [-62, -39.5, 0, 62, 39.5, 80], "radii": [], "holes": [],
          "walls": [{"thickness": 3.0, "share": 0.148273}, {"thickness": 74.0, "share": 0.014}],
          "loops": [{"diameter": 75.0, "inner": True}, {"diameter": 79.0, "inner": False}],
          "local": {"extents": [79.0, 80.0, 124.0], "frame": "oriented"}, "volume": 52000.0,
          "valid": True}
BLOCK = {"bbox": [0, 0, 0, 40, 40, 40], "radii": [3.0, 4.0, 7.0],
         "holes": [{"diameter": 8.0}, {"diameter": 14.0}],
         "walls": [{"thickness": 40.0, "share": 0.468}, {"thickness": 20.0, "share": 0.14}],
         "loops": [{"diameter": 8.0, "inner": True}, {"diameter": 14.0, "inner": True}],
         "volume": 44698.0, "valid": True}

# (sentence, the model as measured, result).
CHECKS = [
    # The check fails a criterion only where it measured the fact with confidence.
    # A bent sheet's thickness is the distance between its opposite faces, never its box's
    # smallest extent; its width read along another axis is for the CAD Reviewer.
    ("The bracket has a uniform sheet thickness of 1.5 mm +/- 0.1 mm.", {"bracket": Z_SHEET},
     "passed"),
    ("The bracket has a uniform sheet thickness of 2 mm.", {"bracket": Z_SHEET}, "failed"),
    ("The bracket is 25 mm thick.", {"bracket": Z_SHEET}, "failed"),
    ("The bracket has a width of 25 mm +/- 0.1 mm.", {"bracket": Z_SHEET}, "passed"),
    ("The bracket has a length of 40 mm.", {"bracket": Z_SHEET}, "to_reviewer"),
    ("The bracket has a length of 70 mm.", {"bracket": Z_SHEET}, "failed"),
    # A lofted outlet's diameters from the rims of its flat end; an axial length, a flange's
    # or a loft's wall thickness are the CAD Reviewer's.
    ("The adapter has an inner diameter of 75 mm +/- 0.1 mm at the round outlet.",
     {"adapter": LOFTED}, "passed"),
    ("The adapter has an outer diameter of 79 mm at the round outlet.", {"adapter": LOFTED},
     "passed"),
    ("The adapter has an inner diameter of 70 mm at the round outlet.", {"adapter": LOFTED},
     "failed"),
    ("The adapter has an overall axial length of 80 mm +/- 0.1 mm.", {"adapter": LOFTED},
     "to_reviewer"),
    ("The integral flange is 3 mm thick +/- 0.1 mm axially.", {"adapter": LOFTED},
     "to_reviewer"),
    ("The adapter has a nominal wall thickness of 2 mm +/- 0.1 mm.", {"adapter": LOFTED},
     "to_reviewer"),
    # Openings of several sizes: which one the words mean is not known.
    ("The corner_block has an inner diameter of 10 mm.", {"corner_block": BLOCK}, "to_reviewer"),
    ("The corner_block has an inner diameter of 8 mm.", {"corner_block": BLOCK}, "passed"),
    # One part, under another name: the part whose name holds the words, or the model's one part.
    ("The adapter has a height of 80 mm.", {"duct_adapter": ADAPTER}, "passed"),
    ("The adapter has a height of 90 mm.", {"duct_adapter": ADAPTER}, "failed"),
    ("The adapter is 124 mm long and its width is 79 mm.", {"duct_adapter": ADAPTER}, "passed"),
    ("The adapter is 124 mm long and its width is 70 mm.", {"duct_adapter": ADAPTER}, "failed"),
    ("It is 80 mm tall.", {"body": ADAPTER}, "passed"),
    ("The duct is 80 mm tall.", {"body": ADAPTER}, "passed"),
    # A feature's name on a one-part model: what does not hold on the whole part is for the
    # CAD Reviewer, never failed.
    ("The flange is 10 mm thick.", {"duct_adapter": ADAPTER}, "to_reviewer"),
    ("The outlet has an outer diameter of 75 mm.", {"duct_adapter": ADAPTER}, "to_reviewer"),
    ("The outlet has an outer diameter of 60 mm.", {"duct_adapter": ADAPTER}, "to_reviewer"),
    # Diameters: round in it (two extents and a round edge), a bore (a hole), neither.
    ("The shaft has a diameter of 10 mm.", {"shaft": SHAFT}, "passed"),
    ("The shaft is 12 mm in diameter.", {"shaft": SHAFT}, "failed"),
    ("The pulley has a bore diameter of 8 mm.", {"pulley": PULLEY}, "passed"),
    ("The pulley has an inner diameter of 10 mm.", {"pulley": PULLEY}, "failed"),
    ("The adapter has an outer diameter of 75 mm.", {"duct_adapter": ADAPTER}, "to_reviewer"),
    # Several parts: a name, the one part holding its words, the whole model, an unknown name.
    ("The base is 30 mm tall.", BOX, "passed"),
    ("The lid is 3 mm thick.", BOX, "passed"),
    ("The lid has 1 hole of diameter 6 mm.", BOX, "passed"),
    ("Height: 33 mm.", BOX, "passed"),
    ("The model measures 60 x 40 x 33 mm.", BOX, "passed"),
    ("The enclosure is 33 mm tall.", BOX, "passed"),
    ("The pin is 3 mm thick.", BOX, "no_result"),
]


# The check measures the part the words mean, on a model of one part or several; a fact of a
# feature a one-part model's name does not name is the CAD Reviewer's, and a wrong size of a
# part the words do name fails.
@pytest.mark.parametrize("said, parts, wanted", CHECKS,
                         ids=[f"{s} [{','.join(p)}]" for s, p, _ in CHECKS])
def test_the_part_the_words_mean_is_measured(said, parts, wanted):
    seen = {"name": "enclosure" if "base" in parts else "assembly", "parts": parts}
    reqs = criteria.parse(said)
    assert reqs, said
    results = [criteria.evaluate(r, seen) for r in reqs]
    got = next((v for v in ("failed", "no_result", "to_reviewer")
                if any(r == v for r, _ in results)), "passed")
    assert got == wanted, results
    if wanted == "to_reviewer":
        assert "CAD Reviewer judges" in results[0][1], results
    if wanted == "no_result":
        assert "no part named 'pin'" in results[0][1] and "base, top_lid" in results[0][1]
