// PDF preview: a click on a PDF attachment opens it in a large preview, shown by the
// browser's own PDF viewer. Several PDFs in one message: arrows (or ← →) move between them.
Halcyon.plugin('pdf-preview', (app) => {
  const { esc, icon, qs } = app;
  const { fileSize } = app.util;
  const canShow = navigator.pdfViewerEnabled !== false;      // false on Android Chrome and some others
  const isPdf = (a) => !a.inline && (a.content_type === 'application/pdf' || /\.pdf$/i.test(a.filename || ''));
  let box = null;

  const where = (msg, a) => ({ account: msg.account, folder: msg.folder, uid: msg.uid, part: a.part });
  const viewUrl = (msg, a) => `/api/plugins/pdf-preview/file?${qs(where(msg, a))}`;
  const downloadUrl = (msg, a) => `/api/attachment?${qs(where(msg, a))}`;

  app.on('message', ({ msg, el }) => {
    const pdfs = (msg.attachments || []).filter(isPdf);
    if (!pdfs.length || !el) return;
    for (const chip of el.querySelectorAll('.attachment')) {
      const part = Number(new URL(chip.href, location.href).searchParams.get('part'));
      const i = pdfs.findIndex((a) => a.part === part);
      if (i < 0) continue;
      chip.classList.add('pdf-chip');
      chip.dataset.tip = 'Preview';
      chip.insertAdjacentHTML('beforeend', `<span class="pdf-eye" aria-hidden="true">${icon('eye')}</span>`);
      chip.addEventListener('click', (e) => {
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;   // keep "open in new tab" etc.
        e.preventDefault();
        open(msg, pdfs, i);
      });
    }
  });

  function open(msg, pdfs, i) {
    close();
    const a = pdfs[i];
    const many = pdfs.length > 1;
    box = document.createElement('div');
    box.className = 'pdfv';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', `Preview of ${a.filename}`);
    box.innerHTML = `<div class="pdfv-panel">
      <header class="pdfv-bar">
        <span class="pdfv-icon">${icon('file')}</span>
        <span class="pdfv-name"><b>${esc(a.filename)}</b><span class="faint">${fileSize(a.size)}${many ? ` · ${i + 1} of ${pdfs.length}` : ''}</span></span>
        ${many ? `<button class="icon-btn" data-pdfv="prev" data-tip="Previous PDF (←)" aria-label="Previous PDF" ${i === 0 ? 'disabled' : ''}>${icon('back')}</button>
          <button class="icon-btn pdfv-fwd" data-pdfv="next" data-tip="Next PDF (→)" aria-label="Next PDF" ${i === pdfs.length - 1 ? 'disabled' : ''}>${icon('back')}</button>` : ''}
        <a class="icon-btn" href="${esc(viewUrl(msg, a))}" target="_blank" rel="noopener" data-tip="Open in a new tab" aria-label="Open in a new tab">${icon('external')}</a>
        <a class="icon-btn" href="${esc(downloadUrl(msg, a))}" download="${esc(a.filename)}" data-tip="Download" aria-label="Download">${icon('download')}</a>
        <button class="icon-btn" data-pdfv="close" data-tip="Close (Esc)" aria-label="Close">${icon('x')}</button>
      </header>
      ${canShow
        ? `<iframe class="pdfv-frame" title="${esc(a.filename)}" src="${esc(viewUrl(msg, a))}"></iframe>`
        : `<div class="pdfv-none">${icon('file')}<p>This browser can't show PDFs inside the page.</p>
            <p><a class="btn btn-primary" href="${esc(viewUrl(msg, a))}" target="_blank" rel="noopener">${icon('external')}Open</a>
            <a class="btn" href="${esc(downloadUrl(msg, a))}" download="${esc(a.filename)}">${icon('download')}Download</a></p></div>`}
    </div>`;
    document.body.append(box);
    box.addEventListener('click', (e) => {
      const b = e.target.closest('[data-pdfv]');
      if (e.target === box || b?.dataset.pdfv === 'close') return close();
      if (b?.dataset.pdfv === 'prev' && i > 0) open(msg, pdfs, i - 1);
      if (b?.dataset.pdfv === 'next' && i < pdfs.length - 1) open(msg, pdfs, i + 1);
    });
    box._keys = (e) => {
      if (!box) return;
      if (e.key === 'Escape') close();
      else if (e.key === 'ArrowLeft' && many && i > 0) open(msg, pdfs, i - 1);
      else if (e.key === 'ArrowRight' && many && i < pdfs.length - 1) open(msg, pdfs, i + 1);
      else return;
      e.preventDefault();
      e.stopImmediatePropagation();
    };
    // While the preview is open, keys belong to it, not to the mail shortcuts underneath.
    box._block = (e) => { if (box && !['Escape', 'ArrowLeft', 'ArrowRight', 'Tab'].includes(e.key)) e.stopImmediatePropagation(); };
    addEventListener('keydown', box._keys, true);
    addEventListener('keydown', box._block, true);
    box.querySelector('[data-pdfv="close"]').focus();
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
