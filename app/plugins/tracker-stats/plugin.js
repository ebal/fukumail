// Tracker stats: a Trackers page under Apps (below Mail Wrapped). "Scan my Inbox" starts a
// background scan; the page shows what the tracker blocker's rules found.
FukuMail.plugin('tracker-stats', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/tracker-stats';
  let period = '12m';
  let timer = null;
  const n = (x) => Number(x || 0).toLocaleString();
  const page = () => document.querySelector('.ts-page');

  const monthName = (m) => new Date(`${m}-15T12:00:00`).toLocaleDateString(undefined, { month: 'short', year: '2-digit' });

  function bars(list, key, label) {
    const max = Math.max(1, ...list.map((x) => x[key]));
    return `<ul class="ts-bars">${list.map((x) => `<li><span class="ts-bar-name" title="${esc(label(x))}">${esc(label(x))}</span>
      <span class="ts-bar"><span style="width:${Math.max(2, (100 * x[key]) / max)}%"></span></span>
      <span class="ts-bar-n" title="${n(x[key])} ${x[key] === 1 ? 'message' : 'messages'}">${x.share}%<span class="ts-bar-count">${n(x[key])}</span></span></li>`).join('')}</ul>`;
  }

  const dayName = (d) => new Date(`${d}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric' });

  // A bar per month, or per day for the last 7 days.
  function months(list, days) {
    const items = days && days.length ? days.map((d) => ({ ...d, name: dayName(d.day) })) : list.map((m) => ({ ...m, name: monthName(m.month) }));
    if (!items.length) return '';
    const max = Math.max(1, ...items.map((m) => m.checked));
    return `<div class="ts-months" role="img" aria-label="Messages checked and tracked per ${days && days.length ? 'day' : 'month'}">${items.map((m) => `
      <div class="ts-month" title="${esc(m.name)}: ${n(m.tracked)} of ${n(m.checked)} tracked">
        <div class="ts-col"><span class="ts-all" style="height:${(100 * m.checked) / max}%"><span class="ts-tracked" style="height:${m.checked ? (100 * m.tracked) / m.checked : 0}%"></span></span></div>
        <span class="ts-mlabel">${esc(m.name)}</span></div>`).join('')}</div>
      <p class="ts-legend"><span class="ts-key all"></span>Checked <span class="ts-key tracked"></span>Tracked you</p>`;
  }

  function draw(el, s) {
    const head = `<div class="ts-head"><div><div class="ts-kicker">${icon('shield')}Trackers</div><h1>Who tracks your mail</h1></div>
      <div class="ts-periods" role="group" aria-label="Period">${[['7d', 'Last 7 days'], ['year', 'This year'], ['12m', 'Last 12 months'], ['all', 'All time']].map(([v, l]) => `<button class="filter" data-period="${v}" aria-pressed="${v === period}">${l}</button>`).join('')}</div></div>`;
    if (!s.blocker) {
      el.innerHTML = `<div class="reader-inner ts-page">${head}<p class="faint">Tracker stats use the Tracker blocker's rules. Ask your administrator to turn on the Tracker blocker plugin.</p></div>`;
      return;
    }
    if (!s.started) {
      el.innerHTML = `<div class="reader-inner ts-page">${head}<div class="ts-empty">${icon('shield')}
        <p>Find out how many messages in your Inbox carry tracking pixels (invisible images that tell the sender when you opened a message), who is behind them, and which links are tagged to follow your clicks.</p>
        <p class="faint">FukuMail reads your Inbox in the background, without marking anything read. Nothing leaves your server.</p>
        <button class="btn btn-primary" data-ts="scan">${icon('search')}Scan my Inbox</button></div></div>`;
      return;
    }
    const scope = `<div class="ts-scope" role="group" aria-label="Folders checked">${Object.entries(s.scopes).map(([v, l]) => `<button class="filter" data-scope="${v}" aria-pressed="${v === s.scope}">${esc(l)}</button>`).join('')}</div>`;
    const p = s.progress;
    const pct = p.total ? Math.floor((100 * p.done) / p.total) : 100;
    const scanning = s.scanning ? `<div class="ts-progress"><div class="ts-progress-text">${icon('refresh')}Checking your mail: ${n(p.done)} of ${n(p.total)} messages</div>
      <div class="ts-meter"><span style="width:${pct}%"></span></div></div>` : '';
    const again = s.new_rules && !s.scanning ? `<div class="ts-again">${icon('shield')}<span class="grow">The Tracker blocker knows more trackers now than when your mail was checked.</span>
      <button class="btn btn-sm" data-ts="again">Check again</button></div>` : '';
    const body = !s.checked ? `<p class="faint">${s.scanning ? 'Numbers appear as messages are checked.' : 'No messages in this period.'}</p>` : `
      <div class="ts-cards">
        <div class="ts-card"><div class="ts-card-label">Tracked you</div><div class="ts-card-big">${s.share}%</div><div class="ts-card-sub">${n(s.tracked)} of ${n(s.checked)} messages checked</div></div>
        <div class="ts-card"><div class="ts-card-label">Tracking pixels</div><div class="ts-card-big">${n(s.pixels)}</div><div class="ts-card-sub">invisible images, blocked when you read</div></div>
        <div class="ts-card"><div class="ts-card-label">Tagged links</div><div class="ts-card-big">${n(s.links)}</div><div class="ts-card-sub">in ${n(s.linked)} ${s.linked === 1 ? 'message' : 'messages'}, cleaned when you click</div></div>
        <div class="ts-card"><div class="ts-card-label">Companies</div><div class="ts-card-big">${n(s.companies.length)}${s.companies.length >= 10 ? '+' : ''}</div><div class="ts-card-sub">known tracking services seen</div></div>
      </div>
      ${months(s.months, s.days)}
      <div class="ts-grid">
        <section><h2>Tracking companies</h2>${s.companies.length ? bars(s.companies, 'messages', (c) => c.name) + '<p class="hint">Share of the mail that tracked you, and how many messages.</p>' : '<p class="faint">No known tracking service yet.</p>'}</section>
        <section><h2>Tracker servers</h2>${s.hosts.length ? bars(s.hosts, 'messages', (h) => h.host) + '<p class="hint">Where the pixels load from, known or not.</p>' : '<p class="faint">None.</p>'}</section>
        <section class="ts-wide"><h2>Senders that track you most</h2>${s.senders.length ? `<ul class="ts-senders">${s.senders.map((x) => `<li>${app.util.avatar({ name: x.name, email: x.email })}
          <span class="ts-who"><b>${esc(x.name || x.email)}</b><span class="faint">${esc(x.name ? x.email : '')}</span></span>
          <span class="ts-rate">${n(x.tracked)} of ${n(x.messages)}</span>
          <button class="icon-btn" data-ts-sender="${esc(x.email)}" aria-label="Actions for ${esc(x.email)}" data-tip="Unsubscribe, screen out…">${icon('more')}</button></li>`).join('')}</ul>` : '<p class="faint">Nobody yet.</p>'}</section>
      </div>`;
    const foot = !s.scanning ? `<p class="ts-foot"><button class="btn btn-sm btn-ghost" data-ts="again">${icon('refresh')}Check all my mail again</button></p>` : '';
    el.innerHTML = `<div class="reader-inner ts-page">${head}${scope}${again}${scanning}${body}${foot}</div>`;
  }

  async function load(el) {
    clearTimeout(timer);
    let s;
    try { s = await api(`${P}/stats?period=${period}`); } catch (err) { el.innerHTML = `<div class="reader-inner ts-page"><p class="faint">${esc(err.message)}</p></div>`; return; }
    if (!el.isConnected) return;
    draw(el, s);
    if (s.scanning) timer = setTimeout(() => { if (page()) load(el); }, 4000);
  }

  // Unsubscribe (list-unsubscribe), Screen out (screener) or open their latest message.
  function senderMenu(anchor, email, el) {
    const latest = () => api(`${P}/latest?email=${encodeURIComponent(email)}`);
    const items = [{ label: 'Open their latest message', icon: 'mail', onClick: async () => {
      try { app.openMessage(await latest()); } catch (err) { toast(err.message, { error: true }); }
    } }];
    if (document.querySelector('[data-view="screener"]')) {
      items.push({ label: 'Screen out (their mail goes to Junk)', icon: 'x', danger: true, onClick: async () => {
        if (!window.confirm(`Screen out ${email}? Their mail will go to Junk from now on. You can undo this in Settings → Screener.`)) return;
        try {
          const r = await api('/api/plugins/screener/decide', { method: 'POST', body: { email, decision: 'out' } });
          toast(r.note ? `${email} is screened out. ${r.note}` : `${email} is screened out`);
          app.refresh();
        } catch (err) { toast(err.message, { error: true }); }
      } });
    }
    items.unshift({ label: 'Unsubscribe', icon: 'logout', onClick: async () => {
      if (!window.confirm(`Unsubscribe from ${email}? FukuMail asks them to stop, using their unsubscribe link or address.`)) return;
      let target;
      try { target = await latest(); } catch (err) { toast(err.message, { error: true }); return; }
      try {
        await api('/api/plugins/list-unsubscribe/unsubscribe', { method: 'POST', body: target });
        toast(`Asked ${email} to stop sending`);
      } catch (err) {
        toast(`${err.message}. Opening their latest message.`, { error: true });
        app.openMessage(target);
      }
    } });
    app.menu(anchor, items);
  }

  function render(el) {
    el.innerHTML = '<div class="reader-inner ts-page"><div class="spinner"></div></div>';
    el.onclick = async (e) => {
      const per = e.target.closest('[data-period]');
      if (per) { period = per.dataset.period; load(el); return; }
      const who = e.target.closest('[data-ts-sender]');
      if (who) { senderMenu(who, who.dataset.tsSender, el); return; }
      const sc = e.target.closest('[data-scope]');
      if (sc) {
        try { await api(`${P}/scope`, { method: 'PUT', body: { scope: sc.dataset.scope } }); } catch (err) { toast(err.message, { error: true }); }
        load(el);
        return;
      }
      if (e.target.closest('[data-ts="again"]')) {
        if (!window.confirm('Check all your mail again with the latest rules? It runs in the background, and the numbers stay until each message is redone.')) return;
        try {
          await api(`${P}/again`, { method: 'POST' });
          toast('Checking your mail again in the background.');
        } catch (err) { toast(err.message, { error: true }); }
        load(el);
        return;
      }
      if (!e.target.closest('[data-ts="scan"]')) return;
      try {
        await api(`${P}/scan`, { method: 'POST' });
        toast('Checking your Inbox in the background. You can leave this page.');
      } catch (err) { toast(err.message, { error: true }); }
      load(el);
    };
    load(el);
  }

  // A card in Mail Wrapped, for the period it shows.
  app.on('wrapped', async ({ period: wp, cards }) => {
    if (!cards) return;
    let s;
    try { s = await api(`${P}/stats?period=${encodeURIComponent(wp)}`); } catch { return; }
    if (!s.started || !s.checked || !cards.isConnected) return;
    cards.insertAdjacentHTML('beforeend', `<button class="wr-card c7 ts-wrapped" data-ts-open title="Open Trackers">
      <div class="wr-card-label">Tracked you</div><div class="wr-card-big">${s.share}%</div>
      <div class="wr-card-sub">${n(s.pixels)} pixels blocked${s.companies[0] ? `, most from ${esc(s.companies[0].name)}` : ''}</div></button>`);
    cards.querySelector('[data-ts-open]').onclick = () => app.openView('tracker-stats');
  });

  app.addView({ id: 'tracker-stats', label: 'Trackers', icon: 'shield', after: 'mail-wrapped', render });
});
