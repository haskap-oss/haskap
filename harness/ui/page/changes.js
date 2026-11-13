// harness/ui/page/changes.js
// Purpose: Draws a run's Files tab (grouped file diffs) and Approve tab (the candidate, its Git
//   destination, its message, the criteria that need verification, the summary of what approving
//   publishes with its Technical details, and the button with Request changes beside it,
//   the stage indicator of an approved Git operation or of a revision (apvStages), the revision's
//   state once changes are requested, a past rejection, and once published the state on GitHub,
//   Mark ready for review and Merge), and the Review tab's comparison of a revised candidate with
//   the candidate it revises (revisionCompare).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html runTabs (changeTabs,
//   approveTabCandidate), defaultTab and renderRun (approveTabCandidate), selectTab (the
//   changesRefresh that changeTabs sets); page/trust.js docStates, checkItems, reviewSummary and
//   reviewTab (plural, revisionCompare).
//
// Two tabs from one /diff answer. Files: "what changed?", the files grouped
// by area, folded, and nothing about approval. A group is one line until
// opened; a file's diff is built only when the file is opened, and a file the
// preview did not reach is read when it is opened. Approve: "what exact action
// am I authorising?", shown only for a run with something to approve or
// something published: the candidate in a few lines (the Review tab has the
// why), then the Git choices the server allows (GET /api/run/<id>/git), the
// editable message, the criteria that need verification (only when some do), and
// a short summary and one button; no file list.
// Served inside the page as an inline script after index.html's own
// (harness.ui.server.page_bytes), so it uses the page's helpers (el, api, post, sentence,
// fileLines, parseDiff, errorBox, download, openReader, shortHash, selectTab, renderRun, render,
// openGithub, modelName, candidateName, standingLine, candSt, approvalOf, runLink,
// requestLimitLine), its diffCache, openFiles, changesRefresh, publishingNow, approvalNow,
// REVISION_BUSY, lastLiveKey, gh, SESSION, CAND_STATE and INTEGRITY_LABEL state,
// page/status.js's window.HaskapStatus, and page/review.js and page/trust.js functions
// (builderReport, reviewExec, finalCandidate, reviewVerdict, reviewSummary), and page/model.js's
// modelSection.
const CHG_CSS = `
#panel-approve .publish > h2{margin-bottom:6px}
/* The Files list's screen-reader heading (.sr-only, absolute) stays inside the page's scroller; placed
   against the viewport it made the document itself scroll. */
#panel-files > [data-part=change-files]{position:relative}
.chg-areas{font-size:13.5px;overflow-wrap:anywhere}
.chg-areas b{font-weight:600}
.chg-line{font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.chg-verdict{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 10px;padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-box,8px)}
.chg-verdict[data-tone=ok]{border-left:4px solid var(--st-completed)}
.chg-verdict[data-tone=warn]{border-left:4px solid var(--st-warning)}
.chg-verdict[data-tone=err]{border-left:4px solid var(--st-failed)}
.chg-verdict .vword{font-weight:600}
.chg-verdict .vwhy{min-width:0;overflow-wrap:anywhere}
.fbrowse-tools{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;margin:6px 0}
.fbrowse-tools input[type=search]{flex:1 1 180px;min-width:0;max-width:340px}
.fgroups{display:grid;gap:2px}
@media (max-width:640px){.fbrowse-tools input[type=search]{flex-basis:100%;max-width:none}
  /* A phone: the path on its own line, kind and counts under it; a path breaks at its slashes first. */
  .fgroup .dfile-head{grid-template-columns:14px minmax(0,1fr) auto}
  .fgroup .dfile-head .dpath{grid-column:2/-1;overflow-wrap:break-word;word-break:normal}
  .fgroup .dfile-head .dkind{grid-column:2}}
.fgroup{border:1px solid var(--line);border-radius:var(--r-box,8px)}
.fgroup > summary{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px;padding:3px 10px;line-height:1.35;font-size:13.5px;cursor:pointer;list-style-position:inside}
.fgroup > summary .fg-label{font-weight:600;min-width:0;overflow-wrap:anywhere}
.fgroup > summary .fg-count{color:var(--dim);font-size:13px}
.fgroup > summary .dcount{margin-left:auto;font-size:13px}
.fgroup .fg-body{padding:0 8px 8px;display:grid;gap:4px}
.fgroup .fg-tools{display:flex;gap:6px;justify-content:flex-end}
.fg-none{color:var(--dim);font-size:13px;padding:4px 2px}
.ec-list{display:grid;gap:4px}
.ec-item > summary{cursor:pointer;overflow-wrap:anywhere}
.ec-item[open] > summary{margin-bottom:6px}
/* The Approve tab: short sections (Candidate, Destination and action, Commit message, Verification
   when criteria need it, Final approval), then, once published, the pull request and its merge.
   Labels in one column on a wide screen, stacked on a phone. */
/* Positioned, so a screen-reader-only legend (.sr-only, absolute) stays inside the page's scroller
   rather than making the document itself scroll. */
#panel-approve .apv{display:grid;gap:6px;padding:10px 0;border-top:1px solid var(--line-soft);position:relative}
#panel-approve .apv:first-child{border-top:0;padding-top:0}
#panel-approve .apv > h2{margin:0;font-size:15px}
.apv-row{display:grid;grid-template-columns:8.5em minmax(0,1fr);gap:2px 10px;align-items:baseline;font-size:13.5px}
.apv-row > .k{color:var(--dim)}
.apv-row > .v{min-width:0;overflow-wrap:anywhere}
@media (max-width:620px){.apv-row{grid-template-columns:minmax(0,1fr)} .apv-row > .k{font-size:12.5px}}
.apv code{font-size:12.5px;overflow-wrap:anywhere}
.apv fieldset{border:0;margin:0;padding:0;display:grid;gap:4px;min-width:0}
.apv fieldset > legend{padding:0;color:var(--dim);font-size:13.5px;margin-bottom:2px}
.apv label.opt{display:flex;gap:8px;align-items:flex-start;font-size:13.5px;cursor:pointer}
.apv label.opt input{width:auto;margin-top:3px;flex:none}
.apv label.opt .hint{display:block;color:var(--dim);font-size:12.5px}
.apv input[type=text],.apv textarea{width:100%;box-sizing:border-box;font:13px/1.4 var(--mono,ui-monospace,monospace)}
.apv textarea{resize:vertical}
.apv textarea.apv-line{resize:none;overflow:hidden;field-sizing:content;min-height:0}
.apv .fieldmsg{font-size:12.5px;min-height:0}
.apv .fieldmsg[data-ok=false]{color:var(--st-failed)}
.apv .fieldmsg[data-ok=true]{color:var(--dim)}
.apv-src{font-size:12.5px;color:var(--dim)}
.apv-src b{font-weight:600;color:inherit}
.apv-tools{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.apv-say{font-size:14px;padding:8px 10px;border:1px solid var(--line);border-left:4px solid var(--link);border-radius:var(--r-box,8px);overflow-wrap:anywhere}
.apv-say code{font-size:13px}
.apv .ack{display:flex;gap:8px;align-items:flex-start;font-size:13.5px;cursor:pointer}
.apv .ack input{width:auto;margin-top:3px;flex:none}
.apv .notice{margin:2px 0}
.apv .notice ul,.apv .notice ol{margin:4px 0;padding-left:20px}
.apv-pre{list-style:none;margin:2px 0;padding:0;display:grid;gap:2px;font-size:13.5px}
.apv-pre li::before{content:'✓ ';color:var(--st-completed)}
.apv-pre li[data-ok=false]::before{content:'✗ ';color:var(--st-failed)}
.apv-pre li[data-ok=pending]::before{content:'… ';color:var(--st-warning)}
.apv-adv > summary,.apv-more > summary{cursor:pointer;color:var(--link);font-size:13px;width:max-content;max-width:100%}
.apv-state{font-weight:600}
/* Label and value pairs (the summary, Technical details, a criterion's evidence): two columns on a
   wide screen, stacked on a phone; a long name or hash breaks rather than widen the page. */
.apv-kv{margin:0;display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;font-size:13.5px;min-width:0}
.apv-kv > dt{color:var(--dim)}
.apv-kv > dd{margin:0;min-width:0;overflow-wrap:anywhere}
.apv-kv code,.apv-auth-text{overflow-wrap:anywhere;word-break:break-word}
@media (max-width:640px){.apv-kv{grid-template-columns:minmax(0,1fr);gap:0} .apv-kv > dt{font-size:12.5px} .apv-kv > dd{margin-bottom:4px}
  /* The summary's labels are short: they stay beside their values. */
  .apv-sum > .apv-kv{grid-template-columns:max-content minmax(0,1fr);gap:2px 10px} .apv-sum > .apv-kv > dd{margin-bottom:0}}
/* "You're about to publish": what the button does, in a few rows and one sentence. */
.apv-sum{display:grid;gap:6px;padding:8px 10px;border:1px solid var(--line);border-left:4px solid var(--link);border-radius:var(--r-box,8px);min-width:0}
.apv-sum > h3{margin:0;font-size:14px}
.apv-sum > p{margin:0;font-size:13.5px;overflow-wrap:anywhere}
.apv-sum > .apv-note{color:var(--dim);font-size:13px}
.apv-more{min-width:0}
.apv-more[open] > summary{margin-bottom:6px}
.apv-more [data-part=auth-id]{overflow-wrap:anywhere}
.apv-auth-text{margin:4px 0 0;font-size:13px}
.apv-more > .apv-note{margin:0 0 6px;font-size:13px;color:var(--dim)}
/* Verification exceptions: one row per criterion, each with its evidence. */
.apv-exc-list{list-style:none;margin:0;padding:0;display:grid;gap:10px}
.apv-exc-list > li{display:grid;gap:4px;min-width:0;overflow-wrap:anywhere}
.apv-exc-list .cs{font-weight:600;color:var(--st-warning)}
.apv-exc-list li[data-class=failed] .cs{color:var(--st-failed)}
/* Request changes: an inline panel under the decision's buttons. */
.apv-ask{display:grid;gap:6px;padding:10px;border:1px solid var(--line);border-radius:var(--r-box,8px);min-width:0}
.apv-ask > h3{margin:0;font-size:14.5px}
.apv-ask > p{margin:0;font-size:13.5px}
.apv .apv-ask textarea{min-height:6.5em;font-family:inherit;font-size:13.5px;line-height:1.45}
.apv-quote{margin:0;padding:6px 10px;border-left:3px solid var(--line);white-space:pre-wrap;overflow-wrap:anywhere;font-size:13.5px;max-height:14em;overflow:auto}
/* What a pressed decision is doing now: "Sending…", then the server's acknowledgement. */
.apv-ack{font-size:13.5px;font-weight:600}
.apv-ack[data-state=sending]{color:var(--dim);font-weight:400}
/* The stage indicator (apvStages): one line saying what happens now, then the stages in a row
   separated by space only (a wrapped line never starts with a connector). The mark of each stage says its state in shape and words, never by motion
   alone: a small turning ring while active (a still ring when motion is reduced), a check once
   done, a cross when failed, two bars when stopped or waiting. */
.apv-prog{display:grid;gap:6px;padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-box,8px);min-width:0}
.apv-prog[data-state=failed]{border-left:4px solid var(--st-failed)}
.apv-prog[data-state=stopped],.apv-prog[data-state=waiting]{border-left:4px solid var(--st-warning)}
.apv-prog[data-state=done]{border-left:4px solid var(--st-completed)}
.apv-prog-head{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font-size:14px;min-width:0}
.apv-prog-head .pw{flex:1 1 14em;font-weight:600;min-width:0;overflow-wrap:anywhere}
.apv-prog-head .apv-mk{align-self:flex-start;margin-top:3px}
.apv-prog-head .pt,.apv-prog-more{font-size:12.5px;color:var(--dim)}
.apv-prog-more{display:flex;flex-wrap:wrap;gap:2px 12px;align-items:baseline}
.apv-track{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;align-items:center;gap:4px 16px;font-size:13px;color:var(--dim)}
.apv-track li{display:flex;align-items:center;gap:5px;min-width:0}
.apv-track li[data-state=active],.apv-track li[data-state=failed],.apv-track li[data-state=paused]{color:inherit;font-weight:600}
.apv-mk{flex:none;display:inline-grid;place-items:center;width:13px;height:13px;box-sizing:border-box;border-radius:50%;
  border:1.5px solid var(--line);font-size:9px;line-height:1;font-weight:700;color:#fff;transition:background-color .25s ease,border-color .25s ease}
.apv-mk[data-state=done]{background:var(--st-completed);border-color:var(--st-completed)}
.apv-mk[data-state=done]::after{content:'✓'}
.apv-mk[data-state=active]{border:2px solid var(--st-running);border-top-color:transparent;animation:apv-turn .9s linear infinite}
.apv-mk[data-state=failed]{background:var(--st-failed);border-color:var(--st-failed)}
.apv-mk[data-state=failed]::after{content:'✗'}
.apv-mk[data-state=paused]{border-color:var(--st-warning);color:var(--st-warning)}
.apv-mk[data-state=paused]::after{content:'‖'}
@keyframes apv-turn{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.apv-mk{animation:none!important;transition:none!important}
  .apv-mk[data-state=active]{border-top-color:var(--st-running)}
  .apv-mk[data-state=active]::after{content:'';width:5px;height:5px;border-radius:50%;background:var(--st-running)}}
/* A phone: the stages one under another, without the joining lines. */
@media (max-width:620px){.apv-track{flex-direction:column;align-items:flex-start;gap:3px}}
`;
// Adds CHG_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'changes-css'; s.textContent = CHG_CSS; document.head.append(s); })();

// ------------------------------------------------------------ areas
// What kind of file a path is, by its name alone: generated and lock files,
// tests, configuration, documentation, else source. The groups say so; nothing
// here reads a file's content.
const FILE_KIND = [
  ['generated', /(^|\/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock|Cargo\.lock|Gemfile\.lock|composer\.lock|go\.sum|uv\.lock|[^/]+\.lock)$|(^|\/)(dist|build|vendor|node_modules|__generated__|generated|__snapshots__)\/|\.min\.(js|css)$|\.map$|\.snap$|\.pb\.go$|_pb2\.py$/],
  ['tests', /(^|\/)(tests?|__tests__|specs?|testing)\/|(^|\/)test_[^/]+$|_tests?\.[A-Za-z0-9]+$|\.(test|spec)\.[A-Za-z0-9]+$|(^|\/)conftest\.py$/],
  ['config', /(^|\/)(Procfile|Dockerfile|Makefile|Containerfile|requirements[^/]*\.txt|constraints[^/]*\.txt|setup\.cfg|setup\.py|pyproject\.toml|package\.json|tsconfig[^/]*\.json|\.[^/]+)$|\.(ya?ml|toml|ini|cfg|conf|env|properties)$|(^|\/)\.(github|gitlab|circleci|vscode)\//],
  ['docs', /\.(md|markdown|rst|adoc|txt)$|(^|\/)(docs?|documentation)\/|(^|\/)(LICENSE|COPYING|NOTICE|AUTHORS|CHANGELOG|CHANGES)([.][^/]*)?$/],
];
const KIND_LABEL = {source: 'Source', tests: 'Tests', docs: 'Documentation', config: 'Configuration', generated: 'Generated and lock files'};
const KIND_ORDER = ['source', 'tests', 'docs', 'config', 'generated'];
// Returns the FILE_KIND kind whose pattern matches path first, else 'source'.
function diffFileKind(path){
  for (const [k, re] of FILE_KIND) if (re.test(path)) return k;
  return 'source';
}
// At most this many source groups; the rest are one "other folders" group.
const MAX_SOURCE_GROUPS = 6;
// Files shown when a group is opened, before "Show N more".
const GROUP_FIRST = 10;
// Expand all opens every file only in a change this small; a larger one opens the groups' lists.
const EXPAND_ALL_FILES = 20;
// The first `depth` folders of path with a trailing slash; '' for a file at the top level.
const folderOf = (path, depth) => { const parts = path.split('/'); parts.pop();
  return parts.length ? parts.slice(0, depth).join('/') + '/' : ''; };
// Groups a change's files for the Files list: source by folder (two levels in a change of more than
//   EXPAND_ALL_FILES files unless that gives more than MAX_SOURCE_GROUPS groups, else one level; the
//   largest folders kept and the rest as one "other folders" group), then tests, documentation,
//   configuration and generated files, one group each.
// Returns: [{key, kind, label, files, added, removed}], in display order.
function fileGroups(files){
  const by = {source: [], tests: [], docs: [], config: [], generated: []};
  for (const f of files) by[diffFileKind(f.path)].push(f);
  const groups = [];
  // Two folder levels only where a change is large enough to need them.
  let depth = files.length > EXPAND_ALL_FILES ? 2 : 1, src;
  for (;;) {
    src = new Map();
    for (const f of by.source) { const k = folderOf(f.path, depth); (src.get(k) || src.set(k, []).get(k)).push(f); }
    if (src.size <= MAX_SOURCE_GROUPS || depth === 1) break;
    depth = 1;
  }
  let entries = [...src.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  if (entries.length > MAX_SOURCE_GROUPS) {
    const keep = entries.slice(0, MAX_SOURCE_GROUPS - 1), rest = entries.slice(MAX_SOURCE_GROUPS - 1);
    entries = [...keep, ['*', rest.flatMap(e => e[1]), rest.length]];
  }
  entries.sort((a, b) => (a[0] === '*') - (b[0] === '*') || a[0].localeCompare(b[0]));
  for (const [k, fs, n] of entries) groups.push({key: 'source:' + k, kind: 'source',
    label: 'Source · ' + (k === '*' ? 'other folders (' + n + ')' : k || 'top level'), files: fs});
  for (const kind of KIND_ORDER.slice(1)) if (by[kind].length)
    groups.push({key: kind, kind, label: KIND_LABEL[kind], files: by[kind]});
  for (const g of groups) { g.added = g.files.reduce((a, f) => a + Number(f.added || 0), 0);
    g.removed = g.files.reduce((a, f) => a + Number(f.removed || 0), 0); }
  return groups;
}
// "n one" or "n many" (many defaults to one + 's'). Also used by page/trust.js.
const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many || one + 's');
// Builds the areas line: "Source: notes_app/ (1 file), … · Tests: 1 file (1 new) · Documentation:
//   README.md" (documentation and configuration files named when there are three or fewer).
// Returns: the element.
function areasLine(groups){
  const parts = [];
  for (const kind of KIND_ORDER) {
    const gs = groups.filter(g => g.kind === kind); if (!gs.length) continue;
    const all = gs.flatMap(g => g.files), added = all.filter(f => f.kind === 'Added').length;
    const what = kind === 'source' ? gs.map(g => g.label.replace(/^Source · /, '') + ' (' + plural(g.files.length, 'file') + ')').join(', ')
      : (kind === 'docs' || kind === 'config') && all.length <= 3 ? all.map(f => f.path).join(', ')
      : plural(all.length, 'file');
    parts.push([KIND_LABEL[kind], what + (added ? ' (' + added + ' new)' : '')]);
  }
  const w = el('div', 'chg-areas'); w.dataset.part = 'change-areas';
  parts.forEach(([k, v], i) => { if (i) w.append(' · '); w.append(el('b', null, k + ': '), v); });
  return w;
}

// ------------------------------------------------------------ the files
const fullPatches = new Map();             // diff key -> Promise of the whole patch (files the preview did not reach)
const fileFilters = new Map();             // diff key -> the filter's text
const openGroups = new Map();              // diff key -> Set of open group keys
// Builds one file's folded row: its path (breakable at slashes), kind of change and counts. The lines
// are built when it is first opened (fileLines, index.html), from the preview, or from the whole
// patch for a file the preview did not reach.
// Inputs: f is a file entry (path, added, removed, parsed, kind); ctx is fileBrowser's context.
// Returns: the details element. Side effects: records open/closed in ctx.openState; the first open
//   of a file outside the preview reads the whole patch through ctx.fullPatch().
function fileRow(f, ctx){
  const d = el('details', 'dfile2'); d.dataset.path = f.path; d.id = 'dfile-' + ctx.index(f.path);
  const sum = el('summary', 'dfile-head');
  const n = el('span', 'dcount'); n.append(el('span', 'add', '+' + f.added), ' ', el('span', 'del', '−' + f.removed));
  // A long path may break after each slash, never inside a name first.
  const path = el('span', 'dpath mono'); f.path.split('/').forEach((s, i, a) => { path.append(s + (i < a.length - 1 ? '/' : ''));
    if (i < a.length - 1) path.append(document.createElement('wbr')); });
  sum.append(path, el('span', 'dkind', f.parsed ? f.kind : ctx.truncated ? 'Not in the preview' : f.kind || ''), n);
  d.append(sum);
  // Builds the file's lines once, on first open; a file outside the preview
  // is read from the whole patch (`ctx.fullPatch`, one request per diff key).
  const fill = () => {
    if (d.dataset.filled) return; d.dataset.filled = '1';
    if (f.parsed) { d.append(fileLines(f.parsed));
      if (ctx.truncated && f.parsed === ctx.lastParsed) d.append(el('div', 'warn-note cut', 'The preview stops inside this file.')); return; }
    // Not in the preview: read when opened, from the whole patch (the same one Download patch gives).
    const wait = el('div', 'dim', 'Loading this file…'); d.append(wait);
    ctx.fullPatch().then(text => { wait.remove();
      const p = parseDiff(text).find(x => x.path === f.path);
      d.append(p ? fileLines(p) : el('div', 'dim', 'This file has no text changes to show.')); })
      .catch(e => { wait.remove(); d.append(errorBox({error: 'Could not read this file’s diff: ' + (e.message || e), recovery: 'Download the patch or inspect it locally.'})); });
  };
  d.addEventListener('toggle', () => { if (d.open) { fill(); ctx.openState.add(f.path); } else ctx.openState.delete(f.path); });
  if (ctx.openState.has(f.path)) { d.open = true; fill(); }
  return d;
}
// Builds the grouped list of a change's files with its path filter and its expand and collapse
//   controls; groups start open only in a change of EXPAND_ALL_FILES files or fewer.
// Inputs: r is the /diff answer (its patch is the preview, its files the whole list); o is {dkey
//   (the diff's cache key), openState (open file paths), idPrefix, patchUrl}.
// Returns: {node, groups, expandAll, collapseAll}.
// Side effects: keeps the filter text, open groups and the whole-patch request per dkey
//   (fileFilters, openGroups, fullPatches); a file outside the preview sends one
//   GET patchUrl with the session header, shared by every file of that diff (dropped on failure).
function fileBrowser(r, o){
  const stats = (r.files || []).map(x => ({path: x.path, added: Number(x.added || 0), removed: Number(x.removed || 0)}));
  const parsed = parseDiff(r.patch);
  const byPath = new Map(parsed.map(p => [p.path, p]));
  // Every file the statistics list; the preview's files only when there are no statistics.
  const files = stats.length ? stats : parsed.map(p => ({path: p.path, added: p.added, removed: p.removed}));
  for (const f of files) { const p = byPath.get(f.path); if (p) { f.parsed = p; f.kind = p.kind; } }
  const groups = fileGroups(files);
  const order = new Map(files.map((f, i) => [f.path, i]));
  const ctx = {openState: o.openState, truncated: !!r.truncated, lastParsed: parsed[parsed.length - 1], index: p => order.get(p),
    fullPatch: () => { let p = fullPatches.get(o.dkey);
      if (!p) { p = apiRaw(o.patchUrl).then(async res => {
        if (!res.ok) throw new Error(((await res.json().catch(() => ({}))).error) || res.status); return res.text(); });
        p.catch(() => fullPatches.delete(o.dkey)); fullPatches.set(o.dkey, p); }
      return p; }};
  // A small change opens on its file rows (each still folded, its diff built when opened);
  // a large one on its group lines only.
  const opened = openGroups.get(o.dkey) || new Set(files.length <= EXPAND_ALL_FILES ? groups.map(g => g.key) : []);
  openGroups.set(o.dkey, opened);
  const w = el('div', 'fbrowse'); w.dataset.part = 'file-browser'; w.dataset.files = String(files.length);
  const tools = el('div', 'fbrowse-tools');
  const q = el('input'); q.type = 'search'; q.id = o.idPrefix + 'file-filter'; q.placeholder = 'Find a file by path';
  q.setAttribute('aria-label', 'Find a file by path'); q.value = fileFilters.get(o.dkey) || ''; q.dataset.part = 'file-filter';
  const all = el('button', 'small', 'Expand all'), none = el('button', 'small', 'Collapse all');
  all.type = none.type = 'button'; all.id = o.idPrefix + 'diff-expand-all'; none.id = o.idPrefix + 'diff-collapse-all';
  all.title = files.length <= EXPAND_ALL_FILES ? 'Opens every group and every file' : 'Opens every group’s list of files; open a file to read its diff';
  const found = el('div', 'fg-none'); found.setAttribute('role', 'status'); found.dataset.part = 'file-filter-result';
  tools.append(q, all, none); w.append(tools, found);
  const list = el('div', 'fgroups'); w.append(list);
  const views = groups.map(g => {
    const d = el('details', 'fgroup'); d.dataset.group = g.key; d.dataset.kind = g.kind; d.dataset.part = 'file-group';
    d.dataset.key = 'fg-' + o.dkey + '-' + g.key; d.dataset.files = String(g.files.length);
    const sum = el('summary'); const cnt = el('span', 'fg-count');
    const n = el('span', 'dcount'); n.append(el('span', 'add', '+' + g.added), ' ', el('span', 'del', '−' + g.removed));
    sum.append(el('span', 'fg-label', g.label), cnt, n); d.append(sum);
    const body = el('div', 'fg-body'); d.append(body);
    const rows = new Map();                // path -> its row, built when first shown
    let shown = GROUP_FIRST, built = false;
    // The file's row, built on first use and kept.
    const rowOf = f => rows.get(f.path) || rows.set(f.path, fileRow(f, ctx)).get(f.path);
    // Whether the file's path contains the filter text (case-insensitive); everything matches an empty filter.
    const match = f => !q.value.trim() || f.path.toLowerCase().includes(q.value.trim().toLowerCase());
    // (Re)draws the group's body: its per-group expand and collapse buttons,
    // the first GROUP_FIRST matching files plus any already open, and "Show N more".
    const draw = () => {
      built = true; body.textContent = '';
      const mine = g.files.filter(match);
      if (mine.length > 1) { const gt = el('div', 'fg-tools');
        const ga = el('button', 'small ghost', 'Expand all'), gn = el('button', 'small ghost', 'Collapse all');
        ga.type = gn.type = 'button'; ga.dataset.part = 'group-expand-all'; gn.dataset.part = 'group-collapse-all';
        ga.setAttribute('aria-label', 'Expand every file in ' + g.label); gn.setAttribute('aria-label', 'Collapse every file in ' + g.label);
        ga.onclick = () => { shown = Infinity; draw(); for (const f of g.files.filter(match)) rowOf(f).open = true; };
        gn.onclick = () => { for (const r2 of rows.values()) r2.open = false; };
        gt.append(ga, gn); body.append(gt); }
      // Files opened before stay in view even past the first ones.
      const visible = mine.filter((f, i) => i < shown || o.openState.has(f.path));
      for (const f of visible) body.append(rowOf(f));
      const more = mine.length - visible.length;
      if (more > 0) { const b = el('button', 'link small', 'Show ' + more + ' more'); b.type = 'button'; b.dataset.part = 'group-more';
        b.onclick = () => { shown = Infinity; draw(); }; body.append(b); }
    };
    // Sets the group's file count (or "m of n match"), hides the group when nothing matches; returns m.
    const count = () => { const m = g.files.filter(match).length;
      cnt.textContent = q.value.trim() ? m + ' of ' + plural(g.files.length, 'file') + ' match' : plural(g.files.length, 'file');
      d.hidden = !m; return m; };
    d.addEventListener('toggle', () => { if (d.open) { if (!built) draw(); opened.add(g.key); } else opened.delete(g.key); });
    count();
    if (opened.has(g.key) || q.value.trim()) { d.open = true; draw(); }
    list.append(d);
    return {g, d, draw, count, rowOf, files: () => g.files.filter(match)};
  });
  // Applies the path filter: counts and hides groups, opens the groups that
  // match, and says how many files match (kept per diff key in fileFilters).
  const filter = () => {
    const t = q.value.trim(); fileFilters.set(o.dkey, q.value);
    let n = 0;
    for (const v of views) { const m = v.count(); n += m;
      if (t && m) { v.d.open = true; v.draw(); } else if (!t) { v.d.open = opened.has(v.g.key); if (v.d.open) v.draw(); } }
    found.textContent = t ? (n ? plural(n, 'file') + ' match “' + t + '”' : 'No file matches “' + t + '”') : '';
    found.hidden = !t;
  };
  q.addEventListener('input', filter); filter();
  // Expand all: every visible group, and in a change of EXPAND_ALL_FILES files or fewer every file;
  // a larger change opens its groups' lists only.
  const expandAll = () => { for (const v of views) { if (v.d.hidden) continue; v.d.open = true; v.draw();
    if (files.length <= EXPAND_ALL_FILES) for (const f of v.files()) v.rowOf(f).open = true; } };
  // Collapse all: closes every file and every group.
  const collapseAll = () => { for (const v of views) { for (const d of v.d.querySelectorAll('details.dfile2')) d.open = false; v.d.open = false; } };
  all.onclick = expandAll; none.onclick = collapseAll;
  return {node: w, groups, expandAll, collapseAll};
}
// Builds the diff bar: file count and line totals, Download patch and Inspect locally (and, on the
//   Approve tab, "Read the files", which selects the Files tab).
// Inputs: lv is the run view; r the /diff answer; c the candidate; branchQ the '?branch=' query
//   ('' for the run's approval subject); toFiles adds "Read the files".
// Returns: the element. Side effects (on click): Download patch sends GET /api/run/<id>/patch with
//   the session header and saves the file; Inspect locally opens a reader with the
//   `harness diff` command.
function diffTotals(lv, r, c, branchQ, toFiles){
  const bar = el('div', 'diffbar'); bar.dataset.part = 'change-totals';
  const fs = r.files || [];
  bar.append(el('span', null, plural(fs.length, 'file') + ' · '),
    el('span', 'add', '+' + fs.reduce((a, f) => a + Number(f.added || 0), 0)), document.createTextNode(' '),
    el('span', 'del', '−' + fs.reduce((a, f) => a + Number(f.removed || 0), 0)));
  const dl = el('button', 'link small', 'Download patch'); dl.dataset.part = 'download-patch';
  dl.onclick = async () => { dl.disabled = true;
    try { const res = await apiRaw('/api/run/' + lv.run_id + '/patch' + branchQ);
      if (!res.ok) throw new Error((await res.json()).error || res.status);
      download(lv.run_id + (branchQ ? '-' + c.candidate_id + '-r' + c.round : '') + '.patch', await res.text()); }
    catch (e) { if (e.message !== 'locked') dl.after(errorBox({error: 'Could not download the patch: ' + e.message})); }
    dl.disabled = false; };
  const how = el('button', 'link small', 'Inspect locally');
  how.onclick = () => openReader('Inspect locally', body => { body.append(el('p', null, 'In the Haskap folder, this prints the complete diff of this candidate:'),
    el('div', 'pre', '.venv/bin/harness diff ' + lv.run_id + (branchQ ? ' --branch ' + c.branch : '')),
    el('p', 'dim', 'The candidate is a branch in a working copy the agents wrote. Read it with this command rather than running git inside that copy.')); });
  bar.append(dl, how);
  if (toFiles) { const go = el('button', 'link small', 'Read the files ›'); go.type = 'button'; go.dataset.part = 'to-files';
    go.setAttribute('aria-label', 'Open the Files tab: every changed file and its diff');
    go.onclick = () => selectTab('files'); bar.append(go); }
  return bar;
}

// ------------------------------------------------------------ the candidate
// A text's headline: its first clause when that is at least 20 characters, cut near 100 characters.
const headline = t => { const s = String(t || '').replace(/\s+/g, ' ').trim(), m = /^(.+?)(;|\. |: )/.exec(s);
  // A cut inside a parenthesis drops the open part rather than leave it unclosed.
  const h = (m && m[1].length >= 20 ? m[1] : s).replace(/\s*\([^)]*$/, '');
  return h.length > 110 ? h.slice(0, 100).replace(/\s+\S*$/, '') + '…' : h; };
// Builds the line saying which candidate this is: built where, verified where, and its commit.
function candidateLine(lv, c){
  const t = el('div', 'chg-line');
  // An earlier run by its name ("Run 2"); the branch is in the Git details, not this line.
  const where = c.built_in && c.built_in !== lv.run_id ? 'built in ' + runNamed(c.built_in, 'an earlier run') + ', verified in this run' : 'built and checked in this run';
  t.textContent = candidateName(c.candidate_id) + ' · round ' + c.round + ' · ' + where
    + (c.commit ? ' · commit ' + String(c.commit).slice(0, 12) : '');
  // A candidate taken up from an earlier run has its own part name, which tests read.
  t.dataset.part = c.built_in && c.built_in !== lv.run_id ? 'cand-taken-up' : 'cand-line';
  return t;
}
// Whether verdict v (page/trust.js reviewVerdict) is "Ready only as incomplete": ready, with
//   criteria not independently verified (a failed criterion is "Not approvable" instead).
const apvIncomplete = v => !!v && v.v === 'ready' && v.tone === 'warn';
// Builds the verdict in one line (page/trust.js reviewVerdict), the candidate's standing when
//   recorded, and "Why: Review ›", which selects the Review tab.
// Returns: the element, or null when there is no verdict.
function verdictLine(lv, st, c){
  const v0 = typeof reviewVerdict === 'function' ? reviewVerdict(lv, st, c) : null;
  let v = v0;
  if (!v) return null;
  // Ready with criteria not independently verified: said once, by Verification (apvExceptions);
  // here the result only, with a neutral mark.
  if (apvIncomplete(v)) v = {...v, tone: '', st: 'record', word: 'Ready for your review', why: ''};
  // Rejected: the decision as the state; changes requested (said by the run header): the review
  // as what it found. Never "Ready".
  if (st.apv && st.apv.state === 'rejected') v = {...v, v: 'rejected', tone: '', st: 'stopped', word: 'Rejected', why: 'Reviewed: ' + (v.why || v.word || ''), standing: null};
  else if (st.apv && st.apv.state === 'changes_requested') v = {...v, v: 'changes_requested', tone: '', st: 'record', word: 'Reviewed', why: v.why || '', standing: null};
  const w = el('div', 'chg-verdict'); w.dataset.part = 'change-verdict'; w.dataset.verdict = v.v; w.dataset.tone = v.tone || '';
  if (window.HaskapStatus && v.st) w.append(HaskapStatus.icon(v.st, apvIncomplete(v0) ? 'Review result' : v.v === 'changes_requested' ? 'Reviewed' : undefined));
  w.append(el('span', 'vword', v.word), el('span', 'vwhy', v.why || ''));
  // The candidate's standing (harness/ui/standing.py): its assessment now, and what was recorded.
  if (v.standing && typeof standingLine === 'function') w.append(standingLine(v.standing));
  const go = el('button', 'link small', 'Why: Review ›'); go.type = 'button'; go.dataset.part = 'to-review';
  go.setAttribute('aria-label', 'Open the Review tab: the checks and reviews behind this verdict');
  go.onclick = () => selectTab('review');
  w.append(go);
  return w;
}

// ------------------------------------------------------------ the approval
// The Approve tab answers one question: what exact action am I authorising? Short sections, one
// job each: A Candidate (what would be approved), B Destination and action (repository, base
// branch, the action and feature branch) with the Commit message (and, for a pull request, its
// title and body), C Verification (only while criteria are not independently verified) and D
// Final approval ("You're about to publish": a few rows and one sentence, the acknowledgements
// needed, one button, and Technical details folded). Once published: the state GitHub reports
// now, and Merge, a separate decision shown only while a pull request is open. The page offers
// only the actions the server says this repository allows (GET /api/run/<id>/git,
// harness.github); the server checks everything again when it is authorised. While a draft pull
// request is open, Mark ready for review is its own decision too.
//
// The branch actions the server may offer, in the order shown: [id, operation, draft, label, button].
const APV_ACTIONS = [
  ['prepare_commit', 'prepare_commit', null, 'Prepare commit', 'Prepare commit'],
  ['push_branch', 'push_branch', null, 'Commit and push', 'Approve and push branch'],
  ['draft_pr', 'open_pr', true, 'Open draft pull request', 'Approve and open draft PR'],
  ['ready_pr', 'open_pr', false, 'Open pull request for review', 'Approve and open PR for review'],
  // A revision of a candidate already pushed: the only publication offered for it (the approval's
  // follow_up names the branch and the commit on it now).
  ['push_revision', 'push_revision', null, 'Update the pushed branch', 'Approve and update the branch'],
];
// What each action does, in one sentence, until the server's preview says it (its summary's
// consequence, harness.github.stages, is the same words); base is the base branch.
const apvConsequence = (id, base) => ({prepare_commit: 'Creates a local commit. Nothing is pushed to GitHub.',
  push_branch: 'Publishes the approved commit to the selected branch. No pull request is created.',
  draft_pr: 'Pushes the approved commit and opens a draft pull request. Nothing is merged.',
  ready_pr: 'Pushes the approved commit and opens a pull request ready for review. Nothing is merged.',
  push_revision: 'Pushes the approved commit to the published branch as a fast-forward. Nothing is merged.',
  direct_commit: 'Publishes the approved commit directly to ' + base + '.'})[id] || '';
const APV_PR = new Set(['draft_pr', 'ready_pr']);
// What the person chose, typed and ticked on this page, per run: kept across redraws, in memory
// only (a reload starts again from the server's suggestions, unticked).
const apvHeld = new Map();
// The last GET /api/run/<id>/git answer per run, drawn at once on a redraw while it is read again.
const apvGitCache = new Map();
// The server's answers kept across redraws (a poll redraws the page): branch names checked, by
// run id and name, and the last preview, by run id with the body it was of.
const apvChecked = new Map(), apvPreviews = new Map();
// Returns run lv's held choices, created empty on first use.
function apvHeldOf(lv){
  let h = apvHeld.get(lv.run_id);
  if (!h) { h = {action: '', branch: null, mode: 'new', existing: '', text: null, read: '', stale: '', incomplete: '',
    direct: '', unknownProt: '', moved: false, why: [], merge: {},
    // Request changes: whether its panel is open, the text typed, and the request id of the
    // last submission not refused (a resend reuses it).
    ask: '', feedback: '', sent: null,
    // Feedback on GitHub: the item ids ticked (null until the section is first drawn: then
    // every offered item), the person's own words, and the request id of the last submission
    // not refused (a resend reuses it).
    github: {picked: null, note: '', sent: null}}; apvHeld.set(lv.run_id, h); }
  return h;
}
// The Git options of the /git answer g, for the page.
// Returns: {repo, base, canPush, protection, actions: [ids enabled], whyNot: {id: sentence},
//   direct: the direct_commit action or null, suggested, branches: [{name, sha, eligible, why}],
//   firstBase, candidate, fr (the base's freshness as the acknowledgements read it)}.
function apvOptions(lv, g){
  const acts = g.actions || [], repo = g.repo || {}, base = g.base || {}, cand = g.candidate || {};
  const on = id => acts.find(a => a.id === id && a.enabled && !a.advanced);
  const whyNot = {}; for (const a of acts) if (!a.enabled && a.why_not) whyNot[a.id] = a.why_not;
  const direct = acts.find(a => a.id === 'direct_commit') || null;
  return {repo: repo.full_name || '', base: repo.default_branch || base.branch || '', canPush: repo.can_push !== false,
    protection: g.protection || {state: 'unknown'}, actions: APV_ACTIONS.map(a => a[0]).filter(on), whyNot, direct,
    suggested: g.suggested_branch || 'haskap/' + lv.run_id,
    branches: (g.branches || []).map(b => ({name: b.name, sha: b.sha || '', eligible: !!b.eligible, why: b.why_not || ''})),
    firstBase: g.first_base_commit || {needed: false}, candidate: cand,
    // A revision of a pushed candidate: {branch, expected_remote_head, pr_number}, from the
    // push_revision action the server offers (else approval.follow_up).
    follow: (a => a && a.enabled && a.head_branch ? {branch: a.head_branch, expected_remote_head: a.expected_remote_head || '', pr_number: a.pr_number || 0}
      : ((g.approval || {}).follow_up) || null)(acts.find(x => x.id === 'push_revision')),
    fr: {known: true, fresh: base.fresh !== false, head_sha: base.head_sha || '', ahead_by: base.ahead_by || 0,
      default_branch: repo.default_branch || base.branch || '', base_sha: cand.base_sha || '', empty_remote: !!base.empty_remote}};
}
// Why name cannot be a new feature branch, by git's rules for a branch name (git check-ref-format)
//   and this repository's branches, at once as typed: '' when it can (the server checks it too).
function apvBranchProblem(name, o){
  if (!name) return 'Give the branch a name.';
  if (name.length > 200) return 'Use 200 characters or fewer.';
  if (/[\s~^:?*[\\\x00-\x1f\x7f]/.test(name)) return 'A branch name cannot contain spaces or any of ~ ^ : ? * [ \\';
  if (name.includes('..') || name.includes('@{') || name.includes('//') || name === '@') return 'A branch name cannot contain .., @{ or //, or be @.';
  if (/^[-/.]|[/.]$|\.lock$|\.lock\/|\/\./.test(name)) return 'A branch name cannot start with -, / or a dot, end with / or a dot or .lock, or have a part that starts with a dot.';
  if (o.base && name === o.base) return name + ' is the base branch. A pull request needs a branch of its own.';
  if (o.branches.some(b => b.name === name)) return o.repo + ' already has a branch ' + name + '. Choose another name' + (o.branches.some(b => b.name === name && b.eligible) ? ', or choose it as an existing branch.' : '.');
  return '';
}
// The acceptance criteria as the approval reads them: the server's evidence object only (r.evidence,
//   or lv.evidence; harness.ui.evidence_view), whose class and words the Review tab shows too.
// Returns: {criteria: [evidence rows], total, needs: [ids], acceptance: the evidence's acceptance
//   block or null}, or null when there is no evidence object for the run's final candidate.
function apvCriteria(lv, r){
  // The evidence object is used unless it names a candidate other than the run's final candidate.
  const ev = (r && r.evidence) || lv.evidence, fc = typeof finalCandidate === 'function' ? finalCandidate(lv) : null;
  if (!ev || !(ev.criteria || []).length || (ev.candidate && fc && ev.candidate.candidate_id !== fc.candidate_id)) return null;
  return {criteria: ev.criteria, total: ev.criteria.length, needs: ev.needs_acknowledgment || [], acceptance: ev.acceptance || null};
}
// Builds a "label: value" row of the Approve tab into parent. Returns the value element.
function apvRow(parent, k, v, part){
  const row = el('div', 'apv-row'); if (part) row.dataset.part = part;
  const val = el('div', 'v'); if (v != null) val.append(v);
  row.append(el('div', 'k', k), val); parent.append(row); return val;
}
// Text with `code` spans: a `name` in backticks is drawn as code. Returns a document fragment.
function apvCode(text){
  const f = document.createDocumentFragment();
  String(text || '').split(/(`[^`]+`)/).forEach(p => f.append(/^`[^`]+`$/.test(p) ? el('code', null, p.slice(1, -1)) : p));
  return f;
}
// The summary of what approving does, from the page's own values, shown until the server's preview
//   answers (and whenever it cannot). Inputs: o {action, repo, base, branch, existing, empty, files}.
// Returns: the server summary's shape (harness.github.stages summary_of) without technical.
function apvSummaryLocal(o){
  const a = APV_ACTIONS.find(x => x[0] === o.action), direct = o.action === 'direct_commit';
  return {action: o.action, action_label: direct ? 'Commit directly to ' + o.base : a ? a[3] : '', consequence: apvConsequence(o.action, o.base),
    repository: o.repo, from_branch: direct ? '' : o.branch, branch_mode: o.action === 'push_revision' || o.existing ? 'existing' : 'new',
    into_branch: o.base, changes: {files: o.files}, merge: 'Not included',
    notes: o.empty ? [o.base + ' is created first with one empty commit (no files).'] : [],
    button: direct ? 'Approve and commit to ' + o.base : a ? a[4] : 'Approve'};
}
// Draws summary s ("You're about to publish": Action, Repository, From, Into, Changes, Merge, then
//   the action's one sentence and its notes) into box; source is "server" (the preview's) or "page".
//   The base branch is "Into" only where the change goes into it (a pull request, a direct commit),
//   else "Base".
function apvSummaryInto(box, s, source){
  box.textContent = ''; box.dataset.source = source; box.dataset.action = s.action || '';
  box.append(el('h3', null, s.action === 'prepare_commit' ? 'You’re about to prepare a commit' : 'You’re about to publish'));
  const dl = el('dl', 'apv-kv'); dl.dataset.part = 'summary-rows';
  // A row of the summary, left out when it has no value.
  const row = (k, v, part) => { if (v == null || v === '') return; const dt = el('dt', null, k), dd = el('dd');
    dd.append(v); dd.dataset.part = part; dl.append(dt, dd); };
  row('Action', s.action_label, 'sum-action');
  row('Repository', s.repository, 'sum-repository');
  // (A direct commit has no branch of its own: its head is the base.)
  if (s.from_branch && s.from_branch !== s.into_branch) row('From', apvCode('`' + s.from_branch + '`'
    + ({existing: ' (existing branch)', new: ' (new branch)'}[s.action === 'push_revision' ? 'existing' : s.branch_mode] || '')), 'sum-from');
  if (s.into_branch) row(['draft_pr', 'ready_pr', 'direct_commit'].includes(s.action) ? 'Into' : 'Base', apvCode('`' + s.into_branch + '`'), 'sum-into');
  if (s.changes && s.changes.files != null) row('Changes', plural(Number(s.changes.files), 'file'), 'sum-changes');
  row('Merge', s.merge, 'sum-merge');
  box.append(dl);
  if (s.consequence) { const p = el('p', null, s.consequence); p.dataset.part = 'sum-consequence'; box.append(p); }
  for (const n of s.notes || []) { const p = el('p', 'apv-note', n); p.dataset.part = 'sum-note'; box.append(p); }
}
// Technical details: the exact commit, tree, identities and authorization behind a summary, folded
//   (a details element, so a keyboard and a screen reader open it), never left out. t is the
//   summary's technical object, or the page's values before the server answers; key keeps it open
//   across redraws (data-key). The approval's own (part not given) first says what approving
//   binds. Returns: {node, fill(t, source), say}; say is the authorization
//   text, data-part part (default approve-sentence; data-source "server" once it is the preview's
//   or the record's, else "page").
function apvTechnical(key, part){
  const d = el('details', 'apv-more'); d.dataset.part = 'technical-details'; if (key) d.dataset.key = key;
  d.append(el('summary', null, 'Technical details'));
  // What approving binds (the server checks it again: harness.github.stages check_request).
  if (!part) { const b = el('p', 'apv-note', 'Approving authorises exactly this commit and these texts. If any of them changes, Haskap refuses the approval.');
    b.dataset.part = 'approve-binding'; d.append(b); }
  const dl = el('dl', 'apv-kv'); d.append(dl);
  const say = el('p', 'apv-auth-text'); say.dataset.part = part || 'approve-sentence';
  const fill = (t, source) => {
    dl.textContent = '';
    // A row, left out without a value; a hash or name as code, whole.
    const row = (k, v, code, part) => { if (!v) return; const dd = el('dd'); dd.append(code ? el('code', null, String(v)) : String(v));
      if (part) dd.dataset.part = part; dl.append(el('dt', null, k), dd); };
    row('Candidate commit', t.candidate_commit, true, 'tech-candidate');
    row('Candidate branch', t.candidate_branch, true);
    row('Reviewed tree', t.reviewed_tree, true, 'tech-tree');
    row('Final commit', t.final_commit, true, 'tech-final');
    row('Final commit parent', t.final_parent, true);
    row('Run base commit', t.run_base_commit, true);
    row('Base head now', t.current_base_head, true);
    row('Author', t.author ? t.author + ({noreply: ' (GitHub noreply address)', public: ' (public GitHub email)'}[t.email_source] || '') : '', false, 'approve-identity');
    row('Committer', t.committer && t.committer !== t.author ? t.committer : '');
    row('Commit time', t.commit_time ? whenText(new Date(Number(t.commit_time) * 1000).toISOString()) : '');
    row('Repository', t.repository);
    row('Head branch', t.head_branch, true);
    row('Base branch', t.base_branch, true);
    row('GitHub account', t.github_login ? '@' + t.github_login : '');
    row('Authorized by', t.authorized_by);
    row('Integrity validation', t.integrity ? INTEGRITY_LABEL[t.integrity] || t.integrity : '');
    row('Authorization', t.auth_id, true);
    say.textContent = ''; say.dataset.source = source;
    if (t.sentence) say.append(apvCode(t.sentence)); else say.textContent = 'Waiting for Haskap’s preview.';
    const dd = el('dd'); dd.append(say); dl.append(el('dt', null, 'Authorization text'), dd);
    row('Authorization text SHA-256', t.sentence_sha256, true);
  };
  return {node: d, fill, say};
}

// Section A, Candidate: the candidate's identity, its files (to Files), the review in one line (to
//   Review), the tests' command and counts (apvTests) and its acceptance status. Nothing else here
//   repeats the Review tab.
// Returns: {node, files(r, groups)}; files() fills the areas and totals once /diff answers.
function apvCandidate(lv, st, c){
  const sec = el('section', 'apv'); sec.dataset.part = 'approve-candidate';
  sec.append(el('h2', null, 'Candidate'));
  const areas = el('div'), totals = el('div'); totals.dataset.part = 'approve-totals-slot';
  // A line in each slot until /diff answers (files()), so the lines below do not move when it does.
  areas.append(el('div', 'chg-areas dim', 'Reading the changed files…')); totals.append(el('div', 'diffbar', '\u00a0'));
  const acc = el('div', 'chg-line'); acc.dataset.part = 'approve-acceptance'; acc.hidden = true;
  let line = candidateLine(lv, c); sec.append(line);
  // What exists before approval, in one line: the run's own branch, and nothing on GitHub yet.
  if (!['published', 'pushed'].includes((st.pub || {}).state)) { const n = el('div', 'dim', 'The candidate branch is Haskap’s own checkpoint of this run, '
    + 'not a commit of yours. ' + (st.elig && st.elig.state === 'no_destination' ? 'This project has no GitHub origin: nothing is published.'
      : 'Nothing reaches GitHub until you approve an action.')); n.dataset.part = 'candidate-internal'; sec.append(n); }
  sec.append(areas, totals);
  sec.append(apvReviewLine(lv, st, c) || '', apvTests(c), apvDisputed(c), acc);
  // The acceptance status in one line, in the evidence's classes (the Review tab's words): "All 3
  // criteria verified." when every criterion due is verified; else the count of each class. Left
  // out while criteria need verification and none failed: section C says that, once.
  const accept = r => { const cr = apvCriteria(lv, r); acc.textContent = ''; acc.hidden = true; if (!cr) return;
    const due = x => x.status !== 'not_yet_due', n = k => cr.criteria.filter(x => due(x) && x.class === k).length;
    const failed = n('failed'), na = n('not_applicable'), later = cr.criteria.filter(x => !due(x)).length, v = n('verified');
    const need = cr.total - na - later;
    if (cr.needs.length && !failed) return;
    acc.hidden = false;
    if (!failed && v === need) { acc.append(need === 1 ? 'The acceptance criterion is verified.' : 'All ' + need + ' acceptance criteria verified.',
      [[na, 'not applicable'], [later, 'not yet due']].filter(([k]) => k).map(([k, w]) => ' ' + k + ' ' + w + '.').join('')); return; }
    acc.append(el('b', null, 'Acceptance: '), [[failed, 'failed'], [v, 'verified'], [n('reviewer_supported'), 'reviewer-supported only'],
      [n('unverified'), 'unverified'], [na, 'not applicable'], [later, 'not yet due']].filter(([k]) => k).map(([k, w]) => k + ' ' + w).join(' · ')); };
  accept(null);
  return {node: sec, files: (r, groups) => { areas.textContent = ''; areas.append(areasLine(groups));
    // The commit approval names (the /diff answer's tip) when the run's record did not name it.
    if (!c.commit && r.tip) { const l2 = candidateLine(lv, {...c, commit: r.tip}); line.replaceWith(l2); line = l2; }
    totals.textContent = ''; totals.append(diffTotals(lv, r, c, '', true)); accept(r); }};
}

// The tests in one line, from the suite run's recorded provenance only (page/trust.js testRunLine):
//   "Tests passed" or "Tests failed", the command and the counts; its Details hold the exit
//   status, the output's last lines, the candidate it ran on and where its log is
//   (testRunFacts). Tests the final checks found not applicable (c.tests.not_applicable) are said
//   with their reason, as the final checks say them, never as failed. With no test command
//   recorded (testRunOf), it says so and never "passed" or "failed". Returns the element
//   (data-part approve-tests, data-state passed, failed, not_applicable or not_recorded), or ''
//   when the run records no suite result for the candidate.
function apvTests(c){
  const t = c.tests || {};
  if (typeof testRunLine !== 'function' || (t.passed !== true && t.passed !== false)) return '';
  const w = el('div', 'chg-line'); w.dataset.part = 'approve-tests';
  w.dataset.state = t.passed ? 'passed' : t.not_applicable ? 'not_applicable' : 'failed';
  if (!t.passed && t.not_applicable) { w.append(el('b', null, 'Tests: '), 'not applicable. ' + sentence(t.not_applicable)); return w; }
  if (typeof testRunOf === 'function' && !testRunOf(c).command) {
    w.dataset.state = 'not_recorded';
    w.append(el('b', null, 'Tests: '), 'no test command was recorded.');
    return w;
  }
  const ln = testRunLine(c); ln.style.display = 'inline';
  w.append(el('b', null, t.passed ? 'Tests passed: ' : 'Tests failed: '), ln);
  const d = el('details', 'ck-more'); d.append(el('summary', null, 'Details'));
  d.addEventListener('toggle', () => { if (d.open && d.childNodes.length === 1) d.append(testRunFacts(c)); });
  w.append(' ', d);
  return w;
}

// A reviewer's block the builder disputes, handed to the person by the final checks (their
//   reviewer_consensus finding "disputed: <finding> / <builder's reason>",
//   harness.loop.judge.to_person): said once, as the person's to decide. Returns the element
//   (data-part approve-disputed), or '' when there is none.
function apvDisputed(c){
  const f = ((c.gate || {}).findings || []).find(x => x.check === 'reviewer_consensus' && x.passed && /^disputed: /.test(x.detail || ''));
  if (!f) return '';
  const w = el('div', 'chg-line'); w.dataset.part = 'approve-disputed';
  w.append(el('b', null, 'Yours to decide: '), sentence(f.detail));
  return w;
}

// The review in one line: the verdict's word and mark (page/trust.js reviewVerdict), the review's
//   summary (reviewSummary), the candidate's standing when recorded (harness/ui/standing.py, the
//   same on every page) and "Review ›", which selects the Review tab; Review has the results and
//   their evidence. Without a review summary it is verdictLine's. Returns the element, or null when
//   there is neither a summary nor a verdict.
function apvReviewLine(lv, st, c){
  const sm = typeof reviewSummary === 'function' ? reviewSummary(lv, st, c) : null;
  if (!sm) return verdictLine(lv, st, c);
  // Rejected: the decision's state, and the review as what it found; changes requested (said once,
  // by the run header): the review as what it found. Never "Ready".
  if (st.apv && ['changes_requested', 'rejected'].includes(st.apv.state)) { const rej = st.apv.state === 'rejected';
    const w = el('div', 'chg-verdict'); w.dataset.part = 'approve-review'; w.dataset.tone = ''; w.dataset.verdict = st.apv.state;
    if (window.HaskapStatus) w.append(rej ? HaskapStatus.icon('stopped') : HaskapStatus.icon('record', 'Reviewed'));
    if (rej) w.append(el('span', 'vword', 'Rejected'), el('span', 'vwhy', 'Reviewed: ' + String(sm.word || '').replace(/^Review complete:\s*/, '')));
    else w.append(el('span', 'vword', String(sm.word || '') || 'Reviewed'));
    const go = el('button', 'link small', 'Review ›'); go.type = 'button'; go.dataset.part = 'to-review';
    go.setAttribute('aria-label', 'Open the Review tab: the checks, reviews and evidence'); go.onclick = () => selectTab('review'); w.append(go);
    return w; }
  const v0 = typeof reviewVerdict === 'function' ? reviewVerdict(lv, st, c) : null;
  // Ready with criteria not independently verified: said once, by Verification (apvExceptions);
  // here the review's result only, with a neutral mark.
  const v = apvIncomplete(v0) ? {...v0, tone: '', st: 'record', word: ''} : v0;
  const w = el('div', 'chg-verdict'); w.dataset.part = 'approve-review'; w.dataset.tone = v ? v.tone : sm.tone || '';
  if (v) w.dataset.verdict = v.v;
  if (window.HaskapStatus && ((v && v.st) || sm.st)) w.append(v && v.st === 'record' ? HaskapStatus.icon('record', 'Review result') : HaskapStatus.icon((v && v.st) || sm.st));
  if (v && v.word) w.append(el('span', 'vword', v.word));
  w.append(el('span', 'vwhy', sm.word || ''));
  if (v && v.standing && typeof standingLine === 'function') w.append(standingLine(v.standing));
  const go = el('button', 'link small', 'Review ›'); go.type = 'button'; go.dataset.part = 'to-review';
  go.setAttribute('aria-label', 'Open the Review tab: the checks, reviews and evidence');
  go.onclick = () => selectTab('review'); w.append(go);
  return w;
}

// Whether approval may be offered, as the server states it (harness.ui.reader.eligibility): an
//   element carrying the run's eligibility and integrity state, hidden when approval is offered;
//   otherwise one line saying what stops it, with "Review ›" (Review has the reasons).
//   Returns the element (id integrity).
function apvIntegrity(st){
  const it = st.integrity || {}, s = it.state || 'pending', facts = (st.elig || {}).facts || {};
  const box = el('div', 'integrity integrity-' + s); box.id = 'integrity'; box.dataset.part = 'integrity';
  if (st.elig) box.dataset.eligibility = st.elig.state; box.dataset.codeChecks = facts.code || ''; box.dataset.integrity = s;
  if (s === 'passed' && (!st.elig || ['eligible', 'no_destination'].includes(st.elig.state))) { box.hidden = true; return box; }
  const line = el('div', 'chg-line');
  line.append(el('b', null, 'Approval is not offered: '), s !== 'passed' ? 'the integrity validation is '
    + (INTEGRITY_LABEL[s] || s).toLowerCase() + '. ' : '', st.elig && st.elig.state !== 'eligible' ? sentence(facts.publishing || 'publishing is unavailable') + ' ' : '');
  const go = el('button', 'link small', 'Review ›'); go.type = 'button'; go.onclick = () => selectTab('review'); line.append(go);
  box.append(line);
  return box;
}

// Draws the Approve tab's sections after the Candidate, from the /diff answer r: while the person
//   may act, Destination and action, Message, Verification (apvExceptions, only when criteria need
//   it) and Final approval (from GET /api/run/<id>/git); while an authorised
//   operation runs, its stages (apvInFlight); once something was published, its state on GitHub
//   (and Mark ready for review, Merge, and Request changes); once changes were requested, the
//   revision's state (apvRevision), or for a candidate rejected earlier, one line (apvRejected),
//   with what is on GitHub and no Git control; for a run whose conversation is in Trash or deleted,
//   what is on GitHub and why nothing is offered; otherwise why approval is not offered.
// Returns: the element; it fills when /git answers.
function approveSurface(lv, st, r, c){
  const w = el('div'); w.dataset.part = 'approve-surface';
  const pub = st.pub || {}, ph = lv.phase || {};
  // Its conversation in Trash or deleted (lv.conversation_hold; the run header's note has Restore):
  // what exists on GitHub, and why no decision is offered; the server refuses one.
  const hold = !!lv.conversation_hold;
  if (hold) { if (['published', 'prepared', 'pushed'].includes(pub.state)) w.append(apvPublished(lv, st, true));
    const h = lv.conversation_hold, who = h.kind === 'run' ? 'this run' : 'its conversation';
    const n = el('p', 'dim', 'No decision is offered here: ' + who + (h.state === 'deleted' ? ' was deleted permanently.'
      : ' is in Trash. Restore it above to decide.')); n.dataset.part = 'approve-held'; w.append(n); return w; }
  // Changes requested or rejected: that decision's state, and what exists on GitHub as GitHub
  // reports it (no Git controls: nothing of this candidate is offered for publishing).
  const a = st.apv || approvalOf(lv.run_id, pub);
  if (a && (a.state === 'rejected' || (a.state === 'changes_requested' && !(a.can && a.can.approve)))) {
    if (['published', 'prepared', 'pushed'].includes(pub.state) || (a.remote_effect && pub.git_state && pub.git_state !== 'none')) w.append(apvPublished(lv, st, true));
    w.append(a.state === 'rejected' ? apvRejected(lv, a) : apvRevision(lv, st, a));
    return w;
  }
  // A revision that failed, stopped or waits for more requests reopens this candidate (the
  // approval is awaiting_approval again): the revision's state first, then the usual decisions.
  const lr = lv.revision && lv.revision.revision != null ? lv.revision : null;
  const rph = a && a.revision ? (lr && (!a.revision.request_id || !lr.request_id || lr.request_id === a.revision.request_id) ? lr.phase : a.revision.phase) : '';
  const reopened = a && a.revision && ['failed', 'stopped', 'needs_budget', 'clarifying', 'withdrawn'].includes(rph)
    ? apvRevision(lv, st, {...a, revision: {...a.revision, phase: rph}}) : null;
  if (reopened) { reopened.dataset.reopened = 'true'; w.append(reopened); }
  // Approved with no GitHub origin: said, with the change to download and Request changes.
  if (a && a.state === 'approved_locally') { w.append(apvLocalApproved(lv, st, a, c, r)); return w; }
  if (pub.state === 'published') { w.append(apvPublished(lv, st, false, apvIdent(null, c, r))); return w; }
  const sec = el('section', 'apv publish'); sec.dataset.part = 'approve-decision';
  sec.append(el('h2', null, 'Final approval'));
  // Marking ready or merging failed: what failed and its way forward, then the pull request as
  // GitHub reports it, with its own controls.
  if (pub.state === 'failed' && ['mark_ready', 'merge_pr'].includes(pub.operation)) {
    sec.append(apvFailure(lv, pub, ph)); w.append(sec, apvPublished(lv, st)); return w; }
  // A commit prepared or a branch pushed (also before a later step failed): said first; the next
  // step is offered below.
  const exists = pub.state === 'prepared' || pub.state === 'pushed' || (pub.state === 'failed' && !!pub.git_state && pub.git_state !== 'none');
  if (exists) w.append(apvPublished(lv, st, true));
  if (pub.state === 'failed') sec.append(apvFailure(lv, pub, ph));
  if (st.inFlight) { sec.textContent = ''; sec.append(el('h2', null, 'Publishing'), apvInFlight(lv, pub)); w.append(sec); return w; }
  if (!st.canAct) { sec.append(apvIntegrity(st)); w.append(sec); return w; }
  // Try again resumes the approval as it was made (apvFailure): nothing new is approved here.
  if (pub.state === 'failed' && ph.action === 'resume' && pub.auth_id) { sec.append(apvIntegrity(st)); w.append(sec); return w; }
  const stop = apvStop(lv, r);
  if (stop) { sec.append(apvIntegrity(st), stop); w.append(sec); return w; }
  const slot = el('div', 'dim', 'Reading the repository on GitHub…'); slot.dataset.part = 'git-loading';
  w.append(slot);
  let drawnKey = '';
  // Draws Destination, Message and Approve from the /git answer g (or why it cannot be used).
  const draw = g => {
    // The draft is the Message section's own (it reads and follows it): a newer copy of it in
    // this answer is no reason to draw the sections again.
    const k = JSON.stringify({...(g || {}), drafts: null}); if (k === drawnKey) return; drawnKey = k;
    // A newer answer redraws these sections: the control that had focus keeps it.
    const had = document.activeElement && w.contains(document.activeElement) ? document.activeElement.id : '';
    w.textContent = ''; if (reopened) w.append(reopened); if (exists) w.append(apvPublished(lv, st, true));
    sec.textContent = ''; sec.append(el('h2', null, 'Final approval'));
    if (pub.state === 'failed') sec.append(apvFailure(lv, pub, ph));
    if (!g || g.error || g.available === false) {
      sec.append(apvIntegrity(st), errorBox({error: 'Approval is not offered: ' + ((g && g.error) || 'the repository could not be read'),
        recovery: (g && g.recovery) || 'Reload the page to read it again.'}));
      w.append(sec); return;
    }
    const o = apvOptions(lv, g), held = apvHeldOf(lv);
    if (!o.repo && (g.github || {}).kind === 'no_remote') {
      // No GitHub origin: approved here, nothing published (apvLocal).
      const ctx = {lv, st, r, c, g, o, held, redraw: () => {}}, exc = apvExceptions(ctx);
      apvLocal(ctx, sec); w.append(...(exc ? [exc] : []), sec); return;
    }
    if (!o.actions.length && !(o.direct && o.direct.enabled)) {
      sec.append(apvIntegrity(st), errorBox({error: 'None of Haskap’s publishing actions is available for ' + o.repo + ': '
        + (Object.values(o.whyNot)[0] || 'the repository does not allow them') + '.',
        recovery: o.canPush ? 'Check the repository’s settings on GitHub, then reload.' : 'Use a GitHub token with write access to ' + o.repo + '.'}));
      w.append(sec); return;
    }
    const allowed = id => o.actions.includes(id) || (id === 'direct_commit' && o.direct && o.direct.enabled);
    // A revision of a pushed candidate goes to that branch by default; else a draft pull request.
    if (!allowed(held.action)) held.action = o.follow && o.actions.includes('push_revision') ? 'push_revision'
      : o.actions.includes('draft_pr') ? 'draft_pr' : o.actions[0] || 'direct_commit';
    if (held.branch == null) held.branch = o.suggested;
    const gs = g.status || {}, sb = gs.branch, fc = (gs.final_commit || {}).sha;
    // A name GitHub refused a push to is not offered again as it was: the server's suggestion
    // (which skips it) replaces it.
    const refusedTo = pub.state === 'failed' && ['protected', 'push_rejected'].includes(pub.kind)
      ? ((gs.authorizations || []).slice(-1)[0] || {}).head_branch : '';
    if (refusedTo && held.mode === 'new' && held.branch === refusedTo) held.branch = o.suggested;
    // The branch this run already pushed its final commit to: a pull request is opened from it as
    // it is (nothing to push), so it is the branch chosen, once.
    if (sb && !sb.on_default_branch && sb.sha && sb.sha === fc && held.pushedTo !== sb.name
        && o.branches.some(b => b.name === sb.name && b.eligible)) { held.pushedTo = sb.name; held.mode = 'existing'; held.existing = sb.name; }
    const ctx = {lv, st, r, c, g, o, held, redraw: () => {}};
    const dest = apvDestination(ctx), msg = apvMessage(ctx), exc = apvExceptions(ctx), dec = apvDecision(ctx, sec);
    // A change of action, branch or text redraws what depends on it, keeping what was typed.
    ctx.redraw = () => { dest.update(); msg.update(); dec.update(); };
    w.append(dest.node, msg.node, ...(exc ? [exc] : []), sec);
    ctx.redraw();
    const f = had && document.getElementById(had); if (f) f.focus({preventScroll: true});
  };
  const cached = apvGitCache.get(lv.run_id);
  if (cached) draw(cached);
  api('/api/run/' + lv.run_id + '/git').then(g => { apvGitCache.set(lv.run_id, g); draw(g); })
    .catch(() => draw({available: false, error: 'Haskap did not answer', recovery: 'Check that the UI is running, then reload.'}));
  return w;
}
// What the authorised operation is doing now. While the approval is being sent (apvSending) it
//   says "Sending your approval…" and nothing more: nothing is claimed before the server answers.
//   Once the authorization is recorded, the stage indicator (apvStages) of that operation, from
//   its journal, the same after a reload; the line above it is the indicator's own words, else
//   the record's words for the operation (pub.words: harness.github.record.working_words); the
//   authorization's id under Technical details (apvAuthFold).
// Returns: the element (data-part in-flight, data-operation: the operation the record names).
function apvInFlight(lv, pub){
  const w = el('div'); w.dataset.part = 'in-flight'; w.dataset.operation = pub.operation || '';
  if (apvSending.has(lv.run_id) && !pub.auth_id) {
    const s = el('div', 'apv-ack', 'Sending your approval…'); s.dataset.state = 'sending'; s.setAttribute('role', 'status');
    w.dataset.sending = 'true'; w.append(s); return w; }
  w.append(apvStages(lv, 'publication', {fallback: pub.words || 'Approval recorded.'}));
  const id = apvAuthFold(lv, pub); if (id) w.append(id);
  return w;
}
// The recorded authorization's id, in small text, with the terminal command that carries it out
//   (`harness publish RUN --authorization ID`); null before one is recorded.
// Returns: the element (data-part auth-id, data-auth-id) or null.
function apvAuthId(lv, pub){
  if (!pub || !pub.auth_id) return null;
  const d = el('div', 'dim mono', 'Approval ' + pub.auth_id + ' · from a terminal: harness publish ' + lv.run_id + ' --authorization ' + pub.auth_id);
  d.dataset.part = 'auth-id'; d.dataset.authId = pub.auth_id;
  return d;
}
// The recorded authorization's id and terminal command (apvAuthId) folded under Technical details,
//   as the approval and the published state show it; null before one is recorded.
// Returns: the details element (data-part technical-details) or null.
function apvAuthFold(lv, pub){
  const id = apvAuthId(lv, pub); if (!id) return null;
  const d = el('details', 'apv-more'); d.dataset.part = 'technical-details'; d.dataset.key = 'apv-auth-' + lv.run_id;
  d.append(el('summary', null, 'Technical details'), id);
  return d;
}
// What each Git operation is, as a failure names it.
const APV_OP_FAILED = {prepare_commit: 'Preparing the commit', push_branch: 'Pushing the branch', open_pr: 'Opening the pull request',
  direct_commit: 'Committing to the default branch', mark_ready: 'Marking the pull request ready', merge_pr: 'The merge'};
// A failed Git operation pub, said once: what failed in GitHub's (or git's) words, its recovery, and its
//   way forward by the record's next step (ph.action: harness.github.record.NEXT_STEP). "resume": one
//   Try again, which carries out the recorded approval again (its done steps reused: no second commit,
//   push or pull request). "approve_again": the approval below is a new one; the refused one is never
//   sent again; for a branch that moved, the branches can be read again first. An approval that
//   expired before it started (kind "expired") is said in the record's words alone, with the
//   approval below. The recorded authorization's id follows, folded (apvAuthFold).
// Returns: the element (data-kind, data-next).
// Side effects (on click): Try again posts .../git/resume {auth_id}; Read the branches again
//   reads GET .../git again.
function apvFailure(lv, pub, ph){
  const box = el('div'); box.dataset.part = 'publish-failed'; box.dataset.kind = pub.kind || ''; box.dataset.next = ph.action || '';
  // Where it stopped, among the operation's stages (apvStages; hidden when the record has none).
  box.append(apvStages(lv, 'publication'));
  if (pub.kind === 'expired') {
    box.append(errorBox({error: pub.error || 'This approval expired. Approve again.'}));
    const id = apvAuthFold(lv, pub); if (id) box.append(id);
    return box;
  }
  box.append(errorBox({error: (APV_OP_FAILED[pub.operation] || 'Publishing') + ' did not finish: ' + (pub.error || ''), recovery: pub.recovery}));
  const id = apvAuthFold(lv, pub); if (id) box.append(id);
  if (ph.action === 'resume' && pub.auth_id) {
    const go = el('button', 'primary', 'Try again'); go.id = 'git-try-again'; go.type = 'button';
    const out = el('div'); out.dataset.part = 'try-again-result';
    go.onclick = async () => {
      if (!gh.connected) { openGithub(); return; }
      if (go.dataset.busy) return;
      go.dataset.busy = '1'; go.disabled = true; go.textContent = 'Sending…'; out.textContent = ''; publishingNow.add(lv.run_id);
      const res = await post('/api/run/' + lv.run_id + '/git/resume', {auth_id: pub.auth_id})
        .catch(e => ({started: false, error: 'Try again was not sent: ' + (e.message || e), recovery: 'Nothing was started; try again.'}));
      delete go.dataset.busy;
      if (res.started || res.already_done || res.kind === 'busy') { go.textContent = 'Resuming…';
        out.append(apvAck('Request received. Resuming the approved operation.'));
        apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); return; }
      publishingNow.delete(lv.run_id); go.disabled = false; go.textContent = 'Try again';
      const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); };
    const row = el('div', 'row'); row.append(go);
    // (Said once: the recovery may already say that the steps done are reused.)
    box.append(row);
    if (!/reused/i.test(pub.recovery || '')) box.append(el('div', 'dim', 'Try again carries out the same approval: what already happened is reused, never repeated.'));
    box.append(out);
  } else if (ph.action === 'approve_again') {
    box.append(el('div', 'dim', (pub.pushed_nothing && !/nothing was pushed/i.test(pub.recovery || '') ? 'Nothing was pushed. ' : '') + 'The candidate and its evidence are kept. '
      + 'Approving below is a new decision; the refused approval is never sent again.'));
    if (pub.kind === 'branch_diverged') {
      const again = el('button', null, 'Read the branches again'); again.id = 'git-refresh-branches'; again.type = 'button';
      again.onclick = () => { apvGitCache.delete(lv.run_id); apvChecked.delete(lv.run_id); apvPreviews.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); };
      const row = el('div', 'row'); row.append(again); box.append(row);
    }
  }
  return box;
}
// The reason approval cannot be offered on the /diff answer r, as an element, or null: a diff that
//   is not the run's, nowhere to publish, a change outside what the task allows, a failed
//   acceptance criterion, a failure that asks for a reload, or a base whose freshness is unknown.
function apvStop(lv, r){
  const pub = lv.publication || {}, ph = lv.phase || {};
  if (!r.matches_run) return errorBox({error: r.mismatch ? 'This is not the candidate the checks examined: ' + r.mismatch + '.' : 'This is not the diff the reviewers read.',
    recovery: 'The working copy changed after the run. Run the task again rather than approving unreviewed work.'});
  const blocking = ((r.evidence || lv.evidence || {}).scope || {}).blocking || [];
  if (blocking.length) { const d = errorBox({error: 'This change touches files the task does not allow: '
    + blocking.map(b => b.path + (b.reason ? ' (' + b.reason + ')' : '')).join('; ') + '.', recovery: 'It cannot be approved. Change the task or run it again.'});
    d.dataset.part = 'scope-blocking'; return d; }
  // A failed acceptance criterion: the server refuses every operation for it (criterion_failed),
  // so the page says so and offers no approval (Review has the failure).
  const bad = ((apvCriteria(lv, r) || {}).criteria || []).filter(x => x.state === 'failed');
  if (bad.length) { const d = errorBox({error: bad.map(x => x.id).join(', ') + (bad.length === 1 ? ' failed its check' : ' failed their checks')
    + ': a change with a failed acceptance criterion cannot be approved.', recovery: 'Review has the failure. Correct the change or the task and run it again.'});
    d.dataset.part = 'criterion-failed'; return d; }
  if (pub.state === 'failed' && ph.action === 'reload') {
    const b = el('button', 'primary', 'Reload and read the change again'); b.id = 'approve-reload';
    b.onclick = () => { diffCache.delete(lv.run_id); apvGitCache.delete(lv.run_id); lastLiveKey = ''; render(); };
    return b;
  }
  const fr = r.freshness || {known: false, error: 'base freshness was not checked'};
  // No GitHub origin: there is no base on GitHub to compare with (approved without publishing: apvLocal).
  if (!fr.known && r.repo) {
    const d = el('div');
    d.append(errorBox({error: 'Could not check whether ' + (fr.default_branch || 'the default branch') + ' has moved since the checks ran: ' + (fr.error || ''),
      recovery: (fr.recovery || 'check the GitHub connection') + '. Approval stays disabled until this is known.'}));
    const again = el('button', null, 'Check again');
    again.onclick = () => { diffCache.delete(lv.run_id); apvGitCache.delete(lv.run_id); lastLiveKey = ''; render(); };
    d.append(again); return d;
  }
  return null;
}

// Section C, Verification: only while criteria are not independently verified (the evidence's
//   acceptance block; without evidence, the /git answer's incomplete ids and "Evidence could not be
//   read."). Its heading says how many ("3 criteria need verification"), one line names them, and
//   Show criteria opens one row per criterion: its text, class, the evidence available and
//   missing, its tests or check, the reviewers' support, and why a check could not run. One Run
//   verification button where the server offers a check (it never changes the candidate). The
//   acknowledgement itself is in Final approval.
// Returns: the section, or null when nothing needs verification.
// Side effects (on click): POST /api/run/<id>/criterion-check {criteria} (one id: {criterion}),
//   then the run is drawn again from the server.
function apvExceptions(ctx){
  const {lv, r, g} = ctx, cr = apvCriteria(lv, r), acc = (cr && cr.acceptance) || {};
  const needs = cr ? acc.needs || cr.needs : (g && g.incomplete) || [];
  if (!needs.length) return null;
  const sec = el('section', 'apv'); sec.dataset.part = 'approve-exceptions'; sec.dataset.needs = needs.join(',');
  const h = el('h2', null, acc.headline || plural(needs.length, 'criterion', 'criteria') + (needs.length === 1 ? ' needs' : ' need') + ' verification');
  h.id = 'apv-exc-head'; sec.setAttribute('aria-labelledby', h.id);
  const line = el('div', 'chg-line', acc.line || needs.join(', ') + (needs.length === 1 ? ' is' : ' are') + ' not independently verified.');
  line.dataset.part = 'exceptions-line'; sec.append(h, line);
  if (!cr) { const n = el('div', 'dim', 'Evidence could not be read.'); n.dataset.part = 'evidence-unread'; sec.append(n); return sec; }
  const more = el('details', 'apv-more'); more.dataset.part = 'exceptions-criteria'; more.dataset.key = 'apv-exc-' + lv.run_id;
  more.append(el('summary', null, 'Show criteria'));
  const ul = el('ul', 'apv-exc-list');
  for (const id of needs) {
    const x = cr.criteria.find(y => y.id === id) || {id, text: '', class: 'unverified', class_label: 'Unverified'};
    const li = el('li'); li.dataset.criterion = id; li.dataset.class = x.class || ''; li.dataset.state = x.state || '';
    const head = el('div'); head.append(el('b', null, id), ' ', x.text || '', ' ', el('span', 'cs', '(' + (x.class_label || x.state_label || '') + ')'));
    li.append(head);
    const dl = el('dl', 'apv-kv');
    // A row of the criterion's evidence.
    const row = (k, v, part) => { const dd = el('dd', null, v); dd.dataset.part = part; dl.append(el('dt', null, k), dd); };
    // A reviewer's account is said once, under Reviewer support.
    const avail = (x.available || []).filter(t => !(x.reviewers || []).some(w => t.toLowerCase().startsWith(w.toLowerCase() + '\'s account')));
    row('Evidence available', avail.length ? avail.join('; ') : (x.reviewers || []).length ? 'Only reviewer accounts' : 'None', 'exc-available');
    row('Evidence missing', x.missing || x.reason || '', 'exc-missing');
    // The recorded tests, else the linked tests Run verification would run, else the check
    // (page/trust.js criterionTests, the Review tab's words); "None linked" only without any.
    row('Test or check', (typeof criterionTests === 'function' && criterionTests(x)) || 'None linked', 'exc-tests');
    row('Reviewer support', (x.reviewers || []).length ? x.reviewers.join(', ') + ' (an account, not a check)' : 'None', 'exc-reviewers');
    li.append(dl);
    // Its last targeted check could not run its tests: why, from the record.
    if ((x.targeted || {}).could_not_run) li.append(checkNotRun(x.targeted.could_not_run));
    ul.append(li);
  }
  more.append(ul); sec.append(more);
  // Run verification: the criteria the server can check on the immutable candidate.
  const ver = acc.verification || null;
  const can = ver ? (ver.available || []).filter(id => needs.includes(id))
    : cr.criteria.filter(x => needs.includes(x.id) && x.check_available).map(x => x.id);
  if (can.length) {
    const tools = el('div', 'apv-tools');
    const b = el('button', 'small', 'Run verification'); b.type = 'button'; b.dataset.part = 'run-verification'; b.dataset.criteria = can.join(',');
    b.title = 'Runs Haskap’s check of ' + can.join(', ') + ' on the candidate as approved. Runs no model and changes nothing.';
    const m = el('span', 'dim'); m.setAttribute('role', 'status'); m.dataset.part = 'verification-status';
    if (ver && ver.busy) { b.disabled = true; m.textContent = 'Not now: ' + String(ver.busy).replace(/\.$/, '') + '.'; }
    b.onclick = async () => { b.disabled = true; m.textContent = 'Verifying ' + can.join(', ') + '… (up to two minutes)';
      const res = await post('/api/run/' + lv.run_id + '/criterion-check', can.length === 1 ? {criterion: can[0]} : {criteria: can})
        .catch(e => ({ok: false, error: String(e)}));
      if (res.ok === false || res.error) { b.disabled = false; m.textContent = 'Not verified: ' + sentence(res.error || '') + (res.recovery ? ' ' + sentence(res.recovery) : ''); return; }
      // What each check found, said once; the tab is then drawn again from the evidence.
      const said = (res.records || []).map(x => x.criterion + ': ' + String(x.result || '').replace(/_/g, ' ')).join('; ');
      m.textContent = said ? 'Checked. ' + said + '.' : 'Checked.'; announce(m.textContent);
      diffCache.delete(lv.run_id); apvPreviews.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); };
    tools.append(b, m); sec.append(tools);
  }
  return sec;
}

// Section B, Destination: repository, base branch (the repository's actual default branch), the
//   action (only the allowed ones), and the feature branch: the suggestion, editable, checked as
//   typed (here at once, then by POST /api/run/<id>/git/validate-branch), or an eligible existing
//   branch. Committing to the default branch is under Advanced, only when the server allows it.
// Returns: {node, update()}. update() sets ctx.branchOk and ctx.branchBad.
function apvDestination(ctx){
  const {o, held, lv} = ctx;
  const sec = el('section', 'apv'); sec.dataset.part = 'approve-destination';
  sec.append(el('h2', null, 'Destination and action'));
  apvRow(sec, 'Repository', o.repo, 'dest-repo');
  const prot = o.protection.state === 'protected' ? ', protected' : o.protection.state === 'unknown' ? ', protection unknown' : '';
  const baseV = apvRow(sec, 'Base branch', null, 'dest-base'); baseV.dataset.branch = o.base;
  baseV.append(el('code', null, o.base), el('span', 'dim', ' (the repository’s default branch' + prot + ')'));
  // The action, as a list of the allowed ones only (what the chosen one does is said once, in
  // Final approval's summary).
  const fs = el('fieldset'); fs.dataset.part = 'dest-actions'; fs.append(el('legend', 'sr-only', 'Action'));
  // A radio for action id with its label and, when given, a hint under it.
  const radio = (id, label, hint) => { const lab = el('label', 'opt'); const rb = document.createElement('input'); rb.type = 'radio'; rb.name = 'apv-action';
    rb.value = id; rb.id = 'apv-action-' + id; rb.checked = held.action === id;
    rb.onchange = () => { if (rb.checked) { held.action = id; ctx.redraw(); } };
    const t = el('span', null, label); if (hint) t.append(el('span', 'hint', hint)); lab.append(rb, t); return lab; };
  for (const [id, , , label] of APV_ACTIONS) if (o.actions.includes(id)) fs.append(radio(id, label));
  apvRow(sec, 'Action', fs);
  // A revision of a pushed candidate goes to the branch it is on, as a fast-forward: shown, not chosen.
  const fol = o.follow ? apvRow(sec, 'Branch', apvCode('`' + o.follow.branch + '`, now at `' + String(o.follow.expected_remote_head || '').slice(0, 12)
    + '`' + (o.follow.pr_number ? ', the branch of pull request #' + o.follow.pr_number : '') + '. The revised commit is added on top; nothing is force-pushed.'), 'dest-follow-up').parentElement : null;
  // The feature branch: a new one (the suggestion, editable) or an eligible existing one.
  const br = el('div'); br.dataset.part = 'dest-branch';
  const brRow = apvRow(sec, 'Feature branch', br).parentElement;
  const eligible = o.branches.filter(b => b.eligible);
  if (held.mode === 'existing' && !eligible.length) held.mode = 'new';
  const modes = el('fieldset');
  if (eligible.length) {
    modes.append(el('legend', 'sr-only', 'New or existing branch'));
    // A radio for branch mode id; child is drawn beside its label.
    const opt = (id, label, child) => { const lab = el('label', 'opt'); const rb = document.createElement('input'); rb.type = 'radio';
      rb.name = 'apv-mode'; rb.value = id; rb.id = 'apv-mode-' + id; rb.checked = held.mode === id;
      rb.onchange = () => { if (rb.checked) { held.mode = id; ctx.redraw(); } };
      const t = el('span', null, label); if (child) t.append(child); lab.append(rb, t); return lab; };
    modes.append(opt('new', 'New branch'));
    const sel = el('select'); sel.id = 'apv-existing'; sel.setAttribute('aria-label', 'Existing branch');
    for (const b of eligible) { const op = el('option', null, b.name); op.value = b.name; sel.append(op); }
    if (!eligible.some(b => b.name === held.existing)) held.existing = eligible[0].name;
    sel.value = held.existing; sel.onchange = () => { held.existing = sel.value; held.mode = 'existing'; ctx.redraw(); };
    modes.append(opt('existing', 'Existing branch ', sel));
    br.append(modes);
  }
  const nameRow = el('div'); nameRow.dataset.part = 'dest-branch-name';
  const lab = el('label', 'sr-only', 'New branch name');
  const inp = el('input'); inp.type = 'text'; inp.id = 'apv-branch'; inp.value = held.branch; lab.htmlFor = inp.id;
  inp.spellcheck = false; inp.autocomplete = 'off'; inp.setAttribute('autocapitalize', 'off');
  const fmsg = el('div', 'fieldmsg'); fmsg.id = 'apv-branch-msg'; fmsg.dataset.part = 'branch-message'; fmsg.setAttribute('aria-live', 'polite');
  inp.setAttribute('aria-describedby', fmsg.id);
  nameRow.append(lab, inp, fmsg); br.append(nameRow);
  // The server's answer about a name, by name (validate-branch), and the newest name asked.
  const checked = apvChecked.get(lv.run_id) || new Map(); apvChecked.set(lv.run_id, checked);
  let asking = '', timer = null;
  // Asks the server about the name typed, shortly after typing stops.
  const ask = name => { clearTimeout(timer); timer = setTimeout(() => { asking = name;
    post('/api/run/' + lv.run_id + '/git/validate-branch', {name, mode: 'new', base: o.base})
      .then(v => { checked.set(name, v); if (asking === name) ctx.redraw(); })
      // Unanswered: the page's own check stands; the preview and the authorisation check it again.
      .catch(() => { checked.set(name, {ok: true, unanswered: true}); if (asking === name) ctx.redraw(); }); }, 250); };
  inp.addEventListener('input', () => { held.branch = inp.value.trim(); ctx.redraw(); });
  // Branches that are not offered, and why (the default branch and Haskap's internal ones aside):
  // the first few, then how many more.
  const refused = o.branches.filter(b => !b.eligible && b.why && b.name !== o.base && !b.name.startsWith('harness/'));
  if (refused.length) { const d = el('div', 'dim'); d.dataset.part = 'dest-branches-refused';
    d.textContent = 'Existing branches not offered: ' + refused.slice(0, 4).map(b => b.name + ' (' + b.why + ')').join('; ')
      + (refused.length > 4 ? '; and ' + (refused.length - 4) + ' more' : '') + '.'; br.append(d); }
  // Advanced: committing straight to the default branch, only when the server knows the action.
  if (o.direct) {
    const adv = el('details', 'apv-adv'); adv.dataset.part = 'dest-advanced'; adv.dataset.key = 'apv-adv-' + lv.run_id;
    adv.append(el('summary', null, 'Advanced'));
    if (o.direct.enabled) adv.append(radio('direct_commit', 'Commit directly to ' + o.base, 'No branch and no pull request. Needs its own confirmation.'));
    else { const n = el('div', 'dim', 'Committing directly to ' + o.base + ' is not offered: ' + (o.direct.why_not || 'this repository does not allow it') + '.');
      n.dataset.part = 'direct-refused'; adv.append(n); }
    if (held.action === 'direct_commit') adv.open = true;
    sec.append(adv);
  }
  // Shows the branch controls the action needs and says what is wrong with the name, if anything.
  const update = () => {
    for (const rb of sec.querySelectorAll('input[name=apv-action]')) rb.checked = rb.value === held.action;
    const follow = held.action === 'push_revision', direct = held.action === 'direct_commit' || follow, existing = held.mode === 'existing' && eligible.length > 0;
    brRow.hidden = direct; nameRow.hidden = existing; if (fol) fol.hidden = !follow;
    const sel = sec.querySelector('#apv-existing'); if (sel) sel.hidden = !existing;
    let why = direct || existing ? '' : apvBranchProblem(held.branch, o), note = '';
    if (!why && !direct && !existing) {
      const v = checked.get(held.branch);
      if (!v) ask(held.branch);
      else if (v.error || v.ok === false) why = v.error || v.why_not || 'This name cannot be used.';
      if (v && why && v.suggested && v.suggested !== held.branch) note = ' Free name: ' + v.suggested + '.';
      if (!why && held.branch === o.suggested) note = 'Suggested name. You can change it.';
    }
    // The server's words as they are (a branch name is not capitalised), ending as a sentence.
    fmsg.dataset.ok = String(!why); fmsg.textContent = [why ? why.replace(/[.;:\s]*$/, '.') : '', note.trim()].filter(Boolean).join(' ');
    ctx.branchBad = !!why;
    inp.setAttribute('aria-invalid', String(!!why));
    ctx.branchOk = !why && (direct || existing || !!checked.get(held.branch));
    fmsg.dataset.checked = String(direct || existing || !!checked.get(held.branch));
  };
  return {node: sec, update};
}
// The head branch approval names now: the default branch for a direct commit, the existing branch
//   chosen, else the new name typed.
function apvBranch(ctx){
  const {held, o} = ctx;
  if (held.action === 'push_revision') return (o.follow || {}).branch || '';
  return held.action === 'direct_commit' ? o.base : held.mode === 'existing' && o.branches.some(b => b.eligible) ? held.existing : held.branch;
}

// Returns the line saying where draft d's text came from (harness.github.drafts): edited by you,
//   a model (and what grounding removed), or the standard text with the server's notice; and
//   whether the records changed after it was edited.
function apvSource(d, edited){
  const s = el('div', 'apv-src'); s.dataset.part = 'message-source';
  const src = String(d.source || '');
  s.dataset.source = edited || d.edited_by_user ? 'edited' : src.startsWith('model:') ? 'model' : 'fallback';
  if (s.dataset.source === 'edited') s.append(el('b', null, 'Edited by you.'), ' This text is what is published.');
  else if (s.dataset.source === 'model') s.append(el('b', null, 'Drafted by ' + (typeof modelName === 'function' ? modelName(src.slice(6)) : src.slice(6)) + '.'),
    ' From the diff, the task and the recorded checks. Read it before approving.'
    + ((d.stripped || []).length ? ' ' + plural(d.stripped.length, 'claim') + ' the records do not support ' + (d.stripped.length === 1 ? 'was' : 'were') + ' removed.' : ''));
  else s.append(el('b', null, d.status === 'drafting' ? 'Drafting.' : 'Standard text.'), ' ' + sentence(d.notice || 'No model drafted it.'));
  if (d.status === 'drafting') s.dataset.drafting = 'true';
  if (d.stale && s.dataset.source === 'edited') s.append(' The run’s records changed after this text was written; Regenerate drafts it from them.');
  return s;
}
// The first GET /api/run/<id>/drafts per run and candidate, shared by every redraw; it answers at
// once (status "drafting" while a model drafts, which apvMessage polls); dropped when it fails, so
// the next drawing asks again.
const apvDrafts = new Map();
// Returns the promise of that answer.
function apvDraftOf(runId, cid){
  const k = runId + '|' + cid; let p = apvDrafts.get(k);
  if (!p) { p = api('/api/run/' + runId + '/drafts?candidate=' + encodeURIComponent(cid));
    p.then(res => { if (res.error) apvDrafts.delete(k); }, () => apvDrafts.delete(k)); apvDrafts.set(k, p); }
  return p;
}
// Section B's Message: the commit message, and the pull request's title and description for a pull
//   request action only; each editable, Regenerate, and where the text came from. Edits are
//   saved to the run's drafts record as typed (POST /api/run/<id>/drafts) and kept across redraws;
//   Regenerate (POST .../drafts/regenerate) never replaces an edit without a second, explicit click.
// Returns: {node, update()}. Sets ctx.text() (the text approval sends, saved first), ctx.current()
//   (that text now, not saved) and ctx.drafted().
function apvMessage(ctx){
  const {lv, c, g, held} = ctx;
  const sec = el('section', 'apv'); sec.dataset.part = 'approve-message';
  const head = el('h2', null, 'Commit message'); sec.append(head);
  const body = el('div'); sec.append(body);
  const cid = (g.candidate || {}).candidate_id || c.candidate_id || '';
  let draft = g.drafts || null, err = null, fields = null;
  // The draft's own text.
  const own = () => ({commit_message: draft.commit_message || '', pr_title: draft.pr_title || '', pr_body: draft.pr_body || ''});
  // Whether text t is the draft's own text.
  const same = t => JSON.stringify(t) === JSON.stringify(own());
  // Draws the fields from what the person typed, else from the draft.
  const draw = () => {
    body.textContent = ''; fields = null;
    if (err) { body.append(errorBox(err)); return; }
    if (!draft) { body.append(el('div', 'dim', 'Drafting the message…')); return; }
    if (held.text && held.text.candidate !== cid) held.text = null;
    const t = held.text || own();
    // A labelled textarea with value v, appended to parent. rows 0: one line of text that wraps
    // (a long title stays readable on a phone): its height follows the text, Enter adds no line
    // and a pasted line break becomes a space, so the text is the one line a title is.
    const field = (parent, id, label, v, rows) => { const lab = el('label', 'dim', label); lab.htmlFor = id;
      const f = el('textarea'); f.rows = rows || 1; f.id = id; f.value = v; parent.append(lab, f);
      if (!rows) { f.className = 'apv-line'; f.setAttribute('aria-multiline', 'false');
        const fit = () => { if (window.CSS && CSS.supports && CSS.supports('field-sizing', 'content')) return;
          f.style.height = 'auto'; if (f.scrollHeight) f.style.height = f.scrollHeight + 'px'; };
        f.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });
        f.addEventListener('input', () => { if (/[\r\n]/.test(f.value)) f.value = f.value.replace(/\r?\n|\r/g, ' '); fit(); });
        requestAnimationFrame(fit); }
      return f; };
    const cm = field(body, 'apv-commit-msg', 'Commit message', t.commit_message, 4);
    const pr = el('div'); pr.dataset.part = 'message-pr'; body.append(pr);
    const prT = field(pr, 'apv-pr-title', 'Pull request title', t.pr_title, 0);
    const prB = field(pr, 'apv-pr-body', 'Pull request description', t.pr_body, 9);
    const smsg = el('div', 'fieldmsg'); smsg.dataset.ok = 'false'; smsg.dataset.part = 'message-save'; smsg.setAttribute('role', 'status'); body.append(smsg);
    const src = el('div'); body.append(src);
    const showSrc = () => { src.textContent = ''; src.append(apvSource(draft, !!held.text)); };
    showSrc();
    const tools = el('div', 'apv-tools'); body.append(tools);
    const regen = el('button', 'small', 'Regenerate'); regen.type = 'button'; regen.id = 'apv-regenerate';
    const sure = el('button', 'small', 'Replace my edits with a new draft'); sure.type = 'button'; sure.id = 'apv-regenerate-confirm'; sure.hidden = true;
    const keep = el('button', 'small ghost', 'Keep my edits'); keep.type = 'button'; keep.id = 'apv-regenerate-keep'; keep.hidden = true;
    const rmsg = el('span', 'dim'); rmsg.setAttribute('role', 'status'); rmsg.dataset.part = 'regenerate-status';
    tools.append(regen, sure, keep, rmsg);
    // While a new draft is being made: the button waits and says so; the draft is followed (poll).
    if (draft.status === 'drafting') { regen.disabled = true; rmsg.textContent = 'Drafting a new message…'; }
    let timer = null;
    // Keeps what was typed (as the draft's own text again when it is), and saves it shortly after.
    const typed = () => { const t2 = {commit_message: cm.value, pr_title: prT.value, pr_body: prB.value};
      held.text = same(t2) && !draft.edited_by_user ? null : {...t2, candidate: cid}; showSrc();
      clearTimeout(timer); if (held.text) timer = setTimeout(() => save().then(() => { smsg.textContent = ''; },
        e => { smsg.textContent = 'Not saved: ' + e.message; }), 500); ctx.redraw(); };
    for (const f of [cm, prT, prB]) f.addEventListener('input', typed);
    // Asks for a new draft (force replaces edits), then shows it.
    const again = async force => { regen.disabled = sure.disabled = true; rmsg.textContent = 'Drafting…';
      const res = await post('/api/run/' + lv.run_id + '/drafts/regenerate', {candidate: cid, force}).catch(e => ({error: String(e)}));
      regen.disabled = sure.disabled = false;
      if (res.kind === 'edited' && !force) { sure.hidden = keep.hidden = false; regen.hidden = true; rmsg.textContent = 'You edited this text. A new draft replaces your edits.'; return; }
      // A draft already being made (another tab or an earlier press): follow it, never refuse.
      if (res.kind === 'drafting') { draft = {...draft, status: 'drafting'}; draw(); poll(); return; }
      if (res.error) { rmsg.textContent = 'Not regenerated: ' + res.error; return; }
      draft = res; held.text = null; draw(); ctx.redraw(); poll(); };
    regen.onclick = () => { if (held.text || draft.edited_by_user) { sure.hidden = keep.hidden = false; regen.hidden = true;
      rmsg.textContent = 'You edited this text. A new draft replaces your edits.'; } else again(false); };
    sure.onclick = () => again(true);
    keep.onclick = () => { sure.hidden = keep.hidden = true; regen.hidden = false; rmsg.textContent = ''; };
    fields = {cm, prT, prB, pr};
    update();
  };
  // Saves the typed text to the drafts record. Resolves to the saved draft, whose text_sha256 is
  // the record's own hash of exactly this text. Errors: rejects when the server refuses it.
  const save = () => {
    if (!held.text) return Promise.resolve(draft);
    const t = held.text;
    return post('/api/run/' + lv.run_id + '/drafts', {candidate: cid, commit_message: t.commit_message, pr_title: t.pr_title, pr_body: t.pr_body})
      .then(res => { if (res.error) throw new Error(res.error); if (held.text === t) draft = res; return res; });
  };
  // The three texts approval sends with the hash of exactly them: saved first when edited.
  ctx.text = async () => {
    if (!draft) throw new Error('the message has not been drafted yet');
    const t = held.text ? {commit_message: held.text.commit_message, pr_title: held.text.pr_title, pr_body: held.text.pr_body} : own();
    const d = held.text ? await save() : draft;
    if (d.commit_message !== t.commit_message || d.pr_title !== t.pr_title || d.pr_body !== t.pr_body) throw new Error('your edit was not saved');
    return {...t, approved_text_sha256: d.text_sha256, edited_by_user: !!d.edited_by_user};
  };
  // The text approval would send now, for the preview (not saved).
  ctx.current = () => draft ? (held.text ? {commit_message: held.text.commit_message, pr_title: held.text.pr_title, pr_body: held.text.pr_body} : own()) : null;
  ctx.drafted = () => !!draft && !!((ctx.current() || {}).commit_message || '').trim();
  // Shows the pull request fields only for a pull request action.
  const update = () => {
    const isPr = APV_PR.has(held.action);
    head.textContent = isPr ? 'Commit message and pull request' : 'Commit message';
    if (fields) fields.pr.hidden = !isPr;
  };
  // While a model drafts (status "drafting"), the record's text is shown and the draft is read
  // again every few seconds until it is ready; what the person typed meanwhile is kept, and
  // Regenerate is offered again once it is ready.
  const poll = () => { if (!draft || draft.status !== 'drafting') return;
    setTimeout(() => { if (!sec.isConnected) return;
      api('/api/run/' + lv.run_id + '/drafts?candidate=' + encodeURIComponent(cid)).then(res => {
        if (res.error || !sec.isConnected) return;
        const was = draft; draft = res; apvDrafts.set(lv.run_id + '|' + cid, Promise.resolve(res));
        if (held.text || res.text_sha256 === was.text_sha256) { if (fields) { const src = sec.querySelector('[data-part=message-source]'); if (src) src.replaceWith(apvSource(draft, !!held.text));
          const rg = sec.querySelector('#apv-regenerate'), rm = sec.querySelector('[data-part=regenerate-status]');
          if (rg && draft.status !== 'drafting') { rg.disabled = false; if (rm && rm.textContent === 'Drafting a new message…') rm.textContent = ''; } } }
        else { draw(); ctx.redraw(); }
        poll(); }).catch(() => {}); }, 3000); };
  // The draft's answer: drawn, then followed while drafting.
  const got = res => { if (res.error) err = {error: 'The message could not be drafted: ' + res.error, recovery: res.recovery}; else draft = res;
    draw(); ctx.redraw(); poll(); };
  if (draft) { draw(); poll(); }
  else { draw(); apvDraftOf(lv.run_id, cid).then(got)
    .catch(() => { err = {error: 'The message could not be read.', recovery: 'Reload the page.'}; draw(); }); }
  return {node: sec, update};
}

// Section D, Final approval: the integrity line, "You're about to publish" (the server's preview
//   summary, else the page's own until it answers: apvSummaryInto), the decisions this approval
//   needs (a moved base, a direct commit to the default branch with its own confirmation, "I have
//   reviewed this change.", and while criteria are not independently verified the acknowledgement
//   that says how many), one button named by the operation with Request changes beside it
//   (apvOtherDecisions), and Technical details folded (apvTechnical: the exact commit, the
//   identities and the authorization text).
//   Each tick is held only while what it acknowledges is unchanged; a cleared tick is said.
// Returns: {update()}; draws into sec.
// Side effects: POST .../git/preview as the values change; the button posts .../git/authorize
//   with the exact candidate, destination, action, branch, base, texts and their hash, the
//   decisions shown, and the preview's sentence, sentence_sha256 and commit_time (a new
//   authorisation each time: Try again on a failed one is apvFailure's).
function apvDecision(ctx, sec){
  const {lv, st, r, c, o, held} = ctx;
  const fr = o.fr;
  sec.append(apvIntegrity(st));
  const notice = el('div', 'notice'); notice.setAttribute('role', 'status'); notice.dataset.part = 'ack-changes';
  // Adds a line to what changed since the person ticked, once.
  const say = t => { if (!held.why.includes(t)) held.why.push(t); };
  // Draws what the person acknowledged that has changed (hidden when nothing has).
  const drawWhy = () => { notice.textContent = ''; notice.hidden = !held.why.length;
    if (!held.why.length) return;
    notice.append(el('b', null, 'What you acknowledged has changed.'));
    for (const x of held.why) notice.append(el('div', null, x)); };
  sec.append(notice);
  // What approving does, in a few rows and one sentence (said to a screen reader when it changes).
  const sum = el('div', 'apv-sum'); sum.dataset.part = 'approve-summary'; sum.setAttribute('aria-live', 'polite'); sec.append(sum);
  const boxes = [];
  // A required checkbox bound to held[key], holding value while ticked. Returns it.
  const tick = (parent, id, text, key, value) => { const lab = el('label', 'ack'); const cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = id;
    lab.append(cb, el('span', null, text)); cb.checked = held[key] === value;
    cb.addEventListener('change', () => { held[key] = cb.checked ? value : ''; held.why = []; drawWhy(); ctx.redraw(); });
    parent.append(lab); boxes.push(cb); return cb; };
  // A moved default branch: a separate decision, for that head only.
  let acceptHead = '';
  if (held.stale && (fr.fresh || held.stale !== fr.head_sha)) {
    if (!fr.fresh) say('Your “publish anyway” was cleared: ' + fr.default_branch + ' moved again, from '
      + held.stale.slice(0, 12) + ' to ' + fr.head_sha.slice(0, 12) + '. Decide again about this head.');
    held.stale = '';
  }
  if (!fr.fresh) {
    const n = el('div', 'notice'); n.dataset.part = 'stale-base';
    n.append(el('b', null, fr.default_branch + ' has moved since the checks ran.'),
      el('div', null, 'The checks and reviews ran against ' + fr.base_sha.slice(0, 12) + '. ' + fr.default_branch + ' is now at '
        + fr.head_sha.slice(0, 12) + ', ' + plural(Number(fr.ahead_by) || 0, 'commit') + ' ahead, untested with this change. The PR would say so.'));
    tick(n, 'ack-stale', 'Publish anyway, knowing the checks do not cover the combined change (only while ' + fr.default_branch
      + ' is still at ' + fr.head_sha.slice(0, 12) + ').', 'stale', fr.head_sha);
    sec.append(n); acceptHead = fr.head_sha;
  }
  // A direct commit to the default branch: its own confirmation of everything it does.
  const direct = el('div', 'notice'); direct.dataset.part = 'direct-confirm'; direct.hidden = true; sec.append(direct);
  let directCbs = [];
  const readLab = el('label', 'ack'); const read = document.createElement('input'); read.type = 'checkbox'; read.id = 'ack-read';
  readLab.append(read, el('span', null, 'I have reviewed this change.')); sec.append(readLab);
  // The criteria not independently verified (section C lists them): accepted only by an explicit
  // tick that says how many. (A failed criterion never gets here: apvStop.)
  const cr = apvCriteria(lv, r), needs = cr ? cr.needs : (ctx.g.incomplete || []);
  if (needs.length) {
    const key = needs.join(',');
    if (held.incomplete && held.incomplete !== key) held.incomplete = '';
    tick(sec, 'ack-incomplete', ((cr || {}).acceptance || {}).acknowledgment || 'I understand that ' + (needs.length === 1 ? '1 criterion has'
      : needs.length + ' criteria have') + ' not been independently verified.', 'incomplete', key);
  }
  const problems = el('div'); problems.dataset.part = 'approve-problems'; sec.append(problems);
  const go = el('button', 'primary'); go.id = 'approve'; go.type = 'button';
  // Beside the button, the decision that is not an approval: Request changes.
  const apv = apvApproval(lv, st, ctx.g), other = apvOtherDecisions(lv, apvIdent(ctx.g, c, r), apv);
  const row = el('div', 'row'); row.append(go, ...other.buttons); if (!gh.connected) row.append(el('span', 'warn-note', 'connect GitHub first'));
  const out = el('div'); out.dataset.part = 'approve-result';
  const tech = apvTechnical('apv-tech-' + lv.run_id);
  sec.append(row, out, other.panel, tech.node);
  // What a read tick is of: the change itself (its commit, repository and the base it was checked
  // on). The action and branch are what the summary and the button name, not what was read.
  const subject = () => JSON.stringify({commit: r.tip || '', destination: o.repo, base: r.base_sha || ''});
  // Clears a read tick whose subject changed, saying what changed; says a base that moved after it.
  const checkRead = () => {
    const key = subject();
    if (held.read && held.read !== key) {
      const was = JSON.parse(held.read), now = JSON.parse(key), changed = [];
      if (was.commit !== now.commit) changed.push('the commit (' + was.commit.slice(0, 12) + ' → ' + now.commit.slice(0, 12) + ')');
      if (was.destination !== now.destination) changed.push('the repository (now ' + now.destination + ')');
      if (was.base !== now.base) changed.push('the base it was checked on');
      say('Your “I have reviewed this change” was cleared: ' + changed.join(' and ') + ' changed after you ticked it. Review the change again before approving.');
      held.read = '';
    }
    if (held.read === key && !fr.fresh && !held.moved) say(fr.default_branch
      + ' moved after you ticked “I have reviewed this change”. That still stands; the separate decision above is now required too.');
    held.moved = !fr.fresh;
    read.checked = held.read === key;
  };
  read.addEventListener('change', () => { held.read = read.checked ? subject() : ''; held.why = []; drawWhy(); ctx.redraw(); });
  const prOf = id => APV_ACTIONS.find(a => a[0] === id) || ['direct_commit', 'direct_commit', null];
  // The authorization body for the chosen values and text t (what /git/preview and
  // /git/authorize read: harness.github.stages.check_request).
  const bodyOf = t => { const a = prOf(held.action), existing = held.mode === 'existing' && held.action !== 'direct_commit' && o.branches.some(b => b.eligible);
    const head = apvBranch(ctx), isPr = APV_PR.has(held.action);
    // A revision of a pushed candidate: a fast-forward of the branch it is on (approval.follow_up).
    if (held.action === 'push_revision') return {operation: 'push_revision', confirm: true, repo: o.repo, base: o.base, head_branch: head,
      expected_remote_head: (o.follow || {}).expected_remote_head || '', candidate_commit: o.candidate.commit || r.tip || '', candidate_tree: o.candidate.tree || '',
      commit_message: t.commit_message, pr_title: t.pr_title, pr_body: t.pr_body, accept_stale_base: acceptHead, accept_incomplete: needs.join(',')};
    return {operation: a[1], confirm: true, repo: o.repo, base: o.base, head_branch: head, branch_mode: existing ? 'existing' : 'new',
      expected_remote_head: existing ? ((o.branches.find(b => b.name === head) || {}).sha || '') : '',
      candidate_commit: o.candidate.commit || r.tip || '', candidate_tree: o.candidate.tree || '', final_commit: ((ctx.g.status || {}).final_commit || {}).sha || '',
      // All three texts, for every action: the approved hash is of the three as stored.
      commit_message: t.commit_message, pr_title: t.pr_title, pr_body: t.pr_body,
      ...(isPr ? {draft: a[2] !== false} : {}), accept_stale_base: acceptHead, accept_incomplete: needs.join(','),
      first_base_commit: !!(o.firstBase.needed || fr.empty_remote), confirm_direct: held.action === 'direct_commit',
      acknowledge_unknown_protection: held.action === 'direct_commit' && o.protection.state === 'unknown'}; };
  // The page's own summary for the chosen values.
  const mine = () => apvSummaryLocal({action: held.action, repo: o.repo, base: o.base, branch: apvBranch(ctx),
    existing: held.mode === 'existing' && held.action !== 'direct_commit' && o.branches.some(b => b.eligible),
    empty: !!(o.firstBase.needed || fr.empty_remote), files: (o.candidate.files || r.files || []).length});
  // The server's preview of the values now: its summary, sentence and problems, kept by the body it was of.
  const kept = apvPreviews.get(lv.run_id) || {};
  let preview = kept.answer || null, previewKey = kept.key || '', previewTimer = null, drawnSum = '';
  const askPreview = () => { const t = ctx.current(); if (!t || ctx.branchBad) return;
    const b = bodyOf(t), k = JSON.stringify(b); if (k === previewKey) return; previewKey = k; preview = null;
    clearTimeout(previewTimer); previewTimer = setTimeout(() => post('/api/run/' + lv.run_id + '/git/preview', b)
      .then(p => { if (previewKey === k) { preview = p; apvPreviews.set(lv.run_id, {key: k, answer: p}); draw(); } }).catch(() => {}), 200); };
  // Draws the direct-commit confirmation for the chosen values: what the summary does not say
  // (protection, checks, consequences) and its own ticks.
  const drawDirect = () => {
    direct.textContent = ''; direct.hidden = held.action !== 'direct_commit'; directCbs = [];
    if (direct.hidden) return;
    direct.append(el('b', null, 'Commit directly to ' + o.base + ': check each line.'));
    const dl = el('div');
    apvRow(dl, 'Protection', apvCode('`' + o.base + '` ' + (o.protection.state === 'protected' ? 'is protected; GitHub applies its rules'
      : o.protection.state === 'unknown' ? 'protection unknown: ' + (o.protection.reason || 'GitHub did not say') : 'is not protected')));
    const req = o.protection.required_checks;
    const rs = typeof reviewSummary === 'function' ? reviewSummary(lv, st, c) : null;
    apvRow(dl, 'Checks', sentence((rs && rs.word) || (typeof reviewVerdict === 'function' && (reviewVerdict(lv, st, c) || {}).word) || 'see Review').replace(/\.$/, '')
      + (req && req.length ? '. GitHub requires: ' + req.join(', ') + '.' : '.'));
    apvRow(dl, 'Consequences', 'No pull request and no review on GitHub. The change is on ' + o.base + ' at once; undoing it needs a new commit. '
      + 'Haskap never force-pushes: if ' + o.base + ' moved, nothing is pushed.');
    direct.append(dl);
    const dkey = o.repo + '@' + o.base + '@' + (o.candidate.commit || r.tip);
    // A required checkbox of the direct commit, bound to held[k].
    const one = (id, text, k) => { const lab = el('label', 'ack'); const cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = id;
      cb.checked = held[k] === dkey; cb.addEventListener('change', () => { held[k] = cb.checked ? dkey : ''; ctx.redraw(); });
      lab.append(cb, el('span', null, text)); direct.append(lab); directCbs.push(cb); };
    one('ack-direct', 'I authorise committing this candidate directly to ' + o.base + ' in ' + o.repo + '.', 'direct');
    if (o.protection.state === 'unknown') one('ack-protection', 'I know Haskap could not read ' + o.base + '’s protection rules; GitHub still applies them.', 'unknownProt');
  };
  // Draws the summary, Technical details, the server's problems and the button.
  const draw = () => {
    const current = ctx.current(), k = current ? JSON.stringify(bodyOf(current)) : '';
    const fresh = !!preview && previewKey === k, ok = fresh && !!preview.ok;
    // The server's summary (of the authorization it would record) once it answers; the page's before.
    const s = ok && preview.summary ? preview.summary : null, shown = s || mine();
    const sk = JSON.stringify([{...shown, technical: null}, s ? 'server' : 'page']);
    if (sk !== drawnSum) { drawnSum = sk; apvSummaryInto(sum, shown, s ? 'server' : 'page'); }
    // The exact values: the page's own, then the preview's, then its summary's technical record.
    tech.fill({candidate_commit: o.candidate.commit || r.tip || '', candidate_branch: o.candidate.internal_branch || c.branch || '',
      reviewed_tree: o.candidate.tree || r.tree || '', run_base_commit: o.candidate.base_sha || '', current_base_head: fr.head_sha || '',
      repository: o.repo, head_branch: apvBranch(ctx), base_branch: o.base,
      ...(ok ? {final_commit: preview.final_commit || '', auth_id: preview.auth_id || '', sentence: preview.sentence || '',
        sentence_sha256: preview.sentence_sha256 || '', commit_time: preview.commit_time || 0,
        author: preview.commit_author || (preview.identity && preview.identity.name ? preview.identity.name + (preview.identity.email ? ' <' + preview.identity.email + '>' : '') : ''),
        email_source: (preview.identity || {}).email_source || ''} : {}),
      ...((s && s.technical) || {})}, ok && preview.sentence ? 'server' : 'page');
    tech.say.dataset.action = held.action;
    problems.textContent = '';
    if (fresh && preview.ok === false) for (const p of preview.problems || []) { const e = errorBox(p); e.dataset.kind = p.kind || ''; problems.append(e);
      // No account to be the commit's author: the fix is to connect GitHub.
      if (p.kind === 'no_identity') { const b = el('button', null, 'Connect GitHub'); b.type = 'button'; b.dataset.part = 'connect-for-author'; b.onclick = () => openGithub(); e.append(b); } }
    if (!go.dataset.busy) go.textContent = shown.button || 'Approve';
    const needed = [...boxes, read, ...directCbs];
    go.disabled = !!go.dataset.busy || (!!apv && !!apv.can && apv.can.approve === false) || !needed.every(x => x.checked) || ctx.branchOk === false
      || !(ctx.drafted && ctx.drafted()) || !ok;
  };
  const update = () => { checkRead(); drawWhy(); drawDirect(); askPreview(); draw(); };
  // Pressed: at once "Sending…" on the button and under it (a second press sends nothing);
  // "Approval recorded. …" only once the server says the authorization is recorded; a refusal
  // gives the button back with the server's reason.
  go.onclick = async () => {
    if (!gh.connected) { openGithub(); return; }
    if (publishingNow.has(lv.run_id) || go.dataset.busy) return;
    go.dataset.busy = '1'; go.disabled = true; go.textContent = 'Sending…'; out.textContent = '';
    // (Kept across a redraw while it is sent: the tab then shows the same "Sending…".)
    out.append(apvAck('Sending your approval…', 'sending')); apvSending.add(lv.run_id); publishingNow.add(lv.run_id);
    // (No other decision while this one is sent.)
    const others = other.buttons.filter(b => !b.disabled); for (const b of others) b.disabled = true;
    const op = held.action;
    let res;
    try {
      const t = await ctx.text();
      const b = {...bodyOf(t), approved_text_sha256: t.approved_text_sha256, edited_by_user: t.edited_by_user};
      // The previewed sentence (and its hash) and commit time, echoed: the server refuses an
      // authorisation whose sentence is not the one previewed, and the commit made is the one it names.
      if (preview && previewKey === JSON.stringify(bodyOf(t))) {
        if (preview.commit_time) b.commit_time = preview.commit_time;
        if (preview.sentence) { b.sentence = preview.sentence; b.sentence_sha256 = preview.sentence_sha256 || ''; }
        // The author shown: another account at approval is refused as changed.
        if (preview.commit_author) b.commit_author = preview.commit_author;
      }
      res = await post('/api/run/' + lv.run_id + '/git/authorize', b);
    } catch (e) { res = {started: false, error: e.message === 'locked' ? 'You were signed out.' : 'The approval was not sent: ' + (e.message || e), recovery: 'Nothing was started; try again.'}; }
    apvSending.delete(lv.run_id); out.textContent = '';
    if (res.started || res.kind === 'busy') {
      if (res.started) { go.textContent = 'Approval recorded'; out.append(apvAck(APV_ACK[op] || APV_ACK.prepare_commit)); }
      apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); return; }
    publishingNow.delete(lv.run_id); delete go.dataset.busy; for (const b of others) b.disabled = false;
    // Refused: the reason under the button, also when the tab was drawn again meanwhile (the
    // new drawing shows it: apvRefused). Refused because the text changed after this tab read
    // it: drawn again from the drafts record now, so the newer text is what the person reads.
    if (res.kind === 'text_changed') { for (const k of [...apvDrafts.keys()]) if (k.startsWith(lv.run_id + '|')) apvDrafts.delete(k);
      apvGitCache.delete(lv.run_id); apvRefused.set(lv.run_id, res); lastLiveKey = ''; renderRun(lv.run_id); return; }
    if (!go.isConnected) { apvRefused.set(lv.run_id, res); lastLiveKey = ''; renderRun(lv.run_id); return; }
    const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); previewKey = ''; update();
  };
  // A refusal the page received after this tab was drawn again: shown once, here.
  const late = apvRefused.get(lv.run_id);
  if (late) { apvRefused.delete(lv.run_id); const e = errorBox(late); e.dataset.kind = late.kind || ''; out.append(e); }
  return {update};
}

// Final approval for a run whose project has no GitHub origin (the /git answer's github.kind
//   no_remote): nothing is published, so approving records the person's approval and keeps the
//   change to download (Download patch, above) and apply to the project. "I have reviewed this
//   change", the criteria not independently verified accepted by an explicit tick, then Approve
//   beside Request changes (apvOtherDecisions).
// Side effects (on click): Approve posts POST /api/run/<id>/git/approve-local {candidate_id,
//   candidate_commit, candidate_tree, accept_incomplete, request_id, seen_seq}; at once
//   "Sending…", then the run is drawn again from the server's answer; a refusal shows its words.
function apvLocal(ctx, sec){
  const {lv, st, r, c, g, held} = ctx;
  sec.append(apvIntegrity(st));
  const note = el('p'); note.dataset.part = 'approve-local-note';
  note.append(el('b', null, 'Nothing is published. '), 'This project has no GitHub origin. Approving records your approval of this candidate; '
    + 'the change stays here: download its patch (Download patch, above) and apply it in your project with ',
  el('code', null, 'git apply'), '. To publish instead, add a GitHub origin remote to the project and run the task again.');
  sec.append(note);
  const boxes = [];
  const readLab = el('label', 'ack'); const read = document.createElement('input'); read.type = 'checkbox'; read.id = 'ack-read';
  readLab.append(read, el('span', null, 'I have reviewed this change.')); sec.append(readLab); boxes.push(read);
  const subject = r.tip || c.commit || '';
  read.checked = !!held.read && held.read === subject;
  const cr = apvCriteria(lv, r), needs = cr ? cr.needs : (g.incomplete || []);
  if (needs.length) {
    const key = needs.join(','); if (held.incomplete && held.incomplete !== key) held.incomplete = '';
    const lab = el('label', 'ack'); const cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = 'ack-incomplete';
    lab.append(cb, el('span', null, ((cr || {}).acceptance || {}).acknowledgment || 'I understand that ' + (needs.length === 1 ? '1 criterion has'
      : needs.length + ' criteria have') + ' not been independently verified.'));
    cb.checked = held.incomplete === key; cb.addEventListener('change', () => { held.incomplete = cb.checked ? key : ''; sync(); });
    sec.append(lab); boxes.push(cb);
  }
  const go = el('button', 'primary', 'Approve'); go.id = 'approve'; go.type = 'button';
  const apv = apvApproval(lv, st, g), ident = apvIdent(g, c, r), other = apvOtherDecisions(lv, ident, apv);
  const row = el('div', 'row'); row.append(go, ...other.buttons);
  const out = el('div'); out.dataset.part = 'approve-result';
  sec.append(row, out, other.panel);
  // The Approve button: enabled once every tick is ticked and the approval state allows it.
  const sync = () => { if (!go.dataset.busy) go.disabled = !boxes.every(x => x.checked) || (!!apv && !!apv.can && apv.can.approve === false); };
  read.addEventListener('change', () => { held.read = read.checked ? subject : ''; sync(); });
  sync();
  go.onclick = async () => {
    if (go.dataset.busy) return;
    go.dataset.busy = '1'; go.disabled = true; go.textContent = 'Sending…'; out.textContent = '';
    out.append(apvAck('Sending your approval…', 'sending'));
    if (!held.localId) held.localId = apvRequestId('al');
    const res = await post('/api/run/' + lv.run_id + '/git/approve-local', {candidate_id: ident.candidate_id, candidate_commit: ident.commit,
      candidate_tree: ident.tree, accept_incomplete: needs.join(','), request_id: held.localId, ...(apv && apv.seq != null ? {seen_seq: apv.seq} : {})})
      .catch(e => ({ok: false, net: true, error: 'Your approval was not sent: ' + (e.message || e), recovery: 'Press Approve again: the same approval is sent, never a second one.'}));
    out.textContent = '';
    if (res.ok) { go.textContent = 'Approved'; out.append(apvAck('Approval recorded. Nothing is published.'));
      if (res.approval) approvalNow.set(lv.run_id, res.approval);
      if (typeof loadSidebar === 'function') loadSidebar().catch(() => {});
      apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); return; }
    delete go.dataset.busy; go.textContent = 'Approve'; if (!res.net) held.localId = '';
    const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); sync();
  };
}
// A candidate approved with no GitHub origin (approval a, state approved_locally): the approval's
//   words, the approved commit and Haskap's candidate branch, how to apply the change to the project,
//   and Request changes while a.can allows it.
// Returns: the section (data-part approved-local).
function apvLocalApproved(lv, st, a, c, r){
  const sec = el('section', 'apv publish'); sec.dataset.part = 'approved-local';
  sec.append(el('h2', null, 'Approved'), el('p', null, sentence(String(a.words || 'Nothing is published.').replace(/^Approved\.\s*/, ''))));
  const dl = el('div');
  apvRow(dl, 'Commit', el('code', null, String(r.tip || c.commit || '').slice(0, 12)));
  if (c.branch) apvRow(dl, 'Candidate branch', el('code', null, c.branch));
  apvRow(dl, 'To use it', 'Download patch (above), then in your project run git apply with that file.');
  sec.append(dl);
  const other = apvOtherDecisions(lv, apvIdent(null, c, r), a);
  if (a.can && a.can.request_changes) { const row = el('div', 'row'); row.append(...other.buttons); sec.append(row, other.panel); }
  return sec;
}
// ------------------------------------------------------------ request changes
// The run's approval state as the newest answer says it (the highest seq of the run's record, the
//   /git answer g and the page's own last decision: approvalOf), or null when none says one.
function apvApproval(lv, st, g){
  const a = approvalOf(lv.run_id, st.pub), b = g && g.approval && typeof g.approval === 'object' ? g.approval : null;
  return b && (!a || Number(b.seq || 0) > Number(a.seq || 0)) ? b : a;
}
// The candidate a decision names: its id, commit and tree, from the /git answer g, else the /diff
//   answer r and the run's candidate c. Returns {candidate_id, commit, tree}.
function apvIdent(g, c, r){
  const k = (g && g.candidate) || {};
  return {candidate_id: k.candidate_id || c.candidate_id || '', commit: k.commit || r.tip || c.commit || '', tree: k.tree || r.tree || ''};
}
// A new id for one press of Submit changes: the server answers the same id again with its first
//   answer and records nothing new (a resend, never a second request).
function apvRequestId(kind){
  const b = new Uint8Array(8); crypto.getRandomValues(b);
  return kind + '-' + Date.now().toString(36) + '-' + [...b].map(x => x.toString(16).padStart(2, '0')).join('');
}
// What stays on GitHub after a remote effect (approval a's kept_on_github), as a sentence; '' when
//   nothing of this run is on GitHub.
const apvKept = a => a && a.remote_effect && a.kept_on_github ? sentence(a.kept_on_github) : '';
// Request changes for candidate ident (apvIdent), as approval a allows it (a.can.request_changes;
//   offered when a is null). It opens a small panel under the buttons: a multiline description,
//   Cancel and Submit changes (disabled while blank). The text typed is kept across redraws and
//   after a refusal. Submit posts POST /api/run/<id>/git/request-changes {candidate_id,
//   candidate_commit, candidate_tree, feedback (trimmed), request_id, seen_seq (a.seq)}: at once
//   "Sending…" (a second press sends nothing), then "Request received. Preparing the revision."
//   once the server recorded it. One request id per submission: sending the same text again
//   after a failure that may not have reached the server reuses the id. A refusal shows the
//   server's words and recovery; nothing was recorded. (A rejection is not offered here; a
//   candidate rejected earlier is shown as rejected: apvRejected.)
// Inputs: opts.after names the published state ("after publication" words) when set.
// Returns: {buttons: [the Request changes button], panel: the element under it}.
// Side effects: on success, keeps the answer's approval (approvalNow) and redraws the run.
function apvOtherDecisions(lv, ident, a, opts = {}){
  const held = apvHeldOf(lv), can = (a && a.can) || null;
  const rc = el('button', 'ghost', 'Request changes'); rc.id = 'request-changes'; rc.type = 'button';
  rc.disabled = !!can && can.request_changes === false;
  rc.setAttribute('aria-expanded', 'false');
  const panel = el('div'); panel.dataset.part = 'other-decisions';
  // Sends body; returns the server's answer or, when it did not answer, an answer saying so
  // (net: the same id is sent again on the next press).
  const send = body => post('/api/run/' + lv.run_id + '/git/request-changes', body)
    .catch(e => ({ok: false, net: true, error: 'Your request was not sent: ' + (e.message || e),
      recovery: 'Press the button again: the same request is sent, never a second one.'}));
  // After an answer that says it was recorded: its approval kept, the run drawn again.
  const done = res => { held.ask = ''; held.sent = null;
    if (res.approval) approvalNow.set(lv.run_id, res.approval);
    // The sidebar says the decision at once (runItem reads approvalNow), then as the server reads it.
    if (typeof loadSidebar === 'function') loadSidebar().catch(() => {});
    // A change request recorded whose revision did not start: why, until the revision says more.
    const rs = res.revision_start;
    if (rs && rs.started === false && !rs.repeated && !rs.duplicate && rs.error) revStartRefused.set(lv.run_id, rs); else revStartRefused.delete(lv.run_id);
    apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); };
  // Shows the refusal res in box (its kind as data-kind), with Read the candidate again when the
  // page showed an older candidate or decision than the server's.
  const refused = (box, res) => { box.textContent = ''; const e = errorBox(res); e.dataset.kind = res.kind || ''; box.append(e);
    if (['candidate_changed', 'stale_view'].includes(res.kind)) { const b = el('button', 'small', 'Read the candidate again'); b.type = 'button';
      b.dataset.part = 'decision-reload'; b.onclick = () => { diffCache.delete(lv.run_id); apvGitCache.delete(lv.run_id); lastLiveKey = ''; render(); };
      box.append(b); } };
  // The id for this submission of text: the last one again when it was not answered, else new.
  const idFor = text => { const s = held.sent;
    if (s && s.text === text && s.candidate === ident.candidate_id) return s.id;
    held.sent = {text, candidate: ident.candidate_id, id: apvRequestId('rc')}; return held.sent.id; };
  const identBody = () => ({candidate_id: ident.candidate_id, candidate_commit: ident.commit, candidate_tree: ident.tree,
    ...(a && a.seq != null ? {seen_seq: a.seq} : {})});
  // Draws the open panel (or none).
  const draw = () => {
    panel.textContent = '';
    rc.setAttribute('aria-expanded', String(held.ask === 'changes'));
    if (held.ask === 'changes') panel.append(askChanges());
  };
  // The Request changes panel.
  const askChanges = () => {
    const box = el('div', 'apv-ask'); box.dataset.part = 'request-changes'; box.setAttribute('role', 'group'); box.setAttribute('aria-labelledby', 'rc-head');
    const h = el('h3', null, 'Request changes'); h.id = 'rc-head';
    const say = el('p', null, 'Describe what you want changed before this candidate can be approved.'); say.id = 'rc-say';
    const ta = el('textarea'); ta.id = 'rc-feedback'; ta.rows = 5; ta.maxLength = 8000; ta.value = held.feedback;
    ta.setAttribute('aria-labelledby', 'rc-head'); ta.setAttribute('aria-describedby', 'rc-say rc-next');
    const next = el('p', 'dim'); next.id = 'rc-next';
    next.textContent = 'Haskap keeps this candidate and its evidence, gives your words to the Task Planner as an instruction, and revises the candidate from where it is. '
      + 'The revised candidate is checked and reviewed again and needs your approval. Nothing is sent to GitHub now.'
      + (apvKept(a) ? ' ' + apvKept(a) + ' A revision changes it only after you approve the revised candidate.' : '');
    next.append(' ', helpLink('revisions', 'How revisions work'));
    const out = el('div'); out.dataset.part = 'rc-result'; out.setAttribute('role', 'status');
    const cancel = el('button', 'ghost', 'Cancel'); cancel.id = 'rc-cancel'; cancel.type = 'button';
    const go = el('button', 'primary', 'Submit changes'); go.id = 'rc-submit'; go.type = 'button';
    const row = el('div', 'row'); row.append(cancel, go);
    const sync = () => { held.feedback = ta.value; if (!go.dataset.busy) go.disabled = !ta.value.trim(); };
    ta.addEventListener('input', sync); sync();
    cancel.onclick = () => { held.ask = ''; draw(); rc.focus(); };
    go.onclick = async () => {
      const text = ta.value.trim(); if (!text || go.dataset.busy) return;
      go.dataset.busy = '1'; go.disabled = cancel.disabled = ta.readOnly = true; go.textContent = 'Sending…'; out.textContent = '';
      out.append(apvAck('Sending your request…', 'sending'));
      const res = await send({...identBody(), feedback: text, request_id: idFor(text)});
      out.textContent = '';
      if (res.ok) { go.textContent = 'Request received'; out.append(apvAck('Request received. Preparing the revision.'));
        held.feedback = ''; done(res); return; }
      delete go.dataset.busy; go.textContent = 'Submit changes'; cancel.disabled = ta.readOnly = false;
      // Refused: nothing was recorded, so the next press is a new request; the text stays.
      if (!res.net) held.sent = null;
      sync(); refused(out, res);
    };
    box.append(h, say, ta, next, row, out);
    return box;
  };
  // Opens (or closes) the panel; an opened one takes the focus.
  rc.onclick = () => { held.ask = held.ask === 'changes' ? '' : 'changes'; draw(); const f = document.getElementById('rc-feedback'); if (f) f.focus(); };
  draw();
  return {buttons: [rc], panel};
}
// ------------------------------------------------------------ stage indicator
// Runs whose approval this page is sending now (POST .../git/authorize not yet answered).
const apvSending = new Set();
// A refusal of an approval that arrived after its tab was drawn again, by run id: shown once.
const apvRefused = new Map();
// What the page says once the server recorded an approval of each operation.
const APV_ACK = {prepare_commit: 'Approval recorded. Validating candidate.', push_branch: 'Approval recorded. Validating candidate.',
  draft_pr: 'Approval recorded. Validating candidate.', ready_pr: 'Approval recorded. Validating candidate.',
  push_revision: 'Approval recorded. Validating candidate.', direct_commit: 'Approval recorded. Validating candidate.',
  mark_ready: 'Approval recorded. Marking the pull request ready for review.', merge_pr: 'Approval recorded. Merging the pull request.'};
// A pressed decision's acknowledgement: text, with state "sending" while the server has not
//   answered, else "recorded". Returns the line (data-part decision-ack, role status).
function apvAck(text, state){
  const d = el('div', 'apv-ack', text); d.dataset.part = 'decision-ack'; d.dataset.state = state || 'recorded';
  d.setAttribute('role', 'status'); return d;
}
// The last stage answer per run (GET /api/run/<id>/action-progress), drawn at once on a redraw.
const apvProgress = new Map();
// The stage and state last said to a screen reader, per run: a redraw of the same says nothing.
const apvSaid = new Map();
// Says text at once to a screen reader (an assertive live region, made once): a failure or a stop.
function apvAlert(text){
  let a = document.getElementById('announce-alert');
  if (!a) { a = el('div', 'sr-only'); a.id = 'announce-alert'; a.setAttribute('role', 'alert'); a.setAttribute('aria-live', 'assertive'); document.body.append(a); }
  a.textContent = ''; setTimeout(() => { a.textContent = text; }, 60);
}
// Each stage state in words, for a screen reader (the mark says it in shape too).
const APV_STAGE_SAID = {done: 'done', active: 'in progress', pending: 'not started', failed: 'failed', paused: 'stopped'};
// The mark of the whole operation, by its state.
const APV_PROG_MARK = {working: 'active', done: 'done', failed: 'failed', stopped: 'paused', waiting: 'paused'};
// The stage indicator of the run's last approved Git operation (kind "publication") or of its
//   last revision (kind "revision"), from the server's reading of their records and of the
//   process doing the work (harness.ui.action_progress): one line of what happens now (with how
//   long the current step has run, and "No new record for …" while a living process is quiet),
//   the stages in order, each with its mark, the model requests a revision used, and Details in
//   Activity. Hidden while the server has none of that kind. Drawn at once from lv.action_progress
//   (or the last answer), then read again every 2 s while working and every 5 s while waiting or
//   stopped, as long as it is shown: after a tab switch, another conversation, a reload or a
//   restart it is drawn from the server again, never from a timer of this page.
//   A change of stage or state is said to a screen reader: politely, or at once for a failure.
// Inputs: opts.trackOnly leaves out the line of words (a section that says them already);
//   opts.states draws it only in those states; opts.fallback is the line shown before the server
//   has a stage list (an authorization just recorded).
// Returns: the element (data-part action-progress, data-kind, data-state, data-current).
function apvStages(lv, kind, opts = {}){
  const box = el('div', 'apv-prog'); box.dataset.part = 'action-progress'; box.dataset.kind = kind; box.hidden = true;
  let shown = '', timer = null;
  // Draws progress p (or hides the element).
  const draw = p => {
    const fits = !!p && p.kind === kind && (!opts.states || opts.states.includes(p.state));
    if (!fits) {
      if (!opts.fallback || (p && p.kind === kind)) { box.hidden = true; shown = ''; return; }
      p = {kind, state: 'working', words: opts.fallback, stages: [], current: ''};
    }
    const k = JSON.stringify([p.stages, p.state, p.words, p.current, p.quiet, p.requests, p.stage_started_at, p.last_record_at]);
    if (k === shown) return; shown = k;
    box.hidden = false; box.textContent = ''; box.dataset.state = p.state || ''; box.dataset.current = p.current || '';
    if (!opts.trackOnly) {
      const head = el('div', 'apv-prog-head');
      const mk = el('span', 'apv-mk'); mk.dataset.state = APV_PROG_MARK[p.state] || 'pending'; mk.setAttribute('aria-hidden', 'true');
      const words = el('span', 'pw', p.words || ''); words.dataset.part = 'progress-words';
      head.append(mk, words);
      // How long the step under way has run: arithmetic on its recorded start, nothing invented.
      if (p.state === 'working' && p.stage_started_at) { const t = el('span', 'pt'); t.dataset.part = 'progress-elapsed';
        t.append(ticker(p.stage_started_at, 'This step: ')); head.append(t); }
      box.append(head);
    }
    if ((p.stages || []).length) {
      const ol = el('ol', 'apv-track'); ol.dataset.part = 'progress-stages';
      ol.setAttribute('aria-label', kind === 'revision' ? 'Revision progress' : 'Publishing progress');
      for (const s of p.stages) {
        const li = el('li'); li.dataset.stage = s.id; li.dataset.state = s.state;
        const m = el('span', 'apv-mk'); m.dataset.state = s.state; m.setAttribute('aria-hidden', 'true');
        li.append(m, el('span', null, s.label), el('span', 'sr-only', ' (' + (APV_STAGE_SAID[s.state] || s.state) + ')'));
        if (s.id === p.current) li.setAttribute('aria-current', 'step');
        if (s.at) li.title = s.label + ': ' + whenText(s.at);
        ol.append(li);
      }
      box.append(ol);
    }
    const more = el('div', 'apv-prog-more');
    // Alive but quiet: still working, and how long since its last record.
    if (p.state === 'working' && p.quiet && p.last_record_at) { const q = el('span'); q.dataset.part = 'progress-quiet';
      q.append(ticker(p.last_record_at, 'No new record for '), '. The process is running.'); more.append(q); }
    if (p.requests && p.requests.used != null) { const rq = el('span', null, 'Model requests: ' + p.requests.used
      + (p.requests.limit ? ' of ' + p.requests.limit : '')); rq.dataset.part = 'progress-requests'; more.append(rq); }
    const child = kind === 'revision' ? (p.ref || {}).child_run_id : '';
    if (child) { const a = runLink(child, 'activity'); a.textContent = 'Details in Activity ›'; a.dataset.part = 'progress-activity'; more.append(a); }
    else if ((p.stages || []).length) { const go = el('button', 'link small', 'Details in Activity ›'); go.type = 'button'; go.dataset.part = 'progress-activity';
      go.onclick = () => selectTab('activity'); more.append(go); }
    if (more.children.length) box.append(more);
    // Said when the stage or the state changes, not again on a redraw of the same.
    if (!p.stages || !p.stages.length) return;
    const said = JSON.stringify([(p.ref || {}).auth_id || (p.ref || {}).request_id || '', p.current, p.state]), before = apvSaid.get(lv.run_id);
    if (before === said) return;
    apvSaid.set(lv.run_id, said);
    if (before !== undefined) { if (['failed', 'stopped'].includes(p.state)) apvAlert(p.words || ''); else announce(p.words || ''); }
  };
  // Reads the stages again, and again while the work goes on and this is shown.
  const read = () => { clearTimeout(timer);
    api('/api/run/' + lv.run_id + '/action-progress').then(res => {
      if (!box.isConnected) return;
      const p = (res && res.progress) || null; apvProgress.set(lv.run_id, p); draw(p);
      const again = p && p.state === 'working' ? 2000 : p && ['waiting', 'stopped'].includes(p.state) ? 5000 : 0;
      if (again) timer = setTimeout(read, again);
    }).catch(() => { if (box.isConnected) timer = setTimeout(read, 5000); }); };
  // Starts reading once the element is on the page (its caller adds it).
  const start = n => { if (box.isConnected) read(); else if (n < 50) setTimeout(() => start(n + 1), 100); };
  draw(lv.action_progress !== undefined ? lv.action_progress : apvProgress.get(lv.run_id));
  setTimeout(() => start(0), 0);
  return box;
}
// Rejected (approval a): one quiet final line, the reason given, and what stays on GitHub.
// Returns: the section (data-part rejected).
function apvRejected(lv, a){
  const sec = el('section', 'apv'); sec.dataset.part = 'rejected';
  sec.append(el('h2', null, 'Rejected'));
  const rj = a.rejected || {};
  const line = el('div', 'status-line', 'Rejected and stopped. Nothing was published from this candidate'
    + (a.remote_effect ? ' after you rejected it.' : '.') + ' The candidate and its evidence stay in the record.');
  line.dataset.part = 'rejected-line'; sec.append(line);
  if (rj.reason) { const q = el('blockquote', 'apv-quote', rj.reason); q.dataset.part = 'rejected-reason'; sec.append(q); }
  const kept = apvKept(a); if (kept) { const k = el('div', 'dim', 'On GitHub: ' + kept); k.dataset.part = 'rejected-kept'; sec.append(k); }
  return sec;
}
// GET /api/run/<id>/revision answers by run id, so a redraw draws the last one at once.
const revViews = new Map();
// Why a revision did not start when changes were requested on this page ({error, recovery, kind}),
// by run id: shown while the revision itself has nothing to say.
const revStartRefused = new Map();
// Changes requested (approval a; the run header says that): "Haskap is revising the candidate.", the
//   feedback quoted, the revision's stages from its records (apvStages: Feedback received,
//   Reviewing existing work, Planning changes, Revising candidate, Running checks, Independent
//   review, Ready for your review; only those that happened or come next) and what it needs now: more model requests (the request limit line and Approve the larger budget),
//   the revised run when it is ready, or why it failed with Try again. What stays on GitHub is
//   said after a remote effect. No Git publishing words: nothing is published while a revision
//   runs.
// Returns: the section (data-part revision-state, data-phase).
// Side effects: GET /api/run/<id>/revision now and every few seconds while the revision is under
//   way and the section is shown; Try again posts POST /api/run/<id>/revision {action: "retry",
//   request_id}; approving more requests posts {action: "approve_budget", request_limit,
//   approve_larger_budget: true, request_id}.
function apvRevision(lv, st, a){
  const sec = el('section', 'apv'); sec.dataset.part = 'revision-state';
  const body = el('div'); body.style.display = 'contents';
  sec.append(el('h2', null, 'Revision'), body);
  let shown = '';
  // Draws the state from the approval and the revision view v (either may lack a field).
  const draw = v => {
    const rv = a.revision || {}, vv = v && v.revision != null ? v : {};
    const ph = vv.phase || rv.phase || 'requested', n = vv.revision || rv.number || '';
    const child = vv.child_run_id || rv.run_id || '', feedback = vv.feedback || rv.feedback || '';
    const key = JSON.stringify([ph, n, child, feedback, vv.words || rv.words || '', vv.error || '', vv.budget || null, vv.can_retry]);
    if (key === shown) return; shown = key;
    sec.dataset.phase = ph; body.textContent = '';
    const nostart = vv.revision == null ? revStartRefused.get(lv.run_id) : null;
    const head = nostart ? 'The revision did not start.' : ph === 'ready' ? 'The revised candidate is ready for your review.'
      : ph === 'failed' ? 'The revision did not finish.'
      : ph === 'stopped' ? 'The revision stopped.'
      : ph === 'no_change' ? 'The revision found nothing to change.'
      : ph === 'needs_budget' ? 'The revision needs more model requests before it can start.'
      : ph === 'clarifying' ? 'Waiting for clarification.'
      : ph === 'withdrawn' ? 'Closed without changes.'
      : 'Haskap is revising the candidate.';
    const said = el('div', 'status-line', head); said.dataset.part = 'revision-said'; said.setAttribute('role', 'status'); body.append(said);
    if (feedback) { const q = el('blockquote', 'apv-quote', feedback); q.dataset.part = 'revision-feedback';
      q.setAttribute('aria-label', 'Your requested changes'); body.append(q); }
    // Its stages, from its records (they say what it is doing now too).
    const stages = nostart ? null : apvStages(lv, 'revision');
    if (stages) body.append(stages);
    // The server's words for the step, without what the line above already says; only while no
    // stage list says it.
    const words = String(vv.words || rv.words || '').replace(/^Changes requested\.\s*/, '')
      .replace(/^Haskap is revising the candidate(?: \(revision \d+\))?[:.]?\s*/i, '');
    if (words && !['failed', 'stopped', 'withdrawn', 'no_change'].includes(ph) && (!stages || stages.hidden)) { const w = el('div', 'dim', sentence(words.replace(/^./, x => x.toUpperCase()))); w.dataset.part = 'revision-words'; body.append(w); }
    // Said only while the revision can still produce a candidate: one that ended did not start
    // from this candidate in the end (the panel's own words say why).
    // Waiting for the person's answer in a clarification conversation, or closed without changes
    // after one (page/clarify.js has that conversation's side).
    if (ph === 'clarifying' && vv.clarification) body.append(clarifyLine(vv));
    if (ph === 'withdrawn' && vv.recovery) { const w = el('div', 'dim', vv.recovery); w.dataset.part = 'revision-withdrawn'; body.append(w); }
    if (revShown(n) && !['failed', 'stopped', 'closed', 'withdrawn', 'no_change'].includes(ph) && !nostart) body.append(el('div', 'dim', 'Revision ' + revShown(n) + '. This candidate is kept as it is; the revision starts from it and has its own checks, reviews and approval.'));
    // Revised in its own run: a link to it (its Approve tab once it is ready).
    if (child) { const l = el('div', 'chg-line'); l.dataset.part = 'revision-run';
      l.append(ph === 'ready' ? 'Review and approve the revised candidate in ' : ['failed', 'stopped', 'no_change'].includes(ph) ? 'The revision ran as ' : 'The revision runs as ', runLink(child, ph === 'ready' ? 'approve' : ''), '.');
      body.append(l); }
    if (ph === 'needs_budget' && vv.budget) body.append(budgetAsk(vv));
    if (nostart) { const e = errorBox({error: 'Your request is recorded, but the revision did not start: ' + String(nostart.error).replace(/\.$/, '') + '.',
      recovery: nostart.recovery || ''}); e.dataset.part = 'revision-not-started'; e.dataset.kind = nostart.kind || ''; body.append(e); }
    if (ph === 'failed' || ph === 'stopped') {
      // Each said once: the stage list carries why it ended (its words), the line under it what to
      // do; that the candidate is offered again is said by the line below (revision-reopened).
      let rec = String(vv.recovery || '');
      if (a.can && a.can.approve) rec = rec.replace(/\s*The candidate you reviewed is kept as it was[^.]*\./, '').trim();
      if (stages && !stages.hidden) { if (rec) { const r2 = el('div', 'chg-line', rec); r2.dataset.part = 'revision-recovery'; body.append(r2); } }
      else if (vv.error || ph === 'failed') { const e = errorBox({error: sentence(vv.error || words || 'The revision did not finish.'), recovery: rec}); e.dataset.part = 'revision-error'; body.append(e); }
      if (vv.can_retry) body.append(retry(vv));
    }
    // The revision ended without a revised candidate and the candidate is offered again (below).
    if (a.can && a.can.approve) { const o = el('div', 'chg-line', a.can.request_changes ? 'You can approve this candidate as it is, or request changes again.'
        : 'You can also approve this candidate as it is.');
      o.dataset.part = 'revision-reopened'; body.append(o); }
    const kept = apvKept(a);
    if (kept) { const k = el('div', 'dim', 'On GitHub: ' + kept + ' Nothing there changes until you approve the revised candidate.'); k.dataset.part = 'revision-kept'; body.append(k); }
  };
  // Posts body to the revision route; then reads the revision again. out shows a refusal.
  // At once "Sending…" (a second press sends nothing); "Request received. …" once the server
  // took it; a refusal gives the button back with the server's reason.
  const act = async (b, btn, out) => { if (btn.dataset.busy) return; const label = btn.textContent;
    btn.dataset.busy = '1'; btn.disabled = true; btn.textContent = 'Sending…'; out.textContent = ''; out.append(apvAck('Sending…', 'sending'));
    const res = await post('/api/run/' + lv.run_id + '/revision', b).catch(e => ({started: false, error: 'Not sent: ' + (e.message || e), recovery: 'Try again.'}));
    delete btn.dataset.busy; btn.disabled = false; btn.textContent = label; out.textContent = '';
    if (res.started === false || res.error) { const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); return; }
    out.append(apvAck('Request received. Preparing the revision.')); shown = ''; read(); };
  // The clarification a change request waits for: a link to its conversation, and Return to the
  // review without changes (POST /api/run/<id>/revision {action: "withdraw", request_id}).
  const clarifyLine = vv => { const w = el('div'); w.dataset.part = 'revision-clarifying';
    const l = el('div', 'chg-line'); const go = el('a', null, 'Answer the question');
    go.href = '#session/' + vv.clarification.session_id; go.dataset.part = 'revision-clarification';
    go.onclick = e => { e.preventDefault(); open('session', vv.clarification.session_id); };
    l.append('Haskap asked what to change in a separate conversation. ', go, ' there; nothing is planned or built until you do.');
    const b = el('button', 'ghost', 'Return to the review without changes'); b.type = 'button'; b.id = 'revision-withdraw';
    const out = el('div'); out.setAttribute('role', 'status');
    b.onclick = async () => { if (b.disabled) return; b.disabled = true; b.textContent = 'Sending…'; out.textContent = '';
      const res = await post('/api/run/' + lv.run_id + '/revision', {action: 'withdraw', request_id: vv.request_id || ''})
        .catch(e => ({error: 'Not sent: ' + (e.message || e), recovery: 'Press the button again.'}));
      if (res.phase !== 'withdrawn') { b.disabled = false; b.textContent = 'Return to the review without changes'; out.append(errorBox(res)); return; }
      announce('Closed without changes. The candidate is offered again.'); apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); };
    const row = el('div', 'row'); row.append(b); w.append(l, row, out); return w; };
  // Try again: the failed or interrupted step of this revision, once more.
  const retry = vv => { const w = el('div'); const b = el('button', 'primary', 'Try again'); b.id = 'revision-retry'; b.type = 'button';
    const out = el('div'); out.setAttribute('role', 'status');
    b.onclick = () => act({action: 'retry', request_id: vv.request_id || (a.revision || {}).request_id || ''}, b, out);
    const row = el('div', 'row'); row.append(b); w.append(row, out); return w; };
  // More model requests for the revision: the request limit line (requestLimitLine) set to what
  // the revision needs, and its own Approve button.
  const budgetAsk = vv => { const bg = vv.budget, w = el('div', 'notice'); w.dataset.part = 'revision-budget';
    w.append(el('b', null, 'The revision needs about ' + plural(Number(bg.needed || 0), 'model request') + '; '
      + (bg.left != null ? bg.left + ' are left of what this task may use.' : 'more than this task has left.')));
    // The revision plan's estimate as the line's own figure; above what the task may use without
    // asking, "Approve the larger budget" is ticked first, as for any run.
    const info = {kind: 'plan', limit: Number(bg.needed || 0), expected: Number(bg.needed || 0),
      approve_above: bg.approve_above != null ? Number(bg.approve_above) : Number(bg.left || 0),
      ceiling: bg.ceiling != null ? Number(bg.ceiling) : null, basis: 'what the revision plan needs'};
    const line = requestLimitLine('revision-limit', () => info);
    const b = el('button', 'primary', 'Start the revision'); b.id = 'revision-approve-budget'; b.type = 'button';
    const out = el('div'); out.setAttribute('role', 'status');
    const why = el('div', 'fieldmsg'); why.dataset.ok = 'false';
    const sync = () => { const w2 = line.blocked(); b.disabled = !!w2; why.textContent = w2; };
    line.onchange = sync; sync();
    b.onclick = () => { const n2 = Number((document.getElementById('revision-limit-n') || {}).value || info.limit);
      act({action: 'approve_budget', request_limit: n2, approve_larger_budget: true, request_id: vv.request_id || ''}, b, out); };
    const row = el('div', 'row'); row.append(b); w.append(line, why, row, out, el('div', 'dim', 'This allows the requests for this revision only. It never approves a publication.'));
    return w; };
  // Reads the revision now, then again while it is under way and shown.
  const read = () => api('/api/run/' + lv.run_id + '/revision').then(v => { if (!v || v.error) return; revViews.set(lv.run_id, v); draw(v);
    if (REVISION_BUSY.includes(v.phase) || ['needs_budget', 'clarifying'].includes(v.phase)) setTimeout(() => { if (sec.isConnected) read(); }, 3000);
    // Ready or ended while shown: the run's header and tabs say so too.
    if (['ready', 'failed', 'stopped', 'withdrawn', 'closed'].includes(v.phase) && ((a.revision || {}).phase || '') !== v.phase) { lastLiveKey = ''; }
  }).catch(() => {});
  // The live view's reading is the newest at a redraw; the last /revision answer otherwise.
  draw(lv.revision && lv.revision.revision != null ? lv.revision : revViews.get(lv.run_id) || null);
  read();
  return sec;
}

// The words of each precise publication state (GET /api/run/<id>/git/status git_state).
const APV_GIT_STATE = {commit_prepared_locally: 'Commit prepared locally', published_to_branch: 'Pushed to a branch', draft_pr_opened: 'Draft pull request opened',
  pr_ready_for_review: 'Pull request ready for review', checks_pending: 'Checks pending', changes_requested: 'Changes requested', ready_to_merge: 'Ready to merge',
  merged: 'Merged', closed_without_merge: 'Closed without merging', none: 'Nothing on GitHub'};
// The heading of what exists, in the words every view uses for its Git state (as
//   harness.github.record.state_words says them): "Commit prepared locally", "Pushed to branch
//   X", "Draft pull request #n opened", "Pull request #n ready for review", "Pull request #n
//   merged" (only when GitHub reported the merge). Inputs: gs the git_state, n the pull request
//   number, branch the branch pushed.
function apvPubHead(gs, n, branch){
  const pr = n ? 'pull request #' + n : 'the pull request';
  const w = ({commit_prepared_locally: 'commit prepared locally', published_to_branch: 'pushed to branch ' + (branch || 'on GitHub'),
    draft_pr_opened: 'draft ' + pr + ' opened', pr_ready_for_review: pr + ' ready for review', checks_pending: pr + ' open, checks pending',
    changes_requested: pr + ' open, changes requested', ready_to_merge: pr + ' ready to merge', merged: pr + ' merged',
    closed_without_merge: pr + ' closed without merge'})[gs] || (n ? pr + ' opened' : 'commit prepared locally');
  return w[0].toUpperCase() + w.slice(1);
}
// What was published, as GitHub reports it now (GET /api/run/<id>/git/status): state, pull request
//   (its link on GitHub), branches, published commit, checks, reviews, and Technical details folded
//   (the commits, author and the approval's id and text); then, while a pull request is open (not
//   for a step that is not yet a pull request: brief), Mark ready for review for a draft, and Merge.
// Returns: the element; it fills when the status answers.
function apvPublished(lv, st, brief, ident){
  const pub = st.pub || {};
  const w = el('div');
  const sec = el('section', 'apv'); sec.dataset.part = 'published';
  const h = el('h2', null, pub.words || apvPubHead(pub.git_state || (pub.state === 'pushed' ? 'published_to_branch' : ''), pub.pr_number, pub.branch));
  h.dataset.part = 'published-head';
  // The stages the last approved operation went through, once it completed (apvStages).
  sec.append(h, apvStages(lv, 'publication', {trackOnly: true, states: ['done']}));
  const facts = el('div'); facts.dataset.part = 'published-facts'; sec.append(facts);
  if (pub.approved_by) apvRow(facts, 'Approved', 'by @' + pub.approved_by + (pub.accepted_stale_base ? ', knowing the base had moved' : '')
    + ((pub.accepted_incomplete || []).length ? ', accepting ' + pub.accepted_incomplete.join(', ') + ' as not independently verified' : ''), 'pub-approved');
  const live = el('div', 'dim', 'Reading the state on GitHub…'); live.dataset.part = 'pub-live'; sec.append(live);
  // The approval behind it, folded: its id with the terminal command, and the exact values.
  const tech = apvTechnical('apv-pub-tech-' + lv.run_id, 'published-sentence'), id = apvAuthId(lv, pub);
  if (id) tech.node.append(id);
  sec.append(tech.node);
  w.append(sec);
  const merge = el('div'); w.append(merge);
  api('/api/run/' + lv.run_id + '/git/status').then(s => {
    live.remove();
    if (s.error) { sec.append(errorBox({error: 'Could not read the state on GitHub: ' + s.error, recovery: s.recovery || 'Reload to try again.'})); return; }
    if (s.read_error) sec.append(errorBox({error: 'GitHub could not be read now: ' + (s.read_error.error || ''), recovery: 'What is shown is the last recorded state. ' + (s.read_error.recovery || '')}));
    const pr = s.pr;
    // As GitHub reports it now (s.git_state; "merged" only when GitHub says so).
    h.textContent = apvPubHead(s.git_state || (pr ? (pr.merged ? 'merged' : pr.draft ? 'draft_pr_opened' : 'pr_ready_for_review')
      : s.branch ? 'published_to_branch' : ''), pr ? pr.number : 0, s.branch ? s.branch.name : '');
    apvPubFacts(facts, s);
    const fc = s.final_commit || {}, au = [...(s.authorizations || [])].reverse().find(x => x.auth_id === pub.auth_id)
      || [...(s.authorizations || [])].reverse().find(x => !['mark_ready', 'merge_pr'].includes(x.operation)) || {};
    tech.fill({candidate_commit: fc.candidate_commit || '', reviewed_tree: fc.tree || '', final_commit: fc.sha || au.final_commit || '',
      final_parent: fc.parent || '', author: fc.author || '', committer: fc.committer || '', email_source: fc.email_source || '',
      repository: au.repo || (s.branch || {}).repo || '', head_branch: au.head_branch || '', base_branch: au.base || '',
      auth_id: au.auth_id || '', sentence: au.sentence || ''}, 'server');
    if (!brief && pr && pr.state === 'open' && !pr.merged) { if (pr.draft) merge.append(apvMarkReady(lv, s)); merge.append(apvMerge(lv, s)); }
    // After publication: the feedback GitHub holds on the open pull request, and Request
    // changes, when the approval offers it.
    const a = apvApproval(lv, st, s);
    const open = !!(pr && pr.state === 'open' && !pr.merged);
    if (!brief && ident && a && a.can && a.can.request_changes && open && s.feedback) merge.append(apvGitHubFeedback(lv, s, a, ident));
    if (!brief && ident && a && a.can && a.can.request_changes && !(pr && pr.merged)) merge.append(apvAfterPublication(lv, a, ident));
  }).catch(() => { live.textContent = 'Could not read the state on GitHub.'; });
  return w;
}
// Request changes once something is on GitHub (apvOtherDecisions): what stays there is said, and
//   a revision updates the pushed branch only after a fresh approval of it.
// Returns: the section (data-part after-publication).
function apvAfterPublication(lv, a, ident){
  const sec = el('section', 'apv'); sec.dataset.part = 'after-publication';
  const say = el('div', 'dim', 'To change what was published, request changes: Haskap revises this candidate, '
    + 'and the revised commit goes to the same branch only after you approve it. Nothing on GitHub is deleted, closed or force-pushed. ');
  say.append(helpLink('revise-after-publication')); sec.append(el('h2', null, 'Changes'), say);
  const other = apvOtherDecisions(lv, ident, a, {after: true});
  const row = el('div', 'row'); row.append(...other.buttons); sec.append(row, other.panel);
  return sec;
}
// The feedback GitHub holds on the open pull request (status answer s.feedback, read by the
//   server: failed checks and statuses, unresolved review threads, conflicts), each offered item
//   with a tick, the person's own words, and one button: POST /api/run/<id>/git/feedback {items
//   (the ticked ids), note, candidate_id, candidate_commit, candidate_tree, request_id, seen_seq}.
//   The page sends ids only: the server reads GitHub again and writes the change request's words
//   itself, then the revision runs as after Request changes. Conflicts are shown, never offered:
//   a revision keeps the base commit. One request id per submission; a resend after no answer
//   reuses it. A refusal shows the server's words; "feedback_changed" (GitHub no longer shows a
//   ticked item) offers to read GitHub again.
// Returns: the section (data-part github-feedback).
// Side effects: on success, keeps the answer's approval (approvalNow) and redraws the run.
function apvGitHubFeedback(lv, s, a, ident){
  const fb = s.feedback || {}, held = apvHeldOf(lv).github, pr = s.pr || {};
  const sec = el('section', 'apv'); sec.dataset.part = 'github-feedback';
  sec.append(el('h2', null, 'Feedback on GitHub'));
  const items = fb.items || [], offered = items.filter(i => i.selectable !== false);
  if (fb.error) { const n = el('div', 'warn-note', 'The review comments could not be read: ' + (fb.error.error || '')
    + (fb.error.recovery ? ' (' + fb.error.recovery + ')' : '') + ' The checks are shown.'); n.dataset.part = 'gh-feedback-error'; sec.append(n); }
  if (!items.length) { const d = el('div', 'dim', 'GitHub reports no failed check, no unresolved review comment and no conflict on pull request #' + pr.number + ' now.');
    d.dataset.part = 'gh-feedback-none'; sec.append(d); return sec; }
  const say = el('div', 'dim', 'What GitHub reports on pull request #' + pr.number + '. Tick what the revision should address: Haskap reads GitHub again, '
    + 'quotes each ticked item as your change request, and revises this candidate from where it is. Nothing is sent to GitHub now; '
    + 'the revised candidate needs your approval. ');
  say.append(helpLink('github-feedback')); sec.append(say);
  if (!(held.picked instanceof Set)) held.picked = new Set(offered.map(i => i.id));
  // What one item is called, and the detail under it.
  const headOf = it => it.kind === 'check' ? 'Failed check "' + it.name + '"' + (it.conclusion && it.conclusion !== 'failure' ? ' (' + it.conclusion + ')' : '')
    : it.kind === 'status' ? 'Failed status "' + it.name + '"'
    : it.kind === 'thread' ? 'Review comment on ' + (it.path || 'the pull request') + (it.line != null ? ', line ' + it.line : '') + ' by @' + (it.author || 'unknown')
      + (it.outdated ? ' (on an earlier version of the file)' : '')
    : it.kind === 'conflicts' ? 'Conflicts with ' + (it.base || 'the base branch') : it.id;
  const detailOf = it => it.kind === 'check' ? [it.title, it.summary].filter(Boolean).join(' · ')
    : it.kind === 'status' ? it.summary || ''
    : it.kind === 'thread' ? (it.summary || '') + (it.comments && it.comments.length > 1 ? ' (' + (it.comments.length - 1) + (it.comments.length === 2 ? ' reply)' : ' replies)') : '')
    : it.kind === 'conflicts' ? 'A revision keeps the base commit, so it cannot resolve conflicts. Bring the change onto the current ' + (it.base || 'base') + ' in a new run.' : '';
  const list = el('ul', 'apv-fb'); list.dataset.part = 'gh-feedback-items';
  const boxes = [];
  for (const it of items) {
    const li = el('li'); li.dataset.kind = it.kind; li.dataset.id = it.id;
    const lab = el('label', 'opt');
    if (it.selectable !== false) { const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = held.picked.has(it.id);
      cb.onchange = () => { if (cb.checked) held.picked.add(it.id); else held.picked.delete(it.id); sync(); }; boxes.push(cb); lab.append(cb); }
    lab.append(el('b', null, headOf(it))); li.append(lab);
    const d = detailOf(it); if (d) li.append(el('div', 'dim', d));
    if (it.url) { const l = el('a', null, 'On GitHub'); l.href = it.url; l.target = '_blank'; l.rel = 'noopener'; li.append(l); }
    list.append(li);
  }
  sec.append(list);
  if (!offered.length) return sec;
  const noteLab = el('label', null, 'Your own words (optional)'); noteLab.htmlFor = 'gh-note';
  const ta = el('textarea'); ta.id = 'gh-note'; ta.rows = 3; ta.maxLength = 2000; ta.value = held.note;
  ta.addEventListener('input', () => { held.note = ta.value; });
  sec.append(noteLab, ta);
  const go = el('button', 'primary', 'Request changes from this feedback'); go.id = 'gh-feedback-submit'; go.type = 'button';
  const out = el('div'); out.dataset.part = 'gh-feedback-result'; out.setAttribute('role', 'status');
  const row = el('div', 'row'); row.append(go); sec.append(row, out);
  const sync = () => { if (!go.dataset.busy) go.disabled = !held.picked.size; };
  // The id for this submission: the last one again when it was not answered, else new.
  const idFor = key => { const h = held.sent; if (h && h.key === key) return h.id; held.sent = {key, id: apvRequestId('gh')}; return held.sent.id; };
  const again = () => { apvGitCache.delete(lv.run_id); lastLiveKey = ''; renderRun(lv.run_id); };
  go.onclick = async () => {
    if (go.dataset.busy || !held.picked.size) return;
    const itemsSent = offered.map(i => i.id).filter(id => held.picked.has(id)), note = ta.value.trim();
    const key = JSON.stringify([ident.candidate_id, itemsSent, note]);
    go.dataset.busy = '1'; go.disabled = true; ta.readOnly = true; for (const b of boxes) b.disabled = true;
    go.textContent = 'Sending…'; out.textContent = ''; out.append(apvAck('Sending your request…', 'sending'));
    const res = await post('/api/run/' + lv.run_id + '/git/feedback', {candidate_id: ident.candidate_id, candidate_commit: ident.commit, candidate_tree: ident.tree,
      ...(a && a.seq != null ? {seen_seq: a.seq} : {}), items: itemsSent, note, request_id: idFor(key)})
      .catch(e => ({ok: false, net: true, error: 'Your request was not sent: ' + (e.message || e), recovery: 'Press the button again: the same request is sent, never a second one.'}));
    out.textContent = '';
    if (res.ok) { go.textContent = 'Request received'; out.append(apvAck('Request received. Preparing the revision.'));
      held.picked = null; held.note = ''; held.sent = null;
      if (res.approval) approvalNow.set(lv.run_id, res.approval);
      if (typeof loadSidebar === 'function') loadSidebar().catch(() => {});
      const rs = res.revision_start;
      if (rs && rs.started === false && !rs.repeated && !rs.duplicate && rs.error) revStartRefused.set(lv.run_id, rs); else revStartRefused.delete(lv.run_id);
      again(); return; }
    delete go.dataset.busy; go.textContent = 'Request changes from this feedback'; ta.readOnly = false; for (const b of boxes) b.disabled = false;
    // Refused: nothing was recorded, so the next press is a new request.
    if (!res.net) held.sent = null;
    sync(); const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e);
    if (['feedback_changed', 'candidate_changed', 'stale_view'].includes(res.kind)) { const b = el('button', 'small', 'Read GitHub again'); b.type = 'button';
      b.dataset.part = 'gh-feedback-reload'; b.onclick = () => { held.picked = null; again(); }; out.append(b); }
  };
  sync();
  return sec;
}
// Fills the published facts from the status answer s.
function apvPubFacts(facts, s){
  const pr = s.pr, fc = s.final_commit, br = s.branch;
  // The state in the words the header, Activity and the Graph use (s.words: harness.github.record.state_words).
  if (s.git_state) { const v = apvRow(facts, 'State', el('span', 'apv-state', s.words || APV_GIT_STATE[s.git_state] || s.git_state), 'pub-state'); v.dataset.state = s.git_state; }
  if (pr) { const v = apvRow(facts, 'Pull request', null, 'pub-pr');
    if (pr.url) { const a = el('a', null, '#' + pr.number + ' on GitHub'); a.href = pr.url; a.target = '_blank'; a.rel = 'noopener'; v.append(a); } else v.append('#' + pr.number);
    v.append(' · ' + (pr.merged ? 'merged' : pr.state === 'closed' ? 'closed' : pr.draft ? 'draft' : 'ready for review')); v.dataset.number = String(pr.number); }
  if (pr || br) apvRow(facts, 'Branches', apvCode(pr ? '`' + pr.head + '` into `' + pr.base + '` in ' + (br && br.repo || '') : '`' + br.name + '` in ' + br.repo), 'pub-branches');
  const sha = (pr && pr.head_sha) || (br && br.sha) || (fc && fc.sha);
  // A commit only prepared locally is not published: its row says so.
  if (fc || sha) { const v = apvRow(facts, s.git_state === 'commit_prepared_locally' ? 'Prepared commit' : 'Commit on GitHub', shortHash((fc && fc.sha) || sha), 'pub-commit');
    if (fc && fc.candidate_commit && fc.candidate_commit !== fc.sha) v.append(el('span', 'dim', ' candidate '
      + fc.candidate_commit.slice(0, 12) + ' with the approved message' + (fc.tree_equal ? ' (same files)' : ''))); }
  // The author as the commit itself names it; "confirmed by GitHub" only once GitHub linked the
  // pushed commit to the account (harness.github.stages: author_confirmed).
  if (fc && fc.author) { const src = {noreply: 'GitHub noreply address', public: 'your public GitHub email'}[fc.email_source];
    const v = apvRow(facts, 'Author', fc.author + (src ? ' (' + src + ')' : ''), 'pub-author');
    if (fc.committer && fc.committer !== fc.author) v.append(el('span', 'dim', ' · committer ' + fc.committer));
    if (fc.confirmed_as) { v.append(el('span', 'dim', ' · confirmed by GitHub as @' + fc.confirmed_as)); v.dataset.confirmed = fc.confirmed_as; } }
  if (s.checks && pr) { const c = s.checks;
    apvRow(facts, 'Checks', (({success: 'Passed', pending: 'Pending', failure: 'Failed', none: 'None reported', unknown: 'Unknown'})[c.state] || c.state)
      + ((c.missing_required || []).length ? ' · required, not reported: ' + c.missing_required.join(', ') : ''), 'pub-checks'); }
  if (s.reviews && pr) { const rv = s.reviews;
    apvRow(facts, 'Reviews', (({approved: 'Approved', changes_requested: 'Changes requested', review_required: 'Review required', none: 'None', unknown: 'Unknown'})[rv.state] || rv.state)
      + (rv.required ? ' · ' + rv.approved + ' of ' + rv.required + ' required approvals' : ''), 'pub-reviews'); }
}
// Marking an open draft pull request ready for review: its own authorisation, one sentence and one
//   button (POST /api/run/<id>/git/authorize, operation mark_ready, for the head shown). The
//   sentence is the server's preview, verbatim, and is echoed with its hash, as the publish
//   actions do (apvPreviewInto). Nothing is merged. Returns the section.
function apvMarkReady(lv, s){
  const pr = s.pr, sec = el('section', 'apv'); sec.dataset.part = 'mark-ready';
  sec.append(el('h2', null, 'Ready for review'));
  const say = el('p', 'apv-say'); say.dataset.part = 'mark-ready-sentence';
  const go = el('button', null, 'Mark ready for review'); go.id = 'mark-ready'; go.type = 'button'; go.disabled = true;
  const out = el('div'); const row = el('div', 'row'); row.append(go); sec.append(say, row, out);
  const body = {operation: 'mark_ready', confirm: true, repo: (s.branch || {}).repo || '', pr_number: pr.number, final_commit: pr.head_sha};
  let preview = null;
  apvPreviewInto(lv, body, say, out).then(p => { preview = p; go.disabled = !(p && p.ok); });
  // At once "Sending…" (a second press sends nothing); "Approval recorded. …" once the server
  // recorded it; a refusal gives the button back with the server's reason.
  go.onclick = async () => { if (!preview || go.dataset.busy) return;
    go.dataset.busy = '1'; go.disabled = true; go.textContent = 'Sending…'; out.textContent = ''; out.append(apvAck('Sending your approval…', 'sending'));
    const res = await post('/api/run/' + lv.run_id + '/git/authorize', {...body, sentence: preview.sentence, sentence_sha256: preview.sentence_sha256 || ''})
      .catch(e => ({started: false, error: String(e)}));
    delete go.dataset.busy; out.textContent = '';
    if (!res.started) { go.disabled = false; go.textContent = 'Mark ready for review'; const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); return; }
    go.textContent = 'Approval recorded'; out.append(apvAck(APV_ACK.mark_ready));
    lastLiveKey = ''; renderRun(lv.run_id); };
  return sec;
}
// Asks the server what authorising body would say (POST /api/run/<id>/git/preview) and shows its
//   sentence in say verbatim (data-source "server"), or its refusal in out (say empty, data-source
//   "refused"). The sentence and its hash are what /git/authorize must echo. An answer that
//   arrives after a newer question (still() false) draws nothing.
// Returns: a promise of the preview answer when it has a sentence, else null.
function apvPreviewInto(lv, body, say, out, still = () => true){
  say.textContent = 'Reading what this authorises…'; say.dataset.source = 'pending';
  return post('/api/run/' + lv.run_id + '/git/preview', body).then(p => {
    if (!still()) return null;
    say.textContent = '';
    if (p && p.ok && p.sentence) { say.append(apvCode(p.sentence)); say.dataset.source = 'server'; return p; }
    say.dataset.source = 'refused';
    for (const x of (p && p.problems) || [{error: 'Haskap did not say what this authorises', recovery: 'Reload the page.'}]) {
      const e = errorBox(x); e.dataset.kind = x.kind || ''; out.append(e); }
    return null;
  }).catch(() => { if (!still()) return null; say.textContent = ''; say.dataset.source = 'refused'; out.append(errorBox({error: 'Haskap did not answer', recovery: 'Check that the UI is running, then reload.'})); return null; });
}
// The merge decline recorded after the run's last merge authorisation (status s: declined and
//   authorizations, in record order), or null.
function apvMergeDeclined(s){
  const d = (s.declined || []).filter(x => x.operation === 'merge_pr').pop();
  const a = (s.authorizations || []).filter(x => x.operation === 'merge_pr').pop();
  return d && (!a || String(d.ts || '') > String(a.ts || '')) ? d : null;
}
// Section Merge, shown only while a pull request is open: the repository's allowed methods only,
//   each precondition met or not, deleting the branch only when ticked, one sentence and its own
//   confirmation. Merge stays disabled while any precondition is unmet. The sentence is the
//   server's preview for the chosen method, verbatim (apvPreviewInto); the button posts
//   /api/run/<id>/git/authorize with operation merge_pr, the head shown and that sentence and hash.
//   Decline merge posts /api/run/<id>/git/decline {operation: merge_pr}; a merge declined since the
//   last merge authorisation (status declined) shows only "Merge declined" and Reconsider, which
//   shows the controls again (on this page).
// Returns: the section.
function apvMerge(lv, s){
  const pr = s.pr, m = s.merge || {}, held = apvHeldOf(lv).merge, repo = (s.branch || {}).repo || '';
  const sec = el('section', 'apv'); sec.dataset.part = 'merge';
  sec.append(el('h2', null, 'Merge'));
  const declined = apvMergeDeclined(s);
  if (declined && held.reconsider !== declined.ts) {
    const d = el('div', 'status-line', 'Merge declined. Nothing was merged; the pull request stays open on GitHub. ');
    d.dataset.part = 'merge-declined';
    const re = el('button', 'link small', 'Reconsider'); re.id = 'merge-reconsider'; re.type = 'button';
    re.onclick = () => { held.reconsider = declined.ts; sec.replaceWith(apvMerge(lv, s)); };
    d.append(re); sec.append(d); return sec;
  }
  sec.append(el('div', 'dim', 'A separate decision. Haskap never merges on its own and never turns on auto-merge.'));
  if ((m.preconditions || []).some(p => p.ok !== true)) sec.append(el('div', 'dim', 'Merge becomes available when every item below is met.'));
  // What GitHub does not show (status merge.unknown): never acknowledged from here, so Merge stays
  // disabled; one line says why.
  const UNKNOWN_WORDS = {required_checks: 'the required checks', required_reviews: 'the required reviews', protection: 'the branch protection rules'};
  const unknown = [...new Set(m.unknown || [])];
  if (unknown.length) { const n = el('div', 'warn-note', 'GitHub does not show ' + unknown.map(u => UNKNOWN_WORDS[u] || u.replace(/_/g, ' ')).join(' or ')
    + '; Haskap does not merge without ' + (unknown.length === 1 ? 'it' : 'them') + '.'); n.dataset.part = 'merge-unknown'; sec.append(n); }
  const pre = el('ul', 'apv-pre'); pre.dataset.part = 'merge-preconditions';
  // Unmet first; a precondition that says what another already says is shown once.
  const seen = new Set(), pres = [...(m.preconditions || [])].sort((x, y) => (x.ok === true) - (y.ok === true))
    .filter(p => { const w = String(p.why || p.name).toLowerCase(); if ([...seen].some(x => x.includes(w) || w.includes(x))) return false; seen.add(w); return true; });
  for (const p of pres) { const li = el('li', null, p.why || p.name); li.dataset.ok = p.ok === true ? 'true' : p.ok === null ? 'pending' : 'false';
    li.dataset.name = p.name || ''; pre.append(li); }
  if (pre.children.length) sec.append(pre);
  const MW = {merge: 'Create a merge commit', squash: 'Squash and merge', rebase: 'Rebase and merge'};
  const methods = Object.keys(MW).filter(k => (m.methods || {})[k] === true);
  const unmet = (m.preconditions || []).filter(p => p.ok !== true);
  if (!methods.length) { const n = el('div', 'warn-note', 'This repository allows no merge method Haskap can use.'); n.dataset.part = 'merge-none'; sec.append(n); return sec; }
  const fs = el('fieldset'); fs.append(el('legend', null, 'Method (as this repository allows)'));
  if (!methods.includes(held.method)) held.method = methods[0];
  for (const id of methods) { const lab = el('label', 'opt'); const rb = document.createElement('input'); rb.type = 'radio'; rb.name = 'apv-merge-method';
    rb.value = id; rb.id = 'merge-method-' + id; rb.checked = held.method === id; rb.onchange = () => { held.method = id; draw(); };
    lab.append(rb, el('span', null, MW[id])); fs.append(lab); }
  sec.append(fs);
  const delLab = el('label', 'ack'); const del = document.createElement('input'); del.type = 'checkbox'; del.id = 'merge-delete-branch';
  del.checked = !!held.del; del.onchange = () => { held.del = del.checked; draw(); };
  delLab.append(del, el('span', null, 'Also delete the branch ' + pr.head + ' on GitHub after merging.')); sec.append(delLab);
  const say = el('p', 'apv-say'); say.dataset.part = 'merge-sentence';
  const probs = el('div'); probs.dataset.part = 'merge-problems'; sec.append(say, probs);
  const okLab = el('label', 'ack'); const ok = document.createElement('input'); ok.type = 'checkbox'; ok.id = 'ack-merge';
  const key = pr.number + '@' + pr.head_sha; ok.checked = held.ok === key; ok.onchange = () => { held.ok = ok.checked ? key : ''; draw(); };
  okLab.append(ok, el('span', null, 'I authorise this merge.')); sec.append(okLab);
  const go = el('button', 'primary'); go.id = 'merge'; go.type = 'button';
  const out = el('div'); out.dataset.part = 'merge-result';
  const no = el('button', 'ghost', 'Decline merge'); no.id = 'merge-decline'; no.type = 'button';
  no.onclick = () => { no.disabled = true; out.textContent = '';
    post('/api/run/' + lv.run_id + '/git/decline', {operation: 'merge_pr'}).then(res => {
      if (res.error) { no.disabled = false; out.append(errorBox(res)); return; }
      held.ok = ''; lastLiveKey = ''; renderRun(lv.run_id);
    }).catch(() => { no.disabled = false; }); };
  const row = el('div', 'row'); row.append(go, no); sec.append(row, out);
  const fc = s.final_commit || {};
  // The authorization body for the chosen method and deletion. The approved head is the pull
  // request's head shown (final_commit); the server refuses when it moved.
  const bodyOf = () => ({operation: 'merge_pr', confirm: true, repo, base: pr.base, head_branch: pr.head,
    pr_number: pr.number, merge_method: held.method, delete_branch: !!held.del,
    candidate_commit: fc.candidate_commit || '', final_commit: pr.head_sha});
  // The server's preview of the body now (its sentence, shown verbatim), kept by the body it was of.
  let preview = null, previewKey = '';
  const ask = () => { const k = JSON.stringify(bodyOf()); if (k === previewKey) return; previewKey = k; preview = null; probs.textContent = '';
    apvPreviewInto(lv, bodyOf(), say, probs, () => previewKey === k).then(p => { if (previewKey === k) { preview = p; draw(); } }); };
  // Asks for the sentence of the chosen method and redraws the button.
  function draw(){
    ask();
    const fresh = !!preview && previewKey === JSON.stringify(bodyOf());
    if (!go.dataset.busy) go.textContent = 'Merge pull request #' + pr.number;
    go.disabled = !!go.dataset.busy || unmet.length > 0 || !ok.checked || !fresh;
    go.title = unmet.length ? 'Not yet: ' + unmet.map(p => p.why || p.name).join('; ') : '';
  }
  // At once "Sending…" (a second press sends nothing); "Approval recorded. …" once the server
  // recorded it; a refusal gives the button back with the server's reason.
  go.onclick = async () => {
    if (!preview || go.dataset.busy) return;
    go.dataset.busy = '1'; go.disabled = true; go.textContent = 'Sending…'; out.textContent = ''; out.append(apvAck('Sending your approval…', 'sending'));
    // The previewed sentence and its hash, echoed: the server refuses one that is not what it would authorise.
    const res = await post('/api/run/' + lv.run_id + '/git/authorize', {...bodyOf(), sentence: preview.sentence, sentence_sha256: preview.sentence_sha256 || ''})
      .catch(e => ({started: false, error: String(e)}));
    delete go.dataset.busy; out.textContent = '';
    if (!res.started) { const e = errorBox(res); e.dataset.kind = res.kind || ''; out.append(e); previewKey = ''; draw(); return; }
    go.textContent = 'Approval recorded'; out.append(apvAck(APV_ACK.merge_pr));
    held.ok = ''; lastLiveKey = ''; renderRun(lv.run_id);
  };
  draw();
  return sec;
}

// ------------------------------------------------------------ the tabs
// The candidate the Approve tab is about: the run's final candidate when it is the last round's
//   gated candidate of a run that may be approved (the one publishing reads: /diff without a
//   branch), or when something of it was published (a pull request, a pushed branch or a
//   prepared commit).
// Inputs: st is the tab state {pub, publishable}.
// Returns: that candidate, or null when the run has nothing to approve and is not published (then
//   the page shows no Approve tab).
function approveTabCandidate(lv, st){
  const cands = lv.candidates || [], c = cands.length ? finalCandidate(lv) : null;
  if (!c) return null;
  const subject = st.publishable && !!c.gate && c.round === Math.max(...cands.map(x => x.round));
  return subject || ['published', 'prepared', 'pushed'].includes(st.pub.state) ? c : null;
}
// A /diff answer that has no diff, said: a candidate whose builder changed no file (the server's
//   kind nothing_built) as a plain note, any other as its error and recovery (errorBox).
function diffProblem(r){
  if (r.kind !== 'nothing_built') return errorBox(r);
  const p = el('p', 'dim', r.error); p.dataset.part = 'nothing-built';
  return p;
}
// Notes on where candidate c's files are: a saved checkpoint (and where its work is), files kept
//   out of the change, and files in it named like scratch.
// Returns: the elements, possibly none.
function fileNotes(lv, c){
  const out = [];
  if (c.snapshot === 'checkpoint' || c.reviews_skipped) {
    const lead = el('div', 'saved-lead'); lead.dataset.part = 'saved-work';
    lead.append(el('b', null, 'Work saved. Not eligible for publication.'));
    const why = (c.reasons || []).filter(r => r.startsWith('incomplete:') || r.startsWith('saved when'))
      .map(r => sentence(r.replace(/^incomplete: /, 'The builder stopped: ').replace(/^saved when the run stopped: /, 'The run stopped: ')));
    for (const w of why) lead.append(el('div', null, w));
    const where = el('details', 'rv-more'); where.dataset.key = 'where-' + c.key;
    where.append(el('summary', null, 'Where the work is'));
    // In words and with the page's own controls: the saved work is listed here and can be downloaded.
    where.append(el('div', null, 'In this run’s own working copy on ' + hostName() + ', apart from your project folder. '
        + 'The files below are this work; Download patch saves all of it as one file.'),
      el('div', 'dim', 'A new conversation or run starts from the repository, not from this work.'));
    if (c.set_aside_dir) where.append(el('div', null, 'Files kept out of the change are saved on ' + hostName() + ' in ' + c.set_aside_dir));
    lead.append(where); out.push(lead);
  }
  // Normalises a list of paths or {path, reason} entries to {path, reason}.
  const named = xs => (xs || []).map(x => typeof x === 'string' ? {path: x, reason: ''} : x);
  if (named(c.set_aside).length) { const d = el('div', 'dim'); d.append('Kept out of this change and saved:'); const ul = el('ul');
    for (const x of named(c.set_aside)) ul.append(el('li', null, x.path + (x.reason ? ': ' + x.reason : '')));
    d.append(ul); out.push(d); }
  if (named(c.flagged_files).length) { const d = el('div', 'warn-note'); d.append('In this change, but named like scratch; check whether they belong:');
    const ul = el('ul'); for (const x of named(c.flagged_files)) ul.append(el('li', null, x.path + ': ' + x.reason));
    d.append(ul); out.push(d); }
  return out;
}
// Draws the Files tab into fp and, when ap is given, the Approve tab into ap, from one /diff answer.
//   Files: notes on where the files are, the final candidate's totals and grouped files with their
//   diffs, then the run's other candidates; nothing about approval. Approve: the Candidate
//   section (apvCandidate), then approveSurface; no file list.
// Inputs: st is the tab state {pub, publishable, canAct}; ap is null when approveTabCandidate(lv, st) is
//   null (the page then has no Approve tab).
// Returns: nothing.
// Side effects: GET /api/run/<id>/diff (with ?branch= unless the Approve tab is drawn), cached in
//   diffCache. Sets the page's changesRefresh to a function that reads the diff again and redraws
//   both tabs when it changed, only while the person can approve this subject; otherwise to null.
function changeTabs(lv, st, fp, ap){
  const {pub, canAct} = st;
  const cands = lv.candidates || [];
  changesRefresh = null;
  if (!cands.length) {
    fp.append(el('p', 'dim', lv.running ? 'No candidate yet. Candidates appear here as builders finish.'
      : lv.report ? 'This run changed no code: it wrote a report, which is under Review.' : 'This run produced no candidate.'));
    return;
  }
  const c = finalCandidate(lv);
  // Files: the final candidate's files, then the run's other candidates. The tab names the
  // section, so its heading is for screen readers only.
  const chg = el('section', 'sec'); chg.dataset.part = 'change-files'; chg.append(el('h2', 'sr-only', 'Files'));
  for (const n of fileNotes(lv, c)) chg.append(n);
  // A CAD run's model of this candidate (page/model.js); nothing for other runs.
  chg.append(modelSection(lv, c));
  const totals = el('div'); totals.dataset.part = 'change-totals-slot'; chg.append(totals);
  const slot = el('div', 'dim', 'Loading the change…'); chg.append(slot); fp.append(chg);
  const others = earlierCandidates(lv, c);
  if (others) fp.append(others);
  // Approve: the candidate (section A), then the Git destination, message and approval
  // (approveSurface), or what was published.
  let cand = null, pubSlot = null;
  if (ap) {
    cand = apvCandidate(lv, st, c); ap.append(cand.node);
    const base = (lv.baselines || []).find(x => x.round === c.round - 1);
    if (c.parent && base && base.candidate_id) { const b = el('div', 'chg-line', 'Built on ' + candidateName(base.candidate_id)
      + ' from round ' + base.round + (base.chosen_by === 'gate' ? ', which the final checks sent back to have '
        + ((String(base.detail || '').match(/sent this candidate back to have (.+?);/) || [])[1] || 'its dependencies fixed') + ';'
        + ' every builder started from it.' : ', the repair baseline every builder started from.') + ' Shown as the whole change from the task base.');
      b.dataset.part = 'cand-built-on'; cand.node.insertBefore(b, cand.node.children[2] || null); }
    pubSlot = el('div', 'dim', 'Loading the change…'); pubSlot.dataset.part = 'publish-slot'; ap.append(pubSlot);
  }
  // The approval subject (or a published run) is read as publishing reads it: /diff without a branch.
  const dkey = ap ? lv.run_id : lv.run_id + '@' + c.branch;
  const branchQ = dkey === lv.run_id ? '' : '?branch=' + encodeURIComponent(c.branch);
  const openState = openFiles.get(dkey) || new Set(); openFiles.set(dkey, openState);
  // Fills both tabs from one /diff answer (or its error): the Files tab's totals and file browser;
  // the Candidate section's areas, totals and acceptance, then approveSurface.
  const fill = r => {
    slot.textContent = ''; slot.className = ''; totals.textContent = '';
    if (ap) { pubSlot.textContent = ''; pubSlot.className = ''; }
    if (r.error) { slot.append(diffProblem(r)); if (ap) pubSlot.append(diffProblem(r)); return; }
    totals.append(diffTotals(lv, r, c, branchQ));
    if (r.truncated) totals.append(el('div', 'warn-note', 'This preview is incomplete: the diff is longer than the page holds at once. '
      + 'Files past it are read when you open them; download the patch or inspect it locally to read all of it before approving.'));
    const fb = fileBrowser(r, {dkey, openState, idPrefix: '', patchUrl: '/api/run/' + lv.run_id + '/patch' + branchQ});
    slot.append(fb.node);
    if (ap) { cand.files(r, fb.groups); pubSlot.append(approveSurface(lv, st, r, c)); }
  };
  const url = '/api/run/' + lv.run_id + '/diff' + branchQ;
  // Reads the diff; a good answer is cached in diffCache with the publish error it was read under.
  const fetchIt = () => api(url).then(r => { if (!r.error) { r._at = pub.error || ''; diffCache.set(dkey, r); } return r; });
  const cached = diffCache.get(dkey);
  if (cached) fill(cached);
  else fetchIt().then(fill).catch(() => fill({error: 'could not load the change', recovery: 'reload the page'}));
  // Whether two /diff answers describe the same tip, repository, base and freshness.
  const same = (x, y) => JSON.stringify([x.tip, x.repo, x.base_sha, x.freshness]) === JSON.stringify([y.tip, y.repo, y.base_sha, y.freshness]);
  changesRefresh = !(canAct && ap) ? null : () => { const before = diffCache.get(dkey);
    fetchIt().then(r => { if (r.error || !before || !same(r, before)) fill(r); }).catch(() => {}); };
  if (cached && changesRefresh) changesRefresh();
}
// Builds the run's other candidates, one folded line each (round, candidate, state, file count);
//   each opens to its builder's account and its own diff, read only, never an approval subject.
// Returns: the section, or null when there is no other candidate.
// Side effects: the first open of an item sends GET /api/run/<id>/diff?branch=<its branch>
//   (cached in diffCache).
function earlierCandidates(lv, c){
  const xs = (lv.candidates || []).filter(x => x.key !== c.key).sort((a, b) => b.round - a.round);
  if (!xs.length) return null;
  const ex = typeof reviewExec === 'function' ? reviewExec(lv) : null;
  const sec = el('section', 'sec'); sec.dataset.part = 'earlier-candidates';
  sec.append(el('h2', null, xs.every(x => x.round < c.round) ? 'Earlier candidates' : 'Other candidates'));
  const list = el('div', 'ec-list');
  for (const x of xs) {
    const s = ex ? ex.state(x) : x.state, [tone, word] = CAND_STATE[s] || ['', s];
    const d = el('details', 'ec-item'); d.dataset.part = 'earlier-candidate'; d.dataset.key = 'ec-' + x.key; d.dataset.state = s;
    d.id = 'ec-' + x.key.replace(':', '-');
    const sum = el('summary'); sum.append('Round ' + x.round + ' · ' + candidateName(x.candidate_id) + ' · ',
      el('span', 'status ' + tone + candSt(s), word), el('span', 'dim', (x.files || []).length ? ' · ' + plural(x.files.length, 'file') : ''));
    d.append(sum);
    let done = false;
    // Reads and draws this candidate's diff once, on first open (GET /diff
    // with its branch; cached in diffCache).
    const load = () => { if (done) return; done = true;
      const body = el('div', 'dim', 'Loading this candidate’s change…'); d.append(body);
      const dk = lv.run_id + '@' + x.branch, q = '?branch=' + encodeURIComponent(x.branch);
      const os = openFiles.get(dk) || new Set(); openFiles.set(dk, os);
      // Draws the candidate's builder report, then its diff totals and file browser (or the error).
      const show = r => { body.textContent = ''; body.className = '';
        // What its builder said it changed, as its own account (page/review.js).
        const said = typeof builderReport === 'function' ? builderReport(x) : null; if (said) body.append(said);
        if (r.error) { body.append(diffProblem(r)); return; }
        body.append(diffTotals(lv, r, x, q));
        body.append(fileBrowser(r, {dkey: dk, openState: os, idPrefix: 'ec-' + x.key.replace(/[^A-Za-z0-9_-]/g, '-') + '-',
          patchUrl: '/api/run/' + lv.run_id + '/patch' + q}).node); };
      const cached = diffCache.get(dk);
      if (cached) show(cached);
      else api('/api/run/' + lv.run_id + '/diff' + q).then(r => { if (!r.error) diffCache.set(dk, r); show(r); })
        .catch(() => show({error: 'could not load this candidate’s change'})); };
    d.addEventListener('toggle', () => { if (d.open) load(); });
    list.append(d);
  }
  sec.append(list);
  return sec;
}

// ------------------------------------------------------------ revision comparison (Review tab)
// The comparison of a revision run's candidate with the candidate it revises, one folded line on
//   the Review tab: "Compared with Run 1" (the run it revises, numbered in its conversation:
//   harness.ui.run_naming), opened to the files changed since that
//   candidate and their diff (GET /api/run/<id>/revision-diff, read once, when first opened). The
//   full change against the base stays on Files. Returns the element, or null for a run that is
//   not a revision (lv.revision_of).
function revisionCompare(lv){
  const of = lv.revision_of;
  if (!of || !of.parent_run_id) return null;
  // The two runs as their conversation numbers them; else the revisions' numbers a person is shown
  // (the first revision revises the original candidate).
  const nm = lv.naming || {}, k = revShown(of.revision || 2), from = (nm.relation || {}).from_run_number;
  const was = from ? 'Run ' + from : k > 1 ? 'Revision ' + (k - 1) : 'the original candidate';
  const now = nm.conversation_id && nm.run_number ? 'Run ' + nm.run_number : 'Revision ' + k;
  const d = el('details', 'rv-more'); d.dataset.part = 'revision-compare'; d.dataset.key = 'revision-compare-' + lv.run_id;
  const sum = el('summary', null, 'Compared with ' + was); d.append(sum);
  const lead = el('div', 'chg-line'); lead.append('What changed since the candidate you asked to change (', runLink(of.parent_run_id), '). Files has the whole change against the base.');
  d.append(lead);
  let done = false;
  // Reads and draws the comparison once, on first open.
  const load = () => { if (done) return; done = true;
    const body = el('div', 'dim', 'Comparing the two candidates…'); d.append(body);
    api('/api/run/' + lv.run_id + '/revision-diff').then(r => { body.textContent = ''; body.className = '';
      if (r.error) { const e = errorBox(r); e.dataset.kind = r.kind || ''; body.append(e); return; }
      const fs = r.files || [];
      const line = el('div', 'chg-line'); line.dataset.part = 'revision-compare-line';
      line.textContent = was.replace(/^./, x => x.toUpperCase()) + ' at ' + String((r.from || {}).commit || '').slice(0, 12) + ' → ' + now + ' at '
        + String((r.to || {}).commit || '').slice(0, 12) + ' · ' + (fs.length ? plural(fs.length, 'file') + ' changed' : 'no file changed');
      body.append(line);
      if (!fs.length) return;
      if (r.truncated) body.append(el('div', 'warn-note', 'This comparison is cut: the diff is longer than the page holds at once.'));
      const dk = lv.run_id + '@revision-compare', os = openFiles.get(dk) || new Set(); openFiles.set(dk, os);
      // A cut comparison lists only the files its preview holds (the whole patch is the base's).
      body.append(fileBrowser(r.truncated ? {...r, files: []} : r, {dkey: dk, openState: os, idPrefix: 'rvc-', patchUrl: '/api/run/' + lv.run_id + '/patch'}).node);
    }).catch(() => { body.textContent = ''; body.append(errorBox({error: 'Could not compare the two candidates.', recovery: 'Reload the page.'})); });
  };
  d.addEventListener('toggle', () => { if (d.open) load(); });
  // Opened before (kept by data-key across redraws): read at once.
  setTimeout(() => { if (d.open) load(); }, 0);
  return d;
}
