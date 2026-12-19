'use strict';
// desktop/electron/runtime_manifest.cjs
// Checks the Mac app's or the Windows installer's bundled Python runtime against the
// RUNTIME-MANIFEST.json that stage_runtime.py wrote when it staged the pinned interpreter and
// locked packages. Used after packaging (after_pack.cjs, before any signing or inventory) and,
// for the interpreter files only, before the app starts its local API (local_backend.cjs).
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const MANIFEST='RUNTIME-MANIFEST.json';
// Files the interpreter loads before any package, per platform (the manifest's platform tag
// before its dash): checked on every start. The first is the program to run.
const INTERPRETERS={darwin:['python/bin/python3.12','python/lib/libpython3.12.dylib'],win32:['python/python.exe','python/python312.dll']};
// Returns: The interpreter files of a manifest's platform. Errors: a platform with none.
function interpreterFiles(manifest){const files=INTERPRETERS[String(manifest.platform||'').split('-')[0]];if(!files)throw Error('The bundled runtime is for another platform ('+manifest.platform+').');return files;}

function sha256(file){const hash=crypto.createHash('sha256');const fd=fs.openSync(file,'r');try{const buffer=Buffer.allocUnsafe(1<<20);let n;while((n=fs.readSync(fd,buffer,0,buffer.length,null))>0)hash.update(buffer.subarray(0,n));}finally{fs.closeSync(fd);}return hash.digest('hex');}
function readManifest(runtime){const manifest=JSON.parse(fs.readFileSync(path.join(runtime,MANIFEST),'utf8'));if(manifest.format!==1||!manifest.files||typeof manifest.digest!=='string')throw Error('The bundled runtime manifest is not readable.');return manifest;}
function walk(runtime){const files={},symlinks={};const visit=relative=>{for(const name of fs.readdirSync(path.join(runtime,relative)).sort()){const rel=relative?relative+'/'+name:name;if(rel===MANIFEST)continue;const full=path.join(runtime,rel),stat=fs.lstatSync(full);if(stat.isSymbolicLink())symlinks[rel]=fs.readlinkSync(full);else if(stat.isDirectory())visit(rel);else if(stat.isFile())files[rel]=sha256(full);}};visit('');return{files,symlinks};}
function treeDigest(files,symlinks){const hash=crypto.createHash('sha256');const order=keys=>Object.keys(keys).sort((a,b)=>Buffer.compare(Buffer.from(a),Buffer.from(b)));for(const rel of order(files))hash.update('F\0'+rel+'\0'+files[rel]+'\n');for(const rel of order(symlinks))hash.update('L\0'+rel+'\0'+symlinks[rel]+'\n');return hash.digest('hex');}
// Every file and link, byte for byte. Throws naming the first difference.
function verifyRuntime(runtime){const manifest=readManifest(runtime);const {files,symlinks}=walk(runtime);for(const rel of new Set([...Object.keys(manifest.files),...Object.keys(files)]))if(manifest.files[rel]!==files[rel])throw Error('Bundled runtime file differs from its manifest: '+rel);const expected=manifest.symlinks||{};for(const rel of new Set([...Object.keys(expected),...Object.keys(symlinks)]))if(expected[rel]!==symlinks[rel])throw Error('Bundled runtime link differs from its manifest: '+rel);if(treeDigest(files,symlinks)!==manifest.digest)throw Error('Bundled runtime digest differs from its manifest.');return{platform:manifest.platform,files:Object.keys(files).length,symlinks:Object.keys(symlinks).length,digest:manifest.digest,python:manifest.python&&manifest.python.version};}
// The interpreter files only (quick enough for every start).
function verifyInterpreter(runtime){const manifest=readManifest(runtime);const files=interpreterFiles(manifest);for(const rel of files){const full=path.join(runtime,rel);if(!manifest.files[rel]||fs.lstatSync(full).isSymbolicLink()||sha256(full)!==manifest.files[rel])throw Error('The bundled Python differs from its manifest ('+rel+'). Reinstall Haskap.');}return path.join(runtime,files[0]);}
module.exports={MANIFEST,INTERPRETERS,interpreterFiles,sha256,readManifest,walk,treeDigest,verifyRuntime,verifyInterpreter};
