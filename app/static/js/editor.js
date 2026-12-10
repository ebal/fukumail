// The composer's text: formatted (a small rich-text editor) or plain text.
//
// Formatted text is the browser's own editable area with a short toolbar: bold, italic,
// underline, strikethrough, lists, links, quotes and "remove formatting". It uses the
// browser's editing commands, so Undo/Redo work as usual. Everything that enters it (pasted,
// dropped, a quoted message, a restored draft) is rebuilt from a short list of allowed tags
// first; the server cleans the HTML again before it sends it. Sent mail carries no colours or
// fonts: recipients read it in their own.
import { icon } from './icons.js';
import { esc } from './util.js';

// Tags kept from pasted or quoted HTML, and what they become.
const KEEP = {
  B: 'b', STRONG: 'b', I: 'i', EM: 'i', U: 'u', S: 's', STRIKE: 's', DEL: 's',
  A: 'a', UL: 'ul', OL: 'ol', LI: 'li', BLOCKQUOTE: 'blockquote', BR: 'br',
  P: 'div', DIV: 'div', PRE: 'pre', CODE: 'code', HR: 'hr',
  H1: 'div', H2: 'div', H3: 'div', H4: 'div', H5: 'div', H6: 'div',
  SECTION: 'div', ARTICLE: 'div', HEADER: 'div', FOOTER: 'div', ADDRESS: 'div', CENTER: 'div',
};
const TABLE = { TABLE: 'table', THEAD: 'thead', TBODY: 'tbody', TFOOT: 'tfoot', TR: 'tr', TD: 'td', TH: 'th' };
const DROP = new Set(['SCRIPT', 'STYLE', 'TITLE', 'META', 'LINK', 'HEAD', 'TEMPLATE', 'NOSCRIPT', 'SVG', 'MATH',
  'IMG', 'PICTURE', 'VIDEO', 'AUDIO', 'IFRAME', 'OBJECT', 'EMBED', 'FORM', 'INPUT', 'BUTTON', 'SELECT', 'TEXTAREA']);
const BLOCK = new Set(['DIV', 'P', 'UL', 'OL', 'LI', 'BLOCKQUOTE', 'PRE', 'HR', 'TABLE', 'TR',
  'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'ADDRESS', 'CENTER']);
const FORMATTED = 'b,strong,i,em,u,s,strike,del,a,ul,ol,blockquote,pre,code,hr,table';

export const safeHref = (href) => (/^(https?:|mailto:)/i.test((href || '').trim()) ? href.trim() : '');

/* Rebuild HTML from the allowed tags only: no attributes but a link's address (and a table
   cell's span), no styles, classes, images or scripts. Pasted text from Word or a web page
   keeps its bold, italics, links, lists and quotes. tables: keep tables (quoted mail). */
export function cleanHtml(html, { tables = false } = {}) {
  const doc = new DOMParser().parseFromString(html || '', 'text/html');   // inert: nothing loads or runs
  const out = document.createElement('div');
  const walk = (from, to) => {
    for (const n of from.childNodes) {
      if (n.nodeType === 3) { to.append(n.data); continue; }
      if (n.nodeType !== 1 || DROP.has(n.nodeName)) continue;
      const name = KEEP[n.nodeName] || (tables && TABLE[n.nodeName]);
      let el = null;
      if (name === 'a') {
        const href = safeHref(n.getAttribute('href'));
        if (href) { el = document.createElement('a'); el.setAttribute('href', href); }
      } else if (name) {
        el = document.createElement(name);
        if (name === 'td' || name === 'th') {
          for (const k of ['colspan', 'rowspan']) if (/^\d{1,2}$/.test(n.getAttribute(k) || '')) el.setAttribute(k, n.getAttribute(k));
        }
        if (name === 'ol' && /^\d{1,4}$/.test(n.getAttribute('start') || '')) el.setAttribute('start', n.getAttribute('start'));
        // The composer's own markers: where the signature and the quoted message are.
        if (name === 'div') for (const k of ['data-sig', 'data-quote']) if (n.hasAttribute(k)) el.setAttribute(k, '');
      } else if (!tables && TABLE[n.nodeName]) {
        el = document.createElement(n.nodeName === 'TR' || n.nodeName === 'TABLE' ? 'div' : 'span');
        if (n.nodeName === 'TD' || n.nodeName === 'TH') to.append(' ');
      }
      // Headings and styled spans (Google Docs, Word) keep their bold and italics.
      const st = n.getAttribute('style') || '';
      let inner = el || to;
      const wrap = (tag) => { const w = document.createElement(tag); inner.append(w); inner = w; };
      if (el) to.append(el);
      if (/^H[1-6]$/.test(n.nodeName)) wrap('b');
      else if (n.nodeName === 'B' && /font-weight\s*:\s*(normal|[1-4]00)/i.test(st)) {
        // Google Docs wraps everything in <b style="font-weight:normal">
        el.remove();
        el = null;
        inner = to;
      } else if (!name) {
        if (/font-weight\s*:\s*(bold|[6-9]00)/i.test(st)) wrap('b');
        if (/font-style\s*:\s*italic/i.test(st)) wrap('i');
        if (/text-decoration[^;]*underline/i.test(st)) wrap('u');
        if (/text-decoration[^;]*line-through/i.test(st)) wrap('s');
      }
      if (name !== 'br' && name !== 'hr') walk(n, inner);
    }
  };
  walk(doc.body, out);
  return out.innerHTML;
}

/* Plain text from the editor, for the text part of the mail (and plain-text readers):
   **bold**, "- " and "1. " lists, "> " quotes, and a link's address after its words. */
export function htmlToText(root) {
  const lines = (node) => {
    const res = [];
    let cur = null;
    const add = (s) => { cur = (cur ?? '') + s; };
    const end = () => { if (cur !== null) { res.push(cur.replace(/\s+$/, '')); cur = null; } };
    const inline = (n) => {
      for (const c of n.childNodes) {
        if (c.nodeType === 3) {
          const t = c.data.replace(/[\s ]+/g, ' ');
          if (cur || t.trim()) add(cur ? t : t.replace(/^ +/, ''));
        } else if (c.nodeType !== 1) continue;
        else if (c.nodeName === 'BR') { res.push((cur ?? '').replace(/\s+$/, '')); cur = null; }
        else if (BLOCK.has(c.nodeName)) { end(); res.push(...block(c)); }
        else if ((c.nodeName === 'B' || c.nodeName === 'STRONG') && c.textContent.trim()) { add('**'); inline(c); add('**'); }
        else if (c.nodeName === 'A') {
          inline(c);
          const href = c.getAttribute('href') || '';
          if (href && href.replace(/^mailto:/i, '') !== c.textContent.trim()) add(` <${href}>`);
        } else inline(c);
      }
    };
    inline(node);
    end();
    return res;
  };
  const block = (el) => {
    const name = el.nodeName;
    if (name === 'UL' || name === 'OL') {
      const out = [];
      let i = Number(el.getAttribute('start') || 1);
      for (const li of el.children) {
        if (li.nodeName !== 'LI') { out.push(...block(li)); continue; }
        const mark = name === 'UL' ? '- ' : `${i++}. `;
        const ls = lines(li);
        if (!ls.length) out.push(mark.trimEnd());
        ls.forEach((l, k) => out.push((k ? ' '.repeat(mark.length) : mark) + l));
      }
      return out;
    }
    if (name === 'BLOCKQUOTE') return lines(el).map((l) => (l ? `> ${l}` : '>'));
    if (name === 'HR') return ['---'];
    if (name === 'PRE') return el.textContent.replace(/\n$/, '').split('\n');
    if (name === 'P') return [...lines(el), ''];
    // A blank line before the signature and the quoted message, as in plain text.
    if (el.hasAttribute('data-sig') || el.hasAttribute('data-quote')) return ['', ...lines(el)];
    return lines(el);
  };
  // "-- " (with its space) is how mail programs recognise a signature.
  return lines(root).join('\n').replace(/\n{3,}/g, '\n\n').replace(/\s+$/, '').replace(/^--$/gm, '-- ');
}

/* Plain text to editor HTML: a line per <div>, "> " lines as a quote. */
export function textToHtml(text) {
  const src = String(text ?? '').split('\n');
  let out = '';
  for (let i = 0; i < src.length;) {
    if (/^>/.test(src[i])) {
      const q = [];
      while (i < src.length && /^>/.test(src[i])) q.push(src[i++].replace(/^> ?/, ''));
      out += `<blockquote>${textToHtml(q.join('\n'))}</blockquote>`;
    } else {
      out += `<div>${esc(src[i]) || '<br>'}</div>`;
      i++;
    }
  }
  return out;
}

export const signatureHtml = (text) => `<div data-sig>-- <br>${esc(text).replace(/\n/g, '<br>')}</div>`;

const TOOLS = [
  ['bold', 'bold', 'Bold', 'B'],
  ['italic', 'italic', 'Italic', 'I'],
  ['underline', 'underline', 'Underline', 'U'],
  ['strikeThrough', 'strike', 'Strikethrough'],
  ['insertUnorderedList', 'list', 'Bulleted list', '⇧8'],
  ['insertOrderedList', 'olist', 'Numbered list', '⇧7'],
  ['link', 'link', 'Link', 'K'],
  ['quote', 'quote', 'Quote'],
  ['removeFormat', 'clearformat', 'Remove formatting'],
];
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);

export class Editor {
  /* format: 'html' | 'text'; html or text: what to start with; onChange: called on every edit. */
  constructor({ format = 'html', html = '', text = '', onChange = () => {}, placeholder = 'Write something kind…' }) {
    this.onChange = onChange;
    this.format = format === 'text' ? 'text' : 'html';
    this.el = document.createElement('div');
    this.el.className = 'ed';
    this.el.innerHTML = `<div class="ed-area" contenteditable="true" role="textbox" aria-multiline="true" aria-label="Message" data-placeholder="${esc(placeholder)}"></div>
      <textarea class="ed-text" aria-label="Message" placeholder="${esc(placeholder)}"></textarea>`;
    this.area = this.el.querySelector('.ed-area');
    this.textarea = this.el.querySelector('.ed-text');
    this.toolbar = document.createElement('div');
    this.toolbar.className = 'ed-bar';
    this.toolbar.setAttribute('role', 'toolbar');
    this.toolbar.setAttribute('aria-label', 'Formatting');
    const mod = MAC ? '⌘' : 'Ctrl+';
    this.toolbar.innerHTML = `<div class="ed-tools">${TOOLS.map(([cmd, ic, label, key]) =>
      `<button type="button" class="icon-btn" data-ed="${cmd}" aria-label="${label}" data-tip="${label}${key ? ` (${mod}${key})` : ''}"${['link', 'quote', 'removeFormat'].includes(cmd) ? '' : ' aria-pressed="false"'}>${icon(ic)}</button>`).join('')}</div>
      <form class="ed-link" hidden><input class="input" type="text" inputmode="url" placeholder="Paste or type a link" aria-label="Link address" spellcheck="false">
        <button class="btn btn-sm btn-primary">Add link</button><button type="button" class="btn btn-sm" data-ed-link="remove">Remove</button><button type="button" class="icon-btn" data-ed-link="close" aria-label="Close">${icon('x')}</button></form>`;
    if (this.format === 'html') this.area.innerHTML = html ? cleanHtml(html, { tables: true }) : textToHtml(text);
    else this.textarea.value = text || (html ? htmlToText(this.fromHtml(html)) : '');
    this.show();
    this.bind();
  }

  fromHtml(html) { const d = document.createElement('div'); d.innerHTML = cleanHtml(html, { tables: true }); return d; }

  show() {
    const rich = this.format === 'html';
    this.area.hidden = !rich;
    this.textarea.hidden = rich;
    this.toolbar.hidden = !rich;
  }

  get target() { return this.format === 'html' ? this.area : this.textarea; }

  /* {text, html}: html only when the message has formatting, else it goes out as plain text. */
  value() {
    if (this.format === 'text') return { text: this.textarea.value, html: undefined };
    const text = htmlToText(this.area);
    return { text, html: this.formatted() ? this.area.innerHTML : undefined };
  }

  formatted() { return this.format === 'html' && !!this.area.querySelector(FORMATTED); }

  get text() { return this.value().text; }

  /* What you wrote, without the signature and the quoted message: {text, html}. html is ''
     when there's no formatting. (Templates saves this.) */
  ownPart() {
    if (this.format === 'text') {
      const t = this.textarea.value;
      const cut = t.search(/^(-- |On .+ wrote:|---------- Forwarded message ----------)$/m);
      return { text: (cut >= 0 ? t.slice(0, cut) : t).replace(/\s+$/, ''), html: '' };
    }
    const d = this.area.cloneNode(true);
    d.querySelectorAll('[data-sig], [data-quote]').forEach((x) => x.remove());
    return { text: htmlToText(d), html: d.querySelector(FORMATTED) ? d.innerHTML : '' };
  }

  /* Insert {text, html} at the cursor (at the start if the cursor was never in the text).
     html is cleaned first; plain text keeps its lines. */
  insert({ text = '', html = '' }) {
    if (this.format === 'text') {
      const t = this.textarea;
      t.focus();
      const add = text || htmlToText(this.fromHtml(html));
      t.setRangeText(add, t.selectionStart, t.selectionEnd, 'end');
      this.onChange();
      return;
    }
    if (!this.saved) this.focus(true);
    this.insertHtml(html ? cleanHtml(html, { tables: true }) : textToHtml(text));
  }

  /* Switch between formatted and plain text. Going plain asks first when formatting would go. */
  setFormat(format) {
    if (format === this.format) return true;
    if (format === 'text') {
      if (this.formatted() && !confirm('Switch to plain text? Bold, links, lists and other formatting will be removed.')) return false;
      this.textarea.value = htmlToText(this.area);
    } else {
      this.area.innerHTML = textToHtml(this.textarea.value);
    }
    this.format = format;
    this.show();
    this.focus();
    this.onChange();
    return true;
  }

  focus(atStart = true) {
    const t = this.target;
    t.focus();
    if (!atStart) return;
    if (t === this.textarea) { t.setSelectionRange(0, 0); t.scrollTop = 0; return; }
    const r = document.createRange();
    const first = this.area.firstElementChild;
    r.setStart(first && !first.matches('blockquote, [data-sig]') ? first : this.area, 0);
    r.collapse(true);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    this.area.scrollTop = 0;
  }

  /* Swap the signature block (formatted text; plain text is handled by the composer). */
  setSignature(text) {
    const old = this.area.querySelector('[data-sig]');
    if (!text) { old?.remove(); this.onChange(); return; }
    const tpl = document.createElement('template');
    tpl.innerHTML = signatureHtml(text);
    if (old) old.replaceWith(tpl.content);
    else {
      const quote = this.area.querySelector('[data-quote]');
      if (quote) quote.before(tpl.content);
      else this.area.append(tpl.content);
    }
    this.onChange();
  }

  // Put the cursor back where it was in the text: a tap on a toolbar button can take it away.
  focusArea() {
    const sel = getSelection();
    if (sel.rangeCount && this.area.contains(sel.anchorNode) && document.activeElement === this.area) return;
    this.area.focus();
    if (this.saved && this.area.contains(this.saved.startContainer)) { sel.removeAllRanges(); sel.addRange(this.saved); }
  }

  exec(cmd, value = null) {
    this.focusArea();
    document.execCommand(cmd, false, value);
    this.state();
    this.onChange();
  }

  quote() {
    this.focusArea();
    const sel = getSelection();
    const inQuote = sel.rangeCount && sel.getRangeAt(0).startContainer.parentElement?.closest('blockquote');
    this.exec('formatBlock', inQuote && this.area.contains(inQuote) ? 'div' : 'blockquote');
  }

  insertHtml(html) {
    this.focusArea();
    document.execCommand('insertHTML', false, html);
    this.onChange();
  }

  // Bold/italic/... buttons show whether the text at the cursor has them.
  state() {
    if (this.format !== 'html' || !this.area.contains(getSelection().anchorNode)) return;
    for (const b of this.toolbar.querySelectorAll('[aria-pressed]')) {
      let on = false;
      try { on = document.queryCommandState(b.dataset.ed); } catch { /* not supported */ }
      // A link is underlined by its look, not by Underline.
      if (on && b.dataset.ed === 'underline') {
        const at = getSelection().anchorNode;
        const el = at?.nodeType === 1 ? at : at?.parentElement;
        if (el?.closest('a') && !el.closest('u')) on = false;
      }
      b.setAttribute('aria-pressed', String(on));
    }
  }

  openLink() {
    const sel = getSelection();
    if (!sel.rangeCount || !this.area.contains(sel.anchorNode)) { this.area.focus(); }
    this.range = getSelection().rangeCount ? getSelection().getRangeAt(0).cloneRange() : null;
    const a = this.range?.startContainer.parentElement?.closest('a');
    const form = this.toolbar.querySelector('.ed-link');
    this.toolbar.querySelector('.ed-tools').hidden = true;
    form.hidden = false;
    form.querySelector('[data-ed-link="remove"]').hidden = !a;
    const input = form.querySelector('input');
    input.value = a?.getAttribute('href') || '';
    input.focus();
  }

  closeLink(refocus = true) {
    this.toolbar.querySelector('.ed-link').hidden = true;
    this.toolbar.querySelector('.ed-tools').hidden = false;
    if (refocus) this.restore();
  }

  restore() {
    this.area.focus();
    if (this.range) { const s = getSelection(); s.removeAllRanges(); s.addRange(this.range); }
  }

  addLink(raw) {
    let href = raw.trim();
    if (!href) return this.closeLink();
    if (!/^[a-z][\w+.-]*:/i.test(href)) href = /^[^\s/]+@[^\s/]+\.[^\s/]+$/.test(href) ? `mailto:${href}` : `https://${href}`;
    if (!safeHref(href)) return;
    this.closeLink();
    const a = this.range?.startContainer.parentElement?.closest('a');
    if (a && this.area.contains(a)) { a.setAttribute('href', href); this.onChange(); return; }
    if (!this.range || this.range.collapsed) this.insertHtml(`<a href="${esc(href)}">${esc(href.replace(/^mailto:/i, ''))}</a>&nbsp;`);
    else this.exec('createLink', href);
  }

  // "- ", "* ", "1. " and "> " at the start of a line start a list or a quote.
  shortcut(e) {
    const sel = getSelection();
    if (!sel.rangeCount || !sel.isCollapsed) return false;
    const range = sel.getRangeAt(0);
    let blockEl = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    blockEl = blockEl.closest('div, p, li, blockquote');
    if (!blockEl || !this.area.contains(blockEl) || blockEl === this.area) blockEl = this.area;
    if (blockEl.closest('li')) return false;
    const before = document.createRange();
    before.setStart(blockEl, 0);
    before.setEnd(range.startContainer, range.startOffset);
    const typed = before.toString();
    const cmd = { '-': 'insertUnorderedList', '*': 'insertUnorderedList', '1.': 'insertOrderedList', '>': 'quote' }[typed];
    if (!cmd) return false;
    e.preventDefault();
    sel.removeAllRanges();
    sel.addRange(before);
    document.execCommand('delete');
    if (cmd === 'quote') this.quote(); else this.exec(cmd);
    return true;
  }

  bind() {
    try { document.execCommand('styleWithCSS', false, false); } catch { /* old browsers */ }
    try { document.execCommand('defaultParagraphSeparator', false, 'div'); } catch { /* old browsers */ }
    this.textarea.addEventListener('input', () => this.onChange());
    this.area.addEventListener('input', () => { this.onChange(); this.state(); });
    this.area.addEventListener('keyup', () => this.state());
    this.area.addEventListener('mouseup', () => this.state());
    this.area.addEventListener('keydown', (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && !e.shiftKey && e.key.toLowerCase() === 'k') { e.preventDefault(); this.openLink(); }
      else if (mod && e.shiftKey && e.code === 'Digit8') { e.preventDefault(); this.exec('insertUnorderedList'); }
      else if (mod && e.shiftKey && e.code === 'Digit7') { e.preventDefault(); this.exec('insertOrderedList'); }
      else if (mod && e.shiftKey && e.key.toLowerCase() === 'v') this.plainPaste = true;
      else if (e.key === ' ' && !mod) this.shortcut(e);
    });
    this.area.addEventListener('paste', (e) => {
      const data = e.clipboardData;
      if (!data || [...data.types].includes('Files')) return;   // files are attachments: the composer takes them
      e.preventDefault();
      const html = data.getData('text/html');
      const plain = this.plainPaste || !html;
      this.plainPaste = false;
      this.insertHtml(plain ? textToHtml(data.getData('text/plain')).replace(/^<div>([\s\S]*?)<\/div>$/, '$1') : cleanHtml(html));
    });
    this.area.addEventListener('drop', (e) => {
      const data = e.dataTransfer;
      if (!data || data.files.length) return;
      const html = data.getData('text/html');
      const text = data.getData('text/plain');
      if (!html && !text) return;
      e.preventDefault();
      const pos = document.caretRangeFromPoint?.(e.clientX, e.clientY);
      if (pos) { const s = getSelection(); s.removeAllRanges(); s.addRange(pos); }
      this.insertHtml(html ? cleanHtml(html) : textToHtml(text));
    });
    // Buttons don't take the focus, so the selection stays where it was; and where it was is
    // remembered, for when a tap takes it anyway.
    for (const ev of ['mousedown', 'pointerdown']) {
      this.toolbar.addEventListener(ev, (e) => { if (e.target.closest('.ed-tools button')) e.preventDefault(); });
    }
    const remember = () => {
      if (!this.area.isConnected) { document.removeEventListener('selectionchange', remember); return; }
      const sel = getSelection();
      if (sel.rangeCount && this.area.contains(sel.anchorNode)) this.saved = sel.getRangeAt(0).cloneRange();
    };
    document.addEventListener('selectionchange', remember);
    this.toolbar.addEventListener('click', (e) => {
      const b = e.target.closest('[data-ed]');
      if (b) {
        const cmd = b.dataset.ed;
        if (cmd === 'link') this.openLink();
        else if (cmd === 'quote') this.quote();
        else if (cmd === 'removeFormat') { this.exec('removeFormat'); this.exec('unlink'); }
        else this.exec(cmd);
        return;
      }
      const l = e.target.closest('[data-ed-link]');
      if (l?.dataset.edLink === 'close') this.closeLink();
      if (l?.dataset.edLink === 'remove') {
        this.closeLink();
        const a = this.range?.startContainer.parentElement?.closest('a');
        if (a) { const r = document.createRange(); r.selectNodeContents(a); const s = getSelection(); s.removeAllRanges(); s.addRange(r); }
        this.exec('unlink');
      }
    });
    const form = this.toolbar.querySelector('.ed-link');
    form.addEventListener('submit', (e) => { e.preventDefault(); this.addLink(form.querySelector('input').value); });
    form.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); this.closeLink(); } });
  }
}
