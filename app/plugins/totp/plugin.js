// Two-step sign-in: Settings → Two-step sign-in turns on a code from an authenticator app
// (a QR code on a computer, the key on a phone), shows the recovery codes once, makes new
// ones, or turns it off (each with a code). When the admin requires it, setup happens on the
// /step page instead (gate.js) and it can't be turned off here.
FukuMail.plugin('totp', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/totp';
  // A phone can't scan its own screen: it gets the key to copy instead of the QR code.
  const phone = () => matchMedia('(max-width: 760px), (hover: none) and (pointer: coarse)').matches;

  const codesHtml = (codes) => `<div class="tp-codes"><p><strong>Save these recovery codes now.</strong> Each one signs you in once if you lose your phone. They won't be shown again.</p>
    <ol class="tp-list">${codes.map((c) => `<li><code>${esc(c)}</code></li>`).join('')}</ol>
    <div class="row"><button class="btn btn-sm" data-tp="copy">${icon('clip')}Copy</button><button class="btn btn-sm" data-tp="download">${icon('download')}Download</button></div></div>`;

  function wireCodes(box, codes) {
    const text = `FukuMail recovery codes (each works once)\n\n${codes.join('\n')}\n`;
    box.querySelector('[data-tp="copy"]').onclick = () => navigator.clipboard?.writeText(text).then(() => toast('Copied')).catch(() => toast('Copy them by hand', { error: true }));
    box.querySelector('[data-tp="download"]').onclick = () => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
      a.download = 'fukumail-recovery-codes.txt';
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
  }

  const codeField = (label = 'Code from the app') => `<label class="tp-field">${label}<input class="input" name="code" autocomplete="one-time-code" spellcheck="false" maxlength="20" required></label>`;
  // Turning it on or off also asks for the mail password, so a borrowed session can't
  // (not right after signing in, when it was just typed).
  let needPassword = true;
  const passwordField = () => (needPassword ? '<label class="tp-field">Your mail password<input class="input" name="password" type="password" autocomplete="current-password" required></label>' : '');

  async function render(el) {
    el.insertAdjacentHTML('beforeend', '<h3>Two-step sign-in</h3><div class="tp"><div class="spinner"></div></div>');
    const box = el.querySelector('.tp');
    const draw = async () => {
      let s;
      try { s = await api(`${P}/status`); } catch (e) { box.innerHTML = `<p class="faint">${esc(e.message)}</p>`; return; }
      needPassword = s.password_needed !== false;
      if (s.enabled) {
        box.innerHTML = `<p class="tp-on">${icon('shieldcheck')}<span><strong>On.</strong> Signing in asks for a code from your authenticator app after your password.</span></p>
          <p class="muted">${s.recovery_left} of 10 recovery codes left.${s.recovery_left < 4 ? ' Make new ones soon.' : ''}</p>
          <form class="tp-form" data-tp="recovery">${codeField()}<button class="btn">${icon('refresh')}New recovery codes</button></form>
          ${s.required ? `<p class="hint">${icon('info')} Your administrator requires two-step sign-in. If you lose your phone and your recovery codes, ask them to reset it.</p>`
    : `<form class="tp-form" data-tp="disable">${codeField('Code from the app, or a recovery code')}${passwordField()}<button class="btn btn-danger">Turn off</button></form>`}
          <div class="tp-out"></div>`;
      } else {
        box.innerHTML = `<p class="muted">Add a second step to signing in: after your password, a 6-digit code from an authenticator app on your phone (Aegis, 2FAS, Google Authenticator, 1Password…). Someone who learns your password still can't open FukuMail.</p>
          <p class="hint">${icon('info')} Your mail password still works in other mail apps. Ask your mail provider about two-step sign-in for those.</p>
          <button class="btn btn-primary" data-tp="setup">${icon('shieldcheck')}Turn on</button><div class="tp-out"></div>`;
      }
    };
    box.onclick = async (e) => {
      const b = e.target.closest('[data-tp="setup"]');
      if (!b) return;
      try {
        const { secret, uri, qr } = await api(`${P}/setup`, { method: 'POST' });
        const key = `In your authenticator app, add an account with this setup key (time-based):<div class="code tp-secret">${esc(secret)}</div>
            <a class="btn btn-sm" href="${esc(uri)}">${icon('external')}Open in the app on this device</a>`;
        box.innerHTML = `<ol class="tp-steps">
          <li>${phone() ? key : `Scan this QR code with your authenticator app:<img class="tp-qr" src="${esc(qr)}" alt="QR code to add FukuMail to your authenticator app" width="200" height="200">
            <details class="tp-alt"><summary>Can’t scan it? Enter a key instead</summary>${key}</details>`}</li>
          <li>Enter the code the app shows for FukuMail:<form class="tp-form" data-tp="enable">${codeField()}${passwordField()}<button class="btn btn-primary">Turn on</button></form></li></ol>
          <button class="btn btn-ghost btn-sm" data-tp="cancel">Cancel</button><div class="tp-out"></div>`;
        box.querySelector('[data-tp="cancel"]').onclick = draw;
        box.querySelector('[name="code"]').focus();
      } catch (err) { toast(err.message, { error: true }); }
    };
    box.onsubmit = async (e) => {
      e.preventDefault();
      const f = e.target;
      const act = f.dataset.tp;
      const code = f.code.value.trim();
      const body = { code };
      if (f.password) body.password = f.password.value;
      if (act === 'disable' && !confirm('Turn off two-step sign-in? Signing in will need only your password.')) return;
      const btn = f.querySelector('button');
      btn.disabled = true;
      try {
        const res = await api(`${P}/${act === 'recovery' ? 'recovery-codes' : act}`, { method: 'POST', body });
        if (act === 'disable') { toast('Two-step sign-in is off'); return draw(); }
        await draw();
        const out = box.querySelector('.tp-out');
        out.innerHTML = codesHtml(res.recovery_codes)
          + (res.api_tokens ? `<p class="hint tp-tokens">${icon('info')}<span>You have ${Number(res.api_tokens)} API ${res.api_tokens === 1 ? 'token' : 'tokens'}. They don't sign in, so they still work. Remove any you don't recognise in Settings → API &amp; agents.</span></p>` : '');
        wireCodes(out, res.recovery_codes);
        if (act === 'enable') toast(res.sessions_ended ? 'Two-step sign-in is on. Your other devices were signed out.' : 'Two-step sign-in is on');
        out.scrollIntoView({ block: 'nearest' });
      } catch (err) {
        btn.disabled = false;
        toast(err.message, { error: true });
        f.code.select();
      }
    };
    await draw();
  }

  app.addSettingsTab({ id: 'totp', label: 'Two-step sign-in', icon: 'shieldcheck', render });
});
