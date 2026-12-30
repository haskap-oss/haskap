'use strict';
// The Linux app's first start: 1 First start, 2 Check this computer, 3 Choose what to install,
// 4 Installing, 5 Set up the owner (the workspace's own page). The startup window (startup.js
// on a stand-in DOM), its host (main.cjs on stand-in Electron), setup_flow.cjs (the choice, the
// sizes, the check and the progress file), the Linux commands, the colours and the .deb.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
const flow=require('../setup_flow.cjs'),{nativeCommand}=require('../backends/linux.cjs'),runtime=require('../runtime.cjs');
const ROOT=path.resolve(__dirname,'../../..'),STARTUP=path.join(__dirname,'../startup');
const OFFER=flow.readSizes(ROOT);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const temp=()=>fs.mkdtempSync(path.join(os.tmpdir(),'haskap-setup-test-'));
const CHECK={ok:true,free_bytes:200e9,memory_bytes:64*2**30,missing_packages:[],checks:[
  {id:'system',name:'Linux on x86-64',state:'ok',required:true,value:'Ubuntu 26.04',detail:''},
  {id:'sandbox',name:'Sandbox',state:'ok',required:true,value:'works',detail:'Landlock ABI 8 and bubblewrap'},
  {id:'packages',name:'System packages',state:'ok',required:true,value:'installed',detail:''},
  {id:'chrome',name:'Google Chrome',state:'ok',required:false,value:'found',detail:'for browser checks'},
  {id:'memory',name:'Memory',state:'ok',required:false,value:'64 GB',detail:''},
  {id:'disk',name:'Free disk space',state:'ok',required:true,value:'200 GB',detail:''},
  {id:'incus',name:'Incus',state:'warn',required:false,value:'not installed',detail:'Optional. Only needed to run steps in machines of their own. Install it later with sudo apt install incus.'}]};

// ------------------------------------------------------------------ the startup window

function node(tag){return{tagName:String(tag).toUpperCase(),className:'',hidden:false,disabled:false,textContent:'',dataset:{},attributes:{},children:[],open:false,
  append(...c){this.children.push(...c);},replaceChildren(...c){this.children=c;},setAttribute(k,v){this.attributes[k]=String(v);},getAttribute(k){return this.attributes[k];},removeAttribute(k){delete this.attributes[k];}};}
// A node's text with its children's, as a person reads it.
function text(n){if(typeof n==='string')return n;return (n.textContent||'')+n.children.map(text).join('');}
function all(n,pred,out=[]){if(typeof n!=='string'){if(pred(n))out.push(n);for(const c of n.children)all(c,pred,out);}return out;}
const byClass=(n,cls)=>all(n,x=>String(x.className).split(' ').includes(cls));
const buttonNamed=(n,words)=>all(n,x=>x.tagName==='BUTTON'&&text(x)===words)[0];
function startupWindow({check=async()=>({check:CHECK,sizes:OFFER,installed:null,more:false}),install=async()=>{},words=null}={}){
  const ids=['status','log','log-empty','start','platform-requirements','requirements-title','requirements-panel','requirements','startup-state','startup-details','card','welcome-title','lead','loader','loader-text','flow','steps','first-note','footer'];
  const elements=Object.fromEntries(ids.map(id=>[id,node(id==='start'?'button':'div')]));for(const id of ['flow','steps','loader','lead','first-note'])elements[id].hidden=true;
  let onStatus;const calls={check:0,install:[],closed:0,start:0};
  calls.language=[];
  const desktop={start:async()=>{calls.start++;},check:async()=>{calls.check++;return check();},install:async size=>{calls.install.push(size);return install(size);},closeWindow:async()=>{calls.closed++;},documentation:async()=>{},onStatus:fn=>{onStatus=fn;},
    ...(words?{words:()=>words,language:async code=>{calls.language.push(code);return{...words,code:code==='auto'?'en':code};}}:{})};
  vm.runInNewContext(fs.readFileSync(path.join(STARTUP,'startup.js'),'utf8'),{document:{createElement:node,getElementById:id=>elements[id],querySelectorAll:()=>[]},window:{haskapDesktop:desktop}});
  return{el:elements,calls,status:value=>onStatus(value)};
}
const pills=ui=>ui.el.steps.children.map(p=>({words:p.textContent,on:p.dataset.on==='true'}));

test('first start: the language first, then Continue goes to the computer check, whose results and the optional Incus show',async()=>{
  const ui=startupWindow();ui.status({message:'Ready to start Haskap.',busy:false,setup:{mode:'first'}});
  assert.deepEqual(pills(ui).map(p=>p.words),['1. Language','2. Check this computer','3. Choose what to install','4. Installing','5. Set up the owner']);
  assert.equal(pills(ui).find(p=>p.on).words,'1. Language');
  assert.equal(ui.el['welcome-title'].textContent,'Choose your language');
  assert.equal(ui.el.lead.textContent,'You can change it later in Settings, System, Language.');
  const choices=byClass(ui.el.flow,'language-choice');
  assert.equal(text(choices[0]),'Automatic (this computer’s language)');assert.equal(choices[0].getAttribute('aria-pressed'),'true');
  assert.equal(ui.calls.check,0,'nothing is checked before the language');
  buttonNamed(ui.el.flow,'Continue').onclick();await tick();
  assert.equal(ui.calls.check,1);assert.equal(ui.calls.start,0,'nothing starts before a size is chosen');
  assert.equal(pills(ui).find(p=>p.on).words,'2. Check this computer');
  assert.equal(ui.el['welcome-title'].textContent,'Checking this computer');assert.equal(ui.el.lead.textContent,'The first start sets Haskap up on this computer. You choose how much to install next. Nothing has downloaded yet.');
  const rows=byClass(ui.el.flow,'checks')[0].children;
  assert.deepEqual(rows.map(r=>text(r.children[1].children[0])),['Linux on x86-64','Sandbox','Google Chrome','Memory','Free disk space','Incus'],'the packages line shows only when something is missing');
  const incus=rows.at(-1);assert.equal(text(incus.children[0]),'!');assert.equal(incus.dataset.state,'warn');
  assert.match(text(incus),/Only needed to run steps in machines of their own\. Install it later with sudo apt install incus\./);
  assert.equal(text(rows[0].children[0]),'✓');assert.match(rows[0].children[0].className,/mark-ok/);
  buttonNamed(ui.el.flow,'Continue').onclick();
  assert.equal(pills(ui).find(p=>p.on).words,'3. Choose what to install');
});

// The languages, each in its own name: a choice is the app's (main.cjs haskap:language) and is
// marked; on another platform, a first launch asks the language, then shows the Start card.
const ASK={code:'en',words:{},ask:true,choices:[{code:'en',name:'English'},{code:'he',name:'עברית'},{code:'id',name:'Bahasa Indonesia'}]};
test('the language screen: each in its own name, a choice is the app’s and is marked',async()=>{
  const ui=startupWindow({words:ASK});ui.status({setup:{mode:'first'}});
  const names=()=>byClass(ui.el.flow,'language-choice').map(b=>text(b));
  assert.deepEqual(names(),['Automatic (this computer’s language)','English','עברית','Bahasa Indonesia']);
  const hebrew=byClass(ui.el.flow,'language-choice')[2];assert.equal(hebrew.lang,'he');
  await hebrew.onclick();await tick();
  assert.deepEqual(ui.calls.language,['he']);
  assert.deepEqual(byClass(ui.el.flow,'language-choice').map(b=>b.getAttribute('aria-pressed')),['false','false','true','false']);
  buttonNamed(ui.el.flow,'Continue').onclick();await tick();assert.equal(ui.calls.check,1);
});

test('another platform’s first launch asks the language, then shows the Start card',async()=>{
  const ui=startupWindow({words:ASK});ui.status({message:'Ready to start Haskap.',busy:false,setup:{mode:'plain'}});
  assert.equal(ui.el['welcome-title'].textContent,'Choose your language');assert.equal(ui.el.steps.hidden,true);
  assert.equal(ui.el['startup-state'].hidden,true);
  buttonNamed(ui.el.flow,'Continue').onclick();
  assert.equal(ui.el['welcome-title'].textContent,'An open-source software factory');assert.equal(ui.el['welcome-title'].hidden,false);assert.equal(ui.el['startup-state'].hidden,false);
  assert.equal(ui.el.flow.hidden,true);
});

test('a required check that fails stops at step 2 and says what to do',async()=>{
  const failing={...CHECK,ok:false,checks:CHECK.checks.map(c=>c.id==='packages'?{...c,state:'fail',value:'bubblewrap missing',detail:'Install them in a terminal with: sudo apt install bubblewrap (reinstalling the Haskap package installs those it depends on), then check again.'}:c)};
  const ui=startupWindow({check:async()=>({check:failing,sizes:OFFER,installed:null})});ui.status({message:'',busy:false,setup:{mode:'first'}});
  await ui.el.start.onclick();await tick();
  assert.equal(buttonNamed(ui.el.flow,'Continue'),undefined);
  assert.match(text(ui.el.flow),/sudo apt install bubblewrap/);assert.match(text(ui.el.flow),/cannot be installed on this computer yet/);
  buttonNamed(ui.el.flow,'Check again').onclick();await tick();assert.equal(ui.calls.check,2);
});

test('the three sizes: Medium is the default, each says its size from install_sizes.json, what it is and whether it fits',async()=>{
  const ui=startupWindow();ui.status({setup:{mode:'first'}});await ui.el.start.onclick();await tick();buttonNamed(ui.el.flow,'Continue').onclick();
  assert.equal(ui.el['welcome-title'].textContent,'How much should Haskap install?');
  const options=byClass(ui.el.flow,'size');assert.deepEqual(options.map(o=>o.dataset.size),['light','medium','full']);
  assert.deepEqual(options.map(o=>o.attributes['aria-checked']),['false','true','false']);
  assert.match(text(options[1]),/MediumDefault/);
  const gb=n=>n>=10e9?Math.round(n/1e9)+' GB':(n/1e9).toFixed(1)+' GB';
  for(const [i,id] of ['light','medium','full'].entries())assert.match(text(options[i]),new RegExp('about '+gb(OFFER.sizes[id].bytes)));
  const lightPicked=OFFER.sizes.light.entries.length-OFFER.sizes.light.for_agents.length;
  assert.match(text(options[0]),new RegExp('The model clients, '+lightPicked+' catalog entries hand-picked across the shelves that run on a model connection alone, what Haskap’s own agents need, and voice input\\.'));
  const picked=OFFER.sizes.medium.entries.length-OFFER.sizes.medium.for_agents.length;
  assert(OFFER.sizes.medium.for_agents.length>0&&OFFER.sizes.light.sources.length>0,'what Haskap’s own agents need is said by the size data');
  assert.match(text(options[1]),new RegExp(picked+' everyday catalog entries across the shelves'));
  assert.match(text(options[2]),/Fits: 200 GB free on this computer\./);
  const install=buttonNamed(ui.el.flow,'Install Medium (about '+gb(OFFER.sizes.medium.bytes)+')');assert(install,'the button names the size and its bytes');
  const box=byClass(ui.el.flow,'what')[0];assert.match(text(box),/Medium includes/);assert.equal(box.children.some(c=>text(c)==='Not included'),false,'Medium leaves out only catalog entries, said by its count');
  assert.match(text(box),new RegExp('Which catalog entries \\('+OFFER.sizes.medium.entries.length+'\\)'));
  assert.match(text(box),/Claude Code \(non-free\)/,'non-free entries are labelled where they are listed');
  assert.match(text(ui.el.flow),/Some entries are labelled non-free/);
  options[2].onclick();assert(buttonNamed(ui.el.flow,'Install Full (about '+gb(OFFER.sizes.full.bytes)+')'));
  assert.equal(byClass(ui.el.flow,'what')[0].children.some(c=>text(c)==='Not included'),false,'Full leaves nothing out');
  // The Experiments' checkbox: ticked, it adds nothing to what is installed, and says what the first call downloads.
  const pick=()=>byClass(ui.el.flow,'experiments-pick')[0];assert.match(text(pick()),/Also turn on the Experiments/);
  assert.match(text(pick()),new RegExp('Nothing more is downloaded now.*about '+Math.round(OFFER.experiments.call_bytes/1e6)+' MB'));
  const box2=pick().children[0];box2.checked=true;box2.onchange();
  assert(buttonNamed(ui.el.flow,'Install Full (about '+gb(OFFER.sizes.full.bytes)+')'),'the size stays the same');
});

test('a size that does not fit says so and cannot be installed',async()=>{
  const small={...CHECK,free_bytes:20e9};const ui=startupWindow({check:async()=>({check:small,sizes:OFFER,installed:null})});
  ui.status({setup:{mode:'first'}});await ui.el.start.onclick();await tick();buttonNamed(ui.el.flow,'Continue').onclick();
  const medium=byClass(ui.el.flow,'size')[1],fit=byClass(medium,'fit')[0];
  assert.equal(fit.dataset.fits,'false');assert.match(text(fit),/Needs about \d+ GB free; this computer has 20 GB\./);
  assert.equal(all(ui.el.flow,x=>x.id==='install')[0].disabled,true);
  byClass(ui.el.flow,'size')[0].onclick();assert.equal(all(ui.el.flow,x=>x.id==='install')[0].disabled,false,'Light fits');
});

// A progress file as setup writes it, read by setup_flow as the host does.
function progressFrom(file,chosen='medium'){const data=temp();fs.mkdirSync(path.join(data,'state'));fs.writeFileSync(path.join(data,'state','setup-progress.json'),JSON.stringify(file));return flow.progressView(OFFER,chosen,flow.readProgress(data));}

test('installing: the rows, the bar and the percent are what the progress file says',async()=>{
  const ui=startupWindow();ui.status({setup:{mode:'first'}});await ui.el.start.onclick();await tick();buttonNamed(ui.el.flow,'Continue').onclick();
  all(ui.el.flow,x=>x.id==='install')[0].onclick();await tick();
  assert.deepEqual(ui.calls.install,['medium']);assert.equal(ui.el['welcome-title'].textContent,'Installing Medium');
  assert.equal(pills(ui).find(p=>p.on).words,'4. Installing');assert.equal(ui.el.loader.hidden,false);
  const parts=OFFER.sizes.medium.parts;
  const progress=progressFrom({format:1,size:'medium',state:'installing',percent:0,parts:[{id:'haskap',state:'done',bytes:0,done_bytes:0},{id:'clients',state:'active',bytes:parts[1].bytes,done_bytes:500e6},{id:'documents',state:'waiting',bytes:parts[2].bytes,done_bytes:0}]});
  ui.status({busy:true,message:'Installing Haskap…',setup:{mode:'resume',size:'medium',installing:true},progress});
  const rows=byClass(ui.el.flow,'parts')[0].children;
  assert.equal(rows.length,parts.length);
  // The clients' total is the size data's (config/install_sizes.json), between 1 and 10 GB, so
  // the page writes it with one decimal: it moves with the pinned clients' sizes.
  assert.ok(parts[1].bytes>=1e9&&parts[1].bytes<10e9,String(parts[1].bytes));
  assert.deepEqual(rows.map(r=>text(byClass(r,'part-state')[0])),['done','500 MB of '+(parts[1].bytes/1e9).toFixed(1)+' GB',...parts.slice(2).map(()=>'waiting')]);
  assert(parts.some(p=>p.id==='voice'&&p.bytes>0),'voice input is a part of it');
  assert.match(text(rows[0]),/^✓Haskap and its Python environment/);
  assert.equal(all(rows[1],x=>x.tagName==='PROGRESS').length,1,'the active part has its own bar');
  const bar=byClass(ui.el.flow,'overall')[0];assert.equal(bar.value,progress.percent);
  assert.equal(text(byClass(ui.el.flow,'overall-said')[0]),progress.percent+'% · working out the time left','no time is made up before setup has moved');
  assert.equal(all(ui.el.flow,x=>x.tagName==='BUTTON'&&x.textContent==='Close the window').length,0,'the window closes with its own control');
  // A part at its ceiling, still writing: Finishing, its bar moving (no value).
  const fin=progressFrom({format:1,size:'medium',state:'installing',percent:5,parts:[{id:'haskap',state:'done',bytes:0,done_bytes:0},{id:'clients',state:'active',bytes:parts[1].bytes,done_bytes:parts[1].bytes,finishing:true}]});
  ui.status({busy:true,message:'Installing Haskap…',setup:{mode:'resume',size:'medium',installing:true},progress:fin});
  const finRow=byClass(ui.el.flow,'parts')[0].children[1];assert.equal(text(byClass(finRow,'part-state')[0]),'Finishing…');
  assert.equal(all(finRow,x=>x.tagName==='PROGRESS')[0].value,undefined,'a moving bar, no number');
  // Stopped: what finished is kept, and Try again installs the same size.
  ui.status({busy:false,message:'Installing could not finish. It picks up where it left off when you try again; see Startup details.',setup:{mode:'resume',size:'medium',installing:true,failed:true},progress});
  assert.equal(ui.el['startup-details'].open,true);assert.match(text(ui.el.flow),/picks up where it left off/);
  buttonNamed(ui.el.flow,'Try again').onclick();await tick();assert.deepEqual(ui.calls.install,['medium','medium']);
  // Done: step 5, the workspace's owner setup.
  ui.status({busy:false,message:'Haskap’s workspace is ready.',setup:{mode:'installed',size:'medium',installed:'medium',installing:false}});
  assert.equal(pills(ui).find(p=>p.on).words,'5. Set up the owner');assert.match(ui.el.lead.textContent,/Gmail address, a Haskap password, a Gmail app password/);
});

// Every part done while Haskap still starts (busy): step 5 at once, "Opening the workspace", not
// the finished bars until the workspace opens and this window closes.
test('installing done: step 5 shows while Haskap starts, before the workspace opens',async()=>{
  const ui=startupWindow();ui.status({setup:{mode:'first'}});await ui.el.start.onclick();await tick();buttonNamed(ui.el.flow,'Continue').onclick();
  all(ui.el.flow,x=>x.id==='install')[0].onclick();await tick();
  const done=progressFrom({format:1,size:'medium',state:'done',percent:100,parts:OFFER.sizes.medium.parts.map(p=>({id:p.id,state:'done',bytes:p.bytes,done_bytes:p.bytes}))});
  ui.status({busy:true,message:'Installing Haskap…',setup:{mode:'resume',size:'medium',installing:true},progress:done});
  assert.equal(pills(ui).find(p=>p.on).words,'5. Set up the owner');
  assert.equal(ui.el.loader.hidden,false);assert.match(ui.el['loader-text'].getAttribute('aria-label'),/Opening the workspace/);
});

test('a reopened window with an install under way shows step 4 at once',()=>{
  const ui=startupWindow();const progress=progressFrom({format:1,size:'full',state:'installing',parts:[{id:'haskap',state:'done'}]},'full');
  ui.status({busy:true,setup:{mode:'resume',size:'full',installing:true},progress});
  assert.equal(ui.el['welcome-title'].textContent,'Installing Full');assert.equal(byClass(ui.el.flow,'parts')[0].children.length,OFFER.sizes.full.parts.length);
});

test('Install more…: the sizes installed already are marked, and only a larger one installs',async()=>{
  const ui=startupWindow({check:async()=>({check:CHECK,sizes:OFFER,installed:'medium',more:true})});
  ui.status({busy:false,setup:{mode:'more',installed:'medium'}});await tick();
  assert.equal(ui.el['welcome-title'].textContent,'Install more');assert.match(ui.el.lead.textContent,/only adds/);
  const options=byClass(ui.el.flow,'size');assert.deepEqual(options.map(o=>o.disabled),[true,true,false]);
  assert.equal(text(byClass(options[0],'fit')[0]),'Installed');assert.equal(options[2].attributes['aria-checked'],'true');
  all(ui.el.flow,x=>x.id==='install')[0].onclick();await tick();assert.deepEqual(ui.calls.install,['full']);
});

test('the classic window is unchanged on other platforms and once installed',()=>{
  for(const setup of [undefined,{mode:'plain'},{mode:'installed',installed:'light'}]){
    const ui=startupWindow();ui.status({message:'Ready to start Haskap.',busy:false,setup});
    assert.equal(ui.el.steps.hidden,true);assert.equal(ui.el['first-note'].hidden,true);
    void ui.el.start.onclick();assert.equal(ui.calls.start,1);assert.equal(ui.calls.check,0);
  }
});

// ------------------------------------------------------------------ the host

function host({profile,launch=async()=> 'http://127.0.0.1:8765/#setup=private',focused=false}={}){
  const windows=[],handlers=new Map(),launches=[],notes=[],cleaned=[];let menu;
  class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler(){},setPermissionCheckHandler(){},webRequest:{onBeforeRequest(){},onHeadersReceived(){}},on(){},removeListener(){}};this.sent=[];this.webContents.send=(channel,value)=>this.sent.push({channel,...value});this.webContents.getURL=()=>this.url||'';this.webContents.setWindowOpenHandler=()=>{};this.visible=true;this.focused=focused;this.destroyed=false;windows.push(this);}
    isDestroyed(){return this.destroyed;}loadURL(url){this.url=url;return Promise.resolve();}show(){this.visible=true;}hide(){this.visible=false;}focus(){this.focused=true;}isVisible(){return this.visible;}isFocused(){return this.focused;}isMinimized(){return false;}flashFrame(){}
    close(){const e={prevented:false,preventDefault(){this.prevented=true;}};this.emit('close',e);if(!e.prevented){this.destroyed=true;this.emit('closed');}return e;}}
  class Note extends EventEmitter{constructor(options){super();this.options=options;notes.push(this);}show(){this.shown=true;}static isSupported(){return true;}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:false,setPath(){},getPath:()=>profile,requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){}});
  const electron={app,BrowserWindow:Window,Notification:Note,Menu:{buildFromTemplate:x=>x,setApplicationMenu:value=>{menu=value;}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(name,fn)=>handlers.set(name,fn),on:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async()=>{}}};
  const stub={backendFor:()=>'native',stopLocal:async()=>{},removeOldCopies:async(data,keep)=>{cleaned.push(keep);return[];},prepareRoot:()=>ROOT,launch:async(root,action,options)=>{launches.push({action,size:options.size||null});return launch(root,action,options);}};
  const main=path.join(__dirname,'../main.cjs');
  const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?stub:name==='./policy.cjs'?require('../policy.cjs'):name==='./updater.cjs'?require('../updater.cjs'):name==='./removal.cjs'?{}:name==='./legacy.cjs'?{offerRemoval:async()=>'skipped'}:name==='./words.cjs'?require('../words.cjs'):name==='./login_start.cjs'?require('../login_start.cjs'):name==='./setup_flow.cjs'?flow:name==='./signin.cjs'?{...require('../signin.cjs'),openTerminal:async()=>({})}:require(name),__dirname:path.dirname(main),process:{platform:'linux',env:{HASKAP_SKIP_LEGACY_CHECK:'1'},resourcesPath:'',execPath:process.execPath,pid:1},setTimeout,URL,Response,console};
  vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});
  const event=()=>{const w=windows.filter(x=>!x.destroyed&&String(x.url).startsWith('haskap://startup/')).at(-1);return{sender:w.webContents,senderFrame:w.webContents.mainFrame};};
  // The startup page's last status (a page load replays the current one, as the window does).
  const last=()=>{if(!windows[0].sent.length)windows[0].webContents.emit('did-finish-load');return windows[0].sent.filter(m=>m.channel==='haskap:status').at(-1);};
  return{windows,handlers,launches,notes,cleaned,event,last,get menu(){return menu;}};
}
const findItem=(menu,id)=>{for(const item of menu){if(item.id===id)return item;const c=item.submenu&&findItem(item.submenu,id);if(c)return c;}return null;};

test('host: a first start runs nothing until a size is chosen; the check and the sizes come through validated',async()=>{
  const profile=temp();const h=host({profile,launch:async(_r,action)=>action==='check'?'noise\n'+JSON.stringify({...CHECK,checks:[...CHECK.checks,{id:'evil',state:'ok'}]}):'http://127.0.0.1:8765/#setup=x'});await tick();
  assert.equal(h.launches.length,0);assert.equal(h.last().setup.mode,'first');
  await h.handlers.get('haskap:start')(h.event());assert.equal(h.launches.length,0,'Start before a size runs nothing');
  const got=await h.handlers.get('haskap:check')(h.event());
  assert.deepEqual(h.launches,[{action:'check',size:null}]);assert.equal(got.check.checks.length,7,'unknown checks are dropped');
  assert.equal(got.sizes.sizes.medium.parts.length,OFFER.sizes.medium.parts.length);
  assert.throws(()=>h.handlers.get('haskap:install')(h.event(),'everything'),/Unknown install size/);
  assert.throws(()=>h.handlers.get('haskap:install')({sender:h.windows[0].webContents,senderFrame:{url:'https://evil.example/'}},'light'));
  assert.equal(findItem(h.menu,'install-more').enabled,false,'nothing to add to yet');
});

test('host: installing records the size first, so a closed or restarted app resumes it; closing the window hides it',async()=>{
  const profile=temp();let finish;const gate=new Promise(resolve=>{finish=resolve;});
  const h=host({profile,launch:async(_r,action)=>{if(action==='run'){await gate;return 'http://127.0.0.1:8765/#setup=x';}return '';}});await tick();
  const pending=h.handlers.get('haskap:install')(h.event(),'light');await tick();
  assert.deepEqual(h.launches,[{action:'run',size:'light'}]);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(profile,'install-choice.json'),'utf8')),{size:'light',state:'installing',installed:null,experiments:false});
  assert.equal(h.last().setup.installing,true);assert.equal(h.last().progress.rows.length,OFFER.sizes.light.parts.length);
  const e=h.windows[0].close();assert.equal(e.prevented,true,'closing the window does not stop installing');assert.equal(h.windows[0].visible,false);
  // The app restarted while installing: the same size carries on by itself.
  const again=host({profile,launch:async()=>new Promise(()=>{})});await tick();await tick();
  assert.deepEqual(again.launches,[{action:'run',size:'light'}]);assert.equal(again.last().setup.size,'light');
  finish();await pending;
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(profile,'install-choice.json'),'utf8')),{size:'light',state:'installed',installed:'light',experiments:false});
  assert.equal(h.windows.length,2,'the workspace opens on the owner setup link');assert.equal(h.windows[1].url,'http://127.0.0.1:8765/#setup=x');
  assert.deepEqual(h.cleaned,[ROOT],'earlier versions\' copies are removed once it runs from this one');
  assert.equal(h.notes.length,1);assert.equal(h.notes[0].options.title,'Haskap is installed');assert.equal(h.notes[0].shown,true);
});

test('host: no notification when the window is in front; later starts keep the size; Install more… adds a larger one',async()=>{
  const profile=temp();const h=host({profile,focused:true});await tick();
  await h.handlers.get('haskap:install')(h.event(),'medium');assert.equal(h.notes.length,0);
  // A later start: straight to the workspace with the installed size.
  const later=host({profile});await tick();assert.equal(later.last().setup.mode,'installed');
  await later.handlers.get('haskap:start')(later.event());assert.deepEqual(later.launches,[{action:'run',size:'medium'}]);
  const more=findItem(later.menu,'install-more');assert.equal(more.label,'Install more…');assert.equal(more.enabled,true);
  more.click();assert.equal(later.last().setup.mode,'more');assert.equal(later.last().setup.installed,'medium');
  await later.handlers.get('haskap:install')(later.event(),'full');
  assert.deepEqual(later.launches.at(-1),{action:'run',size:'full'});
  assert.equal(JSON.parse(fs.readFileSync(path.join(profile,'install-choice.json'),'utf8')).installed,'full');
  assert.equal(later.windows[0].destroyed,true,'with the workspace open, the startup window closes when the added size is installed');
  // A smaller size later never lowers what is recorded as installed.
  findItem(later.menu,'install-more').click();
  await later.handlers.get('haskap:install')(later.event(),'light');
  assert.equal(JSON.parse(fs.readFileSync(path.join(profile,'install-choice.json'),'utf8')).installed,'full');
});

test('host: a failed install keeps the choice to resume and says it picks up where it left off',async()=>{
  const profile=temp();const h=host({profile,launch:async()=>{throw Error('network down');}});await tick();
  await h.handlers.get('haskap:install')(h.event(),'medium');
  assert.equal(JSON.parse(fs.readFileSync(path.join(profile,'install-choice.json'),'utf8')).state,'installing');
  const last=h.last();assert.equal(last.setup.failed,true);assert.equal(last.busy,false);assert.match(last.message,/could not finish.*picks up where it left off/);assert.match(last.log,/network down/);
});

// ------------------------------------------------------------------ setup_flow, commands

test('setup_flow: the check output is reduced to known checks and plain words',()=>{
  const got=flow.parseCheck('some line\n'+JSON.stringify({ok:true,free_bytes:5,memory_bytes:'x',missing_packages:['bubblewrap','rm -rf /'],checks:[{id:'sandbox',state:'fail',required:true,name:'Sandbox\u0007',value:'x'.repeat(500),detail:'d'},{id:'other',state:'ok'},{id:'chrome',state:'boom'}]}));
  assert.equal(got.ok,false,'a failing required check is not ok whatever ok says');assert.equal(got.checks.length,1);assert.equal(got.checks[0].name,'Sandbox');assert.equal(got.checks[0].value.length,120);
  assert.equal(got.memory_bytes,0);assert.deepEqual(got.missing_packages,['bubblewrap']);
  assert.throws(()=>flow.parseCheck('not json'),/no result/);
});

test('setup_flow: the choice, the modes and a progress file of another size',()=>{
  const profile=temp(),data=temp();
  assert.deepEqual(flow.mode(profile,data),{mode:'first',size:null,installed:null});
  fs.mkdirSync(path.join(data,'toolchains'));assert.equal(flow.mode(profile,data).mode,'installed','an earlier installation runs as before');
  flow.writeChoice(profile,{size:'full',state:'installing',installed:'light'});assert.deepEqual(flow.mode(profile,data),{mode:'resume',size:'full',installed:'light',experiments:false});
  // The Experiments chosen with a size are kept with the choice, so a resumed install has them too.
  flow.writeChoice(profile,{size:'full',state:'installing',installed:'light',experiments:true});assert.equal(flow.mode(profile,data).experiments,true);
  flow.writeChoice(profile,{size:'full',state:'installing',installed:'light'});
  assert.throws(()=>flow.writeChoice(profile,{size:'huge',state:'installing'}),/Unknown/);
  fs.writeFileSync(path.join(profile,'install-choice.json'),'{"size":"../x","state":"installed"}');assert.equal(flow.readChoice(profile),null);
  const view=progressFrom({size:'light',state:'done',parts:[]},'medium');assert.equal(view.rows.every(r=>r.state==='waiting'),true,'a file of another size counts as nothing');
  assert.equal(progressFrom({size:'medium',state:'done',parts:[]}).percent,100);
  assert.equal(flow.larger('light','full'),'full');assert.equal(flow.larger('medium','light'),'medium');
});

test('Linux commands: the check and a size are fixed arguments; other backends refuse them',()=>{
  assert.deepEqual(nativeCommand('/r','check'),{command:'/bin/bash',args:['/r/setup.sh','check','--json']});
  assert.deepEqual(nativeCommand('/r','run',{size:'medium'}),{command:'/bin/bash',args:['/r/setup.sh','run','--no-browser','--size','medium']});
  assert.deepEqual(nativeCommand('/r','run'),{command:'/bin/bash',args:['/r/setup.sh','run','--no-browser']});
  assert.deepEqual(nativeCommand('/r','run',{size:'light',experiments:true}).args.slice(-3),['--size','light','--experiments']);
  assert.deepEqual(nativeCommand('/r','run',{experiments:true}).args,['/r/setup.sh','run','--no-browser'],'only with a size');
  assert.throws(()=>nativeCommand('/r','run',{size:'--required-only'}),/Unknown install size/);
  assert.throws(()=>nativeCommand('/r','stop',{size:'light'}),/Unknown install size/);
  assert.deepEqual(runtime.commandFor('/r','run',{platform:'linux',arch:'x64',machine:'x86_64',size:'full'}).args.slice(-2),['--size','full']);
  assert.throws(()=>runtime.commandFor('/r','check',{platform:'win32',arch:'x64',machine:'x86_64',backend:'docker',python:{command:'py',prefix:[]}}),/native Linux only/);
  assert.throws(()=>runtime.commandFor('/r','run',{platform:'win32',arch:'x64',machine:'x86_64',backend:'docker',python:{command:'py',prefix:[]},size:'light'}),/native Linux only/);
});

test('the startup bridge stays minimal: fixed actions, and install takes one of three sizes',async()=>{
  let exposed;const invoked=[];
  vm.runInNewContext(fs.readFileSync(path.join(STARTUP,'preload.cjs'),'utf8'),{require:()=>({contextBridge:{exposeInMainWorld:(_n,api)=>{exposed=api;}},ipcRenderer:{invoke:(...a)=>{invoked.push(a);return Promise.resolve();},on(){},removeListener(){}}})});
  assert.deepEqual(Object.keys(exposed).sort(),['cancelRemove','check','closeWindow','documentation','install','language','onRemoveRequest','onStatus','onWords','remove','start','words']);
  // words: what main gave on haskap:words (the language's catalogue, plain text only); English when it gave nothing.
  assert.deepEqual(structuredClone(exposed.words()),{code:'en',words:{}});
  await exposed.install('medium');await assert.rejects(exposed.install('medium; rm'),/Unknown install size/);
  await exposed.check();await exposed.closeWindow();
  // language: the first start's choice, a string only (main.cjs checks it is one of the languages).
  await exposed.language('he');await assert.rejects(exposed.language({code:'he'}),/Unknown language/);
  assert.deepEqual(invoked,[['haskap:install','medium',false],['haskap:check'],['haskap:close-window'],['haskap:language','he']]);
});

// ------------------------------------------------------------------ the look and the package

test('colours: the logo’s berries in light and dark, berry buttons, outlines and bars, leaf checkmarks',()=>{
  const css=fs.readFileSync(path.join(STARTUP,'startup.css'),'utf8');
  for(const token of ['--berry:#5E63AE','--berry-light:#94AAD6','--berry-deep:#2E2350','--berry-tint:#E7EAF6','--leaf:#5F8150','--on-berry:#FFF'])assert(css.includes(token),token);
  const dark=css.match(/@media\(prefers-color-scheme:dark\)\{:root\{--berry:[^}]*\}\}/)[0];
  for(const token of ['--berry:#8C93E0','--berry-light:#B7C6EC','--berry-tint:#262A44','--leaf:#9CC08A','--on-berry:#15172A'])assert(dark.includes(token),token);
  assert.match(css,/--berry-shade:color-mix\(in srgb,#5E63AE 78%,#2E2350\)/,'buttons shade toward deep plum');
  assert.match(css,/\.size\[aria-checked="true"\][^{]*\{border-color:var\(--berry\);box-shadow:0 0 0 1px var\(--berry\) inset;background:var\(--berry-tint\)\}/);
  assert.match(css,/\.steps li\[data-on="true"\]\{background:var\(--berry-tint\);border-color:var\(--berry\)/);
  assert.match(css,/progress::-webkit-progress-value\{background:var\(--berry\)/);assert.match(css,/\.documentation-actions button\{[^}]*color:var\(--berry\)/);
  assert.match(css,/\.mark-ok\{color:var\(--leaf\)\}/);assert.doesNotMatch(css,/#4D6797/i);
});

test('the loader is Haskap working exactly as the app draws it: its two arcs and stepping dots, stilled for reduced motion, within the CSP',()=>{
  const html=fs.readFileSync(path.join(STARTUP,'index.html'),'utf8'),css=fs.readFileSync(path.join(STARTUP,'startup.css'),'utf8');
  const app=fs.readFileSync(path.join(STARTUP,'..','..','..','harness','ui','index.html'),'utf8');
  assert.match(html,/<div id="loader" class="loader" hidden><span class="ui-twin-mini" aria-hidden="true"><span class="ui-arc ui-arc-a"><\/span><span class="ui-arc ui-arc-b"><\/span><\/span>/);
  // The status line's busy mark is the same two arcs, never a single ring.
  assert.match(html,/<div class="status-line"><span class="ui-twin-mini status-arcs" aria-hidden="true"><span class="ui-arc ui-arc-a"><\/span><span class="ui-arc ui-arc-b"><\/span><\/span><p id="status"/);
  assert.doesNotMatch(css,/#status::before/,'no one-ring spinner');
  // The arcs' own rules, the same as the app's (harness/ui/index.html UI_LOADING_CSS).
  const rule=(text,sel)=>{const i=text.indexOf(sel);assert(i>=0,sel);return text.slice(i,text.indexOf('}',i)+1);};
  assert.equal(rule(css,'.ui-arc{display:block'),rule(app,'.ui-arc{display:block'));
  for(const [mine,theirs] of [['.ui-arc-a{width:20px','.ui-arc-a{background'],['.ui-arc-b{width:14px','.ui-arc-b{background']]){
    const m=rule(css,mine),t=rule(app,theirs);
    assert(m.includes(t.slice(t.indexOf('{')+1,-1)),mine+' draws as the app\'s '+theirs);}
  assert(css.includes('.ui-twin-mini .ui-arc{--w:2px}')&&app.includes('.ui-twin-mini .ui-arc{--w:2px}'),'the small arcs\' ring, as the app\'s');
  for(const k of ['@keyframes ui-arc-spin{to{transform:rotate(360deg)}}','@keyframes ui-arc-back{to{transform:rotate(-360deg)}}','@keyframes ui-dot2{0%{opacity:0}33%,100%{opacity:1}}'])assert(css.includes(k)&&app.includes(k),k);
  assert.match(css,/@media \(prefers-reduced-motion:reduce\)\{\.ui-arc\{animation:none\}/);
  // The window's CSP: no inline style or script.
  assert.doesNotMatch(html,/\sstyle=|<style|<script>|\son[a-z]+="/);
  assert.match(html,/script-src 'self'; style-src 'self'/);
});

test('the .deb depends on the system packages setup.sh needs, and suggests Incus',()=>{
  const deb=require('../package.json').build.deb,setup=fs.readFileSync(path.join(ROOT,'setup.sh'),'utf8');
  const need=setup.match(/^NEED_PKGS=\(([^)]*)\)/m)[1].split(/\s+/).filter(Boolean);
  // tar and coreutils are Essential in Debian: always installed, never declared.
  for(const pkg of [...need.filter(p=>!['tar','coreutils'].includes(p)),'ca-certificates'])assert(deb.depends.includes(pkg),pkg);
  assert(deb.depends.includes('xdg-utils'));assert.deepEqual(deb.fpm,['--deb-suggests=incus']);assert(!('suggests' in deb));assert(!deb.depends.some(d=>/incus/.test(d)));
  assert(require('../package.json').build.files.includes('setup_flow.cjs'));
});
