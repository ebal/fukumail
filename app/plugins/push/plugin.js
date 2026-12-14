// Push notifications: Settings → Notifications turns them on for this device.
FukuMail.plugin('push', (app) => {
  const { esc, icon, api, toast } = app;
  const P = '/api/plugins/push';

  const supported = () => window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const keyBytes = (b64) => {
    const s = atob(b64.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (b64.length % 4)) % 4));
    return Uint8Array.from(s, (c) => c.charCodeAt(0));
  };
  const deviceName = () => {
    const ua = navigator.userAgent;
    const os = /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iPhone or iPad' : /Mac OS X/.test(ua) ? 'Mac'
      : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : 'This device';
    const br = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'browser';
    return `${br} on ${os}`;
  };
  async function registration() {
    const reg = await navigator.serviceWorker.getRegistration();
    if (!reg) throw new Error('Offline mode is off, and notifications need it. Ask your administrator to turn it on.');
    return navigator.serviceWorker.ready;
  }
  async function current() {
    if (!supported()) return null;
    const reg = await navigator.serviceWorker.getRegistration();
    return reg ? reg.pushManager.getSubscription() : null;
  }

  async function turnOn() {
    const permission = await Notification.requestPermission();
    if (permission !== 'granted') throw new Error('Notifications are blocked for this site. Allow them in the browser\'s site settings.');
    const reg = await registration();
    const { public_key: key } = await api(`${P}/key`);
    let sub = await reg.pushManager.getSubscription();
    if (sub) await sub.unsubscribe();                     // made with another key: start over
    sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
    await api(`${P}/subscribe`, { method: 'POST', body: { ...sub.toJSON(), label: deviceName() } });
  }
  async function turnOff() {
    const sub = await current();
    if (sub) {
      await api(`${P}/unsubscribe`, { method: 'POST', body: { endpoint: sub.endpoint } });
      await sub.unsubscribe();
    }
  }

  async function draw(el) {
    const box = el.querySelector('.push-box') || el.appendChild(Object.assign(document.createElement('div'), { className: 'push-box' }));
    if (!window.isSecureContext) {
      box.innerHTML = `<div class="banner">${icon('lock')}<span class="text">Notifications need HTTPS (or localhost). Ask your administrator to put FukuMail behind a TLS reverse proxy.</span></div>`;
      return;
    }
    if (!supported()) {
      box.innerHTML = `<div class="banner">${icon('info')}<span class="text">This browser can't show notifications from websites. On an iPhone or iPad, tap Share, then Add to Home Screen, and open FukuMail from its new icon: notifications work there.</span></div>`;
      return;
    }
    const [sub, list] = await Promise.all([current(), api(`${P}/subscriptions`).catch(() => ({ subscriptions: [] }))]);
    const here = sub && list.subscriptions.some((s) => sub.endpoint.startsWith(s.endpoint));
    box.innerHTML = `
      <div class="setting"><div class="text"><div>This device</div>
        <div class="hint">${here ? 'On: new mail in your Inbox shows a notification here.' : Notification.permission === 'denied' ? 'Blocked in this browser\'s site settings.' : 'Off'}</div></div>
        <div class="row">${here ? `<button class="btn btn-sm" data-push="test">${icon('bell')}Send a test</button><button class="btn btn-sm" data-push="off">Turn off</button>`
          : `<button class="btn btn-sm btn-primary" data-push="on">${icon('bell')}Turn on</button>`}</div></div>
      ${list.subscriptions.length ? `<h4>Devices with notifications</h4><div class="push-list">${list.subscriptions.map((s) => `
        <div class="push-dev"><span>${icon('bell')}${esc(s.label)}</span><span class="faint">since ${esc(new Date(s.created * 1000).toLocaleDateString())}</span>
        <button class="icon-btn" data-push="remove" data-id="${s.id}" aria-label="Remove ${esc(s.label)}" data-tip="Remove">${icon('x')}</button></div>`).join('')}</div>` : ''}`;
    box.onclick = async (e) => {
      const b = e.target.closest('[data-push]');
      if (!b) return;
      b.disabled = true;
      try {
        if (b.dataset.push === 'on') { await turnOn(); toast('Notifications are on for this device'); }
        if (b.dataset.push === 'off') { await turnOff(); toast('Notifications are off for this device'); }
        if (b.dataset.push === 'remove') { await api(`${P}/unsubscribe`, { method: 'POST', body: { id: Number(b.dataset.id) } }); }
        if (b.dataset.push === 'test') {
          const r = await api(`${P}/test`, { method: 'POST' });
          const bad = r.results.filter((x) => !x.ok);
          toast(bad.length ? `Couldn't reach: ${bad.map((x) => x.label).join(', ')}` : 'Sent. It should appear in a moment.', { error: !!bad.length });
        }
      } catch (err) {
        toast(err.message, { error: true });
      }
      draw(el);
    };
  }

  app.addSettingsTab({
    id: 'push', label: 'Notifications', icon: 'bell',
    render: (el) => {
      el.insertAdjacentHTML('beforeend', `<h3>Notifications</h3>
        <p class="muted">Get a notification on this phone or computer when new mail reaches your Inbox, even with FukuMail closed. Turn it on on each device you want.</p>`);
      draw(el);
    },
  });

  // A click on a notification focuses FukuMail: show the Inbox.
  navigator.serviceWorker?.addEventListener('message', (e) => {
    if (e.data?.type === 'fukumail-open') app.goRole('inbox');
  });
});
