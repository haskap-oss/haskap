// harness/ui/page/sources.js
// Purpose: The Researcher's Sources card (harness.haskap_agents.researcher): its answer with each
//   citation number a link to its source, where its sources disagree, and its numbered sources
//   (title, site, link; no icon: no favicon is served from this computer, so none is fetched).
//   A deep research still running says so with a link to its run; one that could not answer
//   says why. Drawn in the chat (page/new_planner.js) and, inert, on a voice call's stage
//   (page/voice_call.js), where Haskap points at a source by its anchor source:<n>
//   ([data-part=sources-list] li[data-n]). The theme's own colours; it wraps at 390px.
// Used by: page/new_planner.js (npMessage for a "sources" message), page/voice_call.js (the
//   stage's "sources" item).

const SOURCES_CSS = `
.src-card{display:grid;gap:10px;min-width:0;overflow-wrap:anywhere;color:var(--ink)}
.src-q{font-size:12.5px;color:var(--dim)}
.src-answer.md > :first-child{margin-top:0}.src-answer.md > :last-child{margin-bottom:0}
.src-cite{display:inline-grid;place-items:center;min-width:18px;height:18px;padding:0 4px;margin:0 1px;border-radius:min(999px,var(--r-cap));font-size:11px;font-weight:600;line-height:1;vertical-align:2px;text-decoration:none;color:var(--link);background:var(--accent-soft);border:1px solid var(--accent-ring)}
.src-cite:hover,.src-cite:focus-visible{background:var(--accent-ring)}
.src-disagree{margin:0;padding:8px 10px;border-radius:var(--r-box);border:1px solid var(--line);background:var(--panel);font-size:13px}
.src-head{margin:2px 0 0;font-size:12.5px;font-weight:600;color:var(--dim)}
.src-list{list-style:none;margin:0;padding:0;display:grid;gap:6px;grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr))}
.src-list li{min-width:0}
.src-list a{display:grid;grid-template-columns:auto 1fr;gap:2px 8px;align-items:start;padding:7px 9px;border:1px solid var(--line-soft);border-radius:var(--r-box);background:var(--panel);color:inherit;text-decoration:none;min-width:0}
.src-list a:hover,.src-list a:focus-visible{border-color:var(--line)}
.src-n{grid-row:span 2;display:grid;place-items:center;width:20px;height:20px;border-radius:min(999px,var(--r-cap));font-size:11px;font-weight:600;background:var(--accent-soft);color:var(--link);border:1px solid var(--accent-ring)}
.src-title{font-size:13px;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-width:0}
.src-site{font-size:12px;color:var(--dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.src-foot{font-size:12px;color:var(--dim)}
.src-foot a{color:var(--link)}
.src-card[data-status=failed] .src-answer{color:var(--dim)}
`;
(() => { if (document.getElementById('sources-css')) return; const s = document.createElement('style'); s.id = 'sources-css'; s.textContent = SOURCES_CSS; document.head.append(s); })();

// Turns each [n] (and [1, 2]) in the text of node into links to sources n (by number), leaving
// code, links and numbers that are not a source as they are.
function sourcesLinkCitations(node, byN) {
  const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, {acceptNode: t =>
    t.parentElement && t.parentElement.closest('a,code,pre') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
  const texts = []; while (walk.nextNode()) texts.push(walk.currentNode);
  const RE = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g;
  for (const t of texts) {
    const s = t.nodeValue; if (!RE.test(s)) continue; RE.lastIndex = 0;
    const frag = document.createDocumentFragment(); let at = 0, m;
    while ((m = RE.exec(s))) {
      const ns = m[1].split(',').map(x => Number(x.trim()));
      if (!ns.every(n => byN[n])) continue;
      frag.append(s.slice(at, m.index));
      for (const n of ns) {
        const src = byN[n], a = el('a', 'src-cite', String(n));
        a.href = src.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
        a.dataset.part = 'source-cite'; a.dataset.n = String(n);
        a.title = (src.title || src.site || src.url) + (src.site ? ' · ' + src.site : '');
        a.setAttribute('aria-label', T('Source {n}: {title}', {n, title: src.title || src.site || src.url}));
        frag.append(a);
      }
      at = m.index + m[0].length;
    }
    frag.append(s.slice(at)); t.replaceWith(frag);
  }
}

// Returns: the Sources card of Researcher card c ({id, question, answer, sources: [{n, title,
//   site, url}], status, depth, engine, disagreement, searches, why}). opts.inert: on the stage
//   (to look at, its links still open their pages).
function hostSourcesCard(c, opts) {
  c = c || {}; opts = opts || {};
  const card = el('section', 'src-card'); card.dataset.part = 'sources-card';
  card.dataset.answer = c.id || ''; card.dataset.status = c.status || '';
  card.setAttribute('aria-label', T('The Researcher’s answer and its sources'));
  if (c.question) card.append(el('div', 'src-q', c.question));
  const srcs = (c.sources || []).filter(s => s && /^https?:\/\//i.test(s.url || ''));
  const byN = {}; srcs.forEach(s => { byN[s.n] = s; });
  if (c.status === 'researching') {
    const p = el('p', 'src-answer', T('Researching this in depth with {engine}. Its cited report comes here when its run ends.', {engine: (c.engine || {}).name || 'GPT Researcher'}));
    card.append(p);
  } else if (c.status === 'failed') {
    card.append(el('p', 'src-answer', c.why ? T('The Researcher could not answer: {why}', {why: c.why}) : T('The Researcher could not answer.')));
  } else {
    const ans = md(c.answer || ''); ans.classList.add('src-answer'); ans.dataset.part = 'sources-answer';
    sourcesLinkCitations(ans, byN); card.append(ans);
  }
  if (c.disagreement) {
    const d = el('p', 'src-disagree'); d.dataset.part = 'sources-disagree';
    d.append(el('b', null, T('Sources disagree.') + ' '), document.createTextNode(c.disagreement));
    sourcesLinkCitations(d, byN); card.append(d);
  }
  if (c.status === 'nothing') card.append(el('p', 'src-foot', T('No reliable source was found.')));
  if (srcs.length) {
    card.append(el('h4', 'src-head', T('Sources')));
    const ol = el('ol', 'src-list'); ol.dataset.part = 'sources-list';
    for (const s of srcs) {
      const li = el('li'); li.dataset.n = String(s.n); li.dataset.part = 'source';
      const a = el('a'); a.href = s.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      a.append(el('span', 'src-n', String(s.n)), el('span', 'src-title', s.title || s.site || s.url), el('span', 'src-site', s.site || ''));
      li.append(a); ol.append(li);
    }
    card.append(ol);
  }
  const e = c.engine || {}, foot = el('div', 'src-foot'); foot.dataset.part = 'sources-foot';
  const bits = [];
  if (e.name) bits.push(T('From {name}', {name: e.name}));
  if (c.searches) bits.push(plural(c.searches, T('{n} search, each recorded', {n: c.searches}), T('{n} searches, each recorded', {n: c.searches})));
  if (c.paid_search && typeof paidSearchWords === 'function') bits.push(paidSearchWords(c.paid_search, {counted: false}));
  if (bits.length) foot.append(bits.join(' · '));
  if (e.run_id && !opts.inert && typeof open === 'function') {
    const a = el('a', null, T('Its run')); a.href = '#entryrun/' + encodeURIComponent(e.run_id);
    a.onclick = ev => { ev.preventDefault(); open('entryrun', e.run_id); };
    foot.append(bits.length ? ' · ' : '', a);
  }
  if (foot.childNodes.length) card.append(foot);
  return card;
}
