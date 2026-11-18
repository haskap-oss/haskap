# tests/support/phone_layout.py
# Purpose: Checks whether a page state fits a phone screen (390x844).
# Used by: tests/ui/test_phone_layout.py, tests/ui/test_change_task_ui.py, tests/ui/test_composer_stop.py,
#   tests/planning/test_task_planner_plans_ui.py, tests/ui/test_planner_activity.py and 3 other test
#   modules (the phone sweep, and the journeys whose states only a live Task Planner turn reaches).
# A state fits when nothing makes the page scroll sideways or sits past the screen's edge where no
# scroller can bring it back, no region as wide as the screen scrolls sideways (a code block, a
# table or the graph may: they are meant to), and every control of the open dialog (or, with none
# open, of the page) can be reached: scrolled into view it lies within the screen and a tap at its
# middle lands on it, not on something drawn over it. `required` names the state's primary
# controls (Send or Stop, Start, Approve, Resume, the run menu, a dialog's close button): each must
# be there, shown and reachable, so a state whose control went missing is not a vacuous pass.

from __future__ import annotations

import json

PHONE = (390, 844)

# Controls a person can act on; what is not shown (a closed section, a
# hidden panel, the page behind an open dialog) is not asked to be reachable.
_CHECK = r"""
const W = innerWidth, H = innerHeight, required = %s;
// Shown: drawn, and not wholly cut off by a box that clips without scrolling
// (a section folded to no height keeps its contents laid out under it).
const shown = e => { const r = e.getBoundingClientRect();
  // (checkVisibility: also what a closed <details> folds away, which keeps its boxes.)
  if (!(e.checkVisibility({visibilityProperty: true}) && r.width > 0 && r.height > 0)) return false;
  for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
    const c = getComputedStyle(a);
    if (/(auto|scroll)/.test(c.overflowX + c.overflowY)) break;      // scrolled to, it shows
    if (!/(hidden|clip)/.test(c.overflowX + c.overflowY)) continue;
    const b = a.getBoundingClientRect();
    if (r.right <= b.left || r.left >= b.right || r.bottom <= b.top || r.top >= b.bottom) return false;
  }
  return true; };
const scrollsX = e => /(auto|scroll)/.test(getComputedStyle(e).overflowX);
const clipsX = e => e !== document.body && e !== document.documentElement && /(hidden|clip)/.test(getComputedStyle(e).overflowX);
// Meant to scroll sideways: code, tables, the graph and a row of tabs (Settings' sections).
const sideways = e => e.closest('pre, code, table, textarea, .g-host, svg, [role=tablist], [data-part=settings-nav]');
const name = e => (e.id ? '#' + e.id : e.tagName.toLowerCase() + (e.className && typeof e.className === 'string'
  ? '.' + e.className.trim().split(/\s+/).join('.') : '')) + ' "' + (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().slice(0, 40) + '"';
// An open dialog or menu is drawn over the page: its controls are the ones to reach.
const dialog = [...document.querySelectorAll('.modal:not([hidden]) [role=dialog], dialog[open], [role=dialog][aria-modal=true], [role=menu]')]
  .filter(shown).pop() || null;
const scope = dialog || document.body;
const out = {page: document.documentElement.scrollWidth - W, past: [], wide: [], unreachable: [], missing: [],
             dialog: dialog ? name(dialog) : '', controls: 0};
for (const e of scope.querySelectorAll('*')) {
  if (!shown(e) || e.closest('[inert], [aria-hidden=true]') || sideways(e)) continue;
  const r = e.getBoundingClientRect();
  if (r.right > W + 1 || r.left < -1) {
    // Past the screen's edge with no scroller or clip between it and the page.
    let a = e.parentElement, held = false;
    for (; a && a !== document.body; a = a.parentElement) if (scrollsX(a) || clipsX(a)) { held = true; break; }
    if (!held) out.past.push([name(e), Math.round(r.left), Math.round(r.right)]);
  }
  if (scrollsX(e) && e.scrollWidth > e.clientWidth + 1 && e.clientWidth >= 0.8 * W)
    out.wide.push([name(e), e.scrollWidth, e.clientWidth]);
}
const CONTROLS = 'button, a[href], input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=menuitem]';
const at = (e, r) => {
  const x = r.left + Math.min(r.width, W) / 2, y = r.top + r.height / 2;
  if (x < 0 || x > W || y < 0 || y > H) return 'off screen at ' + [Math.round(r.left), Math.round(r.top)];
  const hit = document.elementFromPoint(x, y);
  if (!hit) return 'nothing at its middle';
  if (hit === e || e.contains(hit) || (e.labels && [...e.labels].some(l => l.contains(hit))) || hit.contains(e)
      && getComputedStyle(e).opacity === '0') return '';
  return 'covered by ' + name(hit);
};
const reach = e => {
  e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  // A link that wraps is several boxes: its first one is where a tap goes.
  const why = at(e, e.getClientRects()[0]);
  if (!why.startsWith('off screen')) return why;
  // A control kept off screen until it has focus (the skip link) is reached by focusing it.
  const was = document.activeElement; e.focus({preventScroll: true});
  const focused = document.activeElement === e ? at(e, e.getClientRects()[0]) : why;
  e.blur(); if (was && was !== e && was !== document.body && was.focus) was.focus({preventScroll: true});
  return focused && why;
};
for (const e of scope.querySelectorAll(CONTROLS)) {
  if (!shown(e) || e.closest('[inert], [aria-hidden=true], .g-host svg')) continue;
  out.controls++;
  const why = reach(e);
  if (why) out.unreachable.push([name(e), why]);
}
for (const sel of required) {
  const e = [...document.querySelectorAll(sel)].find(shown);
  if (!e) { out.missing.push(sel); continue; }
  const why = reach(e);
  if (why) out.unreachable.push([sel, why]);
}
return out;
"""


# Runs the in-page check (_CHECK) for the page's current state.
# Returns: the findings as data: `page` (sideways overflow in pixels), `past`, `wide`,
#   `unreachable`, `missing`, the open dialog's name and the number of controls checked; empty
#   lists and page <= 0 when it fits. The page is told it has focus first, as a window a person
#   uses does, so a control drawn only while focused (the skip link) is checked where it shows.
def problems(page, required: tuple[str, ...] = ()) -> dict:
    page.call("Emulation.setFocusEmulationEnabled", enabled=True)
    return page.js(_CHECK % json.dumps(list(required)))


# The findings of `problems`, flattened for an assertion message (sideways overflow over 1 px
# counts).
def failures(got: dict) -> list:
    return ([["page scrolls sideways by", got["page"]]] if got["page"] > 1 else []) + [
        ["past the edge", *p] for p in got["past"]] + [["scrolls sideways", *w] for w in got["wide"]] + [
        ["unreachable", *u] for u in got["unreachable"]] + [["missing", m] for m in got["missing"]]


# Waits two frames after a resize or a navigation, with fonts loaded, so the page is drawn as shown.
def settle(page) -> None:
    page.js("await document.fonts.ready;"
            " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
            " await new Promise(r => setTimeout(r, 150)); return 1", timeout=30)


# Asserts that the page as it is now fits its screen (see the module comment).
# Returns: the findings.
# Errors: AssertionError when it does not fit, or when required controls were named and no control
#   was found at all.
def assert_fits(page, where: str, required: tuple[str, ...] = ()) -> dict:
    settle(page)
    got = problems(page, required)
    assert got["controls"] or got["missing"] or not required, (where, "no control found at all", got)
    assert not failures(got), (where, failures(got))
    return got


# Redraws this state at 390x844 and asserts it fits; then resizes back to `restore` (for a journey
# that goes on at its own size).
# Returns: the findings.
def at_phone(page, where: str, required: tuple[str, ...] = (), restore: tuple[int, int] | None = None) -> dict:
    page.size(*PHONE)
    try:
        return assert_fits(page, where, required)
    finally:
        if restore:
            page.size(*restore)
            settle(page)
