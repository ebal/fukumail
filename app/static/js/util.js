import { icon } from './icons.js';

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
// decodeURIComponent that keeps text it can't decode ("100%") instead of throwing.
export const decode = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ESC[c]);

export function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export function hashIndex(str, n = 8) {
  let h = 0;
  for (const ch of String(str || '').toLowerCase()) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return h % n;
}

export function initials(name, email) {
  const src = (name || '').replace(/["']/g, '').trim() || (email || '?').split('@')[0];
  const parts = src.split(/[\s._-]+/).filter(Boolean);
  const out = parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : src.slice(0, 2);
  return out.toUpperCase();
}

export function avatar(person, cls = '') {
  const p = person || {};
  return `<div class="avatar c${hashIndex(p.email || p.name)} ${cls}"><span class="initials">${esc(initials(p.name, p.email))}</span><span class="check">${icon('check')}</span></div>`;
}

export function displayName(p) {
  if (!p) return '';
  return p.name || (p.email || '').split('@')[0];
}

const lang = (() => {
  for (const l of [...(navigator.languages || []), navigator.language, 'en']) {
    try { if (l) { new Intl.DateTimeFormat(l); return l; } } catch { /* unsupported tag, try the next */ }
  }
  return 'en';
})();
const fmtDay = new Intl.DateTimeFormat(lang, { weekday: 'short' });
const fmtMonth = new Intl.DateTimeFormat(lang, { day: 'numeric', month: 'short' });
const fmtYear = new Intl.DateTimeFormat(lang, { day: 'numeric', month: 'short', year: 'numeric' });
const rel = new Intl.RelativeTimeFormat(lang, { numeric: 'auto' });

/* Time format, a per-person preference: 'auto' (the browser's language), '24' (14:30) or
   '12' (2:30 PM). Every time FukuMail shows goes through these. */
let clock = 'auto';
let fmtTime;
let fmtLong;
export const getClock = () => clock;
export function clockOptions() {
  return clock === '24' ? { hourCycle: 'h23' } : clock === '12' ? { hour12: true } : {};
}
function buildTimeFormats() {
  const hm = { hour: clock === '24' ? '2-digit' : 'numeric', minute: '2-digit', ...clockOptions() };
  fmtTime = new Intl.DateTimeFormat(lang, hm);
  fmtLong = new Intl.DateTimeFormat(lang, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', ...hm });
}
buildTimeFormats();
/** Set the time format; returns true when it changed. */
export function setClock(mode) {
  const next = ['24', '12'].includes(String(mode)) ? String(mode) : 'auto';
  if (next === clock) return false;
  clock = next;
  buildTimeFormats();
  return true;
}
/** A time of day in the chosen format (14:30 / 2:30 PM). `hourOnly`: 14:00 / 2 PM. */
export function timeOf(date, { hourOnly = false } = {}) {
  const d = date instanceof Date ? date : new Date(date);
  if (hourOnly) {
    if (clock === '24') return `${String(d.getHours()).padStart(2, '0')}:00`;
    return new Intl.DateTimeFormat(lang, { hour: 'numeric', ...clockOptions() }).format(d);
  }
  return fmtTime.format(d);
}

export function shortDate(epoch) {
  if (!epoch) return '';
  const d = new Date(epoch * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return fmtTime.format(d);
  const days = (now - d) / 86400000;
  if (days < 6 && days > 0) return fmtDay.format(d);
  if (d.getFullYear() === now.getFullYear()) return fmtMonth.format(d);
  return fmtYear.format(d);
}

export function longDate(epoch) {
  if (!epoch) return '';
  const d = new Date(epoch * 1000);
  const mins = Math.round((Date.now() - d) / 60000);
  let ago = '';
  if (mins >= 0 && mins < 60) ago = rel.format(-mins, 'minute');
  else if (mins >= 0 && mins < 60 * 24) ago = rel.format(-Math.round(mins / 60), 'hour');
  return fmtLong.format(d) + (ago ? ` (${ago})` : '');
}

export function fileSize(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(n < 10737418240 ? 2 : 1)} GB`;
}

const URL_RE = /\b((?:https?:\/\/|www\.)[^\s<>"']+[^\s<>"'.,;:!?)\]])|\b([\w.+-]+@[\w-]+\.[\w.-]+\w)/gi;

export function linkify(text) {
  let out = '', last = 0;
  for (const m of text.matchAll(URL_RE)) {
    out += esc(text.slice(last, m.index));
    if (m[1]) {
      const href = m[1].startsWith('www.') ? `https://${m[1]}` : m[1];
      out += `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${esc(m[1])}</a>`;
    } else {
      out += `<a href="mailto:${esc(m[2])}" data-mailto="${esc(m[2])}">${esc(m[2])}</a>`;
    }
    last = m.index + m[0].length;
  }
  return out + esc(text.slice(last));
}

/* Plain text -> calm, readable HTML: paragraphs, links, quoted replies folded away. */
export function textToHtml(text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  const blocks = [];
  let cur = null;
  for (const line of lines) {
    const quoted = /^\s*>/.test(line);
    const kind = quoted ? 'quote' : 'text';
    if (!cur || cur.kind !== kind) { cur = { kind, lines: [] }; blocks.push(cur); }
    cur.lines.push(quoted ? line.replace(/^\s*> ?/, '') : line);
  }
  const render = (ls) => ls.join('\n').split(/\n{2,}/)
    .map((p) => p.trim() ? `<p>${linkify(p).replace(/\n/g, '<br>')}</p>` : '').join('');
  let html = '';
  blocks.forEach((b, i) => {
    if (b.kind === 'text') {
      const sig = b.lines.findIndex((l) => l === '-- ' || l === '--');
      if (sig >= 0) {
        html += render(b.lines.slice(0, sig));
        html += `<div class="faint">${render(b.lines.slice(sig))}</div>`;
      } else html += render(b.lines);
    } else {
      const inner = textToHtml(b.lines.join('\n'));
      const tail = i >= blocks.length - 2 && b.lines.length > 3;
      html += tail
        ? `<button class="quote-toggle" data-quote-toggle aria-label="Show quoted text">···</button><blockquote hidden>${inner}</blockquote>`
        : `<blockquote>${inner}</blockquote>`;
    }
  });
  return html;
}

/* ---------- toasts ---------- */
export function toast(message, { action, onAction, error = false, timeout = 4500 } = {}) {
  let host = $('.toasts');
  if (!host) { host = document.createElement('div'); host.className = 'toasts'; host.setAttribute('role', 'status'); document.body.append(host); }
  const el = document.createElement('div');
  el.className = 'toast' + (error ? ' error' : '');
  el.innerHTML = `<span>${esc(message)}</span>${action ? `<button>${esc(action)}</button>` : ''}`;
  host.append(el);
  const close = () => { el.classList.add('leaving'); setTimeout(() => el.remove(), 200); };
  if (action) el.querySelector('button').onclick = () => { close(); onAction && onAction(); };
  const t = setTimeout(close, timeout);
  return { el, close: () => { clearTimeout(t); close(); } };
}

/* ---------- menus ---------- */
let openMenu = null;
export function closeMenu() { if (openMenu) { openMenu.remove(); openMenu = null; } }

let lastAnchor = null;
export function menu(anchor, items, { width, focus = true } = {}) {
  if (anchor instanceof Element && !anchor.getClientRects().length && lastAnchor?.isConnected) anchor = lastAnchor;
  if (anchor instanceof Element) lastAnchor = anchor;
  closeMenu();
  const el = document.createElement('div');
  el.className = 'menu';
  el.setAttribute('role', 'menu');
  if (width) el.style.minWidth = width;
  for (const it of items) {
    if (it === '-') { el.append(document.createElement('hr')); continue; }
    if (it.title) { const t = document.createElement('div'); t.className = 'menu-title'; t.textContent = it.title; el.append(t); continue; }
    if (it.element) { el.append(it.element); continue; }
    const b = document.createElement('button');
    b.setAttribute('role', 'menuitem');
    if (it.active) b.classList.add('active');
    if (it.danger) b.classList.add('danger');
    if (it.tone) b.dataset.tone = it.tone;
    b.innerHTML = `${it.icon ? icon(it.icon) : ''}${it.html || ''}<span>${esc(it.label || '')}</span>${it.hint ? `<span class="faint" style="margin-left:auto">${esc(it.hint)}</span>` : ''}${it.key ? `<kbd class="menu-key">${esc(it.key)}</kbd>` : ''}`;
    b.onclick = (e) => { e.stopPropagation(); closeMenu(); it.onClick && it.onClick(); };
    el.append(b);
  }
  document.body.append(el);
  const r = anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: anchor.x, right: anchor.x, top: anchor.y, bottom: anchor.y };
  const mw = el.offsetWidth, mh = el.offsetHeight;
  let left = Math.min(r.left, innerWidth - mw - 8);
  let top = r.bottom + 6;
  if (top + mh > innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  el.style.left = `${Math.max(8, left)}px`;
  el.style.top = `${top}px`;
  openMenu = el;
  const first = el.querySelector('input, button');
  if (first && focus) setTimeout(() => first.focus(), 0);
  el.addEventListener('keydown', (e) => {
    const btns = $$('button', el);
    const i = btns.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); btns[(i + 1) % btns.length]?.focus(); }
    if (e.key === 'ArrowUp') { e.preventDefault(); btns[(i - 1 + btns.length) % btns.length]?.focus(); }
    if (e.key === 'Escape') { closeMenu(); anchor.focus && anchor.focus(); }
  });
  return el;
}

document.addEventListener('pointerdown', (e) => { if (openMenu && !openMenu.contains(e.target)) closeMenu(); }, true);
window.addEventListener('resize', closeMenu);

export const EMAIL_RE = /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/;

// `raw` is what the server gets. The name is quoted there: without quotes, "Doe, John <j@x.org>"
// is two recipients, and a sender's name could add an address of its own to your reply.
/* True while a quoted name is still open: `"Doe, John`. */
export const quoteOpen = (s) => (s.replace(/\\./g, '').match(/"/g) || []).length % 2 === 1;

/* The recipients in typed or pasted text: a list with commas, semicolons or line breaks.
   A comma can also be part of a name, `"Doe, John" <j@x.org>` or without the quotes: what
   comes before it has no @, so it can't be an address of its own. */
export function splitRecipients(text) {
  const out = [];
  let part = '';
  let name = '';                 // parts that so far look like the start of a name
  let quoted = false;
  let angle = false;
  const end = (comma) => {
    const p = part.trim();
    part = '';
    if (comma && p && !p.includes('@')) { name += p + ', '; return; }
    if (/<[^<>]+>$/.test(p)) out.push(name + p);
    else out.push(...name.split(', '), p);
    name = '';
  };
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '\\' && quoted) { part += c + (text[++i] || ''); continue; }
    if (c === '"') quoted = !quoted && /^(\\.|[^"\\\n])*"/.test(text.slice(i + 1));     // only when it is closed again
    else if (c === '<' && !quoted) angle = /^[^<>,;\n]*>/.test(text.slice(i + 1));
    else if (c === '>') angle = false;
    if (!quoted && !angle && /[,;\r\n]/.test(c)) end(c === ',');
    else part += c;
  }
  end(false);
  return out.map((x) => x.trim()).filter(Boolean);
}

export function parseRecipient(s) {
  s = s.replace(/\s+/g, ' ').trim().replace(/[,;]+$/, '');
  const m = s.match(/^(.*)<([^>]+)>$/);
  const email = (m ? m[2] : s).trim();
  let name = m ? m[1].trim() : '';
  if (/^".*"$/.test(name) && name.length > 1) name = name.slice(1, -1).replace(/\\(.)/g, '$1');
  return { name, email, valid: EMAIL_RE.test(email), raw: name ? `"${name.replace(/["\\]/g, '\\$&')}" <${email}>` : email };
}

/* Tooltips for [data-tip]. One floating element on <body>, positioned with
   fixed coordinates, so toolbars that scroll or clip (overflow) can't hide it.
   Mouse only: touch screens have no hover. */
export function installTooltips(root = document) {
  if (!matchMedia('(hover: hover)').matches || root.__tips) return;
  root.__tips = true;
  const tip = document.createElement('div');
  tip.className = 'tooltip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  document.body.append(tip);
  let current = null;
  let timer = 0;
  const hide = () => { clearTimeout(timer); current = null; tip.hidden = true; tip.classList.remove('show'); };
  let x = -1;
  let y = -1;
  const show = (target) => {
    // The toolbar may have been redrawn since the pointer arrived: use what is under it now.
    if (!target.isConnected) target = document.elementFromPoint(x, y)?.closest('[data-tip]');
    const text = target?.dataset.tip;
    if (!text) return hide();
    current = target;
    tip.textContent = text;
    tip.hidden = false;
    const r = target.getBoundingClientRect();
    const t = tip.getBoundingClientRect();
    const gap = 6;
    let top = r.bottom + gap;
    if (top + t.height > innerHeight - 4) top = r.top - t.height - gap;   // no room below: go above
    const left = Math.min(Math.max(4, r.left + r.width / 2 - t.width / 2), innerWidth - t.width - 4);
    tip.style.top = `${Math.round(top)}px`;
    tip.style.left = `${Math.round(left)}px`;
    tip.classList.add('show');
  };
  root.addEventListener('mousemove', (e) => { x = e.clientX; y = e.clientY; }, { passive: true });
  root.addEventListener('mouseover', (e) => {
    x = e.clientX; y = e.clientY;
    const target = e.target.closest?.('[data-tip]');
    if (target === current) return;
    hide();
    if (!target) return;
    current = target;
    timer = setTimeout(() => show(target), 350);
  });
  document.documentElement.addEventListener('mouseleave', hide);
  for (const evt of ['mousedown', 'scroll', 'keydown', 'blur']) addEventListener(evt, hide, true);
}
