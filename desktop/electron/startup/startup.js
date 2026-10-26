'use strict';
const status=document.getElementById('status'),log=document.getElementById('log'),start=document.getElementById('start');
window.haskapDesktop.onStatus(value=>{status.textContent=value.message||'';start.disabled=Boolean(value.busy);if(value.log)log.textContent=(log.textContent+value.log).slice(-100000);if(value.requirements){document.getElementById('platform-requirements').textContent=value.requirements;document.getElementById('requirements-panel').hidden=false;}});
start.onclick=async()=>{start.disabled=true;try{await window.haskapDesktop.start();}catch(error){status.textContent=String(error.message||error);start.disabled=false;}};
document.getElementById('requirements').onclick=()=>{document.getElementById('requirements-panel').hidden=!document.getElementById('requirements-panel').hidden;};
for(const button of document.querySelectorAll('[data-doc]'))button.onclick=()=>window.haskapDesktop.documentation(button.dataset.doc);
