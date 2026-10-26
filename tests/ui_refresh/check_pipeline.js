// State and DOM contract checks for the actual read-only pipeline module.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'harness/ui/page/agent_pipeline.js'), 'utf8');
class Element {
  constructor(tag) {this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {}; this.textContent = '';}
  append(...children) {this.children.push(...children);}
  setAttribute(key, value) {this.attrs[key] = value;}
}
const head = new Element('head');
let reduced = false;
const context = vm.createContext({window: {matchMedia: () => ({matches: reduced})},
  document: {head, createElement: tag => new Element(tag), createElementNS: (_ns, tag) => new Element(tag),
    getElementById: id => head.children.find(e => e.id === id)}});
vm.runInContext(source, context);
const {snapshot, build} = context.window.HaskapPipeline;
let checks = 0;
const live = {run_id: 'real-run', running: true, phase: {phase: 'working'},
  progress: {phase: 'reviewing', working: [{role: 'builder'}, {role: 'security_reviewer'}], reviews: {back: 1, expected: 2}},
  candidates: [{candidate_id: 'c-1'}], timeline: [{role: 'planner', state: 'completed', label: '<script>untrusted recorded text</script>'}]};
const snap = snapshot(live);
assert.equal(snap.visible, true); assert.equal(snap.motion, true);
assert.equal(snap.stages[0].recorded, true);
assert.equal(snap.stages[1].active, true); assert.equal(snap.stages[2].active, true);
assert.equal(snap.stages[3].active, false); assert.equal(snap.stages[3].state, 'When ready');
assert(snap.counts.includes('1 candidate')); assert(snap.counts.includes('1 of 2 reviews returned')); checks++;
for (const ending of ['paused', 'stopped', 'completed', 'interrupted', 'awaiting_approval']) {
  const ended = {...live, state: ending};
  assert.equal(snapshot(ended).visible, false); assert.equal(snapshot(ended).motion, false); assert.equal(build(ended), null); checks++;
}
assert.equal(build({...live, running: false}), null); checks++;
assert.equal(snapshot(live, {reducedMotion: true}).motion, false);
assert.equal(snapshot(live, {paused: true}).motion, false); checks++;
const unknown = snapshot({running: true, progress: {phase: 'checking'}});
assert.equal(unknown.motion, false); assert.equal(unknown.counts.length, 0);
assert.equal(unknown.stages.some(s => s.active || s.recorded), false); checks++;
const malformed = snapshot({running: true, candidates: null, progress: {working: {}, reviews: {back: 5, expected: 2}}});
assert.equal(malformed.counts.length, 0); checks++;
const rendered = build(live);
const descendants = e => [e, ...e.children.flatMap(descendants)];
assert.equal(head.children.length, 1); build(live); assert.equal(head.children.length, 1);
assert(descendants(rendered).some(e => e.textContent === live.timeline[0].label));
assert(!descendants(rendered).some(e => e.tag === 'script')); checks++;
const toggle = descendants(rendered).find(e => e.tag === 'button');
assert.equal(rendered.dataset.motion, 'true'); toggle.onclick(); assert.equal(rendered.dataset.motion, 'false');
assert.equal(toggle.attrs['aria-pressed'], 'true'); assert.equal(build(live).dataset.motion, 'false');
toggle.onclick(); assert.equal(rendered.dataset.motion, 'true'); checks++;
reduced = true; const still = build(live);
assert.equal(still.dataset.motion, 'false'); assert.equal(descendants(still).some(e => e.tag === 'button'), false);
assert(source.includes('@media(prefers-reduced-motion:no-preference)'));
assert(source.includes('@media(prefers-reduced-motion:reduce)')); checks++;
assert(!/setInterval|setTimeout|requestAnimationFrame|innerHTML|animateMotion/.test(source)); checks++;
console.log(JSON.stringify({pipeline_checks: checks, browser: false}));
