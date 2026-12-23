// Later: "Send later" in the composer, "Snooze" in the reader, and a Later page under Apps
// listing scheduled and snoozed messages.
FukuMail.plugin('later', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/later';
  let data = { sends: [], snoozes: [] };

  const at = (d, h, m = 0) => { const x = new Date(d); x.setHours(h, m, 0, 0); return x; };
  const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
  const day = (d) => {
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return 'Today';
    if (d.toDateString() === addDays(now, 1).toDateString()) return 'Tomorrow';
    return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
  };
  const when = (ts) => { const d = new Date(ts * 1000); return `${day(d)}, ${app.util.timeOf(d)}`; };

  function presets(snoozing) {
    const now = new Date();
    const out = [];
    if (now.getHours() < 17) out.push(['Later today', at(now, now.getHours() + 3)]);
    out.push(['Tomorrow morning', at(addDays(now, 1), 8)]);
    if (!snoozing) out.push(['Tomorrow afternoon', at(addDays(now, 1), 13)]);
    if (snoozing && now.getDay() >= 1 && now.getDay() <= 4) out.push(['This weekend', at(addDays(now, 6 - now.getDay()), 9)]);
    out.push(['Next week', at(addDays(now, ((8 - now.getDay()) % 7) || 7), 8)]);
    return out;
  }

  // A menu of times, ending with a date and time picker. Calls pick(Date).
  function timeMenu(anchor, title, snoozing, pick) {
    const picker = document.createElement('form');
    picker.className = 'later-pick';
    const soon = new Date(Date.now() + 3600e3);
    const local = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60e3).toISOString().slice(0, 16);
    picker.innerHTML = `<label class="faint" for="later-dt">Pick a date and time</label>
      <div><input class="input" id="later-dt" type="datetime-local" min="${local(new Date())}" value="${local(soon)}" required>
      <button class="btn btn-primary">Set</button></div>`;
    picker.onsubmit = (e) => {
      e.preventDefault();
      const d = new Date(picker.querySelector('input').value);
      if (Number.isNaN(d.getTime()) || d < new Date()) { toast('Choose a time in the future'); return; }
      document.querySelector('.menu')?.remove();
      pick(d);
    };
    picker.addEventListener('pointerdown', (e) => e.stopPropagation());
    app.menu(anchor, [{ title }, ...presets(snoozing).map(([label, d]) => ({ label, hint: `${day(d) === label ? '' : day(d) + ' '}${app.util.timeOf(d)}`, icon: 'clock', onClick: () => pick(d) })), '-', { element: picker }], { width: '19rem', focus: true });
  }

  async function refresh() {
    try {
      data = await api(`${P}/items`);
    } catch { return; }
    app.renderSidebar();
    if (document.querySelector('.later-page')) draw(document.querySelector('.later-page').parentElement);
  }

  // --- send later -------------------------------------------------------------------
  app.on('compose', (c) => {
    const send = c.el?.querySelector('[data-c="send"]');
    if (!send || c.el.querySelector('[data-later]')) return;
    send.insertAdjacentHTML('afterend', `<button class="btn later-send" type="button" data-later aria-label="Send later" data-tip="Send later">${icon('clock')}</button>`);
    c.el.querySelector('[data-later]').onclick = (e) => timeMenu(e.currentTarget, 'Send it…', false, (d) => scheduleSend(c, d));
  });

  async function scheduleSend(c, d) {
    if (!c.to.list.length && !c.cc.list.length && !c.bcc.list.length) { toast('Add at least one recipient'); c.to.input.focus(); return; }
    const bad = [...c.to.invalid, ...c.cc.invalid, ...c.bcc.invalid];
    if (bad.length) { toast(`Check this address: ${bad[0].email}`, { error: true }); return; }
    if (!c.subject.value.trim() && !confirm('Send without a subject?')) return;
    // send_at tells the checks that it isn't going out now (undo-send leaves it alone).
    const payload = { ...c.payload(), send_at: Math.floor(d.getTime() / 1000) };
    if (!(await app.runIntercept('beforeSend', payload, c))) return;
    try {
      const res = await api(`${P}/send`, { method: 'POST', form: c.form(payload) });
      await c.finish();
      toast(`Will be sent ${when(res.send_at).replace(/^(Today|Tomorrow)/, (w) => w.toLowerCase())}`, {
        action: 'Undo', onAction: async () => { await api(`${P}/send/${res.id}/edit`, { method: 'POST' }); toast('Moved back to Drafts'); refresh(); } });
      refresh();
    } catch (err) {
      toast(err.message, { error: true });
    }
  }

  // --- snooze -----------------------------------------------------------------------
  app.addReaderAction({
    id: 'snooze', label: 'Snooze', icon: 'clock',
    when: (msg) => !/(^|[./])snoozed$/i.test(msg.folder || ''),
    onClick: (msg, _app, button) => timeMenu(button, 'Snooze until…', true, async (d) => {
      try {
        const res = await api(`${P}/snooze`, { method: 'POST', body: { account: msg.account, folder: msg.folder, uid: msg.uid, until: Math.floor(d.getTime() / 1000) } });
        toast(`Snoozed until ${when(res.until).replace(/^(Today|Tomorrow)/, (w) => w.toLowerCase())}`, {
          action: 'Undo', onAction: async () => { await api(`${P}/snooze/${res.id}/wake`, { method: 'POST' }); app.refresh(); refresh(); } });
        app.refresh();
        refresh();
      } catch (err) {
        toast(err.message, { error: true });
      }
    }),
  });

  // --- the Later page ---------------------------------------------------------------
  const row = (kind, it) => {
    const failed = it.status === 'failed';
    const retrying = kind === 'snooze' ? failed : it.status === 'waiting';
    const title = kind === 'send' ? (it.subject || '(no subject)') : (it.subject || '(no subject)');
    const sub = kind === 'send' ? `To ${it.to.slice(0, 3).join(', ')}${it.to.length > 3 ? ` and ${it.to.length - 3} more` : ''}${it.attachments ? ` · ${it.attachments} attachment${it.attachments > 1 ? 's' : ''}` : ''}`
      : `From ${it.sender || 'unknown'}`;
    const acts = kind === 'send'
      ? `${failed ? `<button class="btn" data-l="retry" data-id="${it.id}">${icon('refresh')}Try again</button>` : ''}
         <button class="btn" data-l="now" data-id="${it.id}">${icon('send')}Send now</button>
         <button class="btn" data-l="edit" data-id="${it.id}">${icon('pen')}Edit</button>`
      : `<button class="btn" data-l="wake" data-id="${it.id}">${icon('inbox')}Back to ${esc(it.folder === 'INBOX' ? 'Inbox' : it.folder.split(/[./]/).pop())} now</button>`;
    return `<div class="later-row ${failed ? 'failed' : ''}">
      <div class="later-when">${icon(failed ? 'alert' : 'clock')}<span>${esc(when(kind === 'send' ? it.send_at : it.until))}</span></div>
      <div class="later-what"><b>${esc(title)}</b><span class="faint">${esc(sub)}</span>
        ${failed || it.error ? `<span class="later-error">${esc((it.error || 'Failed') + (retrying ? ' — FukuMail keeps trying.' : ''))}</span>` : ''}</div>
      <div class="later-acts">${acts}</div></div>`;
  };

  function draw(el) {
    el.innerHTML = `<div class="reader-inner later-page">
      <h1>Later</h1>
      <h2>${icon('send')}Scheduled to send <span class="faint">${data.sends.length || ''}</span></h2>
      ${data.sends.length ? data.sends.map((s) => row('send', s)).join('') : '<p class="faint">Nothing scheduled. Use the clock next to <b>Send</b> to send a message later.</p>'}
      <h2>${icon('clock')}Snoozed <span class="faint">${data.snoozes.length || ''}</span></h2>
      ${data.snoozes.length ? data.snoozes.map((s) => row('snooze', s)).join('') : '<p class="faint">Nothing snoozed. Use the clock above a message to bring it back later, unread.</p>'}
    </div>`;
    el.onclick = async (e) => {
      const b = e.target.closest('[data-l]');
      if (!b) return;
      b.disabled = true;
      const id = b.dataset.id;
      try {
        if (b.dataset.l === 'now') { const r = await api(`${P}/send/${id}/now`, { method: 'POST' }); toast(r.warning || 'Sent', r.warning ? { error: true, timeout: 12000 } : {}); }
        if (b.dataset.l === 'edit') { await api(`${P}/send/${id}/edit`, { method: 'POST' }); toast('Moved back to Drafts: open it there to change it'); }
        if (b.dataset.l === 'retry') { await api(`${P}/send/${id}/retry`, { method: 'POST', body: {} }); toast('Sending again'); }
        if (b.dataset.l === 'wake') { const r = await api(`${P}/snooze/${id}/wake`, { method: 'POST' }); toast(r.found === false ? 'It was moved out of Snoozed already' : 'It\'s back'); app.refresh(); }
      } catch (err) {
        toast(err.message, { error: true });
      }
      refresh();
    };
  }

  app.addView({
    id: 'later', label: 'Later', icon: 'clock',
    badge: () => data.sends.length + data.snoozes.length,
    render: async (el) => { draw(el); await refresh(); },
  });

  app.on('ready', refresh);
  app.on('sent', refresh);
  setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 60e3);
});
