// Settings dialog: appearance, reading, writing, offline, tags, API & agents.
import { api } from './api.js';
import { icon } from './icons.js';
import { $, $$, esc, toast, shortDate, fileSize } from './util.js';

const TABS = [
  { id: 'appearance', label: 'Appearance', icon: 'drop' },
  { id: 'reading', label: 'Reading', icon: 'book' },
  { id: 'actions', label: 'Folders & actions', icon: 'sliders' },
  { id: 'writing', label: 'Writing', icon: 'pen' },
  { id: 'accounts', label: 'Accounts', icon: 'server' },
  { id: 'offline', label: 'Offline', icon: 'cloud' },
  { id: 'api', label: 'API & agents', icon: 'zap' },
  { id: 'about', label: 'About', icon: 'info' },
];

const toggle = (key, checked) =>
  `<label class="switch"><input type="checkbox" data-pref="${key}" ${checked ? 'checked' : ''}><span class="track"></span></label>`;

const seg = (key, value, options) =>
  `<div class="segmented" role="group">${options.map(([v, label]) =>
    `<button type="button" data-pref="${key}" data-value="${v}" aria-pressed="${String(value) === String(v)}">${esc(label)}</button>`).join('')}</div>`;

const setting = (title, hint, control) =>
  `<div class="setting"><div class="text"><div>${esc(title)}</div>${hint ? `<div class="hint">${esc(hint)}</div>` : ''}</div>${control}</div>`;

function themeCard(t, current) {
  return `<button class="theme-card" data-theme="${esc(t.id)}" aria-pressed="${t.id === current}">
    <div class="preview" data-preview="${esc(t.url)}"><span></span><span></span></div>
    <div class="name">${esc(t.name)}</div><div class="mode">${esc(t.mode)}${t.origin === 'user' ? ' · yours' : ''}</div></button>`;
}

/* Previews read each theme's tokens without applying the theme. */
async function paintPreviews(root) {
  for (const box of $$('[data-preview]', root)) {
    try {
      const css = await (await fetch(box.dataset.preview)).text();
      const get = (name) => (css.match(new RegExp(`--${name}:\\s*([^;]+);`)) || [])[1];
      const [a, b] = box.children;
      a.style.background = get('sidebar') || '#eee';
      b.style.background = `linear-gradient(${get('surface') || '#fff'} 0 35%, ${get('accent-soft') || '#ddd'} 35% 55%, ${get('surface') || '#fff'} 55%)`;
      box.style.borderLeft = `6px solid ${get('accent') || '#999'}`;
    } catch { /* ignore */ }
  }
}

function render(app, tab, body) {
  const p = app.prefs;
  const me = app.state.me;
  let html = `<button class="icon-btn close" data-close aria-label="Close">${icon('x')}</button>`;
  if (tab === 'appearance') {
    const cur = p.theme || me.app.default_theme || 'auto';
    const all = me.themes || [];
    const lights = all.filter((t) => t.mode !== 'dark');
    const darks = all.filter((t) => t.mode === 'dark');
    // Match system switches between the person's light and dark themes (the moon/sun button too).
    const light = p.theme_light || me.app.default_theme_light || 'light';
    const dark = p.theme_dark || me.app.default_theme_dark || 'dark';
    const pick = (key, list, value, label) => `<label class="pair-pick"><span class="faint">${label}</span>
      <select class="input" data-pref-text="${key}" aria-label="Match system: ${label.toLowerCase()} theme">${list.map((t) =>
        `<option value="${esc(t.id)}"${t.id === value ? ' selected' : ''}>${esc(t.name)}</option>`).join('')}</select></label>`;
    const auto = { id: 'auto', name: 'Match system', mode: 'light + dark', url: (lights.find((t) => t.id === light) || {}).url || '/static/themes/light.css' };
    html += `<h3>Appearance</h3>
      ${setting('Your light and dark themes', 'Match system follows your device between these two, and the moon/sun button switches between them',
        `<div class="pair">${pick('theme_light', lights, light, 'Light')}${pick('theme_dark', darks, dark, 'Dark')}</div>`)}
      <h4>Light</h4>
      <div class="themes">${[auto, ...lights].map((t) => themeCard(t, cur)).join('')}</div>
      <h4>Dark</h4>
      <div class="themes">${darks.map((t) => themeCard(t, cur)).join('')}</div>
      <h4>Text</h4>
      ${setting('Text size', 'Also: the + and − buttons above a message', `<div class="row" style="min-width:14rem"><span class="faint">A</span><input type="range" min="0.85" max="1.6" step="0.05" value="${p.font_scale || 1}" data-pref="font_scale" class="grow" aria-label="Text size"><span style="font-size:1.3rem">A</span></div>`)}
      ${setting('Reading pane', 'Where a message opens on a computer or tablet. Off shows the list full width, and a message opens in its place. Phones always show one at a time.',
        `<div class="segmented pane-choice" role="group">${[['right', 'paneright', 'Right'], ['bottom', 'panebottom', 'Bottom'], ['off', 'paneoff', 'Off']].map(([v, ic, label]) =>
          `<button type="button" data-pref="reading_pane" data-value="${v}" aria-pressed="${(p.reading_pane || 'right') === v}">${icon(ic)}${esc(label)}</button>`).join('')}</div>`)}
      ${setting('Message list', 'Compact hides previews and fits more on screen', seg('density', p.density || 'comfortable', [['comfortable', 'Comfortable'], ['compact', 'Compact']]))}
      ${setting('Time format', 'Everywhere: the message list, messages, the calendar. Automatic follows your browser\'s language', seg('time_format', ['24', '12'].includes(p.time_format) ? p.time_format : 'auto', [['auto', 'Automatic'], ['24', '24-hour'], ['12', 'AM/PM']]))}
      <p class="hint" style="margin-top:1.4rem">Make your own theme: copy <code>static/themes/light.css</code> into <code>data/themes/</code>, change the colours, and it appears here.</p>`;
  } else if (tab === 'reading') {
    html += `<h3>Reading</h3>
      ${setting('Open messages as', 'Rich shows the sender\'s design; Text is calm and fast', seg('view_mode', p.view_mode || 'html', [['html', 'Rich'], ['text', 'Text']]))}
      ${setting('Reading font', 'Used for plain-text messages and focus mode', seg('reading_font', p.reading_font || 'sans', [['sans', 'Sans'], ['serif', 'Serif']]))}
      ${setting('Mark as read when opened', '', toggle('mark_read_open', p.mark_read !== 'never'))}`;
  } else if (tab === 'actions') {
    html += `<h3>Folders &amp; actions</h3>
      <p class="muted">Choose what the Archive, Junk and Delete buttons do. “Automatic” uses the folder your mail server marks for it, and creates one if there isn't any.</p>
      ${actionsHtml(app)}
      <h4>Folders in the sidebar</h4>
      <p class="hint" style="margin:-.3rem 0 .6rem">Untick a folder to hide it, with its subfolders. You can also right-click a folder in the sidebar.</p>
      ${sidebarHtml(app)}
      <h4>After archiving or deleting</h4>
      ${setting('Then show', '', seg('after_action', p.after_action || 'next', [['next', 'Next message'], ['previous', 'Previous'], ['list', 'The list']]))}
      ${setting('Ask before deleting for good', 'Deleting in Trash, or with Shift held, skips the Trash folder', toggle('confirm_delete', p.confirm_delete !== false))}
      <h4>Quick actions on hover</h4>
      <p class="hint" style="margin:-.3rem 0 .6rem">Shown on a message in the list when you point at it. Right-click a message for every action.</p>
      <div class="chips-select">${[['archive', 'Archive'], ['junk', 'Junk'], ['trash', 'Delete'], ['read', 'Read / unread'], ['flag', 'Flag']].map(([k, l]) =>
        `<button type="button" class="filter" data-row-action="${k}" aria-pressed="${(p.row_actions || ['archive', 'trash', 'read', 'flag']).includes(k)}">${esc(l)}</button>`).join('')}</div>`;
  } else if (tab === 'writing') {
    html += `<h3>Writing</h3>
      <div class="field"><label for="s-name">Your name</label><input id="s-name" class="input" data-pref-text="display_name" value="${esc(p.display_name || '')}" placeholder="How people see you"></div>
      ${setting('Write messages as', 'Formatted lets you use bold, lists and links. Replies to plain-text mail are always plain text. Switch for one message with the Aa button.', seg('compose_format', p.compose_format === 'text' ? 'text' : 'html', [['html', 'Formatted'], ['text', 'Plain text']]))}
      <h4>Send as</h4>
      <p class="hint" style="margin:-.3rem 0 .6rem">Addresses you can pick in “From”. Replies use the address a message was sent to. Your mail server must allow sending as them (an alias).${me.app.identities?.enabled === false ? ' <strong>Your administrator turned extra addresses off.</strong>' : ''}${me.app.identities?.allowed_domains?.length ? ` Allowed domains: ${esc(me.app.identities.allowed_domains.join(', '))}.` : ''}</p>
      <div class="list-rows" id="ident-list">${identRows(app)}</div>
      <div class="row" style="margin-top:.6rem"><button class="btn btn-sm" data-ident-add>${icon('plus')}Add an address</button></div>
      <h4>Signatures</h4>
      <p class="hint" style="margin:-.3rem 0 .6rem">Pick one per address above, or switch while writing.</p>
      <div id="sig-list">${sigRows(app)}</div>
      <div class="row" style="margin-top:.6rem"><button class="btn btn-sm" data-sig-add>${icon('plus')}Add a signature</button></div>`;
  } else if (tab === 'accounts') {
    html += `<h3>Accounts</h3>
      <p class="muted">The passwords FukuMail uses for your mail. Reading and sending can use the same password, or different ones. You can also add other servers to send through and pick the default.</p>
      <div id="acc-list"><div class="faint">Loading…</div></div>`;
  } else if (tab === 'offline') {
    const secure = window.isSecureContext;
    html += `<h3>Offline</h3>
      <p class="muted">Recently listed messages are saved on this device, so you can read them and write replies on a plane. Messages you send while offline wait in the Outbox and go out when you reconnect. Saved messages are removed when you sign out or your session ends.</p>
      ${secure ? '' : '<div class="banner">' + icon('lock') + '<span class="text">Offline mode needs HTTPS (or localhost). Ask your administrator to put FukuMail behind a TLS reverse proxy.</span></div>'}
      ${setting('Messages to keep per folder', 'The newest ones in each folder you open', `<input type="number" class="input" style="width:6rem" min="0" max="500" step="10" data-pref-num="prefetch" value="${p.prefetch ?? me.app.offline?.prefetch_messages ?? 50}">`)}
      ${setting('Saved data', '', '<button class="btn btn-sm" data-clear-cache>Clear saved data</button>')}`;
  } else if (tab === 'api') {
    const base = me.app.base_url || location.origin;
    html += `<h3>API &amp; agents</h3>
      <p class="muted">Let scripts, dashboards and AI agents use your mail. Give each one its own token, with only the level it needs. Keep tokens private, and revoke one when you're done with it.</p>
      ${me.app.api_tokens ? '' : '<div class="banner">The administrator turned API tokens off, so they don\'t work for scripts or agents right now.</div>'}
      ${me.app.api_tokens === 'counts' ? '<div class="banner">Your administrator allows only “Counts only” tokens.</div>' : ''}
      <div class="tok-form">
        <input class="input" id="tok-name" placeholder="Name, e.g. Claude on my laptop" aria-label="Token name">
        <label class="tok-field"><span>Level</span><select class="input" id="tok-level">${TOKEN_LEVELS.filter(([id]) => me.app.api_tokens !== 'counts' || id === 'counts')
          .map(([id, label]) => `<option value="${id}"${id === (me.app.api_tokens === 'counts' ? 'counts' : 'change') ? ' selected' : ''}>${label}</option>`).join('')}</select></label>
        <label class="tok-field"><span>Lasts</span><select class="input" id="tok-days"><option value="7">7 days</option><option value="30">30 days</option><option value="90" selected>90 days</option></select></label>
        <button class="btn btn-primary" data-new-token ${me.app.api_tokens ? '' : 'disabled'}>${icon('key')}Create token</button>
      </div>
      <p class="hint" id="tok-level-hint">${esc(TOKEN_HINTS[me.app.api_tokens === 'counts' ? 'counts' : 'change'])}</p>
      <div id="tok-new"></div>
      <div class="list-rows" id="tok-list"><div class="faint">Loading…</div></div>
      <p class="hint" style="margin-top:.6rem">No token can change your settings. Tokens stop working on their end date: renew one here to keep it.</p>
      <h4>Recent activity</h4>
      <p class="hint">Every tool an agent used, and every change a token made through the API, for 90 days. Message text isn't kept.</p>
      <div class="list-rows act-list" id="tok-activity"><div class="faint">Loading…</div></div>
      <h4>Connect an AI agent (MCP)</h4>
      ${me.app.mcp_enabled && me.app.api_tokens === 'send' ? `<p class="hint">Model Context Protocol over HTTP. For Claude Code:</p>
      <div class="code">claude mcp add --transport http ${esc(me.app.name.toLowerCase().replace(/\W+/g, '-'))} ${esc(base)}/mcp \\
  --header "Authorization: Bearer YOUR_TOKEN"</div>
      <p class="hint" style="margin-top:.6rem">Other clients: server URL <code>${esc(base)}/mcp</code>, header <code>Authorization: Bearer YOUR_TOKEN</code>. Agents get only the tools their token's level allows: a Read token reads, a “Read and change” token also tags, moves and drafts. Sending needs a Send token, and your administrator must let agents send.</p>` : `<p class="muted">${!me.app.mcp_enabled ? 'MCP is turned off by the administrator.' : me.app.api_tokens ? 'Agents need a Read token or higher, and your administrator allows only “Counts only” tokens.' : 'Agents sign in with an API token, and those are turned off.'}</p>`}
      <h4>Dashboard widget</h4>
      <p class="hint">Show unread mail on a dashboard with a “Counts only” token. For <a href="https://gethomepage.dev" target="_blank" rel="noopener">Homepage</a>:</p>
      <div class="code">- Mail:
    widget:
      type: customapi
      url: ${esc(base)}/api/unread?folder=INBOX
      headers:
        Authorization: Bearer YOUR_TOKEN
      mappings:
        - field: { folders: INBOX }
          label: Inbox
        - field: total
          label: Unread</div>
      <h4>REST API</h4>
      <div class="code">curl -H "Authorization: Bearer YOUR_TOKEN" ${esc(base)}/api/messages?folder=INBOX&amp;limit=5</div>
      <p class="hint" style="margin-top:.6rem">Every endpoint is described at <a href="/api/docs" target="_blank" rel="noopener">/api/docs</a>.</p>`;
  } else if (tab === 'about') {
    html += `<h3>About</h3>
      <p><strong>${esc(me.app.name)}</strong> <span class="faint">version ${esc(me.app.version)}</span></p>
      ${(me.notices || []).map((n) => `<div class="notice notice-${esc(n.level)}">${icon(n.level === 'warn' ? 'info' : n.level === 'ok' ? 'check' : 'zap')}
        <div><strong>${esc(n.title)}</strong><div class="notice-text">${esc(n.text)}${n.link ? ` <a href="${esc(n.link.href)}" target="_blank" rel="noopener noreferrer">${esc(n.link.label)}</a>` : ''}</div></div></div>`).join('')}
      <p class="muted">A calm, self-hosted webmail. Signed in as ${esc(me.user.email)}.</p>
      <div class="list-rows">${(me.plugins || []).map((pl) => `<div>${icon('box')}<span class="grow">${esc(pl.name)}</span><span class="pill ok">on</span></div>`).join('') || '<div class="faint">No plugins enabled</div>'}</div>
      <p class="hint" style="margin-top:.8rem">Plugins are switched on and configured by your administrator.</p>
      <h4>Where you're signed in</h4>
      <div class="list-rows" id="sess-list"><div class="faint">Loading…</div></div>
      <div class="row" style="margin-top:1.6rem"><button class="btn" data-logout>${icon('logout')}Sign out</button>
        <button class="btn btn-danger" data-sign-out-others hidden>Sign out everywhere else</button></div>`;
  } else {
    const custom = app.settingsTabs.find((t) => t.id === tab);
    body.innerHTML = html;
    if (custom) custom.render(body, app);
    return;
  }
  body.innerHTML = html;
  if (tab === 'appearance') paintPreviews(body);
  if (tab === 'api') loadTokens(body);
  if (tab === 'about') loadSessions(body);
  if (tab === 'accounts') loadAccounts(app, body);
}

/* ---- Accounts: mail password, sending servers ---- */
const SECURITY = [['starttls', 'STARTTLS'], ['ssl', 'SSL/TLS'], ['none', 'None']];
const secLabel = (v) => (SECURITY.find(([k]) => k === v) || [v, v || ''])[1];
let sendingCache = {};
const quotaCache = {};

// How full the mailbox is, when the server says (IMAP QUOTA).
function quotaHtml(q) {
  if (!q || !q.known) return '';
  const level = q.percent >= 95 ? 'full' : q.percent >= 85 ? 'high' : '';
  return `<div class="quota ${level}"><div class="quota-text"><span>Mailbox</span>
      <span class="faint">${esc(fileSize(q.used))} of ${esc(fileSize(q.limit))} · ${q.percent}%</span></div>
    <div class="quota-bar" role="meter" aria-label="Mailbox space used" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${q.percent}"><span style="width:${q.percent}%"></span></div>
    ${level ? `<p class="hint">${q.percent >= 95 ? 'Your mailbox is nearly full: new mail may bounce.' : 'Your mailbox is filling up.'} Empty Trash and Junk, or delete large mail (search <code>larger:5M</code>).</p>` : ''}</div>`;
}

function loadQuotas(body, ids) {
  for (const id of ids) {
    api(`/api/accounts/${id}/quota`).then((q) => {
      quotaCache[id] = q;
      const slot = $(`[data-quota="${id}"]`, body);
      if (slot) slot.innerHTML = quotaHtml(q);
    }, () => { /* unknown: show nothing */ });
  }
}

async function loadAccounts(app, body) {
  const host = $('#acc-list', body);
  try {
    const list = await Promise.all((app.state.me.accounts || []).map((a) => api(`/api/accounts/${a.id}/sending`)));
    sendingCache = Object.fromEntries(list.map((s) => [s.account, s]));
    host.innerHTML = list.map((s) => accountHtml(s, list.length > 1)).join('') || '<p class="faint">No mail account yet.</p>';
    loadQuotas(body, list.map((s) => s.account));
  } catch (e) { host.innerHTML = `<p class="faint">${esc(e.message)}</p>`; }
}

// Keep what Writing → Send as offers in step after a change here.
function rememberServers(app, s) {
  const acc = (app.state.me.accounts || []).find((a) => a.id === s.account);
  if (acc) {
    acc.smtp_servers = [{ id: 0, label: s.own.label }, ...s.servers.map((x) => ({ id: x.id, label: x.label }))];
    acc.smtp_default = s.default;
  }
  sendingCache[s.account] = s;
}

function serverRow(s, x) {
  const own = x.id === 0;
  const where = own && !x.host ? 'Set up by your administrator' : `${esc(x.host)}:${esc(x.port)} · ${esc(secLabel(x.security))}`;
  const pw = !x.auth ? '<span class="pill">no sign-in</span>' : x.same_password ? '<span class="pill">same password</span>' : '<span class="pill ok">own password</span>';
  return `<div class="smtp-row" data-smtp-row="${x.id}">
    <label class="smtp-default" data-tip="Use for new mail"><input type="radio" name="smtp-default-${s.account}" data-smtp-default="${s.account}" value="${x.id}" ${s.default === x.id ? 'checked' : ''} aria-label="Default: ${esc(x.label)}"></label>
    <div class="grow"><div class="smtp-name">${esc(x.label)}${s.default === x.id ? ' <span class="pill ok">default</span>' : ''}</div>
      <div class="hint">${where}${x.auth ? ` · ${esc(x.username)}` : ''} ${pw}</div></div>
    <button class="btn btn-sm" data-smtp-edit="${s.account}:${x.id}">Edit</button>
    ${own ? '' : `<button class="icon-btn danger" data-smtp-del="${s.account}:${x.id}" aria-label="Remove ${esc(x.label)}">${icon('trash')}</button>`}</div>
    <div class="smtp-form-slot" data-smtp-slot="${s.account}:${x.id}"></div>`;
}

function accountHtml(s, multi) {
  return `<section class="acc-block" data-acc="${s.account}">
    ${multi ? `<h4>${esc(s.email)}</h4>` : ''}
    <h4>Reading mail</h4>
    <div class="list-rows"><div>${icon('inbox')}<span class="grow"><span>IMAP${s.incoming.host ? ` · ${esc(s.incoming.host)}:${esc(s.incoming.port)}` : ''}</span><span class="hint" style="display:block">Signed in as ${esc(s.username)}</span></span>
      <button class="btn btn-sm" data-pw-change="${s.account}">Change password</button></div></div>
    <div data-pw-slot="${s.account}"></div>
    <div data-quota="${s.account}">${quotaHtml(quotaCache[s.account])}</div>
    <h4>Sending</h4>
    <p class="hint" style="margin:-.3rem 0 .6rem">New mail goes out through the default. To use another server for one address, pick it in Writing → Send as.</p>
    <div class="smtp-list">${[s.own, ...s.servers].map((x) => serverRow(s, x)).join('')}</div>
    ${s.can_add ? `<div class="row" style="margin-top:.6rem"><button class="btn btn-sm" data-smtp-add="${s.account}">${icon('plus')}Add a sending server</button></div>
      <div class="smtp-form-slot" data-smtp-slot="${s.account}:new"></div>` : '<p class="hint">Your administrator doesn\'t allow adding other sending servers.</p>'}
  </section>`;
}

function smtpForm(s, x) {
  const own = x && x.id === 0;
  const isNew = !x;
  x = x || { label: '', host: '', port: '', security: 'starttls', auth: true, username: '', same_password: false };
  const sameChecked = isNew ? false : x.same_password;
  const keepHint = !isNew && !x.same_password ? 'Leave blank to keep the current one' : '';
  return `<form class="smtp-form" data-smtp-form="${s.account}:${isNew ? 'new' : x.id}">
    ${own ? `<p class="hint">${s.own.host ? `${esc(s.own.host)}:${esc(s.own.port)} · ${esc(secLabel(s.own.security))}, set up by your administrator.` : 'The server is set up by your administrator.'}</p>` : `
    <div class="field"><label>Name</label><input class="input" name="label" value="${esc(x.label)}" placeholder="e.g. Work relay" maxlength="60"></div>
    <div class="grid-3"><div class="field"><label>Server</label><input class="input" name="host" value="${esc(x.host)}" placeholder="smtp.example.com" required></div>
      <div class="field"><label>Port</label><input class="input" name="port" type="number" min="1" max="65535" value="${esc(x.port)}" placeholder="587"></div>
      <div class="field"><label>Security</label><select class="input" name="security">${SECURITY.map(([v, l]) => `<option value="${v}"${x.security === v ? ' selected' : ''}>${l}</option>`).join('')}</select></div></div>
    <label class="check-line"><input type="checkbox" name="auth" ${x.auth ? 'checked' : ''}> Sign in to this server</label>`}
    <div class="smtp-auth" ${x.auth || own ? '' : 'hidden'}>
      <div class="field"><label>Username</label><input class="input" name="username" value="${esc(x.username)}" placeholder="${esc(s.username)}" autocomplete="off"></div>
      <label class="check-line"><input type="checkbox" name="same_password" ${sameChecked ? 'checked' : ''}> Use the same password as for reading mail</label>
      <div class="field smtp-pw" ${sameChecked ? 'hidden' : ''}><label>Sending password</label><input class="input" name="password" type="password" autocomplete="new-password" placeholder="${keepHint}"></div>
      ${own ? '' : `<div class="field smtp-cur" ${sameChecked ? '' : 'hidden'}><label>Your mail password</label><input class="input" name="current_password" type="password" autocomplete="current-password" placeholder="${!isNew && x.same_password ? 'Only needed if the server changes' : ''}">
        <p class="hint">FukuMail asks for it before sharing it with another server.</p></div>`}
    </div>
    ${isNew ? '<label class="check-line"><input type="checkbox" name="default"> Make it the default</label>' : ''}
    <div class="row"><button class="btn btn-primary btn-sm">${isNew ? 'Check and add' : 'Check and save'}</button><button type="button" class="btn btn-sm btn-ghost" data-smtp-cancel>Cancel</button>
      <span class="hint">FukuMail signs in once to check it; nothing is sent.</span></div>
  </form>`;
}

function pwForm(accId) {
  return `<form class="smtp-form" data-pw-form="${accId}">
    <div class="field"><label>New mail password</label><input class="input" name="password" type="password" autocomplete="new-password" required></div>
    <p class="hint">Changed your password at your mail provider? Enter the new one so FukuMail can keep reading your mail. FukuMail checks it with the server first.</p>
    <div class="row"><button class="btn btn-primary btn-sm">Check and save</button><button type="button" class="btn btn-sm btn-ghost" data-smtp-cancel>Cancel</button></div></form>`;
}

async function accountsClick(app, body, e) {
  const closeForms = () => $$('.smtp-form-slot, [data-pw-slot]', body).forEach((el) => { el.innerHTML = ''; });
  const pw = e.target.closest('[data-pw-change]');
  if (pw) {
    closeForms();
    const slot = $(`[data-pw-slot="${pw.dataset.pwChange}"]`, body);
    slot.innerHTML = pwForm(pw.dataset.pwChange);
    $('input', slot).focus();
    return true;
  }
  const add = e.target.closest('[data-smtp-add]');
  const edit = e.target.closest('[data-smtp-edit]');
  if (add || edit) {
    closeForms();
    const [accId, sid] = (add ? `${add.dataset.smtpAdd}:new` : edit.dataset.smtpEdit).split(':');
    const s = sendingCache[accId];
    const x = sid === 'new' ? null : Number(sid) === 0 ? s.own : s.servers.find((y) => String(y.id) === sid);
    const slot = $(`[data-smtp-slot="${accId}:${sid}"]`, body);
    slot.innerHTML = smtpForm(s, x);
    $('input', slot)?.focus();
    return true;
  }
  if (e.target.closest('[data-smtp-cancel]')) { closeForms(); return true; }
  const del = e.target.closest('[data-smtp-del]');
  if (del) {
    const [accId, sid] = del.dataset.smtpDel.split(':');
    const x = sendingCache[accId].servers.find((y) => String(y.id) === sid);
    if (!confirm(`Remove the sending server “${x?.label}”? Addresses that used it go back to the default.`)) return true;
    try {
      rememberServers(app, await api(`/api/accounts/${accId}/smtp/${sid}`, { method: 'DELETE' }));
      $(`[data-acc="${accId}"]`, body).outerHTML = accountHtml(sendingCache[accId], Object.keys(sendingCache).length > 1);
      toast('Sending server removed');
    } catch (err) { toast(err.message, { error: true }); }
    return true;
  }
  return false;
}

async function accountsChange(app, body, e) {
  const t = e.target;
  const form = t.closest('.smtp-form');
  if (form && t.name === 'same_password') {
    $('.smtp-pw', form).hidden = t.checked;
    const cur = $('.smtp-cur', form);
    if (cur) cur.hidden = !t.checked;
    $(t.checked ? '.smtp-cur input' : '.smtp-pw input', form)?.focus();
    return true;
  }
  if (form && t.name === 'auth') { $('.smtp-auth', form).hidden = !t.checked; return true; }
  if (t.dataset.smtpDefault) {
    const accId = t.dataset.smtpDefault;
    try {
      rememberServers(app, await api(`/api/accounts/${accId}/smtp-default`, { method: 'PUT', body: { id: Number(t.value) } }));
      $(`[data-acc="${accId}"]`, body).outerHTML = accountHtml(sendingCache[accId], Object.keys(sendingCache).length > 1);
      toast('Default sending server changed');
    } catch (err) { toast(err.message, { error: true }); }
    return true;
  }
  return false;
}

async function accountsSubmit(app, body, e) {
  const form = e.target;
  if (!form.dataset.smtpForm && !form.dataset.pwForm) return false;
  e.preventDefault();
  const btn = $('button.btn-primary', form);
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Checking…';
  try {
    const f = Object.fromEntries(new FormData(form));
    let res;
    if (form.dataset.pwForm) {
      res = await api(`/api/accounts/${form.dataset.pwForm}/password`, { method: 'PUT', body: { password: f.password } });
      toast(res.sessions_ended ? 'Mail password saved. Your other devices were signed out.' : 'Mail password saved');
    } else {
      const [accId, sid] = form.dataset.smtpForm.split(':');
      const data = { ...f, auth: sid === '0' ? true : !!f.auth, same_password: !!f.same_password, default: !!f.default, port: Number(f.port) || 0 };
      if (sid === '0') res = await api(`/api/accounts/${accId}/smtp/0`, { method: 'PUT', body: { username: f.username || '', same_password: !!f.same_password, password: f.password || '' } });
      else if (sid === 'new') res = await api(`/api/accounts/${accId}/smtp`, { method: 'POST', body: data });
      else res = await api(`/api/accounts/${accId}/smtp/${sid}`, { method: 'PUT', body: data });
      toast(sid === 'new' ? 'Sending server added' : 'Saved');
    }
    rememberServers(app, res);
    $(`[data-acc="${res.account}"]`, body).outerHTML = accountHtml(sendingCache[res.account], Object.keys(sendingCache).length > 1);
  } catch (err) {
    btn.disabled = false;
    btn.textContent = label;
    let note = $('.smtp-error', form);
    if (!note) { note = document.createElement('div'); note.className = 'smtp-error'; form.prepend(note); }
    note.textContent = err.message;
  }
  return true;
}

/* ---- Folders & actions ---- */
function folderSelect(acc, role, value) {
  const opts = (acc.folders || []).filter((f) => f.role !== 'drafts' && f.role !== 'sent' && (role === 'trash' || f.role !== 'inbox'));
  return `<select class="input select-sm" data-action-acc="${acc.id}" data-action-role="${role}" aria-label="${role} folder">
    <option value="">Automatic${(() => { const f = (acc.folders || []).find((x) => x.role === role); return f ? ` (${esc(f.path)})` : ''; })()}</option>
    ${opts.map((f) => `<option value="${esc(f.id)}"${f.id === value ? ' selected' : ''}>${esc(f.path)}</option>`).join('')}</select>`;
}

function actionsHtml(app) {
  const all = app.prefs.folder_actions || {};
  return app.state.accounts.map((acc) => {
    const a = all[String(acc.id)] || {};
    const multi = app.state.accounts.length > 1;
    return `${multi ? `<h4>${esc(acc.email)}</h4>` : ''}
      ${setting('Archive moves messages to', '', folderSelect(acc, 'archive', a.archive))}
      ${setting('Junk moves messages to', 'Not junk moves them back to the Inbox', folderSelect(acc, 'junk', a.junk))}
      ${setting('Teach the server’s spam filter', 'Marks messages $Junk / $NotJunk (Dovecot, rspamd and others learn from it)', `<label class="switch"><input type="checkbox" data-action-acc="${acc.id}" data-action-role="junk_keywords" ${a.junk_keywords !== false ? 'checked' : ''}><span class="track"></span></label>`)}
      ${setting('Delete', '', `<div class="segmented" role="group">${[['trash', 'Move to Trash'], ['permanent', 'Delete for good']].map(([v, l]) =>
        `<button type="button" data-action-acc="${acc.id}" data-action-role="delete" data-value="${v}" aria-pressed="${(a.delete || 'trash') === v}">${l}</button>`).join('')}</div>`)}
      ${(a.delete || 'trash') === 'trash' ? setting('Trash folder', '', folderSelect(acc, 'trash', a.trash)) : ''}`;
  }).join('') || '<p class="faint">No mail account yet.</p>';
}

function sidebarHtml(app) {
  const hidden = new Set(app.prefs.folders_hidden || []);
  const multi = app.state.accounts.length > 1;
  return app.state.accounts.map((acc) => {
    // Same order and nesting as the sidebar. Inbox can't be hidden; it's listed so its subfolders have a parent.
    const { roots, kids } = app.folderTree(acc);
    const row = (f, level) => {
      const key = app.folderKey(acc.id, f.id);
      const inbox = f.role === 'inbox';
      return `<label class="folder-vis-row" style="padding-left:${0.4 + level * 1.1}rem"><input type="checkbox" ${inbox ? 'checked disabled' : `data-folder-vis="${esc(key)}" ${hidden.has(key) ? '' : 'checked'}`}><span>${esc(inbox ? 'Inbox' : f.name)}</span></label>`
        + (kids.get(f) || []).map((c) => row(c, level + 1)).join('');
    };
    return `${multi ? `<div class="hint">${esc(acc.email)}</div>` : ''}<div class="folder-vis">${roots.map((f) => row(f, 0)).join('')}</div>`;
  }).join('');
}

function setAction(app, accId, role, value) {
  const all = { ...(app.prefs.folder_actions || {}) };
  const a = { ...(all[String(accId)] || {}) };
  if (value === '' || value === undefined) delete a[role]; else a[role] = value;
  all[String(accId)] = a;
  app.setPref('folder_actions', all);
}

/* ---- Identities & signatures ---- */
const uid = () => Math.random().toString(36).slice(2, 9);

function identList(app) {
  const p = app.prefs;
  if (p.identities?.length) return p.identities;
  return app.identities().map((i) => ({ ...i, id: i.id || uid() }));
}

function sigList(app) { return app.signatures().map((x) => ({ ...x })); }

// "Send through" choices: the default, then every account's sending servers (only shown
// when there is a choice to make).
function smtpChoices(app) {
  const accs = app.state.me.accounts || [];
  const all = accs.flatMap((a) => (a.smtp_servers || []).map((x) => ({ ...x, account: a.email })));
  if (all.length < 2) return null;
  const multi = accs.length > 1;
  return [{ id: '', label: 'Default sending server' }, ...all.map((x) => ({ id: String(x.id), label: multi ? `${x.label} (${x.account})` : x.label }))];
}

function identRows(app) {
  const sigs = sigList(app);
  const servers = smtpChoices(app);
  return identList(app).map((i) => `<div class="ident-row" data-ident="${esc(i.id)}">
    ${icon('user')}
    <input class="input" data-ident-field="name" value="${esc(i.name || '')}" placeholder="Name" aria-label="Name">
    <input class="input grow" data-ident-field="email" value="${esc(i.email || '')}" placeholder="you@example.com" aria-label="Email address">
    <input class="input" data-ident-field="reply_to" value="${esc(i.reply_to || '')}" placeholder="Reply-To (optional)" aria-label="Reply-To">
    <select class="input select-sm" data-ident-field="signature" aria-label="Signature"><option value="">No signature</option>${sigs.map((x) => `<option value="${esc(x.id)}"${x.id === i.signature ? ' selected' : ''}>${esc(x.name || 'Signature')}</option>`).join('')}</select>
    ${servers ? `<select class="input select-sm" data-ident-field="smtp" aria-label="Send through" data-tip="Send through">${servers.map((x) => `<option value="${esc(x.id)}"${String(i.smtp || '') === x.id ? ' selected' : ''}>${esc(x.label)}</option>`).join('')}</select>` : ''}
    <button class="btn btn-sm${i.default ? ' btn-primary' : ''}" data-ident-default="${esc(i.id)}" title="Use for new messages">${i.default ? 'Default' : 'Make default'}</button>
    <button class="icon-btn danger" data-ident-del="${esc(i.id)}" aria-label="Remove">${icon('trash')}</button></div>`).join('');
}

function sigRows(app) {
  const list = sigList(app);
  if (!list.length) return '<p class="faint">No signatures yet.</p>';
  return list.map((x) => `<div class="sig-row" data-sigid="${esc(x.id)}">
    <div class="row"><input class="input" data-sig-field="name" value="${esc(x.name || '')}" placeholder="Name, e.g. Work" aria-label="Signature name">
    <span class="grow"></span><button class="icon-btn danger" data-sig-del="${esc(x.id)}" aria-label="Remove signature">${icon('trash')}</button></div>
    <textarea class="textarea" data-sig-field="text" placeholder="Your signature" aria-label="Signature text">${esc(x.text || '')}</textarea></div>`).join('');
}

function saveIdentities(app, body, mutate) {
  const list = identList(app).map((i) => {
    const row = body.querySelector(`[data-ident="${CSS.escape(i.id)}"]`);
    if (!row) return i;
    const v = (f) => row.querySelector(`[data-ident-field="${f}"]`)?.value ?? i[f];
    return { ...i, name: v('name').trim(), email: v('email').trim(), reply_to: v('reply_to').trim(), signature: v('signature'), smtp: v('smtp') || '' };
  });
  const next = mutate ? mutate(list) : list;
  if (next.length && !next.some((i) => i.default)) next[0].default = true;
  app.setPref('identities', next);
  return next;
}

function saveSignatures(app, body, mutate) {
  const list = sigList(app).map((x) => {
    const row = body.querySelector(`[data-sigid="${CSS.escape(x.id)}"]`);
    if (!row) return x;
    return { ...x, name: row.querySelector('[data-sig-field="name"]').value, text: row.querySelector('[data-sig-field="text"]').value };
  });
  const next = mutate ? mutate(list) : list;
  app.setPref('signatures', next);
  if (!next.length) app.setPref('signature', '');
  return next;
}

// "Firefox on Linux" from a User-Agent, good enough to tell your devices apart.
function deviceName(ua) {
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
    : /Safari\//.test(ua) ? 'Safari' : '';
  const os = /iPhone|iPad/.test(ua) ? 'iOS' : /Android/.test(ua) ? 'Android' : /Mac OS X/.test(ua) ? 'macOS'
    : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : '';
  return browser && os ? `${browser} on ${os}` : browser || os || 'Unknown device';
}

async function loadSessions(body) {
  const host = $('#sess-list', body);
  try {
    const { sessions } = await api('/api/me/sessions');
    host.innerHTML = sessions.map((s) => `<div>${icon(/iOS|Android/.test(deviceName(s.user_agent)) ? 'smartphone' : 'monitor')}
      <span class="grow" title="${esc(s.user_agent)}">${esc(deviceName(s.user_agent))}${s.current ? ' <span class="pill ok">this device</span>' : ''}</span>
      <span class="hint">since ${esc(shortDate(s.created_at))}</span></div>`).join('') || '<div class="faint">Only here</div>';
    $('[data-sign-out-others]', body).hidden = !sessions.some((s) => !s.current);
  } catch (e) { host.innerHTML = `<div class="faint">${esc(e.message)}</div>`; }
}

const TOKEN_LEVELS = [['counts', 'Counts only'], ['read', 'Read'], ['change', 'Read and change'], ['send', 'Send']];
const TOKEN_HINTS = {
  counts: 'Counts only: unread counts for a dashboard (GET /api/unread), nothing else.',
  read: 'Read: list, search and read mail, contacts and calendars. It can\'t change anything.',
  change: 'Read and change: also tag, move, delete and draft mail, and add events and tasks. It can\'t send.',
  send: 'Send: everything above, plus sending, scheduling, filters and the vacation reply.',
};
const longDate = (t) => new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
const SOON = 14 * 86400;

function tokenRow(t) {
  const now = Date.now() / 1000;
  const ends = !t.expires_at ? '' : t.expired ? '<span class="pill bad">expired</span>'
    : `<span class="${t.expires_at - now < SOON ? 'tok-soon' : ''}">ends ${esc(longDate(t.expires_at))}</span>`;
  const renew = t.expired || t.migrated || (t.expires_at && t.expires_at - now < SOON);
  return `<div class="tok-row">${icon('key')}<span class="grow tok-main"><span class="tok-title">${esc(t.name)} <span class="faint">${esc(t.prefix)}…</span>
      <span class="pill${t.access === 'send' ? ' warn' : ''}">${esc(t.label)}</span></span>
      <span class="hint">${ends}${ends ? ' · ' : ''}${t.last_used ? 'used ' + esc(shortDate(t.last_used)) : 'never used'}</span>
      ${t.migrated ? '<span class="hint">Made before token levels: it keeps what it could do, for 90 days from the update. Renew it to keep it longer.</span>' : ''}</span>
    <span class="tok-acts">${renew ? `<button class="btn btn-sm" data-renew="${t.id}">Renew</button>` : ''}
      <button class="btn btn-sm btn-danger" data-revoke="${t.id}">Revoke</button></span></div>`;
}

async function loadTokens(body) {
  const host = $('#tok-list', body);
  try {
    const { tokens } = await api('/api/tokens');
    host.innerHTML = tokens.length ? tokens.map(tokenRow).join('') : '<div class="faint">No tokens yet</div>';
  } catch (e) { host.innerHTML = `<div class="faint">${esc(e.message)}</div>`; }
  loadActivity(body);
}

function activityRow(a) {
  return `<div class="act-row">
    <span class="grow act-main"><span class="act-what"><b>${esc(a.action)}</b> <span class="faint">${esc(a.token_name)}</span>${a.ok ? '' : ' <span class="pill bad">refused</span>'}</span>
      ${a.target ? `<span class="hint act-target">${esc(a.target)}</span>` : ''}
      ${!a.ok && a.detail ? `<span class="hint act-why">${esc(a.detail)}</span>` : ''}</span>
    <span class="hint act-when">${esc(shortDate(a.at))}</span></div>`;
}

async function loadActivity(body) {
  const host = $('#tok-activity', body);
  if (!host) return;
  try {
    const { items } = await api('/api/tokens/activity?limit=50');
    host.innerHTML = items.length ? items.map(activityRow).join('') : '<div class="faint">Nothing yet</div>';
  } catch (e) { host.innerHTML = `<div class="faint">${esc(e.message)}</div>`; }
}

export function openSettings(app, tab) {
  // Phones: start at the list of sections, like the iPhone's Settings app, unless asked for one.
  const atList = !tab && matchMedia('(max-width: 760px)').matches;
  tab = tab || 'appearance';
  let dlg = $('#settings');
  if (!dlg) {
    dlg = document.createElement('dialog');
    dlg.id = 'settings';
    dlg.className = 'settings';
    document.body.append(dlg);
  }
  const tabs = [...TABS.slice(0, -2), ...app.settingsTabs, ...TABS.slice(-2)];
  dlg.innerHTML = `<div class="settings-wrap"><nav class="settings-nav"><div class="settings-nav-head"><h2>Settings</h2><button class="icon-btn only-phone" data-close aria-label="Close">${icon('x')}</button></div>
    ${tabs.map((t) => `<button class="nav-item" data-tab="${esc(t.id)}">${icon(t.icon || 'box')}<span class="label">${esc(t.label)}</span><span class="chev only-phone">${icon('back')}</span></button>`).join('')}
    </nav><button class="settings-back only-phone" data-settings-back>${icon('back')}<span>Settings</span></button><div class="settings-body"></div></div>`;
  dlg.classList.toggle('at-list', atList);
  const body = $('.settings-body', dlg);
  const show = (id) => {
    $$('[data-tab]', dlg).forEach((b) => b.classList.toggle('active', b.dataset.tab === id));
    render(app, id, body);
  };

  dlg.onsubmit = (e) => { accountsSubmit(app, body, e); };
  dlg.onclick = async (e) => {
    if (e.target === dlg) return dlg.close();
    if (await accountsClick(app, body, e)) return;
    if (e.target.closest('[data-settings-back]')) return dlg.classList.add('at-list');
    const t = e.target.closest('[data-tab]');
    if (t) { dlg.classList.remove('at-list'); return show(t.dataset.tab); }
    if (e.target.closest('[data-close]')) return dlg.close();
    const theme = e.target.closest('[data-theme]');
    if (theme) {
      app.setPref('theme', theme.dataset.theme);
      const t = (app.state.me.themes || []).find((x) => x.id === theme.dataset.theme);
      if (t) app.setPref(t.mode === 'dark' ? 'theme_dark' : 'theme_light', t.id);  // the light/dark toggle remembers it
      const y = body.scrollTop;
      render(app, 'appearance', body);                // the light/dark pair above follows the pick
      body.scrollTop = y;
      return;
    }
    const actBtn = e.target.closest('button[data-action-role]');
    if (actBtn) {
      setAction(app, actBtn.dataset.actionAcc, actBtn.dataset.actionRole, actBtn.dataset.value === 'trash' ? '' : actBtn.dataset.value);
      return render(app, 'actions', body);
    }
    const rowAct = e.target.closest('[data-row-action]');
    if (rowAct) {
      const cur = new Set(app.prefs.row_actions || ['archive', 'trash', 'read', 'flag']);
      cur.has(rowAct.dataset.rowAction) ? cur.delete(rowAct.dataset.rowAction) : cur.add(rowAct.dataset.rowAction);
      const order = ['archive', 'junk', 'trash', 'read', 'flag'];
      app.setPref('row_actions', order.filter((k) => cur.has(k)));
      rowAct.setAttribute('aria-pressed', cur.has(rowAct.dataset.rowAction));
      app.renderList();
      return;
    }
    if (e.target.closest('[data-ident-add]')) {
      saveIdentities(app, body, (l) => [...l, { id: uid(), name: app.prefs.display_name || '', email: '', reply_to: '', signature: '', default: false }]);
      $('#ident-list', body).innerHTML = identRows(app);
      $$('#ident-list [data-ident-field="email"]', body).pop()?.focus();
      return;
    }
    const idDel = e.target.closest('[data-ident-del]');
    if (idDel) {
      saveIdentities(app, body, (l) => l.filter((i) => i.id !== idDel.dataset.identDel));
      $('#ident-list', body).innerHTML = identRows(app);
      return;
    }
    const idDef = e.target.closest('[data-ident-default]');
    if (idDef) {
      saveIdentities(app, body, (l) => l.map((i) => ({ ...i, default: i.id === idDef.dataset.identDefault })));
      $('#ident-list', body).innerHTML = identRows(app);
      return;
    }
    if (e.target.closest('[data-sig-add]')) {
      saveSignatures(app, body, (l) => [...l, { id: uid(), name: l.length ? '' : 'Signature', text: '' }]);
      $('#sig-list', body).innerHTML = sigRows(app);
      $('#ident-list', body).innerHTML = identRows(app);
      $$('#sig-list textarea', body).pop()?.focus();
      return;
    }
    const sgDel = e.target.closest('[data-sig-del]');
    if (sgDel) {
      saveSignatures(app, body, (l) => l.filter((x) => x.id !== sgDel.dataset.sigDel));
      $('#sig-list', body).innerHTML = sigRows(app);
      $('#ident-list', body).innerHTML = identRows(app);
      return;
    }
    const segBtn = e.target.closest('button[data-pref]');
    if (segBtn) {
      app.setPref(segBtn.dataset.pref, segBtn.dataset.value);
      $$(`button[data-pref="${segBtn.dataset.pref}"]`, dlg).forEach((b) => b.setAttribute('aria-pressed', b === segBtn));
      return;
    }
    if (e.target.closest('[data-new-token]')) {
      try {
        const name = $('#tok-name', dlg).value || 'API token';
        const access = $('#tok-level', dlg).value;
        const days = Number($('#tok-days', dlg).value);
        if (access === 'send' && !confirm('This token will be able to send mail as you. Create it?')) return;
        const { token } = await api('/api/tokens', { method: 'POST', body: { name, access, days } });
        $('#tok-name', dlg).value = '';
        $('#tok-new', dlg).innerHTML = `<div class="token-new"><strong>Copy this token now</strong>, it won't be shown again:<div class="code" style="margin-top:.5rem">${esc(token)}</div></div>`;
        navigator.clipboard?.writeText(token).then(() => toast('Token copied')).catch(() => {});
        loadTokens(body);
      } catch (err) { toast(err.message, { error: true }); }
      return;
    }
    const rn = e.target.closest('[data-renew]');
    if (rn) {
      try {
        const { expires_at: until } = await api(`/api/tokens/${rn.dataset.renew}/renew`, { method: 'POST', body: { days: 90 } });
        toast(`Renewed until ${longDate(until)}`);
      } catch (err) { toast(err.message, { error: true }); }
      loadTokens(body);
      return;
    }
    const rv = e.target.closest('[data-revoke]');
    if (rv && confirm('Revoke this token? Anything using it stops working.')) {
      await api(`/api/tokens/${rv.dataset.revoke}`, { method: 'DELETE' });
      loadTokens(body);
      return;
    }
    if (e.target.closest('[data-clear-cache]')) {
      if ('caches' in window) for (const k of await caches.keys()) if (k.includes('api')) await caches.delete(k);
      toast('Saved messages cleared from this device');
      return;
    }
    if (e.target.closest('[data-sign-out-others]')) {
      if (!confirm('Sign out on every other device? You stay signed in here.')) return;
      try {
        const { ended } = await api('/api/me/sessions/sign-out-others', { method: 'POST' });
        toast(ended === 1 ? 'Signed out on 1 other device' : `Signed out on ${ended} other devices`);
        loadSessions(body);
      } catch (err) { toast(err.message, { error: true }); }
      return;
    }
    if (e.target.closest('[data-logout]')) {
      await api('/api/logout', { method: 'POST' }).catch(() => {});
      if ('caches' in window) for (const k of await caches.keys()) await caches.delete(k);
      localStorage.removeItem('fukumail.me');
      location.href = '/login';
    }
  };
  dlg.oninput = (e) => {
    const t = e.target;
    if (t.dataset.pref === 'font_scale') app.setPref('font_scale', Number(t.value));
    if (t.dataset.prefText) app.setPref(t.dataset.prefText, t.value);
    if (t.dataset.prefText === 'theme_light' || t.dataset.prefText === 'theme_dark') {
      const y = body.scrollTop;
      render(app, 'appearance', body);                // the Match system card shows the light one
      body.scrollTop = y;
    }
    if (t.dataset.prefNum) app.setPref(t.dataset.prefNum, Number(t.value));
    if (t.dataset.identField && t.tagName !== 'SELECT') saveIdentities(app, body);
    if (t.dataset.sigField) saveSignatures(app, body);
  };
  dlg.onchange = async (e) => {
    const t = e.target;
    if (await accountsChange(app, body, e)) return;
    if (t.id === 'tok-level') { $('#tok-level-hint', dlg).textContent = TOKEN_HINTS[t.value]; return; }
    if (t.dataset.pref === 'mark_read_open') app.setPref('mark_read', t.checked ? 'open' : 'never');
    if (t.dataset.pref === 'confirm_delete') app.setPref('confirm_delete', t.checked);
    if (t.dataset.folderVis) {
      const set = new Set(app.prefs.folders_hidden || []);
      if (t.checked) set.delete(t.dataset.folderVis); else set.add(t.dataset.folderVis);
      app.setPref('folders_hidden', [...set]);
      app.renderSidebar();
    }
    if (t.dataset.actionRole === 'junk_keywords') setAction(app, t.dataset.actionAcc, 'junk_keywords', t.checked ? '' : false);
    else if (t.dataset.actionRole) setAction(app, t.dataset.actionAcc, t.dataset.actionRole, t.value);
    if (t.dataset.identField === 'signature' || t.dataset.identField === 'smtp') saveIdentities(app, body);
    if (t.dataset.sigField === 'name') $('#ident-list', body).innerHTML = identRows(app);
  };
  show(tab);
  if (!dlg.open) dlg.showModal();
}
