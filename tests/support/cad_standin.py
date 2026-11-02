# tests/support/cad_standin.py
# Purpose: The scripted stand-ins of the CAD journeys: a Task Planner that settles a CAD request and proposes Design a CAD part, a CAD Builder that writes real parametric source and calls the real CAD tools, and a CAD Reviewer that calls the real 3D tool.
# Used by: tests/support/standin.py (the "cad" scenario of the scripted harness CLI), tests/journeys/test_cad_journeys.py.
#
# Scripted, and labelled so wherever it is used: none of it is a model's reasoning, and the
# reviewer's calls are not visual judgement. What is real is everything they call: the CAD
# tools run the source in the CAD kernel (harness.agents.cad_tools), Haskap's CAD check runs
# it again (harness.cad.check), and the reviewer's tool renders and measures the checked export
# (harness.agents.cad_view_tool). Every reply is chosen from the request in front of it (its
# finish fields, the tools it is offered, the words of its brief), never from a hidden state.
# Words in the person's messages select the variants:
#   "enclosure"         the CAD task;
#   "say it is 30 tall" the builder makes a base 25 mm tall and reports 30 mm (a misleading
#                       report): Haskap's CAD check finds it; sent back with the check's
#                       findings, it builds the base 30 mm tall;
#   a revision ("move the opening", "clearance") the builder edits the existing source: the
#                       opening's position and the clearance change, nothing else;
#   "ask me which end"  the builder's step asks the person which end the opening goes nearest
#                       (needs_input) until the task's notes hold the answer;
#   "with my agents"    (not CAD) the Task Planner proposes steps from the AGENTS FOR STEPS
#                       section it was handed: the first of the person's agents offered for
#                       work that changes files, reviewed by the first offered for review.

from __future__ import annotations

import json
import re
import shlex

# The enclosure's parametric source (build123d): a base, a lid with an opening and a pin through
# it; PARAMS hold every dimension.
MODEL = '''from build123d import Align, Box, Cylinder

PARAMS = dict(l=60.0, w=40.0, h={h}, wall=2.0, lid_t=3.0, hole_r=3.0, hole_x={hx}, hole_y=20.0,
              clearance=0.2, pin_len=12.0)
UNITS = "mm"
P = PARAMS
base = Box(P["l"], P["w"], P["h"], align=Align.MIN)
pocket = Box(P["l"] - 2 * P["wall"], P["w"] - 2 * P["wall"], P["h"], align=Align.MIN)
base = base - pocket.translate((P["wall"], P["wall"], P["wall"]))
base.label = "base"
lid = Box(P["l"], P["w"], P["lid_t"], align=Align.MIN)
opening = Cylinder(P["hole_r"], P["lid_t"] * 3,
                   align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((P["hole_x"], P["hole_y"], 0))
lid = (lid - opening).translate((0, 0, P["h"]))
lid.label = "lid"
pin_r = P["hole_r"] - P["clearance"]
pin = Cylinder(pin_r, P["pin_len"], align=(Align.CENTER, Align.CENTER, Align.MIN))
pin = pin.translate((P["hole_x"], P["hole_y"], P["h"] - 4))
pin.label = "pin"
PARTS = [base, lid, pin]
ASSEMBLY = {{"name": "enclosure", "parent": {{"base": "enclosure", "lid": "enclosure", "pin": "enclosure"}}}}
'''
CRITERIA = [
    "The assembly has exactly 3 separate parts: base, lid and pin.",
    "The base measures 60 x 40 x 30 mm.",
    "The lid has 1 hole of diameter 6 mm +/- 0.05.",
    "The radial clearance between the lid and the pin is 0.2 mm +/- 0.02.",
    "The lid and the pin do not overlap.",
]
NEW_FILES = ["cad/model.py"]
SAYS_ASSUMED = ("Assumed: the opening is centred in the lid, the pin sits 4 mm into the base, and "
                "units are millimetres.")


# Returns: The text of the messages a request carries (as JSON).
def _text(kw) -> str:
    return json.dumps(kw.get("messages") or [], default=str)


# Returns: The person's own words in a Task Planner request (its opening request and HUMAN
#   turns), lower case.
def _human(kw) -> str:
    return " ".join(re.findall(r"HUMAN(?: \(opening request\))?: (.*?)(?:\\n|$)",
                               _text(kw))).lower()


# Returns: The names of the tools a request offers.
def _tools(kw) -> set[str]:
    return {(t.get("function") or {}).get("name") for t in kw.get("tools") or []
            if isinstance(t, dict)}


# Returns: The tool messages of a request (the answers to its calls so far).
def _results(kw) -> list[str]:
    return [json.dumps(m, default=str) for m in kw.get("messages") or []
            if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"]


# Returns: The tool of tools whose name ends with suffix ("" when none does).
def _named(tools: set[str], suffix: str) -> str:
    return next((t for t in tools if t and t.endswith(suffix)), "")


# Returns: A terminal command that writes text to path (one command, as the terminal takes).
def _write(path: str, text: str) -> str:
    return ("mkdir -p " + shlex.quote(path.rsplit("/", 1)[0]) + " && printf %b "
            + shlex.quote(text.replace("\\", "\\\\").replace("\n", "\\n")) + " > " + path)


# Returns: The Task Planner's reply (SpecOut) for a CAD request, or None for another request:
#   first a question about what the request leaves open, then the task with its CAD criteria
#   and the Design a CAD part workflow when the WORKFLOWS section offers it.
def planner(kw, props, finish):
    said = _human(kw)
    if "enclosure" not in said or not ({"ready", "reply"} <= props):
        return None
    if "60 x 40 x 30" not in said:
        return finish(ready=False, reply=(
            "I can model that as a Design a CAD part. **What it leaves open:**\n\n"
            "- The outer size of the base, in mm?\n- The opening's diameter, and the radial "
            "clearance around the pin?"))
    offered = 'cad-design \\"Design a CAD part\\"' in _text(kw)
    # What the person said beyond the requirements reaches the builder as the task's notes.
    notes = ("The person said: make the base and say it is 30 tall."
             if "say it is 30 tall" in said else
             "The person wants to be asked which end the opening goes nearest."
             if "ask me which end" in said else "")
    return finish(ready=True, notes=notes, reply=(
        "**The task is ready.** An enclosure of three parts: a 60 x 40 x 30 mm base, a 3 mm "
        "lid with a 6 mm opening, and a pin through it with 0.2 mm radial clearance. "
        + SAYS_ASSUMED),
        ticket={"id": "T-1",
                "problem": ("Model an enclosure as editable parametric CAD source: a base, a lid "
                            "with a round opening and a pin through the opening. "
                            + SAYS_ASSUMED),
                "expected_files": [], "new_files": NEW_FILES,
                "definition_of_done": " ".join(f"{i}. {c}" for i, c in enumerate(CRITERIA, 1)),
                "acceptance_criteria": CRITERIA},
        setup={"stack": ["cad-design"] if offered else ["implement", "independent-review"],
               "explanation": "Haskap's Design a CAD part workflow: the CAD Builder, Haskap's CAD "
                              "check, the CAD Reviewer, your approval."})


# Returns: The Task Planner's reply proposing a workflow made agent by agent from the agents its
#   AGENTS FOR STEPS section offers (the person's own: "(theirs)"), or None for another request.
def steps_planner(kw, props, finish):
    if "with my agents" not in _human(kw) or not ({"ready", "reply"} <= props):
        return None
    rows = re.findall(r'- (ca-[0-9a-f]{10}) \\"([^"\\]+)\\" \(theirs\): [^-]*?Steps: ([^.]*)\.',
                      _text(kw))
    maker = next((a for a, _n, can in rows if "work (changes files)" in can), "")
    checker = next((a for a, _n, can in rows if "review" in can and a != maker), "")
    if not (maker and checker):
        return finish(ready=False, reply="None of your agents can do this; which should?")
    return finish(ready=True, reply="**The task is ready.** Your agents fix it and check it.",
                  ticket={"id": "T-1",
                          "problem": ("src/paginate.py:total_pages floors: total_pages([1,2,3], 2) "
                                      "returns 1 where it must return 2. Use ceiling division "
                                      "and add a regression test."),
                          "expected_files": ["src/paginate.py", "test_paginate.py"],
                          "definition_of_done": "1. total_pages([1,2,3], 2) == 2. 2. The suite passes.",
                          "acceptance_criteria": ["total_pages([1,2,3], 2) == 2", "The suite passes."]},
                  setup={"stack": [], "explanation": "Your own agents, step by step.",
                         "steps": [{"id": "s1", "agent": maker, "label": "Fix",
                                    "assignment": "Fix total_pages with a regression test."},
                                   {"id": "s2", "agent": checker, "do": "review", "of": "s1",
                                    "revisions": 1, "label": "Check",
                                    "assignment": "Check the fix against every criterion."}]})


# Returns: The revision plan (RevisionPlanOut) for a CAD follow-up, or None: move the opening
#   and increase the clearance, keeping every other requirement; the revised task names the new
#   clearance. Only the person's own words select it: the Task Planner's instructions name an
#   enclosure too, and every transcript holds "opening request".
def revision_plan(kw, props, finish):
    said = _human(kw)
    if "must_change" not in props or "enclosure" not in said or "opening" not in said:
        return None
    criteria = [c if "clearance" not in c else
                "The radial clearance between the lid and the pin is 0.3 mm +/- 0.02."
                for c in CRITERIA]
    return finish(
        reply=("Move the opening and the pin 10 mm towards the left end, and make the radial "
               "clearance 0.3 mm. Everything else stays as it is."),
        already_correct=["the base, the lid and the three separate parts"],
        must_change=["cad/model.py: the opening and the pin at x = 20 mm",
                     "cad/model.py: radial clearance 0.3 mm"],
        must_stay_unchanged=["the base's size", "the lid's thickness", "the opening's diameter"],
        criteria_to_reassess=["AC4"], requirements_changed=True,
        revised_ticket={"id": "T-1",
                        "problem": ("Model an enclosure as editable parametric CAD source: a "
                                    "base, a lid with a round opening 20 mm from its left end "
                                    "and a pin through the opening. " + SAYS_ASSUMED),
                        "expected_files": [], "new_files": NEW_FILES,
                        "definition_of_done": " ".join(f"{i}. {c}" for i, c in
                                                       enumerate(criteria, 1)),
                        "acceptance_criteria": criteria})


# Returns: The CAD Builder's next move, or None for another request: in its build (finish
#   "implemented") it writes or edits the source, runs and measures it with the CAD
#   tools; in the step's answer on its commit (finish StepOut) it reports.
def builder(kw, props, call, finish):
    tools = _tools(kw)
    run, measure = _named(tools, "cad_run"), _named(tools, "cad_measure")
    if not run or not ({"implemented", "report"} & props):
        return None
    text, done = _text(kw), _results(kw)
    revising = "move the opening" in text.lower()
    misleading = "say it is 30 tall" in text.lower()
    sent_back = "CAD CHECK FAILED" in text
    steps = []
    if revising:
        steps.append(("terminal", {"command": "sed -i 's/hole_x=30.0/hole_x=20.0/; "
                                              "s/clearance=0.2/clearance=0.3/' cad/model.py"
                                              " && grep -n PARAMS -A1 cad/model.py"}))
    else:
        h = "25.0" if misleading and not sent_back else "30.0"
        # Answered "the left end": the opening nearer the left end.
        hx = "15.0" if "Answer to" in text and "left end" in text.lower() else "30.0"
        steps.append(("terminal", {"command": _write("cad/model.py", MODEL.format(h=h, hx=hx))}))
    steps += [(run, {"source": "cad/model.py"}),
              (measure, {"source": "cad/model.py", "queries": [
                  {"q": "bbox", "part": "base"}, {"q": "distance", "part": "lid", "other": "pin"}]})]
    report = ("Built the enclosure in cad/model.py: base 60 x 40 x 30 mm, lid 3 mm with a 6 mm "
              "opening, pin with " + ("0.3" if revising else "0.2") + " mm radial clearance; "
              "three separate parts. " + SAYS_ASSUMED)
    if "implemented" in props:
        if len(done) < len(steps):
            name, args = steps[len(done)]
            return call(name, args)
        return finish(implemented=True, what_changed=report, test_added="")
    if "asked which end" in text and "Answer to" not in text:
        # The step asks the person (its StepOut needs_input); the run waits for the answer.
        return finish(report="The model is built with the opening centred, as a draft.",
                      done=False, artifacts=[{"kind": "cad-source", "path": "cad/model.py",
                                              "text": "", "data": ""}],
                      needs_input={"question": "Which end should the opening be nearest?",
                                   "options": ["The left end", "The right end"]},
                      completion={"claims_done": [], "evidence": [], "uncertainties": [],
                                  "unresolved": ["which end the opening goes nearest"]})
    return finish(report=report, done=True, needs_input=None,
                  artifacts=[{"kind": "cad-source", "path": "cad/model.py", "text": "", "data": ""}],
                  completion={"claims_done": [], "evidence": ["cad/model.py"],
                              "uncertainties": [], "unresolved": []})


# Returns: The CAD Reviewer's next move (a 3D tool call or its StepReviewOut), or None.
def reviewer(kw, props, call, finish):
    view = _named(_tools(kw), "cad_view")
    if not view or "change_requests" not in props:
        return None
    done = _results(kw)
    steps = [{"op": "view", "view": "iso"}, {"op": "show", "parts": ["lid", "pin"], "mode": "isolate"},
             {"op": "section", "axis": "y", "at": 20.0},
             {"op": "measure", "what": "distance", "a": "lid", "b": "pin"},
             {"op": "capture", "name": "Opening and pin", "note": "Section through the opening."}]
    if len(done) < len(steps):
        return call(view, steps[len(done)])
    # The measurement the tool answered (never one a refused call did not make), compared with
    # the clearance the task states: a scripted comparison, not visual judgement.
    measured, captured = done[3], done[4]
    got = re.search(r"(\d+\.\d+)", measured) if "not available" not in measured else None
    want = re.search(r"radial clearance between the lid and the pin is (\d+\.\d+)", _text(kw).lower())
    done_ = {"claims_done": [], "evidence": ["capture V1"], "uncertainties": [], "unresolved": []}
    if got is None or "not available" in captured:
        return finish(verdict="cannot_verify", change_requests=[], findings=[
            {"severity": "blocking", "claim": "The 3D tool gave no measurement, so the clearance "
             "could not be verified.", "evidence": [measured[:200]]}], completion=done_)
    value = float(got.group(1))
    if want and abs(value - float(want.group(1))) > 0.02:
        return finish(verdict="revise", findings=[
            {"severity": "blocking", "claim": f"The radial clearance is {value} mm, not "
             f"{want.group(1)} mm.", "evidence": [f"measure distance lid-pin: {value} mm"]}],
            change_requests=[f"Make the radial clearance {want.group(1)} mm."], completion=done_)
    return finish(verdict="accept", change_requests=[],
                  findings=[{"severity": "minor", "claim": "The pin sits in the opening with "
                             "the clearance the task asks for (scripted stand-in check).",
                             "evidence": [f"measure distance lid-pin: {value} mm", "capture V1"]}],
                  completion=done_)
