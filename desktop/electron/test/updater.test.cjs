'use strict';
// desktop/electron/test/updater.test.cjs
// Purpose: The app's own updates (updater.cjs, sign_update.cjs, the haskap://app/update actions):
//   versions order as Semantic Versioning says; only a manifest signed by a pinned key, of Haskap,
//   for the release's own and a newer version, is installable; downloads keep only the signed bytes;
//   GitHub is the only host read; each installation kind is put in place without root; the page is
//   told only validated fields.
// Used by: npm test (node --test test/*.test.cjs).
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),crypto=require('node:crypto');
const u=require('../updater.cjs'),signer=require('../sign_update.cjs'),policy=require('../policy.cjs');
const pair=()=>{const {publicKey,privateKey}=crypto.generateKeyPairSync('ed25519');return{pub:publicKey.export({type:'spki',format:'pem'}),key:privateKey.export({type:'pkcs8',format:'pem'})};};
const K=pair(),OTHER=pair();
const temp=()=>fs.mkdtempSync(path.join(os.tmpdir(),'haskap-updater-test-'));
const sha=b=>crypto.createHash('sha256').update(b).digest('hex');
function manifestFor(version,assets,extra={}){return Buffer.from(JSON.stringify({schema:1,product:'haskap-desktop',repo:'haskap-oss/Haskap',version,assets,...extra}));}
const sign=(bytes,key=K.key)=>crypto.sign(null,bytes,crypto.createPrivateKey(key)).toString('base64');
const PKG=Buffer.from('new AppImage bytes '.repeat(100));
const asset={name:'Haskap-0.8.0-alpha.1-linux-x86_64.AppImage',kind:'appimage',platform:'linux',arch:'x64',sha256:sha(PKG),size:PKG.length};
// A fake GitHub: a releases list and files by URL. Returns: fetch(url) as net.fetch answers.
function github(files,{redirect={}}={}){
  const seen=[];
  const fetch=async url=>{seen.push(url);const body=files[url];const final=redirect[url]||url;
    if(body===undefined)return{ok:false,status:404,url:final,headers:new Map(),body:null};
    const buf=Buffer.isBuffer(body)?body:Buffer.from(typeof body==='string'?body:JSON.stringify(body));
    return{ok:true,status:200,url:final,headers:new Map([['content-length',String(buf.length)]]),body:(async function*(){for(let i=0;i<buf.length;i+=100)yield buf.subarray(i,i+100);})()};};
  return{fetch,seen};
}
function release(version,{signed=true,manifest,signature,prerelease=true,draft=false}={}){
  const base='https://github.com/haskap-oss/Haskap/releases/download/v'+version+'/';const files={};
  const m=manifest||manifestFor(version,[{...asset,name:asset.name.replace('0.8.0-alpha.1',version)}]);
  const assets=[{name:asset.name.replace('0.8.0-alpha.1',version),browser_download_url:base+asset.name.replace('0.8.0-alpha.1',version)}];
  files[base+asset.name.replace('0.8.0-alpha.1',version)]=PKG;
  if(signed){assets.push({name:'haskap-update.json',browser_download_url:base+'haskap-update.json'},{name:'haskap-update.json.sig',browser_download_url:base+'haskap-update.json.sig'});files[base+'haskap-update.json']=m;files[base+'haskap-update.json.sig']=signature||sign(m);}
  return{entry:{tag_name:'v'+version,draft,prerelease,html_url:'https://github.com/haskap-oss/Haskap/releases/tag/v'+version,assets},files};
}
function feed(...releases){const files={[u.RELEASES_API]:releases.map(r=>r.entry)};for(const r of releases)Object.assign(files,r.files);return files;}

test('versions order as Semantic Versioning says, pre-releases before their release',()=>{
  const order=['0.6.9','0.7.0-alpha.1','0.7.0-alpha.2','0.7.0-alpha.10','0.7.0-beta','0.7.0-beta.1','0.7.0-rc.1','0.7.0','0.7.1','0.10.0','1.0.0'];
  for(let i=0;i+1<order.length;i++){assert(u.compareVersions(order[i],order[i+1])<0,order[i]+' < '+order[i+1]);assert(u.compareVersions(order[i+1],order[i])>0);}
  assert.equal(u.compareVersions('v0.7.0-alpha.1','0.7.0-alpha.1'),0);
  for(const bad of ['0.7','01.2.3','0.7.0-','latest','0.7.0+build','0.7.0-alpha..1',null])assert.equal(u.parseVersion(bad),null,String(bad));
});

test('a manifest is accepted only signed by a pinned key, Haskap’s, its release’s version and newer',()=>{
  const m=manifestFor('0.8.0-alpha.1',[asset]),opts={tag:'0.8.0-alpha.1',current:'0.7.0-alpha.1',keys:[K.pub]};
  assert.equal(u.verifyManifest(m,sign(m),opts).version,'0.8.0-alpha.1');
  assert.throws(()=>u.verifyManifest(m,sign(m,OTHER.key),opts),/not signed/);
  assert.throws(()=>u.verifyManifest(m,sign(m),{...opts,keys:u.PUBLIC_KEYS}),/not signed/);
  const flipped=Buffer.from(m);flipped[flipped.length-3]^=1;assert.throws(()=>u.verifyManifest(flipped,sign(m),opts));
  assert.throws(()=>u.verifyManifest(m,'not base64',opts),/malformed/);
  assert.throws(()=>u.verifyManifest(m,sign(m),{...opts,tag:'0.9.0'}),/does not match/);
  assert.throws(()=>u.verifyManifest(m,sign(m),{...opts,current:'0.8.0-alpha.1'}),/not newer/);
  assert.throws(()=>u.verifyManifest(m,sign(m),{...opts,current:'0.9.0'}),/not newer/);
  for(const extra of [{product:'other'},{repo:'evil/Haskap'},{schema:2}]){const x=manifestFor('0.8.0-alpha.1',[asset],extra);assert.throws(()=>u.verifyManifest(x,sign(x),opts),/not Haskap/);}
  for(const bad of [{...asset,name:'../evil.AppImage'},{...asset,kind:'deb'},{...asset,platform:'darwin'},{...asset,arch:'ia32'},{...asset,sha256:'ABC'},{...asset,size:0},{...asset,size:1e12}]){const x=manifestFor('0.8.0-alpha.1',[bad]);assert.throws(()=>u.verifyManifest(x,sign(x),opts),String(JSON.stringify(bad)));}
  const twice=manifestFor('0.8.0-alpha.1',[asset,asset]);assert.throws(()=>u.verifyManifest(twice,sign(twice),opts),/badly/);
});

test('check: none, available (signed, this kind), manual (signed, not installable here); unsigned releases are never announced',async()=>{
  const at={current:'0.7.0-alpha.1',platform:'linux',arch:'x64',kind:'appimage',keys:[K.pub]};
  let g=github(feed());assert.equal((await u.check({...at,fetch:g.fetch})).state,'none');
  g=github(feed(release('0.8.0-alpha.1'),release('0.7.0-alpha.1')));
  let found=await u.check({...at,fetch:g.fetch});assert.equal(found.state,'available');assert.equal(found.version,'0.8.0-alpha.1');assert.equal(found.offer.asset.sha256,sha(PKG));
  assert.match(found.notes,/^https:\/\/github\.com\/haskap-oss\/Haskap\/releases\/tag\/v0\.8\.0-alpha\.1$/);
  // the newest unsigned release falls back to the newest signed one
  g=github(feed(release('0.9.0-alpha.1',{signed:false}),release('0.8.0-alpha.1')));assert.equal((await u.check({...at,fetch:g.fetch})).version,'0.8.0-alpha.1');
  // a compromised account's unsigned or foreign-signed release: nothing at all, not even a link
  g=github(feed(release('0.9.0-alpha.1',{signed:false})));assert.deepEqual(await u.check({...at,fetch:g.fetch}),{state:'none',current:'0.7.0-alpha.1'});
  const m=manifestFor('0.9.0-alpha.1',[asset]);g=github(feed(release('0.9.0-alpha.1',{manifest:m,signature:sign(m,OTHER.key)})));
  assert.equal((await u.check({...at,fetch:g.fetch})).state,'none');
  const old=manifestFor('0.6.0',[asset]);g=github(feed(release('0.9.0-alpha.1',{manifest:old})));assert.equal((await u.check({...at,fetch:g.fetch})).state,'none');
  g=github(feed(release('0.8.0-alpha.1',{draft:true})));assert.equal((await u.check({...at,fetch:g.fetch})).state,'none');
  g=github(feed(release('0.8.0-alpha.1')));assert.equal((await u.check({...at,current:'0.7.0',fetch:g.fetch})).state,'none');
  g=github(feed(release('0.8.0-alpha.1')));found=await u.check({...at,kind:'deb',fetch:g.fetch});assert.equal(found.state,'manual');assert.equal(found.offer,undefined);
  g=github(feed(release('0.8.0-alpha.1')));assert.equal((await u.check({...at,kind:null,fetch:g.fetch})).state,'manual');
  g=github(feed(release('0.8.0-alpha.1',{signed:false})));assert.equal((await u.check({...at,kind:null,fetch:g.fetch})).state,'none');
});

test('only https GitHub addresses are read, before and after redirects, and bodies are size-capped',async()=>{
  for(const ok of ['https://api.github.com/x','https://github.com/a','https://objects.githubusercontent.com/b','https://release-assets.githubusercontent.com/c'])assert(u.allowedURL(ok),ok);
  for(const bad of ['http://github.com/a','https://github.com.evil.example/a','https://user:pw@github.com/a','https://github.com:8443/a','file:///etc/passwd','https://evil.example/'])assert(!u.allowedURL(bad),bad);
  const r=release('0.8.0-alpha.1');const files=feed(r);const g=github(files,{redirect:{[u.RELEASES_API]:'https://evil.example/releases'}});
  await assert.rejects(u.check({current:'0.7.0-alpha.1',kind:'appimage',platform:'linux',arch:'x64',keys:[K.pub],fetch:g.fetch}),/redirected/);
  await assert.rejects(u.readLimited({headers:new Map([['content-length','999']]),body:[]},10),/larger/);
  await assert.rejects(u.readLimited({headers:new Map(),body:(async function*(){yield Buffer.alloc(8);yield Buffer.alloc(8);})()},10),/larger/);
  assert.equal((await u.readLimited({headers:new Map(),body:(async function*(){yield Buffer.alloc(8);})()},10)).length,8);
});

test('download keeps only the signed bytes; anything else is deleted',async()=>{
  const userData=temp();const r=release('0.8.0-alpha.1');const g=github(feed(r));
  const found=await u.check({current:'0.7.0-alpha.1',kind:'appimage',platform:'linux',arch:'x64',keys:[K.pub],fetch:g.fetch});
  const progress=[];const file=await u.download(found.offer,{fetch:g.fetch,userData,onProgress:p=>progress.push(p)});
  assert.deepEqual(fs.readFileSync(file),PKG);assert.equal(progress.at(-1),1);if(process.platform!=='win32')assert.equal(fs.statSync(path.dirname(path.dirname(file))).mode&0o077,0);
  await u.confirmFile(file,found.offer.asset);
  fs.appendFileSync(file,'x');await assert.rejects(u.confirmFile(file,found.offer.asset),/changed/);
  const tampered={...r.files};tampered[found.offer.url]=Buffer.from(PKG).fill(65,0,4);fs.rmSync(file);
  await assert.rejects(u.download(found.offer,{fetch:github(tampered).fetch,userData}),/does not match/);
  assert.deepEqual(fs.readdirSync(path.dirname(file)),[]);
  const longer={...r.files};longer[found.offer.url]=Buffer.concat([PKG,Buffer.from('more')]);
  await assert.rejects(u.download(found.offer,{fetch:github(longer).fetch,userData}),/wrong size|larger/);
  // no Content-Length (chunked) is fine; a stalled body is aborted
  fs.rmSync(file,{force:true});const chunked=async url=>({...(await g.fetch(url)),headers:new Map()});assert.deepEqual(fs.readFileSync(await u.download(found.offer,{fetch:chunked,userData})),PKG);
  fs.rmSync(file);const ctl=new AbortController();const stalled=async(url,{signal})=>({ok:true,status:200,url,headers:new Map(),body:(async function*(){yield PKG.subarray(0,10);await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason)));})()});
  setTimeout(()=>ctl.abort(Error('stopped by test')),20);await assert.rejects(u.download(found.offer,{fetch:stalled,userData,signal:ctl.signal}),/stopped by test/);
  assert(!fs.existsSync(file+'.part'));
  // an earlier version's download is cleared away
  fs.mkdirSync(path.join(userData,'updates','0.7.9'),{recursive:true});await u.download(found.offer,{fetch:g.fetch,userData});
  assert.deepEqual(fs.readdirSync(path.join(userData,'updates')),['0.8.0-alpha.1']);
});

test('install kinds: AppImage, deb under /opt, the Mac bundle, Windows; none for an unpacked or unpackaged app',()=>{
  assert.equal(u.installKind({platform:'linux',env:{APPIMAGE:'/home/a/Haskap.AppImage',APPDIR:'/tmp/.mount_x'},execPath:'/tmp/.mount_x/haskap-desktop'}),'appimage');
  // $APPIMAGE inherited from another AppImage (a terminal, an editor) is never this app's
  assert.equal(u.installKind({platform:'linux',env:{APPIMAGE:'/home/a/Editor.AppImage',APPDIR:'/tmp/.mount_y'},execPath:'/opt/Haskap OSS/haskap-desktop'}),'deb');
  assert.equal(u.installKind({platform:'linux',env:{APPIMAGE:'/home/a/Editor.AppImage'},execPath:'/tmp/.mount_x/haskap-desktop'}),null);
  assert.equal(u.installKind({platform:'linux',env:{},execPath:'/opt/Haskap OSS/haskap-desktop'}),'deb');
  assert.equal(u.installKind({platform:'linux',env:{APPIMAGE:'relative.AppImage'},execPath:'/home/a/x/haskap-desktop'}),null);
  assert.equal(u.installKind({platform:'darwin',env:{},execPath:'/Applications/Haskap OSS.app/Contents/MacOS/Haskap OSS'}),'mac-zip');
  const installed=temp();fs.writeFileSync(path.join(installed,'Uninstall Haskap OSS.exe'),'');
  assert.equal(u.installKind({platform:'win32',env:{},execPath:path.join(installed,'Haskap.exe')}),'nsis');
  assert.equal(u.installKind({platform:'win32',env:{},execPath:path.join(temp(),'Haskap.exe')}),null);
  assert.equal(u.installKind({platform:'linux',env:{},execPath:'/opt/x',isPackaged:false}),null);
  assert.equal(u.enabled({isPackaged:true,env:{}}),true);assert.equal(u.enabled({isPackaged:true,env:{HASKAP_UPDATE_CHECK:'0'}}),false);assert.equal(u.enabled({isPackaged:false,env:{}}),false);
});

test('AppImage: the verified file replaces $APPIMAGE beside it and the app relaunches it',async()=>{
  const dir=temp(),target=path.join(dir,'Haskap.AppImage'),download=path.join(dir,'download.AppImage');
  fs.writeFileSync(target,'old');fs.writeFileSync(download,PKG);
  const offer={kind:'appimage',asset,manifest:{version:'0.8.0-alpha.1'}};
  const result=await u.apply(offer,download,{env:{APPIMAGE:target}});
  assert.deepEqual(result,{relaunch:{execPath:fs.realpathSync(target)}});assert.deepEqual(fs.readFileSync(target),PKG);if(process.platform!=='win32')assert.equal(fs.statSync(target).mode&0o777,0o755);
  assert.deepEqual(fs.readdirSync(dir).sort(),['Haskap.AppImage','download.AppImage']);
  fs.writeFileSync(download,'not it');await assert.rejects(u.apply(offer,download,{env:{APPIMAGE:target}}),/changed/);
});

test('deb: never asks for root; the verified package is handed over with the apt command',async()=>{
  const dir=temp(),file=path.join(dir,"Haskap-0.8.0-alpha.1-linux-amd64.deb");fs.writeFileSync(file,PKG);
  const result=await u.apply({kind:'deb',asset,manifest:{version:'0.8.0-alpha.1'}},file);
  assert.equal(result.manual.file,file);assert.equal(result.manual.command,"sudo apt install '"+file+"'");
  assert.equal(u.shellQuote("a'b"),"'a'\\''b'");
});

// (On a Mac or Linux file system: its paths are a Mac bundle's, which Windows paths are not.)
test('Mac: unpacked beside the app, checked (one app, bundle id, version, codesign) and swapped by two renames',{skip:process.platform==='win32'&&'a Mac bundle\'s paths'},async()=>{
  const apps=temp(),bundle=path.join(apps,'Haskap OSS.app'),execPath=path.join(bundle,'Contents','MacOS','Haskap OSS');
  fs.mkdirSync(path.dirname(execPath),{recursive:true});fs.writeFileSync(execPath,'old');
  const zip=path.join(temp(),'Haskap.zip');fs.writeFileSync(zip,PKG);
  const offer={kind:'mac-zip',asset,manifest:{version:'0.8.0-alpha.1'}};
  const fakeRun=({id='org.haskap.desktop',version='0.8.0-alpha.1',codesign=0,extra=false}={})=>{const calls=[];return{calls,run:(command,args)=>{calls.push([command,...args]);
    if(command==='/usr/bin/ditto'){const out=args[3];fs.mkdirSync(path.join(out,'Haskap OSS.app','Contents','MacOS'),{recursive:true});fs.writeFileSync(path.join(out,'Haskap OSS.app','Contents','MacOS','Haskap OSS'),'new');if(extra)fs.mkdirSync(path.join(out,'Other.app'));return{status:0};}
    if(command==='/usr/bin/plutil')return{status:0,stdout:args[1]==='CFBundleIdentifier'?id:version};
    if(command==='/usr/bin/codesign')return{status:codesign};return{status:1};}};};
  for(const[bad,why]of [[{id:'com.evil'},/not the Haskap app/],[{version:'0.7.0'},/not the version/],[{codesign:1},/signature does not verify/],[{extra:true},/exactly one app/]]){
    const f=fakeRun(bad);await assert.rejects(u.apply(offer,zip,{platform:'darwin',execPath,run:f.run}),why);
    assert.equal(fs.readFileSync(execPath,'utf8'),'old');assert.deepEqual(fs.readdirSync(apps),['Haskap OSS.app']);}
  const f=fakeRun();const result=await u.apply(offer,zip,{platform:'darwin',execPath,run:f.run});
  assert.deepEqual(result,{relaunch:{}});assert.equal(fs.readFileSync(execPath,'utf8'),'new');
  assert(f.calls.some(c=>c[0]==='/usr/bin/codesign'&&c.includes('--strict')&&c.includes('--deep')));
  assert.equal(fs.readdirSync(apps).filter(n=>n.startsWith('.haskap-update-')).length,1);
  u.cleanMacLeftovers(execPath);assert.deepEqual(fs.readdirSync(apps),['Haskap OSS.app']);
});

test('Windows: the verified per-user installer runs silently and detached, then the app quits',async()=>{
  const file=path.join(temp(),'Haskap-0.8.0-alpha.1-win-x64.exe');fs.writeFileSync(file,PKG);const started=[];
  const result=await u.apply({kind:'nsis',asset,manifest:{version:'0.8.0-alpha.1'}},file,{platform:'win32',start:(command,args,options)=>{started.push({command,args,options});return{unref(){}};}});
  assert.deepEqual(result,{quit:true});assert.equal(started[0].command,file);assert.deepEqual(started[0].args,['/S','--updated','--force-run']);assert.equal(started[0].options.shell,false);assert.equal(started[0].options.detached,true);
});

test('the page is told only validated fields, by one fixed script',()=>{
  const s=u.pageState({state:'available',version:'0.8.0-alpha.1',current:'0.7.0-alpha.1',notes:'https://evil.example/',message:'a\u2028b</script>',command:'x'.repeat(2000),progress:7,offer:{secret:1}});
  assert.deepEqual(Object.keys(s).sort(),['command','current','message','notes','progress','state','version']);
  assert.equal(s.notes,'');assert.equal(s.progress,1);assert.equal(s.command.length,600);assert(!s.message.includes('\u2028'));
  assert.equal(u.pageState({state:'rm -rf'}).state,'none');assert.equal(u.pageState({state:'available',version:'"><img>'}).version,'');
  const script=u.pageScript({state:'available',version:'0.8.0-alpha.1',message:'");alert(1)//'});
  assert(script.startsWith('window.HaskapUpdates&&window.HaskapUpdates.set({'));assert.equal(JSON.stringify(JSON.parse(script.slice(script.indexOf('(',30)+1,-1))),script.slice(script.indexOf('(',30)+1,-1));
});

test('the page may ask only for the two fixed update actions',()=>{
  assert.deepEqual(policy.appAction('haskap://app/update'),{name:'update'});assert.deepEqual(policy.appAction('haskap://app/update-check'),{name:'update-check'});
  for(const bad of ['haskap://app/update?version=9.9.9','haskap://app/update?url=https://evil.example/x.exe','haskap://app/update#x','haskap://app/update-check?force=1','haskap://evil/update'])assert.equal(policy.appAction(bad),null,bad);
});

test('sign_update: names give kind, system and architecture; the manifest verifies; foreign names are refused',()=>{
  const dir=temp(),names=['Haskap-0.8.0-alpha.1-linux-x86_64.AppImage','Haskap-0.8.0-alpha.1-linux-amd64.deb','Haskap-0.8.0-alpha.1-mac-arm64.zip','Haskap-0.8.0-alpha.1-win-x64.exe'];
  const files=names.map((n,i)=>{const f=path.join(dir,n);fs.writeFileSync(f,'pkg'+i);return f;});
  const {manifest,signature}=signer.build({version:'0.8.0-alpha.1',files,key:K.key,keys:[K.pub]});
  const m=u.verifyManifest(manifest,signature,{tag:'0.8.0-alpha.1',current:'0.7.0-alpha.1',keys:[K.pub]});
  assert.deepEqual(m.assets.map(a=>[a.kind,a.platform,a.arch]),[['appimage','linux','x64'],['deb','linux','x64'],['mac-zip','darwin','arm64'],['nsis','win32','x64']]);
  assert.equal(m.assets[2].sha256,sha(Buffer.from('pkg2')));
  assert.throws(()=>signer.build({version:'0.8.0-alpha.1',files,key:OTHER.key,keys:[K.pub]}),/not signed/);
  assert.throws(()=>signer.describe('Haskap-0.9.0-linux-x64.deb','0.8.0-alpha.1'),/not a Haskap/);
  assert.throws(()=>signer.describe('Haskap-0.8.0-alpha.1-win-x64.deb','0.8.0-alpha.1'),/does not match/);
  assert.throws(()=>signer.describe('Haskap-0.8.0-alpha.1-linux-ia32.deb','0.8.0-alpha.1'),/architecture/);
});

test('the pinned release key is a valid Ed25519 public key',()=>{for(const key of u.PUBLIC_KEYS)assert.equal(crypto.createPublicKey(key).asymmetricKeyType,'ed25519');});

test('isReleasePage: only a release tag page, no traversal, query or other host',()=>{
  const ok='https://github.com/haskap-oss/Haskap/releases/tag/v0.8.0-alpha.1';
  const canonical='https://github.com/haskap-oss/haskap/releases/tag/v0.8.0-alpha.1';
  assert.equal(u.isReleasePage(ok),true);
  assert.equal(u.isReleasePage(canonical),true);
  assert.equal(u.pageState({state:'available',notes:canonical}).notes,canonical);
  for(const bad of['https://github.com/haskap-oss/Haskap/releases/../../evil/x','https://github.com/haskap-oss/Haskap/releases/tag/..','https://github.com/haskap-oss/Haskap/releases/tag/%2e%2e/x',ok+'?a=1',ok+'#x','https://github.com/haskap-oss/Haskap/releases/','https://evil.example/haskap-oss/Haskap/releases/tag/v1',undefined])assert.equal(u.isReleasePage(bad),false,String(bad));
  assert.equal(u.pageState({state:'available',notes:'https://github.com/haskap-oss/Haskap/releases/../../evil/x'}).notes,'');
  assert.equal(u.pageState({state:'available',notes:ok}).notes,ok);
});
