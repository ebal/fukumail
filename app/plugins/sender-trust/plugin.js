// Sender trust: a pill next to the sender, coloured by score (green → amber → red), with
// the SPF / DKIM / DMARC results and the sender domain's grade in a popover.
FukuMail.plugin('sender-trust', (app) => {
  const { esc, icon } = app;
  let pop = null;
  const close = () => { pop?.remove(); pop = null; };
  document.addEventListener('pointerdown', (e) => { if (pop && !pop.contains(e.target) && !e.target.closest('.trust-pill')) close(); });

  const RESULT_LEVEL = { pass: 'a', bestguesspass: 'b', neutral: 'c', none: 'c', softfail: 'd', fail: 'e', hardfail: 'e', permerror: 'e', temperror: 'd' };
  const label = (r) => (r ? r.replace(/^./, (c) => c.toUpperCase()) : 'Not checked');
  const levelOf = (score) => (score == null ? 'none' : score >= 90 ? 'a' : score >= 75 ? 'b' : score >= 55 ? 'c' : score >= 35 ? 'd' : 'e');
  const WORD = { a: 'Excellent', b: 'Good', c: 'Fair', d: 'Weak', e: 'Poor', none: 'Unknown' };

  const meter = (title, score, sub) => {
    const lvl = levelOf(score);
    return `<div class="trust-meter lvl-${lvl}">
      <div class="trust-meter-head"><span>${esc(title)}</span><strong>${score == null ? '—' : `${score}%`}</strong><span class="trust-word">${WORD[lvl]}</span></div>
      <div class="trust-bar"><span style="width:${score ?? 0}%"></span></div>
      ${sub ? `<div class="hint">${sub}</div>` : ''}</div>`;
  };

  app.on('message', ({ msg, extra }) => {
    close();
    const d = msg.plugins?.['sender-trust'];
    if (!d || !extra) return;
    const a = d.auth || {};
    const score = d.auth_score ?? null;
    const lvl = d.auth_level || levelOf(score);
    const failed = ['spf', 'dkim', 'dmarc'].some((k) => RESULT_LEVEL[a[k]] === 'e');
    const text = failed ? 'Failed checks' : score == null ? 'Unverified' : score >= 70 ? 'Verified' : 'Partly verified';
    const grade = d.domain?.grade;
    extra.innerHTML = `<button class="pill trust-pill lvl-${failed ? 'e' : lvl}" aria-label="Sender checks: ${esc(text)}${score != null ? `, ${score}%` : ''}">
      ${icon(score >= 70 && !failed ? 'shieldcheck' : failed ? 'alert' : 'shield')}${esc(text)}${score != null ? ` · ${score}%` : ''}${grade ? `<span class="trust-grade lvl-${d.domain.level || levelOf(d.domain.score)}">${esc(grade)}</span>` : ''}</button>`;
    extra.querySelector('button').onclick = (e) => {
      if (pop) return close();
      pop = document.createElement('div');
      pop.className = 'popover trust-pop';
      const dom = d.domain;
      pop.innerHTML = `<div class="trust-title">Was this really sent by ${esc(msg.from?.email || 'them')}?</div>
        ${meter('This message', score, 'How well it proved where it came from: SPF 30, DKIM 30, DMARC 40.')}
        <div class="trust-results">
          ${['spf', 'dkim', 'dmarc'].map((k) => `<span class="faint">${k.toUpperCase()}</span><span class="pill lvl-${RESULT_LEVEL[a[k]] || 'none'}">${esc(label(a[k]))}</span>`).join('')}
        </div>
        <p class="hint">As checked by your mail server when the message arrived.</p>
        ${dom ? `<div class="trust-domain">
            <div class="trust-grade big lvl-${dom.level || levelOf(dom.score)}">${esc(dom.grade)}</div>
            <div class="grow">${meter(dom.name, dom.score, 'The sender domain’s mail set-up, from its public DNS.')}</div></div>
          ${dom.checks.map((c) => `<div class="trust-check"><span class="pill lvl-${c.ok ? 'a' : c.partial ? 'c' : 'e'}">${icon(c.ok ? 'check' : c.partial ? 'minus' : 'x')}</span>${esc(c.label)}<span class="faint">${c.points}</span></div>`).join('')}`
        : d.dns_silent ? '<p class="hint">The sender domain’s DNS doesn’t answer right now, so there is no grade.</p>'
        : '<p class="hint">Turn on DNS checks in the admin area to grade the sender’s domain too.</p>'}`;
      document.body.append(pop);
      const r = e.currentTarget.getBoundingClientRect();
      pop.style.top = `${Math.max(8, Math.min(r.bottom + 8, innerHeight - pop.offsetHeight - 8))}px`;
      pop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - pop.offsetWidth - 8))}px`;
    };
  });
});
