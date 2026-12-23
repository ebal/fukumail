// The compose sheet: recipients as chips, formatted or plain text (editor.js), autosave to
// this device, server drafts, offline outbox.
import { api } from './api.js';
import { Editor } from './editor.js';
import { icon } from './icons.js';
import { store } from './store.js';
import { $, $$, esc, debounce, fileSize, toast, menu, closeMenu, parseRecipient, splitRecipients, quoteOpen } from './util.js';

class RecipientField {
  constructor(label, values, onChange) {
    this.values = [];
    this.onChange = onChange;
    this.el = document.createElement('div');
    this.el.className = 'cfield';
    this.el.innerHTML = `<label>${esc(label)}</label><div class="recips"><input type="text" autocomplete="off" spellcheck="false" aria-label="${esc(label)}"></div>`;
    this.input = $('input', this.el);
    this.box = $('.recips', this.el);
    (values || []).forEach((v) => this.add(v, false));
    this.bind();
  }

  bind() {
    // Close only our own suggestions: never a menu something else opened meanwhile.
    const close = () => { if (this.suggesting) { this.suggesting = false; closeMenu(); } };
    const suggest = debounce(async () => {
      const q = this.input.value.trim();
      if (q.length < 2 || !navigator.onLine) return close();
      try {
        const { contacts } = await api('/api/contacts/suggest?q=' + encodeURIComponent(q));
        if (!contacts.length || this.input !== document.activeElement) return close();
        this.suggesting = true;
        menu(this.input, contacts.map((c) => ({
          label: c.name ? `${c.name} — ${c.email}` : c.email, icon: 'users',
          onClick: () => { this.add(c.name ? `${c.name} <${c.email}>` : c.email); this.input.value = ''; this.input.focus(); },
        })), { focus: false, width: '18rem' });
      } catch { /* offline */ }
    }, 220);
    this.input.addEventListener('input', () => {
      // A comma ends an address, but not a name: "Doe, John <j@x.org>" is still being typed.
      const v = this.input.value;
      if (/[,;]$/.test(v) && v.includes('@') && !quoteOpen(v)) this.commit();
      else suggest();
    });
    this.input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && this.input.value.trim()) { e.preventDefault(); this.commit(); closeMenu(); this.suggesting = false; }
      if (e.key === 'ArrowDown' && $('.menu')) { e.preventDefault(); $('.menu button')?.focus(); }
      if (e.key === 'Backspace' && !this.input.value && this.values.length) this.remove(this.values.length - 1);
    });
    this.input.addEventListener('blur', () => setTimeout(() => {
      const now = document.activeElement;            // back in the field, or choosing a suggestion: not done yet
      if (now !== this.input && !$('.menu')?.contains(now)) this.commit();
    }, 150));
    this.input.addEventListener('paste', (e) => {
      const text = e.clipboardData.getData('text');
      if (!/[,;\n]/.test(text) || !text.includes('@')) return;       // one address, or only a name: paste it as text
      e.preventDefault();
      const { value, selectionStart, selectionEnd } = this.input;
      this.input.value = value.slice(0, selectionStart) + text.replace(/[\r\n]+/g, ';') + value.slice(selectionEnd);
      this.commit();
    });
    this.el.addEventListener('click', (e) => {
      const x = e.target.closest('[data-rm]');
      if (x) this.remove(Number(x.dataset.rm));
      else if (e.target === this.el || e.target === this.box) this.input.focus();
    });
  }

  commit() {
    const all = splitRecipients(this.input.value);
    this.input.value = '';
    all.forEach((v) => this.add(v));
  }

  add(raw, notify = true) {
    const r = parseRecipient(raw);
    if (!r.email || this.values.some((x) => x.email.toLowerCase() === r.email.toLowerCase())) return;
    this.values.push(r);
    this.render();
    notify && this.onChange();
  }

  remove(i) { this.values.splice(i, 1); this.render(); this.onChange(); }

  render() {
    $$('.recip', this.box).forEach((x) => x.remove());
    this.values.forEach((r, i) => {
      const span = document.createElement('span');
      span.className = 'recip' + (r.valid ? '' : ' invalid');
      span.title = r.email;
      span.innerHTML = `${esc(r.name || r.email)}<button type="button" data-rm="${i}" aria-label="Remove ${esc(r.email)}">${icon('x')}</button>`;
      this.box.insertBefore(span, this.input);
    });
  }

  get list() { this.commit(); return this.values.map((r) => r.raw); }
  get invalid() { return this.values.filter((r) => !r.valid); }
}

// Names one press of Send. (crypto.randomUUID needs https; this works everywhere.)
const newSendId = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('');

export class Composer {
  constructor(opts) {
    this.app = opts.app;
    this.opts = opts;
    this.id = opts.restoreId || 'd' + Date.now();
    this.account = opts.account;
    this.identity = opts.identity ?? '';
    this.signature = opts.signature ?? '';
    this.draftUid = opts.draft_uid || null;
    this.files = (opts.files || []).slice();
    this.forwardFiles = opts.forwardFiles || [];
    this.closed = false;
    this.dirty = false;
    this.build();
    this.saveLocal = debounce(() => this.persist(), 600);
    this.serverTimer = setInterval(() => this.saveServer(), 45000);
  }

  build() {
    const o = this.opts;
    const el = document.createElement('section');
    el.className = 'compose';
    el.setAttribute('aria-label', 'New message');
    el.innerHTML = `
      <div class="compose-head">
        <span class="title">${esc(o.subject || 'New message')}</span>
        <button class="icon-btn" data-c="min" aria-label="Minimise">${icon('minus')}</button>
        <button class="icon-btn" data-c="expand" aria-label="Expand">${icon('focus')}</button>
        <button class="icon-btn" data-c="close" aria-label="Close (keeps a draft)">${icon('x')}</button>
      </div>
      <div class="compose-fields"></div>
      <div class="compose-body"></div>
      <div class="compose-files"></div>
      <div class="compose-foot">
        <button class="btn btn-primary" data-c="send">${icon('send')}Send</button>
        <button class="icon-btn" data-c="attach" aria-label="Attach files" data-tip="Attach">${icon('clip')}</button>
        <button class="icon-btn" data-c="format" aria-label="Formatting" data-tip="Formatting: off for plain text">${icon('type')}</button>
        <span class="status" aria-live="polite"></span>
        <button class="icon-btn" data-c="save" aria-label="Save draft" data-tip="Save draft">${icon('drafts')}</button>
        <button class="icon-btn btn-danger" data-c="discard" aria-label="Discard" data-tip="Discard">${icon('trash')}</button>
        <input type="file" multiple hidden>
      </div>`;
    this.el = el;
    const changed = () => this.changed();
    this.to = new RecipientField('To', o.to, changed);
    this.cc = new RecipientField('Cc', o.cc, changed);
    this.bcc = new RecipientField('Bcc', o.bcc, changed);
    const toggles = document.createElement('span');
    toggles.className = 'toggles';
    toggles.innerHTML = '<button type="button" data-show="cc">Cc</button><button type="button" data-show="bcc">Bcc</button>';
    this.to.el.append(toggles);
    const subject = document.createElement('div');
    subject.className = 'cfield';
    subject.innerHTML = '<label>Subject</label><input type="text" aria-label="Subject">';
    this.subject = $('input', subject);
    this.subject.value = o.subject || '';
    const fields = $('.compose-fields', el);
    const from = this.buildFrom();
    fields.append(...(from ? [from] : []), this.to.el, this.cc.el, this.bcc.el, subject);
    this.cc.el.hidden = !(o.cc || []).length;
    this.bcc.el.hidden = !(o.bcc || []).length;
    if ($$('[data-show]', toggles).length) {
      toggles.addEventListener('click', (e) => {
        const b = e.target.closest('[data-show]');
        if (!b) return;
        this[b.dataset.show].el.hidden = false;
        b.hidden = true;
        this[b.dataset.show].input.focus();
      });
    }
    this.editor = new Editor({ format: o.format, html: o.html, text: o.text, onChange: () => this.changed() });
    $('.compose-body', el).append(this.editor.el);
    $('.compose-foot', el).before(this.editor.toolbar);
    this.body = this.editor.textarea;          // the plain-text field
    this.formatButton();
    this.fileInput = $('input[type=file]', el);
    this.status = $('.status', el);
    document.body.append(el);
    this.renderFiles();
    this.bind();
    setTimeout(() => {
      if (el.contains(document.activeElement)) return;      // already typing: leave the cursor there
      if (!this.to.values.length) this.to.input.focus();
      else this.editor.focus();
    }, 50);
  }

  /* From: a plain choice between your addresses, shown only when you have more than one.
     Signatures: small chips, shown only when you have more than one. */
  buildFrom() {
    const ids = this.app.identities();
    const sigs = this.app.signatures();
    if (ids.length < 2 && sigs.length < 2) return null;
    const row = document.createElement('div');
    row.className = 'cfield cfield-from';
    let html = '<label>From</label>';
    if (ids.length > 1) {
      html += `<select class="from-select" aria-label="From">${ids.map((i) => `<option value="${esc(i.id)}"${String(i.id) === String(this.identity) ? ' selected' : ''}>${esc(i.name ? `${i.name} <${i.email}>` : i.email)}</option>`).join('')}</select>`;
    } else html += `<span class="from-static">${esc(ids[0]?.email || '')}</span>`;
    if (sigs.length > 1) {
      html += `<div class="sig-chips" role="group" aria-label="Signature">${[{ id: '', name: 'No signature' }, ...sigs].map((x) =>
        `<button type="button" data-sig="${esc(x.id)}" aria-pressed="${String(x.id) === String(this.signature)}">${esc(x.name || 'Signature')}</button>`).join('')}</div>`;
    }
    row.innerHTML = html;
    row.addEventListener('change', (e) => {
      if (!e.target.matches('.from-select')) return;
      this.identity = e.target.value;
      const ident = ids.find((i) => String(i.id) === this.identity);
      if (ident && ident.signature !== undefined && ident.signature !== this.signature) this.setSignature(ident.signature || '');
      this.changed();
    });
    row.addEventListener('click', (e) => {
      const b = e.target.closest('[data-sig]');
      if (!b) return;
      this.setSignature(b.dataset.sig);
      this.changed();
    });
    return row;
  }

  formatButton() {
    const b = $('[data-c="format"]', this.el);
    const on = this.editor.format === 'html';
    b.setAttribute('aria-pressed', String(on));
    b.dataset.tip = on ? 'Formatting: off for plain text' : 'Formatting: bold, lists, links…';
  }

  /* Swap the "-- " block for another signature, leaving the rest of the text alone. */
  setSignature(id) {
    const oldText = this.app.signatureText(this.signature);
    const newText = this.app.signatureText(id);
    if (this.editor.format === 'html') {
      this.editor.setSignature(newText);
      this.signature = id;
      $$('[data-sig]', this.el).forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.sig) === String(id)));
      return;
    }
    const block = (t) => `\n\n-- \n${t}`;
    let body = this.body.value;
    if (oldText && body.includes(block(oldText))) {
      body = body.replace(block(oldText), newText ? block(newText) : '');
    } else if (newText) {
      const q = body.search(/\n\n(On .+ wrote:|---------- Forwarded message)/);
      body = q >= 0 ? body.slice(0, q) + block(newText) + body.slice(q) : body.replace(/\s*$/, '') + block(newText);
    }
    this.body.value = body;
    this.signature = id;
    $$('[data-sig]', this.el).forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.sig) === String(id)));
  }

  bind() {
    const el = this.el;
    this.subject.addEventListener('input', () => { $('.title', el).textContent = this.subject.value || 'New message'; this.changed(); });
    el.addEventListener('click', (e) => {
      const b = e.target.closest('[data-c]');
      if (!b) return;
      ({
        min: () => el.classList.toggle('minimized'),
        expand: () => el.classList.toggle('expanded'),
        close: () => this.close(),
        send: () => this.send(),
        attach: () => this.fileInput.click(),
        format: () => { if (this.editor.setFormat(this.editor.format === 'html' ? 'text' : 'html')) this.formatButton(); },
        save: () => this.saveServer(true),
        discard: () => this.discard(),
      })[b.dataset.c]?.();
    });
    $('.compose-head', el).addEventListener('dblclick', () => el.classList.toggle('minimized'));
    $('.compose-files', el).addEventListener('click', (e) => {
      const x = e.target.closest('[data-rmfile]');
      if (x) { this.files.splice(Number(x.dataset.rmfile), 1); this.renderFiles(); this.changed(); }
    });
    this.fileInput.addEventListener('change', () => { this.addFiles(this.fileInput.files); this.fileInput.value = ''; });
    el.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); this.send(); }
      if (e.key === 'Escape' && !$('.menu')) { e.preventDefault(); el.classList.add('minimized'); }
    });
    el.addEventListener('dragover', (e) => {
      if (!e.dataTransfer.types.includes('Files')) return;
      e.preventDefault();
      el.classList.add('dragover');
    });
    el.addEventListener('dragleave', (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove('dragover'); });
    el.addEventListener('drop', (e) => {
      el.classList.remove('dragover');
      if (!e.dataTransfer.files.length) return;
      e.preventDefault();
      this.addFiles(e.dataTransfer.files);
    });
  }

  addFiles(list) {
    const limit = (this.app.state.me?.app?.max_attachment_mb || 25) * 1048576;
    for (const f of list) this.files.push({ name: f.name, type: f.type || 'application/octet-stream', size: f.size, blob: f });
    const total = this.files.reduce((n, f) => n + f.size, 0);
    if (total > limit) toast(`Attachments add up to ${fileSize(total)}: over the ${fileSize(limit)} limit`, { error: true });
    this.renderFiles();
    this.changed();
  }

  renderFiles() {
    const host = $('.compose-files', this.el);
    host.innerHTML = this.files.map((f, i) =>
      `<span class="chip">${icon('clip')}${esc(f.name)} <span class="faint">${fileSize(f.size)}</span><button class="x" data-rmfile="${i}" aria-label="Remove">${icon('x')}</button></span>`).join('')
      + this.forwardFiles.map((a) => `<span class="chip" title="Forwarded with the message">${icon('forward')}${esc(a.filename)} <span class="faint">${fileSize(a.size)}</span></span>`).join('');
  }

  changed() {
    this.dirty = true;
    this.sendId = null;          // edited: a different message from the one sent before
    this.status.textContent = '';
    this.saveLocal();
  }

  payload() {
    const o = this.opts;
    const { text, html } = this.editor.value();
    return {
      account: this.account, identity: this.identity || undefined, signature: this.signature,
      to: this.to.list, cc: this.cc.list, bcc: this.bcc.list,
      subject: this.subject.value, text, html, format: this.editor.format,
      in_reply_to: o.in_reply_to, references: o.references, reply_of: o.reply_of,
      forward_of: o.forward_of, include_attachments: true, draft_uid: this.draftUid,
    };
  }

  isEmpty() {
    const sig = (this.app.signatureText(this.signature) || '').trim();
    const value = this.editor.text;
    const body = (sig ? value.replace(sig, '') : value).replace(/^\s*--\s*$/m, '').trim();
    return !this.to.values.length && !this.subject.value.trim() && !body && !this.files.length;
  }

  async persist() {
    if (this.closed || this.isEmpty()) return;
    const p = this.payload();
    await store.put('drafts', { id: this.id, ...p, forwardFiles: this.forwardFiles, files: this.files, updated: Date.now() }).catch(() => {});
    this.status.textContent = 'Saved on this device';
    this.app.renderOutbox();
  }

  form(payload) {
    const fd = new FormData();
    fd.append('message', JSON.stringify(payload));
    for (const f of this.files) fd.append('attachments', f.blob, f.name);
    return fd;
  }

  async saveServer(manual = false) {
    if (this.closed || !this.dirty || this.isEmpty()) { if (manual) toast('Nothing to save yet'); return; }
    if (!navigator.onLine) { if (manual) toast('Offline: the draft is saved on this device'); return; }
    try {
      const res = await api('/api/drafts', { method: 'POST', form: this.form(this.payload()) });
      this.draftUid = res.uid || null;
      this.dirty = false;
      this.status.textContent = res.warning || 'Draft saved';
      if (manual) toast(res.warning || 'Draft saved', { error: !!res.warning });
    } catch (e) {
      if (manual) toast(e.message, { error: true });
    }
  }

  async send() {
    if (!this.to.list.length && !this.cc.list.length && !this.bcc.list.length) {
      toast('Add at least one recipient'); this.to.input.focus(); return;
    }
    const bad = [...this.to.invalid, ...this.cc.invalid, ...this.bcc.invalid];
    if (bad.length) { toast(`Check this address: ${bad[0].email}`, { error: true }); return; }
    if (!this.subject.value.trim() && !confirm('Send without a subject?')) return;
    // The same message keeps its id when it is sent again (from the outbox, after a lost
    // connection), so the server can tell and doesn't send it twice.
    this.sendId ||= newSendId();
    const payload = { ...this.payload(), send_id: this.sendId };
    if (!(await this.app.runIntercept('beforeSend', payload, this))) return;
    const sendBtn = $('[data-c="send"]', this.el);
    sendBtn.disabled = true;
    this.status.textContent = 'Sending…';
    try {
      if (!navigator.onLine) throw Object.assign(new Error('offline'), { offline: true });
      const res = await api('/api/send', { method: 'POST', form: this.form(payload) });
      this.finish();
      toast(res.warning || 'Sent', res.warning ? { error: true, timeout: 12000 } : {});
      this.app.emit('sent', payload);
      if (payload.reply_of) this.app.refresh();
    } catch (e) {
      if (e.offline) {
        await store.put('outbox', { kind: 'send', created: Date.now(), payload, files: this.files });
        this.finish();
        toast('You\'re offline. It will be sent when you reconnect.');
      } else {
        sendBtn.disabled = false;
        this.status.textContent = '';
        toast(e.message, { error: true });
      }
    }
  }

  // While something else (the undo-send plugin) holds the message: out of sight, not saved
  // anywhere, and no local draft left behind if the page closes. resume() brings it back.
  async hold() {
    this.closed = true;
    this.el.hidden = true;
    await store.del('drafts', this.id).catch(() => {});
    this.app.renderOutbox();
  }

  async resume() {
    this.closed = false;
    this.el.hidden = false;
    this.dirty = true;
    $('[data-c="send"]', this.el).disabled = false;
    this.status.textContent = '';
    await this.persist();
    this.editor.focus(false);
  }

  async finish() {
    this.closed = true;
    clearInterval(this.serverTimer);
    await store.del('drafts', this.id).catch(() => {});
    this.el.remove();
    this.app.renderOutbox();
  }

  async close(silent = false) {
    if (!this.isEmpty() && !silent) {
      await this.persist();
      if (this.dirty) await this.saveServer();
      toast('Kept as a draft');
    } else if (this.isEmpty()) {
      await store.del('drafts', this.id).catch(() => {});
    }
    this.closed = true;
    clearInterval(this.serverTimer);
    this.el.remove();
    this.app.renderOutbox();
  }

  async discard() {
    if (!this.isEmpty() && !confirm('Discard this message?')) return;
    if (this.draftUid && navigator.onLine) {
      try {
        const acc = this.app.state.accounts.find((a) => a.id === this.account);
        const drafts = acc?.folders?.find((f) => f.role === 'drafts');
        if (drafts) await api('/api/messages/delete', { method: 'POST', body: { account: this.account, folder: drafts.id, uids: [this.draftUid] } });
      } catch { /* leave it */ }
    }
    await this.finish();
    toast('Discarded');
  }

  focus() { this.el.classList.remove('minimized'); this.editor.focus(false); }
}
