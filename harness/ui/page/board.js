// harness/ui/page/board.js
// Purpose: The run's shared Board: recorded typed posts and a person-note form delivered as steering.
// Used by: index.html runTabs.

const BOARD_CSS = `
.board-shell{display:flex;flex-direction:column;gap:14px;min-width:0}.board-visibility{margin:0;padding:10px 12px;border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel);font-size:13px;color:var(--dim)}.board-posts{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:10px}
.board-post{border:1px solid var(--line);border-radius:var(--r-box);background:var(--raised);padding:12px;min-width:0;display:grid;grid-template-columns:34px minmax(0,1fr);gap:10px}.board-avatar{width:32px;height:32px;border-radius:50%;display:grid;place-items:center;background:var(--panel);color:var(--dim);font-weight:650}.board-post .meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.board-post .who{font-weight:600}.board-kind{font-size:11px}.board-post time{color:var(--dim);font-size:12px}.board-post pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto}.board-attachments{display:flex;gap:8px;flex-wrap:wrap;margin:6px 0}.board-text{overflow-wrap:anywhere}
.board-form{display:flex;gap:8px;align-items:center}.board-form input{flex:1;min-width:0}.board-ended{margin:0;color:var(--dim)}
@media(max-width:700px){.board-form{align-items:stretch;flex-direction:column}.board-form button{align-self:flex-end}}
`;
(() => { const style = document.createElement('style'); style.id = 'board-css'; style.textContent = BOARD_CSS; document.head.append(style); })();

function boardPostCard(post){
  const card = el('li', 'board-post'); card.dataset.post = post.id;
  const author = post.author === 'person' ? 'You' : post.author;
  const avatar = el('span', 'board-avatar', author.slice(0, 1).toUpperCase()); avatar.setAttribute('aria-hidden', 'true');
  const body = el('div'), meta = el('div', 'meta');
  meta.append(el('span', 'who', author), el('span', 'chip board-kind', post.kind), timeEl(post.at));
  body.append(meta);
  if (post.artifact) {
    const files = el('div', 'board-attachments'), link = el('a', null, post.artifact);
    link.href = `#run/${encodeURIComponent(post.run_id)}/files/${encodeURIComponent(post.artifact)}`;
    files.append(link); body.append(files);
  }
  body.append(el('div', 'board-text', post.text || '(structured post)'));
  if (post.data !== null && post.data !== undefined) {
    const data = el('pre', null, JSON.stringify(post.data, null, 2)); data.setAttribute('aria-label', 'Post data'); body.append(data);
  }
  card.append(avatar, body); return card;
}

async function boardRefresh(lv, root){
  const data = await api(`/api/run/${lv.run_id}/board`);
  root.textContent = '';
  root.append(el('p', 'board-visibility', data.visibility));
  const list = el('ol', 'board-posts'); list.setAttribute('aria-label', 'Board posts');
  const posts = [...(data.posts || [])].sort((a, b) => String(a.at).localeCompare(String(b.at)));
  for (const post of posts) list.append(boardPostCard(post));
  if (!posts.length) list.append(el('li', 'dim', 'No board posts yet.'));
  root.append(list);
  if (!data.has_board) {
    root.append(el('p', 'dim', 'No agent in this run uses the board. Agents whose Communication is Shared board post here, for example Build · As a team.')); return;
  }
  const ended = lv.running === false || !!lv.ended;
  if (ended) {
    const note = el('p', 'board-ended', 'This run has ended. Posts on the board carry into the next run of this conversation.');
    root.append(note);
    if (lv.session_id || lv.objective || lv.label) {
      const again = el('a', 'small', 'Start a new conversation from this task'); again.href = '#';
      again.onclick = e => {
        e.preventDefault();
        if (lv.session_id) { open('session', lv.session_id); return; }
        const text = lv.objective || lv.label || ''; open('none');
        const input = $('#input'); input.value = text; drafts.set('new', {text}); input.focus();
      };
      root.append(again);
    }
    return;
  }
  const form = el('form', 'board-form'); form.setAttribute('aria-label', 'Post a note to the shared board');
  const textLabel = el('label', 'sr-only', 'Board note'); textLabel.htmlFor = 'board-note';
  const text = el('input'); text.type = 'text'; text.id = 'board-note'; text.name = 'text'; text.required = true;
  text.placeholder = 'Post a note to the agents on this board (goes in as steering)';
  const send = el('button', 'primary', 'Post'); send.type = 'submit';
  form.append(textLabel, text, send);
  form.onsubmit = async e => {
    e.preventDefault(); send.disabled = true;
    try {
      await post(`/api/run/${lv.run_id}/board`, {kind: 'note', text: text.value,
        request_id: `board-${lv.run_id}-${Date.now()}`});
      text.value = ''; await boardRefresh(lv, root);
    } finally { send.disabled = false; }
  };
  root.append(form);
}
function boardPanel(lv, panel){
  const root = el('section', 'board-shell'); root.setAttribute('aria-label', 'Shared board'); panel.append(root);
  boardRefresh(lv, root).catch(e => { root.textContent = String(e); });
}
