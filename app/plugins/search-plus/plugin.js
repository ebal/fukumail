// Expression search: builder, suggestions, saved searches, "more like this".
FukuMail.plugin('search-plus', (app) => {
  const { esc, icon, toast } = app;
  const form = document.getElementById('search-form');
  const input = document.getElementById('search');
  if (!form || !input) return;
  input.placeholder = 'Search  ·  try from:ada OR tag:work';

  // ---------- saved searches (per person, in prefs)
  const saved = () => app.prefs.plugin_prefs?.['search-plus']?.saved || [];
  const setSaved = (list) => {
    const pp = { ...(app.prefs.plugin_prefs || {}) };
    pp['search-plus'] = { ...(pp['search-plus'] || {}), saved: list };
    app.setPref('plugin_prefs', pp);
    app.renderSidebar();
  };
  app.addNavSection({
    id: 'saved-searches',
    title: 'Saved searches',
    items: () => saved().map((s, i) => ({ folder: '__all__', label: s.name, icon: 'bookmark', query: s.query, key: String(i) })),
    contextMenu: (anchor, key) => {
      const i = Number(key);
      const s = saved()[i];
      app.menu(anchor, [
        { title: s.name },
        { label: 'Rename…', icon: 'pen', onClick: () => { const n = prompt('Name', s.name); if (n) setSaved(saved().map((x, j) => (j === i ? { ...x, name: n } : x))); } },
        { label: 'Edit query…', icon: 'search', onClick: () => { const q = prompt('Search', s.query); if (q) setSaved(saved().map((x, j) => (j === i ? { ...x, query: q } : x))); } },
        { label: 'Remove', icon: 'trash', danger: true, onClick: () => setSaved(saved().filter((_, j) => j !== i)) },
      ]);
    },
  });

  function saveCurrent() {
    const q = [app.state.cur.query, input.value.trim()].filter(Boolean).join(' ');
    if (!q) return toast('Type a search first');
    const name = prompt('Name this search', q.length > 28 ? q.slice(0, 28) + '…' : q);
    if (!name) return;
    setSaved([...saved(), { name, query: q }]);
    toast(`Saved “${name}” in the sidebar`);
  }

  // ---------- builder
  const tools = document.createElement('span');
  tools.className = 'sp-tools';
  tools.innerHTML = `<button type="button" class="icon-btn" data-sp="build" aria-label="Search options" data-tip="Search options">${icon('filter')}</button>`;
  form.append(tools);
  let panel = null;
  const closePanel = () => { panel?.remove(); panel = null; };
  document.addEventListener('pointerdown', (e) => { if (panel && !panel.contains(e.target) && !e.target.closest('.sp-tools')) closePanel(); });

  const quote = (v) => (/[\s()"]/.test(v) ? `"${v.replace(/"/g, '')}"` : v);

  function build(f) {
    const parts = [];
    const add = (key, v) => v && v.trim() && parts.push(`${key}:${quote(v.trim())}`);
    add('from', f.from); add('to', f.to); add('subject', f.subject);
    if (f.words?.trim()) parts.push(f.words.trim());
    for (const w of (f.without || '').split(/\s+/).filter(Boolean)) parts.push(`-${quote(w)}`);
    if (f.within) parts.push(`newer_than:${f.within}`);
    if (f.after) parts.push(`after:${f.after}`);
    if (f.before) parts.push(`before:${f.before}`);
    if (f.size) parts.push(`${f.size_op || 'larger'}:${f.size}${f.size_unit || 'M'}`);
    if (f.attach) parts.push('has:attachment');
    if (f.unread) parts.push('is:unread');
    if (f.flagged) parts.push('is:flagged');
    if (f.tag) parts.push(`tag:${quote(f.tag)}`);
    return parts.join(' ');
  }

  function openPanel() {
    if (panel) return closePanel();
    panel = document.createElement('div');
    panel.className = 'popover sp-panel';
    const tags = app.state.tags || [];
    const everywhere = app.state.filters.has('everywhere');
    panel.innerHTML = `<form class="sp-form">
      <div class="sp-grid">
        <label>From</label><input class="input" name="from" placeholder="name or address">
        <label>To</label><input class="input" name="to" placeholder="name or address">
        <label>Subject</label><input class="input" name="subject">
        <label>Has the words</label><input class="input" name="words" placeholder='words or "an exact phrase"'>
        <label>Doesn't have</label><input class="input" name="without">
        <label>Date</label><div class="sp-row">
          <select class="input" name="within"><option value="">Any time</option><option value="1d">Last day</option><option value="7d">Last week</option><option value="30d">Last month</option><option value="6m">Last 6 months</option><option value="1y">Last year</option></select>
          <input class="input" type="date" name="after" aria-label="After"><span class="faint">to</span><input class="input" type="date" name="before" aria-label="Before"></div>
        <label>Size</label><div class="sp-row">
          <select class="input" name="size_op"><option value="larger">larger than</option><option value="smaller">smaller than</option></select>
          <input class="input" type="number" min="0" name="size" style="width:5rem"><select class="input" name="size_unit"><option>M</option><option>K</option></select></div>
        ${tags.length ? `<label>Tag</label><select class="input" name="tag"><option value="">Any</option>${tags.map((t) => `<option>${esc(t.name)}</option>`).join('')}</select>` : ''}
        <label></label><div class="sp-row sp-checks">
          <label><input type="checkbox" name="attach"> Has attachment</label>
          <label><input type="checkbox" name="unread"> Unread</label>
          <label><input type="checkbox" name="flagged"> Flagged</label>
          <label><input type="checkbox" name="everywhere" ${everywhere ? 'checked' : ''}> All folders</label></div>
      </div>
      <div class="sp-preview code" aria-live="polite"></div>
      <div class="sp-foot">
        <button type="button" class="btn btn-sm" data-sp="help">${icon('info')}Syntax</button>
        <button type="button" class="btn btn-sm" data-sp="save">${icon('bookmark')}Save search</button>
        <span class="grow"></span>
        <button type="reset" class="btn btn-sm">Clear</button>
        <button type="submit" class="btn btn-sm btn-primary">${icon('search')}Search</button></div>
      <div class="sp-help" hidden>
        <p><code>from:ada</code> <code>to:</code> <code>cc:</code> <code>subject:</code> <code>body:</code> <code>"exact words"</code></p>
        <p><code>is:unread</code> <code>is:flagged</code> <code>is:unflagged</code> <code>is:answered</code> <code>has:attachment</code> <code>tag:work</code> <code>in:archive</code></p>
        <p><code>after:2026-01-01</code> <code>before:</code> <code>on:</code> <code>newer_than:7d</code> <code>older_than:1y</code> <code>larger:2M</code> <code>smaller:100K</code></p>
        <p>Combine: <code>a b</code> both · <code>a OR b</code> either · <code>-a</code> not · <code>( … )</code> group<br>e.g. <code>(from:ada OR from:grace) -is:read newer_than:30d</code></p></div>
    </form>`;
    document.body.append(panel);
    const r = form.getBoundingClientRect();
    panel.style.top = `${r.bottom + 6}px`;
    panel.style.left = `${Math.max(8, Math.min(r.left, innerWidth - panel.offsetWidth - 8))}px`;
    const f = panel.querySelector('form');
    const values = () => Object.fromEntries([...new FormData(f).entries()].map(([k, v]) => [k, v === 'on' ? true : v]));
    const preview = () => { panel.querySelector('.sp-preview').textContent = build(values()) || 'Your search appears here'; };
    f.addEventListener('input', preview);
    f.addEventListener('reset', () => setTimeout(preview));
    preview();
    f.querySelector('input').focus();
    f.onsubmit = (e) => {
      e.preventDefault();
      const v = values();
      app.setSearch(build(v), { everywhere: !!v.everywhere });
      closePanel();
    };
    f.addEventListener('click', (e) => {
      const b = e.target.closest('[data-sp]');
      if (!b) return;
      if (b.dataset.sp === 'help') panel.querySelector('.sp-help').hidden = !panel.querySelector('.sp-help').hidden;
      if (b.dataset.sp === 'save') {
        const q = build(values());
        if (q) { input.value = q; }
        closePanel();
        saveCurrent();
      }
    });
  }

  tools.addEventListener('click', (e) => {
    const b = e.target.closest('[data-sp]');
    if (b?.dataset.sp === 'build') openPanel();
  });

  // ---------- suggestions while typing an operator
  const OPS = ['from:', 'to:', 'cc:', 'subject:', 'body:', 'is:unread', 'is:read', 'is:flagged', 'is:unflagged', 'is:answered',
    'has:attachment', 'tag:', 'in:', 'after:', 'before:', 'on:', 'newer_than:', 'older_than:', 'larger:', 'smaller:', 'OR'];
  input.addEventListener('input', () => {
    const word = input.value.slice(0, input.selectionStart).split(/[\s()]/).pop();
    if (!word || word.length < 2 || word.includes(':')) {
      if (word?.toLowerCase().startsWith('tag:') && app.state.tags.length) {
        const pre = word.slice(4).toLowerCase();
        const opts = app.state.tags.filter((t) => t.name.toLowerCase().startsWith(pre)).slice(0, 8);
        if (opts.length) return suggest(opts.map((t) => `tag:${quote(t.name)}`), word);
      }
      return;
    }
    const opts = OPS.filter((o) => o.toLowerCase().startsWith(word.toLowerCase().replace(/^-/, '')) && o.toLowerCase() !== word.toLowerCase());
    if (opts.length) suggest(opts.slice(0, 8), word.replace(/^-/, ''));
  });
  function suggest(opts, word) {
    app.menu(input, opts.map((o) => ({
      label: o, icon: 'search',
      onClick: () => {
        const pos = input.selectionStart;
        const before = input.value.slice(0, pos - word.length);
        input.value = before + o + (o.endsWith(':') ? '' : ' ') + input.value.slice(pos);
        input.focus();
        input.dispatchEvent(new Event('input'));
      },
    })), { focus: false, width: '12rem' });
  }

  // ---------- one-click searches from a message
  app.addReaderAction({
    id: 'sp-sender', label: 'More from this sender', icon: 'search',
    onClick: (msg) => msg && app.setSearch(`from:${msg.from?.email}`, { everywhere: true }),
  });
  app.addReaderAction({
    id: 'sp-subject', label: 'Everything about this subject', icon: 'messages',
    onClick: (msg) => {
      const s = (msg?.subject || '').replace(/^\s*((re|fwd?|aw|wg)\s*:\s*)+/i, '').trim();
      if (s) app.setSearch(`subject:"${s.replace(/"/g, '')}"`, { everywhere: true });
    },
  });

  // ---------- save the current search from the keyboard: Ctrl/Cmd + S in the search box
  input.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); saveCurrent(); }
  });
});
