// One-click unsubscribe: a calm banner on mailing-list messages.
FukuMail.plugin('list-unsubscribe', (app, settings) => {
  const { esc, icon, api, toast } = app;
  app.on('message', ({ msg, banners }) => {
    const d = msg.plugins?.['list-unsubscribe'];
    if (!d || !banners) return;
    const direct = d.one_click || d.mailto;
    banners.insertAdjacentHTML('beforeend', `<div class="banner unsub-banner">${icon('mail')}
      <span class="text">This came from a mailing list.</span>
      ${direct ? `<button class="btn btn-sm" data-unsub>${icon('x')}Unsubscribe</button>` : ''}
      ${d.web ? `<a class="btn btn-sm btn-ghost" href="${esc(d.web)}" target="_blank" rel="noopener noreferrer">${icon('external')}${direct ? 'Page' : 'Unsubscribe page'}</a>` : ''}</div>`);
    const b = banners.querySelector('[data-unsub]');
    if (!b) return;
    b.onclick = async () => {
      if (!confirm(`Unsubscribe from ${msg.from?.name || msg.from?.email}?${d.one_click ? '' : ' An unsubscribe email will be sent for you.'}`)) return;
      b.disabled = true;
      try {
        const res = await api('/api/plugins/list-unsubscribe/unsubscribe', { method: 'POST', body: { account: msg.account, folder: msg.folder, uid: msg.uid } });
        b.closest('.banner').querySelector('.text').textContent = 'Unsubscribed. It can take the sender a few days.';
        b.remove();
        toast('Unsubscribed');
        if (res.archived) app.refresh();
      } catch (e) { b.disabled = false; toast(e.message, { error: true }); }
    };
  });
});
