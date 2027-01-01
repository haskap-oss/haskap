'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');const p=require('../policy.cjs'),r=require('../runtime.cjs');
test('only exact loopback backend origin can navigate; userinfo and remote aliases refused',()=>{const origin='http://127.0.0.1:8765';assert(p.backendNavigation(origin+'/#setup=secret',origin));for(const url of ['https://127.0.0.1:8765/','http://localhost:8765/','http://127.0.0.1:8766/','http://127.0.0.1.evil:8765/','http://evil@127.0.0.1:8765/','file:///etc/passwd','javascript:alert(1)'])assert(!p.backendNavigation(url,origin),url);assert(p.backendResource('blob:'+origin+'/id',origin));assert(!p.backendResource('blob:https://evil.example/id',origin));});
test('startup paths and external scheme are narrow',()=>{assert(p.startupURL(p.STARTUP));assert(!p.startupURL('haskap://startup/preload.cjs'));assert(!p.startupURL('haskap://startup/../main.cjs'));assert(p.externalURL('https://github.com/haskap-oss/Haskap'));assert(!p.externalURL('file:///tmp/test'));assert(!p.externalURL('https://user:pass@example.com/'));});
test('startup permits only the exact bundled branding assets with their real MIME types',()=>{
  for(const [file,type]of [['assets/haskap-oss.svg','image/svg+xml'],['assets/fonts/Geist-Variable.woff2','font/woff2'],['assets/fonts/InstrumentSerif-Italic.woff2','font/woff2']]){
    const url='haskap://startup/'+file;assert(p.startupURL(url));assert.equal(p.startupContentType(url),type);
  }
  for(const suffix of ['assets/other.png','assets/fonts/other.woff2','assets/../preload.cjs','assets/%2e%2e/preload.cjs','assets/haskap-oss.svg?x=1','assets/haskap-oss.svg#x','assets/haskap.png'])assert(!p.startupURL('haskap://startup/'+suffix));
  assert(!p.startupURL('haskap://startup:123/assets/haskap-oss.svg'));
});
test('page application actions are exactly the fixed haskap://app addresses',()=>{assert.deepEqual(p.appAction('haskap://app/open-browser'),{name:'open-browser'});for(const url of ['haskap://app/open-browser?x=1','haskap://app/open-browser#frag','haskap://app/remove','haskap://app/','haskap://app','haskap://startup/open-browser','haskap://evil.com/open-browser','haskap://user@app/open-browser','https://app/open-browser','haskap://app/open-terminal','not a url'])assert.equal(p.appAction(url),null,url);});
test('the Claude sign-in terminal is one fixed action with nothing from the page',()=>{assert.deepEqual(p.appAction('haskap://app/claude-signin'),{name:'claude-signin'});for(const url of ['haskap://app/claude-signin?cmd=x','haskap://app/claude-signin#x','haskap://app/claude-signin/','haskap://evil/claude-signin','haskap://user@app/claude-signin'])assert.equal(p.appAction(url),null,url);});
test('page removal actions allow exactly the two fixed modes',()=>{assert.deepEqual(p.appAction('haskap://app/remove?mode=app'),{name:'remove',mode:'app'});assert.deepEqual(p.appAction('haskap://app/remove?mode=all'),{name:'remove',mode:'all'});for(const url of ['haskap://app/remove','haskap://app/remove?mode=everything','haskap://app/remove?mode=app&x=1','haskap://app/remove?x=app','haskap://app/remove?mode=App','haskap://app/remove?mode=app#f','haskap://app/remove/'])assert.equal(p.appAction(url),null,url);});
test('bootstrap grants are accepted for backend but redacted from logs',()=>{const text='Ready: http://127.0.0.1:8765/#setup=secret';assert.equal(p.bootLink(text),'http://127.0.0.1:8765/#setup=secret');assert(!p.redact(text).includes('secret'));assert(!p.redact('?access_token=abc&code=def').includes('abc'));assert.equal(p.bootLink('https://remote.example/'),null);});
test('redact covers the secret shapes backend output actually carries',()=>{
 const secrets=['Authorization: Bearer abcdef0123456789','Authorization: Basic dXNlcjpwYXNz','authorization: token abcdef0123456789','retrying with Bearer abcdef0123456789.','key sk-ant-abcdefghijklmnopqrstuvwx','key sk-proj-abcdefghijklmnopqrstuvwx','token ghp_abcdefghijklmnopqrstuvwx','token github_pat_abcdefghijklmnopqrstuvwx','aws AKIAIOSFODNN7EXAMPLE','slack xoxb-1234567890-abcdefghij','google AIzaSyA-1234567890abcdefghijklmnopqrstu','gitlab glpat-abcdefghijklmnopqrst','clone https://me:hunter2@github.com/haskap-oss/Haskap.git','GET /cb?api_key=abc123&next=/home','GET /cb?client_secret=abc123&refresh_token=def456','-----BEGIN RSA PRIVATE KEY-----\nMIIsecretbody\n-----END RSA PRIVATE KEY-----','-----BEGIN PRIVATE KEY-----\n'+'unterMinated9secret'.repeat(4)+''];
 for(const line of secrets){
  const out=p.redact(line);
  for(const leaked of ['abcdef0123456789','dXNlcjpwYXNz','abcdefghijklmnopqrstuvwx','AKIAIOSFODNN7EXAMPLE','xoxb-1234567890','AIzaSyA-1234567890','glpat-abcdefghijklmnopqrst','hunter2','abc123','def456','MIIsecretbody',''+'unterMinated9secret'.repeat(4)+''])assert(!out.includes(leaked),line+' -> '+out);
 }
 assert.match(p.redact('Authorization: Bearer abcdef0123456789'),/Authorization: \[private\]/);
 assert.match(p.redact('clone https://me:hunter2@github.com/x.git'),/https:\/\/\[private\]@github\.com/);
 assert.match(p.redact('GET /cb?api_key=abc123&next=/home'),/api_key=\[private\]&next=\/home/);
 // Ordinary log lines pass through untouched.
 for(const line of ['installed 111 entries in 42s; token count 1234; code review done','see https://github.com/haskap-oss/Haskap for the task-force notes','the secretary asked about basic auth and bearer bonds','AKIA is an airport code; sk-1 is a ski lift'])assert.equal(p.redact(line),line);
});
test('workspace has no preload or node integration and keeps browser sandbox',()=>{assert.equal(p.WORKSPACE_PREFERENCES.nodeIntegration,false);assert.equal(p.WORKSPACE_PREFERENCES.contextIsolation,true);assert.equal(p.WORKSPACE_PREFERENCES.sandbox,true);assert.equal(p.WORKSPACE_PREFERENCES.webSecurity,true);assert(!Object.hasOwn(p.WORKSPACE_PREFERENCES,'preload'));const main=fs.readFileSync(path.join(__dirname,'../main.cjs'),'utf8');assert(main.includes('verifySender(event)'));assert(main.includes("app.requestSingleInstanceLock()"));assert(!main.includes("--no-sandbox"));});
test('Mac and Windows default to their no-VM local API; Linux runs natively',()=>{assert.equal(r.backendFor('linux'),'native');assert.equal(r.backendFor('darwin'),'native-macos');assert.equal(r.backendFor('win32'),'native-windows');assert.throws(()=>r.backendFor('win32','native'));assert.throws(()=>r.backendFor('linux','lima'));assert.throws(()=>r.backendFor('darwin','remote'));assert.throws(()=>r.backendFor('darwin','lima'));});
test('launch commands use argument arrays, real runtime checks and full tool installation by default',()=>{const python={command:'C:\\Python\\python.exe',prefix:[]};const win=r.commandFor('/source','run',{platform:'win32',arch:'x64',python,backend:'docker'});assert.deepEqual(win.args.slice(-3),['--backend','docker','--no-browser']);assert(!win.args.includes('--required-only')); });
test('native action does not route through Docker and unknown actions fail',()=>{const linux=r.commandFor('/source','run',{platform:'linux',arch:'x64',machine:'x86_64'});assert.equal(linux.command,'/bin/bash');assert(linux.args[0].endsWith('/setup.sh'));assert(!linux.args.includes('docker'));assert.throws(()=>r.commandFor('/source','delete-everything',{platform:'linux',arch:'x64',machine:'x86_64'}));});
test('ARM64 Windows uses the same checked opt-in Docker path as x86-64',()=>{const python={command:'C:\\Python\\python.exe',prefix:[]};for(const [arch,machine] of [['x64','x86_64'],['arm64','arm64'],['x64','arm64']]){const win=r.commandFor('C:\\Haskap','run',{platform:'win32',arch,machine,python,backend:'docker'});assert.equal(win.command,python.command);assert.deepEqual(win.args.slice(-4),['run','--backend','docker','--no-browser']);}});
test('ARM64 Linux runs natively; emulated or unsupported builds are refused',()=>{const native=r.commandFor('/source','doctor',{platform:'linux',arch:'arm64',machine:'aarch64'});assert.equal(native.command,'/source/.venv/bin/harness');assert.deepEqual(native.args,['preflight']);assert.throws(()=>r.commandFor('/source','run',{platform:'linux',arch:'x64',machine:'aarch64'}),/emulation/);assert.throws(()=>r.commandFor('/source','run',{platform:'linux',arch:'arm64',machine:'x86_64'}),/emulation/);for(const arch of ['ia32','arm','riscv64'])for(const platform of ['linux','win32'])assert.throws(()=>r.commandFor('/source','run',{platform,arch,machine:'x86_64',python:{command:'py',prefix:[]}}),/x86-64 or ARM64/);assert.doesNotThrow(()=>r.checkArch('darwin','arm64','arm64'));});
test('native Linux copy refuses an emulated build before touching user data',()=>{const os=require('node:os');const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-arch-'));try{assert.throws(()=>r.prepareRoot('/missing-source',home,{platform:'linux',arch:'x64',machine:'aarch64',backend:'native'}),/emulation/);assert.deepEqual(fs.readdirSync(home),[]);}finally{fs.rmSync(home,{recursive:true,force:true});}});
test('icons and same canonical source staging are configured on all three OSes',()=>{const {windowsBuildConfig}=require('../build.cjs');const pkg=require('../package.json');assert.equal(pkg.build.appId,'org.haskap.desktop');for(const os of ['linux','mac'])assert(pkg.build[os].icon);assert(!Object.hasOwn(pkg.build,'win')&&!Object.hasOwn(pkg.build,'nsis'),'Windows packaging lives in desktop/windows/installer.json');const windows=windowsBuildConfig();assert(windows.win.icon);assert.equal(windows.nsis.createDesktopShortcut,true);assert.equal(windows.nsis.createStartMenuShortcut,true);assert.equal(pkg.build.publish,null);assert(pkg.build.extraResources.some(x=>x.to==='Haskap'));});

test('workspace commands are a closed allowlist of existing control scripts',()=>{const vm=require('node:vm');for(const command of ['newConversation','settings','home']){const script=p.workspaceCommandScript(command);assert.equal(typeof script,'string');new vm.Script(script);assert(!script.includes('fetch('));assert(!script.includes('ipcRenderer'));}for(const unknown of ['constructor','run','doctor','javascript:alert(1)','settings; process.exit()'])assert.equal(p.workspaceCommandScript(unknown),null);});
test('Mac doctor reports the real probe and status reports the verified state, never a VM',async()=>{
 const calls=[];const host={python:'/fixture/python',start:async()=>{calls.push('start');return 'http://127.0.0.1:8765/';},stop:async()=>{calls.push('stop');},status:()=>'runtime: native macOS process; no virtual machine\nagent execution: blocked'};
 const runDoctor=async(root,{python,onOutput})=>{calls.push(['doctor',root,python]);onOutput('NOT READY');return 'READINESS\nNOT READY';};
 const seen=[];const report=await r.launch('/source','doctor',{platform:'darwin',backend:'native-macos',backendHost:host,runDoctor,onOutput:t=>seen.push(t)});
 assert.match(report,/NOT READY/);assert.deepEqual(calls,[['doctor','/source','/fixture/python']]);assert.deepEqual(seen,['NOT READY']);
 const status=await r.launch('/source','status',{platform:'darwin',backend:'native-macos',backendHost:host,runDoctor});assert.match(status,/agent execution: blocked/);assert.match(status,/no virtual machine/);
 await assert.rejects(r.launch('/source','build',{platform:'darwin',backend:'native-macos',backendHost:host,runDoctor}),/unavailable/);
 assert.deepEqual(calls,[['doctor','/source','/fixture/python']]);
});

test('native-windows is the Windows default, on win32 only; Docker is the opt-in',()=>{
 assert.equal(r.backendFor('win32'),'native-windows');assert.equal(r.backendFor('win32','native-windows'),'native-windows');assert.equal(r.backendFor('win32','docker'),'docker');
 assert.throws(()=>r.commandFor('C:\\src','run',{platform:'win32'}),/managed local API/);
 for(const platform of ['linux','darwin'])assert.throws(()=>r.backendFor(platform,'native-windows'),/Unsupported/);
 assert.throws(()=>r.backendFor('win32','native-macos'));assert.throws(()=>r.backendFor('win32','native'));
 assert.throws(()=>r.commandFor('C:\\src','run',{platform:'win32',backend:'native-windows'}),/managed local API/);
});
test('native-windows launches through the local backend host, never a shell',async()=>{
 const calls=[];const host={python:null,start:async(root,home)=>{calls.push(['start',root,home]);return 'http://127.0.0.1:8765/';},stop:async()=>calls.push(['stop']),status:()=>'runtime: native Windows process'};
 const runDoctor=async(root,o)=>{calls.push(['doctor',o.platform]);return 'NOT READY';};
 assert.equal(await r.launch('C:\\src','run',{platform:'win32',backend:'native-windows',backendHost:host,dataHome:'C:\\d'}),'http://127.0.0.1:8765/');
 await r.launch('C:\\src','doctor',{platform:'win32',backend:'native-windows',backendHost:host,runDoctor});
 await r.launch('C:\\src','stop',{platform:'win32',backend:'native-windows',backendHost:host});
 assert.deepEqual(calls,[['start','C:\\src','C:\\d'],['doctor','win32'],['stop']]);
 await assert.rejects(r.launch('C:\\src','build',{platform:'win32',backend:'native-windows',backendHost:host}),/unavailable/);
 await assert.rejects(r.launch('/src','run',{platform:'linux',backend:'native-windows',backendHost:host}),/Unsupported/);
});
test('the workspace may use the microphone and the clipboard write on the backend origin only, never the camera',()=>{
  const o='http://127.0.0.1:8765',u=o+'/';
  assert(p.workspacePermission('media',u,o,['audio']));assert(p.workspacePermission('media',u,o,'audio'));
  assert(!p.workspacePermission('media',u,o,['audio','video']));assert(!p.workspacePermission('media',u,o,['video']));
  assert(!p.workspacePermission('media',u,o,'video'));assert(!p.workspacePermission('media',u,o,undefined));assert(!p.workspacePermission('media',u,o,[]));
  assert(!p.workspacePermission('media','http://127.0.0.1:9999/',o,['audio']));assert(!p.workspacePermission('media','https://example.com/',o,['audio']));
  assert(!p.workspacePermission('media',u,null,['audio']));assert(p.workspacePermission('clipboard-sanitized-write',u,o));
  for(const other of ['notifications','geolocation','display-capture','clipboard-read'])assert(!p.workspacePermission(other,u,o,['audio']));
});
test('the spellchecker follows Haskap\'s language: its own dictionary, else a regional one, with American English beside it',()=>{
  const avail=['af','de','de-DE','en-AU','en-GB','en-US','es','es-419','fr','pt-BR','pt-PT','nb','tl'];
  assert.deepEqual(p.spellLanguages('fr',avail),['fr','en-US']);assert.deepEqual(p.spellLanguages('pt',avail),['pt-BR','en-US']);
  assert.deepEqual(p.spellLanguages('en',avail),['en-US']);assert.deepEqual(p.spellLanguages('fil',avail),['tl','en-US']);assert.deepEqual(p.spellLanguages('no',avail),['nb','en-US']);
  for(const code of ['zh','ja','','x','fr-CA','../fr'])assert.deepEqual(p.spellLanguages(code,avail),[],code);assert.deepEqual(p.spellLanguages('fr',null),[]);
  const main=fs.readFileSync(path.join(__dirname,'../main.cjs'),'utf8');assert(main.includes('x-haskap-language-in-force'));assert(main.includes("process.platform!=='darwin'"));
});

test('the page a run built is shown only from its own address, on the backend\'s port',()=>{
  const origin='http://127.0.0.1:8765',token='0123456789abcdef0123456789abcdef',page='http://'+token+'.localhost:8765/';
  assert(p.sitePage(page,origin));assert(p.sitePage(page+'assets/a.js?x=1',origin));
  for(const url of ['http://'+token+'.localhost:8766/','https://'+token+'.localhost:8765/','http://'+token+'.localhost.evil.com:8765/','http://'+token+'.evil.com:8765/','http://x.localhost:8765/','http://localhost:8765/','http://a@'+token+'.localhost:8765/','http://'+token+'.localhost:8765','javascript:1',null])assert(!p.sitePage(url,origin),String(url));
  assert(!p.sitePage(page,null));assert(!p.backendNavigation(page,origin));assert(!p.backendResource(page,origin));assert.equal(p.externalURL(page),null);
  assert(!p.workspacePermission('clipboard-sanitized-write',page,origin));assert(!p.workspacePermission('media',page,origin,['audio']));
});
test('the start at login is on, off or asked for, and nothing else',()=>{assert.deepEqual(p.appAction('haskap://app/login?on=1'),{name:'login',on:true});assert.deepEqual(p.appAction('haskap://app/login?on=0'),{name:'login',on:false});assert.deepEqual(p.appAction('haskap://app/login'),{name:'login',on:null});for(const url of ['haskap://app/login?on=yes','haskap://app/login?on=1&on=0','haskap://app/login?on=1&path=/x','haskap://app/login?file=x','haskap://app/login#x','haskap://app/login/','haskap://evil/login?on=1'])assert.equal(p.appAction(url),null,url);});

test('the page may leave far messages undrawn only when surely no screen reader is in use',()=>{
  const told=(on,features)=>p.readerScript(on,features).endsWith("'data-no-reader',true)");
  assert.equal(told(false,[]),true);
  for(const [on,features] of [[true,[]],[false,['nativeAPIs']],[true,['screenReader']],[undefined,[]],[false,null],[false,undefined]])assert.equal(told(on,features),false,JSON.stringify([on,features]));
});
const PRIVATE='PRIVATE'+' KEY',BODY=Array.from({length:12},(_,i)=>`Zx${i}Qw`.padEnd(8,'k')+'aB3Qwx9T'.repeat(7)).concat('Qw9xZ3Qw9x+Tg1Z==');
// The lines of a made-up key of each kind.
const KEYS={
  rsa:[`-----BEGIN RSA ${PRIVATE}-----`,...BODY,`-----END RSA ${PRIVATE}-----`],
  locked:[`-----BEGIN ENCRYPTED ${PRIVATE}-----`,'Proc-Type: 4,ENCRYPTED','DEK-Info: AES-256-CBC,'+'0A1B2C3D'.repeat(4),'',...BODY,`-----END ENCRYPTED ${PRIVATE}-----`],
  pgp:[`-----BEGIN PGP ${PRIVATE} BLOCK-----`,'Version: GnuPG v2.0.22 (GNU/Linux)','',...BODY,'=aB3d',`-----END PGP ${PRIVATE} BLOCK-----`],
  putty:['Private-Lines: 13',...BODY,'Private-MAC: '+'0a1b2c3d'.repeat(8)],
};
const hides=(out,said)=>assert.doesNotMatch(out,/Qw|aB3Q/,said);
// What a log of text shows in the end, cut in pieces at the places of cuts; waits: whether each waited for the next.
function logged(text,cuts,waits=false){
  let out='',from=0,late=()=>{};const real=global.setTimeout;
  if(waits)global.setTimeout=(f)=>{late=f;return{unref(){}};};
  try{const show=p.redactor(rest=>{out+=rest;});for(const to of [...cuts,text.length]){out+=show(text.slice(from,to));from=to;late();}return out+show.end();}
  finally{global.setTimeout=real;}
}
test('a private key that comes in pieces cut anywhere is shown in none of them, and what is around it is',()=>{
  for(const [kind,lines] of Object.entries(KEYS))for(const end of ['\n','\r\n'])for(const before of ['','web-1  | ','[INFO] ','\x1b[32m#12 0.3\x1b[0m ']){
    const text=['before',...lines.map(x=>before+x),'after: 3 files','Downloading 40%'].join(end),said=[kind,before,end].join('|'),begin=text.indexOf(lines[0]),last=text.indexOf(lines.at(-1));
    const all=[[],...[1,7,64,200].map(size=>Array.from({length:Math.floor(text.length/size)},(_,i)=>i*size))];
    for(let i=0;i<lines[0].length+3;i++)all.push([begin+i]);
    for(let i=0;i<lines.at(-1).length+3;i++)all.push([last+i]);
    for(const cuts of all){
      const out=logged(text,cuts);hides(out,said+cuts.slice(0,3));
      assert.match(out,/^before\r?\n/,said);assert.ok(out.includes('[private]')&&out.endsWith(['after: 3 files','Downloading 40%'].join(end)),said+cuts.slice(0,3)+out);
    }
    for(const cuts of all.filter(x=>x.length<2)){
      const out=logged(text,cuts,true);hides(out,said+cuts);assert.ok(out.endsWith('Downloading 40%'),said+cuts+out);
    }
  }
});
test('who only speaks of a key takes nothing from the log, and no line of it waits for ever',()=>{
  const after=['Downloading 40%','Error: no space left on device','4096','','Could not read /home/someone/Documents/Work/Projects/keys/id_rsa'];
  for(const first of [KEYS.rsa[0],'expected '+KEYS.rsa[0]+' here',KEYS.pgp[0],KEYS.putty[0]])for(const size of [1,9,5000]){
    const text=[first,...after].join('\n'),cuts=Array.from({length:Math.floor(text.length/size)},(_,i)=>i*size);
    for(const waits of [false,true]){const out=logged(text,cuts,waits);for(const line of after)assert.ok(out.includes('\n'+line),first+size+waits+out);}
  }
  // (Another line between a key's own.)
  hides(logged(KEYS.rsa.slice(0,-1).flatMap(x=>[x,'Downloading 40%']).join('\n'),[]));
  const show=p.redactor();
  assert.equal(show('Downloading 40'),'Downloading ');assert.equal(show('%\r'),'40%\r');
  assert.equal(show('token ghp_'+'a1B2'),'token ');assert.equal(show('c3D4'.repeat(6)+'\n'),'[private]\n');
  assert.equal(show('no newline'),'no ');assert.equal(show.end(),'newline');
});
test('a part of a private key is taken out of a text, also where its first line was cut off',()=>{
  for(const [kind,lines] of Object.entries(KEYS))for(const before of ['','stdout: ']){
    const key=lines.map(x=>before+x);
    for(let first=0;first<key.length-1;first++)for(let last=first+2;last<=key.length;last++){
      if(first&&last<key.length)continue;
      const out=p.redact([...key.slice(first,last),'ok: done'].join('\n'));hides(out,[kind,before,first,last].join()+out);assert.ok(out.endsWith('ok: done'));
    }
  }
  const whole=KEYS.rsa.slice(0,-1).join('\n');
  for(let i=1;i<whole.indexOf('\n');i++)hides(p.redact(whole.slice(i)),String(i));
  for(let i=2;i<60;i+=5)hides(p.redact(KEYS.rsa.join('\n').slice(KEYS.rsa[0].length+i)),String(i));
  hides(p.redact(JSON.stringify(KEYS.rsa.join('\n'))));
  const certificate=KEYS.rsa.join('\n').replaceAll(`RSA ${PRIVATE}`,'CERTIFICATE');
  for(const text of [certificate,BODY.join('\n'),'-----\ndone','a '+PRIVATE+' is never shown'])assert.equal(p.redact(text),text);
});
test('a key whose lines stand in code or in a page, or have another line between them, is taken out where its end is missing',()=>{
  const around={js:x=>'  "'+x+'\\n" +',sh:x=>'echo '+x+' >> k',html:x=>x+'<br>',xml:x=>'<l>'+x+'</l>',level:(x,i)=>['[INFO] ','[DEBUG] '][i%2]+x,
    id:(x,i)=>`[${(i*7919).toString(16)}] `+x,clock:(x,i)=>`${i%12+1}:05:07 ${i%2?'AM':'PM'} `+x,quote:(x,i)=>'> '.repeat(i%3+1)+x,number:(x,i)=>`#12 ${i*0.5} `+x,first:(x,i)=>(i?'web | ':'')+x};
  for(const [name,put] of Object.entries(around))for(const between of [false,true]){
    const lines=KEYS.rsa.slice(0,12).map(put).flatMap((x,i)=>between&&i%4===2?[x,`db-1 | query ${i} ok`]:[x]),text=['before',...lines].join('\n');
    for(const out of [p.redact(text),logged(text,[]),logged(text,Array.from({length:Math.floor(text.length/50)},(_,i)=>i*50))]){
      hides(out,name+between+out);assert.ok(out.startsWith('before\n')&&(!between||out.includes('query 10 ok')),name+out);
    }
  }
});
test('checksums, addresses and other keys stay after a line that only speaks of a private key',()=>{
  const sum=n=>'aB3dE5/gH7+j'.repeat(20).slice(0,n-2)+'==';
  const after=['integrity sha512-'+sum(88),'"integrity": "sha384-'+sum(64)+'"','x v1.2.0 h1:'+sum(44),'ssh-rsa AAAAB3'+sum(366)+' me@host','ssh-ed25519 '+sum(68)+' me@host',
    sum(28)+'.'+sum(80)+'.'+sum(44),'<img src="data:image/png;base64,'+sum(268)+'">','getUserAccountSettingsFromRemoteServer2WithRetry()','added 312 packages in 4s'];
  const text=['it starts with '+KEYS.rsa[0],...after,'the end'].join('\n');
  for(const out of [p.redact(text),logged(text,[]),logged(text,Array.from({length:Math.floor(text.length/9)},(_,i)=>i*9))])for(const line of [...after,'the end'])assert.ok(out.includes(line),line+out);
});
test('a very long line takes a time that grows with its length, in one piece and in many',()=>{
  const n=30000,data=BODY.slice(0,12).join('').repeat(50).slice(0,n);
  const long={json:'{"a":"'+'x1","b":"'.repeat(n/9)+'".',data:'url(data:image/png;base64,'+data+').',address:'https://example.com/?q='+'a%20b&c='.repeat(n/8)+'%',dots:'.'.repeat(n),
    begins:KEYS.rsa[0].repeat(1100),ends:KEYS.rsa.at(-1).repeat(1100),after:KEYS.rsa[0]+'\n'+'.'.repeat(n),lines:(KEYS.rsa[0]+'\n').repeat(5000)};
  for(const [name,text] of Object.entries(long))for(const size of [text.length,1024,30]){
    const at=performance.now();logged(text,Array.from({length:Math.floor(text.length/size)},(_,i)=>i*size));p.redact(text);
    const took=performance.now()-at;assert.ok(took<1500,`${name} in pieces of ${size}: ${Math.round(took)} ms`);
  }
});
