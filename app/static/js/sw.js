// FukuMail service worker: app shell offline, recent mail readable on a plane.
const VERSION = '__VERSION__';
const STATIC = `fukumail-static-${VERSION}`;
const API = 'fukumail-api';
const v = (u) => `${u}?v=${VERSION}`;
const SHELL = [
  '/app', '/static/icon.svg',
  v('/static/css/base.css'), v('/static/css/app.css'), v('/static/js/theme-boot.js'), v('/static/js/app.js'),
  v('/static/themes/light.css'), v('/static/themes/dark.css'),
  '/static/themes/light.css', '/static/themes/dark.css',
  // the modules as app.js imports them (the server adds ?v= to its imports)
  v('/static/js/api.js'), v('/static/js/icons.js'), v('/static/js/store.js'), v('/static/js/legacy.js'), v('/static/js/util.js'),
  v('/static/js/compose.js'), v('/static/js/editor.js'), v('/static/js/settings.js'),
];
const NO_CACHE = ['/api/admin', '/api/login', '/api/logout', '/api/tokens', '/api/message/source', '/api/contacts', '/api/events'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(STATIC).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) {
      // halcyon-*: the caches of FukuMail's old name (see legacy.js)
      if ((k.startsWith('fukumail-static-') && k !== STATIC) || k.startsWith('halcyon-')) await caches.delete(k);
    }
    await self.clients.claim();
  })());
});

function offlineJson() {
  return new Response(JSON.stringify({ detail: 'Offline, and this isn\'t saved on this device yet' }), {
    status: 503, headers: { 'Content-Type': 'application/json', 'X-FukuMail-Offline': '1' },
  });
}

async function networkFirst(req, cacheName) {
  const cache = await caches.open(cacheName);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    // Signed out: the session expired or was revoked. Mail saved for offline reading goes
    // with it, so the next person on this device can't read it.
    else if (res.status === 401) await caches.delete(API);
    return res;
  } catch {
    return (await cache.match(req)) || offlineJson();
  }
}

async function staleWhileRevalidate(req) {
  const cache = await caches.open(STATIC);
  const hit = await cache.match(req);
  const fresh = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; }).catch(() => hit);
  return hit || fresh;
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (url.origin !== location.origin || req.method !== 'GET') return;

  if (req.mode === 'navigate') {
    if (url.pathname !== '/' && url.pathname !== '/app') return;
    e.respondWith(fetch(req).catch(async () => (await caches.match('/app')) || Response.error()));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    if (NO_CACHE.some((p) => url.pathname.startsWith(p))) return;
    if (url.pathname.startsWith('/api/attachment') && url.searchParams.get('inline') !== '1') return;
    e.respondWith(networkFirst(req, API));
    return;
  }
  if (url.pathname.startsWith('/static/') || url.pathname.startsWith('/plugins/') || url.pathname.startsWith('/themes/')) {
    e.respondWith(staleWhileRevalidate(req));
  }
});

// Push notifications (the push plugin). The payload was encrypted for this browser only.
self.addEventListener('push', (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { title: 'FukuMail', body: e.data?.text() || '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'FukuMail', {
    body: d.body || '', tag: d.tag || 'fukumail', renotify: true, icon: '/static/icon.svg', badge: '/static/icon.svg',
    data: { account: d.account, folder: d.folder, uid: d.uid },
  }));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const d = e.notification.data || {};
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const win = wins.find((w) => new URL(w.url).pathname.startsWith('/app')) || wins[0];
    if (win) {
      await win.focus();
      win.postMessage({ type: 'fukumail-open', ...d });
    } else {
      await self.clients.openWindow('/app');
    }
  })());
});
