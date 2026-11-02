'use strict';
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('haskapDesktop',Object.freeze({start:()=>ipcRenderer.invoke('haskap:start'),documentation:name=>ipcRenderer.invoke('haskap:documentation',name),onStatus:callback=>{if(typeof callback!=='function')return()=>{};const listener=(_event,value)=>callback(value);ipcRenderer.on('haskap:status',listener);return()=>ipcRenderer.removeListener('haskap:status',listener);}}));
