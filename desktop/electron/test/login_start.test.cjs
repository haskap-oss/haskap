'use strict';
// Start Haskap when I log in (login_start.cjs, main.cjs), in a config folder of the test's own: off until
// the person turns it on; the autostart file starts this app and nothing else, whatever its path; off
// removes exactly that file, a file the person changed is kept, and the state is what is really there; an
// app that moved mends its own entry only; the login start opens no window in the person's face, and says
// so when it could not start; an update's restart is not a login start; removing the app removes it.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
const L=require('../login_start.cjs');
const tick=()=>new Promise(resolve=>setTimeout(resolve,5));
// A home of the test's own with a program at each of names. Returns: {home, bin(name), make(options)}.
function world(...names){
  const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-login-'));
  const bin=name=>path.join(home,name);
  for(const n of names){fs.mkdirSync(path.dirname(bin(n)),{recursive:true});fs.writeFileSync(bin(n),'#!/bin/sh\n',{mode:0o755});}
  const make=(o={})=>L.create({app:{isPackaged:true},userData:path.join(home,'profile'),platform:'linux',env:{XDG_CONFIG_HOME:path.join(home,'config')},execPath:bin(names[0]),home,...o});
  return{home,bin,make};
}
const text=l=>fs.readFileSync(l.file,'utf8');

test('off until it is turned on; on writes one entry of this app, off removes exactly that',()=>{
  const w=world('opt/Haskap OSS/haskap-desktop'),l=w.make();
  assert.deepEqual(l.state(),{can:true,on:false});assert(!fs.existsSync(path.join(w.home,'config')));
  assert.equal(l.file,path.join(w.home,'config','autostart','haskap-desktop.desktop'));
  assert.deepEqual(l.set(true),{can:true,on:true});
  assert.deepEqual(text(l).split('\n'),['[Desktop Entry]','Type=Application','Name=Haskap OSS','Icon=haskap-desktop','TryExec='+w.bin('opt/Haskap OSS/haskap-desktop'),'Exec="'+w.bin('opt/Haskap OSS/haskap-desktop')+'" --at-login','Terminal=false','']);
  const other=path.join(path.dirname(l.file),'other.desktop');fs.writeFileSync(other,'x');
  assert.deepEqual(l.set(false),{can:true,on:false});assert.deepEqual(fs.readdirSync(path.dirname(l.file)),['other.desktop']);
  assert.deepEqual(l.set(false),{can:true,on:false});
});
test('without XDG_CONFIG_HOME it is ~/.config; an AppImage starts itself, not its mounted copy',()=>{
  const w=world('mnt/haskap-desktop','Apps/Haskap.AppImage'),l=w.make({env:{APPIMAGE:w.bin('Apps/Haskap.AppImage'),XDG_CONFIG_HOME:'relative'}});
  l.set(true);assert.equal(l.file,path.join(w.home,'.config','autostart',L.NAME));assert.equal(L.program(text(l)),w.bin('Apps/Haskap.AppImage'));
});
test('any path is one argument, read back as it was',()=>{
  for(const p of ['/opt/a b/x','/o"p$t/`x`','/back\\slash/x','/100%/x','/né/x','/two\nlines/x']){
    const e=L.entry(p);assert.equal(L.program(e),p);assert.equal(L.program(e.replace(/^TryExec=.*\n/m,'')),p);assert.equal(e.split('\n').length,8,p);}
});
test('a file the person changed, disabled or removed is respected, and the state is the true one',()=>{
  const w=world('app/haskap-desktop'),l=w.make();l.set(true);
  const changed=text(l)+'X-GNOME-Autostart-Delay=60\n';fs.writeFileSync(l.file,changed);
  assert.equal(l.state().on,true);assert.equal(l.set(false).on,false);
  assert.equal(L.field(text(l),'Hidden'),'true');assert(text(l).includes('X-GNOME-Autostart-Delay=60'));
  assert.equal(l.set(true).on,true);assert.equal(text(l),changed);
  // The desktop's own switch turned it off; then the person deleted it.
  fs.writeFileSync(l.file,text(l)+'X-GNOME-Autostart-enabled=false\n');assert.equal(l.state().on,false);
  fs.rmSync(l.file);assert.equal(l.state().on,false);assert.equal(l.repair(),false);assert(!fs.existsSync(l.file));
});
test('an app that moved mends its own entry; not a changed one, nor that of a copy still there',()=>{
  const w=world('old/haskap-desktop','new/haskap-desktop'),old=w.make(),now=w.make({execPath:w.bin('new/haskap-desktop')});
  assert.equal(now.repair(),false);old.set(true);assert.equal(old.repair(),false);
  assert.equal(now.repair(),false,'the other copy is still where it was');
  fs.rmSync(w.bin('old/haskap-desktop'));assert.equal(now.state().on,false,'it would start nothing');
  assert.equal(now.repair(),true);assert.equal(L.program(text(now)),w.bin('new/haskap-desktop'));assert.equal(now.state().on,true);
  now.set(false);assert(!fs.existsSync(now.file));
  // Changed by the person and then broken: only turning it on again mends it, keeping their line.
  fs.writeFileSync(w.bin('old/haskap-desktop'),'',{mode:0o755});old.set(true);fs.appendFileSync(old.file,'Comment=mine\n');fs.rmSync(w.bin('old/haskap-desktop'));
  assert.equal(now.repair(),false);assert.equal(now.set(true).on,true);
  assert(text(now).includes('Comment=mine'));assert.equal(L.program(text(now)),w.bin('new/haskap-desktop'));assert.equal(text(now).match(/Exec=/g).length,2);
});
test('removing the app takes its own entry only',()=>{
  const w=world('app/haskap-desktop'),l=w.make();l.set(true);l.remove();assert(!fs.existsSync(l.file));
  l.set(true);fs.appendFileSync(l.file,'Comment=mine\n');l.remove();assert(fs.existsSync(l.file));
});
test('a copy run from its source cannot set it',()=>{
  const w=world('electron'),l=w.make({app:{isPackaged:false}});assert.deepEqual(l.set(true),{can:false,on:false});assert(!fs.existsSync(l.file));
});
test('Mac and Windows use the login item of the system, and show what it says',()=>{
  const w=world('x');let item={openAtLogin:false};const calls=[];
  const app={isPackaged:true,setLoginItemSettings:s=>{calls.push(s);item={...item,openAtLogin:s.openAtLogin,executableWillLaunchAtLogin:s.openAtLogin};},getLoginItemSettings:()=>item};
  const win=w.make({app,platform:'win32'});assert.deepEqual(win.state(),{can:true,on:false});assert.deepEqual(win.set(true),{can:true,on:true});
  assert.deepEqual(calls,[{openAtLogin:true,args:['--at-login']}]);
  item.executableWillLaunchAtLogin=false;assert.equal(win.state().on,false,'turned off in the Task Manager');
  assert.equal(win.atLogin(['Haskap.exe']),false);assert.equal(win.atLogin(['Haskap.exe','--at-login']),true);
  const mac=w.make({app,platform:'darwin'});item={openAtLogin:true,wasOpenedAtLogin:true};assert.equal(mac.state().on,true);assert.equal(mac.atLogin(['Haskap']),true);
  assert(!fs.existsSync(path.join(w.home,'config')));
  app.getLoginItemSettings=()=>{throw Error('no');};assert.deepEqual(mac.state(),{can:false,on:false});assert.equal(mac.atLogin(['Haskap']),false);
});

// main.cjs with stand-ins for Electron and the backend, started with argv.
async function start({argv=['haskap-desktop','--at-login'],tray=false,launch=async()=>'http://127.0.0.1:8765/',installed=true,backend='native',platform='linux',removal={}}={}){
  const w=world('app/haskap-desktop'),profile=path.join(w.home,'profile'),windows=[],trays=[],handlers=new Map(),launches=[];let quits=0;const relaunches=[];
  fs.mkdirSync(path.join(profile,'backend-data','config'),{recursive:true});
  if(installed)fs.writeFileSync(path.join(profile,'install-choice.json'),JSON.stringify({size:'light',state:'installed',installed:'light'}));
  if(tray)fs.writeFileSync(path.join(profile,'backend-data','config','notification-settings.json'),JSON.stringify({tray:true}));
  class Window extends EventEmitter{constructor(options){super();this.options=options;this.shown=options.show!==false;this.scripts=[];this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler(){},setPermissionCheckHandler(){},webRequest:{onBeforeRequest(){},onHeadersReceived(){}},on(){},removeListener(){}};this.webContents.send=()=>{};this.webContents.getURL=()=>this.url||'';this.webContents.setWindowOpenHandler=fn=>{this.openHandler=fn;};this.webContents.executeJavaScript=async s=>{this.scripts.push(s);};windows.push(this);}
    isDestroyed(){return false;}loadURL(url){this.url=url;return Promise.resolve();}show(){this.shown=true;}focus(){}hide(){this.shown=false;}minimize(){this.minimized=true;}isMinimized(){return false;}flashFrame(){}close(){this.shown=false;this.emit('closed');}}
  class Tray extends EventEmitter{constructor(){super();trays.push(this);}setToolTip(){}setContextMenu(m){this.menu=m;}destroy(){}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:true,setPath(){},getPath:()=>profile,getVersion:()=>'1.0.0',requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){quits++;},exit(){},relaunch:o=>relaunches.push(o),setLoginItemSettings(){},getLoginItemSettings:()=>({openAtLogin:true})});
  const electron={app,BrowserWindow:Window,Tray,Menu:{buildFromTemplate:x=>x,setApplicationMenu(){}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(n,fn)=>handlers.set(n,fn),on(){}},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{}};
  const runtime={backendFor:()=>backend,stopLocal:async()=>{},prepareRoot:()=>'/packaged/source',removeOldCopies(){},launch:async(root,action,o)=>{launches.push(action);return launch(action,o);}};
  const file=path.join(__dirname,'../main.cjs'),own={'./runtime.cjs':runtime,'./removal.cjs':{request:()=>({}),prepare:()=>({}),preflight:async()=>{},launch:async()=>{},...removal},'./legacy.cjs':{offerRemoval:async()=>'skipped'},electron};
  const context={require:n=>own[n]||require(n.startsWith('./')?path.join(path.dirname(file),n):n),__dirname:path.dirname(file),process:{platform,argv,env:{XDG_CONFIG_HOME:path.join(w.home,'config'),HASKAP_UPDATE_CHECK:'0',HASKAP_SKIP_LEGACY_CHECK:'1'},resourcesPath:w.home,execPath:w.bin('app/haskap-desktop'),pid:1},setTimeout,clearTimeout,URL,Response,console};
  vm.runInNewContext(fs.readFileSync(file,'utf8'),context,{filename:'main.cjs'});await tick();
  const ask=async url=>{const ws=windows.at(-1);ws.openHandler({url});await tick();return ws.scripts.at(-1);};
  return{...w,windows,trays,app,launches,relaunches,context,ask,entry:path.join(w.home,'config','autostart',L.NAME),get shown(){return windows.filter(x=>x.shown).length;},get quits(){return quits;}};
}
test('at login without the tray the Linux backend starts, no window opens, and the app ends',async()=>{
  const h=await start();assert.deepEqual(h.launches,['run']);assert.equal(h.windows.length,0);assert.equal(h.trays.length,0);assert.equal(h.quits,1);
});
test('at login with the tray Haskap waits in it, its page loaded and hidden; opening it shows the window',async()=>{
  const h=await start({tray:true});assert.equal(h.quits,0);assert.equal(h.trays.length,1);assert.equal(h.windows.length,1);
  h.windows[0].emit('ready-to-show');assert.equal(h.shown,0);assert(!h.windows[0].minimized);
  h.app.emit('second-instance',{},['haskap-desktop','--at-login']);assert.equal(h.shown,0,'a second login start opens nothing');
  h.app.emit('second-instance',{},['haskap-desktop']);assert.equal(h.shown,1);
});
test('on a Mac or Windows without the tray the window waits minimised, as the backend ends with the app',async()=>{
  const h=await start({backend:'native-windows',platform:'win32'});assert.equal(h.quits,0);h.windows[0].emit('ready-to-show');assert.equal(h.shown,0);assert.equal(h.windows[0].minimized,true);
});
test('opened by the person while it starts at login, it goes on in its window',async()=>{
  let ready;const h=await start({launch:()=>new Promise(r=>{ready=r;})});assert.equal(h.windows.length,0);
  h.app.emit('second-instance',{},['haskap-desktop']);assert.equal(h.shown,1);
  ready('http://127.0.0.1:8765/');await tick();h.windows[1].emit('ready-to-show');assert.equal(h.windows[1].shown,true);assert.equal(h.quits,0);
});
test('a login start that fails, and one before anything is installed, show the startup window',async()=>{
  let h=await start({launch:async()=>{throw Error('No.');}});assert.equal(h.shown,1);assert.equal(h.quits,0);
  h=await start({installed:false});assert.equal(h.shown,1);assert.deepEqual(h.launches,[]);
});
test('an ordinary start opens its window and starts nothing',async()=>{
  const h=await start({argv:['haskap-desktop']});assert.equal(h.shown,1);assert.deepEqual(h.launches,[]);assert(!fs.existsSync(h.entry));
});
test('the page turns it on and off, and is told what is really there',async()=>{
  const h=await start({tray:true}),says=on=>'window.HaskapLogin&&window.HaskapLogin.set({"can":true,"on":'+on+'})';
  h.windows[0].webContents.emit('did-finish-load');assert.equal(h.windows[0].scripts.at(-1),says(false));
  assert.equal(await h.ask('haskap://app/login?on=1'),says(true));assert.equal(L.program(fs.readFileSync(h.entry,'utf8')),h.bin('app/haskap-desktop'));
  fs.rmSync(h.entry);assert.equal(await h.ask('haskap://app/login'),says(false));
  await h.ask('haskap://app/login?on=1');assert.equal(await h.ask('haskap://app/login?on=0'),says(false));assert(!fs.existsSync(h.entry));
});
test('removing the app removes the entry; an update restarts it as the person started it',async()=>{
  const h=await start({tray:true});await h.ask('haskap://app/login?on=1');assert(fs.existsSync(h.entry));
  await h.context.performRemoval('app');assert(!fs.existsSync(h.entry));
  assert.equal((fs.readFileSync(path.join(__dirname,'../main.cjs'),'utf8').match(/filter\(a=>a!==loginStart\.FLAG\)/g)||[]).length,2);
});
test('it is packaged with the app',()=>{assert(require('../package.json').build.files.includes('login_start.cjs'));});
