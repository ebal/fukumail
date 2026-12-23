// Feeds (RSS / Atom): a Feeds page under Apps with an unread count, and a Settings tab to
// manage subscriptions and OPML. Item bodies are shown in the same sandboxed frame as mail.
FukuMail.plugin('feeds', (app) => {
  const { esc, icon, api, qs, toast } = app;
  const { shortDate, longDate, hashIndex } = app.util;
  const P = '/api/plugins/feeds';

  let data = null;                 // GET /feeds
  const myPrefs = () => app.prefs.plugin_prefs?.feeds || {};
  const setMyPref = (k, v) => app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), feeds: { ...myPrefs(), [k]: v } });
  const st = { scope: { kind: 'all' }, view: myPrefs().view || 'unread', q: '', items: [], total: 0, more: false, open: null, pane: 'list' };
  let root = null;

  async function loadFeeds() {
    try { data = await api(`${P}/feeds`); } catch { /* keep the last copy */ }
    app.renderSidebar();
    return data;
  }
  const feedById = (id) => data?.feeds.find((f) => f.id === id);
  const dotClass = (f) => `c${hashIndex(f.url || f.title || '')}`;

  /* ------------------------------------------------------------------ the page */
  function scopeLabel() {
    const s = st.scope;
    if (s.kind === 'feed') return feedById(s.feed)?.title || 'Feed';
    if (s.kind === 'folder') return s.folder;
    if (s.kind === 'starred') return 'Starred';
    return 'All feeds';
  }
  const scopeParams = () => {
    const s = st.scope;
    return { feed: s.kind === 'feed' ? s.feed : undefined, folder: s.kind === 'folder' ? s.folder : undefined };
  };
  const viewFor = () => (st.scope.kind === 'starred' ? 'starred' : st.view);

  function sideHtml() {
    if (!data) return '';
    const active = (kind, key) => (st.scope.kind === kind && (key === undefined || st.scope.feed === key || st.scope.folder === key) ? ' active' : '');
    const count = (n) => (n ? `<span class="count">${n > 999 ? '999+' : n}</span>` : '');
    const feedRow = (f) => `<button class="nav-item fd-feed${active('feed', f.id)}" data-fd-feed="${f.id}" title="${esc(f.error ? `Problem: ${f.error}` : f.url)}">
      <span class="dot ${dotClass(f)}"></span><span class="label">${esc(f.title)}</span>${f.error ? `<span class="fd-warn" aria-label="Problem">${icon('alert')}</span>` : ''}${count(f.unread)}</button>`;
    const loose = data.feeds.filter((f) => !f.folder);
    const folded = new Set(myPrefs().folded || []);
    const folders = data.folders.map((name) => {
      const feeds = data.feeds.filter((f) => f.folder === name);
      const unread = feeds.reduce((a, f) => a + f.unread, 0);
      const open = !folded.has(name);
      return `<div class="fd-folder"><button class="nav-item${active('folder', name)}" data-fd-folder="${esc(name)}">
          <span class="nav-caret ${open ? 'open' : 'closed'}" data-fd-fold="${esc(name)}" role="button" aria-label="${open ? 'Collapse' : 'Expand'}">${icon('down')}</span>${icon('folder')}<span class="label">${esc(name)}</span>${count(unread)}</button>
        ${open ? `<div class="fd-folder-feeds">${feeds.map(feedRow).join('')}</div>` : ''}</div>`;
    }).join('');
    return `<div class="fd-side-head"><h2>${icon('rss')}Feeds</h2>
        <button class="icon-btn" data-fd-act="refresh" aria-label="Check all feeds now" data-tip="Check now">${icon('refresh')}</button>
        <button class="icon-btn" data-fd-act="add" aria-label="Follow a feed" data-tip="Follow a feed">${icon('plus')}</button></div>
      <div class="fd-add-slot"></div>
      <nav class="fd-nav">
        <button class="nav-item${active('all')}" data-fd-all>${icon('layers')}<span class="label">All feeds</span>${count(data.unread)}</button>
        <button class="nav-item${active('starred')}" data-fd-starred>${icon('star')}<span class="label">Starred</span>${data.starred ? `<span class="count fd-muted">${data.starred}</span>` : ''}</button>
        <div class="fd-sep"></div>
        ${folders}${loose.map(feedRow).join('')}
        ${data.feeds.length ? '' : '<p class="hint fd-pad">No feeds yet. Press + to follow one.</p>'}
      </nav>`;
  }

  function rowHtml(it) {
    const f = feedById(it.feed_id);
    return `<li class="fd-item${it.read ? '' : ' unread'}${st.open?.id === it.id ? ' active' : ''}" data-fd-item="${it.id}" tabindex="-1">
      <div class="fd-item-top"><span class="dot ${f ? dotClass(f) : ''}"></span><span class="fd-item-feed">${esc(it.feed || f?.title || '')}</span>
        ${it.starred ? `<span class="fd-star-on">${icon('star')}</span>` : ''}<span class="fd-item-date">${esc(shortDate(it.published))}</span></div>
      <div class="fd-item-title">${esc(it.title)}</div>
      ${it.summary ? `<div class="fd-item-sum">${esc(it.summary)}</div>` : ''}</li>`;
  }

  function listHtml() {
    const { more } = st;
    const empty = !data?.feeds.length ? 'No feeds yet.' : st.scope.kind === 'starred' ? 'Nothing starred yet.'
      : st.view === 'unread' ? 'All read. Nice.' : 'No items here yet.';
    return `<div class="fd-list-head">
        <button class="icon-btn fd-back" data-fd-pane="side" aria-label="Feeds">${icon('back')}</button>
        <div class="fd-list-title"><h2>${esc(scopeLabel())}</h2><span class="hint">${st.total.toLocaleString()} ${st.scope.kind === 'starred' ? 'starred' : st.view === 'unread' ? 'unread' : 'items'}</span></div>
        <button class="icon-btn" data-fd-act="read-all" aria-label="Mark all as read" data-tip="Mark all as read (Shift+A)">${icon('checkcircle')}</button></div>
      <div class="fd-tools">
        ${st.scope.kind === 'starred' ? '' : `<div class="segmented" role="group">${[['unread', 'Unread'], ['all', 'All']].map(([v, l]) =>
          `<button type="button" data-fd-view="${v}" aria-pressed="${st.view === v}">${l}</button>`).join('')}</div>`}
        <input class="input fd-search" type="search" placeholder="Search titles" value="${esc(st.q)}" aria-label="Search feed items"></div>
      <ul class="fd-items">${st.items.map(rowHtml).join('') || `<li class="fd-none">${esc(empty)}</li>`}</ul>
      ${more ? '<div class="fd-more"><button class="btn btn-sm" data-fd-act="more">Load more</button></div>' : ''}`;
  }

  function readerHtml(it) {
    if (!it) {
      return `<div class="fd-blank">${icon('rss')}<p class="muted">${data?.feeds.length ? 'Pick an item to read it here.' : 'Follow a website or blog to read it here.'}</p>
        ${data?.feeds.length ? '' : '<button class="btn btn-primary" data-fd-act="add">Follow a feed</button>'}</div>`;
    }
    const media = (it.enclosures || []).filter((e) => /^(audio|video)\//.test(e.type || ''));
    return `<div class="fd-reader-bar">
        <button class="icon-btn fd-back" data-fd-pane="list" aria-label="Back to the list">${icon('back')}</button>
        <span class="grow"></span>
        ${it.link ? `<a class="btn btn-sm" href="${esc(it.link)}" target="_blank" rel="noopener noreferrer">${icon('external')}Open site</a>` : ''}
        <button class="icon-btn${it.starred ? ' on' : ''}" data-fd-act="star" aria-label="${it.starred ? 'Unstar' : 'Star'}" data-tip="${it.starred ? 'Unstar' : 'Star'} (s)">${icon('star')}</button>
        <button class="icon-btn" data-fd-act="unread" aria-label="${it.read ? 'Mark unread' : 'Mark read'}" data-tip="${it.read ? 'Mark unread' : 'Mark read'} (m)">${icon(it.read ? 'mail' : 'mailopen')}</button>
        <button class="icon-btn" data-fd-act="email" aria-label="Send by email" data-tip="Send by email">${icon('send')}</button></div>
      <article class="fd-article">
        <div class="fd-meta"><span class="dot ${feedById(it.feed_id) ? dotClass(feedById(it.feed_id)) : ''}"></span>${esc(it.feed)}${it.author ? ` · ${esc(it.author)}` : ''} · <span title="${esc(longDate(it.published))}">${esc(longDate(it.published))}</span></div>
        <h1 class="fd-title">${it.link ? `<a href="${esc(it.link)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>` : esc(it.title)}</h1>
        ${media.length ? `<p class="hint">${icon('clip')}${media.length > 1 ? `${media.length} media files` : 'Audio or video'} below the text.</p>` : ''}
        <iframe class="body-frame fd-frame" title="${esc(it.title)}" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" src="${P}/item/${it.id}/body"></iframe>
      </article>`;
  }

  function draw() {
    if (!root) return;
    root.dataset.pane = st.pane;
    root.innerHTML = `<aside class="fd-side">${sideHtml()}</aside><section class="fd-list">${listHtml()}</section><section class="fd-reader">${readerHtml(st.open)}</section>`;
    wireFrame();
  }
  const drawSide = () => { const s = root?.querySelector('.fd-side'); if (s) s.innerHTML = sideHtml(); };
  const drawList = () => { const s = root?.querySelector('.fd-list'); if (s) { s.innerHTML = listHtml(); s.querySelector('.fd-item.active')?.scrollIntoView({ block: 'nearest' }); } };
  const drawReader = () => { const s = root?.querySelector('.fd-reader'); if (s) { s.innerHTML = readerHtml(st.open); s.scrollTop = 0; wireFrame(); } };

  function wireFrame() {
    const frame = root?.querySelector('.fd-frame');
    if (!frame) return;
    frame.addEventListener('load', () => {
      const doc = frame.contentDocument;
      if (!doc?.body) return;
      const fit = () => { frame.style.height = `${doc.documentElement.scrollHeight + 4}px`; };
      doc.body.style.zoom = Number(app.prefs.font_scale || 1);
      doc.addEventListener('keydown', (e) => onKey(e));
      fit();
      new ResizeObserver(fit).observe(doc.documentElement);
    });
  }

  // Under Unread, what you read since the list loaded is no longer on the server's list, so
  // the next page starts that much earlier (Starred: the same for what you unstarred).
  const stillListed = () => st.items.filter((x) => (viewFor() === 'unread' ? !x.read : viewFor() === 'starred' ? x.starred : true)).length;

  async function loadItems({ append = false } = {}) {
    const offset = append ? stillListed() : 0;
    const res = await api(`${P}/items?${qs({ ...scopeParams(), view: viewFor(), q: st.q || undefined, offset, limit: 50 })}`);
    const have = new Set(append ? st.items.map((x) => x.id) : []);
    st.items = append ? st.items.concat(res.items.filter((x) => !have.has(x.id))) : res.items;
    st.total = res.total;
    st.more = offset + res.items.length < res.total && res.items.length > 0;
    drawList();
  }

  async function select(scope) {
    st.scope = scope;
    st.pane = 'list';
    drawSide();
    if (root) root.dataset.pane = st.pane;
    await loadItems();
  }

  function adjust(feedId, delta) {
    const f = feedById(feedId);
    if (!f || !data) return;
    f.unread = Math.max(0, f.unread + delta);
    data.unread = Math.max(0, data.unread + delta);
    drawSide();
    app.renderSidebar();
  }

  async function openItem(id) {
    const row = st.items.find((x) => x.id === id);
    try {
      const it = await api(`${P}/item/${id}`);
      st.open = it;
      st.pane = 'reader';
      if (root) root.dataset.pane = st.pane;
      drawReader();
      root?.querySelectorAll('.fd-item.active').forEach((x) => x.classList.remove('active'));
      const li = root?.querySelector(`[data-fd-item="${id}"]`);
      li?.classList.add('active');
      li?.scrollIntoView({ block: 'nearest' });
      if (!it.read) {
        await api(`${P}/items/read`, { method: 'POST', body: { ids: [id], read: true } });
        it.read = true;
        if (row) row.read = true;
        li?.classList.remove('unread');
        adjust(it.feed_id, -1);
        drawReader();
      }
    } catch (e) { toast(e.message, { error: true }); }
  }

  function step(dir) {
    const i = st.items.findIndex((x) => x.id === st.open?.id);
    const next = st.items[i < 0 ? 0 : i + dir];
    if (next) openItem(next.id);
    else if (dir > 0 && st.more) loadItems({ append: true }).then(() => step(dir));
  }

  async function toggleStar() {
    const it = st.open;
    if (!it) return;
    it.starred = !it.starred;
    await api(`${P}/items/star`, { method: 'POST', body: { id: it.id, starred: it.starred } });
    const row = st.items.find((x) => x.id === it.id);
    if (row) row.starred = it.starred;
    if (data) data.starred = Math.max(0, data.starred + (it.starred ? 1 : -1));
    drawReader(); drawSide();
    const li = root?.querySelector(`[data-fd-item="${it.id}"]`);
    if (li && row) li.outerHTML = rowHtml(row);
  }

  async function toggleRead() {
    const it = st.open;
    if (!it) return;
    const read = !it.read;
    await api(`${P}/items/read`, { method: 'POST', body: { ids: [it.id], read } });
    it.read = read;
    const row = st.items.find((x) => x.id === it.id);
    if (row) row.read = read;
    adjust(it.feed_id, read ? -1 : 1);
    drawReader();
    root?.querySelector(`[data-fd-item="${it.id}"]`)?.classList.toggle('unread', !read);
  }

  async function readAll() {
    const label = scopeLabel();
    if (st.scope.kind === 'starred') return;
    if (data && data.unread > 30 && st.scope.kind === 'all' && !confirm(`Mark all ${data.unread.toLocaleString()} unread items as read?`)) return;
    const res = await api(`${P}/items/read-all`, { method: 'POST', body: scopeParams() });
    data = res;
    app.renderSidebar();
    st.items.forEach((x) => { x.read = true; });
    if (st.view === 'unread') { st.items = []; st.total = 0; st.more = false; }
    drawSide(); drawList();
    toast(res.changed ? `${res.changed.toLocaleString()} marked as read in ${label}` : 'Nothing unread there');
  }

  async function refreshAll(feedId) {
    const btn = root?.querySelector('[data-fd-act="refresh"]');
    btn?.classList.add('spin');
    try {
      const res = await api(`${P}/refresh`, { method: 'POST', body: feedId ? { feed: feedId } : {} });
      data = res;
      app.renderSidebar();
      drawSide();
      await loadItems();
      toast(res.added ? `${res.added} new item${res.added === 1 ? '' : 's'}` : 'No new items');
    } catch (e) { toast(e.message, { error: true }); } finally { btn?.classList.remove('spin'); }
  }

  /* ------------------------------------------------------------------ follow / edit */
  function addForm(slot) {
    slot.innerHTML = `<form class="fd-add" data-fd-add>
      <input class="input" name="url" placeholder="Site or feed address" required autocomplete="off" aria-label="Site or feed address">
      <input class="input" name="folder" placeholder="Folder (optional)" list="fd-folders" autocomplete="off" aria-label="Folder">
      <datalist id="fd-folders">${(data?.folders || []).map((f) => `<option value="${esc(f)}">`).join('')}</datalist>
      <div class="row"><button class="btn btn-primary btn-sm">Follow</button><button type="button" class="btn btn-ghost btn-sm" data-fd-act="add-cancel">Cancel</button></div>
      <p class="hint">A blog's address is enough: FukuMail finds its feed.</p></form>`;
    slot.querySelector('input').focus();
  }

  async function follow(form, after) {
    const btn = form.querySelector('.btn-primary');
    const f = Object.fromEntries(new FormData(form));
    btn.disabled = true;
    btn.textContent = 'Looking…';
    try {
      const res = await api(`${P}/feeds`, { method: 'POST', body: { url: f.url, folder: f.folder || '' } });
      data = res;
      app.renderSidebar();
      const feed = feedById(res.id);
      toast(`Following ${feed?.title || 'the feed'}`);
      after?.(res.id);
    } catch (e) {
      btn.disabled = false;
      btn.textContent = 'Follow';
      let note = form.querySelector('.fd-error');
      if (!note) { note = document.createElement('div'); note.className = 'fd-error'; form.prepend(note); }
      note.textContent = e.message;
    }
  }

  async function editFeed(id, changes) {
    data = await api(`${P}/feeds/${id}`, { method: 'PUT', body: changes });
    app.renderSidebar();
  }

  async function unfollow(id) {
    const f = feedById(id);
    if (!confirm(`Stop following ${f?.title || 'this feed'}? Its items go too, starred ones included.`)) return false;
    data = await api(`${P}/feeds/${id}`, { method: 'DELETE' });
    app.renderSidebar();
    toast('Unfollowed');
    return true;
  }

  function feedMenu(anchor, id) {
    const f = feedById(id);
    if (!f) return;
    app.menu(anchor, [
      { label: 'Check now', icon: 'refresh', onClick: () => refreshAll(id) },
      { label: 'Mark all as read', icon: 'checkcircle', onClick: async () => { await select({ kind: 'feed', feed: id }); readAll(); } },
      '-',
      { label: 'Rename…', icon: 'pen', onClick: async () => {
        const name = prompt('Name for this feed (empty: its own title)', f.name || f.own_title);
        if (name === null) return;
        await editFeed(id, { name }); drawSide(); drawList();
      } },
      { label: 'Move to folder…', icon: 'folder', onClick: async () => {
        const folder = prompt(`Folder for ${f.title} (empty: no folder)${data.folders.length ? `\nFolders: ${data.folders.join(', ')}` : ''}`, f.folder);
        if (folder === null) return;
        await editFeed(id, { folder }); drawSide();
      } },
      ...(f.site ? [{ label: 'Open the site', icon: 'external', onClick: () => window.open(f.site, '_blank', 'noopener') }] : []),
      '-',
      { label: 'Unfollow', icon: 'trash', danger: true, onClick: async () => {
        if (await unfollow(id)) { if (st.scope.feed === id) await select({ kind: 'all' }); else drawSide(); }
      } },
    ]);
  }

  /* ------------------------------------------------------------------ events */
  function onClick(e) {
    const t = e.target;
    const fold = t.closest('[data-fd-fold]');
    if (fold) {
      e.stopPropagation();
      const set = new Set(myPrefs().folded || []);
      set.has(fold.dataset.fdFold) ? set.delete(fold.dataset.fdFold) : set.add(fold.dataset.fdFold);
      setMyPref('folded', [...set]);
      return drawSide();
    }
    if (t.closest('[data-fd-all]')) return select({ kind: 'all' });
    if (t.closest('[data-fd-starred]')) return select({ kind: 'starred' });
    const feed = t.closest('[data-fd-feed]');
    if (feed) return select({ kind: 'feed', feed: Number(feed.dataset.fdFeed) });
    const folder = t.closest('[data-fd-folder]');
    if (folder) return select({ kind: 'folder', folder: folder.dataset.fdFolder });
    const item = t.closest('[data-fd-item]');
    if (item) return openItem(Number(item.dataset.fdItem));
    const view = t.closest('[data-fd-view]');
    if (view) { st.view = view.dataset.fdView; setMyPref('view', st.view); return loadItems(); }
    const pane = t.closest('[data-fd-pane]');
    if (pane) { st.pane = pane.dataset.fdPane; root.dataset.pane = st.pane; return; }
    const act = t.closest('[data-fd-act]')?.dataset.fdAct;
    if (act === 'add') return addForm(root.querySelector('.fd-add-slot') || root.querySelector('.fd-reader'));
    if (act === 'add-cancel') { const s = root.querySelector('.fd-add-slot'); if (s) s.innerHTML = ''; if (!st.open) drawReader(); return; }
    if (act === 'refresh') return refreshAll();
    if (act === 'more') return loadItems({ append: true });
    if (act === 'read-all') return readAll();
    if (act === 'star') return toggleStar();
    if (act === 'unread') return toggleRead();
    if (act === 'email' && st.open) return app.compose({ subject: st.open.title, text: `${st.open.title}\n${st.open.link || ''}\n` });
  }

  function onKey(e) {
    if (app.state.cur.view !== 'feeds' || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable]') || document.querySelector('dialog[open]')) return;
    const keys = { j: () => step(1), k: () => step(-1), n: () => step(1), p: () => step(-1), s: toggleStar, m: toggleRead,
      o: () => st.open?.link && window.open(st.open.link, '_blank', 'noopener'), r: () => refreshAll(), A: readAll };
    const fn = keys[e.key];
    if (!fn) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    fn();
  }
  document.addEventListener('keydown', onKey, true);

  app.addView({
    id: 'feeds', label: 'Feeds', icon: 'rss',
    badge: () => data?.unread || 0,
    render: async (el) => {
      el.innerHTML = '<div class="fd-loading"><div class="spinner"></div></div>';
      await loadFeeds();
      el.innerHTML = '<div class="fd"></div>';
      root = el.firstElementChild;
      root.addEventListener('click', onClick);
      root.addEventListener('contextmenu', (e) => {
        const f = e.target.closest('[data-fd-feed]');
        if (f) { e.preventDefault(); feedMenu(f, Number(f.dataset.fdFeed)); }
      });
      root.addEventListener('submit', (e) => {
        if (!e.target.matches('[data-fd-add]')) return;
        e.preventDefault();
        follow(e.target, (id) => select({ kind: 'feed', feed: id }));
      });
      root.addEventListener('input', app.util.debounce((e) => {
        if (!e.target.matches('.fd-search')) return;
        st.q = e.target.value.trim();
        loadItems().then(() => root.querySelector('.fd-search')?.focus());
      }, 300));
      st.open = null;
      draw();
      await loadItems();
    },
  });

  /* ------------------------------------------------------------------ settings */
  function settingsHtml() {
    const rows = (data?.feeds || []).map((f) => `<div class="fd-set-row" data-fd-row="${f.id}">
        <span class="dot ${dotClass(f)}"></span>
        <div class="grow"><input class="input" data-fd-name value="${esc(f.name)}" placeholder="${esc(f.own_title || f.url)}" aria-label="Name">
          <div class="hint fd-url">${esc(f.url)}</div>
          ${f.error ? `<div class="fd-error small">${esc(f.error)}${f.failures > 1 ? ` (${f.failures} times in a row)` : ''}</div>` : `<div class="hint">${f.checked_at ? `Checked ${esc(shortDate(f.checked_at))}` : 'Not checked yet'} · ${f.total} items</div>`}</div>
        <input class="input fd-folder-in" data-fd-folder-in value="${esc(f.folder)}" placeholder="No folder" list="fd-set-folders" aria-label="Folder">
        <button class="icon-btn danger" data-fd-del="${f.id}" aria-label="Unfollow ${esc(f.title)}">${icon('trash')}</button></div>`).join('');
    return `<h3>Feeds</h3>
      <p class="muted">Follow websites and blogs through their RSS or Atom feeds. Read them under <b>Feeds</b> in the sidebar. FukuMail checks them every ${data?.refresh_minutes || 30} minutes.</p>
      <div class="fd-add-slot fd-set-add"></div>
      <div class="row" style="margin:.4rem 0 1rem"><button class="btn btn-sm btn-primary" data-fd-set="add">${icon('plus')}Follow a feed</button>
        <label class="btn btn-sm">${icon('folder')}Import OPML<input type="file" accept=".opml,.xml,text/xml,application/xml" data-fd-opml hidden></label>
        ${data?.feeds.length ? `<a class="btn btn-sm" href="${P}/opml" download>${icon('download')}Export OPML</a>` : ''}</div>
      <datalist id="fd-set-folders">${(data?.folders || []).map((f) => `<option value="${esc(f)}">`).join('')}</datalist>
      <div class="fd-set-list">${rows || '<p class="faint">No feeds yet.</p>'}</div>`;
  }

  app.addSettingsTab({
    id: 'feeds', label: 'Feeds', icon: 'rss',
    render: async (el) => {
      el.insertAdjacentHTML('beforeend', '<div class="fd-settings"><div class="faint">Loading…</div></div>');
      const host = el.querySelector('.fd-settings');
      const redraw = () => { host.innerHTML = settingsHtml(); };
      await loadFeeds();
      redraw();
      host.addEventListener('click', async (e) => {
        if (e.target.closest('[data-fd-set="add"]')) return addForm(host.querySelector('.fd-set-add'));
        if (e.target.closest('[data-fd-act="add-cancel"]')) { host.querySelector('.fd-set-add').innerHTML = ''; return; }
        const del = e.target.closest('[data-fd-del]');
        if (del && await unfollow(Number(del.dataset.fdDel))) redraw();
      });
      host.addEventListener('submit', (e) => {
        if (!e.target.matches('[data-fd-add]')) return;
        e.preventDefault();
        follow(e.target, () => redraw());
      });
      host.addEventListener('change', async (e) => {
        const row = e.target.closest('[data-fd-row]');
        try {
          if (row && e.target.matches('[data-fd-name]')) { await editFeed(Number(row.dataset.fdRow), { name: e.target.value }); toast('Renamed'); }
          if (row && e.target.matches('[data-fd-folder-in]')) { await editFeed(Number(row.dataset.fdRow), { folder: e.target.value }); toast('Moved'); redraw(); }
          if (e.target.matches('[data-fd-opml]') && e.target.files[0]) {
            const file = e.target.files[0];
            if (file.size > 2_000_000) return toast('That file is too large', { error: true });
            const res = await api(`${P}/opml`, { method: 'POST', body: { text: await file.text() } });
            data = res;
            app.renderSidebar();
            redraw();
            toast(`${res.added} feed${res.added === 1 ? '' : 's'} added${res.skipped ? `, ${res.skipped} skipped (already followed or not valid)` : ''}. They fill in within a minute.`);
          }
        } catch (err) { toast(err.message, { error: true }); }
      });
    },
  });

  // Unread count in the sidebar: now, then every few minutes (the server refreshes feeds itself).
  loadFeeds();
  setInterval(() => { if (!document.hidden) loadFeeds().then(() => { if (app.state.cur.view === 'feeds') drawSide(); }); }, 180000);
});
