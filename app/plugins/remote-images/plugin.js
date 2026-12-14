// Remote image blocker: the banner above a message, and the "Images" settings tab.
FukuMail.plugin('remote-images', (app) => {
  const { esc, icon, api, toast } = app;
  const base = '/api/plugins/remote-images';

  app.on('message', ({ msg, banners, reload }) => {
    if (!msg.has_html || !msg.remote_content || msg.remote_allowed || !banners) return;
    const sender = (msg.from?.email || '').toLowerCase();
    const domain = sender.split('@')[1] || '';
    const div = document.createElement('div');
    div.className = 'banner';
    div.innerHTML = `${icon('image')}<span class="text">Remote images are hidden, so the sender can't tell you opened this.</span>
      <span class="actions">
        <button class="btn btn-sm" data-ri="once">Show once</button>
        <button class="btn btn-sm btn-ghost" data-ri="more">Always…</button>
      </span>`;
    banners.append(div);
    const allow = async (kind, value, label) => {
      try {
        await api(`${base}/rules`, { method: 'POST', body: { kind, value } });
        msg.remote_allowed = true;
        div.remove();
        reload({ images: true });
        toast(label);
      } catch (e) { toast(e.message, { error: true }); }
    };
    div.addEventListener('click', (e) => {
      const b = e.target.closest('[data-ri]');
      if (!b) return;
      if (b.dataset.ri === 'once') { div.remove(); reload({ images: true }); return; }
      app.menu(b, [
        { title: 'Always show images' },
        { label: 'For this message', icon: 'mail', onClick: () => allow('message', msg.msgid, 'Images allowed for this message') },
        { label: `From ${sender}`, icon: 'users', onClick: () => allow('sender', sender, `Images allowed from ${sender}`) },
        { label: `From anyone at ${domain}`, icon: 'grid', onClick: () => allow('domain', domain, `Images allowed from ${domain}`) },
      ]);
    });
  });

  app.addSettingsTab({
    id: 'images', label: 'Images', icon: 'image',
    async render(el) {
      el.insertAdjacentHTML('beforeend', '<h3>Remote images</h3><p class="muted">Images from these senders load automatically. Everyone else\'s stay hidden until you choose.</p><div id="ri-rules" class="list-rows"><div class="faint">Loading…</div></div>');
      const host = el.querySelector('#ri-rules');
      const draw = (r) => {
        const rows = [];
        for (const [kind, label] of [['domain', 'Domain'], ['sender', 'Sender'], ['message', 'Message']]) {
          for (const v of r[kind] || []) rows.push(`<div><span class="pill">${label}</span><span class="grow">${esc(v)}</span><button class="btn btn-sm btn-danger" data-k="${kind}" data-v="${esc(v)}">Remove</button></div>`);
        }
        host.innerHTML = rows.join('') || '<div class="faint">Nothing allowed yet. Use “Always…” on a message.</div>';
      };
      draw(await api(`${base}/rules`));
      host.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-k]');
        if (!b) return;
        draw(await api(`${base}/rules?kind=${encodeURIComponent(b.dataset.k)}&value=${encodeURIComponent(b.dataset.v)}`, { method: 'DELETE' }));
      });
    },
  });
});
