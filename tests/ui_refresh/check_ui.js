// Execute actual UI functions against a small DOM contract. This verifies
// behavior and syntax; it is deliberately not described as browser/layout QA.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'harness/ui/index.html'), 'utf8');
const inline = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
const parts = fs.readdirSync(path.join(root, 'harness/ui/page')).filter(x => x.endsWith('.js')).sort();
const scripts = [...inline, ...parts.map(x => fs.readFileSync(path.join(root, 'harness/ui/page', x), 'utf8'))];
for (let i = 0; i < scripts.length; i++) new vm.Script(scripts[i], {filename: 'ui-script-' + i});
new vm.Script(scripts.join('\n'), {filename: 'assembled-ui.js'});
function actualFunction(name) {
  let start = html.indexOf('function ' + name + '(');
  if (html.slice(start - 6, start) === 'async ') start -= 6;
  assert(start >= 0, 'Missing actual function ' + name);
  const end = html.indexOf('\n}', start);
  assert(end > start);
  return html.slice(start, end + 2);
}
function fixture() {
  const timers = [];
  let document;
  class Element {
    constructor(tag, cls = '', text = '') {
      this.tagName = tag.toUpperCase(); this.className = cls || ''; this.textContent = text || '';
      this.children = []; this.dataset = {}; this.attributes = {}; this.events = {}; this.value = '';
      this.disabled = false; this.hidden = false;
      this.classList = {
        contains: x => this.className.split(/\s+/).includes(x),
        toggle: (x, on) => { const classes = new Set(this.className.split(/\s+/).filter(Boolean));
          const add = on === undefined ? !classes.has(x) : on;
          if (add) classes.add(x); else classes.delete(x); this.className = [...classes].join(' '); return add; },
        add: x => this.classList.toggle(x, true), remove: x => this.classList.toggle(x, false),
      };
    }
    get lastChild() { return this.children[this.children.length - 1]; }
    append(...nodes) { for (const child of nodes) { this.children.push(child); if (typeof child === 'object') child.parentElement = this; } }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    setAttribute(key, value) { this.attributes[key] = String(value); }
    getAttribute(key) { return this.attributes[key]; }
    hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
    removeAttribute(key) { delete this.attributes[key]; }
    addEventListener(type, callback) { this.events[type] = callback; }
    dispatchEvent(event) { this.dispatched ||= []; this.dispatched.push(event); this.events[event.type]?.(event); }
    focus() { document.activeElement = this; }
    scrollIntoView() { this.scrolled = true; }
    contains(node) { return node === this || this.children.some(x => typeof x === 'object' && x.contains(node)); }
    remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(x => x !== this); }
    getClientRects() { return this.hidden ? [] : [{}]; }
    querySelectorAll(selector) {
      const tags = selector.split(',').map(x => x.replace(/\[.*$/, '').toUpperCase());
      const found = [];
      for (const child of this.children) if (typeof child === 'object') {
        if (tags.includes(child.tagName)) found.push(child);
        found.push(...child.querySelectorAll(selector));
      }
      return found;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  }
  const nodes = {};
  for (const [name, tag] of [['title', 'h1'], ['thread', 'div'], ['input', 'textarea'], ['app', 'div'], ['main', 'main'], ['side', 'nav'], ['menu', 'button'], ['closeNav', 'button'], ['newchat', 'button']]) nodes[name] = new Element(tag);
  document = {
    body: new Element('body'), documentElement: new Element('html'), activeElement: nodes.input,
    contains: node => document.body.contains(node),
    querySelector: selector => selector === '.app' ? nodes.app : selector === '.app > .main' ? nodes.main
      : selector.includes('h2') ? nodes.title : selector.startsWith('.') ? descendants(document.body, x => x.classList.contains(selector.slice(1)))[0] || null : null,
  };
  nodes.side.append(nodes.closeNav, nodes.newchat); nodes.main.append(nodes.menu, nodes.title, nodes.thread, nodes.input);
  nodes.app.append(nodes.side, nodes.main); document.body.append(nodes.app);
  const context = vm.createContext({document, console, window: {}, Event: class Event {constructor(type, options) {this.type = type; Object.assign(this, options);}},
    el: (tag, cls, text) => new Element(tag, cls, text),
    $: selector => selector.startsWith('#') ? nodes[selector.slice(1)] : document.querySelector(selector), welcomeHeading: () => 'A useful idea starts here.',
    meta: {repo_chosen: false}, announce: text => context.announcement = text,
    projNewInLine: () => null, wfNewInLine: () => null, paintSteps() {}, paintNewPending() {},
    setTimeout: callback => timers.push(callback), clearTimeout: () => {}, dialogSeq: 0,
    post() { throw new Error('Suggestion attempted to send a request'); },
    fetch() { throw new Error('Suggestion attempted a network request'); },
    SETUP: false, SIGNIN_KEYS: ['pending', 'binding'], keptSignin: () => '', showSignIn() {context.signInDrawn = true;},
  });
  return {context, nodes, document, Element, timers};
}
function descendants(node, predicate) {
  return node.children.flatMap(child => typeof child === 'object' ? [...(predicate(child) ? [child] : []), ...descendants(child, predicate)] : []);
}
let checks = 0;
for (let which = 0; which < 3; which++) {
  const {context, nodes, document} = fixture();
  vm.runInContext(actualFunction('brandLogoUrl') + '\n' + actualFunction('welcomeIdeas') + '\n' + actualFunction('renderWelcome'), context);
  context.renderWelcome();
  const ideas = descendants(nodes.thread, x => x.dataset.part === 'prompt-ideas')[0];
  assert(ideas); assert.equal(ideas.children[0].children.length, 3);
  const button = ideas.children[0].children[which];
  assert.equal(button.type, 'button'); button.onclick();
  assert(nodes.input.value.length > 20); assert.equal(nodes.input.dispatched.length, 1);
  assert.equal(nodes.input.dispatched[0].type, 'input'); assert.equal(document.activeElement, nodes.input);
  const ownDraft = 'Keep my existing idea exactly.'; nodes.input.value = ownDraft;
  button.onclick(); assert.equal(nodes.input.value, ownDraft); assert.equal(nodes.input.dispatched.length, 1);
  assert(context.announcement.includes('Your draft is kept'));
  assert.equal(nodes.title.textContent, '');
  assert.equal(descendants(nodes.thread, x => x.dataset.part === 'greeting')[0].textContent, 'A useful idea starts here.');
  assert.equal(descendants(nodes.thread, x => x.className === 'welcome-logo')[0].src, '/assets/haskap-oss.svg');
  checks++;
}

{
  const {context, nodes} = fixture();
  // An old saved seasonal choice changes nothing: every page shows Haskap's one logo.
  context.document.body.dataset.brandLogo = 'christmas';
  vm.runInContext(actualFunction('brandLogoUrl') + '\n' + actualFunction('welcomeIdeas') + '\n' + actualFunction('renderWelcome'), context); context.renderWelcome();
  assert.equal(descendants(nodes.thread, x => x.className === 'welcome-logo')[0].src, '/assets/haskap-oss.svg');
  const ideas = descendants(nodes.thread, x => x.dataset.part === 'prompt-ideas')[0];
  const list = ideas.children[0], more = ideas.children[1], labels = new Set();
  for (let n = 0; n < 4; n++) {
    for (const button of list.children) { labels.add(button.children[0].textContent); assert(button.children[1].textContent.length > 10); }
    more.onclick();
  }
  assert.equal(labels.size, 12);
  // The page does not assume every interaction is workflow building: one workflow idea
  // among planning, debugging, research, implementation and review ones.
  assert.equal([...labels].filter(x => x.toLowerCase().includes('workflow')).length, 1);
  assert([...labels].some(x => x.toLowerCase().includes('research')));
  assert([...labels].some(x => x.toLowerCase().includes('bug')));
  const first = list.children[0]; ideas.refreshIdeas(); assert.equal(list.children[0], first, 'poll preserves idea controls/focus');
  context.meta.repo_chosen = true; ideas.refreshIdeas(); list.children[0].onclick();
  assert(nodes.input.value.includes('First inspect the selected repository.'));
  assert(!nodes.input.value.includes('which repository to use'));
  checks++;
}
{
  // Exercise the actual local-clock choice, redraw stability, reload retention and fresh-conversation rotation.
  const catalogue = fs.readFileSync(path.join(root, 'harness/ui/page/greetings.js'), 'utf8');
  const bags = new Map(), tab = new Map(); let hour = 6;
  const context = vm.createContext({Date: class Date { getHours() {return hour;} },
    store: {get: (key, fallback) => bags.get(key) || fallback, set: (key, value) => bags.set(key, value)},
    sessionStorage: {getItem: key => tab.get(key), setItem: (key, value) => tab.set(key, value)} });
  vm.runInContext(catalogue + '\nlet greeting = "", greetingKept = true, greetingBags = {};\n' + actualFunction('newGreeting') + '\n' + actualFunction('welcomeHeading'), context);
  const first = context.welcomeHeading(); assert(vm.runInContext('GREETINGS.early.includes(greeting)', context));
  hour = 23; assert.equal(context.welcomeHeading(), first, 'redraw keeps the current greeting');
  context.newGreeting(); const late = context.welcomeHeading(); assert(vm.runInContext('GREETINGS.late.includes(greeting)', context));
  assert.notEqual(late, first); context.newGreeting(); assert.notEqual(context.welcomeHeading(), late);
  vm.runInContext('greeting = ""; greetingKept = true;', context); const stored = JSON.parse(tab.get('greeting')).text;
  assert.equal(context.welcomeHeading(), stored, 'reload retains this tab greeting'); checks++;
}
{
  const {context, document} = fixture();
  vm.runInContext(actualFunction('applyTheme'), context);
  context.applyTheme('dark'); assert.equal(document.documentElement.getAttribute('data-theme'), 'dark');
  context.applyTheme('light'); assert.equal(document.documentElement.getAttribute('data-theme'), 'light');
  context.applyTheme('system'); assert.equal(document.documentElement.hasAttribute('data-theme'), false); checks++;
}
{
  const {context, document, Element, timers} = fixture();
  vm.runInContext(actualFunction('sheet'), context);
  const opener = document.activeElement, modal = context.sheet('Preview dialog');
  const first = new Element('button'), last = new Element('button'); modal.foot.append(first, last);
  assert.equal(document.activeElement.getAttribute('role'), 'dialog');
  modal.wrap.events.keydown({key: 'Tab', shiftKey: true, preventDefault() {}});
  assert.equal(document.activeElement, last, 'keyboard input stays in the modal before timers run');
  document.activeElement.parentElement.parentElement.focus();
  timers.splice(0).forEach(f => f()); assert.equal(document.activeElement, first);
  last.focus(); let prevented = false;
  modal.wrap.events.keydown({key: 'Tab', shiftKey: false, preventDefault() {prevented = true;}});
  assert(prevented); assert.equal(document.activeElement, first);
  modal.wrap.events.keydown({key: 'Tab', shiftKey: true, preventDefault() {}});
  assert.equal(document.activeElement, last);
  modal.wrap.events.keydown({key: 'Escape', preventDefault() {}});
  assert.equal(document.activeElement, opener); assert(!document.contains(modal.wrap)); checks++;
  const locked = context.sheet('Sign in', 'locked');
  locked.wrap.events.keydown({key: 'Escape', preventDefault() {}});
  assert(document.contains(locked.wrap)); checks++;
}
{
  const {context, nodes, document} = fixture();
  vm.runInContext(actualFunction('skipToConversation'), context);
  let prevented = false; context.skipToConversation({preventDefault() {prevented = true;}});
  assert(prevented); assert.equal(document.activeElement, nodes.input); assert(nodes.input.scrolled);
  nodes.input.hidden = true; context.skipToConversation({preventDefault() {}});
  assert.equal(document.activeElement, nodes.title); assert.equal(nodes.title.getAttribute('tabindex'), '-1'); checks++;
}
function drawerFixture() {
  const fx = fixture();
  fx.context.navMedia = {matches: true};
  vm.runInContext('const navViewport = navMedia; let navMainWasInert = null;' +
    ['navFocusable', 'setNav', 'onNavKeydown', 'syncNavViewport'].map(actualFunction).join('\n'), fx.context);
  return fx;
}
{
  const {context, nodes, document, Element} = drawerFixture();
  const disabled = new Element('button'), hidden = new Element('button'); disabled.disabled = true; hidden.hidden = true;
  nodes.side.append(disabled, hidden);
  context.setNav(true);
  assert.equal(nodes.main.inert, true); assert(!nodes.app.inert);
  assert.equal(nodes.side.getAttribute('role'), 'dialog'); assert.equal(nodes.side.getAttribute('aria-modal'), 'true');
  assert.equal(nodes.menu.getAttribute('aria-expanded'), 'true'); assert.equal(document.activeElement, nodes.closeNav);
  assert.equal(context.navFocusable().length, 2); checks++;
  let prevented = false; nodes.newchat.focus();
  context.onNavKeydown({key: 'Tab', preventDefault() {prevented = true;}});
  assert(prevented); assert.equal(document.activeElement, nodes.closeNav);
  context.onNavKeydown({key: 'Tab', shiftKey: true, preventDefault() {}});
  assert.equal(document.activeElement, nodes.newchat);
  nodes.input.focus(); context.onNavKeydown({key: 'Tab', preventDefault() {}});
  assert.equal(document.activeElement, nodes.closeNav); checks++;
  context.onNavKeydown({key: 'Escape', preventDefault() {}});
  assert.equal(nodes.main.inert, false); assert.equal(document.activeElement, nodes.menu);
  assert(!document.body.classList.contains('nav-open')); assert.equal(nodes.side.hasAttribute('role'), false);
  assert.equal(nodes.side.hasAttribute('aria-modal'), false); checks++;
}
{
  const {context, nodes, document} = drawerFixture();
  nodes.main.inert = true; context.setNav(true); context.setNav(false);
  assert.equal(nodes.main.inert, true);
  nodes.app.inert = true; context.setNav(true); context.setNav(false);
  assert.equal(nodes.app.inert, true); assert.equal(nodes.main.inert, true);
  assert(!document.body.classList.contains('nav-open')); checks++;
}
{
  const {context, nodes, document} = drawerFixture();
  context.navMedia.matches = false; context.setNav(true);
  assert(!document.body.classList.contains('nav-open')); assert(!nodes.main.inert);
  context.navMedia.matches = true; context.setNav(true);
  context.navMedia.matches = false; context.syncNavViewport();
  assert(!nodes.main.inert); assert.equal(document.activeElement, nodes.newchat);
  assert(!nodes.side.hasAttribute('aria-modal')); checks++;
}
{
  const {context, nodes, document} = drawerFixture();
  context.setNav(true); vm.runInContext(actualFunction('sheet'), context);
  const modal = context.sheet('A dialog replaces the drawer');
  assert(!document.body.classList.contains('nav-open')); assert(!nodes.main.inert);
  assert(document.contains(modal.wrap)); checks++;
}

{
  // The conversation's two sides: the person's message is a compact bubble with no avatar
  // (their side is named for a screen reader only); a system note keeps the harness mark.
  const {context, Element} = fixture();
  Object.assign(context, {WHO: {human: 'You', spec: 'Haskap', system: 'Haskap'},
    specAvatar: () => new Element('div')});
  vm.runInContext(actualFunction('bubble'), context);
  const mine = context.bubble({who: 'human', text: 'Fix the pagination.'});
  assert.equal(mine.className, 'msg me'); assert.equal(mine.dataset.who, 'person');
  assert.equal(mine.children.filter(c => c.dataset && c.dataset.part === 'avatar').length, 0,
    'no left-side You avatar');
  const body = mine.children[mine.children.length - 1];
  assert.equal(body.className, 'body');
  assert.equal(body.children[0].className, 'who sr-only');
  assert.equal(body.children[0].dataset.part, 'author');
  assert.equal(body.children[1].className, 'txt');
  assert.equal(body.children[1].textContent, 'Fix the pagination.');
  const sys = context.bubble({who: 'system', text: 'Run started.'});
  assert.equal(sys.className, 'msg sys note');
  assert.equal(sys.children.filter(c => c.dataset && c.dataset.part === 'avatar').length, 1);
  checks++;
}

{
  // The shared loading placeholder: Haskap's logo (brandLogoUrl), still, inside the two turning
  // arcs (R3, twin arcs), with the loading marker and no caption; Haskap working is the same two
  // arcs, small, without the logo. No skeleton placeholder remains in the page's sources.
  const {context} = fixture();
  context.document.body.dataset.brandLogo = 'halloween';
  vm.runInContext(['brandLogoUrl', 'uiTwinArcs', 'uiLogoLoader', 'uiWorkingArcs'].map(actualFunction).join('\n'), context);
  const box = context.uiLogoLoader();
  assert.equal(box.className, 'ui-logo-loader');
  assert.equal(box.dataset.part, 'loading');
  assert.equal(box.getAttribute('aria-label'), 'Loading');
  assert(!descendants(box, x => x.className === 'ui-logo-mark').length, 'the page loader has no logo');
  const word = descendants(box, x => x.className === 'ui-loading-word')[0];
  assert(word, 'the page loader says Loading');
  assert.equal(descendants(word, x => x.className === 'ui-dot').length, 3, 'three stepping dots');
  assert(!/christmas|halloween|logo-default/i.test(html), 'no seasonal logo is left in the page');
  assert.equal(descendants(box, x => x.className === 'ui-arc ui-arc-a').length, 1);
  assert.equal(descendants(box, x => x.className === 'ui-arc ui-arc-b').length, 1);
  assert(!descendants(box, x => /cap|shadow/.test(x.className || '')).length, 'no old caption or shadow');
  const mini = context.uiWorkingArcs();
  assert.equal(mini.className, 'ui-twin-mini'); assert.equal(mini.getAttribute('aria-hidden'), 'true');
  assert(!descendants(mini, x => x.className === 'ui-logo-mark').length, 'the working arcs have no logo');
  assert(html.includes('@keyframes ui-arc-spin') && html.includes('@keyframes ui-arc-back'));
  assert(html.includes('animation:ui-arc-spin 1.3s linear infinite') && html.includes('animation:ui-arc-back 1.9s linear infinite'));
  assert(html.includes('@media(prefers-reduced-motion:reduce){.ui-arc,'));
  assert(!html.includes('ui-logo-hop') && !html.includes('act-spin'), 'the old loader and spinner are gone');
  for (const source of [html, fs.readFileSync(path.join(root, 'harness/ui/page/library.js'), 'utf8')]) {
    assert(!source.includes('ui-skeleton') && !source.includes('uiSkeletonLines'), 'a skeleton placeholder remains');
  }
  checks++;
}

// Library deletion must match the displayed selection after a search or a single-item link.
async function checkLibrarySelection() {
  const {context, document, nodes, Element} = fixture();
  document.head = new Element('head');
  document.createElement = context.el;
  document.getElementById = () => nodes.thread.lastChild;
  const a = {id: 'a', name: 'one.txt', size: 12}, b = {id: 'b', name: 'two.txt', size: 23};
  const requests = [];
  Object.assign(context, {
    URLSearchParams, view: {kind: 'library'}, api: async () => ({items: [a, b]}),
    uiLogoLoader: () => new Element('div'), uiSay: (node, words) => { node.textContent = words; }, uiLoading: parent => ({swap: child => parent.append(child)}),
    plural: (n, one, many) => n === 1 ? one : many, confirm: () => true,
    post: async (url, body) => { requests.push([...body.ids]); return {ok: false}; },
  });
  vm.runInContext(fs.readFileSync(path.join(root, 'harness/ui/page/library.js'), 'utf8'), context);
  const select = id => {
    const card = descendants(nodes.thread.lastChild, x => x.dataset.item === id)[0];
    const box = card.querySelector('input');
    box.checked = true; box.onchange();
  };
  await context.renderLibrary();
  select('a');
  let finish;
  context.api = () => new Promise(resolve => { finish = resolve; });
  const slow = context.renderLibrary();
  nodes.thread.lastChild.remove();
  context.api = async () => ({items: [b]});
  await context.renderLibrary();
  select('b');
  finish({items: [a]});
  await slow;
  await context.renderLibrary();
  assert.equal(nodes.thread.lastChild.querySelectorAll('input').find(x => x.type === 'checkbox').checked, true);
  await context.libraryDelete();
  assert.deepEqual(requests, [['b']], 'a filtered-out file must stay out of the delete request');
  context.api = async () => ({items: [a, b]});
  context.view.id = 'a';
  await context.renderLibrary();
  assert.equal(descendants(nodes.thread.lastChild, x => x.className === 'lib-selection')[0].hidden, true);
  select('a');
  await context.libraryDelete();
  assert.deepEqual(requests[1], ['a'], 'the single-file view must only delete that file');
  checks++;
}

(async () => {
  await checkLibrarySelection();
  const {context, nodes} = fixture();
  vm.runInContext(actualFunction('drawLocked'), context);
  await context.drawLocked({ready: true, owner: true});
  assert.equal(nodes.app.inert, true); assert.equal(context.signInDrawn, true); checks++;
  console.log(JSON.stringify({scripts: scripts.length, combined_parse: true, behavior_checks: checks, browser: false}));
})().catch(error => {console.error(error); process.exitCode = 1;});
