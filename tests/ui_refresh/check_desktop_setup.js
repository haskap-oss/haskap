'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
// Runs index.html's own setup-wording functions (deskSay, deskLine, deskHelp, routeWarnings,
// showSetupRequired, showNoPassword, showSetupClosed) on a Linux installation and behind each
// desktop host, with the "desktop" description harness.desktop_host gives (argv[3], JSON).
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const hosts=JSON.parse(process.argv[3]||'{}');
const html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
const actual=name=>{let start=html.indexOf('function '+name+'(');assert(start>=0,name);if(html.slice(start-6,start)==='async ')start-=6;return html.slice(start,html.indexOf('\n}',start)+2);};
class Element{constructor(tag,cls,text){this.tagName=tag;this.className=cls||'';this.textContent=text||'';this.children=[];this.dataset={};this.id='';this.classList={add(){},replace(){}};}
 append(...items){this.children.push(...items);}setAttribute(){}}
const text=node=>typeof node==='string'?node:[node.textContent,...node.children.map(text)].filter(Boolean).join(' ').trim();
// Using a terminal's source-checkout steps are never shown behind a desktop app: its desk
// paragraphs are (index.html helpParas; check_help_topics.js checks both). (Each written T('…'), for
// translation: harness.ui.words.)
const terminalAt=html.indexOf("  {id: 'terminal',"),terminalEnd=html.indexOf("\n  {id: '",terminalAt+1);
const HELP_LINES=html.slice(0,terminalAt).concat(html.slice(terminalEnd)).split('\n').filter(l=>/^\s*(?:T\()?'.*`\.\/setup\.sh/.test(l)).map(l=>l.trim().replace(/^T\(/,'').replace(/^'|'\)?,?$/g,'').replace(/\\'/g,"'"));
assert(HELP_LINES.length>=4,'help lines naming ./setup.sh');
let checks=0;
for(const [name,desktop] of [['linux',null],...Object.entries(hosts)]){
 const sheets=[];
 const context=vm.createContext({meta:{},DESKTOP:desktop,el:(...a)=>new Element(...a),hostName:()=>'example-host',tryAgain:()=>null,
  isLoopback:()=>true,keepSignin:()=>{},location:{reload(){},replace(){}},SETUP_KEY:'k',
  copyLine:(t,id)=>{const r=new Element('div','wz-copy',t);r.id=id;return r;},
  signinSheet:(title,id)=>{const s={title,id,body:new Element('div'),foot:new Element('div')};sheets.push(s);return s;}});
 // Not the native Mac app here (its wording is tested in test_platform_text_page.py).
 vm.runInContext('const nativeMac = () => false; const platformText = s => s;',context);
 vm.runInContext('const deskHost = () => (typeof meta === "object" && meta && meta.desktop) || DESKTOP;',context);
 for(const f of ['deskSay','deskLine','deskHelp','routeWarnings','showSetupRequired','showNoPassword','showSetupClosed'])vm.runInContext(actual(f),context);
 // Model provider card for a runtime that is missing here.
 const warn=text(context.routeWarnings({id:'chatgpt',runtime:{installed:false,install_hint:'./setup.sh install codex'}})[0]);
 // Sign-in screens that used to show ./setup.sh to copy.
 context.showSetupRequired();context.showNoPassword();context.showSetupClosed(null,{reason:'setup_closed'});
 const screens=sheets.map(s=>text(s.body));
 const help=HELP_LINES.map(l=>context.deskHelp(l));
 if(!desktop){
  assert(warn.includes('./setup.sh install codex')&&warn.includes('example-host'),warn);
  assert(screens[0].includes('./setup.sh')&&screens[1].includes('./setup.sh recover-owner')&&screens[2].includes('./setup.sh'),screens.join('|'));
  assert.deepEqual(help,HELP_LINES);
  assert.equal(context.deskSay('link'),'');
 }else{
  for(const t of [warn,...screens,...help])assert(!t.includes('setup.sh'),name+': '+t);
  assert(warn.startsWith('Needs setup; '),warn);
  assert(screens[0].includes(desktop.actions.link.slice(1)),screens[0]);
  assert(screens[1].includes(desktop.actions.recover.slice(1)),screens[1]);
  assert(screens[2].includes(desktop.actions.link.slice(1)),screens[2]);
  // Sentences that start with a command start with a capital.
  for(const h of help)assert(!/(^|\.\s)the app/.test(h),h);
  assert.equal(context.deskSay('stop','x'),'x; '+desktop.actions.stop+'.');
 }
 checks++;
}
console.log(JSON.stringify({desktop_setup_checks:checks}));
