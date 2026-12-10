// The /step page while two-step sign-in is required and not set up yet: add FukuMail to an
// authenticator app (a QR code on a computer, the key to copy on a phone), check one code,
// then save the recovery codes. FukuMail opens only after that.
import { api } from '/static/js/api.js';
import { icon } from '/static/js/icons.js';
import { esc } from '/static/js/util.js';

const P = '/api/plugins/totp';
const box = document.getElementById('step');
// A phone can't scan its own screen: it gets the key to copy (Bitwarden, Aegis…) instead.
const phone = matchMedia('(max-width: 760px), (hover: none) and (pointer: coarse)').matches;

const say = (text) => {
  const m = box.querySelector('.tg-msg');
  m.textContent = text;
  m.hidden = !text;
};

async function copy(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
    const was = btn.innerHTML;
    btn.innerHTML = `${icon('check')}Copied`;
    setTimeout(() => { btn.innerHTML = was; }, 1600);
  } catch { say('Copying didn’t work here. Select the text and copy it by hand.'); }
}

function keyHtml(secret, uri) {
  return `<p>In your authenticator app, add an account with this setup key (time-based):</p>
    <div class="code tg-key">${esc(secret)}</div>
    <div class="tg-row"><button type="button" class="btn btn-sm" data-tg="copy-key">${icon('clip')}Copy the key</button>
      <a class="btn btn-sm" href="${esc(uri)}">${icon('external')}Open in the app</a></div>`;
}

async function start() {
  let s;
  try { s = await api(`${P}/status`); } catch (e) { box.innerHTML = `<p class="tg-msg">${esc(e.message)}</p>`; return; }
  if (s.enabled) { location.href = '/'; return; }
  let setup;
  try { setup = await api(`${P}/setup`, { method: 'POST' }); } catch (e) { box.innerHTML = `<p class="tg-msg">${esc(e.message)}</p>`; return; }
  const { secret, uri, qr } = setup;
  const first = phone ? keyHtml(secret, uri)
    : `<p>Scan this QR code with your authenticator app.</p>
      <img class="tg-qr" src="${esc(qr)}" alt="QR code to add FukuMail to your authenticator app" width="220" height="220">
      <details class="tg-alt"><summary>Can’t scan it? Enter a key instead</summary>${keyHtml(secret, uri)}</details>`;
  box.innerHTML = `<h1 class="tg-title">Set up two-step sign-in</h1>
    <p class="muted">Your administrator asks everyone to use a code from an authenticator app (Bitwarden, Aegis, 2FAS, 1Password…) after their password. It takes a minute, once.</p>
    <ol class="tg-steps">
      <li>${first}</li>
      <li><p>Enter the 6-digit code the app shows for FukuMail:</p>
        <form class="tg-form">
          <label class="tg-field">Code from the app<input class="input" name="code" inputmode="numeric" autocomplete="one-time-code" spellcheck="false" maxlength="8" required></label>
          ${s.password_needed ? '<label class="tg-field">Your mail password<input class="input" name="password" type="password" autocomplete="current-password" required></label>' : ''}
          <button class="btn btn-primary">Check the code</button>
        </form></li>
    </ol>
    <p class="tg-msg" role="alert" hidden></p>`;
  box.querySelectorAll('[data-tg="copy-key"]').forEach((b) => { b.onclick = () => copy(secret.replace(/\s+/g, ''), b); });
  const form = box.querySelector('form');
  if (!phone) form.code.focus();
  form.onsubmit = async (e) => {
    e.preventDefault();
    const btn = form.querySelector('button');
    btn.disabled = true;
    say('');
    try {
      const body = { code: form.code.value.trim() };
      if (form.password) body.password = form.password.value;
      const res = await api(`${P}/enable`, { method: 'POST', body });
      done(res.recovery_codes);
    } catch (err) {
      btn.disabled = false;
      say(err.message);
      form.code.select();
    }
  };
}

// It works: the recovery codes, once, and FukuMail opens when they're saved.
function done(codes) {
  const text = `FukuMail recovery codes (each works once)\n\n${codes.join('\n')}\n`;
  box.innerHTML = `<h1 class="tg-title">${icon('shieldcheck')}It works</h1>
    <p>Two-step sign-in is on. Signing in now asks for a code from your app after your password.</p>
    <div class="tg-codes"><p><strong>Save these recovery codes.</strong> Each one signs you in once if you lose your phone. They won’t be shown again.</p>
      <ol class="tg-list">${codes.map((c) => `<li><code>${esc(c)}</code></li>`).join('')}</ol>
      <div class="tg-row"><button type="button" class="btn btn-sm" data-tg="copy-codes">${icon('clip')}Copy</button>
        <button type="button" class="btn btn-sm" data-tg="download">${icon('download')}Download</button></div></div>
    <label class="tg-saved"><input type="checkbox"> I’ve saved my recovery codes</label>
    <button class="btn btn-primary btn-block" data-tg="go" disabled>Continue to FukuMail</button>
    <p class="tg-msg" role="alert" hidden></p>`;
  box.querySelector('[data-tg="copy-codes"]').onclick = (e) => copy(text, e.currentTarget);
  box.querySelector('[data-tg="download"]').onclick = () => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
    a.download = 'fukumail-recovery-codes.txt';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  const go = box.querySelector('[data-tg="go"]');
  box.querySelector('.tg-saved input').onchange = (e) => { go.disabled = !e.target.checked; };
  go.onclick = () => { location.href = '/'; };
}

start();
