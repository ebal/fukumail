// Triage: Settings → Triage turns it on, shows what was sorted, and sorts the inbox now.
Halcyon.plugin('triage', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/triage';
  const HELP = {
    'Action needed': 'someone asks you to do, answer or pay something',
    Personal: 'written to you by a person',
    Newsletter: 'news and updates sent to many people',
    Promotion: 'offers and sales',
    Notification: 'receipts, shipping, alerts and reports',
    Scam: 'phishing and fake invoices',
    Spam: 'marked as spam by your mail server',
  };

  async function render(el) {
    el.insertAdjacentHTML('beforeend', '<h3>Triage</h3><div class="tg"><div class="spinner"></div></div>');
    const box = el.querySelector('.tg');
    const draw = async () => {
      let s;
      try { s = await api(`${P}/status`); } catch (e) { box.innerHTML = `<p class="faint">${esc(e.message)}</p>`; return; }
      const how = s.model
        ? 'Rules sort the clear cases from the headers; a language model on your server sorts the rest.'
        : 'Rules sort the clear cases from the headers. Mail the rules aren\'t sure about stays untagged.';
      box.innerHTML = `<label class="tg-row"><span><strong>Sort new mail in my inbox</strong><span class="muted">${how} Nothing leaves your server.</span></span>
          <span class="switch"><input type="checkbox" data-tg="on" ${s.on ? 'checked' : ''}><span class="track"></span></span></label>
        ${s.model_error ? `<p class="tg-warn">${icon('alert')}<span>The model server isn't answering, so only rules are sorting for now. Tell your administrator.</span></p>` : ''}
        <ul class="tg-labels">${s.labels.map((l) => `<li><button class="tg-tag" data-tg-tag="${esc(l)}" title="Show these">${icon('tag')}${esc(l)}</button><span class="muted">${esc(HELP[l] || '')}</span><span class="tg-n">${s.counts[l] || ''}</span></li>`).join('')}</ul>
        <p class="hint">They're ordinary tags: search <code>tag:Newsletter</code>, rename them, or remove one from a message. A removed tag stays removed.</p>
        <div class="row"><button class="btn" data-tg="sort" ${s.on ? '' : 'disabled'}>${icon('refresh')}Sort my latest 50 now</button>
          ${s.waiting ? `<span class="muted">${s.waiting} waiting…</span>` : ''}</div>`;
    };
    box.onchange = async (e) => {
      if (e.target.dataset.tg !== 'on') return;
      try {
        await api(`${P}/me`, { method: 'PUT', body: { on: e.target.checked } });
        toast(e.target.checked ? 'Triage is on for new mail' : 'Triage is off');
        draw();
      } catch (err) { e.target.checked = !e.target.checked; toast(err.message, { error: true }); }
    };
    box.onclick = async (e) => {
      const tag = e.target.closest('[data-tg-tag]');
      if (tag) { document.querySelector('dialog[open]')?.close(); app.search(`tag:"${tag.dataset.tgTag}"`); return; }
      if (!e.target.closest('[data-tg="sort"]')) return;
      try {
        await api(`${P}/sort-inbox`, { method: 'POST', body: {} });
        toast('Sorting your inbox. Tags appear in a moment.');
        setTimeout(draw, 4000);
      } catch (err) { toast(err.message, { error: true }); }
    };
    await draw();
  }

  app.addSettingsTab({ id: 'triage', label: 'Triage', icon: 'tag', render });
});
