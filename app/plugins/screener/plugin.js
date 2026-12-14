// Screener: a "New senders" page under Apps (Let in / Screen out per sender, with the
// sender checks) and a Settings tab to turn it on and review past decisions.
FukuMail.plugin('screener', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/screener';
  let data = { on: false, imap: true, waiting: [], decided: [], filters: false };
  const checks = new Map();          // "account/folder/uid" → result (or a promise)

  const page = () => document.querySelector('.screener-page');
  async function refresh() {
    try { data = await api(`${P}/state`); } catch { return; }
    app.renderSidebar();
    if (page()) draw(page().parentElement);
  }

  const key = (m) => `${m.account}/${m.folder}/${m.uid}`;
  const when = (ts) => app.util.shortDate(ts);

  // Sender-trust and phishing results for a sender's newest message, as chips.
  function chipsFor(c) {
    if (!c) return '<span class="scr-chip faint">Checking…</span>';
    if (c.error) return '';
    const out = [];
    const auth = { a: ['ok', 'Verified sender'], b: ['ok', 'Verified sender'], c: ['warn', 'Partly verified'],
      d: ['bad', 'Not verified'], e: ['bad', 'Not verified'] }[c.auth_level];
    if (auth) out.push(`<span class="scr-chip ${auth[0]}" title="SPF, DKIM and DMARC as your mail server saw them">${icon(auth[0] === 'ok' ? 'shieldcheck' : 'shield')}${auth[1]}</span>`);
    if (c.grade) out.push(`<span class="scr-chip ${['a', 'b'].includes(c.domain_level) ? 'ok' : c.domain_level === 'c' ? 'warn' : 'bad'}" title="How well ${esc(c.domain || '')} is set up for email">${esc(c.domain || 'Domain')}: ${esc(c.grade)}</span>`);
    if (c.phishing) {
      out.push(`<span class="scr-chip ${c.phishing.level === 'danger' ? 'bad' : 'warn'}">${icon('alert')}${esc(c.phishing.warnings[0] || 'Looks suspicious')}</span>`);
    } else if (c.phishing_checked) {
      out.push(`<span class="scr-chip ok">${icon('check')}No phishing signs</span>`);
    }
    return out.join('');
  }

  function loadChecks(el) {
    for (const s of data.waiting.slice(0, 30)) {
      const m = s.messages[0];
      const k = key(m);
      if (checks.has(k)) continue;
      checks.set(k, null);
      api(`${P}/check?${new URLSearchParams({ account: m.account, folder: m.folder, uid: m.uid })}`)
        .then((c) => checks.set(k, c), () => checks.set(k, { error: true }))
        .then(() => {
          const box = el.querySelector(`[data-chips="${CSS.escape(k)}"]`);
          if (box) box.innerHTML = chipsFor(checks.get(k));
        });
    }
  }

  // A decision about a whole domain is kept as "@example.org".
  const who = (email) => (email.startsWith('@') ? `Everyone at ${email.slice(1)}` : email);

  const card = (s) => {
    const m = s.messages[0];
    const more = s.count > 1 ? `<span class="faint">${s.count} messages</span>` : '';
    return `<article class="scr-card">
      <div class="scr-who">${app.util.avatar({ name: s.name, email: s.email })}
        <div class="scr-name"><b>${esc(s.name || s.email)}</b><span class="faint">${esc(s.name ? s.email : '')}</span></div>
        <span class="faint scr-date">${esc(when(s.date))}</span></div>
      <button class="scr-msg" data-s="open" data-a="${m.account}" data-f="${esc(m.folder)}" data-u="${m.uid}">
        <b>${esc(m.subject || '(no subject)')}</b> ${more}<span class="faint">${esc(m.snippet || '')}</span></button>
      <div class="scr-chips" data-chips="${esc(key(m))}">${chipsFor(checks.get(key(m)))}</div>
      <div class="scr-acts">
        <button class="btn btn-primary" data-s="in" data-e="${esc(s.email)}">${icon('check')}Let in</button>
        <button class="btn btn-danger" data-s="out" data-e="${esc(s.email)}">${icon('x')}Screen out</button>
        ${s.domain ? `<button class="btn btn-ghost scr-domain" data-s="in" data-e="@${esc(s.domain)}" title="Let in everyone who writes from ${esc(s.domain)}">${icon('users')}Everyone at ${esc(s.domain)}</button>` : ''}</div>
    </article>`;
  };

  function draw(el) {
    const intro = '<p class="faint scr-intro">Mail from people you have never exchanged mail with waits here, not in your Inbox. Let them in, or screen them out: their mail then goes to Junk.</p>';
    let body;
    if (!data.imap) body = '<p class="faint">The screener needs an IMAP account.</p>';
    else if (!data.on) body = `<div class="scr-off">${icon('users')}<p>The screener is off.</p><button class="btn btn-primary" data-s="on">Turn it on</button></div>`;
    else if (!data.waiting.length) body = `<div class="scr-off">${icon('checkcircle')}<p>Nobody new is waiting.</p></div>`;
    else body = data.waiting.map(card).join('');
    el.innerHTML = `<div class="reader-inner screener-page"><h1>New senders</h1>${intro}${body}</div>`;
    if (data.on) loadChecks(el);
    el.onclick = async (e) => {
      const b = e.target.closest('[data-s]');
      if (!b) return;
      const what = b.dataset.s;
      if (what === 'open') {
        app.openMessage({ account: b.dataset.a, folder: b.dataset.f, uid: b.dataset.u });
        return;
      }
      b.disabled = true;
      try {
        if (what === 'on') { await setOn(true); return; }
        const email = b.dataset.e;
        const r = await api(`${P}/decide`, { method: 'POST', body: { email, decision: what } });
        const text = what === 'in' ? `${who(email)} ${email.startsWith('@') ? 'are' : 'is'} let in` : `${email} is screened out`;
        toast(r.note ? `${text}. ${r.note}` : text, { action: 'Undo', timeout: r.note ? 9000 : 6000, onAction: () => undo(email) });
        app.refresh();
      } catch (err) {
        toast(err.message, { error: true });
      }
      refresh();
    };
  }

  async function undo(email) {
    try {
      await api(`${P}/forget`, { method: 'POST', body: { email, undo: true } });
      toast(`${who(email)} ${email.startsWith('@') ? 'are' : 'is'} waiting again`);
      app.refresh();
    } catch (err) { toast(err.message, { error: true }); }
    refresh();
  }

  async function setOn(on) {
    try {
      data = await api(`${P}/me`, { method: 'PUT', body: { on } });
      toast(on ? 'Screener is on. New mail from first-time senders waits under New senders.' : 'Screener is off');
    } catch (err) { toast(err.message, { error: true }); }
    app.renderSidebar();
    if (page()) draw(page().parentElement);
  }

  app.addView({
    id: 'screener', label: 'Screener', icon: 'users',
    badge: () => (data.on ? data.waiting.length : 0),
    render: async (el) => { draw(el); await refresh(); },
  });

  // --- Settings → Screener -------------------------------------------------------------
  async function settings(el) {
    el.insertAdjacentHTML('beforeend', '<h3>Screener</h3><div class="scr-set"><div class="spinner"></div></div>');
    const box = el.querySelector('.scr-set');
    const row = (d) => `<li><span class="scr-addr">${esc(d.name ? `${d.name} <${d.email}>` : who(d.email))}</span>
      ${d.decision === 'out' && d.filters.length ? `<span class="faint" title="A filter on your mail server sends it to Junk">${icon('filter')}</span>` : ''}
      <button class="btn btn-sm" data-f="${esc(d.email)}">Forget</button></li>`;
    const list = (title, items, empty) => `<h4>${title} <span class="faint">${items.length || ''}</span></h4>${items.length ? `<ul class="scr-list">${items.map(row).join('')}</ul>` : `<p class="faint">${empty}</p>`}`;
    const draw2 = async () => {
      try { data = await api(`${P}/state`); } catch (e) { box.innerHTML = `<p class="faint">${esc(e.message)}</p>`; return; }
      const ins = data.decided.filter((d) => d.decision === 'in');
      const outs = data.decided.filter((d) => d.decision === 'out');
      box.innerHTML = `<label class="scr-row"><span><strong>Screen first-time senders</strong><span class="muted">New mail from people you have never exchanged mail with waits in the <b>New senders</b> folder until you let them in on the <b>Screener</b> page (Apps). Mail that is already here stays where it is.</span></span>
          <span class="switch"><input type="checkbox" data-scr="on" ${data.on ? 'checked' : ''} ${data.imap ? '' : 'disabled'}><span class="track"></span></span></label>
        ${data.imap ? '' : '<p class="hint">It needs an IMAP account.</p>'}
        ${list('Let in', ins, 'Nobody yet.')}
        ${list('Screened out', outs, 'Nobody yet. Their mail goes to Junk.')}
        <p class="hint">Forget removes the decision (and its filter). Their mail stays where it is; new mail from them is screened again.</p>`;
    };
    box.onchange = async (e) => {
      if (e.target.dataset.scr !== 'on') return;
      await setOn(e.target.checked);
      draw2();
    };
    box.onclick = async (e) => {
      const b = e.target.closest('[data-f]');
      if (!b) return;
      b.disabled = true;
      try {
        await api(`${P}/forget`, { method: 'POST', body: { email: b.dataset.f } });
        toast(`Forgot ${who(b.dataset.f)}`);
      } catch (err) { toast(err.message, { error: true }); }
      draw2();
    };
    await draw2();
  }
  app.addSettingsTab({ id: 'screener', label: 'Screener', icon: 'users', render: settings });

  app.on('ready', refresh);
  app.on('mail', () => { if (data.on) refresh(); });
  setInterval(() => { if (document.visibilityState === 'visible' && data.on) refresh(); }, 120e3);
});
