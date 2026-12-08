// Runs the page's own platformText (harness/ui/index.html) on the samples the Python test sends.
// Input: argv[2] = repository root, argv[3] = JSON file {wording, samples}. Output: JSON
// {mac: [...], linux: [...], wordingIgnoredWithoutPlatform: bool}.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2], input = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const html = fs.readFileSync(path.join(root, 'harness/ui/index.html'), 'utf8');
const start = html.indexOf('let macWording = null;');
const end = html.indexOf('// What the Mac app offers for a new setup link');
if (start < 0 || end < start) throw Error('platformText block not found in index.html');
const block = html.slice(start, end) + '\n;({noteNativeMac, nativeMac, platformText})';
const fresh = () => vm.runInContext(block, vm.createContext({}));
const linux = fresh();
linux.noteNativeMac({signed_in: false});                       // Linux: no native_macos at all
linux.noteNativeMac({native_macos: {wording: input.wording}}); // and never without platform
const mac = fresh();
mac.noteNativeMac({native_macos: {platform: 'macos', wording: input.wording}});
process.stdout.write(JSON.stringify({
  mac: input.samples.map(mac.platformText), linux: input.samples.map(linux.platformText),
  macDetected: mac.nativeMac(), linuxDetected: linux.nativeMac(),
}));
