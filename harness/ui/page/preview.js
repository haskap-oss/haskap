// harness/ui/page/preview.js
// Purpose: The run's Preview: recorded artifact tabs/groups/versions, notes and Person review.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html runTabs.
const PREVIEW_CSS = `
.preview-shell{display:flex;flex-direction:column;gap:10px;min-width:0}.preview-atabs{display:flex;overflow-x:auto;align-items:flex-end;gap:2px;padding:4px 4px 0;border-bottom:1px solid var(--line)}
.preview-agroup{display:flex;align-items:flex-end;min-width:0;border-bottom:3px solid var(--group-color,var(--accent))}.preview-agroup>button{margin:0}
.preview-agroup-label{align-self:center;white-space:nowrap;border:0;border-radius:6px 6px 0 0;background:var(--group-color,var(--accent));color:var(--on-accent);font-size:11px;padding:3px 7px}
.preview-atab{flex:0 1 210px;min-width:100px;max-width:210px;display:flex;align-items:center;gap:6px;padding:7px 10px;border:1px solid var(--line);border-bottom:0;border-radius:8px 8px 0 0;background:var(--panel);color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-align:left}
.preview-atab[aria-selected=true]{background:var(--raised);font-weight:600;position:relative;z-index:1;margin-bottom:-1px}.preview-atab .fmt{flex:0 0 auto}.preview-atab .live-dot{width:7px;height:7px;border-radius:50%;background:var(--st-running);animation:previewPulse 1.4s infinite}
.preview-main{display:grid;grid-template-columns:minmax(0,1fr) minmax(250px,340px);gap:12px;min-width:0}.preview-stagecol{min-width:0}.preview-abar{display:flex;flex-wrap:wrap;gap:5px 12px;align-items:center;font-size:12px;color:var(--dim)}
.preview-stage{position:relative;min-height:260px;display:grid;place-items:center;overflow:hidden;border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel)}
.preview-stage img,.preview-stage iframe{max-width:100%;width:100%;height:520px;border:0;object-fit:contain}.preview-stage .md{width:100%;max-height:520px;overflow:auto;padding:18px;background:var(--raised)}
.preview-version{display:grid;grid-template-columns:max-content minmax(90px,1fr) max-content;gap:8px;align-items:center;font-size:12px}.preview-version .steps{grid-column:1/-1;display:flex;gap:10px;overflow-x:auto;color:var(--dim)}
.preview-notes{border:1px solid var(--line);border-radius:var(--r-box);background:var(--raised);padding:12px;min-width:0;display:flex;flex-direction:column;gap:10px}.preview-notes h3,.preview-notes h4{margin:0}.preview-note{border-top:1px solid var(--line-soft);padding-top:8px;font-size:13px}.preview-note .meta{color:var(--dim);font-size:12px}.preview-finding{border-left:3px solid var(--st-warning);padding-left:8px}.preview-crop{border:1px solid var(--line);padding:6px;background:var(--panel);font-size:12px;max-height:160px;overflow:auto}
.preview-tools{display:flex;flex-wrap:wrap;gap:6px}.preview-tools button[aria-pressed=true]{border-color:var(--accent);background:var(--accent-soft)}.preview-selected{display:flex;flex-wrap:wrap;gap:5px}.preview-chip{display:inline-block;padding:2px 6px;border:1px solid var(--line);border-radius:5px;background:var(--panel);font-size:11px}.preview-marks{position:absolute;inset:0;width:100%;height:100%;touch-action:none}.preview-mark{fill:none;stroke:var(--accent);stroke-width:2;vector-effect:non-scaling-stroke}.preview-linked{font-size:11px;color:var(--accent)}
.preview-shell .mdl-part:hover,.preview-shell .mdl-part:has([aria-pressed=true]){background:var(--accent-soft);border-radius:var(--r-box)}
@keyframes previewPulse{50%{opacity:.25}}
@media(max-width:900px){.preview-main{grid-template-columns:1fr}.preview-stage img,.preview-stage iframe{height:420px}.preview-atab{min-width:90px}}
@media(prefers-reduced-motion:reduce){.preview-atab .live-dot{animation:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'preview-css'; s.textContent = PREVIEW_CSS; document.head.append(s); })();

const previewStates = new Map();
const previewFormats = {'model/step': '3D', 'image/png': 'IMG', 'image/svg+xml': 'SVG', 'application/pdf': 'PDF', 'text/markdown': 'MD'};
const previewGroupColors = ['var(--accent)', 'var(--st-running)', 'var(--st-warning)', 'var(--link)'];

function previewState(lv){
  const id = lv.run_id;
  if (!previewStates.has(id)) previewStates.set(id, {id, current: 0, versions: {}, collapsed: new Set(), selected: new Set(), marks: [], anchors: new Map(), tool: 'pen', text: '', revision: 0, assemblyPath: []});
  return previewStates.get(id);
}
function previewArtifact(st){ return st.data.artifacts[st.current] || st.data.artifacts[0]; }
function previewVersion(st, artifact=previewArtifact(st)){
  const wanted = st.versions[artifact.id] || artifact.latest_version || 1;
  return artifact.versions.find(v => v.version === wanted) || artifact.versions.at(-1);
}
function previewAnchor(st, artifact=previewArtifact(st), version=previewVersion(st, artifact)){
  return {artifact: artifact.id, version: version.version, kind: artifact.anchor || 'none',
    parts: [...st.selected], marks: st.marks, crop: previewCrop(st.marks),
    resolved_elements: previewResolved(st, artifact)};
}
function previewCrop(marks){
  const pts = marks.flatMap(m => m.points || []);
  if (!pts.length) return null;
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const side = Math.max(x1 - x0, y1 - y0), pad = Math.max(30, side / 4);
  x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
  let w = Math.max(160, x1 - x0), h = Math.max(110, y1 - y0);
  const aspect = 1.6, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  if (w / h > aspect) h = w / aspect; else w = h * aspect;
  const shrink = Math.max(1, w / 800, h / 500); w /= shrink; h /= shrink;
  x0 = Math.max(0, Math.min(cx - w / 2, 800 - w)); y0 = Math.max(0, Math.min(cy - h / 2, 500 - h));
  return {x: Math.round(x0), y: Math.round(y0), width: Math.round(w), height: Math.round(h),
    zoom: Math.round(800 / w * 100) / 100};
}
function previewResolved(st, artifact){
  const pts = st.marks.flatMap(m => m.points || []); if (!pts.length) return [];
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
  const box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  const mapped = previewVersion(st, artifact).element_map;
  const elements = Array.isArray(mapped) ? mapped : (Array.isArray(artifact.element_map) ? artifact.element_map : []);
  return elements.map(e => {
    const b = e.box || e.bbox || [0, 0, 0, 0];
    const x = Math.max(box[0], b[0]), y = Math.max(box[1], b[1]), r = Math.min(box[2], b[2]), d = Math.min(box[3], b[3]);
    const area = Math.max(0, r - x) * Math.max(0, d - y);
    return {id: e.id || e.label || '', label: e.label || e.id || '', area: area / Math.max(1, (b[2] - b[0]) * (b[3] - b[1]))};
  }).filter(e => e.area > 0).sort((a, b) => b.area - a.area).slice(0, 3).map(({id, label}) => ({id, label}));
}
function previewSvgMark(m){
  const tag = m.type === 'box' ? 'rect' : m.type === 'arrow' ? 'line' : 'path';
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  node.classList.add('preview-mark');
  return node;
}
function previewSetMark(node, m){
  const pts = m.points;
  if (m.type === 'box') { const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]); node.setAttribute('x', Math.min(...xs)); node.setAttribute('y', Math.min(...ys)); node.setAttribute('width', Math.max(...xs) - Math.min(...xs)); node.setAttribute('height', Math.max(...ys) - Math.min(...ys)); }
  else if (m.type === 'arrow') { Object.assign(node, {x1: pts[0][0], y1: pts[0][1], x2: pts.at(-1)[0], y2: pts.at(-1)[1]}); node.setAttribute('marker-end', 'url(#preview-arrow)'); }
  else node.setAttribute('d', pts.map((p, i) => `${i ? 'L' : 'M'}${p[0]},${p[1]}`).join(' '));
}
function previewArrowDefs(svg){
  const ns = 'http://www.w3.org/2000/svg', defs = document.createElementNS(ns, 'defs'), marker = document.createElementNS(ns, 'marker');
  marker.setAttribute('id', 'preview-arrow'); marker.setAttribute('viewBox', '0 0 10 10'); marker.setAttribute('refX', '7'); marker.setAttribute('refY', '5');
  marker.setAttribute('markerWidth', '5'); marker.setAttribute('markerHeight', '5'); marker.setAttribute('orient', 'auto');
  const path = document.createElementNS(ns, 'path'); path.setAttribute('d', 'M0,0L10,5L0,10z'); path.style.fill = 'var(--accent)';
  marker.append(path); defs.append(marker); svg.append(defs);
}
function previewCropPanel(st, artifact){
  const crop = previewCrop(st.marks); if (!crop) return null;
  const box = el('div', 'preview-crop');
  if (['image/png', 'image/svg+xml'].includes(artifact.media)) {
    const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', `${crop.x} ${crop.y} ${crop.width} ${crop.height}`); svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', `Crop at ${crop.x}, ${crop.y}, ${crop.width} by ${crop.height}`);
    previewArrowDefs(svg);
    const image = document.createElementNS(ns, 'image'); image.setAttribute('x', '0'); image.setAttribute('y', '0');
    image.setAttribute('width', '800'); image.setAttribute('height', '500');
    image.setAttribute('href', `/api/run/${st.id}/preview-content?artifact=${encodeURIComponent(artifact.id)}&version=${previewVersion(st, artifact).version}`);
    svg.append(image);
    for (const mark of st.marks) { const node = previewSvgMark(mark); previewSetMark(node, mark); svg.append(node); }
    box.append(svg);
  }
  box.append(el('div', null, `Crop ${crop.width} × ${crop.height} at (${crop.x}, ${crop.y}) · ${crop.zoom}×`));
  return box;
}
function previewToast(text, undo){
  const toast = el('div', 'toast'); toast.setAttribute('role', 'status');
  const body = el('div', 'tb', text); toast.append(body);
  if (undo) {
    const button = el('button', 'ghost small', 'Undo'); button.type = 'button';
    button.onclick = async () => { await undo(); toast.remove(); }; toast.append(button);
  }
  const close = el('button', 'icon ghost x', '×'); close.type = 'button'; close.setAttribute('aria-label', 'Dismiss');
  close.onclick = () => toast.remove(); toast.append(close);
  const host = document.getElementById('toasts');
  if (host && typeof toastLife === 'function') host.append(toastLife(toast, 10000));
  else if (typeof announce === 'function') announce(text);
}

function previewTabs(st){
  const bar = el('div', 'preview-atabs'); bar.setAttribute('role', 'tablist'); bar.setAttribute('aria-label', 'Artifacts');
  const groups = new Map();
  st.data.artifacts.forEach((a, i) => { const root = a.from || a.id; if (!groups.has(root)) groups.set(root, []); groups.get(root).push({a, i}); });
  let gi = 0;
  for (const [root, members] of groups) {
    const grouped = members.length > 1 || members[0].a.from;
    const rootName = grouped ? (st.data.artifacts.find(a => a.id === root) || members[0].a).name.replace(/\.\w+$/, '') : '';
    const box = el('div', 'preview-agroup'); box.style.setProperty('--group-color', previewGroupColors[gi++ % previewGroupColors.length]);
    if (grouped) {
      const label = el('button', 'preview-agroup-label', `${rootName} · ${members.length}`); label.type = 'button'; label.title = 'Linked artifacts: collapse or expand';
      label.setAttribute('aria-expanded', String(!st.collapsed.has(root))); label.setAttribute('aria-label', `Linked artifacts ${rootName}`);
      label.onclick = () => {
        if (st.collapsed.has(root)) st.collapsed.delete(root);
        else {
          st.collapsed.add(root);
          if (members.some(m => m.i === st.current)) {
            const outside = st.data.artifacts.findIndex((a, i) => !members.some(m => m.i === i));
            if (outside >= 0) st.current = outside;
          }
        }
        previewDraw(st);
      };
      box.append(label);
    }
    if (grouped && st.collapsed.has(root)) { bar.append(box); continue; }
    for (const {a, i} of members) {
      const b = el('button', 'preview-atab'); b.type = 'button'; b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', String(i === st.current)); b.tabIndex = i === st.current ? 0 : -1; b.title = `${a.kind}: ${a.name}`;
      b.append(el('span', 'fmt', previewFormats[a.media] || 'FILE'), el('span', null, a.name));
      if (a.live && st.running && previewVersion(st, a).version === (a.latest_version || 1)) b.append(el('span', 'live-dot'));
      b.onclick = () => { st.current = i; st.marks = []; st.selected.clear(); previewDraw(st); };
      box.append(b);
    }
    bar.append(box);
  }
  const tabs = [...bar.querySelectorAll('.preview-atab')];
  tabs.forEach((b, i) => { b.onkeydown = e => {
    const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
    if (step) { e.preventDefault(); const next = tabs[(i + step + tabs.length) % tabs.length]; next.focus(); next.click(); }
  }; });
  return bar;
}
function previewSetVersion(st, artifact, number){
  if (artifact.from && artifact.follows) {
    const source = st.data.artifacts.find(a => a.id === artifact.from);
    if (source) return previewSetVersion(st, source, number);
  }
  st.versions[artifact.id] = number;
  for (const follower of st.data.artifacts.filter(a => a.from === artifact.id && a.follows)) {
    const match = follower.versions.find(v => v.source_version === number) || follower.versions.at(-1);
    if (match) st.versions[follower.id] = match.version;
  }
}
function previewVersionBar(st, artifact){
  const row = el('div', 'preview-version'), current = previewVersion(st, artifact), latest = artifact.latest_version || 1;
  const running = st.running;
  const state = current.version < latest ? 'Earlier version' : current.final ? 'Final' : running ? 'Live' : latest > 1 ? 'Latest' : 'Final';
  row.append(el('span', 'preview-chip', state));
  const slider = el('input'); slider.type = 'range'; slider.min = 1; slider.max = Math.max(1, latest); slider.value = current.version; slider.disabled = latest <= 1; slider.setAttribute('aria-label', `Version of ${artifact.name}`);
  slider.oninput = () => { previewSetVersion(st, artifact, Number(slider.value)); previewDraw(st); };
  row.append(slider, el('span', 'dim', `${current.version} / ${latest}`));
  const steps = el('div', 'steps'); for (const v of artifact.versions) steps.append(el('span', null, v.step || `v${v.version}`)); row.append(steps);
  if (artifact.from && artifact.follows) {
    const source = st.data.artifacts.find(a => a.id === artifact.from);
    row.append(el('span', 'dim', `follows ${source?.name || artifact.from}`));
  }
  return row;
}
function previewSelect(st, name, additive){
  if (additive) { if (st.selected.has(name)) st.selected.delete(name); else st.selected.add(name); }
  else if (st.selected.size === 1 && st.selected.has(name)) st.selected.clear();
  else { st.selected.clear(); st.selected.add(name); }
  previewDraw(st);
}
async function previewStage(st, artifact, version){
  const stage = el('div', 'preview-stage'); stage.dataset.render = `${st.id}:${artifact.id}:${version.version}:${st.marks.length}`;
  const url = `/api/run/${st.id}/preview-content?artifact=${encodeURIComponent(artifact.id)}&version=${version.version}`;
  if (artifact.media === 'model/step' && typeof modelViewer === 'function') {
    if (!version.viewer) stage.append(el('div', 'dim', 'The 3D view is not recorded for this version.'));
    else stage.append(modelViewer({run_id: st.id}, {key: version.viewer, label: `${artifact.name} v${version.version}`}, false,
      {selected: st.selected, onSelect: (name, additive) => previewSelect(st, name, additive)}));
  }
  else if (artifact.media === 'application/pdf') { const frame = el('iframe'); frame.src = url; frame.title = artifact.name; stage.append(frame); }
  else if (artifact.media === 'text/markdown') {
    const response = await fetch(url, {headers: {'X-Haskap-Session': SESSION}}); const box = el('div', 'md'); box.append(md(await response.text())); stage.append(box);
  } else {
    const img = el('img'); img.alt = artifact.name; img.src = url; stage.append(img);
  }
  if (artifact.anchor === 'drawing') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); svg.classList.add('preview-marks'); svg.setAttribute('viewBox', '0 0 800 500');
    svg.tabIndex = 0; svg.setAttribute('aria-label', 'Markup surface. Arrow keys move the cursor; Space starts or finishes a mark; Escape cancels.');
    previewArrowDefs(svg);
    for (const m of st.marks) { const node = previewSvgMark(m); previewSetMark(node, m); svg.append(node); }
    previewWireMarkup(st, svg); stage.append(svg);
  }
  return stage;
}
function previewWireMarkup(st, svg){
  let current = null, cursor = [400, 250];
  const point = e => { const r = svg.getBoundingClientRect(); return [Math.round((e.clientX - r.left) / r.width * 800), Math.round((e.clientY - r.top) / r.height * 500)]; };
  svg.addEventListener('pointerdown', e => { e.preventDefault(); svg.setPointerCapture(e.pointerId); current = {type: st.tool, points: [point(e)]}; });
  svg.addEventListener('pointermove', e => { if (!current) return; current.points.push(point(e)); });
  svg.addEventListener('pointerup', e => { if (!current) return; current.points.push(point(e)); st.marks.push(current); current = null; previewDraw(st); });
  svg.addEventListener('pointercancel', () => { current = null; });
  svg.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault(); if (st.marks.length) { st.marks.pop(); previewDraw(st); } return;
    }
    if (e.key === 'Escape') { current = null; return; }
    const delta = {ArrowLeft: [-10, 0], ArrowRight: [10, 0], ArrowUp: [0, -10], ArrowDown: [0, 10]}[e.key];
    if (delta) {
      e.preventDefault(); cursor = [Math.max(0, Math.min(800, cursor[0] + delta[0])), Math.max(0, Math.min(500, cursor[1] + delta[1]))];
      if (current) current.points.push([...cursor]); return;
    }
    if (e.key === ' ') {
      e.preventDefault();
      if (!current) current = {type: st.tool, points: [[...cursor]]};
      else { current.points.push([...cursor]); st.marks.push(current); current = null; previewDraw(st); }
    }
  });
}
function previewNotes(st, artifact){
  const box = el('aside', 'preview-notes'); box.setAttribute('aria-label', `Notes on ${artifact.name}`);
  box.append(el('h3', null, `Notes on ${artifact.name}`));
  const draft = el('textarea'); draft.rows = 3; draft.value = st.text; draft.placeholder = 'What needs to change?'; draft.setAttribute('aria-label', 'Note text');
  draft.oninput = () => { st.text = draft.value; };
  box.append(draft);
  if (artifact.anchor === 'part') {
    const catalog = previewVersion(st, artifact).parts || [], current = st.assemblyPath.at(-1) || '';
    const rows = current ? catalog.filter(p => p.parent === current) : catalog;
    const selected = el('div', 'preview-selected');
    selected.append(el('span', 'dim', current ? `Inside ${current}:` : 'Select parts or sub-assemblies:'));
    if (current) {
      const back = el('button', 'ghost small', 'Back'); back.type = 'button';
      back.onclick = () => { st.assemblyPath.pop(); previewDraw(st); }; selected.append(back);
    }
    for (const part of rows) {
      const label = el('label', 'preview-chip'); const input = el('input'); input.type = 'checkbox';
      input.checked = st.selected.has(part.name);
      input.onchange = () => previewSelect(st, part.name, true);
      label.append(input, part.name); selected.append(label);
      if (part.kind === 'assembly') {
        const into = el('button', 'ghost small', `Step into ${part.name}`); into.type = 'button';
        into.onclick = () => { st.assemblyPath.push(part.name); previewDraw(st); }; selected.append(into);
      }
    }
    if (!rows.length) selected.append(el('span', 'dim', 'Use the model to select parts and sub-assemblies.'));
    box.append(selected);
    if (st.selected.size) box.append(el('div', 'preview-linked', `Selected: ${[...st.selected].join(', ')}`));
    const clear = el('button', 'ghost small', 'Clear selection'); clear.type = 'button'; clear.onclick = () => { st.selected.clear(); previewDraw(st); }; box.append(clear);
  }
  if (artifact.anchor === 'drawing') {
    const tools = el('div', 'preview-tools'); tools.setAttribute('role', 'toolbar'); tools.setAttribute('aria-label', 'Marking tools');
    for (const tool of ['pen', 'arrow', 'box']) { const b = el('button', 'ghost small', tool[0].toUpperCase() + tool.slice(1)); b.type = 'button'; b.setAttribute('aria-pressed', String(st.tool === tool)); b.onclick = () => { st.tool = tool; previewDraw(st); }; tools.append(b); }
    const undo = el('button', 'ghost small', 'Undo mark'); undo.type = 'button'; undo.disabled = !st.marks.length; undo.onclick = () => { st.marks.pop(); previewDraw(st); }; tools.append(undo);
    const clear = el('button', 'ghost small', 'Clear marks'); clear.type = 'button'; clear.disabled = !st.marks.length; clear.onclick = () => { st.marks = []; previewDraw(st); }; tools.append(clear); box.append(tools);
    const crop = previewCropPanel(st, artifact); if (crop) box.append(crop);
    const hits = previewResolved(st, artifact); if (hits.length) box.append(el('div', null, 'Points at: ' + hits.map(h => h.label).join(', ')));
  }
  const add = el('button', 'primary small', 'Add note'); add.type = 'button'; add.disabled = artifact.anchor === 'none';
  add.onclick = async () => {
    const anchor = previewAnchor(st, artifact); st.anchors.set(artifact.id, anchor);
    await post(`/api/run/${st.id}/annotations`, {action: 'create', text: st.text, anchors: [...st.anchors.values()], request_id: `note-${st.id}-${Date.now()}`});
    st.text = ''; st.marks = []; st.selected.clear(); st.anchors.clear(); await previewRefresh(st);
  };
  const link = el('button', 'ghost small', 'Link another place'); link.type = 'button'; link.onclick = () => { st.anchors.set(artifact.id, previewAnchor(st, artifact)); st.current = (st.current + 1) % st.data.artifacts.length; previewDraw(st); };
  box.append(add, link);
  const notes = st.data.annotations.filter(n => n.anchors.some(a => a.artifact === artifact.id));
  if (notes.length) box.append(el('h4', null, 'Saved notes'));
  for (const note of notes) {
    const card = el('div', 'preview-note'); card.append(el('div', 'meta', `${note.author} · ${note.status} · ${note.anchors.length > 1 ? 'linked' : 'v' + note.anchors[0].version}`), el('div', null, note.text)); box.append(card);
  }
  const findings = st.data.findings || [];
  if (findings.length) {
    box.append(el('h4', null, 'Agent findings (read-only)'));
    for (const f of findings) { const card = el('div', 'preview-note preview-finding'); card.append(el('div', 'meta', `${f.agent} · ${f.verdict || 'finding'}`), el('div', null, f.text || f.findings.join('; '))); box.append(card); }
  }
  const clearThis = el('button', 'ghost small', 'Clear this artifact'); clearThis.type = 'button';
  clearThis.onclick = async () => {
    const local = {marks: st.marks, selected: new Set(st.selected), text: st.text};
    const out = await post(`/api/run/${st.id}/annotations`, {action: 'clear', artifact: artifact.id});
    st.marks = []; st.selected.clear(); st.text = '';
    previewToast('Cleared this artifact.', async () => {
      await post(`/api/run/${st.id}/annotations`, {action: 'undo', transaction: out.transaction});
      st.marks = local.marks; st.selected = local.selected; st.text = local.text; await previewRefresh(st);
    });
    await previewRefresh(st);
  };
  const clearAll = el('button', 'ghost small', 'Clear all in run'); clearAll.type = 'button';
  clearAll.onclick = async () => {
    const local = {marks: st.marks, selected: new Set(st.selected), text: st.text, anchors: new Map(st.anchors)};
    const out = await post(`/api/run/${st.id}/annotations`, {action: 'clear', all_run: true});
    st.marks = []; st.selected.clear(); st.text = ''; st.anchors.clear();
    previewToast('Cleared every note in this run.', async () => {
      await post(`/api/run/${st.id}/annotations`, {action: 'undo', transaction: out.transaction});
      st.marks = local.marks; st.selected = local.selected; st.text = local.text; st.anchors = local.anchors;
      await previewRefresh(st);
    });
    await previewRefresh(st);
  };
  box.append(clearThis, clearAll);
  const running = st.running;
  if (running) {
    const send = el('button', 'primary', 'Send to the agent now'); send.type = 'button'; send.disabled = !st.data.annotations.some(n => n.status === 'draft');
    send.onclick = async () => { for (const note of st.data.annotations.filter(n => n.status === 'draft')) await post(`/api/run/${st.id}/annotations`, {action: 'steer', note_id: note.id}); await previewRefresh(st); }; box.append(send);
  } else {
    const count = st.data.annotations.length;
    const back = el('button', 'primary', `Send back · ${count} note${count === 1 ? '' : 's'}`); back.type = 'button'; back.disabled = !count;
    const requestId = st.data.person_review?.request_id || '';
    back.onclick = async () => { await post(`/api/run/${st.id}/person-review`, {action: 'sent_back', notes: st.data.annotations.map(n => n.id), request_id: requestId || `back-${st.id}-${Date.now()}`}); await previewRefresh(st); };
    const approve = el('button', 'secondary', 'Approve'); approve.type = 'button';
    approve.onclick = async () => {
      if (st.data.status === 'awaiting_approval') { selectTab('approve'); return; }
      await post(`/api/run/${st.id}/person-review`, {action: 'approved', notes: st.data.annotations.map(n => n.id), request_id: requestId || `approve-${st.id}-${Date.now()}`}); await previewRefresh(st);
    };
    box.append(back, approve);
  }
  return box;
}
async function previewDraw(st){
  const draw = (st.drawSeq || 0) + 1; st.drawSeq = draw;
  const artifact = previewArtifact(st); if (!artifact) { st.root.textContent = 'No viewable artifacts in this run.'; return; }
  const version = previewVersion(st, artifact);
  st.root.textContent = '';
  st.root.append(previewTabs(st));
  const main = el('div', 'preview-main'), left = el('div', 'preview-stagecol');
  const meta = el('div', 'preview-abar'); meta.append(el('span', null, `${artifact.kind} · ${version.step || artifact.step} · ${artifact.agent || 'Haskap'}`));
  if (artifact.from) meta.append(el('span', null, `Linked to ${artifact.from}`));
  const stage = await previewStage(st, artifact, version);
  if (draw !== st.drawSeq) return;
  left.append(meta, previewVersionBar(st, artifact), stage);
  main.append(left, previewNotes(st, artifact)); st.root.append(main);
}
async function previewRefresh(st){
  st.data = await api(`/api/run/${st.id}/preview`); st.revision = st.data.revision;
  if (st.current >= st.data.artifacts.length) st.current = 0;
  await previewDraw(st);
}
function previewPanel(lv){
  const st = previewState(lv); st.running = lv.running;
  st.data = lv.preview || {artifacts: [], annotations: [], findings: [], person_review: {state: 'pending'}};
  st.root = el('section', 'preview-shell'); st.root.setAttribute('aria-label', 'Preview');
  st.root.addEventListener('keydown', e => {
    if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'z'
        || e.target.closest('input,textarea,select,.preview-marks,[contenteditable=true]')) return;
    if (st.marks.length) { e.preventDefault(); st.marks.pop(); previewDraw(st); }
  });
  previewDraw(st).catch(e => { st.root.textContent = String(e); });
  return st.root;
}
