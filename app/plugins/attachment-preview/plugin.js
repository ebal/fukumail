// Attachment preview: a click on a PDF, picture or text attachment opens it in a large
// preview. PDFs use the browser's own viewer, or pages drawn on the server where the
// browser has none (Android). Arrows (or ← →) move between the attachments of a message.
FukuMail.plugin('attachment-preview', (app, settings = {}) => {
  const { esc, icon, qs, api } = app;
  const { fileSize } = app.util;
  const P = '/api/plugins/attachment-preview';
  const pdfViewer = navigator.pdfViewerEnabled !== false;     // false on Android Chrome and some others
  const ext = (a) => ((a.filename || '').split('.').pop() || '').toLowerCase();
  const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
  const IMAGE_EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp'];
  const TEXT_EXT = ['txt', 'log', 'csv', 'tsv', 'md', 'json', 'xml', 'yaml', 'yml', 'ini', 'conf', 'cfg', 'diff', 'patch', 'sh', 'py', 'js', 'css', 'sql'];
  const OFFICE_EXT = ['docx', 'xlsx', 'pptx', 'odt', 'ods', 'odp'];
  const OFFICE_TYPES = ['application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'application/vnd.oasis.opendocument.text', 'application/vnd.oasis.opendocument.spreadsheet',
    'application/vnd.oasis.opendocument.presentation'];
  const kindOf = (a) => {
    if (a.inline) return null;
    const t = (a.content_type || '').toLowerCase();
    if (settings.office !== false && (OFFICE_TYPES.includes(t) || OFFICE_EXT.includes(ext(a)))) return 'office';
    if (t === 'application/pdf' || ext(a) === 'pdf') return 'pdf';
    if (IMAGE_TYPES.includes(t) || IMAGE_EXT.includes(ext(a))) return 'image';
    if (t === 'text/plain' || t === 'text/csv' || t === 'text/markdown' || t === 'application/json' || TEXT_EXT.includes(ext(a))) return 'text';
    return null;
  };
  let box = null;

  const where = (msg, a) => ({ account: msg.account, folder: msg.folder, uid: msg.uid, part: a.part });
  const url = (path, msg, a, extra = {}) => `${P}/${path}?${qs({ ...where(msg, a), ...extra })}`;
  const downloadUrl = (msg, a) => `/api/attachment?${qs(where(msg, a))}`;

  app.on('message', ({ msg, el }) => {
    const files = (msg.attachments || []).filter((a) => kindOf(a));
    if (!files.length || !el) return;
    for (const chip of el.querySelectorAll('.attachment')) {
      const part = Number(new URL(chip.href, location.href).searchParams.get('part'));
      const i = files.findIndex((a) => a.part === part);
      if (i < 0) continue;
      chip.classList.add('prv-chip');
      chip.dataset.tip = 'Preview';
      chip.insertAdjacentHTML('beforeend', `<span class="prv-eye" aria-hidden="true">${icon('eye')}</span>`);
      chip.addEventListener('click', (e) => {
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;   // keep "open in new tab" etc.
        e.preventDefault();
        open(msg, files, i);
      });
    }
  });

  function open(msg, files, i) {
    close();
    const a = files[i];
    const kind = kindOf(a);
    const many = files.length > 1;
    const openUrl = kind === 'pdf' ? url('file', msg, a) : kind === 'image' ? url('image', msg, a) : downloadUrl(msg, a) + '&inline=1';
    box = document.createElement('div');
    box.className = 'prv';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', `Preview of ${a.filename}`);
    box.innerHTML = `<div class="prv-panel">
      <header class="prv-bar">
        <span class="prv-icon k-${kind}">${icon(kind === 'image' ? 'image' : 'file')}</span>
        <span class="prv-name"><b>${esc(a.filename)}</b><span class="faint">${fileSize(a.size)}${many ? ` · ${i + 1} of ${files.length}` : ''}</span></span>
        ${many ? `<button class="icon-btn" data-prv="prev" data-tip="Previous (←)" aria-label="Previous attachment" ${i === 0 ? 'disabled' : ''}>${icon('back')}</button>
          <button class="icon-btn prv-fwd" data-prv="next" data-tip="Next (→)" aria-label="Next attachment" ${i === files.length - 1 ? 'disabled' : ''}>${icon('back')}</button>` : ''}
        <a class="icon-btn" href="${esc(openUrl)}" target="_blank" rel="noopener" data-tip="Open in a new tab" aria-label="Open in a new tab">${icon('external')}</a>
        <a class="icon-btn" href="${esc(downloadUrl(msg, a))}" download="${esc(a.filename)}" data-tip="Download" aria-label="Download">${icon('download')}</a>
        <button class="icon-btn" data-prv="close" data-tip="Close (Esc)" aria-label="Close">${icon('x')}</button>
      </header>
      <div class="prv-body k-${kind}"><div class="spinner"></div></div>
    </div>`;
    document.body.append(box);
    const body = box.querySelector('.prv-body');
    const mine = box;
    show(kind, msg, a, body, () => box === mine);

    box.addEventListener('click', (e) => {
      const b = e.target.closest('[data-prv]');
      if (e.target === box || b?.dataset.prv === 'close') return close();
      if (b?.dataset.prv === 'prev' && i > 0) open(msg, files, i - 1);
      if (b?.dataset.prv === 'next' && i < files.length - 1) open(msg, files, i + 1);
      const img = e.target.closest('.prv-img img');
      if (img) img.classList.toggle('full');           // click a picture: actual size / fit
    });
    box._keys = (e) => {
      if (!box) return;
      if (e.key === 'Escape') close();
      else if (e.key === 'ArrowLeft' && many && i > 0) open(msg, files, i - 1);
      else if (e.key === 'ArrowRight' && many && i < files.length - 1) open(msg, files, i + 1);
      else return;
      e.preventDefault();
      e.stopImmediatePropagation();
    };
    // While the preview is open, keys belong to it, not to the mail shortcuts underneath.
    box._block = (e) => { if (box && !['Escape', 'ArrowLeft', 'ArrowRight', 'Tab'].includes(e.key)) e.stopImmediatePropagation(); };
    addEventListener('keydown', box._keys, true);
    addEventListener('keydown', box._block, true);
    box.querySelector('[data-prv="close"]').focus();
  }

  const fallback = (msg, a, text) => `<div class="prv-none">${icon('file')}<p>${esc(text)}</p>
    <p><a class="btn btn-primary" href="${esc(downloadUrl(msg, a))}" download="${esc(a.filename)}">${icon('download')}Download</a></p></div>`;

  async function show(kind, msg, a, body, current) {
    if (kind === 'image') {
      body.innerHTML = `<div class="prv-img"><img alt="${esc(a.filename)}" src="${esc(url('image', msg, a))}"></div>`;
      body.querySelector('img').onerror = () => { body.innerHTML = fallback(msg, a, "This picture can't be shown here."); };
      return;
    }
    if (kind === 'office') {
      try {
        const res = await api(url('office', msg, a));
        if (!current()) return;
        body.innerHTML = officeHtml(res);
        body.addEventListener('click', (e) => {
          const tab = e.target.closest('[data-sheet]');
          if (!tab) return;
          for (const t of body.querySelectorAll('[data-sheet]')) t.classList.toggle('on', t === tab);
          for (const s of body.querySelectorAll('.prv-sheet')) s.hidden = s.dataset.n !== tab.dataset.sheet;
        });
      } catch (err) {
        if (current()) body.innerHTML = fallback(msg, a, err.message);
      }
      return;
    }
    if (kind === 'text') {
      try {
        const res = await api(url('text', msg, a));
        if (!current()) return;
        body.innerHTML = `<pre class="prv-text">${esc(res.text)}</pre>${res.truncated ? '<p class="prv-cut faint">The file is longer: download it to see the rest.</p>' : ''}`;
      } catch (err) {
        if (current()) body.innerHTML = fallback(msg, a, err.message);
      }
      return;
    }
    if (pdfViewer) {
      body.innerHTML = `<iframe class="prv-frame" title="${esc(a.filename)}" src="${esc(url('file', msg, a))}"></iframe>`;
      return;
    }
    // No PDF viewer in this browser: pages drawn on the server, loaded as you scroll.
    try {
      const info = await api(url('pdf-info', msg, a));
      if (!current()) return;
      if (!info.render) { body.innerHTML = fallback(msg, a, "This browser can't show PDFs inside the page."); return; }
      const width = Math.min(1800, Math.round((body.clientWidth || 800) * (devicePixelRatio || 1)));
      body.classList.add('pages');
      body.innerHTML = [...Array(info.shown)].map((_, n) => `<img class="prv-page" loading="lazy" alt="Page ${n + 1}"
          src="${esc(url('pdf-page', msg, a, { page: n + 1, width }))}">`).join('')
        + (info.pages > info.shown ? `<p class="prv-cut faint">Showing ${info.shown} of ${info.pages} pages. Download the PDF to read the rest.</p>` : '');
    } catch (err) {
      if (current()) body.innerHTML = fallback(msg, a, err.message);
    }
  }

  // Office files arrive as plain data; every piece of text goes through esc().
  const runs = (rs) => rs.map((r) => {
    let h = esc(r.text);
    if (r.b) h = `<b>${h}</b>`;
    if (r.i) h = `<i>${h}</i>`;
    if (r.u) h = `<u>${h}</u>`;
    return h;
  }).join('');
  const colName = (i) => { let s = ''; for (let n = i + 1; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + ((n - 1) % 26)) + s; return s; };
  const table = (rows, heads) => `<div class="prv-table-wrap"><table class="prv-table">
    ${heads ? `<thead><tr><th></th>${rows[0]?.map((_, i) => `<th>${colName(i)}</th>`).join('') || ''}</tr></thead>` : ''}
    <tbody>${rows.map((r, n) => `<tr>${heads ? `<th>${n + 1}</th>` : ''}${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const cut = (on) => (on ? '<p class="prv-cut faint">This file is longer: download it to see the rest.</p>' : '');
  function officeHtml(res) {
    if (res.kind === 'document') {
      const html = res.blocks.map((b) => {
        if (b.t === 'h') return `<h${b.level}>${runs(b.runs)}</h${b.level}>`;
        if (b.t === 'li') return `<p class="prv-li" style="margin-left:${1.2 + b.level * 1.4}rem">${runs(b.runs)}</p>`;
        if (b.t === 'table') return table(b.rows, false);
        if (b.t === 'gap') return '<div class="prv-gap"></div>';
        return `<p>${runs(b.runs)}</p>`;
      }).join('');
      return `<article class="prv-doc">${html || '<p class="faint">This document has no text.</p>'}${cut(res.truncated)}</article>`;
    }
    if (res.kind === 'sheets') {
      if (!res.sheets.length) return '<div class="prv-none"><p>This workbook has no sheets to show.</p></div>';
      const tabs = res.sheets.length > 1 ? `<div class="prv-tabs" role="tablist">${res.sheets.map((s, i) => `<button class="pill ${i ? '' : 'on'}" role="tab" data-sheet="${i}">${esc(s.name)}</button>`).join('')}</div>` : '';
      return tabs + res.sheets.map((s, i) => `<section class="prv-sheet" data-n="${i}" ${i ? 'hidden' : ''}>
        ${s.rows.length ? table(s.rows, true) : '<p class="faint prv-cut">This sheet is empty.</p>'}${cut(s.truncated)}</section>`).join('');
    }
    return `<div class="prv-slides">${res.slides.map((s) => `<section class="prv-slide"><span class="prv-slide-n faint">${s.n}</span>
      ${s.title ? `<h2>${esc(s.title)}</h2>` : ''}${s.paras.map((p) => `<p>${esc(p)}</p>`).join('')}
      ${!s.title && !s.paras.length ? '<p class="faint">No text on this slide.</p>' : ''}</section>`).join('') || '<p class="faint">No slides.</p>'}
      <p class="prv-cut faint">Text only: pictures, charts and layout aren't shown. Download the file to see them.</p></div>`;
  }

  function close() {
    if (!box) return;
    removeEventListener('keydown', box._keys, true);
    removeEventListener('keydown', box._block, true);
    box.remove();
    box = null;
  }
  app.on('folder', close);
});
