// Conversations: one row per thread in the list, and the rest of the thread around the
// message you're reading (earlier ones above, later ones below).
FukuMail.plugin('conversations', (app, settings) => {
  const { esc, icon, api, qs } = app;
  const { textToHtml, displayName, shortDate, longDate, avatar } = app.util;
  const mine = () => app.prefs.plugin_prefs?.conversations || {};
  const grouping = () => mine().group ?? settings.group_by_default ?? true;

  // ---- list: collapse each thread to its newest message
  app.addListTransform((items, { folder }) => {
    if (!grouping() || folder.role === 'drafts') return items;
    const byThread = new Map();
    const out = [];
    for (const i of items) {
      const key = i.thread || i.msgid;
      const head = byThread.get(key);
      if (!head) {
        const row = { ...i, members: [i] };
        byThread.set(key, row);
        out.push(row);
      } else {
        head.members.push(i);
        if (!i.seen) head.seen = false;
        if (i.flagged) head.flagged = true;
        if (i.has_attachments) head.has_attachments = true;
        head.tags = [...new Set([...(head.tags || []), ...(i.tags || [])])];
      }
    }
    for (const r of out) if (r.members.length === 1) delete r.members;
    return out;
  });

  // ---- reader: the rest of the conversation
  app.on('message', async ({ msg, el }) => {
    let res;
    try {
      res = await api('/api/plugins/conversations/thread?' + qs({ account: msg.account, folder: msg.folder, uid: msg.uid }));
    } catch { return; }
    if (app.state.open?.msg !== msg) return;
    const all = res.messages || [];
    const idx = all.findIndex((m) => m.msgid === msg.msgid);
    if (all.length < 2 || idx < 0) return;
    const before = all.slice(0, idx);
    const after = all.slice(idx + 1);
    const card = (m) => `<div class="conv-card" data-conv="${esc(app.keyOf(m))}">
        <button class="conv-head" aria-expanded="false">
          ${avatar(m.from)}<span class="conv-from">${esc(displayName(m.from) || m.from?.email || '')}</span>
          <span class="conv-snippet">${esc(m.snippet || m.subject || '')}</span>
          <span class="conv-date" title="${esc(longDate(m.date))}">${esc(shortDate(m.date))}</span>
          ${m.folder !== msg.folder ? `<span class="conv-folder">${esc(m.folder)}</span>` : ''}
        </button>
        <div class="conv-body" hidden></div>
      </div>`;
    const stack = (list, title) => `<section class="conv-stack" aria-label="${esc(title)}">
        <div class="conv-title">${icon('messages')}${esc(title)}</div>${list.map(card).join('')}</section>`;
    const meta = el.querySelector('.msg-meta');
    if (before.length) meta.insertAdjacentHTML('beforebegin', stack(before, `${before.length} earlier ${before.length > 1 ? 'messages' : 'message'} in this conversation`));
    if (after.length) el.insertAdjacentHTML('beforeend', stack(after, `${after.length} later ${after.length > 1 ? 'messages' : 'message'}`));
    const byKey = new Map(all.map((m) => [app.keyOf(m), m]));
    el.querySelectorAll('.conv-card').forEach((c) => {
      const m = byKey.get(c.dataset.conv);
      c.querySelector('.conv-head').onclick = async (e) => {
        const head = e.currentTarget;
        const body = c.querySelector('.conv-body');
        const open = head.getAttribute('aria-expanded') === 'true';
        head.setAttribute('aria-expanded', String(!open));
        body.hidden = open;
        if (open || body.dataset.loaded) return;
        body.innerHTML = '<div class="spinner" style="margin:1rem auto"></div>';
        try {
          const full = await api('/api/message?' + qs({ account: m.account, folder: m.folder, uid: m.uid }));
          body.dataset.loaded = '1';
          body.innerHTML = `<div class="body-text">${textToHtml(full.text) || '<p class="faint">(no text)</p>'}</div>
            <div class="conv-actions"><button class="btn btn-sm" data-conv-open>${icon('external')}Open this message</button></div>`;
          body.querySelector('[data-conv-open]').onclick = () => app.openMessage(m);
          app.emit('body', { msg: full, mode: 'text', doc: document, el: body.querySelector('.body-text') });
        } catch (err) { body.innerHTML = `<p class="faint">${esc(err.message)}</p>`; }
      };
    });
  });

  // ---- person's own choice
  app.addSettingsTab({
    id: 'conversations', label: 'Conversations', icon: 'messages',
    render(el) {
      el.insertAdjacentHTML('beforeend', `<h3>Conversations</h3>
        <p class="muted">Replies are grouped by the conversation they belong to. Earlier and later messages show around the one you open, from every folder (Sent included).</p>
        <div class="setting"><div class="text"><div>Group conversations in the list</div><div class="hint">One row per conversation, with a count</div></div>
        <label class="switch"><input type="checkbox" id="conv-group" ${grouping() ? 'checked' : ''}><span class="track"></span></label></div>`);
      el.querySelector('#conv-group').onchange = (e) => {
        const pp = { ...(app.prefs.plugin_prefs || {}) };
        pp.conversations = { ...(pp.conversations || {}), group: e.target.checked };
        app.setPref('plugin_prefs', pp);
        app.loadList({ silent: true });
      };
    },
  });
});
