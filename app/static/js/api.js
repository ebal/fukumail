// Fetch wrapper: JSON in/out, the CSRF header, readable errors and an offline flag.
export class ApiError extends Error {
  constructor(message, { status = 0, offline = false } = {}) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

export async function api(path, { method = 'GET', body, form, raw = false, keepalive = false } = {}) {
  const opts = { method, headers: { 'X-FukuMail': '1' }, credentials: 'same-origin', keepalive };
  if (form) opts.body = form;
  else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new ApiError('You are offline', { offline: true });
  }
  if (res.status === 401 && !path.startsWith('/api/login') && !path.startsWith('/api/admin')) {
    location.href = '/login';
    throw new ApiError('Signed out', { status: 401 });
  }
  // A step to finish first (setting up two-step sign-in): go to its page.
  const gate = res.status === 403 && res.headers.get('X-FukuMail-Gate');
  if (gate && gate.startsWith('/') && !gate.startsWith('//') && location.pathname !== gate) {
    location.href = gate;
    throw new ApiError('One more step', { status: 403 });
  }
  if (!res.ok) {
    let msg = res.statusText || `Error ${res.status}`;
    try {
      const j = await res.json();
      if (typeof j.detail === 'string') msg = j.detail;
      else if (Array.isArray(j.detail)) msg = j.detail.map((d) => d.msg).join('; ');
    } catch { /* not JSON */ }
    throw new ApiError(msg, { status: res.status, offline: res.headers.get('X-FukuMail-Offline') === '1' });
  }
  if (raw) return res;
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}

// The copy of a GET response saved on this device (the service worker's cache; secure pages
// only), or null. Used to draw at once, before the server's fresh answer arrives.
export async function cached(path) {
  if (!('caches' in window) || !navigator.serviceWorker?.controller) return null;
  try {
    const res = await caches.match(path, { cacheName: 'fukumail-api' });
    return res ? await res.json() : null;
  } catch {
    return null;
  }
}

export const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== '')).toString();
