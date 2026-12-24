// tests/support/graph_overlaps.js
// Purpose: Finds what overlaps in a drawn graph (page/graph.js), in the drawing's own units: a card
//   over a card, a line through a card that is not its own end, a line through an open entry's box
//   when neither of its ends is in that box, a line through words (its own words only when it runs
//   up or down across them), and a line's, a stage's, a rounds' or a box's words over
//   other words or a card, or across a rounds' or a box's border.
// Used by: tests/ui/test_graph_overlaps_ui.py (evaluated in the page; window.graphOverlaps(host)).

window.graphOverlaps = function graphOverlaps(host) {
  const svg = host.querySelector('svg');
  const vp = svg.querySelector('g');
  // Measured at its actual size: a large graph fitted to its canvas is drawn so small that the
  // browser rounds its letters, and their boxes, up.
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
  const shrink = (r, d) => [r[0] + d, r[1] + d, r[2] - d, r[3] - d];
  const meet = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  const inside = (p, r) => p[0] > r[0] && p[0] < r[2] && p[1] > r[1] && p[1] < r[3];
  const holds = (outer, r) => r[0] >= outer[0] - 0.5 && r[1] >= outer[1] - 0.5 && r[2] <= outer[2] + 0.5 && r[3] <= outer[3] + 0.5;
  const out = [];
  const cards = [...svg.querySelectorAll('.g-node')].map(n => ({id: n.dataset.node, r: boxOf(n.querySelector('rect.g-card'))}));
  const word = el => (el.textContent || '').trim().slice(0, 40);
  const labels = [...svg.querySelectorAll('text.g-elabel, text.g-row-label, text.g-loop-label, text.g-ghead')]
    .filter(t => (t.textContent || '').trim()).map(t => ({what: t.getAttribute('class').split(' ')[0] + ' "' + word(t) + '"', r: boxOf(t), el: t}));
  const borders = [...svg.querySelectorAll('rect.g-loop, rect.g-gbox')].map(b => ({what: b.getAttribute('class'), r: boxOf(b), el: b}));
  for (let i = 0; i < cards.length; i++) for (let j = i + 1; j < cards.length; j++)
    if (meet(shrink(cards[i].r, 1), shrink(cards[j].r, 1))) out.push(`card ${cards[i].id} overlaps card ${cards[j].id}`);
  // The open entries' boxes (an open group's region) and the cards inside each.
  const groups = [...svg.querySelectorAll('g.g-group')].map(gr => {
    const r = boxOf(gr.querySelector('rect.g-gbox'));
    return {id: gr.dataset.group, r, cards: new Set(cards.filter(c => holds(r, c.r)).map(c => c.id))};
  });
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
    for (const gr of groups) {
      if (gr.cards.has(from) || gr.cards.has(to)) continue;
      if (pts.some(q => inside(q, shrink(gr.r, 4)))) out.push(`line ${from} -> ${to} passes through the box of ${gr.id}`);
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
  if (drawn === null) vp.removeAttribute('transform'); else vp.setAttribute('transform', drawn);
  return [...new Set(out)];
};
