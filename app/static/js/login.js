import { api } from './api.js';
import { $, esc } from './util.js';

const msg = (html, cls = 'error') => { $('#msg').innerHTML = html ? `<div class="${cls}">${html}</div>` : ''; };

(async () => {
  try {
    const cfg = await api('/api/public-config');
    $('#ver').textContent = `${cfg.name} ${cfg.version}`;
    if (cfg.login_domain) $('#email').placeholder = `you or you@${cfg.login_domain}`;
    if (cfg.allow_custom_servers) $('#advanced').hidden = false;
    if (!cfg.configured && !cfg.allow_custom_servers) {
      msg('No mail server is set up yet. The administrator can finish setup in the <a href="/admin">admin area</a>.', 'notice');
    }
  } catch { /* offline */ }
})();

$('#same-pw').onchange = () => {
  $('#smtp-pw-field').hidden = $('#same-pw').checked;
  $('#smtp-password').required = !$('#same-pw').checked;
  if (!$('#same-pw').checked) $('#smtp-password').focus();
};

$('#protocol').onchange = () => { $('#in-port').placeholder = $('#protocol').value === 'pop3' ? '995' : '993'; };

$('#form').onsubmit = async (e) => {
  e.preventDefault();
  const btn = $('#submit');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>';
  msg('');
  const body = { email: $('#email').value, password: $('#password').value };
  // Ticked (the usual case) leaves the stored choice alone: a sending password set
  // earlier in Settings stays.
  if (!$('#same-pw').checked && $('#smtp-password').value) body.smtp_password = $('#smtp-password').value;
  if (!$('#advanced').hidden && $('#in-host').value) {
    const proto = $('#protocol').value;
    body.protocol = proto;
    body.incoming = { host: $('#in-host').value.trim(), port: Number($('#in-port').value) || (proto === 'pop3' ? 995 : 993), security: $('#in-sec').value };
    if ($('#out-host').value) body.smtp = { host: $('#out-host').value.trim(), port: Number($('#out-port').value) || 587, security: $('#out-sec').value };
  }
  try {
    await api('/api/login', { method: 'POST', body });
    location.href = '/';
  } catch (err) {
    msg(esc(err.message));
    btn.disabled = false;
    btn.textContent = 'Sign in';
    $('#password').select();
  }
};
