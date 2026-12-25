// harness/ui/page/agent_marks.js
// Purpose: An agent's mark as the chat, the In this chat button and its View agent draw it: its color (a palette
//   name or "#rrggbb", harness.haskap_agents.colors) as CSS that reads in light and dark themes,
//   and its picture (harness.haskap_agents.avatars), fetched once per version with the owner's
//   session and kept as a blob URL (the page's policy allows blob: images).
// Used by: page/new_planner.js (npTint), page/myagents.js (awColor, awAvatar).

// Returns: CSS for agent color ``key``: a palette name's own variable (--ac-<name>), a "#rrggbb"
//   mixed with the theme's ink as the palette's are; "" for none.
function agentColorCss(key){
  const k = String(key || '');
  if (/^#[0-9a-fA-F]{6}$/.test(k)) return 'color-mix(in oklab,' + k + ' 72%,var(--ink))';
  return /^[a-z]+$/.test(k) ? 'var(--ac-' + k + ')' : '';
}

const agentAvatarUrls = new Map();
// Returns: a blob URL of agent ``id``'s picture at version ``ver`` (one fetch per version), or ''.
function agentAvatarUrl(id, ver){
  if (!ver) return Promise.resolve('');
  const key = id + ':' + ver;
  if (!agentAvatarUrls.has(key)) agentAvatarUrls.set(key, fetch('/api/agents/' + encodeURIComponent(id) + '/avatar?v=' + encodeURIComponent(ver),
    {headers: {'X-Haskap-Session': typeof SESSION === 'string' ? SESSION : ''}})
    .then(r => r.ok ? r.blob() : null).then(b => b ? URL.createObjectURL(b) : '').catch(() => ''));
  return agentAvatarUrls.get(key);
}

// Shows agent ``id``'s picture (version ``ver``) in mark element ``node`` (its data-avatar and
// --agent-avatar, which the CSS draws in place of its letter); none: its letter stays.
function agentAvatarOn(node, id, ver){
  node.dataset.avatarVer = ver || '';
  if (!ver) { delete node.dataset.avatar; node.style.removeProperty('--agent-avatar'); return; }
  agentAvatarUrl(id, ver).then(url => {
    // A newer picture (or none) was asked for while this one loaded: that one shows.
    if (!url || node.dataset.avatarVer !== ver) return;
    node.style.setProperty('--agent-avatar', 'url("' + url + '")'); node.dataset.avatar = '1';
  });
}

// Redraws every mark of agent ``id`` the page shows outside the chat (its cards': data-agent-mark)
// in color ``color`` and picture version ``ver``, at once when either is changed.
function agentMarksRedraw(id, color, ver){
  for (const m of document.querySelectorAll('[data-agent-mark="' + CSS.escape(id) + '"]')) {
    if (color) m.style.setProperty('--agent-color', agentColorCss(color));
    agentAvatarOn(m, id, ver || '');
  }
}
