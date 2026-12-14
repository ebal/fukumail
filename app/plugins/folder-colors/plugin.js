// Folder colours: each person picks a colour for their folders from the theme's palette,
// from a folder's right-click menu or in Settings → Folder colours. The icon and the name
// take the colour (the name can be left plain); tags keep their coloured dots. Choices are
// saved in plugin_prefs['folder-colors'] as {show, names, colors: {"<account>:<folder path>": 0-7}}.
FukuMail.plugin('folder-colors', (app, settings) => {
  const ID = 'folder-colors';
  const NAMES = ['Lavender', 'Mint', 'Peach', 'Sky', 'Butter', 'Rose', 'Sage', 'Lilac'];
  const esc = app.esc;

  const mine = () => app.prefs.plugin_prefs?.[ID] || {};
  const colors = () => mine().colors || {};
  const shown = () => mine().show !== false;
  const names = () => mine().names !== false;         // colour the name too (on unless turned off)
  const allowed = (f) => !f.role || settings.special_folders === true;
  const valid = (c) => Number.isInteger(c) && c >= 0 && c < NAMES.length;

  function save(patch) {
    app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), [ID]: { ...mine(), ...patch } });
  }

  function setColor(key, c) {
    const next = { ...colors() };
    if (valid(c)) next[key] = c; else delete next[key];
    save({ colors: next });
    app.renderSidebar();
  }

  // Forget folders that were deleted or renamed, and accounts that were removed. Only an
  // account whose folder list loaded counts, so a server that's down doesn't wipe colours.
  function prune() {
    const accounts = app.state.accounts || [];
    if (!accounts.length) return;
    const known = new Set(accounts.map((a) => String(a.id)));
    const loaded = new Set(accounts.filter((a) => !a.error && a.folders?.length).map((a) => String(a.id)));
    const live = new Set(app.allFolders().map((f) => app.folderKey(f.account, f.id)));
    const cur = colors();
    const keep = Object.fromEntries(Object.entries(cur).filter(([k]) => {
      const acc = k.slice(0, k.indexOf(':'));
      return known.has(acc) && (!loaded.has(acc) || live.has(k));
    }));
    if (Object.keys(keep).length !== Object.keys(cur).length) save({ colors: keep });
  }

  // Colour the icons of sidebar folders (the sidebar is redrawn from scratch each time).
  function paint(root) {
    if (!shown()) return;
    const cs = colors();
    const byKey = new Map(app.allFolders().map((f) => [app.folderKey(f.account, f.id), f]));
    for (const b of root.querySelectorAll('.nav-item[data-fkey]')) {
      const c = cs[b.dataset.fkey];
      const f = byKey.get(b.dataset.fkey);
      if (valid(c) && f && allowed(f)) b.classList.add('fc', `fc-${c}`, ...(names() ? ['fc-names'] : []));
    }
  }

  app.on('sidebar', ({ el }) => {
    prune();
    paint(el);
  });

  // ---- a folder's right-click menu: Colour… opens the palette
  function colorMenu(anchor, key) {
    const cur = colors()[key];
    app.menu(anchor, [
      { title: 'Folder colour' },
      ...NAMES.map((name, c) => ({
        label: name, html: `<span class="dot fc-dot fc-${c}"></span>`, active: cur === c, onClick: () => setColor(key, c),
      })),
      '-',
      { label: 'No colour', icon: 'x', active: !valid(cur), onClick: () => setColor(key, null) },
    ]);
  }

  app.addFolderMenuItems((f, anchor) => {
    if (!allowed(f)) return [];
    const cur = colors()[f.key];
    return [valid(cur)
      ? { label: 'Colour…', html: `<span class="dot fc-dot fc-${cur}"></span>`, onClick: () => colorMenu(anchor, f.key) }
      : { label: 'Colour…', icon: 'drop', onClick: () => colorMenu(anchor, f.key) }];
  });

  // ---- Settings → Folder colours: pick from the palette for every folder
  function folderRows(acc) {
    const { roots, kids } = app.folderTree(acc);
    const rows = [];
    const walk = (f, depth) => {
      rows.push({ f, depth });
      for (const c of kids.get(f) || []) walk(c, depth + 1);
    };
    for (const f of roots) walk(f, 0);
    return rows.filter(({ f }) => allowed(f));
  }

  function swatches(key, cur) {
    const none = `<button type="button" class="fc-swatch" data-fc-key="${esc(key)}" data-fc="" aria-pressed="${!valid(cur)}" aria-label="No colour" data-tip="No colour">${app.icon('x')}</button>`;
    return `<div class="fc-swatches" role="group" aria-label="Colour">${none}${NAMES.map((name, c) =>
      `<button type="button" class="fc-swatch fc-${c}" data-fc-key="${esc(key)}" data-fc="${c}" aria-pressed="${cur === c}" aria-label="${name}" data-tip="${name}"></button>`).join('')}</div>`;
  }

  function drawList(box) {
    const cs = colors();
    const multi = (app.state.accounts || []).length > 1;
    let html = '';
    for (const acc of app.state.accounts || []) {
      const rows = folderRows(acc);
      if (multi) html += `<div class="fc-account">${esc(acc.email)}</div>`;
      if (!rows.length) {
        html += `<p class="fc-empty">${acc.error ? 'Folders can’t be loaded right now.' : 'No folders to colour yet. Make one with + next to Folders.'}</p>`;
        continue;
      }
      for (const { f, depth } of rows) {
        const key = app.folderKey(acc.id, f.id);
        const cur = cs[key];
        const label = f.role === 'inbox' ? 'Inbox' : f.name;
        html += `<div class="fc-row${valid(cur) ? ` fc-${cur}` : ''}">
          <div class="fc-name" style="padding-left:${depth * 1.1}rem" title="${esc(f.path || f.id)}">${app.icon('folder')}<span>${esc(label)}</span></div>
          ${swatches(key, cur)}</div>`;
      }
    }
    box.innerHTML = html;
  }

  app.addSettingsTab({
    id: ID, label: 'Folder colours', icon: 'drop',
    render(el) {
      el.insertAdjacentHTML('beforeend', `<h3>Folder colours</h3>
        <p class="muted">Give your folders a colour from your theme’s palette. You can also right-click a folder in the sidebar.</p>
        <div class="setting"><div class="text"><div>Show folder colours</div><div class="hint">Turn off to hide them without losing your choices</div></div>
        <label class="switch"><input type="checkbox" id="fc-show" ${shown() ? 'checked' : ''}><span class="track"></span></label></div>
        <div class="setting"><div class="text"><div>Colour the name too</div><div class="hint">Off: only the folder’s icon is coloured</div></div>
        <label class="switch"><input type="checkbox" id="fc-names" ${names() ? 'checked' : ''}><span class="track"></span></label></div>
        <div class="fc-list${names() ? ' fc-names' : ''}"></div>`);
      const box = el.querySelector('.fc-list');
      el.querySelector('#fc-names').onchange = (e) => {
        save({ names: e.target.checked });
        box.classList.toggle('fc-names', e.target.checked);
        app.renderSidebar();
      };
      drawList(box);
      el.querySelector('#fc-show').onchange = (e) => {
        save({ show: e.target.checked });
        app.renderSidebar();
      };
      box.addEventListener('click', (e) => {
        const b = e.target.closest('[data-fc-key]');
        if (!b) return;
        setColor(b.dataset.fcKey, b.dataset.fc === '' ? null : Number(b.dataset.fc));
        drawList(box);
        box.querySelector(`[data-fc-key="${CSS.escape(b.dataset.fcKey)}"][data-fc="${b.dataset.fc}"]`)?.focus();
      });
    },
  });

  // The sidebar may already be drawn when this plugin starts.
  const nav = document.getElementById('nav');
  if (nav) paint(nav);
});
