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
    control = `<input class="input" id="${id}" data-key="${f.key}" ${f.type === 'number' ? 'type="number" data-type="number" required' : ''} ${f.type === 'password' ? 'type="password"' : ''} value="${esc(val ?? '')}" placeholder="${esc(f.placeholder || '')}">`;
  }
  return `<div class="field"><label for="${id}">${esc(f.label)}${badge}</label>${control}${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}${f.after || ''}</div>`;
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

/* Notes from plugins (the `notices` hook): a new version is out, say. All text is escaped. */
function noticeHtml(n) {
  const link = n.link ? ` <a href="${esc(n.link.href)}"${n.link.href.startsWith('/') ? '' : ' target="_blank" rel="noopener noreferrer"'}>${esc(n.link.label)}</a>` : '';
  const action = n.action ? `<button class="btn btn-sm notice-action" data-notice-action="${esc(n.action.post)}">${esc(n.action.label)}</button>` : '';
  return `<div class="notice notice-${esc(n.level)}">${icon(n.level === 'warn' ? 'info' : n.level === 'ok' ? 'check' : 'zap')}
    <div class="grow"><strong>${esc(n.title)}</strong>${n.text ? `<div class="notice-text">${esc(n.text)}${link}</div>` : link}</div>${action}</div>`;
}

/* ---------- mail sync (Admin → Welcome) ---------- */
const relTime = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });

// "3 minutes ago", "yesterday"; older than a day: the date.
function ago(epoch) {
  if (!epoch) return 'never';
  const mins = Math.round((Date.now() / 1000 - epoch) / 60);
  if (mins < 1) return 'just now';
  if (mins < 60) return relTime.format(-mins, 'minute');
  if (mins < 60 * 24) return relTime.format(-Math.round(mins / 60), 'hour');
  return shortDate(epoch);
}

const PUSH = {
  idle: 'Push on (IDLE)', polling: 'Checked every 30 seconds (the server has no IDLE)', starting: 'Push starting',
  retrying: 'Push retrying', off: 'Push off: nobody has FukuMail open', stopped: 'Push off: nobody has FukuMail open',
};

function every(seconds) {
  return seconds % 60 ? `${seconds} seconds` : seconds === 60 ? 'minute' : `${seconds / 60} minutes`;
}

function syncCard(o) {
  const s = o.sync;
  const when = s.running ? 'Syncing now.' : s.last_round ? `Last round ${ago(s.last_round)}.` : 'No round yet.';
  const how = `Every ${every(s.active_seconds)} while someone has FukuMail open, ${s.background_minutes ? `every ${every(s.background_minutes * 60)} otherwise` : 'not otherwise'}.`
    + (s.push ? '' : ' Push (IDLE) is turned off.');
  const walWarn = o.wal_bytes > o.wal_warn_bytes;
  const rows = s.accounts.map((a) => {
    const problem = a.error || a.push === 'retrying';
    const cached = a.folders && a.complete === a.folders;
    const mark = problem ? 'warn' : cached ? 'done' : 'todo';
    const facts = [`Last synced ${ago(a.synced_at)}`,
      a.folders ? `${a.complete} of ${a.folders} folders fully cached` : 'No folders cached yet',
      s.push ? PUSH[a.push] || a.push : ''].filter(Boolean);
    const errors = [a.error && `Last error ${ago(a.error_at)}: ${a.error}`, a.push === 'retrying' && a.push_error && `Push: ${a.push_error}`]
      .filter(Boolean);
    return `<div class="check sync-row"><span class="mark ${mark}">${icon(problem ? 'info' : cached ? 'check' : 'refresh')}</span>
      <span style="flex:1;min-width:0"><span class="sync-email">${esc(a.email)}</span><span class="check-hint">${esc(facts.join(' · '))}</span>
      ${errors.map((e) => `<span class="check-hint sync-error">${esc(e)}</span>`).join('')}</span></div>`;
  }).join('');
  return `<div class="card section" id="sync-card"><h2>${icon('refresh')}Mail sync</h2>
    <p class="desc">${esc(when)} ${esc(how)}</p>
    ${rows || '<p class="muted" style="margin:0">No mail accounts yet: they appear once someone signs in.</p>'}
    ${s.more ? `<p class="desc sync-more">And ${s.more.toLocaleString()} more. Accounts with a problem are listed first.</p>` : ''}
    <p class="desc sync-wal${walWarn ? ' sync-error' : ''}">Write-ahead log: ${esc(fileSize(o.wal_bytes))}${walWarn
    ? `, above ${esc(fileSize(o.wal_warn_bytes))}. Something may be keeping a read open, which stops FukuMail from emptying it.` : '.'}</p></div>`;
}

/* ---------- pages ---------- */
async function pageOverview() {
  const o = await api('/api/admin/overview');
  const done = o.checklist.filter((c) => c.done).length;
  return `<h1>Welcome</h1><p class="lead">FukuMail ${esc(o.version)}. ${done === o.checklist.length ? 'Everything is set up.' : 'A few steps and your mail is ready.'}</p>
    ${(o.notices || []).map(noticeHtml).join('')}
    ${o.config_error ? `<div class="banner" style="background:var(--warn-soft);color:var(--warn)">${icon('info')}<span class="text">${esc(o.config_error)}</span></div>` : ''}
    <div class="stats">
      <div class="stat"><div class="n">${o.users}</div><div class="l">people signed in</div></div>
      <div class="stat"><div class="n">${o.cached_messages.toLocaleString()}</div><div class="l">messages indexed</div></div>
      <div class="stat"><div class="n">${o.plugins_enabled}/${o.plugins_total}</div><div class="l">plugins on</div></div>
      <div class="stat"><div class="n">${fileSize(o.db_bytes)}</div><div class="l">database</div></div>
    </div>
    ${syncCard(o)}
    <div class="card section"><h2>${icon('check')}Setup checklist</h2><p class="desc">Work down the list; each step links to where you do it.</p>
      ${o.checklist.map((c) => `<div class="check"><span class="mark ${c.done ? 'done' : 'todo'}">${icon(c.done ? 'check' : 'minus')}</span><span style="flex:1">${esc(c.label)}${!c.done && c.hint ? `<span class="check-hint">${esc(c.hint)}</span>` : ''}</span>
        ${c.done || c.hint ? '' : c.choices ? `<span class="check-choices">${c.choices.map(([v, l]) => `<button class="btn btn-sm${v === 'required' ? ' btn-primary' : ''}" data-two-step="${esc(v)}">${esc(l)}</button>`).join('')}</span>`
    : `<button class="btn btn-sm" data-go="${{ server: 'mail', smtp: 'mail', tls: 'mail', user: 'overview' }[c.id]}">${c.id === 'user' ? 'Open the app' : 'Set up'}</button>`}</div>`).join('')}
    </div>
    <div class="card section"><h2>${icon('book')}Quick guide</h2>
      <ol class="muted" style="padding-left:1.2rem;line-height:1.9;margin:0">
        <li>Under <b>Mail servers</b>, enter your IMAP and SMTP servers and press <b>Test</b>.</li>
        <li>Open <a href="/">the app</a> and sign in with your normal email address and password.</li>
        <li>Pick the <b>Plugins</b> you want (image blocking, shortcuts, sender trust…).</li>
        <li>Put FukuMail behind HTTPS (Caddy, Traefik…): offline mode and installing it as an app then work. FukuMail itself can keep speaking plain HTTP to the proxy.</li>
        <li>Optional: create an API token in the app (Settings → API &amp; agents) to connect an AI agent over MCP.</li>
      </ol></div>`;
}

function pageMail() {
  const test = (kind) => `<div class="row"><button type="button" class="btn btn-sm" data-test="${kind}">${icon('zap')}Test ${kind.toUpperCase()} connection</button><span class="test-result" data-result="${kind}"></span></div>`;
  return `<h1>Mail servers</h1><p class="lead">People sign in with their own email address and password; FukuMail checks them against these servers.</p>
    ${section({ id: 'mail', title: 'Incoming mail: IMAP', iconName: 'inbox', desc: 'Folders, flags and search stay on the server and sync across devices.',
      fields: [[{ key: 'mail.imap.host', label: 'Server', placeholder: 'imap.example.com' }, { key: 'mail.imap.port', label: 'Port', type: 'number' }, { key: 'mail.imap.security', label: 'Security', type: 'select', options: SEC }]],
      extra: test('imap') })}
    ${section({ id: 'mail', title: 'Outgoing mail: SMTP', iconName: 'send', desc: 'Port 587 with STARTTLS, or 465 with SSL/TLS, are the usual choices.',
      fields: [[{ key: 'mail.smtp.host', label: 'Server', placeholder: 'smtp.example.com' }, { key: 'mail.smtp.port', label: 'Port', type: 'number' }, { key: 'mail.smtp.security', label: 'Security', type: 'select', options: SEC.map(([v, l]) => [v, l]) }],
        { key: 'mail.smtp.auth', label: 'Sign in to SMTP with the same address and password', type: 'bool' }],
      extra: test('smtp') })}
    ${section({ id: 'mail', title: 'Sign-in', iconName: 'lock', resetSection: 'mail',
      fields: [
        { key: 'mail.login_domain', label: 'Default domain', placeholder: 'example.com', hint: 'Lets people type just their name instead of the full address.' },
        { key: 'mail.username_format', label: 'Server username', type: 'select', options: [['email', 'Full email address'], ['localpart', 'Only the part before @'], ['as_typed', 'Exactly what was typed']] },
        { key: 'mail.tls_verify', label: 'Verify TLS certificates', type: 'bool', hint: 'Turn off only for a server with a self-signed certificate on your own network.' },
        { key: 'mail.allow_custom_servers', label: 'Let people enter their own servers at sign-in', type: 'bool', hint: 'Makes FukuMail usable with any provider. Leave off for a private server. An address already in FukuMail keeps the server it signed in with.' },
        { key: 'mail.allow_custom_private', label: 'Allow their servers on private networks', type: 'bool', hint: 'Off: FukuMail refuses servers typed at sign-in that are at private, loopback or link-local addresses, so the sign-in page can\'t reach machines next to it.' },
        { key: 'mail.save_sent', label: 'Save a copy of sent mail in the Sent folder', type: 'bool', hint: 'Turn off for providers that do this themselves (e.g. Gmail).' },
      ] })}
    ${section({ id: 'user_smtp', title: 'People\'s own sending servers', iconName: 'send', resetSection: 'mail',
      desc: 'In Settings → Accounts, people can add other SMTP servers to send through, with their own password, and pick a default.',
      fields: [
        { key: 'mail.user_smtp.enabled', label: 'Let people add their own SMTP servers', type: 'bool' },
        { key: 'mail.user_smtp.allow_private', label: 'Allow servers on private networks', type: 'bool', hint: 'Off: FukuMail refuses servers at private, loopback or link-local addresses, so the form can\'t reach machines next to it. Turn on if your relays are on your own network.' },
      ] })}
    ${section({ id: 'identities', title: 'Sending as other addresses', iconName: 'users', resetSection: 'mail',
      desc: 'People can add extra “From” addresses (aliases) in Settings → Writing. Your SMTP server still decides what it accepts.',
      fields: [
        { key: 'mail.identities.enabled', label: 'Allow extra From addresses', type: 'bool' },
        { key: 'mail.identities.allowed_domains', label: 'Only these domains', type: 'list', hint: 'One per line. Empty allows any domain.' },
      ] })}`;
}

// When the Public URL is empty and this page is on https://, offer the address it was opened at.
function suggestUrl() {
  if (get(cfg.effective, 'app.base_url') || location.protocol !== 'https:') return '';
  return `<div class="use-url"><button type="button" class="btn btn-sm" data-use-url="${esc(location.origin)}">${icon('check')}Use ${esc(location.origin)}</button></div>`;
}

function pageGeneral() {
  const themes = (cfg.themes || []).map((t) => [t.id, t.name]);
  const lights = (cfg.themes || []).filter((t) => t.mode !== 'dark').map((t) => [t.id, t.name]);
  const darks = (cfg.themes || []).filter((t) => t.mode === 'dark').map((t) => [t.id, t.name]);
  return `<h1>General</h1><p class="lead">How FukuMail looks and behaves for everyone. People can still pick their own theme.</p>
    ${section({ id: 'app', title: 'Appearance & behaviour', iconName: 'drop', resetSection: 'app',
      fields: [
        { key: 'app.name', label: 'Name', hint: 'Shown in the sidebar, tab title and sign-in page.' },
        { key: 'app.base_url', label: 'Public URL', placeholder: 'https://mail.example.com', hint: 'Optional. The address shown to people for connecting API and MCP clients; empty means the address they opened FukuMail at.', after: suggestUrl() },
        { key: 'app.default_theme', label: 'Default theme', type: 'select', options: [['auto', 'Match system (light / dark)'], ...themes] },
        [{ key: 'app.default_theme_light', label: 'Match system: light', type: 'select', options: lights },
          { key: 'app.default_theme_dark', label: 'Match system: dark', type: 'select', options: darks }],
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
      fields: [{ key: 'api.enabled', label: 'Allow API tokens', type: 'bool', hint: 'Off: tokens stop working for the REST API and for AI agents (MCP). The web app itself keeps working.' },
        { key: 'api.tokens', label: 'What tokens may do', type: 'select', options: [['all', 'Any level people choose'], ['counts', 'Only unread counts (Counts only tokens)']],
          hint: 'People choose a level for each token: Counts only, Read, Read and change, or Send. With “Only unread counts”, every token works as Counts only. Tokens never change settings, and each lasts at most 90 days.' }],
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
  return `<h1>Users</h1><p class="lead">Anyone with a mailbox on your server can sign in. Removing someone here deletes their saved password, tags and settings from FukuMail; their mail on the server is untouched.</p>
    <div class="card section">${users.length ? `<table class="users"><thead><tr><th>Address</th><th>Protocol</th><th>Last sign-in</th><th>Tokens</th><th></th></tr></thead><tbody>
      ${users.map((u) => `<tr><td>${esc(u.email)}</td><td>${esc(u.protocols || '')}</td><td>${u.last_login ? shortDate(u.last_login) : '—'}</td><td>${u.tokens}</td><td style="text-align:right"><span class="user-acts">${(u.actions || []).map((a) => `<button class="btn btn-sm" data-user-action="${esc(a.action || a.id)}" data-plugin="${esc(a.plugin)}" data-user="${u.id}" data-confirm="${esc(a.confirm || '')}">${esc(a.label)}</button>`).join('')}<button class="btn btn-sm btn-danger" data-del-user="${u.id}" data-email="${esc(u.email)}">Remove</button></span></td></tr>`).join('')}
      </tbody></table>` : '<p class="muted" style="margin:0">Nobody has signed in yet.</p>'}</div>`;
}

/* Effective configuration as foldable tables, one per section, each value marked with
   where it comes from: an admin override, config.yaml, or FukuMail's default. */
const EDITABLE = ['app', 'mail', 'offline', 'sync', 'search', 'api', 'mcp', 'plugins'];
const SECRET_KEY = /(pass(word)?|secret|token|api_?key|client_secret)$/i;
const has = (obj, path) => path.reduce((o, k) => (o != null && typeof o === 'object' && k in o ? o[k] : undefined), obj) !== undefined;

// [{path: ['mail','imap','host'], value}] for every setting; lists of plain values stay one row.
function flatten(value, path = [], out = []) {
  const plain = (v) => v === null || typeof v !== 'object';
  if (Array.isArray(value) && !value.every(plain)) value.forEach((v, i) => flatten(v, [...path, i], out));
  else if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length) {
    for (const [k, v] of Object.entries(value)) flatten(v, [...path, k], out);
  } else out.push({ path, value });
  return out;
}

function cfgValue(key, v) {
  if (SECRET_KEY.test(String(key)) && v) return '<span class="pill">hidden</span>';
  if (v === true) return '<span class="pill ok">on</span>';
  if (v === false) return '<span class="pill">off</span>';
  if (v === null || v === '') return '<span class="faint">empty</span>';
  if (Array.isArray(v)) return v.length ? v.map((x) => `<code>${esc(x)}</code>`).join(' ') : '<span class="faint">none</span>';
  if (typeof v === 'object') return '<span class="faint">none</span>';
  return `<code>${esc(v)}</code>`;
}

function pageConfig() {
  const sections = Object.keys(cfg.effective);
  const overridden = (path) => has(cfg.overrides, path);
  const inFile = (path) => has(cfg.file, path);
  const label = (path) => path.slice(1).map((p) => (typeof p === 'number' ? `[${p}]` : p)).join('.').replace(/\.\[/g, '[') || path[0];
  const nOver = flatten(cfg.overrides).filter((r) => r.path.length).length;
  const tables = sections.map((s) => {
    const rows = flatten(cfg.effective[s], [s]);
    const changed = rows.filter((r) => overridden(r.path)).length;
    return `<details class="cfg-sec" data-cfg-sec="${esc(s)}" ${changed ? 'open' : ''}>
      <summary><span class="cfg-name">${esc(s)}</span><span class="faint">${rows.length} setting${rows.length === 1 ? '' : 's'}</span>
        ${changed ? `<span class="pill warn">${changed} changed here</span>` : ''}
        ${changed && EDITABLE.includes(s) ? `<button class="btn btn-sm cfg-reset" data-reset="${esc(s)}" data-tip="Drop this section's admin changes and use config.yaml">Use config.yaml</button>` : ''}</summary>
      <table class="cfg-table"><tbody>${rows.map((r) => {
        const src = overridden(r.path) ? ['admin', 'Changed in this admin area'] : inFile(r.path) ? ['file', 'From config.yaml'] : ['default', 'FukuMail default'];
        const key = r.path.length > 1 ? label(r.path) : '(value)';
        return `<tr data-cfg-row="${esc(`${s}.${key} ${typeof r.value === 'object' ? '' : r.value}`.toLowerCase())}">
          <td class="cfg-key"><code>${esc(key)}</code></td><td>${cfgValue(r.path[r.path.length - 1], r.value)}</td>
          <td class="cfg-src"><span class="cfg-badge s-${src[0]}" data-tip="${esc(src[1])}">${src[0] === 'admin' ? 'admin' : src[0] === 'file' ? 'config.yaml' : 'default'}</span></td></tr>`;
      }).join('')}</tbody></table></details>`;
  }).join('');
  return `<h1>Configuration file</h1><p class="lead">FukuMail reads <code>${esc(cfg.config_path)}</code> at start-up. Changes made in this admin area are stored as overrides on top of it, so the file and its comments stay as you wrote them.</p>
    ${cfg.config_error ? `<p class="pill bad">${esc(cfg.config_error)}</p>` : ''}
    <div class="card section"><h2>${icon('refresh')}Reload</h2><p class="desc">Edited config.yaml by hand? Reload it without restarting.</p>
      <div class="actions" style="justify-content:flex-start"><button class="btn" data-reload>Reload config.yaml</button><button class="btn btn-danger" data-reset-all ${nOver ? '' : 'disabled'}>Clear all overrides${nOver ? ` (${nOver})` : ''}</button></div></div>
    <div class="card section"><h2>${icon('sliders')}Effective configuration</h2>
      <p class="desc">What FukuMail runs with now. Open a section to see its settings. Each value shows where it comes from: <span class="cfg-badge s-admin">admin</span> changed here, <span class="cfg-badge s-file">config.yaml</span> from the file, <span class="cfg-badge s-default">default</span> FukuMail's built-in value. Passwords and tokens are never shown.</p>
      <div class="cfg-tools"><input class="input" type="search" data-cfg-filter placeholder="Filter settings, e.g. imap or 993" aria-label="Filter settings">
        <button class="btn btn-sm" data-cfg-fold="open">Expand all</button><button class="btn btn-sm" data-cfg-fold="close">Collapse all</button>
        <label class="cfg-only"><input type="checkbox" data-cfg-only> Only changed here</label></div>
      <div class="cfg-list">${tables}</div>
      <p class="faint cfg-none" hidden>No settings match.</p>
      <details class="cfg-raw"><summary>Raw JSON</summary><div class="cfg-raw-tools"><button class="btn btn-sm" data-cfg-copy>${icon('download')}Copy</button></div>
        <pre class="code">${esc(JSON.stringify(redact(cfg.effective), null, 2))}</pre></details></div>`;
}

function redact(o) {
  if (Array.isArray(o)) return o.map(redact);
  if (o && typeof o === 'object') return Object.fromEntries(Object.entries(o).map(([k, v]) => [k, SECRET_KEY.test(k) && v && typeof v !== 'object' ? '(hidden)' : redact(v)]));
  return o;
}

function filterConfig() {
  // Remember how sections were folded before filtering, to put them back when it's cleared.
  for (const sec of $$('[data-cfg-sec]')) if (!$('[data-cfg-filter]').dataset.active) sec.dataset.wasOpen = sec.open ? '1' : '';
  const words = ($('[data-cfg-filter]')?.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  const only = $('[data-cfg-only]')?.checked;
  let any = false;
  for (const sec of $$('[data-cfg-sec]')) {
    let shown = 0;
    for (const tr of $$('[data-cfg-row]', sec)) {
      const hit = words.every((w) => tr.dataset.cfgRow.includes(w)) && (!only || !!$('.s-admin', tr));
      tr.hidden = !hit;
      shown += hit;
    }
    sec.hidden = !shown;
    sec.open = (words.length || only) ? shown > 0 : sec.dataset.wasOpen === '1';
    any ||= shown > 0;
  }
  const none = $('.cfg-none');
  if (none) none.hidden = any;
  $('[data-cfg-filter]').dataset.active = (words.length || only) ? '1' : '';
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
    <nav class="admin-nav"><div class="brand"><img src="/static/icon.svg" alt=""><div>FukuMail<small>Administration</small></div></div>
      ${PAGES.map((p) => `<button class="nav-item" data-page="${p.id}">${icon(p.icon)}<span>${esc(p.label)}</span></button>`).join('')}
      <span class="grow"></span>
      <a class="nav-item" href="/">${icon('mail')}<span>Open mail</span></a>
      <button class="nav-item" data-logout>${icon('logout')}<span>Sign out</span></button>
    </nav><main class="admin-main"></main></div>`;

  const click = async (e) => {
    const t = e.target.closest('[data-notice-action], [data-page], [data-go], [data-test], [data-reset], [data-reload], [data-reset-all], [data-del-user], [data-two-step], [data-user-action], [data-logout], [data-cfg-fold], [data-cfg-copy], [data-use-url]');
    if (!t) return;
    if (t.dataset.noticeAction) {    // a plugin notice's button (update-check: Check now), then draw the page again
      const label = t.textContent;
      t.disabled = true;
      t.textContent = 'Working…';
      try { await api(t.dataset.noticeAction, { method: 'POST' }); await show(current); } catch (err) {
        toast(err.message, { error: true });
        t.disabled = false;
        t.textContent = label;
      }
      return;
    }
    if (t.dataset.useUrl) {          // fill the Public URL with this page's address and save
      const form = t.closest('form');
      $('[data-key="app.base_url"]', form).value = t.dataset.useUrl;
      form.requestSubmit();
      return;
    }
    if (t.dataset.cfgFold) {
      e.preventDefault();
      for (const d of $$('[data-cfg-sec]')) d.open = t.dataset.cfgFold === 'open';
      return;
    }
    if (t.dataset.cfgCopy !== undefined) {
      e.preventDefault();
      try { await navigator.clipboard.writeText($('.cfg-raw pre').textContent); toast('Copied'); } catch { toast("Couldn't copy: select the text instead", { error: true }); }
      return;
    }
    if (t.dataset.reset) e.preventDefault();   // the button sits in a <summary>: don't fold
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
    } else if (t.dataset.twoStep) {
      const v = t.dataset.twoStep;
      if (v === 'required' && !confirm('Everyone sets up two-step sign-in before FukuMail opens: right after their next sign-in, or at their next click if they are signed in now. Continue?')) return;
      await api('/api/admin/plugins/totp', { method: 'PUT', body: v === 'off' ? { enabled: false } : { enabled: true, settings: { require: v } } });
      await loadConfig(); show('overview');
      toast(v === 'off' ? 'Two-step sign-in stays off. Turn it on any time in Plugins.' : v === 'required' ? 'Two-step sign-in is required' : 'Two-step sign-in is optional');
    } else if (t.dataset.userAction) {
      if (t.dataset.confirm && !confirm(t.dataset.confirm)) return;
      const r = await api(`/api/admin/users/${t.dataset.user}/action`, { method: 'POST', body: { plugin: t.dataset.plugin, action: t.dataset.userAction } });
      toast(r.message || 'Done');
      show('users');
    } else if (t.dataset.delUser) {
      if (!confirm(`Remove ${t.dataset.email} from FukuMail? Their mail on the server is not touched.`)) return;
      await api(`/api/admin/users/${t.dataset.delUser}`, { method: 'DELETE' });
      show('users');
    } else if (t.dataset.logout !== undefined) {
      await api('/api/admin/logout', { method: 'POST' });
      location.reload();
    }
  };
  root.addEventListener('click', (e) => { click(e).catch((err) => toast(err.message, { error: true })); });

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

  root.addEventListener('input', (e) => { if (e.target.matches('[data-cfg-filter]')) filterConfig(); });

  root.addEventListener('change', async (e) => {
    if (e.target.matches('[data-cfg-only]')) return filterConfig();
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
      <div class="row" style="margin-bottom:1.4rem"><img src="/static/icon.svg" alt="" style="width:2.4rem"><div><h1 style="font-size:1.3rem">Administration</h1><div class="faint" style="font-size:.85rem">FukuMail setup</div></div></div>
      <div id="err"></div>
      <div class="field"><label for="pw">Admin password</label><input class="input" id="pw" type="password" autocomplete="current-password" autofocus required></div>
      <p class="hint" style="margin-top:-.4rem">It's the ADMIN_PASSWORD in your .env file.</p>
      <div class="field" id="code-field" hidden><label for="code">Code</label><input class="input" id="code" autocomplete="one-time-code" inputmode="numeric" maxlength="8"></div>
      <button class="btn btn-primary btn-block" style="height:2.8rem">Sign in</button>
    </form></div>`;
  $('#admin-login').onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api('/api/admin/login', { method: 'POST', body: { password: $('#pw').value, code: $('#code').value.trim() } });
      await loadConfig();
      shell();
    } catch (err) {
      $('#err').innerHTML = `<div class="banner" style="background:var(--danger-soft);color:var(--danger)">${esc(err.message)}</div>`;
      // 428: the password was right; ADMIN_TOTP_SECRET asks for a code from the app too.
      if (err.status === 428) { $('#code-field').hidden = false; $('#code').required = true; $('#code').select(); }
    }
  };
}

(async () => {
  const s = await api('/api/admin/session').catch(() => ({ admin: false }));
  if (s.admin) { await loadConfig(); shell(); } else loginScreen();
})();
