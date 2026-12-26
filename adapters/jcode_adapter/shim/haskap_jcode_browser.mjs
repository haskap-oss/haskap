// adapters/jcode_adapter/shim/haskap_jcode_browser.mjs
// Purpose: The `browser` command jcode's browser tool runs, for the browser Haskap runs for the
//   run (harness.runtime.browser_relay). Upstream that command is Browser Agent Bridge
//   (1jehuang/firefox-agent-bridge), which reaches an extension in the person's own browser. Here
//   the extension's own two scripts, unchanged and pinned (install.data: background.js and
//   content.js), do the same work in Haskap's browser: this file gives them the parts of the
//   browser's extension interface they use, each made of DevTools commands to the relay
//   (HASKAP_BROWSER_CDP), and does what the bridge's own command and native host do (its command
//   line, a window of its own for each jcode session, files read for an upload, screenshots saved).
//   So every action and its result are the bridge's own: pages read as annotated text, clicks,
//   forms, forks, parallel tabs, scouting, batches.
//   For a task that asks for the person's own browser (HASKAP_BROWSER_MINE), each action goes to
//   Haskap's sender on this computer instead (person_browser.py), which asks the person and does it
//   through the bridge they set up themselves; the sessions stay here.
// Used by: jcode, as $JCODE_HOME/browser/browser (runner.write_browser);
//   tests/entries/test_jcode_browser.py.
//
// The command line (rust-cli/src/cli.rs there):
//   browser <action> [json | @file]        one action; its result as JSON on stdout
//   browser session start <name> [--bind-window] | session stop <name> | session list
// One process of it (`--bridge`) stays for the run: the extension's scripts and the browser's
// connection live there, and every other one speaks to it over a Unix socket, a JSON object a line.

import {spawn} from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import process from 'node:process';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';

import {send} from './haskap_send.mjs';

const RUNTIME = process.env.XDG_RUNTIME_DIR || '/tmp';
const BRIDGE = path.join(RUNTIME, 'haskap-jcode-browser.sock');
// The bridge's own scripts (HASKAP_BRIDGE_DIR: the pinned installation's folder).
const SOURCE = process.env.HASKAP_BRIDGE_DIR || '';
const MINE = Boolean(process.env.HASKAP_BROWSER_MINE);
const WORLD = 'browser-agent-bridge';
// How long one action may take (the bridge's own host: FAB_REQUEST_TIMEOUT_MS), and how long a
// navigation is waited for before the action's own wait for the page begins.
const TIMEOUT_MS = 30000;
const COMMIT_MS = 2000;
const START_MS = 9000;
// (Each tab is a window of the headless browser's own, so none waits behind another.)
const VIEW = {newWindow: true, width: 1280, height: 800};
const NO_VAULT = 'autoLogin fills a login from a Bitwarden vault, and Haskap gives jcode none: '
  + 'ask the person to sign in, or use the ask tool for what you need';

// ---------------------------------------------------------------------- the browser's connection

// One DevTools connection: commands answered by promises, events handed to ``onEvent``.
class Cdp {
  constructor(socket) {
    this.socket = socket;
    this.next = 0;
    this.waiting = new Map();
    this.onEvent = () => {};
    this.closed = false;
    socket.addEventListener('message', (e) => this.read(e.data));
    socket.addEventListener('close', () => this.end());
  }

  // Returns: A connection to the relay's browser.
  static async open() {
    const at = process.env.HASKAP_BROWSER_CDP;
    if (!at) throw new Error('this run has no browser');
    const version = await (await fetch(`${at}/json/version`)).json();
    const socket = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((done, failed) => {
      socket.addEventListener('open', done, {once: true});
      socket.addEventListener('error', () => failed(new Error('the browser did not answer')), {once: true});
    });
    const cdp = new Cdp(socket);
    cdp.userAgent = String(version['User-Agent'] || 'Chrome/');
    return cdp;
  }

  // One message from the browser.
  read(data) {
    const msg = JSON.parse(data);
    if (msg.id === undefined) { this.onEvent(msg.method, msg.params || {}, msg.sessionId || ''); return; }
    const w = this.waiting.get(msg.id);
    this.waiting.delete(msg.id);
    if (!w) return;
    if (msg.error) w.failed(new Error(msg.error.message || 'the browser refused it'));
    else w.done(msg.result || {});
  }

  // Returns: The answer to ``method``. Errors: what the browser, or Haskap's relay, refused.
  send(method, params = {}, sessionId = '') {
    if (this.closed) return Promise.reject(new Error('the browser is closed'));
    this.next += 1;
    const id = this.next;
    return new Promise((done, failed) => {
      this.waiting.set(id, {done, failed});
      this.socket.send(JSON.stringify({id, method, params, ...(sessionId ? {sessionId} : {})}));
    });
  }

  // The connection ended: nothing more is answered.
  end() {
    this.closed = true;
    for (const w of this.waiting.values()) w.failed(new Error('the browser is closed'));
    this.waiting.clear();
    this.onEvent('closed', {}, '');
  }
}

// ---------------------------------------------------------------------- the extension interface

// One extension event (tabs.onUpdated): its listeners, called in order.
class Event {
  constructor() { this.listeners = new Set(); }
  addListener(f) { this.listeners.add(f); }
  removeListener(f) { this.listeners.delete(f); }
  fire(...args) { for (const f of [...this.listeners]) f(...args); }
}

// The browser as the extension sees it: tabs and windows with numbers, frames, messages to the
// content script. A window is this object's own (a headless browser shows none): the tabs of one
// jcode session, one of them active.
class Browser {
  constructor(cdp, contentScript) {
    this.cdp = cdp;
    this.contentScript = contentScript;
    this.tabs = new Map();
    this.windows = new Map();
    this.byTarget = new Map();
    this.bySession = new Map();
    this.adopting = new Map();
    this.downloads = new Map();
    this.focused = null;
    this.numbers = 0;
    this.on = {updated: new Event(), activated: new Event(), removed: new Event(), focus: new Event()};
    cdp.onEvent = (method, params, sid) => this.event(method, params, sid);
  }

  // Follows the browser's tabs (a page a click opens) and downloads.
  async start() {
    await this.cdp.send('Target.setDiscoverTargets', {discover: true});
    await this.cdp.send('Browser.setDownloadBehavior', {behavior: 'allow', eventsEnabled: true});
  }

  // Returns: The next number, for a tab, a window or a frame.
  number() { this.numbers += 1; return this.numbers; }

  // One event of the browser.
  event(method, p, sid) {
    const tab = this.bySession.get(sid);
    if (method === 'Target.targetCreated') {
      const info = p.targetInfo || {};
      // (A page one of its tabs opened: in that tab's window, in front.)
      const opener = this.byTarget.get(info.openerId);
      if (info.type === 'page' && opener && !this.byTarget.has(info.targetId)) {
        this.adopt(info.targetId, opener.windowId, info.browserContextId, true).catch(() => {});
      }
    } else if (method === 'Target.targetDestroyed') {
      const gone = this.byTarget.get(p.targetId);
      if (gone) this.forget(gone);
    } else if (method === 'Target.attachedToTarget' && tab && (p.targetInfo || {}).type === 'iframe') {
      // A frame of another site, in a process of its own: a session of its own.
      this.bySession.set(p.sessionId, tab);
      tab.sessions.set(p.sessionId, p.targetInfo.targetId);
      this.prepare(p.sessionId).catch(() => {});
    } else if (method === 'Target.detachedFromTarget') {
      const owner = this.bySession.get(p.sessionId);
      if (owner) { owner.sessions.delete(p.sessionId); this.bySession.delete(p.sessionId); }
      if (owner) for (const [k, c] of owner.mains) if (c.sid === p.sessionId) owner.mains.delete(k);
    } else if (method === 'Runtime.executionContextCreated' && tab) {
      const c = p.context || {};
      const aux = c.auxData || {};
      if (aux.isDefault && aux.frameId) tab.mains.set(aux.frameId, {sid, id: c.id});
    } else if (method === 'Page.frameStartedLoading' && tab && p.frameId === tab.targetId) {
      this.status(tab, 'loading');
    } else if (method === 'Page.loadEventFired' && tab && sid === tab.sid) {
      this.status(tab, 'complete');
    } else if (method === 'Page.navigatedWithinDocument' && tab && p.frameId === tab.targetId) {
      this.status(tab, 'complete');
    } else if (method === 'Page.javascriptDialogOpening' && tab) {
      // No one is there to answer it: said yes where it only tells, no where it asks.
      const accept = p.type === 'alert' || p.type === 'beforeunload';
      this.cdp.send('Page.handleJavaScriptDialog', {accept}, sid).catch(() => {});
    } else if (method === 'Browser.downloadWillBegin') {
      // (Kept under its download's own id, in the folder this run may read.)
      const at = process.env.HASKAP_BROWSER_DOWNLOADS;
      this.downloads.set(p.guid, {id: this.number(), url: p.url, name: p.suggestedFilename,
        filename: at ? path.join(at, p.guid) : p.suggestedFilename,
        state: 'in_progress', bytesReceived: 0, totalBytes: -1, startTime: new Date().toISOString(), exists: true});
    } else if (method === 'Browser.downloadProgress') {
      const d = this.downloads.get(p.guid);
      if (d) {
        Object.assign(d, {bytesReceived: p.receivedBytes || 0, totalBytes: p.totalBytes || -1,
          state: {completed: 'complete', canceled: 'interrupted'}[p.state] || 'in_progress'});
      }
    } else if (method === 'closed') {
      process.exit(0);
    }
  }

  // A tab's loading state, told to the extension's listeners; kept back while the call that
  // started the load has not returned (its listener is added after).
  status(tab, status) {
    tab.status = status;
    if (tab.held) { tab.kept = status; return; }
    this.on.updated.fire(tab.id, {status}, tab);
  }

  // Returns: ``tab`` as ``shown``, the answer to a call that may have started a load; its kept
  // state goes once the extension's code after that call has run.
  async answered(tab) {
    try { return await this.shown(tab); } finally { this.release(tab); }
  }

  // Lets a tab's kept state go.
  release(tab) {
    setTimeout(() => {
      tab.held = false;
      if (tab.kept) { const s = tab.kept; tab.kept = ''; this.on.updated.fire(tab.id, {status: s}, tab); }
    }, 0);
  }

  // Makes one session of a page or frame ready: its events, its frames of other sites, and its
  // page told it is in front (two tabs work at once and neither waits for the other).
  async prepare(sid) {
    await Promise.all([
      this.cdp.send('Page.enable', {}, sid),
      this.cdp.send('Runtime.enable', {}, sid),
      this.cdp.send('Target.setAutoAttach', {autoAttach: true, waitForDebuggerOnStart: false, flatten: true}, sid),
      this.cdp.send('Emulation.setFocusEmulationEnabled', {enabled: true}, sid).catch(() => {}),
    ]);
  }

  // Returns: The tab of the page ``targetId``, in window ``windowId``, made ready (once).
  adopt(targetId, windowId, context, active) {
    if (!this.adopting.has(targetId)) this.adopting.set(targetId, this.adoptNow(targetId, windowId, context, active));
    return this.adopting.get(targetId);
  }

  async adoptNow(targetId, windowId, context, active) {
    const tab = {id: this.number(), targetId, windowId, context, active: false, status: 'complete',
      sessions: new Map(), mains: new Map(), frames: new Map([[targetId, 0]]), held: false, kept: '', error: ''};
    this.tabs.set(tab.id, tab);
    this.byTarget.set(targetId, tab);
    const {sessionId} = await this.cdp.send('Target.attachToTarget', {targetId, flatten: true});
    tab.sid = sessionId;
    this.bySession.set(sessionId, tab);
    tab.sessions.set(sessionId, targetId);
    await this.prepare(sessionId);
    if (active) this.activate(tab);
    return tab;
  }

  // Makes a tab its window's active one.
  activate(tab) {
    for (const t of this.tabs.values()) if (t.windowId === tab.windowId) t.active = t === tab;
    this.on.activated.fire({tabId: tab.id, windowId: tab.windowId});
  }

  // A tab that is closed: its window's next one is active, and a window with none is gone.
  forget(tab) {
    if (!this.tabs.delete(tab.id)) return;
    this.byTarget.delete(tab.targetId);
    for (const sid of tab.sessions.keys()) this.bySession.delete(sid);
    this.on.removed.fire(tab.id, {windowId: tab.windowId, isWindowClosing: false});
    const left = [...this.tabs.values()].filter((t) => t.windowId === tab.windowId);
    if (!left.length) this.windows.delete(tab.windowId);
    else if (tab.active) this.activate(left[left.length - 1]);
  }

  // Returns: The tab numbered ``id``. Errors: as the browser says it.
  tab(id) {
    const tab = this.tabs.get(id);
    if (!tab) throw new Error(`No tab with id: ${id}.`);
    return tab;
  }

  // Returns: ``tab`` as the extension is given it, its address and title as they are now.
  async shown(tab) {
    const {targetInfo} = await this.cdp.send('Target.getTargetInfo', {targetId: tab.targetId});
    const index = [...this.tabs.values()].filter((t) => t.windowId === tab.windowId).indexOf(tab);
    return {id: tab.id, windowId: tab.windowId, url: targetInfo.url, title: targetInfo.title,
      active: tab.active, index, status: tab.status, incognito: Boolean((this.windows.get(tab.windowId) || {}).incognito)};
  }

  // Loads ``url`` in ``tab``. Returns: once the page answers, or after COMMIT_MS (the action's own
  // wait goes on); its state is kept back until ``answered``. Errors: why it could not be
  // opened, as Haskap or the browser says it.
  async load(tab, url) {
    tab.held = true;
    tab.error = '';
    tab.status = 'loading';
    let late = false;
    const going = this.cdp.send('Page.navigate', {url}, tab.sid).then(({errorText, loaderId}) => {
      // (A download is no page: the tab stays where it is.)
      if (errorText === 'net::ERR_ABORTED' || (!errorText && !loaderId)) this.status(tab, 'complete');
      else if (errorText) throw new Error(`the page could not be opened: ${errorText}${/BLOCKED_BY_CLIENT/.test(errorText) ? ' (Haskap opens public pages only, within the run\'s page limit)' : ''}`);
    }).catch((e) => {
      if (!late) throw e;
      tab.error = e.message;
      this.status(tab, 'complete');
    });
    try {
      await Promise.race([going, new Promise((done) => { setTimeout(done, COMMIT_MS); })]);
    } catch (e) {
      this.release(tab);
      throw e;
    } finally {
      late = true;
    }
  }

  // Returns: A new tab in window ``windowId``, at ``url``.
  async open(url, windowId, active) {
    const win = this.windows.get(windowId);
    const blank = !url || url === 'about:blank';
    const {targetId} = await this.cdp.send('Target.createTarget', {url: 'about:blank', ...VIEW,
      ...(win.context ? {browserContextId: win.context} : {})});
    const tab = await this.adopt(targetId, windowId, win.context, active);
    if (!blank) {
      try {
        await this.load(tab, url);
      } catch (e) {
        await this.close(tab).catch(() => {});
        throw e;
      }
    }
    return tab;
  }

  // Closes a tab.
  async close(tab) {
    await this.cdp.send('Target.closeTarget', {targetId: tab.targetId});
    this.forget(tab);
  }

  // Returns: A new window (``incognito``: with cookies and storage of its own) and its one tab.
  async window(url, incognito, focused) {
    const id = this.number();
    const context = incognito ? (await this.cdp.send('Target.createBrowserContext', {})).browserContextId : '';
    this.windows.set(id, {id, context, incognito: Boolean(incognito)});
    if (focused || this.focused === null) { this.focused = id; this.on.focus.fire(id); }
    try {
      return {id, tab: await this.open(url, id, true)};
    } catch (e) {
      this.windows.delete(id);
      throw e;
    }
  }

  // Returns: The window worked in now, made when there is none.
  async current() {
    if (this.windows.has(this.focused)) return this.focused;
    this.focused = this.windows.size ? [...this.windows.keys()].pop() : null;
    return this.focused ?? (await this.window('about:blank', false, true)).id;
  }

  // Returns: The page's frames: [{frameId (0: the page itself), parentFrameId, url, key, sid}].
  async frames(tab) {
    const found = [];
    const walk = (node, sid, above) => {
      const f = node.frame;
      if (!tab.frames.has(f.id)) tab.frames.set(f.id, this.number());
      const id = tab.frames.get(f.id);
      found.push({frameId: id, parentFrameId: above, url: f.url + (f.urlFragment || ''), key: f.id, sid});
      for (const c of node.childFrames || []) walk(c, sid, id);
    };
    for (const sid of [...tab.sessions.keys()]) {
      try {
        const {frameTree} = await this.cdp.send('Page.getFrameTree', {}, sid);
        walk(frameTree, sid, sid === tab.sid ? -1 : (tab.frames.get(frameTree.frame.parentId) ?? 0));
      } catch { /* the frame is gone */ }
    }
    return found;
  }

  // Returns: One frame of ``tab``.
  async frame(tab, frameId) {
    if (!frameId) return {frameId: 0, key: tab.targetId, sid: tab.sid};
    const f = (await this.frames(tab)).find((x) => x.frameId === frameId);
    if (!f) throw new Error(`No frame with id ${frameId} in tab with id ${tab.id}.`);
    return f;
  }

  // Returns: What ``expression`` gives in one frame, in the context ``contextId`` ("": the page's).
  async evaluate(sid, expression, contextId) {
    const got = await this.cdp.send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true,
      userGesture: true, allowUnsafeEvalBlockedByCSP: true, ...(contextId ? {contextId} : {})}, sid);
    if (got.exceptionDetails) {
      const d = got.exceptionDetails;
      throw new Error((d.exception && (d.exception.description || d.exception.value)) || d.text);
    }
    return (got.result || {}).value;
  }

  // Returns: The answer of the extension's content script in frame ``frameId`` to ``message``. The
  // script is in a world of its own beside the page's, put there the first time it is needed.
  async message(tabId, message, options) {
    const tab = this.tab(tabId);
    if (tab.error) throw new Error(tab.error);
    for (let again = 0; ; again += 1) {
      const f = await this.frame(tab, (options && options.frameId) || 0);
      try {
        const {executionContextId: at} = await this.cdp.send('Page.createIsolatedWorld',
          {frameId: f.key, worldName: WORLD}, f.sid);
        if (!await this.evaluate(f.sid, 'Boolean(globalThis.__bridgeAsk)', at)) {
          await this.evaluate(f.sid, `(${ready})()`, at);
          await this.evaluate(f.sid, `(${listen})()`, at);
          await this.evaluate(f.sid, `${this.contentScript}\n;0`, at);
        }
        return await this.evaluate(f.sid, `globalThis.__bridgeAsk(${JSON.stringify(message)})`, at);
      } catch (e) {
        const moved = /context|world|navigated|Inspected target/i.test(e.message);
        // (Asked again only when nothing was done yet: a page that was read, not acted on.)
        if (!moved || again >= 3 || !/^(get|detect|preexplore|waitFor)/.test(message.action)) {
          throw moved ? new Error('The page changed before it answered') : e;
        }
        await new Promise((done) => { setTimeout(done, 200); });
      }
    }
  }

  // Returns: The extension's own ``browser`` object, with what its background script uses.
  api(port, manifest) {
    const plain = (f) => (...args) => Promise.resolve(f(...args));
    const saved = {};
    const ui = {setBadgeText() {}, setBadgeBackgroundColor() {}, setTitle() {}};
    return {
      runtime: {
        connectNative: () => port,
        getManifest: () => manifest,
        getURL: (p) => p,
        reload: () => {},
        sendMessage: plain(() => undefined),
        onMessage: new Event(),
        onStartup: new Event(),
      },
      action: ui,
      alarms: {create() {}, onAlarm: new Event()},
      storage: {local: {
        get: plain((k) => (k in saved ? {[k]: saved[k]} : {})),
        set: plain((v) => { Object.assign(saved, v); }),
      }},
      windows: {
        onFocusChanged: this.on.focus,
        getAll: plain(() => [...this.windows.values()].map((w) => ({id: w.id, focused: w.id === this.focused,
          incognito: w.incognito}))),
        create: async ({url, incognito, focused}) => {
          const w = await this.window(url, incognito, focused !== false);
          return {id: w.id, tabs: [await this.answered(w.tab)]};
        },
        update: plain((id, {focused}) => { if (focused) { this.focused = id; this.on.focus.fire(id); } }),
      },
      tabs: {
        onUpdated: this.on.updated,
        onActivated: this.on.activated,
        onRemoved: this.on.removed,
        get: async (id) => this.shown(this.tab(id)),
        query: async ({active, windowId, currentWindow} = {}) => {
          const at = currentWindow ? await this.current() : windowId;
          return Promise.all([...this.tabs.values()].filter((t) => (at === undefined || t.windowId === at)
            && (active === undefined || t.active === active)).map((t) => this.shown(t)));
        },
        create: async ({url, active, windowId}) => {
          const at = windowId ?? await this.current();
          if (!this.windows.has(at)) throw new Error(`No window with id: ${at}.`);
          return this.answered(await this.open(url, at, active !== false));
        },
        update: async (id, {url, active}) => {
          const tab = this.tab(id);
          if (active) this.activate(tab);
          if (url) await this.load(tab, url);
          return this.answered(tab);
        },
        remove: async (id) => this.close(this.tab(id)),
        // (A copy opens the same address with the same session storage, as the browser's own does,
        // and is given once it has loaded.)
        duplicate: async (id) => {
          const from = this.tab(id);
          const {url} = await this.shown(from);
          const kept = await this.evaluate(from.sid, 'JSON.stringify({...sessionStorage})').catch(() => '');
          const {targetId} = await this.cdp.send('Target.createTarget', {url: 'about:blank', ...VIEW,
            ...(from.context ? {browserContextId: from.context} : {})});
          const tab = await this.adopt(targetId, from.windowId, from.context, true);
          if (url && url !== 'about:blank') {
            const put = kept && kept !== '{}' ? await this.cdp.send('Page.addScriptToEvaluateOnNewDocument', {
              source: `if (location.origin === ${JSON.stringify(new URL(url).origin)}) for (const [k, v] of `
                + `Object.entries(${kept})) sessionStorage.setItem(k, v);`}, tab.sid) : null;
            await this.load(tab, url);
            await until(() => tab.status === 'complete', TIMEOUT_MS / 2);
            if (put) await this.cdp.send('Page.removeScriptToEvaluateOnNewDocument', put, tab.sid);
          }
          return this.answered(tab);
        },
        sendMessage: (id, message, options) => this.message(id, message, options),
        captureTab: async (id) => {
          const {data} = await this.cdp.send('Page.captureScreenshot', {format: 'png'}, this.tab(id).sid);
          return `data:image/png;base64,${data}`;
        },
      },
      scripting: {
        // (Its files are in the content script's world already: message() puts them there.)
        executeScript: async ({target, func, args}) => {
          const tab = this.tab(target.tabId);
          const [frameId] = target.frameIds || [0];
          if (!func) return [{frameId}];
          const f = await this.frame(tab, frameId);
          const main = frameId ? tab.mains.get(f.key) : null;
          if (frameId && !main) throw new Error(`Frame ${frameId} has no page to run it in`);
          return [{frameId, result: await this.evaluate(main ? main.sid : f.sid,
            `(${func})(...${JSON.stringify(args || [])})`, main ? main.id : 0)}];
        },
      },
      webNavigation: {
        getAllFrames: async ({tabId}) => (await this.frames(this.tab(tabId)))
          .map(({frameId, parentFrameId, url}) => ({frameId, parentFrameId, url})),
      },
      downloads: {
        search: plain(({limit, filenameRegex}) => [...this.downloads.values()].reverse()
          .filter((d) => !filenameRegex || new RegExp(filenameRegex).test(d.name)).slice(0, limit || 10)),
      },
    };
  }
}

// Runs in a page's frame, in the content script's world: waits until the page is read (at most
// five seconds), as an extension's script is given it.
function ready() {
  if (document.readyState !== 'loading') return true;
  return new Promise((done) => {
    document.addEventListener('DOMContentLoaded', () => done(true), {once: true});
    setTimeout(() => done(true), 5000);
  });
}

// Runs in a page's frame, in the content script's world: the part of the extension interface the
// content script uses (it is sent messages and answers them).
function listen() {
  const listeners = [];
  globalThis.browser = {runtime: {onMessage: {addListener: (f) => listeners.push(f)}}};
  globalThis.__bridgeAsk = (message) => new Promise((done, failed) => {
    for (const f of listeners) if (f(message, {}, (v) => done(v)) === true) return;
    failed(new Error('Could not establish connection. Receiving end does not exist.'));
  });
}

// Returns: once ``test`` is true, or after ``ms``.
async function until(test, ms) {
  const end = Date.now() + ms;
  while (!test() && Date.now() < end) await new Promise((done) => { setTimeout(done, 50); });
}

// ------------------------------------------------------------------------- the bridge's own host

// The actions that work on a tab, given their session's (rust-cli/src/bin/host.rs,
// action_needs_tab), and those given its window.
const ON_TAB = new Set(['navigate', 'click', 'type', 'fillForm', 'getContent', 'getInteractables', 'preexplore',
  'screenshot', 'scroll', 'evaluate', 'waitFor', 'tryUntil', 'uploadFile', 'dropFile', 'getAuthContext',
  'requestAuth', 'secureAutoFill', 'listFrames']);
const IN_WINDOW = new Set(['listTabs', 'newSession', 'getActiveTab', 'navigate']);
const MOVES = new Set(['navigate', 'newSession', 'newWindow', 'setActiveTab']);
const TYPES = {zip: 'application/zip', json: 'application/json', js: 'application/javascript', html: 'text/html',
  htm: 'text/html', css: 'text/css', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif',
  svg: 'image/svg+xml', pdf: 'application/pdf', txt: 'text/plain', csv: 'text/csv', webp: 'image/webp',
  ico: 'image/x-icon', doc: 'application/msword', mp4: 'video/mp4', mov: 'video/quicktime', webm: 'video/webm',
  mp3: 'audio/mpeg', wav: 'audio/wav', ogg: 'audio/ogg', tex: 'application/x-tex',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'};

// Returns: A file as the extension takes one (its name, type and bytes).
function readFile(name) {
  let data;
  try { data = fs.readFileSync(name); } catch (e) { throw new Error(`Failed to read file '${name}': ${e.message}`); }
  return {name: path.basename(name), data: data.toString('base64'),
    type: TYPES[path.extname(name).slice(1).toLowerCase()] || 'application/octet-stream'};
}

// Returns: ``params`` of an upload, a drop or a form with each file it names read.
function withFiles(action, params) {
  const named = params.path || params.filePath;
  if ((action === 'uploadFile' || action === 'dropFile') && !params.file) {
    if (!named) throw new Error(`${action} requires 'path' param`);
    const {path: _p, filePath: _f, ...rest} = params;
    return {...rest, selector: params.selector
      || (action === 'uploadFile' ? 'input[type="file"]' : '[contenteditable="true"]'), file: readFile(named)};
  }
  if (action === 'fillForm' && Array.isArray(params.fields)) {
    return {...params, fields: params.fields.map((f) => {
      if (!f || !f.filePath) return f;
      const {filePath, ...rest} = f;
      return {...rest, file: readFile(filePath)};
    })};
  }
  return params;
}

// Returns: What does an action in the person's own browser ({ask}), as ``ownExtension`` does one here.
function personsBrowser() {
  return {downloads: null, ask: async (action, params) => {
    const got = await send('jcode-browser', {action, params});
    try { return JSON.parse(got.text); } catch { return {ok: false, error: got.text || 'nothing was done'}; }
  }};
}

// Runs the extension's background script on Haskap's browser.
// Returns: {ask (action, params, profile -> the extension's answer), downloads (the browser's)}.
async function ownExtension() {
  const cdp = await Cdp.open();
  const browser = new Browser(cdp, fs.readFileSync(path.join(SOURCE, 'content.js'), 'utf8'));
  await browser.start();
  const manifest = JSON.parse(fs.readFileSync(path.join(SOURCE, 'manifest.json'), 'utf8'));
  const waiting = new Map();
  const toExtension = new Event();
  const port = {onMessage: toExtension, onDisconnect: new Event(), postMessage: (m) => {
    const done = waiting.get(m.id);
    waiting.delete(m.id);
    if (done) done(m);
  }};
  const context = vm.createContext({browser: browser.api(port, manifest), console: {log() {}, warn() {}, error() {}},
    navigator: {userAgent: cdp.userAgent}, setTimeout, clearTimeout, setInterval, clearInterval, URL, performance});
  vm.runInContext(fs.readFileSync(path.join(SOURCE, 'background.js'), 'utf8'), context, {filename: 'background.js'});
  let count = 0;

  // Returns: The extension's answer to one action.
  const ask = (action, params, profile) => new Promise((done) => {
    count += 1;
    const id = `req_${count}`;
    const timer = setTimeout(() => {
      waiting.delete(id);
      done({ok: false, error: 'Request timed out'});
    }, Number(process.env.FAB_REQUEST_TIMEOUT_MS) || TIMEOUT_MS);
    waiting.set(id, (m) => { clearTimeout(timer); const {id: _id, ...rest} = m; done(rest); });
    toExtension.fire({id, action, params, ...(profile ? {profile} : {})});
  });
  return {ask, downloads: browser.downloads};
}

// Answers the actions sent to it over BRIDGE, for as long as the run lasts.
async function bridge() {
  const {ask, downloads} = MINE ? personsBrowser() : await ownExtension();

  // Returns: The answer to one request of ``session``, its tab and window put in as the bridge's
  // host does, and kept for its next one.
  const answer = async (session, request) => {
    const {action} = request;
    let params = request.params && typeof request.params === 'object' ? {...request.params} : {};
    if (typeof action !== 'string') return {ok: false, error: 'Missing action'};
    if (action === 'configureAuth') return {ok: false, error: 'configureAuth is not supported by this host build.'};
    if (!MINE && (action === 'autoLogin' || action === 'vaultStatus' || action === 'vaultSync')) return {ok: false, error: NO_VAULT};
    if (ON_TAB.has(action) && !Number.isInteger(params.tabId)) {
      if (session.tab) params.tabId = session.tab;
      else if (session.window) params.windowId = session.window;
    }
    if (IN_WINDOW.has(action) && !Number.isInteger(params.windowId) && session.window) params.windowId = session.window;
    if (params.fork && session.forks.has(params.fork)) params.tabId = session.forks.get(params.fork);
    try {
      params = withFiles(action, params);
    } catch (e) {
      return {ok: false, error: e.message};
    }
    const got = await ask(action, params, request.profile);
    const r = got.ok && got.result;
    if (r && MOVES.has(action)) {
      if (Number.isInteger(r.tabId)) session.tab = r.tabId;
      if (Number.isInteger(r.windowId)) session.window = r.windowId;
    }
    if (r && downloads && action === 'listDownloads') {
      const names = new Map([...downloads.values()].map((d) => [d.id, d.name]));
      for (const d of r.downloads) d.name = names.get(d.id);
    }
    if (r && action === 'fork') for (const f of r.forks || []) session.forks.set(f.name, f.tabId);
    if (r && action === 'killFork') session.forks.delete(r.fork);
    return got;
  };

  serve(BRIDGE, () => ({tab: 0, window: 0, forks: new Map()}), answer);
}

// Answers each line sent to the Unix socket ``at`` in turn, one state a connection.
function serve(at, state, answer) {
  fs.rmSync(at, {force: true});
  const server = net.createServer((conn) => {
    const mine = state();
    let turn = Promise.resolve();
    lines(conn, (doc) => {
      turn = turn.then(() => answer(mine, doc)).catch((e) => ({ok: false, error: e.message}))
        .then((out) => { if (!conn.destroyed) conn.write(`${JSON.stringify(out)}\n`); });
    });
    conn.on('error', () => {});
  });
  server.listen(at, () => fs.chmodSync(at, 0o600));
  server.on('error', () => process.exit(1));
  return server;
}

// Calls ``each`` with every JSON object ``conn`` sends, one a line.
function lines(conn, each) {
  const parts = [];
  conn.on('data', (chunk) => {
    let from = 0;
    for (let at = chunk.indexOf(10); at >= 0; at = chunk.indexOf(10, from)) {
      parts.push(chunk.subarray(from, at));
      const line = Buffer.concat(parts.splice(0)).toString('utf8').trim();
      from = at + 1;
      if (!line) continue;
      try { each(JSON.parse(line)); } catch { each({}); }
    }
    if (from < chunk.length) parts.push(chunk.subarray(from));
  });
}

// ---------------------------------------------------------------------------- the command line

// Returns: An open connection to the Unix socket ``at``.
function connect(at) {
  return new Promise((done, failed) => {
    const conn = net.connect(at);
    conn.once('connect', () => done(conn));
    conn.once('error', failed);
  });
}

// Returns: A connection to the run's bridge, started by the first that needs it.
async function toBridge() {
  try { return await connect(BRIDGE); } catch { /* not started yet */ }
  // (Two that start at once: the lock's owner starts it, the other waits for its socket.)
  const lock = `${BRIDGE}.lock`;
  let mine = false;
  try {
    if (Date.now() - fs.statSync(lock).mtimeMs > START_MS) fs.rmdirSync(lock);
  } catch { /* none is there */ }
  try { fs.mkdirSync(lock); mine = true; } catch { /* another starts it */ }
  try {
    if (mine) {
      spawn(process.execPath, [fileURLToPath(import.meta.url), '--bridge'],
        {detached: true, stdio: 'ignore'}).unref();
    }
    for (const end = Date.now() + START_MS; Date.now() < end;) {
      await new Promise((done) => { setTimeout(done, 100); });
      try { return await connect(BRIDGE); } catch { /* not yet */ }
    }
  } finally {
    if (mine) fs.rmSync(lock, {recursive: true, force: true});
  }
  throw new Error('The browser did not start for this run');
}

// Returns: The answer to one request on ``conn``.
function once(conn, request) {
  return new Promise((done, failed) => {
    lines(conn, done);
    conn.once('close', () => failed(new Error('Session closed connection')));
    conn.write(`${JSON.stringify(request)}\n`);
  });
}

// Returns: The files of jcode session ``name``, where jcode looks for them
// (crates/jcode-base/src/browser_session.rs).
function sessionFiles(name) {
  if (!/^[A-Za-z0-9._-]{1,200}$/.test(name || '')) throw new Error('a session has a name of letters, digits, - and _');
  return {sock: path.join(RUNTIME, `browser-session-${name}.sock`), pid: path.join(RUNTIME, `browser-session-${name}.pid`)};
}

// Returns: Whether session ``name`` is running.
function running(name) {
  try {
    process.kill(Number(fs.readFileSync(sessionFiles(name).pid, 'utf8').trim()), 0);
    return true;
  } catch {
    return false;
  }
}

// One jcode session: a connection to the bridge kept open, with a window of its own, every action
// of that session sent through it.
async function session(name, bindWindow) {
  const files = sessionFiles(name);
  if (running(name)) throw new Error(`Session '${name}' is already running`);
  const conn = await toBridge();
  const waiting = [];
  lines(conn, (doc) => waiting.shift()?.(doc));
  const ask = (request) => new Promise((done) => {
    waiting.push(done);
    conn.write(`${JSON.stringify(request)}\n`);
  });
  const end = () => {
    fs.rmSync(files.sock, {force: true});
    fs.rmSync(files.pid, {force: true});
    process.exit(0);
  };
  conn.on('close', end);
  process.on('SIGTERM', end);
  process.on('SIGINT', end);
  let windowId = null;
  if (bindWindow) {
    const got = await ask({action: 'newSession', params: {window: true, focus: false, url: 'about:blank', returnContent: false}});
    if (!got.ok) throw new Error(got.error);
    windowId = got.result.windowId;
  }
  const server = serve(files.sock, () => null, (_none, request) => ask(request));
  await new Promise((done) => { server.on('listening', done); });
  fs.writeFileSync(files.pid, String(process.pid));
  console.log(JSON.stringify({ready: true, session: name, socket: files.sock, pid: process.pid, windowId}));
}

// Runs one action and prints its result, as the bridge's command does.
async function act(action, raw) {
  let params = {};
  if (raw) {
    const text = raw.startsWith('@') ? fs.readFileSync(raw.slice(1), 'utf8') : raw;
    try { params = JSON.parse(text); } catch (e) { throw new Error(`Invalid JSON params: ${e.message}`); }
  }
  // (Read here, where the command runs: a file it names is named from its own folder.)
  params = withFiles(action, params);
  const name = process.env.BROWSER_SESSION;
  const conn = name && running(name) ? await connect(sessionFiles(name).sock) : await toBridge();
  const got = await once(conn, {action, params});
  conn.destroy();
  if (!got.ok) throw new Error(got.error || 'Unknown error');
  if (action === 'screenshot' && got.result && got.result.dataUrl) {
    const saved = params.filename || `/tmp/firefox-screenshot-${Date.now()}.png`;
    fs.writeFileSync(saved, Buffer.from(got.result.dataUrl.replace(/^data:image\/png;base64,/, ''), 'base64'));
    console.log(JSON.stringify({saved, tabId: got.result.tabId}));
    return;
  }
  if (got.result !== undefined) console.log(JSON.stringify(got.result, null, 2));
}

const HELP = `Browser Agent Bridge commands, on ${MINE ? 'the person\'s own browser' : 'the browser Haskap runs for this run'}.
  browser <action> [json | @file]
  browser session start <name> [--bind-window]
  browser session stop <name>
  browser session list
Actions: ping, listTabs, newSession, newWindow, setActiveTab, switchTab, getActiveTab, navigate, listFrames,
getContent, getInteractables, preexplore, screenshot, click, type, fillForm, waitFor, scroll, evaluate, uploadFile,
dropFile, listDownloads, fork, listForks, killFork, parallel, tryUntil, scout, batch, getAuthContext.`;

// The command, by its first words.
async function main(argv) {
  const [first, second, third, ...rest] = argv;
  if (first === '--bridge') return bridge();
  if (first === undefined || ['help', '--help', '-h', 'docs'].includes(first)
    || (first === 'session' && (second === undefined || [second, third, ...rest].includes('--help')))) {
    console.log(HELP);
    return undefined;
  }
  if (first === '--version' || first === '-v') {
    console.log(JSON.parse(fs.readFileSync(path.join(SOURCE, 'manifest.json'), 'utf8')).version);
    return undefined;
  }
  if (first === 'session' && second === 'start') {
    const words = [third, ...rest];
    return session(words.find((w) => !w.startsWith('--')), words.includes('--bind-window'));
  }
  if (first === 'session' && second === 'stop') {
    if (running(third)) process.kill(Number(fs.readFileSync(sessionFiles(third).pid, 'utf8').trim()), 'SIGTERM');
    return undefined;
  }
  if (first === 'session') {
    const names = fs.readdirSync(RUNTIME).map((f) => /^browser-session-(.+)\.pid$/.exec(f)?.[1]).filter(Boolean);
    console.log(names.map((n) => `${n}  ${running(n) ? 'running' : 'dead'}`).join('\n') || 'No active browser sessions');
    return undefined;
  }
  return act(first, second);
}

main(process.argv.slice(2)).catch((e) => {
  console.error(`Error: ${e.message}`);
  process.exit(1);
});
