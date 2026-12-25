'use strict';
// Notifications in the desktop app: the workspace page asks for the fixed haskap://app/notify and
// haskap://app/tray actions (the workspace keeps no preload); main acts only for the workspace on the
// backend's exact origin, validates every field, shows Electron's own Notification (never the web
// 'notifications' permission), opens the item on a click through one fixed call, flashes the taskbar
// for what needs the person, and keeps the window in the tray only when the person chose it.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
const policy=require('../policy.cjs');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function fixture({supported=true}={}){
  const windows=[],handlers=new Map(),notes=[],trays=[];let quits=0;
  class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler:fn=>{this.permission=fn;},setPermissionCheckHandler:fn=>{this.check=fn;},webRequest:{onBeforeRequest(){},onHeadersReceived(){}},on(){},removeListener(){}};this.sent=[];this.scripts=[];this.webContents.send=(channel,value)=>this.sent.push([channel,value]);this.webContents.getURL=()=>this.url||'';this.webContents.setWindowOpenHandler=fn=>{this.openHandler=fn;};this.webContents.executeJavaScript=async script=>{this.scripts.push(script);};this.flashes=[];this.hidden=false;this.focused=false;windows.push(this);}
    isDestroyed(){return false;}loadURL(url){this.url=url;return Promise.resolve();}show(){this.hidden=false;}focus(){this.focused=true;}hide(){this.hidden=true;}close(){const e={defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};this.emit('close',e);if(!e.defaultPrevented)this.emit('closed');return e;}isFocused(){return this.focused;}flashFrame(on){this.flashes.push(on);}isMinimized(){return false;}}
  class Note extends EventEmitter{constructor(options){super();this.options=options;notes.push(this);}show(){this.visible=true;}static isSupported(){return supported;}}
  class TrayStub extends EventEmitter{constructor(icon){super();this.icon=icon;trays.push(this);}setToolTip(t){this.tip=t;}setContextMenu(m){this.menu=m;}destroy(){this.destroyed=true;}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:false,setPath(){},getPath:()=>'/tmp/haskap-notify-test',requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){quits++;}});
  const electron={app,BrowserWindow:Window,Notification:Note,Tray:TrayStub,Menu:{buildFromTemplate:x=>x,setApplicationMenu(){}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(name,fn)=>handlers.set(name,fn),on:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async()=>{}}};
  const runtime={backendFor:()=>'docker',stopLocal:async()=>{},prepareRoot:()=>'/packaged/source',launch:async()=>'http://127.0.0.1:8765/'};
  const main=path.join(__dirname,'../main.cjs');
  const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?runtime:name==='./policy.cjs'?policy:name==='./updater.cjs'?require('../updater.cjs'):name==='./removal.cjs'?{}:name==='./legacy.cjs'?{offerRemoval:async()=>'skipped'}:name==='./words.cjs'?require('../words.cjs'):name==='./login_start.cjs'?require('../login_start.cjs'):name==='./setup_flow.cjs'?require('../setup_flow.cjs'):name==='./signin.cjs'?{...require('../signin.cjs'),openTerminal:async()=>({})}:require(name),__dirname:path.dirname(main),process:{platform:'linux',env:{HASKAP_SKIP_LEGACY_CHECK:'1'},resourcesPath:'',execPath:process.execPath,pid:1},setTimeout,URL,Response,console};
  vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});await tick();
  await handlers.get('haskap:start')({sender:windows[0].webContents,senderFrame:windows[0].webContents.mainFrame});
  const ws=windows[1];
  // The page asks for an action as it does (window.open of a haskap://app address).
  const ask=async(win,url,referrer)=>{const r=win.openHandler({url,referrer:referrer?{url:referrer}:undefined});await tick();return r.action;};
  const notifyURL=n=>{const q=new URLSearchParams({id:n.id,title:n.title,body:n.body||''});if(n.needs)q.set('needs','1');return 'haskap://app/notify?'+q;};
  return{windows,ws,handlers,notes,trays,app,ask,notifyURL,get quits(){return quits;}};
}
test('the workspace keeps no preload and no web notifications permission',async()=>{
  const h=await fixture();const prefs=h.ws.options.webPreferences;
  assert(!Object.hasOwn(prefs,'preload'));assert.equal(prefs.sandbox,true);assert.equal(prefs.nodeIntegration,false);assert.equal(prefs.contextIsolation,true);
  assert(!fs.existsSync(path.join(__dirname,'../workspace/preload.cjs')));assert(!JSON.stringify(require('../package.json').build.files).includes('workspace'));
  let granted=null;h.ws.permission({getURL:()=>'http://127.0.0.1:8765/'},'notifications',v=>{granted=v;},{requestingUrl:'http://127.0.0.1:8765/'});assert.equal(granted,false);
  assert.equal(h.ws.check({},'notifications','http://127.0.0.1:8765'),false);
  const main=fs.readFileSync(path.join(__dirname,'../main.cjs'),'utf8');assert(require('../policy.cjs').workspacePermission.toString().includes("permission==='clipboard-sanitized-write'"));assert(main.includes('policy.workspacePermission'));assert(!/setBadgeCount|dock\.setBadge|setOverlayIcon/.test(main));assert(!main.includes('haskap:notify'));
});
test('a notification is shown by the main process, opens its item by one fixed call and flashes for what needs you',async()=>{
  const h=await fixture();
  assert.equal(await h.ask(h.ws,h.notifyURL({id:'n-1a2b',title:'Approval needed',body:'Haskap wants to push 4 commits.',needs:true}),'http://127.0.0.1:8765/'),'deny');
  const [n]=h.notes;assert.equal(n.options.title,'Approval needed');assert.equal(n.options.body,'Haskap wants to push 4 commits.');assert.equal(n.options.silent,true);assert.equal(n.visible,true);
  assert.deepEqual(h.ws.flashes,[true]);
  h.ws.focused=false;n.emit('click');await tick();assert.equal(h.ws.focused,true);
  assert.deepEqual(h.ws.scripts,['window.HaskapNotifications&&window.HaskapNotifications.open("n-1a2b")']);
  h.ws.emit('focus');assert.deepEqual(h.ws.flashes,[true,false]);
  await h.ask(h.ws,h.notifyURL({id:'n-2',title:'Run finished'}));assert.equal(h.notes.length,2);assert.deepEqual(h.ws.flashes,[true,false]);
});
test('only the workspace on the backend origin may ask, with valid fields; the click script is never built from text',async()=>{
  const h=await fixture();const good=h.notifyURL({id:'n-1',title:'x'});
  await h.ask(h.windows[0],good);assert.equal(h.notes.length,0,'never from the startup views');
  await h.ask(h.ws,good,'https://evil.example/');assert.equal(h.notes.length,0,'never for another page');
  h.ws.url='https://evil.example/';await h.ask(h.ws,good);assert.equal(h.notes.length,0,'never when the workspace left the backend');
  h.ws.url='http://127.0.0.1:8765/';
  for(const bad of ['haskap://app/notify?id=../x&title=t','haskap://app/notify?id=n-1','haskap://app/notify?id=n-1&title=t&id=n-2','haskap://app/notify?id=n-1&title=t&script=1','haskap://app/notify?id=n-1&title=t#x','haskap://app/tray?on=yes','haskap://app/tray?on=1&x=1'])
    assert.equal(policy.appAction(bad),null,bad);
  assert.equal(h.notes.length,0);
  assert.deepEqual(policy.appAction('haskap://app/notify?id=n-1&title=A%07+title%0A&body='+'x'.repeat(400)+'&needs=yes'),{name:'notify',notification:{id:'n-1',title:'A title',body:'x'.repeat(300),needs:false}});
  assert.deepEqual(policy.appAction('haskap://app/tray?on=1'),{name:'tray',on:true});
  for(const id of ['n-1");alert(1);("','','a b','x'.repeat(81),null,7])assert.equal(policy.notificationClickScript(id),null,String(id));
});
test('no notification where the system has none',async()=>{
  const h=await fixture({supported:false});await h.ask(h.ws,h.notifyURL({id:'n-1',title:'x'}));assert.equal(h.notes.length,0);
});
test('closing the window quits unless the person chose the tray; the tray has Open and Quit',async()=>{
  let h=await fixture();let e=h.ws.close();assert.equal(e.defaultPrevented,false);assert.equal(h.trays.length,0);
  h=await fixture();await h.ask(h.windows[0],'haskap://app/tray?on=1');e=h.ws.close();assert.equal(e.defaultPrevented,false,'the startup view cannot choose the tray');
  h=await fixture();await h.ask(h.ws,'haskap://app/tray?on=1');
  e=h.ws.close();assert.equal(e.defaultPrevented,true);assert.equal(h.ws.hidden,true);assert.equal(h.trays.length,1);
  const menu=h.trays[0].menu;assert.equal(JSON.stringify(menu.filter(i=>i.label).map(i=>i.label)),JSON.stringify(['Open Haskap','Quit Haskap']));
  menu[0].click();assert.equal(h.ws.hidden,false);assert.equal(h.ws.focused,true);
  h.ws.close();assert.equal(h.trays.length,1,'one tray icon');
  menu.find(i=>i.label==='Quit Haskap').click();assert.equal(h.quits,1);e=h.ws.close();assert.equal(e.defaultPrevented,false,'quitting closes it');
  h=await fixture();await h.ask(h.ws,'haskap://app/tray?on=1');h.ws.close();await h.ask(h.ws,'haskap://app/tray?on=0');assert.equal(h.trays[0].destroyed,true);
});
