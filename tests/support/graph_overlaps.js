// tests/support/graph_overlaps.js
// Purpose: Finds what is wrong in a drawn graph (page/graph.js), in the drawing's own units.
//   graphOverlaps: a card over a card, a line through a card or through words, words or one of Haskap's tags over
//   other words, a card or a region's edge, a card's words past its edge, a region that cuts a card, and two regions that
//   are neither apart nor one inside the other, and a line that begins or ends in the open.
//   graphOrder: where a drawing does not say what its flow does: what comes later is further on (in the way text runs) or
//   in a row below; at the same time is one over another in one region; what a step leads is in its region, after
//   its card (under it in a narrow place, where all of it runs down); steps that repeat are in their region; and nothing
//   is wider than the canvas.
// Used by: tests/ui/test_graph_overlaps_ui.py, tests/ui/test_flow_graph_ui.py (evaluated in the page;
//   window.graphOverlaps(host), window.graphOrder(host, graph)).

// Runs ``look`` on the drawing in ``host`` at its actual size: a large graph fitted to its canvas is drawn so
// small that the browser rounds its letters, and their boxes, up. Returns what it found, each once.
window.graphLook = function graphLook(host, look) {
  const svg = host.querySelector('.g-vp').ownerSVGElement;
  const vp = svg.querySelector('.g-vp');
  const drawn = vp.getAttribute('transform');
  vp.setAttribute('transform', 'translate(0,0) scale(1)');
  const inv = vp.getScreenCTM().inverse();
  // An element's box in the drawing's units: [x0, y0, x1, y1].
  const boxOf = el => {
    const b = el.getBBox(), m = inv.multiply(el.getScreenCTM());
    const pts = [[b.x, b.y], [b.x + b.width, b.y], [b.x, b.y + b.height], [b.x + b.width, b.y + b.height]]
      .map(([x, y]) => [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f]);
    return [Math.min(...pts.map(p => p[0])), Math.min(...pts.map(p => p[1])),
            Math.max(...pts.map(p => p[0])), Math.max(...pts.map(p => p[1]))];
  };
  const out = look(svg, boxOf);
  if (drawn === null) vp.removeAttribute('transform'); else vp.setAttribute('transform', drawn);
  return [...new Set(out)];
};

window.graphOverlaps = host => window.graphLook(host, (svg, boxOf) => {
  const shrink = (r, d) => [r[0] + d, r[1] + d, r[2] - d, r[3] - d];
  const meet = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  const inside = (p, r) => p[0] > r[0] && p[0] < r[2] && p[1] > r[1] && p[1] < r[3];
  const holds = (outer, r) => r[0] >= outer[0] - 1 && r[1] >= outer[1] - 1 && r[2] <= outer[2] + 1 && r[3] <= outer[3] + 1;
  const out = [];
  const cards = [...svg.querySelectorAll('.g-node')].map(n => ({id: n.dataset.node, r: boxOf(n.querySelector('.g-card:not(.g-pile)')), el: n}));
  const word = el => (el.textContent || '').trim().slice(0, 40);
  const what = el => el.getAttribute('class').split(' ')[0] + ' "' + word(el) + '"';
  const labels = [...svg.querySelectorAll('text.g-loop-label, text.g-again-text, text.g-pname, g.g-said')].filter(t => word(t)).map(t => ({what: what(t), r: boxOf(t), el: t}));
  const regions = [...svg.querySelectorAll('rect.g-together, rect.g-some, rect.g-inside, rect.g-loop, rect.g-own-steps, rect.g-lane')]
    .map(b => ({what: b.getAttribute('class').split(' ')[0] + ' ' + (Object.values(b.dataset)[0] || ''), r: boxOf(b)}));
  for (let i = 0; i < cards.length; i++) for (let j = i + 1; j < cards.length; j++)
    if (meet(shrink(cards[i].r, 1), shrink(cards[j].r, 1))) out.push(`card ${cards[i].id} overlaps card ${cards[j].id}`);
  // A card's words are inside it (a letter's own margin aside).
  for (const c of cards) for (const t of c.el.querySelectorAll('text')) if (!holds(c.r, boxOf(t))) out.push(`words past the edge of card ${c.id}: ${word(t)}`);
  // A region holds a card, words or another region whole or not at all.
  regions.forEach((b, i) => {
    for (const c of cards) if (meet(shrink(c.r, 1), b.r) && !holds(b.r, c.r)) out.push(`card ${c.id} is cut by ${b.what}`);
    for (const l of labels) if (meet(shrink(l.r, 1), b.r) && !holds(b.r, shrink(l.r, 1))) out.push(`${l.what} touches the edge of ${b.what}`);
    for (const o of regions.slice(i + 1)) if (meet(shrink(b.r, 1), shrink(o.r, 1)) && !holds(b.r, o.r) && !holds(o.r, b.r)) out.push(`${b.what} and ${o.what} cross`);
  });
  // Lines run between cards, never through one, nor through words (a tag of what Haskap did sits on its line, and a loop's
  // words on the line back).
  for (const p of svg.querySelectorAll('path.g-fline, path.g-again-line')) {
    const len = p.getTotalLength(), pts = [];
    for (let d = 0; d <= len; d += 3) { const q = p.getPointAtLength(d); pts.push([q.x, q.y]); }
    for (const c of cards) if (pts.some(q => inside(q, shrink(c.r, 1.5)))) out.push(`a line passes through card ${c.id}`);
    for (const l of labels) if (!l.el.classList.contains('g-said') && !(l.el.classList.contains('g-again-text') && p.classList.contains('g-again-line')) && pts.some(q => inside(q, shrink(l.r, 1)))) out.push(`a line passes through ${l.what}`);
  }
  // Both ends of each line are at a card, a frame or another line: none stops short in the open.
  const lines = [...svg.querySelectorAll('path.g-fline, path.g-again-line')].map(p => {
    const len = p.getTotalLength(), pts = []; for (let d = 0; d < len; d += 2) { const q = p.getPointAtLength(d); pts.push([q.x, q.y]); }
    const q = p.getPointAtLength(len); pts.push([q.x, q.y]); return {p, pts};
  });
  const near = (p, r, d) => p[0] > r[0] - d && p[0] < r[2] + d && p[1] > r[1] - d && p[1] < r[3] + d;
  // (A pile's line leaves from its last card, 8 behind the first.)
  const held = [...cards.map(c => boxOf(c.el.querySelector('.g-pile') || c.el.querySelector('.g-card'))), ...cards.map(c => c.r), ...regions.map(b => b.r), ...labels.map(l => l.r)];
  for (const l of lines) for (const [end, at] of [['begins', l.pts[0]], ['ends', l.pts.at(-1)]])
    if (!held.some((r, i) => near(at, r, 8) && (i < 2 * cards.length || !inside(at, [r[0] + 8, r[1] + 8, r[2] - 8, r[3] - 8])))
        && !lines.some(o => o !== l && o.pts.some(q => Math.hypot(q[0] - at[0], q[1] - at[1]) < 4)))
      out.push(`${l.p.getAttribute('class')} ${end} in the open at ${at.map(Math.round)}`);
  labels.forEach((a, i) => {
    for (const b of labels.slice(i + 1)) if (meet(shrink(a.r, 1), shrink(b.r, 1))) out.push(`${a.what} overlaps ${b.what}`);
    for (const c of cards) if (meet(shrink(a.r, 1), shrink(c.r, 1))) out.push(`${a.what} overlaps card ${c.id}`);
  });
  return out;
});

// Whether the drawing of ``graph`` (harness/ui/plan_graph.py, harness/entries/entry_graph.py) in ``host`` says what its flow does.
window.graphOrder = (host, graph) => window.graphLook(host, (svg, boxOf) => {
  const out = [], rtl = getComputedStyle(host).direction === 'rtl', down = window.HaskapGraph.state(host.dataset.run).down;
  const name = id => (graph.nodes.find(n => n.id === id) || {}).label || id;
  const around = bs => [Math.min(...bs.map(b => b[0])), Math.min(...bs.map(b => b[1])), Math.max(...bs.map(b => b[2])), Math.max(...bs.map(b => b[3]))];
  const holds = (outer, r) => r[0] >= outer[0] - 1 && r[1] >= outer[1] - 1 && r[2] <= outer[2] + 1 && r[3] <= outer[3] + 1;
  // Whether b is further on than a, on its row (from the right, on a right-to-left page).
  const on = (a, b) => rtl ? b[2] <= a[0] + 1 : b[0] >= a[2] - 1, below = (a, b) => b[1] >= a[3] - 1;
  const region = (key, id) => { const e = [...svg.querySelectorAll('rect')].find(x => x.dataset[key] === id); if (!e) out.push(`no region (${key}) for ${name(id)}`); return e ? boxOf(e) : null; };
  const card = id => { const n = [...svg.querySelectorAll('.g-node')].find(x => x.dataset.node === id); if (n) return boxOf(n.querySelector('.g-card')); out.push(`no card for ${name(id)}`); return null; };
  // The parts, each under the one before it. Returns the box around them.
  const lanes = (parts, what) => {
    const bs = parts.map(p => flow(p.flow)).filter(Boolean);
    bs.forEach((b, i) => { if (i && !below(bs[i - 1], b)) out.push(`the parts of ${what} are not one over another`); });
    return bs.length ? around(bs) : null;
  };
  const item = it => {
    if (it.card) return card(it.card);
    // A team in a team stands as one card on a pile until it is opened.
    if (it.lead && [...svg.querySelectorAll('.g-node')].some(n => n.dataset.node === it.lead && n.querySelector('.g-pile'))) return card(it.lead);
    if (it.loop) { const r = region('loop', it.loop), b = flow(it.flow); if (r && b && !holds(r, b)) out.push(`the steps of ${it.title} are not in its region`);
      if (!svg.querySelector('.g-again-line') || !svg.querySelector('.g-again-head')) out.push(`no line back for ${it.title}`); return r; }
    const id = it.fork || it.lead, r = region(it.lead ? 'lead' : 'fork', id), ps = lanes(it.parts, name(id));
    if (r && ps && !holds(r, ps)) out.push(`the parts of ${name(id)} are not in its region`);
    if (it.lead) { const c = card(id); if (c && r && !holds(r, c)) out.push(`${name(id)} is not in its own region`); if (c && ps && !(down ? below(c, ps) : on(c, ps))) out.push(`what ${name(id)} leads is not after its card`); return r; }
    const j = it.join && card(id); if (j && r && !(down ? below(r, j) : on(r, j) || below(r, j))) out.push('the work is brought together before its parts');
    return j && r ? around([r, j]) : r;
  };
  // The items of ``flow``, each after the one before it. Returns the box around them.
  function flow(items) {
    const bs = items.map(item);
    bs.forEach((b, i) => { const a = bs[i - 1]; if (a && b && !(down ? below(a, b) : on(a, b) || below(a, b))) out.push(`${JSON.stringify(items[i]).slice(0, 60)} is not after the step before it`); });
    return bs.some(Boolean) ? around(bs.filter(Boolean)) : null;
  }
  flow(graph.flow);
  // Whatever its width, the drawing is no wider than its canvas: nothing is cut at the sides.
  const all = around([...svg.querySelectorAll('.g-card, .g-fline, .g-inside, .g-together, .g-loop, .g-said')].map(boxOf)), room = svg.getBoundingClientRect().width;
  if (all[2] - all[0] > room) out.push(`the drawing is ${Math.round(all[2] - all[0])} wide on a canvas of ${Math.round(room)}`);
  return out;
});
