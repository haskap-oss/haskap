// harness/ui/page/results.js
// Purpose: The viewers of a run's results: each result a catalog entry made, shown by its own viewer
//   (report, code change, image, audio, video, findings table, data, a slide deck as a picture of
//   each slide (Haskap's preview) with its download, a glTF
//   3D model in a sandboxed 3D viewer (other 3D formats downloaded), a PDF in a sandboxed PDF
//   viewer, a web or game build in a sandboxed frame).
// Used by: page/entry_run.js (the host run page), page/workspace_panel.js (a file of Haskap's
//   workspace in the same viewers, fetched from its own address: resultGet); reads GET /api/run/<id>/results and
//   /api/run/<id>/result?n=<i>, and POST /api/run/<id>/result-frame {n} for a build's frame
//   (harness.ui.entries_routes, harness.ui.result_view).
//
// Every file is fetched with the session header and shown from a blob (the page's policy allows
// images and media from blobs only); text is drawn with textContent or md(), never as markup. A
// web or game build runs only in an iframe with sandbox="allow-scripts" (no same origin), on a
// short-lived address whose own policy forbids any network request.

const RESULTS_CSS = `
.res-card{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;background:var(--raised);display:grid;gap:8px;min-width:0}
.res-head{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}.res-head h3{margin:0;font-size:15px;overflow-wrap:anywhere}.res-head .dim{font-size:12.5px}
.res-body img{max-width:100%;max-height:520px;object-fit:contain;background:var(--panel);border-radius:var(--r-box)}
.res-body audio,.res-body video{width:100%;max-height:520px}
.res-body pre{max-height:520px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;padding:10px;background:var(--panel);border-radius:var(--r-box);font-size:12.5px}
.res-diff .add{color:var(--st-completed)}.res-diff .del{color:var(--st-failed)}
.res-table{overflow:auto;max-height:520px}.res-table table{border-collapse:collapse;width:100%;font-size:12.5px}.res-table th,.res-table td{text-align:start;padding:6px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top;overflow-wrap:anywhere}
.res-hold{position:relative}.res-hold>.ui-logo-loader{position:absolute;inset:0;align-content:center;padding:0;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-box);box-sizing:border-box}.res-said{min-height:1lh}
.res-frame{width:100%;height:520px;border:1px solid var(--line);border-radius:var(--r-box);background:#fff}
.res-pdf{height:640px;background:#e9e9e6}
.res-problem{color:var(--st-failed)}
.res-slides{display:grid;gap:10px;grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}.res-slide{margin:0;display:grid;gap:4px}.res-slide img{width:100%;height:auto;border:1px solid var(--line);border-radius:var(--r-box);background:#fff}.res-slide figcaption{font-size:12px}
`;
(() => { const s = document.createElement('style'); s.id = 'results-css'; s.textContent = RESULTS_CSS; document.head.append(s); })();

// The size of a file in words.
const resultBytes = n => n == null ? '' : n < 1024 ? T('{n} B', {n}) : n < 1048576 ? T('{n} KB', {n: (n / 1024).toFixed(1)}) : T('{n} MB', {n: (n / 1048576).toFixed(1)});

// Fetches result n of run runId. Returns the Response, or throws with the server's words.
async function resultFetch(runId, n){
  const r = await apiRaw('/api/run/' + encodeURIComponent(runId) + '/result?n=' + n);
  if (!r.ok) { let why = T('This result could not be read.'); try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ } throw new Error(why); }
  return r;
}

// Fetches the file a viewer shows: x.src when it names its own address (a file of Haskap's
// workspace, page/workspace_panel.js), else result x.n of run runId.
async function resultGet(runId, x){
  if (!x.src) return resultFetch(runId, x.n);
  const r = await apiRaw(x.src);
  if (!r.ok) { let why = T('This file could not be read.'); try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ } throw new Error(why); }
  return r;
}

// Returns: svg, a drawing made for Haskap's theme (its data-haskap-theme: the light or dark of the theme
// it was made in, its colors rules on six --haskap-<color>), in the theme in use now; null for any other.
function themedSvg(svg){
  if (!/<svg [^>]*data-haskap-theme="/.test(svg.slice(0, 2000)) || !window.HaskapAppearance) return null;
  const {mode, ...colors} = window.HaskapAppearance.inUse();
  const css = ':root{' + Object.entries(colors).map(([k, v]) => '--haskap-' + k + ':' + v).join(';') + '}';
  return svg.replace(/data-haskap-theme="[a-z]*"/, 'data-haskap-theme="' + mode + '"').replace(/<\/svg>\s*$/, '<style>' + css + '</style></svg>');
}

// Shows picture blob in img. One made for Haskap's theme is in the theme in use, and drawn again when that changes.
async function resultPicture(img, blob){
  const svg = blob.type.startsWith('image/svg') ? await blob.text() : '', themed = svg && themedSvg(svg);
  let url = '';
  const show = b => { URL.revokeObjectURL(url); url = URL.createObjectURL(b); img.onload = img.onerror = () => URL.revokeObjectURL(url); img.src = url; };
  if (!themed) { show(blob); return; }
  show(new Blob([themed], {type: 'image/svg+xml'}));
  let seen = false;
  const again = () => {
    if (img.isConnected) seen = true; else if (seen) { document.removeEventListener('haskap-theme', again); return; }
    show(new Blob([themedSvg(svg)], {type: 'image/svg+xml'}));
  };
  document.addEventListener('haskap-theme', again);
}

// A Download button for result x of run runId (saved under its own file name).
function resultDownload(runId, x, label){
  const b = el('button', 'ghost small', label || T('Download')); b.type = 'button'; b.dataset.part = 'result-download';
  b.onclick = async () => {
    try {
      const url = URL.createObjectURL(await uiPressWait(b, resultGet(runId, x).then(r => r.blob())));
      const a = el('a'); a.href = url; a.download = x.file || 'result'; document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e) { if (e.message !== 'locked') b.replaceWith(el('span', 'res-problem', e.message)); }
  };
  return b;
}

// Rows of a SARIF log as a table (rule, level, message, where), or null when it is not SARIF.
function resultSarif(data){
  if (!data || !Array.isArray(data.runs)) return null;
  const rows = [];
  for (const run of data.runs) for (const r of (run && run.results) || []) {
    const loc = (((r.locations || [])[0] || {}).physicalLocation) || {};
    const uri = (loc.artifactLocation || {}).uri || '', line = (loc.region || {}).startLine;
    rows.push([r.ruleId || '', r.level || '', (r.message || {}).text || '', uri && line ? uri + ':' + line : uri]);
  }
  return rows;
}

// A table of rows under header; an empty one says there is nothing.
function resultTable(header, rows){
  const box = el('div', 'res-table');
  if (!rows.length) { box.append(el('p', 'dim', T('Nothing was found.'))); return box; }
  const t = el('table'), h = el('tr');
  for (const c of header) h.append(el('th', null, c));
  t.append(h);
  for (const r of rows.slice(0, 2000)) { const tr = el('tr'); for (const c of r) tr.append(el('td', null, String(c ?? ''))); t.append(tr); }
  box.append(t);
  if (rows.length > 2000) box.append(el('p', 'dim', T('The first 2000 of {n} rows.', {n: rows.length})));
  return box;
}

// Draws result x's viewer into body: by x.viewer, each from the file fetched with the session.
async function resultViewer(runId, x, body){
  const v = x.viewer;
  if (v === 'diff' && !x.present) {
    // A code change lives in the run's working copy.
    body.append(el('p', 'dim', T('A code change: it is in the run’s working copy.'))); return;
  }
  if (x.inside === false) { body.append(el('p', 'res-problem', T('This result is recorded outside the run’s folder, so Haskap does not show it.'))); return; }
  if (!x.present) { body.append(el('p', 'dim', T('This result is not in the run’s folder any more.'))); return; }
  if (x.intact === false) { body.append(el('p', 'res-problem', T('This result changed after the run recorded it, so it is not shown.'))); return; }
  if (v === 'web') {
    const b = el('button', 'primary small', T('Open the build')); b.type = 'button'; b.dataset.part = 'result-open-frame';
    body.append(b, el('p', 'dim', T('It runs in a sealed frame: no network, no access to Haskap or your files.')));
    b.onclick = async () => {
      b.disabled = true;
      const out = await uiPressWait(b, post('/api/run/' + encodeURIComponent(runId) + '/result-frame', {n: x.n}).catch(e => reachError(e)));
      if (!out || !out.url) { b.disabled = false; body.append(el('p', 'res-problem', (out && out.error) || T('It could not be opened.'))); return; }
      const f = el('iframe', 'res-frame'); f.setAttribute('sandbox', 'allow-scripts'); f.title = x.name || T('Build');
      f.referrerPolicy = 'no-referrer'; f.src = out.url; b.replaceWith(f);
    };
    return;
  }
  if (v === 'model3d' && /\.(glb|gltf)$/i.test(x.file || '')) { resultModel3d(runId, x, body); return; }
  if (v === 'document' && /\.pdf$/i.test(x.file || '')) { resultPdf(runId, x, body); return; }
  if (v === 'slides' && /\.pptx$/i.test(x.file || '')) { resultSlides(runId, x, body); return; }
  if (v === 'slides' || v === 'model3d' || v === 'document' || v === 'download') {
    const words = {slides: T('A slide deck: download it to open it in your presentation app.'),
      model3d: T('A 3D model in a format this page does not draw: download it to open it in your 3D app.'),
      document: T('A document: download it to read it.'), download: T('Download it to open it.')}[v];
    body.append(el('p', 'dim', words), resultDownload(runId, x)); return;
  }
  let r;
  try { r = await uiWait(body, resultGet(runId, x)); }
  catch (e) { if (e.message !== 'locked') body.append(el('p', 'res-problem', e.message)); return; }
  if (v === 'image' || v === 'audio' || v === 'video') {
    const m = el(v === 'image' ? 'img' : v), blob = await r.blob();
    if (v === 'image') { m.alt = x.name || T('Result'); await resultPicture(m, blob); } else { m.src = URL.createObjectURL(blob); m.controls = true; }
    body.append(m, resultDownload(runId, x)); return;
  }
  const text = await r.text();
  if (v === 'markdown') { body.append(md(text)); return; }
  if (v === 'diff') {
    const pre = el('pre', 'res-diff');
    for (const line of text.split('\n')) pre.append(el('span', line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : null, line + '\n'));
    body.append(pre, resultDownload(runId, x)); return;
  }
  if (v === 'table') {
    const rows = text.split(/\r?\n/).filter(Boolean).map(l => l.split(','));
    body.append(resultTable(rows[0] || [], rows.slice(1)), resultDownload(runId, x)); return;
  }
  if (v === 'json' || v === 'findings') {
    let data = null; try { data = JSON.parse(text); } catch (e) { /* shown as text */ }
    const sarif = resultSarif(data);
    if (sarif) { body.append(resultTable([T('Rule'), T('Level'), T('Finding'), T('Where')], sarif), resultDownload(runId, x)); return; }
    if (Array.isArray(data) && data.length && data.every(o => o && typeof o === 'object' && !Array.isArray(o))) {
      const cols = [...new Set(data.flatMap(o => Object.keys(o)))].slice(0, 12);
      body.append(resultTable(cols, data.map(o => cols.map(c => typeof o[c] === 'object' ? JSON.stringify(o[c]) : o[c]))), resultDownload(runId, x)); return;
    }
    body.append(el('pre', null, data === null ? text : JSON.stringify(data, null, 2)), resultDownload(runId, x)); return;
  }
  body.append(el('pre', null, text), resultDownload(runId, x));
}

// Frame f with the loader over it until what it shows is drawn.
// Returns: {box (to put on the page), done() (takes the loader away)}.
function resultWait(f){
  const box = el('div', 'res-hold'), wait = uiLogoLoader(); box.append(f, wait);
  return {box, done: () => wait.remove()};
}

// A glTF model (.glb, .gltf) drawn in the 3D viewer frame (/model3d-frame/, harness.ui.model_frame):
// sandboxed (an opaque origin, no network), sent the model's bytes, which the page fetched with
// the session; it answers what it drew or why it could not. Download stays beside it.
function resultModel3d(runId, x, body){
  const f = el('iframe', 'res-frame res-model'); f.setAttribute('sandbox', 'allow-scripts'); f.title = T('{name} (3D view)', {name: x.name || T('3D model')});
  f.referrerPolicy = 'no-referrer'; f.dataset.part = 'result-model3d';
  const said = el('p', 'dim res-said'), wait = resultWait(f); said.dataset.part = 'result-model3d-said';
  const onMsg = async e => {
    if (e.source !== f.contentWindow || !f.isConnected) { if (!f.isConnected) removeEventListener('message', onMsg); return; }
    const m = e.data || {};
    if (m.type === 'hello') {
      let bytes;
      try { bytes = await (await resultGet(runId, x)).arrayBuffer(); }
      catch (err) { wait.done(); if (err.message !== 'locked') said.textContent = err.message; return; }
      f.contentWindow.postMessage({type: 'load', name: x.file || '', bytes}, '*', [bytes]);
    } else if (m.type === 'ready') {
      wait.done();
      f.dataset.drawn = 'true';
      const tri = Number(m.triangles || 0).toLocaleString(viewerLocale());
      said.textContent = T('Drawn in a sealed frame: {parts}, {triangles}.', {parts: plural(m.meshes, T('{n} part', {n: m.meshes}), T('{n} parts', {n: m.meshes})),
        triangles: plural(m.triangles, T('{n} triangle', {n: tri}), T('{n} triangles', {n: tri}))})
        + ((m.refused || []).length ? ' ' + T('Files it names outside itself were not loaded.') : '');
    } else if (m.type === 'error') {
      wait.done();
      f.dataset.drawn = 'false'; said.textContent = T('It could not be drawn: {error}', {error: sentence(m.error)});
    }
  };
  addEventListener('message', onMsg);
  f.src = '/model3d-frame/index.html';
  body.append(wait.box, said, resultDownload(runId, x));
}

// A PowerPoint deck (.pptx) shown as a picture of each slide, drawn by Haskap's light preview on
// the server (confined: GET /api/run/<id>/result-slides, then each slide's PNG from
// /result-slide), each fetched with the session and shown from a blob, its words as the picture's
// alternative text. Download stays beside it, to open the deck as made.
async function resultSlides(runId, x, body){
  const base = '/api/run/' + encodeURIComponent(runId);
  const said = el('p', 'dim res-said'), wait = uiAreaLoader(); said.dataset.part = 'result-slides-said';
  const list = el('div', 'res-slides'); list.dataset.part = 'result-slides';
  body.append(said, wait, list, resultDownload(runId, x, T('Download the deck')));
  let got;
  try {
    const r = await apiRaw(base + '/result-slides?n=' + x.n);
    got = await r.json();
    if (!r.ok) throw new Error(got.error || T('Its slides could not be drawn.'));
  } catch (e) { wait.remove(); if (e.message !== 'locked') said.textContent = T('{error} Download it to open it.', {error: sentence(e.message)}); return; }
  wait.remove();
  const shown = (got.slides || []).length, count = Number(got.count) || shown;
  said.textContent = plural(count, T('{n} slide.', {n: count}), T('{n} slides.', {n: count})) + ' '
    + (shown < count ? T('The first {n} are shown.', {n: shown}) + ' ' : '') + (got.note || '');
  for (const sl of got.slides || []) {
    const fig = el('figure', 'res-slide');
    const img = el('img'); img.alt = sl.text ? T('Slide {n}: {text}', {n: sl.n, text: sl.text.replace(/\s+/g, ' ').slice(0, 300)}) : T('Slide {n}', {n: sl.n});
    fig.append(img, el('figcaption', 'dim', T('Slide {n}', {n: sl.n})));
    list.append(fig);
    try {
      const r = await apiRaw(base + '/result-slide?n=' + x.n + '&s=' + sl.n);
      if (!r.ok) throw new Error(T('This slide could not be shown.'));
      img.src = URL.createObjectURL(await r.blob());
    } catch (e) { if (e.message !== 'locked') img.replaceWith(el('p', 'res-problem', e.message)); }
  }
}

// A PDF drawn in the PDF viewer frame (/pdf-frame/, harness.ui.pdf_view): sandboxed (an opaque
// origin, no network, no worker), sent the PDF's bytes, which the page fetched with the session
// (inside the run folder, its digest the recorded one); it draws the pages as pictures (no script,
// form or link in the PDF does anything) and answers how many it has or why it could not. Download
// stays beside it, for a PDF it cannot show.
function resultPdf(runId, x, body){
  const f = el('iframe', 'res-frame res-pdf'); f.setAttribute('sandbox', 'allow-scripts'); f.title = T('{name} (pages)', {name: x.name || 'PDF'});
  f.referrerPolicy = 'no-referrer'; f.dataset.part = 'result-pdf';
  const said = el('p', 'dim res-said'), wait = resultWait(f); said.dataset.part = 'result-pdf-said';
  const refused = [];
  const onMsg = async e => {
    if (e.source !== f.contentWindow || !f.isConnected) { if (!f.isConnected) removeEventListener('message', onMsg); return; }
    const m = e.data || {};
    if (m.type === 'hello') {
      let bytes;
      try { bytes = await (await resultGet(runId, x)).arrayBuffer(); }
      catch (err) { wait.done(); if (err.message !== 'locked') said.textContent = err.message; return; }
      f.contentWindow.postMessage({type: 'load', name: x.file || '', bytes}, '*', [bytes]);
    } else if (m.type === 'ready') {
      wait.done();
      f.dataset.drawn = 'true';
      const pages = Number(m.pages) || 0;
      const n = pages.toLocaleString(viewerLocale());
      said.textContent = plural(pages, T('Shown in a sealed frame as pictures of its pages: {n} page.', {n}), T('Shown in a sealed frame as pictures of its pages: {n} pages.', {n}))
        + (m.shown < pages ? ' ' + T('The first {n} are shown; download it for the rest.', {n: Number(m.shown).toLocaleString(viewerLocale())}) : '');
    } else if (m.type === 'error') {
      wait.done();
      f.dataset.drawn = 'false'; said.textContent = T('It could not be shown here: {error} Download it to read it.', {error: sentence(m.error)});
    } else if (m.type === 'refused') {
      refused.push(String(m.directive || '')); f.dataset.refused = refused.join(' ');
    }
  };
  addEventListener('message', onMsg);
  f.src = '/pdf-frame/index.html';
  body.append(wait.box, said, resultDownload(runId, x, T('Download the PDF')));
}

// One result's card: its name, what kind it is, which entry made it, its size, its problems, and
// its viewer (drawn when the card is drawn).
function resultCard(runId, x){
  const c = el('section', 'res-card'); c.dataset.part = 'result'; c.dataset.viewer = x.viewer;
  const head = el('div', 'res-head');
  head.append(el('h3', null, x.name || x.file || T('Result')),
    el('span', 'dim', [x.viewer_name, x.kind_name, x.entry ? T('by {name}', {name: x.entry}) : '', resultBytes(x.size)].filter(Boolean).join(' · ')));
  c.append(head);
  for (const p of x.problems || []) c.append(el('p', 'res-problem', T('Haskap’s check: {problem}', {problem: sentence(p)})));
  const body = el('div', 'res-body'); c.append(body);
  resultViewer(runId, x, body).catch(e => { if (e.message !== 'locked') body.append(el('p', 'res-problem', String(e.message || e))); });
  return c;
}
