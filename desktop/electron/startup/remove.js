'use strict';
const phrase='REMOVE HASKAP DATA';
const status=document.getElementById('status');
const buttons={app:document.getElementById('remove-app'),all:document.getElementById('remove-all')};
const cancel=document.getElementById('cancel');
let pending=false;
window.haskapDesktop.onRemoveRequest(value=>{const mode=value&&typeof value==='object'?value.mode:value;if(buttons[mode])buttons[mode].focus();});
for(const[mode,button]of Object.entries(buttons)){
  button.onclick=async()=>{
    if(pending)return;
    if(mode==='all'&&document.getElementById('phrase').value.trim()!==phrase){
      status.textContent='Type REMOVE HASKAP DATA exactly to confirm erasing your local data.';return;
    }
    for(const other of Object.values(buttons))other.disabled=true;
    pending=true;cancel.disabled=true;
    status.textContent='Checking your installation before stopping Haskap…';
    try{await window.haskapDesktop.remove(mode,document.getElementById('phrase').value.trim());}
    catch(error){status.textContent=String(error.message||error);pending=false;cancel.disabled=false;for(const other of Object.values(buttons))other.disabled=false;}
  };
}
document.getElementById('cancel').onclick=()=>window.haskapDesktop.cancelRemove();
