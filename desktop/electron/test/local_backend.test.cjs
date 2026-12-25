'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),path=require('node:path');
const {EventEmitter}=require('node:events');
const {LocalBackend,cleanEnvironment,handshake,refusalMessage,executionState,doctor}=require('../local_backend.cjs');
const record={protocol:1,ok:true,runtime:'native-process',virtual_machine:false,agent_execution:false,url:'http://127.0.0.1:8765',setup_grant:'fixture-grant'};
function fixture(){
 const child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();child.killed=false;child.exitCode=null;child.kill=signal=>{child.killed=true;child.exitCode=0;process.nextTick(()=>child.emit('close',0));};
 let command,args,options;
 const backend=new LocalBackend({platform:'darwin',python:'/fixture/python',spawnProcess:(c,a,o)=>{command=c;args=a;options=o;return child;},timeout:1000});
 return{child,backend,get command(){return command;},get args(){return args;},get options(){return options;}};
}
test('private startup grant goes only to the canonical loopback destination',()=>{
 assert.equal(handshake(JSON.stringify(record)),'http://127.0.0.1:8765/#setup=fixture-grant');
 for(const url of ['https://evil.example/','http://user:secret@127.0.0.1:8765/','http://127.0.0.1:8765/api/meta','http://127.0.0.1:8765/?token=secret'])assert.equal(handshake(JSON.stringify({...record,url})),null);
 assert.equal(handshake(JSON.stringify({...record,virtual_machine:true})),null);
 assert.equal(handshake(JSON.stringify({...record,agent_execution:true})),null);
 const verified={agent_execution:true,conversation_only:false,confinement_verified:true};
 assert.equal(handshake(JSON.stringify({...record,agent_execution:true,native_capabilities:verified})),'http://127.0.0.1:8765/#setup=fixture-grant');
 for(const native_capabilities of [{...verified,confinement_verified:false},{...verified,conversation_only:true},{...verified,agent_execution:false}])assert.equal(handshake(JSON.stringify({...record,agent_execution:true,native_capabilities})),null);
 assert.equal(handshake(JSON.stringify({...record,native_capabilities:verified})),null);
 assert.throws(()=>handshake(JSON.stringify({...record,setup_grant:'bad#value'})));
 assert.throws(()=>handshake(JSON.stringify({ok:false,error:'secret'})),error=>!error.message.includes('secret'));
});
test('startup refusal names a fixable cause without echoing backend text',()=>{
 const message=record=>{try{handshake(JSON.stringify(record));}catch(error){return error.message;}assert.fail('expected a refusal');};
 assert.match(message({ok:false,missing_packages:['pyyaml','pydantic'],error:'secret'}),/missing packages \(pyyaml, pydantic\)\. Reinstall Haskap/);
 assert(!message({ok:false,missing_packages:['ok','bad name; rm -rf /','/Users/me/secret']}).includes('secret'));
 assert.match(message({ok:false,missing_packages:[],python_supported:false}),/older than 3\.12/);
 assert.match(message({ok:false,missing_packages:[],source_valid:false}),/app files are missing/);
 assert.match(message({ok:false,error_type:'PermissionError',error:'/Users/me/token'}),/cannot write to its data folder/);
 assert.match(message({ok:false,error_type:'OSError'}),/older Haskap is still open/);
 assert.match(message({ok:false,error_type:'ModuleNotFoundError'}),/\(ModuleNotFoundError\)/);
 assert.doesNotMatch(message({ok:false,error_type:'Bad Type: /Users/me'}),/Users/);
 for(const record of [{ok:false},{ok:false,error_type:'ValueError'},{ok:false,missing_packages:['x']}])assert.doesNotMatch(refusalMessage(record),/pinned Python dependencies/);
});
test('local process has no VM environment or inherited Python injection',()=>{
 const env=cleanEnvironment({HASKAP_HOME:'/vm',HASKAP_DESKTOP_BACKEND:'lima',PYTHONPATH:'/untrusted',PYTHONSTARTUP:'/untrusted',HOME:'/fixture',PATH:'/untrusted'});
 assert.equal(env.HOME,'/fixture');assert.equal(env.PYTHONUNBUFFERED,'1');
 for(const key of ['HASKAP_HOME','HASKAP_DESKTOP_BACKEND','PYTHONPATH','PYTHONSTARTUP'])assert.equal(env[key],undefined);
 assert(!env.PATH.includes('untrusted'));
});
test('backend environment is an allowlist: shell secrets never reach the long-lived process',()=>{
 const base={HOME:'/home/me',USER:'me',LOGNAME:'me',LANG:'en_GB.UTF-8',LC_TIME:'fr_FR.UTF-8',TZ:'Europe/Paris',TERM:'xterm-256color',SHELL:'/bin/zsh',DISPLAY:':0',WAYLAND_DISPLAY:'wayland-1',XAUTHORITY:'/home/me/.Xauthority',XDG_RUNTIME_DIR:'/run/user/1000',XDG_DATA_HOME:'/home/me/.local/share',DBUS_SESSION_BUS_ADDRESS:'unix:path=/run/user/1000/bus',SSH_AUTH_SOCK:'/run/user/1000/ssh-agent.sock',TMPDIR:'/tmp/me',https_proxy:'http://proxy:3128',NO_PROXY:'127.0.0.1',SSL_CERT_FILE:'/etc/ssl/corp.pem',SSL_CERT_DIR:'/etc/ssl/certs',PATH:'/home/me/bin:/usr/bin:/bin',AWS_SECRET_ACCESS_KEY:'aws-secret',AWS_ACCESS_KEY_ID:'AKIAEXAMPLE',OPENAI_API_KEY:'sk-example',GITHUB_TOKEN:'ghp_example',MY_PASSWORD:'hunter2',GIT_SSH_COMMAND:'ssh -i /home/me/key',HASKAP_HOME:'/elsewhere',PYTHONPATH:'/untrusted',RANDOM_THING:'x'};
 const env=cleanEnvironment(base,'linux');
 for(const key of ['HOME','USER','LOGNAME','LANG','LC_TIME','TZ','TERM','SHELL','DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR','XDG_DATA_HOME','DBUS_SESSION_BUS_ADDRESS','SSH_AUTH_SOCK','TMPDIR','https_proxy','NO_PROXY','SSL_CERT_FILE','SSL_CERT_DIR'])assert.equal(env[key],base[key],key);
 for(const key of ['AWS_SECRET_ACCESS_KEY','AWS_ACCESS_KEY_ID','OPENAI_API_KEY','GITHUB_TOKEN','MY_PASSWORD','GIT_SSH_COMMAND','HASKAP_HOME','PYTHONPATH','RANDOM_THING'])assert.equal(env[key],undefined,key);
 assert.equal(env.PATH,'/usr/bin:/bin:/usr/sbin:/sbin'); // the local API: system folders only
 // setup.sh/Docker keep the inherited PATH (their tools live there), secrets still dropped.
 const setup=cleanEnvironment(base,'linux',{keepPath:true});
 assert.equal(setup.PATH,'/home/me/bin:/usr/bin:/bin');assert.equal(setup.AWS_SECRET_ACCESS_KEY,undefined);assert.equal(setup.HOME,'/home/me');
 assert.equal(cleanEnvironment({HOME:'/home/me'},'linux',{keepPath:true}).PATH,'/usr/bin:/bin:/usr/sbin:/sbin');
 const win=cleanEnvironment({Path:'C:\\Tools;C:\\Windows\\System32',SystemRoot:'C:\\Windows',USERPROFILE:'C:\\Users\\me',APPDATA:'C:\\Users\\me\\AppData\\Roaming',LOCALAPPDATA:'C:\\Users\\me\\AppData\\Local',TEMP:'C:\\Temp',PATHEXT:'.COM;.EXE',ComSpec:'C:\\Windows\\System32\\cmd.exe',AWS_SECRET_ACCESS_KEY:'aws-secret',OPENAI_API_KEY:'sk-example'},'win32',{keepPath:true});
 assert.equal(win.PATH,'C:\\Tools;C:\\Windows\\System32');assert.equal(win.Path,undefined);
 assert.equal(win.USERPROFILE,'C:\\Users\\me');assert.equal(win.LOCALAPPDATA,'C:\\Users\\me\\AppData\\Local');assert.equal(win.ComSpec,'C:\\Windows\\System32\\cmd.exe');
 assert.equal(win.AWS_SECRET_ACCESS_KEY,undefined);assert.equal(win.OPENAI_API_KEY,undefined);
});
test('real launcher uses explicit data/source paths and readiness, never a shell',async()=>{
 const f=fixture(),ready=f.backend.start('/source','/native/data');
 assert.equal(f.command,'/fixture/python');assert.equal(f.options.shell,false);assert.equal(f.args[0],'-I');assert.equal(f.args[1],'-B');assert.equal(f.args[2],path.posix.join('/source','desktop','macos','runtime','launcher.py'));
 assert(f.args.includes('/native/data'));assert(f.args.includes('8765'));assert(!f.args.includes('lima'));
 f.child.stderr.emit('data',Buffer.from('private diagnostic token'));
 f.child.stdout.emit('data',Buffer.from(JSON.stringify(record).slice(0,25)));
 f.child.stdout.emit('data',Buffer.from(JSON.stringify(record).slice(25)+'\n'));
 assert.equal(await ready,'http://127.0.0.1:8765/#setup=fixture-grant');
 assert.equal(await f.backend.start('/source','/native/data'),f.backend.url);
 await f.backend.stop();assert.equal(f.backend.child,null);assert.equal(f.backend.url,null);
});
test('failed and oversized startup are refused and only the owned child is stopped',async()=>{
 for(const output of [JSON.stringify({ok:false,error:'sensitive'})+'\n','x'.repeat(65537)]){
  const f=fixture(),ready=f.backend.start('/source','/native/data');f.child.stdout.emit('data',Buffer.from(output));
  await assert.rejects(ready,error=>!error.message.includes('sensitive'));assert.equal(f.child.killed,true);
 }
});
test('status shows agent execution enabled only from an accepted, verified handshake',async()=>{
 const f=fixture();assert.match(f.backend.status(),/backend: not running/);assert.match(f.backend.status(),/agent execution: unknown/);
 const blocked={...record,execution_reason:'Native agent runs are off on this Mac: macOS lets any process of the same user read other processes\' arguments and environment, and the sandbox policy did not block it.'};
 const ready=f.backend.start('/source','/native/data');f.child.stdout.emit('data',Buffer.from(JSON.stringify(blocked)+'\n'));await ready;
 assert.match(f.backend.status(),/backend: running/);assert.match(f.backend.status(),/agent execution: blocked \(Native agent runs are off on this Mac/);
 await f.backend.stop();assert.match(f.backend.status(),/agent execution: unknown/);
 const verified={agent_execution:true,conversation_only:false,confinement_verified:true};
 const g=fixture(),started=g.backend.start('/source','/native/data');g.child.stdout.emit('data',Buffer.from(JSON.stringify({...record,agent_execution:true,native_capabilities:verified})+'\n'));await started;
 assert.match(g.backend.status(),/agent execution: enabled/);
 assert.deepEqual(executionState(JSON.stringify({...record,agent_execution:true,native_capabilities:{...verified,confinement_verified:false}})).agent_execution,false);
 assert.equal(executionState('not json').agent_execution,false);
});
test('doctor runs the real launcher probe report read-only, never a shell or a backend',async()=>{
 const runs=[];const spawnProcess=(command,args,options)=>{const child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();child.killed=false;child.kill=()=>{child.killed=true;};runs.push({command,args,options,child});return child;};
 const out=[];const pending=doctor('/source',{spawnProcess,platform:'darwin',python:'/fixture/python',onOutput:t=>out.push(t)});
 const run=runs[0];assert.equal(run.command,'/fixture/python');assert.equal(run.options.shell,false);
 assert.deepEqual(run.args,['-I','-B',path.posix.join('/source','desktop','macos','runtime','launcher.py'),'--doctor','--source-root','/source']);
 assert(!run.args.includes('--serve'));assert.equal(run.options.env.HASKAP_NATIVE_WORKFLOWS,undefined);
 run.child.stderr.emit('data',Buffer.from('private diagnostic'));run.child.stdout.emit('data',Buffer.from('READINESS\n  [--]  process arguments and environment  readable by any same-user process\nNOT READY: 2 blocking item(s), marked [--] above.\n'));run.child.emit('close',0);
 const text=await pending;assert.match(text,/NOT READY/);assert(!text.includes('private diagnostic'));assert.equal(out.join(''),text);
 const failing=doctor('/source',{spawnProcess,platform:'darwin',python:'/fixture/python'});runs[1].child.emit('close',2);await assert.rejects(failing,/could not run \(exit 2\).*stays blocked/);
});

// The local API on Windows keeps the person's PATH (Git for Windows is found there, as for
// setup.ps1's Haskap), never their secrets; the Mac's keeps system folders only.
test('native-windows runs the Windows launcher with the bundled Python, keeping PATH for git',async()=>{
 const {EventEmitter}=require('node:events');const {windowsPythonFor,launcherFor,backendEnvironment}=require('../local_backend.cjs');
 const bundled={command:'C:\\Haskap\\resources\\runtime\\python\\python.exe',prefix:['-B'],bundled:true};
 assert.throws(()=>windowsPythonFor({},[]),/no bundled Windows Python/);
 assert.equal(windowsPythonFor({HASKAP_NATIVE_PYTHON:'D:\\py\\python.exe'},[]).command,'D:\\py\\python.exe');
 assert.equal(launcherFor('C:\\app','win32'),'C:\\app\\desktop\\windows\\runtime\\launcher.py');
 const env=cleanEnvironment({Path:'C:\\Evil',SystemRoot:'C:\\Windows',HASKAP_X:'1',PYTHONPATH:'x',TEMP:'C:\\T'},'win32');
 assert.equal(env.PATH,'C:\\Windows\\System32;C:\\Windows');assert.equal(env.Path,undefined);assert.equal(env.HASKAP_X,undefined);assert.equal(env.PYTHONPATH,undefined);assert.equal(env.TEMP,'C:\\T');
 const base={Path:'C:\\Program Files\\Git\\cmd;C:\\Windows\\System32',SystemRoot:'C:\\Windows',OPENAI_API_KEY:'sk-example',PYTHONPATH:'x'};
 const backendEnv=backendEnvironment('win32',base);
 assert.equal(backendEnv.PATH,base.Path);assert.equal(backendEnv.OPENAI_API_KEY,undefined);assert.equal(backendEnv.PYTHONPATH,undefined);
 assert.equal(backendEnvironment('darwin',{PATH:'/opt/homebrew/bin:/usr/bin'}).PATH,'/usr/bin:/bin:/usr/sbin:/sbin');
 const child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();child.killed=false;child.exitCode=null;let seen;
 const backend=new LocalBackend({platform:'win32',python:bundled,spawnProcess:(c,a,o)=>{seen={c,a,o};return child;},timeout:1000});
 const started=backend.start('C:\\app','C:\\data');child.stdout.emit('data',Buffer.from(JSON.stringify({...record,setup_grant:undefined})+'\n'));
 assert.equal(await started,'http://127.0.0.1:8765/');
 assert.equal(seen.c,bundled.command);assert.deepEqual(seen.a.slice(0,3),['-B','-I','-B']);assert.equal(seen.a[3],'C:\\app\\desktop\\windows\\runtime\\launcher.py');
 assert.equal(seen.o.shell,false);assert.match(backend.status(),/native Windows process/);
});
// Windows ends the local API at once, so the Linux VM it would have stopped is stopped by the
// launcher afterwards (a Mac's API does it as it closes); a stop is never held up by it for long.
test('stopping the local API on Windows also stops its Linux VM, once and never without end',async()=>{
 const make=(platform,endsHelper=true)=>{
  const calls=[];
  const backend=new LocalBackend({platform,python:'/fixture/python',spawnProcess:(c,a,o)=>{
   const child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();child.killed=false;child.exitCode=null;
   child.kill=()=>{child.killed=true;child.exitCode=1;process.nextTick(()=>child.emit('close',1));};
   calls.push({a,o,child,first:calls[0]?.child.exitCode});
   if(a.includes('--stop-linux-vm')&&endsHelper)process.nextTick(()=>child.emit('close',0));
   return child;
  },timeout:1000});
  const ready=backend.start('/source','/data');calls[0].child.stdout.emit('data',Buffer.from(JSON.stringify(record)+'\n'));
  return{calls,backend,ready};
 };
 const win=make('win32');await win.ready;await win.backend.stop();await win.backend.stop();
 assert.equal(win.calls.length,2);
 const {a,o,first}=win.calls[1];
 assert.equal(first,1,'only once the API ended');assert.equal(o.shell,false);
 assert.deepEqual(a.slice(-5),['--stop-linux-vm','--source-root','/source','--data-root','/data']);
 const mac=make('darwin');await mac.ready;await mac.backend.stop();assert.equal(mac.calls.length,1);
 const stuck=make('win32',false);await stuck.ready;stuck.backend.place=['/source','/data'];await stuck.backend.stopLinuxVm(20);
 assert.equal(stuck.calls.length,2);await stuck.backend.stop();
});
