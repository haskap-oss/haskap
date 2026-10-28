// Purpose: Connect real Mac subscription accounts and provide an explicit no-tools conversation.
// Used by: Native Mac runtime metadata; canonical provider settings and welcome page.
// Linux/Windows do not advertise this capability and keep their existing provider UI.
(() => {
  'use strict';
  const state = {route:'claude-code', accounts:[], messages:[], draft:'', pending:null, working:false, error:'', polling:false, repaint:null};
  const name = route => state.accounts.find(x => x.id === route)?.name || (route === 'claude-code' ? 'Claude' : 'ChatGPT');
  const available = () => state.accounts.find(x => x.id === state.route)?.chatAvailable === true;
  const current = (page, mine) => page.isConnected && renderSeq === mine;
  const openChat = () => open('settings', 'providers', 'native-chat');
  const repaint = () => { if (state.repaint) state.repaint(); };
  function finish(result, pending){
    if (state.pending !== pending || !state.working) return;
    if (result.request_id && result.request_id !== pending.request_id) return;
    if (result.status === 'done') {
      state.messages.push({role:'user',text:pending.text,route:pending.route},
        {role:'assistant',text:result.text || '',route:pending.route});
      state.pending = null; state.working = false; state.error = ''; state.draft = '';
    } else if (result.error || result.status === 'error') {
      pending.failed = true; state.working = false;
      state.error = result.error || 'The provider could not answer. Your draft is kept.';
    }
    repaint();
  }
  async function readJob(){
    const pending = state.pending;
    if (!pending?.accepted || !state.working || state.polling) return;
    state.polling = true;
    try {
      const result = await api('/api/native-macos/chat/' + encodeURIComponent(pending.request_id));
      finish(result, pending);
    } catch (_) {
      if (state.pending === pending) {state.error = 'Connection lost. Checking the existing request again; it will not be sent twice.'; repaint();}
    } finally {
      state.polling = false;
      if (state.pending === pending && state.working) setTimeout(readJob, 800);
    }
  }

  function welcome(parent){
    const row = el('div', 'row');
    const button = el('button', 'primary', 'Chat with a connected account'); button.type = 'button';
    button.onclick = openChat;
    row.append(button); parent.append(row);
  }

  async function providers(page, mine, tab){
    const note = el('p', 'dim', 'Use the subscription accounts already signed in on this Mac. Conversations have no repository, file or command tools; code-changing workflows are still being ported.');
    page.append(note);
    const waiting = el('p', 'dim', 'Checking your accounts…'); waiting.setAttribute('role', 'status'); page.append(waiting);
    let data;
    try { data = await api('/api/native-macos/accounts'); }
    catch (_) { data = {error:'Could not check your Mac accounts. Try again.'}; }
    if (!current(page, mine)) return;
    waiting.remove();
    if (data.error) { page.append(el('p', 'problem', data.error)); return; }
    state.accounts = data.accounts || [];
    if (tab === 'native-chat') { chat(page, mine); return; }
    const list = el('div', 'pcards');
    for (const account of state.accounts) {
      const card = el('section', 'pcard'); card.dataset.part = 'provider-card';
      card.append(el('h3', null, account.name), el('p', null, account.connected ? 'Connected on this Mac' : 'Not connected'));
      card.append(el('p', 'dim', account.reason));
      const actions = el('div', 'row');
      const check = el('button', 'ghost', 'Check connection'); check.type = 'button';
      const status = el('p', 'dim'); status.setAttribute('role', 'status');
      check.onclick = async () => {
        check.disabled = true; status.textContent = 'Checking your account…';
        try {
          const result = await post('/api/native-macos/connect/' + encodeURIComponent(account.id), {});
          status.textContent = result.error || (result.account?.connected ? 'Account connected. Credentials stay in the provider’s secure store.' : 'Finish signing in to connect this account.');
        } catch (_) { status.textContent = 'Could not check the connection. Try again.'; }
        check.disabled = false;
      };
      actions.append(check);
      if (account.chatAvailable) {
        const start = el('button', 'primary', 'Start conversation'); start.type = 'button';
        start.onclick = () => { state.route = account.id; openChat(); }; actions.append(start);
      }
      card.append(actions, status); list.append(card);
    }
    page.append(list);
  }

  function chat(page, mine){
    const bar = el('div', 'row');
    const back = el('button', 'ghost', 'Back to connections'); back.type = 'button'; back.onclick = () => open('settings', 'providers');
    const label = el('label', null, 'Account'); const select = el('select'); select.setAttribute('aria-label', 'Conversation account');
    for (const account of state.accounts) {
      const option = el('option', null, account.name + (account.chatAvailable ? '' : ' · unavailable for chat'));
      option.value = account.id; option.disabled = !account.chatAvailable; select.append(option);
    }
    if (!available()) state.route = state.accounts.find(x => x.chatAvailable)?.id || 'claude-code';
    select.value = state.route; select.disabled = state.working;
    select.onchange = () => { state.route = select.value; paint(); };
    label.append(select); bar.append(back, label); page.append(bar);
    page.append(el('h3', null, 'Conversation'));
    const transcript = el('div'); transcript.setAttribute('aria-label', 'Conversation messages'); page.append(transcript);
    const form = el('form', 'composer'); form.setAttribute('aria-label', 'Native conversation');
    const box = el('div', 'box'), input = el('textarea'); input.id = 'native-chat-input'; input.rows = 3;
    input.setAttribute('aria-label', 'Message to your connected account'); input.placeholder = 'Write a message…'; input.value = state.draft;
    const actions = el('div', 'row'), send = el('button', 'primary', 'Send message'); send.type = 'submit'; send.id = 'native-chat-send';
    const status = el('p', 'dim'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    input.oninput = () => { state.draft = input.value; paintControls(); };
    input.onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); form.requestSubmit();} };
    actions.append(send); box.append(input, actions); form.append(box, status); page.append(form);
    page.append(el('p', 'dim small', 'Only the messages in this conversation are sent. Your repository and files are not shared. Messages stay in this window until it is reloaded.'));

    function paintControls(){
      send.disabled = state.working || !available() || !state.draft.trim(); select.disabled = state.working;
      input.readOnly = state.working;
      if (input.value !== state.draft) input.value = state.draft;
      status.textContent = state.error || (state.working ? 'Waiting for ' + name(state.route) + '…' : 'Tools are disabled. No files or Git operations can run.');
    }
    function paint(){
      transcript.replaceChildren();
      for (const message of state.messages) transcript.append(bubble({who:message.role === 'user' ? 'human' : name(message.route), text:message.text}));
      if (state.pending?.shown) transcript.append(bubble({who:'human',text:state.pending.text}));
      paintControls();
    }
    form.onsubmit = async event => {
      event.preventDefault(); if (state.working || !available() || !state.draft.trim()) return;
      const body = {route:state.route,text:state.draft,history:state.messages.slice(-12).map(x=>({role:x.role,text:x.text}))};
      const key = JSON.stringify(body);
      if (!state.pending || state.pending.failed || state.pending.key !== key) state.pending = {...body,key,request_id:requestId()};
      const pending = state.pending;
      state.working = true; state.error = ''; paintControls();
      let result;
      try { const {key:_,shown:__,failed:___,accepted:____,...request} = pending; result = await post('/api/native-macos/chat', request); }
      catch (_) { if (state.pending === pending) {state.working = false; state.error = 'Could not send. Your draft is kept; retry uses the same request.'; repaint();} return; }
      if (state.pending !== pending) return;
      if (!result.error) {pending.shown = true; pending.accepted = true;}
      finish(result, pending); repaint();
      if (state.working) setTimeout(readJob, 800);
    };
    state.repaint = () => { if (current(page, mine)) paint(); };
    paint();
    if (state.working && state.pending?.accepted) void readJob(); else input.focus({preventScroll:true});
  }
  window.HaskapNativeMac = {providers,welcome};
})();
