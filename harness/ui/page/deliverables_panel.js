// harness/ui/page/deliverables_panel.js
// Purpose: The Workspace panel's Deliverables tab (page/workspace_panel.js): what the run made, read like a
//   page from the first step to the last. A deliverable is what one step of the plan was for: its number and
//   short name as the plan has them, who made it, what it said it made in its own words (its last message,
//   harness.host.deliverables said), and then the thing itself: a document's first part, pictures, a video or
//   sound to play, a 3D model, slides or a PDF, the first rows of what was found, the files a code change
//   touched, and the web page it built, running
//   (harness.ui.site_view). Pressed, each opens whole in its viewer. Then, by name alone, the steps still to come, or once the
//   run is over those that made nothing. A run that made nothing at all says so once, with where to see why.
//   Each heading folds its deliverable; with many, the latest are open and they can be searched.
// Used by: page/conversation_run.js (dlDraw, each time what the run made was read: page/entry_run.js
//   erFilesRead). Things are drawn by page/results.js (resultViewer, resultFetch, resultPicture), opened by page/entry_run.js
//   (erOpen, erOpenSet, erOpenDiff); what is open is kept by page/workspace_panel.js (wsFolds).

const DL_CSS = `
.dl-list{display:grid;gap:0;min-width:0}
.dl-step{min-width:0;padding:16px 0 20px}.dl-step + .dl-step,.dl-rest{border-top:1px solid var(--line-soft)}.dl-step:first-child{padding-top:2px}.dl-step[hidden]{display:none}
.dl-step h3{margin:0;font:inherit}
.dl-head{display:grid;grid-template-columns:22px minmax(0,1fr) 14px;gap:1px 10px;width:100%;padding:2px 0;border:0;background:none;color:inherit;font:inherit;text-align:start;align-items:baseline;cursor:pointer;min-height:0;scroll-margin-top:12px}.dl-head:hover{background:none}
.dl-head:hover b{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--dim)}
.dl-n{color:var(--dim);font-size:15px;font-variant-numeric:tabular-nums}.dl-head b{font-size:15.5px;font-weight:650;overflow-wrap:anywhere}.dl-head .ui-chev{align-self:center}
.dl-who{grid-column:2;color:var(--dim);font-size:12.5px;display:flex;flex-wrap:wrap;gap:2px 8px;align-items:center}.dl-who .er-dv-check{grid-column:auto}
.dl-body{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;padding:10px 0 0 32px;min-width:0}.dl-body[hidden]{display:none}[dir=rtl] .dl-body{padding:10px 32px 0 0}
.dl-said{font-size:14px;min-width:0;overflow-wrap:anywhere}.dl-said .md > :first-child,.dl-show .md > :first-child{margin-top:0}.dl-said .md > :last-child{margin-bottom:0}.dl-show .md :is(h1,h2,h3,h4){font-size:15px;font-weight:650;margin-bottom:4px}
.dl-said[data-more]{max-height:180px;overflow:hidden;-webkit-mask-image:linear-gradient(#000 60%,transparent);mask-image:linear-gradient(#000 60%,transparent)}
.dl-thing{display:grid;grid-template-columns:minmax(0,1fr);gap:6px;min-width:0}.dl-thing[data-picked=true] .dl-show{border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
.dl-cap{display:flex;flex-wrap:wrap;align-items:center;gap:2px 8px;margin:0;font-size:12.5px;color:var(--dim);min-height:26px}.dl-cap > b{color:var(--ink);font-weight:600}
.dl-cap .ws-ib{margin-inline-start:auto;border:0;background:none;min-height:26px;min-width:30px;padding:0}.dl-cap .add{color:var(--st-completed)}.dl-cap .del{color:var(--st-failed)}
.dl-show{border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));background:var(--raised);overflow:hidden;min-width:0;position:relative}
/* A long one shows its first part, fading into the words that open it. */
.dl-clip{max-height:250px;overflow:hidden;padding:14px 16px;font-size:13.5px}.dl-show[data-more] .dl-clip{-webkit-mask-image:linear-gradient(#000 60%,transparent);mask-image:linear-gradient(#000 60%,transparent)}
.dl-clip .res-table,.dl-clip pre{max-height:none;overflow:hidden}.dl-clip pre{padding:0;background:none}
.dl-all{display:block;width:100%;padding:9px 16px;border:0;border-top:1px solid var(--line-soft);border-radius:0;background:none;color:var(--link);font:inherit;font-size:13px;text-align:start;cursor:pointer;min-height:38px}.dl-all:hover{background:var(--panel)}
.dl-live{padding:10px}.dl-live video,.dl-live audio{width:100%;max-height:340px;display:block;border-radius:min(8px,var(--r-cap))}.dl-live .res-frame{height:320px;border:0}.dl-live .dim{font-size:12.5px;margin:6px 2px 0}
.dl-show [data-part=result-download]{display:none}
.dl-pics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}.dl-pics[data-one]{grid-template-columns:minmax(0,1fr)}
.dl-pic{position:relative;padding:0;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));overflow:hidden;background:var(--panel);cursor:pointer;aspect-ratio:4/3;min-height:0;min-width:0}.dl-pics[data-one] .dl-pic{aspect-ratio:auto;min-height:120px}
.dl-pic img{width:100%;height:100%;object-fit:cover;object-position:top;display:block}.dl-pics[data-one] .dl-pic img{height:auto;max-height:360px;object-fit:contain}.dl-pic:hover{border-color:var(--accent-ring)}
.dl-pic .dl-left{position:absolute;inset:0;display:grid;place-items:center;background:color-mix(in srgb,var(--bg) 72%,transparent);color:var(--ink);font-weight:650;font-size:16px}
.dl-files{list-style:none;margin:0;padding:6px 0}.dl-files li{display:flex;gap:10px;align-items:baseline;padding:4px 16px;font-size:12.5px;min-width:0}.dl-files .dl-path{font-family:var(--mono);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dl-files .add{color:var(--st-completed)}.dl-files .del{color:var(--st-failed)}
.dl-files button{border:0;background:none;padding:0;min-height:0;font:inherit;color:inherit;text-align:start;cursor:pointer}.dl-files button:hover{text-decoration:underline;text-underline-offset:3px}
.dl-site-stage{position:relative;aspect-ratio:16/10;background:#fff}.dl-site{direction:ltr;position:relative;overflow:hidden;background:#fff;min-width:0}.dl-site-stage > .dl-site{position:absolute;inset:0}.dl-site iframe{display:block;border:0;transform-origin:0 0;background:#fff}
.dl-site-cover{position:absolute;inset:0;width:100%;height:100%;min-height:0;padding:0;border:0;border-radius:0;background:transparent;cursor:zoom-in}.dl-site-cover:hover{background:transparent}.dl-site-no{margin:0;padding:24px;color:#555}
.modal.er-pop.dl-site-pop .sheet{width:min(1360px,100%);max-width:none;height:min(920px,94vh);max-height:94vh;display:flex;flex-direction:column}.modal.er-pop.dl-site-pop .sheet > .body{flex:1;min-height:0;display:grid;justify-items:center;overflow:hidden}
.dl-site-pop .dl-site{width:100%;height:100%;min-height:0;border:1px solid var(--line);border-radius:min(12px,var(--r-cap))}.dl-site-pop .dl-site[data-width=phone]{width:min(390px,100%);height:min(844px,100%)}
.dl-site-bar{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center;padding:4px 20px 0;font-size:13px}.dl-site-bar .link{margin-inline-start:auto}.dl-site-width{border:0;background:none;padding:0;min-height:32px;color:var(--dim);font:inherit;cursor:pointer}.dl-site-width:hover{background:none;color:var(--ink)}.dl-site-width[aria-pressed=true]{color:var(--ink);font-weight:600}
.dl-now{display:flex;gap:8px;align-items:center;margin:0;color:var(--dim);font-size:13px}.dl-now .st-ic{width:16px;height:16px}
.dl-rest{padding:16px 0 4px}.dl-rest h3{margin:0 0 6px;font-size:13px;font-weight:600;color:var(--dim)}.dl-rest ol{list-style:none;margin:0;padding:0}.dl-rest li{display:grid;grid-template-columns:22px minmax(0,1fr);gap:10px;padding:3px 0;color:var(--dim);font-size:13.5px;overflow-wrap:anywhere}
.dl-none{display:grid;justify-items:start;gap:6px;padding:8px 0 14px}.dl-none h3{margin:0;font-size:16px}.dl-none p{margin:0 0 6px;color:var(--dim)}
`;
(() => { const s = document.createElement('style'); s.id = 'deliverables-panel-css'; s.textContent = DL_CSS; document.head.append(s); })();

// How many pictures, files of a change and files of a set are shown before "Show all".
const DL_PICS = 6, DL_FILES = 5;
// How tall what a step said may be, in pixels, before it is folded.
const DL_SAID = 230;
// More deliverables than this, and they can be searched.
const DL_FIND = 8;

// Draws what is asked for when e comes near what is in view (a long run's things are fetched as they are read).
const dlSeen = new IntersectionObserver(es => { for (const x of es) if (x.isIntersecting) { dlSeen.unobserve(x.target); const f = x.target.dlWhen; x.target.dlWhen = null; if (f) f(); } }, {rootMargin: '300px'});
function dlWhenSeen(e, draw){ e.dlWhen = draw; dlSeen.observe(e); return e; }

// Returns: deliverable d's name as it is said: its output's name in words ("test_report": "Test report").
function dlName(d){ if (d.view === 'code-diff') return T('Code change'); const t = String(d.name || '').replace(/[-_]+/g, ' ').trim(); return t ? t[0].toUpperCase() + t.slice(1) : T('File'); }

// Draws in box what run me (its crRun: me.dv as erFilesRead gave it, me.pick a deliverable to show) made, a
// section for each step that made something or is at work, then the others by name (over: the run makes
// nothing more). A section whose contents are the same is left as it is, so a video plays on. Returns how many
// deliverables are made.
function dlDraw(box, me, over){
  const groups = me.dv.groups.map((g, i) => ({g, n: i + 1, s: (me.v.stages || []).find(x => x.id === g.node)})), all = groups.flatMap(x => x.g.deliverables);
  const working = g => g.state === 'working' && !over, has = g => g.deliverables.some(erReady) || working(g);
  const shown = groups.filter(x => has(x.g)), rest = groups.filter(x => !has(x.g) && x.g.deliverables.length), key = x => 'd:' + me.rid + ':' + x.g.node, again = () => dlDraw(box, me, over);
  const long = shown.length > DL_FIND, pick = me.pick; me.pick = '';
  if (!box.dl) { const top = el('div', 'dl-top'), list = el('div', 'dl-list'), foot = el('div'); box.textContent = ''; box.append(top, list, foot); box.dl = {top, list, foot, kept: new Map(), q: ''}; }
  const b = box.dl;
  shown.forEach((x, i) => { if (pick && x.g.deliverables.some(d => d.id === pick)) wsSetOpen(key(x), true); wsIsOpen(key(x), !long || i >= shown.length - 2); });
  // Its search, and everything opened or folded at once, where there are many.
  if (!long) b.top.textContent = '';
  else {
    if (!b.find) { b.find = el('input'); b.find.type = 'search'; b.find.placeholder = T('Search deliverables'); b.find.setAttribute('aria-label', T('Search deliverables')); b.find.dataset.part = 'run-files-search'; b.find.oninput = () => { b.q = b.find.value.trim().toLowerCase(); dlFind(b); }; }
    const bar = b.bar || (b.bar = el('div', 'ws-fold')); if (bar.parentNode !== b.top) b.top.append(b.find, bar);
    bar.textContent = ''; bar.append(wsFoldAll(bar, shown.map(key), again));
  }
  const keep = new Map(); let at = b.list.firstChild;
  for (const x of shown) {
    const open = wsFolds.get(key(x)), code = x.g.deliverables.some(d => d.view === 'code-diff') ? erStepChange(me, x.g.node) : null;
    const sig = JSON.stringify([x.n, x.s && crStageHead(me.v, x.s), x.g.said, (x.g.site || {}).digest, x.g.state, x.g.check, over, open, code && [code.n, code.added, code.removed, code.lines, (code.files || []).map(f => [f.path, f.added, f.removed])],
      x.g.deliverables.map(d => [d.id, d.version, d.in_progress, d.pending, d.earlier.length, d.progress, d.items.map(i => [i.n, i.sha256, i.name])])]);
    const was = b.kept.get(x.g.node); let e = was && was.sig === sig ? was.e : dlStep(me, x, code, {open, over, key: key(x), turn: () => { wsSetOpen(key(x), !wsFolds.get(key(x))); again(); wsFocusKey(b.list, key(x)); }});
    keep.set(x.g.node, {sig, e});
    if (was && was.e !== e && was.e.parentNode) { if (at === was.e) at = was.e.nextSibling; const had = was.e.contains(document.activeElement); was.e.replaceWith(e); if (had) wsFocusKey(b.list, key(x)); if (at === e) at = e.nextSibling; }
    else if (e === at) at = at.nextSibling; else b.list.insertBefore(e, at);
  }
  for (const [k, v] of b.kept) if (!keep.has(k)) v.e.remove();
  b.kept = keep; dlFind(b);
  dlRest(b.foot, me, shown, rest, over);
  if (me.dv.others.length) { const o = el('button', 'link small', T('Other results ({n})', {n: me.dv.others.length})); o.type = 'button'; o.dataset.part = 'run-others';
    o.onclick = () => { const s = erPop(T('Other results')); for (const x of me.dv.others) s.body.append(resultCard(me.rid, x)); }; b.foot.append(o); }
  if (pick) { const r = [...b.list.querySelectorAll('[data-dv]')].find(x => x.dataset.dv === pick); for (const x of b.list.querySelectorAll('[data-picked]')) delete x.dataset.picked;
    if (r) { r.dataset.picked = 'true'; requestAnimationFrame(() => r.closest('.dl-step').scrollIntoView({block: 'start'})); } }
  return all.filter(erReady).length;
}

// Shows only the sections the search's words are in.
function dlFind(b){ for (const s of b.list.children) s.hidden = !!b.q && !s.textContent.toLowerCase().includes(b.q); }

// The steps that made nothing, by number and name in foot: still to come, or not made once the run is over; a
// run that has made nothing at all says so, with where to see why.
function dlRest(foot, me, shown, rest, over){
  foot.textContent = '';
  if (!shown.length) {
    const fl = over && me.v.failure, d = el('div', 'dl-none'); d.dataset.part = 'run-none';
    d.append(el('h3', null, over ? T('This run made nothing') : T('Nothing made yet')));
    const s = fl && (me.v.stages || []).find(x => x.id === fl.node), n = s ? me.dv.groups.findIndex(g => g.node === s.id) + 1 : 0;
    if (fl) d.append(el('p', null, n ? T('It failed at step {n}, {name}.', {n, name: crStageHead(me.v, s)[0].replace(/…$/, '')}) : T('It failed before it finished.')));
    else if (!over) d.append(el('p', null, T('What each step makes shows here as it is made.')));
    if (fl) { const b = el('button', 'primary small', T('See what went wrong')); b.type = 'button'; b.dataset.part = 'run-none-why'; b.onclick = () => wsOpen('workflow'); d.append(b); }
    foot.append(d);
  }
  if (!rest.length) return;
  const sec = el('section', 'dl-rest'), ol = el('ol'); sec.dataset.part = 'run-rest'; sec.dataset.state = over ? 'not_made' : 'to_come';
  sec.append(el('h3', null, over ? shown.length ? T('Not made') : T('What it would have made') : T('Still to come')));
  for (const x of rest) { const li = el('li'); li.dataset.part = 'run-next'; li.dataset.node = x.g.node; li.append(el('span', null, String(x.n)), el('span', null, (x.s ? crStageHead(me.v, x.s) : [x.g.entry_name])[0])); ol.append(li); }
  sec.append(ol); foot.append(sec);
}

// The section of step x ({g, n, s}) of run me (code: its part of the code change, or null), o: {open, over, key,
// turn() (its heading pressed)}.
function dlStep(me, x, code, o){
  const g = x.g, [title, who] = x.s ? crStageHead(me.v, x.s) : [g.entry_name, ''], sec = el('section', 'dl-step'), h = el('h3'), b = el('button', 'dl-head'), by = el('span', 'dl-who'), body = el('div', 'dl-body');
  sec.dataset.part = 'run-group'; sec.dataset.node = g.node;
  b.type = 'button'; b.dataset.part = 'fold'; b.dataset.key = o.key; b.setAttribute('aria-expanded', String(o.open)); b.onclick = o.turn;
  const check = erCheck(['passed', 'failed', 'not_reviewed'].includes(g.check) ? g.check : '', g.check_words);
  if (who) by.append(el('span', null, who)); if (check) by.append(check);
  b.append(el('span', 'dl-n', String(x.n)), el('b', null, title), uiChevron()); if (by.childNodes.length) b.append(by); h.append(b); sec.append(h, body);
  body.hidden = !o.open; if (!o.open) return sec;
  if (g.said) { const p = el('div', 'dl-said'); p.dataset.part = 'run-said-made'; p.append(md(g.said)); body.append(p); dlFold(p); }
  if (g.site && DL_HERE) body.append(dlSite(me, g, title));
  const going = g.state === 'working' && !o.over, dels = g.deliverables.filter(d => erReady(d) || (d.in_progress && !o.over && (d.items.length || (d.view === 'code-diff' && code && code.n))));
  // (A step that may change code and did not says nothing of it beside what it did make.)
  for (const d of dels) if (d.view !== 'code-diff' || (code && code.n) || dels.length === 1) body.append(dlThing(me, g, d, code));
  if (going) { const p = el('p', 'dl-now'); p.dataset.part = 'run-now'; p.append(window.HaskapStatus.icon('running'), T('Working now')); body.append(p); }
  return sec;
}

// Whether this browser is on the computer Haskap runs on: only there can a step's page be shown (its address, a name
// under localhost, is that computer).
const DL_HERE = ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);
// The widths a page is shown at, in pixels: a computer's and a phone's.
const DL_WIDE = 1280, DL_PHONE = 390;

// Asks for the address of the page step node of run id built. Returns {url, token}, or {error}.
const dlSiteAt = (id, node) => post('/api/entry-runs/' + encodeURIComponent(id) + '/site', {node}).catch(e => ({error: String(e.message || e)}));

// Puts the page at (dlSiteAt's) in view, as a window of width pixels made as small as view is, named title; a browser
// that cannot open its address says so in view. Returns {stop()} (the page is taken out, and runs no more).
function dlSiteIn(view, id, at, width, title){
  const f = el('iframe'); f.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-modals allow-pointer-lock'); f.referrerPolicy = 'no-referrer'; f.title = title; f.dataset.part = 'run-site-frame';
  const fit = () => { const w = view.clientWidth, h = view.clientHeight; if (!w || !h) return; const by = Math.min(1, w / width), wide = width === DL_WIDE ? Math.max(width, w) : width; f.style.width = wide + 'px'; f.style.height = Math.round(h / by) + 'px'; f.style.transform = 'scale(' + by + ')'; };
  const size = new ResizeObserver(fit); size.observe(view); f.src = at.url; view.replaceChildren(f); fit();
  const late = setTimeout(async () => {
    const r = await post('/api/entry-runs/' + encodeURIComponent(id) + '/site', {token: at.token}).catch(() => null);
    if (r && r.seen === false && f.isConnected) { size.disconnect(); view.replaceChildren(el('p', 'dim dl-site-no', T('This browser can’t show the page here. Open Haskap in Chrome, Edge or Firefox to see it.'))); }
  }, 6000);
  return {stop: () => { clearTimeout(late); size.disconnect(); f.remove(); }};
}

// The web page step g of run me built, running, small: it runs only while it is in view, and a press opens it big.
function dlSite(me, g, title){
  const box = el('div', 'dl-thing'), cap = el('p', 'dl-cap'), show = el('div', 'dl-show'), view = el('div', 'dl-site'), b = dlAll(T('Open it big'), () => dlSiteBig(me.rid, g.node, title));
  box.dataset.part = 'run-site'; view.setAttribute('inert', ''); cap.append(el('b', null, T('What it looks like'))); b.dataset.part = 'run-site-open';
  const cover = el('button', 'dl-site-cover'); cover.type = 'button'; cover.setAttribute('aria-label', T('Open it big')); cover.tabIndex = -1; cover.onclick = b.onclick;
  const stage = el('div', 'dl-site-stage'); stage.append(view, cover); show.append(stage, b); box.append(cap, show);
  let on = null, asked = false;
  new IntersectionObserver(async (es, io) => {
    const seen = es[es.length - 1].isIntersecting;
    if (!seen) { asked = false; if (on) { on.stop(); on = null; } if (!box.isConnected && box.was) io.disconnect(); return; }
    box.was = true; if (on || asked) return;
    asked = true; const at = await dlSiteAt(me.rid, g.node);
    if (!asked || on) return;
    if (at.error) { box.remove(); io.disconnect(); return; }
    on = dlSiteIn(view, me.rid, at, DL_WIDE, title);
  }, {rootMargin: '200px'}).observe(stage);
  return box;
}

// Opens the page step node of run id built in a pop-up, to use: as on a computer or a phone, or in the browser.
async function dlSiteBig(id, node, title){
  const s = erPop(title, 'wide er-pop dl-site-pop'), bar = el('div', 'dl-site-bar'), view = el('div', 'dl-site'); bar.dataset.part = 'run-site-bar'; view.dataset.part = 'run-site-big';
  s.head.after(bar); s.body.append(view);
  const at = await dlSiteAt(id, node); if (at.error) { view.replaceWith(el('p', 'problem', at.error)); return; }
  let on = null;
  const turn = width => { if (on) on.stop(); view.dataset.width = width === DL_PHONE ? 'phone' : 'wide'; on = dlSiteIn(view, id, at, width, title); for (const x of bar.querySelectorAll('[data-width]')) x.setAttribute('aria-pressed', String(Number(x.dataset.width) === width)); };
  for (const [w, words] of [[DL_WIDE, T('Computer')], [DL_PHONE, T('Phone')]]) { const x = el('button', 'dl-site-width', words); x.type = 'button'; x.dataset.width = w; x.onclick = () => turn(w); bar.append(x); }
  const out = el('button', 'link small', T('Open in your browser')); out.type = 'button'; out.dataset.part = 'run-site-browser'; out.onclick = () => window.nativeOpen(at.url, '_blank', 'noopener'); bar.append(out);
  turn(DL_WIDE);
}

// Folds what a step said, p, to its first part when it is long, with Show more after it.
function dlFold(p){
  dlWhenSeen(p, () => {
    if (p.offsetHeight <= DL_SAID) return;
    p.dataset.more = ''; const b = el('button', 'link small', T('Show more')); b.type = 'button'; b.dataset.part = 'run-said-more'; b.style.justifySelf = 'start';
    b.onclick = () => { delete p.dataset.more; b.remove(); }; p.after(b);
  });
}

// Deliverable d of step g's: its name with its size or count, its earlier versions and Download, then the
// thing itself.
function dlThing(me, g, d, code){
  const id = me.rid, box = el('div', 'dl-thing'), cap = el('p', 'dl-cap'), item = d.items[d.items.length - 1] || {}, many = d.items.length > 1 || !!d.more_items, n = d.items.length + (d.more_items || 0); box.dataset.part = 'run-file'; box.dataset.dv = d.id; box.dataset.kind = d.view;
  cap.append(el('b', null, dlName(d)));
  if (d.view === 'code-diff') { const s = el('span'); s.append(code && code.n ? plural(code.n, T('{n} file', {n: code.n}), T('{n} files', {n: code.n})) : T('no file changed')); if (code && code.lines) s.append(' ', ...erLines(code)); cap.append(s); }
  else cap.append(el('span', null, d.in_progress ? d.progress.expected ? T('{n} of {of}', {n, of: d.progress.expected}) : T('{n} so far', {n}) : many ? plural(n, T('{n} file', {n}), T('{n} files', {n})) : resultBytes(item.size)));
  if (d.version > 1) cap.append(el('span', null, T('Version {n}', {n: d.version})));
  if (d.earlier.length && d.view !== 'code-diff') { const b = el('button', 'link small', T('Earlier versions ({n})', {n: d.earlier.length})); b.type = 'button'; b.dataset.part = 'run-file-earlier'; b.onclick = () => erOpenSet(id, d, true); cap.append(b); }
  if (!many && item.n != null) cap.append(wsIconButton(resultDownload(id, {n: item.n, file: item.name}), 'save', T('Download {name}', {name: item.name})));
  box.append(cap);
  if (d.view === 'code-diff') { const v = code && code.n ? dlCode(me, g, d, code) : null; if (v && v.childNodes.length) box.append(v); return box; }
  const got = me.dv.results || new Map(), x = got.get(item.n);
  if (d.view === 'image' || (x && x.viewer === 'image')) box.append(dlPictures(id, d));
  else if (many || !x) box.append(dlFiles(id, d));
  else { const v = dlShow(id, d, x); if (v) box.append(v); }
  return box;
}

// The words at the foot of a thing that open it whole (run()).
function dlAll(words, run){ const b = el('button', 'dl-all', words); b.type = 'button'; b.dataset.part = 'run-file-open'; b.onclick = run; return b; }

// The files step g's part c of the code change touched, those that changed most first; the whole opens as its diff.
function dlCode(me, g, d, c){
  const box = el('div', 'dl-show'), ul = el('ul', 'dl-files'), open = () => erOpenDiff(me.rid, {name: T('Code change'), version: d.version, only: c.files && c.files.map(f => f.path), shared: c.shared}, g);
  const files = [...(c.files || [])].sort((a, b) => (b.added + b.removed) - (a.added + a.removed));
  for (const f of files.slice(0, DL_FILES)) { const li = el('li'), p = el('span', 'dl-path', f.status === 'removed' ? f.old_path || f.path : f.path), n = el('span'); p.title = p.textContent; n.append(...erLines(f)); li.append(p, ...(f.status === 'changed' ? [] : [el('span', 'dim', ER_DIFF_STATE[f.status] || '')]), n); ul.append(li); }
  if (files.length) box.append(ul);
  if (files.length || !d.in_progress) box.append(dlAll(T('Read the change'), open)); return box;
}

// Pictures of deliverable d, fetched as they come into view: one whole, or the first of many with how many more.
function dlPictures(id, d){
  const n = d.items.length + (d.more_items || 0), shown = d.items.slice(0, n > DL_PICS ? DL_PICS : n), grid = el('div', 'dl-pics'); if (n === 1) grid.dataset.one = '';
  shown.forEach((i, k) => {
    const b = el('button', 'dl-pic'), left = k === shown.length - 1 ? n - shown.length : 0; b.type = 'button'; b.dataset.part = 'run-file-open'; b.setAttribute('aria-label', left ? T('Show all {n}', {n}) : T('Open {name}', {name: i.name})); b.title = i.name;
    b.onclick = () => left ? erOpenSet(id, d) : erOpen(id, {name: i.name}, i.n); if (left) b.append(el('span', 'dl-left', '+' + left)); b.disabled = i.n == null;
    if (i.n != null) dlWhenSeen(b, async () => { try { const m = el('img'); m.alt = ''; await resultPicture(m, await (await resultFetch(id, i.n)).blob()); b.prepend(m); } catch (e) { if (e.message !== 'locked') b.append(el('span', 'dim', i.name)); } });
    grid.append(b);
  });
  return grid;
}

// The files of deliverable d by name, each opened by a press where Haskap can show it.
function dlFiles(id, d){
  const box = el('div', 'dl-show'), ul = el('ul', 'dl-files'), n = d.items.length + (d.more_items || 0);
  for (const i of d.items.slice(0, DL_FILES)) { const li = el('li'), can = d.renderable && i.n != null, p = el(can ? 'button' : 'span', 'dl-path', i.name); if (can) { p.type = 'button'; p.dataset.part = 'run-file-open'; p.onclick = () => erOpen(id, {name: i.name}, i.n); } li.append(p, el('span', 'dim', resultBytes(i.size))); ul.append(li); }
  box.append(ul); if (n > DL_FILES) box.append(dlAll(T('Show all {n}', {n}), () => erOpenSet(id, d))); return box;
}

// Result x of deliverable d as its viewer draws it: what plays or turns whole, what is read its first part. null
// for a file that is only downloaded.
function dlShow(id, d, x){
  if (x.viewer === 'download' || x.viewer === 'json' && d.view === 'download' && !/\.json$/i.test(x.file || '')) return null;
  const box = el('div', 'dl-show'), live = ['video', 'audio', 'web', 'model3d', 'slides', 'document'].includes(x.viewer), body = el('div', live ? 'dl-live' : 'dl-clip'); body.dataset.part = 'run-file-shown';
  const name = {name: dlName(d)}, open = dlAll(T('Open it whole'), () => erOpen(id, name, x.n)); box.append(body);
  if (x.viewer === 'json') { const li = el('button', 'dl-all', T('Open {name}', {name: x.file})); li.type = 'button'; li.dataset.part = 'run-file-open'; li.onclick = () => erOpen(id, name, x.n); li.style.borderTop = '0'; body.remove(); box.append(li); return box; }
  if (!live || ['slides', 'document', 'model3d'].includes(x.viewer)) box.append(open);
  return dlWhenSeen(box, async () => {
    await resultViewer(id, x, body).catch(e => { if (e.message !== 'locked') body.append(el('p', 'res-problem', String(e.message || e))); });
    if (!live) { const more = body.scrollHeight > body.clientHeight + 4; if (more) box.dataset.more = ''; open.hidden = !more; }
  });
}
