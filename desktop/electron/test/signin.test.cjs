'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),{EventEmitter}=require('node:events');
const signin=require('../signin.cjs');
const root=path.join(__dirname,'..','..','..');
function fakeSpawn(log,{code=0,error=null}={}){return(command,args,options)=>{log.push({command,args,options});const child=new EventEmitter();child.unref=()=>{};setImmediate(()=>{if(error){child.emit('error',error);return;}child.emit('spawn');setImmediate(()=>child.emit('exit',code));});return child;};}
const posixOnly={skip:process.platform==='win32'&&'macOS-only path: POSIX file modes and ownership do not exist on Windows'};
function scratch(){return fs.mkdtempSync(path.join(os.tmpdir(),'haskap-signin-test-'));}

test('the command and binary data equal what the Python side shows and verifies',()=>{
 const claude=fs.readFileSync(path.join(root,'harness/subscription/claude_signin.py'),'utf8');
 assert.match(claude,/DESKTOP_CONTAINER = "haskap-desktop"/);assert.match(claude,/"\/opt\/haskap\/\.venv\/bin\/python \/opt\/haskap\/desktop\/entrypoint\.py "\s+"claude-signin"/);
 assert.equal(signin.DOCKER_COMMAND,'docker exec -it haskap-desktop /opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py claude-signin');
 assert.match(claude,/f"\{shlex\.quote\(binary\)\} auth login --claudeai"/);assert.equal(signin.MAC_ARGS,'auth login --claudeai');
 const native=fs.readFileSync(path.join(root,'harness/subscription/native_claude.py'),'utf8');
 for(const [arch,hash] of Object.entries(signin.PUBLISHED_SHA256))assert(native.includes(`"${arch}": "${hash}"`),arch);
 assert(native.includes(`SUPPORTED_VERSION = "${signin.SUPPORTED_VERSION}"`),"pinned version matches native_claude");
 for(const candidate of signin.MAC_CANDIDATES){const python=candidate.startsWith('/')?`Path("${candidate}")`:`Path.home() / "${candidate}"`;assert(native.includes(python),candidate);}
});
test('shellQuote survives quotes, spaces and metacharacters and refuses control characters',()=>{
 assert.equal(signin.shellQuote("/a b/it's"),"'/a b/it'\\''s'");assert.equal(signin.shellQuote('$(rm -rf ~);`x`'),"'$(rm -rf ~);`x`'");
 assert.throws(()=>signin.shellQuote('/a\nb'));assert.throws(()=>signin.shellQuote('/a\0b'));
});
test('the Mac script runs only the verified binary with the fixed arguments and removes itself',()=>{
 const text=signin.macScript("/Users/me/.local/bin/claude",'/var/folders/x/haskap-signin-abc');
 assert(text.startsWith('#!/bin/bash\n'));assert(text.includes("'/Users/me/.local/bin/claude' auth login --claudeai\n"));
 assert(text.includes("rm -rf -- '/var/folders/x/haskap-signin-abc'"));assert(!/docker|sudo|curl|eval/.test(text));
});
test('Mac binary check: published bytes, safe ownership and mode, fixed candidates only',posixOnly,async()=>{
 const dir=scratch();try{
  const bin=path.join(dir,'.local/bin');fs.mkdirSync(bin,{recursive:true});const claude=path.join(bin,'claude');fs.writeFileSync(claude,'x',{mode:0o755});fs.chmodSync(claude,0o755);
  const real=fs.realpathSync(claude),ok=async(hash,extra={})=>signin.macClaudeBinary({home:dir,machine:'arm64',hash:async()=>hash,...extra});
  assert.equal(await ok(signin.PUBLISHED_SHA256.arm64),real);
  assert.equal(await ok(signin.PUBLISHED_SHA256.x86_64),null,'the other architecture\'s build is not accepted');
  assert.equal(await signin.macClaudeBinary({home:dir,machine:'ppc',hash:async()=>signin.PUBLISHED_SHA256.arm64}),null);
  fs.chmodSync(claude,0o775);assert.equal(await ok(signin.PUBLISHED_SHA256.arm64),null,'group-writable');fs.chmodSync(claude,0o755);
  assert.equal(await ok(signin.PUBLISHED_SHA256.arm64,{uid:process.getuid()+1}),null,'owned by another user');
  fs.chmodSync(claude,0o644);assert.equal(await ok(signin.PUBLISHED_SHA256.arm64),null,'not executable');
 }finally{fs.rmSync(dir,{recursive:true,force:true});}
});
test('the in-app installed copy in the data folder is the last candidate, with the same checks',posixOnly,async()=>{
 const native=fs.readFileSync(path.join(root,'harness/subscription/native_claude.py'),'utf8');
 assert(native.includes('toolchains.install_root() / "native-claude" / SUPPORTED_VERSION / "claude"'),'native_claude.app_binary matches');
 assert.deepEqual(signin.APP_CANDIDATE,['toolchains','native-claude',signin.SUPPORTED_VERSION,'claude']);
 const dir=scratch();try{
  const data=path.join(dir,'backend-data'),bin=path.join(data,...signin.APP_CANDIDATE);fs.mkdirSync(path.dirname(bin),{recursive:true,mode:0o755});fs.writeFileSync(bin,'x',{mode:0o755});fs.chmodSync(bin,0o755);
  const real=fs.realpathSync(bin),find=async(hash,extra={})=>signin.macClaudeBinary({home:path.join(dir,'home'),machine:'arm64',hash:async()=>hash,dataHome:data,...extra});
  assert.equal(await find(signin.PUBLISHED_SHA256.arm64),real);
  assert.equal(await signin.macClaudeBinary({home:path.join(dir,'home'),machine:'arm64',hash:async()=>signin.PUBLISHED_SHA256.arm64}),null,'not looked for without the data folder');
  assert.equal(await find('0'.repeat(64)),null,'other bytes');
  fs.chmodSync(bin,0o775);assert.equal(await find(signin.PUBLISHED_SHA256.arm64),null,'group-writable');
 }finally{fs.rmSync(dir,{recursive:true,force:true});}
});
test('macOS opens Terminal.app with a private 0700 .command file and no AppleScript',posixOnly,async()=>{
 const tmp=scratch(),log=[];try{
  const result=await signin.openTerminal({platform:'darwin',backend:'native-macos',tmpdir:tmp,macBinary:async()=>"/Users/me/.local/bin/claude",spawnFn:fakeSpawn(log)});
  assert.equal(log.length,1);assert.equal(log[0].command,'/usr/bin/open');assert.deepEqual(log[0].args,['-a','Terminal',result.file]);assert.equal(log[0].options.shell,false);
  assert(result.file.endsWith('.command'));assert.equal(fs.statSync(result.directory).mode&0o777,0o700);assert.equal(fs.statSync(result.file).mode&0o777,0o700);
  assert.equal(path.dirname(result.directory),tmp);
  const text=fs.readFileSync(result.file,'utf8');assert(text.includes("'/Users/me/.local/bin/claude' auth login --claudeai"));assert(!text.includes('osascript'));
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('macOS without the verified Claude Code writes nothing, opens nothing and says why',async()=>{
 const tmp=scratch(),log=[];try{
  await assert.rejects(signin.openTerminal({platform:'darwin',backend:'native-macos',tmpdir:tmp,macBinary:async()=>null,spawnFn:fakeSpawn(log)}),/verified Claude Code 2\.1\.316/);
  assert.equal(log.length,0);assert.deepEqual(fs.readdirSync(tmp),[],'the temporary folder is removed');
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('a non-zero exit after the terminal opened is a sign-in that did not complete, not a launch failure',async()=>{
 const tmp=scratch();try{
  const result=await signin.openTerminal({platform:'linux',backend:'native',root:'/r',dataHome:'/d',tmpdir:tmp,spawnFn:fakeSpawn([],{code:1}),fsApi:{...fs,accessSync(file){if(file==='/usr/bin/xterm')return;throw Error('no');}}});
  assert.deepEqual((await result.exited).code,1);
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('a terminal that fails to open removes its folder',async()=>{
 const tmp=scratch();try{
  await assert.rejects(signin.openTerminal({platform:'darwin',backend:'native-macos',tmpdir:tmp,macBinary:async()=>'/x/claude',spawnFn:fakeSpawn([],{code:1})}),/could not be opened/);
  assert.deepEqual(fs.readdirSync(tmp),[]);
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('Windows starts a new console on the Docker command the page shows, built from fixed text',async()=>{
 const tmp=scratch(),log=[];try{
  const result=await signin.openTerminal({platform:'win32',backend:'docker',tmpdir:tmp,spawnFn:fakeSpawn(log)});
  assert.equal(log[0].command,'cmd.exe');assert.equal(log[0].options.shell,false);assert.equal(log[0].options.windowsVerbatimArguments,true);
  assert.deepEqual(log[0].args,['/d','/s','/c','start "" "'+result.file+'"']);
  const text=fs.readFileSync(result.file,'utf8');assert(text.includes('\r\n'+signin.DOCKER_COMMAND+'\r\n'));assert(result.file.endsWith('.cmd'));
  assert.equal(text.split('\r\n').filter(line=>/^docker /.test(line)).length,1);
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('Windows refuses a temporary folder whose name a command script cannot carry',async()=>{
 const tmp=path.join(scratch(),'a&b');fs.mkdirSync(tmp);try{
  await assert.rejects(signin.openTerminal({platform:'win32',backend:'docker',tmpdir:tmp,spawnFn:fakeSpawn([])}),/characters/);
 }finally{fs.rmSync(path.dirname(tmp),{recursive:true,force:true});}
});
const NATIVE_PYTHON={command:'C:\\Program Files\\Haskap\\resources\\runtime\\python\\python.exe',prefix:['-B'],bundled:true};
const NATIVE_ROOT='C:\\Program Files\\Haskap\\resources\\Haskap',NATIVE_DATA='C:\\Users\\Ada Lovelace\\AppData\\Roaming\\Haskap\\backend-data';
test('native Windows opens a console on its launcher\'s --claude-signin: bundled Python, the local API\'s folders and environment',async()=>{
 const tmp=scratch(),log=[];try{
  assert.equal(signin.available('win32','native-windows'),true);
  const result=await signin.openTerminal({platform:'win32',backend:'native-windows',tmpdir:tmp,root:NATIVE_ROOT,dataHome:NATIVE_DATA,windowsPython:()=>NATIVE_PYTHON,spawnFn:fakeSpawn(log)});
  assert.equal(result.kind,'windows');assert(result.file.endsWith('Claude sign-in.cmd'));
  assert.equal(log[0].command,'cmd.exe');assert.equal(log[0].options.shell,false);assert.equal(log[0].options.windowsVerbatimArguments,true);
  assert.deepEqual(log[0].args,['/d','/s','/c','start "" "'+result.file+'"']);
  // The console gets the local API's allowlisted environment (local_backend.cjs backendEnvironment), never the app's own secrets.
  const env=log[0].options.env;assert(env&&env.PYTHONDONTWRITEBYTECODE==='1');
  assert(!Object.keys(env).some(key=>/^(ANTHROPIC_|CLAUDE_CODE_OAUTH|HASKAP_)/i.test(key)));
  const lines=fs.readFileSync(result.file,'utf8').split('\r\n');
  const launcher=NATIVE_ROOT+'\\desktop\\native-windows\\runtime\\launcher.py';
  const command=['"'+NATIVE_PYTHON.command+'"','"-B"','"-I"','"-B"','"'+launcher+'"','"--claude-signin"','"--source-root"','"'+NATIVE_ROOT+'"','"--data-root"','"'+NATIVE_DATA+'"'].join(' ');
  assert.equal(lines.filter(line=>line===command).length,1);
  assert(fs.existsSync(path.join(root,'desktop','native-windows','runtime','launcher.py')));
  assert(!lines.some(line=>/docker/i.test(line)));
  assert.equal(lines.at(-2),'(goto) 2>nul & rmdir /s /q "%~dp0."');assert(lines.includes('pause'));
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('native Windows sign-in refuses a missing runtime identity and folders a command script cannot carry, leaving nothing',async()=>{
 const tmp=scratch();try{
  for(const [rootPath,dataPath,said] of [[null,NATIVE_DATA,/Start Haskap first/],[NATIVE_ROOT,null,/Start Haskap first/],['relative\\Haskap',NATIVE_DATA,/Start Haskap first/],
    [NATIVE_ROOT,'C:\\Users\\a&b\\backend-data',/cannot carry safely/],['C:\\100%\\Haskap',NATIVE_DATA,/cannot carry safely/],[NATIVE_ROOT,'C:\\Users\\x\\',/cannot carry safely/]]){
   const log=[];
   await assert.rejects(signin.openTerminal({platform:'win32',backend:'native-windows',tmpdir:tmp,root:rootPath,dataHome:dataPath,windowsPython:()=>NATIVE_PYTHON,spawnFn:fakeSpawn(log)}),said);
   assert.deepEqual(log,[]);assert.deepEqual(fs.readdirSync(tmp),[]);
  }
  // A Python the manifest check refused is said as it is, and nothing is opened.
  await assert.rejects(signin.openTerminal({platform:'win32',backend:'native-windows',tmpdir:tmp,root:NATIVE_ROOT,dataHome:NATIVE_DATA,windowsPython:()=>{throw Error('no bundled Windows Python runtime');},spawnFn:fakeSpawn([])}),/no bundled Windows Python/);
  assert.deepEqual(fs.readdirSync(tmp),[]);
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('other hosts are unchanged: no item, and opening is refused',async()=>{
 for(const [platform,backend] of [['linux','docker'],['darwin','docker'],['win32','native'],['linux','native-windows'],['darwin','native-windows']]){
  assert.equal(signin.available(platform,backend),false);await assert.rejects(signin.openTerminal({platform,backend,spawnFn:fakeSpawn([])}),/not available/);
 }
});

test('Linux native sign-in uses the installed venv and the same backend account folder',posixOnly,async()=>{
 const tmp=scratch(),log=[];try{
  const fsApi={...fs,accessSync(file,mode){if(file==='/usr/bin/x-terminal-emulator')return;throw Error('not installed');}};
  const result=await signin.openTerminal({platform:'linux',backend:'native',root:"/home/me/Haskap copy's",dataHome:'/home/me/backend data',tmpdir:tmp,spawnFn:fakeSpawn(log),fsApi});
  assert.equal(result.kind,'linux');assert.equal(log[0].command,'/usr/bin/x-terminal-emulator');
  assert.deepEqual(log[0].args,['-e','/bin/bash',result.file]);assert.equal(log[0].options.shell,false);
  const text=fs.readFileSync(result.file,'utf8');
  assert(text.includes("HASKAP_HOME='/home/me/backend data'"));
  assert(text.includes(signin.shellQuote("/home/me/Haskap copy's/.venv/bin/python")+' -I '));
  assert(text.includes(signin.shellQuote("/home/me/Haskap copy's/desktop/linux/claude_signin.py")));
  assert.equal(fs.statSync(result.file).mode&0o777,0o700);
  assert(!/curl|sudo|docker|eval/.test(text));
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('Linux sign-in refuses missing runtime identity and missing terminals without leaving scripts',async()=>{
 const tmp=scratch();try{
  await assert.rejects(signin.openTerminal({platform:'linux',backend:'native',tmpdir:tmp,spawnFn:fakeSpawn([])}),/Start Haskap first/);
  assert.deepEqual(fs.readdirSync(tmp),[]);
  const fsApi={...fs,accessSync(){throw Error('missing');}};
  await assert.rejects(signin.openTerminal({platform:'linux',backend:'native',root:'/installed',dataHome:'/data',tmpdir:tmp,spawnFn:fakeSpawn([]),fsApi}),/No supported terminal/);
  assert.deepEqual(fs.readdirSync(tmp),[]);
 }finally{fs.rmSync(tmp,{recursive:true,force:true});}
});
test('Linux terminal selection uses only fixed executables and argument arrays',()=>{
 const fsApi={accessSync(file){if(file!=='/usr/bin/gnome-terminal')throw Error('missing');}};
 assert.deepEqual(signin.linuxTerminal('/private/script.sh',fsApi),['/usr/bin/gnome-terminal',['--wait','--','/bin/bash','/private/script.sh'],{}]);
});
