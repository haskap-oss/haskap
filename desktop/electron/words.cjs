'use strict';
// desktop/electron/words.cjs
// Purpose: The desktop app's own words in the person's language: its menus, dialogs, tray,
//   notifications and the startup and removal pages. Its catalogues are bundled with the app
//   (words/<code>.json, {English: translation}, the format of harness/ui/words: a key's closing
//   "{#hint}" is for translators only, "{placeholders}" are filled), so they work before Haskap's
//   server is up. English is the text as written.
// Used by: main.cjs (the menus, dialogs, tray, notifications and statuses), legacy.cjs (its
//   dialogs, through main), startup/preload.cjs (the pages' words, sent by main on haskap:words).
//
// Which language: the one Haskap's server last named as in force (X-Haskap-Language-In-Force on
// its JSON answers; main.cjs hands it to use()), remembered in the app's profile
// (desktop-language.json) so the next start shows it before the server answers; before the server
// ever answered, the system's first preferred language, as the server's "Automatic" reads the
// browser's. A language without a catalogue here is English.
const fs=require('node:fs'),path=require('node:path');

// The languages translated, as harness/ui/words (English is the text as written).
const LANGUAGES=Object.freeze(['zh','es','hi','pt','fr','ja','ko','de']);
const FOLDER=path.join(__dirname,'words');
const REMEMBERED='desktop-language.json';
const cache=new Map();

// Returns: the primary subtag of a language tag, lower case ("de-DE" -> "de", "zh_Hans" -> "zh";
//   "" for anything that is not a tag).
function primary(tag){const text=String(tag||'').trim();if(!/^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*$/.test(text))return '';return text.split(/[-_]/)[0].toLowerCase();}
// Returns: the catalogue's code for a language tag: one of LANGUAGES, or "en" for English and any
//   language without a catalogue.
function pick(tag){const code=primary(tag);return LANGUAGES.includes(code)?code:'en';}
// Returns: the bundled catalogue of code ({} for English, a missing or unreadable file), its
//   values only where they are non-empty text. Read once.
function catalogue(code,folder=FOLDER){
  if(code==='en'||!LANGUAGES.includes(code))return {};
  const key=folder+'\0'+code;if(cache.has(key))return cache.get(key);
  let raw={};try{raw=JSON.parse(fs.readFileSync(path.join(folder,code+'.json'),'utf8'));}catch{raw={};}
  const out={};if(raw&&typeof raw==='object')for(const[k,v]of Object.entries(raw))if(typeof v==='string'&&v)out[k]=v;
  cache.set(key,out);return out;
}
// Returns: the English a key shows: itself without its closing hint ("Close{#window}" -> "Close").
function shown(key){return String(key).replace(/\{#[^}]*\}$/,'');}
// Returns: text with each {name} that values has replaced by its value (others left as they are).
function fill(text,values){return values?String(text).replace(/\{(\w+)\}/g,(m,k)=>Object.hasOwn(values,k)?String(values[k]):m):String(text);}
// Returns: key in the catalogue words (its translation, or its English), with values filled.
function lookup(words,key,values){return fill(Object.hasOwn(words,key)?words[key]:shown(key),values);}
// Returns: the remembered code in profile's desktop-language.json, or null.
function remembered(profile){try{const raw=JSON.parse(fs.readFileSync(path.join(profile,REMEMBERED),'utf8'));return raw&&typeof raw.language==='string'&&(raw.language==='en'||LANGUAGES.includes(raw.language))?raw.language:null;}catch{return null;}}
// Writes code to profile's desktop-language.json (private to the person). Returns whether it was written.
function remember(profile,code){try{fs.mkdirSync(profile,{recursive:true});const file=path.join(profile,REMEMBERED),temporary=file+'.'+process.pid;fs.writeFileSync(temporary,JSON.stringify({version:1,language:code})+'\n',{mode:0o600});fs.renameSync(temporary,file);return true;}catch{return false;}}
// Returns: the app's words for one run: {code() (the language shown), t(key, values) (key in it),
//   use(tag) (the server's language in force: switches and remembers it; returns whether it changed),
//   bundle() ({code, words}: what the startup pages are given)}. profile is the app's profile folder;
//   system() the system's preferred languages (Electron's app.getPreferredSystemLanguages).
function create({profile,system=()=>[],folder=FOLDER}={}){
  let code=profile?remembered(profile):null;
  if(!code){let first='';try{first=[].concat(system()||[])[0]||'';}catch{first='';}code=pick(first);}
  let words=catalogue(code,folder);
  return{
    code:()=>code,
    t:(key,values)=>lookup(words,key,values),
    use(tag){const next=pick(tag);if(!primary(tag))return false;if(profile&&remembered(profile)!==next)remember(profile,next);if(next===code)return false;code=next;words=catalogue(code,folder);return true;},
    bundle:()=>({code,words:{...words}})
  };
}
module.exports={LANGUAGES,REMEMBERED,primary,pick,catalogue,shown,fill,lookup,remembered,remember,create};
