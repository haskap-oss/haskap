// harness/ui/page/model.js
// Purpose: The Files tab's Model view of a CAD run: the candidate's model in 3D (views, turning, parts, a section), the CAD check's
//   measurements, checks, previews and files to download, and the reviewer's views and measurements, each marked when it belongs to
//   an older candidate.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/changes.js changeTabs (modelSection).
//
// Shown only for a run with a CAD check result (GET /api/run/<id>/model): other runs' Files tab
// is unchanged. The 3D view is the model frame (/cad-frame/, harness/ui/cad_frame), sent the
// model's viewer data from GET /api/run/<id>/model/viewer; this page holds its controls, so each
// one is a button, checkbox or field reached with the keyboard. Every item names its candidate:
// when the model, or anything about it, is another candidate's than the run's current one, it
// is marked "Older candidate" and is never presented as the current candidate's.
// Uses the page's helpers el, api, SESSION and sentence.
const MODEL_CSS = `
.mdl > h2{margin-bottom:4px}
.mdl-line{font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.mdl-stale{margin:6px 0;padding:8px 10px;border:1px solid var(--line);border-left:4px solid var(--st-warning);border-radius:var(--r-box,8px);font-size:13.5px}
.mdl-stale b{font-weight:600}
.mdl-tag{display:inline-block;margin-left:6px;padding:0 6px;border-radius:var(--r-pill);font-size:12px;border:1px solid var(--st-warning);color:var(--st-warning)}
.mdl-body{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:10px;margin:8px 0}
.mdl-stage{position:relative;min-width:0}
.mdl-frame{display:block;width:100%;height:440px;border:1px solid var(--line);border-radius:var(--r-box,8px);background:#fff}
.mdl-hint{font-size:12.5px;color:var(--dim);margin-top:4px}
.mdl-ctl{display:grid;gap:10px;align-content:start;font-size:13.5px}
.mdl-ctl fieldset{border:1px solid var(--line);border-radius:var(--r-box,8px);padding:6px 8px 8px;margin:0;min-width:0}
.mdl-ctl legend{font-weight:600;padding:0 4px;font-size:13px}
.mdl-btns{display:flex;flex-wrap:wrap;gap:4px}
.mdl-btns button{min-width:44px}
.mdl-part{display:flex;align-items:center;gap:6px;min-height:30px}
.mdl-part label{flex:1;min-width:0;overflow-wrap:anywhere;display:flex;align-items:center;gap:6px}
.mdl-sec{display:grid;grid-template-columns:auto minmax(0,1fr);gap:6px;align-items:center}
.mdl-pos{display:grid;grid-template-columns:minmax(0,1fr) 76px auto;gap:6px;align-items:center;margin-top:6px}
.mdl-pos[hidden]{display:none}
.mdl-pos input[type=range]{width:100%;min-width:0}
.mdl-pos input[type=number]{width:100%;min-width:0}
.mdl table{border-collapse:collapse;font-size:13px;width:100%}
.mdl th,.mdl td{text-align:left;padding:3px 8px 3px 0;border-bottom:1px solid var(--line-soft);vertical-align:top;overflow-wrap:anywhere}
.mdl-dl{display:flex;align-items:center;gap:8px;min-height:32px;border-bottom:1px solid var(--line-soft);font-size:13px}
.mdl-dl span{flex:1;min-width:0;overflow-wrap:anywhere}
.mdl-pics{display:flex;flex-wrap:wrap;gap:8px}
.mdl-pics figure{margin:0;width:200px;max-width:100%}
.mdl-pics img{width:100%;border:1px solid var(--line);border-radius:6px;background:#fff}
.mdl-pics figcaption{font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
@media (max-width:900px){.mdl-body{grid-template-columns:minmax(0,1fr)}.mdl-frame{height:320px}}
@media (max-width:640px){.mdl-pics figure{width:calc(50% - 4px)}.mdl-btns button{flex:1 1 auto}}
`;
// Adds MODEL_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'model-css'; s.textContent = MODEL_CSS; document.head.append(s); })();

// The standard views, as the controls name them.
const MODEL_VIEWS = [['iso', 'Iso'], ['front', 'Front'], ['top', 'Top'], ['right', 'Right'], ['left', 'Left'], ['rear', 'Back'], ['bottom', 'Bottom']];
// The model frames on the page, by their window: each one's message handler.
const MODEL_FRAMES = new Map();
// Messages from a model frame (same origin only) go to that frame's handler; frames no longer on
// the page are forgotten.
addEventListener('message', e => {
  if (e.origin !== location.origin) return;
  for (const [win, h] of MODEL_FRAMES) if (!h.frame.isConnected) MODEL_FRAMES.delete(win);
  const h = MODEL_FRAMES.get(e.source);
  if (h) h.on(e.data || {});
});

// Builds the Files tab's Model section for candidate c of run lv; it stays hidden unless the run
//   has a CAD check result.
// Returns: the section element. Side effects: GET /api/run/<id>/model?candidate=..., then draws.
function modelSection(lv, c){
  const sec = el('section', 'sec mdl'); sec.dataset.part = 'model-view'; sec.hidden = true;
  const cid = (c && (c.candidate_id || c.key)) || '';
  const q = '?candidate=' + encodeURIComponent(cid) + (c && c.commit ? '&commit=' + encodeURIComponent(c.commit) : '');
  api('/api/run/' + lv.run_id + '/model' + q).then(r => {
    if (!r || r.error || r.state === 'none') return;
    sec.hidden = false;
    if (!r.model) { sec.append(el('h2', null, 'Model'), modelAltered(r.altered)); return; }
    drawModel(sec, lv, r);
  }).catch(() => {});
  return sec;
}

// Fetches a picture of the run's model records (GET /api/run/<id>/model/file) into img, as a
//   blob URL (the request carries the session header, which an img src cannot).
function modelPicture(lv, file, img){
  apiRaw('/api/run/' + lv.run_id + '/model/file?path=' + encodeURIComponent(file))
    .then(res => res.ok ? res.blob() : null).then(b => { if (b) img.src = URL.createObjectURL(b); }).catch(() => {});
}

// A warning that n CAD check records are not shown because their files changed after the check.
function modelAltered(n){
  const d = el('div', 'warn-note', (n === 1 ? 'One CAD check result is' : n + ' CAD check results are')
    + ' not shown: files of ' + (n === 1 ? 'it' : 'them') + ' changed after the check, so they are not evidence of any candidate.');
  d.dataset.part = 'model-altered'; return d;
}
// A tag saying an item belongs to an older candidate (and which).
function modelOld(label){ const t = el('span', 'mdl-tag', 'Older candidate'); t.title = 'From candidate ' + label + ', not the current one'; t.dataset.part = 'model-stale-tag'; return t; }

// Draws the Model section: heading, the stale notice when the model is an older candidate's, the
//   candidate line, the 3D view with its controls (or why it is not available), then the CAD
//   check's measurements, checks and previews, and the reviewer's views and measurements.
function drawModel(sec, lv, r){
  const m = r.model, stale = r.state === 'stale';
  sec.append(el('h2', null, 'Model'));
  if (stale) { const n = el('div', 'mdl-stale'); n.dataset.part = 'model-stale'; n.setAttribute('role', 'note');
    n.append(el('b', null, 'Older candidate. '), 'This model is from candidate ' + m.label + ', not from the current candidate'
      + (r.current ? ' ' + r.current : '') + '. The current candidate has no CAD check result yet, so its own model is not shown.');
    sec.append(n); }
  const line = el('div', 'mdl-line'); line.dataset.part = 'model-candidate';
  line.textContent = 'Candidate ' + m.label + (m.candidate.commit ? ', commit ' + m.candidate.commit.slice(0, 12) : '')
    + '. CAD check: ' + ({passed: 'passed', failed: 'failed', error: 'could not run', unavailable: 'not available'}[m.state] || 'no result') + '.';
  sec.append(line);
  if (r.viewer && r.viewer.available) sec.append(modelViewer(lv, m, stale));
  else { const d = el('div', 'warn-note', 'The 3D view is not available on this computer. ' + sentence((r.viewer && r.viewer.why) || ''));
    d.dataset.part = 'model-unavailable'; sec.append(d); }
  sec.append(modelFacts(lv, r));
  if (r.altered) sec.append(modelAltered(r.altered));
}

// Builds the 3D view and its controls.
// Returns: the element. Side effects: registers the frame in MODEL_FRAMES; on the frame's hello,
//   GET /api/run/<id>/model/viewer?record=<key> and posts the viewer data to it.
function modelViewer(lv, m, stale, selection=null){
  const body = el('div', 'mdl-body'); body.dataset.part = 'model-3d';
  const stage = el('div', 'mdl-stage');
  const frame = el('iframe', 'mdl-frame'); frame.src = '/cad-frame/index.html';
  frame.title = '3D view of candidate ' + m.label + (stale ? ' (older candidate)' : '');
  frame.setAttribute('tabindex', '-1');
  const hint = el('div', 'mdl-hint', 'Loading the model…'); hint.setAttribute('role', 'status'); hint.dataset.part = 'model-status';
  const how = el('div', 'mdl-hint'); how.hidden = true;
  stage.append(frame, hint, how);
  const ctl = el('div', 'mdl-ctl'); ctl.dataset.part = 'model-controls';
  body.append(stage, ctl);
  let seq = 0, parts = [], state = null;
  const send = (fn, ...args) => { if (frame.contentWindow) frame.contentWindow.postMessage({type: 'call', id: ++seq, fn, args}, location.origin); };
  const btn = (text, label, onclick, part) => { const b = el('button', 'small', text); b.type = 'button';
    if (label) b.setAttribute('aria-label', label); b.onclick = onclick; if (part) b.dataset.part = part; return b; };
  const group = (legend) => { const f = el('fieldset'); f.append(el('legend', null, legend)); ctl.append(f); return f; };
  // Views, turning and zoom.
  const views = el('div', 'mdl-btns'); views.setAttribute('role', 'group'); views.setAttribute('aria-label', 'Standard views');
  for (const [id, name] of MODEL_VIEWS) views.append(btn(name, name + ' view', () => send('view', id), 'model-view-' + id));
  group('View').append(views);
  const turn = el('div', 'mdl-btns'); turn.setAttribute('role', 'group'); turn.setAttribute('aria-label', 'Turn and zoom');
  turn.append(btn('⟲', 'Turn left', () => send('orbit', -15, 0)), btn('⟳', 'Turn right', () => send('orbit', 15, 0)),
    btn('↑', 'Turn up', () => send('orbit', 0, 15)), btn('↓', 'Turn down', () => send('orbit', 0, -15)),
    btn('+', 'Zoom in', () => send('zoom', 1.25), 'model-zoom-in'), btn('−', 'Zoom out', () => send('zoom', 0.8)),
    btn('Fit', 'Fit the whole model', () => send('frame', '')));
  ctl.lastChild.append(turn);
  // Parts: shown or hidden, isolate one, show all.
  const pf = group('Parts'); const plist = el('div'); plist.dataset.part = 'model-parts'; pf.append(plist);
  const all = btn('Show all', 'Show every part', () => send('show', 'all', []), 'model-show-all'); pf.append(all);
  // Section: none or a plane across X, Y or Z at a position.
  const sf = group('Section'); const sg = el('div', 'mdl-sec');
  const axis = el('select'); axis.id = 'model-section-axis'; axis.dataset.part = 'model-section-axis';
  for (const [v, t] of [['', 'None'], ['x', 'Across X'], ['y', 'Across Y'], ['z', 'Across Z']]) { const o = el('option', null, t); o.value = v; axis.append(o); }
  const al = el('label', null, 'Cut'); al.htmlFor = axis.id;
  const at = el('input'); at.type = 'range'; at.step = 'any'; at.id = 'model-section-at'; at.setAttribute('aria-label', 'Section position, mm');
  const num = el('input'); num.type = 'number'; num.step = 'any'; num.setAttribute('aria-label', 'Section position, mm'); num.dataset.part = 'model-section-mm';
  const nl = el('span', 'dim', 'mm');
  // The position, shown only while there is a cut.
  const pos = el('div', 'mdl-pos'); pos.hidden = true; pos.append(at, num, nl);
  sg.append(al, axis); sf.append(sg, pos);
  const box = () => { const b = {min: [Infinity, Infinity, Infinity], max: [-Infinity, -Infinity, -Infinity]};
    for (const p of parts) for (let k = 0; k < 3; k++) { b.min[k] = Math.min(b.min[k], p.bbox.min[k]); b.max[k] = Math.max(b.max[k], p.bbox.max[k]); }
    return b; };
  const k = () => ({x: 0, y: 1, z: 2})[axis.value];
  const cut = () => { if (!axis.value) { send('section', null, 0); return; }
    const n = [0, 0, 0]; n[k()] = 1; send('section', n, Number(num.value)); };
  axis.onchange = () => { const on = !!axis.value; at.disabled = num.disabled = !on; pos.hidden = !on;
    if (on) { const b = box(), i = k(); at.min = num.min = String(b.min[i]); at.max = num.max = String(b.max[i]);
      at.value = num.value = String(Math.round(((b.min[i] + b.max[i]) / 2) * 100) / 100); }
    cut(); };
  at.oninput = () => { num.value = at.value; cut(); };
  num.onchange = () => { at.value = num.value; cut(); };
  at.disabled = num.disabled = true;
  for (const c of ctl.querySelectorAll('button, select, input')) c.disabled = true;
  // Draws the part rows from the frame's parts and the shown state.
  const drawParts = () => { plist.textContent = '';
    for (const p of parts) { const row = el('div', 'mdl-part'); row.dataset.part = 'model-part'; row.dataset.name = p.name;
      const lab = el('label'); const cb = el('input'); cb.type = 'checkbox'; cb.checked = !!(state && state.shown[p.name]);
      cb.onchange = () => send('show', cb.checked ? 'show' : 'hide', [p.name]);
      lab.append(cb, el('span', null, p.name));
      row.append(lab, btn('Isolate', 'Show only ' + p.name, () => send('show', 'isolate', [p.name]), 'model-isolate'),
        btn('Fit', 'Fit ' + p.name + ' in view', () => send('frame', p.name)));
      if (selection) {
        const choose = btn('Select', 'Select ' + p.name, e => selection.onSelect(p.name,
          e.ctrlKey || e.metaKey || e.shiftKey), 'model-select');
        choose.setAttribute('aria-pressed', String(selection.selected.has(p.name))); row.append(choose);
      }
      plist.append(row); } };
  const handler = {frame, on: msg => {
    if (msg.type === 'pick' && selection) {
      post('/api/run/' + lv.run_id + '/model/pick', {record: m.key, ray: msg.ray, state: msg.state})
        .then(hit => {
          if (hit.error) { hint.textContent = sentence(hit.error); return; }
          if (hit.hit && hit.part) selection.onSelect(hit.part, msg.additive);
          else hint.textContent = 'No part is at that point.';
        }).catch(() => { hint.textContent = 'The part could not be picked. Try again.'; });
    } else if (msg.type === 'hello') {
      api('/api/run/' + lv.run_id + '/model/viewer?record=' + encodeURIComponent(m.key)).then(shapes => {
        if (!shapes || shapes.error) { hint.textContent = 'The model could not be shown. ' + sentence((shapes && shapes.error) || ''); return; }
        frame.contentWindow.postMessage({type: 'load', shapes}, location.origin);
      }).catch(() => { hint.textContent = 'The model could not be read. Reload the page.'; });
    } else if (msg.type === 'ready') {
      parts = msg.parts || []; state = msg.state; drawParts();
      for (const c of ctl.querySelectorAll('button, select')) c.disabled = false;
      hint.textContent = modelShown(state); how.hidden = false;
      how.textContent = 'Drag to turn the model, scroll or pinch to zoom. The buttons beside it do the same with the keyboard.';
    } else if (msg.type === 'state') {
      state = msg.state;
      for (const row of plist.children) { const cb = row.querySelector('input'); if (cb) cb.checked = !!state.shown[row.dataset.name]; }
      hint.textContent = modelShown(state);
    } else if (msg.type === 'error') {
      hint.textContent = sentence(msg.error || 'The view could not change.');
    } }};
  // The frame's window exists once it is attached; registered then (and again on reload).
  frame.addEventListener('load', () => { if (frame.contentWindow) MODEL_FRAMES.set(frame.contentWindow, handler); });
  queueMicrotask(() => { if (frame.contentWindow) MODEL_FRAMES.set(frame.contentWindow, handler); });
  return body;
}

// Says what the view shows now: the parts shown (or hidden) and the section, in one sentence.
function modelShown(state){
  const on = Object.keys(state.shown || {}).filter(n => state.shown[n]), off = Object.keys(state.shown || {}).filter(n => !state.shown[n]);
  const sec = state.section, axis = sec ? ['x', 'y', 'z'][sec.normal.findIndex(v => Math.abs(v) > 0.99)] : '';
  return 'Shown: ' + (on.length ? on.join(', ') : 'no part') + (off.length ? '; hidden: ' + off.join(', ') : '') + '.'
    + (sec ? ' Cut across ' + (axis ? axis.toUpperCase() : 'a plane') + ' at ' + Math.round(sec.at * 100) / 100 + ' mm.' : '');
}

// Builds the facts under the 3D view: the CAD check's measurements, checks, previews and files, then
//   the reviewer's views and measurements, each with its candidate.
function modelFacts(lv, r){
  const m = r.model, stale = r.state === 'stale', out = el('div'); out.dataset.part = 'model-facts';
  const fold = (title, part, open) => { const d = el('details', 'rv-more'); d.dataset.part = part; if (open) d.open = true;
    const s = el('summary', null, title); if (stale) s.append(modelOld(m.label)); d.append(s); out.append(d); return d; };
  const f = n => (typeof n === 'number' ? Math.round(n * 1000) / 1000 : n);
  if ((m.parts || []).length) {
    const d = fold('Measurements of candidate ' + m.label + ' (exact, from the CAD kernel)', 'model-measurements', true);
    const t = el('table'); const hr = el('tr');
    for (const h of ['Part', 'Volume (mm³)', 'Size x, y, z (mm)', 'Valid']) hr.append(el('th', null, h));
    t.append(hr);
    for (const p of m.parts) { const tr = el('tr'); const bb = p.bbox || [];
      const size = bb.length === 6 ? [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]].map(f).join(', ') : '';
      tr.append(el('td', null, p.name), el('td', null, String(f(p.volume))), el('td', null, size), el('td', null, p.valid ? 'Yes' : 'No'));
      t.append(tr); }
    d.append(t);
    if ((m.pairs || []).length) { const ul = el('ul'); ul.dataset.part = 'model-pairs';
      for (const x of m.pairs) ul.append(el('li', null, x.a + ' and ' + x.b + ': '
        + (x.overlap ? 'overlap of ' + f(x.overlap) + ' mm³' : x.distance > 0 ? f(x.distance) + ' mm apart' : 'touching, no overlap') + '.'));
      d.append(ul); }
  }
  if ((m.downloads || []).length) modelDownloads(lv, m, stale, fold);
  if ((m.checks || []).length) {
    const d = fold('CAD check of candidate ' + m.label, 'model-checks', false); const ul = el('ul');
    for (const c of m.checks) ul.append(el('li', null, (c.ok ? 'Passed' : c.ok === false ? 'Failed' : 'No result') + ': '
      + (c.label || c.id) + (c.detail ? '. ' + sentence(String(c.detail)) : '')));
    d.append(ul);
  }
  if ((m.previews || []).length) {
    const d = fold('Previews of candidate ' + m.label + ' (rendered by Haskap from the model)', 'model-previews', false);
    const pics = el('div', 'mdl-pics');
    for (const v of m.previews) { const fig = el('figure'); const img = el('img'); img.alt = 'Preview ' + v.name + ' of candidate ' + m.label;
      fig.append(img, el('figcaption', null, v.name)); pics.append(fig); modelPicture(lv, v.file, img); }
    d.append(pics);
  }
  const caps = r.captures || [], meas = r.measurements || [];
  if (caps.length || meas.length) {
    const d = el('details', 'rv-more'); d.dataset.part = 'model-review';
    d.append(el('summary', null, 'Reviewer’s views and measurements'));
    const pics = el('div', 'mdl-pics');
    for (const v of caps) { const fig = el('figure'); fig.dataset.part = 'model-capture'; if (v.stale) fig.dataset.stale = '1';
      const img = el('img'); img.alt = (v.name || v.id) + ', candidate ' + v.candidate;
      const cap = el('figcaption', null, v.id + ' ' + (v.name || '') + (v.note ? ': ' + v.note : '') + '. Candidate ' + v.candidate + '.');
      if (v.stale) cap.append(modelOld(v.candidate));
      fig.append(img, cap); pics.append(fig); modelPicture(lv, v.file, img); }
    if (caps.length) d.append(pics);
    if (meas.length) { const ul = el('ul');
      for (const x of meas) { const li = el('li', null, x.what + ' of ' + (x.of || []).join(' and ') + ': ' + JSON.stringify(x.value) + ' ' + (x.units || '')
        + '. Candidate ' + x.candidate + '.'); li.dataset.part = 'model-review-measure'; if (x.stale) { li.dataset.stale = '1'; li.append(modelOld(x.candidate)); } ul.append(li); }
      d.append(ul); }
    out.append(d);
  }
  if ((r.others || []).length) out.append(el('div', 'mdl-line', 'Earlier CAD check results in this run: '
    + r.others.map(o => 'candidate ' + o.label + ' (' + (o.state || 'no result') + ')').join(', ') + '. They are not shown as this candidate’s.'));
  return out;
}

// A file size in words: bytes, KB or MB.
const modelSize = n => (typeof n !== 'number' ? '' : n < 1024 ? n + ' bytes' : n < 1048576 ? Math.round(n / 1024) + ' KB'
  : Math.round(n / 104857.6) / 10 + ' MB');
// Builds the fold of the files the CAD check bound to candidate m (its STEP exports and
//   assembly.json), each with a Download button; fold makes the fold (marked when m is an older
//   candidate's).
// Returns: the fold. Side effects (on click): GET /api/run/<id>/model/download?record=&commit=&path=
//   with the session header (served only for the commit the record is bound to, its digest
//   checked), then saves the file as "<candidate>-<name>".
function modelDownloads(lv, m, stale, fold){
  const d = fold('Files of candidate ' + m.label + ' (STEP, assembly)', 'model-downloads', false);
  d.append(el('p', 'mdl-line', stale ? 'These files are the older candidate ' + m.label + '’s, as its CAD check exported them; they are not the current candidate’s.'
    : 'As Haskap’s CAD check exported them from this candidate’s source. STEP keeps the exact geometry but not how it was built: the source is in the candidate’s files.'));
  for (const x of m.downloads) {
    const row = el('div', 'mdl-dl'); row.dataset.part = 'model-download'; row.dataset.path = x.path;
    const b = el('button', 'link small', 'Download'); b.type = 'button'; b.setAttribute('aria-label', 'Download ' + x.name + ' of candidate ' + m.label);
    b.onclick = async () => { b.disabled = true;
      try { const res = await apiRaw('/api/run/' + lv.run_id + '/model/download?record=' + encodeURIComponent(m.key) + '&commit='
          + encodeURIComponent(m.candidate.commit || '') + '&path=' + encodeURIComponent(x.path));
        if (!res.ok) throw new Error(((await res.json().catch(() => ({}))).error) || res.status);
        const a = el('a'); a.href = URL.createObjectURL(await res.blob()); a.download = x.file; document.body.append(a); a.click();
        setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000); }
      catch (e) { if (e.message !== 'locked') row.after(errorBox({error: 'Could not download ' + x.name + ': ' + e.message})); }
      b.disabled = false; };
    row.append(el('span', null, x.name + ' · ' + x.what + (x.bytes != null ? ' · ' + modelSize(x.bytes) : '')), b);
    d.append(row);
  }
  return d;
}
