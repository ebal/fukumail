// Filters & vacation reply: two Settings tabs that edit one Sieve script on the mail
// server (see plugin.py), plus "Filter messages like this" on a message.
FukuMail.plugin('sieve', (app) => {
  const { esc, icon, api, toast } = app;
  const API = '/api/plugins/sieve';
  let state = null;        // last answer from GET /state
  let draft = null;        // a rule started from "Filter messages like this"
  let editing = null;      // id of the rule open in the editor

  const FIELDS = [
    ['from', 'From'], ['to', 'To'], ['cc', 'Cc'], ['to_or_cc', 'To or Cc'], ['subject', 'Subject'],
    ['list_id', 'Mailing list (List-Id)'], ['header', 'Other header…'], ['size', 'Size'], ['all', 'Every message'],
  ];
  const OPS = [['contains', 'contains'], ['not_contains', 'doesn\'t contain'], ['is', 'is'], ['not_is', 'isn\'t'],
    ['starts', 'starts with'], ['ends', 'ends with'], ['address_is', 'address is'], ['not_address_is', 'address isn\'t'],
    ['domain_is', 'domain is'], ['not_domain_is', 'domain isn\'t']];
  const ACTIONS = [['move', 'Move to folder'], ['copy', 'Copy to folder'], ['mark_read', 'Mark as read'],
    ['flag', 'Star it'], ['forward', 'Forward to'], ['discard', 'Delete it']];
  const uid = () => Math.random().toString(36).slice(2, 9);
  const opts = (list, value) => list.map(([v, l]) => `<option value="${v}"${v === value ? ' selected' : ''}>${esc(l)}</option>`).join('');
  const folders = () => app.allFolders().filter((f) => String(f.account) === String(state?.account));

  async function load() {
    state = await api(`${API}/state`).catch((e) => ({ available: false, error: e.message, model: { rules: [], vacation: {} } }));
    return state;
  }

  async function save(model, el, rerender) {
    const body = { account: state.account, ...model };
    try {
      state = await api(`${API}/state`, { method: 'PUT', body });
    } catch (e) {
      if (e.status !== 409 || !confirm(`${e.message}\n\nReplace them with FukuMail's filters?`)) {
        toast(e.message, { error: true });
        return false;
      }
      state = await api(`${API}/state`, { method: 'PUT', body: { ...body, replace_other: true } });
    }
    toast(state.included ? `Saved. Your filters “${state.included}” still run after these.` : 'Saved to your mail server');
    rerender(el);
    return true;
  }

  function notice() {
    if (!state.available) {
      return `<div class="banner sv-banner">${icon('alert')}<span class="text">Filters aren't available: ${esc(state.error || 'no connection')}.
        Your administrator can set the ManageSieve server in Admin → Plugins → Filters &amp; vacation reply.</span></div>`;
    }
    if (state.foreign_active && !state.active) {
      return `<div class="banner sv-banner">${icon('info')}<span class="text">Your other filters “${esc(state.foreign_active)}” are active.
        ${state.can_include ? 'When you save, they keep running after the ones here.' : 'Saving here will ask before replacing them.'}</span></div>`;
    }
    return '';
  }

  /* ------------------------------------------------------------ filters tab */
  function summary(r) {
    const field = (c) => (c.field === 'header' ? c.header : FIELDS.find(([v]) => v === c.field)?.[1] || c.field);
    const cond = r.conditions.map((c) => (c.field === 'all' ? 'Every message'
      : c.field === 'size' ? `Size ${c.op} ${c.value}` : `${field(c)} ${OPS.find(([v]) => v === c.op)?.[1] || c.op} “${c.value}”`))
      .join(r.match === 'any' ? ' or ' : ' and ') || 'Every message';
    const act = r.actions.map((a) => {
      const label = ACTIONS.find(([v]) => v === a.type)?.[1] || a.type;
      return a.folder ? `${label.replace(' folder', '')} ${a.folder === 'INBOX' ? 'Inbox' : a.folder}` : a.address ? `${label} ${a.address}` : label;
    }).join(', ');
    return `${cond} → ${act}`;
  }

  function condRow(c, i) {
    const size = c.field === 'size';
    const all = c.field === 'all';
    return `<div class="sv-row" data-cond="${i}">
      <select class="input select-sm" data-k="field" aria-label="Field">${opts(FIELDS, c.field)}</select>
      ${c.field === 'header' ? `<input class="input sv-hdr" data-k="header" value="${esc(c.header || '')}" placeholder="X-Header" aria-label="Header name">` : ''}
      ${all ? '' : `<select class="input select-sm" data-k="op" aria-label="Comparison">${size ? opts([['over', 'is over'], ['under', 'is under']], c.op) : opts(['from', 'to', 'cc', 'to_or_cc'].includes(c.field) ? OPS : OPS.filter(([v]) => !/(address|domain)_is$/.test(v)), c.op)}</select>
      <input class="input grow" data-k="value" value="${esc(c.value || '')}" placeholder="${size ? '2M' : 'text'}" aria-label="Value">`}
      <button class="icon-btn" data-sv="del-cond" data-i="${i}" aria-label="Remove condition" data-tip="Remove">${icon('x')}</button></div>`;
  }

  function actRow(a, i) {
    const fol = a.type === 'move' || a.type === 'copy';
    return `<div class="sv-row" data-act-row="${i}">
      <select class="input select-sm" data-k="type" aria-label="Action">${opts(ACTIONS, a.type)}</select>
      ${fol ? `<select class="input grow" data-k="folder" aria-label="Folder"><option value="">Choose a folder…</option>
        ${folders().filter((f) => f.role !== 'drafts').map((f) => `<option value="${esc(f.path)}"${f.path === a.folder ? ' selected' : ''}>${esc(f.role === 'inbox' ? 'Inbox' : f.path)}</option>`).join('')}</select>` : ''}
      ${a.type === 'forward' ? `<input class="input grow" data-k="address" value="${esc(a.address || '')}" placeholder="someone@example.com" aria-label="Forward to">
        <label class="sv-check"><input type="checkbox" data-k="keep" ${a.keep !== false ? 'checked' : ''}> Keep a copy</label>` : ''}
      <button class="icon-btn" data-sv="del-act" data-i="${i}" aria-label="Remove action" data-tip="Remove">${icon('x')}</button></div>`;
  }

  function editor(r) {
    return `<div class="sv-editor" data-rule="${esc(r.id)}">
      <input class="input sv-name" data-k="name" value="${esc(r.name)}" placeholder="Name, e.g. Newsletters" aria-label="Filter name">
      <div class="sv-label">When ${`<select class="input select-sm" data-k="match" aria-label="Match">${opts([['all', 'all'], ['any', 'any']], r.match)}</select>`} of these match</div>
      ${r.conditions.map(condRow).join('')}
      <button class="btn btn-sm btn-ghost" data-sv="add-cond">${icon('plus')}Add condition</button>
      <div class="sv-label">Do this</div>
      ${r.actions.map(actRow).join('')}
      <button class="btn btn-sm btn-ghost" data-sv="add-act">${icon('plus')}Add action</button>
      <label class="sv-check sv-stop"><input type="checkbox" data-k="stop" ${r.stop ? 'checked' : ''}> Then stop: skip the filters below</label>
      <div class="row sv-buttons"><button class="btn btn-sm btn-primary" data-sv="save">Save filter</button>
        <button class="btn btn-sm btn-ghost" data-sv="cancel">Cancel</button></div></div>`;
  }

  // Read the open editor back into its rule object.
  function collect(el, r) {
    const ed = el.querySelector('.sv-editor');
    if (!ed) return r;
    const v = (root, k) => root.querySelector(`[data-k="${k}"]`);
    r.name = v(ed, 'name').value.trim();
    r.match = v(ed, 'match').value;
    r.stop = v(ed, 'stop').checked;
    r.conditions = [...ed.querySelectorAll('[data-cond]')].map((row) => {
      const c = { field: v(row, 'field').value, op: v(row, 'op')?.value || 'contains', value: v(row, 'value')?.value.trim() || '' };
      if (c.field === 'header') c.header = v(row, 'header')?.value.trim() || '';
      return c;
    });
    r.actions = [...ed.querySelectorAll('[data-act-row]')].map((row) => {
      const a = { type: v(row, 'type').value };
      if (v(row, 'folder')) a.folder = v(row, 'folder').value;
      if (v(row, 'address')) { a.address = v(row, 'address').value.trim(); a.keep = v(row, 'keep').checked; }
      return a;
    });
    return r;
  }

  function renderFilters(el) {
    const rules = state.model.rules;
    const open = rules.find((r) => r.id === editing);
    el.innerHTML = `<h3>Filters</h3>
      <p class="muted">Filters run on your mail server as mail arrives, even when FukuMail is closed. They apply to new mail, top to bottom.</p>
      ${notice()}
      ${state.available ? `<div class="sv-list">${rules.length ? rules.map((r, i) => (r.id === editing ? editor(r) : `<div class="sv-rule${r.enabled ? '' : ' off'}" data-rule="${esc(r.id)}">
          <label class="switch" data-tip="${r.enabled ? 'On' : 'Off'}"><input type="checkbox" data-sv="toggle" data-id="${esc(r.id)}" ${r.enabled ? 'checked' : ''}><span class="track"></span></label>
          <div class="grow"><div class="sv-title">${esc(r.name || 'Filter')}</div><div class="hint">${esc(summary(r))}</div></div>
          <button class="icon-btn" data-sv="up" data-id="${esc(r.id)}" aria-label="Move up" data-tip="Move up" ${i ? '' : 'disabled'}>${icon('back')}</button>
          <button class="icon-btn" data-sv="edit" data-id="${esc(r.id)}" aria-label="Edit" data-tip="Edit">${icon('pen')}</button>
          <button class="icon-btn danger" data-sv="delete" data-id="${esc(r.id)}" aria-label="Delete filter" data-tip="Delete">${icon('trash')}</button></div>`)).join('')
        : '<p class="faint">No filters yet.</p>'}</div>
      ${open ? '' : `<button class="btn btn-sm" data-sv="new">${icon('plus')}New filter</button>`}` : ''}`;
  }

  async function filtersTab(el) {
    el.innerHTML = '<h3>Filters</h3><div class="spinner"></div>';
    await load();
    if (draft && state.available) {
      state.model.rules.push(draft);
      editing = draft.id;
      draft = null;
    }
    renderFilters(el);
    const model = () => state.model;
    el.onchange = async (e) => {
      const t = e.target;
      if (t.dataset.sv === 'toggle') {
        const r = model().rules.find((x) => x.id === t.dataset.id);
        r.enabled = t.checked;
        await save(model(), el, renderFilters);
        return;
      }
      // a field type changed inside the editor: redraw that row's inputs
      if (t.closest('.sv-editor') && (t.dataset.k === 'field' || t.dataset.k === 'type')) {
        collect(el, model().rules.find((x) => x.id === editing));
        renderFilters(el);
      }
    };
    el.onclick = async (e) => {
      const b = e.target.closest('[data-sv]');
      if (!b || b.dataset.sv === 'toggle') return;
      const rules = model().rules;
      const r = rules.find((x) => x.id === (b.dataset.id || editing));
      switch (b.dataset.sv) {
        case 'new': {
          const n = { id: uid(), name: '', enabled: true, match: 'all', stop: true,
            conditions: [{ field: 'from', op: 'contains', value: '' }], actions: [{ type: 'move', folder: '' }] };
          rules.push(n); editing = n.id; return renderFilters(el);
        }
        case 'edit': editing = r.id; return renderFilters(el);
        case 'cancel': await load(); editing = null; return renderFilters(el);
        case 'add-cond': collect(el, r).conditions.push({ field: 'subject', op: 'contains', value: '' }); return renderFilters(el);
        case 'add-act': collect(el, r).actions.push({ type: 'mark_read' }); return renderFilters(el);
        case 'del-cond': collect(el, r).conditions.splice(Number(b.dataset.i), 1); return renderFilters(el);
        case 'del-act': collect(el, r).actions.splice(Number(b.dataset.i), 1); return renderFilters(el);
        case 'up': {
          const i = rules.indexOf(r);
          [rules[i - 1], rules[i]] = [rules[i], rules[i - 1]];
          return save(model(), el, renderFilters);
        }
        case 'delete':
          if (!confirm(`Delete the filter “${r.name || 'Filter'}”?`)) return undefined;
          rules.splice(rules.indexOf(r), 1);
          return save(model(), el, renderFilters);
        case 'save':
          collect(el, r);
          if (!r.name) r.name = summary(r).slice(0, 60);
          if (await save(model(), el, (x) => { editing = null; renderFilters(x); })) editing = null;
          return undefined;
        default: return undefined;
      }
    };
  }

  /* ------------------------------------------------------------ vacation tab */
  function vacationTab(el) {
    el.innerHTML = '<h3>Vacation reply</h3><div class="spinner"></div>';
    load().then(() => {
      const v = state.model.vacation;
      const mine = app.identities().map((i) => i.email).filter(Boolean);
      el.innerHTML = `<h3>Vacation reply</h3>
        <p class="muted">An automatic answer while you're away. Your mail server sends it, so it works with FukuMail closed. Each sender gets it once every few days, and mailing lists don't get it.</p>
        ${notice()}
        ${state.available ? `<div class="setting"><div class="text"><div>Reply automatically</div><div class="hint">${v.enabled ? 'On now' : 'Off'}</div></div>
          <label class="switch"><input type="checkbox" id="sv-on" ${v.enabled ? 'checked' : ''}><span class="track"></span></label></div>
        <div class="row sv-dates"><label class="field grow"><span class="label">From (optional)</span><input class="input" type="date" id="sv-start" value="${esc(v.start)}"></label>
          <label class="field grow"><span class="label">Until (optional)</span><input class="input" type="date" id="sv-end" value="${esc(v.end)}"></label></div>
        <label class="field"><span class="label">Subject</span><input class="input" id="sv-subject" value="${esc(v.subject)}" placeholder="Out of office"></label>
        <label class="field"><span class="label">Message</span><textarea class="textarea" id="sv-body" rows="6" placeholder="Thanks for your message. I'm away until …">${esc(v.body)}</textarea></label>
        <label class="field"><span class="label">Reply to the same person once every</span>
          <div class="row"><input class="input sv-days" type="number" min="1" max="30" id="sv-days" value="${v.days || 7}"><span class="faint">days</span></div></label>
        ${mine.length > 1 ? `<div class="field"><span class="label">Also answer mail sent to</span>${mine.map((m) => `<label class="sv-check"><input type="checkbox" data-addr="${esc(m)}" ${v.addresses.includes(m) ? 'checked' : ''}> ${esc(m)}</label>`).join('')}</div>` : ''}
        <div class="row"><button class="btn btn-sm btn-primary" id="sv-save">Save vacation reply</button></div>` : ''}`;
      const btn = el.querySelector('#sv-save');
      if (!btn) return;
      btn.onclick = async () => {
        const val = (id) => el.querySelector(id).value;
        const vac = { enabled: el.querySelector('#sv-on').checked, start: val('#sv-start'), end: val('#sv-end'),
          subject: val('#sv-subject').trim(), body: val('#sv-body'), days: Number(val('#sv-days')) || 7,
          addresses: [...el.querySelectorAll('[data-addr]:checked')].map((x) => x.dataset.addr) };
        if (vac.enabled && !vac.subject) vac.subject = 'Out of office';
        await save({ ...state.model, vacation: vac }, el, vacationTab);
      };
    });
  }

  app.addSettingsTab({ id: 'sieve-filters', label: 'Filters', icon: 'filter', render: (el) => { filtersTab(el); } });
  app.addSettingsTab({ id: 'sieve-vacation', label: 'Vacation reply', icon: 'calendar', render: vacationTab });

  // Start a filter from the message being read.
  app.addReaderAction({
    id: 'sieve-like-this', label: 'Filter messages like this', icon: 'filter',
    onClick: (msg) => {
      if (!msg) return;
      const from = msg.from?.email || '';
      draft = { id: uid(), name: `From ${msg.from?.name || from}`, enabled: true, match: 'all', stop: true,
        conditions: [{ field: 'from', op: 'contains', value: from }], actions: [{ type: 'move', folder: '' }] };
      const list = msg.plugins?.sieve?.list_id;
      if (list) {
        draft.conditions = [{ field: 'list_id', op: 'contains', value: list }];
        draft.name = `List ${list}`;
      }
      app.openSettings('sieve-filters');
    },
  });
});
