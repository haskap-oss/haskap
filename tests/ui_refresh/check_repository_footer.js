// Actual footer renderers: local folder readiness and GitHub authorization are separate.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'harness/ui/index.html'), 'utf8');
function actual(name) {
  const start = html.indexOf('function ' + name + '('), end = html.indexOf('\n}', start);
  assert(start >= 0 && end > start, 'Missing real ' + name);
  return html.slice(start, end + 2);
}
function node() {
  const classes = new Set();
  return {textContent: '', dataset: {}, attributes: {},
    classList: {toggle(name, enabled) {if (enabled) classes.add(name); else classes.delete(name);}, contains: name => classes.has(name)},
    setAttribute(name, value) {this.attributes[name] = value;}};
}
const nodes = {'#target': node(), '#target-name': node(), '#gh': node()};
let opens = 0, stepPaints = 0, composerUpdates = 0;
const context = vm.createContext({meta: {}, gh: {connected: false}, ghLoaded: true,
  $: selector => nodes[selector], openGithub() {opens++;}, paintSteps() {stepPaints++;},
  updateComposer() {composerUpdates++;}});
vm.runInContext(['repoLabel', 'localRepoLabel', 'chosenRepoLabel', 'localDirectoryName', 'paintTarget', 'paintGithub'].map(actual).join('\n'), context);
let checks = 0;
function local(meta, expected) {
  context.meta = {repo_chosen: true, ...meta}; context.gh = {connected: false};
  context.paintTarget();
  assert.equal(nodes['#gh'].textContent, 'Connected to ' + expected);
  assert.equal(nodes['#gh'].dataset.state, 'connected');
  assert(!nodes['#target'].classList.contains('needs'));
  assert(nodes['#target'].title.includes('GitHub is not connected for publishing'));
  assert(nodes['#target'].attributes['aria-label'].includes('Connected to ' + expected));
  nodes['#target'].onclick(); checks++;
}
local({repo_path: '/Users/you/projects/cosmos-editor', repo_github: 'example-owner/cosmos-editor', repo_branch: 'main'}, 'cosmos-editor');
local({repo_path: '/Users/you/projects/my actual folder/', repo_github: 'other/remote-name'}, 'my actual folder');
local({repo_path: 'C:\\Users\\owner\\native-folder\\', repo_branch: 'main'}, 'native-folder');
local({repo_path: '/workspace/local-only'}, 'local-only');
assert.equal(opens, 4);
// loadMeta calls paintTarget directly: the local footer must change immediately.
context.meta.repo_path = '/workspace/next-directory'; context.paintTarget();
assert.equal(nodes['#gh'].textContent, 'Connected to next-directory'); checks++;
context.meta = {repo_chosen: true, repo_path: '/workspace/local', repo_github: 'owner/remote', repo_clone_of:'owner/remote', repo_branch: 'feature'};
context.gh = {connected: true, login: 'actual-owner'}; context.paintGithub();
assert.equal(nodes['#gh'].textContent, 'GitHub @actual-owner');
assert(nodes['#target'].title.includes('GitHub connected as @actual-owner'));
assert.equal(nodes['#target-name'].textContent, 'owner/remote · feature');
assert(!nodes['#target'].title.includes('not connected')); assert.equal(stepPaints, 1);
// The start page's composer unlocks (or locks) with the steps.
assert.equal(composerUpdates, 1); checks++;
context.meta = {repo_chosen:true,repo_path:'/workspace/my-local-folder',repo_github:'owner/origin'};
context.paintTarget();
assert.equal(nodes['#gh'].textContent, 'Connected to my-local-folder');
assert(nodes['#target'].title.includes('GitHub connected as @actual-owner')); checks++;
context.meta = {repo_chosen: false}; context.gh = {connected: false}; context.paintTarget();
assert.equal(nodes['#target-name'].textContent, 'Choose a repository');
assert.equal(nodes['#gh'].textContent, 'GitHub not connected');
assert.equal(nodes['#gh'].dataset.state, 'not-connected');
assert(nodes['#target'].classList.contains('needs')); checks++;
context.gh = {connected: true, login: 'signed-in'}; context.paintTarget();
assert.equal(nodes['#target-name'].textContent, 'Choose a repository');
assert.equal(nodes['#gh'].textContent, 'GitHub @signed-in');
assert(!nodes['#target'].classList.contains('needs')); checks++;
process.stdout.write(JSON.stringify({repository_footer_checks: checks, network_calls: 0}) + '\n');
