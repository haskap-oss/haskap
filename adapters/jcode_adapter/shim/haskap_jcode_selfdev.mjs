// adapters/jcode_adapter/shim/haskap_jcode_selfdev.mjs
// Purpose: What a run of jcode on jcode itself does around it, in its jail (adapters/jcode_adapter/
//   selfdev.py): has Haskap fetch the crates it builds with, starts it, writes what it changed as a
//   patch where the copy is Haskap's own, and offers the jcode it built for later runs.
// Used by: adapters/jcode_adapter/runner.py.
//
//   node haskap_jcode_selfdev.mjs -- <jcode's command>
//   node haskap_jcode_selfdev.mjs fetch                   its `cargo fetch`
//   HASKAP_JCODE_PATCH: where the patch goes, for a copy of the pinned source without a repository

import {spawn, spawnSync} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';

import {send} from './haskap_send.mjs';

const PATCH = process.env.HASKAP_JCODE_PATCH;

// Returns: What `git` with ``args`` printed in the working copy.
function git(...args) {
  const got = spawnSync('git', ['-c', 'user.name=Haskap', '-c', 'user.email=haskap@localhost',
    '-c', 'core.hooksPath=/dev/null', ...args], {maxBuffer: 1 << 30, encoding: 'utf8'});
  if (got.status !== 0) throw new Error(`git ${args[0]}: ${got.stderr || got.error?.message}`);
  return got.stdout;
}

// Has Haskap fetch the crates. Returns: Whether they are here.
async function crates() {
  const got = await send('jcode-crates', {});
  console.error(`Crates: ${got.text}`);
  return got.sent;
}

// Returns: The version of the newest build jcode published and tested in this run, or "".
function built() {
  const at = path.join(process.env.JCODE_HOME, 'selfdev-build-requests');
  let names;
  try { names = fs.readdirSync(at); } catch { return ''; }
  const done = [];
  for (const n of names.filter((x) => x.endsWith('.json'))) {
    try {
      const r = JSON.parse(fs.readFileSync(path.join(at, n), 'utf8'));
      if (r.state === 'completed' && r.validated && r.published_version) done.push(r);
    } catch { /* (one half written when the run ended) */ }
  }
  done.sort((a, b) => String(a.completed_at).localeCompare(String(b.completed_at)));
  return done.at(-1)?.published_version || '';
}

if (process.argv[2] === 'fetch') process.exit(await crates() ? 0 : 1);

if (PATCH && !fs.existsSync('.git')) {
  // (Its .gitignore names Cargo.lock, which its repository holds all the same.)
  git('init', '-q');
  git('add', '-A', '-f', '.');
  git('commit', '-q', '-m', 'jcode as Haskap pins it');
}
const base = git('rev-parse', 'HEAD').trim();
await crates();
const command = process.argv.slice(process.argv.indexOf('--') + 1);
const child = spawn(command[0], command.slice(1), {stdio: 'inherit'});
for (const s of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(s, () => child.kill(s));
const code = await new Promise((done) => {
  child.on('error', (e) => { console.error(`jcode could not be started: ${e.message}`); done(127); });
  child.on('exit', (c, signal) => done(signal ? 143 : c));
});
let changes = '';
try {
  if (PATCH) git('add', '-A', '-N', '.');
  changes = git('diff', '--stat', base);
  if (PATCH) fs.writeFileSync(PATCH, git('diff', '--binary', base));
} catch (e) { console.error(e.message); }
const version = code === 0 && process.env.HASKAP_JCODE_BUILD ? built() : '';
if (version) console.error(`Build: ${(await send('jcode-build', {version, changes})).text}`);
process.exit(code);
