'use strict';
// desktop/electron/sign_update.cjs
// Purpose: Writes a release's update manifest and its signature (updater.cjs: haskap-update.json and
//   haskap-update.json.sig) from the built packages, so installed apps can update to that release.
//   Run by the maintainer who publishes a release, on the machine holding the release key; it reads
//   the packages and the key, writes two files beside the packages, and uploads nothing.
// Used by: docs/maintainers/releasing.md; test/updater.test.cjs.
//
//   node sign_update.cjs --key ~/haskap-update-signing-key.pem --version 0.8.0-alpha.1 dist/Haskap-*.{AppImage,deb,zip,exe}
//
// Each package's kind, system and architecture come from its name (Haskap-<version>-<os>-<arch>.<ext>,
// as electron-builder names them); a name that does not say them is refused, and so is a package
// whose name does not carry --version. The signature is checked against updater.cjs's pinned keys
// before anything is written, so a manifest signed with a key the app does not know is never made.
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const updater=require('./updater.cjs');
const ARCH={x64:'x64',amd64:'x64',x86_64:'x64',arm64:'arm64',aarch64:'arm64'};
const KIND_BY_EXT={'.appimage':'appimage','.deb':'deb','.zip':'mac-zip','.exe':'nsis'};
// Returns: {kind, platform, arch} from a package's file name. Errors: a name that does not say them.
function describe(name,version){
  if(!name.startsWith('Haskap-'+version+'-'))throw Error(name+' is not a Haskap '+version+' package.');
  const ext=path.extname(name).toLowerCase(),kind=KIND_BY_EXT[ext];if(!kind)throw Error(name+': no update kind for '+ext+'.');
  const parts=name.slice(('Haskap-'+version+'-').length,-ext.length).split('-');
  const arch=ARCH[(parts[parts.length-1]||'').toLowerCase()];if(!arch)throw Error(name+': no architecture in the name.');
  const platform=updater.KINDS[kind].platform;
  const os={linux:['linux'],darwin:['mac','darwin','macos'],win32:['win','windows']}[platform];
  if(!os.includes((parts[0]||'').toLowerCase()))throw Error(name+': the system in the name does not match '+ext+'.');
  return{kind,platform,arch};
}
function hashFile(file){const hash=crypto.createHash('sha256');const fd=fs.openSync(file,'r');const buf=Buffer.alloc(1<<20);let n;try{while((n=fs.readSync(fd,buf,0,buf.length,null))>0)hash.update(buf.subarray(0,n));}finally{fs.closeSync(fd);}return hash.digest('hex');}
// Returns: {manifest (Buffer), signature (string)}.
function build({version,files,key,keys=updater.PUBLIC_KEYS}){
  if(!updater.parseVersion(version)||version.startsWith('v'))throw Error('--version must be a version such as 0.8.0-alpha.1.');
  if(!files.length)throw Error('Name the packages to sign.');
  const assets=files.map(file=>{const name=path.basename(file);return{name,...describe(name,version),sha256:hashFile(file),size:fs.statSync(file).size};});
  const manifest=Buffer.from(JSON.stringify({schema:1,product:'haskap-desktop',repo:updater.REPO,version,assets},null,1)+'\n');
  const signature=crypto.sign(null,manifest,crypto.createPrivateKey(key)).toString('base64');
  updater.verifyManifest(manifest,signature,{tag:version,keys});
  return{manifest,signature};
}
function main(argv=process.argv.slice(2)){
  let keyFile=null,version=null;const files=[];
  for(let i=0;i<argv.length;i++){if(argv[i]==='--key')keyFile=argv[++i];else if(argv[i]==='--version')version=argv[++i];else files.push(argv[i]);}
  if(!keyFile)throw Error('Pass --key with the release signing key (PEM).');
  const {manifest,signature}=build({version,files,key:fs.readFileSync(keyFile,'utf8')});
  const out=path.dirname(path.resolve(files[0]));
  fs.writeFileSync(path.join(out,updater.MANIFEST),manifest);fs.writeFileSync(path.join(out,updater.SIGNATURE),signature+'\n');
  console.log('Wrote '+updater.MANIFEST+' and '+updater.SIGNATURE+' in '+out+'. Upload both with the packages.');
}
if(require.main===module){try{main();}catch(error){console.error(error.message);process.exit(1);}}
module.exports={describe,build,main};
