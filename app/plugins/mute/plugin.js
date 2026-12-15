// Mute a conversation: a reader button (Mute / Unmute), a banner on a muted message, and
// Settings → Muted to see and unmute them.
FukuMail.plugin('mute', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/mute';
  const info = (msg) => msg && msg.plugins && msg.plugins.mute;
  const openMsg = () => app.state.open && app.state.open.msg;

  app.addReaderAction({
    id: 'mute',
    get label() { return info(openMsg())?.muted ? 'Unmute conversation' : 'Mute conversation'; },
    get icon() { return info(openMsg())?.muted ? 'bell' : 'belloff'; },
    when: (msg) => !!info(msg),
    onClick: (msg) => (info(msg).muted ? unmute(msg) : mute(msg)),
  });

  function banner(msg, banners) {
    banners.insertAdjacentHTML('beforeend', `<div class="banner mute-banner">${icon('belloff')}<span class="text">This conversation is muted. New replies skip your Inbox.</span>
      <button class="btn btn-sm" data-mute-unmute>Unmute</button></div>`);
    banners.querySelector('.mute-banner [data-mute-unmute]').onclick = () => unmute(msg);
  }

  app.on('message', ({ msg, banners }) => { if (info(msg)?.muted) banner(msg, banners); });

  // The banner's message and the open one can be different copies: update every copy of
  // this conversation, then the toolbar and the banner.
  function setMuted(thread, muted, msg) {
    for (const m of new Set([msg, openMsg()])) if (info(m)?.thread === thread) info(m).muted = muted;
    const open = openMsg();
    if (info(open)?.thread !== thread) return;
    app.renderReaderBar();
    const banners = document.getElementById('banners');
    if (!muted) document.querySelector('.mute-banner')?.remove();
    else if (banners && !banners.querySelector('.mute-banner')) banner(open, banners);
  }

  async function mute(msg) {
    let r;
    try {
      r = await api(`${P}/mute`, { method: 'POST', body: { account: msg.account, folder: msg.folder, uid: msg.uid } });
    } catch (e) { toast(e.message, { error: true }); return; }
    const text = r.archived
      ? `Muted. ${r.archived === 1 ? 'The message is' : `${r.archived} messages are`} in Archive, and new replies will skip your Inbox`
      : 'Muted. New replies will skip your Inbox';
    toast(text, { action: 'Undo', timeout: 7000, onAction: () => undo(r.thread) });
    if (r.archived && msg.folder.toUpperCase() === 'INBOX') app.closeReader();
    else setMuted(r.thread, true, msg);
    app.refresh();
  }

  async function undo(thread) {
    try {
      const r = await api(`${P}/unmute`, { method: 'POST', body: { thread, undo: true } });
      toast(r.back ? 'Unmuted, and back in your Inbox' : 'Unmuted');
    } catch (e) { toast(e.message, { error: true }); }
    setMuted(thread, false);
    app.refresh();
  }

  async function unmute(msg) {
    try {
      await api(`${P}/unmute`, { method: 'POST', body: { thread: info(msg).thread } });
    } catch (e) { toast(e.message, { error: true }); return; }
    setMuted(info(msg).thread, false, msg);
    toast('Unmuted. New replies come to your Inbox again');
  }

  // --- Settings → Muted ------------------------------------------------------------------
  async function settings(el) {
    el.insertAdjacentHTML('beforeend', '<h3>Muted conversations</h3><div class="mute-set"><div class="spinner"></div></div>');
    const box = el.querySelector('.mute-set');
    const draw = async () => {
      let data;
      try { data = await api(`${P}/muted`); } catch (e) { box.innerHTML = `<p class="faint">${esc(e.message)}</p>`; return; }
      const rows = data.muted.map((m, i) => `<div>${icon('belloff')}<span class="grow" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.subject || '(no subject)')}</span>
        <span class="faint">${esc(app.util.shortDate(m.muted))}</span><button class="btn btn-sm" data-unmute="${i}">Unmute</button></div>`).join('');
      box.innerHTML = `<p class="muted">New replies in these conversations go straight to Archive, unread, without a notification.</p>
        ${rows ? `<div class="list-rows">${rows}</div>` : '<p class="faint">Nothing is muted. To mute a conversation, open a message and press the bell in the toolbar.</p>'}`;
      box.onclick = async (e) => {
        const b = e.target.closest('[data-unmute]');
        if (!b) return;
        b.disabled = true;
        try {
          const { thread } = data.muted[Number(b.dataset.unmute)];
          await api(`${P}/unmute`, { method: 'POST', body: { thread } });
          setMuted(thread, false);
          toast('Unmuted');
        } catch (err) { toast(err.message, { error: true }); }
        draw();
      };
    };
    await draw();
  }

  app.addSettingsTab({ id: 'mute', label: 'Muted', icon: 'belloff', render: settings });
});
