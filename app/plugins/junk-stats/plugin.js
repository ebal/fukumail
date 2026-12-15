// Junk report: a "Junk report" page under Apps. "Scan my Junk" starts a background scan;
// the page shows where spam links point, who sends it, the servers that delivered it and
// good mail that may be in Junk by mistake. Spam domains are shown as text, never as links.
FukuMail.plugin('junk-stats', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/junk-stats';
  let period = '30d';
  let timer = null;
  let kicked = false;          // a refresh scan was asked for and not finished yet
  let last = null;
  const n = (x) => Number(x || 0).toLocaleString();
  const plural = (k, one, many) => `${n(k)} ${k === 1 ? one : many}`;
  const monthName = (m) => new Date(`${m}-15T12:00:00`).toLocaleDateString(undefined, { month: 'short', year: '2-digit' });
  const dayName = (d, many) => new Date(`${d}T12:00:00`).toLocaleDateString(undefined, many ? { day: 'numeric', month: 'short' } : { weekday: 'short', day: 'numeric' });
  const publicUrl = (t) => `${location.origin}${P}/public/${encodeURIComponent(t)}`;

  // A numbered list of names with a bar each. Names are plain text: spam domains are never links.
  // `kind` (link or sender) adds a menu button to each row.
  function bars(list, name, extra = () => '', kind = '') {
    const max = Math.max(1, ...list.map((x) => x.messages));
    return `<ol class="jk-bars${kind ? ' acts' : ''}">${list.map((x, i) => `<li><span class="jk-aa">${i + 1}</span>
      <span class="jk-name" title="${esc(name(x))}">${esc(name(x))}${extra(x)}</span>
      <span class="jk-bar"><span style="width:${Math.max(2, (100 * x.messages) / max)}%"></span></span>
      <span class="jk-n">${n(x.messages)}</span>${kind ? `<button class="icon-btn jk-more" data-jk-domain="${esc(name(x))}" data-kind="${kind}"
        data-verified="${x.verified || 0}" aria-label="Actions for ${esc(name(x))}">${icon('more')}</button>` : ''}</li>`).join('')}</ol>`;
  }

  function addresses(s) {
    if (!s.addresses.length) return '';
    const max = Math.max(1, ...s.addresses.map((x) => x.messages));
    return `<section class="jk-wide"><h2>Your addresses that get spam</h2><ol class="jk-bars">${s.addresses.map((x, i) => `<li><span class="jk-aa">${i + 1}</span>
      <span class="jk-name" title="${esc(x.address)}">${esc(x.address)}</span>
      <span class="jk-bar"><span style="width:${Math.max(2, (100 * x.messages) / max)}%"></span></span><span class="jk-n">${n(x.messages)}</span></li>`).join('')}</ol>
      <p class="hint">An address you gave only one shop or site that gets spam tells you who leaked it.${s.not_to_you ? ` ${plural(s.not_to_you, 'message wasn\'t', 'messages weren\'t')} addressed to you at all (Bcc or a list).` : ''} Only you see this: it is never shared.</p></section>`;
  }

  function chart(s) {
    const many = s.days.length > 7;
    const items = s.days.length ? s.days.map((d) => ({ ...d, name: dayName(d.day, many) })) : s.months.map((m) => ({ ...m, name: monthName(m.month) }));
    if (!items.length) return '';
    const max = Math.max(1, ...items.map((m) => m.junk));
    return `<div class="jk-chart${many ? ' many' : ''}" role="img" aria-label="Junk per ${s.days.length ? 'day' : 'month'}">${items.map((m, i) => `
      <div class="jk-col" title="${esc(m.name)}: ${n(m.junk)} junk, ${n(m.failed)} with a faked sender">
        <div class="jk-stack"><span class="jk-all" style="height:${(100 * m.junk) / max}%"><span class="jk-failed" style="height:${m.junk ? (100 * m.failed) / m.junk : 0}%"></span></span></div>
        <span class="jk-label">${many && i % 5 ? '' : esc(m.name)}</span></div>`).join('')}</div>
      <p class="jk-legend"><span class="jk-key all"></span>Junk <span class="jk-key failed"></span>Faked sender (failed SPF and DKIM, or DMARC)</p>`;
  }

  function maybe(list, hidden = []) {
    if (!list.length && !hidden.length) return '';
    const hiddenRows = hidden.map((x) => `<li>${app.util.avatar({ name: x.name, email: x.email })}
        <span class="jk-who"><b>${esc(x.name || x.email)}</b><span class="faint">${esc(x.name ? x.email : '')}</span></span>
        <button class="btn btn-sm btn-ghost" data-jk-unhide="${esc(x.email)}" data-name="${esc(x.name || '')}">Show again</button></li>`).join('');
    const more = hidden.length ? `<details class="jk-hidden"><summary>${plural(hidden.length, 'sender', 'senders')} you marked as junk</summary>
        <ul class="jk-people">${hiddenRows}</ul></details>` : '';
    if (!list.length) return `<section class="jk-maybe jk-maybe-quiet">${more}</section>`;
    return `<section class="jk-maybe"><h2>${icon('alert')}Maybe not spam</h2>
      <p class="hint">These senders passed DKIM or DMARC, and you know them: you wrote to them, or have their mail outside Junk.</p>
      <ul class="jk-people">${list.map((x) => `<li>${app.util.avatar({ name: x.name, email: x.email })}
        <span class="jk-who"><b>${esc(x.name || x.email)}</b><span class="faint">${esc(x.name ? x.email : '')}${x.messages > 1 ? ` · ${plural(x.messages, 'message', 'messages')}` : ''}</span></span>
        <button class="btn btn-sm btn-ghost" data-jk-open="${esc(JSON.stringify(x.latest))}">Open</button>
        <button class="btn btn-sm btn-ghost" data-jk-hide="${esc(x.email)}" data-name="${esc(x.name || '')}" data-tip="Stop asking about this sender. The mail stays in Junk">${icon('junk')}It's junk</button>
        <button class="btn btn-sm" data-jk-notjunk="${esc(JSON.stringify(x.latest))}" data-email="${esc(x.email)}">${icon('inbox')}Not junk</button></li>`).join('')}</ul>${more}</section>`;
  }

  function sharePanel(s) {
    const q = `period=${encodeURIComponent(period)}`;
    return `<section class="jk-share"><h2>${icon('link')}Share this report</h2>
      <p class="hint">Shared copies leave out everything about you: your addresses and domains, names, subjects, and "Maybe not spam". Domains are written as <code>example[.]com</code> so nobody clicks them by accident.</p>
      <div class="jk-share-acts">
        <button class="btn btn-sm" data-jk="copy">${icon('text')}Copy as text</button>
        <a class="btn btn-sm btn-ghost" href="${P}/share?${q}&format=csv" download>${icon('download')}CSV</a>
        <a class="btn btn-sm btn-ghost" href="${P}/share?${q}&format=json" download>${icon('download')}JSON</a>
        <a class="btn btn-sm btn-ghost" href="${P}/share?${q}&format=txt" download data-tip="One spam link domain per line, for a DNS or proxy blocklist">${icon('download')}Blocklist</a>
        ${s.public_links ? `<button class="btn btn-sm btn-primary" data-jk="publish">${icon('link')}Make a public link</button>` : ''}
      </div><div class="jk-links"></div></section>`;
  }

  function drawLinks(box, links) {
    if (!box) return;
    box.innerHTML = links.length ? `<h3>Public links</h3><p class="hint">Anyone with a link sees the report as it was when you made it. Revoke a link to take it down.</p>
      <ul class="jk-linklist">${links.map((l) => `<li><span class="jk-who"><b>${esc(l.label)}</b><span class="faint">Made ${esc(new Date(l.created * 1000).toLocaleDateString())}</span></span>
        <button class="btn btn-sm btn-ghost" data-jk-copylink="${esc(l.token)}">${icon('link')}Copy link</button>
        <a class="btn btn-sm btn-ghost" href="${esc(publicUrl(l.token))}" target="_blank" rel="noopener">${icon('external')}View</a>
        <button class="btn btn-sm btn-ghost danger" data-jk-revoke="${esc(l.token)}">${icon('trash')}Revoke</button></li>`).join('')}</ul>` : '';
  }

  function draw(el, s) {
    const head = `<div class="jk-head"><div><div class="jk-kicker">${icon('junk')}Junk report</div><h1>What lands in your Junk</h1></div>
      <div class="jk-periods" role="group" aria-label="Period">${Object.entries(s.periods).map(([v, l]) => `<button class="filter" data-period="${v}" aria-pressed="${v === period}">${esc(l)}</button>`).join('')}</div></div>`;
    if (!s.started) {
      el.innerHTML = `<div class="reader-inner jk-page">${head}<div class="jk-empty">${icon('junk')}
        <p>See where the spam you get comes from: the sites its links point to, the domains it pretends to come from, and the servers that sent it. Spot good mail that ended up in Junk by mistake, and share what you find to help others block it.</p>
        <p class="faint">FukuMail reads your Junk folder in the background, without marking anything read or opening any link. The numbers stay after Junk is emptied. Nothing leaves your server unless you share it.</p>
        <button class="btn btn-primary" data-jk="scan">${icon('search')}Scan my Junk</button></div></div>`;
      return;
    }
    const p = s.progress;
    const pct = p.total ? Math.floor((100 * p.done) / p.total) : 100;
    const scanning = s.scanning ? `<div class="jk-progress"><div class="jk-progress-text">${icon('refresh')}Checking your Junk: ${n(p.done)} of ${n(p.total)} messages</div>
      <div class="jk-meter"><span style="width:${pct}%"></span></div></div>` : '';
    const noAuth = !s.auth_known ? '<p class="hint">Turn on the Sender trust plugin to see which senders were faked (SPF, DKIM and DMARC).</p>' : '';
    const noFolder = !s.junk_folder ? '<p class="hint">Your mail server has no folder marked as Junk, so there is nothing to read.</p>' : '';
    const body = !s.junk ? `<p class="faint">${s.scanning ? 'Numbers appear as messages are checked.' : 'No junk in this period.'}</p>` : `
      <div class="jk-cards">
        <div class="jk-card"><div class="jk-card-label">Junk messages</div><div class="jk-card-big">${n(s.junk)}</div><div class="jk-card-sub">${esc(s.label.toLowerCase())}</div></div>
        <div class="jk-card"><div class="jk-card-label">Faked sender</div><div class="jk-card-big">${s.reported ? `${s.spoofed_share}%` : '–'}</div><div class="jk-card-sub">${s.reported ? `${n(s.spoofed)} failed SPF and DKIM, or DMARC` : 'your server reported no checks'}</div></div>
        <div class="jk-card"><div class="jk-card-label">With links</div><div class="jk-card-big">${n(s.linked)}</div><div class="jk-card-sub">to ${plural(s.link_domains.length, 'domain', 'domains')}${s.link_domains.length >= 15 ? ' or more' : ''}</div></div>
        <div class="jk-card"><div class="jk-card-label">Sending servers</div><div class="jk-card-big">${n(s.relays.length)}${s.relays.length >= 15 ? '+' : ''}</div><div class="jk-card-sub">handed it to your mail server</div></div>
      </div>
      ${chart(s)}
      <div class="jk-grid">
        <section><h2>Where the links point</h2>${s.link_domains.length ? bars(s.link_domains, (d) => d.domain, (d) => (d.yours ? ' <span class="pill">yours</span>' : ''), 'link') + '<p class="hint">Read from the messages, never opened. Don\'t visit these.</p>' : '<p class="faint">No links.</p>'}</section>
        <section><h2>Sending domains</h2>${s.sender_domains.length ? bars(s.sender_domains, (d) => d.domain, (d) => (s.rules.includes(d.domain) ? ' <span class="pill ok">to Junk</span>' : '') + (d.failed ? ` <span class="pill warn" title="${n(d.failed)} failed SPF, DKIM or DMARC">${n(d.failed)} faked</span>` : ''), 'sender') + '<p class="hint">As the From address claims. Faked ones failed the checks.</p>' : '<p class="faint">None.</p>'}</section>
        <section class="jk-wide"><h2>Servers that delivered it</h2>${s.relays.length ? bars(s.relays, (x) => x.server, (x) => (x.ips.join() === x.server ? '' : ` <span class="faint">${esc(x.ips.join(', '))}</span>`)) + '<p class="hint">The last server outside your mail provider, by name when it had one.</p>' : '<p class="faint">None found in the headers.</p>'}</section>
        ${addresses(s)}
      </div>
      ${sharePanel(s)}`;
    el.innerHTML = `<div class="reader-inner jk-page">${head}${noFolder}${scanning}${maybe(s.maybe_not_spam, s.maybe_hidden || [])}${noAuth}${body}</div>`;
    if (s.junk) loadLinks(el);
  }

  async function loadLinks(el) {
    try { const r = await api(`${P}/shared`); drawLinks(el.querySelector('.jk-links'), r.links); } catch { /* the list is optional */ }
  }

  async function load(el) {
    clearTimeout(timer);
    let s;
    try { s = await api(`${P}/stats?period=${period}`); } catch (err) { el.innerHTML = `<div class="reader-inner jk-page"><p class="faint">${esc(err.message)}</p></div>`; return; }
    if (!el.isConnected) return;
    last = s;
    draw(el, s);
    // The numbers may be stale: reading them doesn't refresh (GET routes only read), so ask
    // for a scan with a POST, once until it finishes.
    if (s.refreshing) {
      if (!kicked) { kicked = true; api(`${P}/scan`, { method: 'POST' }).catch(() => { kicked = false; }); }
    } else {
      kicked = false;
    }
    if (s.scanning || s.refreshing) timer = setTimeout(() => { if (el.isConnected && el.querySelector('.jk-page')) load(el); }, 4000);
  }

  // The clipboard API needs a secure page (https or localhost); elsewhere, the older way.
  async function copy(text, done) {
    try {
      if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
      else {
        const ta = Object.assign(document.createElement('textarea'), { value: text, readOnly: true });
        ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0';
        document.body.append(ta);
        ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        if (!ok) throw new Error('copy refused');
      }
      toast(done);
    } catch {
      window.prompt('Copy this:', text);
    }
  }

  async function rule(el, domain, on) {
    try {
      if (on) await api(`${P}/rule`, { method: 'POST', body: { domain } });
      else await api(`${P}/rule/${encodeURIComponent(domain)}`, { method: 'DELETE' });
    } catch (err) { toast(err.message, { error: true }); return; }
    toast(on ? `Mail from ${domain} now goes straight to Junk` : `Mail from ${domain} is filtered as before`,
      on ? { action: 'Undo', onAction: () => rule(el, domain, false) } : {});
    load(el);
  }

  function domainMenu(el, btn) {
    const domain = btn.dataset.jkDomain;
    const items = [{ label: 'Copy the domain', icon: 'text', onClick: () => copy(domain, 'Copied') }];
    if (btn.dataset.kind === 'sender') {
      const on = last?.rules.includes(domain);
      if (on) items.push({ label: 'Stop sending its mail to Junk', icon: 'undo', onClick: () => rule(el, domain, false) });
      else if (Number(btn.dataset.verified)) {
        items.push({ label: `Always send mail from ${domain} to Junk`, icon: 'junk', onClick: () => {
          if (window.confirm(`Add a filter on your mail server that sends all mail from ${domain} to Junk? You can remove it here or in Settings → Filters.`)) rule(el, domain, true);
        } });
      } else items.push({ label: 'Spammers only pretend to be this domain', icon: 'info', onClick: () => toast(`Its spam failed the checks, so a filter would send ${domain}'s real mail to Junk too`) });
    }
    app.menu(btn, items);
  }

  async function click(e, el) {
    const t = e.target;
    const more = t.closest('[data-jk-domain]');
    if (more) { domainMenu(el, more); return; }
    const per = t.closest('[data-period]');
    if (per) { period = per.dataset.period; load(el); return; }
    const open = t.closest('[data-jk-open]');
    if (open) { app.openMessage(JSON.parse(open.dataset.jkOpen)); return; }
    const hd = t.closest('[data-jk-hide], [data-jk-unhide]');
    if (hd) {
      const hide = !!hd.dataset.jkHide;
      const email = hd.dataset.jkHide || hd.dataset.jkUnhide;
      const name = hd.dataset.name || '';
      const set = async (on) => {
        await api(`${P}/hide`, { method: 'POST', body: { email, name, hide: on } });
        load(el);
      };
      try {
        await set(hide);
        toast(hide ? `${name || email} won't be suggested again. The mail stays in Junk` : `${name || email} can be suggested again`,
          { action: 'Undo', timeout: 6000, onAction: () => set(!hide).catch((err) => toast(err.message, { error: true })) });
      } catch (err) { toast(err.message, { error: true }); }
      return;
    }
    const nj = t.closest('[data-jk-notjunk]');
    if (nj) {
      const m = JSON.parse(nj.dataset.jkNotjunk);
      try {
        await api(`${P}/notjunk`, { method: 'POST', body: m });
        toast(`Moved ${nj.dataset.email}'s message to your Inbox`);
      } catch (err) { toast(err.message, { error: true }); }
      load(el);
      return;
    }
    const cl = t.closest('[data-jk-copylink]');
    if (cl) { copy(publicUrl(cl.dataset.jkCopylink), 'Link copied'); return; }
    const rv = t.closest('[data-jk-revoke]');
    if (rv) {
      if (!window.confirm('Revoke this link? Anyone who has it will no longer see the report.')) return;
      try { const r = await api(`${P}/shared/${encodeURIComponent(rv.dataset.jkRevoke)}`, { method: 'DELETE' }); drawLinks(el.querySelector('.jk-links'), r.links); toast('Link revoked'); } catch (err) { toast(err.message, { error: true }); }
      return;
    }
    const act = t.closest('[data-jk]')?.dataset.jk;
    if (act === 'copy') {
      try { copy(await api(`${P}/share?period=${period}&format=md`), 'Report copied, ready to paste'); } catch (err) { toast(err.message, { error: true }); }
    } else if (act === 'publish') {
      if (!window.confirm('Make a public link to this report? Anyone with the link can see it (nothing about you is in it). You can revoke it any time.')) return;
      try {
        const r = await api(`${P}/shared`, { method: 'POST', body: { period } });
        drawLinks(el.querySelector('.jk-links'), r.links);
        copy(publicUrl(r.token), 'Public link made and copied');
      } catch (err) { toast(err.message, { error: true }); }
    } else if (act === 'scan') {
      try {
        await api(`${P}/scan`, { method: 'POST' });
        toast('Checking your Junk in the background. You can leave this page.');
      } catch (err) { toast(err.message, { error: true }); }
      load(el);
    }
  }

  function render(el) {
    el.innerHTML = '<div class="reader-inner jk-page"><div class="spinner"></div></div>';
    el.onclick = (e) => click(e, el);
    load(el);
  }

  app.addView({ id: 'junk-stats', label: 'Junk report', icon: 'junk', after: 'tracker-stats', render });
});
