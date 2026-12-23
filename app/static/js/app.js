import { api, cached, qs } from './api.js';
import { icon, injectSprite, ROLE_ICONS } from './icons.js';
import { store } from './store.js';
import {
  $, $$, esc, decode, debounce, avatar, displayName, shortDate, longDate, fileSize, textToHtml, toast, menu,
  setClock, getClock, clockOptions, timeOf,
  closeMenu, hashIndex, installTooltips,
} from './util.js';
import { Composer } from './compose.js';
import { Editor, signatureHtml, textToHtml as editorHtml } from './editor.js';
import { openSettings } from './settings.js';

injectSprite();
installTooltips();

/* ======================================================================== state */
const S = {
  me: null,
  accounts: [],          // [{id, email, protocol, folders: [...], error}]
  tags: [],
  cur: { account: null, folder: 'INBOX', label: 'Inbox', role: 'inbox', view: null, query: '' },
  // raw: what the server returned; items: what is shown (after plugin list transforms)
  list: { raw: [], items: [], total: 0, q: '', loading: false, token: 0 },
  filters: new Set(),
  checked: new Set(),
  anchor: null,
  open: null,            // { key, item, msg }
  viewMode: 'html',
  focus: false,
  online: navigator.onLine,
  pending: new Map(),    // delayed (undoable) actions
};
const handlers = {};
const readerActions = [];
const views = [];
const dragOpen = { key: null, timer: null };
const settingsTabs = [];
const navSections = [];     // plugin sidebar sections: {id, title, items: [{label, icon, folder, account, query}]}
const folderMenuItems = []; // plugin items for the folder context menu: fn({account, folder, name, role, key}, anchor) -> [items]
const rowMenuItems = [];    // plugin items for a message's menu in the list: fn(row, items) -> [items]
const listTransforms = [];  // plugin functions items -> items (e.g. group conversations)
const interceptors = {};    // name -> [{fn, order}], lowest order first; any returning false cancels (e.g. beforeSend)
const plugins = {};
let composer = null;

const keyOf = (i) => `${i.account}|${i.folder}|${i.uid}`;
const el = {
  app: $('#app'), nav: $('#nav'), list: $('#list'), scroll: $('#list-scroll'), extra: $('#list-extra'), title: $('#list-title'), sub: $('#list-sub'),
  search: $('#search'), reader: $('#reader'), empty: $('#reader-empty'), host: $('#message-host'),
  viewHost: $('#view-host'), bulk: $('#bulk'), net: $('#net'), emptyBtn: $('#empty-btn'),
};

/* ======================================================================== events */
function on(evt, fn) { (handlers[evt] ||= []).push(fn); }
function emit(evt, data) {
  for (const fn of handlers[evt] || []) {
    try { fn(data); } catch (e) { console.error(`[fukumail] ${evt} handler failed`, e); }
  }
}

/* ======================================================================== prefs */
function prefs() { return S.me?.prefs || {}; }

// Changes made close together are merged into one save (a plain debounce would keep only
// the last key), and anything still pending is sent when the page is closed or reloaded.
let pendingPrefs = {};
const flushPrefs = () => {
  if (!Object.keys(pendingPrefs).length) return;
  const body = pendingPrefs;
  pendingPrefs = {};
  api('/api/me/prefs', { method: 'PUT', body }).catch(() => {});
};
const flushPrefsSoon = debounce(flushPrefs, 600);
const savePrefsRemote = (p) => { Object.assign(pendingPrefs, p); flushPrefsSoon(); };
window.addEventListener('pagehide', () => {
  if (!Object.keys(pendingPrefs).length) return;
  api('/api/me/prefs', { method: 'PUT', body: pendingPrefs, keepalive: true }).catch(() => {});
  pendingPrefs = {};
});

function setPref(key, value) {
  S.me.prefs = { ...prefs(), [key]: value };
  localStorage.setItem('fukumail.prefs', JSON.stringify(S.me.prefs));
  // The saved account draws the next start before the server answers: keep its prefs
  // current too, or plugins that read a pref as they start see the old value.
  try {
    const saved = JSON.parse(localStorage.getItem('fukumail.me') || 'null');
    if (saved) localStorage.setItem('fukumail.me', JSON.stringify({ ...saved, prefs: S.me.prefs }));
  } catch { /* unreadable: the next start asks the server */ }
  savePrefsRemote({ [key]: value });
  applyPrefs();
}

function applyPrefs() {
  const p = prefs();
  const root = document.documentElement;
  root.style.setProperty('--font-scale', p.font_scale || 1);
  document.body.classList.toggle('density-compact', p.density === 'compact');
  document.body.classList.toggle('reading-serif', p.reading_font === 'serif');
  applyPane();
  const link = $('#theme');
  const url = window.fukumailThemeUrl(p.theme || S.me?.app?.default_theme || 'auto', lightTheme(), darkTheme());
  if (!link.href.endsWith(url)) link.href = url;
  link.onload = syncThemeColor;
  syncThemeColor();
  const dark = themeMode() === 'dark';
  $('#theme-toggle').innerHTML = icon(dark ? 'sun' : 'moon');
  applyRail();
  // The time format changed: redraw what shows times (the list, the open message).
  if (setClock(p.time_format) && S.list) {
    if (!S.cur.view && S.list.items?.length) renderList();
    if (S.open?.msg) for (const w of document.querySelectorAll('.msg-meta .when')) w.textContent = longDate(S.open.msg.date);
    emit('clock', getClock());
  }
  resizeFrame();
}

// Safari and the home-screen app colour the status bar with theme-color: match the page.
function syncThemeColor() {
  const meta = document.querySelector('meta[name="theme-color"]');
  const bg = getComputedStyle(document.querySelector('.list-pane') || document.body).backgroundColor;
  if (meta && bg && bg !== 'rgba(0, 0, 0, 0)') meta.content = bg;
}

// The person's light and dark themes: Match system and the moon/sun button switch between them.
const lightTheme = () => prefs().theme_light || S.me?.app?.default_theme_light || 'light';
const darkTheme = () => prefs().theme_dark || S.me?.app?.default_theme_dark || 'dark';

function themeMode() {
  const id = prefs().theme || S.me?.app?.default_theme || 'auto';
  if (id === 'auto') return matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  return (S.me?.themes || []).find((t) => t.id === id)?.mode || 'light';
}

function fontStep(delta) {
  const cur = Number(prefs().font_scale || 1);
  const next = Math.min(1.6, Math.max(0.85, Math.round((cur + delta) * 100) / 100));
  setPref('font_scale', next);
  toast(`Text size ${Math.round(next * 100)}%`, { timeout: 1200 });
}

/* ======================================================================== sidebar */
function allFolders() { return S.accounts.flatMap((a) => (a.folders || []).map((f) => ({ ...f, account: a.id }))); }

function folderIcon(f) { return ROLE_ICONS[f.role] || 'folder'; }

function renderSidebar() {
  const multi = S.accounts.length > 1;
  let html = '';
  if (multi) {
    const unread = S.accounts.reduce((n, a) => n + ((a.folders || []).find((f) => f.role === 'inbox')?.unread || 0), 0);
    html += navItem({ folder: '__unified__', label: 'All inboxes', icon: 'layers', count: unread });
  }
  const folded = new Set(prefs().nav_collapsed || []);
  const hidden = new Set(prefs().folders_hidden || []);
  // Collapsed to icons, section titles aren't shown, so folded sections open (folded folders stay shut).
  const rail = isRail();
  const shutSection = (k) => !rail && folded.has(k);
  const navTitle = (key, text, extra = '') => `<div class="nav-title"><button class="nav-fold" data-fold="${esc(key)}" aria-expanded="${!folded.has(key)}" data-tip="${folded.has(key) ? 'Show' : 'Hide'} ${esc(text.toLowerCase())}">${icon('down')}<span>${esc(text)}</span></button>${extra}</div>`;
  const countable = (f) => (['sent', 'drafts', 'trash', 'archive'].includes(f.role) ? 0 : f.unread || 0);
  for (const acc of S.accounts) {
    const secKey = `acc:${acc.id}`;
    html += '<div class="nav-section">';
    html += navTitle(secKey, multi ? acc.email : 'Folders', `<button class="icon-btn" data-act="new-folder" data-account="${acc.id}" aria-label="New folder" data-tip="New folder">${icon('plus')}</button>`);
    if (acc.error) html += `<div class="nav-error">${esc(acc.error)}</div>`;
    if (shutSection(secKey)) { html += '</div>'; continue; }
    const { roots, kids } = folderTree(acc);
    const nested = kids.size > 0;
    let nHidden = 0;
    const below = (f) => (kids.get(f) || []).flatMap((c) => [c, ...below(c)]);
    const walk = (f, level, parentHidden) => {
      const key = folderKey(acc.id, f.id);
      const isHidden = parentHidden || hidden.has(key);
      if (hidden.has(key)) nHidden++;
      if (isHidden && !S.showHidden) return '';
      const ch = kids.get(f) || [];
      const shut = ch.length > 0 && folded.has(key);
      const count = countable(f) + (shut ? below(f).reduce((n, c) => n + countable(c), 0) : 0);
      let out = navItem({
        account: acc.id, folder: f.id, label: f.role === 'inbox' ? 'Inbox' : f.name, icon: folderIcon(f),
        count, depth: level, role: f.role, drop: true, cls: isHidden ? 'is-hidden' : '',
        caret: nested ? (ch.length ? (shut ? 'closed' : 'open') : 'empty') : '', fkey: key,
      });
      if (!shut) for (const c of ch) out += walk(c, level + 1, isHidden);
      return out;
    };
    for (const f of roots) html += walk(f, 0, false);
    if (nHidden) html += `<button class="nav-more" data-act="toggle-hidden">${icon(S.showHidden ? 'eyeoff' : 'eye')}<span>${S.showHidden ? 'Hide hidden folders' : `${nHidden} hidden folder${nHidden === 1 ? '' : 's'}`}</span></button>`;
    html += '</div>';
  }
  html += `<div class="nav-section">${navTitle('tags', 'Tags', `<button class="icon-btn" data-act="new-tag" aria-label="New tag">${icon('plus')}</button>`)}`;
  if (!shutSection('tags') && !S.tags.length) html += '<div class="nav-account">Drag messages here once you add a tag.</div>';
  for (const t of shutSection('tags') ? [] : S.tags) {
    html += `<button class="nav-item c${t.color % 8}" data-folder="__tag:${t.id}" data-tag="${t.id}" data-label="${esc(t.name)}">
      <span class="dot"></span><span class="label">${esc(t.name)}</span>${t.count ? `<span class="faint" style="font-size:.75rem">${t.count}</span>` : ''}</button>`;
  }
  html += '</div>';
  for (const sec of navSections) {
    const items = typeof sec.items === 'function' ? sec.items(appApi) : sec.items;
    if (!items?.length) continue;
    html += `<div class="nav-section" data-section="${esc(sec.id)}">${navTitle(`sec:${sec.id}`, sec.title, sec.action ? `<button class="icon-btn" data-section-act="${esc(sec.id)}" aria-label="${esc(sec.action.label)}">${icon(sec.action.icon || 'plus')}</button>` : '')}`;
    for (const it of shutSection(`sec:${sec.id}`) ? [] : items) {
      html += navItem({ account: it.account || '', folder: it.folder || '__all__', label: it.label, icon: it.icon || 'folder',
        count: it.count || 0, role: it.role || '', query: it.query || '', key: it.key || '' });
    }
    html += '</div>';
  }
  if (views.length) {
    html += `<div class="nav-section">${navTitle('apps', 'Apps')}`;
    for (const v of shutSection('apps') ? [] : views) {
      // A view may show a count (unread feed items…): `badge` is a number or a function returning one.
      let n = 0;
      try { n = Number(typeof v.badge === 'function' ? v.badge() : v.badge) || 0; } catch { n = 0; }
      html += `<button class="nav-item" data-view="${esc(v.id)}">${icon(v.icon || 'grid')}<span class="label">${esc(v.label)}</span>${n ? `<span class="count">${n > 999 ? '999+' : n}</span>` : ''}</button>`;
    }
    html += '</div>';
  }
  html += `<div class="nav-section" id="outbox-slot"></div>`;
  el.nav.innerHTML = html;
  if (rail) {
    // Only icons show: name (and unread count) on hover.
    for (const b of $$('.nav-item', el.nav)) {
      const name = b.querySelector('.label')?.textContent || b.dataset.label || '';
      const n = b.querySelector('.count')?.textContent;
      b.dataset.tip = n ? `${name} (${n})` : name;
      b.setAttribute('aria-label', b.dataset.tip);
    }
    const more = $('.nav-more', el.nav);
    if (more) more.dataset.tip = more.textContent.trim();
  }
  markActiveNav();
  renderOutbox();
  emit('sidebar', { el: el.nav });
}

/* ---- the sidebar collapsed to icons (wide screens; narrower ones use the drawer) ---- */
const isRail = () => !!prefs().nav_rail;

function applyRail() {
  const rail = isRail();
  el.app.classList.toggle('nav-rail', rail);
  const btn = $('#rail-btn');
  if (btn) {
    const label = rail ? 'Expand the sidebar' : 'Collapse the sidebar';
    btn.setAttribute('aria-label', label);
    btn.dataset.tip = `${label} ([)`;
    btn.setAttribute('aria-expanded', String(!rail));
  }
  $('#compose-btn')?.setAttribute('data-tip', rail ? 'New message' : '');
  if (!rail) $('#compose-btn')?.removeAttribute('data-tip');
}

function toggleRail(force) {
  const rail = force === undefined ? !isRail() : !!force;
  setPref('nav_rail', rail);
  applyRail();
  renderSidebar();
}

function navItem({ account = '', folder, label, icon: ic, count = 0, depth = 0, role = '', drop = false, query = '', key = '', cls = '', caret = '', fkey = '' }) {
  const pad = depth ? ` style="padding-left:${(caret ? 0.35 : 0.65) + depth * 0.9}rem"` : caret ? ' style="padding-left:.35rem"' : '';
  const toggle = caret === 'open' || caret === 'closed'
    ? `<span class="nav-caret ${caret}" data-caret="${esc(fkey)}" role="button" aria-label="${caret === 'open' ? 'Collapse' : 'Expand'}" aria-expanded="${caret === 'open'}">${icon('down')}</span>`
    : caret ? '<span class="nav-caret empty"></span>' : '';
  return `<button class="nav-item ${cls}" data-account="${account}" data-folder="${esc(folder)}" data-label="${esc(label)}" data-role="${role || ''}"${query ? ` data-query="${esc(query)}"` : ''}${key ? ` data-key="${esc(key)}"` : ''}${drop ? ' data-drop="1"' : ''}${fkey ? ` data-fkey="${esc(fkey)}"` : ''}${pad}>
    ${toggle}${icon(ic)}<span class="label">${esc(label)}</span>${count ? `<span class="count">${count}</span>` : ''}</button>`;
}

/* ---- folder tree: collapse, expand and hide ---- */
const folderKey = (account, id) => `${account}:${id}`;

// Parents and children by path, so subfolders sit under their parent (also under Inbox).
// A parent the server doesn't list (\Noselect) is skipped: its children hang off the next one up.
function folderTree(acc) {
  const list = acc.folders || [];
  const byPath = new Map(list.map((f) => [f.path, f]));
  const kids = new Map();
  const roots = [];
  for (const f of list) {
    let parent = null;
    let path = f.path;
    while (f.delim && !parent) {
      const i = path.lastIndexOf(f.delim);
      if (i <= 0) break;
      path = path.slice(0, i);
      parent = byPath.get(path) || null;
    }
    if (parent) { if (!kids.has(parent)) kids.set(parent, []); kids.get(parent).push(f); } else roots.push(f);
  }
  return { roots, kids };
}

function toggleFold(key, open) {
  const set = new Set(prefs().nav_collapsed || []);
  const shut = open === undefined ? !set.has(key) : !open;
  if (shut === set.has(key)) return;
  if (shut) set.add(key); else set.delete(key);
  setPref('nav_collapsed', [...set]);
  renderSidebar();
}

function setFolderHidden(key, hide) {
  const set = new Set(prefs().folders_hidden || []);
  if (hide) set.add(key); else set.delete(key);
  setPref('folders_hidden', [...set]);
  renderSidebar();
  if (hide && !S.showHidden) toast('Folder hidden. “Hidden folders” at the bottom of the list shows it again', { action: 'Undo', onAction: () => setFolderHidden(key, false) });
}

function markActiveNav() {
  for (const b of $$('.nav-item', el.nav)) {
    const active = S.cur.view ? b.dataset.view === S.cur.view
      : b.dataset.folder === S.cur.folder && (b.dataset.query || '') === (S.cur.query || '')
        && (String(b.dataset.account || '') === String(S.cur.account || '') || b.dataset.folder.startsWith('__'));
    b.classList.toggle('active', !!active);
  }
}

async function renderOutbox() {
  const slot = $('#outbox-slot');
  if (!slot) return;
  const queued = await store.all('outbox').catch(() => []);
  const drafts = await store.all('drafts').catch(() => []);
  let html = '';
  if (queued.length) html += `<button class="nav-item" data-act="outbox">${icon('cloud')}<span class="label">Outbox</span><span class="count">${queued.length}</span></button>`;
  const local = drafts.filter((d) => !composer || composer.id !== d.id);
  if (local.length) html += `<button class="nav-item" data-act="local-drafts">${icon('drafts')}<span class="label">Unsent drafts</span><span class="count">${local.length}</span></button>`;
  slot.innerHTML = html ? `<div class="nav-title"><span>On this device</span></div>${html}` : '';
}

async function loadFolders(pending) {
  try {
    const res = await (pending || api('/api/folders'));
    S.accounts = res.accounts;
  } catch (e) {
    if (!e.offline) toast(e.message, { error: true });
  }
  renderSidebar();
  updateTitle();
}

async function loadTags(pending) {
  try { S.tags = (await (pending || api('/api/tags'))).tags; } catch { /* offline */ }
}

function updateTitle() {
  const inbox = allFolders().filter((f) => f.role === 'inbox').reduce((n, f) => n + f.unread, 0);
  const name = S.me?.app?.name || 'FukuMail';
  document.title = inbox ? `(${inbox}) ${name}` : name;
}

/* ======================================================================== live updates */
// The server pushes `mail` events (GET /api/events) when a folder changes: new mail
// comes through IMAP IDLE within seconds, other folders within sync.active_seconds.
function canReloadList() {
  return !S.cur.view && !S.list.q && !S.filters.size && !el.scroll.scrollTop && !S.checked.size;
}

function refreshQuietly() {
  loadFolders();
  if (canReloadList()) loadList({ silent: true });
}

const liveFolders = debounce(() => loadFolders(), 700);
const liveList = debounce(() => loadList({ silent: true }), 300);

function onMailEvent(ev) {
  emit('mail', ev);
  liveFolders();
  const c = S.cur;
  const here = (String(c.account) === String(ev.account) && c.folder === ev.folder) || String(c.folder || '').startsWith('__');
  if (!here || c.view) return;
  if (canReloadList()) liveList();
  else if (ev.new) {
    toast(ev.new > 1 ? `${ev.new} new messages` : 'New message', {
      action: 'Show', onAction: () => { el.scroll.scrollTop = 0; loadList(); },
    });
  }
}

function startLive() {
  if (S.me.app.push === false || !('EventSource' in window)) return;
  const es = new EventSource('/api/events');
  es.addEventListener('hello', () => {
    if (S.live === false) { refreshQuietly(); flushOutbox(); }   // reconnected: catch up, send what waited
    S.live = true;
  });
  es.addEventListener('mail', (e) => {
    try { onMailEvent(JSON.parse(e.data)); } catch (err) { console.error('[fukumail] mail event', err); }
  });
  es.onerror = () => { S.live = false; };     // EventSource reconnects by itself
}

/* ======================================================================== list */
function buildQuery() {
  const parts = [S.cur.query ? `(${S.cur.query})` : '', S.list.q.trim()];
  for (const f of S.filters) if (f !== 'everywhere') parts.push(f);
  return parts.filter(Boolean).join(' ');
}

function listUrl(offset, limit = 50) {
  const q = buildQuery();
  const everywhere = S.filters.has('everywhere') && q;
  const folder = everywhere ? '__all__' : S.cur.folder;
  // "Search the mail server too" holds for this folder and query only.
  const deep = !!q && S.list.deepFor === `${S.cur.account}|${folder}|${q}`;
  return { q, url: '/api/messages?' + qs({ account: S.cur.account, folder, offset, limit, q, deep: deep ? 1 : undefined }), deep };
}

async function loadList({ append = false, silent = false } = {}) {
  if (S.cur.view) return;
  const token = ++S.list.token;
  // Messages waiting for their Undo time are still on the server's list.
  const offset = append ? S.list.raw.length + pendingHere() : 0;
  const { q, url, deep } = listUrl(offset);
  const use = (res) => {
    S.list.searched = !q ? '' : deep ? 'server' : res.local ? 'index' : '';
    const gone = pendingKeys();
    const have = new Set(append ? S.list.raw.map(keyOf) : []);      // new mail pushed some to the next page
    const fresh = res.items.filter((i) => !gone.has(keyOf(i)) && !have.has(keyOf(i)));
    const hidden = res.items.filter((i) => gone.has(keyOf(i))).length;
    S.list.raw = append ? S.list.raw.concat(fresh) : fresh;
    S.list.items = transform(S.list.raw);
    S.list.total = Math.max(0, res.total - Math.max(hidden, pendingHere()));
  };
  // A list saved on this device shows at once (no skeleton); the server's answer replaces it.
  let shown = false;
  if (!append && !silent) {
    const saved = await cached(url);
    if (token !== S.list.token) return;
    if (saved?.items) { use(saved); renderList(); shown = true; } else renderSkeleton();
  }
  S.list.loading = true;
  try {
    const res = await api(url);
    if (token !== S.list.token) return;
    use(res);
    if (res.errors?.length) toast(res.errors[0], { error: true });
  } catch (e) {
    if (token !== S.list.token) return;
    if (shown) {
      if (!e.offline) toast(e.message, { error: true });     // keep showing the saved list
    } else {
      if (!append) { S.list.raw = []; S.list.items = []; }
      S.list.error = e.offline ? 'You are offline, and this folder isn\'t saved on this device yet.' : e.message;
    }
  } finally {
    if (token === S.list.token) S.list.loading = false;
  }
  renderList();
  emit('list', { items: S.list.items, folder: S.cur });
  if (!append) prefetch();
}

/* Plugins may regroup the list (conversations). A shown item can carry `members`:
   every raw item it stands for; actions on it apply to all of them. */
function transform(raw) {
  let items = raw.slice();
  for (const fn of listTransforms) {
    try { items = fn(items, { folder: S.cur, app: appApi }) || items; } catch (e) { console.error('[fukumail] list transform failed', e); }
  }
  return items;
}

function expand(items) {
  const out = new Map();
  for (const i of items) for (const m of i.members || [i]) out.set(keyOf(m), m);
  return [...out.values()];
}

function renderSkeleton() {
  el.list.classList.add('skeleton');
  el.extra.innerHTML = '';
  el.list.innerHTML = Array.from({ length: 8 }, () =>
    `<li class="msg" aria-hidden="true"><div class="avatar" style="background:var(--surface-2)"></div><div><div class="bar" style="width:40%"></div><div class="bar" style="width:85%"></div><div class="bar" style="width:65%"></div></div></li>`).join('');
}

function rowHtml(i) {
  const key = keyOf(i);
  const isSent = S.cur.role === 'sent' || S.cur.role === 'drafts';
  const who = isSent && i.to?.length ? { name: 'To: ' + i.to.map(displayName).join(', '), email: i.to[0].email } : i.from;
  const tags = (i.tags || []).map((id) => S.tags.find((t) => t.id === id)).filter(Boolean);
  const cls = ['msg', i.seen ? '' : 'unread', S.open?.key === key ? 'selected' : '', S.checked.has(key) ? 'checked' : ''].join(' ');
  return `<li class="${cls}" data-key="${esc(key)}" draggable="true"${S.open?.key === key ? ' aria-current="true"' : ''}>
    ${avatar(who)}
    <div class="line1"><span class="from">${esc(displayName(who) || '(no sender)')}</span>${i.members?.length > 1 ? `<span class="thread-count" title="${i.members.length} messages in this conversation">${i.members.length}</span>` : ''}${i.flagged ? `<span class="flag">${icon('star')}</span>` : ''}${(i.marks || []).map((m) => `<span class="mark" title="${esc(m.label)}" aria-label="${esc(m.label)}">${icon(m.icon)}</span>`).join('')}<span class="date">${esc(shortDate(i.date))}</span></div>
    ${rowActionsHtml(i)}
    <div class="subject">${i.has_attachments ? icon('clip') : ''}${i.answered ? icon('reply') : ''}<span class="s">${esc(i.subject || '(no subject)')}</span></div>
    ${i.snippet ? `<div class="snippet">${esc(i.snippet)}</div>` : ''}
    ${tags.length ? `<div class="tags">${tags.map((t) => `<span class="chip c${t.color % 8}">${esc(t.name)}</span>`).join('')}</div>` : ''}
  </li>`;
}

const ROW_ACTIONS = {
  archive: ['archive', 'Archive'], trash: ['trash', 'Delete'], junk: ['junk', 'Junk'],
  read: ['mailopen', 'Read / unread'], flag: ['star', 'Flag'],
};

function rowActionsHtml(i) {
  const chosen = prefs().row_actions || ['archive', 'trash', 'read', 'flag'];
  if (!chosen.length) return '';
  return `<div class="row-actions">${chosen.filter((a) => ROW_ACTIONS[a]).map((a) => {
    let [ic, label] = ROW_ACTIONS[a];
    if (a === 'read') { ic = i.seen ? 'mail' : 'mailopen'; label = i.seen ? 'Mark unread' : 'Mark read'; }
    if (a === 'junk' && S.cur.role === 'junk') { ic = 'checkcircle'; label = 'Not junk'; }
    return `<button class="icon-btn${a === 'trash' ? ' danger' : ''}" data-row-act="${a}" aria-label="${label}" data-tip="${label}" draggable="false">${icon(ic, a === 'flag' && i.flagged ? 'i-fill' : '')}</button>`;
  }).join('')}</div>`;
}

// Under a search answered from FukuMail's index: offer the (slower) server search, which
// also looks inside attachments and every part of a message.
function searchNote() {
  if (S.list.searched === 'index') {
    return `<div class="list-note">Searched FukuMail's index of this folder.
      <button class="linkish" data-act="deep">Search the mail server too</button><span class="faint"> · slower, also looks inside attachments</span></div>`;
  }
  if (S.list.searched === 'server') return '<div class="list-note faint">Searched on the mail server.</div>';
  return '';
}

function renderList() {
  el.list.classList.remove('skeleton');
  const items = S.list.items;
  el.title.textContent = S.cur.label;
  el.sub.textContent = S.list.total ? `${S.list.total.toLocaleString()}` : '';
  renderEmptyButton();
  if (!items.length) {
    const searching = buildQuery();
    el.list.innerHTML = '';
    el.extra.innerHTML = `<div class="list-empty">
      <svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="46" fill="var(--p1-bg)"/><circle cx="84" cy="40" r="14" fill="var(--p4-bg)"/>
      <path d="M38 64c6 8 14 12 22 12s16-4 22-12" stroke="var(--p1-fg)" stroke-width="4" fill="none" stroke-linecap="round"/></svg>
      <div>${esc(S.list.error || (searching ? 'No messages match.' : 'All clear. Nothing here.'))}</div></div>${searchNote()}`;
    S.list.error = null;
    renderBulk();
    return;
  }
  el.list.innerHTML = items.map(rowHtml).join('');
  el.extra.innerHTML = (S.list.raw.length < S.list.total ? '<div class="list-foot"><button class="btn btn-sm" data-act="more">Load more</button></div>' : '') + searchNote();
  renderBulk();
}

function itemByKey(key) { return S.list.items.find((i) => keyOf(i) === key); }

function updateRow(item) {
  const li = el.list.querySelector(`[data-key="${CSS.escape(keyOf(item))}"]`);
  if (li) li.outerHTML = rowHtml(item);
}

function removeItems(keys) {
  const set = new Set(keys);
  const shown = (i) => (i.members || [i]).some((m) => set.has(keyOf(m)));
  const idx = S.list.items.findIndex(shown);
  S.list.raw = S.list.raw.filter((i) => !set.has(keyOf(i)));
  emit('removed', { keys: [...set] });
  S.list.items = transform(S.list.raw);
  S.list.total = Math.max(0, S.list.total - set.size);
  for (const k of keys) S.checked.delete(k);
  const wasOpen = S.open && set.has(S.open.key);
  renderList();
  if (wasOpen) {
    const after = prefs().after_action || 'next';
    const pos = after === 'previous' ? idx - 1 : idx;
    const next = after === 'list' ? null : S.list.items[Math.min(Math.max(pos, 0), S.list.items.length - 1)];
    if (next && matchMedia('(min-width: 761px)').matches) openMessage(next);
    else closeReader();
  }
}

/* selection & bulk actions */
function selection() {
  if (S.checked.size) return expand(S.list.items.filter((i) => S.checked.has(keyOf(i))));
  return S.open ? [S.open.item] : [];
}

// "Select all N" loads at most this many messages: enough for a search, not a whole mailbox.
const SELECT_MAX = 2000;

function renderBulk() {
  const n = S.checked.size;
  el.bulk.hidden = !n;
  if (!n) return;
  const all = S.list.items.length > 0 && S.list.items.every((i) => S.checked.has(keyOf(i)));
  const left = S.list.total - S.list.raw.length;
  const upTo = Math.min(S.list.total, SELECT_MAX);
  const more = S.selectingAll ? `<span class="bulk-more">${icon('refresh', 'spin')}Selecting ${upTo.toLocaleString()}…</span>`
    : all && left > 0 && S.list.raw.length < SELECT_MAX
      ? `<span class="bulk-more">All ${S.list.raw.length.toLocaleString()} shown are selected. <button class="linkish" data-act="select-everything">${S.list.total > SELECT_MAX
        ? `Select the first ${SELECT_MAX.toLocaleString()}` : `Select all ${S.list.total.toLocaleString()}`}${buildQuery() ? ' in this search' : ''}</button></span>`
      : '';
  el.bulk.innerHTML = `<button class="icon-btn" data-act="clear-check" aria-label="Clear selection" data-tip="Clear selection">${icon('x')}</button>
    <label class="bulk-all" data-tip="${all ? 'Select none' : 'Select all shown'}"><input type="checkbox" data-act="check-all" aria-label="${all ? 'Select none' : 'Select all shown'}"${all ? ' checked' : ''}></label>
    <span class="count">${n.toLocaleString()}<span class="count-word"> selected</span></span>
    <button class="icon-btn" data-act="archive" aria-label="Archive" data-tip="Archive">${icon('archive')}</button>
    ${junkButton()}
    <button class="icon-btn danger" data-act="trash" aria-label="Delete" data-tip="${esc(deleteLabel())}">${icon('trash')}</button>
    <button class="icon-btn" data-act="move" aria-label="Move to" data-tip="Move">${icon('folder')}</button>
    <button class="icon-btn" data-act="tag" aria-label="Tag" data-tip="Tag">${icon('tag')}</button>
    <button class="icon-btn" data-act="read" aria-label="Mark read" data-tip="Read / unread">${icon('mailopen')}</button>
    <button class="icon-btn" data-act="flag" aria-label="Flag" data-tip="Flag">${icon('star')}</button>${more}`;
  const box = $('[data-act="check-all"]', el.bulk);
  if (box) box.indeterminate = !all;
}

function toggleCheck(key, range = false) {
  if (range && S.anchor) {
    const keys = S.list.items.map(keyOf);
    const [a, b] = [keys.indexOf(S.anchor), keys.indexOf(key)].sort((x, y) => x - y);
    if (a >= 0 && b >= 0) keys.slice(a, b + 1).forEach((k) => S.checked.add(k));
  } else if (S.checked.has(key)) S.checked.delete(key);
  else S.checked.add(key);
  S.anchor = key;
  for (const li of $$('.msg', el.list)) li.classList.toggle('checked', S.checked.has(li.dataset.key));
  renderBulk();
}

// Everything shown, or nothing when everything shown is selected already.
function selectAll() {
  const all = S.list.items.map(keyOf);
  const every = all.length > 0 && all.every((k) => S.checked.has(k));
  S.checked = every ? new Set() : new Set(all);
  renderList();
}

/* Every message in this folder or search (up to SELECT_MAX): load the rest in pages, then
   select them all. Stops if the list changes meanwhile (another folder, a new search). */
async function selectEverything() {
  if (S.selectingAll) return;
  const token = S.list.token;
  const want = Math.min(S.list.total, SELECT_MAX);
  S.selectingAll = true;
  renderBulk();
  try {
    // The server's offset moves by what it returned, not by what was kept: messages
    // waiting to be deleted (Undo) are left out of the list but still counted there, so
    // the list's length would stall and ask for the same page again and again.
    let offset = S.list.raw.length;
    while (S.list.raw.length < want) {
      const res = await api(listUrl(offset, 200).url);
      if (token !== S.list.token) return;
      if (!res.items?.length) break;
      offset += res.items.length;
      const have = new Set(S.list.raw.map(keyOf));
      const gone = pendingKeys();
      S.list.raw = S.list.raw.concat(res.items.filter((i) => !have.has(keyOf(i)) && !gone.has(keyOf(i))));
    }
    if (S.list.raw.length > SELECT_MAX) S.list.raw = S.list.raw.slice(0, SELECT_MAX);
    S.list.items = transform(S.list.raw);
    S.checked = new Set(S.list.items.map(keyOf));
  } catch (e) {
    toast(e.message, { error: true });
  } finally {
    S.selectingAll = false;
  }
  if (token === S.list.token) renderList();
}

/* group items by account+folder for the API */
function groups(items) {
  const g = new Map();
  for (const i of items) {
    const k = `${i.account}|${i.folder}`;
    if (!g.has(k)) g.set(k, { account: i.account, folder: i.folder, uids: [] });
    g.get(k).uids.push(i.uid);
  }
  return [...g.values()];
}

/* Undoable actions: the row disappears now, the server is told after a short pause. */
function deferred(items, label, run) {
  if (!items.length) return;
  const keys = items.map(keyOf);
  const before = S.list.raw.slice();
  const where = listing();
  removeItems(keys);
  adjustUnread(items, -1);       // the sidebar badge drops at once, before the server is told
  const id = Math.random().toString(36).slice(2);
  const exec = async () => {
    if (!S.pending.has(id) || S.pending.get(id).sent) return;
    S.pending.get(id).sent = true;
    try { await run(); } catch (e) { handleOpError(e, run); }
    S.pending.delete(id);
    // Once the last pending action is done, reload the list and the counts from the server,
    // so the list fills up again and every count is exact.
    if (!S.pending.size) refreshAfterAction(); else refreshCountsSoon();
  };
  const timer = setTimeout(exec, 4500);
  S.pending.set(id, { timer, exec, keys, where, before });
  toast(label, {
    action: 'Undo', timeout: 4400,
    onAction: () => {
      // Told to the server already (the page was hidden meanwhile): too late.
      if (!S.pending.has(id) || S.pending.get(id).sent) { toast('Too late to undo: it\'s done already', { error: true }); return; }
      clearTimeout(timer);
      const mine = S.pending.get(id).before;
      S.pending.delete(id);
      // Others still waiting must know where these go, or a second Undo mixes up the order.
      for (const p of S.pending.values()) if (p.where === where) p.before = withRows(p.before, mine, keys);
      if (listing() === where) putBack(mine, keys);
      loadFolders();
    },
  });
}

// Which list is on screen: an Undo puts rows back only into the list they came from.
const listing = () => JSON.stringify([S.cur.view, S.cur.account, S.cur.folder, S.filters.has('everywhere'), buildQuery()]);

// How many messages of this list wait for their Undo time.
const pendingHere = () => [...S.pending.values()].filter((p) => p.where === listing()).reduce((n, p) => n + p.keys.length, 0);

// `rows` with the messages `keys` back where they were in `before`.
function withRows(rows, before, keys) {
  const back = new Set(keys);
  const have = new Set(rows.map(keyOf));
  const out = rows.slice();
  let pos = 0;
  for (const i of before) {
    const k = keyOf(i);
    if (have.has(k)) pos = out.findIndex((x) => keyOf(x) === k) + 1;
    else if (back.has(k)) { out.splice(pos, 0, i); pos += 1; }
  }
  return out;
}

// Put removed messages back among whatever the list holds by now.
function putBack(before, keys) {
  const raw = withRows(S.list.raw, before, keys);
  S.list.total += raw.length - S.list.raw.length;
  S.list.raw = raw;
  S.list.items = transform(raw);
  renderList();
}

// Messages removed by an action still waiting for its Undo time: a reload (live update,
// refresh, another action finishing) must not bring them back meanwhile.
function pendingKeys() {
  const out = new Set();
  for (const [, p] of S.pending) for (const k of p.keys || []) out.add(k);
  return out;
}

function adjustUnread(items, delta) {
  let changed = false;
  for (const i of items) {
    if (i.seen) continue;
    const f = S.accounts.find((a) => String(a.id) === String(i.account))?.folders?.find((x) => x.id === i.folder);
    if (f) { f.unread = Math.max(0, (f.unread || 0) + delta); changed = true; }
  }
  if (changed) { renderSidebar(); updateTitle(); }
}

function refreshAfterAction() {
  loadFolders();
  // Reload unless the person is busy with the list: ticking messages, or reading pages
  // they loaded further down (a reload would drop them).
  if (!S.cur.view && !S.checked.size && S.list.raw.length <= 50) loadList({ silent: true });
}

let leaving = false;
function flushPending() {
  leaving = true;                 // the page may be going away: the requests must outlive it
  for (const [, p] of S.pending) { clearTimeout(p.timer); p.exec(); }
  leaving = false;
}

async function handleOpError(e, retry) {
  if (e.offline && retry?.op) {
    await store.put('outbox', { kind: 'op', created: Date.now(), run: retry.op });
    toast('Offline: the change will sync when you reconnect.');
    renderOutbox();
  } else {
    toast(e.message, { error: true });
    loadList({ silent: true });
  }
}

function op(path, body) {
  // Browsers refuse keepalive for large requests (64 KB).
  const fn = () => api(path, { method: 'POST', body, keepalive: leaving && JSON.stringify(body).length < 60000 });
  fn.op = { path, body };
  return fn;
}

async function runOps(fns) {
  if (leaving) { await Promise.all(fns.map((fn) => fn().catch((e) => handleOpError(e, fn)))); return; }
  for (const fn of fns) {
    try { await fn(); } catch (e) { await handleOpError(e, fn); if (!e.offline) return; }
  }
}

/* Where Archive / Junk / Delete go is a per-account choice (Settings → Folders & actions). */
function actionPrefs(account) { return (prefs().folder_actions || {})[String(account)] || {}; }

function actionFolderName(account, role) {
  const chosen = actionPrefs(account)[role];
  const acc = S.accounts.find((a) => String(a.id) === String(account));
  const f = (acc?.folders || []).find((x) => (chosen ? x.id === chosen : x.role === role));
  return f ? (f.role === 'inbox' ? 'Inbox' : f.path || f.name) : { archive: 'Archive', junk: 'Junk', trash: 'Trash' }[role];
}

/* ---- Empty Trash / Empty Junk: delete everything in that folder for good ---- */
// [{account, folder}] the current folder stands for, when it is a Trash or Junk folder
// (the server's, or the one chosen in Settings → Folders & actions); [] otherwise.
function emptyTargets() {
  const { account, folder } = S.cur;
  if (!folder || buildQuery()) return [];
  const unified = /^__unified:(trash|junk)$/.exec(folder);
  if (unified) {
    return S.accounts.map((a) => {
      const chosen = actionPrefs(a.id)[unified[1]];
      const f = (a.folders || []).find((x) => (chosen ? x.id === chosen : x.role === unified[1]));
      return f && { account: a.id, folder: f.id, role: unified[1] };
    }).filter(Boolean);
  }
  if (folder.startsWith('__') || !account) return [];
  const acc = S.accounts.find((a) => String(a.id) === String(account));
  const serverRole = (acc?.folders || []).find((f) => f.id === folder)?.role;
  const role = ['trash', 'junk'].find((r) => actionPrefs(account)[r] === folder || serverRole === r);
  return role ? [{ account, folder, role }] : [];
}

function renderEmptyButton() {
  const targets = emptyTargets();
  const show = targets.length > 0 && S.list.total > 0;
  el.emptyBtn.hidden = !show;
  if (!show) return;
  const what = targets[0].role === 'junk' ? 'Junk' : 'Trash';
  el.emptyBtn.querySelector('span').textContent = `Empty ${what}`;
  el.emptyBtn.dataset.tip = `Delete all ${S.list.total.toLocaleString()} for good`;
  el.emptyBtn.setAttribute('aria-label', `Empty ${what}: delete every message in it for good`);
}

async function emptyFolder() {
  const targets = emptyTargets();
  if (!targets.length) return;
  const what = targets[0].role === 'junk' ? 'Junk' : 'Trash';
  const n = S.list.total;
  if (!confirm(`Delete all ${n.toLocaleString()} message${n === 1 ? '' : 's'} in ${what} for good? This can't be undone.`)) return;
  el.emptyBtn.disabled = true;
  let deleted = 0;
  try {
    for (const t of targets) {
      const res = await api('/api/folders/empty', { method: 'POST', body: { account: t.account, folder: t.folder } });
      deleted += res.deleted || 0;
    }
    toast(`${what} emptied: ${deleted.toLocaleString()} deleted`);
  } catch (e) {
    toast(e.message || `Couldn't empty ${what}`, { error: true });
  } finally {
    el.emptyBtn.disabled = false;
    if (S.open && targets.some((t) => t.folder === S.open.item?.folder)) closeReader();
    loadFolders();
    loadList();
  }
}

function isPermanent(items, force) {
  if (force) return true;
  return items.every((i) => actionPrefs(i.account).delete === 'permanent'
    || S.accounts.find((a) => a.id === i.account)?.folders?.find((f) => f.id === i.folder)?.role === 'trash'
    || (actionPrefs(i.account).trash && actionPrefs(i.account).trash === i.folder));
}

// "Archive" when the folder is called Archive, "Archive to Old mail" otherwise.
function verbTo(verb, name) {
  return !name || name.toLowerCase() === verb.toLowerCase() ? verb : `${verb} to ${name}`;
}

function deleteLabel() {
  const acc = S.cur.account || S.accounts[0]?.id;
  if (S.cur.role === 'trash' || actionPrefs(acc).delete === 'permanent') return 'Delete forever';
  return `Delete (to ${actionFolderName(acc, 'trash')})`;
}

function junkButton(cls = '') {
  return S.cur.role === 'junk'
    ? `<button class="icon-btn ${cls}" data-act="notjunk" aria-label="Not junk" data-tip="Not junk: back to Inbox">${icon('checkcircle')}</button>`
    : `<button class="icon-btn ${cls}" data-act="junk" aria-label="Junk" data-tip="Junk (to ${esc(actionFolderName(S.cur.account || S.accounts[0]?.id, 'junk'))})">${icon('junk')}</button>`;
}

function archive(items = selection()) {
  if (!items.length) return;
  const n = items.length;
  const where = actionFolderName(items[0].account, 'archive');
  deferred(items, n > 1 ? `${n} messages archived to ${where}` : `Archived to ${where}`,
    () => runOps(groups(items).map((g) => op('/api/messages/archive', g))));
}

const BIG = 50;      // deleting or junking this many at once asks first

function trash(items = selection(), { permanent = false } = {}) {
  if (!items.length) return;
  const n = items.length;
  const forever = isPermanent(items, permanent);
  if (forever && prefs().confirm_delete !== false
      && !confirm(n > 1 ? `Delete ${n} messages for good? This can't be undone on the server.` : 'Delete this message for good?')) return;
  if (!forever && n >= BIG && !confirm(`Move ${n.toLocaleString()} messages to ${actionFolderName(items[0].account, 'trash')}?`)) return;
  const label = forever ? (n > 1 ? `${n} messages deleted forever` : 'Deleted forever')
    : (n > 1 ? `${n} messages moved to ${actionFolderName(items[0].account, 'trash')}` : `Moved to ${actionFolderName(items[0].account, 'trash')}`);
  deferred(items, label,
    () => runOps(groups(items).map((g) => op('/api/messages/delete', { ...g, permanent: forever || undefined }))));
}

function junk(items = selection(), isJunk = true) {
  if (!items.length) return;
  const n = items.length;
  if (isJunk && n >= BIG && !confirm(`Move ${n.toLocaleString()} messages to ${actionFolderName(items[0].account, 'junk')}? It also teaches the junk filter.`)) return;
  const label = isJunk ? `${n > 1 ? `${n} messages` : 'Moved'} to ${actionFolderName(items[0].account, 'junk')}` : (n > 1 ? `${n} messages back in Inbox` : 'Not junk: back in Inbox');
  deferred(items, label, () => runOps(groups(items).map((g) => op(isJunk ? '/api/messages/junk' : '/api/messages/notjunk', g))));
}

function moveTo(dest, items = selection()) {
  if (!items.length) return;
  const label = allFolders().find((f) => f.id === dest.folder && f.account === dest.account)?.name || dest.folder;
  const movable = items.filter((i) => String(i.account) === String(dest.account) && i.folder !== dest.folder);
  if (!movable.length) return toast('Messages can only move within the same account');
  deferred(movable, `Moved to ${label}`,
    () => runOps(groups(movable).map((g) => op('/api/messages/move', { ...g, dest: dest.folder }))));
}

async function setFlag(flag, value, items = selection()) {
  items = expand(items);
  if (!items.length) return;
  const field = flag === '\\Seen' ? 'seen' : 'flagged';
  if (value === undefined) value = !items.every((i) => i[field]);
  for (const i of items) {
    i[field] = value;
    const raw = S.list.raw.find((x) => keyOf(x) === keyOf(i));
    if (raw) raw[field] = value;
    const li = S.list.items.find((x) => keyOf(x) === keyOf(i) || (x.members || []).some((m) => keyOf(m) === keyOf(i)));
    if (li) { if (keyOf(li) === keyOf(i) || field === 'seen' && li.members?.every((m) => m[field] === value)) li[field] = value; updateRow(li); }
  }
  if (S.open && items.some((i) => keyOf(i) === S.open.key)) {
    if (S.open.msg) S.open.msg[field] = value;        // null while it's still loading
    renderReaderBar();
  }
  await runOps(groups(items).map((g) => op('/api/messages/flags', { ...g, [value ? 'add' : 'remove']: [flag] })));
  refreshCountsSoon();
}

async function tagItems(tagId, add = true, items = selection()) {
  items = expand(items);
  if (!items.length) return;
  for (const i of items) {
    const set = new Set(i.tags || []);
    add ? set.add(tagId) : set.delete(tagId);
    i.tags = [...set];
    updateRow(i);
  }
  if (S.open && items.some((i) => keyOf(i) === S.open.key)) { S.open.msg.tags = S.open.item.tags; renderMessage(); }
  await runOps(groups(items).map((g) => op('/api/messages/tags', { ...g, [add ? 'add' : 'remove']: [String(tagId)] })));
  await loadTags();
  renderSidebar();
}

const refreshCountsSoon = debounce(loadFolders, 1500);

/* folder & tag pickers */
function moveMenu(anchor, items = selection()) {
  const acc = items[0]?.account;
  const input = document.createElement('input');
  input.className = 'input menu-input';
  input.placeholder = 'Find a folder…';
  const folders = allFolders().filter((f) => f.account === acc);
  const build = (filter = '') => [
    { element: input },
    ...folders.filter((f) => f.path.toLowerCase().includes(filter.toLowerCase())).map((f) => ({
      label: f.path, icon: folderIcon(f), active: f.id === items[0]?.folder,
      onClick: () => moveTo({ account: f.account, folder: f.id }, items),
    })),
    '-',
    { label: 'New folder…', icon: 'plus', onClick: () => newFolder(acc, items) },
  ];
  const m = menu(anchor, build());
  input.oninput = () => {
    const keep = input.value;
    menu(anchor, build(keep));
    const ni = $('.menu .menu-input');
    ni.value = keep; ni.focus();
    ni.oninput = input.oninput;
  };
  return m;
}

/* ---- folders: create, rename, delete (right-click a folder, or + above the list) ---- */
async function newFolder(account, items, parent) {
  const where = parent ? allFolders().find((x) => x.account === account && x.id === parent) : null;
  const name = prompt(where ? `New folder inside “${where.path}”` : 'New folder name');
  if (!name?.trim()) return;
  try {
    const res = await api('/api/folders', { method: 'POST', body: { account, name: name.trim(), parent: parent || null } });
    await loadFolders();
    const f = allFolders().find((x) => x.account === account && x.id === res.folder);
    if (f && items?.length) moveTo({ account, folder: f.id }, items);
    else toast(`Folder “${f?.path || name.trim()}” created`);
  } catch (e) { toast(e.message, { error: true }); }
}

async function renameFolder(account, folder) {
  const f = allFolders().find((x) => x.account === account && x.id === folder);
  if (!f) return;
  const name = prompt(`Rename “${f.path}” to`, f.name);
  if (!name?.trim() || name.trim() === f.name) return;
  try {
    const res = await api('/api/folders/rename', { method: 'POST', body: { account, folder, name: name.trim() } });
    S.me.prefs = (await api('/api/me')).prefs;      // Folders & actions may have followed the rename
    await loadFolders();
    if (String(S.cur.account) === String(account) && (S.cur.folder === folder || S.cur.folder.startsWith(folder + (f.delim || '/')))) {
      const now = allFolders().find((x) => x.account === account && x.id === res.folder + S.cur.folder.slice(folder.length));
      if (now) goFolder({ account, folder: now.id, label: now.name, role: now.role });
    }
    toast(`Renamed to “${name.trim()}”`);
  } catch (e) { toast(e.message, { error: true }); }
}

async function deleteFolder(account, folder) {
  const f = allFolders().find((x) => x.account === account && x.id === folder);
  if (!f) return;
  const what = f.total ? ` Its ${f.total.toLocaleString()} message${f.total === 1 ? '' : 's'} will be moved to ${actionFolderName(account, 'trash')}.` : '';
  if (!confirm(`Delete the folder “${f.path}”?${what}`)) return;
  try {
    const res = await api('/api/folders/delete', { method: 'POST', body: { account, folder } });
    if (String(S.cur.account) === String(account) && S.cur.folder === folder) {
      const inbox = allFolders().find((x) => x.account === account && x.role === 'inbox');
      if (inbox) goFolder({ account, folder: inbox.id, label: 'Inbox', role: 'inbox' });
    }
    await loadFolders();
    toast(res.moved ? `Folder deleted. ${res.moved.toLocaleString()} moved to ${actionFolderName(account, 'trash')}` : 'Folder deleted');
  } catch (e) { toast(e.message, { error: true }); }
}

function folderContextMenu(anchor, account, folder) {
  const f = allFolders().find((x) => x.account === account && x.id === folder);
  if (!f) return;
  const special = Boolean(f.role);
  const key = folderKey(account, folder);
  const acc = S.accounts.find((a) => a.id === account);
  const hasKids = acc && folderTree(acc).kids.has(f);
  const isHidden = (prefs().folders_hidden || []).includes(key);
  const items = [
    { label: 'Open', icon: folderIcon(f), onClick: () => goFolder({ account, folder, label: f.role === 'inbox' ? 'Inbox' : f.name, role: f.role }) },
    { label: 'New subfolder…', icon: 'plus', onClick: () => newFolder(account, null, folder) },
  ];
  if (hasKids) {
    const shut = (prefs().nav_collapsed || []).includes(key);
    items.push({ label: shut ? 'Expand' : 'Collapse', icon: 'down', onClick: () => toggleFold(key) });
  }
  if (f.role !== 'inbox') {
    items.push({ label: isHidden ? 'Show in sidebar' : 'Hide from sidebar', icon: isHidden ? 'eye' : 'eyeoff', onClick: () => setFolderHidden(key, !isHidden) });
  }
  for (const fn of folderMenuItems) {
    try { items.push(...(fn({ account, folder, name: f.name, role: f.role || '', key }, anchor) || [])); } catch (e) { console.error('[fukumail] folder menu item failed', e); }
  }
  if (!special) {
    items.push({ label: 'Rename…', icon: 'pen', onClick: () => renameFolder(account, folder) });
    items.push('-', { label: 'Delete folder…', icon: 'trash', danger: true, onClick: () => deleteFolder(account, folder) });
  } else {
    items.push('-', { title: 'Special folders can\'t be renamed or deleted' });
  }
  menu(anchor, items);
}

function tagMenu(anchor, items = selection()) {
  const has = (id) => items.length && items.every((i) => (i.tags || []).includes(id));
  menu(anchor, [
    { title: 'Tags' },
    ...S.tags.map((t) => ({
      label: t.name, html: `<span class="dot c${t.color % 8}"></span>`, hint: has(t.id) ? '✓' : '',
      onClick: () => tagItems(t.id, !has(t.id), items),
    })),
    '-',
    { label: 'New tag…', icon: 'plus', onClick: () => newTag(items) },
  ]);
}

async function newTag(items) {
  const name = prompt('Tag name');
  if (!name) return;
  try {
    const t = await api('/api/tags', { method: 'POST', body: { name } });
    await loadTags();
    renderSidebar();
    if (items?.length) tagItems(t.id, true, items);
  } catch (e) { toast(e.message, { error: true }); }
}

/* ======================================================================== reader */
const phone = () => matchMedia('(max-width: 760px)').matches;

/* Where an open message shows on screens wider than a phone: right of the list (the default),
   below it, or off: the list or the message, full width, like a phone. Phones always use one
   column, whatever is chosen. */
const PANES = [['right', 'paneright', 'Right of the list'], ['bottom', 'panebottom', 'Below the list'], ['off', 'paneoff', 'Off: full-width list']];
const pane = () => (['bottom', 'off'].includes(prefs().reading_pane) ? prefs().reading_pane : 'right');
// One column at a time: the list or the message (a phone, or the reading pane turned off).
const onePane = () => phone() || pane() === 'off';

function applyPane() {
  const app = $('#app');
  if (!app) return;
  const p = pane();
  app.classList.toggle('pane-bottom', p === 'bottom');
  app.classList.toggle('pane-off', p === 'off');
  const bar = $('#pane-resizer');
  if (bar) bar.setAttribute('aria-orientation', p === 'bottom' ? 'horizontal' : 'vertical');
  const btn = $('#pane-btn');
  if (btn) btn.innerHTML = icon(PANES.find(([v]) => v === p)[1]);
  // Turned off with nothing open: show the list, not an empty reader.
  if (p === 'off' && !S.open && !S.cur?.view) app.dataset.view = 'list';
}

/* The list's width (reading pane on the right) or height (below), dragged by its edge. Kept
   per device in the browser, not with the account: screens differ. Double-click resets. */
const SIZE_KEY = { right: 'fukumail.listWidth', bottom: 'fukumail.listHeight' };
const SIZE_VAR = { right: '--list-w', bottom: '--list-h' };

function applyListSize() {
  const app = $('#app');
  for (const p of ['right', 'bottom']) {
    let px = null;
    try { px = Number(localStorage.getItem(SIZE_KEY[p])) || null; } catch { /* storage off: the default */ }
    if (px) app.style.setProperty(SIZE_VAR[p], `${Math.round(px)}px`);
    else app.style.removeProperty(SIZE_VAR[p]);
  }
}

// A focusable separator says where it is (ARIA): the list's share of the room, in percent.
function resizerValue() {
  const bar = $('#pane-resizer');
  const app = $('#app');
  if (!bar || !app) return;
  const list = $('.list-pane').getBoundingClientRect();
  const room = pane() === 'bottom' ? app.clientHeight : app.clientWidth;
  const now = room ? Math.round(100 * (pane() === 'bottom' ? list.height : list.width) / room) : 0;
  bar.setAttribute('aria-valuenow', String(Math.min(100, Math.max(0, now))));
}

function saveListSize(p, px) {
  try {
    if (px) localStorage.setItem(SIZE_KEY[p], String(Math.round(px)));
    else localStorage.removeItem(SIZE_KEY[p]);
  } catch { /* storage off: it lasts until the page reloads */ }
  if (px) $('#app').style.setProperty(SIZE_VAR[p], `${Math.round(px)}px`);
  else applyListSize();
  setTimeout(resizerValue, 400);     // after the grid's animation
}

function bindPaneResizer() {
  const bar = $('#pane-resizer');
  const list = $('.list-pane');
  const size = (p) => (p === 'bottom' ? list.getBoundingClientRect().height : list.getBoundingClientRect().width);
  let drag = null;
  bar.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const p = pane();
    drag = { p, start: p === 'bottom' ? e.clientY : e.clientX, from: size(p) };
    bar.setPointerCapture(e.pointerId);
    document.body.classList.add('resizing-list');
  });
  bar.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const delta = (drag.p === 'bottom' ? e.clientY : e.clientX) - drag.start;
    $('#app').style.setProperty(SIZE_VAR[drag.p], `${Math.round(Math.max(120, drag.from + delta))}px`);
  });
  const end = () => {
    if (!drag) return;
    saveListSize(drag.p, size(drag.p));   // what the limits in app.css let it be
    drag = null;
    document.body.classList.remove('resizing-list');
  };
  bar.addEventListener('pointerup', end);
  bar.addEventListener('pointercancel', end);
  bar.addEventListener('dblclick', () => saveListSize(pane(), null));
  bar.addEventListener('focus', resizerValue);
  bar.addEventListener('keydown', (e) => {
    const p = pane();
    const step = { right: { ArrowLeft: -24, ArrowRight: 24 }, bottom: { ArrowUp: -24, ArrowDown: 24 } }[p]?.[e.key];
    if (e.key === 'Home') { e.preventDefault(); saveListSize(p, null); return; }
    if (!step) return;
    e.preventDefault();
    // The grid animates the change: save what was asked for, not the size halfway there.
    saveListSize(p, Math.max(120, size(p) + step));
  });
}

function paneMenu(anchor) {
  menu(anchor, [{ title: 'Reading pane' }, ...PANES.map(([v, ic, label]) =>
    ({ icon: ic, label, active: pane() === v, onClick: () => setPref('reading_pane', v) }))]);
}
let ownPop = false;   // a history.back() we started ourselves: its popstate has nothing left to do

function readerBack() {
  closeReader();
  toggleFocus(false);
}

function closeReader() {
  if (history.state?.fukumail === 'message') { ownPop = true; history.back(); }
  S.open = null;
  el.host.hidden = true;
  el.empty.hidden = false;
  el.app.dataset.view = 'list';
  for (const li of $$('.msg.selected', el.list)) li.classList.remove('selected');
}

let markTimer = null;
async function openMessage(item, { focusList = false } = {}) {
  if (!item) return;
  S.cur.view && leaveView();
  const key = keyOf(item);
  S.open = { key, item, msg: null };
  for (const li of $$('.msg', el.list)) {
    const sel = li.dataset.key === key;
    li.classList.toggle('selected', sel);
    if (sel) li.setAttribute('aria-current', 'true'); else li.removeAttribute('aria-current');
    if (sel && !focusList) li.scrollIntoView({ block: 'nearest' });
  }
  el.empty.hidden = true;
  el.host.hidden = false;
  el.app.dataset.view = 'message';
  if (onePane() && history.state?.fukumail !== 'message') history.pushState({ fukumail: 'message' }, '');
  el.host.innerHTML = `<div class="reader-bar" id="reader-bar"></div><div class="reader-scroll" id="reader-scroll"><div class="reader-inner" style="display:grid;place-items:center;min-height:40vh"><div class="spinner"></div></div></div>`;
  renderReaderBar();
  const url = '/api/message?' + qs({ account: item.account, folder: item.folder, uid: item.uid });
  const show = (m) => {
    S.open.msg = m;
    S.viewMode = prefs().view_mode === 'text' ? 'text' : 'html';
    renderMessage();
  };
  // A copy saved on this device (recent mail is saved ahead) shows at once. The server's
  // answer then updates it: only the toolbar when just the flags changed, so the message
  // doesn't redraw under the reader.
  const saved = await cached(url);
  if (S.open?.key !== key) return;
  if (saved) show(saved);
  let msg;
  try {
    msg = await api(url);
    if (S.open?.key !== key) return;
    const content = (m) => JSON.stringify({ ...m, flags: null, seen: null, flagged: null });
    if (!saved || content(saved) !== content(msg)) show(msg);
    else { S.open.msg = msg; renderReaderBar(); }
  } catch (e) {
    if (S.open?.key !== key) return;
    if (!saved) {
      $('#reader-scroll').innerHTML = `<div class="reader-empty"><div><h2>${e.offline ? 'Not available offline' : 'Couldn\'t open this message'}</h2><p>${esc(e.offline ? 'This message wasn\'t saved on this device before you went offline.' : e.message)}</p></div></div>`;
      return;
    }
    if (!e.offline) toast(e.message, { error: true });
    msg = saved;                                   // offline: the saved copy is the best there is
  }
  // Read or unread as the server says now (a saved copy may be older).
  clearTimeout(markTimer);
  if (!msg.seen && prefs().mark_read !== 'never') {
    markTimer = setTimeout(() => { if (S.open?.key === key) setFlag('\\Seen', true, [item]); }, 700);
  }
}

function renderReaderBar() {
  const bar = $('#reader-bar');
  if (!bar || !S.open) return;
  const m = S.open.msg || S.open.item;
  const tb = (act, ic, label, extra = '', pressed) => `<button class="icon-btn ${extra}" data-act="${act}" aria-label="${esc(label)}" data-tip="${esc(label)}"${pressed !== undefined ? ` aria-pressed="${!!pressed}"` : ''}>${icon(ic, pressed && act === 'flag' ? 'i-fill' : '')}</button>`;
  const many = (m.to?.length || 0) + (m.cc?.length || 0) > 1;
  // Grouped, always visible: answer · put away · organise · mark · reading · view
  // On phones only the everyday actions show; the ones marked tb-x go into the More menu,
  // and on the narrowest phones the one marked tb-n does too.
  let html = tb('back', 'back', 'Back', 'back');
  html += `<div class="tb-group">${tb('reply', 'reply', 'Reply')}${many ? tb('replyall', 'replyall', 'Reply all', 'tb-x') : ''}${tb('forward', 'forward', 'Forward', 'tb-x')}</div>`;
  html += `<div class="tb-group">${tb('archive', 'archive', `Archive (to ${actionFolderName(m.account, 'archive')})`)}${junkButton('tb-n')}${tb('trash', 'trash', deleteLabel(), 'danger')}</div>`;
  html += `<div class="tb-group">${tb('move', 'folder', 'Move to…')}${tb('tag', 'tag', 'Tag…', 'tb-x')}</div>`;
  html += `<div class="tb-group tb-x">${tb('read', m.seen ? 'mail' : 'mailopen', m.seen ? 'Mark unread' : 'Mark read')}${tb('flag', 'star', m.flagged ? 'Unflag' : 'Flag', '', !!m.flagged)}</div>`;
  html += tb('more-actions', 'more', 'More', 'only-phone');
  if (readerActions.length) {
    html += '<div class="tb-group tb-x">';
    for (const a of readerActions) {
      if (a.when && S.open.msg && !a.when(S.open.msg)) continue;
      html += `<button class="icon-btn" data-reader-action="${esc(a.id)}" aria-label="${esc(a.label)}" data-tip="${esc(a.label)}">${icon(a.icon || 'zap')}</button>`;
    }
    html += '</div>';
  }
  html += '<span class="spacer"></span>';
  html += `<div class="segmented tb-x" role="group" aria-label="View as"><button data-act="view-html" aria-label="Rich view" aria-pressed="${S.viewMode === 'html'}">${icon('eye')}<span class="seg-label">Rich</span></button><button data-act="view-text" aria-label="Plain text view" aria-pressed="${S.viewMode === 'text'}">${icon('text')}<span class="seg-label">Text</span></button></div>`;
  html += `<div class="tb-group tb-x">${tb('font-down', 'minus', 'Smaller text')}${tb('font-up', 'plus', 'Larger text')}</div>`;
  html += `<div class="tb-group tb-x">${tb('source', 'code', 'Show original')}${tb('print', 'printer', 'Print')}${tb('focus', S.focus ? 'unfocus' : 'focus', 'Focus mode', '', S.focus)}</div>`;
  bar.innerHTML = html;
}

// Phones: the toolbar buttons that don't fit (hidden, tb-x or tb-n) as one menu. Each item clicks the
// real button, so plugin actions and menus (Move, Tag, Snooze) work the same; a menu whose
// button is hidden opens at the More button instead (see menu() in util.js).
function readerMoreMenu(anchor) {
  const bar = $('#reader-bar');
  if (!bar) return;
  const items = [];
  let group = null;
  for (const b of $$('button', bar)) {
    if (b.getClientRects().length || !b.closest('.tb-x, .tb-n')) continue;
    const g = b.closest('.tb-group, .segmented');
    if (items.length && g !== group) items.push('-');
    group = g;
    const pressed = b.getAttribute('aria-pressed') === 'true';
    items.push({ label: b.getAttribute('aria-label') || b.textContent.trim(), html: b.querySelector('svg')?.outerHTML || '',
      active: pressed, danger: b.classList.contains('danger'), tone: b.dataset.act, onClick: () => b.click() });
  }
  menu(anchor, items);
}

function recipientsLine(msg) {
  const all = [...(msg.to || []), ...(msg.cc || [])];
  if (!all.length) return '';
  const me = new Set(S.accounts.map((a) => a.email.toLowerCase()));
  const names = all.map((p) => (me.has((p.email || '').toLowerCase()) ? 'me' : displayName(p)));
  return `to ${esc(names.slice(0, 4).join(', '))}${names.length > 4 ? ` and ${names.length - 4} more` : ''}`;
}

function renderMessage() {
  const msg = S.open?.msg;
  if (!msg) return;
  renderReaderBar();
  const tags = (msg.tags || []).map((id) => S.tags.find((t) => t.id === id)).filter(Boolean);
  const files = (msg.attachments || []).filter((a) => !a.inline);
  const base = { account: msg.account, folder: msg.folder, uid: msg.uid };
  const scroll = $('#reader-scroll');
  scroll.innerHTML = `<article class="reader-inner">
    <h1 class="msg-subject">${esc(msg.subject || '(no subject)')}</h1>
    ${tags.length ? `<div class="msg-tags">${tags.map((t) => `<span class="chip c${t.color % 8}">${esc(t.name)}<button class="x" data-untag="${t.id}" aria-label="Remove tag">${icon('x')}</button></span>`).join('')}</div>` : ''}
    <div class="msg-meta">
      ${avatar(msg.from)}
      <div class="who">
        <div class="name"><span>${esc(displayName(msg.from))}</span> <span class="addr">${esc(msg.from?.email || '')}</span><span class="who-extra" id="who-extra"></span></div>
        <div class="to"><button data-act="details">${recipientsLine(msg) || 'details'}</button></div>
      </div>
      <div class="when">${esc(longDate(msg.date))}</div>
    </div>
    <dl class="details" id="details" hidden>
      <dt>From</dt><dd>${esc(msg.from?.name || '')} &lt;${esc(msg.from?.email || '')}&gt;</dd>
      ${msg.reply_to?.length ? `<dt>Reply to</dt><dd>${esc(msg.reply_to.map((p) => p.email).join(', '))}</dd>` : ''}
      <dt>To</dt><dd>${esc((msg.to || []).map((p) => p.name ? `${p.name} <${p.email}>` : p.email).join(', ') || '—')}</dd>
      ${msg.cc?.length ? `<dt>Cc</dt><dd>${esc(msg.cc.map((p) => p.email).join(', '))}</dd>` : ''}
      <dt>Date</dt><dd>${esc(new Date(msg.date * 1000).toString())}</dd>
      ${msg.list_unsubscribe ? `<dt>Unsubscribe</dt><dd>${esc(msg.list_unsubscribe)}</dd>` : ''}
    </dl>
    <div id="banners"></div>
    <div id="body"></div>
    ${files.length ? `<div class="attachments">${files.map((a) => attachmentHtml(base, a)).join('')}</div>` : ''}
    <div class="quick-reply">
      <button class="btn" data-act="reply">${icon('reply')}Reply</button>
      ${(msg.to?.length || 0) + (msg.cc?.length || 0) > 1 ? `<button class="btn" data-act="replyall">${icon('replyall')}Reply all</button>` : ''}
      <button class="btn" data-act="forward">${icon('forward')}Forward</button>
    </div>
  </article>`;
  scroll.scrollTop = 0;
  renderBody();
  emit('message', { msg, el: scroll.firstElementChild, banners: $('#banners'), extra: $('#who-extra'), reload: renderBody });
}

function attachmentHtml(base, a) {
  const ext = (a.filename.split('.').pop() || '').slice(0, 4);
  const href = '/api/attachment?' + qs({ ...base, part: a.part, inline: 1 });
  return `<a class="attachment" href="${esc(href)}" target="_blank" rel="noopener" download="${esc(a.filename)}">
    <span class="ext c${hashIndex(ext)}">${esc(ext)}</span>
    <span class="meta"><div class="fname">${esc(a.filename)}</div><div class="size">${fileSize(a.size)}</div></span></a>`;
}

let frameObserver = null;
function renderBody(opts = {}) {
  const msg = S.open?.msg;
  const host = $('#body');
  if (!msg || !host) return;
  frameObserver?.disconnect();
  if (S.viewMode === 'html' && msg.has_html) {
    const src = '/api/message/body?' + qs({ account: msg.account, folder: msg.folder, uid: msg.uid, images: opts.images ? 1 : undefined });
    host.innerHTML = `<iframe class="body-frame" title="Message" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" src="${esc(src)}"></iframe>`;
    const frame = $('iframe', host);
    frame.addEventListener('load', () => {
      const doc = frame.contentDocument;
      if (!doc) return;
      doc.addEventListener('click', (e) => {
        const a = e.target.closest && e.target.closest('a[href^="mailto:"]');
        if (a) { e.preventDefault(); compose({ to: [decode(a.getAttribute('href').slice(7).split('?')[0])] }); }
      });
      doc.addEventListener('keydown', (e) => document.dispatchEvent(new KeyboardEvent('keydown', e)));
      emit('body', { msg, mode: 'html', doc, el: doc.body, frame });
      resizeFrame();
      frameObserver = new ResizeObserver(resizeFrame);
      frameObserver.observe(doc.documentElement);
    });
  } else if (S.viewMode === 'text') {
    host.innerHTML = `<div class="body-text plain">${esc(msg.text)}</div>`;
    emit('body', { msg, mode: 'plain', doc: document, el: host.firstElementChild });
  } else {
    host.innerHTML = `<div class="body-text">${textToHtml(msg.text) || '<p class="faint">(This message has no text.)</p>'}</div>`;
    emit('body', { msg, mode: 'text', doc: document, el: host.firstElementChild });
  }
}

function resizeFrame() {
  const frame = $('#body iframe');
  const doc = frame?.contentDocument;
  if (!doc?.body) return;
  const scale = Number(prefs().font_scale || 1);
  doc.body.style.zoom = scale;
  frame.style.height = Math.max(doc.documentElement.scrollHeight, 120) + 'px';
}

function setViewMode(mode) {
  S.viewMode = mode;
  renderReaderBar();
  renderBody();
}

function toggleFocus(force) {
  S.focus = force ?? !S.focus;
  el.app.classList.toggle('focus', S.focus);
  renderReaderBar();
  setTimeout(resizeFrame, 340);
}

function showSource(msg = S.open?.msg) {
  if (msg) window.open('/api/message/source?' + qs({ account: msg.account, folder: msg.folder, uid: msg.uid }), '_blank', 'noopener');
}

/* Right-click on a message: every action at once (the toolbar stays dropdown-free). */
function rowMenu(anchor, item, at) {
  const items = S.checked.has(keyOf(item)) ? selection() : expand([item]);
  const one = items.length === 1 ? items[0] : null;
  const seen = items.every((i) => i.seen);
  const flagged = items.every((i) => i.flagged);
  const withOpen = (fn) => async () => { if (!S.open || S.open.key !== keyOf(one)) await openMessage(one); fn(); };
  menu(at || anchor, [
    { title: one ? (one.subject || '(no subject)').slice(0, 48) : `${items.length} messages` },
    ...(S.checked.has(keyOf(item)) ? [] : [{ label: 'Select', icon: 'checkcircle', key: 'x', onClick: () => toggleCheck(keyOf(item)) }]),
    ...(one ? [
      { label: 'Reply', icon: 'reply', key: 'r', onClick: withOpen(() => reply('reply')) },
      { label: 'Reply all', icon: 'replyall', key: 'a', onClick: withOpen(() => reply('all')) },
      { label: 'Forward', icon: 'forward', key: 'f', onClick: withOpen(() => reply('forward')) },
      { label: 'Read in focus mode', icon: 'focus', onClick: withOpen(() => toggleFocus(true)) },
      '-',
    ] : []),
    { label: verbTo('Archive', actionFolderName(items[0].account, 'archive')), icon: 'archive', tone: 'archive', key: 'e', onClick: () => archive(items) },
    S.cur.role === 'junk'
      ? { label: 'Not junk', icon: 'checkcircle', onClick: () => junk(items, false) }
      : { label: verbTo('Junk', actionFolderName(items[0].account, 'junk')), icon: 'junk', tone: 'junk', key: '!', onClick: () => junk(items, true) },
    { label: isPermanent(items) ? 'Delete forever' : (actionFolderName(items[0].account, 'trash').toLowerCase() === 'trash' ? 'Move to Trash' : `Delete to ${actionFolderName(items[0].account, 'trash')}`), icon: 'trash', key: '#', danger: true, onClick: () => trash(items) },
    ...(isPermanent(items) ? [] : [{ label: 'Delete forever', icon: 'x', key: '⇧#', danger: true, onClick: () => trash(items, { permanent: true }) }]),
    '-',
    { label: 'Move to…', icon: 'folder', key: 'v', onClick: () => moveMenu(anchor, items) },
    { label: 'Tag…', icon: 'tag', key: 'l', onClick: () => tagMenu(anchor, items) },
    { label: seen ? 'Mark unread' : 'Mark read', icon: seen ? 'mail' : 'mailopen', key: 'm', onClick: () => setFlag('\\Seen', !seen, items) },
    { label: flagged ? 'Unflag' : 'Flag', icon: 'star', key: 's', onClick: () => setFlag('\\Flagged', !flagged, items) },
    ...pluginRowItems(item, items),
    ...(one ? ['-',
      { label: `More from ${displayName(one.from) || one.from?.email}`, icon: 'search', onClick: () => setSearch(`from:${one.from?.email}`, { everywhere: true }) },
      { label: 'Show original', icon: 'code', onClick: () => showSource(one) },
    ] : []),
  ], { width: '15.5rem' });
}

// Items plugins add to a message's menu: `row` is the row pressed (a conversation row has
// `members`), `items` the messages the menu acts on (the whole selection when the row is in it).
function pluginRowItems(row, items) {
  const out = [];
  for (const fn of rowMenuItems) {
    try { out.push(...(fn(row, items) || [])); } catch (e) { console.error('[fukumail] row menu item failed', e); }
  }
  return out;
}

function setSearch(q, { everywhere = false } = {}) {
  el.search.value = q;
  S.list.q = q;
  $('#search-clear').hidden = !q;
  if (everywhere !== S.filters.has('everywhere')) {
    everywhere ? S.filters.add('everywhere') : S.filters.delete('everywhere');
    $('[data-filter="everywhere"]')?.setAttribute('aria-pressed', everywhere);
  }
  loadList();
}

/* ======================================================================== identities */
/* From addresses and signatures live in prefs (Settings → Writing). Before anyone sets
   them up, the account address and the old single signature act as the defaults. */
function signatures() {
  const p = prefs();
  if (p.signatures?.length) return p.signatures;
  return p.signature ? [{ id: 'default', name: 'Signature', text: p.signature }] : [];
}

function identities() {
  const p = prefs();
  const list = (p.identities || []).filter((i) => i.email);
  if (list.length) return list;
  const acc = S.accounts[0];
  return [{ id: '', name: p.display_name || '', email: acc?.email || S.me?.user?.email || '',
    signature: signatures()[0]?.id || '', default: true }];
}

function defaultIdentity() { const l = identities(); return l.find((i) => i.default) || l[0]; }

/* Reply as the address the message was sent to, when it's one of yours. */
function identityFor(msg) {
  const list = identities();
  const to = [...(msg?.to || []), ...(msg?.cc || [])].map((p) => (p.email || '').toLowerCase());
  return list.find((i) => to.includes(i.email.toLowerCase())) || defaultIdentity();
}

function signatureText(id) { return signatures().find((x) => x.id === id)?.text || ''; }

/* ======================================================================== compose */
// Formatted or plain text: what you chose in Settings → Writing (formatted unless you changed it).
const composeFormat = () => (prefs().compose_format === 'text' ? 'text' : 'html');

function compose(opts = {}) {
  const account = opts.account || S.open?.msg?.account || S.cur.account || S.accounts[0]?.id;
  // A draft saved on this device before formatting existed is plain text.
  opts = { ...opts, format: opts.format || (opts.restoreId ? 'text' : composeFormat()) };
  if (!('identity' in opts)) {
    const ident = defaultIdentity();
    opts = { ...opts, identity: ident?.id || '', signature: opts.signature ?? ident?.signature ?? '' };
    if (opts.signature && !opts.text && !opts.restoreId) {
      opts.text = `\n\n-- \n${signatureText(opts.signature)}`;
      opts.html = `<div><br></div>${signatureHtml(signatureText(opts.signature))}`;
    }
  }
  if (composer && !composer.closed) {
    if (composer.isEmpty()) composer.close(true);
    else { composer.focus(); toast('Finish or close the open message first'); return composer; }
  }
  composer = new Composer({ app: appApi, account, ...opts });
  emit('compose', composer);
  renderOutbox();
  return composer;
}

const quoteHead = (msg) => `On ${longDate(msg.date).replace(/ \(.*\)$/, '')}, ${msg.from?.name || msg.from?.email} wrote:`;

function quoteText(msg) {
  return `\n\n${quoteHead(msg)}\n` + (msg.text || '').split('\n').map((l) => '> ' + l).join('\n');
}

/* The original message as editor HTML, for a formatted reply or forward: its own HTML
   (cleaned by the server: no styles or images), or its text when it has none or we're offline. */
async function quoteHtml(msg) {
  if (msg.has_html && navigator.onLine) {
    try {
      const { html } = await api('/api/message/compose?' + qs({ account: msg.account, folder: msg.folder, uid: msg.uid }));
      if (html) return html;
    } catch { /* fall back to the text */ }
  }
  return editorHtml(msg.text || '');
}

async function reply(mode = 'reply') {
  const msg = S.open?.msg;
  if (!msg) return;
  // A reply to a plain-text message starts in plain text too.
  const format = msg.has_html ? composeFormat() : 'text';
  const original = format === 'html' ? await quoteHtml(msg) : '';
  const me = new Set(S.accounts.map((a) => a.email.toLowerCase()));
  const fmt = (p) => (p.name ? `${p.name} <${p.email}>` : p.email);
  const subj = msg.subject || '';
  const ident = identityFor(msg);
  const sigId = ident?.signature || '';
  const sig = sigId && signatureText(sigId) ? `\n\n-- \n${signatureText(sigId)}` : '';
  const sigHtml = `<div><br></div>${sigId && signatureText(sigId) ? signatureHtml(signatureText(sigId)) : ''}`;
  if (mode === 'forward') {
    const lines = ['---------- Forwarded message ----------', `From: ${fmt(msg.from)}`, `Date: ${longDate(msg.date)}`,
      `Subject: ${subj}`, `To: ${(msg.to || []).map(fmt).join(', ')}`];
    const head = ['', '', ...lines, '', ''].join('\n');
    return compose({
      identity: ident?.id || '', signature: sigId, format,
      html: `${sigHtml}<div data-quote>${lines.map((l) => `<div>${esc(l)}</div>`).join('')}<div><br></div>${original}</div>`,
      account: msg.account, subject: /^fwd?:/i.test(subj) ? subj : `Fwd: ${subj}`, text: sig + head + (msg.text || ''),
      forward_of: { account: msg.account, folder: msg.folder, uid: msg.uid },
      forwardFiles: (msg.attachments || []).filter((a) => !a.inline),
    });
  }
  const primary = (msg.reply_to?.length ? msg.reply_to : [msg.from]).filter((p) => p?.email);
  let to = primary.map(fmt);
  let cc = [];
  if (mode === 'all') {
    const seen = new Set([...primary.map((p) => p.email.toLowerCase()), ...me]);
    for (const p of [...(msg.to || []), ...(msg.cc || [])]) {
      if (!seen.has(p.email.toLowerCase())) { cc.push(p); seen.add(p.email.toLowerCase()); }
    }
  }
  for (const i of identities()) me.add(i.email.toLowerCase());
  if (me.has((msg.from?.email || '').toLowerCase()) && msg.to?.length) to = msg.to.map(fmt);
  if (mode === 'all') cc = cc.filter((p) => !me.has(p.email.toLowerCase())).map(fmt);
  compose({
    identity: ident?.id || '', signature: sigId, format,
    html: `${sigHtml}<div data-quote><div>${esc(quoteHead(msg))}</div><blockquote>${original}</blockquote></div>`,
    account: msg.account, to, cc, subject: /^re:/i.test(subj) ? subj : `Re: ${subj}`,
    text: sig + quoteText(msg), in_reply_to: msg.msgid, references: msg.references,
    reply_of: { account: msg.account, folder: msg.folder, uid: msg.uid },
  });
}

async function openDraftFromServer(item) {
  try {
    const msg = await api('/api/message?' + qs({ account: item.account, folder: item.folder, uid: item.uid }));
    const fmt = (p) => (p.name ? `${p.name} <${p.email}>` : p.email);
    // Saving replaces the draft on the server, so the composer needs everything in it: the files
    // too (inline ones as well). If one can't be fetched the draft stays closed, and stays whole.
    if (msg.attachments?.length) toast('Opening the draft and its attachments…');
    const files = await Promise.all((msg.attachments || []).map(async (a) => {
      const res = await api('/api/attachment?' + qs({ account: item.account, folder: item.folder, uid: item.uid, part: a.part }), { raw: true });
      const blob = new Blob([await res.arrayBuffer()], { type: a.content_type });
      return { name: a.filename, type: a.content_type, size: blob.size, blob };
    }));
    const html = msg.has_html ? (await api('/api/message/compose?' + qs({ account: item.account, folder: item.folder, uid: item.uid }))).html : '';
    compose({
      format: html ? 'html' : 'text', html,
      identity: identities().find((i) => i.email.toLowerCase() === (msg.from?.email || '').toLowerCase())?.id ?? '',
      signature: '',
      account: msg.account, to: (msg.to || []).map(fmt), cc: (msg.cc || []).map(fmt), bcc: (msg.bcc || []).map(fmt), files, subject: msg.subject,
      text: msg.text, in_reply_to: msg.in_reply_to, references: msg.references, draft_uid: msg.uid,
    });
  } catch (e) { toast(e.message, { error: true }); }
}

/* ======================================================================== outbox / offline */
/* Send what waited in the outbox. Several things start it (back online, live updates
   reconnected, polling, the Outbox button), so only one runs at a time: never twice. */
let flushing = null;
function flushOutbox() {
  flushing ||= sendOutbox().finally(() => { flushing = null; });
  return flushing;
}
async function sendOutbox() {
  if (!navigator.onLine) return;
  const items = await store.all('outbox').catch(() => []);
  let sent = 0;
  for (const it of items) {
    try {
      if (it.kind === 'send') {
        const fd = new FormData();
        fd.append('message', JSON.stringify(it.payload));
        for (const f of it.files || []) fd.append('attachments', f.blob, f.name);
        const res = await api('/api/send', { method: 'POST', form: fd });
        sent++;
        if (res.warning) toast(res.warning, { error: true, timeout: 12000 });
      } else if (it.kind === 'op') {
        await api(it.run.path, { method: 'POST', body: it.run.body });
      }
      await store.del('outbox', it.id);
    } catch (e) {
      if (e.offline) break;
      toast(`Couldn't send a queued message: ${e.message}`, { error: true });
      await store.del('outbox', it.id);
      if (it.kind === 'send') await store.put('drafts', { id: 'failed-' + it.id, ...it.payload, files: it.files, updated: Date.now() });
    }
  }
  if (sent) toast(sent > 1 ? `${sent} queued messages sent` : 'Queued message sent');
  renderOutbox();
}

function setOnline(online) {
  S.online = online;
  el.net.hidden = online;
  if (online) { flushOutbox(); loadFolders(); loadList({ silent: true }); }
}

/* Save recent messages for offline reading (the service worker keeps the responses). */
async function prefetch() {
  const n = Number(prefs().prefetch ?? S.me?.app?.offline?.prefetch_messages ?? 50);
  if (!n || !navigator.onLine || !('caches' in window) || !navigator.serviceWorker?.controller) return;
  const items = S.list.items.slice(0, n);
  for (const i of items) {
    if (!navigator.onLine) return;
    const url = '/api/message?' + qs({ account: i.account, folder: i.folder, uid: i.uid });
    if (await caches.match(url)) continue;
    try {
      const res = await fetch(url, { headers: { 'X-FukuMail-Prefetch': '1' } });
      if (!res.ok) continue;
      const msg = await res.json();
      if (msg.has_html) await fetch('/api/message/body?' + qs({ account: i.account, folder: i.folder, uid: i.uid }));
      if (!i.snippet && msg.text) { i.snippet = msg.text.replace(/\s+/g, ' ').slice(0, 160); updateRow(i); }
    } catch { return; }
    await new Promise((r) => setTimeout(r, 120));
  }
}

/* ======================================================================== views (plugins) */
function showView(id) {
  const v = views.find((x) => x.id === id);
  if (!v) return;
  S.cur.view = id;
  el.app.classList.add('app-view');
  $('.list-pane').hidden = true;
  el.empty.hidden = true;
  el.host.hidden = true;
  el.viewHost.hidden = false;
  $('#view-bar').hidden = false;               // phones and tablets: the way back to the folders
  el.viewHost.style.cssText = 'flex:1;overflow:auto';
  el.viewHost.innerHTML = '';
  el.app.dataset.view = 'message';
  el.app.classList.remove('drawer-open');      // on phones, the folder drawer closes like it does for a folder
  $('.scrim')?.remove();
  markActiveNav();
  v.render(el.viewHost, appApi);
}

function leaveView() {
  S.cur.view = null;
  el.app.classList.remove('app-view');
  $('.list-pane').hidden = false;
  el.app.style.gridTemplateColumns = '';
  el.viewHost.hidden = true;
  $('#view-bar').hidden = true;
  el.viewHost.innerHTML = '';
  el.empty.hidden = !!S.open;
  el.host.hidden = !S.open;
}

/* ======================================================================== navigation */
function goFolder({ account, folder, label, role, query = '' }) {
  if (S.cur.view) leaveView();
  S.cur = { account: account ? Number(account) : null, folder, label, role, view: null, query };
  S.checked.clear();
  closeReader();
  el.app.classList.remove('drawer-open');
  $('.scrim')?.remove();
  markActiveNav();
  if (!query) history.replaceState(null, '', `#${encodeURIComponent(folder)}${account ? '@' + account : ''}`);
  loadList();
  emit('folder', S.cur);
}

function goRole(role) {
  const f = allFolders().find((x) => x.role === role);
  if (f) goFolder({ account: f.account, folder: f.id, label: role === 'inbox' ? 'Inbox' : f.name, role });
}

function step(delta) {
  const items = S.list.items;
  if (!items.length) return;
  const idx = S.open ? items.findIndex((i) => keyOf(i) === S.open.key) : -1;
  const next = items[Math.min(items.length - 1, Math.max(0, idx + delta))];
  if (next) openMessage(next);
}

function bindPhoneNavigation() {
  addEventListener('popstate', () => {
    if (ownPop) { ownPop = false; return; }
    if (S.open && el.app.dataset.view === 'message') readerBack();
  });
  // Swipe right on a message to go back. Safari has its own swipe from the screen edge (the history
  // entry above handles it), so there we leave the edge alone; the home-screen app has none.
  // The part of the screen the keyboard leaves free, for the composer (see app.css).
  const vv = window.visualViewport;
  if (vv) {
    const fit = () => {
      document.documentElement.style.setProperty('--vv-height', `${vv.height}px`);
      document.documentElement.style.setProperty('--vv-top', `${vv.offsetTop}px`);
    };
    vv.addEventListener('resize', fit);
    vv.addEventListener('scroll', fit);
    fit();
  }
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  let start = null;
  el.app.addEventListener('touchstart', (e) => {
    const t = e.touches[0];
    start = e.touches.length === 1 && el.app.dataset.view === 'message' && phone() && (standalone || t.clientX > 30)
      && !e.target.closest('input, textarea, [contenteditable], .menu, .attachments, pre, table') ? { x: t.clientX, y: t.clientY, at: Date.now() } : null;
  }, { passive: true });
  el.app.addEventListener('touchend', (e) => {
    if (!start) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - start.x, dy = Math.abs(t.clientY - start.y);
    if (dx > 90 && dy < dx / 2.5 && Date.now() - start.at < 700 && !getSelection().toString()) readerBack();
    start = null;
  }, { passive: true });
}

/* Long press opens the same menu as a right-click: a message, a folder, a tag or a feed.
   iOS Safari never sends contextmenu for a touch, so after holding still we send it
   ourselves. Android sends its own; whichever comes second is dropped. */
const LONG_PRESS = '#list .msg, #nav .nav-item, [data-fd-feed], [data-long-press]';
function bindLongPress() {
  const HOLD = 500, SLOP = 10;
  let timer = null, from = null, startedAt = 0, nativeAt = 0, ownAt = 0, opened = false;
  const cancel = () => { clearTimeout(timer); timer = null; };
  document.addEventListener('contextmenu', (e) => {
    if (!e.isTrusted) return;
    if (Date.now() - ownAt < 1500) { e.preventDefault(); e.stopImmediatePropagation(); return; }   // ours opened it already
    nativeAt = Date.now();
  }, true);
  document.addEventListener('touchstart', (e) => {
    cancel();
    opened = false;
    const target = e.touches.length === 1 && e.target.closest?.(LONG_PRESS);
    if (!target) return;
    const { clientX: x, clientY: y } = e.touches[0];
    from = { x, y };
    startedAt = Date.now();
    timer = setTimeout(() => {
      timer = null;
      if (nativeAt >= startedAt) return;                 // the browser opened it itself
      ownAt = Date.now();
      opened = !e.target.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
      if (opened) navigator.vibrate?.(10);
    }, HOLD);
  }, { passive: true });
  document.addEventListener('touchmove', (e) => {
    const t = e.touches[0];
    if (timer && Math.hypot(t.clientX - from.x, t.clientY - from.y) > SLOP) cancel();
  }, { passive: true });
  // Lifting the finger after a long press is not a tap: it mustn't open the row or pick from the menu.
  document.addEventListener('touchend', (e) => { cancel(); if (opened) { e.preventDefault(); opened = false; } }, { passive: false });
  document.addEventListener('touchcancel', cancel, { passive: true });
}

/* Touch gestures on the message list: swipe a row right to archive it or left to delete it,
   and pull the list down at the top to refresh. Rows keep their buttons and menu too. */
function bindListGestures() {
  const touch = () => matchMedia('(pointer: coarse)').matches;
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  const ptr = $('#ptr');
  let g = null;
  let swipedAt = 0;

  const canArchive = () => S.cur.role !== 'archive';
  const under = (li) => {
    const u = document.createElement('li');
    u.className = 'swipe-under';
    u.setAttribute('aria-hidden', 'true');
    u.innerHTML = `<span class="sw-archive">${icon('archive')}Archive</span><span class="sw-delete">Delete${icon('trash')}</span>`;
    u.style.top = `${li.offsetTop}px`;
    u.style.height = `${li.offsetHeight}px`;
    li.before(u);
    return u;
  };
  const settle = (li, u, x) => {
    li.style.transition = 'transform 180ms var(--ease)';
    li.style.transform = x ? `translateX(${x}px)` : '';
    setTimeout(() => {
      li.style.transition = '';
      if (!x) { li.classList.remove('swiping'); li.style.transform = ''; u.remove(); }
    }, 190);
  };
  const setPull = (d) => {
    el.scroll.style.transform = d ? `translateY(${d}px)` : '';
    ptr.style.setProperty('--pull', `${d}px`);
    ptr.style.setProperty('--pull-p', Math.min(1, d / 64));
    ptr.classList.toggle('armed', d >= 64);
  };

  el.scroll.addEventListener('touchstart', (e) => {
    g = null;
    if (e.touches.length !== 1 || !touch() || S.cur.view || S.checked.size || ptr.classList.contains('busy')) return;
    const t = e.touches[0];
    const li = e.target.closest('.msg[data-key]');
    g = { x: t.clientX, y: t.clientY, li, top: el.scroll.scrollTop <= 0, mode: null };
  }, { passive: true });

  el.scroll.addEventListener('touchmove', (e) => {
    if (!g) return;
    const t = e.touches[0];
    const dx = t.clientX - g.x, dy = t.clientY - g.y;
    if (!g.mode) {
      // Decide early, before the browser starts scrolling and stops letting us cancel it.
      if (g.top && dy > 0 && dy > Math.abs(dx) && e.cancelable) e.preventDefault();
      if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
      // In Safari a swipe from the left edge is the browser's own Back.
      const edge = !standalone && g.x < 30 && dx > 0;
      if (g.li && !edge && Math.abs(dx) > Math.abs(dy) * 1.5 && e.cancelable && (dx < 0 || canArchive())) {
        g.mode = 'swipe';
        g.under = under(g.li);
        g.li.classList.add('swiping');
        g.width = g.li.offsetWidth;
      } else if (g.top && dy > 0 && dy > Math.abs(dx) && e.cancelable) {
        g.mode = 'pull';
      } else {
        g = null;
        return;
      }
    }
    if (e.cancelable) e.preventDefault();
    if (g.mode === 'swipe') {
      const x = dx > 0 && !canArchive() ? 0 : dx;
      g.dx = x;
      g.armed = Math.abs(x) > Math.min(140, g.width * 0.35);
      g.li.style.transform = `translateX(${x}px)`;
      g.under.dataset.dir = x > 0 ? 'archive' : 'delete';
      g.under.classList.toggle('armed', g.armed);
    } else {
      g.pull = Math.min(110, Math.max(0, dy) * 0.5);
      setPull(g.pull);
    }
  }, { passive: false });

  const end = async () => {
    if (!g?.mode) { g = null; return; }
    const cur = g;
    g = null;
    if (cur.mode === 'swipe') {
      swipedAt = Date.now();
      const item = itemByKey(cur.li.dataset.key);
      if (!cur.armed || !item) return settle(cur.li, cur.under, 0);
      const right = cur.dx > 0;
      settle(cur.li, cur.under, right ? cur.width : -cur.width);
      const items = expand([item]);
      setTimeout(() => {
        // Delete forever may ask first; if the answer is no, the row comes back.
        if (right) archive(items); else trash(items);
        if (cur.li.isConnected) settle(cur.li, cur.under, 0);
      }, 190);
      return;
    }
    if (cur.pull < 64) {
      el.scroll.style.transition = 'transform 180ms var(--ease)';
      setPull(0);
      setTimeout(() => { el.scroll.style.transition = ''; }, 190);
      return;
    }
    ptr.classList.add('busy');
    el.scroll.style.transition = 'transform 180ms var(--ease)';
    setPull(56);
    try {
      await Promise.all([loadFolders(), loadList({ silent: true })]);
    } finally {
      ptr.classList.remove('busy');
      setPull(0);
      setTimeout(() => { el.scroll.style.transition = ''; }, 190);
    }
  };
  el.scroll.addEventListener('touchend', end);
  el.scroll.addEventListener('touchcancel', end);
  // A swipe is not a tap: don't open the message underneath.
  el.scroll.addEventListener('click', (e) => {
    if (Date.now() - swipedAt < 400) { e.stopPropagation(); e.preventDefault(); }
  }, true);
}

function toggleDrawer(open) {
  const isOpen = open ?? !el.app.classList.contains('drawer-open');
  el.app.classList.toggle('drawer-open', isOpen);
  $('.scrim')?.remove();
  if (isOpen) {
    const s = document.createElement('div');
    s.className = 'scrim';
    s.onclick = () => toggleDrawer(false);
    document.body.append(s);
  }
}

/* ======================================================================== DOM events */
function bind() {
  $('#compose-btn').onclick = () => compose();
  $('#fab-compose').onclick = () => compose();
  bindPhoneNavigation();
  applyListSize();
  bindPaneResizer();
  bindListGestures();
  bindLongPress();
  $('#settings-btn').onclick = () => { toggleDrawer(false); openSettings(appApi); };
  $('#refresh-btn').onclick = () => { loadFolders(); loadList(); };
  $('#select-btn').onclick = () => selectAll();
  $('#pane-btn').onclick = (e) => paneMenu(e.currentTarget);
  el.emptyBtn.onclick = emptyFolder;
  // The name at the top is a link to the Inbox. The app reads the address only when it
  // starts, so a plain click opens the folder here; other clicks (new tab) are left alone.
  $('#brand-link').onclick = (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    openFirstFolder(new URL(e.currentTarget.href).hash);
  };
  $('#drawer-btn').onclick = () => toggleDrawer();
  $('#view-drawer-btn').onclick = () => toggleDrawer();
  $('#rail-btn').onclick = () => toggleRail();
  applyRail();
  $('#theme-toggle').onclick = () => {
    const dark = themeMode() === 'dark';
    setPref('theme', dark ? lightTheme() : darkTheme());
  };

  // sidebar
  el.nav.addEventListener('click', (e) => {
    const caret = e.target.closest('[data-caret]');
    if (caret) { e.stopPropagation(); return toggleFold(caret.dataset.caret); }
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.fold) return toggleFold(b.dataset.fold);
    if (b.dataset.act === 'toggle-hidden') { S.showHidden = !S.showHidden; return renderSidebar(); }
    if (b.dataset.act === 'new-tag') return newTag();
    if (b.dataset.act === 'new-folder') return newFolder(Number(b.dataset.account));
    if (b.dataset.act === 'outbox') return flushOutbox();
    if (b.dataset.act === 'local-drafts') return localDraftsMenu(b);
    if (b.dataset.sectionAct) return navSections.find((x) => x.id === b.dataset.sectionAct)?.action?.onClick(b, appApi);
    if (b.dataset.view) return showView(b.dataset.view);
    if (b.dataset.folder) goFolder({ account: b.dataset.account, folder: b.dataset.folder, label: b.dataset.label, role: b.dataset.role, query: b.dataset.query || '' });
  });
  el.nav.addEventListener('contextmenu', (e) => {
    const b = e.target.closest('[data-tag]');
    if (b) { e.preventDefault(); return tagContextMenu(b, Number(b.dataset.tag)); }
    const fb = e.target.closest('.nav-item[data-drop]');
    if (fb) { e.preventDefault(); return folderContextMenu({ x: e.clientX, y: e.clientY }, Number(fb.dataset.account), fb.dataset.folder); }
    const n = e.target.closest('.nav-item[data-key]');
    const sec = n && navSections.find((x) => x.id === n.closest('[data-section]')?.dataset.section);
    if (sec?.contextMenu) { e.preventDefault(); sec.contextMenu(n, n.dataset.key, appApi); }
  });

  // drag & drop onto folders and tags
  el.nav.addEventListener('dragover', (e) => {
    const b = e.target.closest('[data-drop], [data-tag]');
    if (!b || !e.dataTransfer.types.includes('application/x-fukumail')) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    $$('.drop-target', el.nav).forEach((x) => x !== b && x.classList.remove('drop-target'));
    b.classList.add('drop-target');
    // Hovering a collapsed folder while dragging opens it, so its subfolders can take the drop.
    const shut = b.querySelector('.nav-caret.closed');
    if (shut && dragOpen.key !== shut.dataset.caret) {
      clearTimeout(dragOpen.timer);
      dragOpen.key = shut.dataset.caret;
      dragOpen.timer = setTimeout(() => toggleFold(dragOpen.key, true), 700);
    } else if (!shut && dragOpen.key) { clearTimeout(dragOpen.timer); dragOpen.key = null; }
  });
  el.nav.addEventListener('dragleave', (e) => {
    const b = e.target.closest('.nav-item');
    if (b && !b.contains(e.relatedTarget)) b.classList.remove('drop-target');
  });
  el.nav.addEventListener('drop', (e) => {
    const b = e.target.closest('[data-drop], [data-tag]');
    $$('.drop-target', el.nav).forEach((x) => x.classList.remove('drop-target'));
    if (!b) return;
    e.preventDefault();
    const keys = JSON.parse(e.dataTransfer.getData('application/x-fukumail') || '[]');
    const items = keys.map((k) => S.list.raw.find((i) => keyOf(i) === k)).filter(Boolean);
    if (b.dataset.tag) tagItems(Number(b.dataset.tag), true, items);
    else if (b.dataset.role === 'trash') trash(items);
    else if (b.dataset.role === 'junk') junk(items, true);
    else moveTo({ account: Number(b.dataset.account), folder: b.dataset.folder }, items);
  });

  // list
  el.scroll.addEventListener('click', (e) => {
    if (e.target.closest('[data-act="more"]')) return loadList({ append: true });
    if (e.target.closest('[data-act="deep"]')) {
      const q = buildQuery();
      S.list.deepFor = `${S.cur.account}|${S.filters.has('everywhere') && q ? '__all__' : S.cur.folder}|${q}`;
      return loadList();
    }
    const li = e.target.closest('.msg');
    if (!li || !li.dataset.key) return;
    const key = li.dataset.key;
    const ra = e.target.closest('[data-row-act]');
    if (ra) {
      e.stopPropagation();
      const it = expand([itemByKey(key)].filter(Boolean));
      const act = ra.dataset.rowAct;
      if (act === 'archive') archive(it);
      else if (act === 'trash') trash(it, { permanent: e.shiftKey });
      else if (act === 'junk') junk(it, S.cur.role !== 'junk');
      else if (act === 'read') setFlag('\\Seen', undefined, it);
      else if (act === 'flag') setFlag('\\Flagged', undefined, it);
      return;
    }
    if (e.target.closest('.avatar') || e.metaKey || e.ctrlKey || e.shiftKey || S.checked.size) {
      return toggleCheck(key, e.shiftKey);
    }
    const item = itemByKey(key);
    if (item?.draft || S.cur.role === 'drafts') return openDraftFromServer(item);
    openMessage(item);
  });
  el.list.addEventListener('contextmenu', (e) => {
    const li = e.target.closest('.msg');
    if (!li?.dataset.key || e.shiftKey) return;   // Shift + right-click: the browser's own menu
    e.preventDefault();
    const item = itemByKey(li.dataset.key);
    if (item) rowMenu(li, item, { x: e.clientX, y: e.clientY });
  });
  el.list.addEventListener('dragstart', (e) => {
    const li = e.target.closest('.msg');
    if (!li) return;
    const keys = expand((S.checked.has(li.dataset.key) ? [...S.checked] : [li.dataset.key]).map(itemByKey).filter(Boolean)).map(keyOf);
    e.dataTransfer.setData('application/x-fukumail', JSON.stringify(keys));
    e.dataTransfer.effectAllowed = 'move';
    const ghost = document.createElement('div');
    ghost.className = 'drag-ghost';
    ghost.textContent = keys.length > 1 ? `${keys.length} messages` : (itemByKey(keys[0])?.subject || '1 message').slice(0, 40);
    document.body.append(ghost);
    e.dataTransfer.setDragImage(ghost, 16, 16);
    setTimeout(() => ghost.remove(), 0);
    keys.forEach((k) => el.list.querySelector(`[data-key="${CSS.escape(k)}"]`)?.classList.add('dragging'));
  });
  el.list.addEventListener('dragend', () => $$('.dragging', el.list).forEach((x) => x.classList.remove('dragging')));
  el.scroll.addEventListener('scroll', () => {
    if (S.list.loading || S.list.raw.length >= S.list.total) return;
    if (el.scroll.scrollTop + el.scroll.clientHeight > el.scroll.scrollHeight - 300) loadList({ append: true });
  });

  // search & filters
  // While typing, wait for 2 characters (or an operator such as is:unread); Enter searches anything.
  const runSearch = debounce(() => {
    const v = el.search.value;
    $('#search-clear').hidden = !v;
    if (v.trim() && v.trim().length < 2 && !v.includes(':')) return;
    if (v === S.list.q) return;
    S.list.q = v;
    loadList();
  }, 350);
  el.search.addEventListener('input', runSearch);
  $('#search-form').onsubmit = (e) => { e.preventDefault(); S.list.q = el.search.value; loadList(); };
  $('#search-clear').onclick = () => { el.search.value = ''; S.list.q = ''; $('#search-clear').hidden = true; loadList(); el.search.focus(); };
  $('#filters').addEventListener('click', (e) => {
    const b = e.target.closest('[data-filter]');
    if (!b) return;
    const f = b.dataset.filter;
    S.filters.has(f) ? S.filters.delete(f) : S.filters.add(f);
    b.setAttribute('aria-pressed', S.filters.has(f));
    loadList();
  });

  // bulk bar + reader bar + reader body (delegated)
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act], [data-reader-action], [data-untag], [data-quote-toggle]');
    if (!b || b.closest('#nav') || b.closest('.compose')) return;
    if (b.dataset.quoteToggle !== undefined) { b.nextElementSibling.hidden = !b.nextElementSibling.hidden; return; }
    if (b.dataset.untag) return tagItems(Number(b.dataset.untag), false, [S.open.item]);
    if (b.dataset.readerAction) {
      const a = readerActions.find((x) => x.id === b.dataset.readerAction);
      return a && a.onClick(S.open?.msg, appApi, b);
    }
    const actions = {
      back: () => readerBack(),
      'more-actions': () => readerMoreMenu(b),
      archive: () => archive(), trash: () => trash(selection(), { permanent: e.shiftKey }), move: () => moveMenu(b), tag: () => tagMenu(b),
      junk: () => junk(selection(), true), notjunk: () => junk(selection(), false),
      source: () => showSource(), print: () => window.print(),
      read: () => setFlag('\\Seen'), flag: () => setFlag('\\Flagged'),
      'clear-check': () => { S.checked.clear(); renderList(); },
      'check-all': () => selectAll(), 'select-everything': () => selectEverything(),
      'view-html': () => setViewMode('html'), 'view-text': () => setViewMode('text'),
      'font-up': () => fontStep(0.05), 'font-down': () => fontStep(-0.05), focus: () => toggleFocus(),
      reply: () => reply('reply'), replyall: () => reply('all'), forward: () => reply('forward'),
      details: () => { const d = $('#details'); if (d) d.hidden = !d.hidden; },
    };
    const fn = actions[b.dataset.act];
    if (fn) { e.preventDefault(); fn(); }
  });

  el.reader.addEventListener('scroll', (e) => {
    if (e.target.id === 'reader-scroll') $('#reader-bar')?.classList.toggle('scrolled', e.target.scrollTop > 4);
  }, true);

  // links inside text bodies
  el.reader.addEventListener('click', (e) => {
    const a = e.target.closest('a[data-mailto]');
    if (a) { e.preventDefault(); compose({ to: [a.dataset.mailto] }); }
  });

  window.addEventListener('online', () => setOnline(true));
  window.addEventListener('offline', () => setOnline(false));
  window.addEventListener('beforeunload', flushPending);
  document.addEventListener('visibilitychange', () => { if (document.hidden) flushPending(); });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyPrefs);
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if ($('dialog[open]') || $('.menu')) return;
      if (S.focus) toggleFocus(false);
      else if (el.app.classList.contains('drawer-open')) toggleDrawer(false);
      // The reading pane is off: Escape goes back from a message to the list.
      else if (pane() === 'off' && !phone() && S.open && !S.cur.view && el.app.dataset.view === 'message'
        && !e.target.closest?.('input, textarea, select, [contenteditable], .compose')) readerBack();
    }
  });
}

function tagContextMenu(anchor, id) {
  const t = S.tags.find((x) => x.id === id);
  if (!t) return;
  menu(anchor, [
    { title: t.name },
    ...Array.from({ length: 8 }, (_, c) => ({
      label: ['Lavender', 'Mint', 'Peach', 'Sky', 'Butter', 'Rose', 'Sage', 'Lilac'][c], html: `<span class="dot c${c}"></span>`, active: t.color === c,
      onClick: async () => { await api(`/api/tags/${id}`, { method: 'PUT', body: { name: t.name, color: c } }); await loadTags(); renderSidebar(); loadList({ silent: true }); },
    })),
    '-',
    { label: 'Rename…', icon: 'pen', onClick: async () => {
      const n = prompt('Rename tag', t.name);
      if (!n || n.trim() === t.name) return;
      try { await api(`/api/tags/${id}`, { method: 'PUT', body: { name: n } }); } catch (err) { toast(err.message, { error: true }); return; }
      await loadTags(); renderSidebar(); loadList({ silent: true });
    } },
    { label: 'Delete tag', icon: 'trash', onClick: async () => { if (confirm(`Delete the tag “${t.name}”? Messages stay where they are.`)) { await api(`/api/tags/${id}`, { method: 'DELETE' }); await loadTags(); renderSidebar(); loadList({ silent: true }); } } },
  ]);
}

async function localDraftsMenu(anchor) {
  const drafts = (await store.all('drafts')).sort((a, b) => b.updated - a.updated);
  menu(anchor, [
    { title: 'Saved on this device' },
    ...drafts.map((d) => ({
      label: d.subject || '(no subject)', icon: 'drafts', hint: shortDate(Math.floor(d.updated / 1000)),
      onClick: () => compose({ ...d, restoreId: d.id }),
    })),
  ], { width: '18rem' });
}

/* ======================================================================== plugin API */
const appApi = {
  get state() { return S; },
  get prefs() { return prefs(); },
  on, emit, api, qs, toast, menu, closeMenu, icon, esc, store,
  setPref, applyPrefs, themeMode, fontStep,
  openMessage, step, next: () => step(1), prev: () => step(-1), closeReader,
  reply, compose, archive: (items) => archive(items), trash: (items, o) => trash(items, o),
  junk: (items) => junk(items, true), notJunk: (items) => junk(items, false), rowMenu, setSearch, showSource,
  identities, signatures, signatureText, defaultIdentity, actionPrefs, actionFolderName, allFolders,
  addNavSection(sec) { const i = navSections.findIndex((x) => x.id === sec.id); i >= 0 ? navSections.splice(i, 1, sec) : navSections.push(sec); if (S.me) renderSidebar(); },
  addListTransform(fn) { listTransforms.push(fn); if (S.me && S.list.raw.length) { S.list.items = transform(S.list.raw); renderList(); } },
  intercept(name, fn, { order = 0 } = {}) {
    const list = (interceptors[name] ||= []);
    list.push({ fn, order });
    list.sort((a, b) => a.order - b.order);   // stable: same order keeps load order
  },
  async runIntercept(name, ...args) {
    for (const { fn } of interceptors[name] || []) {
      try { if (await fn(...args) === false) return false; } catch (e) { console.error(`[fukumail] ${name} interceptor failed`, e); }
    }
    return true;
  },
  util: { textToHtml, displayName, shortDate, longDate, avatar, fileSize, debounce, hashIndex, timeOf, clockOptions, clock: getClock },
  renderList, loadList, expand,
  relist() { S.list.items = transform(S.list.raw); renderList(); },   // run the list transforms again (a plugin's data changed)
  moveMenu: (a) => moveMenu(a || $('[data-act="move"]') || el.list),
  tagMenu: (a) => tagMenu(a || $('[data-act="tag"]') || el.list),
  toggleRead: () => setFlag('\\Seen'), toggleFlag: () => setFlag('\\Flagged'), setFlag, tagItems,
  toggleFocus, setViewMode, goRole, goFolder, selectAll, selection, toggleCheck, keyOf, itemByKey, refresh: () => { loadFolders(); loadList(); },
  focusSearch: () => { el.search.focus(); el.search.select(); },
  openSettings: (tab) => openSettings(appApi, tab),
  addReaderAction(a) { readerActions.push(a); renderReaderBar(); },
  renderReaderBar: () => renderReaderBar(),     // redraw the reader toolbar (an action's label or icon changed)
  addView(v) {
    const at = v.after ? views.findIndex((x) => x.id === v.after) : -1;   // `after`: place it below that view
    if (at >= 0) views.splice(at + 1, 0, v); else views.push(v);
    if (S.me) renderSidebar();
  },
  openView: (id) => showView(id),
  // Searches all folders, like typing in the search box; leaves a plugin page first.
  search(q) { if (S.cur.view) goRole('inbox'); setSearch(String(q || ''), { everywhere: true }); },
  // Opens one message in its folder, e.g. the email a task was made from.
  openMessage({ account, folder, uid }) {
    const f = allFolders().find((x) => x.id === folder && String(x.account) === String(account));
    if (f) goFolder({ account: f.account, folder: f.id, label: f.role === 'inbox' ? 'Inbox' : f.name, role: f.role });
    return openMessage({ account: Number(account), folder, uid: Number(uid) });
  },
  addSettingsTab(t) { settingsTabs.push(t); },
  editor: (opts) => new Editor(opts),
  addFolderMenuItems(fn) { folderMenuItems.push(fn); },
  addRowMenuItems(fn) { rowMenuItems.push(fn); },
  get settingsTabs() { return settingsTabs; },
  get composer() { return composer && !composer.closed ? composer : null; },
  renderOutbox, flushOutbox, loadTags, renderSidebar, setFolderHidden, folderKey, folderTree, toggleRail,
};

window.FukuMail = {
  get version() { return S.me?.app?.version; },
  plugin(id, setup) { plugins[id] = setup; if (S.me) startPlugin(id); },
  app: appApi,
};

function startPlugin(id) {
  const meta = (S.me.plugins || []).find((p) => p.id === id);
  if (!meta || meta.started) return;
  meta.started = true;
  try { plugins[id](appApi, meta.settings || {}); } catch (e) { console.error(`[fukumail] plugin ${id} failed`, e); }
}

const pluginAssets = new Set();   // plugins whose files are already on the page

// Returns a promise that settles once the new plugins' scripts have run (or failed to load).
function loadPluginAssets() {
  const loads = [];
  for (const p of S.me.plugins || []) {
    if (pluginAssets.has(p.id)) continue;
    pluginAssets.add(p.id);
    if (p.style) {
      const l = document.createElement('link');
      l.rel = 'stylesheet'; l.href = p.style;
      document.head.append(l);
    }
    if (p.script) {
      const s = document.createElement('script');
      s.src = p.script; s.defer = true;
      loads.push(new Promise((done) => {
        s.onload = () => { if (plugins[p.id]) startPlugin(p.id); done(); };
        s.onerror = done;
      }));
      document.body.append(s);
    }
  }
  return Promise.all(loads);
}

/* ======================================================================== boot */
// The account as the server sent it: saved for the next start, then put to use.
function useMe(me) {
  localStorage.setItem('fukumail.me', JSON.stringify(me));      // before plugins mark themselves started
  for (const p of me.plugins || []) if (S.me?.plugins?.find((x) => x.id === p.id)?.started) p.started = true;
  S.me = me;
  localStorage.setItem('fukumail.prefs', JSON.stringify(me.prefs || {}));
  localStorage.setItem('fukumail.themes', JSON.stringify(me.themes || []));
  localStorage.setItem('fukumail.defaultTheme', me.app.default_theme || 'auto');
  localStorage.setItem('fukumail.defaultLight', me.app.default_theme_light || 'light');
  localStorage.setItem('fukumail.defaultDark', me.app.default_theme_dark || 'dark');
  $('#brand-name').textContent = me.app.name;
  $('#brand-link').setAttribute('aria-label', `${me.app.name}: Inbox`);
  $('#who').textContent = me.user.email;
  applyPrefs();
  return loadPluginAssets();
}

// Start-up draws at once from what this device saved last time (secure pages, where the
// service worker keeps copies), then brings everything up to date. With nothing saved it
// waits for the server. Either way the account, folders and tags are asked for together.
async function boot() {
  bind();
  const fresh = { me: api('/api/me'), folders: api('/api/folders'), tags: api('/api/tags') };
  for (const p of Object.values(fresh)) p.catch(() => {});   // each is handled where it's awaited
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem('fukumail.me') || 'null'); } catch { /* unreadable: start fresh */ }
  const savedFolders = saved && await cached('/api/folders');
  if (savedFolders?.accounts) {
    const pluginsReady = useMe(saved);
    S.accounts = savedFolders.accounts;
    S.tags = (await cached('/api/tags'))?.tags || [];
    // Plugins that reshape the list (conversations) come from this device too: wait for
    // them briefly, so the saved list doesn't jump when they start.
    await Promise.race([pluginsReady, new Promise((r) => setTimeout(r, 400))]);
    renderSidebar();
    openFirstFolder();
    try { useMe(await fresh.me); } catch (e) { if (!e.offline && e.status !== 401) toast(e.message, { error: true }); }
    await Promise.all([loadFolders(fresh.folders), loadTags(fresh.tags)]);
    renderSidebar();
  } else {
    try {
      useMe(await fresh.me);
    } catch (e) {
      if (!e.offline || !saved) { if (!e.offline) toast(e.message, { error: true }); return; }
      useMe(saved);
    }
    await Promise.all([loadFolders(fresh.folders), loadTags(fresh.tags)]);
    renderSidebar();
    openFirstFolder();
  }
  startBackground();
}

// The folder in the address (#folder@account), or the Inbox.
function openFirstFolder(address = location.hash) {
  const [, hf, ha] = decode(address.slice(1)).match(/^(.*?)(?:@(\d+))?$/s);      // a folder's name may have an @ too
  const f = allFolders().find((x) => x.id === hf && (!ha || String(x.account) === ha)) || allFolders().find((x) => x.role === 'inbox');
  if (f) goFolder({ account: f.account, folder: f.id, label: f.role === 'inbox' ? 'Inbox' : f.name, role: f.role });
  else { S.cur.account = S.accounts[0]?.id; loadList(); }
}

// Live updates, polling, the service worker and the unsent-drafts reminder.
async function startBackground() {
  setOnline(navigator.onLine);
  startLive();
  // Polling is the fallback for when live updates are off or the connection dropped.
  const poll = Math.max(20, Number(S.me.app.poll_seconds || 60)) * 1000;
  setInterval(() => {
    if (!navigator.onLine || document.hidden || S.live) return;
    refreshQuietly();
    flushOutbox();     // the phone may have said "online" all along (Wi-Fi without internet)
  }, poll);

  if ('serviceWorker' in navigator && S.me.app.offline?.enabled !== false && window.isSecureContext) {
    // On the first visit this page loaded before the service worker ran, so nothing was
    // saved. When the worker takes over, ask once more through it: the next start then
    // draws at once, and the list load also saves the newest messages (prefetch).
    if (!navigator.serviceWorker.controller) {
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        for (const p of ['/api/me', '/api/tags']) api(p).catch(() => {});
        refreshQuietly();
      }, { once: true });
    }
    navigator.serviceWorker.register('/sw.js').catch((e) => console.warn('Service worker not registered', e));
  }
  const drafts = await store.all('drafts').catch(() => []);
  if (drafts.length) toast(drafts.length > 1 ? `${drafts.length} unsent drafts on this device` : 'You have an unsent draft', {
    action: 'Open', onAction: () => compose({ ...drafts[0], restoreId: drafts[0].id }), timeout: 7000,
  });
  emit('ready', appApi);
}

boot();
