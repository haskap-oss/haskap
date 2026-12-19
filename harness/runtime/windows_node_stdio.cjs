// harness/runtime/windows_node_stdio.cjs
// Purpose: Lets Node start a program with piped input and output inside Haskap's Windows jail
//   (an AppContainer, harness.runtime.windows_jail). Node's libuv makes a child's stdio pipes
//   as named pipes "\\?\pipe\uv\<n>", and an AppContainer may create a named pipe only under
//   its own "\\.\pipe\LOCAL\": every other name is refused (ERROR_ACCESS_DENIED), and libuv
//   takes that refusal for a name already in use and tries the next name, without end. So the
//   first spawn with a pipe (a hook, an MCP server, a tool's shell) never returns and the whole
//   program stops. Here each such pipe is made under "\\.\pipe\LOCAL\" instead: a server end
//   this process reads and writes as a stream, and a plain client handle the child inherits
//   (as an fd entry of ``stdio``, which libuv passes on as it is). A pipe past the first three
//   (fd 3 and on: Chrome's DevTools pipe, --remote-debugging-pipe, takes commands on fd 3 and
//   answers on fd 4) carries both ways, as Node's own does.
// Used by: every Node program the Windows jail starts (windows_jail.WinJail.rewrite_env puts
//   it in NODE_OPTIONS as a --require), and tests/native_runtime/test_windows_node_stdio.py.
//
// Covered: spawn, exec, execFile (all through ChildProcess.prototype.spawn), spawnSync,
// execSync and execFileSync (through files in the temporary folder: a synchronous call cannot
// serve a pipe while it waits), and an IPC channel (stdio "ipc": fork, or spawn with it) in
// Node's "json" serialization. libuv would make that channel's pipe under its own name too, and
// a child's end of it must be an overlapped handle, which Node cannot open at once; so the
// channel is a pipe under "\\.\pipe\LOCAL\" here that the child connects to by its name
// (HASKAP_NODE_IPC, in place of NODE_CHANNEL_FD), the child's own copy of this file (given in
// its NODE_OPTIONS) making its process.send, 'message', process.connected, process.disconnect
// and 'disconnect', and this end the ChildProcess's, each message a line of JSON. Not covered:
// passing a handle (a socket or server) over the channel, the "advanced" serialization, and a
// child that is not Node.
//   It also keeps an agent's grant out of every program the agent starts, as Linux's confined
//   shell does there: the variables HASKAP_CLIENT_ONLY names (comma-separated, any case, as
//   Windows names variables), and HASKAP_MCP_* (from which the agent fills in its MCP servers'
//   own), are left out of every child's environment, whatever the agent passes it, by every call
//   above and fork.
'use strict';

if (process.platform === 'win32') {
  const cp = require('child_process');
  // The variables only this process may hold (HASKAP_CLIENT_ONLY), left out of each child's
  // environment ("NAME=value" pairs, as Node hands them to libuv).
  const clientOnly = new Set(String(process.env.HASKAP_CLIENT_ONLY || '').split(',')
    .map((n) => n.trim().toUpperCase()).filter(Boolean));
  const mcpValue = /^HASKAP_MCP_[0-9]+_[0-9]+$/;
  const kept = (name) => clientOnly.has(name) || mcpValue.test(name);
  const keeps = Object.keys(process.env).some((name) => kept(name.toUpperCase()));
  const scrub = (options) => {
    if (keeps && options && Array.isArray(options.envPairs)) {
      options.envPairs = options.envPairs.filter(
        (pair) => !kept(String(pair).split('=', 1)[0].toUpperCase()));
    }
    return options;
  };
  if (keeps) {
    const binding = process.binding('spawn_sync');
    const origSync = binding.spawn;
    binding.spawn = function spawn(options) { return origSync.call(this, scrub(options)); };
  }
  const fs = require('fs');
  const net = require('net');
  const os = require('os');
  const path = require('path');
  const { Duplex, PassThrough } = require('stream');

  let seq = 0;
  const pipeName = () => `\\\\.\\pipe\\LOCAL\\haskap-node-${process.pid}-${++seq}-${Date.now()}`;

  // stdio as an array of at least three entries, each 'pipe' where Node would make a pipe.
  const stdioOf = (stdio) => {
    let out;
    if (typeof stdio === 'string') out = [stdio, stdio, stdio];
    else if (Array.isArray(stdio)) out = stdio.slice();
    else out = [];
    while (out.length < 3) out.push(undefined);
    return out.map((s, i) => (s === 'overlapped' || ((s === undefined || s === null) && i < 3)
      ? 'pipe' : s));
  };

  // One pipe under LOCAL\: its listening server end and an fd of its client end, connected.
  const localPipe = () => {
    const name = pipeName();
    const server = net.createServer();
    server.listen(name);   // bound synchronously: its first instance exists from here
    const fd = fs.openSync(name, 'r+');
    return { server, fd };
  };

  // A two-way stream for a pipe past the first three, usable before its child connects: what
  // is written waits in ``out`` until then, and what the child sends comes through ``in``.
  const lateDuplex = () => {
    const inbound = new PassThrough();
    const out = new PassThrough();
    const stream = new Duplex({
      write(chunk, encoding, done) { out.write(chunk, encoding, done); },
      final(done) { out.end(); done(); },
      read() { inbound.resume(); },
    });
    inbound.on('data', (chunk) => { if (!stream.push(chunk)) inbound.pause(); });
    inbound.on('end', () => stream.push(null));
    return { stream, inbound, out };
  };

  // ---- An IPC channel (stdio "ipc": fork): see the header. ----
  const IPC_ENV = 'HASKAP_NODE_IPC';
  const SELF = 'windows_node_stdio.cjs';

  // The messages in ``text`` so far, each a line of JSON, given to ``emit``; returns the rest.
  const takeMessages = (text, emit) => {
    let at;
    while ((at = text.indexOf('\n')) !== -1) {
      const line = text.slice(0, at);
      text = text.slice(at + 1);
      if (!line) continue;
      let message;
      try { message = JSON.parse(line); } catch { continue; }
      if (message && typeof message === 'object' && typeof message.cmd === 'string'
          && message.cmd.startsWith('NODE_')) continue;  // Node's own (handles): not carried
      emit(message);
    }
    return text;
  };

  const callbackOf = (args) => args.find((a) => typeof a === 'function');

  const closedError = () => Object.assign(new Error('Channel closed'),
    { code: 'ERR_IPC_CHANNEL_CLOSED' });

  // The ChildProcess end: ``server``, which the child connects to.
  const ipcParent = (child, server) => {
    let sock = null;
    let text = '';
    let done = false;
    const pending = [];
    // (Its 'close' waits for the channel's end too, as Node's own does.)
    child._closesNeeded += 1;
    const finish = () => {
      if (done) return;
      done = true;
      server.close();
      if (child.connected) {
        child.connected = false;
        child.emit('disconnect');
      }
      child._closesGot += 1;
      if (child._closesGot === child._closesNeeded) {
        child.emit('close', child.exitCode, child.signalCode);
      }
    };
    child.connected = true;
    child.send = (message, ...rest) => {
      const callback = callbackOf(rest);
      if (!child.connected) {
        const err = closedError();
        if (callback) process.nextTick(callback, err);
        else process.nextTick(() => child.emit('error', err));
        return false;
      }
      const data = `${JSON.stringify(message)}\n`;
      const written = () => callback && callback(null);
      if (sock) return sock.write(data, written);
      pending.push([data, written]);
      return true;
    };
    child.disconnect = () => {
      if (!child.connected) {
        child.emit('error', Object.assign(new Error('IPC channel is already disconnected'),
          { code: 'ERR_IPC_DISCONNECTED' }));
        return;
      }
      child.connected = false;
      process.nextTick(() => child.emit('disconnect'));
      if (sock) sock.end();
      else finish();
    };
    child.channel = {
      ref() { (sock || server).ref(); },
      unref() { (sock || server).unref(); },
    };
    server.once('connection', (s) => {
      server.close();
      if (done || !child.connected) { s.destroy(); finish(); return; }
      sock = s;
      s.setEncoding('utf8');
      s.on('data', (chunk) => {
        text = takeMessages(text + chunk, (m) => child.emit('message', m));
      });
      s.on('error', () => {});
      s.on('close', finish);
      for (const [data, written] of pending.splice(0)) s.write(data, written);
    });
    // A child that never connects (not Node, or it failed early): the channel ends with it.
    child.once('exit', () => { if (!sock) finish(); });
  };

  // spawn with an IPC channel: a pipe under LOCAL\ that the child connects to by name (IPC_ENV),
  // the child's own copy of this file (NODE_OPTIONS) speaking for its end.
  const spawnWithIpc = function spawnWithIpc(options, stdio, at) {
    const name = pipeName();
    const server = net.createServer();
    server.listen(name);
    stdio[at] = 'ignore';
    const envPairs = (options.envPairs || []).filter(
      (e) => !/^(NODE_CHANNEL_FD|NODE_CHANNEL_SERIALIZATION_MODE|HASKAP_NODE_IPC)=/i.test(e));
    envPairs.push(`${IPC_ENV}=${name}`);
    const opts = envPairs.findIndex((e) => /^NODE_OPTIONS=/i.test(e));
    const need = `--require "${__filename.replace(/\\/g, '/')}"`;
    if (opts === -1) envPairs.push(`NODE_OPTIONS=${need}`);
    else if (!envPairs[opts].includes(SELF)) envPairs[opts] += ` ${need}`;
    const result = cp.ChildProcess.prototype.spawn.call(this, { ...options, stdio, envPairs });
    if (result !== 0 && result !== undefined) server.close();
    else ipcParent(this, server);
    return result;
  };

  // The child's end, where its parent made the channel so: process.send, 'message',
  // process.connected, process.disconnect and 'disconnect', as Node's own. As with Node's own,
  // the channel keeps this process running only while it listens for 'message' or
  // 'disconnect', or a message is still being sent.
  const ipcChild = (name) => {
    const sock = net.connect(name);
    let text = '';
    let sending = 0;
    const listening = () => process.listenerCount('message') + process.listenerCount('disconnect');
    const settle = () => { if (sending || listening()) sock.ref(); else sock.unref(); };
    process.connected = true;
    process.send = (message, ...rest) => {
      const callback = callbackOf(rest);
      if (!process.connected) {
        const err = closedError();
        if (callback) process.nextTick(callback, err);
        else process.nextTick(() => process.emit('error', err));
        return false;
      }
      sending += 1;
      settle();
      return sock.write(`${JSON.stringify(message)}\n`, (err) => {
        sending -= 1;
        settle();
        if (callback) callback(err || null);
      });
    };
    const ended = () => {
      if (!process.connected) return;
      process.connected = false;
      process.emit('disconnect');
    };
    process.disconnect = () => {
      if (!process.connected) return;
      sock.end();
      process.nextTick(ended);
    };
    process.channel = { ref() { sock.ref(); }, unref() { sock.unref(); } };
    process.on('newListener', (event) => {
      if (event === 'message' || event === 'disconnect') sock.ref();
    });
    process.on('removeListener', (event) => {
      if (event === 'message' || event === 'disconnect') setImmediate(settle);
    });
    sock.setEncoding('utf8');
    sock.on('data', (chunk) => {
      text = takeMessages(text + chunk, (m) => process.emit('message', m));
    });
    sock.on('error', () => {});
    sock.on('close', ended);
    settle();
  };

  if (process.env[IPC_ENV]) {
    const name = process.env[IPC_ENV];
    delete process.env[IPC_ENV];
    ipcChild(name);
  }

  const origSpawn = cp.ChildProcess.prototype.spawn;
  cp.ChildProcess.prototype.spawn = function spawn(options) {
    if (!options || typeof options !== 'object') return origSpawn.call(this, options);
    scrub(options);
    const stdio = stdioOf(options.stdio);
    const ipcAt = stdio.indexOf('ipc');
    if (ipcAt !== -1 && (options.serialization || 'json') === 'json'
        && stdio.indexOf('ipc', ipcAt + 1) === -1) {
      return spawnWithIpc.call(this, options, stdio, ipcAt);
    }
    if (stdio.includes('ipc') || !stdio.includes('pipe')) return origSpawn.call(this, options);
    const made = [];
    let result;
    try {
      stdio.forEach((s, i) => {
        if (s !== 'pipe') return;
        const p = localPipe();
        made.push({ i, ...p });
        stdio[i] = p.fd;
      });
      result = origSpawn.call(this, { ...options, stdio });
    } catch (error) {
      for (const m of made) m.server.close();
      throw error;
    } finally {
      for (const m of made) fs.closeSync(m.fd);
    }
    const child = this;
    if (!Array.isArray(child.stdio)) child.stdio = [];
    const readers = [];
    for (const m of made) {
      if (m.i > 2) {
        const both = lateDuplex();
        m.server.once('connection', (sock) => {
          m.server.close();
          both.out.pipe(sock);
          sock.pipe(both.inbound);
          sock.on('error', () => both.inbound.end());
          sock.on('close', () => { both.inbound.end(); both.stream.destroy(); });
        });
        child.stdio[m.i] = both.stream;
        readers.push(both.stream);
        continue;
      }
      const stream = new PassThrough();
      m.server.once('connection', (sock) => {
        m.server.close();
        if (m.i === 0) {
          // A named pipe has no half-close: the child reads to its end only once this end is
          // closed, so ending input closes it.
          stream.pipe(sock);
          sock.on('finish', () => sock.destroy());
          sock.on('error', () => stream.destroy());
        } else {
          sock.pipe(stream);
          sock.on('error', () => stream.end());
        }
        // (Input that came to its end is still being written then: the socket closes itself, at
        // 'finish' above. Destroying it here would lose what was written last.)
        stream.on('close', () => { if (m.i !== 0 || !stream.readableEnded) sock.destroy(); });
      });
      child.stdio[m.i] = stream;
      if (m.i === 0) child.stdin = stream;
      else {
        if (m.i === 1) child.stdout = stream;
        if (m.i === 2) child.stderr = stream;
        readers.push(stream);
      }
    }
    if (result !== 0 && result !== undefined) {
      for (const m of made) m.server.close();
      return result;
    }
    // 'close' comes once the program has ended and its output has been read to the end, as
    // for Node's own pipes (each counted as one more close to wait for).
    for (const stream of readers) {
      child._closesNeeded += 1;
      stream.on('close', () => {
        child._closesGot += 1;
        if (child._closesGot === child._closesNeeded) {
          child.emit('close', child.exitCode, child.signalCode);
        }
      });
    }
    child.once('exit', () => {
      // Output nobody reads is drained, as Node does for its own pipes, so 'close' comes.
      process.nextTick(() => {
        for (const stream of readers) {
          if (stream.readableFlowing === null && stream.listenerCount('data') === 0
              && stream.listenerCount('readable') === 0) stream.resume();
        }
      });
    });
    return result;
  };

  const origSpawnSync = cp.spawnSync;
  const spawnSync = (file, args, options) => {
    if (!Array.isArray(args)) { options = args; args = []; }
    options = { ...(options || {}) };
    const stdio = stdioOf(options.stdio);
    if (stdio.includes('ipc') || !stdio.slice(0, 3).includes('pipe')) {
      return origSpawnSync(file, args, options);
    }
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'haskap-sync-'));
    const fds = [];
    const outs = {};
    try {
      for (let i = 0; i < 3; i += 1) {
        if (stdio[i] !== 'pipe') continue;
        const p = path.join(tmp, String(i));
        if (i === 0) fs.writeFileSync(p, options.input === undefined ? '' : options.input);
        else outs[i] = p;
        const fd = fs.openSync(p, i === 0 ? 'r' : 'w');
        fds.push(fd);
        stdio[i] = fd;
      }
      for (let i = 3; i < stdio.length; i += 1) if (stdio[i] === 'pipe') stdio[i] = 'ignore';
      delete options.input;
      const ret = origSpawnSync(file, args, { ...options, stdio });
      while (fds.length) fs.closeSync(fds.pop());
      const enc = options.encoding && options.encoding !== 'buffer' ? options.encoding : null;
      ret.output = [null, null, null];
      for (const i of [1, 2]) {
        if (!outs[i]) continue;
        const data = fs.readFileSync(outs[i]);
        ret.output[i] = enc ? data.toString(enc) : data;
      }
      ret.stdout = ret.output[1];
      ret.stderr = ret.output[2];
      return ret;
    } finally {
      while (fds.length) fs.closeSync(fds.pop());
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  };

  // As Node's own checkExecSyncError.
  const failed = (ret, shown) => {
    if (ret.error) return Object.assign(ret.error, ret);
    if (ret.status !== 0) {
      let msg = `Command failed: ${shown}`;
      if (ret.stderr && ret.stderr.length > 0) msg += `\n${ret.stderr.toString()}`;
      return Object.assign(new Error(msg), ret);
    }
    return undefined;
  };

  const execFileSync = (file, args, options) => {
    if (!Array.isArray(args)) { options = args; args = []; }
    options = { ...(options || {}) };
    const inheritStderr = !options.stdio;
    const ret = spawnSync(file, args, options);
    if (inheritStderr && ret.stderr) process.stderr.write(ret.stderr);
    const err = failed(ret, [file, ...args].join(' '));
    if (err) throw err;
    return ret.stdout;
  };

  const execSync = (command, options) => {
    options = { ...(options || {}) };
    const inheritStderr = !options.stdio;
    const ret = spawnSync(command, [], {
      ...options, shell: typeof options.shell === 'string' ? options.shell : true });
    if (inheritStderr && ret.stderr) process.stderr.write(ret.stderr);
    const err = failed(ret, command);
    if (err) throw err;
    return ret.stdout;
  };

  cp.spawnSync = spawnSync;
  cp.execFileSync = execFileSync;
  cp.execSync = execSync;
  // So an ES module's ``import { spawnSync } from "node:child_process"`` gets these too.
  require('module').syncBuiltinESMExports();
}
