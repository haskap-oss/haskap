'use strict';
const {contextBridge,ipcRenderer}=require('electron');
// The startup views' only bridge: fixed actions, each checked again in the main process
// (the sender frame, and for install one of the three install sizes).
const SIZES=['light','medium','full'];
// The views' words in the language in force ({code, words}: main.cjs, words.cjs), asked once
// here so the page shows them from its first paint, and kept as haskap:words sends them again.
let words={code:'en',words:{}};
try{const got=ipcRenderer.sendSync('haskap:words');if(got&&typeof got==='object')words=got;}catch(_){/* English */}
ipcRenderer.on('haskap:words',(_event,value)=>{if(value&&typeof value==='object')words=value;});
contextBridge.exposeInMainWorld('haskapDesktop',Object.freeze({start:()=>ipcRenderer.invoke('haskap:start'),check:()=>ipcRenderer.invoke('haskap:check'),install:(size,experiments)=>SIZES.includes(size)?ipcRenderer.invoke('haskap:install',size,experiments===true):Promise.reject(Error('Unknown install size.')),closeWindow:()=>ipcRenderer.invoke('haskap:close-window'),documentation:name=>ipcRenderer.invoke('haskap:documentation',name),remove:(mode,phrase)=>ipcRenderer.invoke('haskap:remove',mode,phrase),cancelRemove:()=>ipcRenderer.invoke('haskap:remove-cancel'),words:()=>words,language:value=>typeof value==='string'?ipcRenderer.invoke('haskap:language',value):Promise.reject(Error('Unknown language.')),onWords:callback=>{if(typeof callback!=='function')return()=>{};const listener=(_event,value)=>callback(value);ipcRenderer.on('haskap:words',listener);return()=>ipcRenderer.removeListener('haskap:words',listener);},onStatus:callback=>{if(typeof callback!=='function')return()=>{};const listener=(_event,value)=>callback(value);ipcRenderer.on('haskap:status',listener);return()=>ipcRenderer.removeListener('haskap:status',listener);},onRemoveRequest:callback=>{if(typeof callback!=='function')return()=>{};const listener=(_event,value)=>callback(value);ipcRenderer.on('haskap:remove-request',listener);return()=>ipcRenderer.removeListener('haskap:remove-request',listener);}}));
