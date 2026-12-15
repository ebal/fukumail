// VIP senders: a reader button (Add / Remove VIP), a badge beside a VIP's name, a mark on
// their rows, a VIP view in the sidebar, and Settings → VIP.
FukuMail.plugin('vip', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/vip';
  const MARK = { icon: 'award', label: 'VIP' };
  const info = (msg) => msg && msg.plugins && msg.plugins.vip;
  const openMsg = () => app.state.open && app.state.open.msg;
  let vips = new Map();           // email → {email, name, added}
  let pushOnly = false;
  let max = 40;
  const isVip = (email) => !!email && vips.has(String(email).toLowerCase());

  async function load() {
    try {
      const r = await api(`${P}/`);
      vips = new Map(r.vips.map((v) => [v.email, v]));
      pushOnly = r.push_only;
      max = r.max;
    } catch { return; }
    app.renderSidebar();
    app.relist();
    app.renderReaderBar();
  }

  // The sidebar: one view of every Inbox, VIP mail only (a search, so the list works as usual)
  app.addNavSection({
    id: 'vip', title: 'VIP',
    items: () => (vips.size ? [{ folder: '__unified__', label: 'VIP mail', icon: 'award', key: 'vip',
      query: [...vips.keys()].map((e) => `from:${e}`).join(' OR ') }] : []),
  });

  app.addListTransform((items) => (vips.size
    ? items.map((i) => (isVip(i.from?.email) ? { ...i, marks: [...(i.marks || []), MARK] } : i))
    : items));

  app.addReaderAction({
    id: 'vip',
    get label() { return isVip(info(openMsg())?.email) ? 'Remove from VIPs' : 'Make sender a VIP'; },
    icon: 'award',
    when: (msg) => !!info(msg),
    onClick: (msg) => setVip(info(msg).email, !isVip(info(msg).email), msg.from?.name),
  });

  // A badge beside the sender's name (next to the shared slot, which another plugin may fill)
  function badge(msg, extra) {
    extra?.parentElement?.querySelector('.vip-badge')?.remove();
    if (extra && isVip(info(msg)?.email)) extra.insertAdjacentHTML('beforebegin', `<span class="pill vip-badge">${icon('award')}VIP</span>`);
  }
  app.on('message', ({ msg, extra }) => badge(msg, extra));

  async function setVip(email, vip, name) {
    try {
      await api(`${P}/set`, { method: 'POST', body: { email, vip, name: name || '' } });
    } catch (e) { toast(e.message, { error: true }); return false; }
    if (vip) vips.set(email, { email, name: name || '', added: Math.floor(Date.now() / 1000) });
    else vips.delete(email);
    app.renderSidebar();
    app.relist();
    app.renderReaderBar();
    const open = openMsg();
    if (open) badge(open, document.getElementById('who-extra'));
    toast(vip ? `${name || email} is a VIP` : `${name || email} is no longer a VIP`,
      { action: 'Undo', timeout: 5000, onAction: () => setVip(email, !vip, name) });
    return true;
  }

  // --- Settings → VIP --------------------------------------------------------------------
  app.addSettingsTab({
    id: 'vip', label: 'VIP', icon: 'award',
    render(el) {
      el.insertAdjacentHTML('beforeend', '<h3>VIP senders</h3><div class="vip-set"></div>');
      const box = el.querySelector('.vip-set');
      const draw = () => {
        const list = [...vips.values()].sort((a, b) => (a.name || a.email).localeCompare(b.name || b.email));
        box.innerHTML = `<p class="muted">Mail from these people gets a VIP badge, and the VIP view in the sidebar shows it from every Inbox. Up to ${max}.</p>
          <div class="setting"><div class="text"><div>Notify me only about VIP mail</div><div class="hint">Push notifications stay quiet for everyone else</div></div>
          <label class="switch"><input type="checkbox" id="vip-push" ${pushOnly ? 'checked' : ''}><span class="track"></span></label></div>
          <form class="row vip-add" style="margin:1rem 0;gap:.5rem;flex-wrap:wrap">
            <input class="input" type="email" name="email" placeholder="name@example.com" aria-label="Email address" required style="flex:1 1 12rem;min-width:0">
            <button class="btn">${icon('plus')}Add</button></form>
          ${list.length ? `<div class="list-rows">${list.map((v, i) => `<div>${icon('award')}<span class="grow" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(v.name || v.email)}${v.name ? ` <span class="faint">${esc(v.email)}</span>` : ''}</span>
            <button class="btn btn-sm" data-vip-remove="${i}">Remove</button></div>`).join('')}</div>`
            : '<p class="faint">No VIPs yet. Open a message and press the award in the toolbar, or add an address here.</p>'}`;
        box.querySelector('#vip-push').onchange = async (e) => {
          try {
            await api(`${P}/settings`, { method: 'POST', body: { push_only: e.target.checked } });
            pushOnly = e.target.checked;
          } catch (err) { e.target.checked = !e.target.checked; toast(err.message, { error: true }); }
        };
        box.querySelector('.vip-add').onsubmit = async (e) => {
          e.preventDefault();
          const email = e.target.email.value.trim().toLowerCase();
          if (email && await setVip(email, true, '')) draw();
        };
        box.querySelectorAll('[data-vip-remove]').forEach((b) => {
          b.onclick = async () => { const v = list[Number(b.dataset.vipRemove)]; if (await setVip(v.email, false, v.name)) draw(); };
        });
      };
      draw();
    },
  });

  load();
});
