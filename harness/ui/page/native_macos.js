// harness/ui/page/native_macos.js
// Purpose: Connect real Mac subscription accounts and provide an explicit no-tools conversation.
// Used by: Native Mac runtime metadata; canonical provider settings and welcome page.
// Linux/Windows do not advertise this capability and keep their existing provider UI.
(() => {
  'use strict';
  const state = {route:'claude-code', accounts:[], messages:[], draft:'', pending:null, working:false, error:'', polling:false, repaint:null, accountsLoaded:false, accountLoading:null, accountsError:'', mainImported:false};
  const name = route => state.accounts.find(x => x.id === route)?.name || (route === 'claude-code' ? 'Claude' : 'ChatGPT');
  const short = route => route === 'chatgpt' ? 'ChatGPT' : 'Claude';
  const available = () => state.accounts.find(x => x.id === state.route)?.chatAvailable === true;
  const current = (page, mine) => page.isConnected && renderSeq === mine;
  const openChat = () => {open('none'); const input = typeof $ === 'function' && $('#input'); if (input) input.focus({preventScroll:true});};
  const repaint = () => { if (isMain()) {drawMain($('#thread')); mainComposer();} else if (state.repaint) state.repaint(); };
  function finish(result, pending){
    if (state.pending !== pending || !state.working) return;
    if (result.request_id && result.request_id !== pending.request_id) return;
    if (result.status === 'done') {
      state.messages.push({role:'user',text:pending.text,route:pending.route},
        {role:'assistant',text:result.text || '',route:pending.route});
      state.pending = null; state.working = false; state.error = '';
      if (state.draft === pending.text) state.draft = '';
      if (pending.main) clearMainDraft(pending.text);
    } else if (result.error || result.status === 'error') {
      pending.failed = true; state.working = false;
      state.error = result.error || T('The provider could not answer. Your draft is kept.');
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
      if (state.pending === pending) {state.error = T('Connection lost. Checking the existing request again; it will not be sent twice.'); repaint();}
    } finally {
      state.polling = false;
      if (state.pending === pending && state.working) setTimeout(readJob, 800);
    }
  }

  function isMain(){
    return typeof meta !== 'undefined' && meta.native_macos?.conversation_only === true && typeof view !== 'undefined' && view.kind === 'none';
  }
  function mainFiles(){
    return typeof draftFiles === 'function' ? draftFiles('new').files || [] : [];
  }
  function clearMainDraft(sentText){
    if (typeof drafts === 'undefined') return;
    const draft = drafts.get('new');
    if (draft && draft.text === sentText) drafts.set('new', {...draft,text:''});
  }
  function ensureAccounts(){
    if (state.accountsLoaded || state.accountLoading) return;
    state.accountLoading = (async () => {
      try {
        const result = await api('/api/native-macos/accounts');
        if (result.error) {state.accountsError = result.error; state.accounts = [];}
        else {state.accounts = result.accounts || []; state.accountsError = '';}
      } catch (_) {state.accountsError = T('Could not check your Mac accounts. Open Model providers to check again.');}
      state.accountsLoaded = true; state.accountLoading = null;
      if (!available()) state.route = state.accounts.find(account => account.chatAvailable)?.id || 'claude-code';
      repaint();
    })();
  }
  function mainComposer(){
    if (!isMain()) return false;
    const input = $('#input'), send = $('#send');
    if (!input || !send) return false;
    if (!state.mainImported || composerFor !== 'new') {
      if (!state.working) {
        const draft = drafts.get('new');
        if (draft && typeof draft.text === 'string') state.draft = draft.text;
        else if (input.value) state.draft = input.value;
      }
      state.mainImported = true; composerFor = 'new';
    }
    ensureAccounts();
    $('#composer').hidden = false; $('#box').hidden = false; $('#done').hidden = true;
    $('#modeopts').hidden = false; $('#planner-change').hidden = true;
    $('#planner-line').textContent = T('{name} conversation', {name: short(state.route)}) + ' · ' + T('no repository tools');
    sendMode('send');
    if (input.value !== state.draft) input.value = state.draft;
    input.readOnly = state.working;
    input.placeholder = T('A new idea, a small fix, a big what if…');
    const files = mainFiles();
    const attach = $('#attach'); if (attach) {attach.disabled = true; attach.title = T('Attachments are not supported in this native conversation yet.');}
    const file = $('#file'); if (file) file.disabled = true;
    if (typeof drawFiles === 'function') drawFiles();
    const why = files.length ? T('Remove the attached files before sending. Native conversation sends text only; your files are kept.')
      : state.accountsError || (!state.accountsLoaded ? T('Checking your connected accounts…')
      : !available() ? T('No native conversation account is connected. Check Model providers.') : '');
    send.disabled = state.working || !!why || !state.draft.trim();
    send.setAttribute('aria-busy', String(state.working));
    send.title = state.working ? T('Waiting for {name}…', {name: short(state.route)}) : T('Send (Enter). Shift+Enter for a new line');
    $('#hint').textContent = state.error || why || (state.working ? T('Waiting for {name}…', {name: short(state.route)}) : T('Only your conversation text is sent. No files or Git operations can run.'));
    return true;
  }
  function mainInput(value){
    if (!isMain()) return;
    state.draft = String(value); mainComposer();
  }
  function drawMain(thread){
    if (!isMain() || !thread || (!state.messages.length && !state.pending)) return false;
    const rows = state.messages.map(message => bubble({who:message.role === 'user' ? 'human' : name(message.route),text:message.text}));
    if (state.pending) rows.push(bubble({who:'human',text:state.pending.text}));
    thread.replaceChildren(...rows); return true;
  }
  async function sendMain(){
    if (!isMain()) return false;
    state.draft = $('#input').value;
    if (mainFiles().length) {state.error = T('Remove the attached files before sending. Native conversation sends text only; your files are kept.');mainComposer();return false;}
    await submit(true); return true;
  }
  function newConversation(){
    if (state.working) return false;
    state.messages = []; state.pending = null; state.error = '';
    const draft = typeof drafts !== 'undefined' && drafts.get('new');
    state.draft = draft && typeof draft.text === 'string' ? draft.text : state.draft;
    state.mainImported = false; return true;
  }
  async function submit(main=false){
    if (state.working || !available() || !state.draft.trim()) return;
    const body = {route:state.route,text:state.draft,history:state.messages.slice(-12).map(message=>({role:message.role,text:message.text}))};
    const key = JSON.stringify(body);
    if (!state.pending || state.pending.failed || state.pending.key !== key) state.pending = {...body,key,request_id:requestId()};
    const pending = state.pending; pending.main = pending.main || main;
    state.working = true; state.error = ''; repaint();
    let result;
    try {const {key:_,shown:__,failed:___,accepted:____,main:_____,...request} = pending;result = await post('/api/native-macos/chat',request);}
    catch (_) {if (state.pending === pending) {state.working = false;state.error = T('Could not send. Your draft is kept; retry uses the same request.');repaint();}return;}
    if (state.pending !== pending) return;
    if (!result.error) {pending.shown = true;pending.accepted = true;}
    finish(result,pending); repaint();
    if (state.working) setTimeout(readJob,800);
  }
  // Native conversation now uses the original main composer, not a second welcome button.
  function welcome(){}

  async function providers(page, mine, tab){
    const note = el('p', 'dim', T('Use the subscription accounts already signed in on this Mac. Conversations have no repository, file or command tools; code-changing workflows are still being ported.'));
    page.append(note);
    const waiting = el('p', 'dim', T('Checking your accounts…')); waiting.setAttribute('role', 'status'); page.append(waiting);
    let data;
    try { data = await api('/api/native-macos/accounts'); }
    catch (_) { data = {error:T('Could not check your Mac accounts. Try again.')}; }
    if (!current(page, mine)) return;
    waiting.remove();
    if (data.error) { page.append(el('p', 'problem', data.error)); return; }
    state.accounts = data.accounts || []; state.accountsLoaded = true; state.accountsError = '';
    if (tab === 'native-chat') { chat(page, mine); return; }
    const list = el('div', 'pcards');
    for (const account of state.accounts) {
      const card = el('section', 'pcard'); card.dataset.part = 'provider-card';
      card.append(el('h3', null, account.name), el('p', null, account.connected ? T('Connected on this Mac') : T('Not connected')));
      card.append(el('p', 'dim', account.reason));
      const actions = el('div', 'row');
      const check = el('button', 'ghost', T('Check connection')); check.type = 'button';
      const status = el('p', 'dim'); status.setAttribute('role', 'status');
      check.onclick = async () => {
        check.disabled = true; status.textContent = T('Checking your account…');
        try {
          const result = await post('/api/native-macos/connect/' + encodeURIComponent(account.id), {});
          status.textContent = result.error || (result.account?.connected ? T('Account connected. Credentials stay in the provider’s secure store.') : T('Finish signing in to connect this account.'));
        } catch (_) { status.textContent = T('Could not check the connection. Try again.'); }
        check.disabled = false;
      };
      actions.append(check);
      if (account.chatAvailable) {
        const start = el('button', 'primary', T('Start conversation')); start.type = 'button';
        start.onclick = () => { state.route = account.id; openChat(); }; actions.append(start);
      }
      card.append(actions, status); list.append(card);
    }
    page.append(list);
  }

  function chat(page, mine){
    const bar = el('div', 'row');
    const back = el('button', 'ghost', T('Back to connections')); back.type = 'button'; back.onclick = () => open('settings', 'models');
    const label = el('label', null, T('Account')); const select = el('select'); select.setAttribute('aria-label', T('Conversation account'));
    for (const account of state.accounts) {
      const option = el('option', null, account.name + (account.chatAvailable ? '' : ' · ' + T('unavailable for chat')));
      option.value = account.id; option.disabled = !account.chatAvailable; select.append(option);
    }
    if (!available()) state.route = state.accounts.find(x => x.chatAvailable)?.id || 'claude-code';
    select.value = state.route; select.disabled = state.working;
    select.onchange = () => { state.route = select.value; paint(); };
    label.append(select); bar.append(back, label); page.append(bar);
    page.append(el('h3', null, T('Conversation')));
    const transcript = el('div'); transcript.setAttribute('aria-label', T('Conversation messages')); page.append(transcript);
    const form = el('form', 'composer'); form.setAttribute('aria-label', T('Native conversation'));
    const box = el('div', 'box'), input = el('textarea'); input.id = 'native-chat-input'; input.rows = 3;
    input.setAttribute('aria-label', T('Message to your connected account')); input.placeholder = T('Write a message…'); input.value = state.draft;
    const actions = el('div', 'row'), send = el('button', 'primary', T('Send message')); send.type = 'submit'; send.id = 'native-chat-send';
    const status = el('p', 'dim'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    input.oninput = () => { state.draft = input.value; paintControls(); };
    input.onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); form.requestSubmit();} };
    actions.append(send); box.append(input, actions); form.append(box, status); page.append(form);
    page.append(el('p', 'dim small', T('Only the messages in this conversation are sent. Your repository and files are not shared. Messages stay in this window until it is reloaded.')));

    function paintControls(){
      send.disabled = state.working || !available() || !state.draft.trim(); select.disabled = state.working;
      input.readOnly = state.working;
      if (input.value !== state.draft) input.value = state.draft;
      status.textContent = state.error || (state.working ? T('Waiting for {name}…', {name: name(state.route)}) : T('Tools are disabled. No files or Git operations can run.'));
    }
    function paint(){
      transcript.replaceChildren();
      for (const message of state.messages) transcript.append(bubble({who:message.role === 'user' ? 'human' : name(message.route), text:message.text}));
      if (state.pending?.shown) transcript.append(bubble({who:'human',text:state.pending.text}));
      paintControls();
    }
    form.onsubmit = async event => {event.preventDefault();await submit();};
    state.repaint = () => { if (current(page, mine)) paint(); };
    paint();
    if (state.working && state.pending?.accepted) void readJob(); else input.focus({preventScroll:true});
  }
  window.HaskapNativeMac = {providers,welcome,isMain,mainComposer,mainInput,sendMain,drawMain,newConversation};
})();
