'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
// A Linux native profile that has finished its first start (a size installed), so Start runs.
function installedProfile(){const dir=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'haskap-host-'));fs.writeFileSync(path.join(dir,'install-choice.json'),JSON.stringify({size:'medium',state:'installed',installed:'medium'}));return dir;}
async function hostFixture(launch=async()=> 'http://127.0.0.1:8765/#setup=private',{profile=null,platform=process.platform,backend='docker',signinOpen=async()=>({}),removalPreflight=async()=>{},removalLaunch=null}={}){
 profile=profile||(backend==='native'?installedProfile():'/tmp/haskap-policy-test');
 const windows=[],handlers=new Map(),launches=[],messages=[],scripts=[],clicks=[],openedExternally=[],removalCalls=[],ui={authenticated:true,modal:false,loaded:true};let stopLocalImpl=async()=>{},menu,stopCalls=0,quits=0,exits=[];const signals=new Map();
  const removalStub={CONFIRM_ALL:'REMOVE HASKAP DATA',preflight:removalPreflight,request:options=>({mode:options.mode,requested:true}),prepare:()=>({directory:'/tmp/haskap-remove-x',specPath:'/tmp/haskap-remove-x/request.json',argv:['python3','-I','/tmp/haskap-remove-x/uninstall.py','--from-app','/tmp/haskap-remove-x/request.json']}),launch:prepared=>{if(removalLaunch)return removalLaunch(prepared);removalCalls.push(prepared);return{unref(){}};}};
 const controls=Object.fromEntries(['#newchat','#nav-settings','#brand-home'].map(selector=>[selector,{disabled:false,getAttribute:()=>null,closest:()=>null,click:()=>clicks.push(selector)}]));
 const document={querySelector:selector=>selector==='.app'?(ui.loaded?{inert:!ui.authenticated,hasAttribute:()=>false}:null):selector==='.modal'?(ui.modal?{}:null):controls[selector]||null};
 class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler(){},setPermissionCheckHandler(){},webRequest:{onBeforeRequest(){},onHeadersReceived(){}},on(){}};this.webContents.send=(channel,value)=>messages.push({channel,...value});this.webContents.getURL=()=>this.url||'';this.webContents.executeJavaScript=async script=>{scripts.push(script);return vm.runInNewContext(script,{document});};this.webContents.setWindowOpenHandler=fn=>{this._openHandler=fn;};windows.push(this);}isDestroyed(){return false;}loadURL(url){this.url=url;return Promise.resolve();}show(){}focus(){}close(){this.emit('closed');}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:false,setPath(name,value){this.paths??={};this.paths[name]=value;},getPath:()=>profile,requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){quits++;},exit(code){exits.push(code);}});
 const electron={app,BrowserWindow:Window,Menu:{buildFromTemplate:x=>x,setApplicationMenu:value=>{menu=value;}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(name,fn)=>handlers.set(name,fn),on:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async url=>{openedExternally.push(url);throw Error('No external link should open');}}};
 const runtime={backendFor:()=>backend,stopLocal:()=>{stopCalls++;return stopLocalImpl();},prepareRoot:()=>'/packaged/source',launch:async(root,action,options)=>{launches.push({root,action});return launch(root,action,options);}};
 const main=path.join(__dirname,'../main.cjs');const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?runtime:name==='./policy.cjs'?require('../policy.cjs'):name==='./updater.cjs'?require('../updater.cjs'):name==='./removal.cjs'?removalStub:name==='./legacy.cjs'?{offerRemoval:async()=>'skipped'}:name==='./words.cjs'?require('../words.cjs'):name==='./login_start.cjs'?require('../login_start.cjs'):name==='./setup_flow.cjs'?require('../setup_flow.cjs'):name==='./signin.cjs'?{...require('../signin.cjs'),openTerminal:signinOpen}:require(name),__dirname:path.dirname(main),process:{platform,on:(sig,fn)=>signals.set(sig,fn),env:{...process.env,HASKAP_QUIT_GRACE_MS:'20'},resourcesPath:process.resourcesPath,execPath:process.execPath,pid:1234},setTimeout,URL,Response,console};vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});await Promise.resolve();await Promise.resolve();
 return{context,electron,setStop:fn=>{stopLocalImpl=fn;},signals,exits,windows,handlers,launches,messages,scripts,clicks,ui,app,openedExternally,removalCalls,get stopCalls(){return stopCalls;},get quits(){return quits;},get menu(){return menu;},start:()=>handlers.get('haskap:start')({sender:windows[0].webContents,senderFrame:windows[0].webContents.mainFrame})};
}
test('retrying a failed update check within 30 seconds never reports up to date',async t=>{
 const host=await hostFixture(),updater=require('../updater.cjs'),states=[],dialogs=[];
 await host.start();
 const page=host.windows[1].webContents;
 page.executeJavaScript=async script=>vm.runInNewContext(script,{window:{HaskapUpdates:{set:s=>states.push(s.state)}}});
 host.electron.dialog.showMessageBox=async(_owner,options)=>{dialogs.push(options.type);return{response:0};};
 host.app.getVersion=()=> '0.7.0-alpha.1';
 let now=Date.now(),offline=true;
 host.context.Date={now:()=>now};
 t.mock.method(updater,'enabled',()=>true);
 const check=t.mock.method(updater,'check',async({current})=>{
   if(offline)throw Error('Offline');
   return{state:'none',current};
 });
 const manual=()=>host.context.checkForUpdates({manual:true});

 page.emit('did-finish-load');
 assert.deepEqual(states,[]);
 await manual();
 now+=updater.MANUAL_GAP_MS-1;
 await manual();
 page.emit('did-finish-load');
 assert.equal(check.mock.callCount(),1);
 assert.deepEqual(dialogs,['warning']);
 assert.deepEqual(states,[]);

 now+=1;offline=false;
 await manual();
 await manual();
 assert.equal(check.mock.callCount(),2);
 assert.deepEqual(dialogs,['warning','info']);
 assert.deepEqual(states,['none','none']);

 // A later failure also invalidates the earlier successful answer.
 now+=updater.MANUAL_GAP_MS;offline=true;
 await manual();
 await manual();
 page.emit('did-finish-load');
 assert.equal(check.mock.callCount(),3);
 assert.deepEqual(dialogs,['warning','info','warning']);
 assert.deepEqual(states,['none','none']);

 // A failed background check must leave a verified update available.
 check.mock.mockImplementationOnce(async({current})=>({state:'available',version:'0.7.0',current,offer:{}}));
 await host.context.checkForUpdates();
 await host.context.checkForUpdates();
 await manual();
 assert.equal(check.mock.callCount(),5);
 assert.deepEqual(dialogs,['warning','info','warning']);
 assert.deepEqual(states,['none','none','available','available']);
});
test('opening app creates startup only; explicit trusted Start creates isolated workspace',async()=>{
 const host=await hostFixture(),{windows,launches,handlers}=host;
 assert.equal(windows.length,1);assert.equal(launches.length,0);assert.equal(windows[0].url,'haskap://startup/index.html');assert(windows[0].options.webPreferences.preload.endsWith('preload.cjs'));
 const start=handlers.get('haskap:start');assert.throws(()=>start({sender:windows[0].webContents,senderFrame:{url:'https://evil.example'}}));assert.equal(launches.length,0);
 await host.start();assert.equal(launches.length,1);assert.equal(windows.length,2);const prefs=windows[1].options.webPreferences;assert.equal(prefs.nodeIntegration,false);assert.equal(prefs.sandbox,true);assert.equal(prefs.contextIsolation,true);assert(!Object.hasOwn(prefs,'preload'));assert.equal(windows[1].url,'http://127.0.0.1:8765/#setup=private');
});
test('runtime output and errors reach startup diagnostics with bootstrap secrets redacted',async()=>{
  const host=await hostFixture(async(_root,_action,{onOutput})=>{
    onOutput('Checking runtime\nhttp://127.0.0.1:8765/#setup=private-secret\n');
    throw Error('Runtime check failed');
  });
  await host.start();
  assert(host.messages.some(value=>value.log&&value.log.includes('Checking runtime')));
  assert(host.messages.some(value=>value.log&&value.log.includes('Runtime check failed')));
  assert(!host.messages.some(value=>JSON.stringify(value).includes('private-secret')));
});
test('failed startup retains the failure, retry availability and redacted log after page load',async()=>{
 const host=await hostFixture(async()=>{throw Error('Python is missing. Grant http://127.0.0.1:8765/#setup=secret');});await host.start();
 const failure=host.messages.at(-1);assert.match(failure.message,/could not start/);assert.equal(failure.busy,false);assert.match(failure.log,/Python is missing/);assert(!failure.log.includes('secret'));assert.equal(host.windows.length,1);
 // A delayed startup-page load must replay the failure, not replace it with Ready.
 host.windows[0].webContents.emit('did-finish-load');const replay=host.messages.at(-1);assert.equal(replay.message,failure.message);assert.equal(replay.busy,false);assert.match(replay.log,/Python is missing/);assert(!replay.log.includes('secret'));
});
test('retry success replaces an old failure with a ready result',async()=>{
 let attempts=0;const host=await hostFixture(async()=>{if(++attempts===1)throw Error('Temporarily unavailable');return 'http://127.0.0.1:8765/';});await host.start();await host.start();assert.equal(host.launches.length,2);assert.equal(host.windows.length,2);assert.match(host.messages.at(-1).message,/workspace is ready/);assert.equal(host.messages.at(-1).busy,false);
});
test('completed diagnostic keeps its result rather than the generic startup message',async()=>{
 const host=await hostFixture(async(_root,action,{onOutput})=>{assert.equal(action,'doctor');onOutput('Sandbox checks passed.');return 'Sandbox checks passed.';});host.menu.find(item=>item.label==='Backend').submenu.find(item=>item.label==='Check backend sandbox').click();await new Promise(resolve=>setImmediate(resolve));assert.equal(host.messages.at(-1).message,'Backend action completed.');assert.equal(host.messages.at(-1).busy,false);assert.equal(host.windows.length,1);assert.equal(host.messages.filter(item=>item.log==='Sandbox checks passed.').length,1);
});

function findMenuItem(menu,id){for(const item of menu){if(item.id===id)return item;const child=item.submenu&&findMenuItem(item.submenu,id);if(child)return child;}return null;}

test('Mac no-VM quit stops only its owned local process and never launches a backend',async()=>{
 const host=await hostFixture(undefined,{platform:'darwin',backend:'native-macos'});let prevented=0;
 host.app.emit('before-quit',{preventDefault(){prevented++;}});await new Promise(resolve=>setImmediate(resolve));
 assert.equal(prevented,1);assert.equal(host.stopCalls,1);assert.equal(host.quits,1);assert.equal(host.launches.length,0);
 host.app.emit('before-quit',{preventDefault(){prevented++;}});assert.equal(prevented,1);
 const menu=host.menu.find(item=>item.label==='Backend');assert(!menu.submenu.some(item=>item.label==='Rebuild backend…'));
});
test('desktop shortcuts are disabled before workspace and never start a backend',async()=>{
 const host=await hostFixture();const create=findMenuItem(host.menu,'workspace-new'),settings=findMenuItem(host.menu,'workspace-settings');assert.equal(create.accelerator,'CmdOrCtrl+N');assert.equal(settings.accelerator,'CmdOrCtrl+,');assert.equal(create.enabled,false);assert.equal(settings.enabled,false);await create.click();await settings.click();assert.equal(host.launches.length,0);assert.equal(host.scripts.length,0);
});
test('workspace menu commands click only existing controls with no additional backend launch',async()=>{
 const host=await hostFixture();await host.start();for(const id of ['workspace-new','workspace-settings','workspace-home']){const item=findMenuItem(host.menu,id);assert.equal(item.enabled,true);assert.equal(await item.click(),true);}assert.deepEqual(host.clicks,['#newchat','#nav-settings','#brand-home']);assert.equal(host.launches.length,1);const policy=require('../policy.cjs');assert.deepEqual(host.scripts,[policy.workspaceCommandScript('newConversation'),policy.workspaceCommandScript('settings'),policy.workspaceCommandScript('home')]);
});
test('locked, modal, unloaded or foreign-origin workspace cannot be navigated by native menu',async()=>{
 const host=await hostFixture();await host.start();const create=findMenuItem(host.menu,'workspace-new');host.ui.authenticated=false;assert.equal(await create.click(),false);host.ui.authenticated=true;host.ui.modal=true;assert.equal(await create.click(),false);host.ui.modal=false;host.ui.loaded=false;assert.equal(await create.click(),false);host.ui.loaded=true;const executed=host.scripts.length;host.windows[1].url='https://evil.example/';assert.equal(await create.click(),false);assert.equal(host.scripts.length,executed);assert.equal(host.clicks.length,0);assert.equal(host.launches.length,1);
});
test('native menu placement matches macOS and Windows without browser reload shortcuts',async()=>{
 for(const platform of ['darwin','win32']){const host=await hostFixture(undefined,{platform});const file=host.menu.find(item=>item.label==='File');assert(findMenuItem([file],'workspace-new'));if(platform==='darwin'){assert.equal(host.menu[0].label,'Haskap OSS');assert(host.menu[0].submenu.some(item=>item.role==='about'));assert(host.menu[0].submenu.some(item=>item.role==='hide'));assert(findMenuItem([host.menu[0]],'workspace-settings'));}else{assert.equal(host.menu[0].label,'File');assert(findMenuItem([file],'workspace-settings'));assert(!host.menu.some(item=>item.label==='Haskap OSS'));}const backend=host.menu.find(item=>item.label==='Backend');assert(backend.submenu.every(item=>!item.accelerator));const view=host.menu.find(item=>item.label==='View');assert(view.submenu.every(item=>!['reload','forceReload','toggleDevTools'].includes(item.role)));}
});
test('idle footprint: startup window is released once the workspace shows; no polling or throttling opt-outs',async()=>{
 const host=await hostFixture();await host.start();const [startup,workspace]=host.windows;
 assert.equal(startup.options.webPreferences.spellcheck,false);assert.equal(workspace.options.webPreferences.backgroundThrottling,true);assert(!Object.hasOwn(workspace.options.webPreferences,'offscreen'));
 let closed=false;startup.on('closed',()=>{closed=true;});workspace.emit('ready-to-show');assert.equal(closed,true);
 for(const file of ['main.cjs','runtime.cjs','local_backend.cjs','policy.cjs']){const source=fs.readFileSync(path.join(__dirname,'..',file),'utf8');assert(!/setInterval\(/.test(source),file+' polls');assert(!/backgroundThrottling:\s*false|disable-renderer-backgrounding|disable-background-timer-throttling|disable-backgrounding-occluded-windows/.test(source),file+' disables background throttling');}
});

test('Open in browser: disabled before start, enabled after, and page actions dispatch in the host',async()=>{
  const host=await hostFixture();
  const before=host.menu.find(item=>item.label==='Backend').submenu.find(item=>item.label==='Open workspace in browser');
  assert.equal(before.enabled,false,'no workspace address before the backend starts');
  await host.start();
  const backend=host.menu.find(item=>item.label==='Backend');
  const open=backend.submenu.find(item=>item.label==='Open workspace in browser');
  const copy=backend.submenu.find(item=>item.label==='Copy workspace address');
  assert.equal(open.enabled,true);assert.equal(copy.enabled,true);
  // The workspace window's open handler turns the fixed page action into a host
  // action: denied as a window, and the trusted loopback origin is what opens.
  // The workspace window's open handler turns the fixed page action into a host
  // action: denied as a window, and the trusted loopback origin is what opens.
  const handler=host.windows[1]._openHandler;
  assert.equal(handler({url:'haskap://app/open-browser'}).action,'deny');
  await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(host.openedExternally,['http://127.0.0.1:8765']);
  // An unknown haskap:// address is still never a window and never external https.
  assert.equal(handler({url:'haskap://app/unknown'}).action,'deny');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(host.openedExternally.length,1);
  // The menu item opens the same trusted origin.
  await open.click();await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(host.openedExternally,['http://127.0.0.1:8765','http://127.0.0.1:8765']);
});

test('Remove Haskap: macOS/Linux menu item, in-app confirmation page, and the detached bundled helper',async()=>{
  // The menu item exists on every platform: direct removal everywhere.
  for(const platform of ['darwin','linux','win32']){
    const host=await hostFixture(undefined,{platform});
    const item=host.menu.find(i=>i.label==='Backend').submenu.find(i=>i.label==='Remove Haskap…');
    assert.equal(Boolean(item),true,platform);
  }
  const host=await hostFixture(undefined,{platform:'linux'});
  // The page's fixed remove action opens the bundled confirmation page with the mode (from the workspace window only).
  await host.start();
  const handler=host.windows[1]._openHandler;
  assert.equal(handler({url:'haskap://app/remove?mode=all'}).action,'deny');
  await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.equal(host.windows[0].url,'haskap://startup/remove.html');
  assert.deepEqual(host.messages.filter(m=>m.channel==='haskap:remove-request').map(m=>m.mode),['all']);
  // Only the bundled confirmation page may confirm, and only with a fixed mode.
  const remove=host.handlers.get('haskap:remove');
  assert.throws(()=>remove({sender:host.windows[0].webContents,senderFrame:{url:'haskap://startup/remove.html'}},'all'),/bundled startup views/);
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  assert.throws(()=>remove({sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame},'everything'),/removal mode/);
  assert.throws(()=>remove({sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame},'all','wrong'),/confirm/);
  // A confirmed removal stops the backend and launches the bundled helper detached.
  await remove({sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame},'app');
  await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(host.launches.map(entry=>entry.action),['run','stop']);
  assert.equal(host.removalCalls.length,1);
  assert.deepEqual(host.removalCalls[0].argv.slice(-2),['--from-app','/tmp/haskap-remove-x/request.json']);
  assert.equal(host.removalCalls[0].argv.includes('-I'),true);
  assert.match(host.messages.at(-1).message,/Removing Haskap/);
  // A foreign frame cannot cancel or confirm either.
  assert.throws(()=>host.handlers.get('haskap:remove-cancel')({sender:host.windows[0].webContents,senderFrame:{url:'haskap://startup/remove.html'}}));
});

test('failed removal preflight leaves the backend running and app open',async()=>{
  const host=await hostFixture(undefined,{platform:'linux',removalPreflight:async()=>{throw Error('Unrelated files were found.');}});
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  const event={sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame};
  await assert.rejects(host.handlers.get('haskap:remove')(event,'app'),/Unrelated files/);
  assert.equal(host.launches.length,0);assert.equal(host.removalCalls.length,0);assert.equal(host.quits,0);
  assert.match(host.messages.at(-1).message,/Removal could not start/);
});
test('Windows confirmed removal uses the private helper after backend stop',async()=>{
  const host=await hostFixture(undefined,{platform:'win32'});
  await host.start();
  host.windows[1]._openHandler({url:'haskap://app/remove?mode=app'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(host.windows[0].url,'haskap://startup/remove.html');
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  const event={sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame};
  await host.handlers.get('haskap:remove')(event,'app');
  assert.deepEqual(host.launches.map(value=>value.action),['run','stop']);
  assert.equal(host.removalCalls.length,1);
});

test('native removal after relaunch uses its staged root and skips an uninstalled backend',async()=>{
  const host=await hostFixture(undefined,{platform:'linux',backend:'native'});
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  const event={sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame};
  await host.handlers.get('haskap:remove')(event,'app');
  assert.equal(host.launches.length,0,'no attempt to stop an uninstalled source in the AppImage');
  assert.equal(host.removalCalls.length,1);
});

test('removal cannot be submitted twice or cancelled during its preflight',async()=>{
  let finish;const gate=new Promise(resolve=>{finish=resolve;});
  const host=await hostFixture(undefined,{platform:'linux',removalPreflight:()=>gate});
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  const event={sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame};
  const pending=host.handlers.get('haskap:remove')(event,'app');
  await assert.rejects(host.handlers.get('haskap:remove')(event,'app'),/current Haskap action/);
  assert.throws(()=>host.handlers.get('haskap:remove-cancel')(event),/already in progress/);
  assert.equal(host.launches.length,0);finish();await pending;
  assert.equal(host.removalCalls.length,1);assert.equal(host.launches.length,1);
});

test('Account menu: verified Claude terminal sign-in is available on each supported desktop backend',async()=>{
 for(const [platform,backend,shown] of [['darwin','native-macos',true],['win32','docker',true],['linux','native',true],['linux','docker',false],['darwin','docker',false]]){
  const calls=[],host=await hostFixture(undefined,{platform,backend,signinOpen:async(options)=>{calls.push(options);return{};}});
  const account=host.menu.find(item=>item.label==='Account');assert.equal(Boolean(account),shown,platform+'/'+backend);if(!shown)continue;
  const item=account.submenu[0];assert.equal(item.label,'Sign in to Claude in Terminal…');assert.equal(item.accelerator,undefined);
  await host.start();await item.click();assert.equal(calls.length,1);assert.deepEqual(Object.keys(calls[0]),['backend','dataHome','root'],'only host-derived backend, account folder and installed root are passed; no page-supplied text');assert.equal(calls[0].backend,backend);assert(calls[0].dataHome.endsWith('backend-data'),calls[0].dataHome);assert.equal(calls[0].root,'/packaged/source');
 }
});
test('a failed sign-in terminal reports the problem instead of throwing',async()=>{
 const host=await hostFixture(undefined,{platform:'darwin',backend:'native-macos',signinOpen:async()=>{throw Error('no Claude Code');}});
 await assert.doesNotReject(async()=>host.menu.find(item=>item.label==='Account').submenu[0].click());
});

test('renaming preserves the existing profile on all platforms',async()=>{
  for(const platform of ['darwin','win32','linux']){
    const host=await hostFixture(undefined,{platform});
    assert.equal(host.app.paths?.userData,undefined,'explicit and development profiles are not overridden');
    assert.equal(host.windows[0].options.title,'Haskap OSS');
    const renamed=await hostFixture(undefined,{platform,profile:'/tmp/Haskap OSS'});
    assert.equal(renamed.app.paths.userData,path.join('/tmp','Haskap'));
  }
});

test('a signal quits normally, and exits for good when the quit never completes (Mac, screen locked)',async()=>{
 const host=await hostFixture(undefined,{platform:'darwin',backend:'native-macos'});
 host.setStop(()=>new Promise(()=>{}));
 for(const sig of ['SIGTERM','SIGINT','SIGHUP'])assert.equal(typeof host.signals.get(sig),'function');
 host.signals.get('SIGTERM')();assert.equal(host.quits,1);assert.deepEqual(host.exits,[]);
 await new Promise(resolve=>setTimeout(resolve,3200));
 assert.equal(host.stopCalls,1);assert.deepEqual(host.exits,[0]);
});
test('a signal while the quit path works leaves the exit to it until the grace ends',async()=>{
 const host=await hostFixture(undefined,{platform:'darwin',backend:'native-macos'});
 host.signals.get('SIGINT')();assert.equal(host.quits,1);assert.deepEqual(host.exits,[]);
 await new Promise(resolve=>setTimeout(resolve,100));assert.deepEqual(host.exits,[0]);
});
test('every page action needs the workspace page on the backend origin: a foreign frame or the startup window cannot reach removal or the browser',async()=>{
  const host=await hostFixture(undefined,{platform:'linux'});
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  host.windows[0]._openHandler({url:'haskap://app/remove?mode=app'});await tick();await tick();
  assert.equal(host.windows[0].url,'haskap://startup/index.html','the startup window cannot ask for removal');
  await host.start();
  const handler=host.windows[1]._openHandler;
  handler({url:'haskap://app/remove?mode=app',referrer:{url:'https://evil.example/'}});
  handler({url:'haskap://app/open-browser',referrer:{url:'https://evil.example/'}});await tick();await tick();
  assert.equal(host.windows[0].url,'haskap://startup/index.html');assert.deepEqual(host.openedExternally,[]);
  assert.deepEqual(host.messages.filter(m=>m.channel==='haskap:remove-request'),[]);
});
test('a removal helper that cannot launch brings the stopped backend back',async()=>{
  const host=await hostFixture(undefined,{platform:'linux',removalLaunch:()=>{throw Error('spawn failed');}});
  host.windows[0].webContents.mainFrame.url='haskap://startup/remove.html';
  const event={sender:host.windows[0].webContents,senderFrame:host.windows[0].webContents.mainFrame};
  await assert.rejects(host.handlers.get('haskap:remove')(event,'app'),/spawn failed/);
  await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(host.launches.map(entry=>entry.action),['stop','run']);
});
