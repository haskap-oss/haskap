// harness/ui/page/agent_pipeline.js
// Purpose: Display the current run agents and their recorded working states.
// Used by: Production page assembly and run activity views.
// harness/ui/page/agent_pipeline.js
// Purpose: A read-only view of agents actually working on a run. Motion is
// decorative, optional, and driven entirely by the same recorded live view.
// Used by: index.html runTabs; assembled in page/*.js order by the UI server.
(() => {
  'use strict';
  const pauseByRun = new Map();
  const text = value => typeof value === 'string' ? value : '';
  const list = value => Array.isArray(value) ? value : [];
  const roleWords = role => text(role).replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
  const stageOf = role => {
    role = text(role).toLowerCase();
    if (/review|synthesi|evaluat|compare|escalat/.test(role)) return 'review';
    if (/build|check|test|implement|execut|repair/.test(role)) return 'build';
    if (/plan|spec|design|research/.test(role)) return 'plan';
    return '';
  };
  const stopped = lv => {
    const state = [text(lv.state), text((lv.phase || {}).phase), text((lv.outcome || {}).status)].join(' ');
    return /\b(paused\w*|stopped|completed|finished|failed|interrupted|record|awaiting_approval|ready_for_pr)\b/.test(state)
      || Boolean(lv.paused || lv.stopped);
  };
  // Pure mapper: never fabricates completion from the position of a stage.
  // Build and review may be active simultaneously; both stay visible.
  function snapshot(lv = {}, options = {}) {
    const progress = lv.progress || {}, timeline = list(lv.timeline);
    const visible = lv.running === true && !stopped(lv);
    const workers = visible ? list(progress.working).filter(w => w && typeof w === 'object') : [];
    const stages = [
      {key: 'plan', label: 'Plan', caption: 'Shape the approach'},
      {key: 'build', label: 'Build', caption: 'Make the change'},
      {key: 'review', label: 'Review', caption: 'Examine the result'},
      {key: 'decision', label: 'Your decision', caption: 'Approval stays with you'},
    ].map(stage => {
      const active = workers.filter(w => stageOf(w.role || w.check || w.kind) === stage.key);
      const recorded = timeline.some(o => o && stageOf(o.role || o.check) === stage.key
        && ['completed', 'done', 'passed'].includes(o.state));
      const names = [...new Set(active.map(w => text(w.name) || roleWords(w.role) || roleWords(w.check) || 'Check'))];
      return {...stage, active: active.length > 0, recorded, roles: names,
        detail: names.join(' · ') || stage.caption,
        state: active.length ? 'Working' : recorded ? 'Recorded' : stage.key === 'decision' ? 'When ready' : 'Not active'};
    });
    // A phase is useful between recorded role calls, but never invents a
    // working agent or enables particles when no agent/check is running.
    const phase = text(progress.phase) || text((lv.phase || {}).label);
    const latest = [...timeline].reverse().find(o => o && [o.label, o.title, o.detail, o.message, o.words].some(v => text(v)));
    const activity = latest ? text(latest.label) || text(latest.title) || text(latest.detail) || text(latest.message) || text(latest.words) : '';
    const reviews = progress.reviews;
    const counts = [];
    if (workers.length) counts.push(workers.length + ' active ' + (workers.length === 1 ? 'agent or check' : 'agents or checks'));
    if (Array.isArray(lv.candidates)) counts.push(lv.candidates.length + ' ' + (lv.candidates.length === 1 ? 'candidate' : 'candidates'));
    if (reviews && Number.isInteger(reviews.back) && Number.isInteger(reviews.expected)
        && reviews.back >= 0 && reviews.expected >= reviews.back)
      counts.push(reviews.back + ' of ' + reviews.expected + ' reviews returned');
    return {visible, stages, phase, activity, counts, activeCount: workers.length,
      motion: visible && workers.length > 0 && !options.reducedMotion && !options.paused};
  }
  const css = `
.haskap-pipeline{width:100%;min-width:0;margin:18px 0;color:var(--ink);background:var(--chrome,var(--panel));border:1px solid var(--line);border-radius:14px;overflow:hidden;backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px)}
.haskap-pipeline-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 18px;border-bottom:1px solid var(--line-soft)}
.haskap-pipeline-title{margin:0;font:inherit;font-size:14px;font-weight:550;letter-spacing:-.01em}.haskap-pipeline-phase{font-size:12px;color:var(--dim);margin:3px 0 0;overflow-wrap:anywhere}
.haskap-pipeline-toggle{flex:none;font-size:11px;min-height:30px;padding:0 10px;background:transparent;border-color:var(--line);border-radius:8px}
.haskap-pipeline-stages{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:24px;list-style:none;padding:24px 18px;margin:0}
.haskap-pipeline-stage{position:relative;min-width:0;display:flex;flex-direction:column;gap:7px}
.haskap-pipeline-node{position:relative;min-height:106px;padding:14px 12px;border:1px solid var(--line);border-radius:10px;background:var(--raised)}
.haskap-pipeline-stage[data-active=true] .haskap-pipeline-node{border-color:var(--faint);background:var(--panel)}
.haskap-pipeline-node strong{display:block;font-size:13px;font-weight:550;line-height:1.5;margin-bottom:7px}
.haskap-pipeline-detail{font-size:12px;line-height:1.6;color:var(--dim);overflow-wrap:anywhere}
.haskap-pipeline-state{font-size:11px;line-height:1.5;color:var(--dim);padding-left:2px}
.haskap-pipeline-stage[data-active=true] .haskap-pipeline-state{color:var(--link)}
.haskap-pipeline-link{position:absolute;left:100%;top:45px;width:24px;height:14px;overflow:visible;color:var(--faint)}
.haskap-pipeline-track{stroke:var(--line);stroke-width:1;fill:none}.haskap-pipeline-signal{stroke:var(--link);stroke-width:2;stroke-linecap:round;fill:none;stroke-dasharray:3 25;stroke-dashoffset:0;opacity:0}
.haskap-pipeline[data-motion=true] .haskap-pipeline-stage[data-active=true] .haskap-pipeline-signal{opacity:1}
@media(prefers-reduced-motion:no-preference){.haskap-pipeline[data-motion=true] .haskap-pipeline-stage[data-active=true] .haskap-pipeline-signal{animation:haskap-pipeline-flow 1.8s linear infinite}}
@keyframes haskap-pipeline-flow{to{stroke-dashoffset:-28}}
.haskap-pipeline-foot{padding:13px 18px;border-top:1px solid var(--line-soft);display:flex;flex-direction:column;gap:6px}
.haskap-pipeline-activity{font-size:12px;line-height:1.65;margin:0;color:var(--ink);overflow-wrap:anywhere;max-width:72ch}
.haskap-pipeline-counts{font-size:11px;line-height:1.6;color:var(--dim);margin:0;font-variant-numeric:tabular-nums}
@media(max-width:700px){.haskap-pipeline-stages{grid-template-columns:minmax(0,1fr);gap:22px;padding:18px}.haskap-pipeline-stage{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px}.haskap-pipeline-node{min-height:0;padding:12px 14px}.haskap-pipeline-node strong{margin-bottom:3px}.haskap-pipeline-state{max-width:76px}.haskap-pipeline-link{left:25px;top:100%;width:14px;height:22px;transform:rotate(90deg);transform-origin:7px 7px}.haskap-pipeline-head{align-items:flex-start}}
@media(prefers-reduced-motion:reduce){.haskap-pipeline .haskap-pipeline-signal{animation:none!important;opacity:0!important}.haskap-pipeline-toggle{display:none}}
@media(prefers-reduced-transparency:reduce),(prefers-contrast:more){.haskap-pipeline{background:var(--raised);backdrop-filter:none;-webkit-backdrop-filter:none}}
@media(forced-colors:active){.haskap-pipeline,.haskap-pipeline-node{background:Canvas;color:CanvasText;border-color:CanvasText;backdrop-filter:none;-webkit-backdrop-filter:none}.haskap-pipeline-track{stroke:CanvasText}.haskap-pipeline-signal{stroke:Highlight}.haskap-pipeline-stage[data-active=true] .haskap-pipeline-node{outline:1px solid Highlight}.haskap-pipeline-detail,.haskap-pipeline-state,.haskap-pipeline-counts{color:CanvasText}}
`;
  function node(tag, cls, value) {
    const e = document.createElement(tag); if (cls) e.className = cls;
    if (value !== undefined) e.textContent = value; return e;
  }
  function styleOnce() {
    if (document.getElementById('haskap-agent-pipeline-style')) return;
    const style = node('style', '', css); style.id = 'haskap-agent-pipeline-style'; document.head.append(style);
  }
  function connector() {
    const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'haskap-pipeline-link'); svg.setAttribute('viewBox', '0 0 24 14');
    svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
    for (const cls of ['haskap-pipeline-track', 'haskap-pipeline-signal']) {
      const path = document.createElementNS(ns, 'path'); path.setAttribute('class', cls);
      path.setAttribute('d', 'M0 7 H24'); svg.append(path);
    }
    return svg;
  }
  function build(lv = {}) {
    const reducedMotion = typeof window.matchMedia !== 'function'
      || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const key = text(lv.run_id) || 'current';
    const state = snapshot(lv, {reducedMotion, paused: pauseByRun.get(key) === true});
    if (!state.visible) return null;
    styleOnce();
    const box = node('section', 'haskap-pipeline'); box.dataset.part = 'agent-pipeline';
    box.dataset.motion = String(state.motion); box.setAttribute('aria-label', 'Agent pipeline');
    const head = node('div', 'haskap-pipeline-head'), titles = node('div');
    titles.append(node('h3', 'haskap-pipeline-title', 'Work in motion'));
    if (state.phase) titles.append(node('p', 'haskap-pipeline-phase', roleWords(state.phase)));
    head.append(titles);
    if (state.activeCount && !reducedMotion) {
      const toggle = node('button', 'haskap-pipeline-toggle'); toggle.type = 'button';
      const sync = () => { const paused = pauseByRun.get(key) === true;
        box.dataset.motion = String(!paused); toggle.textContent = paused ? 'Resume motion' : 'Pause motion';
        toggle.setAttribute('aria-pressed', String(paused));
        toggle.setAttribute('aria-label', paused ? 'Resume pipeline animation' : 'Pause pipeline animation'); };
      toggle.onclick = () => { pauseByRun.set(key, pauseByRun.get(key) !== true); sync(); };
      sync(); head.append(toggle);
    }
    const stages = node('ol', 'haskap-pipeline-stages'); stages.setAttribute('aria-label', 'Plan, build, review, then your decision');
    state.stages.forEach((stage, i) => {
      const li = node('li', 'haskap-pipeline-stage'); li.dataset.active = String(stage.active);
      const body = node('div', 'haskap-pipeline-node');
      body.append(node('strong', '', stage.label), node('div', 'haskap-pipeline-detail', stage.detail));
      li.append(body, node('span', 'haskap-pipeline-state', stage.state));
      if (i < state.stages.length - 1) li.append(connector()); stages.append(li);
    });
    box.append(head, stages);
    if (state.activity || state.counts.length) {
      const foot = node('div', 'haskap-pipeline-foot');
      if (state.activity) foot.append(node('p', 'haskap-pipeline-activity', state.activity));
      if (state.counts.length) foot.append(node('p', 'haskap-pipeline-counts', state.counts.join(' · ')));
      box.append(foot);
    }
    return box;
  }
  window.HaskapPipeline = Object.freeze({snapshot, build});
})();
