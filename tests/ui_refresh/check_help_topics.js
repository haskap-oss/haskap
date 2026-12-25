'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
// Runs index.html's own HELP and helpParas on a source checkout and behind each desktop host
// (argv[3], JSON from harness.desktop_host.describe): Using a terminal shows the checkout's
// steps (cd, ./setup.sh and its commands, the log) on a checkout, and the app's menus with no
// ./setup.sh or cd behind a desktop app; only the Linux app names its data folder.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const hosts=JSON.parse(process.argv[3]||'{}');
const html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
const help=html.slice(html.indexOf('const HELP = ['),html.indexOf('\n];',html.indexOf('const HELP = ['))+3);
const fn=html.slice(html.indexOf('function helpParas('),html.indexOf('\n}',html.indexOf('function helpParas('))+2);
// (Whether another device may open Haskap, as the page says: Help tells of it either way.)
const other=html.match(/^const OTHER_DEVICES = (?:true|false);$/m)[0];
let checks=0;
for(const [name,desktop] of [['source',null],...Object.entries(hosts)]){
 const context=vm.createContext({meta:{},DESKTOP:desktop});
 vm.runInContext('const deskHost = () => (typeof meta === "object" && meta && meta.desktop) || DESKTOP;'+other+help+fn+';this.HELP=HELP;',context);
 const t=context.HELP.find(x=>x.id==='terminal');
 assert(t,'a Using a terminal topic');
 const text=context.helpParas(t).join('\n');
 if(!desktop){
  for(const want of ['cd ~/haskap','./setup.sh\n','./setup.sh stop','./setup.sh status','./setup.sh check','--json','./setup.sh install voice',
    'entry:','./setup.sh --size medium','./setup.sh --help','.venv/bin/harness entries list','Copy command','haskap-data/state/ui-8765.log','tail -n 50'])
   assert(text.includes(want),'source checkout: '+want);
 }else{
  assert(!/setup\.sh|\bcd /.test(text),name+': '+text);
  for(const want of ['Backend > Start / reconnect','Backend > Stop backend','Backend > Startup and requirements','Sign in to Claude in Terminal'])
   assert(text.includes(want),name+': '+want);
  assert.equal(text.includes('~/.config/Haskap/backend-data'),desktop.kind==='native-linux',name);
  assert.equal(text.includes('Install more'),desktop.kind==='native-linux',name);
 }
 // Every other question shows its own paragraphs everywhere.
 for(const x of context.HELP)if(!x.desk)assert.equal(context.helpParas(x),x.a,x.id);
 checks++;
}
console.log(JSON.stringify({help_topic_checks:checks}));
