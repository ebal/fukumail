// Templates: a button in the composer inserts a saved reply at the cursor (with its
// formatting, and {first_name}, {name}, {my_name} and {date} filled in), or saves what you
// wrote as a template. Settings → Templates lists, edits and deletes them.
FukuMail.plugin('templates', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/templates';
  let list = null;

  async function load(force = false) {
    if (list && !force) return list;
    try { list = (await api(`${P}/list`)).templates; } catch (e) { toast(e.message, { error: true }); list = list || []; }
    return list;
  }

  // --- placeholders --------------------------------------------------------------------
  function values(c) {
    const r = c?.to?.values?.[0];
    const name = r ? (r.name || r.email.split('@')[0]).replace(/^["']|["']$/g, '') : '';
    const ident = app.identities().find((i) => String(i.id) === String(c?.identity)) || app.identities()[0];
    return {
      first_name: name.split(/[\s,]+/)[0] || '',
      name,
      my_name: ident?.name || app.prefs.display_name || '',
      date: new Date().toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' }),
    };
  }
  // A placeholder with nothing to put in it stays, so it's easy to spot and fill in.
  const fill = (s, v, escape) => s.replace(/\{(first_name|name|my_name|date)\}/g, (m, k) => (v[k] ? (escape ? esc(v[k]) : v[k]) : m));

  function insert(c, t) {
    const v = values(c);
    c.editor.insert({ text: fill(t.text || '', v, false), html: t.html ? fill(t.html, v, true) : '' });
    if (t.subject && !c.subject.value.trim()) {
      c.subject.value = fill(t.subject, v, false);
      c.subject.dispatchEvent(new Event('input'));
    }
    const left = (t.html || t.text).match(/\{(first_name|name|my_name|date)\}/g)?.filter((m) => !v[m.slice(1, -1)]);
    if (left?.length) toast(`Fill in ${[...new Set(left)].join(', ')}: there was nothing to put there`);
  }

  // --- in the composer -------------------------------------------------------------------
  app.on('compose', (c) => {
    const attach = c.el?.querySelector('[data-c="attach"]');
    if (!attach || c.el.querySelector('[data-templates]')) return;
    attach.insertAdjacentHTML('afterend', `<button class="icon-btn" type="button" data-templates aria-label="Templates" data-tip="Templates">${icon('bookmark')}</button>`);
    const btn = c.el.querySelector('[data-templates]');
    // The button doesn't take the focus, so the template goes where the cursor was.
    btn.addEventListener('mousedown', (e) => e.preventDefault());
    btn.onclick = async () => {
      const items = await load();
      const own = c.editor.ownPart();
      app.menu(btn, [
        { title: items.length ? 'Insert a template' : 'No templates yet' },
        ...items.map((t) => ({ label: t.name, hint: t.subject || '', icon: 'bookmark', onClick: () => insert(c, t) })),
        '-',
        { label: 'Save this as a template…', icon: 'plus', onClick: () => (own.text.trim() ? saveDialog(btn, c, own) : toast('Write something first, then save it as a template')) },
        { label: 'Manage templates', icon: 'settings', onClick: () => app.openSettings('templates') },
      ], { width: '18rem' });
    };
  });

  function saveDialog(anchor, c, own) {
    const form = document.createElement('form');
    form.className = 'tpl-save';
    form.innerHTML = `<label class="faint" for="tpl-name">Template name</label>
      <div><input class="input" id="tpl-name" maxlength="80" required placeholder="e.g. Thanks, I'll get back to you">
      <button class="btn btn-primary">Save</button></div>
      <label class="tpl-subj"><input type="checkbox"${c.subject.value.trim() ? '' : ' disabled'}> Also keep the subject</label>`;
    form.addEventListener('pointerdown', (e) => e.stopPropagation());
    form.onsubmit = async (e) => {
      e.preventDefault();
      const subject = form.querySelector('.tpl-subj input').checked ? c.subject.value.replace(/^(re|fwd?):\s*/i, '') : '';
      try {
        list = (await api(`${P}/save`, { method: 'POST', body: { name: form.querySelector('input').value, subject, ...own } })).templates;
        document.querySelector('.menu')?.remove();
        toast('Saved as a template');
      } catch (err) { toast(err.message, { error: true }); }
    };
    app.menu(anchor, [{ title: 'Save as a template' }, { element: form }], { width: '19rem', focus: true });
    setTimeout(() => form.querySelector('input').focus(), 30);
  }

  // --- Settings → Templates ------------------------------------------------------------------
  const HELP = 'Insert one with the Templates button next to Attach. {first_name}, {name}, {my_name} and {date} are filled in.';

  async function renderTab(el) {
    el.insertAdjacentHTML('beforeend', `<h3>Templates</h3>
      <p class="muted">Replies and snippets you write often. ${esc(HELP)}</p>
      <div class="tpl-box"><div class="faint">Loading…</div></div>`);
    const box = el.querySelector('.tpl-box');
    const items = await load(true);
    const rows = items.map((t) => `<div><span class="grow"><strong>${esc(t.name)}</strong>
        <span class="faint tpl-preview">${esc(t.subject ? `${t.subject} · ` : '')}${esc(t.text.replace(/\*\*/g, '').replace(/\s+/g, ' ').slice(0, 120))}</span></span>
        <button class="btn btn-sm" data-tpl-edit="${esc(t.id)}">${icon('pen')}Edit</button>
        <button class="icon-btn btn-danger" data-tpl-del="${esc(t.id)}" aria-label="Delete ${esc(t.name)}" data-tip="Delete">${icon('trash')}</button></div>`).join('');
    box.innerHTML = `${items.length ? `<div class="list-rows tpl-list">${rows}</div>` : '<p class="faint">No templates yet. Make one here, or write a message and choose “Save this as a template” under the Templates button.</p>'}
      <div class="row" style="margin-top:.8rem"><button class="btn btn-sm" data-tpl-new>${icon('plus')}New template</button></div>`;
    box.onclick = async (e) => {
      const ed = e.target.closest('[data-tpl-edit]');
      const del = e.target.closest('[data-tpl-del]');
      if (e.target.closest('[data-tpl-new]')) edit(el, null);
      else if (ed) edit(el, items.find((t) => t.id === ed.dataset.tplEdit));
      else if (del) {
        const t = items.find((x) => x.id === del.dataset.tplDel);
        if (!t || !confirm(`Delete the template “${t.name}”?`)) return;
        try {
          list = (await api(`${P}/delete`, { method: 'POST', body: { id: t.id } })).templates;
          toast('Template deleted');
          redraw(el);
        } catch (err) { toast(err.message, { error: true }); }
      }
    };
  }

  const redraw = (el) => { el.innerHTML = ''; renderTab(el); };

  function edit(el, t) {
    el.innerHTML = `<h3>${t ? 'Edit template' : 'New template'}</h3>
      <form class="tpl-form">
        <div class="field"><label for="tpl-n">Name</label><input id="tpl-n" class="input" maxlength="80" required value="${esc(t?.name || '')}" placeholder="Only you see it"></div>
        <div class="field"><label for="tpl-s">Subject <span class="faint">(optional: used when the message has none)</span></label><input id="tpl-s" class="input" maxlength="200" value="${esc(t?.subject || '')}"></div>
        <div class="field"><label>Text</label><div class="tpl-editor"></div><p class="hint">${esc(HELP)}</p></div>
        <div class="row"><button class="btn btn-primary">Save</button><button type="button" class="btn" data-tpl-cancel>Cancel</button></div>
      </form>`;
    const editor = app.editor({ format: 'html', html: t?.html || '', text: t?.html ? '' : (t?.text || ''), placeholder: 'Hi {first_name},' });
    const host = el.querySelector('.tpl-editor');
    host.append(editor.toolbar, editor.el);
    const form = el.querySelector('form');
    el.querySelector('[data-tpl-cancel]').onclick = () => redraw(el);
    form.onsubmit = async (e) => {
      e.preventDefault();
      const { text, html } = editor.value();
      try {
        list = (await api(`${P}/save`, { method: 'POST', body: { id: t?.id, name: form.querySelector('#tpl-n').value, subject: form.querySelector('#tpl-s').value, text, html: html || '' } })).templates;
        toast('Template saved');
        redraw(el);
      } catch (err) { toast(err.message, { error: true }); }
    };
    if (!t) form.querySelector('#tpl-n').focus();
  }

  app.addSettingsTab({ id: 'templates', label: 'Templates', icon: 'bookmark', render: (el) => renderTab(el) });
});
