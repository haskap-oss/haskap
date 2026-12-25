// harness/ui/page/chat_places.js
// Purpose: Settings, System, Conversations: how many places for agents a new chat starts with, and
//   the most Haskap may give a chat in Full auto (harness.haskap_agents.places), each saved when
//   it changes. A chat's own places are under In this chat (page/new_planner.js npHereJoin); chats
//   already started keep theirs.
// Used by: index.html drawSystemSection; reads GET /api/agents/chat-places and saves with POST
//   /api/agents/chat-places {start? , most?}.

// Returns: the two rows (a field saves at once; a refusal puts the saved number back and says why).
async function chatPlacesRows(){
  const title = T('Places for agents in new chats');
  let s = await api('/api/agents/chat-places').catch(e => ({error: String(e.message || e)}));
  if (s.error) return [setRow(title, null, el('p', 'problem', T('Could not load this setting: {error}', {error: s.error})))];
  // The row of one number: key is "start" or "most".
  const row = (key, name, about) => {
    const status = setStatus('chat-places-' + key + '-status'), input = el('input', 'set-num');
    input.type = 'number'; input.id = 'chat-places-' + key; input.inputMode = 'numeric'; input.min = String(s.fewest); input.max = String(s.ceiling);
    input.step = '1'; input.value = String(s[key]); input.setAttribute('aria-label', name);
    input.onchange = async () => {
      const n = Number(input.value);
      if (!input.value || !Number.isInteger(n) || n < s.fewest || n > s.ceiling) { status.textContent = T('{min} to {max}.', {min: s.fewest, max: s.ceiling}); return; }
      input.disabled = true; status.textContent = T('Saving…');
      const out = await post('/api/agents/chat-places', {[key]: n}).catch(e => ({ok: false, error: String(e.message || e)}));
      input.disabled = false;
      if (out.ok) { s = out; setSaved(status, T('Saved: {name}.', {name})); return; }
      input.value = String(s[key]);
      status.textContent = out.error ? T('Not saved: {error}', {error: out.error}) : T('Not saved: try again.');
    };
    const field = el('label', 'set-field'); field.htmlFor = input.id; field.append(input, el('span', 'set-unit', T('places')));
    const r = setRow(name, about, field, status); r.id = r.dataset.part = 'chat-places-' + key + '-row';
    return r;
  };
  return [
    row('start', title, T('How many agents besides Haskap can join a new chat by themselves. Change it for one chat under In this chat.')),
    row('most', T('Most places in Full auto'), T('How many places Haskap may give a chat in Full auto. Once you set them in a chat, Haskap leaves them.')),
  ];
}
