// Compact & full headers. Modes: compact (one line), normal, full (every recipient + raw headers).
FukuMail.plugin('headers-view', (app, settings) => {
  const { esc, icon } = app;
  const MODES = ['compact', 'normal', 'full'];
  const NAMES = { compact: 'Compact header', normal: 'Normal header', full: 'Full header' };
  const ICONS = { compact: 'minus', normal: 'list', full: 'code' };
  let override = null;  // per-message switch, reset when another message opens

  const chosen = () => app.prefs.plugin_prefs?.['headers-view']?.mode || settings.default_mode || 'normal';
  const mode = () => override || chosen();

  function apply(el, msg) {
    const m = mode();
    el.classList.remove('hv-compact', 'hv-normal', 'hv-full');
    el.classList.add(`hv-${m}`);
    const details = el.querySelector('#details');
    if (details) details.hidden = m !== 'full';
    el.querySelector('.hv-raw')?.remove();
    if (m === 'full') {
      const headers = msg.plugins?.['headers-view']?.headers || [];
      if (headers.length) {
        details.insertAdjacentHTML('afterend', `<details class="hv-raw"><summary>${icon('code')}All ${headers.length} headers</summary>
          <table>${headers.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join('')}</table></details>`);
      }
    }
    const btn = document.querySelector('[data-reader-action="hv-toggle"]');
    if (btn) {
      btn.innerHTML = icon(ICONS[m]);
      btn.setAttribute('aria-label', `${NAMES[m]}: click for ${NAMES[MODES[(MODES.indexOf(m) + 1) % 3]].toLowerCase()}`);
      btn.dataset.tip = btn.getAttribute('aria-label');
    }
  }

  app.on('message', ({ msg, el }) => { override = null; apply(el, msg); });

  app.addReaderAction({
    id: 'hv-toggle', label: 'Header: compact / normal / full', icon: 'list',
    onClick: (msg) => {
      override = MODES[(MODES.indexOf(mode()) + 1) % 3];
      const el = document.querySelector('#reader-scroll .reader-inner');
      if (el && msg) apply(el, msg);
    },
  });

  app.addSettingsTab({
    id: 'headers-view', label: 'Headers', icon: 'list',
    render(el) {
      el.insertAdjacentHTML('beforeend', `<h3>Message header</h3>
        <p class="muted">How much of the sender, recipients and dates to show above a message. The header button in the toolbar switches one message.</p>
        <div class="setting"><div class="text"><div>Show</div></div><div class="segmented" role="group">
        ${MODES.map((m) => `<button type="button" data-hv="${m}" aria-pressed="${chosen() === m}">${esc(m[0].toUpperCase() + m.slice(1))}</button>`).join('')}</div></div>`);
      el.addEventListener('click', (e) => {
        const b = e.target.closest('[data-hv]');
        if (!b) return;
        const pp = { ...(app.prefs.plugin_prefs || {}) };
        pp['headers-view'] = { ...(pp['headers-view'] || {}), mode: b.dataset.hv };
        app.setPref('plugin_prefs', pp);
        el.querySelectorAll('[data-hv]').forEach((x) => x.setAttribute('aria-pressed', x === b));
      });
    },
  });
});
