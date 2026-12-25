// tests/support/graph_overlaps.js
// Purpose: Finds what is wrong in a drawn graph (page/graph.js), in the drawing's own units.
//   graphOverlaps: a card over a card, a line through a card that is not its own end, a line through
//   words (its own words only when it runs up or down across them), a line's, a stage's or a rounds'
//   words over other words or a card, or across a rounds' border; in a workflow also a part's name or
//   a label over anything, a card's words past its edge, and a box that cuts a card.
//   graphOrder: where a workflow's drawing does not say what its flow does: down is time (what comes
//   later is below), side by side is at the same time (parts beside each other, at the same height,
//   between the label and the step after; one under another only on a narrow canvas), inside is work a step leads (in its box, under its card).
// Used by: tests/ui/test_graph_overlaps_ui.py, tests/ui/test_flow_graph_ui.py (evaluated in the page;
//   window.graphOverlaps(host), window.graphOrder(host, graph)).

// Runs ``look`` on the drawing in ``host`` at its actual size: a large graph fitted to its canvas is drawn so
// small that the browser rounds its letters, and their boxes, up. Returns what it found, each once.
window.graphLook = function graphLook(host, look) {
  const svg = host.querySelector('.g-vp').ownerSVGElement;
  const vp = svg.querySelector('g');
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
  const out = look(svg, boxOf, inv);
  if (drawn === null) vp.removeAttribute('transform'); else vp.setAttribute('transform', drawn);
  return [...new Set(out)];
};

window.graphOverlaps = host => window.graphLook(host, (svg, boxOf, inv) => {
  const shrink = (r, d) => [r[0] + d, r[1] + d, r[2] - d, r[3] - d];
  const meet = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  const inside = (p, r) => p[0] > r[0] && p[0] < r[2] && p[1] > r[1] && p[1] < r[3];
  const holds = (outer, r) => r[0] >= outer[0] - 0.5 && r[1] >= outer[1] - 0.5 && r[2] <= outer[2] + 0.5 && r[3] <= outer[3] + 0.5;
  const out = [];
  const cards = [...svg.querySelectorAll('.g-node')].map(n => ({id: n.dataset.node, r: boxOf([...n.querySelectorAll('.g-card')].pop()), el: n}));
  const word = el => (el.textContent || '').trim().slice(0, 40);
  const labels = [...svg.querySelectorAll('text.g-elabel, text.g-row-label, text.g-loop-label, text.g-pname, g.g-same')]
    .filter(t => (t.textContent || '').trim()).map(t => ({what: t.getAttribute('class').split(' ')[0] + ' "' + word(t) + '"', r: boxOf(t), el: t}));
  const borders = [...svg.querySelectorAll('rect.g-loop, rect.g-inside')].map(b => ({what: b.getAttribute('class'), r: boxOf(b), el: b}));
  for (let i = 0; i < cards.length; i++) for (let j = i + 1; j < cards.length; j++)
    if (meet(shrink(cards[i].r, 1), shrink(cards[j].r, 1))) out.push(`card ${cards[i].id} overlaps card ${cards[j].id}`);
  // A card's words are inside it (a letter's own margin aside), and a box holds a card whole or not at all.
  for (const c of cards) {
    for (const t of host.classList.contains('g-flow') ? c.el.querySelectorAll('text') : [])
      if (!holds([c.r[0] - 1, c.r[1] - 1, c.r[2] + 1, c.r[3] + 1], boxOf(t))) out.push(`words past the edge of card ${c.id}: ${word(t)}`);
    for (const b of borders) if (b.what.startsWith('g-inside') && meet(shrink(c.r, 1), b.r) && !holds([b.r[0] - 1, b.r[1] - 1, b.r[2] + 1, b.r[3] + 1], c.r)) out.push(`card ${c.id} is cut by a box`);
  }
  // A workflow's lines run between cards, never through one, nor through words (they start under their label).
  for (const p of svg.querySelectorAll('path.g-fline')) {
    const len = p.getTotalLength(), pts = [];
    for (let d = 0; d <= len; d += 3) { const q = p.getPointAtLength(d); pts.push([q.x, q.y]); }
    for (const c of cards) if (pts.some(q => inside(q, shrink(c.r, 1.5)))) out.push(`a line passes through card ${c.id}`);
    for (const l of labels) if (!l.el.classList.contains('g-same') && pts.some(q => inside(q, shrink(l.r, 1)))) out.push(`a line passes through ${l.what}`);
  }
  for (const p of svg.querySelectorAll('path.g-edge')) {
    const from = p.dataset.from, to = p.dataset.to, len = p.getTotalLength(), m = inv.multiply(p.getScreenCTM());
    const pts = [];
    for (let d = 0; d <= len; d += 3) { const q = p.getPointAtLength(d); pts.push([m.a * q.x + m.c * q.y + m.e, m.b * q.x + m.d * q.y + m.f]); }
    for (const c of cards) {
      if (c.id === from || c.id === to) continue;
      if (pts.some(q => inside(q, shrink(c.r, 3)))) out.push(`line ${from} -> ${to} passes through card ${c.id}`);
    }
    // Through words: a row's or a box's name, or another line's words. Its own words sit on it, but
    // never across it: the line running up or down through them (a short stub's words that reach
    // past its turn) is through them too.
    for (const l of labels) {
      if (l.el.dataset.labelOf && l.el.dataset.labelOf === p.dataset.edge) {
        const inn = pts.filter(q => inside(q, shrink(l.r, 1))), ys = inn.map(q => q[1]);
        if (inn.length && Math.max(...ys) - Math.min(...ys) > (l.r[3] - l.r[1]) / 2)
          out.push(`line ${from} -> ${to} runs across its own words ${l.what}`);
        continue;
      }
      if (pts.some(q => inside(q, shrink(l.r, 1)))) out.push(`line ${from} -> ${to} passes through ${l.what}`);
    }
  }
  for (let i = 0; i < labels.length; i++) {
    const a = labels[i];
    for (let j = i + 1; j < labels.length; j++)
      if (meet(shrink(a.r, 1), shrink(labels[j].r, 1))) out.push(`${a.what} overlaps ${labels[j].what}`);
    for (const c of cards) if (meet(shrink(a.r, 1), shrink(c.r, 1))) out.push(`${a.what} overlaps card ${c.id}`);
    for (const b of borders) {
      // Words inside a box or wholly outside it are fine; across its border they touch it.
      const r = shrink(a.r, 1);
      if (meet(r, b.r) && !holds(shrink(b.r, 2), r)) out.push(`${a.what} touches the border of ${b.what}`);
    }
  }
  return out;
});

// Whether the drawing of workflow ``graph`` (harness/ui/plan_graph.py) in ``host`` says what its flow does.
window.graphOrder = (host, graph) => window.graphLook(host, (svg, boxOf) => {
  const out = [], by = (sel, id) => [...svg.querySelectorAll(sel)].find(e => Object.values(e.dataset).includes(id));
  const name = id => (graph.nodes.find(n => n.id === id) || {}).label || id;
  const around = bs => [Math.min(...bs.map(b => b[0])), Math.min(...bs.map(b => b[1])), Math.max(...bs.map(b => b[2])), Math.max(...bs.map(b => b[3]))];
  const rtl = getComputedStyle(host).direction === 'rtl';
  const card = id => { const n = by('.g-node', id); if (n) return boxOf([...n.querySelectorAll('.g-card')].pop()); out.push(`no card for ${name(id)}`); return null; };
  // The parts' own boxes, checked against each other: beside each other in their order, starting at one height; or,
  // where the canvas has no room for that, one under another in their order.
  const beside = (parts, what) => {
    const bs = parts.map(p => ({p, b: flow(p.flow)})).filter(x => x.b);
    if (bs.length > 1 && bs.every((x, i) => !i || x.b[1] >= bs[i - 1].b[3])) {
      if (host.clientWidth > 1000) out.push(`the parts of ${what} are not side by side on a wide canvas`);
      return around(bs.map(x => x.b));
    }
    if (rtl) bs.reverse();
    bs.forEach((x, i) => { const y = bs[i + 1]; if (!y) return;
      if (x.b[2] > y.b[0]) out.push(`${x.p.label} is not beside ${y.p.label} in ${what}`);
      if (Math.abs(x.b[1] - y.b[1]) > 1) out.push(`${x.p.label} and ${y.p.label} do not start at one height in ${what}`); });
    return around(bs.map(x => x.b));
  };
  const item = it => {
    if (it.card) return card(it.card);
    const id = it.fork || it.lead;
    if (it.lead) {
      const rect = by('.g-inside', id), lead = card(id), ps = beside(it.parts, name(id));
      if (!rect) { out.push(`no box for what ${name(id)} leads`); return null; }
      const r = boxOf(rect);
      if (ps[0] < r[0] || ps[2] > r[2] || ps[3] > r[3] || ps[1] < lead[3]) out.push(`what ${name(id)} leads is not in its box under its card`);
      return r;
    }
    const label = by('.g-same', id), ps = beside(it.parts, 'what runs at the same time');
    if (!label) { out.push('no label over what runs at the same time'); return null; }
    const l = boxOf(label);
    if (l[3] > ps[1]) out.push('the label is not over what runs at the same time');
    const all = around([l, ps]);
    if (!it.join) return all;
    const j = card(id); if (j && j[1] < all[3]) out.push('the work is brought together over its parts');
    return j ? around([all, j]) : all;
  };
  // The items of ``flow``, each below the one before it. Returns the box around them.
  function flow(items) {
    const bs = items.map(item);
    bs.forEach((b, i) => { if (i && b && bs[i - 1] && b[1] < bs[i - 1][3]) out.push(`${JSON.stringify(items[i]).slice(0, 60)} is not below the step before it`); });
    return bs.some(Boolean) ? around(bs.filter(Boolean)) : null;
  }
  flow(graph.flow);
  // Whatever its width, the drawing is no wider than its canvas: nothing is cut at the sides.
  const cards = [...svg.querySelectorAll('.g-node, .g-inside, .g-fline')].map(boxOf), all = around(cards);
  if (all[2] - all[0] > host.clientWidth) out.push(`the drawing is ${Math.round(all[2] - all[0])} wide on a canvas of ${host.clientWidth}`);
  return out;
});
