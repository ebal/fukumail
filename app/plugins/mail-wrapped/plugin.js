// Mail Wrapped: your year in mail, as a calm pastel story.
FukuMail.plugin('mail-wrapped', (app) => {
  const { esc, icon, api, qs } = app;
  const { avatar, displayName } = app.util;
  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const n = (x) => Number(x || 0).toLocaleString();
  const monthName = (ym) => new Date(`${ym}-15T12:00:00`).toLocaleDateString(undefined, { month: 'short' });
  const hourName = (h) => app.util.timeOf(new Date(2000, 0, 1, h), { hourOnly: true });
  const size = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
  let period = '12m';

  async function render(el) {
    el.innerHTML = `<div class="wr"><div class="wr-loading"><div class="spinner"></div><p>Counting your mail…</p></div></div>`;
    let s;
    try {
      s = await api('/api/plugins/mail-wrapped/stats?' + qs({ period, tz: new Date().getTimezoneOffset() }));
    } catch (e) {
      el.innerHTML = `<div class="wr"><p class="faint">${esc(e.message)}</p></div>`;
      return;
    }
    const maxMonth = Math.max(1, ...s.months.map((m) => Math.max(m.in, m.out)));
    const maxHeat = Math.max(1, ...s.heatmap.flat());
    const top = s.top_senders[0];
    const quietest = s.months.filter((m) => m.in).sort((a, b) => a.in - b.in)[0];
    const busiestMonth = s.months.slice().sort((a, b) => b.in - a.in)[0];
    const periods = [['12m', 'Last 12 months'], ...s.years.map((y) => [String(y), String(y)])];
    const bar = (list, key, max) => list.map((x, i) => `<li><span class="wr-rank">${i + 1}</span>
        ${key === 'domain' ? `<span class="wr-dom c${i % 8}">${esc(x.domain[0] || '?').toUpperCase()}</span>` : avatar({ name: x.name, email: x.email })}
        <span class="wr-who"><span class="wr-name">${esc(key === 'domain' ? x.domain : (x.name || x.email))}</span>
        <span class="wr-track"><span style="width:${Math.max(4, (x.count / max) * 100)}%"></span></span></span>
        <span class="wr-count">${n(x.count)}</span></li>`).join('');

    el.innerHTML = `<div class="wr">
      <header class="wr-head">
        <div><div class="wr-kicker">${icon('sparkle')}Mail Wrapped</div><h1>Your ${esc(s.label)} in mail</h1></div>
        <div class="wr-periods" role="group" aria-label="Period">${periods.map(([v, l]) => `<button class="filter" data-period="${esc(v)}" aria-pressed="${v === period}">${esc(l)}</button>`).join('')}</div>
      </header>

      <section class="wr-hero">
        <div class="wr-hero-num">${n(s.received)}</div>
        <div class="wr-hero-text">messages arrived${s.sent ? `, and you sent <strong>${n(s.sent)}</strong>` : ''}.
          ${s.received ? `${s.received / s.weeks >= 1 ? `That's about <strong>${n(Math.round(s.received / s.weeks))}</strong> a week, from` : 'They came from'} <strong>${n(s.senders)}</strong> different sender${s.senders === 1 ? '' : 's'}.` : ''}</div>
      </section>

      <section class="wr-cards">
        ${top ? `<div class="wr-card c0"><div class="wr-card-label">Your #1 sender</div><div class="wr-card-big">${esc(top.name || top.email)}</div><div class="wr-card-sub">${n(top.count)} messages</div></div>` : ''}
        ${s.busiest_day ? `<div class="wr-card c2"><div class="wr-card-label">Busiest day</div><div class="wr-card-big">${new Date(`${s.busiest_day.date}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'long' })}</div><div class="wr-card-sub">${n(s.busiest_day.count)} messages in one day</div></div>` : ''}
        ${s.peak_hour != null ? `<div class="wr-card c3"><div class="wr-card-label">Peak hour</div><div class="wr-card-big">${esc(hourName(s.peak_hour))}</div><div class="wr-card-sub">when your inbox is loudest</div></div>` : ''}
        <div class="wr-card c1"><div class="wr-card-label">Read</div><div class="wr-card-big">${s.read_pct}%</div><div class="wr-card-sub">of everything you got</div></div>
        ${busiestMonth?.in ? `<div class="wr-card c4"><div class="wr-card-label">Busiest month</div><div class="wr-card-big">${esc(monthName(busiestMonth.month))}</div><div class="wr-card-sub">${n(busiestMonth.in)} in${quietest && quietest !== busiestMonth ? `, quietest was ${esc(monthName(quietest.month))}` : ''}</div></div>` : ''}
        <div class="wr-card c5"><div class="wr-card-label">Attachments</div><div class="wr-card-big">${n(s.attachments)}</div><div class="wr-card-sub">${size(s.bytes)} of mail in total</div></div>
        ${s.junk ? `<div class="wr-card c6"><div class="wr-card-label">Junk caught</div><div class="wr-card-big">${n(s.junk)}</div><div class="wr-card-sub">kept out of your way</div></div>` : ''}
      </section>

      <section class="wr-panel">
        <h2>Month by month</h2>
        <div class="wr-legend"><span class="wr-key in"></span>Received<span class="wr-key out"></span>Sent</div>
        <div class="wr-months">${s.months.map((m) => `<div class="wr-month" title="${esc(monthName(m.month))}: ${n(m.in)} received, ${n(m.out)} sent">
          <div class="wr-bars"><span class="in" style="height:${(m.in / maxMonth) * 100}%"></span><span class="out" style="height:${(m.out / maxMonth) * 100}%"></span></div>
          <div class="wr-mlabel">${esc(monthName(m.month))}</div></div>`).join('')}</div>
      </section>

      <div class="wr-two">
        <section class="wr-panel"><h2>Top senders</h2><ol class="wr-list">${bar(s.top_senders, 'sender', top?.count || 1) || '<li class="faint">Nobody yet</li>'}</ol></section>
        <section class="wr-panel"><h2>Top domains</h2><ol class="wr-list">${bar(s.top_domains, 'domain', s.top_domains[0]?.count || 1) || '<li class="faint">None yet</li>'}</ol></section>
      </div>

      <div class="wr-two">
        <section class="wr-panel"><h2>Your weekly rhythm</h2>
          <div class="wr-heat" role="img" aria-label="Messages by weekday and hour">
            ${s.heatmap.map((row, d) => `<span class="wr-day">${DAYS[d]}</span>${row.map((v, h) => `<span class="wr-cell" style="--a:${v ? 0.12 + 0.88 * (v / maxHeat) : 0}" title="${DAYS[d]} ${esc(hourName(h))}: ${v}"></span>`).join('')}`).join('')}
            <span></span>${[0, 6, 12, 18].map((h) => `<span class="wr-hour" style="grid-column:${h + 2} / span 6">${esc(hourName(h))}</span>`).join('')}
          </div></section>
        <section class="wr-panel"><h2>You write to most</h2><ol class="wr-list">${bar(s.top_recipients, 'recipient', s.top_recipients[0]?.count || 1) || '<li class="faint">No sent mail found yet</li>'}</ol></section>
      </div>

      <p class="hint wr-foot">${icon('info')}Counted from ${n(s.cached_messages)} messages FukuMail knows about. Turn on “Fast local full-text search” in the admin area so every folder is included.</p>
    </div>`;
    el.querySelectorAll('[data-period]').forEach((b) => { b.onclick = () => { period = b.dataset.period; render(el); }; });
    // Other plugins add their own cards for the same period (tracker-stats does).
    app.emit('wrapped', { period, cards: el.querySelector('.wr-cards') });
    el.querySelectorAll('.wr-list li').forEach((li, i) => li.style.setProperty('--i', i));
  }

  app.addView({ id: 'mail-wrapped', label: 'Mail Wrapped', icon: 'chart', render });
});
