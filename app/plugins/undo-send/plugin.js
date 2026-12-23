// Undo send: Send hands the message to the server, which holds it for a few seconds. A
// toast counts down with an Undo button; Undo brings the message back to edit. The server
// sends it on time even if this page is closed or the phone locks (see plugin.py).
FukuMail.plugin('undo-send', (app, settings) => {
  const ID = 'undo-send';
  const P = `/api/plugins/${ID}`;
  const CHOICES = [0, 5, 10, 20, 30];          // 0 = off for this person
  const fallback = () => (CHOICES.includes(Number(settings.seconds)) && Number(settings.seconds)) || 10;
  const mine = () => (app.prefs.plugin_prefs || {})[ID] || {};
  const seconds = () => (CHOICES.includes(mine().seconds) ? mine().seconds : fallback());
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));

  // The result once the server has sent it (or given up), checked every second from its
  // send time. Stops when it was taken back (stopped()) or the server no longer has it.
  async function outcome(id, sendAt, stopped) {
    while (!stopped() && Date.now() / 1000 < sendAt) await wait(250);
    for (let i = 0; i < 90 && !stopped(); i++) {
      try {
        const s = await app.api(`${P}/${id}`);
        if (['sent', 'failed', 'maybe'].includes(s.status)) return s;
      } catch (e) {
        return { status: 'unknown' };      // gone, or offline: say what we know
      }
      await wait(1000);
    }
    return { status: stopped() ? 'undone' : 'unknown' };
  }

  // Runs after every other check (order 100): by now the message is really going.
  app.intercept('beforeSend', async (payload, composer) => {
    if (payload.send_at) return true;                  // scheduled (send later): nothing to hold
    const secs = seconds();
    if (!secs || !navigator.onLine) return true;       // off, or offline: the normal path (and its outbox)
    let held;
    try {
      held = await app.api(`${P}/hold`, { method: 'POST', form: composer.form({ ...payload, undo_seconds: secs }) });
    } catch (e) {
      // No network, though the phone says it's online (Wi-Fi on a plane before you pay):
      // let the normal send run, and it puts the message in the outbox.
      if (e.offline) return true;
      app.toast(e.message, { error: true });
      return false;
    }
    await composer.hold();
    let undone = false;
    const left = () => Math.max(0, Math.ceil(held.send_at - Date.now() / 1000));
    const t = app.toast(`Sending in ${left()} s`, {
      action: 'Undo', timeout: secs * 1000 + 500,
      onAction: async () => {
        clearInterval(tick);
        try {
          await app.api(`${P}/${held.id}/undo`, { method: 'POST' });
          undone = true;
          await composer.resume();
          app.toast('Not sent. It\'s back for you to edit.');
        } catch (e) {
          app.toast(e.message, { error: true });   // too late: the outcome below still reports it
        }
      },
    });
    t.el.classList.add('undo-send');
    const label = t.el.querySelector('span');
    const tick = setInterval(() => { label.textContent = `Sending in ${left()} s`; }, 250);
    setTimeout(() => clearInterval(tick), secs * 1000 + 500);

    const s = await outcome(held.id, held.send_at, () => undone);
    if (undone) return false;
    if (s.status === 'sent') {
      await composer.finish();
      app.toast(s.result || 'Sent', s.result ? { error: true, timeout: 12000 } : {});
      app.emit('sent', payload);
      if (payload.reply_of) app.refresh();
    } else if (s.status === 'failed' || s.status === 'maybe') {
      await composer.finish();                         // the server saves it to Drafts
      app.toast(s.status === 'maybe' ? s.result : `Not sent: ${s.result}`, { error: true, timeout: 12000 });
      app.refresh();
    } else {
      await composer.finish();
      app.toast('Sending… check Sent in a moment.');
    }
    return false;                                      // sent here, not by the composer
  }, { order: 100 });

  app.addSettingsTab({
    id: ID, label: 'Undo send', icon: 'undo',
    render(el) {
      const label = (n) => (n ? `${n} s` : 'Off');
      el.insertAdjacentHTML('beforeend', `<h3>Undo send</h3>
        <p class="muted">After you press Send, your message waits this long, with an Undo button. It still goes out if you close the page or lock your phone.</p>
        <div class="setting"><div class="text"><div>Wait before sending</div><div class="hint">The default here is ${fallback()} seconds</div></div>
        <div class="segmented" role="group" aria-label="Wait before sending">
        ${CHOICES.map((n) => `<button type="button" data-us="${n}" aria-pressed="${seconds() === n}">${label(n)}</button>`).join('')}</div></div>`);
      el.addEventListener('click', (e) => {
        const b = e.target.closest('[data-us]');
        if (!b) return;
        app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), [ID]: { ...mine(), seconds: Number(b.dataset.us) } });
        el.querySelectorAll('[data-us]').forEach((x) => x.setAttribute('aria-pressed', x === b));
      });
    },
  });
});
