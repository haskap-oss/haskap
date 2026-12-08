'use strict';
// desktop/electron/startup/remove.js
// Purpose: The removal page (remove.html): removing the app, or the app and its local data, after
//   the person types the confirmation phrase. Its words are in the person's language (the app's
//   catalogue, from the preload); the phrase to type stays REMOVE HASKAP DATA in every language,
//   in Latin capitals that every keyboard types without an input method, and the label beside it
//   says what it means. Only the exact phrase sends a request, and main.cjs checks it again.
// Used by: remove.html (served by main.cjs as haskap://startup/remove.html).
const phrase='REMOVE HASKAP DATA';
const status=document.getElementById('status');
const buttons={app:document.getElementById('remove-app'),all:document.getElementById('remove-all')};
const cancel=document.getElementById('cancel');
let pending=false;
// The page's words in the person's language ({code, words} from the preload; haskap:words when it
// changes). T(key, values) is key's translation, or its English as written, {placeholders} filled.
let words={code:'en',words:{}};
function T(key,values){const s=Object.hasOwn(words.words,key)?words.words[key]:String(key).replace(/\{#[^}]*\}$/,'');return values?s.replace(/\{(\w+)\}/g,(m,k)=>Object.hasOwn(values,k)?String(values[k]):m):s;}
// Puts the page's fixed words (elements marked data-t, from the English each was written in), the
// phrase's label, the title and lang in the language, and the page's direction (right to left
// for Arabic, Hebrew, Persian and Urdu, as harness.ui.words.RTL).
const RTL=new Set(['ar','he','fa','ur']);
function useWords(value){
  if(value&&typeof value==='object'&&value.words&&typeof value.words==='object')words={code:String(value.code||'en'),words:value.words};
  if(document.documentElement){document.documentElement.lang=words.code||'en';document.documentElement.dir=RTL.has(words.code.split('-')[0])?'rtl':'ltr';}
  if(typeof document.querySelectorAll==='function')for(const node of document.querySelectorAll('[data-t]')){if(node.dataset.en==null)node.dataset.en=node.textContent;node.textContent=T(node.dataset.en);}
  const label=document.getElementById('phrase-label');if(label)label.textContent=T('Type {phrase} to confirm',{phrase});
  if('title' in document)document.title=T('Remove Haskap');
}
useWords(typeof window.haskapDesktop.words==='function'?window.haskapDesktop.words():null);
if(typeof window.haskapDesktop.onWords==='function')window.haskapDesktop.onWords(useWords);
window.haskapDesktop.onRemoveRequest(value=>{const mode=value&&typeof value==='object'?value.mode:value;if(buttons[mode])buttons[mode].focus();});
for(const[mode,button]of Object.entries(buttons)){
  button.onclick=async()=>{
    if(pending)return;
    if(mode==='all'&&document.getElementById('phrase').value.trim()!==phrase){
      status.textContent=T('Type {phrase} exactly to confirm erasing your local data.',{phrase});return;
    }
    for(const other of Object.values(buttons))other.disabled=true;
    pending=true;cancel.disabled=true;
    status.textContent=T('Checking your installation before stopping Haskap…');
    // The host's refusal, in the person's language, without Electron's English prefix.
    try{await window.haskapDesktop.remove(mode,document.getElementById('phrase').value.trim());}
    catch(error){status.textContent=String(error.message||error).replace(/^Error invoking remote method '[^']*': (?:Error: )?/,'');pending=false;cancel.disabled=false;for(const other of Object.values(buttons))other.disabled=false;}
  };
}
document.getElementById('cancel').onclick=()=>window.haskapDesktop.cancelRemove();
