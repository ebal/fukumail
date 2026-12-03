// Admin interface: guided setup, mail servers, plugins, users.
import { api } from './api.js';
import { icon, injectSprite } from './icons.js';
import { $, $$, esc, toast, hashIndex, shortDate, fileSize, installTooltips } from './util.js';

injectSprite();
installTooltips();
const root = $('#root');
let cfg = null;      // { effective, file, overrides, ... }
let current = 'overview';

const get = (obj, path) => path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
const setDeep = (obj, path, value) => {
  const keys = path.split('.');
  let o = obj;
  keys.slice(0, -1).forEach((k) => { o = o[k] ||= {}; });
  o[keys.at(-1)] = value;
  return obj;
};

const PAGES = [
  { id: 'overview', label: 'Overview', icon: 'grid' },
  { id: 'mail', label: 'Mail servers', icon: 'server' },
  { id: 'general', label: 'General', icon: 'settings' },
  { id: 'plugins', label: 'Plugins', icon: 'box' },
  { id: 'api', label: 'API & MCP', icon: 'zap' },
  { id: 'users', label: 'Users', icon: 'users' },
  { id: 'config', label: 'Configuration file', icon: 'code' },
];

/* ---------- form fields ---------- */
function field(f) {
  const val = get(cfg.effective, f.key);
  const overridden = get(cfg.overrides, f.key) !== undefined;
  const badge = overridden ? '<span class="override" title="Changed here; differs from config.yaml">changed</span>' : '';
  const id = 'f-' + f.key.replace(/\W/g, '-');
  if (f.type === 'bool') {
    return `<div class="field" style="flex-direction:row"><label class="switch"><input type="checkbox" id="${id}" data-key="${f.key}" data-type="bool" ${val ? 'checked' : ''}><span class="track"></span><span>${esc(f.label)}${badge}</span></label>${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}</div>`;
  }
  let control;
  if (f.type === 'select') {
    control = `<select class="select" id="${id}" data-key="${f.key}">${f.options.map(([v, l]) => `<option value="${esc(v)}" ${String(val) === String(v) ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  } else if (f.type === 'list') {
    control = `<textarea class="textarea" id="${id}" data-key="${f.key}" data-type="list" rows="3" placeholder="One per line">${esc((val || []).join('\n'))}</textarea>`;
  } else {
    control = `<input class="input" id="${id}" data-key="${f.key}" ${f.type === 'number' ? 'type="number" data-type="number"' : ''} ${f.type === 'password' ? 'type="password"' : ''} value="${esc(val ?? '')}" placeholder="${esc(f.placeholder || '')}">`;
  }
  return `<div class="field"><label for="${id}">${esc(f.label)}${badge}</label>${control}${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}</div>`;
}

function readForm(form) {
  const patch = {};
  for (const inp of $$('[data-key]', form)) {
    let v = inp.value;
    if (inp.dataset.type === 'bool') v = inp.checked;
    else if (inp.dataset.type === 'number') v = Number(v);
    else if (inp.dataset.type === 'list') v = v.split('\n').map((s) => s.trim()).filter(Boolean);
    setDeep(patch, inp.dataset.key, v);
  }
  return patch;
}

function section({ title, desc, iconName, fields, extra = '', id, resetSection }) {
  return `<form class="card section" data-section="${id || ''}">
    <h2>${iconName ? icon(iconName) : ''}${esc(title)}</h2>${desc ? `<p class="desc">${desc}</p>` : ''}
    ${fields.map((row) => Array.isArray(row) ? `<div class="grid-3">${row.map(field).join('')}</div>` : field(row)).join('')}
    ${extra}
    <div class="actions"><span class="note"></span>${resetSection ? `<button type="button" class="btn btn-ghost btn-sm" data-reset="${resetSection}">Reset to config.yaml</button>` : ''}<button class="btn btn-primary">Save</button></div>
  </form>`;
}

const SEC = [['ssl', 'SSL/TLS'], ['starttls', 'STARTTLS'], ['none', 'None (unencrypted)']];

/* ---------- pages ---------- */
async function pageOverview() {
  const o = await api('/api/admin/overview');
  const done = o.checklist.filter((c) => c.done).length;
  return `<h1>Welcome</h1><p class="lead">Halcyon ${esc(o.version)}. ${done === o.checklist.length ? 'Everything is set up.' : 'A few steps and your mail is ready.'}</p>
    ${o.config_error ? `<div class="banner" style="background:var(--warn-soft);color:var(--warn)">${icon('info')}<span class="text">${esc(o.config_error)}</span></div>` : ''}
    <div class="stats">
      <div class="stat"><div class="n">${o.users}</div><div class="l">people signed in</div></div>
      <div class="stat"><div class="n">${o.cached_messages.toLocaleString()}</div><div class="l">messages indexed</div></div>
      <div class="stat"><div class="n">${o.plugins_enabled}/${o.plugins_total}</div><div class="l">plugins on</div></div>
      <div class="stat"><div class="n">${fileSize(o.db_bytes)}</div><div class="l">database</div></div>
    </div>
    <div class="card section"><h2>${icon('check')}Setup checklist</h2><p class="desc">Work down the list; each step links to where you do it.</p>
      ${o.checklist.map((c) => `<div class="check"><span class="mark ${c.done ? 'done' : 'todo'}">${icon(c.done ? 'check' : 'minus')}</span><span style="flex:1">${esc(c.label)}</span>
        ${c.done ? '' : `<button class="btn btn-sm" data-go="${{ server: 'mail', smtp: 'mail', tls: 'mail', https: 'general', user: 'overview' }[c.id]}">${c.id === 'user' ? 'Open the app' : 'Set up'}</button>`}</div>`).join('')}
    </div>
    <div class="card section"><h2>${icon('book')}Quick guide</h2>
      <ol class="muted" style="padding-left:1.2rem;line-height:1.9;margin:0">
        <li>Under <b>Mail servers</b>, enter your IMAP (or POP3) and SMTP servers and press <b>Test</b>.</li>
        <li>Open <a href="/">the app</a> and sign in with your normal email address and password.</li>
        <li>Pick the <b>Plugins</b> you want (image blocking, shortcuts, sender trust…).</li>
        <li>Put Halcyon behind HTTPS (Caddy, Traefik…) and set the <b>Public URL</b> under General, which turns on offline mode.</li>
        <li>Optional: create an API token in the app (Settings → API &amp; agents) to connect an AI agent over MCP.</li>
      </ol></div>`;
}

function pageMail() {
  const test = (kind) => `<div class="row"><button type="button" class="btn btn-sm" data-test="${kind}">${icon('zap')}Test ${kind.toUpperCase()} connection</button><span class="test-result" data-result="${kind}"></span></div>`;
  return `<h1>Mail servers</h1><p class="lead">People sign in with their own email address and password; Halcyon checks them against these servers.</p>
    ${section({ id: 'mail', title: 'Incoming mail: IMAP', iconName: 'inbox', desc: 'Recommended: folders, flags and search stay on the server and sync across devices.',
      fields: [{ key: 'mail.imap.enabled', label: 'Use IMAP', type: 'bool' },
        [{ key: 'mail.imap.host', label: 'Server', placeholder: 'imap.example.com' }, { key: 'mail.imap.port', label: 'Port', type: 'number' }, { key: 'mail.imap.security', label: 'Security', type: 'select', options: SEC }]],
      extra: test('imap') })}
    ${section({ id: 'mail', title: 'Incoming mail: POP3', iconName: 'download', desc: 'Only if your provider has no IMAP. Mail is downloaded and folders are kept by Halcyon.',
      fields: [{ key: 'mail.pop3.enabled', label: 'Use POP3 (when IMAP is off or has no server)', type: 'bool' },
        [{ key: 'mail.pop3.host', label: 'Server', placeholder: 'pop.example.com' }, { key: 'mail.pop3.port', label: 'Port', type: 'number' }, { key: 'mail.pop3.security', label: 'Security', type: 'select', options: SEC }],
        { key: 'mail.pop3.leave_on_server', label: 'Leave a copy on the server', type: 'bool' }],
      extra: test('pop3') })}
    ${section({ id: 'mail', title: 'Outgoing mail: SMTP', iconName: 'send', desc: 'Port 587 with STARTTLS, or 465 with SSL/TLS, are the usual choices.',
      fields: [[{ key: 'mail.smtp.host', label: 'Server', placeholder: 'smtp.example.com' }, { key: 'mail.smtp.port', label: 'Port', type: 'number' }, { key: 'mail.smtp.security', label: 'Security', type: 'select', options: SEC.map(([v, l]) => [v, l]) }],
        { key: 'mail.smtp.auth', label: 'Sign in to SMTP with the same address and password', type: 'bool' }],
      extra: test('smtp') })}
    ${section({ id: 'mail', title: 'Sign-in', iconName: 'lock', resetSection: 'mail',
      fields: [
        { key: 'mail.login_domain', label: 'Default domain', placeholder: 'example.com', hint: 'Lets people type just their name instead of the full address.' },
        { key: 'mail.username_format', label: 'Server username', type: 'select', options: [['email', 'Full email address'], ['localpart', 'Only the part before @'], ['as_typed', 'Exactly what was typed']] },
        { key: 'mail.tls_verify', label: 'Verify TLS certificates', type: 'bool', hint: 'Turn off only for a server with a self-signed certificate on your own network.' },
        { key: 'mail.allow_custom_servers', label: 'Let people enter their own servers at sign-in', type: 'bool', hint: 'Makes Halcyon usable with any provider. Leave off for a private server.' },
        { key: 'mail.save_sent', label: 'Save a copy of sent mail in the Sent folder', type: 'bool', hint: 'Turn off for providers that do this themselves (e.g. Gmail).' },
      ] })}
    ${section({ id: 'identities', title: 'Sending as other addresses', iconName: 'users', resetSection: 'mail',
      desc: 'People can add extra “From” addresses (aliases) in Settings → Writing. Your SMTP server still decides what it accepts.',
      fields: [
        { key: 'mail.identities.enabled', label: 'Allow extra From addresses', type: 'bool' },
        { key: 'mail.identities.allowed_domains', label: 'Only these domains', type: 'list', hint: 'One per line. Empty allows any domain.' },
      ] })}`;
}

function pageGeneral() {
  const themes = (cfg.themes || []).map((t) => [t.id, t.name]);
  return `<h1>General</h1><p class="lead">How Halcyon looks and behaves for everyone. People can still pick their own theme.</p>
    ${section({ id: 'app', title: 'Appearance & behaviour', iconName: 'drop', resetSection: 'app',
      fields: [
        { key: 'app.name', label: 'Name', hint: 'Shown in the sidebar, tab title and sign-in page.' },
        { key: 'app.base_url', label: 'Public URL', placeholder: 'https://mail.example.com', hint: 'The address people use. With https:// offline mode and app install work.' },
        { key: 'app.default_theme', label: 'Default theme', type: 'select', options: [['auto', 'Match system (light / dark)'], ...themes] },
        [{ key: 'app.session_days', label: 'Stay signed in (days)', type: 'number' }, { key: 'app.max_attachment_mb', label: 'Attachment limit (MB)', type: 'number' }, { key: 'app.poll_seconds', label: 'Check for mail every (s) without live updates', type: 'number' }],
      ] })}
    ${section({ id: 'offline', title: 'Offline', iconName: 'cloud', resetSection: 'offline',
      fields: [{ key: 'offline.enabled', label: 'Let browsers keep mail for offline reading', type: 'bool' },
        { key: 'offline.prefetch_messages', label: 'Messages to keep per folder (default)', type: 'number' }] })}
    ${section({ id: 'sync', title: 'Sync & live updates', iconName: 'refresh', resetSection: 'sync',
      desc: 'New mail shows up at once (IMAP IDLE), and every folder is kept in a local cache so lists open fast and search covers everything.',
      fields: [{ key: 'sync.push', label: 'Live updates: show new mail at once', type: 'bool' },
        [{ key: 'sync.active_seconds', label: 'Check all folders while someone is online (s)', type: 'number' },
          { key: 'sync.background_minutes', label: 'Otherwise every (min, 0 = off)', type: 'number' }]] })}`;
}

function pageApi() {
  return `<h1>API &amp; MCP</h1><p class="lead">People create their own tokens in the app (Settings → API &amp; agents). Here you decide what tokens may do.</p>
    ${section({ id: 'api', title: 'REST API', iconName: 'code', resetSection: 'api',
      fields: [{ key: 'api.enabled', label: 'Allow API tokens', type: 'bool', hint: 'The web app itself keeps working either way.' }],
      extra: '<p class="hint">Reference: <a href="/api/docs" target="_blank" rel="noopener">/api/docs</a></p>' })}
    ${section({ id: 'mcp', title: 'MCP for AI agents', iconName: 'zap', resetSection: 'mcp',
      fields: [{ key: 'mcp.enabled', label: 'Enable the MCP endpoint (/mcp)', type: 'bool' },
        { key: 'mcp.allow_send', label: 'Let agents send mail directly', type: 'bool', hint: 'Off: agents can only write drafts, which people review and send themselves. Recommended.' }] })}`;
}

async function pagePlugins() {
  const { plugins } = await api('/api/admin/plugins');
  const catIcon = { privacy: 'shield', security: 'shieldcheck', productivity: 'keyboard' };
  return `<h1>Plugins</h1><p class="lead">Everything beyond the basics is a plugin. Switch them on and off here; changes apply right away. Your own plugins go in <code>data/plugins/</code> (see docs/plugins.md).</p>
    ${plugins.map((p) => `<div class="card section plugin">
      <span class="ic c${hashIndex(p.id)}">${icon(catIcon[p.category] || 'box')}</span>
      <div><h2>${esc(p.name)}</h2><div class="meta">${esc(p.id)} · v${esc(p.version)} · ${p.origin === 'user' ? 'your plugin' : 'built in'}${p.has_backend ? ' · server' : ''}${p.has_frontend ? ' · browser' : ''}</div></div>
      <label class="switch"><input type="checkbox" data-plugin-toggle="${esc(p.id)}" ${p.enabled ? 'checked' : ''} ${p.error ? 'disabled' : ''}><span class="track"></span></label>
      <div class="body"><p class="muted" style="margin:.5rem 0 0">${esc(p.description)}</p>
        ${p.error ? `<p class="test-result bad">Failed to load: ${esc(p.error)}</p>` : ''}
        ${p.settings_schema.length ? `<form data-plugin-form="${esc(p.id)}">${p.settings_schema.map((s) => pluginField(p, s)).join('')}<div class="actions"><button class="btn btn-sm btn-primary">Save settings</button></div></form>` : ''}
      </div></div>`).join('') || '<p class="muted">No plugins found.</p>'}`;
}

function pluginField(p, s) {
  const val = p.settings[s.key];
  const id = `pf-${p.id}-${s.key}`;
  if (s.type === 'boolean') return `<div class="field"><label class="switch"><input type="checkbox" data-pkey="${esc(s.key)}" data-type="bool" ${val ? 'checked' : ''}><span class="track"></span><span>${esc(s.label)}</span></label></div>`;
  if (s.type === 'select') {
    const opts = (s.options || []).map((o) => (Array.isArray(o) ? o : [o, o]));
    return `<div class="field"><label for="${id}">${esc(s.label)}</label><select class="select" id="${id}" data-pkey="${esc(s.key)}">${opts.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(val) ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></div>`;
  }
  if (s.type === 'list') return `<div class="field"><label for="${id}">${esc(s.label)}</label><textarea class="textarea" rows="3" id="${id}" data-pkey="${esc(s.key)}" data-type="list" placeholder="One per line">${esc((val || []).join('\n'))}</textarea></div>`;
  const type = s.type === 'number' ? 'number' : s.secret ? 'password' : 'text';
  return `<div class="field"><label for="${id}">${esc(s.label)}</label><input class="input" id="${id}" type="${type}" data-pkey="${esc(s.key)}" ${s.type === 'number' ? 'data-type="number"' : ''} value="${esc(val ?? '')}"></div>`;
}

async function pageUsers() {
  const { users } = await api('/api/admin/users');
  return `<h1>Users</h1><p class="lead">Anyone with a mailbox on your server can sign in. Removing someone here deletes their saved password, tags and settings from Halcyon; their mail on the server is untouched.</p>
    <div class="card section">${users.length ? `<table class="users"><thead><tr><th>Address</th><th>Protocol</th><th>Last sign-in</th><th>Tokens</th><th></th></tr></thead><tbody>
      ${users.map((u) => `<tr><td>${esc(u.email)}</td><td>${esc(u.protocols || '')}</td><td>${u.last_login ? shortDate(u.last_login) : '—'}</td><td>${u.tokens}</td><td style="text-align:right"><button class="btn btn-sm btn-danger" data-del-user="${u.id}" data-email="${esc(u.email)}">Remove</button></td></tr>`).join('')}
      </tbody></table>` : '<p class="muted" style="margin:0">Nobody has signed in yet.</p>'}</div>`;
}

function pageConfig() {
  const dump = (o) => esc(JSON.stringify(o, null, 2));
  return `<h1>Configuration file</h1><p class="lead">Halcyon reads <code>${esc(cfg.config_path)}</code> at start-up. Changes made in this admin area are stored as overrides on top of it, so the file and its comments stay as you wrote them.</p>
    <div class="card section"><h2>${icon('refresh')}Reload</h2><p class="desc">Edited config.yaml by hand? Reload it without restarting.</p>
      <div class="actions" style="justify-content:flex-start"><button class="btn" data-reload>Reload config.yaml</button><button class="btn btn-danger" data-reset-all>Clear all overrides</button></div></div>
    <div class="card section"><h2>Overrides from this admin area</h2><pre class="code">${dump(cfg.overrides)}</pre></div>
    <div class="card section"><h2>Effective configuration</h2><pre class="code" style="max-height:30rem">${dump(cfg.effective)}</pre></div>`;
}

const RENDER = { overview: pageOverview, mail: pageMail, general: pageGeneral, api: pageApi, plugins: pagePlugins, users: pageUsers, config: pageConfig };

/* ---------- shell ---------- */
async function loadConfig() {
  cfg = await api('/api/admin/config');
  cfg.themes = (await api('/api/admin/themes')).themes;
}

async function show(page) {
  current = page;
  location.hash = page;
  $$('[data-page]').forEach((b) => b.classList.toggle('active', b.dataset.page === page));
  const main = $('.admin-main');
  main.innerHTML = '<div class="spinner"></div>';
  try {
    main.innerHTML = await RENDER[page]();
  } catch (e) {
    main.innerHTML = `<p class="muted">${esc(e.message)}</p>`;
  }
}

function shell() {
  root.innerHTML = `<div class="admin">
    <nav class="admin-nav"><div class="brand"><img src="/static/icon.svg" alt=""><div>Halcyon<small>Administration</small></div></div>
      ${PAGES.map((p) => `<button class="nav-item" data-page="${p.id}">${icon(p.icon)}<span>${esc(p.label)}</span></button>`).join('')}
      <span class="grow"></span>
      <a class="nav-item" href="/">${icon('mail')}<span>Open mail</span></a>
      <button class="nav-item" data-logout>${icon('logout')}<span>Sign out</span></button>
    </nav><main class="admin-main"></main></div>`;

  root.addEventListener('click', async (e) => {
    const t = e.target.closest('[data-page], [data-go], [data-test], [data-reset], [data-reload], [data-reset-all], [data-del-user], [data-logout]');
    if (!t) return;
    if (t.dataset.page || t.dataset.go) {
      if (t.dataset.go === 'overview') location.href = '/';
      else show(t.dataset.page || t.dataset.go);
    } else if (t.dataset.test) {
      const kind = t.dataset.test;
      const form = t.closest('form');
      const data = get(readForm(form), `mail.${kind}`);
      const out = $(`[data-result="${kind}"]`, form);
      out.className = 'test-result';
      out.textContent = 'Connecting…';
      const r = await api('/api/admin/test', { method: 'POST', body: { kind, host: data.host, port: data.port, security: data.security } });
      out.className = 'test-result ' + (r.ok ? 'ok' : 'bad');
      out.textContent = r.ok ? `Connected in ${r.ms} ms. ${r.capabilities ? 'Server offers: ' + r.capabilities.slice(0, 140) : ''}` : r.error;
    } else if (t.dataset.reset) {
      await api('/api/admin/config/overrides?section=' + t.dataset.reset, { method: 'DELETE' });
      await loadConfig(); show(current); toast('Back to config.yaml values');
    } else if (t.dataset.reload !== undefined) {
      const r = await api('/api/admin/config/reload', { method: 'POST' });
      await loadConfig(); show(current); toast(r.config_error || 'config.yaml reloaded', { error: !!r.config_error });
    } else if (t.dataset.resetAll !== undefined) {
      if (!confirm('Clear every change made in the admin area and go back to config.yaml?')) return;
      await api('/api/admin/config/overrides', { method: 'DELETE' });
      await loadConfig(); show(current); toast('All overrides cleared');
    } else if (t.dataset.delUser) {
      if (!confirm(`Remove ${t.dataset.email} from Halcyon? Their mail on the server is not touched.`)) return;
      await api(`/api/admin/users/${t.dataset.delUser}`, { method: 'DELETE' });
      show('users');
    } else if (t.dataset.logout !== undefined) {
      await api('/api/admin/logout', { method: 'POST' });
      location.reload();
    }
  });

  root.addEventListener('submit', async (e) => {
    e.preventDefault();
    const form = e.target;
    try {
      if (form.dataset.pluginForm) {
        const settings = {};
        for (const inp of $$('[data-pkey]', form)) {
          let v = inp.value;
          if (inp.dataset.type === 'bool') v = inp.checked;
          else if (inp.dataset.type === 'number') v = Number(v);
          else if (inp.dataset.type === 'list') v = v.split('\n').map((s) => s.trim()).filter(Boolean);
          settings[inp.dataset.pkey] = v;
        }
        await api(`/api/admin/plugins/${form.dataset.pluginForm}`, { method: 'PUT', body: { settings } });
        toast('Plugin settings saved');
      } else {
        await api('/api/admin/config', { method: 'PUT', body: readForm(form) });
        await loadConfig();
        toast('Saved');
        show(current);
      }
    } catch (err) { toast(err.message, { error: true }); }
  });

  root.addEventListener('change', async (e) => {
    const t = e.target.closest('[data-plugin-toggle]');
    if (!t) return;
    try {
      await api(`/api/admin/plugins/${t.dataset.pluginToggle}`, { method: 'PUT', body: { enabled: t.checked } });
      toast(`${t.checked ? 'Enabled' : 'Disabled'}. People see the change when they reload.`);
    } catch (err) { t.checked = !t.checked; toast(err.message, { error: true }); }
  });

  show(PAGES.some((p) => p.id === location.hash.slice(1)) ? location.hash.slice(1) : 'overview');
}

function loginScreen() {
  root.innerHTML = `<div class="blobs" aria-hidden="true"><span></span><span></span><span></span></div>
    <div class="login-wrap"><form class="card" id="admin-login">
      <div class="row" style="margin-bottom:1.4rem"><img src="/static/icon.svg" alt="" style="width:2.4rem"><div><h1 style="font-size:1.3rem">Administration</h1><div class="faint" style="font-size:.85rem">Halcyon setup</div></div></div>
      <div id="err"></div>
      <div class="field"><label for="pw">Admin password</label><input class="input" id="pw" type="password" autocomplete="current-password" autofocus required></div>
      <p class="hint" style="margin-top:-.4rem">It's the ADMIN_PASSWORD in your .env file.</p>
      <button class="btn btn-primary btn-block" style="height:2.8rem">Sign in</button>
    </form></div>`;
  $('#admin-login').onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api('/api/admin/login', { method: 'POST', body: { password: $('#pw').value } });
      await loadConfig();
      shell();
    } catch (err) {
      $('#err').innerHTML = `<div class="banner" style="background:var(--danger-soft);color:var(--danger)">${esc(err.message)}</div>`;
    }
  };
}

(async () => {
  const s = await api('/api/admin/session').catch(() => ({ admin: false }));
  if (s.admin) { await loadConfig(); shell(); } else loginScreen();
})();
