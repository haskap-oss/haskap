'use strict';
// desktop/electron/test/words.test.cjs
// Purpose: The desktop app's own words in the person's language (words.cjs and words/<code>.json):
//   every catalogue translates every text the app's code and pages show, with the same
//   {placeholders}; the language is the server's last one in force (remembered), else the
//   system's; the menus, tray, statuses, startup and removal pages and the older-app dialog show
//   it; English stays exactly as written; the removal phrase stays REMOVE HASKAP DATA and its
//   check stays exact.
// Used by: npm test (node --test test/*.test.cjs).
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
const words=require('../words.cjs');
const ROOT=path.join(__dirname,'..');
const read=file=>fs.readFileSync(path.join(ROOT,file),'utf8');
const catalogue=code=>JSON.parse(read('words/'+code+'.json'));
const placeholders=text=>(String(text).replace(/\{#[^}]*\}$/,'').match(/\{(\w+)\}/g)||[]).sort();
const temp=()=>fs.mkdtempSync(path.join(os.tmpdir(),'haskap-words-test-'));
const tick=()=>new Promise(resolve=>setImmediate(resolve));

// The English texts the code passes literally to its words: t('…') / T('…') calls, statuses,
// Electron's role items and workspace menu items, and the pages' elements marked data-t and data-t-label.
function literalKeys(){
  const lit="'((?:[^'\\\\]|\\\\.)*)'",keys=new Set();
  for(const file of ['main.cjs','legacy.cjs','startup/startup.js','startup/remove.js']){
    const source=read(file);
    for(const re of [new RegExp('\\b[tT]\\('+lit,'g'),new RegExp('\\bstatus\\('+lit,'g'),new RegExp("\\brole\\('\\w+',"+lit,'g'),new RegExp("workspaceItem\\('[\\w-]+',"+lit,'g')])
      for(const m of source.matchAll(re))keys.add(m[1].replace(/\\'/g,"'"));
  }
  for(const file of ['startup/index.html','startup/remove.html']){
    for(const m of read(file).matchAll(/<\w+((?:\s[^>]*)?)>([^<]*)(?=<)/g)){
      if(/(^|\s)data-t(\s|$)/.test(m[1]+' '))keys.add(m[2]);
      if(/data-t-label/.test(m[1]))keys.add(/aria-label="([^"]*)"/.exec(m[1])[1]);
    }
  }
  return [...keys];
}

test('every catalogue translates the same texts, each with its placeholders, and covers every text the code shows',()=>{
  const english=Object.keys(catalogue('de'));
  const used=literalKeys();assert(used.length>150,'the texts are found');
  for(const code of words.LANGUAGES){
    const cat=catalogue(code);
    assert.deepEqual(Object.keys(cat).sort(),[...english].sort(),code+': the same texts as German');
    for(const[key,value]of Object.entries(cat)){
      assert(typeof value==='string'&&value.trim(),code+': '+key);
      assert.deepEqual(placeholders(value),placeholders(key),code+': '+key);
      assert(!/\{#/.test(value),code+': a hint is never shown: '+key);
    }
    for(const key of used)assert(Object.hasOwn(cat,key),code+' lacks: '+key);
  }
  // The app's menus and tray say something in each language (not the English).
  for(const code of words.LANGUAGES)for(const key of ['File','Start / reconnect','Open Haskap','Remove Haskap'])assert.notEqual(catalogue(code)[key],key,code+': '+key);
});

// The startup window's requirements (main.cjs requirements: each platform's rows, and Windows' for
// its native and its opt-in Docker backend) reach the page through t(label) and t(text), which the
// literal scan above does not see: every label and text is in every catalogue.
test('every requirement row the startup window shows is translated',()=>{
  const source=read('main.cjs');const block=source.slice(source.indexOf('const requirements={'),source.indexOf('}[process.platform];'));
  const rows=[...block.matchAll(/\['((?:[^'\\]|\\.)*)','((?:[^'\\]|\\.)*)'\]/g)].map(m=>[m[1],m[2]]);
  assert(rows.length>=15,'the rows are found');
  assert(rows.some(([label,text])=>label==='Agent isolation'&&/AppContainer/.test(text)),'Windows names its native sandbox');
  for(const code of words.LANGUAGES){const cat=catalogue(code);for(const[label,text]of rows)for(const key of [label,text])assert(Object.hasOwn(cat,key),code+' lacks: '+key);}
});

// Refusals the app throws reach the person through its catalogue: a dialog's detail (main.cjs said) and
// the startup log's error line (main.cjs startBackend) both pass the message to t, so each such message is
// a text of every catalogue, said in each language rather than in English.
test('the refusals the app throws and shows (dialogs, the startup log) are said in every language',async()=>{
  const thrown=[];
  const local=require('../local_backend.cjs'),signin=require('../signin.cjs'),windowsBackend=require('../backends/windows.cjs');
  assert.throws(()=>local.windowsPythonFor({},[]),error=>{thrown.push(error.message);return true;});
  const tmp=path.join(temp(),'a&b');fs.mkdirSync(tmp);
  try{await assert.rejects(signin.openTerminal({platform:'win32',backend:'docker',tmpdir:tmp,spawnFn:()=>{throw Error('not opened');}}),error=>{thrown.push(error.message);return true;});}
  finally{fs.rmSync(path.dirname(tmp),{recursive:true,force:true});}
  assert.throws(()=>windowsBackend.nativeSignInScript(['C:\\a&b']),error=>{thrown.push(error.message);return true;});
  assert.deepEqual(thrown.map(m=>m.split(' ')[0]),['This','The','Haskap\'s']);
  for(const code of words.LANGUAGES){const cat=catalogue(code);for(const key of thrown){assert(Object.hasOwn(cat,key),code+' lacks: '+key);assert.notEqual(cat[key],key,code+': '+key);}}
  const main=read('main.cjs');
  assert.match(main,/const said=error=>policy\.redact\(t\(String\(error&&error\.message\|\|error\)\)\);/);
  assert(main.includes("resultLog='\\n'+t(String(error.message||error))+'\\n';"),'the startup log says the error through t');
});
test('the language: the server’s last one remembered, else the system’s; English and unknown languages are English as written',()=>{
  assert.equal(words.pick('de-DE'),'de');assert.equal(words.pick('zh_Hans_CN'),'zh');assert.equal(words.pick('it-IT'),'en');assert.equal(words.pick('../de'),'en');assert.equal(words.pick(''),'en');
  const profile=temp();
  const english=words.create({profile,system:()=>['en-GB','de-DE']});
  assert.equal(english.code(),'en');assert.equal(english.t('Start / reconnect'),'Start / reconnect');assert.equal(english.t('Quit {app}',{app:'Haskap OSS'}),'Quit Haskap OSS');assert.equal(english.t(', {#between the items of a list}'),', ');
  const german=words.create({profile,system:()=>['de-DE']});
  assert.equal(german.code(),'de');assert.equal(german.t('Start / reconnect'),catalogue('de')['Start / reconnect']);
  assert.equal(german.t('An error no catalogue has.'),'An error no catalogue has.');
  // The server names Japanese: it is shown and remembered; the next start shows it before the server answers.
  assert.equal(german.use('ja'),true);assert.equal(german.code(),'ja');assert.equal(german.use('ja'),false);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(profile,words.REMEMBERED),'utf8')).language,'ja');
  assert.equal(words.create({profile,system:()=>['de-DE']}).code(),'ja');
  // A language Haskap's server offers but this app has no catalogue for is English; text that is no tag changes nothing.
  assert.equal(german.use('it'),true);assert.equal(german.code(),'en');assert.equal(german.use('<b>'),false);assert.equal(german.code(),'en');
  const fresh=words.create({profile:temp(),system:()=>{throw Error('no locale');}}).bundle();
  assert.deepEqual({code:fresh.code,words:fresh.words,ask:fresh.ask},{code:'en',words:{},ask:true});
  assert.deepEqual(fresh.choices.map(c=>c.code),['en','ar','zh','fr','de','he','hi','id','ja','ko','pl','pt','ru','es','tr','vi']);
  assert.equal(words.create({profile:temp(),system:()=>['ko-KR']}).bundle().words['Cancel'],catalogue('ko')['Cancel']);
});

// The first start asks (no language was ever remembered here); a choice is shown at once and
// remembered, Automatic is this computer's language, and the backend opens in it: its language
// setting is written once, again only by the same start (the person changing their mind), never
// over one the backend already had.
test('the first start asks for the language and the backend opens in it',()=>{
  const profile=temp();
  const first=words.create({profile,system:()=>['de-DE']});
  assert.equal(first.asking(),true);assert.equal(first.code(),'de');
  assert.equal(first.choose('he'),true);assert.equal(first.code(),'he');assert.equal(first.t('Cancel'),catalogue('he')['Cancel']);
  assert.equal(first.choose('auto'),true);assert.equal(first.code(),'de');
  assert.equal(first.choose('it'),false);assert.equal(first.choose('../de'),false);assert.equal(first.code(),'de');
  const later=words.create({profile,system:()=>['ko-KR']});
  assert.equal(later.asking(),false);assert.equal(later.code(),'de');assert.equal(later.bundle().ask,false);
  const data=temp(),file=path.join(data,'config','language.json');
  assert.equal(words.backendLanguage(data,'ar',{now:1000}),true);
  assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{version:1,language:'ar',saved_at:1});
  if(process.platform!=='win32')assert.equal(fs.statSync(file).mode&0o777,0o600);
  assert.equal(words.backendLanguage(data,'id'),false);
  assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).language,'ar');
  assert.equal(words.backendLanguage(data,'auto',{replace:true}),true);
  assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).language,'auto');
  assert.equal(words.backendLanguage(data,'klingon',{replace:true}),false);
});

// main.cjs on stand-in Electron: the profile, the system's languages and the platform are given.
async function host({profile=temp(),system=[],platform='linux'}={}){
  const windows=[],handlers=new Map(),notes=[],trays=[],dialogs=[];let menu;
  class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};
    const session={setPermissionRequestHandler(){},setPermissionCheckHandler(){},webRequest:{onBeforeRequest(){},onHeadersReceived:fn=>{session.headers=fn;}},on(){},removeListener(){},availableSpellCheckerLanguages:['en-US','de','ja'],setSpellCheckerLanguages(langs){session.spell=langs;}};
    this.webContents.session=session;this.sent=[];this.webContents.send=(channel,value)=>this.sent.push({channel,value});this.webContents.getURL=()=>this.url||'';this.webContents.setWindowOpenHandler=fn=>{this.openHandler=fn;};this.webContents.executeJavaScript=async()=>false;windows.push(this);}
    isDestroyed(){return false;}loadURL(url){this.url=url;return Promise.resolve();}show(){}focus(){}hide(){}close(){this.emit('closed');}isVisible(){return true;}isFocused(){return true;}}
  class Note extends EventEmitter{constructor(options){super();this.options=options;notes.push(this);}show(){}static isSupported(){return true;}}
  class Tray extends EventEmitter{constructor(){super();trays.push(this);}setToolTip(){}setContextMenu(m){this.menu=m;}destroy(){}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:false,setPath(){},getPath:()=>profile,getPreferredSystemLanguages:()=>system,requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){}});
  const electron={app,BrowserWindow:Window,Notification:Note,Tray,Menu:{buildFromTemplate:x=>x,setApplicationMenu:value=>{menu=value;}},dialog:{showMessageBox:async(_owner,options)=>{dialogs.push(options);return{response:0};}},ipcMain:{handle:(name,fn)=>handlers.set(name,fn),on:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async()=>{}}};
  const runtime={backendFor:()=>'docker',stopLocal:async()=>{},prepareRoot:()=>'/packaged/source',launch:async()=>'http://127.0.0.1:8765/'};
  const main=path.join(ROOT,'main.cjs');
  const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?runtime:name==='./policy.cjs'?require('../policy.cjs'):name==='./updater.cjs'?require('../updater.cjs'):name==='./removal.cjs'?{CONFIRM_ALL:'REMOVE HASKAP DATA'}:name==='./legacy.cjs'?{offerRemoval:async()=>'skipped'}:name==='./words.cjs'?words:name==='./login_start.cjs'?require('../login_start.cjs'):name==='./setup_flow.cjs'?require('../setup_flow.cjs'):name==='./signin.cjs'?{...require('../signin.cjs'),openTerminal:async()=>({})}:require(name),
    __dirname:ROOT,process:{platform,on(){},env:{...process.env,HASKAP_SKIP_LEGACY_CHECK:'1'},resourcesPath:process.resourcesPath,execPath:process.execPath,pid:1234},setTimeout,clearTimeout,URL,Response,console};
  vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});await tick();await tick();
  const ask=(channel,...args)=>handlers.get(channel)({sender:windows[0].webContents,senderFrame:windows[0].webContents.mainFrame,returnValue:undefined},...args);
  return{windows,handlers,notes,trays,dialogs,profile,get menu(){return menu;},ask,
    // The words the startup window's preload asks for (haskap:words, synchronously).
    words(){const event={sender:windows[0].webContents,returnValue:undefined};handlers.get('haskap:words')(event);return event.returnValue;}};
}
// Values made in main.cjs's context, as this realm's (deepEqual compares prototypes).
const plain=value=>structuredClone(value);
const labels=menu=>plain(menu.map(item=>item.label));
const item=(menu,top,label)=>menu.find(entry=>entry.label===top).submenu.find(entry=>entry.label===label);

// Through main.cjs: the startup page's choice switches the page's words at once and is the
// backend's language when it first starts (<profile>/backend-data/config/language.json).
test('the startup page’s language choice reaches the words and the backend',async()=>{
  const h=await host({system:['en-US']});
  assert.equal(h.words().ask,true);
  const got=await h.ask('haskap:language','ar');
  assert.equal(got.code,'ar');assert.equal(got.words['Cancel'],catalogue('ar')['Cancel']);
  const file=path.join(h.profile,'backend-data','config','language.json');
  assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).language,'ar');
  await h.ask('haskap:language','auto');
  assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).language,'auto');
  await assert.rejects(async()=>h.ask('haskap:language','../etc'),/Unknown language/);
});

test('English menus, statuses and words are as written; Electron’s own items keep Electron’s words',async()=>{
  const h=await host({system:['en-US']});
  assert.deepEqual(labels(h.menu),['File',undefined,'View','Backend',undefined]);
  assert.deepEqual(plain(h.menu[1]),{role:'editMenu'});assert.deepEqual(plain(h.menu.at(-1)),{role:'windowMenu'});
  assert(item(h.menu,'Backend','Start / reconnect'));assert(item(h.menu,'Backend','Remove Haskap…'));
  assert(h.menu[0].submenu.some(entry=>entry.role==='quit'&&!('label' in entry)),'Quit keeps Electron’s own label');
  const got=plain(h.words());assert.deepEqual({code:got.code,words:got.words},{code:'en',words:{}});
  h.windows[0].webContents.emit('did-finish-load');const sent=h.windows[0].sent.at(-1).value;
  assert.equal(sent.message,'Ready to start Haskap.');assert.equal(sent.said,'Ready to start Haskap.');
  assert.equal(sent.requirements.items[0][0],'Architecture');
});

test('in German before the server answers (the system’s language): the menus, roles, statuses, requirements and pages’ words',async()=>{
  const de=catalogue('de'),h=await host({system:['de-DE','en-US']});
  assert.deepEqual(labels(h.menu),[de['File'],de['Edit'],de['View'],'Backend'===de['Backend']?'Backend':de['Backend'],de['Window']]);
  const file=h.menu[0].submenu;assert(file.some(entry=>entry.id==='workspace-settings'&&entry.label===de['Settings…']&&entry.accelerator==='CmdOrCtrl+,'));
  assert(file.some(entry=>entry.role==='quit'&&entry.label===de['Quit']),'Linux’s Quit in German');
  assert(h.menu[1].submenu.some(entry=>entry.role==='paste'&&entry.label===de['Paste']),'the Edit menu’s items are labelled');
  assert(item(h.menu,de['Backend'],de['Start / reconnect']));assert(item(h.menu,de['Backend'],de['Remove Haskap…']));
  assert.equal(h.words().code,'de');assert.equal(h.words().words['Startup details'],de['Startup details']);
  // The status: its English for the page to read, said in German for the person.
  await h.ask('haskap:start');const sent=h.windows[0].sent.filter(m=>m.channel==='haskap:status').map(m=>m.value);
  const starting=sent.find(v=>v.message==='Starting Haskap’s isolated backend. First setup can take several minutes.');
  assert.equal(starting.said,de['Starting Haskap’s isolated backend. First setup can take several minutes.']);
  assert.equal(sent.at(-1).message,'Haskap’s workspace is ready.');assert.equal(sent.at(-1).said,de['Haskap’s workspace is ready.']);
  assert.equal(sent.at(-1).requirements.platform,'Linux');assert.equal(sent.at(-1).requirements.items[0][0],de['Architecture']);
  // The typed confirmation is checked exactly against the English phrase; the refusal is in German.
  const frame=h.windows[0].webContents.mainFrame;frame.url='haskap://startup/remove.html';
  await assert.rejects(async()=>h.handlers.get('haskap:remove')({sender:h.windows[0].webContents,senderFrame:frame},'all','HASKAP-DATEN ENTFERNEN'),
    error=>error.message===words.fill(de['Type {phrase} to confirm.'],{phrase:'REMOVE HASKAP DATA'}));
});

test('the server’s language in force switches the menus, tray and startup window, and is remembered',async()=>{
  const ja=catalogue('ja'),h=await host({system:['de-DE']});
  await h.ask('haskap:start');const workspace=h.windows[1];
  const headers=workspace.webContents.session.headers;assert.equal(typeof headers,'function','the workspace reads the language in force on every platform');
  let answered=0;headers({url:'http://127.0.0.1:8765/api/meta',responseHeaders:{'X-Haskap-Language-In-Force':['ja']}},()=>{answered++;});
  assert.equal(answered,1);
  assert.equal(h.menu[0].label,ja['File']);assert(item(h.menu,ja['Backend'],ja['Stop backend…']));
  const words_=h.windows[0].sent.filter(m=>m.channel==='haskap:words').at(-1).value;assert.equal(words_.code,'ja');assert.equal(words_.words['Cancel'],ja['Cancel']);
  assert.equal(JSON.parse(fs.readFileSync(path.join(h.profile,'desktop-language.json'),'utf8')).language,'ja');
  // Another origin's header changes nothing.
  headers({url:'https://example.com/x',responseHeaders:{'X-Haskap-Language-In-Force':['ko']}},()=>{});assert.equal(h.menu[0].label,ja['File']);
  // The next start shows Japanese before the server answers.
  const again=await host({profile:h.profile,system:['de-DE']});assert.equal(again.menu[0].label,ja['File']);
  // English from the server: Electron's own items are as before.
  headers({url:'http://127.0.0.1:8765/api/meta',responseHeaders:{'x-haskap-language-in-force':'en'}},()=>{});
  assert.equal(h.menu[0].label,'File');assert.deepEqual(plain(h.menu[1]),{role:'editMenu'});
});

test('the tray and the dialogs are in the language in force, and the tray follows a change',async()=>{
  const ko=catalogue('ko'),de=catalogue('de'),h=await host({system:['ko-KR']});
  await h.ask('haskap:start');
  // The tray, as the workspace asks for it (haskap://app/tray?on=1), then the window closes to it.
  const workspace=h.windows[1];workspace.openHandler({url:'haskap://app/tray?on=1',referrer:{url:'http://127.0.0.1:8765/'}});await tick();
  workspace.emit('close',{preventDefault(){}});
  assert.deepEqual(plain(h.trays[0].menu.filter(entry=>entry.label).map(entry=>entry.label)),[ko['Open Haskap'],ko['Quit Haskap']]);
  workspace.webContents.session.headers({url:'http://127.0.0.1:8765/api/meta',responseHeaders:{'X-Haskap-Language-In-Force':['de']}},()=>{});
  assert.deepEqual(plain(h.trays[0].menu.filter(entry=>entry.label).map(entry=>entry.label)),[de['Open Haskap'],de['Quit Haskap']]);
  workspace.webContents.session.headers({url:'http://127.0.0.1:8765/api/meta',responseHeaders:{'X-Haskap-Language-In-Force':['ko']}},()=>{});
  // Stop backend… asks in Korean.
  await item(h.menu,ko['Backend'],ko['Stop backend…']).click();await tick();
  const stop=h.dialogs.at(-1);assert.equal(stop.message,ko['Stop Haskap’s backend?']);assert.deepEqual(plain(stop.buttons),[ko['Cancel'],ko['Stop backend']]);
});

// startup.js / remove.js on a stand-in DOM, given the preload's words.
function node(tag,text=''){return{tagName:String(tag).toUpperCase(),className:'',hidden:false,disabled:false,textContent:text,value:'',dataset:{},attributes:{},children:[],open:false,
  append(...c){this.children.push(...c);},replaceChildren(...c){this.children=c;},setAttribute(k,v){this.attributes[k]=String(v);},getAttribute(k){return this.attributes[k];},focus(){}};}
function page(file,bundle,{marked=[],extra={}}={}){
  const ids=['status','log','log-empty','start','platform-requirements','requirements-title','requirements-panel','requirements','startup-state','startup-details','card','welcome-title','lead','loader','loader-text','flow','steps','first-note','footer','footer-browser','remove-app','remove-all','phrase','phrase-label','cancel','language-pick','language-select'];
  const elements=Object.fromEntries(ids.map(id=>[id,node('div')]));Object.assign(elements,extra);
  const document={createElement:node,getElementById:id=>elements[id],querySelector:()=>elements['startup-details'],querySelectorAll:selector=>selector==='[data-t]'?marked:[],documentElement:{lang:'en'},title:''};
  let onStatus,removed=[];
  const desktop={words:()=>bundle,onWords(){},start:async()=>{},check:async()=>{},onStatus:fn=>{onStatus=fn;},onRemoveRequest(){},remove:async(mode,phrase)=>{removed.push([mode,phrase]);},cancelRemove(){}};
  vm.runInNewContext(read(file),{document,window:{haskapDesktop:desktop}});
  return{elements,document,removed,status:value=>onStatus(value)};
}

test('the startup page shows its fixed words, the status said and the requirements in the language; English as written',()=>{
  const fr=catalogue('fr'),marked=[node('p','Startup details'),node('span','System requirements')];
  const ui=page('startup/startup.js',{code:'fr',words:fr},{marked});
  assert.equal(ui.document.documentElement.lang,'fr');
  assert.deepEqual(marked.map(n=>n.textContent),[fr['Startup details'],fr['System requirements']]);
  assert.equal(ui.elements['welcome-title'].textContent,fr['An open-source software factory']);
  assert.equal(ui.elements['footer-browser'].textContent,words.fill(fr['To use your browser instead, start Haskap, then choose {command}.'],{command:fr['Backend']+' → '+fr['Open workspace in browser']}));
  ui.status({message:'Starting Haskap’s isolated backend…',said:fr['Starting Haskap’s isolated backend…'],busy:true,requirements:{platform:'Linux',items:[[fr['Architecture'],'x']]}});
  assert.equal(ui.elements.status.textContent,fr['Starting Haskap’s isolated backend…']);assert.equal(ui.elements.start.textContent,fr['Starting…']);
  assert.equal(ui.elements['requirements-title'].textContent,words.fill(fr['{platform} requirements'],{platform:'Linux'}));
  // A failure is read from the English and said in French.
  ui.status({message:'Haskap could not start. Check prerequisites and the startup log.',said:fr['Haskap could not start. Check prerequisites and the startup log.'],busy:false});
  assert.equal(ui.elements.status.textContent,fr['Startup failed. See Startup details.']);assert.equal(ui.elements.start.textContent,fr['Try again']);
  const en=page('startup/startup.js',{code:'en',words:{}});
  assert.equal(en.elements['footer-browser'].textContent,'To use your browser instead, start Haskap, then choose Backend → Open workspace in browser.');
  en.status({message:'Installing tools',busy:true});assert.equal(en.elements.status.textContent,'Installing tools');assert.equal(en.elements.start.textContent,'Starting…');
});

test('removal: the phrase to type stays REMOVE HASKAP DATA, explained in the language; only the exact phrase is sent',async()=>{
  const hi=catalogue('hi');
  const ui=page('startup/remove.js',{code:'hi',words:hi});
  assert.equal(ui.elements['phrase-label'].textContent,words.fill(hi['Type {phrase} to confirm'],{phrase:'REMOVE HASKAP DATA'}));
  assert.match(ui.elements['phrase-label'].textContent,/REMOVE HASKAP DATA/);assert.equal(ui.document.title,hi['Remove Haskap']);
  for(const code of words.LANGUAGES)for(const key of ['Type {phrase} to confirm','Type {phrase} to confirm.','Type {phrase} exactly to confirm erasing your local data.'])assert(catalogue(code)[key].includes('{phrase}'),code+': '+key);
  ui.elements.phrase.value=hi['Remove app and local data'];await ui.elements['remove-all'].onclick();
  assert.deepEqual(ui.removed,[]);assert.equal(ui.elements.status.textContent,words.fill(hi['Type {phrase} exactly to confirm erasing your local data.'],{phrase:'REMOVE HASKAP DATA'}));
  ui.elements.phrase.value='remove haskap data';await ui.elements['remove-all'].onclick();assert.deepEqual(ui.removed,[]);
  ui.elements.phrase.value=' REMOVE HASKAP DATA ';await ui.elements['remove-all'].onclick();assert.deepEqual(ui.removed,[['all','REMOVE HASKAP DATA']]);
  const en=page('startup/remove.js',null);assert.equal(en.elements['phrase-label'].textContent,'Type REMOVE HASKAP DATA to confirm');assert.equal(en.document.title,'Remove Haskap');
});

test('the older-app dialog (macOS) is in the language main gives; English as written by default',async()=>{
  const legacy=require('../legacy.cjs'),es=catalogue('es'),t=words.create({profile:temp(),system:()=>['es-ES']}).t;const asked=[];
  const dialog={showMessageBox:async(_owner,options)=>{asked.push(options);return{response:1};}};
  const find=()=>[{path:'/Applications/Haskap.app',version:'0.2.0'}];
  await legacy.offerRemoval({dialog,shell:{},owner:null,profile:temp(),platform:'darwin',find,t});
  assert.equal(asked[0].message,es['Remove the older Haskap app?']);assert.deepEqual(asked[0].buttons,[es['Move to Trash'],es['Keep Both']]);
  assert.equal(asked[0].detail,words.fill(es['Haskap {version} is still installed at {path}. Haskap OSS replaces it and keeps your workspace, sign-ins and data. Quit the older app first if it is open.'],{version:'0.2.0',path:'/Applications/Haskap.app'}));
  await legacy.offerRemoval({dialog,shell:{},owner:null,profile:temp(),platform:'darwin',find});
  assert.equal(asked[1].message,'Remove the older Haskap app?');assert.equal(asked[1].detail,'Haskap 0.2.0 is still installed at /Applications/Haskap.app. Haskap OSS replaces it and keeps your workspace, sign-ins and data. Quit the older app first if it is open.');
});
